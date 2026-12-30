import Combine
import XCTest
@testable import Kria

/// KRI-1676: held send. The transition table of a chat's one outgoing message, every phase against every event,
/// written before the dispatcher.
@MainActor final class ChatSendDispatcherTests: XCTestCase {
    typealias Phase = ChatSendReceipt.Phase

    /// Every legal move. Any (phase, event) pair not listed must be refused (nil) and change nothing.
    private static let legal: [String: ChatSendStep] = [
        "none+holdForFootage": .to(.held),
        "none+send": .to(.preparing),
        "held+footageIn": .to(.preparing),
        "held+footageFailed": .to(.blocked),
        "held+relaunched": .to(.held),
        "blocked+footageFailed": .to(.blocked),
        "blocked+retryUpload": .to(.held),
        "blocked+sendWithoutFailed": .to(.held),
        "blocked+edit": .cleared,
        "blocked+relaunched": .to(.blocked),
        "preparing+posted": .to(.unconfirmed),
        "preparing+refused": .cleared,
        "preparing+relaunched": .cleared,
        "unconfirmed+posted": .to(.unconfirmed),
        "unconfirmed+accepted": .to(.accepted),
        "unconfirmed+refused": .cleared,
        "unconfirmed+acknowledged": .cleared,
        "unconfirmed+relaunched": .to(.unconfirmed),
        "accepted+acknowledged": .cleared,
        "accepted+relaunched": .to(.accepted),
    ]

    func testTransitionTableCoversEveryPhaseAndEvent() {
        let phases: [Phase?] = [nil] + Phase.allCases
        XCTAssertEqual(phases.count, 6, "a new phase needs its row in this table")
        XCTAssertEqual(ChatSendEvent.allCases.count, 12, "a new event needs its column in this table")
        var checked = 0
        for phase in phases {
            for event in ChatSendEvent.allCases {
                let key = "\(phase.map(\.rawValue) ?? "none")+\(event)"
                XCTAssertEqual(ChatSendMachine.step(from: phase, on: event), Self.legal[key], key)
                checked += 1
            }
        }
        XCTAssertEqual(checked, 72)
        XCTAssertEqual(Set(Self.legal.keys).count, 20)
    }

    func testOnlyHeldAndBlockedWaitForFootage() {
        XCTAssertEqual(Phase.allCases.filter(\.waitsForFootage), [.held, .blocked])
    }

    func testSavedHeldReceiptDecodesAndOldReceiptsStillDo() throws {
        var receipt = Self.receipt(id: "held-1")
        receipt.phase = .held
        receipt.awaitedUploadIDs = [UUID()]
        let decoded = try JSONDecoder().decode(ChatSendReceipt.self, from: JSONEncoder().encode(receipt))
        XCTAssertEqual(decoded, receipt)
        let old = Data(#"{"phase":"unconfirmed","message":"m","clientEventID":"c","expectedRevision":1,"afterSequence":2,"draft":"d","runtimeVersion":2}"#.utf8)
        XCTAssertNil(try JSONDecoder().decode(ChatSendReceipt.self, from: old).awaitedUploadIDs)
    }

    // MARK: The composer's Send rule

    func testGateOffIsTodaysRule() {
        let off = ChatSendGate(holdsForFootage: false, awaitedUploads: 1, readyMedia: 2)
        XCTAssertTrue(off.blocksForFootage)
        XCTAssertFalse(off.holds)
        XCTAssertNil(off.message(text: "Make it cinematic"))
        XCTAssertEqual(ChatSendGate(holdsForFootage: false, awaitedUploads: 0, readyMedia: 2).message(text: "  "), ChatSubmission.mediaOnlyMessage)
        XCTAssertNil(ChatSendGate(holdsForFootage: false, awaitedUploads: 0, readyMedia: 0).message(text: "  "))
        XCTAssertEqual(ChatSendGate(holdsForFootage: false, awaitedUploads: 0, readyMedia: 0).message(text: "  Make it cinematic \n"), "Make it cinematic")
        XCTAssertFalse(ChatSendGate(holdsForFootage: false, awaitedUploads: 3, readyMedia: 0).canSendWithoutText)
    }

    func testGateOnHoldsInsteadOfBlocking() {
        let on = ChatSendGate(holdsForFootage: true, awaitedUploads: 3, readyMedia: 0)
        XCTAssertFalse(on.blocksForFootage)
        XCTAssertTrue(on.holds)
        XCTAssertTrue(on.canSendWithoutText)
        XCTAssertEqual(on.message(text: " Make it punchy "), "Make it punchy")
        XCTAssertEqual(on.message(text: ""), ChatSubmission.mediaOnlyMessage)
        XCTAssertFalse(ChatSendGate(holdsForFootage: true, awaitedUploads: 0, readyMedia: 1).holds)
    }

    // MARK: The dispatcher

    func testHeldMessagePostsOnceAfterItsFootageIsIn() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let clip = UUID()
        uploads.pending = [clip]
        let held = try dispatcher.hold(Self.receipt(id: "held-once"), projectID: Self.chat)
        XCTAssertEqual(held.phase, .held)
        XCTAssertEqual(held.awaitedUploadIDs, [clip])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 0, "nothing is posted while the clip is on its way")

