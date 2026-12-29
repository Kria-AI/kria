import XCTest
@testable import Kria

/// KRI-1822: the app's side of the clip routes (docs/pipelines/generated-scenes.md, "On the iPhone"). Each test names its
/// rows of the failure list there. The answers are the server's own, recorded from `tests/services/test_cutaways_postgres.py`.
@MainActor final class CutawayTests: XCTestCase {
    private static let id = "97c7e6d8-4959-539a-af9f-a603ca9e7cce"
    private static let first = "14102600-57b5-4e9c-b4cf-3202798b65b7", second = "3bb1ac30-b575-4d44-8975-4519ba816257"
    private static let digest = String(repeating: "a", count: 64), fresh = String(repeating: "b", count: 64)

    private static func take(_ id: String, _ state: String, code: String? = nil, message: String? = nil, canChoose: Bool? = nil) -> [String: Any] {
        ["take_id": id, "state": state, "can_choose": canChoose ?? (state == "ready"), "asset_id": state == "ready" ? "asset-\(id)" as Any : NSNull(),
         "code": code as Any? ?? NSNull(), "message": message as Any? ?? NSNull(), "created_at": "2026-12-19T10:44:54.157820Z"]
    }

    private static func cutaway(pending: Bool = false, active: String? = nil, undo: String? = nil, review: Bool = false, _ takes: [[String: Any]]) -> Cutaway {
        let shown = active != nil
        let body: [String: Any] = ["cutaway": true, "cutaway_id": id, "quote": "I scored 12 goals", "pending": pending, "needs_review": review,
                                   "active_take_id": active as Any? ?? NSNull(), "card_id": shown ? "card-1" as Any : NSNull(),
                                   "start_s": shown ? 8.8 as Any : NSNull(), "end_s": shown ? 10.8 as Any : NSNull(),
                                   "undo_change_id": undo as Any? ?? NSNull(), "takes": takes]
        return try! JSONDecoder().decode(Cutaway.self, from: JSONSerialization.data(withJSONObject: body))
    }

    private static func quote(_ digest: String = digest, start: Double = 8.8) -> CutawayQuote {
        let body: [String: Any] = ["cutaway_id": id, "quote": "I scored 12 goals", "said_at_s": 9.8, "digest": digest, "start_s": start, "length_s": 2.0]
        return try! JSONDecoder().decode(CutawayQuote.self, from: JSONSerialization.data(withJSONObject: body))
    }

    private static let making = cutaway(pending: true, [take(first, "making")])
    private static let placed = cutaway(active: first, undo: "change-1", [take(first, "ready")])
    private static let offer = CutawayOffer(itemID: "item", offerID: "", cutawayID: id, quote: "I scored 12 goals", saidAt: 9.8, sequence: 4)

    private func rig(_ client: FakeCutawayClient, consent: GeneratedMediaConsentAnswer = .granted) -> CutawayCoordinator {
        let coordinator = CutawayCoordinator(retryDelay: .milliseconds(1))
        coordinator.configure(client: client, itemID: "item", consent: { consent }, draftChanged: { client.record("draft") })
        return coordinator
    }

    // MARK: What the app reads

    func testD7AnUnknownStateIsListedAndDoesNotSpin() {
        let later = Self.cutaway([Self.take(Self.first, "paused", code: "later", message: "Kria paused this version.")])
        XCTAssertEqual(later.takes.first?.state, .unrecognized)
        XCTAssertEqual(later.takes.first?.message, "Kria paused this version.")
        XCTAssertFalse(later.isMaking)
        XCTAssertTrue(later.canMakeAnother)
    }

    func testD19OnlyAWholeFirstVersionOfferOfThisEditIsDrawnAndOnlyOnce() throws {
        func event(_ sequence: Int, _ change: (inout [String: Any]) -> Void = { _ in }) throws -> ThreadEvent {
            var payload: [String: Any] = ["v": 1, "item_id": "ITEM", "cutaway_id": Self.id, "quote": "I scored 12 goals", "said_at_s": 9.8]
            change(&payload)
            let body: [String: Any] = ["id": "event-\(sequence)", "sequence": sequence, "revision": sequence, "role": "assistant",
                                       "event_type": "cutaway_offer", "content": NSNull(), "payload": payload, "created_at": "2026-12-19T10:44:54Z"]
            let decoder = JSONDecoder()
            decoder.dateDecodingStrategy = .iso8601
            return try decoder.decode(ThreadEvent.self, from: JSONSerialization.data(withJSONObject: body))
        }
        let offers = CutawayOffer.offers(in: [try event(4), try event(9)], itemID: "item")
        XCTAssertEqual(offers.map(\.sequence), [4], "a repeated offer keeps its first place")
        XCTAssertEqual(offers.first?.saidAt, 9.8)
        let again = CutawayOffer.offers(
            in: [
                try event(4) { $0["offer_id"] = "offer-1" },
                try event(9) { $0["offer_id"] = "offer-2" },
            ],
            itemID: "item"
        )
        XCTAssertEqual(again.map(\.sequence), [4, 9], "asking again draws a new card")
        for broken: (inout [String: Any]) -> Void in [
            { $0["v"] = 2 }, { $0["quote"] = " " }, { $0["cutaway_id"] = nil }, { $0["said_at_s"] = nil }, { $0["item_id"] = "another" },
        ] {
            XCTAssertTrue(CutawayOffer.offers(in: [try event(4, broken)], itemID: "item").isEmpty)
        }
        XCTAssertTrue(CutawayOffer.offers(in: [try event(4)], itemID: nil).isEmpty)
    }

