import XCTest

/// CA-8: overlays are asked for, answered and made in the chat, and the finished images open the existing results sheet.
/// The offline server (`OverlaySetUITestFixture`) sends `overlay_set` events in the real shape. `KRIA_CHAT_OVERLAY_ECHO`
/// writes each overlay's generate requests and charged attempts into its title, so "no second charge" is read off the
/// screen. `KRIA_CHAT_OVERLAY_FAIL=third` fails the third overlay's first attempt; `KRIA_CHAT_OVERLAY_HOLD=1` leaves it
/// in flight.
///
/// KRI-1759: "Let Kria decide" (sheet, chat card, results sheet) is the editor's "Let Kria choose", and is offered only
/// with a loaded video. Pictures there still wait for "Make all pictures".
///
/// Failure modes pinned here: fixed prompts that read nothing from the video; the Generate tile still opening the six-screen sheet when the server offers the chat flow
/// (and the chat flow leaking in when it does not); the ask drawing twice or staying after the answer; the compose card
/// pricing or counting the wrong rows; a failed overlay hiding the ready ones, or Retry making the others again; a
/// relaunch mid-generation charging again; Review images opening anywhere but the sheet's results; and the editor's
/// Generate media leaving its in-editor panel (and its "Add to timeline") when the chat flow is on.
@MainActor
final class OverlayChatUITests: XCTestCase {
    private let planNonce = String(UUID().uuidString.prefix(8))

    override func setUp() { continueAfterFailure = false }

    private func launch(overlaySets: Bool = true, fail: Bool = false, hold: Bool = false, persist: String? = nil, relaunching app: XCUIApplication? = nil,
                        language: String? = nil, reduceTransparency: Bool = false) -> XCUIApplication {
        let app = app ?? XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_CHAT_VOICEOVER_SCRIPT": "1",
                                 "KRIA_GENERATED_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1"]
        if overlaySets { app.launchEnvironment["KRIA_CHAT_OVERLAY_SETS"] = "1"; app.launchEnvironment["KRIA_CHAT_OVERLAY_ECHO"] = "1" }
        if fail { app.launchEnvironment["KRIA_CHAT_OVERLAY_FAIL"] = "third" }
        if hold { app.launchEnvironment["KRIA_CHAT_OVERLAY_HOLD"] = "1" }
        if let persist { app.launchEnvironment["KRIA_GENERATED_MEDIA_PERSIST"] = persist }
        if reduceTransparency { app.launchEnvironment["UI_TEST_REDUCE_TRANSPARENCY"] = "1" }
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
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

    private func startChat(_ app: XCUIApplication, language: String? = nil) {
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
        XCTAssertTrue(app.buttons["voiceover-script-record"].waitForExistence(timeout: 20))
    }

