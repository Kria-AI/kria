import XCTest

/// Drives the installed Kria app from `.cursor/skills/verify-kria/scripts/journeys`.
/// The run directory is baked into this bundle's Info.plist as `KriaRunDir`.
/// `ios-drive` writes `current-drive.json` there before `test-without-building`.
final class DriveUITests: XCTestCase {
    private var app: XCUIApplication!
    private var spec: [String: Any] = [:]
    private var evidence: URL!
    private var udid = ""
    private var lines: [String] = []

    override func setUpWithError() throws {
        continueAfterFailure = false
        let runDir = try Self.runDirectory()
        let url = runDir.appendingPathComponent("current-drive.json")
        let data = try Data(contentsOf: url)
        let object = try JSONSerialization.jsonObject(with: data)
        guard let spec = object as? [String: Any] else {
            XCTFail("current-drive.json is not an object")
            return
        }
        self.spec = spec
        udid = spec["udid"] as? String ?? ""
        let evidencePath = spec["evidence"] as? String ?? ""
        evidence = URL(fileURLWithPath: evidencePath, isDirectory: true)
        try FileManager.default.createDirectory(at: evidence, withIntermediateDirectories: true)
        XCTAssertFalse(udid.isEmpty, "current-drive.json needs udid")
        XCTAssertFalse(evidencePath.isEmpty, "current-drive.json needs evidence")
    }

    func testDrive() throws {
        let bundleID = spec["bundle_id"] as? String ?? "com.kria.app.dev"
        app = XCUIApplication(bundleIdentifier: bundleID)
        app.launchArguments = spec["launch_arguments"] as? [String] ?? []
        app.launchEnvironment = spec["launch_environment"] as? [String: String] ?? [:]
        let steps = spec["steps"] as? [[String: Any]] ?? []
        XCTAssertFalse(steps.isEmpty, "current-drive.json has no steps")
        for (index, step) in steps.enumerated() {
            let op = step["op"] as? String ?? ""
            note("step \(index) \(op)")
            try perform(step)
        }
        try writeResult(
            verdict: spec["success_verdict"] as? String ?? "passed",
            reason: spec["success_reason"] as? String ?? "",
            failedStep: ""
        )
    }

