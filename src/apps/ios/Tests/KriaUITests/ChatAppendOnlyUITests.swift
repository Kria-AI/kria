import XCTest

/// The chat only grows at the bottom: a row keeps the place it first showed at, and every new row lands below the
/// rows already drawn. `KRIA_PERF_COUNTERS=1` mounts the app's `chat.rowMoved` count, raised by any rebuild that moved
/// a row or put a new one above one already there.
///
/// Failure modes pinned here: a steered message drawn above rows that came before it; a held ask drawn above the
/// creator's answer that released it; any row moving while turns, asks and cards change.
@MainActor
final class ChatAppendOnlyUITests: XCTestCase {
    private static let typedRequest = "Make it about the sunset, slow and warm"
    private static let stopLine = "Stopped. Working on your newer message instead."

    override func setUp() {
        continueAfterFailure = false
    }

    /// The message is sent while Kria plans the first turn; that turn's reply arrives after it, then the creator steers.
    func testSteeredMessageJoinsTheChatAtTheBottom() {
        let app = launch(["KRIA_CHAT_STEER_NOW": "late_reply"])
        XCTAssertTrue(element(app, "chat-thinking").waitForExistence(timeout: 10), "Kria is working on the first message")
        send(app, Self.typedRequest)
        XCTAssertTrue(element(app, "chat-waiting-bar").waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 20), "the first turn's card arrives while the message waits")
        let steer = app.buttons["chat-steer-now"]
        XCTAssertTrue(steer.waitForExistence(timeout: 10))

        steer.tap()

        let stop = app.staticTexts[Self.stopLine]
        XCTAssertTrue(stop.waitForExistence(timeout: 10))
        let bubble = app.staticTexts["You: \(Self.typedRequest)"]
        XCTAssertTrue(bubble.waitForExistence(timeout: 10), "the steered message joins the chat")
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 20), "the steered message's card arrives")
        let firstReply = app.staticTexts.matching(identifier: "Kria: Your draft is ready for review.").allElementsBoundByIndex
            .map(\.frame.minY).min() ?? app.staticTexts["Kria: Your draft is ready for review."].frame.minY
        XCTAssertGreaterThan(bubble.frame.minY, firstReply, "the message joins below the reply that came while it waited")
        XCTAssertLessThan(bubble.frame.minY, stop.frame.minY, "and above what Kria said about it")
        attach(app, "append-only-steered-message")
        assertNoRowMoved(app)
    }

    func testTypedAnswerKeepsTheNextAskBelowIt() {
        let app = launch(["KRIA_CHAT_ASK_SEQUENCE": "1"])
        XCTAssertTrue(element(app, "choice-card").waitForExistence(timeout: 20), "the first ask is drawn")
        let field = app.textFields["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        field.tap()
        field.typeText("Short, with the date")
        app.buttons["chat-send-message"].tap()

        let moments = element(app, "moment-order-card")
        XCTAssertTrue(moments.waitForExistence(timeout: 15), "the typed answer opens the next ask")
        // The typed answer is drawn as the choice card's answer, not as a second bubble.
        let answer = element(app, "choice-card-answered")
        XCTAssertTrue(answer.waitForExistence(timeout: 10))
        XCTAssertGreaterThan(moments.frame.minY, answer.frame.maxY, "the ask the answer released shows below the answer")
        let reply = app.staticTexts["Kria: Got it. received[text]"]
        XCTAssertTrue(reply.waitForExistence(timeout: 10))
        XCTAssertGreaterThan(reply.frame.minY, moments.frame.minY, "Kria's reply to the answer lands below the released ask")
        attach(app, "append-only-ask-after-answer")
        assertNoRowMoved(app)
    }

    // MARK: - Helpers

    private func launch(_ environment: [String: String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_PERF_COUNTERS"] = "1"
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launchEnvironment.merge(environment) { _, new in new }
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20))
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.buttons["drawer-new-chat"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 5), .completed)
        app.chooseFormat("montage")
        let sendClips = app.buttons["Send clips"]
        XCTAssertTrue(sendClips.waitForExistence(timeout: 5))
        sendClips.tap()
        return app
    }

    private func send(_ app: XCUIApplication, _ text: String) {
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        composer.typeText(text)
        let send = app.buttons["Send message"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        XCTAssertTrue(eventually(timeout: 5) { send.isEnabled })
        send.tap()
    }

    private func assertNoRowMoved(_ app: XCUIApplication) {
        let counts = counters(app)
        XCTAssertNotNil(counts["timeline.build"], "the probe reads the chat's counters")
        XCTAssertNil(counts["chat.rowMoved"], "no row moved or landed above one already drawn")
    }

    private func counters(_ app: XCUIApplication) -> [String: Int] {
        var result: [String: Int] = [:]
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { XCTFail("the perf-counters probe is mounted"); return result }
        for line in probe.label.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1)
            if parts.count == 2, let value = Int(parts[1]) { result[String(parts[0])] = value }
        }
        return result
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    private func eventually(timeout: TimeInterval = 3, _ condition: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        return true
    }
}
