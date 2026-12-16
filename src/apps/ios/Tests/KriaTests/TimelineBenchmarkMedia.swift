import AVFoundation
import VideoToolbox
import UIKit
import XCTest

/// KRI-1788: source movies whose frames say who they are. The top band of every frame carries ten black or white
/// blocks: eight bits of frame index and two bits of clip index. A preview frame or a timeline tile is identified by
/// reading those blocks back, independent of any timestamp the code under test reports.
///
/// The rest of the frame is a detailed texture that drifts a few pixels per frame, so the encoder produces real
/// predicted frames and decoding costs what phone footage costs, rather than the near-free decode of flat colour.
enum TimelineBenchmarkMedia {
    struct Identity: Hashable, CustomStringConvertible {
        let clip: Int
        let frame: Int
        var description: String { "clip \(clip) frame \(frame)" }
    }

    struct Spec {
        var width = 540
        var height = 960
        var fps: Int32 = 30
        var seconds = 4.0
        var keyFrameInterval = 30
        var bitsPerSecond = 4_000_000
        var hevc = false
        /// 10-bit HLG HEVC, what an iPhone records by default.
        var hdr = false

        /// `KRIA_TIMELINE_BENCH=1`: the measured configuration (1080x1920 HEVC at a phone bitrate, one key frame
        /// per second). The default keeps the unit-test run quick while exercising the same code.
        static var current: Spec {
            guard ProcessInfo.processInfo.environment["KRIA_TIMELINE_BENCH"] == "1" else { return Spec() }
            return Spec(width: 1080, height: 1920, fps: 30, seconds: 6, keyFrameInterval: 30, bitsPerSecond: 12_000_000, hevc: true)
        }
    }

    static let bandFraction: CGFloat = 0.08
    static let blocks = 10