    func testD8EveryRefusalShowsTheServersSentence() async {
        defer { NativeEditorURLProtocol.handler = nil }
        let cases: [(Int, String)] = [(403, "generated_media_consent_required"), (404, "not_found"), (409, "no_room"), (409, "a_future_code")]
        for (status, code) in cases {
            NativeEditorURLProtocol.handler = { request in
                XCTAssertEqual(request.url?.path, "/plan-items/item/cutaways/quote")
                return (status, try JSONSerialization.data(withJSONObject: ["detail": ["code": code, "message": "The server says \(code)."]]))
            }
            do {
                _ = try await NativeEditorTestSupport.api().quoteCutaway(itemID: "item", .words("I scored 12 goals", saidAt: 9.8))
                XCTFail("\(code) is a refusal")
            } catch {
                XCTAssertEqual(CutawayProblem(error), .refused(code: code, message: "The server says \(code)."))
            }
        }
        XCTAssertEqual(CutawayProblem(APIError.conflict(detail: ConflictDetail("That project was being updated at the same time. Try again."))), .unreachable,
                       "`concurrent_update` has no object detail, and is safe to send again")
        XCTAssertEqual(CutawayProblem(APIError.offline), .unreachable)
        XCTAssertEqual(CutawayProblem(APIError.requestFailed(status: 502)), .unreachable)
        XCTAssertEqual(CutawayProblem(APIError.nativeUpdateRequired), .updateRequired)
        XCTAssertEqual(CutawayProblem(APIError.requestFailed(status: 422)), .failed)
    }

    // MARK: Make clip

