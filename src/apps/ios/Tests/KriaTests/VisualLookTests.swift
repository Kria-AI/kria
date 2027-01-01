import XCTest
@testable import Kria

/// The app's side of one look for the whole video. The K numbers are those of "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor final class VisualLookTests: XCTestCase {
    private static let id = "0d6f3a52-5a0e-4c1e-9f39-2f6f0a1b7c55"

    private static func look(_ state: String, placed: Int = 0, price: String? = "1.20") -> VisualLook {
        let body: [String: Any] = ["look_id": id, "title": "Oil on canvas", "request": "As a painting", "state": state, "shots": 3, "of": 3, "placed": placed,
                                   "missing": 3 - placed, "estimate_usd": price as Any? ?? NSNull(), "asks": [] as [Any]]
        return try! JSONDecoder().decode(VisualLook.self, from: JSONSerialization.data(withJSONObject: body))
    }

    private func shown(_ client: FakeVisualLookClient, consent: GeneratedMediaConsentAnswer = .granted, settles: Bool = true) async -> VisualLookCoordinator {
        let looks = VisualLookCoordinator(pollDelay: .milliseconds(1))
        looks.configure(client: client, itemID: "item", consent: { consent }, settle: { settles }, draftChanged: { client.record("draft") })
        looks.show(Self.id)
        await looks.waitForIdle()
        return looks
    }

    func testK1TwoTapsBuyOnceForThePriceShown() async {
        let client = FakeVisualLookClient(reads: [Self.look("offered"), Self.look("making", placed: 1), Self.look("placed", placed: 3, price: nil)],
                                          sends: [.success(Self.look("making"))])
        let looks = await shown(client)
        looks.make(Self.id)
        looks.make(Self.id)
        await looks.waitForIdle()
        // The editor reads the video each time a clip went in (K3).
        XCTAssertEqual(client.calls, ["read", "make 1.20", "read", "draft", "read", "draft"])
        XCTAssertEqual(looks.look(Self.id)?.state, .placed)
        looks.make(Self.id)
        await looks.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("make") }.count, 1)
    }

    func testK1AnotherPriceIsShownAndWaitsForANewTap() async {
        let changed = APIError.conflict(detail: ConflictDetail("It has changed.", code: "ask_changed"))
        let client = FakeVisualLookClient(reads: [Self.look("offered"), Self.look("offered", price: "1.60")],
                                          sends: [.failure(changed), .success(Self.look("placed", placed: 3, price: nil))])
        let looks = await shown(client)
        looks.make(Self.id)
        await looks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "make 1.20", "read"])
        XCTAssertEqual(looks.problem(Self.id), "It has changed.")
        looks.make(Self.id)
        await looks.waitForIdle()
        XCTAssertEqual(client.calls.suffix(2), ["make 1.60", "draft"])
    }

    func testK1AfterNoAnswerTheAppReadsAndNeverBuysByItself() async {
        let client = FakeVisualLookClient(reads: [Self.look("offered"), Self.look("making"), Self.look("placed", placed: 3, price: nil)],
                                          sends: [.failure(APIError.offline)])
        let looks = await shown(client)
        looks.make(Self.id)
        await looks.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("make") }.count, 1)
        XCTAssertNil(looks.problem(Self.id))
        XCTAssertEqual(looks.look(Self.id)?.state, .placed)
    }

    func testK2NoConnectionEndsTheSpinnerAndSheCanCheckAgain() async {
        let client = FakeVisualLookClient(reads: [Self.look("making"), Self.look("placed", placed: 3, price: nil)], failures: 20)
        let looks = await shown(client)
        XCTAssertTrue(looks.isUnchecked(Self.id))
        looks.read(Self.id)
        await looks.waitForIdle()
        XCTAssertFalse(looks.isUnchecked(Self.id))
        XCTAssertEqual(looks.look(Self.id)?.state, .placed)
    }

    func testK3TakingAllOutAndPuttingThemBackMakeTheEditorRead() async {
        let client = FakeVisualLookClient(reads: [Self.look("placed", placed: 3, price: nil)],
                                          sends: [.success(Self.look("removed", price: nil)), .success(Self.look("placed", placed: 3, price: nil))])
        let looks = await shown(client)
        looks.remove(Self.id)
        await looks.waitForIdle()
        looks.place(Self.id)
        await looks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "draft", "remove", "draft", "place", "draft"])
    }

    func testK5WithoutHerYesOrWithUnsavedEditsNothingIsSent() async {
        for (answer, settles, says) in [(GeneratedMediaConsentAnswer.declined, true, false), (.unavailable, true, true), (.granted, false, true)] {
            let client = FakeVisualLookClient(reads: [Self.look("offered")])
            let looks = await shown(client, consent: answer, settles: settles)
            looks.make(Self.id)
            await looks.waitForIdle()
            XCTAssertFalse(client.calls.contains { $0.hasPrefix("make") })
            XCTAssertEqual(looks.problem(Self.id) != nil, says)
            XCTAssertNil(looks.step(Self.id))
        }
    }

    func testK6AnUnknownStateSellsNothingAndOnlyAWholeOfferIsDrawn() throws {
        XCTAssertFalse(Self.look("paused").canBeMade)
        XCTAssertFalse(Self.look("offered", price: "soon").canBeMade)
        func event(_ sequence: Int, _ change: [String: Any] = [:]) throws -> ThreadEvent {
            let payload = ["v": 1, "item_id": "ITEM", "look_id": Self.id].merging(change) { $1 }
            let body: [String: Any] = ["id": "event-\(sequence)", "sequence": sequence, "revision": sequence, "role": "assistant",
                                       "event_type": "visual_look_offer", "content": NSNull(), "payload": payload, "created_at": "2027-01-01T10:44:54Z"]
            let decoder = JSONDecoder()
            decoder.dateDecodingStrategy = .iso8601
            return try decoder.decode(ThreadEvent.self, from: JSONSerialization.data(withJSONObject: body))
        }
        XCTAssertEqual(VisualLookOffer.offers(in: [try event(9), try event(4)], itemID: "item"), [VisualLookOffer(lookID: Self.id, sequence: 4)])
        for broken in [["v": 2], ["item_id": "other"], ["look_id": ""]] as [[String: Any]] {
            XCTAssertEqual(VisualLookOffer.offers(in: [try event(4, broken)], itemID: "item"), [])
        }
    }
}

private final class FakeVisualLookClient: VisualLookClient, @unchecked Sendable {
    private let lock = NSLock()
    private var recorded: [String] = []
    private var reads: [VisualLook], sends: [Result<VisualLook, Error>], failures: Int

    /// `failures`: how many reads fail after the first one.
    init(reads: [VisualLook], sends: [Result<VisualLook, Error>] = [], failures: Int = 0) { (self.reads, self.sends, self.failures) = (reads, sends, failures) }

    var calls: [String] { lock.withLock { recorded } }
    func record(_ call: String) { lock.withLock { recorded.append(call) } }

    private func send(_ call: String) throws -> VisualLook {
        try lock.withLock { recorded.append(call); return try sends.removeFirst().get() }
    }
    func visualLook(itemID: String, lookID: String) async throws -> VisualLook {
        try lock.withLock {
            recorded.append("read")
            if recorded.count > 1, failures > 0 { failures -= 1; throw APIError.offline }
            return reads.count > 1 ? reads.removeFirst() : reads[0]
        }
    }
    func makeVisualLook(itemID: String, lookID: String, estimateUSD: String) async throws -> VisualLook { try send("make \(estimateUSD)") }
    func placeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { try send("place") }
    func removeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { try send("remove") }
}
