import XCTest

/// KRI-1660: the chat asks which intro look a video opens with, before it is made (Talking, and a montage).
///
/// The fixture server (`DesignPickerUITestFixture`, pointed at `Tests/Fixtures/KRI1660IntroLook.json`, or
/// `KRI1660IntroLookMontage.json` for a montage, whose tiles sit over her first clip) answers with
/// the server's own question, generated from the real collector and preview compile and drift-checked by
/// `tests/kria/test_kri1660_intro_look_ask.py`. The question is a version 2 `choice_question` of kind `intro_look`,
/// drawn by the design picker's strip, where a tile is the answer.
///
/// Failure modes pinned here: a look or "Just the title" is drawn as a text block, or not over her clip; the still
/// cuts the title at its top edge; "Just the title" sits off the card behind a scroll; a look starts chosen for her,
/// or a "Use" or "Type my own" button asks for a second tap; an option is marked recommended, or a "Let Kria decide"
/// button appears with nothing to decide; the tap sends no structured answer, or the wrong key; the receipt does not
/// show the look she chose; the draft is not offered after her answer; a tile reads drawn but has no tap point.
@MainActor
final class IntroLookAskUITests: XCTestCase {
    private static let fixtures = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Fixtures")
    private static let fixture = fixtures.appendingPathComponent("KRI1660IntroLook.json")
    /// The same card for a montage (KRI-1660 all products): its tiles sit over her first clip.
    private static let montageFixture = fixtures.appendingPathComponent("KRI1660IntroLookMontage.json")
    private static let landscapeFixture = fixtures.appendingPathComponent("KRI1660IntroLookLandscapeMontage.json")

