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
/// - KRI-1812: the count under a prompt drifting between the chat's field and the largest-text sheet, which edit one
///   prompt: shown below 400, missing at 400, counting characters where the server counts code points, or reading past
///   500.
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

    func testThePromptCountShowsFrom400CodePointsAndReads500AtTheLimit() {
        XCTAssertNil(ScenePickDraft.promptCount(String(repeating: "a", count: 399)))
        XCTAssertEqual(ScenePickDraft.promptCount(String(repeating: "a", count: 400)), "400/500")
        XCTAssertEqual(ScenePickDraft.promptCount(String(repeating: "👍🏽", count: 200)), "400/500", "code points, as the server counts")
        XCTAssertEqual(ScenePickDraft.promptCount(ScenePickDraft.capped(String(repeating: "a", count: 520))), "500/500")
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

    // MARK: Made before the first video (KRI-1716, the 2026-12-04 report)
    //
    // Failure modes, written before the code:
    // - a scene made before the video answers `making` with `waits_for_video`, and asking about it again holds the set's
    //   next scene back (build 2188 asked about the first one for 24 minutes and the second was made too late);
    // - a waiting scene asked about forever after the approval expires or she types instead: no video may ever come;
    // - a waiting scene never asked again once a video exists, so one the server has not placed stays waiting;
    // - a make whose rounds run out never asked again: the server may be waiting out a lease longer than the rounds;
    // - a waiting scene drawn as being made (a spinner, "Making your scenes", not counted as ready) or holding Undo of
    //   the set's other scenes;
    // - a remade or fallback scene saying nothing, a passed or unchecked one saying something, an unknown value hiding
    //   the row, or a failed row saying how its frames were checked.

    func testAWaitingSceneIsNotAskedAgainAndTheSetsNextSceneStarts() async {
        let client = FakeSceneClient()
        client.makeAnswers["s1/a"] = [.making, .waiting]
        client.makeAnswers["s1/b"] = [.making, .waiting]
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making"), row("b", "making")])])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a", "make s1/a", "make s1/b", "make s1/b"])
    }

    func testAMakeWhoseRoundsRunOutIsAskedAgainLater() async throws {
        let client = FakeSceneClient()
        client.makeAnswers["s1/a"] = Array(repeating: .making, count: 60) + [.ready]
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making")])])
        for _ in 0..<500 where client.calls.count < 61 { try await Task.sleep(for: .milliseconds(10)) }
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls.count, 61, "the scene is asked again after its rounds run out, until it settles")
    }

    func testAMakeThatNeverSettlesStopsAfterItsResumes() async throws {
        let client = FakeSceneClient()
        client.makeAnswers["s1/a"] = [.makingForever]
        let coordinator = coordinator(client)
        coordinator.reconcile([sceneSet(phase: "making", [row("a", "making")])])
        var seen = -1
        for _ in 0..<200 where client.calls.count != seen {
            seen = client.calls.count
            try await Task.sleep(for: .milliseconds(300))
        }
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls.count, 60 * 4, "the first pass and three more, then nothing until the set changes")
    }

    private func waitingRow(_ id: String, frames: String? = nil) -> [String: Any] {
        var waiting = row(id, "making")
        waiting["waits_for_video"] = true
        waiting["frames"] = frames ?? NSNull()
        return waiting
    }

    func testAWaitingSceneReadsAsMadeAndHoldsNoOtherScenesUndo() throws {
        let waiting = sceneSet(phase: "making", [waitingRow("a"), row("b", "ready")])
        XCTAssertTrue(waiting.scenes[0].isWaitingForVideo)
        XCTAssertFalse(waiting.isMaking, "a scene that waits for the video is made")
        XCTAssertEqual(waiting.madeCount, 2)
        XCTAssertTrue(coordinator(FakeSceneClient()).canUndo(waiting), "nothing of the set writes the draft")
        let mixed = sceneSet(phase: "making", [waitingRow("a"), row("b", "making")])
        XCTAssertTrue(mixed.isMaking)
        XCTAssertEqual(mixed.madeCount, 1)
        XCTAssertFalse(sceneSet(phase: "making", [row("a", "making")]).scenes[0].isWaitingForVideo, "a row without the field is being made")
    }

    func testAWaitingSceneIsAskedOncePerRunAndOnceMoreWhenAVideoIsMade() async {
        let client = FakeSceneClient()
        client.makeAnswers["s1/a"] = [.waiting]
        let coordinator = coordinator(client)
        let waiting = sceneSet(phase: "making", [waitingRow("a")])
        coordinator.reconcile([waiting])
        await coordinator.waitForIdle()
        coordinator.reconcile([waiting])
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a"], "asked once, after the approval expires or she types it waits as it is")
        client.makeAnswers["s1/a"] = [.ready]
        coordinator.videoMade()
        await coordinator.waitForIdle()
        XCTAssertEqual(client.calls, ["make s1/a", "make s1/a"])
    }

    func testOnlyARemadeOrFallbackSceneSaysHowItsFramesWereChecked() throws {
        let set = sceneSet(phase: "making", [waitingRow("a", frames: "remade"), waitingRow("b", frames: "fallback"), waitingRow("c", frames: "pass"),
                                             waitingRow("d", frames: "unchecked"), waitingRow("e", frames: "sparkles")])
        XCTAssertEqual(set.scenes.count, 5, "an unknown value reads as none; the row still draws")
        let lines = set.scenes.map(SceneCardText.framesLine)
        XCTAssertNotNil(lines[0])
        XCTAssertNotNil(lines[1])
        XCTAssertNotEqual(lines[0], lines[1])
        XCTAssertEqual(Array(lines[2...]), [nil, nil, nil])
        var failed = row("f", "failed", retryable: true)
        failed["frames"] = "fallback"
        XCTAssertNil(SceneCardText.framesLine(sceneSet(phase: "done", [failed]).scenes[0]), "a failed scene does not play")
        var made = row("g", "ready")
        made["frames"] = "remade"
        XCTAssertNotNil(SceneCardText.framesLine(sceneSet(phase: "done", [made]).scenes[0]))
    }

    // MARK: Pictures inside scenes (KRI-1738)
    //
    // Failure modes, written before the code:
    // - an older server (no picture fields) or `max_pictures: 0` drawing a notice, or its pick sending `pictures: true`;
    // - a notice drawn without its price (a missing or negative `picture_price_usd`): her yes must name what it costs;
    // - `pictures: true` from a card that never drew the notice: a relaunched card (a fresh draft), a draft picked
    //   before the notice appeared, or a set whose offer changed since the notice was drawn;
    // - her yes lost when a failed pick is sent again (the server compares the repeat with the stored answer: a 409);
    // - the notice redrawn clearing a failed pick's message;
    // - "Not now" carrying `pictures`, or `pictures: false` written into a body (an old-shape pick no longer equal);
    // - a price with the wrong decimal mark (Turkish writes 0,04), or a notice that does not say "may";
    // - an unknown `pictures_note` hiding the row instead of reading as no note; a known note with no words;
    // - a row's picture fields drawn on a row that is not made, or while it shows a later version (a change does not
    //   update them).
    // The largest text size, Turkish and a right-to-left quote beside the notice are in SceneChatUITests.

    private func pictured(_ maxPictures: Int?, price: Double? = 0.04, agreed: Bool = false,
                          scenes: [[String: Any]]? = nil) -> [String: JSONValue] {
        var body: [String: Any] = ["v": 1, "set_id": "s1", "phase": "ideas", "origin": "server", "request": "", "max_scenes": 4,
                                   "skipped": NSNull(), "scenes": scenes ?? (1...3).map { row("i\($0)", "idea") }, "scene_ids": [String](),
                                   "pictures_agreed": agreed]
        if let maxPictures { body["max_pictures"] = maxPictures }
        if let price { body["picture_price_usd"] = price }
        return try! JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: body))
    }

    private func madeRow(_ id: String, pictures: Int? = nil, note: String? = nil) -> [String: Any] {
        var made = row(id, "ready")
        if let pictures { made["pictures_made"] = pictures }
        made["pictures_note"] = note ?? NSNull()
        return made
    }

    func testDecodesThePictureOfferAndEachMadeRowsPictures() throws {
        let set = try XCTUnwrap(SceneSet.parse(pictured(2, agreed: true, scenes: [
            madeRow("a", pictures: 1, note: "picture_failed"), madeRow("b"), madeRow("c", pictures: 2, note: "picture_sparkles"),
            madeRow("d", note: "picture_refused"), madeRow("e", note: "picture_budget"), madeRow("f", note: "pictures_off"),
        ])))
        XCTAssertEqual(set.pictures, SceneSet.PictureOffer(maxPictures: 2, priceUSD: 0.04))
        XCTAssertTrue(set.picturesAgreed)
        XCTAssertEqual(set.scenes.map(\.picturesMade), [1, 0, 2, 0, 0, 0])
        XCTAssertEqual(set.scenes.map(\.picturesNote), [.failed, nil, nil, .refused, .budget, .off])
        XCTAssertEqual(set.scenes.count, 6, "a note this build does not know reads as none; the row still draws")
    }

    func testNoNoticeIsOfferedWithoutPicturesOrAPrice() throws {
        XCTAssertNil(try XCTUnwrap(SceneSet.parse(payload())).pictures, "an older server sends no picture fields")
        XCTAssertNil(try XCTUnwrap(SceneSet.parse(pictured(0))).pictures, "0: show nothing")
        XCTAssertNil(try XCTUnwrap(SceneSet.parse(pictured(nil))).pictures)
        XCTAssertNil(try XCTUnwrap(SceneSet.parse(pictured(2, price: nil))).pictures, "a yes must name what it costs")
        XCTAssertNil(try XCTUnwrap(SceneSet.parse(pictured(2, price: -1))).pictures)
        XCTAssertFalse(try XCTUnwrap(SceneSet.parse(payload())).picturesAgreed)
    }

    func testThePickAgreesToPicturesOnlyAfterItsCardDrewTheNotice() throws {
        let set = try XCTUnwrap(SceneSet.parse(pictured(2)))
        let offer = try XCTUnwrap(set.pictures)
        var draft = ScenePickDraft(maxScenes: 4)
        draft.toggle(idea: "i1")
        XCTAssertFalse(draft.body(for: set).pictures, "picked before the notice was drawn")
        draft.showedPictures(offer)
        XCTAssertTrue(draft.body(for: set).pictures)

        var relaunched = ScenePickDraft(maxScenes: 4)
        relaunched.toggle(idea: "i1")
        XCTAssertFalse(relaunched.body(for: set).pictures, "a relaunched card that has not drawn the notice says no")

        let none = try XCTUnwrap(SceneSet.parse(pictured(0)))
        XCTAssertFalse(draft.body(for: none).pictures, "a set offering none stays none")
        let fewer = try XCTUnwrap(SceneSet.parse(pictured(1)))
        XCTAssertFalse(draft.body(for: fewer).pictures, "her yes covers the offer she was shown, not another")
        let dearer = try XCTUnwrap(SceneSet.parse(pictured(2, price: 0.08)))
        XCTAssertFalse(draft.body(for: dearer).pictures)
    }

    func testThePicturesKeyIsWrittenOnlyForAYes() throws {
        func json(_ body: ScenePickBody) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        }
        XCTAssertEqual(try json(ScenePickBody(picks: [.init(sceneID: "i1", prompt: nil)], own: [], pictures: true))["pictures"] as? Bool, true)
        XCTAssertNil(try json(ScenePickBody(picks: [.init(sceneID: "i1", prompt: nil)], own: []))["pictures"])
        XCTAssertNil(try json(ScenePickBody(picks: [], own: []))["pictures"], "Not now carries no pictures")
    }

    func testAFailedPickSentAgainKeepsHerYesAndRedrawingTheNoticeKeepsTheFailure() async throws {
        let client = FakeSceneClient()
        client.pickFailures = [APIError.offline]
        let coordinator = coordinator(client)
        let set = try XCTUnwrap(SceneSet.parse(pictured(2)))
        coordinator.changeDraft(set) { $0.toggle(idea: "i1") }
        coordinator.showedPictures(set)
        coordinator.pick(set)
        await coordinator.waitForIdle()
        XCTAssertNotNil(coordinator.failure(for: "s1"))
        coordinator.showedPictures(set)
        XCTAssertNotNil(coordinator.failure(for: "s1"), "the notice coming back into view keeps the message")
        coordinator.pick(set)
        await coordinator.waitForIdle()
        XCTAssertEqual(client.pickBodies.map(\.pictures), [true, true], "the repeat is the same answer")
    }

    func testAPickFromACardThatNeverDrewTheNoticeAndNotNowSendNoYes() async throws {
        let client = FakeSceneClient()
        let coordinator = coordinator(client)
        let set = try XCTUnwrap(SceneSet.parse(pictured(2)))
        coordinator.changeDraft(set) { $0.toggle(idea: "i1") }
        coordinator.pick(set)
        await coordinator.waitForIdle()
        let other = SceneSetCoordinator(client: client, threadID: UUID(), refresh: {}, retryDelay: .milliseconds(1))
        other.showedPictures(set)
        other.notNow(set)
        await other.waitForIdle()
        XCTAssertEqual(client.pickBodies.map(\.pictures), [false, false])
    }

    func testThePriceIsWrittenForTheLocaleAndTheNoticeSaysMay() {
        let english = SceneCardText.price(0.04, locale: Locale(identifier: "en_US"))
        let turkish = SceneCardText.price(0.04, locale: Locale(identifier: "tr_TR"))
        XCTAssertTrue(english.contains("0.04"), english)
        XCTAssertTrue(turkish.contains("0,04"), turkish)
        XCTAssertFalse(turkish.contains("0.04"), turkish)
        XCTAssertTrue(english.contains("$") && turkish.contains("$"), "the price is in dollars in every language")

        let two = SceneCardText.pictureNotice(.init(maxPictures: 2, priceUSD: 0.04), locale: Locale(identifier: "en_US"))
        XCTAssertTrue(two.contains("may") && two.contains("2") && two.contains("$0.04"), two)
        let one = SceneCardText.pictureNotice(.init(maxPictures: 1, priceUSD: 0.04), locale: Locale(identifier: "en_US"))
        XCTAssertTrue(one.contains("may") && one.contains("$0.04"), one)
        XCTAssertFalse(one.contains("pictures"), "one picture is singular: \(one)")
    }

    func testAMadeRowSaysItsPicturesInPlainWordsOnlyWhileItShowsTheFirstMake() throws {
        let set = try XCTUnwrap(SceneSet.parse(pictured(2, agreed: true, scenes: [
            madeRow("a", pictures: 2), madeRow("b", pictures: 1, note: "picture_failed"), madeRow("c"), madeRow("d", note: "picture_sparkles"),
        ])))
        XCTAssertEqual(SceneCardText.pictureLines(set.scenes[0]).count, 1)
        XCTAssertTrue(SceneCardText.pictureLines(set.scenes[0])[0].contains("2"))
        XCTAssertEqual(SceneCardText.pictureLines(set.scenes[1]).count, 2, "what was made and why one is missing")
        XCTAssertEqual(SceneCardText.pictureLines(set.scenes[2]), [], "a scene without pictures looks as it did")
        XCTAssertEqual(SceneCardText.pictureLines(set.scenes[3]), [], "an unknown note says nothing")

        let notes = SceneSet.Scene.PictureNote.allCases.map(SceneCardText.pictureNote)
        XCTAssertEqual(Set(notes).count, SceneSet.Scene.PictureNote.allCases.count, "each note has its own words")
        XCTAssertFalse(notes.contains(where: \.isEmpty))

        let failed = SceneSet.Scene(id: "x", title: "t", shows: "s", quote: "", quoteStart: nil, start: nil, length: nil, own: false,
                                    prompt: "p", state: .failed, retryable: true, picturesMade: 0, picturesNote: .failed)
        XCTAssertEqual(SceneCardText.pictureLines(failed), [], "a failed scene does not play, so it says nothing about pictures")
        var changed = set.scenes[1]
        changed.change = SceneChange(id: "c1", kind: .again, state: .ready, prompt: "", errorCode: nil)
        changed.undoChangeID = "c1"
        XCTAssertEqual(SceneCardText.pictureLines(changed), [], "the fields describe the first make, not a later version")
        changed.change = SceneChange(id: "c2", kind: .again, state: .failed, prompt: "", errorCode: nil)
        XCTAssertEqual(SceneCardText.pictureLines(changed), [], "a later failed change leaves the earlier new version shown")
        changed.change = SceneChange(id: "c2", kind: .again, state: .making, prompt: "", errorCode: nil)
        changed.undoChangeID = nil
        XCTAssertEqual(SceneCardText.pictureLines(changed), [], "nothing is said while a new version is made")
        changed.change = SceneChange(id: "c1", kind: .again, state: .undone, prompt: "", errorCode: nil)
        XCTAssertEqual(SceneCardText.pictureLines(changed).count, 2, "Undo of the change brings the first make back")
    }
}

