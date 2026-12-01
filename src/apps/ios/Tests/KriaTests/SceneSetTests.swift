import XCTest
@testable import Kria

/// KRI-1711: generated scenes are offered, picked and made in the chat (`scene_set` events, KRI-1709). Failure modes
/// pinned here, written before the code:
///
/// - a payload of an unknown version, phase or row state drawing a half-read card (an older build reading a newer set);
/// - an older event of a set drawn over its newest one, or one set drawn as several rows;
/// - the making or done phase holding the next ask, or an ideas card a typed reply walked away from staying open;
/// - more than `max_scenes` picked in all (ideas plus own prompts): the server answers 422;
/// - a blank own prompt counted or sent (422), or a prompt longer than 500 characters sent (422) instead of the field
///   stopping at the limit;
/// - an idea the creator did not edit sending a prompt, or an edit back to the idea's own words counting as an edit;
/// - "Not now" doing anything but sending the empty answer;
/// - a double tap sending the pick twice, a failed pick losing the draft, a 409 drawn as a failure;
/// - the ideas card flashing back between the pick response and the thread event that records it;
/// - making a scene that is not `making` (an idea, a passed or failed row: nothing is spent before the pick, and a
///   failed row is retried only by the creator's tap), or making one twice in a run;
/// - two scenes of one set made at once (each make places a scene into the same draft);
/// - a make still in flight not being asked again until it settles, or a relaunch mid-making never finishing;
/// - Retry reaching a row that may already have been paid for (`retryable: false`), or making the other rows again;
/// - an offline make giving up for good instead of trying again;
/// - Undo on a row that is not ready, a double tap undoing twice, or a failed undo hiding the ready row.
/// - a prompt the field allows that the server refuses: the server counts code points, so an emoji counts two or more;
/// - an undo racing a make or a retry into the same draft;
/// - a make the server refuses for good (409, 404, 426) spinning forever with no word.
@MainActor
final class SceneSetTests: XCTestCase {
    private func row(_ id: String, _ state: String, own: Bool = false, retryable: Bool = false, title: String? = nil,
                     shows: String? = nil, prompt: String? = nil) -> [String: Any] {
        ["id": id, "title": title ?? "Title \(id)", "shows": shows ?? "Shows \(id)", "mode": "cover",
         "quote": own ? "" : "quote \(id)", "quote_start_s": own ? NSNull() : 12.0, "quote_end_s": own ? NSNull() : 14.1,
         "start_s": own ? NSNull() : 12.0, "length_s": own ? NSNull() : 3.0, "own": own, "prompt": prompt ?? shows ?? "Shows \(id)",
         "state": state, "operation_id": NSNull(), "placement_id": state == "ready" ? "p-\(id)" as Any : NSNull(),
         "error_code": state == "failed" ? "provider_rejected" as Any : NSNull(), "retryable": retryable]
    }

