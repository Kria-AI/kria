import XCTest
@testable import Kria

/// Kria's own ideas for a video. The D numbers are those of "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor final class VisualIdeasTests: XCTestCase {
    private nonisolated static func answer(_ ids: [String], slot: String = "s1") -> VisualIdeas {
        VisualIdeas(code: "ok", message: "", ideas: ids.map {
            VisualIdea(id: $0, title: $0, line: "", why: "", slotID: slot, start: 0, shot: 1, isAsked: false, stillURL: nil)
        }, skipped: [])
    }

    private func rig(_ client: FakeVisualIdeasClient, item: String = "item", settles: Bool = true) -> VisualIdeasCoordinator {
        let ideas = VisualIdeasCoordinator()
        ideas.configure(client: client, itemID: item, settle: { settles })
        return ideas
    }

    func testD1AnOlderServerHasNoCapabilityAndNothingIsAsked() async throws {
        let old = try JSONDecoder().decode(CreationCapabilities.self, from: Data(#"{"formats": [], "runtime_versions": [1]}"#.utf8))
        XCTAssertFalse(old.visualIdeasEnabled)
        let ideas = VisualIdeasCoordinator()
        XCTAssertFalse(ideas.isOffered)
        let answer = await ideas.look(.video)
        XCTAssertNil(answer)
        XCTAssertNil(ideas.problem(.video))
    }

    func testD2ALostPickCanBeTappedAgainAndPicksTheSameIdea() async {
        let client = FakeVisualIdeasClient(answer: Self.answer(["a", "b"]))
        let ideas = rig(client)
        await ideas.look(.video)
        client.fails = true
        let lost = await ideas.pick(ideas.ideas(.video)[0], at: .video)
        XCTAssertNil(lost)
        XCTAssertNotNil(ideas.problem(.video))
        XCTAssertEqual(ideas.ideas(.video).map(\.id), ["a", "b"])
        client.fails = false
        let ask = await ideas.pick(ideas.ideas(.video)[0], at: .video)
        XCTAssertNotNil(ask)
        XCTAssertEqual(client.calls, ["look", "pick a", "pick a"])
        XCTAssertEqual(ideas.ideas(.video).map(\.id), ["b"])
        XCTAssertNil(ideas.picking)
    }

    func testD3AnAnswerForAnotherVideoIsDropped() async {
        let client = FakeVisualIdeasClient(answer: Self.answer(["a"]))
        let ideas = rig(client)
        client.onLook = { ideas.configure(client: client, itemID: "other", settle: { true }) }
        let answer = await ideas.look(.video)
        XCTAssertNil(answer)
        XCTAssertEqual(ideas.ideas(.video), [])
        XCTAssertFalse(ideas.isLooking(.video))
        XCTAssertTrue(ideas.isOffered)
    }

    func testD4AFailedLookSaysSoOnceAndCanBeTriedAgain() async {
        let client = FakeVisualIdeasClient(answer: Self.answer(["a"]))
        client.fails = true
        let ideas = rig(client)
        await ideas.look(.video)
        XCTAssertNotNil(ideas.problem(.video))
        XCTAssertNil(ideas.answer(.video))
        XCTAssertFalse(ideas.isLooking(.video))
        client.fails = false
        await ideas.look(.video)
        XCTAssertNil(ideas.problem(.video))
        XCTAssertEqual(ideas.ideas(.video).count, 1)
    }

    func testD5NothingIsSentWhileUnsavedEditsCannotBeStored() async {
        let client = FakeVisualIdeasClient(answer: Self.answer(["a"]))
        let ideas = rig(client, settles: false)
        await ideas.look(.shot("s1"), wish: "snow")
        XCTAssertEqual(client.calls, [])
        XCTAssertNotNil(ideas.problem(.shot("s1")))
    }

    func testD6NotForMeThatDidNotArriveBringsTheIdeaBack() async {
        let client = FakeVisualIdeasClient(answer: Self.answer(["a", "b"]))
        let ideas = rig(client)
        await ideas.look(.video)
        client.fails = true
        await ideas.sendAway(ideas.ideas(.video)[0])
        XCTAssertEqual(ideas.ideas(.video).map(\.id), ["a", "b"])
        XCTAssertNil(ideas.sentAway)
        XCTAssertNotNil(ideas.problem(.video))
    }

    func testAClosedHintStaysAwayAndTheIdeaStaysInVisuals() async {
        let ideas = rig(FakeVisualIdeasClient(answer: Self.answer(["a"])))
        await ideas.look(.video)
        let hint = ideas.hint(for: "s1")
        XCTAssertEqual(hint?.id, "a")
        XCTAssertNil(ideas.hint(for: "s2"))
        if let hint { ideas.closeHint(hint) }
        XCTAssertNil(ideas.hint(for: "s1"))
        XCTAssertEqual(ideas.ideas(.video).count, 1)
    }
}

private final class FakeVisualIdeasClient: VisualIdeasClient, @unchecked Sendable {
    private let answer: VisualIdeas
    private(set) var calls: [String] = []
    var fails = false
    var onLook: (@MainActor () -> Void)?

    init(answer: VisualIdeas) { self.answer = answer }

    func visualIdeas(itemID: String, wish: String, another: Bool, slotID: String?) async throws -> VisualIdeas {
        calls.append("look")
        await onLook?()
        if fails { throw APIError.offline }
        return answer
    }
    func pickVisualIdea(itemID: String, ideaID: String) async throws -> VisualAsk {
        calls.append("pick \(ideaID)")
        if fails { throw APIError.offline }
        return try JSONDecoder().decode(VisualAsk.self, from: Data(#"{"ask_id": "ask", "kind": "change_clip", "request": "a", "state": "offered"}"#.utf8))
    }
    func dismissVisualIdea(itemID: String, ideaID: String, dismissed: Bool) async throws -> VisualIdeas {
        calls.append("dismiss \(ideaID)")
        if fails { throw APIError.offline }
        return answer
    }
}
