import XCTest

/// KRI-1830, KRI-1831: generated transitions and the loop in the clip panel's Transition tab, against the offline server
/// (`CutEffectUITestFixture`). The T numbers are those of docs/pipelines/cut-effects-iphone.md.
@MainActor
final class CutEffectUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(_ flags: [String] = [], enabled: Bool = true, language: String? = nil, textSize: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-montage-layout", "-ui-testing-editor-live-preview",
                               "-ui-testing-editor-split-persistence-reset"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1"]
        if enabled { app.launchEnvironment["KRIA_EDITOR_CUT_EFFECT"] = "1" }
        for flag in flags { app.launchEnvironment["KRIA_EDITOR_CUT_EFFECT_" + flag] = "1" }
        if let textSize { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = textSize }
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// Selects the clip and opens its Transition tab.
    private func openTransition(_ app: XCUIApplication, clip: Int) {
        let wanted = element(app, "native-editor-clip-\(clip + 1)")
        XCTAssertTrue(wanted.waitForExistence(timeout: 30))
        for _ in 0..<8 where !wanted.isHittable { element(app, "native-editor-clip-1").swipeLeft() }
        wanted.tap()
        let button = app.buttons["native-editor-clip-transition"]
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        button.tap()
        XCTAssertTrue(element(app, "native-editor-clip-transition-cut").waitForExistence(timeout: 10))
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication, up: Bool = false) {
        for _ in 0..<30 where !(element.exists && element.isHittable) {
            app.coordinate(withNormalizedOffset: .init(dx: 0.04, dy: up ? 0.62 : 0.8))
                .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: .init(dx: 0.04, dy: up ? 0.8 : 0.62)), withVelocity: .slow, thenHoldForDuration: 0.2)
        }
        XCTAssertTrue(element.exists && element.isHittable, "\(element) is reachable")
    }

    private func tap(_ id: String, in app: XCUIApplication, up: Bool = false) {
        let button = element(app, id)
        _ = button.waitForExistence(timeout: 5)
        reveal(button, in: app, up: up)
        button.tap()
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

    private func makeVersion(_ app: XCUIApplication) {
        tap("cut-effect-look", in: app)
        XCTAssertTrue(element(app, "cut-effect-add").waitForExistence(timeout: 10))
        shot(app, "cut-effect-advice")
        tap("cut-effect-add", in: app)
        XCTAssertTrue(element(app, "cut-effect-state").waitForExistence(timeout: 10), "the normal cut plays and says so")
        XCTAssertFalse(element(app, "cut-effect-make").exists, "nothing is for sale before a price")
        tap("cut-effect-starter-first", in: app)
        tap("cut-effect-price", in: app)
        XCTAssertTrue(element(app, "cut-effect-make").waitForExistence(timeout: 10))
        shot(app, "cut-effect-price")
        tap("cut-effect-make", in: app)
        XCTAssertTrue(element(app, "cut-effect-version-0").waitForExistence(timeout: 10))
    }

    /// T1, T3, T7: without the feature the tab is as before. With it a transition is looked at, priced, made, compared with
    /// the normal cut, used and removed.
    func testT1T3T7ATransitionIsMadeComparedUsedAndRemoved() {
        let off = launch(enabled: false)
        openTransition(off, clip: 0)
        XCTAssertFalse(element(off, "cut-effect-look").exists)
        off.terminate()

        let app = launch()
        openTransition(app, clip: 0)
        makeVersion(app)
        let use = element(app, "cut-effect-use")
        XCTAssertTrue(use.waitForExistence(timeout: 20), "a finished version waits to be used")
        tap("cut-effect-compare", in: app, up: true)
        XCTAssertTrue(element(app, "cut-effect-compare-video").waitForExistence(timeout: 20))
        shot(app, "cut-effect-compare-version")
        app.segmentedControls.buttons["Normal cut"].tap()
        let normal = NSPredicate(format: "identifier == 'cut-effect-compare-video' AND label == 'Normal cut'")
        XCTAssertTrue(app.descendants(matching: .any).matching(normal).firstMatch.waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "cut-effect-compare-failed").exists)
        app.buttons["Close"].tap()
        tap("cut-effect-use", in: app, up: true)
        XCTAssertTrue(use.waitForNonExistence(timeout: 10))
        shot(app, "cut-effect-used")
        reveal(app.switches["cut-effect-on"].firstMatch, in: app)
        shot(app, "cut-effect-settings")
        tap("cut-effect-remove", in: app)
        XCTAssertTrue(element(app, "cut-effect-version-0").waitForNonExistence(timeout: 10))
    }

    /// T14: an opening that closes the loop leaves nothing to buy. Otherwise the last clip offers the loop, and its preview
    /// goes round: the end, the start and the end again.
    func testT14TheLoopIsPlayedAcrossItsJoin() {
        let closed = launch(["OPENING"])
        openTransition(closed, clip: 2)
        XCTAssertTrue(element(closed, "cut-effect-opening-closes").waitForExistence(timeout: 10))
        XCTAssertFalse(element(closed, "cut-effect-look").exists)
        closed.terminate()

        let app = launch()
        openTransition(app, clip: 2)
        makeVersion(app)
        XCTAssertTrue(element(app, "cut-effect-use").waitForExistence(timeout: 20))
        tap("cut-effect-compare", in: app, up: true)
        let video = element(app, "cut-effect-compare-video")
        XCTAssertTrue(video.waitForExistence(timeout: 30))
        let round = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            MainActor.assumeIsolated { (Int(video.value as? String ?? "") ?? 0) >= 3 }
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [round], timeout: 40), .completed)
        shot(app, "cut-effect-loop")
    }

    /// T6, T16: in German at the largest text, a version the check refused says why, cannot be used and orders nothing by
    /// itself. The next one is ordered by hand, and every step is reachable.
    func testT6T16ARefusedVersionLeavesTheCutInGermanAtTheLargestText() {
        let app = launch(["REJECT"], language: "de", textSize: "accessibility5")
        openTransition(app, clip: 0)
        makeVersion(app)
        let reason = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'The picture jumps in the middle.'")).firstMatch
        XCTAssertTrue(reason.waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "cut-effect-use").exists)
        XCTAssertFalse(element(app, "cut-effect-version-1").exists)
        tap("cut-effect-starter-first", in: app)
        tap("cut-effect-price", in: app)
        XCTAssertTrue(element(app, "cut-effect-make").waitForExistence(timeout: 10))
        tap("cut-effect-make", in: app)
        XCTAssertTrue(element(app, "cut-effect-use").waitForExistence(timeout: 20))
        reveal(element(app, "cut-effect-use"), in: app, up: true)
        shot(app, "cut-effect-german-large")
        reveal(element(app, "cut-effect-remove"), in: app)
    }
}
