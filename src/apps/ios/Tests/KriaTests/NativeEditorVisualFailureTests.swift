import XCTest
@testable import Kria

#if DEBUG
/// Failed Visuals in the editor's Visuals library: the tile explains the
/// failure without truncating away the next step, VoiceOver reads the whole
/// caption, and transient failures retry on their own on a budget that lives
/// on the editor session rather than the panel.
@MainActor final class NativeEditorVisualFailureTests: XCTestCase {
    private static let t0 = Date(timeIntervalSince1970: 1_758_600_000)
    private static let transientDetail = "Kria temporarily couldn't analyze this file. Try again."
    private static let unreadableDetail = "Kria couldn't read this file. Export it as JPG, PNG, WebP, HEIC, HEIF, MP4, or MOV."

    private func visual(
        _ id: String = "asset-1",
        status: String = "failed",
        code: String? = VisualAutoRetryScheduler.retryableErrorCode,
        detail: String? = NativeEditorVisualFailureTests.transientDetail,
        retryable: Bool? = true,
        filename: String? = "photo.jpg"
    ) -> CreationVisual {
        CreationVisual(id: id, kind: "image", status: status, sourceFilename: filename, displayURL: nil, previewURL: nil,
                       retryable: retryable, errorCode: code, errorDetail: detail)
    }
    private func unreadable(_ id: String = "asset-2") -> CreationVisual {
        visual(id, code: "analysis_unreadable", detail: Self.unreadableDetail, retryable: false)
    }
    /// What the pool reports once analysis restarted (queued, shown as uploaded).
    private func restarted(_ id: String = "asset-1") -> CreationVisual {
        visual(id, status: "uploaded", code: nil, detail: nil, retryable: false)
    }

    private func loadedSession(_ configure: (EditorCommitSpy) -> Void) async -> (NativeEditorSession, EditorCommitSpy) {
        let draft = NativeEditorUITestFixtures.allLanes
        let api = EditorCommitSpy(draftSnapshot: DraftSnapshot(
            draftID: "d", itemID: "item", variantKey: "variant", draftRevision: 1,
            snapshotHash: "h", etag: "e", baseJobID: UUID().uuidString, baseGenerationID: "g1",
            snapshot: draft.serverSnapshot, canUndo: false, createdAt: .now), authoritativeVariant: [
                "editor_capabilities": .object(["visual_blocks": .bool(true)])
            ])
        configure(api)
        let session = NativeEditorSession()
        await session.load(api: api, threadID: UUID())
        XCTAssertEqual(session.visualItemID, "item")
        return (session, api)
    }

    // MARK: Tile caption

    func testTileKeepsTheNextStepApartFromATruncatableExplanation() {
        XCTAssertEqual(visual().statusCaptionParts(), .init(explanation: Self.transientDetail, nextStep: nil),
                       "a retryable failure's next step is its Retry button")
        XCTAssertEqual(visual().statusCaptionParts(retryingAutomatically: true),
                       .init(explanation: "Kria temporarily couldn't analyze this file.", nextStep: "Retrying automatically…"))
        XCTAssertEqual(unreadable().statusCaptionParts(), .init(explanation: Self.unreadableDetail, nextStep: "Choose it again."))
        XCTAssertEqual(unreadable().statusCaptionParts(retryingAutomatically: true), unreadable().statusCaptionParts(),
                       "a failure the server won't retry never claims to retry")
        XCTAssertEqual(visual(detail: nil, retryable: false).statusCaptionParts(), .init(explanation: "Failed", nextStep: "Choose it again."))
        XCTAssertEqual(visual(detail: " \n", retryable: nil).statusCaptionParts(), .init(explanation: "Failed", nextStep: nil))
        XCTAssertEqual(restarted().statusCaptionParts(retryingAutomatically: true), .init(explanation: "Uploaded, waiting to be analyzed", nextStep: nil))
    }

    func testOneLineCaptionIsTheTileCaptionJoined() {
        let assets = [visual(), visual(detail: nil), unreadable(), visual(detail: nil, retryable: false), restarted()]
        for asset in assets {
            for retrying in [false, true] {
                let parts = asset.statusCaptionParts(retryingAutomatically: retrying)
                let line = asset.statusCaption(retryingAutomatically: retrying)
                guard let nextStep = parts.nextStep else {
                    XCTAssertEqual(line, parts.explanation)
                    continue
                }
                XCTAssertTrue(line.hasPrefix(parts.explanation), line)
                XCTAssertTrue(line.hasSuffix(" " + nextStep), line)
            }
        }
        XCTAssertEqual(visual(detail: nil, retryable: false).statusCaption(), "Failed. Choose it again.")
    }

