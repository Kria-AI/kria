import XCTest

/// Performance benchmarks for launch, screen-open, scrolling and the gallery. Run through `scripts/ios/bench.sh`
/// (optimized build, no coverage), not the Kria scheme: Debug numbers say nothing about the shipped app.
///
/// The app is the real app against the offline fixtures; `PerfFixture` (Debug builds) supplies a slow network
/// (`KRIA_FIXTURE_LATENCY_MS`), a large account (`KRIA_CHAT_SEED_THREADS`, `KRIA_CHAT_LONG_HISTORY`, `KRIA_GALLERY_ITEMS`)
/// and an expired session. Intervals come from the app's own signposts (`Perf`, subsystem `com.kria.app`).
///
/// `TEST_RUNNER_KRIA_PERF_ITERATIONS=10` (set by `bench.sh --iterations`) sets how many times each test measures.
@MainActor
final class PerfUITests: XCTestCase {
    private static let subsystem = "com.kria.app"
    private static let category = "perf"

    private var iterations: Int {
        Int(ProcessInfo.processInfo.environment["KRIA_PERF_ITERATIONS"] ?? "") ?? 5
    }

    private var options: XCTMeasureOptions {
        let options = XCTMeasureOptions()
        options.iterationCount = iterations
        return options
    }

    private func interval(_ name: String) -> XCTOSSignpostMetric {
        XCTOSSignpostMetric(subsystem: Self.subsystem, category: Self.category, name: name)
    }

    /// A launch-ready app: a realistic account (60 chats of 200 messages), a slow network and a warm disk cache.
    private func makeApp(reset: Bool = false, _ environment: [String: String] = [:]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"] + (reset ? ["-perf-reset"] : [])
        // The network model is an assumption (default: a good connection, 150 ms per response and 30 ms of server work
        // on the full chat read; the real handler measured ~2 ms). Change it per run without a rebuild:
        // `TEST_RUNNER_KRIA_PERF_LATENCY_MS=400 TEST_RUNNER_KRIA_PERF_FULL_PROJECTION_MS=30 scripts/ios/bench.sh ...`.
        let runner = ProcessInfo.processInfo.environment
        var base: [String: String] = [
            "KRIA_CHAT_CREATION_FLOW": "v2",
            "KRIA_FIXTURE_LATENCY_MS": runner["KRIA_PERF_LATENCY_MS"] ?? "150",
            "KRIA_FIXTURE_FULL_PROJECTION_MS": runner["KRIA_PERF_FULL_PROJECTION_MS"] ?? "30",
            "KRIA_CHAT_SEED_THREADS": "60",
            "KRIA_CHAT_LONG_HISTORY": "200",
            "KRIA_PERF_DISK_STORE": "1",
            "KRIA_PERF_COUNTERS": "1",
            // Measured as UIKit ships it: the UI-test animation guard does a little work on every animation (KRI-1604).
            "UI_TEST_ANIMATION_START_GUARD": "off",
        ]
        base.merge(environment) { _, override in override }
        app.launchEnvironment = base
        return app
    }

    private func transcriptRows(_ app: XCUIApplication) -> XCUIElementQuery {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'chat-message-'"))
    }

    private func waitForTranscript(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(transcriptRows(app).firstMatch.waitForExistence(timeout: 30), "The transcript never appeared", file: file, line: line)
    }

    /// One launch that fills the on-disk chat list, so the measured launches start with a populated cache.
    private func warmCache(_ environment: [String: String] = [:]) {
        let app = makeApp(reset: true, environment)
        app.launch()
        waitForTranscript(app)
        // The transcript cache writes a second after the last change; killing the app sooner would lose it.
        RunLoop.current.run(until: Date().addingTimeInterval(2.5))
        app.terminate()
    }

    /// Sums of `perf-counters` readings, so a counter can be reported per iteration.
    private struct CounterBook {
        private(set) var totals: [String: Int] = [:]
        private(set) var samples = 0
        mutating func add(_ reading: [String: Int]) {
            for (key, value) in reading { totals[key, default: 0] += value }
            samples += 1
        }
        /// `PERF <test> key=average ...` for the keys `prefixes` select: requests per route, rebuilds, fetches.
        /// `always` names keys printed even when they never ticked: a counter that is absent from a result reads as
        /// "not measured" to `zero_wait_gates.py`, and a gate that wants zero needs the zero written down.
        func report(_ test: String, prefixes: [String], always: [String] = []) {
            guard samples > 0 else { return }
            var totals = totals
            for key in always where totals[key] == nil { totals[key] = 0 }
            let pairs = totals.filter { entry in always.contains(entry.key) || prefixes.contains { entry.key.hasPrefix($0) } }
                .sorted { $0.key < $1.key }
                .map { "\($0.key.replacingOccurrences(of: " ", with: "_"))=\(String(format: "%.2f", Double($0.value) / Double(samples)))" }
            print("PERF \(test) \(pairs.joined(separator: " "))")
        }
    }

