import XCTest
@testable import Kria

/// The app's side of the picture changes asked for in chat. The P numbers are those of "On the iPhone" in
/// docs/pipelines/visual-asks.md.
@MainActor final class VisualAskTests: XCTestCase {
    private static let id = "5b0f6f0e-7c1a-4d43-9b2e-8f2f6f1a7c11"

    private static func ask(_ state: String, price: String? = "0.60", code: String? = nil, message: String? = nil, kind: String = "change_clip") -> VisualAsk {
        let body: [String: Any] = ["ask_id": id, "kind": kind, "request": "Make it snow", "start_s": 2.0, "covers_s": 3.0, "seconds": 3,
                                   "estimate_usd": price as Any? ?? NSNull(), "state": state, "code": code as Any? ?? NSNull(),
                                   "message": message as Any? ?? NSNull()]
        return try! JSONDecoder().decode(VisualAsk.self, from: JSONSerialization.data(withJSONObject: body))
    }

    private func rig(_ client: FakeVisualAskClient, consent: GeneratedMediaConsentAnswer = .granted) -> VisualAskCoordinator {
        let asks = VisualAskCoordinator(pollDelay: .milliseconds(1))
        asks.configure(client: client, itemID: "item", consent: { consent }, draftChanged: { client.record("draft") })
        return asks
    }

    private func shown(_ client: FakeVisualAskClient, consent: GeneratedMediaConsentAnswer = .granted) async -> VisualAskCoordinator {
        let asks = rig(client, consent: consent)
        asks.show(Self.id)
        await asks.waitForIdle()
        return asks
    }

    func testP1OnlyAWholeOfferOfThisVideoIsDrawnAndOnlyOnce() throws {
        func event(_ sequence: Int, _ change: [String: Any] = [:]) throws -> ThreadEvent {
            let payload = ["v": 1, "item_id": "ITEM", "ask_id": Self.id].merging(change) { $1 }
            let body: [String: Any] = ["id": "event-\(sequence)", "sequence": sequence, "revision": sequence, "role": "assistant",
                                       "event_type": "visual_offer", "content": NSNull(), "payload": payload, "created_at": "2026-12-29T10:44:54Z"]
            let decoder = JSONDecoder()
            decoder.dateDecodingStrategy = .iso8601
            return try decoder.decode(ThreadEvent.self, from: JSONSerialization.data(withJSONObject: body))
        }
        XCTAssertEqual(VisualOffer.offers(in: [try event(9), try event(4)], itemID: "item"), [VisualOffer(askID: Self.id, sequence: 4)])
        for broken in [["v": 2], ["item_id": "other"], ["ask_id": ""]] as [[String: Any]] {
            XCTAssertEqual(VisualOffer.offers(in: [try event(4, broken)], itemID: "item"), [])
        }
        XCTAssertEqual(VisualOffer.offers(in: [try event(4)], itemID: nil), [])
    }