        uploads.pending = []
        uploads.attachedRevision = 9
        uploads.changed()
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["held-once"])
        XCTAssertEqual(api.posts.first?.expectedThreadRevision, 9, "the revision is stamped when the hold ends")
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)

        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1)
    }

    func testRelaunchMidHoldPostsOnce() async throws {
        let defaults = Self.defaults()
        let drafts = ChatDraftStore(defaults: defaults)
        let uploads = FakeHeldUploads()
        let clip = UUID()
        uploads.pending = [clip]
        let first = ChatSendDispatcher(drafts: drafts, uploads: uploads, api: FakeTurnAPI(), defaults: defaults)
        _ = try first.hold(Self.receipt(id: "survives"), projectID: Self.chat)

        // The app is killed. The next launch builds a new store, uploads and dispatcher over the same disk.
        let relaunchedDrafts = ChatDraftStore(defaults: defaults)
        // A Files or camera clip killed before its reservation is only on disk until the launch resumes it.
        let relaunchedUploads = FakeHeldUploads()
        relaunchedUploads.resumable = [clip]
        let api = FakeTurnAPI()
        let second = ChatSendDispatcher(drafts: relaunchedDrafts, uploads: relaunchedUploads, api: api, defaults: defaults)
        await second.settle()
        XCTAssertEqual(relaunchedDrafts.submission(for: Self.chat)?.phase, .held)
        XCTAssertEqual(api.posts.count, 0, "a preparation saved on disk still holds the message")

        relaunchedUploads.resumable = []
        relaunchedUploads.pending = [clip]
        relaunchedUploads.changed()
        await second.settle()
        XCTAssertEqual(api.posts.count, 0)

        relaunchedUploads.pending = []
        relaunchedUploads.changed()
        await second.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["survives"])
        XCTAssertEqual(api.projectReads, 1, "off screen with no attach answer, the revision comes from one read")
        XCTAssertEqual(relaunchedDrafts.submission(for: Self.chat)?.phase, .accepted)
        _ = first
    }

    func testFailedClipBlocksAndSendWithoutItPostsOnce() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let good = UUID(), bad = UUID()
        uploads.pending = [good, bad]
        _ = try dispatcher.hold(Self.receipt(id: "blocked-1"), projectID: Self.chat)
        uploads.pending = [good]
        uploads.failed = [bad]
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)
        XCTAssertEqual(api.posts.count, 0, "a failed clip never sends the message on its own")

        uploads.pending = []
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 0, "blocked waits for the creator even when the rest is in")

        await dispatcher.sendWithoutFailed(projectID: Self.chat)
        await dispatcher.settle()
        XCTAssertEqual(uploads.dropped, [bad])
        XCTAssertEqual(api.posts.map(\.clientEventID), ["blocked-1"])
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
    }

    /// KRI-1974: four clips, a message, two more clips, all six failing offline. The creator sends each again from
    /// the footage list, never with "Retry upload" under the message. Before, the message stayed blocked for good.
    func testMessageBlockedByFailedClipsSendsItselfOnceWhenTheyAreSentAgainFromTheFootageList() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let first = (0..<4).map { _ in UUID() }, later = (0..<2).map { _ in UUID() }
        uploads.pending = Set(first)
        _ = try dispatcher.hold(Self.receipt(id: "kri-1974"), projectID: Self.chat)
        uploads.pending = []
        uploads.failed = Set(first + later)
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        // Retry in the footage list, one clip at a time: the message stays blocked while one it waits for is failed.
        for (sent, clip) in (later + first).enumerated() {
            uploads.failed.remove(clip)
            uploads.pending.insert(clip)
            uploads.changed()
            await dispatcher.settle()
            XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, sent < 5 ? .blocked : .held, "after clip \(sent + 1)")
            XCTAssertEqual(api.posts.count, 0)
        }
        XCTAssertEqual(drafts.submission(for: Self.chat)?.awaitedUploadIDs.map(Set.init), Set(first + later),
                       "it waits for the clips on their way when it stopped being blocked, as after Retry upload")
        XCTAssertEqual(uploads.retried, [], "the dispatcher sends no clip again by itself")

        // They become ready one by one. Nothing goes until the sixth is in.
        for clip in first + later {
            XCTAssertEqual(api.posts.count, 0)
            uploads.pending.remove(clip)
            uploads.changed()
            await dispatcher.settle()
        }
        XCTAssertEqual(api.posts.map(\.clientEventID), ["kri-1974"])
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted, "no longer blocked, so its failure line is gone")

        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1, "exactly one send")
    }

    /// KRI-1974, the other order: the four clips the message was sent with are sent again and become ready while the
    /// two added after it are still failed. The message does not go without those two; it goes once when they are in.
    func testBlockedMessageWaitsForLaterClipsThatAreStillFailedWhenTheFirstOnesAreReady() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let first = (0..<4).map { _ in UUID() }, later = (0..<2).map { _ in UUID() }
        uploads.pending = Set(first)
        _ = try dispatcher.hold(Self.receipt(id: "kri-1974-first-four"), projectID: Self.chat)
        uploads.pending = []
        uploads.failed = Set(first + later)
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        // The first four are sent again and become ready. The later two are still failed.
        for clip in first {
            uploads.failed.remove(clip)
            uploads.pending.insert(clip)
            uploads.changed()
            await dispatcher.settle()
        }
        for clip in first {
            uploads.pending.remove(clip)
            uploads.changed()
            await dispatcher.settle()
        }
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked, "two clips are still failed")
        XCTAssertEqual(api.posts.count, 0, "not sent without the two later clips")

        // One later clip sent again is not enough.
        uploads.failed.remove(later[0])
        uploads.pending.insert(later[0])
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)
        uploads.failed.remove(later[1])
        uploads.pending.insert(later[1])
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .held)
        XCTAssertEqual(api.posts.count, 0, "the later clips are still uploading")

        for clip in later {
            XCTAssertEqual(api.posts.count, 0)
            uploads.pending.remove(clip)
            uploads.changed()
            await dispatcher.settle()
        }
        XCTAssertEqual(api.posts.map(\.clientEventID), ["kri-1974-first-four"])
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1, "exactly one send")
        XCTAssertEqual(uploads.retried, [], "the dispatcher sends no clip again by itself")
    }

    /// KRI-1974, the control: a clip that had already failed before Send was left out on purpose. When a clip the
    /// message does wait for fails and is sent again, the old failed clip does not hold the message.
    func testClipThatFailedBeforeSendDoesNotHoldABlockedMessageOnceItsOwnClipIsSentAgain() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let old = UUID(), awaited = UUID()
        uploads.failed = [old]
        uploads.pending = [awaited]
        _ = try dispatcher.hold(Self.receipt(id: "old-failure"), projectID: Self.chat)
        uploads.pending = []
        uploads.failed = [old, awaited]
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        uploads.failed = [old]
        uploads.pending = [awaited]
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .held, "the old failed clip is not this message's")
        XCTAssertEqual(api.posts.count, 0)
        uploads.pending = []
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["old-failure"])
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1)
    }

    /// KRI-1974, the limit: a failure that only went away is not a clip sent again. Opening the picker clears the
    /// failure lines, and a relaunch forgets a clip that never reached the server. The message is not sent without
    /// such a clip behind the creator's back, also when the other failed clip is sent again.
    func testBlockedMessageWhoseFailedClipWasNotSentAgainStaysForTheCreator() async throws {
        let defaults = Self.defaults()
        let drafts = ChatDraftStore(defaults: defaults)
        let uploads = FakeHeldUploads()
        let kept = UUID(), forgotten = UUID()
        uploads.pending = [kept, forgotten]
        let first = ChatSendDispatcher(drafts: drafts, uploads: uploads, api: FakeTurnAPI(), defaults: defaults)
        _ = try first.hold(Self.receipt(id: "forgotten-clip"), projectID: Self.chat)
        uploads.pending = []
        uploads.failed = [kept, forgotten]
        uploads.changed()
        await first.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        // The picker is opened: every failure line is cleared, nothing is on its way.
        uploads.failed = []
        uploads.changed()
        await first.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        // Relaunch: one clip's failed upload is still on disk, the other clip is forgotten.
        let relaunchedDrafts = ChatDraftStore(defaults: defaults), relaunchedUploads = FakeHeldUploads(), api = FakeTurnAPI()
        relaunchedUploads.failed = [kept]
        let second = ChatSendDispatcher(drafts: relaunchedDrafts, uploads: relaunchedUploads, api: api, defaults: defaults)
        await second.settle()
        relaunchedUploads.failed = []
        relaunchedUploads.pending = [kept]
        relaunchedUploads.changed()
        await second.settle()
        relaunchedUploads.pending = []
        relaunchedUploads.changed()
        await second.settle()
        XCTAssertEqual(relaunchedDrafts.submission(for: Self.chat)?.phase, .blocked)
        XCTAssertEqual(api.posts.count, 0)

        await second.sendWithoutFailed(projectID: Self.chat)
        await second.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["forgotten-clip"], "the creator's own choice still sends it")
    }

    func testClipThatFailedBeforeSendIsNotAwaited() async throws {
        let (dispatcher, _, uploads, api) = Self.make()
        let failedEarlier = UUID()
        uploads.pending = [failedEarlier]
        uploads.failed = [failedEarlier]
        let held = try dispatcher.hold(Self.receipt(id: "kri-211"), projectID: Self.chat)
        XCTAssertEqual(held.awaitedUploadIDs, [])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["kri-211"])
    }

    func testRetryUploadHoldsAgainAndEditRestoresTheDraft() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        let bad = UUID()
        uploads.pending = [bad]
        _ = try dispatcher.hold(Self.receipt(id: "retry-1", draft: "Make it punchy"), projectID: Self.chat)
        uploads.pending = []
        uploads.failed = [bad]
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)

        uploads.onRetry = { uploads.failed = []; uploads.pending = [$0] }
        await dispatcher.retryUpload(projectID: Self.chat)
        await dispatcher.settle()
        XCTAssertEqual(uploads.retried, [bad])
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .held)

        uploads.pending = []
        uploads.failed = [bad]
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .blocked)
        XCTAssertEqual(dispatcher.edit(projectID: Self.chat), "Make it punchy")
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "Make it punchy")
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 0)
    }

    func testStaleRevisionRereadsOnceThenPosts() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        uploads.attachedRevision = 3
        api.conflictsBelow = 5
        api.projectRevision = 5
        _ = try dispatcher.hold(Self.receipt(id: "stale"), projectID: Self.chat)
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.expectedThreadRevision), [3, 5])
        XCTAssertEqual(Set(api.posts.map(\.clientEventID)), ["stale"], "the retry reuses the same identity")
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
    }

    /// Send saves the creator's unsaved editor changes before a turn and refuses to post when they cannot be saved.
    /// A held message does the same when its hold ends: no turn may act on a cut the creator has not saved.
    func testHeldMessageWithUnsavableEditorChangesIsNotPostedAndReturnsToTheDraft() async throws {
        let (dispatcher, drafts, uploads, api) = Self.make()
        var prepared = 0
        dispatcher.attach(ChatSendDispatcher.Context(
            threadRevision: { 4 },
            prepareEditor: { prepared += 1; throw ChatSendDispatcher.HeldSendError.editorUnsaved },
            outcomeContext: { nil }), projectID: Self.chat)
        let clip = UUID()
        uploads.pending = [clip]
        _ = try dispatcher.hold(Self.receipt(id: "unsaved", draft: "Make it punchy"), projectID: Self.chat)
        uploads.pending = []
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(prepared, 1, "the editor is readied when the hold ends")
        XCTAssertEqual(api.posts.count, 0)
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "Make it punchy")
        XCTAssertEqual(dispatcher.takeProblem(projectID: Self.chat),
                       String(localized: "Your message is still here. Save or resolve your editor changes before sending it."))
    }

    /// The held post carries the editor state and the outcome context a direct Send would, read when the hold ends.
    func testHeldPostCarriesTheEditorStateAndOutcomeContextOfItsRelease() async throws {
        let (dispatcher, _, uploads, api) = Self.make()
        dispatcher.attach(ChatSendDispatcher.Context(
            threadRevision: { 4 },
            prepareEditor: { nil },
            outcomeContext: { RequestOutcomeContext(relation: .revision, parentTurnID: nil) }), projectID: Self.chat)
        uploads.pending = [UUID()]
        _ = try dispatcher.hold(Self.receipt(id: "context"), projectID: Self.chat)
        uploads.pending = []
        uploads.changed()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["context"])
        XCTAssertEqual(api.posts.first?.outcomeContext?.relation, .revision)
    }

    // MARK: KRI-1841: an unconfirmed message re-sends itself

    /// FM1: offline the POST never arrives; when the connection is back the frozen request goes once, same id and body.
    func testUnconfirmedMessageIsResentOnceWhenTheConnectionComesBack() async throws {
        let net = FakeConnectivity(online: false)
        let stored = Self.unconfirmed(id: "offline-1")
        let (dispatcher, drafts, _, api) = Self.make(net: net, stored: [Self.chat: stored])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 0, "nothing is posted while the phone is offline")

        net.goOnline()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["offline-1"])
        XCTAssertEqual(api.bodies.first, stored.requestBody, "the frozen request is sent byte for byte")
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
        XCTAssertEqual(drafts.submission(for: Self.chat)?.turnID, "turn-1")

        net.goOnline()
        net.foreground.send()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1, "an accepted message is never posted again")
    }

    /// FM2: the launch sweep covers every stored unconfirmed message and nothing else.
    func testLaunchResendsEveryStoredUnconfirmedMessageAndNothingElse() async throws {
        let other = UUID(), heldChat = UUID(), acceptedChat = UUID()
        // Blocked: only the creator releases it, so the launch never posts it.
        var held = Self.receipt(id: "held")
        held.phase = .blocked
        held.awaitedUploadIDs = [UUID()]
        var accepted = Self.unconfirmed(id: "accepted")
        accepted.phase = .accepted
        let (dispatcher, _, _, api) = Self.make(stored: [
            Self.chat: Self.unconfirmed(id: "first"), other: Self.unconfirmed(id: "second"),
            heldChat: held, acceptedChat: accepted])
        await dispatcher.settle()
        XCTAssertEqual(Set(api.posts.map(\.clientEventID)), ["first", "second"])
        XCTAssertEqual(api.posts.count, 2)
    }

    /// FM3: the thread moved on while the phone was offline (409 stale revision): the text goes back to the box.
    func testStaleRevisionGivesTheTextBack() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.conflict]
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: Self.unconfirmed(id: "stale", draft: "Make it punchy")])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 1)
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "Make it punchy")
        XCTAssertEqual(dispatcher.takeProblem(projectID: Self.chat),
                       String(localized: "This conversation changed. Your message is still here; review the latest direction and send again."))
    }

    /// FM3 neighbour: a refused card answer (song range) is the card's, never composer text.
    func testRefusedCardAnswerIsNotPutInTheComposer() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.conflict]
        var answer = Self.unconfirmed(id: "range", draft: "0:12 to 0:20")
        answer.responseContext = .songRange("question-1")
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: answer])
        await dispatcher.settle()
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "")
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
    }

    /// The song-range card says why its re-sent answer was refused (nightly 51861447440: Retry reset the card with
    /// no reason). The refusal reaches the chat with its question; the composer and the generic line stay empty.
    func testARefusedCardAnswerKeepsItsReasonForTheCard() async throws {
        let api = FakeTurnAPI()
        let refusal = APIError.requestFailed(status: 422, detail: RequestFailureDetail(
            nil, code: SongRangeAnswer.invalidProblemCode, problemMessage: "That starts after your song ends."))
        api.errors = [refusal]
        var answer = Self.unconfirmed(id: "range", draft: "")
        answer.responseContext = .songRange("question-1")
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: answer])
        await dispatcher.settle()
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "")
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
        let refused = try XCTUnwrap(dispatcher.takeRefusedAnswer(projectID: Self.chat))
        XCTAssertEqual(refused.context, .songRange("question-1"))
        XCTAssertEqual(SongRangeProblem(questionID: "question-1", error: refused.error).message,
                       "That starts after your song ends.")
        XCTAssertNil(dispatcher.takeRefusedAnswer(projectID: Self.chat), "taken once")
    }

    /// KRI-1841 review follow-up (Tadic, #prs 2026-12-26): the other answers a card can refuse on Retry. Written before
    /// the code, from the ways it could fail:
    /// - a stale range (409 `song_range_stale`) comes back as a draft or a generic error, and its question stays open;
    /// - a refused moments answer (422 `moment_order_invalid`) loses its reason, so the card shows no line;
    /// - an answer whose refusal is not the card's (a 422 with another code) still draws a line on the card.
    func testAStaleSongRangeRetryClosesItsQuestion() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.conflict(detail: ConflictDetail("stale", code: SongRangeAnswer.staleConflictCode))]
        var answer = Self.unconfirmed(id: "stale-range", draft: "")
        answer.responseContext = .songRange("question-1")
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: answer])
        await dispatcher.settle()
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "", "the answer does not come back as a message")
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
        let refused = try XCTUnwrap(dispatcher.takeRefusedAnswer(projectID: Self.chat))
        XCTAssertEqual(refused.cardLine, .closeSongRange("question-1"))
    }

    func testARefusedMomentsRetryKeepsItsReasonForTheCard() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.requestFailed(status: 422, detail: RequestFailureDetail(
            nil, code: MomentOrderAnswer.invalidCode, problemMessage: "Those moments overlap."))]
        var answer = Self.unconfirmed(id: "moments", draft: "")
        answer.responseContext = .momentOrder("moments-1")
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: answer])
        await dispatcher.settle()
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "")
        let refused = try XCTUnwrap(dispatcher.takeRefusedAnswer(projectID: Self.chat))
        XCTAssertEqual(refused.cardLine, .momentOrder("moments-1"))
        XCTAssertEqual(MomentOrderProblem(questionID: "moments-1", error: refused.error, language: .english).message,
                       "Those moments overlap.")
    }

    func testARefusalThatIsNotTheCardsDrawsNoLine() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.requestFailed(status: 422, detail: RequestFailureDetail(nil, code: "something_else"))]
        var answer = Self.unconfirmed(id: "other", draft: "")
        answer.responseContext = .momentOrder("moments-1")
        let (dispatcher, _, _, _) = Self.make(api: api, stored: [Self.chat: answer])
        await dispatcher.settle()
        XCTAssertNil(try XCTUnwrap(dispatcher.takeRefusedAnswer(projectID: Self.chat)).cardLine)
    }

    /// FM4: launch, foreground, a good poll and a Retry tap at the same moment post once; so does a view that holds
    /// the chat's one attempt.
    func testTriggersAtTheSameTimePostOnce() async throws {
        let net = FakeConnectivity(online: false)
        let api = FakeTurnAPI()
        let (dispatcher, drafts, _, _) = Self.make(net: net, api: api, stored: [Self.chat: Self.unconfirmed(id: "once")])
        api.suspendPosts = true
        net.goOnline()
        net.foreground.send()
        dispatcher.sweep(.poll, projectID: Self.chat)
        for _ in 0..<5 { await Task.yield() }
        let tap = await dispatcher.resend(projectID: Self.chat, trigger: .retryTap)
        XCTAssertEqual(tap, .alreadySending)
        api.resumePosts()
        await dispatcher.settle()
        XCTAssertEqual(api.posts.map(\.clientEventID), ["once"])

        // The chat's own Send holds the attempt: the dispatcher leaves it alone.
        let second = UUID()
        try drafts.setSubmission(Self.unconfirmed(id: "view-owned"), for: second)
        XCTAssertTrue(try drafts.beginSubmission(Self.unconfirmed(id: "view-owned"), for: second))
        let owned = await dispatcher.resend(projectID: second, trigger: .retryTap)
        XCTAssertEqual(owned, .alreadySending)
        XCTAssertEqual(api.posts.count, 1)
    }

    /// FM5: five transport failures while the phone says it is online: the server is checked, then the text goes back.
    func testFiveOnlineFailuresGiveTheTextBack() async throws {
        let api = FakeTurnAPI()
        api.errors = Array(repeating: URLError(.timedOut), count: 10)
        let clock = FakeClock()
        let (dispatcher, drafts, _, _) = Self.make(api: api, clock: clock,
                                                   stored: [Self.chat: Self.unconfirmed(id: "lost", draft: "Make it punchy")])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 5)
        XCTAssertEqual(Set(api.posts.map(\.clientEventID)), ["lost"], "every attempt reuses the same identity")
        XCTAssertEqual(clock.waits, [2, 5, 15, 30], "backs off between attempts")
        XCTAssertEqual(api.projectReads, 1, "the server is checked before giving up")
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "Make it punchy", "the text is never lost")
        XCTAssertEqual(dispatcher.takeProblem(projectID: Self.chat),
                       String(localized: "Kria couldn’t send this. Your text is back in the box."))
    }

    /// FM5: ten minutes online without an answer gives up before five attempts.
    func testTenMinutesOnlineWithoutAnAnswerGivesTheTextBack() async throws {
        let api = FakeTurnAPI()
        api.errors = Array(repeating: URLError(.timedOut), count: 10)
        let clock = FakeClock()
        clock.advancePerWait = 400
        let (dispatcher, drafts, _, _) = Self.make(api: api, clock: clock, stored: [Self.chat: Self.unconfirmed(id: "slow")])
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 3, "failures at 0, 400 and 800 seconds: the third is past ten minutes")
        XCTAssertNil(drafts.submission(for: Self.chat))
        XCTAssertEqual(drafts.draft(for: Self.chat), "Make it punchy")
    }

    /// FM6: the first POST arrived but every answer was lost. Giving up must not hand back a message the server has.
    func testGiveUpAcknowledgesAMessageTheServerAlreadyHas() async throws {
        let api = FakeTurnAPI()
        api.errors = Array(repeating: URLError(.networkConnectionLost), count: 10)
        api.userMessageIDs = ["arrived"]
        let (dispatcher, drafts, _, _) = Self.make(api: api, clock: FakeClock(),
                                                   stored: [Self.chat: Self.unconfirmed(id: "arrived", draft: "Make it punchy")])
        await dispatcher.settle()
        XCTAssertEqual(api.projectReads, 1)
        XCTAssertNil(drafts.submission(for: Self.chat))
        guard case .acknowledged(let receipt)? = drafts.resolution(for: Self.chat) else {
            return XCTFail("the message on the server is acknowledged, not given back")
        }
        XCTAssertEqual(receipt.clientEventID, "arrived")
        XCTAssertEqual(drafts.draft(for: Self.chat), "", "no draft: the message is already sent")
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
    }

    /// Give-up never hands back text it could not check: the server read fails too, so the message keeps waiting.
    func testGiveUpWaitsWhenTheServerCannotBeRead() async throws {
        let api = FakeTurnAPI()
        api.errors = Array(repeating: URLError(.timedOut), count: 5)
        api.projectFails = true
        let (dispatcher, drafts, _, _) = Self.make(api: api, clock: FakeClock(), stored: [Self.chat: Self.unconfirmed(id: "unknown")])
        await dispatcher.settle()
        XCTAssertEqual(api.projectReads, 1)
        XCTAssertEqual(api.posts.count, 6, "after the failed check it keeps trying; the sixth is accepted")
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted, "never handed back unchecked")
        XCTAssertEqual(drafts.draft(for: Self.chat), "")
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
    }

    /// Signed out at launch: the message waits for the session instead of coming back as refused.
    func testSessionExpiredKeepsTheMessageWaiting() async throws {
        let api = FakeTurnAPI()
        api.errors = [APIError.sessionExpired]
        let (dispatcher, drafts, _, _) = Self.make(api: api, stored: [Self.chat: Self.unconfirmed(id: "signed-out")])
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .unconfirmed)
        XCTAssertNil(dispatcher.takeProblem(projectID: Self.chat))
        dispatcher.sweep(.poll, projectID: Self.chat)
        await dispatcher.settle()
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
    }

    /// FM13: offline for hours: nothing is attempted on its own, nothing counts, nothing gives up.
    func testOfflineTheWholeTimeCountsNoAttempts() async throws {
        let net = FakeConnectivity(online: false)
        let api = FakeTurnAPI()
        api.errors = Array(repeating: URLError(.notConnectedToInternet), count: 20)
        let (dispatcher, drafts, _, _) = Self.make(net: net, api: api, clock: FakeClock(),
                                                   stored: [Self.chat: Self.unconfirmed(id: "airplane")])
        for _ in 0..<10 {
            net.foreground.send()
            dispatcher.sweep(.poll, projectID: Self.chat)
        }
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 0)
        for _ in 0..<8 {
            let outcome = await dispatcher.resend(projectID: Self.chat, trigger: .retryTap)
            XCTAssertEqual(outcome, .willRetry, "a tap while offline is tried but not counted")
        }
        await dispatcher.settle()
        XCTAssertEqual(api.posts.count, 8)
        XCTAssertEqual(api.projectReads, 0, "no give-up while offline")
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .unconfirmed)
    }

    /// FM11: a Retry tap that cannot run says why.
    func testRefusedRetryTapHasANote() {
        XCTAssertNotNil(ChatSendResendOutcome.alreadySending.retryNote)
        XCTAssertNotNil(ChatSendResendOutcome.willRetry.retryNote)
        XCTAssertNil(ChatSendResendOutcome.accepted.retryNote)
        XCTAssertNotNil(ChatSendResendOutcome.retryNoteWhileBusy)
    }

    /// A runtime-1 message has no frozen body: it is re-sent through the v1 route with its stored identity.
    func testRuntimeOneMessageIsResentWithItsIdentity() async throws {
        var receipt = Self.unconfirmed(id: "v1")
        receipt = ChatSendReceipt(message: receipt.message, clientEventID: "v1", expectedRevision: 3, afterSequence: 4,
                                  draft: receipt.draft, runtimeVersion: 1)
        receipt.phase = .unconfirmed
        let (dispatcher, drafts, _, api) = Self.make(stored: [Self.chat: receipt])
        await dispatcher.settle()
        XCTAssertEqual(api.v1Posts.map(\.clientEventID), ["v1"])
        XCTAssertEqual(api.v1Posts.first?.expectedThreadRevision, 3)
        XCTAssertEqual(drafts.submission(for: Self.chat)?.phase, .accepted)
    }

    // MARK: Helpers

    static let chat = UUID()

    static func receipt(id: String, draft: String = "Make it punchy") -> ChatSendReceipt {
        ChatSendReceipt(message: "Make it punchy", clientEventID: id, expectedRevision: 1, afterSequence: 4,
                        draft: draft, runtimeVersion: 2)
    }

    static func defaults() -> UserDefaults {
        let name = "ChatSendDispatcherTests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: name)!
        defaults.removePersistentDomain(forName: name)
        return defaults
    }

    static func make(net: FakeConnectivity = FakeConnectivity(online: true), api: FakeTurnAPI = FakeTurnAPI(),
                     clock: FakeClock = FakeClock(), stored: [UUID: ChatSendReceipt] = [:])
        -> (ChatSendDispatcher, ChatDraftStore, FakeHeldUploads, FakeTurnAPI) {
        let defaults = defaults()
        let drafts = ChatDraftStore(defaults: defaults)
        for (chat, receipt) in stored { try! drafts.setSubmission(receipt, for: chat) }
        let uploads = FakeHeldUploads()
        let dispatcher = ChatSendDispatcher(drafts: drafts, uploads: uploads, api: api, defaults: defaults,
                                            connectivity: net.connectivity, clock: clock.clock)
        return (dispatcher, drafts, uploads, api)
    }

    static func frozenBody(id: String) -> Data {
        try! JSONEncoder().encode(SubmitTurnRequest(message: "Make it punchy", clientEventID: id, expectedThreadRevision: 6))
    }

    /// A message whose POST left the phone and never got an answer, as Send leaves it.
    static func unconfirmed(id: String, draft: String = "Make it punchy") -> ChatSendReceipt {
        var receipt = ChatSendReceipt(message: "Make it punchy", clientEventID: id, expectedRevision: 6, afterSequence: 4,
                                      draft: draft, runtimeVersion: 2)
        receipt.phase = .unconfirmed
        receipt.requestBody = frozenBody(id: id)
        return receipt
    }
}

