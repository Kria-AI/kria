import XCTest
@testable import Kria

/// KRI-1846 (FM10): the chat transcript says when it is blank, so the next white chat on a phone names its own cause.
///
/// Ways the decision could be wrong, written before it was:
/// 1. It stays silent on a blank chat: loaded, with content, no row on screen for 300 ms.
/// 2. It reports a glance: a moment with no row (a fast swipe, a row swap) shorter than 300 ms.
/// 3. It reports a chat that is still opening (not loaded, no rows yet) or has nothing in it (only the transcript's
///    padding).
/// 4. It reports while a row is on screen.
/// 5. It reports while the reader is swiping (rows leave and come back), or never again once the swipe ends blank.
/// 6. It reports one blank stretch over and over (every geometry callback, every re-armed timer).
/// 7. A timer armed for an earlier blank stretch reports a later one, or one that already ended.
/// 8. It reports while the chat is hidden under the editor (nobody can see it).
/// 9. The log fields carry anything but numbers and names (no chat text).
/// 10. Its timer redraws the transcript it watches (it lives in the watch, not in SwiftUI state), or fires for a stretch
///     a row already ended.
/// 11. It counts rows that lie under the paper behind the composer (14% strength, TestFlight 2273) as on screen and stays
///     silent; or reports the paper where it belongs, or a brush of a few points over the last row.
/// 12. It stays silent on a chat that has its rows but is still hidden (the rows are laid out, so they count as on
///     screen, and nobody sees them), or a hidden stretch never ends for it once the chat shows.
/// 13. It keeps watching a chat that was closed (a row or the paper reports once more after the transcript went), or no
///     longer watches one that comes back as blank as it went.
/// 14. It reports a chat that UIKit has painted in the meantime (`paintsNothing` was one unlucky look).
final class ChatBlankViewportTests: XCTestCase {
    private let past = ChatBlankViewportWatch.threshold
    private let glance = Duration.milliseconds(120)

    /// A loaded chat with content and nothing on screen, armed.
    private func blankWatch() -> (ChatBlankViewportWatch, Int) {
        let watch = ChatBlankViewportWatch()
        XCTAssertNil(watch.update { $0.isLoaded = true; $0.rowCount = 105 })
        XCTAssertNil(watch.update { $0.visibleRows = 3 })
        let arm = watch.update { $0.contentHeight = 2_353 }
        XCTAssertNil(arm, "rows on screen: not blank")
        guard let arm = watch.update({ $0.visibleRows = 0 }) else {
            XCTFail("no row on screen in a loaded chat with content starts a blank stretch")
            return (watch, 0)
        }
        return (watch, arm)
    }

    func testABlankChatIsReportedOnceItHasLastedTheThreshold() {
        let (watch, arm) = blankWatch()
        XCTAssertTrue(watch.looksBlank)
        XCTAssertTrue(watch.shouldReport(arm: arm, elapsed: past))
    }

