import XCTest
@testable import Kria

/// A creator photo changes between a full-screen cut and an overlay (document math only; the flow is the
/// `testCreatorPhotoSwitchesBetweenFullScreenAndOverlayWithUndoAndSave` XCUITest). Each test targets a listed failure mode.
///
/// Time ripple: a lane that starts at the insertion boundary stays behind; a lane crossing the boundary moves its start;
/// a lane before it moves; the music bed moves with the lanes; a zero length changes anything; a removal leaves a lane
/// after the cut where it was; a lane inside the removed window keeps a length.
/// Cut to overlay: the overlay's window is not the cut's window; it runs past the shortened video; a photo that was the
/// last cut (nothing left under it) is offered; the only clip is offered; a split-screen or Talking document is offered;
/// the slot is deleted on Save only when the server knows it; its deletion is written twice; the overlay is shorter than a clip may be.
/// Overlay to cut: the still is not the overlay's length; a clip the overlay starts inside is lost, or its two parts
/// do not add up to it; an overlay that starts a hair inside a clip cuts a sliver; an overlay past the end of the
/// video lands anywhere but the end; the overlay stays in the document; the block's deletion is not recorded for Save.
/// Round trip: the cuts, their order and the lanes after them do not come back as they were.
@MainActor
final class NativePhotoPlacementTests: XCTestCase {
    private func video(_ id: String, _ seconds: Double, clipIndex: Int = 0) -> EditorTimelineSlot {
        EditorTimelineSlot(id: id, clipIndex: clipIndex, inS: 0, durationS: seconds, raw: ["media_kind": .string("video"), "source_duration_s": .number(30)])
    }

    private func photo(_ id: String, _ seconds: Double, clipIndex: Int = 1) -> EditorTimelineSlot {
        EditorTimelineSlot(id: id, clipIndex: clipIndex, inS: 0, durationS: seconds, raw: ["media_kind": .string("image")])
    }

    private func block(_ id: String, _ start: Double, _ end: Double) -> EditorVisualBlock {
        EditorVisualBlock(id: id, kind: "media", startS: start, endS: end, raw: ["media_kind": .string("image"), "asset_id": .string("asset")])
    }

    private func effect(_ id: String, _ start: Double, _ end: Double) -> EditorCameraEffect { EditorCameraEffect(id: id, startS: start, endS: end) }

    func testInsertedTimeMovesWhatStartsAtOrAfterTheBoundaryAndExtendsWhatCrosses() {
        var document = EditorDocument(clips: [video("a", 4)], cameraEffects: [
            effect("before", 0, 1), effect("ends-at", 1, 2), effect("starts-at", 2, 3), effect("crosses", 1.5, 2.5), effect("after", 3, 4)])
        NativeSplitTimelineRebase.insertTime(at: 2, length: 1, into: &document)
        let byID = Dictionary(uniqueKeysWithValues: document.cameraEffects.map { ($0.id, ($0.startS, $0.endS)) })
        XCTAssertEqual(byID["before"]!.0, 0); XCTAssertEqual(byID["before"]!.1, 1)
        XCTAssertEqual(byID["starts-at"]!.0, 3); XCTAssertEqual(byID["starts-at"]!.1, 4)
        XCTAssertEqual(byID["crosses"]!.0, 1.5); XCTAssertEqual(byID["crosses"]!.1, 3.5)
        XCTAssertEqual(byID["ends-at"]!.0, 1); XCTAssertEqual(byID["ends-at"]!.1, 3, "an end on the boundary is a boundary point: right-biased like the projection")
        XCTAssertEqual(byID["after"]!.0, 4); XCTAssertEqual(byID["after"]!.1, 5)
        var untouched = document
        NativeSplitTimelineRebase.insertTime(at: 2, length: 0, into: &untouched)
        XCTAssertEqual(untouched, document)
    }