    /// KRI-1949: every reason `visual_library_placement` gives, and the phone's own ``prepare_failed``.
    func testAVisualThatWasNotPlacedGetsOnlyAButtonThatHelpsIt() {
        for reason in ["no_match", "no_speech", "timing_unavailable", "occupied"] {
            XCTAssertEqual(NativeVisualPanel.nextStep(reason), .chooseTime, reason)
        }
        XCTAssertEqual(NativeVisualPanel.nextStep("prepare_failed"), .tryAgain)
        for reason in ["full", "already_placed", "unavailable"] {
            XCTAssertNil(NativeVisualPanel.nextStep(reason), reason)
        }
    }

    /// The line over the buttons offers no more than they do.
    func testWhenNothingWasAddedTheLineOffersOnlyWhatHelps() {
        XCTAssertEqual(NativeVisualPanel.nothingAdded(["no_match", "occupied"]), "Nothing was added. Choose a time for each visual.")
        XCTAssertEqual(NativeVisualPanel.nothingAdded(["no_match", "prepare_failed"]),
                       "Couldn’t place these visuals. Try again or choose a time.")
        XCTAssertEqual(NativeVisualPanel.nothingAdded(["full"]), "The video is full.")
        XCTAssertEqual(NativeVisualPanel.nothingAdded(["already_placed", "full"]), "Already in video · The video is full.")
    }

    func testTileAccessibilityLabelReadsTheWholeCaption() {
        XCTAssertEqual(NativeVisualPanel.assetAccessibilityLabel(visual(status: "ready", code: nil, detail: nil, retryable: false),
                                                                 retryingAutomatically: false), "photo.jpg")
        XCTAssertEqual(NativeVisualPanel.assetAccessibilityLabel(unreadable(), retryingAutomatically: false),
                       "photo.jpg, " + Self.unreadableDetail + " Choose it again.")
        XCTAssertEqual(NativeVisualPanel.assetAccessibilityLabel(visual(), retryingAutomatically: true),
                       "photo.jpg, Kria temporarily couldn't analyze this file. Retrying automatically…")
        XCTAssertEqual(NativeVisualPanel.assetAccessibilityLabel(visual(status: "analyzing", code: nil, detail: nil, retryable: false, filename: nil),
                                                                 retryingAutomatically: false), "Visual, Analyzing…")
    }

    // MARK: Polling

    func testSchedulerKeepsAPollAliveUntilATransientFailureSpendsItsBudget() {
        var scheduler = VisualAutoRetryScheduler()
        let failed = visual()
        XCTAssertTrue(scheduler.needsObservation(of: failed), "a failure no poll has seen yet still needs one to schedule its first attempt")
        XCTAssertFalse(scheduler.needsObservation(of: unreadable()))
        XCTAssertFalse(scheduler.needsObservation(of: visual(code: "analysis_timed_out")), "other retryable codes stay a manual decision")
        XCTAssertFalse(scheduler.needsObservation(of: visual(status: "ready", code: nil, detail: nil, retryable: false)))

        var now = Self.t0
        for delay in VisualAutoRetryScheduler.delays {
            XCTAssertEqual(scheduler.observe([failed], now: now), [])
            XCTAssertTrue(scheduler.needsObservation(of: failed), "scheduled")
            now += delay
            XCTAssertEqual(scheduler.observe([failed], now: now), ["asset-1"])
            XCTAssertTrue(scheduler.needsObservation(of: failed), "in flight")
            scheduler.recordAttempt(assetID: "asset-1", result: nil, now: now)
        }
        XCTAssertEqual(scheduler.attempts(for: "asset-1"), VisualAutoRetryScheduler.maximumAttempts)
        XCTAssertFalse(scheduler.needsObservation(of: failed))
        XCTAssertEqual(scheduler.observe([failed], now: now + 3600), [])
    }

