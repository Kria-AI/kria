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
/// show the look she chose; the draft is not offered after her answer.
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

    func testZZHittabilityProbe() {
        // TEMPORARY hosted diagnostic for the "can be tapped" failures (draft PR only, never merged). For 30 s after
        // the card appears it records each tile's hittability, element address, frame, XCTest's visible frame and hit
        // point, and dumps the app's tree the first times a tile is not hittable.
        continueAfterFailure = true
        let format = DateFormatter()
        format.dateFormat = "HH:mm:ss.SSS"
        func now() -> String { format.string(from: Date()) }
        func methods(_ name: String) -> String {
            guard let cls: AnyClass = NSClassFromString(name) else { return "<none>" }
            var count: UInt32 = 0
            guard let list = class_copyMethodList(cls, &count) else { return "<empty>" }
            defer { free(list) }
            return (0..<Int(count)).map { NSStringFromSelector(method_getName(list[$0])) }
                .filter { $0.range(of: "[Hh]it|[Vv]isible|[Pp]oint|[Ss]napshot", options: .regularExpression) != nil }
                .sorted().joined(separator: " ")
        }
        for name in ["XCUIElement", "XCElementSnapshot", "XCUIHitPointResult", "XCAXClient_iOS", "XCUIApplication"] {
            print("PROBE-METHODS \(name): \(methods(name))")
        }
        func privateState(_ tile: XCUIElement) -> String {
            let element = tile as NSObject
            guard element.responds(to: NSSelectorFromString("lastSnapshot")),
                  let snapshot = element.value(forKey: "lastSnapshot") as? NSObject else { return "no-lastSnapshot" }
            var parts: [String] = []
            if snapshot.responds(to: NSSelectorFromString("visibleFrame")), let frame = snapshot.value(forKey: "visibleFrame") as? NSValue {
                parts.append("visible=\(frame.cgRectValue)")
            }
            for key in ["activationPoint", "suggestedHitpoints", "_visibleFrameActingParent"]
            where snapshot.responds(to: NSSelectorFromString(key)) {
                parts.append("\(key)=\(String(describing: snapshot.value(forKey: key) ?? "nil"))")
            }
            let hitPoint = NSSelectorFromString("hitPoint:")
            var returnsObject = false
            if let method = class_getInstanceMethod(type(of: snapshot), hitPoint) {
                var buffer = [CChar](repeating: 0, count: 16)
                method_getReturnType(method, &buffer, buffer.count)
                returnsObject = String(cString: buffer) == "@"
            }
            if returnsObject, let result = snapshot.perform(hitPoint, with: nil)?.takeUnretainedValue() as? NSObject {
                parts.append("hitPoint=\(String(describing: result).replacingOccurrences(of: "\n", with: " "))")
            }
            return parts.joined(separator: " ").replacingOccurrences(of: "\n", with: " ")
        }
        // What XCTest's own hit test finds at the tile's hit point (risky private calls: printed on a separate line).
        func hitTestState(_ tile: XCUIElement) -> String {
            guard let snapshot = (tile as NSObject).value(forKey: "lastSnapshot") as? NSObject,
                  let result = snapshot.perform(NSSelectorFromString("hitPoint:"), with: nil)?.takeUnretainedValue() as? NSObject,
                  let value = result.value(forKey: "hitPoint") as? NSValue else { return "no-hitPoint" }
            let point = value.cgPointValue
            let element = snapshot.responds(to: NSSelectorFromString("accessibilityElement"))
                ? snapshot.value(forKey: "accessibilityElement") as? NSObject : nil
            var parts = ["point=\(point)", "self=\(element.map { String(describing: $0) } ?? "nil")"]
            parts.append(callAtPoint(snapshot, "hitTest:", point))
            if let element, let client = (XCUIDevice.shared as NSObject).perform(NSSelectorFromString("accessibilityInterface"))?
                .takeUnretainedValue() as? NSObject {
                let selector = NSSelectorFromString("hitTestElement:withPoint:error:")
                if let method = class_getInstanceMethod(type(of: client), selector), let encoding = method_getTypeEncoding(method),
                   String(cString: encoding).hasPrefix("@"), String(cString: encoding).contains("@16{CGPoint=dd}24^@40") {
                    typealias Call = @convention(c) (AnyObject, Selector, AnyObject, CGPoint, AutoreleasingUnsafeMutablePointer<NSError?>?) -> Unmanaged<AnyObject>?
                    var error: NSError?
                    let found = unsafeBitCast(method_getImplementation(method), to: Call.self)(client, selector, element, point, &error)?.takeUnretainedValue()
                    parts.append("clientHit=\(found.map { String(describing: $0) } ?? "nil") error=\(error?.localizedDescription ?? "-")")
                } else {
                    let types = class_getInstanceMethod(type(of: client), selector).flatMap { method_getTypeEncoding($0) }.map { String(cString: $0) }
                    parts.append("clientHit=<types \(types ?? "missing")>")
                }
            }
            return parts.joined(separator: " ").replacingOccurrences(of: "\n", with: " ")
        }
        // Calls a private method that takes a CGPoint (and optionally an NSError**) and returns an object, after checking
        // its type encoding so a different signature on this Xcode is reported instead of crashing.
        func callAtPoint(_ target: NSObject, _ name: String, _ point: CGPoint) -> String {
            let selector = NSSelectorFromString(name)
            guard let method = class_getInstanceMethod(type(of: target), selector),
                  let encoding = method_getTypeEncoding(method) else { return "\(name)=<missing>" }
            let types = String(cString: encoding)
            let implementation = method_getImplementation(method)
            guard types.hasPrefix("@"), types.contains("{CGPoint=dd}") else { return "\(name)=<types \(types)>" }
            if name.hasSuffix("error:") {
                guard types.contains("^@") else { return "\(name)=<types \(types)>" }
                typealias Call = @convention(c) (AnyObject, Selector, CGPoint, AutoreleasingUnsafeMutablePointer<NSError?>?) -> Unmanaged<AnyObject>?
                var error: NSError?
                let found = unsafeBitCast(implementation, to: Call.self)(target, selector, point, &error)?.takeUnretainedValue()
                return "\(name)=\(found.map { String(describing: $0) } ?? "nil") error=\(error?.localizedDescription ?? "-")"
            }
            guard !types.contains("^") else { return "\(name)=<types \(types)>" }
            typealias Call = @convention(c) (AnyObject, Selector, CGPoint) -> Unmanaged<AnyObject>?
            let found = unsafeBitCast(implementation, to: Call.self)(target, selector, point)?.takeUnretainedValue()
            return "\(name)=\(found.map { String(describing: $0) } ?? "nil")"
        }
        let app = launch(Self.montageFixture)
        print("PROBE \(now()) sent")
        let card = element(app, "choice-card")
        XCTAssertTrue(card.waitForExistence(timeout: 20))
        print("PROBE \(now()) card")
        let start = Date()
        var dumps = 0
        var hitTested = false
        while Date().timeIntervalSince(start) < 30 {
            for key in ["serif_italic", "grotesk_loop", "grotesk_pen", "plain"] {
                let tile = app.buttons["choice-option-\(key)"]
                let hit = tile.isHittable
                let line = tile.debugDescription.split(separator: "\n").first { $0.contains("choice-option-\(key)") } ?? "?"
                print("PROBE \(now()) \(key) hit=\(hit) \(line.trimmingCharacters(in: .whitespaces).prefix(140)) \(privateState(tile))")
                if !hit, dumps < 2 {
                    dumps += 1
                    print("PROBE-TREE-BEGIN \(now())\n\(app.debugDescription)\nPROBE-TREE-END")
                }
                if !hit || !hitTested {
                    hitTested = true
                    print("PROBE-HIT \(now()) \(key) hit=\(hit) \(hitTestState(tile))")
                }
            }
        }
        app.terminate()
    }
}
