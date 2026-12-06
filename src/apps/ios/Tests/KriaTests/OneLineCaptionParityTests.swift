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
///  (d) a landscape or square canvas, or a dragged box, is fitted with the portrait centre box.
@MainActor final class OneLineCaptionParityTests: XCTestCase {
    func testThePreviewShowsTheSavedVideosOneRowPieces() throws {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/KRI1778OneLineCaptions.json")
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let documents = try XCTUnwrap(object["documents"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(documents.count, 7)
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        func json<T: Decodable>(_ type: T.Type, _ value: Any?) throws -> T {
            try JSONDecoder().decode(T.self, from: JSONSerialization.data(withJSONObject: try XCTUnwrap(value)))
        }
        for document in documents {
            let name = try XCTUnwrap(document["name"] as? String)
            let canvas = try json([String: Int].self, document["canvas"])
            let size = try XCTUnwrap(document["size_px"] as? Double)
            let cues = try XCTUnwrap(document["cues"] as? [[String: Any]]).enumerated().map { index, cue in
                var raw: [String: JSONValue] = [:]
                if let words = cue["words"] { raw["words"] = try json(JSONValue.self, words) }
                return EditorCaptionCue(id: "cue-\(index)", startS: try XCTUnwrap(cue["start_s"] as? Double),
                                        endS: try XCTUnwrap(cue["end_s"] as? Double), text: try XCTUnwrap(cue["text"] as? String), raw: raw)
            }
            let meta: [String: JSONValue] = [
                "style": .string("sentence"), "font": .string(try XCTUnwrap(document["font_family"] as? String)),
                "size_px": .number(size), "appearance": .object(try json([String: JSONValue].self, document["caption_editor_style"])),
            ]
            let duration = (cues.map(\.endS).max() ?? 0) + 1
            let editorDocument = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: duration)],
                                                captionMeta: meta, captionCues: cues, orientation: document["orientation"] as? String)
            XCTAssertEqual(NativeEditorRenderCompiler.canvas(for: editorDocument),
                           Canvas(width: try XCTUnwrap(canvas["width"]), height: try XCTUnwrap(canvas["height"])), name)
            let source = ResolvedEditorSource(clipIndex: 0, mediaID: "original",
                asset: MediaAsset(id: "local", relativePath: "original.mp4", fingerprint: AssetFingerprint(hex: String(repeating: "a", count: 64), byteCount: 100), duration: duration),
                url: URL(fileURLWithPath: "/fixture/original.mp4"))
            let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: duration,
                                  trimIn: 0, trimOut: duration, sourceDuration: duration, slotID: "slot")
            let items = cues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
            let preview = try compiler.compile(document: editorDocument, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)
                .recipe.textLayers.filter { $0.id.hasPrefix("caption-") }.sorted { $0.start < $1.start }
            let saved = try XCTUnwrap(document["layers"] as? [[String: Any]])
            XCTAssertEqual(preview.map { $0.runs.map(\.text).joined(separator: " ") }, saved.map { $0["text"] as? String ?? "" }, "\(name): pieces")
            XCTAssertEqual(preview.map { $0.runs.first?.fontSize ?? 0 }, saved.map { $0["size_px"] as? Double ?? 0 }, "\(name): sizes")
            for (layer, row) in zip(preview, saved) {
                let label = "\(name) \(layer.id)"
                XCTAssertEqual(Set(layer.runs.map(\.baselineY)).count, 1, "\(label): one row")
                XCTAssertEqual(row["rows"] as? Int, 1, "\(label): one row in the saved video")
                XCTAssertEqual(layer.start, try XCTUnwrap(row["start_s"] as? Double), accuracy: 0.001, "\(label): start")
                XCTAssertEqual(layer.end, try XCTUnwrap(row["end_s"] as? Double), accuracy: 0.001, "\(label): end")
                if layer.runs.map(\.text).joined(separator: " ").contains(" ") {
                    XCTAssertEqual(layer.runs.first?.fontSize, size, "\(label): a piece of several words keeps the chosen size")
                }
            }
        }
    }
}
