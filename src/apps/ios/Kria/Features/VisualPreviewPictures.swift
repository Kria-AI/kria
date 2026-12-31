import SwiftUI

/// A shot with the change on it once that picture is drawn; until then, and without one, the shot as it is.
struct VisualPreviewStill: View {
    @ObservedObject var previews: VisualPreviews
    let id: String
    let known: String?
    let still: String?
    /// The words on a large picture. A thumbnail has none.
    var isLabelled = false
    /// The text-to-video clips have none.
    var orders = true

    var body: some View {
        ZStack {
            VisualStill(link: still)
            VisualPreviewLayer(previews: previews, id: id, known: known, orders: orders)
        }
        .overlay(alignment: .topTrailing) {
            if isLabelled, previews.isSeen(id) { VisualTag(text: String(localized: "Preview")).padding(10) }
        }
        .overlay(alignment: .bottom) { if isLabelled { VisualDrawingTag(previews: previews, id: id) } }
    }
}

/// Only the drawn picture, over whatever is behind it. It counts as seen when it is really there.
private struct VisualPreviewLayer: View {
    @ObservedObject var previews: VisualPreviews
    let id: String
    let known: String?
    var orders = true

    var body: some View {
        Color.clear
            .overlay {
                if let link = previews.link(id, known: known) { VisualStill(link: link, isQuiet: true) { previews.saw(id) } }
            }
            .task(id: "\(id)|\(orders && previews.isOffered && known == nil)") {
                if orders, known == nil { await previews.follow(id) }
            }
    }
}

struct VisualDrawingTag: View {
    @ObservedObject var previews: VisualPreviews
    let id: String

    var body: some View {
        if previews.isDrawing(id) {
            let text = String(localized: "Making preview…")
            // The editor's small video has no room for one line, and the largest text would cover it.
            ViewThatFits(in: .horizontal) {
                VisualTag(text: text, symbol: "sparkle", color: KriaColor.mutedInk).padding(12)
                VisualTag(text: text, color: KriaColor.mutedInk).multilineTextAlignment(.center).padding(6)
            }
            .dynamicTypeSize(...DynamicTypeSize.xxLarge)
        }
    }
}

/// Her shot on the left and the change on the right, with a handle between them (Figma screens 11 and 15).
struct VisualCompare: View {
    @ObservedObject var previews: VisualPreviews
    let id: String
    let known: String?
    let still: String?
    var orders = true
    /// Narrower than this, the two words would touch.
    private static let tagsSideBySide: CGFloat = 240
    /// How much of the width is her own shot.
    @State private var split = 0.5

    private var isSeen: Bool { previews.isSeen(id) }

    var body: some View {
        GeometryReader { geometry in
            let size = geometry.size
            let edge = isSeen ? size.width * split : 0
            ZStack(alignment: .topLeading) {
                VisualStill(link: still)
                VisualPreviewLayer(previews: previews, id: id, known: known, orders: orders)
                    .mask(alignment: .trailing) { Rectangle().frame(width: max(0, size.width - edge)) }
                if isSeen { handle(size, edge) }
                Group {
                    // Each word belongs to its side and goes with it.
                    if isSeen, size.width < Self.tagsSideBySide {
                        // The editor's small video: whole words, one at the top and one at the bottom, while their side is there.
                        VisualTag(text: String(localized: "Original")).fixedSize().padding(6)
                            .frame(width: size.width, height: size.height, alignment: .topLeading).opacity(split < 0.25 ? 0 : 1)
                        VisualTag(text: String(localized: "Preview")).fixedSize().padding(6)
                            .frame(width: size.width, height: size.height, alignment: .bottomTrailing).opacity(split > 0.75 ? 0 : 1)
                    } else {
                        VisualTag(text: String(localized: "Original")).fixedSize().padding(10)
                            .frame(width: isSeen ? edge : size.width, alignment: .leading).clipped()
                        if isSeen {
                            VisualTag(text: String(localized: "Preview")).fixedSize().padding(10)
                                .frame(width: max(0, size.width - edge), alignment: .trailing).clipped()
                                .frame(width: size.width, alignment: .trailing)
                        }
                    }
                }
                .allowsHitTesting(false)
            }
            .dynamicTypeSize(...DynamicTypeSize.xxLarge)
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .coordinateSpace(.named("visual-compare"))
        }
        .overlay(alignment: .bottom) { VisualDrawingTag(previews: previews, id: id) }
        .clipped()
        .contentShape(Rectangle())
        .excludesDrawerGestureWhen(isSeen)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(isSeen ? String(localized: "Original and preview") : String(localized: "Original"))
        .accessibilityValue(isSeen ? String(localized: "Preview: \((1 - split).formatted(.percent.precision(.fractionLength(0))))") : "")
        .accessibilityAdjustableAction { direction in
            guard isSeen else { return }
            split = min(1, max(0, split + (direction == .increment ? -0.25 : 0.25)))
        }
        .accessibilityIdentifier("visual-compare")
    }

    private func handle(_ size: CGSize, _ edge: CGFloat) -> some View {
        ZStack {
            Rectangle().fill(KriaColor.paper).frame(width: 3)
            HStack(spacing: 4) {
                Image(systemName: "chevron.left")
                Image(systemName: "chevron.right")
            }
            .font(.system(size: 12, weight: .bold)).foregroundStyle(KriaColor.ink)
            .frame(width: 40, height: 40)
            .background(KriaColor.paper, in: Circle())
            // The handle stays whole at both ends.
            .offset(x: min(max(edge, 20), size.width - 20) - edge)
        }
        .frame(width: 48, height: size.height)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 2, coordinateSpace: .named("visual-compare")).onChanged { drag in
            split = min(1, max(0, drag.location.x / max(size.width, 1)))
        })
        .position(x: edge, y: size.height / 2)
    }
}

/// The idea chosen in the shot's panel, over the editor's own picture (Figma screen 15).
struct VisualShotCompare: View {
    @ObservedObject var suggestions: VisualIdeasCoordinator
    @ObservedObject var previews: VisualPreviews

    var body: some View {
        if let idea = suggestions.compared {
            if previews.link(idea.id, known: idea.previewURL) != nil {
                // The panel's tile orders the picture.
                VisualCompare(previews: previews, id: idea.id, known: idea.previewURL, still: idea.stillURL, orders: false).id(idea.id)
            } else {
                VisualDrawingTag(previews: previews, id: idea.id).frame(maxHeight: .infinity, alignment: .bottom).allowsHitTesting(false)
            }
        }
    }
}