    func testCutToOverlayKeepsTheWindowAndLaneAfterTheCutFollowsTheRipple() throws {
        var document = EditorDocument(clips: [video("a", 2), photo("p", 1.5), video("b", 3, clipIndex: 2)],
                                      cameraEffects: [effect("on-a", 0, 1), effect("on-b", 4, 5)])
        let move = try XCTUnwrap(NativeEditorSession.photoSlotToOverlayMove(document, slotID: "p"))
        XCTAssertEqual(move.overlay.start, 2); XCTAssertEqual(move.overlay.end, 3.5, "the cut's own window")
        XCTAssertEqual(move.delta, 1.5)
        let overlay = block("o", move.overlay.start, move.overlay.end)
        NativeEditorSession.applyPhotoSlotToOverlay(&document, slotID: "p", move: move, block: overlay, recordsDeletion: true)
        XCTAssertEqual(document.clips.map(\.id), ["a", "b"])
        XCTAssertEqual(document.tombstones.map(\.id), ["p"])
        XCTAssertEqual(document.deletions, [EditorDeletion(kind: "clip", id: "p")])
        XCTAssertEqual(document.visualBlocks.map(\.id), ["o"])
        XCTAssertEqual(document.cameraEffects.first { $0.id == "on-a" }?.startS, 0)
        XCTAssertEqual(document.cameraEffects.first { $0.id == "on-b" }?.startS, 2.5, "a lane after the cut moved earlier with its footage")
        var again = document
        NativeEditorSession.applyPhotoSlotToOverlay(&again, slotID: "p", move: move, block: overlay, recordsDeletion: true)
        XCTAssertEqual(again.deletions.count, 1, "never written twice")
    }

    func testCutToOverlayIsRefusedWhenThereIsNothingToLieOver() {
        let last = EditorDocument(clips: [video("a", 2), photo("p", 1)])
        XCTAssertNil(NativeEditorSession.photoSlotToOverlayMove(last, slotID: "p"), "the last cut leaves no footage under its window")
        XCTAssertNil(NativeEditorSession.photoSlotToOverlayMove(EditorDocument(clips: [photo("p", 1)]), slotID: "p"), "the only clip")
        XCTAssertNil(NativeEditorSession.photoSlotToOverlayMove(EditorDocument(clips: [video("a", 2), photo("p", 1)]), slotID: "missing"))
        var talking = EditorDocument(clips: [video("native-phone-talking-source-0", 3), photo("p", 1)])
        XCTAssertNil(NativeEditorSession.photoSlotToOverlayMove(talking, slotID: "p"), "a Talking edit")
        talking.clips[0].id = "a"
        var split = EditorDocument(clips: [video("a", 3), photo("p", 1), video("b", 2)])
        split.splitScreenSections = [EditorSplitScreenSection(id: "s", durationS: 2, panelCount: 2)]
        XCTAssertNil(NativeEditorSession.photoSlotToOverlayMove(split, slotID: "p"), "a split-screen edit")
        XCTAssertNotNil(NativeEditorSession.photoSlotToOverlayMove(EditorDocument(clips: [photo("p", 1), video("a", 2)]), slotID: "p"))
    }

