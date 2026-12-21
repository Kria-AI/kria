import XCTest
@testable import Kria

/// KRI-1849: the app closed twice on the way from the editor back to the chat and left nothing anyone could read. The
/// marker says whether the last run ended while the app was on screen (iOS ended it: a crash, a watchdog or a memory
/// kill) and what it was doing; iOS's own reports arrive through MetricKit at the next launch.
///
/// Written down before the code, the ways this could fail:
/// - the marker is cleared before it is read, so a close is never reported;
/// - a run that left the screen first (pressed Home, swiped to the app switcher, force-quit) is reported as a close;
/// - one close is reported at every launch after it;
/// - a missing or damaged marker file crashes the launch or reports a close that did not happen;
/// - a step from long ago blames a later, unrelated close on the editor;
/// - an iOS report whose shape is unexpected crashes the parser;
/// - the frames come from a thread other than the one iOS blamed;
/// - the record carries more than codes, iOS's reason and binary names with offsets (never anything a creator made);
/// - iOS's free-text reason (its description can name files, URLs or other apps) reaches the diagnostics file or the
///   public Console log, cut short but not cleaned, instead of only its namespace and code (review on #2857);
/// - a reason in another shape, or a "namespace" or "code" that is really words, is kept as if it were a code;
/// - the fields are cleaned but the path from iOS's crash report to the two outputs (the saved diagnostics file and
///   the Console line) still carries the raw reason;
/// - normal exits alone write a row that pushes a failure out of the diagnostics ring.
final class AppExitDiagnosticsTests: XCTestCase {
    private var directory: URL!
    private let launch = Date(timeIntervalSince1970: 1_800_000_000)

