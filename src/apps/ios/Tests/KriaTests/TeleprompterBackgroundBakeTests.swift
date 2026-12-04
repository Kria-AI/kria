import AVFoundation
import UIKit
import XCTest
@testable import Kria

/// KRI-1752: the take-length movie, checked on the file the phone writes (failure modes I14-I21).
/// The source is a frame counter: eight black or white columns spell the frame number, so every sampled frame says which
/// source frame it is. The decoded numbers and a contact sheet are attached to the test result.
final class TeleprompterBackgroundBakeTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("bake-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws { try? FileManager.default.removeItem(at: root) }

    private static let columns = 8

    /// Writes `frames` frames at 30 fps, `size` as coded, each spelling its own index.
    private func writeCounter(_ url: URL, frames: Int, size: CGSize, transform: CGAffineTransform = .identity) async throws {
        let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: Int(size.width), AVVideoHeightKey: Int(size.height),
        ])
        input.transform = transform
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey as String: Int(size.width), kCVPixelBufferHeightKey as String: Int(size.height),
        ])
        writer.add(input)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        for index in 0..<frames {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var made: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &made)
            let buffer = try XCTUnwrap(made)
            CVPixelBufferLockBaseAddress(buffer, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: Int(size.width), height: Int(size.height),
                                                  bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(buffer),
                                                  space: CGColorSpaceCreateDeviceRGB(),
                                                  bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue))
            let width = size.width / CGFloat(Self.columns)
            for bit in 0..<Self.columns {
                context.setFillColor((index >> bit) & 1 == 1 ? UIColor.white.cgColor : UIColor.black.cgColor)
                context.fill(CGRect(x: CGFloat(bit) * width, y: 0, width: width, height: size.height))
            }
            CVPixelBufferUnlockBaseAddress(buffer, [])
            XCTAssertTrue(adaptor.append(buffer, withPresentationTime: CMTime(value: CMTimeValue(index), timescale: 30)))
        }
        input.markAsFinished()
        writer.endSession(atSourceTime: CMTime(value: CMTimeValue(frames), timescale: 30))
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
    }

    private func image(_ asset: AVAsset, at seconds: Double) async throws -> CGImage {
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        return try await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 60_000)).image
    }

    private func number(in image: CGImage) throws -> Int {
        let width = image.width, height = image.height
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        let context = try XCTUnwrap(CGContext(data: &pixels, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        return (0..<Self.columns).reduce(0) { value, bit in
            let x = Int((Double(bit) + 0.5) * Double(width) / Double(Self.columns))
            return value | (pixels[(height / 2 * width + x) * 4 + 1] > 127 ? 1 << bit : 0)
        }
    }

    /// The source frame shown at the middle of every 30 fps output frame.
    private func numbers(_ asset: AVAsset, frames: Range<Int>) async throws -> [Int] {
        var result: [Int] = []
        for frame in frames { result.append(try number(in: try await image(asset, at: (Double(frame) + 0.5) / 30))) }
        return result
    }

    private func event(_ take: Double, _ source: Double, _ state: BackgroundPlaybackEvent.State) -> BackgroundPlaybackEvent {
        BackgroundPlaybackEvent(takeS: take, sourceS: source, state: state)
    }

    func testTheBakedMovieHoldsIdenticalFramesPlaysOnFromThemAndLastsAsLongAsTheTake() async throws {
        let source = root.appendingPathComponent("counter.mov"), take = root.appendingPathComponent("take.mov")
        let output = root.appendingPathComponent("baked.mp4")
        try await writeCounter(source, frames: 60, size: CGSize(width: 128, height: 224)) // 2 s loop
        try await writeCounter(take, frames: 180, size: CGSize(width: 64, height: 64))    // 6 s take

        try await LiveBackgroundPauseBaker().bake(background: source, events: [
            event(0, 0, .playing), event(1, 1, .held), event(2, 1, .playing), event(3.5, 0.5, .held), event(4.5, 0.5, .playing),
        ], takeMovie: take, to: output) { _ in }

        let asset = AVURLAsset(url: output)
        let duration = try await asset.load(.duration).seconds
        XCTAssertEqual(duration, 6, accuracy: 1.0 / 30)

        // Play 0-1 s, hold frame 30, play 30...59 across the loop to 0...14, hold frame 15, play on from 15.
        var expected: [Int] = Array(0..<30)
        expected += [Int](repeating: 30, count: 30)
        expected += Array(30..<60)
        expected += Array(0..<15)
        expected += [Int](repeating: 15, count: 30)
        expected += Array(15..<60)
        let actual = try await numbers(asset, frames: 0..<180)
        attach(actual: actual, expected: expected)
        try await attachSheet(asset)
        XCTAssertEqual(actual, expected)

        // The server cuts windows out of this file, possibly starting inside a hold.
        let composition = AVMutableComposition()
        let track = try XCTUnwrap(composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid))
        let videos = try await asset.loadTracks(withMediaType: .video)
        try track.insertTimeRange(CMTimeRange(start: CMTime(value: 45, timescale: 30), duration: CMTime(value: 30, timescale: 30)),
                                  of: try XCTUnwrap(videos.first), at: .zero)
        let cut = try await numbers(composition, frames: 0..<30)
        XCTAssertEqual(cut, Array(expected[45..<75]))

        // What the server and the phone engine accept: MP4, H.264 4:2:0, upright, video only.
        let video = try XCTUnwrap(videos.first)
        let (transform, size, formats) = try await video.load(.preferredTransform, .naturalSize, .formatDescriptions)
        XCTAssertEqual(transform, .identity)
        XCTAssertEqual(size, CGSize(width: 128, height: 224), "a small source is not scaled up")
        let format = try XCTUnwrap(formats.first)
        XCTAssertEqual(CMFormatDescriptionGetMediaSubType(format), kCMVideoCodecType_H264)
        XCTAssertEqual(CMFormatDescriptionGetExtension(format, extensionKey: kCMFormatDescriptionExtension_ColorPrimaries) as? String,
                       kCMFormatDescriptionColorPrimaries_ITU_R_709_2 as String)
        let audio = try await asset.loadTracks(withMediaType: .audio)
        XCTAssertTrue(audio.isEmpty)
        let header = try Data(contentsOf: output).prefix(8)
        XCTAssertEqual(String(decoding: header.suffix(4), as: UTF8.self), "ftyp")
    }

    func testARotatedSourceIsWrittenUpright() async throws {
        let source = root.appendingPathComponent("turned.mov"), take = root.appendingPathComponent("take.mov")
        let output = root.appendingPathComponent("baked.mp4")
        // Coded landscape, shown portrait: what an iPhone portrait video is.
        try await writeCounter(source, frames: 30, size: CGSize(width: 224, height: 128),
                               transform: CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 128, ty: 0))
        try await writeCounter(take, frames: 45, size: CGSize(width: 64, height: 64))
        try await LiveBackgroundPauseBaker().bake(background: source, events: [event(0, 0, .playing), event(0.5, 0.5, .held)],
                                                  takeMovie: take, to: output) { _ in }
        let tracks = try await AVURLAsset(url: output).loadTracks(withMediaType: .video)
        let (transform, size) = try await XCTUnwrap(tracks.first).load(.preferredTransform, .naturalSize)
        XCTAssertEqual(transform, .identity)
        XCTAssertEqual(size, CGSize(width: 128, height: 224))
    }

    func testAMissingSourceFailsAndLeavesNothingBehind() async throws {
        let take = root.appendingPathComponent("take.mov"), output = root.appendingPathComponent("baked.mp4")
        try await writeCounter(take, frames: 30, size: CGSize(width: 64, height: 64))
        // In the foreground it is a failed bake; away from it, the bake is still owed.
        for foreground in [true, false] {
            var interrupted: Bool?
            do {
                try await LiveBackgroundPauseBaker(appActive: { foreground }).bake(
                    background: root.appendingPathComponent("gone.mov"),
                    events: [event(0, 0, .playing), event(0.5, 0.5, .held)], takeMovie: take, to: output) { _ in }
            } catch is CancellationError {
                interrupted = true
            } catch {
                interrupted = false
            }
            XCTAssertEqual(interrupted, !foreground, "foreground: \(foreground)")
            XCTAssertFalse(FileManager.default.fileExists(atPath: output.path))
        }
    }

    func testTheOutputSizeAndBitrateStayInsideTheRenderCanvasAndThePoolLimit() {
        XCTAssertEqual(LiveBackgroundPauseBaker.outputSize(upright: CGSize(width: 2160, height: 3840)), CGSize(width: 1080, height: 1920))
        XCTAssertEqual(LiveBackgroundPauseBaker.outputSize(upright: CGSize(width: 3840, height: 2160)), CGSize(width: 1920, height: 1080))
        XCTAssertEqual(LiveBackgroundPauseBaker.outputSize(upright: CGSize(width: 719, height: 1279)), CGSize(width: 718, height: 1278))
        for seconds in [20.0, 600, 1800] {
            let bytes = Double(LiveBackgroundPauseBaker.bitrate(seconds: seconds)) * seconds / 8
            XCTAssertLessThanOrEqual(bytes, 400_000_000, "\(seconds) s leaves room under the 512 MB pool limit")
        }
    }

    private func attach(actual: [Int], expected: [Int]) {
        let report = ["actual": actual, "expected": expected]
        guard let data = try? JSONSerialization.data(withJSONObject: report, options: [.sortedKeys]) else { return }
        let attachment = XCTAttachment(data: data, uniformTypeIdentifier: "public.json")
        attachment.name = "kri-1752-baked-frame-numbers.json"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// One thumbnail per quarter second.
    private func attachSheet(_ asset: AVAsset) async throws {
        var thumbs: [UIImage] = []
        for index in 0..<24 { thumbs.append(UIImage(cgImage: try await image(asset, at: Double(index) * 0.25 + 1.0 / 60))) }
        let cell = CGSize(width: 64, height: 112)
        let sheet = UIGraphicsImageRenderer(size: CGSize(width: cell.width * 8 + 7, height: cell.height * 3 + 2)).image { context in
            UIColor.red.setFill()
            context.fill(CGRect(x: 0, y: 0, width: cell.width * 8 + 7, height: cell.height * 3 + 2))
            for (index, thumb) in thumbs.enumerated() {
                thumb.draw(in: CGRect(x: CGFloat(index % 8) * (cell.width + 1), y: CGFloat(index / 8) * (cell.height + 1),
                                      width: cell.width, height: cell.height))
            }
        }
        let attachment = XCTAttachment(image: sheet)
        attachment.name = "kri-1752-baked-contact-sheet.png"
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
