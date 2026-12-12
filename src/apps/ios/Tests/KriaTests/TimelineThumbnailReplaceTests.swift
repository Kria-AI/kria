import UIKit
import XCTest
@testable import Kria

/// KRI-1788, thumbnail-only split (Tadic, 12 December): a clip's file is rewritten in place while the timeline decodes a
/// tile from it. Failure modes written down before the loader checks for this:
/// - The decode of the old file finishes after the change and puts the old picture back into the store, so every tile
///   of that file keeps showing the old footage.
/// - The tile waiting on that decode is handed the old picture and keeps it, because its request did not change.
/// - The retry decodes through the reader that opened the old file and gets the old picture a second time.
/// - The change is never noticed, because the file's size and date were first recorded after it was rewritten.
@MainActor
final class TimelineThumbnailReplaceTests: XCTestCase {
    func testAFileRewrittenDuringItsDecodeNeverRefillsTheStoreWithTheOldPicture() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-replace-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        var spec = TimelineBenchmarkMedia.Spec.current
        spec.seconds = 2
        let url = directory.appendingPathComponent("clip.mp4")
        let replacement = directory.appendingPathComponent("replacement.mp4")
        try await TimelineBenchmarkMedia.writeVideo(to: url, clip: 1, spec: spec)
        try await TimelineBenchmarkMedia.writeVideo(to: replacement, clip: 2, spec: spec)

        let store = TimelineThumbnailStore()
        let loader = KriaSourceFilmstripLoader(store: store)
        let request = KriaSourceFilmstripLoader.Sample(url: url, time: 0.5, loopStart: nil)

        // The first decode is held after it read the old file, while the file is rewritten.
        let (decoded, decodedSignal) = AsyncStream.makeStream(of: Void.self)
        let (release, releaseSignal) = AsyncStream.makeStream(of: Void.self)
        let held = LockedFlag()
        await loader.setAfterDecodeForTesting { _ in
            guard held.setOnce() else { return }
            decodedSignal.yield()
            for await _ in release { break }
        }
        let tile = Task { await loader.thumbnail(request) }
        for await _ in decoded { break }

        _ = try FileManager.default.replaceItemAt(url, withItemAt: replacement)
        XCTAssertEqual(store.forgetChanged([url]), [url], "Rewriting the file must be noticed")
        releaseSignal.yield()

        let delivered = await tile.value
        let shown = try XCTUnwrap(delivered, "The waiting tile must still get a picture")
        XCTAssertEqual(shown.cgImage.flatMap(TimelineBenchmarkMedia.identity)?.clip, 2,
                       "The waiting tile must get the new footage, not the old decode")
        let kept = try XCTUnwrap(store.image(for: request), "The new picture must be kept for the next tile")
        XCTAssertEqual(kept.cgImage.flatMap(TimelineBenchmarkMedia.identity)?.clip, 2,
                       "The old decode must not refill the store")
        let next = await loader.thumbnail(request)
        let again = try XCTUnwrap(next)
        XCTAssertEqual(again.cgImage.flatMap(TimelineBenchmarkMedia.identity)?.clip, 2)
    }
}

private final class LockedFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var set = false

    /// True the first time only.
    func setOnce() -> Bool {
        lock.lock(); defer { lock.unlock() }
        if set { return false }
        set = true
        return true
    }
}
