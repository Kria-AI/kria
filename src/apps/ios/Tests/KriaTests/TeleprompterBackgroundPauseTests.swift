import CoreImage
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1752: tap to pause a video background while recording. Failure modes (I1-I37):
/// docs/reviews/kri-1752-background-pause-failure-modes.md.
@MainActor final class TeleprompterBackgroundPauseTests: XCTestCase {
    private var root: URL!

    override func setUp() async throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("teleprompter-pause-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDown() async throws { try? FileManager.default.removeItem(at: root) }

    // MARK: Harness

    private final class Provider: LiveBackgroundProviding, @unchecked Sendable {
        var active: [Bool] = []
        var restarts = 0
        var position = 0.0
        var isPlaying: Bool { active.last ?? true }
        func frame() -> CIImage? { nil }
        func setActive(_ active: Bool) { self.active.append(active) }
        func restart() { restarts += 1; active.append(true) }
        func stop() {}
        func playbackPosition() -> Double? { position }
    }

    private final class Clock: @unchecked Sendable { var now: TimeInterval = 100 }

    private struct NoMask: PersonSegmenting {
        struct Failure: Error {}
        func mask(for frame: CVPixelBuffer) throws -> CVPixelBuffer { throw Failure() }
    }

    private struct DiscardingSaver: PhotoLibrarySaving { func saveVideo(at url: URL) async throws {} }

    private final class Baker: BackgroundPauseBaking, @unchecked Sendable {
        enum Behaviour { case succeed, fail, hold }
        var behaviour = Behaviour.succeed
        private(set) var runs = 0
        private(set) var cancellations = 0
        var released = false

        func bake(background: URL, events: [BackgroundPlaybackEvent], takeMovie: URL, to destination: URL,
                  progress: @escaping @Sendable (Double) -> Void) async throws {
            runs += 1
            if behaviour == .hold {
                while !released {
                    do { try await Task.sleep(for: .milliseconds(10)) } catch { cancellations += 1; throw error }
                }
            }
            if behaviour == .fail { throw BackgroundBakeError.writeFailed }
            try Data("baked".utf8).write(to: destination)
        }
    }

    private final class Server: @unchecked Sendable {
        var uploads: [SpeakerBackgroundReference] = []
        var uploadResult: String?
        var sent: [SpeakerBackgroundIntent] = []
        var outcomes: [SpeakerBackgroundOutcome] = []

        func upload(_ reference: SpeakerBackgroundReference) -> BackgroundIntakeResult {
            uploads.append(reference)
            if let uploadResult { return .failed(uploadResult) }
            return .queued(CameraBackgroundSelection(projectID: UUID(), itemID: "item", recordID: reference.id,
                                                     kind: reference.kind, fileName: reference.fileName))
        }

        func state(_ intent: SpeakerBackgroundIntent) -> SpeakerBackgroundOutcome {
            sent.append(intent)
            return outcomes.isEmpty ? .saved : outcomes.removeFirst()
        }
    }

    private let clock = Clock()
    private let provider = Provider()
    private let baker = Baker()
    private let server = Server()

    private func makeFlow(project: UUID = UUID(), pause: Bool = true) -> TeleprompterRecordingFlow {
        let provider = provider, clock = clock, server = server
        return TeleprompterRecordingFlow(
            accountID: "test", projectID: project, root: root, photoSaver: DiscardingSaver(),
            prewarmer: SourcePrewarmer(directory: root.appendingPathComponent("prewarm", isDirectory: true)) { _, destination in destination },
            speakerBackgroundEnabled: true, speakerBackgroundPauseEnabled: pause,
            makeLivePreview: { LiveBackgroundPreview(segmenter: NoMask(), clock: { clock.now }) },
            backgroundIntake: { reference, _ in server.upload(reference) },
            backgroundStatement: { server.state($0) },
            makeBackgroundProvider: { _, _ in provider },
            backgroundBaker: baker)
    }

    private func pick(_ flow: TeleprompterRecordingFlow, kind: SpeakerBackgroundKind = .video) async throws {
        let url = root.appendingPathComponent("picked-\(UUID().uuidString).\(kind == .video ? "mov" : "jpg")")
        try Data("original".utf8).write(to: url)
        flow.chooseBackground(from: url, kind: kind)
        for _ in 0..<200 where flow.livePreview == nil { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertNotNil(flow.livePreview)
    }

    /// The movie output has started: what `record()` and the camera do on a phone.
    @discardableResult private func startRecording(_ flow: TeleprompterRecordingFlow) throws -> TeleprompterTakeManifest {
        var take = TeleprompterTakeManifest(script: flow.script.draft, slot: flow.pendingTake == nil ? .pending : .candidate)
        take.speakerBackground = flow.background?.reference
        try flow.store.save(manifest: take)
        try FileManager.default.createDirectory(at: flow.store.takesDirectory, withIntermediateDirectories: true)
        try Data("movie".utf8).write(to: flow.store.fileURL(for: take))
        flow.seedActiveTakeForTesting(take)
        flow.stage = .starting
        flow.cameraChanged(.recording)
        return take
    }

    private func tap(_ flow: TeleprompterRecordingFlow, at takeSeconds: Double, source: Double) {
        clock.now = 100 + takeSeconds
        provider.position = source
        flow.toggleBackgroundPause()
    }

    private func finishRecording(_ flow: TeleprompterRecordingFlow, _ take: TeleprompterTakeManifest) {
        flow.cameraChanged(.finalizing)
        flow.camera.seedFinalizedAudioCheckForTesting(TakeAudioCheck(verdict: .ok, peakDb: -12, activeFraction: 0.8))
        flow.camera.onFinalized?(flow.store.fileURL(for: take), nil)
    }

    private func pausedTake(_ flow: TeleprompterRecordingFlow) throws -> TeleprompterTakeManifest {
        clock.now = 100
        let take = try startRecording(flow)
        tap(flow, at: 5, source: 1.5)
        tap(flow, at: 8, source: 1.5)
        finishRecording(flow, take)
        return take
    }

    private func plainTake(_ flow: TeleprompterRecordingFlow) throws -> TeleprompterTakeManifest {
        let take = try startRecording(flow)
        finishRecording(flow, take)
        return take
    }

    private func wait(_ message: String = "", until condition: () -> Bool) async throws {
        for _ in 0..<300 where !condition() { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(condition(), message)
    }

    private func use(_ flow: TeleprompterRecordingFlow) async {
        await flow.useTake { _, _ in .attached }
        await flow.finishBackgroundHandover()
    }

    private func frame() -> CVPixelBuffer {
        var buffer: CVPixelBuffer?
        CVPixelBufferCreate(nil, 72, 128, kCVPixelFormatType_32BGRA,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:] as [CFString: Any]] as CFDictionary, &buffer)
        return buffer!
    }

    // MARK: While recording

    func testATapOnlyPausesAVideoBackgroundOfARunningTakeWithTheCapability() async throws {
        let flow = makeFlow()
        try await pick(flow)
        XCTAssertFalse(flow.canPauseBackground, "not before recording")
        flow.toggleBackgroundPause()
        flow.stage = .countdown
        flow.toggleBackgroundPause()
        XCTAssertEqual(provider.active, [])

        let take = try startRecording(flow)
        XCTAssertTrue(flow.canPauseBackground)
        tap(flow, at: 1, source: 1)
        XCTAssertTrue(flow.backgroundHeld)
        XCTAssertFalse(provider.isPlaying)
        finishRecording(flow, take)
        XCTAssertFalse(flow.backgroundHeld, "stop clears the hold")
        let events = provider.active.count
        flow.toggleBackgroundPause()
        XCTAssertEqual(provider.active.count, events, "a tap after stop does nothing")

        let off = makeFlow(pause: false)
        try await pick(off)
        try startRecording(off)
        XCTAssertFalse(off.canPauseBackground)
        off.toggleBackgroundPause()
        XCTAssertFalse(off.backgroundHeld)

        let photo = makeFlow()
        try await pick(photo, kind: .image)
        try startRecording(photo)
        XCTAssertFalse(photo.canPauseBackground)
        photo.toggleBackgroundPause()
        XCTAssertFalse(photo.backgroundHeld)
    }

    func testAFrameAfterAGapNeverUndoesAPauseAndARetakeStartsPlaying() async throws {
        let flow = makeFlow()
        try await pick(flow)
        let take = try startRecording(flow)
        let preview = try XCTUnwrap(flow.livePreview)
        tap(flow, at: 2, source: 2)
        preview.sessionDidStop()
        preview.consume(frame(), mirrored: false)
        XCTAssertFalse(provider.isPlaying, "the first frame after a gap must not resume a held background")
        tap(flow, at: 3, source: 2)
        XCTAssertTrue(provider.isPlaying)
        preview.sessionDidStop()
        XCTAssertFalse(provider.isPlaying)
        preview.consume(frame(), mirrored: false)
        XCTAssertTrue(provider.isPlaying, "without a hold a frame still resumes it")

        tap(flow, at: 4, source: 3)
        finishRecording(flow, take)
        flow.stage = .camera // Record again, without opening a real camera in the test host.
        let next = try startRecording(flow)
        XCTAssertTrue(provider.isPlaying)
        XCTAssertFalse(flow.backgroundHeld)
        finishRecording(flow, next)
        XCTAssertNil(flow.selectedTake?.backgroundPause, "the retake carries nothing over")
    }

    func testThePauseLogIsTakeTimeAndPlayerPositionAndIsSavedAsItHappens() async throws {
        let flow = makeFlow()
        try await pick(flow)
        clock.now = 100
        let take = try startRecording(flow)
        tap(flow, at: 5, source: 1.25)
        let midway = try XCTUnwrap(try flow.store.loadManifests().first { $0.id == take.id }?.backgroundPause)
        XCTAssertEqual(midway.events.map(\.takeS), [0, 5], "a killed app keeps the pauses made so far")
        tap(flow, at: 8, source: 1.25)
        finishRecording(flow, take)
        let pause = try XCTUnwrap(flow.selectedTake?.backgroundPause)
        XCTAssertEqual(pause.events, [
            BackgroundPlaybackEvent(takeS: 0, sourceS: 0, state: .playing),
            BackgroundPlaybackEvent(takeS: 5, sourceS: 1.25, state: .held),
            BackgroundPlaybackEvent(takeS: 8, sourceS: 1.25, state: .playing),
        ])
        XCTAssertEqual(pause.output.kind, .video)
        XCTAssertEqual(pause.output.takeSynced, true)
    }

    func testATakeWithoutAPauseIsWrittenAsBeforeAndNeverBaked() async throws {
        let flow = makeFlow()
        try await pick(flow)
        let take = try startRecording(flow)
        // A session that ends while the take is stopping is not a creator's pause.
        flow.livePreview?.sessionDidStop()
        finishRecording(flow, take)
        let saved = try XCTUnwrap(flow.selectedTake)
        XCTAssertNil(saved.backgroundPause)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(saved)) as? [String: Any])
        XCTAssertNil(json["backgroundPause"])
        let reference = try XCTUnwrap(saved.speakerBackground)
        let referenceJSON = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(reference)) as? [String: Any])
        XCTAssertEqual(Set(referenceJSON.keys), ["id", "fileName", "kind"])

        await use(flow)
        XCTAssertEqual(baker.runs, 0)
        XCTAssertEqual(server.uploads, [reference])
        XCTAssertEqual(server.sent, [.set(clientUploadID: "ios-\(reference.id.uuidString)", eventID: "speaker-bg-set-\(reference.id.uuidString)")])
        XCTAssertNil(flow.store.loadBackgroundStatement(), "a project that never paused keeps today's bookkeeping")
    }

    // MARK: Segment math

    private func spans(_ events: [(Double, Double, BackgroundPlaybackEvent.State)], take: Double, asset: Double) -> [BackgroundSpan] {
        BackgroundPauseTimeline.spans(events: events.map { BackgroundPlaybackEvent(takeS: $0.0, sourceS: $0.1, state: $0.2) },
                                      takeDuration: take, assetDuration: asset)
    }

    private func assertSpans(_ actual: [BackgroundSpan], _ expected: [(Double, Double, Bool)], file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(actual.count, expected.count, "\(actual)", file: file, line: line)
        for (span, wanted) in zip(actual, expected) {
            XCTAssertEqual(span.sourceStart, wanted.0, accuracy: 0.0005, "\(actual)", file: file, line: line)
            XCTAssertEqual(span.duration, wanted.1, accuracy: 0.0005, "\(actual)", file: file, line: line)
            XCTAssertEqual(span.holds, wanted.2, "\(actual)", file: file, line: line)
        }
    }

    func testSpansWrapAtTheLoopHoldTheReadFrameAndFillTheTake() {
        let result = spans([(0, 0, .playing), (1, 1, .held), (2, 1, .playing), (3.5, 0.5, .held), (4.5, 0.5, .playing)],
                           take: 6, asset: 2)
        assertSpans(result, [(0, 1, false), (1, 1, true), (1, 1, false), (0, 0.5, false), (0.5, 1, true), (0.5, 1.5, false)])
        XCTAssertEqual(result.reduce(0) { $0 + $1.duration }, 6, accuracy: 0.0001)
    }

    func testAPlayStretchNeverRunsPastTheFrameTheCreatorFroze() {
        // 2 s passed but the player only advanced 1.9 s (seek and play latency): the missing time is held first.
        assertSpans(spans([(0, 0, .playing), (2, 1.9, .held)], take: 3, asset: 10),
                    [(0, 0.1, true), (0, 1.9, false), (1.9, 1, true)])
        // A clock a hair ahead of the player must not be read as nearly a whole extra loop.
        assertSpans(spans([(0, 0, .playing), (0.05, 4.999, .held)], take: 1, asset: 5),
                    [(0, 0.05, true), (4.999, 0.95, true)])
    }

    func testAHoldReadAtTheEndOfTheLoopStaysInsideTheFile() {
        let result = spans([(0, 0, .playing), (2, 2, .held)], take: 3, asset: 2)
        let hold = try? XCTUnwrap(result.last)
        XCTAssertEqual(hold?.holds, true)
        XCTAssertLessThan(hold?.sourceStart ?? 9, 2)
    }

    // MARK: Bake lifecycle

    func testAPausedTakeBakesInReviewAndUseTakeWaitsForIt() async throws {
        baker.behaviour = .hold
        let flow = makeFlow()
        try await pick(flow)
        _ = try pausedTake(flow)
        try await wait { self.baker.runs == 1 }
        XCTAssertEqual(flow.selectedTake?.backgroundPause?.bake, .baking)
        var intakes = 0
        let using = Task { await flow.useTake { _, _ in intakes += 1; return .attached } }
        try await wait { flow.waitingForBake }
        XCTAssertEqual(intakes, 0, "an unfinished bake is never handed over")
        baker.released = true
        await using.value
        await flow.finishBackgroundHandover()
        XCTAssertEqual(intakes, 1)
        XCTAssertEqual(server.uploads.first?.takeSynced, true)
    }

    func testAFailedBakeKeepsTheOriginalAndSaysSo() async throws {
        baker.behaviour = .fail
        let flow = makeFlow()
        try await pick(flow)
        let reference = try XCTUnwrap(flow.background?.reference)
        _ = try pausedTake(flow)
        try await wait { flow.selectedTake?.backgroundPause?.bake == .keptOriginal }
        XCTAssertEqual(flow.selectedTake?.backgroundPause?.bake.creatorMessage,
                       "Your pauses couldn’t be saved, so the background plays without them.")
        await use(flow)
        XCTAssertEqual(server.uploads, [reference])
        XCTAssertEqual(server.sent.map(\.takeSynced), [false])
        XCTAssertEqual(baker.runs, 1, "a failed bake is not retried forever")
    }

    func testABakeStoppedByAKillStartsAgainAtTheNextOpening() async throws {
        let project = UUID()
        baker.behaviour = .hold
        var dropped: TeleprompterRecordingFlow? = makeFlow(project: project)
        try await pick(try XCTUnwrap(dropped))
        _ = try pausedTake(try XCTUnwrap(dropped))
        try await wait { self.baker.runs == 1 }
        XCTAssertEqual(dropped?.selectedTake?.backgroundPause?.bake, .baking)
        weak var weakFlow = dropped
        dropped = nil
        try await wait("nothing keeps the flow") { weakFlow == nil }
        try await wait("dropping the flow cancels its bake") { self.baker.cancellations == 1 }
        baker.behaviour = .succeed
        let reopened = makeFlow(project: project)
        await reopened.load()
        try await wait { reopened.selectedTake?.backgroundPause?.bake == .baked }
        XCTAssertEqual(baker.runs, 2)
    }

    func testDiscardCancelsTheBakeAndALateResultCannotBringTheTakeBack() async throws {
        baker.behaviour = .hold
        let flow = makeFlow()
        try await pick(flow)
        let take = try pausedTake(flow)
        try await wait { self.baker.runs == 1 }
        let output = flow.store.backgroundFileURL(for: try XCTUnwrap(flow.selectedTake?.backgroundPause?.output))
        flow.discardSelected()
        try await wait { self.baker.cancellations == 1 }
        XCTAssertNil(flow.selectedTake)
        XCTAssertFalse(try flow.store.loadManifests().contains { $0.id == take.id })
        XCTAssertFalse(FileManager.default.fileExists(atPath: output.path))
    }

    func testPickingAnotherBackgroundNeverPrunesABakedFileATakeStillNeeds() async throws {
        let flow = makeFlow()
        try await pick(flow)
        _ = try pausedTake(flow)
        try await wait { flow.selectedTake?.backgroundPause?.bake == .baked }
        let output = flow.store.backgroundFileURL(for: try XCTUnwrap(flow.selectedTake?.backgroundPause?.output))
        flow.stage = .camera
        try await pick(flow)
        XCTAssertTrue(FileManager.default.fileExists(atPath: output.path))
    }

    // MARK: Telling the server

    func testEveryTakeAfterABakedOneStatesItsOwnFileAgain() async throws {
        let project = UUID()
        let first = makeFlow(project: project)
        try await pick(first)
        let original = try XCTUnwrap(first.background?.reference)
        _ = try pausedTake(first)
        try await wait { first.selectedTake?.backgroundPause?.bake == .baked }
        let baked = try XCTUnwrap(first.selectedTake?.backgroundPause?.output)
        await use(first)
        XCTAssertEqual(server.uploads, [baked], "the take-length file, not the original")
        XCTAssertEqual(server.sent, [.set(clientUploadID: "ios-\(baked.id.uuidString)",
                                          eventID: "speaker-bg-set-\(baked.id.uuidString)", takeSynced: true)])
        XCTAssertEqual(first.background?.reference, original, "the next take previews the original")

        let second = makeFlow(project: project)
        await second.load()
        try await wait { second.livePreview != nil }
        let take = try plainTake(second)
        await use(second)
        XCTAssertEqual(server.uploads, [baked, original], "the original was never uploaded before")
        XCTAssertEqual(server.sent.last, .set(clientUploadID: "ios-\(original.id.uuidString)",
                                              eventID: "speaker-bg-set-\(original.id.uuidString)-\(take.id.uuidString)"))

        let third = makeFlow(project: project)
        await third.load()
        try await wait { third.livePreview != nil }
        let again = try plainTake(third)
        await use(third)
        XCTAssertEqual(server.uploads.count, 2, "the original is uploaded once")
        XCTAssertEqual(server.sent.last?.eventID, "speaker-bg-set-\(original.id.uuidString)-\(again.id.uuidString)")
        XCTAssertEqual(server.sent.count, 3)
        await third.syncBackgroundStatement()
        XCTAssertEqual(server.sent.count, 3, "stated once")
    }

    func testARefusedTakeSyncedStatementNamesTheOriginalWithItsOwnEventID() async throws {
        server.outcomes = [.pauseUnavailable]
        let flow = makeFlow()
        try await pick(flow)
        let original = try XCTUnwrap(flow.background?.reference)
        let take = try pausedTake(flow)
        try await wait { flow.selectedTake?.backgroundPause?.bake == .baked }
        let baked = try XCTUnwrap(flow.selectedTake?.backgroundPause?.output)
        await use(flow)
        XCTAssertEqual(server.uploads, [baked, original])
        XCTAssertEqual(server.sent.count, 2)
        XCTAssertEqual(server.sent.last, .set(clientUploadID: "ios-\(original.id.uuidString)",
                                              eventID: "speaker-bg-set-\(original.id.uuidString)-\(take.id.uuidString)"))
        XCTAssertNotEqual(server.sent[0].eventID, server.sent[1].eventID)
        XCTAssertEqual(flow.backgroundNote, TeleprompterRecordingFlow.pausesDroppedMessage)
        XCTAssertEqual(flow.store.loadBackgroundStatement()?.stated, true)
        await flow.uploadBackgroundIfNeeded()
        XCTAssertEqual(server.sent.count, 2, "the refused file is not offered again")
    }

    /// I38: the app was killed while Use take handed the take over; the next opening learns it was attached.
    private func finishInterruptedIntake(_ take: TeleprompterTakeManifest, in flow: TeleprompterRecordingFlow,
                                         project: UUID) async throws -> TeleprompterRecordingFlow {
        var saved = try XCTUnwrap(try flow.store.loadManifests().first { $0.id == take.id })
        saved.status = .attaching; saved.slot = .pending; saved.intakeAttempted = true
        try flow.store.save(manifest: saved)
        let reopened = makeFlow(project: project)
        await reopened.load()
        reopened.apply(.attached)
        await reopened.uploadBackgroundIfNeeded()
        return reopened
    }

    func testAnIntakeFinishedAtTheNextOpeningStillStatesTheTakesOwnFile() async throws {
        let project = UUID()
        let first = makeFlow(project: project)
        try await pick(first)
        let original = try XCTUnwrap(first.background?.reference)
        let paused = try pausedTake(first)
        try await wait { first.selectedTake?.backgroundPause?.bake == .baked }
        let baked = try XCTUnwrap(first.selectedTake?.backgroundPause?.output)
        _ = try await finishInterruptedIntake(paused, in: first, project: project)
        XCTAssertEqual(server.uploads, [baked])
        XCTAssertEqual(server.sent.map(\.takeSynced), [true])

        // The next take has no pause: it must not inherit the pauses already stated.
        let second = makeFlow(project: project)
        await second.load()
        try await wait { second.livePreview != nil }
        let plain = try plainTake(second)
        _ = try await finishInterruptedIntake(plain, in: second, project: project)
        XCTAssertEqual(server.uploads, [baked, original])
        XCTAssertEqual(server.sent.last?.eventID, "speaker-bg-set-\(original.id.uuidString)-\(plain.id.uuidString)")
    }

    func testAnUploadThatDidNotHappenIsFinishedAtTheNextOpening() async throws {
        let project = UUID()
        server.uploadResult = "No connection."
        let flow = makeFlow(project: project)
        try await pick(flow)
        _ = try pausedTake(flow)
        try await wait { flow.selectedTake?.backgroundPause?.bake == .baked }
        let baked = try XCTUnwrap(flow.selectedTake?.backgroundPause?.output)
        await use(flow)
        XCTAssertEqual(server.sent, [], "a file that is not in the pool is not named")
        XCTAssertNotNil(flow.backgroundNote)

        server.uploadResult = nil
        let reopened = makeFlow(project: project)
        await reopened.load()
        await reopened.syncBackgroundStatement()
        XCTAssertEqual(server.uploads, [baked, baked])
        XCTAssertEqual(server.sent.map(\.takeSynced), [true])
    }

    func testClearingAfterOnlyBakedTakesStillSendsAClear() async throws {
        let flow = makeFlow()
        try await pick(flow)
        _ = try pausedTake(flow)
        try await wait { flow.selectedTake?.backgroundPause?.bake == .baked }
        await use(flow)
        flow.clearBackground()
        await flow.syncBackgroundStatement()
        guard case .clear = server.sent.last else { return XCTFail("\(server.sent)") }
        XCTAssertNil(flow.store.loadBackgroundStatement())
    }

    func testWithoutTheCapabilityAtUseTakeTheOriginalIsUsed() async throws {
        let project = UUID()
        let recording = makeFlow(project: project)
        try await pick(recording)
        let original = try XCTUnwrap(recording.background?.reference)
        _ = try pausedTake(recording)
        try await wait { recording.selectedTake?.backgroundPause?.bake == .baked }

        let closed = makeFlow(project: project, pause: false)
        await closed.load()
        await use(closed)
        XCTAssertEqual(server.uploads, [original])
        XCTAssertEqual(server.sent.map(\.takeSynced), [false])
        XCTAssertEqual(closed.backgroundNote, TeleprompterRecordingFlow.pausesDroppedMessage)
    }

    func testThePauseCapabilityIsOffUnlessTheServerAdvertisesIt() throws {
        func capabilities(_ extra: String) throws -> CreationCapabilities {
            try JSONDecoder().decode(CreationCapabilities.self, from: Data(#"{"formats":[]\#(extra)}"#.utf8))
        }
        XCTAssertFalse(try capabilities("").speakerBackgroundPauseEnabled)
        XCTAssertFalse(try capabilities(#","speaker_background_pause":false"#).speakerBackgroundPauseEnabled)
        XCTAssertTrue(try capabilities(#","speaker_background_pause":true"#).speakerBackgroundPauseEnabled)
    }
}
