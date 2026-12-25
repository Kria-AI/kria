import XCTest

/// KRI-1737: a scene that plays as its own part of a phone Talking video. Two chat drafts pause the bundled take for a
/// scene each (before her first word, then between her first two sentences); the live preview grows by each scene,
/// the scene rows cannot be dragged, trimmed or removed by hand, and Undo takes each out and closes its gap.
@MainActor
final class NativeSceneSegmentUITests: XCTestCase {
    private static let sceneS = 1.5

    override func setUp() { continueAfterFailure = false }

    private func launch(_ extra: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-segments", "-ui-testing-editor-live-preview"] + extra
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

    /// Moves the playhead by `seconds` along the timeline, and waits until the preview has drawn the second it landed on.
    /// The clock is there first: the picture for it is drawn after the finger lifts, and until then the preview keeps the
    /// one from where the drag began. On a slow CI Mac a screenshot taken right away showed that one (KRI-1910).
    private func scrub(by seconds: Double, pixelsPerSecond: CGFloat, in app: XCUIApplication, velocity: XCUIGestureVelocity = 20,
                       file: StaticString = #filePath, line: UInt = #line) {
        let start = element(app, "native-editor-playhead").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: CGFloat(seconds) * pixelsPerSecond, dy: 0)),
                    withVelocity: velocity, thenHoldForDuration: 0.3)
        waitForPreview(app, toReport: "stillFrameReady:true", "the preview draws the second the drag ended on", file: file, line: line)
    }

    /// Waits until the preview has drawn the edit on the timeline. While it rebuilds, the editor keeps showing the picture
    /// from before the edit ("Updating preview"), so a screenshot taken as soon as a scene is on the timeline can still
    /// show her take (KRI-1910).
    private func waitForUpToDatePreview(_ app: XCUIApplication, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        waitForPreview(app, toReport: "previewUpToDate:true", message, file: file, line: line)
    }

    private func waitForPreview(_ app: XCUIApplication, toReport state: String, _ message: String, file: StaticString, line: UInt) {
        let preview = element(app, "native-editor-preview")
        let drawn = NSPredicate { _, _ in (preview.value as? String ?? "").contains(state) }
        let result = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: drawn, object: preview)], timeout: 30)
        XCTAssertEqual(result, .completed, "\(message): \(preview.value as? String ?? "no value")", file: file, line: line)
    }

    /// What the preview shows, reduced to 8x8 colour cells of the screenshot. While the video plays every look at an element
    /// takes seconds on a CI Mac, so a caller that knows the preview's `frame` passes it.
    private func previewColor(_ app: XCUIApplication, frame known: CGRect? = nil) -> [Double] {
        let image = app.screenshot().image
        let frame = known ?? element(app, "native-editor-preview").frame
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

    /// Puts what was measured into the log, so a run can be judged without its screenshots.
    private func note(_ text: String) { XCTContext.runActivity(named: text) { _ in } }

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
        waitForUpToDatePreview(app, "the preview draws both scenes")
        attach(app, "Both scenes staged: the preview opens on the opening scene")
        let openingColor = previewColor(app)

        // Opening scene 0-1.5 s, her first sentence 1.5-3 s, the between-sentence scene 3-4.5 s, the rest of the take after.
        let pixelsPerSecond = opening.frame.width / CGFloat(Self.sceneS)
        scrub(by: 2.25, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((1.5...3.0).contains(currentTime(app)), "the playhead is on her first sentence: \(currentTime(app))")
        attach(app, "Her first sentence, between the two scenes")
        let takeColor = previewColor(app)
        scrub(by: 1.5, pixelsPerSecond: pixelsPerSecond, in: app)
        XCTAssertTrue((3.0...4.5).contains(currentTime(app)), "the playhead is inside the between-sentence scene: \(currentTime(app))")
        attach(app, "Between-sentence scene: the take is paused under it")
        let betweenColor = previewColor(app)
        note("Colour difference (limit 15): opening/take \(distance(openingColor, takeColor)), "
             + "between/take \(distance(betweenColor, takeColor)), between/opening \(distance(betweenColor, openingColor))")
        XCTAssertGreaterThan(distance(openingColor, takeColor), 15, "the opening scene is not her take")
        XCTAssertGreaterThan(distance(betweenColor, takeColor), 15, "the between-sentence scene covers the paused take")
        XCTAssertGreaterThan(distance(betweenColor, openingColor), 15, "each scene plays its own clip")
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
        waitForUpToDatePreview(app, "the preview draws the take without the scenes")
        attach(app, "After two Undos: the take as it was, from its first second")
        XCTAssertGreaterThan(distance(previewColor(app), openingColor), 15, "second 0 is her take again, not the scene")
    }

    /// KRI-1910: a new video takes over while the old one plays. From the moment the editor says the preview shows the
    /// edit, what is on the screen is the new scene, never the old video's last picture, and the video plays on.
    /// Each picture has to be closer to the new scene than to the one it replaced. (Measured on the files: the new scene
    /// stays within 20 of itself, at least 81 from any picture of the old one and at least 51 from any of the take.)
    ///
    /// How the test itself can go wrong on a busy CI Mac, where every look at the app takes seconds while it plays:
    /// - the new scene is over before the pictures are taken: the clock is read with every picture
    /// - the old video ends before the new one is built, and nothing plays any more: it is 19 s long, not the take's 6
    /// - a drag stops at the edge of the screen: the way back into the scene is several short ones
    func testScenesStagedWhilePlayingAreOnTheScreenOnceThePreviewSaysSo() {
        let app = launch(["-ui-testing-editor-scene-segments-playing"])
        let before = element(app, "native-editor-timeline-media_overlay-scene-segment-before")
        let opening = element(app, "native-editor-timeline-media_overlay-scene-segment-opening")
        let preview = element(app, "native-editor-preview")
        XCTAssertTrue(before.waitForExistence(timeout: 30), "the first scene is on the timeline")
        waitForUpToDatePreview(app, "the preview draws the first scene")
        attach(app, "The scene before")
        let frame = preview.frame
        let beforeColor = previewColor(app, frame: frame)

        // The second scene replaces it as soon as the video plays.
        let transport = app.buttons["native-editor-play-pause"]
        transport.tap()
        XCTAssertTrue(opening.waitForExistence(timeout: 30), "the second scene is on the timeline")
        var pictures: [(clock: Double, color: [Double])] = []
        var seen = "no value"
        let deadline = Date().addingTimeInterval(40)
        while pictures.count < 3, Date() < deadline {
            // The value is read first: a picture taken after it said so has to show the edit.
            let asked = Date()
            seen = preview.value as? String ?? "no value"
            guard seen.contains("previewUpToDate:true") else { continue }
            let clock = previewClock(seen)
            let color = previewColor(app, frame: frame)
            // The video cannot be further than this by now. Past the scene a picture says nothing.
            guard clock + Date().timeIntervalSince(asked) < Self.playingSceneS - 0.5 else { break }
            pictures.append((clock, color))
        }
        attach(app, "A scene staged while playing: the new scene plays")
        let last = previewClock(preview.value as? String ?? "")
        note("Pictures while playing at \(pictures.map(\.clock)), then the clock is at \(last)")
        guard let first = pictures.first else { return XCTFail("the preview shows the edit while the new scene plays: \(seen)") }
        XCTAssertGreaterThan(last, first.clock, "the new video took over mid-play and plays on: \(seen)")

        if transport.label == "Pause preview" { transport.tap() }
        for _ in 0..<8 where currentTime(app) > Self.playingSceneS - 1 { scrub(by: -3, pixelsPerSecond: 60, in: app, velocity: 200) }
        XCTAssertLessThan(currentTime(app), Self.playingSceneS - 0.5, "the playhead is inside the new scene")
        waitForUpToDatePreview(app, "the paused preview draws the new scene")
        attach(app, "Paused inside the new scene")
        let sceneColor = previewColor(app)
        note("Colour difference: new scene/old scene \(distance(sceneColor, beforeColor)); while playing, to the new scene "
             + "\(pictures.map { distance($0.color, sceneColor) }), to the old one \(pictures.map { distance($0.color, beforeColor) })")
        XCTAssertGreaterThan(distance(sceneColor, beforeColor), 15, "the new scene is not the old one")
        for picture in pictures {
            XCTAssertLessThan(distance(picture.color, sceneColor) + 15, distance(picture.color, beforeColor),
                              "the picture at \(picture.clock) while playing shows the new scene, not the old one")
        }
    }

    /// The new scene of `-ui-testing-editor-scene-segments-playing` (`sceneSegmentOpeningS`).
    private static let playingSceneS = 18.0

    /// The preview's own clock, from the same read as the rest of its value.
    private func previewClock(_ value: String) -> Double {
        value.split(separator: ";").first { $0.hasPrefix("previewClockTime:") }.flatMap { Double($0.dropFirst("previewClockTime:".count)) } ?? -1
    }
}
