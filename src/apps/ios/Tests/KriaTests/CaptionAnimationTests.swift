import UIKit
import XCTest
import KriaMediaEngine
import AVFoundation
import CoreImage
@testable import Kria

/// KRI-1007: caption In / Out / Loop + speed, for one line or for all captions.
///
/// Failure modes, written before the code:
///  (a) a line's own phases lose to the all-captions default, or the default misses lines without their own;
///  (b) "All captions" leaves a line override behind, so lines that look alike in the picker draw differently;
///  (c) unset phases change today's preview (cue fade-in, karaoke sweep, static text-lane lines) or the Save payload;
///  (d) a word-highlight line drops its sweep when phases are set;
///  (e) a text-lane (guided / song) line animates per word row instead of as one line, or a row's own phases
///      do not govern its displayed line, or "none" phases draw differently from unset;
///  (f) a build without `editor_capabilities.caption_animation` writes phases;
///  (g) an "All captions" change takes more than one Undo, or does not reach Save as the default plus override-free rows;
///  (h) the stored default does not come back on reload (cue-native variants store it as `caption_animation_phases`);
///  (i) an entrance stored by the older Style > Text motion (`appearance.animation_phases`) stops drawing, is not the
///      shown default, or survives an All captions change beside the new default;
///  (j) Display Word animates only a line's first and last word instead of every word, or switching Display (or
///      turning the highlight on) resets the chosen animation to None.
@MainActor final class CaptionAnimationTests: XCTestCase {
    private let fade: [String: JSONValue] = ["entrance": .string("fade"), "exit": .string("fade"), "loop": .string("pulse"), "speed": .number(1.5)]
    private let still: [String: JSONValue] = ["entrance": .string("none"), "exit": .string("none"), "loop": .string("none"), "speed": .number(1)]
    private let fadeBounce: [String: JSONValue] = ["entrance": .string("fade"), "exit": .string("none"), "loop": .string("bounce"), "speed": .number(1)]
    /// An edit saved before KRI-1702 retired Pop: it must read, preview and export as Fade.
    private let oldPopBounce: [String: JSONValue] = ["entrance": .string("pop"), "exit": .string("pop"), "loop": .string("bounce"), "speed": .number(1)]

    private func compiler() throws -> NativeEditorRenderCompiler {
        try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
    }

