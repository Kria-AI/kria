import XCTest

/// KRI-1828: the illustrated intro in the editor, against the offline server (`IllustratedIntroUITestFixture`).
/// The P numbers are those of "On the iPhone" in docs/pipelines/illustrated-intro.md.
@MainActor
final class IllustratedIntroUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(language: String? = nil, textSize: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1", "KRIA_EDITOR_INTRO": "1"]
        if let textSize { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = textSize }
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// Scrolls the panel near its right edge. A finger on the left could take hold of something
    /// that moves by itself.
    private func scroll(_ app: XCUIApplication, from: Double, to: Double) {
        app.coordinate(withNormalizedOffset: .init(dx: 0.88, dy: from))
            .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: .init(dx: 0.88, dy: to)), withVelocity: .slow, thenHoldForDuration: 0.2)
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication, up: Bool = false) {
        for _ in 0..<30 where !(element.exists && element.isHittable) { up ? scroll(app, from: 0.62, to: 0.8) : scroll(app, from: 0.8, to: 0.62) }
        XCTAssertTrue(element.isHittable, "\(element) is reachable")
    }

    private func shot(_ app: XCUIApplication, _ name: String) {
        let screenshot = app.screenshot()
        let attachment = XCTAttachment(screenshot: screenshot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let directory = ProcessInfo.processInfo.environment["KRIA_SHOT_DIR"] {
            try? screenshot.pngRepresentation.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name + ".png"))
        }
    }

    private func openVisuals(_ app: XCUIApplication) {
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let add = app.buttons["visuals-add-sources"]
        if add.waitForExistence(timeout: 3) { add.tap() }
        XCTAssertTrue(app.buttons["native-editor-import-visual"].waitForExistence(timeout: 10))
    }

    private func openIntro(_ app: XCUIApplication) {
        openVisuals(app)
        let row = app.buttons["native-editor-open-intro"]
        reveal(row, in: app)
        row.tap()
        XCTAssertTrue(app.buttons["intro-make"].waitForExistence(timeout: 10), "ideas are there and nothing had to be filled in")
    }

    private func waitUntilSelected(_ element: XCUIElement) {
        let selected = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isSelected == true"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 5), .completed)
    }

    /// P2, P7, P10, P13, P14: ready ideas without a price, one typed idea, a clip that waits until it is added, and a
    /// change of language and place.
    func testP2P7P10AnIntroIsPickedMadeAddedAndSwitched() {
        let app = launch()
        openIntro(app)
        XCTAssertEqual(app.textFields.count + app.textViews.count, 1, "one field for an idea of their own, and no form")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS '$'")).count, 0, "no price")
        XCTAssertTrue(app.buttons["intro-idea-0"].isSelected)
        XCTAssertTrue(element(app, "intro-preview").waitForExistence(timeout: 5), "the opening is shown over the video")
        shot(app, "intro-ideas")
        app.buttons["intro-idea-1"].tap()
        waitUntilSelected(app.buttons["intro-idea-1"])
        XCTAssertTrue(element(app, "intro-line").label.contains("chalk"), "P14: what is marked is what is made")
        let wish = element(app, "intro-wish")
        reveal(wish, in: app)
        wish.tap()
        wish.typeText("The tram melts into watercolour")
        let send = app.buttons["intro-wish-send"]
        reveal(send, in: app)
        send.tap()
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "The tram melts into watercolour")).firstMatch.waitForExistence(timeout: 10))
        let make = app.buttons["intro-make"]
        let inView = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isHittable == true"), object: make)
        XCTAssertEqual(XCTWaiter.wait(for: [inView], timeout: 5), .completed, "the panel shows the new idea")
        XCTAssertTrue(app.buttons["intro-idea-0"].isSelected, "her own opening is the one that is made")
        shot(app, "intro-own-idea")
        make.tap()
        let add = app.buttons["intro-place"]
        XCTAssertTrue(add.waitForExistence(timeout: 20), "the clip is finished and waits")
        XCTAssertFalse(app.buttons["intro-remove"].exists, "it is not in the video yet")
        XCTAssertFalse(element(app, "intro-preview").exists, "P13")
        reveal(add, in: app, up: true)
        shot(app, "intro-ready")
        add.tap()
        XCTAssertTrue(app.buttons["intro-remove"].waitForExistence(timeout: 10))
        let turkish = app.buttons["intro-language-tr"], english = app.buttons["intro-language-en"], over = app.buttons["intro-placement-cover"]
        XCTAssertTrue(turkish.isSelected, "the language of the idea")
        reveal(english, in: app)
        english.tap()
        waitUntilSelected(english)
        shot(app, "intro-placed")
        reveal(over, in: app, up: true)
        over.tap()
        waitUntilSelected(over)
        XCTAssertTrue(element(app, "intro-ends-elsewhere").waitForExistence(timeout: 5), "the clip was made for the other place")
        XCTAssertFalse(app.buttons["intro-make"].exists)
        let remove = app.buttons["intro-remove"]
        reveal(remove, in: app)
        remove.tap()
        XCTAssertTrue(remove.waitForNonExistence(timeout: 10))
    }

    /// P11: the largest text, in Turkish, keeps every action named and reachable.
    func testP11TheLargestTurkishTextKeepsEveryActionReachable() {
        let app = launch(language: "tr", textSize: "accessibility5")
        openIntro(app)
        shot(app, "intro-ideas-tr-ax5")
        for id in ["intro-make", "intro-other-ideas"] {
            let button = app.buttons[id]
            reveal(button, in: app)
            XCTAssertFalse(button.label.isEmpty, id)
            shot(app, "\(id)-tr-ax5")
        }
    }
}