    private func payload(_ set: String = "s1", phase: String = "ideas", scenes: [[String: Any]] = [], v: Int = 1,
                         skipped: String? = nil, maxScenes: Int = 4) -> [String: JSONValue] {
        let body: [String: Any] = ["v": v, "set_id": set, "phase": phase, "origin": "server", "request": "", "max_scenes": maxScenes,
                                   "skipped": skipped as Any? ?? NSNull(), "scenes": scenes,
                                   "scene_ids": scenes.filter { $0["state"] as? String == "ready" }.compactMap { $0["id"] }]
        return try! JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: body))
    }

    private func event(_ sequence: Int, _ body: [String: JSONValue], role: String = "assistant", type: String = "scene_set") -> ThreadEvent {
        ThreadEvent(id: "e\(sequence)", sequence: sequence, revision: sequence, role: role, eventType: type, content: nil,
                    payload: body, createdAt: Date(timeIntervalSince1970: 0))
    }

    private func sceneSet(phase: String = "ideas", _ scenes: [[String: Any]]) -> SceneSet {
        SceneSet.parse(payload(phase: phase, scenes: scenes))!
    }

    private func ideas(_ count: Int = 3) -> SceneSet { sceneSet((1...count).map { row("i\($0)", "idea") }) }

    func testDecodesTheServerShape() throws {
        let parsed = try XCTUnwrap(SceneSet.parse(payload(phase: "making", scenes: [
            row("a", "ready"), row("b", "making"), row("c", "failed", retryable: true), row("d", "passed"), row("o", "making", own: true),
        ])))
        XCTAssertEqual(parsed.phase, .making)
        XCTAssertEqual(parsed.maxScenes, 4)
        XCTAssertEqual(parsed.scenes.map(\.state), [.ready, .making, .failed, .passed, .making])
        XCTAssertEqual(parsed.scenes[0].quote, "quote a")
        XCTAssertEqual(parsed.scenes[0].quoteStart, 12)
        XCTAssertEqual(parsed.scenes[0].start, 12)
        XCTAssertEqual(parsed.scenes[0].length, 3)
        XCTAssertNil(parsed.scenes[4].start, "an own prompt has no passage")
        XCTAssertTrue(parsed.scenes[4].own)
        XCTAssertTrue(parsed.scenes[2].canRetry)
        XCTAssertEqual(parsed.picked.map(\.id), ["a", "b", "c", "o"], "passed and idea rows were not picked")
    }

    func testAnUnknownVersionPhaseOrRowStateDrawsNothing() {
        XCTAssertNil(SceneSet.parse(payload(v: 2)))
        XCTAssertNil(SceneSet.parse(payload(phase: "review")))
        XCTAssertNil(SceneSet.parse(payload(scenes: [row("a", "stalled")])))
        XCTAssertNil(SceneSet.parse(payload("")))
        XCTAssertNil(SceneSet.parse(nil))
    }

    func testAFailedRowThatMayHaveBeenPaidForCannotBeRetried() throws {
        let parsed = try XCTUnwrap(SceneSet.parse(payload(phase: "done", scenes: [row("a", "failed", retryable: false)])))
        XCTAssertFalse(parsed.scenes[0].canRetry)
    }

    func testTheNewestEventOfASetWinsAndTheSetSitsWhereItWasOffered() {
        let folded = SceneSetThread.fold([
            event(5, payload(scenes: [row("a", "idea")])),
            event(6, payload(phase: "making", scenes: [row("a", "making")]), role: "user"),
            event(9, payload(phase: "done", scenes: [row("a", "ready")])),
            event(7, payload(phase: "making", scenes: [row("a", "making")])),
        ])
        XCTAssertEqual(folded.count, 1)
        XCTAssertEqual(folded[0].set.phase, .done)
        XCTAssertEqual(folded[0].sequence, 5)
        XCTAssertEqual(folded[0].id, "scene-set-s1")
    }

    func testTwoSetsStayTwoEntriesAndOtherEventsAreIgnored() {
        let folded = SceneSetThread.fold([event(2, payload("a")), event(3, payload("x"), type: "overlay_set"), event(4, payload("b")),
                                          event(5, payload("a", phase: "done"))])
        XCTAssertEqual(folded.map(\.set.id), ["a", "b"])
        XCTAssertEqual(folded.map(\.set.phase), [.done, .ideas])
    }

    func testASetWhoseNewestEventCannotBeReadIsHiddenNotShownStale() {
        XCTAssertTrue(SceneSetThread.fold([event(1, payload()), event(2, payload(phase: "making", v: 2))]).isEmpty)
    }

    func testOnlyTheIdeasPhaseIsAnAskAndATypedReplyClosesIt() {
        let open = SceneSetEntry(set: ideas(), anchorEventID: "e1", sequence: 1).askEntry(enabled: [.scene])
        XCTAssertEqual(open.asks.map(\.kind), [.scene])
        XCTAssertEqual(open.asks.first?.closer, .confirmedReply)
        let making = SceneSetEntry(set: sceneSet(phase: "making", [row("a", "making")]), anchorEventID: "e1", sequence: 1)
        XCTAssertTrue(making.askEntry(enabled: [.scene]).asks.isEmpty, "a status card never holds the next ask")
        XCTAssertTrue(SceneSetEntry(set: ideas(), anchorEventID: "e1", sequence: 1).askEntry(enabled: [.overlay]).asks.isEmpty)
    }

    func testTheCardPhaseFollowsTheAskStanding() {
        let set = ideas()
        XCTAssertEqual(set.askPhase(standing: .open, isSending: false, failure: nil), .open)
        XCTAssertEqual(set.askPhase(standing: .open, isSending: true, failure: nil), .submitting(""))
        XCTAssertEqual(set.askPhase(standing: .open, isSending: false, failure: "No"), .failed("No"))
        XCTAssertNil(set.askPhase(standing: .queued, isSending: false, failure: nil))
        XCTAssertNil(set.askPhase(standing: .answered, isSending: false, failure: nil), "a typed reply walked away from it")
        let making = sceneSet(phase: "making", [row("a", "making", title: "The switch"), row("b", "passed")])
        if case .answered = making.askPhase(standing: nil, isSending: false, failure: nil) {} else { XCTFail("an answered set is a status card") }
    }

    func testTheCapCountsIdeasAndOwnPromptsTogether() {
        var draft = ScenePickDraft(maxScenes: 4)
        for id in ["i1", "i2", "i3"] { draft.toggle(idea: id) }
        draft.beginOwn(nil)
        draft.setText("A map of the route")
        draft.save(in: ideas(5))
        XCTAssertEqual(draft.count, 4)
        XCTAssertTrue(draft.isFull)
        draft.toggle(idea: "i4")
        XCTAssertFalse(draft.isPicked("i4"), "a fifth scene cannot be ticked")
        draft.beginOwn(nil)
        XCTAssertNil(draft.editor, "no own prompt can be added at the cap")
        draft.toggle(idea: "i1")
        draft.toggle(idea: "i4")
        XCTAssertTrue(draft.isPicked("i4"))
    }

    func testABlankOwnPromptCannotBeSavedOrSent() {
        var draft = ScenePickDraft(maxScenes: 4)
        draft.beginOwn(nil)
        draft.setText("   \n ")
        XCTAssertFalse(draft.canSave)
        draft.save(in: ideas())
        XCTAssertTrue(draft.own.isEmpty)
        XCTAssertEqual(draft.body(for: ideas()), ScenePickBody(picks: [], own: []))
    }

    func testThePromptFieldStopsAtTheServersLimit() {
        var draft = ScenePickDraft(maxScenes: 4)
        draft.beginOwn(nil)
        draft.setText(String(repeating: "a", count: 520))
        XCTAssertEqual(draft.editor?.text.count, ScenePickDraft.maxPromptLength)
        XCTAssertEqual(ScenePickDraft.maxPromptLength, 500)
    }

    func testOnlyARealEditSendsAPromptAndEditingAnIdeaPicksIt() throws {
        let set = ideas()
        var draft = ScenePickDraft(maxScenes: 4)
        draft.beginEdit(set.scenes[0])
        XCTAssertEqual(draft.editor?.text, "Shows i1", "the editor opens on the idea's own words")
        draft.setText("  Eleven dots   move to a 4-3-3 ")
        draft.save(in: set)
        XCTAssertTrue(draft.isPicked("i1"))
        XCTAssertEqual(draft.prompt(for: set.scenes[0]), "Eleven dots move to a 4-3-3")
        draft.toggle(idea: "i2")
        XCTAssertEqual(draft.body(for: set), ScenePickBody(picks: [.init(sceneID: "i1", prompt: "Eleven dots move to a 4-3-3"),
                                                                    .init(sceneID: "i2", prompt: nil)], own: []))
        draft.beginEdit(set.scenes[0])
        draft.setText(" Shows   i1")
        draft.save(in: set)
        XCTAssertFalse(draft.isEdited("i1"), "the idea's own words are no edit")
        draft.beginEdit(set.scenes[0])
        draft.setText("")
        draft.save(in: set)
        XCTAssertFalse(draft.isEdited("i1"), "a blank edit is the idea's own words")
        XCTAssertEqual(try XCTUnwrap(draft.body(for: set).picks.first).prompt, nil)
    }

    func testThePromptLimitCountsCodePointsLikeTheServerAndNeverSplitsACharacter() {
        var draft = ScenePickDraft(maxScenes: 4)
        draft.beginOwn(nil)
        draft.setText(String(repeating: "👍🏽", count: 300))
        XCTAssertEqual(draft.editor?.text.unicodeScalars.count, 500)
        XCTAssertEqual(draft.editor?.text.count, 250)
        XCTAssertEqual(ScenePickDraft.length("🇹🇷 ok"), 5)
    }

    func testOwnPromptsKeepTheirOrderAndAnUntickedOneIsNotSent() {
        var draft = ScenePickDraft(maxScenes: 4)
        for text in ["First", "Second", "Third"] {
            draft.beginOwn(nil)
            draft.setText(text)
            draft.save(in: ideas())
        }
        draft.toggle(own: draft.own[1].id)
        XCTAssertEqual(draft.body(for: ideas()).own, ["First", "Third"])
        XCTAssertEqual(draft.count, 2)
    }

    func testCancelLeavesTheDraftAsItWas() {
        var draft = ScenePickDraft(maxScenes: 4)
        draft.beginEdit(ideas().scenes[0])
        draft.setText("Changed")
        draft.cancelEdit()
        XCTAssertNil(draft.editor)
        XCTAssertFalse(draft.isEdited("i1"))
        XCTAssertFalse(draft.isPicked("i1"))
    }

    func testPicksAreSentInTheSetsOrder() {
        var draft = ScenePickDraft(maxScenes: 4)
        draft.toggle(idea: "i3")
        draft.toggle(idea: "i1")
        XCTAssertEqual(draft.body(for: ideas()).picks.map(\.sceneID), ["i1", "i3"])
    }

    func testTheBodyEncodesTheRoutesShape() throws {
        let body = ScenePickBody(picks: [.init(sceneID: "i1", prompt: nil), .init(sceneID: "i2", prompt: "P")], own: ["Mine"])
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        let picks = try XCTUnwrap(json["picks"] as? [[String: Any]])
        XCTAssertEqual(picks[0]["scene_id"] as? String, "i1")
        XCTAssertNil(picks[0]["prompt"], "an unedited idea sends no prompt")
        XCTAssertEqual(picks[1]["prompt"] as? String, "P")
        XCTAssertEqual(json["own"] as? [String], ["Mine"])
    }

    private func coordinator(_ client: FakeSceneClient) -> SceneSetCoordinator {
        SceneSetCoordinator(client: client, threadID: UUID(), refresh: {}, retryDelay: .milliseconds(1))
    }

    func testADoubleTapSendsThePickOnceAndTheCardDoesNotFlashBack() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        let set = ideas()
        coordinator.changeDraft(set) { $0.toggle(idea: "i1") }
        coordinator.pick(set)
        coordinator.pick(set)
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("pick") }, ["pick s1 [i1] []"])
        XCTAssertEqual(coordinator.shown(set).phase, .making, "the answer the server took is drawn until the thread catches up")
    }

    func testNotNowSendsTheEmptyAnswer() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        coordinator.changeDraft(ideas()) { $0.toggle(idea: "i1") }
        coordinator.notNow(ideas())
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["pick s1 [] []"])
    }

    func testAFailedPickKeepsTheDraftSaysSoAndCanBeSentAgain() async {
        let client = FakeSceneClient()
        client.pickFailures = [APIError.offline]
        let coordinator = coordinator(client)
        let set = ideas()
        coordinator.changeDraft(set) { $0.toggle(idea: "i2") }
        coordinator.pick(set)
        await coordinator.waitForIdle()
        XCTAssertNotNil(coordinator.failure(for: "s1"))
        XCTAssertTrue(coordinator.draft(for: set).isPicked("i2"))
        XCTAssertEqual(coordinator.shown(set).phase, .ideas)
        coordinator.pick(set)
        await coordinator.waitForIdle()
        XCTAssertNil(coordinator.failure(for: "s1"))
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("pick") }, ["pick s1 [i2] []", "pick s1 [i2] []"])
    }

    func testAPickAnsweredElsewhereRefreshesInsteadOfFailing() async {
        let client = FakeSceneClient()
        client.pickFailures = [APIError.conflict]
        var refreshed = 0
        let coordinator = SceneSetCoordinator(client: client, threadID: UUID(), refresh: { refreshed += 1 }, retryDelay: .milliseconds(1))
        coordinator.changeDraft(ideas()) { $0.toggle(idea: "i1") }
        coordinator.pick(ideas())
        await coordinator.waitForIdle()
        XCTAssertNil(coordinator.failure(for: "s1"))
        XCTAssertEqual(refreshed, 1)
    }

    func testOnlyMakingScenesAreMadeOncePerRunAndOneAtATime() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        let making = sceneSet(phase: "making", [row("a", "making"), row("b", "idea"), row("c", "passed"), row("d", "failed", retryable: true),
                                                row("e", "ready"), row("f", "making", own: true)])
        coordinator.reconcile([making])
        coordinator.reconcile([making])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a", "make s1/f"])
        XCTAssertEqual(client.maxConcurrentMakes, 1, "a set's scenes are placed one at a time")
        coordinator.reconcile([making])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls.count, 2, "a stale making event after the make settled does not make it again")
    }

    func testAMakeStillInFlightIsAskedAgainUntilItSettles() async {
        let client = FakeSceneClient()
        client.makeAnswers["s1/a"] = [.making, .making, .ready]
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making")])])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a", "make s1/a", "make s1/a"])
    }

    func testARelaunchMidMakingRepeatsTheMakeForMakingScenesOnly() async {
        let client = FakeSceneClient()
        let relaunched = coordinator(client)
        relaunched.reconcile([sceneSet(phase: "making", [row("a", "ready"), row("b", "making")])])
        await relaunched.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/b"])
    }

    func testAnOfflineMakeKeepsTryingWithoutAFailure() async {
        let client = FakeSceneClient()
        client.makeOffline = 2
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making")])])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a", "make s1/a", "make s1/a"])
    }

    func testRetryMakesOnlyTheFailedRetryableSceneOnce() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        let done = sceneSet(phase: "done", [row("a", "ready"), row("b", "failed", retryable: true), row("c", "failed", retryable: false)])
        coordinator.reconcile([done])
        coordinator.retry(set: "s1", scene: "c")
        coordinator.retry(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        XCTAssertTrue(client.calls.isEmpty, "a row that may have been paid for, or a ready one, is never made again")
        coordinator.retry(set: "s1", scene: "b")
        coordinator.retry(set: "s1", scene: "b")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/b"])
    }

    func testUndoTakesOutOnlyAReadySceneOnceAndAFailureSaysSo() async {
        let client = FakeSceneClient()
        client.undoFailures = 1
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "done", [row("a", "ready"), row("b", "failed", retryable: true)])])
        coordinator.undo(set: "s1", scene: "b")
        coordinator.undo(set: "s1", scene: "a")
        coordinator.undo(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["undo s1/a"])
        XCTAssertTrue(coordinator.undoFailed(set: "s1", scene: "a"))
        coordinator.undo(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        XCTAssertFalse(coordinator.undoFailed(set: "s1", scene: "a"))
        XCTAssertEqual(client.calls, ["undo s1/a", "undo s1/a"])
    }

    func testUndoWaitsUntilNoSceneOfTheSetIsBeingMade() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        let making = sceneSet(phase: "making", [row("a", "ready"), row("b", "making")])
        XCTAssertFalse(coordinator.canUndo(making))
        coordinator.reconcile([making])
        coordinator.undo(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/b"], "an undo never races a make into the same draft")
    }

    func testRetryWaitsForAnUndoInFlight() async {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "done", [row("a", "ready"), row("b", "failed", retryable: true)])])
        coordinator.undo(set: "s1", scene: "a")
        coordinator.retry(set: "s1", scene: "b")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["undo s1/a"])
    }

    func testAMakeTheServerRefusesStopsAndSaysSo() async {
        let client = FakeSceneClient()
        client.makeFailures = [APIError.requestFailed(status: 426)]
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making")])])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a"], "a refusal is not repeated")
        XCTAssertEqual(coordinator.makeFailure(set: "s1", scene: "a"), "Update Kria to add scenes.")
    }
}

