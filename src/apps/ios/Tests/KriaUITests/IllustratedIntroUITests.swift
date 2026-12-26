import XCTest

/// KRI-1828: the illustrated intro in the editor, against the offline server (`IllustratedIntroUITestFixture`).
/// The P numbers are those of "On the iPhone" in docs/pipelines/illustrated-intro.md.
@MainActor
final class IllustratedIntroUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(_ environment: [String: String] = ["KRIA_EDITOR_INTRO": "1"], language: String? = nil, textSize: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1"].merging(environment) { $1 }
        if let textSize { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = textSize }
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// Scrolls the panel near its left edge, so no slider thumb is under the finger.
    private func scroll(_ app: XCUIApplication, from: Double, to: Double) {
        app.coordinate(withNormalizedOffset: .init(dx: 0.12, dy: from))
            .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: .init(dx: 0.12, dy: to)), withVelocity: .slow, thenHoldForDuration: 0.2)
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
        XCTAssertTrue(app.buttons["intro-placement-insert"].waitForExistence(timeout: 10))
    }

    private func waitUntilSelected(_ element: XCUIElement) {
        let selected = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isSelected == true"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 5), .completed)
    }

    private func type(_ text: String, into id: String, in app: XCUIApplication) {
        let field = app.textFields["intro-field-\(id)"]
        reveal(field, in: app)
        field.tap()
        // Return closes the keyboard, so the next field is in reach.
        field.typeText(text + "\n")
        XCTAssertEqual(field.value as? String, text)
    }

    private func fillIn(_ app: XCUIApplication) {
        let place = app.buttons["intro-placement-insert"]
        reveal(place, in: app)
        place.tap()
        for (id, text) in [("object", "the gelato cup"), ("texture", "melting swirl"), ("medium", "loose blue ink lines"), ("destination", "a steep street")] {
            type(text, into: id, in: app)
        }
        for (language, title, subtitle) in [("en", "Lisboa", "THE GELATO RUN"), ("tr", "Lizbon", "DONDURMA PEŞİNDE")] {
            let button = app.buttons["intro-language-\(language)"]
            reveal(button, in: app, up: language == "tr")
            button.tap()
            type(title, into: "title", in: app)
            type(subtitle, into: "subtitle", in: app)
        }
    }

    /// P12: without the server's yes there is no way to an intro.
    func testP12WithoutTheServersYesNothingIsOffered() {
        let app = launch([:])
        openVisuals(app)
        XCTAssertFalse(app.buttons["native-editor-open-intro"].exists)
        shot(app, "intro-off")
    }

    /// P2, P7, P10: she chooses the place, sees the price before the button that pays, adds the finished clip herself, and
    /// changes language and place without a price.
    func testP2P7P10AnIntroIsPricedMadeAddedAndSwitched() {
        let app = launch()
        openIntro(app)
        XCTAssertFalse(app.buttons["intro-placement-insert"].isSelected, "no place is chosen for her")
        XCTAssertFalse(app.buttons["intro-placement-cover"].isSelected)
        shot(app, "intro-form")
        let quote = app.buttons["intro-quote"]
        reveal(quote, in: app)
        XCTAssertFalse(quote.isEnabled, "nothing to price yet")
        reveal(app.buttons["intro-placement-insert"], in: app, up: true)
        fillIn(app)
        reveal(quote, in: app)
        XCTAssertTrue(quote.isEnabled)
        XCTAssertFalse(app.buttons["intro-make"].exists)
        quote.tap()
        XCTAssertTrue(element(app, "intro-price").waitForExistence(timeout: 10))
        let make = app.buttons["intro-make"]
        reveal(make, in: app)
        shot(app, "intro-price")
        make.tap()
        let add = app.buttons["intro-place"]
        XCTAssertTrue(add.waitForExistence(timeout: 20), "the clip is finished and waits")
        XCTAssertFalse(app.buttons["intro-remove"].exists, "it is not in the video yet")
        reveal(add, in: app, up: true)
        shot(app, "intro-ready")
        add.tap()
        XCTAssertTrue(app.buttons["intro-remove"].waitForExistence(timeout: 10))
        let turkish = app.buttons["intro-language-tr"], english = app.buttons["intro-language-en"], over = app.buttons["intro-placement-cover"]
        XCTAssertTrue(turkish.isSelected, "the language she was writing in")
        reveal(english, in: app)
        english.tap()
        waitUntilSelected(english)
        shot(app, "intro-placed")
        reveal(over, in: app, up: true)
        over.tap()
        waitUntilSelected(over)
        XCTAssertTrue(element(app, "intro-ends-elsewhere").waitForExistence(timeout: 5), "the clip was made for the other place")
        XCTAssertFalse(element(app, "intro-price").exists)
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
        shot(app, "intro-form-tr-ax5")
        for id in ["intro-placement-insert", "intro-placement-cover", "intro-language-tr", "intro-quote"] {
            let button = app.buttons[id]
            reveal(button, in: app)
            XCTAssertFalse(button.label.isEmpty, id)
            shot(app, "\(id)-tr-ax5")
        }
    }
}
