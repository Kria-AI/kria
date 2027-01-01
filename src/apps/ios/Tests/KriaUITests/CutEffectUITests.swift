import XCTest

/// KRI-1830, KRI-1831: generated transitions and the loop in the clip panel's Transition tab, against the offline server
/// (`CutEffectUITestFixture`). The T numbers are those of docs/pipelines/cut-effects-iphone.md.
@MainActor
final class CutEffectUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
        executionTimeAllowance = 300
    }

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

    /// Selects the clip and opens its Transition tab. The timeline leaves out clips past its edge, so it is zoomed out first.
    private func openTransition(_ app: XCUIApplication, clip: Int) {
        let first = element(app, "native-editor-clip-1"), wanted = element(app, "native-editor-clip-\(clip + 1)")
        XCTAssertTrue(first.waitForExistence(timeout: 30))
        for _ in 0..<3 where !wanted.exists { first.pinch(withScale: 0.3, velocity: -1) }
        XCTAssertTrue(wanted.waitForExistence(timeout: 5), "clip \(clip + 1) is on the timeline")
        wanted.tap()
        let button = app.buttons["native-editor-clip-transition"]
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        let tools = app.scrollViews.containing(.button, identifier: "native-editor-clip-transition").firstMatch
        // Asking whether a button past the screen's edge can be tapped fails the test, so its frame is compared.
        for _ in 0..<5 where !app.windows.firstMatch.frame.contains(button.frame) { tools.swipeLeft() }
        button.tap()
        XCTAssertTrue(element(app, "native-editor-clip-transition-cut").waitForExistence(timeout: 10))
    }

    /// Scrolls the panel until the middle of the element is in view. The drag stays at the panel's left edge, off its buttons
    /// and switches, but inside the scroll view: the margin beside it scrolls nothing.
    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        XCTAssertTrue(element.waitForExistence(timeout: 10), "\(element) is in the panel")
        let panel = app.scrollViews["native-editor-clip-scroll"].firstMatch
        for _ in 0..<20 {
            let view = panel.frame, away = element.frame.midY - view.midY
            if abs(away) < view.height * 0.35 { break }
            let step = min(abs(away), view.height * 0.6) / view.height * (away > 0 ? 1 : -1)
            let before = element.frame.midY
            panel.coordinate(withNormalizedOffset: .init(dx: 0.02, dy: 0.5 + step / 2))
                .press(forDuration: 0.05, thenDragTo: panel.coordinate(withNormalizedOffset: .init(dx: 0.02, dy: 0.5 - step / 2)),
                       withVelocity: .slow, thenHoldForDuration: 0.2)
            // The end of the panel: the first or last rows never reach its middle.
            if abs(element.frame.midY - before) < 2 { break }
        }
        XCTAssertTrue(element.isHittable, "\(element) is reachable")
    }

    private func tap(_ id: String, in app: XCUIApplication) {
        let button = element(app, id)
        reveal(button, in: app)
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: button)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 10), .completed, "\(id) can be tapped")
        button.tap()
    }

    private func waitFor(_ element: XCUIElement, _ state: String) {
        let reached = XCTNSPredicateExpectation(predicate: NSPredicate(format: state), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [reached], timeout: 20), .completed, "\(element): \(state)")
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

    /// The ideas are there without a tap or a word typed, and one tap on the button makes a version.
    private func makeVersion(_ app: XCUIApplication, version: Int = 0) {
        XCTAssertTrue(element(app, "cut-effect-idea-0").waitForExistence(timeout: 15))
        if version == 0 {
            XCTAssertFalse(element(app, "cut-effect-version-0").exists, "nothing is made before a tap")
            XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS '$'")).count, 0, "T19: no price")
            shot(app, "cut-effect-ideas")
            reveal(element(app, "cut-effect-make"), in: app)
            shot(app, "cut-effect-make")
        }
        tap("cut-effect-make", in: app)
        XCTAssertTrue(element(app, "cut-effect-version-\(version)").waitForExistence(timeout: 10))
    }

    /// T1, T3, T7: without the feature the tab is as before. With it an idea is waiting, and it is made, compared with
    /// the normal cut, used and removed.
    func testT1T3T7ATransitionIsMadeComparedUsedAndRemoved() {
        let off = launch(enabled: false)
        openTransition(off, clip: 0)
        XCTAssertFalse(element(off, "cut-effect-wish").exists)
        off.terminate()

        let app = launch()
        openTransition(app, clip: 0)
        makeVersion(app)
        let version = element(app, "cut-effect-version-0"), normal = element(app, "cut-effect-normal")
        waitFor(version, "enabled == true")
        XCTAssertTrue(normal.isSelected, "T7: a finished version waits to be used")
        tap("cut-effect-compare", in: app)
        XCTAssertTrue(element(app, "cut-effect-compare-video").waitForExistence(timeout: 20))
        shot(app, "cut-effect-compare-version")
        app.segmentedControls.buttons["Normal cut"].tap()
        let plain = NSPredicate(format: "identifier == 'cut-effect-compare-video' AND label == 'Normal cut'")
        XCTAssertTrue(app.descendants(matching: .any).matching(plain).firstMatch.waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "cut-effect-compare-failed").exists)
        app.buttons["Close"].firstMatch.tap()
        tap("cut-effect-version-0", in: app)
        waitFor(version, "selected == true")
        shot(app, "cut-effect-used")
        // T20: the normal cut hides the version, and a tap brings it back.
        tap("cut-effect-normal", in: app)
        waitFor(normal, "selected == true")
        XCTAssertFalse(version.isSelected)
        tap("cut-effect-version-0", in: app)
        waitFor(version, "selected == true")
        XCTAssertFalse(normal.isSelected)
        tap("cut-effect-remove", in: app)
        XCTAssertTrue(element(app, "cut-effect-version-0").waitForNonExistence(timeout: 10))
    }

    /// T14: an opening that closes the loop leaves nothing to buy. Otherwise the last clip offers the loop, and its preview
    /// goes round: the end, the start and the end again.
    func testT14TheLoopIsPlayedAcrossItsJoin() {
        let closed = launch(["OPENING"])
        openTransition(closed, clip: 2)
        XCTAssertTrue(element(closed, "cut-effect-opening-closes").waitForExistence(timeout: 10))
        XCTAssertFalse(element(closed, "cut-effect-wish").exists)
        closed.terminate()

        let app = launch()
        openTransition(app, clip: 2)
        makeVersion(app)
        XCTAssertTrue(element(app, "cut-effect-compare").waitForExistence(timeout: 20))
        tap("cut-effect-compare", in: app)
        let video = element(app, "cut-effect-compare-video")
        XCTAssertTrue(video.waitForExistence(timeout: 30))
        let round = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            (Int(video.value as? String ?? "") ?? 0) >= 3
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
        XCTAssertFalse(element(app, "cut-effect-version-0").isEnabled)
        XCTAssertFalse(element(app, "cut-effect-compare").exists)
        XCTAssertFalse(element(app, "cut-effect-version-1").exists)
        makeVersion(app, version: 1)
        XCTAssertTrue(element(app, "cut-effect-compare").waitForExistence(timeout: 20))
        reveal(element(app, "cut-effect-compare"), in: app)
        shot(app, "cut-effect-german-large")
        reveal(element(app, "cut-effect-remove"), in: app)
    }

    /// The page for the whole video: every idea shows its own cut, and the second one can be picked.
    func testTheWholeVideosIdeasShowTheirCuts() {
        let app = launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        let page = app.buttons["visuals-transition-ideas"]
        XCTAssertTrue(page.waitForExistence(timeout: 10))
        for _ in 0..<6 where !page.isHittable { app.swipeUp() }
        page.tap()
        let second = element(app, "cut-effect-idea-1")
        XCTAssertTrue(second.waitForExistence(timeout: 15))
        XCTAssertTrue(element(app, "cut-effect-idea-0").isSelected)
        for _ in 0..<4 where !second.isHittable { app.swipeUp() }
        second.tap()
        waitFor(second, "selected == true")
        XCTAssertFalse(element(app, "cut-effect-idea-0").isSelected)
        XCTAssertEqual(element(app, "cut-effect-make").label, "Make loop", "T22: the button makes the marked idea")
        shot(app, "cut-effect-whole-video")
    }

    /// T18: shots that don't connect say so, and one typed prompt is enough to get a version all the same.
    func testT18OneTypedPromptIsEnough() {
        let app = launch(["PLAIN"])
        openTransition(app, clip: 0)
        XCTAssertTrue(element(app, "cut-effect-advice").waitForExistence(timeout: 15))
        XCTAssertFalse(element(app, "cut-effect-idea-0").exists)
        tap("cut-effect-wish", in: app)
        element(app, "cut-effect-wish").typeText("The sun becomes a coin")
        tap("cut-effect-wish-send", in: app)
        XCTAssertTrue(element(app, "cut-effect-idea-0").waitForExistence(timeout: 15))
        let inView = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isHittable == true"), object: element(app, "cut-effect-make"))
        XCTAssertEqual(XCTWaiter.wait(for: [inView], timeout: 5), .completed, "the panel shows the new idea")
        XCTAssertTrue(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'The sun becomes a coin'")).firstMatch.exists)
        XCTAssertTrue(element(app, "cut-effect-idea-0").isSelected, "T22: her own idea is the one that is made")
        shot(app, "cut-effect-own-idea")
        tap("cut-effect-make", in: app)
        XCTAssertTrue(element(app, "cut-effect-version-0").waitForExistence(timeout: 10))
    }
}
