import XCTest

/// KRI-1741: a creator asks for a scene in her Montage, in her own words, and it is a clip of the edit. The offline
/// server (`SceneClipUITestFixture`) places the 6 s scene the way `scene_clips.py` does and refuses a Save that changes
/// it, so what this proves is the iPhone half: no scene is designed or rendered.
///
/// Failure modes pinned here: no way to ask, or the way shown while the server's gate is closed; the card blaming
/// missing words; the scene drawn at a photo's 3 s; trim, split, delete or a change offered on it; its reason missing
/// for VoiceOver; a whole move refused, or a Save after it changing the scene; Undo, in the chat or the editor, leaving it in the edit.
@MainActor
final class SceneClipUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(language: String? = nil, montage: String = "1") -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_SCENE_SETS": "1", "KRIA_CHAT_SCENE_MONTAGE": montage, "KRIA_EDITOR_FIXTURE": "1"]
        app.launch()
        return app
    }

    private func localized(_ key: String, _ language: String?) -> String {
        guard let language, let path = Bundle(for: Self.self).path(forResource: language, ofType: "lproj"),
              let bundle = Bundle(path: path) else { return key }
        return bundle.localizedString(forKey: key, value: key, table: nil)
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func shot(_ app: XCUIApplication, _ name: String, _ language: String?) {
        let screenshot = app.screenshot(), name = "\(language ?? "en")-\(name)"
        let attachment = XCTAttachment(screenshot: screenshot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let directory = ProcessInfo.processInfo.environment["KRIA_SHOT_DIR"] {
            try? screenshot.pngRepresentation.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name + ".png"))
        }
    }

    private func makeVideo(_ app: XCUIApplication, _ language: String?) {
        let openProjects = app.buttons[localized("Open projects", language)]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 30))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)], timeout: 20), .completed)
        newChat.tap()
        app.chooseFormat("montage")
        for title in ["Send clips", "Create this video"] {
            let button = app.buttons[localized(title, language)]
            XCTAssertTrue(button.waitForExistence(timeout: 15), title)
            button.tap()
        }
        XCTAssertTrue(app.buttons[localized("Open editor", language)].waitForExistence(timeout: 60), "the video is ready")
    }

    private func clipLengths(_ app: XCUIApplication) -> [String] {
        (1...5).map { element(app, "native-editor-clip-\($0)") }.filter(\.exists).map { $0.value as? String ?? "" }
    }

    private func waitForLengths(_ app: XCUIApplication, _ expected: [String], _ message: String) {
        let settled = NSPredicate { _, _ in self.clipLengths(app).starts(with: expected) }
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: settled, object: nil)], timeout: 30)
        XCTAssertEqual(Array(clipLengths(app).prefix(expected.count)), expected, message)
    }

    /// The playhead's second.
    private func currentSecond(_ app: XCUIApplication) -> Double {
        let time = element(app, "native-editor-current-time")
        let parts = (time.value as? String ?? time.label).split(separator: ":").compactMap { Double($0) }
        return parts.count == 2 ? parts[0] * 60 + parts[1] : .infinity
    }

    /// Mean red, green and blue of the preview, 0-255.
    private func previewColor(_ app: XCUIApplication) -> [Double] {
        let image = app.screenshot().image, frame = element(app, "native-editor-preview").frame, scale = image.scale
        guard let cropped = image.cgImage?.cropping(to: frame.applying(CGAffineTransform(scaleX: scale, y: scale))) else { return [] }
        var pixel = [UInt8](repeating: 0, count: 4)
        CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(),
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)?.draw(cropped, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return pixel.prefix(3).map(Double.init)
    }

    private func askForAScene(_ app: XCUIApplication, _ language: String? = nil) {
        let add = app.buttons["chat-add-scene"]
        XCTAssertTrue(add.waitForExistence(timeout: 40), "a Montage gets no ideas, so the chat offers a way to ask")
        XCTAssertFalse(element(app, "scene-ideas-card").exists)
        for _ in 0..<4 where !add.isHittable { app.swipeUp() }
        shot(app, "1 the way to ask", language)
        add.tap()

        let own = app.buttons["scene-describe-own"]
        XCTAssertTrue(own.waitForExistence(timeout: 15))
        XCTAssertFalse(add.exists, "one open set at a time")
        let helper = localized("Describe a scene. It plays as its own clip, with no sound of its own, and makes your video longer.", language)
        XCTAssertTrue(app.staticTexts[helper].exists, "the card says what a scene is here")
        shot(app, "2 the empty set", language)
        own.tap()
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (elementType == %d OR elementType == %d)",
            "scene-editor-field", XCUIElement.ElementType.textView.rawValue, XCUIElement.ElementType.textField.rawValue)).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        field.tap()
        field.typeText("A big 3 for our third win")
        app.buttons["scene-editor-save"].tap()
        let make = app.buttons["scene-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 5))
        make.tap()
        XCTAssertTrue(app.buttons["scene-open-0"].waitForExistence(timeout: 40), "the scene is made and in the edit")
    }

    private func openTheScene(_ app: XCUIApplication) {
        let open = app.buttons["scene-open-0"]
        for _ in 0..<4 where !open.isHittable { app.swipeUp() }
        open.tap()
    }

    private func journey(_ language: String?) {
        let app = launch(language: language)
        makeVideo(app, language)
        askForAScene(app, language)
        XCTAssertTrue(element(app, "scene-mode-0").exists, "the row says the video gets longer")
        XCTAssertFalse(app.buttons["scene-change-0"].exists, "a clip cannot be changed, only taken out")
        shot(app, "3 the made scene", language)
        openTheScene(app)

        let first = element(app, "native-editor-clip-1")
        XCTAssertTrue(first.waitForExistence(timeout: 40))
        // The timeline draws only the clips in view: zoom out until the scene and her next clip both are.
        first.pinch(withScale: 0.3, velocity: -1)
        shot(app, "4 the locked clip", language)
        waitForLengths(app, ["6.000", "2.000"], "the scene opens the video at its own 6 s, not a photo's 3 s")
        // The clips are laid out before the preview is built, and the length follows the preview.
        let length = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "0:11.6"), object: element(app, "native-editor-duration"))
        XCTAssertEqual(XCTWaiter.wait(for: [length], timeout: 40), .completed, "6 s of scene, her 4 s and the 1.6 s Kria ending")
        XCTAssertTrue(first.isSelected, "Open lands on the scene")
        let strip = element(app, "native-editor-scene-clip-strip")
        XCTAssertTrue(strip.waitForExistence(timeout: 5), "the strip says why there are no tools")
        for id in Self.clipTools { XCTAssertFalse(element(app, id).exists, "\(id) on a generated scene") }
        let template = localized("Generated scene, clip %lld, %.1f seconds", language)
        XCTAssertNotEqual(first.label, element(app, "native-editor-clip-2").label)
        XCTAssertEqual(first.label, String(format: template, locale: Locale(identifier: language ?? "en"), 1, 6.0))
        XCTAssertEqual(strip.label, localized("This scene plays as its own clip, so it keeps its whole length. You can move it. To take it out, use Undo or ask Kria.", language))
        XCTAssertTrue(element(app, "native-editor-previous-preview-status").waitForNonExistence(timeout: 40), "the preview caught up with the edit")
        XCTAssertFalse(element(app, "native-editor-preview-fallback").exists)
        XCTAssertTrue(app.staticTexts[localized("Applying your edit", language)].waitForNonExistence(timeout: 40), "the preview is drawn, so its colour is the scene's")
        let sceneColor = previewColor(app)
        shot(app, "4 the locked clip", language)

        // Whole move: past her next clip.
        let second = first.frame.width / 6
        let grip = first.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.5))
        grip.press(forDuration: 0.8, thenDragTo: grip.withOffset(CGVector(dx: first.frame.width * 0.75, dy: 0)), withVelocity: 60, thenHoldForDuration: 0.4)
        waitForLengths(app, ["2.000", "6.000"], "the scene moved whole")
        // On a narrow phone the drag reaches the screen's edge, which scrolls the timeline on to the scene: go back 1 s.
        if currentSecond(app) >= 2 {
            let playhead = element(app, "native-editor-playhead").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            playhead.press(forDuration: 0.05, thenDragTo: playhead.withOffset(CGVector(dx: -second, dy: 0)), withVelocity: 20, thenHoldForDuration: 0.3)
        }
        XCTAssertLessThan(currentSecond(app), 2, "the playhead is on her own clip")
        let redrawn = NSPredicate { _, _ in zip(sceneColor, self.previewColor(app)).contains { abs($0 - $1) > 15 } }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: redrawn, object: nil)], timeout: 30), .completed,
                       "her own clip is under the playhead now, so the live preview draws the edit and not an old picture")
        shot(app, "5 moved between her clips", language)
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.isEnabled)
        save.tap()
        let saved = NSPredicate { _, _ in !save.exists || !save.isEnabled }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: saved, object: nil)], timeout: 30), .completed,
                       "the server takes the moved scene: its row is unchanged, muted and between hard cuts")
        waitForLengths(app, ["2.000", "6.000"], "the saved edit keeps the scene where she put it")

        // The same tools are there on her own clip, so their absence above is the lock.
        element(app, "native-editor-clip-1").tap()
        for id in Self.clipTools { XCTAssertTrue(element(app, id).waitForExistence(timeout: 5), "\(id) on her own clip") }
        XCTAssertFalse(strip.exists)
        element(app, "native-editor-adjust").tap()
        XCTAssertTrue(element(app, "native-editor-split-cut").waitForExistence(timeout: 5), "her own clip can be split")
    }

    private static let clipTools = ["native-editor-trim-leading", "native-editor-trim-trailing", "native-editor-adjust",
                                    "native-editor-clip-audio", "native-editor-delete"]

    func testACreatorAsksForASceneMovesItAndCannotCutIt() { journey(nil) }
    func testTheSameInGerman() { journey("de") }
    func testTheSameInTurkish() { journey("tr") }

    func testUndoInTheChatTakesTheClipOutAndTheWayToAskComesBack() {
        let app = launch()
        makeVideo(app, nil)
        askForAScene(app)
        let add = app.buttons["chat-add-scene"]
        let undo = app.buttons["scene-undo-0"]
        XCTAssertTrue(undo.waitForExistence(timeout: 40))
        for _ in 0..<4 where !undo.isHittable { app.swipeUp() }
        undo.tap()
        let gone = NSPredicate { _, _ in !undo.exists }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: gone, object: nil)], timeout: 20), .completed)
        XCTAssertTrue(add.waitForExistence(timeout: 20), "she can ask again")
        let editor = app.buttons["Open editor"]
        for _ in 0..<4 where !editor.isHittable { app.swipeDown() }
        editor.tap()
        XCTAssertTrue(element(app, "native-editor-clip-1").waitForExistence(timeout: 40))
        waitForLengths(app, ["2.000", "2.000"], "the scene is out of the edit and its gap closed")
        XCTAssertFalse(element(app, "native-editor-clip-3").exists)
    }

    func testTheEditorsUndoTakesTheSceneOutAndTheNextSaveLeavesItOut() {
        let app = launch()
        makeVideo(app, nil)
        askForAScene(app)
        openTheScene(app)
        let first = element(app, "native-editor-clip-1")
        XCTAssertTrue(first.waitForExistence(timeout: 40))
        first.pinch(withScale: 0.3, velocity: -1)
        waitForLengths(app, ["6.000", "2.000"], "the scene is in the edit")
        element(app, "native-editor-undo").tap()
        waitForLengths(app, ["2.000", "2.000"], "Undo takes the scene out and closes its gap")
        XCTAssertFalse(element(app, "native-editor-clip-3").exists)
        let save = app.buttons["native-editor-save"]
        XCTAssertFalse(save.isEnabled, "the edit is the saved one again")
        element(app, "native-editor-clip-2").tap()
        let delete = app.buttons["native-editor-delete"]
        XCTAssertTrue(delete.waitForExistence(timeout: 5))
        let tools = app.scrollViews.containing(.button, identifier: "native-editor-delete").firstMatch
        // Asking whether a button past the screen's edge can be tapped fails the test, so its frame is compared.
        for _ in 0..<3 where !app.windows.firstMatch.frame.contains(delete.frame) { tools.swipeLeft() }
        delete.tap()
        waitForLengths(app, ["2.000"], "her next edit")
        XCTAssertTrue(save.isEnabled)
        save.tap()
        let saved = NSPredicate { _, _ in !save.exists || !save.isEnabled }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: saved, object: nil)], timeout: 30), .completed)
        waitForLengths(app, ["2.000"], "the scene stays out after the Save")
        XCTAssertFalse(element(app, "native-editor-clip-2").exists)
    }

    func testTheWayToAskIsNotShownWhileTheServerGateIsClosed() {
        let app = launch(montage: "ungated")
        makeVideo(app, nil)
        app.buttons["Open editor"].tap()
        XCTAssertTrue(element(app, "native-editor-clip-1").waitForExistence(timeout: 40), "the edit is loaded, so its capabilities are read")
        app.buttons["native-editor-back"].firstMatch.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 20))
        XCTAssertFalse(app.buttons["chat-add-scene"].waitForExistence(timeout: 5))
    }
}
