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

    static func make() -> (ChatSendDispatcher, ChatDraftStore, FakeHeldUploads, FakeTurnAPI) {
        let defaults = defaults()
        let drafts = ChatDraftStore(defaults: defaults)
        let uploads = FakeHeldUploads()
        let api = FakeTurnAPI()
        return (ChatSendDispatcher(drafts: drafts, uploads: uploads, api: api, defaults: defaults), drafts, uploads, api)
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
final class FakeTurnAPI: KriaAPIClient, @unchecked Sendable {
    struct Post { let clientEventID: String; let expectedThreadRevision: Int; var outcomeContext: RequestOutcomeContext? = nil }
    var posts: [Post] = []
    var projectReads = 0
    var projectRevision = 7
    var conflictsBelow: Int?

    func submitTurn(threadID: UUID, request: SubmitTurnRequest) async throws -> TurnAccepted {
        posts.append(Post(clientEventID: request.clientEventID, expectedThreadRevision: request.expectedThreadRevision,
                          outcomeContext: request.outcomeContext))
        if let conflictsBelow, request.expectedThreadRevision < conflictsBelow { throw APIError.conflict }
        return TurnAccepted(turnID: "turn-\(posts.count)", threadRevision: request.expectedThreadRevision + 1, status: "running")
    }
    func project(threadID: UUID) async throws -> CreationThread {
        projectReads += 1
        let json = #"{"id":"\#(threadID.uuidString)","title":"t","status":"active","revision":\#(projectRevision),"runtime_version":2,"updated_at":"2026-09-10T10:00:00Z","state":{},"events":[]}"#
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
