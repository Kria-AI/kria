import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)
@preconcurrency import AVFoundation
import CoreImage

/// KRI-1996: Golden Hour on the footage people really have. How it could fail, one test each:
/// - a clip that is not exactly the canvas size, or is stored rotated, is refused ("Composition-135");
/// - it is accepted but drawn ungraded, or graded differently from the same colour on an exact-canvas clip;
/// - the grade breaks the clip's own rotation or letterbox;
/// - an iPhone original (10-bit HEVC in HLG) is refused, or reaches the grade as anything but 8-bit SDR;
/// - an odd-sized source throws, or its last column and row stay ungraded;
/// - an overlay clip starts taking a look it has no rule for.
final class GoldenHourAnySourceTests: XCTestCase {
    private let color = CGColor(srgbRed: 0.45, green: 0.35, blue: 0.25, alpha: 1)
    private let canvas = Canvas(width: 96, height: 160)

    private func directory() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: url) }
        return url
    }

    private func recipe(look: SourceLook?, transform: MediaTransform = .identity, kind: TimelineTrack.Kind = .video) -> EditRecipe {
        EditRecipe(canvas: canvas, assets: [MediaAsset(id: "s", relativePath: "s")],
            tracks: [TimelineTrack(id: "v", kind: kind, clips: [
                TimelineClip(id: "a", sourceAssetID: "s", sourceDuration: 1, transform: transform, look: look)
            ])])
    }

    @MainActor private func pixel(_ generator: AVAssetImageGenerator, x: Int = 48, y: Int = 80) async throws -> [Int] {
        generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
        let image = try await generator.image(at: CMTime(seconds: 0.5, preferredTimescale: 600)).image
        var bytes = [UInt8](repeating: 0, count: 4)
        CIContext().render(CIImage(cgImage: image), toBitmap: &bytes, rowBytes: 4, bounds: CGRect(x: x, y: y, width: 1, height: 1),
                           format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
        return bytes.prefix(3).map(Int.init)
    }

    @MainActor private func preview(_ url: URL, _ recipe: EditRecipe) async throws -> AVAssetImageGenerator {
        let made = try await AVPlayerPreviewComposer().makePreview(recipe: recipe, assetURLs: ["s": url])
        let generator = AVAssetImageGenerator(asset: made.playerItem.asset)
        generator.videoComposition = made.playerItem.videoComposition
        return generator
    }

    private func assertClose(_ a: [Int], _ b: [Int], _ message: String, line: UInt = #line) {
        for channel in 0..<3 { XCTAssertEqual(a[channel], b[channel], accuracy: 6, "\(message): \(a) against \(b)", line: line) }
    }

    @MainActor func testAnySizeOrRotationGetsTheSameGradeInPreviewAndExport() async throws {
        let directory = try directory()
        let exact = try await SolidVideoFixture.make(directory: directory, name: "exact", color: color, seconds: 1)
        let expected = try await pixel(preview(exact, recipe(look: .goldenHour)))
        let plain = try await pixel(preview(exact, recipe(look: nil)))
        XCTAssertGreaterThan((expected[0] - expected[2]) - (plain[0] - plain[2]), 8, "the look must be visibly warmer: \(expected) against \(plain)")

        // 160x96 turned 90 degrees clockwise: how an iPhone stores a portrait clip.
        let turned = CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 96, ty: 0)
        let sources: [(String, (Int, Int), CGAffineTransform)] = [
            ("landscape", (192, 108), .identity), ("larger", (192, 320), .identity), ("rotated", (160, 96), turned)
        ]
        for (name, size, transform) in sources {
            let url = try await SolidVideoFixture.make(directory: directory, name: name, color: color, seconds: 1, size: size, preferredTransform: transform)
            let edit = recipe(look: .goldenHour)
            let shown = try await pixel(preview(url, edit))
            assertClose(shown, expected, "\(name) preview")
            let output = directory.appendingPathComponent("\(name)-out.mp4")
            _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: directory.appendingPathComponent("\(name)-state")), branding: .none)
                .export(recipe: edit, assetURLs: ["s": url], outputURL: output)
            let exported = try await pixel(AVAssetImageGenerator(asset: AVURLAsset(url: output)))
            assertClose(exported, expected, "\(name) export")
        }
    }

    @MainActor func testALetterboxedClipKeepsItsBarsAndItsGrade() async throws {
        let directory = try directory()
        let exact = try await SolidVideoFixture.make(directory: directory, name: "exact", color: color, seconds: 1)
        let expected = try await pixel(preview(exact, recipe(look: .goldenHour)))
        let url = try await SolidVideoFixture.make(directory: directory, name: "wide", color: color, seconds: 1, size: (192, 108))
        let frames = try await preview(url, recipe(look: .goldenHour, transform: MediaTransform(scale: 0.3375)))
        let middle = try await pixel(frames), bar = try await pixel(frames, y: 10)
        assertClose(middle, expected, "letterboxed picture")
        XCTAssertLessThan(bar.max() ?? 255, 12, "the bar stays black: \(bar)")
    }

    @MainActor func testATenBitHLGOriginalIsGraded() async throws {
        let directory = try directory()
        let url = directory.appendingPathComponent("hlg.mov")
        try await writeHLG(url)
        let graded = try await pixel(preview(url, recipe(look: .goldenHour)))
        let plain = try await pixel(preview(url, recipe(look: nil)))
        XCTAssertGreaterThan((graded[0] - graded[2]) - (plain[0] - plain[2]), 5, "HLG footage must come out warmer: \(graded) against \(plain)")
    }

    @MainActor func testAnOverlayClipStillRefusesALook() async throws {
        let directory = try directory()
        let url = try await SolidVideoFixture.make(directory: directory, name: "exact", color: color, seconds: 1)
        var edit = recipe(look: nil)
        edit.tracks.append(TimelineTrack(id: "o", kind: .overlay, clips: [TimelineClip(id: "b", sourceAssetID: "s", sourceDuration: 1, look: .goldenHour)]))
        do {
            _ = try await AVPlayerPreviewComposer().makePreview(recipe: edit, assetURLs: ["s": url])
            XCTFail("Only a main video clip takes a look")
        } catch {}
    }

    func testAnOddSizedBufferIsGradedToItsLastRowAndColumn() throws {
        let width = 31, height = 19
        var made: CVPixelBuffer?
        CVPixelBufferCreate(kCFAllocatorDefault, width, height, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &made)
        let source = try XCTUnwrap(made)
        CVPixelBufferLockBaseAddress(source, [])
        for plane in 0..<2 {
            memset(CVPixelBufferGetBaseAddressOfPlane(source, plane), 120, CVPixelBufferGetBytesPerRowOfPlane(source, plane) * CVPixelBufferGetHeightOfPlane(source, plane))
        }
        CVPixelBufferUnlockBaseAddress(source, [])
        let output = try GoldenHourGrade.apply(to: source)
        CVPixelBufferLockBaseAddress(output, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(output, .readOnly) }
        let luma = try XCTUnwrap(CVPixelBufferGetBaseAddressOfPlane(output, 0)).assumingMemoryBound(to: UInt8.self)
        let chroma = try XCTUnwrap(CVPixelBufferGetBaseAddressOfPlane(output, 1)).assumingMemoryBound(to: UInt8.self)
        let expected = GoldenHourGrade.lumaTable[120]
        XCTAssertEqual(luma[(height - 1) * CVPixelBufferGetBytesPerRowOfPlane(output, 0) + width - 1], expected)
        let corner = (height / 2) * CVPixelBufferGetBytesPerRowOfPlane(output, 1) + width - 1
        XCTAssertEqual(chroma[corner], GoldenHourGrade.blueTable[Int(expected) * 256 + 120])
        XCTAssertEqual(chroma[corner + 1], GoldenHourGrade.redTable[Int(expected) * 256 + 120])
    }

    /// One second of a warm mid-tone in the format an iPhone films in by default: 10-bit HEVC, BT.2020, HLG.
    @MainActor private func writeHLG(_ url: URL) async throws {
        let width = 192, height = 320
        let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
        let settings: [String: Any] = [
            AVVideoCodecKey: AVVideoCodecType.hevc, AVVideoWidthKey: width, AVVideoHeightKey: height,
            AVVideoCompressionPropertiesKey: [AVVideoProfileLevelKey: "HEVC_Main10_AutoLevel"],
            AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_2020,
                                        AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_2100_HLG,
                                        AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_2020]
        ]
        guard writer.canApply(outputSettings: settings, forMediaType: .video) else { throw XCTSkip("No 10-bit HEVC encoder on this machine") }
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
            kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
        writer.add(input)
        guard writer.startWriting() else { throw XCTSkip("The 10-bit HEVC encoder did not start: \(String(describing: writer.error))") }
        writer.startSession(atSourceTime: .zero)
        for index in 0..<30 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var made: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &made)
            let buffer = try XCTUnwrap(made)
            CVPixelBufferLockBaseAddress(buffer, [])
            for (plane, values) in [[UInt16(480)], [UInt16(490), UInt16(530)]].enumerated() {
                let base = try XCTUnwrap(CVPixelBufferGetBaseAddressOfPlane(buffer, plane)).assumingMemoryBound(to: UInt16.self)
                let count = CVPixelBufferGetBytesPerRowOfPlane(buffer, plane) / 2 * CVPixelBufferGetHeightOfPlane(buffer, plane)
                // The ten bits sit at the top of each 16-bit sample.
                for sample in 0..<count { base[sample] = values[sample % values.count] << 6 }
            }
            CVPixelBufferUnlockBaseAddress(buffer, [])
            XCTAssertTrue(adaptor.append(buffer, withPresentationTime: CMTime(value: Int64(index), timescale: 30)))
        }
        input.markAsFinished(); await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
    }
}
#endif