    private static func options(_ fixture: URL) -> [(key: String, label: String)] {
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

    /// Whether the row just inside the still's top edge is the clip under it, across the middle of the still: a title
    /// the still cuts crosses that row. The still sits 6pt inside the tile (`DesignStripLayout.wrap`).
    private func topEdgeIsClear(_ tile: XCUIElement, landscape: Bool) -> Bool {
        guard let image = tile.screenshot().image.cgImage, tile.frame.width > 0 else { return false }
        let width = image.width, height = image.height
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        guard let context = CGContext(data: &pixels, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                      space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        let scale = CGFloat(width) / tile.frame.width, wrap: CGFloat = 6, still = tile.frame.width - 2 * wrap
        func rgb(_ x: CGFloat, _ y: CGFloat) -> [Int] {
            let col = min(max(Int(x * scale), 0), width - 1)
            let row = min(max(Int(y * scale), 0), height - 1)
            let i = (row * width + col) * 4
            return (0..<3).map { Int(pixels[i + $0]) }
        }
        let sampleY = landscape ? still * 9 / 16 * 0.9 : still * 0.9
        let clip = rgb(wrap + still / 2, wrap + sampleY)
        return stride(from: wrap + still * 0.2, through: wrap + still * 0.8, by: 1 / scale).allSatisfy { x in
            zip(rgb(x, wrap + 1.5), clip).allSatisfy { abs($0 - $1) <= 40 }
        }
    }

    private func launch(_ fixture: URL) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "KRIA_EDITOR_FIXTURE": "1",
            "KRIA_CHAT_DESIGN_PICKER": "1", "KRIA_CHAT_DESIGN_PICKER_FIXTURE": fixture.path, "UI_TEST_REDUCE_MOTION": "1",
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
        app.chooseFormat(fixture == Self.landscapeFixture ? "montage" : "talking_to_camera")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        return app
    }

    /// Every look and "Just the title" drawn whole over her clip, all in the card, none chosen or recommended; one tap
    /// sends that option and its receipt.
    private func pickAndCheck(_ index: Int, shot: String, fixture: URL = IntroLookAskUITests.fixture) {
        let options = Self.options(fixture)
        XCTAssertEqual(options.count, 4, "three looks and Just the title")
        XCTAssertEqual(options.last?.key, "plain")
        let app = launch(fixture)
        // The strip is this card's only child, so the card and the strip are one element, "choice-card".
        let card = element(app, "choice-card")
        XCTAssertTrue(card.waitForExistence(timeout: 20), "the looks show as a card")
        for option in options {
            let tile = app.buttons["choice-option-\(option.key)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 5), "\(option.key) is offered")
            XCTAssertTrue(waitFor(tile, "value == %@", "Preview drawn over your clip", timeout: 20),
                          "\(option.key) is drawn over her clip; reads \(tile.value ?? "nil")")
            XCTAssertFalse(tile.label.hasSuffix("recommended"), "\(option.key) is not recommended")
            XCTAssertFalse(tile.isSelected, "\(option.key) is not chosen for her")
            XCTAssertGreaterThanOrEqual(tile.frame.minX, card.frame.minX - 0.5, "\(option.key) starts inside the card")
            XCTAssertLessThanOrEqual(tile.frame.maxX, card.frame.maxX + 0.5, "\(option.key) ends inside the card, no scroll")
            XCTAssertTrue(tile.isHittable, "\(option.key) can be tapped")
            XCTAssertTrue(topEdgeIsClear(tile, landscape: fixture == Self.landscapeFixture), "\(option.key)'s title is whole under the still's top edge")
        }
        XCTAssertFalse(app.buttons["choice-use-style"].exists, "a tile is the answer, with nothing to confirm")
        XCTAssertFalse(app.buttons["answer-type-my-own"].exists, "the looks are the whole choice")
        XCTAssertFalse(app.buttons["answer-let-kria-decide"].exists, "nothing is left for Kria to decide")
        XCTAssertFalse(app.buttons["Create this video"].exists, "the draft waits for her answer")
        attach(app, "Intro looks: four tiles over her clip")

        let chosen = options[index]
        app.buttons["choice-option-\(chosen.key)"].tap()
        let echo = app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@",
                                                          "design[\(chosen.key)] question[intro-look-q-fixture]")).firstMatch
        XCTAssertTrue(echo.waitForExistence(timeout: 15), "one tap sends the structured answer for \(chosen.key)")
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

    func testALandscapeMontageLookIsDrawnOverHerClipAndSendsItsKey() {
        pickAndCheck(1, shot: "Landscape intro look chosen", fixture: Self.landscapeFixture)
    }

    func testAMontageLookIsDrawnOverHerClipAndSendsItsKey() {
        pickAndCheck(2, shot: "Intro looks: a montage look chosen", fixture: Self.montageFixture)
    }

    /// A tile can be tapped from the moment its preview is drawn. When the preview arrived as a new accessibility child,
    /// SwiftUI swapped the tile's accessibility node and hit tests kept finding the old one, so `isHittable` was false
    /// (activation point -1,-1) for about a second on a Mac and for 8 s or more on CI's slower Macs, while the tile looked
    /// and worked normally under a finger. The other tests here wait a second per tile before asking, so on a fast Mac
    /// they miss that window; this one asks on every pass, without waiting.
    func testEveryTileCanBeTappedTheMomentItsPreviewIsDrawn() {
        let keys = Self.options(Self.montageFixture).map(\.key)
        let app = launch(Self.montageFixture)
        XCTAssertTrue(element(app, "choice-card").waitForExistence(timeout: 20), "the looks show as a card")
        var checks: [String: Int] = [:]
        let deadline = Date().addingTimeInterval(30)
        while keys.contains(where: { checks[$0, default: 0] < 3 }), Date() < deadline {
            for key in keys {
                let tile = app.buttons["choice-option-\(key)"]
                guard tile.exists, tile.value as? String == "Preview drawn over your clip" else { continue }
                checks[key, default: 0] += 1
                XCTAssertTrue(tile.isHittable, "\(key) can be tapped once its preview is drawn (check \(checks[key, default: 0]))")
            }
        }
        XCTAssertTrue(keys.allSatisfy { checks[$0, default: 0] >= 3 }, "every preview was drawn and checked three times: \(checks)")
        app.terminate()
    }
}
