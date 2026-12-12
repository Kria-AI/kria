import AVFoundation
import CoreImage
import UIKit
import XCTest
@testable import Kria

/// KRI-1764: a Talk to Camera take filmed in front of a background shows that look on its upload card, never the raw
/// camera frame. Failure modes written before the code:
/// 1. the mask is applied the wrong way up against a frame read from the movie (a CGImage frame and a pixel-buffer mask
///    disagree on which row is the top), or inverted, so the background covers the speaker;
/// 2. the picture is mirrored against the saved video, or drawn sideways because the track's transform is ignored (and the
///    segmenter is then handed a sideways frame);
/// 3. a background photo is stretched instead of cover-fit, or a video background is not read at all;
/// 4. any unreadable part (take, photo, video, Vision) falls back to the raw frame instead of giving no picture;
/// 5. a paused take is drawn over the picked video instead of the take-length movie it was filmed with, and a take with no
///    background is drawn at all (its card must keep the take's own frame).
final class TalkingTakeLookTests: XCTestCase {
    private var root: URL!

    override func setUp() async throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("talking-look-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDown() async throws { try? FileManager.default.removeItem(at: root) }

    // MARK: Drawing

    func testTheSpeakerIsDrawnUprightOverThePhotoWithTheMaskTheRightWayUp() async throws {
        // Encoded sideways, as an iPhone records portrait: the encoded left edge is the picture's top.
        let take = try await movie(width: 160, height: 96, transform: CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 96, ty: 0)) { x, _, w, _ in
            x < w / 2 ? .red : .blue
        }
        let photo = try png(width: 36, height: 64) { _, _, _, _ in .green }
        let segmenter = FixedSegmenter { _, y, _, h in y < h / 2 ? 255 : 0 }   // the speaker fills the top half

        let data = try await XCTUnwrapAsync(await TalkingTakeLook.jpegData(.init(take: take, background: photo, kind: .image), segmenter: segmenter))
        let image = try XCTUnwrap(UIImage(data: data)?.cgImage)
        attach(data, "Speaker over a photo background")

        XCTAssertLessThan(image.width, image.height, "the card picture is portrait")
        XCTAssertEqual(Double(image.width) / Double(image.height), 9.0 / 16.0, accuracy: 0.02)
        let frame = try XCTUnwrap(segmenter.lastFrameSize)
        XCTAssertLessThan(frame.width, frame.height, "Vision is handed the upright frame, not the sideways one")
        assertColor(image, 0.5, 0.2, .red, "top: the speaker (the take's top, red) where the mask says speaker")
        assertColor(image, 0.5, 0.8, .green, "bottom: the background where the mask says background, not the take's blue")
    }

    func testThePictureIsNotMirroredAgainstTheSavedVideo() async throws {
        let take = try await movie(width: 96, height: 160) { x, _, w, _ in x < w / 2 ? .red : .blue }
        let photo = try png(width: 36, height: 64) { _, _, _, _ in .green }
        let segmenter = FixedSegmenter { x, _, w, _ in x < w / 2 ? 255 : 0 }   // the speaker is on the left of the file

        let data = try await XCTUnwrapAsync(await TalkingTakeLook.jpegData(.init(take: take, background: photo, kind: .image), segmenter: segmenter))
        let image = try XCTUnwrap(UIImage(data: data)?.cgImage)

        assertColor(image, 0.2, 0.5, .red, "the speaker stays on the left, as in the saved video")
        assertColor(image, 0.8, 0.5, .green, "the right is the background")
    }

    func testAPhotoBackgroundIsCoverFitNotStretched() async throws {
        let take = try await movie(width: 96, height: 160) { _, _, _, _ in .red }
        // Landscape thirds: cover-fit into 9:16 shows only the middle third; a stretch would show all three.
        let photo = try png(width: 120, height: 40) { x, _, w, _ in x < w / 3 ? .blue : x < 2 * w / 3 ? .green : .yellow }

        let data = try await XCTUnwrapAsync(await TalkingTakeLook.jpegData(.init(take: take, background: photo, kind: .image),
                                                                          segmenter: FixedSegmenter { _, _, _, _ in 0 }))
        let image = try XCTUnwrap(UIImage(data: data)?.cgImage)

        for x in [0.05, 0.5, 0.95] { assertColor(image, x, 0.5, .green, "x \(x): the middle of the photo, filling the card") }
    }

