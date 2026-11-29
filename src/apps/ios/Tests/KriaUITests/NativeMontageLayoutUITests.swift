import XCTest

@MainActor
final class NativeMontageLayoutUITests: XCTestCase {
    private enum Layout: String {
        case postcards
        case threeWaySplit = "three-way"
        case contactSheet = "contact-sheet"

        var launchArgument: String {
            switch self {
            case .postcards: "-ui-testing-editor-montage-postcards"
            case .threeWaySplit: "-ui-testing-editor-montage-three-way"
            case .contactSheet: "-ui-testing-editor-montage-contact-sheet"
            }
        }
    }

    func testPreviewDismissLeavesEveryCreativeSuggestionUnchanged() throws {
        for layout in [Layout.postcards, .threeWaySplit, .contactSheet] {
            let app = launch(layout, reset: true)
            let before = try document(app)
            XCTAssertTrue(try slots(in: before).contains { $0["media_kind"] as? String == "image" },
                          "The native preview fixture includes a first-class photo beside its video sources")
            openSuggestion(in: app)
            XCTAssertTrue(app.descendants(matching: .any)["native-montage-preview-video"].firstMatch.waitForExistence(timeout: 15),
                          "\(layout.rawValue) supplies a real source preview")
            XCTAssertTrue(app.staticTexts["native-montage-preview-range"].waitForExistence(timeout: 5))
            let image = XCTAttachment(screenshot: app.screenshot())
            image.name = "montage-\(layout.rawValue)-preview"
            image.lifetime = .keepAlways
            add(image)
            app.buttons["native-montage-preview-dismiss"].tap()
            closeSplitTool(in: app)
            XCTAssertEqual(try canonical(document(app)), try canonical(before), "Dismissing \(layout.rawValue) does not alter the edit")
            XCTAssertTrue(app.buttons["native-editor-undo"].exists)
            XCTAssertTrue(app.buttons["native-editor-save"].exists)
            XCTAssertFalse(app.buttons["native-editor-undo"].isEnabled, "Dismiss does not create an Undo entry")
            XCTAssertFalse(app.buttons["native-editor-save"].isEnabled, "Dismiss does not make the edit dirty")
            app.terminate()
        }
    }

    func testPostcardsApplyMoveUndoRedoAndPersist() throws {
        let app = launch(.postcards, reset: true)
        applySuggestion(in: app)
        try adjustBothBoundaries(in: app)
        let applied = try document(app)
        XCTAssertEqual(try presentation(in: applied), "postcards")
        XCTAssertEqual(try panelCount(in: applied), 3)

        app.buttons["native-montage-select-panel-1"].tap()
        let nudge = app.buttons["native-montage-postcard-arrow.right"]
        XCTAssertTrue(nudge.exists)
        nudge.tap()
        let repositioned = try document(app)
        let oldOffsets = try XCTUnwrap(try section(in: applied)["panel_offsets"] as? [[String: Double]])
        let newOffsets = try XCTUnwrap(try section(in: repositioned)["panel_offsets"] as? [[String: Double]])
        XCTAssertEqual(try XCTUnwrap(newOffsets[1]["x"]), try XCTUnwrap(oldOffsets[1]["x"]) + 0.04, accuracy: 0.001)
        XCTAssertEqual([newOffsets[0], newOffsets[2]], [oldOffsets[0], oldOffsets[2]])
        app.buttons["native-montage-panel-later"].tap()
        let moved = try document(app)
        XCTAssertNotEqual(try canonical(moved), try canonical(applied), "A postcard panel remains independently editable after Apply")
        closeSplitTool(in: app)
        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(repositioned))
        app.buttons["native-editor-redo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(moved))
        try saveAndReopen(app, expected: moved, layout: .postcards)
    }

    func testThreeWaySplitApplyMoveUndoRedoAndPersist() throws {
        let app = launch(.threeWaySplit, reset: true)
        applySuggestion(in: app)
        try adjustBothBoundaries(in: app)
        let applied = try document(app)
        XCTAssertNil(try presentation(in: applied))
        XCTAssertEqual(try panelCount(in: applied), 3)

        app.buttons["native-montage-select-panel-2"].tap()
        app.buttons["native-montage-panel-earlier"].tap()
        let moved = try document(app)
        XCTAssertNotEqual(try canonical(moved), try canonical(applied), "Each three-way panel is independently ordered after Apply")
        closeSplitTool(in: app)
        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(applied))
        app.buttons["native-editor-redo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(moved))
        try saveAndReopen(app, expected: moved, layout: .threeWaySplit)
    }

