import XCTest

/// KRI-1846: what is picked or typed inside a card and not sent yet, when the chat's safety net builds the list again.
/// Every test takes the rows away on purpose (`ChatRowLossFixture`), waits for the new list, and checks three things: the
/// answer is still on the card, nothing but reads went to the server meanwhile, and what the server gets when it is sent is
/// that answer, once.
///
/// Failure modes: FM41 to FM45 in docs/reviews/kri-1846-chat-safety-net.md. A scene's words are in `SceneChatUITests`.
@MainActor
final class ChatCardDraftUITests: XCTestCase {
    /// What had been sent when the list was built again.
    private var sent: [String: Int] = [:]

    override func setUp() { continueAfterFailure = false }

    func testPickedClips() {
        let app = ask(["KRIA_CHAT_CLIP_QUESTION": "1"], card: "clip-card")
        app.buttons["clip-choose"].tap()
        let first = app.buttons["clip-select-dodgeball-fixture-clip"]
        XCTAssertTrue(first.waitForExistence(timeout: 5))
        first.tap()
        app.segmentedControls["clip-category-picker"].buttons.element(boundBy: 1).tap()
        let football = app.buttons["clip-select-football-fixture-clip-4"]
        XCTAssertTrue(football.waitForExistence(timeout: 5))
        football.tap()
        app.buttons["clip-sheet-close"].tap()
        XCTAssertTrue(element(app, "clip-sheet").waitForNonExistence(timeout: 5))
        let picked = app.staticTexts["clip-progress-dodgeball"].label
        XCTAssertEqual(picked, "Dodgeball · 2 of 3 selected", "precondition")

        loseTheRows(app, card: "clip-card")
        XCTAssertEqual(app.staticTexts["clip-progress-dodgeball"].label, picked)
        reveal(app.buttons["clip-choose"], in: app).tap()
        XCTAssertTrue(app.buttons["clip-done"].waitForExistence(timeout: 5))
        if !app.buttons["clip-done"].label.contains("Done") { app.segmentedControls["clip-category-picker"].buttons.element(boundBy: 1).tap() }
        app.buttons["clip-done"].tap()
        assertReceived(app, "dodgeball=fixture-clip+fixture-clip-2;football=fixture-clip-4")
    }

    /// FM45: the keyboard is on the card's own field when the rows go.
    func testWordsTypedIntoTheStoryRows() {
        let app = ask(["KRIA_CHAT_CHOICE_QUESTION": "story"], card: "choice-card")
        type("Christmas market with Deniz", into: "choice-row-p1", app)
        type("The match", into: "choice-row-p3", app)

        loseTheRows(app, card: "choice-card")
        XCTAssertEqual(element(app, "choice-row-p1").value as? String, "Christmas market with Deniz")
        XCTAssertEqual(element(app, "choice-row-p3").value as? String, "The match")
        reveal(app.buttons["choice-rows-send"], in: app).tap()
        assertReceived(app, "choice[told] rows[p1=Christmas market with Deniz;p3=The match]")
    }

    func testAnAnswerThatCouldNotBeSent() {
        let app = ask(["KRIA_CHAT_CHOICE_QUESTION": "refuse-first"], card: "choice-card")
        reveal(app.buttons["choice-option-chronological"], in: app).tap()
        XCTAssertTrue(app.buttons["answer-try-again"].waitForExistence(timeout: 15), "precondition: the first answer is refused")

        loseTheRows(app, card: "choice-card")
        XCTAssertTrue(element(app, "answer-send-failed").exists, "the card still says so")
        reveal(app.buttons["answer-try-again"], in: app).tap()
        assertReceived(app, "choice[chronological]")
    }

    func testALookOverMyClipThatCouldNotBeSent() { aStyle("KRI1660IntroLookMontage.json") }

    func testATextStyleThatCouldNotBeSent() { aStyle("KRI1582DesignPicker.json") }