    func testOverlayToCutLandsOnACutWithoutCuttingAndRipplesLanesAfterIt() throws {
        var document = EditorDocument(clips: [video("a", 2), video("b", 3, clipIndex: 2)], visualBlocks: [block("o", 2, 3.5)],
                                      cameraEffects: [effect("on-b", 2.5, 3), effect("on-a", 0, 1)])
        let move = try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(document, blockID: "o"))
        XCTAssertNil(move.split); XCTAssertEqual(move.insertIndex, 1); XCTAssertEqual(move.delta, 1.5)
        NativeEditorSession.applyOverlayToPhotoSlot(&document, blockID: "o", move: move, slot: photo("p", 1.5), recordsDeletion: true)
        XCTAssertEqual(document.clips.map(\.id), ["a", "p", "b"])
        XCTAssertEqual(document.clips[1].durationS, 1.5, "the overlay's length")
        XCTAssertTrue(document.visualBlocks.isEmpty)
        XCTAssertEqual(document.deletions, [EditorDeletion(kind: "visual_block", id: "o")])
        XCTAssertEqual(document.cameraEffects.first { $0.id == "on-b" }?.startS, 4)
        XCTAssertEqual(document.cameraEffects.first { $0.id == "on-a" }?.startS, 0)
    }

    func testOverlayToCutSplitsTheClipItStartsInsideAndNothingIsLost() throws {
        var document = EditorDocument(clips: [video("a", 4)], visualBlocks: [block("o", 1.5, 3)])
        let move = try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(document, blockID: "o"))
        XCTAssertEqual(move.split?.index, 0); XCTAssertEqual(move.split?.local ?? 0, 1.5, accuracy: 0.000_001)
        NativeEditorSession.applyOverlayToPhotoSlot(&document, blockID: "o", move: move, slot: photo("p", 1.5), recordsDeletion: false)
        XCTAssertEqual(document.clips.count, 3)
        XCTAssertEqual(document.clips[0].durationS ?? 0, 1.5, accuracy: 0.000_001)
        XCTAssertEqual(document.clips[1].id, "p")
        XCTAssertEqual(document.clips[2].durationS ?? 0, 2.5, accuracy: 0.000_001)
        XCTAssertEqual(document.clips[2].inS, 1.5, accuracy: 0.000_001, "the second part plays on from where the first stopped")
        XCTAssertEqual(document.clips.compactMap(\.durationS).reduce(0, +), 5.5, accuracy: 0.000_001, "the video plus the photo")
        XCTAssertTrue(document.deletions.isEmpty, "a block the server never saw has nothing to delete")
    }

    func testOverlayToCutSnapsToACutRatherThanMakeASliver() throws {
        let nearStart = EditorDocument(clips: [video("a", 2), video("b", 3, clipIndex: 2)], visualBlocks: [block("o", 2.05, 3)])
        XCTAssertNil(try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(nearStart, blockID: "o")).split)
        XCTAssertEqual(try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(nearStart, blockID: "o")).start, 2)
        let nearEnd = EditorDocument(clips: [video("a", 2), video("b", 3, clipIndex: 2)], visualBlocks: [block("o", 1.95, 3)])
        let move = try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(nearEnd, blockID: "o"))
        XCTAssertNil(move.split); XCTAssertEqual(move.insertIndex, 1)
        let past = EditorDocument(clips: [video("a", 2)], visualBlocks: [block("o", 5, 6)])
        let atEnd = try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(past, blockID: "o"))
        XCTAssertEqual(atEnd.start, 2, "an overlay past the end of the video lands at the end"); XCTAssertEqual(atEnd.insertIndex, 1)
        let tooShort = EditorDocument(clips: [video("a", 2)], visualBlocks: [block("o", 0.5, 0.52)])
        XCTAssertNil(NativeEditorSession.overlayToPhotoSlotMove(tooShort, blockID: "o"))
    }

    func testCutToOverlayAndBackKeepsCutsOrderAndLanes() throws {
        let original = EditorDocument(clips: [video("a", 2), photo("p", 1.5), video("b", 3, clipIndex: 2)],
                                      cameraEffects: [effect("on-a", 0, 1), effect("on-b", 4, 5)])
        var document = original
        let down = try XCTUnwrap(NativeEditorSession.photoSlotToOverlayMove(document, slotID: "p"))
        NativeEditorSession.applyPhotoSlotToOverlay(&document, slotID: "p", move: down, block: block("o", down.overlay.start, down.overlay.end), recordsDeletion: false)
        let up = try XCTUnwrap(NativeEditorSession.overlayToPhotoSlotMove(document, blockID: "o"))
        NativeEditorSession.applyOverlayToPhotoSlot(&document, blockID: "o", move: up, slot: photo("p2", 1.5), recordsDeletion: false)
        XCTAssertEqual(document.clips.map(\.id), ["a", "p2", "b"])
        XCTAssertEqual(document.clips.map(\.durationS), original.clips.map(\.durationS))
        XCTAssertEqual(document.cameraEffects.map(\.startS), original.cameraEffects.map(\.startS))
        XCTAssertEqual(document.cameraEffects.map(\.endS), original.cameraEffects.map(\.endS))
    }
}
