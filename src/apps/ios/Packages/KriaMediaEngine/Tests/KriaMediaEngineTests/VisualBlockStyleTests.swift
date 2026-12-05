import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)
@preconcurrency import AVFoundation
import CoreImage

/// KRI-1771: a photo the creator added to a phone edit (a media Visual block) keeps its entrance and exit animation in
/// the exported video, on top and full screen. `tests/fixtures/visual-block-style-parity/v1.json` holds the clips the
/// server's phone Save compiles (`tests/routes/test_phone_visual_block_style.py` pins them); this decodes them with the
/// app's recipe codec and exports them through the production exporter, then reads the frames back.
///
/// Ways this can fail, each pinned below:
/// 1. The device can't decode the server's styled clip (the job fails instead of rendering).
/// 2. The animation is dropped: the block pops on and off at full strength.
/// 3. Wrong frames: the block shows before its window, lingers after it, or the fade runs at the wrong end.
/// 4. The style changes the block once it has settled (size, place or colour differ from the plain block).
/// 5. Full screen behaves differently from on top (no fade, or a cropped/shifted frame).
///
/// `KRIA_VISUAL_BLOCK_STYLE_EVIDENCE_DIR` keeps the exported MP4s and the sampled frames for a person to look at.
@MainActor
final class VisualBlockStyleTests: XCTestCase {
    private let width = 216, height = 384
    /// 30 fps frames: before the 1.0-3.0 s window, 0.1 s into the 0.4 s entrance, settled, 0.1 s before the end, after.
    private let times = [0.9, 1.1, 2.0, 2.9, 3.1]

    private struct Frame {
        let bytes: [UInt8], width: Int, height: Int
        func pixel(_ x: Int, _ y: Int) -> [Int] { (0..<3).map { Int(bytes[(y * width + x) * 4 + $0]) } }
        /// The red marker's centre (the photo's top-right corner). Fading blends it towards the dark base.
        func redCentroid() -> (x: Double, y: Double)? {
            var sx = 0.0, sy = 0.0, n = 0.0
            for y in 0..<height { for x in 0..<width {
                let p = pixel(x, y)
                if p[0] > 90 && p[0] > p[1] + 50 && p[2] < 90 { sx += Double(x); sy += Double(y); n += 1 }
            } }
            return n == 0 ? nil : (sx / n, sy / n)
        }
    }

    private func fixture() throws -> [String: TimelineClip] {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<8 { url.deleteLastPathComponent() }
        let data = try Data(contentsOf: url.appendingPathComponent("tests/fixtures/visual-block-style-parity/v1.json"))
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        var clips: [String: TimelineClip] = [:]
        for item in try XCTUnwrap(root["cases"] as? [[String: Any]]) {
            let name = try XCTUnwrap(item["name"] as? String)
            var clip = try RecipeJSON.decoder().decode(TimelineClip.self, from: JSONSerialization.data(withJSONObject: try XCTUnwrap(item["clip"])))
            clip.sourceAssetID = "card"
            clips[name] = clip
        }
        return clips
    }

    private func write(_ directory: URL, _ name: String, _ size: CGSize, marker: Bool) throws -> URL {
        let url = directory.appendingPathComponent(name + ".png")
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        var image = CIImage(color: CIColor(red: 0, green: marker ? 0.8 : 0.1, blue: 0, colorSpace: space)!).cropped(to: CGRect(origin: .zero, size: size))
        if marker {
            let square = CGRect(x: size.width - 40, y: size.height - 40, width: 24, height: 24)
            image = CIImage(color: CIColor(red: 1, green: 0, blue: 0, colorSpace: space)!).cropped(to: square).composited(over: image)
        }
        try CIContext().writePNGRepresentation(of: image, to: url, format: .RGBA8, colorSpace: space)
        return url
    }

