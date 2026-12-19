import XCTest
@testable import Kria

/// KRI-1852: the Visuals read behind the clip-order card's photo pictures. Failure modes, each pinned below:
///
///  1. The same ids ensured twice (a drag, a redraw, a second card) read once.                  testTheSameIdsReadOnce
///  2. A pool id the read does not list is not read again for its own sake.                      testAnIdTheReadLacksIsNotReadAgain
///  3. A new pool id the read has not seen reads again, without losing what is on hand.         testANewIdReadsAgain
///  4. Chat clips alone (no `asset-` id) never read, and neither does a missing plan item.       testNoPoolIdsOrNoItemNeverReads
///  5. A failed read says so, keeps no half state, and Retry reads again.                        testAFailedReadSaysSoAndRetryRecovers
///  6. Ensuring again after a failure (the cards changed) reads again.                           testAFailureIsReadAgainWhenTheIdsChange
///  7. URLs older than 45 minutes read again when the app returns; fresh ones do not.            testStaleUrlsReadAgainOnReturn
///  8. A refresh that fails keeps the pictures on hand and does not call it a failure.           testAFailedRefreshKeepsWhatIsOnHand
///  9. A picture that failed to load re-reads once per media id, never in a loop.                testAFailedPictureReadsOnceNotInALoop
/// 10. A different plan item starts clean.                                                       testAnotherPlanItemStartsClean
/// 11. Ids that arrive while a read is in flight are read for, not dropped.                      testIdsThatArriveDuringAReadAreCovered
@MainActor
final class ClipPoolPreviewsTests: XCTestCase {
    private let a = "d9627a79-b228-4db0-9cbb-201f6f921bb2"
    private let b = "5b1e0c3a-7d44-4f0e-9a21-3c6d8e2f9b77"

    @MainActor private final class Server {
        var reads: [String] = []
        var assets: [String]
        var failing = false
        var gate: CheckedContinuation<Void, Never>?
        var holdNext = false
        init(_ assets: [String]) { self.assets = assets }

        func fetch(_ itemID: String) async throws -> [CreationVisual] {
            reads.append(itemID)
            let snapshot = assets
            if holdNext { holdNext = false; await withCheckedContinuation { gate = $0 } }
            if failing { throw URLError(.notConnectedToInternet) }
            return snapshot.map { CreationVisual(id: $0, kind: "image", status: "ready", sourceFilename: "f.jpg", displayURL: nil,
                                               previewURL: URL(string: "https://x.test/\($0).jpg"), retryable: false) }
        }
    }

    private func make(_ assets: [String], now: Date = Date(timeIntervalSince1970: 1_000_000)) -> (ClipPoolPreviews, Server, ClockBox) {
        let clock = ClockBox(now)
        return (ClipPoolPreviews(clock: { clock.now }), Server(assets), clock)
    }

    @MainActor private final class ClockBox { var now: Date; init(_ now: Date) { self.now = now } }

    private func ensure(_ pool: ClipPoolPreviews, _ server: Server, _ ids: [String], item: String? = "item-1") async {
        pool.ensure(ids: ids, itemID: item) { try await server.fetch($0) }
        await pool.settled()
    }

    func testTheSameIdsReadOnce() async {
        let (pool, server, _) = make([a, b])
        await ensure(pool, server, ["fixture-clip", "asset-\(a)", "asset-\(b)"])
        await ensure(pool, server, ["asset-\(b)", "asset-\(a)", "fixture-clip"])
        await ensure(pool, server, ["asset-\(a)"])
        XCTAssertEqual(server.reads, ["item-1"], "a drag reorders the same ids: no second read")
        XCTAssertEqual(pool.status, .loaded)
        XCTAssertEqual(pool.visuals.count, 2)
    }

    func testAnIdTheReadLacksIsNotReadAgain() async {
        let (pool, server, _) = make([a])
        await ensure(pool, server, ["asset-\(a)", "asset-\(b)"])
        await ensure(pool, server, ["asset-\(a)", "asset-\(b)"])
        XCTAssertEqual(server.reads.count, 1, "asset b was removed from Visuals: reading again would not bring it back")
        XCTAssertEqual(pool.status, .loaded, "an id the read lacks is a placeholder, not a failure")
    }

    func testANewIdReadsAgain() async {
        let (pool, server, _) = make([a])
        await ensure(pool, server, ["asset-\(a)"])
        server.assets = [a, b]
        await ensure(pool, server, ["asset-\(a)", "asset-\(b)"])
        XCTAssertEqual(server.reads.count, 2)
        XCTAssertEqual(pool.visuals.map(\.id), [a, b])
    }

