import XCTest

@MainActor
final class CreationUITests: XCTestCase {
    func testEditorAIActivityCompletingLifecycleCapture() {
        captureEditorAIActivity(variant: "normal", reduceMotion: false)
    }

    func testEditorAIActivityCompletingReducedMotionCapture() {
        captureEditorAIActivity(variant: "reduced-motion", reduceMotion: true)
    }

    func testEditorAIActivityCompletingOpaqueCapture() {
        captureEditorAIActivity(variant: "opaque", reduceMotion: false, opaque: true)
    }

    /// The editor has no Improve button. Suggestions live only in the AI chat, so the AI control stays reachable while the
    /// preview prepares, and its chat sheet shows the same chips and fills the composer from them.
    func testTheEditorHasNoImproveButtonAndItsChatSheetOffersTheSuggestionChips() {
        let app = launchSuggestionCards("ready", nonce: "e" + UUID().uuidString.prefix(6), extra: ["KRIA_EDITOR_TIMELINE_DELAY_MS": "12000"])
        defer { app.terminate() }
        let cardsReady = app.buttons["suggestion-card-0"].waitForExistence(timeout: 30)
        XCTAssertTrue(cardsReady, "the chat has a real ready suggestion set before the editor opens")
        guard cardsReady else { return }
        let open = app.buttons["Open editor"]
        let canOpen = open.waitForExistence(timeout: 30)
        XCTAssertTrue(canOpen)
        guard canOpen else { return }
        open.tap()
        let activity = app.buttons["native-editor-conversation"]
        guard waitForEditorActivity("Preparing preview…", control: activity) else { return }
        XCTAssertFalse(app.buttons["native-editor-improve"].exists, "Improve is gone from the editor")
        XCTAssertTrue(app.windows.firstMatch.frame.contains(activity.frame))
        XCTAssertTrue(activity.isHittable)
        activity.tap()
        let conversation = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        XCTAssertTrue(conversation.waitForExistence(timeout: 10))
        let chip = visibleChip(2, in: app)
        guard let composer = editorConversationComposer(in: app) else { return }
        chip.tap()
        XCTAssertTrue(eventually(timeout: 5) { (composer.value as? String ?? "").contains("Cut the filler words") }, "a chip fills the sheet's composer")
        XCTAssertTrue(chip.isSelected)
    }

