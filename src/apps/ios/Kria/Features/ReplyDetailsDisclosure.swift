import SwiftUI

/// The rest of a long reply behind one tap: "Details · N", collapsed by default. Shares the thought row's
/// toggle (one line, chevron, 44 pt target, Expanded / Collapsed for VoiceOver). Inter only, soft fill, no strokes.
struct ReplyDetailsDisclosure<Content: View>: View {
    let count: Int
    let identifier: String
    @ViewBuilder let content: () -> Content
    @State private var isExpanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var title: String { String(localized: "Details · \(count)") }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                if reduceMotion { isExpanded.toggle() } else { withAnimation(.easeOut(duration: 0.2)) { isExpanded.toggle() } }
            } label: {
                HStack(spacing: 6) {
                    Text(title).lineLimit(1)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .rotationEffect(.degrees(isExpanded ? 90 : 0))
                }
                .font(KriaFont.body(13).weight(.semibold))
                .foregroundStyle(KriaColor.zinc)
                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier(identifier)
            .accessibilityLabel(title)
            .accessibilityValue(isExpanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
            .accessibilityHint(String(localized: "Shows what else this reply covers"))
            if isExpanded {
                VStack(alignment: .leading, spacing: 12) {
                    content()
                }
            }
        }
    }
}

/// One server block of a collapsed reply: a heading (when the server sent one) over its lines.
struct ReplyDetailSectionView: View {
    let section: ReplyDetailSection

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let title = section.title {
                Text(title)
                    .kriaType(.label)
                    .foregroundStyle(KriaColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(Array(section.lines.enumerated()), id: \.offset) { _, line in
                Text(line)
                    .font(KriaFont.body(13))
                    .foregroundStyle(KriaColor.zinc)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("reply-detail-\(section.kind)")
    }
}
