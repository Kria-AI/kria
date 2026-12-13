import XCTest

/// KRI-1790: a generated scene placed over a phone Talking take trims with the same edge handles as a clip.
///
/// Fixture (`-ui-testing-editor-scene-trim`): the bundled 4.67 s take, a scene full screen over 1-2 s that starts 0.5 s
/// into its 2 s file (so half a second of it is trimmed away at each end), and an uploaded video on top over 3-4 s. Her
/// Visuals list the scene as a generated scene. Each bar reports its span and the second of its file it starts on
/// (`start=…;end=…;from=…`), which is what the Save sends as `start_s`, `end_s` and `clip_trim_start_s`.
///
/// Failure modes this catches, written before the code:
/// - the leading edge sliding the scene instead of trimming it (`from` unchanged when the start moves), so its first
///   frames still play
/// - the leading edge going past the scene's first frame (`from` below 0, the start before 0.5 s)
/// - the trailing edge going past the scene's last frame (an end after 2.5 s: a frozen last frame in the preview while
///   the export shows the speaker)
/// - a limit hit with nothing said on the timeline
/// - one drag taking more or fewer than one Undo step, Undo leaving the scene's `from` behind, Redo not bringing it back
/// - the preview still showing the scene over a second the leading edge trimmed away
/// - an uploaded video's edges trimming its file (KRI-1769 keeps its Timing and Trim apart)
/// - the scene's handles not being the clip handles (other identifiers, or none at all)
@MainActor
final class NativeSceneTrimUITests: XCTestCase {
    private struct Span: Equatable { var start: Double; var end: Double; var from: Double }

    override func setUp() { continueAfterFailure = false }

