import XCTest

@MainActor final class OverlayGenerationUITests: XCTestCase {
    func testPlaceSavedPicturesFromVisualsAndUndoBatch() { savedPictures() }
    func testGermanPlacementWithLargeText() { savedPictures("de") }
    func testTurkishPlacementWithLargeText() { savedPictures("tr") }

    /// KRI-1949: no spoken line matches the picture. "Place in video" said nothing and added nothing,
    /// and "Choose a time" opened nothing.
    func testPictureWithoutASpokenLineGetsAChosenTime() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_SET": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        let tile = app.buttons["native-editor-add-visual-fixture-set-image-3"]
        XCTAssertTrue(tile.waitForExistence(timeout: 10))
        for _ in 0..<5 where !tile.isHittable { scroll.swipeUp() }
        tile.tap()
        app.buttons["visuals-place"].tap()

        // One picture: it says so, and its start time is there to choose at once.
        XCTAssertTrue(app.staticTexts["Nothing was added. Choose a time for each visual."].waitForExistence(timeout: 10))
        let start = app.sliders["visuals-start-time"]
        XCTAssertTrue(start.waitForExistence(timeout: 5) && start.isHittable)
        XCTAssertFalse(app.buttons["visuals-place"].exists)

        // "Choose a time" on the tile opens the same control.
        tile.tap()
        XCTAssertFalse(start.exists)
        let choose = app.buttons["Choose a time"]
        for _ in 0..<5 where !choose.isHittable { scroll.swipeUp() }
        choose.tap()
        XCTAssertTrue(start.waitForExistence(timeout: 5) && start.isHittable)
        start.adjust(toNormalizedSliderPosition: 0.5)
        let chosen = start.value as? String
        XCTAssertNotEqual(chosen, "0:00.0")
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Choosing a start time"
        shot.lifetime = .keepAlways
        add(shot)
        app.buttons["visuals-manual-place"].tap()
        // The picture opens to edit, and is on the timeline behind it.
        XCTAssertTrue(app.buttons["native-editor-remove-visual"].waitForExistence(timeout: 15))
        app.buttons["native-editor-visuals-done"].tap()
        let block = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'native-editor-timeline-visual_block-'")).firstMatch
        XCTAssertTrue(block.waitForExistence(timeout: 5), "The picture is in the video")
        XCTAssertEqual(Self.seconds(block.value), Self.seconds(chosen), accuracy: 0.11, "At the chosen time")
        let placed = XCTAttachment(screenshot: app.screenshot())
        placed.name = "Placed at \(chosen ?? "?")"
        placed.lifetime = .keepAlways
        add(placed)
    }

    /// One picture has no spoken line and the other did not open: "Choose a time" was on both, and it does
    /// nothing for a picture that did not open.
    func testEachPictureThatWasNotAddedHasTheButtonThatHelpsIt() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_SET": "1", "KRIA_OVERLAY_RESET": "1",
            "KRIA_OVERLAY_REGISTRATION_RECOVERY": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        for number in 2...3 {
            let tile = app.buttons["native-editor-add-visual-fixture-set-image-\(number)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 10))
            for _ in 0..<5 where !tile.isHittable { scroll.swipeUp() }
            tile.tap()
        }
        app.buttons["visuals-place"].tap()

        XCTAssertTrue(app.staticTexts["Couldn’t open this visual. Try again."].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["No matching spoken line."].exists)
        let choose = app.buttons.matching(NSPredicate(format: "label == 'Choose a time'"))
        let again = app.buttons.matching(NSPredicate(format: "label == 'Try again'"))
        XCTAssertEqual(choose.count, 1)
        XCTAssertEqual(again.count, 1)
        XCTAssertFalse(app.sliders["visuals-start-time"].exists, "Two pictures: no time is chosen for one of them")
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "One picture without a line, one that did not open"
        shot.lifetime = .keepAlways
        add(shot)

        // The one that did not open is in the video now. The other one still waits for its time.
        for _ in 0..<5 where !again.firstMatch.isHittable { scroll.swipeUp() }
        again.firstMatch.tap()
        let block = app.buttons["native-editor-timeline-visual_block-5E700000-0000-4000-8000-000000000002"]
        XCTAssertTrue(block.waitForExistence(timeout: 15))
        visuals.tap()
        XCTAssertTrue(app.staticTexts["No matching spoken line."].waitForExistence(timeout: 10))
        XCTAssertEqual(again.count, 0)
        XCTAssertEqual(choose.count, 1)
        for _ in 0..<5 where !choose.firstMatch.isHittable { scroll.swipeUp() }
        choose.firstMatch.tap()
        XCTAssertTrue(app.sliders["visuals-start-time"].waitForExistence(timeout: 5))
        app.buttons["visuals-manual-place"].tap()
        XCTAssertTrue(app.buttons["native-editor-remove-visual"].waitForExistence(timeout: 15))
        app.buttons["native-editor-visuals-done"].tap()
        let blocks = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'native-editor-timeline-visual_block-'"))
        XCTAssertEqual(blocks.count, 2, "Both pictures are in the video")
    }

    /// "00:02.1 to 00:05.1" or "0:02.1": where it starts.
    private static func seconds(_ value: Any?) -> Double {
        let parts = ((value as? String)?.split(separator: " ").first ?? "").split(separator: ":").compactMap { Double($0) }
        return parts.count == 2 ? parts[0] * 60 + parts[1] : .nan
    }

    private func savedPictures(_ locale: String = "en") {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_SET": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        if locale != "en" {
            app.launchArguments += ["-AppleLanguages", "(\(locale))", "-AppleLocale", locale,
                                    "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityM"]
        }
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        for number in 1...3 {
            let tile = app.buttons["native-editor-add-visual-fixture-set-image-\(number)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 10))
            for _ in 0..<5 where !tile.isHittable { scroll.swipeUp() }
            tile.tap()
        }
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.isHittable)
        XCTAssertFalse(app.buttons["native-editor-generate-media"].exists)
        let libraryShot = XCTAttachment(screenshot: app.screenshot())
        libraryShot.name = "Available pictures and pinned placement"
        libraryShot.lifetime = .keepAlways
        add(libraryShot)
        place.tap()
        let firstID = "5E700000-0000-4000-8000-000000000001"
        let block = app.buttons["native-editor-timeline-visual_block-" + firstID]
        XCTAssertTrue(block.waitForExistence(timeout: 15), "Placement returns to the timeline")
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview-visual_block-" + firstID].firstMatch.waitForExistence(timeout: 8),
                      "The picture is visible at the first matching line")
        XCTAssertFalse(app.staticTexts["visuals-receipt"].exists)
        let timelineShot = XCTAttachment(screenshot: app.screenshot())
        timelineShot.name = "First picture at its line"
        timelineShot.lifetime = .keepAlways
        add(timelineShot)
        visuals.tap()
        XCTAssertTrue(app.buttons["native-editor-add-visual-fixture-set-image-3"].isSelected)
        app.buttons["visuals-library-tab-inVideo"].tap()
        XCTAssertTrue(app.buttons["visuals-placement-" + firstID].exists)
        XCTAssertTrue(app.buttons["visuals-placement-5E700000-0000-4000-8000-000000000002"].exists)
        XCTAssertFalse(app.buttons["visuals-view-placements"].exists)
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = "Saved visuals placed in spoken order"
        attachment.lifetime = .keepAlways
        add(attachment)
        app.buttons["native-editor-visuals-done"].tap()
        app.buttons["native-editor-undo"].tap()
        XCTAssertFalse(block.exists)
        visuals.tap()
        XCTAssertTrue(app.buttons["native-editor-add-visual-fixture-set-image-1"].waitForExistence(timeout: 5))
        if locale == "en" {
            app.buttons["native-editor-visuals-done"].tap()
            app.buttons["native-editor-redo"].tap()
            app.buttons["native-editor-save"].tap()
            let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'Saved'"), object: app.buttons["native-editor-save"])
            XCTAssertEqual(XCTWaiter.wait(for: [saved], timeout: 15), .completed)
            app.terminate()
            app.launchEnvironment["KRIA_OVERLAY_RESET"] = "0"
            app.launch()
            let block = app.buttons["native-editor-timeline-visual_block-" + firstID]
            XCTAssertTrue(block.waitForExistence(timeout: 20))
            block.tap()
            XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview-visual_block-" + firstID].firstMatch.waitForExistence(timeout: 8))
            XCTAssertFalse(app.buttons["native-editor-timeline-visual_block-5E700000-0000-4000-8000-000000000003"].exists)
        }
    }

    func testLibraryReuseVariationAndScopedAnimation() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays", "-ui-testing-editor-document-snapshot"]
        app.launchEnvironment = ["KRIA_OVERLAY_SET":"1", "KRIA_OVERLAY_RESET":"1", "UI_TEST_REDUCE_MOTION":"1"]
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 25))
        visuals.tap()
        let first = "fixture-set-image-1"
        let tile = app.buttons["native-editor-add-visual-" + first]
        XCTAssertTrue(tile.waitForExistence(timeout: 10))
        tile.tap()
        app.buttons["visuals-place"].tap()
        let original = "5E700000-0000-4000-8000-000000000001"
        XCTAssertTrue(app.buttons["native-editor-timeline-visual_block-" + original].waitForExistence(timeout: 15))
        app.buttons["native-editor-timeline-visual_block-" + original].tap()
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        XCTAssertTrue(app.buttons["visuals-reuse-at-time"].waitForExistence(timeout: 10))
        XCTAssertEqual(app.buttons["visuals-reuse-at-time"].label, "Duplicate")
        XCTAssertFalse(app.buttons["native-editor-footage-trim"].exists)
        XCTAssertFalse(app.sliders["visuals-reuse-time"].exists)
        XCTAssertTrue(app.textFields["generated-media-prompt"].exists || app.textViews["generated-media-prompt"].exists)
        XCTAssertTrue(app.buttons["Fill frame"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["generated-media-use"].exists)
        let transport = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Preview position")).firstMatch
        transport.coordinate(withNormalizedOffset: CGVector(dx: 0.7, dy: 0.5)).tap()
        app.buttons["visuals-reuse-at-time"].tap()
        let snapshot = app.descendants(matching: .any)["native-editor-test-document"].firstMatch
        let added = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            guard let json = snapshot.value as? String, let root = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any],
                  let payload = root["editor_payload"] as? [String: Any], let sections = payload["sections"] as? [String: Any],
                  let rows = sections["visual_blocks"] as? [[String: Any]] else { return false }
            let copies = rows.filter { $0["asset_id"] as? String == first }
            return copies.count == 2 && Set(copies.compactMap { $0["start_s"] as? Double }).count == 2
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [added], timeout: 10), .completed, "Reuse adds the same source at a different time")
        let edit = XCTAttachment(screenshot: app.screenshot())
        edit.name = "Open photo editing controls"
        edit.lifetime = .keepAlways
        add(edit)
        let submit = app.buttons["generated-media-submit"]
        XCTAssertFalse(submit.isEnabled, "A saved prompt must be changed before generating")
        let prompt = app.textFields["generated-media-prompt"].exists ? app.textFields["generated-media-prompt"] : app.textViews["generated-media-prompt"]
        for _ in 0..<6 where !prompt.isHittable { scroll.swipeUp() }
        prompt.tap()
        prompt.typeText(" in evening light")
        app.buttons["native-editor-visuals-tab-Style"].tap()
        app.buttons["native-editor-visuals-tab-Edit"].tap()
        XCTAssertTrue((prompt.value as? String)?.contains("evening light") == true, "Changing tabs keeps the prompt for this use")
        for _ in 0..<6 where !submit.isHittable { scroll.swipeUp() }
        submit.tap()
        let use = app.buttons["generated-media-use"]
        waitUntilEnabled(use)
        XCTAssertFalse(app.buttons["generated-media-try-again"].exists)
        for _ in 0..<8 where !use.isHittable { scroll.swipeUp() }
        use.tap()
        XCTAssertTrue(submit.waitForExistence(timeout: 10), "The replacement has its own editable prompt")
        let animation = app.buttons["native-editor-Visuals-tab-Animation"]
        let tab = animation.exists ? animation : app.buttons["native-editor-visuals-tab-Animation"]
        tab.tap()
        app.buttons["In animation Fade"].tap()
        XCTAssertTrue(app.buttons["In animation Fade"].isSelected)
        XCTAssertFalse(app.buttons["visuals-apply-animation"].exists)
        app.buttons["visuals-animate-all"].tap()
        app.buttons["In animation Slide"].tap()
        XCTAssertTrue(app.buttons["In animation Slide"].isSelected)
        let cards = XCTAttachment(screenshot: app.screenshot())
        cards.name = "Visual animation cards on iPhone"
        cards.lifetime = .keepAlways
        add(cards)
        app.buttons["native-editor-visuals-done"].tap()
        app.buttons["native-editor-undo"].tap()
        app.buttons["native-editor-save"].tap()
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'Saved'"), object: app.buttons["native-editor-save"])
        XCTAssertEqual(XCTWaiter.wait(for: [saved], timeout: 15), .completed)
        app.terminate()
        app.launchEnvironment["KRIA_OVERLAY_RESET"] = "0"
        app.launch()
        XCTAssertTrue(visuals.waitForExistence(timeout: 25))
        visuals.tap()
        app.buttons["visuals-library-tab-inVideo"].tap()
        let rows = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'visuals-placement-'"))
        XCTAssertEqual(rows.count, 2)
        XCTAssertTrue(app.buttons["visuals-placement-" + original].label.contains("Synthetic picture 1"))
        XCTAssertTrue(rows.allElementsBoundByIndex.contains { $0.label.contains("Synthetic picture 4") })
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Original and independently regenerated use after Save and reopen"
        shot.lifetime = .keepAlways
        add(shot)
        let changed = rows.allElementsBoundByIndex.first { $0.label.contains("Synthetic picture 4") }
        XCTAssertNotNil(changed)
        changed?.tap()
        tab.tap()
        XCTAssertTrue(app.buttons["In animation Fade"].isSelected, "Undo restores the effect on this use after reopen")
    }

    private func waitUntilEnabled(_ element: XCUIElement) {
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 10), .completed, "Planning waits for the account gate")
    }

    /// KRI-1755: one tap, made as soon as the panel opens, chooses Let Kria choose. No second tap: it would hide a lost first one.
    private func chooseLetKria(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let choose = app.buttons["overlay-generation-mode-automatic"]
        XCTAssertTrue(choose.waitForExistence(timeout: 10), "Let Kria choose is offered", file: file, line: line)
        choose.tap()
        let selected = XCTNSPredicateExpectation(predicate: NSPredicate(format: "selected == true"), object: choose)
        guard XCTWaiter.wait(for: [selected], timeout: 10) != .completed else { return }
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "let-kria-choose-not-selected"
        shot.lifetime = .keepAlways
        add(shot)
        XCTFail("One tap on Let Kria choose selects it", file: file, line: line)
    }

    /// Planning and image generation use allowance; the image prompt is visible before the separate explicit Generate action.
    private func approveVisiblePromptAndGenerate(_ app: XCUIApplication) {
        let submit = app.buttons["generated-media-submit"]
        XCTAssertTrue(submit.waitForExistence(timeout: 15))
        XCTAssertTrue(app.textFields["generated-media-prompt"].exists || app.textViews["generated-media-prompt"].exists,
                      "The prompt to be paid for is shown before generation")
        XCTAssertFalse(app.buttons["generated-media-use"].exists, "No hidden first spend")
        XCTAssertTrue(submit.isEnabled)
        submit.tap()
    }
    func testMixedPlanShowsTheLogoNoticeNextToTheKeptOverlay() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_MIXED": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        chooseLetKria(app)
        waitUntilEnabled(app.buttons["overlay-generation-plan"])
        app.buttons["overlay-generation-plan"].tap()
        let notice = app.staticTexts["overlay-generation-message"]
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        for _ in 0..<4 where !notice.exists { scroll.swipeUp() }
        XCTAssertTrue(notice.waitForExistence(timeout: 10))
        XCTAssertTrue(notice.label.contains("Upload the real logo"), "The refused-logo notice is shown with the kept overlay")
        XCTAssertTrue(app.buttons["overlay-generation-use-DCC14763-5702-4AE3-8510-8C72845E6B15"].exists)
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "mixed-plan-logo-notice"
        shot.lifetime = .keepAlways
        add(shot)
    }

    func testAvailabilityCheckFailureCanBeRetriedWithoutLeavingThePanel() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_CAPABILITY_FAIL_ONCE": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        // Automatic mode needs no prompt, so only the account gate can keep Plan disabled.
        chooseLetKria(app)
        let retry = app.buttons["overlay-generation-availability-retry"]
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        for _ in 0..<4 where !retry.exists { scroll.swipeUp() }
        XCTAssertTrue(retry.waitForExistence(timeout: 10), "A failed account check offers Try again")
        XCTAssertFalse(app.buttons["overlay-generation-plan"].isEnabled, "Planning stays closed while the gate is unproven")
        let failed = XCTAttachment(screenshot: app.screenshot())
        failed.name = "availability-check-failed"
        failed.lifetime = .keepAlways
        add(failed)
        retry.tap()
        waitUntilEnabled(app.buttons["overlay-generation-plan"])
        XCTAssertFalse(retry.exists)
        XCTAssertFalse(app.staticTexts["Previews and pictures use your allowance."].exists)
        let recovered = XCTAttachment(screenshot: app.screenshot())
        recovered.name = "availability-check-recovered"
        recovered.lifetime = .keepAlways
        add(recovered)
    }

    func testGeneratedPictureRemainsSelectedAfterSourceRegistrationResponseIsLost() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_IMAGE": "1", "KRIA_OVERLAY_RESET": "1",
            "KRIA_OVERLAY_REGISTRATION_RECOVERY": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        chooseLetKria(app)
        waitUntilEnabled(app.buttons["overlay-generation-plan"])
        app.buttons["overlay-generation-plan"].tap()
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        let review = app.buttons["overlay-generation-use-DCC14763-5702-4AE3-8510-8C72845E6B15"]
        XCTAssertTrue(review.waitForExistence(timeout: 15))
        for _ in 0..<4 where !review.isHittable { scroll.swipeUp() }
        review.tap()
        approveVisiblePromptAndGenerate(app)
        let use = app.buttons["generated-media-use"]
        XCTAssertTrue(use.waitForExistence(timeout: 15))
        for _ in 0..<4 where !use.isHittable { scroll.swipeUp() }
        use.tap()
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 10))
        place.tap()
        XCTAssertTrue(app.staticTexts["Couldn’t open this visual. Try again."].waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["visuals-receipt"].exists)
        XCTAssertTrue(place.isEnabled, "The accepted picture stays selected for retry")
        let block = app.buttons["native-editor-timeline-visual_block-DCC14763-5702-4AE3-8510-8C72845E6B15"]
        XCTAssertFalse(block.exists)
        place.tap()
        XCTAssertTrue(block.waitForExistence(timeout: 15))
        XCTAssertEqual(app.buttons.matching(identifier: block.identifier).count, 1)
    }

    func testMakeAllThenPlaceOnlyThePickedPicturesAsOneUndo() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_SET": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        chooseLetKria(app)
        waitUntilEnabled(app.buttons["overlay-generation-plan"])
        app.buttons["overlay-generation-plan"].tap()

        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        func row(_ number: Int) -> String { "5E700000-0000-4000-8000-00000000000\(number)" }
        func pick(_ number: Int) -> XCUIElement { app.buttons["overlay-generation-pick-" + row(number)] }
        func use(_ number: Int) -> XCUIElement { app.buttons["overlay-generation-use-" + row(number)] }
        func block(_ number: Int) -> XCUIElement { app.buttons["native-editor-timeline-visual_block-" + row(number)] }
        // The panel shows a few rows at a time, and a swipe jumps past them: drag a short way and hold.
        func drag(up: Bool) {
            let low = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7))
            let high = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.4))
            (up ? low : high).press(forDuration: 0.05, thenDragTo: up ? high : low, withVelocity: .slow, thenHoldForDuration: 0.2)
        }
        func reveal(_ element: XCUIElement) {
            // A tile scrolled under the pinned bar still reports hittable, and its tap would land on the bar.
            func clear() -> Bool {
                let bar = app.buttons["overlay-generation-select-all"]
                return element.isHittable && (!element.identifier.hasPrefix("overlay-generation-pick-")
                    || !bar.exists || element.frame.midY > bar.frame.maxY)
            }
            for _ in 0..<14 where !clear() { drag(up: !element.exists || element.frame.midY > scroll.frame.midY) }
            for _ in 0..<14 where !clear() { drag(up: false) }
            XCTAssertTrue(clear(), "\(element) can be reached")
        }

        // Step 1 makes every picture and places nothing.
        let makeAll = app.buttons["overlay-generation-make-all"]
        XCTAssertTrue(makeAll.waitForExistence(timeout: 15))
        reveal(makeAll)
        XCTAssertFalse(app.buttons["overlay-generation-place-selected"].exists, "Nothing to place before the pictures are made")
        makeAll.tap()
        let notice = app.staticTexts["overlay-generation-batch-notice"]
        XCTAssertTrue(notice.waitForExistence(timeout: 30), "The picture that could not be made is reported")
        XCTAssertTrue(notice.label.hasPrefix("1 "))
        let place = app.buttons["overlay-generation-place-selected"]
        reveal(place)
        XCTAssertFalse(place.isEnabled, "Nothing is selected by default")

        // Retry makes only the one that failed.
        reveal(makeAll)
        makeAll.tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: makeAll)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 30), .completed)
        XCTAssertFalse(place.isEnabled)

        // One tap selects everything, another clears it.
        let selectAll = app.buttons["overlay-generation-select-all"]
        reveal(selectAll)
        selectAll.tap()
        XCTAssertEqual(place.label, "Place 4")
        selectAll.tap()
        XCTAssertFalse(place.isEnabled)

        // Step 2: pick two of the three pictures.
        reveal(pick(1))
        pick(1).tap()
        reveal(pick(3))
        pick(3).tap()
        XCTAssertTrue(pick(3).isSelected)
        XCTAssertFalse(pick(2).isSelected)
        XCTAssertEqual(place.label, "Place 2")
        drag(up: true)
        let selection = XCTAttachment(screenshot: app.screenshot())
        selection.name = "pick-pictures-selection"
        selection.lifetime = .keepAlways
        add(selection)

        // Step 3: exactly the picked ones, one undo.
        reveal(place)
        place.tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].waitForExistence(timeout: 30))
        app.buttons["native-editor-visuals-done"].tap()
        XCTAssertTrue(block(1).waitForExistence(timeout: 5))
        XCTAssertTrue(block(3).exists)
        XCTAssertFalse(block(2).exists, "An unpicked picture is not placed")
        XCTAssertFalse(app.buttons["native-editor-timeline-text-" + row(4)].exists, "Unpicked text is not placed")
        let placed = XCTAttachment(screenshot: app.screenshot())
        placed.name = "pick-pictures-placed"
        placed.lifetime = .keepAlways
        add(placed)
        app.buttons["native-editor-undo"].tap()
        XCTAssertFalse(block(1).exists, "one undo takes both back")
        XCTAssertFalse(block(3).exists)
        app.buttons["native-editor-redo"].tap()
        XCTAssertTrue(block(1).waitForExistence(timeout: 5))

        // Reopened: what was left over is still made and can be placed; nothing is asked for again.
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["native-editor-visuals-back"].exists { app.buttons["native-editor-visuals-back"].tap() }
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        XCTAssertTrue(use(1).waitForExistence(timeout: 10))
        XCTAssertEqual(use(1).label, "Edit in timeline")
        XCTAssertFalse(app.buttons["overlay-generation-make-all"].exists, "No made picture is made again")
        XCTAssertFalse(app.staticTexts["overlay-generation-stale"].exists)
        reveal(pick(2))
        XCTAssertFalse(pick(1).exists, "A placed picture is no longer a choice")
        XCTAssertFalse(pick(2).isSelected)
        pick(2).tap()
        XCTAssertEqual(place.label, "Place 1")
    }

    /// KRI-1763: a named person offers real photos. Nothing is picked for the creator, Place asks Cut-out or Card,
    /// and what was placed survives one undo, Save and a relaunch.
    func testPickRealPhotosChooseCutOutAndPlaceThem() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment = ["KRIA_OVERLAY_PHOTOS": "1", "KRIA_OVERLAY_RESET": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        // "Follow my prompt": a named person goes to the pick step, not straight to an AI picture.
        let input = app.textFields["overlay-generation-prompt"].exists
            ? app.textFields["overlay-generation-prompt"] : app.textViews["overlay-generation-prompt"]
        input.tap()
        input.typeText("Show Ada Lovelace when I say her name")
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        let generate = app.buttons["overlay-generation-plan"]
        for _ in 0..<4 where !generate.isHittable { scroll.swipeUp() }
        waitUntilEnabled(generate)
        generate.tap()

        let person = "7A000000-0000-4000-8000-000000000001", place = "7A000000-0000-4000-8000-000000000002"
        func photo(_ index: Int) -> XCUIElement { app.buttons["overlay-generation-photo-\(person)-\(index)"] }
        let placeButton = app.buttons["overlay-generation-place-selected"]
        func drag(up: Bool) {
            let low = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7))
            let high = scroll.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.4))
            (up ? low : high).press(forDuration: 0.05, thenDragTo: up ? high : low, withVelocity: .slow, thenHoldForDuration: 0.2)
        }
        func reveal(_ element: XCUIElement) {
            for _ in 0..<14 where !element.isHittable { drag(up: !element.exists || element.frame.midY > scroll.frame.midY) }
            XCTAssertTrue(element.isHittable, "\(element) can be reached")
        }
        func attach(_ name: String) {
            let shot = XCTAttachment(screenshot: app.screenshot())
            shot.name = name
            shot.lifetime = .keepAlways
            add(shot)
        }

        XCTAssertTrue(photo(0).waitForExistence(timeout: 15))
        XCTAssertFalse(app.buttons["generated-media-submit"].exists, "No AI sheet opens on its own")
        XCTAssertTrue(photo(2).exists)
        let ai = app.buttons["overlay-generation-pick-" + person]
        XCTAssertTrue(ai.exists)
        for tile in [photo(0), photo(1), photo(2), ai] { XCTAssertFalse(tile.isSelected, "Nothing is picked for the creator") }
        XCTAssertTrue(photo(2).label.contains("Fixture namesake"), "What tells namesakes apart is on the tile")
        XCTAssertFalse(app.buttons["overlay-generation-make-all"].exists, "No AI picture is asked for without its tile")
        XCTAssertFalse(app.buttons["overlay-generation-select-all"].exists, "Faces are never picked in bulk")
        // A reopened panel restores the plan and looks the photos up again.
        app.buttons["native-editor-visuals-done"].tap()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 10))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        app.buttons["native-editor-generate-media"].tap()
        XCTAssertTrue(photo(2).waitForExistence(timeout: 15), "The restored plan offers its photos")
        // The captions under the tiles are the lowest thing on the strip: bring them into view.
        let tools = app.buttons["native-editor-tool-visuals"]
        let overshoot = photo(2).frame.maxY - tools.frame.minY + 24
        if overshoot > 0 {
            let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: app.frame.midX, dy: tools.frame.minY - 40))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -overshoot - 10)),
                        withVelocity: .slow, thenHoldForDuration: 0.3)
        }
        XCTAssertFalse(placeButton.isEnabled)
        attach("photo-pick-strip")

        // A place with no photos still offers the AI tile, and only that tile asks for a picture.
        let placeAI = app.buttons["overlay-generation-pick-" + place]
        reveal(placeAI)
        XCTAssertFalse(app.buttons["overlay-generation-photo-\(place)-0"].exists)
        placeAI.tap()
        XCTAssertTrue(app.buttons["overlay-generation-make-all"].waitForExistence(timeout: 5))
        XCTAssertFalse(placeButton.isEnabled, "A picked AI picture is made before anything is placed")
        attach("photo-pick-place-ai-only")
        // "Make all pictures" appearing above moved the tile.
        reveal(placeAI)
        placeAI.tap()
        XCTAssertFalse(placeAI.isSelected)
        XCTAssertFalse(app.buttons["overlay-generation-make-all"].exists)

        reveal(photo(0))
        photo(0).tap()
        reveal(photo(1))
        photo(1).tap()
        XCTAssertTrue(photo(0).isSelected)
        XCTAssertFalse(photo(2).isSelected)
        reveal(placeButton)
        XCTAssertEqual(placeButton.label, "Place 2")
        attach("photo-pick-two-selected")
        placeButton.tap()

        let cutOut = app.buttons["overlay-generation-style-cutout"]
        XCTAssertTrue(cutOut.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["overlay-generation-style-card"].exists)
        let blocks = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'native-editor-timeline-visual_block-'"))
        attach("photo-cut-out-or-card")
        cutOut.tap()

        // The landscape picture has no subject in the fixture: it becomes a card, and the panel says so.
        let notice = app.staticTexts["overlay-generation-batch-notice"]
        XCTAssertTrue(notice.waitForExistence(timeout: 60))
        XCTAssertEqual(notice.label, "No cut-out for 1. Placed as card.")
        XCTAssertTrue(notice.isHittable, "The creator can read why without scrolling")
        attach("photo-placed-card-fallback")
        let edit = app.buttons["overlay-generation-use-" + person]
        reveal(edit)
        XCTAssertEqual(edit.label, "Edit in timeline")
        edit.tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].waitForExistence(timeout: 10))
        app.buttons["native-editor-visuals-done"].tap()
        let first = app.buttons["native-editor-timeline-visual_block-" + person]
        XCTAssertTrue(first.waitForExistence(timeout: 10))
        XCTAssertEqual(blocks.count, 2)
        XCTAssertFalse(app.staticTexts["Preview unavailable"].exists)
        attach("photo-placed-on-video")
        let second = blocks.matching(NSPredicate(format: "identifier != %@", first.identifier)).firstMatch
        second.coordinate(withNormalizedOffset: CGVector(dx: 0.7, dy: 0.5)).tap()
        if app.buttons["native-editor-visuals-done"].waitForExistence(timeout: 3) { app.buttons["native-editor-visuals-done"].tap() }
        attach("photo-placed-on-video-card")

        app.buttons["native-editor-undo"].tap()
        XCTAssertFalse(first.exists)
        XCTAssertEqual(blocks.count, 0, "One undo takes both photos back")
        app.buttons["native-editor-redo"].tap()
        XCTAssertTrue(first.waitForExistence(timeout: 5))
        app.buttons["native-editor-save"].tap()
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'Saved'"), object: app.buttons["native-editor-save"])
        XCTAssertEqual(XCTWaiter.wait(for: [saved], timeout: 15), .completed)
        app.terminate()
        app.launchEnvironment["KRIA_OVERLAY_RESET"] = "0"
        app.launch()
        XCTAssertTrue(first.waitForExistence(timeout: 30))
        XCTAssertEqual(blocks.count, 2)
        XCTAssertFalse(app.staticTexts["Preview unavailable"].exists)
        first.tap()
        if app.buttons["native-editor-visuals-done"].exists { app.buttons["native-editor-visuals-done"].tap() }
        attach("photo-saved-and-reopened")
    }

    func testInlineImageApprovalUsesNormalVisualControlsUndoAndSavedReopen() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment["KRIA_OVERLAY_IMAGE"] = "1"
        app.launchEnvironment["KRIA_OVERLAY_RESET"] = "1"
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        XCTAssertTrue(app.buttons["native-editor-tool-visuals"].waitForExistence(timeout: 20))
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let create = app.buttons["native-editor-generate-media"]
        let panel = app.scrollViews["native-editor-visuals-scroll"]
        for _ in 0..<5 where !create.isHittable || !panel.frame.contains(CGPoint(x: create.frame.midX, y: create.frame.midY)) { panel.swipeUp() }
        create.tap()
        if app.buttons["Picture"].exists { app.buttons["Picture"].tap() }
        XCTAssertTrue(app.otherElements["native-editor-overlay-generator"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.navigationBars["Generate media"].exists)
        let input = app.textFields["overlay-generation-prompt"].exists
            ? app.textFields["overlay-generation-prompt"] : app.textViews["overlay-generation-prompt"]
        let initial = XCTAttachment(screenshot: app.screenshot())
        initial.name = "inline-visuals-prompt-before-keyboard"
        initial.lifetime = .keepAlways
        add(initial)
        input.tap()
        input.typeText("Add a supporting graphic at the spoken moment")
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        let generate = app.buttons["overlay-generation-plan"]
        for _ in 0..<4 where !generate.isHittable { scroll.swipeUp() }
        let promptShot = XCTAttachment(screenshot: app.screenshot())
        promptShot.name = "inline-visuals-prompt"
        promptShot.lifetime = .keepAlways
        add(promptShot)
        waitUntilEnabled(generate)
        generate.tap()
        approveVisiblePromptAndGenerate(app)
        let addImage = app.buttons["generated-media-use"]
        XCTAssertTrue(addImage.waitForExistence(timeout: 15))
        for _ in 0..<4 where !addImage.isHittable { scroll.swipeUp() }
        let block = app.buttons["native-editor-timeline-visual_block-DCC14763-5702-4AE3-8510-8C72845E6B15"]
        XCTAssertFalse(block.exists, "Preview must not insert a timeline block")
        let previewShot = XCTAttachment(screenshot: app.screenshot())
        previewShot.name = "inline-visuals-image-preview"
        previewShot.lifetime = .keepAlways
        add(previewShot)
        XCTAssertTrue(addImage.isEnabled)
        XCTAssertEqual(addImage.label, "Save to Visuals")
        addImage.tap()
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 10))
        XCTAssertEqual(place.label, "Place 1 in video")
        XCTAssertFalse(block.exists)
        place.doubleTap()
        XCTAssertTrue(block.waitForExistence(timeout: 15))
        block.tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Edit"].exists)
        XCTAssertFalse(app.staticTexts["Preview unavailable"].exists)
        XCTAssertTrue(app.buttons["Fill frame"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["native-editor-crop-done"].exists)
        XCTAssertFalse(app.buttons["native-editor-footage-trim"].exists)
        XCTAssertFalse(app.sliders["native-editor-visual-playback-rate"].exists, "a still image has no playback speed")
        app.buttons["native-editor-visuals-back"].tap()
        XCTAssertTrue(app.buttons["visuals-library-tab-inVideo"].waitForExistence(timeout: 5))
        app.buttons["visuals-library-tab-inVideo"].tap()
        app.buttons["visuals-placement-DCC14763-5702-4AE3-8510-8C72845E6B15"].tap()
        let editShot = XCTAttachment(screenshot: app.screenshot())
        editShot.name = "ordinary-image-edit-controls"
        editShot.lifetime = .keepAlways
        add(editShot)
        app.buttons["native-editor-visuals-done"].tap()
        XCTAssertTrue(block.waitForExistence(timeout: 10))
        XCTAssertEqual(app.buttons.matching(identifier: block.identifier).count, 1)
        app.buttons["native-editor-undo"].tap()
        XCTAssertFalse(block.exists)
        app.buttons["native-editor-redo"].tap()
        XCTAssertTrue(block.exists)
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["native-editor-visuals-back"].exists {
            app.buttons["native-editor-visuals-back"].tap()
        }
        app.buttons["visuals-library-tab-inVideo"].tap()
        app.buttons["visuals-placement-DCC14763-5702-4AE3-8510-8C72845E6B15"].tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Animation"].waitForExistence(timeout: 5))
        app.buttons["native-editor-visuals-done"].tap()
        app.buttons["native-editor-save"].tap()
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'Saved'"), object: app.buttons["native-editor-save"])
        XCTAssertEqual(XCTWaiter.wait(for: [saved], timeout: 15), .completed)
        app.terminate()
        app.launchEnvironment["KRIA_OVERLAY_RESET"] = "0"
        app.launch()
        XCTAssertTrue(block.waitForExistence(timeout: 20))
        XCTAssertFalse(app.staticTexts["Preview unavailable"].exists)
        XCTAssertEqual(app.buttons.matching(identifier: block.identifier).count, 1)
        block.tap()
        if app.buttons["native-editor-visuals-done"].exists { app.buttons["native-editor-visuals-done"].tap() }
        XCTAssertTrue(app.buttons["native-editor-save"].waitForExistence(timeout: 5))
        let reopened = XCTAttachment(screenshot: app.screenshot())
        reopened.name = "ordinary-image-saved-reopen"
        reopened.lifetime = .keepAlways
        add(reopened)
    }

    func testVisualsPlansAndAddsAnEditableNumberOverlay() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-source-text", "-ui-testing-editor-overlays"]
        app.launchEnvironment["KRIA_OVERLAY_RESET"] = "1"
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 20))
        visuals.tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let generate = app.buttons["native-editor-generate-media"]
        XCTAssertTrue(generate.waitForExistence(timeout: 5))
        XCTAssertTrue(generate.isEnabled)
        generate.tap()
        XCTAssertTrue(app.otherElements["native-editor-overlay-generator"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.navigationBars["Generate media"].exists)
        XCTAssertTrue(app.buttons["native-editor-play-pause"].exists)
        let input = app.textFields["overlay-generation-prompt"].exists
            ? app.textFields["overlay-generation-prompt"] : app.textViews["overlay-generation-prompt"]
        input.tap()
        input.typeText("Show 10 when I say number ten")
        chooseLetKria(app)
        XCTAssertFalse(input.exists)
        waitUntilEnabled(app.buttons["overlay-generation-plan"])
        app.buttons["overlay-generation-plan"].tap()
        let use = app.buttons["overlay-generation-use-DCC14763-5702-4AE3-8510-8C72845E6B15"]
        for _ in 0..<5 where !use.isHittable { app.scrollViews.firstMatch.swipeUp() }
        XCTAssertTrue(use.waitForExistence(timeout: 10))
        XCTAssertTrue(use.isEnabled)
        let review = XCTAttachment(screenshot: app.screenshot())
        review.name = "overlay-plan-review-fixture"
        review.lifetime = .keepAlways
        add(review)
        use.tap()
        XCTAssertTrue(app.buttons["native-editor-timeline-text-DCC14763-5702-4AE3-8510-8C72845E6B15"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.otherElements["native-editor-overlay-generator"].exists)
        let applied = XCTAttachment(screenshot: app.screenshot())
        applied.name = "overlay-added-fixture"
        applied.lifetime = .keepAlways
        add(applied)
    }
}
