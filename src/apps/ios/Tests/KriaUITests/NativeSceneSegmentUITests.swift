import XCTest

/// KRI-1737: a scene that plays as its own part of a phone Talking video. Two chat drafts pause the bundled take for a
/// scene each (before her first word, then between her first two sentences); the live preview grows by each scene,
/// the scene rows cannot be dragged, trimmed or removed by hand, and Undo takes each out and closes its gap.
@MainActor
final class NativeSceneSegmentUITests: XCTestCase {
    private static let sceneS = 1.5

    override func setUp() { continueAfterFailure = false }

    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-segments", "-ui-testing-editor-live-preview"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        return app
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let capture = XCTAttachment(screenshot: app.screenshot())
        capture.name = name
        capture.lifetime = .keepAlways
        add(capture)
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any)[identifier].firstMatch
    }

    private func text(_ element: XCUIElement) -> String {
        (element.value as? String).flatMap { $0.isEmpty ? nil : $0 } ?? element.label
    }

    /// `0:09.3` -> 9.3. The branded preview ends on its own card, so lengths are compared, not spelled out.
    private func seconds(_ element: XCUIElement) -> Double {
        let parts = text(element).split(separator: ":").compactMap { Double($0) }
        return parts.reduce(0) { $0 * 60 + $1 }
    }

    private func currentTime(_ app: XCUIApplication) -> Double { seconds(element(app, "native-editor-current-time")) }

    /// Moves the playhead by `seconds` along the timeline.
    private func scrub(by seconds: Double, pixelsPerSecond: CGFloat, in app: XCUIApplication) {
        let start = element(app, "native-editor-playhead").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: CGFloat(seconds) * pixelsPerSecond, dy: 0)),
                    withVelocity: 20, thenHoldForDuration: 0.3)
    }

    /// What the preview shows, reduced to 8x8 colour cells of the screenshot.
    private func previewColor(_ app: XCUIApplication) -> [Double] {
        let image = app.screenshot().image
        let frame = element(app, "native-editor-preview").frame
        let scale = image.scale
        guard let cropped = image.cgImage?.cropping(to: CGRect(x: frame.minX * scale, y: frame.minY * scale,
                                                               width: frame.width * scale, height: frame.height * scale)) else { return [] }
        var pixels = [UInt8](repeating: 0, count: 8 * 8 * 4)
        let context = CGContext(data: &pixels, width: 8, height: 8, bitsPerComponent: 8, bytesPerRow: 32, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        context?.draw(cropped, in: CGRect(x: 0, y: 0, width: 8, height: 8))
        return pixels.enumerated().filter { $0.offset % 4 != 3 }.map { Double($0.element) }
    }

    /// Mean difference per colour cell, 0-255.
    private func distance(_ a: [Double], _ b: [Double]) -> Double {
        guard !a.isEmpty, a.count == b.count else { return 0 }
        return zip(a, b).map { abs($0 - $1) }.reduce(0, +) / Double(a.count)
    }

    /// The preview once it stops changing: two reads half a second apart agree.
    private func settledPreviewColor(_ app: XCUIApplication, timeout: TimeInterval = 5) -> [Double] {
        let deadline = Date().addingTimeInterval(timeout)
        var last = previewColor(app)
        while Date() < deadline {
            Thread.sleep(forTimeInterval: 0.5)
            let next = previewColor(app)
            if !next.isEmpty, distance(next, last) < 3 { return next }
            last = next
        }
        return last
    }

    /// A settled preview frame and how close it came to the frames it must differ from.
    private struct PreviewRead {
        let color: [Double]
        let closest: Double
        /// Mean colour difference over 15 from each of them. An empty read is 0 from everything, so it never counts.
        var isUnlike: Bool { closest > 15 }
    }

    /// Re-reads the settled preview for up to `timeout` seconds until it draws a frame unlike each of `others`.
    private func readPreview(_ app: XCUIApplication, unlike others: [[Double]], timeout: TimeInterval) -> PreviewRead {
        func read() -> PreviewRead {
            let color = settledPreviewColor(app)
            return PreviewRead(color: color, closest: others.map { distance(color, $0) }.min() ?? 0)
        }
        let deadline = Date().addingTimeInterval(timeout)
        var latest = read()
        while !latest.isUnlike, Date() < deadline { latest = read() }
        return latest
    }

    /// Waits up to 15 s for the preview to draw a frame unlike each of `others`, and fails the test if it never does.
    private func waitForPreview(_ app: XCUIApplication, unlike others: [[Double]], _ message: String,
                                file: StaticString = #filePath, line: UInt = #line) -> [Double] {
        let latest = readPreview(app, unlike: others, timeout: 15)
        XCTAssertTrue(latest.isUnlike, "\(message) (closest mean colour difference \(latest.closest))", file: file, line: line)
        return latest.color
    }

    private func waitForLength(_ duration: XCUIElement, _ expected: Double, _ message: String) {
        let settled = NSPredicate { _, _ in abs(self.seconds(duration) - expected) < 0.15 }
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: settled, object: duration)], timeout: 20)
        XCTAssertEqual(seconds(duration), expected, accuracy: 0.15, message)
    }

    func testScenesPreviewAsTheirOwnPartsCannotBeDraggedAndUndoClosesTheirGaps() {
        let app = launch()
        let opening = element(app, "native-editor-timeline-media_overlay-scene-segment-opening")
        let between = element(app, "native-editor-timeline-media_overlay-scene-segment-between")
        let duration = element(app, "native-editor-duration")
        XCTAssertTrue(opening.waitForExistence(timeout: 30), "the opening scene is on the timeline")
        XCTAssertTrue(between.waitForExistence(timeout: 10), "the scene between her sentences is on the timeline")
        XCTAssertFalse(element(app, "native-editor-preview-fallback").exists, "the live preview, not the finished MP4")
        let full = seconds(duration)
        attach(app, "Both scenes staged: the preview opens on the opening scene")

        // Opening scene 0-1.5 s, her first sentence 1.5-3 s, the between-sentence scene 3-4.5 s, the rest of the take after.
        // Each frame is read once the preview has drawn it. Read at once, the preview could still show its frame from
        // before the scenes were built, and every read was the same picture (KRI-1849). The take is read again last, so
        // all three are compared as drawn.
        let pixelsPerSecond = opening.frame.width / CGFloat(Self.sceneS)
        scrub(by: 2.25, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((1.5...3.0).contains(currentTime(app)), "the playhead is on her first sentence: \(currentTime(app))")
        let firstTakeRead = settledPreviewColor(app)
        attach(app, "Her first sentence, between the two scenes")
        scrub(by: 1.5, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((3.0...4.5).contains(currentTime(app)), "the playhead is inside the between-sentence scene: \(currentTime(app))")
        let betweenColor = waitForPreview(app, unlike: [firstTakeRead], "the between-sentence scene covers the paused take")
        attach(app, "Between-sentence scene: the take is paused under it")
        scrub(by: -3, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((0...1.5).contains(currentTime(app)), "the playhead is inside the opening scene: \(currentTime(app))")
        let openingColor = waitForPreview(app, unlike: [betweenColor], "each scene plays its own clip")
        attach(app, "Opening scene")
        scrub(by: 1.5, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((1.5...3.0).contains(currentTime(app)), "the playhead is back on her first sentence: \(currentTime(app))")
        let takeColor = waitForPreview(app, unlike: [openingColor, betweenColor], "her take plays between the scenes, unlike either one")
        // Control: the playhead stays on her take, so no scene frame can appear. The same wait must come back empty-handed
        // rather than pass her take off as a scene; otherwise the waits above could pass a missing scene.
        let control = readPreview(app, unlike: [takeColor], timeout: 5)
        XCTAssertFalse(control.isUnlike, "control: the wait found a new frame where nothing changed (closest difference \(control.closest))")
        scrub(by: -10, pixelsPerSecond: pixelsPerSecond, in: app)

        opening.tap()
        XCTAssertTrue(element(app, "native-editor-scene-segment-locked").waitForExistence(timeout: 5), "the panel says how to take it out")
        XCTAssertFalse(element(app, "native-editor-trim-leading").exists, "no trim handle on a scene that pauses the take")
        XCTAssertFalse(element(app, "native-editor-trim-trailing").exists)
        XCTAssertFalse(element(app, "native-editor-remove-visual").exists, "no hand delete: Undo or chat takes it out")
        attach(app, "Opening scene selected: the preview shows the scene before her first word")
        app.buttons["native-editor-visuals-done"].tap()

        XCTAssertTrue(between.waitForExistence(timeout: 5))
        let timing = text(between)
        let grip = between.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        grip.press(forDuration: 0.8, thenDragTo: grip.withOffset(CGVector(dx: 90, dy: 0)))
        XCTAssertEqual(text(between), timing, "a long-press drag does not move the scene")
        XCTAssertEqual(seconds(duration), full, accuracy: 0.05, "nothing moved")
        XCTAssertFalse(element(app, "native-editor-trim-leading").exists)
        attach(app, "After a drag attempt: the between-sentence scene is where it was and the take is paused under it")
        if app.buttons["native-editor-visuals-done"].exists { app.buttons["native-editor-visuals-done"].tap() }

        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.waitForExistence(timeout: 5))
        XCTAssertTrue(undo.isEnabled)
        undo.tap()
        XCTAssertTrue(between.waitForNonExistence(timeout: 10), "Undo takes the between-sentence scene out")
        waitForLength(duration, full - Self.sceneS, "its gap closed: the video is a scene shorter")
        XCTAssertTrue(opening.exists, "the opening scene stays")
        attach(app, "After one Undo: only the opening scene pauses the take")

        undo.tap()
        XCTAssertTrue(opening.waitForNonExistence(timeout: 10), "a second Undo takes the opening scene out")
        waitForLength(duration, full - 2 * Self.sceneS, "the take alone, as before any scene")
        scrub(by: -10, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertEqual(currentTime(app), 0, accuracy: 0.1)
        attach(app, "After two Undos: the take as it was, from its first second")
        _ = waitForPreview(app, unlike: [openingColor], "second 0 is her take again, not the scene")
    }
}
