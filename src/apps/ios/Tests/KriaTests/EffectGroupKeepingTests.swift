import XCTest
@testable import Kria

/// KRI-1817: the editor keeps a generated moment it reads through every edit, Undo, Save, chat message and refusal.
///
/// The P numbers are those of "On the iPhone" in docs/pipelines/video-groups.md. `effect_group_requests.json` holds a
/// saved edit as the server opens it and the bodies built here; `test_effect_groups_iphone.py` posts the same file.
@MainActor
final class EffectGroupKeepingTests: XCTestCase {
    private static let jobID = UUID().uuidString

    private func wire() throws -> [String: JSONValue] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "effect_group_requests", withExtension: "json"))
        return try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: url))
    }

    private func savedGroups() throws -> [JSONValue] { try XCTUnwrap(wire()["opened"]?.objectValue?["effect_groups"]?.arrayValue) }

    private func variant(_ change: (inout [String: JSONValue]) -> Void = { _ in }) throws -> [String: JSONValue] {
        var variant: [String: JSONValue] = [
            "variant_id": .string("initial"), "render_generation_id": .string("g1"), "render_status": .string("ready"),
            "duration_s": .number(20), "output_url": .string("https://example.com/out.mp4"),
            "resolved_archetype": .string("subtitled"), "base_video_path": .string("base.mp4"),
            "editor_capabilities": .object(["timeline": .bool(false), "text_elements": .bool(true), "mix": .bool(true),
                                            "overlays": .bool(true), "sfx": .bool(true)]),
        ]
        variant.merge(try XCTUnwrap(wire()["opened"]?.objectValue)) { $1 }
        change(&variant)
        return variant
    }

    private func head(_ payload: [String: JSONValue], revision: Int = 3, base: String = "g1", current: Bool? = true) -> DraftSnapshot {
        DraftSnapshot(draftID: "d\(revision)", itemID: "item", variantKey: "initial", draftRevision: revision, snapshotHash: "h\(revision)",
            etag: "e\(revision)", baseJobID: Self.jobID, baseGenerationID: base,
            snapshot: ["kind": .string("editor"), "schema_version": .number(2), "edit_format": .string("subtitled"),
                       "editor_payload": .object(payload.merging(["base_generation": .string(base)]) { $1 })],
            canUndo: true, createdAt: .now, headCurrent: current)
    }

    /// The head the server opens over a saved video: every lane of it, groups included.
    private func openHead(_ variant: [String: JSONValue], revision: Int = 3, base: String = "g1") -> DraftSnapshot {
        let lanes = ["text_elements", "media_overlays", "sound_effects", "effect_groups"]
        return head(["sections": .object(variant.filter { lanes.contains($0.key) })], revision: revision, base: base)
    }

    private func committed(_ generation: String, revision: Int) -> EditorCommitResponse {
        EditorCommitResponse(ok: true, generation: generation,
            sections: EditorCommitSections(textElements: true, captionMeta: false, timeline: false, mix: false, mediaOverlays: true),
            revisionNumber: revision, revisionHash: "r\(revision)", expectedDuration: nil)
    }

    private func open(_ variant: [String: JSONValue], head: DraftSnapshot? = nil) async -> (NativeEditorSession, EditorCommitSpy) {
        let fake = EditorCommitSpy(draftSnapshot: head ?? openHead(variant), authoritativeVariant: variant,
            commitResponse: committed("g2", revision: 4))
        fake.storesDrafts = true
        let project = ProjectSummary(id: UUID(), title: "Chat", status: .ready, updatedAt: .now, posterURL: nil,
            outputVariantID: "initial", runtimeVersion: 2, activeJobID: UUID(uuidString: Self.jobID), activePlanItemID: "item")
        let session = NativeEditorSession(project: project)
        await session.load(project: project, api: fake)
        return (session, fake)
    }

    private func json(_ value: some Encodable) throws -> [String: JSONValue] {
        try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(value))
    }

    /// The body the app sends is the one the server test posts.
    private func assertPinned(_ request: EditorCommitRequest?, _ name: String, line: UInt = #line) throws {
        let body = try json(XCTUnwrap(request, line: line))
        if let folder = ProcessInfo.processInfo.environment["KRIA_SHOT_DIR"] {
            let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys, .prettyPrinted, .withoutEscapingSlashes]
            try encoder.encode(body).write(to: URL(fileURLWithPath: folder).appendingPathComponent("\(name).json"))
        }
        XCTAssertEqual(.object(body), try wire()["saves"]?.objectValue?[name], "\(name) in effect_group_requests.json", line: line)
    }

    private func groupIDs(_ groups: [JSONValue]?) -> [String] { (groups ?? []).compactMap { $0.objectValue?["id"]?.stringValue } }

    // MARK: Save, reopen, Undo

    /// P1, P3: a Save that changes one title names both moments as they were read, down to the last field.
    func testASaveSendsTheMomentsAsTheyWereRead() async throws {
        let (session, fake) = await open(try variant())
        XCTAssertEqual(session.document.effectGroups, try savedGroups())
        XCTAssertFalse(session.hasUnsavedChanges)
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        XCTAssertEqual(session.dirtySections, [.text])
        await session.save()
        XCTAssertEqual(fake.lastRequest?.effectGroups, .replace(try savedGroups()))
        try assertPinned(fake.lastRequest, "title_changed")
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    /// P1: Undo brings back the moment's only layer before a Save, and the Save is the same as if nothing had happened.
    func testUndoOfATakenOutLayerKeepsItsMoment() async throws {
        let (session, fake) = await open(try variant())
        let card = try XCTUnwrap(session.document.mediaOverlays.first { $0.startS == 8.8 }?.id)
        XCTAssertTrue(session.deleteSelection(EditorSelection(kind: .mediaOverlay, id: card)))
        session.undo()
        XCTAssertTrue(session.document.mediaOverlays.contains { $0.id == card })
        XCTAssertEqual(session.document.effectGroups, try savedGroups())
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        await session.save()
        try assertPinned(fake.lastRequest, "title_changed")
    }

    /// P1: a Save without the moment's only layer. The server drops the moment, and the editor reads that back.
    func testASaveWithoutTheLayerLetsTheMomentGo() async throws {
        let start = try variant()
        let (session, fake) = await open(start)
        let card = try XCTUnwrap(session.document.mediaOverlays.first { $0.startS == 8.8 }?.id)
        XCTAssertTrue(session.deleteSelection(EditorSelection(kind: .mediaOverlay, id: card)))
        await session.save()
        try assertPinned(fake.lastRequest, "layer_deleted")

        var saved = start
        saved["render_generation_id"] = .string("g2")
        saved["media_overlays"] = .array(try XCTUnwrap(fake.lastRequest?.mediaOverlays))
        saved["effect_groups"] = .array([try savedGroups()[1]])
        fake.authoritativeVariant = saved
        fake.draftSnapshot = openHead(saved, revision: 4, base: "g2")
        await session.synchronizePromptRevision()
        XCTAssertEqual(groupIDs(session.document.effectGroups), ["opening"])
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    /// P2: a video without moments is read, edited, saved and described to the chat with the same bytes as before.
    func testAVideoWithoutMomentsIsUnchanged() async throws {
        let plain = try variant { $0["effect_groups"] = nil }
        let (session, fake) = await open(plain)
        XCTAssertNil(session.document.effectGroups)
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        let snapshot = String(decoding: try JSONEncoder().encode(session.document.encodeSnapshot()), as: UTF8.self)
        XCTAssertFalse(snapshot.contains("effect_groups"))
        let exported = await session.exportEditorStateSyncingDraft()
        let state = String(decoding: try JSONEncoder().encode(try XCTUnwrap(exported)), as: UTF8.self)
        XCTAssertFalse(state.contains("effect_groups"))
        XCTAssertTrue(fake.writtenDrafts.isEmpty)
        await session.save()
        try assertPinned(fake.lastRequest, "no_moments")
    }

    /// The three states of the key on the wire, each way.
    func testTheCommitTellsAbsentNullAndAListApart() throws {
        for (patch, wire) in [(.omitted, nil), (.remove, .null), (.replace([.string("x")]), .array([.string("x")]))] as [(EditorEffectGroupsPatch, JSONValue?)] {
            var request = EditorCommitRequest(baseGeneration: "g1")
            request.effectGroups = patch
            let data = try JSONEncoder().encode(request)
            XCTAssertEqual(try JSONDecoder().decode([String: JSONValue].self, from: data)["effect_groups"], wire)
            XCTAssertEqual(try JSONDecoder().decode(EditorCommitRequest.self, from: data).effectGroups, patch)
        }
    }

    /// P3: a record of a later version goes back exactly as it came, next to one this build reads.
    func testAMomentOfALaterVersionGoesBackUntouched() async throws {
        let later: JSONValue = .object(["id": .string("goals"), "version": .number(99), "layers": .object(["new": .array([.string("shape"), .null, .number(0.1)])])])
        let opening = try savedGroups()[1]
        let (session, fake) = await open(try variant { $0["effect_groups"] = .array([later, opening]) })
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        await session.save()
        XCTAssertEqual(fake.lastRequest?.effectGroups, .replace([later, opening]))
        try assertPinned(fake.lastRequest, "later_version")
    }

    // MARK: The draft

    /// P4: a head of an older render says nothing about the saved video's moments.
    func testAHeadOfAnOlderRenderIsNotReadForMoments() async throws {
        let stale = head(["sections": .object(["effect_groups": .array([])])], base: "g0", current: false)
        let (session, _) = await open(try variant(), head: stale)
        XCTAssertEqual(session.document.effectGroups, try savedGroups())
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    /// P5, P6: `sections` wins over an old flat copy, and one Undo takes back the row and its moment.
    func testAChatEditStagesTheRowAndItsMomentAsOneStep() async throws {
        let start = try variant()
        let groups = try savedGroups()
        var titles = try XCTUnwrap(start["text_elements"]?.arrayValue)
        guard case var .object(title) = titles[0], case var .object(goals) = groups[0] else { return XCTFail("fixture") }
        title["text"] = .string("Lisboa"); titles[0] = .object(title)
        goals["locale"] = .string("en")
        var sections = try XCTUnwrap(openHead(start).snapshot["editor_payload"]?.objectValue?["sections"]?.objectValue)
        sections["text_elements"] = .array(titles); sections["effect_groups"] = .array([.object(goals), groups[1]])
        let (session, _) = await open(start, head: head(["text_elements": .array(titles), "effect_groups": .array([]), "sections": .object(sections)]))
        XCTAssertEqual(session.dirtySections, [.text, .effectGroups])
        XCTAssertEqual(session.document.effectGroups, [.object(goals), groups[1]])
        session.undo()
        XCTAssertFalse(session.hasUnsavedChanges)
        XCTAssertEqual(session.document.effectGroups, groups)
        XCTAssertEqual(session.document.textElements.first?.text, "Lizbon")
        session.redo()
        XCTAssertEqual(session.document.effectGroups, [.object(goals), groups[1]])
        XCTAssertEqual(session.document.textElements.first?.text, "Lisboa")
    }

    /// P7: the turn takes the draft's moments, so the phone's are stored there before the message leaves.
    func testAMessageIsSentOnlyAfterTheDraftHoldsTheMoments() async throws {
        let start = try variant()
        var sections = try XCTUnwrap(openHead(start).snapshot["editor_payload"]?.objectValue?["sections"]?.objectValue)
        sections["effect_groups"] = .array([try savedGroups()[1]])
        let (session, fake) = await open(start, head: head(["sections": .object(sections)]))
        XCTAssertEqual(groupIDs(session.document.effectGroups), ["opening"])
        session.undo()
        let sent = await session.exportEditorStateSyncingDraft()
        XCTAssertEqual(fake.writtenDrafts.count, 1)
        XCTAssertEqual(fake.draftSnapshot.effectGroups, try savedGroups())
        let state = try json(XCTUnwrap(sent))
        XCTAssertEqual(state["draft_revision"], .number(4), "the turn starts from the draft that was just written")
        XCTAssertNil(state["lanes"]?.objectValue?["effect_groups"])
        XCTAssertEqual(session.document.effectGroups, try savedGroups())

        _ = await session.exportEditorStateSyncingDraft()
        XCTAssertEqual(fake.writtenDrafts.count, 1, "nothing left to write")

        // The same edit when the draft cannot be written: no state, so the caller saves first.
        let (refused, other) = await open(start, head: head(["sections": .object(sections)]))
        refused.undo()
        other.storesDrafts = false
        let unsent = await refused.exportEditorStateSyncingDraft()
        XCTAssertNil(unsent)
        XCTAssertEqual(refused.document.effectGroups, try savedGroups())
    }

    // MARK: A newer version, and a refusal

    /// P9: another device saved. The creator's title stays, the settled record is taken, and nothing is a conflict.
    func testASettledRecordNeverConflictsWithTheCreatorsEdit() async throws {
        let start = try variant()
        let (session, fake) = await open(start)
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        var newer = start
        guard case var .object(goals) = try savedGroups()[0] else { return XCTFail("fixture") }
        goals["placement"] = .object(["type": .string("cover"), "start_s": .number(9), "end_s": .number(11)])
        newer["render_generation_id"] = .string("g2")
        newer["effect_groups"] = .array([.object(goals), try savedGroups()[1]])
        fake.authoritativeVariant = newer
        fake.draftSnapshot = openHead(newer, revision: 4, base: "g2")
        fake.commitErrorQueue = [.baselineConflict]
        fake.commitResponse = committed("g3", revision: 5)
        await session.save()
        XCTAssertEqual(fake.commitCount, 2)
        XCTAssertEqual(fake.lastRequest?.textElements?.first?.objectValue?["text"], .string("Lizbon'da"))
        XCTAssertEqual(session.document.textElements.first?.text, "Lizbon'da")
        XCTAssertEqual(session.convergeNotice, String(localized: "Updated to the latest version."), "nothing of hers was replaced")
        XCTAssertEqual(fake.lastRequest?.effectGroups, .replace([.object(goals), try savedGroups()[1]]))
    }

    func testMomentsMergeOneRecordAtATime() {
        func group(_ id: String, _ note: String) -> JSONValue { .object(["id": .string(id), "note": .string(note)]) }
        let a = group("a", "0"), b = group("b", "0"), c = group("c", "0")
        func merged(_ base: [JSONValue]?, _ local: [JSONValue]?, _ remote: [JSONValue]?) -> [JSONValue]? {
            NativeEditorMerge.effectGroups(base: base, local: local, remote: remote)
        }
        XCTAssertNil(merged(nil, nil, nil))
        XCTAssertEqual(merged([a, b], [a, b], [b]), [b], "untouched here: the latest")
        XCTAssertEqual(merged([a, b], [group("a", "mine"), b], [a, group("b", "theirs")]), [group("a", "mine"), group("b", "theirs")])
        XCTAssertEqual(merged([a, b], [b], [a, b]), [b], "taken out here")
        XCTAssertEqual(merged([a], [a, c], [a, b]), [a, b, c], "added on each side")
        XCTAssertEqual(merged([a, b], [a, group("b", "mine")], [a]), [a, group("b", "mine")], "changed here, gone there")
    }

    /// P10: the server's own moments are taken, every other edit stays, and the next Save goes through.
    func testARefusedMomentIsReplacedByTheServersAndTheNextSaveGoesThrough() async throws {
        for code in ["effect_group_invalid", "effect_group_version", "effect_group_foreign_media"] {
            let start = try variant()
            let (session, fake) = await open(start)
            session.updateTextContent(id: "title-1", content: "Lizbon'da")
            var newer = start
            newer["effect_groups"] = .array([try savedGroups()[1]])
            fake.authoritativeVariant = newer
            fake.draftSnapshot = openHead(newer, revision: 4)
            fake.commitThrow = EditorSaveError.effectGroups(code: code)
            await session.save()
            XCTAssertEqual(groupIDs(session.document.effectGroups), ["opening"], code)
            XCTAssertEqual(session.document.textElements.first?.text, "Lizbon'da", code)
            XCTAssertTrue(session.hasUnsavedChanges, code)
            guard case let .failed(message) = session.saveState else { return XCTFail("\(code): \(session.saveState)") }
            XCTAssertTrue(message.contains("moment"), message)
            fake.commitThrow = nil
            await session.save()
            XCTAssertEqual(fake.lastRequest?.effectGroups, .replace([try savedGroups()[1]]), code)
            XCTAssertFalse(session.hasUnsavedChanges, code)
            session.undo()
            XCTAssertEqual(groupIDs(session.document.effectGroups), ["opening"], "\(code): Undo does not bring the refused list back")
        }
    }
}