    func testPanelKeepsPollingWhileAnalysisRestartsAndStopsOnSettledAssets() async {
        let (session, api) = await loadedSession { _ in }
        for status in ["uploaded", "queued", "analyzing"] {
            api.visualPool = [visual(status: status, code: nil, detail: nil, retryable: false)]
            let loaded = await session.refreshVisualLibrary()
            XCTAssertTrue(loaded)
            XCTAssertTrue(session.visualLibraryNeedsPolling, "\(status): a fresh upload or a reanalyze must be followed to its outcome")
        }
        for settled in [visual(status: "ready", code: nil, detail: nil, retryable: false), unreadable(),
                        visual(code: "analysis_timed_out", detail: "Kria took too long to analyze this file. Try again.")] {
            api.visualPool = [settled]
            let loaded = await session.refreshVisualLibrary()
            XCTAssertTrue(loaded)
            XCTAssertFalse(session.visualLibraryNeedsPolling, settled.errorCode ?? settled.status)
        }
        api.visualPool = [visual()]
        let loadedFailure = await session.refreshVisualLibrary()
        XCTAssertTrue(loadedFailure)
        XCTAssertTrue(session.visualLibraryNeedsPolling, "a transient failure first seen outside the poll still gets its automatic retry")
        api.visualPool = nil
        let loadedNothing = await session.refreshVisualLibrary()
        XCTAssertFalse(loadedNothing, "a failed load isn't a snapshot to retry from")
    }

    // MARK: Automatic retry in the editor

    func testEditorRetriesATransientFailureOnItsOwnWithinOneSessionBudget() async {
        let (session, api) = await loadedSession { api in
            api.visualPool = [self.visual(), self.unreadable()]
            // The server's dispatch fails the same way again, synchronously.
            api.retryVisualResults["asset-1"] = self.visual()
        }
        var now = Self.t0
        session.visualAutoRetryClock = { now }

        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, [], "the first attempt waits 10 s")
        XCTAssertTrue(session.visualAutoRetry.isRetryPending("asset-1"))
        XCTAssertFalse(session.visualAutoRetry.isRetryPending("asset-2"), "a non-retryable failure is never retried automatically")
        XCTAssertTrue(session.visualLibraryNeedsPolling)