    /// A tapped still is sent at once, so what is there to lose is a send that was refused.
    private func aStyle(_ fixture: String) {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/\(fixture)").path
        let app = ask(["KRIA_CHAT_DESIGN_PICKER": "1", "KRIA_CHAT_DESIGN_PICKER_FIXTURE": path, "KRIA_EDITOR_FIXTURE": "1",
                       "KRIA_CHAT_CHOICE_QUESTION": "refuse-first"], card: "choice-card")
        let still = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'choice-option-'")).element(boundBy: 1)
        XCTAssertTrue(still.waitForExistence(timeout: 10))
        let id = still.identifier
        reveal(still, in: app).tap()
        XCTAssertTrue(app.buttons["answer-try-again"].waitForExistence(timeout: 15), "precondition: the first answer is refused")

        loseTheRows(app, card: "choice-card")
        XCTAssertTrue(element(app, "answer-send-failed").exists, "the card still says so")
        XCTAssertTrue(app.buttons[id].isSelected, "with the same one selected")
        reveal(app.buttons["answer-try-again"], in: app).tap()
        assertReceived(app, "design[\(id.dropFirst("choice-option-".count))]")
    }

    /// The switch starts on. Lost, "Create" would cut speech the creator had decided to keep.
    func testSpeechCleanUpSwitchedOff() {
        let app = ask(["KRIA_CHAT_SPEECH_CLEANUP": "requested"], card: nil)
        // The card gives its own identifier to everything inside it, so these are found by their words.
        let cleanUp = app.switches.matching(NSPredicate(format: "label BEGINSWITH 'Clean up speech'")).firstMatch
        XCTAssertTrue(cleanUp.waitForExistence(timeout: 20))
        XCTAssertEqual(cleanUp.value as? String, "1", "precondition: on, as asked in the chat")
        reveal(cleanUp, in: app).coordinate(withNormalizedOffset: CGVector(dx: 0.93, dy: 0.5)).tap()
        XCTAssertEqual(cleanUp.value as? String, "0", "precondition")

        loseTheRows(app, cleanUp)
        XCTAssertEqual(cleanUp.value as? String, "0")
        reveal(app.buttons["Create this video"], in: app).tap()
        assertReceived(app, "cleanup[keep_original]")
    }

    func testKeptFacts() {
        let app = ask(["KRIA_CHAT_RESEARCH_SELECTION": "1"], card: "research-selection-card")
        reveal(app.buttons["research-fact-1"], in: app).tap()
        XCTAssertTrue(app.buttons["Use 2 of 3"].waitForExistence(timeout: 5))

        loseTheRows(app, card: "research-selection-card")
        XCTAssertFalse(app.buttons["research-fact-1"].isSelected)
        XCTAssertTrue(app.buttons["research-fact-0"].isSelected)
        reveal(app.buttons["Use 2 of 3"], in: app).tap()
        let receipt = element(app, "research-selection-receipt")
        XCTAssertTrue(receipt.waitForExistence(timeout: 15))
        XCTAssertEqual(receipt.label, "You kept 2 of 3 facts")
    }

    func testAPartOfTheSong() {
        let app = ask(["KRIA_CHAT_SONG_RANGE_Q": "1"], card: "song-range-card")
        reveal(app.buttons["song-range-card-use"], in: app)
        wheel(app, "song-range-card-from").adjust(toPickerWheelValue: "0:40")
        wheel(app, "song-range-card-to").adjust(toPickerWheelValue: "1:20")

        loseTheRows(app, card: "song-range-card")
        XCTAssertEqual(wheel(app, "song-range-card-from").value as? String, "0:40")
        XCTAssertEqual(wheel(app, "song-range-card-to").value as? String, "1:20")
        reveal(app.buttons["song-range-card-use"], in: app).tap()
        assertReceived(app, "range[40-80]")
    }

