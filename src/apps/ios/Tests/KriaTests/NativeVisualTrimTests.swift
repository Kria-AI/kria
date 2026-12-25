import XCTest
@testable import Kria

/// KRI-1769 slice 1: Visuals Trim. A placed uploaded video picks which source seconds play through the clip's
/// Range editor and bounds; its Timing (where and how long it shows) stays the placement's own. Written before
/// the code, from the ways it could fail:
/// 1. the trim lands on every placement of the same asset instead of the selected one;
/// 2. a slide past the end of the source is written (the server refuses the Save, the render freezes);
/// 3. Trim moves where or how long the visual shows, or a length change slips through as a hidden Timing edit;
/// 4. an explicit source end stays put, so the playing window shrinks into a freeze after a slide;
/// 5. one slide is more or less than one undo step;
/// 6. switching Overlay / Fullscreen or a Save/reopen drops the trim;
/// 7. a photo, a montage block, a scene the take pauses for or a read-only lane is offered Trim.
@MainActor
final class NativeVisualTrimTests: XCTestCase {
    private let cardA = EditorSelection(kind: .mediaOverlay, id: "card-a")
    private let cardB = EditorSelection(kind: .mediaOverlay, id: "card-b")
    private let paper = EditorSelection(kind: .visualBlock, id: "paper-media")

    private func overlay(_ id: String, kind: String = "video", start: Double, end: Double,
                         extra: [String: JSONValue] = [:]) -> JSONValue {
        var row: [String: JSONValue] = [
            "id": .string(id), "kind": .string(kind), "src_gcs_path": .string("uploads/same-asset.mp4"),
            "start_s": .number(start), "end_s": .number(end), "display_mode": .string("pip"),
            "x_frac": .number(0.5), "y_frac": .number(0.4), "scale": .number(0.35),
        ]
        if kind == "video" { row["clip_duration_s"] = .number(5) }
        row.merge(extra) { _, new in new }
        return .object(row)
    }

    /// The caption-visuals fixture (a 4 s uploaded video placed 1 s to 3 s as a visual block) plus two placements of
    /// one 5 s uploaded video, a photo, a scene the take pauses for and a montage block.
    private func session(visualBlocksEditable: Bool = true) -> NativeEditorSession {
        var draft = NativeEditorUITestFixtures.captionVisuals
        var payload = draft.serverSnapshot["editor_payload"]?.objectValue ?? [:]
        var sections = payload["sections"]?.objectValue ?? [:]
        sections["media_overlays"] = .array([
            overlay("card-a", start: 0.5, end: 1.5),
            overlay("card-b", start: 2, end: 3, extra: ["clip_trim_start_s": .number(1), "clip_trim_end_s": .number(3)]),
            overlay("card-photo", kind: "image", start: 0, end: 1),
            overlay("scene", start: 3, end: 3.5, extra: ["display_mode": .string("segment")]),
        ])
        var blocks = sections["visual_blocks"]?.arrayValue ?? []
        blocks.append(.object(["id": .string("montage"), "kind": .string("montage"), "version": .number(1),
                               "start_s": .number(0), "end_s": .number(1), "shots": .array([])]))
        sections["visual_blocks"] = .array(blocks)
        payload["sections"] = .object(sections)
        draft.serverSnapshot["editor_payload"] = .object(payload)
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["media_overlays"] = .bool(true)
        caps["visual_blocks"] = .bool(visualBlocksEditable)
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        return NativeEditorSession(draft: draft)
    }

    private func raw(_ selection: EditorSelection, in session: NativeEditorSession) throws -> [String: JSONValue] {
        try XCTUnwrap(session.visualRaw(selection))
    }

    func testTrimSlidesOnlyTheSelectedPlacementAndKeepsItsTiming() throws {
        let session = session()
        let original = session.document
        XCTAssertNil(session.sourceWindowBlockedReason(for: cardA))

        XCTAssertTrue(session.setSourceWindow(for: cardA, .init(start: 2, length: 1), rate: 1, sourceDuration: 5))
        let trimmed = try XCTUnwrap(session.mediaOverlay(id: "card-a"))
        XCTAssertEqual(trimmed.raw["clip_trim_start_s"]?.numberValue ?? -1, 2, accuracy: 0.000_001)
        XCTAssertEqual(trimmed.startS, 0.5, accuracy: 0.000_001, "Trim never moves where the visual shows")
        XCTAssertEqual(trimmed.endS, 1.5, accuracy: 0.000_001, "Trim never changes how long the visual shows")
        XCTAssertEqual(session.mediaOverlay(id: "card-b"), original.mediaOverlays.first { $0.id == "card-b" },
                       "another placement of the same asset keeps its own trim")

        session.undo()
        XCTAssertEqual(session.document, original, "one slide is one undo step")
    }

