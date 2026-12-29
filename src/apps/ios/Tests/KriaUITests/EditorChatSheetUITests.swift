import UIKit
import XCTest

/// KRI-1770: inside an existing video's editor, the AI chat sheet went white right after a send with the keyboard up.
/// Only the empty composer and the keyboard were left. These tests keep the sheet open through the whole send (the
/// shipped tests all dismissed it at once) and read the pixels, not only the accessibility tree: a row the tree places
/// in view can still be drawn somewhere else, which is exactly what the white sheet was.
@MainActor
final class EditorChatSheetUITests: XCTestCase {
    /// The ready card's AI suggestion cards (v2 blocks) under the video card.
    func testEditorChatSheetWithSuggestionCardsKeepsTheConversationDrawnThroughASend() {
        sendWithTheSheetOpen(suggestions: ["KRIA_SUGGESTION_CHIPS": "1", "KRIA_SUGGESTION_CARDS": "ready"])
    }

    /// The ready card's footage-aware suggestion chips (KRI-756) under the video card. A neighbour: it passed before the
    /// fix too, because these chips stay put through Send; the cards variant above is the regression.
    func testEditorChatSheetWithSuggestionChipsKeepsTheConversationDrawnThroughASend() {
        sendWithTheSheetOpen(suggestions: ["KRIA_SUGGESTION_CHIPS": "1"])
    }

