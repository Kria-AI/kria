import SwiftUI

/// The identity of the newest rows' block in the transcript.
private let newestRowsID = "chat-newest-rows"

/// Less room than this (pt, between the insets) cannot show one row of the transcript.
private let squeezedViewport: CGFloat = 120

/// Incoming replies follow the bottom only while the creator is reading there.
/// Text reveal changes opacity, not geometry, and never drives this scroll view.
///
/// Older rows (`content`) are lazy; the newest rows (`latest`) are drawn eagerly below them (KRI-1780). A lazy
/// stack guesses the height of every row it has not drawn from the rows it has, so one card taller than the screen
/// (the scene ideas at the largest text size) made it guess the short rows above at ~800 pt each. Mid-swipe, as
/// those rows left the drawn window, the guesses changed by ~2,500 pt above the card while the scroll offset stayed
/// put, so the card jumped back up and its last buttons could not be reached. Cards wait for an answer at the end
/// of the chat, so the newest rows are measured for real and never feed those guesses; older history stays lazy,
/// because building every row on each update is what froze long chats (KRI-1239).
///
/// The newest rows are one child of the lazy stack that holds the history: an eager stack, drawn and measured as one
/// row. The lazy stack stays the scroll view's own content and its only scroll-target layout, as before KRI-1780, so
/// the scroll view keeps a reader's row in place when a row above it changes (the video type row going away when a
/// reply arrives). Every layout that wrapped the lazy history in an outer stack moved that reader by the change's
/// height (80 pt) in the full UI regression, and two target layouts pulled the chat back to its top under a card
/// waiting at the end. Standalone repro of both: docs/reviews/kri-1780/repro (AppChat.swift).
struct ChatConversationScroll<Leading: View, Content: View, Latest: View>: View {
    let isLoaded: Bool
    let updateToken: String
    let scrollRequest: Int
    var questionJump: ChatQuestionJump? = nil
    var dismissKeyboard: () -> Void = {}
    /// KRI-1842: pin the end after a resize on the next main-actor turn, once the layout that resized it is over, not
    /// inside it. The editor's chat sheet, raised to full height by the app, lays the transcript out at two heights in
    /// turn while the keyboard comes up (274 and 366 pt on the iPhone 15 simulator). Pinned again inside each of those
    /// layouts, the scroll view and the lazy stack ended on different content heights (2,353 and 1,960 pt) and no row
    /// was drawn above the keyboard. The main chat keeps pinning inside the layout, so its end follows the keyboard.
    var pinsEndAfterResize = false
    let drawsLatest: Bool
    /// Drawn above the history, as the lazy stack's first row (the video type row).
    @ViewBuilder let leading: () -> Leading
    @ViewBuilder let content: () -> Content
    @ViewBuilder let latest: () -> Latest

    init(isLoaded: Bool, updateToken: String, scrollRequest: Int, questionJump: ChatQuestionJump? = nil,
         dismissKeyboard: @escaping () -> Void = {}, pinsEndAfterResize: Bool = false,
         @ViewBuilder leading: @escaping () -> Leading, @ViewBuilder content: @escaping () -> Content,
         @ViewBuilder latest: @escaping () -> Latest) {
        self.isLoaded = isLoaded
        self.updateToken = updateToken
        self.scrollRequest = scrollRequest
        self.questionJump = questionJump
        self.dismissKeyboard = dismissKeyboard
        self.pinsEndAfterResize = pinsEndAfterResize
        self.drawsLatest = true
        self.leading = leading
        self.content = content
        self.latest = latest
    }

