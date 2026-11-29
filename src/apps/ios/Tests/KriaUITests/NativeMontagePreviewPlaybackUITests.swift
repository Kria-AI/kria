import XCTest

/// This is deliberately a UI test. It reads the real AVPlayer clock from the
/// bounded preview surface, then records the grid and reveal frames before any Apply.
@MainActor
final class NativeMontagePreviewPlaybackUITests: XCTestCase {
    func testContactSheetPreviewPlaysGridThenRevealAndDismissesWithoutMutation() throws {
        let app = XCUIApplication()
        app.launchArguments = [
            "-ui-testing-editor",
            "-ui-testing-editor-montage-layout",
            "-ui-testing-editor-split-persistence",
            "-ui-testing-editor-split-mixed-media",
            "-ui-testing-editor-document-snapshot",
            "-ui-testing-editor-live-preview",
            "-ui-testing-editor-montage-contact-sheet",
            "-ui-testing-editor-montage-later-preview",
            "-ui-testing-editor-split-persistence-reset",
        ]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        // Slow only the fixture player so both rendered states can be inspected.
        // The composition and player path are identical to the creator path.
        app.launchEnvironment["UI_TEST_MONTAGE_PREVIEW_PLAYBACK_RATE"] = "0.12"
        app.launch()
        defer { app.terminate() }

        let before = try document(app)
        openSuggestion(in: app)
        let range = app.staticTexts["native-montage-preview-range"]
        XCTAssertTrue(range.waitForExistence(timeout: 5))
        XCTAssertEqual(range.label, "0:03.0 to 0:04.5")

        let video = app.descendants(matching: .any)["native-montage-preview-video"].firstMatch
        XCTAssertTrue(video.waitForExistence(timeout: 15), "The candidate must render through the native AVPlayerLayer surface")
        let playback = app.descendants(matching: .any)["native-montage-preview-playback"].firstMatch
        XCTAssertTrue(playback.waitForExistence(timeout: 5))

        let replay = app.buttons["native-montage-preview-playback-toggle"]
        let gridValue = wait(for: playback, containing: "phases=contactSheet", timeout: 5)
        XCTAssertGreaterThanOrEqual(try playbackTime(gridValue), 3.0)
        XCTAssertLessThan(try playbackTime(gridValue), 4.0)
        replay.tap()
        let paused = NSPredicate(format: "label == %@", "Play preview")
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: paused, object: replay)], timeout: 5), .completed)
        XCTAssertLessThan(try playbackTime(try XCTUnwrap(playback.value as? String)), 4.0,
                          "Pause pins the grid before sampling the video layer")
        let gridImage = video.screenshot()
        let grid = XCTAttachment(screenshot: gridImage)
        grid.name = "contact-sheet-preview-grid"
        grid.lifetime = .keepAlways
        add(grid)

        replay.tap()
        let revealValue = wait(for: playback, containing: "phases=contactSheet,reveal", timeout: 20)
        XCTAssertGreaterThanOrEqual(try playbackTime(revealValue), 4.0,
                                    "The reveal begins at the final third of the 3.0–4.5 suggested interval")
        XCTAssertLessThanOrEqual(try playbackTime(revealValue), 4.55)
        let replayReady = NSPredicate(format: "label == %@", "Replay")
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: replayReady, object: replay)], timeout: 10), .completed)
        let endedValue = try XCTUnwrap(playback.value as? String)
        XCTAssertLessThanOrEqual(try playbackTime(endedValue), 4.55,
                                 "The bounded player cannot run past the suggested end")
        let revealImage = video.screenshot()
        let reveal = XCTAttachment(screenshot: revealImage)
        reveal.name = "contact-sheet-preview-reveal"
        reveal.lifetime = .keepAlways
        add(reveal)
        XCTAssertNotEqual(gridImage.pngRepresentation, revealImage.pngRepresentation,
                          "Only the AVPlayerLayer surface differs between the contact-sheet grid and fullscreen reveal")

        replay.tap()
        let replayRecorded = wait(for: playback, timeout: 5) { value in
            self.playbackValue(value, key: "replay_seek_s") != nil
        }
        XCTAssertEqual(try XCTUnwrap(playbackValue(replayRecorded, key: "replay_seek_s")), 3.0, accuracy: 1.0 / 30.0,
                       "Replay records the actual AVPlayer seek at the nonzero suggested start")
        _ = wait(for: playback, timeout: 10) { value in
            guard let time = try? self.playbackTime(value) else { return false }
            return time > 3.15 && time <= 4.5
        }

        app.buttons["native-montage-preview-dismiss"].tap()
        closeSplitTool(in: app)
        XCTAssertEqual(try canonical(document(app)), try canonical(before),
                       "Dismiss leaves the candidate advisory only and creates no editor mutation")
        XCTAssertFalse(app.buttons["native-editor-save"].isEnabled)
        XCTAssertFalse(app.buttons["native-editor-undo"].isEnabled)
    }

    private func openSuggestion(in app: XCUIApplication) {
        let tool = app.buttons["native-editor-tool-split"]
        let rail = app.descendants(matching: .any)["native-editor-tool-rail"].firstMatch
        for _ in 0..<3 where !tool.isHittable { rail.swipeLeft() }
        XCTAssertTrue(tool.isHittable)
        tool.tap()
        let suggestion = app.buttons["native-montage-suggestion"]
        XCTAssertTrue(suggestion.waitForExistence(timeout: 10))
        suggestion.tap()
    }

    private func wait(for element: XCUIElement, containing expected: String, timeout: TimeInterval) -> String {
        wait(for: element, timeout: timeout) { $0.contains(expected) }
    }

    private func wait(for element: XCUIElement, timeout: TimeInterval, until matches: @escaping (String) -> Bool) -> String {
        let predicate = NSPredicate { _, _ in matches(element.value as? String ?? "") }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: timeout), .completed,
                       "Unexpected playback probe: \(String(describing: element.value))")
        return element.value as? String ?? ""
    }

    private func playbackTime(_ value: String) throws -> Double {
        try XCTUnwrap(playbackValue(value, key: "time_s"))
    }

    private func playbackValue(_ value: String, key: String) -> Double? {
        value.split(separator: ";").first(where: { $0.hasPrefix(key + "=") })
            .flatMap { Double($0.dropFirst(key.count + 1)) }
    }

    private func closeSplitTool(in app: XCUIApplication) {
        let done = app.buttons["native-editor-split-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5))
        done.tap()
    }

    private func document(_ app: XCUIApplication) throws -> [String: Any] {
        let probe = app.descendants(matching: .any)["native-editor-test-document"].firstMatch
        XCTAssertTrue(probe.waitForExistence(timeout: 5))
        let value = try XCTUnwrap(probe.value as? String)
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(value.utf8)) as? [String: Any])
        let payload = try XCTUnwrap(root["editor_payload"] as? [String: Any])
        return try XCTUnwrap(payload["sections"] as? [String: Any])
    }

    private func canonical(_ value: Any) throws -> Data {
        try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys, .fragmentsAllowed])
    }
}