    func testContactSheetRevealApplyRevealUndoRedoAndPersist() throws {
        let app = launch(.contactSheet, reset: true)
        applySuggestion(in: app)
        try adjustBothBoundaries(in: app)
        let applied = try document(app)
        XCTAssertEqual(try presentation(in: applied), "contact_sheet_reveal")
        XCTAssertEqual(try panelCount(in: applied), 3)

        app.buttons["native-montage-select-panel-1"].tap()
        app.buttons["native-montage-reveal-panel"].tap()
        let revealed = try document(app)
        XCTAssertEqual(try revealPanel(in: revealed), 1)
        closeSplitTool(in: app)
        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(applied))
        app.buttons["native-editor-redo"].tap()
        XCTAssertEqual(try canonical(document(app)), try canonical(revealed))
        try saveAndReopen(app, expected: revealed, layout: .contactSheet)
    }

    private func launch(_ layout: Layout, reset: Bool) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = [
            "-ui-testing-editor",
            "-ui-testing-editor-montage-layout",
            "-ui-testing-editor-split-persistence",
            "-ui-testing-editor-split-mixed-media",
            "-ui-testing-editor-document-snapshot",
            "-ui-testing-editor-live-preview",
            layout.launchArgument,
        ]
        if reset { app.launchArguments.append("-ui-testing-editor-split-persistence-reset") }
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        if ProcessInfo.processInfo.environment["KRIA_MONTAGE_EVIDENCE"] == "1" {
            app.launchEnvironment["KRIA_MONTAGE_EVIDENCE"] = "1"
        }
        app.launch()
        return app
    }

    private func openSuggestion(in app: XCUIApplication) {
        let tool = app.buttons["native-editor-tool-split"]
        let rail = app.descendants(matching: .any)["native-editor-tool-rail"].firstMatch
        for _ in 0..<3 where !tool.isHittable { rail.swipeLeft() }
        XCTAssertTrue(tool.isHittable, "Split is reachable from the native editor rail")
        tool.tap()
        let suggestion = app.buttons["native-montage-suggestion"]
        XCTAssertTrue(suggestion.waitForExistence(timeout: 10), app.debugDescription)
        suggestion.tap()
    }

    private func applySuggestion(in app: XCUIApplication) {
        openSuggestion(in: app)
        let apply = app.buttons["native-montage-preview-apply"]
        let ready = NSPredicate(format: "exists == true AND isEnabled == true")
        let expectation = XCTNSPredicateExpectation(predicate: ready, object: apply)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: 15), .completed,
                       "A verified preview is required before Apply. \(app.debugDescription)")
        apply.tap()
        XCTAssertTrue(app.buttons["native-montage-select-panel-0"].waitForExistence(timeout: 10),
                      "Apply opens the editable native panel controls")
    }

    private func adjustBothBoundaries(in app: XCUIApplication) throws {
        let before = try document(app)
        let range = app.staticTexts["native-montage-section-range"]
        XCTAssertTrue(range.waitForExistence(timeout: 5))
        XCTAssertEqual(range.label, "0:00.0 to 0:01.5")
        XCTAssertFalse(app.buttons["native-montage-start-earlier"].isEnabled, "Don't borrow an unrelated clip")
        let later = app.buttons["native-montage-start-later"]
        XCTAssertTrue(later.isEnabled)
        later.tap()
        let advanced = try document(app)
        let advancedSlots = try slots(in: advanced)
        let lead = try XCTUnwrap(advancedSlots.first)
        XCTAssertNil(lead["split_section_id"])
        XCTAssertNotNil((lead["slot_id"] as? String).flatMap(UUID.init(uuidString:)))
        XCTAssertEqual(try XCTUnwrap(lead["duration_s"] as? Double), 0.2, accuracy: 0.001)
        XCTAssertEqual(try XCTUnwrap(try section(in: advanced)["duration_s"] as? Double), 1.3, accuracy: 0.001)
        XCTAssertEqual(try canonical(try slots(in: before).suffix(2).map { $0 }), try canonical(try slots(in: advanced).suffix(2).map { $0 }))

        let earlier = app.buttons["native-montage-start-earlier"]
        XCTAssertTrue(earlier.isEnabled)
        earlier.tap()
        XCTAssertEqual(try XCTUnwrap(try section(in: document(app))["duration_s"] as? Double), 1.5, accuracy: 0.001)
        later.tap()
        let laterEnd = app.buttons["native-montage-extend-section"]
        XCTAssertTrue(laterEnd.isEnabled)
        laterEnd.tap()
        let changed = try document(app)
        XCTAssertEqual(range.label, "0:00.2 to 0:01.7")
        XCTAssertEqual(try XCTUnwrap(try section(in: changed)["duration_s"] as? Double), 1.5, accuracy: 0.001)
        let changedSlots = try slots(in: changed)
        let tail = changedSlots[4]
        XCTAssertNil(tail["split_section_id"])
        XCTAssertNotNil((tail["slot_id"] as? String).flatMap(UUID.init(uuidString:)))
        XCTAssertEqual(try XCTUnwrap(tail["in_s"] as? Double), 1.7, accuracy: 0.001)
        XCTAssertEqual(try canonical(try slots(in: before).suffix(2).map { $0 }), try canonical(try slots(in: changed).suffix(2).map { $0 }))
    }

    private func closeSplitTool(in app: XCUIApplication) {
        let done = app.buttons["native-editor-split-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5))
        done.tap()
    }

    private func saveAndReopen(_ app: XCUIApplication, expected: [String: Any], layout: Layout) throws {
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.isEnabled, "Applying a suggestion creates an explicit Saveable edit")
        save.tap()
        let saved = NSPredicate(format: "label == %@ AND isEnabled == false", "Saved")
        expectation(for: saved, evaluatedWith: save)
        waitForExpectations(timeout: 10)
        app.terminate()

        let reopened = launch(layout, reset: false)
        XCTAssertTrue(reopened.descendants(matching: .any)["native-editor-clip-1"].firstMatch.waitForExistence(timeout: 20))
        var actual = try document(reopened)
        var authored = expected
        // The fixture rebuilds the legacy UI mirror at launch. Save persists the
        // actual timeline and section lanes, not the previous launch's mirror.
        actual.removeValue(forKey: "ios_editor")
        authored.removeValue(forKey: "ios_editor")
        for key in Set(actual.keys).union(authored.keys).sorted() {
            XCTAssertEqual(try canonical(actual[key] ?? NSNull()), try canonical(authored[key] ?? NSNull()),
                           "Save/reopen preserves the authored \(key) lane")
        }
        XCTAssertFalse(reopened.buttons["native-editor-save"].isEnabled)
        if ProcessInfo.processInfo.environment["KRIA_MONTAGE_PHOTOS_EXPORT"] == "1" {
            let export = reopened.buttons["native-editor-export"]
            export.tap()
            let saveVideo = reopened.buttons["Save to Photos"]
            XCTAssertTrue(saveVideo.waitForExistence(timeout: 10))
            saveVideo.tap()
            let exported = reopened.descendants(matching: .any)["native-editor-export-state"].firstMatch
            let saved = NSPredicate(format: "label CONTAINS %@", "Saved to Photos")
            XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: saved, object: exported)], timeout: 120), .completed)
        }
    }

    private func document(_ app: XCUIApplication) throws -> [String: Any] {
        let probe = app.descendants(matching: .any)["native-editor-test-document"].firstMatch
        XCTAssertTrue(probe.waitForExistence(timeout: 5))
        let value = try XCTUnwrap(probe.value as? String)
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(value.utf8)) as? [String: Any])
        let payload = try XCTUnwrap(root["editor_payload"] as? [String: Any])
        return try XCTUnwrap(payload["sections"] as? [String: Any])
    }

    private func canonical(_ value: Any) throws -> Data {
        try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys, .fragmentsAllowed])
    }

    private func section(in document: [String: Any]) throws -> [String: Any] {
        try XCTUnwrap((document["split_screen_sections"] as? [[String: Any]])?.first)
    }

    private func slots(in document: [String: Any]) throws -> [[String: Any]] {
        try XCTUnwrap(document["timeline_slots"] as? [[String: Any]])
    }

    private func presentation(in document: [String: Any]) throws -> String? {
        try section(in: document)["presentation"] as? String
    }

    private func panelCount(in document: [String: Any]) throws -> Int {
        try XCTUnwrap(try section(in: document)["panel_count"] as? Int)
    }

    private func revealPanel(in document: [String: Any]) throws -> Int {
        try XCTUnwrap(try section(in: document)["reveal_panel"] as? Int)
    }
}