    func testTrimRefusesASlidePastTheSourceAndAnyLengthChange() throws {
        let session = session()
        let original = session.document
        XCTAssertFalse(session.setSourceWindow(for: cardA, .init(start: 4.5, length: 1), rate: 1, sourceDuration: 5),
                       "4.5 s + 1 s runs past a 5 s source")
        XCTAssertFalse(session.setSourceWindow(for: cardA, .init(start: 1, length: 0.5), rate: 1, sourceDuration: 5),
                       "a shorter window is a Timing change, not a Trim")
        XCTAssertFalse(session.setSourceWindow(for: paper, .init(start: 2.5, length: 2), rate: 1, sourceDuration: 4),
                       "the visual block's 2 s placement cannot start after 2 s of a 4 s source")
        XCTAssertEqual(session.document, original)
    }

    func testAnExplicitSourceEndMovesWithTheStart() throws {
        let session = session()
        XCTAssertTrue(session.setSourceWindow(for: cardB, .init(start: 2, length: 1), rate: 1, sourceDuration: 5))
        var card = try raw(cardB, in: session)
        XCTAssertEqual(card["clip_trim_start_s"]?.numberValue ?? -1, 2, accuracy: 0.000_001)
        XCTAssertEqual(card["clip_trim_end_s"]?.numberValue ?? -1, 4, accuracy: 0.000_001, "the end moves by the same second")

        XCTAssertTrue(session.setSourceWindow(for: cardB, .init(start: 3.5, length: 1), rate: 1, sourceDuration: 5))
        card = try raw(cardB, in: session)
        XCTAssertEqual(card["clip_trim_end_s"]?.numberValue ?? -1, 5, accuracy: 0.000_001, "the end stops at the end of the source")

        XCTAssertTrue(session.setSourceWindow(for: paper, .init(start: 1.25, length: 2), rate: 1, sourceDuration: 4))
        let block = try raw(paper, in: session)
        XCTAssertEqual(block["trim_start_s"]?.numberValue ?? -1, 1.25, accuracy: 0.000_001)
        XCTAssertNil(block["trim_end_s"], "no explicit end appears where there was none")
        let placed = try XCTUnwrap(session.document.visualBlocks.first { $0.id == "paper-media" })
        XCTAssertEqual(placed.startS, 1, accuracy: 0.000_001)
        XCTAssertEqual(placed.endS, 3, accuracy: 0.000_001)
    }

    func testTrimSurvivesDisplayModeSwitchesAndReopen() throws {
        let session = session()
        XCTAssertTrue(session.setSourceWindow(for: paper, .init(start: 1.5, length: 2), rate: 1, sourceDuration: 4))
        XCTAssertTrue(session.setSourceWindow(for: cardA, .init(start: 3, length: 1), rate: 1, sourceDuration: 5))
        session.setVisualBlockDisplayMode(id: "paper-media", mode: "fullscreen")
        session.setMediaOverlayDisplayMode(id: "card-a", mode: "fullscreen")
        XCTAssertEqual(try raw(paper, in: session)["display_mode"], .string("fullscreen"))
        XCTAssertEqual(try raw(cardA, in: session)["display_mode"], .string("fullscreen"))
        XCTAssertEqual(try raw(paper, in: session)["trim_start_s"]?.numberValue ?? -1, 1.5, accuracy: 0.000_001)
        XCTAssertEqual(try raw(cardA, in: session)["clip_trim_start_s"]?.numberValue ?? -1, 3, accuracy: 0.000_001)

        let reopened = EditorDocument(snapshot: session.document.encodeSnapshot())
        XCTAssertEqual(reopened.visualBlocks.first { $0.id == "paper-media" }?.raw["trim_start_s"], .number(1.5))
        XCTAssertEqual(reopened.mediaOverlays.first { $0.id == "card-a" }?.raw["clip_trim_start_s"], .number(3))
    }

