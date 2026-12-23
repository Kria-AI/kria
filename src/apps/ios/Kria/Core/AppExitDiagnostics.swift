import Foundation
import MetricKit
import os
import UIKit

/// KRI-1849: the app closed twice on the way from the editor back to the chat and left nothing the team could read. Two
/// records now say how a run ended: a marker that knows whether the last run ended while the app was on screen (so iOS
/// ended it: a crash, a watchdog or a memory kill) and what it was doing, and iOS's own crash, hang and exit reports,
/// which MetricKit delivers at a later launch. Both go to the device diagnostics file and the release log. Nothing leaves
/// the phone: whether a short technical note may be sent is the owner's question (U1, shared with KRI-1810).
enum AppExitDiagnostics {
    private static let log = Logger(subsystem: "com.kria.app", category: "app-exit")

    /// Once per launch, from `application(_:didFinishLaunchingWithOptions:)`.
    @MainActor static func start(marker: AppRunMarkerStore = .shared) {
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "unknown"
        let previous = marker.beginRun(build: build)
        if let previous { record("app-ended-on-screen", AppExitReport.endedOnScreenFields(previous, build: build)) }
        #if DEBUG
        PerfCounters.shared.set("app.previousRunEndedOnScreen", previous == nil ? 0 : 1)
        if let step = previous?.step { PerfCounters.shared.set("app.previousRunStep.\(step)", 1) }
        #endif
        // Inactive counts as off screen: Home, the app switcher and a phone call all pass through it, so a force-quit or
        // a backgrounded app that iOS later ends is never reported as a close the creator saw.
        let center = NotificationCenter.default
        _ = center.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: nil) { _ in
            marker.setOnScreen(true)
        }
        _ = center.addObserver(forName: UIApplication.willResignActiveNotification, object: nil, queue: nil) { _ in
            marker.setOnScreen(false)
        }
        _ = center.addObserver(forName: UIApplication.willTerminateNotification, object: nil, queue: nil) { _ in
            marker.setOnScreen(false)
        }
        MXMetricManager.shared.add(AppExitReports.shared)
    }

    /// One event in the diagnostics file and one line in the release log. Returns the line it logged.
    @discardableResult static func record(_ stage: String, _ fields: [String: String]) -> String {
        NativePreviewDiagnostics.record(stage, fields: fields)
        let line = ([stage] + fields.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }).joined(separator: " ")
        log.error("\(line, privacy: .public)")
        return line
    }

    /// iOS's crash report, reduced by `AppExitReport.crashFields` (the reason's namespace and code, never its text),
    /// written to both outputs. Returns the Console line.
    @discardableResult static func recordCrash(signal: Int?, exceptionType: Int?, exceptionCode: Int?, reason: String?,
                                               build: String?, frames: String) -> String {
        record("ios-crash-report", AppExitReport.crashFields(signal: signal, exceptionType: exceptionType,
                                                             exceptionCode: exceptionCode, reason: reason,
                                                             build: build, frames: frames))
    }
}

/// How the current run stands, kept in one small file so the next launch can read how this one ended.
struct AppRunMarker: Codable, Equatable, Sendable {
    var build: String
    var launchedAt: Date
    var onScreen = false
    /// The last named step (`editor-return`), until it is cleared or another step replaces it.
    var step: String?
    var stepAt: Date?
}

/// Reads and writes `AppRunMarker`. Writes are synchronous and tiny (a few hundred bytes): a kill seconds later must
/// still find them on disk.
final class AppRunMarkerStore: @unchecked Sendable {
    static let shared = AppRunMarkerStore(directory: URL.applicationSupportDirectory)

    private let file: URL
    private let lock = NSLock()
    private var current: AppRunMarker?

    init(directory: URL) {
        file = directory.appendingPathComponent("kria-app-run.json")
    }

