import Foundation
import OSLog
import Photos

/// KRI-1991: job-log breadcrumbs for the seeded Year Recap UI tests on a hosted simulator, read without the result bundle.
///
/// Debug builds launched with `KRIA_RECAP_DIAGNOSTICS=1` only; Release builds compile every call to nothing. Each
/// event is one line `KRIRECAP-DIAG <event>`, written twice: to the unified log (subsystem `com.kria.app`, category
/// `recap-diag`) and, with the time and process id, appended to `Library/Caches/recap-diagnostics.log`. The file does
/// not depend on `logd`, which can drop a process's lines; ci.yml's recap step reads it from the host while the tests
/// run and prints it when they end, pass or fail.
///
/// From the first event on, a watchdog thread adds a line when the main thread has not answered for 3, 10, 30, 60 and
/// 120 s, naming the last event before it, and one when it answers again (after 20 such lines in one launch, only
/// stalls of 30 s or more). While `RecapBuilder.make` runs, a heartbeat every 5 s gives the process's CPU time, memory
/// footprint and thread count: a build that stops logging with a steady heartbeat is waiting or working; one whose
/// heartbeat stops too is a process that no longer runs (at most 60 heartbeats per launch).
enum RecapDiagnostics {
    typealias Audit = @Sendable (String, [String: Double]) async -> Void

    static func record(_ event: @autoclosure () -> String) {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return }
        RecapDiagnosticsLog.shared.record(event())
        #endif
    }

    /// Marks `RecapBuilder.make` running (heartbeats on) or finished.
    static func building(_ running: Bool) {
        #if DEBUG
        guard RecapDiagnosticsLog.enabled else { return }
        RecapDiagnosticsLog.shared.building(running)
        #endif
    }

    /// Milliseconds since `start` (system uptime), for step timings.
    static func since(_ start: TimeInterval) -> Int {
        Int((ProcessInfo.processInfo.systemUptime - start) * 1000)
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
    private let logger = Logger(subsystem: "com.kria.app", category: "recap-diag")
    private let lock = NSLock()
    private var last = "launch"
    private var watching = false
    private var buildStart: TimeInterval?
    private var file: FileHandle?
    private var fileOpened = false

    func record(_ event: String) {
        lock.lock()
        last = event
        let start = !watching
        watching = true
        lock.unlock()
        log(event)
        if start { watch() }
    }

    func building(_ running: Bool) {
        lock.lock(); defer { lock.unlock() }
        buildStart = running ? ProcessInfo.processInfo.systemUptime : nil
    }

    private func latest() -> String {
        lock.lock(); defer { lock.unlock() }
        return last
    }

    private func buildSeconds() -> Int? {
        lock.lock(); defer { lock.unlock() }
        return buildStart.map { Int(ProcessInfo.processInfo.systemUptime - $0) }
    }

    /// One line to the unified log and one to the file, which is opened on first use.
    private func log(_ event: String) {
        logger.notice("KRIRECAP-DIAG \(event, privacy: .public)")
        let line = String(format: "%.3f pid=%d KRIRECAP-DIAG ", Date().timeIntervalSince1970, getpid()) + event + "\n"
        lock.lock(); defer { lock.unlock() }
        if !fileOpened {
            fileOpened = true
            let url = URL.cachesDirectory.appending(path: "recap-diagnostics.log")
            if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil) }
            file = try? FileHandle(forWritingTo: url)
            _ = try? file?.seekToEnd()
        }
        try? file?.write(contentsOf: Data(line.utf8))
    }

    /// The process's CPU time in seconds, memory footprint in MB and thread count (-1 when unreadable).
    private static func usage() -> (cpu: Double, footprint: Int, threads: Int) {
        var times = rusage()
        getrusage(RUSAGE_SELF, &times)
        let cpu = Double(times.ru_utime.tv_sec + times.ru_stime.tv_sec)
            + Double(Int(times.ru_utime.tv_usec) + Int(times.ru_stime.tv_usec)) / 1_000_000
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let read = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        let footprint = read == KERN_SUCCESS ? Int(info.phys_footprint / 1_048_576) : -1
        var list: thread_act_array_t?
        var listed: mach_msg_type_number_t = 0
        var threads = -1
        if task_threads(mach_task_self_, &list, &listed) == KERN_SUCCESS, let list {
            threads = Int(listed)
            for index in 0..<threads { mach_port_deallocate(mach_task_self_, list[index]) }
            vm_deallocate(mach_task_self_, vm_address_t(UInt(bitPattern: list)),
                          vm_size_t(threads * MemoryLayout<thread_act_t>.stride))
        }
        return (cpu, footprint, threads)
    }

    private func watch() {
        // One ping at a time to the main queue, a quarter second apart. At most six lines per stall.
        let watchdog = Thread { [self] in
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
                    log("main blocked \(limit)s, last event: \(latest())")
                }
                if blocked == 120 { answered.wait() }
                if blocked > 0, lines < 20 || blocked >= 30 {
                    lines += 1
                    let waited = Int((DispatchTime.now().uptimeNanoseconds - sent.uptimeNanoseconds) / 1_000_000)
                    log("main answered after \(waited) ms")
                }
                Thread.sleep(forTimeInterval: 0.25)
            }
        }
        watchdog.name = "kria.recap-diagnostics"
        watchdog.qualityOfService = .userInteractive
        watchdog.start()
        // Every 5 s while a build runs; CPU is also given as the change since the previous heartbeat.
        let heartbeat = Thread { [self] in
            var beats = 0
            var previous = Self.usage().cpu
            while beats < 60 {
                Thread.sleep(forTimeInterval: 5)
                let now = Self.usage()
                defer { previous = now.cpu }
                guard let seconds = buildSeconds() else { continue }
                beats += 1
                log(String(format: "heartbeat build +%lds cpu=%.1fs (+%.1fs in 5s) footprint=%ldMB threads=%ld, last event: ",
                            seconds, now.cpu, now.cpu - previous, now.footprint, now.threads) + latest())
            }
        }
        heartbeat.name = "kria.recap-heartbeat"
        heartbeat.qualityOfService = .userInteractive
        heartbeat.start()
    }
}
#endif
