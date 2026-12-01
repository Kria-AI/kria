import KriaMediaEngine
import Photos
import XCTest
@testable import Kria

/// KRI-1674 A3: a picked clip's original is hashed once, while the real Photos export streams it, and never read again.
/// Ways that could go wrong, each checked below: the export reports no digest (so the import rehashes); it reports a
/// digest of other bytes (a chunk missed or hashed twice, a partial file), which the server's check of the original's
/// SHA-256 would then refuse; the digest is lost between the export and the import (staging renames the file); the import
/// does not reuse it and reads the original again.
///
/// Needs read access to the simulator's photo library, which no test can answer itself:
/// `xcrun simctl privacy <simulator> grant photos com.kria.app.dev`. Without it the test skips.
@MainActor final class PhotosExportFingerprintTests: XCTestCase {
    private final class Count: @unchecked Sendable {
        private let lock = NSLock()
        private var bytes: Int64 = 0
        func add(_ value: Int64) { lock.lock(); bytes += value; lock.unlock() }
        var value: Int64 { lock.lock(); defer { lock.unlock() }; return bytes }
    }

    func testTheRealPhotosExportHashesTheBytesItWritesAndTheImportNeverReadsThemAgain() async throws {
        guard PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized else {
            throw XCTSkip("No photo library access: xcrun simctl privacy <simulator> grant photos com.kria.app.dev")
        }
        let identifier = try await Self.videoInLibrary()

        let exported = try await PhotosLibraryAssetExporter().exportFile(localIdentifier: identifier)
        let fromDisk = try SHA256Fingerprinter().fingerprint(file: exported)
        let staged = try await BackgroundUploadCoordinator.stageIntoRecoveryDirectory(exported)
        let project = ProjectDirectory(root: FileManager.default.temporaryDirectory.appending(path: "export-hash-\(UUID().uuidString)", directoryHint: .isDirectory))
        addTeardownBlock {
            try? FileManager.default.removeItem(at: exported)
            try? FileManager.default.removeItem(at: staged)
            try? FileManager.default.removeItem(at: project.root)
        }

        let reported = try XCTUnwrap(ExportedFingerprints.take(for: staged), "the export reported no digest for the file it wrote")
        XCTAssertEqual(reported.fingerprint, fromDisk, "the streamed digest is the SHA-256 of the exported file")
        XCTAssertGreaterThan(fromDisk.byteCount, 0)

        let rehashed = Count()
        let previous = SHA256Fingerprinter.observer
        SHA256Fingerprinter.observer = { rehashed.add($0) }
        defer { SHA256Fingerprinter.observer = previous }
        let asset = try await AssetImportCoordinator(project: project).importAsset(from: staged, preferLink: true, reusing: reported)

        XCTAssertEqual(asset.fingerprint, fromDisk, "the import declares the digest the server will check")
        XCTAssertEqual(rehashed.value, 0, "the import reused the digest instead of reading the original again")
    }

    /// A video in the library: the first one there, else the bundled clip added once (later runs find it). Nonisolated:
    /// Photos runs the change block on its own queue, where a main-actor closure traps.
    private nonisolated static func videoInLibrary() async throws -> String {
        if let existing = PHAsset.fetchAssets(with: .video, options: nil).firstObject { return existing.localIdentifier }
        let clip = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        final class Created: @unchecked Sendable { var identifier: String? }
        let created = Created()
        try await PHPhotoLibrary.shared().performChanges {
            created.identifier = PHAssetCreationRequest.creationRequestForAssetFromVideo(atFileURL: clip)?.placeholderForCreatedAsset?.localIdentifier
        }
        return try XCTUnwrap(created.identifier)
    }
}