    func testP2P3TwoTapsBuyOnceForThePriceShown() async {
        let client = FakeVisualAskClient(reads: [Self.ask("offered"), Self.ask("making"), Self.ask("placed")], makes: [.success(Self.ask("making"))])
        let asks = await shown(client)
        asks.make(Self.id)
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "make 0.60", "read", "read", "draft"])
        XCTAssertEqual(asks.ask(Self.id)?.state, .placed)
        XCTAssertNil(asks.step(Self.id))
    }

    func testP2AfterNoAnswerTheAppReadsAndNeverBuysByItself() async {
        let arrived = FakeVisualAskClient(reads: [Self.ask("offered"), Self.ask("making"), Self.ask("placed")], makes: [.failure(APIError.offline)])
        var asks = await shown(arrived)
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(arrived.calls.filter { $0.hasPrefix("make") }.count, 1)
        XCTAssertEqual(asks.ask(Self.id)?.state, .placed)
        XCTAssertNil(asks.problem(Self.id))

        let lost = FakeVisualAskClient(reads: [Self.ask("offered")], makes: [.failure(APIError.offline)])
        asks = await shown(lost)
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(lost.calls.filter { $0.hasPrefix("make") }.count, 1)
        XCTAssertEqual(asks.problem(Self.id), CutawayProblem.unreachable.message)
        XCTAssertEqual(asks.ask(Self.id)?.canBeMade, true)
    }

    func testX2ThePictureIsSentOnlyWhenSheSawIt() async {
        for seen in [true, false] {
            let client = FakeVisualAskClient(reads: [Self.ask("offered")], makes: [.success(Self.ask("placed"))])
            let asks = await shown(client)
            if seen { asks.previews.saw(Self.id) }
            asks.make(Self.id)
            // Drawn after her tap.
            asks.previews.saw(Self.id)
            await asks.waitForIdle()
            XCTAssertEqual(client.calls[1], seen ? "make 0.60 with preview" : "make 0.60")
        }
    }

    func testP3AChangedPriceIsShownAndWaitsForANewTap() async {
        let changed = APIError.conflict(detail: ConflictDetail("The price has changed.", code: "ask_changed"))
        let client = FakeVisualAskClient(reads: [Self.ask("offered"), Self.ask("offered", price: "0.80")],
                                         makes: [.failure(changed), .success(Self.ask("placed"))])
        let asks = await shown(client)
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "make 0.60", "read"])
        XCTAssertEqual(asks.problem(Self.id), "The price has changed.")
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(client.calls.suffix(2), ["make 0.80", "draft"])
    }

    func testP3WithoutAPriceNothingCanBeBought() async {
        for price in [nil, "soon", "0"] as [String?] {
            let client = FakeVisualAskClient(reads: [Self.ask("offered", price: price, code: "ask_clip_gone", message: "That clip is gone.")])
            let asks = await shown(client)
            asks.make(Self.id)
            await asks.waitForIdle()
            XCTAssertEqual(client.calls, ["read"])
        }
    }

    /// G11 in docs/pipelines/visual-graphics.md. None of her footage is sent, so no answer about that is asked for.
    func testG11AnAnimationHasNoPriceAndAFailedOneIsTriedAgain() async {
        func graphic(_ state: String) -> VisualAsk { Self.ask(state, price: nil, kind: "add_graphic") }
        let client = FakeVisualAskClient(reads: [graphic("failed"), graphic("making"), graphic("placed")], makes: [.success(graphic("making"))])
        let asks = await shown(client, consent: .declined)
        asks.make(Self.id)
        asks.make(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "make 0", "read", "read", "draft"])
        for state in ["offered", "making", "ready", "placed", "removed"] { XCTAssertFalse(graphic(state).canBeMade, state) }
    }

    /// G10: it has its own bar and its own card, and is no version of the clip under it.
    func testG10AnAnimationIsNoVersionOfItsClip() async {
        let graphic = Self.ask("placed", price: nil, kind: "add_graphic")
        XCTAssertEqual(graphic.cardID, "graphic-\(Self.id)")
        XCTAssertNil(NativeShotVersions.askID(graphic.cardID))
        XCTAssertEqual(NativeShotVersions.askID(Self.ask("placed").cardID), Self.id)
    }

    func testP4WithoutHerYesNothingIsSentAndNotNowIsNoError() async {
        for (answer, says) in [(GeneratedMediaConsentAnswer.declined, false), (.unavailable, true), (.outOfDate, true)] {
            let client = FakeVisualAskClient(reads: [Self.ask("offered")])
            let asks = await shown(client, consent: answer)
            asks.make(Self.id)
            await asks.waitForIdle()
            XCTAssertFalse(client.calls.contains { $0.hasPrefix("make") })
            XCTAssertEqual(asks.problem(Self.id) != nil, says)
            XCTAssertNil(asks.step(Self.id))
        }
    }

    func testP5P6AClipBeingMadeGoesOnThroughABadConnection() async {
        let client = FakeVisualAskClient(reads: [Self.ask("making"), Self.ask("placed")], failures: 5)
        let asks = await shown(client)
        XCTAssertEqual(asks.ask(Self.id)?.state, .placed)
        XCTAssertNil(asks.problem(Self.id))
        XCTAssertEqual(client.calls.last, "draft")
    }

    func testP6ARefusedCheckOrNoConnectionEndsTheSpinner() async {
        let refused = APIError.conflict(detail: ConflictDetail("This can’t be read now.", code: "ask_unavailable"))
        for (error, checks) in [(refused as Error, 1), (APIError.offline as Error, 20)] {
            let client = FakeVisualAskClient(reads: [Self.ask("making"), Self.ask("placed")], failures: checks, error: error)
            let asks = await shown(client)
            XCTAssertTrue(asks.isUnchecked(Self.id))
            XCTAssertNotNil(asks.problem(Self.id))
            asks.read(Self.id)
            await asks.waitForIdle()
            XCTAssertFalse(asks.isUnchecked(Self.id))
            XCTAssertEqual(asks.ask(Self.id)?.state, .placed)
        }
    }

    func testP7TakingOutAndPuttingBackMakeTheEditorRead() async {
        let client = FakeVisualAskClient(reads: [Self.ask("placed")], moves: [.success(Self.ask("removed")), .success(Self.ask("placed"))])
        let asks = await shown(client)
        asks.remove(Self.id)
        await asks.waitForIdle()
        asks.place(Self.id)
        await asks.waitForIdle()
        XCTAssertEqual(client.calls, ["read", "draft", "remove", "draft", "list", "place", "draft", "list"])
    }

    func testD5NothingIsMadeOrMovedWhileUnsavedEditsCannotBeStored() async {
        let client = FakeVisualAskClient(reads: [Self.ask("offered")])
        let asks = VisualAskCoordinator(pollDelay: .milliseconds(1))
        asks.configure(client: client, itemID: "item", consent: { .granted }, settle: { false }, draftChanged: {})
        asks.show(Self.id)
        await asks.waitForIdle()
        asks.make(Self.id)
        await asks.waitForIdle()
        asks.place(Self.id)
        await asks.waitForIdle()
        XCTAssertFalse(client.calls.contains { $0.hasPrefix("make") || $0 == "place" })
        XCTAssertEqual(asks.problem(Self.id), CutawayProblem.unreachable.message)
    }

    func testD8AnOlderServersAnswerStillMakesACard() {
        let old = Self.ask("placed")
        XCTAssertNil(old.stillURL)
        XCTAssertNil(old.slotID)
        XCTAssertEqual(VisualText.place(old), "0:02 to 0:05")
        XCTAssertTrue(Self.ask("ready", code: "ask_not_good").cameOutBadly)
        XCTAssertFalse(Self.ask("ready", code: "ask_no_room").cameOutBadly)
    }

    func testP8AnUnknownStateSellsNothingAndDoesNotSpin() {
        let later = Self.ask("paused", message: "Kria paused this.")
        XCTAssertEqual(later.state, .unrecognized)
        XCTAssertFalse(later.canBeMade)
        XCTAssertFalse(later.isOnItsWay)
    }

    func testP9AFinishedClipWaitsForTheChatTurn() async {
        let client = FakeVisualAskClient(reads: [Self.ask("ready", code: "busy"), Self.ask("ready", code: "busy"), Self.ask("placed")])
        let asks = await shown(client)
        XCTAssertEqual(client.calls, ["read", "read", "read", "draft"])
        XCTAssertEqual(asks.ask(Self.id)?.state, .placed)
        XCTAssertFalse(Self.ask("ready", code: "ask_no_room").isOnItsWay, "that one waits for her")
    }
}

