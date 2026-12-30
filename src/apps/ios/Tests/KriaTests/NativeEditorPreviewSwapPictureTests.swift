import AVFoundation
import Combine
import SwiftUI
import XCTest
@testable import Kria

/// KRI-1927. On an iPhone 14 (TestFlight 2273) the editor's canvas went black for 0.2 s every time an edit rebuilt the preview:
/// while paused, and after Play was tapped during the rebuild. An edit the preview cannot take in place swaps in a new
/// player. In that same instant the session cleared the paused picture and emptied the player under it, so the old layer
/// that `NativeEditorPlayerLayerView` keeps for this moment had nothing left to show.
///
/// Ways the canvas can lose its picture at that swap, written before the fix:
/// 1. Paused on a drawn picture (a trim, a move): it goes before the new video's own is drawn. Black.
/// 2. Paused where the video played, so no picture was drawn: the old video goes. Black, then second 0 of the new video,
///    which is where a new player stands until it is told otherwise.
/// 3. Play is tapped during the rebuild, before the swap or between the swap and the new picture.
/// 4. An edit while the video plays.
/// 5. Two edits in a row: the second swap drops the picture the first one was still keeping, or keeps the first new
///    video, which never drew anything.
/// 6. First open: the loading surface goes before the first video has a picture. Or the finished video does.
/// 7. The old picture outlives its use: the new one cannot be drawn, the editor closes, or no frame is ever reported
///    while the new video plays under it. The old player keeps its video (memory, a decoder) or its sound.
/// 8. The old picture is called current while it is still up.
/// 9. A second edit while the first one's video already plays: the old picture stands still over a moving video.
/// 10. The loading surface covers a video that is already there, and VoiceOver finds both.
/// 11. A Save that must rebuild the preview empties the canvas one step before it says the held picture may be shown
///     (KRI-1939). The screen can be drawn between the two, so one frame is the loading surface.
/// 12. Play is tapped on a drawn picture. The player under it still stands where it last played, or at second 0, until its
///     seek lands, and the picture goes before that. No swap is needed for this one; mode 3 can run into it.
/// 13. A swap while playing: the new player starts at second 0 too, and the first frame it draws there is taken for the
///     edit's.
/// 14. The new video plays, yet its first frame takes longer than the bound of mode 7: the old picture goes, and there is
///     nothing under it. Black.
///
/// These draw the real canvas. A simulator can prove the order of things. How long an iPhone takes between two of them,
/// and what its glass shows inside one refresh, only an iPhone can.
@MainActor final class NativeEditorPreviewSwapPictureTests: XCTestCase {
    // MARK: 1, 8

    func testATrimWhilePausedKeepsThePictureUntilTheNewOneIsDrawn() async throws {
        try await assertAPausedEditKeepsItsPicture { session in
            session.setClipTiming(clipID: session.timelineClips[0].id, durationS: 6)
        }
    }

    func testAMoveWhilePausedKeepsThePictureUntilTheNewOneIsDrawn() async throws {
        try await assertAPausedEditKeepsItsPicture { session in
            session.moveClip(id: session.timelineClips[0].id, toIndex: 1)
        }
    }

