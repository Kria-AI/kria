import XCTest
@testable import Kria

/// A clip changed with AI is one clip in the timeline. The S numbers are those of docs/pipelines/visual-asks.md, which was
/// written first. Three clips of 3 s; the change is 2.5 s long over the second one, from its first second on.
@MainActor
final class NativeShotVersionsTests: XCTestCase {
    private static let ask = "7b0b3f8a-2c5e-4f0e-9a51-0d6c1b2a3f4e"
    private static let row = "visual-" + ask

    private func session(extra: [JSONValue] = []) throws -> NativeEditorSession {
        var draft = NativeEditorUITestFixtures.montageLayout
        var payload = draft.serverSnapshot["editor_payload"]?.objectValue ?? [:]
        var sections = payload["sections"]?.objectValue ?? [:]
        sections["visual_blocks"] = .array([.object([
            "id": .string(Self.row), "kind": .string("media"), "media_kind": .string("video"), "asset_id": .string("made"),
            "src_gcs_path": .string("made.mp4"), "start_s": .number(3), "end_s": .number(5.5), "source_duration_s": .number(2.5),
            "trim_start_s": .number(0), "display_mode": .string("fullscreen"),
        ])] + extra)
        payload["sections"] = .object(sections)
        draft.serverSnapshot["editor_payload"] = .object(payload)
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["visual_blocks"] = .bool(true)
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        return NativeEditorSession(draft: draft)
    }

    private func clip(_ index: Int, in session: NativeEditorSession) -> EditorSelection {
        EditorSelection(kind: .clip, id: session.timelineClips[index].id.uuidString)
    }

    private func slot(_ index: Int, in session: NativeEditorSession) throws -> String { try XCTUnwrap(session.timelineClips[index].slotID) }

    /// Each change: when it plays, and which second of it plays first.
    private func changes(_ session: NativeEditorSession) -> [[Double]] {
        session.document.visualBlocks.filter(NativeShotVersions.isVersion).sorted { $0.startS < $1.startS }
            .map { [$0.startS, $0.endS, $0.raw["trim_start_s"]?.numberValue ?? 0] }
    }

    private func assertChanges(_ session: NativeEditorSession, _ expected: [[Double]], _ message: String = "", line: UInt = #line) {
        let found = changes(session)
        XCTAssertEqual(found.count, expected.count, message, line: line)
        for (one, other) in zip(found, expected) {
            for (a, b) in zip(one, other) { XCTAssertEqual(a, b, accuracy: 0.001, message, line: line) }
        }
    }

    func testS1TheChangeGoesWithItsClip() throws {
        let session = try session()
        session.moveClip(id: session.timelineClips[1].id, toIndex: 0)
        assertChanges(session, [[0, 2.5, 0]])
        XCTAssertNotNil(session.shotVersion(of: clip(0, in: session)))
        session.undo()
        assertChanges(session, [[3, 5.5, 0]], "one undo step takes both back")
        session.setClipTiming(clipID: try slot(0, in: session), durationS: 2)
        assertChanges(session, [[2, 4.5, 0]], "an earlier clip got shorter")
    }

    func testS2ATrimKeepsTheChangeInStepWithTheFootage() throws {
        let session = try session()
        session.setClipTiming(clipID: try slot(1, in: session), inS: 1, durationS: 2)
        assertChanges(session, [[3, 4.5, 1]], "a second off the start of both")
        session.undo()
        session.setClipTiming(clipID: try slot(1, in: session), durationS: 1.5)
        assertChanges(session, [[3, 4.5, 0]], "not over the next clip")
        session.setClipTiming(clipID: try slot(1, in: session), durationS: 3)
        assertChanges(session, [[3, 5.5, 0]], "made longer again, all of it is back")
    }

    func testS2DraggingAnEdgeTrimsTheChangeAndDraggingBackBringsItBack() throws {
        let session = try session()
        let before = session.document
        XCTAssertTrue(session.beginTrim(clipID: session.timelineClips[1].id, edge: .leading))
        session.updateTrim(by: 1)
        assertChanges(session, [[3, 4.5, 1]])
        session.updateTrim(by: 2.7)
        assertChanges(session, [], "nothing of it is left")
        session.updateTrim(by: 0.5)
        assertChanges(session, [[3, 5, 0.5]])
        session.endTrim()
        session.undo()
        XCTAssertEqual(session.document, before)
        XCTAssertTrue(session.beginTrim(clipID: session.timelineClips[0].id, edge: .trailing))
        session.updateTrim(by: -1)
        assertChanges(session, [[2, 4.5, 0]], "an earlier clip is dragged shorter")
        session.endTrim()
    }