/// The phone's connection as the dispatcher sees it: whether it is online now, and when it comes back or to the front.
@MainActor final class FakeConnectivity {
    var online: Bool
    let changes = PassthroughSubject<Bool, Never>()
    let foreground = PassthroughSubject<Void, Never>()

    init(online: Bool) { self.online = online }

    func goOnline() { online = true; changes.send(true) }

    var connectivity: ChatSendConnectivity {
        ChatSendConnectivity(isOnline: { self.online }, onlineChanges: changes.eraseToAnyPublisher(),
                             foreground: foreground.eraseToAnyPublisher())
    }
}

/// Time for back-off and the ten-minute rule: waits return at once and are recorded.
@MainActor final class FakeClock {
    var now = Date(timeIntervalSince1970: 1_000_000)
    var waits: [TimeInterval] = []
    /// How far the clock moves per wait; nil moves it by the wait itself.
    var advancePerWait: TimeInterval?

    var clock: ChatSendClock {
        ChatSendClock(now: { self.now }, wait: { seconds in
            self.waits.append(seconds)
            self.now += self.advancePerWait ?? seconds
        })
    }
}

@MainActor final class FakeHeldUploads: HeldSendUploads {
    var pending: Set<UUID> = []
    var failed: Set<UUID> = []
    var attachedRevision: Int?
    var retried: [UUID] = []
    var dropped: [UUID] = []
    var onRetry: (UUID) -> Void = { _ in }
    private let subject = PassthroughSubject<Void, Never>()

