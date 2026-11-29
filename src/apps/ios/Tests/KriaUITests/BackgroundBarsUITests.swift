import XCTest

/// KRI-1656: every Talk-to-camera background is a bar on the timeline. The fixture (`-ui-testing-editor-speaker-background-bars`)
/// opens the timed-background and section gates over a lane made of one photo fill and nothing else on a 6 s edit, the common
/// case: one whole-video bar. Save goes through the stub commit transport, which keeps the lane it was sent across relaunches.
@MainActor
final class BackgroundBarsUITests: XCTestCase {
    private let windowKind = "speaker_background_window"

    private func launch(reset: Bool, extra: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-speaker-background", "-ui-testing-editor-speaker-background-bars"]
            + (reset ? ["-ui-testing-editor-speaker-background-reset"] : []) + extra
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview"].firstMatch.waitForExistence(timeout: 20))
        return app
    }

    private func block(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.buttons["native-editor-timeline-\(windowKind)-\(id)"]
    }

    private func anyBar(_ app: XCUIApplication) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "native-editor-timeline-\(windowKind)-")).firstMatch
    }

    /// The bar's span at full precision: the value the timeline bar carries under `-ui-testing-editor`
    /// ("0:02.5 to 0:05.0, selected;start=2.500;end=5.000"), since the spoken timing rounds to a tenth of a second.
    private func times(of bar: XCUIElement) -> (start: Double, end: Double) {
        let value = bar.value as? String ?? ""
        func number(_ key: String) -> Double {
            value.components(separatedBy: "\(key)=").dropFirst().first
                .flatMap { Double($0.prefix { "0123456789.-".contains($0) }) } ?? -1
        }
        return (number("start"), number("end"))
    }

    private func panel(_ app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any)["native-editor-bar-panel"].firstMatch
    }

    private func saveAndWait(_ app: XCUIApplication) {
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        XCTAssertTrue(save.isEnabled, "there is something to save")
        save.tap()
        expectation(for: NSPredicate(format: "isEnabled == false"), evaluatedWith: save)
        waitForExpectations(timeout: 10)
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    func testAWholeVideoBackgroundIsOneBarOnTheLane() {
        let app = launch(reset: true)
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-lane-background"].firstMatch.waitForExistence(timeout: 10),
                      "a background with no timed window still has the BACKGROUND lane")
        let bar = block(app, "fill-0")
        XCTAssertTrue(bar.waitForExistence(timeout: 5), "the fill is one bar")
        attach(app, "A whole-video background is one bar")
        bar.tap()
        XCTAssertTrue(panel(app).waitForExistence(timeout: 5), "a bar opens its own bottom panel")
        XCTAssertFalse(app.buttons["native-editor-inspector-done"].exists, "not the stock sheet")
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-selected-background-crop"].exists, "Crop replaces Aim")
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-selected-background-replace"].exists)
        XCTAssertTrue(app.buttons["native-editor-selected-background-remove"].exists)
        for gone in ["native-editor-selected-speaker_background_window-start", "native-editor-selected-speaker_background_window-end"] {
            XCTAssertFalse(app.descendants(matching: .any)[gone].exists, "\(gone): the span is the bar's to show, not a row")
        }
        attach(app, "A photo bar's panel")
        // The panel covers the timeline; the bar is readable again once it is closed.
        app.buttons["native-editor-bar-done"].tap()
        let span = times(of: bar)
        XCTAssertEqual(span.start, 0, accuracy: 0.001)
        XCTAssertEqual(span.end, 6, accuracy: 0.01, "over the whole 6 s video")
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-background-aim-fill-left"].exists, "no Aim control remains")
    }

    func testThePanelIsColourOnePoolGridAndTheSpeakerAndNothingElse() {
        let app = launch(reset: true)
        let tool = app.buttons["native-editor-tool-background"]
        XCTAssertTrue(tool.waitForExistence(timeout: 5))
        tool.tap()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-background-panel"].firstMatch.waitForExistence(timeout: 5))
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-background-color-title"].exists, "Colour")
        XCTAssertTrue(app.buttons["native-editor-background-visual-fixture-bg-photo"].exists, "one pool grid")
        XCTAssertTrue(app.buttons["native-editor-background-visual-fixture-bg-photo"].isSelected, "lit: the bar under the playhead shows it")
        XCTAssertFalse(app.buttons["native-editor-background-none"].exists, "removing a bar is its inspector's job")
        XCTAssertTrue(app.buttons["native-editor-background-speaker-full"].exists, "the speaker presets")
        for gone in ["native-editor-background-fill-title", "native-editor-background-sequence-title", "native-editor-background-sequence-empty",
                     "native-editor-background-aim-fill-left", "native-editor-background-fill-zoom"] {
            XCTAssertFalse(app.descendants(matching: .any)[gone].exists, "\(gone) is gone")
        }
        attach(app, "The Background tool")
        app.swipeUp()
        attach(app, "The Background tool, scrolled")
    }

    /// Controls-only Background panel (KRI-1665). Ways this breaks: the chip is missing while the edit has a full-screen opening;
    /// the cross does nothing (or leaves the chip); the explanatory lines under the speaker presets come back.
    func testTheFullScreenOpeningIsAChipAndItsCrossTakesItAway() {
        let app = launch(reset: true, extra: ["-ui-testing-editor-speaker-background-opening"])
        app.buttons["native-editor-tool-background"].tap()
        let chip = app.descendants(matching: .any)["background.fullScreenOpening"].firstMatch
        XCTAssertTrue(chip.waitForExistence(timeout: 5), "an edit that opens full screen shows the chip")
        XCTAssertTrue(app.staticTexts["Full screen"].exists, "the chip reads Full screen")
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-background-speaker-custom"].exists)
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-background-speaker-hint"].exists)
        attach(app, "The Background tool with a Full screen chip")
        let remove = app.buttons["background.fullScreenOpening.remove"]
        XCTAssertTrue(remove.isHittable)
        remove.tap()
        expectation(for: NSPredicate(format: "exists == false"), evaluatedWith: chip)
        waitForExpectations(timeout: 5)
    }

    func testTrimmingTheBarShortensItAndTheFreedSpanSavesAsHerOwnTake() {
        let app = launch(reset: true)
        let bar = block(app, "fill-0")
        XCTAssertTrue(bar.waitForExistence(timeout: 10))
        bar.tap()
        XCTAssertTrue(panel(app).waitForExistence(timeout: 5))
        app.buttons["native-editor-bar-done"].tap()
        XCTAssertFalse(panel(app).exists, "Done closes the panel")

        // The bar stays selected: its leading handle is on screen (the timeline starts at 0 s). Drag it right.
        let handle = app.descendants(matching: .any)["native-editor-trim-leading"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 5), "a selected bar shows its trim handles")
        let grip = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        grip.press(forDuration: 0.2, thenDragTo: grip.withOffset(CGVector(dx: 60, dy: 0)))

        let shortened = anyBar(app)
        XCTAssertTrue(shortened.waitForExistence(timeout: 5))
        let span = times(of: shortened)
        XCTAssertGreaterThan(span.start, 0.3, "the bar's start moved later")
        XCTAssertEqual(span.end, 6, accuracy: 0.01, "and its end stayed")
        attach(app, "The bar trimmed shorter")

        saveAndWait(app)
        app.terminate()

        // What was saved is what comes back: one shorter bar, and no left-over fill bar for the freed span.
        let reopened = launch(reset: false)
        let saved = anyBar(reopened)
        XCTAssertTrue(saved.waitForExistence(timeout: 10))
        let after = times(of: saved)
        XCTAssertEqual(after.start, span.start, accuracy: 0.0015)
        XCTAssertEqual(after.end, span.end, accuracy: 0.0015)
        XCTAssertEqual(reopened.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "native-editor-timeline-\(windowKind)-fill-")).count, 0,
                       "the freed span is her own take, not a second bar")
        XCTAssertFalse(reopened.buttons["native-editor-save"].isEnabled, "nothing unsaved after reopening")
    }

    /// Controls-only bar panel (KRI-1665). Ways this breaks: a colour bar shows Crop and Replace (it has no picture); the
    /// swatches write nothing, or light the wrong one; the file name and Starts/Ends rows come back.
    func testAColourBarsPanelIsTheSwatchesAndNothingElse() {
        let app = launch(reset: true)
        app.buttons["native-editor-tool-background"].tap()
        let green = app.buttons["native-editor-background-color-green"]
        XCTAssertTrue(green.waitForExistence(timeout: 5))
        green.tap()
        app.buttons["native-editor-background-done"].tap()
        let bar = anyBar(app)
        XCTAssertTrue(bar.waitForExistence(timeout: 5), "the colour is a bar on the lane")
        bar.tap()
        XCTAssertTrue(panel(app).waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["native-editor-selected-background-color-green"].isSelected, "the bar's colour is lit")
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-selected-background-crop"].exists, "a colour has no picture to crop")
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-selected-background-replace"].exists)
        attach(app, "A colour bar's panel")
        app.buttons["native-editor-selected-background-color-black"].tap()
        XCTAssertTrue(app.buttons["native-editor-selected-background-color-black"].isSelected)
        XCTAssertFalse(app.buttons["native-editor-selected-background-color-green"].isSelected)
        app.buttons["native-editor-bar-done"].tap()
        XCTAssertTrue(app.buttons["native-editor-save"].isEnabled, "the colour change is an unsaved edit")
        // One undo step takes the colour back to green.
        app.buttons["native-editor-undo"].tap()
        anyBar(app).tap()
        XCTAssertTrue(app.buttons["native-editor-selected-background-color-green"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["native-editor-selected-background-color-green"].isSelected, "Undo restores the colour in one step")
    }

    func testRemovingTheOnlyBarClearsTheBackground() {
        let app = launch(reset: true)
        let bar = block(app, "fill-0")
        XCTAssertTrue(bar.waitForExistence(timeout: 10))
        bar.tap()
        app.buttons["native-editor-selected-background-remove"].tap()
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-lane-background"].firstMatch.waitForExistence(timeout: 2),
                       "no bar left: the lane goes")
        XCTAssertFalse(panel(app).exists, "and the panel closes with it")
        saveAndWait(app)
        app.terminate()

        let reopened = launch(reset: false)
        XCTAssertTrue(reopened.buttons["native-editor-save"].waitForExistence(timeout: 10))
        XCTAssertFalse(reopened.descendants(matching: .any)["native-editor-lane-background"].firstMatch.exists, "the cleared background stays cleared")
    }

    func testCropOpensFromTheBarsPanel() {
        let app = launch(reset: true)
        let bar = block(app, "fill-0")
        XCTAssertTrue(bar.waitForExistence(timeout: 10))
        bar.tap()
        let crop = app.descendants(matching: .any)["native-editor-selected-background-crop"].firstMatch
        XCTAssertTrue(crop.waitForExistence(timeout: 5))
        crop.tap()
        // The fixture's pool photo has no file to draw on, so the honest "couldn't load" state shows; with a real photo the
        // crop editor opens (its gestures are the shared KriaCropEditor's, covered by the clip crop tests).
        let opened = app.descendants(matching: .any)["native-editor-background-crop"].firstMatch
        let unavailable = app.descendants(matching: .any)["native-editor-background-crop-unavailable"].firstMatch
        XCTAssertTrue(opened.waitForExistence(timeout: 5) || unavailable.waitForExistence(timeout: 5), "the Crop screen is up")
        attach(app, "The Crop screen")
        app.buttons["native-editor-background-screen-done"].tap()   // back to the bar's panel
        XCTAssertTrue(panel(app).waitForExistence(timeout: 5))
        app.buttons["native-editor-bar-done"].tap()
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        XCTAssertFalse(save.isEnabled, "opening Crop writes nothing")
    }
}