    func testS3BothPartsOfACutClipKeepTheChange() throws {
        let session = try session()
        session.select(clip(1, in: session), seekToStart: false)
        session.currentTime = 4
        session.splitSelectedClip()
        assertChanges(session, [[3, 4, 0], [4, 5.5, 1]])
        XCTAssertEqual(Set(session.document.visualBlocks.map(\.id)), [Self.row, Self.row + "~2"])
        XCTAssertEqual(NativeShotVersions.askID(Self.row + "~2"), Self.ask)
        session.moveClip(id: session.timelineClips[2].id, toIndex: 0)
        assertChanges(session, [[0, 1.5, 1], [5, 6, 0]], "each part goes with its own clip")
    }

    func testS3ADuplicateHasTheChangeToo() throws {
        let session = try session()
        session.select(clip(1, in: session), seekToStart: false)
        session.duplicateSelectedClip()
        assertChanges(session, [[3, 5.5, 0], [6, 8.5, 0]])
    }

    func testS4TheChangeGoesWithADeletedClipAndComesBackWithIt() throws {
        let session = try session()
        XCTAssertTrue(session.deleteSelection(clip(1, in: session)))
        assertChanges(session, [])
        XCTAssertTrue(session.document.deletions.contains(EditorDeletion(kind: "visual_block", id: Self.row)), "the server hears of it")
        session.undo()
        assertChanges(session, [[3, 5.5, 0]])
    }

    func testS5TheOriginalIsBackAtOnceAndSoIsTheChange() throws {
        let session = try session()
        let before = session.document, id = try slot(1, in: session)
        XCTAssertTrue(session.showOriginalShot(slotID: id))
        assertChanges(session, [])
        XCTAssertEqual(session.document.clips, before.clips, "her own clip is as it was")
        XCTAssertTrue(session.canShowShotVersionAgain(clip(1, in: session)))
        XCTAssertFalse(session.canShowShotVersionAgain(clip(0, in: session)))
        session.undo()
        XCTAssertEqual(session.document, before, "one undo step")

        XCTAssertTrue(session.showOriginalShot(slotID: id))
        session.moveClip(id: session.timelineClips[1].id, toIndex: 0)
        XCTAssertTrue(session.showShotVersionAgain(slotID: id))
        assertChanges(session, [[0, 2.5, 0]], "over the clip where it is now")
        XCTAssertFalse(session.document.deletions.contains(EditorDeletion(kind: "visual_block", id: Self.row)))
    }

    func testN9AIVersionsDoNotUseUpHerVisuals() throws {
        func row(_ id: String) -> JSONValue {
            .object(["id": .string(id), "kind": .string("media"), "media_kind": .string("image"), "asset_id": .string("own"),
                     "src_gcs_path": .string("own.jpg"), "start_s": .number(0), "end_s": .number(1),
                     "display_mode": .string("overlay")])
        }
        let versions = (0..<25).map { row(($0 < 20 ? "visual-" : "graphic-") + UUID().uuidString.lowercased()) }
        XCTAssertEqual(NativeShotVersions.room(try session(extra: versions).document), 20)
        let full = try session(extra: versions + (0..<20).map { row("own-\($0)") })
        XCTAssertEqual(full.document.visualBlocks.count, 46)
        XCTAssertFalse(NativeShotVersions.hasRoom(full.document))
    }

    func testS6OnlyAChangeThatFitsItsClipIsShownAsTheClip() throws {
        let own: JSONValue = .object(["id": .string("photo"), "kind": .string("media"), "media_kind": .string("image"), "asset_id": .string("own"),
                                      "src_gcs_path": .string("own.jpg"), "start_s": .number(0), "end_s": .number(1), "display_mode": .string("fullscreen")])
        let session = try session(extra: [own])
        XCTAssertEqual(session.timelineItems.filter { $0.kind == .visualBlock }.map(\.id), ["photo"])
        XCTAssertEqual(session.shotVersionItem(slotID: try slot(1, in: session))?.start ?? -1, 3, accuracy: 0.001)
    }

    func testS6TheClipShowsTheChangeAlsoWhenOnlyTheFinishedVideoIsThere() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".mp4")
        try Data("made".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        let session = try self.session()
        let id = try slot(1, in: session), finished = URL(fileURLWithPath: "/finished.mp4")
        XCTAssertTrue(session.showOriginalShot(slotID: id))
        try session.placeFixtureVersion(id: Self.row, slotID: id, file: file)
        func pictures() -> [URL] {
            NativeTimelineContent(session: session, snapshot: nil, rendered: finished, sources: [:], items: session.timelineItems)
                .pictures[clip(1, in: session)]?.map(\.url) ?? []
        }
        XCTAssertEqual(pictures(), [finished, file])
        XCTAssertTrue(session.showOriginalShot(slotID: id))
        XCTAssertEqual(pictures(), [finished])
    }
}
