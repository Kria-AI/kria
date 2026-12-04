import AVFoundation
import UIKit

enum BackgroundBakeError: Error { case unreadableTake, writeFailed, tooLarge }

/// Writes the take-length background of a paused take. A seam so the flow's lifecycle is testable.
protocol BackgroundPauseBaking: Sendable {
    /// Puts the finished movie at `destination`, or leaves nothing there. Throws `CancellationError` when cancelled or
    /// when the app left the foreground (the bake is still owed); any other error is a failed bake.
    func bake(background: URL, events: [BackgroundPlaybackEvent], takeMovie: URL, to destination: URL,
              progress: @escaping @Sendable (Double) -> Void) async throws
}

/// A video-only composition of the original (play stretches inserted, holds one frame stretched, as the engine holds its
/// tail), read at a constant 30 fps and written as upright 8-bit BT.709 H.264 in MP4. The server and the phone renderer
/// then treat it like any other Visuals video.
struct LiveBackgroundPauseBaker: BackgroundPauseBaking {
    private static let framesPerSecond: CMTimeScale = 30
    private static let timescale: CMTimeScale = 60_000
    /// The pool refuses videos over 512 MB.
    private static let maximumBytes = 500_000_000

    /// A failure while the app is not in the foreground is an interruption, not a failed bake.
    var appActive: @Sendable () async -> Bool = { await MainActor.run { UIApplication.shared.applicationState == .active } }

    /// The original's upright size, scaled down (never up) to fit the 1080x1920 render canvas, in even pixels.
    static func outputSize(upright: CGSize) -> CGSize {
        let short = min(upright.width, upright.height), long = max(upright.width, upright.height)
        let scale = min(1, 1080 / max(1, short), 1920 / max(1, long))
        func even(_ value: CGFloat) -> CGFloat { max(2, ((value * scale).rounded() / 2).rounded(.down) * 2) }
        return CGSize(width: even(upright.width), height: even(upright.height))
    }

    /// 8 Mbps, less for a long take so the file stays well inside the pool limit.
    static func bitrate(seconds: Double) -> Int {
        Int(min(8_000_000, 400_000_000 * 8 / max(1, seconds)))
    }

    func bake(background: URL, events: [BackgroundPlaybackEvent], takeMovie: URL, to destination: URL,
              progress: @escaping @Sendable (Double) -> Void) async throws {
        let staging = FileManager.default.temporaryDirectory.appendingPathComponent("background-\(UUID().uuidString).mp4")
        defer { try? FileManager.default.removeItem(at: staging) }
        do {
            try await write(background: background, events: events, takeMovie: takeMovie, to: staging, progress: progress)
            try Task.checkCancellation()
            try? FileManager.default.removeItem(at: destination)
            try FileManager.default.moveItem(at: staging, to: destination)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            let active = await appActive()
            if CinematicBakeInterruption.shouldPause(after: error, taskCancelled: Task.isCancelled, appActive: active) {
                throw CancellationError()
            }
            throw error
        }
    }

    private func write(background: URL, events: [BackgroundPlaybackEvent], takeMovie: URL, to url: URL,
                       progress: @escaping @Sendable (Double) -> Void) async throws {
        let total = try await AVURLAsset(url: takeMovie).load(.duration).convertScale(Self.timescale, method: .default)
        guard total.seconds.isFinite, total.seconds > 0 else { throw BackgroundBakeError.unreadableTake }
        let asset = AVURLAsset(url: background)
        let loop = try await LoopingVideoBackground.loopComposition(of: asset)
        let source = loop.source
        let (natural, preferred) = try await source.load(.naturalSize, .preferredTransform)

        let composition = AVMutableComposition()
        guard let track = composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid) else {
            throw BackgroundBakeError.writeFailed
        }
        try await Self.lay(BackgroundPauseTimeline.spans(events: events, takeDuration: total.seconds,
                                                         assetDuration: loop.composition.duration.seconds),
                           of: source, period: loop.composition.duration, total: total, into: track)

        let turned = CGRect(origin: .zero, size: natural).applying(preferred)
        let size = Self.outputSize(upright: CGSize(width: abs(turned.width), height: abs(turned.height)))
        let layer = AVMutableVideoCompositionLayerInstruction(assetTrack: track)
        layer.setTransform(preferred
            .concatenating(CGAffineTransform(translationX: -turned.minX, y: -turned.minY))
            .concatenating(CGAffineTransform(scaleX: size.width / abs(turned.width), y: size.height / abs(turned.height))),
                           at: .zero)
        let instruction = AVMutableVideoCompositionInstruction()
        instruction.timeRange = CMTimeRange(start: .zero, duration: total)
        instruction.layerInstructions = [layer]
        let video = AVMutableVideoComposition()
        video.instructions = [instruction]
        video.frameDuration = CMTime(value: 1, timescale: Self.framesPerSecond)
        video.renderSize = size
        video.colorPrimaries = AVVideoColorPrimaries_ITU_R_709_2
        video.colorTransferFunction = AVVideoTransferFunction_ITU_R_709_2
        video.colorYCbCrMatrix = AVVideoYCbCrMatrix_ITU_R_709_2

