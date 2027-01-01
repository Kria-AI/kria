import SwiftUI
import UIKit
import XCTest
@testable import Kria

/// KRI-1846: the safety net for the white chat, on the real transcript in a real window. The rows are taken away on
/// purpose (`ChatRowLossFixture`), because the white chat of TestFlight 2277 was never reproduced.
///
/// Failure modes, written before the code: docs/reviews/kri-1846-chat-safety-net.md.
@MainActor
final class ChatSafetyNetTests: XCTestCase {
    private var window: UIWindow?

    override func setUp() async throws {
        NativePreviewDiagnostics.directoryOverride = FileManager.default.temporaryDirectory
            .appendingPathComponent("chat-safety-net-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: XCTUnwrap(NativePreviewDiagnostics.directoryOverride), withIntermediateDirectories: true)
    }

    override func tearDown() async throws {
        ChatRowLossFixture.shared.mode = nil
        ChatRowLossFixture.shared.onLook = nil
        window?.isHidden = true
        window = nil
        if let directory = NativePreviewDiagnostics.directoryOverride { try? FileManager.default.removeItem(at: directory) }
        NativePreviewDiagnostics.directoryOverride = nil
    }

    // MARK: The list is built again

    /// FM26, FM33, FM35.
    func testAChatThatPaintsNoRowIsBuiltAgainAndRestsAtItsEnd() async throws {
        for rows in [7, 60] {
            let chat = try await show(rows: rows)
            let made = scrollViewsMade
            let height = try scrollView().contentSize.height
            ChatRowLossFixture.shared.mode = .gone
            try await wait("the list is built again (\(rows) rows)") { self.records("chat-list-rebuilt").count == 1 }
            try await wait("the result is written down") { self.records("chat-list-rebuilt-result").count == 1 }
            XCTAssertEqual(records("chat-list-rebuilt").first?["painted"], "0")
            XCTAssertEqual(records("chat-list-rebuilt-result").first?["painted"], "1", "\(rows) rows: the new list paints them")
            XCTAssertGreaterThan(try ink(), 0.01, "\(rows) rows are on screen again")
            XCTAssertEqual(scrollViewsMade, made + 1, "in a new scroll view")
            XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2, "\(rows) rows: the chat rests at its end")
            if rows == 7 { XCTAssertEqual(try scrollView().contentSize.height, height, accuracy: 1, "the new list is as tall as the old one") }
            chat.model.rows += 1
            try await settle()
            XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2, "a new row is followed, as before")
            try await tearDown(); try await setUp()
        }
    }

    /// FM27: the watch alone cannot see this one.
    func testAChatWhoseRowsOnlyCountAsOnScreenIsBuiltAgain() async throws {
        let chat = try await show(rows: 7)
        ChatRowLossFixture.shared.mode = .counted
        try await settle()
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "nothing asked yet")
        chat.model.token += 1
        try await wait("the next change of the chat finds it white") { self.records("chat-list-rebuilt").count == 1 }
        try await wait("the result is written down") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(records("chat-list-rebuilt-result").first?["painted"], "1")
        XCTAssertGreaterThan(try ink(), 0.01)
    }

    /// FM33: someone reading further up, in the old messages and inside newest messages taller than the screen.
    func testAReaderFurtherUpStaysThere() async throws {
        for tallNewest in [false, true] {
            let chat = try await show(rows: 60, tallNewest: tallNewest)
            try await drag(try scrollView(), by: -1_200)
            try await noteDrawnRows(chat)
            try await Task.sleep(for: .milliseconds(700))
            let (row, top) = try XCTUnwrap(chat.model.frames.filter { (150...600).contains($0.value) }.min { $0.value < $1.value })
            XCTAssertEqual(row >= 52, tallNewest, "precondition: row \(row) is one of the newest; \(places(chat))")
            chat.model.frames = [:]
            ChatRowLossFixture.shared.mode = .gone
            try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
            XCTAssertEqual(records("chat-list-rebuilt").first?["follows"], "0", "precondition: not following the end")
            XCTAssertGreaterThan(try ink(), 0.01)
            try assertRow(row, at: top, chat, "where it was (tall: \(tallNewest))")
            // Still reading: what arrives now does not take the chat to its end.
            chat.model.token += 1
            try await settle()
            try assertRow(row, at: top, chat, "and stays there (tall: \(tallNewest))")
            try await tearDown(); try await setUp()
        }
    }

    /// FM49: iOS does not find every row of a list this new: it goes to the chat's end for some, wherever they are. So several
    /// places in a longer chat, one near its top, and one from which the way leads past a message of several screens.
    func testAReaderAnywhereInALongChatIsBroughtBack() async throws {
        for (rows, drags, tallest, tallNewest) in [(60, 2, nil, false), (60, 3, nil, false), (60, 8, nil, false), (100, 4, nil, false),
                                                   (100, 6, nil, false), (60, 6, 40, false), (60, 9, 40, true)] as [(Int, Int, Int?, Bool)] {
            let chat = try await show(rows: rows, tallNewest: tallNewest, tallest: tallest)
            // Until above the tall message. On iOS 26.2 the healthy chat is back near its end after the sixth swipe, on main too:
            // iOS guesses its height anew (docs/reviews/kri-1846-chat-safety-net.md, Results). Then it takes more swipes.
            func isPastTheTallOne() -> Bool { tallest.map { tall in chat.model.frames.contains { $0.key < tall && (150...600).contains($0.value) } } ?? true }
            var swipes = 0
            repeat {
                try await drag(try scrollView(), by: -900)
                // The top is no place to be brought back to: a list that always went there would pass.
                if try isAtTheTop(scrollView()) { try await drag(try scrollView(), by: 300) }
                swipes += 1
                if swipes >= drags { try await noteDrawnRows(chat) }
            } while swipes < drags || (!isPastTheTallOne() && swipes < 20)
            try await Task.sleep(for: .milliseconds(700))
            let place = "\(swipes) swipes up in \(rows) rows; \(places(chat))"
            let (row, top) = try XCTUnwrap(chat.model.frames.filter { (150...600).contains($0.value) }.min { $0.value < $1.value }, place)
            XCTAssertLessThan(row, tallest ?? rows - 8, "precondition: an old message, \(place)")
            chat.model.frames = [:]
            ChatRowLossFixture.shared.mode = .gone
            try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
            XCTAssertEqual(records("chat-list-rebuilt").first?["follows"], "0", "precondition: not following the end")
            try assertRow(row, at: top, chat, "where it was, \(place)")
            try await tearDown(); try await setUp()
        }
    }

    /// FM33: someone reads inside the newest messages, and a reply comes while the chat is white. The first of the newest
    /// messages becomes an old one, so their block begins with another message than before.
    func testAReaderStaysAtTheirMessageWhenAReplyComesIntoTheWhiteChat() async throws {
        let chat = try await show(rows: 60, tallNewest: true)
        try await drag(try scrollView(), by: -1_200)
        try await noteDrawnRows(chat)
        try await Task.sleep(for: .milliseconds(700))
        let (row, top) = try XCTUnwrap(chat.model.frames.filter { (150...600).contains($0.value) }.min { $0.value < $1.value })
        XCTAssertGreaterThan(row, 52, "precondition: one of the newest, and not the first of them; \(places(chat))")
        ChatRowLossFixture.shared.mode = .gone
        try await Task.sleep(for: .milliseconds(300))
        chat.model.frames = [:]
        chat.model.rows += 1
        try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(records("chat-list-rebuilt").first?["follows"], "0", "precondition: not following the end")
        try assertRow(row, at: top, chat, "where it was")
    }

    /// FM48: a row of the chat can have several parts, each a view of its own to the list: a message and the thoughts under
    /// it. The reader is at the thoughts and the message is above the screen, then the other way round.
    func testAReaderGoesBackToTheSamePartOfARow() async throws {
        for readsThoughts in [true, false] {
            let chat = try await show(rows: 60, twoParts: true)
            let scroll = try scrollView()
            try await drag(scroll, by: -1_200)
            try await noteDrawnRows(chat)
            let from = (scroll.adjustedContentInset.top + 20)...
            let part = try XCTUnwrap((readsThoughts ? chat.model.thoughtFrames : chat.model.frames).filter { from.contains($0.value) }.min { $0.value < $1.value })
            // The part's top just under the header.
            try await drag(scroll, by: part.value - scroll.adjustedContentInset.top - 4)
            try await Task.sleep(for: .milliseconds(700))
            func top() -> CGFloat? { (readsThoughts ? chat.model.thoughtFrames : chat.model.frames)[part.key] }
            let before = try XCTUnwrap(top())
            XCTAssertEqual(before, scroll.adjustedContentInset.top, accuracy: 30, "precondition: the first part on screen; \(places(chat))")
            chat.model.frames = [:]; chat.model.thoughtFrames = [:]
            ChatRowLossFixture.shared.mode = .gone
            try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
            try assertRow(part.key, part: readsThoughts ? "thoughts" : "", at: before, chat, "at the same part")
            try await tearDown(); try await setUp()
        }
    }

    /// FM48: the message above the thoughts is taller than the screen, so asking the list for the row draws only that.
    func testAReaderGoesBackToTheThoughtsUnderAMessageTallerThanTheScreen() async throws {
        let chat = try await show(rows: 60, twoParts: true, tallest: 40)
        let scroll = try scrollView()
        try await noteDrawnRows(chat)
        for _ in 0..<12 where chat.model.thoughtFrames[40] == nil { try await drag(scroll, by: -300) }
        for _ in 0..<2 {
            try await drag(scroll, by: try XCTUnwrap(chat.model.thoughtFrames[40], "the thoughts are drawn") - scroll.adjustedContentInset.top - 4)
        }
        try await Task.sleep(for: .milliseconds(700))
        let before = try XCTUnwrap(chat.model.thoughtFrames[40])
        XCTAssertEqual(before, scroll.adjustedContentInset.top, accuracy: 30, "precondition: the first part on screen")
        chat.model.thoughtFrames = [:]
        ChatRowLossFixture.shared.mode = .gone
        try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
        try assertRow(40, part: "thoughts", at: before, chat, "at the thoughts")
    }

    /// FM33: the white chat's swipe closes the keyboard. With that much more room the reader's row cannot be as high as it
    /// was: the chat rests at its end, and follows it.
    func testAReaderNearTheEndFollowsItOnceTheKeyboardIsGone() async throws {
        let chat = try await show(rows: 60, bottomRoom: 398)
        try await drag(try scrollView(), by: -160)
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertEqual(try distanceFromEnd(), 160, accuracy: 20, "precondition: further up, by less than the keyboard is tall")
        ChatRowLossFixture.shared.mode = .gone
        try await Task.sleep(for: .milliseconds(300))
        chat.model.bottomRoom = 98
        try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2)
        chat.model.rows += 1
        try await settle()
        XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2, "a new row is followed")
    }

    /// FM33: someone at the end who swipes at the white chat is at the end again, not where the blind swipe led.
    func testASwipeAtTheWhiteChatDoesNotMoveTheReader() async throws {
        _ = try await show(rows: 60)
        try await Task.sleep(for: .milliseconds(700))
        ChatRowLossFixture.shared.mode = .gone
        try await drag(try scrollView(), by: -900)
        try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(records("chat-list-rebuilt").first?["follows"], "0", "precondition: the swipe led away from the end")
        XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2)
    }

    /// FM33: "View question" into a list that goes white. The new list shows the question.
    func testAJumpTheOldListSwallowedIsMadeAgain() async throws {
        // Row 24: iOS does not find it for a reader who is brought back a moment later (FM49).
        for (isWhite, question) in [(false, 30), (true, 30), (true, 24)] {
            let chat = try await show(rows: 60)
            try await Task.sleep(for: .milliseconds(700))
            if isWhite { ChatRowLossFixture.shared.mode = .gone }
            chat.model.frames = [:]
            chat.model.jump = ChatQuestionJump(messageID: "\(question)", isNewest: false)
            if isWhite {
                try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
                XCTAssertEqual(records("chat-list-rebuilt-result").first?["painted"], "1")
            }
            try await settle()
            try assertRow(question, at: 100, accuracy: 40, chat, "at the top of the chat, below the header (white: \(isWhite))")
            try await tearDown(); try await setUp()
        }
    }

    /// FM33: the question is the newest message, so the chat rests at its end. The next reply has to be followed.
    /// In a chat this short the jump moves nothing: the chat never leaves its end, and nothing else says that it is there.
    func testAJumpToTheNewestMessageFollowsTheEndAgain() async throws {
        let chat = try await show(rows: 13)
        try await Task.sleep(for: .milliseconds(700))
        ChatRowLossFixture.shared.mode = .gone
        chat.model.jump = ChatQuestionJump(messageID: "12", isNewest: true)
        try await wait("it is settled") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2, "precondition: at the end")
        chat.model.rows = 14
        try await settle()
        XCTAssertEqual(try distanceFromEnd(), 0, accuracy: 2, "the new reply is followed")
        XCTAssertEqual(records("chat-list-rebuilt-result").first?["follows"], "1")
    }

    /// FM33, FM51: the swallowed jump is made again, and the reader swipes on before it is put right a moment later. To a
    /// message near the chat's start, whose place the new list need not guess for long. The finger comes down together with
    /// one of the chat's own looks at the message, before SwiftUI has said that the chat moves, or between two. Not before
    /// a look has already found the message in place: on iOS 27.2 the chat can stand 215 pt over its top until then, or leave
    /// the place again, and iOS puts a chat that is swiped there back at its top.
    func testASwipeRightAfterTheSwallowedJumpIsNotUndone() async throws {
        for (look, later) in [(2, 0), (3, 0), (2, 70)] {
            let what = "look \(look), \(later) ms later"
            let chat = try await show(rows: 60)
            try await Task.sleep(for: .milliseconds(700))
            var looks = 0
            var before: (looks: Int, ownScrolls: Int)?
            func fingerDown() {
                guard let scroll = try? scrollView() else { return }
                before = (looks, ownScrolls)
                scroll.delegate?.scrollViewWillBeginDragging?(scroll)
                scroll.contentOffset.y += 80
            }
            ChatRowLossFixture.shared.onLook = {
                guard let top = try? self.roomTop(), let row = try? self.drawnNow(4, part: ""), abs(row - top) <= 0.5 else { return }
                looks += 1
                guard looks == look else { return }
                if later == 0 { fingerDown() } else {
                    Task { try? await Task.sleep(for: .milliseconds(later)); fingerDown() }
                }
            }
            ChatRowLossFixture.shared.mode = .gone
            chat.model.jump = ChatQuestionJump(messageID: "4", isNewest: false)
            try await wait("the message is in place and the finger is down, \(what)") { before != nil }
            let scroll = try scrollView()
            for _ in 0..<4 {
                try await Task.sleep(for: .milliseconds(20))
                scroll.contentOffset.y += 80
            }
            try await Task.sleep(for: .milliseconds(20))
            scroll.delegate?.scrollViewDidEndDragging?(scroll, willDecelerate: false)
            let lifted = scroll.contentOffset.y
            XCTAssertGreaterThan(lifted, 350, "precondition: swiped on, below the message, \(what)")
            // With its third look at a message in place the chat is done with it, and a later swipe would prove nothing.
            XCTAssertEqual(before?.looks, look, "precondition: the finger comes down when it should, \(what)")
            try await wait("it is settled") { self.records("chat-list-rebuilt-result").count == 1 }
            // The jump puts the message at about 163. While it was animated, it carried the chat back there in 3 of 42 runs.
            XCTAssertGreaterThan(scroll.contentOffset.y, 350, "the chat is not pulled back up to the message, \(what)")
            XCTAssertLessThan(scroll.contentOffset.y, 1_200, "nor thrown to its end, \(what)")
            XCTAssertEqual(scroll.contentOffset.y, lifted, accuracy: 2, "it rests where the finger left it, \(what)")
            // Asked of the chat's own scrolls and not of the way it went: iOS 27.2 itself takes back the first step of many of
            // these simulated swipes.
            XCTAssertEqual(ownScrolls, before?.ownScrolls, "the chat does not scroll itself under the finger, \(what)")
            try await tearDown(); try await setUp()
        }
    }

    /// FM51, the other way round: nobody touches the chat, and it moves by itself in the frame of three looks in a row. The
    /// chat waits each time to hear whose move it was, and then still puts the message in its place.
    func testAChatNobodyTouchesIsPutRightAlsoWhenItMovesByItself() async throws {
        let chat = try await show(rows: 60)
        try await Task.sleep(for: .milliseconds(700))
        var moves = 0
        ChatRowLossFixture.shared.onLook = {
            guard moves < 3, (try? self.drawnNow(4, part: "")) != nil, let scroll = try? self.scrollView() else { return }
            moves += 1
            scroll.contentOffset.y += 80
        }
        ChatRowLossFixture.shared.mode = .gone
        chat.model.jump = ChatQuestionJump(messageID: "4", isNewest: false)
        try await wait("it is settled") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(moves, 3, "precondition: the chat moved by itself")
        XCTAssertEqual(try XCTUnwrap(drawnNow(4, part: ""), "the message is drawn; \(places(chat))"), try roomTop(), accuracy: 2,
                       "the message is at the top of the chat; \(places(chat))")
    }

    /// FM30.
    func testAListThatStaysWhiteIsBuiltAgainOnlyOnce() async throws {
        let chat = try await show(rows: 7)
        ChatRowLossFixture.shared.mode = .always
        try await wait("the list is built again") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(records("chat-list-rebuilt-result").first?["painted"], "0", "the log says it did not help")
        for _ in 0..<4 {
            chat.model.token += 1
            try await Task.sleep(for: .milliseconds(900))
        }
        XCTAssertEqual(records("chat-list-rebuilt").count, 1)
    }

    /// FM27: a sheet was open when the chat was looked at.
    func testAChatThatWentWhiteBehindASheetIsBuiltAgainWhenTheSheetCloses() async throws {
        let chat = try await show(rows: 7)
        let sheet = UIViewController()
        sheet.view.backgroundColor = .white
        try XCTUnwrap(window?.rootViewController).present(sheet, animated: false)
        ChatRowLossFixture.shared.mode = .counted
        chat.model.token += 1
        try await Task.sleep(for: .seconds(2.5))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "nobody sees it")
        sheet.dismiss(animated: false)
        try await wait("seen again, and white") { self.records("chat-list-rebuilt").count == 1 }
    }

    /// FM35: someone swipes at the new list when the log looks at it.
    func testTheResultIsUnknownWhileTheChatMoves() async throws {
        _ = try await show(rows: 60)
        ChatRowLossFixture.shared.mode = .gone
        try await wait("the list is built again") { self.records("chat-list-rebuilt").count == 1 }
        try await Task.sleep(for: .milliseconds(200))
        let scroll = try scrollView()
        scroll.delegate?.scrollViewWillBeginDragging?(scroll)
        try await wait("the result is written down") { self.records("chat-list-rebuilt-result").count == 1 }
        XCTAssertEqual(records("chat-list-rebuilt-result").first?["painted"], "unknown")
        scroll.delegate?.scrollViewDidEndDragging?(scroll, willDecelerate: false)
    }

    // MARK: What a card holds (each card in the whole app: ChatCardDraftUITests)

    /// FM42.
    func testACardsAnswerComesBackOnceAndOnlyAfterTheListIsBuiltAgain() {
        let drafts = ChatCardDrafts()
        drafts.keep(["a", "b"], as: "question-1/clips")
        XCTAssertNil(drafts.take("question-1/clips", as: [String].self), "a card that is only scrolled back takes nothing")
        drafts.listIsBuiltAgain()
        XCTAssertNil(drafts.take("question-2/clips", as: [String].self), "another question has its own")
        XCTAssertEqual(drafts.take("question-1/clips", as: [String].self), ["a", "b"])
        drafts.keep(["c"], as: "question-1/clips")
        XCTAssertNil(drafts.take("question-1/clips", as: [String].self), "a newer pick is not undone when its card is drawn again")
    }

    /// FM42, for a card whose state can be empty (`SongRangeDraft?`): "nothing kept" must not read as "kept empty".
    func testACardIsNotEmptiedWhenNothingWasKeptForIt() async throws {
        let model = PickModel()
        model.maybe = "0:40"
        try await present(MaybeCard(model: model).environment(\.chatCardDrafts, ChatCardDrafts()))
        XCTAssertEqual(model.maybe, "0:40")
    }

    /// FM44.
    func testAnAnswerBeingSentIsNotKept() async throws {
        let model = PickModel(), drafts = ChatCardDrafts()
        try await present(PickCard(model: model).environment(\.chatCardDrafts, drafts))
        model.pick = "blue"
        try await Task.sleep(for: .milliseconds(200))
        model.pick = "sending blue"
        try await Task.sleep(for: .milliseconds(200))
        drafts.listIsBuiltAgain()
        XCTAssertEqual(drafts.take("question/pick", as: String.self), "blue")
    }

    /// FM42: whether the reason for a refusal has been seen is kept too. A refusal that comes after the list was built again
    /// is a new one, and its reason shows; the one that was seen before stays away.
    func testTheReasonForARefusalAfterTheNewListIsShown() async throws {
        let model = RefusalModel(), drafts = ChatCardDrafts()
        try await present(RefusalCard(model: model).environment(\.chatCardDrafts, drafts))
        let quiet = model.height
        model.problem = String(repeating: "Pick a part of the song that is long enough. ", count: 8)
        try await settle()
        let refused = model.height
        XCTAssertGreaterThan(refused, quiet + 40, "precondition: the reason makes the card taller")
        try turnTheFirstWheel(to: 3)
        try await settle()
        XCTAssertEqual(model.height, quiet, accuracy: 10, "precondition: turning a wheel hides the reason")

        func drawAnew(_ change: () -> Void) async throws {
            model.isDrawn = false
            try await settle()
            drafts.listIsBuiltAgain()
            change()
            model.isDrawn = true
            try await settle()
        }
        try await drawAnew {}
        XCTAssertEqual(model.height, quiet, accuracy: 10, "the reason was seen")
        model.problem = nil
        try await settle()
        try turnTheFirstWheel(to: 5)
        try await settle()
        try await drawAnew { model.problem = String(repeating: "That part starts after your song has ended. ", count: 8) }
        XCTAssertEqual(model.height, refused, accuracy: 30, "a new refusal says why")
    }

    private func turnTheFirstWheel(to row: Int) throws {
        func find(_ view: UIView) -> UIPickerView? { view as? UIPickerView ?? view.subviews.lazy.compactMap(find).first }
        let wheel = try XCTUnwrap(window?.rootViewController?.view.flatMap { find($0) }, "the card has wheels")
        wheel.selectRow(row, inComponent: 0, animated: false)
        wheel.delegate?.pickerView?(wheel, didSelectRow: row, inComponent: 0)
    }

    @Observable final class RefusalModel {
        var problem: String?
        var isDrawn = true
        @ObservationIgnored var height: CGFloat = 0
    }

    private struct RefusalCard: View {
        let model: RefusalModel
        var body: some View {
            VStack {
                if model.isDrawn {
                    SongRangeQuestionCard(question: SongRangeQuestion(questionID: "question", songDurationS: 90),
                                          mode: .active(isSending: false, problem: model.problem) { _, _ in })
                        .fixedSize(horizontal: false, vertical: true)
                        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { model.height = $0 }
                }
            }
            .frame(width: 370)
        }
    }

    @Observable final class PickModel { var pick = ""; var maybe: String? }

    private struct MaybeCard: View {
        @Bindable var model: PickModel
        var body: some View { Text(model.maybe ?? "").keepsChatDraft($model.maybe, "question/maybe") }
    }

    private struct PickCard: View {
        @Bindable var model: PickModel
        var body: some View { Text(model.pick).keepsChatDraft($model.pick, "question/pick") { !$0.hasPrefix("sending") } }
    }

    // MARK: It leaves other chats alone

    /// FM37: on an iOS whose rows the probe has never recognised, its "nothing" starts nothing, and the log says so.
    func testAProbeThatHasNeverSeenARowIsNotBelieved() async throws {
        let chat = try await show(rows: 7)
        try await Task.sleep(for: .milliseconds(700))
        ChatRowLossFixture.shared.mode = .counted
        ChatPaintProbe.hasSeenPaint = false
        chat.model.token += 1
        try await Task.sleep(for: .seconds(3))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0)
        ChatRowLossFixture.shared.mode = .gone
        try await wait("the watch reports it") { self.records("chat-blank-viewport").count == 1 }
        XCTAssertEqual(records("chat-blank-viewport").first?["painted"], "unproven")
    }

    /// FM28: rows that come back within a second, again and again.
    func testRowsThatArriveLateDoNotBuildTheListAgain() async throws {
        _ = try await show(rows: 60)
        for _ in 0..<3 {
            ChatRowLossFixture.shared.mode = .gone
            try await Task.sleep(for: .milliseconds(700))
            ChatRowLossFixture.shared.mode = nil
            try await Task.sleep(for: .milliseconds(700))
        }
        try await Task.sleep(for: .seconds(2))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0)
    }

    /// FM29, FM35: SwiftUI counts no row although one is painted. The report says so, and the list is left alone.
    func testAChatThatIsPaintedIsLeftAloneWhateverTheCountSays() async throws {
        _ = try await show(rows: 7)
        ChatRowLossFixture.shared.mode = .uncounted
        try await wait("the watch reports it") { self.records("chat-blank-viewport").count == 1 }
        XCTAssertEqual(records("chat-blank-viewport").first?["painted"], "1")
        try await Task.sleep(for: .seconds(3))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0)
    }

    /// FM31: an empty chat, one that is still hidden, one under the editor, one behind a sheet. None is rebuilt
    /// while nobody can see it; the last one is as soon as the sheet is gone.
    func testAChatNobodyCanSeeIsLeftAlone() async throws {
        let empty = try await show(rows: 0)
        ChatRowLossFixture.shared.mode = .gone
        empty.model.token += 1
        try await Task.sleep(for: .seconds(2.5))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "a chat without rows")

        ChatRowLossFixture.shared.mode = nil
        let chat = try await show(rows: 7)
        chat.model.isLoaded = false
        ChatRowLossFixture.shared.mode = .gone
        try await Task.sleep(for: .seconds(2.5))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "a chat that is still hidden")
        chat.model.isCovered = true
        chat.model.isLoaded = true
        try await Task.sleep(for: .seconds(2.5))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "a chat under the editor")

        let sheet = UIViewController()
        sheet.view.backgroundColor = .white
        try XCTUnwrap(window?.rootViewController).present(sheet, animated: false)
        chat.model.isCovered = false
        try await Task.sleep(for: .seconds(2.5))
        XCTAssertEqual(records("chat-list-rebuilt").count, 0, "a chat behind a sheet")
        sheet.dismiss(animated: false)
        try await wait("seen again, and still white") { self.records("chat-list-rebuilt").count == 1 }
    }

    // MARK: What UIKit paints

    /// FM37: the probe knows how this iOS draws a lazy list's rows. If this fails on a new iOS, the safety net is blind
    /// there (it then trusts SwiftUI's count alone); the attached layers say what changed.
    func testTheProbeSeesRowsOnlyWhereTheyArePainted() async throws {
        let probe = ChatPaintProbe()
        XCTAssertNil(probe.paintsSomething(), "not on screen: it cannot tell")
        try await present(ScrollView {
            LazyVStack(spacing: 20) { ForEach(0..<40, id: \.self) { Text("Row \($0)") } }
                .background { ChatPaintProbeAnchor(probe: probe) }
        }.safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 100) })
        try attachLayers("rows")
        ChatPaintProbe.hasSeenPaint = false
        XCTAssertEqual(probe.paintsSomething(), true)
        XCTAssertTrue(ChatPaintProbe.hasSeenPaint)
        // Each kind of thing a row can be made of, alone on the screen.
        let photo = UIGraphicsImageRenderer(size: CGSize(width: 90, height: 160)).image { context in
            UIColor.brown.setFill(); context.fill(CGRect(x: 0, y: 0, width: 90, height: 160))
        }
        let kinds: [(String, AnyView)] = [
            ("text", AnyView(Text("One line"))),
            ("a filled card", AnyView(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(KriaColor.sky).frame(height: 60))),
            ("a plain color", AnyView(Color.gray.frame(height: 60))),
            ("an outline", AnyView(Capsule().stroke(Color.black, lineWidth: 1).frame(height: 60))),
            ("a symbol", AnyView(Image(systemName: "arrow.up"))),
            ("a photo", AnyView(Image(uiImage: photo).resizable().frame(width: 90, height: 160).clipShape(RoundedRectangle(cornerRadius: 12)))),
            ("a button", AnyView(Button("Open editor") {}.buttonStyle(KriaButtonStyle(role: .secondary, onFill: true)))),
            ("faded text", AnyView(Text("One line").opacity(0.5))),
        ]
        for (name, kind) in kinds {
            try await present(ScrollView {
                VStack(spacing: 0) { Color.clear.frame(height: 300); kind; Color.clear.frame(height: 300) }
                    .background { ChatPaintProbeAnchor(probe: probe) }
            })
            try attachLayers(name)
            XCTAssertEqual(probe.paintsSomething(), true, name)
        }
        // Rows above and below the visible room do not count.
        try await present(ScrollView {
            VStack(spacing: 0) { Text("above"); Color.clear.frame(height: 3_000); Text("below") }
                .background { ChatPaintProbeAnchor(probe: probe) }
        }.defaultScrollAnchor(.center, for: .initialOffset))
        try attachLayers("empty middle")
        XCTAssertEqual(probe.paintsSomething(), false)
    }

    /// FM38: a long chat, white, is the most layers the probe ever walks.
    func testLookingAtALongChatIsQuick() async throws {
        let probe = ChatPaintProbe()
        try await present(ScrollView {
            VStack(spacing: 20) { ForEach(0..<400, id: \.self) { Text("Row \($0)") }; Color.clear.frame(height: 3_000) }
                .background { ChatPaintProbeAnchor(probe: probe) }
        }.defaultScrollAnchor(.bottom, for: .initialOffset))
        let start = ContinuousClock.now
        for _ in 0..<10 { XCTAssertEqual(probe.paintsSomething(), false) }
        let each = (ContinuousClock.now - start) / 10
        print("KRI-1846 one look at 400 rows: \(each)")
        XCTAssertLessThan(each, .milliseconds(20))
    }

    private func attachLayers(_ name: String) throws {
        let scroll = try scrollView()
        var lines = ["bounds \(scroll.bounds) insets \(scroll.adjustedContentInset)"]
        func add(_ layer: CALayer, _ depth: Int) {
            let owner = layer.delegate.map { String(describing: type(of: $0)) } ?? "-"
            lines.append(String(repeating: "  ", count: depth) + "\(type(of: layer)) \(owner) \(layer.convert(layer.bounds, to: scroll.layer)) "
                         + "contents=\(layer.contents != nil) hidden=\(layer.isHidden) opacity=\(layer.opacity)")
            layer.sublayers?.forEach { add($0, depth + 1) }
        }
        add(scroll.layer, 0)
        let attachment = XCTAttachment(string: lines.joined(separator: "\n"))
        attachment.name = "layers, \(name)"
        attachment.lifetime = .keepAlways
        self.add(attachment)
    }

    // MARK: - The chat

    @Observable final class ChatModel {
        var rows: Int
        var token = 0
        var isLoaded = true
        var isCovered = false
        var jump: ChatQuestionJump?
        /// Where the tops of the drawn rows are in the window.
        @ObservationIgnored var frames: [Int: CGFloat] = [:]
        /// The same for the second part of rows that have one.
        @ObservationIgnored var thoughtFrames: [Int: CGFloat] = [:]
        /// The composer's, or the composer's and the keyboard's.
        var bottomRoom: CGFloat
        let tallFrom: Int
        let twoParts: Bool
        /// This row's message is taller than the screen.
        let tallest: Int?
        init(rows: Int, tallNewest: Bool, bottomRoom: CGFloat, twoParts: Bool, tallest: Int?) {
            self.tallest = tallest
            self.rows = rows
            self.twoParts = twoParts
            self.bottomRoom = bottomRoom
            tallFrom = tallNewest ? rows - 8 : .max
        }
    }

    private struct Chat: View {
        @Bindable var model: ChatModel

        var body: some View {
            let start = max(0, model.rows - 8)
            ChatConversationScroll(isLoaded: model.isLoaded, updateToken: "\(model.rows)|\(model.token)", scrollRequest: 0,
                                   questionJump: model.jump, isCovered: model.isCovered, rowCount: model.rows) {
                EmptyView()
            } content: {
                // How many views a row has is part of what the list knows: rows of one stay rows of one.
                if model.twoParts {
                    ForEach(ids(0..<start), id: \.self) { row($0).chatTranscriptRow(); thoughts($0).chatTranscriptRow() }
                } else {
                    ForEach(ids(0..<start), id: \.self) { row($0).chatTranscriptRow() }
                }
            } latest: {
                if model.twoParts {
                    ForEach(ids(start..<model.rows), id: \.self) { row($0); thoughts($0) }
                } else {
                    ForEach(ids(start..<model.rows), id: \.self) { row($0) }
                }
            }
            .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 100) }
            .safeAreaInset(edge: .bottom, spacing: 0) { Color.clear.frame(height: model.bottomRoom) }
            .background(Color.white)
        }

        private func ids(_ range: Range<Int>) -> [String] { range.map(String.init) }

        private func thoughts(_ id: String) -> some View {
            Text("Thought for 3s").font(.system(size: 13)).foregroundStyle(Color.black)
                .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { model.thoughtFrames[Int(id) ?? 0] = $0 }
                .chatRowPlace(id, part: "thoughts")
        }

        private func row(_ id: String) -> some View {
            let index = Int(id) ?? 0
            return Text("Row \(index). " + String(repeating: "The market opens at nine. ",
                                           count: index == model.tallest ? 90 : (1 + index % 5) * (index >= model.tallFrom ? 10 : 1)))
                .font(.system(size: 17)).foregroundStyle(Color.black)
                .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { model.frames[index] = $0 }
                .chatRowPlace(id)
        }
    }

    private struct Shown { let model: ChatModel }

    private func show(rows: Int, tallNewest: Bool = false, bottomRoom: CGFloat = 98, twoParts: Bool = false,
                      tallest: Int? = nil) async throws -> Shown {
        let model = ChatModel(rows: rows, tallNewest: tallNewest, bottomRoom: bottomRoom, twoParts: twoParts, tallest: tallest)
        try await present(Chat(model: model))
        if rows > 0 { XCTAssertGreaterThan(try ink(), 0.01, "precondition: \(rows) rows are drawn") }
        return Shown(model: model)
    }

    private func present(_ view: some View) async throws {
        let host = UIHostingController(rootView: view)
        host.safeAreaRegions = []
        let window = UIWindow(windowScene: try await onScreenScene())
        window.frame = CGRect(x: 0, y: 0, width: 390, height: 844)
        window.windowLevel = .alert
        window.overrideUserInterfaceStyle = .light
        window.rootViewController = host
        window.isHidden = false
        self.window?.isHidden = true
        self.window = window
        try await settle()
    }

    /// Inactive is enough (see `ScrollEdgeFadePlacementTests`).
    private func onScreenScene() async throws -> UIWindowScene {
        for _ in 0..<50 {
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            if let shown = scenes.first(where: { [.foregroundActive, .foregroundInactive].contains($0.activationState) }) { return shown }
            try await Task.sleep(for: .milliseconds(100))
        }
        return try XCTUnwrap(nil, "the test host's scene never came on screen")
    }

    private func settle() async throws {
        for _ in 0..<30 {
            window?.layoutIfNeeded()
            try await Task.sleep(for: .milliseconds(30))
        }
    }

    private func wait(_ what: String, file: StaticString = #filePath, line: UInt = #line, for condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + .seconds(12)
        while !condition() {
            guard ContinuousClock.now < deadline else { return XCTFail("never happened: \(what)", file: file, line: line) }
            try await Task.sleep(for: .milliseconds(50))
        }
    }

    private func scrollView() throws -> UIScrollView {
        func find(_ view: UIView) -> UIScrollView? {
            if let scroll = view as? UIScrollView { return scroll }
            return view.subviews.lazy.compactMap(find).first
        }
        return try XCTUnwrap(window?.rootViewController?.view.flatMap { find($0) })
    }

    /// A swipe as SwiftUI sees one: the drag begins and ends through the scroll view's delegate. It stops at the chat's top, where
    /// a real one bounces back to: on iOS 27.2, where the healthy chat does not jump back, six swipes went past the top and left
    /// the reader in the empty room over it, where nobody can rest.
    private func drag(_ scroll: UIScrollView, by distance: CGFloat) async throws {
        scroll.delegate?.scrollViewWillBeginDragging?(scroll)
        for _ in 0..<20 {
            scroll.contentOffset.y = max(top(of: scroll), scroll.contentOffset.y + distance / 20)
            try await Task.sleep(for: .milliseconds(20))
        }
        scroll.delegate?.scrollViewDidEndDragging?(scroll, willDecelerate: false)
        try await settle()
    }

    private func top(of scroll: UIScrollView) -> CGFloat { -scroll.adjustedContentInset.top }

    private func isAtTheTop(_ scroll: UIScrollView) -> Bool { scroll.contentOffset.y <= top(of: scroll) + 0.5 }

    /// Leaves only the rows drawn now in `frames` and `thoughtFrames`: a short drag makes each of them say where it is. A row
    /// that leaves the list says nothing, so what was noted until now can be about rows that are long gone: on iOS 26.2 these
    /// tests had rows 1 to 39 noted while only rows 40 to 48 were drawn.
    private func noteDrawnRows(_ chat: Shown) async throws {
        chat.model.frames = [:]
        chat.model.thoughtFrames = [:]
        try await drag(try scrollView(), by: -6)
    }

    /// The row is drawn, and at `top`: as the row itself last said, and as UIKit has it now. The first alone can be old.
    private func assertRow(_ row: Int, part: String = "", at top: CGFloat, accuracy: CGFloat = 2, _ chat: Shown, _ what: String,
                           file: StaticString = #filePath, line: UInt = #line) throws {
        let noted = part.isEmpty ? chat.model.frames[row] : chat.model.thoughtFrames[row]
        XCTAssertEqual(try XCTUnwrap(noted, "row \(row) is drawn: \(what); \(places(chat))", file: file, line: line), top,
                       accuracy: accuracy, "row \(row) is \(what); \(places(chat))", file: file, line: line)
        XCTAssertEqual(try XCTUnwrap(drawnNow(row, part: part), "row \(row) is still drawn: \(what); \(places(chat))", file: file, line: line), top,
                       accuracy: accuracy, "row \(row) is still \(what); \(places(chat))", file: file, line: line)
    }

    /// Where a part of a row is in the window now, by the views the app marks its rows with. nil: it is not drawn.
    private func drawnNow(_ row: Int, part: String) throws -> CGFloat? {
        func find(_ view: UIView) -> CGFloat? {
            if String(describing: type(of: view)) == "Anchor" {
                let fields = Dictionary(uniqueKeysWithValues: Mirror(reflecting: view).children.compactMap { child in child.label.map { ($0, child.value) } })
                if fields["row"] as? String == "\(row)", fields["part"] as? String == part { return view.convert(view.bounds, to: nil).minY }
            }
            return view.subviews.lazy.compactMap(find).first
        }
        return find(try scrollView())
    }

    /// Where the part of the chat a creator can see begins in the window.
    private func roomTop() throws -> CGFloat {
        let scroll = try scrollView()
        return scroll.convert(scroll.bounds, to: nil).minY + scroll.adjustedContentInset.top
    }

    /// For the message of a failure: the noted rows, and where the chat is.
    private func places(_ chat: Shown) -> String {
        func list(_ frames: [Int: CGFloat]) -> String { frames.sorted { $0.key < $1.key }.map { "\($0.key) at \(Int($0.value))" }.joined(separator: ", ") }
        let scroll = try? scrollView()
        return "rows: \(list(chat.model.frames)); thoughts: \(list(chat.model.thoughtFrames)); offset \(Int(scroll?.contentOffset.y ?? -1)) of \(Int(scroll?.contentSize.height ?? -1))"
    }

    /// How far (pt) the chat can still be scrolled towards its end; a chat shorter than the screen rests at its top.
    private func distanceFromEnd() throws -> CGFloat {
        let scroll = try scrollView()
        let end = max(-scroll.adjustedContentInset.top, scroll.contentSize.height + scroll.adjustedContentInset.bottom - scroll.bounds.height)
        return end - scroll.contentOffset.y
    }

    private var scrollViewsMade: Int { PerfCounters.shared.snapshot()["chat.scrollViewMade"] ?? 0 }

    /// How often the chat has scrolled itself to a point or to its end (not to a row, as a jump does).
    private var ownScrolls: Int { PerfCounters.shared.snapshot()["chat.scrollToEnd"] ?? 0 }

    private func records(_ stage: String) -> [[String: String]] {
        guard let url = NativePreviewDiagnostics.directoryOverride?.appendingPathComponent("native-preview-diagnostics.json"),
              let data = try? Data(contentsOf: url), let events = try? JSONDecoder().decode([[String: String]].self, from: data) else { return [] }
        return events.filter { $0["stage"] == stage }
    }

    /// Share of dark pixels between the header and the composer.
    private func ink() throws -> Double {
        let window = try XCTUnwrap(window)
        let size = window.bounds.size
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.preferredRange = .standard
        let image = UIGraphicsImageRenderer(size: size, format: format).image { context in
            UIColor.white.setFill()
            context.fill(CGRect(origin: .zero, size: size))
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let room = try XCTUnwrap(image.cgImage?.cropping(to: CGRect(x: 16, y: 170, width: size.width - 32, height: size.height - 170 - 180)))
        var bytes = [UInt8](repeating: 0, count: room.width * room.height * 4)
        let context = try XCTUnwrap(CGContext(data: &bytes, width: room.width, height: room.height, bitsPerComponent: 8, bytesPerRow: room.width * 4,
                                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(room, in: CGRect(x: 0, y: 0, width: room.width, height: room.height))
        let attachment = XCTAttachment(image: image)
        attachment.lifetime = .keepAlways
        add(attachment)
        return Double(stride(from: 0, to: bytes.count, by: 4).filter { bytes[$0] < 128 }.count) / Double(room.width * room.height)
    }
}
