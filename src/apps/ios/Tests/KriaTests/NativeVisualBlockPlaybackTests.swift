import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1771: with an unsaved photo on the video, Play did nothing, and leaving and coming back did not help.
///
/// Ways a Play tap can do nothing here (written before the fix):
/// 1. The preview's player item died, nothing finished may replace it (the edit is unsaved), so the dead item stays
///    in the player. The next edit is applied to it in place and the preview calls itself ready again.
/// 2. The same, where the next edit is deleting the photo.
/// 3. The preview shows its failure and the tap is dropped.
/// 4. The item is dead at the tap, before its failure was reported.
/// 5. A preview that can never play rebuilds in a loop instead of saying so.
/// 6. The player takes the tap and drops it at once: rate back to 0, no failed item, no error, nothing reported.
/// 7. The guard for 6 mistakes a pause by the creator, or by a call, for a refused tap and starts the video again.
@MainActor final class NativeVisualBlockPlaybackTests: XCTestCase {
    private let photoID = "photo-on-top"

    func testPlayWorksAfterAnEditFollowsADeadPreviewItem() async throws {
        let session = try await sessionWithUnsavedPhoto()
        let dead = try await killPreviewItem(of: session)

        style(session)
        try await settle(session)

        XCTAssertFalse(session.player?.currentItem === dead, "an edit must not make a preview that cannot play look ready")
        try await assertPlays(session)
    }

    func testPlayWorksAfterTheUnsavedPhotoIsDeletedFromADeadPreview() async throws {
        let session = try await sessionWithUnsavedPhoto()
        let dead = try await killPreviewItem(of: session)

        XCTAssertTrue(session.deleteSelection(.init(kind: .visualBlock, id: photoID)))
        try await settle(session)

        XCTAssertFalse(session.player?.currentItem === dead)
        try await assertPlays(session)
    }

    func testPlayOnAFailedPreviewRebuildsItAndPlays() async throws {
        let session = try await sessionWithUnsavedPhoto()
        _ = try await killPreviewItem(of: session)
        guard case .failed = session.sourcePreviewState else { return XCTFail("the failure must be on screen, got \(session.sourcePreviewState)") }

        session.togglePlayback()

        XCTAssertEqual(session.sourcePreviewState, .preparing, "the tap shows that the preview is being built again")
        let playing = await until { session.isPlaying && session.currentTime > 0.2 }
        XCTAssertTrue(playing, "the tap plays the rebuilt preview by itself")
    }

    func testATapThePlayerDropsIsTriedAgainAndThenShownAsAFailure() async throws {
        let session = try await sessionWithUnsavedPhoto()
        let refusing = RefusingPlayer(playerItem: AVPlayerItem(url: try video()))
        session.player = refusing

        session.togglePlayback()

        let triedAgain = await until { refusing.plays == 2 }
        XCTAssertTrue(triedAgain, "one more try on the same player, got \(refusing.plays)")
        let shown = await until { session.sourcePreviewState.isFailure }
        XCTAssertTrue(shown, "refused again: the failure is on screen with its Retry, got \(session.sourcePreviewState)")
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(refusing.plays, 2, "no loop")

        session.togglePlayback()
        let playing = await until { session.isPlaying && session.currentTime > 0.2 }
        XCTAssertTrue(playing, "the next tap builds a new preview and plays it")
    }

    func testAPauseIsNotTakenForARefusedTap() async throws {
        let session = try await sessionWithUnsavedPhoto()
        session.togglePlayback()
        session.pausePlayback()
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.sourcePreviewState, .ready)

        session.togglePlayback()
        let playing = await until { session.isPlaying && session.currentTime > 0.2 }
        XCTAssertTrue(playing)
        session.player?.pause() // What a phone call does: nobody tapped, and the video had moved.
        let stopped = await until { !session.isPlaying }
        XCTAssertTrue(stopped, "a pause from outside stays a pause")
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertFalse(session.isPlaying)
        XCTAssertEqual(session.sourcePreviewState, .ready)
    }

    // MARK: Fixture

    private func sessionWithUnsavedPhoto() async throws -> NativeEditorSession {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.draft(for: .sourceText), operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        addTeardownBlock { @MainActor in
            session.pausePlayback()
            session.endPreviewPresentation()
        }
        await session.prepareFixtureSourcePreview(url: try video(), mediaSources: ["visual:\(photoID):\(photoID)": try photo()])
        try await settle(session)
        let asset = CreationVisual(id: photoID, kind: "image", status: "ready", sourceFilename: "photo.jpg", displayURL: nil, previewURL: nil,
                                   retryable: nil, gcsPath: "owned/photo.jpg", sourceURL: URL(string: "https://storage.example/photo.jpg"))
        var block = try XCTUnwrap(NativeVisualAuthoring.media(asset: asset, start: 0, end: 3, z: 1))
        block.id = photoID
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(block) }
        try await settle(session)
        XCTAssertTrue(session.hasUnsavedChanges)
        return session
    }

    private func video() throws -> URL { try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")) }

    private func photo() throws -> ResolvedEditorSource {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).jpg")
        addTeardownBlock { try? FileManager.default.removeItem(at: url) }
        let size = CGSize(width: 1512, height: 2016)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        try UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: 0.8) {
            UIColor.red.setFill()
            $0.fill(CGRect(origin: .zero, size: size))
        }.write(to: url)
        let asset = MediaAsset(id: photoID, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url))
        return ResolvedEditorSource(clipIndex: -1, mediaID: photoID, asset: asset, url: url)
    }

    /// Zoom 2, fades in, slides out: the edit from the phone.
    private func style(_ session: NativeEditorSession) {
        var animation: [String: JSONValue] = ["version": .number(1), "loop": .string("none"), "speed": .number(1)]
        animation["entrance"] = .string("fade")
        animation["exit"] = .string("slide")
        var style = NativeVisualAuthoring.defaultStyle
        style["zoom"] = .number(2)
        style["animation"] = .object(animation)
        session.transactDocument(section: .visualBlocks) { document in
            guard let index = document.visualBlocks.firstIndex(where: { $0.id == self.photoID }) else { return }
            document.visualBlocks[index].raw["editor_style"] = .object(style)
        }
    }

    private func killPreviewItem(of session: NativeEditorSession) async throws -> AVPlayerItem {
        let item = try XCTUnwrap(session.player?.currentItem)
        session.handlePlayerItemFailure(item, error: NSError(domain: AVFoundationErrorDomain, code: -11800))
        return item
    }

    private func settle(_ session: NativeEditorSession) async throws {
        let ready = await until { session.admissiblePreviewDisplayTicket != nil && session.player?.currentItem?.status == .readyToPlay }
        XCTAssertTrue(ready, "the preview never got ready: \(session.sourcePreviewState)")
    }

    private func assertPlays(_ session: NativeEditorSession, file: StaticString = #filePath, line: UInt = #line) async throws {
        session.togglePlayback()
        let playing = await until { session.isPlaying && session.currentTime > 0.2 }
        XCTAssertTrue(playing, "Play did nothing: time \(session.currentTime), \(session.sourcePreviewState)", file: file, line: line)
    }

    private func until(timeout: Duration = .seconds(30), _ condition: () -> Bool) async -> Bool {
        let deadline = ContinuousClock.now + timeout
        while ContinuousClock.now < deadline {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(25))
        }
        return condition()
    }
}

/// Takes `play()` and stays at rate 0, with no failed item and no error. A stand-in: what stopped the phone's player is
/// not known, only that the tap left no trace.
private final class RefusingPlayer: AVPlayer, @unchecked Sendable {
    private(set) var plays = 0
    override func play() { plays += 1 }
}
