import XCTest

/// KRI-1822: making a generated clip from the chat and changing its version in the editor, against the offline server
/// (`CutawayUITestFixture`, the rules of `routes/cutaways.py`). The test names carry the rows of the failure list in
/// docs/pipelines/generated-scenes.md, "On the iPhone".
@MainActor
final class CutawayUITests: XCTestCase {
    private static let sceneActions = ["native-editor-scene-changes", "native-editor-scene-edit-words", "native-editor-scene-edit-prompt",
                                       "visuals-edit-scene-copy", "native-editor-visual-display"]

    override func setUp() { continueAfterFailure = false }

    private func launch(_ environment: [String: String] = [:], language: String? = nil, largestText: Bool = false,
                        relaunching app: XCUIApplication? = nil) -> XCUIApplication {
        let app = app ?? XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_CUTAWAY": "1"].merging(environment) { $1 }
        app.launch()
        return app
    }

    private func launchEditor(language: String? = nil, textSize: String? = nil, unread: Bool = false,
                              skippedMedia: Bool = false, joke: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim"]
        if skippedMedia { app.launchArguments += ["-ui-testing-editor-live-preview", "-ui-testing-editor-skipped-media"] }
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1", "KRIA_CHAT_SCENE_SETS": "1", "KRIA_EDITOR_SCENE_CARD": "upload-on-top",
                                 "KRIA_EDITOR_CUTAWAY_CARD": "scene-cover"]
        if unread {
            app.launchEnvironment["KRIA_EDITOR_CUTAWAY_CARD"] = nil
            app.launchEnvironment["KRIA_EDITOR_CUTAWAY_UNREAD"] = "1"
        }
        if joke { app.launchEnvironment["KRIA_CHAT_CUTAWAY_JOKE"] = "1" }
        if let textSize { app.launchEnvironment["UI_TEST_DYNAMIC_TYPE_SIZE"] = textSize }
        app.launch()
        let card = element(app, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(card.waitForExistence(timeout: 30))
        card.tap()
        return app
    }