    func testTheOrderOfMoments() {
        let app = ask(["KRIA_CHAT_MOMENT_ORDER": "1"], card: "moment-order-card")
        let handle = reveal(element(app, "moment-order-handle-m-tray"), in: app)
        handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(forDuration: 0.1, thenDragTo: handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 3.4)))
        reveal(app.buttons["moment-order-skip-m-tray"], in: app).tap()
        reveal(app.buttons["moment-order-delegate-m-wave"], in: app).tap()
        let order = "m-wave,m-tray,m-bite"
        XCTAssertEqual(element(app, "moment-order-list").value as? String, order, "precondition")

        loseTheRows(app, card: "moment-order-card")
        XCTAssertEqual(element(app, "moment-order-list").value as? String, order)
        let send = reveal(app.buttons["moment-order-send"], in: app)
        XCTAssertTrue(send.isEnabled, "every moment still has its answer")
        send.tap()
        assertReceived(app, "moments[m-wave:delegate|m-tray:")
    }

    func testABoxAroundAnObject() {
        let app = ask(["KRIA_CHAT_MARK_OBJECT": "1"], card: "object-mark-card")
        let box = element(app, "object-mark-rect")
        XCTAssertTrue(box.waitForExistence(timeout: 10))
        reveal(app.buttons["object-mark-send"], in: app)
        let start = box.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: -30, dy: 40)))
        let drawn = box.value as? String ?? ""
        XCTAssertNotEqual(drawn, "0.2500,0.4000,0.7500,0.7000", "precondition: the box moved")

        loseTheRows(app, card: "object-mark-card")
        XCTAssertTrue(box.waitForExistence(timeout: 10), "the clip's frame loads again")
        XCTAssertEqual(box.value as? String, drawn)
        reveal(app.buttons["object-mark-send"], in: app).tap()
        assertReceived(app, "mark[plate|fixture-clip|0.0|\(drawn)]")
    }

    func testTheOrderOfClipsOnASong() {
        let app = ask(["KRIA_CHAT_SONG_ORDER": "list"], card: "song-order-card")
        reveal(app.buttons["song-order-down-fixture-clip"], in: app).tap()
        XCTAssertTrue(app.buttons["song-order-take-fixture-clip"].label.contains("position 2 of 4"), "precondition")

        loseTheRows(app, card: "song-order-card")
        XCTAssertTrue(app.buttons["song-order-take-fixture-clip"].label.contains("position 2 of 4"))
        reveal(app.buttons["song-order-use"], in: app).tap()
        assertReceived(app, "order[fixture-clip-2+fixture-clip+fixture-clip-3+fixture-clip-4]")
    }

    func testAClipPlacedOnTheSong() {
        let app = ask(["KRIA_CHAT_SONG_ORDER": "1"], card: "song-timeline-card")
        reveal(app.buttons["song-timeline-tray-fixture-clip-3"], in: app).tap()
        reveal(app.buttons["song-timeline-action-here"], in: app).tap()
        let placed = app.buttons["song-timeline-block-fixture-clip-3"]
        XCTAssertTrue(placed.waitForExistence(timeout: 5), "precondition")
        let place = placed.label

        loseTheRows(app, card: "song-timeline-card")
        XCTAssertTrue(placed.waitForExistence(timeout: 5))
        XCTAssertEqual(placed.label, place)
        XCTAssertFalse(app.buttons["song-timeline-tray-fixture-clip-3"].exists)
        reveal(app.buttons["song-timeline-use"], in: app).tap()
        assertReceived(app, "fixture-clip-3@")
    }

    func testAJokeBeingChanged() {
        let app = ask(["KRIA_CHAT_CUTAWAY": "1", "KRIA_CHAT_CUTAWAY_JOKE": "1"], card: nil)
        let create = app.buttons["Create this video"]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        let change = app.buttons["joke-change"]
        XCTAssertTrue(change.waitForExistence(timeout: 40), "the chat offers the joke once the video is ready")
        reveal(change, in: app).tap()
        let object = app.textFields.matching(identifier: "joke-object").firstMatch
        XCTAssertTrue(object.waitForExistence(timeout: 5))
        object.tap()
        object.typeText("s")
        let words = object.value as? String ?? ""
        XCTAssertFalse(words.isEmpty)

        loseTheRows(app, card: "joke-object")
        XCTAssertEqual(object.value as? String, words)
        reveal(app.buttons["joke-save"], in: app).tap()
        XCTAssertTrue(app.buttons["joke-approve"].waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "joke-idea").label.contains(words), "her words were saved: \(element(app, "joke-idea").label)")
    }

    // MARK: - Steps

    /// A new montage chat whose clips are sent, up to the question `card`.
    private func ask(_ environment: [String: String], card: String?) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_CHAT_LOSE_ROWS": "gone",
                                 "KRIA_PERF_COUNTERS": "1", "UI_TEST_REDUCE_MOTION": "1"].merging(environment) { $1 }
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20))
        app.chooseFormat("montage")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        if let card { XCTAssertTrue(element(app, card).waitForExistence(timeout: 20), "the question is asked") }
        return app
    }

    /// Takes the rows away and waits for the new list. Nothing may be sent by it.
    private func loseTheRows(_ app: XCUIApplication, card: String) { loseTheRows(app, element(app, card)) }

    private func loseTheRows(_ app: XCUIApplication, _ card: XCUIElement) {
        Thread.sleep(forTimeInterval: 1)
        attach(app, "before")
        let before = counters(app)
        XCTAssertFalse(before.isEmpty, "the app's counters can be read")
        XCTAssertEqual(before["chat.listRebuilt"] ?? 0, 0, "precondition: a healthy chat")
        CFNotificationCenterPostNotification(CFNotificationCenterGetDarwinNotifyCenter(),
                                             CFNotificationName("com.kria.app.test.lose-chat-rows" as CFString), nil, nil, true)
        // By the app's own count: the card is gone for about a second, which one slow look at the screen can miss.
        for step in ["chat.rowsLost", "chat.listRebuilt"] {
            let end = Date().addingTimeInterval(20)
            while (counters(app)[step] ?? 0) == 0, Date() < end { Thread.sleep(forTimeInterval: 0.3) }
            XCTAssertEqual(counters(app)[step], 1, step)
        }
        XCTAssertTrue(card.waitForExistence(timeout: 20), "the new list has the card")
        Thread.sleep(forTimeInterval: 1.5)
        attach(app, "built again")
        let after = counters(app)
        XCTAssertEqual(after["chat.listRebuilt"], 1)
        sent = writes(after)
        XCTAssertEqual(sent, writes(before), "nothing was sent")
    }

    private func assertReceived(_ app: XCUIApplication, _ answer: String) {
        let echo = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", answer)).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 15), "the server received \(answer)")
        attach(app, "answered")
        let answers = writes(app).filter { request, _ in ["/messages", "/turns", "/approve"].contains(where: request.hasSuffix) }
        let new = answers.reduce(0) { $0 + $1.value - (sent[$1.key] ?? 0) }
        XCTAssertEqual(new, 1, "sent once: \(answers), before: \(sent)")
    }

    private func type(_ text: String, into id: String, _ app: XCUIApplication) {
        let field = element(app, id)
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 where !focused.evaluate(with: field) {
            reveal(field, in: app).tap()
            _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3)
        }
        XCTAssertTrue(focused.evaluate(with: field), "\(id) takes typing")
        field.typeText(text)
    }

    private func wheel(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        let picker = element(app, id)
        XCTAssertTrue(picker.waitForExistence(timeout: 5), "\(id) must exist")
        let inner = picker.pickerWheels.firstMatch
        return inner.exists ? inner : app.pickerWheels[id]
    }

    /// Scrolls until the element is clear of the header and of the composer, which float over the chat.
    @discardableResult private func reveal(_ target: XCUIElement, in app: XCUIApplication) -> XCUIElement {
        XCTAssertTrue(target.waitForExistence(timeout: 5), "\(target) is on the card")
        let conversation = element(app, "Conversation history"), composer = app.buttons["chat-send-message"]
        func isClear() -> Bool {
            target.isHittable && target.frame.minY >= conversation.frame.minY + 8
                && (!composer.exists || target.frame.maxY <= composer.frame.minY)
        }
        for _ in 0..<10 where !isClear() {
            if target.frame.minY < conversation.frame.minY + 8 { conversation.swipeDown(velocity: .slow) } else { conversation.swipeUp(velocity: .slow) }
        }
        XCTAssertTrue(isClear(), "\(target.identifier) is on screen, above the composer")
        return target
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// Requests that change something on the server.
    private func writes(_ app: XCUIApplication) -> [String: Int] { writes(counters(app)) }

    private func writes(_ counters: [String: Int]) -> [String: Int] {
        counters.filter { $0.key.hasPrefix("net ") && !$0.key.hasPrefix("net GET ") }
    }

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

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "KRI-1846 \(self.name) \(name)"
        shot.lifetime = .keepAlways
        add(shot)
    }
}
