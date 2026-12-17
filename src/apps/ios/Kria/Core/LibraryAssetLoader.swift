import Foundation
import KriaMediaEngine
import Photos
import PhotosUI
import SwiftUI

/// KRI-282 regression: a `PhotosPickerItem` built with `PhotosPickerItem(itemIdentifier:)` (what the in-app
/// gallery writes) carries NO item provider, so `loadTransferable` always fails ("This file couldn't be
/// read"). Real system-picker results do carry one. This type loads either kind: picker results through
/// their provider, gallery picks straight from Photos by `localIdentifier`.
struct PhotoItemFileLoader {
    var exporter: any LibraryAssetExporting = PhotosLibraryAssetExporter()

    /// - Parameters:
    ///   - hasProvider: whether the item came from the system picker (true) or was made from an identifier (false).
    ///   - viaProvider: loads the picker item's file; nil/throw means the provider could not deliver it.
    func load(identifier: String, hasProvider: Bool, viaProvider: () async throws -> URL?) async throws -> URL {
        var providerFailure: Error?
        if hasProvider {
            do { if let url = try await viaProvider() { return url } }
            catch is CancellationError { throw CancellationError() }
            catch { providerFailure = error /* fall through: Photos can still hand the original over directly */ }
        }
        do {
            return try await exporter.exportFile(localIdentifier: identifier)
        } catch {
            // KRI-1840: the provider found the phone full, and the fallback failed for another reason (without
            // library access it finds no asset). The full phone is the one the creator can do something about.
            if let providerFailure, !(error is CancellationError),
               UploadIntakeFailure.isOutOfSpace(providerFailure), !UploadIntakeFailure.isOutOfSpace(error) { throw providerFailure }
            throw error
        }
    }

    func load(item: PhotosPickerItem, identifier: String) async throws -> URL {
        try await load(identifier: identifier, hasProvider: !item.supportedContentTypes.isEmpty) {
            try await item.loadTransferable(type: ImportedMedia.self)?.url
        }
    }
}

/// The SHA-256 of each exported file, computed from the bytes as they were written, found again by the file's identity.
/// Staging renames the export and the import hardlinks it, and neither changes the identity, so the import reuses the
/// digest instead of reading the whole original again (`importAsset(reusing:)`). A file that changed has another identity
/// and is hashed afresh.
enum ExportedFingerprints {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var known: [FileIdentity: AssetFingerprint] = [:]

    static func record(_ fingerprint: KnownFingerprint) {
        lock.lock(); defer { lock.unlock() }
        // Exports that never reach an import (un-chosen, failed) must not pile up.
        if known.count >= 64 { known.removeAll() }
        known[fingerprint.identity] = fingerprint.fingerprint
    }

    /// The digest recorded for the file now at `url`, removed so it is used once.
    static func take(for url: URL) -> KnownFingerprint? {
        guard let identity = try? FileIdentity(of: url) else { return nil }
        lock.lock(); defer { lock.unlock() }
        return known.removeValue(forKey: identity).map { KnownFingerprint(identity: identity, fingerprint: $0) }
    }
}

/// Seam for tests: turns a Photos `localIdentifier` into a private temp file the upload pipeline owns.
protocol LibraryAssetExporting: Sendable {
    func exportFile(localIdentifier: String) async throws -> URL
}

enum LibraryAssetExportError: Error, Equatable {
    case assetNotFound
    case noResource
    case writeFailed
    case byteLimitExceeded
    case timedOut
}

/// Which `PHAssetResource` carries the file we upload. Pure so every media kind is unit-testable.
enum LibraryResourcePicker {
    struct Candidate: Equatable { let type: PHAssetResourceType; let filename: String }

    /// Edited renders win over originals (trim, slo-mo ramp, crop, filters are baked in, as the system
    /// picker hands over). A Live Photo uses its still; the paired video is never the upload.
    static func pick(mediaType: PHAssetMediaType, from resources: [Candidate]) -> Candidate? {
        let order: [PHAssetResourceType] = mediaType == .video
            ? [.fullSizeVideo, .video]
            : [.fullSizePhoto, .photo, .alternatePhoto]
        for type in order { if let match = resources.first(where: { $0.type == type }) { return match } }
        return nil
    }
}