    private func tapGenerateInTray(_ app: XCUIApplication) {
        app.buttons["voiceover-script-record"].tap()
        XCTAssertTrue(app.buttons["voiceover-skip"].waitForExistence(timeout: 10))
        app.buttons["voiceover-skip"].tap()
        let generate = app.buttons["generate-image"]
        XCTAssertTrue(generate.waitForExistence(timeout: 10))
        generate.tap()
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func shot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// The one button of this identifier or label that a finger can reach, once there is one.
    private func hittable(_ app: XCUIApplication, _ name: String) -> XCUIElement? {
        let matches = app.buttons.matching(NSPredicate(format: "identifier == %@ OR label == %@", name, name))
        let deadline = Date().addingTimeInterval(10)
        repeat {
            if let found = matches.allElementsBoundByIndex.first(where: \.isHittable) { return found }
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        } while Date() < deadline
        return nil
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<5 where !element.isHittable { app.swipeUp() }
    }

    /// A chat whose video is ready on this iPhone, so the editor can plan overlays from it.
    private func launchReadyVideoChat(overlaySets: Bool, plansPicture: Bool = false, published: Bool = false, scenes: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_CHAT_PLAN_BLOCKS": "1",
                                 "KRIA_CHAT_DEVICE_RENDER": "ready", "KRIA_CHAT_PLAN_BLOCKS_DEVICE": "1", "KRIA_GENERATED_MEDIA": "1",
                                 "KRIA_CHAT_DEVICE_SYNC_FAILURE": "1", "KRIA_CHAT_EDITOR_OVERLAY_PLAN": "1", "UI_TEST_REDUCE_MOTION": "1"]
        if overlaySets { app.launchEnvironment["KRIA_CHAT_OVERLAY_SETS"] = "1" }
        if scenes { app.launchEnvironment["KRIA_CHAT_SCENE_SETS"] = "1" }
        if plansPicture { app.launchEnvironment["KRIA_CHAT_OVERLAY_PLAN_PICTURE"] = planNonce }
        if published { app.launchEnvironment["KRIA_CHAT_DEVICE_PUBLISH_READY"] = "1" }
        app.launch()
        let openProjects = app.buttons["Open projects"]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)], timeout: 20), .completed)
        newChat.tap()
        app.chooseFormat("montage")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        let create = app.buttons["Create this video"]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        // A published video is the Ready result card; one still waiting for its sync only plays from this iPhone.
        XCTAssertTrue(app.buttons[published ? "Open editor" : "device-render-play"].waitForExistence(timeout: 60))
        return app
    }

    func testPreviewAnimatedOverlayBeforeAddingItInVisuals() throws {
        continueAfterFailure = false
        let app = launchReadyVideoChat(overlaySets: false, scenes: true)
        app.buttons["workspace-mode-editor"].tap()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let create = app.buttons["native-editor-generate-media"]
        XCTAssertTrue(create.waitForExistence(timeout: 10))
        create.tap()
        app.buttons["Animated scene"].tap()
        let prompt = element(app, "visuals-scene-prompt")
        let opened = prompt.waitForExistence(timeout: 6)
        shot("Animated scene from Visuals")
        XCTAssertTrue(opened, "Animated scene must keep its own prompt in Visuals")
        prompt.tap()
        prompt.typeText("Draw a rising sun")
        app.buttons["visuals-scene-generate"].tap()
        let add = app.buttons["visuals-scene-add"]
        XCTAssertTrue(add.waitForExistence(timeout: 30))
        shot("Preview before adding")
        let start = app.sliders["Start time"]
        start.adjust(toNormalizedSliderPosition: 1)
        XCTAssertTrue(app.staticTexts["Choose a time with room for the whole animation."].waitForExistence(timeout: 8))
        XCTAssertFalse(add.exists, "An animation cannot be cut off at the end of the video")
        // The fixture runs for one second and the animation needs 0.8 seconds.
        start.adjust(toNormalizedSliderPosition: 0.1)
        XCTAssertTrue(add.waitForExistence(timeout: 15), "Moving earlier restores the preview")
        app.buttons["Close"].tap()
        let saved = app.buttons["native-editor-add-visual-preview-scene"]
        XCTAssertTrue(saved.waitForExistence(timeout: 10), "Closing the preview keeps the scene available")
        saved.tap()
        XCTAssertTrue(add.waitForExistence(timeout: 15))
        XCTAssertTrue(eventuallyEnabled(add))
        add.tap()
        XCTAssertTrue(app.buttons["visuals-reuse-at-time"].waitForExistence(timeout: 15))
        shot("Placed scene selected in Visuals")
        app.buttons["native-editor-visuals-done"].tap()
        let undo = app.buttons["native-editor-undo"]
        XCTAssertTrue(undo.waitForExistence(timeout: 5))
        undo.tap()
        visuals.tap()
        XCTAssertTrue(saved.waitForExistence(timeout: 10), "Undo returns the scene to Available")
    }

    private func launchEditorChat(overlaySets: Bool) -> XCUIApplication {
        let app = launchReadyVideoChat(overlaySets: overlaySets)
        app.buttons["workspace-mode-editor"].tap()
        let visuals = app.buttons["native-editor-tool-visuals"]
        XCTAssertTrue(visuals.waitForExistence(timeout: 30))
        visuals.tap()
        return app
    }

    private func assertEditorGenerateMediaKeepsItsPanelAndPlacesTheOverlay(overlaySets: Bool) {
        let app = launchEditorChat(overlaySets: overlaySets)
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let generate = app.buttons["native-editor-generate-media"]
        XCTAssertTrue(generate.waitForExistence(timeout: 10))
        XCTAssertTrue(eventuallyEnabled(generate))
        generate.tap()
        XCTAssertTrue(element(app, "native-editor-overlay-generator").waitForExistence(timeout: 10), "Generate media opens the in-editor panel")
        XCTAssertFalse(element(app, "overlay-ask-card").exists, "the editor never starts the chat flow")
        let choose = app.buttons["overlay-generation-mode-automatic"]
        XCTAssertTrue(choose.waitForExistence(timeout: 10))
        // KRI-1755: one tap is enough; a retry loop here hid taps the system segmented control lost on iOS 27.2.
        choose.tap()
        XCTAssertTrue(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "selected == true"), object: choose)],
                                     timeout: 10) == .completed, "one tap chooses Let Kria choose")
        let plan = app.buttons["overlay-generation-plan"]
        XCTAssertTrue(eventuallyEnabled(plan))
        plan.tap()
        let use = app.buttons["overlay-generation-use-DCC14763-5702-4AE3-8510-8C72845E6B15"]
        for _ in 0..<5 where !use.isHittable { app.scrollViews.firstMatch.swipeUp() }
        XCTAssertTrue(use.waitForExistence(timeout: 10))
        use.tap()
        XCTAssertTrue(app.buttons["native-editor-timeline-text-DCC14763-5702-4AE3-8510-8C72845E6B15"].waitForExistence(timeout: 10),
                      "Add to timeline places the overlay on the editor timeline")
        shot("ca8-editor-timeline")
    }

    private func eventuallyEnabled(_ element: XCUIElement) -> Bool {
        XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: element)], timeout: 10) == .completed
    }

    private func openAsk(_ app: XCUIApplication) {
        startChat(app)
        tapGenerateInTray(app)
        XCTAssertTrue(element(app, "overlay-ask-card").waitForExistence(timeout: 20), "the Generate tile asks in the chat")
        XCTAssertFalse(app.buttons["overlay-choice-decide"].exists, "the six-screen sheet is not opened")
    }

    private func field(_ app: XCUIApplication, _ index: Int) -> XCUIElement {
        let id = "overlay-compose-row-\(index)"
        return app.textFields[id].exists ? app.textFields[id] : app.textViews[id]
    }

    private func describeAndMake(_ app: XCUIApplication, _ prompts: [String]) {
        app.buttons["overlay-ask-describe"].tap()
        for (index, text) in prompts.enumerated() {
            if index > 0 { app.buttons["overlay-compose-add"].tap() }
            XCTAssertTrue(field(app, index).waitForExistence(timeout: 5))
            field(app, index).tap()
            field(app, index).typeText(text)
        }
        app.buttons["overlay-compose-make"].tap()
    }

    private static let threeOverlays = ["Mountain peak sticker", "Hand-drawn compass", "Rolled-up map"]

    func testTheWholeFlowFromAskThroughAFailedOverlayToReview() {
        let app = launch(fail: true)
        openAsk(app)
        app.buttons["overlay-ask-describe"].tap()
        for (index, text) in ["A sticker of a mountain peak", "A hand-drawn compass", "A rolled-up map"].enumerated() {
            if index > 0 { app.buttons["overlay-compose-add"].tap() }
            XCTAssertTrue(field(app, index).waitForExistence(timeout: 5))
            field(app, index).tap()
            field(app, index).typeText(text)
        }
        XCTAssertTrue(app.buttons["overlay-compose-make"].label.hasPrefix("Make 3 overlays"))
        XCTAssertTrue(app.buttons["overlay-compose-make"].label.contains("$0.12"), "three rows at the event's unit price")
        app.buttons["overlay-compose-make"].tap()
        XCTAssertTrue(app.staticTexts["Couldn’t make this one"].waitForExistence(timeout: 30))
        shot("ca8-partial-described")
        app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "overlay-retry-")).firstMatch.tap()
        XCTAssertTrue(app.staticTexts["Overlays ready"].waitForExistence(timeout: 30))
        app.buttons["overlay-review"].tap()
        XCTAssertTrue(app.staticTexts["Your 3 overlays"].waitForExistence(timeout: 20))
        shot("ca8-review-results")
    }

    func testTurkishCardsFitAndSayTheSameThings() {
        let app = launch(language: "tr")
        startChat(app, language: "tr")
        app.buttons["voiceover-script-record"].tap()
        XCTAssertTrue(app.buttons["voiceover-skip"].waitForExistence(timeout: 10))
        app.buttons["voiceover-skip"].tap()
        app.buttons["generate-image"].tap()
        XCTAssertTrue(app.buttons["overlay-ask-describe"].waitForExistence(timeout: 20))
        XCTAssertEqual(app.buttons["overlay-ask-describe"].label, localized("Describe them", "tr"))
        XCTAssertFalse(app.buttons["overlay-ask-decide"].exists)
        shot("ca8-turkish-ask")
        app.buttons["overlay-ask-describe"].tap()
        XCTAssertTrue(app.buttons["overlay-compose-make"].waitForExistence(timeout: 5))
        shot("ca8-turkish-compose")
    }

    func testReduceTransparencyDrawsSolidCardsAndSheet() {
        let app = launch(fail: true, reduceTransparency: true)
        openAsk(app)
        describeAndMake(app, Self.threeOverlays)
        XCTAssertTrue(app.staticTexts["Couldn’t make this one"].waitForExistence(timeout: 30))
        shot("ca8-reduce-transparency-card")
        app.buttons["overlay-review"].tap()
        XCTAssertTrue(app.buttons["generated-media-use"].waitForExistence(timeout: 20))
        shot("ca8-reduce-transparency-sheet")
    }

    func testTheGenerateTileAsksInTheChatAndTheCreatorCanDescribeTwoOverlays() {
        let app = launch()
        openAsk(app)
        XCTAssertFalse(app.buttons["overlay-ask-decide"].exists, "there is no video to plan from, so Kria is not offered")
        XCTAssertTrue(app.buttons["overlay-ask-describe"].exists)
        XCTAssertEqual(element(app, "chat-answering").exists, true, "the composer is ready for a typed answer")
        shot("ca8-ask")

        app.buttons["overlay-ask-describe"].tap()
        XCTAssertTrue(element(app, "overlay-compose-card").waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["overlay-ask-decide"].exists)
        XCTAssertFalse(app.buttons["overlay-compose-make"].isEnabled, "nothing to make until a row is described")
        shot("ca8-compose")

        let first = app.textFields["overlay-compose-row-0"].exists ? app.textFields["overlay-compose-row-0"] : app.textViews["overlay-compose-row-0"]
        first.tap()
        first.typeText("A sticker of a mountain peak")
        app.buttons["overlay-compose-add"].tap()
        let second = app.textFields["overlay-compose-row-1"].exists ? app.textFields["overlay-compose-row-1"] : app.textViews["overlay-compose-row-1"]
        XCTAssertTrue(second.waitForExistence(timeout: 5), "the added row appears")
        second.tap()
        second.typeText("A hand-drawn compass")
        XCTAssertTrue(app.buttons["overlay-compose-make"].label.hasPrefix("Make 2 overlays"), "the price follows the filled rows: \(app.buttons["overlay-compose-make"].label)")
        XCTAssertTrue(app.buttons["overlay-compose-make"].label.contains("$0.08"))
        shot("ca8-add-row")

        app.buttons["overlay-compose-make"].tap()
        XCTAssertTrue(element(app, "overlay-status-card").waitForExistence(timeout: 20))
        XCTAssertFalse(element(app, "overlay-compose-card").exists, "the answer is spent")
        XCTAssertTrue(app.buttons["overlay-review"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.staticTexts["Overlays ready"].waitForExistence(timeout: 20), "both images are made")
        XCTAssertEqual(app.buttons["overlay-review"].label, "Review images")
        shot("ca8-done")
    }

    func testAPartlyFailedSetKeepsTheReadyOnesRetriesOnlyTheFailedOneAndReviewOpensTheSheetAtResults() {
        let app = launch(fail: true)
        openAsk(app)
        describeAndMake(app, Self.threeOverlays)
        XCTAssertTrue(app.staticTexts["Couldn’t make this one"].waitForExistence(timeout: 30), "the third overlay failed")
        let retry = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "overlay-retry-")).firstMatch
        XCTAssertTrue(retry.exists, "a failed, retryable overlay offers Retry")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "Ready")).count, 2, "the others stay ready")
        XCTAssertEqual(app.buttons["overlay-review"].label, "Review 2 images")
        XCTAssertTrue(app.buttons["overlay-review"].isEnabled)
        for title in ["Mountain peak sticker [charged 1 of 1]", "Hand-drawn compass [charged 1 of 1]"] {
            XCTAssertTrue(app.staticTexts[title].exists, "\(title): a ready overlay was charged once")
        }
        shot("ca8-partial")

        retry.tap()
        XCTAssertTrue(app.staticTexts["Overlays ready"].waitForExistence(timeout: 30), "the retry made the third overlay")
        XCTAssertFalse(app.staticTexts["Couldn’t make this one"].exists)
        XCTAssertEqual(app.buttons["overlay-review"].label, "Review images")

        app.buttons["overlay-review"].tap()
        XCTAssertTrue(app.buttons["generated-media-use"].waitForExistence(timeout: 20), "the existing sheet opens at its results")
        XCTAssertTrue(app.staticTexts["Your 3 overlays"].waitForExistence(timeout: 20))
        XCTAssertFalse(app.buttons["overlay-choice-decide"].exists)
        let charged = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "[charged 1 of 1]"))
        XCTAssertEqual(charged.count, 2, "the two overlays that were never retried were charged once and asked for once")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "[charged 2 of 2]")).firstMatch.exists, "only the retried overlay was charged twice")
        shot("ca8-sheet")
    }

    func testRelaunchingMidGenerationMakesTheRestWithoutChargingAgain() {
        let persist = UUID().uuidString
        let app = launch(hold: true, persist: persist)
        openAsk(app)
        describeAndMake(app, Self.threeOverlays)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Rolled-up map [charged 1 of")).firstMatch.waitForExistence(timeout: 30),
                      "the third overlay is still being made, and its request is repeated without a second charge")
        XCTAssertEqual(app.buttons["overlay-review"].label, "Review 2 images")
        shot("ca8-progress")
        app.terminate()

        _ = launch(persist: persist, relaunching: app)
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 25))
        XCTAssertTrue(app.staticTexts["Overlays ready"].waitForExistence(timeout: 40), "the relaunch asked for the one still being made")
        shot("ca8-resume")
        app.buttons["overlay-review"].tap()
        XCTAssertTrue(app.buttons["generated-media-use"].waitForExistence(timeout: 20))
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "[charged 1 of")).count, 3, "every overlay was charged exactly once")
    }

    func testCancellingTheComposeCardLeavesNoCardAndAFlagOffServerKeepsTheOldSheet() {
        let app = launch()
        openAsk(app)
        app.buttons["overlay-ask-describe"].tap()
        XCTAssertTrue(app.buttons["overlay-compose-cancel"].waitForExistence(timeout: 5))
        app.buttons["overlay-compose-cancel"].tap()
        XCTAssertFalse(element(app, "overlay-compose-card").exists)
        XCTAssertFalse(element(app, "overlay-ask-card").exists, "Cancel closes the ask; nothing is made")
        XCTAssertFalse(element(app, "chat-answering").exists, "the composer is free again")
    }

    func testWithTheCapabilityOffAndNoVideoTheSheetOffersOnlyDescribing() {
        let app = launch(overlaySets: false)
        startChat(app)
        tapGenerateInTray(app)
        XCTAssertTrue(app.buttons["overlay-choice-describe"].waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "overlay-ask-card").exists)
        shot("kri1759-no-video-sheet")
        XCTAssertFalse(app.buttons["overlay-choice-decide"].exists, "there is no video to plan from, so Kria is not offered")
    }

    // MARK: KRI-1759: "Let Kria decide" is the editor's "Let Kria choose"

    private func openOverlaysFromTheTray(_ app: XCUIApplication) {
        let attach = app.buttons["chat-attach"]
        XCTAssertTrue(attach.waitForExistence(timeout: 10))
        attach.tap()
        let overlays = app.buttons["attach-overlays"]
        XCTAssertTrue(overlays.waitForExistence(timeout: 5))
        overlays.tap()
        let add = app.buttons["visuals-add-sources"]
        let generate = app.buttons["native-editor-generate-media"]
        XCTAssertTrue(XCTWaiter.wait(for: [XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in add.exists || generate.exists }, object: app
        )], timeout: 20) == .completed)
        if !generate.exists { add.tap() }
        XCTAssertTrue(generate.waitForExistence(timeout: 10))
        XCTAssertTrue(eventuallyEnabled(generate))
        generate.tap()
        if app.buttons["Picture"].waitForExistence(timeout: 2) { app.buttons["Picture"].tap() }
    }

    /// The editor's Generate media panel, on Let Kria choose, with the plan already there and nothing made yet.
    private func assertKriaChoosesInTheEditor(_ app: XCUIApplication, plan number: Int, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(element(app, "native-editor-overlay-generator").waitForExistence(timeout: 20),
                      "Let Kria decide opens the editor's Generate media panel", file: file, line: line)
        let message = app.staticTexts["overlay-generation-message"]
        XCTAssertTrue(message.waitForExistence(timeout: 20), "the plan arrives without tapping Generate preview", file: file, line: line)
        XCTAssertFalse(app.buttons["overlay-generation-plan"].exists, "Review has no duplicate generation action", file: file, line: line)
        XCTAssertEqual(message.label, "Synthetic automatic plan \(number) \(planNonce).", file: file, line: line)
        XCTAssertTrue(app.buttons["overlay-generation-make-all"].exists, "pictures wait for the creator's tap", file: file, line: line)
        XCTAssertFalse(app.buttons["overlay-generation-place-selected"].exists, "nothing has been made", file: file, line: line)
    }

    private func closeTheEditor(_ app: XCUIApplication) {
        app.buttons["native-editor-visuals-done"].tap()
        let back = app.buttons["native-editor-back"]
        XCTAssertTrue(back.waitForExistence(timeout: 5))
        back.tap()
        XCTAssertTrue(app.buttons["chat-attach"].waitForExistence(timeout: 10))
    }

    func testLetKriaDecideInTheSheetOpensTheEditorsLetKriaChooseWithAPlan() {
        let app = launchReadyVideoChat(overlaySets: false, plansPicture: true, published: true)
        openOverlaysFromTheTray(app)
        XCTAssertTrue(app.buttons["overlay-choice-describe"].waitForExistence(timeout: 10))
        let decide = app.buttons["overlay-choice-decide"]
        XCTAssertTrue(decide.waitForExistence(timeout: 30), "a video this iPhone can plan from offers Let Kria decide")
        shot("kri1759-video-sheet")
        decide.tap()
        shot("kri1759-after-let-kria-decide")
        XCTAssertFalse(app.textViews["overlay-prompt-1"].exists || app.textFields["overlay-prompt-1"].exists,
                       "no fixed prompts: nothing about them came from the video")
        assertKriaChoosesInTheEditor(app, plan: 1)
        shot("kri1759-editor-let-kria-choose")

        // Asked again over the same edit: the plan already there is shown, and is not paid for twice.
        closeTheEditor(app)
        openOverlaysFromTheTray(app)
        XCTAssertTrue(decide.waitForExistence(timeout: 30))
        decide.tap()
        assertKriaChoosesInTheEditor(app, plan: 1)
    }

    func testLetKriaDecideInTheChatCardOpensTheEditorsLetKriaChoose() {
        let app = launchReadyVideoChat(overlaySets: true, plansPicture: true, published: true)
        openOverlaysFromTheTray(app)
        XCTAssertTrue(element(app, "overlay-ask-card").waitForExistence(timeout: 20))
        let decide = app.buttons["overlay-ask-decide"]
        XCTAssertTrue(decide.waitForExistence(timeout: 30))
        shot("kri1759-chat-card")
        decide.tap()
        assertKriaChoosesInTheEditor(app, plan: 1)
        closeTheEditor(app)
        XCTAssertFalse(element(app, "overlay-ask-card").exists, "the ask is answered")
        XCTAssertFalse(element(app, "overlay-status-card").exists, "the chat makes no pictures of its own")
    }

    func testLetKriaDecideFromTheEditorsOwnChatSheetClosesItOntoTheEditor() throws {
        let app = launchReadyVideoChat(overlaySets: true, plansPicture: true, published: true)
        openOverlaysFromTheTray(app)
        XCTAssertTrue(element(app, "overlay-ask-card").waitForExistence(timeout: 20))
        app.buttons["workspace-mode-editor"].tap()
        let chat = app.buttons["native-editor-conversation"]
        XCTAssertTrue(chat.waitForExistence(timeout: 30))
        chat.tap()
        XCTAssertTrue(element(app, "native-editor-project-conversation").waitForExistence(timeout: 10))
        // The chat under the editor draws the same card and link, so take the ones the creator can touch.
        // The half-height sheet opens at the newest message: "View question" scrolls it to the card.
        try XCTUnwrap(hittable(app, "View question")).tap()
        try XCTUnwrap(hittable(app, "overlay-ask-decide")).tap()
        assertKriaChoosesInTheEditor(app, plan: 1)
    }

    func testTheResultsSheetAlsoSendsLetKriaDecideToTheEditor() {
        let app = launchReadyVideoChat(overlaySets: true, plansPicture: true, published: true)
        openOverlaysFromTheTray(app)
        let describe = app.buttons["overlay-ask-describe"]
        XCTAssertTrue(describe.waitForExistence(timeout: 20))
        describe.tap()
        XCTAssertTrue(field(app, 0).waitForExistence(timeout: 5))
        field(app, 0).tap()
        field(app, 0).typeText("A hand-drawn compass")
        app.buttons["overlay-compose-make"].tap()
        XCTAssertTrue(app.staticTexts["Overlays ready"].waitForExistence(timeout: 30))
        app.buttons["overlay-review"].tap()
        let library = app.buttons["native-editor-visuals-done"]
        XCTAssertTrue(library.waitForExistence(timeout: 20), "Review opens the editor’s shared Visuals library")
        let place = app.buttons["visuals-place"]
        XCTAssertTrue(place.waitForExistence(timeout: 10))
        XCTAssertEqual(place.label, "Place 1 in video", "the reviewed picture is selected without placing it")
        shot("kri1759-reviewed-visual")
        if app.buttons["visuals-add-sources"].exists { app.buttons["visuals-add-sources"].tap() }
        let generate = app.buttons["native-editor-generate-media"]
        XCTAssertTrue(generate.waitForExistence(timeout: 10))
        generate.tap()
        let choose = app.buttons["overlay-generation-mode-automatic"]
        XCTAssertTrue(choose.waitForExistence(timeout: 10))
        choose.tap()
        let preview = app.buttons["overlay-generation-plan"]
        XCTAssertTrue(eventuallyEnabled(preview))
        preview.tap()
        assertKriaChoosesInTheEditor(app, plan: 1)
    }

    func testWithTheCapabilityOnTheEditorGenerateMediaStillOpensItsPanelAndAddsToTheTimeline() {
        assertEditorGenerateMediaKeepsItsPanelAndPlacesTheOverlay(overlaySets: true)
    }

    func testWithTheCapabilityOffTheEditorGenerateMediaOpensItsPanelAndAddsToTheTimeline() {
        assertEditorGenerateMediaKeepsItsPanelAndPlacesTheOverlay(overlaySets: false)
    }
}