        now += 9
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, [])
        now += 1
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1"])

        now += 19
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs.count, 1)
        now += 1
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs.count, 2)
        now += 40
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1", "asset-1", "asset-1"])

        // The budget is the session's: a later poll (the panel reopened) doesn't start another round.
        now += 3600
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs.count, VisualAutoRetryScheduler.maximumAttempts)
        XCTAssertFalse(session.visualAutoRetry.isRetryPending("asset-1"))
        XCTAssertFalse(session.visualLibraryNeedsPolling, "a spent budget stops the poll; the tile keeps its Retry button")
        XCTAssertEqual(session.visualLibrary.first?.statusCaptionParts(retryingAutomatically: false).explanation, Self.transientDetail)
    }

    func testManualRetryCancelsThePendingAutomaticAttempt() async {
        let (session, api) = await loadedSession { api in
            api.visualPool = [self.visual()]
            api.retryVisualResults["asset-1"] = self.restarted()
        }
        var now = Self.t0
        session.visualAutoRetryClock = { now }
        await session.pollVisualLibrary()
        XCTAssertTrue(session.visualAutoRetry.isRetryPending("asset-1"))

        api.visualPool = [restarted()]
        await session.retryLibraryVisual("asset-1")
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1"])
        XCTAssertFalse(session.visualAutoRetry.isRetryPending("asset-1"))
        XCTAssertTrue(session.visualLibraryNeedsPolling, "the panel follows the manual retry to its outcome")

        now += 10
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1"], "the cancelled automatic attempt never fires")
    }

    func testRetryTapWhileAnAutomaticAttemptIsOnTheWireSendsNothing() async {
        let (session, api) = await loadedSession { api in
            api.visualPool = [self.visual()]
            api.retryVisualResults["asset-1"] = self.restarted()
        }
        var now = Self.t0
        session.visualAutoRetryClock = { now }
        await session.pollVisualLibrary()
        now += 10
        api.suspendNextRetryVisual = true
        let poll = Task { await session.pollVisualLibrary() }
        for _ in 0..<100 where !api.retryVisualIsSuspended {
            try? await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertTrue(api.retryVisualIsSuspended, "the automatic reanalyze did not reach the wire in time")
        XCTAssertFalse(session.visualAutoRetry.canRetryManually("asset-1"), "the tile's Retry button is disabled")

        await session.retryLibraryVisual("asset-1")
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1"], "a tap during the automatic request sends no duplicate")
        XCTAssertNil(session.visualError)

        api.visualPool = [restarted()]
        api.resumeRetryVisual()
        await poll.value
        XCTAssertTrue(session.visualAutoRetry.canRetryManually("asset-1"))
        XCTAssertEqual(session.visualLibrary.first?.status, "uploaded")
    }

    func testManualRetryLeavesTheAutomaticBudgetWhole() async {
        let (session, api) = await loadedSession { api in
            api.visualPool = [self.visual()]
            api.retryVisualResults["asset-1"] = self.visual()
        }
        var now = Self.t0
        session.visualAutoRetryClock = { now }
        await session.retryLibraryVisual("asset-1")
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1"])
        XCTAssertEqual(session.visualAutoRetry.attempts(for: "asset-1"), 0)
        XCTAssertTrue(session.visualAutoRetry.isRetryPending("asset-1"), "the same transient failure schedules the first automatic attempt")

        now += 10
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs, ["asset-1", "asset-1"])
        XCTAssertEqual(session.visualAutoRetry.attempts(for: "asset-1"), 1)
    }

    func testAutomaticRetryThatCannotReachTheServerStillSpendsBudget() async {
        let (session, api) = await loadedSession { api in api.visualPool = [self.visual()] }
        var now = Self.t0
        session.visualAutoRetryClock = { now }
        for delay in VisualAutoRetryScheduler.delays {
            await session.pollVisualLibrary()
            now += delay
            await session.pollVisualLibrary()
        }
        await session.pollVisualLibrary()
        XCTAssertEqual(api.retriedVisualIDs.count, VisualAutoRetryScheduler.maximumAttempts, "a dead network can't turn into a retry loop")
        XCTAssertFalse(session.visualLibraryNeedsPolling)
    }

    // MARK: KRI-1889 two reads of her Visuals at once
    //
    // Failure modes, written before the code:
    // 1. A slow older read lands after a newer list (a read, or a replaced picture) and is stored over it.
    //    (The replaced picture: `NativeEditorSessionTests.testAPictureReplacedWhileAnOlderListIsOnTheWireStaysReady`.)
    // 2. A read asked for during another read is dropped, so the list stays one change behind.
    // 3. Many asks during one read become many reads, or reads that never stop (nothing else bounds them).
    // 4. A file an older list made the preview skip is never tried again: "couldn't load" until Save or reopen.
    //    (`NativeEditorSessionTests.testASceneFileAnOlderListLackedPlaysOnceANewerListHasIt`.)
    // 5. The edit changes to another item during a read, and the earlier item's list is stored.
    // 6. The first read fails, the next one succeeds, and the failure banner stays.
    // 7. The busy flag drops between two reads of one chain, or a waiting caller gets the older read's answer.

    private func ready(_ id: String) -> CreationVisual { visual(id, status: "ready", code: nil, detail: nil, retryable: false) }

    /// Waits until read number `call` reached the spy and is held there (`suspendNextVisuals`).
    private func heldRead(_ api: EditorCommitSpy, call: Int) async -> Bool {
        for _ in 0..<1_000 where !(api.visualsCallCount >= call && api.visualsIsSuspended) {
            try? await Task.sleep(for: .milliseconds(10))
        }
        return api.visualsCallCount >= call && api.visualsIsSuspended
    }

    /// Lets the tasks just started reach the session before the test goes on.
    private func settle() async { for _ in 0..<20 { await Task.yield() } }

    func testAReadAskedForDuringASlowReadStillHappensAndItsNewerListIsKept() async {
        let (session, api) = await loadedSession { api in api.visualPool = [self.ready("before")] }
        await settle()
        let reads = api.visualsCallCount
        api.suspendNextVisuals = true
        let slow = Task { await session.refreshVisualLibrary() }
        let held = await heldRead(api, call: reads + 1)
        XCTAssertTrue(held, "the first read reached the server")
        api.visualPool = [ready("after")]
        let asked = Task { await session.refreshVisualLibrary() }
        await settle()
        api.resumeVisuals()
        let slowStored = await slow.value, askedStored = await asked.value
        XCTAssertEqual(session.visualLibrary.map(\.id), ["after"], "the list asked for last is the one kept")
        XCTAssertEqual(api.visualsCallCount - reads, 2, "the ask during the read is read once, after it")
        XCTAssertTrue(askedStored, "the caller that asked during the read gets the newer list's answer")
        XCTAssertTrue(slowStored)
    }

    /// Failure mode 3, the critical one: a read loop drains data and battery without a word, and nothing else stops it.
    func testTenAsksDuringOneReadAreReadOnceMoreAndThenNothing() async {
        let (session, api) = await loadedSession { api in api.visualPool = [self.ready("before")] }
        await settle()
        let reads = api.visualsCallCount
        api.suspendNextVisuals = true
        let slow = Task { await session.refreshVisualLibrary() }
        let held = await heldRead(api, call: reads + 1)
        XCTAssertTrue(held)
        api.visualPool = [ready("after")]
        let asks = (0..<10).map { _ in Task { await session.refreshVisualLibrary(quiet: true) } }
        await settle()
        XCTAssertEqual(api.visualsCallCount - reads, 1, "nothing more goes out while the read is out")
        api.resumeVisuals()
        _ = await slow.value
        for ask in asks {
            let stored = await ask.value
            XCTAssertTrue(stored, "every ask gets the newer list's answer")
        }
        try? await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(api.visualsCallCount - reads, 2, "ten asks during one read are one more read, and never a loop")
        XCTAssertFalse(session.visualLibraryLoading)
        XCTAssertEqual(session.visualLibrary.map(\.id), ["after"])
    }

    /// Failure modes 6 and 7.
    func testAFailedReadFollowedByAGoodOneLeavesNoErrorAndStaysBusyUntilTheLastRead() async {
        let (session, api) = await loadedSession { _ in }
        await settle()
        let reads = api.visualsCallCount
        api.suspendNextVisuals = true
        let slow = Task { await session.refreshVisualLibrary() }
        let held = await heldRead(api, call: reads + 1)
        XCTAssertTrue(held, "the first read reached the server, which has no list to give yet")
        api.visualPool = [ready("after")]
        let asked = Task { await session.refreshVisualLibrary() }
        await settle()
        api.suspendNextVisuals = true
        api.resumeVisuals()
        let followUpHeld = await heldRead(api, call: reads + 2)
        XCTAssertTrue(followUpHeld, "the ask during the failed read is read after it")
        XCTAssertTrue(session.visualLibraryLoading, "busy across the whole chain: the scene-kind waits rely on it")
        api.resumeVisuals()
        let slowStored = await slow.value, askedStored = await asked.value
        XCTAssertTrue(slowStored, "the first caller gets the newest read's answer, not its own failure")
        XCTAssertTrue(askedStored)
        XCTAssertNil(session.visualError, "no failure banner is left from the older read")
        XCTAssertFalse(session.visualLibraryLoading)
        XCTAssertEqual(session.visualLibrary.map(\.id), ["after"])
    }

    /// Failure mode 5.
    func testAListReadForAnEarlierItemIsNeverStored() async {
        let (session, api) = await loadedSession { api in api.visualPool = [self.ready("before")] }
        await settle()
        let reads = api.visualsCallCount
        api.visualPool = [ready("earlier-item")]
        api.suspendNextVisuals = true
        let slow = Task { await session.refreshVisualLibrary() }
        let held = await heldRead(api, call: reads + 1)
        XCTAssertTrue(held)
        let draft = NativeEditorUITestFixtures.allLanes
        api.draftSnapshot = DraftSnapshot(draftID: "d2", itemID: "item-2", variantKey: "variant", draftRevision: 1,
            snapshotHash: "h", etag: "e", baseJobID: UUID().uuidString, baseGenerationID: "g1",
            snapshot: draft.serverSnapshot, canUndo: false, createdAt: .now)
        api.visualPool = [ready("later-item")]
        let reopen = Task { await session.load(api: api, threadID: UUID()) }
        let switched = await waitForItem(session, "item-2")
        XCTAssertTrue(switched, "setup: the editor moved to the other item")
        api.resumeVisuals()
        _ = await slow.value
        await reopen.value
        XCTAssertFalse(session.visualLibrary.contains { $0.id == "earlier-item" }, "the earlier item's list is never stored")
    }

    private func waitForItem(_ session: NativeEditorSession, _ item: String) async -> Bool {
        for _ in 0..<1_000 where session.visualItemID != item { try? await Task.sleep(for: .milliseconds(10)) }
        return session.visualItemID == item
    }
}
#endif
