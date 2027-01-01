import AVFoundation
import XCTest
@testable import Kria

/// KRI-1951: the app crashed inside `AVAssetReader.startReading()` on the scrub reader's queue while a chat was on
/// screen and the phone's media service was going away. A reader that is emptied while it starts reads a null pointer in
/// AVFCore, which an app cannot catch, so what counts is when one is started. Ways it goes wrong, written before the fix:
/// 1. The chat prepares its Editor behind itself; the paused still lands and frames are read around it though nobody can
///    drag there.
/// 2. Frames are never read around that still once the Editor opens, so the first drag is slow again (KRI-1788).
/// 3. Leaving the Editor leaves its read running behind the chat.
/// 4. The media service goes away during a read: the read plans its next chunk and starts another reader.
/// 5. A seek or a drag while the service is away starts a reader.
/// 6. A read already queued on the reader's own queue starts although the loss was announced (the main thread is busy).
/// 7. Reading stays off after the service is back.
/// 8. A read fails before the loss is announced and is started again at once, over and over.
/// 9. After the service is back the preview no longer plays, or a drag no longer follows the finger.
/// 10. The service goes away and comes back before the reader's queue looks: a read asked for before that starts anyway.
/// 11. A frame decoded before the loss waits for the main thread and lands after the reset.
/// 12. A reader object is made while the service is away.
/// 13. Between the reset and the rebuilt preview a drag reads the old composition.
/// 14. Only the reset is announced, not the loss, and 10 or 11 happens.
/// 15. A preview whose build began before the loss is installed after the reset and read as if it were new.
/// The simulator has no separate media service, so the tests post the system's own notifications.
@MainActor
final class ScrubReadMediaServicesTests: XCTestCase {
    override func tearDown() {
        NotificationCenter.default.post(name: AVAudioSession.mediaServicesWereResetNotification, object: nil)
        super.tearDown()
    }

    func testAnEditorPreparedBehindTheChatReadsFramesOnlyOnceItOpens() async throws {
        let session = try await preparedSession()
        try await pause(session, at: 0.5)
        XCTAssertNotNil(session.scrubPreviewFrame, "The still itself is still drawn")
        XCTAssertEqual(session.scrubReadsStartedForTesting, 0, "Nobody can drag an Editor that is not on screen")

        session.beginPreviewPresentation()
        XCTAssertEqual(session.scrubReadsStartedForTesting, 1, "The frames around the still are read as the Editor opens")
        try await waitUntil("the reads around the still finish") { !session.scrubReadIsRunningForTesting }
        session.endPreviewPresentation()
    }

    func testLeavingTheEditorEndsItsRead() async throws {
        let session = try await preparedSession()
        session.beginPreviewPresentation()
        try await pause(session, at: 0.5)
        XCTAssertTrue(session.scrubReadIsRunningForTesting)
        session.endPreviewPresentation()
        XCTAssertFalse(session.scrubReadIsRunningForTesting)
        let started = session.scrubReadsStartedForTesting
        try await Task.sleep(for: .milliseconds(400))
        XCTAssertEqual(session.scrubReadsStartedForTesting, started, "The ended read must not plan the next one")
    }

    func testALostMediaServiceEndsTheReadAndNoneStartsUntilItIsBack() async throws {
        let session = try await preparedSession()
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        try await pause(session, at: 0.5)
        XCTAssertTrue(session.scrubReadIsRunningForTesting)

        post(AVAudioSession.mediaServicesWereLostNotification)
        try await waitUntil("the read ends with the service") { !session.scrubReadIsRunningForTesting }
        let started = session.scrubReadsStartedForTesting
        try await pause(session, at: 1)
        for step in 0..<10 {
            session.scrub(to: 1 + Double(step) / 30)
            try await Task.sleep(for: .milliseconds(20))
        }
        session.finishScrubbing()
        await session.finishScrubFramesForTesting()
        XCTAssertEqual(session.scrubReadsStartedForTesting, started, "No reader may start while the media service is away")
        XCTAssertNotNil(session.scrubPreviewFrame, "The picture stays")

        post(AVAudioSession.mediaServicesWereResetNotification)
        try await rebuildPreview(of: session)
        try await pause(session, at: 0.2)
        XCTAssertGreaterThan(session.scrubReadsStartedForTesting, started, "Reading resumes once the service is back")
    }

