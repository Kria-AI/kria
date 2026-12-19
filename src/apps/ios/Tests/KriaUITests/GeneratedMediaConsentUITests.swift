import XCTest

@MainActor final class GeneratedMediaConsentUITests: XCTestCase {
    private func launch(mode: String, language: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-account", "-ui-testing-generated-consent"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment["KRIA_ACCOUNT_TEST_MODE"] = mode
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        XCTAssertTrue(app.buttons["consent-fixture-make"].waitForExistence(timeout: 10))
        return app
    }

    private func result(_ app: XCUIApplication) -> String { app.staticTexts["consent-fixture-result"].label }
    private func counts(_ app: XCUIApplication) -> String { app.staticTexts["consent-fixture-counts"].label }

    private func waitForResult(_ expected: String, in app: XCUIApplication) {
        let element = app.staticTexts["consent-fixture-result"]
        expectation(for: NSPredicate(format: "label == %@", expected), evaluatedWith: element)
        waitForExpectations(timeout: 10)
    }

    private func agree(_ app: XCUIApplication) {
        let toggle = app.switches["generated-media-consent-toggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 20))
        let proceed = app.buttons["generated-media-consent-continue"]
        XCTAssertFalse(proceed.isEnabled, "Agree stays off until the toggle is on")
        toggle.tap()
        expectation(for: NSPredicate(format: "isEnabled == true"), evaluatedWith: proceed)
        waitForExpectations(timeout: 5)
        proceed.tap()
    }

    func testFirstUseAsksOnceThenLaterCallsSkipTheSheet() {
        let app = launch(mode: "consent-new")
        app.buttons["consent-fixture-make"].tap()
        agree(app)
        waitForResult("granted", in: app)
        XCTAssertEqual(counts(app), "reads 1 posts 1")
        XCTAssertFalse(app.buttons["generated-media-consent-continue"].waitForExistence(timeout: 1))
        app.buttons["consent-fixture-make"].tap()
        expectation(for: NSPredicate(format: "label == %@", "reads 2 posts 1"), evaluatedWith: app.staticTexts["consent-fixture-counts"])
        waitForExpectations(timeout: 10)
        XCTAssertFalse(app.buttons["generated-media-consent-continue"].exists)
    }

    func testNotNowBlocksTheClipAndKeepsTheCreatorSignedIn() {
        let app = launch(mode: "consent-new")
        app.buttons["consent-fixture-make"].tap()
        let decline = app.buttons["generated-media-consent-decline"]
        XCTAssertTrue(decline.waitForExistence(timeout: 10))
        let proceed = app.buttons["generated-media-consent-continue"]
        app.switches["generated-media-consent-toggle"].coordinate(withNormalizedOffset: CGVector(dx: 0.88, dy: 0.5)).tap()
        expectation(for: NSPredicate(format: "isEnabled == true"), evaluatedWith: proceed)
        waitForExpectations(timeout: 5)
        decline.tap()
        waitForResult("blocked", in: app)
        XCTAssertEqual(app.staticTexts["consent-fixture-session"].label, "signed in")
        XCTAssertTrue(decline.waitForNonExistence(timeout: 5))
        XCTAssertEqual(counts(app), "reads 1 posts 0")
    }

    func testSheetAppearsOverAnotherSheet() {
        let app = launch(mode: "consent-new")
        app.buttons["consent-fixture-nested"].tap()
        let make = app.buttons["consent-fixture-nested-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        make.tap()
        agree(app)
        waitForResult("granted", in: app)
    }

    func testSheetClosedFromUnderneathAnswersBlockedAndTheNextCallAsksAgain() {
        let app = launch(mode: "consent-new")
        app.buttons["consent-fixture-nested"].tap()
        let make = app.buttons["consent-fixture-nested-make-close"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        make.tap()
        XCTAssertTrue(app.switches["generated-media-consent-toggle"].waitForExistence(timeout: 20))
        waitForResult("blocked", in: app)
        XCTAssertTrue(app.switches["generated-media-consent-toggle"].waitForNonExistence(timeout: 10))
        app.buttons["consent-fixture-make"].tap()
        XCTAssertTrue(app.switches["generated-media-consent-toggle"].waitForExistence(timeout: 20))
        app.buttons["generated-media-consent-decline"].tap()
    }

    func testTwoCallsAtOnceShareOneSheetAndOneSave() {
        let app = launch(mode: "consent-new")
        app.buttons["consent-fixture-twice"].tap()
        agree(app)
        waitForResult("granted twice", in: app)
        XCTAssertEqual(counts(app), "reads 1 posts 1")
    }

    func testReadFailureAndUnknownVersionBlockWithoutAnySheet() {
        for mode in ["consent-offline", "consent-unknown-version"] {
            let app = launch(mode: mode)
            app.buttons["consent-fixture-make"].tap()
            waitForResult("blocked", in: app)
            XCTAssertFalse(app.buttons["generated-media-consent-continue"].exists, mode)
            app.terminate()
        }
    }

    func testOutOfDateBuildSaysSoAndCannotAgain() {
        let app = launch(mode: "consent-conflict")
        app.buttons["consent-fixture-make"].tap()
        agree(app)
        XCTAssertTrue(app.staticTexts["generated-media-consent-notice"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["generated-media-consent-continue"].isEnabled)
        app.buttons["generated-media-consent-decline"].tap()
        waitForResult("blocked", in: app)
    }

    func testFailedSaveShowsNoticeAndRetryGrants() {
        let app = launch(mode: "consent-save-fails")
        app.buttons["consent-fixture-make"].tap()
        agree(app)
        XCTAssertTrue(app.staticTexts["generated-media-consent-notice"].waitForExistence(timeout: 10))
        let proceed = app.buttons["generated-media-consent-continue"]
        expectation(for: NSPredicate(format: "isEnabled == true"), evaluatedWith: proceed)
        waitForExpectations(timeout: 5)
        proceed.tap()
        waitForResult("granted", in: app)
        XCTAssertEqual(counts(app), "reads 1 posts 2")
    }

    func testTurkishSheetUsesTurkishControls() {
        let app = launch(mode: "consent-new", language: "tr")
        app.buttons["consent-fixture-make"].tap()
        let proceed = app.buttons["generated-media-consent-continue"]
        XCTAssertTrue(proceed.waitForExistence(timeout: 10))
        XCTAssertEqual(proceed.label, "Kabul et ve devam et")
        XCTAssertEqual(app.buttons["generated-media-consent-decline"].label, "Şimdi değil")
        XCTAssertTrue(app.staticTexts["Üretilen klipler ve müzik"].exists)
        agree(app)
        waitForResult("granted", in: app)
    }
}
