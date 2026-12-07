import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)
@preconcurrency import AVFoundation
import CoreImage

final class SceneAlphaCompositionTests: XCTestCase {
    @MainActor func testAnimatedMaskOverMovingFootageInPreviewAndExport() async throws {
        guard let path = ProcessInfo.processInfo.environment["KRIA_SCENE_ALPHA_DIR"] else {
            throw XCTSkip("Run scripts/ios/verify-scene-alpha.py with the API environment")
        }
        let dir = URL(fileURLWithPath: path)
        let urls = ["base": dir.appendingPathComponent("base.mp4"), "scene": dir.appendingPathComponent("scene.mp4")]
        let assets = try urls.keys.sorted().map { MediaAsset(id: $0, relativePath: $0,
            fingerprint: try SHA256Fingerprinter().fingerprint(file: urls[$0]!)) }
        let manifest = try RenderAssetManifest(assets: assets.map {
            RenderAssetReference(id: $0.id, fingerprint: try RenderFingerprint($0.fingerprint!), source: .original(mediaID: $0.id))
        })
        let recipe = EditRecipe(schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: Canvas(width: 360, height: 640),
            assets: assets, tracks: [
                TimelineTrack(id: "v", kind: .video, clips: [TimelineClip(id: "base", sourceAssetID: "base", sourceDuration: 13)]),
                TimelineTrack(id: "overlays", kind: .overlay, clips: [
                    TimelineClip(id: "scene", sourceAssetID: "scene", sourceDuration: 12, timelineStart: 0.5, volume: 0, overlayPreserveAlpha: true)
                ])
            ], assetManifest: manifest)
        try recipe.validate()
        let preview = try await AVPlayerPreviewComposer().makePreview(recipe: recipe, assetURLs: urls)
        let output = dir.appendingPathComponent("native.mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: dir.appendingPathComponent("state")), branding: .none)
            .export(recipe: recipe, assetURLs: urls, outputURL: output)
        let live = AVAssetImageGenerator(asset: preview.playerItem.asset)
        live.videoComposition = preview.playerItem.videoComposition
        let context = CIContext()
        for generator in [live, AVAssetImageGenerator(asset: AVURLAsset(url: output))] {
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            for time in [0.2, 0.7, 4.3, 4.8, 6.5, 8.3, 8.7, 9.7, 12.3, 12.7, 0.7] {
                let frame = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
                let image = CIImage(cgImage: frame, options: [.colorSpace: NSNull()])
                func pixel(_ x: CGFloat, _ y: CGFloat) -> [UInt8] {
                    var rgba = [UInt8](repeating: 0, count: 4)
                    context.render(image, toBitmap: &rgba, rowBytes: 4,
                        bounds: CGRect(x: image.extent.width * x, y: image.extent.height * y, width: 1, height: 1),
                        format: .RGBA8, colorSpace: nil)
                    return rgba
                }
                let expectedChannel = time < 4.5 ? 2 : 1
                XCTAssertGreaterThan(pixel(0.1, 0.1)[expectedChannel], 180, "footage at \(time)")
                if time > 0.5 && time < 12.5 {
                    let x: CGFloat = time < 4.5 || time >= 9.5 ? 0.25 : 0.75
                    XCTAssertGreaterThan(pixel(x, 0.5)[0], 180, "animation at \(time)")
                    XCTAssertGreaterThan(pixel(1 - x, 0.5)[expectedChannel], 180, "clear opposite side at \(time)")
                } else {
                    XCTAssertGreaterThan(pixel(0.25, 0.5)[expectedChannel], 180)
                }
            }
        }
    }
}
#endif
