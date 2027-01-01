#if targetEnvironment(simulator)
import XCTest

@MainActor
final class YearRecapUITests: XCTestCase {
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
        if Calendar.current.component(.year, from: Date()) != 2026 {
            app.buttons["recap-year"].tap()
            app.buttons["2026"].tap()
        }
        app.buttons["recap-settings"].tap()
        let setup = XCTAttachment(screenshot: app.screenshot())
        setup.lifetime = .keepAlways
        add(setup)
        choose.tap()
        let full = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow Full Access"]
        if full.waitForExistence(timeout: 3) { full.tap() }
        let first = app.buttons["recap-item-0"]
        XCTAssertTrue(first.waitForExistence(timeout: 10))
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
        app.launch()
        try openProjects(app)
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        let create = app.buttons["year-recap-create"]
        XCTAssertTrue(create.waitForExistence(timeout: 5))
        if Calendar.current.component(.year, from: Date()) != 2026 {
            app.buttons["recap-settings"].tap()
            app.buttons["recap-year"].tap()
            app.buttons["2026"].tap()
        }
        app.buttons["recap-choose"].tap()
        let first = app.buttons["recap-item-0"]
        let full = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow Full Access"]
        if full.waitForExistence(timeout: 2) { full.tap() }
        XCTAssertTrue(first.waitForExistence(timeout: 10))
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
        app.resetAuthorizationStatus(for: .photos)
        app.launch()
        try openProjects(app)
        let recap = app.buttons["year-recap-open"]
        XCTAssertTrue(recap.waitForExistence(timeout: 5))
        recap.tap()
        let create = app.buttons["year-recap-create"]
        XCTAssertTrue(create.waitForExistence(timeout: 5))
        if Calendar.current.component(.year, from: Date()) != 2026 {
            app.buttons["recap-settings"].tap()
            app.buttons["recap-year"].tap()
            app.buttons["2026"].tap()
        }
        create.tap()
        let export = app.buttons["native-editor-export"]
        let full = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow Full Access"]
        let deadline = Date().addingTimeInterval(60)
        while !export.exists && Date() < deadline {
            if full.waitForExistence(timeout: 0.5) { full.tap() }
        }
        XCTAssertTrue(export.exists, app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " / "))
        guard export.exists else { return }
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