    func testNoPoolIdsOrNoItemNeverReads() async {
        let (pool, server, _) = make([a])
        await ensure(pool, server, ["fixture-clip", "fixture-clip-2"])
        await ensure(pool, server, ["asset-\(a)"], item: nil)
        XCTAssertTrue(server.reads.isEmpty)
        XCTAssertEqual(pool.status, .idle)
    }

    func testAFailedReadSaysSoAndRetryRecovers() async {
        let (pool, server, _) = make([a])
        server.failing = true
        await ensure(pool, server, ["asset-\(a)"])
        XCTAssertEqual(pool.status, .failed)
        XCTAssertTrue(pool.visuals.isEmpty)
        XCTAssertEqual(server.reads.count, 1, "a failed read is not repeated on its own")
        server.failing = false
        pool.retry()
        await pool.settled()
        XCTAssertEqual(pool.status, .loaded)
        XCTAssertEqual(pool.visuals.map(\.id), [a])
    }

    func testAFailureIsReadAgainWhenTheIdsChange() async {
        let (pool, server, _) = make([a, b])
        server.failing = true
        await ensure(pool, server, ["asset-\(a)"])
        server.failing = false
        await ensure(pool, server, ["asset-\(a)", "asset-\(b)"])
        XCTAssertEqual(pool.status, .loaded)
        XCTAssertEqual(server.reads.count, 2)
    }

    func testStaleUrlsReadAgainOnReturn() async {
        let (pool, server, clock) = make([a])
        await ensure(pool, server, ["asset-\(a)"])
        clock.now.addTimeInterval(ClipPoolPreviews.refreshAfter - 60)
        pool.refreshIfStale()
        await pool.settled()
        XCTAssertEqual(server.reads.count, 1, "still fresh")
        clock.now.addTimeInterval(120)
        pool.refreshIfStale()
        await pool.settled()
        XCTAssertEqual(server.reads.count, 2, "the signed URLs live an hour: read again before they end")
        pool.refreshIfStale()
        await pool.settled()
        XCTAssertEqual(server.reads.count, 2, "and the new read is fresh")
    }

    func testAFailedRefreshKeepsWhatIsOnHand() async {
        let (pool, server, clock) = make([a])
        await ensure(pool, server, ["asset-\(a)"])
        clock.now.addTimeInterval(ClipPoolPreviews.refreshAfter + 1)
        server.failing = true
        pool.refreshIfStale()
        await pool.settled()
        XCTAssertEqual(pool.visuals.map(\.id), [a], "the pictures already shown stay")
        XCTAssertEqual(pool.status, .loaded, "nothing is missing, so there is nothing to report")
        XCTAssertEqual(server.reads.count, 2, "one try, not a loop")
    }

    func testAFailedPictureReadsOnceNotInALoop() async {
        let (pool, server, _) = make([a])
        await ensure(pool, server, ["asset-\(a)"])
        pool.imageFailed(mediaID: "asset-\(a)")
        await pool.settled()
        pool.imageFailed(mediaID: "asset-\(a)")
        pool.imageFailed(mediaID: "asset-\(a)")
        await pool.settled()
        XCTAssertEqual(server.reads.count, 2, "the URL may have ended: one fresh read, then the placeholder stays")
    }

    func testAnotherPlanItemStartsClean() async {
        let (pool, server, _) = make([a])
        await ensure(pool, server, ["asset-\(a)"], item: "item-1")
        await ensure(pool, server, ["asset-\(a)"], item: "item-2")
        XCTAssertEqual(server.reads, ["item-1", "item-2"])
    }

    func testIdsThatArriveDuringAReadAreCovered() async {
        let (pool, server, _) = make([a])
        server.holdNext = true
        pool.ensure(ids: ["asset-\(a)"], itemID: "item-1") { try await server.fetch($0) }
        while server.gate == nil { await Task.yield() }
        server.assets = [a, b]
        pool.ensure(ids: ["asset-\(a)", "asset-\(b)"], itemID: "item-1") { try await server.fetch($0) }
        XCTAssertEqual(pool.status, .loading)
        server.gate?.resume()
        await pool.settled()
        XCTAssertEqual(pool.visuals.map(\.id), [a, b], "the second set was read for after the first finished")
        XCTAssertEqual(server.reads.count, 2)
    }
}