    /// Starts this run's marker. Returns the last run's marker when that run ended on screen, else nil (a first launch,
    /// a run that left the screen first, or a file that cannot be read).
    func beginRun(build: String, now: Date = Date()) -> AppRunMarker? {
        lock.lock(); defer { lock.unlock() }
        let previous = (try? Data(contentsOf: file)).flatMap { try? JSONDecoder().decode(AppRunMarker.self, from: $0) }
        current = AppRunMarker(build: build, launchedAt: now)
        write()
        return previous?.onScreen == true ? previous : nil
    }

    func setOnScreen(_ onScreen: Bool) {
        update { $0.onScreen = onScreen }
    }

    func step(_ name: String, now: Date = Date()) {
        update { $0.step = name; $0.stepAt = now }
    }

    /// Clears `name` while it is still the last step; a step set after it stays.
    func clearStep(_ name: String) {
        update { marker in
            guard marker.step == name else { return }
            marker.step = nil
            marker.stepAt = nil
        }
    }

    private func update(_ change: (inout AppRunMarker) -> Void) {
        lock.lock(); defer { lock.unlock() }
        guard var marker = current else { return }
        change(&marker)
        guard marker != current else { return }
        current = marker
        write()
    }

    /// Called with the lock held.
    private func write() {
        guard let current, let data = try? JSONEncoder().encode(current) else { return }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: file, options: .atomic)
    }
}

/// The fields each record keeps: build numbers, codes, the namespace and code of iOS's reason, and binary names with
/// offsets (which a matching build's symbols turn into function names). Never free text, and never anything a creator
/// typed, filmed or made: the record also goes to the public Console log.
enum AppExitReport {
    static func endedOnScreenFields(_ previous: AppRunMarker, build: String) -> [String: String] {
        var fields = ["build": previous.build, "thisBuild": build, "step": previous.step ?? "none"]
        if previous.step != nil, let at = previous.stepAt {
            fields["stepAtRunS"] = String(Int(at.timeIntervalSince(previous.launchedAt)))
        }
        return fields
    }

    /// `binary+0xoffset` for the top `limit` frames of the thread iOS blamed (the first thread when it blamed none),
    /// from `MXCallStackTree.jsonRepresentation()`. Empty for a shape it does not know.
    static func topFrames(callStackJSON: Data, limit: Int = 6) -> String {
        guard let tree = try? JSONSerialization.jsonObject(with: callStackJSON) as? [String: Any],
              let stacks = tree["callStacks"] as? [[String: Any]], let first = stacks.first else { return "" }
        let stack = stacks.first { $0["threadAttributed"] as? Bool == true } ?? first
        var frame = (stack["callStackRootFrames"] as? [[String: Any]])?.first
        var frames: [String] = []
        while let current = frame, frames.count < limit {
            guard let binary = current["binaryName"] as? String,
                  let offset = (current["offsetIntoBinaryTextSegment"] as? NSNumber)?.intValue else { break }
            frames.append("\(binary.prefix(60))+0x\(String(offset, radix: 16))")
            frame = (current["subFrames"] as? [[String: Any]])?.first
        }
        return frames.joined(separator: " ")
    }

    static func crashFields(signal: Int?, exceptionType: Int?, exceptionCode: Int?, reason: String?, build: String?,
                            frames: String) -> [String: String] {
        var fields = ["build": build ?? "unknown", "frames": frames.isEmpty ? "none" : frames]
        if let signal { fields["signal"] = String(signal) }
        if let exceptionType { fields["exceptionType"] = String(exceptionType) }
        if let exceptionCode { fields["exceptionCode"] = String(exceptionCode) }
        fields.merge(reasonCodes(reason)) { current, _ in current }
        return fields
    }

