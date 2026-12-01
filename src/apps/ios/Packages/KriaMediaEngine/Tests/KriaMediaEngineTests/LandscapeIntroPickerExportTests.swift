#if canImport(AVFoundation)
import AVFoundation
import CoreImage
import XCTest
@testable import KriaMediaEngine

final class LandscapeIntroPickerExportTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Preview: Decodable {
            let textLayers: [PortableTextLayer]
            let fonts: [String: String]
            let timeS: Double
        }
        let title: String
        let canvas: Canvas
        let preview: Preview
        let layers: [PortableTextLayer]
        let fonts: [String: String]
    }

    @MainActor func testPickerStillAndFirstExportDrawTheApprovedLandscapeAndPortraitTitle() async throws {
        let root = try XCTUnwrap(#filePath.range(of: "/src/apps/ios/"))
        let repo = URL(fileURLWithPath: String(#filePath[..<root.lowerBound]))
        let fixtureDir = repo.appendingPathComponent("tests/fixtures/landscape-intro-picker")
        let fontDir = repo.appendingPathComponent("src/apps/api/assets/fonts")
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let ctx = CIContext()
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        let photo = tmp.appendingPathComponent("plate.png")
        let bounds = CGRect(x: 0, y: 0, width: 640, height: 480)
        let edge = CIImage(color: CIColor(red: 0.35, green: 0, blue: 0))
        let plate = edge.cropped(to: CGRect(x: 0, y: 430, width: 640, height: 50))
            .composited(over: edge.cropped(to: CGRect(x: 0, y: 0, width: 640, height: 50)))
            .composited(over: CIImage(color: .black).cropped(to: bounds))
        try ctx.writePNGRepresentation(of: plate, to: photo, format: .RGBA8, colorSpace: space)
        let backdrop = try XCTUnwrap(ctx.createCGImage(plate, from: plate.extent))

        for name in ["landscape-en", "landscape-tr", "portrait-en", "portrait-tr"] {
            let fixture = try RecipeJSON.decoder().decode(Fixture.self, from: Data(contentsOf: fixtureDir.appendingPathComponent("\(name).json")))
            let canvas = fixture.canvas
            XCTAssertEqual(canvas.width, name.hasPrefix("landscape") ? 1920 : 1080)
            XCTAssertEqual(canvas.height, name.hasPrefix("landscape") ? 1080 : 1920)
            XCTAssertGreaterThanOrEqual(fixture.layers.count, 2, name)
            let previewFonts = fixture.preview.fonts.mapValues { fontDir.appendingPathComponent($0) }
            let still = try TextLayerStill.render(layers: fixture.preview.textLayers, fontURLs: previewFonts,
                over: backdrop, canvas: canvas, time: fixture.preview.timeS, width: canvas.width)
            try assertVisibleTitle(still, canvas: canvas, name: "\(name) chooser")
            assertCenterCrop(still, landscape: canvas.width > canvas.height, ctx: ctx)
            if canvas.width > canvas.height {
                let white = CIImage(color: .white).cropped(to: plate.extent)
                let bright = try XCTUnwrap(ctx.createCGImage(white, from: white.extent))
                let brightStill = try TextLayerStill.render(layers: fixture.preview.textLayers, fontURLs: previewFonts,
                    over: bright, canvas: canvas, time: fixture.preview.timeS, width: canvas.width)
                try assertVisibleTitle(brightStill, canvas: canvas, name: "\(name) bright chooser", darkInk: true)
            }
            let fonts = fixture.fonts.mapValues { fontDir.appendingPathComponent($0) }
            var urls = fonts
            urls["photo"] = photo
            let assets = try urls.map { MediaAsset(id: $0.key, relativePath: $0.key,
                fingerprint: try SHA256Fingerprinter().fingerprint(file: $0.value)) }
            let references = try assets.map { asset in
                RenderAssetReference(id: asset.id, fingerprint: try RenderFingerprint(asset.fingerprint!),
                    source: asset.id == "photo" ? .original(mediaID: "photo") :
                        .library(catalog: .font, catalogID: fixture.fonts[asset.id]!, generation: asset.fingerprint!.hex))
            }
            let recipe = EditRecipe(schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: canvas,
                assets: assets, tracks: [TimelineTrack(id: "v", kind: .video,
                    clips: [TimelineClip(id: "c", sourceAssetID: "photo", sourceDuration: 4)])],
                assetManifest: RenderAssetManifest(assets: references), textLayers: fixture.layers)
            try recipe.validate()
            let output = tmp.appendingPathComponent("\(name).mp4")
            let checkpoint = try await AVFoundationLocalExporter(
                stateStore: FileExportStateStore(directory: tmp.appendingPathComponent("state-\(name)")), branding: .none)
                .export(recipe: recipe, assetURLs: urls, outputURL: output)
            XCTAssertEqual(checkpoint.status, .completed)
            let generator = AVAssetImageGenerator(asset: AVURLAsset(url: output))
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            let start = try XCTUnwrap(fixture.layers.map(\.start).max())
            let end = try XCTUnwrap(fixture.layers.map(\.end).min())
            let time = start + (end - start) * 0.75
            let frame = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
            try assertVisibleTitle(frame, canvas: canvas, name: "\(name) export")
            assertCenterCrop(frame, landscape: canvas.width > canvas.height, ctx: ctx)
            if let path = ProcessInfo.processInfo.environment["KRIA_LANDSCAPE_INTRO_NATIVE_EVIDENCE_DIR"] {
                let dir = URL(fileURLWithPath: path)
                try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                try FileManager.default.copyItem(at: output, to: dir.appendingPathComponent("\(name).mp4"))
                try ctx.writePNGRepresentation(of: CIImage(cgImage: still), to: dir.appendingPathComponent("\(name)-chooser.png"),
                    format: .RGBA8, colorSpace: space)
                try ctx.writePNGRepresentation(of: CIImage(cgImage: frame), to: dir.appendingPathComponent("\(name)-export.png"),
                    format: .RGBA8, colorSpace: space)
            }
        }
    }

    private func assertCenterCrop(_ image: CGImage, landscape: Bool, ctx: CIContext) {
        var pixel = [UInt8](repeating: 0, count: 4)
        ctx.render(CIImage(cgImage: image), toBitmap: &pixel, rowBytes: 4,
            bounds: CGRect(x: image.width / 2, y: 10, width: 1, height: 1),
            format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
        if landscape {
            XCTAssertLessThan(pixel[0], 30, "16:9 center crop excludes the source edge")
        } else {
            XCTAssertGreaterThan(pixel[0], 50, "9:16 center crop retains the source edge")
        }
    }

    private func assertVisibleTitle(_ image: CGImage, canvas: Canvas, name: String, darkInk: Bool = false) throws {
        XCTAssertEqual(image.width, canvas.width, name)
        XCTAssertEqual(image.height, canvas.height, name)
        var pixels = [UInt8](repeating: 0, count: canvas.width * canvas.height * 4)
        let context = try XCTUnwrap(CGContext(data: &pixels, width: canvas.width, height: canvas.height,
            bitsPerComponent: 8, bytesPerRow: canvas.width * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(image, in: CGRect(x: 0, y: 0, width: canvas.width, height: canvas.height))
        var count = 0
        var outer = 0
        for y in 0..<canvas.height {
            for x in 0..<canvas.width {
                let i = (y * canvas.width + x) * 4
                let maxChannel = max(pixels[i], pixels[i + 1], pixels[i + 2])
                if darkInk ? maxChannel > 130 : maxChannel <= 130 { continue }
                count += 1
                if x < canvas.width / 50 || x >= canvas.width * 49 / 50 || y < canvas.height / 50 || y >= canvas.height * 49 / 50 {
                    outer += 1
                }
            }
        }
        XCTAssertGreaterThan(count, 2_000, "\(name): readable title ink")
        XCTAssertEqual(outer, 0, "\(name): no ink clips against the frame edge")
    }
}
#endif
