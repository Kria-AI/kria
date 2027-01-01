import XCTest

/// KRI-1711: Kria offers scenes in the chat once the video is made; the creator ticks ideas, edits an idea's prompt,
/// writes her own, makes them, and takes one out again. The offline server (`SceneSetUITestFixture`) sends `scene_set`
/// events in the real shape and keeps the route rules of `app/kria/scene_set.py`. `KRIA_CHAT_SCENE_ECHO` writes each
/// scene's paid attempts and whether its prompt was edited into its title, so both are read off the screen.
///
/// What this proves is the iPhone half against a stand-in server: no scene is rendered and nothing reaches the editor
/// timeline, because the scene backend is not wired yet (KRI-1723).
///
/// Failure modes pinned here: the ideas card not appearing after the video is ready, or appearing without the
/// capability; an edited prompt or an own prompt never reaching the pick; a blank own prompt saved; a prompt field
/// that takes more than the server's 500 characters, by fast typing or a paste (KRI-1729); a fifth scene picked; "Not now" making anything; a failed scene
/// that cannot be retried, or Retry paying for the others again; a relaunch mid-making that never finishes or pays
/// twice; Undo taking out more than the one scene; Turkish titles, a right-to-left quote or the largest text size
/// pushing the actions off the card.
///
/// KRI-1713, changing a made scene through its card, from the chat and from the editor. Against the same stand-in
/// server (`KRIA_CHAT_SCENE_CHANGE`), with each changed scene's version and the change ids it received in its title.
/// Failure modes pinned here: Edit prompt not opening on the scene's prompt, or not making one new version; the menu or
/// Undo open while a change is made; Try again while another change of the scene is in flight (from another device)
/// drawn as a plain failure, or never finishing that change; Undo after a change taking the scene out instead of
/// bringing the earlier one back; a refused Turkish word losing its text or showing its reason away from the word; an
/// empty word sent without a word; words an older scene cannot edit taking Try again away; a relaunch mid-change
/// sending a second change instead of finishing the one in flight; the editor not offering the change on a selected
/// card that is a made scene.
///
/// KRI-1738, pictures inside scenes (`KRIA_CHAT_SCENE_PICTURES`), with what the pick sent echoed into each picked scene's
/// title (`[pictures yes]` / `[pictures no]`). Failure modes pinned here: the notice missing, below the confirm or
/// without its price; a pick from that card not agreeing to pictures; a set offering none drawing a notice or sending
/// a yes; a missing picture hiding the made scene or saying nothing; the notice pushing the actions off the card in
/// Turkish at the largest text size beside a right-to-left quote.
///
/// KRI-1716, scenes picked beside the first video's render approval (`KRIA_CHAT_SCENE_PLANNED`), with every ask about a
/// scene that waits for the video echoed into its title (`[asked n]`). Failure modes pinned here (the 2026-12-04 report):
/// the second picked scene not made while the phone keeps asking about the first; a scene that waits for the video drawn
/// as being made (a spinner, "Making your scenes"); the phone asking about a waiting scene for as long as the approval
/// waits; a fallback scene saying nothing; the waiting scenes not placed once the video is made.
///
/// KRI-1812, a scene prompt typed at the largest text size (the 2026-12 report: Turkish, Accessibility XXXL). Failure
/// modes written before the fix: the line being typed sinking under the composer, the "View question" capsule or the
/// header, because a field up to eight lines tall (about 407 pt) cannot fit the strip the keyboard leaves the chat (about
/// 164 pt) and the chat follows the card's end, not the caret; the count appearing at 400 characters pinning the card's
/// end again so the field leaves the screen at 500; Save or Cancel out of reach with the keyboard up; the 500 limit or the
/// count from 400 drifting between two editors of one prompt; Cancel changing the idea; Save not writing the prompt back
/// to the card; the default text size losing its inline editor; a made scene's Edit prompt keeping the inline field.
@MainActor
final class SceneChatUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func launch(_ environment: [String: String] = [:], language: String? = nil, largestText: Bool = false,
                        relaunching app: XCUIApplication? = nil) -> XCUIApplication {
        let app = app ?? XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_SCENE_SETS": "1", "KRIA_CHAT_SCENE_ECHO": "1"].merging(environment) { $1 }
        app.launch()
        return app
    }

    private func localized(_ key: String, _ language: String?) -> String {
        guard let language, let path = Bundle(for: Self.self).path(forResource: language, ofType: "lproj"),
              let bundle = Bundle(path: path) else { return key }
        return bundle.localizedString(forKey: key, value: key, table: nil)
    }

    /// A new montage chat whose video the fixture server finishes; the server then offers its scene ideas.
    private func makeVideo(_ app: XCUIApplication, language: String? = nil) {
        askForVideo(app, language: language).tap()
        // At the largest text size the scene card pushes the ready card out of the lazy transcript, so either shows readiness.
        let openEditor = app.buttons[localized("Open editor", language)], make = app.buttons["scene-make"]
        let deadline = Date().addingTimeInterval(40)
        while !openEditor.exists, !make.waitForExistence(timeout: 2), Date() < deadline {}
        XCTAssertTrue(openEditor.exists || make.exists, "the video is ready")
    }

    /// A new montage chat up to its render approval; returns the approval's button.
    private func askForVideo(_ app: XCUIApplication, language: String? = nil) -> XCUIElement {
        let openProjects = app.buttons[localized("Open projects", language)]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)], timeout: 20), .completed)
        newChat.tap()
        app.chooseFormat("montage")
        let send = app.buttons[localized("Send clips", language)]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        let create = app.buttons[localized("Create this video", language)]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        return create
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func field(_ app: XCUIApplication) -> XCUIElement { textInput(app, "scene-editor-field") }

    /// A vertical SwiftUI field is a text view or a text field depending on the system; one query waits for either, so a
    /// lookup made before the field appears cannot settle on the wrong type.
    private func textInput(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (elementType == %d OR elementType == %d)", id,
            XCUIElement.ElementType.textView.rawValue, XCUIElement.ElementType.textField.rawValue)).firstMatch
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
    }

    /// Drags the transcript down until the element clears the floating header, so a screenshot shows it and a tap on it
    /// reaches it. The drag is slow and held, so it does not fling the transcript further than that.
    /// Only an element whose tap point sits under the header is moved: one wholly above the screen is not hittable, so
    /// XCUITest scrolls it in itself, and dragging the transcript thousands of points (the largest text size puts the
    /// first idea far above the screen) lost the card from the lazy transcript (KRI-1729 CI round 2).
    private func bringDown(_ element: XCUIElement, in app: XCUIApplication) {
        let top: CGFloat = 180
        guard element.exists else { return }
        let frame = element.frame
        guard frame.midY > 0, frame.minY < top else { return }
        let distance = min(top - frame.minY + 20, app.windows.firstMatch.frame.height / 2)
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.35))
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: 0, dy: distance)),
                    withVelocity: .slow, thenHoldForDuration: 0.3)
    }

    private func waitForLabel(_ element: XCUIElement, contains text: String, timeout: TimeInterval = 40) -> Bool {
        let predicate = NSPredicate(format: "label CONTAINS %@", text)
        return XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: timeout) == .completed
    }

    private func titled(_ app: XCUIApplication, _ prefix: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", prefix)).firstMatch
    }

    private func shot(_ app: XCUIApplication, _ name: String) {
        let screenshot = app.screenshot()
        let attachment = XCTAttachment(screenshot: screenshot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let directory = ProcessInfo.processInfo.environment["KRIA_SHOT_DIR"] {
            try? screenshot.pngRepresentation.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name + ".png"))
        }
    }

    private func openIdeas(_ app: XCUIApplication, language: String? = nil) {
        makeVideo(app, language: language)
        let card = element(app, "scene-ideas-card")
        XCTAssertTrue(card.waitForExistence(timeout: 30), "the server offers scene ideas once the video is ready")
        reveal(app.buttons["scene-make"], in: app)
        settle(card)
        // Scrolled to its end, the transcript can leave the first idea under the floating header: XCUITest counts it as
        // hittable, but a tap on it lands on the header and picks nothing (KRI-1729 CI: every test that picked idea 0
        // without editing it made nothing). Its pencil passed only because XCUITest scrolls a covered small button first.
        bringDown(app.buttons["scene-idea-0"], in: app)
        settle(card)
    }

    /// A tap while the transcript still scrolls to its end only stops the scroll, so taps wait for the card to hold still.
    private func settle(_ element: XCUIElement) {
        var last = element.frame
        for _ in 0..<20 {
            Thread.sleep(forTimeInterval: 0.3)
            let now = element.frame
            if now == last { return }
            last = now
        }
    }

    /// The system Paste of the field's edit menu: a tap on the focused, empty field offers it, a long press otherwise.
    private func paste(into field: XCUIElement, in app: XCUIApplication) {
        let paste = pasteItem(app)
        field.tap()
        if !paste.waitForExistence(timeout: 3) { field.press(forDuration: 1.2) }
        XCTAssertTrue(paste.waitForExistence(timeout: 5), "the edit menu offers Paste")
        paste.tap()
    }

    /// The edit menu's Paste. The menu follows the app's language, so a Turkish launch names it Yapıştır.
    private func pasteItem(_ app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label IN %@ AND (elementType == %d OR elementType == %d)",
            ["Paste", "Yapıştır"], XCUIElement.ElementType.menuItem.rawValue, XCUIElement.ElementType.button.rawValue)).firstMatch
    }

    private func writeOwn(_ app: XCUIApplication, _ text: String) {
        app.buttons["scene-describe-own"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["scene-editor-save"].isEnabled, "a blank own prompt cannot be saved")
        field(app).typeText(text)
        app.buttons["scene-editor-save"].tap()
    }

    private func standsAtTheLimit(_ app: XCUIApplication, timeout: TimeInterval) -> Bool {
        let count = element(app, "scene-editor-count")
        let deadline = Date().addingTimeInterval(timeout)
        while true {
            if count.exists, count.label.hasPrefix("500"), (field(app).value as? String)?.count == 500 { return true }
            if Date() >= deadline { return false }
            Thread.sleep(forTimeInterval: 0.2)
        }
    }

    private func limitReading(_ app: XCUIApplication) -> String {
        let count = element(app, "scene-editor-count")
        return "count \(count.exists ? count.label : "missing"), field \((field(app).value as? String)?.count ?? -1) characters"
    }

    /// KRI-1846 (FM32): a scene's text field takes the keyboard when it opens. Drawn again by the chat's safety net it does
    /// not: what is being typed below goes on there.
    func testAListBuiltAgainLeavesTheKeyboardWhereItIs() {
        let app = launch(["KRIA_CHAT_LOSE_ROWS": "gone", "KRIA_PERF_COUNTERS": "1"])
        openIdeas(app)
        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        let words = field(app).value as? String
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        composer.typeText("Keep")
        loseTheRows(app)
        XCTAssertTrue(field(app).waitForExistence(timeout: 15), "the new list has the open field")
        Thread.sleep(forTimeInterval: 1.5)
        app.typeText(" going")
        XCTAssertEqual(composer.value as? String, "Keep going", "the words still go into the composer")
        XCTAssertEqual(field(app).value as? String, words, "and not into the scene")
        shot(app, "kri1846-scene-field-after-rebuild")
    }

    /// KRI-1846 (FM41, FM43, FM45): words typed into a scene and not saved yet, when the chat's safety net builds the list
    /// again. They are still in the open field, nothing was made or sent, and they are what is saved and made.
    func testWordsInAnOpenSceneSurviveTheNewList() {
        let app = launch(["KRIA_CHAT_LOSE_ROWS": "gone", "KRIA_PERF_COUNTERS": "1"])
        openIdeas(app)
        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        field(app).typeText(" Big title: The switch that won it.")
        let words = field(app).value as? String
        XCTAssertEqual(words?.contains("The switch that won it."), true, "precondition")
        let sent = writes(app)
        XCTAssertFalse(sent.isEmpty, "precondition: the app's requests can be counted")
        shot(app, "kri1846-scene-words-before")

        loseTheRows(app)
        XCTAssertTrue(field(app).waitForExistence(timeout: 15), "the new list has the open field")
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(field(app).value as? String, words, "the words are still in the scene")
        XCTAssertEqual(writes(app), sent, "nothing was sent")
        shot(app, "kri1846-scene-words-after")

        reveal(app.buttons["scene-editor-save"], in: app)
        app.buttons["scene-editor-save"].tap()
        XCTAssertTrue(app.buttons["scene-idea-0"].waitForExistence(timeout: 5))
        reveal(app.buttons["scene-make"], in: app)
        app.buttons["scene-make"].tap()
        XCTAssertTrue(titled(app, "The 4-3-3 switch [paid 1] [edited]").waitForExistence(timeout: 40), "her words reached the server, once")
    }

    /// Takes the chat's rows away and waits for the new list. By the app's own count: the rows are gone for about a second,
    /// which one slow look at the screen can miss.
    private func loseTheRows(_ app: XCUIApplication) {
        CFNotificationCenterPostNotification(CFNotificationCenterGetDarwinNotifyCenter(),
                                             CFNotificationName("com.kria.app.test.lose-chat-rows" as CFString), nil, nil, true)
        let counters = app.staticTexts["perf-counters"]
        for step in ["chat.rowsLost=1", "chat.listRebuilt=1"] {
            let counted = expectation(for: NSPredicate(format: "label CONTAINS %@", step), evaluatedWith: counters)
            XCTAssertEqual(XCTWaiter.wait(for: [counted], timeout: 20), .completed, step)
        }
    }

    /// Requests that change something on the server, from the app's debug counters. A finished video that is drawn again
    /// loads again and reports how that went: that is not one of them.
    private func writes(_ app: XCUIApplication) -> [String] {
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { return [] }
        return probe.label.split(separator: "\n").map(String.init)
            .filter { $0.hasPrefix("net ") && !$0.hasPrefix("net GET ") && !$0.contains("/playback-diagnostics") }.sorted()
    }

    func testIdeasAnEditedIdeaAndAnOwnPromptAreMadeAndUndoTakesOutOne() {
        let app = launch()
        openIdeas(app)
        XCTAssertTrue(app.buttons["scene-idea-0"].label.contains("The 4-3-3 switch"))
        XCTAssertTrue(app.buttons["scene-idea-0"].label.contains("a 4-3-3 after half-time"), "the idea names the words it sits on")
        XCTAssertTrue(app.buttons["scene-idea-0"].label.contains("0:12"))
        XCTAssertFalse(app.buttons["scene-make"].isEnabled, "nothing is made before a pick")
        shot(app, "kri1711-ideas")

        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertEqual(field(app).value as? String, "Eleven dots move from a 4-4-2 to a 4-3-3.", "the editor opens on the idea's words")
        field(app).typeText(" Big title: The switch that won it.")
        shot(app, "kri1711-edit-prompt")
        app.buttons["scene-editor-save"].tap()
        XCTAssertTrue(app.buttons["scene-idea-0"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["scene-idea-0"].isSelected, "saving an edit ticks the idea")
        XCTAssertTrue(app.buttons["scene-idea-0"].label.contains("The switch that won it"))

        writeOwn(app, "A map of the stadium with the away end lit up")
        XCTAssertTrue(app.buttons["scene-own-0"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["scene-own-0"].isSelected)
        XCTAssertEqual(app.buttons["scene-make"].label, "Make 2 scenes")
        shot(app, "kri1711-picked")

        app.buttons["scene-make"].tap()
        XCTAssertTrue(element(app, "scene-you-chose").waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "scene-ideas-card").exists, "the answer is spent")
        let edited = titled(app, "The 4-3-3 switch [paid 1] [edited]")
        let own = titled(app, "A map of the stadium with the away end lit up [paid 1]")
        XCTAssertTrue(edited.waitForExistence(timeout: 40), "the edited prompt reached the server and was paid for once")
        XCTAssertTrue(own.waitForExistence(timeout: 40), "the own prompt was made once")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Added"))
        XCTAssertTrue(app.staticTexts["Scenes added"].exists)
        XCTAssertTrue(app.buttons["scene-open-0"].exists && app.buttons["scene-open-1"].exists, "each made scene links to the editor")
        reveal(app.buttons["scene-undo-1"], in: app)
        shot(app, "kri1711-added")

        app.buttons["scene-undo-1"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Taken out", timeout: 20))
        XCTAssertTrue(element(app, "scene-state-0").label.contains("Added"), "Undo takes out only that scene")
        XCTAssertFalse(app.buttons["scene-undo-1"].exists)
        shot(app, "kri1711-undo")

        // This fixture flow has no phone-rendered edit, so the editor shows its load failure; any editor surface counts.
        let editor = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@", "native-editor-")).firstMatch
        XCTAssertFalse(editor.exists)
        app.buttons["scene-open-0"].tap()
        XCTAssertTrue(editor.waitForExistence(timeout: 30), "Open lands in the editor")
        shot(app, "kri1711-open-editor")
    }

    func testScenesPickedBeforeTheVideoAreAllMadeShownAsReadyAndPlacedOnceTheVideoIsMade() {
        let app = launch(["KRIA_CHAT_SCENE_PLANNED": "1", "KRIA_CHAT_SCENE_FRAMES": "fallback"])
        let create = askForVideo(app)
        let card = element(app, "scene-ideas-card")
        XCTAssertTrue(card.waitForExistence(timeout: 30), "Kria offers scenes beside the waiting approval")
        reveal(app.buttons["scene-make"], in: app)
        settle(card)
        app.buttons["scene-idea-0"].tap()
        app.buttons["scene-idea-1"].tap()
        XCTAssertEqual(app.buttons["scene-make"].label, "Make 2 scenes")
        app.buttons["scene-make"].tap()

        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Ready for your video"), "the first scene is made")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Ready for your video"), "the second is made before the video")
        let first = titled(app, "The 4-3-3 switch [paid 1] [asked 1]"), second = titled(app, "68% of the ball [paid 1] [asked 1]")
        XCTAssertTrue(first.waitForExistence(timeout: 10) && second.waitForExistence(timeout: 10), "each made once, each asked about once it waits")
        XCTAssertTrue(app.staticTexts["Scenes ready for your video"].exists)
        XCTAssertFalse(app.staticTexts["Making your scenes"].exists, "nothing is being made any more")
        XCTAssertTrue(element(app, "scene-frames-0").label.contains("Shows your words"), "a fallback scene says so")
        XCTAssertFalse(element(app, "scene-frames-1").exists)
        XCTAssertFalse(app.buttons["scene-undo-0"].exists, "a scene with no video to go into has nothing to undo yet")
        reveal(element(app, "scene-state-1"), in: app)
        shot(app, "kri1716-ready-for-video")
        Thread.sleep(forTimeInterval: 10)
        XCTAssertTrue(first.exists && second.exists, "the phone stopped asking while the approval waits")

        for _ in 0..<6 where !create.isHittable { app.swipeDown() }
        create.tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added", timeout: 60), "placed once the video is made")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Added"))
        XCTAssertTrue(app.staticTexts["Scenes added"].exists)
        reveal(element(app, "scene-state-1"), in: app)
        shot(app, "kri1716-added-after-video")
    }

    /// KRI-1737: an idea that pauses the video says the video gets longer by the scene; one that plays over it says
    /// nothing new. This build names `sceneSegments`, so the stand-in server places the pausing idea as its own part, and
    /// the made row says so.
    func testASceneThatPausesTheVideoSaysItGetsLongerBeforeAndAfterItIsMade() {
        let app = launch(["KRIA_CHAT_SCENE_SEGMENT_IDEA": "1"])
        openIdeas(app)
        XCTAssertTrue(app.buttons["scene-idea-1"].label.contains("Plays on its own"), "the 68% idea pauses the video")
        XCTAssertTrue(app.buttons["scene-idea-1"].label.contains("longer"))
        XCTAssertFalse(app.buttons["scene-idea-2"].label.contains("Plays on its own"), "a cover idea plays over her video")
        shot(app, "kri1737-ideas-mode")

        app.buttons["scene-idea-1"].tap()
        app.buttons["scene-idea-2"].tap()
        XCTAssertEqual(app.buttons["scene-make"].label, "Make 2 scenes")
        app.buttons["scene-make"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Added"))
        XCTAssertTrue(element(app, "scene-mode-0").label.contains("Plays on its own"), "placed as its own part of the video")
        XCTAssertFalse(element(app, "scene-mode-1").exists, "the cover says nothing new")
        reveal(element(app, "scene-state-1"), in: app)
        shot(app, "kri1737-made-mode")
    }

    func testAFourthSceneIsTheCapAndRetryPaysOnlyForTheFailedOne() {
        let app = launch(["KRIA_CHAT_SCENE_FAIL": "first"])
        openIdeas(app)
        for index in 0..<3 { app.buttons["scene-idea-\(index)"].tap() }
        writeOwn(app, "The final whistle")
        XCTAssertTrue(element(app, "scene-cap").waitForExistence(timeout: 5), "four is the most")
        XCTAssertFalse(app.buttons["scene-describe-own"].exists, "no fifth scene can be described")
        XCTAssertEqual(app.buttons["scene-make"].label, "Make 4 scenes")
        shot(app, "kri1711-cap")

        app.buttons["scene-make"].tap()
        XCTAssertTrue(app.staticTexts["Couldn’t make this one"].waitForExistence(timeout: 60), "the first scene failed")
        for prefix in ["68% of the ball [paid 1]", "Three things that changed [paid 1]", "The final whistle [paid 1]"] {
            XCTAssertTrue(titled(app, prefix).waitForExistence(timeout: 40), "\(prefix): made once")
        }
        let retry = app.buttons["scene-retry-0"]
        bringDown(element(app, "scene-row-0"), in: app)
        shot(app, "kri1711-failed")
        retry.tap()
        XCTAssertTrue(titled(app, "The 4-3-3 switch [paid 2]").waitForExistence(timeout: 40), "the retry is a second attempt of that scene only")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertFalse(app.staticTexts["Couldn’t make this one"].exists)
        for prefix in ["68% of the ball [paid 1]", "Three things that changed [paid 1]", "The final whistle [paid 1]"] {
            XCTAssertTrue(titled(app, prefix).exists, "\(prefix): the retry did not pay for it again")
        }
        shot(app, "kri1711-retried")
    }

    func testRelaunchingMidMakingFinishesWithoutPayingTwice() {
        let persist = UUID().uuidString
        let app = launch(["KRIA_CHAT_SCENE_HOLD": "1", "KRIA_GENERATED_MEDIA_PERSIST": persist])
        openIdeas(app)
        app.buttons["scene-idea-0"].tap()
        app.buttons["scene-idea-1"].tap()
        app.buttons["scene-make"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertTrue(titled(app, "68% of the ball [paid 1]").waitForExistence(timeout: 20))
        XCTAssertTrue(element(app, "scene-state-1").label.contains("Making"), "the second scene is still in flight")
        shot(app, "kri1711-making")
        app.terminate()

        _ = launch(["KRIA_GENERATED_MEDIA_PERSIST": persist], relaunching: app)
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Added", timeout: 60), "the relaunch asked for the scene still in flight")
        XCTAssertTrue(titled(app, "68% of the ball [paid 1]").exists, "the repeated request paid nothing more")
        XCTAssertTrue(titled(app, "The 4-3-3 switch [paid 1]").exists)
        shot(app, "kri1711-resumed")
    }

    /// KRI-1729: the field once held 511 characters while its count said 500 (fast typing). A paste past the limit puts in
    /// what fits and never half an emoji, typing at the limit puts nothing in, and fast typing stops at the limit.
    func testNotNowMakesNothingAndTheOwnPromptStopsAtTheLimit() {
        let fits = String(repeating: "Kick. ", count: 83) + "👍🏽"
        UIPasteboard.general.string = fits + "👍🏽 and more"
        let app = launch()
        openIdeas(app)
        app.buttons["scene-describe-own"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertTrue(element(app, "scene-editor-card").exists, "at the default text size the prompt is edited in the card")
        XCTAssertFalse(element(app, "scene-editor-sheet").exists, "with no sheet (KRI-1812)")
        paste(into: field(app), in: app)
        XCTAssertEqual(field(app).value as? String, fits, "a paste puts in its first 500 code points, never half an emoji")
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("500"), "the count reads the field: \(count.label)")
        field(app).typeText("Goal")
        XCTAssertEqual(field(app).value as? String, fits, "typing at the limit puts nothing in")
        shot(app, "kri1729-paste-limit")
        app.buttons["scene-editor-cancel"].tap()

        let own = app.buttons["scene-describe-own"]
        XCTAssertTrue(own.waitForExistence(timeout: 5))
        own.tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertEqual(field(app).value as? String, "", "Cancel kept nothing")
        field(app).typeText(String(repeating: "Goal. ", count: 87))
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("500"), "the field stops at the server's limit: \(count.label)")
        XCTAssertEqual((field(app).value as? String)?.unicodeScalars.count, 500, "the field holds what its count says")
        shot(app, "kri1711-limit")
        app.buttons["scene-editor-cancel"].tap()
        XCTAssertFalse(app.buttons["scene-own-0"].exists, "Cancel adds nothing")

        app.buttons["scene-idea-1"].tap()
        app.buttons["scene-not-now"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-you-chose"), contains: "Not now", timeout: 20))
        XCTAssertFalse(element(app, "scene-status-card").exists, "nothing is made")
        XCTAssertFalse(element(app, "scene-ideas-card").exists)
        shot(app, "kri1711-not-now")
    }

    /// KRI-1890: the field refuses what does not fit, and the caret stays where the creator put it. At the limit a
    /// keystroke in the middle adds nothing and pushes nothing off the end; after one character is deleted there, the
    /// next one goes in at the same place, not at the end (the old field moved the caret to the end).
    func testTypingInTheMiddleAtTheLimitKeepsTheCaretAndTheEnd() {
        let app = launch()
        openIdeas(app)
        app.buttons["scene-describe-own"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        field(app).typeText(String(repeating: "Goal. ", count: 87))
        XCTAssertTrue(standsAtTheLimit(app, timeout: 10), "the field stops at the server's limit: \(limitReading(app))")
        // The end is read from the field, not assumed: a busy simulator can drop one of the 522 typed keys, which
        // shifts the kept 500 characters ("... Goal. Goa" instead of "... Goal. Go") without the field doing anything wrong.
        let end = String(((field(app).value as? String) ?? "").suffix(8))
        // The field shows the last lines of the 500 characters, so its middle line is the middle of the text. Its top
        // lines can sit under the floating Chat/Editor bar, where a tap moves no caret.
        field(app).coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.5)).tap()
        field(app).typeText("Z")
        field(app).typeText(XCUIKeyboardKey.delete.rawValue)
        field(app).typeText("Y")
        settle(field(app))
        let value = (field(app).value as? String) ?? ""
        let tail = "…\(value.suffix(16))"
        XCTAssertTrue(value.contains("Y") && !value.hasSuffix("Y"), "the last letter went in where the caret was, not at the end: \(tail)")
        XCTAssertFalse(value.contains("Z"), "a keystroke at the limit adds nothing: \(tail)")
        XCTAssertTrue(end.count == 8 && value.hasSuffix(end), "typing in the middle pushed nothing off the end (\(end)): \(tail)")
        XCTAssertTrue(standsAtTheLimit(app, timeout: 0), "the field is at the limit again: \(limitReading(app))")
        shot(app, "kri1890-caret")
    }

    func testTurkishLongTitlesARightToLeftQuoteAndTheLargestTextKeepTheActionsOnTheCard() {
        let app = launch(["KRIA_CHAT_SCENE_IDEAS": "long", "KRIA_CHAT_SCENE_PICTURES": "2"], language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let make = app.buttons["scene-make"]
        let window = app.windows.firstMatch.frame
        XCTAssertEqual(make.label, localized("Make scenes", "tr"))
        let notice = element(app, "scene-pictures-notice")
        XCTAssertTrue(notice.exists, "the picture notice is drawn in Turkish too")
        XCTAssertTrue(notice.label.contains("0,04"), "the price is written the Turkish way: \(notice.label)")
        XCTAssertLessThanOrEqual(notice.frame.maxX, window.maxX + 1, "the notice wraps inside the card")
        app.buttons["scene-idea-1"].tap()
        XCTAssertTrue(app.buttons["scene-idea-1"].label.contains("الاستحواذ"), "the right-to-left quote is shown")
        reveal(make, in: app)
        XCTAssertTrue(make.isHittable)
        XCTAssertLessThanOrEqual(make.frame.maxX, window.maxX + 1, "the primary stays on screen")
        let notNow = app.buttons["scene-not-now"]
        reveal(notNow, in: app)
        XCTAssertTrue(notNow.isHittable)
        XCTAssertEqual(notNow.label, localized("Not now", "tr"))
        shot(app, "kri1711-turkish-largest")
        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        let save = app.buttons["scene-editor-save"]
        settle(save)
        XCTAssertTrue(save.isHittable, "Save is in view above the composer")
        shot(app, "kri1711-turkish-editor")
        field(app).tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "the prompt takes typing")
    }

    // MARK: A prompt typed at the largest text size (KRI-1812)

    /// Where a typed line can be read: above the keyboard, and under a sheet's bar when the prompt has a sheet, else under
    /// the chat's header and above its composer. The chat's parts count only while their buttons are hittable.
    private func readableStrip(_ app: XCUIApplication, save: String) -> ClosedRange<CGFloat> {
        let window = app.windows.firstMatch.frame
        var top = window.minY, bottom = window.maxY
        let bar = app.navigationBars.containing(.button, identifier: save).firstMatch
        if bar.exists {
            top = max(top, bar.frame.maxY)
        } else {
            if element(app, "workspace-menu-toggle").isHittable { top = max(top, app.otherElements["workspace-header"].frame.maxY) }
            for id in ["chat-answering", "chat-attach"] where element(app, id).isHittable {
                bottom = min(bottom, element(app, id).frame.minY)
            }
        }
        let keyboard = app.keyboards.firstMatch
        if keyboard.exists { bottom = min(bottom, keyboard.frame.minY) }
        return top...max(top, bottom)
    }

    /// The line being typed, then the whole field, lies in the readable strip. Typing at the end lands on the field's last
    /// line (a field past its lines scrolls inside itself to keep the caret there), about 50 pt tall at this size.
    private func assertReadable(_ field: XCUIElement, in app: XCUIApplication, save: String, _ moment: String,
                                file: StaticString = #filePath, line: UInt = #line) {
        let strip = readableStrip(app, save: save), frame = field.frame, height = min(50, frame.height)
        let caretLine = CGRect(x: frame.minX, y: frame.maxY - height, width: frame.width, height: height)
        XCTAssertLessThanOrEqual(caretLine.maxY, strip.upperBound + 1, "\(moment): the line being typed is under the keyboard or "
                                 + "the composer: caret line \(caretLine), readable \(strip)", file: file, line: line)
        XCTAssertGreaterThanOrEqual(caretLine.minY, strip.lowerBound - 1, "\(moment): the line being typed is under the header "
                                    + "or bar: caret line \(caretLine), readable \(strip)", file: file, line: line)
        XCTAssertGreaterThanOrEqual(frame.minY, strip.lowerBound - 1, "\(moment): the field runs under the header or bar: field "
                                    + "\(frame), readable \(strip)", file: file, line: line)
    }

    /// The keyboard, from the sheet's own focus or from a tap on the field's end.
    private func startTyping(_ field: XCUIElement, in app: XCUIApplication) {
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        if !app.keyboards.firstMatch.waitForExistence(timeout: 2) {
            field.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.95)).tap()
        }
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "the prompt takes typing")
    }

    func testAtTheLargestTextTheLineBeingTypedStaysVisible() {
        let app = launch(["KRIA_CHAT_SCENE_IDEAS": "long"], language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let describe = app.buttons["scene-describe-own"]
        reveal(describe, in: app)
        settle(describe)
        describe.tap()
        let prompt = field(app)
        startTyping(prompt, in: app)
        prompt.typeText(String(repeating: "Gol. Taraftar ayakta. ", count: 14))
        settle(prompt)
        assertReadable(prompt, in: app, save: "scene-editor-save", "after 308 characters")
        let save = app.buttons["scene-editor-save"]
        XCTAssertTrue(save.isHittable, "Save stays in reach with the keyboard up")
        shot(app, "kri1812-typing-largest")
        save.tap()
        let own = app.buttons["scene-own-0"]
        XCTAssertTrue(own.waitForExistence(timeout: 5), "Save writes the prompt back to the card")
        XCTAssertTrue(own.isSelected, "a saved own prompt is picked")
        XCTAssertTrue(own.label.contains("Taraftar ayakta."), "the card shows the typed prompt: \(own.label)")
        shot(app, "kri1812-saved-largest")
    }

    private func waitUntilGone(_ element: XCUIElement, timeout: TimeInterval = 5) -> Bool {
        XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: element)],
                       timeout: timeout) == .completed
    }

    func testAtTheLargestTextThePromptReachesTheLimitWithoutJumping() {
        let app = launch(["KRIA_CHAT_SCENE_IDEAS": "long"], language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let idea = app.buttons["scene-idea-0"]
        bringDown(idea, in: app)
        settle(idea)
        let before = idea.label
        app.buttons["scene-idea-0-edit"].tap()
        let sheet = element(app, "scene-editor-sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 5), "at the largest text the prompt opens in its own sheet")
        XCTAssertFalse(element(app, "scene-editor-card").exists, "and not inside the chat")
        let prompt = field(app)
        startTyping(prompt, in: app)
        XCTAssertFalse(element(app, "scene-editor-count").exists, "no count below 400 characters")
        prompt.typeText(String(repeating: "Gol. ", count: 104))
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("500"), "the sheet stops at the server's limit, as the card does: \(count.label)")
        XCTAssertEqual((prompt.value as? String)?.count, 500)
        settle(prompt)
        assertReadable(prompt, in: app, save: "scene-editor-save", "at 500 characters")
        let strip = readableStrip(app, save: "scene-editor-save")
        XCTAssertTrue(strip.contains(count.frame.minY) && strip.contains(count.frame.maxY),
                      "the count stays on screen: \(count.frame), readable \(strip)")
        XCTAssertTrue(app.buttons["scene-editor-cancel"].isHittable, "Cancel stays in reach with the keyboard up")
        shot(app, "kri1812-limit-largest")
        app.buttons["scene-editor-cancel"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Cancel closes the sheet")
        XCTAssertEqual(app.buttons["scene-idea-0"].label, before, "Cancel leaves the idea as it was")
        XCTAssertFalse(app.buttons["scene-idea-0"].isSelected, "and does not pick it")
    }

    /// KRI-1812 with KRI-1729: the sheet's field is the same limited field as the card's. Failure modes pinned here: a
    /// paste in the sheet landing past 500 or splitting an emoji; typing at the limit adding to it; the count missing or
    /// disagreeing with the field; the caret's line under the keyboard after a paste of nine lines; Cancel keeping the
    /// pasted text as an own prompt.
    func testAtTheLargestTextAPasteInTheSheetStopsAtTheLimitAndCancelKeepsNothing() {
        let fits = String(repeating: "Kick. ", count: 83) + "👍🏽"
        UIPasteboard.general.string = fits + "👍🏽 and more"
        let app = launch(language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let describe = app.buttons["scene-describe-own"]
        reveal(describe, in: app)
        settle(describe)
        describe.tap()
        let sheet = element(app, "scene-editor-sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 5), "at the largest text an own prompt opens in its own sheet")
        let prompt = field(app)
        XCTAssertTrue(prompt.waitForExistence(timeout: 5))
        paste(into: prompt, in: app)
        XCTAssertEqual(prompt.value as? String, fits, "a paste puts in its first 500 code points, never half an emoji")
        prompt.typeText("Goal")
        XCTAssertEqual(prompt.value as? String, fits, "typing at the limit puts nothing in")
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("500"), "the count reads the field: \(count.label)")
        settle(prompt)
        assertReadable(prompt, in: app, save: "scene-editor-save", "after a paste at the limit")
        shot(app, "kri1812-paste-limit-largest")
        app.buttons["scene-editor-cancel"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Cancel closes the sheet")
        XCTAssertFalse(app.buttons["scene-own-0"].exists, "Cancel keeps nothing as an own prompt")
        describe.tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertEqual(field(app).value as? String, "", "the reopened sheet starts empty")
    }

    /// Tadic's replay for the combined field: at the largest text, a Turkish own prompt that ends in a distinct word gets a
    /// paste of more than 500 code points in front of that word. Failure modes pinned here: the paste pushing the ending
    /// out or being cut inside an emoji; the count disagreeing with the field; Save or reopen losing the ending or the
    /// count; Cancel after an edit changing what Save kept. The caret is put before the word by a tap at the field's first
    /// character; a misplaced caret appends the paste and fails the ending check, never passes it. VoiceOver focus is left
    /// to the iPhone check.
    func testAtTheLargestTextAPasteBeforeTheEndingKeepsItThroughSaveReopenAndCancel() {
        let pasted = String(repeating: "Gol. ", count: 98) + "Kick" + "👍🏽" + " ve daha fazlası"
        // "SONEK" keeps 5 of the 500 code points: 495 are left, and the emoji would end at 496, so the paste stops before it.
        let expected = String(repeating: "Gol. ", count: 98) + "Kick" + "SONEK"
        UIPasteboard.general.string = pasted
        let app = launch(language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let describe = app.buttons["scene-describe-own"]
        reveal(describe, in: app)
        settle(describe)
        describe.tap()
        let sheet = element(app, "scene-editor-sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 5), "at the largest text an own prompt opens in its own sheet")
        let prompt = field(app)
        startTyping(prompt, in: app)
        prompt.typeText("SONEK")
        let start = prompt.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 6, dy: 24))
        start.tap()
        Thread.sleep(forTimeInterval: 0.8)
        start.tap()
        let paste = pasteItem(app)
        if !paste.waitForExistence(timeout: 3) { start.press(forDuration: 1.0) }
        XCTAssertTrue(paste.waitForExistence(timeout: 5), "the edit menu offers Paste")
        paste.tap()
        XCTAssertEqual(prompt.value as? String, expected, "the paste fills up to the limit in front of the ending, never half an emoji")
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("499"), "the count reads the field: \(count.label)")
        settle(prompt)
        assertReadable(prompt, in: app, save: "scene-editor-save", "after a paste before the ending")
        shot(app, "kri1812-paste-middle-largest")
        app.buttons["scene-editor-save"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Save closes the sheet")
        let own = app.buttons["scene-own-0"]
        XCTAssertTrue(own.waitForExistence(timeout: 5), "Save writes the prompt to the card")
        let edit = app.buttons["scene-own-0-edit"]
        reveal(edit, in: app)
        edit.tap()
        XCTAssertTrue(sheet.waitForExistence(timeout: 5), "the saved prompt opens in its sheet again")
        let reopened = field(app)
        XCTAssertTrue(reopened.waitForExistence(timeout: 5))
        XCTAssertEqual(reopened.value as? String, expected, "the reopened prompt keeps the paste and its ending")
        let reopenedCount = element(app, "scene-editor-count")
        XCTAssertTrue(reopenedCount.waitForExistence(timeout: 5))
        XCTAssertTrue(reopenedCount.label.hasPrefix("499"), "and its count: \(reopenedCount.label)")
        startTyping(reopened, in: app)
        reopened.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 5))
        XCTAssertEqual(reopened.value as? String, String(expected.dropLast(5)), "the edit takes the ending out")
        app.buttons["scene-editor-cancel"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Cancel closes the sheet")
        reveal(edit, in: app)
        edit.tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertEqual(field(app).value as? String, expected, "Cancel leaves the saved prompt with its ending")
    }

    func testAtTheLargestTextAMadeScenesPromptIsEditedInItsOwnSheet() {
        let app = launch(largestText: true)
        makeOneScene(app)
        change(app, "Edit prompt")
        let sheet = element(app, "scene-change-sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 8), "Edit prompt opens its own sheet")
        XCTAssertFalse(element(app, "scene-change-editor").exists, "and not inside the chat")
        let prompt = textInput(app, "scene-change-field")
        XCTAssertTrue(prompt.waitForExistence(timeout: 5))
        XCTAssertEqual(prompt.value as? String, "Eleven dots move from a 4-4-2 to a 4-3-3.", "the sheet opens on the scene's prompt")
        XCTAssertFalse(app.buttons["scene-change-save"].isEnabled, "nothing to save before an edit")
        startTyping(prompt, in: app)
        prompt.typeText(" More contrast.")
        settle(prompt)
        assertReadable(prompt, in: app, save: "scene-change-save", "a made scene's prompt")
        shot(app, "kri1812-change-largest")
        app.buttons["scene-change-save"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Save closes the sheet once the change is sent")
        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 40), "Save made one new version")
    }

    /// KRI-1812 with KRI-1729: Cancel in a made scene's prompt sheet at the largest text. Failure modes pinned here: Cancel
    /// sending the typed change anyway or starting a new version; the sheet staying open; the reopened sheet showing the
    /// typed words instead of the scene's own prompt, or offering to save them.
    func testAtTheLargestTextCancelInAMadeScenesPromptSheetSendsNothing() {
        let app = launch(largestText: true)
        makeOneScene(app)
        change(app, "Edit prompt")
        let sheet = element(app, "scene-change-sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 8), "Edit prompt opens its own sheet")
        let prompt = textInput(app, "scene-change-field")
        startTyping(prompt, in: app)
        prompt.typeText(" More contrast.")
        XCTAssertTrue(app.buttons["scene-change-save"].isEnabled, "the typed change could be saved")
        app.buttons["scene-change-cancel"].tap()
        XCTAssertTrue(waitUntilGone(sheet), "Cancel closes the sheet")
        XCTAssertFalse(element(app, "scene-change-0-making").waitForExistence(timeout: 3), "Cancel starts no new version")
        XCTAssertFalse(version(app, "[sent").waitForExistence(timeout: 5), "Cancel sends no change to the server")
        change(app, "Edit prompt")
        XCTAssertTrue(sheet.waitForExistence(timeout: 8), "Edit prompt opens the sheet again")
        let reopened = textInput(app, "scene-change-field")
        XCTAssertTrue(reopened.waitForExistence(timeout: 5))
        XCTAssertEqual(reopened.value as? String, "Eleven dots move from a 4-4-2 to a 4-3-3.",
                       "the reopened sheet shows the scene's own prompt")
        XCTAssertFalse(app.buttons["scene-change-save"].isEnabled, "with nothing to save")
    }

    /// KRI-1729 review: at the largest text size an idea's prompt still stops at 500, and Cancel leaves the idea as it was.
    /// Failure modes pinned here: the limit not applied when the field was focused by a tap (at the accessibility sizes it
    /// does not focus itself); the count missing or disagreeing with the field; the keyboard covering Cancel, or Cancel
    /// scrolled under the composer, so it exists but cannot be tapped; Cancel keeping the typed text in the idea's row,
    /// marking it edited or ticking it; the reopened editor showing the typed text instead of the idea's own words.
    /// Since KRI-1812 the prompt is edited in its own sheet at this size, so Cancel closes the sheet.
    func testAtTheLargestTextAnIdeaPromptStopsAtTheLimitAndCancelLeavesTheIdeaAsItWas() {
        let app = launch(["KRIA_CHAT_SCENE_IDEAS": "long"], language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let idea = app.buttons["scene-idea-0"]
        XCTAssertTrue(idea.waitForExistence(timeout: 5))
        let rowBefore = idea.label, pickedBefore = idea.isSelected

        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        let original = field(app).value as? String ?? ""
        XCTAssertFalse(original.isEmpty, "the editor opens on the idea's words")
        field(app).tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "a tap on the field brings the keyboard")
        field(app).typeText(String(repeating: " Gol.", count: 110))
        let typed = field(app).value as? String ?? ""
        XCTAssertNotEqual(typed, original, "the prompt can be changed")
        XCTAssertEqual(typed.unicodeScalars.count, 500, "the field stops at the server's limit")
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5), "the count shows near the limit")
        XCTAssertTrue(count.label.hasPrefix("500"), "the count reads the field: \(count.label)")
        shot(app, "kri1729-largest-limit")

        let cancel = app.buttons["scene-editor-cancel"]
        reveal(cancel, in: app)
        settle(cancel)
        XCTAssertTrue(cancel.isHittable, "Cancel can be reached above the keyboard and the composer")
        shot(app, "kri1729-largest-cancel")
        cancel.tap()

        XCTAssertTrue(waitUntilGone(field(app)), "Cancel closes the editor")
        XCTAssertTrue(idea.waitForExistence(timeout: 5), "Cancel brings the ideas back")
        XCTAssertEqual(idea.label, rowBefore, "Cancel keeps nothing: the row reads as before, not edited")
        XCTAssertEqual(idea.isSelected, pickedBefore, "Cancel does not tick or untick the idea")
        app.buttons["scene-idea-0-edit"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertEqual(field(app).value as? String, original, "the reopened editor shows the idea's own words")
        shot(app, "kri1729-largest-reopened")
    }

    // MARK: Pictures inside scenes (KRI-1738)

    func testTheCardSaysPicturesMayBeMadeBeforeTheConfirmAndItsPickAgreesToThem() {
        let app = launch(["KRIA_CHAT_SCENE_PICTURES": "2"])
        openIdeas(app)
        let notice = element(app, "scene-pictures-notice")
        XCTAssertTrue(notice.exists, "a set that offers pictures says so")
        XCTAssertTrue(notice.label.contains("may") && notice.label.contains("2") && notice.label.contains("$0.04"), notice.label)
        XCTAssertLessThan(notice.frame.maxY, app.buttons["scene-make"].frame.minY, "the notice sits before the confirm")
        app.buttons["scene-idea-0"].tap()
        reveal(notice, in: app)
        shot(app, "kri1738-notice")

        app.buttons["scene-make"].tap()
        XCTAssertTrue(titled(app, "The 4-3-3 switch [paid 1] [pictures yes]").waitForExistence(timeout: 40),
                      "the pick from the card that drew the notice agreed to pictures")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertTrue(waitForLabel(element(app, "scene-pictures-0"), contains: "2 generated pictures", timeout: 10))
        bringDown(element(app, "scene-row-0"), in: app)
        shot(app, "kri1738-made-with-pictures")
    }

    func testASetOfferingNoPicturesShowsNoNoticeAndItsPickSendsNoYes() {
        let app = launch(["KRIA_CHAT_SCENE_PICTURES": "0"])
        openIdeas(app)
        XCTAssertFalse(element(app, "scene-pictures-notice").exists, "max_pictures 0 shows nothing")
        app.buttons["scene-idea-0"].tap()
        app.buttons["scene-make"].tap()
        XCTAssertTrue(titled(app, "The 4-3-3 switch [paid 1] [pictures no]").waitForExistence(timeout: 40), "the pick sent no yes")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertFalse(element(app, "scene-pictures-0").exists, "a scene without pictures looks as it did")
        shot(app, "kri1738-no-pictures")
    }

    func testAMissingPictureSaysWhyAndTheSceneIsStillAdded() {
        let app = launch(["KRIA_CHAT_SCENE_PICTURES": "1", "KRIA_CHAT_SCENE_PICTURE_NOTE": "picture_failed"])
        openIdeas(app)
        XCTAssertTrue(element(app, "scene-pictures-notice").label.contains("a picture"), "one picture is singular")
        app.buttons["scene-idea-0"].tap()
        app.buttons["scene-idea-1"].tap()
        app.buttons["scene-make"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"), "a missing picture does not fail the scene")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-1"), contains: "Added"))
        let note = element(app, "scene-pictures-0")
        XCTAssertTrue(waitForLabel(note, contains: "couldn’t be made, so the scene plays without it", timeout: 10), note.label)
        XCTAssertFalse(note.label.contains("generated picture"), "no picture was made for it")
        XCTAssertTrue(waitForLabel(element(app, "scene-pictures-1"), contains: "1 generated picture", timeout: 10))
        XCTAssertTrue(app.buttons["scene-open-0"].exists && app.buttons["scene-undo-0"].exists, "the scene is in the video")
        bringDown(element(app, "scene-row-0"), in: app)
        shot(app, "kri1738-picture-missing")
    }

    func testWithoutTheCapabilityNoSceneCardIsDrawn() {
        let app = launch(["KRIA_CHAT_SCENE_SETS_CAPABILITY": "0"])
        makeVideo(app)
        XCTAssertFalse(element(app, "scene-ideas-card").waitForExistence(timeout: 8), "a server that does not offer scenes gets no card")
    }

    // MARK: Changing a made scene (KRI-1713)

    private func makeOneScene(_ app: XCUIApplication, language: String? = nil) {
        openIdeas(app, language: language)
        let idea = app.buttons["scene-idea-0"]
        bringDown(idea, in: app)
        settle(idea)
        idea.tap()
        let make = app.buttons["scene-make"]
        XCTAssertTrue(make.isEnabled)
        reveal(make, in: app)
        make.tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: localized("Added", language)), "the scene is made")
    }

    private func change(_ app: XCUIApplication, _ action: String, language: String? = nil) {
        let button = app.buttons["scene-change-0"]
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        reveal(button, in: app)
        XCTAssertTrue(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: button)],
                                     timeout: 20) == .completed, "the change menu opens")
        button.tap()
        let item = app.buttons[localized(action, language)]
        XCTAssertTrue(item.waitForExistence(timeout: 5), "the menu offers \(action)")
        item.tap()
    }

    /// The echoed title of the changed scene: `[v<version>] [sent <change ids recorded>]`.
    private func version(_ app: XCUIApplication, _ text: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }

    private func wordField(_ app: XCUIApplication, _ index: Int) -> XCUIElement { textInput(app, "scene-word-\(index)") }

    private func replace(_ field: XCUIElement, with text: String) {
        field.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.5)).tap()
        let current = (field.value as? String) ?? ""
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: current.count + 2))
        if !text.isEmpty { field.typeText(text) }
    }

    private func editScenePrompt(_ app: XCUIApplication) {
        change(app, "Edit prompt")
        let field = textInput(app, "scene-change-field")
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["scene-change-save"].isEnabled)
        field.tap()
        field.typeText(" More contrast.")
        app.buttons["scene-change-save"].tap()
    }

    func testEditPromptMakesANewVersionInTheSameCardAndUndoBringsTheEarlierSceneBack() {
        let app = launch()
        makeOneScene(app)
        let menu = app.buttons["scene-change-0"]
        reveal(menu, in: app)
        menu.tap()
        XCTAssertTrue(app.buttons["Edit prompt"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Try again"].exists)
        XCTAssertTrue(app.buttons["Edit words"].exists)
        shot(app, "kri1713-chat-menu")
        app.buttons["Edit prompt"].tap()

        let field = textInput(app, "scene-change-field")
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertTrue(element(app, "scene-change-editor").exists, "at the default text size the prompt is edited in the card")
        XCTAssertFalse(element(app, "scene-change-sheet").exists, "with no sheet (KRI-1812)")
        XCTAssertEqual(field.value as? String, "Eleven dots move from a 4-4-2 to a 4-3-3.", "the editor opens on the scene's prompt")
        field.typeText(" Big title: The switch that won it.")
        app.buttons["scene-change-save"].tap()
        XCTAssertTrue(element(app, "scene-change-0-making").waitForExistence(timeout: 10), "the card says a new version is being made")
        XCTAssertFalse(app.buttons["scene-change-0"].isEnabled, "no second change while one is made")
        XCTAssertFalse(app.buttons["scene-undo-0"].isEnabled, "Undo waits for the change")
        shot(app, "kri1713-change-making")

        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 40), "one change id made one new version")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "New version added"))
        XCTAssertTrue(app.buttons["scene-undo-0"].isEnabled)
        bringDown(element(app, "scene-row-0"), in: app)
        shot(app, "kri1713-change-ready")

        app.buttons["scene-undo-0"].tap()
        XCTAssertTrue(version(app, "[v1] [sent 1]").waitForExistence(timeout: 20), "Undo brought the earlier scene back")
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Added"))
        XCTAssertFalse(element(app, "scene-state-0").label.contains("Taken out"), "the scene stays in the video")
        shot(app, "kri1713-undo-change")
        app.buttons["scene-undo-0"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-state-0"), contains: "Taken out", timeout: 20),
                      "with no change left to take back, Undo takes the scene out")
    }

    func testTryAgainWhileAnotherChangeIsInFlightSaysSoAndThatChangeFinishesFirst() {
        let app = launch(["KRIA_CHAT_SCENE_CHANGE": "elsewhere"])
        makeOneScene(app)
        editScenePrompt(app)
        let note = element(app, "scene-change-0-failed")
        XCTAssertTrue(waitForLabel(note, contains: "already making a new version", timeout: 20), "the 409 names the change in flight")
        XCTAssertTrue(element(app, "scene-change-0-making").exists, "the change from the other device shows as being made")
        XCTAssertFalse(app.buttons["scene-change-0"].isEnabled, "the menu stays closed while it is made")
        shot(app, "kri1713-change-elsewhere")

        XCTAssertTrue(version(app, "[v2] [sent 0]").waitForExistence(timeout: 40), "the other change finished; this phone recorded none")
        XCTAssertTrue(waitForLabel(note, contains: "changed since you opened it"))
        editScenePrompt(app)
        XCTAssertTrue(version(app, "[v3] [sent 1]").waitForExistence(timeout: 40), "a new try once it landed is made once")
    }

    func testEditWordsShowsATurkishRefusalThenSavesWithOneLineRemoved() {
        let app = launch(language: "tr")
        makeOneScene(app, language: "tr")
        change(app, "Edit words", language: "tr")
        let title = wordField(app, 0)
        XCTAssertTrue(title.waitForExistence(timeout: 10), "the sheet lists the scene's words")
        XCTAssertEqual(title.value as? String, "The switch")

        replace(title, with: "Dörtlü savunmadan üçlüye")
        app.buttons["scene-words-save"].tap()
        XCTAssertTrue(waitForLabel(element(app, "scene-word-refusal-0"), contains: "yerine sığmıyor", timeout: 20),
                      "the reason shows at that word, in Turkish")
        XCTAssertEqual(wordField(app, 0).value as? String, "Dörtlü savunmadan üçlüye", "the word stays as typed, never cut")
        XCTAssertTrue(element(app, "scene-words-sheet").exists, "the sheet stays open")
        shot(app, "kri1713-words-refused-tr")

        replace(wordField(app, 0), with: "Dörtlü")
        XCTAssertFalse(element(app, "scene-word-refusal-0").exists, "editing the word clears its reason")
        replace(wordField(app, 1), with: "")
        app.buttons["scene-words-save"].tap()
        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 40))
        change(app, "Edit words", language: "tr")
        XCTAssertTrue(wordField(app, 0).waitForExistence(timeout: 10))
        XCTAssertEqual(wordField(app, 0).value as? String, "Dörtlü")
        XCTAssertEqual(wordField(app, 1).value as? String, "Front three")
        XCTAssertFalse(wordField(app, 2).exists)
    }

    func testWordsAnOlderSceneCannotEditSayWhyAndTryAgainStillWorks() {
        let app = launch(["KRIA_CHAT_SCENE_CHANGE": "outdated"])
        makeOneScene(app)
        change(app, "Edit words")
        XCTAssertTrue(waitForLabel(element(app, "scene-words-outdated"), contains: "older version of Kria", timeout: 20))
        XCTAssertFalse(app.buttons["scene-words-save"].isEnabled, "there is nothing to save")
        shot(app, "kri1713-words-outdated")
        app.buttons["scene-words-cancel"].tap()
        editScenePrompt(app)
        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 40), "Editing the prompt makes a new version")
    }

    func testAFailedChangeSaysWhyKeepsTheSceneAndAnotherCanStart() {
        let app = launch(["KRIA_CHAT_SCENE_CHANGE": "fail"])
        makeOneScene(app)
        editScenePrompt(app)
        XCTAssertTrue(waitForLabel(element(app, "scene-change-0-failed"), contains: "all the scenes you can today", timeout: 40),
                      "the failed change says why")
        XCTAssertTrue(element(app, "scene-state-0").label.contains("Added"), "the earlier scene stays")
        XCTAssertTrue(version(app, "[v1] [sent 1]").exists)
        shot(app, "kri1713-change-failed")
        // The editor reopens on the words the failed change tried (#2716), so they can be sent again without retyping.
        change(app, "Edit prompt")
        let field = textInput(app, "scene-change-field")
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        XCTAssertEqual(field.value as? String, "Eleven dots move from a 4-4-2 to a 4-3-3. More contrast.",
                       "the editor keeps the words the failed change tried")
        XCTAssertTrue(app.buttons["scene-change-save"].isEnabled, "the tried words can be sent again as they are")
        app.buttons["scene-change-save"].tap()
        XCTAssertTrue(version(app, "[v1] [sent 2]").waitForExistence(timeout: 40), "another change can start after a failed one")
    }

    func testRelaunchingMidChangeFinishesThatChangeWithoutSendingAnother() {
        let persist = UUID().uuidString
        let app = launch(["KRIA_CHAT_SCENE_CHANGE": "hold", "KRIA_GENERATED_MEDIA_PERSIST": persist])
        makeOneScene(app)
        editScenePrompt(app)
        XCTAssertTrue(element(app, "scene-change-0-making").waitForExistence(timeout: 10))
        XCTAssertTrue(version(app, "[v1] [sent 1]").waitForExistence(timeout: 20), "the change reached the server and is in flight")
        app.terminate()

        _ = launch(["KRIA_GENERATED_MEDIA_PERSIST": persist], relaunching: app)
        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 60), "the relaunch finished the change in flight and sent no other")
        shot(app, "kri1713-change-resumed")
    }

    /// The editor fixture's card `overlay-1` is a made scene of a stub-held set (`KRIA_EDITOR_SCENE_CARD`). This proves the
    /// editor's controls and their routes; the swapped file in the preview is proven in `NativeEditorSessionTests`.
    func testTheEditorChangesASelectedSceneCardThroughTheSameRoutes() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-all-lanes"]
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1", "KRIA_CHAT_SCENE_SETS": "1", "KRIA_CHAT_SCENE_ECHO": "1",
                                 "KRIA_EDITOR_SCENE_CARD": "overlay-1"]
        app.launch()
        XCTAssertTrue(element(app, "native-editor-preview").waitForExistence(timeout: 20))
        let card = element(app, "native-editor-timeline-media_overlay-overlay-1")
        XCTAssertTrue(card.waitForExistence(timeout: 5))
        card.tap()
        let section = element(app, "native-editor-scene-changes")
        XCTAssertTrue(section.waitForExistence(timeout: 10), "a selected card that is a made scene offers its changes")
        XCTAssertTrue(version(app, "The 4-3-3 switch").exists, "it names the scene")
        XCTAssertFalse(app.buttons["native-editor-scene-try-again"].exists)
        XCTAssertTrue(element(app, "native-editor-visual-display").exists)
        app.buttons["native-editor-scene-edit-words"].tap()
        XCTAssertTrue(app.buttons["scene-words-save"].waitForExistence(timeout: 5))
        let title = wordField(app, 0)
        XCTAssertTrue(title.waitForExistence(timeout: 10))
        XCTAssertEqual(title.value as? String, "The switch")
        shot(app, "kri1713-editor-inline-words")
        title.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        shot(app, "kri1713-editor-focused-word")
        replace(title, with: "The fin")
        XCTAssertFalse(version(app, "[v2] [sent 1]").waitForExistence(timeout: 3))
        XCTAssertEqual(title.value as? String, "The fin")
        title.typeText("ish")
        app.buttons["scene-words-save"].tap()
        XCTAssertTrue(version(app, "[v2] [sent 1]").waitForExistence(timeout: 40), "Save sends the completed draft once")
        let editPrompt = app.buttons["native-editor-scene-edit-prompt"]
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: editPrompt)], timeout: 10), .completed)
        editPrompt.tap()
        let prompt = textInput(app, "scene-change-field")
        XCTAssertTrue(prompt.waitForExistence(timeout: 10), "Edit prompt opens in the panel")
        XCTAssertFalse(app.buttons["scene-change-save"].isEnabled)
        prompt.tap()
        prompt.typeText(" Bigger title.")
        shot(app, "kri1713-editor-prompt")
        app.buttons["scene-change-save"].tap()
        XCTAssertTrue(version(app, "[v3] [sent 2]").waitForExistence(timeout: 40), "the edited prompt made the next version")

        app.buttons["native-editor-scene-edit-words"].tap()
        XCTAssertTrue(wordField(app, 0).waitForExistence(timeout: 10), "The editable words return after the prompt edit")
        shot(app, "kri1713-editor-words")
    }
}