    private func source(duration: Double) -> (ResolvedEditorSource, EditorClip) {
        let source = ResolvedEditorSource(clipIndex: 0, mediaID: "original",
            asset: MediaAsset(id: "local", relativePath: "original.mp4", fingerprint: AssetFingerprint(hex: String(repeating: "a", count: 64), byteCount: 100), duration: duration),
            url: URL(fileURLWithPath: "/fixture/original.mp4"))
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: duration,
            trimIn: 0, trimOut: duration, sourceDuration: duration, slotID: "slot")
        return (source, clip)
    }

    private func phases(_ value: [String: JSONValue]) -> TextAnimationPhases? { NativeEditorRenderCompiler.captionPhases(.object(value)) }

    // MARK: Cue-native captions (narrated, subtitled)

    private func cueLayers(meta: [String: JSONValue], cuePhases: [JSONValue?], cueStyles: [[String: JSONValue]] = [],
                           texts: [String] = []) throws -> [PortableTextLayer] {
        let (source, clip) = source(duration: 4)
        let cues = cuePhases.enumerated().map { index, value in
            EditorCaptionCue(id: "cue-\(index)", startS: Double(index), endS: Double(index + 1),
                             text: texts.indices.contains(index) ? texts[index] : "Line \(index) words",
                             raw: (value.map { ["animation_phases": $0] } ?? [:]).merging(cueStyles.indices.contains(index) ? cueStyles[index] : [:]) { _, value in value })
        }
        let items = cues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
        let document = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 4)],
                                      captionMeta: meta, captionCues: cues)
        return try compiler().compile(document: document, clips: [clip], items: items, sources: [0: source], deviceCaptions: true).recipe.textLayers
    }

    func testALineOverrideBeatsTheDefaultAndOtherLinesTakeTheDefault() throws {
        let layers = try cueLayers(meta: ["style": .string("sentence"), "animation_phases": .object(fade)],
                                   cuePhases: [.object(still), nil])
        XCTAssertEqual(layers.map(\.animationPhases), [phases(still), phases(fade)])
        XCTAssertEqual(layers[0].effect, .none, "None on a line is a choice: no pop and no default fade")
    }

    func testUnsetPhasesKeepTodaysFadeInAndAnInvalidRowFallsBackToTheDefault() throws {
        let unset = try cueLayers(meta: ["style": .string("sentence")], cuePhases: [nil, nil])
        XCTAssertEqual(unset.map(\.effect), [.fadeIn, .fadeIn])
        XCTAssertTrue(unset.allSatisfy { $0.animationPhases == nil })
        var bad = fade
        bad["speed"] = .number(9)
        let fallback = try cueLayers(meta: ["style": .string("sentence"), "animation_phases": .object(fadeBounce)], cuePhases: [.object(bad)])
        XCTAssertEqual(fallback.first?.animationPhases, phases(fadeBounce))
    }

    func testAnOldPopLineAndDefaultPreviewAsFade() throws {
        let layers = try cueLayers(meta: ["style": .string("sentence"), "animation_phases": .object(oldPopBounce)],
                                   cuePhases: [nil, .object(oldPopBounce)])
        for layer in layers {
            XCTAssertEqual(layer.animationPhases?.entrance, .fade)
            XCTAssertEqual(layer.animationPhases?.exit, .fade)
            XCTAssertEqual(layer.animationPhases?.loop, .bounce, "only the retired edge changes")
        }
        XCTAssertEqual(phases(oldPopBounce)?.entrance, .fade)
    }

    func testWordHighlightKeepsItsSweepAndThePhasesMoveTheWholeLine() throws {
        for style in ["word", "sentence"] {
            let layers = try cueLayers(meta: ["style": .string(style), "animation_phases": .object(fade),
                                              "appearance": .object(["highlight_spoken_word": .bool(true)])], cuePhases: [nil])
            XCTAssertFalse(layers.isEmpty)
            XCTAssertTrue(layers.allSatisfy { $0.effect == .karaokeLine && $0.karaoke != nil }, style)
            XCTAssertTrue(layers.allSatisfy { $0.animationPhases == phases(fade) }, style)
        }
    }

    // MARK: Text-lane captions (guided, song, montage)

    private func row(_ id: String, _ text: String, _ start: Double, phases: [String: JSONValue]? = nil) -> EditorTextElement {
        var raw: [String: JSONValue] = ["source_params": .object(["source": .string("caption_cue")])]
        if let phases { raw["animation_phases"] = .object(phases) }
        return EditorTextElement(id: id, text: text, startS: start, endS: start + 0.5, role: "generative_narration_caption", raw: raw)
    }

    private func laneLayers(_ rows: [EditorTextElement], meta: [String: JSONValue]) throws -> [String: PortableTextLayer] {
        let (source, clip) = source(duration: 4)
        let items = rows.map { NativeEditorTimelineItem(selection: .init(kind: .text, id: $0.id), start: $0.startS, end: $0.endS) }
        let document = EditorDocument(clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 4)], textElements: rows, captionMeta: meta)
        let layers = try compiler().compile(document: document, clips: [clip], items: items, sources: [0: source]).recipe.textLayers
        return Dictionary(uniqueKeysWithValues: layers.map { ($0.id, $0) })
    }

    private var sentenceRows: [EditorTextElement] {
        [row("a", "We", 0), row("b", "went", 0.5), row("c", "out.", 1), row("d", "So", 1.5), row("e", "good.", 2)]
    }

    func testATextLaneLineEntersOnItsFirstRowExitsOnItsLastAndLoopsThroughout() throws {
        let layers = try laneLayers(sentenceRows, meta: ["style": .string("sentence"), "animation_phases": .object(fade)])
        func edges(_ id: String) -> [String] {
            guard let value = layers[id]?.animationPhases else { return [] }
            return [value.entrance.rawValue, value.exit.rawValue, value.loop.rawValue]
        }
        XCTAssertEqual(edges("a"), ["fade", "none", "pulse"])
        XCTAssertEqual(edges("b"), ["none", "none", "pulse"])
        XCTAssertEqual(edges("c"), ["none", "fade", "pulse"])
        XCTAssertEqual(edges("d"), ["fade", "none", "pulse"])
        XCTAssertEqual(edges("e"), ["none", "fade", "pulse"])
        XCTAssertEqual(layers["b"]?.runs.map(\.text).joined(separator: " "), "We went out.", "each row still shows its whole sentence")
    }

    func testARowsOwnPhasesGovernItsWholeLineAndNoneMatchesUnset() throws {
        var rows = sentenceRows
        rows[4] = row("e", "good.", 2, phases: fadeBounce)
        let layers = try laneLayers(rows, meta: ["style": .string("sentence"), "animation_phases": .object(fade)])
        XCTAssertEqual(layers["d"]?.animationPhases?.entrance, .fade, "the line's governing row is on its last word")
        XCTAssertEqual(layers["d"]?.animationPhases?.loop, .bounce)
        XCTAssertEqual(layers["a"]?.animationPhases?.loop, .pulse, "the other line keeps the default")

        let unset = try laneLayers(sentenceRows, meta: ["style": .string("sentence")])
        let none = try laneLayers(sentenceRows, meta: ["style": .string("sentence"), "animation_phases": .object(still)])
        XCTAssertEqual(none, unset)
        XCTAssertTrue(unset.values.allSatisfy { $0.animationPhases == nil })
    }

    private let silk: [String: JSONValue] = ["entrance": .string("silkReveal"), "exit": .string("none"), "loop": .string("none"), "speed": .number(1)]

    func testATextMotionEntranceDrawsEachLineAsOneRowUntilTheAllCaptionsDefaultReplacesIt() throws {
        let legacy: [String: JSONValue] = ["style": .string("sentence"), "appearance": .object(["animation_phases": .object(silk)])]
        let layers = try laneLayers(sentenceRows, meta: legacy)
        XCTAssertEqual(Set(layers.keys), ["a", "d"], "one row per sentence, as `guided_caption_presentation` draws it")
        XCTAssertEqual(layers["a"]?.animationPhases, phases(silk))
        XCTAssertEqual(layers["a"]?.runs.map(\.text).joined(separator: " "), "We went out.")

        var both = legacy
        both["animation_phases"] = .object(fade)
        let replaced = try laneLayers(sentenceRows, meta: both)
        XCTAssertEqual(replaced.count, 5, "the all-captions default wins and animates each line across its rows")
        XCTAssertEqual(replaced["a"]?.animationPhases?.entrance, .fade)

        let cue = try cueLayers(meta: legacy, cuePhases: [nil])
        XCTAssertEqual(cue.first?.animationPhases, phases(silk))
    }

    func testWordDisplayAnimatesEveryTextLaneWord() throws {
        let layers = try laneLayers(sentenceRows, meta: ["style": .string("word"), "animation_phases": .object(fade)])
        XCTAssertEqual(layers.count, 5)
        for (id, layer) in layers {
            XCTAssertEqual(layer.animationPhases, phases(fade), "word \(id) enters, exits and loops on its own")
        }
    }

    // MARK: Session: scope, capability, undo, Save, reload

    private func loaded(archetype: String = "subtitled", capability: Bool = true, storedDefault: [String: JSONValue]? = nil,
                        storedOverride: [String: JSONValue]? = nil,
                        storedTextMotion: [String: JSONValue]? = nil,
                        storedAppearance: [String: JSONValue]? = nil,
                        storedSize: Double? = nil,
                        storedCueOverrides: [String: [String: JSONValue]] = [:],
                        storedCues: [(id: String, text: String)]? = nil,
                        orientation: String? = nil) async -> (NativeEditorSession, EditorCommitSpy) {
        var capabilities: [String: JSONValue] = [
            "caption_cues": .object(["editable": .bool(true)]),
            "caption_meta": .object(["editable": .bool(true)]),
            "caption_editor_style": .bool(true),
        ]
        if capability {
            capabilities["caption_animation"] = .bool(true)
            capabilities["caption_style_scope"] = .bool(true)
        }
        var variant: [String: JSONValue] = [
            "render_destination": .string("device"),
            "resolved_archetype": .string(archetype),
            "caption_cues": .array([
                .object(["id": .string("cue-1"), "text": .string("Simit ve cay"), "start_s": .number(0), "end_s": .number(1)]),
                .object(["id": .string("cue-2"), "text": .string("Fiyatlar uygun"), "start_s": .number(1), "end_s": .number(2)]
                    .merging(storedOverride.map { ["animation_phases": .object($0)] } ?? [:]) { _, new in new }),
            ]),
            "editor_capabilities": .object(capabilities),
        ]
        if let storedCues {
            variant["caption_cues"] = .array(storedCues.enumerated().map { index, cue in
                .object(["id": .string(cue.id), "text": .string(cue.text), "start_s": .number(Double(index)), "end_s": .number(Double(index + 1))])
            })
        }
        if let orientation { variant["orientation"] = .string(orientation) }
        if let storedDefault { variant["caption_animation_phases"] = .object(storedDefault) }
        if let storedTextMotion { variant["caption_editor_style"] = .object(["animation_phases": .object(storedTextMotion)]) }
        if let storedAppearance { variant["caption_editor_style"] = .object(storedAppearance) }
        if let storedSize { variant["caption_size_px"] = .number(storedSize) }
        if let cues = variant["caption_cues"]?.arrayValue {
            variant["caption_cues"] = .array(cues.map { value in
                guard var row = value.objectValue, let id = row["id"]?.stringValue else { return value }
                row.merge(storedCueOverrides[id] ?? [:]) { _, new in new }
                return .object(row)
            })
        }
        let threadID = UUID()
        let fake = EditorCommitSpy(
            draftSnapshot: DraftSnapshot(draftID: "d", itemID: "item", variantKey: "variant", draftRevision: 1, snapshotHash: "h",
                                         etag: "e", baseJobID: threadID.uuidString, baseGenerationID: "g1", snapshot: [:],
                                         canUndo: false, createdAt: .now),
            authoritativeVariant: variant
        )
        fake.commitResponse = EditorCommitResponse(ok: true, generation: "g2",
            sections: EditorCommitSections(textElements: false, captionMeta: true, timeline: false, mix: false, captionCues: true),
            revisionNumber: 2, revisionHash: "h2", expectedDuration: nil)
        let session = NativeEditorSession(draft: EditorDraft(projectID: threadID, clips: [], text: [],
                                                              captions: CaptionStyle(enabled: true, style: "sentence"), music: nil, revision: 0))
        await session.load(api: fake, threadID: threadID)
        return (session, fake)
    }

    func testWithoutTheCapabilityNothingIsWritten() async {
        let (session, _) = await loaded(capability: false)
        let before = session.document
        session.setCaptionStyleSize(.line("cue-1"), size: 150)
        session.placeCaptions(.all, at: .bottom)
        session.setCaptionPhase(.all, phase: "entrance", effect: "fade")
        session.setCaptionPhase(.line("cue-1"), phase: "loop", effect: "pulse")
        session.setCaptionAnimationSpeed(.all, speed: 2)
        XCTAssertEqual(session.document, before)
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    func testCaptionSizeScopeReplacesSizeOverridesThroughUndoSaveAndReopen() async throws {
        let (session, fake) = await loaded()
        session.setCaptionStyleSize(.line("cue-1"), size: 150)
        let undoBefore = session.undoHistoryCount
        session.setCaptionStyleSize(.all, size: 90)
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), 90)
        XCTAssertEqual(session.captionStyleSize(.line("cue-2")), 90)
        session.undo()
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), 150)
        XCTAssertEqual(session.captionStyleSize(.line("cue-2")), 78)
        session.redo()
        session.placeCaptions(.line("cue-2"), at: .top)
        XCTAssertNil(session.captionPlacementMessage)
        let own = try XCTUnwrap(session.document.captionMeta["appearance"]?.objectValue?["line_overrides"]?.objectValue?["cue-2"]?.objectValue)
        XCTAssertGreaterThan(try XCTUnwrap(own["position_y_frac"]?.numberValue), 0.10)
        XCTAssertLessThan(try XCTUnwrap(own["position_y_frac"]?.numberValue), 0.3)
        await session.save()
        let meta = try XCTUnwrap(fake.lastRequest?.captionMeta)
        XCTAssertEqual(meta["size_px"], .number(90))
        XCTAssertNil(meta["appearance"]?.objectValue?["line_overrides"]?.objectValue?["cue-1"]?.objectValue?["size_px"])
        let (reopened, _) = await loaded(storedAppearance: meta["appearance"]?.objectValue, storedSize: meta["size_px"]?.numberValue)
        XCTAssertEqual(reopened.captionStyleSize(.line("cue-1")), 90)
        XCTAssertEqual(reopened.captionStyleSize(.line("cue-2")), 90)
        XCTAssertEqual(Double(reopened.captionPosition(id: "cue-2").y), try XCTUnwrap(own["position_y_frac"]?.numberValue))
    }

    // KRI-1779 (Tadic, #prs 2026-12-07): the new build's top size survives the preview, Save and reopen. A short line
    // is drawn at the top; a line too wide for one row at it shrinks to stay on one row, as the export does
    // (the server's side of the round trip is `tests/routes/test_kri1779_caption_size_e2e.py`).
    func testTheLargestCaptionSizeSurvivesPreviewSaveAndReopen() async throws {
        let top = EditorLimits.captionSizePx.upperBound
        let cues: [(id: String, text: String)] = [(id: "cue-1", text: "Hey"), (id: "cue-2", text: "Simit ve cay")]
        let (session, fake) = await loaded(storedCues: cues)
        session.setCaptionStyleSize(.all, size: top)
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), top)
        let preview = try cueLayers(meta: session.document.captionMeta, cuePhases: [nil], texts: ["Hey"])
        XCTAssertEqual(preview.first?.runs.first?.fontSize, top)
        await session.save()
        let meta = try XCTUnwrap(fake.lastRequest?.captionMeta)
        XCTAssertEqual(meta["size_px"], .number(top))
        let (reopened, _) = await loaded(storedAppearance: meta["appearance"]?.objectValue, storedSize: meta["size_px"]?.numberValue,
                                         storedCues: cues)
        XCTAssertEqual(reopened.captionStyleSize(.line("cue-1")), top)
        XCTAssertEqual(reopened.captionStyleSize(.line("cue-2")), top)
        XCTAssertEqual(reopened.document.captionMeta["size_px"], .number(top))
        XCTAssertFalse(reopened.hasUnsavedChanges)
    }

    func testCaptionSizeAndPositionReachTheNativeRecipeAtBoundarySizes() throws {
        for size in [36.0, 78, 150, 160, 200, EditorLimits.captionSizePx.upperBound] {
            let layers = try cueLayers(meta: [
                "size_px": .number(78),
                "appearance": .object([
                    "position_y_frac": .number(0.6),
                    "line_overrides": .object(["cue-0": .object([
                        "size_px": .number(size), "position_y_frac": .number(0.3)
                    ])])
                ])
            ], cuePhases: [nil, nil])
            // KRI-1778: a line too wide for one row at its size is shown in one-row pieces at that size, not shrunk.
            func pieces(_ cue: String) -> [PortableTextLayer] {
                layers.filter { $0.id == "caption-\(cue)" || $0.id.hasPrefix("caption-\(cue)-") }
            }
            let first = pieces("cue-0"), second = pieces("cue-1")
            XCTAssertEqual(first.map { $0.runs.map(\.text).joined(separator: " ") }.joined(separator: " "), "Line 0 words")
            XCTAssertEqual(second.map { $0.runs.map(\.text).joined(separator: " ") }, ["Line 1 words"])
            for layer in first {
                XCTAssertEqual(layer.runs.first?.fontSize, size, "\(size): the chosen size reaches every piece")
                XCTAssertEqual(Set(layer.runs.map(\.baselineY)).count, 1, "\(size): one row")
                XCTAssertEqual(layer.anchorY, 576, accuracy: 0.01)
            }
            XCTAssertEqual(second.first?.runs.first?.fontSize, 78)
            XCTAssertEqual(try XCTUnwrap(second.first?.anchorY), 1152, accuracy: 0.01)
        }
    }

    func testCaptionPositionLeavesPerCueFontColorAndSizeInTheNativeRecipe() throws {
        let layers = try cueLayers(meta: ["appearance": .object(["position_y_frac": .number(0.4)])], cuePhases: [nil, nil], cueStyles: [
            ["font_family": .string("Inter"), "text_color": .string("#FF0000"), "size_px": .number(100)],
            ["font_family": .string("Pacifico"), "text_color": .string("#00FF00"), "size_px": .number(120)]
        ])
        XCTAssertEqual(layers.map { $0.runs.first?.fontSize }, [100, 120])
        XCTAssertTrue(try XCTUnwrap(layers[0].runs.first?.fontAssetID).contains("Inter"))
        XCTAssertTrue(try XCTUnwrap(layers[1].runs.first?.fontAssetID).contains("Pacifico"))
        XCTAssertEqual(layers[0].runs.first?.fill.green, 0)
        XCTAssertEqual(layers[1].runs.first?.fill.red, 0)
        XCTAssertEqual(layers.map(\.anchorY), [768, 768])
    }

    func testDefaultCaptionFontMatchesTheSharedRegistry() throws {
        let layers = try cueLayers(meta: [:], cuePhases: [nil])
        XCTAssertTrue(try XCTUnwrap(layers.first?.runs.first?.fontAssetID).contains("TikTokSans-Regular"))
    }

    func testSentencePlacementMeasuresTheRenderedSentenceRatherThanEachStoredWord() async throws {
        var rows = [row("a", "We", 0), row("b", "went", 0.5), row("c", "out.", 1)]
        for index in rows.indices {
            rows[index].raw["font_family"] = .string("Inter")
            rows[index].raw["size_px"] = .number(78)
            rows[index].raw["alignment"] = .string("left")
        }
        let values = rows.map { row in JSONValue.object(row.raw.merging([
            "id": .string(row.id), "text": .string(row.text), "start_s": .number(row.startS), "end_s": .number(row.endS)
        ]) { _, new in new }) }
        let snapshot: [String: JSONValue] = [
            "editor_capabilities": .object(["caption_meta": .object(["editable": .bool(true)]), "caption_editor_style": .bool(true), "caption_style_scope": .bool(true)]),
            "editor_payload": .object(["sections": .object(["text_elements": .array(values), "caption_meta": .object(["style": .string("sentence"), "font_set": .bool(true), "font": .string("Pacifico")])])])
        ]
        let threadID = UUID()
        var caps = try XCTUnwrap(snapshot["editor_capabilities"]?.objectValue)
        caps["text_elements"] = .bool(true)
        let fake = EditorCommitSpy(
            draftSnapshot: DraftSnapshot(draftID: "d", itemID: "item", variantKey: "variant", draftRevision: 1, snapshotHash: "h", etag: "e", baseJobID: threadID.uuidString, baseGenerationID: "g1", snapshot: snapshot, canUndo: false, createdAt: .now),
            authoritativeVariant: ["render_destination": .string("device"), "resolved_archetype": .string("guided_story"), "text_elements": .array(values), "caption_meta": snapshot["editor_payload"]?.objectValue?["sections"]?.objectValue?["caption_meta"] ?? .object([:]), "editor_capabilities": .object(caps)])
        let session = NativeEditorSession(draft: EditorDraft(projectID: threadID, clips: [], text: [], captions: CaptionStyle(enabled: true, style: "sentence"), music: nil, revision: 0))
        await session.load(api: fake, threadID: threadID)
        XCTAssertTrue(session.offersCaptionStyleScope)
        let font = try XCTUnwrap(NativeFontCatalog.shared.fontURL(for: "Pacifico"))
        for placement in [NativeTextBlockPlacement.left, .right] {
            session.placeCaptions(.all, at: placement)
            XCTAssertNil(session.captionPlacementMessage)
            let layers = try laneLayers(session.document.textElements, meta: session.document.captionMeta)
            let layer = try XCTUnwrap(layers["a"])
            XCTAssertEqual(layer.runs.first?.text, "We went out.")
            let bounds = try XCTUnwrap(AuthoredTextLayout.blockBounds(of: layer, fontURL: font))
            XCTAssertGreaterThanOrEqual(bounds.minX / 1080, NativeTextBlockGeometry.safeRect.minX - 0.002)
            XCTAssertLessThanOrEqual(bounds.maxX / 1080, NativeTextBlockGeometry.safeRect.maxX + 0.002)
        }
    }

    func testScopedCaptionsMatchSyntheticPreviewAndExportPixels() async throws {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let folder = root.appendingPathComponent(".dev/caption-scope-proof", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let directory = folder.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let width = 1080, height = 1920
        let context = CIContext()
        let space = try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB))
        let base = directory.appendingPathComponent("synthetic-base.png")
        try context.writePNGRepresentation(of: CIImage(color: CIColor(red: 0.2, green: 0.2, blue: 0.2)).cropped(to: CGRect(x: 0, y: 0, width: width, height: height)), to: base, format: .RGBA8, colorSpace: space)
        let asset = MediaAsset(id: "synthetic", relativePath: "synthetic-base.png", fingerprint: try SHA256Fingerprinter().fingerprint(file: base), duration: 2, naturalSize: MediaSize(width: 1080, height: 1920))
        let source = ResolvedEditorSource(clipIndex: 0, mediaID: "synthetic", asset: asset, url: base)
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 2, trimIn: 0, trimOut: 2, sourceDuration: 2, slotID: "slot")
        let cues = [
            EditorCaptionCue(id: "one", startS: 0, endS: 1, text: "Hi", raw: ["font_family": .string("Inter"), "text_color": .string("#FF0000")]),
            EditorCaptionCue(id: "two", startS: 1, endS: 2, text: "Hi", raw: ["font_family": .string("Pacifico"), "text_color": .string("#00FF00")])
        ]
        let meta: [String: JSONValue] = ["style": .string("sentence"), "stroke_width": .number(0), "shadow_enabled": .bool(false), "appearance": .object([
            "line_overrides": .object(["one": .object(["size_px": .number(150), "position_x_frac": .number(0.3), "position_y_frac": .number(0.25)]),
                                        "two": .object(["size_px": .number(78), "position_x_frac": .number(0.7), "position_y_frac": .number(0.65)])])
        ])]
        let document = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 2)], captionMeta: meta, captionCues: cues)
        let items = cues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
        let program = try compiler().compile(document: document, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)
        let output = directory.appendingPathComponent("caption-scopes.mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: directory.appendingPathComponent("state")), branding: .none).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let preview = try await AVPlayerPreviewComposer(branding: .none).makePreview(recipe: program.recipe, assetURLs: program.assetURLs)
        var report: [[String: Any]] = []
        for (index, time) in [0.5, 1.5].enumerated() {
            var pixels: [[UInt8]] = []
            for (name, sourceAsset, composition) in [("preview", preview.playerItem.asset, preview.playerItem.videoComposition), ("export", AVURLAsset(url: output) as AVAsset, nil)] {
                let generator = AVAssetImageGenerator(asset: sourceAsset)
                generator.videoComposition = composition
                generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
                let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
                let ci = CIImage(cgImage: image, options: [.colorSpace: NSNull()])
                var bytes = [UInt8](repeating: 0, count: width * height * 4)
                context.render(ci, toBitmap: &bytes, rowBytes: width * 4, bounds: CGRect(x: 0, y: 0, width: width, height: height), format: .RGBA8, colorSpace: nil)
                pixels.append(bytes)
                try context.writePNGRepresentation(of: ci, to: directory.appendingPathComponent("\(name)-\(index).png"), format: .RGBA8, colorSpace: space)
            }
            let difference = zip(pixels[0], pixels[1]).reduce(0.0) { $0 + Double(abs(Int($1.0) - Int($1.1))) } / Double(pixels[0].count)
            XCTAssertLessThan(difference, 6)
            let ink = stride(from: 0, to: pixels[1].count, by: 4).filter { offset in
                index == 0 ? pixels[1][offset] > 150 && pixels[1][offset + 1] < 100 : pixels[1][offset + 1] > 150 && pixels[1][offset] < 100
            }
            XCTAssertGreaterThan(ink.count, 200)
            let x = ink.reduce(0.0) { $0 + Double(($1 / 4) % width) } / Double(max(1, ink.count)) / Double(width)
            XCTAssertEqual(x, index == 0 ? 0.3 : 0.7, accuracy: 0.04)
            report.append(["time": time, "mean_pixel_difference": difference, "colored_ink_pixels": ink.count, "ink_center_x": x])
        }
        try JSONSerialization.data(withJSONObject: report, options: .prettyPrinted).write(to: directory.appendingPathComponent("comparison.json"))
        print("CAPTION_SCOPE_EXPORT_PROOF \(directory.path)")
    }

    // MARK: KRI-1703 caption alignment guides
    //
    // Failure modes, written before the code:
    //  (a) cues of different widths drift: Center solves one x from the widest cue, so under left alignment the
    //      others keep their left edge instead of sharing a centre line;
    //  (b) a per-line `position_x_frac` survives Center, Left, Right or an alignment change;
    //  (c) Left and Right are not mirrored (0.06 / 0.82 writers, 80/1080 / 1000/1080 fallbacks);
    //  (d) a wrapped cue is off-centre or wraps wider than a side guide allows;
    //  (e) landscape is solved against the portrait canvas;
    //  (f) the preview and the export disagree;
    //  (g) a dragged line keeps its x after Center, or loses its own y or size;
    //  (h) Undo does not restore the previous positions in one step;
    //  (i) regular text or titles move, or a stored position is rewritten on open.

    private static let guideCues: [(id: String, text: String)] = [
        ("cue-1", "Hi"),
        ("cue-2", "Simit ve cay fiyatlar uygun"),
        ("cue-3", "Simit ve cay fiyatlar uygun degil mi bugun hepsi burada hemen gel"),
    ]
    private static let guideInk: [String: [String: JSONValue]] = [
        "cue-1": ["font_family": .string("Inter"), "text_color": .string("#FF0000")],
        "cue-2": ["font_family": .string("Inter"), "text_color": .string("#00FF00")],
        "cue-3": ["font_family": .string("Inter"), "text_color": .string("#0000FF")],
    ]
    private static let draggedLeftAligned: [String: JSONValue] = [
        "alignment": .string("left"), "position_x_frac": .number(0.2), "max_width_frac": .number(0.78),
        "line_overrides": .object(["cue-2": .object(["position_x_frac": .number(0.55), "position_y_frac": .number(0.4), "size_px": .number(96)])]),
    ]

    private func guideSession(orientation: String?) async -> NativeEditorSession {
        let (session, _) = await loaded(storedAppearance: Self.draggedLeftAligned, storedCueOverrides: Self.guideInk,
                                        storedCues: Self.guideCues, orientation: orientation)
        return session
    }

    private func appearance(_ session: NativeEditorSession) -> [String: JSONValue] {
        session.document.captionMeta["appearance"]?.objectValue ?? [:]
    }

    private func lineOverrides(_ session: NativeEditorSession) -> [String: JSONValue] {
        appearance(session)["line_overrides"]?.objectValue ?? [:]
    }

    /// Each cue's ink box (left, right edge in canvas fractions) in the preview and the export, one frame per cue.
    private func guideInkBoxes(_ session: NativeEditorSession, meta captionMeta: [String: JSONValue]? = nil, width: Int, height: Int, label: String) async throws
        -> (recipe: [String: (left: Double, right: Double)], preview: [String: (left: Double, right: Double)], export: [String: (left: Double, right: Double)]) {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let directory = root.appendingPathComponent(".dev/caption-guide-proof/\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let context = CIContext()
        let space = try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB))
        let base = directory.appendingPathComponent("synthetic-base.png")
        try context.writePNGRepresentation(of: CIImage(color: CIColor(red: 0.2, green: 0.2, blue: 0.2)).cropped(to: CGRect(x: 0, y: 0, width: width, height: height)), to: base, format: .RGBA8, colorSpace: space)
        let asset = MediaAsset(id: "synthetic", relativePath: "synthetic-base.png", fingerprint: try SHA256Fingerprinter().fingerprint(file: base), duration: 3, naturalSize: MediaSize(width: Double(width), height: Double(height)))
        let source = ResolvedEditorSource(clipIndex: 0, mediaID: "synthetic", asset: asset, url: base)
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 3, trimIn: 0, trimOut: 3, sourceDuration: 3, slotID: "slot")
        var meta = captionMeta ?? session.document.captionMeta
        meta["style"] = .string("sentence"); meta["stroke_width"] = .number(0); meta["shadow_enabled"] = .bool(false)
        let document = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 3)],
                                      captionMeta: meta, captionCues: session.document.captionCues, orientation: session.document.orientation)
        let items = document.captionCues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
        let program = try compiler().compile(document: document, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)
        let font = try XCTUnwrap(NativeFontCatalog.shared.fontURL(for: "Inter"))
        var recipe: [String: (left: Double, right: Double)] = [:]
        for layer in program.recipe.textLayers {
            let bounds = try XCTUnwrap(AuthoredTextLayout.blockBounds(of: layer, fontURL: font))
            recipe[layer.id.replacingOccurrences(of: "caption-", with: "")] = (bounds.minX / Double(width), bounds.maxX / Double(width))
        }
        let output = directory.appendingPathComponent("\(label).mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: directory.appendingPathComponent("state")), branding: .none).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let preview = try await AVPlayerPreviewComposer(branding: .none).makePreview(recipe: program.recipe, assetURLs: program.assetURLs)
        var boxes: [String: [String: (left: Double, right: Double)]] = ["preview": [:], "export": [:]]
        for (index, cue) in document.captionCues.enumerated() {
            for (name, sourceAsset, composition) in [("preview", preview.playerItem.asset, preview.playerItem.videoComposition), ("export", AVURLAsset(url: output) as AVAsset, nil)] {
                let generator = AVAssetImageGenerator(asset: sourceAsset)
                generator.videoComposition = composition
                generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
                let image = try await generator.image(at: CMTime(seconds: Double(index) + 0.5, preferredTimescale: 600)).image
                let ci = CIImage(cgImage: image, options: [.colorSpace: NSNull()])
                var bytes = [UInt8](repeating: 0, count: width * height * 4)
                context.render(ci, toBitmap: &bytes, rowBytes: width * 4, bounds: CGRect(x: 0, y: 0, width: width, height: height), format: .RGBA8, colorSpace: nil)
                try context.writePNGRepresentation(of: ci, to: directory.appendingPathComponent("\(label)-\(name)-\(cue.id).png"), format: .RGBA8, colorSpace: space)
                let channel = index
                let other1 = (channel + 1) % 3
                let other2 = (channel + 2) % 3
                var left = width, right = -1
                for row in 0..<height {
                    for column in 0..<width {
                        let offset = (row * width + column) * 4
                        if bytes[offset + channel] > 150, bytes[offset + other1] < 100, bytes[offset + other2] < 100 {
                            left = min(left, column)
                            right = max(right, column)
                        }
                    }
                }
                XCTAssertGreaterThan(right, left, "\(label) \(name) \(cue.id) drew ink")
                boxes[name]?[cue.id] = (Double(left) / Double(width), Double(right + 1) / Double(width))
            }
        }
        return (recipe, boxes["preview"] ?? [:], boxes["export"] ?? [:])
    }

    /// What the compiler draws for a caption look written by hand: every cue shares the guide, no line owns an x.
    private func guideReference(_ session: NativeEditorSession, alignment: String, x: Double) -> [String: JSONValue] {
        var meta = session.document.captionMeta
        var appearance = meta["appearance"]?.objectValue ?? [:]
        appearance["alignment"] = .string(alignment)
        appearance["position_x_frac"] = .number(x)
        var overrides = appearance["line_overrides"]?.objectValue ?? [:]
        for (id, value) in overrides {
            var own = value.objectValue ?? [:]
            own["position_x_frac"] = nil
            overrides[id] = .object(own)
        }
        appearance["line_overrides"] = .object(overrides)
        meta["appearance"] = .object(appearance)
        return meta
    }

    func testCenterLeftRightAlignEveryCaptionToTheFrameGuidesInPreviewAndExport() async throws {
        for (width, height, orientation) in [(1080, 1920, "portrait"), (1920, 1080, "landscape")] {
            let session = await guideSession(orientation: orientation)
            XCTAssertEqual(session.document.orientation, orientation)
            for (placement, alignment, guide) in [(NativeTextBlockPlacement.center, "center", 0.5), (.left, "left", 0.22), (.right, "right", 0.78)] {
                let undoBefore = session.undoHistoryCount
                let before = session.document
                session.placeCaptions(.all, at: placement)
                XCTAssertNil(session.captionPlacementMessage, "\(orientation) \(alignment)")
                XCTAssertEqual(session.undoHistoryCount, undoBefore + 1, "\(orientation) \(alignment): one undo step")
                XCTAssertEqual(appearance(session)["alignment"]?.stringValue, alignment, "\(orientation) \(alignment)")
                XCTAssertEqual(try XCTUnwrap(appearance(session)["position_x_frac"]?.numberValue), guide, accuracy: 0.0005, "\(orientation) \(alignment)")
                for (id, value) in lineOverrides(session) {
                    XCTAssertNil(value.objectValue?["position_x_frac"], "\(orientation) \(alignment): \(id) keeps no x of its own")
                }
                let dragged = try XCTUnwrap(lineOverrides(session)["cue-2"]?.objectValue)
                XCTAssertEqual(dragged["position_y_frac"]?.numberValue, 0.4, "the dragged line keeps its own height")
                XCTAssertEqual(dragged["size_px"]?.numberValue, 96, "the dragged line keeps its own size")

                let label = "\(orientation)-\(alignment)"
                let drawn = try await guideInkBoxes(session, width: width, height: height, label: label)
                let reference = try await guideInkBoxes(session, meta: guideReference(session, alignment: alignment, x: guide),
                                                        width: width, height: height, label: label + "-reference")
                for cue in Self.guideCues {
                    let block = try XCTUnwrap(drawn.recipe[cue.id])
                    switch alignment {
                    case "left": XCTAssertEqual(block.left, 0.22, accuracy: 0.0005, "\(label) \(cue.id) left edge")
                    case "right": XCTAssertEqual(block.right, 0.78, accuracy: 0.0005, "\(label) \(cue.id) right edge")
                    default: XCTAssertEqual((block.left + block.right) / 2, 0.5, accuracy: 0.0005, "\(label) \(cue.id) centre")
                    }
                    if alignment != "center" { XCTAssertLessThanOrEqual(block.right - block.left, 0.56 + 0.0005, "\(label) \(cue.id) wraps within the side width") }
                    for (name, mine, wanted) in [("preview", drawn.preview, reference.preview), ("export", drawn.export, reference.export)] {
                        let ink = try XCTUnwrap(mine[cue.id]), expected = try XCTUnwrap(wanted[cue.id])
                        XCTAssertEqual(ink.left * Double(width), expected.left * Double(width), accuracy: 2, "\(label) \(name) \(cue.id) ink left")
                        XCTAssertEqual(ink.right * Double(width), expected.right * Double(width), accuracy: 2, "\(label) \(name) \(cue.id) ink right")
                    }
                }
                session.undo()
                XCTAssertEqual(session.document, before, "\(label): Undo restores the previous positions")
                session.redo()
            }
        }
    }

    func testAlignmentButtonsWriteTheGuideAndClearEveryLinesOwnX() async throws {
        let session = await guideSession(orientation: nil)
        let before = session.document
        for (alignment, guide) in [("center", 0.5), ("left", 0.22), ("right", 0.78)] {
            session.setCaptionAppearance(key: "alignment", value: .string(alignment))
            XCTAssertEqual(appearance(session)["alignment"]?.stringValue, alignment)
            XCTAssertEqual(try XCTUnwrap(appearance(session)["position_x_frac"]?.numberValue), guide, accuracy: 0.0005, alignment)
            for (id, value) in lineOverrides(session) { XCTAssertNil(value.objectValue?["position_x_frac"], "\(alignment): \(id)") }
            XCTAssertEqual(lineOverrides(session)["cue-2"]?.objectValue?["position_y_frac"]?.numberValue, 0.4)
            XCTAssertEqual(session.captionPosition(id: "cue-2").x, CGFloat(guide), accuracy: 0.0005, alignment)
        }
        session.undo(); session.undo(); session.undo()
        XCTAssertEqual(session.document, before)
    }

    func testCaptionGestureAppliesAtOnceAndOptionalAllIsOneUndoStep() async {
        let (session, _) = await loaded()
        session.setCaptionStyleSize(.line("cue-2"), size: 120)
        let before = session.document
        let undoBefore = session.undoHistoryCount
        session.beginDirectManipulation()
        for value in [0.4, 0.45, 0.5] {
            session.setCaptionGesturePosition(id: "cue-1", position: CGPoint(x: 0.5, y: value))
            XCTAssertNil(session.gestureOffer?.id)
        }
        session.setCaptionGestureSize(id: "cue-1", size: 150)
        session.endDirectManipulation()
        // Released: this caption has the change, the others not yet; "all" is only offered.
        XCTAssertEqual(session.gestureOffer?.id, "cue-1")
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), 150)
        XCTAssertEqual(session.captionStyleSize(.line("cue-2")), 120)
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        session.finishGestureOffer(applyToAll: true)
        XCTAssertNil(session.gestureOffer?.id)
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), 150)
        XCTAssertEqual(session.captionStyleSize(.line("cue-2")), 150)
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        session.undo()
        XCTAssertEqual(session.document, before)
    }

    func testPositionOnlyApplyAllRetainsSizesFontsAndColorsAndIsOneUndo() async throws {
        let appearance: [String: JSONValue] = ["line_overrides": .object([
            "cue-1": .object(["size_px": .number(100), "position_x_frac": .number(0.2), "position_y_frac": .number(0.3)]),
            "cue-2": .object(["size_px": .number(120), "position_x_frac": .number(0.7), "position_y_frac": .number(0.6)])
        ])]
        let own: [String: [String: JSONValue]] = [
            "cue-1": ["font_family": .string("Inter"), "text_color": .string("#FF0000")],
            "cue-2": ["font_family": .string("Pacifico"), "text_color": .string("#00FF00")]
        ]
        let (session, _) = await loaded(storedAppearance: appearance, storedCueOverrides: own)
        let before = session.document
        let undoBefore = session.undoHistoryCount
        session.beginDirectManipulation()
        session.setCaptionGesturePosition(id: "cue-1", position: CGPoint(x: 0.5, y: 0.4))
        session.endDirectManipulation()
        session.finishGestureOffer(applyToAll: true)
        for id in ["cue-1", "cue-2"] {
            XCTAssertEqual(session.captionPosition(id: id), CGPoint(x: 0.5, y: 0.4))
            let cue = try XCTUnwrap(session.document.captionCues.first { $0.id == id })
            XCTAssertEqual(cue.raw["font_family"], own[id]?["font_family"])
            XCTAssertEqual(cue.raw["text_color"], own[id]?["text_color"])
        }
        XCTAssertEqual(session.captionStyleSize(.line("cue-1")), 100)
        XCTAssertEqual(session.captionStyleSize(.line("cue-2")), 120)
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        session.undo()
        XCTAssertEqual(session.document, before)
    }

    func testSizeOnlyApplyAllClearsBothSizeRepresentationsAndKeepsPositionFontAndColor() async throws {
        let appearance: [String: JSONValue] = ["line_overrides": .object([
            "cue-1": .object(["size_px": .number(100), "position_x_frac": .number(0.2), "position_y_frac": .number(0.3)]),
            "cue-2": .object(["size_px": .number(120), "position_x_frac": .number(0.7), "position_y_frac": .number(0.6)])
        ])]
        let own: [String: [String: JSONValue]] = [
            "cue-1": ["size_px": .number(110), "font_family": .string("Inter"), "text_color": .string("#FF0000")],
            "cue-2": ["size_px": .number(130), "font_family": .string("Pacifico"), "text_color": .string("#00FF00")]
        ]
        let (session, fake) = await loaded(storedAppearance: appearance, storedCueOverrides: own)
        session.setCaptionStyleSize(.all, size: 150)
        XCTAssertEqual(session.captionPosition(id: "cue-1"), CGPoint(x: 0.2, y: 0.3))
        XCTAssertEqual(session.captionPosition(id: "cue-2"), CGPoint(x: 0.7, y: 0.6))
        for id in ["cue-1", "cue-2"] {
            XCTAssertEqual(session.captionStyleSize(.line(id)), 150)
            let cue = try XCTUnwrap(session.document.captionCues.first { $0.id == id })
            XCTAssertNil(cue.raw["size_px"])
            XCTAssertEqual(cue.raw["font_family"], own[id]?["font_family"])
            XCTAssertEqual(cue.raw["text_color"], own[id]?["text_color"])
        }
        await session.save()
        XCTAssertEqual(fake.lastRequest?.captionMeta?["size_px"], .number(150))
        XCTAssertTrue(try XCTUnwrap(fake.lastRequest?.captionCues).allSatisfy { $0.objectValue?["size_px"] == nil })
    }

    func testAnOldPopCaptionShowsFadeSelectedAndPopIsNotOffered() async throws {
        let (session, fake) = await loaded(storedDefault: oldPopBounce, storedOverride: oldPopBounce)
        for scope in [NativeEditorSession.CaptionAnimationScope.all, .line("cue-1"), .line("cue-2")] {
            let shown = session.captionAnimationPhases(scope)
            XCTAssertEqual(shown["entrance"], .string("fade"), "\(scope)")
            XCTAssertEqual(shown["exit"], .string("fade"), "\(scope)")
            XCTAssertEqual(shown["loop"], .string("bounce"), "\(scope)")
        }
        XCTAssertFalse(session.hasUnsavedChanges, "reading an old pop is not an edit")
        let before = session.document.captionMeta["animation_phases"]
        session.setCaptionPhase(.all, phase: "entrance", effect: "pop")
        session.setCaptionPhase(.line("cue-1"), phase: "exit", effect: "pop")
        XCTAssertEqual(session.document.captionMeta["animation_phases"], before, "Pop can no longer be picked")
        XCTAssertFalse(session.hasUnsavedChanges)
        XCTAssertNil(fake.lastRequest)
    }

    func testAnOldPopTextLaneRowPreviewsAsFade() throws {
        var rows = sentenceRows
        rows[0] = row("a", "We", 0, phases: oldPopBounce)
        let layers = try laneLayers(rows, meta: ["style": .string("sentence")])
        XCTAssertEqual(layers["a"]?.animationPhases?.entrance, .fade, "a line enters on its first row")
        XCTAssertEqual(layers["c"]?.animationPhases?.exit, .fade, "and exits on its last")
    }

    func testAllCaptionsClearsLineOverridesInOneUndoStepAndSavesBoth() async throws {
        let (session, fake) = await loaded(storedOverride: fadeBounce)
        XCTAssertEqual(session.captionAnimationPhases(.all)["entrance"], .string("fade"), "unset cue captions fade in today")
        XCTAssertEqual(session.captionAnimationPhases(.line("cue-2")), fadeBounce)
        session.setCaptionPhase(.line("cue-1"), phase: "loop", effect: "float")
        XCTAssertEqual(session.captionAnimationPhases(.line("cue-1"))["loop"], .string("float"))
        let undoBefore = session.undoHistoryCount
        session.setCaptionPhase(.all, phase: "entrance", effect: "fade")
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        XCTAssertTrue(session.document.captionCues.allSatisfy { $0.raw["animation_phases"] == nil })
        for line in ["cue-1", "cue-2"] {
            XCTAssertEqual(session.captionAnimationPhases(.line(line))["entrance"], .string("fade"))
            XCTAssertEqual(session.captionAnimationPhases(.line(line))["loop"], .string("none"), "the default replaces the line's own")
        }

        session.undo()
        XCTAssertEqual(session.captionAnimationPhases(.line("cue-2")), fadeBounce)
        XCTAssertNil(session.document.captionMeta["animation_phases"])
        session.redo()

        await session.save()
        let request = try XCTUnwrap(fake.lastRequest)
        XCTAssertEqual(request.captionMeta?["animation_phases"]?.objectValue?["entrance"], .string("fade"))
        let cues = try XCTUnwrap(request.captionCues, "the stored override is cleared on the server too")
        XCTAssertEqual(cues.count, 2)
        XCTAssertTrue(cues.allSatisfy { $0.objectValue?["animation_phases"] == nil })
    }

    func testUnsetSavesCarryNoPhasesAndTheStoredDefaultReloads() async throws {
        let (plain, fake) = await loaded()
        plain.setCaptionSize(90)
        await plain.save()
        let wire = String(decoding: try JSONEncoder().encode(try XCTUnwrap(fake.lastRequest)), as: UTF8.self)
        XCTAssertFalse(wire.contains("animation_phases"))

        let (reloaded, _) = await loaded(storedDefault: fadeBounce)
        XCTAssertEqual(reloaded.captionAnimationPhases(.all), fadeBounce)
        XCTAssertEqual(reloaded.captionAnimationPhases(.line("cue-1")), fadeBounce)
        XCTAssertFalse(reloaded.hasUnsavedChanges)
    }

    func testAllCaptionsShowsATextMotionEntranceAndReplacesItInOneUndoStep() async throws {
        let (session, fake) = await loaded(storedOverride: fadeBounce, storedTextMotion: silk)
        XCTAssertEqual(session.captionAnimationPhases(.all), silk, "the Text motion entrance is the shown default")
        XCTAssertEqual(session.captionAnimationPhases(.line("cue-1")), silk)
        XCTAssertFalse(session.hasUnsavedChanges)
        let undoBefore = session.undoHistoryCount
        session.setCaptionPhase(.all, phase: "entrance", effect: "echoStack")
        XCTAssertEqual(session.undoHistoryCount, undoBefore + 1)
        XCTAssertNil(session.document.captionMeta["appearance"]?.objectValue?["animation_phases"])
        XCTAssertEqual(session.document.captionMeta["animation_phases"]?.objectValue?["entrance"], .string("echoStack"))
        XCTAssertTrue(session.document.captionCues.allSatisfy { $0.raw["animation_phases"] == nil })
        session.undo()
        XCTAssertEqual(session.captionAnimationPhases(.all), silk)
        XCTAssertEqual(session.captionAnimationPhases(.line("cue-2")), fadeBounce)
        session.redo()
        await session.save()
        let request = try XCTUnwrap(fake.lastRequest)
        XCTAssertNil(request.captionMeta?["appearance"]?.objectValue?["animation_phases"])
        XCTAssertEqual(request.captionMeta?["animation_phases"]?.objectValue?["entrance"], .string("echoStack"))
    }

    // Failure modes: switching loses words, rewrites timing, leaves generated size
    // on Sentence, or saves a different selection from the one shown in the picker.
    func testVoiceoverOpensOnFrequentAndSavesTheNewRhythm() async throws {
        let tokens = ["First", "we", "pack"]
        var overrides: [String: [String: JSONValue]] = [:]
        let rows = tokens.enumerated().map { i, text in
            let id = i == 0 ? "line" : "line-w" + String(i)
            overrides[id] = [
                "rhythm_source": .string("line"), "size_px": .number(i == 2 ? 92 : 78),
                "start_s": .number(Double(i) / 2), "end_s": .number(Double(i + 1) / 2),
                "words": .array([.object(["text": .string(text), "start_s": .number(Double(i) / 2),
                                          "end_s": .number(Double(i + 1) / 2)])])
            ]
            return (id: id, text: text)
        }
        let (session, fake) = await loaded(archetype: "narrated", storedAppearance: ["rhythm": .string("frequent")],
                                           storedCueOverrides: overrides, storedCues: rows)
        XCTAssertEqual(session.captionDisplay, .frequent)
        XCTAssertEqual(session.availableCaptionDisplays, [.sentence, .word, .alternating, .steady, .frequent])
        session.setCaptionDisplay("sentence")
        XCTAssertEqual(session.document.captionCues.map { $0.text }, ["First we pack"])
        session.setCaptionDisplay("steady")
        XCTAssertEqual(session.captionDisplay, .steady)
        await session.save()
        let request = try XCTUnwrap(fake.lastRequest)
        XCTAssertEqual(request.captionMeta?["appearance"]?.objectValue?["rhythm"], .string("steady"))
        XCTAssertEqual(request.captionCues?.compactMap { $0.objectValue?["text"]?.stringValue }, tokens)
        XCTAssertEqual(request.captionCues?.last?.objectValue?["end_s"], .number(1.5))
    }

    // Long lines used to stay whole even with precise word timings. A rushed ending
    // must stay readable, and switching back must recover the original timing.
    func testFrequentRegroupsLongSpeechWithoutFlashingShortWords() async throws {
        let tokens = ["They", "press", "high", "up", "today", "as", "well"]
        let times = [0.0, 0.68, 1.24, 1.58, 2.24, 2.64, 2.9, 3.0]
        let words = tokens.enumerated().map { i, text in
            JSONValue.object(["text": .string(text), "start_s": .number(times[i]), "end_s": .number(times[i + 1])])
        }
        let (session, fake) = await loaded(storedCueOverrides: ["a": ["words": .array(words), "end_s": .number(3)]],
                                           storedCues: [("a", tokens.joined(separator: " "))])
        session.setCaptionDisplay("word")
        session.setCaptionDisplay("frequent")
        let cues = session.document.captionCues
        XCTAssertEqual(cues.map(\.text), ["They", "press", "high", "up", "today", "as well"])
        XCTAssertEqual(cues.map(\.startS), Array(times.prefix(6)))
        XCTAssertEqual(cues.flatMap { $0.raw["words"]?.arrayValue ?? [] }, words)
        session.setCaptionDisplay("sentence")
        XCTAssertEqual(session.document.captionCues.map(\.text), [tokens.joined(separator: " ")])
        session.undo()
        await session.save()
        XCTAssertEqual(fake.lastRequest?.captionCues?.count, 6)
        XCTAssertEqual(fake.lastRequest?.captionMeta?["appearance"]?.objectValue?["rhythm"], .string("frequent"))
    }

    // Older drafts have timings but no saved placements. A highlight must build
    // on screen, survive Save and reopen, and leave adjacent speech in its lane.
    func testFrequentPlacesStaggeredWordsOnAnExistingEdit() async throws {
        let rows = [("a", "Read the game"), ("b", "Find the space")]
        var raw: [String: [String: JSONValue]] = [:]
        for (index, row) in rows.enumerated() {
            raw[row.0] = ["words": .array(row.1.split(separator: " ").enumerated().map { i, token in
                .object(["text": .string(String(token)), "start_s": .number(Double(index) + Double(i)/3),
                         "end_s": .number(Double(index) + Double(i+1)/3)])
            })]
        }
        for format in ["subtitled", "narrated"] {
            let (session, fake) = await loaded(archetype: format, storedCueOverrides: raw, storedCues: rows)
            session.setCaptionDisplay("frequent")
            let spots = lineOverrides(session)
            XCTAssertEqual(spots.count, 3)
            XCTAssertNil(spots["b"])
            for key in ["position_x_frac", "position_y_frac", "size_px"] {
                XCTAssertGreaterThan(Set(spots.values.compactMap { $0.objectValue?[key]?.numberValue }).count, 1)
            }
            let cues = session.document.captionCues
            let ends = NativeEditorRenderCompiler.scatteredCaptionEnds(cues, overrides: spots)
            XCTAssertEqual(ends["a"], 1)
            XCTAssertEqual(ends["a-w1"], 1)
            session.setCaptionDisplay("frequent")
            XCTAssertEqual(lineOverrides(session), spots)
            XCTAssertEqual(session.document.captionCues, cues)
            await session.save()
            let request = try XCTUnwrap(fake.lastRequest)
            let saved = try XCTUnwrap(request.captionCues?.compactMap { $0.objectValue })
            let pairs = try saved.map { (try XCTUnwrap($0["id"]?.stringValue), try XCTUnwrap($0["text"]?.stringValue)) }
            let (reopened, _) = await loaded(archetype: format, storedAppearance: request.captionMeta?["appearance"]?.objectValue,
                storedCueOverrides: Dictionary(uniqueKeysWithValues: zip(pairs.map { $0.0 }, saved)), storedCues: pairs)
            XCTAssertEqual(lineOverrides(reopened), spots)
            reopened.setCaptionDisplay("sentence")
            XCTAssertTrue(lineOverrides(reopened).isEmpty)
            XCTAssertEqual(reopened.document.captionCues.map(\.text), rows.map { $0.1 })
            reopened.setCaptionDisplay("frequent")
            XCTAssertEqual(lineOverrides(reopened), spots)
        }
    }

    func testFrequentVariesHeightAndKeepsTheEmphasisOffShortConnectors() async throws {
        let rows = [("first", "One more game"), ("second", "Bence doğru ve")]
        var raw: [String: [String: JSONValue]] = [:]
        for (index, row) in rows.enumerated() {
            let start = Double(index * 8)
            raw[row.0] = ["start_s": .number(start), "end_s": .number(start + 1.5),
                          "words": .array(row.1.split(separator: " ").enumerated().map { i, token in
                .object(["text": .string(String(token)), "start_s": .number(start + Double(i)/2),
                         "end_s": .number(start + Double(i+1)/2)])
            })]
        }
        let (session, _) = await loaded(storedCueOverrides: raw, storedCues: rows)
        session.setCaptionDisplay("frequent")
        let spots = lineOverrides(session)
        func value(_ id: String, _ key: String) throws -> Double {
            try XCTUnwrap(spots[id]?.objectValue?[key]?.numberValue)
        }
        XCTAssertGreaterThan(try value("first", "position_y_frac"), 0.5)
        XCTAssertLessThan(try value("second-w2", "position_y_frac"), 0.4)
        XCTAssertGreaterThan(try value("second-w1", "size_px"), try value("second-w2", "size_px"))
    }

    func testSavedStackCannotHoldAcrossTheOrdinaryLine() throws {
        let spots = ["cue-0": 0.68, "cue-1": 0.76].mapValues { y in
            JSONValue.object(["scatter_group": .string("cue-0"), "size_px": .number(70),
                              "position_x_frac": .number(0.5), "position_y_frac": .number(y)])
        }
        for (lane, end) in [(0.72, 1.0), (0.3, 2.0)] {
            let appearance: JSONValue = .object(["rhythm": .string("frequent"), "position_y_frac": .number(lane),
                                                  "line_overrides": .object(spots)])
            let layers = try cueLayers(meta: ["appearance": appearance], cuePhases: [nil, nil])
            XCTAssertEqual(layers.first?.end, end)
        }
    }

    // Long phrases must build away from the ordinary line even without short sentences.
    func testMixedRhythmsShowStaggeredInkOutsideTheCaptionLane() async throws {
        let tokens = ["We", "walk", "by", "the", "water", "today"]
        let rows = (0..<9).map { ("line\($0)", tokens.joined(separator: " ")) }
        var raw: [String: [String: JSONValue]] = [:]
        for (i, row) in rows.enumerated() {
            let start = Double(i) * 2.25
            raw[row.0] = ["start_s": .number(start), "end_s": .number(start + 2.25),
                          "words": .array(tokens.enumerated().map { j, word in
                .object(["text": .string(word), "start_s": .number(start + Double(j) * 0.375),
                         "end_s": .number(start + Double(j + 1) * 0.375)])
            })]
        }
        let appearance: [String: JSONValue] = ["position_y_frac": .number(0.82), "max_width_frac": .number(0.56),
                                               "rhythm": .string("frequent")]
        let (session, _) = await loaded(storedAppearance: appearance, storedSize: 59, storedCueOverrides: raw, storedCues: rows)
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let base = root.appendingPathComponent("background.png")
        let context = CIContext()
        let space = try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB))
        try context.writePNGRepresentation(of: CIImage(color: .black).cropped(to: CGRect(x: 0, y: 0, width: 1080, height: 1920)),
                                           to: base, format: .RGBA8, colorSpace: space)
        let asset = MediaAsset(id: "still", relativePath: "background.png", fingerprint: try SHA256Fingerprinter().fingerprint(file: base),
                               duration: 3, naturalSize: MediaSize(width: 1080, height: 1920))
        let source = ResolvedEditorSource(clipIndex: 0, mediaID: "still", asset: asset, url: base)
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 3, trimIn: 0, trimOut: 3, sourceDuration: 3, slotID: "slot")
        var counts: [Int] = []
        for mode in ["alternating", "steady", "frequent", "alternating"] {
            session.setCaptionDisplay(mode)
            let cues = session.document.captionCues
            XCTAssertEqual(cues.map(\.text).joined(separator: " "), rows.map { $0.1 }.joined(separator: " "))
            counts.append(Set(cues.compactMap { $0.raw["rhythm_source"]?.stringValue }).count)
            XCTAssertFalse(lineOverrides(session).isEmpty, mode)
            let document = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 3)],
                                          captionMeta: session.document.captionMeta, captionCues: cues)
            let items = cues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
            let program = try compiler().compile(document: document, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)
            let preview = try await AVPlayerPreviewComposer(branding: .none).makePreview(recipe: program.recipe, assetURLs: program.assetURLs)
            let generator = AVAssetImageGenerator(asset: preview.playerItem.asset)
            generator.videoComposition = preview.playerItem.videoComposition
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            generator.maximumSize = CGSize(width: 270, height: 480)
            var heights: [Int] = []
            for time in [0.3, 0.7, 1.0] {
                let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
                let shot = XCTAttachment(image: UIImage(cgImage: image))
                shot.name = "\(mode) at \(time)"
                shot.lifetime = .keepAlways
                add(shot)
                var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
                context.render(CIImage(cgImage: image), toBitmap: &bytes, rowBytes: image.width * 4,
                               bounds: CGRect(x: 0, y: 0, width: image.width, height: image.height), format: .RGBA8, colorSpace: space)
                let ink = stride(from: 0, to: bytes.count, by: 4).filter { bytes[$0] > 150 }.map { $0 / 4 / image.width }
                let top = try XCTUnwrap(ink.min())
                let bottom = try XCTUnwrap(ink.max())
                heights.append(bottom - top)
                if time < 0.8 {
                    XCTAssertLessThan(Double(bottom) / Double(image.height), 0.75, mode)
                } else {
                    XCTAssertGreaterThan(Double(top) / Double(image.height), 0.75, mode)
                    XCTAssertLessThan(bottom - top, image.height / 18, mode)
                }
            }
            XCTAssertGreaterThan(heights[1], heights[0] + 8, mode)
        }
        XCTAssertLessThan(counts[0], counts[1])
        XCTAssertLessThan(counts[1], counts[2])
        XCTAssertEqual(counts.first, counts.last)
    }

    func testFrequentIsUnavailableWhenEveryTimedLineIsProtected() async {
        let words = ["Simit", "ve", "cay"].enumerated().map { i, token in
            JSONValue.object(["text": .string(token), "start_s": .number(Double(i)/3), "end_s": .number(Double(i+1)/3)])
        }
        let (session, _) = await loaded(storedCueOverrides: ["cue-1": ["words": .array(words), "size_px": .number(88)]])
        XCTAssertEqual(session.availableCaptionDisplays, [.sentence, .word])
        session.setCaptionDisplay("frequent")
        XCTAssertEqual(session.captionDisplay, .sentence)
    }

    func testCaptionRhythmSwitchIsReversibleAndSaved() async throws {
        let words = ["Simit", "ve", "cay"].enumerated().map { i, token in
            JSONValue.object(["text": .string(token), "start_s": .number(Double(i)/3), "end_s": .number(Double(i+1)/3)])
        }
        let (session, fake) = await loaded(storedCueOverrides: ["cue-1": ["words": .array(words)]])
        let before = session.document.captionCues
        XCTAssertEqual(session.captionDisplay, .sentence)
        session.setCaptionDisplay("frequent")
        XCTAssertEqual(session.captionDisplay, .frequent)
        XCTAssertEqual(session.document.captionCues.map { $0.text }, ["Simit", "ve", "cay", "Fiyatlar uygun"])
        session.undo()
        XCTAssertEqual(session.document.captionCues, before)
        session.redo()
        session.setCaptionDisplay("sentence")
        XCTAssertEqual(session.document.captionCues.map { $0.text }, before.map { $0.text })
        XCTAssertEqual(session.document.captionCues[0].raw["words"], .array(words))
        for value in ["word", "alternating", "steady", "frequent"] {
            session.setCaptionDisplay(value)
            XCTAssertEqual(session.captionDisplay.rawValue, value)
            XCTAssertEqual(session.document.captionCues.map { $0.text }.joined(separator: " "), "Simit ve cay Fiyatlar uygun")
        }
        await session.save()
        let request = try XCTUnwrap(fake.lastRequest)
        XCTAssertEqual(request.captionMeta?["appearance"]?.objectValue?["rhythm"], .string("frequent"))
        XCTAssertEqual(request.captionCues?.count, 4)
    }

    func testSwitchingDisplayOrHighlightKeepsTheChosenAnimation() async throws {
        let (session, fake) = await loaded(storedTextMotion: silk)
        session.setCaptionDisplay("word")
        XCTAssertEqual(session.captionAnimationPhases(.all), silk, "Word display keeps the Text motion entrance")
        XCTAssertNil(session.document.captionMeta["appearance"]?.objectValue?["animation_phases"])
        session.setCaptionDisplay("sentence")
        session.setCaptionAppearance(key: "highlight_spoken_word", value: .bool(true))
        session.setCaptionDisplay("word")
        XCTAssertEqual(session.captionAnimationPhases(.all), silk)
        await session.save()
        XCTAssertEqual(try XCTUnwrap(fake.lastRequest).captionMeta?["animation_phases"]?.objectValue, silk)

        let (chosen, _) = await loaded(storedDefault: fadeBounce)
        for display in ["word", "sentence", "word"] {
            chosen.setCaptionDisplay(display)
            XCTAssertEqual(chosen.captionAnimationPhases(.all), fadeBounce, display)
        }

        let (older, _) = await loaded(capability: false, storedTextMotion: silk)
        older.setCaptionDisplay("word")
        XCTAssertNil(older.document.captionMeta["animation_phases"], "a build that cannot save caption phases writes none")
    }

    func testATextLaneLineChangeLeavesOnlyThatRowsPhasesOnItsLine() async throws {
        let threadID = UUID()
        func wire(_ element: EditorTextElement) -> JSONValue {
            .object(element.raw.merging(["id": .string(element.id), "text": .string(element.text),
                                          "start_s": .number(element.startS), "end_s": .number(element.endS)]) { _, new in new })
        }
        var rows = sentenceRows
        rows[0] = row("a", "We", 0, phases: fadeBounce)
        let fake = EditorCommitSpy(
            draftSnapshot: DraftSnapshot(draftID: "d", itemID: "item", variantKey: "variant", draftRevision: 1, snapshotHash: "h",
                                         etag: "e", baseJobID: threadID.uuidString, baseGenerationID: "g1", snapshot: [:],
                                         canUndo: false, createdAt: .now),
            authoritativeVariant: [
                "render_destination": .string("device"),
                "text_elements": .array(rows.map(wire)),
                "caption_meta": .object(["enabled": .bool(true), "style": .string("sentence")]),
                "editor_capabilities": .object(["text_elements": .bool(true), "caption_meta": .object(["editable": .bool(true)]),
                                                "caption_animation": .bool(true)]),
            ]
        )
        let session = NativeEditorSession(draft: EditorDraft(projectID: threadID, clips: [], text: [],
                                                              captions: CaptionStyle(enabled: true, style: "sentence"), music: nil, revision: 0))
        await session.load(api: fake, threadID: threadID)
        XCTAssertEqual(session.captionAnimationPhases(.line("c")), fadeBounce, "row a governs the line c sits on")
        XCTAssertEqual(session.captionAnimationPhases(.all)["entrance"], .string("none"), "text-lane captions hold still today")

        session.setCaptionPhase(.line("c"), phase: "loop", effect: "float")
        let stored = Dictionary(uniqueKeysWithValues: session.document.textElements.map { ($0.id, $0.raw["animation_phases"]) })
        XCTAssertNil(stored["a"] ?? nil)
        XCTAssertEqual(stored["c"]??.objectValue?["loop"], .string("float"))
        XCTAssertEqual(stored["c"]??.objectValue?["entrance"], .string("fade"), "the line's look carries over to its new owner")
        XCTAssertNil(stored["d"] ?? nil, "the next line is untouched")
        XCTAssertEqual(session.captionAnimationPhases(.line("a"))["loop"], .string("float"))
    }
}
