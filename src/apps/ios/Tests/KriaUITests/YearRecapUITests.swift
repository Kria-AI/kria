#if targetEnvironment(simulator)
import XCTest

/// The Year Recap journeys on the seeded "Kria Recap QA" simulator (KRI-1991), whose library is dated 2026.
///
/// Failure modes seen in hosted run 53176649145 (iOS 26.2) and handled here:
/// 1. The seed's Photos grant was not in effect: the first Photos read still prompted. Each test accepts either state.
/// 2. The prompt came seconds after the request, after a fixed 2 s wait for it had ended: the picker then waited behind it.
/// 3. A prompt still open when the app relaunched was answered "Don't Allow" by XCTest's default handler, and every
///    later iteration found access denied. The class monitor answers it with full access instead.
/// 4. The recap opens on the current year, 2027 from 2027-01-01: each test proves the heading shows 2026 before it goes on.
/// 5. A test that needs access it did not ask for (denied or limited before it starts) fails at once, not on a timeout.
///
/// `KRIA_RECAP_DIAGNOSTICS=1` makes the app log `KRIRECAP-DIAG` lines (Photos access, the 2026 inventory, the build's
/// checkpoints, the editor opening, a stuck main thread), which ci.yml's recap step prints. The tests print their own.
@MainActor
final class YearRecapUITests: XCTestCase {
    override func setUp() {
        super.setUp()
        // XCTest calls interruption handlers on the main thread.
        addUIInterruptionMonitor(withDescription: "Photos access") { alert in
            MainActor.assumeIsolated { Self.allowFullAccess(alert, step: "an interrupted interaction") != nil }
        }
    }

    /// Taps Allow Full Access on a Photos prompt and returns that button's label, or nil for any other alert. The
    /// prompt is in the simulator's language: a button with "full access" in its label first, then the step iOS can
    /// show before the choices, then the middle one of Limit Access… / Allow Full Access / Don’t Allow.
    @discardableResult
    private static func allowFullAccess(_ alert: XCUIElement, step: String) -> String? {
        let buttons = alert.buttons.allElementsBoundByIndex
        let full = buttons.first { $0.label.localizedCaseInsensitiveContains("full access") }
        guard full != nil || alert.label.localizedCaseInsensitiveContains("photo") else { return nil }
        let next = buttons.first { ["Continue", "Choose Access", "Select Access"].contains($0.label) }
        guard let action = full ?? next ?? (buttons.count == 3 ? buttons[1] : nil) else { return nil }
        let title = alert.label, label = action.label
        action.tap()
        print("KRIRECAP-DIAG \(step): answered the Photos prompt \"\(title)\" with \"\(label)\"")
        return label
    }

