import Foundation
import XCTest
import AVFoundation
import CoreImage
import KriaMediaEngine
@testable import Kria

/// KRI-1703 device evidence: a caption sits at the same place in the editor preview and in the saved
/// video, on its guide, whatever its length, on portrait and landscape canvases.
///
/// The editor preview compiles captions on the phone (`NativeEditorRenderCompiler`); the saved video is
/// drawn from the recipe the server compiles (`phone_captions.compile_caption_layers`).
/// `Tests/Fixtures/KRI1703CaptionAlignment.json` holds the server's layers for Center, Left and Right on a
/// portrait and a landscape canvas, each for a short, a medium and a wrapped cue, compiled from the
/// `caption_editor_style` this app writes for that alignment (regenerated and drift-checked by the API's
/// `tests/pipeline/test_caption_alignment_fixture.py`). This test compiles the same edit on the phone and
/// exports three ways through the phone engine: the live preview, the preview's own export ("Download")
/// and the server's recipe (the saved video, with the Kria mark). It reads each cue's caption ink back.
///
/// Failure modes, written before the code (after fix #2 of KRI-1703):
///  (a) a centred cue's ink leaves the frame centre in any of the three;
///  (b) a left or right cue leaves its guide, so short and long cues do not share one edge;
///  (c) the saved video pushes left captions right of the Kria mark while the preview keeps them on the
///      guide (portrait, captions level with the mark), depending on how long and low the cues are;
///  (d) the phone's guide numbers drift from the server's;
///  (e) a landscape caption is placed with portrait numbers.
///
/// Measurements go to `.dev/caption-alignment-proof/report.json` with a half-size JPEG of every frame.
@MainActor final class CaptionAlignmentParityTests: XCTestCase {
    /// Ink against an edge guide: half the 4 px outline plus the first or last glyph's side bearing (up to 9 px:
    /// the "M" and "!" of "Merhaba!" at 78 px, identical in all three surfaces). A cue pushed off its guide by the
    /// Kria mark moves about 45 px.
    private let edgeTolerance = 10.0
    private let centreTolerance = 4.0
    /// The preview and the saved video against each other, on the anchored edge or centre.
    private let parityTolerance = 4.0
    /// After the 0.4 s fade-in has settled.
    private let restOffset = 0.5

    func testCaptionsSitOnTheSameGuideInPreviewAndSavedVideo() async throws {
        let fixture = try loadFixture()
        XCTAssertEqual(CaptionGuides.leftEdge, fixture.guides.leftEdge, accuracy: 1e-9, "phone and server left guide")
        XCTAssertEqual(CaptionGuides.center, fixture.guides.center, accuracy: 1e-9, "phone and server centre")
        XCTAssertEqual(CaptionGuides.rightEdge, fixture.guides.rightEdge, accuracy: 1e-9, "phone and server right guide")
        XCTAssertEqual(CaptionGuides.sideWidthFraction, fixture.guides.sideWidth, accuracy: 1e-9, "phone and server side width")

        let directory = try proofDirectory()
        var report: [[String: Any]] = []
        for testCase in fixture.cases {
            let width = Double(testCase.canvas.width)
            let preview = try await phoneFrames(testCase, fixture: fixture, directory: directory)
            let saved = try await savedFrames(testCase, fixture: fixture, directory: directory)
            func anchored(_ ink: Ink) -> Double {
                switch testCase.alignment {
                case "left": ink.left
                case "right": ink.right
                default: (ink.left + ink.right) / 2
                }
            }
            let guide: Double = switch testCase.alignment {
            case "left": CaptionGuides.leftEdge * width
            case "right": CaptionGuides.rightEdge * width
            default: width / 2
            }
            let tolerance = testCase.alignment == "center" ? centreTolerance : edgeTolerance
            for (surface, frames) in [("preview", preview.live), ("preview-export", preview.exported), ("saved-video", saved)] {
                for frame in frames {
                    let label = "\(testCase.name) \(surface) \(frame.label) \"\(frame.text)\""
                    XCTAssertEqual(anchored(frame.ink), guide, accuracy: tolerance, "\(label): ink \(frame.ink.left)...\(frame.ink.right)")
                    report.append(["case": testCase.name, "surface": surface, "cue": frame.label, "text": frame.text,
                                   "ink_left_px": frame.ink.left, "ink_right_px": frame.ink.right,
                                   "anchored_px": anchored(frame.ink), "guide_px": guide,
                                   "offset_from_guide_px": anchored(frame.ink) - guide])
                }
            }
            // Every saved piece of a cue against that cue in the preview.
            for frame in saved {
                guard let cue = preview.live.first(where: { $0.cueIndex == frame.cueIndex }) else {
                    XCTFail("\(testCase.name): no preview frame for cue \(frame.cueIndex)"); continue
                }
                XCTAssertEqual(anchored(frame.ink), anchored(cue.ink), accuracy: parityTolerance,
                               "\(testCase.name) \(frame.label): the saved video and the preview put the caption at the same place")
            }
        }
        let data = try JSONSerialization.data(withJSONObject: ["guides": ["left_edge": CaptionGuides.leftEdge, "center": CaptionGuides.center,
                                                                          "right_edge": CaptionGuides.rightEdge, "side_width": CaptionGuides.sideWidthFraction],
                                                                "frames": report], options: [.prettyPrinted, .sortedKeys])
        try data.write(to: directory.appendingPathComponent("report.json"))
    }