    private func assertAPausedEditKeepsItsPicture(_ edit: (NativeEditorSession) -> Void, line: UInt = #line) async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)

        edit(session)
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.player !== old }
        XCTAssertFalse(session.player === old, "the edit swapped the video", line: line)
        XCTAssertEqual(seen, [.red], "the picture before the edit stays, alone", line: line)
        XCTAssertTrue(session.isPreparingCurrentPreview, "and the canvas says a new one is coming", line: line)
        XCTAssertFalse(session.previewShowsCurrentEdit, "it is never called current", line: line)

        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit, line: line)
        XCTAssertEqual(seen.last, .yellow, line: line)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .yellow]), "\(seen)", line: line)
        XCTAssertNil(old.currentItem, "the old player let its video go", line: line)
    }

    // MARK: 2

    func testAnEditWhereTheVideoWasPausedKeepsItsLastFrameNotSecondZero() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(session, past: 0.8)
        session.pausePlayback()
        let paused = await canvas.pictures(for: .milliseconds(150)) { true }
        XCTAssertEqual(paused.last, .green, "the frame it was paused on")
        XCTAssertNil(session.scrubPreviewFrame, "nothing was drawn over the video")
        canvas.stills.hold(next: .yellow)

        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.player !== old }
        XCTAssertFalse(session.player === old)
        XCTAssertEqual(seen, [.green], "neither black nor blue, the new video's second 0")
        XCTAssertEqual(old.rate, 0)
        XCTAssertFalse(session.previewShowsCurrentEdit)

        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertEqual(seen.last, .yellow)
        XCTAssertTrue(Set(seen).isSubset(of: [.green, .yellow]), "\(seen)")
        XCTAssertNil(old.currentItem)
    }

    // MARK: 3

    func testPlayTappedDuringTheRebuildNeverLeavesTheCanvasBare() async throws {
        for tapsBeforeTheSwap in [true, false] {
            let canvas = try await openCanvas(pausedAt: 1)
            defer { canvas.close() }
            let session = canvas.session, old = try XCTUnwrap(session.player)
            canvas.stills.hold(next: .yellow)

            trimTheLastClip(session)
            if tapsBeforeTheSwap { session.togglePlayback() }
            var seen = await canvas.pictures { session.player !== old }
            XCTAssertFalse(session.player === old)
            if !tapsBeforeTheSwap { session.togglePlayback() }
            XCTAssertTrue(session.isPlaying)
            seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }

            let name = tapsBeforeTheSwap ? "tapped before the swap" : "tapped after it"
            XCTAssertTrue(session.previewShowsCurrentEdit, name)
            XCTAssertEqual(seen.last, .green, "\(name): the new video plays, nothing over it")
            XCTAssertTrue(Set(seen).isSubset(of: [.red, .green]), "\(name): \(seen)")
            XCTAssertNil(old.currentItem, name)
        }
    }

    // MARK: 4

    func testAnEditWhileTheVideoPlaysNeverLeavesTheCanvasBare() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)

        trimTheLastClip(session)
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.player !== old && session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(seen.contains(.black) || seen.contains(.blue), "\(seen)")
        XCTAssertNil(old.currentItem)
        XCTAssertTrue(session.isPlaying)
    }

    // MARK: 5, 9

    func testASecondEditBeforeTheFirstOnesPictureKeepsTheOneStillOnScreen() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)

        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(300)) { session.player !== first }
        let second = try XCTUnwrap(session.player)
        XCTAssertFalse(second === first)
        session.moveClip(id: session.timelineClips[0].id, toIndex: 1)
        seen += await canvas.pictures(for: .milliseconds(300)) { session.player !== second }
        XCTAssertFalse(session.player === second, "each edit swapped the video")
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        XCTAssertNil(second.currentItem, "the video in between never showed and is gone")

        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertEqual(seen.last, .yellow)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .yellow]), "\(seen)")
        XCTAssertNil(first.currentItem)
    }

    func testASecondEditWherePausedAfterPlayingKeepsTheFirstVideosFrame() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(session, past: 0.8)
        session.pausePlayback()
        canvas.stills.hold(next: .yellow)

        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(300)) { session.player !== first }
        let second = try XCTUnwrap(session.player)
        session.moveClip(id: session.timelineClips[0].id, toIndex: 1)
        seen += await canvas.pictures(for: .milliseconds(300)) { session.player !== second }
        XCTAssertFalse(session.player === second)
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        XCTAssertNil(second.currentItem)

        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertEqual(seen.last, .yellow)
        XCTAssertNil(first.currentItem)
    }

    func testASecondEditWhilePlayingNeitherBaresNorFreezesTheCanvas() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== first }
        // A slider under the finger: every sample supersedes the edit before it, so the first one's video plays on and
        // is never accepted. All of this is over before the 1.5 s bound.
        session.beginEditTransaction()
        for step in 0..<20 where first.currentItem != nil {
            session.setClipTiming(clipID: session.timelineClips[1].id, durationS: step.isMultiple(of: 2) ? 1.2 : 1.3)
            seen += await canvas.pictures(for: .milliseconds(50)) { true }
        }
        XCTAssertNil(first.currentItem, "a video that plays is not kept under the picture before it")
        XCTAssertTrue(session.isPlaying)
        session.endEditTransaction()
        seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
    }

    // MARK: 6

    func testTheLoadingSurfaceStaysUntilTheFirstVideoHasAPicture() async throws {
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let session = canvas.session, file = try await Self.take()
        let build = Task { await session.prepareFixtureSourcePreview(url: file) }
        let loading = await until { canvas.picture() == .light }
        XCTAssertTrue(loading, "the loading surface")

        let seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        await build.value
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNotEqual(seen.last, .light, "and then it goes")
    }

    func testTheFinishedVideoStaysUntilTheLivePreviewHasAPicture() async throws {
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), trustsInitialPlaybackURL: true,
                                                         previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let session = canvas.session, file = try await Self.take()
        session.installFinishedRenderPlayer(url: file)
        let finished = try XCTUnwrap(session.player)
        let shown = await until { canvas.picture() == .blue }
        XCTAssertTrue(shown, "second 0 of the finished video")
        canvas.stills.hold(next: .yellow)

        await session.prepareFixtureSourcePreview(url: file)
        var seen = await canvas.pictures(for: .milliseconds(400)) { session.player !== finished }
        XCTAssertFalse(session.player === finished)
        XCTAssertEqual(seen, [.blue])
        XCTAssertEqual(finished.rate, 0, "it cannot be heard under the live one")
        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertEqual(seen.last, .yellow)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(finished.currentItem)
    }

    // MARK: 7

    func testAPictureThatCannotBeDrawnEndsTheHoldAndUncoversTheNewVideo() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)
        trimTheLastClip(session)
        let kept = await canvas.pictures(for: .milliseconds(400)) { session.player !== old }
        XCTAssertEqual(kept, [.red])

        canvas.stills.failAll()
        let seen = await canvas.pictures(for: .milliseconds(150)) { !session.isPreparingCurrentPreview }
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertEqual(session.sourcePreviewState, .ready, "the new preview works")
        XCTAssertFalse(session.previewShowsCurrentEdit)
        XCTAssertNotEqual(seen.last, .red, "an old picture with nothing saying so is worse than the new video's first frame")
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(old.currentItem)
    }

    /// The still cannot be drawn and the video has not drawn itself yet: uncovering it then shows black.
    func testAPictureThatCannotBeDrawnUncoversALateVideoOnceItIsThere() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }
        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        canvas.stills.failAll()
        seen += await canvas.pictures(for: .milliseconds(1000)) { true }
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { !session.isPreparingCurrentPreview }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertFalse(session.previewShowsCurrentEdit)
        XCTAssertEqual(seen.last, .green)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(old.currentItem)
    }

    func testClosingTheEditorDuringTheHoldLetsTheOldVideoGo() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)
        session.pausePlayback()
        canvas.stills.hold(next: .yellow)
        trimTheLastClip(session)
        _ = await canvas.pictures { session.player !== old }
        session.endPreviewPresentation()
        XCTAssertNil(old.currentItem)
    }

    /// No canvas is mounted here, so no layer ever reports a frame.
    func testAVideoThatPlaysIsUncoveredWithinTheBoundWhenNoFrameIsEverReported() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText), operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        await session.prepareFixtureSourcePreview(url: try await Self.take())
        let old = try XCTUnwrap(session.player)
        old.isMuted = true
        let ready = await until { old.currentItem?.status == .readyToPlay }
        XCTAssertTrue(ready)
        XCTAssertTrue(session.previewFrameWasShown(player: old, ticket: session.admissiblePreviewDisplayTicket))
        session.togglePlayback()
        trimTheLastClip(session)
        let swapped = await until { session.player !== old }
        XCTAssertTrue(swapped)
        // It draws, as it would on a canvas: before that there is only black to uncover.
        session.player?.isMuted = true
        session.player?.currentItem?.add(AVPlayerItemVideoOutput(pixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]))
        let letGo = await until(tries: 200) { old.currentItem == nil }
        XCTAssertTrue(letGo, "the old picture never stays over a playing video for good")
        session.pausePlayback()
    }

    // MARK: 10

    func testVoiceOverFindsTheLoadingSurfaceOrTheVideoNeverBoth() async throws {
        let restoreAutomation = try ChatMessageCopyTests.enableAccessibilityAutomation()
        defer { restoreAutomation() }
        let loading = String(localized: "Preparing preview"), video = "Video preview", file = try await Self.take()
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let session = canvas.session
        var found: [[String]] = [], covered: [String]?
        func look() -> [String] {
            let now = canvas.spoken().filter { [loading, video].contains($0) }
            if now != found.last { found.append(now) }
            return now
        }
        // The surface covers the first video only until that has drawn: 7 ms with a warm decoder, which looking every few
        // milliseconds missed. Queued at the swap, this looks before the video's layer can say anything.
        let watch = session.$player.dropFirst().sink { player in
            guard player != nil else { return }
            DispatchQueue.main.async {
                _ = canvas.picture(afterScreenUpdates: true)
                if session.pictureBeforeSwap?.isLoading == true { covered = look() }
            }
        }
        defer { watch.cancel() }
        let build = Task { await session.prepareFixtureSourcePreview(url: file) }
        let opened = await until(every: .milliseconds(2), tries: 5000) { look() == [video] && session.previewShowsCurrentEdit }
        await build.value
        XCTAssertTrue(opened, "\(found)")
        XCTAssertEqual(covered, [loading], "the surface over a video that is already there")
        XCTAssertFalse(found.contains { $0.count > 1 }, "\(found)")
    }

    // MARK: 11

    /// The Save's video lands while a newer text edit is unsaved, and the saved clip is other footage: the preview has to
    /// be rebuilt, and the saved video may not stand in for it.
    func testASaveThatMustRebuildHoldsThePictureFromItsFirstFrame() async throws {
        let (canvas, server, published) = try await openASavedEdit(savedClip: "other")
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        // Until this test hands the Save's video over, the server still has the version before it. The editor asks a second
        // after the Save, and on a busy Mac that came before the edit below was on screen.
        server.authoritativeVariant?["render_generation_id"] = .string("generation-1")
        await session.save()
        session.updateTextContent(id: NativeEditorSessionTests.keepTextID, content: "LISBON TONIGHT")
        let settled = await until { session.saveState == .previewPending && session.previewShowsCurrentEdit && canvas.picture() == .red }
        XCTAssertTrue(settled, "setup: the edit is on screen while the Save's video renders")

        let first = canvas.firstFramesOfARebuild()
        XCTAssertTrue(session.applyPreviewVariant(published, generation: "generation-2"))
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.player !== old && session.previewShowsCurrentEdit }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertFalse(first.pictures.isEmpty, "the rebuild's first frame was looked at")
        XCTAssertEqual(Set(first.pictures), [.red], "the first frame of the rebuild")
        XCTAssertEqual(Set(seen), [.red], "and every one after it")
        XCTAssertEqual(session.document.textElements.map(\.text), ["LISBON TONIGHT"])
    }

    /// The editor takes over a version made elsewhere under an unsaved edit. Right before KRI-1939 too: the document
    /// changes there, which already says that the held picture may be shown. It is here so that it stays so.
    func testTakingOverANewerVersionHoldsThePictureFromItsFirstFrame() async throws {
        let (canvas, _, _) = try await openASavedEdit(savedClip: "other")
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        let first = canvas.firstFramesOfARebuild()
        await session.synchronizePromptRevision()
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.player !== old && session.previewShowsCurrentEdit }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertFalse(first.pictures.isEmpty)
        XCTAssertEqual(Set(first.pictures), [.red])
        XCTAssertEqual(Set(seen), [.red])
        XCTAssertTrue(session.hasUnsavedChanges, "the edit is still there, unsaved")
    }

    // MARK: 12, 13

    /// A seek that takes its time, as on a busy phone (on a GitHub Mac it was slow enough by itself, one run in many).
    func testPlayOnADrawnPictureNeverShowsWhereTheVideoStoodBefore() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(300))
        defer { seeks.end() }

        session.togglePlayback()
        let seen = await canvas.pictures(for: .milliseconds(150)) { seeks.landed > 0 && canvas.picture() == .green }
        XCTAssertGreaterThan(seeks.landed, 0, "Play sought to the second on screen")
        XCTAssertEqual(seen, [.red, .green], "the picture stays until the video plays from its second")
        XCTAssertTrue(session.isPlaying)
        XCTAssertGreaterThan(session.currentTime, 0.9)
    }

    func testAPlayingSwapNeverShowsTheNewVideosSecondZero() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)
        let seeks = try SlowSeeks(by: .milliseconds(300))
        defer { seeks.end() }

        trimTheLastClip(session)
        let seen = await canvas.pictures(for: .milliseconds(150)) {
            session.player !== old && seeks.landed > 0 && session.previewShowsCurrentEdit
        }
        XCTAssertFalse(session.player === old, "the edit swapped the video")
        XCTAssertGreaterThan(seeks.landed, 0, "the new one was told where to play from")
        XCTAssertEqual(seen, [.green], "the old video's last frame, then the new one from the same second")
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertTrue(session.isPlaying)
    }

    /// The second edit takes over before the first one's video is where it should play from.
    func testASwapASecondEditOvertakesNeverShowsSecondZeroEither() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)
        // Under the 200 ms from one rebuild of this drag to the next. Slower than that, no video ever gets to its second
        // while the finger moves, and the old picture stays with "Preparing preview…" over it.
        let seeks = try SlowSeeks(by: .milliseconds(120))
        defer { seeks.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== first }
        session.beginEditTransaction()
        for step in 0..<20 where first.currentItem != nil {
            session.setClipTiming(clipID: session.timelineClips[1].id, durationS: step.isMultiple(of: 2) ? 1.2 : 1.3)
            seen += await canvas.pictures(for: .milliseconds(50)) { true }
        }
        XCTAssertNil(first.currentItem, "a video that plays is not kept under the picture before it")
        XCTAssertGreaterThan(seeks.landed, 0)
        session.endEditTransaction()
        seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        XCTAssertTrue(session.previewShowsCurrentEdit)
    }

    func testAPauseBeforeTheVideoIsThereKeepsThePicture() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(2500))
        defer { seeks.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(100)) { true }
        XCTAssertEqual(seeks.landed, 0, "setup: paused before the video is there")
        session.pausePlayback()
        seen += await canvas.pictures(for: .milliseconds(200)) { seeks.landed > 0 }
        XCTAssertGreaterThan(seeks.landed, 0)
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.currentTime, 1, accuracy: 0.05)
    }

    /// The player ignores the tap and is told to play once more, here only after its seek.
    func testATapThePlayerRefusesKeepsThePictureUntilTheVideoIsThere() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let compositor = try LateCompositor(), seeks = try SlowSeeks(by: .milliseconds(500)), taps = try RefusedPlays(1)
        defer { compositor.end(); seeks.end(); taps.end() }

        session.togglePlayback()
        XCTAssertEqual(session.player?.rate, 0, "setup: refused")
        var seen = await canvas.pictures(for: .milliseconds(600)) { seeks.landed > 0 }
        XCTAssertGreaterThan(seeks.landed, 0)
        XCTAssertEqual(seen, [.red], "the seek is there, the frame is not")
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen.last, .green)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .green]), "\(seen)")
        XCTAssertTrue(session.isPlaying)
        XCTAssertNotEqual(session.player?.rate, 0)
    }

    /// However long it takes: a video that is not there yet has only its second 0 to show.
    func testASeekThatTakesLongKeepsThePictureUntilItLands() async throws {
        // Later than the video gets by itself in that time.
        let canvas = try await openCanvas(pausedAt: 5)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(3500))
        defer { seeks.end() }

        session.togglePlayback()
        var early = false
        let seen = await canvas.pictures(for: .milliseconds(150)) {
            if seeks.landed == 0, canvas.picture() != .red { early = true }
            return seeks.landed > 0 && canvas.picture() == .green
        }
        XCTAssertGreaterThan(seeks.landed, 0)
        XCTAssertFalse(early, "uncovered before it was there")
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertTrue(session.isPlaying)
    }

    /// The seek is there, the frame is not.
    func testPlayOnADrawnPictureKeepsItUntilALateFrame() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let compositor = try LateCompositor()
        defer { compositor.end() }

        session.togglePlayback()
        compositor.draws(after: .milliseconds(2500))
        let seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertTrue(session.isPlaying)
        let second = session.currentTime
        let moves = await until { session.currentTime > second + 0.1 }
        XCTAssertTrue(moves)
    }

    /// AVPlayer can leave a seek's completion out. Then the picture may not stay over a video that plays.
    func testASeekWhoseReportIsLostUncoversTheVideoOnceItIsThere() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(300), reports: false)
        defer { seeks.end() }

        session.togglePlayback()
        let start = ContinuousClock.now
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.scrubPreviewFrame == nil }
        XCTAssertNil(session.scrubPreviewFrame)
        XCTAssertLessThan(ContinuousClock.now - start, .seconds(5))
        XCTAssertGreaterThan(seeks.landed, 0)
        XCTAssertEqual(seen, [.red, .green])
        let second = session.currentTime
        let moves = await until { session.currentTime > second + 0.1 }
        XCTAssertTrue(moves, "and the playhead follows it")
        XCTAssertTrue(session.isPlaying)
    }

    /// It can lose the seek itself too. The video then plays from where it stood, which is never what the picture shows.
    func testASeekThePlayerLosesIsSentAgain() async throws {
        let canvas = try await openCanvas(pausedAt: 5)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: 1)
        defer { seeks.end() }

        session.togglePlayback()
        let seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertEqual(seeks.landed, 1)
        XCTAssertGreaterThanOrEqual(session.currentTime, 5)
        XCTAssertTrue(session.isPlaying)
    }

    // MARK: 14

    /// As late as the clip allows: Play goes on under the picture meanwhile.
    func testAPlayingSwapWhoseFirstFrameIsLateKeepsThePictureUntilIt() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        session.togglePlayback()
        compositor.draws(after: .seconds(5))
        seen += await canvas.pictures(for: .milliseconds(150), within: .seconds(20)) { session.previewShowsCurrentEdit }
        XCTAssertGreaterThan(compositor.held, 0, "a frame was asked for and came late")
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(seen.last, .green)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .green]), "\(seen)")
        XCTAssertNil(old.currentItem)
    }

    func testASecondEditWhileTheFirstFrameIsLateKeepsThePictureToo() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(session, past: 0.6)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== first }
        compositor.draws(after: .milliseconds(3500))
        // Held under the finger: the edit in between waits for no frame of its own.
        session.beginEditTransaction()
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.2)
        seen += await canvas.pictures(for: .milliseconds(2500)) { true }
        session.endEditTransaction()
        seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        XCTAssertNil(first.currentItem)
    }

    func testPlayBeforeTheFirstVideoHasAPictureKeepsTheLoadingSurface() async throws {
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let session = canvas.session, file = try await Self.take()
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }
        await session.prepareFixtureSourcePreview(url: file)
        session.player?.isMuted = true
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying)
        compositor.draws(after: .milliseconds(2500))
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(seen.first, .light)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNotEqual(seen.last, .light)
    }

    /// The new video fails before its first frame. Only that, said on the canvas, ends the old picture without a new one.
    func testAVideoThatFailsBeforeItsFirstFrameSaysSo() async throws {
        let restoreAutomation = try ChatMessageCopyTests.enableAccessibilityAutomation()
        defer { restoreAutomation() }
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }
        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        session.togglePlayback()
        seen += await canvas.pictures(for: .milliseconds(2000)) { true }
        XCTAssertEqual(Set(seen), [.red], "\(seen)")

        session.handlePlayerItemFailure(try XCTUnwrap(session.player?.currentItem), error: nil)
        guard case .failed(let message) = session.sourcePreviewState else { return XCTFail("\(session.sourcePreviewState)") }
        let said = await until { canvas.spoken().contains { $0.contains(message) } }
        XCTAssertTrue(said, "\(canvas.spoken())")
        XCTAssertFalse(session.isPlaying)
        XCTAssertNil(old.currentItem)

        // The next edit's video is a new one, and has its picture.
        compositor.draws(after: .milliseconds(0))
        canvas.stills.release()
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.2)
        _ = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertNotEqual(canvas.picture(), .black)
    }

    // MARK: 11, 14: an HDR clip this phone has not shown before

    /// Everything the short tests above leave out: the saved clip is still HDR when the Save's video lands, so the rebuild
    /// waits for its conversion, and then the first frame is late as well.
    func testASaveOfAnHDRClipNotConvertedYetKeepsThePictureUntilItsFrame() async throws {
        let (canvas, copy, old) = try await saveAnHDRClipNotConvertedYet()
        defer { canvas.close() }
        let session = canvas.session
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        var seen = await canvas.pictures(within: .seconds(90)) { session.player !== old }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertTrue(FileManager.default.fileExists(atPath: copy.path), "from the copy made just now")
        seen += await canvas.pictures(for: .milliseconds(3000)) { true }
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        canvas.stills.release()
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(seen.last, .yellow)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .yellow]), "\(seen)")
        XCTAssertEqual(session.document.textElements.map(\.text), ["LISBON TONIGHT"])
    }

    func testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt() async throws {
        let (canvas, copy, old) = try await saveAnHDRClipNotConvertedYet()
        defer { canvas.close() }
        let session = canvas.session
        let compositor = try LateCompositor(besides: old), seeks = try SlowSeeks(by: .milliseconds(300))
        defer { compositor.end(); seeks.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(within: .seconds(90)) { session.player !== old }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertTrue(FileManager.default.fileExists(atPath: copy.path), "from the copy made just now")
        XCTAssertFalse(seen.contains(.black), "the old video plays on: \(seen)")
        XCTAssertTrue(session.isPlaying, "the tap is kept")
        let second = session.currentTime
        seen = await canvas.pictures(for: .milliseconds(1700)) { true }
        XCTAssertEqual(seen.count, 1, "its last picture stays: \(seen)")
        XCTAssertNotEqual(seen, [.black])
        let slow = await until { session.previousPreviewPresentation?.status == .slow }
        XCTAssertTrue(slow, "and now says so, with Retry")
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertGreaterThanOrEqual(session.currentTime, second, "from where the old one was")
        // A slow Mac can take longer than the 2.8 s that were left.
        XCTAssertTrue(session.isPlaying || session.currentTime > session.playbackDuration - 0.1)
        XCTAssertNil(old.currentItem)
    }

    // MARK: Rig

    /// The Save's video has just landed over a newer text edit, and its clip has to be converted first.
    private func saveAnHDRClipNotConvertedYet() async throws -> (canvas: Canvas, copy: URL, old: AVPlayer) {
        let (canvas, server, published) = try await openASavedEdit(savedClip: "other", converted: false)
        do {
            let session = canvas.session, old = try XCTUnwrap(session.player)
            let copy = try XCTUnwrap(NativeEditorSessionTests.savedClipCopy)
            server.authoritativeVariant?["render_generation_id"] = .string("generation-1")
            await session.save()
            session.updateTextContent(id: NativeEditorSessionTests.keepTextID, content: "LISBON TONIGHT")
            let settled = await until { session.saveState == .previewPending && session.previewShowsCurrentEdit && canvas.picture() == .red }
            XCTAssertTrue(settled, "setup: the edit is on screen while the Save's video renders")
            XCTAssertFalse(FileManager.default.fileExists(atPath: copy.path), "setup: not converted yet")
            XCTAssertTrue(session.applyPreviewVariant(published, generation: "generation-2"))
            return (canvas, copy, old)
        } catch {
            canvas.close()
            throw error
        }
    }

    private func openASavedEdit(savedClip: String, converted: Bool = true) async throws
        -> (canvas: Canvas, server: EditorCommitSpy, published: [String: JSONValue]) {
        Canvas.stills = Stills()
        let (session, server, published) = try await NativeEditorSessionTests.keepPreviewSession(keep: true, savedClip: savedClip, converted: converted,
                                                                                           previewFrameRenderer: Canvas.stills.render)
        let canvas = Canvas(session: session)
        session.player?.isMuted = true
        session.seek(to: 0.8)
        let shown = await until { session.previewShowsCurrentEdit && canvas.picture() == .red }
        guard shown else {
            canvas.close()
            throw NotReady(description: "the preview did not open: \(canvas.picture()), \(session.sourcePreviewState)")
        }
        return (canvas, server, published)
    }

    private struct NotReady: Error, CustomStringConvertible { let description: String }

    private func openCanvas(pausedAt second: TimeInterval?) async throws -> Canvas {
        Canvas.stills = Stills()
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        // Long enough that no test plays into the second clip, which starts blue again.
        canvas.session.setClipTiming(clipID: canvas.session.timelineClips[0].id, durationS: 7)
        await canvas.session.prepareFixtureSourcePreview(url: try await Self.take())
        canvas.session.player?.isMuted = true
        if let second { canvas.session.seek(to: second) }
        let shown = await until { canvas.session.previewShowsCurrentEdit && canvas.picture() == .red }
        guard shown else {
            canvas.close()
            throw NotReady(description: "the preview did not open: \(canvas.picture()), \(canvas.session.sourcePreviewState)")
        }
        return canvas
    }

    private func play(_ session: NativeEditorSession, past second: TimeInterval) async throws {
        session.seek(to: 0)
        session.togglePlayback()
        let reached = await until { session.isPlaying && session.currentTime > second && session.scrubPreviewFrame == nil }
        guard reached else { throw NotReady(description: "played only to \(session.currentTime)") }
    }

    private func trimTheLastClip(_ session: NativeEditorSession) {
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.5)
    }

    private func until(every pause: Duration = .milliseconds(20), tries: Int = 500, _ condition: @MainActor () -> Bool) async -> Bool {
        for _ in 0..<tries {
            if condition() { return true }
            try? await Task.sleep(for: pause)
        }
        return condition()
    }

    private static var takeFile: URL?
    /// Blue for its first 0.4 s, then green: the new player's second 0 can be told from the second the creator is on.
    private static func take() async throws -> URL {
        if let takeFile { return takeFile }
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("swap-take-\(UUID().uuidString).mp4")
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 90, AVVideoHeightKey: 160])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
            kCVPixelBufferWidthKey as String: 90, kCVPixelBufferHeightKey as String: 160])
        writer.add(input)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        for index in 0..<225 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixels = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(pixels, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixels), width: 90, height: 160, bitsPerComponent: 8,
                bytesPerRow: CVPixelBufferGetBytesPerRow(pixels), space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor((index < 12 ? UIColor.blue : UIColor.green).cgColor)
            context.fill(CGRect(x: 0, y: 0, width: 90, height: 160))
            CVPixelBufferUnlockBaseAddress(pixels, [])
            XCTAssertTrue(adaptor.append(pixels, withPresentationTime: CMTime(value: Int64(index), timescale: 30)))
        }
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
        takeFile = url
        return url
    }
}