private final class FakeSceneClient: SceneSetClient, @unchecked Sendable {
    enum Answer { case making, makingForever, waiting, ready, failed }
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

    /// Parsed from the server's shape, so the row carries `waits_for_video` exactly as the route writes it.
    private func waiting(_ id: String, scene: String) -> SceneSet {
        let body: [String: Any] = ["v": 1, "set_id": id, "phase": "making", "origin": "server", "request": "", "max_scenes": 4,
                                   "skipped": NSNull(), "scene_ids": [String](), "scenes": [[
                                       "id": scene, "title": "t", "shows": "s", "mode": "cover", "quote": "", "own": false, "prompt": "p",
                                       "state": "making", "retryable": false, "waits_for_video": true, "frames": "unchecked"]]]
        return SceneSet.parse(try! JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: body)))!
    }

    private var bodies: [ScenePickBody] = []
    var pickBodies: [ScenePickBody] { lock.withLock { bodies } }

    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet {
        record("pick \(setID) [\(body.picks.map(\.sceneID).joined(separator: ","))] [\(body.own.joined(separator: ","))]")
        lock.withLock { bodies.append(body) }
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
            // A scene that waits for the video keeps saying so, as the server does until a video exists.
            let next = queue.isEmpty ? Answer.ready : [[.waiting], [.makingForever]].contains(queue) ? queue[0] : queue.removeFirst()
            makeAnswers["\(setID)/\(sceneID)"] = queue
            return (false, next)
        }
        if outcome.offline { throw APIError.offline }
        if outcome.answer == .waiting { return waiting(setID, scene: sceneID) }
        let state: SceneSet.Scene.State = [.making, .makingForever].contains(outcome.answer) ? .making : (outcome.answer == .ready ? .ready : .failed)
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