    func testAQuickLossAndResetLeavesTheOldPreviewUnread() async throws {
        let session = try await preparedSession()
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        try await pause(session, at: 0.5)
        XCTAssertTrue(session.scrubReadIsRunningForTesting)
        let started = session.scrubReadsStartedForTesting

        // Both announced before anything else runs on the main thread.
        post(AVAudioSession.mediaServicesWereLostNotification)
        post(AVAudioSession.mediaServicesWereResetNotification)
        try await waitUntil("the read from before ends") { !session.scrubReadIsRunningForTesting }
        for handled in [false, true] {
            if handled { session.handleMediaServicesReset() }
            for step in 0..<10 {
                session.scrub(to: 1 + Double(step) / 30)
                try await Task.sleep(for: .milliseconds(20))
            }
            session.finishScrubbing()
            await session.finishScrubFramesForTesting()
            XCTAssertEqual(session.scrubReadsStartedForTesting, started, "The preview from before the reset is not read again")
        }

        try await rebuildPreview(of: session)
        try await pause(session, at: 0.2)
        XCTAssertGreaterThan(session.scrubReadsStartedForTesting, started, "The rebuilt preview is read")
        try await waitUntil("the reads around the still finish") { !session.scrubReadIsRunningForTesting }
    }

    func testAPreviewBuiltAcrossALossIsNotRead() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let build = Task { @MainActor in await session.prepareFixtureSourcePreview(url: file) }
        var losses = 0
        while session.sourcePreviewState != .ready, losses < 5_000 {
            post(AVAudioSession.mediaServicesWereLostNotification)
            post(AVAudioSession.mediaServicesWereResetNotification)
            losses += 1
            try await Task.sleep(for: .milliseconds(1))
        }
        await build.value
        XCTAssertEqual(session.sourcePreviewState, .ready)
        try await pause(session, at: 0.5)
        XCTAssertEqual(session.scrubReadsStartedForTesting, 0, "Installed after the reset, but built before it")