    func testD1TwoTapsSendOneApproval() async {
        let client = FakeCutawayClient(quotes: [Self.quote()], makes: [.success(Self.making)], polls: [Self.making, Self.placed])
        let clips = rig(client)
        clips.offer(Self.offer)
        await clips.waitForIdle()
        XCTAssertEqual(clips.quote(Self.id)?.start, 8.8)
        clips.make(Self.id)
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["quote words 9.8", "make \(Self.digest)", "poll", "poll", "draft"])
        XCTAssertEqual(clips.cutaway(Self.id), Self.placed)
        XCTAssertNil(clips.step(Self.id))
    }

    func testD2D9ALostAnswerSendsTheSameDigestAgain() async {
        let client = FakeCutawayClient(quotes: [Self.quote()], makes: [.failure(APIError.offline), .failure(APIError.requestFailed(status: 502)), .success(Self.placed)])
        let clips = rig(client)
        clips.offer(Self.offer)
        await clips.waitForIdle()
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("make") }, Array(repeating: "make \(Self.digest)", count: 3))
        XCTAssertNil(clips.problem(Self.id))
    }

    func testD9WithNoConnectionTheButtonComesBackWithTheSameQuote() async {
        let client = FakeCutawayClient(quotes: [Self.quote()], makes: Array(repeating: .failure(APIError.offline), count: 3) + [.success(Self.placed)])
        let clips = rig(client)
        clips.offer(Self.offer)
        await clips.waitForIdle()
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(clips.problem(Self.id), CutawayProblem.unreachable.message)
        XCTAssertEqual(clips.quote(Self.id)?.digest, Self.digest, "a new digest could buy a second version")
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(Set(client.calls.filter { $0.hasPrefix("make") }), ["make \(Self.digest)"])
        XCTAssertNil(clips.problem(Self.id))
    }

    func testD3AStaleQuoteAsksAgainAndSendsNothingByItself() async {
        let stale = APIError.conflict(detail: ConflictDetail("The edit has changed.", code: "quote_changed"))
        let client = FakeCutawayClient(quotes: [Self.quote(), Self.quote(Self.fresh, start: 7.8)], makes: [.failure(stale), .success(Self.placed)])
        let clips = rig(client)
        clips.offer(Self.offer)
        await clips.waitForIdle()
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("make") }.count, 1)
        XCTAssertEqual(clips.problem(Self.id), "The edit has changed.")
        XCTAssertEqual(clips.quote(Self.id)?.start, 7.8)
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("make") }.last, "make \(Self.fresh)")
    }

    func testD4D5WithoutConsentNothingIsSentAndOnlyAFailureIsSaid() async {
        for (answer, says) in [(GeneratedMediaConsentAnswer.declined, false), (.unavailable, true)] {
            let client = FakeCutawayClient(quotes: [Self.quote()])
            let clips = rig(client, consent: answer)
            clips.offer(Self.offer)
            await clips.waitForIdle()
            clips.make(Self.id)
            await clips.waitForIdle()
            XCTAssertEqual(client.calls, ["quote words 9.8"])
            XCTAssertNotNil(clips.quote(Self.id))
            XCTAssertNil(clips.step(Self.id))
            XCTAssertEqual(clips.problem(Self.id) != nil, says)
        }
    }

    func testARefusedQuoteSaysWhyAndATapAsksAgain() async {
        let full = APIError.conflict(detail: ConflictDetail("Another card is too close.", code: "no_room"))
        let client = FakeCutawayClient(quoteFailures: [full], quotes: [Self.quote()])
        let clips = rig(client)
        clips.offer(Self.offer)
        await clips.waitForIdle()
        XCTAssertEqual(clips.problem(Self.id), "Another card is too close.")
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["quote words 9.8", "quote words 9.8"], "she has not seen this place yet, so the tap approves nothing")
        XCTAssertNotNil(clips.quote(Self.id))
    }

    // MARK: Being made

    func testD6D10ARelaunchFindsTheClipAndKeepsAskingThroughABadConnection() async {
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.making, Self.placed], pollFailures: 5)
        let clips = rig(client)
        await clips.load()
        XCTAssertTrue(clips.isLoaded)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list"] + Array(repeating: "poll", count: 7) + ["draft"])
        XCTAssertEqual(clips.cutaway(card: "card-1"), Self.placed)
        XCTAssertTrue(clips.isClip(asset: "asset-\(Self.first)"))
    }

    func testD21ARefusedCheckEndsTheSpinnerAndCheckingAgainBuysNothing() async {
        let refused = APIError.conflict(detail: ConflictDetail("This clip can’t be read now.", code: "not_now"))
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.placed], pollFailures: 1, pollError: refused)
        let clips = rig(client)
        await clips.load()
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list", "poll"])
        XCTAssertTrue(clips.isUnchecked(Self.id), "the server still said it was being made")
        XCTAssertEqual(clips.problem(Self.id), "This clip can’t be read now.")
        clips.checkAgain(Self.id)
        clips.checkAgain(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.dropFirst(2), ["list", "poll", "draft"])
        XCTAssertFalse(clips.isUnchecked(Self.id))
        XCTAssertNil(clips.problem(Self.id))
        XCTAssertEqual(clips.cutaway(Self.id), Self.placed)
    }

    func testD21AnAnswerThatCannotBeReadEndsTheSpinnerToo() async {
        let unreadable = DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: ""))
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.placed], pollFailures: 1, pollError: unreadable)
        let clips = rig(client)
        await clips.load()
        await clips.waitForIdle()
        XCTAssertTrue(clips.isUnchecked(Self.id))
    }

    func testD10WithNoConnectionTheChecksEnd() async {
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.placed], pollFailures: 1000)
        let clips = rig(client)
        await clips.load()
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0 == "poll" }.count, 20)
        XCTAssertTrue(clips.isUnchecked(Self.id))
    }

    func testD22TheChecksEndWithTheLastScreenAndGoOnWhenOneComesBack() async {
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.making])
        let clips = rig(client)
        await clips.load()
        let chat = Task { await clips.watch() }, editor = Task { await clips.watch() }
        await polls(client, past: 2)
        chat.cancel()
        await chat.value
        await polls(client, past: client.calls.count + 2)
        editor.cancel()
        await editor.value
        let closed = client.calls.count
        await clips.load()
        try? await Task.sleep(for: .milliseconds(60))
        XCTAssertLessThanOrEqual(client.calls.count, closed + 2, "the list, and a check that was already sent")
        let again = Task { await clips.watch() }
        await polls(client, past: client.calls.count + 2)
        again.cancel()
        await again.value
    }

    func testD22AScreenThatGoesAwayLetsItsClipsGo() async {
        let client = FakeCutawayClient(lists: [[Self.making]], polls: [Self.making])
        weak var gone: CutawayCoordinator?
        do {
            let clips = rig(client)
            gone = clips
            await clips.load()
            let screen = Task { [weak clips] in await clips?.watch() }
            await polls(client, past: 2)
            screen.cancel()
            await screen.value
        }
        for _ in 0..<100 where gone != nil { try? await Task.sleep(for: .milliseconds(5)) }
        XCTAssertNil(gone)
    }

    private func polls(_ client: FakeCutawayClient, past count: Int) async {
        for _ in 0..<1000 where client.calls.count <= count { try? await Task.sleep(for: .milliseconds(2)) }
        XCTAssertGreaterThan(client.calls.count, count, "the checks go on")
    }

    func testAnOfferWhoseClipExistsAsksForNoQuote() async {
        let client = FakeCutawayClient(lists: [[Self.placed]])
        let clips = rig(client)
        await clips.load()
        clips.offer(Self.offer)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list"])
    }

    // MARK: Versions

    func testD15AnotherVersionIsOneTapOneQuoteAndOneApproval() async {
        let two = Self.cutaway(active: Self.second, undo: "change-2", [Self.take(Self.first, "ready"), Self.take(Self.second, "ready")])
        let busy = Self.cutaway(pending: true, active: Self.first, undo: "change-1", [Self.take(Self.first, "ready"), Self.take(Self.second, "making")])
        let client = FakeCutawayClient(lists: [[Self.placed]], quotes: [Self.quote(Self.fresh)], makes: [.success(busy)], polls: [two])
        let clips = rig(client)
        await clips.load()
        clips.another(Self.id)
        clips.another(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list", "quote \(Self.id)", "another \(Self.fresh)", "poll", "draft"])
        XCTAssertFalse(busy.canMakeAnother)
        XCTAssertEqual(clips.cutaway(Self.id)?.activeTakeID, Self.second)
    }

    func testD13TheEditIsSettledBeforeAMoveAndAFailedSaveSendsNothing() async {
        let client = FakeCutawayClient(lists: [[Self.placed]], moves: [.success(Self.placed), .success(Self.cutaway([Self.take(Self.first, "ready")]))])
        let clips = rig(client)
        await clips.load()
        clips.choose(Self.id, take: Self.first) { client.record("save"); return false }
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list", "save"])
        XCTAssertNotNil(clips.problem(Self.id))
        clips.choose(Self.id, take: Self.first) { client.record("save"); return true }
        await clips.waitForIdle()
        clips.undo(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.dropFirst(2), ["save", "choose \(Self.first)", "draft", "undo change-1", "draft"])
        XCTAssertNil(clips.cutaway(card: "card-1"), "the undo took the clip out")
    }

    func testARefusedMoveSaysWhyAndReadsTheListAgain() async {
        let old = APIError.conflict(detail: ConflictDetail("The clip has changed since then.", code: "change_not_current"))
        let moved = Self.cutaway(active: Self.first, undo: "change-9", [Self.take(Self.first, "ready")])
        let client = FakeCutawayClient(lists: [[Self.placed], [moved]], moves: [.failure(old)])
        let clips = rig(client)
        await clips.load()
        clips.undo(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(clips.problem(Self.id), "The clip has changed since then.")
        XCTAssertEqual(clips.cutaway(Self.id)?.undoChangeID, "change-9")
    }

    /// KRI-1888 (failure list C58): where the editor shows the version a move takes off the card rides on the move, read
    /// after the edit was settled, so the server keeps a trim the phone never saved. Without an editor, nothing rides.
    func testD25AMoveSaysWhereTheEditorShowsTheVersionItLeaves() async {
        let second = Self.cutaway(active: Self.second, undo: "change-2", [Self.take(Self.first, "ready"), Self.take(Self.second, "ready")])
        let client = FakeCutawayClient(lists: [[Self.placed]], moves: [.success(second)])
        let clips = rig(client)
        await clips.load()
        var trim = 0.2
        clips.shownVersion = { CutawayLeaving(takeID: $0.activeTakeID ?? "none", trimS: trim) }
        clips.choose(Self.id, take: Self.second) { trim = 0.4; return true }
        await clips.waitForIdle()
        clips.undo(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list", "choose \(Self.second) left \(Self.first)@0.4", "draft", "undo change-2 left \(Self.second)@0.4", "draft"])
    }

    func testD25AVersionPlacedByItselfSaysWhereTheEditorShowsTheOneItReplaces() async {
        let making = Self.cutaway(pending: true, active: Self.first, undo: "change-1", [Self.take(Self.first, "ready"), Self.take(Self.second, "making")])
        let replaced = Self.cutaway(active: Self.second, undo: "change-2", [Self.take(Self.first, "ready"), Self.take(Self.second, "ready")])
        let client = FakeCutawayClient(lists: [[making]], polls: [replaced])
        let clips = rig(client)
        clips.shownVersion = { CutawayLeaving(takeID: $0.activeTakeID ?? "none", trimS: 0.3) }
        await clips.load()
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["list", "poll left \(Self.first)@0.3", "draft"])
    }

    /// What leaves the phone: the two fields the server reads (`MoveBody`), or an empty body as before.
    func testD25TheMovesSendTheVersionTheyLeaveAsTheServerReadsIt() async throws {
        let bodies = CutawaySentBodies()
        let answer = try JSONSerialization.data(withJSONObject: ["cutaway": true, "cutaway_id": Self.id, "quote": "I scored 12 goals",
            "pending": false, "needs_review": false, "active_take_id": Self.first, "card_id": "card-1", "start_s": 8.8, "end_s": 10.8,
            "undo_change_id": "change-1", "takes": [Self.take(Self.first, "ready")]] as [String: Any])
        NativeEditorURLProtocol.handler = { request in Self.answer(request, with: answer, recordingInto: bodies) }
        defer { NativeEditorURLProtocol.handler = nil }
        let api = NativeEditorTestSupport.api()
        let leaving = CutawayLeaving(takeID: Self.first, trimS: 0.4)
        _ = try await api.chooseCutawayTake(itemID: "item", cutawayID: Self.id, takeID: Self.second, leaving: leaving)
        _ = try await api.undoCutawayChange(itemID: "item", cutawayID: Self.id, changeID: "change-1", leaving: leaving)
        _ = try await api.pollCutaway(itemID: "item", cutawayID: Self.id, leaving: leaving)
        _ = try await api.chooseCutawayTake(itemID: "item", cutawayID: Self.id, takeID: Self.second, leaving: nil)
        let left = "left_take_id=\(Self.first) left_trim_s=0.4"
        XCTAssertEqual(bodies.all, [left, left, left, ""])
    }

    nonisolated private static func answer(_ request: URLRequest, with answer: Data, recordingInto bodies: CutawaySentBodies) -> (Int, Data) {
        let sent = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(request))) as? [String: Any]
        bodies.append(sent.map { fields in fields.keys.sorted().map { "\($0)=\(fields[$0] ?? "")" }.joined(separator: " ") } ?? "unreadable")
        return (200, answer)
    }

    func testAnotherEditForgetsThisOne() async {
        let client = FakeCutawayClient(lists: [[Self.placed], []])
        let clips = rig(client)
        await clips.load()
        clips.configure(client: client, itemID: "another", consent: { .granted }, draftChanged: {})
        XCTAssertNil(clips.cutaway(Self.id))
        XCTAssertFalse(clips.isLoaded)
    }

    // MARK: KRI-1889 what the editor says about a clip

    /// A clip whose list could not be read was called a scene at its last frame ("End of the scene"). While the list is
    /// unread the editor names neither; once read, a card it does not name is a scene.
    func testAnUnreadListNamesNeitherAClipNorASceneAtAnEdge() async {
        let end = NativeSceneTrim(start: 1, end: 2, sourceStart: 0, limit: .sceneEnd)
        XCTAssertEqual(end.hint(clip: true), "End of the clip")
        XCTAssertEqual(end.hint(clip: false), "End of the scene")
        XCTAssertNil(end.hint(clip: nil), "unknown: no end-of-item words")
        XCTAssertNil(NativeSceneTrim(start: 1, end: 2, sourceStart: 0, limit: .sceneStart).hint(clip: nil))
        XCTAssertEqual(NativeSceneTrim(start: 1, end: 2, sourceStart: 0, limit: .card).hint(clip: nil), "Another visual is here",
                       "another visual is no guess about this one")

        let unread = rig(FakeCutawayClient(lists: []))
        await unread.load()
        XCTAssertTrue(unread.isSettled)
        XCTAssertNil(unread.isClip(card: "card-1"), "the list could not be read")
        let read = rig(FakeCutawayClient(lists: [[Self.placed]]))
        XCTAssertNil(read.isClip(card: "card-1"), "the list is on its way")
        await read.load()
        XCTAssertEqual(read.isClip(card: "card-1"), true)
        XCTAssertEqual(read.isClip(card: "card-2"), false, "a card the list does not name is no clip")
        XCTAssertEqual(CutawayCoordinator().isClip(card: "card-1"), false, "an edit without clips")
    }

    /// VoiceOver said "Clip added" for a clip that was already there: at a change of version, and when a read of the list
    /// first named it. Only a clip that showed no version and now shows one was added.
    func testClipAddedIsSaidOnlyWhenAClipFirstShowsAVersion() {
        XCTAssertTrue(CutawayRow.announcesAdded(from: false, to: true), "made, or taken out and used again")
        XCTAssertFalse(CutawayRow.announcesAdded(from: true, to: true), "another version")
        XCTAssertFalse(CutawayRow.announcesAdded(from: nil, to: true), "a read of the list named a clip that was there")
        XCTAssertFalse(CutawayRow.announcesAdded(from: true, to: false), "taken out")
        XCTAssertFalse(CutawayRow.announcesAdded(from: nil, to: false))
    }

    // MARK: Joke clips (KRI-1826; rows P1 to P8 of the failure list)

    private static let ideaID = "2f0b7a52-6c0e-4c53-9d0b-0f3c1b9a7e11"
    private static let jokeOffer = CutawayOffer(itemID: "item", offerID: ideaID, cutawayID: id, quote: "I scored 12 goals", saidAt: 9.8,
                                                sequence: 4, ideaID: ideaID)

    private static func idea(_ status: String, object: String = "Grass brain", ideaID: String = ideaID, clip: String = id) -> JokeIdea {
        let body: [String: Any] = ["idea_id": ideaID, "cutaway_id": clip, "quote": "I scored 12 goals", "said_at_s": 9.8, "object": object, "action": "wobbles on a football", "status": status]
        return try! JSONDecoder().decode(JokeIdea.self, from: JSONSerialization.data(withJSONObject: body))
    }

    private static func joke(active: Bool = true, reason: String? = nil, cue: String? = nil) -> Cutaway {
        let body: [String: Any] = [
            "cutaway_id": id, "quote": "I scored 12 goals", "pending": false, "needs_review": false,
            "active_take_id": active ? first as Any : NSNull(), "card_id": active ? "card-1" as Any : NSNull(),
            "start_s": active ? 8.8 as Any : NSNull(), "end_s": active ? 10.8 as Any : NSNull(), "undo_change_id": NSNull(),
            "takes": [take(first, "ready")],
            "punchline": ["idea_id": ideaID, "object": "Grass brain", "action": "wobbles on a football", "shows": active ? "clip" : "speaker",
                          "reason": reason as Any? ?? NSNull(), "cue_id": cue == nil ? NSNull() : "cue-1" as Any,
                          "cue_sound_effect_id": cue as Any? ?? NSNull()] as [String: Any],
        ]
        return try! JSONDecoder().decode(Cutaway.self, from: JSONSerialization.data(withJSONObject: body))
    }

    func testP1P2AnIdeaHasNoPriceUntilOneYesAndItsClipIsMadeFromTheIdea() async {
        let client = FakeCutawayClient(quotes: [Self.quote()], makes: [.success(Self.joke())], ideas: [[Self.idea("proposed")]],
                                       ideaAnswers: [.success(Self.idea("approved"))])
        let clips = rig(client)
        clips.offer(Self.jokeOffer)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["ideas"], "no price is asked for an idea she has not approved")
        XCTAssertNil(clips.problem(Self.id))
        clips.answer(Self.id, .approve)
        clips.answer(Self.id, .approve)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["ideas", "approve", "quote idea \(Self.ideaID)"])
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertEqual(Array(client.calls.dropFirst(3)).first, "make idea \(Self.ideaID) \(Self.digest)")
        XCTAssertEqual(clips.cutaway(Self.id), Self.joke())
    }

    func testP3HerOwnWordsDropThePriceUntilSheSaysYesAgain() async {
        let client = FakeCutawayClient(quotes: [Self.quote()], ideas: [[Self.idea("approved")]],
                                       ideaAnswers: [.success(Self.idea("proposed", object: "Cloud brain"))])
        let clips = rig(client)
        clips.offer(Self.jokeOffer)
        await clips.waitForIdle()
        XCTAssertNotNil(clips.quote(Self.id), "P5: a relaunch asks for no second yes")
        clips.answer(Self.id, .words(object: "Cloud brain", action: "wobbles on a football"))
        await clips.waitForIdle()
        XCTAssertNil(clips.quote(Self.id))
        XCTAssertEqual(clips.joke(Self.id)?.object, "Cloud brain")
        clips.make(Self.id)
        await clips.waitForIdle()
        XCTAssertFalse(client.calls.contains { $0.hasPrefix("make") })
    }

    func testP4AnIdeaThatIsGoneSaysSoAndSpinsNoMore() async {
        let clips = rig(FakeCutawayClient(ideas: [[]]))
        clips.offer(Self.jokeOffer)
        await clips.waitForIdle()
        XCTAssertNotNil(clips.problem(Self.id))
        XCTAssertNil(clips.step(Self.id))
    }

    func testP6TheCueSoundChangesNoVersion() async {
        let client = FakeCutawayClient(lists: [[Self.joke()]], moves: [.success(Self.joke(cue: "fx-pop")), .success(Self.joke())])
        let clips = rig(client)
        await clips.load()
        clips.setCue(Self.id, sound: "fx-pop")
        await clips.waitForIdle()
        XCTAssertEqual(clips.cutaway(Self.id)?.joke?.cueSoundID, "fx-pop")
        XCTAssertEqual(clips.cutaway(Self.id)?.takes, Self.joke().takes)
        clips.setCue(Self.id, sound: nil)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("cue") }, ["cue fx-pop", "cue none"])
        XCTAssertNil(clips.cutaway(Self.id)?.joke?.cueID)
        clips.setCue(Self.id, sound: "fx-pop", settle: { false })
        await clips.waitForIdle()
        XCTAssertEqual(client.calls.filter { $0.hasPrefix("cue") }.count, 2, "an edit that could not be saved is not written over")
    }

    func testP7TheReasonIsSaidOnlyWhileTheSpeakerShows() {
        for reason in ["idea_rejected", "words_changed", "too_short", "place_taken", "a_future_code"] {
            XCTAssertNotNil(Self.joke(active: false, reason: reason).speakerReason, reason)
        }
        XCTAssertNil(Self.joke(reason: "too_short").speakerReason)
        XCTAssertNil(Self.placed.speakerReason)
        XCTAssertNil(Self.placed.joke, "P8: an ordinary clip is no joke")
    }

    func testP8OnlyAWholeIdeaEventIsDrawn() throws {
        func event(_ change: (inout [String: Any]) -> Void = { _ in }) throws -> ThreadEvent {
            var payload: [String: Any] = ["v": 1, "item_id": "item", "idea_id": Self.ideaID, "cutaway_id": Self.id,
                                          "quote": "I scored 12 goals", "said_at_s": 9.8]
            change(&payload)
            let body: [String: Any] = ["id": "event-4", "sequence": 4, "revision": 4, "role": "assistant", "event_type": "cutaway_idea",
                                       "content": NSNull(), "payload": payload, "created_at": "2026-12-19T10:44:54Z"]
            let decoder = JSONDecoder()
            decoder.dateDecodingStrategy = .iso8601
            return try decoder.decode(ThreadEvent.self, from: JSONSerialization.data(withJSONObject: body))
        }
        XCTAssertEqual(CutawayOffer.offers(in: [try event()], itemID: "item"), [Self.jokeOffer])
        XCTAssertTrue(CutawayOffer.offers(in: [try event { $0["idea_id"] = nil }], itemID: "item").isEmpty)
    }

    // MARK: The "Joke clips" page (rows P11 to P17)

    private static let words = JokeRequest(quote: "I scored 12 goals")
    private static let secondIdea = idea("proposed", object: "Tiny goalkeeper", ideaID: "idea-2", clip: "clip-2")

    func testP11NoIdeasAreKnownUntilTheServerListsThem() async {
        let old = rig(FakeCutawayClient())
        await old.loadJokes()
        XCTAssertNil(old.jokeIdeas, "a server without the route")
        let clips = rig(FakeCutawayClient(ideas: [[]]))
        XCTAssertNil(clips.jokeIdeas)
        await clips.loadJokes()
        XCTAssertEqual(clips.jokeIdeas, [])
    }

    func testP12TwoTapsAskOnceAndTheIdeaIsOnTopOfTheList() async {
        let client = FakeCutawayClient(ideas: [[Self.idea("approved")]], asks: [.success(Self.secondIdea)])
        let clips = rig(client)
        await clips.loadJokes()
        var added = 0
        clips.askForJoke(Self.words, added: { added += 1 })
        clips.askForJoke(Self.words, added: { added += 1 })
        XCTAssertEqual(clips.step(CutawayCoordinator.jokeForm), .asking)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["ideas", "ask I scored 12 goals"])
        XCTAssertEqual(added, 1)
        XCTAssertEqual(clips.jokeIdeas?.map(\.id), ["idea-2", Self.ideaID])
        XCTAssertEqual(clips.offer(for: Self.idea("approved")).ideaID, Self.ideaID)
    }

    func testP12ALostAnswerToHerOwnIdeaIsLookedUpAndNeverSentAgain() async {
        let own = JokeRequest(quote: "I scored 12 goals", own: .init(object: "Tiny goalkeeper", action: "wobbles on a football"))
        let kept = FakeCutawayClient(ideas: [[Self.idea("approved")], [Self.idea("approved"), Self.secondIdea]], asks: [.failure(APIError.offline)])
        let clips = rig(kept)
        await clips.loadJokes()
        var added = 0
        clips.askForJoke(own, added: { added += 1 })
        await clips.waitForIdle()
        XCTAssertEqual(kept.calls, ["ideas", "ask I scored 12 goals: Tiny goalkeeper, wobbles on a football", "ideas"])
        XCTAssertEqual(added, 1)
        XCTAssertNil(clips.problem(CutawayCoordinator.jokeForm))

        let lost = FakeCutawayClient(ideas: [[Self.idea("approved")]], asks: [.failure(APIError.offline)])
        let without = rig(lost)
        await without.loadJokes()
        without.askForJoke(own, added: { added += 1 })
        await without.waitForIdle()
        XCTAssertEqual(added, 1, "the form keeps her words")
        XCTAssertNotNil(without.problem(CutawayCoordinator.jokeForm))
    }

    func testP13WordsWithAnOpenIdeaGetAnotherOneBesideIt() async {
        let client = FakeCutawayClient(ideas: [[Self.idea("approved")]], asks: [.success(Self.idea("approved")), .success(Self.secondIdea)])
        let clips = rig(client)
        await clips.loadJokes()
        clips.askForJoke(Self.words)
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["ideas", "ask I scored 12 goals", "ask I scored 12 goals another"])
        XCTAssertEqual(clips.jokeIdeas?.map(\.id), ["idea-2", Self.ideaID])
        XCTAssertEqual(clips.joke(Self.id)?.status, .approved)
    }

    func testP14P15ARefusalSaysWhyAndAnEditThatCannotBeSavedAsksForNothing() async {
        let client = FakeCutawayClient(ideas: [[]], asks: [.failure(CutawayProblem.refused(code: "quote_not_found", message: "Not said."))])
        let clips = rig(client)
        await clips.loadJokes()
        var added = 0
        clips.askForJoke(Self.words, added: { added += 1 })
        await clips.waitForIdle()
        XCTAssertEqual(clips.problem(CutawayCoordinator.jokeForm), "Not said.")
        clips.askForJoke(Self.words, settle: { client.record("save"); return false }, added: { added += 1 })
        await clips.waitForIdle()
        XCTAssertEqual(client.calls, ["ideas", "ask I scored 12 goals", "save"])
        XCTAssertNotNil(clips.problem(CutawayCoordinator.jokeForm))
        XCTAssertEqual(added, 0)
    }

    func testP17HerAnswerStaysWhenAnOlderListArrivesAfterIt() async {
        let client = FakeCutawayClient(ideas: [[Self.idea("proposed")], [Self.idea("proposed")], [Self.idea("approved")]],
                                       ideaAnswers: [.success(Self.idea("approved"))])
        let clips = rig(client)
        await clips.loadJokes()
        client.whileReadingIdeas = { @MainActor in
            clips.answer(Self.id, .approve)
            for _ in 0..<1_000 where clips.joke(Self.id)?.status != .approved { await Task.yield() }
        }
        await clips.loadJokes()
        await clips.waitForIdle()
        XCTAssertEqual(clips.joke(Self.id)?.status, .approved)
        XCTAssertEqual(client.calls, ["ideas", "ideas", "approve", "ideas"], "the list that crossed her answer is read again")
    }
}

