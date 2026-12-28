import SwiftUI

/// How much content is hidden past the top and bottom of a vertical scroll
/// view, as a 0...1 fade strength. Pure so the edge cases (content that fits,
/// float residue, insets) are unit-tested without a view.
///
/// Strength ramps with the hidden distance (`hidden / length`), so the fade
/// eases in as content starts to pass an edge instead of popping, and an edge
/// at rest stays crisp (strength 0).
struct ScrollEdgeFadeMetrics: Equatable {
    var top: CGFloat = 0
    var bottom: CGFloat = 0
    /// Height of the block floating over the top of the scroll view (status bar +
    /// header, plus the Chat/Editor row when shown), from the top content inset.
    /// The scroll view's frame runs beneath it.
    var insetTop: CGFloat = 0
    /// Hidden distance below this is float residue (KRI-128), not content.
    static let hiddenFloor: CGFloat = 0.5
    /// Strengths are rounded to this step so the geometry action fires on real
    /// changes, not on every scrolled frame.
    static let step: CGFloat = 0.05

    /// Chat bottom path: a 24pt paper-white scrim above the composer, never a
    /// material band. Other scroll surfaces keep the thin material fade.
    enum ChatPaperScrim {
        static let height: CGFloat = 24
        static let midStop: CGFloat = 0.5
        static let startOpacity: CGFloat = 0
        static let midOpacity: CGFloat = 0.45
        static let endOpacity: CGFloat = 0.92
        /// Continues behind and below the floating composer pill.
        static let dockOpacity: CGFloat = 0.86
        /// Gap between the `Latest` pill and the top of the 24pt scrim.
        static let latestPillGap: CGFloat = 8
        static var latestPillBottomPadding: CGFloat { height + latestPillGap }
    }

    init(top: CGFloat = 0, bottom: CGFloat = 0) {
        self.top = top
        self.bottom = bottom
    }

    /// `visibleRect` is the whole scroll frame in content coordinates, INCLUDING
    /// the inset regions (`containerSize` excludes them, so it can't be used
    /// here). At rest its top edge is `-inset.top`, and the last position is
    /// where its bottom edge reaches `content + inset.bottom`.
    init(visibleRect: CGRect, contentSize: CGSize, contentInsets: EdgeInsets, length: CGFloat) {
        self.init(
            top: Self.strength(hidden: visibleRect.minY + contentInsets.top, length: length),
            bottom: Self.strength(
                hidden: contentSize.height + contentInsets.bottom - visibleRect.maxY,
                length: length
            )
        )
        insetTop = max(0, contentInsets.top)
    }

    static func strength(hidden: CGFloat, length: CGFloat) -> CGFloat {
        guard length > 0, hidden >= hiddenFloor else { return 0 }
        let raw = min(1, hidden / length)
        return (raw / step).rounded() * step
    }
}

extension View {
    /// Blurs what scrolls past the edges of a vertical scroll view instead of
    /// slicing it with a hard cut. Apply directly on the `ScrollView`, before any
    /// `.overlay`/`.background` that must stay unmasked.
    ///
    /// - Top: everything above the bottom of the block floating over the top of
    ///   the scroll view (its top content inset: status bar, header, and the
    ///   Chat/Editor row when it is shown) is blurred, so text passing under that
    ///   block is frosted. With no top inset it is a thin `length` band.
    /// - Bottom: a thin `length` band at the screen edge. Pass `paperBottomScrim`
    ///   on the chat transcript: the bottom edge is then a paper-white gradient,
    ///   `length` tall (no `.regularMaterial`), on top of the composer. It continues
    ///   behind the composer to the screen edge, scaled by how much content is
    ///   hidden below. At rest nothing is drawn. The top header fade is unchanged.
    ///
    /// A blurred edge appears only once content has scrolled past it; at rest,
    /// with nothing past an edge, nothing is drawn. Under Reduce Transparency the
    /// blur becomes a plain fade. Frames and hit testing are never changed.
    ///
    /// `onCoverOverRows` hears how far (pt) the solid paper behind the composer
    /// reaches above the composer's top edge, over the rows (KRI-1846). This layout
    /// keeps it at 0; it is measured so that a layout that does not is noticed.
    func kriaScrollEdgeFade(length: CGFloat = 6, paperBottomScrim: Bool = false,
                            onCoverOverRows: @escaping (CGFloat) -> Void = { _ in }) -> some View {
        modifier(KriaScrollEdgeFade(length: length, paperBottomScrim: paperBottomScrim, onCoverOverRows: onCoverOverRows))
    }
}