    static func writeVideo(to url: URL, clip: Int, spec: Spec) async throws {
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let codec: AVVideoCodecType = spec.hevc || spec.hdr ? .hevc : .h264
        var compression: [String: Any] = [
            AVVideoAverageBitRateKey: spec.bitsPerSecond,
            AVVideoMaxKeyFrameIntervalKey: spec.keyFrameInterval,
            AVVideoExpectedSourceFrameRateKey: spec.fps,
        ]
        var settings: [String: Any] = [AVVideoCodecKey: codec, AVVideoWidthKey: spec.width, AVVideoHeightKey: spec.height]
        if spec.hdr {
            compression[AVVideoProfileLevelKey] = kVTProfileLevel_HEVC_Main10_AutoLevel as String
            settings[AVVideoColorPropertiesKey] = [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_2020,
                AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_2100_HLG, AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_2020]
        }
        settings[AVVideoCompressionPropertiesKey] = compression
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
        input.expectsMediaDataInRealTime = false
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey as String: spec.width, kCVPixelBufferHeightKey as String: spec.height,
        ])
        writer.add(input)
        guard writer.startWriting() else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
        writer.startSession(atSourceTime: .zero)
        let texture = try makeTexture(width: spec.width, height: spec.height + 400, seed: UInt64(clip + 1))
        let frames = Int(spec.seconds * Double(spec.fps))
        for index in 0..<frames {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixel = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(pixel, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixel), width: spec.width,
                height: spec.height, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pixel),
                space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue))
            draw(frame: index, clip: clip, texture: texture, in: context, width: spec.width, height: spec.height)
            CVPixelBufferUnlockBaseAddress(pixel, [])
            guard adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(index), timescale: spec.fps)) else {
                throw writer.error ?? CocoaError(.fileWriteUnknown)
            }
        }
        writer.endSession(atSourceTime: CMTime(value: Int64(frames), timescale: spec.fps))
        input.markAsFinished()
        await writer.finishWriting()
        guard writer.status == .completed else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
    }

    /// A clip with a sound track (a quiet tone), as phone footage has: `writeVideo`'s picture muxed with AAC sound.
    static func writeVideoWithSound(to url: URL, clip: Int, spec: Spec) async throws {
        let folder = url.deletingLastPathComponent()
        let picture = folder.appendingPathComponent("picture-\(UUID().uuidString).mp4")
        let sound = folder.appendingPathComponent("tone-\(UUID().uuidString).m4a")
        defer { try? FileManager.default.removeItem(at: picture); try? FileManager.default.removeItem(at: sound) }
        try await writeVideo(to: picture, clip: clip, spec: spec)
        let rate = 44_100.0
        let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1))
        let frames = AVAudioFrameCount(rate * spec.seconds)
        let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames))
        buffer.frameLength = frames
        let samples = try XCTUnwrap(buffer.floatChannelData)[0]
        for index in 0..<Int(frames) { samples[index] = 0.1 * sin(2 * .pi * 440 * Float(index) / Float(rate)) }
        do {
            let file = try AVAudioFile(forWriting: sound, settings: [AVFormatIDKey: kAudioFormatMPEG4AAC,
                AVSampleRateKey: rate, AVNumberOfChannelsKey: 1])
            try file.write(from: buffer)
        }
        let pictureAsset = AVURLAsset(url: picture), soundAsset = AVURLAsset(url: sound)
        let pictureTracks = try await pictureAsset.loadTracks(withMediaType: .video)
        let soundTracks = try await soundAsset.loadTracks(withMediaType: .audio)
        let pictureTrack = try XCTUnwrap(pictureTracks.first), soundTrack = try XCTUnwrap(soundTracks.first)
        let pictureRange = try await pictureTrack.load(.timeRange), soundRange = try await soundTrack.load(.timeRange)
        let composition = AVMutableComposition()
        try composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)?
            .insertTimeRange(pictureRange, of: pictureTrack, at: .zero)
        let soundLength = CMTimeMinimum(pictureRange.duration, soundRange.duration)
        try composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)?
            .insertTimeRange(CMTimeRange(start: soundRange.start, duration: soundLength), of: soundTrack, at: .zero)
        let export = try XCTUnwrap(AVAssetExportSession(asset: composition, presetName: AVAssetExportPresetPassthrough))
        try await export.export(to: url, as: .mov)
    }

    /// Mean per-channel difference (0-255) of two pictures, drawn at the first one's size.
    static func meanDifference(_ a: CGImage, _ b: CGImage) -> Double {
        let width = a.width, height = a.height
        func pixels(_ image: CGImage) -> [UInt8] {
            var data = [UInt8](repeating: 0, count: width * height * 4)
            data.withUnsafeMutableBytes { buffer in
                let context = CGContext(data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8,
                    bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
                context?.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            }
            return data
        }
        let (left, right) = (pixels(a), pixels(b))
        var total = 0
        for index in left.indices where index % 4 != 3 { total += abs(Int(left[index]) - Int(right[index])) }
        return Double(total) / Double(width * height * 3)
    }

    static func writePhoto(to url: URL, clip: Int, width: Int = 540, height: Int = 960) throws {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(size: CGSize(width: width, height: height), format: format).image { context in
            let texture = try? makeTexture(width: width, height: height + 400, seed: UInt64(clip + 1))
            context.cgContext.saveGState()
            // UIKit's context is flipped; draw in Core Graphics coordinates like the movie frames.
            context.cgContext.translateBy(x: 0, y: CGFloat(height))
            context.cgContext.scaleBy(x: 1, y: -1)
            if let texture { draw(frame: 0, clip: clip, texture: texture, in: context.cgContext, width: width, height: height) }
            context.cgContext.restoreGState()
        }
        try XCTUnwrap(image.pngData()).write(to: url)
    }

    /// Reads the identity band back. Nil means the picture is not a benchmark frame (blank, a placeholder, a cut
    /// mid-transition).
    static func identity(of image: CGImage) -> Identity? {
        let width = blocks * 4, height = 72
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        let ok: Bool = pixels.withUnsafeMutableBytes { bytes in
            guard let context = CGContext(data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8,
                bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.interpolationQuality = .medium
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard ok else { return nil }
        let row = Int(CGFloat(height) * bandFraction / 2)
        var value = 0
        for block in 0..<blocks {
            let offset = (row * width + block * 4 + 2) * 4
            let luma = (Int(pixels[offset]) + Int(pixels[offset + 1]) + Int(pixels[offset + 2])) / 3
            // Ambiguous grey means a blend or a scaled edge, not a readable frame.
            if luma > 70 && luma < 185 { return nil }
            if luma >= 185 { value |= 1 << block }
        }
        return Identity(clip: value >> 8, frame: value & 0xFF)
    }

    // MARK: - Drawing

    private static func draw(frame: Int, clip: Int, texture: CGImage, in context: CGContext, width: Int, height: Int) {
        let w = CGFloat(width), h = CGFloat(height)
        // Drift the texture so consecutive frames are similar but not identical, like a handheld shot.
        context.draw(texture, in: CGRect(x: 0, y: -CGFloat(frame * 3 % 400), width: w, height: CGFloat(texture.height)))
        let hue = CGFloat((clip * 97 + frame * 3) % 360) / 360
        context.setFillColor(UIColor(hue: hue, saturation: 0.8, brightness: 0.9, alpha: 0.55).cgColor)
        let radius = w * 0.22
        let cx = w / 2 + cos(CGFloat(frame) / 9) * w * 0.25, cy = h * 0.45 + sin(CGFloat(frame) / 7) * h * 0.2
        context.fillEllipse(in: CGRect(x: cx - radius, y: cy - radius, width: radius * 2, height: radius * 2))
        let band = h * bandFraction
        let value = (clip << 8) | (frame & 0xFF)
        let blockWidth = w / CGFloat(blocks)
        for block in 0..<blocks {
            let on = value & (1 << block) != 0
            context.setFillColor(on ? UIColor.white.cgColor : UIColor.black.cgColor)
            context.fill(CGRect(x: CGFloat(block) * blockWidth, y: h - band, width: blockWidth + 1, height: band))
        }
    }

    private static func makeTexture(width: Int, height: Int, seed: UInt64) throws -> CGImage {
        let context = try XCTUnwrap(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
            bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        var state = seed &* 0x9E37_79B9_7F4A_7C15
        func next() -> CGFloat {
            state = state &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return CGFloat(state >> 40) / CGFloat(1 << 24)
        }
        context.setFillColor(UIColor(white: 0.45, alpha: 1).cgColor)
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let count = width * height / 260
        for _ in 0..<count {
            context.setFillColor(UIColor(red: next(), green: next(), blue: next(), alpha: 1).cgColor)
            let size = 2 + next() * 14
            context.fill(CGRect(x: next() * CGFloat(width), y: next() * CGFloat(height), width: size, height: size))
        }
        return try XCTUnwrap(context.makeImage())
    }
}
