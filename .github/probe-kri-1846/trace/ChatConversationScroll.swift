import OSLog
import SwiftUI

/// The identity of the newest rows' block in the transcript.
private let newestRowsID = "chat-newest-rows"

/// Less room than this (pt, between the insets) cannot show one row of the transcript.
private let squeezedViewport: CGFloat = 120

/// KRI-1846: one line per blank stretch of the transcript, in every build. Numbers and names only.
private let chatLayoutLog = Logger(subsystem: Perf.subsystem, category: "chat-layout")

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
/// row. The lazy stack stays the scroll view's own content, as before KRI-1780, so
/// the scroll view keeps a reader's row in place when a row above it changes (the video type row going away when a
/// reply arrives). Every layout that wrapped the lazy history in an outer stack moved that reader by the change's
/// height (80 pt) in the full UI regression, and two target layouts pulled the chat back to its top under a card
/// waiting at the end. Standalone repro of both: docs/reviews/kri-1780/repro (AppChat.swift).
///
/// KRI-1894: the lazy stack is no scroll-target layout. With one, iOS placed the chat by the stack's frame each time it
/// laid out lazy rows again: 16 pt to the side and past the end for a frame, about ten times per opened chat, even while the
/// position was a point. A tap that landed in one of those moments missed its button ("Open editor" did nothing).
/// So nothing here may need scroll targets: jumps to a row use the `ScrollViewReader`, and each row tells
/// `ChatVisibleRows` itself whether it is on screen (`chatTranscriptRow()`).
struct ChatConversationScroll<Leading: View, Content: View, Latest: View>: View {
    let isLoaded: Bool
    let updateToken: String
    let scrollRequest: Int
    var questionJump: ChatQuestionJump? = nil
    var dismissKeyboard: () -> Void = {}
    /// Names the layout log line; never changes how the transcript scrolls.
    var surface = ChatScrollSurface.main
    /// Hidden under the editor (the main chat stays alive behind it). Not watched for blank while covered.
    var isCovered = false
    /// The timeline rows: an empty chat is never blank. Also in the layout log.
    var rowCount = 0
    let drawsLatest: Bool
    /// Drawn above the history, as the lazy stack's first row (the video type row).
    @ViewBuilder let leading: () -> Leading
    @ViewBuilder let content: () -> Content
    @ViewBuilder let latest: () -> Latest

