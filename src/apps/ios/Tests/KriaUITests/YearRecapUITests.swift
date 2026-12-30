#if targetEnvironment(simulator)
import XCTest

@MainActor
final class YearRecapUITests: XCTestCase {
    private func openVideoTypes(_ app: XCUIApplication) throws {
        let drawer = app.buttons["workspace-menu-toggle"]
        try XCTUnwrap(drawer.waitForExistence(timeout: 25) ? drawer : nil).tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 6))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 15), .completed)
        newChat.tap()
        XCTAssertTrue(newChat.waitForNonExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 15))
    }

    func testSwitchTypeKeepsTheOriginalFormatOnCancel() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launch()
        try openVideoTypes(app)
        let montage = app.buttons["format-montage"]
        XCTAssertTrue(montage.waitForExistence(timeout: 20))
        montage.tap()
        let change = app.buttons["change-video-type"]
        XCTAssertTrue(change.waitForExistence(timeout: 8))
        change.tap()
        let recap = app.buttons["reselect-format-year-recap"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        XCTAssertTrue(app.buttons["year-recap-create"].waitForExistence(timeout: 6))
        XCTAssertTrue(app.staticTexts["Your whole year"].exists)
        app.buttons["Close"].firstMatch.tap()
        let original = app.buttons["reselect-format-montage"]
        XCTAssertTrue(original.waitForExistence(timeout: 6))
        XCTAssertTrue(original.isSelected)
    }

    func testVideoTypeWithOptionalSelectionAndChat() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_CHAT_REPLAY"] = "1"
        app.launch()
        try openVideoTypes(app)
        let type = app.buttons["format-year-recap"]
        XCTAssertTrue(type.waitForExistence(timeout: 20))
        let start = XCTAttachment(screenshot: app.screenshot())
        start.lifetime = .keepAlways
        add(start)
        type.tap()
        let choose = app.buttons["recap-choose"]
        XCTAssertTrue(choose.waitForExistence(timeout: 6))
        XCTAssertTrue(app.buttons["year-recap-create"].isEnabled)
        XCTAssertFalse(app.buttons["recap-use-year"].exists)
        if Calendar.current.component(.year, from: Date()) != 2026 {
            app.buttons["recap-year"].tap()
            app.buttons["2026"].tap()
        }
        let setup = XCTAttachment(screenshot: app.screenshot())
        setup.lifetime = .keepAlways
        add(setup)
        choose.tap()
        let full = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow Full Access"]
        if full.waitForExistence(timeout: 3) { full.tap() }
        let first = app.buttons["recap-item-0"]
        XCTAssertTrue(first.waitForExistence(timeout: 10))
        first.tap()
        let done = app.buttons["recap-confirm"]
        XCTAssertFalse(done.isEnabled)
        app.buttons["recap-item-1"].tap()
        app.buttons["recap-item-2"].tap()
        let grid = XCTAttachment(screenshot: app.screenshot())
        grid.lifetime = .keepAlways
        add(grid)
        done.tap()
        let clear = app.buttons["recap-use-year"]
        XCTAssertTrue(clear.waitForExistence(timeout: 5))
        choose.tap()
        first.tap()
        app.buttons["recap-cancel"].tap()
        XCTAssertTrue(app.staticTexts["Selected items: 3"].waitForExistence(timeout: 4))
        clear.tap()
        XCTAssertTrue(app.staticTexts["Your whole year"].waitForExistence(timeout: 4))
        choose.tap()
        XCTAssertTrue(first.waitForExistence(timeout: 6))
        for index in 0..<3 { app.buttons["recap-item-\(index)"].tap() }
        done.tap()
        XCTAssertTrue(clear.waitForExistence(timeout: 4))
        app.buttons["recap-chat"].tap()
        let field = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Make a recap with the video between two photos.")
        app.buttons["chat-send-message"].tap()
        let review = app.buttons["review-recap"]
        XCTAssertTrue(review.waitForExistence(timeout: 14))
        review.tap()
        XCTAssertTrue(app.staticTexts["Selected items: 3"].waitForExistence(timeout: 5))
        app.buttons["year-recap-create"].tap()
        XCTAssertTrue(app.buttons["native-editor-export"].waitForExistence(timeout: 25),
                      app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / "))
    }

    func testDrawerToNativeRecapEditor() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_CHAT_REPLAY"] = "1"
        app.resetAuthorizationStatus(for: .photos)
        app.launch()
        let menu = app.buttons["workspace-menu-toggle"]
        XCTAssertTrue(menu.waitForExistence(timeout: 25))
        menu.tap()
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        let create = app.buttons["year-recap-create"]
        XCTAssertTrue(create.waitForExistence(timeout: 5))
        if Calendar.current.component(.year, from: Date()) != 2026 {
            app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Year'")).firstMatch.tap()
            app.buttons["2026"].tap()
        }
        create.tap()
        let export = app.buttons["native-editor-export"]
        let full = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow Full Access"]
        let deadline = Date().addingTimeInterval(60)
        while !export.exists && Date() < deadline {
            if full.waitForExistence(timeout: 0.5) { full.tap() }
        }
        XCTAssertTrue(export.exists, app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / "))
        guard export.exists else { return }
        let preparing = app.staticTexts["Preparing preview"]
        XCTAssertTrue(preparing.waitForNonExistence(timeout: 20))
        XCTAssertFalse(app.otherElements["native-editor-preview-fallback"].exists)
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.lifetime = .keepAlways
        add(shot)
        export.tap()
        XCTAssertTrue(app.buttons["Save to Photos"].waitForExistence(timeout: 4))
        XCTAssertTrue(app.buttons["Share"].exists)
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.45)).tap()
        app.buttons["native-editor-back"].tap()
        XCTAssertTrue(app.staticTexts["Saved recaps"].waitForExistence(timeout: 8))
        let ask = app.buttons["Request changes"].firstMatch
        XCTAssertTrue(ask.waitForExistence(timeout: 5))
        ask.tap()
        let field = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Put the video between two photos.")
        app.buttons["chat-send-message"].tap()
        let review = app.buttons["review-recap"]
        XCTAssertTrue(review.waitForExistence(timeout: 14),app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator:" / "))
        review.tap()
        XCTAssertTrue(app.staticTexts["Place the video between two photos."].waitForExistence(timeout: 5))
        let check = XCTAttachment(screenshot:app.screenshot())
        check.lifetime = .keepAlways
        add(check)
        app.buttons["year-recap-create"].tap()
        XCTAssertTrue(export.waitForExistence(timeout: 30),app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator:" / "))
        app.buttons["native-editor-back"].tap()
        XCTAssertTrue(app.staticTexts["Saved to Year recap."].waitForExistence(timeout: 8))
    }
}
#endif
