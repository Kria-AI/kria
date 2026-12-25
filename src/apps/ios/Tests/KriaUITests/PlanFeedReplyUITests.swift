import UIKit
import XCTest

/// KRI-1845: in a Turkish Talking chat the last line of the draft reply, "Ayrıntılar · N", was drawn half cut off once
/// the live plan ("Planın hazır") stood under it (TestFlight 2236, twice on 2026-12-16).
///
/// The plan feed paints a wash behind itself that starts above the feed. Rows of the chat are 20 pt apart; a wash that
/// reaches further than that is painted over the end of the row above, because later rows are drawn on top.
///
/// Failure modes pinned here:
/// - the bottom of the line above the feed is painted over (what the creator saw), at the normal and at a large text size;
/// - the same with Reduce Transparency on, where the wash is a plain solid one;
/// - the line is all there but washed out by the glow;
/// - the line opens, and now the last line of the details is the one that is painted over.
/// The line is compared with itself: closed, it stands right above the plan; opened, its details stand between it and
/// the plan, so nothing can cover it. The test reads the pixels of the words, not frames: the row's frame was right all
/// along.
@MainActor
final class PlanFeedReplyUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    func testTheLastLineOfTheReplyStaysWholeAboveThePlan() throws {
        try checkTheDetailsLine()
    }

    func testTheLastLineOfTheReplyStaysWholeAboveThePlanAtALargeTextSize() throws {
        try checkTheDetailsLine(textSize: "UICTContentSizeCategoryAccessibilityL")
    }

    func testTheLastLineOfTheReplyStaysWholeAboveThePlanWithReduceTransparency() throws {
        try checkTheDetailsLine(reduceTransparency: true)
    }

    private func checkTheDetailsLine(textSize: String? = nil, reduceTransparency: Bool = false) throws {
        let app = launch(textSize: textSize, reduceTransparency: reduceTransparency)
        defer { app.terminate() }
        let create = app.buttons[turkish("Create this video")]
        XCTAssertTrue(create.waitForExistence(timeout: 20), "the draft's create card lands\n\(app.debugDescription)")
        bringIntoView(create, in: app)
        create.tap()

        // The card stands in for the draft's reply until it is approved; then the reply is back, above the live plan.
        let feed = app.otherElements["plan-feed"]
        XCTAssertTrue(feed.waitForExistence(timeout: 30), "the plan replaces the approval card")
        let line = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "reply-details-toggle-")).firstMatch
        XCTAssertTrue(line.waitForExistence(timeout: 5), "the draft reply is a collapsed one\n\(app.debugDescription)")
        XCTAssertEqual(line.label, "Ayrıntılar · 2")
        XCTAssertEqual(line.value as? String, turkish("Collapsed"))
        bringIntoView(line, in: app)
        let closed = try picture(of: line, in: app, moment: "closed, right above the plan")
        // The fault needs the plan right under the line: anything between them would hide it from this test.
        XCTAssertLessThan(feed.frame.minY - line.frame.maxY, 24, "the plan stands right under the line")

        line.tap()
        let opened = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", turkish("Expanded")), object: line)
        XCTAssertEqual(XCTWaiter.wait(for: [opened], timeout: 5), .completed, "a tap opens the details")
        let lastDetail = app.descendants(matching: .any)["reply-detail-note"].firstMatch
        XCTAssertTrue(lastDetail.waitForExistence(timeout: 5))
        bringIntoView(line, in: app)
        let open = try picture(of: line, in: app, moment: "opened, its details above the plan")
        bringIntoView(lastDetail, in: app)
        XCTAssertLessThan(feed.frame.minY - lastDetail.frame.maxY, 24, "the plan stands right under the last detail")
        let detail = try picture(of: lastDetail, in: app, moment: "the last detail, right above the plan")

        // The arrow beside the words turns when the line opens, so only the words are compared.
        let whole = try XCTUnwrap(open.words(), "the words are drawn while the line is open")
        let words = try XCTUnwrap(open.words(to: whole.right - 13))
        XCTAssertGreaterThan(words.bottom - words.top, 8, "the reference shows whole words: \(words)")
        let covered = closed.words(to: whole.right - 13) ?? Words(), drawn = detail.words() ?? Words()
        print("KRI-1845 \(name)\n  closed \(covered)\n  opened \(words)\n  last detail \(drawn) in \(detail.height) pt")

        continueAfterFailure = true
        XCTAssertEqual(covered.top, words.top, accuracy: 1, "the top of the words is covered")
        XCTAssertEqual(covered.bottom, words.bottom, accuracy: 1, "the bottom of the words is covered by the plan")
        XCTAssertEqual(covered.ink, words.ink, accuracy: words.ink * 0.15, "part of the words is covered or washed out")
        XCTAssertGreaterThan(drawn.bottom, detail.height - 8, "the last detail is covered by the plan")
    }

    // MARK: - Steps

    private func launch(textSize: String?, reduceTransparency: Bool) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-AppleLanguages", "(tr)", "-AppleLocale", "tr_TR"]
        if let textSize { app.launchArguments += ["-UIPreferredContentSizeCategoryName", textSize] }
        app.launchEnvironment = [
            "KRIA_CHAT_CREATION_FLOW": "v2",
            "KRIA_CHAT_FIXTURE_MEDIA": "1",
            "KRIA_CHAT_PLAN_BLOCKS": "1",
            "KRIA_CHAT_DRAFT_DETAILS": "1",
            "UI_TEST_REDUCE_MOTION": "1",
        ]
        if reduceTransparency { app.launchEnvironment["UI_TEST_REDUCE_TRANSPARENCY"] = "1" }
        app.launch()
        let projects = app.buttons[turkish("Open projects")]
        XCTAssertTrue(projects.waitForExistence(timeout: 20))
        projects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 10), .completed)
        app.chooseFormat("montage")
        let send = app.buttons[turkish("Send clips")]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        return app
    }

    /// The app's own Turkish words for a catalog key.
    private func turkish(_ key: String) -> String {
        let catalog = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Kria/Resources/Localizable.xcstrings")
        let strings = (try? JSONSerialization.jsonObject(with: Data(contentsOf: catalog)) as? [String: Any])?["strings"] as? [String: Any]
        let unit = ((strings?[key] as? [String: Any])?["localizations"] as? [String: Any])?["tr"] as? [String: Any]
        return (unit?["stringUnit"] as? [String: Any])?["value"] as? String ?? key
    }

    /// Scrolls until the whole element is clear of the header, the composer and the soft edges beside them.
    private func bringIntoView(_ target: XCUIElement, in app: XCUIApplication) {
        let conversation = app.descendants(matching: .any)[turkish("Conversation history")].firstMatch
        let header = app.buttons["workspace-menu-toggle"], composer = app.buttons["chat-send-message"]
        func offset() -> CGFloat {
            let top = header.frame.maxY + 60, bottom = composer.frame.minY - 40
            if target.frame.minY < top { return target.frame.minY - top }
            return max(0, target.frame.maxY - bottom)
        }
        for _ in 0..<12 {
            let distance = offset()
            if distance == 0 { break }
            // A held drag moves by a known distance: a flick can throw a short line past the other end.
            let start = conversation.coordinate(withNormalizedOffset: CGVector(dx: 0.97, dy: 0.5))
            let travel = max(-220, min(220, distance + (distance > 0 ? 20 : -20)))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -travel)), withVelocity: .slow, thenHoldForDuration: 0.2)
        }
        XCTAssertEqual(offset(), 0, "\(target) must be on screen, clear of the header and the composer")
    }

    // MARK: - Reading the words

    private func picture(of element: XCUIElement, in app: XCUIApplication, moment: String) throws -> Picture {
        // The frame and the picture are two reads: take them again until the line held still between them.
        for _ in 0..<10 {
            let frame = element.frame
            let shot = app.screenshot()
            guard element.frame == frame else { continue }
            let attachment = XCTAttachment(screenshot: shot)
            attachment.name = "KRI-1845 \(moment)"
            attachment.lifetime = .keepAlways
            add(attachment)
            return try XCTUnwrap(Picture(shot.image, frame: frame))
        }
        XCTFail("the line never held still \(moment)")
        throw CancellationError()
    }

    /// Where words are drawn, in points from the top left of their element, and how many dark pixels they have.
    private struct Words: CustomStringConvertible {
        var top = Double.infinity, bottom = 0.0, right = 0.0, ink = 0.0
        var description: String { ink > 0 ? String(format: "%.1f-%.1f pt, %.0f dark pixels", top, bottom, ink) : "nothing drawn" }
    }

    /// The pixels of one element, as brightness.
    private struct Picture {
        let width: Int, rows: Int, scale: Double
        private var luminance: [Double]
        var height: Double { Double(rows) / scale }

        init?(_ image: UIImage, frame: CGRect) {
            guard let cgImage = image.cgImage else { return nil }
            let scale = image.scale
            let pixels = CGRect(x: frame.minX * scale, y: frame.minY * scale, width: frame.width * scale, height: frame.height * scale)
                .integral.intersection(CGRect(x: 0, y: 0, width: cgImage.width, height: cgImage.height))
            guard pixels.width > 0, pixels.height > 0, let cropped = cgImage.cropping(to: pixels) else { return nil }
            let width = cropped.width, rows = cropped.height
            var bytes = [UInt8](repeating: 0, count: width * rows * 4)
            guard let context = CGContext(data: &bytes, width: width, height: rows, bitsPerComponent: 8, bytesPerRow: width * 4,
                                          space: CGColorSpaceCreateDeviceRGB(),
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
            context.draw(cropped, in: CGRect(x: 0, y: 0, width: width, height: rows))
            self.width = width
            self.rows = rows
            self.scale = Double(scale)
            luminance = stride(from: 0, to: bytes.count, by: 4).map { (index: Int) -> Double in
                let red = Double(bytes[index]), green = Double(bytes[index + 1]), blue = Double(bytes[index + 2])
                return 0.299 * red + 0.587 * green + 0.114 * blue
            }
        }

        /// The dark pixels left of `limit` (the whole width when nil). The wash and the paper are both far brighter.
        func words(to limit: Double? = nil) -> Words? {
            let columns = limit.map { min(width, max(0, Int($0 * scale))) } ?? width
            var words = Words()
            for row in 0..<rows {
                for column in 0..<columns where luminance[row * width + column] < 170 {
                    words.top = min(words.top, Double(row) / scale)
                    words.bottom = Double(row + 1) / scale
                    words.right = max(words.right, Double(column + 1) / scale)
                    words.ink += 1
                }
            }
            return words.ink > 0 ? words : nil
        }
    }
}