/// What most of the canvas shows.
private enum Picture: String, CustomStringConvertible {
    case black, blue, green, red, yellow
    /// The loading surface.
    case light
    case other
    var description: String { rawValue }
}

/// The paused pictures the editor asks for, each one flat colour, handed out when the test says so.
@MainActor private final class Stills {
    private struct Failure: Error {}
    private var color = UIColor.red
    private var holds = false
    private var waiting: [(time: CMTime, continuation: CheckedContinuation<NativePreviewFrame, Error>)] = []

    func hold(next color: UIColor) { self.color = color; holds = true }
    func release() {
        holds = false
        for request in waiting { request.continuation.resume(returning: picture(at: request.time)) }
        waiting = []
    }
    func failAll() {
        for request in waiting { request.continuation.resume(throwing: Failure()) }
        waiting = []
    }
    func render(_ generator: AVAssetImageGenerator, _ time: CMTime) async throws -> NativePreviewFrame {
        // A drag's frames are drawn at 640 on the long side; no test here drags.
        guard max(generator.maximumSize.width, generator.maximumSize.height) > 640 else { throw Failure() }
        guard holds else { return picture(at: time) }
        return try await withCheckedThrowingContinuation { waiting.append((time, $0)) }
    }
    private func picture(at time: CMTime) -> NativePreviewFrame {
        let size = CGSize(width: 9, height: 16)
        let image = UIGraphicsImageRenderer(size: size).image { context in
            color.setFill()
            context.fill(CGRect(origin: .zero, size: size))
        }
        return NativePreviewFrame(image: image.cgImage!, actualTime: time)
    }
}