    private func captureEditorAIActivity(variant: String, reduceMotion: Bool, opaque: Bool = false) {
        let app = launchEditorAIActivityFixture(reduceMotion: reduceMotion, opaque: opaque, completingFollowup: true)
        defer { app.terminate() }
        let control = app.buttons["native-editor-conversation"]
        guard waitForEditorIdle(control: control) else { return }
        XCTAssertTrue((control.value as? String ?? "").isEmpty)
        attach(app, "KRI-1230 \(variant) idle")
        sendFromEditorConversation("Review the title while I keep editing", app: app)
        waitForEditorActivity("Sending your message…", control: control)
        attach(app, "KRI-1230 \(variant) sending")
        waitForEditorActivity("Kria is working…", control: control)
        attach(app, "KRI-1230 \(variant) working")
        let settled = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND (value == nil OR value == %@)", ""), object: control)
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 45), .completed)
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview"].firstMatch.exists)
        XCTAssertTrue(app.buttons["native-editor-play-pause"].isEnabled)
        XCTAssertFalse(app.staticTexts["native-editor-previous-preview-status"].exists)
        attach(app, "KRI-1230 \(variant) settled")
    }

    func testEditorAIActivityUsesTheLiveRequestAcrossRepeatedPromptsAndBackgrounding() {
        let app = launchEditorAIActivityFixture(reduceMotion: true, completingFollowup: true)
        defer { app.terminate() }
        let control = app.buttons["native-editor-conversation"]
        guard waitForEditorIdle(control: control) else { return }
        for index in 1...2 {
            guard sendFromEditorConversation("Make the title clearer \(index)", app: app) else { return }
            guard waitForEditorActivity("Sending your message…", control: control) else { return }
            XCTAssertTrue(app.buttons["native-editor-play-pause"].isEnabled)
            if index == 1 {
                attach(app, "Editor AI activity - reduced motion")
                XCUIDevice.shared.press(.home)
                app.activate()
                let returned = control.waitForExistence(timeout: 5)
                XCTAssertTrue(returned)
                guard returned else { return }
            }
            let settled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", ""), object: control)
            let result = XCTWaiter.wait(for: [settled], timeout: 40)
            XCTAssertEqual(result, .completed)
            guard result == .completed else { return }
            XCTAssertTrue(control.isHittable)
            XCTAssertTrue(app.buttons["native-editor-play-pause"].isEnabled)
        }
        // The active control keeps the same action after the work ends.
        control.tap()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch.waitForExistence(timeout: 5))
    }

    func testChangedEditorPreviewRetainsOldPictureAndBlocksExportThenSupportsManualUndo() {
        let app = launchEditorAIActivityFixture(reduceMotion: true, completingFollowup: true, changedHandoff: true)
        defer { app.terminate() }
        let control = app.buttons["native-editor-conversation"]
        guard waitForEditorIdle(control: control) else { return }
        let playback = app.buttons["native-editor-play-pause"]
        if playback.label == "Pause preview" { playback.tap() }
        XCTAssertEqual(playback.label, "Play preview")
        let preview = app.descendants(matching: .any)["native-editor-preview"].firstMatch
        let initialPreviewFrame = preview.frame
        let oldTitle = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: OLD LISBON TITLE")).firstMatch
        XCTAssertTrue(oldTitle.waitForExistence(timeout: 5))
        attach(app, "Handoff paused - old native title")
        guard sendFromEditorConversation("Change the title to NEW LISBON TITLE", app: app) else { return }
        let notice = app.staticTexts["native-editor-previous-preview-status"]
        let retained = notice.waitForExistence(timeout: 45)
        XCTAssertTrue(retained)
        guard retained else { return }
        XCTAssertEqual(notice.label, "Updating preview — showing the previous version.")
        XCTAssertEqual(preview.frame.width, initialPreviewFrame.width, accuracy: 1)
        XCTAssertEqual(preview.frame.height, initialPreviewFrame.height, accuracy: 1)
        XCTAssertTrue(preview.frame.contains(notice.frame), "The previous-version notice must remain inside its preview")
        XCTAssertFalse(notice.frame.intersects(control.frame), "The activity control must not obscure the previous-version notice")
        XCTAssertFalse(oldTitle.exists, "Previous-picture canvas objects must not remain accessible")
        let newTitle = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: NEW LISBON TITLE")).firstMatch
        XCTAssertFalse(newTitle.exists, "The new document must not expose hit targets over the previous picture")
        preview.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.4)).tap()
        XCTAssertFalse(app.scrollViews["native-editor-text-inspector-scroll"].exists,
                       "Tapping the retained title must not open an inspector for the new document")
        attach(app, "Handoff paused - retained OLD title inspect pixels")
        app.buttons["native-editor-export"].tap()
        let reason = app.buttons["The preview shows the previous version. Check the preview update before exporting."]
        XCTAssertTrue(reason.waitForExistence(timeout: 2))
        XCTAssertFalse(reason.isEnabled)
        XCTAssertFalse(app.buttons["Save to Photos"].exists)
        XCTAssertFalse(app.buttons["Share"].exists)
        // Dismiss the menu without selecting an export destination.
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.05, dy: 0.5)).tap()
        let finished = notice.waitForNonExistence(timeout: 30)
        XCTAssertTrue(finished)
        guard finished else { return }
        XCTAssertTrue(newTitle.waitForExistence(timeout: 5))
        XCTAssertTrue(newTitle.isHittable, "The admitted current title exposes its canvas interaction again")
        XCTAssertFalse(oldTitle.exists)
        XCTAssertEqual(playback.label, "Play preview", "Paused intent survives authoritative replacement")
        XCTAssertTrue(app.descendants(matching: .any)["Video preview"].firstMatch.exists)
        func waitForCurrentNativePreview() -> Bool {
            // Source admission is independent of the still-pending encoded render.
            let current = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
                !notice.exists && newTitle.exists
                    && app.descendants(matching: .any)["Video preview"].firstMatch.exists
                    && (control.value as? String) != "Preparing preview…"
            }, object: control)
            let result = XCTWaiter.wait(for: [current], timeout: 30)
            XCTAssertEqual(result, .completed)
            return result == .completed
        }
        guard waitForCurrentNativePreview() else { return }
        attach(app, "Handoff paused - current NEW title inspect pixels")

        // Use the normal manual authoring and Undo path after admission.
        app.buttons["native-editor-tool-text"].tap()
        let input = app.descendants(matching: .any)["native-editor-new-text-input"].firstMatch
        let hasInput = input.waitForExistence(timeout: 3)
        XCTAssertTrue(hasInput)
        guard hasInput else { return }
        input.tap(); input.typeText("MANUAL NOTE")
        let typed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "MANUAL NOTE"), object: input)
        let typedResult = XCTWaiter.wait(for: [typed], timeout: 10)
        XCTAssertEqual(typedResult, .completed)
        guard typedResult == .completed else { return }
        app.buttons["native-editor-text-done"].tap()
        let done = app.buttons["native-editor-text-inspector-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 3))
        done.tap()
        let manual = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: MANUAL NOTE")).firstMatch
        XCTAssertTrue(manual.waitForExistence(timeout: 5))
        let deselects = app.buttons.matching(NSPredicate(format: "label == %@", "Deselect"))
        XCTAssertTrue(deselects.firstMatch.waitForExistence(timeout: 5))
        guard let deselect = deselects.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("The manual text selection must offer a reachable Deselect action")
            return
        }
        deselect.tap()
        guard waitForCurrentNativePreview() else { return }
        attach(app, "Handoff - manual note inspect pixels")
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.isEnabled)
        undo.tap()
        XCTAssertTrue(manual.waitForNonExistence(timeout: 5))
        XCTAssertTrue(newTitle.exists)
        guard waitForCurrentNativePreview() else { return }
        attach(app, "Handoff - Undo restores NEW title inspect pixels")
    }

    /// KRI-1625: "Discard changes" in an editor opened from the chat leaves the saved edit behind, not the unsaved one.
    /// The chat owns the editor session, so a discard that only leaves would hand the edit to the next message: saved
    /// by the send, or posted as the turn's editor state.
    func testDiscardingChangesInAChatOpenedEditorKeepsThemOutOfTheNextMessage() {
        assertADiscardedEditNeverLeavesThePhone(editorStateTurns: false)
    }

    func testDiscardingChangesInAChatOpenedEditorKeepsThemOutOfTheNextEditorStateTurn() {
        assertADiscardedEditNeverLeavesThePhone(editorStateTurns: true)
    }

    private func assertADiscardedEditNeverLeavesThePhone(editorStateTurns: Bool) {
        let capture = FileManager.default.temporaryDirectory.appendingPathComponent("kri1625-requests-\(UUID().uuidString).jsonl")
        defer { try? FileManager.default.removeItem(at: capture) }
        var environment = ["KRIA_CHAT_REQUEST_CAPTURE": capture.path, "KRIA_CHAT_SEND_DELAY": "0"]
        if editorStateTurns { environment["KRIA_CHAT_EDITOR_STATE_TURNS"] = "1" }
        let app = launchEditorAIActivityFixture(reduceMotion: true, extraEnvironment: environment)
        defer { app.terminate() }
        let control = app.buttons["native-editor-conversation"]
        guard waitForEditorIdle(control: control) else { return }
        let note = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: DISCARDED NOTE")).firstMatch
        guard addTextInEditor("DISCARDED NOTE", app: app), note.waitForExistence(timeout: 5) else {
            XCTFail("the edit to discard must be on the canvas first")
            return
        }
        XCTAssertTrue(app.buttons["native-editor-undo"].isEnabled)

        let discard = app.buttons["Discard changes"]
        for _ in 0..<3 where !discard.exists {
            app.buttons["native-editor-back"].tap()
            _ = discard.waitForExistence(timeout: 3)
        }
        guard discard.exists else { return XCTFail("leaving with an unsaved edit asks what to do with it") }
        discard.tap()

        let reopen = app.buttons["Open editor"]
        guard reopen.waitForExistence(timeout: 15) else { return XCTFail("Discard changes leaves the editor") }
        reopen.tap()
        guard waitForEditorIdle(control: control) else { return }
        XCTAssertFalse(note.exists, "the reopened editor shows the saved edit, not the discarded text")
        XCTAssertFalse(app.buttons["native-editor-undo"].isEnabled, "nothing is left to undo after a discard")
        app.buttons["native-editor-back"].tap()
        // A clean editor leaves at once; only a run that kept the edit asks again.
        if discard.waitForExistence(timeout: 2) { discard.tap() }
        guard control.waitForNonExistence(timeout: 15) else { return XCTFail("the editor closes") }

        let composer = app.textFields["Message Kria"]
        guard composer.waitForExistence(timeout: 10) else { return XCTFail("the chat is back") }
        composer.tap()
        composer.typeText("Make the title bigger")
        app.buttons["chat-send-message"].tap()
        let sent = eventually(timeout: 20) { self.requests(capture).contains { $0.hasSuffix("/turns") || $0.hasSuffix("/messages") } }
        XCTAssertTrue(sent, "the message goes out")
        XCTAssertFalse(requests(capture).contains { $0.hasSuffix("/editor-commit") }, "a discarded edit is never saved by the send")
        let text = (try? String(contentsOf: capture, encoding: .utf8)) ?? ""
        XCTAssertFalse(text.contains("DISCARDED NOTE"), "a discarded edit is never sent as the editor's state")
    }

    /// The routes of the editor-commit and chat-turn POSTs the app sent, oldest first.
    private func requests(_ capture: URL) -> [String] {
        guard let text = try? String(contentsOf: capture, encoding: .utf8) else { return [] }
        return text.split(separator: "\n").compactMap {
            (try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any])?["path"] as? String
        }
    }

    private func addTextInEditor(_ content: String, app: XCUIApplication) -> Bool {
        app.buttons["native-editor-tool-text"].tap()
        let input = app.descendants(matching: .any)["native-editor-new-text-input"].firstMatch
        guard input.waitForExistence(timeout: 3) else { return false }
        input.tap(); input.typeText(content)
        app.buttons["native-editor-text-done"].tap()
        let done = app.buttons["native-editor-text-inspector-done"]
        guard done.waitForExistence(timeout: 3) else { return false }
        done.tap()
        return true
    }

    func testEditorAIActivityStopsOnRejectedPromptAndKeepsTheDraft() {
        let app = launchEditorAIActivityFixture(reduceMotion: true, rejects: true)
        let message = "Keep this rejected editor instruction"
        guard waitForEditorIdle(control: app.buttons["native-editor-conversation"]) else { app.terminate(); return }
        sendFromEditorConversation(message, app: app)
        let control = app.buttons["native-editor-conversation"]
        waitForEditorActivity("Sending your message…", control: control)
        let settled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", ""), object: control)
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 40), .completed)
        control.tap()
        guard let composer = editorConversationComposer(in: app) else { return }
        XCTAssertEqual(composer.value as? String, message)
        app.terminate()
    }

    func testEditorAIHaloWorkingAndOpaqueAccessibilitySurfaces() {
        for opaque in [false, true] {
            let app = launchEditorAIActivityFixture(reduceMotion: false, opaque: opaque, holdsTurn: true)
            guard waitForEditorIdle(control: app.buttons["native-editor-conversation"]) else { app.terminate(); return }
            sendFromEditorConversation("Review the title while I keep editing", app: app)
            let control = app.buttons["native-editor-conversation"]
            waitForEditorActivity("Kria is working…", control: control)
            XCTAssertTrue(app.buttons["native-editor-play-pause"].isEnabled)
            attach(app, opaque ? "Editor AI activity - reduce transparency" : "Editor AI activity - soft moving glass edge")
            control.tap()
            // While a turn is held the sheet container exposes no identifier of its own; its composer does.
            XCTAssertTrue(app.buttons["chat-send-message"].waitForExistence(timeout: 5), "tapping the working control opens the conversation")
            app.terminate()
        }
    }

    private func launchEditorAIActivityFixture(reduceMotion: Bool, opaque: Bool = false,
                                               rejects: Bool = false, holdsTurn: Bool = false,
                                               completingFollowup: Bool = false, changedHandoff: Bool = false,
                                               extraEnvironment: [String: String] = [:]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "KRIA_CHAT_SEND_DELAY": "15",
            "UI_TEST_REDUCE_MOTION": reduceMotion ? "1" : "0",
            "UI_TEST_REDUCE_TRANSPARENCY": opaque ? "1" : "0",
        ]
        if changedHandoff { app.launchEnvironment["KRIA_EDITOR_CHANGED_HANDOFF"] = "1" }
        app.launchEnvironment.merge(extraEnvironment) { _, new in new }
        if rejects { app.launchEnvironment["KRIA_CHAT_SEND_FAILURE"] = "reject" }
        if holdsTurn || completingFollowup {
            app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS_FOLLOWUP"] = "1"
            app.launchEnvironment["KRIA_CHAT_THOUGHTS"] = holdsTurn ? "hold" : "1"
        }
        app.launch()
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 30))
        open.tap()
        XCTAssertTrue(app.buttons["native-editor-conversation"].waitForExistence(timeout: 15))
        return app
    }

    @discardableResult private func sendFromEditorConversation(_ text: String, app: XCUIApplication) -> Bool {
        app.buttons["native-editor-conversation"].tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        let appeared = sheet.waitForExistence(timeout: 5)
        XCTAssertTrue(appeared)
        guard appeared else { return false }
        guard let composer = editorConversationComposer(in: app) else { return false }
        composer.tap()
        composer.typeText(text)
        let sends = app.buttons.matching(NSPredicate(format: "label == %@", "Send message"))
        guard let send = sends.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("The editor conversation must show a reachable Send message button")
            return false
        }
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: send)
        let enabledResult = XCTWaiter.wait(for: [enabled], timeout: 5)
        XCTAssertEqual(enabledResult, .completed)
        guard enabledResult == .completed else { return false }
        send.tap()
        // The creator dismisses the sheet themselves while the POST is still in flight.
        let grabber = app.buttons["Sheet Grabber"]
        let hasGrabber = grabber.waitForExistence(timeout: 5)
        XCTAssertTrue(hasGrabber)
        guard hasGrabber else { return false }
        let handle = grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        handle.press(forDuration: 0.1, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.95)))
        let dismissed = sheet.waitForNonExistence(timeout: 5)
        XCTAssertTrue(dismissed)
        return dismissed
    }

    private func editorConversationComposer(in app: XCUIApplication) -> XCUIElement? {
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        XCTAssertTrue(fields.firstMatch.waitForExistence(timeout: 5))
        guard let composer = fields.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("The editor conversation must show a reachable Message Kria composer")
            return nil
        }
        return composer
    }

    private func waitForEditorIdle(control: XCUIElement) -> Bool {
        let idle = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND (value == nil OR value == %@)", ""), object: control)
        let result = XCTWaiter.wait(for: [idle], timeout: 45)
        XCTAssertEqual(result, .completed,
                       "Initial preview preparation must actually finish before this fixture is idle")
        return result == .completed
    }

    @discardableResult private func waitForEditorActivity(_ title: String, control: XCUIElement) -> Bool {
        let active = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", title), object: control)
        let result = XCTWaiter.wait(for: [active], timeout: 30)
        XCTAssertEqual(result, .completed)
        return result == .completed
    }

    func testFinishedEditLearningChatAcceptAndDismiss() {
        for action in ["accept", "dismiss"] {
            let app = launchConfirmationFixture(["KRIA_CHAT_FINISHED_LEARNING": "1"])
            let confirm = app.buttons["Create this video"]
            XCTAssertTrue(confirm.waitForExistence(timeout: 10))
            confirm.tap()
            XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
            let count = app.staticTexts["Based on 3 finished videos"]
            XCTAssertTrue(count.waitForExistence(timeout: 5))
            let decision = app.buttons["text-learning-\(action)-learning-position"]
            scrollIntoView(decision, in: app)
            assertTouchTarget(decision.frame.height)
            XCTAssertLessThan(decision.frame.maxY, app.textFields["Message Kria"].frame.minY)
            let screenshot = XCTAttachment(screenshot: app.screenshot())
            screenshot.name = "Finished-edit chat suggestion before \(action)"
            screenshot.lifetime = .keepAlways
            add(screenshot)
            decision.tap()
            let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: count)
            XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 5), .completed)
            XCTAssertTrue(app.buttons["Open editor"].exists)
            app.terminate()
        }
    }

    /// The editor's Kria sheet shows the same chat, so its ready card offers "Open editor" while the
    /// editor is already open underneath. Tapping it must close the sheet and leave the creator in the
    /// editor, not do nothing.
    func testOpenEditorInsideTheEditorsKriaSheetReturnsToTheEditor() {
        // The perf fixture's seeded chats end on a finished render the editor can really open.
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1",
        ]
        app.launch()
        let chatOpenEditor = app.buttons["Open editor"]
        XCTAssertTrue(chatOpenEditor.waitForExistence(timeout: 30))
        chatOpenEditor.tap()

        let kria = app.buttons["native-editor-conversation"]
        XCTAssertTrue(kria.waitForExistence(timeout: 15), "the editor opened from the chat's ready card")
        kria.tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        XCTAssertTrue(sheet.waitForExistence(timeout: 5))
        let sheetOpenEditor = sheet.buttons["Open editor"]
        XCTAssertTrue(sheetOpenEditor.waitForExistence(timeout: 10), "the sheet's ready card offers Open editor")
        XCTAssertTrue(sheetOpenEditor.isHittable)
        sheetOpenEditor.tap()

        let closed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: sheet)
        XCTAssertEqual(XCTWaiter.wait(for: [closed], timeout: 5), .completed, "Open editor closes the Kria sheet")
        XCTAssertTrue(kria.waitForExistence(timeout: 3))
        XCTAssertTrue(kria.isHittable, "the creator is back in the editor")
        app.terminate()
    }

    /// KRI-986, real-device condition: the creator's chat composer is focused (keyboard up) inside the
    /// editor's Kria sheet when they tap "Open editor". The tap must still close the sheet.
    func testOpenEditorInsideTheEditorsKriaSheetWithKeyboardOpenReturnsToTheEditor() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1",
        ]
        app.launch()
        let chatOpenEditor = app.buttons["Open editor"]
        XCTAssertTrue(chatOpenEditor.waitForExistence(timeout: 30))
        chatOpenEditor.tap()

        let kria = app.buttons["native-editor-conversation"]
        XCTAssertTrue(kria.waitForExistence(timeout: 15), "the editor opened from the chat's ready card")
        kria.tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        XCTAssertTrue(sheet.waitForExistence(timeout: 5))
        let sheetOpenEditor = sheet.buttons["Open editor"]
        XCTAssertTrue(sheetOpenEditor.waitForExistence(timeout: 10), "the sheet's ready card offers Open editor")

        // Focus the composer so the keyboard is up, as on a real device.
        // The chat underneath the editor has its own (covered, unhittable) composer; take the live one.
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        _ = fields.firstMatch.waitForExistence(timeout: 5)
        let composer = fields.allElementsBoundByIndex.first(where: { $0.isHittable }) ?? fields.firstMatch
        XCTAssertTrue(composer.exists, "the sheet shows the chat composer")
        composer.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "tapping the composer opens the keyboard")

        // The keyboard shrinks the visible conversation; bring the button above it if it slid underneath.
        var swipes = 0
        while !sheetOpenEditor.isHittable && swipes < 4 {
            sheet.swipeUp()
            swipes += 1
        }
        XCTAssertTrue(sheetOpenEditor.isHittable, "Open editor is reachable with the keyboard open")
        let beforeTap = XCTAttachment(screenshot: app.screenshot())
        beforeTap.name = "Kria sheet with keyboard open, before tapping Open editor (swipes: \(swipes))"
        beforeTap.lifetime = .keepAlways
        add(beforeTap)
        XCTAssertTrue(app.keyboards.firstMatch.exists, "the keyboard is still open when Open editor is tapped")
        sheetOpenEditor.tap()

        let closed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: sheet)
        XCTAssertEqual(XCTWaiter.wait(for: [closed], timeout: 5), .completed, "Open editor closes the Kria sheet with the keyboard open")
        XCTAssertTrue(kria.waitForExistence(timeout: 3))
        XCTAssertTrue(kria.isHittable, "the creator is back in the editor")
        app.terminate()
    }

    func testChatBubblesPreserveShapeAndWrappingAtAccessibilityTextSize() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat-bubbles"]
        app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = "accessibility5"
        app.launch()

        let shortBubble = app.descendants(matching: .any)["chat-message-short"].firstMatch
        let longBubble = app.descendants(matching: .any)["chat-message-long"].firstMatch
        XCTAssertTrue(shortBubble.waitForExistence(timeout: 8))
        XCTAssertTrue(longBubble.waitForExistence(timeout: 3))

        let viewport = app.windows.firstMatch.frame
        XCTAssertGreaterThan(longBubble.frame.height, shortBubble.frame.height)
        XCTAssertGreaterThanOrEqual(shortBubble.frame.minX, viewport.minX + 54)
        XCTAssertGreaterThanOrEqual(longBubble.frame.minX, viewport.minX + 54)
        XCTAssertLessThanOrEqual(shortBubble.frame.maxX, viewport.maxX - 12)
        XCTAssertLessThanOrEqual(longBubble.frame.maxX, viewport.maxX - 12)
        XCTAssertEqual(shortBubble.frame.maxX, longBubble.frame.maxX, accuracy: 1)
        XCTAssertTrue(shortBubble.label.contains("Montage works."))
        XCTAssertTrue(longBubble.label.contains("ends on the wide sunset shot."))
    }

    /// KRI-120: chat text is plain SwiftUI `Text`, which can't be selected, so a
    /// long press on a prompt or a Kria reply offers Copy of the exact text.
    func testLongPressCopiesPromptsAndRepliesWithoutBlockingOptionTaps() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat-bubbles"]
        app.launch()

        let prompt = app.descendants(matching: .any)["chat-message-long"].firstMatch
        XCTAssertTrue(prompt.waitForExistence(timeout: 8))
        copy(
            prompt,
            expecting: "Make this a warm, energetic montage that starts with the arrival, keeps the candid reactions, and ends on the wide sunset shot.",
            in: app
        )
        copy(
            app.descendants(matching: .any)["chat-message-pending"].firstMatch,
            expecting: "Keep the laughter at the table.",
            in: app
        )
        let reply = app.staticTexts
            .matching(NSPredicate(format: "label == %@", "Kria: Should the edit end on the sunset or the arrival?")).firstMatch
        copy(reply, expecting: "Should the edit end on the sunset or the arrival?", in: app)

        // Tap the chip's blank trailing side, not its text: after a copy, the
        // whole outlined chip must still select.
        let option = app.buttons["End on the arrival"]
        XCTAssertTrue(option.isHittable)
        option.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)).tap()
        let selected = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "label == %@", "Selected: End on the arrival"),
            object: app.staticTexts["chat-bubbles-selected-option"]
        )
        XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 3), .completed)
    }

    /// Dragging a text-selection handle sideways moves the handle. The projects drawer's own drag used to claim it.
    func testDraggingASelectionHandleInTheComposerDoesNotOpenTheDrawer() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        let composer = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        composer.tap()
        composer.typeText("alpha beta gamma delta epsilon zeta")
        composer.press(forDuration: 1.2)
        let selectAll = app.menuItems["Select All"]
        XCTAssertTrue(selectAll.waitForExistence(timeout: 5), "Long press offers Select All")
        selectAll.tap()
        let before = XCTAttachment(screenshot: app.screenshot()); before.name = "Selected all"; before.lifetime = .keepAlways; add(before)
        let box = composer.frame
        // The start handle's knob sits above the first character of the selection.
        let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: box.minX + 2, dy: box.minY - 6))
        let end = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: box.minX + 150, dy: box.minY - 6))
        start.press(forDuration: 0.3, thenDragTo: end)
        let after = XCTAttachment(screenshot: app.screenshot()); after.name = "After handle drag"; after.lifetime = .keepAlways; add(after)
        XCTAssertFalse(app.buttons["drawer-new-chat"].waitForExistence(timeout: 1.5), "Dragging a selection handle must not open the drawer")
    }

    func testDraggingComposerCaretToBeginningInsertsTextThere() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        composer.tap()
        let prompt = "alpha beta gamma delta"
        composer.typeText(prompt)
        XCTAssertEqual(composer.value as? String, prompt)

        let lineStart = composer.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5))
        let lineEnd = lineStart.withOffset(CGVector(dx: 171, dy: 0))
        let drags: [(hold: TimeInterval, speed: XCUIGestureVelocity, overshoot: CGFloat, wait: TimeInterval)] = [
            (0.4, .slow, 0, 0.2),
            (0.6, .slow, 12, 0.8),
            // Past the start, not to it: a fast drag moves about one "al" per touch update and the last one can get lost,
            // in a plain text field too (KRI-1909).
            (0.15, .fast, 14, 0.2),
            (0.25, .slow, 4, 0.6),
        ]
        for drag in drags {
            lineEnd.tap()
            composer.typeText("X")
            XCTAssertEqual(composer.value as? String, prompt + "X", "Start the drag at the end of the prompt")
            composer.typeText(XCUIKeyboardKey.delete.rawValue)
            let end = lineStart.withOffset(CGVector(dx: -drag.overshoot, dy: 0))
            lineEnd.press(forDuration: drag.hold, thenDragTo: end, withVelocity: drag.speed, thenHoldForDuration: drag.wait)
            composer.typeText("X")
            XCTAssertEqual(composer.value as? String, "X" + prompt, "Drag with hold \(drag.hold), overshoot \(drag.overshoot)")
            composer.typeText(XCUIKeyboardKey.delete.rawValue)
            XCTAssertEqual(composer.value as? String, prompt)
        }
    }

    func testLaunchEntersChatFirstWorkspace() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        // Exercise creation on every run, even when a prior project restores.
        createFreshChat(in: app)
        let prompt = app.staticTexts["What are we making?"]
        XCTAssertTrue(prompt.waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.textFields["Message Kria"].waitForExistence(timeout: 3))
        // + is always there. Before a video format is chosen it opens the tray with Upload greyed out
        // and says why, instead of opening Add media.
        let plus = app.buttons["Attach footage"]
        XCTAssertTrue(plus.exists)
        XCTAssertTrue(plus.isEnabled)
        plus.tap()
        let reason = app.staticTexts["attach-tray-reason"]
        XCTAssertTrue(reason.waitForExistence(timeout: 5))
        XCTAssertEqual(reason.label, "Choose a video format first.")
        XCTAssertFalse(app.buttons["attach-record"].exists)
        XCTAssertFalse(app.buttons["attach-upload"].isEnabled)
        app.buttons["attach-upload"].tap()
        XCTAssertFalse(app.buttons["upload-source-photos"].exists, "a greyed-out Upload does not open the sources")
        XCTAssertFalse(app.buttons["source-upload"].exists, "no Add media sheet opens before a format is chosen")
        app.buttons["chat-attach"].tap()
        XCTAssertTrue(reason.waitForNonExistence(timeout: 5), "the x closes the tray")
        XCTAssertTrue(app.staticTexts["Montage"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.staticTexts["Voiceover"].exists)

        let toggle = app.buttons["workspace-menu-toggle"]
        let carousel = app.scrollViews["format-carousel"]
        XCTAssertTrue(carousel.waitForExistence(timeout: 3))
        XCTAssertEqual(app.buttons["format-montage"].frame.minX, prompt.frame.minX, accuracy: 2)
        carousel.swipeLeft()
        carousel.swipeRight()
        XCTAssertEqual(toggle.label, "Open projects", "Format-card swipes must not open the drawer")
        let closedMenuX = toggle.frame.minX
        let viewport = app.windows.firstMatch.frame
        XCTAssertFalse(app.staticTexts["workspace-project-title"].exists, "An untitled chat shows no title in the header")
        XCTAssertFalse(app.buttons["header-new-chat"].exists)
        toggle.tap()
        XCTAssertTrue(app.staticTexts["Recent chats"].waitForExistence(timeout: 2))
        XCTAssertEqual(toggle.label, "Close projects")
        XCTAssertTrue(toggle.isHittable)
        XCTAssertGreaterThan(toggle.frame.minX, closedMenuX + 200)
        XCTAssertLessThanOrEqual(toggle.frame.maxX, viewport.maxX)
        XCTAssertEqual(app.buttons.matching(identifier: "Close projects").count, 1)
        toggle.tap()
        XCTAssertTrue(eventually { toggle.label == "Open projects" }, "Toggle still reads \(toggle.label)")
        XCTAssertTrue(eventually { abs(toggle.frame.minX - closedMenuX) <= 2 }, "Toggle stayed at x=\(toggle.frame.minX)")
        let swipeY = carousel.frame.minY - 20
        XCTAssertGreaterThan(swipeY, toggle.frame.maxY)
        let origin = app.coordinate(withNormalizedOffset: .zero)
        let swipeStart = origin.withOffset(CGVector(dx: viewport.width * 0.15, dy: swipeY))
        let swipeEnd = origin.withOffset(CGVector(dx: viewport.width * 0.85, dy: swipeY))
        swipeStart.press(forDuration: 0.05, thenDragTo: swipeEnd)
        XCTAssertTrue(app.staticTexts["Recent chats"].waitForExistence(timeout: 3))
        XCTAssertEqual(toggle.label, "Close projects")
        let drawerScreenshot = XCTAttachment(screenshot: app.screenshot())
        drawerScreenshot.name = "Swipe-open tinted workspace"
        drawerScreenshot.lifetime = .keepAlways
        add(drawerScreenshot)
        swipeEnd.press(forDuration: 0.05, thenDragTo: swipeStart)
        XCTAssertTrue(eventually { toggle.label == "Open projects" }, "Toggle still reads \(toggle.label)")
        XCTAssertTrue(eventually { abs(toggle.frame.minX - closedMenuX) <= 2 }, "Toggle stayed at x=\(toggle.frame.minX)")
        toggle.tap()
        XCTAssertTrue(app.staticTexts["Recent chats"].waitForExistence(timeout: 2))
        XCTAssertTrue(app.buttons["drawer-new-chat"].exists)

        let gallery = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Gallery'" )).firstMatch
        XCTAssertTrue(gallery.exists)
        gallery.tap()
        XCTAssertTrue(app.staticTexts["Your videos and posts"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.buttons["All"].exists)
        XCTAssertTrue(app.buttons["Ready"].exists)
    }

    /// KRI-282 regression: every asset picked in the in-app gallery used to fail with "This file couldn't be
    /// read" (a `PhotosPickerItem(itemIdentifier:)` has no item provider). A gallery pick must be read from
    /// Photos and reach the upload step: the offline fixture has no upload reservations, so it surfaces as a
    /// failure NAMED after the file ("kria-outro-paper.mp4: ...") -- never the generic "Selected item".
    func testGalleryPickIsReadFromPhotosAndReachesUpload() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let chooseVideos = app.buttons["choose-videos"]
        XCTAssertTrue(chooseVideos.waitForExistence(timeout: 5))
        chooseVideos.tap()
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 3))
        photos.tap()

        let tile0 = app.buttons["gallery-tile-0"], tile1 = app.buttons["gallery-tile-1"], tile2 = app.buttons["gallery-tile-2"]
        XCTAssertTrue(waitAnsweringPhotosAccess(for: tile0, timeout: 50), app.debugDescription)
        XCTAssertTrue(tile2.exists)
        let count = app.staticTexts["gallery-count"]
        // The montage gallery has a Files switch; Add stays disabled until something is picked.
        XCTAssertFalse(app.buttons["gallery-record"].exists)
        XCTAssertTrue(app.buttons["gallery-files"].exists)
        XCTAssertFalse(app.buttons["photos-picker-done"].isEnabled)
        // Slide across three tiles: all selected, numbered in touch order.
        tile0.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(
                forDuration: 0.1,
                thenDragTo: tile2.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)),
                withVelocity: .slow,
                thenHoldForDuration: 0.1
            )
        XCTAssertTrue(eventually { count.label.hasPrefix("3 of") }, count.label)
        XCTAssertEqual(tile1.value as? String, "Selected, 2")
        // A slide that starts on a selected tile deselects. It moves off at once, as a finger does, and ends one tile
        // away, still within the first tile's tap reach: that used to end in a tap that put the first tile back
        // (KRI-1550, every time from a 0.05 s press; at 0.1 s only now and then, on a busy runner).
        tile1.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(
                forDuration: 0.05,
                thenDragTo: tile2.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)),
                withVelocity: .slow,
                thenHoldForDuration: 0.1
            )
        XCTAssertTrue(eventually { count.label.hasPrefix("1 of") }, count.label)
        XCTAssertEqual(tile0.value as? String, "Selected, 1")
        // Tap toggles one tile; toggling it back leaves only the first tile picked.
        tile2.tap()
        XCTAssertTrue(eventually { count.label.hasPrefix("2 of") }, count.label)
        tile2.tap()
        XCTAssertTrue(eventually { count.label.hasPrefix("1 of") }, count.label)
        app.buttons["photos-picker-done"].tap()

        // The offline fixture has no upload reservations, so a pick that was READ from Photos fails later, at the
        // reservation decode, and surfaces that error. A pick the loader could not read never reaches upload,
        // so that text is absent and the generic "This file couldn't be read" line is shown instead.
        let reachedUpload = app.staticTexts["The data couldn\u{2019}t be read because it isn\u{2019}t in the correct format."]
        XCTAssertTrue(reachedUpload.waitForExistence(timeout: 25),
            "The gallery pick must be read from Photos and reach upload\n\(app.debugDescription)")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'This file couldn\u{2019}t be read'")).firstMatch.exists,
            "A loader failure means the Photos asset could not be read")
    }

    /// Cancel in the Kria gallery puts back what was ticked when it opened: a clip ticked this visit is not kept,
    /// and the host does not move on as if footage had been chosen.
    func testGalleryCancelRevertsThisVisitsTicks() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let chooseVideos = app.buttons["choose-videos"]
        XCTAssertTrue(chooseVideos.waitForExistence(timeout: 5))
        chooseVideos.tap()
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 3))
        photos.tap()

        let tile0 = app.buttons["gallery-tile-0"]
        XCTAssertTrue(waitAnsweringPhotosAccess(for: tile0, timeout: 50), app.debugDescription)
        let count = app.staticTexts["gallery-count"]
        tile0.tap()
        XCTAssertTrue(eventually { count.label.hasPrefix("1 of") }, count.label)
        XCTAssertEqual(app.buttons["photos-picker-done"].label, "Add 1 clip")
        app.buttons["gallery-cancel"].tap()

        let upload = app.buttons["source-upload"]
        XCTAssertTrue(upload.waitForExistence(timeout: 5), "Cancel returns to Add media on the same step")
        XCTAssertTrue(eventually(timeout: 10) { upload.isHittable })
        upload.tap()
        XCTAssertTrue(photos.waitForExistence(timeout: 5))
        photos.tap()
        XCTAssertTrue(tile0.waitForExistence(timeout: 20))
        XCTAssertTrue(eventually { count.label.hasPrefix("0 of") }, "the cancelled tick was undone: \(count.label)")
        XCTAssertFalse(app.buttons["photos-picker-done"].isEnabled)
    }

    /// The shipped composer path end to end: + opens the Record | Upload tray, Upload asks where from, and choosing
    /// Photos opens Add media with the gallery already presented. Cancel returns to the chat, where the + opens the
    /// tray again; the pick is then added from the same gallery and reaches upload.
    func testComposerTrayUploadFromPhotosOpensTheGalleryAndAddsThePick() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }

        let plus = app.buttons["chat-attach"]
        XCTAssertTrue(plus.waitForExistence(timeout: 10))
        plus.tap()
        XCTAssertTrue(app.buttons["attach-upload"].waitForExistence(timeout: 5), "the montage tray offers Upload")
        XCTAssertFalse(app.buttons["attach-record"].exists)
        let upload = app.buttons["attach-upload"]
        XCTAssertTrue(upload.exists)
        XCTAssertFalse(app.buttons["upload-source-photos"].exists, "Photos only appears once Upload is chosen")
        upload.tap()
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 5), "Upload asks where from")
        XCTAssertTrue(app.buttons["upload-source-files"].exists)
        photos.tap()

        let tile0 = app.buttons["gallery-tile-0"]
        XCTAssertTrue(waitAnsweringPhotosAccess(for: tile0, timeout: 50), "choosing Photos in the tray presents the gallery at once\n\(app.debugDescription)")
        let count = app.staticTexts["gallery-count"]
        tile0.tap()
        XCTAssertTrue(eventually { count.label.hasPrefix("1 of") }, count.label)
        app.buttons["gallery-cancel"].tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 10), "Cancel from the tray lands in the chat, not on Add media")
        XCTAssertFalse(app.buttons["source-upload"].exists)
        XCTAssertFalse(app.buttons["attach-upload"].exists, "and the tray is closed")
        XCTAssertTrue(plus.waitForExistence(timeout: 5))
        XCTAssertTrue(plus.isHittable)

        plus.tap()
        XCTAssertTrue(upload.waitForExistence(timeout: 5))
        upload.tap()
        XCTAssertTrue(photos.waitForExistence(timeout: 5))
        photos.tap()
        XCTAssertTrue(tile0.waitForExistence(timeout: 20))
        XCTAssertTrue(eventually { count.label.hasPrefix("0 of") }, "the cancelled tick was undone: \(count.label)")
        tile0.tap()
        XCTAssertTrue(eventually { count.label.hasPrefix("1 of") }, count.label)
        let done = app.buttons["photos-picker-done"]
        XCTAssertTrue(done.isEnabled)
        done.tap()
        // A pick the composer's + started returns to the chat, where the offline fixture's read failure is reported.
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 10), "the pick ends back in the chat")
        let reachedUpload = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'couldn\u{2019}t be read'")).firstMatch
        XCTAssertTrue(reachedUpload.waitForExistence(timeout: 25), app.debugDescription)
    }

    func testTalkingBatchRetryKeepsThreeSuccessfulClipsAndAddsFiveMore() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_UPLOADS_LAND"] = "1"
        app.launchEnvironment["KRIA_CHAT_PARTIAL_UPLOADS"] = "1"
        app.launchEnvironment["KRIA_SEED_PHOTO_VIDEO_COUNT"] = "8"
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access") { alert in
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        defer { removeUIInterruptionMonitor(monitor) }
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("talking_to_camera")

        let plus = app.buttons["chat-attach"]
        XCTAssertTrue(plus.waitForExistence(timeout: 10))
        plus.tap()
        app.buttons["attach-upload"].tap()
        app.buttons["upload-source-photos"].tap()
        XCTAssertTrue(waitAnsweringPhotosAccess(for: app.buttons["gallery-tile-0"], timeout: 50), app.debugDescription)
        let count = app.staticTexts["gallery-count"]
        for index in 0..<8 {
            let tile = app.buttons["gallery-tile-\(index)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 20))
            if !tile.isHittable { app.swipeUp() }
            tile.tap()
            let expected = "\(index + 1) of"
            if !eventually(timeout: 6, { count.label.hasPrefix(expected) }), tile.value as? String == "Not selected" {
                tile.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
            }
            XCTAssertTrue(eventually(timeout: 10) { count.label.hasPrefix(expected) }, count.label)
        }
        func capture(_ name: String) {
            let attachment = XCTAttachment(screenshot: app.screenshot())
            attachment.name = name
            attachment.lifetime = .keepAlways
            add(attachment)
        }
        capture("Eight synthetic clips selected")
        app.buttons["photos-picker-done"].tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 10))

        let ready = app.descendants(matching: .any)["footage-ready-count"]
        let failure = app.staticTexts["5 files couldn’t upload"]
        func reveal(_ element: XCUIElement, timeout: TimeInterval) -> Bool {
            eventually(timeout: timeout) {
                if element.exists && element.isHittable { return true }
                app.swipeDown()
                return false
            }
        }
        XCTAssertTrue(reveal(failure, timeout: 60), app.debugDescription)
        XCTAssertEqual(ready.label, "3 clips · 3 videos")
        // KRI-1916: a failed upload's own tile says so and offers Retry, instead of spinning as if it were on its way.
        let failedTiles = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND label CONTAINS %@", "media-strip-retry-", "Upload failed"))
        XCTAssertEqual(failedTiles.count, 5, app.debugDescription)
        capture("Three ready and five failed")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "couldn’t be read")).firstMatch.exists)

        let receipts = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@ AND identifier != %@ AND identifier != %@", "chat-media-", "media-strip", "media-strip-add"))
        func collect(_ wanted: Int) -> Set<String> {
            var ids = Set<String>()
            for _ in 0..<12 {
                ids.formUnion(receipts.allElementsBoundByIndex.map(\.identifier))
                if ids.count >= wanted { break }
                app.swipeUp()
            }
            return ids
        }
        let first = collect(3)
        XCTAssertEqual(first.count, 3)
        XCTAssertTrue(reveal(failure, timeout: 15))
        app.buttons["Retry"].tap()
        XCTAssertTrue(eventually(timeout: 90) { ready.exists && ready.label == "8 clips · 8 videos" }, app.debugDescription)
        XCTAssertFalse(failure.exists)
        XCTAssertEqual(failedTiles.count, 0, "Retry puts every failed tile back in progress")
        _ = reveal(ready, timeout: 15)
        let all = collect(8)
        XCTAssertEqual(all.count, 8)
        XCTAssertTrue(all.allSatisfy { $0.hasPrefix("chat-media-analysis-proxy-") }, "The phone must upload analysis proxies")
        XCTAssertTrue(first.isSubset(of: all), "Retry must keep the original three receipt IDs")
        _ = reveal(ready, timeout: 15)
        capture("Eight unique clips ready after Retry")
    }

    /// KRI-1916: Retry on one failed tile sends that clip again and nothing else, and a failed clip that can no longer be
    /// resumed offers no Retry, in the chat or in Add media. Six picks: three attach, two fail on the way, one cannot be
    /// resumed.
    /// Failure modes: Retry on a tile restarts the other failed clip too; the clip comes back as a second tile, or the
    /// attached ones are added again; the clip that cannot be resumed has a Retry that does nothing, at once or as soon as
    /// the notice that said why is dismissed; Dismiss takes the other failed clip's Retry with it.
    func testRetryOnOneFailedTileResumesOnlyThatUpload() {
        continueAfterFailure = false
        let picks = 6
        let app = launchTalkingChatWithFailingUploads(videos: picks)
        addVideos(0..<picks, in: app)
        var now = UploadStrip()
        /// Looks until `settled` holds; `now` keeps the last look, which every check after it reads.
        func look(timeout: TimeInterval, _ settled: (UploadStrip) -> Bool) -> Bool {
            eventually(timeout: timeout) { now = UploadStrip(of: app); return settled(now) }
        }

        // First the files themselves: none may still be preparing or uploading, because those count as clips.
        XCTAssertTrue(look(timeout: 90) {
            $0.files.count == picks && $0.files("attached").count == 3 && $0.files("failed uploadFailed").count == 2 && $0.files("failed cannotResume").count == 1
        }, "three files attached, two failed on the way, one cannot be resumed\n\(now.report)")
        _ = look(timeout: 10) { $0.stuck.count == 1 && $0.retryable.count == 2 }
        log("before Retry", now.report, in: app)
        XCTAssertTrue(now.stuck.count == 1 && now.retryable.count == 2,
                      "two failed clips offer Retry, the one that cannot be resumed does not\n\(now.report)")
        XCTAssertEqual(now.files("failed uploadFailed"), now.retryable, now.report)
        XCTAssertEqual(now.files("failed cannotResume"), now.stuck, now.report)
        XCTAssertEqual(now.count, "3 clips · 3 videos", now.report)
        let before = now.attached, stuck = now.stuck
        XCTAssertEqual(before.count, 3, now.report)
        XCTAssertEqual(before, now.files("attached"), now.report)
        let failed = now.retryable.sorted()
        let tapped = failed[0], other = failed[1]

        app.buttons["media-strip-retry-\(tapped)"].tap()
        XCTAssertTrue(look(timeout: 30) { !$0.retryable.contains(tapped) }, "Retry puts the tapped clip back in progress\n\(now.report)")
        XCTAssertEqual(now.retryable, [other], "the other failed clip was not started\n\(now.report)")
        let resumed = UploadStrip.attachedName(of: tapped)
        XCTAssertTrue(look(timeout: 90) { $0.attached.contains(resumed) && $0.files.count == picks }, "the tapped clip is attached\n\(now.report)")
        log("after Retry", now.report, in: app)
        XCTAssertEqual(now.attached, before.union([resumed]), "the three clips from before, and only the tapped one added\n\(now.report)")
        XCTAssertEqual(now.count, "4 clips · 4 videos", "nothing is in the strip twice\n\(now.report)")
        XCTAssertEqual(now.retryable, [other], "the other failed clip still waits for its own Retry\n\(now.report)")
        XCTAssertEqual(now.stuck, stuck, "the clip that cannot be resumed is unchanged\n\(now.report)")

        // Dismiss drops the notice and with it why each clip failed. Both clips are still listed, one of them with Retry.
        let dismiss = app.buttons["Dismiss"].firstMatch
        XCTAssertTrue(eventually(timeout: 30) {
            if dismiss.exists, dismiss.isHittable { return true }
            app.swipeDown()
            return false
        }, app.debugDescription)
        dismiss.tap()
        let left = stuck.union([other])
        XCTAssertTrue(look(timeout: 15) { $0.files("failed missing_cause") == left }, "no failure line is left, both clips are\n\(now.report)")
        _ = look(timeout: 5) { $0.stuck == stuck && $0.retryable == [other] }
        log("after Dismiss", now.report, in: app)
        XCTAssertEqual(now.stuck, stuck, "the clip that cannot be resumed still offers no Retry\n\(now.report)")
        XCTAssertEqual(now.retryable, [other], "the other failed clip still offers Retry\n\(now.report)")
        XCTAssertEqual(now.count, "4 clips · 4 videos", now.report)

        // Add media lists the same two clips. Its one Retry is the other clip's: tapping it attaches that clip.
        retryInAddMedia(of: app, failed: 2, retryable: 1)
        let both = before.union([resumed, UploadStrip.attachedName(of: other)])
        XCTAssertTrue(look(timeout: 90) { $0.attached == both && $0.files.count == picks }, "Retry in Add media attaches the other clip and nothing else\n\(now.report)")
        log("after Retry in Add media", now.report, in: app)
        XCTAssertEqual(now.count, "5 clips · 5 videos", now.report)
        XCTAssertEqual(now.retryable, [], now.report)
        XCTAssertEqual(now.stuck, stuck, "the clip that cannot be resumed is still there, without Retry\n\(now.report)")
    }

    /// KRI-1916: a new batch drops the failure lines of the one before. The failed clips stay listed, and in the chat and
    /// in Add media only those that can be resumed offer Retry. Six picks as above, then a seventh, which fails too.
    /// Failure modes: the clip that cannot be resumed gets a Retry that does nothing, or a "Retry attach"; the clips that
    /// can be resumed lose theirs; Retry in Add media sends a second failed clip, or one that is already attached.
    func testANewBatchKeepsRetryOnlyForFailedClipsThatCanBeResumed() {
        continueAfterFailure = false
        let picks = 6
        let app = launchTalkingChatWithFailingUploads(videos: picks + 1)
        addVideos(0..<picks, in: app)
        var now = UploadStrip()
        func look(timeout: TimeInterval, _ settled: (UploadStrip) -> Bool) -> Bool {
            eventually(timeout: timeout) { now = UploadStrip(of: app); return settled(now) }
        }
        XCTAssertTrue(look(timeout: 90) {
            $0.files.count == picks && $0.files("attached").count == 3 && $0.files("failed uploadFailed").count == 2 && $0.files("failed cannotResume").count == 1
        }, "three files attached, two failed on the way, one cannot be resumed\n\(now.report)")
        let before = now.files("attached"), stuck = now.files("failed cannotResume")
        let earlier = now.files("failed uploadFailed")

        addVideos(picks..<picks + 1, in: app)
        XCTAssertTrue(look(timeout: 90) {
            $0.files.count == picks + 1 && $0.files("failed uploadFailed").count == 1 && $0.files("failed missing_cause") == earlier.union(stuck)
        }, "the new clip failed too, and the failure lines from before it are gone\n\(now.report)")
        let resumable = earlier.union(now.files("failed uploadFailed"))
        _ = look(timeout: 10) { $0.stuck == stuck && $0.retryable == resumable }
        log("after the new batch", now.report, in: app)
        XCTAssertEqual(now.stuck, stuck, "the clip that cannot be resumed still offers no Retry\n\(now.report)")
        XCTAssertEqual(now.retryable, resumable, "every other failed clip still offers Retry\n\(now.report)")
        XCTAssertEqual(now.attached, before, now.report)
        XCTAssertEqual(now.count, "3 clips · 3 videos", now.report)

        retryInAddMedia(of: app, failed: 4, retryable: 3)
        XCTAssertTrue(look(timeout: 90) { $0.attached.count == before.count + 1 && $0.files.count == picks + 1 }, "Retry in Add media attaches one clip\n\(now.report)")
        log("after Retry in Add media", now.report, in: app)
        let waiting = now.retryable
        XCTAssertTrue(waiting.isSubset(of: resumable) && waiting.count == 2, "the other two still wait for their own Retry\n\(now.report)")
        XCTAssertEqual(now.attached, before.union(resumable.subtracting(waiting).map(UploadStrip.attachedName)),
                       "the three clips from before, and only the one sent again\n\(now.report)")
        XCTAssertEqual(now.count, "4 clips · 4 videos", now.report)
        XCTAssertEqual(now.stuck, stuck, "the clip that cannot be resumed is unchanged\n\(now.report)")
    }

    /// KRI-1924: the uploads that failed stay where they were when Kria is closed and opened again. Five picks: three
    /// attach, two fail. A message and Kria's reply come after them, so "where they were" is neither the top nor the end.
    /// Uploads saved by an older Kria have no place; they join the clips that are attached.
    /// Failure modes: the failed clips are drawn above Kria's first message, or below the last one; they leave the strip
    /// with the attached clips; their strip says "0 clips"; the place is lost only offline (saved chat), only online, only
    /// on the second reopening, after an update, or when another chat was open in between.
    func testFailedUploadsKeepTheirPlaceWhenKriaIsClosedAndReopened() {
        continueAfterFailure = false
        let app = launchTalkingChatWithFailingUploads(videos: 5, keptAcrossLaunches: UUID().uuidString)
        addVideos(0..<5, in: app)
        let tiles = waitForThreeAttachedAndTwoFailed(in: app)
        replaceSubmissionText("Cut the pauses", in: app.textFields["Message Kria"], app: app)
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30), app.debugDescription)
        let before = app.settledChatOrder()
        log("before closing", before.joined(separator: "\n"), in: app)
        XCTAssertEqual(before, ["Kria: What are we making?", "You: Let’s make a talk to camera video", "3 clips · 3 videos",
                                "You: Cut the pauses", "Kria: Got it. suggestion[none/none]"])

        // Each reopening reports on its own.
        continueAfterFailure = true
        for (name, offline, places) in [("offline", true, true), ("online", false, true), ("saved without places", false, false)] {
            app.reopen(offline: offline, withPlaces: places)
            XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30), app.debugDescription)
            let after = app.settledChatOrder()
            log("reopened \(name)", after.joined(separator: "\n"), in: app)
            XCTAssertEqual(after, before, "reopened \(name)")
            XCTAssertEqual(UploadStrip(of: app).tiles, tiles, "reopened \(name)")
        }

        // The same without closing Kria: another chat is opened, then this one again.
        createFreshChat(in: app)
        app.buttons["Open projects"].tap()
        let thisChat = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@ AND selected == NO", "Untitled video")).firstMatch
        XCTAssertTrue(thisChat.waitForExistence(timeout: 10), app.debugDescription)
        thisChat.tap()
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30), app.debugDescription)
        let after = app.settledChatOrder()
        log("back from another chat", after.joined(separator: "\n"), in: app)
        XCTAssertEqual(after, before, "back from another chat")
        XCTAssertEqual(UploadStrip(of: app).tiles, tiles, "back from another chat")
    }

    /// KRI-1924, as reported: no message after the clips, and one failed clip is sent again after Kria was reopened.
    /// Failure modes: as above, and the clip that is on its way or attached leaves the strip.
    func testRetryAfterReopeningKriaAttachesTheClipInTheSameStrip() {
        continueAfterFailure = false
        let app = launchTalkingChatWithFailingUploads(videos: 5, keptAcrossLaunches: UUID().uuidString)
        addVideos(0..<5, in: app)
        let tiles = waitForThreeAttachedAndTwoFailed(in: app)
        let before = app.settledChatOrder()
        log("before closing", before.joined(separator: "\n"), in: app)
        XCTAssertEqual(before.last, "3 clips · 3 videos")

        app.reopen(offline: false)
        XCTAssertTrue(app.descendants(matching: .any)["footage-ready-count"].firstMatch.waitForExistence(timeout: 30), app.debugDescription)
        let after = app.settledChatOrder()
        log("reopened", after.joined(separator: "\n"), in: app)
        XCTAssertEqual(after, before)

        let tapped = tiles.retryable.sorted()[0]
        let retry = app.buttons["media-strip-retry-\(tapped)"]
        XCTAssertTrue(retry.waitForExistence(timeout: 10), app.debugDescription)
        retry.tap()
        var now = UploadStrip()
        XCTAssertTrue(eventually(timeout: 90) { now = UploadStrip(of: app); return now.attached.count == 4 }, now.report)
        let retried = app.settledChatOrder()
        log("after Retry", retried.joined(separator: "\n"), in: app)
        XCTAssertEqual(retried, before.dropLast() + ["4 clips · 4 videos"])
        XCTAssertEqual(now.retryable, tiles.retryable.subtracting([tapped]), now.report)
    }

    /// KRI-1935, the check of KRI-1924 that is too short to do by hand: two batches, a message and Kria's reply between
    /// them and after them, and failed clips in both.
    /// Failure modes: after a relaunch the failed clips of one batch are in the other's strip, in one strip together, or
    /// at the top or the end; Retry adds a clip twice, or takes along or moves the ones that are still failed.
    /// KRI-1941: a clip sent again leaves its batch for the end of the chat, at once or after the next relaunch; it is
    /// drawn twice, or trades places inside its strip; the server's order of the footage follows the drawn one.
    func testFailedUploadsOfTwoBatchesStayInTheirOwnStripAfterReopening() {
        continueAfterFailure = false
        // The fourth and fifth pick fail, and the last two of the second batch.
        let app = launchTalkingChatWithFailingUploads(videos: 8, keptAcrossLaunches: UUID().uuidString,
                                                      fixture: ["KRIA_CHAT_PARTIAL_UPLOADS": "3,4,6,7", "KRIA_CHAT_FIXTURE_UPLOAD_FAILURE": "states"])
        addVideos(0..<5, in: app)
        _ = waitForThreeAttachedAndTwoFailed(in: app)
        say("Cut the pauses", replies: 1, in: app)
        addVideos(5..<8, in: app)
        var strips = [UploadStrip.Tiles]()
        func waitForStrips(_ expected: [[Int]], _ step: String) {
            XCTAssertTrue(eventually(timeout: 90) {
                strips = UploadStrip.strips(of: app)
                return strips.map { [$0.attached.count, $0.retryable.count] } == expected
            }, "\(step): \(strips)")
        }
        waitForStrips([[3, 2], [1, 2]], "attached and failed clips of each batch")
        say("Make it shorter", replies: 2, in: app)
        let before = app.settledChatOrder(), tiles = UploadStrip.strips(of: app)
        // Every tile, strip by strip, and the server's own list: three clips of the first batch and one of the second.
        let clips = UploadStrip.clips(of: app), footage = UploadStrip.serverFootage(of: app)
        log("two batches before closing", before.joined(separator: "\n"), in: app)
        XCTAssertEqual(clips.map(\.count), [5, 3], "\(clips)")
        XCTAssertEqual(Set(clips.joined()).count, 8, "each clip has one tile: \(clips)")
        XCTAssertEqual(footage.count, 4, "\(footage)")
        XCTAssertEqual(before, ["Kria: What are we making?", "You: Let’s make a talk to camera video", "3 clips · 3 videos",
                                "You: Cut the pauses", "Kria: Got it. suggestion[none/none]", "1 clip · 1 video",
                                "You: Make it shorter", "Kria: Got it. suggestion[none/none]"])

        continueAfterFailure = true
        for (name, offline) in [("offline", true), ("online", false)] {
            app.reopen(offline: offline)
            XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].firstMatch.waitForExistence(timeout: 30), app.debugDescription)
            let after = app.settledChatOrder()
            log("two batches reopened \(name)", after.joined(separator: "\n"), in: app)
            XCTAssertEqual(after, before, "reopened \(name)")
            XCTAssertEqual(UploadStrip.strips(of: app), tiles, "reopened \(name)")
            XCTAssertEqual(UploadStrip.clips(of: app), clips, "reopened \(name)")
        }

        // One clip of each batch is sent again, the later batch first. It stays with its batch.
        continueAfterFailure = false
        var expected = tiles, added = footage
        for batch in [1, 0] {
            let tapped = expected[batch].retryable.sorted()[0]
            added.append(tapped)
            expected[batch].retryable.remove(tapped)
            expected[batch].attached.insert(UploadStrip.attachedName(of: tapped))
            app.buttons["media-strip-retry-\(tapped)"].tap()
            let stayed = eventually(timeout: 90) { strips = UploadStrip.strips(of: app); return strips == expected }
            log("batch \(batch + 1) after Retry", app.settledChatOrder().joined(separator: "\n"), in: app)
            XCTAssertTrue(stayed, "a clip of batch \(batch + 1) sent again: \(strips)")
            XCTAssertEqual(UploadStrip.clips(of: app), clips, "one tile for each clip, where it was, after batch \(batch + 1)")
            XCTAssertEqual(UploadStrip.serverFootage(of: app), added, "the server adds it after the others, batch \(batch + 1)")
        }
        var order = before
        order[2] = "4 clips · 4 videos"
        order[5] = "2 clips · 2 videos"
        XCTAssertEqual(app.settledChatOrder(), order)

        // The chat is saved for reading offline one second after it last changed.
        Thread.sleep(forTimeInterval: 2)
        for (name, offline) in [("offline", true), ("online", false)] {
            app.reopen(offline: offline)
            XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].firstMatch.waitForExistence(timeout: 30), app.debugDescription)
            let after = app.settledChatOrder()
            log("after Retry, reopened \(name)", after.joined(separator: "\n"), in: app)
            XCTAssertEqual(after, order, "after Retry, reopened \(name)")
            XCTAssertEqual(UploadStrip.strips(of: app), expected, "after Retry, reopened \(name)")
            XCTAssertEqual(UploadStrip.clips(of: app), clips, "after Retry, reopened \(name)")
            // Without a connection the chat has nothing from the server.
            if !offline { XCTAssertEqual(UploadStrip.serverFootage(of: app), added, "after Retry, reopened \(name)") }
        }
    }

    /// KRI-1973, as reported in a Montage: four clips, a message and two more clips, all without a connection. The clips are
    /// sent again while the message still waits (held here by its own lost connection, so that it cannot go before the relaunch), and Kria is closed and opened again.
    /// Failure modes: the waiting message comes back above both batches or below them, so the clips are one strip of six;
    /// once it has gone, the later clips are above it after the next reopening; the message or a clip is sent or drawn
    /// twice; the server's footage, which the video is made from, takes over the order of the chat.
    func testClipsSentAgainStayOnTheirSideOfAMessageThatStillWaitsAfterReopening() {
        continueAfterFailure = false
        let app = launchTalkingChatWithFailingUploads(videos: 6, format: "montage", keptAcrossLaunches: UUID().uuidString, fixture: [
            "KRIA_CHAT_PARTIAL_UPLOADS": "0,1,2,3,4,5", "KRIA_CHAT_FIXTURE_UPLOAD_FAILURE": "states",
            "KRIA_CHAT_SEND_FAILURE": "offline", "KRIA_CHAT_OFFLINE": "launch",
        ])
        var strips = [UploadStrip.Tiles]()
        func waitForStrips(_ expected: [[Int]], _ step: String) {
            XCTAssertTrue(eventually(timeout: 90) {
                strips = UploadStrip.strips(of: app)
                return strips.map { [$0.attached.count, $0.retryable.count] } == expected
            }, "\(step): \(strips)")
        }
        addVideos(0..<4, in: app)
        waitForStrips([[0, 4]], "the first batch failed")
        replaceSubmissionText("Cut the pauses", in: app.textFields["Message Kria"], app: app)
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForExistence(timeout: 30), app.debugDescription)
        addVideos(4..<6, afresh: true, in: app)
        waitForStrips([[0, 4], [0, 2]], "the second batch failed")
        let clips = UploadStrip.clips(of: app)

        // Every clip is sent again, the later batch first, so the server's order is not the chat's. The message still waits.
        let footage = clips.reversed().flatMap { $0 }
        for tapped in footage {
            app.buttons["media-strip-retry-\(tapped)"].tap()
            XCTAssertTrue(eventually(timeout: 90) { UploadStrip.strips(of: app).contains { $0.attached.contains(UploadStrip.attachedName(of: tapped)) } }, tapped)
        }
        waitForStrips([[4, 0], [2, 0]], "every clip sent again")
        let before = app.settledChatOrder()
        log("sent again, before closing", before.joined(separator: "\n"), in: app)
        XCTAssertEqual(before, ["Kria: What are we making?", "You: Let’s make a montage", "4 clips · 4 videos",
                                "You: Cut the pauses", "2 clips · 2 videos"])
        XCTAssertEqual(UploadStrip.clips(of: app), clips)
        XCTAssertEqual(UploadStrip.serverFootage(of: app), footage, "each clip once, in the order it was sent")

        // The chat is saved for reading offline one second after it last changed.
        Thread.sleep(forTimeInterval: 2)
        continueAfterFailure = true
        func reopen(_ step: String, offline: Bool, then replies: [String] = []) {
            app.reopen(offline: offline)
            if !replies.isEmpty { XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].firstMatch.waitForExistence(timeout: 30), app.debugDescription) }
            let after = app.settledChatOrder()
            log(step, after.joined(separator: "\n"), in: app)
            XCTAssertEqual(after, before + replies, step)
            XCTAssertEqual(UploadStrip.clips(of: app), clips, step)
            // Without a connection the chat has nothing from the server.
            if !offline { XCTAssertEqual(UploadStrip.serverFootage(of: app), footage, step) }
        }
        reopen("reopened without a connection, the message waits", offline: true)
        reopen("reopened, the message still waits", offline: false)
        // The message goes. Its place must hold now that the server lists it after all six clips.
        app.launchEnvironment["KRIA_CHAT_SEND_FAILURE"] = nil
        app.launchEnvironment["KRIA_CHAT_OFFLINE"] = nil
        reopen("reopened, the message goes", offline: false, then: ["Kria: Got it. suggestion[none/none]"])
        Thread.sleep(forTimeInterval: 2)
        reopen("reopened after the message went, without a connection", offline: true, then: ["Kria: Got it. suggestion[none/none]"])
        reopen("reopened after the message went", offline: false, then: ["Kria: Got it. suggestion[none/none]"])
    }

    /// KRI-1935: the connection goes while clips are still being prepared. They stay where they are with Retry, also
    /// after Kria was closed, and go on by themselves once Kria is opened again with a connection.
    /// Failure modes: the clips leave the strip, and the notice says they won't be sent; Retry attaches one twice or
    /// elsewhere; closing Kria loses them; opened again online they stay behind.
    func testClipsThatLoseTheConnectionWhilePreparingStayWithRetry() {
        continueAfterFailure = false
        let app = launchTalkingChatWithFailingUploads(videos: 4, keptAcrossLaunches: UUID().uuidString, fixture: [
            "KRIA_CHAT_PARTIAL_UPLOADS": "", "KRIA_CHAT_LOST_RESERVES": "1,2,3", "KRIA_CHAT_FIXTURE_UPLOAD_FAILURE": "states",
        ])
        addVideos(0..<4, in: app)
        var now = UploadStrip()
        func wait(attached: Int, failed: Int, _ step: String) {
            let settled = eventually(timeout: 90) {
                now = UploadStrip(of: app)
                return now.attached.count == attached && now.retryable.count == failed && now.failed == now.retryable
            }
            log(step, now.report, in: app)
            XCTAssertTrue(settled, "\(step)\n\(now.report)")
        }
        let notice = app.descendants(matching: .any)["footage-upload-failures"].firstMatch
        wait(attached: 1, failed: 3, "the connection went while preparing")
        XCTAssertTrue(notice.staticTexts["3 files couldn’t upload"].waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertTrue(notice.buttons["Retry"].exists, notice.debugDescription)
        let picks = now.retryable, order = app.settledChatOrder()

        // Retry on one tile sends that clip only.
        let tapped = picks.sorted()[0]
        app.buttons["media-strip-retry-\(tapped)"].tap()
        wait(attached: 2, failed: 2, "after Retry on one tile")
        XCTAssertTrue(now.attached.contains(UploadStrip.attachedName(of: tapped)), now.report)

        app.launchEnvironment["KRIA_CHAT_LOST_RESERVES"] = ""
        // The chat is saved for reading offline one second after it last changed.
        Thread.sleep(forTimeInterval: 2)
        app.reopen(offline: true)
        wait(attached: 2, failed: 2, "reopened offline")
        XCTAssertEqual(now.retryable, picks.subtracting([tapped]), now.report)
        XCTAssertEqual(app.settledChatOrder(), order.dropLast() + ["2 clips · 2 videos"])
        app.reopen(offline: false)
        wait(attached: 4, failed: 0, "reopened online")
        XCTAssertTrue(now.attached.isSuperset(of: picks.map(UploadStrip.attachedName)), "every clip once\n\(now.report)")
        XCTAssertEqual(app.settledChatOrder(), order.dropLast() + ["4 clips · 4 videos"])
        XCTAssertFalse(notice.exists, app.debugDescription)
    }

    /// KRI-1935: the server added the first clip, but the phone never got the answer. Two more clips really failed.
    /// Failure modes: the notice counts three files with two failed tiles; Add media lists the added clip as failed with
    /// a Retry; the two that failed are cleared as well.
    func testAClipTheServerAddedIsNotListedAsFailedWhenItsAnswerWasLost() {
        continueAfterFailure = false
        let app = launchTalkingChatWithFailingUploads(videos: 5, fixture: [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_PARTIAL_UPLOADS": "3,4", "KRIA_CHAT_LOST_ATTACH_ANSWERS": "0",
            "KRIA_CHAT_FIXTURE_UPLOAD_FAILURE": "states",
        ])
        addVideos(0..<5, in: app)
        var now = UploadStrip()
        XCTAssertTrue(eventually(timeout: 90) {
            now = UploadStrip(of: app)
            return now.attached.count == 3 && now.retryable.count == 2 && now.files("uploading").isEmpty && now.files("preparing").isEmpty
        }, now.report)
        let notice = app.descendants(matching: .any)["footage-upload-failures"].firstMatch
        let agrees = notice.staticTexts["2 files couldn’t upload"].waitForExistence(timeout: 15)
        now = UploadStrip(of: app)
        log("one answer lost, two failed", now.report, in: app)
        XCTAssertTrue(agrees, notice.debugDescription)
        XCTAssertEqual(now.files("failed uploadFailed"), now.retryable, now.report)

        // Add media lists the same two, and Retry sends one of them.
        retryInAddMedia(of: app, failed: 2, retryable: 2)
        XCTAssertTrue(eventually(timeout: 60) { now = UploadStrip(of: app); return now.attached.count == 4 && now.retryable.count == 1 }, now.report)
        XCTAssertEqual(now.count, "4 clips · 4 videos", now.report)
    }

    private func say(_ text: String, replies: Int, in app: XCUIApplication) {
        replaceSubmissionText(text, in: app.textFields["Message Kria"], app: app)
        app.buttons["chat-send-message"].tap()
        let reply = app.staticTexts.matching(NSPredicate(format: "label == %@", "Got it. suggestion[none/none]"))
        XCTAssertTrue(eventually(timeout: 30) { reply.count == replies }, app.debugDescription)
    }

    private func waitForThreeAttachedAndTwoFailed(in app: XCUIApplication) -> UploadStrip.Tiles {
        var now = UploadStrip()
        XCTAssertTrue(eventually(timeout: 90) {
            now = UploadStrip(of: app)
            return now.files.count == 5 && now.files("attached").count == 3 && now.attached.count == 3
                && now.files("failed uploadFailed") == now.retryable && now.retryable.count == 2
        }, "three files attached, two failed on the way\n\(now.report)")
        return now.tiles
    }

    /// One look at the chat: the strip's tiles, its count and the app's own list of the picked files, all from the same
    /// moment. Two queries in a row fell on either side of a clip failing, and the count was then checked with one clip
    /// still uploading: "4 clips" (run 51409594701). A tile with Retry is a button that still holds the tile named after
    /// its upload, so `failed` has every failed clip and `stuck` only those without Retry.
    @MainActor private struct UploadStrip {
        var attached = Set<String>(), retryable = Set<String>(), failed = Set<String>()
        var count = "", files = [String]()
        /// The upload each tile belongs to, one entry per tile, in the order they are drawn (KRI-1941).
        var clips = [String]()
        var stuck: Set<String> { failed.subtracting(retryable) }
        struct Tiles: Equatable { var attached = Set<String>(), retryable = Set<String>() }
        var tiles: Tiles { Tiles(attached: attached, retryable: retryable) }
        func files(_ state: String) -> Set<String> {
            Set(files.filter { $0.hasSuffix(" " + state) }.map { String($0.dropLast(state.count + 1)) })
        }
        var report: String {
            "count: \(count)\nfiles:\n\(files.joined(separator: "\n"))\nattached tiles: \(attached.sorted())\n"
                + "tiles with Retry: \(retryable.sorted())\nfailed tiles: \(failed.sorted())"
        }
        /// The fixture names an attached clip after the upload it came from.
        static func attachedName(of upload: String) -> String { "analysis-proxy-ios-\(upload).mp4" }
        static func upload(ofAttached name: String) -> String { String(name.dropFirst("analysis-proxy-ios-".count).dropLast(".mp4".count)) }
        /// The server's own list of the project's footage, as the chat last received it.
        static func serverFootage(of app: XCUIApplication) -> [String] {
            (app.descendants(matching: .any)["chat-server-footage-fixture"].firstMatch.value as? String ?? "")
                .split(separator: "\n").map { upload(ofAttached: String($0)) }
        }

        init() {}
        init(of app: XCUIApplication) {
            guard let screen = try? app.snapshot() else { return }
            visit(screen)
        }
        /// The tiles of each footage strip on its own, from top to bottom.
        static func strips(of app: XCUIApplication) -> [Tiles] { each(of: app).map(\.tiles) }
        static func clips(of app: XCUIApplication) -> [[String]] { each(of: app).map(\.clips) }
        private static func each(of app: XCUIApplication) -> [UploadStrip] {
            var found = [XCUIElementSnapshot]()
            func look(_ node: XCUIElementSnapshot) {
                if node.identifier == "media-strip" { found.append(node) } else { node.children.forEach(look) }
            }
            if let screen = try? app.snapshot() { look(screen) }
            return found.sorted { $0.frame.minY < $1.frame.minY }.map { node in
                var strip = UploadStrip()
                strip.visit(node)
                return strip
            }
        }
        private mutating func visit(_ node: XCUIElementSnapshot, insideRetry: Bool = false) {
            func id(after prefix: String) -> String? { node.identifier.hasPrefix(prefix) ? String(node.identifier.dropFirst(prefix.count)) : nil }
            let retry = id(after: "media-strip-retry-")
            if node.identifier == "footage-ready-count" { count = node.label }
            if node.identifier == "chat-upload-states-fixture" {
                files = (node.value as? String ?? "").split(separator: "\n").map(String.init)
            } else if let media = id(after: "chat-media-") {
                attached.insert(media)
                clips.append(Self.upload(ofAttached: media))
            } else if let clip = retry ?? id(after: "chat-upload-") {
                if !insideRetry { clips.append(clip) }
                if node.label.contains("Upload failed") {
                    failed.insert(clip)
                    if retry != nil { retryable.insert(clip) }
                }
            }
            for child in node.children { visit(child, insideRetry: insideRetry || retry != nil) }
        }
    }

    /// One look at Add media's footage step: the files it calls failed, and the buttons that would send one again.
    @MainActor private struct UploadList {
        var failed = [String](), retry = 0, retryAttach = 0
        var report: String { "failed rows: \(failed)\nRetry: \(retry), Retry attach: \(retryAttach)" }

        init() {}
        init(of footage: XCUIElement) {
            guard let step = try? footage.snapshot() else { return }
            _ = visit(step)
        }
        /// True when `node` or something inside it says the upload failed, so a row counts once.
        private mutating func visit(_ node: XCUIElementSnapshot) -> Bool {
            if node.elementType == .button, node.label == "Retry" { retry += 1 }
            if node.elementType == .button, node.label == "Retry attach" { retryAttach += 1 }
            var inside = false
            for child in node.children where visit(child) { inside = true }
            guard !inside else { return true }
            guard node.label.contains("Upload failed") else { return false }
            failed.append(node.label)
            return true
        }
    }

    /// Opens Add media from the strip's +, checks that only the clips that can be resumed offer to send again, taps the
    /// first Retry and goes back to the chat.
    private func retryInAddMedia(of app: XCUIApplication, failed: Int, retryable: Int) {
        let add = app.buttons["media-strip-add"].firstMatch
        let count = app.descendants(matching: .any)["footage-ready-count"].firstMatch
        XCTAssertTrue(eventually(timeout: 30) {
            if add.exists, add.isHittable { return true }
            // The strip scrolls sideways: with seven clips its + starts off screen.
            if count.exists, count.isHittable { app.descendants(matching: .any)["media-strip"].firstMatch.swipeLeft() } else { app.swipeDown() }
            return false
        }, app.debugDescription)
        add.tap()
        let footage = app.scrollViews["attachment-step-footage"]
        XCTAssertTrue(footage.waitForExistence(timeout: 10), "Add media opens on Footage\n\(app.debugDescription)")
        var list = UploadList()
        func look(timeout: TimeInterval, _ settled: (UploadList) -> Bool) -> Bool {
            eventually(timeout: timeout) { list = UploadList(of: footage); return settled(list) }
        }
        _ = look(timeout: 10) { $0.failed.count == failed && $0.retry == retryable && $0.retryAttach == 0 }
        log("Add media", list.report, in: app)
        XCTAssertEqual(list.failed.count, failed, "Add media lists every failed clip\n\(list.report)")
        XCTAssertEqual(list.retry, retryable, "in Add media only the clips that can be resumed offer Retry\n\(list.report)")
        XCTAssertEqual(list.retryAttach, 0, "in Add media no clip offers a Retry attach that does nothing\n\(list.report)")
        footage.buttons["Retry"].firstMatch.tap()
        XCTAssertTrue(look(timeout: 60) { $0.failed.count == failed - 1 && $0.retry == retryable - 1 }, "Retry puts one clip back in progress\n\(list.report)")
        app.buttons["attachment-close"].tap()
        XCTAssertTrue(footage.waitForNonExistence(timeout: 10))
    }

    /// A Talking chat (KRI-1916) where the first three uploads attach and every later one fails until it is retried by
    /// hand. The third one to fail loses its server ID, so it cannot be resumed. With `keptAcrossLaunches` the phone and
    /// the fake server under that name keep the chat for `XCUIApplication.reopen`, and a message gets a short reply.
    /// `fixture` changes what the fake server does (KRI-1935).
    private func launchTalkingChatWithFailingUploads(videos: Int, format: String = "talking_to_camera", keptAcrossLaunches server: String? = nil,
                                                     fixture: [String: String] = [:]) -> XCUIApplication {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_UPLOADS_LAND"] = "1"
        app.launchEnvironment["KRIA_CHAT_PARTIAL_UPLOADS"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "unresumable"
        app.launchEnvironment["KRIA_SEED_PHOTO_VIDEO_COUNT"] = "\(videos)"
        if let server {
            app.launchArguments.append("-perf-reset")
            app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
            app.launchEnvironment["KRIA_SUGGESTION_CHIPS_ECHO"] = "1"
            app.launchEnvironment["KRIA_PERF_DISK_STORE"] = "1"
            app.launchEnvironment["KRIA_GENERATED_MEDIA_PERSIST"] = server
            app.launchEnvironment["KRIA_CHAT_FORMAT_PROMPT"] = "1"
        }
        app.launchEnvironment.merge(fixture) { $1 }
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat(format)
        return app
    }

    /// Starts a batch from the composer's + and picks these gallery tiles. Earlier picks stay ticked, so the gallery
    /// counts on from them. A Montage's gallery starts at none each time (`afresh`).
    private func addVideos(_ picks: Range<Int>, afresh: Bool = false, in app: XCUIApplication) {
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access") { alert in
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        defer { removeUIInterruptionMonitor(monitor) }
        let plus = app.buttons["chat-attach"]
        XCTAssertTrue(plus.waitForExistence(timeout: 10))
        plus.tap()
        app.buttons["attach-upload"].tap()
        app.buttons["upload-source-photos"].tap()
        XCTAssertTrue(waitAnsweringPhotosAccess(for: app.buttons["gallery-tile-0"], timeout: 50), app.debugDescription)
        let count = app.staticTexts["gallery-count"]
        for index in picks {
            let tile = app.buttons["gallery-tile-\(index)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 20))
            if !tile.isHittable { app.swipeUp() }
            tile.tap()
            let expected = "\(index + 1 - (afresh ? picks.lowerBound : 0)) of"
            if !eventually(timeout: 6, { count.label.hasPrefix(expected) }), tile.value as? String == "Not selected" {
                tile.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
            }
            XCTAssertTrue(eventually(timeout: 10) { count.label.hasPrefix(expected) }, count.label)
        }
        app.buttons["photos-picker-done"].tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 10))
    }

    /// Keeps what the screen said, in the run's log, and what it looked like.
    private func log(_ name: String, _ report: String, in app: XCUIApplication) {
        print("KRI-1916 \(name)\n\(report)")
        for attachment in [XCTAttachment(string: report), XCTAttachment(screenshot: app.screenshot())] {
            attachment.name = name
            attachment.lifetime = .keepAlways
            add(attachment)
        }
    }

    /// KRI-1351: fifteen videos picked through the composer's +, then a long prompt typed and sent with the keyboard
    /// up. The sent prompt and the clips above it stay on screen. Before the fix the fifteen receipts were one lazy
    /// row far taller than the chat left visible above the keyboard, and Send left the transcript blank (top bar
    /// and composer only) until the reader dragged it.
    func testSendingALongPromptWithTheKeyboardUpAfterFifteenUploadsKeepsTheChatOnScreen() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        // The picks reserve, upload and attach like on the real server, so the pending rows become receipts.
        app.launchEnvironment["KRIA_CHAT_UPLOADS_LAND"] = "1"
        // The reported chat (thread 147eb928) had 15 videos.
        let picks = 15
        app.launchEnvironment["KRIA_SEED_PHOTO_VIDEO_COUNT"] = "\(picks)"
        app.launchEnvironment["KRIA_CHAT_MONTAGE_MAX_CLIPS"] = "20"
        // The turn's answer takes a few seconds, as on a real network, so the moment right after Send can be checked.
        app.launchEnvironment["KRIA_CHAT_SEND_DELAY"] = "4"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }
        func snapshot(_ name: String) {
            let shot = XCTAttachment(screenshot: app.screenshot())
            shot.name = name
            shot.lifetime = .keepAlways
            add(shot)
        }

        let plus = app.buttons["chat-attach"]
        XCTAssertTrue(plus.waitForExistence(timeout: 10))
        plus.tap()
        let upload = app.buttons["attach-upload"]
        XCTAssertTrue(upload.waitForExistence(timeout: 5))
        upload.tap()
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 5))
        photos.tap()

        XCTAssertTrue(waitAnsweringPhotosAccess(for: app.buttons["gallery-tile-0"], timeout: 50), app.debugDescription)
        let count = app.staticTexts["gallery-count"]
        for index in 0..<picks {
            let tile = app.buttons["gallery-tile-\(index)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 40), app.debugDescription)
            if !tile.isHittable { app.swipeUp() }
            tile.tap()
            XCTAssertTrue(eventually { count.label.hasPrefix("\(index + 1) of") }, count.label)
        }
        app.buttons["photos-picker-done"].tap()
        XCTAssertTrue(app.buttons["attachment-close"].waitForNonExistence(timeout: 10), "the pick ends back in the chat")
        let pending = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'chat-upload-'"))
        XCTAssertTrue(eventually(timeout: 60) { pending.count == 0 }, "uploads still pending: \(pending.count)")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'couldn\u{2019}t be read'")).firstMatch.exists,
                       "the picks were read and uploaded")

        // All fifteen landed, not just some: a failed upload never blocks Send, so fewer clips would quietly shrink
        // this below the case that blanked. They are one strip with its count above it (#2798), drawn at the end of the
        // chat, so both are read where the reader is: nothing is scrolled, and the chat still follows its end at Send.
        let clips = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'chat-media-' AND identifier != 'media-strip' AND identifier != 'media-strip-add'"))
        let readyCount = app.descendants(matching: .any)["footage-ready-count"]
        XCTAssertTrue(eventually(timeout: 10) { readyCount.exists && readyCount.isHittable }, "the strip's count is on screen\n\(app.debugDescription)")
        XCTAssertEqual(readyCount.label, "\(picks) clips · \(picks) videos")
        let receipts = Set(clips.allElementsBoundByIndex.map(\.identifier))
        XCTAssertEqual(receipts.count, picks, "one tile per uploaded file: \(receipts.sorted())")
        XCTAssertTrue(eventually(timeout: 5) { clips.allElementsBoundByIndex.contains { $0.isHittable } && !app.buttons["chat-jump-to-latest"].exists },
                      "the clips are on screen and the chat is at its end\n\(app.debugDescription)")

        // The prompt is typed and sent with the keyboard up, as on the phone.
        let prompt = "I want a text that explains the importance of 10 November in Turkey. It should not sound formal but should be respectful. I want one large text in the middle, word by word of the text block. In the bottom of the screen, I want the same but for the english translation"
        let field = app.textFields["Message Kria"]
        let composer = field.waitForExistence(timeout: 10) ? field : app.textViews["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10), app.debugDescription)
        composer.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "the software keyboard is up: it is what leaves so little of the chat visible")
        composer.typeText(prompt)
        snapshot("1-prompt-typed")
        // The strip of chat between the header and the composer, in screen points.
        func visibleTranscript() -> CGRect {
            let top = app.buttons["workspace-menu-toggle"].frame.maxY
            let bottom = min(plus.frame.minY, composer.frame.minY)
            return CGRect(x: 0, y: top, width: app.frame.width, height: max(bottom - top, 0))
        }
        // Whether a text that `matches` is drawn at least 16 pt inside that strip, read from one snapshot of the screen.
        // Separate queries for the text, the header and the composer took 4.4 s on the CI runner right after Send, while
        // the chat was still scrolling to the new turn: their frames came from different moments, and one check
        // outlasted the whole 3 s wait (KRI-1550, run 44764112232). `within`: only texts under that container.
        func textInView(within container: String? = nil, _ matches: (XCUIElementSnapshot) -> Bool) -> Bool {
            guard let screen = try? app.snapshot() else { return false }
            func nodes(_ node: XCUIElementSnapshot) -> [XCUIElementSnapshot] { [node] + node.children.flatMap(nodes) }
            let all = nodes(screen)
            guard let header = all.first(where: { $0.identifier == "workspace-menu-toggle" }),
                  let attach = all.first(where: { $0.identifier == "chat-attach" }),
                  let field = all.first(where: { [.textField, .textView].contains($0.elementType) && $0.label == "Message Kria" })
            else { return false }
            let top = header.frame.maxY
            let strip = CGRect(x: 0, y: top, width: screen.frame.width, height: max(min(attach.frame.minY, field.frame.minY) - top, 0))
            let scope = container.flatMap { name in all.first { $0.label == name } }.map(nodes) ?? all
            return scope.contains { $0.elementType == .staticText && matches($0) && $0.frame.intersection(strip).height >= 16 }
        }
        let send = app.buttons["chat-send-message"]
        XCTAssertTrue(eventually(timeout: 10) { send.isEnabled })
        send.tap()

        // While the turn is still on its way (the fixture answers four seconds late), the sent prompt is drawn
        // inside the visible chat.
        let sent = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "word by word")).firstMatch
        // 5 s: the app was busy for 3.3 s after the tap on the CI runner before the first check could start.
        XCTAssertTrue(eventually(timeout: 5) { textInView { $0.label.contains("word by word") } },
                      "the sent prompt is in the visible chat: \(sent.exists ? "\(sent.frame)" : "not drawn") vs \(visibleTranscript())\n\(app.debugDescription)")
        snapshot("2-after-send")
        // And once Kria's reply has landed, the chat is still drawn, with the keyboard still up.
        let reply = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'direction I'")).firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 30), "Kria's reply arrived\n\(app.debugDescription)")
        // The chat follows the reply's end, so its opening line may have scrolled up: any of the transcript's text counts.
        XCTAssertTrue(eventually(timeout: 5) { textInView(within: "Conversation history") { _ in true } },
                      "the transcript is drawn in the visible chat \(visibleTranscript())\n\(app.debugDescription)")
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        snapshot("3-after-reply")
    }

    /// Full-access Photos returns to the attachment flow on Done. A selected
    /// talking-to-camera clip advances to overlays; Done there returns to chat.
    /// The single pick closes Apple's picker on its own only while the server
    /// caps Talking at one clip (multi-clip Talking off, KRI-719).
    func testLibraryPickerReturnsToChatByDoneAndBySinglePick() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-apple-photo-picker"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_TALKING_MAX_CLIPS"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("talking_to_camera")
        let chooseVideos = app.buttons["choose-videos"]
        XCTAssertTrue(chooseVideos.waitForExistence(timeout: 5))
        chooseVideos.tap()
        // Limit Access… / Allow Full Access / Don't Allow, picked by position: the alert is in the
        // simulator's language, not the app's. The monitor matters: XCTest's default handler would
        // otherwise answer an alert that interrupts the tap with Don't Allow.
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 3))
        photos.tap()

        let done = app.buttons["photos-picker-done"]
        XCTAssertTrue(waitAnsweringPhotosAccess(for: done, timeout: 20))
        // Add stays disabled until something is picked, so leaving with nothing is Cancel.
        XCTAssertFalse(done.isEnabled)
        app.buttons["gallery-cancel"].tap()
        let upload = app.buttons["source-upload"]
        XCTAssertTrue(upload.waitForExistence(timeout: 5), "Cancel returns to Add media")
        let hittable = XCTNSPredicateExpectation(predicate: NSPredicate(format: "isHittable == true"), object: upload)
        XCTAssertEqual(XCTWaiter.wait(for: [hittable], timeout: 10), .completed)

        upload.tap()
        XCTAssertTrue(photos.waitForExistence(timeout: 5))
        photos.tap()
        XCTAssertTrue(done.waitForExistence(timeout: 10))
        let video = app.images.matching(NSPredicate(format: "label BEGINSWITH 'Video'")).firstMatch
        XCTAssertTrue(video.waitForExistence(timeout: 10), app.debugDescription)
        // PhotosUI can expose its remote image in either screen coordinates
        // or picker-local coordinates depending on the presenting container.
        // Translate only the local case; adding the host origin twice taps below
        // the thumbnail and never exercises the selection callback.
        let picker = app.scrollViews["photosView_content_scroll_view"]
        XCTAssertTrue(picker.exists)
        let videoFrame = video.frame
        let center = CGPoint(x: videoFrame.midX, y: videoFrame.midY)
        let selectionPoint = picker.frame.contains(center) ? center :
            CGPoint(x: picker.frame.minX + center.x, y: picker.frame.minY + center.y)
        XCTAssertTrue(picker.frame.contains(selectionPoint), "The selected video must be inside the visible Photos picker")
        app.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0))
            .withOffset(CGVector(dx: selectionPoint.x, dy: selectionPoint.y)).tap()
        // The gallery stays open until the creator confirms with the pinned Add button. PhotosUI hands the pick
        // over from its own process, so Add turns on a moment after the tap, not within it.
        XCTAssertTrue(eventually(timeout: 5) { done.isEnabled }, "picking a video turns on Add")
        XCTAssertEqual(done.label, "Add 1 clip")
        done.tap()
        // Filling the picker advances the attachment flow after dismissal.
        // Talking-to-camera has no voiceover step, so it lands on overlays.
        XCTAssertTrue(app.staticTexts["Add overlays"].waitForExistence(timeout: 10))
        XCTAssertFalse(done.exists)
        app.buttons["attachment-done"].tap()
        // This offline chat fixture does not implement upload reservations. The
        // imported asset must still be retained as a named, dismissible failure;
        // closing the picker alone would also pass if the selection were lost.
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@ OR label CONTAINS[c] %@", "won\u{2019}t be sent", "couldn\u{2019}t be")).firstMatch.waitForExistence(timeout: 10))
        chooseVideos.tap()
        XCTAssertTrue(photos.waitForExistence(timeout: 3))
        // The simulator library also holds videos other tests seed, so which file sorts first varies.
        let selectedClipFailure = app.staticTexts.matching(
            NSPredicate(format: "label MATCHES '.+\\.(mp4|mov): .+'")
        ).firstMatch
        XCTAssertTrue(selectedClipFailure.waitForExistence(timeout: 3),
            "The selected Photos asset remains available as a named upload failure")
        // Choosing videos opens the Upload from list over the failure card; close it to reach Dismiss.
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.12)).tap()
        XCTAssertTrue(photos.waitForNonExistence(timeout: 5))
        // The chat behind the sheet shows the same failure with its own Dismiss; the sheet's is the one on top.
        let dismissButtons = app.buttons.matching(NSPredicate(
            format: "label == 'Dismiss' AND identifier != 'footage-upload-failures-dismiss'"
        ))
        let onTop = NSPredicate { _, _ in dismissButtons.allElementsBoundByIndex.contains { $0.isHittable } }
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: onTop, object: nil)], timeout: 10), .completed)
        let dismissFailure = dismissButtons.allElementsBoundByIndex.first { $0.isHittable }!
        dismissFailure.tap()
        XCTAssertFalse(selectedClipFailure.exists)
        XCTAssertTrue(app.buttons["source-upload"].isHittable, "The user can choose the clip again after dismissing the failure")
    }

    /// KRI-719: with multi-clip Talking on, the Talking footage step explains the talking video plus
    /// extra clips and lets the creator pick three videos at once. All three are read from Photos and
    /// reach upload (the offline fixture has no upload reservations, so each surfaces as a named failure).
    func testTalkingToCameraPicksThreeVideos() {
        let app = XCUIApplication()
        app.resetAuthorizationStatus(for: .photos)
        app.launchArguments = ["-ui-testing-chat", "-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("talking_to_camera")
        XCTAssertTrue(app.staticTexts["Record yourself talking, or upload that video. Add clips to show while you talk."].waitForExistence(timeout: 5),
                      app.debugDescription)
        XCTAssertTrue(app.staticTexts["Up to 10 clips"].exists)
        let chooseVideos = app.buttons["choose-videos"]
        XCTAssertTrue(chooseVideos.waitForExistence(timeout: 5))
        chooseVideos.tap()
        XCTAssertTrue(app.staticTexts["Record yourself, or upload a video you already have. Add clips to show while you talk."].waitForExistence(timeout: 5))
        func allowFullAccess(_ alert: XCUIElement) -> Bool {
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let monitor = addUIInterruptionMonitor(withDescription: "Photos access", handler: allowFullAccess)
        defer { removeUIInterruptionMonitor(monitor) }
        let photos = app.buttons["upload-source-photos"]
        XCTAssertTrue(photos.waitForExistence(timeout: 3))
        photos.tap()

        let tiles = (0..<3).map { app.buttons["gallery-tile-\($0)"] }
        XCTAssertTrue(waitAnsweringPhotosAccess(for: tiles[0], timeout: 50), app.debugDescription)
        let count = app.staticTexts["gallery-count"]
        XCTAssertTrue(eventually { count.label.hasPrefix("0 of 10") }, count.label)
        for (index, tile) in tiles.enumerated() {
            tile.tap()
            XCTAssertTrue(eventually { count.label.hasPrefix("\(index + 1) of 10") }, count.label)
        }
        XCTAssertEqual(tiles[2].value as? String, "Selected, 3")
        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.name = "Talking to camera with three videos picked"
        screenshot.lifetime = .keepAlways
        add(screenshot)
        app.buttons["photos-picker-done"].tap()

        // Three picks reach upload and come back as three failed files: none was dropped by a one-clip cap.
        let reachedUpload = app.staticTexts["The data couldn\u{2019}t be read because it isn\u{2019}t in the correct format."]
        XCTAssertTrue(reachedUpload.waitForExistence(timeout: 25), app.debugDescription)
        if app.buttons["attachment-done"].exists { app.buttons["attachment-done"].tap() }
        let failures = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@ OR label CONTAINS[c] %@", "won\u{2019}t be sent", "couldn\u{2019}t be")).firstMatch
        XCTAssertTrue(failures.waitForExistence(timeout: 10), app.debugDescription)
        XCTAssertTrue(eventually(timeout: 10) { failures.label.hasPrefix("3 files") }, failures.label)
    }

    func testCreationWithAttachedFootageReachesConfirmationAndReadyForBothRuntimes() {
        for runtime in ["v1", "v2"] {
            let app = XCUIApplication()
            app.launchArguments = ["-ui-testing-chat"]
            app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = runtime
            app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
            app.launch()
            createFreshChat(in: app)
            app.chooseFormat("montage")
            let next = app.buttons["Send clips"]
            XCTAssertTrue(next.waitForExistence(timeout: 5))
            next.tap()
            let confirm = app.buttons["Create this video"]
            XCTAssertTrue(confirm.waitForExistence(timeout: 10))
            confirm.tap()
            XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
            app.terminate()
        }
    }

    /// KRI-306: launches a creation flow whose fixture server answers a 422 unless the app sent exactly
    /// `expect` ("<orientation>/<fit>", "none" for a key that must be absent), taps `choose` on the picker
    /// (identifiers only), creates, and passes only if the render started.
    private func createWithVideoShape(runtime: String, offered: Bool, expect: String, choose: [String] = [],
                                      file: StaticString = #filePath, line: UInt = #line) {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = runtime
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        if offered { app.launchEnvironment["KRIA_CHAT_RENDER_SHAPE"] = "1" }
        app.launchEnvironment["KRIA_CHAT_RENDER_SHAPE_EXPECT"] = expect
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5), file: file, line: line)
        next.tap()
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10), "\(runtime) confirm", file: file, line: line)
        let vertical = app.buttons["video-shape-orientation-portrait"]
        if offered {
            XCTAssertTrue(vertical.waitForExistence(timeout: 5), "\(runtime): the picker shows when the server offers a shape", file: file, line: line)
        } else {
            XCTAssertFalse(vertical.exists, "\(runtime): no picker without an offered shape", file: file, line: line)
        }
        if offered {
            let blackBars = app.buttons["video-shape-fit-fit"]
            XCTAssertTrue(vertical.isSelected && blackBars.isSelected, "\(runtime): seeded from the server default (Vertical + Black bars)", file: file, line: line)
            // The picker sits inside the approval card at a fractional y (KRI-1538); the app asks for minHeight 44.
            assertTouchTarget(vertical.frame.height, "Vertical", file: file, line: line)
            assertTouchTarget(app.buttons["video-shape-orientation-landscape"].frame.height, file: file, line: line)
            XCTAssertEqual(vertical.label, "Video shape: Vertical 9:16", file: file, line: line)
            let capture = XCTAttachment(screenshot: app.screenshot())
            capture.name = "video-shape-confirm-\(runtime)"
            capture.lifetime = .keepAlways
            add(capture)
        }
        for identifier in choose {
            let button = app.buttons[identifier]
            XCTAssertTrue(button.waitForExistence(timeout: 3), identifier, file: file, line: line)
            button.tap()
            XCTAssertTrue(button.isSelected, "\(identifier) selected after tap", file: file, line: line)
        }
        if choose.contains("video-shape-orientation-landscape") {
            XCTAssertFalse(app.buttons["video-shape-fit-fill"].exists, "Landscape always crops, so the fit row disappears", file: file, line: line)
        }
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30), "\(runtime): the app sent \(expect)", file: file, line: line)
        app.terminate()
    }

    /// KRI-306: Landscape on the confirm screen travels with the approval (v2) and the generate action (v1),
    /// and carries no fit because landscape output always crops.
    func testConfirmScreenLandscapeChoiceIsSentWithoutAFit() {
        for runtime in ["v1", "v2"] {
            createWithVideoShape(runtime: runtime, offered: true, expect: "landscape/none", choose: ["video-shape-orientation-landscape"])
        }
    }

    /// KRI-207: after a render the creator sees one static receipt row per requirement, sees which names were
    /// guessed, and can start correcting one with a single tap.
    func testReceiptChipsAndGuessedNamesStartACorrection() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_BRIEF"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))

        // One static row per requirement, named from the brief. The rows wait for the brief before they
        // show, so there is no placeholder phase; still wait on the label rather than assume timing.
        func row(_ id: String) -> XCUIElement { app.descendants(matching: .any)["requirement-chip-\(id)"].firstMatch }
        let met = row("req-labels")
        let partial = row("req-order")
        let couldNot = row("req-drone")
        XCTAssertTrue(met.waitForExistence(timeout: 10))
        func waitForLabel(_ element: XCUIElement, _ label: String) {
            let settled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", label), object: element)
            XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 10), .completed, "\(element.identifier) label: \(element.label)")
        }
        // The reason is part of the row from the start: nothing to tap, nothing to expand.
        waitForLabel(met, "Done: Label each clip with its place. Every clip has its own place name.")
        waitForLabel(partial, "Partly done: Follow the pier-to-lighthouse route. Your clips were filmed from the lighthouse to the pier, the reverse of the route you gave. I kept filming order; tell me if you want your route order instead.")
        waitForLabel(couldNot, "Couldn’t do: End on a drone shot. None of your clips is aerial footage.")
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "requirement-chip-")).count, 0,
                       "Receipts are static rows, not tappable pills")
        // The server's short lead replaces the long prose (which the old builds and the web still show).
        XCTAssertTrue(app.staticTexts["Kria: Partly done."].waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts["Kria: The cut is ready. I did most of what you asked; one thing needs your call."].exists)
        let also = app.staticTexts["requirement-also-changed"]
        scrollIntoView(also, in: app)
        XCTAssertEqual(also.label, "Also: Retimed the title (0–4.3s → 3–7.3s)")
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "receipt-rows-with-brief"; shot.lifetime = .keepAlways; add(shot)
        scrollIntoView(partial, in: app)

        // The guess that knows its clip says which; the plain one doesn't invent a number.
        let guessed = app.buttons["guessed-name-0"]
        XCTAssertTrue(guessed.waitForExistence(timeout: 3))
        XCTAssertEqual(guessed.label, "I guessed Harbor Point for clip 4")
        let plain = app.buttons["guessed-name-1"]
        XCTAssertTrue(plain.exists)
        XCTAssertEqual(plain.label, "I guessed Old Lighthouse")

        // One tap: the correction is started, the keyboard is up, and the bare stub alone is not
        // yet sendable (ChatSubmission.isBareCorrectionStub, also unit-tested in RequirementChipsTests).
        scrollIntoView(guessed, in: app)
        guessed.tap()
        let composer = app.textFields["Message Kria"]
        let started = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@", "Clip 4 isn't Harbor Point, it's "), object: composer)
        XCTAssertEqual(XCTWaiter.wait(for: [started], timeout: 5), .completed)
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        let send = app.buttons["chat-send-message"]
        XCTAssertFalse(send.isEnabled, "A bare correction stub is not a message")

        // Typing the name updates the draft, and a second tap adds to it instead of replacing it.
        composer.typeText("Besiktas")
        // KRI-222: the finished render must have settled the thinking state, so a real message is sendable.
        XCTAssertTrue(send.isEnabled, "Send must be enabled once the render has settled")
        // Dismiss the keyboard before scrolling again: it shrinks the conversation's visible band enough
        // that the next guess can sit entirely underneath it, out of any swipe's reach. The header's tap
        // gesture only clears focus, so the draft (and its appended correction) survives, and it must take
        // the tap even though this untitled chat shows no title there and the receipts sit underneath it.
        tapEmptyHeader(in: app)
        XCTAssertTrue(app.keyboards.firstMatch.waitForNonExistence(timeout: 3))
        scrollIntoView(plain, in: app)
        plain.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        let appended = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@", "Clip 4 isn't Harbor Point, it's Besiktas\nThat isn't Old Lighthouse, it's "), object: composer)
        XCTAssertEqual(XCTWaiter.wait(for: [appended], timeout: 5), .completed)
    }

    /// KRI-742: talk instead of type. The microphone and recognizer are scripted (a simulator has neither); the
    /// composer, mic button, controller and send path are the real ones. Live words appear while listening, the
    /// server text replaces them on stop, and the result is an ordinary sendable message.
    func testDictationShowsLiveWordsThenServerTextAndIsSendable() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_VOICE_DICTATION"] = "1"
        app.launch()
        createFreshChat(in: app)

        let mic = app.buttons["chat-dictate"]
        XCTAssertTrue(mic.waitForExistence(timeout: 10), "The mic appears once the server advertises voice_dictation")
        assertTouchTarget(mic.frame.height)
        let composer = app.textFields["Message Kria"]
        mic.tap()

        let liveTranscript = app.descendants(matching: .any)["chat-live-transcript"]
        let live = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "make the intro shorter"), object: liveTranscript)
        XCTAssertEqual(XCTWaiter.wait(for: [live], timeout: 5), .completed, "Live words appear while listening")
        XCTAssertEqual(mic.label, "Stop dictation")

        mic.tap()
        let final = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "Make the intro shorter and add the beach clip first."), object: composer)
        XCTAssertEqual(XCTWaiter.wait(for: [final], timeout: 8), .completed, "The server text replaces the live words")
        XCTAssertEqual(mic.label, "Dictate message")
        XCTAssertTrue(app.buttons["chat-send-message"].isEnabled)

        app.buttons["chat-send-message"].tap()
        let sent = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value != %@", "Make the intro shorter and add the beach clip first."), object: composer)
        XCTAssertEqual(XCTWaiter.wait(for: [sent], timeout: 8), .completed, "Sending clears the composer")
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Dictation sent"
        shot.lifetime = .keepAlways
        add(shot)
    }

    func testChatComposerGrowsForTypedTextAndResetsAfterSending() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_VOICE_DICTATION"] = "1"
        app.launch()
        createFreshChat(in: app)

        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 8))
        composer.tap()
        let keyboard = app.keyboards.firstMatch
        XCTAssertTrue(keyboard.waitForExistence(timeout: 5))
        let emptyHeight = composer.frame.height
        let phrase = "Keep the beach clip and the waves. "
        let long = String(repeating: phrase, count: 6)
        composer.typeText(long)
        let grown = composer.frame
        XCTAssertGreaterThan(grown.height, 85, "Typed text must get more than four visible lines")
        composer.typeText(long)
        XCTAssertEqual(composer.frame.height, grown.height, accuracy: 2, "Overflow stays inside the composer")
        XCTAssertEqual(composer.value as? String, long + long)
        let send = app.buttons["chat-send-message"]
        XCTAssertLessThanOrEqual(send.frame.maxY, keyboard.frame.minY + 1)
        XCTAssertTrue(send.isHittable)
        send.tap()
        waitForComposer(composer) { $0.value as? String != long + long && abs($0.frame.height - emptyHeight) <= 2 }
    }

    func testChatComposerGrowsForLiveDictationAndRefitsFinalText() {
        let app = XCUIApplication()
        let live = (1...14).map { "Live dictation line \($0)" }.joined(separator: "\n")
        let final = (1...5).map { "Final transcript line \($0)" }.joined(separator: "\n")
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_VOICE_DICTATION"] = "1"
        app.launchEnvironment["KRIA_UI_DICTATION_PARTIAL"] = live
        app.launchEnvironment["KRIA_UI_DICTATION_FINAL"] = final
        app.launch()
        createFreshChat(in: app)

        let mic = app.buttons["chat-dictate"]
        XCTAssertTrue(mic.waitForExistence(timeout: 8))
        let composer = app.textFields["Message Kria"]
        let liveRegion = app.descendants(matching: .any)["chat-live-transcript"]
        let emptyHeight = composer.frame.height
        mic.tap()
        waitForComposer(liveRegion) { $0.exists && $0.value as? String == live }
        let liveHeight = liveRegion.frame.height
        XCTAssertGreaterThan(liveHeight, 85, "Live dictation must get more than four visible lines")
        XCTAssertLessThan(liveHeight, 135, "Long dictation must not cover the conversation")
        XCTAssertTrue(liveRegion.exists, "The live transcript remains scrollable while editing is locked")
        if liveRegion.exists {
            let tail = XCTAttachment(screenshot: app.screenshot())
            tail.name = "Live dictation at its tail"
            tail.lifetime = .keepAlways
            add(tail)
            liveRegion.swipeDown()
            let earlier = XCTAttachment(screenshot: app.screenshot())
            earlier.name = "Live dictation after scrolling to earlier words"
            earlier.lifetime = .keepAlways
            add(earlier)
            XCTAssertEqual(liveRegion.value as? String, live)
            XCTAssertFalse(app.keyboards.firstMatch.exists, "Scrolling live dictation should not start editing")
        }
        XCTAssertTrue(mic.isHittable)
        mic.tap()

        waitForComposer(composer) { $0.value as? String == final }
        XCTAssertGreaterThan(composer.frame.height, emptyHeight + 18)
        XCTAssertLessThan(composer.frame.height, liveHeight - 5, "Shorter replacement should shrink the field")
        let send = app.buttons["chat-send-message"]
        XCTAssertTrue(send.isEnabled)
        send.tap()
        waitForComposer(composer) { $0.value as? String != final && abs($0.frame.height - emptyHeight) <= 2 }
    }

    private func waitForComposer(_ element: XCUIElement, until predicate: @escaping (XCUIElement) -> Bool) {
        let changed = XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in predicate(element) }, object: element
        )
        XCTAssertEqual(XCTWaiter.wait(for: [changed], timeout: 8), .completed)
    }

    func testClipsOnlySubmissionUsesSuggestAnEdit() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        XCTAssertEqual(send.label, "Send clips")
        send.tap()

        let user = app.staticTexts["You: Suggest an edit."]
        XCTAssertTrue(user.waitForExistence(timeout: 10))
    }

    /// KRI-211: one unreadable file must not hold the rest of the message hostage. The banner
    /// says it will be left out, Send stays enabled, and sending clears it.
    func testUnreadableAttachmentDoesNotBlockSend() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let banner = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@ OR label CONTAINS[c] %@", "won\u{2019}t be sent", "couldn\u{2019}t be")).firstMatch
        XCTAssertTrue(banner.waitForExistence(timeout: 8))
        XCTAssertEqual(banner.label, "1 file couldn’t be read and won’t be sent")
        XCTAssertTrue(app.buttons["Dismiss"].exists)

        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        XCTAssertTrue(send.isEnabled, "A failed attach must not disable Send")
        send.tap()

        XCTAssertTrue(app.staticTexts["You: Suggest an edit."].waitForExistence(timeout: 10))
        XCTAssertTrue(banner.waitForNonExistence(timeout: 5), "Sending clears that project's failures")
    }

    /// KRI-211: an upload that failed on the way (network) keeps its record so it can be retried, but it
    /// is not "in progress": Send stays enabled, and the banner says what happened, not "couldn't be read".
    func testFailedUploadWithRecordDoesNotBlockSendAndOffersRetry() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "record"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let banner = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@ OR label CONTAINS[c] %@", "couldn\u{2019}t upload", "couldn\u{2019}t be")).firstMatch
        XCTAssertTrue(banner.waitForExistence(timeout: 8))
        XCTAssertEqual(banner.label, "1 file couldn’t upload")
        XCTAssertFalse(banner.label.contains("read"))
        XCTAssertTrue(app.buttons["Retry"].exists)

        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        XCTAssertTrue(send.isEnabled, "A failed upload that still has its record must not disable Send")
        send.tap()
        XCTAssertTrue(app.staticTexts["You: Suggest an edit."].waitForExistence(timeout: 10))
    }

    /// KRI-1840: a full iPhone is named with what to do about it and a Retry, never as a file that "couldn't be read".
    func testAFullPhoneNamesTheStorageAndOffersRetry() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "full"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let banner = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", "low on storage")).firstMatch
        XCTAssertTrue(banner.waitForExistence(timeout: 8), app.debugDescription)
        XCTAssertTrue(banner.label.contains("This iPhone is low on storage"), banner.label)
        XCTAssertTrue(banner.label.contains("Free up space, then try again."), banner.label)
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "couldn’t be read")).firstMatch.exists)
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = "Full iPhone notice with Retry"
        attachment.lifetime = .keepAlways
        add(attachment)

        let retry = app.buttons["Retry"]
        XCTAssertTrue(retry.exists)
        retry.tap()

        XCTAssertTrue(banner.waitForNonExistence(timeout: 5), "the line goes once the file is being added again")
    }

    func testIncomingResponseDoesNotPullReaderFromScrolledHistory() {
        let app = sendMontageClipsWithLongHistory()

        // Send forces the conversation to the bottom first. Move away while the
        // delayed response is still in flight, then choose a row that is truly
        // visible after that gesture so LazyVStack has materialized it.
        let historyRows = app.staticTexts.matching(
            NSPredicate(format: "label CONTAINS 'Long conversation message number'")
        ).allElementsBoundByIndex
        app.scrollViews.firstMatch.swipeDown()
        XCTAssertTrue(app.buttons["chat-jump-to-latest"].waitForExistence(timeout: 3))
        guard let earlierReply = historyRows.first(where: { $0.isHittable }) else {
            XCTFail("Expected a long-history row to remain visible after scrolling up")
            return
        }
        let yBeforeResponse = earlierReply.frame.minY

        let response = app.staticTexts["Kria: Open on the laugh and keep the pacing quick."]
        // The reply is intentionally outside LazyVStack's visible region.
        // The persistent composer changes when the proposal projection arrives.
        let proposalArrived = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@", "Add instructions (optional)"),
            object: app.textFields["Message Kria"]
        )
        XCTAssertEqual(XCTWaiter.wait(for: [proposalArrived], timeout: 12), .completed)
        XCTAssertEqual(earlierReply.frame.minY, yBeforeResponse, accuracy: 2)

        app.buttons["chat-jump-to-latest"].tap()
        let latestDismissed = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == false"),
            object: app.buttons["chat-jump-to-latest"]
        )
        XCTAssertEqual(XCTWaiter.wait(for: [latestDismissed], timeout: 3), .completed)
        XCTAssertTrue(response.waitForExistence(timeout: 3))
        XCTAssertTrue(response.isHittable)
    }

    /// Long history and a slow reply: choose montage and send the clips, which scrolls the conversation to its end.
    private func sendMontageClipsWithLongHistory() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_LONG_HISTORY"] = "1"
        app.launchEnvironment["KRIA_CHAT_SLOW_CREATION"] = "1"
        app.launch()
        createFreshChat(in: app)
        let montage = app.buttons["format-montage"]
        // The format heading appears before the independent capabilities
        // request completes. Wait until this card accepts selection so the
        // fixture’s select_format action cannot be dropped while disabled.
        let formatReady = XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in montage.isEnabled && montage.isHittable },
            object: montage
        )
        XCTAssertEqual(XCTWaiter.wait(for: [formatReady], timeout: 5), .completed)
        // With long history, the card's accessibility center can sit behind
        // the composer even though its upper portion is hittable. Tap inside
        // the visible carousel, above the composer's 19pt surrounding padding.
        let cardFrame = montage.frame
        let historyFrame = app.scrollViews.firstMatch.frame
        let composerTop = app.buttons["chat-send-message"].frame.minY - 24
        let unobscuredHistory = CGRect(x: historyFrame.minX, y: historyFrame.minY,
            width: historyFrame.width, height: max(0, composerTop - historyFrame.minY))
        let visibleCard = cardFrame.intersection(app.scrollViews["format-carousel"].frame)
            .intersection(unobscuredHistory)
        guard !visibleCard.isNull, visibleCard.width >= 20, visibleCard.height >= 20 else {
            XCTFail("Expected a visible montage card area above the composer")
            return app
        }
        montage.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0))
            .withOffset(CGVector(dx: visibleCard.midX - cardFrame.minX,
                dy: visibleCard.minY + min(20, visibleCard.height / 2) - cardFrame.minY))
            .tap()

        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        return app
    }

    /// "Clean up speech and create" replaces the tall approval card with the render stage while the server has
    /// not queued the render yet (its decision writes only `approval_approved`). Failure modes pinned: the
    /// footage stage ("Add your footage") comes back for a poll or two; the viewport stays where the card's
    /// buttons were with the "Latest" pill up, so nothing of the conversation is on screen; the plan feed then
    /// lands below the fold.
    func testCleanUpSpeechApprovalShowsTheRenderStageAndKeepsTheConversationInView() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_SPEECH_CLEANUP"] = "choice"
        app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        // DirectionStage's own identifier is inherited by everything inside it, so the button is found by its words.
        let clean = app.buttons["Clean up speech and create"]
        XCTAssertTrue(clean.waitForExistence(timeout: 15), "the approval card offers the cleanup choice")

        // Read the card the way a creator does: scroll up past its buttons, then bring "Clean up" back into
        // view. On a card taller than the screen, "Keep original" and "I don’t want this plan" stay below it, so
        // the reader is still above the follow threshold and the "Latest" pill is up when the button is
        // tapped. Since KRI-1403 the card fits one screen (LongApprovalCardUITests pins that), so there is
        // nothing to scroll past and no pill: both layouts must end with the render stage in view.
        let history = app.scrollViews.firstMatch
        history.swipeDown()
        let pill = app.buttons["chat-jump-to-latest"]
        let readerWasAboveTheCard = pill.waitForExistence(timeout: 3)
        let composer = app.buttons["chat-send-message"]
        func cleanIsClear() -> Bool { clean.isHittable && clean.frame.maxY <= composer.frame.minY - 4 }
        // A swipe flings; drag by exactly what is needed so the buttons below "Clean up" stay off screen.
        for _ in 0..<8 where !cleanIsClear() {
            let needed = min(320, max(40, clean.frame.maxY - composer.frame.minY + 12))
            let from = history.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7))
            let to = from.withOffset(CGVector(dx: 0, dy: -needed))
            from.press(forDuration: 0.1, thenDragTo: to, withVelocity: .slow, thenHoldForDuration: 0.3)
        }
        XCTAssertTrue(cleanIsClear(), "Clean up must be on screen above the composer")
        if readerWasAboveTheCard {
            XCTAssertTrue(pill.exists, "precondition: the reader is above the card's buttons")
        }
        clean.tap()

        // The server still reports a plain draft for a poll or two after Create (its decision writes only
        // `approval_approved`): the footage stage must not come back in that window, and the render stage
        // must replace the card at once, in view, until the plan feed takes over.
        let footage = app.staticTexts["Add your footage"]
        let shaping = app.staticTexts["I’m shaping your video"]
        let feed = app.otherElements["plan-feed"]
        let settle = Date().addingTimeInterval(1.5)
        while Date() < settle {
            XCTAssertFalse(footage.exists, "the footage stage must not return after Create")
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        }
        XCTAssertTrue(eventually(timeout: 5) { shaping.exists || feed.exists }, "approving shows the render stage")
        let deadline = Date().addingTimeInterval(4)
        while Date() < deadline, !feed.exists {
            XCTAssertFalse(footage.exists, "the footage stage must not flash while the render is queued")
            // The feed can take over between the loop's check and this one; either is the right screen.
            XCTAssertTrue(shaping.exists || feed.exists, "the render stage stays until the plan feed takes over")
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        }
        XCTAssertTrue(eventually(timeout: 3) { !pill.exists }, "the conversation sits at its end, so no Latest pill")
        XCTAssertTrue(eventually(timeout: 3) { (shaping.exists && shaping.isHittable) || feed.exists },
                      "the render stage is in view, not below the fold")
        attach(app, "render-stage-after-cleanup-approval")

        // The queued render's live plan then lands in view, and the reader still follows the end.
        XCTAssertTrue(feed.waitForExistence(timeout: 30), "the plan feed follows the render stage")
        XCTAssertTrue(eventually(timeout: 5) { app.staticTexts["plan-feed.header"].isHittable }, "the plan feed is in view")
        XCTAssertFalse(pill.exists)
        attach(app, "plan-feed-after-cleanup-approval")
    }

    /// Mid-scroll, Latest sits centered 8pt above the 24pt paper scrim and never
    /// covers the composer. Attach, mic, and send stay 44pt targets.
    func testLatestPillIsCenteredAboveTheComposerAndDoesNotCoverIt() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2",
            "KRIA_CHAT_SEED_THREADS": "3",
            "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_VOICE_DICTATION": "1",
        ]
        app.launch()
        let field = app.textFields["Message Kria"]
        let composer = field.waitForExistence(timeout: 40) ? field : app.textViews["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5), app.debugDescription)
        app.scrollViews.firstMatch.swipeDown()
        let pill = app.buttons["chat-jump-to-latest"]
        XCTAssertTrue(pill.waitForExistence(timeout: 5), "scrolled away from the end, Latest is offered")
        XCTAssertEqual(pill.frame.midX, app.frame.midX, accuracy: 12, "Latest is centered, not trailing")
        XCTAssertGreaterThanOrEqual(pill.frame.height, 44)
        let send = app.buttons["chat-send-message"]
        let attach = app.buttons["chat-attach"]
        let mic = app.buttons["chat-dictate"]
        XCTAssertTrue(send.waitForExistence(timeout: 3))
        XCTAssertGreaterThanOrEqual(send.frame.width, 44)
        XCTAssertGreaterThanOrEqual(send.frame.height, 44)
        XCTAssertGreaterThanOrEqual(attach.frame.width, 44)
        XCTAssertGreaterThanOrEqual(attach.frame.height, 44)
        if mic.exists {
            XCTAssertGreaterThanOrEqual(mic.frame.width, 44)
            XCTAssertGreaterThanOrEqual(mic.frame.height, 44)
        }
        XCTAssertLessThanOrEqual(pill.frame.maxY, send.frame.minY - 4, "Latest never overlaps the composer")
        pill.tap()
        XCTAssertTrue(pill.waitForNonExistence(timeout: 5), "at rest the Latest pill leaves")
    }

    /// AX3 must keep +, mic, send, and Latest on screen without clipping the composer.
    func testComposerAndLatestStayOnScreenAtAX3() {
        let app = XCUIApplication()
        app.launchArguments = [
            "-ui-testing-chat", "-perf-reset",
            "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL",
        ]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2",
            "KRIA_CHAT_SEED_THREADS": "3",
            "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_VOICE_DICTATION": "1",
        ]
        app.launch()
        let field = app.textFields["Message Kria"]
        let composer = field.waitForExistence(timeout: 40) ? field : app.textViews["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5), app.debugDescription)
        app.scrollViews.firstMatch.swipeDown()
        let pill = app.buttons["chat-jump-to-latest"]
        XCTAssertTrue(pill.waitForExistence(timeout: 5))
        let window = app.windows.firstMatch.frame
        for id in ["chat-attach", "chat-dictate", "chat-send-message", "chat-jump-to-latest"] {
            let control = app.buttons[id]
            XCTAssertTrue(control.waitForExistence(timeout: 3), id)
            XCTAssertGreaterThanOrEqual(control.frame.width, 44, id)
            XCTAssertGreaterThanOrEqual(control.frame.height, 44, id)
            XCTAssertTrue(window.contains(control.frame), "\(id) stays on screen at AX3")
        }
        XCTAssertTrue(window.contains(composer.frame), "the composer stays on screen at AX3")
        XCTAssertLessThanOrEqual(pill.frame.maxY, app.buttons["chat-send-message"].frame.minY - 4)
    }

    func testTypedPromptAppearsBetweenMediaReceiptAndAssistantResponse() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let receipt = app.descendants(matching: .any)["chat-media-fixture-clip"]
        XCTAssertTrue(receipt.waitForExistence(timeout: 5))
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        XCTAssertEqual(composer.value as? String, "Add instructions (optional)")
        composer.tap()
        composer.typeText("Make it cinematic")
        let send = app.buttons["Send message"]
        XCTAssertTrue(send.waitForExistence(timeout: 3))
        send.tap()

        let user = app.staticTexts["You: Make it cinematic"]
        let assistant = app.staticTexts["Kria: Open on the laugh and keep the pacing quick."]
        XCTAssertTrue(user.waitForExistence(timeout: 10))
        XCTAssertTrue(assistant.waitForExistence(timeout: 10))
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", assistant.label)).count, 1)
        XCTAssertLessThan(receipt.frame.maxY, user.frame.minY)
        XCTAssertLessThan(user.frame.maxY, assistant.frame.minY)
    }

    // MARK: KRI-282 clip picker

    /// Runtime-v2 chat whose reply to "Send clips" is a clip question over four fixture clips
    /// (none has a cached thumbnail, so every tile uses the placeholder + "Clip N" fallback).
    private func launchClipQuestionFixture(capability: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_CLIP_QUESTION"] = capability
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        return app
    }

    /// A history shaped like the production Olympics thread (48 phone-proxy clips, the question newest, no
    /// suggestions). `thumbs` seeds cached posters for the first 24 so both tile states show.
    private func launchRealShapeHistory(thumbs: Bool = false, question: String = "history") -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_CLIP_QUESTION"] = question
        if thumbs { app.launchEnvironment["KRIA_CHAT_CLIP_THUMBS"] = "1" }
        app.launch()
        // Same drawer path as `createFreshChat`, for a seeded thread that is already past the format prompt.
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 3))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        return app
    }

    private static let realShapeIDs = (1...48).map { String(format: "analysis-proxy-ios-%08X-0000-4000-8000-%012X.mp4", $0, $0) }

    /// Optional review screenshots: `TEST_RUNNER_KRIA_SHOT_DIR=/path xcodebuild test ...`.
    private func shoot(_ app: XCUIApplication, _ name: String) {
        guard let dir = ProcessInfo.processInfo.environment["KRIA_SHOT_DIR"] else { return }
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        try? app.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: dir).appendingPathComponent("\(name).png"))
    }

    private func openRealShapePicker() -> XCUIApplication {
        let app = launchRealShapeHistory(thumbs: true)
        XCTAssertTrue(app.buttons["clip-choose"].waitForExistence(timeout: 20))
        app.buttons["clip-choose"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        return app
    }

    private func tileButton(_ app: XCUIApplication, _ n: Int) -> XCUIElement {
        app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[n])"]
    }

    /// The circle on a tile: picks or unpicks the clip without opening it.
    private func tickButton(_ app: XCUIApplication, _ n: Int) -> XCUIElement {
        app.buttons["clip-select-group:dodgeball-\(Self.realShapeIDs[n])"]
    }

    private func centre(_ element: XCUIElement) -> XCUICoordinate {
        element.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
    }

    private func selectedCount(_ app: XCUIApplication) -> String {
        app.descendants(matching: .any)["clip-count"].label
    }

    /// KRI-282 follow-up: press-and-slide selects (or deselects, by the first tile) every tile it crosses, while
    /// the tile's circle still picks one clip and a tap still opens the clip.
    func testClipPickerSlideAcrossTilesSelectsDeselectsAndKeepsCircleAndTapToWatch() {
        let app = openRealShapePicker()
        XCTAssertTrue(tileButton(app, 2).waitForExistence(timeout: 5))
        XCTAssertEqual(selectedCount(app), "0 of 48 selected")
        // Slide across the first row from an unselected tile: selects 1-3.
        centre(tileButton(app, 0)).press(forDuration: 0.1, thenDragTo: centre(tileButton(app, 2)))
        XCTAssertTrue(eventually { selectedCount(app) == "3 of 48 selected" }, selectedCount(app))
        XCTAssertEqual(tileButton(app, 1).value as? String, "Selected")
        shoot(app, "4-slide-selected-row")
        // Starting on a SELECTED tile flips the mode: sliding 2 -> 3 deselects both.
        centre(tileButton(app, 1)).press(forDuration: 0.1, thenDragTo: centre(tileButton(app, 2)))
        _ = eventually { selectedCount(app) == "1 of 48 selected" }
        shoot(app, "4b-after-deselect-slide")
        XCTAssertEqual(selectedCount(app), "1 of 48 selected", (0...3).map { "\($0):\(tileButton(app, $0).value as? String ?? "?")" }.joined(separator: " "))
        XCTAssertEqual(tileButton(app, 0).value as? String, "Selected")
        XCTAssertEqual(tileButton(app, 2).value as? String, "Not selected")
        // A slide never leaves the sheet in a half state: the circle still toggles a single tile.
        tickButton(app, 4).tap()
        XCTAssertEqual(selectedCount(app), "2 of 48 selected")
        // A tap opens the clip and does not select it.
        tileButton(app, 5).tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-preview-title"].waitForExistence(timeout: 5))
        app.buttons["clip-preview-close"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-count"].waitForExistence(timeout: 5))
        XCTAssertEqual(selectedCount(app), "2 of 48 selected")
        // The structured answer is still the candidate-ordered set.
        XCTAssertTrue(app.buttons["clip-done"].isEnabled)
    }

    /// A vertical drag scrolls (selects nothing); a slide that ends at the bottom edge auto-scrolls the grid and
    /// keeps selecting the tiles that pass under the finger.
    func testClipPickerSlideNearBottomEdgeAutoScrollsAndVerticalDragStillScrolls() {
        let app = openRealShapePicker()
        let grid = app.descendants(matching: .any)["clip-grid"]
        XCTAssertTrue(grid.waitForExistence(timeout: 5))
        XCTAssertTrue(tileButton(app, 0).waitForExistence(timeout: 5))
        // Vertical swipe scrolls and selects nothing.
        let firstBefore = tileButton(app, 0).frame.minY
        let gridFrame = grid.frame
        let top = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: gridFrame.midX + 60, dy: gridFrame.maxY - 80))
        let bottomUp = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: gridFrame.midX + 60, dy: gridFrame.minY + 80))
        top.press(forDuration: 0.05, thenDragTo: bottomUp, withVelocity: .slow, thenHoldForDuration: 0.1)
        XCTAssertEqual(selectedCount(app), "0 of 48 selected", "a vertical drag must scroll, not select")
        shoot(app, "5a-after-vertical")
        XCTAssertTrue(eventually { tileButton(app, 0).frame.minY < firstBefore - 40 }, "grid scrolled \(firstBefore) -> \(tileButton(app, 0).frame.minY)")
        bottomUp.press(forDuration: 0.05, thenDragTo: top, withVelocity: .slow, thenHoldForDuration: 0.1)
        XCTAssertEqual(selectedCount(app), "0 of 48 selected")
        // Slide sideways in the bottom edge zone and hold there: the grid auto-scrolls to the end.
        let frame = grid.frame
        let y = frame.maxY - 24
        let origin = app.coordinate(withNormalizedOffset: .zero)
        let start = origin.withOffset(CGVector(dx: frame.minX + 40, dy: y))
        let finish = origin.withOffset(CGVector(dx: frame.maxX - 30, dy: y))
        start.press(forDuration: 0.1, thenDragTo: finish, withVelocity: .slow, thenHoldForDuration: 6)
        shoot(app, "5-slide-autoscroll")
        XCTAssertTrue(eventually { self.selectedCount(app) != "0 of 48 selected" })
        let count = Int(selectedCount(app).split(separator: " ").first ?? "0") ?? 0
        XCTAssertGreaterThan(count, 8, "auto-scroll kept selecting as rows passed under the finger: \(count)")
        // The hold outlasts the grid at any redraw speed (KRI-1602). The finger rests on the last column, so every
        // row that passed under it has that column's clip selected, down to the last one.
        XCTAssertTrue(tileButton(app, 47).exists, "the grid scrolled to its last row")
        for n in [47, 44, 41, 38, 35] where tileButton(app, n).exists {
            XCTAssertEqual(tileButton(app, n).value as? String, "Selected", "clip \(n + 1): no row passes under the finger unseen")
        }
    }

    /// KRI-693: a Visuals photo in the picker shows its thumbnail and reads as a photo in the chat's language,
    /// while the chat clips beside it stay "Clip N".
    func testPickerShowsAVisualsPhotoWithItsThumbnailAndAPhotoName() {
        let app = launchRealShapeHistory(thumbs: true, question: "photo")
        XCTAssertTrue(app.descendants(matching: .any)["clip-card"].waitForExistence(timeout: 20))
        app.buttons["clip-choose"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        let photoID = "asset-d9627a79-b228-4db0-9cbb-201f6f921bb2"
        let photo = app.buttons["clip-thumb-group:dodgeball-\(photoID)"]
        XCTAssertTrue(photo.waitForExistence(timeout: 5))
        XCTAssertEqual(photo.label, "Fotoğraf 1")
        XCTAssertEqual(app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[0])"].label, "Clip 1", "chat clips are unchanged")
        // The thumbnail arrives from Visuals; until it does the tile is a placeholder named like the photo.
        let placeholder = app.descendants(matching: .any)["clip-placeholder-\(photoID)"]
        let loaded = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: placeholder)
        XCTAssertEqual(XCTWaiter.wait(for: [loaded], timeout: 15), .completed, "the photo never got its thumbnail")
        shoot(app, "kri693-photo-tile")
    }

    /// KRI-282 root-cause pin: the production-shaped question must always produce the card, never just text.
    func testRealShapeHistoryShowsClipQuestionCardAndOpensTheGridSheet() {
        let app = launchRealShapeHistory(thumbs: true)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Tap the clips that do")).firstMatch.waitForExistence(timeout: 20))
        XCTAssertTrue(app.descendants(matching: .any)["clip-card"].waitForExistence(timeout: 10), "question text shown but no picker")
        XCTAssertEqual(app.staticTexts["clip-progress-group:dodgeball"].label, "0 of 48 selected")
        shoot(app, "1-chat-card")
        app.buttons["clip-choose"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        let first = app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[0])"]
        XCTAssertTrue(first.waitForExistence(timeout: 5))
        XCTAssertEqual(first.value as? String, "Not selected")
        tickButton(app, 0).tap()
        XCTAssertEqual(first.value as? String, "Selected")
        shoot(app, "2a-sheet-open")
        tickButton(app, 1).tap()
        XCTAssertEqual(app.descendants(matching: .any)["clip-count"].label, "2 of 48 selected")
        shoot(app, "2-sheet-selected")
        // A tile with a cached poster has no placeholder.
        XCTAssertFalse(app.descendants(matching: .any)["clip-placeholder-\(Self.realShapeIDs[0])"].exists)
        // 1-24 have cached posters; 25+ do not. Scroll the grid until a placeholder tile appears, then back.
        let thumbGrid = app.scrollViews["clip-grid"].firstMatch
        let placeholder = app.descendants(matching: .any)["clip-placeholder-\(Self.realShapeIDs[30])"]
        for _ in 0..<8 where !placeholder.exists { thumbGrid.swipeUp() }
        XCTAssertTrue(placeholder.exists, "a clip with no cached poster is a labelled placeholder")
        XCTAssertEqual(app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[30])"].label, "Clip 31")
        shoot(app, "5-placeholders")
        let tileTwo = app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[2])"]
        for _ in 0..<12 where !tileTwo.isHittable { thumbGrid.swipeDown() }
        // Select all / Clear.
        app.buttons["clip-select-all"].tap()
        XCTAssertEqual(app.descendants(matching: .any)["clip-count"].label, "48 of 48 selected")
        app.buttons["clip-clear"].tap()
        XCTAssertEqual(app.descendants(matching: .any)["clip-count"].label, "0 of 48 selected")
        XCTAssertFalse(app.buttons["clip-done"].isEnabled, "needs a decision")
        // A tap opens the pager at that clip; swipe sideways moves through the same list.
        app.buttons["clip-thumb-group:dodgeball-\(Self.realShapeIDs[2])"].tap()
        let title = app.descendants(matching: .any)["clip-preview-title"]
        XCTAssertTrue(title.waitForExistence(timeout: 5))
        XCTAssertEqual(title.label, "Clip 3 of 48")
        shoot(app, "3-preview-pager")
        app.descendants(matching: .any)["clip-preview-pager"].swipeLeft()
        XCTAssertTrue(eventually { title.label == "Clip 4 of 48" })
        shoot(app, "3b-preview-next")
        XCTAssertEqual(app.buttons["clip-preview-toggle"].value as? String, "Not selected", "the button follows the clip shown")
        // "Use this clip" picks the clip being shown and goes back to the grid.
        app.buttons["clip-preview-toggle"].tap()
        XCTAssertTrue(title.waitForNonExistence(timeout: 5))
        XCTAssertTrue(app.descendants(matching: .any)["clip-count"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.descendants(matching: .any)["clip-count"].label, "1 of 48 selected", "selecting from the preview counts")
        XCTAssertEqual(tileButton(app, 3).value as? String, "Selected", "the clip that was shown is the one picked")
        let done = app.buttons["clip-done"]
        XCTAssertTrue(done.isEnabled)
        done.tap()
        // Collapsed: "Dodgeball: 1 clip" (the structured answer went out as the user's message).
        XCTAssertTrue(app.descendants(matching: .any)["clip-card-answered"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["clip-choose"].exists)
        shoot(app, "4-collapsed")
    }

    func testClipPickerSelectsClipsAndSendsStructuredAnswerWithMissingThumbnailFallback() {
        let app = launchClipQuestionFixture(capability: "1")
        let card = app.descendants(matching: .any)["clip-card"]
        XCTAssertTrue(card.waitForExistence(timeout: 15))
        XCTAssertEqual(app.staticTexts["clip-progress-dodgeball"].label, "Dodgeball · 1 of 3 selected", "the suggestion counts")
        app.buttons["clip-choose"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        // Missing thumbnail cache: placeholder tile labelled "Clip N", never a blank or a crash.
        let suggested = app.buttons["clip-thumb-dodgeball-fixture-clip-2"]
        XCTAssertTrue(suggested.waitForExistence(timeout: 3))
        XCTAssertTrue(suggested.label.hasPrefix("Clip 2"))
        XCTAssertEqual(suggested.value as? String, "Selected", "suggested clips start ticked")
        let first = app.buttons["clip-thumb-dodgeball-fixture-clip"]
        let firstCircle = app.buttons["clip-select-dodgeball-fixture-clip"]
        firstCircle.tap()
        XCTAssertEqual(first.value as? String, "Selected")
        firstCircle.tap()
        XCTAssertEqual(first.value as? String, "Not selected", "tapping twice unselects")
        firstCircle.tap()
        // Second group via the segmented control.
        app.segmentedControls["clip-category-picker"].buttons.element(boundBy: 1).tap()
        let football = app.buttons["clip-select-football-fixture-clip-4"]
        XCTAssertTrue(football.waitForExistence(timeout: 3))
        football.tap()
        XCTAssertTrue(app.buttons["clip-done"].isEnabled)
        app.buttons["clip-done"].tap()
        XCTAssertTrue(app.staticTexts["You: Dodgeball: clips 1, 2. Football: clip 4"].waitForExistence(timeout: 10))
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "dodgeball=fixture-clip+fixture-clip-2;football=fixture-clip-4")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "server received the structured clip_selection")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "skipped[false]")).firstMatch.exists)
        // Answered: the card collapses to a read-only summary.
        XCTAssertTrue(app.descendants(matching: .any)["clip-card-answered"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.descendants(matching: .any)["clip-card-answered"].label, "Dodgeball: 2 clips · Football: 1 clip")
        XCTAssertFalse(app.buttons["clip-choose"].exists)
    }

    /// Two questions in one picker: while another question is still unanswered the main button says Next and
    /// moves there without sending; the last answer sends both on one turn. Done never sends half an answer.
    func testTwoQuestionPickerNextShowsTheSecondQuestionAndDoneSendsBoth() {
        let app = launchClipQuestionFixture(capability: "1")
        XCTAssertTrue(app.buttons["clip-choose"].waitForExistence(timeout: 15))
        let sent = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "You:"))
        let sentBefore = sent.count
        app.buttons["clip-choose"].tap()
        let main = app.buttons["clip-done"]
        XCTAssertTrue(main.waitForExistence(timeout: 5))
        // The suggestion already answers the first question, so the button moves on instead of sending.
        XCTAssertEqual(main.label, "Next")
        XCTAssertTrue(main.isEnabled)
        let title = app.staticTexts["clip-sheet-title"]
        XCTAssertEqual(title.label, "Which clips are Dodgeball?")
        attachScreenshot(app, "two-questions-next")
        main.tap()
        XCTAssertTrue(eventually { title.label == "Which clips are Football?" }, title.label)
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].exists, "Next keeps the picker open")
        XCTAssertEqual(sent.count, sentBefore, "Next sends nothing")
        XCTAssertFalse(main.isEnabled, "the second question still needs an answer")
        // Going back to the first question by its tab still offers Next, never a half-answer Done.
        app.segmentedControls["clip-category-picker"].buttons.element(boundBy: 0).tap()
        XCTAssertTrue(eventually { title.label == "Which clips are Dodgeball?" }, title.label)
        XCTAssertEqual(main.label, "Next")
        main.tap()
        XCTAssertTrue(eventually { title.label == "Which clips are Football?" }, title.label)
        app.buttons["clip-select-football-fixture-clip-4"].tap()
        XCTAssertEqual(main.label, "Done")
        attachScreenshot(app, "two-questions-done")
        main.tap()
        XCTAssertTrue(app.staticTexts["You: Dodgeball: clip 2. Football: clip 4"].waitForExistence(timeout: 10))
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "answers[dodgeball=fixture-clip-2;football=fixture-clip-4]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "one turn carried both answers")
        XCTAssertEqual(sent.count, sentBefore + 1, "one message for both questions")
    }

    /// Leverkusen M2: the second question came pre-ticked (one of the two clips it needed). Answering the first one
    /// turned the button straight into Done, which sent the unseen pre-tick. A pre-ticked question is only done once
    /// the creator has seen it, so Next shows it first and the pre-tick can still be corrected.
    func testPreTickedSecondQuestionIsShownBeforeDoneAndCanBeCorrected() {
        let app = launchClipQuestionFixture(capability: "later-suggested")
        XCTAssertTrue(app.buttons["clip-choose"].waitForExistence(timeout: 15))
        let sent = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "You:"))
        let sentBefore = sent.count
        app.buttons["clip-choose"].tap()
        let main = app.buttons["clip-done"]
        XCTAssertTrue(main.waitForExistence(timeout: 5))
        let title = app.staticTexts["clip-sheet-title"]
        XCTAssertEqual(title.label, "Which clips are Dodgeball?")
        XCTAssertFalse(main.isEnabled, "the first question has no suggestion and needs an answer")
        app.buttons["clip-select-dodgeball-fixture-clip"].tap()
        XCTAssertEqual(main.label, "Next", "the pre-ticked second question has not been shown yet")
        attachScreenshot(app, "pre-ticked-second-next")
        main.tap()
        XCTAssertTrue(eventually { title.label == "Which clips are Football?" }, title.label)
        XCTAssertEqual(sent.count, sentBefore, "Next sends nothing")
        XCTAssertEqual(app.buttons["clip-thumb-football-fixture-clip-4"].value as? String, "Selected", "the pre-tick is shown")
        XCTAssertEqual(main.label, "Done")
        // The suggestion only had one of the two clips; the creator adds the other before sending.
        app.buttons["clip-select-football-fixture-clip-3"].tap()
        XCTAssertEqual(app.descendants(matching: .any)["clip-count"].label, "2 of 2 selected")
        attachScreenshot(app, "pre-ticked-second-corrected")
        main.tap()
        XCTAssertTrue(app.staticTexts["You: Dodgeball: clip 1. Football: clips 3, 4"].waitForExistence(timeout: 10))
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "answers[dodgeball=fixture-clip;football=fixture-clip-3+fixture-clip-4]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "one turn carried the corrected second answer")
        XCTAssertEqual(sent.count, sentBefore + 1, "one message for both questions")
    }

    /// A tap opens the clip full screen and playing, without picking it; "Use this clip" picks the clip being shown
    /// and goes back to the grid; the circle on a tile picks without opening anything.
    func testTappingAClipOpensItPlayingAndUseThisClipPicksIt() {
        let app = launchClipQuestionFixture(capability: "1")
        XCTAssertTrue(app.buttons["clip-choose"].waitForExistence(timeout: 15))
        app.buttons["clip-choose"].tap()
        let count = app.descendants(matching: .any)["clip-count"]
        XCTAssertTrue(count.waitForExistence(timeout: 5))
        XCTAssertEqual(count.label, "1 of 3 selected")
        let first = app.buttons["clip-thumb-dodgeball-fixture-clip"]
        first.tap()
        let title = app.descendants(matching: .any)["clip-preview-title"]
        XCTAssertTrue(title.waitForExistence(timeout: 5), "a tap opens the clip")
        XCTAssertTrue(title.label.hasPrefix("Clip 1 of"), title.label)
        // fixture-clip has a local original: its video is on screen (the mute control only shows on a video).
        XCTAssertTrue(app.buttons["clip-preview-mute"].waitForExistence(timeout: 10), "the clip plays")
        attachScreenshot(app, "tap-to-watch-playing")
        let use = app.buttons["clip-preview-toggle"]
        XCTAssertEqual(use.label, "Use this clip")
        XCTAssertEqual(use.value as? String, "Not selected", "opening a clip does not pick it")
        use.tap()
        XCTAssertTrue(title.waitForNonExistence(timeout: 5), "Use this clip goes back to the grid")
        XCTAssertEqual(count.label, "2 of 3 selected")
        XCTAssertEqual(first.value as? String, "Selected")
        // The circle picks and unpicks without opening the clip.
        let thirdCircle = app.buttons["clip-select-dodgeball-fixture-clip-3"]
        thirdCircle.tap()
        XCTAssertEqual(count.label, "3 of 3 selected")
        XCTAssertFalse(title.exists, "the circle never opens the clip")
        thirdCircle.tap()
        XCTAssertEqual(count.label, "2 of 3 selected")
        // A picked clip opens as picked; the button then removes it and stays on the clip.
        app.buttons["clip-thumb-dodgeball-fixture-clip-2"].tap()
        XCTAssertTrue(title.waitForExistence(timeout: 5))
        XCTAssertEqual(use.value as? String, "Selected")
        // fixture-clip-2 is not on this device: its poster and a note, never a blank page.
        XCTAssertTrue(app.staticTexts["clip-preview-not-on-device"].waitForExistence(timeout: 5))
        use.tap()
        XCTAssertEqual(use.value as? String, "Not selected")
        XCTAssertTrue(title.exists, "removing a clip keeps it open")
        app.buttons["clip-preview-close"].tap()
        XCTAssertTrue(title.waitForNonExistence(timeout: 5))
        XCTAssertEqual(count.label, "1 of 3 selected")
    }

    // MARK: reply UX: answer chips + one receipt

    private func launchReplyFixture(_ mode: String, extraArguments: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"] + extraArguments
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_REPLY_FIXTURE"] = mode
        // The tapped answer block spins while its message is pending; a running spinner keeps XCUITest from idling.
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        return app
    }

    private func attachScreenshot(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name; shot.lifetime = .keepAlways; add(shot)
    }

    /// A question that offers answers shows them as stacked blocks plus "Type my own"; a block sends its exact text as
    /// an ordinary message, "Type my own" only opens the composer, and an answered question leaves no blocks behind.
    func testReplyOptionChipsSendTheTappedLabelAndOtherOnlyFocusesTheComposer() {
        let app = launchReplyFixture("options")
        let first = app.buttons["reply-option-0"], second = app.buttons["reply-option-1"], third = app.buttons["reply-option-2"]
        let other = app.buttons["answer-type-my-own"]
        XCTAssertTrue(second.waitForExistence(timeout: 15))
        XCTAssertEqual(first.label, "About 1 second")
        XCTAssertEqual(second.label, "About 0.8 seconds")
        XCTAssertEqual(third.label, "About 0.5 seconds")
        XCTAssertEqual(other.label, "Type my own")
        for chip in [first, second, third, other] { assertTouchTarget(chip.frame.height, chip.identifier) }
        // The prose above the chips is unchanged (old builds rely on it).
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria: The clips are about 1.3 seconds each")).firstMatch.exists)
        attachScreenshot(app, "reply-option-chips")

        // "Type my own": the creator is put in the composer, and nothing is sent.
        // A message sent here would be answered by the fixture, which repeats the question: count those replies rather
        // than "You:" bubbles, because the transcript is lazy and opening the keyboard can scroll older bubbles into view.
        let questionReplies = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria: The clips are about 1.3 seconds each"))
        let repliesBefore = questionReplies.count
        XCTAssertGreaterThan(repliesBefore, 0)
        other.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "Type my own focuses the composer")
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        XCTAssertEqual(questionReplies.count, repliesBefore, "Type my own must not send a message")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "reply[Type my own]")).firstMatch.exists)
        XCTAssertFalse(app.staticTexts["You: Type my own"].exists)
        XCTAssertTrue(second.exists, "The question is still open")
        attachScreenshot(app, "reply-option-other-composer-focused")

        // A chip sends exactly its label, as plain text.
        tapEmptyHeader(in: app)
        XCTAssertTrue(app.keyboards.firstMatch.waitForNonExistence(timeout: 3))
        // The chat rests at its end, which can leave the chips under the header: KRI-1952's Year recap row put
        // reply-option-1 at 30–78 pt, under a header that ends near 106 pt.
        scrollIntoView(second, in: app)

        // "View question" brings the creator back to the question from the end of the chat, where Latest returns.
        let latest = app.buttons["chat-jump-to-latest"]
        if latest.exists {
            latest.tap()
            XCTAssertTrue(latest.waitForNonExistence(timeout: 5), "Latest goes back to the end of the chat")
        }
        let viewQuestion = app.buttons["chat-answering-question"]
        XCTAssertTrue(viewQuestion.exists, "Type my own leaves View question in the composer")
        XCTAssertEqual(viewQuestion.label, "View question")
        let atTheEnd = chatState(of: second, in: app)
        viewQuestion.tap()
        let revealed = eventually(timeout: 5) { isFullyVisibleInChat(second, in: app) } && holdsStill(second)
            && isFullyVisibleInChat(second, in: app)
        XCTAssertTrue(revealed, "View question shows the answers in full. At the end: \(atTheEnd). After: \(chatState(of: second, in: app))")

        // The revealed chip is sent exactly once. What the tap saw is kept, so a tap that sends nothing can be told
        // apart from a chip that was covered, disabled or still moving.
        let chatBefore = app.settledChatOrder(timeout: 0)
        XCTAssertFalse(chatBefore.contains("You: About 0.8 seconds"), "nothing was sent before the tap: \(chatBefore)")
        let beforeTap = chatState(of: second, in: app)
        let note = XCTAttachment(string: "before the tap: \(beforeTap)\nchat: \(chatBefore)")
        note.name = "reply-option-before-tap"; note.lifetime = .keepAlways; add(note)
        attachScreenshot(app, "reply-option-revealed-by-view-question")
        second.tap()
        let sent = app.staticTexts["You: About 0.8 seconds"].waitForExistence(timeout: 10)
        if !sent { attachScreenshot(app, "reply-option-tap-sent-nothing") }
        XCTAssertTrue(sent, "the tapped chip is sent. Before the tap: \(beforeTap). Now: \(chatState(of: second, in: app)); "
                          + "keyboard \(app.keyboards.firstMatch.exists); chat \(app.settledChatOrder(timeout: 0))")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "reply[About 0.8 seconds]")).firstMatch
            .waitForExistence(timeout: 10), "the server received the chip text as the message")
        // Answered: no tappable chips remain in the history.
        XCTAssertTrue(app.buttons["reply-option-1"].waitForNonExistence(timeout: 5))
        XCTAssertFalse(app.buttons["answer-type-my-own"].exists)
        let chatAfter = app.settledChatOrder(timeout: 6)
        XCTAssertEqual(chatAfter.filter { $0 == "You: About 0.8 seconds" }.count, 1, "one sent message with the tapped label: \(chatAfter)")
        XCTAssertEqual(chatAfter.filter { $0.hasPrefix("Kria: ") && $0.contains("reply[About 0.8 seconds]") }.count, 1,
                       "the server received it once: \(chatAfter)")
    }

    /// After an edit the result is said once: a short lead, then one static row per ask with its reason
    /// already visible, and the request text appears a single time.
    func testReplyWithReceiptsShowsOneLeadAndStaticRowsOnce() {
        let app = launchReplyFixture("receipts")
        XCTAssertTrue(app.staticTexts["Kria: I did 1 of your 2 asks."].waitForExistence(timeout: 20))
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Couldn't: End on a drone shot")).count, 0,
                       "The long prose is replaced by the lead")
        func row(_ id: String) -> XCUIElement { app.descendants(matching: .any)["requirement-chip-\(id)"].firstMatch }
        let done = row("req-length"), couldNot = row("req-drone")
        XCTAssertTrue(done.waitForExistence(timeout: 10))
        func waitForLabel(_ element: XCUIElement, _ label: String) {
            let settled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", label), object: element)
            XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 10), .completed, "\(element.identifier) label: \(element.label)")
        }
        // The reason is visible with no tap.
        waitForLabel(done, "Done: Make the clips about 0.8 seconds. Set 11 clips to 0.8s; Video length 45.64s → 39.78s")
        waitForLabel(couldNot, "Couldn’t do: End on a drone shot. None of your clips is aerial footage.")
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "requirement-chip-")).count, 0, "no pills")
        for request in ["Make the clips about 0.8 seconds", "End on a drone shot"] {
            // XCUITest also lists a row's inner text as its own element; what matters is that the request is
            // named in exactly one receipt row and no longer in the assistant's own text.
            let rows = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@ AND label CONTAINS %@", "requirement-chip-", request))
            XCTAssertEqual(rows.count, 1, "\(request) is named in exactly one receipt row")
            XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@ AND label CONTAINS %@", "Kria:", request)).count, 0,
                           "\(request) is not repeated in the reply prose")
        }
        let also = app.staticTexts["requirement-also-changed"]
        scrollIntoView(also, in: app)
        XCTAssertEqual(also.label, "Also: Retimed the title (0–4.3s → 3–7.3s)")
        attachScreenshot(app, "receipt-lead-and-rows")
    }

    /// One ask: the creator's own message is right above, so the row is just the outcome and the reason.
    func testReplyWithOneReceiptShowsNoRequestTitle() {
        let app = launchReplyFixture("receipt-single")
        XCTAssertTrue(app.staticTexts["Kria: Done."].waitForExistence(timeout: 20))
        let done = app.descendants(matching: .any)["requirement-chip-req-length"].firstMatch
        XCTAssertTrue(done.waitForExistence(timeout: 10))
        XCTAssertEqual(done.label, "Done: Set 11 clips to 0.8s; Video length 45.64s → 39.78s")
        XCTAssertEqual(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "Make the clips about 0.8 seconds")).count, 0)
        attachScreenshot(app, "receipt-single-row")
    }

    /// No `reply_lead` (an older server, or a review turn whose prose still lists the reasons): the prose
    /// is shown as before and the rows are only outcome + request, never a second copy of the reasons.
    func testReplyWithReceiptsButNoLeadKeepsTheProseAndShowsTitleOnlyRows() {
        let app = launchReplyFixture("receipts-no-lead")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Couldn't: End on a drone shot")).firstMatch
            .waitForExistence(timeout: 20), "the full prose is still the message")
        func row(_ id: String) -> XCUIElement { app.descendants(matching: .any)["requirement-chip-\(id)"].firstMatch }
        let done = row("req-length"), couldNot = row("req-drone")
        XCTAssertTrue(done.waitForExistence(timeout: 10))
        func waitForLabel(_ element: XCUIElement, _ label: String) {
            let settled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", label), object: element)
            XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 10), .completed, "\(element.identifier) label: \(element.label)")
        }
        waitForLabel(done, "Done: Make the clips about 0.8 seconds")
        waitForLabel(couldNot, "Couldn’t do: End on a drone shot")
        XCTAssertFalse(app.staticTexts["requirement-also-changed"].exists, "the prose already says what else changed")
    }

    /// A render-ready review keeps its complete prose when it has no short lead. Its rows only
    /// supplement facts that prose did not name, so an unchecked hook never appears twice.
    func testRenderReviewShowsEachCheckedAndUncheckedFactOnce() {
        let app = launchReplyFixture("review-no-lead")
        let review = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria: - Done: Keep the London skyline shot"))
        XCTAssertTrue(review.firstMatch.waitForExistence(timeout: 20))
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label == %@", "Kria: Have a look at these in the video.")).firstMatch.exists)
        XCTAssertFalse(app.staticTexts["I can't verify this one automatically yet."].exists)
        for request in ["Must visit night out spot in London", "Keep the crowd noise low", "Keep the London skyline shot"] {
            XCTAssertEqual(
                app.descendants(matching: .any).matching(
                    NSPredicate(format: "identifier BEGINSWITH %@ AND label CONTAINS %@", "requirement-chip-", request)
                ).count,
                0,
                "The review prose names \(request) once."
            )
            XCTAssertEqual(
                app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@ AND label CONTAINS %@", "Kria:", request)).count,
                1,
                "The substantive review retains \(request)."
            )
        }
        attachScreenshot(app, "render-review-deduplicated")
    }

    /// A collapsed reply (`reply_lead` + `reply_details`): the lead and the Couldn't row are visible, the Done row,
    /// the sourced line and the note sit behind "Details · N", collapsed until tapped. The asks Kria could not check
    /// ("Have a look at these") are nowhere in the chat, folded or not (#2798).
    func testCollapsedReplyShowsTheLeadAndKeepsTheRestBehindDetails() {
        let app = launchReplyFixture("review-details")
        XCTAssertTrue(app.staticTexts["Kria: I did 1 of your 4 asks."].waitForExistence(timeout: 20))
        attachScreenshot(app, "collapsed-reply-collapsed")

        let toggle = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "reply-details-toggle-")).firstMatch
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        scrollIntoView(toggle, in: app)
        // 1 Done row + 1 sourced line + 1 note line. The server's 2 "look" lines are not counted.
        XCTAssertEqual(toggle.label, "Details · 3")
        XCTAssertEqual(toggle.value as? String, "Collapsed")

        func row(_ id: String) -> XCUIElement { app.descendants(matching: .any)["requirement-chip-\(id)"].firstMatch }
        XCTAssertTrue(row("req-drone").waitForExistence(timeout: 10), "a Couldn't row never waits behind a tap")
        XCTAssertTrue(app.descendants(matching: .any)["reply-detail-heads_up"].firstMatch.exists, "a heads-up is never behind a tap")
        XCTAssertFalse(row("req-skyline").exists, "a Done row is behind Details")
        XCTAssertFalse(row("req-hook").exists)
        func assertUncheckedAsksAreNotListed(_ moment: String) {
            XCTAssertFalse(app.descendants(matching: .any)["reply-detail-look"].exists, "no Have a look block, \(moment)")
            for ask in ["Must visit night out spot in London", "Keep the crowd noise low"] {
                XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", ask)).count, 0, "\(ask) is not listed, \(moment)")
            }
        }
        assertUncheckedAsksAreNotListed("collapsed")
        XCTAssertFalse(app.descendants(matching: .any)["reply-detail-sourced"].exists)

        toggle.tap()
        XCTAssertEqual(toggle.value as? String, "Expanded")
        XCTAssertTrue(row("req-skyline").waitForExistence(timeout: 5))
        for kind in ["sourced", "note"] {
            let section = app.descendants(matching: .any)["reply-detail-\(kind)"].firstMatch
            // The transcript is lazy: a block below the fold is not built until it is scrolled near.
            for _ in 0..<6 where !section.exists {
                app.descendants(matching: .any)["Conversation history"].firstMatch.swipeUp(velocity: .slow)
            }
            XCTAssertTrue(section.waitForExistence(timeout: 5), "\(kind) block is inside Details")
        }
        // An ask Kria could not check has no row either, and a receipt the server folded into another row has no
        // row of its own.
        assertUncheckedAsksAreNotListed("expanded")
        XCTAssertFalse(row("req-hook").exists)
        XCTAssertFalse(row("req-crowd").exists)
        XCTAssertFalse(row("req-hook-part").exists)
        attachScreenshot(app, "collapsed-reply-expanded")

        toggle.tap()
        XCTAssertEqual(toggle.value as? String, "Collapsed")
        XCTAssertFalse(row("req-skyline").exists)
    }

    /// At the largest accessibility text size the toggle keeps its label and 44 pt target, and the lead
    /// and the Couldn't row still wrap instead of clipping.
    func testCollapsedReplyAtAccessibilityTextSize() {
        let app = launchReplyFixture("review-details", extraArguments: ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"])
        XCTAssertTrue(app.staticTexts["Kria: I did 1 of your 4 asks."].waitForExistence(timeout: 20))
        let toggle = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "reply-details-toggle-")).firstMatch
        for _ in 0..<6 where !toggle.exists { app.descendants(matching: .any)["Conversation history"].firstMatch.swipeUp(velocity: .slow) }
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        scrollIntoView(toggle, in: app)
        XCTAssertEqual(toggle.label, "Details · 3")
        XCTAssertGreaterThanOrEqual(toggle.frame.height, 44)
        XCTAssertLessThanOrEqual(toggle.frame.maxX, app.frame.maxX)
        attachScreenshot(app, "collapsed-reply-accessibility-xxxl")
    }

    // MARK: one reply, two questions (KRI-802)

    private func launchQuestionBatchFixture() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_QUESTION_BATCH"] = "1"
        // The tapped answer block spins while its message is pending; a running spinner keeps XCUITest from idling.
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        return app
    }

    /// The Don Julio first reply: the title wording card and the clip picker in one message. The first answer is
    /// held (nothing is sent, the card says what is next); the second sends BOTH on one turn, so the creator waits
    /// for one re-plan instead of two.
    func testTitleCardAndClipPickerInOneReplyGoOutOnOneTurn() {
        let app = launchQuestionBatchFixture()
        let approve = app.buttons["choice-option-approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 15))
        let choose = app.buttons["clip-choose"]
        XCTAssertTrue(choose.exists)
        XCTAssertLessThan(approve.frame.minY, choose.frame.minY, "the cards follow the reply: title first, then clips")
        let sent = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "You:"))
        let sentBefore = sent.count
        approve.tap()
        XCTAssertTrue(app.staticTexts["choice-batch-note"].waitForExistence(timeout: 3))
        XCTAssertTrue(approve.isSelected)
        attachScreenshot(app, "choice-batch-held")
        XCTAssertEqual(sent.count, sentBefore, "the title answer waits for the clips")
        choose.tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        let redCap = app.buttons["clip-select-red_cap-fixture-clip-2"]
        XCTAssertTrue(redCap.waitForExistence(timeout: 3))
        redCap.tap()
        app.buttons["clip-done"].tap()
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "turns[1] choice[approve] answers[red_cap=fixture-clip-2]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "one turn carried both structured answers")
        XCTAssertTrue(app.staticTexts["You: Use this wording · My friend in the red cap: clip 2"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["choice-card-answered"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.descendants(matching: .any)["clip-card-answered"].exists)
        attachScreenshot(app, "choice-batch-answered")
    }

    /// The other order: clips first (held, the picker card says so), then the title tap sends both.
    func testClipsFirstThenTheTitleTapSendsBothOnOneTurn() {
        let app = launchQuestionBatchFixture()
        let choose = app.buttons["clip-choose"]
        XCTAssertTrue(choose.waitForExistence(timeout: 15))
        let sent = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "You:"))
        let sentBefore = sent.count
        choose.tap()
        XCTAssertTrue(app.descendants(matching: .any)["clip-sheet"].waitForExistence(timeout: 5))
        app.buttons["clip-select-red_cap-fixture-clip-2"].tap()
        app.buttons["clip-done"].tap()
        XCTAssertTrue(app.staticTexts["clip-batch-note"].waitForExistence(timeout: 5))
        XCTAssertEqual(sent.count, sentBefore, "the clips wait for the title answer")
        app.buttons["choice-option-approve"].tap()
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "turns[1] choice[approve] answers[red_cap=fixture-clip-2]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "one turn carried both structured answers")
    }

    // MARK: conflict-choice question (KRI-282)

    private func launchChoiceQuestionFixture(capability: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_CHOICE_QUESTION"] = capability
        // The tapped answer block spins while its message is pending; a running spinner keeps XCUITest from idling.
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        return app
    }

    func testCreativeCopyQuestionShowsOneQuestionAndCompactReturnLink() {
        let app = launchChoiceQuestionFixture(capability: "creative-copy")
        let card = app.descendants(matching: .any)["choice-card"]
        XCTAssertTrue(card.waitForExistence(timeout: 15))
        let prompt = "Do you have an idea, or would you like me to write one?"
        let prose = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria: " + prompt)).firstMatch
        XCTAssertEqual(prose.label, "Kria: " + prompt, "the options belong to the card, not a second prose list")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", prompt)).count, 1, "the question appears as a single visible text row")
        for key in ["write_my_own", "generate", "cancel"] {
            XCTAssertEqual(app.buttons.matching(identifier: "choice-option-\(key)").count, 1)
        }
        let jump = app.buttons["chat-answering-question"]
        XCTAssertTrue(jump.exists, "the composer offers a compact return to the active question")
        XCTAssertLessThanOrEqual(app.descendants(matching: .any)["chat-answering"].frame.height, 52)
        attachScreenshot(app, "creative-copy-question-once")

        let generate = app.buttons["choice-option-generate"]
        let conversation = app.descendants(matching: .any)["Conversation history"].firstMatch
        conversation.swipeDown(velocity: .slow)
        conversation.swipeDown(velocity: .slow)
        XCTAssertTrue(jump.exists, "the return link stays available when reading earlier messages")
        XCTAssertFalse(generate.isHittable, "the question was actually scrolled away")
        jump.tap()
        XCTAssertTrue(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "hittable == true"), object: generate)], timeout: 5) == .completed)
        scrollIntoView(app.buttons["answer-type-my-own"], in: app)
        app.buttons["answer-type-my-own"].tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts["You: Type my own"].exists)
        let composer = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        composer.typeText("A midnight snack worth trying")
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "typed[A midnight snack worth trying]")).firstMatch.waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["chat-answering-question"].exists)
    }

    /// KRI-1816: the story question is answered row by row. Failure modes: the rows are not drawn (the card falls back
    /// to option blocks); the text above repeats the rows; Send goes out with nothing typed; the rows are lost on the
    /// way (`choice_selection.rows`); an empty row is sent; the card stays open after the answer.
    func testStoryQuestionSendsEachPartsWordsOnce() {
        let app = launchChoiceQuestionFixture(capability: "story")
        XCTAssertTrue(app.descendants(matching: .any)["choice-card"].waitForExistence(timeout: 15))
        for key in ["p1", "p2", "p3"] {
            XCTAssertTrue(app.descendants(matching: .any)["choice-row-\(key)"].exists, "row \(key) is a field")
        }
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Part 1 · 7 photos")).count, 1,
                       "the row line shows once, on the card")
        XCTAssertFalse(app.buttons["choice-option-told"].exists, "no option blocks for a row card")
        let send = app.buttons["choice-rows-send"]
        XCTAssertTrue(send.exists)
        XCTAssertFalse(send.isEnabled, "nothing typed yet")
        attachScreenshot(app, "story-question-open")
        typeIntoRow(app.descendants(matching: .any)["choice-row-p1"], "Christmas market with Deniz", in: app)
        typeIntoRow(app.descendants(matching: .any)["choice-row-p3"], "The match", in: app)
        attachScreenshot(app, "story-question-typed")
        scrollIntoView(send, in: app)
        XCTAssertTrue(send.isEnabled)
        send.tap()
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "choice[told] rows[p1=Christmas market with Deniz;p3=The match]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "the server received her words for the rows she filled")
        let answered = app.descendants(matching: .any)["choice-card-answered"]
        XCTAssertTrue(answered.waitForExistence(timeout: 5))
        XCTAssertTrue(answered.label.contains("You answered"), "her words are her message, not a chosen option: \(answered.label)")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Part 1: Christmas market with Deniz")).firstMatch.exists)
        XCTAssertFalse(app.descendants(matching: .any)["choice-row-p1"].exists)
        attachScreenshot(app, "story-question-answered")
    }

    /// The conversation can still be moving under the keyboard when the tap lands, so the tap repeats until the row
    /// has focus.
    private func typeIntoRow(_ field: XCUIElement, _ text: String, in app: XCUIApplication) {
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 where !focused.evaluate(with: field) {
            scrollIntoView(field, in: app)
            field.tap()
            _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3)
        }
        XCTAssertTrue(focused.evaluate(with: field), "the row takes typing")
        field.typeText(text)
    }

    func testStoryQuestionLetKriaDecideSendsTheRecommendedOption() {
        let app = launchChoiceQuestionFixture(capability: "story")
        let decide = app.buttons["answer-let-kria-decide"]
        XCTAssertTrue(decide.waitForExistence(timeout: 15))
        scrollIntoView(decide, in: app)
        decide.tap()
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "choice[kria] rows[]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10))
    }

    func testCreativeCopyWithoutChoiceCapabilityKeepsTextOptions() {
        let app = launchChoiceQuestionFixture(capability: "creative-copy-legacy")
        let fallback = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "I have an idea · Generate one · Skip it")).firstMatch
        XCTAssertTrue(fallback.waitForExistence(timeout: 15))
        XCTAssertFalse(app.descendants(matching: .any)["choice-card"].exists)
    }

    func testCreativeCopyOptionStillSendsOneStructuredAnswer() {
        let app = launchChoiceQuestionFixture(capability: "creative-copy")
        let button = app.buttons["choice-option-generate"]
        XCTAssertTrue(button.waitForExistence(timeout: 15))
        button.tap()
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "choice[generate]")).firstMatch.waitForExistence(timeout: 10))
        XCTAssertTrue(app.descendants(matching: .any)["choice-card-answered"].exists)
        XCTAssertFalse(app.buttons["choice-option-generate"].exists)
    }

    func testChoiceQuestionShowsRecommendedOptionAndSendsStructuredAnswerOnce() {
        let app = launchChoiceQuestionFixture(capability: "1")
        XCTAssertTrue(app.descendants(matching: .any)["choice-card"].waitForExistence(timeout: 15))
        let grouped = app.buttons["choice-option-group_first"]
        let chronological = app.buttons["choice-option-chronological"]
        XCTAssertTrue(grouped.waitForExistence(timeout: 3))
        XCTAssertTrue(chronological.exists)
        XCTAssertEqual(grouped.label, "Group by sport, chronological inside each sport, Each sport plays as one block., recommended")
        XCTAssertEqual(chronological.label, "Keep it strictly chronological; sports may interleave")
        assertTouchTarget(grouped.frame.height)
        assertTouchTarget(chronological.frame.height)
        attachScreenshot(app, "choice-question-blocks")
        grouped.tap()
        // Answered: the "You chose" capsule is the one place the choice shows. The echoed bubble carries the same
        // text, so it is not drawn as well.
        let answered = app.descendants(matching: .any)["choice-card-answered"]
        XCTAssertTrue(answered.waitForExistence(timeout: 10))
        XCTAssertEqual(answered.label, "You chose: Group by sport, chronological inside each sport")
        XCTAssertFalse(app.staticTexts["You: Group by sport, chronological inside each sport"].exists)
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "choice[group_first]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "server received the structured choice_selection")
        // Answered: the card collapses to a read-only summary and the options are gone.
        XCTAssertTrue(app.descendants(matching: .any)["choice-card-answered"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["choice-option-group_first"].exists)
        XCTAssertFalse(app.buttons["choice-option-chronological"].exists)
    }

    func testARefusedChoiceAnswerSaysSoAndTryAgainSendsTheSameAnswerOnce() {
        let app = launchChoiceQuestionFixture(capability: "refuse-first")
        let chronological = app.buttons["choice-option-chronological"]
        XCTAssertTrue(chronological.waitForExistence(timeout: 15))
        chronological.tap()
        let failure = app.descendants(matching: .any)["answer-send-failed"]
        XCTAssertTrue(failure.waitForExistence(timeout: 10), "the refusal reads as a red failure on the card")
        XCTAssertEqual(failure.label, "Couldn’t send your answer.")
        XCTAssertTrue(app.descendants(matching: .any)["choice-card"].exists, "the card stays open")
        XCTAssertFalse(app.descendants(matching: .any)["choice-card-answered"].exists)
        attachScreenshot(app, "choice-send-failed")
        let retry = app.buttons["answer-try-again"]
        XCTAssertTrue(retry.exists)
        assertTouchTarget(retry.frame.height)
        retry.tap()
        let echo = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "choice[chronological]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 10), "the retry carried the same structured answer")
        XCTAssertTrue(app.descendants(matching: .any)["choice-card-answered"].waitForExistence(timeout: 5))
        XCTAssertFalse(failure.exists)
        let once = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "accepted[1]")).firstMatch
        XCTAssertTrue(once.exists, "the server took the answer once, after refusing the first send")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "accepted[2]")).firstMatch.exists)
        attachScreenshot(app, "choice-answered-after-retry")
    }

    func testSlowDirectionAndPreJobFailureNeverReturnToUploading() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_SLOW_CREATION"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        XCTAssertTrue(app.staticTexts["chat-submission-status"].waitForExistence(timeout: 3), "the slow send shows its status until Kria accepts it")
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        let retry = app.buttons["Retry generation"]
        XCTAssertTrue(retry.waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Continue with 1 clip"].exists)
        XCTAssertTrue(app.staticTexts["Kria couldn’t start the video. Your direction and footage are still saved."].exists)
        retry.tap()
        XCTAssertTrue(app.staticTexts["Preparing your footage and edit"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Continue with 1 clip"].exists)
        XCTAssertFalse(app.buttons["Create this video"].exists)
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
    }

    func testStaleFootageConflictShowsServerReasonAndRefreshesTheDirection() {
        let app = launchConfirmationFixture(["KRIA_CHAT_GENERATE_CONFLICT": "stale_manifest"])
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()

        let reason = app.staticTexts["Footage or capabilities changed; review the plan again."]
        XCTAssertTrue(reason.waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["This project changed. Review the latest options and try again."].exists)
        let refresh = app.buttons["Refresh the direction"]
        XCTAssertTrue(refresh.waitForExistence(timeout: 3))
        XCTAssertTrue(confirm.exists, "The create button stays available next to the server's reason")
        let conflictScreenshot = XCTAttachment(screenshot: app.screenshot())
        conflictScreenshot.name = "Confirmation conflict with refresh action"
        conflictScreenshot.lifetime = .keepAlways
        add(conflictScreenshot)

        refresh.tap()
        let refreshMessage = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label == %@", "You: Keep the same plan with my current footage")).firstMatch
        XCTAssertTrue(refreshMessage.waitForExistence(timeout: 10))
        let noticeGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: refresh)
        XCTAssertEqual(XCTWaiter.wait(for: [noticeGone], timeout: 10), .completed)
        XCTAssertFalse(reason.exists)

        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
    }

    func testWaitForRenderConflictKeepsCreateRetryable() {
        let app = launchConfirmationFixture(["KRIA_CHAT_GENERATE_CONFLICT": "wait_for_render"])
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()

        XCTAssertTrue(app.staticTexts["Wait for the current render before confirming."].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Refresh the direction"].exists)
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: confirm)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 10), .completed)
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
    }

    /// 2026-09-16 regression: an HTTP 500 from "Create this video" was shown as
    /// "Connection interrupted" with Reconnect while the connection was fine.
    func testCreateServerErrorIsNotShownAsAConnectionProblem() {
        let app = launchConfirmationFixture(["KRIA_CHAT_GENERATE_FAILURE": "server_error"])
        let message = createVideoFailureMessage(in: app, screenshot: "Create this video after HTTP 500")

        XCTAssertEqual(message.label, "That change wasn’t saved. Kria hit a problem on its side. Your chat and footage are safe. Try again in a moment.")
        XCTAssertTrue(app.staticTexts["Something went wrong"].exists)
        XCTAssertFalse(app.staticTexts["Connection interrupted"].exists)
        XCTAssertFalse(app.buttons["Reconnect"].exists)
        retryCreateVideo(in: app, using: app.buttons["Refresh"], dismissing: message)
    }

    func testCreateWithoutAConnectionKeepsConnectionRecovery() {
        let app = launchConfirmationFixture(["KRIA_CHAT_GENERATE_FAILURE": "offline"])
        let message = createVideoFailureMessage(in: app, screenshot: "Create this video without a connection")

        XCTAssertEqual(message.label, "That change wasn’t saved. Check your connection and try again.")
        XCTAssertTrue(app.staticTexts["Connection interrupted"].exists)
        XCTAssertFalse(app.staticTexts["Something went wrong"].exists)
        XCTAssertFalse(app.buttons["Refresh"].exists)
        retryCreateVideo(in: app, using: app.buttons["Reconnect"], dismissing: message)
    }

    func testExpiredApprovalCannotStartGeneration() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_EXPIRED_APPROVAL"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
            let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        XCTAssertTrue(app.staticTexts["This plan timed out. Send a message and Kria will prepare a new one."].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Create this video"].exists)
    }

    func testUnavailableCapabilitiesShowRetryInsteadOfDeadFormatCards() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launch()
        createFreshChat(in: app)
        // The unconfigured fixture answers every request with HTTP 503: the
        // server was reached, so recovery must not blame the connection.
        XCTAssertTrue(app.staticTexts["Kria couldn’t load creation options. Kria hit a problem on its side. Your chat and footage are safe. Try again in a moment."].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["format-montage"].exists)
        XCTAssertTrue(app.staticTexts["Something went wrong"].exists)
        XCTAssertTrue(app.buttons["Refresh"].firstMatch.exists)
        XCTAssertFalse(app.buttons["Reconnect"].exists)
    }

    /// KRI-640: New chat opens on its create reply alone. Every chat read and every capabilities read after the
    /// first answers 10s late here, so a new chat that reads itself back or re-reads capabilities before its
    /// format cards work misses the 5s budget (the budget leaves room for a slow CI accessibility query).
    func testDelayedNewChatAcceptsTypingBeforeItsServerIdentityExists() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_CREATE_DELAY"] = "20"
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 3))
        XCTAssertTrue(newChat.isEnabled)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["Starting your chat…"].waitForExistence(timeout: 3))
        let field = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 3))
        let menu = app.buttons["workspace-menu-toggle"]
        let headerY = menu.frame.minY
        field.tap()
        field.typeText("draft before identity")
        let keyboard = app.keyboards.firstMatch
        if keyboard.exists {
            XCTAssertEqual(menu.frame.minY, headerY, accuracy: 1, "The keyboard must not push the header under the status bar")
            XCTAssertLessThanOrEqual(app.buttons["chat-send-message"].frame.maxY, keyboard.frame.minY + 1)
            attach(app, "Opening chat with the keyboard visible")
        }
        XCTAssertTrue(app.staticTexts["Starting your chat…"].exists, "Typing occurred before the delayed create response")
        XCTAssertFalse(app.buttons["chat-send-message"].isEnabled, "Submission waits for the real thread")
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 30))
        let realField = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertEqual(realField.value as? String, "draft before identity")
        XCTAssertFalse(app.staticTexts["Starting your chat…"].exists)
    }

    func testNewChatShowsUsableFormatsWithoutWaitingForMoreReads() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_SLOW_READS"] = "1"
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 3))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)

        let tappedAt = Date()
        newChat.tap()
        let card = app.buttons["format-montage"]
        let usable = eventually(timeout: 5) { card.exists && card.isEnabled && app.staticTexts["What are we making?"].exists }
        let elapsed = Date().timeIntervalSince(tappedAt)
        XCTAssertTrue(usable, "format cards took \(String(format: "%.1f", elapsed))s after New chat")
    }

    /// The Lip-sync card is the far-right card, choosing it posts its own sentence, and its attachment
    /// sheet opens on the song step with the lip-sync subtitle (the song leads a lip-sync).
    func testLipsyncCardIsFarRightAndOpensTheSheetOnTheSong() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_LIPSYNC"] = "1"
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        createFreshChat(in: app)

        let slider = app.buttons["format-slides"]
        let lipsync = app.buttons["format-lipsync"]
        XCTAssertTrue(lipsync.waitForExistence(timeout: 10))
        XCTAssertEqual(lipsync.label, "Lip-sync")
        XCTAssertTrue(slider.exists)
        XCTAssertGreaterThan(lipsync.frame.minX, slider.frame.minX, "Lip-sync is the far-right card, after Slider")
        for _ in 0..<5 where !lipsync.isHittable { app.scrollViews["format-carousel"].swipeLeft() }
        XCTAssertTrue(lipsync.isHittable, "the far-right card can be scrolled to")
        app.chooseFormatCard(lipsync)

        let bubble = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "Let’s make a lip-sync video")).firstMatch
        XCTAssertTrue(bubble.waitForExistence(timeout: 10), "choosing the card posts its sentence")
        let attach = app.buttons["Attach footage"]
        XCTAssertTrue(attach.waitForExistence(timeout: 10))
        attach.tap()
        // The song leads a lip-sync: the tray's Add song row opens Add media on the song step.
        let addSong = app.buttons["attach-song"]
        XCTAssertTrue(addSong.waitForExistence(timeout: 5), "the tray offers Add song for a lip-sync")
        addSong.tap()
        XCTAssertTrue(app.staticTexts["Add your song"].waitForExistence(timeout: 5), "the sheet opens on the song step")
        XCTAssertTrue(app.staticTexts["Add the song you’re lip-syncing to."].exists)
        XCTAssertTrue(app.descendants(matching: .any)["attachment-step-song"].firstMatch.exists)
    }

    func testTappingOutsideComposerDismissesKeyboardWithoutBlockingFirstTap() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launch()
        createFreshChat(in: app)

        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))

        app.staticTexts["What are we making?"].tap()
        let keyboardGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.keyboards.firstMatch)
        XCTAssertEqual(XCTWaiter.wait(for: [keyboardGone], timeout: 5), .completed)

        // A tap that dismisses the keyboard must not eat the first tap on a
        // transcript control — the format card should still select immediately.
        composer.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        app.chooseFormat("montage")
        XCTAssertTrue(app.buttons["choose-videos"].waitForExistence(timeout: 5))
    }

    /// Long-presses a chat message, taps Copy, and pastes into the bubble
    /// fixture's paste control to check the exact copied text.
    private func copy(_ message: XCUIElement, expecting text: String, in app: XCUIApplication) {
        XCTAssertTrue(message.waitForExistence(timeout: 3))
        message.press(forDuration: 1)
        let copy = app.buttons["Copy"]
        XCTAssertTrue(copy.waitForExistence(timeout: 3))
        copy.tap()
        let menuGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: copy)
        XCTAssertEqual(XCTWaiter.wait(for: [menuGone], timeout: 3), .completed)

        app.buttons["Paste"].tap()
        let pasted = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "label == %@", "Pasted: \(text)"),
            object: app.staticTexts["chat-bubbles-pasted"]
        )
        XCTAssertEqual(XCTWaiter.wait(for: [pasted], timeout: 3), .completed)
    }

    /// Taps in the blank band above and below a suggestion chip's label, still
    /// inside its 44pt capsule, must apply the suggestion. Plain-style buttons
    /// can leave that band dead, so this guards the chip's explicit capsule
    /// content shape.
    func testReadySuggestionChipsApplyFromTapsNearCapsuleEdges() {
        let app = launchConfirmationFixture([:])
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
        // Capability off (no KRIA_SUGGESTION_CHIPS): no server chip row is drawn at all.
        XCTAssertFalse(app.descendants(matching: .any)["ready-suggestions"].exists)

        let composer = app.textFields["Message Kria"]
        for (suggestion, dy) in [("Try a stronger opening", 0.15), ("Make it warmer", 0.85)] {
            let chip = app.buttons["Use suggestion: \(suggestion)"]
            XCTAssertTrue(chip.waitForExistence(timeout: 5))
            XCTAssertTrue(chip.isHittable)
            assertTouchTarget(chip.frame.height)
            chip.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: dy)).tap()
            let applied = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", suggestion), object: composer)
            XCTAssertEqual(XCTWaiter.wait(for: [applied], timeout: 3), .completed, "Edge tap on '\(suggestion)' was ignored")
        }
    }

    /// KRI-756 journey, capability ON (server stubbed): while clip understanding is pending only chip #1 shows; the
    /// full set then lands under the same set_id without moving chip #1; a tap SENDS the chip's `message` (not its
    /// label) and the row goes; the finished video offers the server's chips instead of the two fixed ones. The
    /// capability-OFF half is `testReadySuggestionChipsApplyFromTapsNearCapsuleEdges` above, which launches without
    /// `KRIA_SUGGESTION_CHIPS` and still pins the fixed chips.
    func testPendingServerSuggestionChipsShowOnlyTheDefaultEdit() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v1", "KRIA_CHAT_FIXTURE_MEDIA": "1",
                                 "KRIA_SUGGESTION_CHIPS": "1", "KRIA_SUGGESTION_CHIPS_PENDING": "hold"]
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        XCTAssertTrue(app.buttons["Let Kria decide"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Add captions"].exists)
        XCTAssertFalse(app.buttons["Add sound effects"].exists)
        XCTAssertFalse(app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Add a hook to the opening")).firstMatch.exists)
        XCTAssertFalse(app.buttons["Use suggestion: Try a stronger opening"].exists)
        app.terminate()
    }

    func testServerSuggestionChipsSendOnTapAndReplaceFixedChips() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS_PENDING"] = "0"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        // Pending rendering is checked separately with a held server response. Polling may
        // finish before XCUITest observes it; this journey starts with the delivered set.
        let defaultEdit = app.buttons["Let Kria decide"]
        XCTAssertTrue(defaultEdit.waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["Use suggestion: Try a stronger opening"].exists)
        let hook = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Add a hook to the opening")).firstMatch
        XCTAssertTrue(hook.waitForExistence(timeout: 15))
        XCTAssertEqual(hook.label, "Add a hook to the opening, the first shot is a quiet one")
        XCTAssertTrue(app.buttons["Add captions"].exists)
        XCTAssertTrue(app.buttons["Add sound effects"].exists)
        XCTAssertEqual(app.descendants(matching: .any)["suggestion-chip-0"].label, "Let Kria decide")
        XCTAssertLessThan(defaultEdit.frame.minX, hook.frame.minX + 1, "Chip #1 stays first")
        for chip in [defaultEdit, hook, app.buttons["Add captions"], app.buttons["Add sound effects"]] {
            // The chips scroll with the transcript, so they sit at a fractional y.
            assertTouchTarget(chip.frame.height, chip.label)
        }
        // A chip is a real send, not a fill of the composer: the message is the chip's `message`, not its label.
        defaultEdit.tap()
        XCTAssertTrue(app.staticTexts["You: Suggest an edit."].waitForExistence(timeout: 10))
        XCTAssertTrue(defaultEdit.waitForNonExistence(timeout: 5), "Chips go once the creator has said something")
        XCTAssertFalse(app.buttons["Add captions"].exists)

        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))

        let captions = app.buttons["Add captions"]
        XCTAssertTrue(captions.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Turn the music down"].exists)
        // KRI-769: the chips arrive after the card, below the fold; a reader at the bottom is scrolled to them, so
        // none sits under the composer.
        let composerTop = app.textFields["Message Kria"].frame.minY
        for chip in [captions, app.buttons["Turn the music down"]] {
            XCTAssertLessThanOrEqual(chip.frame.maxY, composerTop, "\(chip.label) is hidden under the composer")
        }
        XCTAssertFalse(app.buttons["Use suggestion: Try a stronger opening"].exists)
        XCTAssertFalse(app.buttons["Use suggestion: Make it warmer"].exists)
        captions.tap()
        XCTAssertTrue(app.staticTexts["You: Add captions"].waitForExistence(timeout: 10))
    }

    /// KRI-1260: the first-prompt chips end the transcript. With the keyboard up they used to sit pinned above the
    /// composer and cover the page; now scrolling the transcript up carries them off screen.
    func testFirstPromptChipsScrollAwayWithTheTranscriptWhileTheKeyboardIsOpen() {
        let app = XCUIApplication()
        // The chips leave the page only if what is above them is taller than the space the keyboard leaves. One clip is
        // a single short strip since #2798, so the largest text size alone no longer does it: a failed pick's notice
        // stands above the chips too, as in a chat whose phone was full.
        app.launchArguments = ["-ui-testing-chat", "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "full"
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS_PENDING"] = "0"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let chip = app.buttons["Let Kria decide"]
        XCTAssertTrue(chip.waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "low on storage")).firstMatch.waitForExistence(timeout: 10),
                      "the notice above the chips, which makes this chat tall enough to scroll them off")
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the keyboard is open")
        keepScreenshot(app, "First-prompt chips at the end of the transcript, keyboard open")

        // The transcript is not a scroll view to XCUITest (it is a labelled container), and the first scroll view
        // in the tree is the keyboard's suggestion bar. Drag the page itself, inside the strip the creator sees
        // between the header and the composer, so the drag never reaches the keyboard and dismisses it.
        let transcript = app.otherElements["Conversation history"].firstMatch
        XCTAssertTrue(transcript.exists, "the transcript is on screen")
        let headerBottom = app.buttons["Open projects"].frame.maxY
        func chipsAreOnThePage() -> Bool {
            app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'suggestion-chip-'")).allElementsBoundByIndex
                .contains { $0.frame.minY < composer.frame.minY && $0.frame.maxY > headerBottom }
        }
        XCTAssertTrue(chipsAreOnThePage(), "the chips start on the page, above the composer")
        for _ in 0..<6 where chipsAreOnThePage() {
            let origin = transcript.coordinate(withNormalizedOffset: .zero)
            let start = origin.withOffset(CGVector(dx: transcript.frame.width / 2, dy: headerBottom + 24 - transcript.frame.minY))
            let end = origin.withOffset(CGVector(dx: transcript.frame.width / 2, dy: composer.frame.minY - 12 - transcript.frame.minY))
            start.press(forDuration: 0.05, thenDragTo: end)
        }
        XCTAssertTrue(eventually { !chipsAreOnThePage() }, "scrolling the transcript up carries the chips off the page")
        XCTAssertTrue(app.keyboards.firstMatch.exists, "the keyboard stays open")
        XCTAssertTrue(app.buttons["chat-jump-to-latest"].waitForExistence(timeout: 5), "the reader left the end of the transcript, where the chips are")
        keepScreenshot(app, "Transcript scrolled up, chips gone, keyboard open")
    }

    /// KRI-1260: the lead chip carries no "Recommended" tag, so at the default text size it is one line (a capsule, not a
    /// two-line stack). The largest text size is kept as a screenshot: a long label may wrap there by design.
    func testLeadSuggestionChipIsOneLineAtTheDefaultTextSize() {
        for (size, name) in [("UICTContentSizeCategoryL", "default"), ("UICTContentSizeCategoryAccessibilityXXXL", "largest")] {
            let app = XCUIApplication()
            app.launchArguments = ["-ui-testing-chat", "-UIPreferredContentSizeCategoryName", size]
            app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
            app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
            app.launchEnvironment["KRIA_SUGGESTION_CHIPS"] = "1"
            app.launchEnvironment["KRIA_SUGGESTION_CHIPS_PENDING"] = "0"
            app.launch()
            createFreshChat(in: app)
            app.chooseFormat("montage")
            let chip = app.buttons["Let Kria decide"]
            XCTAssertTrue(chip.waitForExistence(timeout: 10), name)
            XCTAssertFalse(app.staticTexts["Recommended"].exists, "no Recommended tag on a chip (\(name))")
            if name == "default" { XCTAssertLessThan(chip.frame.height, 60, "the lead chip is one line at the default size") }
            keepScreenshot(app, "Lead suggestion chip, \(name) text size (height \(Int(chip.frame.height)))")
            app.terminate()
        }
    }

    /// KRI-756 wire check on the runtime-v2 turn path: a chip tap carries `suggestion {set_id, chip_id}` and the exact
    /// `message`; a typed message carries none. The stub echoes what it received.
    func testServerSuggestionChipTapNamesTheOfferedChipOnTheTurn() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS"] = "1"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS_PENDING"] = "0"
        app.launchEnvironment["KRIA_SUGGESTION_CHIPS_ECHO"] = "1"
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")

        let captions = app.buttons["Add captions"]
        XCTAssertTrue(captions.waitForExistence(timeout: 15))
        captions.tap()
        XCTAssertTrue(app.staticTexts["You: Add captions"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Got it. suggestion[sg_fixture_first_prompt/sc_fixture_captions]"].waitForExistence(timeout: 10))
        XCTAssertTrue(captions.waitForNonExistence(timeout: 5))
    }

    private func keepScreenshot(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// AI suggestion blocks: the seeded chat's finished render with the server's v2 set (`SuggestionCardsMocks`). The
    /// value of `KRIA_SUGGESTION_CARDS` picks the mock (`ready`, `stale`, `turkish`, `empty`, `unknown`).
    private func launchSuggestionCards(_ mock: String, nonce: String = "", extra: [String: String] = [:], arguments: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"] + arguments
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1", "KRIA_SUGGESTION_CHIPS": "1",
            "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_SUGGESTION_CARDS": mock, "KRIA_SUGGESTION_CARDS_NONCE": nonce,
        ].merging(extra) { _, new in new }
        app.launch()
        return app
    }

    /// The editor's chat sheet opens over the chat, so a chip id can match twice; the one the creator can touch is the sheet's.
    private func visibleChip(_ index: Int, in app: XCUIApplication) -> XCUIElement {
        let chips = app.buttons.matching(identifier: "suggestion-card-\(index)")
        XCTAssertTrue(chips.firstMatch.waitForExistence(timeout: 10))
        return chips.allElementsBoundByIndex.first(where: { $0.isHittable }) ?? chips.firstMatch
    }

    private func sendButton(in app: XCUIApplication) -> XCUIElement {
        let sends = app.buttons.matching(NSPredicate(format: "label == %@", "Send message"))
        XCTAssertTrue(sends.firstMatch.waitForExistence(timeout: 5))
        return sends.allElementsBoundByIndex.first(where: { $0.isHittable }) ?? sends.firstMatch
    }

    /// The chips under the finished video are AI suggestions: a tap adds the chip's prompt to the composer and nothing
    /// sends until Send. Several can be combined, one after the other, and a second tap takes a chip out again.
    func testSuggestionChipsFillTheComposerOneAfterAnotherAndSendOnePlainMessage() {
        let nonce = "r" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("ready", nonce: nonce)
        defer { app.terminate() }
        let hook = app.buttons["suggestion-card-0"]
        XCTAssertTrue(hook.waitForExistence(timeout: 30), "the finished video offers the server's chips")
        XCTAssertTrue(hook.label.contains("I almost missed this view"), "a hook chip shows the exact text a send would approve")
        XCTAssertTrue(app.buttons["suggestion-card-1"].label.contains("Wind in clip 3"), "evidence rides on the chip for VoiceOver")
        XCTAssertFalse(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "0.04")).firstMatch.exists, "no price anywhere")
        XCTAssertFalse(app.buttons["suggestion-card-0-dismiss"].exists, "a chip has no dismiss button")
        XCTAssertFalse(app.buttons["suggestion-chip-0"].exists, "cards replace the chip row")
        for index in 0..<5 { assertTouchTarget(app.buttons["suggestion-card-\(index)"].frame.height, "chip \(index) is a 44 pt target") }
        keepScreenshot(app, "Suggestion chips in the chat's ready stage")

        guard let composer = editorConversationComposer(in: app) else { return }
        let mute = app.buttons["suggestion-card-1"], filler = app.buttons["suggestion-card-2"]
        mute.tap()
        filler.tap()
        let both = "Mute clip 3, it has wind noise \(nonce)\nCut the filler words \(nonce)"
        XCTAssertTrue(eventually(timeout: 5) { (composer.value as? String) == both }, "each tap adds its prompt after the last")
        XCTAssertTrue(mute.isSelected && filler.isSelected)
        XCTAssertFalse(app.staticTexts["You: Mute clip 3, it has wind noise \(nonce)"].exists, "a tap sends nothing")
        keepScreenshot(app, "Two chips selected, both prompts in the composer")

        mute.tap()
        XCTAssertTrue(eventually(timeout: 5) { (composer.value as? String) == "Cut the filler words \(nonce)" }, "a second tap takes only that prompt out")
        XCTAssertFalse(mute.isSelected)
        mute.tap()

        sendButton(in: app).tap()
        let plain = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "suggestion[none/none]")).firstMatch
        XCTAssertTrue(plain.waitForExistence(timeout: 15), "two prompts go out as one plain message carrying no pin")
        XCTAssertTrue(eventually(timeout: 10) {
            !app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Mute clip 3")).firstMatch.exists
                && !app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Cut the filler words")).firstMatch.exists
        }, "the chips whose prompts went out are handled")
    }

    /// A draft that is exactly one chip's prompt still carries that chip's pin, so the hook the creator read is the hook
    /// the server applies.
    func testALoneHookChipIsSentPinnedToTheSetAndCard() {
        let nonce = "h" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("ready", nonce: nonce)
        defer { app.terminate() }
        let hook = app.buttons["suggestion-card-0"]
        XCTAssertTrue(hook.waitForExistence(timeout: 30))
        guard let composer = editorConversationComposer(in: app) else { return }
        hook.tap()
        XCTAssertTrue(eventually(timeout: 5) { (composer.value as? String) == "Add this hook to the opening \(nonce)" })
        sendButton(in: app).tap()
        let pinned = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "suggestion[sg_fixture_ready_v2/ss_")).firstMatch
        XCTAssertTrue(pinned.waitForExistence(timeout: 15), "one chip alone carries {set_id, chip_id}")
        XCTAssertTrue(eventually(timeout: 10) { !app.buttons["suggestion-card-0"].label.contains("I almost missed this view") }, "the sent chip leaves")
    }

    /// The server declines a pinned card the edit has outgrown the way it really does: an ordinary turn whose reply says
    /// so (no error code). The reply is the notice, the card is gone, and the refreshed set (new set_id, without that
    /// card) replaces it.
    func testDeclinedSuggestionCardRepliesNoLongerFitsThenTheRefreshedSet() {
        let nonce = "s" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("stale", nonce: nonce)
        defer { app.terminate() }
        let stale = app.buttons["suggestion-card-0"]
        XCTAssertTrue(stale.waitForExistence(timeout: 30))
        XCTAssertTrue(stale.label.contains("Mute clip 3"))
        stale.tap()
        sendButton(in: app).tap()

        let reply = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "no longer fits your edit")).firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 15), "the server's reply is the notice")
        keepScreenshot(app, "Declined suggestion reply")
        let refreshed = app.buttons["suggestion-card-0"]
        XCTAssertTrue(refreshed.waitForExistence(timeout: 10))
        XCTAssertTrue(eventually(timeout: 10) { refreshed.label.contains("Add captions") }, "the refreshed set replaced the declined card")
        XCTAssertFalse(app.buttons["suggestion-card-1"].exists)
        XCTAssertTrue(app.buttons["Open editor"].exists, "the chat is intact")
    }

    /// KRI-1253, the chip that spends. It states no price. Alone in the composer it sends the pinned tap once, the card is
    /// spent and its image row takes over ("making", then "ready"), and Review hands the image to the same overlay review
    /// "Add media" uses, where it waits for the creator's Use.
    func testGeneratedImageChipMakesOneImageAndHandsItToReview() {
        let nonce = "g" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("generated", nonce: nonce, extra: ["KRIA_GENERATED_MEDIA": "1"], arguments: ["-reset-chat-drafts"])
        defer { app.terminate() }
        let chip = app.buttons["suggestion-card-0"]
        XCTAssertTrue(chip.waitForExistence(timeout: 30), "the finished video offers the image chip")
        XCTAssertFalse(chip.label.contains("$") || chip.label.contains("Costs"), "the chip states no price")
        guard let composer = editorConversationComposer(in: app) else { return }
        chip.tap()
        XCTAssertTrue(eventually(timeout: 5) { (composer.value as? String) == "Add a generated image overlay \(nonce)" })
        XCTAssertFalse(app.buttons["suggestion-spend-confirm"].exists, "no price sheet")
        XCTAssertFalse(app.descendants(matching: .any)["suggestion-card-generated"].exists, "a tap alone starts no image")

        sendButton(in: app).tap()
        let status = app.staticTexts["suggestion-card-generated-status"]
        XCTAssertTrue(status.waitForExistence(timeout: 20), "the image row appears once the send is accepted")
        XCTAssertTrue(eventually(timeout: 20) { status.label == "Your image is ready" }, "the image settles to ready")
        XCTAssertFalse(app.buttons["suggestion-card-0"].exists, "a spent card leaves the set")
        keepScreenshot(app, "Generated image row, ready")

        let review = app.buttons["suggestion-card-generated-review"]
        XCTAssertTrue(review.waitForExistence(timeout: 5))
        review.tap()
        let save = app.buttons["generated-media-use"]
        XCTAssertTrue(save.waitForExistence(timeout: 30))
        XCTAssertEqual(save.label, "Save to Visuals", "This fixture's edit does not support visual blocks")
        XCTAssertTrue(app.descendants(matching: .any)["overlay-row-1"].firstMatch.exists)
        XCTAssertFalse(app.buttons["visuals-place"].exists)
        keepScreenshot(app, "Save an image when the edit cannot place it")
    }

    func testChatOpensANewPictureWithTheRequestedPrompt() {
        let app = launchSuggestionCards("generated", nonce: "new-picture", extra: [
            "KRIA_CHAT_EDITOR_OVERLAY_PLAN": "1", "KRIA_CHAT_NEW_PICTURE": "1", "KRIA_GENERATED_MEDIA": "1"
        ], arguments: ["-reset-chat-drafts"])
        defer { app.terminate() }
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
        guard let composer = editorConversationComposer(in: app) else { return }
        composer.tap()
        composer.typeText("Make a picture of a harbor at sunrise.")
        sendButton(in: app).tap()
        let review = app.buttons["chat-review-visual-variation"]
        XCTAssertTrue(review.waitForExistence(timeout: 15))
        review.tap()
        let submit = app.buttons["generated-media-submit"]
        XCTAssertTrue(submit.waitForExistence(timeout: 15))
        XCTAssertTrue(submit.isEnabled, "The chat prompt is filled in before spending")
        let prompt = app.descendants(matching: .any).matching(NSPredicate(format: "value == %@", "A harbor at sunrise")).firstMatch
        XCTAssertTrue(prompt.exists)
        submit.tap()
        let save = app.buttons["generated-media-use"]
        XCTAssertTrue(save.waitForExistence(timeout: 20))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: save)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 15), .completed)
        save.tap()
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 15))
        XCTAssertEqual(place.label, "Place 1 in video")
    }

    func testChatUsesTheRequestedUploadAndReturnsToItsTimelinePlacement() {
        let app = launchSuggestionCards("generated", nonce: "library", extra: [
            "KRIA_CHAT_EDITOR_OVERLAY_PLAN": "1", "KRIA_CHAT_LIBRARY_REQUEST": "1"
        ], arguments: ["-reset-chat-drafts"])
        defer { app.terminate() }
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
        app.buttons["chat-attach"].firstMatch.tap()
        app.buttons["attach-overlays"].tap()
        let decoy = app.buttons["native-editor-add-visual-dock-decoy"]
        XCTAssertTrue(decoy.waitForExistence(timeout: 15))
        decoy.tap()
        app.buttons["native-editor-visuals-done"].tap()
        guard let composer = editorConversationComposer(in: app) else { return }
        composer.tap()
        composer.typeText("Use my harbor photo.")
        sendButton(in: app).tap()
        let review = app.buttons["chat-review-visual-variation"]
        XCTAssertTrue(review.waitForExistence(timeout: 20))
        review.tap()
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 20))
        XCTAssertEqual(place.label, "Place 1 in video")
        place.tap()
        let row = app.buttons["native-editor-timeline-visual_block-5E700000-0000-4000-8000-000000000001"]
        XCTAssertTrue(row.waitForExistence(timeout: 25), "The same editor opens with the requested upload on its timeline")
        XCTAssertTrue(app.buttons["native-editor-save"].isEnabled)
        XCTAssertFalse(app.buttons["generated-media-submit"].exists)
    }

    func testChatAndEditorOpenTheSameVisualLibraryAndImportControls() {
        let app = launchSuggestionCards("generated", nonce: "v" + UUID().uuidString.prefix(6),
            extra: ["KRIA_GENERATED_MEDIA": "1", "KRIA_CHAT_EDITOR_OVERLAY_PLAN": "1"], arguments: ["-reset-chat-drafts"])
        defer { app.terminate() }
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
        app.buttons["chat-attach"].firstMatch.tap()
        app.buttons["attach-overlays"].tap()
        let importButton = app.buttons["native-editor-import-visual"]
        if app.buttons["visuals-add-sources"].waitForExistence(timeout: 5) { app.buttons["visuals-add-sources"].tap() }
        XCTAssertTrue(importButton.waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["native-editor-generate-media"].exists)
        importButton.tap()
        XCTAssertTrue(app.navigationBars["Add photo or video"].waitForExistence(timeout: 10))
        app.navigationBars["Add photo or video"].buttons["Done"].tap()
        app.buttons["native-editor-visuals-done"].tap()
        app.buttons["Open editor"].tap()
        app.buttons["native-editor-tool-visuals"].tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        XCTAssertTrue(importButton.waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["native-editor-generate-media"].exists)
    }

    /// The same image, made from the editor's chat sheet: Review closes the sheet first and then opens the overlay review.
    func testGeneratedImageReviewOpensFromTheEditorsChatSheet() {
        let nonce = "k" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("generated", nonce: nonce, extra: ["KRIA_GENERATED_MEDIA": "1", "KRIA_CHAT_EDITOR_OVERLAY_PLAN": "1"], arguments: ["-reset-chat-drafts"])
        defer { app.terminate() }
        XCTAssertTrue(app.buttons["suggestion-card-0"].waitForExistence(timeout: 30))
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 30))
        open.tap()
        let activity = app.buttons["native-editor-conversation"]
        XCTAssertTrue(activity.waitForExistence(timeout: 30))
        activity.tap()
        visibleChip(0, in: app).tap()
        sendButton(in: app).tap()
        let status = app.staticTexts.matching(identifier: "suggestion-card-generated-status")
        XCTAssertTrue(status.firstMatch.waitForExistence(timeout: 20))
        XCTAssertTrue(eventually(timeout: 20) { status.allElementsBoundByIndex.contains { $0.label == "Your image is ready" && $0.isHittable } })
        let review = app.buttons.matching(identifier: "suggestion-card-generated-review")
        XCTAssertTrue(eventually(timeout: 5) { review.allElementsBoundByIndex.contains { $0.isHittable } })
        review.allElementsBoundByIndex.first(where: { $0.isHittable })?.tap()
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 30), "Review images opens Visuals over the editable video")
        XCTAssertEqual(place.label, "Place 1 in video")
        XCTAssertFalse(app.buttons["generated-media-submit"].exists)
        keepScreenshot(app, "Chat picture selected in Visuals")
    }

    /// Long Turkish text with the dotted and dotless i at the largest accessibility text size: the exact hook text is
    /// shown whole (never clipped to a line) and the chip stays a tappable 44 pt target.
    func testSuggestionChipsKeepTurkishHookTextWholeAtAccessibilityTextSize() {
        let nonce = "t" + UUID().uuidString.prefix(6)
        let app = launchSuggestionCards("turkish", nonce: nonce, arguments: ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityM"])
        defer { app.terminate() }
        let hook = app.buttons["suggestion-card-0"]
        XCTAssertTrue(hook.waitForExistence(timeout: 30))
        XCTAssertTrue(hook.label.contains("Şu manzarayı kaçırıyordum neredeyse, ışıklar yanınca ıslak taşlar parladı"))
        XCTAssertTrue(hook.label.contains("İlk saniyeye bir kanca ekle"))
        assertTouchTarget(hook.frame.height)
        keepScreenshot(app, "Turkish hook chip at accessibility text size")
        XCTAssertTrue(eventually(timeout: 10) { hook.isHittable })
        hook.tap()
        XCTAssertTrue(hook.isSelected, "the tap selected the chip")
    }

    /// Taps "Create this video" and waits for the recovery card's message,
    /// attaching a screenshot of the card.
    private func createVideoFailureMessage(in app: XCUIApplication, screenshot name: String) -> XCUIElement {
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        let message = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "That change wasn’t saved.")).firstMatch
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.name = name
        screenshot.lifetime = .keepAlways
        add(screenshot)
        return message
    }

    /// The card's button reloads the chat, after which creating again succeeds.
    private func retryCreateVideo(in app: XCUIApplication, using retry: XCUIElement, dismissing message: XCUIElement) {
        XCTAssertTrue(retry.exists)
        retry.tap()
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: message)
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 10), .completed)
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30))
    }

    /// Runtime-v1 chat with one fixture clip, stopped at the confirmation card.
    private func launchConfirmationFixture(_ environment: [String: String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment.merge(environment) { _, new in new }
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        return app
    }

    /// Taps the empty middle of the chat header's top row, where a titled chat shows its name; the header's
    /// tap only clears focus. Not the header's centre: with a finished video the Chat/Editor switch fills the
    /// lower half, and its centre sits within a few points of the Editor segment.
    private func tapEmptyHeader(in app: XCUIApplication) {
        app.otherElements["workspace-header"].coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0))
            .withOffset(CGVector(dx: 0, dy: 22)).tap()
    }

    /// The part of the chat a creator can see and tap: from the bottom of the workspace header to the top of the
    /// composer. The transcript is a full-screen scroll view and both are safe-area insets over it, so rows scroll on
    /// under them. A row there still reports itself hittable, but the header or the composer takes the tap. The
    /// conversation's own frame runs under both (0–874 pt on an iPhone 17 Pro), so it is not the band: KRI-1952's
    /// Year recap row put `reply-option-1` at 30–78 pt, under a header that ends near 106 pt, and a check against
    /// that frame never scrolled.
    private struct ChatBand: CustomStringConvertible {
        /// Where the element being revealed sits in the tree: a transcript row, or the header or composer around it.
        enum Place: String { case transcript, header, chrome, unknown }

        var conversation: CGRect?
        var header: CGRect?
        /// The highest top among the composer's field surface, its answering capsule ("View question"), a steer-now
        /// waiting bar and a routed device-render panel.
        var composerTop: CGFloat?
        var keyboard: CGRect?
        /// The floating "Latest" pill, shown while the reader is away from the end. It covers the middle of the
        /// band's bottom edge.
        var latest: CGRect?
        var place = Place.unknown

        var isComplete: Bool { conversation != nil && header != nil && composerTop != nil }
        /// Never wider than the earlier check, 8 pt inside the conversation's own frame.
        var top: CGFloat { max(header?.maxY ?? -.infinity, (conversation?.minY ?? -.infinity) + 8) }
        var bottom: CGFloat { min(composerTop ?? .infinity, keyboard?.minY ?? .infinity, (conversation?.maxY ?? .infinity) - 8) }
        var height: CGFloat { bottom - top }
        var midY: CGFloat { (top + bottom) / 2 }

        func clears(_ frame: CGRect) -> Bool {
            frame.minY >= top && frame.maxY <= bottom && !(latest?.intersects(frame) ?? false)
        }

        static func span(_ rect: CGRect?) -> String {
            guard let rect else { return "none" }
            return String(format: "x %.1f–%.1f y %.1f–%.1f", rect.minX, rect.maxX, rect.minY, rect.maxY)
        }

        var description: String {
            let composer: String = composerTop.map { String(format: "%.1f", $0) } ?? "none"
            let parts: [String] = [
                String(format: "band y %.1f–%.1f", top, bottom), "header \(Self.span(header))", "composer top \(composer)",
                "conversation \(Self.span(conversation))", "Latest pill \(Self.span(latest))", "keyboard \(Self.span(keyboard))",
                "element is in the \(place.rawValue)",
            ]
            return parts.joined(separator: "; ")
        }
    }

    /// Reads the band from one tree snapshot, and where `identifier` sits: inside "Conversation history", inside the
    /// workspace header, or elsewhere (the composer). Only an element found outside the transcript counts as chrome,
    /// so one the snapshot misses is still held to the band.
    private func chatBand(in app: XCUIApplication, locating identifier: String) -> ChatBand {
        var band = ChatBand()
        // A snapshot can fail while the app is busy; one more try before the band reads as incomplete.
        guard let screen = (try? app.snapshot()) ?? (try? app.snapshot()) else { return band }
        var composerTop = CGFloat.infinity
        func visit(_ node: XCUIElementSnapshot, inTranscript: Bool, inHeader: Bool) {
            var inTranscript = inTranscript, inHeader = inHeader
            if band.conversation == nil, node.label == "Conversation history" {
                band.conversation = node.frame
                inTranscript = true
            }
            switch node.identifier {
            case "workspace-header" where band.header == nil:
                band.header = node.frame
                inHeader = true
            case "chat-answering", "chat-waiting-bar", "routed-device-render":
                composerTop = min(composerTop, node.frame.minY)
            case "chat-attach":
                // The field's rounded surface pads its row by 4 pt.
                composerTop = min(composerTop, node.frame.minY - 4)
            case "chat-jump-to-latest":
                band.latest = node.frame
            default:
                break
            }
            if node.label == "Message Kria", node.elementType == .textField || node.elementType == .textView {
                composerTop = min(composerTop, node.frame.minY - 4)
            }
            if node.elementType == .keyboard { band.keyboard = node.frame }
            if !identifier.isEmpty, node.identifier == identifier, band.place != .transcript {
                band.place = inTranscript ? .transcript : inHeader ? .header : .chrome
            }
            for child in node.children { visit(child, inTranscript: inTranscript, inHeader: inHeader) }
        }
        visit(screen, inTranscript: false, inHeader: false)
        if composerTop.isFinite { band.composerTop = composerTop }
        return band
    }

    /// True when `element` is fully inside the chat's band and hittable.
    private func isFullyVisibleInChat(_ element: XCUIElement, in app: XCUIApplication) -> Bool {
        guard element.exists else { return false }
        let band = chatBand(in: app, locating: element.identifier)
        return band.isComplete && band.clears(element.frame) && element.isHittable
    }

    /// The element's frame and states and the band, read together, for a failure message.
    private func chatState(of element: XCUIElement, in app: XCUIApplication) -> String {
        guard element.exists else { return "\(element) is not in the tree; \(chatBand(in: app, locating: ""))" }
        let frame = element.frame
        let band = chatBand(in: app, locating: element.identifier)
        return "\(element.identifier) \(ChatBand.span(frame)), inside the band \(band.clears(frame)), "
            + "hittable \(element.isHittable), enabled \(element.isEnabled); \(band)"
    }

    /// The chat rests at its end, which can leave earlier rows under the header, and the keyboard lifts the
    /// composer and shrinks the band further. Drags the transcript until the element is fully inside the band
    /// (`ChatBand`), lets it stop moving, and asserts that it is there and hittable. Each drag aims to centre the
    /// element and is held still before it lifts, so the transcript does not fling past it: a fixed swipe can move
    /// further than the band is tall, so the row would jump from above the band to below it. At most 8 drags; two in
    /// a row that move nothing (the content's end) stop early. An element in the header or the composer is never
    /// dragged into the band: it only has to be hittable.
    private func scrollIntoView(_ element: XCUIElement, in app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        guard element.waitForExistence(timeout: 5) else {
            XCTFail("\(element) is not in the chat, so it cannot be scrolled into view", file: file, line: line)
            return
        }
        let identifier = element.identifier
        var band = chatBand(in: app, locating: identifier)
        let isChrome = band.place == .header || band.place == .chrome
        var frame = element.frame
        var drags = 0, stalled = 0
        var stopped: String?
        while !isChrome, band.isComplete, !band.clears(frame), drags < 8, stalled < 2 {
            guard frame.height <= band.height else {
                stopped = "it is taller than the band"
                break
            }
            dragTranscript(in: app, by: band.midY - frame.midY, within: band)
            drags += 1
            waitUntilStill(element, quietFor: 0.45, timeout: 3)
            let moved = element.frame
            stalled = moved == frame ? stalled + 1 : 0
            frame = moved
            band = chatBand(in: app, locating: identifier)
        }
        waitUntilStill(element, quietFor: 0.8, timeout: 6)
        band = chatBand(in: app, locating: identifier)
        frame = element.frame
        let hittable = element.isHittable
        let how: String = stopped ?? "\(drags) drags"
        XCTAssertTrue(
            band.isComplete && (isChrome || band.clears(frame)) && hittable,
            "\(identifier) must be fully inside the chat's visible band and hittable before it is tapped (\(how)): "
                + "element \(ChatBand.span(frame)), hittable \(hittable); \(band)",
            file: file, line: line)
    }

    /// Moves the transcript by `distance` points (positive brings earlier rows down), capped so the touch starts and
    /// ends 24 pt inside the band. It touches the transcript's 16 pt left gutter, so it never presses a row's control,
    /// and never the header or composer (which do not scroll) or the keyboard (`.scrollDismissesKeyboard(.interactively)`
    /// would take it down). A drag, not a tap: it moves at least 30 pt, starting after 0.1 s.
    private func dragTranscript(in app: XCUIApplication, by distance: CGFloat, within band: ChatBand) {
        let inset: CGFloat = 24, shortest: CGFloat = 30
        let room = band.height - 2 * inset
        guard room >= shortest, abs(distance) >= 1 else { return }
        let length = min(room, max(shortest, abs(distance)))
        let step = distance < 0 ? -length : length
        let x = (band.conversation?.minX ?? 0) + 10
        let startY = step > 0 ? band.top + inset : band.bottom - inset
        let origin = app.coordinate(withNormalizedOffset: .zero)
        origin.withOffset(CGVector(dx: x, dy: startY))
            .press(forDuration: 0.1, thenDragTo: origin.withOffset(CGVector(dx: x, dy: startY + step)),
                   withVelocity: .slow, thenHoldForDuration: 0.3)
    }

    /// Returns once `element` has reported the same frame for `quiet` seconds, or `timeout` has passed.
    private func waitUntilStill(_ element: XCUIElement, quietFor quiet: TimeInterval, timeout: TimeInterval) {
        var last = element.frame
        var stableSince = Date()
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            RunLoop.current.run(until: Date().addingTimeInterval(0.15))
            let frame = element.frame
            if frame != last {
                last = frame
                stableSince = Date()
            } else if Date().timeIntervalSince(stableSince) > quiet {
                break
            }
        }
    }

    // MARK: KRI-443 live plan feed

    /// Launches the v2 creation flow with the staged `plan_block` fixture and taps Create, leaving the app
    /// on the live feed.
    private func launchLivePlanFeed(
        reduceMotion: Bool, reduceTransparency: Bool = false, cancel: String? = nil, capability: Bool = true,
        device: Bool = false, followup: Bool = false, contractV2: Bool = false, review: Bool = false,
        syncFailure: Bool = false,
        thoughts: String? = nil,
        environment: [String: String] = [:]
    ) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        if capability { app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS"] = "1" }
        // Live-plan contract v2: structured payloads, 8 sections (post_caption), Review entry points.
        if contractV2 || review { app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS_VERSION"] = "2" }
        // The contract-v2 server model behind the Review sheet: GET /plan, scoped turns, per-section undo.
        if review { app.launchEnvironment["KRIA_CHAT_PLAN_REVIEW"] = "1" }
        if followup { app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS_FOLLOWUP"] = "1" }
        if let thoughts { app.launchEnvironment["KRIA_CHAT_THOUGHTS"] = thoughts }
        if device {
            app.launchEnvironment["KRIA_CHAT_DEVICE_RENDER"] = "ready"
            app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS_DEVICE"] = "1"
        }
        if syncFailure { app.launchEnvironment["KRIA_CHAT_DEVICE_SYNC_FAILURE"] = "1" }
        if reduceMotion { app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1" }
        if reduceTransparency { app.launchEnvironment["UI_TEST_REDUCE_TRANSPARENCY"] = "1" }
        if let cancel { app.launchEnvironment["KRIA_CHAT_PLAN_BLOCKS_CANCEL"] = cancel }
        app.launchEnvironment.merge(environment) { _, new in new }
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let next = app.buttons["Send clips"]
        XCTAssertTrue(next.waitForExistence(timeout: 5))
        next.tap()
        let confirm = app.buttons["Create this video"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 10))
        confirm.tap()
        return app
    }

    private func planBlockValue(_ app: XCUIApplication, _ section: String) -> String {
        (app.buttons["plan-feed.block.\(section)"].value as? String) ?? ""
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let capture = XCTAttachment(screenshot: app.screenshot())
        capture.name = name
        capture.lifetime = .keepAlways
        add(capture)
    }

    func testLivePlanFeedFullSequence() {
        let app = launchLivePlanFeed(reduceMotion: false)
        let feed = app.otherElements["plan-feed"]
        XCTAssertTrue(feed.waitForExistence(timeout: 30), "the feed replaces the thinking and rendering wait")
        XCTAssertFalse(app.staticTexts["I’m shaping your video"].exists)
        // Waiting sections show as chips under "Coming up".
        XCTAssertTrue(app.staticTexts["plan-feed.waiting-heading"].waitForExistence(timeout: 10))
        XCTAssertTrue(eventually(timeout: 10) { app.descendants(matching: .any)["plan-feed.chip.look"].exists || self.planBlockValue(app, "look") != "" })
        attach(app, "plan-feed-waiting")

        // Title decides first and is expanded as the newest; clips then takes over and title collapses.
        XCTAssertTrue(eventually(timeout: 30) { self.planBlockValue(app, "title").hasPrefix("decided") })
        XCTAssertTrue(eventually(timeout: 30) { self.planBlockValue(app, "clips").hasPrefix("decided") })
        XCTAssertTrue(eventually(timeout: 10) { !app.descendants(matching: .any)["plan-feed.change.title"].exists },
                      "an older decision collapses to a one-line row")
        attach(app, "plan-feed-midway")

        // Everything decided: the status line turns to "Making your video" on an indeterminate track, then the
        // Review plan entry that expands every block.
        let title = app.staticTexts["plan-feed.title"]
        XCTAssertTrue(eventually(timeout: 60) { title.label == "Making your video" })
        XCTAssertEqual(app.otherElements["plan-feed.progress"].value as? String ?? app.descendants(matching: .any)["plan-feed.progress"].value as? String, "in progress")
        // Rows are tapped only once every section is decided: before that, each new section moves the rows between
        // XCUITest reading a frame and tapping it (KRI-1379). The last section, and a row after each tap, still spring
        // into place, so each tap waits for the row to hold still. Look is the newest, so it starts open, and it sits
        // above the panel; the first rows are under the header by now.
        let look = app.buttons["plan-feed.block.look"]
        let lookChange = app.descendants(matching: .any)["plan-feed.change.look"]
        XCTAssertTrue(holdsStill(look), "the newest row settles")
        look.tap()
        XCTAssertTrue(eventually(timeout: 5) { !lookChange.exists }, "tapping an open row collapses it")
        XCTAssertTrue(holdsStill(look), "the collapsed row settles")
        look.tap()
        XCTAssertTrue(eventually(timeout: 5) { lookChange.exists }, "tapping the collapsed row expands it again")
        let review = app.buttons["plan-feed.review"]
        XCTAssertTrue(review.waitForExistence(timeout: 5))
        XCTAssertTrue(planBlockValue(app, "overlays").contains("Not used"), "a skipped section counts as decided")
        review.tap()
        for section in ["title", "clips", "captions", "music", "sfx", "look"] {
            XCTAssertTrue(app.descendants(matching: .any)["plan-feed.change.\(section)"].waitForExistence(timeout: 5), "\(section) expanded in review")
        }
        XCTAssertFalse(app.descendants(matching: .any)["plan-feed.change.overlays"].exists, "a section that is not used has nothing to change")
        XCTAssertFalse(app.buttons["plan-feed-review-cta"].exists, "an older server has no Review view, so no Review CTA")
        attach(app, "plan-feed-review")
        // ReadyStage is unchanged once the render finishes.
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 60))
        XCTAssertFalse(feed.exists)
        // The ready stage is just the video and what to do next: no "first cut" header, no Review row, no render notes.
        XCTAssertFalse(app.staticTexts["Your first cut is ready"].exists)
        XCTAssertFalse(app.buttons["plan-feed-review-cta"].exists)
        XCTAssertFalse(app.buttons["project-review-entry"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.descendants(matching: .any)["chat.job.renderNotes"].exists)
    }

    /// Contract v2: structured payloads render rich cards, a malformed payload falls back to its summary, the 8th
    /// section (post caption) shows, and the finished feed says "Making your video" with no Review CTA (Review opens
    /// from a card's Change).
    func testLivePlanFeedRendersStructuredPayloadsAndOffersReview() {
        // `review` also serves the Review sheet's server model, which the card's Change hand-off at the end needs.
        let app = launchLivePlanFeed(reduceMotion: true, review: true)
        let feed = app.otherElements["plan-feed"]
        XCTAssertTrue(feed.waitForExistence(timeout: 30))
        XCTAssertTrue(app.staticTexts["Making your video"].waitForExistence(timeout: 10))
        let stop = app.buttons["plan-feed-stop"]
        XCTAssertTrue(stop.waitForExistence(timeout: 10))
        assertTouchTarget(stop.frame.height)
        XCTAssertFalse(app.buttons["plan-feed-review-cta"].exists, "no Review CTA while sections are still being decided")
        XCTAssertFalse(app.buttons["Create this video"].exists || app.staticTexts["Create this video"].exists, "Create already happened")
        XCTAssertTrue(eventually(timeout: 20) { self.planBlockValue(app, "title") == "deciding" || self.planBlockValue(app, "title").hasPrefix("decided") })
        attach(app, "plan-feed-v2-deciding")
        XCTAssertTrue(eventually(timeout: 30) { self.planBlockValue(app, "clips").hasPrefix("decided") })
        attach(app, "plan-feed-v2-clips")

        let title = app.staticTexts["plan-feed.title"]
        XCTAssertTrue(eventually(timeout: 90) { title.label == "Making your video" }, "post_caption is the 8th section, then the video is made")
        XCTAssertEqual(app.descendants(matching: .any)["plan-feed.progress"].value as? String, "in progress")
        XCTAssertTrue(app.staticTexts["Your plan is ready"].exists)
        XCTAssertTrue(self.planBlockValue(app, "sfx").contains("4 sound effects"), "a malformed payload falls back to the summary")
        XCTAssertTrue(self.planBlockValue(app, "post_caption").contains("Slow summer days in Bodrum"))

        XCTAssertFalse(app.buttons["plan-feed-review-cta"].exists, "Review opens from a card's Change, not a CTA")
        XCTAssertFalse(app.buttons["plan-feed.review"].exists, "v2 has no expand-all toggle")
        attach(app, "plan-feed-v2-ready")

        // Opening a collapsed row shows its structured content.
        app.buttons["plan-feed.block.captions"].tap()
        let lines = app.descendants(matching: .any)["plan-feed.captions.captions"]
        XCTAssertTrue(lines.waitForExistence(timeout: 5))
        XCTAssertTrue(lines.label.contains("Slow mornings."))
        XCTAssertTrue(app.descendants(matching: .any)["plan-feed.change.captions"].isEnabled, "Change is live on a v2 server")
        attach(app, "plan-feed-v2-captions-open")
        XCTAssertFalse(app.descendants(matching: .any)["plan-feed.change.post_caption"].exists, "a post caption is display only")

        // A feed card's Change opens Review with that section flagged (the card is already open above).
        element(app, "plan-feed.change.captions").tap()
        XCTAssertTrue(element(app, "review-chip-captions").waitForExistence(timeout: 15), "the card's Change flags that section")
        XCTAssertTrue(eventually(timeout: 5) { self.sectionValue(app, "captions") == "flagged" })
        XCTAssertFalse(element(app, "review-chip-music").exists)
        // Un-flagging from the card works the same as from the chip.
        reveal(app, "review-change-captions").tap()
        XCTAssertTrue(eventually(timeout: 5) { !self.element(app, "review-chip-captions").exists })
        XCTAssertFalse(element(app, "review-update-video").isEnabled)
    }

    /// KRI-627: while Kria thinks the chat shows ONE line (the latest step); the full thought, code included,
    /// only appears when the creator taps it. `hold` keeps the turn streaming for the whole test.
    func testLiveThoughtShowsOneLineSummaryAndExpandsOnTap() {
        let app = launchLivePlanFeed(reduceMotion: true, followup: true, thoughts: "hold")
        sendFollowup(app)

        let toggle = element(app, "thought-summary-toggle")
        XCTAssertTrue(toggle.waitForExistence(timeout: 30), "the live thought must appear as a single tappable line")
        XCTAssertTrue(toggle.label.contains("Matching the Lisbon title to your clip"), "headline is the latest step, got: \(toggle.label)")
        XCTAssertFalse(toggle.label.contains("Reading your direction"), "only the latest step is summarised, got: \(toggle.label)")
        XCTAssertEqual(toggle.value as? String, "Collapsed")
        XCTAssertFalse(element(app, "thought-summary-detail").exists, "the full thought must stay hidden until tapped")
        attach(app, "thought-live-collapsed")

        toggle.tap()
        let detail = element(app, "thought-summary-detail")
        XCTAssertTrue(detail.waitForExistence(timeout: 5))
        XCTAssertTrue(detail.label.contains("Checking which moment of the clip"), "expanded text shows the full thought, got: \(detail.label)")
        XCTAssertEqual(toggle.value as? String, "Expanded")
        attach(app, "thought-live-expanded")

        toggle.tap()
        XCTAssertTrue(eventually(timeout: 5) { !self.element(app, "thought-summary-detail").exists }, "tapping again collapses it")
    }

    /// KRI-627: once the reply lands the thought stays as a collapsed "Thought for Ns" line.
    func testFinishedThoughtStaysCollapsedUntilTapped() {
        let app = launchLivePlanFeed(reduceMotion: true, followup: true, thoughts: "1")
        sendFollowup(app)
        XCTAssertTrue(app.staticTexts["Kria: Review the Lisbon title edit before saving."].waitForExistence(timeout: 90))
        let toggle = element(app, "thought-summary-toggle")
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        // The live row hands over to the finished one right after the reply lands.
        XCTAssertTrue(eventually(timeout: 15) { toggle.label == "Thought for 3s" }, "got: \(toggle.label)")
        XCTAssertEqual(toggle.value as? String, "Collapsed")
        XCTAssertFalse(element(app, "thought-summary-detail").exists, "a finished thought stays collapsed")
        attach(app, "thought-completed")

        toggle.tap()
        XCTAssertTrue(element(app, "thought-summary-detail").waitForExistence(timeout: 5))
    }

    private func sendFollowup(_ app: XCUIApplication) {
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 100))
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        composer.typeText("Add a new title Lisbon. Animate it")
        app.buttons["Send message"].tap()
    }

    func testReadyVideoFollowupWaitsWithoutReplayingPriorPlan() {
        let app = launchLivePlanFeed(reduceMotion: true, followup: true)
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 100))
        XCTAssertFalse(app.otherElements["plan-feed"].exists)
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        composer.typeText("Add a new title Lisbon. Animate it")
        app.buttons["Send message"].tap()
        let thinking = app.descendants(matching: .any)["chat-thinking"]
        XCTAssertTrue(thinking.waitForExistence(timeout: 5))
        XCTAssertFalse(app.otherElements["plan-feed"].exists, "the old render plan must not become the edit's waiting row")
        // The fixture delivers an old render event before the current edit's response.
        XCTAssertTrue(eventually(timeout: 5) { app.staticTexts["Kria: Late prior render event"].exists })
        XCTAssertTrue(thinking.exists, "a late event from the prior turn must not end the edit wait")
        XCTAssertFalse(app.otherElements["plan-feed"].exists)
        XCTAssertTrue(app.staticTexts["Kria: Review the Lisbon title edit before saving."].waitForExistence(timeout: 20))
        XCTAssertTrue(eventually(timeout: 5) { !thinking.exists })
        XCTAssertFalse(app.otherElements["plan-feed"].exists)
        attach(app, "ready-video-editor-followup")
    }

    /// iPhone accounts: the server plans in ~1s (all decided) and the phone builds the video. The feed must stay
    /// on screen for the whole device build, advance with the phone's real stages, and Stop must cancel the
    /// device render (the server cancel route 409s for those).
    func testLivePlanFeedStaysLiveAcrossTheDeviceBuild() {
        let app = launchLivePlanFeed(reduceMotion: true, device: true)
        let feed = app.otherElements["plan-feed"]
        XCTAssertTrue(feed.waitForExistence(timeout: 30))
        XCTAssertFalse(app.descendants(matching: .any)["device-render-status"].firstMatch.exists, "the feed hosts the device build")
        attach(app, "plan-feed-device-start")

        // Work order the device follows. A section may only show decided once every earlier one has.
        let order = ["clips", "music", "title", "captions", "look", "sfx"]
        var sawPartial = false
        let finished = eventually(timeout: 90) {
            if app.buttons["device-render-play"].exists { return true }
            // One query reads the feed's existence and value together (per-row reads race the advancing build, and an
            // `exists` followed by `value` races the hand-over). When the feed is gone, the finished build's player
            // must be there: the app swaps the two in one step, only this test's queries are separate, so the player
            // gets a short wait to appear. A feed gone with no export still fails.
            guard let element = try? feed.snapshot() else {
                let handedOver = app.buttons["device-render-play"].waitForExistence(timeout: 3)
                XCTAssertTrue(handedOver, "the feed stays visible until an export exists")
                return handedOver
            }
            let snapshot = (element.value as? String ?? "").split(separator: ",").reduce(into: [String: String]()) { result, pair in
                let parts = pair.split(separator: "=")
                if parts.count == 2 { result[String(parts[0])] = String(parts[1]) }
            }
            guard snapshot.count == 7 else { return false }
            let decided = order.map { snapshot[$0] == "decided" }
            if let firstOpen = decided.firstIndex(of: false) {
                XCTAssertFalse(decided[firstOpen...].contains(true), "sections advance in order: \(decided)")
                if firstOpen > 0 { sawPartial = true }
            }
            return false
        }
        XCTAssertTrue(finished, "the completed build hands over to playback")
        XCTAssertTrue(sawPartial, "sections decided progressively, not all at once")
        XCTAssertTrue(app.buttons["device-render-play"].waitForExistence(timeout: 10))
        XCTAssertFalse(feed.exists)
        attach(app, "plan-feed-device-done")
    }

    func testFinishedPhoneVideoKeepsPlaybackAndEditorWhileSyncRetries() {
        let app = launchLivePlanFeed(reduceMotion: true, device: true, syncFailure: true)
        let play = app.buttons["device-render-play"]
        XCTAssertTrue(play.waitForExistence(timeout: 60), app.debugDescription)
        for _ in 0..<4 {
            XCTAssertTrue(play.exists, "A sync retry must not replace a finished video with the plan feed")
            XCTAssertFalse(app.staticTexts["Your plan is ready"].exists)
            RunLoop.current.run(until: Date().addingTimeInterval(1))
        }
        let editor = app.buttons["workspace-mode-editor"]
        XCTAssertTrue(editor.exists, "The finished local edit stays accessible")
        attach(app, "local-video-sync-retry")
        editor.tap()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview"].firstMatch.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertFalse(app.descendants(matching: .any)["native-editor-load-failed"].firstMatch.exists)
        XCTAssertTrue(app.descendants(matching: .any)["Video preview"].firstMatch.waitForExistence(timeout: 20), app.debugDescription)
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-clip-1"].firstMatch.exists)
        let playback = app.buttons["native-editor-play-pause"]
        playback.tap()
        XCTAssertTrue(eventually(timeout: 10) { playback.label == "Pause preview" }, app.debugDescription)
        XCTAssertFalse(app.buttons["native-editor-retry-source-preview"].exists)
        attach(app, "local-video-editor-open")
    }

    func testLivePlanFeedStopCancelsTheDeviceRender() {
        let app = launchLivePlanFeed(reduceMotion: true, device: true)
        let stop = app.buttons["plan-feed-stop"]
        XCTAssertTrue(stop.waitForExistence(timeout: 30))
        XCTAssertFalse(app.staticTexts["This video can’t be stopped any more."].exists)
        stop.tap()
        // A stopped device render hands over to the status card (retry / find originals), not a server 409 message.
        XCTAssertTrue(app.descendants(matching: .any)["device-render-status"].firstMatch.waitForExistence(timeout: 20))
        XCTAssertFalse(app.otherElements["plan-feed"].exists)
        // A Stop is the creator's pause: resumable, never "needs attention".
        XCTAssertTrue(app.staticTexts["Rendering paused"].waitForExistence(timeout: 10))
        XCTAssertEqual(app.buttons["device-render-retry"].label, "Resume")
        XCTAssertFalse(app.staticTexts["This edit needs your attention"].exists)
        attach(app, "plan-feed-device-stopped")
    }

    func testLivePlanFeedStopCancelsTheRender() {
        let app = launchLivePlanFeed(reduceMotion: true)
        let stop = app.buttons["plan-feed-stop"]
        XCTAssertTrue(stop.waitForExistence(timeout: 30))
        assertTouchTarget(stop.frame.height)
        XCTAssertTrue(eventually(timeout: 20) { self.planBlockValue(app, "title") != "" })
        stop.tap()
        XCTAssertTrue(eventually(timeout: 20) { !app.otherElements["plan-feed"].exists }, "a stopped render leaves the feed")
        XCTAssertFalse(app.buttons["Open editor"].exists)
        attach(app, "plan-feed-stopped")
    }

    /// KRI-1843 A: a Stop is the creator's own choice. The server sends the stopped job as `cancelled` +
    /// `cancelled_by_user` with its generic English failure line; the chat says she stopped it and keeps a way to reply,
    /// never "Your video wasn’t made" or the server's line. No remake offer: a remake does not yet keep her chat edits.
    func testLivePlanFeedStopIsNotShownAsAFailure() {
        let app = launchLivePlanFeed(reduceMotion: true)
        let stop = app.buttons["plan-feed-stop"]
        XCTAssertTrue(stop.waitForExistence(timeout: 30))
        stop.tap()
        XCTAssertTrue(eventually(timeout: 20) { !app.otherElements["plan-feed"].exists }, "a stopped render leaves the feed")
        func text(_ fragment: String) -> XCUIElement {
            app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", fragment)).firstMatch
        }
        let stopped = text("You stopped this video"), failed = text("Your video wasn’t made")
        XCTAssertTrue(eventually(timeout: 10) { stopped.exists || failed.exists }, app.debugDescription)
        attach(app, "plan-feed-stopped-card")
        XCTAssertTrue(stopped.exists, "the stop reads as hers")
        XCTAssertFalse(failed.exists, "a stop is not a failure")
        XCTAssertFalse(text("went wrong").exists, "the server's failure line stays off the card")
        XCTAssertFalse(app.buttons["stopped-stage-make-again"].exists, "no remake offer on a stopped card")
        XCTAssertFalse(text("again").exists, "the card copy offers no remake either")
        let reply = app.buttons["stopped-stage-reply"]
        XCTAssertTrue(reply.exists)
        assertTouchTarget(reply.frame.height)
        XCTAssertFalse(app.buttons["Open editor"].exists)

        // The projects drawer agrees with the card: her stop, not "Needs attention".
        app.buttons["Open projects"].tap()
        func labelled(_ fragment: String) -> XCUIElement {
            app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", fragment)).firstMatch
        }
        XCTAssertTrue(eventually(timeout: 10) { labelled("Stopped").exists }, app.debugDescription)
        XCTAssertFalse(labelled("Needs attention").exists)
        app.buttons["Close projects"].tap()
        XCTAssertTrue(eventually(timeout: 5) { !app.buttons["drawer-new-chat"].exists })

        // "Reply to Kria" puts her in the chat box to say what to change.
        app.buttons["stopped-stage-reply"].tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "Reply opens the keyboard on the chat box")
    }

    func testLivePlanFeedStopHidesWhenTheRenderCannotBeCancelled() {
        let app = launchLivePlanFeed(reduceMotion: true, cancel: "unavailable")
        let stop = app.buttons["plan-feed-stop"]
        XCTAssertTrue(stop.waitForExistence(timeout: 30))
        stop.tap()
        XCTAssertTrue(app.staticTexts["plan-feed.stop-message"].waitForExistence(timeout: 10))
        XCTAssertTrue(eventually(timeout: 5) { !app.buttons["plan-feed-stop"].exists })
        XCTAssertTrue(app.otherElements["plan-feed"].exists, "the render carries on")
    }

    // MARK: - Live plan & review: the Review your video sheet

    private let reviewSections = ["title", "clips", "captions", "music", "sfx", "overlays", "look", "post_caption"]

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// While a section updates, the sheet swaps its text field for plain text with no identifier. Reading
    /// `.value` of a missing element records a failure instead of returning, so a poll that lands in that
    /// window failed the test before `eventually` could retry (KRI-1538).
    private func fieldText(_ app: XCUIApplication, _ id: String) -> String {
        let field = element(app, id)
        return field.exists ? field.value as? String ?? "" : ""
    }

    /// Scrolls the sheet until the element sits in the clear middle band (above the floating panel, below the
    /// header), then returns it. The bottom panel floats over the cards, so a bare tap can land on the glass.
    private func reveal(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        let target = element(app, id)
        XCTAssertTrue(target.waitForExistence(timeout: 10), "\(id) exists")
        let window = app.windows.firstMatch
        for _ in 0..<10 {
            let height = window.frame.height
            let y = target.frame.midY
            if y > 200 && y < height * 0.6 { break }
            let from = window.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: y >= height * 0.6 ? 0.62 : 0.3))
            let to = window.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: y >= height * 0.6 ? 0.38 : 0.55))
            from.press(forDuration: 0.05, thenDragTo: to)
        }
        return target
    }

    /// The feed finishes, a card's Change opens the sheet. The card's section arrives flagged, so it is un-flagged
    /// again and the sheet starts idle. Returns once every card is on screen.
    private func openReviewFromFeed(_ app: XCUIApplication) {
        let status = app.staticTexts["plan-feed.title"]
        XCTAssertTrue(status.waitForExistence(timeout: 100))
        XCTAssertTrue(eventually(timeout: 100) { status.label == "Making your video" }, "every section decided")
        app.buttons["plan-feed.block.look"].tap()
        let change = element(app, "plan-feed.change.look")
        XCTAssertTrue(change.waitForExistence(timeout: 10), "an opened card offers Change")
        change.tap()
        XCTAssertTrue(app.otherElements["review-section-title"].waitForExistence(timeout: 15), "the Review sheet opens")
        XCTAssertTrue(element(app, "review-chip-look").waitForExistence(timeout: 15), "the card's Change flags its section")
        reveal(app, "review-change-look").tap()
        XCTAssertTrue(eventually(timeout: 5) { !self.element(app, "review-chip-look").exists })
        XCTAssertTrue(element(app, "review-change-captions").waitForExistence(timeout: 15), "the snapshot makes sections changeable")
    }

    private func sectionValue(_ app: XCUIApplication, _ section: String) -> String {
        app.otherElements["review-section-\(section)"].value as? String ?? ""
    }

    /// Flag Captions and Music, ask for something, press Update video and wait for the Updated state.
    private func updateCaptionsAndMusic(_ app: XCUIApplication, screenshots: Bool = true) {
        reveal(app, "review-change-captions").tap()
        reveal(app, "review-change-music").tap()
        XCTAssertTrue(element(app, "review-chip-captions").waitForExistence(timeout: 5), "a flagged section becomes a chip")
        XCTAssertTrue(element(app, "review-chip-music").exists)
        XCTAssertTrue(eventually(timeout: 5) { self.sectionValue(app, "captions") == "flagged" && self.sectionValue(app, "music") == "flagged" })
        let prompt = element(app, "review-prompt-field")
        prompt.tap()
        prompt.typeText("Shorter captions, and something more upbeat")
        if screenshots { attach(app, "review-flagged") }
        let update = element(app, "review-update-video")
        XCTAssertTrue(update.isEnabled)
        update.tap()
        XCTAssertTrue(element(app, "review-updating").waitForExistence(timeout: 10), "the panel switches to Updating")
        XCTAssertTrue(eventually(timeout: 10) { self.sectionValue(app, "captions") == "updating" }, "flagged cards show as being redone")
        XCTAssertNotEqual(sectionValue(app, "sfx"), "updating", "an unflagged section keeps its card")
        if screenshots { attach(app, "review-updating") }
        XCTAssertTrue(element(app, "review-updated-captions").waitForExistence(timeout: 60), "the update finishes with an Updated pill")
        XCTAssertTrue(element(app, "review-updated-music").exists)
    }

    func testReviewPlanFlagsUpdatesAndUndoesASectionFromTheFeedCTA() {
        let app = launchLivePlanFeed(reduceMotion: true, review: true)
        openReviewFromFeed(app)

        // Every section is there, in order, with the right affordances.
        for section in reviewSections { XCTAssertTrue(app.otherElements["review-section-\(section)"].exists, "\(section) card") }
        XCTAssertEqual(sectionValue(app, "overlays"), "not used")
        XCTAssertEqual(sectionValue(app, "post_caption"), "read only")
        XCTAssertFalse(element(app, "review-change-overlays").exists, "a section that is not used has nothing to change")
        XCTAssertFalse(element(app, "review-change-post_caption").exists, "a post caption is display only")
        XCTAssertTrue(element(app, "review-change-sfx").exists, "a malformed payload still shows its summary and can be changed")
        XCTAssertFalse(element(app, "review-update-video").isEnabled, "nothing flagged yet")
        XCTAssertTrue(element(app, "review-keep-as-is").exists)
        XCTAssertEqual(fieldText(app, "review-edit-caption-c2"), "Salt, sun, sand.")
        attach(app, "review-idle")

        updateCaptionsAndMusic(app)
        XCTAssertFalse(element(app, "review-updated-sfx").exists, "only the flagged sections changed")
        XCTAssertTrue(element(app, "review-summary").label.contains("captions and music"), "the assistant summary is shown")
        XCTAssertTrue(element(app, "review-was-captions").label.hasPrefix("Was 4 lines"))
        XCTAssertEqual(fieldText(app, "review-edit-caption-c2"), "Salt, sun.")
        XCTAssertTrue(element(app, "review-changed-line-c2").exists, "changed lines are marked")
        XCTAssertFalse(element(app, "review-changed-line-c1").exists, "unchanged lines are not")
        XCTAssertTrue(element(app, "review-undo-all").exists)
        XCTAssertTrue(element(app, "review-done").exists)
        attach(app, "review-updated")

        // Undo one section: only captions come back, as another update that can itself be undone.
        reveal(app, "review-undo-captions").tap()
        XCTAssertTrue(eventually(timeout: 60) { self.fieldText(app, "review-edit-caption-c2") == "Salt, sun, sand." }, "the previous captions are restored")
        XCTAssertTrue(element(app, "review-updated-captions").waitForExistence(timeout: 30), "the restored section is marked changed, so Undo toggles")
        XCTAssertFalse(element(app, "review-updated-music").exists, "the music update from the earlier job is not part of this one")
        XCTAssertTrue(element(app, "review-was-captions").label.contains("4 lines · shorter"))
        attach(app, "review-undone")
    }

    /// Append-only chat: the first video renders, then an update renders a second one. Every row the chat drew keeps
    /// its place (`chat.rowMoved` counts any rebuild that moved a row or put a new one above it), and the update's
    /// rows land at the bottom. The fake server stamps turns on approvals and renders as the real one does.
    func testRenderingTwiceOnlyAddsRowsAtTheBottom() {
        let app = launchLivePlanFeed(reduceMotion: true, review: true,
                                     environment: ["KRIA_PERF_COUNTERS": "1", "KRIA_CHAT_TURN_STAMPS": "1"])
        openReviewFromFeed(app)
        updateCaptionsAndMusic(app, screenshots: false)
        let done = element(app, "review-done")
        XCTAssertTrue(done.waitForExistence(timeout: 10))
        done.tap()
        XCTAssertTrue(eventually(timeout: 10) { !app.otherElements["review-section-title"].exists }, "the Review sheet closes")
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        attach(app, "append-only-render-twice")
        let counts = perfCounters(app)
        XCTAssertNotNil(counts["timeline.build"], "the probe reads the chat's counters")
        XCTAssertNil(counts["chat.rowMoved"], "no row moved or landed above one already drawn")
    }

    private func perfCounters(_ app: XCUIApplication) -> [String: Int] {
        var result: [String: Int] = [:]
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { XCTFail("the perf-counters probe is mounted"); return result }
        for line in probe.label.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1)
            if parts.count == 2, let value = Int(parts[1]) { result[String(parts[0])] = value }
        }
        return result
    }

    func testReviewPlanUndoAllPutsEverythingBack() {
        let app = launchLivePlanFeed(reduceMotion: true, review: true)
        openReviewFromFeed(app)
        updateCaptionsAndMusic(app, screenshots: false)
        XCTAssertEqual(fieldText(app, "review-edit-caption-c2"), "Salt, sun.")
        XCTAssertTrue(app.staticTexts["Golden Hour"].exists, "the update swapped the track")
        element(app, "review-undo-all").tap()
        XCTAssertTrue(eventually(timeout: 60) { self.fieldText(app, "review-edit-caption-c2") == "Salt, sun, sand." }, "undo all restores the captions")
        XCTAssertTrue(app.staticTexts["Sunday Drive"].waitForExistence(timeout: 30), "and the track")
        XCTAssertTrue(element(app, "review-summary").waitForExistence(timeout: 30))
        attach(app, "review-undo-all")
    }

    func testReviewPlanManualEditsOfTitleCaptionsAndMixFlagTheirSections() {
        let app = launchLivePlanFeed(reduceMotion: true, review: true)
        openReviewFromFeed(app)
        XCTAssertFalse(element(app, "review-chip-title").exists)

        // Typing in a field flags its section: no Change tap needed.
        _ = reveal(app, "review-change-title")
        let title = reveal(app, "review-edit-title")
        title.tap()
        title.typeText(" by the sea")
        XCTAssertTrue(element(app, "review-chip-title").waitForExistence(timeout: 5))
        let line = reveal(app, "review-edit-caption-c3")
        line.tap()
        line.typeText("!")
        XCTAssertTrue(element(app, "review-chip-captions").waitForExistence(timeout: 5))
        let slider = reveal(app, "review-mix-music_level")
        XCTAssertTrue(slider.waitForExistence(timeout: 5))
        slider.adjust(toNormalizedSliderPosition: 0.2)
        XCTAssertTrue(element(app, "review-chip-music").waitForExistence(timeout: 5))
        XCTAssertTrue(element(app, "review-update-video").isEnabled, "edits alone are enough to update, no prompt needed")
        attach(app, "review-manual-edits")

        // Removing a chip discards that section's edits.
        element(app, "review-chip-captions").tap()
        XCTAssertTrue(eventually(timeout: 5) { !self.element(app, "review-chip-captions").exists })
        XCTAssertEqual(fieldText(app, "review-edit-caption-c3"), "Golden hour.", "the caption edit is gone with its chip")

        element(app, "review-update-video").tap()
        XCTAssertTrue(element(app, "review-updated-title").waitForExistence(timeout: 60))
        XCTAssertTrue(element(app, "review-updated-music").exists)
        XCTAssertFalse(element(app, "review-updated-captions").exists, "captions were not sent")
        XCTAssertTrue(fieldText(app, "review-edit-title").contains("by the sea"), "the typed title landed: \(fieldText(app, "review-edit-title"))")
        let level = fieldText(app, "review-mix-music_level")
        XCTAssertTrue(level.hasSuffix("percent") && (Int(level.split(separator: " ").first ?? "") ?? 0) <= 30, "the new mix level landed: \(level)")
        attach(app, "review-manual-edits-updated")
    }

    func testFinishedVideoHasNoReviewRowOrRenderNotes() {
        let app = launchLivePlanFeed(reduceMotion: true, review: true)
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 120))
        XCTAssertFalse(app.buttons["project-review-entry"].waitForExistence(timeout: 3), "a finished video has no Review row")
        XCTAssertFalse(app.staticTexts["Your first cut is ready"].exists)
        XCTAssertFalse(app.descendants(matching: .any)["chat.job.renderNotes"].exists)
        XCTAssertFalse(app.otherElements["plan-feed"].exists)
    }

    func testSubmittedMessageAppearsWhileSendPreflightIsStillWaiting() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_SLIDE_POST_CAPS": "slow"]
        app.launch()
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 40))
        replaceSubmissionText("Keep the whole take", in: composer, app: app)
        // Capabilities become stale after 30 seconds. Their fixture response takes six seconds.
        Thread.sleep(forTimeInterval: 40)
        app.buttons["chat-send-message"].tap()
        let submitted = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: Keep the whole take"))
        XCTAssertTrue(submitted.firstMatch.waitForExistence(timeout: 2))
        XCTAssertNotEqual(composer.value as? String, "Keep the whole take")
        XCTAssertFalse(app.buttons["chat-send-message"].isEnabled)
        let status = app.staticTexts["chat-submission-status"]
        assertSubmissionStatusVisible(in: app, composer: composer)
        let fullyVisible = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            submitted.firstMatch.exists && submitted.firstMatch.frame.maxY <= status.frame.minY
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [fullyVisible], timeout: 2), .completed,
                       "The submitted bubble clears the composer and sending status")
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = "Submitted message during capability preflight"
        shot.lifetime = .keepAlways
        add(shot)
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 15))
        XCTAssertFalse(app.buttons["chat-retry-message"].exists)
        XCTAssertEqual(submitted.count, 1)
        app.terminate()
    }

    func testPendingSubmissionStatusStaysVisibleWithKeyboardOpenAndClosed() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1",
                                 "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_CHAT_SEND_DELAY": "15"]
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        composer.tap()
        composer.typeText("Keep this pending message visible")
        app.buttons["chat-send-message"].tap()
        assertSubmissionStatusVisible(in: app, composer: composer)
        attach(app, "Pending message keyboard open")
        tapEmptyHeader(in: app)
        XCTAssertTrue(eventually(timeout: 5) { !app.keyboards.firstMatch.exists })
        assertSubmissionStatusVisible(in: app, composer: composer)
        let bubble = app.staticTexts["You: Keep this pending message visible"]
        XCTAssertTrue(bubble.isHittable)
        XCTAssertLessThanOrEqual(bubble.frame.maxY, app.staticTexts["chat-submission-status"].frame.minY)
        attach(app, "Pending message keyboard closed")
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 25))
        app.terminate()
    }

    func testRejectedSubmissionRestoresDraftAndRetryDoesNotDuplicatePrompt() {
        checkSendFailure("reject")
    }

    func testUnconfirmedSubmissionRetriesOnePrompt() {
        checkSendFailure("offline")
    }

    func testAcknowledgedMessageIsNotRestoredWhenThePostResponseIsLost() {
        checkSendFailure("lost-response")
    }

    /// KRI-1841 FM9. Rewritten on purpose: the message used to wait for a Retry tap after relaunch; now the launch
    /// sweep sends it on its own, once, and the retyped draft stays.
    func testUnconfirmedSubmissionSurvivesAppRelaunch() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_PERF_DISK_STORE": "1",
                                 "KRIA_CHAT_LONG_HISTORY": "12", "KRIA_CHAT_SEND_FAILURE": "offline", "KRIA_CHAT_OFFLINE": "launch"]
        app.launch()
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 30))
        let message = "Keep this request after relaunch \(Int.random(in: 100000...999999))"
        replaceSubmissionText(message, in: composer, app: app)
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForExistence(timeout: 15))
        replaceSubmissionText(message, in: composer, app: app)
        XCUIDevice.shared.press(.home)
        app.activate()
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForExistence(timeout: 10), "still offline: the message keeps waiting")
        app.terminate()
        app.launchEnvironment.removeValue(forKey: "KRIA_CHAT_SEND_FAILURE")
        app.launchEnvironment.removeValue(forKey: "KRIA_CHAT_OFFLINE")
        app.launchArguments.removeAll { $0 == "-perf-reset" }
        app.launch()
        XCTAssertTrue(composer.waitForExistence(timeout: 30))
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30), "sent on its own after relaunch")
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForNonExistence(timeout: 10))
        let submitted = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: \(message)"))
        let found = submitted.firstMatch.waitForExistence(timeout: 10)
        if !found {
            print("Send recovery labels: \(app.staticTexts.allElementsBoundByIndex.map(\.label))")
            let shot = XCTAttachment(screenshot: app.screenshot())
            shot.name = "Recovery text diagnostic"
            shot.lifetime = .keepAlways
            add(shot)
        }
        XCTAssertTrue(found)
        XCTAssertEqual(submitted.count, 1)
        XCTAssertEqual(composer.value as? String, message, "A deliberately retyped draft survives relaunch and the re-send")
        replaceSubmissionText("", in: composer, app: app)
        app.terminate()
    }

    /// KRI-1841 FM8: the POST is lost while the phone stays online; the next good poll re-sends it, no tap.
    func testLostSendHealsOnTheNextGoodPoll() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_CHAT_FIXTURE_MEDIA": "1",
                                 "KRIA_CHAT_SEND_FAILURE": "offline"]
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        composer.tap()
        composer.typeText("Keep my first clip")
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30))
        XCTAssertFalse(app.buttons["chat-retry-message"].exists)
        let submitted = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: Keep my first clip"))
        XCTAssertTrue(submitted.firstMatch.waitForExistence(timeout: 10))
        XCTAssertEqual(submitted.count, 1)
        app.terminate()
    }

    /// KRI-1841 FM10, the reported bug: one chat's unconfirmed message never stops another chat from sending.
    func testOtherChatsSendWhileOneMessageWaitsForTheConnection() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_CHAT_SEED_THREADS": "3",
                                 "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_CHAT_SEND_FAILURE": "offline", "KRIA_CHAT_OFFLINE": "until-foreground"]
        app.launch()
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 30))
        // This test ends in Chat 2 and the app reopens the last chat, so a reset launch has to forget it: when it did
        // not, every run after the first wrote its waiting message in Chat 2 and found Send off there, correctly.
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Chat 1, message")).firstMatch
            .waitForExistence(timeout: 10), "a reset launch opens the newest chat, not the one open last")
        let first = "Waiting for the connection \(Int.random(in: 100000...999999))"
        replaceSubmissionText(first, in: composer, app: app)
        app.buttons["chat-send-message"].tap()
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForExistence(timeout: 15))
        openSubmissionChat("Chat 2", in: app)
        let second = "Another chat still sends \(Int.random(in: 100000...999999))"
        replaceSubmissionText(second, in: composer, app: app)
        // A chat with nothing waiting sends; when it does not, the button's UI-test value names the term holding it.
        let otherSend = app.buttons["chat-send-message"]
        XCTAssertTrue(eventually(timeout: 3) { otherSend.isEnabled },
                      "another chat's Send stays on; held by: \(otherSend.value as? String ?? "?")")
        // Back online: the waiting message goes on its own, once.
        XCUIDevice.shared.press(.home)
        app.activate()
        openSubmissionChat("Chat 1", in: app)
        let firstSent = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: \(first)"))
        XCTAssertTrue(firstSent.firstMatch.waitForExistence(timeout: 30), "the waiting message went once the connection was back")
        XCTAssertEqual(firstSent.count, 1)
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForNonExistence(timeout: 10))
        // And the other chat sends.
        openSubmissionChat("Chat 2", in: app)
        replaceSubmissionText(second, in: composer, app: app)
        app.buttons["chat-send-message"].tap()
        let secondSent = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: \(second)"))
        XCTAssertTrue(secondSent.firstMatch.waitForExistence(timeout: 20))
        // Each message is in its own chat, once, after both sends have settled.
        XCTAssertEqual(secondSent.count, 1)
        XCTAssertEqual(firstSent.count, 0, "Chat 1's message is not in Chat 2")
        openSubmissionChat("Chat 1", in: app)
        XCTAssertTrue(firstSent.firstMatch.waitForExistence(timeout: 10))
        XCTAssertEqual(firstSent.count, 1, "the waiting message is not sent again by the other chat's send")
        XCTAssertEqual(secondSent.count, 0, "Chat 2's message is not in Chat 1")
        app.terminate()
    }

    func testReopenedChatSharesTheLiveSendAndReceivesItsRejectedDraft() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3",
                                 "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_CHAT_SEND_FAILURE": "reject", "KRIA_CHAT_SEND_DELAY": "20"]
        app.launch()
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 30))
        let message = "Keep the arrival \(Int.random(in: 100000...999999))"
        replaceSubmissionText(message, in: composer, app: app)
        app.buttons["chat-send-message"].tap()
        openSubmissionChat("Chat 2", in: app)
        openSubmissionChat("Chat 1", in: app)
        XCTAssertFalse(app.buttons["chat-send-message"].isEnabled, "The reopened view shares the original live request")
        XCTAssertFalse(app.buttons["chat-retry-message"].exists)
        let newerDraft = "Use a warmer ending"
        replaceSubmissionText(newerDraft, in: composer, app: app)
        let merged = message + "\n\n" + newerDraft
        let recovered = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@ AND enabled == true", merged), object: composer)
        XCTAssertEqual(XCTWaiter.wait(for: [recovered], timeout: 30), .completed)
        XCTAssertFalse(app.buttons["chat-retry-message"].exists)
        XCTAssertFalse(app.staticTexts["You: \(message)"].exists, "A rejected prompt is a draft rather than a sent bubble")
        let edited = merged + " and keep the sound"
        replaceSubmissionText(edited, in: composer, app: app)
        openSubmissionChat("Chat 2", in: app)
        openSubmissionChat("Chat 1", in: app)
        XCTAssertEqual(composer.value as? String, edited)
        replaceSubmissionText("", in: composer, app: app)
        app.terminate()
    }

    func testEditorChatDraftPersistsWhenReturningToTheMainChat() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3",
                                 "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1"]
        app.launch()
        let openEditor = app.buttons["Open editor"]
        XCTAssertTrue(openEditor.waitForExistence(timeout: 30))
        openEditor.tap()
        let kria = app.buttons["native-editor-conversation"]
        XCTAssertTrue(kria.waitForExistence(timeout: 15))
        kria.tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        XCTAssertTrue(sheet.waitForExistence(timeout: 10))
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        XCTAssertTrue(fields.firstMatch.waitForExistence(timeout: 10))
        let composer = fields.allElementsBoundByIndex.first(where: { $0.isHittable }) ?? fields.firstMatch
        let message = "Keep this editor draft \(Int.random(in: 100000...999999))"
        replaceSubmissionText(message, in: composer, app: app)
        let returnToEditor = sheet.buttons["Open editor"]
        var attempts = 0
        while !returnToEditor.isHittable && attempts < 4 { sheet.swipeUp(); attempts += 1 }
        XCTAssertTrue(returnToEditor.isHittable)
        returnToEditor.tap()
        XCTAssertTrue(sheet.waitForNonExistence(timeout: 5))
        app.buttons["native-editor-back"].tap()
        let mainComposer = app.textFields["Message Kria"]
        XCTAssertTrue(mainComposer.waitForExistence(timeout: 10))
        XCTAssertEqual(mainComposer.value as? String, message)
        replaceSubmissionText("", in: mainComposer, app: app)
        app.terminate()
    }

    /// KRI-1894: "Open editor" tapped the moment it shows, while lazy rows above it are still being measured. No wait
    /// for a stable frame and no retry: a creator taps what they see. Failure modes pinned: the chat moves (16 pt
    /// sideways, bottom inset less 28 pt up) between reading the button's frame and the touch, so the touch lands
    /// outside it and the action never runs; the action runs and the editor does not open. The log line says which,
    /// with the chat's overshoot corrections so far (none expected once the chat never overshoots).
    func testOpenEditorTappedAsSoonAsItShowsOpensTheEditor() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3",
                                 "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1", "KRIA_PERF_COUNTERS": "1"]
        app.launch()
        let openEditor = app.buttons["Open editor"]
        XCTAssertTrue(openEditor.waitForExistence(timeout: 30))
        openEditor.tap()
        let opened = app.buttons["native-editor-conversation"].waitForExistence(timeout: 15)
        let counts = perfCounters(app)
        let actions = counts["chat.openEditor", default: 0]
        let corrections = counts.filter { $0.key.hasPrefix("chat.overshoot.") }
            .map { "\($0.key)=\($0.value)" }.sorted().joined(separator: " ")
        let outcome = "the button action ran \(actions)x, the editor \(opened ? "opened" : "did not open"), "
            + (corrections.isEmpty ? "no overshoot corrections" : corrections)
        XCTContext.runActivity(named: "open editor tap: \(outcome)") { _ in }
        XCTAssertTrue(opened, "the tap aimed as soon as Open editor showed opened the editor (\(outcome))")
        XCTAssertEqual(actions, 1, "one tap runs the button's action once (\(outcome))")
        app.terminate()
    }

    /// KRI-1886: `scrollTo(edge: .bottom)` lands past the end and 16 pt to the side. The scroll view clamps that, but
    /// the edge stays its position, so a redraw puts the overshoot back. Failure modes pinned: a jump to the newest
    /// message rests shifted sideways, past the end or short of it; a second jump at the same content height is not
    /// corrected (the correction must see a jump that lands where the last one did); the chat moves after it settled;
    /// a tap aimed right after a jump misses "Open editor"; any of these only at a large text size.
    func testJumpingToLatestTwiceAtTheSameHeightRestsAtTheEnd() {
        assertJumpsToLatestRestAtTheEnd(textSize: nil)
    }

    func testJumpingToLatestAtALargeTextSizeRestsAtTheEnd() {
        assertJumpsToLatestRestAtTheEnd(textSize: "UICTContentSizeCategoryAccessibilityXL")
    }

    private func assertJumpsToLatestRestAtTheEnd(textSize: String?) {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        if let textSize { app.launchArguments += ["-UIPreferredContentSizeCategoryName", textSize] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3",
                                 "KRIA_PERF_DISK_STORE": "1", "KRIA_CHAT_LONG_HISTORY": "12",
                                 "KRIA_EDITOR_FIXTURE": "1", "UI_TEST_REDUCE_MOTION": "1", "KRIA_PERF_COUNTERS": "1"]
        app.launch()
        let openEditor = app.buttons["Open editor"]
        XCTAssertTrue(openEditor.waitForExistence(timeout: 30))
        let conversation = app.descendants(matching: .any)["Conversation history"].firstMatch
        let latest = app.buttons["chat-jump-to-latest"]
        // The reader's own scroll back down rests at the true end: the scroll view clamps it to the content, and no
        // edge position is left to put an overshoot back.
        conversation.swipeDown(velocity: .slow)
        XCTAssertTrue(latest.waitForExistence(timeout: 5), "the reader left the end")
        conversation.swipeUp(velocity: .fast)
        conversation.swipeUp(velocity: .fast)
        XCTAssertTrue(latest.waitForNonExistence(timeout: 5), "the reader is back at the end")
        let end = settledFrame(of: openEditor)
        // The app's scroll-to-end calls and overshoot corrections since the last read, in the log for every jump.
        var counted = perfCounters(app)
        func scrollCalls(_ jump: Int) -> String {
            let now = perfCounters(app)
            defer { counted = now }
            let moved = now.filter { $0.key.hasPrefix("chat.end.") || $0.key.hasPrefix("chat.overshoot.") }
                .compactMap { key, value in value == counted[key, default: 0] ? nil : "\(key)+\(value - counted[key, default: 0])" }
                .sorted().joined(separator: " ")
            XCTContext.runActivity(named: "jump \(jump) scroll calls: \(moved.isEmpty ? "none" : moved)") { _ in }
            return moved
        }
        for jump in 1...3 {
            conversation.swipeDown(velocity: .slow)
            XCTAssertTrue(latest.waitForExistence(timeout: 5), "jump \(jump): the reader left the end")
            if openEditor.isHittable {
                XCTAssertEqual(openEditor.frame.minX, end.minX, accuracy: 1, "jump \(jump): the reader's scroll is not shifted")
            }
            latest.tap()
            XCTAssertTrue(latest.waitForNonExistence(timeout: 5), "jump \(jump): the pill goes once the chat is at its end")
            if jump == 3 {
                // The editor chat test's tap: aimed as soon as the jump is done, before a later redraw could move it.
                openEditor.tap()
                break
            }
            let landed = settledFrame(of: openEditor)
            let calls = scrollCalls(jump)
            XCTAssertEqual(landed.minX, end.minX, accuracy: 1, "jump \(jump): the chat rests shifted sideways (\(calls))")
            XCTAssertEqual(landed.minY, end.minY, accuracy: 2, "jump \(jump): the chat rests past its end or short of it (\(calls))")
        }
        let editorOpened = app.buttons["native-editor-conversation"].waitForExistence(timeout: 15)
        let calls = scrollCalls(3)
        XCTAssertTrue(editorOpened, "the tap aimed right after the jump opened the editor (\(calls))")
        app.terminate()
    }

    /// KRI-1886: after a jump to the end overshoots, the clamped end becomes the scroll position. Failure modes pinned:
    /// the reply that arrives after that clamp is left under the composer (the position stops following the end); the
    /// "Latest" pill shows though the reader never left the end.
    func testReplyArrivingAfterTheJumpToTheEndStaysInView() {
        let app = sendMontageClipsWithLongHistory()
        let proposalArrived = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == %@", "Add instructions (optional)"),
            object: app.textFields["Message Kria"]
        )
        XCTAssertEqual(XCTWaiter.wait(for: [proposalArrived], timeout: 12), .completed)
        let response = app.staticTexts["Kria: Open on the laugh and keep the pacing quick."]
        XCTAssertTrue(response.waitForExistence(timeout: 5))
        _ = settledFrame(of: response)
        XCTAssertFalse(app.buttons["chat-jump-to-latest"].exists, "the reader never left the end")
        XCTAssertTrue(response.isHittable, "the reply is in view, not under the composer\n\(app.debugDescription)")
        app.terminate()
    }

    /// The element's frame once it has stopped moving, read again a second later so a late redraw is seen.
    private func settledFrame(of element: XCUIElement, timeout: TimeInterval = 5) -> CGRect {
        var last = element.frame
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            Thread.sleep(forTimeInterval: 0.3)
            let now = element.frame
            if now == last { break }
            last = now
        }
        Thread.sleep(forTimeInterval: 1)
        return element.frame
    }

    private func openSubmissionChat(_ title: String, in app: XCUIApplication) {
        app.buttons["workspace-menu-toggle"].tap()
        let row = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10))
        row.tap()
        XCTAssertTrue(app.buttons["drawer-new-chat"].waitForNonExistence(timeout: 5))
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        // The drawer's rows leave the accessibility tree when it starts to close, not when it has closed. A tap aimed
        // before the chat has slid back lands beside the composer, and the typing then has no focus.
        XCTAssertTrue(eventually(timeout: 10) { composer.isHittable && composer.frame.maxX <= app.frame.maxX },
                      "the chat has slid back from under the drawer: \(composer.frame)")
    }

    private func replaceSubmissionText(_ message: String, in composer: XCUIElement, app: XCUIApplication) {
        composer.tap()
        if let existing = composer.value as? String,
           !["", "Tell Kria what you want…", "Describe your video", "Add instructions (optional)", "Type your answer"].contains(existing) {
            composer.press(forDuration: 1.2)
            let selectAll = app.menuItems["Select All"]
            XCTAssertTrue(selectAll.waitForExistence(timeout: 5))
            selectAll.tap()
            if message.isEmpty { composer.typeText(XCUIKeyboardKey.delete.rawValue) }
        }
        if !message.isEmpty { composer.typeText(message) }
        // On a busy hosted Mac the field can hold only "Waiting for the connec" when typeText returns; the rest arrives
        // after it (run 51834342447: the message that was then sent was whole).
        if !message.isEmpty {
            _ = eventually(timeout: 5) { composer.value as? String == message }
            XCTAssertEqual(composer.value as? String, message)
        }
    }

    private func assertSubmissionStatusVisible(in app: XCUIApplication, composer: XCUIElement,
                                               file: StaticString = #filePath, line: UInt = #line) {
        let status = app.staticTexts["chat-submission-status"]
        XCTAssertTrue(eventually(timeout: 3) {
            status.exists && status.isHittable && status.frame.height >= 13
                && status.frame.maxY + 8 <= composer.frame.minY
                && status.frame.minY >= app.frame.minY
        }, "Submission status stays fully above the composer", file: file, line: line)
        let retry = app.buttons["chat-retry-message"]
        if retry.exists {
            XCTAssertTrue(retry.isHittable, file: file, line: line)
            XCTAssertLessThanOrEqual(retry.frame.maxY, composer.frame.minY, file: file, line: line)
        }
    }

    private func checkSendFailure(_ mode: String) {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_SUGGESTION_CHIPS_ECHO": "1", "KRIA_CHAT_FIXTURE_MEDIA": "1",
                                 "KRIA_CHAT_SEND_FAILURE": mode]
        // KRI-1841: the phone stays offline until it next comes to the front, so the waiting message stays on screen.
        if mode == "offline" { app.launchEnvironment["KRIA_CHAT_OFFLINE"] = "until-foreground" }
        app.launch()
        createFreshChat(in: app)
        app.chooseFormat("montage")
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10))
        composer.tap()
        composer.typeText("Keep my first clip")
        app.buttons["chat-send-message"].tap()
        if mode == "lost-response" {
            XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 15))
            XCTAssertNotEqual(composer.value as? String, "Keep my first clip")
        } else if mode == "offline" {
            let retry = app.buttons["chat-retry-message"]
            XCTAssertTrue(retry.waitForExistence(timeout: 15))
            assertTouchTarget(retry.frame.height)
            XCTAssertNotEqual(composer.value as? String, "Keep my first clip")
            assertSubmissionStatusVisible(in: app, composer: composer)
            attach(app, "Unconfirmed message keyboard open")
            tapEmptyHeader(in: app)
            XCTAssertTrue(eventually(timeout: 5) { !app.keyboards.firstMatch.exists })
            assertSubmissionStatusVisible(in: app, composer: composer)
            attach(app, "Unconfirmed message keyboard closed")
            composer.tap()
            XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
            assertSubmissionStatusVisible(in: app, composer: composer)
            XCTAssertEqual(app.staticTexts["chat-submission-status"].label, "Message not confirmed. Retrying when you’re back online.")
            // FM11: a tap that cannot get through says so.
            retry.tap()
            let note = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Kria will keep retrying when you’re online"))
            XCTAssertTrue(note.firstMatch.waitForExistence(timeout: 10))
            XCTAssertTrue(retry.exists, "still offline: the message keeps waiting")
            // FM7: back online, the message goes on its own.
            XCUIDevice.shared.press(.home)
            app.activate()
        } else {
            let restored = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "Keep my first clip"), object: composer)
            XCTAssertEqual(XCTWaiter.wait(for: [restored], timeout: 15), .completed)
            app.buttons["chat-send-message"].tap()
        }
        XCTAssertTrue(app.staticTexts["Got it. suggestion[none/none]"].waitForExistence(timeout: 30))
        XCTAssertTrue(app.buttons["chat-retry-message"].waitForNonExistence(timeout: 10))
        let submitted = app.staticTexts.matching(NSPredicate(format: "label == %@", "You: Keep my first clip"))
        XCTAssertTrue(submitted.firstMatch.waitForExistence(timeout: 10))
        XCTAssertEqual(submitted.count, 1)
        app.terminate()
    }

    private func createFreshChat(in app: XCUIApplication) {
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 3))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20))
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.buttons["drawer-new-chat"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 5), .completed)
    }

    /// Waits for `element` and answers the Photos access prompt (Allow Full Access) whenever it shows meanwhile. The
    /// prompt can come long after the Photos tap: on the CI simulator it appeared about 18 s later (nightly
    /// 2026-11-15, run 43707825608), after a fixed 10 s wait for it had given up, and then covered the gallery for
    /// the rest of the wait (KRI-1550). Picked by position: the alert is in the simulator's language.
    private func waitAnsweringPhotosAccess(for element: XCUIElement, timeout: TimeInterval) -> Bool {
        let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        return eventually(timeout: timeout) {
            if element.exists { return true }
            if prompt.exists {
                // iOS can first ask to continue to the access choices, then ask for full or limited access.
                let buttons = prompt.buttons.allElementsBoundByIndex
                let full = buttons.first { $0.label.localizedCaseInsensitiveContains("full access") }
                let next = buttons.first { ["Continue", "Allow", "Choose Access", "Select Access"].contains($0.label) }
                if let action = full ?? next { action.tap() }
                else if buttons.count == 3 { buttons[1].tap() }
                else if buttons.count == 2, let action = buttons.first(where: {
                    !$0.identifier.contains("deny") && !$0.label.localizedCaseInsensitiveContains("don’t allow")
                    && !$0.label.localizedCaseInsensitiveContains("don't allow")
                }) { action.tap() }
            }
            return false
        }
    }

    /// Re-checks `condition` until it holds or `timeout` passes. XCTWaiter polls an
    /// NSPredicate expectation only after 1s and abandons a check still running at the
    /// deadline. On a contended CI simulator one accessibility query took 3.8s, so a 3s
    /// wait for the closed drawer timed out mid-query although the app had closed it
    /// 2s earlier (run 36047011682). Here the first check starts at once and a check
    /// that began before the deadline always counts.
    private func eventually(timeout: TimeInterval = 3, _ condition: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        return true
    }

    /// True once `element` reports the same frame on two reads in a row. XCUITest taps where the element was when it
    /// last read the frame, so a tap on a row that is still animating can land on its neighbour.
    private func holdsStill(_ element: XCUIElement, timeout: TimeInterval = 5) -> Bool {
        var previous = CGRect.null
        return eventually(timeout: timeout) {
            let frame = element.frame
            defer { previous = frame }
            return frame == previous
        }
    }
}