struct PhotosLibraryAssetExporter: LibraryAssetExporting {
    var maximumBytes: Int64? = nil
    func exportFile(localIdentifier: String) async throws -> URL {
        let fetched = PHAsset.fetchAssets(withLocalIdentifiers: [localIdentifier], options: nil)
        guard let asset = fetched.firstObject else { throw LibraryAssetExportError.assetNotFound }
        let resources = PHAssetResource.assetResources(for: asset)
        let candidates = resources.map { LibraryResourcePicker.Candidate(type: $0.type, filename: $0.originalFilename) }
        guard let chosen = LibraryResourcePicker.pick(mediaType: asset.mediaType, from: candidates),
              let resource = resources.first(where: { $0.type == chosen.type && $0.originalFilename == chosen.filename }) else {
            throw LibraryAssetExportError.noResource
        }
        let destination = FileManager.default.temporaryDirectory
            .appending(path: "\(UUID().uuidString)-\(Self.safeName(resource.originalFilename))")
        guard FileManager.default.createFile(atPath: destination.path, contents: nil) else { throw LibraryAssetExportError.writeFailed }
        let box = RequestBox()
        do {
            let digest = try await withTaskCancellationHandler {
                try await Self.stream(resource, to: destination, box: box, maximumBytes: maximumBytes)
            } onCancel: {
                box.cancel()
            }
            // The handle is closed, so the identity is that of the bytes hashed.
            if let identity = try? FileIdentity(of: destination), identity.size == digest.byteCount {
                ExportedFingerprints.record(KnownFingerprint(identity: identity, fingerprint: digest))
            }
        } catch {
            try? FileManager.default.removeItem(at: destination)
            throw error
        }
        return destination
    }

    private static func safeName(_ name: String) -> String {
        let cleaned = name.replacingOccurrences(of: "/", with: "-")
        return cleaned.isEmpty ? "asset" : cleaned
    }

    /// Streams the resource to disk chunk by chunk (never the whole video in memory), allowing the iCloud
    /// download. Cancelling the task cancels the Photos request. Returns the SHA-256 of the bytes written, hashed as
    /// they arrive.
    private static func stream(_ resource: PHAssetResource, to destination: URL, box: RequestBox, maximumBytes: Int64?) async throws -> AssetFingerprint {
        let handle = try FileHandle(forWritingTo: destination)
        defer { try? handle.close() }
        let options = PHAssetResourceRequestOptions()
        options.isNetworkAccessAllowed = true
        let failure = FailureBox()
        let budget = ReadBudget(maximumBytes)
        let digest = DigestBox()
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            let id = PHAssetResourceManager.default().requestData(for: resource, options: options, dataReceivedHandler: { chunk in
                guard failure.value == nil else { return }
                guard budget.consume(chunk.count) else {
                    failure.set(LibraryAssetExportError.byteLimitExceeded); box.cancel(); return
                }
                do { try handle.write(contentsOf: chunk); digest.update(chunk) } catch { failure.set(error) }
            }, completionHandler: { error in
                if let error = failure.value ?? error { continuation.resume(throwing: error) }
                else { continuation.resume() }
            })
            box.set(id)
        }
        return digest.finalize()
    }

    private final class DigestBox: @unchecked Sendable {
        private let lock = NSLock()
        private var hasher = StreamingSHA256()
        private var count: Int64 = 0
        func update(_ chunk: Data) { lock.lock(); hasher.update(chunk); count += Int64(chunk.count); lock.unlock() }
        func finalize() -> AssetFingerprint { lock.lock(); defer { lock.unlock() }; return AssetFingerprint(hex: hasher.finalize(), byteCount: count) }
    }

    private final class ReadBudget: @unchecked Sendable {
        private let lock = NSLock()
        private let limit: Int64?
        private var count: Int64 = 0
        init(_ limit: Int64?) { self.limit = limit }
        func consume(_ bytes: Int) -> Bool {
            lock.lock(); defer { lock.unlock() }
            count += Int64(bytes)
            return limit.map { count <= $0 } ?? true
        }
    }

    private final class RequestBox: @unchecked Sendable {
        private let lock = NSLock()
        private var id: PHAssetResourceDataRequestID?
        private var cancelled = false
        func set(_ id: PHAssetResourceDataRequestID) {
            lock.lock(); defer { lock.unlock() }
            self.id = id
            if cancelled { PHAssetResourceManager.default().cancelDataRequest(id) }
        }
        func cancel() {
            lock.lock(); defer { lock.unlock() }
            cancelled = true
            if let id { PHAssetResourceManager.default().cancelDataRequest(id) }
        }
    }

    private final class FailureBox: @unchecked Sendable {
        private let lock = NSLock()
        private var error: Error?
        func set(_ error: Error) { lock.lock(); self.error = self.error ?? error; lock.unlock() }
        var value: Error? { lock.lock(); defer { lock.unlock() }; return error }
    }
}