    private func perform(_ step: [String: Any]) throws {
        let op = step["op"] as? String ?? ""
        let timeout = (step["timeout"] as? NSNumber)?.doubleValue ?? 20
        switch op {
        case "launch":
            app.launch()
        case "wait":
            let element = try element(step)
            XCTAssertTrue(element.waitForExistence(timeout: timeout), "wait failed for \(describe(step))")
        case "wait_enabled":
            let element = try element(step)
            XCTAssertTrue(element.waitForExistence(timeout: timeout), "missing \(describe(step))")
            let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: element)
            XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: timeout), .completed, "not enabled: \(describe(step))")
        case "wait_any":
            let matched = try waitForAny(step, timeout: timeout)
            note("matched=\(matched)")
        case "tap":
            let element = try element(step)
            XCTAssertTrue(element.waitForExistence(timeout: timeout), "tap missing \(describe(step))")
            reveal(element, step: step)
            element.tap()
        case "type":
            let element = try field(step)
            XCTAssertTrue(element.waitForExistence(timeout: timeout), "type missing \(describe(step))")
            reveal(element, step: step)
            element.tap()
            let text = step["text"] as? String ?? ""
            element.typeText(text)
            let value = (element.value as? String) ?? ""
            note("typed_value=\(value)")
            XCTAssertTrue(value.contains(text), "field value \(value) does not contain \(text)")
        case "shot":
            let name = step["name"] as? String ?? "shot"
            try capture(name)
        case "absent":
            let present = existsNow(step)
            XCTAssertFalse(present, "expected absent: \(describe(step))")
            note("absent=\(describe(step))")
        case "expect":
            let element = try element(step)
            XCTAssertTrue(element.waitForExistence(timeout: timeout), "expected \(describe(step))")
        default:
            XCTFail("unknown op \(op)")
        }
    }

    private func waitForAny(_ step: [String: Any], timeout: TimeInterval) throws -> String {
        let labels = step["labels"] as? [String] ?? []
        let fragments = step["label_contains"] as? [String] ?? []
        let ids = step["ids"] as? [String] ?? []
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            for id in ids {
                let match = app.descendants(matching: .any)[id].firstMatch
                if match.exists { return id }
            }
            for label in labels {
                let pred = NSPredicate(format: "label == %@", label)
                let match = app.descendants(matching: .any).matching(pred).firstMatch
                if match.exists { return label }
            }
            for fragment in fragments {
                let pred = NSPredicate(format: "label CONTAINS %@", fragment)
                let match = app.descendants(matching: .any).matching(pred).firstMatch
                if match.exists { return match.label }
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.4))
        }
        try capture("timeout-wait-any")
        XCTFail("none of \(labels) \(fragments) appeared")
        return ""
    }

    private func element(_ step: [String: Any]) throws -> XCUIElement {
        if let id = step["id"] as? String, !id.isEmpty {
            return app.descendants(matching: .any)[id].firstMatch
        }
        if let label = step["label"] as? String, !label.isEmpty {
            let pred = NSPredicate(format: "label == %@ OR identifier == %@", label, label)
            return app.descendants(matching: .any).matching(pred).firstMatch
        }
        if let fragment = step["label_contains"] as? String, !fragment.isEmpty {
            let pred = NSPredicate(format: "label CONTAINS %@", fragment)
            return app.descendants(matching: .any).matching(pred).firstMatch
        }
        XCTFail("step needs id, label, or label_contains: \(step)")
        return app
    }

    private func field(_ step: [String: Any]) throws -> XCUIElement {
        let key = (step["id"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? (step["label"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? ""
        XCTAssertFalse(key.isEmpty, "type needs id or label")
        let queries = [
            app.textFields[key].firstMatch,
            app.textViews[key].firstMatch,
            app.secureTextFields[key].firstMatch,
            app.descendants(matching: .any)[key].firstMatch,
        ]
        let deadline = Date().addingTimeInterval((step["timeout"] as? NSNumber)?.doubleValue ?? 10)
        while Date() < deadline {
            for candidate in queries where candidate.exists { return candidate }
            RunLoop.current.run(until: Date().addingTimeInterval(0.3))
        }
        return queries[3]
    }

    private func existsNow(_ step: [String: Any]) -> Bool {
        if let id = step["id"] as? String, !id.isEmpty {
            return app.descendants(matching: .any)[id].firstMatch.exists
        }
        if let label = step["label"] as? String, !label.isEmpty {
            let pred = NSPredicate(format: "label == %@", label)
            return app.descendants(matching: .any).matching(pred).firstMatch.exists
        }
        return false
    }

    private func reveal(_ element: XCUIElement, step: [String: Any]) {
        if let carousel = step["carousel"] as? String {
            for _ in 0..<4 where !element.isHittable {
                app.scrollViews[carousel].swipeLeft()
            }
        }
        if step["scroll"] as? Bool == true {
            for _ in 0..<8 where element.exists && !element.isHittable {
                app.swipeUp()
            }
        }
    }

    /// Asks the Mac-side helper to run `xcrun simctl io screenshot`. The UI test
    /// process is the simulator, which has no `Process` API, so it writes a
    /// request file and waits until the png appears beside it.
    private func capture(_ name: String) throws {
        let png = evidence.appendingPathComponent("\(name).png")
        let tree = evidence.appendingPathComponent("\(name).a11y.txt")
        try? FileManager.default.removeItem(at: png)
        let request = evidence.appendingPathComponent(".shot-request")
        try name.write(to: request, atomically: true, encoding: .utf8)
        let deadline = Date().addingTimeInterval(20)
        while Date() < deadline && !FileManager.default.fileExists(atPath: png.path) {
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        }
        XCTAssertTrue(FileManager.default.fileExists(atPath: png.path), "simctl screenshot missing for \(name) at \(png.path)")
        try accessibilityDump().write(to: tree, atomically: true, encoding: .utf8)
        note("shot=\(png.path)")
    }

    private func accessibilityDump() -> String {
        let elements = app.descendants(matching: .any).allElementsBoundByIndex
        var rows: [String] = []
        let cap = min(elements.count, 400)
        if cap > 0 {
            for index in 0..<cap {
                let element = elements[index]
                let id = element.identifier
                let label = element.label
                if id.isEmpty && label.isEmpty { continue }
                rows.append("id=\(id)\tlabel=\(label)\tenabled=\(element.isEnabled)\thittable=\(element.isHittable)")
            }
        }
        return rows.joined(separator: "\n")
    }

    private func writeResult(verdict: String, reason: String, failedStep: String) throws {
        var body = "verdict=\(verdict)\n"
        body += "bundle_id=\(spec["bundle_id"] as? String ?? "")\n"
        body += "simulator=\(udid)\n"
        if !reason.isEmpty { body += "reason=\(reason)\n" }
        if let noteText = spec["note"] as? String, !noteText.isEmpty { body += "note=\(noteText)\n" }
        if !failedStep.isEmpty { body += "failed_step=\(failedStep)\n" }
        body += lines.joined(separator: "\n")
        body += "\n"
        try body.write(to: evidence.appendingPathComponent("result.txt"), atomically: true, encoding: .utf8)
        try lines.joined(separator: "\n").write(to: evidence.appendingPathComponent("drive.log"), atomically: true, encoding: .utf8)
    }

    private func note(_ line: String) {
        lines.append(line)
        print("DRIVE \(line)")
    }

    private func describe(_ step: [String: Any]) -> String {
        let id = step["id"] as? String ?? ""
        let label = step["label"] as? String ?? ""
        let fragment = step["label_contains"] as? String ?? ""
        return "id=\(id) label=\(label) contains=\(fragment)"
    }

    private static func runDirectory() throws -> URL {
        guard let raw = Bundle(for: DriveUITests.self).object(forInfoDictionaryKey: "KriaRunDir") as? String,
              !raw.isEmpty, !raw.contains("$(") else {
            XCTFail("KriaRunDir is missing from the UI test Info.plist. ios-drive must pass KRIA_RUN_DIR.")
            throw NSError(domain: "DriveUITests", code: 1)
        }
        return URL(fileURLWithPath: raw, isDirectory: true)
    }
}
