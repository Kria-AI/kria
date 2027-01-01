import XCTest
@testable import Kria

/// KRI-1830, KRI-1831: the app's client against what the real routes answered. `cut_effects_wire.json` is recorded by the
/// server's `tests/kria/test_cut_effects_wire_postgres.py`, which fails when a route no longer answers this way. This test
/// makes the same moves, compares what the app sends with the recorded requests and reads the recorded answers.
@MainActor
final class CutEffectWireTests: XCTestCase {
    override func tearDown() { NativeEditorURLProtocol.handler = nil; super.tearDown() }

    private struct Step {
        let name: String, method: String, path: String, status: Int, body: JSONValue, answer: JSONValue

        init(_ value: JSONValue) throws {
            guard case .object(let row) = value, case .number(let status)? = row["status"] else { throw APIError.invalidResponse }
            name = try XCTUnwrap(row["name"]?.stringValue)
            method = try XCTUnwrap(row["method"]?.stringValue)
            path = try XCTUnwrap(row["path"]?.stringValue)
            self.status = Int(status)
            body = row["body"] ?? .null
            answer = row["answer"] ?? .null
        }
    }

    private var steps: [Step] = []

    private func open(_ order: String) throws {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("src/apps/api/tests/fixtures/cut_effects_wire.json"))
        let file = try JSONDecoder().decode([String: JSONValue].self, from: data)
        steps = try XCTUnwrap(file[order]?.arrayValue).map(Step.init)
    }

    /// Answers the next request with the next recorded answer, and checks that it was the recorded request.
    private func step<T>(_ name: String, _ call: () async throws -> T) async throws -> T {
        let step = steps.removeFirst()
        XCTAssertEqual(step.name, name)
        var asked: (method: String?, path: String?, body: Data)?
        let answer = step.answer == .null ? Data() : try JSONEncoder().encode(step.answer)
        NativeEditorURLProtocol.handler = { request in
            asked = (request.httpMethod, request.url?.path, NativeEditorTestSupport.bodyData(request))
            return (step.status, answer)
        }
        defer {
            XCTAssertEqual(asked?.method, step.method, name)
            XCTAssertEqual(asked?.path, "/plan-items/item" + step.path, name)
            let sent = (asked?.body).flatMap { try? JSONDecoder().decode(JSONValue.self, from: $0) } ?? .null
            XCTAssertEqual(sent, step.body, name)
        }
        return try await call()
    }

    private func effect(_ answer: CutEffectAnswer) throws -> CutEffect {
        switch answer {
        case .effect(let effect): effect
        case .loop(let state): try XCTUnwrap(state.loop)
        case .removed: throw APIError.invalidResponse
        }
    }

    private let tap = UUID(uuidString: "5b0a4f0e-6b43-4d3a-9d15-9d0f0b6f1830")!

    func testATransitionFromItsIdeaToItsRemoval() async throws {
        try open("transition")
        let api = NativeEditorTestSupport.api()
        let place = CutEffectPlace.cut(left: "cut-0", right: "cut-1")

        let all = try await step("ideas of the video") { try await api.cutEffectIdeas(itemID: "item", .init()) }
        XCTAssertTrue(all.ideas.contains { $0.place == place })
        XCTAssertTrue(all.ideas.contains { $0.place == .loop })
        XCTAssertFalse(all.message.isEmpty)
        let found = try await step("ideas") { try await api.cutEffectIdeas(itemID: "item", .init(place: place)) }
        let idea = try XCTUnwrap(found.ideas.first)
        XCTAssertEqual(idea.place, place)
        XCTAssertFalse(idea.title.isEmpty || idea.line.isEmpty)
        XCTAssertEqual([idea.estimateUSD, String(idea.seconds)], ["0.20", "2"])
        do {
            _ = try await step("ideas for words") { try await api.cutEffectIdeas(itemID: "item", .init(place: place, wish: "A title")) }
            XCTFail("an idea that asks for lettering was taken")
        } catch {
            guard case .refused("idea_asks_for_words", _) = CutawayProblem(error) else { return XCTFail("\(error)") }
        }

        let cheap = CutEffectIdea(id: idea.id, kind: idea.kind, title: idea.title, line: idea.line, leftSlotID: idea.leftSlotID, rightSlotID: idea.rightSlotID,
                                  cutS: idea.cutS, seconds: idea.seconds, estimateUSD: "0.01")
        do {
            try await step("make refused") { try await api.makeCutEffect(itemID: "item", cheap, tap: tap) }
            XCTFail("a clip was sold above the price shown")
        } catch {
            guard case .refused("quote_changed", let message) = CutawayProblem(error) else { return XCTFail("\(error)") }
            XCTAssertFalse(message.isEmpty)
        }
        try await step("make") { try await api.makeCutEffect(itemID: "item", idea, tap: tap) }

        let listed = try await step("list making") { try await api.transitions(itemID: "item") }
        let making = try XCTUnwrap(listed.first)
        XCTAssertEqual([making.leftSlotID, making.rightSlotID], ["cut-0", "cut-1"])
        XCTAssertTrue(making.pending)
        XCTAssertEqual(making.takes.map(\.state), [.making])
        XCTAssertNil(making.usable(making.takes.first?.id))

        let finished = try await step("list") { try await api.transitions(itemID: "item") }
        let ready = try XCTUnwrap(finished.first)
        let take = try XCTUnwrap(ready.usable(ready.takes.first?.id))
        XCTAssertFalse(ready.pending)
        XCTAssertNil(ready.activeTakeID, "a finished version waits until it is used")

        let playing = try effect(try await step("choose") { try await api.moveCutEffect(itemID: "item", .choose(place, id: ready.id, take: take.id)) })
        XCTAssertEqual(playing.activeTakeID, take.id)
        let off = try effect(try await step("change") { try await api.moveCutEffect(itemID: "item", .change(place, id: ready.id, ["bypassed": .bool(true)])) })
        XCTAssertTrue(off.bypassed)
        let removed = try await step("remove") { try await api.moveCutEffect(itemID: "item", .remove(place, id: ready.id)) }
        XCTAssertEqual(removed, .removed)
        let left = try await step("list empty") { try await api.transitions(itemID: "item") }
        XCTAssertTrue(left.isEmpty)
        XCTAssertTrue(steps.isEmpty)
    }

    func testALoopFromItsIdeaToItsRemoval() async throws {
        try open("loop")
        let api = NativeEditorTestSupport.api()

        let found = try await step("ideas") { try await api.cutEffectIdeas(itemID: "item", .init(place: .loop)) }
        let idea = try XCTUnwrap(found.ideas.first)
        XCTAssertEqual(idea.place, .loop)
        try await step("make") { try await api.makeCutEffect(itemID: "item", idea, tap: tap) }

        let state = try await step("read") { try await api.videoLoop(itemID: "item") }
        let ready = try XCTUnwrap(state.loop)
        XCTAssertFalse(state.openingCloses)
        XCTAssertNil(ready.activeTakeID, "a finished version waits until it is used")
        let take = try XCTUnwrap(ready.usable(ready.takes.first?.id))

        let playing = try effect(try await step("choose") { try await api.moveCutEffect(itemID: "item", .choose(.loop, id: ready.id, take: take.id)) })
        XCTAssertEqual(playing.activeTakeID, take.id)
        let faded = try effect(try await step("change") { try await api.moveCutEffect(itemID: "item", .change(.loop, id: ready.id, ["sound": .string("fade")])) })
        XCTAssertEqual(faded.sound, .fade)
        let moved = try effect(try await step("move") { try await api.moveCutEffect(itemID: "item", .moveLoop(duration: 2)) })
        XCTAssertEqual(moved.takes.map(\.id), ready.takes.map(\.id), "the loop keeps its versions")
        let removed = try await step("remove") { try await api.moveCutEffect(itemID: "item", .remove(.loop, id: ready.id)) }
        guard case .loop(let gone) = removed else { return XCTFail("\(removed)") }
        XCTAssertNil(gone.loop)
        XCTAssertTrue(steps.isEmpty)
    }

    /// T17: the server refuses control characters, joiners and more than 1000 code points, so the field never holds them.
    func testT17TheFieldHoldsOnlyWordsTheServerTakes() {
        XCTAssertEqual(CutEffectWish.typed("the sea\nat night"), "the sea at night")
        XCTAssertEqual(CutEffectWish.typed("ışık, Straße, das Meer"), "ışık, Straße, das Meer")
        XCTAssertEqual(CutEffectWish.typed("a\u{0}b\u{200B}c"), "abc")
        XCTAssertFalse(CutEffectWish.typed("👨‍👩‍👧").unicodeScalars.contains("\u{200D}"))
        XCTAssertEqual(CutEffectWish.typed(String(repeating: "👍🏽", count: 700)).unicodeScalars.count, CutEffectWish.longest)
    }
}