    func testAVideoBackgroundIsDrawnFromItsOwnFrames() async throws {
        let take = try await movie(width: 96, height: 160) { _, _, _, _ in .red }
        let video = try await movie(width: 96, height: 160) { _, _, _, _ in .magenta }

        let data = try await XCTUnwrapAsync(await TalkingTakeLook.jpegData(.init(take: take, background: video, kind: .video),
                                                                          segmenter: FixedSegmenter { _, _, _, _ in 0 }))
        let image = try XCTUnwrap(UIImage(data: data)?.cgImage)
        attach(data, "Video background, nobody in frame")

        assertColor(image, 0.5, 0.5, .magenta, "the video's frame is behind the speaker")
    }

    func testAnythingUnreadableGivesNoPictureRatherThanTheRawFrame() async throws {
        let take = try await movie(width: 96, height: 160) { _, _, _, _ in .red }
        let photo = try png(width: 36, height: 64) { _, _, _, _ in .green }
        let garbage = root.appendingPathComponent("broken.jpg")
        try Data("not a picture".utf8).write(to: garbage)
        let missing = root.appendingPathComponent("gone.mov")
        let speaker = FixedSegmenter { _, _, _, _ in 255 }

        let noBackground = await TalkingTakeLook.jpegData(.init(take: take, background: missing, kind: .image), segmenter: speaker)
        XCTAssertNil(noBackground, "a background file that is gone")
        let unreadablePhoto = await TalkingTakeLook.jpegData(.init(take: take, background: garbage, kind: .image), segmenter: speaker)
        XCTAssertNil(unreadablePhoto, "a photo that can't be decoded")
        let unreadableVideo = await TalkingTakeLook.jpegData(.init(take: take, background: garbage, kind: .video), segmenter: speaker)
        XCTAssertNil(unreadableVideo, "a video with no frame")
        let noTake = await TalkingTakeLook.jpegData(.init(take: missing, background: photo, kind: .image), segmenter: speaker)
        XCTAssertNil(noTake, "a take that can't be read")
        let visionFailed = await TalkingTakeLook.jpegData(.init(take: take, background: photo, kind: .image), segmenter: FailingSegmenter())
        XCTAssertNil(visionFailed, "no speaker mask: the raw frame is exactly what the card must not show")
    }

    // MARK: Which background

    func testTheBackgroundIsTheOneTheTakeWasFilmedWith() throws {
        let store = TeleprompterStore(accountID: "acct", projectID: UUID(), root: root)
        let picked = try store.importBackground(from: try png(width: 4, height: 4) { _, _, _, _ in .green }, kind: .video)
        let movie = root.appendingPathComponent("take.mov")
        var take = TeleprompterTakeManifest(status: .review, script: TeleprompterScriptDraft(text: "hi"))

        XCTAssertNil(TalkingTakeLook.source(for: take, movie: movie, store: store), "no background: the card keeps the take's own frame")

        take.speakerBackground = picked
        XCTAssertEqual(TalkingTakeLook.source(for: take, movie: movie, store: store),
                       .init(take: movie, background: store.backgroundFileURL(for: picked), kind: .video))

        let synced = SpeakerBackgroundReference(id: UUID(), fileName: "synced.mp4", kind: .video, takeSynced: true)
        take.backgroundPause = TakeBackgroundPause(events: [], output: synced, bake: .baked)
        XCTAssertEqual(TalkingTakeLook.source(for: take, movie: movie, store: store)?.background, store.backgroundFileURL(for: picked),
                       "the take-length movie is not on disk: the picked video")
        try Data("movie".utf8).write(to: store.backgroundFileURL(for: synced))
        XCTAssertEqual(TalkingTakeLook.source(for: take, movie: movie, store: store)?.background, store.backgroundFileURL(for: synced),
                       "a paused take is drawn over the movie it was filmed with")
        take.backgroundPause?.bake = .keptOriginal
        XCTAssertEqual(TalkingTakeLook.source(for: take, movie: movie, store: store)?.background, store.backgroundFileURL(for: picked),
                       "a bake that kept the original uses the original")

        take.backgroundPause = nil
        try FileManager.default.removeItem(at: store.backgroundFileURL(for: picked))
        XCTAssertNotNil(TalkingTakeLook.source(for: take, movie: movie, store: store),
                        "a missing background file still owns the card: it draws nothing rather than fall back to the raw frame")
    }