    func testOnlyAPlacedUploadedVideoOnAnEditableLaneIsOfferedTrim() throws {
        let session = session()
        XCTAssertNil(session.sourceWindowBlockedReason(for: paper))
        for id in ["card-photo", "scene"] {
            let selection = EditorSelection(kind: .mediaOverlay, id: id)
            XCTAssertNotNil(session.sourceWindowBlockedReason(for: selection), id)
            XCTAssertFalse(session.setSourceWindow(for: selection, .init(start: 0.5, length: 1), rate: 1, sourceDuration: 5), id)
        }
        let montage = EditorSelection(kind: .visualBlock, id: "montage")
        XCTAssertNotNil(session.sourceWindowBlockedReason(for: montage))
        XCTAssertFalse(session.setSourceWindow(for: montage, .init(start: 0.5, length: 1), rate: 1, sourceDuration: 5))

        let readOnly = self.session(visualBlocksEditable: false)
        XCTAssertNotNil(readOnly.sourceWindowBlockedReason(for: paper))
        XCTAssertFalse(readOnly.setSourceWindow(for: paper, .init(start: 1, length: 2), rate: 1, sourceDuration: 4))
    }

    // KRI-1769: an overlay's Timing stops where its trimmed source runs out, as a visual block's does. Written before
    // the code, from the ways it could fail:
    // 1. a placement longer than the source left after its trim start is kept, so the card holds its last frame;
    // 2. an explicit trim end is ignored and the cap uses the whole source;
    // 3. the cap ignores the card's speed (2x plays the same seconds in half the time);
    // 4. a photo, which has no source to run out, is capped;
    // 5. the timeline drag (`setVisualTiming`) takes another path and still writes the longer placement.

    func testAnOverlayLastsNoLongerThanTheSourceLeftAfterItsTrimStart() throws {
        let session = session()
        XCTAssertTrue(session.setSourceWindow(for: cardA, .init(start: 3, length: 1), rate: 1, sourceDuration: 5))
        session.setMediaOverlayTiming(id: "card-a", endS: 4.5)
        let card = try XCTUnwrap(session.mediaOverlay(id: "card-a"))
        XCTAssertEqual(card.startS, 0.5, accuracy: 0.000_001)
        XCTAssertEqual(card.endS, 2.5, accuracy: 0.000_001, "2 s of the 5 s source are left after 3 s")

        session.setMediaOverlayTiming(id: "card-b", endS: 5)
        let explicitEnd = try XCTUnwrap(session.mediaOverlay(id: "card-b"))
        XCTAssertEqual(explicitEnd.endS, 4, accuracy: 0.000_001, "the trim plays 1 s to 3 s, so 2 s from its 2 s start")
    }

    func testAFasterOverlayRunsOutSoonerAndAPhotoIsNotCapped() throws {
        var draft = NativeEditorUITestFixtures.captionVisuals
        var payload = draft.serverSnapshot["editor_payload"]?.objectValue ?? [:]
        var sections = payload["sections"]?.objectValue ?? [:]
        sections["media_overlays"] = .array([
            overlay("fast", start: 0, end: 0.5, extra: ["clip_trim_start_s": .number(3), "playback_rate": .number(2)]),
            overlay("photo", kind: "image", start: 0, end: 1),
        ])
        payload["sections"] = .object(sections)
        draft.serverSnapshot["editor_payload"] = .object(payload)
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["media_overlays"] = .bool(true)
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        let session = NativeEditorSession(draft: draft)

        session.setMediaOverlayTiming(id: "fast", endS: 3)
        XCTAssertEqual(try XCTUnwrap(session.mediaOverlay(id: "fast")).endS, 1, accuracy: 0.000_001,
                       "2 s of source at 2x last 1 s")
        session.setMediaOverlayTiming(id: "photo", endS: 3)
        XCTAssertEqual(try XCTUnwrap(session.mediaOverlay(id: "photo")).endS, 3, accuracy: 0.000_001)
    }

    func testDraggingAnOverlayEndStopsWhereItsSourceRunsOut() throws {
        let session = session()
        XCTAssertTrue(session.setSourceWindow(for: cardA, .init(start: 4, length: 1), rate: 1, sourceDuration: 5))
        session.setVisualTiming(cardA, outputTime: session.timelineProjection.projectBaseTime(3.5), isStart: false)
        XCTAssertEqual(try XCTUnwrap(session.mediaOverlay(id: "card-a")).endS, 1.5, accuracy: 0.000_001,
                       "1 s of source is left after 4 s, so the 0.5 s start can end at 1.5 s at most")
    }
}
