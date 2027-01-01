import AVFoundation
import Combine
import SwiftUI
import XCTest
import KriaMediaEngine
import os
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
/// 15. A Save's kept preview has a time limit of its own. The clip has to be converted first, the new video's first frame is
///     late, and the limit runs out over an empty layer. Black.
/// 16. Play on that kept preview: its video moves to a second layer, which is empty at first. A black flash.
/// 17. The seek is lost twice or fails, or no frame ever comes. The limit uncovers the wrong second or black, or the picture
///     stays for good over a player that says it plays.
/// 18. Until its seek lands the player plays from where it stood. The picture hides that, but it can be heard.
/// 19. Muted against that, it stays muted: `isMuted` can still say what the player was told before.
/// 20. The right frame is composed, but the layer never says that it has a picture. The old picture stays for good over a
///     video that plays and is heard, and nothing offers Retry. A layer that is only late must still show the video.
/// 21. The frame that reported is of the wrong second, and the compositor cannot be asked for the next one. The wrong one is
///     taken for the edit's then.
/// 22. A rebuild starts right after the Play tap, before its seek has landed. It keeps the old video for its picture, and that
///     shows the second it stood at.
/// 23. Frames take long to draw, as on a GitHub Mac without a graphics processor: the player's clock is past a second before
///     that second is drawn. The wrong one is shown when only the clock is asked, and a video that has run out by the time it
///     has drawn plays on for good.
/// 24. A video is played to its end. Nothing is drawn at the very end of a composition, so the canvas is black until the
///     still of the end is there: some milliseconds, or longer on a slow phone. A short clip gets there with every tap.
/// 25. An edit follows then: the old video is kept as the picture, and it stands on that black frame. Or an edit makes the
///     video end before the second that plays: the new one goes to its end at once.
/// 26. A short video is over before its layer has had a picture. Nothing says so any more, and the old picture stays.
///
/// These draw the real canvas. A simulator can prove the order of things. How long an iPhone takes between two of them,
/// and what its glass shows inside one refresh, only an iPhone can.
@MainActor final class NativeEditorPreviewSwapPictureTests: XCTestCase {
    /// The app's own notes, next to the failure: nothing else in a GitHub Mac's log tells a video that failed from a late one.
    override func record(_ issue: XCTIssue) {
        var issue = issue
        let folder = NativePreviewDiagnostics.directoryOverride ?? FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        let events = (try? Data(contentsOf: folder.appendingPathComponent("native-preview-diagnostics.json")))
            .flatMap { try? JSONDecoder().decode([[String: String]].self, from: $0) } ?? []
        let failures = events.suffix(2).map { event in event.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ") }
        issue.compactDescription += " | at \(ProcessInfo.processInfo.systemUptime): "
            + (NativePreviewDiagnostics.routineSnapshot().recent.suffix(6) + failures).joined(separator: "; ")
        super.record(issue)
    }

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
        try await play(canvas, past: 0.8)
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
        try await play(canvas, past: 0.6)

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
        try await play(canvas, past: 0.8)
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
        try await play(canvas, past: 0.6)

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
        try await play(canvas, past: 0.6)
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
        try await play(canvas, past: 0.6)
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
        try await play(canvas, past: 0.6)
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

    /// An unfinished simulated seek must not keep its entire player and decoder alive in the next test.
    func testClosingWhileASeekIsHeldReleasesThePendingSeek() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        weak var pending: SlowSeeks?
        do {
            let seeks = try SlowSeeks(by: .milliseconds(0))
            defer { seeks.end() }
            pending = seeks
            seeks.holds = true
            canvas.session.togglePlayback()
            XCTAssertFalse(seeks.held.isEmpty)
        }
        XCTAssertNil(pending, "The simulated delay still owns the player")
    }

    /// The exact scrub picture is present before the layer has any video to report.
    func testAnInitialExactStillIsVisibleWhileTheVideoLayerIsEmpty() async throws {
        Canvas.stills = Stills()
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let layers = try LateLayers()
        defer { layers.end() }
        let file = try await Self.take()
        let session = canvas.session
        await session.prepareFixtureSourcePreview(url: file)
        session.seek(to: 1)
        let shown = await until { session.player?.currentItem?.status == .readyToPlay && canvas.picture() == .red }
        XCTAssertTrue(shown)
        XCTAssertTrue(session.previewShowsLastSeek)
        XCTAssertTrue(session.previewShowsCurrentEdit)
    }

    /// The compositor draws ahead of what the canvas shows. While the seek is on its way that is the second to come, drawn over
    /// a video that still shows second 0: seen on a GitHub Mac in 19 of 30.
    func testAFrameDrawnAheadOfALateSeekDoesNotUncoverSecondZero() async throws {
        for playing in [false, true] {
            let canvas = try await openCanvas(pausedAt: playing ? nil : 0.5)
            defer { canvas.close() }
            let session = canvas.session, old = try XCTUnwrap(session.player)
            if playing { try await play(canvas, past: 0.45) }
            let seeks = try SlowSeeks(by: .milliseconds(0))
            defer { seeks.end() }
            seeks.holds = true
            let second = session.currentTime

            if playing { trimTheLastClip(session) } else { session.togglePlayback() }
            let seen = await canvas.pictures(for: .milliseconds(150)) {
                // Where frames take long to draw, the video is past its second before it has drawn it. It needs the seek then.
                if seeks.holds, session.player !== old || !playing, (session.player?.currentTime().seconds ?? 0) > second + 1 { seeks.release() }
                return playing ? session.player !== old && session.previewShowsCurrentEdit : canvas.picture() != .red
            }
            XCTAssertEqual(seen, playing ? [.green] : [.red, .green], "playing: \(playing)")
        }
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

    /// As late as the clip allows on a slow Mac: Play goes on under the picture meanwhile.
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
        compositor.draws(after: .seconds(4))
        seen += await canvas.pictures(for: .milliseconds(150), within: .seconds(20)) { canvas.picture() == .green }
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
        try await play(canvas, past: 0.6)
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
    /// waits for its conversion, and then the first frame is late as well. Only a clip that is HDR gets a converted copy.
    func testASaveOfAnHDRClipNotConvertedYetKeepsThePictureUntilItsFrame() async throws {
        let (canvas, copy, old) = try await saveAnHDRClipNotConvertedYet()
        defer { canvas.close() }
        let session = canvas.session
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        XCTAssertFalse(FileManager.default.fileExists(atPath: copy.path), "still HDR when the wait for it starts")
        var seen = await canvas.pictures(within: .seconds(240)) { session.player !== old }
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

    /// The rebuild starts before the seek of the Play tap has landed.
    func testPlayWhileAnHDRClipIsConvertedKeepsThePictureUntilTheVideoPlaysFromIt() async throws {
        // At a twelfth of the time it takes this test longer than a 2 s clip plays, and then it has rightly stopped at its end.
        let (canvas, copy, old) = try await saveAnHDRClipNotConvertedYet(length: 8)
        defer { canvas.close() }
        let session = canvas.session
        let compositor = try LateCompositor(besides: old), seeks = try SlowSeeks(by: .milliseconds(300))
        defer { compositor.end(); seeks.end() }

        session.togglePlayback()
        XCTAssertFalse(FileManager.default.fileExists(atPath: copy.path), "still HDR when the wait for it starts")
        var seen = await canvas.pictures(within: .seconds(240)) { session.player !== old }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertTrue(FileManager.default.fileExists(atPath: copy.path), "from the copy made just now")
        XCTAssertEqual(Set(seen), [.red], "the old video waits where the tap was, not at the second it stood at: \(seen)")
        let plays = await until(every: .milliseconds(5)) { session.isPlaying }
        XCTAssertTrue(plays, "the tap is kept")
        let second = session.currentTime
        seen = await canvas.pictures(for: .milliseconds(1700)) { true }
        XCTAssertEqual(seen, [.red], "its picture stays")
        let slow = await until { session.previousPreviewPresentation?.status == .slow }
        XCTAssertTrue(slow, "and now says so, with Retry")
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertGreaterThanOrEqual(session.currentTime, second, "from where the old one was")
        XCTAssertTrue(session.isPlaying)
        XCTAssertNil(old.currentItem)
    }

    // MARK: 17

    func testASeekThatNeverComesKeepsThePictureAndSaysSo() async throws {
        let restoreAutomation = try ChatMessageCopyTests.enableAccessibilityAutomation()
        defer { restoreAutomation() }
        let canvas = try await openCanvas(pausedAt: 5)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .seconds(3)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red], "neither second 0 nor what plays after it")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.rate, 0)
        XCTAssertEqual(session.currentTime, 5, accuracy: 0.05)
        let said = await until { Set(canvas.spoken()).isSuperset(of: ["Preview unavailable", "Retry preview"]) }
        XCTAssertTrue(said, "\(canvas.spoken())")

