import XCTest

extension XCUIApplication {
    /// Taps a format card ("montage", "talking_to_camera", …) once it accepts taps.
    func chooseFormat(_ format: String, file: StaticString = #filePath, line: UInt = #line) {
        chooseFormatCard(buttons["format-\(format)"], file: file, line: line)
    }

    /// The format cards are on screen while the chat's formats are still loading ("Loading formats…") and are
    /// disabled until they have. A tap sent then is dropped without an error, and the test fails later on whatever
    /// it expected next (KRI-1604: one such tap in the 11-22 nightly). Every test that picks a format taps here.
    func chooseFormatCard(_ card: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == true AND enabled == true"), object: card)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 20), .completed, "The format card accepts taps", file: file, line: line)
        if !card.isHittable { scrollViews["format-carousel"].swipeLeft() }
        card.tap()
    }

    /// Upload and + open the library picker directly. Photos permission may still need a tap.
    @discardableResult
    func waitForLibraryGallery(timeout: TimeInterval = 15, file: StaticString = #filePath, line: UInt = #line) -> Bool {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let deadline = Date().addingTimeInterval(timeout)
        var appeared = buttons["photos-picker-done"].exists || buttons["gallery-cancel"].exists || buttons["gallery-tile-0"].exists
        while !appeared, Date() < deadline {
            let prompt = springboard.alerts.firstMatch
            if prompt.exists {
                let buttons = prompt.buttons.allElementsBoundByIndex
                let full = buttons.first { $0.label.localizedCaseInsensitiveContains("full access") }
                let next = buttons.first { ["Continue", "Allow", "Choose Access", "Select Access"].contains($0.label) }
                if let action = full ?? next { action.tap() }
                else if buttons.count == 3 { buttons[1].tap() }
            }
            appeared = buttons["gallery-cancel"].waitForExistence(timeout: 0.4)
                || buttons["photos-picker-done"].exists
                || buttons["gallery-tile-0"].exists
        }
        XCTAssertTrue(appeared, "Upload opens the library picker, not an Upload from list", file: file, line: line)
        XCTAssertFalse(buttons["upload-source-photos"].exists, "the source list is gone", file: file, line: line)
        return appeared
    }
}