    /// iOS's reason ("Namespace FRONTBOARD, Code 0x8badf00d, Description: …" names a watchdog kill) reduced to its
    /// namespace and code. The description is free text that can name files, URLs or other apps, so it is never kept;
    /// a reason in any other shape keeps nothing.
    static func reasonCodes(_ reason: String?) -> [String: String] {
        let lead = "Namespace ", codeLead = ", Code "
        guard let reason, reason.hasPrefix(lead), let codeRange = reason.range(of: codeLead) else { return [:] }
        let namespace = reason[reason.index(reason.startIndex, offsetBy: lead.count)..<codeRange.lowerBound]
        let code = reason[codeRange.upperBound...].prefix { $0 != "," && $0 != " " }.lowercased()
        let digits: ClosedRange<Unicode.Scalar> = "0"..."9"
        let capitals: ClosedRange<Unicode.Scalar> = "A"..."Z"
        let hexLetters: ClosedRange<Unicode.Scalar> = "a"..."f"
        let isNamespace = namespace.unicodeScalars.allSatisfy { capitals.contains($0) || $0 == "_" }
            && (1...32).contains(namespace.unicodeScalars.count)
        let isCode: Bool
        if code.hasPrefix("0x") {
            let hex = code.dropFirst(2).unicodeScalars
            isCode = (1...16).contains(hex.count) && hex.allSatisfy { digits.contains($0) || hexLetters.contains($0) }
        } else {
            isCode = (1...20).contains(code.unicodeScalars.count) && code.unicodeScalars.allSatisfy { digits.contains($0) }
        }
        guard isNamespace, isCode else { return [:] }
        return ["reasonNamespace": String(namespace), "reasonCode": code]
    }

    static func hangFields(seconds: Double, build: String?, frames: String) -> [String: String] {
        ["hangMs": String(Int((seconds * 1000).rounded())), "build": build ?? "unknown",
         "frames": frames.isEmpty ? "none" : frames]
    }

    /// The abnormal foreground exits iOS counted (a memory-limit kill leaves no crash report, only this count), or nil
    /// when there were none: normal exits alone would only push failures out of the diagnostics ring.
    static func foregroundExitFields(_ counts: [String: Int]) -> [String: String]? {
        let abnormal = counts.filter { $0.key != "normal" && $0.value > 0 }
        return abnormal.isEmpty ? nil : abnormal.mapValues { String($0) }
    }
}

/// Receives iOS's reports. Diagnostics (crashes, hangs) arrive at the launch after they happen; metrics (exit counts)
/// about once a day. On any thread.
final class AppExitReports: NSObject, MXMetricManagerSubscriber, Sendable {
    static let shared = AppExitReports()

    func didReceive(_ payloads: [MXDiagnosticPayload]) {
        for payload in payloads {
            for crash in payload.crashDiagnostics ?? [] {
                AppExitDiagnostics.recordCrash(
                    signal: crash.signal?.intValue, exceptionType: crash.exceptionType?.intValue,
                    exceptionCode: crash.exceptionCode?.intValue, reason: crash.terminationReason,
                    build: crash.metaData.applicationBuildVersion,
                    frames: AppExitReport.topFrames(callStackJSON: crash.callStackTree.jsonRepresentation()))
            }
            for hang in payload.hangDiagnostics ?? [] {
                AppExitDiagnostics.record("ios-hang-report", AppExitReport.hangFields(
                    seconds: hang.hangDuration.converted(to: .seconds).value,
                    build: hang.metaData.applicationBuildVersion,
                    frames: AppExitReport.topFrames(callStackJSON: hang.callStackTree.jsonRepresentation())))
            }
        }
    }

    func didReceive(_ payloads: [MXMetricPayload]) {
        for payload in payloads {
            guard let exits = payload.applicationExitMetrics?.foregroundExitData else { continue }
            let counts = [
                "normal": exits.cumulativeNormalAppExitCount,
                "watchdog": exits.cumulativeAppWatchdogExitCount,
                "memoryLimit": exits.cumulativeMemoryResourceLimitExitCount,
                "badAccess": exits.cumulativeBadAccessExitCount,
                "abnormal": exits.cumulativeAbnormalExitCount,
                "illegalInstruction": exits.cumulativeIllegalInstructionExitCount,
            ]
            if let fields = AppExitReport.foregroundExitFields(counts) {
                AppExitDiagnostics.record("ios-foreground-exits", fields)
            }
        }
    }
}
