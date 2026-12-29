import Foundation
import XCTest
import KriaMediaEngine
@testable import Kria

/// KRI-1778: a Talking caption is shown one row at a time at the creator's size, in the same pieces, at the same
/// times, in the editor preview and in the saved video.
///
/// The preview compiles captions on the phone (`NativeEditorRenderCompiler.captionParts`); the saved video is drawn
/// from the recipe the server compiles (`phone_captions.compile_caption_layers(single_line=True)`).
/// `Tests/Fixtures/KRI1778OneLineCaptions.json` (`documents`) holds the server's caption layers for Talking edits on
/// portrait, landscape and square canvases, centre/left/right, TikTok Sans, Anybody, Inter and Montserrat at 78-160
/// px, with English and Turkish lines, word times, an unusually long word and a box dragged off-centre, plus one at
/// the low default spot beside the Kria mark. It is regenerated and drift-checked by the API's
/// `tests/pipeline/test_caption_single_line_fit.py`. This test compiles the same edits with the preview compiler.
///
/// Failure modes, written before the code:
///  (a) the preview groups a cue differently from the saved video (another size, box width or measure);
///  (b) a piece is drawn on two rows, or below the chosen size although it fits;
///  (c) a piece starts or ends at another time than the saved video's, so captions jump on Save;
///  (d) a landscape or square canvas, or a dragged box, is fitted with the portrait centre box;
///  (f) the captions of one sentence are drawn at another size than the saved video's (KRI-1955: one size per sentence, set by
///      its longest word), in Sentence or in Word by Word; `sentence_layers` is what the server saves for this build.
///  (g) captions of one font in two scripts are drawn in another face than the saved video's, and so at another size;
///  (h) in Word by Word a word starts at another time than in the saved video, or shares the screen with another word.
///  (e) an edit opened from its render is not recognised as Talking, so its cues are not split at all (KRI-1844).
@MainActor final class OneLineCaptionParityTests: XCTestCase {
    func testThePreviewShowsTheSavedVideosOneRowPieces() throws {
        try assertThePreviewShowsTheSavedVideosPieces { document, cues in
            let meta: [String: JSONValue] = [
                "style": .string(document["caption_style"] as? String ?? "sentence"), "font": .string(try XCTUnwrap(document["font_family"] as? String)),
                "size_px": .number(try XCTUnwrap(document["size_px"] as? Double)),
                "appearance": .object(try Self.json([String: JSONValue].self, document["caption_editor_style"])),
            ]
            return EditorDocument(editFormat: "subtitled", captionMeta: meta, captionCues: cues, orientation: document["orientation"] as? String)
        }
    }

    /// KRI-1844 phone test: a project with a finished video opens from that video's variant, which names no edit format
    /// (`resolved_archetype: subtitled`, `render_destination: device`). The preview must split those captions too.
    func testAnEditOpenedFromItsRenderShowsTheSavedVideosOneRowPieces() throws {
        try assertThePreviewShowsTheSavedVideosPieces { document, cues in
            let variant: [String: JSONValue] = [
                "variant_id": .string("original_text"), "render_generation_id": .string("g1"), "render_status": .string("ready"),
                "render_destination": .string("device"), "resolved_archetype": .string("subtitled"),
                "voiceover_caption_style": .string(document["caption_style"] as? String ?? "sentence"),
                "voiceover_caption_font": .string(try XCTUnwrap(document["font_family"] as? String)),
                "caption_size_px": .number(try XCTUnwrap(document["size_px"] as? Double)),
                "caption_editor_style": try Self.json(JSONValue.self, document["caption_editor_style"]),
                "caption_cues": try Self.json(JSONValue.self, document["cues"]),
                "orientation": .string(try XCTUnwrap(document["orientation"] as? String)),
            ]
            // As `NativeEditorSession` opens a project that has a finished video.
            let draft = DraftSnapshot(draftID: "variant", itemID: "item", variantKey: "original_text", draftRevision: 0, snapshotHash: "",
                etag: "", baseJobID: nil, baseGenerationID: "g1", snapshot: [:], canUndo: false, createdAt: .now)
            let opened = EditorDocument(snapshot: draft.editorDraft(projectID: UUID(), authoritativeVariant: variant).serverSnapshot)
            XCTAssertEqual(opened.captionCues.map(\.text), cues.map(\.text))
            return opened
        }
    }

    private static func json<T: Decodable>(_ type: T.Type, _ value: Any?) throws -> T {
        try JSONDecoder().decode(T.self, from: JSONSerialization.data(withJSONObject: try XCTUnwrap(value)))
    }

