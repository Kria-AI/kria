import XCTest

/// KRI-1769 slice 1: an uploaded video placed in Visuals gets Trim, the clip's Range editor with its length fixed by
/// Timing. Drives the real sheet on the caption-visuals fixture (a 4 s video placed 1 s to 3 s) and reads the saved
/// document back: the slide changes which source seconds play, never where or how long the visual shows, survives a
/// switch to Fullscreen and is one Undo step.
@MainActor
final class NativeVisualTrimUITests: XCTestCase {
    private func paperMedia(_ app: XCUIApplication) throws -> [String: Any] {
        let element = app.descendants(matching: .any)["native-editor-test-document"].firstMatch
        XCTAssertTrue(element.waitForExistence(timeout: 5))
        let data = try XCTUnwrap((element.value as? String)?.data(using: .utf8))
        let root = try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        let payload = try XCTUnwrap(root["editor_payload"] as? [String: Any])
        let sections = try XCTUnwrap(payload["sections"] as? [String: Any])
        let blocks = try XCTUnwrap(sections["visual_blocks"] as? [[String: Any]])
        return try XCTUnwrap(blocks.first { $0["id"] as? String == "paper-media" })
    }

    private func number(_ value: Any?) -> Double? { (value as? NSNumber)?.doubleValue }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        let scroll = app.scrollViews["native-editor-visuals-scroll"]
        for _ in 0..<5 where !element.isHittable { scroll.swipeUp() }
    }

    func testVisualTrimSlidesTheSourceWindowAndKeepsTiming() throws {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text",
                               "-ui-testing-editor-document-snapshot"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()

        let visual = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(visual.waitForExistence(timeout: 20))
        visual.tap()
        XCTAssertTrue(app.staticTexts["Edit video"].waitForExistence(timeout: 5))
        let trim = app.buttons["native-editor-footage-trim"]
        XCTAssertTrue(trim.waitForExistence(timeout: 5), "an uploaded video in Visuals offers Trim")
        reveal(trim, in: app)
        trim.tap()

        let label = app.staticTexts["kria-source-window-label"]
        XCTAssertTrue(label.waitForExistence(timeout: 10), "Trim opens the shared Range editor")
        let body = app.descendants(matching: .any)["kria-source-window-body"].firstMatch
        XCTAssertTrue(body.waitForExistence(timeout: 5))
        XCTAssertFalse(app.descendants(matching: .any)["kria-source-window-leading"].firstMatch.exists,
                       "Timing owns the length: no handle resizes a visual's window")
        XCTAssertFalse(app.descendants(matching: .any)["kria-source-window-trailing"].firstMatch.exists)
        let before = label.label
        body.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(forDuration: 0.05, thenDragTo: body.coordinate(withNormalizedOffset: CGVector(dx: 1.4, dy: 0.5)))
        let slid = label.label
        XCTAssertNotEqual(slid, before, "sliding picks later source seconds")
        XCTAssertEqual(slid.components(separatedBy: " · ").last, before.components(separatedBy: " · ").last, "a slide keeps the length")
        let sheet = XCTAttachment(screenshot: app.screenshot())
        sheet.name = "KRI-1769 Visuals Trim after a slide"
        sheet.lifetime = .keepAlways
        add(sheet)
        app.buttons["native-editor-range-done"].tap()

        var saved = try paperMedia(app)
        let trimStart = try XCTUnwrap(number(saved["trim_start_s"]), "the slide is written to the visual's own row")
        XCTAssertGreaterThan(trimStart, 0.5)
        XCTAssertLessThanOrEqual(trimStart, 2.000_001, "a 2 s placement of a 4 s video starts by 2 s at the latest")
        XCTAssertEqual(number(saved["start_s"]) ?? -1, 1, accuracy: 0.000_001, "Trim never moves the visual")
        XCTAssertEqual(number(saved["end_s"]) ?? -1, 3, accuracy: 0.000_001, "Trim never changes how long it shows")
        let marked = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in trim.value as? String == "Trimmed" }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [marked], timeout: 5), .completed, "the row says the video is trimmed: \(trim.label)")

        app.buttons["native-editor-visuals-tab-Style"].tap()
        let fullscreen = app.buttons.matching(NSPredicate(format: "label == 'Fullscreen'")).firstMatch
        reveal(fullscreen, in: app)
        fullscreen.tap()
        let fit = app.buttons.matching(NSPredicate(format: "label == 'Fit'")).firstMatch
        XCTAssertTrue(fit.waitForExistence(timeout: 5), "Fullscreen exposes its Fit control")
        app.buttons["native-editor-visuals-done"].tap()
        saved = try paperMedia(app)
        XCTAssertEqual(saved["display_mode"] as? String, "fullscreen")
        XCTAssertEqual(number(saved["trim_start_s"]) ?? -1, trimStart, accuracy: 0.000_001)
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.waitForExistence(timeout: 5))
        undo.tap()
        XCTAssertEqual(try paperMedia(app)["display_mode"] as? String, "overlay")
        undo.tap()
        saved = try paperMedia(app)
        XCTAssertEqual(number(saved["trim_start_s"]) ?? 0, 0, accuracy: 0.000_001, "the whole slide is one Undo step")
        let after = XCTAttachment(screenshot: app.screenshot())
        after.name = "KRI-1769 Visuals after Undo"
        after.lifetime = .keepAlways
        add(after)
    }

    func testPhoneRenderedVideoOffersCropTrimAndBackToVisuals() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-caption-visuals", "-ui-testing-editor-source-text",
                               "-ui-testing-editor-device", "-ui-testing-editor-library-video"]
        app.launch()
        let visual = app.descendants(matching: .any)["native-editor-timeline-visual_block-paper-media"].firstMatch
        XCTAssertTrue(visual.waitForExistence(timeout: 20))
        visual.tap()
        XCTAssertTrue(app.buttons["native-editor-visuals-tab-Style"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.sliders["native-editor-visual-zoom"].exists)
        let trim = app.buttons["native-editor-footage-trim"]
        XCTAssertTrue(trim.isEnabled)
        XCTAssertEqual(trim.label, "Trim")
        XCTAssertFalse(trim.isSelected)
        XCTAssertLessThan(trim.frame.width, app.frame.width * 0.65)
        XCTAssertGreaterThanOrEqual(trim.frame.height, 44)
        let duplicate = app.buttons["visuals-reuse-at-time"]
        XCTAssertTrue(duplicate.waitForExistence(timeout: 8))
        XCTAssertEqual(duplicate.label, "Duplicate")
        XCTAssertEqual(duplicate.frame.midY, trim.frame.midY, accuracy: 1)
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Video Trim action"
        shot.lifetime = .keepAlways
        add(shot)
        XCTAssertTrue(app.buttons["Fill frame"].waitForExistence(timeout: 10))
        reveal(trim, in: app)
        trim.tap()
        XCTAssertTrue(app.staticTexts["kria-source-window-label"].waitForExistence(timeout: 10))
        app.buttons["native-editor-range-done"].tap()
        XCTAssertTrue(app.buttons["Fill frame"].waitForExistence(timeout: 10))
        let area = app.otherElements.matching(NSPredicate(format: "label == %@", "Crop area")).firstMatch
        XCTAssertTrue(area.exists)
        reveal(area, in: app)
        area.pinch(withScale: 1.7, velocity: 1)

        XCTAssertFalse(app.buttons["native-editor-crop-done"].exists)
        let back = app.buttons["native-editor-visuals-back"]
        XCTAssertEqual(back.label, "Back to Visuals")
        XCTAssertGreaterThanOrEqual(back.frame.width, 44)
        XCTAssertGreaterThanOrEqual(back.frame.height, 44)
        XCTAssertFalse(back.staticTexts["Visuals"].exists)
        back.tap()
        XCTAssertTrue(app.buttons["visuals-library-tab-inVideo"].waitForExistence(timeout: 5))
    }
}
