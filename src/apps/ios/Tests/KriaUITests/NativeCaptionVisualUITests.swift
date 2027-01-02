import XCTest

@MainActor
final class NativeCaptionVisualUITests: XCTestCase {
    /// Polls until `condition` holds; a timeout is the assertion failure.
    private func waitUntil(_ what: String, timeout: TimeInterval = 10, file: StaticString = #filePath, line: UInt = #line, _ condition: @escaping () -> Bool) {
        let met = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in condition() }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [met], timeout: timeout), .completed, what, file: file, line: line)
    }

    func testCaptionSizePositionScopesAndGestureChoice() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-talking-captions", "-ui-testing-editor-live-preview", "-ui-testing-editor-caption-style-scope"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-captions"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-captions"].tap()
        let row = app.buttons["native-editor-caption-row-native-caption-0"]
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        row.tap()
        app.buttons["native-editor-caption-edit-done"].tap()
        app.buttons["native-editor-captions-tab-Style"].tap()
        let scope = app.segmentedControls["native-editor-caption-style-scope"]
        let scroll = app.scrollViews["native-editor-captions-scroll"]
        // Scroll a control wholly inside the panel before using it. `isHittable` alone also passes when only a few
        // points of a control show above the tool rail (an iPhone 17 Pro Max opens Style with the scope there): the
        // tap lands on that sliver and can miss, and the size slider below it stays hidden (KRI-1786).
        // Only the vertical extent counts (1 pt slack): the panel's reported x can be 36.000000000000036.
        func inPanel(_ element: XCUIElement) -> Bool {
            let panel = scroll.frame, frame = element.frame
            return frame.minY >= panel.minY - 1 && frame.maxY <= panel.maxY + 1
        }
        func reveal(_ element: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
            for _ in 0..<5 where !inPanel(element) {
                if element.frame.midY > scroll.frame.midY { scroll.swipeUp() } else { scroll.swipeDown() }
            }
            XCTAssertTrue(inPanel(element), "\(element.frame) is not wholly inside the panel \(scroll.frame)", file: file, line: line)
        }
        reveal(scope)
        XCTAssertTrue(scope.isHittable)
        scope.buttons["Line 1"].tap()
        XCTAssertTrue(scope.buttons["Line 1"].isSelected)
        let size = app.sliders["native-editor-caption-size"]
        reveal(size)
        XCTAssertTrue(size.isHittable)
        size.adjust(toNormalizedSliderPosition: 0.2)
        let top = app.buttons["native-editor-caption-position-top"]
        reveal(top)
        XCTAssertTrue(top.isHittable)
        top.tap()
        let lineShot = XCTAttachment(screenshot: app.screenshot())
        lineShot.name = "caption-style-line-size-position"; lineShot.lifetime = .keepAlways; add(lineShot)
        reveal(scope)
        scope.buttons["All captions"].tap()
        reveal(size)
        // KRI-1779: the far end of the size slider goes past the earlier 160 px top.
        size.adjust(toNormalizedSliderPosition: 1)
        let largest = Int((size.value as? String)?.split(separator: " ").first ?? "") ?? 0
        XCTAssertGreaterThan(largest, 200, "size slider value: \(String(describing: size.value))")
        size.adjust(toNormalizedSliderPosition: 0.15)
        let middle = app.buttons["native-editor-caption-position-middle"]
        reveal(middle)
        middle.tap()
        let allShot = XCTAttachment(screenshot: app.screenshot())
        allShot.name = "caption-style-all-size-position"; allShot.lifetime = .keepAlways; add(allShot)
        app.buttons["native-editor-captions-done"].tap()
        let caption = app.descendants(matching: .any)["native-editor-preview-caption_cue-native-caption-0"].firstMatch
        XCTAssertTrue(caption.waitForExistence(timeout: 10))

        // A caption drags like authored text. Ways this breaks, each checked below:
        // 1. no frozen still is cut for a caption, so the picture stays put under the finger and jumps on release;
        // 2. the drag rebuilds the preview per sample instead of moving the still (no live samples);
        // 3. a scope sheet blocks the next gesture, or the change is lost / doubled on release;
        // 4. a second drag right after the first does nothing.
        let preview = app.descendants(matching: .any)["native-editor-preview"].firstMatch
        func liveSamples() -> Int {
            Int((preview.value as? String)?.components(separatedBy: ";").first?.replacingOccurrences(of: "liveTextSamples:", with: "") ?? "") ?? 0
        }
        let stillReady = NSPredicate { _, _ in (preview.value as? String ?? "").contains("captionStillReady:true") }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: stillReady, object: preview)], timeout: 15), .completed,
                       "The selected caption's frozen still must be ready before the drag")
        // The object's accessibility frame is canvas-sized (its hit shape); where it is drawn is in its value.
        func position() -> CGPoint? {
            guard let value = caption.value as? String, let range = value.range(of: "position ") else { return nil }
            let numbers = value[range.upperBound...].split(separator: ",").prefix(2)
                .map { Double($0.trimmingCharacters(in: CharacterSet(charactersIn: " %"))) }
            guard numbers.count == 2, let x = numbers[0], let y = numbers[1] else { return nil }
            return CGPoint(x: x, y: y)
        }
        func waitForMove(from start: CGPoint, by drag: CGVector, _ label: String) {
            let canvas = preview.frame.size
            let expected = CGPoint(x: drag.dx / canvas.width * 100, y: drag.dy / canvas.height * 100)
            let moved = NSPredicate { _, _ in
                guard let now = position() else { return false }
                return abs(now.x - start.x - expected.x) <= 3 && abs(now.y - start.y - expected.y) <= 3
            }
            XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: moved, object: caption)], timeout: 10), .completed,
                           "\(label): caption at \(String(describing: position())) from \(start), expected a move of \(expected)%")
        }
        let samplesBefore = liveSamples()
        guard let first = position() else { return XCTFail("caption position unreadable: \(String(describing: caption.value))") }
        let start = caption.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: first.y / 100))
            .withOffset(CGVector(dx: (first.x / 100 - 0.5) * preview.frame.width, dy: 0))
        let drag = CGVector(dx: 20, dy: -30)
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(drag), withVelocity: 20, thenHoldForDuration: 0.1)
        XCTAssertGreaterThan(liveSamples() - samplesBefore, 4, "The caption's own pixels must follow the finger, like text")
        // The drag applies to this caption at once; carrying it to every caption is an optional button, never a sheet.
        XCTAssertFalse(app.buttons["All captions in this video"].exists)
        waitForMove(from: first, by: drag, "first drag")
        let choice = app.buttons["Apply to all captions"]
        XCTAssertTrue(choice.waitForExistence(timeout: 5))
        let choiceShot = XCTAttachment(screenshot: app.screenshot())
        choiceShot.name = "caption-gesture-scope-choice"; choiceShot.lifetime = .keepAlways; add(choiceShot)
        // A second drag works straight away, with the offer still up: nothing blocks it.
        guard let second = position() else { return XCTFail("caption position unreadable after the first drag") }
        let again = caption.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: second.y / 100))
            .withOffset(CGVector(dx: (second.x / 100 - 0.5) * preview.frame.width, dy: 0))
        let back = CGVector(dx: -16, dy: 24)
        again.press(forDuration: 0.1, thenDragTo: again.withOffset(back))
        waitForMove(from: second, by: back, "second drag")
        XCTAssertTrue(choice.waitForExistence(timeout: 5))
        choice.tap()
        XCTAssertFalse(choice.waitForExistence(timeout: 1))
    }

    func testLegacyServerAllowsOpeningVisualImporterAndAddingCard() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-legacy-visuals", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let add = app.buttons["native-editor-import-visual"]
        XCTAssertTrue(add.waitForExistence(timeout: 5))
        XCTAssertTrue(add.isEnabled)
        add.tap()
        XCTAssertTrue(app.buttons["upload-source-photos"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["upload-source-files"].isHittable)
        XCTAssertFalse(app.buttons["source-upload"].exists, "The creator already chose to import")
        app.navigationBars["Add photo or video"].buttons["Done"].tap()
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        app.buttons["Text cards"].tap()
        app.buttons["native-editor-card-preset-simple"].tap()
        let text = app.textFields["native-editor-new-card-text"]
        let multiline = app.textViews["native-editor-new-card-text"]
        let input = text.exists ? text : multiline
        XCTAssertTrue(input.waitForExistence(timeout: 5))
        app.scrollViews["native-editor-visuals-scroll"].swipeUp()
        XCTAssertTrue(input.isHittable)
        input.tap()
        input.typeText("My visual card")
        // An unfinished card survives closing the panel and switching tools (merged draft-survival check).
        app.buttons["native-editor-visuals-done"].tap()
        app.buttons["native-editor-tool-captions"].tap()
        app.buttons["native-editor-tool-visuals"].tap()
        XCTAssertTrue(input.waitForExistence(timeout: 5))
        XCTAssertEqual(input.value as? String, "My visual card")
        app.scrollViews["native-editor-visuals-scroll"].swipeUp()
        app.buttons["Add card"].tap()
        XCTAssertTrue(app.buttons["native-editor-remove-visual"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Edit text card"].exists)
        XCTAssertFalse(app.buttons["native-editor-import-visual"].exists)
        app.buttons["native-editor-visuals-tab-Animation"].tap()
        XCTAssertFalse(app.buttons["native-editor-text-inspector-done"].exists)
    }

    /// KRI-1665: a value appears only inside the control that changes it.
    private func assertVisualEditShowsOnlyControls(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let zoom = app.sliders["native-editor-visual-zoom"].value as? String ?? ""
        XCTAssertTrue(zoom.hasSuffix("×"), "the Zoom value lives in the control: \(zoom)", file: file, line: line)
        XCTAssertTrue(app.buttons["native-editor-visual-layer-forward"].exists, file: file, line: line)
        XCTAssertTrue(app.buttons["native-editor-visual-layer-back"].exists, file: file, line: line)
        XCTAssertFalse(app.staticTexts["Start (seconds)"].exists, "no timing fields that repeat the timeline", file: file, line: line)
        XCTAssertFalse(app.staticTexts["End (seconds)"].exists, file: file, line: line)
        XCTAssertFalse(app.staticTexts["Choose Fullscreen to adjust Fit or Fill."].exists, file: file, line: line)
        XCTAssertFalse(app.staticTexts["Drag to position. Use the corner to resize or rotate."].exists, file: file, line: line)
    }

    func testVisualsOnThePhoneHaveNoSpeedControl() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text", "-ui-testing-editor-device"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let visual = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(visual.waitForExistence(timeout: 20))
        visual.tap()
        XCTAssertFalse(app.sliders["native-editor-visual-playback-rate"].exists, "the phone has no visual speed path")
        app.buttons["native-editor-visuals-tab-Style"].tap()
        XCTAssertTrue(app.sliders["native-editor-visual-zoom"].waitForExistence(timeout: 10))
        assertVisualEditShowsOnlyControls(app)
        XCTAssertFalse(app.staticTexts["Speed and looks aren’t available yet for edits rendered on this iPhone."].exists)
        XCTAssertFalse(app.staticTexts["Clip duration"].exists)
    }

    func testVisualControlsEditAndPlaybackRemainAvailable() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let visual = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(visual.waitForExistence(timeout: 20))
        visual.tap()
        // A freshly rendered still can briefly inherit the canvas identifier. Only the
        // interaction surface publishes the geometry and danger-guide diagnostics.
        let preview = app.descendants(matching: .any).matching(NSPredicate(
            format: "identifier == %@ AND value CONTAINS %@", "native-editor-preview", "dangerGuideLast:"
        )).firstMatch
        XCTAssertTrue(app.descendants(matching: .any)["Video preview"].firstMatch.waitForExistence(timeout: 15))
        let picture = app.descendants(matching: .any)["native-editor-preview-visual_block-paper-media"].firstMatch
        XCTAssertTrue(picture.waitForExistence(timeout: 5))
        for (edge, destination) in [("right", CGVector(dx: 0.9, dy: 0.5)),
                                    ("left", CGVector(dx: 0.06, dy: 0.5)),
                                    ("top", CGVector(dx: 0.5, dy: 0.08)),
                                    ("bottom", CGVector(dx: 0.5, dy: 0.94))] {
            let center = CGVector(dx: 0.5, dy: 0.5)
            let mediaStart = picture.coordinate(withNormalizedOffset: center)
            let mediaEnd = preview.coordinate(withNormalizedOffset: destination)
            mediaStart.press(forDuration: 0.1, thenDragTo: mediaEnd, withVelocity: 100, thenHoldForDuration: 0.1)
            let warned = NSPredicate { _, _ in
                (preview.value as? String)?.components(separatedBy: "dangerGuideLast:").last?
                    .components(separatedBy: ",").contains(edge) == true
            }
            XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: warned, object: preview)], timeout: 5), .completed,
                           "The live media footprint must warn at the \(edge) boundary")
            XCTAssertFalse(app.descendants(matching: .any)["native-editor-danger-guide"].firstMatch.exists)
            // The overlay can snap or clamp inside the canvas. Start the return from its actual center.
            picture.coordinate(withNormalizedOffset: center)
                .press(forDuration: 0.1, thenDragTo: preview.coordinate(withNormalizedOffset: center), withVelocity: 100, thenHoldForDuration: 0.1)
            let cleared = NSPredicate(format: "value ENDSWITH %@", "dangerGuideLast:")
            XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: cleared, object: preview)], timeout: 5), .completed,
                           "Moving the media back inside clears the warning")
        }
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "media-danger-guide-cleared"; shot.lifetime = .keepAlways; add(shot)
        // KRI-170: only the panel handle grows the panel now (the timeline
        // handle resizes just the preview).
        let handle = app.descendants(matching: .any)["native-editor-panel-resize"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        let start = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0)).withOffset(CGVector(dx: 0, dy: 10))
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -180)))
        XCTAssertTrue(app.sliders["native-editor-visual-playback-rate"].exists, "the cloud renderer keeps one Speed control")
        app.buttons["native-editor-visuals-tab-Style"].tap()
        for name in ["native-editor-visual-zoom", "native-editor-visual-rotation"] {
            let slider = app.sliders[name]
            XCTAssertTrue(slider.waitForExistence(timeout: 5))
            XCTAssertTrue(slider.isEnabled)
            let before = slider.value as? String
            slider.adjust(toNormalizedSliderPosition: 0.65)
            XCTAssertNotEqual(slider.value as? String, before, name)
        }
        assertVisualEditShowsOnlyControls(app)
        XCTAssertFalse(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Fit'")).firstMatch.exists, "Fit is hidden for an overlay")
        XCTAssertTrue(app.buttons["Overlay"].isSelected)
        XCTAssertTrue(app.buttons["Fullscreen"].exists)
        XCTAssertFalse(app.buttons["native-editor-visual-layer-forward"].isEnabled, "a lone visual has nothing above or below it")
        XCTAssertFalse(app.buttons["native-editor-visual-layer-back"].isEnabled)
        app.buttons["native-editor-visuals-tab-Animation"].tap()
        app.buttons["In animation Fade"].tap()
        XCTAssertTrue(app.buttons["In animation Fade"].isSelected)
        app.buttons["native-editor-visual-animation-phase-tab-Loop"].tap()
        app.buttons["Loop animation Float"].tap()
        XCTAssertTrue(app.buttons["Loop animation Float"].isSelected)
        let toggle = app.buttons["native-editor-visual-animation-preview-toggle"]
        let animationScroll = app.scrollViews["native-editor-visuals-scroll"]
        for _ in 0..<4 where !toggle.isHittable { animationScroll.swipeUp() }
        XCTAssertEqual(toggle.label, "Play previews")
        toggle.tap()
        XCTAssertEqual(toggle.label, "Pause previews")
        toggle.tap()
        let speed = app.sliders["native-editor-visual-animation-speed"]
        XCTAssertTrue(speed.isEnabled)
        let previousSpeed = speed.value as? String
        speed.adjust(toNormalizedSliderPosition: 0.8)
        XCTAssertNotEqual(speed.value as? String, previousSpeed)
        // The tall panel now covers the transport (KRI-170); collapse it back
        // before checking playback is still available.
        // A small overshoot: a long pull past the bottom closes the panel (KRI-253).
        let raised = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0)).withOffset(CGVector(dx: 0, dy: 10))
        raised.press(forDuration: 0.1, thenDragTo: raised.withOffset(CGVector(dx: 0, dy: 220)),
                     withVelocity: .slow, thenHoldForDuration: 0.2)
        let play = app.buttons["native-editor-play-pause"]
        XCTAssertTrue(play.waitForExistence(timeout: 5))
        XCTAssertTrue(play.isHittable)
        let time = app.descendants(matching: .any)["native-editor-current-time"].firstMatch
        let beforeTime = time.value as? String
        play.tap()
        let advanced = NSPredicate { _, _ in (time.value as? String) != beforeTime }
        expectation(for: advanced, evaluatedWith: nil)
        waitForExpectations(timeout: 5)
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].exists)
    }

    func testExistingVisualOpensEditorAndAddActionOpensLibrary() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launch()
        let visual = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(visual.waitForExistence(timeout: 20))
        visual.tap()
        XCTAssertTrue(app.staticTexts["Edit video"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].exists)
        XCTAssertTrue(app.buttons["native-editor-remove-visual"].exists)
        XCTAssertFalse(app.buttons["native-editor-import-visual"].exists)
        app.buttons["native-editor-visuals-back"].tap()
        XCTAssertTrue(app.staticTexts["Visuals"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["visuals-add-sources"].exists || app.buttons["native-editor-import-visual"].exists)
        XCTAssertFalse(app.buttons["native-editor-remove-visual"].exists)
        XCTAssertFalse(app.buttons["native-editor-visuals-tab-Animation"].exists)
        app.buttons["native-editor-visuals-done"].tap()
        XCTAssertTrue(visual.waitForExistence(timeout: 5))
        visual.tap()
        XCTAssertTrue(app.staticTexts["Edit video"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["native-editor-import-visual"].exists)
        app.buttons["native-editor-visuals-done"].tap()
        let previewVisual = app.descendants(matching: .any)["native-editor-preview-visual_block-paper-media"].firstMatch
        XCTAssertTrue(previewVisual.waitForExistence(timeout: 5))
        previewVisual.tap()
        XCTAssertTrue(app.staticTexts["Edit video"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["native-editor-import-visual"].exists)
    }

    func testAddingCameraEffectOpensItsSpecificEditor() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        app.buttons["Camera FX"].tap()
        app.buttons.containing(.staticText, identifier: "Zoom pulse").firstMatch.tap()
        XCTAssertTrue(app.staticTexts["Edit zoom pulse"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.sliders["native-editor-visual-intensity"].exists, "the camera effect is edited with one labelled Intensity slider")
        XCTAssertFalse(app.buttons["native-editor-visuals-tab-Animation"].exists)
        XCTAssertFalse(app.buttons["Camera FX"].exists)
        XCTAssertTrue(app.buttons["native-editor-remove-visual"].exists)
    }

    func testAnalyzingGalleryCanScrollInBothDirections() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text", "-ui-testing-editor-analyzing-gallery"]
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        let gallery = app.scrollViews["native-editor-visuals-scroll"]
        XCTAssertTrue(gallery.waitForExistence(timeout: 5))
        let first = app.buttons["native-editor-add-visual-analyzing-0"]
        XCTAssertTrue(first.waitForExistence(timeout: 5))
        XCTAssertFalse(first.isEnabled)
        // KRI-294: an analyzing Visual shows a plain status on its tile and the batch summary counts it down.
        let summary = app.descendants(matching: .any)["visual-preparation-summary"].firstMatch
        XCTAssertTrue(summary.waitForExistence(timeout: 5))
        XCTAssertTrue(summary.label.hasPrefix("Getting your videos ready, 23 of 24 ready."), summary.label)
        XCTAssertEqual(first.label, "Gallery video 0, Analyzing…")
        let last = app.buttons["native-editor-add-visual-analyzing-23"]
        XCTAssertTrue(last.exists)
        let bottomBeforeThumbnails = last.frame.minY
        // Cover a poll while ready thumbnails decode beside the pending video.
        _ = XCTWaiter.wait(for: [XCTestExpectation(description: "Gallery refresh window")], timeout: 3.5)
        XCTAssertEqual(last.frame.minY, bottomBeforeThumbnails, accuracy: 1,
                       "Thumbnail loading and analysis polling must not change the scroll extent")
        let initialY = first.frame.minY
        let start = gallery.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.85))
        let end = gallery.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.2))
        start.press(forDuration: 0.05, thenDragTo: end)
        XCTAssertTrue(!first.exists || first.frame.minY < initialY - 40)
        let addSources = app.buttons["visuals-add-sources"]
        addSources.tap()
        XCTAssertTrue(app.buttons["native-editor-import-visual"].isHittable, "Adding from a scrolled gallery reveals the sources")
        addSources.tap()
        end.press(forDuration: 0.05, thenDragTo: start)
        gallery.swipeDown()
        XCTAssertTrue(app.buttons["visuals-add-sources"].isHittable)
        XCTAssertFalse(first.isEnabled, "Scrolling must work before analysis finishes")
        // The panel opens short; raise it, then the summary must sit at the top of the library.
        let handle = app.descendants(matching: .any)["native-editor-panel-resize"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 5))
        let grab = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0)).withOffset(CGVector(dx: 0, dy: 10))
        grab.press(forDuration: 0.1, thenDragTo: grab.withOffset(CGVector(dx: 0, dy: -420)))
        XCTAssertTrue(summary.isHittable, "the summary sits at the top of the library")
    }

    // Older edits can have Frequent selected with a whole long line still on screen.
    func testTappingSavedFrequentRebuildsTheCaptionRows() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-saved-frequent"]
        app.launch()
        let captions = app.buttons["native-editor-tool-captions"]
        XCTAssertTrue(captions.waitForExistence(timeout: 20))
        captions.tap()
        app.buttons["native-editor-captions-tab-Style"].tap()
        let frequent = app.buttons["native-editor-caption-display-frequent"]
        waitUntil("Saved Frequent is in view") { frequent.isSelected && frequent.isHittable }
        frequent.tap()
        app.buttons["native-editor-captions-tab-Edit captions"].tap()
        XCTAssertTrue(app.buttons["native-editor-caption-row-cue-paper-w1"].waitForExistence(timeout: 5))
    }

    func testTimedCaptionDisplayChoices() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-timed-words"]
        app.launch()
        let captions = app.buttons["native-editor-tool-captions"]
        XCTAssertTrue(captions.waitForExistence(timeout: 20))
        captions.tap()
        app.buttons["native-editor-captions-tab-Style"].tap()
        let strip = app.scrollViews["native-editor-caption-display-strip"]
        XCTAssertTrue(strip.waitForExistence(timeout: 4))
        func choice(_ mode: String) -> XCUIElement { app.buttons["native-editor-caption-display-" + mode] }
        func select(_ mode: String) {
            let button = choice(mode)
            waitUntil(mode + " is visible") { button.isHittable }
            XCTAssertEqual(button.frame.midY, strip.frame.midY, accuracy: 2)
            button.tap()
            waitUntil(mode) { button.isSelected }
        }
        let earlier = app.buttons["native-editor-caption-display-earlier"]
        let more = app.buttons["native-editor-caption-display-more"]
        func capture(_ name: String) {
            let shot = XCTAttachment(screenshot: app.screenshot())
            shot.name = name
            shot.lifetime = .keepAlways
            add(shot)
        }
        waitUntil("More choices to the right") { more.isEnabled && !earlier.isEnabled }
        capture("Sentence selected")
        more.tap()
        waitUntil("Reveal Frequent without selecting it") {
            choice("frequent").isHittable && choice("sentence").isSelected && earlier.isEnabled
        }
        earlier.tap()
        waitUntil("Back at Sentence") { !earlier.isEnabled && choice("sentence").isHittable }
        select("word")
        select("alternating")
        strip.swipeLeft()
        select("steady")
        select("frequent")
        app.buttons["native-editor-captions-tab-Edit captions"].tap()
        app.buttons["native-editor-captions-tab-Style"].tap()
        waitUntil("Frequent is visible on reopen") { choice("frequent").isHittable && choice("frequent").isSelected }
        waitUntil("More choices to the left") { earlier.isEnabled && !more.isEnabled }
        capture("Frequent selected")
        strip.swipeRight()
        waitUntil("Swipe reveals first options") { more.isEnabled && !earlier.isEnabled }
        select("sentence")
    }

    func testCaptionSwitchesAndDisplayAtLargestTextSize() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = "accessibility5"
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-captions"].waitForExistence(timeout: 20))
        func capture(_ name: String) {
            let attachment = XCTAttachment(screenshot: app.screenshot())
            attachment.name = name; attachment.lifetime = .keepAlways
            add(attachment)
        }
        app.buttons["native-editor-tool-captions"].tap()
        let visible = app.switches["native-editor-caption-visible"]
        XCTAssertTrue(visible.waitForExistence(timeout: 5))
        XCTAssertTrue(visible.isHittable)
        XCTAssertTrue(app.switches["native-editor-caption-highlight"].isHittable)
        capture("ax5-captions-edit")
        app.buttons["native-editor-captions-tab-Style"].tap()
        XCTAssertTrue(app.buttons["native-editor-caption-display-word"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.buttons["native-editor-caption-display-sentence"].isHittable)
        XCTAssertTrue(app.buttons["native-editor-caption-display-word"].isHittable)
        capture("ax5-captions-style")
    }

    func testCaptionAndVisualPaperScreens() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-captions"].waitForExistence(timeout: 20))
        func capture(_ name: String) {
            let attachment = XCTAttachment(screenshot: app.screenshot())
            attachment.name = name; attachment.lifetime = .keepAlways
            add(attachment)
        }
        app.buttons["native-editor-tool-captions"].tap()
        XCTAssertTrue(app.buttons["native-editor-captions-tab-Style"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["native-editor-captions-tab-Settings"].exists)
        let visible = app.switches["native-editor-caption-visible"]
        let highlight = app.switches["native-editor-caption-highlight"]
        XCTAssertTrue(visible.waitForExistence(timeout: 5))
        XCTAssertTrue(highlight.exists)
        capture("11-captions-edit")
        // A switch edit commits after the tap returns, and the app can report idle first: on the hosted
        // simulator the row was still there 0.7 s after the tap (KRI-1538, run 44612415554). Wait for each
        // state instead of reading it at once.
        let highlightColor = app.descendants(matching: .any)["native-editor-caption-highlight-color"]
        if highlight.value as? String == "0" { highlight.tap() }
        waitUntil("highlighting turns on") { highlight.value as? String == "1" }
        XCTAssertTrue(highlightColor.waitForExistence(timeout: 3), "highlight color shows while highlighting is on")
        capture("11b-captions-edit-highlight-on")
        highlight.tap()
        waitUntil("highlight color goes when highlighting is off") { !highlightColor.exists }
        visible.tap()
        waitUntil("captions turn off") { visible.value as? String == "0" }
        waitUntil("highlighting is disabled while captions are off") { !highlight.isEnabled }
        capture("11c-captions-edit-hidden")
        visible.tap()
        app.buttons["native-editor-captions-tab-Style"].tap()
        let sentence = app.buttons["native-editor-caption-display-sentence"]
        let word = app.buttons["native-editor-caption-display-word"]
        XCTAssertTrue(word.waitForExistence(timeout: 3))
        word.tap()
        XCTAssertTrue(word.isSelected)
        XCTAssertFalse(sentence.isSelected)
        capture("12b-captions-style-word")
        sentence.tap()
        XCTAssertTrue(sentence.isSelected)
        capture("12-captions-style")
        app.buttons["native-editor-captions-done"].tap()
        app.buttons["native-editor-tool-visuals"].tap()
        capture("14-visuals-media")
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        app.buttons["Text cards"].tap()
        capture("16-text-cards")
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        app.buttons["Motion"].tap()
        capture("17-motion")
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        app.buttons["Camera FX"].tap()
        capture("18-camera-fx")
        app.buttons["native-editor-visuals-done"].tap()
        let media = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(media.waitForExistence(timeout: 5))
        media.tap()
        XCTAssertTrue(app.staticTexts["Edit video"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["native-editor-import-visual"].exists)
        capture("15-placement")
        app.buttons["native-editor-visuals-tab-Animation"].tap()
        capture("19-animation")
        app.buttons["In animation Pop"].tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-done"].exists)
    }

    // KRI-167: with the capability open (on device), the clip's "Transition" button reconnects the
    // per-clip picker, and the Visuals tab keeps the Transitions category (the deliberate device
    // exception in NativeVisualPanel.availableCategories; the others stay hidden unless the server opens them).
    // The setter (clamping, wire-contract validation) is covered by NativeEditorInspectorTests;
    // this proves the routing: Transition opens the Clip panel on its Transition tab.
    func testTransitionControlsAreReachableWhenCapabilityOpen() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-all-lanes", "-ui-testing-editor-device"]
        app.launch()
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 20))
        clip.tap()
        let transitionButton = app.buttons["native-editor-clip-transition"]
        XCTAssertTrue(transitionButton.waitForExistence(timeout: 5))
        XCTAssertTrue(transitionButton.isHittable)
        transitionButton.tap()

        let panel = app.descendants(matching: .any)["native-editor-clip-panel"].firstMatch
        XCTAssertTrue(panel.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["native-editor-clip-tab-Transition"].isSelected, "the Transition button opens the Transition tab")
        let crossfade = app.buttons["native-editor-clip-transition-crossfade"]
        XCTAssertTrue(crossfade.waitForExistence(timeout: 5))
        XCTAssertFalse(app.sliders["native-editor-clip-transition-length"].exists, "a cut has no length")
        crossfade.tap()
        XCTAssertTrue(crossfade.isSelected)
        XCTAssertTrue(app.sliders["native-editor-clip-transition-length"].waitForExistence(timeout: 5))
        app.buttons["native-editor-clip-done"].tap()
        XCTAssertFalse(panel.exists)
        // The rest of the editor stays usable once the sheet closes.
        XCTAssertTrue(app.buttons["native-editor-adjust"].waitForExistence(timeout: 5))

        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 5))
        app.buttons["native-editor-tool-visuals"].tap()
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        XCTAssertTrue(app.buttons["Transitions"].waitForExistence(timeout: 5))
        // Motion and Camera FX stay hidden while the server keeps them closed (KRI-1997).
        XCTAssertFalse(app.buttons["Text cards"].exists, "other categories stay device-hidden")
        XCTAssertFalse(app.buttons["Motion"].exists)
        XCTAssertFalse(app.buttons["Camera FX"].exists)

        app.buttons["Transitions"].tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-apply-transition"].waitForExistence(timeout: 5))
        app.buttons["native-editor-visuals-apply-transition"].tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-apply-transition"].exists, "applying doesn't leave the panel")
    }

    // KRI-167: with clips.transitions closed neither the clip button nor the Transitions category
    // may appear (not shown-disabled) -- a render that can't save a transition edit would 422 at Save.
    func testTransitionControlsHiddenWhenCapabilityClosed() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-all-lanes", "-ui-testing-editor-device", "-ui-testing-editor-device-effects", "-ui-testing-editor-transitions-closed"]
        app.launch()
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 20))
        clip.tap()
        XCTAssertTrue(app.buttons["native-editor-adjust"].waitForExistence(timeout: 5), "the rest of the context strip must still appear")
        XCTAssertFalse(app.buttons["native-editor-clip-transition"].exists)

        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        XCTAssertTrue(app.buttons["visuals-add-sources"].exists || app.buttons["native-editor-import-visual"].waitForExistence(timeout: 5), "the media category still renders")
        XCTAssertFalse(app.buttons["Transitions"].exists)
        // KRI-1997: zooms and photo scenes follow the server's switches; text cards stay off the phone.
        if !app.buttons["visuals-tools"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["visuals-tools"].tap()
        XCTAssertTrue(app.buttons["Motion"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Camera FX"].exists)
        XCTAssertFalse(app.buttons["Transitions"].exists)
        XCTAssertFalse(app.buttons["Text cards"].exists)
    }

    // MARK: KRI-1784, one hand-placed picture places the rest

    func testDraggingOnePictureOffersTheSamePlaceForAllAndOneUndoTakesItBack() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-picture-trio"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let preview = app.descendants(matching: .any).matching(NSPredicate(
            format: "identifier == %@ AND value CONTAINS %@", "native-editor-preview", "pictures:"
        )).firstMatch
        XCTAssertTrue(preview.waitForExistence(timeout: 30))
        func picture(_ id: String) -> XCUIElement { app.descendants(matching: .any)["native-editor-preview-visual_block-\(id)"].firstMatch }
        XCTAssertTrue(picture("photo-a").waitForExistence(timeout: 10))
        let original = pictureLayouts(preview)
        XCTAssertEqual(original.count, 5)

        dragPicture(picture("photo-a"), on: preview, to: CGVector(dx: 0.62, dy: 0.3))
        let offer = app.buttons["Apply to all pictures"]
        XCTAssertTrue(offer.waitForExistence(timeout: 5))
        let dragged = pictureLayouts(preview)
        XCTAssertNotEqual(dragged["photo-a"], original["photo-a"])
        XCTAssertTrue(dragged["photo-a"]!.hasSuffix("*"), "the picture she moved is marked")
        for id in ["photo-b", "photo-c", "card-d", "photo-full"] { XCTAssertEqual(dragged[id], original[id], "the drag moves only its picture") }
        // The button keeps a margin inside the picture, however narrow the preview is.
        let video = app.descendants(matching: .any)["Video preview"].firstMatch.frame
        XCTAssertGreaterThanOrEqual(offer.frame.minX, video.minX + 4)
        XCTAssertLessThanOrEqual(app.buttons["Only this picture"].frame.maxX, video.maxX - 4)
        keepPictureShot(app.screenshot(), as: "apply-to-all-pictures-offer")

        offer.tap()
        XCTAssertTrue(offer.waitForNonExistence(timeout: 5))
        let applied = pictureLayouts(preview)
        let placed = String(dragged["photo-a"]!.dropLast())
        XCTAssertEqual(applied["photo-a"], dragged["photo-a"])
        for id in ["photo-b", "photo-c", "card-d"] { XCTAssertEqual(applied[id], placed, "\(id) takes the place and size, without the hand-edit mark") }
        XCTAssertEqual(applied["photo-full"], original["photo-full"], "a full-screen picture has no place to copy")
        let source = picture("photo-a").frame
        for id in ["photo-b", "photo-c"] {
            XCTAssertEqual(picture(id).frame.midX, source.midX, accuracy: 1)
            XCTAssertEqual(picture(id).frame.midY, source.midY, accuracy: 1)
        }
        // Two sizes before (0.24 and 0.4). Compared with each other: the dragged picture still shows its drop outline.
        XCTAssertEqual(picture("photo-b").frame.width, picture("photo-c").frame.width, accuracy: 1)
        keepPictureShot(app.screenshot(), as: "apply-to-all-pictures-applied")

        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(pictureLayouts(preview), original, "one Undo returns every picture")
        XCTAssertFalse(offer.exists)
    }

    func testChoosingAnotherPictureDropsTheOfferAndMarksNothing() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-picture-trio"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let preview = app.descendants(matching: .any).matching(NSPredicate(
            format: "identifier == %@ AND value CONTAINS %@", "native-editor-preview", "pictures:"
        )).firstMatch
        XCTAssertTrue(preview.waitForExistence(timeout: 30))
        func picture(_ id: String) -> XCUIElement { app.descendants(matching: .any)["native-editor-preview-visual_block-\(id)"].firstMatch }
        XCTAssertTrue(picture("photo-a").waitForExistence(timeout: 10))

        dragPicture(picture("photo-a"), on: preview, to: CGVector(dx: 0.62, dy: 0.2))
        let offer = app.buttons["Apply to all pictures"]
        XCTAssertTrue(offer.waitForExistence(timeout: 5))
        let dragged = pictureLayouts(preview)
        picture("photo-c").tap()
        XCTAssertTrue(offer.waitForNonExistence(timeout: 5))
        XCTAssertEqual(pictureLayouts(preview), dragged, "looking at a picture is not moving it")
    }

    private func dragPicture(_ element: XCUIElement, on preview: XCUIElement, to destination: CGVector) {
        element.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(forDuration: 0.1, thenDragTo: preview.coordinate(withNormalizedOffset: destination),
                   withVelocity: 100, thenHoldForDuration: 0.1)
    }

    private func pictureLayouts(_ preview: XCUIElement) -> [String: String] {
        let value = preview.value as? String ?? ""
        let rows = value.components(separatedBy: "pictures:").last?.components(separatedBy: ";").first ?? ""
        return Dictionary(uniqueKeysWithValues: rows.components(separatedBy: "|").compactMap { row in
            let parts = row.components(separatedBy: "=")
            return parts.count == 2 ? (parts[0], parts[1]) : nil
        })
    }

    private func keepPictureShot(_ screenshot: XCUIScreenshot, as name: String) {
        let attachment = XCTAttachment(screenshot: screenshot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