    @State private var followsLatest = true
    @State private var userIsScrolling = false
    @State private var nearBottom = true
    /// The scroll view runs beneath the floating header and composer, so "the
    /// end" must respect its content insets. `scrollTo(edge: .bottom)` does;
    /// scrolling to an end marker anchored to the frame bottom left the last
    /// content under the composer.
    @State private var scrollPosition = ScrollPosition(edge: .bottom)
    /// How many more content-height changes may scroll to the end before the transcript itself changes again.
    @State private var heightFollows = HeightFollowBudget()
    /// Bumped by each resize that `pinsEndAfterResize` defers; the latest one pins the end.
    @State private var resizesToPin = 0
    /// The end as last measured, and the end the scroll view went past (nil while it rests within the content).
    @State private var scrollEnd = ChatScrollEnd()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ScrollViewReader { proxy in scroll(proxy) }
    }

    private func scroll(_ proxy: ScrollViewProxy) -> some View {
        ScrollView(showsIndicators: false) {
            transcript
                .frame(maxWidth: 620, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.top, 20)
                .padding(.bottom, 28)
                .frame(maxWidth: .infinity)
        }
        .scrollPosition($scrollPosition)
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .opacity(isLoaded ? 1 : 0)
        .task(id: isLoaded) {
            guard isLoaded else { return }
            heightFollows.refill()
            scrollToEnd()
        }
        .scrollDismissesKeyboard(.interactively)
        .simultaneousGesture(TapGesture().onEnded(dismissKeyboard))
        .onScrollGeometryChange(for: Bool.self) { geometry in
            // The visible rect includes the inset regions under the header and
            // composer, so add the bottom inset back to measure real distance.
            geometry.contentSize.height + geometry.contentInsets.bottom - geometry.visibleRect.maxY < 80
        } action: { _, value in
            nearBottom = value
            if userIsScrolling {
                followsLatest = value
            } else if value {
                // Content shrank (a card was replaced by a shorter stage) and the scroll view
                // clamped to its end, or a programmatic scroll landed there: the reader is at the
                // latest message, so follow again and drop the stale "Latest" pill.
                followsLatest = true
            }
        }
        .onScrollPhaseChange { _, phase in
            userIsScrolling = phase == .tracking || phase == .interacting || phase == .decelerating
            if phase == .idle {
                followsLatest = nearBottom
                heightFollows.refill()
                // An overshoot that landed while the scroll view was moving was skipped below; settle it now.
                returnToEnd(scrollEnd.overshot)
            }
        }
        .onScrollGeometryChange(for: BottomLayout.self) { geometry in
            BottomLayout(height: geometry.contentSize.height, inset: geometry.contentInsets.bottom,
                         viewport: geometry.containerSize.height)
        } action: { old, new in
            // KRI-1239: in a lazy stack, scrolling to the end measures other rows, which changes the height again.
            // On a long transcript (12-receipt replies) that loop did not settle: after "Make it without these" it
            // rebuilt every row 90+ times in a few seconds, or forever, and iOS killed the app (0x8BADF00D). New
            // content refills the budget; re-measuring alone cannot keep scrolling.
            // KRI-1842: laid out (insets known) with less room than a row, the lazy stack cannot settle: it guesses the
            // rows it cannot see from the one it can, and the pinned end moves with every guess. Counted for UI tests.
            if new.viewport < squeezedViewport, new.inset > 0 { Perf.event("chat.squeezedLayout") }
            guard followsLatest, !userIsScrolling else { return }
            let viewportChanged = old.inset != new.inset || old.viewport != new.viewport
            guard viewportChanged || (old.height != new.height && heightFollows.take()) else { return }
            if viewportChanged && pinsEndAfterResize {
                resizesToPin &+= 1
                return
            }
            // KRI-1886: this layout already measured the end, so go there as a point. The bottom edge would overshoot,
            // and setting it here, in the same layout as the overshoot correction below, can undo that correction
            // with nothing left to change the reported offset again (the editor chat test, #2844 probe attempt 1).
            scrollToEnd(to: new.end)
        }
        .task(id: resizesToPin) {
            guard resizesToPin > 0 else { return }
            await Task.yield()
            guard !Task.isCancelled, followsLatest, !userIsScrolling else { return }
            scrollToEnd()
        }
        .onScrollGeometryChange(for: EndPlacement.self) { geometry in
            EndPlacement(geometry)
        } action: { _, placement in
            // KRI-1886: `scrollTo(edge: .bottom)` places the edge by the lazy stack (the scroll-target layout), not
            // the content: it lands 16 pt to the side and past the end by the bottom inset less the 28 pt padding. The
            // scroll view clamps that a frame later but keeps the edge as its position, so a later redraw puts the
            // overshoot back and the chat rests there, shifted; a tap aimed a moment before misses ("Open editor" in
            // the editor chat UI test). Once it overshoots, the clamped end becomes the position, so a redraw keeps the
            // chat there. The placement carries the offset, so each new jump to the end is seen, even one that lands
            // where the last one did.
            scrollEnd.measured = placement.end
            scrollEnd.overshot = placement.overshootEnd
            returnToEnd(placement.overshootEnd)
        }
        .onChange(of: ConversationUpdate(token: updateToken, request: scrollRequest)) { old, new in
            // A lazy stack can replace a pending row with a tall reply before its estimated
            // height changes. Re-anchor once per update, including a simultaneous local send.
            heightFollows.refill()
            if old.request != new.request {
                followsLatest = true
                scrollToEnd()
            } else if followsLatest && !userIsScrolling {
                scrollToEnd()
            }
        }
        .onChange(of: questionJump) { _, jump in
            guard let jump else { return }
            followsLatest = false
            // The scroll position knows only the lazy stack's own rows, and places one it has not drawn by its guess
            // of the rows above. Bring the question's row in (through the newest rows' block when it is one of them),
            // then, once it is drawn, put it at the top.
            if jump.isNewest {
                proxy.scrollTo(newestRowsID, anchor: .top)
            } else {
                scrollPosition.scrollTo(id: jump.messageID, anchor: .top)
            }
            Task { @MainActor in
                withAnimation(reduceMotion ? nil : .smooth(duration: 0.35)) { proxy.scrollTo(jump.messageID, anchor: .top) }
            }
        }
        .kriaScrollEdgeFade(length: 56, aboveBottomInset: true)
        .overlay(alignment: .bottomTrailing) {
            ZStack {
                if !followsLatest {
                    Button {
                        followsLatest = true
                        // KRI-1886: glide to the measured end. An animated bottom edge overshoots and keeps going
                        // after the correction lands mid-glide, and then the position is no longer the edge, so it
                        // rests past the end (#2844 repeat probe, jump 1).
                        scrollToEnd(animated: true, to: scrollEnd.measured)
                    } label: {
                        Label("Latest", systemImage: "arrow.down")
                            .font(KriaFont.body(12).weight(.semibold))
                            .padding(.horizontal, 16)
                            .frame(minHeight: 44)
                            .foregroundStyle(KriaColor.ink)
                            .background(KriaColor.fill, in: Capsule())
                            .shadow(color: KriaColor.ink.opacity(0.12), radius: 8, y: 3)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Jump to latest message")
                    .accessibilityIdentifier("chat-jump-to-latest")
                    .padding(16)
                    .transition(reduceMotion ? .opacity : .scale(scale: 0.85, anchor: .bottomTrailing).combined(with: .opacity))
                }
            }
            .animation(reduceMotion ? .easeOut(duration: 0.15) : .snappy(duration: 0.22), value: followsLatest)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Conversation history")
    }

    @ViewBuilder private var transcript: some View {
        if drawsLatest {
            LazyVStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                leading()
                content()
                VStack(alignment: .leading, spacing: ChatConversationSpacing.row) { latest() }
                    .id(newestRowsID)
            }
            .scrollTargetLayout()
        } else {
            LazyVStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                content()
            }
            .scrollTargetLayout()
        }
    }

    private struct BottomLayout: Equatable {
        let height: CGFloat
        let inset: CGFloat
        let viewport: CGFloat

        /// The end as a scroll position: a position's point is measured from the content's top.
        var end: CGPoint { CGPoint(x: 0, y: max(0, height - viewport)) }
    }

    /// Where the scroll view rests, and the end it should rest at when it has gone past it.
    private struct EndPlacement: Equatable {
        let offset: CGPoint
        /// The end as a scroll position. A position's point is measured from the content's top; the offset is
        /// measured from under the top inset.
        let end: CGPoint
        let overshoots: Bool

        /// The end, when the offset is past it or off to the side.
        var overshootEnd: CGPoint? { overshoots ? end : nil }

        init(_ geometry: ScrollGeometry) {
            offset = geometry.contentOffset
            let endY = max(0, geometry.contentSize.height - geometry.containerSize.height)
            end = CGPoint(x: 0, y: endY)
            overshoots = offset.y > endY - geometry.contentInsets.top + 0.5 || abs(offset.x) > 0.5
        }
    }

    private struct ConversationUpdate: Equatable {
        let token: String
        let request: Int
    }

    /// Streaming auto-follow stays instant (it must not fight the reader); only the
    /// explicit "Latest" tap glides.
    /// `end` is a point a layout just measured; without one the bottom edge stands in, and the watcher corrects it.
    private func scrollToEnd(animated: Bool = false, to end: CGPoint? = nil) {
        Perf.event("chat.scrollToEnd")
        let move = {
            if let end { scrollPosition.scrollTo(point: end) } else { scrollPosition.scrollTo(edge: .bottom) }
        }
        if animated && !reduceMotion {
            withAnimation(.smooth(duration: 0.35)) { move() }
            return
        }
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) { move() }
    }

    /// Makes the clamped end the position, while the position is still the bottom edge `scrollToEnd()` set and the
    /// reader is not scrolling.
    private func returnToEnd(_ end: CGPoint?) {
        guard let end, scrollPosition.edge == .bottom, !userIsScrolling else { return }
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) { scrollPosition.scrollTo(point: end) }
    }
}