        try await rebuildPreview(of: session)
        try await pause(session, at: 0.2)
        XCTAssertGreaterThan(session.scrubReadsStartedForTesting, 0)
        try await waitUntil("the reads around the still finish") { !session.scrubReadIsRunningForTesting }
    }

    func testAReaderFromBeforeTheLossNeverStartsAgain() async throws {
        let before = try await reader()
        post(AVAudioSession.mediaServicesWereLostNotification)
        let whileAway = try await reader()
        let away = await frames(of: before, 0..<10)
        XCTAssertEqual(away, [])
        post(AVAudioSession.mediaServicesWereResetNotification)
        for old in [before, whileAway] {
            let late = await frames(of: old, 0..<10)
            XCTAssertEqual(late, [], "The service is back, but not the one this reader was made with")
            XCTAssertEqual(old.assetReadersMadeForTesting, 0, "Not even the reader object may be made")
        }
        let new = try await reader()
        let back = await frames(of: new, 0..<10)
        XCTAssertEqual(back, Array(0..<10))
        XCTAssertEqual(new.assetReadersMadeForTesting, 1)
    }

    func testFramesDecodedBeforeTheLossNeverArriveAfterTheReset() async throws {
        let lost = AVAudioSession.mediaServicesWereLostNotification, reset = AVAudioSession.mediaServicesWereResetNotification
        let cases: [(announced: [Notification.Name], arrive: [Int])] = [([], Array(0..<30)), ([lost, reset], [0]), ([reset], [0])]
        for (announced, expected) in cases {
            let reader = try await reader(), delivered = Delivered()
            await reader.read(0..<30) { index, _ in
                delivered.frames.append(index)
                guard index == 0 else { return }
                // The other 29 are decoded meanwhile and wait for this thread.
                Thread.sleep(forTimeInterval: 1)
                announced.forEach { NotificationCenter.default.post(name: $0, object: nil) }
            }
            await Task.yield()
            XCTAssertEqual(delivered.frames, expected, "Announced: \(announced.map(\.rawValue))")
        }
    }

    func testAFailedReadIsNotStartedAgainByItself() async throws {
        let bundled = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("kri1951-\(UUID().uuidString).mp4")
        try FileManager.default.copyItem(at: bundled, to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        let session = try await preparedSession(file)
        try await pause(session, at: 0.5)
        XCTAssertNotNil(session.scrubPreviewFrame)

        // The clip can no longer be read, so every reader fails.
        let size = try XCTUnwrap(FileManager.default.attributesOfItem(atPath: file.path)[.size] as? Int)
        let handle = try FileHandle(forWritingTo: file)
        try handle.write(contentsOf: Data(count: size))
        try handle.close()

        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        // The read tries the broken frames one by one before it gives up. On a GitHub Mac that alone took over a second.
        let latest = ContinuousClock.now + .seconds(30)
        while session.scrubReadsStartedForTesting == 0 || session.scrubReadIsRunningForTesting, ContinuousClock.now < latest {
            try await Task.sleep(for: .milliseconds(20))
        }
        XCTAssertFalse(session.scrubReadIsRunningForTesting, "the failed read ends")
        let started = session.scrubReadsStartedForTesting
        XCTAssertGreaterThanOrEqual(started, 1)
        XCTAssertLessThanOrEqual(started, 3, "A failed read must not start the next one")
        try await Task.sleep(for: .seconds(1))
        XCTAssertEqual(session.scrubReadsStartedForTesting, started, "nor a while after it")
        XCTAssertFalse(session.scrubReadIsRunningForTesting)
    }

    func testPlaybackAndDraggingWorkOnceTheServiceIsBack() async throws {
        let session = try await preparedSession()
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation() }
        func played() -> TimeInterval { session.player?.currentTime().seconds ?? 0 }
        session.togglePlayback()
        try await waitUntil("the preview plays") { played() > 0.1 }

        post(AVAudioSession.mediaServicesWereLostNotification)
        post(AVAudioSession.mediaServicesWereResetNotification)
        try await Task.sleep(for: .milliseconds(100))
        let resumed = played()
        try await waitUntil("the preview plays on") { session.isPlaying && played() > resumed + 0.1 }
        session.pausePlayback()

        try await rebuildPreview(of: session)
        let started = session.scrubReadsStartedForTesting
        for frame in 9...27 {
            session.scrub(to: Double(frame) / 30)
            try await Task.sleep(for: .milliseconds(25))
        }
        session.finishScrubbing()
        await session.finishScrubFramesForTesting()
        XCTAssertEqual(try XCTUnwrap(session.scrubPreviewTime), 0.9, accuracy: 1.0 / 30, "The drag settles under the finger")
        XCTAssertNotNil(session.scrubPreviewFrame)
        XCTAssertGreaterThan(session.scrubReadsStartedForTesting, started, "The drag reads its frames ahead again")

        session.togglePlayback()
        try await waitUntil("the preview plays from the drag") { session.isPlaying && played() > 1 }
        session.pausePlayback()
    }

    // MARK: - Helpers

    private final class Delivered { var frames: [Int] = [] }

    private func frames(of reader: ScrubFrameReader, _ range: Range<Int>) async -> [Int] {
        let delivered = Delivered()
        await reader.read(range) { index, _ in delivered.frames.append(index) }
        await Task.yield()
        return delivered.frames
    }

    /// A reader of the bundled clip's first second.
    private func reader() async throws -> ScrubFrameReader {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let clip = AVURLAsset(url: file) // a track does not keep its asset
        let tracks = try await clip.loadTracks(withMediaType: .video)
        let edit = AVMutableComposition()
        let track = try XCTUnwrap(edit.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid))
        try track.insertTimeRange(CMTimeRange(start: .zero, duration: CMTime(value: 1, timescale: 1)),
                                  of: XCTUnwrap(tracks.first), at: .zero)
        withExtendedLifetime(clip) {}
        let composition = try await AVMutableVideoComposition.videoComposition(withPropertiesOf: edit)
        composition.frameDuration = CMTime(value: 1, timescale: 30)
        return try XCTUnwrap(ScrubFrameReader(asset: edit, composition: composition, frameDuration: composition.frameDuration,
                                              maximumSize: CGSize(width: 360, height: 640)))
    }

    /// What the app does after a reset; the fixture's own build stands in for the one from the server's sources.
    private func rebuildPreview(of session: NativeEditorSession) async throws {
        session.handleMediaServicesReset()
        await session.prepareFixtureSourcePreview(url: try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")))
        XCTAssertEqual(session.sourcePreviewState, .ready)
    }

    private func post(_ name: Notification.Name) { NotificationCenter.default.post(name: name, object: nil) }

    /// A session with its live preview built, not on screen.
    private func preparedSession(_ source: URL? = nil) async throws -> NativeEditorSession {
        let file = try source ?? XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText),
                                          operations: LocalEditorOperations())
        await session.prepareFixtureSourcePreview(url: file)
        XCTAssertEqual(session.sourcePreviewState, .ready)
        return session
    }

    private func pause(_ session: NativeEditorSession, at time: TimeInterval) async throws {
        session.seek(to: time)
        await session.finishScrubFramesForTesting()
    }

    private func waitUntil(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0..<250 where !condition() { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(condition(), "Waited 5 s until \(what)")
    }
}
