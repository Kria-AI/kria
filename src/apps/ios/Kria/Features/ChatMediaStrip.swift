import SwiftUI

/// Exact uploaded-footage count for the unboxed chat strip. The total is the items on the strip,
/// so a "4 clips ready" heading can never sit above five files.
enum ChatMediaCountCopy {
    static func caption(videoCount: Int, photoCount: Int) -> String {
        let total = videoCount + photoCount
        let clips = clipPhrase(total)
        var parts: [String] = []
        if videoCount > 0 { parts.append(videoPhrase(videoCount)) }
        if photoCount > 0 { parts.append(photoPhrase(photoCount)) }
        guard !parts.isEmpty else { return clips }
        return String(localized: "\(clips) · \(parts.joined(separator: ", "))")
    }

    static func clipPhrase(_ count: Int) -> String {
        count == 1 ? String(localized: "1 clip") : String(localized: "\(count) clips")
    }

    static func videoPhrase(_ count: Int) -> String {
        count == 1 ? String(localized: "1 video") : String(localized: "\(count) videos")
    }

    static func photoPhrase(_ count: Int) -> String {
        count == 1 ? String(localized: "1 photo") : String(localized: "\(count) photos")
    }

    /// Duration on a video thumbnail, or the word Video when the length is unknown.
    static func videoBadge(durationS: Double?) -> String {
        guard let durationS, durationS.isFinite, durationS > 0 else {
            return String(localized: "Video")
        }
        let total = Int(durationS.rounded())
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}

enum ChatMediaStripLayout {
    static let thumbWidth: CGFloat = 44
    static let thumbHeight: CGFloat = 58
    static let cornerRadius: CGFloat = 8
    static let gap: CGFloat = 6
    static let plusHit: CGFloat = 44
}

struct ChatMediaStripItem: Identifiable {
    enum Kind { case video, photo }

    let id: String
    let kind: Kind
    let durationS: Double?
    let accessibilityID: String
    let thumbnail: AnyView
    var remove: (() -> Void)? = nil
}

/// Unboxed horizontal footage strip: a right-aligned count, 44×58 thumbnails, and a dashed + tile.
struct ChatMediaStrip: View {
    let items: [ChatMediaStripItem]
    var showsAdd = true
    var add: (() -> Void)? = nil

    private var videoCount: Int { items.filter { $0.kind == .video }.count }
    private var photoCount: Int { items.filter { $0.kind == .photo }.count }

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            Text(ChatMediaCountCopy.caption(videoCount: videoCount, photoCount: photoCount))
                .kriaType(.caption)
                .foregroundStyle(KriaColor.mutedInk)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .accessibilityIdentifier("footage-ready-count")
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: ChatMediaStripLayout.gap) {
                    ForEach(items) { item in
                        ChatMediaThumb(item: item)
                    }
                    if showsAdd, let add {
                        ChatMediaAddTile(add: add)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("chat-media-strip")
    }
}

private struct ChatMediaThumb: View {
    let item: ChatMediaStripItem
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    var body: some View {
        ZStack(alignment: .bottom) {
            KriaColor.fill
            item.thumbnail
            if item.kind == .video {
                Text(ChatMediaCountCopy.videoBadge(durationS: item.durationS))
                    .font(KriaType.caption.font)
                    .foregroundStyle(KriaColor.paper)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                    .padding(.horizontal, 3)
                    .padding(.vertical, 1)
                    .background(
                        KriaColor.ink.opacity(KriaTransparency.isReduced(reduceTransparency) ? 1 : 0.62),
                        in: Capsule()
                    )
                    .padding(.bottom, 3)
            }
        }
            .frame(width: ChatMediaStripLayout.thumbWidth, height: ChatMediaStripLayout.thumbHeight)
            .clipped()
            .clipShape(RoundedRectangle(cornerRadius: ChatMediaStripLayout.cornerRadius, style: .continuous))
            .frame(width: ChatMediaStripLayout.thumbWidth, height: ChatMediaStripLayout.thumbHeight)
            .contentShape(RoundedRectangle(cornerRadius: ChatMediaStripLayout.cornerRadius, style: .continuous))
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(item.kind == .video ? String(localized: "Video") : String(localized: "Photo"))
            .accessibilityIdentifier(item.accessibilityID)
            .contextMenu {
                if let remove = item.remove {
                    Button(String(localized: "Remove"), role: .destructive, action: remove)
                }
            }
            .accessibilityAction(named: String(localized: "Remove")) { item.remove?() }
    }
}

private struct ChatMediaAddTile: View {
    let add: () -> Void

    var body: some View {
        Button(action: add) {
            Image(systemName: "plus")
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(KriaColor.ink)
                .frame(width: ChatMediaStripLayout.thumbWidth, height: ChatMediaStripLayout.thumbHeight)
                .overlay {
                    RoundedRectangle(cornerRadius: ChatMediaStripLayout.cornerRadius, style: .continuous)
                        .strokeBorder(KriaColor.ink.opacity(0.16), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                }
                .frame(minWidth: ChatMediaStripLayout.plusHit, minHeight: ChatMediaStripLayout.plusHit)
                .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityLabel(String(localized: "Add more clips"))
        .accessibilityIdentifier("chat-media-add")
    }
}
