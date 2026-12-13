import UIKit
import XCTest
@testable import Kria

/// KRI-1788 (Tadic, 13 December: no blank tiles on open; a flick 0.8 s after opening must hold when decoding is slow).
/// A tile shows its file's poster until a frame of its own decodes. Failure modes written down before the posters:
/// - A poster written at import is not found when the editor opens, because it was keyed by the absolute path and the
///   app's container path moved (an app update), or because it was only ever held in memory.
/// - A file changed on disk keeps showing its old poster: in this session (one already read) or after a relaunch (one
///   on disk).
/// - A file without an import poster (server downloads, clips imported before posters) never gets one, so every open
///   of it starts blank.
/// - Posters grow on disk without bound.
/// - A memory warning drops posters for good instead of until the next look.
/// - A missing, unreadable or still-downloading file breaks the import or leaves a half-written poster.
/// - Pictures of a signed-out account's clips stay on the phone (sign-out clears the account's other cached pictures).
/// The tile side (a poster on the first frame of an open, and a flick that outruns a slow decoder) is covered by
/// `TimelineThumbnailWarmthTests`.
@MainActor
final class TimelinePosterTests: XCTestCase {
    private var directory: URL!
    private var posters: URL!

    override func setUp() async throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-posters-\(UUID().uuidString)")
        posters = directory.appendingPathComponent("posters", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDown() async throws {
        try? FileManager.default.removeItem(at: directory)
    }

    private func video(_ name: String, clip: Int) async throws -> URL {
        var spec = TimelineBenchmarkMedia.Spec.current
        spec.seconds = 2
        let url = directory.appendingPathComponent(name)
        try await TimelineBenchmarkMedia.writeVideo(to: url, clip: clip, spec: spec)
        return url
    }

    /// The clip number (0-3) the benchmark identity band carries.
    private func clip(of image: UIImage?, _ message: String, file: StaticString = #filePath, line: UInt = #line) throws -> Int {
        let picture = try XCTUnwrap(image?.cgImage, message, file: file, line: line)
        return try XCTUnwrap(TimelineBenchmarkMedia.identity(of: picture), "\(message): unreadable picture", file: file, line: line).clip
    }

    func testAnImportPosterIsFoundAfterARelaunchAndShowsItsFile() async throws {
        let url = try await video("clip.mp4", clip: 3)
        await TimelinePosterCache(directory: posters, home: directory.path).prepare(for: url)

        // A new cache over the same folder is what the next launch sees: nothing is in memory.
        let relaunched = TimelinePosterCache(directory: posters, home: directory.path)
        XCTAssertEqual(try clip(of: relaunched.poster(for: url), "The import poster must be read back"), 3)
        let side = try XCTUnwrap(relaunched.poster(for: url)?.size)
        XCTAssertLessThanOrEqual(max(side.width, side.height), TimelinePosterCache.maxPixel)
    }

    func testAPosterSurvivesTheAppContainerMoving() async throws {
        let before = directory.appendingPathComponent("home-a", isDirectory: true)
        let after = directory.appendingPathComponent("home-b", isDirectory: true)
        for home in [before, after] {
            try FileManager.default.createDirectory(at: home.appendingPathComponent("KriaProjects/p/originals"),
                                                    withIntermediateDirectories: true)
        }
        let source = try await video("source.mp4", clip: 2)
        let old = before.appendingPathComponent("KriaProjects/p/originals/clip.mp4")
        let moved = after.appendingPathComponent("KriaProjects/p/originals/clip.mp4")
        try FileManager.default.copyItem(at: source, to: old)
        try FileManager.default.copyItem(at: source, to: moved)
        // An app update moves the container; the file inside keeps its size and date.
        let date = try XCTUnwrap(try old.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate)
        try FileManager.default.setAttributes([.modificationDate: date], ofItemAtPath: moved.path)

        await TimelinePosterCache(directory: posters, home: before.path).prepare(for: old)
        let updated = TimelinePosterCache(directory: posters, home: after.path)
        XCTAssertEqual(try clip(of: updated.poster(for: moved), "The poster must be found under the moved container"), 2)
    }

    func testAFileChangedOnDiskNeverShowsItsOldPoster() async throws {
        let url = try await video("clip.mp4", clip: 1)
        let replacement = try await video("replacement.mp4", clip: 2)
        let cache = TimelinePosterCache(directory: posters, home: directory.path)
        await cache.prepare(for: url)
        XCTAssertEqual(try clip(of: cache.poster(for: url), "Before the change"), 1)

        _ = try FileManager.default.replaceItemAt(url, withItemAt: replacement)
        XCTAssertEqual(cache.forgetChanged([url]), [url], "The change must be noticed")
        XCTAssertNil(cache.poster(for: url), "This session must not show the old file's poster")
        XCTAssertNil(TimelinePosterCache(directory: posters, home: directory.path).poster(for: url),
                     "The next launch must not find the old file's poster")

        await cache.prepare(for: url)
        XCTAssertEqual(try clip(of: cache.poster(for: url), "After a new import poster"), 2)
        let names = try FileManager.default.contentsOfDirectory(atPath: posters.path).filter { !$0.hasPrefix(".") }
        XCTAssertEqual(names.count, 1, "The old file's poster is never read again, so it must be deleted: \(names)")
    }

    func testAFileWithoutAnImportPosterKeepsItsFirstDecodedTileForTheNextOpen() async throws {
        let url = try await video("downloaded.mp4", clip: 3)
        let cache = TimelinePosterCache(directory: posters, home: directory.path)
        XCTAssertNil(cache.poster(for: url), "Nothing was written at import")

        let store = TimelineThumbnailStore(posters: cache)
        let loader = KriaSourceFilmstripLoader(store: store)
        let tile = await loader.thumbnail(KriaSourceFilmstripLoader.Sample(url: url, time: 1, loopStart: nil))
        XCTAssertEqual(try clip(of: tile, "The tile decodes"), 3)
        await cache.writesFinished()

        let nextOpen = TimelinePosterCache(directory: posters, home: directory.path)
        XCTAssertEqual(try clip(of: nextOpen.poster(for: url), "The next open must start from the kept tile"), 3)
    }

    func testPostersOnDiskStayBounded() async throws {
        let cache = TimelinePosterCache(directory: posters, home: directory.path, limit: 4)
        for index in 0..<7 {
            let url = directory.appendingPathComponent("photo-\(index).png")
            try TimelineBenchmarkMedia.writePhoto(to: url, clip: index % 4)
            await cache.prepare(for: url)
        }
        let names = try FileManager.default.contentsOfDirectory(atPath: posters.path).filter { !$0.hasPrefix(".") }
        XCTAssertLessThanOrEqual(names.count, 4, "Posters must be pruned to the limit: \(names)")
        let newest = directory.appendingPathComponent("photo-6.png")
        XCTAssertEqual(try clip(of: TimelinePosterCache(directory: posters, home: directory.path).poster(for: newest),
                                "The newest poster must be kept"), 6 % 4)
    }

    func testAMemoryWarningDropsPostersOnlyUntilTheNextLook() async throws {
        let url = try await video("clip.mp4", clip: 1)
        let cache = TimelinePosterCache(directory: posters, home: directory.path)
        await cache.prepare(for: url)
        XCTAssertNotNil(cache.poster(for: url))
        NotificationCenter.default.post(name: UIApplication.didReceiveMemoryWarningNotification, object: nil)
        XCTAssertEqual(try clip(of: cache.poster(for: url), "After a memory warning"), 1)
    }

    func testAMissingOrUnreadableFileGetsNoPosterAndNoLeftovers() async throws {
        let cache = TimelinePosterCache(directory: posters, home: directory.path)
        let missing = directory.appendingPathComponent("missing.mp4")
        await cache.prepare(for: missing)
        XCTAssertNil(cache.poster(for: missing))

        let garbage = directory.appendingPathComponent("garbage.mp4")
        try Data(repeating: 7, count: 4096).write(to: garbage)
        await cache.prepare(for: garbage)
        XCTAssertNil(cache.poster(for: garbage))
        let names = (try? FileManager.default.contentsOfDirectory(atPath: posters.path)) ?? []
        XCTAssertTrue(names.isEmpty, "Nothing may be left behind: \(names)")
    }

    func testSigningOutLeavesNoPosterOnThePhone() async throws {
        let imported = try await video("imported.mp4", clip: 1)
        let downloaded = try await video("downloaded.mp4", clip: 2)
        let cache = TimelinePosterCache(directory: posters, home: directory.path)
        await cache.prepare(for: imported)
        // A server download has no import poster; its first decoded tile is kept instead.
        let tile = try XCTUnwrap(cache.poster(for: imported))
        let version = try XCTUnwrap(cache.versionToKeep(downloaded))
        cache.keep(tile, for: downloaded, decodedFrom: version)

        await cache.removeAll()
        XCTAssertNil(cache.poster(for: imported), "This session must not show a signed-out account's poster")
        XCTAssertNil(cache.poster(for: downloaded))
        let names = (try? FileManager.default.contentsOfDirectory(atPath: posters.path)) ?? []
        XCTAssertTrue(names.isEmpty, "No poster may stay on disk: \(names)")
    }
}
