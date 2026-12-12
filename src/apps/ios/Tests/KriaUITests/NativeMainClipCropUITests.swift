import XCTest

/// KRI-1789: crop one main timeline clip of a phone-rendered open timeline from the clip's context strip.
///
/// The fixture is the authored device edit the split-screen tests use (two clips from two 20 s sources, a text, a
/// picture and a drawing) without a split. The clip is duplicated first, so the edit holds a second placement of the
/// same source. Every step reads the document the editor would Save.
///
/// Ways it can fail, each asserted below: Crop missing or disabled on a main clip; the crop lands on the neighbour or
/// on the other placement of the same source; it changes a window, speed or sound; text, picture or drawing move;
/// Undo needs more than one step or Redo loses it; Cancel keeps the change or leaves an undo step; Reset leaves the
/// crop; Save and reopen drop it.
///
/// A Talk to Camera edit still on its range timeline is limited to Range: its server capabilities list
/// `clips.source_window` and no `clips.source_crop` (asserted against the real server in
/// `test_kri1789_main_clip_crop.py`), and its Save refuses a crop. Ways that limit can fail in the app: Crop shows on
/// the segment's context strip or in its Adjust panel although the key is absent; hiding Crop also hides or disables
/// Range; looking for Crop leaves an unsaved edit behind.
@MainActor
final class NativeMainClipCropUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    func testMainClipCropTouchesOnlyThatPlacementAndSurvivesUndoCancelResetAndReopen() throws {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-split-screen", "-ui-testing-editor-split-global-layers",
            "-ui-testing-editor-live-preview", "-ui-testing-editor-document-snapshot",
            "-ui-testing-editor-split-persistence", "-ui-testing-editor-split-persistence-reset",
            "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        selectClip(1, in: app)

        // A second placement of the same source, right after the first.
        app.buttons["native-editor-adjust"].tap()
        let duplicate = app.buttons["native-editor-split-duplicate"]
        XCTAssertTrue(duplicate.waitForExistence(timeout: 5))
        duplicate.tap()
        app.buttons["native-editor-clip-done"].tap()
        let base = try sections(app)
        let baseRows = try rows(base)
        XCTAssertEqual(baseRows.count, 3)
        XCTAssertEqual(baseRows[0]["clip_index"] as? Int, baseRows[1]["clip_index"] as? Int, "The copy plays the same source")
        XCTAssertNotEqual(baseRows[0]["clip_index"] as? Int, baseRows[2]["clip_index"] as? Int)
        XCTAssertTrue(baseRows.allSatisfy { $0["source_crop"] == nil || $0["source_crop"] is NSNull })
        let editedID = try XCTUnwrap(baseRows[0]["slot_id"] as? String)

