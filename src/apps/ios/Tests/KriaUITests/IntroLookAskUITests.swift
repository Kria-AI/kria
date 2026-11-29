import XCTest

/// KRI-1660: the chat asks which intro look a Talking video opens with, before it is made.
///
/// The fixture server (`DesignPickerUITestFixture`, pointed at `Tests/Fixtures/KRI1660IntroLook.json`) answers with
/// the server's own question, generated from the real collector and preview compile and drift-checked by
/// `tests/kria/test_kri1660_intro_look_ask.py`. No production code is new on the phone: the question is a version 2
/// `choice_question`, drawn by the design picker's strip.
///
/// Failure modes pinned here: a look or "Just the title" is drawn as a text block, or not over her clip; an option is
/// marked recommended, or a "Let Kria decide" button appears with nothing to decide; the tap sends no structured
/// answer, or the wrong key; the receipt does not show the look she chose; the draft is not offered after her answer.
@MainActor
final class IntroLookAskUITests: XCTestCase {
    private static let fixture = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Fixtures/KRI1660IntroLook.json")

    private static var options: [(key: String, label: String)] {
        let data = (try? Data(contentsOf: fixture)) ?? Data()
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        let question = object?["question"] as? [String: Any]
        return (question?["options"] as? [[String: Any]] ?? []).compactMap { option in
            guard let key = option["key"] as? String, let label = option["label"] as? String else { return nil }
            return (key, label)
        }
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    private func waitFor(_ element: XCUIElement, _ format: String, _ args: CVarArg..., timeout: TimeInterval = 15) -> Bool {
        let expectation = XCTNSPredicateExpectation(predicate: NSPredicate(format: format, argumentArray: args), object: element)
        return XCTWaiter.wait(for: [expectation], timeout: timeout) == .completed
    }

    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_EDITOR_FIXTURE": "1",
            "KRIA_CHAT_DESIGN_PICKER": "1", "KRIA_CHAT_DESIGN_PICKER_FIXTURE": Self.fixture.path, "UI_TEST_REDUCE_MOTION": "1",
        ]
        app.launch()
        let openProjects = app.buttons["Open projects"]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        XCTAssertTrue(waitFor(newChat, "enabled == true", timeout: 20))
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20))
        app.chooseFormat("talking_to_camera")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        return app
    }

    /// Every look and "Just the title" drawn over her clip, none recommended; a tap sends that option and its receipt.
    private func pickAndCheck(_ index: Int, shot: String) {
        let options = Self.options
        XCTAssertEqual(options.count, 4, "three looks and Just the title")
        XCTAssertEqual(options.last?.key, "plain")
        let app = launch()
        XCTAssertTrue(element(app, "design-preview-strip").waitForExistence(timeout: 20), "the looks show as stills")
        for option in options {
            let tile = app.buttons["choice-option-\(option.key)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 5), "\(option.key) is offered")
            XCTAssertTrue(waitFor(tile, "value == %@", "Preview drawn over your clip", timeout: 20),
                          "\(option.key) is drawn over her clip; reads \(tile.value ?? "nil")")
            XCTAssertFalse(tile.label.hasSuffix("recommended"), "\(option.key) is not recommended")
        }
        XCTAssertFalse(app.buttons["answer-let-kria-decide"].exists, "nothing is left for Kria to decide")
        XCTAssertFalse(app.buttons["Create this video"].exists, "the draft waits for her answer")
        attach(app, "Intro looks: four tiles over her clip")

        let chosen = options[index]
        app.buttons["choice-option-\(chosen.key)"].tap()
        let use = app.buttons["choice-use-style"]
        XCTAssertEqual(use.label, "Use \(chosen.label)")
        use.tap()
        let echo = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@",
                                                          "design[\(chosen.key)] question[intro-look-q-fixture]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 15), "the tap sends the structured answer for \(chosen.key)")
        let receipt = element(app, "choice-card-answered")
        XCTAssertTrue(receipt.waitForExistence(timeout: 5), "the card closes on her choice")
        XCTAssertEqual(receipt.label, "You chose: \(chosen.label)")
        XCTAssertTrue(waitFor(receipt, "value == %@", "Preview drawn over your clip"), "the receipt shows the look she chose")
        XCTAssertTrue(app.buttons["Create this video"].waitForExistence(timeout: 15), "her draft is offered")
        attach(app, shot)
        app.terminate()
    }

    func testJustTheTitleSendsPlainAndItsReceiptShowsThePlainTitle() {
        pickAndCheck(3, shot: "Intro looks: Just the title chosen")
    }

    func testALookSendsItsKeyAndTheReceiptShowsIt() {
        pickAndCheck(1, shot: "Intro looks: a look chosen")
    }
}