    private func launch(slowVisuals: Bool = false, reset: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        // The hints are read in English, whatever language the simulator was left in.
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim", "-ui-testing-editor-live-preview",
                               "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        if slowVisuals { app.launchArguments += ["-ui-testing-editor-scene-trim-slow-visuals"] }
        if reset { app.launchArguments += ["-ui-testing-editor-scene-trim-reset"] }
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

    private func span(_ bar: XCUIElement) -> Span? {
        guard let precise = text(bar).split(separator: ";", maxSplits: 1).last else { return nil }
        var values: [String: Double] = [:]
        for pair in precise.split(separator: ";") {
            let parts = pair.split(separator: "=")
            if parts.count == 2, let value = Double(parts[1]) { values[String(parts[0])] = value }
        }
        guard let start = values["start"], let end = values["end"], let from = values["from"] else { return nil }
        return Span(start: start, end: end, from: from)
    }

    private func assertSpan(_ bar: XCUIElement, _ expected: Span, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        let settled = NSPredicate { _, _ in
            guard let now = self.span(bar) else { return false }
            return abs(now.start - expected.start) < 0.002 && abs(now.end - expected.end) < 0.002 && abs(now.from - expected.from) < 0.002
        }
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: settled, object: bar)], timeout: 5)
        guard let now = span(bar) else { return XCTFail("\(message): no span in \(text(bar))", file: file, line: line) }
        XCTAssertEqual(now.start, expected.start, accuracy: 0.002, message, file: file, line: line)
        XCTAssertEqual(now.end, expected.end, accuracy: 0.002, message, file: file, line: line)
        XCTAssertEqual(now.from, expected.from, accuracy: 0.002, message, file: file, line: line)
    }

    /// Drags a selected bar's edge handle by `points`, holding at the end like a finger that keeps pressing.
    private func drag(_ app: XCUIApplication, _ handle: String, by points: CGFloat) {
        let grip = element(app, handle)
        XCTAssertTrue(grip.waitForExistence(timeout: 5), "\(handle) is on the selected bar")
        let start = grip.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: points, dy: 0)), withVelocity: 300, thenHoldForDuration: 0.3)
    }

    private func hint(_ app: XCUIApplication) -> XCUIElement { element(app, "native-editor-timeline-trim-hint") }

    /// What the timeline hint says, read as soon as the drag returns. A limit's hint stays 2 s after the finger lifts, and
    /// on CI's simulator XCTest spends about 1.5 s of that waiting for the app to idle after the drag. `waitForExistence`
    /// first looks after a further second and reads the label in a second query, by which time the hint can be gone, so
    /// this checks at once, in one query per look, and keeps looking for a second at most.
    private func hintSaid(_ app: XCUIApplication) -> String? {
        let deadline = Date().addingTimeInterval(1)
        repeat {
            if let shot = try? hint(app).snapshot() {
                return (shot.value as? String).flatMap { $0.isEmpty ? nil : $0 } ?? shot.label
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        } while Date() < deadline
        return nil
    }

    /// Taps a bar and closes the Visuals panel it opens, so the timeline (and the bar's handles) is on screen again.
    private func select(_ app: XCUIApplication, _ bar: XCUIElement) {
        bar.tap()
        let done = app.buttons["native-editor-visuals-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5), "selecting a visual opens its panel")
        done.tap()
        XCTAssertFalse(element(app, "native-editor-visuals-panel").waitForExistence(timeout: 1), "Done closes the panel")
    }

    // MARK: What the preview shows

    private func seconds(_ element: XCUIElement) -> Double {
        text(element).split(separator: ":").compactMap { Double($0) }.reduce(0) { $0 * 60 + $1 }
    }

    private func currentTime(_ app: XCUIApplication) -> Double { seconds(element(app, "native-editor-current-time")) }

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

    private func distance(_ a: [Double], _ b: [Double]) -> Double {
        guard !a.isEmpty, a.count == b.count else { return 0 }
        return zip(a, b).map { abs($0 - $1) }.reduce(0, +) / Double(a.count)
    }

    /// Waits for the live preview to redraw after an edit: `away` true, until it no longer shows `color`; false, until it does.
    private func waitForPreview(_ app: XCUIApplication, away: Bool, from color: [Double], _ message: String,
                                file: StaticString = #filePath, line: UInt = #line) {
        var last = 0.0
        for _ in 0..<20 {
            last = distance(previewColor(app), color)
            if away ? last > 15 : last < 8 { return }
            Thread.sleep(forTimeInterval: 0.5)
        }
        XCTFail("\(message) (mean colour difference \(last))", file: file, line: line)
    }

    // MARK: The journey

    func testASceneTrimsLikeAClipInsideItsOwnFramesAndOneDragIsOneUndo() {
        let app = launch()
        let scene = element(app, "native-editor-timeline-media_overlay-scene-cover")
        let upload = element(app, "native-editor-timeline-media_overlay-upload-on-top")
        XCTAssertTrue(scene.waitForExistence(timeout: 30), "the scene is on the timeline")
        XCTAssertTrue(upload.exists, "the uploaded video is on the timeline")
        XCTAssertFalse(element(app, "native-editor-preview-fallback").exists, "the live preview, not the finished MP4")
        let placed = Span(start: 1, end: 2, from: 0.5)
        assertSpan(scene, placed, "the scene as placed")
        let pixelsPerSecond = scene.frame.width / CGFloat(placed.end - placed.start)
        XCTAssertGreaterThan(pixelsPerSecond, 44, "a one-second bar is wider than its tap area")

        // Selecting the scene parks the playhead on its first second, where the preview shows the scene's frame 0.5 s.
        select(app, scene)
        XCTAssertTrue(element(app, "native-editor-trim-leading").waitForExistence(timeout: 5), "the scene has the clip's leading handle")
        XCTAssertTrue(element(app, "native-editor-trim-trailing").exists, "and its trailing handle")
        XCTAssertEqual(currentTime(app), placed.start, accuracy: 0.2, "the playhead is on the scene's first second")
        Thread.sleep(forTimeInterval: 1)
        let sceneColor = previewColor(app)
        attach(app, "The scene as placed, selected")

        // Drag the leading edge in by half a second: the scene's first frames go, the rest stays on the video's clock.
        drag(app, "native-editor-trim-leading", by: 0.5 * pixelsPerSecond)
        guard let shortened = span(scene) else { return XCTFail("no span: \(text(scene))") }
        let moved = shortened.start - placed.start
        XCTAssertGreaterThan(moved, 0.25, "the leading edge moved in: \(shortened)")
        XCTAssertEqual(shortened.from - placed.from, moved, accuracy: 0.002, "the scene's first frames were trimmed, not slid: \(shortened)")
        XCTAssertEqual(shortened.end, placed.end, accuracy: 0.002, "the end stayed")
        XCTAssertLessThan(currentTime(app), shortened.start, "the playhead stayed on a second the trim gave back to her take")
        waitForPreview(app, away: true, from: sceneColor, "the preview shows her take where the scene was trimmed away")
        attach(app, "Leading edge dragged in: her take under the playhead")

        // Drag it back out past the scene's first frame: it stops there and says so.
        // The hint stays for 2 s after the finger lifts, so it is read before the span (which polls once a second).
        drag(app, "native-editor-trim-leading", by: -3 * pixelsPerSecond)
        XCTAssertEqual(hintSaid(app), "Start of the scene", "the timeline says why it stopped")
        attach(app, "Leading edge at the scene's first frame")
        assertSpan(scene, Span(start: 0.5, end: 2, from: 0), "the leading edge stops at the scene's first frame")
        waitForPreview(app, away: false, from: sceneColor, "the preview shows the scene's same frame there again")

        // Each drag is one Undo step, and Undo brings the scene's first second back with its window.
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.waitForExistence(timeout: 5))
        undo.tap()
        assertSpan(scene, shortened, "one Undo takes back exactly the second drag")
        undo.tap()
        assertSpan(scene, placed, "a second Undo takes back the first")

        // The trailing edge stops at the scene's last frame: 1 s + (2 s - 0.5 s).
        if !element(app, "native-editor-trim-trailing").exists { select(app, scene) }
        drag(app, "native-editor-trim-trailing", by: 3 * pixelsPerSecond)
        XCTAssertEqual(hintSaid(app), "End of the scene", "the timeline says why it stopped")
        attach(app, "Trailing edge at the scene's last frame")
        assertSpan(scene, Span(start: 1, end: 2.5, from: 0.5), "the trailing edge stops at the scene's last frame")
        drag(app, "native-editor-trim-trailing", by: -0.6 * pixelsPerSecond)
        guard let tail = span(scene) else { return XCTFail("no span: \(text(scene))") }
        XCTAssertLessThan(tail.end, 2.2, "the trailing edge moved in: \(tail)")
        XCTAssertEqual(tail.start, 1, accuracy: 0.002, "the start stayed")
        XCTAssertEqual(tail.from, 0.5, accuracy: 0.002, "a tail trim keeps the scene's first frame")
        undo.tap()
        assertSpan(scene, Span(start: 1, end: 2.5, from: 0.5), "Undo takes back the tail trim")
        let redo = app.buttons["native-editor-redo"]
        XCTAssertTrue(redo.isEnabled)
        redo.tap()
        assertSpan(scene, tail, "Redo brings it back")
        attach(app, "Trailing edge dragged in")

        // An uploaded video keeps Timing: its leading edge moves when it shows, not which seconds of its file play.
        select(app, upload)
        drag(app, "native-editor-trim-leading", by: 0.4 * pixelsPerSecond)
        guard let uploaded = span(upload) else { return XCTFail("no span: \(text(upload))") }
        XCTAssertGreaterThan(uploaded.start, 3.15, "the uploaded video's leading edge moved: \(uploaded)")
        XCTAssertEqual(uploaded.from, 0, accuracy: 0.002, "its file still plays from its first second")
        attach(app, "Uploaded video: Timing, not Trim")
    }

    // MARK: On a slow connection

    /// Emir's check on #2743: only her Visuals say a card is a scene, and the editor reads them in the background. Open
    /// the edit with that answer held back (`-ui-testing-editor-scene-trim-slow-visuals`), drag the scene's left edge
    /// right away, save, close and reopen: the scene starts on the trimmed frame.
    ///
    /// Failure modes this catches, written before the fix:
    /// - the drag falling back to Timing while the answer is out: the start moves and `from` stays, so the saved scene
    ///   replays from its first frame at the new start (the bug)
    /// - a quick drag that ends before the answer being lost: nothing lands, and nothing on the timeline said why
    /// - the held drag landing as a move once the answer comes, or landing twice, or as two Undo steps
    /// - the timeline saying nothing while the edge waits for the answer
    /// - the Save sending the new start without `clip_trim_start_s`, or the reopen dropping it, so the reopened scene
    ///   replays from its first frame
    func testALeftEdgeDraggedBeforeHerVisualsLoadTrimsTheSceneAndSurvivesSaveAndReopen() {
        let app = launch(slowVisuals: true, reset: true)
        let scene = element(app, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(scene.waitForExistence(timeout: 30), "the scene is on the timeline")
        let placed = Span(start: 1, end: 2, from: 0.5)
        assertSpan(scene, placed, "the scene as placed")
        let release = app.buttons["scene-trim-release-visuals"]
        XCTAssertTrue(release.waitForExistence(timeout: 10), "the test controls when her Visuals answer")
        let waiting = NSPredicate(format: "isEnabled == true")
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: waiting, object: release)], timeout: 10)
        XCTAssertTrue(release.isEnabled, "the editor asked for her Visuals and the answer is held back")
        let pixelsPerSecond = scene.frame.width / CGFloat(placed.end - placed.start)

        // Right away, before the editor knows the card is a scene.
        select(app, scene)
        XCTAssertTrue(release.isEnabled, "her Visuals still have not answered")
        drag(app, "native-editor-trim-leading", by: 0.5 * pixelsPerSecond)
        attach(app, "Left edge dragged before her Visuals answered")
        guard let early = span(scene) else { return XCTFail("no span: \(text(scene))") }
        XCTAssertEqual(early.from - placed.from, early.start - placed.start, accuracy: 0.002,
                       "the scene's start never moves without its first frames going with it: \(early)")
        XCTAssertTrue(hint(app).waitForExistence(timeout: 2), "the timeline says the edge is waiting")
        XCTAssertEqual(text(hint(app)), "Checking this visual…")

        // Her Visuals answer: the drag lands as a trim, once, as one Undo step.
        release.tap()
        let landed = NSPredicate { _, _ in (self.span(scene)?.start ?? placed.start) > placed.start + 0.25 }
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: landed, object: scene)], timeout: 10)
        guard let trimmed = span(scene) else { return XCTFail("no span: \(text(scene))") }
        XCTAssertGreaterThan(trimmed.start - placed.start, 0.25, "the held drag landed: \(trimmed)")
        XCTAssertEqual(trimmed.from - placed.from, trimmed.start - placed.start, accuracy: 0.002,
                       "it landed as a trim: the scene's first frames went with the start: \(trimmed)")
        XCTAssertEqual(trimmed.end, placed.end, accuracy: 0.002, "the end stayed")
        attach(app, "Held drag landed as a trim")
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.waitForExistence(timeout: 5))
        undo.tap()
        assertSpan(scene, placed, "one Undo takes the whole drag back")
        XCTAssertFalse(undo.isEnabled, "the drag was one Undo step")
        app.buttons["native-editor-redo"].tap()
        assertSpan(scene, trimmed, "Redo brings the trim back")

        // Save, close and reopen: the scene starts on the trimmed frame.
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        XCTAssertTrue(save.isEnabled, "the trim is an unsaved edit")
        save.tap()
        expectation(for: NSPredicate(format: "isEnabled == false"), evaluatedWith: save)
        waitForExpectations(timeout: 15)
        app.terminate()

        let reopened = launch(slowVisuals: true)
        let reopenedScene = element(reopened, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(reopenedScene.waitForExistence(timeout: 30), "the scene is on the reopened timeline")
        assertSpan(reopenedScene, trimmed, "the reopened scene starts on the trimmed frame")
        XCTAssertFalse(reopened.buttons["native-editor-save"].isEnabled, "nothing unsaved after reopening")
        attach(reopened, "Reopened: the scene starts on its trimmed frame")
    }
}