    /// Compiles every shared Talking edit, as `make` opens it, with the preview compiler and compares it with the server's layers.
    private func assertThePreviewShowsTheSavedVideosPieces(
        _ make: (_ document: [String: Any], _ cues: [EditorCaptionCue]) throws -> EditorDocument) throws {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/KRI1778OneLineCaptions.json")
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let documents = try XCTUnwrap(object["documents"] as? [[String: Any]]) + XCTUnwrap(object["sentence_documents"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(documents.count, 13)
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        for document in documents {
            let name = try XCTUnwrap(document["name"] as? String)
            let canvas = try Self.json([String: Int].self, document["canvas"])
            let wordByWord = document["caption_style"] as? String == "word"
            let cues = try XCTUnwrap(document["cues"] as? [[String: Any]]).enumerated().map { index, cue in
                var raw: [String: JSONValue] = [:]
                if let words = cue["words"] { raw["words"] = try Self.json(JSONValue.self, words) }
                if let hidden = cue["hidden_spans"] { raw["hidden_spans"] = try Self.json(JSONValue.self, hidden) }
                return EditorCaptionCue(id: "cue-\(index)", startS: try XCTUnwrap(cue["start_s"] as? Double),
                                        endS: try XCTUnwrap(cue["end_s"] as? Double), text: try XCTUnwrap(cue["text"] as? String), raw: raw)
            }
            // `duration_s`: a video that ends before its last caption line does.
            let duration = try document["duration_s"].map { try XCTUnwrap($0 as? Double) } ?? (cues.map(\.endS).max() ?? 0) + 1
            var editorDocument = try make(document, cues)
            editorDocument.clips = [.init(id: "slot", clipIndex: 0, inS: 0, durationS: duration)]
            XCTAssertEqual(NativeEditorRenderCompiler.canvas(for: editorDocument),
                           Canvas(width: try XCTUnwrap(canvas["width"]), height: try XCTUnwrap(canvas["height"])), name)
            let source = ResolvedEditorSource(clipIndex: 0, mediaID: "original",
                asset: MediaAsset(id: "local", relativePath: "original.mp4", fingerprint: AssetFingerprint(hex: String(repeating: "a", count: 64), byteCount: 100), duration: duration),
                url: URL(fileURLWithPath: "/fixture/original.mp4"))
            let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: duration,
                                  trimIn: 0, trimOut: duration, sourceDuration: duration, slotID: "slot")
            let items = editorDocument.captionCues.map {
                NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS)
            }
            let preview = try compiler.compile(document: editorDocument, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)
                .recipe.textLayers.filter { $0.id.hasPrefix("caption-") }.sorted { $0.start < $1.start }
            let saved = try XCTUnwrap(document["sentence_layers"] as? [[String: Any]])
            XCTAssertEqual(preview.map { $0.runs.map(\.text).joined(separator: " ") }, saved.map { $0["text"] as? String ?? "" }, "\(name): pieces")
            for (layer, row) in zip(preview, saved) {
                // Highlighted rows hold one run per word in the preview; every other layer has the saved video's runs.
                let label = "\(name) \(layer.id)"
                XCTAssertEqual(Set(layer.runs.map(\.fontSize)), Set(try XCTUnwrap(row["sizes_px"] as? [Double])), "\(label): sizes")
                XCTAssertEqual(Set(layer.runs.map(\.fontAssetID)).sorted(), row["fonts"] as? [String], "\(label): face")
                if wordByWord {
                    // One word at a time: each run is one whole word, alone on its row while it is said.
                    let words = try XCTUnwrap(row["words"] as? [[String: Any]], label)
                    let karaoke = try XCTUnwrap(layer.karaoke, label)
                    XCTAssertEqual(karaoke.singleWord, true, "\(label): one word at a time")
                    XCTAssertEqual(karaoke.activeOnly, true, "\(label): only the spoken word")
                    XCTAssertEqual(layer.runs.map(\.text), words.map { $0["text"] as? String }, "\(label): words")
                    XCTAssertFalse(layer.runs.contains { $0.text.contains(where: \.isWhitespace) }, "\(label): one row per word")
                    XCTAssertEqual(karaoke.starts.count, words.count, "\(label): word times")
                    for (start, word) in zip(karaoke.starts, words) {
                        XCTAssertEqual(layer.start + start, try XCTUnwrap(word["start_s"] as? Double), accuracy: 0.002, "\(label): \(word)")
                    }
                } else {
                    XCTAssertEqual(Set(layer.runs.map(\.baselineY)).count, 1, "\(label): one row")
                    XCTAssertEqual(row["rows"] as? Int, 1, "\(label): one row in the saved video")
                }
                XCTAssertEqual(layer.start, try XCTUnwrap(row["start_s"] as? Double), accuracy: 0.001, "\(label): start")
                XCTAssertEqual(layer.end, try XCTUnwrap(row["end_s"] as? Double), accuracy: 0.001, "\(label): end")
            }
        }
    }
}