        selectClip(1, in: app)
        pinchCrop(in: app)
        app.buttons["native-editor-inspector-done"].tap()
        let cropped = try sections(app)
        let crop = try assertOnlyCropChanged(from: base, to: cropped, editedID: editedID)
        XCTAssertGreaterThan(try XCTUnwrap(crop["width"]), 0)
        XCTAssertLessThan(try XCTUnwrap(crop["width"]), 1)
        XCTAssertGreaterThan(try XCTUnwrap(crop["height"]), 0)
        XCTAssertLessThan(try XCTUnwrap(crop["height"]), 1)
        attach(app, "Main clip cropped")

        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(base), "One Crop visit is one undo step")
        app.buttons["native-editor-redo"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(cropped))

        // Cancel throws the visit away without an undo step of its own.
        selectClip(1, in: app)
        pinchCrop(in: app)
        XCTAssertNotEqual(try plain(try sections(app)), try plain(cropped), "The pinch must change the crop")
        app.buttons["native-editor-crop-cancel"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(cropped), "Cancel restores the crop")
        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(base), "Cancel leaves no undo step")
        app.buttons["native-editor-redo"].tap()

        // Reset clears this clip's crop only, and undoes in one step.
        selectClip(1, in: app)
        openCrop(in: app)
        // The crop screen's identifier reaches its buttons, so Reset is found by its label.
        app.buttons.matching(NSPredicate(
            format: "identifier == %@ AND label == %@", "native-editor-crop-sheet", "Reset")).firstMatch.tap()
        app.buttons["native-editor-inspector-done"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(base), "Reset removes the crop")
        app.buttons["native-editor-undo"].tap()
        XCTAssertEqual(try plain(try sections(app)), try plain(cropped))

        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.isEnabled)
        save.tap()
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@ AND isEnabled == false", "Saved"), object: save)
        XCTAssertEqual(XCTWaiter.wait(for: [saved], timeout: 40), .completed)
        app.terminate()
        app.launchArguments.removeAll { $0 == "-ui-testing-editor-split-persistence-reset" }
        app.launch()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-clip-1"].firstMatch.waitForExistence(timeout: 30))
        let reopened = try sections(app)
        XCTAssertEqual(try plain(reopened)["timeline_slots"] as? NSArray, try plain(cropped)["timeline_slots"] as? NSArray,
                       "Save and reopen keep the crop on that clip")
        attach(app, "Main clip crop after Save and reopen")
    }

    func testTalkToCameraRangeDraftOffersRangeButNoCrop() {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-talking-range", "-ui-testing-editor-talking-range-reset",
            "-ui-testing-editor-live-preview", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        app.launch()
        selectClip(1, in: app)

        let range = app.buttons["native-editor-clip-range"]
        XCTAssertTrue(range.waitForExistence(timeout: 5), "A range draft keeps Range on its segments")
        XCTAssertTrue(range.isEnabled)
        XCTAssertFalse(app.buttons["native-editor-clip-crop"].exists, "No Crop on a segment whose Save cannot keep one")
        attach(app, "Talk to Camera range draft: Range, no Crop")

        app.buttons["native-editor-adjust"].tap()
        let done = app.buttons["native-editor-clip-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5), "The segment's Adjust panel opens")
        XCTAssertFalse(app.buttons["native-editor-footage-crop"].exists, "No Crop in the Adjust panel either")
        attach(app, "Talk to Camera range draft: Adjust panel without Crop")
        done.tap()
        XCTAssertFalse(app.buttons["native-editor-save"].isEnabled, "Looking for Crop changes nothing")
    }

    // MARK: Helpers

    private func selectClip(_ number: Int, in app: XCUIApplication) {
        let clip = app.descendants(matching: .any)["native-editor-clip-\(number)"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 30))
        // A second tap could clear an existing selection.
        if !clip.isSelected { clip.tap() }
        XCTAssertTrue(clip.isSelected)
    }

    /// The discoverable path: Crop on the selected clip's context strip.
    private func openCrop(in app: XCUIApplication) {
        let crop = app.buttons["native-editor-clip-crop"]
        XCTAssertTrue(crop.waitForExistence(timeout: 5), "A main clip offers Crop")
        XCTAssertTrue(crop.isEnabled, "Crop is open on a phone-rendered open timeline")
        crop.tap()
        let editor = app.otherElements.matching(NSPredicate(
            format: "identifier == %@ AND label == %@", "native-editor-crop-sheet", "Crop area")).firstMatch
        XCTAssertTrue(editor.waitForExistence(timeout: 20), "Crop must load the clip's own frame")
    }

    private func pinchCrop(in app: XCUIApplication) {
        openCrop(in: app)
        let image = app.images["native-editor-crop-sheet"].firstMatch
        XCTAssertTrue(image.exists)
        image.pinch(withScale: 2, velocity: 1)
    }

    private func sections(_ app: XCUIApplication) throws -> [String: Any] {
        let element = app.descendants(matching: .any)["native-editor-test-document"].firstMatch
        XCTAssertTrue(element.waitForExistence(timeout: 5))
        let data = try XCTUnwrap((element.value as? String)?.data(using: .utf8))
        let root = try XCTUnwrap(try JSONSerialization.jsonObject(with: data) as? [String: Any])
        let payload = try XCTUnwrap(root["editor_payload"] as? [String: Any])
        return try XCTUnwrap(payload["sections"] as? [String: Any])
    }

    private func rows(_ sections: [String: Any]) throws -> [[String: Any]] {
        try XCTUnwrap(sections["timeline_slots"] as? [[String: Any]])
    }

    /// A cleared crop may be written as an explicit null; for comparisons it is the same as no crop.
    private func plain(_ sections: [String: Any]) throws -> NSDictionary {
        var value = sections
        value["timeline_slots"] = try rows(sections).map { row in
            var row = row
            if row["source_crop"] is NSNull { row.removeValue(forKey: "source_crop") }
            return row
        }
        return NSDictionary(dictionary: value)
    }

    /// Every section and every other row is untouched; the edited row differs only by its crop, which it returns.
    private func assertOnlyCropChanged(from before: [String: Any], to after: [String: Any], editedID: String) throws -> [String: Double] {
        var otherBefore = before, otherAfter = after
        otherBefore.removeValue(forKey: "timeline_slots"); otherAfter.removeValue(forKey: "timeline_slots")
        XCTAssertEqual(NSDictionary(dictionary: otherAfter), NSDictionary(dictionary: otherBefore), "Text, pictures and drawings keep their place")
        let old = try rows(before), new = try rows(after)
        XCTAssertEqual(new.map { $0["slot_id"] as? String }, old.map { $0["slot_id"] as? String })
        var crop: [String: Double]?
        for (was, now) in zip(old, new) {
            guard was["slot_id"] as? String == editedID else {
                XCTAssertEqual(NSDictionary(dictionary: now), NSDictionary(dictionary: was), "Neighbours and the same source's other placement stay as they were")
                continue
            }
            crop = now["source_crop"] as? [String: Double]
            var expected = was
            expected["source_crop"] = now["source_crop"]
            XCTAssertEqual(NSDictionary(dictionary: now), NSDictionary(dictionary: expected), "Crop changes no window, speed or sound")
        }
        return try XCTUnwrap(crop)
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
