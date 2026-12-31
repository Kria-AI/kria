import XCTest

/// Kria's ideas and the versions of a shot in the editor, against the offline server (`VisualIdeasUITestFixture.EditorServer`).
/// The D numbers are those of "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor
final class VisualShotUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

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

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        XCTAssertTrue(element.isHittable, "\(element) can be reached")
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
}
