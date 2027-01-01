import AVFoundation
import KriaMediaEngine
import UIKit
import XCTest
@testable import Kria

/// G1 in docs/pipelines/visual-graphics.md, in real pixels: an animation in the Visuals lane of a Montage shows her
/// footage behind it in the editor's preview and in the exported video, and both draw the same picture.
/// `KRIA_GRAPHIC_SAMPLE` names a `.scene-alpha.mp4` of the real renderer to use in place of the one made here (a red
/// square left of the middle); `KRIA_GRAPHIC_RENDER_DIR` keeps the frames. Both need `TEST_RUNNER_` with `xcodebuild`.
@MainActor final class VisualGraphicRenderTests: XCTestCase {
    private typealias Pixel = (red: Double, green: Double, blue: Double)
    private let graphicID = "graphic-5b0f6f0e-7c1a-4d43-9b2e-8f2f6f1a7c11"

    func testG1TheFootageShowsBehindAnAnimationInThePreviewAndTheExport() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let footage = folder.appendingPathComponent("footage.mp4")
        try await ClipDimRenderTests.writeVideo(footage, seconds: 4, red: 0, green: 0, blue: 1)
        let program = try await program(footage: footage, graphic: try await sample(in: folder))

        let live = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
        let snapshot = live.exportSnapshot(), output = folder.appendingPathComponent("export.mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: folder.appendingPathComponent("state")), branding: .none)
            .export(recipe: snapshot.recipe, assetURLs: snapshot.assetURLs, outputURL: output)
        let item = live.preview.playerItem
        for time in [0.5, 2.0] {
            let preview = try frame(item.asset, composition: item.videoComposition, at: time, name: "preview-\(time)")
            let export = try frame(AVURLAsset(url: output), composition: nil, at: time, name: "export-\(time)")
            for (name, image) in [("preview", preview), ("export", export)] {
                let clear = pixel(image, 0.75, 0.5), drawn = pixel(image, 0.25, 0.5)
                XCTAssertGreaterThan(clear.blue, 180, "\(name) at \(time): her footage beside the drawing")
                XCTAssertLessThan(clear.red, 60, "\(name) at \(time)")
                if time < 1 {
                    XCTAssertGreaterThan(drawn.blue, 180, "\(name): only her footage before the animation")
                } else {
                    XCTAssertGreaterThan(drawn.red, 180, "\(name): the drawing")
                    XCTAssertLessThan(drawn.blue, 60, "\(name): the drawing is not see-through itself")
                }
            }
            var apart = 0.0
            for x in 0..<20 { for y in 0..<20 {
                let at = (CGFloat(x) + 0.5) / 20, down = (CGFloat(y) + 0.5) / 20
                let a = pixel(preview, at, down), b = pixel(export, at, down)
                apart += (abs(a.red - b.red) + abs(a.green - b.green) + abs(a.blue - b.blue)) / 3
            } }
            XCTAssertLessThan(apart / 400, 8, "preview and export draw the same frame at \(time)")
        }
    }

    /// One 4 s shot and the row that `services/visual_graphics.py` writes over it, from 1 s to 3 s.
    private func program(footage: URL, graphic: URL) async throws -> NativeEditorRenderProgram {
        func source(_ url: URL, _ name: String) async throws -> ResolvedEditorSource {
            ResolvedEditorSource(clipIndex: 0, mediaID: name, asset: MediaAsset(id: name, relativePath: url.lastPathComponent,
                fingerprint: try SHA256Fingerprinter().fingerprint(file: url), duration: try await AVURLAsset(url: url).load(.duration).seconds), url: url)
        }
        let sections: [String: JSONValue] = [
            "timeline_slots": .array([.object(["slot_id": .string("slot"), "clip_index": .number(0), "in_s": .number(0),
                                               "duration_s": .number(4), "source_duration_s": .number(4)])]),
            "visual_blocks": .array([.object(["id": .string(graphicID), "kind": .string("media"), "start_s": .number(1), "end_s": .number(3),
                "asset_id": .string("made"), "src_gcs_path": .string("users/u/made.scene-alpha.mp4"), "media_kind": .string("video"),
                "source_duration_s": .number(3), "trim_start_s": .number(0), "display_mode": .string("fullscreen"),
                "transform": .object(["fit_mode": .string("cover")]), "z": .number(1)])])]
        let saved = DraftSnapshot(draftID: "fixture", itemID: "fixture", variantKey: "guided_story", draftRevision: 0, snapshotHash: "", etag: "",
            baseJobID: nil, baseGenerationID: nil, snapshot: ["editor_payload": .object(["sections": .object(sections)])], canUndo: false, createdAt: .now)
        let session = NativeEditorSession(draft: saved.editorDraft(projectID: UUID()))
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let clip = try await source(footage, "footage"), made = try await source(graphic, "graphic")
        return try compiler.compile(document: session.document, clips: session.timelineClips, items: session.timelineItems,
            sources: [0: clip], mediaSources: ["visual:\(graphicID):\(graphicID)": made])
    }

