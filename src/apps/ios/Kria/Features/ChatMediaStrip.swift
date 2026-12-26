import SwiftUI

/// Exact uploaded-footage count for the unboxed chat strip. The total is the ready items on the strip,
/// so a failed photo or upload never reads as a ready clip.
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

    static func caption(for items: [ChatMediaStripItem]) -> String {
        let ready = items.filter(\.countsAsReady)
        return caption(
            videoCount: ready.filter { $0.kind == .video }.count,
            photoCount: ready.filter { $0.kind == .photo }.count
        )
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
    enum Phase: Equatable {
        case ready
        case preparing
        case uploading(Double)
        case failed(String)

        /// A picked file that is not attached yet. No record means it is still being prepared. A record whose upload
        /// failed stays listed for Retry, so having one does not mean the file is on its way (KRI-1916).
        static func upload(_ record: UploadRecoveryRecord?, progress: Double?) -> Phase {
            guard let record else { return .preparing }
            return record.uploadFailed == true ? .failed(String(localized: "Upload failed")) : .uploading(progress ?? 0)
        }
    }

    let id: String
    let kind: Kind
    let durationS: Double?
    let accessibilityID: String
    let thumbnail: AnyView
    var phase: Phase = .ready
    var remove: (() -> Void)? = nil
    var retry: (() -> Void)? = nil

    var countsAsReady: Bool {
        if case .failed = phase { return false }
        return true
    }
}

/// Unboxed horizontal footage strip: a right-aligned count, 44×58 thumbnails, and a dashed + tile.
struct ChatMediaStrip: View {
    let items: [ChatMediaStripItem]
    var showsAdd = true
    var add: (() -> Void)? = nil

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            Text(ChatMediaCountCopy.caption(for: items))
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
        .accessibilityIdentifier("media-strip")
    }
}

private struct ChatMediaThumb: View {
    let item: ChatMediaStripItem
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    var body: some View {
        Group {
            if case .failed = item.phase, let retry = item.retry {
                Button(action: retry) { tile.accessibilityHidden(true) }
                    .buttonStyle(KriaControlPressStyle())
                    .accessibilityLabel(accessibilityLabel)
                    .accessibilityHint(String(localized: "Retry"))
                    .accessibilityIdentifier("media-strip-retry-\(item.id)")
            } else {
                tile
            }
        }
        .contextMenu {
            if let remove = item.remove {
                Button(String(localized: "Remove"), role: .destructive, action: remove)
            }
        }
        .accessibilityActions {
            if let retry = item.retry, case .failed = item.phase {
                Button(String(localized: "Retry"), action: retry)
            }
            if let remove = item.remove {
                Button(String(localized: "Remove"), action: remove)
            }
        }
    }

    private var tile: some View {
        ZStack {
            KriaColor.fill
            item.thumbnail
            statusOverlay
            if item.kind == .video, case .ready = item.phase {
                VStack {
                    Spacer(minLength: 0)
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
        }
        .frame(width: ChatMediaStripLayout.thumbWidth, height: ChatMediaStripLayout.thumbHeight)
        .clipped()
        .clipShape(RoundedRectangle(cornerRadius: ChatMediaStripLayout.cornerRadius, style: .continuous))
        .frame(minWidth: ChatMediaStripLayout.plusHit, minHeight: ChatMediaStripLayout.plusHit)
        .contentShape(RoundedRectangle(cornerRadius: ChatMediaStripLayout.cornerRadius, style: .continuous))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityLabel)
        .accessibilityIdentifier(item.accessibilityID)
    }

    @ViewBuilder private var statusOverlay: some View {
        switch item.phase {
        case .ready:
            EmptyView()
        case .preparing, .uploading:
            KriaColor.ink.opacity(KriaTransparency.isReduced(reduceTransparency) ? 0.45 : 0.38)
            KriaActivity(size: 16)
        case .failed:
            KriaColor.ink.opacity(KriaTransparency.isReduced(reduceTransparency) ? 0.72 : 0.55)
            Image(systemName: "arrow.clockwise")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(KriaColor.paper)
        }
    }

    private var accessibilityLabel: String {
        let kind = item.kind == .video ? String(localized: "Video") : String(localized: "Photo")
        switch item.phase {
        case .ready:
            return kind
        case .preparing:
            return "\(kind), \(String(localized: "Preparing…"))"
        case .uploading:
            return "\(kind), \(String(localized: "Uploading"))"
        case .failed(let caption):
            return "\(kind), \(caption)"
        }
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
        .accessibilityIdentifier("media-strip-add")
    }
}