private final class FakeSceneClient: SceneSetClient, @unchecked Sendable {
    enum Answer { case making, ready, failed }
    private let lock = NSLock()
    private var recorded: [String] = []
    private var inFlight = 0
    private(set) var maxConcurrentMakes = 0
    var pickFailures: [APIError] = []
    var makeOffline = 0
    var makeFailures: [APIError] = []
    var undoFailures = 0
    var makeAnswers: [String: [Answer]] = [:]

    var calls: [String] { lock.withLock { recorded } }
    private func record(_ call: String) { lock.withLock { recorded.append(call) } }

    private func set(_ id: String, phase: SceneSet.Phase, scene: String? = nil, state: SceneSet.Scene.State = .ready) -> SceneSet {
        let rows = scene.map { [SceneSet.Scene(id: $0, title: "t", shows: "s", quote: "", quoteStart: nil, start: nil, length: nil, own: false,
                                               prompt: "p", state: state, retryable: state == .failed)] } ?? []
        return SceneSet(id: id, phase: phase, maxScenes: 4, skipped: nil, scenes: rows)
    }

    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet {
        record("pick \(setID) [\(body.picks.map(\.sceneID).joined(separator: ","))] [\(body.own.joined(separator: ","))]")
        if let failure = lock.withLock({ pickFailures.isEmpty ? nil : pickFailures.removeFirst() }) { throw failure }
        return set(setID, phase: body.picks.isEmpty && body.own.isEmpty ? .done : .making)
    }

