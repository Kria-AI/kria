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

    func testATransitionFromTheOptionsToItsRemoval() async throws {
        try open("transition")
        let api = NativeEditorTestSupport.api()
        let place = CutEffectPlace.cut(left: "cut-0", right: "cut-1")
        let idea = CutEffectIdea(parts: ["detail": "the round light", "opening": "its warm glow", "reveal": "the lamp"])
        var other = idea
        other.parts["opening"] = "warm fog"

        let options = try await step("options") { try await api.cutEffectOptions(itemID: "item", place) }
        XCTAssertTrue(options.connects)
        XCTAssertFalse(options.options.isEmpty)
        XCTAssertFalse(options.starters.isEmpty)
        XCTAssertTrue(options.starters.allSatisfy { !$0.id.isEmpty && $0.idea.isComplete(place.fields) && $0.idea.parts.count == place.fields.count })

        let added = try effect(try await step("add") { try await api.moveCutEffect(itemID: "item", .add(place, duration: 2, balance: 0.5)) })
        XCTAssertEqual([added.leftSlotID, added.rightSlotID], ["cut-0", "cut-1"])
        XCTAssertNil(added.activeTakeID)

        let quote = try await step("quote") { try await api.quoteCutEffect(itemID: "item", place, id: added.id, idea) }
        XCTAssertEqual(quote.seconds, 2)
        XCTAssertEqual(quote.estimateUSD, "0.20")
        XCTAssertNil(quote.reuseTakeID)

        do {
            _ = try await step("make refused") { try await api.moveCutEffect(itemID: "item", .make(place, id: added.id, other, digest: quote.digest)) }
            XCTFail("an approval for other words was taken")
        } catch {
            guard case .refused("quote_changed", let message) = CutawayProblem(error) else { return XCTFail("\(error)") }
            XCTAssertFalse(message.isEmpty)
        }

        let making = try effect(try await step("make") { try await api.moveCutEffect(itemID: "item", .make(place, id: added.id, idea, digest: quote.digest)) })
        XCTAssertTrue(making.pending)
        XCTAssertEqual(making.takes.map(\.state), [.making])
        XCTAssertNil(making.usable(making.takes.first?.id))

        let listed = try await step("list") { try await api.transitions(itemID: "item") }
        let ready = try XCTUnwrap(listed.first)
        let take = try XCTUnwrap(ready.usable(ready.takes.first?.id))
        XCTAssertFalse(ready.pending)
        XCTAssertNil(ready.activeTakeID, "a finished version waits until it is used")

        let playing = try effect(try await step("choose") { try await api.moveCutEffect(itemID: "item", .choose(place, id: added.id, take: take.id)) })
        XCTAssertEqual(playing.activeTakeID, take.id)

        let again = try await step("quote again") { try await api.quoteCutEffect(itemID: "item", place, id: added.id, idea) }
        XCTAssertEqual(again.reuseTakeID, take.id)

        let off = try effect(try await step("change") { try await api.moveCutEffect(itemID: "item", .change(place, id: added.id, ["bypassed": .bool(true)])) })
        XCTAssertTrue(off.bypassed)

        let removed = try await step("remove") { try await api.moveCutEffect(itemID: "item", .remove(place, id: added.id)) }
        XCTAssertEqual(removed, .removed)
        let left = try await step("list empty") { try await api.transitions(itemID: "item") }
        XCTAssertTrue(left.isEmpty)
        XCTAssertTrue(steps.isEmpty)
    }

    func testALoopFromTheOptionsToItsRemoval() async throws {
        try open("loop")
        let api = NativeEditorTestSupport.api()
        let idea = CutEffectIdea(parts: ["detail": "light", "motif": "its warm glow"])

        let options = try await step("options") { try await api.cutEffectOptions(itemID: "item", .loop) }
        XCTAssertTrue(options.connects)
        XCTAssertFalse(options.starters.isEmpty)
        XCTAssertTrue(options.starters.allSatisfy { $0.idea.isComplete(CutEffectIdea.loopFields) && $0.idea.parts.count == 2 })

        let added = try effect(try await step("add") { try await api.moveCutEffect(itemID: "item", .add(.loop, duration: 2, balance: 1)) })
        XCTAssertEqual(added.sound, .asIs)
        let quote = try await step("quote") { try await api.quoteCutEffect(itemID: "item", .loop, id: added.id, idea) }
        let making = try effect(try await step("make") { try await api.moveCutEffect(itemID: "item", .make(.loop, id: added.id, idea, digest: quote.digest)) })
        XCTAssertTrue(making.pending)

        let state = try await step("read") { try await api.videoLoop(itemID: "item") }
        let ready = try XCTUnwrap(state.loop)
        XCTAssertFalse(state.openingCloses)
        XCTAssertNil(ready.activeTakeID, "a finished version waits until it is used")
        let take = try XCTUnwrap(ready.usable(ready.takes.first?.id))

        let playing = try effect(try await step("choose") { try await api.moveCutEffect(itemID: "item", .choose(.loop, id: added.id, take: take.id)) })
        XCTAssertEqual(playing.activeTakeID, take.id)
        let faded = try effect(try await step("change") { try await api.moveCutEffect(itemID: "item", .change(.loop, id: added.id, ["sound": .string("fade")])) })
        XCTAssertEqual(faded.sound, .fade)
        let removed = try await step("remove") { try await api.moveCutEffect(itemID: "item", .remove(.loop, id: added.id)) }
        guard case .loop(let gone) = removed else { return XCTFail("\(removed)") }
        XCTAssertNil(gone.loop)
        XCTAssertTrue(steps.isEmpty)
    }

    /// T17: the server refuses control characters, joiners and more than 160 code points, so the field never holds them.
    func testT17TheFieldHoldsOnlyWordsTheServerTakes() {
        XCTAssertEqual(CutEffectIdea.typed("the sea\nat night"), "the sea at night")
        XCTAssertEqual(CutEffectIdea.typed("ışık, Straße, das Meer"), "ışık, Straße, das Meer")
        XCTAssertEqual(CutEffectIdea.typed("a\u{0}b\u{200B}c"), "abc")
        XCTAssertFalse(CutEffectIdea.typed("👨‍👩‍👧").unicodeScalars.contains("\u{200D}"))
        XCTAssertEqual(CutEffectIdea.typed(String(repeating: "👍🏽", count: 100)).unicodeScalars.count, CutEffectIdea.longest)
    }
}