/// The previews' compositor draws nothing until it is told when to start, as on a Mac or a phone with too much to do.
@MainActor private final class LateCompositor {
    private final class Gate: @unchecked Sendable {
        private let lock = NSLock()
        private var waiting: [@Sendable () -> Void] = [], isOpen = false, count = 0
        var held: Int { lock.withLock { count } }
        func pass(_ draw: @escaping @Sendable () -> Void) {
            let now = lock.withLock { () -> Bool in
                if !isOpen { waiting.append(draw); count += 1 }
                return isOpen
            }
            if now { draw() }
        }
        func open() {
            let draws = lock.withLock { isOpen = true; defer { waiting = [] }; return waiting }
            draws.forEach { $0() }
        }
    }
    private let gate = Gate(), method: Method, real: IMP
    var held: Int { gate.held }

    /// `old`: the video on screen now, which goes on drawing.
    init(besides old: AVPlayer? = nil) throws {
        typealias Start = @convention(c) (AnyObject, Selector, AnyObject) -> Void
        let start = #selector(AVVideoCompositing.startRequest(_:))
        method = try XCTUnwrap(class_getInstanceMethod(XCTUnwrap(NSClassFromString("KriaMediaEngine.RecipeVideoCompositor")), start))
        real = method_getImplementation(method)
        let draw = unsafeBitCast(real, to: Start.self), gate = gate
        let spared = old?.currentItem?.customVideoCompositor.map(ObjectIdentifier.init)
        let late: @convention(block) (AnyObject, AnyObject) -> Void = { compositor, request in
            if ObjectIdentifier(compositor) == spared { return draw(compositor, start, request) }
            nonisolated(unsafe) let compositor = compositor, request = request
            gate.pass { draw(compositor, start, request) }
        }
        method_setImplementation(method, imp_implementationWithBlock(late))
    }
    func draws(after delay: DispatchTimeInterval) {
        DispatchQueue.global().asyncAfter(deadline: .now() + delay) { [gate] in gate.open() }
    }
    func end() {
        method_setImplementation(method, real)
        gate.open()
    }
}