    /// Waits for `element`, answering the Photos prompt with full access whenever it shows meanwhile: interruption
    /// monitors run only when the test interacts with the app, and on a hosted simulator the prompt can come many
    /// seconds after the request (KRI-1550). Prints how long the wait took and, every 10 s, `progress`.
    private func waitAnsweringPhotos(for element: XCUIElement, timeout: TimeInterval, step: String,
                                     progress: (() -> String)? = nil) -> Bool {
        let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        let start = Date()
        var reported = 0
        while !element.exists {
            let elapsed = Date().timeIntervalSince(start)
            guard elapsed < timeout else {
                print("KRIRECAP-DIAG \(step): not there after \(Int(elapsed))s")
                return false
            }
            if prompt.exists { Self.allowFullAccess(prompt, step: step) }
            if let progress, Int(elapsed) / 10 > reported {
                reported = Int(elapsed) / 10
                print("KRIRECAP-DIAG \(step): still waiting after \(reported * 10)s, \(progress())")
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        }
        print("KRIRECAP-DIAG \(step): ready after \(String(format: "%.1f", Date().timeIntervalSince(start)))s")
        return true
    }

    /// Re-checks `condition` until it holds or `timeout` passes; a check that began before the deadline counts.
    private func eventually(timeout: TimeInterval, _ condition: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        return true
    }

    /// In the drawer's recap: choose 2026 in Settings when the heading shows another year, close Settings again and
    /// prove the heading (`Text(verbatim: String(year))`) reads 2026.
    private func showSeededYear(_ app: XCUIApplication, step: String) {
        let heading = app.staticTexts["recap-heading-year"]
        XCTAssertTrue(heading.waitForExistence(timeout: 5), "the recap heading shows a year")
        if heading.label != "2026" {
            let settings = app.buttons["recap-settings"]
            settings.tap()
            let year = app.buttons["recap-year"]
            XCTAssertTrue(year.waitForExistence(timeout: 4))
            year.tap()
            let option = app.buttons["2026"]
            XCTAssertTrue(option.waitForExistence(timeout: 4))
            option.tap()
            settings.tap()
            XCTAssertTrue(year.waitForNonExistence(timeout: 4), "Settings closed again")
        }
        XCTAssertTrue(eventually(timeout: 4) { heading.label == "2026" }, "the heading shows \(heading.label), not 2026")
        print("KRIRECAP-DIAG \(step): the recap heading shows \(heading.label)")
    }

    /// Before a test asks for photos: access denied or limited earlier would show Open Settings on the recap.
    private func assertPhotosNotRefused(_ app: XCUIApplication) {
        XCTAssertFalse(app.buttons["Open Settings"].exists, "Photos access was denied or limited before this test asked for it")
    }

    private func visibleText(_ app: XCUIApplication) -> String {
        app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / ")
    }

    private func openProjects(_ app: XCUIApplication) throws {
        // The menu exists on the loading screen too. Wait for the seeded
        // workspace to finish opening before interacting with its drawer.
        let ready = app.buttons["New video"]
        try XCTUnwrap(ready.waitForExistence(timeout: 25) ? ready : nil)
        app.buttons["workspace-menu-toggle"].tap()
    }

    private func openVideoTypes(_ app: XCUIApplication) throws {
        try openProjects(app)
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 6))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 15), .completed)
        newChat.tap()
        XCTAssertTrue(newChat.waitForNonExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 15))
    }

    func testSwitchTypeKeepsTheOriginalFormatOnCancel() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_DIAGNOSTICS"] = "1"
        app.launch()
        try openVideoTypes(app)
        let montage = app.buttons["format-montage"]
        XCTAssertTrue(montage.waitForExistence(timeout: 20))
        let ready = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "enabled == true AND hittable == true"), object: montage)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 8), .completed)
        // Tap the visible part of the carousel above the message composer.
        let visible = montage.frame.intersection(app.scrollViews["format-carousel"].frame)
        let bottom = min(visible.maxY, app.buttons["chat-send-message"].frame.minY - 24)
        guard !visible.isNull, bottom - visible.minY > 20 else {
            return XCTFail("Expected a visible Montage card")
        }
        app.coordinate(withNormalizedOffset: .zero).withOffset(
            CGVector(dx: visible.midX, dy: (visible.minY + bottom) / 2)).tap()
        let change = app.buttons["change-video-type"]
        XCTAssertTrue(change.waitForExistence(timeout: 8))
        change.tap()
        let recap = app.buttons["reselect-format-year-recap"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        XCTAssertTrue(app.buttons["year-recap-create"].waitForExistence(timeout: 6))
        XCTAssertTrue(app.staticTexts["Your whole year"].exists)
        app.buttons["Close"].firstMatch.tap()
        let original = app.buttons["reselect-format-montage"]
        XCTAssertTrue(original.waitForExistence(timeout: 6))
        XCTAssertTrue(original.isSelected)
    }

    func testVideoTypeWithOptionalSelectionAndChat() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_CHAT_REPLAY"] = "1"
        app.launchEnvironment["KRIA_RECAP_DIAGNOSTICS"] = "1"
        app.launch()
        try openVideoTypes(app)
        let type = app.buttons["format-year-recap"]
        XCTAssertTrue(type.waitForExistence(timeout: 20))
        let start = XCTAttachment(screenshot: app.screenshot())
        start.lifetime = .keepAlways
        add(start)
        type.tap()
        let choose = app.buttons["recap-choose"]
        XCTAssertTrue(choose.waitForExistence(timeout: 6))
        XCTAssertTrue(app.buttons["year-recap-create"].isEnabled)
        XCTAssertFalse(app.buttons["recap-year"].exists)
        XCTAssertFalse(app.switches["recap-search-events"].exists)
        app.buttons["recap-settings"].tap()
        let lookup = app.switches["recap-search-events"]
        XCTAssertTrue(lookup.waitForExistence(timeout: 4))
        XCTAssertEqual(lookup.value as? String, "1")
        XCTAssertFalse(app.buttons["recap-use-year"].exists)
        let heading = app.staticTexts["recap-heading-year"]
        XCTAssertTrue(heading.waitForExistence(timeout: 4), "the recap heading shows a year")
        if heading.label != "2026" {
            app.buttons["recap-year"].tap()
            app.buttons["2026"].tap()
        }
        app.buttons["recap-settings"].tap()
        XCTAssertTrue(eventually(timeout: 4) { heading.label == "2026" }, "the heading shows \(heading.label), not 2026")
        print("KRIRECAP-DIAG Optional selection: the recap heading shows \(heading.label)")
        let setup = XCTAttachment(screenshot: app.screenshot())
        setup.lifetime = .keepAlways
        add(setup)
        assertPhotosNotRefused(app)
        choose.tap()
        let first = app.buttons["recap-item-0"]
        XCTAssertTrue(waitAnsweringPhotos(for: first, timeout: 50, step: "Optional selection: the picker"), visibleText(app))
        first.tap()
        let done = app.buttons["recap-confirm"]
        XCTAssertFalse(done.isEnabled)
        app.buttons["recap-item-1"].tap()
        app.buttons["recap-item-2"].tap()
        let grid = XCTAttachment(screenshot: app.screenshot())
        grid.lifetime = .keepAlways
        add(grid)
        done.tap()
        let clear = app.buttons["recap-use-year"]
        XCTAssertTrue(clear.waitForExistence(timeout: 5))
        choose.tap()
        first.tap()
        app.buttons["recap-cancel"].tap()
        XCTAssertTrue(app.staticTexts["Selected items: 3"].waitForExistence(timeout: 4))
        clear.tap()
        XCTAssertTrue(app.staticTexts["Your whole year"].waitForExistence(timeout: 4))
        choose.tap()
        XCTAssertTrue(first.waitForExistence(timeout: 6))
        for index in 0..<3 { app.buttons["recap-item-\(index)"].tap() }
        done.tap()
        XCTAssertTrue(clear.waitForExistence(timeout: 4))
        XCTAssertTrue(app.buttons["workspace-menu-toggle"].exists)
        XCTAssertFalse(app.buttons["recap-chat"].exists, "Keep the original chat")
        let field = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Make a recap with the video between two photos.")
        app.buttons["chat-send-message"].tap()
        let review = app.buttons["review-recap"]
        XCTAssertTrue(review.waitForExistence(timeout: 14))
        review.tap()
        XCTAssertTrue(app.staticTexts["Selected items: 3"].waitForExistence(timeout: 5))
        app.buttons["year-recap-create"].tap()
        XCTAssertTrue(app.buttons["native-editor-export"].waitForExistence(timeout: 25),
                      app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / "))
        let ai = app.buttons["native-editor-conversation"]
        XCTAssertTrue(ai.waitForExistence(timeout: 8))
        ai.tap()
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        XCTAssertTrue(sheet.waitForExistence(timeout: 6))
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        let editorField = try XCTUnwrap(fields.allElementsBoundByIndex.first(where: { $0.isHittable }))
        editorField.tap()
        editorField.typeText("Add Summer at the start.")
        let sends = app.buttons.matching(NSPredicate(format: "label == %@", "Send message"))
        try XCTUnwrap(sends.allElementsBoundByIndex.first(where: { $0.isHittable })).tap()
        let apply = app.buttons["review-recap"].firstMatch
        XCTAssertTrue(apply.waitForExistence(timeout: 12))
        apply.tap()
        XCTAssertTrue(sheet.waitForNonExistence(timeout: 8))
        XCTAssertTrue(app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: Summer")).firstMatch.waitForExistence(timeout: 6))
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.isEnabled)
        undo.tap()

        // The local timeline must expose the same edit controls after an AI change.
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 8))
        clip.tap()
        let adjust = app.buttons["native-editor-adjust"]
        XCTAssertTrue(adjust.waitForExistence(timeout: 6))
        adjust.tap()
        let replace = app.buttons["native-editor-split-replace"]
        for _ in 0..<4 where !replace.isHittable {
            app.scrollViews["native-editor-clip-scroll"].swipeUp()
        }
        XCTAssertTrue(replace.isEnabled)
        replace.tap()
        let photos = app.buttons["native-editor-split-system-picker"]
        XCTAssertTrue(photos.waitForExistence(timeout: 6))
        XCTAssertTrue(photos.isHittable && photos.isEnabled)
        let alternate = app.buttons["native-editor-split-source-1"]
        XCTAssertTrue(alternate.waitForExistence(timeout: 5))
        alternate.tap()
        XCTAssertTrue(photos.waitForNonExistence(timeout: 5))
        app.buttons["native-editor-clip-done"].tap()
        XCTAssertTrue(undo.isEnabled)
        undo.tap()
    }

    func testDeleteThenAddVideoFromPhotos() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_CHAT_REPLAY"] = "1"
        app.launchEnvironment["KRIA_RECAP_DIAGNOSTICS"] = "1"
        app.launch()
        try openProjects(app)
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        let create = app.buttons["year-recap-create"]
        XCTAssertTrue(create.waitForExistence(timeout: 5))
        showSeededYear(app, step: "Delete then add")
        assertPhotosNotRefused(app)
        app.buttons["recap-choose"].tap()
        let first = app.buttons["recap-item-0"]
        XCTAssertTrue(waitAnsweringPhotos(for: first, timeout: 50, step: "Delete then add: the picker"), visibleText(app))
        for i in 0..<3 { app.buttons["recap-item-\(i)"].tap() }
        app.buttons["recap-confirm"].tap()
        create.tap()
        XCTAssertTrue(app.buttons["native-editor-export"].waitForExistence(timeout: 25))
        func clip(_ n: Int) -> XCUIElement {
            app.descendants(matching: .any)["native-editor-clip-\(n)"].firstMatch
        }
        XCTAssertTrue(clip(3).waitForExistence(timeout: 8))
        clip(1).tap()
        let delete = app.buttons["native-editor-delete"]
        XCTAssertTrue(delete.waitForExistence(timeout: 5))
        let toolbar = app.scrollViews.containing(.button, identifier: "native-editor-delete").firstMatch
        toolbar.swipeLeft()
        delete.tap()
        XCTAssertTrue(clip(3).waitForNonExistence(timeout: 5))
        // An in-row + is distinct from the global append button. It must
        // lead to the media picker even when this is a recap presentation.
        let gaps = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'native-editor-split-gap-'"))
        let gap = try XCTUnwrap(gaps.allElementsBoundByIndex.first { $0.frame.width >= 28 && $0.frame.midX < app.frame.width && $0.isHittable })
        gap.tap()
        let pick = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'gallery-tile-' AND label BEGINSWITH 'Video'")).firstMatch
        XCTAssertTrue(pick.waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["Choose a photo or video"].firstMatch.exists)
        let addHere = app.buttons["photos-picker-done"]
        XCTAssertEqual(addHere.label, "Add to this gap")
        XCTAssertFalse(addHere.isEnabled)
        let chooser = XCTAttachment(screenshot: app.screenshot())
        chooser.name = "Choose a clip for this gap"
        chooser.lifetime = .keepAlways
        add(chooser)
        pick.tap()
        XCTAssertTrue(addHere.isEnabled)
        addHere.tap()
        XCTAssertTrue(clip(3).waitForExistence(timeout: 12))
        XCTAssertTrue(app.buttons["native-editor-undo"].waitForExistence(timeout: 5))
        let split = XCTAttachment(screenshot: app.screenshot())
        split.name = "Video added alongside the photo"
        split.lifetime = .keepAlways
        add(split)
        app.buttons["native-editor-undo"].tap()
        XCTAssertTrue(clip(3).waitForNonExistence(timeout: 5))
        app.buttons["native-editor-add-clip"].tap()
        let video = app.descendants(matching: .any)["native-editor-add-menu-video"].firstMatch
        XCTAssertTrue(video.waitForExistence(timeout: 4))
        XCTAssertTrue(video.isEnabled)
        video.tap()
        app.buttons["native-editor-add-clip-upload"].tap()
        app.buttons["native-editor-add-clip-photos"].tap()
        let movie = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'gallery-tile-' AND label BEGINSWITH 'Video'")).firstMatch
        XCTAssertTrue(movie.waitForExistence(timeout: 10))
        movie.tap()
        app.buttons["photos-picker-done"].tap()
        XCTAssertTrue(clip(3).waitForExistence(timeout: 12), app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / "))
        let result = XCTAttachment(screenshot: app.screenshot())
        result.lifetime = .keepAlways
        add(result)
        app.buttons["native-editor-undo"].tap()
        XCTAssertTrue(clip(3).waitForNonExistence(timeout: 6))
        app.buttons["native-editor-redo"].tap()
        XCTAssertTrue(clip(3).waitForExistence(timeout: 6))
        app.buttons["native-editor-save"].tap()
    }

    func testDrawerToNativeRecapEditor() throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_RECAP_CHAT_REPLAY"] = "1"
        app.launchEnvironment["KRIA_RECAP_DIAGNOSTICS"] = "1"
        // Ask afresh: Create asks for Photos access in the middle of the first whole-year build and goes on once allowed.
        app.resetAuthorizationStatus(for: .photos)
        app.launch()
        try openProjects(app)
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        let create = app.buttons["year-recap-create"]
        XCTAssertTrue(create.waitForExistence(timeout: 5))
        showSeededYear(app, step: "Drawer to editor")
        create.tap()
        let export = app.buttons["native-editor-export"]
        let building = app.staticTexts.matching(NSPredicate(format: "label IN %@", ["Finding highlights…", "Preparing clips…"])).firstMatch
        let opened = waitAnsweringPhotos(for: export, timeout: 60, step: "Drawer to editor: the whole-year build") {
            building.exists ? building.label : "no build progress on screen"
        }
        XCTAssertTrue(opened, visibleText(app))
        guard opened else { return }
        XCTAssertTrue(app.buttons["native-editor-conversation"].waitForExistence(timeout: 5))
        let preparing = app.staticTexts["Preparing preview"]
        XCTAssertTrue(preparing.waitForNonExistence(timeout: 20))
        XCTAssertFalse(app.otherElements["native-editor-preview-fallback"].exists)
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.lifetime = .keepAlways
        add(shot)
        export.tap()
        XCTAssertTrue(app.buttons["Save to Photos"].waitForExistence(timeout: 4))
        XCTAssertTrue(app.buttons["Share"].exists)
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.45)).tap()
        app.buttons["native-editor-back"].tap()
        let reopenChat = app.buttons["recap-open-editor"]
        XCTAssertTrue(reopenChat.waitForExistence(timeout: 8))
        let sheet = app.descendants(matching: .any)["native-editor-project-conversation"].firstMatch
        func openSaved() throws {
            let menu = app.buttons["workspace-menu-toggle"]
            try XCTUnwrap(menu.waitForExistence(timeout: 10) ? menu : nil).tap()
            try XCTUnwrap(recap.waitForExistence(timeout: 6) ? recap : nil).tap()
            let latest = app.buttons["saved-recap-open"].firstMatch
            try XCTUnwrap(latest.waitForExistence(timeout: 8) ? latest : nil).tap()
            let chat = app.buttons["native-editor-conversation"]
            // Loading a saved cut replaces the preview and repositions its AI button.
            guard chat.waitForExistence(timeout: 12) else { return XCTFail("Chat button missing") }
            guard preparing.waitForNonExistence(timeout: 20),
                  chat.wait(for: \.isHittable, toEqual: true, timeout: 5) else {
                return XCTFail("The restored editor did not become interactive")
            }
            chat.tap()
            guard sheet.waitForExistence(timeout: 8) else { return XCTFail("Saved conversation did not open") }
        }
        try openSaved()
        let fields = app.textFields.matching(NSPredicate(format: "label == %@", "Message Kria"))
        let editorField = try XCTUnwrap(fields.allElementsBoundByIndex.first(where: { $0.isHittable }))
        editorField.tap()
        editorField.typeText("Add Summer at the start.")
        let sends = app.buttons.matching(NSPredicate(format: "label == %@", "Send message"))
        try XCTUnwrap(sends.allElementsBoundByIndex.first(where: { $0.isHittable })).tap()
        let apply = app.buttons["review-recap"].firstMatch
        try XCTUnwrap(apply.waitForExistence(timeout: 12) ? apply : nil).tap()
        let added = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Text: Summer")).firstMatch
        XCTAssertTrue(added.waitForExistence(timeout: 8))
        app.buttons["native-editor-save"].tap()
        if !reopenChat.waitForExistence(timeout: 3) { app.buttons["native-editor-back"].tap() }
        XCTAssertTrue(reopenChat.waitForExistence(timeout: 8))
        try openSaved()
        let message = sheet.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@", "Add Summer at the start.")).firstMatch
        XCTAssertTrue(message.waitForExistence(timeout: 8))
        let proof = XCTAttachment(screenshot: app.screenshot())
        proof.name = "Saved recap with its original conversation"
        proof.lifetime = .keepAlways
        add(proof)
        // A swipe inside the transcript can scroll its messages instead of
        // dismissing the sheet. Tap the dimmed preview above the medium sheet.
        let preview = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.25))
        XCTAssertLessThan(preview.screenPoint.y, sheet.frame.minY)
        preview.tap()
        guard sheet.waitForNonExistence(timeout: 5) else { return XCTFail("Chat stayed open over the editor") }
        XCTAssertTrue(added.waitForExistence(timeout: 8))
        let back = app.buttons["native-editor-back"]
        try XCTUnwrap(back.wait(for: \.isHittable, toEqual: true, timeout: 5) ? back : nil).tap()
        guard reopenChat.waitForExistence(timeout: 8) else { return XCTFail("Could not return to the linked chat") }
        let field = app.textFields["Message Kria"].exists ? app.textFields["Message Kria"] : app.textViews["Message Kria"]
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Put the video between two photos.")
        app.buttons["chat-send-message"].tap()
        let review = app.buttons["review-recap"]
        XCTAssertTrue(review.waitForExistence(timeout: 14),app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator:" / "))
        review.tap()
        XCTAssertTrue(app.staticTexts["Place the video between two photos."].waitForExistence(timeout: 5))
        let check = XCTAttachment(screenshot:app.screenshot())
        check.lifetime = .keepAlways
        add(check)
        app.buttons["year-recap-create"].tap()
        XCTAssertTrue(export.waitForExistence(timeout: 30),app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator:" / "))
        app.buttons["native-editor-back"].tap()
        let reopen = app.buttons["recap-open-editor"]
        XCTAssertTrue(reopen.waitForExistence(timeout: 8))
        reopen.tap()
        XCTAssertTrue(app.buttons["native-editor-conversation"].waitForExistence(timeout: 8))
    }
}
#endif