    var heldSendChanges: AnyPublisher<Void, Never> { subject.eraseToAnyPublisher() }
    func changed() { subject.send() }
    func pendingUploadIDs(projectID: UUID) -> Set<UUID> { pending }
    var resumable: Set<UUID> = []
    func containsIntake(recordID: UUID) -> Bool { resumable.contains(recordID) }
    func failedUploadIDs(projectID: UUID) -> Set<UUID> { failed }
    func latestAttachedRevision(projectID: UUID) -> Int? { attachedRevision }
    func retryUpload(recordID: UUID) async { retried.append(recordID); onRetry(recordID) }
    func dropFailedUpload(recordID: UUID) async { dropped.append(recordID); failed.remove(recordID) }
    func turnAccepted(projectID: UUID) {}
    var uploadProjectIDs: Set<UUID> = []
}

/// Only the calls a held send makes; everything else is unsupported.
///
/// On the main actor, because the launch sweep posts two chats' messages at the same time: off it, two appends could land
/// together and keep one, so a message that went twice, or one of two, could be miscounted (main run 52171676109).
@MainActor final class FakeTurnAPI: KriaAPIClient {
    struct Post { let clientEventID: String; let expectedThreadRevision: Int; var outcomeContext: RequestOutcomeContext? = nil }
    var posts: [Post] = []
    /// The JSON each POST sent, frozen body included.
    var bodies: [Data] = []
    var v1Posts: [Post] = []
    var projectReads = 0
    var projectRevision = 7
    var conflictsBelow: Int?
    /// Thrown by the next POSTs, in order.
    var errors: [Error] = []
    /// User messages the server already holds (by client event id), for the give-up check.
    var userMessageIDs: [String] = []
    var suspendPosts = false
    var projectFails = false
    private var suspended: [CheckedContinuation<Void, Never>] = []

