import AVFoundation
import CoreVideo
import VideoToolbox

/// KRI-1951: which run of the system's media service is up. It can go away under a running app; everything that decodes
/// then fails until the system starts it again, and what was made with the old one stays dead. Process-wide and set on
/// the thread that posts the notification, so a reader's own queue sees it without waiting for the main thread.
final class MediaServices: @unchecked Sendable {
    static let shared = MediaServices()
    private let lock = NSLock()
    private var lost = false
    private var changes = 0

    private init() {
        let center = NotificationCenter.default
        for (name, isLost) in [(AVAudioSession.mediaServicesWereLostNotification, true),
                               (AVAudioSession.mediaServicesWereResetNotification, false)] {
            _ = center.addObserver(forName: name, object: nil, queue: nil) { [weak self] _ in
                self?.set(lost: isLost)
                if isLost { NativePreviewDiagnostics.record("media-services-lost") }
            }
        }
    }

    /// Nil while the service is away. Another number than before means it went away in between, even when it was back
    /// before anyone looked.
    var generation: Int? {
        lock.lock(); defer { lock.unlock() }
        return lost ? nil : changes
    }

    private func set(lost value: Bool) {
        lock.lock(); defer { lock.unlock() }
        lost = value
        changes += 1
    }
}

/// KRI-1788: composition frames read in order through the editor's compositor, for a drag's still cache.
///
/// `AVAssetImageGenerator` decodes from the key frame for every request, also for neighbouring frames and for a batch
/// of times: about 60 ms a frame for 1080p HEVC with one key frame a second on a Mac simulator, and throughput stays
/// near 20 frames a second however many generators run. A reader pays one pre-roll (about 100 ms) and then about
/// 5 ms a frame, so it can keep a drag's path rendered ahead of the finger.
final class ScrubFrameReader: @unchecked Sendable {
    private let asset: AVAsset
    private let tracks: [AVAssetTrack]
    private let composition: AVVideoComposition
    private let frameDuration: CMTime
    private let size: CGSize
    private let queue = DispatchQueue(label: "kria.scrub-frame-reader", qos: .userInitiated)
    private let lock = NSLock()
    private var generation = 0
    /// The media service this reader was made with. Once that one is gone, nothing here starts or arrives any more.
    private let mediaGeneration = MediaServices.shared.generation
    private(set) var assetReadersMadeForTesting = 0
    private var transfer: VTPixelTransferSession?

    /// Nil when the asset is not an in-memory composition (its tracks would need an asynchronous load).
    init?(asset: AVAsset, composition: AVVideoComposition, frameDuration: CMTime, maximumSize: CGSize) {
        guard let edit = asset as? AVComposition else { return nil }
        let tracks = edit.tracks(withMediaType: .video)
        guard !tracks.isEmpty else { return nil }
        self.asset = asset
        self.tracks = tracks
        self.composition = composition
        self.frameDuration = frameDuration
        let render = composition.renderSize
        let scale = min(1, maximumSize.width / max(1, render.width), maximumSize.height / max(1, render.height))
        size = CGSize(width: (render.width * scale).rounded(), height: (render.height * scale).rounded())
    }

    deinit {
        if let transfer { VTPixelTransferSessionInvalidate(transfer) }
    }

    /// Reads `frames` in ascending order and hands each to `deliver` on the main thread, in order. Returns when the
    /// range is read, the read fails, or it is cancelled (by `cancel()`, a newer read, or the calling task).
    func read(_ frames: Range<Int>, deliver: @escaping @MainActor (Int, CGImage) -> Void) async {
        let token = begin()
        await withTaskCancellationHandler {
            await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
                queue.async { [self] in
                    run(frames, token: token, deliver: deliver)
                    done.resume()
                }
            }
        } onCancel: {
            self.cancel()
        }
    }

    /// Stops the read in progress after the frame it is decoding, which is not delivered. The reader itself is only
    /// ever touched on its own queue: `cancelReading()` from another thread while `copyNextSampleBuffer()` runs
    /// crashes inside MediaToolbox.
    func cancel() {
        lock.lock(); defer { lock.unlock() }
        generation += 1
    }

    private func begin() -> Int {
        lock.lock(); defer { lock.unlock() }
        generation += 1
        return generation
    }

    private func isCurrent(_ token: Int) -> Bool {
        guard let mediaGeneration, MediaServices.shared.generation == mediaGeneration else { return false }
        lock.lock(); defer { lock.unlock() }
        return generation == token
    }

    private func run(_ frames: Range<Int>, token: Int, deliver: @escaping @MainActor (Int, CGImage) -> Void) {
        guard isCurrent(token), !frames.isEmpty,
              let reader = try? AVAssetReader(asset: asset) else { return }
        assetReadersMadeForTesting += 1
        reader.timeRange = CMTimeRange(start: CMTimeMultiply(frameDuration, multiplier: Int32(clamping: frames.lowerBound)),
                                       end: CMTimeMultiply(frameDuration, multiplier: Int32(clamping: frames.upperBound)))
        let output = AVAssetReaderVideoCompositionOutput(videoTracks: tracks,
            videoSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
        output.videoComposition = composition
        output.alwaysCopiesSampleData = false
        guard reader.canAdd(output), isCurrent(token) else { return }
        reader.add(output)
        defer { if reader.status == .reading { reader.cancelReading() } }
        // KRI-1951: a reader that already failed throws an Objective-C exception from `startReading()`, and one the media
        // service empties while it starts reads a null pointer inside AVFCore. Neither can be caught here, so none is
        // made or started from the moment the service is reported gone (`isCurrent`).
        guard isCurrent(token), reader.status == .unknown, reader.startReading() else { return }
        let step = frameDuration.seconds
        while isCurrent(token), let sample = output.copyNextSampleBuffer() {
            guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
            let index = Int((CMSampleBufferGetPresentationTimeStamp(sample).seconds / step + 1e-3).rounded(.down))
            guard frames.contains(index), let image = scaled(pixels), isCurrent(token) else { continue }
            DispatchQueue.main.async { [self] in
                // The service may have gone away while the frame waited for the main thread.
                guard isCurrent(token) else { return }
                MainActor.assumeIsolated { deliver(index, image) }
            }
        }
    }

    /// The composition renders at full size; the drag shows a smaller copy.
    private func scaled(_ source: CVPixelBuffer) -> CGImage? {
        var target: CVPixelBuffer?
        let attributes = [kCVPixelBufferIOSurfacePropertiesKey as String: [String: Any]()] as CFDictionary
        guard CVPixelBufferCreate(nil, Int(size.width), Int(size.height), kCVPixelFormatType_32BGRA, attributes, &target)
                == kCVReturnSuccess, let target else { return nil }
        if transfer == nil {
            var session: VTPixelTransferSession?
            VTPixelTransferSessionCreate(allocator: nil, pixelTransferSessionOut: &session)
            transfer = session
        }
        guard let transfer, VTPixelTransferSessionTransferImage(transfer, from: source, to: target) == noErr else { return nil }
        var image: CGImage?
        VTCreateCGImageFromCVPixelBuffer(target, options: nil, imageOut: &image)
        return image
    }
}
