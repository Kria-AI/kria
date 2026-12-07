import AVFoundation
import XCTest

/// KRI-1713 from the tap to the exported video. The creator makes a scene in the chat, changes its title with Edit
/// words, opens the editor from the scene's card, saves and exports; then she changes the scene with Edit prompt in the
/// chat, saves again and exports again. A phone Talking edit exports this iPhone's render of the saved recipe, so each
/// export is the file the app's device render made with the real engine (`AVFoundationLocalExporter`), copied out by
/// the stub server's evidence hook with the route it took; its frames are held to the scene files the server code made.
///
/// Input: `scripts/ios/generated-scene-render-e2e.py prepare --mode change --scene comparison --words KEY=TEXT --out DIR`,
/// then `TEST_RUNNER_KRIA_E2E_DIR=DIR`. The HTTP answers are a stub (`SceneChangeExportFixture` over the chat fixture),
/// but each is what the server code wrote for that step: the take, the three scene MP4s (the Edit prompt scene is a
/// reference document standing in for the designer, a paid model call), the status variant, the source pool, the draft
/// heads before and after each `replace_overlay_media`, and the recipe each Save pinned. The render's sources are the
/// folder's files and its upload is a stub publish. `generated-scene-render-e2e.py check --out DIR` writes the frames, a
/// montage and report.json from the same exports.
///
/// Failure modes this catches, written before the test:
/// - the card's Edit words reaching no scene, or the stub swapping in a scene for words she did not type
/// - the editor opening on the scene before the change (the draft sync or the open missing the new head)
/// - the Save dropping the changed card, or pinning a recipe that still shows the earlier scene
/// - the export handing over a file this iPhone did not render from the saved edit (a server download, a stale render)
/// - the new words outside the card's window, or the speaker missing just before or after it (the swap moved the card)
/// - the export matching the scene before the change on the pixels the words changed (the wrong-content control)
/// - Edit prompt after the editor has loaded this edit leaving the reworded scene in it (the draft sync after a change)
/// - Edit prompt leaving the earlier scene in the export, or putting the new one anywhere but the card's window
@MainActor
final class SceneChangeExportUITests: XCTestCase {
    private struct Plan: Sendable {
        let directory: URL
        let start: Double
        let end: Double
        let words: [(key: String, text: String)]
        let prompt: String
        let promptReference: String
    }

    override func setUp() { continueAfterFailure = false }