    init(isLoaded: Bool, updateToken: String, scrollRequest: Int, questionJump: ChatQuestionJump? = nil,
         dismissKeyboard: @escaping () -> Void = {}, surface: ChatScrollSurface = .main, isCovered: Bool = false, rowCount: Int = 0,
         @ViewBuilder leading: @escaping () -> Leading, @ViewBuilder content: @escaping () -> Content,
         @ViewBuilder latest: @escaping () -> Latest) {
        self.isLoaded = isLoaded
        self.updateToken = updateToken
        self.scrollRequest = scrollRequest
        self.questionJump = questionJump
        self.dismissKeyboard = dismissKeyboard
        self.surface = surface
        self.isCovered = isCovered
        self.rowCount = rowCount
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
    /// Bumped by each resize; the latest one pins the end on the next main-actor turn.
    @State private var resizesToPin = 0
    /// The end as last measured, and the end the scroll view went past (nil while it rests within the content).
    @State private var scrollEnd = ChatScrollEnd()
    /// KRI-1846: whether the transcript shows no row, and the timer that reports it.
    @State private var blankWatch = ChatBlankViewportWatch()
    @State private var visibleRows = ChatVisibleRows()
    @State private var paintProbe = ChatPaintProbe()
    @State private var rowPlaces = ChatRowPlaces()
    /// KRI-1846: the scroll view and its list were made anew because they painted no row. Once for each time the chat is
    /// opened.
    @State private var isRebuilt = false
    /// What the cards hold and has not been sent: a list made anew gives it back to them.
    @State private var cardDrafts = ChatCardDrafts()
    /// Until the new list has settled: its rows are not new to the creator (`chatRowsReturn`).
    @State private var rowsReturn = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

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
                .background { if drawsLatest { ChatPaintProbeAnchor(probe: paintProbe).accessibilityHidden(true) } }
        }
        .scrollPosition($scrollPosition)
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .onAppear { Perf.event("chat.scrollViewMade") }
        .id(isRebuilt)
        .opacity(isLoaded ? 1 : 0)
        .task(id: isLoaded) {
            watchBlank { $0.isLoaded = isLoaded }
            guard isLoaded else { return }
            heightFollows.refill()
            blankWatch.trigger = .load
            scrollToEnd(reason: "chat.end.load")
            checkPaintSoon()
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
        .onScrollPhaseChange { oldPhase, phase in
            let scrolling = phase == .tracking || phase == .interacting || phase == .decelerating
            // Not `.tracking`: a finger that only taps moves nothing.
            if phase == .interacting, oldPhase != .interacting { blankWatch.readerMoves += 1 }
            userIsScrolling = scrolling
            chatTrace("phase \(oldPhase) -> \(phase)")
            watchBlank { $0.userIsScrolling = scrolling }
            if phase == .idle {
                followsLatest = nearBottom
                heightFollows.refill()
                // An overshoot that landed while the scroll view was moving was skipped below; settle it now.
                returnToEnd(scrollEnd.overshot)
                checkPaintSoon()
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
            watchBlank { $0.contentHeight = new.height }
            guard followsLatest, !userIsScrolling else { return }
            let viewportChanged = old.inset != new.inset || old.viewport != new.viewport
            guard viewportChanged || (old.height != new.height && heightFollows.take()) else { return }
            blankWatch.trigger = viewportChanged ? .resize : .growth
            // KRI-1842, KRI-1846: a resize (keyboard, answering capsule, waiting bar, sheet height) pins the end on the
            // next main-actor turn, once the layout that resized the transcript is over, never inside it. Pinned inside
            // each of two layouts in a row, the scroll view and the lazy stack ended on different content heights
            // (2,353 and 1,960 pt in the editor sheet) and no row was drawn: the white chat.
            if viewportChanged {
                resizesToPin &+= 1
                return
            }
            // KRI-1886: this layout already measured the end, so go there as a point. The bottom edge would overshoot,
            // and setting it here, in the same layout as the overshoot correction below, can undo that correction
            // with nothing left to change the reported offset again (the editor chat test, #2844 probe attempt 1).
            scrollToEnd(to: new.end, reason: "chat.end.follow")
        }
        .task(id: resizesToPin) {
            guard resizesToPin > 0 else { return }
            await Task.yield()
            guard !Task.isCancelled, followsLatest, !userIsScrolling else { return }
            scrollToEnd(reason: "chat.end.resize")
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
            blankWatch.trigger = old.request != new.request ? .request : .update
            checkPaintSoon()
            if old.request != new.request {
                followsLatest = true
                blankWatch.readerWentToEnd()
                scrollToEnd(reason: "chat.end.request")
            } else if followsLatest && !userIsScrolling {
                scrollToEnd(reason: "chat.end.update")
            }
        }
        .onChange(of: questionJump) { _, jump in
            guard let jump else { return }
            blankWatch.trigger = .questionJump
            blankWatch.unseenJump = jump
            blankWatch.readerMoves += 1
            checkPaintSoon()
            go(to: jump, proxy)
        }
        .onScrollGeometryChange(for: ChatBlankViewportWatch.Layout.self) { geometry in
            .init(offset: geometry.contentOffset.y, viewport: geometry.containerSize.height,
                  topInset: geometry.contentInsets.top, bottomInset: geometry.contentInsets.bottom)
        } action: { old, layout in
            blankWatch.layout = layout
            #if DEBUG
            // KRI-1846: what the transcript measures as its room, for UI tests (only when it changes, not per scrolled frame).
            if old.viewport != layout.viewport || old.bottomInset != layout.bottomInset {
                PerfCounters.shared.set("chat.\(surface.rawValue).viewport", Int(layout.viewport.rounded()))
                PerfCounters.shared.set("chat.\(surface.rawValue).bottomInset", Int(layout.bottomInset.rounded()))
            }
            #endif
        }
        // KRI-1846: a row counts as on screen with any part of it drawn there (the newest rows' block can be several
        // screens tall). Only the transcripts with the newest rows' block are watched.
        .environment(\.chatVisibleRows, visibleRows)
        .environment(\.chatRowPlaces, rowPlaces)
        .environment(\.chatRowsReturn, rowsReturn)
        .environment(\.chatCardDrafts, cardDrafts)
        .onAppear {
            blankWatch.start()
            visibleRows.watch { count in
                #if DEBUG
                PerfCounters.shared.set("chat.visibleRows", count)
                #endif
                watchBlank { $0.visibleRows = count }
            }
        }
        .onChange(of: rowCount, initial: true) { _, count in
            watchBlank { $0.rowCount = count }
        }
        .onChange(of: isCovered, initial: true) { old, new in
            if old, !new {
                blankWatch.trigger = .editorReturn
                checkPaintSoon()
            }
            watchBlank { $0.isCovered = new }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in checkPaintSoon() }
        .onChange(of: isRebuilt) { blankWatch.settling = Task { @MainActor in await settleRebuiltList(proxy) } }
        .onDisappear {
            // The rows go just after their transcript (the editor's chat sheet closing): counted out one by one, they
            // would report a chat nobody sees any more as blank.
            visibleRows.stopWatching()
            blankWatch.stop()
        }
        .kriaScrollEdgeFade(length: ScrollEdgeFadeMetrics.ChatPaperScrim.height, paperBottomScrim: true) { covered in
            #if DEBUG
            PerfCounters.shared.increment("chat.\(surface.rawValue).coverMeasured")
            PerfCounters.shared.raise("chat.\(surface.rawValue).coverOverRows", to: Int(covered))
            #endif
            watchBlank { $0.coveredHeight = covered }
        }
        .overlay(alignment: .bottom) {
            ZStack {
                if !followsLatest {
                    Button {
                        followsLatest = true
                        blankWatch.readerWentToEnd()
                        // KRI-1886: glide to the measured end. An animated bottom edge overshoots and keeps going
                        // after the correction lands mid-glide, and then the position is no longer the edge, so it
                        // rests past the end (#2844 repeat probe, jump 1).
                        scrollToEnd(animated: true, to: scrollEnd.measured, reason: "chat.end.pill")
                    } label: {
                        Label("Latest", systemImage: "arrow.down")
                            .font(KriaFont.body(12).weight(.semibold))
                            .padding(.horizontal, 16)
                            .frame(minHeight: 44)
                            .foregroundStyle(KriaColor.ink)
                            .background { latestPillFill }
                            .overlay(Capsule().stroke(KriaColor.ink.opacity(0.08), lineWidth: 1))
                            .shadow(color: KriaColor.ink.opacity(0.08), radius: 8, x: 0, y: 4)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Jump to latest message")
                    .accessibilityIdentifier("chat-jump-to-latest")
                    .padding(.bottom, ScrollEdgeFadeMetrics.ChatPaperScrim.latestPillBottomPadding)
                    .transition(reduceMotion ? .opacity : .scale(scale: 0.85, anchor: .bottom).combined(with: .opacity))
                }
            }
            .animation(reduceMotion ? .easeOut(duration: 0.15) : .snappy(duration: 0.22), value: followsLatest)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Conversation history")
    }

    @ViewBuilder private var latestPillFill: some View {
        if KriaTransparency.isReduced(reduceTransparency) {
            Capsule().fill(KriaColor.paper)
        } else {
            Capsule().fill(.ultraThinMaterial)
            Capsule().fill(KriaColor.paper.opacity(0.88))
        }
    }

    @ViewBuilder private var transcript: some View {
        #if DEBUG
        if drawsLatest, ChatRowLossFixture.shared.losesRows(isRebuilt: isRebuilt) {
            ChatLostRows(height: max(400, blankWatch.state.contentHeight - 48), mode: ChatRowLossFixture.shared.mode)
        } else {
            rows
        }
        #else
        rows
        #endif
    }

    @ViewBuilder private var rows: some View {
        if drawsLatest {
            LazyVStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                leading()
                content()
                VStack(alignment: .leading, spacing: ChatConversationSpacing.row) { latest() }
                    .id(newestRowsID)
                    .chatTranscriptRow()
            }
        } else {
            LazyVStack(alignment: .leading, spacing: ChatConversationSpacing.row) {
                content()
            }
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

    /// Watching never changes SwiftUI state: a redraw started by the watch, at the moment the transcript shows no row,
    /// would run another layout of the very transcript it watches.
    private func watchBlank(_ change: (inout ChatBlankViewportWatch.State) -> Void) {
        guard drawsLatest, let arm = blankWatch.update(change) else { return }
        blankWatch.startTimer(arm: arm) { reportBlankViewport() } paints: { lookAtPaint() } rebuild: { rebuildList() }
    }

    /// The chat shows no row, or only faint ones: count it for UI tests and the bench, and leave one line a phone's diagnostics carry.
    private func reportBlankViewport() {
        Perf.event("chat.blankViewport")
        log("chat.blankViewport", record: "chat-blank-viewport")
    }

    private func log(_ name: String, record: String) {
        var fields = blankWatch.fields(surface: surface, followsLatest: followsLatest, budgetLeft: heightFollows.left)
        // Between two rows of a swipe, or under the editor, the probe's answer says nothing about the list.
        fields["painted"] = blankWatch.state.userIsScrolling || blankWatch.state.isCovered ? "unknown" : paintProbe.word
        let line = fields.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
        chatLayoutLog.error("\(name, privacy: .public) \(line, privacy: .public)")
        NativePreviewDiagnostics.record(record, fields: fields)
    }

    // MARK: The safety net (KRI-1846)
    //
    // Failure modes: docs/reviews/kri-1846-chat-safety-net.md.
    //
    // The new scroll view is the usual one, as when the chat is opened again. A layout with the newest rows outside the
    // lazy stack would draw them whatever that stack does, but in a long chat it lost the end after a send and moved
    // under the reader's swipes (`testTappingCreateInALongMixedChatKeepsTheRowsDrawn`).

    /// Asks UIKit shortly after a moment the white chat of TestFlight 2277 stayed white through, in case SwiftUI counts
    /// rows that are not painted.
    private func checkPaintSoon() {
        guard drawsLatest else { return }
        blankWatch.checkPaintSoon {
            guard blankWatch.state.isLoaded, blankWatch.state.rowCount > 0 else { return true }
            guard let paints = lookAtPaint() else { return false }
            // The first "painted" of this run of the app is what makes a later "nothing" believable.
            if !paints, ChatPaintProbe.hasSeenPaint, blankWatch.state.visibleRows > 0 { watchBlank { $0.paintsNothing = true } }
            return true
        }
    }

    /// Whether the chat is painted. nil when nobody can see it right now, or when it is moving.
    private func lookAtPaint() -> Bool? {
        guard !blankWatch.state.userIsScrolling, !blankWatch.state.isCovered else { return nil }
        let paints = paintProbe.paintsSomething()
        if paints == true {
            blankWatch.reader = .init(followsLatest: followsLatest, firstRow: rowPlaces.first)
            blankWatch.unseenJump = nil
            watchBlank { $0.paintsNothing = false }
        }
        return paints
    }

    /// The chat has rows and has painted none of them for more than a second: builds its list again.
    private func rebuildList() {
        Perf.event("chat.listRebuilt")
        log("chat.listRebuilt", record: "chat-list-rebuilt")
        heightFollows.refill()
        rowsReturn = true
        visibleRows.forgetAll()
        rowPlaces.forgetAll()
        cardDrafts.listIsBuiltAgain()
        isRebuilt = true
        watchBlank { $0.paintsNothing = false }
    }

    /// Puts the reader back where the chat was last painted, once the new list is laid out, and leaves a line that says
    /// whether it helped. Where the white chat was swiped to, or a jump it swallowed, says nothing about the reader.
    private func settleRebuiltList(_ proxy: ScrollViewProxy) async {
        await Task.yield()
        chatTrace("settle, userIsScrolling=\(userIsScrolling) jump=\(blankWatch.unseenJump?.messageID ?? "-")")
        if !userIsScrolling {
            followsLatest = blankWatch.reader.followsLatest || blankWatch.reader.firstRow == nil
            if let jump = blankWatch.unseenJump {
                // At once: nothing is on screen to scroll from, and an animation that still runs when the reader swipes
                // carries the chat back.
                go(to: jump, animated: false, proxy)
                // The new stack has measured none of its rows, so it can place the question by a wrong guess and rest
                // there.
                await bringBack(.init(id: jump.messageID, part: "", top: 0), proxy)
            } else if !followsLatest, let row = blankWatch.reader.firstRow {
                await bringBack(row, proxy)
            } else {
                scrollToEnd(reason: "chat.end.rebuilt")
            }
        }
        try? await Task.sleep(for: .seconds(1))
        rowsReturn = false
        guard !Task.isCancelled else { return }
        log("chat.listRebuiltResult", record: "chat-list-rebuilt-result")
    }

    /// Puts `row` back at the height it was, or as near as the chat's end allows. Not by the offset: the new lazy stack has
    /// measured few rows, and what it guesses for the others moved the same offset by a thousand points. It looks before
    /// each step whether the row is there: the first layout of the new scroll view knows no insets, and rows drawn on the
    /// way move the others.
    private func bringBack(_ row: ChatRowPlaces.Place, _ proxy: ScrollViewProxy) async {
        let moves = blankWatch.readerMoves
        var looksInPlace = 0
        var looksLeft = 12
        var search = RowSearch.byID
        while looksInPlace < 3, looksLeft > 0 {
            try? await Task.sleep(for: search.wait)
            chatTrace("look: search=\(search) moved=\(blankWatch.readerMoves != moves) userIsScrolling=\(userIsScrolling) offset=\(blankWatch.layout.offset) inset=\(blankWatch.layout.topInset) rowTop=\(rowPlaces.top(of: row).map { "\($0)" } ?? "-")")
            guard !Task.isCancelled, blankWatch.readerMoves == moves else { return }
            // A finger is down: a tap, or a swipe that is about to begin. On when it lifts, not left on some page on the way.
            if userIsScrolling { continue }
            // On the way up a page is no look (`RowSearch.pagesUp` counts them).
            if !search.isPaging { looksLeft -= 1 }
            // On the way the chat can come close to its end, which would make it follow.
            followsLatest = false
            let position = blankWatch.layout.offset + blankWatch.layout.topInset
            guard let top = rowPlaces.top(of: row) else {
                looksInPlace = 0
                search = drawRow(row, search, from: position, proxy)
                if search == .gone { break }
                continue
            }
            search = .found
            // With more room than before (the keyboard went) the old height can lie past the end.
            let goal = min(max(0, position + top - row.top), scrollEnd.measured?.y ?? .greatestFiniteMagnitude)
            if abs(goal - position) <= 0.5 {
                looksInPlace += 1
            } else {
                looksInPlace = 0
                scrollToEnd(to: CGPoint(x: 0, y: goal), reason: "chat.end.rebuiltReader")
            }
        }
        // As after a swipe that ends here.
        followsLatest = nearBottom
    }

    /// How a row the new list has not drawn is looked for. `scrollTo` is quick, but in a list that has measured so few rows
    /// iOS puts some of them at the chat's end instead: row 24 of 60 and row 39 of 100, each time, with rows 12 and 38 fine
    /// (iOS 26.5). So when it did not bring the row, the chat goes up from its end, page by page, until the row comes by.
    private enum RowSearch: Equatable {
        case byID, underTheRow, fromTheEnd, end, pagesUp(left: Int), byIDAgain, found, gone

        var isPaging: Bool { if case .pagesUp = self { true } else { false } }
        /// A page is drawn with the next frames. The other steps move the chat further, or are a last look at a row in place.
        var wait: Duration { .milliseconds(isPaging ? 50 : 150) }
    }

    /// The next step towards a row that is not drawn. Returns what to try after it.
    private func drawRow(_ row: ChatRowPlaces.Place, _ search: RowSearch, from position: CGFloat, _ proxy: ScrollViewProxy) -> RowSearch {
        switch search {
        case .byID:
            proxy.scrollTo(row.id, anchor: .top)
            return .underTheRow
        case .underTheRow:
            // The row begins with a message taller than the screen, and the part the reader was at comes after it.
            guard let bottom = rowPlaces.bottom(of: row.id) else { return drawRow(row, .fromTheEnd, from: position, proxy) }
            scrollToEnd(to: CGPoint(x: 0, y: max(0, position + bottom - row.top)), reason: "chat.end.rebuiltReader")
            return .fromTheEnd
        case .fromTheEnd, .found:
            // One of the newest rows is there already: their block is drawn whole, at the end.
            scrollToEnd(reason: "chat.end.rebuiltReader")
            return .end
        case .end:
            return drawRow(row, .pagesUp(left: 200), from: position, proxy)
        case .pagesUp(let left) where left > 0 && position > 0.5:
            let page = max(100, blankWatch.layout.viewport * 0.8)
            scrollToEnd(to: CGPoint(x: 0, y: max(0, position - page)), reason: "chat.end.rebuiltPage")
            return .pagesUp(left: left - 1)
        case .pagesUp:
            // Past it: a tall row that is measured on the way can push the rows by more than a page. The list has measured
            // more rows now, so its `scrollTo` has less to guess.
            proxy.scrollTo(row.id, anchor: .top)
            return .byIDAgain
        case .byIDAgain, .gone:
            // Not in the chat any more, or not to be found: the end, as when a chat is opened.
            scrollToEnd(reason: "chat.end.rebuiltReader")
            return .gone
        }
    }

    /// Streaming auto-follow stays instant (it must not fight the reader); only the
    /// explicit "Latest" tap glides.
    /// `end` is a point a layout just measured; without one the bottom edge stands in, and the watcher corrects it.
    /// `reason` names the caller in the Debug perf counters, next to whether it scrolled to the edge or to a point.
    private func scrollToEnd(animated: Bool = false, to end: CGPoint? = nil, reason: StaticString) {
        Perf.event("chat.scrollToEnd")
        Perf.event(reason)
        Perf.event(end == nil ? "chat.end.edge" : "chat.end.point")
        chatTrace("corrective scroll \(reason) to \(end.map { "\($0.y)" } ?? "the end")")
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

    private func go(to jump: ChatQuestionJump, animated: Bool = true, _ proxy: ScrollViewProxy) {
        followsLatest = false
        // A row the lazy stack has not drawn is placed by its guess of the rows above. Bring the question's row
        // in (through the newest rows' block when it is one of them), then, once it is drawn, put it at the top.
        proxy.scrollTo(jump.isNewest ? newestRowsID : jump.messageID, anchor: .top)
        chatTrace("jump, first scrollTo")
        Task { @MainActor in
            withAnimation(animated && !reduceMotion ? .smooth(duration: 0.35) : nil) { proxy.scrollTo(jump.messageID, anchor: .top) }
            chatTrace("jump, second scrollTo")
        }
    }

    /// Makes the clamped end the position while the chat follows the end (or the position is still the bottom edge
    /// `scrollToEnd()` set) and the reader is not scrolling. A rest past the end or off to the side is never right.
    /// KRI-1886: the position alone did not tell: the repeat probes (50677135997, 50683835927) caught the chat resting
    /// in the edge overshoot after a jump that had set a point, so the position was no longer the edge and the
    /// correction stood aside. The counters say which case each correction was, for the UI tests.
    private func returnToEnd(_ end: CGPoint?) {
        guard let end else { return }
        guard !userIsScrolling else { Perf.event("chat.overshoot.skip.scrolling"); return }
        if scrollPosition.edge == .bottom {
            Perf.event("chat.overshoot.fix.edge")
        } else if followsLatest {
            Perf.event(scrollPosition.point != nil ? "chat.overshoot.fix.point"
                       : scrollPosition.viewID != nil ? "chat.overshoot.fix.view" : "chat.overshoot.fix.other")
            if scrollPosition.isPositionedByUser { Perf.event("chat.overshoot.fix.byUser") }
        } else {
            Perf.event("chat.overshoot.skip.reading")
            return
        }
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

/// The transcript rows on screen, told by the rows themselves (KRI-1894: no scroll-target layout to ask).
/// Kept outside SwiftUI's state like `ChatBlankViewportWatch`: recording a row must not redraw the transcript.
@MainActor final class ChatVisibleRows {
    private var rows: Set<UUID> = []
    private var changed: ((Int) -> Void)?

    /// Told the count now, for rows drawn before the watch began, and at each change.
    func watch(_ changed: @escaping (Int) -> Void) {
        self.changed = changed
        changed(rows.count)
    }

    /// The rows still count, so a transcript that comes back is watched from what is on screen then.
    func stopWatching() { changed = nil }

    /// The list is made anew: a row the old one never let go of must not count for the new one.
    func forgetAll() {
        guard !rows.isEmpty else { return }
        rows = []
        changed?(0)
    }

    func set(_ row: UUID, visible: Bool) {
        guard visible ? rows.insert(row).inserted : rows.remove(row) != nil else { return }
        changed?(rows.count)
    }
}

extension EnvironmentValues {
    @Entry var chatVisibleRows: ChatVisibleRows?
    /// The rows appear because the chat's list was built again, not because they are new: none may take the keyboard.
    @Entry var chatRowsReturn = false
}

extension View {
    /// Marks one row of the transcript for the blank-chat watch. On screen means any part of it is drawn there (the
    /// newest rows' block can be several screens tall); a row the lazy stack lets go is off screen.
    func chatTranscriptRow() -> some View { modifier(ChatTranscriptRow()) }
}

private struct ChatTranscriptRow: ViewModifier {
    /// One drawing of a row, not the message: a message drawn anew can appear before its old drawing goes.
    @MainActor private final class Drawing {
        let id = UUID()
        var isVisible = false
    }

    @State private var drawing = Drawing()
    @Environment(\.chatVisibleRows) private var rows

    func body(content: Content) -> some View {
        content
            .onScrollVisibilityChange(threshold: 0.001) { visible in
                drawing.isVisible = visible
                rows?.set(drawing.id, visible: visible)
            }
            // iOS reports only changes. A row the lazy stack let go while it was on screen, and that comes back on
            // screen, is not reported again, so it counts as it was last reported until iOS says otherwise.
            .onAppear { rows?.set(drawing.id, visible: drawing.isVisible) }
            .onDisappear { rows?.set(drawing.id, visible: false) }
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

    var left: Int { remaining }
}

/// Which chat a transcript is, for the layout log only: it never changes how the transcript scrolls.
enum ChatScrollSurface: String {
    case main
    case editorSheet = "editor-sheet"
}

/// What last asked the transcript to move to its end, for the layout log.
enum ChatLayoutTrigger: String {
    case none
    case load
    /// The viewport changed: keyboard, answering capsule, waiting bar, device-render panel, sheet height.
    case resize
    /// The content grew while the reader follows the end (`HeightFollowBudget`).
    case growth
    /// The conversation changed (a reply, a card, a stage).
    case update
    /// The app asked for the end (a send).
    case request
    case questionJump = "question-jump"
    /// The chat showed again after the editor covered it.
    case editorReturn = "editor-return"
}

/// KRI-1846: decides when the transcript is blank: it has rows, and for 300 ms none can be read, while the reader is not
/// swiping it and nothing covers it. A row cannot be read when it is off screen, when the whole chat is still hidden
/// (`isLoaded` false: its rows are laid out, so they count as on screen), or when it lies under the paper behind the
/// composer (drawn at 14% strength, TestFlight 2273).
/// Each blank stretch (until a readable row is on screen again) is reported once.
///
/// A class outside SwiftUI's state, like `HeightFollowBudget`: it is fed from scroll callbacks that fire every frame of
/// a swipe, and redrawing the transcript for each would cost what the KRI-1239 loop cost. The view owns the clock: an
/// update that makes the chat look blank returns an arm, and the view asks again with that arm 300 ms later.
final class ChatBlankViewportWatch {
    static let threshold: Duration = .milliseconds(300)
    /// The paper may reach this far (pt) over the rows, about one line, before the chat counts as hidden.
    static let coverTolerance: CGFloat = 24
    /// While the chat looks blank UIKit is asked this often what is painted, and the list is built again after this many
    /// times nothing in a row: 1.3 s after its last row went. A list that is only slow catches up first, and one look is
    /// not enough, because it can come right after a main thread that was busy until then.
    static let paintLookInterval: Duration = .milliseconds(500)
    static let emptyLooksBeforeRebuild = 3
    /// How long the chat is left to settle before UIKit is asked what it paints.
    static let paintCheckDelay: Duration = .milliseconds(500)
    /// While UIKit cannot tell (a sheet is open, the chat moves) it is asked again this often, for two minutes.
    static let paintCheckRetry: Duration = .seconds(1)
    static let paintCheckRetries = 120
    /// A chat that stays blank with its new list is only looked at to see when that ends.
    static let paintLookIntervalAfterRebuild: Duration = .seconds(2)

    struct State: Equatable {
        var isLoaded = false
        /// The timeline's rows: the content height alone counts the transcript's padding in an empty chat.
        var rowCount = 0
        var contentHeight: CGFloat = 0
        var visibleRows = 0
        var userIsScrolling = false
        var isCovered = false
        /// How far (pt) the paper behind the composer reaches over the rows. 0 when it is where it belongs.
        var coveredHeight: CGFloat = 0
        /// UIKit found nothing painted where SwiftUI counts a row (`ChatPaintProbe`).
        var paintsNothing = false
    }

    struct Reader: Equatable {
        var followsLatest = true
        /// The first row on screen, and where.
        var firstRow: ChatRowPlaces.Place?
    }

    struct Layout: Equatable {
        var offset: CGFloat = 0
        var viewport: CGFloat = 0
        var topInset: CGFloat = 0
        var bottomInset: CGFloat = 0
    }

    private(set) var state = State()
    /// Bumped each time the transcript starts to look blank; a timer only reports for the arm it was started with.
    private(set) var arm = 0
    /// The running timer, held here rather than in SwiftUI state so starting it redraws nothing.
    private var timer: Task<Void, Never>?
    private var paintCheck: Task<Void, Never>?
    /// This blank stretch has its timer.
    private var isArmed = false
    /// The chat left the screen. What its rows and its paper still say on their way out starts nothing.
    private var isStopped = false
    private var reportedThisStretch = false
    /// One new list for each time the chat is opened, whether it helps or not.
    private(set) var hasRebuilt = false
    /// Where the reader was when the chat was last seen painted.
    var reader = Reader()
    /// A jump to a question that has not been followed by a painted chat yet.
    var unseenJump: ChatQuestionJump?
    /// How often the reader moved the chat: a swipe, "View question", "Latest" or a send. Tells the way back that it is late.
    var readerMoves = 0
    /// Settles the new list, and says a second after that whether it helped. A chat that was closed by then says nothing.
    var settling: Task<Void, Never>?
    var layout = Layout()
    var trigger = ChatLayoutTrigger.none

    var looksBlank: Bool {
        state.rowCount > 0 && state.contentHeight > 0 && !showsARow && !state.userIsScrolling && !state.isCovered
    }

    /// The chat is shown, a row is on screen and nothing pale lies over the transcript.
    private var showsARow: Bool { state.isLoaded && drawsARow && state.coveredHeight <= Self.coverTolerance }

    private var drawsARow: Bool { state.visibleRows > 0 && !state.paintsNothing }

    /// It is the list that shows nothing. A chat that is still hidden, or lies under the paper, is no better off with a
    /// new one.
    var listShowsNothing: Bool { state.isLoaded && !drawsARow }

    /// Applies a change. Returns the new arm when this change made the transcript start to look blank, nil otherwise.
    func update(_ change: (inout State) -> Void) -> Int? {
        change(&state)
        // A row on screen ends the stretch; a swipe or the editor covering it does not.
        if showsARow { reportedThisStretch = false }
        guard looksBlank else {
            isArmed = false
            return nil
        }
        guard !isArmed, !isStopped else { return nil }
        isArmed = true
        arm &+= 1
        return arm
    }

    /// Starts the timer for `arm` (replacing any earlier one); `report` runs if the stretch lasts the threshold. If it goes
    /// on, `paints` is asked what the creator sees (nil: cannot tell, ask again) and `rebuild` runs, once.
    @MainActor func startTimer(arm: Int, report: @escaping @MainActor () -> Void,
                               paints: @escaping @MainActor () -> Bool? = { nil }, rebuild: @escaping @MainActor () -> Void = {}) {
        timer?.cancel()
        timer = Task { @MainActor [weak self] in
            let start = ContinuousClock.now
            try? await Task.sleep(for: Self.threshold)
            guard let self, !Task.isCancelled else { return }
            // Asked before the report: one unlucky look at a chat that is painted by now is no blank chat.
            _ = paints()
            if self.shouldReport(arm: arm, elapsed: ContinuousClock.now - start) { report() }
            var emptyLooks = 0
            while !Task.isCancelled, arm == self.arm, self.looksBlank {
                emptyLooks = self.listShowsNothing && paints() == false ? emptyLooks + 1 : 0
                if emptyLooks == Self.emptyLooksBeforeRebuild, !self.hasRebuilt {
                    self.hasRebuilt = true
                    rebuild()
                }
                try? await Task.sleep(for: self.hasRebuilt ? Self.paintLookIntervalAfterRebuild : Self.paintLookInterval)
            }
        }
    }

    /// Runs `check` once the chat has been left alone for a moment, and again while it cannot tell (false); a later call
    /// replaces an earlier one.
    @MainActor func checkPaintSoon(_ check: @escaping @MainActor () -> Bool) {
        paintCheck?.cancel()
        paintCheck = Task { @MainActor in
            try? await Task.sleep(for: Self.paintCheckDelay)
            for _ in 0..<Self.paintCheckRetries {
                if Task.isCancelled || check() { return }
                try? await Task.sleep(for: Self.paintCheckRetry)
            }
        }
    }

    /// A send or "Latest": whatever the chat was last seen showing, its end is wanted now.
    func readerWentToEnd() {
        readerMoves += 1
        reader = Reader()
        unseenJump = nil
    }

    /// The chat is on screen (again): the next change that finds it blank starts a timer.
    func start() { isStopped = false }

    func stop() {
        timer?.cancel()
        timer = nil
        paintCheck?.cancel()
        paintCheck = nil
        settling?.cancel()
        settling = nil
        isArmed = false
        isStopped = true
        // What was timed until now is not what comes back.
        arm &+= 1
    }

    /// The timer started with `arm` ran for `elapsed`. True once per blank stretch, when it is still blank.
    func shouldReport(arm: Int, elapsed: Duration) -> Bool {
        guard arm == self.arm, looksBlank, elapsed >= Self.threshold, !reportedThisStretch else { return false }
        reportedThisStretch = true
        return true
    }

    /// The log line's fields: numbers and names, never chat text.
    func fields(surface: ChatScrollSurface, followsLatest: Bool, budgetLeft: Int) -> [String: String] {
        func points(_ value: CGFloat) -> String { String(Int(value.rounded())) }
        return ["surface": surface.rawValue, "trigger": trigger.rawValue, "height": points(state.contentHeight),
                "offset": points(layout.offset), "viewport": points(layout.viewport), "inset": points(layout.bottomInset),
                "follows": followsLatest ? "1" : "0", "budget": String(budgetLeft), "rows": String(state.rowCount),
                "visible": String(state.visibleRows), "covered": points(state.coveredHeight), "hidden": state.isLoaded ? "0" : "1"]
    }
}

@MainActor var chatTraceStart = ContinuousClock.now
@MainActor func chatTrace(_ what: String) {
    let t = ContinuousClock.now - chatTraceStart
    print("TRACE \(Int(Double(t.components.seconds) * 1000 + Double(t.components.attoseconds) / 1e15)) ms \(what)")
}