    func testAClosedChatIsWatchedAgainOnlyWhenItIsBack() {
        let (watch, arm) = blankWatch()
        watch.stop()
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past), "closed: nobody sees it")
        XCTAssertNil(watch.update { $0.coveredHeight = 200 }, "the paper going away last does not start a timer")
        XCTAssertNil(watch.update { $0.coveredHeight = 0 })
        watch.start()
        XCTAssertNotNil(watch.update { _ in }, "it came back as blank as it went")
        XCTAssertNil(watch.update { _ in }, "and is watched once")
    }

    @MainActor func testUIKitIsAskedBeforeTheReport() async throws {
        let watch = ChatBlankViewportWatch()
        _ = watch.update { $0.isLoaded = true; $0.rowCount = 7; $0.contentHeight = 900; $0.visibleRows = 3 }
        let arm = try XCTUnwrap(watch.update { $0.paintsNothing = true }, "a row that only counts as on screen is a blank chat")
        var reports = 0
        watch.startTimer(arm: arm) { reports += 1 } paints: { _ = watch.update { $0.paintsNothing = false }; return true }
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertEqual(reports, 0, "painted by then")
        XCTAssertFalse(watch.looksBlank)
    }

    func testAGlanceWithNoRowIsNotReported() {
        let (watch, arm) = blankWatch()
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: glance))
    }

    func testAChatThatIsStillOpeningOrEmptyIsNeverBlank() {
        let opening = ChatBlankViewportWatch()
        XCTAssertNil(opening.update { $0.contentHeight = 48 })
        XCTAssertFalse(opening.looksBlank, "not loaded yet, nothing to show")
        XCTAssertFalse(opening.shouldReport(arm: opening.arm, elapsed: past))

        let empty = ChatBlankViewportWatch()
        XCTAssertNil(empty.update { $0.isLoaded = true })
        XCTAssertFalse(empty.looksBlank, "no content height: an empty chat")
        // A new chat with no row yet still has the transcript's padding as content.
        XCTAssertNil(empty.update { $0.contentHeight = 48 })
        XCTAssertFalse(empty.looksBlank, "no row: an empty chat, not a blank one")
        XCTAssertFalse(empty.shouldReport(arm: empty.arm, elapsed: past))
    }

    func testAChatThatHasItsRowsButIsStillHiddenIsReportedUntilItShows() {
        let watch = ChatBlankViewportWatch()
        XCTAssertNil(watch.update { $0.contentHeight = 900 })
        XCTAssertNil(watch.update { $0.visibleRows = 3 })
        guard let arm = watch.update({ $0.rowCount = 9 }) else { return XCTFail("rows nobody can see: armed") }
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: glance), "a chat that shows a moment later")
        XCTAssertTrue(watch.shouldReport(arm: arm, elapsed: past))
        XCTAssertEqual(watch.fields(surface: .main, followsLatest: true, budgetLeft: 7)["hidden"], "1")
        XCTAssertNil(watch.update { $0.isLoaded = true })
        XCTAssertFalse(watch.looksBlank)
        guard let next = watch.update({ $0.visibleRows = 0 }) else { return XCTFail("shown, then blank: a new stretch") }
        XCTAssertTrue(watch.shouldReport(arm: next, elapsed: past), "the hidden stretch ended when the chat showed")
    }

    func testARowOnScreenEndsTheBlankStretch() {
        let (watch, arm) = blankWatch()
        XCTAssertNil(watch.update { $0.visibleRows = 1 })
        XCTAssertFalse(watch.looksBlank)
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past))
    }

    func testSwipingIsNeverBlankButABlankChatAfterTheSwipeIs() {
        let (watch, arm) = blankWatch()
        XCTAssertNil(watch.update { $0.userIsScrolling = true })
        XCTAssertFalse(watch.looksBlank)
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past), "mid-swipe")
        guard let after = watch.update({ $0.userIsScrolling = false }) else {
            return XCTFail("still blank when the swipe ends: a new stretch is armed")
        }
        XCTAssertTrue(watch.shouldReport(arm: after, elapsed: past))
    }

    func testRowsUnderTheCoverAreReported() {
        let watch = ChatBlankViewportWatch()
        XCTAssertNil(watch.update { $0.isLoaded = true; $0.rowCount = 118; $0.contentHeight = 9_449; $0.visibleRows = 5 })
        XCTAssertNil(watch.update { $0.coveredHeight = ChatBlankViewportWatch.coverTolerance }, "a brush over the last row")
        guard let arm = watch.update({ $0.coveredHeight = 222 }) else {
            return XCTFail("rows on screen but under the cover start a blank stretch")
        }
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: glance))
        XCTAssertTrue(watch.shouldReport(arm: arm, elapsed: past))
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past), "once per stretch")
        let fields = watch.fields(surface: .main, followsLatest: true, budgetLeft: 10)
        XCTAssertEqual(fields["covered"], "222", "the line says the rows were covered, not missing")
        XCTAssertEqual(fields["visible"], "5")
        // The cover back in place ends the stretch: the next one is reported again.
        XCTAssertNil(watch.update { $0.coveredHeight = 0 })
        XCTAssertFalse(watch.looksBlank)
        guard let next = watch.update({ $0.coveredHeight = 160 }) else { return XCTFail("a new stretch is armed") }
        XCTAssertTrue(watch.shouldReport(arm: next, elapsed: past))
    }

    func testOneBlankStretchIsReportedOnce() {
        let (watch, arm) = blankWatch()
        XCTAssertTrue(watch.shouldReport(arm: arm, elapsed: past))
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past * 3), "the same stretch again")
        // More layout while still blank (the content height keeps moving) does not start a new stretch.
        XCTAssertNil(watch.update { $0.contentHeight = 1_960 })
        // A swipe that leaves it blank is still the same stretch: nothing on screen came back in between.
        XCTAssertNil(watch.update { $0.userIsScrolling = true })
        if let rearmed = watch.update({ $0.userIsScrolling = false }) {
            XCTAssertFalse(watch.shouldReport(arm: rearmed, elapsed: past), "no row came back, so it is the same stretch")
        }
        // A row comes back, then the chat goes blank again: that is a new stretch, reported again.
        XCTAssertNil(watch.update { $0.visibleRows = 2 })
        guard let again = watch.update({ $0.visibleRows = 0 }) else { return XCTFail("a new blank stretch is armed") }
        XCTAssertTrue(watch.shouldReport(arm: again, elapsed: past))
    }

    func testAnEarlierTimerCannotReportALaterStretch() {
        let (watch, first) = blankWatch()
        XCTAssertNil(watch.update { $0.visibleRows = 1 })
        guard let second = watch.update({ $0.visibleRows = 0 }) else { return XCTFail("a new blank stretch is armed") }
        XCTAssertNotEqual(first, second)
        XCTAssertFalse(watch.shouldReport(arm: first, elapsed: past), "the first stretch ended when a row came back")
        XCTAssertTrue(watch.shouldReport(arm: second, elapsed: past))
    }

    func testAChatHiddenUnderTheEditorIsNotBlankUntilItShowsAgain() {
        let (watch, arm) = blankWatch()
        XCTAssertNil(watch.update { $0.isCovered = true })
        XCTAssertFalse(watch.looksBlank)
        XCTAssertFalse(watch.shouldReport(arm: arm, elapsed: past))
        guard let shown = watch.update({ $0.isCovered = false }) else {
            return XCTFail("back from the editor with nothing on screen: armed")
        }
        XCTAssertTrue(watch.shouldReport(arm: shown, elapsed: past))
    }

    func testTheLogLineIsNumbersAndNamesOnly() {
        let (watch, _) = blankWatch()
        watch.trigger = .resize
        watch.layout = .init(offset: 1_812.4, viewport: 274, bottomInset: 146)
        let fields = watch.fields(surface: .main, followsLatest: true, budgetLeft: 7)
        XCTAssertEqual(fields["trigger"], "resize")
        XCTAssertEqual(fields["surface"], "main")
        XCTAssertEqual(fields["height"], "2353")
        XCTAssertEqual(fields["offset"], "1812")
        XCTAssertEqual(fields["viewport"], "274")
        XCTAssertEqual(fields["inset"], "146")
        XCTAssertEqual(fields["follows"], "1")
        XCTAssertEqual(fields["budget"], "7")
        XCTAssertEqual(fields["rows"], "105")
        XCTAssertEqual(fields["visible"], "0")
        XCTAssertEqual(fields["hidden"], "0")
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz0123456789-.")
        for (key, value) in fields {
            XCTAssertTrue(value.unicodeScalars.allSatisfy(allowed.contains), "\(key)=\(value) is not a number or a name")
        }
    }

    /// The timer itself (10: started without a SwiftUI redraw): a stretch that lasts is reported once; a stretch a row
    /// ends first is never reported, however late its timer runs.
    @MainActor
    func testTheTimerReportsALastingStretchOnceAndNotOneARowEnds() async throws {
        final class Reports { var count = 0 }
        let reports = Reports()
        let (watch, arm) = blankWatch()
        watch.startTimer(arm: arm) { reports.count += 1 }
        let deadline = ContinuousClock.now + .seconds(5)
        while reports.count == 0, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(50)) }
        XCTAssertEqual(reports.count, 1, "a blank stretch that lasts the threshold is reported")
        XCTAssertNil(watch.update { $0.visibleRows = 2 })
        guard let next = watch.update({ $0.visibleRows = 0 }) else {
            XCTFail("a new blank stretch arms a new timer")
            return
        }
        watch.startTimer(arm: next) { reports.count += 1 }
        XCTAssertNil(watch.update { $0.visibleRows = 1 })
        try await Task.sleep(for: ChatBlankViewportWatch.threshold * 3)
        XCTAssertEqual(reports.count, 1, "a stretch a row ended before the threshold is not reported")
        watch.stop()
    }

    func testTheHeightFollowBudgetSaysWhatIsLeft() {
        let budget = HeightFollowBudget()
        XCTAssertEqual(budget.left, HeightFollowBudget.limit)
        XCTAssertTrue(budget.take())
        XCTAssertEqual(budget.left, HeightFollowBudget.limit - 1)
        budget.refill()
        XCTAssertEqual(budget.left, HeightFollowBudget.limit)
    }

    /// FM7: re-measuring alone runs the budget out (KRI-1239: no endless re-measure loop), and new content gives it back,
    /// so a chat that grows after a long re-measure still follows its end.
    func testTheHeightFollowBudgetRunsOutAndNewContentRefillsIt() {
        let budget = HeightFollowBudget()
        for _ in 0 ..< HeightFollowBudget.limit { XCTAssertTrue(budget.take()) }
        XCTAssertFalse(budget.take(), "a spent budget stops following height changes")
        XCTAssertEqual(budget.left, 0)
        budget.refill()
        XCTAssertTrue(budget.take(), "new content refills the budget")
    }
}
