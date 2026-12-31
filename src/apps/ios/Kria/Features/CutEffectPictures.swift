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

/// The picture at `point`, filling its frame. Grey while it is read and when it cannot be.
struct FrameStill: View {
    let point: FramePoint?
    @State private var image: UIImage?

    var body: some View {
        KriaColor.softZinc
            .overlay { if let image { Image(uiImage: image).resizable().scaledToFill() } }
            .clipped()
            .accessibilityHidden(true)
            .task(id: point) {
                guard let point else { return image = nil }
                let next = await point.image(maxPixel: 480)
                if !Task.isCancelled { image = next }
            }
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