private final class CutawaySentBodies: @unchecked Sendable {
    private let lock = NSLock()
    private var bodies: [String] = []
    var all: [String] { lock.withLock { bodies } }
    func append(_ body: String) { lock.withLock { bodies.append(body) } }
}

/// Also drives the editor's clip card in `NativeEditorSessionTests` (KRI-1888).
final class FakeCutawayClient: CutawayClient, @unchecked Sendable {
    private let lock = NSLock()
    private var recorded: [String] = []
    private var ideas: [[JokeIdea]], ideaAnswers: [Result<JokeIdea, Error>], asks: [Result<JokeIdea, Error>]
    /// Runs once, after the next read of the ideas has its answer and before it arrives.
    var whileReadingIdeas: (@Sendable () async -> Void)?
    private var lists: [[Cutaway]], quoteFailures: [Error], quotes: [CutawayQuote]
    private var makes: [Result<Cutaway, Error>], moves: [Result<Cutaway, Error>], polls: [Cutaway], pollFailures: Int
    private let pollError: Error

    init(lists: [[Cutaway]] = [], quoteFailures: [Error] = [], quotes: [CutawayQuote] = [], makes: [Result<Cutaway, Error>] = [],
         moves: [Result<Cutaway, Error>] = [], polls: [Cutaway] = [], pollFailures: Int = 0, pollError: Error = APIError.offline,
         ideas: [[JokeIdea]] = [], ideaAnswers: [Result<JokeIdea, Error>] = [], asks: [Result<JokeIdea, Error>] = []) {
        (self.ideas, self.ideaAnswers, self.asks) = (ideas, ideaAnswers, asks)
        (self.lists, self.quoteFailures, self.quotes, self.makes) = (lists, quoteFailures, quotes, makes)
        (self.moves, self.polls, self.pollFailures, self.pollError) = (moves, polls, pollFailures, pollError)
    }