/// The first `play()`s an `AVPlayer` is given do nothing, as when it refuses a tap (KRI-1771).
@MainActor private final class RefusedPlays {
    private let method: Method, real: IMP

    init(_ count: Int) throws {
        typealias Play = @convention(c) (AnyObject, Selector) -> Void
        let play = #selector(AVPlayer.play)
        method = try XCTUnwrap(class_getInstanceMethod(AVPlayer.self, play))
        real = method_getImplementation(method)
        let start = unsafeBitCast(real, to: Play.self)
        nonisolated(unsafe) var left = count
        let refused: @convention(block) (AnyObject) -> Void = { player in
            guard left > 0, (player as? AVPlayer)?.playsAnEdit == true else { return start(player, play) }
            left -= 1
        }
        method_setImplementation(method, imp_implementationWithBlock(refused))
    }
    func end() { method_setImplementation(method, real) }
}

/// Every seek an `AVPlayer` is given lands `delay` later than it would, and playing goes on meanwhile. Without `reports`
/// it lands and the player never says so. The first ones it `loses` never land.
@MainActor private final class SlowSeeks {
    fileprivate static var current: SlowSeeks?
    fileprivate let delay: DispatchTimeInterval, reports: Bool
    fileprivate var loses: Int
    fileprivate(set) var landed = 0