    override func setUpWithError() throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("app-run-\(UUID().uuidString)")
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: directory)
    }

    /// A new store reads what the last one wrote, as the next launch does.
    private func nextLaunch() -> AppRunMarkerStore { AppRunMarkerStore(directory: directory) }

    func testARunThatEndedOnScreenIsReportedAtTheNextLaunchWithItsBuildAndLastStep() {
        let first = nextLaunch()
        XCTAssertNil(first.beginRun(build: "2240", now: launch), "a first launch has nothing to report")
        first.setOnScreen(true)
        first.step("editor-return", now: launch.addingTimeInterval(412))

        let previous = nextLaunch().beginRun(build: "2241", now: launch.addingTimeInterval(900))

        XCTAssertEqual(previous?.build, "2240")
        XCTAssertEqual(previous?.step, "editor-return")
        let fields = previous.map { AppExitReport.endedOnScreenFields($0, build: "2241") }
        XCTAssertEqual(fields, ["build": "2240", "thisBuild": "2241", "step": "editor-return", "stepAtRunS": "412"])
    }

    func testARunThatLeftTheScreenFirstIsNotReported() {
        let first = nextLaunch()
        _ = first.beginRun(build: "2240", now: launch)
        first.setOnScreen(true)
        first.step("editor-return", now: launch.addingTimeInterval(5))
        first.setOnScreen(false)

        XCTAssertNil(nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(60)),
                     "leaving the screen (Home, the app switcher, a force-quit after it) is not a close")
    }

    func testAReportedCloseIsReportedOnceNotAtEveryLaunchAfterIt() {
        let first = nextLaunch()
        _ = first.beginRun(build: "2240", now: launch)
        first.setOnScreen(true)
        XCTAssertNotNil(nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(60)))

        XCTAssertNil(nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(120)),
                     "the launch that reported the close started a fresh marker, and that run never came on screen")
    }

    func testADamagedMarkerReportsNothingAndIsReplaced() throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try Data("{\"build\":".utf8).write(to: directory.appendingPathComponent("kria-app-run.json"))

        let store = nextLaunch()
        XCTAssertNil(store.beginRun(build: "2240", now: launch))
        store.setOnScreen(true)
        XCTAssertNotNil(nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(60)),
                        "the damaged file was replaced by a readable marker")
    }

    func testClearingAStepLeavesALaterStepInPlace() {
        let store = nextLaunch()
        _ = store.beginRun(build: "2240", now: launch)
        store.setOnScreen(true)
        store.step("editor-return", now: launch.addingTimeInterval(1))
        store.clearStep("editor-return")
        store.step("export", now: launch.addingTimeInterval(2))
        store.clearStep("editor-return")

        let previous = nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(60))
        XCTAssertEqual(previous?.step, "export", "clearing the editor's step must not wipe a step set after it")
        XCTAssertEqual(previous.map { AppExitReport.endedOnScreenFields($0, build: "2240") }?["stepAtRunS"], "2")
    }

    func testAClearedStepIsReportedAsNone() {
        let store = nextLaunch()
        _ = store.beginRun(build: "2240", now: launch)
        store.setOnScreen(true)
        store.step("editor-return", now: launch.addingTimeInterval(1))
        store.clearStep("editor-return")

        let previous = nextLaunch().beginRun(build: "2240", now: launch.addingTimeInterval(60))
        XCTAssertEqual(previous.map { AppExitReport.endedOnScreenFields($0, build: "2240") },
                       ["build": "2240", "thisBuild": "2240", "step": "none"])
    }

    // MARK: - iOS's reports (MetricKit)

    /// The shape of `MXCallStackTree.jsonRepresentation()`: a root frame is where the thread was, its sub-frames
    /// the callers below it.
    private func callStacks(attributedIndex: Int?) -> Data {
        func frame(_ binary: String, _ offset: Int, _ callers: [[String: Any]] = []) -> [String: Any] {
            ["binaryUUID": "70B89F27-1634-3580-A695-57CDB41D7743", "offsetIntoBinaryTextSegment": offset,
             "sampleCount": 1, "binaryName": binary, "address": 7_210_909_624, "subFrames": callers]
        }
        let background = frame("libsystem_kernel.dylib", 0x1234, [frame("libdispatch.dylib", 0x99)])
        let main = frame("SwiftUI", 0x3a_bc10, [frame("SwiftUICore", 0x51_0000, [frame("Kria", 0x1f_2e40,
            [frame("UIKitCore", 0x88, [frame("CoreFoundation", 0x77, [frame("GraphicsServices", 0x66,
            [frame("Kria", 0x10)])])])])])])
        let stacks = [background, main].enumerated().map { index, root in
            ["threadAttributed": index == attributedIndex, "callStackRootFrames": [root]] as [String: Any]
        }
        return try! JSONSerialization.data(withJSONObject: ["callStackPerThread": true, "callStacks": stacks])
    }

    func testTheFramesComeFromTheThreadIOSBlamedTopFirst() {
        XCTAssertEqual(AppExitReport.topFrames(callStackJSON: callStacks(attributedIndex: 1), limit: 4),
                       "SwiftUI+0x3abc10 SwiftUICore+0x510000 Kria+0x1f2e40 UIKitCore+0x88")
    }

    func testWithNoThreadBlamedTheFirstThreadIsUsed() {
        XCTAssertEqual(AppExitReport.topFrames(callStackJSON: callStacks(attributedIndex: nil), limit: 6),
                       "libsystem_kernel.dylib+0x1234 libdispatch.dylib+0x99")
    }

    func testAReportOfAnUnexpectedShapeGivesNoFramesAndDoesNotCrash() {
        XCTAssertEqual(AppExitReport.topFrames(callStackJSON: Data("not json".utf8)), "")
        XCTAssertEqual(AppExitReport.topFrames(callStackJSON: Data("{\"callStacks\":[{\"callStackRootFrames\":[{}]}]}".utf8)), "")
        XCTAssertEqual(AppExitReport.topFrames(callStackJSON: Data("[1,2]".utf8)), "")
    }

    func testACrashReportKeepsIOSReasonCodesAndFramesNeverTheReasonText() {
        let reason = "Namespace FRONTBOARD, Code 0x8BADF00D, Description: scene-update watchdog transgression: "
            + "/private/var/mobile/Containers/Data/Application/Documents/Holiday in Lisbon.mov"
        let fields = AppExitReport.crashFields(signal: 9, exceptionType: 10, exceptionCode: 0, reason: reason,
                                               build: "2240", frames: "SwiftUI+0x3abc10")
        XCTAssertEqual(fields, ["signal": "9", "exceptionType": "10", "exceptionCode": "0", "reasonNamespace": "FRONTBOARD",
                                "reasonCode": "0x8badf00d", "build": "2240", "frames": "SwiftUI+0x3abc10"],
                       "a watchdog kill is still named by its namespace and code")
        XCTAssertFalse(fields.values.contains { $0.contains("Holiday") || $0.contains("Description") || $0.contains("/") },
                       "none of the reason's text is kept")

        let signal = AppExitReport.crashFields(signal: 11, exceptionType: nil, exceptionCode: nil,
                                               reason: "Namespace SIGNAL, Code 11 Segmentation fault: 11", build: "2240",
                                               frames: "")
        XCTAssertEqual(signal["reasonNamespace"], "SIGNAL")
        XCTAssertEqual(signal["reasonCode"], "11", "a decimal code ends at the space before its text")

        let unknown = ["build": "unknown", "frames": "none"]
        for text in [
            "Holiday in Lisbon.mov could not be opened",          // another shape
            "Namespace holiday video, Code 12",                   // a namespace that is words
            "Namespace FRONTBOARD, Code watchdog",                // a code that is a word
            "Namespace FRONTBOARD, Code 0x8badf00dcafe12345678",  // a hex code longer than 64 bits
            "Namespace FRONTBOARD, Code 0x",                      // a hex code with no digits
            "Namespace FRONTBÖARD, Code 1",                       // a namespace outside A-Z
        ] {
            XCTAssertEqual(AppExitReport.crashFields(signal: nil, exceptionType: nil, exceptionCode: nil, reason: text,
                                                     build: nil, frames: ""), unknown, "nothing kept from \(text)")
        }
        XCTAssertEqual(AppExitReport.crashFields(signal: nil, exceptionType: nil, exceptionCode: nil, reason: nil,
                                                 build: nil, frames: ""), unknown)
    }

    /// Review on #2857: the same crash fields go to the saved diagnostics file and to the public Console log, so a sample
    /// reason's text must be absent from both, with its namespace and code still there.
    func testACrashReportsReasonTextIsInNeitherTheDiagnosticsFileNorTheConsoleLine() throws {
        let diagnostics = FileManager.default.temporaryDirectory.appendingPathComponent("exit-diag-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: diagnostics, withIntermediateDirectories: true)
        NativePreviewDiagnostics.directoryOverride = diagnostics
        defer {
            NativePreviewDiagnostics.directoryOverride = nil
            try? FileManager.default.removeItem(at: diagnostics)
        }
        let sentinel = "Holiday-in-Lisbon-7Q2X"
        let reason = "Namespace FRONTBOARD, Code 0x8badf00d, Description: scene-update watchdog transgression: "
            + "/private/var/mobile/Containers/Data/Application/Documents/\(sentinel).mov"

        let consoleLine = AppExitDiagnostics.recordCrash(signal: 9, exceptionType: 10, exceptionCode: 0, reason: reason,
                                                         build: "2240", frames: "SwiftUI+0x3abc10")
        let saved = try String(contentsOf: diagnostics.appendingPathComponent("native-preview-diagnostics.json"),
                               encoding: .utf8)

        for (output, text) in [("Console line", consoleLine), ("diagnostics file", saved)] {
            XCTAssertFalse(text.contains(sentinel), "the reason's text is not in the \(output)")
            XCTAssertFalse(text.contains("Description"), "the reason's description is not in the \(output)")
            XCTAssertTrue(text.contains("FRONTBOARD") && text.contains("0x8badf00d"),
                          "the \(output) still names the watchdog kill by its namespace and code")
        }
        XCTAssertTrue(consoleLine.hasPrefix("ios-crash-report "), "the Console line is the crash record")
    }

    func testAHangReportKeepsItsLengthAndFrames() {
        XCTAssertEqual(AppExitReport.hangFields(seconds: 9.64, build: "2240", frames: "SwiftUI+0x3abc10"),
                       ["hangMs": "9640", "build": "2240", "frames": "SwiftUI+0x3abc10"])
    }

    func testOnlyAbnormalForegroundExitsWriteARow() {
        XCTAssertNil(AppExitReport.foregroundExitFields(["normal": 14, "watchdog": 0, "memoryLimit": 0]),
                     "normal exits alone write nothing")
        XCTAssertEqual(AppExitReport.foregroundExitFields(["normal": 14, "watchdog": 2, "memoryLimit": 0, "badAccess": 1]),
                       ["watchdog": "2", "badAccess": "1"])
    }
}
