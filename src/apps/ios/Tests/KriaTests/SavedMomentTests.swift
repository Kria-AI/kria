import XCTest
@testable import Kria

/// KRI-1819: the inspector of a generated moment. The I numbers are those of "The inspector" in
/// docs/pipelines/video-groups.md. `saved_moments.json` is what the real routes answered to these steps;
/// `test_effect_group_inspector_iphone.py` checks that they still do.
@MainActor
final class SavedMomentTests: XCTestCase {
    override func tearDown() { NativeEditorURLProtocol.handler = nil; super.tearDown() }

    private struct Step { let path: String; let body: JSONValue?; let status: Int; let answer: JSONValue; let draft, touched: [String: JSONValue] }

    private func recorded() throws -> [String: JSONValue] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "saved_moments", withExtension: "json"))
        return try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: url))
    }

    private func step(_ name: String) throws -> Step {
        let value = try XCTUnwrap(recorded()["steps"]?.objectValue?[name]?.objectValue, name)
        return Step(path: value["path"]?.stringValue ?? "", body: value["body"], status: Int(value["status"]?.numberValue ?? 0),
                    answer: try XCTUnwrap(value["answer"]), draft: value["draft"]?.objectValue ?? [:], touched: value["touched"]?.objectValue ?? [:])
    }

    private func moments(_ value: JSONValue) throws -> SavedMoments {
        try JSONDecoder().decode(SavedMoments.self, from: JSONEncoder().encode(value))
    }

    private func moments(_ name: String) throws -> SavedMoments { try moments(step(name).answer) }

    /// Answers in memory, one listing and one outcome for each change.
    private final class Server: SavedMomentClient, @unchecked Sendable {
        var listing: SavedMoments
        var outcomes: [Result<SavedMoments, Error>] = []
        var sent: [(MomentChange, Int?)] = []
        var reads = 0
        var onRead: (@MainActor (Int) async -> Void)?
        init(_ listing: SavedMoments) { self.listing = listing }

        func savedMoments(itemID: String) async throws -> SavedMoments {
            reads += 1
            let answer = listing
            await onRead?(reads)
            return answer
        }

        func changeMoment(itemID: String, moment: String, _ change: MomentChange, seen: SavedMoments) async throws -> SavedMoments {
            sent.append((change, seen.draftRevision))
            let answer = try outcomes.removeFirst().get()
            listing = answer
            return answer
        }
    }

    private func coordinator(_ server: Server, settles: Bool = true, changed: @escaping () -> Void = {}) async -> SavedMomentCoordinator {
        let made = SavedMomentCoordinator()
        made.configure(.init(client: server, itemID: "item", settle: { settles }, draftChanged: { changed() }))
        await made.load()
        return made
    }

    // MARK: The wire

    /// Every change goes to its own route with the body the real server took, and its answer is read whole.
    func testEachChangeSendsWhatTheServerWasRecordedWith() async throws {
        let api = NativeEditorTestSupport.api()
        let take = try XCTUnwrap(moments("candidate").moments.first { $0.id == "goals" }?.candidates.first?.id)
        let first = try XCTUnwrap(moments("accepted").moments.first { $0.id == "goals" }?.takes.first { $0.state == .earlier }?.id)
        let changes: [(String, String, String, MomentChange)] = [
            ("recoloured", "listed", "opening", .patch(part: "title", ["color": .string("#FFCC00")])),
            ("hidden", "recoloured", "opening", .patch(part: "title", ["visible": .bool(false)])),
            ("undone", "hidden", "opening", .undo),
            ("accepted", "candidate", "goals", .accept(take: take)),
            ("restored", "accepted", "goals", .accept(take: first)),
            ("rejected", "restored", "goals", .reject(take: take)),
        ]
        for (name, seen, moment, change) in changes {
            let step = try step(name)
            var asked: (method: String?, path: String?, body: JSONValue?)
            NativeEditorURLProtocol.handler = { request in
                asked = (request.httpMethod, request.url?.path, try? JSONDecoder().decode(JSONValue.self, from: NativeEditorTestSupport.bodyData(request)))
                return (step.status, try JSONEncoder().encode(step.answer))
            }
            let answer = try await api.changeMoment(itemID: "item", moment: moment, change, seen: moments(seen))
            XCTAssertEqual(asked.path, "/plan-items/item/effect-groups" + step.path, name)
            XCTAssertEqual(asked.body, step.body, name)
            if case .patch = change { XCTAssertEqual(asked.method, "PATCH", name) } else { XCTAssertEqual(asked.method, "POST", name) }
            XCTAssertEqual(answer, try moments(step.answer), name)
        }
        let refusal = try step("stale")
        NativeEditorURLProtocol.handler = { _ in (refusal.status, try JSONEncoder().encode(refusal.answer)) }
        do {
            _ = try await api.changeMoment(itemID: "item", moment: "opening", .undo, seen: moments("listed"))
            XCTFail("a stale change is refused")
        } catch { XCTAssertTrue(CutawayProblem(error).message.hasPrefix("This part of the moment changed"), "\(error)") }
    }

    /// The parts, fields and reasons of the recorded listing, and which row opens which moment.
    func testTheListingSaysWhatEachPartAllows() throws {
        let listing = try moments("candidate")
        let opening = try XCTUnwrap(listing.moments.first { $0.id == "opening" }), goals = try XCTUnwrap(listing.moments.first { $0.id == "goals" })
        let title = try XCTUnwrap(opening.parts.first { $0.id == "title" }), picture = try XCTUnwrap(opening.parts.first { $0.id == "picture" })
        XCTAssertEqual(title.fields["text"], .init(edit: .local, value: .string("Lizbon"), reason: nil))
        XCTAssertEqual(picture.fields["image"]?.edit, .newTake)
        XCTAssertEqual(picture.fields["scale"]?.reason, "full_screen")
        XCTAssertEqual(SavedMoment.selection(lane: title.lane, row: title.rowID), EditorSelection(kind: .text, id: "title-1"))
        XCTAssertEqual(goals.takes.map(\.state), [.active, .candidate])
        XCTAssertNotNil(goals.cutawayID)
    }

    /// I2, I3: words this build does not know close a field and never lose the list.
    func testALaterServerStillOpens() throws {
        let later: JSONValue = .object([
            "draft_revision": .null, "base_generation": .string("g1"), "extra": .bool(true),
            "groups": .array([.object([
                "group_id": .string("a"), "kind": .string("hologram"), "locale": .null, "takes": .array([
                    .object(["take_id": .string("t"), "asset_id": .string("v"), "state": .string("melting"), "available": .bool(true)])]),
                "children": .array([.object([
                    "child_id": .string("x"), "role": .string("aura"), "lane": .string("aura_lane"), "row_id": .string("r"), "hidden": .bool(false),
                    "fields": .object(["glow": .object(["edit": .string("someday"), "value": .number(1), "reason": .string("later")])])])]),
            ])]),
        ])
        let part = try XCTUnwrap(moments(later).moments.first?.parts.first)
        XCTAssertEqual(part.fields["glow"]?.edit, .unavailable)
        XCTAssertEqual(try moments(later).moments.first?.takes.first?.state, .unrecognized)
        XCTAssertNil(SavedMoment.selection(lane: part.lane, row: part.rowID))
        XCTAssertNotNil(MomentText.reason("later"), "an unknown reason still says something")
        XCTAssertNil(MomentText.reason("not_this_layer"))
    }

    // MARK: One change at a time

    /// I4: what the phone has not stored goes first; when that fails nothing is sent.
    func testNothingIsSentWhenTheEditorsOwnEditCannotBeStored() async throws {
        let server = Server(try moments("listed"))
        let moments = await coordinator(server, settles: false)
        await moments.send(.patch(part: "title", ["color": .string("#FFCC00")]), to: "opening")
        XCTAssertTrue(server.sent.isEmpty)
        XCTAssertNotNil(moments.problem)
        XCTAssertNil(moments.sending)
    }

    /// I5: the title changed elsewhere after she opened the panel, so her tap is not sent and she sees the newer title.
    func testAPartThatChangedElsewhereIsShownAndNotOverwritten() async throws {
        let server = Server(try moments("listed"))
        var reloads = 0
        let moments = await coordinator(server) { reloads += 1 }
        server.listing = try self.moments("recoloured")
        await moments.send(.patch(part: "title", ["color": .string("#112233")]), to: "opening", shown: ["color": .null])
        XCTAssertTrue(server.sent.isEmpty)
        XCTAssertEqual(moments.moment("opening")?.parts.first { $0.id == "title" }?.fields["color"]?.value, .string("#FFCC00"))
        XCTAssertNotNil(moments.problem)
        XCTAssertEqual(reloads, 1)
    }

    /// I5: another field of the same part may have changed; hers still goes, on the newest revision.
    func testAChangeGoesOnTopOfAnotherFieldsChange() async throws {
        let server = Server(try moments("listed"))
        let moments = await coordinator(server)
        server.listing = try self.moments("recoloured")
        server.outcomes = [.success(try self.moments("hidden"))]
        await moments.send(.patch(part: "title", ["visible": .bool(false)]), to: "opening", shown: ["visible": .bool(true)])
        XCTAssertEqual(server.sent.map(\.1), [try self.moments("recoloured").draftRevision])
        XCTAssertNil(moments.problem)
        XCTAssertEqual(moments.moment("opening")?.parts.first { $0.id == "title" }?.hidden, true)
    }

    /// I5: the server's own refusal reloads the list and the draft and is never sent again.
    func testARefusedChangeReloads() async throws {
        let server = Server(try moments("listed"))
        var reloads = 0
        let moments = await coordinator(server) { reloads += 1 }
        server.outcomes = [.failure(CutawayProblem.refused(code: "effect_group_child_changed", message: "It changed."))]
        await moments.send(.patch(part: "title", ["color": .string("#112233")]), to: "opening")
        XCTAssertEqual(server.sent.count, 1)
        XCTAssertEqual(moments.problem, "It changed.")
        XCTAssertEqual(reloads, 1)
        XCTAssertNil(moments.sending)
    }

    /// I6: only the answer was lost. The repeat finds the part changed, by this very tap, and says nothing.
    func testALostAnswerIsAskedOnceMoreAndIsNoError() async throws {
        let server = Server(try moments("listed"))
        let moments = await coordinator(server)
        server.outcomes = [.failure(URLError(.networkConnectionLost)),
                           .failure(CutawayProblem.refused(code: "effect_group_child_changed", message: "It changed."))]
        await moments.send(.patch(part: "title", ["color": .string("#FFCC00")]), to: "opening")
        XCTAssertEqual(server.sent.count, 2)
        XCTAssertEqual(server.sent[0].1, server.sent[1].1, "the same request")
        XCTAssertNil(moments.problem)
    }

    /// I7, I8: a finished version waits until she uses it, and is found from the editor.
    func testAFinishedVersionWaitsUntilItIsUsed() async throws {
        let server = Server(try moments("candidate"))
        let moments = await coordinator(server)
        XCTAssertEqual(moments.waiting, "goals")
        let take = try XCTUnwrap(moments.moment("goals")?.candidates.first)
        server.outcomes = [.success(try self.moments("accepted"))]
        await moments.send(.accept(take: take.id), to: "goals")
        XCTAssertNil(moments.waiting)
        XCTAssertEqual(moments.moment("goals")?.takes.first { $0.state == .active }?.id, take.id)
    }

    /// I10: a read that began before a change, and any answer for a video that was closed, is dropped.
    func testAnOlderReadNeverReplacesANewerAnswer() async throws {
        let server = Server(try moments("listed"))
        let moments = await coordinator(server)
        server.outcomes = [.success(try self.moments("recoloured"))]
        var nested = false
        server.onRead = { _ in
            guard !nested else { return }
            nested = true
            await moments.send(.patch(part: "title", ["color": .string("#FFCC00")]), to: "opening")
        }
        await moments.load()
        XCTAssertEqual(moments.listing, try self.moments("recoloured"))
        server.onRead = { _ in moments.clear() }
        await moments.load()
        XCTAssertNil(moments.listing)
    }

    /// I10: a video closed while a change is on its way does not leave the next one waiting for that change.
    func testAChangeLeftBehindDoesNotBlockTheNextVideo() async throws {
        let server = Server(try moments("listed")), next = Server(try moments("listed"))
        let moments = await coordinator(server)
        server.onRead = { _ in
            moments.clear()
            moments.configure(.init(client: next, itemID: "next", settle: { true }, draftChanged: {}))
            await moments.load()
        }
        await moments.send(.undo, to: "opening")
        XCTAssertTrue(server.sent.isEmpty)
        XCTAssertNil(moments.sending)
        XCTAssertEqual(moments.listing, next.listing)
        next.outcomes = [.success(try self.moments("recoloured"))]
        await moments.send(.patch(part: "title", ["color": .string("#FFCC00")]), to: "opening")
        XCTAssertEqual(next.sent.count, 1)
        XCTAssertEqual(moments.listing, try self.moments("recoloured"))
    }

    // MARK: The draft

    private func variant() throws -> [String: JSONValue] {
        var variant: [String: JSONValue] = [
            "variant_id": .string("initial"), "render_generation_id": .string("g1"), "render_status": .string("ready"),
            "duration_s": .number(20), "output_url": .string("https://example.com/out.mp4"), "resolved_archetype": .string("subtitled"),
            "base_video_path": .string("base.mp4"),
            "editor_capabilities": .object(["timeline": .bool(false), "text_elements": .bool(true), "mix": .bool(true), "overlays": .bool(true), "sfx": .bool(true)]),
        ]
        variant.merge(try XCTUnwrap(recorded()["opened"]?.objectValue)) { $1 }
        return variant
    }

    private func head(_ lanes: [String: JSONValue], touched: [String: JSONValue] = [:], revision: Int, jobID: String) -> DraftSnapshot {
        DraftSnapshot(draftID: "d\(revision)", itemID: "item", variantKey: "initial", draftRevision: revision, snapshotHash: "h\(revision)",
            etag: "e\(revision)", baseJobID: jobID, baseGenerationID: "g1",
            snapshot: ["kind": .string("editor"), "schema_version": .number(2), "edit_format": .string("subtitled"),
                       "editor_payload": .object(touched.merging(["base_generation": .string("g1"), "sections": .object(lanes)]) { $1 })],
            canUndo: true, createdAt: .now, headCurrent: true)
    }

    private func open() async throws -> (NativeEditorSession, EditorCommitSpy, String) {
        let jobID = UUID().uuidString, variant = try variant()
        let fake = EditorCommitSpy(draftSnapshot: head(try XCTUnwrap(recorded()["opened"]?.objectValue), revision: 3, jobID: jobID), authoritativeVariant: variant,
            commitResponse: nil)
        fake.storesDrafts = true
        let project = ProjectSummary(id: UUID(), title: "Chat", status: .ready, updatedAt: .now, posterURL: nil, outputVariantID: "initial",
            runtimeVersion: 2, activeJobID: UUID(uuidString: jobID), activePlanItemID: "item")
        let session = NativeEditorSession(project: project)
        await session.load(project: project, api: fake)
        return (session, fake, jobID)
    }

    /// I4: a title moved by hand is in the draft before a change is sent, next to every other row, and nothing is saved.
    func testAMoveByHandIsStoredBeforeAMomentChanges() async throws {
        let (session, fake, _) = try await open()
        let untouched = fake.draftSnapshot
        let clean = await session.storeMomentLanes()
        XCTAssertTrue(clean)
        XCTAssertEqual(fake.draftSnapshot.draftRevision, untouched.draftRevision, "nothing to store writes nothing")
        session.updateTextContent(id: "title-1", content: "Lizbon'da")
        let stored = await session.storeMomentLanes()
        XCTAssertTrue(stored)
        let payload = fake.draftSnapshot.snapshot["editor_payload"]?.objectValue?["sections"]?.objectValue
        let texts = payload?["text_elements"]?.arrayValue?.compactMap { $0.objectValue?["text"]?.stringValue }
        XCTAssertEqual(texts?.contains("Lizbon'da"), true)
        XCTAssertEqual(payload?["media_overlays"], untouched.snapshot["editor_payload"]?.objectValue?["sections"]?.objectValue?["media_overlays"])
        XCTAssertNil(fake.lastRequest, "no Save")
        XCTAssertTrue(session.hasUnsavedChanges)
    }

    /// I9: the server's answer lands in the open editor as the draft has it: one moment's title, and nothing else.
    func testAChangedMomentIsWhatTheEditorShows() async throws {
        let (session, fake, jobID) = try await open()
        let before = session.document
        fake.draftSnapshot = head(try step("recoloured").draft, touched: try step("recoloured").touched, revision: 5, jobID: jobID)
        await session.synchronizePromptRevision()
        XCTAssertEqual(session.document.textElements.first { $0.id == "title-1" }?.raw["color"], .string("#FFCC00"))
        // The server leaves empty and default values out of the rows it writes again.
        let defaults: [String: JSONValue] = ["effect": .string("static"), "alignment": .string("center"), "behind_subject": .bool(false), "removed": .bool(false)]
        func others(_ document: EditorDocument) -> [[String: JSONValue]] {
            document.textElements.filter { $0.id != "title-1" }.map { $0.raw.filter { $0.value != .null && defaults[$0.key] != $0.value } }
        }
        XCTAssertEqual(others(session.document), others(before))
        XCTAssertEqual(session.document.mediaOverlays, before.mediaOverlays)
        XCTAssertEqual(session.document.soundEffects, before.soundEffects)
        fake.draftSnapshot = head(try step("hidden").draft, touched: try step("hidden").touched, revision: 6, jobID: jobID)
        await session.synchronizePromptRevision()
        XCTAssertNil(session.document.textElements.first { $0.id == "title-1" })
        fake.draftSnapshot = head(try step("undone").draft, touched: try step("undone").touched, revision: 7, jobID: jobID)
        await session.synchronizePromptRevision()
        XCTAssertEqual(session.document.textElements.first { $0.id == "title-1" }?.raw["color"], .string("#FFCC00"))
        XCTAssertEqual(session.document.mediaOverlays, before.mediaOverlays)
    }
}