    init(by delay: DispatchTimeInterval, reports: Bool = true, loses: Int = 0) throws {
        self.delay = delay
        self.reports = reports
        self.loses = loses
        try Self.exchange()
        Self.current = self
    }
    func end() {
        guard Self.current === self else { return }
        Self.current = nil
        try? Self.exchange()
    }
    private static func exchange() throws {
        let real = #selector(AVPlayer.seek(to:toleranceBefore:toleranceAfter:completionHandler:))
        let slow = #selector(AVPlayer.slowSeek(to:toleranceBefore:toleranceAfter:completionHandler:))
        method_exchangeImplementations(try XCTUnwrap(class_getInstanceMethod(AVPlayer.self, real)),
                                       try XCTUnwrap(class_getInstanceMethod(AVPlayer.self, slow)))
    }
}

private extension AVPlayer {
    /// The app the tests run in plays the videos of its own first screen meanwhile.
    var playsAnEdit: Bool { currentItem?.videoComposition != nil }
    /// Exchanged with the real one: inside, the name of this one is the real seek.
    @objc func slowSeek(to time: CMTime, toleranceBefore: CMTime, toleranceAfter: CMTime,
                        completionHandler: @escaping @Sendable (Bool) -> Void) {
        guard let slow = SlowSeeks.current else {
            return seek(to: time, toleranceBefore: toleranceBefore, toleranceAfter: toleranceAfter, completionHandler: completionHandler)
        }
        guard playsAnEdit else {
            return slowSeek(to: time, toleranceBefore: toleranceBefore, toleranceAfter: toleranceAfter, completionHandler: completionHandler)
        }
        guard slow.loses == 0 else { return slow.loses -= 1 }
        DispatchQueue.main.asyncAfter(deadline: .now() + slow.delay) { [self] in
            // The test is over: nobody waits for it, and another one may be counting by now.
            guard SlowSeeks.current === slow else { return }
            slowSeek(to: time, toleranceBefore: toleranceBefore, toleranceAfter: toleranceAfter) { finished in
                if finished { Task { @MainActor in slow.landed += 1 } }
                if slow.reports { completionHandler(finished) }
            }
        }
    }
}

