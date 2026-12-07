import XCTest

/// The two cases the d66e7e56a full regression failed, against `AppChat.swift`, in the failing tests' steps.
final class AppChatUITests: XCTestCase {
    override func setUp() { continueAfterFailure = true }

    private func launch(_ scenario: String, _ mode: String, largestText: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-scenario", scenario, "-mode", mode]
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launch()
        return app
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// CreationUITests.testIncomingResponseDoesNotPullReaderFromScrolledHistory: scroll up after Send, then the reply
    /// arrives and the video type row above the history goes away; the row being read must not move.
    private func reader(_ mode: String, swipes: Int) {
        let app = launch("reader", mode)
        let send = app.buttons["send-clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        Thread.sleep(forTimeInterval: 1)
        send.tap()
        for _ in 0..<swipes { app.scrollViews.firstMatch.swipeDown() }
        XCTAssertTrue(app.buttons["chat-jump-to-latest"].waitForExistence(timeout: 3), "\(mode): Latest pill")
        let rows = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Long conversation message number'")).allElementsBoundByIndex
        guard let row = rows.first(where: { $0.isHittable }) else { return XCTFail("\(mode): no history row in view") }
        let label = row.label
        let before = row.frame.minY
        let videoType = app.staticTexts["Video type: Montage"]
        let status = app.staticTexts["status"]
        print("READER-BEFORE mode=\(mode) status=\(status.label) videoType exists=\(videoType.exists) frame=\(videoType.exists ? videoType.frame : .zero)")
        XCTAssertNotEqual(status.label, "arrived", "\(mode): the reply came before the reader row was measured")
        let arrived = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'arrived'"), object: app.staticTexts["status"])
        XCTAssertEqual(XCTWaiter.wait(for: [arrived], timeout: 30), .completed)
        Thread.sleep(forTimeInterval: 1)
        let after = row.frame.minY
        print("READER-AFTER mode=\(mode) videoType exists=\(videoType.exists)")
        print("READER mode=\(mode) swipes=\(swipes) row='\(label)' before=\(before) after=\(after)")
        attach(app, "reader-\(mode)-\(swipes)")
        XCTAssertEqual(after, before, accuracy: 2, "\(mode) swipes=\(swipes): '\(label)' moved")
        app.buttons["chat-jump-to-latest"].tap()
        XCTAssertTrue(app.staticTexts["Kria: Open on the laugh and keep the pacing quick."].waitForExistence(timeout: 3))
        XCTAssertTrue(app.staticTexts["Kria: Open on the laugh and keep the pacing quick."].isHittable, "\(mode): reply in view after Latest")
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
    }

    private func settle(_ element: XCUIElement) {
        var last = element.frame
        for _ in 0..<20 {
            Thread.sleep(forTimeInterval: 0.3)
            let now = element.frame
            if now == last { return }
            last = now
        }
    }

    /// SceneChatUITests Turkish largest-text case: Make and Not now reached after idea 1, then idea 0's edit opens the
    /// prompt editor, which takes focus; Save must be in view above the composer.
    private func editor(_ mode: String) {
        let app = launch("editor", mode, largestText: true)
        let make = app.buttons["make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        reveal(make, in: app)
        settle(make)
        app.buttons["idea-1"].tap()
        reveal(make, in: app)
        XCTAssertTrue(make.isHittable, "\(mode): Make reached")
        let notNow = app.buttons["not-now"]
        reveal(notNow, in: app)
        XCTAssertTrue(notNow.isHittable, "\(mode): Not now reached")
        app.buttons["idea-0-edit"].tap()
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == 'editor-field' AND (elementType == %d OR elementType == %d)",
            XCUIElement.ElementType.textView.rawValue, XCUIElement.ElementType.textField.rawValue)).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        let save = app.buttons["editor-save"]
        settle(save)
        print("EDITOR mode=\(mode) save=\(save.frame) hittable=\(save.isHittable) keyboard=\(app.keyboards.firstMatch.exists) kbFrame=\(app.keyboards.firstMatch.exists ? app.keyboards.firstMatch.frame : .zero)")
        attach(app, "editor-\(mode)")
        XCTAssertTrue(save.isHittable, "\(mode): Save is in view above the composer")
    }

    /// ChatQuestionJump: `scrollTo(id:anchor: .top)` reaches a newest row and an older one from the top of the chat.
    private func jump(_ mode: String, via: String = "position", historyFirst: Bool = false) {
        let app = XCUIApplication()
        app.launchArguments = ["-scenario", "reader", "-mode", mode, "-jumpvia", via]
        app.launch()
        XCTAssertTrue(app.buttons["jump-latest"].waitForExistence(timeout: 10))
        for _ in 0..<12 { app.scrollViews.firstMatch.swipeDown() }
        var steps = [("jump-latest", "Long conversation message number 36"), ("jump-history", "Long conversation message number 10")]
        if historyFirst { steps.reverse() }
        for (button, label) in steps {
            app.buttons[button].tap()
            Thread.sleep(forTimeInterval: 1.5)
            let row = app.staticTexts[label]
            let seen = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Long conversation message number'")).allElementsBoundByIndex
                .filter { $0.isHittable }.map { "\($0.label.split(separator: " ").last ?? "")@\(Int($0.frame.minY))" }
            print("JUMP-SEEN \(seen.joined(separator: ","))")
            print("JUMP mode=\(mode) via=\(via) \(button) exists=\(row.exists) frame=\(row.exists ? row.frame : .zero)")
            XCTAssertTrue(row.exists && row.isHittable, "\(mode): \(button) reached \(label)")
            // The newest rows sit at the end, so only an older row can be brought to the top.
            if row.exists && button == "jump-history" { XCTAssertLessThan(row.frame.minY, 300, "\(mode): \(button) put \(label) near the top") }
        }
    }

    func testJumpOuter() { jump("outer") }
    func testJumpMain() { jump("main") }
    func testJumpBlock() { jump("block") }
    func testJumpBlockTarget() { jump("blocktarget") }
    func testJumpBlockHistoryFirst() { jump("block", historyFirst: true) }
    func testJumpBlockProxy() { jump("block", via: "proxy") }
    func testJumpBlockProxyHistoryFirst() { jump("block", via: "proxy", historyFirst: true) }
    func testJumpOuterProxy() { jump("outer", via: "proxy") }
    func testJumpBlockProxy2() { jump("block", via: "proxy2") }
    func testJumpBlockApp() { jump("block", via: "app") }
    func testJumpBlockAppHistoryFirst() { jump("block", via: "app", historyFirst: true) }
    func testJumpBlockProxy2HistoryFirst() { jump("block", via: "proxy2", historyFirst: true) }
    func testReaderBlockTarget() { reader("blocktarget", swipes: 1) }
    func testReaderBlockTargetTwo() { reader("blocktarget", swipes: 2) }
    func testEditorBlockTarget() { editor("blocktarget") }
    func testReaderMain() { reader("main", swipes: 1) }
    func testReaderOuter() { reader("outer", swipes: 1) }
    func testReaderOuterId() { reader("outerid", swipes: 1) }
    func testReaderHistory() { reader("history", swipes: 1) }
    func testReaderMainDeep() { reader("main", swipes: 3) }
    func testReaderOuterDeep() { reader("outer", swipes: 3) }
    func testReaderOuterIdDeep() { reader("outerid", swipes: 3) }
    func testReaderHistoryDeep() { reader("history", swipes: 3) }
    func testReaderMainTop() { reader("main", swipes: 10) }
    func testReaderOuterTop() { reader("outer", swipes: 10) }
    func testReaderHistoryTop() { reader("history", swipes: 10) }
    func testReaderHistoryLead() { reader("historylead", swipes: 1) }
    func testReaderBoth() { reader("both", swipes: 1) }
    func testReaderNested() { reader("nested", swipes: 1) }
    func testReaderOuterLead() { reader("outerlead", swipes: 1) }
    func testEditorHistoryLead() { editor("historylead") }
    func testEditorBoth() { editor("both") }
    func testEditorNested() { editor("nested") }
    func testEditorOuterLead() { editor("outerlead") }
    func testReaderBlock() { reader("block", swipes: 1) }
    func testReaderBlockDeep() { reader("block", swipes: 3) }
    func testReaderBlockTop() { reader("block", swipes: 10) }
    func testEditorBlock() { editor("block") }
    func testReaderBlockTwo() { reader("block", swipes: 2) }
    func testReaderMainTwo() { reader("main", swipes: 2) }
    func testEditorMain() { editor("main") }
    func testEditorOuter() { editor("outer") }
    func testEditorOuterId() { editor("outerid") }
    func testEditorHistory() { editor("history") }
}