    /// Colour in the first track, coverage in the second. The colour around the square is black, as the renderer leaves it.
    private func sample(in folder: URL) async throws -> URL {
        if let path = ProcessInfo.processInfo.environment["KRIA_GRAPHIC_SAMPLE"], !path.isEmpty { return URL(fileURLWithPath: path) }
        let url = folder.appendingPathComponent("made.scene-alpha.mp4"), size = CGSize(width: 180, height: 320)
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let tracks = [UIColor.red, .white].map { ink -> (UIColor, AVAssetWriterInput, AVAssetWriterInputPixelBufferAdaptor) in
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264,
                AVVideoWidthKey: size.width, AVVideoHeightKey: size.height])
            writer.add(input)
            return (ink, input, AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
                kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
                kCVPixelBufferWidthKey as String: size.width, kCVPixelBufferHeightKey as String: size.height]))
        }
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        for index in 0..<90 {
            for (ink, input, adaptor) in tracks {
                while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
                var buffer: CVPixelBuffer?
                CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
                let picture = try XCTUnwrap(buffer)
                CVPixelBufferLockBaseAddress(picture, [])
                let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(picture), width: Int(size.width), height: Int(size.height),
                    bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(picture), space: CGColorSpace(name: CGColorSpace.sRGB)!,
                    bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
                context.setFillColor(UIColor.black.cgColor)
                context.fill(CGRect(origin: .zero, size: size))
                context.setFillColor(ink.cgColor)
                context.fill(CGRect(x: 15, y: 130, width: 60, height: 60))
                CVPixelBufferUnlockBaseAddress(picture, [])
                XCTAssertTrue(adaptor.append(picture, withPresentationTime: CMTime(value: Int64(index), timescale: 30)))
            }
        }
        for (_, input, _) in tracks { input.markAsFinished() }
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
        return url
    }

    private func frame(_ asset: AVAsset, composition: AVVideoComposition?, at seconds: Double, name: String) throws -> CGImage {
        let generator = AVAssetImageGenerator(asset: asset)
        generator.videoComposition = composition
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let image = try generator.copyCGImage(at: CMTime(seconds: seconds, preferredTimescale: 600), actualTime: nil)
        if let path = ProcessInfo.processInfo.environment["KRIA_GRAPHIC_RENDER_DIR"], !path.isEmpty {
            try XCTUnwrap(UIImage(cgImage: image).pngData()).write(to: URL(fileURLWithPath: path).appendingPathComponent(name + ".png"))
        }
        return image
    }

    private func pixel(_ image: CGImage, _ x: CGFloat, _ y: CGFloat) -> Pixel {
        var bytes = [UInt8](repeating: 0, count: 4)
        let context = CGContext(data: &bytes, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        let width = CGFloat(image.width), height = CGFloat(image.height)
        // The context counts from the bottom, `y` from the top.
        context?.draw(image, in: CGRect(x: -(x * width).rounded(.down), y: -((1 - y) * height).rounded(.down), width: width, height: height))
        return (Double(bytes[0]), Double(bytes[1]), Double(bytes[2]))
    }
}
