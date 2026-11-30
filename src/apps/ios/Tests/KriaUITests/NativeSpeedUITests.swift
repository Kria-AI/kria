import XCTest

@MainActor
final class NativeSpeedUITests: XCTestCase {
    // This offline fixture verifies real controls and canonical clip duration.
    // Retimed media playback/export is covered separately by AVFoundation tests.
    func testDeviceClipSpeedAdjustsResetsAndUndoesThroughTheInspector() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-speed", "-ui-testing-editor-device"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 20))
        clip.tap()
        let slider = app.sliders["native-editor-playback-rate"]
        let reset = app.buttons["native-editor-playback-reset"]
        func openSpeed() {
            app.buttons["native-editor-adjust"].tap()
            XCTAssertTrue(app.descendants(matching: .any)["native-editor-clip-panel"].firstMatch.waitForExistence(timeout: 5))
            XCTAssertFalse(app.buttons["Slide source earlier"].exists, "the nudge buttons are gone; the timeline and Range cover them")
            app.buttons["native-editor-clip-tab-Speed"].tap()
            XCTAssertTrue(slider.waitForExistence(timeout: 5), app.debugDescription)
        }
        // The timeline sits behind the open panel, so the clip's length is read with the panel closed.
        func verify(rate: String, duration: String, line: UInt = #line) {
            XCTAssertEqual(slider.value as? String, rate, line: line)
            app.buttons["native-editor-clip-done"].tap()
            XCTAssertEqual(clip.value as? String, duration, "the clip lasts 6 s divided by the speed", line: line)
            openSpeed()
        }
        openSpeed()
        XCTAssertTrue(slider.isEnabled)
        XCTAssertFalse(reset.exists, "Reset to 1× appears only once the speed is not 1×")
        verify(rate: "1.00x", duration: "6.000")
        dragSpeedSlider(slider, toMaximum: false, in: app)
        verify(rate: "0.25x", duration: "24.000")
        dragSpeedSlider(slider, toMaximum: true, in: app)
        verify(rate: "4.00x", duration: "1.500")
        XCTAssertTrue(reset.waitForExistence(timeout: 5))
        reset.tap()
        XCTAssertFalse(reset.exists)
        verify(rate: "1.00x", duration: "6.000")
        app.buttons["native-editor-clip-done"].tap()
        app.buttons["native-editor-undo"].tap()
        openSpeed()
        verify(rate: "4.00x", duration: "1.500")
        let capture = XCTAttachment(screenshot: app.screenshot())
        capture.name = "Phone clip speed after slower, faster, reset and undo"
        capture.lifetime = .keepAlways
        add(capture)
    }

    func testClosingSpeedInspectorCommitsResetForSingleUndo() throws {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-speed", "-ui-testing-editor-device"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 20))
        clip.tap()
        let slider = app.sliders["native-editor-playback-rate"]
        func openSpeed() {
            app.buttons["native-editor-adjust"].tap()
            app.buttons["native-editor-clip-tab-Speed"].tap()
            XCTAssertTrue(slider.waitForExistence(timeout: 5), app.debugDescription)
        }
        openSpeed()
        slider.adjust(toNormalizedSliderPosition: 0.5)
        let chosenRate = try XCTUnwrap(slider.value as? String)
        XCTAssertTrue(chosenRate.hasSuffix("x"), "Pre-Reset rate must include its unit: \(chosenRate)")
        let numericRate = try XCTUnwrap(Double(chosenRate.dropLast()))
        XCTAssertGreaterThan(numericRate, 1, "The creator must choose a faster clip before Reset")
        XCTAssertLessThanOrEqual(numericRate, 4, "Pre-Reset rate must stay within the supported range")
        app.buttons["native-editor-playback-reset"].tap()
        XCTAssertEqual(slider.value as? String, "1.00x")
        app.buttons["native-editor-clip-done"].tap()
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-clip-panel"].firstMatch.exists)
        XCTAssertEqual(clip.value as? String, "6.000")
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.isEnabled, "Closing the panel must commit its pending edit")
        undo.tap()
        let chosenDuration = try XCTUnwrap(Double(try XCTUnwrap(clip.value as? String)))
        XCTAssertEqual(chosenDuration, 6 / numericRate, accuracy: 0.05, "The six-second clip must shorten consistently with the chosen rate \(chosenRate)")
        openSpeed()
        XCTAssertEqual(slider.value as? String, chosenRate, "One Undo must restore the speed immediately before Reset")
        print("KRIA_NATIVE_TEST_PROOF speed-reset-close-undo-v5 direct_capture=true requested_normalized=0.5 chosen_rate=\(chosenRate) chosen_duration=\(chosenDuration)")
    }

    private func dragSpeedSlider(_ slider: XCUIElement, toMaximum: Bool, in app: XCUIApplication) {
        let frame = slider.frame
        guard slider.isEnabled, slider.isHittable, app.frame.contains(frame),
              frame.width > frame.height, frame.height > 0 else {
            XCTFail("Speed slider must be enabled and fully visible before dragging: \(frame)")
            return
        }
        let inset = frame.height / 2
        let position = CGFloat(slider.normalizedSliderPosition)
        let origin = slider.coordinate(withNormalizedOffset: .zero)
        let start = origin.withOffset(CGVector(dx: inset + (frame.width - 2 * inset) * position, dy: frame.height / 2))
        let endX = toMaximum ? app.frame.maxX - 1 - frame.minX : -inset
        guard app.frame.contains(CGPoint(x: frame.minX + endX, y: frame.midY)) else {
            XCTFail("The speed endpoint drag must remain inside the window")
            return
        }
        let end = origin.withOffset(CGVector(dx: endX, dy: frame.height / 2))
        start.press(forDuration: 0.25, thenDragTo: end, withVelocity: 20, thenHoldForDuration: 0.3)
        print("KRIA_SPEED_DRAG window-edge-v1 velocity=20 frame_before=\(frame) frame_after=\(slider.frame) normalized_before=\(position) target_x=\(frame.minX + endX)")
    }

}