        seeks.loses = 0
        session.togglePlayback()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.red, .green], "the next tap tries again")
        XCTAssertFalse(session.previewStalled)
        XCTAssertGreaterThanOrEqual(session.currentTime, 5)
        XCTAssertTrue(session.isPlaying)
    }

    func testASeekThatFailsIsSentAgainAndThenSaysSo() async throws {
        let canvas = try await openCanvas(pausedAt: 5)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0), fails: 1)
        defer { seeks.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertGreaterThanOrEqual(session.currentTime, 5)
        XCTAssertTrue(session.isPlaying)

        session.seek(to: 2)
        let drawn = await until { canvas.picture() == .red }
        XCTAssertTrue(drawn, "setup: paused on a drawn picture again")
        seeks.fails = 2
        session.togglePlayback()
        seen = await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red])
        XCTAssertFalse(session.isPlaying)
    }

    /// Play is tapped on a second whose picture is not drawn yet, so nothing covers the player. The video stands after that
    /// second: it cannot get there by itself, however long a busy Mac holds the app up.
    func testASeekThatNeverComesLeavesThePictureOfTheTappedSecond() async throws {
        let canvas = try await openCanvas(pausedAt: 8)
        defer { canvas.close() }
        let session = canvas.session
        session.togglePlayback()
        let plays = await until { session.currentTime > 8.1 && session.scrubPreviewFrame == nil && canvas.picture() == .green }
        XCTAssertTrue(plays, "setup: it played only to \(session.currentTime)")
        session.pausePlayback()
        session.playedFrameBound = .milliseconds(500)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }
        session.seek(to: 5)
        session.togglePlayback()
        XCTAssertNil(session.scrubPreviewFrame, "setup")
        XCTAssertGreaterThan(try XCTUnwrap(session.player).currentTime().seconds, 8, "setup: the video stands after it")
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.previewStalled && canvas.picture() == .red }
        XCTAssertGreaterThan(seeks.lost, 0, "setup: Play's seek was lost")
        XCTAssertEqual(seeks.landed, 0, "setup")
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen.last, .red, "\(seen)")
        XCTAssertEqual(session.currentTime, 5, accuracy: 0.05)
    }

    /// The seek is lost each time and the video gets to the tapped second by itself before the wait is over. That is the second
    /// the creator asked for, so it plays on. A Mac that holds the app up just then can make it miss that moment; then it has
    /// to say so. Either way the second it stood at is neither seen nor heard.
    func testALostSeekToASecondTheVideoReachesByItselfNeverShowsAnotherOne() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 3)
        defer { canvas.close() }
        let session = canvas.session, player = try XCTUnwrap(session.player)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        session.togglePlayback()
        var early = false
        let seen = await canvas.pictures(for: .milliseconds(150), within: .seconds(120)) {
            let there = player.currentTime().seconds > 2.9
            if !session.previewStalled, !there, canvas.picture() != .red || !ears.muted { early = true }
            return session.previewStalled || (canvas.picture() == .green && ears.heard.contains(.high))
        }
        XCTAssertGreaterThan(seeks.lost, 0, "setup: Play's seek was lost")
        XCTAssertEqual(seeks.landed, 0, "setup")
        XCTAssertFalse(early, "uncovered or unmuted before it was there")
        guard !session.previewStalled else {
            XCTAssertEqual(seen, [.red])
            XCTAssertEqual(session.currentTime, 3, accuracy: 0.05)
            return
        }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertEqual(ears.heard, [.high])
        XCTAssertGreaterThan(try XCTUnwrap(ears.unmutedAt), 2.9)
        XCTAssertGreaterThan(try XCTUnwrap(ears.heardFrom), 2.9, "nothing from before it")
        XCTAssertTrue(session.isPlaying)
    }

    /// The same, but the app is held up while the video passes that second, and looks again only well after it: that is no
    /// longer the second the creator asked for.
    func testALostSeekToASecondTheVideoHasLongPassedSaysSo() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, player = try XCTUnwrap(session.player)
        session.playedFrameBound = .milliseconds(500)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        session.togglePlayback()
        holdUpTheApp { player.currentTime().seconds > 1.8 }
        XCTAssertGreaterThan(player.currentTime().seconds, 1.8, "setup: it passed the tapped second")
        XCTAssertEqual(canvas.picture(), .red)
        var audible = false
        let seen = await canvas.pictures(for: .milliseconds(300)) {
            if !session.previewStalled, !ears.muted { audible = true }
            return session.previewStalled
        }
        XCTAssertGreaterThan(seeks.lost, 0, "setup: Play's seek was lost")
        XCTAssertEqual(seeks.landed, 0, "setup")
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red])
        XCTAssertFalse(audible, "muted until it says so")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.currentTime, 1, accuracy: 0.05)
    }

    /// Nothing of the app runs meanwhile; the player goes on by itself.
    private func holdUpTheApp(until done: () -> Bool) {
        let limit = Date(timeIntervalSinceNow: 30)
        while !done(), Date() < limit { Thread.sleep(forTimeInterval: 0.02) }
    }

    /// The same with the picture of another second still up.
    func testASeekThatNeverComesReplacesThePictureOfAnotherSecond() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .milliseconds(500)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }
        canvas.stills.hold(next: .yellow)
        session.seek(to: 5)
        session.togglePlayback()
        let stalled = await until { session.previewStalled }
        XCTAssertTrue(stalled)
        canvas.stills.release()
        let drawn = await until { canvas.picture() == .yellow }
        XCTAssertTrue(drawn, "\(canvas.picture())")
        XCTAssertTrue(session.previewStalled)
    }

    /// The player stands just before the end when Play is tapped on an earlier second, and runs out before its seek lands.
    func testAVideoThatRunsOutBeforeItsSeekLandsStillPlaysFromTheTap() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, player = try XCTUnwrap(session.player), end = session.playbackDuration
        session.seek(to: 1)
        let drawn = await until { session.scrubPreviewFrame != nil && canvas.picture() == .red }
        XCTAssertTrue(drawn, "setup: paused on a drawn picture")
        await player.seek(to: CMTime(seconds: end - 0.2, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        XCTAssertGreaterThan(player.currentTime().seconds, end - 0.3, "setup: the video under it stands near its end")
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(300)) { player.currentTime().seconds > end - 0.05 && player.rate == 0 }
        XCTAssertEqual(player.rate, 0, "setup: it ran out")
        XCTAssertTrue(session.isPlaying)
        seeks.release()
        seen += await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertTrue(Set(seen) == [.red, .green] && seen.last == .green, "\(seen)")
        XCTAssertTrue(session.isPlaying)
        XCTAssertLessThan(session.currentTime, end - 5)
    }

    /// The same end, but its seek did land and only the report is missing: here the video is over.
    func testAVideoThatEndsBeforeAMissingSeekReportIsOver() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session
        session.seek(to: session.playbackDuration - 0.5)
        let drawn = await until { session.scrubPreviewFrame != nil && canvas.picture() == .red }
        XCTAssertTrue(drawn, "setup")
        let seeks = try SlowSeeks(by: .milliseconds(0), reports: false)
        defer { seeks.end() }

        session.togglePlayback()
        let over = await until { !session.isPlaying && session.currentTime == session.playbackDuration }
        XCTAssertTrue(over, "\(session.isPlaying) at \(session.currentTime)")
        try await Task.sleep(for: .seconds(2))
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.isMuted, false)
        XCTAssertFalse(session.previewStalled)
        XCTAssertEqual(session.sourcePreviewState, .ready)
    }

    /// The finished video has no compositor to ask what it has drawn, and no still.
    func testAFinishedVideoWhoseSeekIsLostStopsAndPlaysAtTheNextTap() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), initialPlaybackURL: try await Self.take())
        let canvas = Canvas(session: session)
        defer { canvas.close() }
        let player = try XCTUnwrap(session.player)
        let ready = await until { session.canDisplayCurrentPlayer && player.currentItem?.status == .readyToPlay && session.playbackDuration > 7 }
        XCTAssertTrue(ready, "setup")
        for (loses, fails) in [(Int.max, 0), (0, Int.max)] {
            let seeks = try SlowSeeks(by: .milliseconds(0), loses: loses, fails: fails)
            defer { seeks.end() }
            seeks.finished = player
            session.playedFrameBound = .seconds(2)
            session.seek(to: 5)
            session.togglePlayback()
            XCTAssertTrue(session.isPlaying)
            let stalled = await until { session.previewStalled }
            XCTAssertTrue(stalled)
            XCTAssertFalse(session.isPlaying)
            XCTAssertEqual(player.rate, 0)

            seeks.loses = 0
            seeks.fails = 0
            session.togglePlayback()
            let plays = await until { session.isPlaying && session.currentTime > 5.1 }
            XCTAssertTrue(plays, "\(session.currentTime)")
            XCTAssertFalse(player.isMuted)
            XCTAssertFalse(session.previewStalled)
            session.pausePlayback()
            await player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero)
        }
    }

    func testAFrameThatNeverComesKeepsThePictureAndSaysSo() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .seconds(2)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertGreaterThan(compositor.held, 0)
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red])
        XCTAssertFalse(session.isPlaying)

        compositor.draws(after: .milliseconds(0))
        session.togglePlayback()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.isPlaying)
    }

    /// The edit made while the video plays: what stays is the old video's last frame, then the edit's own still.
    func testASwapWhoseFrameNeverComesKeepsAPictureAndSaysSoUntilTheNextEdit() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(canvas, past: 0.6)
        session.playedFrameBound = .seconds(2)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertFalse(session.player === first)
        XCTAssertTrue(session.previewStalled)
        XCTAssertTrue(Set(seen).isSubset(of: [.green, .red]), "\(seen)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.rate, 0)

        compositor.draws(after: .milliseconds(0))
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.2)
        seen = await canvas.pictures(for: .milliseconds(150)) { !session.previewStalled && session.previewShowsCurrentEdit }
        XCTAssertFalse(session.previewStalled, "another edit starts over")
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertTrue(Set(seen).isSubset(of: [.green, .red]), "\(seen)")
    }

    func testASecondEditTakesOverFromASeekThatNeverComes() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, first = try XCTUnwrap(session.player)
        try await play(canvas, past: 0.6)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(300)) { session.player !== first }
        let second = try XCTUnwrap(session.player)
        XCTAssertFalse(second === first)
        seeks.loses = 0
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.2)
        seen += await canvas.pictures(for: .milliseconds(300)) { session.player !== second && session.previewShowsCurrentEdit }
        XCTAssertFalse(session.player === second)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.isPlaying)
        XCTAssertGreaterThan(session.currentTime, 0.6)
    }

    /// Paused, and neither the still nor the video can be drawn.
    func testAPausedSwapThatDrawsNothingKeepsThePictureAndSaysSo() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.playedFrameBound = .seconds(2)
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        canvas.stills.failAll()
        seen += await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        compositor.draws(after: .milliseconds(0))
        seen = await canvas.pictures(for: .milliseconds(150)) { !session.previewStalled }
        XCTAssertFalse(session.previewStalled, "it came after all")
        XCTAssertEqual(seen, [.red, .green])
    }

    /// The message goes with the picture that a scrub brings, though the video still draws nothing.
    func testAScrubAfterAPausedSwapThatDrewNothingTakesTheMessageAway() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.playedFrameBound = .seconds(1)
        canvas.stills.hold(next: .yellow)
        let compositor = try LateCompositor()
        defer { compositor.end() }
        trimTheLastClip(session)
        let swapped = await until { session.player !== old }
        XCTAssertTrue(swapped)
        canvas.stills.failAll()
        let stalled = await until { session.previewStalled }
        XCTAssertTrue(stalled, "setup")

        canvas.stills.hold(next: .yellow)
        session.seek(to: 2)
        try await Task.sleep(for: .milliseconds(300))
        canvas.stills.release()
        let shown = await until { session.previewShowsCurrentEdit }
        XCTAssertTrue(shown)
        XCTAssertEqual(canvas.picture(), .yellow)
        XCTAssertFalse(session.previewStalled)
    }

    // MARK: 20

    /// The playhead moves: the video plays from the right second. Only its layer has nothing to show.
    func testALayerThatNeverHasAPictureKeepsTheTappedOneAndSaysSo() async throws {
        let restoreAutomation = try ChatMessageCopyTests.enableAccessibilityAutomation()
        defer { restoreAutomation() }
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .seconds(2)
        let layers = try LateLayers()
        defer { layers.end() }

        session.togglePlayback()
        var seen = await canvas.pictures { session.currentTime > 1.2 }
        XCTAssertGreaterThan(session.currentTime, 1.2, "the right frame was composed and counts")
        canvas.stills.hold(next: .yellow)
        seen += await canvas.pictures(for: .milliseconds(300)) { session.previewStalled }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.rate, 0)
        let said = await until { Set(canvas.spoken()).isSuperset(of: ["Preview unavailable", "Retry preview"]) }
        XCTAssertTrue(said, "\(canvas.spoken())")
        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .yellow }
        XCTAssertEqual(seen, [.red, .yellow], "then the picture of the second it stopped at")

        layers.havePictures()
        session.togglePlayback()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.yellow, .green], "the next tap tries again")
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.isPlaying)
    }

    func testALayerThatIsLateAfterAPlayTapStillShowsTheVideo() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let layers = try LateLayers()
        defer { layers.end() }

        session.togglePlayback()
        var seen = await canvas.pictures(for: .milliseconds(2500)) { session.currentTime > 1.2 }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertEqual(seen, [.red], "later than every other limit")
        layers.havePictures()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.isPlaying)
    }

    func testAPauseBeforeTheLayerHasAPictureShowsThePausedSecond() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session
        let layers = try LateLayers()
        defer { layers.end() }

        session.togglePlayback()
        var seen = await canvas.pictures { session.currentTime > 1.2 }
        canvas.stills.hold(next: .yellow)
        session.togglePlayback()
        XCTAssertFalse(session.isPlaying)
        seen += await canvas.pictures(for: .milliseconds(300)) { true }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .yellow }
        XCTAssertEqual(seen, [.red, .yellow])
        XCTAssertEqual(try XCTUnwrap(session.scrubPreviewTime), session.currentTime, accuracy: 0.05)
        XCTAssertFalse(session.previewStalled)
        layers.havePictures()
        seen = await canvas.pictures(for: .milliseconds(150)) { true }
        XCTAssertEqual(seen, [.yellow])
    }

    func testASwapWhoseLayerNeverHasAPictureKeepsAPictureAndSaysSoUntilTheNextEdit() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(canvas, past: 0.6)
        session.playedFrameBound = .seconds(2)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        let swapped = session.currentTime
        seen += await canvas.pictures { session.currentTime > swapped + 0.2 }
        XCTAssertGreaterThan(session.currentTime, swapped + 0.2, "the right frame was composed and counts")
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        seen = await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertTrue(session.previewStalled)
        XCTAssertTrue(Set(seen).isSubset(of: [.green, .red]), "\(seen)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.rate, 0)

        layers.havePictures()
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.2)
        seen = await canvas.pictures(for: .milliseconds(150)) { !session.previewStalled && session.previewShowsCurrentEdit }
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertTrue(Set(seen).isSubset(of: [.green, .red]), "\(seen)")
    }

    /// A queued layer callback describes what was displayed when it fired, not necessarily when it is delivered.
    func testAStaleLayerReadyReportCannotUncoverAPlayingSwap() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(canvas, past: 0.6)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }
        trimTheLastClip(session)
        let advanced = await until {
            session.player !== old && (session.player?.currentTime().seconds ?? 0) > 0.9 && layers.asked > 0
        }
        XCTAssertTrue(advanced)
        let incoming = try XCTUnwrap(session.player)
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        _ = session.previewFrameWasShown(player: incoming, ticket: ticket, layerStartedEmpty: true)
        let held = await canvas.pictures(for: .milliseconds(250)) { true }
        XCTAssertFalse(session.previewShowsCurrentEdit, "A stale receipt must not retire the previous picture")
        XCTAssertNotNil(old.currentItem)
        XCTAssertEqual(Set(held), [.green])
        layers.havePictures()
        let shown = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(Set(shown), [.green])
        XCTAssertNil(old.currentItem)
    }

    func testASwapWhoseLayerIsLateStillShowsTheVideo() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        try await play(canvas, past: 0.6)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        seen += await canvas.pictures(for: .milliseconds(2500)) { true }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertFalse(session.previewShowsCurrentEdit)
        XCTAssertNotNil(old.currentItem, "the old video's last frame is still the picture")
        layers.havePictures()
        seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(Set(seen), [.green], "\(seen)")
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.isPlaying)
        XCTAssertNil(old.currentItem)
    }

    /// The still fails, so the video's own layer is all there is.
    func testAPausedSwapWhoseLayerHasNoPictureSaysSoUntilItHas() async throws {
        let canvas = try await openCanvas(pausedAt: 1)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.playedFrameBound = .seconds(2)
        canvas.stills.hold(next: .yellow)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }

        trimTheLastClip(session)
        var seen = await canvas.pictures { session.player !== old }
        canvas.stills.failAll()
        seen += await canvas.pictures(for: .milliseconds(500)) { session.previewStalled }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(Set(seen), [.red], "\(seen)")
        layers.havePictures()
        seen = await canvas.pictures(for: .milliseconds(150)) { !session.previewStalled }
        XCTAssertFalse(session.previewStalled, "it came after all")
        XCTAssertEqual(seen, [.red, .green])
    }

    /// The Save's kept preview has its own message and Retry.
    func testASaveWhoseVideoPlaysWithoutALayerPictureSaysSo() async throws {
        let (canvas, session, old) = try await playASaveThatMustRebuild()
        defer { canvas.close() }
        session.playedFrameBound = .milliseconds(1900)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }

        var seen = await canvas.pictures {
            session.player !== old && session.previousPreviewPresentation?.status == .slow
        }
        XCTAssertFalse(session.player === old, "the preview was rebuilt")
        XCTAssertEqual(session.previousPreviewPresentation?.status, .slow, "Retry is there")
        XCTAssertTrue(session.isPlaying)
        canvas.stills.hold(next: .yellow)
        seen += await canvas.pictures(for: .milliseconds(300)) { session.previewStalled }
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(session.previousPreviewPresentation?.status, .failed)
        XCTAssertFalse(session.isPlaying)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertEqual(seen.last, .yellow, "then the picture of the second it stopped at")
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertTrue(session.previewStalled, "and the message stays: the video itself is still missing")
    }

    func testASaveWhoseVideoGetsItsLayerPictureLateShowsIt() async throws {
        let (canvas, session, old) = try await playASaveThatMustRebuild()
        defer { canvas.close() }
        let layers = try LateLayers(besides: old)
        defer { layers.end() }

        var seen = await canvas.pictures(for: .milliseconds(300)) {
            session.player !== old && session.previousPreviewPresentation?.status == .slow
        }
        XCTAssertEqual(session.previousPreviewPresentation?.status, .slow)
        layers.havePictures()
        seen += await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertNil(session.previousPreviewPresentation)
        XCTAssertFalse(session.previewStalled)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        XCTAssertNil(old.currentItem)
    }

    func testPlayOnAFirstVideoWhoseLayerNeverHasAPictureSaysSo() async throws {
        let restoreAutomation = try ChatMessageCopyTests.enableAccessibilityAutomation()
        defer { restoreAutomation() }
        let canvas = Canvas(session: NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        defer { canvas.close() }
        let session = canvas.session, file = try await Self.take()
        session.playedFrameBound = .seconds(2)
        let layers = try LateLayers()
        defer { layers.end() }
        await session.prepareFixtureSourcePreview(url: file)
        session.player?.isMuted = true
        session.togglePlayback()
        var seen: Set<Picture> = []
        _ = await until {
            guard !session.sourcePreviewState.isFailure else { return true }
            seen.insert(canvas.picture())
            return false
        }
        XCTAssertGreaterThan(layers.asked, 0)
        XCTAssertEqual(seen, [.light], "the loading surface until then")
        XCTAssertTrue(session.sourcePreviewState.isFailure)
        XCTAssertFalse(session.isPlaying)
        let said = await until { Set(canvas.spoken()).isSuperset(of: ["Preview unavailable", "Retry"]) }
        XCTAssertTrue(said, "\(canvas.spoken())")
    }

    // MARK: 21

    /// The frame of second 0 is composed and reported while the seek is held back.
    func testAFrameOfTheWrongSecondIsNotTakenWhenTheNextOneCannotBeAskedFor() async throws {
        let (canvas, compositors, seeks) = try await swapWhileTheCompositorIsLost()
        defer { seeks.end(); compositors.end(); canvas.close() }
        let session = canvas.session
        compositors.isLost = false
        seeks.release()
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit, "its frame was found without a report")
        XCTAssertEqual(seen, [.green])
        XCTAssertTrue(session.isPlaying)
        XCTAssertFalse(session.previewStalled)
    }

    /// Its compositor is remembered: the player's clock alone would be there too early (23).
    func testAVideoThatCanNoLongerSayWhatItDrawsIsShownOnceItsClockIsThere() async throws {
        let (canvas, compositors, seeks) = try await swapWhileTheCompositorIsLost()
        defer { seeks.end(); compositors.end(); canvas.close() }
        let session = canvas.session
        seeks.release()
        let seen = await canvas.pictures(for: .milliseconds(150)) { !session.isPreparingCurrentPreview }
        XCTAssertFalse(session.isPreparingCurrentPreview)
        XCTAssertGreaterThan(seeks.landed, 0)
        XCTAssertEqual(seen, [.green])
        XCTAssertTrue(session.isPlaying)
        XCTAssertFalse(session.previewStalled)
    }

    // MARK: 23

    func testAVideoWhoseFramesTakeLongIsShownOnceItHasDrawnItsSecond() async throws {
        let frames = try SlowFrames(taking: .milliseconds(150))
        defer { frames.end() }
        let (canvas, compositors, seeks) = try await swapWhileTheCompositorIsLost()
        defer { seeks.end(); compositors.end(); canvas.close() }
        let session = canvas.session
        seeks.release()
        let seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertGreaterThan(frames.drawn, 0)
        XCTAssertEqual(seen, [.green])
        XCTAssertTrue(session.isPlaying)
    }

    func testAVideoWhoseFramesTakeLongIsOverAfterItsEndWithoutASeekReport() async throws {
        let canvas = try await openCanvas(pausedAt: nil)
        defer { canvas.close() }
        let session = canvas.session
        session.seek(to: session.playbackDuration - 0.4)
        let drawn = await until { session.scrubPreviewFrame != nil && canvas.picture() == .red }
        XCTAssertTrue(drawn, "setup")
        let seeks = try SlowSeeks(by: .milliseconds(0), reports: false), frames = try SlowFrames(taking: .milliseconds(150))
        defer { frames.end(); seeks.end() }

        session.togglePlayback()
        let over = await until { !session.isPlaying }
        XCTAssertTrue(over, "\(session.currentTime)")
        XCTAssertEqual(session.currentTime, session.playbackDuration, "the end, not a failure")
        XCTAssertGreaterThan(frames.drawn, 0)
        XCTAssertEqual(session.player?.isMuted, false)
        XCTAssertFalse(session.previewStalled)
    }

    // MARK: 24

    /// Down to the shortest clip the editor allows, and once more from its end. While the still of the end is not drawn, the
    /// last frame is all there is.
    func testAShortVideoPlaysToItsEndAndStaysOnItsLastFrame() async throws {
        for length in [1, EditorLimits.minClipSeconds] {
            let canvas = try await openCanvas(pausedAt: nil, clips: (length, length))
            defer { canvas.close() }
            let session = canvas.session
            for before in [[Picture.red], [.yellow, .light]] {
                canvas.stills.hold(next: .yellow)
                session.togglePlayback()
                XCTAssertEqual(session.currentTime, 0, "Play starts over")
                try await expectTheEnd(of: canvas, clips: 2 * length, after: before)
            }
        }
    }

    // MARK: 25

    /// The old video is the picture until the new one has its own, and it stands at its end.
    func testAnEditAfterTheEndKeepsTheLastFrameUntilTheNewPicture() async throws {
        let canvas = try await openCanvas(pausedAt: nil, clips: (1, 2))
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        canvas.stills.hold(next: .yellow)
        session.togglePlayback()
        let last = try await expectTheEnd(of: canvas, clips: 3, after: [.red], letTheStillTakeOver: false)
        trimTheLastClip(session)
        var seen = await canvas.pictures(for: .milliseconds(500)) { session.player !== old }
        XCTAssertEqual(seen, [last])
        canvas.stills.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertTrue(Set(seen).isSubset(of: [last, .yellow]) && seen.last == .yellow, "\(seen)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertFalse(session.previewStalled)
    }

    /// The new one has nothing left to play then, so it stands at its end. The old picture stays until the still of that is drawn.
    func testAnEditThatEndsTheVideoBeforeTheSecondThatPlaysNeverLeavesTheCanvasBare() async throws {
        let canvas = try await openCanvas(pausedAt: 10, clips: (longClip, EditorLimits.minClipSeconds))
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.togglePlayback()
        let plays = await until { session.isPlaying && session.scrubPreviewFrame == nil && canvas.picture() == .green }
        XCTAssertTrue(plays, "setup")
        canvas.stills.hold(next: .yellow)
        session.setClipTiming(clipID: session.timelineClips[0].id, durationS: 1)
        let seen = await canvas.pictures(for: .milliseconds(500)) { session.player !== old && !session.isPlaying }
        XCTAssertTrue(session.player !== old)
        XCTAssertEqual(seen, [.green])
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.currentTime, session.playbackDuration, accuracy: 0.01)
        XCTAssertFalse(session.previewStalled)
        canvas.stills.release()
        let after = await canvas.pictures(for: .milliseconds(500)) { canvas.picture() == .yellow && session.previewShowsCurrentEdit }
        XCTAssertTrue(after == [.green, .yellow] || after == [.yellow], "\(after)")
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(session.isPreparingCurrentPreview)
        // The old video was only the picture of that change. What plays now is the new one, to its own end.
        XCTAssertNil(session.previousPreviewPresentation)
        canvas.stills.hold(next: .yellow)
        session.togglePlayback()
        XCTAssertEqual(session.currentTime, 0, "Play starts over")
        try await expectTheEnd(of: canvas, clips: 1 + EditorLimits.minClipSeconds, after: [.yellow])
    }

    /// The still of the new end is drawn before the new video would have played anything. Nothing is left to play then: a video
    /// that starts anyway takes the still away over a layer with no picture.
    func testAnEditThatEndsTheVideoBeforeTheSecondThatPlaysKeepsTheStillOfItsEnd() async throws {
        let canvas = try await openCanvas(pausedAt: 10, clips: (longClip, EditorLimits.minClipSeconds))
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.togglePlayback()
        let plays = await until { session.isPlaying && session.scrubPreviewFrame == nil && canvas.picture() == .green }
        XCTAssertTrue(plays, "setup")
        let layers = try LateLayers(besides: old)
        defer { layers.end() }
        canvas.stills.color = .yellow
        session.setClipTiming(clipID: session.timelineClips[0].id, durationS: 1)
        let seen = await canvas.pictures(for: .seconds(1)) { session.player !== old && canvas.picture() == .yellow }
        XCTAssertEqual(seen, [.green, .yellow])
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.player?.rate, 0)
        XCTAssertEqual(session.currentTime, session.playbackDuration, accuracy: 0.01)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(session.previewStalled)
    }

    // MARK: 26

    /// It is over before its layer has had a picture: nothing plays any more, and nothing waits for good.
    func testAShortVideoThatEndsBeforeItsLayerHasAPictureIsOver() async throws {
        let canvas = try await openCanvas(pausedAt: nil, clips: (EditorLimits.minClipSeconds, EditorLimits.minClipSeconds))
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        let layers = try LateLayers(besides: old)
        defer { layers.end() }
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 2 * EditorLimits.minClipSeconds)
        session.togglePlayback()
        var seen = await canvas.pictures { session.player !== old }
        // On a slow Mac the old video is over before the new one is there. Then Play is tapped on the new one, which has no picture either.
        if !session.isPlaying { session.togglePlayback() }
        seen += await canvas.pictures(for: .milliseconds(500)) {
            (session.player?.currentTime().seconds ?? 0) > session.playbackDuration - 0.05 && session.player?.rate == 0
        }
        XCTAssertGreaterThan(layers.asked, 0)
        layers.havePictures()
        seen += await canvas.pictures(for: .milliseconds(300)) { !session.isPlaying && session.previewShowsCurrentEdit }
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.currentTime, session.playbackDuration, accuracy: 0.05)
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(Set(seen).isSubset(of: [.red, .blue, .light]), "second 0 is where Play was tapped: \(seen)")
        canvas.stills.hold(next: .yellow)
        session.togglePlayback()
        XCTAssertEqual(session.currentTime, 0, "Play starts over")
        try await expectTheEnd(of: canvas, clips: 3 * EditorLimits.minClipSeconds, after: [.red, .light])
    }

    /// The new video plays from second 0, and has reported that, under the picture of the old one.
    private func swapWhileTheCompositorIsLost() async throws -> (canvas: Canvas, compositors: LostCompositors, seeks: SlowSeeks) {
        let canvas = try await openCanvas(pausedAt: nil)
        do {
            let session = canvas.session, old = try XCTUnwrap(session.player)
            try await play(canvas, past: 0.6)
            let seeks = try SlowSeeks(by: .milliseconds(0))
            seeks.holds = true
            let compositors: LostCompositors
            do { compositors = try LostCompositors() } catch { seeks.end(); throw error }
            trimTheLastClip(session)
            var seen = await canvas.pictures { session.player !== old }
            compositors.isLost = true
            seen += await canvas.pictures { (session.player?.currentTime().seconds ?? 0) > 0.2 }
            XCTAssertGreaterThan(compositors.asked, 0)
            XCTAssertEqual(seeks.landed, 0)
            XCTAssertFalse(session.previewShowsCurrentEdit)
            XCTAssertTrue(session.isPreparingCurrentPreview)
            XCTAssertEqual(Set(seen), [.green], "\(seen)")
            return (canvas, compositors, seeks)
        } catch {
            canvas.close()
            throw error
        }
    }

    /// Retry makes a new video: the one that lost its seek would lose the next one too.
    func testRetryAfterASeekThatNeverCameBringsThePreviewBack() async throws {
        let (canvas, _, _) = try await openASavedEdit(savedClip: "source")
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0), fails: .max)
        defer { seeks.end() }

        session.togglePlayback()
        var seen = await canvas.pictures { session.previewStalled }
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red])
        let stalled = session.player?.currentItem
        seeks.fails = 0
        let retry = Task { await session.retryPreview() }
        seen = await canvas.pictures(for: .milliseconds(300)) { !session.previewStalled && session.previewShowsCurrentEdit }
        await retry.value
        XCTAssertFalse(session.previewStalled)
        XCTAssertTrue(session.previewShowsCurrentEdit)
        XCTAssertFalse(session.player?.currentItem === stalled)
        XCTAssertFalse(seen.contains(.black), "\(seen)")
        session.togglePlayback()
        let second = session.currentTime
        let plays = await until { session.isPlaying && session.currentTime > second + 0.2 }
        XCTAssertTrue(plays)
    }

    // MARK: 18

    /// The player plays from the start for most of a second. Then an ordinary pause and Play, which need no seek.
    func testALateSeekIsNotHeardFromTheWrongSecond() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        let wrong = await until { ears.played.contains(.low) }
        XCTAssertTrue(wrong, "setup: it plays from where it stood")
        seeks.release()
        var heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.high])
        XCTAssertEqual(try XCTUnwrap(ears.unmutedAt), 4, accuracy: 0.15, "its first sound is not cut")

        session.pausePlayback()
        ears.forget()
        session.togglePlayback()
        XCTAssertFalse(ears.muted, "an ordinary resume is heard at once")
        heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.high])
    }

    /// KRI-1986: just after a pause and Play the player can report `.playing` while its `rate` still says 0. It has not stopped.
    /// The tapped second is a minute away: the video cannot get there by itself, however long a busy Mac holds the app up.
    func testALateRateDoesNotUncoverOrUnmuteTheWrongSecond() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 60)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        try reportPlayingWithALateRate(session)
        var seen = await canvas.pictures(for: .milliseconds(300)) { ears.played.contains(.low) }
        XCTAssertTrue(ears.played.contains(.low), "setup: it plays from where it stood")
        XCTAssertEqual(seen, [.red])
        XCTAssertEqual(ears.heard, [])
        XCTAssertTrue(session.isPlaying)

        seeks.release()
        seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() == .green && ears.heard.contains(.high) }
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertEqual(ears.heard, [.high])
        XCTAssertTrue(session.isPlaying)
        XCTAssertGreaterThanOrEqual(session.currentTime, 60)
    }

    /// The same when the seek never comes: the wait still ends in the message, on the picture of the tapped second.
    func testALateRateWithALostSeekStillSaysSo() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 60)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .milliseconds(500)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        session.togglePlayback()
        try reportPlayingWithALateRate(session)
        var audible = false
        let seen = await canvas.pictures(for: .milliseconds(300)) {
            if !session.previewStalled, !ears.muted { audible = true }
            return session.previewStalled
        }
        XCTAssertGreaterThan(seeks.lost, 0, "setup: Play's seek was lost")
        XCTAssertTrue(session.previewStalled)
        XCTAssertEqual(seen, [.red])
        XCTAssertFalse(audible, "muted until it says so")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.currentTime, 60, accuracy: 0.05)
    }

    private func reportPlayingWithALateRate(_ session: NativeEditorSession) throws {
        let player = try XCTUnwrap(session.player), late = try LateRateReports()
        XCTAssertEqual(player.rate, 0, "setup")
        session.reconcilePlaybackState(.playing)
        late.end()
        XCTAssertNotEqual(player.rate, 0, "setup: it does play")
    }

    /// KRI-1989: the video stands at a later second, yellow and high, and the creator has gone back to an earlier one, green
    /// and low. The player says the tapped second as soon as it is sent there, long before it shows it.
    func testPlayAfterGoingBackNeverShowsWhereTheVideoStood() async throws {
        for (second, later) in [(1, 8), (5.6, 6.05)] {
            let (canvas, _) = try await openCanvasGoingBack(to: second, from: later)
            defer { canvas.close() }
            let session = canvas.session
            let compositor = try LateCompositor()
            defer { compositor.end() }

            session.togglePlayback()
            var seen = await canvas.pictures(for: .milliseconds(1200)) { compositor.held > 0 }
            XCTAssertGreaterThan(compositor.held, 0, "setup: its frame is late")
            XCTAssertEqual(seen, [.red], "back to \(second): the picture stays until the video has drawn its second")
            compositor.draws(after: .milliseconds(0))
            seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() != .red || session.previewStalled }
            XCTAssertFalse(session.previewStalled, "back to \(second)")
            XCTAssertTrue(session.isPlaying)
            // From 5.6 it is soon at the yellow part by itself.
            if second == 1 { XCTAssertEqual(seen, [.red, .green]) } else { XCTAssertNotEqual(seen.last, .red) }
        }
    }

    /// The player already plays from the later second when its seek gets through.
    func testPlayAfterGoingBackIsNotHeardFromWhereTheVideoStood() async throws {
        let (canvas, ears) = try await openCanvasGoingBack(to: 1, from: 8)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        let wrong = await until { ears.played.contains(.high) }
        XCTAssertTrue(wrong, "setup: it plays from where it stood")
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(ears.heard, [])
        seeks.release()
        let seen = await canvas.pictures(for: .milliseconds(300)) { ears.heard.contains(.low) && canvas.picture() == .green }
        XCTAssertEqual(ears.heard, [.low], "\(ears.heardFrom ?? -1)")
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertEqual(try XCTUnwrap(ears.unmutedAt), 1, accuracy: 0.15, "its first sound is not cut")
    }

    /// AVPlayer can leave the seek's completion out: what is drawn has to do.
    func testPlayAfterGoingBackUncoversTheVideoWithoutASeekReport() async throws {
        let (canvas, _) = try await openCanvasGoingBack(to: 1, from: 8)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0), reports: false)
        defer { seeks.end() }

        session.togglePlayback()
        let seen = await canvas.pictures(for: .milliseconds(150)) { canvas.picture() != .red || session.previewStalled }
        XCTAssertFalse(session.previewStalled)
        XCTAssertEqual(seen, [.red, .green])
        XCTAssertTrue(session.isPlaying)
    }

    /// The server's video has no compositor to say what it has drawn: only its clock, and that says the tapped second at once.
    func testPlayAfterGoingBackInAFinishedVideoIsNotHeardFromWhereItStood() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations(), initialPlaybackURL: try await Self.takeWithSound(yellowFrom: 6))
        let canvas = Canvas(session: session)
        defer { canvas.close() }
        let player = try XCTUnwrap(session.player)
        let ready = await until { session.canDisplayCurrentPlayer && player.currentItem?.status == .readyToPlay && session.playbackDuration > 9 }
        XCTAssertTrue(ready, "setup")
        await player.seek(to: CMTime(seconds: 8, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        let ears = Ears(session), seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }
        seeks.finished = player

        seeks.holds = true
        session.seek(to: 1)
        session.togglePlayback()
        let wrong = await until { ears.played.contains(.high) }
        XCTAssertTrue(wrong, "setup: it plays from where it stood")
        try await Task.sleep(for: .milliseconds(200))
        seeks.release()
        let heard = await until { ears.heard.contains(.low) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.low], "\(ears.heardFrom ?? -1)")
        XCTAssertEqual(try XCTUnwrap(ears.unmutedAt), 1, accuracy: 0.3)
        XCTAssertGreaterThanOrEqual(try XCTUnwrap(ears.unmutedWhen), try XCTUnwrap(seeks.landedWhen), "muted until it is there")
    }

    private func openCanvasGoingBack(to second: TimeInterval, from later: TimeInterval) async throws -> (Canvas, Ears) {
        let canvas = try await openCanvas(pausedAt: second, take: Self.takeWithSound(yellowFrom: 6), muted: false)
        let player = try XCTUnwrap(canvas.session.player)
        await player.seek(to: CMTime(seconds: later, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        let stands = await until { canvas.session.sourcePreview?.lastDrawnSecond.map { abs($0 - later) < 0.1 } ?? false }
        guard stands else { throw NotReady(description: "it stands at \(player.currentTime().seconds)") }
        return (canvas, Ears(canvas.session))
    }

    func testASeekThePlayerNeverReportsIsHeardOnceItsSecondIsDrawn() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session
        let seeks = try SlowSeeks(by: .milliseconds(0), reports: false)
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        let wrong = await until { ears.played.contains(.low) }
        XCTAssertTrue(wrong, "setup: it plays from where it stood")
        seeks.release()
        let heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.high])
    }

    func testAnOrdinaryPlayIsHeardFromItsSecond() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session

        session.togglePlayback()
        let heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(try XCTUnwrap(ears.unmutedAt), 4, accuracy: 0.15, "its first sound is not cut")
        XCTAssertEqual(try XCTUnwrap(ears.heardFrom), 4, accuracy: 0.5)
        XCTAssertEqual(ears.heard, [.high])
    }

    func testASeekThatNeverComesIsNotHeard() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session
        session.playedFrameBound = .seconds(3)
        let seeks = try SlowSeeks(by: .milliseconds(0), loses: .max)
        defer { seeks.end() }

        session.togglePlayback()
        let stalled = await until { session.previewStalled }
        XCTAssertTrue(stalled)
        XCTAssertTrue(ears.played.contains(.low), "setup: it did play from where it stood")
        XCTAssertEqual(ears.heard, [])
        // What the stopped player had left to process counts as heard now that it is no longer muted.
        ears.forget()
        seeks.loses = 0
        seeks.fails = 1
        session.togglePlayback()
        let heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard, "the next tap, whose first seek fails")
        XCTAssertEqual(ears.heard, [.high])
    }

    func testASwappedVideoIsNotHeardFromItsStart() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session, old = try XCTUnwrap(session.player)
        session.togglePlayback()
        let plays = await until { ears.heard == [.high] && session.currentTime > 4.1 }
        XCTAssertTrue(plays, "setup")
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        trimTheLastClip(session)
        let wrong = await until { session.player !== old && ears.played.contains(.low) }
        XCTAssertTrue(wrong, "setup: the new one plays from its start")
        let second = session.currentTime
        seeks.release()
        let heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.high])
        XCTAssertEqual(try XCTUnwrap(ears.unmutedAt), second, accuracy: 0.15, "its first sound is not cut")
        XCTAssertTrue(session.isPlaying)
    }

    func testAPlayerThatReportsItsMuteLateCanStillBeHeardAfterTheSeek() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session
        let reports = try LateMuteReports()
        defer { reports.end() }

        session.togglePlayback()
        XCTAssertTrue(ears.muted, "setup: it was told to be silent")
        let heard = await until { ears.heard.contains(.high) }
        XCTAssertTrue(heard)
        XCTAssertEqual(ears.heard, [.high])
    }

    /// The level is the creator's and is not touched: what they turned down stays down.
    func testAVideoTurnedDownStaysSilentAfterALateSeek() async throws {
        let (canvas, ears) = try await openCanvasWithSound(pausedAt: 4)
        defer { canvas.close() }
        let session = canvas.session
        session.player?.volume = 0
        let seeks = try SlowSeeks(by: .milliseconds(0))
        defer { seeks.end() }

        seeks.holds = true
        session.togglePlayback()
        let wrong = await until { ears.played.contains(.low) }
        XCTAssertTrue(wrong, "setup: it plays from where it stood")
        seeks.release()
        let played = await until { !ears.muted && ears.played.contains(.high) }
        XCTAssertTrue(played)
        XCTAssertEqual(ears.heard, [])
        XCTAssertEqual(session.player?.volume, 0)
    }

    /// Where the creator's levels are: a song heard alone has the player's own, and with the clip's sound both are in the mix.
    /// Muted: the song is at 0, over a clip whose sound is off.
    private enum Level: CaseIterable {
        case song, mix, muted
        var ofTheSong: Double { self == .muted ? 0 : 0.4 }
        /// How many of the two, the song and the clip, can be heard.
        var heard: Int { self == .mix ? 2 : self == .song ? 1 : 0 }
    }

    /// Paused while Play's seek is on its way, which lands meanwhile, and played again.
    func testTheCreatorsLevelIsTheSameAfterAPauseBeforeTheSeekLands() async throws {
        for level in Level.allCases {
            let (canvas, ears) = try await openCanvasTurnedDown(level)
            defer { canvas.close() }
            let session = canvas.session
            let seeks = try SlowSeeks(by: .milliseconds(0))
            defer { seeks.end() }

            seeks.holds = true
            session.togglePlayback()
            let wrong = await until { ears.played.contains(.low) }
            XCTAssertTrue(wrong, "setup: it plays from where it stood, \(level)")
            session.pausePlayback()
            seeks.release()
            let sounds = await until { !ears.muted }
            XCTAssertTrue(sounds, "\(level)")
            session.togglePlayback()
            await expectTheCreators(level, session, ears)
        }
    }

    /// Both edits come while the video plays, the second before the seek of the first one's video has landed.
    func testTheCreatorsLevelIsTheSameAfterASecondEditTakesOver() async throws {
        for level in Level.allCases {
            let (canvas, ears) = try await openCanvasTurnedDown(level)
            defer { canvas.close() }
            let session = canvas.session, clip = session.timelineClips[0].id
            session.togglePlayback()
            await expectTheCreators(level, session, ears, "setup")
            let seeks = try SlowSeeks(by: .milliseconds(0))
            defer { seeks.end() }

            seeks.holds = true
            for (length, edit) in [(longClip - 0.2, "the first edit"), (longClip - 0.4, "the second edit")] {
                let old = session.player
                session.setClipTiming(clipID: clip, durationS: length)
                let wrong = await until { session.player !== old && ears.played.contains(.low) }
                XCTAssertTrue(wrong, "setup: \(edit)'s video plays from its start, \(level)")
            }
            seeks.release()
            await expectTheCreators(level, session, ears)
        }
    }

    func testTheCreatorsLevelIsTheSameAfterRetry() async throws {
        for level in Level.allCases {
            let (canvas, ears) = try await openCanvasTurnedDown(level)
            defer { canvas.close() }
            let session = canvas.session, lost = session.player
            let seeks = try SlowSeeks(by: .milliseconds(0), fails: .max)
            defer { seeks.end() }

            session.togglePlayback()
            let stalled = await until { session.previewStalled }
            XCTAssertTrue(stalled, "setup, \(level)")
            XCTAssertEqual(ears.heard, [], "\(level)")
            seeks.fails = 0
            await session.retryPreview()
            let new = await until { session.player !== lost && session.previewShowsCurrentEdit }
            XCTAssertTrue(new, "Retry makes a new video, \(level)")
            session.togglePlayback()
            await expectTheCreators(level, session, ears)
        }
    }

    // MARK: Rig

    /// From a tap on Play to the end, with the still of the end held back: the pictures of the video in their order, never black,
    /// the card not before its second, and the last frame stays. `before`: the still Play was tapped on and, when it starts over
    /// from the end, the frame the video stands on. To a creator those two are the same picture; only the tests paint them apart.
    /// A Mac that is more than the 1.6 s of the card behind never shows it. Then the last frame of the new video it did show has
    /// to stay. No frame outlasts that: once the still of the end is let through, it takes over and stays. It has another colour
    /// than what was there before Play.
    @discardableResult
    private func expectTheEnd(of canvas: Canvas, clips total: Double, after before: [Picture], letTheStillTakeOver: Bool = true, line: UInt = #line) async throws -> Picture {
        let session = canvas.session, player = try XCTUnwrap(session.player)
        var seen: [(picture: Picture, second: Double)] = [], times: [String] = [], looksAtTheEnd = 0
        let start = ContinuousClock.now
        var looked = start, longestGap = Duration.zero
        _ = await until(every: .milliseconds(5), tries: 12_000) {
            let now = ContinuousClock.now, picture = canvas.picture()
            longestGap = max(longestGap, now - looked)
            looked = now
            if picture != seen.last?.picture {
                seen.append((picture, player.currentTime().seconds))
                times.append((now - start).formatted(.units(allowed: [.milliseconds], width: .narrow)))
            }
            if !session.isPlaying { looksAtTheEnd += 1 }
            return looksAtTheEnd > (picture == .light ? 100 : 400)
        }
        let trace = zip(seen, times).map { "\($0.picture) at \(String(format: "%.2f", $0.second)) (\($1))" }.joined(separator: ", ")
        var order = before.map { ($0, Double.infinity) }
        for clip in session.timelineClips { order += [(.blue, clip.start), (.green, clip.start + 0.4)] }
        order.append((.light, total))
        var behind = 0.0, last = Double.infinity
        for (picture, second) in seen {
            guard let next = order.firstIndex(where: { $0.0 == picture }) else {
                XCTFail("\(picture) does not belong there: \(trace)", line: line)
                break
            }
            behind = max(behind, second - order[next].1)
            if order[next].1 == total { XCTAssertGreaterThan(second, total - 0.1, "the card is not early: \(trace)", line: line) }
            last = order[next].1
            order.removeFirst(next + 1)
        }
        let keptUp = longestGap < .milliseconds(50) && behind < 0.3
        print("THE END: \(keptUp ? "kept up" : "behind"), longest gap \(longestGap), screen \(behind) s behind: \(trace)")
        if keptUp { XCTAssertEqual(seen.last?.picture, .light, "the last frame stays: \(trace)", line: line) }
        // With a second and more between two looks the whole video can pass before the screen has any frame of it.
        if longestGap < .seconds(1) { XCTAssertTrue(last.isFinite, "what was there before Play is gone: \(trace)", line: line) }
        XCTAssertFalse(session.isPlaying, trace, line: line)
        XCTAssertEqual(session.currentTime, session.playbackDuration, "the playhead", line: line)
        XCTAssertEqual(session.playbackDuration, total + 1.6, accuracy: 0.05, "the clips and the card", line: line)
        let recipe = try XCTUnwrap(session.displayedSourcePreviewRecipe, line: line)
        XCTAssertEqual(TimelineMath.totalDuration(of: recipe), total, accuracy: 0.001, "what an export gets", line: line)
        if letTheStillTakeOver {
            let still = before.first == .yellow ? Picture.red : .yellow, letThrough = ContinuousClock.now
            canvas.stills.hold(next: still == .red ? .red : .yellow)
            canvas.stills.release()
            var tookOver = "never"
            let after = await canvas.pictures(for: .milliseconds(500)) {
                guard canvas.picture() == still else { return false }
                tookOver = "\(ContinuousClock.now - letThrough)"
                return true
            }
            print("THE STILL OF THE END: let through after \(letThrough - start), there \(tookOver) later: \(after)")
            XCTAssertTrue(after.last == still && after.dropLast().allSatisfy { $0 == seen.last?.picture }, "\(trace), then \(after)", line: line)
        }
        XCTAssertFalse(session.isPlaying, line: line)
        XCTAssertFalse(session.previewStalled, line: line)
        XCTAssertEqual(session.sourcePreviewState, .ready, line: line)
        return try XCTUnwrap(seen.last?.picture, line: line)
    }

    /// It plays from the right second, and as loud as the creator set it.
    private func expectTheCreators(_ level: Level, _ session: NativeEditorSession, _ ears: Ears, _ when: String = "", line: UInt = #line) async {
        let when = "\(level) \(when)", plays = await until { ears.playsAll(.high) && !ears.muted }
        XCTAssertTrue(plays, when, line: line)
        XCTAssertFalse(ears.heard.contains(.low), "the wrong second is not heard, \(when)", line: line)
        // Some more of it, now that nothing but the creator's own level can keep it quiet.
        ears.forget()
        let goesOn = await until { ears.playsAll(.high) }
        XCTAssertTrue(goesOn, when, line: line)
        XCTAssertFalse(ears.heard.contains(.low), when, line: line)
        XCTAssertEqual(ears.levels.count, level.heard, when, line: line)
        for heard in ears.levels { XCTAssertEqual(heard, 0.4, accuracy: 0.04, when, line: line) }
        XCTAssertEqual(session.player?.volume, session.liveSongVolumeActive ? Float(level.ofTheSong) : 1, when, line: line)
        XCTAssertFalse(ears.muted, when, line: line)
    }

    /// A creator's song over their clip, each at 0.4 of its level where it can be heard.
    private func openCanvasTurnedDown(_ level: Level) async throws -> (Canvas, Ears) {
        Canvas.stills = Stills()
        let (session, _, _) = try await NativeEditorSessionTests().userSongSession(
            mode: "background", caps: ["volume": true], videoDuration: longClip, originalAudio: true, savedOriginalLevel: level == .mix ? 0.4 : 0,
            song: (file: Data(contentsOf: Self.tones()), clip: Self.takeWithSound(), length: longClip, stills: Canvas.stills.render))
        let canvas = Canvas(session: session)
        session.setUserSongVolume(level.ofTheSong)
        session.seek(to: 4)
        let shown = await until { session.previewShowsCurrentEdit && canvas.picture() == .red }
        guard shown, session.liveSongVolumeActive == (level != .mix) else {
            canvas.close()
            throw NotReady(description: "\(level): \(canvas.picture()), \(session.sourcePreviewState), \(session.liveSongVolumeActive)")
        }
        return (canvas, Ears(session))
    }

    /// The Save's video has just landed over a newer text edit while the preview plays, and its clip is other footage.
    private func playASaveThatMustRebuild() async throws -> (canvas: Canvas, session: NativeEditorSession, old: AVPlayer) {
        let (canvas, server, published) = try await openASavedEdit(savedClip: "other", length: 30)
        do {
            let session = canvas.session, old = try XCTUnwrap(session.player)
            server.authoritativeVariant?["render_generation_id"] = .string("generation-1")
            await session.save()
            session.updateTextContent(id: NativeEditorSessionTests.keepTextID, content: "LISBON TONIGHT")
            let settled = await until { session.saveState == .previewPending && session.previewShowsCurrentEdit && canvas.picture() == .red }
            XCTAssertTrue(settled, "setup: the edit is on screen while the Save's video renders")
            // Where frames take long to draw, the first one can come when most of the clip is over. Then once more.
            var plays = false
            for _ in 0..<5 {
                session.togglePlayback()
                _ = await until { !session.isPlaying || (session.scrubPreviewFrame == nil && session.currentTime > 0.9) }
                plays = session.isPlaying && session.currentTime < 2.5
                if plays { break }
                session.seek(to: 0.8)
                _ = await until { session.scrubPreviewFrame != nil && canvas.picture() == .red }
            }
            XCTAssertTrue(plays, "setup")
            XCTAssertTrue(session.applyPreviewVariant(published, generation: "generation-2"))
            return (canvas, session, old)
        } catch {
            canvas.close()
            throw error
        }
    }

    /// The Save's video has just landed over a newer text edit, and its clip has to be converted first.
    private func saveAnHDRClipNotConvertedYet(length: Double = 2) async throws -> (canvas: Canvas, copy: URL, old: AVPlayer) {
        let (canvas, server, published) = try await openASavedEdit(savedClip: "other", converted: false, length: length)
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

    private func openASavedEdit(savedClip: String, converted: Bool = true, length: Double = 2) async throws
        -> (canvas: Canvas, server: EditorCommitSpy, published: [String: JSONValue]) {
        Canvas.stills = Stills()
        let (session, server, published) = try await NativeEditorSessionTests.keepPreviewSession(keep: true, savedClip: savedClip, converted: converted, length: length, compactHDR: savedClip == "other",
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

    private func openCanvasWithSound(pausedAt second: TimeInterval) async throws -> (Canvas, Ears) {
        let canvas = try await openCanvas(pausedAt: second, take: Self.takeWithSound(), muted: false)
        return (canvas, Ears(canvas.session))
    }

    /// The second clip starts blue and low again, and the light Kria card closes the video. A GitHub Mac needs up to 10 s to
    /// build a preview and can stand still for 44 s, and tests whose video was that far by then took both for faults (KRI-1939).
    private static let longClip = 90.0
    private var longClip: Double { Self.longClip }
    private func openCanvas(pausedAt second: TimeInterval?, clips: (first: Double, last: Double)? = nil, take: URL? = nil,
                            muted: Bool = true) async throws -> Canvas {
        Canvas.stills = Stills()
        var draft = NativeEditorUITestFixtures.draft(for: .sourceText)
        draft.clips[0].sourceDuration = Self.longClip + 0.5
        let canvas = Canvas(session: NativeEditorSession(draft: draft,
                                                         operations: LocalEditorOperations(), previewFrameRenderer: Canvas.stills.render))
        canvas.session.setClipTiming(clipID: canvas.session.timelineClips[0].id, durationS: clips?.first ?? Self.longClip)
        if let clips { canvas.session.setClipTiming(clipID: canvas.session.timelineClips[1].id, durationS: clips.last) }
        let clip = if let take { take } else { try await Self.take() }
        await canvas.session.prepareFixtureSourcePreview(url: clip)
        if muted { canvas.session.player?.isMuted = true }
        if let second { canvas.session.seek(to: second) }
        let shown = await until { canvas.session.previewShowsCurrentEdit && canvas.picture() == .red }
        guard shown else {
            canvas.close()
            throw NotReady(description: "the preview did not open: \(canvas.picture()), \(canvas.session.sourcePreviewState)")
        }
        return canvas
    }

    private func play(_ canvas: Canvas, past second: TimeInterval) async throws {
        let session = canvas.session
        session.seek(to: 0)
        session.togglePlayback()
        // The player's clock can lead the display on a busy simulator. Start the edit only
        // once the green frame that the test requires us to preserve is actually on screen.
        let reached = await until {
            session.isPlaying && session.currentTime > second && session.scrubPreviewFrame == nil && canvas.picture() == .green
        }
        guard reached else { throw NotReady(description: "played only to \(session.currentTime)") }
    }

    private func trimTheLastClip(_ session: NativeEditorSession) {
        session.setClipTiming(clipID: session.timelineClips[1].id, durationS: 1.5)
    }

    private func until(every pause: Duration = .milliseconds(20), tries: Int = 3000, _ condition: @MainActor () -> Bool) async -> Bool {
        for _ in 0..<tries {
            if condition() { return true }
            try? await Task.sleep(for: pause)
        }
        return condition()
    }

    private static var takeWithSoundFile: URL?
    private static var takeWithALaterPartAndSoundFile: URL?
    /// The same take with a low tone before second 2.5 and a high one after it, both far too quiet to be heard in a room.
    private static func takeWithSound(yellowFrom later: Double? = nil) async throws -> URL {
        if let made = later == nil ? takeWithSoundFile : takeWithALaterPartAndSoundFile { return made }
        let picture = AVURLAsset(url: try await take(yellowFrom: later)), folder = FileManager.default.temporaryDirectory
        let both = AVMutableComposition(), sound = AVURLAsset(url: try tones())
        for (asset, type) in [(picture, AVMediaType.video), (sound, .audio)] {
            let track = try Self.unwrapped(await asset.loadTracks(withMediaType: type).first)
            let range = CMTimeRange(start: .zero, duration: try await picture.load(.duration))
            try both.addMutableTrack(withMediaType: type, preferredTrackID: kCMPersistentTrackID_Invalid)?.insertTimeRange(range, of: track, at: .zero)
        }
        let url = folder.appendingPathComponent("swap-take-sound-\(UUID().uuidString).mov")
        let export = try XCTUnwrap(AVAssetExportSession(asset: both, presetName: AVAssetExportPresetPassthrough))
        try await export.export(to: url, as: .mov)
        if later == nil { takeWithSoundFile = url } else { takeWithALaterPartAndSoundFile = url }
        return url
    }
    private static func tones() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("swap-tones-\(UUID().uuidString).wav")
        let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 1))
        let file = try AVAudioFile(forWriting: url, settings: format.settings)
        let samples = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount((longClip + 0.5) * 44_100)))
        samples.frameLength = samples.frameCapacity
        let channel = try XCTUnwrap(samples.floatChannelData)[0]
        for index in 0..<Int(samples.frameLength) {
            let second = Double(index) / 44_100
            channel[index] = Ears.full * Float(sin(2 * .pi * (second < 2.5 ? Ears.lowHertz : Ears.highHertz) * second))
        }
        try file.write(from: samples)
        file.close()
        return url
    }
    private static func unwrapped<Value>(_ value: Value?) throws -> Value { try XCTUnwrap(value) }

    private static var takeFile: URL?
    private static var takeWithALaterPartFile: URL?
    /// Blue for its first 0.4 s, then green: the new player's second 0 can be told from the second the creator is on.
    private static func take(yellowFrom later: Double? = nil) async throws -> URL {
        if let made = later == nil ? takeFile : takeWithALaterPartFile { return made }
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
        for index in 0..<Int((longClip + 0.5) * 30) {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixels = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(pixels, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixels), width: 90, height: 160, bitsPerComponent: 8,
                bytesPerRow: CVPixelBufferGetBytesPerRow(pixels), space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor((index < 12 ? UIColor.blue : Double(index) / 30 >= later ?? .infinity ? .yellow : .green).cgColor)
            context.fill(CGRect(x: 0, y: 0, width: 90, height: 160))
            CVPixelBufferUnlockBaseAddress(pixels, [])
            XCTAssertTrue(adaptor.append(pixels, withPresentationTime: CMTime(value: Int64(index), timescale: 30)))
        }
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
        if later == nil { takeFile = url } else { takeWithALaterPartFile = url }
        return url
    }
}