    var calls: [String] { lock.withLock { recorded } }
    func record(_ call: String) { lock.withLock { recorded.append(call) } }
    /// The last answer stands, as a route asked twice answers the same.
    private func next<T>(_ queue: inout [T]) throws -> T {
        guard let first = queue.first else { throw APIError.requestFailed(status: 422) }
        if queue.count > 1 { queue.removeFirst() }
        return first
    }

    func cutaways(itemID: String) async throws -> [Cutaway] { record("list"); return try lock.withLock { try next(&lists) } }
    func quoteCutaway(itemID: String, _ ask: CutawayAsk) async throws -> CutawayQuote {
        switch ask {
        case .words(_, let saidAt): record("quote words \(saidAt)")
        case .cutaway(let id): record("quote \(id)")
        case .joke(let ideaID): record("quote idea \(ideaID)")
        }
        return try lock.withLock {
            if !quoteFailures.isEmpty { throw quoteFailures.removeFirst() }
            return try next(&quotes)
        }
    }
    func jokeIdeas(itemID: String) async throws -> [JokeIdea] {
        record("ideas")
        let answer = try lock.withLock { try next(&ideas) }
        if let whileReadingIdeas {
            self.whileReadingIdeas = nil
            await whileReadingIdeas()
        }
        return answer
    }
    func askForJoke(itemID: String, _ request: JokeRequest) async throws -> JokeIdea {
        record("ask \(request.quote)" + (request.own.map { ": \($0.object), \($0.action)" } ?? "") + (request.another ? " another" : ""))
        return try lock.withLock { try next(&asks).get() }
    }
    func changeJoke(itemID: String, ideaID: String, _ change: JokeChange) async throws -> JokeIdea {
        record("\(change)")
        return try lock.withLock { try next(&ideaAnswers).get() }
    }
    func makeJoke(itemID: String, ideaID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        record("make idea \(ideaID) \(quote.digest)")
        return try lock.withLock { try next(&makes).get() }
    }
    func setJokeCue(itemID: String, cutawayID: String, soundID: String?) async throws -> Cutaway {
        record("cue \(soundID ?? "none")")
        return try lock.withLock { try next(&moves).get() }
    }
    func makeCutaway(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        record("make \(quote.digest)")
        return try lock.withLock { try next(&makes).get() }
    }
    func makeCutawayTake(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        record("another \(quote.digest)")
        return try lock.withLock { try next(&makes).get() }
    }
    private static func left(_ leaving: CutawayLeaving?) -> String {
        leaving.map { " left \($0.takeID)@\(($0.trimS * 1_000).rounded() / 1_000)" } ?? ""
    }
    func pollCutaway(itemID: String, cutawayID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        record("poll" + Self.left(leaving))
        return try lock.withLock {
            if pollFailures > 0 { pollFailures -= 1; throw pollError }
            return try next(&polls)
        }
    }
    func chooseCutawayTake(itemID: String, cutawayID: String, takeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        record("choose \(takeID)" + Self.left(leaving))
        return try lock.withLock { try next(&moves).get() }
    }
    func undoCutawayChange(itemID: String, cutawayID: String, changeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        record("undo \(changeID)" + Self.left(leaving))
        return try lock.withLock { try next(&moves).get() }
    }
}