private final class FakeVisualAskClient: VisualAskClient, @unchecked Sendable {
    private let lock = NSLock()
    private var recorded: [String] = []
    private var reads: [VisualAsk], makes: [Result<VisualAsk, Error>], moves: [Result<VisualAsk, Error>], failures: Int
    private let error: Error
    var listed: [VisualAsk] = []

    /// `failures`: how many reads fail after the first one.
    init(reads: [VisualAsk], makes: [Result<VisualAsk, Error>] = [], moves: [Result<VisualAsk, Error>] = [], failures: Int = 0,
         error: Error = APIError.offline) {
        (self.reads, self.makes, self.moves, self.failures, self.error) = (reads, makes, moves, failures, error)
    }

    var calls: [String] { lock.withLock { recorded } }
    func record(_ call: String) { lock.withLock { recorded.append(call) } }

    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk {
        try lock.withLock {
            recorded.append("read")
            if recorded.count > 1, failures > 0 { failures -= 1; throw error }
            return reads.count > 1 ? reads.removeFirst() : reads[0]
        }
    }
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String, withPreview: Bool) async throws -> VisualAsk {
        try lock.withLock { recorded.append("make \(estimateUSD)\(withPreview ? " with preview" : "")"); return try makes.removeFirst().get() }
    }
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk {
        try lock.withLock { recorded.append("place"); return try moves.removeFirst().get() }
    }
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk {
        try lock.withLock { recorded.append("remove"); return try moves.removeFirst().get() }
    }
    func visualAsks(itemID: String) async throws -> [VisualAsk] {
        lock.withLock { recorded.append("list"); return listed }
    }
}
