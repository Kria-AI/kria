import XCTest

/// KRI-1930, the phone test of 26 December (TestFlight 2273): Kria made an animated scene, placed it at 2.5 s and said "Added".
/// The Editor had not read that yet. Open on the scene's chat card then offered the scene as a new one to add: moving its
/// Start time took its picture away, and Add to video put a copy at another time. The Save sent the copy; the scene the
/// server had placed was in no video. The rule itself is tested in `PlacedCardTests`.
@MainActor
final class PlacedSceneOpenUITests: XCTestCase {
    private lazy var capture = FileManager.default.temporaryDirectory.appendingPathComponent("placed-scene-\(UUID().uuidString).jsonl")
    /// While this file exists, the app finds no connection for the chat's edit.
    private lazy var outage = capture.appendingPathExtension("offline")

    override func setUp() { continueAfterFailure = false }
    override func tearDown() { for file in [capture, outage] { try? FileManager.default.removeItem(at: file) } }

    /// The Editor opens with no connection for the chat's edit, so it opens without the scene. Kria says so, and never offers
    /// to add a scene that may be placed already. Once the connection is back, Open shows the placed scene.
    func testOpenShowsThePlacedSceneAndSaveKeepsItOnce() throws {
        try Data().write(to: outage)
        let app = launch()
        defer { app.terminate() }
        openTheScene(app)
        let message = app.staticTexts["native-editor-visual-error"], sheet = app.navigationBars["Animated scene"]
        let settled = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in message.exists || sheet.exists }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 60), .completed, "Open answers")
        keep(app, "What Open showed with no connection")
        XCTAssertFalse(sheet.exists, "a scene that may be in the video is not offered to add again")
        XCTAssertEqual(message.label, "Couldn’t open this visual. Try again.")

        try FileManager.default.removeItem(at: outage)
        app.buttons["native-editor-visuals-done"].tap() // the open panel covers the way back to the chat
        backToTheChat(app)
        openTheScene(app)
        assertThePlacedSceneIsSelected(app, "What Open showed")

        app.buttons["native-editor-visuals-done"].tap()
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        save.tap()
        let sent = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in !self.saves().isEmpty }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [sent], timeout: 30), .completed, "Save sends the edit")
        let cards = try XCTUnwrap(saves().last)
        XCTAssertEqual(cards.map { $0["id"] as? String }, ["placed-scene-card"], "Save sends the scene once, on the server's own card")
        XCTAssertEqual(cards.first?["start_s"] as? Double, 1.0, "where the server placed it")

        // Back to the chat and in again, now on the saved video.
        backToTheChat(app)
        openTheScene(app)
        assertThePlacedSceneIsSelected(app, "What Open showed after Save")
        XCTAssertEqual(saves().count, 1)
    }

    /// KRI-1932: the creator adds a title and taps Save before the Editor has read the chat's edit. The server refuses that Save,
    /// the Editor reads the edit and saves again: the video has the title and the scene. `UnreadChatEditSaveTests` has the rule.
    func testASaveBeforeTheSceneIsReadStillHasIt() throws {
        try Data().write(to: outage)
        let app = launch()
        defer { app.terminate() }
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 30), "the chat offers the Editor")
        open.tap()
        let text = app.buttons["native-editor-tool-text"]
        XCTAssertTrue(text.waitForExistence(timeout: 60), "the Editor opens without the scene")
        text.tap()
        let input = app.descendants(matching: .any)["native-editor-new-text-input"].firstMatch
        XCTAssertTrue(input.waitForExistence(timeout: 10))
        // On a slow Mac the panel was still coming up, and the tap meant for its field landed on Visuals in the bar below it.
        let above = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in input.frame.maxY <= text.frame.minY }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [above], timeout: 30), .completed, "the text panel is open: \(input.frame), \(text.frame)")
        input.tap()
        input.typeText("Leg day")
        app.buttons["native-editor-text-done"].tap()
        let done = app.buttons["native-editor-text-inspector-done"]
        if done.waitForExistence(timeout: 5) { done.tap() }
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 5))
        keep(app, "Before Save, without the scene")
        save.tap()

        let sent = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in self.bodies().count == 2 }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [sent], timeout: 60), .completed, "the refused Save is sent again: \(bodies().count)")
        let refused = try XCTUnwrap(bodies().first), saved = try XCTUnwrap(bodies().last)
        XCTAssertTrue((refused["media_overlays"] as? [[String: Any]] ?? []).isEmpty, "the first Save knew nothing of the scene")
        let cards = saved["media_overlays"] as? [[String: Any]] ?? []
        XCTAssertEqual(cards.map { $0["id"] as? String }, ["placed-scene-card"], "the scene is saved once")
        XCTAssertEqual(cards.first?["start_s"] as? Double, 1.0, "where the server placed it")
        let titles = (saved["text_elements"] as? [[String: Any]] ?? []).compactMap { $0["text"] as? String }
        XCTAssertTrue(titles.contains { $0.contains("Leg day") }, "with the creator's own title: \(titles)")

        XCTAssertTrue(app.buttons["native-editor-chat-tab"].waitForExistence(timeout: 30), "the Editor's Chat tab")
        keep(app, "After Save, with the scene")
        backToTheChat(app)
        openTheScene(app)
        assertThePlacedSceneIsSelected(app, "The scene after the project was opened again")
        XCTAssertEqual(bodies().count, 2)
    }

    /// Without the preparation behind the chat, the tap's own open is what reads the edit.
    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "4",
                                 "KRIA_EDITOR_FIXTURE": "1", "KRIA_EDITOR_WARM_DISABLED": "1", "KRIA_CHAT_SCENE_SETS": "1",
                                 "KRIA_CHAT_PLACED_SCENE": outage.path, "KRIA_CHAT_REQUEST_CAPTURE": capture.path]
        app.launch()
        return app
    }

    private func backToTheChat(_ app: XCUIApplication) {
        let chatTab = app.buttons["native-editor-chat-tab"]
        XCTAssertTrue(chatTab.waitForExistence(timeout: 30), "the Editor's Chat tab")
        chatTab.tap()
    }

    private func openTheScene(_ app: XCUIApplication) {
        let open = app.buttons["scene-open-0"]
        XCTAssertTrue(open.waitForExistence(timeout: 30), "the placed scene's card offers Open")
        for _ in 0..<6 where !open.isHittable { app.swipeUp(velocity: .slow) }
        open.tap()
    }

    /// Its panel says the scene is selected. The sheet that adds a scene never comes up.
    private func assertThePlacedSceneIsSelected(_ app: XCUIApplication, _ name: String) {
        let selected = app.buttons["visuals-reuse-at-time"], sheet = app.navigationBars["Animated scene"]
        let settled = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in selected.exists || sheet.exists }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 60), .completed, "Open answers")
        keep(app, name)
        XCTAssertFalse(sheet.exists, "a scene that is in the video is not offered to add again")
        XCTAssertTrue(selected.exists, "the placed scene is selected")
    }

    /// The `media_overlays` of each Save that left the app.
    private func saves() -> [[[String: Any]]] { bodies().map { $0["media_overlays"] as? [[String: Any]] ?? [] } }

    /// Each Save that left the app.
    private func bodies() -> [[String: Any]] {
        guard let text = try? String(contentsOf: capture, encoding: .utf8) else { return [] }
        return text.split(separator: "\n").compactMap { line in
            guard let row = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
                  (row["path"] as? String)?.hasSuffix("/editor-commit") == true else { return nil }
            return row["body"] as? [String: Any]
        }
    }

    private func keep(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
