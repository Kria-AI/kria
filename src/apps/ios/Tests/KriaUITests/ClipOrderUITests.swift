import CoreGraphics
import XCTest

/// KRI-1591: the clip-order card. Under the draft message Kria shows the order the clips will play in as a numbered
/// strip; "Change order" opens a sheet to reorder them, "Use this order" sends the whole order as ONE turn.
/// KRIA_CHAT_CLIP_ORDER picks the server: "1" (4 clips), "many19" / "many40", "hidden" (the card is not shown),
/// "photos" (two pool photos between videos, in two story parts, pictures from the plan item's Visuals), "photos-empty"
/// (that read lists nothing) and "photos-fail-once" (its first read fails), "locked" (a video exists: read-only), "many7" / "many12" (a strip that scrolls), "unknown" (a newer server: unknown source, missing and extra keys), "two"
/// (an older draft carries a card too), "rebase" (the first drag is not applied as sent), "error" (the confirm closes
/// the approval with an `assistant_error` that carries the card), "lost" (the first confirm never gets an answer),
/// "reissue" ("I don’t want this plan" writes `approval_denied`; "Use this order" after it brings the create card back, KRI-1862),
/// "caps-off" (the switch is off). KRIA_CHAT_CLIP_ORDER_ECHO=1 makes the server say what a turn carried, as other
/// fixtures do, so a test can pin the wire; without it the transcript must not change at all.
///
/// Failure modes pinned here (the list lives in `ClipOrderTests`): no card / shown:false draws nothing; 19 and 40 clips
/// scroll without breaking the strip or the sheet; dragging then closing sends nothing; confirm sends exactly one
/// whole-order turn and a failed one retries with the same client event id; a rebased answer is just the server's
/// card; a locked card has no buttons; a tapped clip opens larger, and a clip whose original is gone says so without
/// crashing; no chat bubble appears for the drag or its answer; an `assistant_error` card is drawn; an older card
/// collapses; a newer server's card still reads.
@MainActor
final class ClipOrderUITests: XCTestCase {
    private func launch(mode: String, echo: Bool = false, extra: [String: String] = [:]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_CLIP_ORDER"] = mode
        if echo { app.launchEnvironment["KRIA_CHAT_CLIP_ORDER_ECHO"] = "1" }
        app.launchEnvironment["UI_TEST_REDUCE_MOTION"] = "1"
        for (key, value) in extra { app.launchEnvironment[key] = value }
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20))
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.buttons["drawer-new-chat"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 5), .completed)
        app.chooseFormat("montage")
        let send = app.buttons["Send clips"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        return app
    }

    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement { app.descendants(matching: .any)[id].firstMatch }

    /// The composer floats over the bottom of the conversation, so scroll until the element clears it.
    private func bringIntoView(_ target: XCUIElement, in app: XCUIApplication) {
        let conversation = element(app, "Conversation history")
        let composer = app.buttons["chat-send-message"]
        func isClearOfComposer() -> Bool { target.isHittable && (!composer.exists || target.frame.maxY <= composer.frame.minY) }
        for _ in 0..<8 where !isClearOfComposer() { conversation.swipeUp(velocity: .slow) }
        for _ in 0..<8 where !target.isHittable { conversation.swipeDown(velocity: .slow) }
        XCTAssertTrue(isClearOfComposer(), "\(target.identifier) must be on screen, above the composer")
    }

    private func tap(_ id: String, in app: XCUIApplication) {
        let button = app.buttons[id]
        XCTAssertTrue(button.waitForExistence(timeout: 10), id)
        bringIntoView(button, in: app)
        button.tap()
    }

    private func order(_ app: XCUIApplication, _ id: String = "clip-order-strip") -> [String] {
        (element(app, id).value as? String ?? "").split(separator: ",").map(String.init)
    }

    private func waitForStrip(_ app: XCUIApplication, count: Int? = nil) {
        XCTAssertTrue(element(app, "clip-order-strip").waitForExistence(timeout: 20), "the strip sits under the draft message")
        if let count { XCTAssertEqual(order(app).count, count) }
    }

    private func waitForOrder(_ app: XCUIApplication, _ expected: [String], timeout: TimeInterval = 15, _ message: String = "") {
        let predicate = NSPredicate(format: "value == %@", expected.joined(separator: ","))
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element(app, "clip-order-strip"))], timeout: timeout),
                       .completed, "strip order \(order(app)) != \(expected) \(message)")
    }

    /// Assistant messages are the "Kria: ..." texts; the drag and its answer must add none.
    private func assistantMessages(_ app: XCUIApplication) -> Int {
        app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Kria: '")).count
    }

    private func wait(_ format: String, on element: XCUIElement, timeout: TimeInterval = 10) -> Bool {
        XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: NSPredicate(format: format), object: element)], timeout: timeout) == .completed
    }

    private func echo(_ app: XCUIApplication) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "order[turn=")).firstMatch
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// Drags a row of the sheet's list by its reorder handle to the row `rows` places away.
    private func drag(_ app: XCUIApplication, row id: String, by rows: Int) {
        let row = element(app, "clip-order-row-\(id)")
        XCTAssertTrue(row.waitForExistence(timeout: 10), id)
        let handle = app.buttons["Reorder " + element(app, "clip-order-thumb-\(id)").label]
        XCTAssertTrue(handle.waitForExistence(timeout: 10), "the row's reorder handle")
        let from = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        from.press(forDuration: 0.4, thenDragTo: from.withOffset(CGVector(dx: 0, dy: CGFloat(rows) * 72)))
    }

    private func openSheet(_ app: XCUIApplication) {
        tap("clip-order-change", in: app)
        XCTAssertTrue(element(app, "clip-order-sheet").waitForExistence(timeout: 10))
    }

    // MARK: the flow

    func testStripThenSheetReorderConfirmsOneWholeOrderTurnAndAddsNoChatMessage() {
        let app = launch(mode: "1", echo: true)
        waitForStrip(app, count: 4)
        let ids = ["fixture-clip", "fixture-clip-2", "fixture-clip-3", "fixture-clip-4"]
        XCTAssertEqual(order(app), ids, "the decided order, in play order")
        XCTAssertEqual(element(app, "clip-order-header").label, "Clip order")
        XCTAssertEqual(element(app, "clip-order-count").label, "4 clips")
        XCTAssertEqual(element(app, "clip-order-tile-fixture-clip").label, "Clip 1, open preview")
        XCTAssertEqual(element(app, "clip-order-tile-fixture-clip").value as? String, "the map video", "the server's words are spoken, never shown")
        XCTAssertFalse(element(app, "clip-order-moved-fixture-clip").exists, "nothing moved yet")
        XCTAssertTrue(app.buttons["clip-order-change"].exists)
        XCTAssertTrue(app.buttons["clip-order-use"].exists)
        let before = assistantMessages(app)
        attach(app, "Strip")

        openSheet(app)
        XCTAssertEqual(element(app, "clip-order-sheet-count").label, "4 clips")
        XCTAssertEqual(order(app, "clip-order-sheet-list"), ids)
        for id in ids { XCTAssertTrue(element(app, "clip-order-row-\(id)").exists, id) }
        drag(app, row: "fixture-clip", by: 2)
        let reordered = order(app, "clip-order-sheet-list")
        XCTAssertEqual(reordered.count, 4)
        XCTAssertNotEqual(reordered, ids, "dragging a row moves it")
        attach(app, "Sheet after a drag")
        XCTAssertFalse(echo(app).exists, "dragging alone sends nothing")
        app.buttons["clip-order-sheet-use"].tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-sheet"), timeout: 10),
                      "confirming closes the sheet and returns to the chat")

        waitForOrder(app, reordered)
        let sent = echo(app)
        XCTAssertTrue(sent.waitForExistence(timeout: 10))
        XCTAssertTrue(sent.label.contains("turn=1 confirm=true"), sent.label)
        XCTAssertTrue(sent.label.contains("ids=" + reordered.joined(separator: "+")), "the whole order the creator saw: \(sent.label)")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "turn=2")).firstMatch.exists == false, "one turn")
        let movedTags = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'clip-order-moved-'"))
        XCTAssertGreaterThan(movedTags.count, 0, "the clips that moved say where they were, from the server's card")
        XCTAssertTrue(movedTags.firstMatch.label.hasPrefix("was "), movedTags.firstMatch.label)
        XCTAssertTrue(element(app, "clip-order-count").label.hasSuffix("moved"), "the header counts what moved")
        XCTAssertEqual(assistantMessages(app), before + 1, "only the fixture's echo is new: the drag adds no message of its own")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'clip_order_ops'")).count, 0, "the placeholder never shows")
        XCTAssertTrue(element(app, "direction-stage").exists, "the approval card is still there for \"Create\"")
        attach(app, "Strip after confirming")
    }

    func testConfirmingFromTheStripSendsTheWholeOrderAndLocksTheButton() {
        let app = launch(mode: "1", echo: true)
        waitForStrip(app, count: 4)
        tap("clip-order-use", in: app)
        let sent = echo(app)
        XCTAssertTrue(sent.waitForExistence(timeout: 10))
        XCTAssertTrue(sent.label.contains("turn=1 confirm=true retry=false ids=fixture-clip+fixture-clip-2+fixture-clip-3+fixture-clip-4"), sent.label)
        XCTAssertTrue(wait("label == 'Order confirmed'", on: element(app, "clip-order-receipt"), timeout: 10), "the confirm button becomes a receipt")
        XCTAssertFalse(app.buttons["clip-order-use"].exists)
        XCTAssertTrue(app.buttons["clip-order-change"].exists, "the order can still be edited")
    }

    func testClosingTheSheetWithoutConfirmingSendsNothing() {
        let app = launch(mode: "1", echo: true)
        waitForStrip(app, count: 4)
        let ids = order(app)
        openSheet(app)
        drag(app, row: "fixture-clip-4", by: -2)
        XCTAssertNotEqual(order(app, "clip-order-sheet-list"), ids)
        app.buttons["clip-order-sheet-close"].tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-sheet"), timeout: 10))
        XCTAssertEqual(order(app), ids, "the strip keeps the order the server holds")
        sleep(2)
        XCTAssertFalse(echo(app).exists, "nothing was sent")
        // The discarded drag does not come back: the sheet opens on the strip's order.
        openSheet(app)
        XCTAssertEqual(order(app, "clip-order-sheet-list"), ids)
    }

    func testPreviewOpensLargerAndAMissingOriginalSaysSoWithoutCrashing() {
        let app = launch(mode: "1", extra: ["KRIA_CHAT_CLIP_ORDER": "1"])
        waitForStrip(app, count: 4)
        openSheet(app)
        // This clip's original is on the phone (the fixture generates one): it plays larger.
        app.buttons["clip-order-thumb-fixture-clip"].tap()
        XCTAssertTrue(element(app, "clip-order-preview").waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "clip-preview-player-fixture-clip").waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "clip-preview-not-on-device").exists)
        attach(app, "Preview of a clip on this iPhone")
        element(app, "clip-order-preview").tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-preview"), timeout: 10), "a tap leaves")
        XCTAssertTrue(element(app, "clip-order-sheet").exists, "and returns to the sheet")
        // This one is gone from the phone: the poster and a short line, never blank.
        app.buttons["clip-order-thumb-fixture-clip-2"].tap()
        XCTAssertTrue(element(app, "clip-order-preview").waitForExistence(timeout: 10))
        let note = app.staticTexts["This clip isn’t on this iPhone"]
        XCTAssertTrue(note.waitForExistence(timeout: 10))
        attach(app, "Preview of a clip that is not on this iPhone")
        app.buttons["clip-order-preview-close"].tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-preview"), timeout: 10))
        XCTAssertTrue(element(app, "clip-order-sheet").exists)
    }

    func testTappingAClipInTheStripOpensItLargeAndCloseLeavesTheStripAlone() {
        let app = launch(mode: "1", echo: true)
        waitForStrip(app, count: 4)
        let tile = app.buttons["Clip 3, open preview"]
        XCTAssertTrue(tile.waitForExistence(timeout: 10), "each clip reads its position and says it opens a preview")
        bringIntoView(tile, in: app)
        tile.tap()
        XCTAssertTrue(element(app, "clip-order-preview").waitForExistence(timeout: 10))
        XCTAssertEqual(element(app, "clip-order-preview-caption").label, "Clip 3 of 4")
        XCTAssertTrue(element(app, "clip-preview-player-fixture-clip-3").exists || element(app, "clip-preview-not-on-device").waitForExistence(timeout: 10))
        attach(app, "Enlarged clip")
        app.buttons["clip-order-preview-close"].tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-preview"), timeout: 10))
        XCTAssertEqual(order(app), ["fixture-clip", "fixture-clip-2", "fixture-clip-3", "fixture-clip-4"], "looking at a clip changes nothing")
        XCTAssertFalse(echo(app).exists, "and sends nothing")
        XCTAssertTrue(app.buttons["clip-order-use"].exists)
    }

    func testAMovedClipSaysWhereItWasInTheStripAndInItsPreview() {
        let app = launch(mode: "1", echo: true)
        waitForStrip(app, count: 4)
        openSheet(app)
        drag(app, row: "fixture-clip", by: 2)
        let dragged = order(app, "clip-order-sheet-list")
        XCTAssertTrue(element(app, "clip-order-sheet-was-fixture-clip").exists, "the sheet names the place the dragged clip left")
        app.buttons["clip-order-sheet-use"].tap()
        waitForOrder(app, dragged)
        let was = element(app, "clip-order-moved-fixture-clip")
        XCTAssertTrue(was.waitForExistence(timeout: 10))
        XCTAssertEqual(was.label, "was 1st")
        XCTAssertLessThanOrEqual(was.frame.maxY, element(app, "clip-order-tiles").frame.maxY + 1, "the caption sits inside the scroller, not clipped below it")
        let tile = element(app, "clip-order-tile-fixture-clip")
        bringIntoView(tile, in: app)
        tile.tap()
        XCTAssertTrue(element(app, "clip-order-preview").waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "clip-order-preview-caption").label.hasSuffix("was 1st"), element(app, "clip-order-preview-caption").label)
    }

    // MARK: photos and story parts (KRI-1852)

    private static let photoA = "asset-d9627a79-b228-4db0-9cbb-201f6f921bb2"
    private static let photoB = "asset-5b1e0c3a-7d44-4f0e-9a21-3c6d8e2f9b77"

    /// The share of an element's pixels that have the single most common colour. The placeholder is one flat fill with
    /// a small glyph and label on it (most of the tile is that fill); a real photo has no colour that covers a third of
    /// it. Read from a screenshot because the picture itself is hidden from accessibility, so "no placeholder element"
    /// would also pass when nothing is drawn.
    private func dominantShare(_ element: XCUIElement, region: CGRect = CGRect(x: 0, y: 0, width: 1, height: 1)) -> Double {
        guard let whole = element.screenshot().image.cgImage else { return 1 }
        let crop = CGRect(x: region.minX * Double(whole.width), y: region.minY * Double(whole.height),
                          width: region.width * Double(whole.width), height: region.height * Double(whole.height))
        guard let image = whole.cropping(to: crop.integral) else { return 1 }
        let width = image.width, height = image.height
        var data = [UInt8](repeating: 0, count: width * height * 4)
        guard let context = CGContext(data: &data, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return 1 }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        var bins: [Int: Int] = [:]
        for index in stride(from: 0, to: data.count, by: 4) {
            let key = Int(data[index] >> 3) << 10 | Int(data[index + 1] >> 3) << 5 | Int(data[index + 2] >> 3)
            bins[key, default: 0] += 1
        }
        return Double(bins.values.max() ?? 0) / Double(width * height)
    }

    private func showsAPicture(_ element: XCUIElement, region: CGRect = CGRect(x: 0, y: 0, width: 1, height: 1)) -> Bool {
        dominantShare(element, region: region) < 0.5
    }

    private func waitForPicture(_ element: XCUIElement, _ what: String, region: CGRect = CGRect(x: 0, y: 0, width: 1, height: 1), timeout: TimeInterval = 20) {
        XCTAssertTrue(element.waitForExistence(timeout: 10), what)
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline, !showsAPicture(element, region: region) { Thread.sleep(forTimeInterval: 0.4) }
        let shot = XCTAttachment(screenshot: element.screenshot())
        shot.name = what
        shot.lifetime = .keepAlways
        add(shot)
        XCTAssertTrue(showsAPicture(element, region: region), "\(what) is still the placeholder (most common colour covers \(dominantShare(element, region: region)))")
    }

    func testAPhotoTileShowsItsPictureAndEachPartIsNamed() {
        let app = launch(mode: "photos")
        waitForStrip(app, count: 5)
        let tile = element(app, "clip-order-tile-\(Self.photoA)")
        XCTAssertEqual(tile.label, "Clip 2, photo, open preview", "a photo says it is one")
        XCTAssertEqual(element(app, "clip-order-tile-fixture-clip").label, "Clip 1, open preview", "a video reads as before")
        waitForPicture(tile, "the first photo tile")
        waitForPicture(element(app, "clip-order-tile-\(Self.photoB)"), "the second photo tile")
        XCTAssertEqual(tile.value as? String, "the lit stall", "the server's words, never the file name")
        XCTAssertEqual(element(app, "clip-order-part-fixture-clip").label, "Christmas market")
        XCTAssertFalse(element(app, "clip-order-part-\(Self.photoA)").exists, "the same part is named once")
        XCTAssertEqual(element(app, "clip-order-part-\(Self.photoB)").label, "The match")
        XCTAssertFalse(element(app, "clip-order-previews-failed").exists)
        XCTAssertEqual(order(app), ["fixture-clip", Self.photoA, Self.photoB, "fixture-clip-2", "fixture-clip-3"], "parts never reorder anything")
        attach(app, "Strip with photos and parts")
    }

    func testTheSheetAndTheLargePreviewShowThePhotoAndThePartNames() {
        let app = launch(mode: "photos")
        waitForStrip(app, count: 5)
        openSheet(app)
        waitForPicture(element(app, "clip-order-thumb-\(Self.photoA)"), "the photo's sheet thumbnail")
        XCTAssertEqual(element(app, "clip-order-sheet-part-fixture-clip").label, "Christmas market")
        XCTAssertFalse(element(app, "clip-order-sheet-part-\(Self.photoA)").exists)
        XCTAssertEqual(element(app, "clip-order-sheet-part-\(Self.photoB)").label, "The match")
        let row = element(app, "clip-order-row-\(Self.photoA)").label
        XCTAssertTrue(row.hasPrefix("the lit stall, position 2 of 5, Photo, Christmas market"), row)
        attach(app, "Sheet with photos and part names")
        app.buttons["clip-order-thumb-\(Self.photoA)"].tap()
        XCTAssertTrue(element(app, "clip-order-preview").waitForExistence(timeout: 10))
        waitForPicture(element(app, "clip-preview-player-\(Self.photoA)"), "the large preview (its middle, clear of the dimmed sheet around it)", region: CGRect(x: 0.15, y: 0.2, width: 0.7, height: 0.5))
        XCTAssertFalse(element(app, "clip-preview-not-on-device").exists, "a photo has no video to be missing")
        XCTAssertEqual(element(app, "clip-order-preview-caption").label, "Clip 2 of 5 · Christmas market")
        attach(app, "Large preview of a photo")
    }

    func testWhenTheVisualsReadListsNothingTheTilesStayPlaceholdersAndSayNothingFalse() {
        let app = launch(mode: "photos-empty")
        waitForStrip(app, count: 5)
        let tile = element(app, "clip-order-tile-\(Self.photoA)")
        XCTAssertTrue(tile.waitForExistence(timeout: 10))
        sleep(3)
        let flat = dominantShare(tile)
        XCTAssertFalse(showsAPicture(tile), "with no picture on hand the tile is the placeholder (this is also the check's negative control): \(flat)")
        XCTAssertGreaterThan(flat, 0.7, "the placeholder is one flat fill, well clear of the 0.5 picture threshold")
        XCTAssertEqual(tile.label, "Clip 2, photo, open preview", "still a photo, still named")
        XCTAssertFalse(element(app, "clip-order-previews-failed").exists, "a photo the pool no longer lists is not a failed read")
        XCTAssertEqual(element(app, "clip-order-part-fixture-clip").label, "Christmas market", "parts do not need pictures")
        attach(app, "Photos without pictures")
    }

    func testAFailedVisualsReadSaysSoAndTryAgainBringsThePictures() {
        let app = launch(mode: "photos-fail-once")
        waitForStrip(app, count: 5)
        let notice = element(app, "clip-order-previews-failed")
        XCTAssertTrue(notice.waitForExistence(timeout: 15), "the creator is told the previews did not load")
        XCTAssertTrue(app.staticTexts["Some previews didn’t load."].exists)
        XCTAssertFalse(showsAPicture(element(app, "clip-order-tile-\(Self.photoA)")))
        attach(app, "Previews failed")
        sleep(9) // the fixture answers every read from its first 8 seconds with an error
        let retry = app.buttons["clip-order-previews-failed-retry"]
        XCTAssertTrue(retry.waitForExistence(timeout: 5))
        bringIntoView(retry, in: app)
        retry.tap()
        waitForPicture(element(app, "clip-order-tile-\(Self.photoA)"), "the photo after Try again")
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-previews-failed"), timeout: 10))
    }

    func testPhotosAndPartNamesAtTheLargestTextSize() {
        let app = launch(mode: "photos", extra: ["UI_TEST_DYNAMIC_TYPE_SIZE": "accessibility5"])
        waitForStrip(app, count: 5)
        let strip = element(app, "clip-order-tiles")
        bringIntoView(strip, in: app)
        let caption = element(app, "clip-order-part-fixture-clip")
        XCTAssertTrue(caption.waitForExistence(timeout: 10))
        let tile = element(app, "clip-order-tile-fixture-clip")
        XCTAssertLessThanOrEqual(caption.frame.maxY, tile.frame.minY + 1, "the part name sits above its tiles, not over them")
        XCTAssertLessThanOrEqual(caption.frame.maxY, strip.frame.maxY + 1)
        let photo = element(app, "clip-order-tile-\(Self.photoA)")
        for _ in 0..<6 where !photo.isHittable { strip.swipeLeft() }
        waitForPicture(photo, "the photo tile at the largest text")
        attach(app, "Photos and parts at the largest text")
    }

    // MARK: sizes

    func testTwelveClipsScrollWithTheNextOnePeekingAndCloseKeepsTheScrollPlace() {
        let app = launch(mode: "many12")
        waitForStrip(app, count: 12)
        let strip = element(app, "clip-order-tiles")
        bringIntoView(strip, in: app)
        let fifth = element(app, "clip-order-tile-clip-5")
        XCTAssertTrue(fifth.waitForExistence(timeout: 10))
        XCTAssertLessThan(fifth.frame.minX, strip.frame.maxX, "the fifth clip starts inside the strip")
        XCTAssertGreaterThan(fifth.frame.maxX, strip.frame.maxX, "and runs past its edge: the next clip peeks")
        attach(app, "Strip with the next clip peeking")
        let last = element(app, "clip-order-tile-clip-12")
        for _ in 0..<12 where !last.isHittable { strip.swipeLeft() }
        XCTAssertTrue(last.isHittable, "the twelfth clip is reachable")
        XCTAssertFalse(element(app, "clip-order-tile-clip-1").isHittable, "the strip really scrolled")
        attach(app, "Strip scrolled to the end")
        let before = last.frame.minX
        XCTAssertEqual(last.label, "Clip 12, open preview")
        last.tap()
        XCTAssertEqual(element(app, "clip-order-preview-caption").label, "Clip 12 of 12")
        app.buttons["clip-order-preview-close"].tap()
        XCTAssertTrue(wait("exists == false", on: element(app, "clip-order-preview"), timeout: 10))
        XCTAssertEqual(last.frame.minX, before, accuracy: 1, "the strip is where it was")
    }

    func testNineteenClipsScrollInTheStripAndTheSheet() {
        let app = launch(mode: "many19", echo: true)
        waitForStrip(app, count: 19)
        XCTAssertEqual(element(app, "clip-order-count").label, "19 clips")
        XCTAssertFalse(element(app, "clip-order-overflow").exists, "every clip is in the scroller, none is summarised")
        let strip = element(app, "clip-order-tiles")
        let lastTile = element(app, "clip-order-tile-clip-19")
        for _ in 0..<12 where !lastTile.isHittable { strip.swipeLeft() }
        XCTAssertTrue(lastTile.isHittable, "the last of 19 clips is reachable by scrolling the strip")
        openSheet(app)
        XCTAssertEqual(element(app, "clip-order-sheet-count").label, "19 clips")
        let list = element(app, "clip-order-sheet-list")
        let last = element(app, "clip-order-row-clip-19")
        for _ in 0..<8 where !last.isHittable { list.swipeUp() }
        XCTAssertTrue(last.isHittable, "the last of 19 rows is reachable by scrolling")
        XCTAssertTrue(app.buttons["clip-order-sheet-use"].isHittable, "the confirm button stays pinned")
        app.buttons["clip-order-sheet-use"].tap()
        let sent = echo(app)
        XCTAssertTrue(sent.waitForExistence(timeout: 10))
        XCTAssertEqual(sent.label.components(separatedBy: "+").count, 19, "all 19 clips go back, in order: \(sent.label)")
    }

    func testFortyClipsAtTheLargestTextKeepTheStripAndSheetUsable() {
        let app = launch(mode: "many40", echo: true, extra: ["UI_TEST_DYNAMIC_TYPE_SIZE": "accessibility5"])
        waitForStrip(app, count: 40)
        XCTAssertEqual(element(app, "clip-order-count").label, "40 clips")
        XCTAssertTrue(app.buttons["clip-order-use"].exists)
        openSheet(app)
        XCTAssertEqual(element(app, "clip-order-sheet-count").label, "40 clips")
        let list = element(app, "clip-order-sheet-list")
        let last = element(app, "clip-order-row-clip-40")
        for _ in 0..<20 where !last.isHittable { list.swipeUp() }
        XCTAssertTrue(last.isHittable)
        attach(app, "40 clips")
        app.buttons["clip-order-sheet-use"].tap()
        XCTAssertTrue(echo(app).waitForExistence(timeout: 10))
        XCTAssertEqual(echo(app).label.components(separatedBy: "+").count, 40)
    }

    // MARK: server answers

    func testARebasedAnswerShowsTheServersCardWithoutAnError() {
        let app = launch(mode: "rebase", echo: true)
        waitForStrip(app, count: 4)
        let ids = order(app)
        openSheet(app)
        drag(app, row: "fixture-clip", by: 2)
        let dragged = order(app, "clip-order-sheet-list")
        XCTAssertNotEqual(dragged, ids)
        app.buttons["clip-order-sheet-use"].tap()
        XCTAssertTrue(echo(app).waitForExistence(timeout: 10))
        waitForOrder(app, ids, timeout: 15, "the server did not apply the list as sent: its card is the truth")
        XCTAssertFalse(element(app, "clip-order-failed").exists, "a rebase is not an error")
        let notice = element(app, "clip-order-notice")
        XCTAssertTrue(notice.waitForExistence(timeout: 10), "it is a slate notice that nothing broke")
        XCTAssertEqual(notice.label, "The order changed while you were editing. Your move was applied on top.")
        XCTAssertTrue(app.buttons["clip-order-use"].exists, "the creator can still confirm what they now see")
        attach(app, "Order moved notice")
    }

    func testALostConfirmKeepsTheLocalOrderAndRetriesTheSameRequest() {
        let app = launch(mode: "lost", echo: true)
        waitForStrip(app, count: 4)
        openSheet(app)
        drag(app, row: "fixture-clip", by: 2)
        let dragged = order(app, "clip-order-sheet-list")
        app.buttons["clip-order-sheet-use"].tap()
        XCTAssertTrue(element(app, "clip-order-failed").waitForExistence(timeout: 15), "the creator is told, with the way to retry")
        XCTAssertEqual(order(app), dragged, "the local order stays")
        XCTAssertFalse(echo(app).exists)
        attach(app, "Send failed")
        let retry = app.buttons["clip-order-use"]
        XCTAssertEqual(retry.label, "Try again")
        retry.tap()
        let sent = echo(app)
        XCTAssertTrue(sent.waitForExistence(timeout: 15), "the retry reached the server (a changed body under the same id would be a 409)")
        XCTAssertTrue(sent.label.contains("retry=true"), "the same client event id: \(sent.label)")
        XCTAssertTrue(sent.label.contains("ids=" + dragged.joined(separator: "+")), sent.label)
        XCTAssertFalse(element(app, "clip-order-failed").exists)
    }

    func testAnApprovalClosedOverAnOrderChangeShowsItsMessageAndTheCard() {
        let app = launch(mode: "error")
        waitForStrip(app, count: 4)
        tap("clip-order-use", in: app)
        let message = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "so I cancelled it")).firstMatch
        XCTAssertTrue(message.waitForExistence(timeout: 15), "the message says what happened")
        XCTAssertTrue(element(app, "clip-order-strip").exists, "and the card is drawn, under it")
        XCTAssertFalse(element(app, "clip-order-failed").exists, "no error text on the card")
    }

    // MARK: after "I don’t want this plan" (KRI-1862)

    /// Prod thread d4b205f9: "Change direction" (now "I don’t want this plan") closed the create card, then "Use this
    /// order" answered with a strip and nothing else, no way left to make the video. Now the confirm brings the same card
    /// back.
    func testUseThisOrderAfterChangeDirectionBringsTheCreateCardBack() {
        let app = launch(mode: "reissue")
        waitForStrip(app, count: 4)
        let stage = element(app, "direction-stage")
        XCTAssertTrue(stage.waitForExistence(timeout: 20))
        // Found by its words: "direction-stage" is not a container element, so its identifier covers every control inside.
        let change = app.buttons["I don’t want this plan"].firstMatch
        XCTAssertTrue(change.waitForExistence(timeout: 5), "the deny button says what it does (U1)")
        bringIntoView(change, in: app)
        change.tap()
        XCTAssertTrue(wait("exists == false", on: stage, timeout: 10), "\"I don’t want this plan\" closes the create card")
        attach(app, "After I don’t want this plan")
        tap("clip-order-use", in: app)
        XCTAssertTrue(wait("label == 'Order confirmed'", on: element(app, "clip-order-receipt"), timeout: 10))
        XCTAssertTrue(stage.waitForExistence(timeout: 20), "\"Use this order\" brings the create card back")
        XCTAssertTrue(app.buttons["Create this video"].waitForExistence(timeout: 5), "with its button to make the video")
        attach(app, "The create card is back")
    }

    /// KRI-1862 follow-up: "I don’t want this plan" leaves "Plan hidden" with Undo in the card's place; Undo brings the
    /// same card back with its button, and the line goes once it is back.
    func testUndoAfterIDontWantThisPlanBringsTheCreateCardBack() {
        let app = launch(mode: "reissue")
        waitForStrip(app, count: 4)
        let stage = element(app, "direction-stage")
        XCTAssertTrue(stage.waitForExistence(timeout: 20))
        let change = app.buttons["I don’t want this plan"].firstMatch
        XCTAssertTrue(change.waitForExistence(timeout: 5))
        bringIntoView(change, in: app)
        change.tap()
        XCTAssertTrue(wait("exists == false", on: stage, timeout: 10), "the create card closes")
        let hidden = element(app, "plan-hidden")
        XCTAssertTrue(hidden.waitForExistence(timeout: 10), "one line takes its place")
        XCTAssertTrue(app.staticTexts["Plan hidden"].exists)
        let undo = app.buttons["plan-hidden-undo"]
        XCTAssertTrue(undo.exists)
        XCTAssertEqual(undo.label, "Undo")
        attach(app, "Plan hidden with Undo")
        tapUndo(in: app)
        XCTAssertTrue(stage.waitForExistence(timeout: 20), "Undo brings the create card back")
        XCTAssertTrue(app.buttons["Create this video"].waitForExistence(timeout: 5), "with its button to make the video")
        XCTAssertTrue(wait("exists == false", on: hidden, timeout: 5), "and the line goes")
        attach(app, "The create card is back after Undo")
    }

    /// KRI-1862 review follow-up: leaving the chat and coming back keeps the way back to the hidden plan (the line is
    /// read from the thread's events, not only from the screen), and Undo there brings the same card back.
    func testAHiddenPlanCanStillComeBackAfterLeavingAndReopeningTheChat() {
        let app = launch(mode: "reissue")
        hidePlan(in: app)
        app.buttons["workspace-menu-toggle"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 20), "another chat is open")
        XCTAssertFalse(element(app, "plan-hidden").exists)
        app.buttons["workspace-menu-toggle"].tap()
        // The drawer names an unnamed chat "Untitled video" (`ProjectSummary.workspaceTitle`); the chat that is open now is
        // the selected row, so the hidden plan's chat is the unselected one. Match the start of the label: each row also has
        // a "Project actions for Untitled video" menu, which opens no chat.
        let row = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@ AND isSelected == false", "Untitled video")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10))
        row.tap()
        XCTAssertTrue(app.buttons["drawer-new-chat"].waitForNonExistence(timeout: 5))
        let hidden = element(app, "plan-hidden")
        XCTAssertTrue(hidden.waitForExistence(timeout: 20), "the reopened chat still offers the hidden plan")
        attach(app, "Plan hidden after reopening the chat")
        tapUndo(in: app)
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 20), "Undo brings the create card back")
        XCTAssertTrue(app.buttons["Create this video"].waitForExistence(timeout: 5))
        XCTAssertTrue(wait("exists == false", on: hidden, timeout: 5))
    }

    /// KRI-1862 review follow-up: Undo's answer is lost after the server applied it. The creator can tap Undo again
    /// (or the next refresh shows the card): the same plan comes back once, with no new turn.
    func testALostUndoAnswerStillBringsTheSamePlanBackOnce() {
        let app = launch(mode: "reissue", extra: ["KRIA_CHAT_UNDO_LOST": "1"])
        let hidden = hidePlan(in: app)
        let undo = app.buttons["plan-hidden-undo"]
        tapUndo(in: app)
        // The card adds the reason after this sentence, so match its start.
        let notBack = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria couldn’t bring the plan back. Try again.")).firstMatch
        let stage = element(app, "direction-stage")
        if !stage.waitForExistence(timeout: 10) {
            XCTAssertTrue(notBack.waitForExistence(timeout: 10),
                          "a lost answer says so, and Undo stays")
            attach(app, "Undo answer lost")
            XCTAssertTrue(wait("enabled == true", on: undo, timeout: 10))
            bringIntoView(undo, in: app)
            undo.tap()
        }
        XCTAssertTrue(stage.waitForExistence(timeout: 20), "the same card comes back")
        XCTAssertTrue(app.buttons["Create this video"].waitForExistence(timeout: 5))
        XCTAssertTrue(wait("exists == false", on: hidden, timeout: 5))
        // `direction-stage` is on the card's container, so SwiftUI also gives it to each control inside: count the card's own
        // button instead, of which each create card has exactly one.
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "label == %@", "Create this video")).count, 1, "one card, not two")
        XCTAssertTrue(notBack.waitForNonExistence(timeout: 5),
                      "the card is back, so nothing on screen may still say it could not come back")
        attach(app, "The create card is back after a lost Undo answer")
    }

    /// KRI-1862 self-review: Undo's request can fail long after a refresh has brought the card back (a timeout). The card
    /// is there, so nothing may say it could not come back.
    func testAnUndoThatFailsAfterTheCardIsBackSaysNothing() {
        let app = launch(mode: "reissue", extra: ["KRIA_CHAT_UNDO_LOST": "late"])
        let hidden = hidePlan(in: app)
        tapUndo(in: app)
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 14), "a refresh brings the card while Undo waits")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Kria couldn’t bring the plan back.")).firstMatch
            .waitForExistence(timeout: 16), "the late failure has nothing left to say")
        XCTAssertFalse(hidden.exists)
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "label == %@", "Create this video")).count, 1)
    }

    /// KRI-1862 self-review: a new message asks past the hidden plan, so the line goes with Send. A refresh that runs while
    /// the message still has no answer must not bring its Undo back: the server would refuse it.
    func testANewMessageTakesThePlanHiddenLineAwayForGood() {
        let app = launch(mode: "reissue", extra: ["KRIA_CHAT_SEND_DELAY": "12"])
        let hidden = hidePlan(in: app)
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 5))
        composer.tap()
        composer.typeText("Make it slower")
        let send = app.buttons["Send message"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        XCTAssertTrue(wait("exists == false", on: hidden, timeout: 3), "the line goes with Send")
        // An idle chat refreshes at most 8 s apart, so at least one refresh falls inside this window, before the answer.
        XCTAssertFalse(hidden.waitForExistence(timeout: 10), "a refresh before the answer must not bring Undo back")
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 20), "the message gets its own create card")
        XCTAssertFalse(hidden.exists)
    }

    /// Undo waits for the deny to finish its refresh (it is off for that moment), so wait for it before the tap.
    private func tapUndo(in app: XCUIApplication) {
        let undo = app.buttons["plan-hidden-undo"]
        bringIntoView(undo, in: app)
        XCTAssertTrue(wait("enabled == true", on: undo, timeout: 10))
        undo.tap()
    }

    @discardableResult
    private func hidePlan(in app: XCUIApplication) -> XCUIElement {
        waitForStrip(app, count: 4)
        let stage = element(app, "direction-stage")
        XCTAssertTrue(stage.waitForExistence(timeout: 20))
        let change = app.buttons["I don’t want this plan"].firstMatch
        XCTAssertTrue(change.waitForExistence(timeout: 5))
        bringIntoView(change, in: app)
        change.tap()
        XCTAssertTrue(wait("exists == false", on: stage, timeout: 10), "the create card closes")
        let hidden = element(app, "plan-hidden")
        XCTAssertTrue(hidden.waitForExistence(timeout: 10))
        return hidden
    }

    /// The two buttons never race: while "Use this order" is on its way "I don’t want this plan" waits, and while a decision
    /// on the create card is on its way the strip's buttons wait.
    func testChangeDirectionAndTheOrderButtonsWaitForEachOther() {
        let app = launch(mode: "reissue", extra: ["KRIA_CHAT_SEND_DELAY": "4", "KRIA_CHAT_DECIDE_DELAY": "4"])
        waitForStrip(app, count: 4)
        let stage = element(app, "direction-stage")
        XCTAssertTrue(stage.waitForExistence(timeout: 20))
        let change = app.buttons["I don’t want this plan"].firstMatch
        XCTAssertTrue(change.isEnabled)
        tap("clip-order-use", in: app)
        XCTAssertTrue(wait("enabled == false", on: change, timeout: 3), "a deny waits while the order is on its way")
        XCTAssertTrue(wait("label == 'Order confirmed'", on: element(app, "clip-order-receipt"), timeout: 15))
        XCTAssertTrue(wait("enabled == true", on: change, timeout: 10), "and can be sent once the order is saved")

        let edit = app.buttons["clip-order-change"]
        XCTAssertTrue(edit.isEnabled)
        bringIntoView(change, in: app)
        change.tap()
        XCTAssertTrue(wait("enabled == false", on: edit, timeout: 3), "the strip waits while the decision is on its way")
        attach(app, "Strip while the decision is sent")
        XCTAssertTrue(wait("exists == false", on: stage, timeout: 15))
        XCTAssertTrue(wait("enabled == true", on: edit, timeout: 10), "and is back once the card is closed")
    }

    // MARK: other states

    func testNoStripWhenTheCardIsNotShown() {
        let app = launch(mode: "hidden")
        XCTAssertTrue(element(app, "direction-stage").waitForExistence(timeout: 20), "the approval card still shows")
        XCTAssertFalse(element(app, "clip-order-strip").exists)
        XCTAssertFalse(app.buttons["clip-order-change"].exists)
    }

    func testALockedCardIsReadOnly() {
        let app = launch(mode: "locked")
        waitForStrip(app, count: 4)
        XCTAssertFalse(app.buttons["clip-order-change"].exists, "a video exists: the timeline owns the order")
        XCTAssertFalse(app.buttons["clip-order-use"].exists)
        XCTAssertEqual(element(app, "clip-order-readonly").label, "The order that plays")
    }

    func testTheSwitchBeingOffMakesTheStripReadOnly() {
        let app = launch(mode: "caps-off")
        waitForStrip(app, count: 4)
        XCTAssertFalse(app.buttons["clip-order-use"].exists, "a confirm would not be taken")
    }

    func testOlderCardsDrawNothing() {
        let app = launch(mode: "two")
        waitForStrip(app, count: 4)
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "clip-order-strip").count, 1, "one live strip")
    }

    func testANewerServersCardStillReads() {
        let app = launch(mode: "unknown", echo: true)
        waitForStrip(app, count: 4)
        XCTAssertTrue(element(app, "clip-order-card-fixture-clip-2").exists, "an unknown source and extra keys draw like any clip")
        tap("clip-order-use", in: app)
        XCTAssertTrue(echo(app).waitForExistence(timeout: 10))
    }

    func testLabelsAreTheServersWordsNeverAnIdentifier() {
        let app = launch(mode: "1")
        waitForStrip(app, count: 4)
        func assertNoIdentifiers() {
            let texts = app.staticTexts.matching(NSPredicate(format: "identifier BEGINSWITH 'clip-order-'")).allElementsBoundByIndex.map(\.label)
            XCTAssertFalse(texts.isEmpty)
            for text in texts {
                XCTAssertFalse(text.contains("fixture-clip"), "an id on screen: \(text)")
                XCTAssertNil(text.range(of: #"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"#, options: .regularExpression), "a UUID on screen: \(text)")
                XCTAssertNil(text.range(of: #"\.(mp4|mov)$"#, options: .regularExpression), "a file name on screen: \(text)")
            }
        }
        assertNoIdentifiers()
        XCTAssertEqual(element(app, "clip-order-tile-fixture-clip-3").label, "Clip 3, open preview")
        XCTAssertEqual(element(app, "clip-order-tile-fixture-clip-3").value as? String, "the sunset")
        openSheet(app)
        XCTAssertTrue(element(app, "clip-order-row-fixture-clip-3").label.hasPrefix("the sunset, position 3 of 4"))
        assertNoIdentifiers()
    }
}