    private func export(_ name: String, _ block: TimelineClip, directory: URL) async throws -> [Frame] {
        let urls = ["base": try write(directory, "base", CGSize(width: 16, height: 16), marker: false),
                    "card": try write(directory, "card", CGSize(width: 160, height: 160), marker: true)]
        let assets = try urls.keys.sorted().map { MediaAsset(id: $0, relativePath: $0,
            fingerprint: try SHA256Fingerprinter().fingerprint(file: urls[$0]!)) }
        let manifest = try RenderAssetManifest(assets: assets.map { asset in
            RenderAssetReference(id: asset.id, fingerprint: try RenderFingerprint(asset.fingerprint!), source: .original(mediaID: asset.id))
        })
        let recipe = EditRecipe(schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: Canvas(width: width, height: height),
            assets: assets, tracks: [
                TimelineTrack(id: "v", kind: .video, clips: [TimelineClip(id: "base", sourceAssetID: "base", sourceDuration: 4)]),
                TimelineTrack(id: "editor-media", kind: .overlay, clips: [block]),
            ], assetManifest: manifest)
        try recipe.validate()
        let output = directory.appendingPathComponent(name + ".mp4")
        let checkpoint = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: directory.appendingPathComponent("state-" + name)), branding: .none)
            .export(recipe: recipe, assetURLs: urls, outputURL: output)
        XCTAssertEqual(checkpoint.status, .completed, name)
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: output))
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let evidence = ProcessInfo.processInfo.environment["KRIA_VISUAL_BLOCK_STYLE_EVIDENCE_DIR"].map { URL(fileURLWithPath: $0) }
        if let evidence {
            try FileManager.default.createDirectory(at: evidence, withIntermediateDirectories: true)
            try? FileManager.default.removeItem(at: evidence.appendingPathComponent(name + ".mp4"))
            try FileManager.default.copyItem(at: output, to: evidence.appendingPathComponent(name + ".mp4"))
        }
        var frames: [Frame] = []
        for time in times {
            let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
            var pixels = [UInt8](repeating: 0, count: width * height * 4)
            let picture = CIImage(cgImage: image, options: [.colorSpace: NSNull()])
            CIContext().render(picture, toBitmap: &pixels, rowBytes: width * 4,
                               bounds: CGRect(x: 0, y: 0, width: width, height: height), format: .RGBA8, colorSpace: nil)
            if let evidence {
                try CIContext().writePNGRepresentation(of: CIImage(cgImage: image), to: evidence.appendingPathComponent("\(name)-\(time).png"),
                                                       format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
            }
            frames.append(Frame(bytes: pixels, width: width, height: height))
        }
        return frames
    }

    private func temporaryDirectory() throws -> URL {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: directory) }
        return directory
    }

    func testEveryServerCompiledBlockClipDecodesWithTheRecipeCodec() throws {
        let clips = try fixture()
        XCTAssertEqual(Set(clips.keys), ["overlay_plain", "overlay_fade_in_slide_out", "fullscreen_plain", "fullscreen_fade_in_fade_out"])
        XCTAssertNil(clips["overlay_plain"]?.visualPlacement?.editorStyle, "a plain block carries no style")
        XCTAssertNil(clips["fullscreen_plain"]?.visualPlacement?.editorStyle)
        let onTop = try XCTUnwrap(clips["overlay_fade_in_slide_out"]?.visualPlacement)
        XCTAssertEqual(onTop.editorStyle?.animation.entrance, .fade)
        XCTAssertEqual(onTop.editorStyle?.animation.exit, .slide)
        XCTAssertEqual(onTop.widthFraction, 0.35)
        let fullScreen = try XCTUnwrap(clips["fullscreen_fade_in_fade_out"]?.visualPlacement)
        XCTAssertEqual(fullScreen.editorStyle?.animation.entrance, .fade)
        XCTAssertEqual(fullScreen.editorStyle?.animation.exit, .fade)
        XCTAssertNil(fullScreen.widthFraction)
        for clip in clips.values { XCTAssertNoThrow(try clip.visualPlacement?.validate()) }
    }

    func testAnOnTopBlockFadesInSettlesAndSlidesOutOnTheRightFrames() async throws {
        let clips = try fixture(), directory = try temporaryDirectory()
        let plain = try await export("overlay_plain", try XCTUnwrap(clips["overlay_plain"]), directory: directory)
        let styled = try await export("overlay_fade_in_slide_out", try XCTUnwrap(clips["overlay_fade_in_slide_out"]), directory: directory)
        let centre = (x: width / 2, y: Int(Double(height) * 0.4))

        XCTAssertNil(styled[0].redCentroid(), "nothing before the block's window")
        XCTAssertNil(styled[4].redCentroid(), "nothing after it")
        XCTAssertLessThan(styled[1].pixel(centre.x, centre.y)[1], plain[1].pixel(centre.x, centre.y)[1] - 40, "0.1 s in, it is still fading in")
        XCTAssertGreaterThan(styled[1].pixel(centre.x, centre.y)[1], 40, "but it has started")
        XCTAssertEqual(styled[2].pixel(centre.x, centre.y)[1], plain[2].pixel(centre.x, centre.y)[1], accuracy: 6, "settled, it is the plain block")
        let settled = try XCTUnwrap(styled[2].redCentroid()), still = try XCTUnwrap(plain[2].redCentroid())
        XCTAssertEqual(settled.x, still.x, accuracy: 1); XCTAssertEqual(settled.y, still.y, accuracy: 1)
        let leaving = try XCTUnwrap(styled[3].redCentroid()), stays = try XCTUnwrap(plain[3].redCentroid())
        XCTAssertGreaterThan(leaving.x, stays.x + 2, "0.1 s before the end it is sliding out to the right")
        XCTAssertLessThan(styled[3].pixel(centre.x, centre.y)[1], plain[3].pixel(centre.x, centre.y)[1] - 40, "and fading")
    }

    func testAFullScreenBlockFadesInAndOutOnTheRightFrames() async throws {
        let clips = try fixture(), directory = try temporaryDirectory()
        let plain = try await export("fullscreen_plain", try XCTUnwrap(clips["fullscreen_plain"]), directory: directory)
        let styled = try await export("fullscreen_fade_in_fade_out", try XCTUnwrap(clips["fullscreen_fade_in_fade_out"]), directory: directory)
        let centre = (x: width / 2, y: height / 2)
        func green(_ frames: [Frame], _ index: Int) -> Int { frames[index].pixel(centre.x, centre.y)[1] }

        XCTAssertLessThan(green(styled, 0), 60, "before the window: the dark base")
        XCTAssertLessThan(green(styled, 4), 60, "after it: the dark base")
        XCTAssertGreaterThan(green(plain, 1), 170, "a plain block covers the frame at once")
        for index in [1, 3] {
            XCTAssertLessThan(green(styled, index), green(plain, index) - 40, "t=\(times[index]): mid-fade")
            XCTAssertGreaterThan(green(styled, index), green(styled, 0) + 40, "t=\(times[index]): already/still showing")
        }
        XCTAssertEqual(green(styled, 1), green(styled, 3), accuracy: 12, "the fade out mirrors the fade in")
        XCTAssertEqual(green(styled, 2), green(plain, 2), accuracy: 6, "settled, it is the plain full-screen block")
        for x in [2, width - 3] { XCTAssertGreaterThan(styled[2].pixel(x, centre.y)[1], 170, "it still fills the frame edge to edge") }
    }
}
#endif
