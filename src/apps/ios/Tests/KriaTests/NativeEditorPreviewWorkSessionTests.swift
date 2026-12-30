import AVFoundation
import XCTest
@testable import Kria

@MainActor final class NativeEditorPreviewWorkSessionTests: XCTestCase {
    override func tearDown() { NativeEditorURLProtocol.handler = nil; super.tearDown() }

    func testUntrustedInitialSeedCannotBecomeAnAdmittedSourcePreview() throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), initialPlaybackURL: file, trustsInitialPlaybackURL: false)
        session.beginPreviewPresentation()
        XCTAssertFalse(session.canDisplayCurrentPlayer)
        XCTAssertNil(session.admissiblePreviewDisplayTicket)
        if let player = session.player { session.previewFrameWasShown(player: player, ticket: nil) }
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertFalse(session.isPreparingCurrentPreview)
    }

    func testReadyCompositionStillWaitsForTheOwnedSurfaceAdmissionCallback() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        await session.prepareFixtureSourcePreview(url: file)
        XCTAssertEqual(session.sourcePreviewState, .ready)
        XCTAssertTrue(session.isPreparingCurrentPreview)
        let player = try XCTUnwrap(session.player)
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        for _ in 0..<100 where player.currentItem?.status != .readyToPlay {
            try await Task.sleep(for: .milliseconds(20))
        }
        XCTAssertEqual(player.currentItem?.status, .readyToPlay)
        // This is the surface boundary callback, not proof of an inspected native image.
        session.previewFrameWasShown(player: player, ticket: ticket)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertNil(session.previousPreviewPresentation)
    }

    /// KRI-1910: what the scene UI test waits for before it compares pictures. Ways it could say yes too early, written
    /// before the code: the preview is built but its frame was not shown; an edit was made and the picture is still the
    /// one before it; the wait for the frame was given up (`testRetainedPreviewRetiresWithinTheBoundWhenNoFrameReportArrives`).
    func testThePreviewShowsTheCurrentEditOnlyAfterThatEditsOwnFrame() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        XCTAssertFalse(session.previewShowsCurrentEdit)
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        XCTAssertFalse(session.previewShowsCurrentEdit, "built, not shown")
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        XCTAssertTrue(session.previewFrameWasShown(player: try XCTUnwrap(session.player), ticket: ticket))
        XCTAssertTrue(session.previewShowsCurrentEdit)

        session.stageSceneSegmentFixtureDrafts()
        XCTAssertFalse(session.previewShowsCurrentEdit, "from the moment the scenes are in the edit the picture is the one before them")
    }

    func testSameTargetReloadInvalidatesDelayedWorkAndItsStaleCleanup() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        let oldLifetime = session.editorLifetimeID
        let oldBuild = Task { await session.prepareFixtureSourcePreview(url: file, delayedLoad: true) }
        for _ in 0..<50 where !session.isPreparingCurrentPreview { await Task.yield() }
        XCTAssertTrue(session.isPreparingCurrentPreview)
        NativeEditorURLProtocol.handler = { _ in (404, Data("{}".utf8)) }
        await session.load(project: PreviewFixtures.editorProject, api: NativeEditorTestSupport.api())
        XCTAssertGreaterThan(session.editorLifetimeID, oldLifetime)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        let replacementState = session.sourcePreviewState
        let replacementLoadState = session.loadState
        let compileCount = session.sourcePreviewCompileCount
        await oldBuild.value
        XCTAssertEqual(session.sourcePreviewState, replacementState)
        XCTAssertEqual(session.loadState, replacementLoadState)
        XCTAssertEqual(session.sourcePreviewCompileCount, compileCount)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertNil(session.admissiblePreviewDisplayTicket)
    }

    func testDismissalCannotBeUndoneByDelayedPreparation() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        let build = Task { await session.prepareFixtureSourcePreview(url: file, delayedLoad: true) }
        await Task.yield()
        session.endPreviewPresentation()
        await build.value
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertNil(session.previousPreviewPresentation)
    }
    private func session(retainingAdmittedPreviewOf file: URL,
                         previewFrameRenderer: @escaping NativePreviewFrameRenderer = NativePreviewImageRequest.render) async throws -> NativeEditorSession {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), previewFrameRenderer: previewFrameRenderer)
        session.beginPreviewPresentation()
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        XCTAssertTrue(session.previewFrameWasShown(player: try XCTUnwrap(session.player), ticket: ticket))
        session.retainAdmittedPreview()
        return session
    }

    private func waitForReadyItem(of session: NativeEditorSession) async throws {
        for _ in 0..<250 where session.player?.currentItem?.status != .readyToPlay {
            try await Task.sleep(for: .milliseconds(20))
        }
        XCTAssertEqual(session.player?.currentItem?.status, .readyToPlay)
    }

    func testRetainedHandoffThatMissesItsPrerollFallsBackToThePlainSwapAndStaysPlayable() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = try await session(retainingAdmittedPreviewOf: file)
        defer { session.endPreviewPresentation() }
        let retainedPlayer = try XCTUnwrap(session.player)
        // A real miss (timeout or failed seek) leaves the item on the warm-up's player (KRI-1404).
        var missedHolder: AVPlayer?
        session.prerolledPlayerProvider = { item, _ in
            let holder = AVPlayer(playerItem: item)
            missedHolder = holder
            return NativeEditorSession.WarmedLivePlayer(player: holder, isPrerolled: false)
        }

        await session.prepareFixtureSourcePreview(url: file)

        XCTAssertEqual(session.sourcePreviewState, .ready, "A preroll miss is not a preview failure")
        XCTAssertTrue(session.canDisplayCurrentPlayer)
        XCTAssertNotEqual(session.previousPreviewPresentation?.status, .failed)
        XCTAssertFalse(session.player === retainedPlayer, "The plain swap installs the new composition")
        XCTAssertTrue(session.player === missedHolder, "The plain swap runs on the player already holding the item")
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying, "Play must start the live preview")
        makeThePlayerDraw(session)
        try await waitForReadyItem(of: session)
        try await reportUntilShown(session)
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        session.pausePlayback()
    }

    /// KRI-1404: two TestFlight 1977 aborts on 2026-11-13, both `-[AVPlayerItem _attachToPlayer:]` under
    /// `-[AVPlayer initWithPlayerItem:]` while another player was still in `RemoveFromPlayQueue`.
    ///
    /// Ways the editor can hand one live item to two players (written before the fix):
    /// 1. The finished video plays, the warm-up attaches the live item to its own player, the creator pauses or
    ///    scrubs meanwhile, the warm player is dropped with `replaceCurrentItem(with: nil)` and the plain swap
    ///    calls `AVPlayer(playerItem:)` on the same item. That detach is asynchronous, so the attach throws.
    /// 2. The warm-up takes longer than its ~2 s budget (a long, many-cut Talking edit on an older phone) and
    ///    detaches the item itself before the plain swap re-attaches it.
    /// 3. A retained preview drifts past the hand-off limit and the corrective seek misses: same detach + attach.
    /// What must still hold afterwards: one player only (no second audio track left playing), the live preview
    /// installed and playable, and a stale warm-up (the document changed meanwhile) still discarded.
    /// This test drives case 1 through the production warm-up; the other two share its swap.
    func testPausingWhileTheLivePreviewWarmsOverTheFinishedVideoDoesNotAttachItsItemTwice() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), trustsInitialPlaybackURL: true)
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        session.installFinishedRenderPlayer(url: file)
        try await waitForReadyItem(of: session)
        let finishedPlayer = try XCTUnwrap(session.player)
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying, "The finished video plays while the live preview builds")

        let productionWarmUp = session.prerolledPlayerProvider
        var warmUps = 0
        session.prerolledPlayerProvider = { item, time in
            warmUps += 1
            let warmed = await productionWarmUp(item, time)
            session.pausePlayback()  // the creator pauses while the live item warms
            return warmed
        }

        await session.prepareFixtureSourcePreview(url: file)

        XCTAssertEqual(warmUps, 1, "The live preview must have been warmed over the playing finished video")
        XCTAssertEqual(session.sourcePreviewState, .ready)
        XCTAssertFalse(session.isPlaying, "The pause is kept")
        let livePlayer = try XCTUnwrap(session.player)
        XCTAssertFalse(livePlayer === finishedPlayer, "The live preview replaced the finished video")
        XCTAssertEqual(finishedPlayer.rate, 0, "The finished video is stopped, so it cannot be heard under the live preview")
        try await waitForReadyItem(of: session)
        // Its frame stays on the canvas until the live preview has a picture (KRI-1927).
        let detached = await until { finishedPlayer.currentItem == nil }
        XCTAssertTrue(detached, "Its player is detached once the live preview's picture is there")
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying, "Play starts the live preview")
        session.pausePlayback()
    }

    func testRetainedPreviewRetiresWithinTheBoundWhenNoFrameReportArrives() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        // No still either: a paused preview's own still is a frame report too (KRI-1910).
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }

        await session.prepareFixtureSourcePreview(url: file)
        XCTAssertEqual(session.previousPreviewPresentation?.status, .updating,
                       "The previous picture still covers the candidate until its frame or the bound")

        var retired = false
        for _ in 0..<200 where !retired {
            try await Task.sleep(for: .milliseconds(20))
            retired = session.previousPreviewPresentation == nil
        }
        XCTAssertTrue(retired, "The live preview must become visible within the bound")
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertFalse(session.previewShowsCurrentEdit, "nothing is pending any more, yet no frame of this preview was reported")
        XCTAssertTrue(session.canDisplayCurrentPlayer)
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying)
        session.pausePlayback()
    }

    /// #2221's bound only started once the live item was ready. A rebuild stuck before that left
    /// "Updating preview" over the old frame for good, with no Retry.
    func testRetainedPreviewOffersRetryWhenTheUpdateIsStuckBeforeItsItemIsReady() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = try await session(retainingAdmittedPreviewOf: file)
        defer { session.endPreviewPresentation() }
        session.retainedPreviewPreparationBound = .milliseconds(50)

        let stuck = Task { await session.prepareFixtureSourcePreview(url: file, delayedLoad: true) }
        for _ in 0..<50 where session.sourcePreviewState != .preparing { await Task.yield() }
        XCTAssertEqual(session.previousPreviewPresentation?.status, .updating)

        var offersRetry = false
        for _ in 0..<20 where !offersRetry {
            try await Task.sleep(for: .milliseconds(20))
            offersRetry = session.previousPreviewPresentation.map { $0.status != .updating } ?? false
        }
        XCTAssertTrue(offersRetry, "past the bound the old frame must offer Retry instead of updating forever")
        XCTAssertEqual(session.sourcePreviewState, .preparing, "checked before the slow build lands")
        await stuck.value
        XCTAssertEqual(session.sourcePreviewState, .ready, "a late build still takes over")
    }

    func testRejectedFrameReportIsNotConsumedAndTheMatchingReportStillAdmits() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let asked = await until { stills.count == 2 }
        XCTAssertTrue(asked)
        let player = try XCTUnwrap(session.player)
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)

        XCTAssertFalse(session.previewFrameWasShown(player: player, ticket: nil), "A report without the current ticket is rejected")
        XCTAssertNotNil(session.previousPreviewPresentation)
        stills.finish(at: 1)
        try await reportUntilShown(session)
        XCTAssertEqual(session.admissiblePreviewDisplayTicket, ticket)
        XCTAssertNil(session.previousPreviewPresentation)
    }

    // MARK: A frame of the new video, not the old video's ready flag (KRI-1910)

    /// The canvas hands the rebuilt preview's player to the `AVPlayerLayer` that was showing the video before it, and
    /// that layer's `isReadyForDisplay` can still be true for the old one. PR #2894's second CI run waited for "the
    /// preview shows this edit" and photographed her take (distance 1.557 of the 15 a scene must differ by).
    ///
    /// Ways the hand-off can fail, written before the fix:
    /// 1. The old video's ready report arrives after the swap: the old picture is retired, or `previewShowsCurrentEdit`
    ///    says yes, before the new video has drawn anything. With the old picture kept on top, without it, and playing.
    /// 2. A picture of the old video that was still being drawn at the swap vouches for the new one.
    /// 3. The new video's frame is there and nobody notices: the layer reported before it, never reports, or the item
    ///    only becomes ready to play after its still.
    /// 4. The new video's still cannot be drawn: a working preview turns into a failed one, or the wait never ends.
    /// 5. A drag starts before the still lands and cancels it: the old picture covers the whole drag.
    /// 6. A pause comes before the first played frame: nothing is left to vouch for the new video.
    /// 7. The first video of a canvas, whose layer never showed another one, starts to wait for more than its layer.
    ///    (`testReadyCompositionStillWaitsForTheOwnedSurfaceAdmissionCallback` keeps that one.)
    /// 8. While playing, a frame the compositor drew counts before it is on the layer.
    /// 9. The old video's ready report is never taken back: a frame of the new video and some time make it count.
    ///    (`NativeEditorPlayerLayerTests` keeps the canvas from sending such a report at all.)
    func testTheOldVideosReadyReportAfterASwapNeverRetiresTheOldPicture() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        let oldPlayer = try XCTUnwrap(session.player)

        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let newPlayer = try XCTUnwrap(session.player)
        XCTAssertFalse(newPlayer === oldPlayer, "the edit swapped the video")
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)

        // What the layer says right after the swap: ready, for the new player and the new ticket.
        XCTAssertFalse(session.previewFrameWasShown(player: newPlayer, ticket: ticket), "ready is not a frame of the new video")
        XCTAssertEqual(session.previousPreviewPresentation?.status, .updating, "the old picture stays, labelled")
        XCTAssertFalse(session.previewShowsCurrentEdit)
        XCTAssertTrue(session.isPreparingCurrentPreview)

        // The old video's own still, asked for before the swap, lands now.
        let bothAsked = await until { stills.count == 2 }
        XCTAssertTrue(bothAsked, "one still per video: \(stills.count)")
        stills.finish(at: 0)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertFalse(session.previewShowsCurrentEdit, "a picture of the old video says nothing about the new one")
        XCTAssertFalse(session.previewFrameWasShown(player: newPlayer, ticket: ticket))

        stills.finish(at: 1)
        let shown = await until { session.previewShowsCurrentEdit }
        XCTAssertTrue(shown, "the new video's own still is the picture on screen")
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertNotNil(session.scrubPreviewFrame)
    }

    /// 1 without a kept picture, the way the scene UI test gets there: an edit the preview cannot take in place.
    func testTheOldVideosReadyReportAfterASwapIsNotTheEditsPictureWithoutAKeptOneEither() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), previewFrameRenderer: stills.render)
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation(); stills.failAll() }
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let oldPlayer = try XCTUnwrap(session.player)
        XCTAssertTrue(session.previewFrameWasShown(player: oldPlayer, ticket: session.admissiblePreviewDisplayTicket))
        XCTAssertTrue(session.previewShowsCurrentEdit)

        session.setClipTiming(clipID: try XCTUnwrap(session.timelineClips.first?.id), durationS: 1.2)
        let swapped = await until { session.player !== oldPlayer && session.admissiblePreviewDisplayTicket != nil }
        XCTAssertTrue(swapped, "a new clip length rebuilds the preview")
        try await waitForReadyItem(of: session)
        let newPlayer = try XCTUnwrap(session.player)
        XCTAssertNil(session.previousPreviewPresentation, "nothing covers this swap")
        XCTAssertFalse(session.previewFrameWasShown(player: newPlayer, ticket: session.admissiblePreviewDisplayTicket))
        XCTAssertFalse(session.previewShowsCurrentEdit)

        let asked = await until { stills.count == 2 }
        XCTAssertTrue(asked)
        stills.finish(at: 1)
        let shown = await until { session.previewShowsCurrentEdit }
        XCTAssertTrue(shown)
    }

    /// 1 and 3 while playing: the new video's compositor has to have drawn a frame of its own.
    func testAPlayingSwapWaitsForAFrameTheNewVideoPlayed() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        let oldPlayer = try XCTUnwrap(session.player)
        // The four-second fixture must still be playing at the swap, so skip the warm-up's wait.
        session.prerolledPlayerProvider = { item, _ in .init(player: AVPlayer(playerItem: item), isPrerolled: false) }
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying)

        await session.prepareFixtureSourcePreview(url: file)
        XCTAssertTrue(session.isPlaying, "the swap happened while playing")
        let newPlayer = try XCTUnwrap(session.player)
        XCTAssertFalse(newPlayer === oldPlayer)
        XCTAssertFalse(session.previewFrameWasShown(player: newPlayer, ticket: session.admissiblePreviewDisplayTicket),
                       "ready is not a played frame")
        XCTAssertNotNil(session.previousPreviewPresentation)
        XCTAssertFalse(session.previewShowsCurrentEdit)

        makeThePlayerDraw(session)
        try await reportUntilShown(session)
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertTrue(session.isPlaying, "the hand-off keeps playing")
        session.pausePlayback()
    }

    /// 8 and 9: old ready report, a frame the new video's compositor drew, time passes, the layer never says "not ready".
    /// The kept picture goes at its bound and the edit is not called shown. The layer's own report then is enough.
    func testAnOldReadyReportThatIsNeverTakenBackCountsForNothing() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        session.prerolledPlayerProvider = { item, _ in .init(player: AVPlayer(playerItem: item), isPrerolled: false) }
        session.togglePlayback()
        await session.prepareFixtureSourcePreview(url: file)
        XCTAssertTrue(session.isPlaying, "the swap happened while playing")
        let player = try XCTUnwrap(session.player), ticket = session.admissiblePreviewDisplayTicket
        let start = player.currentTime().seconds
        let drawing = makeThePlayerDraw(session)
        var claimed = false
        let gaveUp = await until {
            claimed = claimed || session.previewFrameWasShown(player: player, ticket: ticket) || session.previewShowsCurrentEdit
            return claimed || (player.currentTime().seconds > start + 0.3 && !session.isPreparingCurrentPreview)
        }
        XCTAssertFalse(claimed, "drawn and waited for, but the layer only ever repeated the old video's report")
        XCTAssertTrue(gaveUp, "the bounded fallback still ends the wait")
        XCTAssertNil(session.previousPreviewPresentation, "and uncovers the new video")

        // Nothing draws any more, so what is accepted now is the frame from before.
        if let drawing { player.currentItem?.remove(drawing) }
        XCTAssertFalse(session.previewFrameWasShown(player: player, ticket: ticket, layerStartedEmpty: true),
                       "a frame is on the layer a moment after it is ready")
        let shown = await until { session.previewShowsCurrentEdit }
        XCTAssertTrue(shown, "the new video's own layer is ready")
        session.pausePlayback()
    }

    /// 3: the still lands before the item can play, and the layer never reports. 6: no played frame before a pause.
    func testTheNewVideosStillIsEnoughHoweverLateItsItemOrItsLayerIs() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        // A missed warm-up: the item is not ready to play yet when it is swapped in.
        session.prerolledPlayerProvider = { item, _ in .init(player: AVPlayer(playerItem: item), isPrerolled: false) }
        await session.prepareFixtureSourcePreview(url: file)
        session.togglePlayback()
        session.pausePlayback()
        // The play tap cancelled the swap's own still, so the pause has to ask for another one.
        let shown = await until {
            for index in stride(from: 1, to: stills.count, by: 1) { stills.finish(at: index) }
            return session.previewShowsCurrentEdit
        }
        XCTAssertTrue(shown, "a pause before the first played frame asks for the still again: \(stills.count)")
        XCTAssertNil(session.previousPreviewPresentation)
    }

    /// 3: the still lands while no canvas presents the preview. It is the picture on screen, so once one does, any ready
    /// report of its layer completes the hand-off.
    func testAStillThatLandsBeforeTheCanvasPresentsIsNotLost() async throws {
        let (session, stills) = try await pausedSwapWithoutACanvas()
        defer { session.endPreviewPresentation(); stills.failAll() }
        let drawn = await until {
            stills.finishAll()
            return session.scrubPreviewFrame != nil
        }
        XCTAssertTrue(drawn)
        XCTAssertFalse(session.previewShowsCurrentEdit, "nobody sees it yet")

        session.beginPreviewPresentation()
        let player = try XCTUnwrap(session.player), ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        XCTAssertTrue(session.previewFrameWasShown(player: player, ticket: ticket))
        XCTAssertTrue(session.previewShowsCurrentEdit)
    }

    /// The other order: the canvas and its layer are there first. Neither an old ready report (1) nor the new layer's own
    /// one is the edit's picture while the still is missing; the still then needs no further report.
    func testAStillThatLandsAfterTheCanvasPresentsCompletesTheHandOffItself() async throws {
        let (session, stills) = try await pausedSwapWithoutACanvas()
        defer { session.endPreviewPresentation(); stills.failAll() }
        session.beginPreviewPresentation()
        let player = try XCTUnwrap(session.player), ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        for startedEmpty in [false, true] {
            XCTAssertFalse(session.previewFrameWasShown(player: player, ticket: ticket, layerStartedEmpty: startedEmpty))
            XCTAssertFalse(session.previewShowsCurrentEdit, "ready without a frame of the edit, layer started empty: \(startedEmpty)")
        }
        XCTAssertNil(session.scrubPreviewFrame)

        let shown = await until {
            stills.finishAll()
            return session.previewShowsCurrentEdit
        }
        XCTAssertTrue(shown)
        XCTAssertNotNil(session.scrubPreviewFrame)
    }

    /// The paused live preview replaced the finished video, its still is held back, and no canvas presents it.
    /// Building the same live preview twice is no swap: without a retained picture the second build updates the item on
    /// screen in place and keeps its player.
    private func pausedSwapWithoutACanvas() async throws -> (NativeEditorSession, HeldStills) {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), previewFrameRenderer: stills.render)
        session.installFinishedRenderPlayer(url: file)
        try await waitForReadyItem(of: session)
        let finishedPlayer = try XCTUnwrap(session.player)
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        XCTAssertFalse(session.player === finishedPlayer, "the live preview replaced the finished video")
        return (session, stills)
    }

    /// 4: the preview itself is fine, only its still is not.
    func testAStillThatCannotBeDrawnEndsTheWaitWithoutFailingTheNewPreview() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let asked = await until { stills.count == 2 }
        XCTAssertTrue(asked)
        stills.fail(at: 1)
        let ended = await until { !session.isPreparingCurrentPreview }
        XCTAssertTrue(ended)
        XCTAssertEqual(session.sourcePreviewState, .ready)
        XCTAssertTrue(session.canDisplayCurrentPlayer)
        XCTAssertNil(session.previousPreviewPresentation, "the live preview becomes visible")
        XCTAssertFalse(session.previewShowsCurrentEdit, "no frame of it was seen")
        session.togglePlayback()
        makeThePlayerDraw(session)
        try await reportUntilShown(session)
        session.pausePlayback()
    }

    /// 5: a drag draws its frames from the new video, so the first one is as good as the still it cancelled.
    func testADragBeforeTheStillLandsShowsTheNewVideoAtOnce() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let stills = HeldStills()
        let session = try await session(retainingAdmittedPreviewOf: file, previewFrameRenderer: stills.render)
        defer { session.endPreviewPresentation(); stills.failAll() }
        await session.prepareFixtureSourcePreview(url: file)
        try await waitForReadyItem(of: session)
        let asked = await until { stills.count == 2 }
        XCTAssertTrue(asked)
        XCTAssertNotNil(session.previousPreviewPresentation)

        stills.drawsDragFrames = true
        session.scrub(to: 1)
        let shown = await until { session.previewShowsCurrentEdit }
        XCTAssertTrue(shown, "the frame under the finger is one of the new video")
        XCTAssertNil(session.previousPreviewPresentation)
    }

    /// Reports the way the canvas does: its layer says ready, and it offers that again until it is accepted.
    private func reportUntilShown(_ session: NativeEditorSession, file: StaticString = #filePath, line: UInt = #line) async throws {
        let player = try XCTUnwrap(session.player, file: file, line: line)
        let shown = await until {
            session.previewFrameWasShown(player: player, ticket: session.admissiblePreviewDisplayTicket, layerStartedEmpty: true)
                || session.previewShowsCurrentEdit
        }
        XCTAssertTrue(shown, "the new video never showed a frame of its own", file: file, line: line)
        XCTAssertTrue(session.previewShowsCurrentEdit, file: file, line: line)
    }

    /// There is no layer in a unit test; an output makes the player compose its frames the way a layer does.
    @discardableResult private func makeThePlayerDraw(_ session: NativeEditorSession) -> AVPlayerItemVideoOutput? {
        guard let player = session.player, let item = player.currentItem else { return nil }
        let output = AVPlayerItemVideoOutput(pixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
        player.isMuted = true
        item.add(output)
        return output
    }

    private func until(_ condition: @escaping @MainActor () -> Bool) async -> Bool {
        for _ in 0..<500 {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return condition()
    }
}

/// Paused pictures the test hands out itself, in the order the editor asked for them.
@MainActor private final class HeldStills {
    private struct Failure: Error {}
    private var waiting: [(time: CMTime, continuation: CheckedContinuation<NativePreviewFrame, Error>?)] = []
    /// A drag's frames are drawn at 640 on the long side, the exact still at 1280.
    var drawsDragFrames = false
    var count: Int { waiting.count }

    func render(_ generator: AVAssetImageGenerator, _ time: CMTime) async throws -> NativePreviewFrame {
        if max(generator.maximumSize.width, generator.maximumSize.height) <= 640 {
            guard drawsDragFrames else { throw Failure() }
            return Self.picture(at: time)
        }
        return try await withCheckedThrowingContinuation { waiting.append((time, $0)) }
    }
    func finish(at index: Int) {
        guard waiting.indices.contains(index), let continuation = waiting[index].continuation else { return }
        waiting[index].continuation = nil
        continuation.resume(returning: Self.picture(at: waiting[index].time))
    }
    func fail(at index: Int) {
        guard waiting.indices.contains(index), let continuation = waiting[index].continuation else { return }
        waiting[index].continuation = nil
        continuation.resume(throwing: Failure())
    }
    func finishAll() { waiting.indices.forEach { finish(at: $0) } }
    func failAll() { waiting.indices.forEach { fail(at: $0) } }

    private static func picture(at time: CMTime) -> NativePreviewFrame {
        let image = UIGraphicsImageRenderer(size: CGSize(width: 2, height: 2)).image { context in
            UIColor.red.setFill()
            context.fill(CGRect(x: 0, y: 0, width: 2, height: 2))
        }
        return NativePreviewFrame(image: image.cgImage!, actualTime: time)
    }
}