    // MARK: Helpers

    private typealias RGB = TalkingLookFixture.RGB

    private func png(width: Int, height: Int, _ color: @Sendable (Int, Int, Int, Int) -> RGB) throws -> URL {
        try TalkingLookFixture.png(in: root, width: width, height: height, color)
    }

    private func movie(width: Int, height: Int, transform: CGAffineTransform = .identity,
                       _ color: @Sendable (Int, Int, Int, Int) -> RGB) async throws -> URL {
        try await TalkingLookFixture.movie(in: root, width: width, height: height, transform: transform, color)
    }

    private func assertColor(_ image: CGImage, _ fx: Double, _ fy: Double, _ expected: RGB, _ message: String,
                             file: StaticString = #filePath, line: UInt = #line) {
        let got = TalkingLookFixture.color(of: image, fx, fy)
        XCTAssertTrue(got.isClose(to: expected), "\(message): got \(got), want \(expected)", file: file, line: line)
    }

    private func attach(_ jpeg: Data, _ name: String) {
        let attachment = XCTAttachment(data: jpeg, uniformTypeIdentifier: "public.jpeg")
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}

/// Pictures and movies of plain colours for the KRI-1764 tests, drawn with row 0 at the top. The upload-card tests in
/// `BackgroundUploadRetryTests` use them too.
enum TalkingLookFixture {
    struct RGB: Equatable, CustomStringConvertible {
        let r: UInt8, g: UInt8, b: UInt8
        static let red = RGB(r: 255, g: 0, b: 0), green = RGB(r: 0, g: 255, b: 0), blue = RGB(r: 0, g: 0, b: 255)
        static let yellow = RGB(r: 255, g: 255, b: 0), magenta = RGB(r: 255, g: 0, b: 255)

        /// Within JPEG and colour-conversion error of `other`.
        func isClose(to other: RGB) -> Bool {
            abs(Int(r) - Int(other.r)) < 60 && abs(Int(g) - Int(other.g)) < 60 && abs(Int(b) - Int(other.b)) < 60
        }

        var description: String { "(\(r), \(g), \(b))" }
    }

    /// Draws `color(x, y, width, height)` with row 0 at the top.
    private static func pixels(width: Int, height: Int, into base: UnsafeMutableRawPointer, rowBytes: Int, bgra: Bool,
                               _ color: (Int, Int, Int, Int) -> RGB) {
        for y in 0..<height {
            let row = base.advanced(by: y * rowBytes).assumingMemoryBound(to: UInt8.self)
            for x in 0..<width {
                let c = color(x, y, width, height)
                row[x * 4 + 0] = bgra ? c.b : c.r; row[x * 4 + 1] = c.g; row[x * 4 + 2] = bgra ? c.r : c.b; row[x * 4 + 3] = 255
            }
        }
    }

