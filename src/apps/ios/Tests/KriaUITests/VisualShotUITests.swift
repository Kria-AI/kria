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
        // Inside the panel: a swipe that starts on its header, or on the preview, does not scroll it.
        let panel = app.scrollViews.matching(NSPredicate(format: "identifier IN %@", ["native-editor-shot-scroll", "native-editor-visuals-scroll"])).firstMatch
        for _ in 0..<12 where !element.isHittable {
            let from = panel.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7))
            from.press(forDuration: 0.05, thenDragTo: panel.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.1)))
        }
        XCTAssertTrue(element.isHittable, "\(element) can be reached")
    }

    private func openEditor(language: String? = nil, largestText: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-montage-layout"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["KRIA_EDITOR_VISUAL_IDEAS": "1", "UI_TEST_REDUCE_MOTION": "1"]
        // The editor's screen tests set the text size here; the system setting does not reach them.
        if largestText { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = "accessibility5" }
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
        wait(for: element(app, "visual-compare"), "value CONTAINS %@", "50")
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
        XCTAssertFalse(element(app, "visual-compare").exists, "the editor shows the video again")
        XCTAssertFalse(hint.exists, "the first shot's idea was taken")
    }

    func testS7AChangedClipIsOneClipAndSwitchesToTheOriginalAndBack() {
        let app = openEditor()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let idea = app.buttons["visuals-idea"].firstMatch
        XCTAssertTrue(idea.waitForExistence(timeout: 10))
        idea.tap()
        let make = app.buttons["visual-shot-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        reveal(make, in: app)
        make.tap()
        let version = app.buttons["visual-version"].firstMatch
        XCTAssertTrue(version.waitForExistence(timeout: 10))
        wait(for: version, "selected == true")
        app.buttons["native-editor-shot-done"].tap()

        let original = app.buttons["native-editor-shot-original"], changed = app.buttons["native-editor-shot-ai"]
        let clip = app.descendants(matching: .any).matching(identifier: "native-editor-clip-1").firstMatch
        if !original.exists {
            XCTAssertTrue(clip.waitForExistence(timeout: 10))
            clip.tap()
        }
        XCTAssertTrue(original.waitForExistence(timeout: 10))
        shot(app, "timeline-changed-clip")
        original.tap()
        XCTAssertTrue(changed.waitForExistence(timeout: 2), "at once, without the server")
        shot(app, "timeline-original-clip")
        app.buttons["native-editor-change-with-ai"].tap()
        wait(for: app.buttons["visual-version-original"], "selected == true")
        app.buttons["native-editor-shot-done"].tap()
        XCTAssertTrue(changed.waitForExistence(timeout: 10))
        changed.tap()
        XCTAssertTrue(original.waitForExistence(timeout: 2))
    }

    func testD9TheShotPanelInTheLargestGermanTextReachesItsButton() {
        let app = openEditor(language: "de", largestText: true)
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let idea = app.buttons["visuals-idea"].firstMatch
        XCTAssertTrue(idea.waitForExistence(timeout: 10))
        reveal(idea, in: app)
        shot(app, "visuals-suggested-de-largest")
        idea.tap()
        let make = app.buttons["visual-shot-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        shot(app, "visual-shot-open-de-largest")
        reveal(make, in: app)
        XCTAssertTrue(app.frame.contains(make.frame), "the button is not cut off")
        shot(app, "visual-shot-ideas-de-largest")
    }
}