    private func counters(_ app: XCUIApplication) -> [String: Int] {
        let probe = app.staticTexts["perf-counters"]
        guard probe.waitForExistence(timeout: 5) else { return [:] }
        var result: [String: Int] = [:]
        for line in probe.label.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1)
            if parts.count == 2, let value = Int(parts[1]) { result[String(parts[0])] = value }
        }
        return result
    }

    // MARK: Launch

    /// Process start to responsive, as the system measures it.
    func testColdLaunch() {
        warmCache()
        let app = makeApp()
        measure(metrics: [XCTApplicationLaunchMetric(waitUntilResponsive: true)], options: options) {
            app.launch()
            app.terminate()
        }
    }

    /// App start until a transcript row is on screen, with the chat list cached and the network slow.
    func testLaunchToTranscript() {
        warmCache()
        var book = CounterBook()
        measure(metrics: [interval("launch.toTranscript"), interval("launch.toPixels"), interval("launch.init"), interval("appmodel.init")], options: options) {
            let app = makeApp()
            app.launch()
            waitForTranscript(app)
            // The requests the launch makes, including the ones that run alongside the transcript.
            RunLoop.current.run(until: Date().addingTimeInterval(2))
            book.add(counters(app))
            app.terminate()
        }
        book.report("testLaunchToTranscript", prefixes: ["net ", "auth ", "fullread ", "t ", "fixture "])
    }

    /// The same launch after the access token has expired: every first request 401s and waits for a refresh.
    func testLaunchExpiredToken() {
        let environment = ["KRIA_FIXTURE_EXPIRED_TOKEN": "1"]
        warmCache(environment)
        var book = CounterBook()
        measure(metrics: [interval("launch.toTranscript"), interval("launch.toPixels")], options: options) {
            let app = makeApp(environment)
            app.launch()
            waitForTranscript(app)
            RunLoop.current.run(until: Date().addingTimeInterval(2))
            book.add(counters(app))
            app.terminate()
        }
        book.report("testLaunchExpiredToken", prefixes: ["net ", "auth ", "fullread ", "t ", "fixture "])
    }

    // MARK: Zero-wait baseline (KRI-1673)

    /// What every zero-wait scenario reports besides its own counters: main-thread stalls, and what the fixture
    /// server answered (a run full of refused or dropped requests measured nothing).
    private static let commonPrefixes = ["main.stalls250", "main.maxStallMs", "http "]
    private static let commonAlways = ["main.stalls250", "http 5xx", "http dropped"]

    /// One launch's reading for the launch scenarios: the app's counters plus `transcriptMs`, milliseconds from
    /// process start to the first transcript state (-1 when no transcript appeared).
    private func launchReading(_ app: XCUIApplication, transcriptShown: Bool) -> [String: Int] {
        var reading = counters(app)
        reading["transcriptMs"] = transcriptShown ? (reading["t transcript.visible"] ?? -1) : -1
        reading["transcript.shown"] = transcriptShown ? 1 : 0
        return reading
    }

    private static let launchPrefixes = ["net ", "workspace.", "transcript", "capabilities."] + commonPrefixes
    private static let launchAlways = ["workspace.recovery.shown", "workspace.loading.shown", "transcriptMs", "transcript.shown"] + commonAlways

    /// A warm launch (chat list and transcript on disk) while the capabilities read takes ten seconds: how long until
    /// the transcript is on screen, and whether the creator was shown "Your workspace couldn’t open." or the loading
    /// screen meanwhile. Then the same launch with no connection at all, and a first launch (nothing on disk) with
    /// the slow read, each once.
    func testColdLaunchCapabilitiesSlow() {
        let slow = ["KRIA_FIXTURE_CAPABILITIES_DELAY_MS": "10000"]
        warmCache()
        var book = CounterBook()
        measure(metrics: [interval("launch.toTranscript"), interval("launch.toPixels")], options: options) {
            let app = makeApp(slow)
            app.launch()
            let shown = transcriptRows(app).firstMatch.waitForExistence(timeout: 30)
            XCTAssertTrue(shown, "The transcript never appeared")
            var reading = launchReading(app, transcriptShown: shown)
            reading["capabilities.delayMs"] = 10_000
            book.add(reading)
            app.terminate()
        }
        book.report("testColdLaunchCapabilitiesSlow", prefixes: Self.launchPrefixes, always: Self.launchAlways)

        func once(_ prefix: String, _ app: XCUIApplication) {
            app.launch()
            var variant = CounterBook()
            variant.add(launchReading(app, transcriptShown: transcriptRows(app).firstMatch.waitForExistence(timeout: 30))
                .reduce(into: [:]) { $0[prefix + $1.key] = $1.value })
            app.terminate()
            variant.report("testColdLaunchCapabilitiesSlow", prefixes: Self.launchPrefixes.map { prefix + $0 }, always: Self.launchAlways.map { prefix + $0 })
        }
        once("offline.", makeApp(["KRIA_FIXTURE_OFFLINE": "1"]))
        once("first.", makeApp(reset: true, slow))
    }

    /// Polls the app's counters until `done` accepts a reading (or `timeout`), and returns the last one read.
    private func countersWhen(_ app: XCUIApplication, timeout: TimeInterval, _ done: ([String: Int]) -> Bool) -> [String: Int] {
        let deadline = Date().addingTimeInterval(timeout)
        var reading = counters(app)
        while !done(reading), Date() < deadline {
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
            reading = counters(app)
        }
        return reading
    }

    private func difference(_ after: [String: Int], _ before: [String: Int]) -> [String: Int] {
        after.reduce(into: [:]) { $0[$1.key] = $1.value - (before[$1.key] ?? 0) }
    }

    // MARK: Zero-wait: picking clips

    private var uploadEnvironment: [String: String] {
        [
            "KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12",
            "KRIA_CHAT_UPLOADS_LAND": "1", "KRIA_FIXTURE_UPLOAD_BENCH": "1",
            // The uplink is an assumption like the latency: `TEST_RUNNER_KRIA_PERF_UPLINK_KBPS=2000 scripts/ios/bench.sh ...`.
            "KRIA_FIXTURE_UPLINK_KBPS": ProcessInfo.processInfo.environment["KRIA_PERF_UPLINK_KBPS"] ?? "8000",
        ]
    }

    private static let uploadPrefixes = ["net ", "upload.", "export.", "sha256.", "gate.", "untick.", "thumb.", "send.", "put.", "reserve."] + commonPrefixes
    private static let uploadAlways = [
        "upload.attached", "upload.puts", "upload.reserves", "upload.fullReads", "upload.failures", "upload.recordsLeft",
        "upload.turns.beforeLastAttach", "upload.turns.afterLastAttach", "upload.thumbnail.shown",
        "sha256.pickBytes", "sha256.pickFiles", "gate.proxy.duringReserve", "gate.proxy.maxActive", "export.startDelayMs",
    ] + commonAlways

    /// One pick of five clips, from a fresh launch to the turn the creator sends with them: types a prompt, taps the
    /// bench's pick, taps Send as soon as the composer allows it, and waits for `attached` clips and the accepted turn.
    /// Returns the settled counters with `send.enabledMs`, the wait from the pick to an enabled Send as the test saw it.
    private func pickFiveClips(_ app: XCUIApplication, attached: Int, file: StaticString = #filePath, line: UInt = #line) -> [String: Int] {
        app.launch()
        waitForTranscript(app)
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "label == 'Message Kria'")).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 20), "The chat has no composer", file: file, line: line)
        field.tap()
        field.typeText("Make it punchy")
        let send = app.buttons["chat-send-message"]
        XCTAssertTrue(send.waitForExistence(timeout: 10) && send.isEnabled, "Send is not enabled with a typed prompt", file: file, line: line)
        let pick = app.buttons["perf-pick-five"]
        XCTAssertTrue(pick.waitForExistence(timeout: 10), "The upload bench is not mounted", file: file, line: line)
        XCTAssertEqual(countersWhen(app, timeout: 20) { $0["upload.ready"] == 1 }["upload.ready"], 1, "The upload bench never became ready", file: file, line: line)
        // The bench's controls sit in a window of their own, which the accessibility hit test does not always reach;
        // a touch at their place does.
        pick.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        let picked = Date()
        var enabledMS = -1
        while Date().timeIntervalSince(picked) < 120 {
            // The composer needs a moment to hear about the pick; an enabled Send before that is the old state.
            if Date().timeIntervalSince(picked) > 0.3, send.isEnabled {
                enabledMS = Int(Date().timeIntervalSince(picked) * 1000)
                send.tap()
                break
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        }
        XCTAssertGreaterThanOrEqual(enabledMS, 0, "Send never became enabled", file: file, line: line)
        var reading = countersWhen(app, timeout: 120) {
            ($0["upload.attached"] ?? 0) >= attached && ($0["upload.turns.beforeLastAttach"] ?? 0) + ($0["upload.turns.afterLastAttach"] ?? 0) >= 1
        }
        XCTAssertEqual(reading["upload.attached"] ?? 0, attached, "Not every clip attached", file: file, line: line)
        // The last attach's own bookkeeping (thumbnail, ledger, record removal) settles before the disk is read.
        RunLoop.current.run(until: Date().addingTimeInterval(1.5))
        app.buttons["perf-upload-audit"].coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        reading = countersWhen(app, timeout: 10) { ($0["upload.audits"] ?? 0) >= 1 }
        XCTAssertEqual(reading["upload.audits"] ?? 0, 1, "The settled reading was never taken", file: file, line: line)
        reading["send.enabledMs"] = enabledMS
        // How often a pending row drew its thumbnail depends on how the list happened to redraw; whether one did does not.
        reading["upload.thumbnail.shown"] = min(1, reading["upload.thumbnail.shown"] ?? 0)
        return reading
    }

    /// Five clips picked from Photos (one of them two seconds late, as from iCloud) on a paced uplink: the waits from
    /// the tap to the first thumbnail, to an enabled Send, to the accepted turn and to the last attach, the pipeline's
    /// own `talk.use.*` segments, and what it cost in requests, hashing and export slots.
    func testPickFiveClipsToAttached() {
        var book = CounterBook()
        let segments = ["stageCopy", "proxyGateWait", "import", "proxyTranscode", "contract", "reserve", "put", "attach"]
        let metrics = ["upload.pick.toThumbnail", "upload.pick.toSendEnabled", "upload.pick.toTurnAccepted", "upload.pick.toLastAttached"].map(interval)
            + segments.map { interval("talk.use.\($0)") }
        measure(metrics: metrics, options: options) {
            let app = makeApp(reset: true, uploadEnvironment)
            book.add(pickFiveClips(app, attached: 5))
            app.terminate()
        }
        book.report("testPickFiveClipsToAttached", prefixes: Self.uploadPrefixes, always: Self.uploadAlways)
    }

    private func pickFiveClipsVariant(_ test: String, _ environment: [String: String], attached: Int = 5, always: [String]) {
        let app = makeApp(reset: true, uploadEnvironment.merging(environment) { $1 })
        var book = CounterBook()
        book.add(pickFiveClips(app, attached: attached))
        app.terminate()
        book.report(test, prefixes: Self.uploadPrefixes, always: Self.uploadAlways + always)
    }

    /// Every export held three seconds (nothing has come down from iCloud yet): is a thumbnail on a pending row before
    /// the first export returns?
    func testPickFiveClipsExporterBlocked() {
        pickFiveClipsVariant("testPickFiveClipsExporterBlocked", ["KRIA_FIXTURE_EXPORT_HOLD_MS": "3000"],
                             always: ["thumb.whileExportBlocked", "export.blockedMs"])
    }

    /// The first clip un-chosen 200 ms after the pick: the requests made for it and the files it left behind.
    func testPickFiveClipsUntickEarly() {
        pickFiveClipsVariant("testPickFiveClipsUntickEarly", ["KRIA_FIXTURE_UNTICK_AFTER_MS": "200"], attached: 4,
                             always: ["untick.requests", "untick.tmpFiles", "untick.exports", "untick.afterMs"])
    }

    /// Every reservation two seconds slow: does a clip keep its proxy-export slot while it waits for the server?
    func testPickFiveClipsReserveDelayed() {
        pickFiveClipsVariant("testPickFiveClipsReserveDelayed", ["KRIA_FIXTURE_RESERVE_DELAY_MS": "2000"], always: ["reserve.delayMs"])
    }

    /// Storage takes nothing for four seconds: is Send enabled meanwhile, and when does the turn go out?
    func testPickFiveClipsPutBlocked() {
        pickFiveClipsVariant("testPickFiveClipsPutBlocked", ["KRIA_FIXTURE_PUT_HOLD_MS": "4000"],
                             always: ["send.enabledWhilePutBlocked", "put.holdMs"])
    }

    // MARK: Opening chats

    /// Functional guard for the persisted transcript: after a chat has been opened once, relaunching shows its
    /// messages while every chat read is still ten seconds away. Fails on a build that waits for the network.
    func testCachedTranscriptShowsBeforeTheNetworkAnswers() {
        warmCache()
        let app = makeApp(["KRIA_CHAT_SLOW_READS": "1"])
        app.launch()
        XCTAssertTrue(
            transcriptRows(app).firstMatch.waitForExistence(timeout: 4),
            "The saved transcript should show without waiting for the (10 s) chat read"
        )
    }

    /// Opens a chat from the drawer, one never opened before each time (10 to 19, inside the 20 the list returns).
    func testOpenOldChatFromDrawer() {
        warmCache()
        let app = makeApp()
        app.launch()
        waitForTranscript(app)
        var next = 10
        var book = CounterBook()
        var before = counters(app)
        measure(metrics: [interval("chat.open"), interval("chat.toPixels"), interval("drawer.open")], options: options) {
            let title = "Chat \(next)"
            next = next == 19 ? 10 : next + 1
            app.buttons["workspace-menu-toggle"].tap()
            let row = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
            XCTAssertTrue(row.waitForExistence(timeout: 10), "\(title) is not in the drawer")
            row.tap()
            waitForTranscript(app)
            RunLoop.current.run(until: Date().addingTimeInterval(1.5))
            let after = counters(app)
            book.add(after.reduce(into: [:]) { $0[$1.key] = $1.value - (before[$1.key] ?? 0) })
            before = after
        }
        book.report("testOpenOldChatFromDrawer", prefixes: ["net ", "fullread "])
    }

    /// Opens `title` from the drawer and waits for its transcript.
    private func openChat(_ app: XCUIApplication, _ title: String) {
        app.buttons["workspace-menu-toggle"].tap()
        let row = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10), "\(title) is not in the drawer")
        row.tap()
        waitForTranscript(app)
    }

    /// Switching back to a chat already opened on this device, the common case: Chat 10 and Chat 11 are each opened
    /// once, then every measured iteration alternates between them.
    func testReopenSeenChat() {
        warmCache()
        let app = makeApp()
        app.launch()
        waitForTranscript(app)
        for title in ["Chat 10", "Chat 11"] {
            openChat(app, title)
            // Let the transcript cache write (it is debounced by a second) before leaving the chat.
            RunLoop.current.run(until: Date().addingTimeInterval(2.5))
        }
        var next = 10
        measure(metrics: [interval("chat.open"), interval("chat.toPixels")], options: options) {
            openChat(app, "Chat \(next)")
            next = next == 10 ? 11 : 10
        }
    }

    /// Functional guard for chat-list paging: with 60 chats the drawer must reach Chat 45 by scrolling. Fails on a
    /// build that only ever loads the newest 20.
    func testDrawerReachesOlderChats() {
        let app = makeApp(reset: true)
        app.launch()
        waitForTranscript(app)
        app.buttons["workspace-menu-toggle"].tap()
        let target = app.buttons.matching(NSPredicate(format: "label CONTAINS 'Chat 45'")).firstMatch
        var swipes = 0
        while !target.exists, swipes < 30 {
            app.swipeUp()
            swipes += 1
        }
        XCTAssertTrue(target.exists, "Chat 45 never appeared in the drawer after \(swipes) scrolls")
    }

    // MARK: Scrolling

    /// Flicks a 200-message transcript, with plan blocks and a song question mixed in and an upload reporting
    /// progress, the way a busy chat redraws.
    func testScrollLongTranscript() {
        warmCache()
        let app = makeApp(["KRIA_CHAT_PLAN_BLOCKS": "1", "KRIA_CHAT_SONG_ORDER": "1", "KRIA_FIXTURE_UPLOAD_TICKS": "1"])
        app.launch()
        waitForTranscript(app)
        let scroll = app.scrollViews.firstMatch
        XCTAssertTrue(scroll.waitForExistence(timeout: 10))
        // CPU time over an identical gesture is the sim-friendly proxy for redraw cost; hitches need a real phone.
        var metrics: [XCTMetric] = [
            XCTOSSignpostMetric.scrollDecelerationMetric,
            XCTOSSignpostMetric.scrollDraggingMetric,
            XCTCPUMetric(application: app),
        ]
        if #available(iOS 26, *) { metrics.append(XCTHitchMetric(application: app)) }
        let before = counters(app)
        measure(metrics: metrics, options: options) {
            for _ in 0..<4 { scroll.swipeDown(velocity: .fast) }
            for _ in 0..<4 { scroll.swipeUp(velocity: .fast) }
        }
        let after = counters(app)
        let rebuilds = (after["timeline.build"] ?? 0) - (before["timeline.build"] ?? 0)
        let feeds = (after["planFeed.reduce"] ?? 0) - (before["planFeed.reduce"] ?? 0)
        // Per measured iteration; the upload ticks keep redrawing the chat for as long as the test runs.
        print("PERF testScrollLongTranscript timeline.build=\(Double(rebuilds) / Double(iterations)) planFeed.reduce=\(Double(feeds) / Double(iterations))")
    }

    /// The same flicks with nothing else going on (no upload ticks, no plan blocks, no song card): what plain
    /// scrolling a long transcript costs.
    func testScrollQuietTranscript() {
        warmCache()
        let app = makeApp()
        app.launch()
        waitForTranscript(app)
        let scroll = app.scrollViews.firstMatch
        XCTAssertTrue(scroll.waitForExistence(timeout: 10))
        var metrics: [XCTMetric] = [
            XCTOSSignpostMetric.scrollDecelerationMetric,
            XCTOSSignpostMetric.scrollDraggingMetric,
            XCTCPUMetric(application: app),
        ]
        if #available(iOS 26, *) { metrics.append(XCTHitchMetric(application: app)) }
        let before = counters(app)
        measure(metrics: metrics, options: options) {
            for _ in 0..<4 { scroll.swipeDown(velocity: .fast) }
            for _ in 0..<4 { scroll.swipeUp(velocity: .fast) }
        }
        let after = counters(app)
        let rebuilds = (after["timeline.build"] ?? 0) - (before["timeline.build"] ?? 0)
        print("PERF testScrollQuietTranscript timeline.build=\(Double(rebuilds) / Double(iterations))")
    }

    // MARK: Editor

    private var editorEnvironment: [String: String] {
        ["KRIA_EDITOR_FIXTURE": "1", "KRIA_CHAT_LONG_HISTORY": "12"]
    }

    /// Opens the chat's finished render in the native editor and waits until it has finished opening (the preview built
    /// from the source clips). The counters are read through their own window, which stays readable under the editor.
    private func openEditor(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 20), "The chat offers no Open editor", file: file, line: line)
        open.tap()
        XCTAssertTrue(app.staticTexts["native-editor-duration"].waitForExistence(timeout: 30), "The editor never opened", file: file, line: line)
        let deadline = Date().addingTimeInterval(60)
        while Date() < deadline {
            if counters(app)["t editor.open.done"] != nil { return }
            RunLoop.current.run(until: Date().addingTimeInterval(0.25))
        }
        XCTFail("The editor never finished opening", file: file, line: line)
    }

    /// A first open: nothing downloaded yet, so the editor fetches the job, downloads and hashes three clips, and builds
    /// the preview.
    func testEditorOpen() {
        var book = CounterBook()
        measure(metrics: [interval("editor.open"), interval("editor.preview")], options: options) {
            let app = makeApp(reset: true, editorEnvironment)
            app.launch()
            waitForTranscript(app)
            openEditor(app)
            book.add(counters(app))
            app.terminate()
        }
        book.report("testEditorOpen", prefixes: ["net ", "source", "sha256", "t "])
    }

    /// Opening a project whose sources an earlier session already downloaded (a fresh launch, so a fresh editor
    /// session, but the on-disk source cache is warm).
    func testEditorReopenWarm() {
        let warm = makeApp(reset: true, editorEnvironment)
        warm.launch()
        waitForTranscript(warm)
        openEditor(warm)
        warm.terminate()
        var book = CounterBook()
        measure(metrics: [interval("editor.open"), interval("editor.preview")], options: options) {
            let app = makeApp(editorEnvironment)
            app.launch()
            waitForTranscript(app)
            openEditor(app)
            book.add(counters(app))
            app.terminate()
        }
        book.report("testEditorReopenWarm", prefixes: ["net ", "source", "sha256", "t "])
    }

    /// The common case: the creator reads the chat for a few seconds, then taps Open editor. The editor was prepared while
    /// the chat was on screen, so the interval from the tap to the first admitted preview frame is the whole wait, and the
    /// open does none of its heavy work again. Reports the counters' change from the tap to five seconds after it.
    func testEditorOpenAfterIdle() { openEditorAfterIdle(warm: true, name: "testEditorOpenAfterIdle") }

    /// The same run with warming disabled (`KRIA_EDITOR_WARM_DISABLED`): the cold open the creator had before.
    func testEditorOpenAfterIdleWarmingOff() { openEditorAfterIdle(warm: false, name: "testEditorOpenAfterIdleWarmingOff") }

    private func openEditorAfterIdle(warm: Bool, name: String) {
        var book = CounterBook()
        measure(metrics: [interval("editor.tap.toFrame")], options: options) {
            let app = makeApp(reset: true, editorEnvironment.merging(["KRIA_EDITOR_WARM_DISABLED": warm ? "0" : "1"]) { $1 })
            app.launch()
            waitForTranscript(app)
            let open = app.buttons["Open editor"]
            XCTAssertTrue(open.waitForExistence(timeout: 20), "The chat offers no Open editor")
            RunLoop.current.run(until: Date().addingTimeInterval(4))
            let before = counters(app)
            open.tap()
            XCTAssertTrue(app.staticTexts["native-editor-duration"].waitForExistence(timeout: 10), "The editor never opened")
            RunLoop.current.run(until: Date().addingTimeInterval(5))
            let after = counters(app)
            book.add(after.reduce(into: [:]) { $0[$1.key] = $1.value - (before[$1.key] ?? 0) })
            app.terminate()
        }
        book.report(name, prefixes: ["net ", "source", "sha256", "editor.preview.build"])
    }

    /// Chat scroll while the editor prepares in the background: the hitch gate for warming. A finished render makes the
    /// chat warm its editor the moment it is idle, and a fresh disk store means the first launch downloads every source,
    /// so the flicks overlap the prepare. `Off` is the same run with warming disabled (`KRIA_EDITOR_WARM_DISABLED`), the
    /// baseline: read the hitch metrics of the two side by side.
    private func scrollTranscript(warm: Bool) {
        let app = makeApp(reset: true, ["KRIA_EDITOR_FIXTURE": "1", "KRIA_EDITOR_WARM_DISABLED": warm ? "0" : "1"])
        app.launch()
        waitForTranscript(app)
        let scroll = app.scrollViews.firstMatch
        XCTAssertTrue(scroll.waitForExistence(timeout: 10))
        var metrics: [XCTMetric] = [XCTOSSignpostMetric.scrollDecelerationMetric, XCTCPUMetric(application: app)]
        if #available(iOS 26, *) { metrics.append(XCTHitchMetric(application: app)) }
        measure(metrics: metrics, options: options) {
            for _ in 0..<4 { scroll.swipeDown(velocity: .fast) }
            for _ in 0..<4 { scroll.swipeUp(velocity: .fast) }
        }
    }

    func testScrollTranscriptWhileTheEditorWarms() { scrollTranscript(warm: true) }
    func testScrollTranscriptWithWarmingOff() { scrollTranscript(warm: false) }

    /// What playing the open editor costs: CPU and hitches over a rewind and two seconds of playback, repeated, with the
    /// launch and the open outside the measured block. (The CPU metric cannot take an explicit start and stop on a
    /// device, so the rewind swipes are inside; they cost the same for every build compared.) The editor's playhead
    /// moves many times a second, which is what a body that reads it at the top of a large view would pay for. The
    /// playhead is the timeline's scroll position, so swiping the timeline back rewinds.
    func testEditorPlayback() {
        let app = makeApp(reset: true, editorEnvironment)
        app.launch()
        waitForTranscript(app)
        openEditor(app)
        let play = app.buttons["native-editor-play-pause"]
        XCTAssertTrue(play.waitForExistence(timeout: 10))
        let timeline = app.descendants(matching: .any)["native-editor-timeline-content"]
        XCTAssertTrue(timeline.waitForExistence(timeout: 10))
        var metrics: [XCTMetric] = [XCTCPUMetric(application: app)]
        if #available(iOS 26, *) { metrics.append(XCTHitchMetric(application: app)) }
        measure(metrics: metrics, options: options) {
            for _ in 0..<2 { timeline.swipeRight(velocity: .fast) }
            play.tap()
            RunLoop.current.run(until: Date().addingTimeInterval(2))
            play.tap()
        }
    }

    // MARK: Gallery

    /// The first poster on screen. On failure the accessibility tree is printed, so a missing poster can be told
    /// apart from a gallery that never opened.
    private func waitForPoster(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let poster = app.images["project-poster-image"].firstMatch
        guard poster.waitForExistence(timeout: 30) else {
            let buttons = app.buttons.allElementsBoundByIndex.prefix(25).map(\.label).joined(separator: " | ")
            let states = ["Loading your cuts…", "Your next cut will live here.", "Your gallery couldn’t load."]
                .filter { app.staticTexts[$0].exists }
            print("PERFDEBUG no poster. buttons: \(buttons). gallery states: \(states). images: \(app.images.count). counters: \(counters(app))")
            XCTFail("No gallery poster appeared", file: file, line: line)
            return
        }
    }

    /// From the chat, or from the drawer the gallery's menu button returns to.
    private func openGallery(_ app: XCUIApplication) {
        let gallery = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Gallery'")).firstMatch
        if !gallery.exists { app.buttons["workspace-menu-toggle"].tap() }
        XCTAssertTrue(gallery.waitForExistence(timeout: 10))
        gallery.tap()
    }

    /// The gallery's only control is its menu button, which hands back to the (open) drawer.
    private func closeGallery(_ app: XCUIApplication) {
        let menu = app.buttons.matching(NSPredicate(format: "label == 'Open projects'")).firstMatch
        XCTAssertTrue(menu.waitForExistence(timeout: 10))
        menu.tap()
    }

    /// Gallery to the first screen of posters, 200 videos, posters re-signed on every fetch.
    func testGalleryOpen() {
        warmCache(["KRIA_GALLERY_ITEMS": "200"])
        let app = makeApp(["KRIA_GALLERY_ITEMS": "200"])
        app.launch()
        waitForTranscript(app)
        measure(metrics: [interval("gallery.open")], options: options) {
            openGallery(app)
            waitForPoster(app)
            closeGallery(app)
        }
    }

    /// Tapping Gallery straight after launch, with a 200-video library (by default): the list has to load before anything can be
    /// drawn. A fresh launch each time, nothing cached (not even posters).
    func testGalleryOpenRightAfterLaunch() {
        // `TEST_RUNNER_KRIA_PERF_GALLERY_ITEMS=600` tries a bigger library: the old code waited for every page.
        let items = ProcessInfo.processInfo.environment["KRIA_PERF_GALLERY_ITEMS"] ?? "200"
        measure(metrics: [interval("gallery.open")], options: options) {
            let app = makeApp(reset: true, ["KRIA_GALLERY_ITEMS": items])
            app.launch()
            waitForTranscript(app)
            openGallery(app)
            waitForPoster(app)
            app.terminate()
        }
    }

    /// Gallery tapped straight after a later launch (it was opened once before) while the list takes three seconds:
    /// the wait from the tap to the first row, and whether a row was drawn before the list answered.
    func testGalleryOpenSlowList() {
        let environment = ["KRIA_GALLERY_ITEMS": "200"]
        let first = makeApp(reset: true, environment)
        first.launch()
        waitForTranscript(first)
        openGallery(first)
        waitForPoster(first)
        RunLoop.current.run(until: Date().addingTimeInterval(2.5))
        first.terminate()
        var book = CounterBook()
        measure(metrics: [interval("gallery.open")], options: options) {
            let app = makeApp(environment.merging(["KRIA_FIXTURE_GALLERY_LIST_DELAY_MS": "3000"]) { $1 })
            app.launch()
            waitForTranscript(app)
            openGallery(app)
            waitForPoster(app)
            var reading = countersWhen(app, timeout: 15) { $0["t fixture.jobs.sent"] != nil && $0["t gallery.row"] != nil }
            let row = reading["t gallery.row"], sent = reading["t fixture.jobs.sent"], tap = reading["t gallery.tap"]
            reading["gallery.rows.shown"] = row == nil ? 0 : 1
            reading["gallery.rowsBeforeList"] = (row ?? .max) < (sent ?? 0) ? 1 : 0
            reading["gallery.rowMs"] = (row ?? 0) - (tap ?? 0)
            reading["gallery.listDelayMs"] = 3000
            book.add(reading)
            app.terminate()
        }
        book.report("testGalleryOpenSlowList", prefixes: ["net ", "gallery.", "poster."] + Self.commonPrefixes,
                    always: ["gallery.rows.shown", "gallery.rowsBeforeList", "gallery.rowMs", "gallery.listDelayMs"] + Self.commonAlways)
    }

    /// Images fetched from the network the second time a screen is shown: the gallery closed and opened again, the
    /// gallery after a relaunch, and a chat with clip thumbnails left and come back to.
    ///
    /// The chat half does not work yet: the seeded chat (`KRIA_CHAT_SEED_MEDIA`) fetches no thumbnail on its first
    /// open either (`chat.first.imageFetches` reads 0), so its "0 on reopen" says nothing. `zero_wait_gates.py` reads
    /// that as NO DATA for C2, not as a pass, until a chat here really loads its thumbnails from the network.
    func testReopenImageFetches() {
        let gallery = ["KRIA_GALLERY_ITEMS": "200"]
        var app = makeApp(reset: true, gallery)
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        var reading: [String: Int] = [:]
        let first = counters(app)["poster.network"] ?? 0
        reading["gallery.first.imageFetches"] = first
        closeGallery(app)
        openGallery(app)
        waitForPoster(app)
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        var last = counters(app)
        reading["gallery.reopen.imageFetches"] = (last["poster.network"] ?? 0) - first
        reading["main.stalls250"] = last["main.stalls250"] ?? 0
        app.terminate()

        app = makeApp(gallery)
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        last = counters(app)
        reading["gallery.relaunch.imageFetches"] = last["poster.network"] ?? 0
        reading["main.stalls250", default: 0] += last["main.stalls250"] ?? 0
        app.terminate()

        app = makeApp(reset: true, ["KRIA_CHAT_SEED_MEDIA": "3"])
        app.launch()
        waitForTranscript(app)
        openChat(app, "Chat 2")
        let thumbnails = countersWhen(app, timeout: 15) { ($0["poster.network"] ?? 0) >= 3 }["poster.network"] ?? 0
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        let seen = counters(app)["poster.network"] ?? 0
        reading["chat.first.imageFetches"] = thumbnails
        openChat(app, "Chat 3")
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        let away = counters(app)["poster.network"] ?? 0
        openChat(app, "Chat 2")
        RunLoop.current.run(until: Date().addingTimeInterval(3))
        last = counters(app)
        reading["chat.reopen.imageFetches"] = (last["poster.network"] ?? 0) - away
        reading["chat.other.imageFetches"] = away - seen
        reading["main.stalls250", default: 0] += last["main.stalls250"] ?? 0
        reading["http 5xx"] = last["http 5xx"] ?? 0
        reading["http dropped"] = last["http dropped"] ?? 0
        app.terminate()

        var book = CounterBook()
        book.add(reading)
        book.report("testReopenImageFetches", prefixes: ["gallery.", "chat."] + Self.commonPrefixes,
                    always: ["gallery.first.imageFetches", "gallery.reopen.imageFetches", "gallery.relaunch.imageFetches",
                             "chat.first.imageFetches", "chat.reopen.imageFetches"] + Self.commonAlways)
    }

    /// Functional guard for library paging: with 200 videos the gallery reaches video 150 by scrolling. Fails on a
    /// build that never loads past what it fetched first.
    func testGalleryReachesOlderVideos() {
        let app = makeApp(reset: true, ["KRIA_GALLERY_ITEMS": "200"])
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        let target = app.buttons.matching(NSPredicate(format: "label CONTAINS 'Cut 150'")).firstMatch
        var swipes = 0
        while !target.exists, swipes < 60 {
            app.swipeUp()
            swipes += 1
        }
        XCTAssertTrue(target.exists, "Cut 150 never appeared in the gallery after \(swipes) scrolls")
    }

    /// Reopening the gallery should not fetch posters it already showed; reports the network fetches per reopen.
    func testGalleryReopenPosterFetches() {
        let environment = ["KRIA_GALLERY_ITEMS": "200"]
        let app = makeApp(reset: true, environment)
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        let afterFirstOpen = counters(app)["poster.network"] ?? 0
        closeGallery(app)
        openGallery(app)
        waitForPoster(app)
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        let afterReopen = counters(app)["poster.network"] ?? 0
        add(XCTAttachment(string: "poster.network first=\(afterFirstOpen) reopen=\(afterReopen - afterFirstOpen)"))
        print("PERF testGalleryReopenPosterFetches poster.first=\(afterFirstOpen) poster.reopen=\(afterReopen - afterFirstOpen)")
    }
}
