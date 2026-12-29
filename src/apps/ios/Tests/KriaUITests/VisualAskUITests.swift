import XCTest

/// A picture change asked for in chat, against the offline server (`VisualAskUITestFixture`). The P numbers are those of
/// "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor
final class VisualAskUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func localized(_ key: String, _ language: String?) -> String {
        guard let language, let path = Bundle(for: Self.self).path(forResource: language, ofType: "lproj"),
              let bundle = Bundle(path: path) else { return key }
        return bundle.localizedString(forKey: key, value: key, table: nil)
    }

    private func wait(for element: XCUIElement, _ format: String, _ argument: String? = nil) {
        let predicate = argument.map { NSPredicate(format: format, $0) } ?? NSPredicate(format: format)
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: 30), .completed, "\(element) \(format)")
    }

    private func shot(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// A new montage chat whose video the offline server finishes; the card for her request follows.
    private func openCard(_ environment: [String: String] = [:], language: String? = nil, largestText: Bool = false) -> (XCUIApplication, XCUIElement) {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_VISUAL_ASK": "1"].merging(environment) { $1 }
        app.launch()
        let openProjects = app.buttons[localized("Open projects", language)]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        wait(for: newChat, "enabled == true")
        newChat.tap()
        app.chooseFormat("montage")
        let send = app.buttons[localized("Send clips", language)]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        let create = app.buttons[localized("Create this video", language)]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        let make = app.buttons["visual-ask-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 40), "the card follows the finished video")
        reveal(make, in: app)
        return (app, make)
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        XCTAssertTrue(element.isHittable, "\(element) can be reached")
    }

    func testP2P7HerWordsThePriceTheClipAndTakingItOut() {
        let (app, make) = openCard()
        XCTAssertTrue(element(app, "visual-ask-card").staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Make it snow")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts["0:02 to 0:05"].exists)
        XCTAssertTrue(make.label.contains("$0.60"))
        shot(app, "visual-ask-offer")
        make.doubleTap()
        let state = element(app, "visual-ask-state")
        wait(for: state, "label CONTAINS %@", "Making")
        shot(app, "visual-ask-making")
        wait(for: state, "label CONTAINS %@", "Added")
        XCTAssertTrue(app.buttons["visual-ask-open"].exists)
        shot(app, "visual-ask-added")
        app.buttons["visual-ask-remove"].tap()
        wait(for: state, "label CONTAINS %@", "Taken out")
        app.buttons["visual-ask-place"].tap()
        wait(for: state, "label CONTAINS %@", "Added")
    }

    func testP3AChangedPriceWaitsForANewTap() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_PRICE": "1"])
        make.tap()
        XCTAssertTrue(element(app, "visual-ask-problem").waitForExistence(timeout: 10))
        wait(for: make, "label CONTAINS %@", "$0.80")
        make.tap()
        wait(for: element(app, "visual-ask-state"), "label CONTAINS %@", "Added")
    }

    func testP10TheLargestGermanTextKeepsEveryActionOnTheCard() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_REQUEST": "Lass es in dieser Aufnahme schneien und mach das Licht der Straßenlaternen wärmer"],
                                   language: "de", largestText: true)
        shot(app, "visual-ask-offer-de-largest")
        make.tap()
        let remove = app.buttons["visual-ask-remove"]
        XCTAssertTrue(remove.waitForExistence(timeout: 30))
        for button in [app.buttons["visual-ask-open"], remove] {
            reveal(button, in: app)
            XCTAssertTrue(app.frame.contains(button.frame), "\(button) is not cut off")
        }
        shot(app, "visual-ask-added-de-largest")
    }
}
