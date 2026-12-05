import Foundation
import UIKit

/// The PUT of a finished iPhone export, run in a background `URLSession` (KRI-1693).
///
/// A suspended app gets about 30 s, and a 55 MB first export needed about 40 s to upload
/// on a normal connection (device test 2026-12-05, job 4567e756). The old foreground
/// session died with the app, so the export waited until the creator reopened Kria. A
/// background session lets iOS keep sending the file after Kria leaves the screen. The
/// API then publishes uploaded bytes whose phone never sent `complete`
/// (`tasks.finalize_uploaded_device_exports`).
///
/// Failure modes: docs/reviews/kri-1693-export-resume-failure-modes.md (I1–I8).
final class DeviceExportBackgroundUploads: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let sessionIdentifier = "com.kria.app.device-exports"
    static let shared = DeviceExportBackgroundUploads()
    /// Under the reservation's 15-minute signed URL. A task still waiting for a network
    /// then fails as `timedOut`, a transient error, and the coordinator reserves a fresh
    /// URL instead of sending a request storage will refuse (I3).
    static let resourceTimeout: TimeInterval = 12 * 60

    /// Written beside the MP4 once storage holds the bytes. `DeviceExportPublisher`
    /// then sends only `complete`, even when the upload finished while Kria was
    /// suspended and nobody was waiting for it (I4).
    struct Marker: Codable, Equatable {
        let path: String
        let text: String
    }

    private let lock = NSLock()
    private var waiters: [Int: [UUID: CheckedContinuation<URLResponse, Error>]] = [:]
    private var eventsCompletion: (() -> Void)?
    private lazy var session: URLSession = {
        let configuration = URLSessionConfiguration.background(withIdentifier: Self.sessionIdentifier)
        configuration.isDiscretionary = false
        configuration.sessionSendsLaunchEvents = true
        configuration.timeoutIntervalForResource = Self.resourceTimeout
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        return URLSession(configuration: configuration, delegate: self, delegateQueue: nil)
    }()

    /// Recreates the session so iOS can deliver events for uploads that finished while
    /// Kria was not running.
    func reconnect() { _ = lock.withLock { session } }

    /// iOS relaunched Kria in the background for this session; call back once the
    /// session has delivered every event.
    func finishEvents(with completion: @escaping () -> Void) {
        lock.withLock { eventsCompletion = completion }
        reconnect()
    }

    /// Sends `request` (storage headers only: no Bearer token, I6) from `file`. A
    /// transfer already running for the same marker is joined instead of starting a
    /// second one (I2). Cancelling the caller never cancels the transfer: it keeps
    /// going in the background after the coordinator suspends (I5).
    func upload(_ request: URLRequest, fromFile file: URL, marker: Marker) async throws -> URLResponse {
        let description = String(decoding: try JSONEncoder().encode(marker), as: UTF8.self)
        let session = lock.withLock { self.session }
        let running = await session.allTasks.first { $0.taskDescription == description && $0.state == .running }
        let task = running ?? {
            let task = session.uploadTask(with: request, fromFile: file)
            task.taskDescription = description
            return task
        }()
        let waiter = UUID()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<URLResponse, Error>) in
                lock.withLock { waiters[task.taskIdentifier, default: [:]][waiter] = continuation }
                if task.state == .suspended { task.resume() }
                if Task.isCancelled {
                    // Cancelled before this waiter existed: `onCancel` found nothing to resume.
                    lock.withLock { waiters[task.taskIdentifier]?.removeValue(forKey: waiter) }?
                        .resume(throwing: CancellationError())
                } else if task.state == .completed {
                    // A joined transfer can finish between `allTasks` and registering.
                    resolve(task)
                }
            }
        } onCancel: {
            let continuation = lock.withLock { waiters[task.taskIdentifier]?.removeValue(forKey: waiter) }
            continuation?.resume(throwing: CancellationError())
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if error == nil, let response = task.response as? HTTPURLResponse,
           (200..<300).contains(response.statusCode) || response.statusCode == 412,
           let data = task.taskDescription?.data(using: .utf8),
           let marker = try? JSONDecoder().decode(Marker.self, from: data) {
            // A stale path (container moved) just fails: the next publish uploads again,
            // and the create-only PUT reconciles (I8).
            try? Data(marker.text.utf8).write(to: URL(filePath: marker.path), options: .atomic)
        }
        resolve(task)
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        let completion = lock.withLock {
            defer { eventsCompletion = nil }
            return eventsCompletion
        }
        guard let completion else { return }
        DispatchQueue.main.async(execute: completion)
    }

    private func resolve(_ task: URLSessionTask) {
        let pending = lock.withLock { waiters.removeValue(forKey: task.taskIdentifier) ?? [:] }
        for continuation in pending.values {
            if let error = task.error { continuation.resume(throwing: error) }
            else if let response = task.response { continuation.resume(returning: response) }
            else { continuation.resume(throwing: URLError(.badServerResponse)) }
        }
    }
}

/// Holds the screen on while an iPhone export renders or uploads (KRI-1693): auto-lock
/// suspended Kria and stopped first exports halfway. Releases only a hold it took, so
/// another screen's own hold is left alone (S2).
@MainActor enum DeviceRenderScreenAwake {
    private static var owned = false

    static func hold(_ awake: Bool) {
        if awake, !owned, !UIApplication.shared.isIdleTimerDisabled {
            UIApplication.shared.isIdleTimerDisabled = true
            owned = true
        } else if !awake, owned {
            UIApplication.shared.isIdleTimerDisabled = false
            owned = false
        }
    }
}
