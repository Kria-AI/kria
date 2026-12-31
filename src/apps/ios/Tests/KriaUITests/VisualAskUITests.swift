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
    private func openCard(_ environment: [String: String] = [:], language: String? = nil, largestText: Bool = false,
                          first: String = "visual-ask-make") -> (XCUIApplication, XCUIElement) {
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
        let make = app.buttons[first]
        XCTAssertTrue(make.waitForExistence(timeout: 40), "the card follows the finished video")
        reveal(make, in: app)
        return (app, make)
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        XCTAssertTrue(element.isHittable, "\(element) can be reached")
    }

    func testP2P7HerWordsTheClipAndTakingItOut() {
        let (app, make) = openCard()
        XCTAssertTrue(element(app, "visual-ask-card").staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Make it snow")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts["Shot 2 · 0:02 to 0:05"].exists)
        XCTAssertFalse(make.label.contains("$"), "no price on the screen")
        shot(app, "visual-ask-offer")
        make.doubleTap()
        let state = element(app, "visual-ask-state")
        wait(for: state, "label CONTAINS %@", "Making")
        shot(app, "visual-ask-making")
        wait(for: state, "label CONTAINS %@", "Added")
        XCTAssertTrue(app.buttons["visual-ask-change"].exists)
        shot(app, "visual-ask-added")
        app.buttons["visual-ask-remove"].tap()
        wait(for: state, "label CONTAINS %@", "Your original is back")
        app.buttons["visual-ask-place"].tap()
        wait(for: state, "label CONTAINS %@", "Added")
    }

    func testP3AChangedPriceWaitsForANewTap() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_PRICE": "1"])
        make.tap()
        XCTAssertTrue(element(app, "visual-ask-problem").waitForExistence(timeout: 10))
        wait(for: make, "enabled == true")
        make.tap()
        wait(for: element(app, "visual-ask-state"), "label CONTAINS %@", "Added")
    }

    func testAClipThatCameOutBadlyWaitsForUseAnyway() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_BAD": "1"])
        make.tap()
        let use = app.buttons["visual-ask-place"]
        XCTAssertTrue(use.waitForExistence(timeout: 30))
        XCTAssertEqual(use.label, "Use anyway")
        XCTAssertTrue(app.buttons["visual-ask-play"].exists)
        shot(app, "visual-ask-not-good")
        reveal(use, in: app)
        use.tap()
        wait(for: element(app, "visual-ask-state"), "label CONTAINS %@", "Added")
    }

    func testKriasIdeaIsSentAwayComesBackAndBecomesAClip() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK": "0", "KRIA_CHAT_VISUAL_IDEAS": "1"], first: "visual-idea-make")
        let title = element(app, "visual-idea-title")
        XCTAssertEqual(title.label, "The street in watercolour")
        shot(app, "visual-idea-chat")
        app.buttons["visual-idea-dismiss"].tap()
        wait(for: title, "label == %@", "Petals over the roofs")
        app.buttons["visual-idea-undo"].tap()
        wait(for: title, "label == %@", "The street in watercolour")
        let more = app.buttons["visual-ideas-more"]
        reveal(more, in: app)
        more.tap()
        let row = app.buttons["visual-idea-row"].firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        reveal(row, in: app)
        shot(app, "visual-ideas-more")
        for _ in 0..<6 where !make.isHittable { app.swipeDown() }
        make.tap()
        let state = element(app, "visual-ask-state")
        wait(for: state, "label CONTAINS %@", "Added")
        XCTAssertFalse(app.buttons["visual-idea-make"].exists, "one card at a time")
        shot(app, "visual-idea-added")
    }

    func testD1WithoutTheCapabilityOrAGoodIdeaNothingIsShown() {
        let (app, _) = openCard()
        XCTAssertFalse(element(app, "visual-ideas-more").exists)
        app.terminate()
        let (none, _) = openCard(["KRIA_CHAT_VISUAL_IDEAS": "none"])
        XCTAssertFalse(element(none, "visual-idea-title").exists)
        XCTAssertFalse(element(none, "visual-ideas-problem").exists)
    }

    private func openEditor(language: String? = nil, largestText: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor-montage-layout"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launchEnvironment = ["KRIA_EDITOR_VISUAL_IDEAS": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        return app
    }

    func testVisualsSuggestsAndAShotKeepsItsVersions() {
        let app = openEditor()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let idea = app.buttons["visuals-idea"].firstMatch
        XCTAssertTrue(idea.waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "visuals-ideas-skipped").exists)
        shot(app, "visuals-suggested")
        idea.tap()
        let make = app.buttons["visual-shot-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        shot(app, "visual-shot-ideas")
        reveal(make, in: app)
        make.tap()
        let version = app.buttons["visual-version"].firstMatch
        XCTAssertTrue(version.waitForExistence(timeout: 10))
        wait(for: version, "selected == true")
        shot(app, "visual-shot-versions")
        let original = app.buttons["visual-version-original"]
        original.tap()
        wait(for: original, "selected == true")
        version.tap()
        wait(for: version, "selected == true")
        app.buttons["native-editor-shot-done"].tap()
        let hint = app.buttons["visual-hint-open"]
        XCTAssertFalse(hint.exists, "the first shot's idea was taken")
    }

    func testD9TheShotPanelInTheLargestGermanTextReachesItsButton() {
        let app = openEditor(language: "de", largestText: true)
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let idea = app.buttons["visuals-idea"].firstMatch
        XCTAssertTrue(idea.waitForExistence(timeout: 10))
        reveal(idea, in: app)
        idea.tap()
        let make = app.buttons["visual-shot-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        reveal(make, in: app)
        shot(app, "visual-shot-ideas-de-largest")
    }

    func testP10TheLargestGermanTextKeepsEveryActionOnTheCard() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_REQUEST": "Lass es in dieser Aufnahme schneien und mach das Licht der Straßenlaternen wärmer"],
                                   language: "de", largestText: true)
        shot(app, "visual-ask-offer-de-largest")
        make.tap()
        let remove = app.buttons["visual-ask-remove"]
        XCTAssertTrue(remove.waitForExistence(timeout: 30))
        for button in [app.buttons["visual-ask-change"], remove] {
            reveal(button, in: app)
            XCTAssertTrue(app.frame.contains(button.frame), "\(button) is not cut off")
        }
        shot(app, "visual-ask-added-de-largest")
    }
}