/// `.mask` forces the whole scroll view through an offscreen pass every frame, so it is
/// applied only for the Reduce Transparency fade; the blur path needs no mask.
private struct ReducedFadeMask<M: View>: ViewModifier {
    let active: Bool
    let mask: M

    @ViewBuilder
    func body(content: Content) -> some View {
        if active {
            content.mask { FullScreenBands { mask } }
        } else {
            content
        }
    }
}

/// Lays bands out over the whole screen, whatever floats over the scroll view.
///
/// KRI-1846: `.ignoresSafeArea()` directly on the stack of bands did not do that. A view is laid out in the room
/// between the floating blocks first, and grows into the safe area only as far as it still fits there. With the
/// keyboard up the bands' fixed heights (header, composer, keyboard) were taller than that room, so the stack ended
/// 160 to 222 pt above the screen's bottom edge and the paper behind the composer lay over the rows. A clear view has
/// no height of its own: it always grows to the full screen, and the bands are laid out in what it measures.
private struct FullScreenBands<Bands: View>: View {
    @ViewBuilder let bands: () -> Bands

    var body: some View {
        Color.clear.overlay { bands() }.ignoresSafeArea()
    }
}

private struct KriaScrollEdgeFade: ViewModifier {
    /// Thickness of the band at an edge with no floating block (the bottom, or a
    /// top with no inset).
    let length: CGFloat
    /// Chat transcript only: paper-white bottom scrim instead of `.regularMaterial`.
    var paperBottomScrim = false
    var onCoverOverRows: (CGFloat) -> Void = { _ in }
    @State private var metrics = ScrollEdgeFadeMetrics()
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    /// Hidden distance over which the effect eases on, so it doesn't pop the
    /// instant a point of content passes an edge.
    private static let rampLength: CGFloat = 24
    /// How much of a band's height eases out at its inner end, so a tall band
    /// doesn't end on a hard line.
    private static let easeLength: CGFloat = 10

    private var reduced: Bool { KriaTransparency.isReduced(reduceTransparency) }
    private var topHeight: CGFloat { max(metrics.insetTop, length) }

    func body(content: Content) -> some View {
        content
            .onScrollGeometryChange(for: ScrollEdgeFadeMetrics.self) { geometry in
                ScrollEdgeFadeMetrics(
                    visibleRect: geometry.visibleRect,
                    contentSize: geometry.contentSize,
                    contentInsets: geometry.contentInsets,
                    length: Self.rampLength
                )
            } action: { _, newValue in
                metrics = newValue
            }
            // Both a mask and an overlay are laid out inside the safe-area-inset
            // region; the bands belong at the real frame edges (the screen edges).
            .modifier(ReducedFadeMask(active: reduced, mask: fadeMask))
            .overlay { if !Self.probe || metrics.top > 0 || metrics.bottom > 0 { FullScreenBands { edgeOverlay }.allowsHitTesting(false).accessibilityHidden(true) } }
            // The paper scrim belongs to the composer's top edge, which is where that region ends.
            .overlay {
                if !Self.probe || paperBottomScrim {
                Color.clear
                    .overlay(alignment: .bottom) { if paperBottomScrim { paperScrim } }
                    .coordinateSpace(.named(Self.rows))
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
                }
            }
    }

    /// PROBE, not for merge: draw no clear view when there is nothing to fade.
    private static let probe = ProcessInfo.processInfo.environment["KRIA_FADE_PROBE"] == "leafless"

    /// The room between the floating blocks, where the rows are read.
    private static let rows = "kria-scroll-edge-fade-rows"

    // MARK: Reduce Transparency: plain fade

