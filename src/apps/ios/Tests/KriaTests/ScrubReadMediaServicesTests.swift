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
        try await Task.sleep(for: .milliseconds(100))
        try await pause(session, at: 0.2)
        XCTAssertGreaterThan(session.scrubReadsStartedForTesting, started, "Reading resumes once the service is back")
    }

    func testAReaderDeliversNothingWhileTheMediaServiceIsAwayAndEverythingAfterwards() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let source = AVURLAsset(url: file)
        let tracks = try await source.loadTracks(withMediaType: .video)
        let edit = AVMutableComposition()
        let track = try XCTUnwrap(edit.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid))
        try track.insertTimeRange(CMTimeRange(start: .zero, duration: CMTime(value: 1, timescale: 1)),
                                  of: XCTUnwrap(tracks.first), at: .zero)
        let composition = try await AVMutableVideoComposition.videoComposition(withPropertiesOf: edit)
        composition.frameDuration = CMTime(value: 1, timescale: 30)
        let reader = try XCTUnwrap(ScrubFrameReader(asset: edit, composition: composition, frameDuration: composition.frameDuration,
                                                    maximumSize: CGSize(width: 360, height: 640)))

        post(AVAudioSession.mediaServicesWereLostNotification)
        let away = await frames(of: reader, 0..<10)
        XCTAssertEqual(away, [])
        post(AVAudioSession.mediaServicesWereResetNotification)
        let back = await frames(of: reader, 0..<10)
        XCTAssertEqual(back, Array(0..<10))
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
        try await Task.sleep(for: .seconds(1))
        XCTAssertGreaterThanOrEqual(session.scrubReadsStartedForTesting, 1)
        XCTAssertLessThanOrEqual(session.scrubReadsStartedForTesting, 3, "A failed read must not start the next one")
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

        // The app rebuilds the preview after a reset (`handleMediaServicesReset`); here the fixture's own build does it.
        await session.prepareFixtureSourcePreview(url: try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")))
        XCTAssertEqual(session.sourcePreviewState, .ready)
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