    static func png(in root: URL, width: Int, height: Int, _ color: @Sendable (Int, Int, Int, Int) -> RGB) throws -> URL {
        let context = try XCTUnwrap(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                              space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        pixels(width: width, height: height, into: try XCTUnwrap(context.data), rowBytes: context.bytesPerRow, bgra: false, color)
        let url = root.appendingPathComponent("\(UUID().uuidString).png")
        try XCTUnwrap(UIImage(cgImage: try XCTUnwrap(context.makeImage())).pngData()).write(to: url)
        return url
    }

    /// One second of a still picture, encoded at `width`x`height` with `transform` as the track's display transform.
    static func movie(in root: URL, width: Int, height: Int, transform: CGAffineTransform = .identity,
                      _ color: @Sendable (Int, Int, Int, Int) -> RGB) async throws -> URL {
        let url = root.appendingPathComponent("\(UUID().uuidString).mov")
        let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height])
        input.transform = transform
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
        writer.add(input); XCTAssertTrue(writer.startWriting()); writer.startSession(atSourceTime: .zero)
        for index in 0..<30 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let frame = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(frame, [])
            pixels(width: width, height: height, into: try XCTUnwrap(CVPixelBufferGetBaseAddress(frame)),
                   rowBytes: CVPixelBufferGetBytesPerRow(frame), bgra: true, color)
            CVPixelBufferUnlockBaseAddress(frame, [])
            XCTAssertTrue(adaptor.append(frame, withPresentationTime: CMTime(value: Int64(index), timescale: 30)))
        }
        writer.endSession(atSourceTime: CMTime(value: 30, timescale: 30))
        input.markAsFinished(); await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed, String(describing: writer.error))
        return url
    }

    /// The colour at a point given as fractions of the picture, `y` from the top.
    static func color(of image: CGImage, _ fx: Double, _ fy: Double) -> RGB {
        var rgba = [UInt8](repeating: 0, count: 4)
        let x = Double(image.width) * fx, y = Double(image.height) * fy
        rgba.withUnsafeMutableBytes { bytes in
            let context = CGContext(data: bytes.baseAddress, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                    space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
            // CGContext is y-up: move the wanted point (y from the top) onto the single pixel.
            context.draw(image, in: CGRect(x: -x, y: -(Double(image.height) - y), width: Double(image.width), height: Double(image.height)))
        }
        return RGB(r: rgba[0], g: rgba[1], b: rgba[2])
    }
}

/// A mask of `value(x, y, width, height)`, row 0 at the top, the same type Vision answers. Remembers the frame it was given.
/// Stands in for Vision in the upload-card tests too.
final class FixedSegmenter: PersonSegmenting, @unchecked Sendable {
    private let value: @Sendable (Int, Int, Int, Int) -> UInt8
    private(set) var lastFrameSize: CGSize?
    init(_ value: @escaping @Sendable (Int, Int, Int, Int) -> UInt8) { self.value = value }

    func mask(for frame: CVPixelBuffer) throws -> CVPixelBuffer {
        lastFrameSize = CGSize(width: CVPixelBufferGetWidth(frame), height: CVPixelBufferGetHeight(frame))
        let width = 36, height = 64
        var buffer: CVPixelBuffer?
        CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_OneComponent8, [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &buffer)
        guard let mask = buffer else { throw CocoaError(.featureUnsupported) }
        CVPixelBufferLockBaseAddress(mask, [])
        defer { CVPixelBufferUnlockBaseAddress(mask, []) }
        let base = CVPixelBufferGetBaseAddress(mask)!.assumingMemoryBound(to: UInt8.self)
        let stride = CVPixelBufferGetBytesPerRow(mask)
        for y in 0..<height { for x in 0..<width { base[y * stride + x] = value(x, y, width, height) } }
        return mask
    }
}

private struct FailingSegmenter: PersonSegmenting {
    func mask(for frame: CVPixelBuffer) throws -> CVPixelBuffer { throw CocoaError(.featureUnsupported) }
}

/// `XCTUnwrap` for an expression that is itself awaited.
private func XCTUnwrapAsync<T>(_ value: @autoclosure () async throws -> T?, file: StaticString = #filePath, line: UInt = #line) async throws -> T {
    let result = try await value()
    return try XCTUnwrap(result, file: file, line: line)
}
