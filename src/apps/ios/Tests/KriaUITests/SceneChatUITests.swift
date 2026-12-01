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
/// that takes more than the server's 500 characters; a fifth scene picked; "Not now" making anything; a failed scene
/// that cannot be retried, or Retry paying for the others again; a relaunch mid-making that never finishes or pays
/// twice; Undo taking out more than the one scene; Turkish titles, a right-to-left quote or the largest text size
/// pushing the actions off the card.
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
        guard let language else { return key }
        let catalog = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Kria/Resources/Localizable.xcstrings")
        let strings = (try? JSONSerialization.jsonObject(with: Data(contentsOf: catalog)) as? [String: Any])?["strings"] as? [String: Any]
        let unit = ((strings?[key] as? [String: Any])?["localizations"] as? [String: Any])?[language] as? [String: Any]
        return (unit?["stringUnit"] as? [String: Any])?["value"] as? String ?? key
    }

    /// A new montage chat whose video the fixture server finishes; the server then offers its scene ideas.
    private func makeVideo(_ app: XCUIApplication, language: String? = nil) {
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
        create.tap()
        // At the largest text size the scene card pushes the ready card out of the lazy transcript, so either shows readiness.
        let openEditor = app.buttons[localized("Open editor", language)], make = app.buttons["scene-make"]
        let deadline = Date().addingTimeInterval(40)
        while !openEditor.exists, !make.waitForExistence(timeout: 2), Date() < deadline {}
        XCTAssertTrue(openEditor.exists || make.exists, "the video is ready")
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func field(_ app: XCUIApplication) -> XCUIElement {
        app.textViews["scene-editor-field"].exists ? app.textViews["scene-editor-field"] : app.textFields["scene-editor-field"]
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
    }

    /// Drags the transcript down until the element clears the floating header, so a screenshot shows it.
    private func bringDown(_ element: XCUIElement, in app: XCUIApplication) {
        let top: CGFloat = 180
        guard element.exists, element.frame.minY < top else { return }
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.35))
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: 0, dy: top - element.frame.minY + 20)))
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

    private func writeOwn(_ app: XCUIApplication, _ text: String) {
        app.buttons["scene-describe-own"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["scene-editor-save"].isEnabled, "a blank own prompt cannot be saved")
        field(app).typeText(text)
        app.buttons["scene-editor-save"].tap()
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

    func testNotNowMakesNothingAndTheOwnPromptStopsAtTheLimit() {
        let app = launch()
        openIdeas(app)
        app.buttons["scene-describe-own"].tap()
        XCTAssertTrue(field(app).waitForExistence(timeout: 5))
        field(app).typeText(String(repeating: "Goal. ", count: 87))
        let count = element(app, "scene-editor-count")
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertTrue(count.label.hasPrefix("500"), "the field stops at the server's limit: \(count.label)")
        XCTAssertEqual((field(app).value as? String)?.count, 500)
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

    func testTurkishLongTitlesARightToLeftQuoteAndTheLargestTextKeepTheActionsOnTheCard() {
        let app = launch(["KRIA_CHAT_SCENE_IDEAS": "long"], language: "tr", largestText: true)
        openIdeas(app, language: "tr")
        let make = app.buttons["scene-make"]
        let window = app.windows.firstMatch.frame
        XCTAssertEqual(make.label, localized("Make scenes", "tr"))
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

    func testWithoutTheCapabilityNoSceneCardIsDrawn() {
        let app = launch(["KRIA_CHAT_SCENE_SETS_CAPABILITY": "0"])
        makeVideo(app)
        XCTAssertFalse(element(app, "scene-ideas-card").waitForExistence(timeout: 8), "a server that does not offer scenes gets no card")
    }
}