    /// KRI-1842: on an iPhone 15 (TestFlight 2236) tapping Message Kria in this sheet froze the app before the keyboard
    /// came up, three times out of three; iOS killed it (0x8BADF00D) with the main thread inside the sheet's keyboard
    /// layout, still updating the conversation's scroll view. The keyboard opened over the half-height sheet and left
    /// the conversation 0-30 pt tall. At that height the lazy transcript sees almost none of its rows, guesses the
    /// rest from the one it does see, and pins its end again after every guess: on the iPhone 15 simulator the content
    /// height swung between 4,800 and 5,600 pt a dozen times inside that one layout. The same chat with the keyboard up
    /// in the main chat (274 pt of conversation) never froze.
    ///
    /// The sheet now rises to full height before the keyboard. Raised by the app (not dragged by hand), the sheet laid
    /// the conversation out at two heights in turn as the keyboard came up, and the end was pinned again inside each of
    /// those layouts: the conversation went blank, and stayed blank, above the keyboard.
    func testTypingInTheEditorChatSheetNeverSqueezesTheConversation() {
        let app = launchEditorWithHistory(extra: ["KRIA_PERF_COUNTERS": "1"])
        defer { app.terminate() }
        guard let sheet = openEditorConversation(app), let field = composer(app) else { return }
        let before = counters(app)
        XCTAssertNotNil(before["main.uptimeMs"], "the app's perf counters can be read")
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10), "the software keyboard comes up")
        // Let the sheet finish moving before reading what the conversation went through.
        Thread.sleep(forTimeInterval: 2)
        let after = counters(app)
        let squeezed = (after["chat.squeezedLayout"] ?? 0) - (before["chat.squeezedLayout"] ?? 0)
        // Reported, not asserted (timings vary with the Mac's load): the longest the main thread was blocked after the tap.
        let tappedAt = before["main.uptimeMs"] ?? 0
        let worst = after.filter { $0.key.hasPrefix("main.stall@") && Int($0.key.dropFirst("main.stall@".count)) ?? 0 >= tappedAt }
            .map(\.value).max() ?? 0
        print("KRI-1842 squeezedLayouts=\(squeezed) worstBlockAfterTapMs=\(worst) scrollToEnd+\((after["chat.scrollToEnd"] ?? 0) - (before["chat.scrollToEnd"] ?? 0))")
        XCTAssertEqual(squeezed, 0, "opening the keyboard laid the conversation out \(squeezed) times with less than a row of room")
        guard assertConversationIsDrawn(app, sheet: sheet, moment: "keyboard up") else { return }
        // The keyboard belongs to this sheet's composer, not to the main chat's composer behind the editor.
        guard let typing = composer(app) else { return }
        typing.typeText("Brighter")
        let typed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value CONTAINS %@", "Brighter"), object: typing)
        XCTAssertEqual(XCTWaiter.wait(for: [typed], timeout: 5), .completed, "what she types lands in the sheet's composer")
    }

    /// KRI-1846 (FM6): coming back to the main chat after talking to Kria in the editor's chat sheet. The main chat sat
    /// under the editor while the sheet's turn added rows and changed the footer, with nothing asking it to pin its end
    /// again; it must come back drawn, not scrolled past its rows.
    func testComingBackFromTheEditorAfterASendKeepsTheMainChatDrawn() {
        let app = launchEditorWithHistory(extra: ["KRIA_PERF_COUNTERS": "1"])
        defer { app.terminate() }
        let before = counters(app)
        guard sendAChatEditAndCloseTheSheet(app) else { return }
        let back = app.buttons["native-editor-back"].firstMatch
        XCTAssertTrue(back.waitForExistence(timeout: 5), "the editor shows its back button")
        back.tap()
        XCTAssertTrue(app.buttons["workspace-menu-toggle"].waitForExistence(timeout: 10), "the main chat shows again")
        for (index, delay) in [0.3, 0.6, 1.5, 3.0].enumerated() {
            Thread.sleep(forTimeInterval: delay)
            guard assertMainChatIsDrawn(app, moment: "back from the editor \(index)") else { break }
        }
        let after = counters(app)
        print("KRI-1846 back from the editor: main viewport=\(after["chat.main.viewport"] ?? -1) bottomInset=\(after["chat.main.bottomInset"] ?? -1) scrollToEnd+\((after["chat.scrollToEnd"] ?? 0) - (before["chat.scrollToEnd"] ?? 0)) visibleRows=\(after["chat.visibleRows"] ?? -1)")
        let blank = (after["chat.blankViewport"] ?? 0) - (before["chat.blankViewport"] ?? 0)
        XCTAssertEqual(blank, 0, "the transcript reported itself blank \(blank) times (KRI-1846 detector)")
        XCTAssertFalse(after.isEmpty, "the app's counters can be read: a missing one counts as 0 below")
        for surface in ["main", "editor-sheet"] {
            XCTAssertEqual(after["chat.\(surface).coverOverRows"] ?? 0, 0, "the paper behind the \(surface) composer lay over the rows (pt)")
        }
    }

    /// KRI-1849: a creator applied a chat edit in the editor, tapped its Chat tab, and the app closed (twice). On that
    /// tap the editor tears itself down and the chat comes back, and the chat used to re-read its suggestions in the
    /// same turn, so their rows changed and the transcript pinned its end while the editor was still going. The re-read
    /// now waits until the editor is gone and the chat has drawn once. This does not reproduce the close (nothing on a
    /// simulator has); it checks that order, that the re-read still happens exactly once, and how long the main thread
    /// was held after the tap.
    func testAChatEditThenTheChatTabReReadsSuggestionsOnceAfterTheEditorIsGone() {
        let app = launchEditorWithHistory(extra: ["KRIA_PERF_COUNTERS": "1"])
        defer { app.terminate() }
        guard sendAChatEditAndCloseTheSheet(app) else { return }
        let chatTab = app.buttons["native-editor-chat-tab"]
        XCTAssertTrue(chatTab.waitForExistence(timeout: 5), "the editor shows its Chat tab")
        let before = counters(app)
        XCTAssertNotNil(before["main.uptimeMs"], "the app's perf counters can be read")

        chatTab.tap()

        XCTAssertTrue(chatTab.waitForNonExistence(timeout: 10), "the editor closed")
        XCTAssertTrue(app.buttons["workspace-menu-toggle"].waitForExistence(timeout: 10), "the main chat shows again")
        // The chat has settled once the re-read has gone out and come back.
        Thread.sleep(forTimeInterval: 3)
        let after = counters(app)
        let refreshes = (after["chat.returnRefresh"] ?? 0) - (before["chat.returnRefresh"] ?? 0)
        let coversGone = (after["editor.coverGone"] ?? 0) - (before["editor.coverGone"] ?? 0)
        let tappedAt = before["main.uptimeMs"] ?? 0
        let worst = after.filter { $0.key.hasPrefix("main.stall@") && Int($0.key.dropFirst("main.stall@".count)) ?? 0 >= tappedAt }
            .map(\.value).max() ?? 0
        print("KRI-1849 chat tab after a chat edit: worstBlockAfterTapMs=\(worst) refreshes=\(refreshes) coversGone=\(coversGone) "
              + "scrollToEnd+\((after["chat.scrollToEnd"] ?? 0) - (before["chat.scrollToEnd"] ?? 0))")
        XCTAssertEqual(coversGone, 1, "the editor closed once")
        XCTAssertEqual(refreshes, 1, "coming back re-reads the chat's suggestions exactly once")
        XCTAssertEqual(after["chat.returnRefresh.afterCoverGone"], after["editor.coverGone"],
                       "the suggestions were re-read before the editor was gone")
        // iOS ends an app whose main thread misses a scene update for about 10 s. Far under that, and loose enough for a
        // loaded CI Mac: only a near-kill fails here. The figure above is the reading to compare between runs.
        XCTAssertLessThan(worst, 5_000, "the main thread was held \(worst) ms after the Chat tab")
    }

    /// KRI-1849: the app records whether its last run ended while it was on screen, and what it was doing. Closing the app
    /// from the test while it is on screen is what an iOS kill looks like to the app: no warning, no chance to clean up.
    func testAnAppClosedRightAfterLeavingTheEditorIsReportedAtTheNextLaunch() {
        let app = launchChatWithCounters()
        defer { app.terminate() }
        app.buttons["Open editor"].tap()
        let chatTab = app.buttons["native-editor-chat-tab"]
        XCTAssertTrue(chatTab.waitForExistence(timeout: 20), "the editor opened")
        chatTab.tap()
        // Gone only once the editor has closed, which is when it names its step.
        XCTAssertTrue(chatTab.waitForNonExistence(timeout: 10), "the editor closed")
        XCTAssertTrue(app.buttons["workspace-menu-toggle"].waitForExistence(timeout: 10), "the chat is back")

        app.terminate()
        app.launch()

        let next = counters(app)
        XCTAssertEqual(next["app.previousRunEndedOnScreen"], 1, "the next launch knows the last run ended on screen")
        XCTAssertEqual(next["app.previousRunStep.editor-return"], 1, "and that it had just left the editor")
    }

    /// The other side: pressing Home first (as before a swipe-away from the app switcher, or iOS ending a backgrounded app
    /// to free memory) is not a close the creator saw, and must not be reported as one.
    func testAnAppThatLeftTheScreenBeforeClosingIsNotReportedAtTheNextLaunch() {
        let app = launchChatWithCounters()
        defer { app.terminate() }
        XCUIDevice.shared.press(.home)
        let backgrounded = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "state != %ld", Int(XCUIApplication.State.runningForeground.rawValue)), object: app)
        XCTAssertEqual(XCTWaiter.wait(for: [backgrounded], timeout: 10), .completed, "the app left the screen")

        app.terminate()
        app.launch()

        let next = counters(app)
        XCTAssertEqual(next["app.previousRunEndedOnScreen"], 0, "a run that left the screen first is not reported")
    }

    /// KRI-1844 phone test: "Altyazıları biraz yukarı taşı" with the Editor open, on a weak connection. The one read of
    /// the chat's draft broke, and the Editor kept the captions where they were, with nothing to save, until the project
    /// was closed and opened again.
    func testAChatCaptionMoveShowsInTheOpenEditorAfterABrokenRead() {
        let app = launchEditorWithHistory(extra: ["KRIA_CHAT_CAPTION_MOVE": "turn"])
        defer { app.terminate() }
        guard assertCaption(app, atHeight: 86, "the saved video's place, before the chat moves it") else { return }
        XCTAssertEqual(app.buttons["native-editor-save"].label, "Saved")
        guard sendAChatEditAndCloseTheSheet(app) else { return }
        assertTheChatsCaptionMoveIsShown(app)
    }

    /// The same for an Editor that opened without the chat's draft: the video opens, the read of the draft found no
    /// connection, and the chat has nothing new to say afterwards.
    func testAChatCaptionMoveShowsInAnEditorThatOpenedWithoutIt() {
        // Without the preparation behind the chat, the tap's own open is the one read of the draft.
        let app = launchEditorWithHistory(extra: ["KRIA_CHAT_CAPTION_MOVE": "applied", "KRIA_EDITOR_WARM_DISABLED": "1"])
        defer { app.terminate() }
        assertTheChatsCaptionMoveIsShown(app)
    }

    private func assertTheChatsCaptionMoveIsShown(_ app: XCUIApplication) {
        guard assertCaption(app, atHeight: 60, "the chat's place, without reopening the project") else { return }
        XCTAssertEqual(app.buttons["native-editor-save"].label, "Save changes", "the chat's edit is there to save")
    }

    /// The caption drawn on the canvas stands at `height` percent of the frame. Its frame is the whole canvas, so its
    /// place is read from its value.
    @discardableResult
    private func assertCaption(_ app: XCUIApplication, atHeight height: Int, _ message: String) -> Bool {
        let caption = app.descendants(matching: .any)["native-editor-preview-caption_cue-native-caption-0"].firstMatch
        XCTAssertTrue(caption.waitForExistence(timeout: 20), "the caption is on the canvas")
        let placed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value CONTAINS %@", "position 50%, \(height)%"), object: caption)
        let result = XCTWaiter.wait(for: [placed], timeout: 30)
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = "KRI-1844 caption at \(height)%"
        attachment.lifetime = .keepAlways
        add(attachment)
        XCTAssertEqual(result, .completed, "\(message): the caption reads \(String(describing: caption.value))")
        return result == .completed
    }

    private func sendWithTheSheetOpen(suggestions: [String: String]) {
        let app = launchEditorWithHistory(extra: suggestions)
        defer { app.terminate() }
        guard let sheet = openEditorConversation(app) else { return }
        guard assertConversationIsDrawn(app, sheet: sheet, moment: "sheet opened") else { return }

        let prompt = "Make the title bigger please"
        guard send(prompt, app: app) else { return }
        // The sheet stays open and the keyboard stays up: this is the moment Emir's sheet was white.
        let sent = sentBubble(prompt, app: app)
        XCTAssertTrue(sent.waitForExistence(timeout: 3), "the sent prompt shows in the sheet at once")
        for (index, delay) in [0.0, 0.6, 1.5, 3.0].enumerated() {
            if delay > 0 { Thread.sleep(forTimeInterval: delay) }
            guard assertConversationIsDrawn(app, sheet: sheet, moment: "sending \(index)") else { return }
            XCTAssertTrue(sent.exists, "the sent prompt stays in the sheet while Kria works (\(index))")
        }
        // The turn finishes while the sheet is still open.
        let settled = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == nil OR value == %@", ""), object: app.buttons["native-editor-conversation"])
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 60), .completed, "the editor turn finishes")
        // The reply's words fade in; give them a moment before reading pixels.
        Thread.sleep(forTimeInterval: 1.5)
        guard assertConversationIsDrawn(app, sheet: sheet, moment: "reply landed") else { return }
        XCTAssertTrue(sent.exists, "the sent prompt is still there after Kria answers")
    }

    // MARK: - Helpers

    private func launchEditorWithHistory(extra: [String: String]) -> XCUIApplication {
        let app = XCUIApplication()
        // English labels whatever language the shared simulator was left in.
        app.launchArguments = ["-ui-testing-chat", "-perf-reset", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "KRIA_CHAT_SEND_DELAY": "6",
            "KRIA_CHAT_PLAN_BLOCKS_FOLLOWUP": "1", "KRIA_CHAT_THOUGHTS": "1",
            "UI_TEST_REDUCE_MOTION": "0",
        ].merging(extra) { _, new in new }
        app.launch()
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 30))
        let control = app.buttons["native-editor-conversation"]
        // The ready card can redraw while the chat settles and swallow the first tap.
        for _ in 0..<3 where !control.exists {
            if open.exists, open.isHittable { open.tap() }
            _ = control.waitForExistence(timeout: 10)
        }
        XCTAssertTrue(control.exists, "the editor opens from the chat")
        let idle = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND (value == nil OR value == %@)", ""), object: control)
        XCTAssertEqual(XCTWaiter.wait(for: [idle], timeout: 45), .completed, "the editor's first preview finishes")
        return app
    }

    private func openEditorConversation(_ app: XCUIApplication) -> XCUIElement? {
        app.buttons["native-editor-conversation"].tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        guard sheet.waitForExistence(timeout: 5) else {
            XCTFail("the editor's AI chat sheet opens")
            return nil
        }
        return sheet
    }

    /// Sends a chat edit from the editor's AI chat sheet, waits for the turn, and closes the sheet from its ready card's
    /// Open editor, keyboard still up (KRI-986). The card sits above the sent prompt and the reply: the sheet's
    /// conversation is scrolled back to it.
    private func sendAChatEditAndCloseTheSheet(_ app: XCUIApplication) -> Bool {
        guard let sheet = openEditorConversation(app), send("Make the title bigger please", app: app) else { return false }
        let settled = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "value == nil OR value == %@", ""), object: app.buttons["native-editor-conversation"])
        XCTAssertEqual(XCTWaiter.wait(for: [settled], timeout: 60), .completed, "the editor turn finishes")
        let openEditor = sheet.buttons["Open editor"]
        XCTAssertTrue(openEditor.waitForExistence(timeout: 10), "the sheet's ready card offers Open editor")
        for _ in 0..<6 where !openEditor.isHittable {
            let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 160)))
        }
        XCTAssertTrue(openEditor.isHittable, "Open editor is reachable in the sheet")
        openEditor.tap()
        XCTAssertTrue(sheet.waitForNonExistence(timeout: 5), "Open editor closes the editor's chat sheet")
        return true
    }

    /// The chat alone (no editor opened yet), with the perf counters readable.
    private func launchChatWithCounters() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_EDITOR_FIXTURE": "1", "KRIA_PERF_COUNTERS": "1",
        ]
        app.launch()
        XCTAssertTrue(app.buttons["Open editor"].waitForExistence(timeout: 30), "the chat offers Open editor")
        return app
    }

    private func composer(_ app: XCUIApplication) -> XCUIElement? {
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        XCTAssertTrue(fields.firstMatch.waitForExistence(timeout: 5))
        guard let field = fields.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("the sheet shows a reachable Message Kria composer")
            return nil
        }
        return field
    }

    private func send(_ text: String, app: XCUIApplication) -> Bool {
        guard let field = composer(app) else { return false }
        field.tap()
        // The software keyboard is what leaves so little of the sheet for the conversation (KRI-1351 needed it too).
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "the software keyboard is up")
        field.typeText(text)
        let typed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value CONTAINS %@", String(text.suffix(12))), object: field)
        XCTAssertEqual(XCTWaiter.wait(for: [typed], timeout: 5), .completed, "the prompt is in the composer")
        let sends = app.buttons.matching(NSPredicate(format: "label == %@", "Send message"))
        guard let button = sends.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("the sheet shows a reachable Send message button")
            return false
        }
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: button)
        guard XCTWaiter.wait(for: [enabled], timeout: 5) == .completed else {
            XCTFail("Send message is enabled once the prompt is typed (composer: \(field.value ?? "nil"))")
            return false
        }
        button.tap()
        return true
    }

    /// The app's DEBUG perf counters (`KRIA_PERF_COUNTERS=1`), read from their invisible label.
    private func counters(_ app: XCUIApplication) -> [String: Int] {
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { return [:] }
        var result: [String: Int] = [:]
        for line in probe.label.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1)
            if parts.count == 2, let value = Int(parts[1]) { result[String(parts[0])] = value }
        }
        return result
    }

    private func sentBubble(_ text: String, app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
            .staticTexts.matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }

    /// The conversation region (below the sheet's grabber, above its composer) holds drawn text, and every text row the
    /// accessibility tree places there is drawn where the tree says. A white sheet fails both; a row thrown off its
    /// place fails the second while the tree still lists it.
    @discardableResult
    private func assertConversationIsDrawn(_ app: XCUIApplication, sheet: XCUIElement, moment: String) -> Bool {
        guard let field = composer(app) else { return false }
        let composerTop = field.frame.minY
        var reading = read(app, sheet: sheet, composerTop: composerTop)
        if let current = reading, !current.undrawn.isEmpty {
            // A row can move between the tree snapshot and the screenshot (the reply landing scrolls the chat). A row
            // that is really lost stays lost; read once more before calling it.
            Thread.sleep(forTimeInterval: 0.8)
            reading = read(app, sheet: sheet, composerTop: composerTop)
        }
        guard let reading else {
            XCTFail("the sheet can be read at \(moment)")
            return false
        }
        let attachment = XCTAttachment(screenshot: reading.screenshot)
        attachment.name = "KRI-1770 editor chat sheet - \(moment)"
        attachment.lifetime = .keepAlways
        add(attachment)
        let tree = XCTAttachment(string: sheet.debugDescription)
        tree.name = "KRI-1770 tree - \(moment)"
        tree.lifetime = .keepAlways
        add(tree)
        guard reading.region.height > 40 else {
            XCTFail("the sheet leaves room for the conversation above the composer at \(moment) (\(reading.region))")
            return false
        }
        XCTAssertGreaterThan(reading.ink, 0.004, "the conversation is drawn in the sheet at \(moment) (ink \(reading.ink))")
        XCTAssertGreaterThan(reading.rows, 0, "the conversation has a text row in view at \(moment)")
        XCTAssertEqual(reading.undrawn, [], "every row the sheet lists in view is drawn there at \(moment)")
        return reading.ink > 0.004 && reading.rows > 0 && reading.undrawn.isEmpty
    }

    /// The main chat's conversation (under the header, above the composer, minus the Latest pill's band) holds drawn text.
    @discardableResult
    private func assertMainChatIsDrawn(_ app: XCUIApplication, moment: String) -> Bool {
        let header = app.buttons["workspace-menu-toggle"]
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        guard header.exists, let field = fields.allElementsBoundByIndex.first(where: { $0.isHittable }) else {
            XCTFail("the main chat shows its header and composer at \(moment)")
            return false
        }
        let top = header.frame.maxY + 8
        let region = CGRect(x: 16, y: top, width: app.frame.width - 32, height: field.frame.minY - 8 - 76 - top)
        let screenshot = app.screenshot()
        let ink = Self.inkFraction(in: screenshot.image, region: region)
        let attachment = XCTAttachment(screenshot: screenshot)
        attachment.name = "KRI-1846 main chat - \(moment) (ink \(ink))"
        attachment.lifetime = .keepAlways
        add(attachment)
        XCTAssertGreaterThan(region.height, 40, "the main chat leaves room for the conversation at \(moment) (\(region))")
        XCTAssertGreaterThan(ink, 0.004, "the main chat's conversation is drawn at \(moment) (ink \(ink))")
        return region.height > 40 && ink > 0.004
    }

    private struct SheetReading {
        let screenshot: XCUIScreenshot
        let region: CGRect
        let ink: Double
        let rows: Int
        let undrawn: [String]
    }

    /// One tree snapshot and one screenshot taken back to back, so the frames and the pixels describe the same moment.
    private func read(_ app: XCUIApplication, sheet: XCUIElement, composerTop: CGFloat) -> SheetReading? {
        guard let snapshot = try? sheet.snapshot() else { return nil }
        let screenshot = app.screenshot()
        let sheetFrame = snapshot.frame
        let region = CGRect(x: sheetFrame.minX + 16, y: sheetFrame.minY + 24,
                            width: sheetFrame.width - 32, height: composerTop - 12 - (sheetFrame.minY + 24))
        guard region.height > 0 else { return SheetReading(screenshot: screenshot, region: region, ink: 0, rows: 0, undrawn: []) }
        var texts: [(label: String, frame: CGRect)] = []
        func collect(_ node: XCUIElementSnapshot) {
            if node.elementType == .staticText, !node.label.isEmpty { texts.append((node.label, node.frame)) }
            node.children.forEach(collect)
        }
        collect(snapshot)
        let image = screenshot.image
        var rows = 0
        var undrawn: [String] = []
        for text in texts {
            let visible = text.frame.intersection(region)
            // Only rows clearly in view: a sliver at the edge can sit under the scroll fade.
            guard !visible.isNull, visible.height >= 10, visible.width >= 10 else { continue }
            rows += 1
            if Self.inkFraction(in: image, region: visible) < 0.01 { undrawn.append(text.label) }
        }
        return SheetReading(screenshot: screenshot, region: region, ink: Self.inkFraction(in: image, region: region),
                            rows: rows, undrawn: undrawn)
    }

    /// Share of pixels in `region` (points) darker than the paper behind the chat.
    private static func inkFraction(in image: UIImage, region: CGRect) -> Double {
        guard let cgImage = image.cgImage else { return 0 }
        let scale = image.scale
        let pixels = CGRect(x: region.minX * scale, y: region.minY * scale, width: region.width * scale, height: region.height * scale)
            .integral.intersection(CGRect(x: 0, y: 0, width: cgImage.width, height: cgImage.height))
        guard pixels.width > 0, pixels.height > 0, let cropped = cgImage.cropping(to: pixels) else { return 0 }
        let width = cropped.width, height = cropped.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        guard let context = CGContext(data: &bytes, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return 0 }
        context.draw(cropped, in: CGRect(x: 0, y: 0, width: width, height: height))
        var dark = 0
        for index in stride(from: 0, to: bytes.count, by: 4) {
            let luminance = 0.299 * Double(bytes[index]) + 0.587 * Double(bytes[index + 1]) + 0.114 * Double(bytes[index + 2])
            if luminance < 150 { dark += 1 }
        }
        return Double(dark) / Double(width * height)
    }
}
