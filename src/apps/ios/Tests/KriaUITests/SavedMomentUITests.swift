import XCTest

/// KRI-1819: the inspector of a generated moment in the editor, against the offline server (`SavedMomentUITestFixture`).
/// The I numbers are those of "The inspector" in docs/pipelines/video-groups.md.
@MainActor
final class SavedMomentUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(_ environment: [String: String] = ["KRIA_EDITOR_MOMENT": "1"], language: String? = nil, textSize: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1", "KRIA_EDITOR_CUTAWAY_CARD": "scene-cover"].merging(environment) { $1 }
        if let textSize { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = textSize }
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func openMoment(_ app: XCUIApplication) {
        let card = element(app, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(card.waitForExistence(timeout: 30))
        card.tap()
        XCTAssertTrue(element(app, "moment-part-picture").waitForExistence(timeout: 10), "a row of the moment opens the moment")
    }

    /// Scrolls the panel near its left edge, so no slider thumb is under the finger.
    private func scroll(_ app: XCUIApplication, from: Double, to: Double) {
        app.coordinate(withNormalizedOffset: .init(dx: 0.12, dy: from))
            .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: .init(dx: 0.12, dy: to)), withVelocity: .slow, thenHoldForDuration: 0.2)
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<30 where !(element.exists && element.isHittable) { scroll(app, from: 0.8, to: 0.62) }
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

    /// I1: without a moment the card opens its own panel and nothing new is on screen.
    func testI1WithoutAMomentACardOpensItsOwnTool() {
        let app = launch([:])
        let card = element(app, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(card.waitForExistence(timeout: 30))
        card.tap()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "moment-part-picture").exists)
        XCTAssertFalse(element(app, "moment-waiting").exists)
        shot(app, "moment-off")
    }

    /// I3, I9: each part shows what may change and why the rest may not; a title changes, hides and comes back by Undo.
    func testI3I9PartsAreEditedHiddenAndUndone() {
        let app = launch()
        openMoment(app)
        shot(app, "moment-open")
        XCTAssertTrue(app.staticTexts["It fills the screen, so this can’t change."].exists || element(app, "moment-closed-picture").exists)
        let text = element(app, "moment-field-text")
        reveal(text, in: app)
        shot(app, "moment-title")
        text.tap()
        text.typeText("2026")
        let typed = text.value as? String
        XCTAssertNotEqual(typed, "Lizbon")
        let save = app.buttons["moment-field-text-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        save.tap()
        XCTAssertTrue(save.waitForNonExistence(timeout: 10), "the new text was taken")
        XCTAssertEqual(text.value as? String, typed)
        // The panel moves while the keyboard leaves, and a tap in that moment lands beside the switch.
        XCTAssertTrue(app.keyboards.firstMatch.waitForNonExistence(timeout: 5))
        let visible = app.switches["moment-field-visible"].firstMatch
        for _ in 0..<8 where !visible.isHittable { scroll(app, from: 0.62, to: 0.8) }
        visible.switches.firstMatch.exists ? visible.switches.firstMatch.tap() : visible.tap()
        XCTAssertTrue(app.staticTexts["Show it again to change it."].waitForExistence(timeout: 10)
                      || element(app, "moment-closed-title").waitForExistence(timeout: 5))
        shot(app, "moment-hidden")
        let undo = app.buttons["moment-undo"]
        reveal(undo, in: app)
        shot(app, "moment-undo")
        undo.tap()
        XCTAssertTrue(element(app, "moment-field-text").waitForExistence(timeout: 10), "the title is back")
        XCTAssertEqual(element(app, "moment-field-text").value as? String, typed)
    }

    /// I7: a finished version is announced in the editor, waits on top of the list, and is used or put aside by her.
    /// The picture's own tool is opened here too, so that it does not cost the PR checks another app launch.
    func testI7AFinishedVersionIsFoundUsedAndTheOldOneBroughtBack() {
        let app = launch(["KRIA_EDITOR_MOMENT": "1", "KRIA_EDITOR_MOMENT_CANDIDATE": "1"])
        let waiting = app.buttons["moment-waiting"]
        XCTAssertTrue(waiting.waitForExistence(timeout: 30))
        shot(app, "moment-waiting")
        waiting.tap()
        let version = element(app, "moment-version-take-2")
        XCTAssertTrue(version.waitForExistence(timeout: 10))
        shot(app, "moment-candidate")
        version.buttons["moment-use"].tap()
        XCTAssertTrue(version.buttons["moment-use"].waitForNonExistence(timeout: 10))
        let old = element(app, "moment-version-take-1")
        XCTAssertTrue(old.buttons["moment-use"].waitForExistence(timeout: 5), "the earlier version can come back")
        shot(app, "moment-used")
        old.buttons["moment-use"].tap()
        XCTAssertTrue(old.buttons["moment-use"].waitForNonExistence(timeout: 10))
        XCTAssertFalse(app.buttons["moment-waiting"].exists)

        // The layer's own tool opens from its part and does not lead straight back.
        let tool = app.buttons["moment-tool-picture"]
        for _ in 0..<8 where !tool.isHittable { scroll(app, from: 0.62, to: 0.8) }
        tool.tap()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "moment-part-picture").exists)
    }

    /// I5: the title changed elsewhere, so hers is not written, and she sees the newer one with a sentence.
    func testI5AStaleChangeShowsTheNewerTitle() {
        let app = launch(["KRIA_EDITOR_MOMENT": "1", "KRIA_EDITOR_MOMENT_STALE": "1"])
        openMoment(app)
        let text = element(app, "moment-field-text")
        reveal(text, in: app)
        text.tap()
        text.typeText(" 2026")
        app.buttons["moment-field-text-save"].tap()
        let porto = NSPredicate(format: "value == 'Porto'")
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: porto, object: text)], timeout: 10), .completed)
        XCTAssertTrue(element(app, "moment-problem").isHittable, "said beside the field she changed")
        shot(app, "moment-stale")
    }

    /// I11: the largest text, in German and Turkish, keeps every action named and reachable.
    func testI11TheLargestTextKeepsEveryActionReachable() {
        for language in ["de", "tr"] {
            let app = launch(["KRIA_EDITOR_MOMENT": "1", "KRIA_EDITOR_MOMENT_CANDIDATE": "1"], language: language, textSize: "accessibility5")
            let waiting = app.buttons["moment-waiting"]
            XCTAssertTrue(waiting.waitForExistence(timeout: 30))
            shot(app, "moment-waiting-\(language)-ax5")
            waiting.tap()
            XCTAssertTrue(element(app, "moment-version-take-2").waitForExistence(timeout: 10))
            for id in ["moment-use", "moment-reject"] {
                reveal(app.buttons[id].firstMatch, in: app)
                XCTAssertFalse(app.buttons[id].firstMatch.label.isEmpty)
            }
            shot(app, "moment-versions-\(language)-ax5")
            reveal(element(app, "moment-field-text"), in: app)
            shot(app, "moment-title-\(language)-ax5")
            reveal(app.buttons["moment-undo"], in: app)
            shot(app, "moment-undo-\(language)-ax5")
            app.terminate()
        }
    }
}
