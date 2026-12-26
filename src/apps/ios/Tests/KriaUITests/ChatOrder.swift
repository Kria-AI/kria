import XCTest

extension XCUIApplication {
    /// KRI-1924: what the chat shows from top to bottom: each message ("You: …", "Kria: …"), and each footage strip by
    /// its count ("3 clips · 3 videos"). Read until it is the same twice in a row, because rows still move while the
    /// chat loads.
    func settledChatOrder(timeout: TimeInterval = 15) -> [String] {
        func look() -> [String] {
            guard let screen = try? snapshot() else { return [] }
            var rows = [(y: CGFloat, text: String)]()
            func visit(_ node: XCUIElementSnapshot) {
                if node.identifier == "footage-ready-count" || node.label.hasPrefix("You: ") || node.label.hasPrefix("Kria: ") {
                    rows.append((node.frame.minY, node.label))
                } else if node.label == "What are we making?" {
                    // Without a connection the format card is drawn in place of Kria's first message.
                    rows.append((node.frame.minY, "Kria: " + node.label))
                } else {
                    node.children.forEach(visit)
                }
            }
            visit(screen)
            return rows.sorted { $0.y < $1.y }.map(\.text)
        }
        let deadline = Date().addingTimeInterval(timeout)
        var last = look()
        while Date() < deadline {
            Thread.sleep(forTimeInterval: 1)
            let now = look()
            if now == last, !now.isEmpty { break }
            last = now
        }
        return last
    }

    /// Closes Kria as iOS does and opens it again: the same fake server, and the chat and uploads saved on the phone.
    /// The first launch needs `KRIA_PERF_DISK_STORE` and `KRIA_GENERATED_MEDIA_PERSIST`. Without `withPlaces` the uploads
    /// are as a version before KRI-1924 saved them.
    func reopen(offline: Bool, withPlaces: Bool = true) {
        terminate()
        launchArguments = ["-ui-testing-chat"]
        launchEnvironment["KRIA_RERECORD_KEEP_UPLOADS"] = withPlaces ? "1" : "without-places"
        launchEnvironment["KRIA_FIXTURE_OFFLINE"] = offline ? "1" : "0"
        launch()
        XCTAssertTrue(textFields["Message Kria"].waitForExistence(timeout: 30), debugDescription)
    }
}