/// What most of the canvas shows.
private enum Picture: String, CustomStringConvertible {
    case black, blue, green, red, yellow
    /// The loading surface, and the Kria card at the end of a video.
    case light
    case other
    var description: String { rawValue }
}

/// The paused pictures the editor asks for, each one flat colour, handed out when the test says so.
@MainActor private final class Stills {
    private struct Failure: Error {}
    var color = UIColor.red
    private var holds = false, fails = false
    private var waiting: [(time: CMTime, continuation: CheckedContinuation<NativePreviewFrame, Error>)] = []

    func hold(next color: UIColor) { self.color = color; holds = true; fails = false }
    func release() {
        holds = false
        fails = false
        for request in waiting { request.continuation.resume(returning: picture(at: request.time)) }
        waiting = []
    }
    /// The next ones too: on a slow Mac a swap is there before the still it asks for.
    func failAll() {
        fails = true
        for request in waiting { request.continuation.resume(throwing: Failure()) }
        waiting = []
    }
    func render(_ generator: AVAssetImageGenerator, _ time: CMTime) async throws -> NativePreviewFrame {
        // A drag's frames are drawn at 640 on the long side; no test here drags.
        guard max(generator.maximumSize.width, generator.maximumSize.height) > 640 else { throw Failure() }
        guard !fails else { throw Failure() }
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

/// Every frame takes this long to draw, one after the other.
@MainActor private final class SlowFrames {
    private nonisolated final class Count: @unchecked Sendable {
        private let lock = NSLock()
        private var count = 0
        var value: Int { lock.withLock { count } }
        func add() { lock.withLock { count += 1 } }
    }
    private let count = Count(), method: Method, real: IMP
    var drawn: Int { count.value }

    init(taking time: DispatchTimeInterval) throws {
        typealias Start = @convention(c) (AnyObject, Selector, AnyObject) -> Void
        let start = #selector(AVVideoCompositing.startRequest(_:))
        method = try XCTUnwrap(class_getInstanceMethod(XCTUnwrap(NSClassFromString("KriaMediaEngine.RecipeVideoCompositor")), start))
        real = method_getImplementation(method)
        let draw = unsafeBitCast(real, to: Start.self), count = count, queue = DispatchQueue(label: "slow-frames")
        let slow: @convention(block) (AnyObject, AnyObject) -> Void = { compositor, request in
            nonisolated(unsafe) let compositor = compositor, request = request
            queue.async {
                _ = DispatchSemaphore(value: 0).wait(timeout: .now() + time)
                count.add()
                draw(compositor, start, request)
            }
        }
        method_setImplementation(method, imp_implementationWithBlock(slow))
    }
    func end() { method_setImplementation(method, real) }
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

/// The canvas's layers say that they have no picture yet, whatever the compositor drew for them, until the test lets them.
@MainActor private final class LateLayers {
    private nonisolated final class State: @unchecked Sendable {
        private let lock = NSLock()
        private var isLate = true, count = 0
        private let layers = NSHashTable<AVPlayerLayer>.weakObjects()
        var asked: Int { lock.withLock { count } }
        func isLate(for layer: AVPlayerLayer) -> Bool {
            lock.withLock {
                guard isLate else { return false }
                count += 1
                layers.add(layer)
                return true
            }
        }
        func end() -> [AVPlayerLayer] { lock.withLock { isLate = false; defer { layers.removeAllObjects() }; return layers.allObjects } }
    }
    private let state = State(), method: Method, real: IMP
    /// How often a layer that would have had one, or not yet, was asked for its picture and said no.
    var asked: Int { state.asked }

    /// `old`: the video on screen now, which keeps its picture.
    init(besides old: AVPlayer? = nil) throws {
        typealias Ready = @convention(c) (AnyObject, Selector) -> Bool
        let ready = #selector(getter: AVPlayerLayer.isReadyForDisplay)
        method = try XCTUnwrap(class_getInstanceMethod(AVPlayerLayer.self, ready))
        real = method_getImplementation(method)
        let says = unsafeBitCast(real, to: Ready.self), state = state
        nonisolated(unsafe) weak var spared = old
        let late: @convention(block) (AVPlayerLayer) -> Bool = { layer in
            // The app the tests run in plays the videos of its own first screen meanwhile.
            guard let player = layer.player, player.currentItem?.videoComposition != nil, player !== spared,
                  state.isLate(for: layer) else { return says(layer, ready) }
            return false
        }
        method_setImplementation(method, imp_implementationWithBlock(late))
    }
    /// They say so to whoever watches them, as `AVPlayerLayer` does.
    func havePictures() {
        for layer in state.end() {
            layer.willChangeValue(for: \.isReadyForDisplay)
            layer.didChangeValue(for: \.isReadyForDisplay)
        }
    }
    func end() {
        _ = state.end()
        method_setImplementation(method, real)
    }
}

/// While they are lost, a video cannot say which compositor draws it, so nobody can ask that one for its next frame.
@MainActor private final class LostCompositors {
    private nonisolated final class State: @unchecked Sendable {
        private let lock = NSLock()
        private var lost = false, count = 0
        var isLost: Bool { get { lock.withLock { lost } } set { lock.withLock { lost = newValue } } }
        var asked: Int { lock.withLock { count } }
        func ask() -> Bool { lock.withLock { if lost { count += 1 }; return lost } }
    }
    private let state = State(), method: Method, real: IMP
    var isLost: Bool { get { state.isLost } set { state.isLost = newValue } }
    var asked: Int { state.asked }

    init() throws {
        typealias Compositor = @convention(c) (AnyObject, Selector) -> AnyObject?
        let compositor = #selector(getter: AVPlayerItem.customVideoCompositor)
        method = try XCTUnwrap(class_getInstanceMethod(AVPlayerItem.self, compositor))
        real = method_getImplementation(method)
        let finds = unsafeBitCast(real, to: Compositor.self), state = state
        let found: @convention(block) (AVPlayerItem) -> AnyObject? = { item in state.ask() ? nil : finds(item, compositor) }
        method_setImplementation(method, imp_implementationWithBlock(found))
    }
    func end() { method_setImplementation(method, real) }
}

/// Which tones of `takeWithSound` the editor's player plays, and which of them can be heard.
@MainActor private final class Ears {
    enum Tone { case low, high }
    nonisolated static let lowHertz = 300.0, highHertz = 3000.0, full: Float = 0.003

    private nonisolated final class Tap: @unchecked Sendable {
        private let lock = NSLock()
        private var tones: [(tone: Tone, heard: Bool, second: Double, loudness: Float)] = []
        weak var player: AVPlayer?
        var orders: MuteOrders?
        /// The level the editor's mix gives this track.
        var level: AVAudioMixInputParameters?
        var rate = 44_100.0
        var all: [(tone: Tone, heard: Bool, second: Double, loudness: Float)] { lock.withLock { tones } }
        func forget() { lock.withLock { tones = [] } }
        /// Not in `Ears`: its closures run on the player's own threads, and would belong to the main one there.
        func processor() -> MTAudioProcessingTap? {
            var callbacks = MTAudioProcessingTapCallbacks(version: kMTAudioProcessingTapCallbacksVersion_0,
                clientInfo: Unmanaged.passRetained(self).toOpaque(), init: { _, info, storage in storage.pointee = info },
                finalize: { Unmanaged<Tap>.fromOpaque(MTAudioProcessingTapGetStorage($0)).release() },
                prepare: { tap, _, format in
                    Unmanaged<Tap>.fromOpaque(MTAudioProcessingTapGetStorage(tap)).takeUnretainedValue().rate = format.pointee.mSampleRate
                }, unprepare: nil,
                process: { tap, frames, _, buffers, framesOut, flagsOut in
                    var range = CMTimeRange.invalid
                    guard MTAudioProcessingTapGetSourceAudio(tap, frames, buffers, flagsOut, &range, framesOut) == noErr,
                          let first = UnsafeMutableAudioBufferListPointer(buffers).first, let data = first.mData else { return }
                    Unmanaged<Tap>.fromOpaque(MTAudioProcessingTapGetStorage(tap)).takeUnretainedValue()
                        .take(UnsafeBufferPointer(start: data.assumingMemoryBound(to: Float.self), count: framesOut.pointee), from: range.start.seconds)
                })
            var processor: MTAudioProcessingTap?
            MTAudioProcessingTapCreate(kCFAllocatorDefault, &callbacks, kMTAudioProcessingTapCreationFlag_PreEffects, &processor)
            return processor
        }
        func take(_ samples: UnsafeBufferPointer<Float>, from second: Double) {
            guard samples.count > 64, let loudest = samples.map(abs).max(), loudest > 0.0005 else { return }
            let crossings = zip(samples, samples.dropFirst()).count { ($0 < 0) != ($1 < 0) }
            let hertz = Double(crossings) / 2 / (Double(samples.count) / rate)
            // At the border of the two it is neither.
            let tone: Tone? = abs(hertz - Ears.lowHertz) < 150 ? .low : abs(hertz - Ears.highHertz) < 300 ? .high : nil
            guard let tone, let player else { return }
            // A clip fades in from nothing: the end of its first samples is what can be heard of them.
            let level = max(gain(at: second), gain(at: second + Double(samples.count) / rate))
            let loudness = loudest / Ears.full * player.volume * level, heard = orders?.muted == false && loudness > 0
            lock.withLock { tones.append((tone, heard, second, loudness)) }
        }
        func gain(at second: Double) -> Float {
            var start: Float = 1, end: Float = 1, range = CMTimeRange.invalid
            _ = level?.getVolumeRamp(for: CMTime(seconds: second, preferredTimescale: 60_000), startVolume: &start, endVolume: &end, timeRange: &range)
            return start
        }
    }
    private var taps: [Tap] = []
    private var orders: MuteOrders?
    private var watch: AnyCancellable?
    var played: Set<Tone> { Set(taps.flatMap(\.all).map(\.tone)) }
    var heard: Set<Tone> { Set(taps.flatMap(\.all).filter(\.heard).map(\.tone)) }

    var heardFrom: Double? { taps.flatMap(\.all).first(where: \.heard)?.second }
    /// Every track the edit's own mix lets through at `second` plays it: they do not start at the same moment.
    func playsAll(_ tone: Tone, at second: Double = 4) -> Bool {
        taps.filter { $0.gain(at: second) > 0 }.allSatisfy { $0.all.contains { $0.tone == tone } }
    }
    /// How loud each track was that could be heard; 1 is its file's own level.
    var levels: [Double] { taps.compactMap { $0.all.last(where: \.heard).map { Double($0.loudness) } } }
    var muted: Bool { orders?.muted ?? false }
    /// Where the player was when it was told to be heard again, and the time it was then.
    var unmutedAt: Double? { orders?.unmutedAt }
    var unmutedWhen: TimeInterval? { orders?.unmutedWhen }

    init(_ session: NativeEditorSession) {
        watch = session.$player.sink { [weak self] player in MainActor.assumeIsolated { self?.listen(to: player) } }
    }
    func forget() { taps.forEach { $0.forget() } }

    private func listen(to player: AVPlayer?) {
        // Only the player that is there now is listened to.
        taps = []
        guard let player, let item = player.currentItem else { return }
        let sounds = (item.asset as? AVComposition)?.tracks(withMediaType: .audio)
            ?? item.tracks.compactMap(\.assetTrack).filter { $0.mediaType == .audio }
        orders = MuteOrders.of(player)
        let mix = AVMutableAudioMix(), levels = item.audioMix?.inputParameters ?? []
        mix.inputParameters = sounds.map { track in
            let tap = Tap()
            tap.player = player
            tap.orders = orders
            taps.append(tap)
            tap.level = levels.first { $0.trackID == track.trackID }
            let input = tap.level?.mutableCopy() as? AVMutableAudioMixInputParameters ?? AVMutableAudioMixInputParameters(track: track)
            input.audioTapProcessor = tap.processor()
            return input
        }
        item.audioMix = mix
    }
}

/// What an `AVPlayer` was told by `isMuted`. It carries that out in turn with `play()`, but for some milliseconds its own
/// `isMuted` can still say what it was told before.
private nonisolated final class MuteOrders: @unchecked Sendable {
    private let lock = NSLock()
    private var told: (muted: Bool, unmutedAt: Double?)
    var muted: Bool { lock.withLock { told.muted } }
    var unmutedAt: Double? { lock.withLock { told.unmutedAt } }
    private var when: TimeInterval?
    var unmutedWhen: TimeInterval? { lock.withLock { when } }
    private init(_ muted: Bool) { told = (muted, nil) }

    nonisolated(unsafe) private static var key = 0
    private static let listens: Void = {
        typealias Set = @convention(c) (AnyObject, Selector, Bool) -> Void
        let set = #selector(setter: AVPlayer.isMuted), method = class_getInstanceMethod(AVPlayer.self, set)!
        let real = unsafeBitCast(method_getImplementation(method), to: Set.self)
        let noted: @convention(block) (AVPlayer, Bool) -> Void = { player, muted in
            real(player, set, muted)
            guard let orders = objc_getAssociatedObject(player, &key) as? MuteOrders else { return }
            let second = player.currentTime().seconds
            orders.lock.withLock {
                orders.told = (muted, muted ? orders.told.unmutedAt : second)
                if !muted { orders.when = CACurrentMediaTime() }
            }
        }
        method_setImplementation(method, imp_implementationWithBlock(noted))
    }()
    static func of(_ player: AVPlayer) -> MuteOrders {
        _ = listens
        if let orders = objc_getAssociatedObject(player, &key) as? MuteOrders { return orders }
        let orders = MuteOrders(player.isMuted)
        objc_setAssociatedObject(player, &key, orders, .OBJC_ASSOCIATION_RETAIN)
        return orders
    }
}

/// `isMuted` says "no" all the time, as it can for some milliseconds after it was told "yes".
@MainActor private final class LateMuteReports {
    private let method: Method, real: IMP

    init() throws {
        method = try XCTUnwrap(class_getInstanceMethod(AVPlayer.self, #selector(getter: AVPlayer.isMuted)))
        real = method_getImplementation(method)
        let no: @convention(block) (AnyObject) -> Bool = { _ in false }
        method_setImplementation(method, imp_implementationWithBlock(no))
    }
    func end() { method_setImplementation(method, real) }
}

/// The `rate` of an `AVPlayer` says 0, whatever it was told.
@MainActor private final class LateRateReports {
    private let method: Method, real: IMP

    init() throws {
        method = try XCTUnwrap(class_getInstanceMethod(AVPlayer.self, #selector(getter: AVPlayer.rate)))
        real = method_getImplementation(method)
        let none: @convention(block) (AnyObject) -> Float = { _ in 0 }
        method_setImplementation(method, imp_implementationWithBlock(none))
    }
    func end() { method_setImplementation(method, real) }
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
/// it lands and the player never says so. The first ones it `loses` never land, and the first that `fails` say so.
@MainActor private final class SlowSeeks {
    fileprivate static var current: SlowSeeks?
    fileprivate let delay: DispatchTimeInterval, reports: Bool
    fileprivate var loses: Int, fails: Int
    /// On: a seek is given to the player only at `release()`.
    fileprivate var holds = false
    fileprivate var held: [() -> Void] = []
    /// A finished video has no composition to know it by.
    fileprivate weak var finished: AVPlayer?
    fileprivate(set) var landed = 0, lost = 0
    /// When the last one landed, noted as soon as the player says so.
    private nonisolated let latest = OSAllocatedUnfairLock<TimeInterval?>(initialState: nil)
    var landedWhen: TimeInterval? { latest.withLock { $0 } }
    fileprivate nonisolated func lands() { latest.withLock { $0 = CACurrentMediaTime() } }

    init(by delay: DispatchTimeInterval, reports: Bool = true, loses: Int = 0, fails: Int = 0) throws {
        self.delay = delay
        self.reports = reports
        self.loses = loses
        self.fails = fails
        try Self.exchange()
        Self.current = self
    }
    func release() {
        holds = false
        held.forEach { $0() }
        held = []
    }
    func end() {
        guard Self.current === self else { return }
        Self.current = nil
        // The delayed callbacks retain both this gate and their AVPlayer until released.
        // Teardown must also drop seeks which the test intentionally never delivered.
        held.removeAll()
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
        guard playsAnEdit || self === slow.finished else {
            return slowSeek(to: time, toleranceBefore: toleranceBefore, toleranceAfter: toleranceAfter, completionHandler: completionHandler)
        }
        guard slow.loses == 0 else {
            slow.loses -= 1
            slow.lost += 1
            return
        }
        guard slow.fails == 0 else {
            slow.fails -= 1
            return completionHandler(false)
        }
        let send = { [self] in
            // The test is over: nobody waits for it, and another one may be counting by now.
            guard SlowSeeks.current === slow else { return }
            slowSeek(to: time, toleranceBefore: toleranceBefore, toleranceAfter: toleranceAfter) { finished in
                if finished { slow.lands(); Task { @MainActor in slow.landed += 1 } }
                if slow.reports { completionHandler(finished) }
            }
        }
        if slow.holds { slow.held.append(send) } else { DispatchQueue.main.asyncAfter(deadline: .now() + slow.delay, execute: send) }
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
        // Release the decoder now even if SwiftUI keeps this window around for a run-loop turn.
        session.player?.replaceCurrentItem(with: nil)
    }

    /// Every picture that follows a different one, from now until `done` says so (`limit` at most) and `extra` after that:
    /// ten looks at least, because on a busy Mac one look can outlast `extra`, and the first look after the session
    /// takes a picture can still find the one before it (4 of 20 tries).
    func pictures(for extra: Duration = .zero, within limit: Duration = .seconds(60), until done: @MainActor () -> Bool) async -> [Picture] {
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
        // One pixel per point is still 10x the sample grid. Avoid rendering a 3x image every 5 ms.
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let drawn = UIGraphicsImageRenderer(bounds: window.bounds, format: format).image { _ in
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