/// The editor's own canvas in a window, and what is on it.
@MainActor private final class Canvas {
    static var stills = Stills()
    let session: NativeEditorSession
    let stills = Canvas.stills
    private let window: UIWindow

    init(session: NativeEditorSession) {
        self.session = session
        let bounds = CGRect(x: 0, y: 0, width: 180, height: 320)
        let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
        window = scene.map(UIWindow.init(windowScene:)) ?? UIWindow(frame: bounds)
        window.frame = bounds
        window.windowLevel = .alert + 1
        session.beginPreviewPresentation()
        window.rootViewController = UIHostingController(rootView: NativeVideoPreview(session: session, loadingProject: PreviewFixtures.editorProject)
            .frame(width: bounds.width, height: bounds.height).ignoresSafeArea())
        window.makeKeyAndVisible()
    }

    func close() {
        stills.failAll()
        session.pausePlayback()
        session.endPreviewPresentation()
        window.isHidden = true
        window.rootViewController = nil
    }

    /// Every picture that follows a different one, from now until `done` says so (`limit` at most) and `extra` after that:
    /// ten looks at least, because on a busy Mac one look can outlast `extra`, and the first look after the session
    /// takes a picture can still find the one before it (4 of 20 tries).
    func pictures(for extra: Duration = .zero, within limit: Duration = .seconds(10), until done: @MainActor () -> Bool) async -> [Picture] {
        var seen: [Picture] = []
        func look() async {
            let now = picture()
            if now != seen.last { seen.append(now) }
            try? await Task.sleep(for: .milliseconds(5))
        }
        let latest = ContinuousClock.now + limit
        repeat { await look() } while !done() && ContinuousClock.now < latest
        let end = ContinuousClock.now + extra
        var looks = extra == .zero ? 10 : 0
        while looks < 10 || ContinuousClock.now < end { await look(); looks += 1 }
        return seen
    }