    private var fadeMask: some View {
        VStack(spacing: 0) {
            fadeEdge(strength: metrics.top, height: topHeight, atTop: true)
            Rectangle().fill(.black)
            // Chat paper scrim is an overlay, so the transcript stays fully drawn
            // at the bottom and the paper gradient does the fade.
            if !paperBottomScrim {
                fadeEdge(strength: metrics.bottom, height: length, atTop: false)
            }
        }
    }

    /// Transparent at the frame edge, opaque at `height`; `strength` (0...1)
    /// scales it so an edge at rest is untouched.
    private func fadeEdge(strength: CGFloat, height: CGFloat, atTop: Bool) -> some View {
        Rectangle()
            .fill(LinearGradient(
                colors: [.black.opacity(1 - strength), .black],
                startPoint: atTop ? .top : .bottom,
                endPoint: atTop ? .bottom : .top
            ))
            .frame(height: height)
    }

    // MARK: Overlay (header blur, and the material band at the bottom)

    @ViewBuilder
    private var edgeOverlay: some View {
        VStack(spacing: 0) {
            // A band exists only while content is actually past its edge: a live
            // backdrop blur over scrolling content is not free, even at opacity 0.
            if !reduced, metrics.top > 0 { blurEdge(strength: metrics.top, height: topHeight, atTop: true) }
            Spacer(minLength: 0)
            if !paperBottomScrim, !reduced, metrics.bottom > 0 { blurEdge(strength: metrics.bottom, height: length, atTop: false) }
        }
    }

    /// Paper-white scrim above the composer, continuing behind the floating pill
    /// to the screen bottom. Opacity follows `metrics.bottom`, so rest draws nothing.
    /// Reduce Transparency keeps this same plain paper fade (no material).
    ///
    /// Laid out against the composer's top edge, never sized from a reported inset: the scroll view reports insets of
    /// layouts that are not final, and the paper is opaque enough to hide the rows it lands on (KRI-1846).
    @ViewBuilder
    private var paperScrim: some View {
        if metrics.bottom > 0 {
            VStack(spacing: 0) {
                LinearGradient(
                    stops: [
                        .init(color: KriaColor.paper.opacity(ScrollEdgeFadeMetrics.ChatPaperScrim.startOpacity), location: 0),
                        .init(color: KriaColor.paper.opacity(ScrollEdgeFadeMetrics.ChatPaperScrim.midOpacity), location: ScrollEdgeFadeMetrics.ChatPaperScrim.midStop),
                        .init(color: KriaColor.paper.opacity(ScrollEdgeFadeMetrics.ChatPaperScrim.endOpacity), location: 1)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: length)
                // No height in the room; the paper grows down from here through the composer and the keyboard.
                Color.clear.frame(height: 0).background {
                    KriaColor.paper.opacity(ScrollEdgeFadeMetrics.ChatPaperScrim.dockOpacity)
                        .onGeometryChange(for: CGFloat?.self) { proxy in
                            proxy.bounds(of: .named(Self.rows)).map { max(0, $0.maxY.rounded()) }
                        } action: { covered in
                            if let covered { onCoverOverRows(covered) }
                        }
                        .ignoresSafeArea(edges: .bottom)
                }
            }
            .opacity(metrics.bottom)
            .onDisappear { onCoverOverRows(0) }
        }
    }

    /// A frosted band, at full strength for most of its height and easing out
    /// only over its inner end so a thin band still reads as a blur and a tall one
    /// doesn't end on a hard line. `strength` (0...1) scales it so an edge at rest
    /// is untouched.
    private func blurEdge(strength: CGFloat, height: CGFloat, atTop: Bool) -> some View {
        let ease = min(Self.easeLength, height * 0.4)
        let solid = height > 0 ? 1 - ease / height : 1
        return Rectangle()
            .fill(.regularMaterial)
            .mask(LinearGradient(
                stops: [
                    .init(color: .black, location: 0),
                    .init(color: .black, location: solid),
                    .init(color: .clear, location: 1)
                ],
                startPoint: atTop ? .top : .bottom,
                endPoint: atTop ? .bottom : .top
            ))
            .frame(height: height)
            .opacity(strength)
    }
}