        let reader = try AVAssetReader(asset: composition)
        let output = AVAssetReaderVideoCompositionOutput(videoTracks: [track], videoSettings: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
        ])
        output.videoComposition = video
        output.alwaysCopiesSampleData = false
        reader.add(output)

        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264,
            AVVideoWidthKey: Int(size.width),
            AVVideoHeightKey: Int(size.height),
            AVVideoCompressionPropertiesKey: [
                AVVideoAverageBitRateKey: Self.bitrate(seconds: total.seconds),
                AVVideoMaxKeyFrameIntervalKey: Int(Self.framesPerSecond),
                AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
            ],
            AVVideoColorPropertiesKey: [
                AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
                AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
                AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2,
            ],
        ])
        input.expectsMediaDataInRealTime = false
        writer.add(input)

        guard reader.startReading(), writer.startWriting() else { throw reader.error ?? writer.error ?? BackgroundBakeError.writeFailed }
        defer {
            if reader.status == .reading { reader.cancelReading() }
            if writer.status == .writing { writer.cancelWriting() }
        }
        writer.startSession(atSourceTime: .zero)
        var written = 0
        while let sample = output.copyNextSampleBuffer() {
            while !input.isReadyForMoreMediaData {
                guard writer.status == .writing else { throw writer.error ?? BackgroundBakeError.writeFailed }
                try await Task.sleep(for: .milliseconds(5))
            }
            try Task.checkCancellation()
            guard input.append(sample) else { throw writer.error ?? BackgroundBakeError.writeFailed }
            written += 1
            if written.isMultiple(of: Int(Self.framesPerSecond)) {
                progress(min(1, CMSampleBufferGetPresentationTimeStamp(sample).seconds / total.seconds))
            }
        }
        guard reader.status == .completed else { throw reader.error ?? BackgroundBakeError.writeFailed }
        input.markAsFinished()
        writer.endSession(atSourceTime: total)
        await writer.finishWriting()
        guard writer.status == .completed else { throw writer.error ?? BackgroundBakeError.writeFailed }
        let bytes = try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        guard bytes <= Self.maximumBytes else { throw BackgroundBakeError.tooLarge }
    }

    /// Appends each span to `track`. Boundaries come from the running total, so rounding never accumulates.
    private static func lay(_ spans: [BackgroundSpan], of source: AVAssetTrack, period: CMTime, total: CMTime,
                            into track: AVMutableCompositionTrack) async throws {
        let available = try await source.load(.timeRange)
        var cursor = CMTime.zero
        var elapsed = 0.0
        for (index, span) in spans.enumerated() {
            try Task.checkCancellation()
            elapsed += span.duration
            let end = index == spans.count - 1 ? total
                : CMTimeMinimum(CMTime(seconds: elapsed, preferredTimescale: timescale), total)
            let length = end - cursor
            guard length > .zero else { continue }
            let range: CMTimeRange
            if span.holds {
                range = instant(at: span.sourceStart, within: available)
            } else {
                let start = CMTime(seconds: span.sourceStart, preferredTimescale: timescale)
                range = CMTimeRange(start: start, duration: CMTimeMinimum(length, period - start))
            }
            guard range.duration > .zero else { continue }
            try track.insertTimeRange(range, of: source, at: cursor)
            if range.duration != length {
                track.scaleTimeRange(CMTimeRange(start: cursor, duration: range.duration), toDuration: length)
            }
            cursor = end
        }
        guard cursor == total else { throw BackgroundBakeError.writeFailed }
    }

    /// One tick of the source at `seconds`. Stretched over a hold it can only ever show the frame on screen then,
    /// whatever the source's frame rate (iOS has no way to ask where that frame starts).
    private static func instant(at seconds: Double, within available: CMTimeRange) -> CMTimeRange {
        let tick = CMTime(value: 1, timescale: timescale)
        // Half a millisecond in, so a position read exactly on a boundary is the frame that starts there.
        let time = CMTime(seconds: seconds + 0.0005, preferredTimescale: timescale)
        return CMTimeRange(start: CMTimeMaximum(available.start, CMTimeMinimum(time, available.end - tick)), duration: tick)
    }
}
