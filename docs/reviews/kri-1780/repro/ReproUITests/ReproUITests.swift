import XCTest

final class ReproUITests: XCTestCase {
    override func setUp() { continueAfterFailure = false }

    private func run(_ variant: String) {
        let app = XCUIApplication()
        app.launchArguments = ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL", "-variant", variant]
        app.launch()
        let make = app.buttons["make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        for _ in 0..<6 where !make.isHittable { app.swipeUp() }
        app.buttons["idea-1"].tap()
        for _ in 0..<6 where !make.isHittable { app.swipeUp() }
        let shot = XCTAttachment(screenshot: app.screenshot()); shot.lifetime = .keepAlways; add(shot)
        XCTAssertTrue(make.isHittable, "\(variant): Make reached")
    }

    /// Send with the tall card on screen: the new message and the card's end stay drawn, sampled for 3 s.
    private func send(_ variant: String) {
        let app = XCUIApplication()
        app.launchArguments = ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL", "-variant", variant]
        app.launch()
        let make = app.buttons["make"]
        XCTAssertTrue(make.waitForExistence(timeout: 10))
        for _ in 0..<6 where !make.isHittable { app.swipeUp() }
        Thread.sleep(forTimeInterval: 1)
        app.buttons["send"].tap()
        let message = app.staticTexts["user2"], notNow = app.buttons["not-now"]
        var misses: [String] = []
        for i in 0..<15 {
            Thread.sleep(forTimeInterval: 0.2)
            if !message.isHittable { misses.append("\(i): message") }
            if !notNow.exists { misses.append("\(i): card") }
        }
        let shot = XCTAttachment(screenshot: app.screenshot()); shot.lifetime = .keepAlways; add(shot)
        XCTAssertTrue(misses.isEmpty, "\(variant): \(misses)")
    }

    func testSendMain() { send("main") }
    func testSendHybrid() { send("hybrid") }
    func testMain() { run("main") }
    func testFixed() { run("fixed") }
    func testIds() { run("ids") }
    func testAnchor() { run("anchor") }
    func testVstack() { run("vstack") }
    func testSplit() { run("split") }
    func testNoposition() { run("noposition") }
    func testComp() { run("comp") }
    func testComp2() { run("comp2") }
    func testHybrid() { run("hybrid") }
    func testBlock() { run("block") }
    func testSendBlock() { send("block") }
}
