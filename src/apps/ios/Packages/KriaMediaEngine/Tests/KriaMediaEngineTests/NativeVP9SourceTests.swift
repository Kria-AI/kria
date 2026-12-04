#if canImport(AVFoundation)
@preconcurrency import AVFoundation
import XCTest
import CoreImage
@testable import KriaMediaEngine

final class NativeVP9SourceTests: XCTestCase {
    @MainActor func testImageSourcesBypassConversion() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let image = directory.appendingPathComponent("photo.png")
        try CIContext().writePNGRepresentation(of: CIImage(color: .red).cropped(to: CGRect(x: 0, y: 0, width: 32, height: 32)),
            to: image, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
        let output = try await NativeVP9Source.shared.prepare(image, cacheDirectory: directory.appendingPathComponent("cache"))
        XCTAssertEqual(output, image)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: directory.path), ["photo.png"])
    }

    @MainActor func testCancelledPreparationDoesNotPublishCache() async throws {
        let source = try XCTUnwrap(Bundle.module.url(forResource: "vp9-synthetic", withExtension: "mp4", subdirectory: "Fixtures"))
        let cache = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cache) }
        let task = Task {
            withUnsafeCurrentTask { $0?.cancel() }
            return try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)
        }
        do { _ = try await task.value; XCTFail("Cancelled conversion succeeded") }
        catch is CancellationError { }
        XCTAssertFalse(FileManager.default.fileExists(atPath: cache.path))
    }

    @MainActor func testVP9SourceConvertsLocallyWithAudioAndReusableCache() async throws {
        let source = try XCTUnwrap(Bundle.module.url(forResource: "vp9-synthetic", withExtension: "mp4", subdirectory: "Fixtures"))
        let cache = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cache) }
        let original = try SHA256Fingerprinter().fingerprint(file: source)
        let output = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)
        XCTAssertNotEqual(source, output)
        XCTAssertEqual(try SHA256Fingerprinter().fingerprint(file: source), original)
        let asset = AVURLAsset(url: output)
        let duration = try await asset.load(.duration)
        XCTAssertEqual(duration.seconds, 1, accuracy: 0.05)
        let tracks = try await asset.loadTracks(withMediaType: .video)
        let video = try XCTUnwrap(tracks.first)
        let formats = try await video.load(.formatDescriptions)
        XCTAssertEqual(formats.map(CMFormatDescriptionGetMediaSubType), [kCMVideoCodecType_H264])
        let audio = try await asset.loadTracks(withMediaType: .audio)
        XCTAssertEqual(audio.count, 1)
        let audioReader = try AVAssetReader(asset: asset)
        let audioOutput = AVAssetReaderTrackOutput(track: try XCTUnwrap(audio.first), outputSettings: [AVFormatIDKey: kAudioFormatLinearPCM])
        audioReader.add(audioOutput)
        XCTAssertTrue(audioReader.startReading())
        XCTAssertNotNil(audioOutput.copyNextSampleBuffer())
        audioReader.cancelReading()
        let generator = AVAssetImageGenerator(asset: asset)
        for seconds in [0.0, 0.5, 0.9] {
            let frame = try await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 600))
            XCTAssertEqual(frame.image.width, 160)
            XCTAssertEqual(frame.image.height, 96)
        }
        let again = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)
        XCTAssertEqual(output, again)
        // One proxy, however often it is prepared. (The cache directory also holds remembered source fingerprints.)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: cache.path).filter { $0.hasSuffix(".mp4") }.count, 1)
        let passthrough = try await NativeVP9Source.shared.prepare(output, cacheDirectory: cache)
        XCTAssertEqual(passthrough, output)
    }

    @MainActor func testHEVCSourceConvertsToSDRH264Proxy() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let source = try await makeHEVCVideo(in: directory)
        let cache = directory.appendingPathComponent("cache")

        let output = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)
        XCTAssertNotEqual(output, source)
        let asset = AVURLAsset(url: output)
        let tracks = try await asset.loadTracks(withMediaType: .video)
        let video = try XCTUnwrap(tracks.first)
        let formats = try await video.load(.formatDescriptions)
        XCTAssertEqual(formats.map(CMFormatDescriptionGetMediaSubType), [kCMVideoCodecType_H264])
        let color = (CMFormatDescriptionGetExtensions(try XCTUnwrap(formats.first)) as NSDictionary?) ?? [:]
        XCTAssertEqual(color[kCMFormatDescriptionExtension_TransferFunction] as? String,
                       AVVideoTransferFunction_ITU_R_709_2 as String)
        let reader = try AVAssetReader(asset: asset)
        let decoded = AVAssetReaderTrackOutput(track: video, outputSettings: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
        ])
        reader.add(decoded)
        XCTAssertTrue(reader.startReading())
        XCTAssertNotNil(decoded.copyNextSampleBuffer())
        reader.cancelReading()
        let again = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)
        XCTAssertEqual(again, output)
    }

    /// An iPhone spatial recording carries a second sound track of the same take. Export plays the first one only,
    /// so the editing copy must too; mixing both is an audible echo in the editor preview.
    @MainActor func testProxyKeepsOnlyThePrimaryAudioTrack() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let source = try await makeTwoAudioTrackVideo(in: directory, primaryHz: 440, secondaryHz: 1500)
        let sourceTracks = try await AVURLAsset(url: source).loadTracks(withMediaType: .audio)
        XCTAssertEqual(sourceTracks.count, 2)

        // Phones that opened this clip before already hold the mixed copy under the old name.
        let cache = directory.appendingPathComponent("cache")
        try FileManager.default.createDirectory(at: cache, withIntermediateDirectories: true)
        let stale = cache.appendingPathComponent("source-proxy-v2-\(try SHA256Fingerprinter().fingerprint(file: source).hex).mp4")
        try Data("mixed".utf8).write(to: stale)

        let output = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)

        XCTAssertNotEqual(output.lastPathComponent, stale.lastPathComponent, "the old mixed copy was reused")
        XCTAssertFalse(FileManager.default.fileExists(atPath: stale.path))
        let samples = try await monoSamples(of: output)
        let primary = power(of: samples, atHz: 440), secondary = power(of: samples, atHz: 1500)
        XCTAssertGreaterThan(primary, 0.01)
        XCTAssertLessThan(secondary, primary * 0.01, "the second source track was mixed into the editing copy")
    }

    /// Converting is slow, and a single-track clip's old copy never had the echo, so it is kept.
    @MainActor func testSingleTrackSourceKeepsItsEarlierCopy() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let source = try await makeHEVCVideo(in: directory)
        let cache = directory.appendingPathComponent("cache")
        try FileManager.default.createDirectory(at: cache, withIntermediateDirectories: true)
        let earlier = cache.appendingPathComponent("source-proxy-v2-\(try SHA256Fingerprinter().fingerprint(file: source).hex).mp4")
        try Data("earlier copy".utf8).write(to: earlier)

        let output = try await NativeVP9Source.shared.prepare(source, cacheDirectory: cache)

        XCTAssertEqual(try Data(contentsOf: output), Data("earlier copy".utf8))
        XCTAssertFalse(FileManager.default.fileExists(atPath: earlier.path))
    }

    @MainActor private func makeTwoAudioTrackVideo(in directory: URL, primaryHz: Double, secondaryHz: Double) async throws -> URL {
        let picture = AVURLAsset(url: try await makeHEVCVideo(in: directory))
        let composition = AVMutableComposition()
        let range = CMTimeRange(start: .zero, duration: try await picture.load(.duration))
        let video = try XCTUnwrap(composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid))
        let pictureTracks = try await picture.loadTracks(withMediaType: .video)
        try video.insertTimeRange(range, of: try XCTUnwrap(pictureTracks.first), at: .zero)
        for hz in [primaryHz, secondaryHz] {
            let tone = directory.appendingPathComponent("tone-\(Int(hz)).caf")
            let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2))
            let frames = AVAudioFrameCount(range.duration.seconds * 48_000)
            let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames))
            buffer.frameLength = frames
            for channel in 0..<2 {
                for frame in 0..<Int(frames) {
                    buffer.floatChannelData![channel][frame] = Float(0.3 * sin(2 * Double.pi * hz * Double(frame) / 48_000))
                }
            }
            do { try AVAudioFile(forWriting: tone, settings: format.settings).write(from: buffer) }
            let audio = AVURLAsset(url: tone)
            let audioTracks = try await audio.loadTracks(withMediaType: .audio)
            let sound = try XCTUnwrap(audioTracks.first)
            let track = try XCTUnwrap(composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid))
            let available = try await sound.load(.timeRange)
            try track.insertTimeRange(range.intersection(available), of: sound, at: .zero)
        }
        let output = directory.appendingPathComponent("two-tracks.mov")
        let export = try XCTUnwrap(AVAssetExportSession(asset: composition, presetName: AVAssetExportPresetPassthrough))
        export.outputURL = output
        export.outputFileType = .mov
        await export.export()
        XCTAssertEqual(export.status, .completed, "\(String(describing: export.error))")
        return output
    }

    @MainActor private func monoSamples(of url: URL) async throws -> [Float] {
        let asset = AVURLAsset(url: url)
        let tracks = try await asset.loadTracks(withMediaType: .audio)
        let reader = try AVAssetReader(asset: asset)
        let output = AVAssetReaderTrackOutput(track: try XCTUnwrap(tracks.first), outputSettings: [
            AVFormatIDKey: kAudioFormatLinearPCM, AVNumberOfChannelsKey: 1, AVSampleRateKey: 48_000,
            AVLinearPCMBitDepthKey: 32, AVLinearPCMIsFloatKey: true,
            AVLinearPCMIsBigEndianKey: false, AVLinearPCMIsNonInterleaved: false
        ])
        reader.add(output)
        XCTAssertTrue(reader.startReading())
        var samples: [Float] = []
        while let buffer = output.copyNextSampleBuffer() {
            guard let block = CMSampleBufferGetDataBuffer(buffer) else { continue }
            var chunk = [Float](repeating: 0, count: CMBlockBufferGetDataLength(block) / MemoryLayout<Float>.size)
            _ = chunk.withUnsafeMutableBytes { CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: $0.count, destination: $0.baseAddress!) }
            samples += chunk
        }
        return samples
    }

    private func power(of samples: [Float], atHz hz: Double) -> Double {
        var real = 0.0, imaginary = 0.0
        for (index, sample) in samples.enumerated() {
            let phase = 2 * Double.pi * hz * Double(index) / 48_000
            real += Double(sample) * cos(phase); imaginary += Double(sample) * sin(phase)
        }
        let scale = 2 / Double(max(samples.count, 1))
        return (real * scale) * (real * scale) + (imaginary * scale) * (imaginary * scale)
    }

    @MainActor private func makeHEVCVideo(in directory: URL) async throws -> URL {
        let source = directory.appendingPathComponent("phone-hevc.mp4")
        let writer = try AVAssetWriter(outputURL: source, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.hevc, AVVideoWidthKey: 64, AVVideoHeightKey: 64
        ])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey as String: 64, kCVPixelBufferHeightKey as String: 64
        ])
        writer.add(input)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        for frame in 0..<3 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var raw: CVPixelBuffer?
            XCTAssertEqual(CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &raw), kCVReturnSuccess)
            let pixel = try XCTUnwrap(raw)
            CVPixelBufferLockBaseAddress(pixel, [])
            memset(try XCTUnwrap(CVPixelBufferGetBaseAddress(pixel)), Int32(frame * 40), CVPixelBufferGetDataSize(pixel))
            CVPixelBufferUnlockBaseAddress(pixel, [])
            XCTAssertTrue(adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(frame), timescale: 30)))
        }
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed, "\(String(describing: writer.error))")
        return source
    }
}
#endif