    // MARK: - Fixture

    private struct Guides { let leftEdge, center, rightEdge, sideWidth: Double }

    private struct Case {
        let name: String
        let orientation: String
        let canvas: Canvas
        let alignment: String
        let style: [String: JSONValue]
        let layers: [PortableTextLayer]
    }

    private struct Fixture {
        let guides: Guides
        let cues: [EditorCaptionCue]
        let manifest: RenderAssetManifest
        let cases: [Case]
    }

    private func loadFixture() throws -> Fixture {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/KRI1703CaptionAlignment.json")
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        // The server's snake_case wire shape, decoded exactly as a device render request is.
        func decode<T: Decodable>(_ type: T.Type, _ value: Any?) throws -> T {
            try RecipeJSON.decoder().decode(T.self, from: JSONSerialization.data(withJSONObject: try XCTUnwrap(value)))
        }
        let guides = try XCTUnwrap(object["guides"] as? [String: Double])
        let cues = try XCTUnwrap(object["cues"] as? [[String: Any]]).enumerated().map { index, cue in
            EditorCaptionCue(id: "cue-\(index)", startS: cue["start_s"] as? Double ?? 0, endS: cue["end_s"] as? Double ?? 0,
                             text: cue["text"] as? String ?? "", raw: [:])
        }
        XCTAssertEqual(cues.count, 3)
        let cases = try XCTUnwrap(object["cases"] as? [[String: Any]]).map { value in
            Case(name: try XCTUnwrap(value["name"] as? String), orientation: try XCTUnwrap(value["orientation"] as? String),
                 canvas: try decode(Canvas.self, value["canvas"]), alignment: try XCTUnwrap(value["alignment"] as? String),
                 style: try JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: try XCTUnwrap(value["caption_editor_style"]))),
                 layers: try decode([PortableTextLayer].self, value["layers"]))
        }
        XCTAssertEqual(Set(cases.map(\.name)), ["portrait-center", "portrait-left", "portrait-right",
                                               "landscape-center", "landscape-left", "landscape-right"])
        return Fixture(guides: Guides(leftEdge: try XCTUnwrap(guides["left_edge"]), center: try XCTUnwrap(guides["center"]),
                                      rightEdge: try XCTUnwrap(guides["right_edge"]), sideWidth: try XCTUnwrap(guides["side_width"])),
                       cues: cues, manifest: try decode(RenderAssetManifest.self, object["asset_manifest"]), cases: cases)
    }

    // MARK: - Frames

    private struct Ink { let left, right: Double }

    private struct Frame {
        let cueIndex: Int
        let label: String
        let text: String
        let ink: Ink
    }

    private func proofDirectory() throws -> URL {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let directory = root.appendingPathComponent(".dev/caption-alignment-proof", isDirectory: true)
        try? FileManager.default.removeItem(at: directory)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        return directory
    }

    private func still(_ canvas: Canvas, directory: URL) throws -> (URL, AssetFingerprint) {
        let url = directory.appendingPathComponent("still-\(canvas.width)x\(canvas.height).png")
        if !FileManager.default.fileExists(atPath: url.path) {
            try CIContext().writePNGRepresentation(
                of: CIImage(color: CIColor(red: 0.2, green: 0.2, blue: 0.2)).cropped(to: CGRect(x: 0, y: 0, width: canvas.width, height: canvas.height)),
                to: url, format: .RGBA8, colorSpace: try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB)))
        }
        return (url, try SHA256Fingerprinter().fingerprint(file: url))
    }

    private func captionPartDefects(_ parts: [PortableTextLayer], cue: EditorCaptionCue) -> [String] {
        guard let first = parts.first, let last = parts.last else { return ["missing cue"] }
        var defects: [String] = []
        if abs(first.start - cue.startS) > 0.001 || abs(last.end - cue.endS) > 0.001 ||
            zip(parts, parts.dropFirst()).contains(where: { abs($0.0.end - $0.1.start) > 0.001 }) {
            defects.append("cue timing changed")
        }
        if parts.flatMap(\.runs).map(\.text).joined(separator: " ").split(whereSeparator: \.isWhitespace) !=
            cue.text.split(whereSeparator: \.isWhitespace) {
            defects.append("cue wording changed")
        }
        if parts.contains(where: { Set($0.runs.map(\.baselineY)).count != 1 }) {
            defects.append("cue wrapped")
        }
        return defects
    }

    /// The edit as the phone compiles it: the live preview and its own export.
    private func phoneFrames(_ testCase: Case, fixture: Fixture, directory: URL) async throws -> (live: [Frame], exported: [Frame]) {
        let duration = try XCTUnwrap(fixture.cues.map(\.endS).max()) + 0.1
        let (url, fingerprint) = try still(testCase.canvas, directory: directory)
        let asset = MediaAsset(id: "still", relativePath: url.lastPathComponent, fingerprint: fingerprint, duration: duration,
                               naturalSize: MediaSize(width: Double(testCase.canvas.width), height: Double(testCase.canvas.height)))
        let source = ResolvedEditorSource(clipIndex: 0, mediaID: "still", asset: asset, url: url)
        let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: duration, trimIn: 0, trimOut: duration,
                              sourceDuration: duration, slotID: "slot")
        let document = EditorDocument(editFormat: "subtitled", clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: duration)],
                                      captionMeta: ["style": .string("sentence"), "appearance": .object(testCase.style)],
                                      captionCues: fixture.cues, orientation: testCase.orientation)
        XCTAssertEqual(NativeEditorRenderCompiler.canvas(for: document), testCase.canvas, testCase.name)
        let items = fixture.cues.map { NativeEditorTimelineItem(selection: .init(kind: .captionCue, id: $0.id), start: $0.startS, end: $0.endS) }
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let program = try compiler.compile(document: document, clips: [clip], items: items, sources: [0: source], deviceCaptions: true)

        let output = directory.appendingPathComponent("\(testCase.name)-preview-export.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: directory.appendingPathComponent("state-\(testCase.name)-preview", isDirectory: true)),
            branding: KriaBranding.Options(watermark: true, outro: false)
        ).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let preview = try await AVPlayerPreviewComposer(branding: .none).makePreview(recipe: program.recipe, assetURLs: program.assetURLs)
        var live: [Frame] = [], exported: [Frame] = []
        var testedDroppedPart = false
        for (index, cue) in fixture.cues.enumerated() {
            let parts = program.recipe.textLayers.filter { cue.startS <= $0.start && $0.start < cue.endS }
                .sorted { $0.start < $1.start }
            XCTAssertEqual(captionPartDefects(parts, cue: cue), [], "\(testCase.name) \(cue.id)")
            if parts.count > 1 {
                let missing = captionPartDefects(Array(parts.dropFirst()), cue: cue)
                XCTAssertTrue(missing.contains("cue timing changed") && missing.contains("cue wording changed"),
                              "\(testCase.name) accepts a dropped caption part")
                testedDroppedPart = true
            }
            for part in parts {
                let time = part.start + min(restOffset, (part.end - part.start) * 0.8)
                let text = part.runs.map(\.text).joined(separator: " ")
                live.append(try await frame(asset: preview.playerItem.asset, composition: preview.playerItem.videoComposition, at: time,
                                            cueIndex: index, label: part.id, text: text, canvas: testCase.canvas,
                                            jpeg: directory.appendingPathComponent("\(testCase.name)-preview-\(part.id).jpg")))
                exported.append(try await frame(asset: AVURLAsset(url: output), composition: nil, at: time,
                                                cueIndex: index, label: part.id, text: text, canvas: testCase.canvas,
                                                jpeg: directory.appendingPathComponent("\(testCase.name)-preview-export-\(part.id).jpg")))
            }
        }
        XCTAssertTrue(testedDroppedPart, "\(testCase.name) did not exercise split caption coverage")
        try? FileManager.default.removeItem(at: output)
        return (live, exported)
    }

    /// The server's layers drawn by the phone engine: the saved video, with the Kria mark on top.
    private func savedFrames(_ testCase: Case, fixture: Fixture, directory: URL) async throws -> [Frame] {
        let (url, fingerprint) = try still(testCase.canvas, directory: directory)
        var urls: [String: URL] = ["still": url]
        var assets = [MediaAsset(id: "still", relativePath: "still", fingerprint: fingerprint)]
        // Caption fonts install from the app bundle exactly as a device render installs a `.library` font.
        let library = RenderLibraryCache(root: directory.appendingPathComponent("library", isDirectory: true))
        let bundledFonts = try XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil))
        for font in fixture.manifest.assets {
            urls[font.id] = try await library.installBundledFont(font, directory: bundledFonts)
            assets.append(MediaAsset(id: font.id, relativePath: font.id,
                                     fingerprint: AssetFingerprint(hex: font.fingerprint.sha256, byteCount: font.fingerprint.byteCount)))
        }
        let duration = try XCTUnwrap(testCase.layers.map(\.end).max()) + 0.1
        let recipe = EditRecipe(
            schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: testCase.canvas, assets: assets,
            tracks: [TimelineTrack(id: "v", kind: .video, clips: [TimelineClip(id: "still", sourceAssetID: "still", sourceDuration: duration)])],
            assetManifest: RenderAssetManifest(assets: [
                RenderAssetReference(id: "still", fingerprint: try RenderFingerprint(fingerprint), source: .original(mediaID: "still")),
            ] + fixture.manifest.assets),
            textLayers: testCase.layers)
        try recipe.validate()
        let output = directory.appendingPathComponent("\(testCase.name)-saved.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: directory.appendingPathComponent("state-\(testCase.name)-saved", isDirectory: true)),
            branding: KriaBranding.Options(watermark: true, outro: false)
        ).export(recipe: recipe, assetURLs: urls, outputURL: output)
        var frames: [Frame] = []
        for layer in testCase.layers {
            XCTAssertGreaterThan(layer.end - layer.start, restOffset, "\(testCase.name) \(layer.id)")
            // A cue the server split in time (KRI-632) is several layers inside that cue's window.
            let cueIndex = try XCTUnwrap(fixture.cues.firstIndex { $0.startS <= layer.start && layer.start < $0.endS })
            let text = Dictionary(grouping: layer.runs, by: \.baselineY).sorted { $0.key < $1.key }
                .map { $0.value.map(\.text).joined(separator: " ") }.joined(separator: " / ")
            frames.append(try await frame(asset: AVURLAsset(url: output), composition: nil, at: layer.start + restOffset,
                                          cueIndex: cueIndex, label: layer.id, text: text, canvas: testCase.canvas,
                                          jpeg: directory.appendingPathComponent("\(testCase.name)-saved-\(layer.id).jpg")))
        }
        try? FileManager.default.removeItem(at: output)
        return frames
    }

    /// The caption ink (every channel above 200: white fill, never the ~42% grey mark or the grey still) in one frame.
    private func frame(asset: AVAsset, composition: AVVideoComposition?, at time: Double, cueIndex: Int, label: String,
                       text: String, canvas: Canvas, jpeg: URL) async throws -> Frame {
        nonisolated(unsafe) let generator = AVAssetImageGenerator(asset: asset)
        generator.videoComposition = composition
        generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
        let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
        XCTAssertEqual([image.width, image.height], [canvas.width, canvas.height], label)
        let width = image.width, height = image.height
        let context = CIContext()
        let ci = CIImage(cgImage: image, options: [.colorSpace: NSNull()])
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        context.render(ci, toBitmap: &bytes, rowBytes: width * 4, bounds: CGRect(x: 0, y: 0, width: width, height: height), format: .RGBA8, colorSpace: nil)
        var left = width, right = -1
        for row in 0..<height {
            for column in 0..<width {
                let offset = (row * width + column) * 4
                if bytes[offset] > 200, bytes[offset + 1] > 200, bytes[offset + 2] > 200 { left = min(left, column); right = max(right, column) }
            }
        }
        XCTAssertGreaterThan(right, left, "\(label) drew caption ink")
        let half = CIImage(cgImage: image).transformed(by: CGAffineTransform(scaleX: 0.5, y: 0.5))
        try context.writeJPEGRepresentation(of: half, to: jpeg, colorSpace: try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB)))
        return Frame(cueIndex: cueIndex, label: label, text: text, ink: Ink(left: Double(left), right: Double(right + 1)))
    }
}