    /// What the canvas draws the moment the main thread is free again after the preview starts to rebuild: the first frame
    /// the screen could show of it. Looking every few milliseconds missed that frame in 2 of 6 runs.
    func firstFramesOfARebuild() -> FirstFrames { FirstFrames(self) }

    @MainActor final class FirstFrames {
        private(set) var pictures: [Picture] = []
        private var watch: AnyCancellable?

        init(_ canvas: Canvas) {
            watch = canvas.session.$sourcePreviewState.dropFirst().sink { [weak self, weak canvas] state in
                guard state == .preparing else { return }
                // Queued before anything the rebuild itself queues, so it runs first.
                DispatchQueue.main.async {
                    guard let self, let canvas else { return }
                    self.pictures.append(canvas.picture(afterScreenUpdates: true))
                }
            }
        }
    }

    /// Every label an assistive client finds on the canvas, in order, each once.
    func spoken() -> [String] {
        var labels: [String] = []
        func visit(_ node: NSObject) {
            if node.accessibilityElementsHidden { return }
            if let label = node.accessibilityLabel, !label.isEmpty, !labels.contains(label) { labels.append(label) }
            var children = (node.accessibilityElements as? [NSObject]) ?? []
            if children.isEmpty, let view = node as? UIView { children = view.subviews }
            children.forEach(visit)
        }
        window.rootViewController.map { visit($0.view) }
        return labels
    }

    func picture(afterScreenUpdates: Bool = false) -> Picture {
        let drawn = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: afterScreenUpdates)
        }
        let width = 18, height = 32
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        guard let image = drawn.cgImage, let context = CGContext(data: &pixels, width: width, height: height, bitsPerComponent: 8,
            bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return .other }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        var count: [Picture: Int] = [:]
        for index in stride(from: 0, to: pixels.count, by: 4) {
            count[Self.name(pixels[index], pixels[index + 1], pixels[index + 2]), default: 0] += 1
        }
        guard let most = count.max(by: { $0.value < $1.value }), most.value * 2 > width * height else { return .other }
        return most.key
    }

    private static func name(_ red: UInt8, _ green: UInt8, _ blue: UInt8) -> Picture {
        switch (red > 128, green > 128, blue > 128) {
        case (true, false, false): .red
        case (false, true, false): .green
        case (false, false, true): .blue
        case (true, true, false): .yellow
        case (true, true, true): .light
        case (false, false, false): max(red, green, blue) < 48 ? .black : .other
        default: .other
        }
    }
}