    private func localized(_ key: String, _ language: String?) -> String {
        guard let language, let path = Bundle(for: Self.self).path(forResource: language, ofType: "lproj"),
              let bundle = Bundle(path: path) else { return key }
        return bundle.localizedString(forKey: key, value: key, table: nil)
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// A new montage chat whose video the offline server finishes; the server then offers the clip.
    private func openOffer(_ app: XCUIApplication, language: String? = nil, button: String = "cutaway-make") -> XCUIElement {
        let openProjects = app.buttons[localized("Open projects", language)]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        wait(for: newChat, "enabled == true")
        newChat.tap()
        app.chooseFormat("montage")
        let send = app.buttons[localized("Send clips", language)]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        let create = app.buttons[localized("Create this video", language)]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        let make = app.buttons[button]
        XCTAssertTrue(make.waitForExistence(timeout: 40), "the chat offers the clip once the video is ready")
        wait(for: make, "enabled == true")
        reveal(make, in: app)
        return make
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        // The editor's panel scrolls in its own part of the screen, which the largest text makes small: a swipe on the whole
        // app starts on the tabs above it, and any swipe jumps over a button. So it is dragged by less than its height.
        let panel = app.scrollViews["native-editor-visuals-scroll"]
        if panel.exists {
            for _ in 0..<40 where !element.isHittable {
                panel.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.8))
                    .press(forDuration: 0.05, thenDragTo: panel.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.35)),
                           withVelocity: .slow, thenHoldForDuration: 0.1)
            }
        } else {
            for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        }
    }

    private func wait(for element: XCUIElement, _ format: String, _ argument: String? = nil, timeout: TimeInterval = 30, _ message: String = "") {
        let predicate = argument.map { NSPredicate(format: format, $0) } ?? NSPredicate(format: format)
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: timeout), .completed, message)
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

    // MARK: The chat

    func testD1D16MakeClipIsMadeOnceAndUndoLeavesTheVersionToUseAgain() {
        let app = launch()
        let make = openOffer(app)
        let card = element(app, "cutaway-card")
        XCTAssertTrue(card.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "I scored 12 goals")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts["0:08 to 0:10"].waitForExistence(timeout: 10), "the quote gives the place in the video")
        XCTAssertFalse(card.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "$")).firstMatch.exists)
        shot(app, "cutaway-offer")
        make.doubleTap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Making")
        XCTAssertFalse(make.exists)
        shot(app, "cutaway-making")
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added")
        XCTAssertTrue(app.buttons["cutaway-open"].exists)
        shot(app, "cutaway-added")
        app.buttons["cutaway-undo"].tap()
        XCTAssertTrue(app.buttons["cutaway-use"].waitForExistence(timeout: 10), "the version is kept")
        app.buttons["cutaway-use"].tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added")
    }

    func testD3AStaleQuoteShowsTheNewPlaceAndWaitsForANewTap() {
        let app = launch(["KRIA_CHAT_CUTAWAY_STALE": "1"])
        let make = openOffer(app)
        XCTAssertTrue(app.staticTexts["0:08 to 0:10"].waitForExistence(timeout: 10))
        make.tap()
        wait(for: element(app, "cutaway-problem"), "label CONTAINS %@", "The edit has changed.")
        XCTAssertTrue(app.staticTexts["0:05 to 0:07"].waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "cutaway-state").waitForExistence(timeout: 4), "nothing is made without a new tap")
        make.tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added")
    }

    func testD6ARelaunchGoesOnWithTheClipBeingMade() {
        let persist = UUID().uuidString
        let app = launch(["KRIA_CHAT_CUTAWAY_HOLD": "1", "KRIA_GENERATED_MEDIA_PERSIST": persist])
        openOffer(app).tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Making")
        app.terminate()
        _ = launch(["KRIA_GENERATED_MEDIA_PERSIST": persist], relaunching: app)
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added", timeout: 60)
        XCTAssertFalse(app.buttons["cutaway-make"].exists)
    }

    func testD7D8AFailedVersionSaysWhyAndAnotherCanBeMade() {
        let app = launch(["KRIA_CHAT_CUTAWAY_FAIL": "1"])
        openOffer(app).tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "This version could not be made.")
        shot(app, "cutaway-failed")
        app.buttons["cutaway-another"].tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added", timeout: 40)
    }

    func testD7AStateThisAppDoesNotKnowShowsTheServersSentenceAndDoesNotSpin() {
        let app = launch(["KRIA_CHAT_CUTAWAY_STATE": "paused"])
        openOffer(app).tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Kria paused this version.")
        XCTAssertTrue(app.buttons["cutaway-another"].isEnabled)
    }

    func testD21ARefusedCheckOffersToCheckAgainInsteadOfSpinning() {
        let app = launch(["KRIA_CHAT_CUTAWAY_REFUSE": "1"])
        openOffer(app).tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Couldn’t check this version")
        shot(app, "cutaway-unchecked")
        app.buttons["cutaway-check-again"].tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added")
        XCTAssertFalse(element(app, "cutaway-problem").exists)
    }

    func testD18AClipToCheckKeepsItsActionsInWholeWords() { checkActions([nil, "de"], largest: false) }

    func testD18AClipToCheckKeepsItsActionsInWholeWordsAtTheLargestText() { checkActions(["tr", "de"], largest: true) }

    private func checkActions(_ languages: [String?], largest: Bool) {
        for language in languages {
            let app = launch(["KRIA_CHAT_CUTAWAY_REVIEW": "1"], language: language, largestText: largest)
            openOffer(app, language: language).tap()
            let open = app.buttons["cutaway-open"], undo = app.buttons["cutaway-undo"]
            XCTAssertTrue(open.waitForExistence(timeout: 40))
            reveal(undo, in: app)
            shot(app, "cutaway-check-chat-\(language ?? "en")\(largest ? "-largest" : "")")
            for button in [open, undo] {
                XCTAssertLessThanOrEqual(button.frame.height, largest ? 100 : 48, "\(button.label) is on one line")
                XCTAssertLessThanOrEqual(button.frame.maxX, element(app, "cutaway-card").frame.maxX)
            }
            app.terminate()
        }
    }

    func testD17AnAccountWithoutClipsSeesNoCard() {
        let app = launch(["KRIA_CHAT_CUTAWAY_CAPABILITY": "0", "KRIA_CHAT_SCENE_SETS": "1"])
        let openProjects = app.buttons["Open projects"]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        wait(for: newChat, "enabled == true")
        newChat.tap()
        app.chooseFormat("montage")
        app.buttons["Send clips"].tap()
        let create = app.buttons["Create this video"]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        XCTAssertTrue(app.buttons["scene-make"].waitForExistence(timeout: 40), "the events sent with the offer have arrived")
        XCTAssertFalse(element(app, "cutaway-card").exists)
    }

    func testD18TurkishARightToLeftQuoteAndTheLargestTextKeepTheActionsOnTheCard() {
        let app = launch(["KRIA_CHAT_CUTAWAY_QUOTE": "الاستحواذ كان ثمانية وستين بالمئة في الشوط الثاني"], language: "tr", largestText: true)
        let make = openOffer(app, language: "tr")
        XCTAssertEqual(make.label, localized("Make clip", "tr"))
        XCTAssertNotEqual(make.label, "Make clip")
        shot(app, "cutaway-offer-tr-largest")
        make.tap()
        let open = app.buttons["cutaway-open"]
        XCTAssertTrue(open.waitForExistence(timeout: 40))
        reveal(open, in: app)
        XCTAssertTrue(open.isHittable)
        reveal(app.buttons["cutaway-undo"], in: app)
        XCTAssertTrue(app.buttons["cutaway-undo"].isHittable)
        shot(app, "cutaway-added-tr-largest")
    }

    // MARK: The editor

    func testD11D15VersionsAreChosenMadeCheckedAndUndoneWithoutASceneAction() {
        let app = launchEditor()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 15))
        let first = app.buttons["cutaway-version-0"], second = app.buttons["cutaway-version-1"], third = app.buttons["cutaway-version-2"]
        XCTAssertTrue(second.isSelected)
        XCTAssertEqual(first.label, "Version 1")
        for id in Self.sceneActions { XCTAssertFalse(element(app, id).exists, "\(id) is for scenes") }
        XCTAssertTrue(element(app, "cutaway-check").exists)
        shot(app, "cutaway-check")
        app.buttons["cutaway-keep"].tap()
        XCTAssertTrue(element(app, "cutaway-check").waitForNonExistence(timeout: 10))
        XCTAssertTrue(second.isSelected)

        first.tap()
        wait(for: first, "selected == true")
        shot(app, "cutaway-versions")
        let undo = app.buttons["cutaway-undo"]
        reveal(undo, in: app)
        undo.tap()
        wait(for: second, "selected == true")

        let another = app.buttons["cutaway-another"]
        reveal(another, in: app)
        another.tap()
        XCTAssertTrue(third.waitForExistence(timeout: 10))
        wait(for: third, "selected == true")
        XCTAssertTrue(another.isEnabled)
    }

    // MARK: Closing the app (KRI-1888)

    /// KRI-1888: the editor fixture's clip, whose offline server keeps the clip and its draft card under `persist`, so a
    /// relaunch with the same key reopens what the server kept.
    private func launchEditorKeepingClip(_ persist: String, relaunching app: XCUIApplication? = nil) -> XCUIApplication {
        let app = app ?? XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-scene-trim"]
        app.launchEnvironment = ["UI_TEST_REDUCE_MOTION": "1", "KRIA_CHAT_SCENE_SETS": "1", "KRIA_EDITOR_SCENE_CARD": "upload-on-top",
                                 "KRIA_EDITOR_CUTAWAY_CARD": "scene-cover", "KRIA_GENERATED_MEDIA_PERSIST": persist]
        app.launch()
        let card = element(app, "native-editor-timeline-media_overlay-scene-cover")
        XCTAssertTrue(card.waitForExistence(timeout: 30))
        card.tap()
        return app
    }

    /// Where in its file the clip's bar starts (`from=` in the scene-trim fixture's bar value), the `clip_trim_start_s` a
    /// Save would send.
    private func clipFromS(_ bar: XCUIElement) -> Double? {
        guard let value = bar.value as? String, let range = value.range(of: "from=") else { return nil }
        return Double(value[range.upperBound...].prefix { $0 == "." || $0.isNumber })
    }

    private func waitForClipFrom(_ bar: XCUIElement, _ expected: Double, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        let settled = NSPredicate { _, _ in self.clipFromS(bar).map { abs($0 - expected) < 0.002 } ?? false }
        _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: settled, object: bar)], timeout: 10)
        XCTAssertEqual(clipFromS(bar) ?? -1, expected, accuracy: 0.002, "\(message): \(bar.value ?? "no value")", file: file, line: line)
    }

    /// Closes the clip's panel, so the timeline (and the selected bar's handles) is on screen.
    private func closeClipPanel(_ app: XCUIApplication) {
        let done = app.buttons["native-editor-visuals-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5))
        done.tap()
        XCTAssertTrue(element(app, "cutaway-versions").waitForNonExistence(timeout: 5), "Done closes the clip's panel")
    }

    /// Taps the clip's bar: its panel opens again with the versions.
    private func openClipPanel(_ app: XCUIApplication, _ bar: XCUIElement) {
        bar.tap()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 10), "the clip's versions are back")
    }

    /// Picks a version in the clip's panel, then closes the panel.
    private func pickClipVersion(_ app: XCUIApplication, _ version: XCUIElement) {
        reveal(version, in: app)
        version.tap()
        wait(for: version, "selected == true")
        closeClipPanel(app)
    }

    /// Drags the selected bar's leading handle in by `seconds` of its window, with the panel closed, and returns where the
    /// bar now starts in its file. Nothing is saved.
    private func trimClipStart(_ app: XCUIApplication, _ bar: XCUIElement, by seconds: Double) -> Double? {
        let grip = element(app, "native-editor-trim-leading")
        XCTAssertTrue(grip.waitForExistence(timeout: 5), "the clip has its leading handle")
        let before = clipFromS(bar)
        let start = grip.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: seconds * bar.frame.width, dy: 0)),
                    withVelocity: 300, thenHoldForDuration: 0.3)
        guard let before, let after = clipFromS(bar), after > before + 0.1 else {
            XCTFail("the leading handle trimmed the version: \(bar.value ?? "no value")")
            return nil
        }
        return after
    }

    /// D27: she trims the version on the card with its handle and does not save, picks the other version, and the app is
    /// closed. Opened again, picking her version brings it back where she trimmed it (the first report), and so does Undo
    /// (the second). Each reopened editor knows only what the server kept.
    func testD27HerUnsavedTrimComesBackWithItsVersionAfterTheAppIsClosed() {
        let persist = UUID().uuidString
        let app = launchEditorKeepingClip(persist)
        let bar = element(app, "native-editor-timeline-media_overlay-scene-cover")
        let first = app.buttons["cutaway-version-0"], second = app.buttons["cutaway-version-1"]
        XCTAssertTrue(second.waitForExistence(timeout: 15))
        XCTAssertTrue(second.isSelected)
        closeClipPanel(app)
        waitForClipFrom(bar, 0.5, "the second version starts where the draft placed it")
        guard let trimmed = trimClipStart(app, bar, by: 0.4) else { return }
        shot(app, "cutaway-trimmed-unsaved")
        openClipPanel(app, bar)
        pickClipVersion(app, first)
        waitForClipFrom(bar, 0.5, "the first version starts where the draft placed it")
        app.terminate()

        _ = launchEditorKeepingClip(persist, relaunching: app)
        XCTAssertTrue(first.waitForExistence(timeout: 15))
        XCTAssertTrue(first.isSelected, "the reopened editor shows the version the server placed")
        closeClipPanel(app)
        waitForClipFrom(bar, 0.5, "the first version, as the server placed it")
        openClipPanel(app, bar)
        pickClipVersion(app, second)
        waitForClipFrom(bar, trimmed, "picked again after the app was closed, her version starts where she trimmed it")
        shot(app, "cutaway-picked-again-after-relaunch")

        guard let trimmedAgain = trimClipStart(app, bar, by: 0.2) else { return }
        openClipPanel(app, bar)
        pickClipVersion(app, first)
        waitForClipFrom(bar, 0.5, "the first version keeps its own start")
        app.terminate()

        _ = launchEditorKeepingClip(persist, relaunching: app)
        XCTAssertTrue(first.waitForExistence(timeout: 15))
        XCTAssertTrue(first.isSelected)
        let undo = app.buttons["cutaway-undo"]
        reveal(undo, in: app)
        undo.tap()
        wait(for: second, "selected == true")
        closeClipPanel(app)
        waitForClipFrom(bar, trimmedAgain, "Undo after the app was closed brings her version back where she trimmed it")
        shot(app, "cutaway-undo-after-relaunch")
    }

    func testD24AClipWhoseListCannotBeReadOffersNoSceneAction() {
        let app = launchEditor(unread: true)
        XCTAssertTrue(app.staticTexts["Edit clip"].waitForExistence(timeout: 15))
        shot(app, "cutaway-unread")
        XCTAssertFalse(element(app, "cutaway-versions").exists)
        for id in Self.sceneActions { XCTAssertFalse(element(app, id).exists, "\(id) is for scenes") }
        // KRI-1889: nor is it called a scene at its last frame; her Visuals say it is a clip.
        app.buttons["native-editor-visuals-done"].tap()
        let grip = element(app, "native-editor-trim-trailing")
        XCTAssertTrue(grip.waitForExistence(timeout: 5))
        let start = grip.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 160, dy: 0)), withVelocity: 300, thenHoldForDuration: 0.3)
        let hint = try? element(app, "native-editor-timeline-trim-hint").snapshot()
        XCTAssertNotEqual(hint?.label, "End of the scene")
        XCTAssertEqual(hint?.label, "End of the clip")
    }

    func testD11AClipsEdgeStopsAtItsLastFrameAndSaysClip() {
        let app = launchEditor()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 15))
        app.buttons["native-editor-visuals-done"].tap()
        let grip = element(app, "native-editor-trim-trailing")
        XCTAssertTrue(grip.waitForExistence(timeout: 5))
        let start = grip.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 160, dy: 0)), withVelocity: 300, thenHoldForDuration: 0.3)
        let hint = try? element(app, "native-editor-timeline-trim-hint").snapshot()
        XCTAssertEqual(hint?.label, "End of the clip")
    }

    /// KRI-1889: the note for a card the preview could not draw, in German, whose sentence never fits one line on the
    /// preview: Retry goes under the sentence, at its leading edge, instead of squeezing it into a narrow column beside it.
    func testTheCouldNotLoadNoteInGermanPutsRetryUnderItsSentence() {
        let app = launchEditor(language: "de", skippedMedia: true)
        // The preview's identifier masks those of what it draws, so the note is found by its words.
        let sentence = app.staticTexts.containing(NSPredicate(format: "label BEGINSWITH %@", "1 Foto oder Video konnte")).firstMatch
        let retry = app.buttons[localized("Retry", "de")].firstMatch
        XCTAssertTrue(sentence.waitForExistence(timeout: 15))
        XCTAssertTrue(retry.waitForExistence(timeout: 5))
        shot(app, "skipped-media-de")
        XCTAssertGreaterThanOrEqual(retry.frame.minY, sentence.frame.maxY - 1, "Retry is under the sentence")
        XCTAssertLessThan(abs(retry.frame.minX - sentence.frame.minX), 2, "Retry starts at the sentence's leading edge")
        XCTAssertGreaterThan(sentence.frame.width, retry.frame.width, "the sentence keeps the note's width")
    }

    func testD18TheLargestTextInGermanKeepsEveryVersionAndActionNamed() {
        let app = launchEditor(language: "de", textSize: "accessibility5")
        let second = app.buttons["cutaway-version-1"]
        XCTAssertTrue(second.waitForExistence(timeout: 15))
        XCTAssertEqual(app.buttons["cutaway-another"].label, localized("Try another version", "de"))
        XCTAssertNotEqual(app.buttons["cutaway-another"].label, "Try another version")
        let first = app.buttons["cutaway-version-0"]
        reveal(first, in: app)
        shot(app, "cutaway-versions-de-largest")
        first.tap()
        wait(for: first, "selected == true")
    }

    /// KRI-1890: an edit opened from the Gallery reads its clips itself (no chat underneath). The offline server answers
    /// the Gallery's own open path (`GalleryClipUITestFixture`); the clip shows its first version.
    func testAClipIsChangedInAnEditOpenedFromTheGallery() {
        let app = launch(["KRIA_GALLERY_CLIP": "1"], language: "en")
        let openProjects = app.buttons["Open projects"]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let gallery = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Gallery'")).firstMatch
        XCTAssertTrue(gallery.waitForExistence(timeout: 10))
        gallery.tap()
        let video = app.buttons["Play Match day"]
        XCTAssertTrue(video.waitForExistence(timeout: 20), "the Gallery lists the finished video")
        video.tap()
        let edit = app.buttons["Edit video"]
        XCTAssertTrue(edit.waitForExistence(timeout: 10))
        edit.tap()
        let card = element(app, "native-editor-timeline-media_overlay-card-1")
        XCTAssertTrue(card.waitForExistence(timeout: 30), "the edit holds the clip's card")
        card.tap()
        let first = app.buttons["cutaway-version-0"], second = app.buttons["cutaway-version-1"]
        XCTAssertTrue(second.waitForExistence(timeout: 15), "the clip's versions are read in an edit opened from the Gallery")
        XCTAssertTrue(first.isSelected)
        shot(app, "cutaway-gallery-versions")
        // The versions are greyed until the edit has finished opening (its preview built); a tap before then does nothing
        // (KRI-1890 probe: CI tapped at 22 s while both were still disabled).
        wait(for: second, "enabled == true", timeout: 30, "the versions can be picked once the edit has opened")
        second.tap()
        wait(for: second, "selected == true", timeout: 15, "the card shows the version picked")
        let undo = app.buttons["cutaway-undo"]
        reveal(undo, in: app)
        wait(for: undo, "enabled == true", timeout: 15, "Undo can be tapped once the version is in")
        undo.tap()
        wait(for: first, "selected == true", timeout: 15, "Undo brings the first version back")
        shot(app, "cutaway-gallery-undone")
    }

    // MARK: Joke clips (KRI-1826)

    func testP1P3AJokeIsApprovedChangedAndApprovedAgainBeforeItsClipIsMade() {
        let app = launch(["KRIA_CHAT_CUTAWAY_JOKE": "1"])
        let approve = openOffer(app, button: "joke-approve")
        XCTAssertTrue(element(app, "joke-idea").label.contains("Grass brain"))
        XCTAssertFalse(app.buttons["cutaway-make"].exists, "no clip is offered before her yes")
        shot(app, "joke-idea")
        approve.tap()
        let make = app.buttons["cutaway-make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["0:08 to 0:10"].waitForExistence(timeout: 10))
        shot(app, "joke-approved")
        app.buttons["joke-change"].tap()
        let object = app.textFields.matching(identifier: "joke-object").firstMatch
        XCTAssertTrue(object.waitForExistence(timeout: 5))
        object.tap()
        object.typeText("s")
        app.buttons["joke-save"].tap()
        XCTAssertTrue(approve.waitForExistence(timeout: 10), "her own words are approved too")
        XCTAssertFalse(make.exists)
        reveal(approve, in: app)
        approve.tap()
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        wait(for: make, "enabled == true")
        reveal(make, in: app)
        make.tap()
        wait(for: element(app, "cutaway-state"), "label CONTAINS %@", "Added")
        shot(app, "joke-added")
        let reject = app.buttons["joke-reject"]
        reveal(reject, in: app)
        reject.tap()
        XCTAssertTrue(element(app, "joke-speaker-shows").waitForExistence(timeout: 10), "the card says why the speaker shows")
        shot(app, "joke-rejected")
    }

    func testP6TheJokeSoundIsChosenAndRemovedAndTheVersionStays() {
        let app = launchEditor(joke: true)
        XCTAssertTrue(app.buttons["cutaway-version-1"].waitForExistence(timeout: 15))
        let choose = app.buttons["joke-cue-choose"]
        reveal(choose, in: app)
        XCTAssertEqual(element(app, "joke-cue-name").label, "No sound")
        choose.tap()
        let use = app.buttons["joke-cue-use-fx-pop"]
        XCTAssertTrue(use.waitForExistence(timeout: 10))
        reveal(use, in: app)
        use.tap()
        wait(for: element(app, "joke-cue-name"), "label == %@", "Pop")
        shot(app, "joke-cue")
        app.buttons["joke-cue-remove"].tap()
        wait(for: element(app, "joke-cue-name"), "label == %@", "No sound")
        XCTAssertTrue(app.buttons["cutaway-version-1"].isSelected, "the clip's version is the same")
    }

    func testP9TheLargestTextInGermanKeepsEveryJokeActionNamed() {
        let app = launchEditor(language: "de", textSize: "accessibility5", joke: true)
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 15))
        for (id, english) in [("joke-change", "Change joke"), ("joke-reject", "Not this joke"),
                              ("joke-end-here", "End the joke at the playhead"), ("joke-cue-choose", "Choose a sound")] {
            let button = app.buttons[id]
            XCTAssertTrue(button.waitForExistence(timeout: 10), id)
            reveal(button, in: app)
            XCTAssertTrue(button.isHittable, id)
            XCTAssertEqual(button.label, localized(english, "de"))
            XCTAssertNotEqual(button.label, english)
        }
        shot(app, "joke-de-largest")
    }

    // MARK: The "Joke clips" page

    private func openJokes(_ app: XCUIApplication) {
        let back = app.buttons["native-editor-visuals-back"]
        XCTAssertTrue(back.waitForExistence(timeout: 15))
        back.tap()
        let page = app.buttons["visuals-jokes"]
        XCTAssertTrue(page.waitForExistence(timeout: 10))
        page.tap()
        XCTAssertTrue(app.buttons["joke-ask"].waitForExistence(timeout: 5))
    }

    private func type(_ text: String, in id: String, _ app: XCUIApplication) {
        let field = app.textFields.matching(identifier: id).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 5), id)
        reveal(field, in: app)
        field.tap()
        field.typeText(text + "\n")
    }

    func testP14P16AJokeIsAskedForInVisualsAndTheOneInTheVideoOpens() {
        let app = launchEditor(joke: true)
        openJokes(app)
        XCTAssertFalse(app.buttons["joke-ask"].isEnabled, "nothing to ask for without words")
        type("never said", in: "joke-words", app)
        app.buttons["joke-ask"].tap()
        wait(for: element(app, "joke-ask-problem"), "label CONTAINS %@", "The video doesn’t say these words.")
        XCTAssertEqual(app.textFields.matching(identifier: "joke-words").firstMatch.value as? String, "never said", "her words stay")
        shot(app, "jokes-refused")
        type(" but funny", in: "joke-words", app)
        XCTAssertFalse(element(app, "joke-ask-problem").exists, "the refusal was for the words before")
        app.buttons["joke-own"].tap()
        XCTAssertFalse(app.buttons["joke-ask"].isEnabled, "her own idea needs its words")
        app.buttons["joke-own"].tap()
        let open = app.buttons["cutaway-open"]
        reveal(open, in: app)
        shot(app, "jokes-list")
        open.tap()
        XCTAssertTrue(element(app, "cutaway-versions").waitForExistence(timeout: 10), "the joke in the video opens")
    }

    func testP12P13AnotherIdeaForTheSameWordsWaitsForHerYesBesideTheFirst() {
        let app = launchEditor(joke: true)
        openJokes(app)
        type("I scored 12 goals", in: "joke-words", app)
        app.buttons["joke-ask"].tap()
        let approve = app.buttons["joke-approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 10))
        reveal(approve, in: app)
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Tiny goalkeeper")).firstMatch.exists)
        XCTAssertFalse(app.buttons["cutaway-make"].exists, "no clip is offered before her yes")
        shot(app, "jokes-asked")
        approve.tap()
        XCTAssertTrue(app.buttons["cutaway-make"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["0:02 to 0:04"].waitForExistence(timeout: 10))
        shot(app, "jokes-approved")
    }

    func testP18TheLargestTextInGermanKeepsEveryActionOnTheJokesPageNamed() {
        let app = launchEditor(language: "de", textSize: "accessibility5", joke: true)
        openJokes(app)
        app.buttons["joke-own"].tap()
        for _ in 0..<4 { app.scrollViews["native-editor-visuals-scroll"].swipeDown() }
        for (id, english) in [("joke-ask", "Add my idea"), ("joke-own", "Let Kria think of one"), ("cutaway-open", "Open")] {
            let button = app.buttons[id]
            XCTAssertTrue(button.waitForExistence(timeout: 10), id)
            reveal(button, in: app)
            XCTAssertTrue(button.isHittable, id)
            XCTAssertEqual(button.label, localized(english, "de"))
            XCTAssertNotEqual(button.label, english)
        }
        shot(app, "jokes-de-largest")
    }
}
