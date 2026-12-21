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

    /// `perf-counters` readings, one per iteration, so a counter can be reported per iteration.
    private struct CounterBook {
        /// Fed from inside `measure`, which runs its block once more than it records, first, as a warm-up: that reading
        /// is dropped, so the counters describe the same iterations as the metrics.
        let measured: Bool
        private(set) var readings: [[String: Int]] = []
        private var warmedUp = false
        init(measured: Bool = false) { self.measured = measured }
        mutating func add(_ reading: [String: Int]) {
            if measured, !warmedUp { warmedUp = true; return }
            readings.append(reading)
        }
        /// One `PERF <test> key=value ...` line per iteration for the keys `prefixes` select (requests per route,
        /// rebuilds, fetches); `bench_report.py` averages the lines and keeps each key's values. Every line names the
        /// same keys, a key an iteration never ticked as 0. `always` names keys printed even when no iteration ticked
        /// them: a counter that is absent from a result reads as "not measured" to `zero_wait_gates.py`, and a gate that
        /// wants zero needs the zero written down.
        func report(_ test: String, prefixes: [String], always: [String] = []) {
            let keys = Set(readings.flatMap(\.keys)).filter { key in prefixes.contains { key.hasPrefix($0) } }.union(always).sorted()
            for reading in readings {
                let pairs = keys.map { "\($0.replacingOccurrences(of: " ", with: "_"))=\(reading[$0] ?? 0)" }
                print("PERF \(test) \(pairs.joined(separator: " "))")
            }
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
        var book = CounterBook(measured: true)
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
        var book = CounterBook(measured: true)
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
        continueAfterFailure = false
        let slow = ["KRIA_FIXTURE_CAPABILITIES_DELAY_MS": "10000"]
        warmCache()
        var book = CounterBook(measured: true)
        measure(metrics: [interval("launch.toTranscript"), interval("launch.toPixels")], options: options) {
            let app = makeApp(slow)
            app.launch()
            let shown = transcriptRows(app).firstMatch.waitForExistence(timeout: 30)
            XCTAssertTrue(shown, "The transcript never appeared")
            book.add(launchReading(app, transcriptShown: shown))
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

    /// Waits until none of the counters `prefixes` select has moved for `quiet` seconds (and, with `idleNetwork`, no API
    /// request is in flight), and returns that reading. Two seconds outlasts the chat's 0.5 s settle before it warms
    /// the editor and the fixture's latency, so work a step set off lands before the next snapshot, not in it. The
    /// chat's own poll backs off to one read every 8 s while nothing changes, so it leaves such gaps.
    @discardableResult
    private func waitForQuiet(_ app: XCUIApplication, prefixes: [String] = ["net ", "source.", "sha256.", "editor."],
                              idleNetwork: Bool = true, quiet: TimeInterval = 2, timeout: TimeInterval = 90,
                              file: StaticString = #filePath, line: UInt = #line) -> [String: Int] {
        func watched(_ reading: [String: Int]) -> [String: Int] { reading.filter { entry in prefixes.contains { entry.key.hasPrefix($0) } } }
        let deadline = Date().addingTimeInterval(timeout)
        var reading = counters(app)
        var stillSince = Date()
        while Date() < deadline {
            RunLoop.current.run(until: Date().addingTimeInterval(0.5))
            let next = counters(app)
            if watched(next) != watched(reading) || (idleNetwork && (next["net.inFlight"] ?? 0) > 0) { stillSince = Date() }
            reading = next
            if Date().timeIntervalSince(stillSince) >= quiet { return reading }
        }
        let moving = watched(reading).sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
        XCTFail("The app never went quiet; in flight \(reading["net.inFlight"] ?? 0), last \(moving)", file: file, line: line)
        return reading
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
        "upload.attach.preRead", "upload.purpose.analysisProxy", "upload.proxyTranscode.started",
    ] + commonAlways

    /// One pick of five clips, from a fresh launch to the turn the creator sends with them: types a prompt, taps the
    /// bench's pick, taps Send as soon as the composer allows it, and waits for `attached` clips and the accepted turn.
    /// Returns the settled counters with `send.enabledMs`, the wait from the pick to an enabled Send as the test saw it.
    ///
    /// `sendWhilePutHeld`: before looking for an enabled Send, waits until the first storage PUT is being held and reads
    /// the composer's Send then (`send.enabledWhilePutBlocked`); `send.readWhilePutHeld` is 1 when no PUT had been
    /// answered by the time that read returned.
    private func pickFiveClips(_ app: XCUIApplication, attached: Int, sendWhilePutHeld: Bool = false,
                               file: StaticString = #filePath, line: UInt = #line) -> [String: Int] {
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
        var observed: [String: Int] = [:]
        if sendWhilePutHeld {
            let held = countersWhen(app, timeout: 120) { $0["put.holding"] == 1 }
            XCTAssertEqual(held["put.holding"], 1, "No storage PUT was ever held", file: file, line: line)
            observed["send.enabledWhilePutBlocked"] = send.isEnabled ? 1 : 0
            observed["send.readWhilePutHeld"] = (counters(app)["upload.puts"] ?? 0) == 0 ? 1 : 0
        }
        var enabledMS = -1
        while Date().timeIntervalSince(picked) < 120 {
            // The composer needs a moment to hear about the pick; an enabled Send before that is the old state.
            if Date().timeIntervalSince(picked) > 0.3, send.isEnabled {
                enabledMS = Int(Date().timeIntervalSince(picked) * 1000)
                send.tap()
                if sendWhilePutHeld { observed.merge(heldSendRows(app)) { _, new in new } }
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
        reading.merge(observed) { _, test in test }
        // How often a pending row drew its thumbnail depends on how the list happened to redraw; whether one did does not.
        reading["upload.thumbnail.shown"] = min(1, reading["upload.thumbnail.shown"] ?? 0)
        return reading
    }

    /// While the message waits for its footage: is its own note shown (`send.heldNoteShown`), and is the "Message not
    /// confirmed" row with its Retry button absent (`send.unconfirmedWhileHeld`, 0)? Retry there would post it early.
    private func heldSendRows(_ app: XCUIApplication) -> [String: Int] {
        let note = app.staticTexts["held-send-waiting"]
        let shown = note.waitForExistence(timeout: 5)
        let unconfirmed = app.staticTexts["chat-submission-status"].exists || app.buttons["chat-retry-message"].exists
        return ["send.heldNoteShown": shown ? 1 : 0, "send.unconfirmedWhileHeld": shown && unconfirmed ? 1 : 0]
    }

    /// Five clips picked from Photos (one of them two seconds late, as from iCloud) on a paced uplink: the waits from
    /// the tap to the first thumbnail, to an enabled Send, to the accepted turn and to the last attach, the pipeline's
    /// own `talk.use.*` segments, and what it cost in requests, hashing and export slots.
    func testPickFiveClipsToAttached() {
        continueAfterFailure = false
        var book = CounterBook(measured: true)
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

    private func pickFiveClipsVariant(_ test: String, _ environment: [String: String], attached: Int = 5,
                                      sendWhilePutHeld: Bool = false, always: [String]) {
        continueAfterFailure = false
        let app = makeApp(reset: true, uploadEnvironment.merging(environment) { $1 })
        var book = CounterBook()
        book.add(pickFiveClips(app, attached: attached, sendWhilePutHeld: sendWhilePutHeld))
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

    /// The first reservation three seconds slow: do the other clips' proxy transcodes go on while it waits
    /// (`reserve.overlappingTranscodes`), or does the reserving clip keep the one export slot across the call?
    func testPickFiveClipsReserveDelayed() {
        pickFiveClipsVariant("testPickFiveClipsReserveDelayed", ["KRIA_FIXTURE_RESERVE_DELAY_MS": "3000"],
                             always: ["reserve.delayMs", "reserve.overlappingTranscodes"])
    }

    /// Storage takes nothing for four seconds: is Send enabled while the first PUT is held, and when does the turn go
    /// out? Send is tapped as soon as it is enabled, which today is after the clips attach.
    func testPickFiveClipsPutBlocked() {
        pickFiveClipsVariant("testPickFiveClipsPutBlocked", ["KRIA_FIXTURE_PUT_HOLD_MS": "4000"], sendWhilePutHeld: true,
                             always: ["send.enabledWhilePutBlocked", "send.readWhilePutHeld", "put.holdMs",
                                      "send.heldNoteShown", "send.unconfirmedWhileHeld"])
    }

    // MARK: Zero-wait: one request per delta

    private static let deltaAlways = ["delta.eventful", "delta.followReads", "delta.approvalReady", "delta.projectionCurrent"] + commonAlways

    /// A message sent in an open chat; the reply, its draft and its approval request come back on the next `/delta`.
    /// Counts the projection, approval and draft-head reads that delta is followed by (`delta.followReads`), and
    /// whether the approval card and the projection were current once it was handled. `carry` is the fixture
    /// server's `KRIA_CHAT_DELTA_CARRY`: `1` offers and carries the state, `omit` offers it and never carries any.
    private func deltaFollowReads(_ test: String, carry: String) {
        continueAfterFailure = false
        let app = makeApp(reset: true, ["KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_LONG_HISTORY": "12", "KRIA_CHAT_DELTA_CARRY": carry])
        app.launch()
        waitForTranscript(app)
        waitForQuiet(app)
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 10), "The composer never appeared")
        composer.tap()
        composer.typeText("Make the opening quicker")
        app.buttons["chat-send-message"].tap()
        _ = countersWhen(app, timeout: 60) { ($0["delta.eventful"] ?? 0) >= 1 }
        let reading = waitForQuiet(app)
        XCTAssertGreaterThanOrEqual(reading["delta.eventful"] ?? 0, 1, "No delta brought the reply")
        app.terminate()
        var book = CounterBook()
        book.add(reading)
        book.report(test, prefixes: ["delta.", "net "] + Self.commonPrefixes, always: Self.deltaAlways)
    }

    /// C3: the server offers and carries the state, so the delta that brings the reply is the only request.
    func testDeltaWithEventsRequests() { deltaFollowReads("testDeltaWithEventsRequests", carry: "1") }

    /// C3's negative control: offered but never carried (the account's flag is off), so the separate reads happen and
    /// the approval card still arrives.
    func testDeltaCarriedStateOmitted() { deltaFollowReads("testDeltaCarriedStateOmitted", carry: "omit") }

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
        var book = CounterBook(measured: true)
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

    // MARK: Interaction responsiveness

    private func interactionMetrics(_ app: XCUIApplication, intervalName: String) -> [XCTMetric] {
        var metrics: [XCTMetric] = [interval(intervalName), XCTCPUMetric(application: app)]
        if #available(iOS 26, *) { metrics.append(XCTHitchMetric(application: app)) }
        return metrics
    }

    func testSendToBubble() {
        continueAfterFailure = false
        let app = makeApp(reset: true, ["KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_DELTA_CARRY": "1"])
        let measurement = options
        measurement.invocationOptions = [.manuallyStart, .manuallyStop]
        var book = CounterBook(measured: true)
        measure(metrics: interactionMetrics(app, intervalName: "chat.send.toBubble"), options: measurement) {
            app.launch()
            waitForTranscript(app)
            let composer = app.textFields["Message Kria"]
            XCTAssertTrue(composer.waitForExistence(timeout: 10))
            composer.tap()
            let message = "Make the opening quicker and keep the last shot for a little longer."
            composer.typeText(message)
            let before = counters(app)
            startMeasuring()
            app.buttons["chat-send-message"].tap()
            let bubble = transcriptRows(app).matching(NSPredicate(format: "label CONTAINS %@", message)).firstMatch
            XCTAssertTrue(bubble.waitForExistence(timeout: 10))
            stopMeasuring()
            book.add(difference(counters(app), before))
            // A lazy transcript can expose the bubble to accessibility yet leave the viewport
            // blank when the reply replaces it. Check the actual action after measurement.
            let confirm = app.buttons["Create this video"]
            XCTAssertTrue(confirm.wait(for: \.isHittable, toEqual: true, timeout: 10))
            app.terminate()
        }
        book.report("testSendToBubble", prefixes: ["chat.", "timeline."], always: ["chat.scrollToEnd", "chat.rowBuilt"])
    }

    func testEditorToolSwitches() {
        continueAfterFailure = false
        let app = launchEditor(saveEditorEnvironment)
        let text = app.buttons["native-editor-tool-text"]
        XCTAssertTrue(text.waitForExistence(timeout: 10))
        text.tap()
        measure(metrics: interactionMetrics(app, intervalName: "editor.tool.toPanel"), options: options) {
            for tool in ["captions", "visuals", "text"] {
                let button = app.buttons["native-editor-tool-" + tool]
                button.tap()
                XCTAssertTrue(button.isSelected)
            }
        }
    }

    // MARK: Intro styles (KRI-1787)

    private static let introStylesFixture = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Fixtures/KRI1633IntroStyles.json").path

    /// From the tap on "Try intro styles" to the panel's first frame, to the first look she can pick, to every tile drawn.
    private var introStyleIntervals: [XCTMetric] {
        [interval("introStyles.toFirstFrame"), interval("introStyles.toFirstStyle"), interval("introStyles.toAllPreviews")]
    }

    /// The editor on the KRI-1633 Talking edit, its intro-styles route answering after `KRIA_PERF_INTRO_STYLES_MS` (default
    /// 600: a phone's round trip to the API plus the offer's server work, an assumption; the builder alone measured
    /// ~100 ms on a Mac). Waits until the editor shows its preview.
    private func launchIntroStylesEditor() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-editor", "-ui-testing-editor-intro-styles"]
        app.launchEnvironment = [
            "KRIA_EDITOR_INTRO_STYLES": "1", "KRIA_EDITOR_INTRO_STYLES_FIXTURE": Self.introStylesFixture,
            "KRIA_EDITOR_INTRO_STYLES_LATENCY_MS": ProcessInfo.processInfo.environment["KRIA_PERF_INTRO_STYLES_MS"] ?? "600",
            "UI_TEST_ANIMATION_START_GUARD": "off",
        ]
        app.launch()
        XCTAssertTrue(app.descendants(matching: .any)["native-editor-preview"].waitForExistence(timeout: 30), "The editor never opened")
        return app
    }

    /// Opens the Text tool, leaves its "Try intro styles" row on screen for `dwell` seconds, taps it, and waits until every
    /// tile is drawn (the end of `introStyles.toAllPreviews` lands on the frame after).
    private func openIntroStyles(_ app: XCUIApplication, dwell: TimeInterval, file: StaticString = #filePath, line: UInt = #line) {
        let text = app.buttons["native-editor-tool-text"]
        XCTAssertTrue(text.waitForExistence(timeout: 10), file: file, line: line)
        text.tap()
        let entry = app.buttons["native-editor-intro-styles-entry"]
        XCTAssertTrue(entry.waitForExistence(timeout: 10), "The Text tool offers no intro styles", file: file, line: line)
        if dwell > 0 { RunLoop.current.run(until: Date().addingTimeInterval(dwell)) }
        entry.tap()
        let tiles = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'intro-style-option-'"))
        let drawing = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'intro-style-option-' AND value == %@", "Drawing preview"))
        let deadline = Date().addingTimeInterval(20)
        while Date() < deadline, tiles.count < 5 || drawing.count > 0 {
            RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        }
        XCTAssertTrue(tiles.count >= 5 && drawing.count == 0, "The looks were never all drawn", file: file, line: line)
        RunLoop.current.run(until: Date().addingTimeInterval(0.3))
    }

    private func closeIntroStyles(_ app: XCUIApplication) {
        let done = app.buttons["native-editor-intro-styles-done"]
        XCTAssertTrue(done.waitForExistence(timeout: 5))
        done.tap()
        XCTAssertTrue(app.buttons["native-editor-tool-text"].waitForExistence(timeout: 5))
    }

    /// The first open in an editor session, the way she reaches it: the editor opens, she watches for two seconds, opens
    /// Text and taps "Try intro styles" a second later.
    func testIntroStylesOpenCold() {
        measure(metrics: introStyleIntervals, options: options) {
            let app = launchIntroStylesEditor()
            RunLoop.current.run(until: Date().addingTimeInterval(2))
            openIntroStyles(app, dwell: 1)
            app.terminate()
        }
    }

    /// The true cold miss: Text and "Try intro styles" tapped as soon as the editor shows, before anything could be
    /// prepared. The first frame must still be the panel with its placeholders, and the looks fill them in place.
    func testIntroStylesOpenAtOnce() {
        measure(metrics: introStyleIntervals, options: options) {
            let app = launchIntroStylesEditor()
            openIntroStyles(app, dwell: 0)
            app.terminate()
        }
    }

    /// Closing the panel and opening it again in the same editor session.
    func testIntroStylesReopen() {
        let app = launchIntroStylesEditor()
        openIntroStyles(app, dwell: 1)
        measure(metrics: introStyleIntervals, options: options) {
            closeIntroStyles(app)
            openIntroStyles(app, dwell: 0.5)
        }
        app.terminate()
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

    /// KRI-1846: the main chat pins its end a main-actor turn after the keyboard's layout, not inside it. Raises and
    /// drops the keyboard over a Montage chat of ~100 mixed rows: hitches and CPU say whether the end still follows the
    /// keyboard smoothly; `chat.blankViewport` must stay 0.
    func testKeyboardRiseInALongMixedChat() {
        let app = makeApp(reset: true, ["KRIA_CHAT_SEED_THREADS": "3", "KRIA_CHAT_MIXED_HISTORY": "100"])
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 30))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 10))
        XCTAssertTrue(newChat.wait(for: \.isEnabled, toEqual: true, timeout: 20))
        newChat.tap()
        let composer = app.textFields["Message Kria"]
        XCTAssertTrue(composer.waitForExistence(timeout: 20))
        let conversation = app.otherElements["Conversation history"]
        XCTAssertTrue(conversation.waitForExistence(timeout: 10))
        RunLoop.current.run(until: Date().addingTimeInterval(2))
        // The transcript's side padding: a tap there reaches no row and puts the keyboard away.
        let padding = conversation.coordinate(withNormalizedOffset: CGVector(dx: 0.01, dy: 0.3))
        let measurement = options
        measurement.invocationOptions = [.manuallyStart, .manuallyStop]
        var book = CounterBook(measured: true)
        measure(metrics: [XCTCPUMetric(application: app)] + hitchMetric(app), options: measurement) {
            let before = counters(app)
            startMeasuring()
            composer.tap()
            XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 10))
            RunLoop.current.run(until: Date().addingTimeInterval(1))
            padding.tap()
            XCTAssertTrue(app.keyboards.firstMatch.wait(for: \.exists, toEqual: false, timeout: 10))
            RunLoop.current.run(until: Date().addingTimeInterval(1))
            stopMeasuring()
            book.add(difference(counters(app), before))
        }
        book.report("testKeyboardRiseInALongMixedChat", prefixes: ["chat."],
                    always: ["chat.blankViewport", "chat.scrollToEnd", "chat.squeezedLayout"])
        XCTAssertEqual(counters(app)["chat.blankViewport"] ?? 0, 0, "the chat went blank while the keyboard moved")
    }

    private func hitchMetric(_ app: XCUIApplication) -> [XCTMetric] {
        if #available(iOS 26, *) { return [XCTHitchMetric(application: app)] }
        return []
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
        var book = CounterBook(measured: true)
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
        var book = CounterBook(measured: true)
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
        var book = CounterBook(measured: true)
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

    // MARK: Zero-wait: editing (KRI-1673)

    /// The editor fixture with one text element and a server that accepts Save.
    private var saveEditorEnvironment: [String: String] {
        editorEnvironment.merging(["KRIA_EDITOR_SAVE_FIXTURE": "1"]) { $1 }
    }

    private static let editPrefixes = ["net ", "source", "sha256", "editor."] + commonPrefixes
    private static let editAlways = [
        "editor.frame.admitted", "editor.preview.inPlace", "editor.preview.rebuilt", "editor.preview.inPlaceRefused",
        "editor.preview.build", "editor.preview.failed", "editor.preparingLabel.shown", "source.download", "sha256.files",
    ] + commonAlways

    /// A fresh launch with the editor open on the chat's finished render.
    private func launchEditor(_ environment: [String: String]) -> XCUIApplication {
        let app = makeApp(reset: true, environment)
        app.launch()
        waitForTranscript(app)
        openEditor(app)
        return app
    }

    /// Measures `editor.edit.toFrame` (the edit, or the end of its gesture, to the first admitted frame that shows it)
    /// over `edit`, once per iteration, with the counters each edit moved. `edit` gets the iteration number.
    private func measureEdits(_ test: String, in app: XCUIApplication, stages: [String], _ edit: (Int) -> Void) {
        var book = CounterBook(measured: true)
        var iteration = 0
        var before = counters(app)
        measure(metrics: ([""] + stages).map { interval("editor.edit" + ($0.isEmpty ? ".toFrame" : "." + $0)) }, options: options) {
            edit(iteration)
            iteration += 1
            let frames = before["editor.frame.admitted"] ?? 0
            let after = countersWhen(app, timeout: 15) { ($0["editor.frame.admitted"] ?? 0) > frames }
            book.add(difference(after, before))
            before = after
        }
        book.report(test, prefixes: Self.editPrefixes, always: Self.editAlways)
    }

    /// One character typed into a text element that is on screen.
    func testEditTextToFrame() {
        continueAfterFailure = false
        let app = launchEditor(saveEditorEnvironment)
        let text = editText(in: app)
        measureEdits("testEditTextToFrame", in: app, stages: ["compile", "inPlace", "textStore"]) { _ in text.typeText("a") }
    }

    /// Opens the fixture's text element for typing and returns its field.
    private func editText(in app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let tool = app.buttons["native-editor-tool-text"]
        XCTAssertTrue(tool.waitForExistence(timeout: 20), "The editor has no Text tool", file: file, line: line)
        tool.tap()
        let row = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'native-editor-text-row-'")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10), "The edit has no text", file: file, line: line)
        row.tap()
        let content = app.textViews["native-editor-text-content"]
        XCTAssertTrue(content.waitForExistence(timeout: 10), "The text did not open for editing", file: file, line: line)
        content.tap()
        return content
    }

    /// The first clip's source window made shorter, then longer, by its trailing handle in the Range sheet.
    func testEditTrimToFrame() {
        continueAfterFailure = false
        let app = launchEditor(editorEnvironment)
        let clip = app.descendants(matching: .any)["native-editor-clip-1"].firstMatch
        XCTAssertTrue(clip.waitForExistence(timeout: 20), "The timeline has no first clip")
        clip.tap()
        let range = app.buttons["native-editor-clip-range"]
        XCTAssertTrue(range.waitForExistence(timeout: 10), "The clip offers no Range")
        range.tap()
        let handle = app.descendants(matching: .any)["kria-source-window-trailing"].firstMatch
        XCTAssertTrue(handle.waitForExistence(timeout: 10), "The Range sheet has no trailing handle")
        measureEdits("testEditTrimToFrame", in: app, stages: ["compile"]) { iteration in
            let grip = handle.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
            grip.press(forDuration: 0.05, thenDragTo: grip.withOffset(CGVector(dx: iteration.isMultiple(of: 2) ? -40 : 40, dy: 0)))
        }
    }

    /// The first clip moved down one place in the Reorder sheet and applied.
    func testEditReorderToFrame() {
        continueAfterFailure = false
        let app = launchEditor(editorEnvironment)
        let tool = app.buttons["native-editor-tool-reorder"]
        XCTAssertTrue(tool.waitForExistence(timeout: 20), "The editor has no Reorder tool")
        measureEdits("testEditReorderToFrame", in: app, stages: ["compile", "composition"]) { _ in
            tool.tap()
            let sheet = app.descendants(matching: .any)["native-editor-reorder-list"].firstMatch
            XCTAssertTrue(sheet.waitForExistence(timeout: 10), "The Reorder sheet did not open")
            let first = (sheet.value as? String ?? "").split(separator: ",").first.map(String.init) ?? ""
            app.buttons["native-editor-reorder-down-\(first)"].tap()
            app.buttons["native-editor-reorder-use"].tap()
        }
    }

    /// A text-only Save, then the editor closed and opened again in the same session, as four spans of counters that
    /// meet end to end: `open.*` (launch to just before Save, the text edit included), `save.*` (the Save tap to the
    /// Back tap), `close.*` (the Back tap to the reopen tap, the chat's own warm-up of the editor included) and
    /// `reopen.*` (the reopen tap until the app is quiet). Each span ends once the app has gone quiet, so the downloads,
    /// file hashes and preview builds a step set off land in that step's span. `save.editor.commits` shows the Save
    /// reached the server: a clean editor's Save already reads "Saved".
    func testSaveRebaseDownloads() { saveCloseReopen("testSaveRebaseDownloads", saveEditorEnvironment) }

    /// The same, with the source clips as originals on this phone (`local_required`), as for a creator's own uploads:
    /// those are hashed again whenever the editor resolves them, where downloaded clips are found by their cache key.
    func testSaveRebaseLocalOriginals() {
        saveCloseReopen("testSaveRebaseLocalOriginals", saveEditorEnvironment.merging(["KRIA_EDITOR_LOCAL_SOURCES": "1"]) { $1 })
    }

    /// `testSaveRebaseDownloads` with `editor_source_identity_cache` off: its counters must equal the baseline's.
    func testSaveRebaseDownloadsIdentityCacheOff() {
        saveCloseReopen("testSaveRebaseDownloadsIdentityCacheOff",
                        saveEditorEnvironment.merging(["KRIA_EDITOR_SOURCE_IDENTITY_CACHE": "0"]) { $1 })
    }

    /// `testSaveRebaseDownloads` with `editor_keep_preview_on_save` off: its preview counters must equal the baseline's.
    func testSaveRebaseDownloadsKeepPreviewOff() {
        saveCloseReopen("testSaveRebaseDownloadsKeepPreviewOff",
                        saveEditorEnvironment.merging(["KRIA_EDITOR_KEEP_PREVIEW_ON_SAVE": "0"]) { $1 })
    }

    private func saveCloseReopen(_ test: String, _ environment: [String: String]) {
        continueAfterFailure = false
        let app = launchEditor(environment)
        editText(in: app).typeText(" now")
        app.buttons["native-editor-text-inspector-done"].tap()
        let closeText = app.buttons["native-editor-text-done"]
        if closeText.waitForExistence(timeout: 5) { closeText.tap() }
        let save = app.buttons["native-editor-save"]
        XCTAssertTrue(save.waitForExistence(timeout: 10) && save.isEnabled, "The text edit left nothing to save")
        let beforeSave = waitForQuiet(app)
        save.tap()
        let tapped = Date()
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == 'Saved'"), object: save)
        let reachedSaved = XCTWaiter.wait(for: [saved], timeout: 90) == .completed
        XCTAssertTrue(reachedSaved, "Save never reached Saved; it reads \(save.label)")
        let savedMS = Int(Date().timeIntervalSince(tapped) * 1000)
        let beforeClose = waitForQuiet(app)

        app.buttons["native-editor-back"].tap()
        let open = app.buttons["Open editor"]
        XCTAssertTrue(open.waitForExistence(timeout: 20), "Back did not return to the chat")
        let beforeReopen = waitForQuiet(app)
        open.tap()
        let frames = beforeReopen["editor.frame.admitted"] ?? 0
        let opened = (countersWhen(app, timeout: 60) { ($0["editor.frame.admitted"] ?? 0) > frames }["editor.frame.admitted"] ?? 0) > frames
        XCTAssertTrue(opened, "The reopened editor never showed a frame")
        let afterReopen = waitForQuiet(app)

        let tracked = ["source.download", "sha256.files", "sha256.bytes", "editor.preview.build", "editor.preparingLabel.shown",
                       "editor.preview.rebuilt", "editor.preview.inPlace", "editor.frame.admitted", "editor.commits",
                       "fixture.localOriginal.failed"]
        var reading: [String: Int] = [:]
        for key in tracked { reading["open." + key] = beforeSave[key] ?? 0 }
        for (span, from, to) in [("save", beforeSave, beforeClose), ("close", beforeClose, beforeReopen), ("reopen", beforeReopen, afterReopen)] {
            let delta = difference(to, from)
            for key in tracked { reading["\(span).\(key)"] = delta[key] ?? 0 }
        }
        reading["save.saved"] = reachedSaved ? 1 : 0
        reading["save.toSavedMs"] = savedMS
        reading["reopen.opened"] = opened ? 1 : 0
        for key in ["main.stalls250", "http 5xx", "http dropped"] { reading[key] = afterReopen[key] ?? 0 }

        var book = CounterBook()
        book.add(reading)
        book.report(test, prefixes: ["open.", "save.", "close.", "reopen."] + Self.commonPrefixes, always: Self.commonAlways)
    }

    /// A warm reopen: a fresh launch with the sources an earlier session downloaded still on disk, the editor opened,
    /// closed, and once the chat is quiet again (its own idle warm-up of the editor included) opened a second time.
    /// `editor.requestsBeforeFrame` is every request the app made between that second tap and the first frame it
    /// admitted (API routes and source downloads, read at the frame through `@editor.tap.toFrame`).
    /// `editor.firstLoadReads` counts the editor's own reads (job status, source pool) since launch, so a run where the
    /// editor never loaded anything shows as such.
    func testEditorOpenFromDisk() { editorOpenFromDisk("testEditorOpenFromDisk", editorEnvironment) }

    /// `testEditorOpenFromDisk` with `editor_disk_first_open` off: its counters must equal the baseline's.
    func testEditorOpenFromDiskOff() {
        editorOpenFromDisk("testEditorOpenFromDiskOff", editorEnvironment.merging(["KRIA_EDITOR_DISK_FIRST_OPEN": "0"]) { $1 })
    }

    private func editorOpenFromDisk(_ test: String, _ environment: [String: String]) {
        let editorEnvironment = environment
        continueAfterFailure = false
        launchEditor(editorEnvironment).terminate()
        var book = CounterBook(measured: true)
        measure(metrics: [interval("editor.tap.toFrame"), interval("editor.open")], options: options) {
            let app = makeApp(editorEnvironment)
            app.launch()
            waitForTranscript(app)
            openEditor(app)
            app.buttons["native-editor-back"].tap()
            let open = app.buttons["Open editor"]
            XCTAssertTrue(open.waitForExistence(timeout: 20), "Back did not return to the chat")
            let quiet = waitForQuiet(app)
            let frames = quiet["@editor.tap.toFrame"] ?? 0
            open.tap()
            var reading = countersWhen(app, timeout: 60) { ($0["@editor.tap.toFrame"] ?? 0) > frames }
            let atFrame = reading.filter { $0.key.hasPrefix("@editor.tap.toFrame ") }
            reading["editor.frames"] = (reading["@editor.tap.toFrame"] ?? 0) - frames
            reading["editor.requestsBeforeFrame"] = atFrame
                .filter { $0.key.hasPrefix("@editor.tap.toFrame net ") || $0.key == "@editor.tap.toFrame source.download" }
                .reduce(0) { $0 + $1.value }
            reading["editor.hashesBeforeFrame"] = atFrame["@editor.tap.toFrame sha256.files"] ?? 0
            reading["editor.firstLoadReads"] = quiet.filter { $0.key.hasPrefix("net GET /generative-jobs/") }.reduce(0) { $0 + $1.value }
            book.add(reading)
            app.terminate()
        }
        book.report(test, prefixes: ["net ", "source", "sha256", "editor.", "@editor"] + Self.commonPrefixes,
                    always: ["editor.frames", "editor.requestsBeforeFrame", "editor.hashesBeforeFrame", "editor.firstLoadReads",
                             "source.download", "sha256.files"] + Self.commonAlways)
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
        continueAfterFailure = false
        let environment = ["KRIA_GALLERY_ITEMS": "200"]
        let first = makeApp(reset: true, environment)
        first.launch()
        waitForTranscript(first)
        openGallery(first)
        waitForPoster(first)
        RunLoop.current.run(until: Date().addingTimeInterval(2.5))
        first.terminate()
        var book = CounterBook(measured: true)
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
            book.add(reading)
            app.terminate()
        }
        book.report("testGalleryOpenSlowList", prefixes: ["net ", "gallery.", "poster."] + Self.commonPrefixes,
                    always: ["gallery.rows.shown", "gallery.rowsBeforeList", "gallery.rowMs", "gallery.listDelayMs"] + Self.commonAlways)
    }

    /// Images fetched from the network the second time a screen is shown: the gallery closed and opened again and the
    /// gallery after a relaunch (`gallery.*`), and a chat with clip thumbnails left for another chat and come back to
    /// (`chat.*`). Every count is read once the fetches have stopped, not at a fixed moment.
    func testReopenImageFetches() {
        continueAfterFailure = false
        let gallery = ["KRIA_GALLERY_ITEMS": "200"]
        var app = makeApp(reset: true, gallery)
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        var reading: [String: Int] = [:]
        let first = settledImageFetches(app)
        reading["gallery.first.imageFetches"] = first
        closeGallery(app)
        openGallery(app)
        waitForPoster(app)
        reading["gallery.reopen.imageFetches"] = settledImageFetches(app) - first
        reading["main.stalls250"] = counters(app)["main.stalls250"] ?? 0
        app.terminate()

        app = makeApp(gallery)
        app.launch()
        waitForTranscript(app)
        openGallery(app)
        waitForPoster(app)
        reading["gallery.relaunch.imageFetches"] = settledImageFetches(app)
        reading["main.stalls250", default: 0] += counters(app)["main.stalls250"] ?? 0
        app.terminate()

        app = makeApp(reset: true, ["KRIA_CHAT_SEED_MEDIA": "3"])
        app.launch()
        waitForTranscript(app)
        openChat(app, "Chat 2")
        let rows = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'chat-media-seed-1-'"))
        reading["chat.first.mediaRows"] = rows.firstMatch.waitForExistence(timeout: 15) ? rows.count : 0
        let seen = settledImageFetches(app)
        reading["chat.first.imageFetches"] = seen
        openChat(app, "Chat 3")
        let away = settledImageFetches(app)
        reading["chat.other.imageFetches"] = away - seen
        openChat(app, "Chat 2")
        reading["chat.reopen.mediaRows"] = rows.firstMatch.waitForExistence(timeout: 15) ? rows.count : 0
        reading["chat.reopen.imageFetches"] = settledImageFetches(app) - away
        let last = counters(app)
        reading["main.stalls250", default: 0] += last["main.stalls250"] ?? 0
        reading["http 5xx"] = last["http 5xx"] ?? 0
        reading["http dropped"] = last["http dropped"] ?? 0
        app.terminate()

        var book = CounterBook()
        book.add(reading)
        book.report("testReopenImageFetches", prefixes: ["gallery.", "chat."] + Self.commonPrefixes,
                    always: ["gallery.first.imageFetches", "gallery.reopen.imageFetches", "gallery.relaunch.imageFetches",
                             "chat.first.imageFetches", "chat.reopen.imageFetches", "chat.first.mediaRows"] + Self.commonAlways)
    }

    /// `poster.network` once it has not moved for two seconds.
    private func settledImageFetches(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) -> Int {
        waitForQuiet(app, prefixes: ["poster.network"], idleNetwork: false, file: file, line: line)["poster.network"] ?? 0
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
