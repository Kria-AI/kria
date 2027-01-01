import XCTest

/// A picture change asked for in chat, against the offline server (`VisualAskUITestFixture`). The P numbers are those of
/// "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor
final class VisualAskUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func localized(_ key: String, _ language: String?) -> String {
        guard let language, let path = Bundle(for: Self.self).path(forResource: language, ofType: "lproj"),
              let bundle = Bundle(path: path) else { return key }
        return bundle.localizedString(forKey: key, value: key, table: nil)
    }

    private func wait(for element: XCUIElement, _ format: String, _ argument: String? = nil) {
        let predicate = argument.map { NSPredicate(format: format, $0) } ?? NSPredicate(format: format)
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: 30), .completed, "\(element) \(format)")
    }

    private func shot(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// A new montage chat whose video the offline server finishes; the card for her request follows.
    private func openCard(_ environment: [String: String] = [:], language: String? = nil, largestText: Bool = false,
                          first: String = "visual-ask-make") -> (XCUIApplication, XCUIElement) {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        if let language { app.launchArguments += ["-AppleLanguages", "(\(language))", "-AppleLocale", "\(language)_\(language.uppercased())"] }
        if largestText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_VISUAL_ASK": "1"].merging(environment) { $1 }
        app.launch()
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
        let make = app.buttons[first]
        XCTAssertTrue(make.waitForExistence(timeout: 40), "the card follows the finished video")
        reveal(make, in: app)
        return (app, make)
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        XCTAssertTrue(element.isHittable, "\(element) can be reached")
    }

    /// Kria's idea is sent away, comes back, becomes a clip, and the creator's own shot is one tap away.
    func testP2P7HerWordsTheClipAndTakingItOut() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK": "0", "KRIA_CHAT_VISUAL_IDEAS": "1"], first: "visual-idea-make")
        let title = element(app, "visual-idea-title")
        XCTAssertEqual(title.label, "The street in watercolour")
        XCTAssertFalse(make.label.contains("$"), "no price on the screen")
        XCTAssertTrue(app.staticTexts["Preview"].waitForExistence(timeout: 20), "the drawn picture takes the place of her shot")
        shot(app, "visual-idea-chat")
        app.buttons["visual-idea-dismiss"].tap()
        wait(for: title, "label == %@", "Petals over the roofs")
        app.buttons["visual-idea-undo"].tap()
        wait(for: title, "label == %@", "The street in watercolour")
        let more = app.buttons["visual-ideas-more"]
        reveal(more, in: app)
        more.tap()
        XCTAssertTrue(app.buttons["visual-idea-row"].firstMatch.waitForExistence(timeout: 5))
        shot(app, "visual-ideas-more")
        for _ in 0..<6 where !make.isHittable { app.swipeDown() }
        make.doubleTap()
        let state = element(app, "visual-ask-state")
        wait(for: state, "label CONTAINS %@", "Making")
        shot(app, "visual-ask-making")
        wait(for: state, "label CONTAINS %@", "Added")
        XCTAssertFalse(app.buttons["visual-idea-make"].exists, "one card at a time")
        XCTAssertFalse(app.buttons["visual-idea-row"].exists, "the other ideas step back")
        XCTAssertTrue(app.buttons["visual-ask-change"].exists)
        shot(app, "visual-ask-added")
        let remove = app.buttons["visual-ask-remove"]
        reveal(remove, in: app)
        remove.tap()
        wait(for: state, "label CONTAINS %@", "Your original is back")
        shot(app, "visual-ask-original-back")
        app.buttons["visual-ask-place"].tap()
        wait(for: state, "label CONTAINS %@", "Added")
    }

    /// An animation on top (docs/pipelines/visual-graphics.md): it starts by itself, names no price, and can be tried again,
    /// taken out and put back.
    func testG6G11AnAnimationMakesItselfAndCanBeTakenOut() {
        let (app, again) = openCard(["KRIA_CHAT_VISUAL_ASK_GRAPHIC": "1", "KRIA_CHAT_VISUAL_IDEAS": "none"])
        let state = element(app, "visual-ask-state"), card = element(app, "visual-ask-card")
        XCTAssertTrue(card.staticTexts["A hand drawn sun in the corner"].exists)
        XCTAssertEqual(again.label, "Try again")
        XCTAssertFalse(card.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "$")).firstMatch.exists)
        shot(app, "visual-graphic-failed")
        again.tap()
        wait(for: state, "label CONTAINS %@", "Making your animation")
        shot(app, "visual-graphic-making")
        wait(for: state, "label CONTAINS %@", "Added at 0:02")
        let remove = app.buttons["visual-ask-remove"]
        reveal(remove, in: app)
        XCTAssertEqual(remove.label, "Take it out")
        shot(app, "visual-graphic-added")
        remove.tap()
        wait(for: state, "label CONTAINS %@", "not in your video now")
        let place = app.buttons["visual-ask-place"]
        XCTAssertEqual(place.label, "Add to video")
        place.tap()
        wait(for: state, "label CONTAINS %@", "Added at 0:02")
    }

    /// Her own words: the terms change once, and the clip comes out badly twice, so it waits for her.
    func testP3AChangedPriceWaitsForANewTap() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_PRICE": "1", "KRIA_CHAT_VISUAL_ASK_BAD": "1", "KRIA_CHAT_VISUAL_IDEAS": "none"])
        XCTAssertTrue(element(app, "visual-ask-card").staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Make it snow")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts["Shot 2 · 0:02 to 0:05"].exists)
        // Kria found no good idea for this video: the chat says nothing of it.
        XCTAssertFalse(element(app, "visual-idea-title").exists)
        XCTAssertFalse(element(app, "visual-ideas-problem").exists)
        // The change next to her own shot, and the handle between them.
        let compare = element(app, "visual-compare")
        wait(for: compare, "value CONTAINS %@", "50")
        shot(app, "visual-ask-offer")
        compare.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            .press(forDuration: 0.1, thenDragTo: compare.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)))
        XCTAssertFalse((compare.value as? String ?? "").contains("50"), "the handle moved")
        shot(app, "visual-ask-offer-dragged")
        XCTAssertFalse(app.buttons["drawer-new-chat"].isHittable, "the drag did not open the projects")
        // Beside the handle the picture scrolls the chat like everything else.
        let top = compare.frame.minY
        compare.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.4))
            .press(forDuration: 0.05, thenDragTo: compare.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.9)))
        XCTAssertGreaterThan(compare.frame.minY, top + 40, "the chat scrolled")
        // Back to the end, or the button is behind the message box.
        app.swipeUp()
        reveal(make, in: app)
        make.tap()
        XCTAssertTrue(element(app, "visual-ask-problem").waitForExistence(timeout: 10))
        wait(for: make, "enabled == true")
        reveal(make, in: app)
        make.tap()
        let use = app.buttons["visual-ask-place"]
        XCTAssertTrue(use.waitForExistence(timeout: 30))
        XCTAssertEqual(use.label, "Use anyway")
        XCTAssertTrue(app.buttons["visual-ask-play"].exists)
        shot(app, "visual-ask-not-good")
        reveal(use, in: app)
        use.tap()
        wait(for: element(app, "visual-ask-state"), "label CONTAINS %@", "Added")
    }

    /// One tap for every shot, a shot that failed made by a second tap, and one tap for all of her originals.
    func testK1K4K6OneLookForTheWholeVideo() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK": "0", "KRIA_CHAT_VISUAL_IDEAS": "none", "KRIA_CHAT_VISUAL_LOOK": "1"], first: "visual-look-make")
        XCTAssertEqual(make.label, "Make all 5 clips")
        XCTAssertEqual(element(app, "visual-look-title").label, "Late summer film")
        XCTAssertFalse(element(app, "visual-look-card").staticTexts.containing(NSPredicate(format: "label CONTAINS '$'")).firstMatch.exists, "no price on the screen")
        let state = element(app, "visual-look-state")
        XCTAssertEqual(state.label, "All 5 shots. Your cuts, titles and music stay the same.")
        // The offline previews are there at the second read.
        sleep(5)
        shot(app, "visual-look-offer")
        make.doubleTap()
        wait(for: state, "label CONTAINS %@", "of 5 shots done")
        shot(app, "visual-look-making")
        wait(for: state, "label CONTAINS %@", "4 of 5 shots have this look")
        XCTAssertEqual(make.label, "Make the missing clips")
        reveal(make, in: app)
        shot(app, "visual-look-one-missing")
        make.tap()
        wait(for: state, "label CONTAINS %@", "All shots have this look")
        XCTAssertFalse(make.exists)
        let remove = app.buttons["visual-look-remove"]
        reveal(remove, in: app)
        shot(app, "visual-look-added")
        remove.tap()
        wait(for: state, "label CONTAINS %@", "Your originals are back")
        shot(app, "visual-look-originals-back")
        app.buttons["visual-look-place"].tap()
        wait(for: state, "label CONTAINS %@", "All shots have this look")
    }

    func testK7TheLargestGermanTextKeepsTheLookOnTheScreen() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK": "0", "KRIA_CHAT_VISUAL_IDEAS": "none", "KRIA_CHAT_VISUAL_LOOK": "1", "KRIA_CHAT_VISUAL_LOOK_TITLE": "Filmlook aus dem Spätsommer"],
                                   language: "de", largestText: true, first: "visual-look-make")
        XCTAssertTrue(app.frame.contains(make.frame), "the button is not cut off")
        sleep(5)
        shot(app, "visual-look-offer-de-largest")
        // The pictures are just above: one drag without a throw.
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.33))
            .press(forDuration: 0.1, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.72)), withVelocity: .slow, thenHoldForDuration: 0.3)
        shot(app, "visual-look-pictures-de-largest")
        reveal(make, in: app)
        make.tap()
        let remove = app.buttons["visual-look-remove"]
        XCTAssertTrue(remove.waitForExistence(timeout: 30))
        reveal(remove, in: app)
        XCTAssertTrue(app.frame.contains(remove.frame), "\(remove) is not cut off")
        shot(app, "visual-look-added-de-largest")
    }

    func testP10TheLargestGermanTextKeepsEveryActionOnTheCard() {
        let (app, make) = openCard(["KRIA_CHAT_VISUAL_ASK_REQUEST": "Lass es in dieser Aufnahme schneien und mach das Licht der Straßenlaternen wärmer",
                                    "KRIA_CHAT_VISUAL_IDEAS": "none"],
                                   language: "de", largestText: true)
        wait(for: element(app, "visual-compare"), "value CONTAINS %@", "50")
        shot(app, "visual-ask-offer-de-largest")
        make.tap()
        let remove = app.buttons["visual-ask-remove"]
        XCTAssertTrue(remove.waitForExistence(timeout: 30))
        for button in [app.buttons["visual-ask-change"], remove] {
            reveal(button, in: app)
            XCTAssertTrue(app.frame.contains(button.frame), "\(button) is not cut off")
        }
        shot(app, "visual-ask-added-de-largest")
    }
}