    func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
        record("make \(setID)/\(sceneID)")
        lock.withLock { inFlight += 1; maxConcurrentMakes = max(maxConcurrentMakes, inFlight) }
        try? await Task.sleep(for: .milliseconds(5))
        if let failure = lock.withLock({ makeFailures.isEmpty ? nil : makeFailures.removeFirst() }) {
            lock.withLock { inFlight -= 1 }
            throw failure
        }
        let outcome: (offline: Bool, answer: Answer) = lock.withLock {
            inFlight -= 1
            if makeOffline > 0 { makeOffline -= 1; return (true, .ready) }
            var queue = makeAnswers["\(setID)/\(sceneID)"] ?? [.ready]
            let next = queue.isEmpty ? Answer.ready : queue.removeFirst()
            makeAnswers["\(setID)/\(sceneID)"] = queue
            return (false, next)
        }
        if outcome.offline { throw APIError.offline }
        let state: SceneSet.Scene.State = outcome.answer == .making ? .making : (outcome.answer == .ready ? .ready : .failed)
        return set(setID, phase: state == .making ? .making : .done, scene: sceneID, state: state)
    }

    func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
        record("undo \(setID)/\(sceneID)")
        if lock.withLock({ if undoFailures > 0 { undoFailures -= 1; return true } else { return false } }) { throw APIError.requestFailed(status: 502) }
        return set(setID, phase: .done, scene: sceneID, state: .undone)
    }

    func sceneWords(threadID: UUID, cardID: String) async throws -> SceneWords { throw APIError.unsupported }
    func changeScene(threadID: UUID, cardID: String, changeID: String, body: SceneChangeBody?) async throws -> SceneSet { throw APIError.unsupported }
    func undoSceneChange(threadID: UUID, cardID: String, changeID: String) async throws -> SceneSet { throw APIError.unsupported }
}
