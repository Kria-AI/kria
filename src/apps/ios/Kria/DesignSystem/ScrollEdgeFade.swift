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
    /// Height of the block floating over the bottom (the composer, including the
    /// home indicator). The chat fade sits above this. Other screens leave it unused.
    var insetBottom: CGFloat = 0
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
    /// `ownMargins`: the scroll view's own content margins. They are in `contentInsets`, but no floating bar sits there,
    /// so the bands are placed by the insets without them.
    init(visibleRect: CGRect, contentSize: CGSize, contentInsets: EdgeInsets, length: CGFloat,
         ownMargins: EdgeInsets = EdgeInsets()) {
        self.init(
            top: Self.strength(hidden: visibleRect.minY + contentInsets.top, length: length),
            bottom: Self.strength(
                hidden: contentSize.height + contentInsets.bottom - visibleRect.maxY,
                length: length
            )
        )
        insetTop = max(0, contentInsets.top - ownMargins.top)
        insetBottom = max(0, contentInsets.bottom - ownMargins.bottom)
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
    /// - Bottom: a thin `length` band at the screen edge. Pass `aboveBottomInset`
    ///   when a floating bar (the chat composer) covers that edge: the band then
    ///   sits on top of the bottom content inset, so `length` of fade stays visible
    ///   above the bar. Callers that omit it keep the band on the screen edge.
    ///   Pass `paperBottomScrim` on the chat transcript: the bottom edge is then a
    ///   24pt paper-white gradient (no `.regularMaterial`) that continues behind
    ///   the composer, scaled by how much content is hidden below. At rest nothing
    ///   is drawn. The top header fade is unchanged.
    ///
    /// A blurred edge appears only once content has scrolled past it; at rest,
    /// with nothing past an edge, nothing is drawn. Under Reduce Transparency the
    /// blur becomes a plain fade. Frames and hit testing are never changed.
    /// `ownMargins`: the scroll view's own `.contentMargins` for its content, left out of the floating-bar insets.
    func kriaScrollEdgeFade(length: CGFloat = 6, aboveBottomInset: Bool = false, paperBottomScrim: Bool = false,
                            ownMargins: EdgeInsets = EdgeInsets()) -> some View {
        modifier(KriaScrollEdgeFade(length: length, aboveBottomInset: aboveBottomInset, paperBottomScrim: paperBottomScrim,
                                    ownMargins: ownMargins))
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
            content.mask { mask.ignoresSafeArea() }
        } else {
            content
        }
    }
}

private struct KriaScrollEdgeFade: ViewModifier {
    /// Thickness of the band at an edge with no floating block (the bottom, or a
    /// top with no inset).
    let length: CGFloat
    /// Lift the bottom band by the bottom content inset. Off by default so a
    /// caller without a floating bar still fades the screen edge.
    var aboveBottomInset = false
    /// Chat transcript only: paper-white bottom scrim instead of `.regularMaterial`.
    var paperBottomScrim = false
    /// The scroll view's own content margins (`kriaScrollEdgeFade(ownMargins:)`).
    var ownMargins = EdgeInsets()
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
    /// Room the composer (or nothing) takes at the screen bottom. The fade is drawn
    /// in a full-screen overlay, so this lifts the band clear of that bar.
    private var bottomLift: CGFloat { aboveBottomInset ? metrics.insetBottom : 0 }

    func body(content: Content) -> some View {
        content
            .onScrollGeometryChange(for: ScrollEdgeFadeMetrics.self) { geometry in
                ScrollEdgeFadeMetrics(
                    visibleRect: geometry.visibleRect,
                    contentSize: geometry.contentSize,
                    contentInsets: geometry.contentInsets,
                    length: Self.rampLength,
                    ownMargins: ownMargins
                )
            } action: { _, newValue in
                metrics = newValue
            }
            // Both a mask and an overlay are laid out inside the safe-area-inset
            // region; the bands belong at the real frame edges (the screen edges).
            .modifier(ReducedFadeMask(active: reduced, mask: fadeMask))
            .overlay { edgeOverlay.ignoresSafeArea() }
    }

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
            // Covered by the composer. Left fully visible so the transcript is not
            // punched out if the inset and the bar differ by a point.
            if bottomLift > 0 { Rectangle().fill(.black).frame(height: bottomLift) }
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

    // MARK: Overlay (header blur + chat paper scrim, or material bands)

    @ViewBuilder
    private var edgeOverlay: some View {
        VStack(spacing: 0) {
            // A band exists only while content is actually past its edge: a live
            // backdrop blur over scrolling content is not free, even at opacity 0.
            if !reduced, metrics.top > 0 { blurEdge(strength: metrics.top, height: topHeight, atTop: true) }
            Spacer(minLength: 0)
            if paperBottomScrim {
                paperScrim
            } else if !reduced, metrics.bottom > 0 {
                blurEdge(strength: metrics.bottom, height: length, atTop: false)
            }
            if bottomLift > 0, !(paperBottomScrim && metrics.bottom > 0) {
                Color.clear.frame(height: bottomLift)
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    /// Paper-white scrim above the composer, continuing behind the floating pill
    /// to the screen bottom. Opacity follows `metrics.bottom`, so rest draws nothing.
    /// Reduce Transparency keeps this same plain paper fade (no material).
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
                if bottomLift > 0 {
                    KriaColor.paper.opacity(ScrollEdgeFadeMetrics.ChatPaperScrim.dockOpacity)
                        .frame(height: bottomLift)
                }
            }
            .opacity(metrics.bottom)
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
