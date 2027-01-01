import AVFoundation
import SwiftUI

/// One picture out of a file: a moment of a video, or a photo.
struct FramePoint: Hashable, Sendable {
    let url: URL
    let time: Double

    func image(maxPixel: CGFloat) async -> UIImage? {
        if NativeDownloadedMedia.isStillImage(url) { return KriaCropFrameLoader.photo(at: url, maxPixel: maxPixel) }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: maxPixel, height: maxPixel)
        // Close to the cut and not across it: a key frame can be seconds away.
        generator.requestedTimeToleranceBefore = CMTime(value: 1, timescale: 5)
        generator.requestedTimeToleranceAfter = .zero
        let at = CMTime(seconds: max(0, time), preferredTimescale: 600)
        if let frame = try? await generator.image(at: at).image { return UIImage(cgImage: frame) }
        // The last frame of a file has nothing after it.
        return await KriaCropFrameLoader.videoFrame(at: url, time: time, maxPixel: maxPixel)
    }
}

/// The picture a view has, and the point it is of. A view that moves to another point never shows the picture of the one
/// before while the new one is read.
@MainActor @Observable final class FramePicture {
    private var loaded: (point: FramePoint, image: UIImage)?

    func image(of point: FramePoint?) -> UIImage? { loaded.flatMap { $0.point == point ? $0.image : nil } }

    /// An answer that comes after the view went on is dropped with its task.
    func load(_ point: FramePoint?, read: @MainActor (FramePoint) async -> UIImage?) async {
        guard let point else { return loaded = nil }
        guard loaded?.point != point else { return }
        let image = await read(point)
        guard !Task.isCancelled else { return }
        loaded = image.map { (point, $0) }
    }
}

/// The picture at `point`, filling its frame. Grey while it is read and when it cannot be.
struct FrameStill: View {
    let point: FramePoint?
    @State private var picture = FramePicture()

    var body: some View {
        KriaColor.softZinc
            .overlay { if let image = picture.image(of: point) { Image(uiImage: image).resizable().scaledToFill() } }
            .clipped()
            .accessibilityHidden(true)
            .task(id: point) { await picture.load(point) { await $0.image(maxPixel: 480) } }
    }
}

/// The two sides of a cut: the last picture before it and the first one after it.
struct CutSides: Equatable {
    var before: FramePoint?
    var after: FramePoint?
}

/// A normal cut as a picture: one half of each shot (Figma screen 17).
struct CutSidesStill: View {
    let sides: CutSides

    var body: some View {
        HStack(spacing: 1) {
            FrameStill(point: sides.before)
            FrameStill(point: sides.after)
        }
        .background(KriaColor.paper)
    }
}

/// A picture to pick, with its name under it. The picked one has a blue edge.
struct PictureTile<Picture: View>: View {
    let title: String
    var note: String? = nil
    let width: CGFloat
    let height: CGFloat
    let radius: CGFloat
    var isSelected = false
    var isBusy = false
    @ViewBuilder let picture: () -> Picture
    @Environment(\.dynamicTypeSize) private var typeSize

    /// Large text needs room for a whole word.
    private var fullWidth: CGFloat { typeSize.isAccessibilitySize ? max(width * 2, 220) : width }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            picture()
                .opacity(isBusy ? 0.5 : 1)
                .overlay { if isBusy { KriaActivity(size: 18) } }
                .frame(width: fullWidth, height: height)
                .visualPicture(radius: radius)
                .overlay {
                    if isSelected { RoundedRectangle(cornerRadius: radius, style: .continuous).strokeBorder(KriaColor.sky, lineWidth: 3) }
                }
            VStack(alignment: .leading, spacing: 2) {
                Text(title).kriaType(.label).foregroundStyle(KriaColor.ink).lineLimit(3)
                if let note { Text(note).kriaType(.caption).foregroundStyle(KriaColor.mutedInk) }
            }
            .multilineTextAlignment(.leading)
            .frame(width: fullWidth, alignment: .leading)
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityValue(isBusy ? String(localized: "Making") : "")
    }
}
