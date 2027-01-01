import Foundation
import OSLog
import Photos

/// KRI-1991: job-log breadcrumbs for the seeded Year Recap UI tests on a hosted simulator, read without the result bundle.
///
/// Debug builds launched with `KRIA_RECAP_DIAGNOSTICS=1` only; Release builds compile every call to nothing. Each
/// event is one unified-log line `KRIRECAP-DIAG <event>` (subsystem `com.kria.app`, category `recap-diag`), which
/// ci.yml's recap step prints from the simulator's log when it ends, pass or fail. From the first event on, a watchdog
/// thread adds a line when the main thread has not answered for 3, 10, 30, 60 and 120 s, naming the last event before
/// it, and one when it answers again: while the main thread is stuck, accessibility queries time out and the test
/// itself can read nothing from the app. After 20 such lines in one launch it reports only stalls of 30 s or more.
enum RecapDiagnostics {
    typealias Audit = @Sendable (String, [String: Double]) async -> Void

    static func record(_ event: @autoclosure () -> String) {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return }
        RecapDiagnosticsLog.shared.record(event())
        #endif
    }

    /// The Photos access the app has now, by name ("" when diagnostics are off).
    static func photos() -> String {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return "" }
        return name(PHPhotoLibrary.authorizationStatus(for: .readWrite))
        #else
        return ""
        #endif
    }

    static func name(_ status: PHAuthorizationStatus) -> String {
        switch status {
        case .notDetermined: "notDetermined"
        case .restricted: "restricted"
        case .denied: "denied"
        case .authorized: "authorized"
        case .limited: "limited"
        @unknown default: "status\(status.rawValue)"
        }
    }

    /// What `RecapBuilder.inventory` found for `year`: how many photos and videos, and the first and last capture dates.
    static func inventory(year: Int, selection: Int?, assets: PHFetchResult<PHAsset>) {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return }
        var videos = 0
        for index in 0..<assets.count where assets.object(at: index).mediaType == .video { videos += 1 }
        let format = ISO8601DateFormatter()
        let first = assets.firstObject?.creationDate.map { format.string(from: $0) } ?? "none"
        let last = assets.lastObject?.creationDate.map { format.string(from: $0) } ?? "none"
        let scope = selection.map { "selection=\($0)" } ?? "selection=all"
        RecapDiagnosticsLog.shared.record("inventory year=\(year) \(scope) count=\(assets.count) videos=\(videos) first=\(first) last=\(last)")
        #endif
    }

    /// `RecapBuilder.make(audit:)`'s own checkpoints, timed from `start` (system uptime). Nil when diagnostics are off,
    /// so an ordinary build keeps its audit-free path.
    static func buildAudit(since start: Double) -> Audit? {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return nil }
        return { phase, stats in
            let elapsed = Int((ProcessInfo.processInfo.systemUptime - start) * 1000)
            let detail = stats.sorted { $0.key < $1.key }.map { key, value in
                value.rounded() == value ? "\(key)=\(Int(value))" : "\(key)=\(String(format: "%.2f", value))"
            }.joined(separator: " ")
            RecapDiagnosticsLog.shared.record("build \(phase) +\(elapsed)ms \(detail)")
        }
        #else
        return nil
        #endif
    }
}

#if DEBUG
private final class RecapDiagnosticsLog: @unchecked Sendable {
    static let enabled = ProcessInfo.processInfo.environment["KRIA_RECAP_DIAGNOSTICS"] == "1"
    static let shared = RecapDiagnosticsLog()
    private let log = Logger(subsystem: "com.kria.app", category: "recap-diag")
    private let lock = NSLock()
    private var last = "launch"
    private var watching = false

    func record(_ event: String) {
        lock.lock()
        last = event
        let start = !watching
        watching = true
        lock.unlock()
        log.notice("KRIRECAP-DIAG \(event, privacy: .public)")
        if start { watch() }
    }

    private func latest() -> String {
        lock.lock(); defer { lock.unlock() }
        return last
    }

    /// One ping at a time to the main queue, a quarter second apart. At most six lines per stall.
    private func watch() {
        let thread = Thread { [self] in
            var lines = 0
            while true {
                let answered = DispatchSemaphore(value: 0)
                let sent = DispatchTime.now()
                DispatchQueue.main.async { answered.signal() }
                var blocked = 0
                for limit in [3, 10, 30, 60, 120] {
                    if answered.wait(timeout: sent + .seconds(limit)) == .success { break }
                    blocked = limit
                    guard lines < 20 || limit >= 30 else { continue }
                    lines += 1
                    log.notice("KRIRECAP-DIAG main blocked \(limit, privacy: .public)s, last event: \(self.latest(), privacy: .public)")
                }
                if blocked == 120 { answered.wait() }
                if blocked > 0, lines < 20 || blocked >= 30 {
                    lines += 1
                    let waited = Int((DispatchTime.now().uptimeNanoseconds - sent.uptimeNanoseconds) / 1_000_000)
                    log.notice("KRIRECAP-DIAG main answered after \(waited, privacy: .public) ms")
                }
                Thread.sleep(forTimeInterval: 0.25)
            }
        }
        thread.name = "kria.recap-diagnostics"
        thread.qualityOfService = .userInteractive
        thread.start()
    }
}
#endif