    private func plan() throws -> Plan {
        guard let path = ProcessInfo.processInfo.environment["KRIA_E2E_DIR"] else {
            throw XCTSkip("Set TEST_RUNNER_KRIA_E2E_DIR to a folder from generated-scene-render-e2e.py prepare --mode change")
        }
        let directory = URL(fileURLWithPath: path, isDirectory: true)
        let plan = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: directory.appendingPathComponent("plan.json"))) as? [String: Any])
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: directory.appendingPathComponent("scene-change.json"))) as? [String: Any])
        let edits = try XCTUnwrap(fixture["edits"] as? [[String: Any]])
        return Plan(directory: directory, start: try XCTUnwrap(plan["start_s"] as? Double), end: try XCTUnwrap(plan["end_s"] as? Double),
                    words: edits.map { ($0["key"] as? String ?? "", $0["text"] as? String ?? "") },
                    prompt: try XCTUnwrap(fixture["prompt"] as? String),
                    promptReference: plan["transparent"] as? Bool == true ? "prompt-reference.mp4" : "scene-prompt.mp4")
    }

    func testAChangedSceneIsExportedInItsWindowAndANewPromptReplacesItThere() throws {
        let plan = try plan()
        for old in (try? FileManager.default.contentsOfDirectory(atPath: plan.directory.path)) ?? [] where old.hasPrefix("editor-export-") {
            try FileManager.default.removeItem(at: plan.directory.appendingPathComponent(old))
        }
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat", "-perf-reset"]
        app.launchEnvironment = ["KRIA_CHAT_CREATION_FLOW": "v2", "KRIA_CHAT_FIXTURE_MEDIA": "1", "UI_TEST_REDUCE_MOTION": "1",
                                 "KRIA_CHAT_SCENE_SETS": "1", "KRIA_SCENE_CHANGE_DIR": plan.directory.path]
        app.launch()
        makeScene(app)

        change(app, "Edit words")
        let words = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: plan.directory.appendingPathComponent("scene-change.json"))) as? [String: Any])["words"] as? [[String: Any]]
        for (key, text) in plan.words {
            let index = try XCTUnwrap(words?.firstIndex { $0["key"] as? String == key }, "the sheet lists \(key)")
            let field = textInput(app, "scene-word-\(index)")
            XCTAssertTrue(field.waitForExistence(timeout: 10), "the sheet lists the scene's words")
            replace(field, with: text)
        }
        shot(app, "kri1713-e2e-words-typed")
        app.buttons["scene-words-save"].tap()
        waitForNewVersion(app)
        shot(app, "kri1713-e2e-words-ready")

        openEditor(app)
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(waitFor(save, "label == %@", "Save changes", timeout: 60), "the changed scene is staged in the editor: \(save.label)")
        shot(app, "kri1713-e2e-editor-staged")
        saveEdit(app)
        let first = try export(app, plan, number: 1)
        shot(app, "kri1713-e2e-exported-words")

        let back = app.buttons["native-editor-back"].firstMatch
        XCTAssertTrue(back.waitForExistence(timeout: 10))
        back.tap()
        change(app, "Edit prompt")
        let field = textInput(app, "scene-change-field")
        XCTAssertTrue(field.waitForExistence(timeout: 10), "Edit prompt opens on the scene's prompt")
        replace(field, with: plan.prompt)
        shot(app, "kri1713-e2e-prompt-typed")
        app.buttons["scene-change-save"].tap()
        waitForNewVersion(app)
        openEditor(app)
        XCTAssertTrue(waitFor(save, "label == %@", "Save changes", timeout: 60), "the new design is staged in the editor: \(save.label)")
        shot(app, "kri1713-e2e-editor-prompt-staged")
        saveEdit(app)
        let second = try export(app, plan, number: 2)
        shot(app, "kri1713-e2e-exported-prompt")

        try checkFrames(plan, words: first, prompt: second)
    }

    // MARK: The journey

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    private func textInput(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (elementType == %d OR elementType == %d)", id,
            XCUIElement.ElementType.textView.rawValue, XCUIElement.ElementType.textField.rawValue)).firstMatch
    }

    private func waitFor(_ element: XCUIElement, _ format: String, _ args: Any..., timeout: TimeInterval) -> Bool {
        let predicate = NSPredicate(format: "exists == true AND " + format, argumentArray: args)
        return XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: timeout) == .completed
    }

    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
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

    /// A field in a sheet still sliding up can miss the tap that should focus it, so the tap repeats until it does.
    private func replace(_ field: XCUIElement, with text: String) {
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 where !focused.evaluate(with: field) {
            field.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.5)).tap()
            _ = XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3)
        }
        XCTAssertTrue(focused.evaluate(with: field), "the field takes typing")
        let current = (field.value as? String) ?? ""
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: current.count + 2))
        field.typeText(text)
    }

    /// A Talking chat whose video the stub server finishes; its scene ideas follow, and the first one is made.
    private func makeScene(_ app: XCUIApplication) {
        let openProjects = app.buttons["Open projects"]
        XCTAssertTrue(openProjects.waitForExistence(timeout: 20))
        openProjects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 20))
        XCTAssertTrue(waitFor(newChat, "enabled == true", timeout: 20))
        newChat.tap()
        app.chooseFormat("talking_to_camera")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 10))
        send.tap()
        let create = app.buttons["Create this video"]
        XCTAssertTrue(create.waitForExistence(timeout: 15))
        create.tap()
        // The ready card can land after the ideas card and push it under a tap onto its "Open editor", so the video is
        // ready first.
        XCTAssertTrue(app.buttons["Open editor"].firstMatch.waitForExistence(timeout: 60), "the video is ready")
        let card = element(app, "scene-ideas-card")
        XCTAssertTrue(card.waitForExistence(timeout: 60), "the server offers scene ideas once the video is ready")
        reveal(app.buttons["scene-make"], in: app)
        settle(card)
        app.buttons["scene-idea-0"].tap()
        let make = app.buttons["scene-make"]
        XCTAssertTrue(waitFor(make, "enabled == true", timeout: 10), "the idea is picked")
        settle(card)
        make.tap()
        XCTAssertTrue(element(app, "scene-you-chose").waitForExistence(timeout: 20), "the pick was sent")
        XCTAssertTrue(waitFor(element(app, "scene-state-0"), "label CONTAINS %@", "Added", timeout: 60), "the scene is made")
        shot(app, "kri1713-e2e-made")
    }

    /// A tap while the transcript still scrolls to its end only stops the scroll, so taps wait for the card to hold still.
    private func settle(_ element: XCUIElement) {
        var last = element.frame
        for _ in 0..<20 {
            Thread.sleep(forTimeInterval: 0.3)
            if element.frame == last { return }
            last = element.frame
        }
    }

    private func change(_ app: XCUIApplication, _ action: String) {
        let menu = app.buttons["scene-change-0"]
        XCTAssertTrue(menu.waitForExistence(timeout: 10))
        reveal(menu, in: app)
        XCTAssertTrue(waitFor(menu, "enabled == true", timeout: 30), "the change menu opens")
        menu.tap()
        let item = app.buttons[action]
        XCTAssertTrue(item.waitForExistence(timeout: 5), "the menu offers \(action)")
        item.tap()
    }

    private func waitForNewVersion(_ app: XCUIApplication) {
        let making = element(app, "scene-change-0-making")
        _ = making.waitForExistence(timeout: 10)
        XCTAssertTrue(making.waitForNonExistence(timeout: 60), "the change finishes")
        XCTAssertTrue(waitFor(element(app, "scene-state-0"), "label CONTAINS %@", "New version added", timeout: 30),
                      "the card shows the new version: \(element(app, "scene-state-0").label)")
        XCTAssertFalse(element(app, "scene-change-0-failed").exists, "the change was not refused")
    }

    /// Save renders the saved recipe on this iPhone; export waits for that render (the menu says why until then).
    private func saveEdit(_ app: XCUIApplication) {
        let save = app.buttons["native-editor-save"]
        save.tap()
        XCTAssertTrue(waitFor(save, "label == %@", "Saved", timeout: 60), "the Save went through: \(save.label)")
    }

    private func openEditor(_ app: XCUIApplication) {
        let open = app.buttons["scene-open-0"]
        reveal(open, in: app)
        XCTAssertTrue(waitFor(open, "enabled == true", timeout: 20))
        open.tap()
        XCTAssertTrue(element(app, "native-editor-preview").waitForExistence(timeout: 60), "Open lands in the editor")
        XCTAssertTrue(element(app, "native-editor-scene-changes").waitForExistence(timeout: 15), "Open selects the placed scene")
        XCTAssertFalse(app.buttons["visuals-scene-add"].exists, "A placed scene should not be added twice")
        shot(app, "chat-scene-selected")
        app.buttons["native-editor-visuals-done"].tap()
    }

    /// Save to Photos from the editor's export menu; the stub's evidence hook copies the file and the route it took.
    private func export(_ app: XCUIApplication, _ plan: Plan, number: Int) throws -> URL {
        let exportButton = app.buttons["native-editor-export"]
        XCTAssertTrue(waitFor(exportButton, "enabled == true", timeout: 60))
        let state = element(app, "native-editor-export-state")
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let file = plan.directory.appendingPathComponent("editor-export-\(number).mp4")
        let receipt = plan.directory.appendingPathComponent("editor-export-\(number).json")
        let deadline = Date().addingTimeInterval(360)
        var attempts = 0, failures: [String] = []
        // An export asked for before the preview it compiles is built says so; only then is it asked for again.
        while Date() < deadline, !FileManager.default.fileExists(atPath: receipt.path) {
            if attempts == 0 || (state.exists && state.label.contains("Couldn’t export")) {
                if state.exists { failures.append(state.label); state.tap() }
                exportButton.tap()
                let save = app.buttons["Save to Photos"]
                if save.waitForExistence(timeout: 10) { save.tap(); attempts += 1 }
            }
            let alert = springboard.alerts.firstMatch
            if alert.exists, alert.buttons["Allow"].firstMatch.exists { alert.buttons["Allow"].firstMatch.tap() }
            RunLoop.current.run(until: Date().addingTimeInterval(0.5))
        }
        let route = try? JSONSerialization.jsonObject(with: Data(contentsOf: plan.directory.appendingPathComponent("editor-export-route.json")))
        XCTAssertTrue(FileManager.default.fileExists(atPath: receipt.path),
                      "export \(number) was copied after \(attempts) tries; refused: \(failures); last route: \(String(describing: route))")
        // Photos asks once for access; the export banner then says the video is saved.
        let saved = Date().addingTimeInterval(30)
        while Date() < saved, !(state.exists && state.label.contains("Saved to Photos")) {
            let alert = springboard.alerts.firstMatch
            if alert.exists, alert.buttons["Allow"].firstMatch.exists { alert.buttons["Allow"].firstMatch.tap() }
            RunLoop.current.run(until: Date().addingTimeInterval(0.25))
        }
        let kept = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: receipt)) as? [String: Any])
        // Whether it comes from the phone or from the server's copy of its upload, the video is this iPhone's render of
        // the edit just saved: the bytes its device render handed to the upload.
        XCTAssertEqual(kept["published_copy"] as? String, "published-\(number).mp4", "the export is this iPhone's render of the saved edit: \(kept)")
        XCTAssertTrue(["localFile", "server"].contains(kept["route"] as? String ?? ""), "\(kept)")
        XCTAssertTrue(FileManager.default.fileExists(atPath: file.path), "the evidence hook copied export \(number)")
        let attachment = XCTAttachment(contentsOfFile: file)
        attachment.name = "editor-export-\(number).mp4"
        attachment.lifetime = .keepAlways
        add(attachment)
        return file
    }

    // MARK: Frames

    private static let compareBox = CGRect(x: 0, y: 0, width: 1080, height: 1150)

    /// One frame as RGBA bytes. AVFoundation decodes it on its own queue while the test waits, so the test stays
    /// synchronous (Xcode 26.3 cannot check a detached task handed out of this main-actor class).
    private func frame(_ url: URL, at seconds: Double) throws -> [UInt8] {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let decoded = expectation(description: "\(url.lastPathComponent) at \(seconds)s")
        let result = DecodedFrame()
        generator.generateCGImageAsynchronously(for: CMTime(seconds: seconds, preferredTimescale: 600)) { image, _, error in
            result.image = image
            result.error = error
            decoded.fulfill()
        }
        withExtendedLifetime(generator) { wait(for: [decoded], timeout: 60) }
        let image = try XCTUnwrap(result.image, "\(url.lastPathComponent) at \(seconds)s: \(String(describing: result.error))")
        let width = 1080, height = 1920
        var data = [UInt8](repeating: 0, count: width * height * 4)
        let drawn = data.withUnsafeMutableBytes { buffer -> Bool in
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                          space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { throw CocoaError(.coderReadCorrupt) }
        return data
    }

    /// Mean channel distance over the scene's area, every fourth pixel; with `mask`, only where `mask` holds.
    private static func distance(_ a: [UInt8], _ b: [UInt8], where mask: ((Int) -> Bool)? = nil) -> (mean: Double, count: Int) {
        var total = 0, count = 0
        for y in stride(from: Int(compareBox.minY), to: Int(compareBox.maxY), by: 4) {
            for x in stride(from: Int(compareBox.minX), to: Int(compareBox.maxX), by: 4) {
                let i = (y * 1080 + x) * 4
                if let mask, !mask(i) { continue }
                total += abs(Int(a[i]) - Int(b[i])) + abs(Int(a[i + 1]) - Int(b[i + 1])) + abs(Int(a[i + 2]) - Int(b[i + 2]))
                count += 1
            }
        }
        return (count == 0 ? 255 : Double(total) / Double(3 * count), count)
    }

    /// Every number the frame checks read.
    private func measure(_ plan: Plan, words: URL, prompt: URL) throws -> [String: Double] {
        let file = { (name: String) in plan.directory.appendingPathComponent(name) }
        let frameS = 1.0 / 30
        var report: [String: Double] = [:]
        for (name, export, scene) in [("words", words, "scene-words.mp4"), ("prompt", prompt, plan.promptReference)] {
            for (edge, t) in [("inside-start", plan.start + 2 * frameS), ("inside-end", plan.end - 2 * frameS)] {
                report["\(name)-\(edge)-vs-scene"] = Self.distance(try frame(export, at: t), try frame(file(scene), at: t - plan.start)).mean
            }
            for (edge, t) in [("outside-start", plan.start - 2 * frameS), ("outside-end", plan.end + 2 * frameS)] {
                report["\(name)-\(edge)-vs-speaker"] = Self.distance(try frame(export, at: t), try frame(file("take.mp4"), at: t)).mean
            }
        }
        let mid = (plan.start + plan.end) / 2
        let wordsMid = try frame(words, at: mid), promptMid = try frame(prompt, at: mid)
        let newWords = try frame(file("scene-words.mp4"), at: mid - plan.start)
        let oldWords = try frame(file("scene-before.mp4"), at: mid - plan.start)
        let design = try frame(file(plan.promptReference), at: mid - plan.start)
        let changed: (Int) -> Bool = { i in
            max(abs(Int(newWords[i]) - Int(oldWords[i])), abs(Int(newWords[i + 1]) - Int(oldWords[i + 1])),
                abs(Int(newWords[i + 2]) - Int(oldWords[i + 2]))) > 40
        }
        let toNew = Self.distance(wordsMid, newWords, where: changed)
        report["changed-pixels"] = Double(toNew.count)
        report["words-mid-vs-new-words"] = toNew.mean
        report["words-mid-vs-old-words"] = Self.distance(wordsMid, oldWords, where: changed).mean
        report["prompt-mid-vs-design"] = Self.distance(promptMid, design).mean
        report["prompt-mid-vs-words-scene"] = Self.distance(promptMid, newWords).mean
        report["prompt-mid-vs-words-export"] = Self.distance(promptMid, wordsMid).mean
        return report
    }

    private func checkFrames(_ plan: Plan, words: URL, prompt: URL) throws {
        let report = try measure(plan, words: words, prompt: prompt)
        let data = try JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys])
        try data.write(to: plan.directory.appendingPathComponent("ui-frame-check.json"))
        let attachment = XCTAttachment(data: data, uniformTypeIdentifier: "public.json")
        attachment.name = "ui-frame-check.json"
        attachment.lifetime = .keepAlways
        add(attachment)
        let value = { (key: String) in report[key] ?? .infinity }
        for name in ["words", "prompt"] {
            XCTAssertLessThan(value("\(name)-inside-start-vs-scene"), 12, "\(name): its scene shows just inside the card's start")
            XCTAssertLessThan(value("\(name)-inside-end-vs-scene"), 12, "\(name): its scene shows just inside the card's end")
            XCTAssertLessThan(value("\(name)-outside-start-vs-speaker"), 12, "\(name): the speaker shows just before the card")
            XCTAssertLessThan(value("\(name)-outside-end-vs-speaker"), 12, "\(name): the speaker shows just after the card")
        }
        XCTAssertGreaterThanOrEqual(value("changed-pixels"), 125, "the words changed visibly (one pixel in 16 sampled, as check's 2000)")
        XCTAssertLessThan(value("words-mid-vs-new-words"), 20, "mid-window the export shows the new words")
        XCTAssertGreaterThan(value("words-mid-vs-old-words"), 3 * max(value("words-mid-vs-new-words"), 5),
                             "the scene before the change is rejected on the changed pixels")
        XCTAssertLessThan(value("prompt-mid-vs-design"), 12, "mid-window the second export shows the new design")
        XCTAssertGreaterThan(value("prompt-mid-vs-words-scene"), 2 * max(value("prompt-mid-vs-design"), 4),
                             "the reworded scene is rejected in the second export")
        XCTAssertGreaterThan(value("prompt-mid-vs-words-export"), 12, "the second export differs from the first in the card's window")
    }
}

/// AVFoundation's completion handler writes once before it fulfils the expectation the test waits on, so no read races
/// the write.
private final class DecodedFrame: @unchecked Sendable {
    var image: CGImage?
    var error: (any Error)?
}
