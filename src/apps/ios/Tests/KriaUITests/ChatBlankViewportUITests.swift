import UIKit
import XCTest

/// KRI-1846: on phones the main chat went white, again and again, in a ~105-event Montage chat (after a send, with the
/// keyboard up while a question waited, after the create tap) and once on the first message of a new Montage chat
/// (TestFlight 2240), with the clip-order draft, its strip and the create card at the end. The app stayed alive; a long
/// swipe brought the rows back. Four earlier fixes each closed one way to get there (KRI-1351, 1770, 1780, 1842).
///
/// Failure modes pinned here (the plan's list; FM4 and FM6 to FM9 are not UI tests in this file):
/// - FM1: the keyboard rises, the composer grows and the answering capsule shows in a long mixed chat, and the rows
///   are no longer drawn (the end pinned inside the layout that resized it).
/// - FM2: a send in that chat with the keyboard up, while the draft, its strip and the create card land.
/// - FM3: the first message of a new Montage chat whose clips are already in, the same three cards landing above the
///   keyboard (taller together than the room above it).
/// - FM5: the create tap, while the stage row turns from approval to rendering.
/// - FM11 (TestFlight 2244, 2 of 2 on 12-19): in a ~100-event chat, the next message sent while Kria is still answering
///   the previous one. It waits in the bar on top of the input box (Steer now); the chat stayed empty for 9 s, until
///   Kria's reply landed and a long scroll. Waiting for each reply never did it.
/// - TestFlight 2273 (12-26): the rows are drawn, but the paper behind the composer lies over them, so they show at 14%
///   strength. With the keyboard up it was laid 160 to 222 pt too high each time content was hidden below the composer:
///   for a frame or two at a send that waits, or as long as a reader rested a little above the end.
/// Each test fails for what the creator sees: a stretch of the visible chat with no ink between the header and the
/// composer, and the app's own blank detector (`chat.blankViewport`) firing. Reading back into the history and resting
/// there must not count as blank (the detector's false alarm).
@MainActor
final class ChatBlankViewportUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = true
    }

    func testRaisingTheKeyboardInALongMixedChatKeepsTheRowsDrawn() {
        let app = launch(history: "100")
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        let before = counters(app)

        // Resting in the history is not blank: the detector must not fire there.
        let conversation = app.otherElements["Conversation history"]
        conversation.swipeDown(velocity: .slow)
        conversation.swipeDown(velocity: .slow)
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(delta(app, before, "chat.blankViewport"), 0, "resting in the history counted as a blank chat")
        let latest = app.buttons["chat-jump-to-latest"]
        if latest.waitForExistence(timeout: 3) { latest.tap() }
        Thread.sleep(forTimeInterval: 1)

        var watch = DrawnWatch()
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        watch.sample(app, test: self, seconds: 3, moment: "keyboard rising")
        // A composer that grows line by line is a resize each time.
        field.typeText("Keep the vendor laughing but drop the shaky one at the bus stop, and make the words at the end bigger")
        watch.sample(app, test: self, seconds: 2.5, moment: "composer grew")
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 60))
        watch.sample(app, test: self, seconds: 2.5, moment: "composer shrank")
        finish(app, watch: watch, before: before)
    }

    func testReadingBackWithTheKeyboardUpKeepsEveryRowAtFullStrength() {
        let app = launch(history: "100")
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        let before = counters(app)
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        // A short drag that ends above the keyboard scrolls back without putting the keyboard away.
        guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: region.midX, dy: region.minY + 40))
        let latest = app.buttons["chat-jump-to-latest"]
        // The drag moves the chat 105 pt, and 80 count as reading back. On an overloaded Mac the app can stall through
        // it and move less or not at all, on the old layout as on this one: drag again until the chat rests there.
        for _ in 0..<4 where !latest.exists {
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 120)), withVelocity: .slow, thenHoldForDuration: 0.2)
            Thread.sleep(forTimeInterval: 1)
        }
        XCTAssertTrue(app.keyboards.firstMatch.exists, "precondition: the keyboard is still up")
        XCTAssertTrue(latest.exists, "precondition: the reader rests above the end")
        let shot = app.screenshot()
        attach(shot, "reading back, keyboard up")
        // The upper rows stayed dark in the broken chat, so the whole region's ink hides it: look at the lower half.
        let lower = CGRect(x: region.minX, y: region.midY, width: region.width, height: region.height / 2)
        let ink = Self.inkFraction(in: shot.image, region: lower)
        XCTAssertGreaterThan(ink, 0.01, "the rows just above the composer are at full strength (ink \(ink))")
        XCTAssertGreaterThan(delta(app, before, "chat.main.coverMeasured"), 0, "precondition: the cover behind the composer was drawn")
        finish(app, watch: DrawnWatch(), before: before)
    }

    func testSendingInALongMixedChatWithTheKeyboardUpKeepsTheRowsDrawn() {
        let app = launch(history: "100")
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        let before = counters(app)
        var watch = DrawnWatch()
        sendWithKeyboardUp("Make it shorter and end on the sunset", field: field, app: app, watch: &watch)
        finish(app, watch: watch, before: before)
    }

    func testTheFirstMessageOfANewMontageChatKeepsItsCardsDrawnAboveTheKeyboard() {
        let app = launch(history: "first")
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        let before = counters(app)
        var watch = DrawnWatch()
        sendWithKeyboardUp("A fast city day, market first, sunset last", field: field, app: app, watch: &watch)
        finish(app, watch: watch, before: before)
    }

    func testTappingCreateInALongMixedChatKeepsTheRowsDrawn() {
        let app = launch(history: "100")
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        var watch = DrawnWatch()
        sendWithKeyboardUp("Make it shorter and end on the sunset", field: field, app: app, watch: &watch)
        let before = counters(app)
        let create = app.buttons["Create this video"]
        let conversation = app.otherElements["Conversation history"]
        func clearOfComposer() -> Bool {
            create.isHittable && create.frame.maxY <= (composerTop(app) ?? app.frame.maxY)
        }
        for _ in 0..<6 where !clearOfComposer() { conversation.swipeUp(velocity: .slow) }
        XCTAssertTrue(clearOfComposer(), "Create this video can be reached")
        create.tap()
        watch.sample(app, test: self, seconds: 8, moment: "after the create tap")
        finish(app, watch: watch, before: before)
    }

    func testSendingWhileKriaIsStillAnsweringInALongMixedChatKeepsTheRowsDrawn() {
        // `late_reply`: Kria works on the first message until a second one waits behind it; then its reply and card land.
        let app = launch(history: "100", extra: ["KRIA_CHAT_STEER_NOW": "late_reply"])
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        let before = counters(app)
        var watch = DrawnWatch()
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        send("Make the title white", field: field, app: app)
        XCTAssertTrue(element(app, "chat-thinking").waitForExistence(timeout: 10), "Kria is answering the first message")
        watch.sample(app, test: self, seconds: 2, moment: "Kria answering")

        send("Make the title yellow", field: field, app: app)
        // The phone went white 0.2 s after this send, with the keyboard up, then down.
        watch.sample(app, test: self, seconds: 3, moment: "second message waiting")
        XCTAssertTrue(element(app, "chat-waiting-bar").exists, "the second message waits in the bar\n\(app.debugDescription)")
        // A tap on the chat puts the keyboard away without scrolling it.
        app.otherElements["Conversation history"].coordinate(withNormalizedOffset: CGVector(dx: 0.04, dy: 0.3)).tap()
        watch.sample(app, test: self, seconds: 2, moment: "keyboard down, second message waiting")
        let card = element(app, "direction-stage")
        let deadline = Date().addingTimeInterval(20)
        while !card.exists, Date() < deadline { watch.sample(app, test: self, seconds: 1, moment: "Kria still answering") }
        XCTAssertTrue(card.exists, "Kria's reply to the first message lands while the second waits\n\(app.debugDescription)")
        watch.sample(app, test: self, seconds: 4, moment: "first reply landed")
        XCTAssertGreaterThan(delta(app, before, "chat.main.coverMeasured"), 0, "precondition: the cover behind the composer was drawn")
        finish(app, watch: watch, before: before)
    }

    /// KRI-1894: "View question" for a question far above the newest rows, which the lazy stack has not drawn. Failure
    /// modes pinned: the jump goes nowhere, stops short with the question off screen, or snaps back to the end; and the
    /// rows it lands on are counted as a blank chat.
    func testViewQuestionBringsAnOldQuestionOnScreenAndKeepsItThere() {
        let app = launch(history: "100", extra: ["KRIA_CHAT_MIXED_EARLY_ASK": "1", "KRIA_CHAT_CHOICE_QUESTION": "1"])
        defer { app.terminate() }
        guard waitForChat(app) != nil else { return }
        let before = counters(app)
        let viewQuestion = app.buttons["chat-answering-question"]
        XCTAssertTrue(viewQuestion.waitForExistence(timeout: 10), "the open question is offered above the composer")
        let question = app.staticTexts["Which title should open the video?"].firstMatch
        XCTAssertFalse(question.exists && question.isHittable, "precondition: the question is far above the end")
        viewQuestion.tap()
        XCTAssertTrue(question.waitForExistence(timeout: 5), "the question's row is drawn")
        Thread.sleep(forTimeInterval: 2)
        attach(app, "view question")
        guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        XCTAssertTrue(region.insetBy(dx: 0, dy: -8).intersects(question.frame), "the question \(question.frame) rests in the chat \(region)")
        XCTAssertEqual(delta(app, before, "chat.blankViewport"), 0, "the jump counted as a blank chat")
    }

    /// FM12: a clip attaches, another chat is opened and then the first one again, and the server does not answer. Every row
    /// is on the phone, yet the chat stayed white with its format, question bar and composer drawn.
    func testReopeningAChatAfterAClipShowsItsRowsWhileTheServerIsSilent() {
        let app = launch(history: "ask", extra: ["KRIA_CHAT_CHOICE_QUESTION": "1", "KRIA_CHAT_UPLOADS_LAND": "1",
                                                 "KRIA_CHAT_READS_STALL": "reopened", "KRIA_SEED_PHOTO_VIDEO_COUNT": "3"],
                         arguments: ["-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"])
        defer { app.terminate() }
        guard waitForChat(app) != nil else { return }
        let message = app.staticTexts["You: Hi, how are my clips?"]
        XCTAssertTrue(message.waitForExistence(timeout: 10), "precondition: the chat's rows are drawn\n\(app.debugDescription)")
        addClip(app)
        XCTAssertTrue(app.staticTexts["1 clip · 1 video"].waitForExistence(timeout: 20), "the clip attached\n\(app.debugDescription)")

        let before = counters(app)
        openAnotherChatAndComeBack(app)
        XCTAssertTrue(message.waitForExistence(timeout: 5), "the reopened chat shows the rows it has\n\(app.debugDescription)")
        XCTAssertTrue(app.staticTexts["1 clip · 1 video"].exists, "precondition: it is the chat the clip was added to\n\(app.debugDescription)")
        var watch = DrawnWatch()
        watch.sample(app, test: self, seconds: 3, moment: "reopened, no answer from the server")
        XCTAssertGreaterThan(counters(app)["net.inFlight"] ?? 0, 0, "precondition: the first read is still waiting")
        finish(app, watch: watch, before: before)
    }

    /// The answer is on the server only: the thread kept from the last attached clip still shows the question open, and
    /// this phone saved no transcript. Until the server is heard, nothing says whether it was answered.
    func testAnAnsweredQuestionStaysReadOnlyWhileTheReopenedChatIsOffline() {
        let app = launchAskWithAnAttachedClip(reads: "reopened", savedCopy: "none")
        defer { app.terminate() }
        answerBowling(app)
        openAnotherChatAndComeBack(app)
        XCTAssertTrue(app.staticTexts["You: Hi, how are my clips?"].waitForExistence(timeout: 5), "the reopened chat shows its rows\n\(app.debugDescription)")
        XCTAssertFalse(app.staticTexts["You: Bowling"].exists, "precondition: this phone does not know the answer")
        assertBowlingStaysUnanswerable(app, seconds: 4)
        attach(app, "answered question, reopened offline")
    }

    /// The same with the saved transcript, which has the answer.
    func testASavedAnswerIsShownAndItsQuestionStaysReadOnlyWhileTheReopenedChatIsOffline() {
        let app = launchAskWithAnAttachedClip(reads: "reopened")
        defer { app.terminate() }
        answerBowling(app)
        openAnotherChatAndComeBack(app)
        XCTAssertTrue(element(app, "You: Bowling").waitForExistence(timeout: 5), "the answer comes from the saved transcript\n\(app.debugDescription)")
        assertBowlingStaysUnanswerable(app, seconds: 4)
        attach(app, "saved answer, reopened offline")
    }

    /// The older kind of question keeps its options in every transcript. They stay where they are, so the chat does not
    /// move when the server answers, but cannot be tapped before it does.
    func testAPlainQuestionsOptionsCannotBeTappedWhileTheReopenedChatIsOffline() {
        let app = launchAskWithAnAttachedClip(reads: "reopened", more: ["KRIA_CHAT_MIXED_PLAIN_ASK": "1"])
        defer { app.terminate() }
        let option = app.buttons["Bowling"]
        XCTAssertTrue(option.waitForExistence(timeout: 10) && option.isEnabled, "precondition: the options can be tapped\n\(app.debugDescription)")
        openAnotherChatAndComeBack(app)
        XCTAssertTrue(option.waitForExistence(timeout: 5), "the reopened chat shows them\n\(app.debugDescription)")
        XCTAssertFalse(option.isEnabled, "not before the server answered")
        attach(app, "plain question, reopened offline")
    }

    /// Read-only lasts until the server is heard, not until the chat is opened again: the first read is lost, the
    /// connection comes back, and the question is still open.
    func testAnOpenQuestionCanBeAnsweredAgainOnceTheConnectionIsBack() {
        let app = launchAskWithAnAttachedClip(reads: "first-drops")
        defer { app.terminate() }
        openAnotherChatAndComeBack(app)
        XCTAssertTrue(app.staticTexts["You: Hi, how are my clips?"].waitForExistence(timeout: 5), "the reopened chat shows its rows\n\(app.debugDescription)")
        XCTAssertTrue(bowling(app).waitForExistence(timeout: 20), "the question is open again once a read is answered\n\(app.debugDescription)")
        answerBowling(app)
    }

    /// The saved transcript is read off the disk after the server has answered (the creator opened "+", which reads the
    /// chat). It is the older of the two: the open question must stay answerable, though nothing after it is answered.
    func testASavedTranscriptThatIsReadAfterTheServerAnsweredChangesNothing() {
        let app = launchAskWithAnAttachedClip(reads: "after-first", savedCopy: "late")
        defer { app.terminate() }
        XCTAssertTrue(bowling(app).waitForExistence(timeout: 10), "precondition: the question is open\n\(app.debugDescription)")
        openAnotherChatAndComeBack(app)
        app.buttons["chat-attach"].tap()
        let upload = app.buttons["attach-upload"]
        XCTAssertTrue(upload.waitForExistence(timeout: 5)); upload.tap()
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 5)); photos.tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForExistence(timeout: 10), "the footage sheet is up\n\(app.debugDescription)")
        let end = Date().addingTimeInterval(30)
        while (counters(app)["chat.savedCopyReadLate"] ?? 0) == 0, Date() < end { Thread.sleep(forTimeInterval: 0.5) }
        XCTAssertEqual(counters(app)["chat.savedCopyReadLate"], 1, "precondition: the saved transcript was read after the server's answer")
        // The photo picker lies over the sheet; leaving it can close both.
        app.buttons["Cancel"].firstMatch.tap()
        let close = app.buttons["attachment-close"]
        if !close.waitForNonExistence(timeout: 5) { close.tap() }
        XCTAssertTrue(close.waitForNonExistence(timeout: 10), "back in the chat")
        XCTAssertTrue(bowling(app).waitForExistence(timeout: 5), "the question the server sent stays open\n\(app.debugDescription)")
        let until = Date().addingTimeInterval(4)
        while Date() < until {
            XCTAssertTrue(bowling(app).exists && bowling(app).isEnabled, "the question can still be answered")
            Thread.sleep(forTimeInterval: 0.5)
        }
        attach(app, "saved transcript read late")
    }

    // MARK: - The safety net (docs/reviews/kri-1846-chat-safety-net.md)

    /// The rows of an open chat go missing while a message is being written (`ChatRowLossFixture` takes them away; the
    /// cause of the real white chat is not known). They come back by themselves, the words, the keyboard and the focus
    /// stay, nothing is sent, and the question can still be answered.
    func testAChatThatLosesItsRowsShowsThemAgainAndKeepsWhatIsBeingWritten() {
        for loss in ["gone", "counted"] {
            let app = launch(history: "ask", extra: ["KRIA_CHAT_CHOICE_QUESTION": "1", "KRIA_CHAT_LOSE_ROWS": loss])
            defer { app.terminate() }
            guard let field = waitForChat(app) else { return }
            XCTAssertTrue(bowling(app).waitForExistence(timeout: 10), "precondition: the question is open\n\(app.debugDescription)")
            field.tap()
            XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
            field.typeText("Keep the market")
            Thread.sleep(forTimeInterval: 1)
            let before = counters(app)

            loseRows()
            XCTAssertTrue(wait(app, for: "chat.rowsLost", 1), "precondition (\(loss)): the rows are gone")
            attach(app, "rows lost, \(loss)")
            // SwiftUI still counts a row: the chat has to be touched before UIKit is asked.
            if loss == "counted" { dragUpInTheRoom(app) }
            XCTAssertTrue(wait(app, for: "chat.listRebuilt", 1), "\(loss): the list is built again")
            Thread.sleep(forTimeInterval: 1.5)
            attach(app, "built again, \(loss)")

            XCTAssertEqual(field.value as? String, "Keep the market", "\(loss): the words are still there")
            if loss == "gone" {
                XCTAssertTrue(app.keyboards.firstMatch.exists, "the keyboard is still up")
                field.typeText(" first")
                XCTAssertEqual(field.value as? String, "Keep the market first", "and still types into the composer")
            }
            guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
            XCTAssertGreaterThan(Self.inkFraction(in: app.screenshot().image, region: region), 0.004, "\(loss): rows are drawn")
            XCTAssertEqual(writes(counters(app)), writes(before), "\(loss): nothing was sent")
            XCTAssertEqual(delta(app, before, "chat.listRebuilt"), 1, "\(loss): once")
            XCTAssertEqual(delta(app, before, "chat.scrollViewMade"), 1, "\(loss): with a new scroll view")
            let send = app.buttons["chat-send-message"]
            app.otherElements["Conversation history"].swipeDown()
            XCTAssertTrue(send.exists)
            answerBowling(app)
        }
    }

    /// FM36: the list the safety net builds is the chat's list from then on. The jump to a question it has not drawn yet,
    /// reading back, "Latest", a send and its reply work in it as in the old one.
    func testTheListTheSafetyNetBuildsWorksInALongChat() {
        let app = launch(history: "100", extra: ["KRIA_CHAT_MIXED_EARLY_ASK": "1", "KRIA_CHAT_CHOICE_QUESTION": "1", "KRIA_CHAT_LOSE_ROWS": "gone"])
        defer { app.terminate() }
        guard let field = waitForChat(app) else { return }
        loseRows()
        XCTAssertTrue(wait(app, for: "chat.listRebuilt", 1), "the list is built again")
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertFalse(app.buttons["chat-jump-to-latest"].exists, "the chat rests at its end")
        let before = counters(app)
        let viewQuestion = app.buttons["chat-answering-question"]
        XCTAssertTrue(viewQuestion.waitForExistence(timeout: 10), "the open question is offered above the composer")
        viewQuestion.tap()
        let question = app.staticTexts["Which title should open the video?"].firstMatch
        XCTAssertTrue(question.waitForExistence(timeout: 5), "the question's row is drawn")
        Thread.sleep(forTimeInterval: 2)
        guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        XCTAssertTrue(region.insetBy(dx: 0, dy: -8).intersects(question.frame), "the question \(question.frame) rests in the chat \(region)")
        let latest = app.buttons["chat-jump-to-latest"]
        XCTAssertTrue(latest.waitForExistence(timeout: 5)); latest.tap()
        XCTAssertTrue(latest.waitForNonExistence(timeout: 5), "back at the end")
        var watch = DrawnWatch()
        sendWithKeyboardUp("Make it shorter and end on the sunset", field: field, app: app, watch: &watch)
        finish(app, watch: watch, before: before)
        XCTAssertEqual(delta(app, before, "chat.listRebuilt"), 0, "built once, never again")
    }

    /// FM48: someone reads further up and the first thing on screen is the "Thought for 3s" under their own message, which is
    /// above the screen. After the list is built again it is where it was.
    func testAReaderAtTheThoughtsUnderAMessageStaysThere() {
        let app = launch(history: "100", extra: ["KRIA_CHAT_MIXED_THOUGHTS": "1", "KRIA_CHAT_LOSE_ROWS": "gone"])
        defer { app.terminate() }
        guard waitForChat(app) != nil, let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        let chat = app.otherElements["Conversation history"]
        chat.swipeDown(); chat.swipeDown()
        Thread.sleep(forTimeInterval: 1)
        let thoughts = app.buttons.matching(identifier: "thought-summary-toggle")
        /// Those on screen, from the top.
        func onScreen() -> [CGFloat] {
            thoughts.allElementsBoundByIndex.map(\.frame.minY).filter { region.minY - 10...region.maxY ~= $0 }.sorted()
        }
        // The message above them ends 20 pt higher: under the header.
        let target = region.minY + 2
        // A scroll view takes the first points of a pull for itself. How many is seen in the pull before.
        var slop: CGFloat = 10
        for _ in 0..<6 {
            guard let first = onScreen().first else { chat.swipeDown(velocity: .slow); Thread.sleep(forTimeInterval: 1); continue }
            let up = first - target
            if abs(up) <= 6 { break }
            // Too short a pull is a tap: first away from there, then back.
            let by = up < 60 ? -120 : min(up, region.height - 100)
            let from = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: region.minX + 30, dy: by > 0 ? region.maxY - 30 : region.minY + 30))
            // Left of the "Latest" pill, slowly, and held at the end, so the chat does not go on by itself.
            from.press(forDuration: 0.05, thenDragTo: from.withOffset(CGVector(dx: 0, dy: -by - (by > 0 ? slop : -slop))),
                       withVelocity: 150, thenHoldForDuration: 0.3)
            Thread.sleep(forTimeInterval: 0.7)
            if by > 0, let now = onScreen().first, abs(first - by - now) < 30 { slop += now - (first - by) }
        }
        guard let before = onScreen().first else { return XCTFail("precondition: thoughts on screen\n\(app.debugDescription)") }
        XCTAssertEqual(before, target, accuracy: 9, "precondition: they are the first thing on screen")
        XCTAssertTrue(app.buttons["chat-jump-to-latest"].exists, "precondition: further up")
        attach(app, "reading")
        loseRows()
        XCTAssertTrue(wait(app, for: "chat.listRebuilt", 1), "the list is built again")
        Thread.sleep(forTimeInterval: 2.5)
        attach(app, "built again")
        XCTAssertEqual(onScreen().first ?? 0, before, accuracy: 3, "the same thoughts at the same height")
    }

    /// FM50: a chat about a year recap hides its live stage card, and that card is the only row a new one has. An empty chat
    /// is not a white one: nothing is reported or built again, and the one new list a chat gets is still there for the
    /// moment its rows do go missing.
    func testANewRecapChatIsEmptyNotWhite() {
        // No seeded messages: every new chat starts with the server's own first two events.
        let app = launch(history: "", extra: ["KRIA_CHAT_FORMAT_PROMPT": "1", "KRIA_RECAP_CHAT_REPLAY": "1", "KRIA_CHAT_LOSE_ROWS": "gone"])
        defer { app.terminate() }
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20), "a painted chat comes first\n\(app.debugDescription)")
        Thread.sleep(forTimeInterval: 2)
        let before = counters(app)
        app.buttons["Open projects"].tap()
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 10)); recap.tap()
        let ask = app.buttons["recap-chat"]
        XCTAssertTrue(ask.waitForExistence(timeout: 10)); ask.tap()
        XCTAssertTrue(app.buttons["Remove recap from chat"].waitForExistence(timeout: 20), "the recap's chat opens\n\(app.debugDescription)")
        Thread.sleep(forTimeInterval: 4)
        attach(app, "new recap chat")
        guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        XCTAssertLessThan(Self.inkFraction(in: app.screenshot().image, region: region), 0.0005, "precondition: the new chat shows nothing")
        XCTAssertEqual(delta(app, before, "chat.blankViewport"), 0, "an empty chat counted as a blank one")
        XCTAssertEqual(delta(app, before, "chat.listRebuilt"), 0, "an empty chat was built again")

        send("Make a recap with the video between two photos.", field: app.textFields["Message Kria"], app: app)
        XCTAssertTrue(app.buttons["review-recap"].waitForExistence(timeout: 20), "the reply lands\n\(app.debugDescription)")
        Thread.sleep(forTimeInterval: 1)
        // A list that was built again already would lose nothing below.
        XCTAssertEqual(delta(app, before, "chat.listRebuilt"), 0, "precondition: still the first list")
        loseRows()
        XCTAssertTrue(wait(app, for: "chat.rowsLost", 1), "precondition: the rows are gone")
        XCTAssertTrue(wait(app, for: "chat.listRebuilt", 1), "the list is built again")
        Thread.sleep(forTimeInterval: 1.5)
        attach(app, "built again")
        guard let room = chatRegion(app) else { return XCTFail("the chat is on screen") }
        XCTAssertGreaterThan(Self.inkFraction(in: app.screenshot().image, region: room), 0.004, "its rows are drawn")

        // Without the recap the stage card is back and counts again.
        let blanks = counters(app)
        app.buttons["Remove recap from chat"].tap()
        XCTAssertTrue(app.buttons["format-montage"].waitForExistence(timeout: 10), "the stage card is drawn\n\(app.debugDescription)")
        Thread.sleep(forTimeInterval: 2)
        XCTAssertEqual(delta(app, blanks, "chat.blankViewport"), 0, "nothing blank about it")
        XCTAssertEqual(delta(app, before, "chat.listRebuilt"), 1, "built again once")
    }

    /// Requests that change something on the server.
    private func writes(_ counters: [String: Int]) -> [String: Int] {
        counters.filter { $0.key.hasPrefix("net ") && !$0.key.hasPrefix("net GET ") }
    }

    private func loseRows() {
        CFNotificationCenterPostNotification(CFNotificationCenterGetDarwinNotifyCenter(),
                                             CFNotificationName("com.kria.app.test.lose-chat-rows" as CFString), nil, nil, true)
    }

    /// A swipe that begins and ends in the part of the chat a creator can see. `swipeUp` begins near the middle of the
    /// screen: with the keyboard up that is where "View question" and the composer are, and on an iPhone 14 the chat was
    /// never touched.
    private func dragUpInTheRoom(_ app: XCUIApplication) {
        guard let region = chatRegion(app) else { return XCTFail("the chat is on screen") }
        func point(_ part: CGFloat) -> XCUICoordinate {
            app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: region.midX, dy: region.minY + region.height * part))
        }
        point(0.8).press(forDuration: 0.02, thenDragTo: point(0.3))
    }

    private func wait(_ app: XCUIApplication, for counter: String, _ value: Int) -> Bool {
        let end = Date().addingTimeInterval(20)
        while Date() < end {
            if (counters(app)[counter] ?? 0) >= value { return true }
            Thread.sleep(forTimeInterval: 0.3)
        }
        return false
    }

    // MARK: - Steps

    /// A chat with an open question whose last clip was attached here, so the app keeps that thread (KRI-1846).
    private func launchAskWithAnAttachedClip(reads: String, savedCopy: String? = nil, more: [String: String] = [:]) -> XCUIApplication {
        var extra = ["KRIA_CHAT_CHOICE_QUESTION": "1", "KRIA_CHAT_UPLOADS_LAND": "1", "KRIA_CHAT_READS_STALL": reads,
                     "KRIA_SEED_PHOTO_VIDEO_COUNT": "3"]
        extra["KRIA_CHAT_SAVED_COPY"] = savedCopy
        extra.merge(more) { $1 }
        let app = launch(history: "ask", extra: extra, arguments: ["-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"])
        guard waitForChat(app) != nil else { return app }
        addClip(app)
        XCTAssertTrue(app.staticTexts["1 clip · 1 video"].waitForExistence(timeout: 20), "the clip attached\n\(app.debugDescription)")
        return app
    }

    private func bowling(_ app: XCUIApplication) -> XCUIElement { app.buttons["choice-option-bowling"] }

    /// Taps the first option of the open question and waits for the server to have it, and for the phone to save it.
    private func answerBowling(_ app: XCUIApplication) {
        XCTAssertTrue(bowling(app).waitForExistence(timeout: 10), "precondition: the question is open\n\(app.debugDescription)")
        bowling(app).tap()
        XCTAssertTrue(element(app, "clip-order-strip").waitForExistence(timeout: 20), "the server took the answer and replied\n\(app.debugDescription)")
        Thread.sleep(forTimeInterval: 2)
    }

    private func assertBowlingStaysUnanswerable(_ app: XCUIApplication, seconds: TimeInterval) {
        let end = Date().addingTimeInterval(seconds)
        repeat {
            XCTAssertFalse(bowling(app).exists && bowling(app).isEnabled, "a question that may be answered already offers no answers offline")
            Thread.sleep(forTimeInterval: 0.5)
        } while Date() < end
        XCTAssertGreaterThan(counters(app)["net.inFlight"] ?? 0, 0, "precondition: the server is still silent")
    }

    /// Adds the first video of the photo library to the chat, as a creator does.
    private func addClip(_ app: XCUIApplication) {
        app.buttons["chat-attach"].tap()
        let upload = app.buttons["attach-upload"]
        XCTAssertTrue(upload.waitForExistence(timeout: 5)); upload.tap()
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 5)); photos.tap()
        let tile = app.pickerVideos.firstMatch
        let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        let end = Date().addingTimeInterval(40)
        var promptSeen = false // PROBE ONLY
        while !tile.exists, Date() < end {
            if prompt.exists, !promptSeen { promptSeen = true; print("KRIPICKER-TEST photos prompt buttons=\(prompt.buttons.allElementsBoundByIndex.map { $0.label })") }
            if prompt.exists, prompt.buttons.count == 3 { prompt.buttons.element(boundBy: 1).tap() }
            Thread.sleep(forTimeInterval: 0.2)
        }
        print("KRIPICKER-TEST after wait tile=\(tile.exists) promptSeen=\(promptSeen) promptNow=\(prompt.exists) kriaSheet=\(app.buttons["photos-picker-done"].exists)")
        XCTAssertTrue(tile.exists, app.debugDescription); app.tapPickerImage(tile)
        app.buttons["photos-picker-done"].tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 15), "back in the chat")
    }

    /// The chat view goes away and is built again: a new chat is opened, then the first one from the drawer.
    private func openAnotherChatAndComeBack(_ app: XCUIApplication) {
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5)); newChat.tap()
        XCTAssertNotNil(waitForChat(app))
        app.buttons["Open projects"].tap()
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let rows = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Untitled video, "))
        let other = (0..<rows.count).map { rows.element(boundBy: $0) }.first { !$0.isSelected }
        XCTAssertNotNil(other, app.debugDescription); other?.tap()
        XCTAssertTrue(app.textFields["Message Kria"].waitForExistence(timeout: 10))
        Thread.sleep(forTimeInterval: 1)
    }

    private func launch(history: String, extra: [String: String] = [:], arguments: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        // English labels whatever language the shared simulator was left in.
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"] + arguments
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2",
            "KRIA_CHAT_MIXED_HISTORY": history,
            // The send is answered with the clip-order draft, its strip and the create card (the 2240 shape).
            "KRIA_CHAT_CLIP_ORDER": "1",
            // The answer takes a moment, as on a network, so the chat is watched before and after it lands.
            "KRIA_CHAT_SEND_DELAY": "2",
            "KRIA_PERF_COUNTERS": "1",
            "UI_TEST_REDUCE_MOTION": "0",
        ]
        app.launchEnvironment.merge(extra) { _, new in new }
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        return app
    }

    private func waitForChat(_ app: XCUIApplication) -> XCUIElement? {
        let field = app.textFields["Message Kria"]
        guard field.waitForExistence(timeout: 20) else {
            XCTFail("the chat opens with its composer\n\(app.debugDescription)")
            return nil
        }
        XCTAssertTrue(app.otherElements["Conversation history"].waitForExistence(timeout: 10))
        // The seeded rows load and the chat settles at its end.
        Thread.sleep(forTimeInterval: 2)
        attach(app, "chat opened")
        return field
    }

    private func sendWithKeyboardUp(_ text: String, field: XCUIElement, app: XCUIApplication, watch: inout DrawnWatch) {
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        watch.sample(app, test: self, seconds: 1.5, moment: "keyboard up")
        field.typeText(text)
        let send = app.buttons["chat-send-message"]
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: send)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 5), .completed, "Send is enabled once the message is typed")
        send.tap()
        // The keyboard stays up: this is the moment the phones went white.
        watch.sample(app, test: self, seconds: 2.5, moment: "sending")
        let create = app.buttons["Create this video"]
        XCTAssertTrue(create.waitForExistence(timeout: 20), "the draft's create card lands\n\(app.debugDescription)")
        watch.sample(app, test: self, seconds: 4, moment: "cards landed")
    }

    /// Types and sends with the keyboard up, as on the phone (the composer keeps its focus after a send).
    private func send(_ text: String, field: XCUIElement, app: XCUIApplication) {
        if !app.keyboards.firstMatch.exists {
            field.tap()
            XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        }
        field.typeText(text)
        let send = app.buttons["chat-send-message"]
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: send)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 10), .completed, "Send is enabled once the message is typed")
        send.tap()
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    private func finish(_ app: XCUIApplication, watch: DrawnWatch, before: [String: Int]) {
        let after = counters(app)
        XCTAssertFalse(after.isEmpty, "the app's counters can be read: a missing one counts as 0 below")
        let blank = (after["chat.blankViewport"] ?? 0) - (before["chat.blankViewport"] ?? 0)
        print("KRI-1846 \(name) samples=\(watch.samples) blankStretches=\(watch.blankStretches) blankSingles=\(watch.singles) "
              + "detector=\(blank) coverOverRows=\(after["chat.main.coverOverRows"] ?? 0) squeezed=\(delta(after, before, "chat.squeezedLayout")) "
              + "scrollToEnd=\(delta(after, before, "chat.scrollToEnd")) maxStallMs=\(after["main.maxStallMs"] ?? -1)")
        XCTAssertEqual(watch.blankStretches, [], "the chat showed no rows between the header and the composer")
        XCTAssertEqual(blank, 0, "the app's blank detector fired \(blank) times")
        // The furthest it reached since launch: a frame or two is too short for a screenshot to catch.
        XCTAssertEqual(after["chat.main.coverOverRows"] ?? 0, 0, "the paper behind the composer lay over the rows (pt)")
    }

    // MARK: - Reading the screen

    /// Samples the visible chat (below the header, above the composer and the Latest pill) for ink, the way the creator
    /// would see it. Two blank samples in a row (about 0.7 s) are a blank stretch; one alone is kept for the log.
    @MainActor private struct DrawnWatch {
        private(set) var samples = 0
        private(set) var blankStretches: [String] = []
        private(set) var singles = 0
        private var run = 0

        mutating func sample(_ app: XCUIApplication, test: ChatBlankViewportUITests, seconds: TimeInterval, moment: String) {
            let end = Date().addingTimeInterval(seconds)
            repeat {
                guard let region = test.chatRegion(app) else { continue }
                let shot = app.screenshot()
                let ink = ChatBlankViewportUITests.inkFraction(in: shot.image, region: region)
                samples += 1
                if ink < 0.004 {
                    run += 1
                    if run == 1 { test.attach(shot, "blank? \(moment) ink \(ink)") }
                    if run == 2 { blankStretches.append("\(moment) (ink \(ink), region \(region))") }
                } else {
                    if run == 1 { singles += 1 }
                    run = 0
                }
            } while Date() < end
        }
    }

    /// The strip of chat a creator reads: under the header, above the composer bar (and its answering capsule or waiting
    /// bar), minus the band the Latest pill and the bottom fade use.
    fileprivate func chatRegion(_ app: XCUIApplication) -> CGRect? {
        let header = app.buttons["workspace-menu-toggle"]
        guard header.exists, let bottom = composerTop(app) else { return nil }
        let top = header.frame.maxY + 8
        let region = CGRect(x: 16, y: top, width: app.frame.width - 32, height: bottom - 76 - top)
        return region.height > 40 ? region : nil
    }

    fileprivate func composerTop(_ app: XCUIApplication) -> CGFloat? {
        let field = app.textFields["Message Kria"]
        guard field.exists else { return nil }
        var top = field.frame.minY
        let capsule = app.buttons["chat-answering-question"]
        if capsule.exists { top = min(top, capsule.frame.minY) }
        // Steer now: a message sent while Kria works waits in a bar on top of the input box; its words are not the chat.
        let waiting = app.descendants(matching: .any)["chat-waiting-bar"].firstMatch
        if waiting.exists { top = min(top, waiting.frame.minY) }
        return top - 8
    }

    fileprivate func attach(_ app: XCUIApplication, _ name: String) { attach(app.screenshot(), name) }

    fileprivate func attach(_ shot: XCUIScreenshot, _ name: String) {
        let attachment = XCTAttachment(screenshot: shot)
        attachment.name = "KRI-1846 \(name)"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// The app's DEBUG perf counters (`KRIA_PERF_COUNTERS=1`), read from their invisible label.
    private func counters(_ app: XCUIApplication) -> [String: Int] {
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { return [:] }
        var result: [String: Int] = [:]
        for line in probe.label.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1)
            if parts.count == 2, let value = Int(parts[1]) { result[String(parts[0])] = value }
        }
        return result
    }

    private func delta(_ app: XCUIApplication, _ before: [String: Int], _ key: String) -> Int {
        delta(counters(app), before, key)
    }

    private func delta(_ after: [String: Int], _ before: [String: Int], _ key: String) -> Int {
        (after[key] ?? 0) - (before[key] ?? 0)
    }

    /// Share of pixels in `region` (points) darker than the paper behind the chat.
    fileprivate static func inkFraction(in image: UIImage, region: CGRect) -> Double {
        guard let cgImage = image.cgImage else { return 0 }
        let scale = image.scale
        let pixels = CGRect(x: region.minX * scale, y: region.minY * scale, width: region.width * scale, height: region.height * scale)
            .integral.intersection(CGRect(x: 0, y: 0, width: cgImage.width, height: cgImage.height))
        guard pixels.width > 0, pixels.height > 0, let cropped = cgImage.cropping(to: pixels) else { return 0 }
        let width = cropped.width, height = cropped.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        guard let context = CGContext(data: &bytes, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return 0 }
        context.draw(cropped, in: CGRect(x: 0, y: 0, width: width, height: height))
        var dark = 0
        for index in stride(from: 0, to: bytes.count, by: 4) {
            let luminance = 0.299 * Double(bytes[index]) + 0.587 * Double(bytes[index + 1]) + 0.114 * Double(bytes[index + 2])
            if luminance < 150 { dark += 1 }
        }
        return Double(dark) / Double(width * height)
    }
}