    func resumePosts() {
        suspendPosts = false
        suspended.forEach { $0.resume() }
        suspended.removeAll()
    }

    func submitTurn(threadID: UUID, request: SubmitTurnRequest) async throws -> TurnAccepted {
        posts.append(Post(clientEventID: request.clientEventID, expectedThreadRevision: request.expectedThreadRevision,
                          outcomeContext: request.outcomeContext))
        bodies.append(try request.frozenBody ?? JSONEncoder().encode(request))
        if suspendPosts { await withCheckedContinuation { suspended.append($0) } }
        if !errors.isEmpty { throw errors.removeFirst() }
        if let conflictsBelow, request.expectedThreadRevision < conflictsBelow { throw APIError.conflict }
        return TurnAccepted(turnID: "turn-\(posts.count)", threadRevision: request.expectedThreadRevision + 1, status: "running")
    }
    func sendCreationMessage(threadID: UUID, message: String, expectedRevision: Int, clientEventID: String) async throws -> CreationThread {
        v1Posts.append(Post(clientEventID: clientEventID, expectedThreadRevision: expectedRevision))
        if !errors.isEmpty { throw errors.removeFirst() }
        projectReads -= 1
        return try await project(threadID: threadID)
    }
    func project(threadID: UUID) async throws -> CreationThread {
        projectReads += 1
        if projectFails { throw URLError(.timedOut) }
        let events = userMessageIDs.enumerated().map { index, id in
            #"{"id":"e\#(index)","sequence":\#(10 + index),"revision":7,"role":"user","event_type":"user_message","content":"Make it punchy","payload":{},"created_at":"2026-09-10T10:00:00Z","client_event_id":"\#(id)"}"#
        }.joined(separator: ",")
        let json = #"{"id":"\#(threadID.uuidString)","title":"t","status":"active","revision":\#(projectRevision),"runtime_version":2,"updated_at":"2026-09-10T10:00:00Z","state":{},"events":[\#(events)]}"#
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try decoder.decode(CreationThread.self, from: Data(json.utf8))
    }

