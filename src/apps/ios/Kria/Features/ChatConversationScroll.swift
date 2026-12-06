import SwiftUI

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
/// One scroll-target layout holds `leading`, the lazy history (as one target) and each newest row, as the single
/// lazy stack held every row before. With the history and the newest rows as two target layouts, and the video
/// type row alone in the history, the full UI regression showed the chat pulled back to its top under a card waiting
/// at the end (taps on the card landed on the composer), and a reader moved by that row's height when it went away.
struct ChatConversationScroll<Leading: View, Content: View, Latest: View>: View {
    let isLoaded: Bool
    let updateToken: String
    let scrollRequest: Int
    var questionJump: ChatQuestionJump? = nil
    var dismissKeyboard: () -> Void = {}
    /// `content` draws at least one row. When it draws none the lazy stack is left out, so there is no extra row gap.
    let hasOlderRows: Bool
    let drawsLatest: Bool
    /// Drawn above the history, in the same scroll-target layout as the newest rows (the video type row).
    @ViewBuilder let leading: () -> Leading
    @ViewBuilder let content: () -> Content
    @ViewBuilder let latest: () -> Latest

    init(isLoaded: Bool, updateToken: String, scrollRequest: Int, questionJump: ChatQuestionJump? = nil,
         dismissKeyboard: @escaping () -> Void = {}, hasOlderRows: Bool,
         @ViewBuilder leading: @escaping () -> Leading, @ViewBuilder content: @escaping () -> Content,
         @ViewBuilder latest: @escaping () -> Latest) {
        self.isLoaded = isLoaded
        self.updateToken = updateToken
        self.scrollRequest = scrollRequest
        self.questionJump = questionJump
        self.dismissKeyboard = dismissKeyboard
        self.hasOlderRows = hasOlderRows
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
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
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
            guard followsLatest, !userIsScrolling else { return }
            let viewportChanged = old.inset != new.inset || old.viewport != new.viewport
            guard viewportChanged || (old.height != new.height && heightFollows.take()) else { return }
            scrollToEnd()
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
            withAnimation(reduceMotion ? nil : .smooth(duration: 0.35)) {
                scrollPosition.scrollTo(id: jump.messageID, anchor: .top)
            }
        }
        .kriaScrollEdgeFade()
        .overlay(alignment: .bottomTrailing) {
            ZStack {
                if !followsLatest {
                    Button {
                        followsLatest = true
                        scrollToEnd(animated: true)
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
            VStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                leading()
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                        content()
                    }
                }
                latest()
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
    }

    private struct ConversationUpdate: Equatable {
        let token: String
        let request: Int
    }

    /// Streaming auto-follow stays instant (it must not fight the reader); only the
    /// explicit "Latest" tap glides.
    private func scrollToEnd(animated: Bool = false) {
        Perf.event("chat.scrollToEnd")
        if animated && !reduceMotion {
            withAnimation(.smooth(duration: 0.35)) { scrollPosition.scrollTo(edge: .bottom) }
            return
        }
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) { scrollPosition.scrollTo(edge: .bottom) }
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
        self.hasOlderRows = true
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
    let token = UUID()
}

enum ChatConversationSpacing {
    /// Between two rows of the transcript.
    static let row: CGFloat = 20
    /// Between two files of one media strip. Each file is its own row, pulled up to this distance.
    static let mediaStrip: CGFloat = 8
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
