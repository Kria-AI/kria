import AVFoundation
import CoreImage
import CoreVideo
import ImageIO
import UIKit

/// KRI-1764: the picture a Talk to Camera take's upload card shows when the creator filmed in front of a background: the
/// speaker, cut out with the camera preview's own matte (`LiveBackgroundCompositor`, `VisionPersonSegmenter`), over that
/// background. Such a take's card never shows a frame of the raw take: when this can't be drawn the card keeps its
/// placeholder (`BackgroundUploadCoordinator.enqueue(drawnPreview:)`). Only the card's picture changes: the raw take is
/// what uploads, and the edit composites it with the background as before.
enum TalkingTakeLook {
    /// What the picture is drawn from.
    struct Source: Equatable, Sendable {
        let take: URL
        let background: URL
        let kind: SpeakerBackgroundKind
    }

    /// 9:16 at the size every other upload thumbnail is made (`CreationMediaPreview.jpegData`, 320 on the long side).
    static let canvas = CGSize(width: 180, height: 320)
    /// A moment into the take first: its very first frame can be blank while the camera settles.
    static let frameTimes: [Double] = [0.5, 0, 1]

    /// Nil when the take was filmed with no background: its card keeps a frame of its own. A paused take is drawn over the
    /// take-length movie it was filmed with, once that was written. A background file that is gone still answers a source,
    /// so the card draws nothing rather than fall back to the raw frame.
    static func source(for take: TeleprompterTakeManifest, movie: URL, store: TeleprompterStore) -> Source? {
        guard let picked = take.speakerBackground else { return nil }
        if let pause = take.backgroundPause, pause.bake == .baked {
            let synced = store.backgroundFileURL(for: pause.output)
            if FileManager.default.fileExists(atPath: synced.path) { return Source(take: movie, background: synced, kind: pause.output.kind) }
        }
        return Source(take: movie, background: store.backgroundFileURL(for: picked), kind: picked.kind)
    }

    /// A JPEG of the speaker over the background, or nil when the take, the background or the speaker's mask can't be read.
    static func jpegData(_ source: Source, segmenter: PersonSegmenting = VisionPersonSegmenter()) async -> Data? {
        guard let taken = await takeFrame(source.take),
              let background = await backgroundImage(source, at: taken.seconds),
              let pixels = pixelBuffer(of: taken.frame),
              let mask = try? segmenter.mask(for: pixels),
              let picture = compose(frame: taken.frame, mask: mask, background: background) else { return nil }
        return UIImage(cgImage: picture).jpegData(compressionQuality: 0.85)
    }

    /// `frame` upright, its speaker `mask` as Vision answers it (rows top-down, stretched over the whole frame), both
    /// cover-fit with the background on the card's canvas. Unmirrored: the card shows the take as it was saved and as the
    /// edit plays it, not the selfie-mirrored camera preview.
    static func compose(frame: CGImage, mask: CVPixelBuffer, background: CGImage) -> CGImage? {
        let backdrop = LiveBackgroundCompositor.coverFit(CIImage(cgImage: background), into: canvas)
        let picture = LiveBackgroundCompositor.compose(frame: CIImage(cgImage: frame), mask: LiveBackgroundCompositor.maskImage(mask),
                                                       background: backdrop, canvas: canvas, mirrored: false)
        return LiveBackgroundCompositor.makeContext().createCGImage(picture, from: CGRect(origin: .zero, size: canvas))
    }

    private static func frameGenerator(_ url: URL) -> AVAssetImageGenerator {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        // Big enough for the matte: the segmenter scales the short side down to 384 itself.
        generator.maximumSize = CGSize(width: 960, height: 960)
        // Zero tolerance fails outright when no frame sits at exactly the requested time.
        generator.requestedTimeToleranceBefore = .positiveInfinity
        generator.requestedTimeToleranceAfter = .positiveInfinity
        return generator
    }

    private static func takeFrame(_ url: URL) async -> (frame: CGImage, seconds: Double)? {
        let generator = frameGenerator(url)
        for seconds in frameTimes {
            if let frame = try? await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 600)) {
                return (frame.image, frame.actualTime.seconds.isFinite ? frame.actualTime.seconds : seconds)
            }
        }
        return nil
    }

    /// A photo, or the video's frame at the take's moment: a picked video starts from its first frame when the recording
    /// does and loops (`LiveBackgroundProviding.restart`), and a take-length movie runs with the take.
    private static func backgroundImage(_ source: Source, at seconds: Double) async -> CGImage? {
        guard source.kind == .video else {
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: Int(max(canvas.width, canvas.height)) * 2,
            ]
            guard let image = CGImageSourceCreateWithURL(source.background as CFURL, nil) else { return nil }
            return CGImageSourceCreateThumbnailAtIndex(image, 0, options as CFDictionary)
        }
        let asset = AVURLAsset(url: source.background)
        let duration = (try? await asset.load(.duration).seconds) ?? 0
        let looped = duration.isFinite && duration > 0 ? seconds.truncatingRemainder(dividingBy: duration) : 0
        let generator = frameGenerator(source.background)
        for time in [looped, 0] {
            if let frame = try? await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)) { return frame.image }
        }
        return nil
    }

    /// The frame as the segmenter takes it, upright, rows top-down.
    private static func pixelBuffer(of image: CGImage) -> CVPixelBuffer? {
        var created: CVPixelBuffer?
        let attributes: [CFString: Any] = [kCVPixelBufferIOSurfacePropertiesKey: [:] as [CFString: Any],
                                           kCVPixelBufferCGBitmapContextCompatibilityKey: true]
        guard CVPixelBufferCreate(nil, image.width, image.height, kCVPixelFormatType_32BGRA, attributes as CFDictionary, &created) == kCVReturnSuccess,
              let buffer = created else { return nil }
        CVPixelBufferLockBaseAddress(buffer, [])
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        guard let context = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: image.width, height: image.height,
                                      bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(buffer),
                                      space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue) else { return nil }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        return buffer
    }
}