    func undoDraft(threadID: UUID, expectedRevision: Int) async throws -> DraftSnapshot { throw APIError.unsupported }
    func approval(threadID: UUID, approvalID: UUID) async throws -> ApprovalSnapshot { throw APIError.unsupported }
    func decideApproval(threadID: UUID, approvalID: UUID, decision: String, expectedThreadRevision: Int, expectedDraftRevision: Int, fingerprint: String, speechCleanupAware: Bool, speechCleanupAnalysisID: String?, speechCleanupChoice: String?, outputOrientation: String?, landscapeFit: String?, automaticRepairAttempts: Int) async throws { throw APIError.unsupported }
    func reserveProjectUpload(threadID: UUID, clientUploadID: String, filename: String, contentType: String, size: Int64) async throws -> ProjectUploadReservation { throw APIError.unsupported }
    func attachProjectMedia(threadID: UUID, mediaID: String, gcsPath: String, filename: String, contentType: String, expectedRevision: Int, clientEventID: String) async throws -> CreationThread { throw APIError.unsupported }
    func submitTurn(threadID: UUID, message: String, expectedRevision: Int) async throws -> TurnAccepted { throw APIError.unsupported }
    func projects() async throws -> [ProjectSummary] { throw APIError.unsupported }
    func library() async throws -> [ProjectSummary] { throw APIError.unsupported }
    func createThread(message: String?) async throws -> CreationThread { throw APIError.unsupported }
    func exchangeMobileToken(_ credential: AuthCredential, provider: String) async throws -> MobileSession { throw APIError.unsupported }
    func refreshMobileSession(_ refreshToken: String) async throws -> MobileSession { throw APIError.unsupported }
    func revokeMobileSession(_ refreshToken: String) async throws { throw APIError.unsupported }
    func reviewerSignIn(email: String, password: String) async throws -> MobileSession { throw APIError.unsupported }
    func applyCreationAction(threadID: UUID, action: String, payload: [String: JSONValue], expectedRevision: Int) async throws -> CreationThread { throw APIError.unsupported }
    func threadDelta(threadID: UUID, afterSequence: Int) async throws -> ThreadDelta { throw APIError.unsupported }
    func draft(threadID: UUID) async throws -> DraftSnapshot { throw APIError.unsupported }
    func writeDraft(threadID: UUID, snapshot: [String: JSONValue], expectedRevision: Int, etag: String) async throws -> DraftSnapshot { throw APIError.unsupported }
    func playbackURL(jobID: UUID) async throws -> URL { throw APIError.unsupported }
    func editRecipe(jobID: UUID, variantID: String?) async throws -> EditRecipe { throw APIError.unsupported }
    func reserveUpload(filename: String, contentType: String, size: Int64, purpose: UploadPurpose?) async throws -> UploadReservation { throw APIError.unsupported }
    func cancelUpload(reservationID: UUID) async throws { throw APIError.unsupported }
    func addClip(jobID: UUID, gcsPath: String) async throws -> AddClipResult { throw APIError.unsupported }
    func uploadFile(to reservation: UploadReservation, fileURL: URL) async throws { throw APIError.unsupported }
}