extension ChatConversationScroll where Leading == EmptyView, Latest == EmptyView {
    /// A transcript drawn wholly lazily, as before KRI-1780 (the slide post's AI chat).
    init(isLoaded: Bool, updateToken: String, scrollRequest: Int, questionJump: ChatQuestionJump? = nil,
         dismissKeyboard: @escaping () -> Void = {}, @ViewBuilder content: @escaping () -> Content) {
        self.isLoaded = isLoaded
        self.updateToken = updateToken
        self.scrollRequest = scrollRequest
        self.questionJump = questionJump
        self.dismissKeyboard = dismissKeyboard
        self.drawsLatest = false
        self.leading = { EmptyView() }
        self.content = content
        self.latest = { EmptyView() }
    }
}

/// Give the lazy stack one child with a known size in the view tree. Building a message
/// can parse attachments and resolve several questions, so wait until the row is needed.
struct ChatBubbleContent: View {
    let makeRow: () -> ChatMessageRow

    var body: some View {
        VStack(alignment: .leading, spacing: 0) { makeRow() }
    }
}

struct ChatQuestionJump: Equatable {
    let messageID: String
    /// The row is one of the newest rows, drawn inside their block rather than as a row of the lazy stack.
    let isNewest: Bool
    let token = UUID()
}

enum ChatConversationSpacing {
    /// Between two rows of the transcript.
    static let row: CGFloat = 20
    /// Between two files of one media strip. Each file is its own row, pulled up to this distance.
    static let mediaStrip: CGFloat = 8
}

/// Kept outside SwiftUI's state like `HeightFollowBudget`: recording it inside a geometry callback must not redraw.
final class ChatScrollEnd {
    var measured: CGPoint?
    var overshot: CGPoint?
}

/// A count kept outside SwiftUI's state on purpose: spending it inside a geometry callback must not redraw the
/// transcript (that redraw is what fed the loop it bounds).
final class HeightFollowBudget {
    /// Opening a long chat measured up to 6 rows into place in the KRI-1239 replay; a little headroom on top.
    static let limit = 10
    private var remaining = HeightFollowBudget.limit

    func take() -> Bool {
        guard remaining > 0 else { return false }
        remaining -= 1
        return true
    }

    func refill() { remaining = Self.limit }
}
