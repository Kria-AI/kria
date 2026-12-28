import XCTest
import KriaMediaEngine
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
        XCTAssertNil(session.mediaOverlayTimingMessage, "a plain cap at the source's end is not a refusal")
    }

    // KRI-1769, review follow-up (Tadic, #prs 2026-12-26). Written before the code, from the ways it could fail:
    // 6. a phone timed card's Timing is capped by `source_start_s`/`source_end_s`, but the render ignores
    //    `source_end_s` and plays seconds the creator trimmed away, so editor and video disagree;
    // 7. at 2x the source left after the trim start is shorter than the minimum clip length, the card keeps the
    //    minimum length and the render silently holds the last frame for the difference.

    /// Compiles `document` (the card alone over a 6 s base) and returns the card's overlay clip.
    private func compiledCard(_ document: EditorDocument, card: EditorTimedEffect, sourceDuration: Double) throws -> TimelineClip {
        let fingerprint = AssetFingerprint(hex: String(repeating: "a", count: 64), byteCount: 100)
        let base = ResolvedEditorSource(clipIndex: 0, mediaID: "original", asset: MediaAsset(id: "base", relativePath: "base.mov",
            fingerprint: fingerprint, duration: 6), url: URL(fileURLWithPath: "/fixture/base.mov"))
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 6, trimIn: 0, trimOut: 6, sourceDuration: 6, slotID: "slot")
        let media = ResolvedEditorSource(clipIndex: -1, mediaID: "card", asset: MediaAsset(id: "card", relativePath: "card.mov",
            fingerprint: fingerprint, duration: sourceDuration, naturalSize: MediaSize(width: 96, height: 160)), url: URL(fileURLWithPath: "/fixture/card.mov"))
        let item = NativeEditorTimelineItem(selection: .init(kind: .mediaOverlay, id: card.id), start: card.startS, end: card.endS)
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let recipe = try compiler.compile(document: document, clips: [clip], items: [item], sources: [0: base],
                                          mediaSources: ["overlay:" + card.id: media]).recipe
        return try XCTUnwrap(recipe.tracks.first { $0.kind == .overlay }?.clips.first { $0.id == "overlay:" + card.id })
    }

    private func timedCardSession(_ card: [String: JSONValue]) -> NativeEditorSession {
        var draft = NativeEditorUITestFixtures.captionVisuals
        var payload = draft.serverSnapshot["editor_payload"]?.objectValue ?? [:]
        var sections = payload["sections"]?.objectValue ?? [:]
        sections["phone_timed_cards"] = .array([.object(card)])
        payload["sections"] = .object(sections)
        draft.serverSnapshot["editor_payload"] = .object(payload)
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["timed_overlay"] = .object(["editable": .bool(true)])
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        return NativeEditorSession(draft: draft)
    }

    private func phoneCard(_ id: String, start: Double, end: Double, extra: [String: JSONValue]) -> [String: JSONValue] {
        var row: [String: JSONValue] = ["id": .string(id), "media_id": .string("m-\(id)"), "gcs_path": .string("uploads/\(id).mp4"),
            "generation": .string("1"), "kind": .string("video"), "start_s": .number(start), "end_s": .number(end),
            "x_frac": .number(0.5), "y_frac": .number(0.4), "scale": .number(0.35), "source_duration_s": .number(5)]
        row.merge(extra) { _, new in new }
        return row
    }

    func testAPhoneTimedCardPlaysOnlyItsTrimmedSourceRange() throws {
        // The server or an older build can save a card longer than its trim: the render must still stop at `source_end_s`.
        let authored = EditorTimedEffect(id: "timed", startS: 0, endS: 3, kind: "video",
            raw: phoneCard("timed", start: 0, end: 3, extra: ["source_start_s": .number(1), "source_end_s": .number(3)]))
        let longer = try compiledCard(EditorDocument(phoneTimedCards: [authored]), card: authored, sourceDuration: 5)
        XCTAssertEqual(longer.sourceStart, 1, accuracy: 0.000_001)
        XCTAssertEqual(longer.sourceDuration, 2, accuracy: 0.000_001, "the trim plays 1 s to 3 s of the 5 s file, not to its end")
        XCTAssertEqual(try XCTUnwrap(longer.holdDuration), 1, accuracy: 0.000_001)

        // The editor's Timing stops the same card where that range runs out, so the render holds nothing.
        let session = timedCardSession(phoneCard("timed", start: 0.5, end: 1.5, extra: ["source_start_s": .number(1), "source_end_s": .number(3)]))
        session.setMediaOverlayTiming(id: "timed", endS: 4)
        let capped = try XCTUnwrap(session.document.phoneTimedCards.first)
        XCTAssertEqual(capped.endS, 2.5, accuracy: 0.000_001, "2 s of trimmed source from a 0.5 s start")
        let compiled = try compiledCard(EditorDocument(phoneTimedCards: [capped]), card: capped, sourceDuration: 5)
        XCTAssertEqual(compiled.sourceStart, 1, accuracy: 0.000_001)
        XCTAssertEqual(compiled.sourceDuration, 2, accuracy: 0.000_001)
        XCTAssertEqual(compiled.holdDuration ?? 0, 0, accuracy: 0.000_001)
    }

    func testATimingChangeThatCannotFitTheTrimIsRefusedAndTheTrimIsKept() throws {
        // 0.1 s of a 5 s source is left after 4.9 s; at 2x that plays for 0.05 s, half the shortest clip.
        let session = timedCardSession(phoneCard("tail", start: 1, end: 1.5, extra: ["source_start_s": .number(4.9), "playback_rate": .number(2)]))
        session.setMediaOverlayTiming(id: "tail", endS: 3)
        var card = try XCTUnwrap(session.document.phoneTimedCards.first)
        XCTAssertEqual(try XCTUnwrap(card.raw["source_start_s"]?.numberValue), 4.9, accuracy: 0.000_001, "the creator's trim is kept")
        XCTAssertEqual(card.startS, 1, accuracy: 0.000_001)
        XCTAssertEqual(card.endS, 1.5, accuracy: 0.000_001, "a longer card would only hold the last frame longer: refused")
        XCTAssertNotNil(session.mediaOverlayTimingMessage, "the creator is told why the card did not get longer")
        session.setMediaOverlayTiming(id: "tail", endS: 1.2)
        card = try XCTUnwrap(session.document.phoneTimedCards.first)
        XCTAssertEqual(card.endS, 1.2, accuracy: 0.000_001, "shortening brings the card closer to its source and is allowed")
        XCTAssertNil(session.mediaOverlayTimingMessage, "a change that applied clears the reason")
        session.setMediaOverlayTiming(id: "tail", endS: 1.01)
        card = try XCTUnwrap(session.document.phoneTimedCards.first)
        XCTAssertEqual(card.endS - card.startS, EditorLimits.minClipSeconds, accuracy: 0.000_001, "never below the shortest clip")
        XCTAssertEqual(try XCTUnwrap(card.raw["source_start_s"]?.numberValue), 4.9, accuracy: 0.000_001)
    }

    // KRI-1769, review of the merged diff (2026-12-27). Written before the code, from the ways it could fail:
    // 16. a phone edit's rows carry a trim start only: the server never sends `clip_duration_s`, `source_duration_s` or a
    //     trim end for them, so the limit reads no length and a real card is never capped, refused or explained;
    // 17. a drag on the timeline writes the card's bounds itself (`updateTimedEdit`), not through `setMediaOverlayTiming`,
    //     so the limit and its reason never reach it;
    // 18. a card whose file has not been read yet is cut to a guessed length;
    // 19. moving a card, which changes no length, shortens or refuses it;
    // 20. the reason's notice opens under the finger and pushes the timeline away mid-drag.

    /// The row a phone Talking edit really has for a video card (`phone_subtitled_editor.sections_from_lanes`).
    private func phoneLaneRow(_ id: String, start: Double, end: Double, trimStart: Double) -> [String: JSONValue] {
        ["id": .string(id), "kind": .string("video"), "clip_trim_start_s": .number(trimStart), "src_gcs_path": .string("uploads/\(id).mp4"),
         "display_mode": .string("pip"), "position": .string("custom"), "x_frac": .number(0.5), "y_frac": .number(0.4), "scale": .number(0.35),
         "start_s": .number(start), "end_s": .number(end), "z": .number(0), "entrance_token": .string("none"), "exit_token": .string("none"),
         "source": .string("phone_lane")]
    }

    /// The row the server keeps for a phone timed card (`timed_card_rows`).
    private func phoneTimedRow(_ id: String, start: Double, end: Double, trimStart: Double) -> [String: JSONValue] {
        ["id": .string(id), "media_id": .string("m-\(id)"), "gcs_path": .string("uploads/\(id).mp4"), "generation": .string("1"),
         "kind": .string("video"), "source_start_s": .number(trimStart), "start_s": .number(start), "end_s": .number(end),
         "x_frac": .number(0.5), "y_frac": .number(0.4), "scale": .number(0.35), "fade": .bool(false), "z": .number(0), "effect_group_id": .null]
    }

    /// A phone edit with one card of each lane. `fileSeconds` is what the phone measured when it read the cards' files.
    private func phoneSession(lane: [String: JSONValue], timed: [String: JSONValue], fileSeconds: Double?) async throws -> NativeEditorSession {
        var draft = NativeEditorUITestFixtures.captionVisuals
        var payload = draft.serverSnapshot["editor_payload"]?.objectValue ?? [:]
        var sections = payload["sections"]?.objectValue ?? [:]
        sections["media_overlays"] = .array([.object(lane)])
        sections["phone_timed_cards"] = .array([.object(timed)])
        payload["sections"] = .object(sections)
        draft.serverSnapshot["editor_payload"] = .object(payload)
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["media_overlays"] = .bool(true)
        caps["timed_overlay"] = .object(["editable": .bool(true)])
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        let session = NativeEditorSession(draft: draft)
        guard let fileSeconds else { return session }
        let video = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let fingerprint = try SHA256Fingerprinter().fingerprint(file: video)
        var media: [String: ResolvedEditorSource] = [:]
        for id in [lane["id"]?.stringValue, timed["id"]?.stringValue].compactMap({ $0 }) {
            media["overlay:" + id] = ResolvedEditorSource(clipIndex: -1, mediaID: id, asset: MediaAsset(id: id, relativePath: video.lastPathComponent,
                fingerprint: fingerprint, duration: fileSeconds), url: video)
        }
        await session.prepareFixtureSourcePreview(url: video, mediaSources: media)
        return session
    }

    func testAPhoneEditsCardStopsWhereItsFileEndsThoughItsRowCarriesNoLength() async throws {
        let lane = phoneLaneRow("pip", start: 0.5, end: 1.5, trimStart: 3), timed = phoneTimedRow("timed", start: 0.5, end: 1.5, trimStart: 3)
        let session = try await phoneSession(lane: lane, timed: timed, fileSeconds: 5)
        for id in ["pip", "timed"] {
            session.setMediaOverlayTiming(id: id, endS: 3.5)
            XCTAssertEqual(try XCTUnwrap(session.mediaOverlay(id: id)).endS, 2.5, accuracy: 0.000_001, "\(id): 2 s of the 5 s file are left after 3 s")
        }

        let unread = try await phoneSession(lane: lane, timed: timed, fileSeconds: nil)
        unread.setMediaOverlayTiming(id: "pip", endS: 3.5)
        XCTAssertEqual(try XCTUnwrap(unread.mediaOverlay(id: "pip")).endS, 3.5, accuracy: 0.000_001, "no length is guessed before the file is read")
    }

    func testDraggingACardsEdgeOnTheTimelineStopsWhereItsSourceRunsOut() async throws {
        let session = try await phoneSession(lane: phoneLaneRow("pip", start: 0.5, end: 1.5, trimStart: 3),
                                             timed: phoneTimedRow("timed", start: 0.5, end: 1.5, trimStart: 3), fileSeconds: 5)
        let original = session.document
        for id in ["pip", "timed"] {
            XCTAssertTrue(session.beginTimedEdgeTrim(kind: .mediaOverlay, id: id, edge: .trailing))
            session.updateTimedEdgeTrim(by: 2)
            session.endTimedEdgeTrim()
            let card = try XCTUnwrap(session.mediaOverlay(id: id))
            XCTAssertEqual(card.startS, 0.5, accuracy: 0.000_001)
            XCTAssertEqual(card.endS, 2.5, accuracy: 0.000_001, "\(id): the finger went to 3.5 s, the source ends at 2.5 s")
            XCTAssertNil(session.mediaOverlayTimingMessage, "stopping at the source's end is not a refusal")
        }
        session.undo(); session.undo()
        XCTAssertEqual(session.document, original, "each drag is one undo step")
    }

    func testATimelineDragThatCannotFitTheTrimIsRefusedAndSaysWhy() async throws {
        // 0.05 s of the 5 s file is left after 4.95 s, half the shortest clip.
        let session = try await phoneSession(lane: phoneLaneRow("tail", start: 1, end: 1.5, trimStart: 4.95),
                                             timed: phoneTimedRow("timed", start: 0.5, end: 1.5, trimStart: 0), fileSeconds: 5)
        let original = session.document
        XCTAssertTrue(session.beginTimedEdgeTrim(kind: .mediaOverlay, id: "tail", edge: .trailing))
        session.updateTimedEdgeTrim(by: 1)
        XCTAssertNil(session.mediaOverlayTimingMessage, "the notice pushes the editor down, so it waits for the finger to lift")
        session.endTimedEdgeTrim()
        XCTAssertEqual(session.document, original, "a longer card would only hold the last frame longer: refused, the trim kept")
        XCTAssertNotNil(session.mediaOverlayTimingMessage, "the creator is told why the edge did not move")
        XCTAssertEqual(session.mediaOverlayTimingMessageID, "tail")

        session.beginTimedBodyMove(kind: .mediaOverlay, id: "tail")
        session.updateTimedBodyMove(by: 0.5)
        session.endTimedBodyMove()
        let moved = try XCTUnwrap(session.mediaOverlay(id: "tail"))
        XCTAssertEqual(moved.startS, 1.5, accuracy: 0.000_001)
        XCTAssertEqual(moved.endS, 2, accuracy: 0.000_001, "a move keeps the card's length")
        XCTAssertNil(session.mediaOverlayTimingMessage, "a change that applied clears the reason")
    }

    // 21. opening a card's panel sets its sliders, which hands the session the card's own times: a card the server left
    //     longer than its source (its compile shortens it, the row does not) is cut and the edit marked changed.
    func testHandingACardItsOwnTimesChangesNothing() async throws {
        // 2 s of the 5 s file are left after 3 s; the saved card runs 3 s.
        let session = try await phoneSession(lane: phoneLaneRow("long", start: 1, end: 4, trimStart: 3),
                                             timed: phoneTimedRow("timed", start: 1, end: 4, trimStart: 3), fileSeconds: 5)
        let original = session.document
        for id in ["long", "timed"] {
            session.setMediaOverlayTiming(id: id, startS: 1)
            session.setMediaOverlayTiming(id: id, endS: 4)
        }
        XCTAssertEqual(session.document, original, "looking at a card is not an edit")
        XCTAssertFalse(session.canUndo)
        XCTAssertFalse(session.hasUnsavedChanges)

        // An edge taken out and brought back to where it was is not an edit either.
        XCTAssertTrue(session.beginTimedEdgeTrim(kind: .mediaOverlay, id: "long", edge: .trailing))
        session.updateTimedEdgeTrim(by: 0.2)
        session.updateTimedEdgeTrim(by: 0)
        session.endTimedEdgeTrim()
        XCTAssertEqual(session.document, original)
        XCTAssertFalse(session.canUndo)
    }

    /// Mode 21, the reason: the creator reads it and opens the card to change its trim. Opening must not take it away.
    func testOpeningTheCardKeepsTheReasonItWasRefused() async throws {
        let session = try await phoneSession(lane: phoneLaneRow("tail", start: 1, end: 1.5, trimStart: 4.95),
                                             timed: phoneTimedRow("timed", start: 0.5, end: 1.5, trimStart: 0), fileSeconds: 5)
        XCTAssertTrue(session.beginTimedEdgeTrim(kind: .mediaOverlay, id: "tail", edge: .trailing))
        session.updateTimedEdgeTrim(by: 1)
        session.endTimedEdgeTrim()
        XCTAssertNotNil(session.mediaOverlayTimingMessage)
        session.setMediaOverlayTiming(id: "tail", startS: 1)
        session.setMediaOverlayTiming(id: "tail", endS: 1.5)
        XCTAssertEqual(session.mediaOverlayTimingMessageID, "tail", "the panel handing back the card's own times changed nothing")
        XCTAssertNotNil(session.mediaOverlayTimingMessage)
    }
}
