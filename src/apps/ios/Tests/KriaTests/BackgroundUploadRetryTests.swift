import AVFoundation
import Combine
import KriaMediaEngine
import Photos
import XCTest
import UIKit
@testable import Kria

@MainActor final class BackgroundUploadRetryTests: XCTestCase {
    // Every test gets its own request scope, and closes it on the way out: see `UploadRetryProtocol`.
    override func setUp() { super.setUp(); UploadRetryProtocol.beginTest() }
    override func tearDown() { UploadRetryProtocol.endTest(); super.tearDown() }

    // MARK: KRI-1924 places in the chat

    /// A photo place saved as "before the first message" (`-1`) by an older version is dropped at launch, so the photo
    /// gets a new one. Places of uploads that are gone are not kept.
    func testUnusableChatPlacesAreDroppedAtLaunch() throws {
        let key = "kria.test.places.\(UUID().uuidString)", project = UUID().uuidString
        let photos = [project: ["top": MontagePhotoAnchor(rowID: "upload-a", afterSequence: -1, localOrder: 1),
                                "kept": MontagePhotoAnchor(rowID: "upload-b", afterSequence: 4, localOrder: 2)]]
        let gone = ChatPendingUpload(id: UUID(), afterSequence: 4, localOrder: 1)
        UserDefaults.standard.set(try JSONEncoder().encode(photos), forKey: key + ".montage-photo-anchors")
        UserDefaults.standard.set(try JSONEncoder().encode([gone.id: gone]), forKey: key + ".chat-upload-anchors")
        defer { for suffix in [".montage-photo-anchors", ".chat-upload-anchors"] { UserDefaults.standard.removeObject(forKey: key + suffix) } }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))

        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())

        XCTAssertEqual(coordinator.montagePhotoAnchors, [project: ["kept": MontagePhotoAnchor(rowID: "upload-b", afterSequence: 4, localOrder: 2)]])
        XCTAssertNil(coordinator.chatUploadAnchor(gone.id))
    }

    // MARK: KRI-1935 no connection while a clip is being prepared, and an attach whose answer was lost

    /// A server that can be out of reach. Reservations and attaches it answered, or did not, are counted.
    private final class FlakyServer {
        var offline = true
        var uploadIDs: [String] = []
        var attaches = 0
        let mediaID = "analysis-proxy-1"
        let projectID = UUID()
        let key = "kria.test.flaky.\(UUID().uuidString)"
        var project: ProjectDirectory { BackgroundUploadCoordinator.projectDirectory(projectID) }

        @MainActor func start() {
            UploadRetryProtocol.handler = { [self] transport in
                let path = transport.request.url?.path ?? ""
                let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(transport.request))) as? [String: Any]
                if path.hasSuffix("upload-urls"), let id = (body?["files"] as? [[String: Any]])?.first?["client_upload_id"] as? String { uploadIDs.append(id) }
                guard !offline else { transport.loseConnection(); return }
                if transport.request.httpMethod == "PUT" { transport.finish(200, Data()); return }
                if path.hasSuffix("upload-urls") {
                    transport.finish(200, Data(#"[{"media_id":"\#(mediaID)","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
                    return
                }
                if path.hasSuffix("/media") { attaches += 1 }
                let media = attaches > 0 ? #"{"media_id":"\#(mediaID)","filename":"clip.mov","kind":"video"}"# : ""
                transport.finish(200, Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":1,"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[\#(media)]}}"#.utf8))
            }
        }
    }

    /// `launch` stands for one start of Kria: every coordinator reads what the last one saved.
    private func flakyServer() -> (FlakyServer, launch: () -> BackgroundUploadCoordinator) {
        let server = FlakyServer()
        server.start()
        addTeardownBlock { [key = server.key, root = server.project.root] in
            for suffix in ["", ".preparing", ".photo-selection", ".chat-upload-anchors", ".places-of-clips-sent-again"] { UserDefaults.standard.removeObject(forKey: key + suffix) }
            try? FileManager.default.removeItem(at: root)
        }
        return (server, {
            let configuration = UploadRetryProtocol.configuration()
            let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
            let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: server.key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
            coordinator.pickSettle = { _ in }
            return coordinator
        })
    }

    /// Picks one video for a phone-rendered project, as the Photos picker does, and waits until it is reserved or not.
    private func pickVideo(_ server: FlakyServer, in coordinator: BackgroundUploadCoordinator) async throws -> UploadRecoveryRecord? {
        let video = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-clip.mov")
        try await writeTestVideo(video)
        await coordinator.select(.init(assetIdentifier: "asset-1", projectID: server.projectID, role: .clip, purpose: .analysisProxy,
                                       itemID: nil, limit: nil, attachedMediaIDs: [])) { [capturedRaw] in
            let id = try XCTUnwrap(coordinator.photoSelections[server.projectID.uuidString]?.entries.values.first?.recordID)
            ClipCaptureStore.shared.set(capturedRaw, for: id)
            return video
        }?.value
        if let id = coordinator.records.first?.id { addTeardownBlock { @MainActor in ClipCaptureStore.shared.remove(id) } }
        return coordinator.records.first
    }

    private func files(in directory: URL) -> [String] { (try? FileManager.default.contentsOfDirectory(atPath: directory.path)) ?? [] }
    private func ledger(_ server: FlakyServer, _ coordinator: BackgroundUploadCoordinator) -> PhotoSelectionEntry? {
        coordinator.photoSelections[server.projectID.uuidString]?.entries.values.first
    }

    func testAPickThatCannotReachTheServerIsKeptThroughARelaunchAndRetryAttachesItOnce() async throws {
        let (server, launch) = flakyServer()
        let first = launch()
        let kept = try await pickVideo(server, in: first)
        let record = try XCTUnwrap(kept, "the clip is kept")
        XCTAssertTrue(record.offersRetry)
        XCTAssertEqual(first.failures.map(\.cause), [.uploadFailed])
        XCTAssertEqual(ledger(server, first)?.recordID, record.id, "it is still ticked in the picker")
        XCTAssertTrue(BackgroundUploadCoordinator.inProgressRecords(first.records).isEmpty, "Send does not wait for it")
        XCTAssertNotNil(ClipCaptureStore.shared.capture(for: record.id))

        // Closed and opened again, still without a connection.
        let second = launch()
        XCTAssertTrue(second.recoverInterruptedPreparations().isEmpty, "it is not prepared a second time")
        await second.restorePendingTasks()
        XCTAssertEqual(second.records.map(\.id), [record.id])
        XCTAssertEqual(second.records.first?.offersRetry, true)

        server.offline = false
        await second.retryUpload(recordID: record.id)
        for _ in 0..<400 where !second.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        XCTAssertTrue(second.records.isEmpty)
        XCTAssertTrue(second.failures.isEmpty)
        XCTAssertEqual(server.attaches, 1)
        XCTAssertGreaterThanOrEqual(server.uploadIDs.count, 3)
        XCTAssertEqual(Set(server.uploadIDs), ["ios-\(record.id.uuidString)"], "every try is the same upload to the server")
        XCTAssertNotNil(try SourceAssetStore(project: server.project).resolve(mediaIDs: [server.mediaID])[server.mediaID], "the phone finds the clip's original for its render")
        XCTAssertEqual(ledger(server, second)?.mediaID, server.mediaID)
        XCTAssertNil(ClipCaptureStore.shared.capture(for: record.id))
    }

    func testAPickTakenOutBeforeItWasReservedLeavesNoFiles() async throws {
        let (server, launch) = flakyServer()
        let coordinator = launch()
        let kept = try await pickVideo(server, in: coordinator)
        let record = try XCTUnwrap(kept)
        XCTAssertEqual(files(in: server.project.originals).count, 1)

        let outcome = await coordinator.deselect(assetIdentifier: "asset-1", projectID: server.projectID, role: .clip, itemID: nil)

        XCTAssertEqual(outcome, .cancelledUpload)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertNil(ledger(server, coordinator))
        XCTAssertEqual(files(in: server.project.originals), [])
        XCTAssertEqual(files(in: server.project.proxies), [])
        XCTAssertFalse(FileManager.default.fileExists(atPath: record.localFilePath))
    }

    // MARK: KRI-1981 Cancel puts the ledger back

    /// What `FootagePickerView.reconcile` does with one change of the picker's selection, against the real ledger. A new
    /// pick loads slowly here, so an untick or Cancel catches it before anything is sent.
    private func pickerChanged(to selection: [String], in visit: PhotoPickerVisit, _ server: FlakyServer, _ coordinator: BackgroundUploadCoordinator) async {
        let changes = visit.changes(selection: selection, ledger: coordinator.preselectedIdentifiers(projectID: server.projectID, role: .clip, attachedMediaIDs: []))
        coordinator.pruneSelectionFailures(projectID: server.projectID, role: .clip, itemID: nil, chosen: changes.kept)
        for identifier in changes.add {
            coordinator.select(.init(assetIdentifier: identifier, projectID: server.projectID, role: .clip, purpose: .analysisProxy,
                                     itemID: nil, limit: nil, attachedMediaIDs: [])) {
                try await Task.sleep(for: .seconds(30))
                throw CancellationError()
            }
        }
        for identifier in changes.remove {
            _ = await coordinator.deselect(assetIdentifier: identifier, projectID: server.projectID, role: .clip, itemID: nil)
        }
    }

    /// Tadic (22:40): Cancel restores the ledger as it was when the sheet opened, not only the count. An earlier clip
    /// whose upload failed (it waits for Retry) is unticked, another clip is picked, then Cancel. An untick that reached
    /// the ledger at once would cancel that upload and prune its Retry line, and Cancel could only pick it again as a
    /// new upload.
    func testCancelAfterUntickingAnEarlierClipAndPickingAnotherPutsTheLedgerBack() async throws {
        let (server, launch) = flakyServer()
        let coordinator = launch()
        let kept = try await pickVideo(server, in: coordinator)
        let earlier = try XCTUnwrap(kept, "an earlier clip that waits for Retry")
        let ledgerAtOpen = coordinator.photoSelections[server.projectID.uuidString]
        let failuresAtOpen = coordinator.failures
        XCTAssertEqual(failuresAtOpen.map(\.cause), [.uploadFailed])
        let opening = coordinator.preselectedIdentifiers(projectID: server.projectID, role: .clip, attachedMediaIDs: [])
        XCTAssertEqual(opening, ["asset-1"])
        var visit = PhotoPickerVisit()
        visit.open(ledger: opening)

        await pickerChanged(to: [], in: visit, server, coordinator)
        XCTAssertEqual(coordinator.failures, failuresAtOpen, "the unticked clip keeps its Retry line while the sheet is open")
        await pickerChanged(to: ["asset-new"], in: visit, server, coordinator)
        // Cancel: the sheet puts its opening selection back, then closes.
        await pickerChanged(to: opening, in: visit, server, coordinator)
        visit.close()
        await pickerChanged(to: opening, in: visit, server, coordinator)

        XCTAssertEqual(coordinator.photoSelections[server.projectID.uuidString], ledgerAtOpen, "the ledger is as it was when the sheet opened")
        XCTAssertEqual(coordinator.failures, failuresAtOpen, "the earlier clip still offers Retry")
        XCTAssertEqual(coordinator.records.map(\.id), [earlier.id])
        XCTAssertEqual(coordinator.records.first?.offersRetry, true)
    }

    /// The control: Done after the same untick lets the earlier clip go, as an untick always has.
    func testDoneAfterUntickingAnEarlierClipLetsItGo() async throws {
        let (server, launch) = flakyServer()
        let coordinator = launch()
        let kept = try await pickVideo(server, in: coordinator)
        _ = try XCTUnwrap(kept)
        var visit = PhotoPickerVisit()
        visit.open(ledger: coordinator.preselectedIdentifiers(projectID: server.projectID, role: .clip, attachedMediaIDs: []))

        await pickerChanged(to: [], in: visit, server, coordinator)
        visit.close()
        await pickerChanged(to: [], in: visit, server, coordinator)

        XCTAssertNil(ledger(server, coordinator))
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    // MARK: KRI-1981 a replacement at the limit waits for the clip it replaces

    /// A project at its clip limit, counted as the real routes count it: `upload-urls` and an attach are refused
    /// (`clip_cap_exceeded`) while `limit` clips are attached, and `remove_media` frees a place, or is refused the way a
    /// running render refuses it. Reservations, attaches and removals are logged by name, in order; reads and PUTs are
    /// answered and not logged.
    @MainActor private final class FullProjectServer {
        let projectID = UUID()
        let limit: Int
        private(set) var attached: [String]
        private(set) var log: [String] = []
        var refusesRemoval = false
        /// The selection work the picker started, so a test can wait for it to end.
        var picks: [Task<Void, Never>] = []
        private var revision = 1

        init(limit: Int, attached: [String]) {
            self.limit = limit
            self.attached = attached
            UploadRetryProtocol.handler = { [weak self] transport in
                guard let self else { return }
                let request = transport.request
                let path = request.url?.path ?? ""
                if request.httpMethod == "PUT" { transport.finish(200, Data()); return }
                let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(request))) as? [String: Any]
                if path.hasSuffix("/upload-urls") {
                    guard self.attached.count < self.limit else {
                        self.log.append("reserve refused")
                        transport.finish(400, Data(#"{"detail":"This item is capped at \#(self.limit) clips. You currently have \#(self.attached.count); you can add 0 more."}"#.utf8))
                        return
                    }
                    self.log.append("reserve")
                    transport.finish(200, Data(#"[{"media_id":"clip-new","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip-new.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
                    return
                }
                if path.hasSuffix("/media") {
                    let mediaID = (body?["media"] as? [[String: Any]])?.first?["media_id"] as? String ?? "?"
                    guard self.attached.count < self.limit else {
                        self.log.append("attach refused")
                        transport.finish(409, Data(#"{"detail":"This item is capped at \#(self.limit) clips"}"#.utf8))
                        return
                    }
                    self.log.append("attach \(mediaID)")
                    self.attached.append(mediaID)
                    self.revision += 1
                } else if path.hasSuffix("/actions") {
                    let mediaID = (body?["payload"] as? [String: Any])?["media_id"] as? String ?? "?"
                    guard !self.refusesRemoval, let index = self.attached.firstIndex(of: mediaID) else {
                        self.log.append("remove refused")
                        transport.finish(409, Data(#"{"detail":"A render is running"}"#.utf8))
                        return
                    }
                    self.log.append("remove \(mediaID)")
                    self.attached.remove(at: index)
                    self.revision += 1
                }
                let media = self.attached.map { #"{"media_id":"\#($0)","filename":"clip.mov","kind":"video"}"# }.joined(separator: ",")
                transport.finish(200, Data(#"{"id":"\#(self.projectID.uuidString)","title":"t","status":"draft","revision":\#(self.revision),"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[\#(media)]}}"#.utf8))
            }
        }
    }

    /// `asset-a` and `asset-b` are attached as `clip-a` and `clip-b`, and the limit is two clips: the project is full.
    private func fullProject() throws -> (FullProjectServer, BackgroundUploadCoordinator) {
        let server = FullProjectServer(limit: 2, attached: ["clip-a", "clip-b"])
        let ledger = [("asset-a", "clip-a"), ("asset-b", "clip-b")].map {
            PhotoSelectionEntry(assetIdentifier: $0.0, recordID: UUID(), mediaID: $0.1, role: .clip, itemID: nil, boundAt: Date())
        }
        let coordinator = try attachChainCoordinator([], projectID: server.projectID, ledger: ledger)
        coordinator.pickSettle = { _ in }
        coordinator.pickThumbnails = { _ in AsyncStream { $0.finish() } }
        return (server, coordinator)
    }

    private func chosen(_ server: FullProjectServer, _ coordinator: BackgroundUploadCoordinator) -> [String] {
        coordinator.preselectedIdentifiers(projectID: server.projectID, role: .clip, attachedMediaIDs: Set(server.attached))
    }

    /// What `FootagePickerView.reconcile` does with one change of the picker's selection, at the project's limit. The
    /// room left is counted as the view counts it (`ClipSelectionCapacity`), a new pick's file is at hand at once, so
    /// its reservation is fast, and removals, with the picks that wait for their places, go to the coordinator as the
    /// view sends them.
    @discardableResult
    private func pickerChanged(to selection: [String], in visit: inout PhotoPickerVisit, _ server: FullProjectServer,
                               _ coordinator: BackgroundUploadCoordinator) async -> RemovalsThenPicks? {
        let room = ClipSelectionCapacity(maximum: server.limit, existing: server.attached.count + coordinator.records.count,
                                         reserved: coordinator.reservedCount(projectID: server.projectID, role: .clip)).remaining
        let changes = visit.changes(selection: selection, ledger: chosen(server, coordinator), room: room)
        coordinator.pruneSelectionFailures(projectID: server.projectID, role: .clip, itemID: nil, chosen: changes.kept)
        func start(_ identifier: String) -> Bool {
            let work = coordinator.select(.init(assetIdentifier: identifier, projectID: server.projectID, role: .clip, purpose: .cloudRenderSource,
                                                itemID: nil, limit: nil, attachedMediaIDs: Set(server.attached))) {
                let file = FileManager.default.temporaryDirectory.appending(path: "pick-\(UUID().uuidString).mp4")
                try Data("clip \(identifier)".utf8).write(to: file)
                return file
            }
            guard let work else { return false }
            server.picks.append(work)
            return true
        }
        for identifier in changes.add { _ = start(identifier) }
        guard !changes.remove.isEmpty || !changes.afterRemovals.isEmpty else { return nil }
        visit.handOver(changes.afterRemovals)
        let result = await coordinator.deselect(changes.remove, projectID: server.projectID, role: .clip, itemID: nil,
                                                thenStart: changes.afterRemovals) { selection.contains($0) && start($0) }
        visit.release(changes.afterRemovals)
        return result
    }

    /// The creator taps Done or Cancel seconds after picking, not in the same instant. By then any pick the picker
    /// started has had its reservation answered. Without this pause a started pick is still in its `pickSettle` wait
    /// when Done runs, so the removal wins the race and a pick reserved too early into a full project goes unseen.
    private func creatorPauses(_ server: FullProjectServer) async {
        for work in server.picks { await work.value }
    }

    /// Waits for the selection work the picker started to end, then for an upload it left to attach.
    private func settle(_ server: FullProjectServer, _ coordinator: BackgroundUploadCoordinator) async throws {
        for work in server.picks { await work.value }
        for _ in 0..<400 where !coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }
    }

    /// Tadic (23:18): at the limit, untick an attached clip, pick its replacement (whose reservation is fast), then Done.
    /// The unticked clip keeps its place until Done, so the replacement is reserved only once the server has confirmed
    /// that clip's removal. Reserved any earlier, it reaches a full project, which refuses it.
    func testAReplacementAtTheLimitIsReservedOnlyOnceTheClipItReplacesIsOut() async throws {
        let (server, coordinator) = try fullProject()
        var visit = PhotoPickerVisit()
        visit.open(ledger: chosen(server, coordinator))

        await pickerChanged(to: ["asset-b"], in: &visit, server, coordinator)
        await pickerChanged(to: ["asset-b", "asset-new"], in: &visit, server, coordinator)
        await creatorPauses(server)
        visit.close()   // Done
        await pickerChanged(to: ["asset-b", "asset-new"], in: &visit, server, coordinator)
        try await settle(server, coordinator)

        XCTAssertEqual(server.log, ["remove clip-a", "reserve", "attach clip-new"])
        XCTAssertEqual(server.attached, ["clip-b", "clip-new"])
        XCTAssertTrue(coordinator.failures.isEmpty, "\(coordinator.failures.map(\.message))")
        XCTAssertEqual(chosen(server, coordinator), ["asset-b", "asset-new"])
    }

    /// The control: Cancel in the same visit leaves the project as it was. Nothing was reserved for the replacement and
    /// nothing was removed, and the ledger and the records are as they were when the sheet opened.
    func testCancelAfterPickingAReplacementAtTheLimitLeavesTheProjectAsItWas() async throws {
        let (server, coordinator) = try fullProject()
        let ledgerAtOpen = coordinator.photoSelections[server.projectID.uuidString]
        let opening = chosen(server, coordinator)
        var visit = PhotoPickerVisit()
        visit.open(ledger: opening)

        await pickerChanged(to: ["asset-b"], in: &visit, server, coordinator)
        await pickerChanged(to: ["asset-b", "asset-new"], in: &visit, server, coordinator)
        await creatorPauses(server)
        // Cancel: the sheet puts its opening selection back, then closes.
        await pickerChanged(to: opening, in: &visit, server, coordinator)
        visit.close()
        await pickerChanged(to: opening, in: &visit, server, coordinator)
        try await settle(server, coordinator)

        XCTAssertEqual(server.log, [], "nothing was reserved, removed or attached")
        XCTAssertEqual(server.attached, ["clip-a", "clip-b"])
        XCTAssertEqual(coordinator.photoSelections[server.projectID.uuidString], ledgerAtOpen)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty)
    }

    /// Tadic (23:18): the clip the replacement waits for can't be removed (a render is running). Nothing starts in its
    /// place, and the picker is told to drop the replacement. The clip stays, and the refusal says why.
    func testAReplacementDoesNotStartWhenTheClipItReplacesCannotBeRemoved() async throws {
        let (server, coordinator) = try fullProject()
        server.refusesRemoval = true
        let ledgerAtOpen = coordinator.photoSelections[server.projectID.uuidString]
        var visit = PhotoPickerVisit()
        visit.open(ledger: chosen(server, coordinator))

        await pickerChanged(to: ["asset-b"], in: &visit, server, coordinator)
        await pickerChanged(to: ["asset-b", "asset-new"], in: &visit, server, coordinator)
        await creatorPauses(server)
        visit.close()   // Done
        let done = await pickerChanged(to: ["asset-b", "asset-new"], in: &visit, server, coordinator)
        try await settle(server, coordinator)

        XCTAssertEqual(server.log, ["remove refused"], "nothing was reserved for the replacement")
        XCTAssertEqual(server.attached, ["clip-a", "clip-b"])
        XCTAssertEqual(done?.outcomes.count, 1)
        if case .refused? = done?.outcomes.first {} else { XCTFail("the removal is refused: \(String(describing: done?.outcomes))") }
        XCTAssertEqual(done?.leftOut, ["asset-new"], "the picker drops it")
        XCTAssertEqual(coordinator.photoSelections[server.projectID.uuidString], ledgerAtOpen)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty, "no reservation was sent, so none was refused")
    }

    /// A camera take, a recording and an editor source are kept by their own screen, which offers its own way back.
    func testACallerThatKeepsItsOwnFileIsStillToldNo() async throws {
        let (server, launch) = flakyServer()
        let coordinator = launch()
        let take = FileManager.default.temporaryDirectory.appending(path: "take-\(UUID().uuidString).mov")
        try await writeTestVideo(take)
        defer { try? FileManager.default.removeItem(at: take) }

        let accepted = await coordinator.enqueue(fileURL: take, projectID: server.projectID, source: .files, consentGiven: true, purpose: .analysisProxy)

        XCTAssertFalse(accepted)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertEqual(files(in: server.project.originals), [])
    }

    /// Kria was closed while the clip was being prepared, and is opened again without a connection.
    func testAClipResumedWithoutAConnectionOffersRetryInsteadOfPreparingForever() async throws {
        let (server, launch) = flakyServer()
        let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mov")
        try await writeTestVideo(staged)
        let entry = PreparingUpload(id: UUID(), projectID: server.projectID, localFilePath: staged.path, filename: "clip.mov", source: .photos,
                                    purpose: .analysisProxy, role: .clip, itemID: nil, lastHeartbeatAt: Date().addingTimeInterval(-120), launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(server.key).preparing")
        let coordinator = launch()

        for task in coordinator.recoverInterruptedPreparations() { await task.value }

        XCTAssertEqual(coordinator.records.map(\.id), [entry.id])
        XCTAssertEqual(coordinator.records.first?.offersRetry, true)
        XCTAssertTrue(coordinator.inFlight.isEmpty, "Send does not wait for it")
        XCTAssertFalse(FileManager.default.fileExists(atPath: staged.path), "only the prepared copy is kept")

        server.offline = false
        await coordinator.retryUpload(recordID: entry.id)
        for _ in 0..<400 where !coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }
        XCTAssertEqual(server.attaches, 1)
    }

    /// The chat reads that A and C were added. A's answer was lost, C's attach is still running, B really failed.
    func testOnlyAFailedClipTheChatReadsAsAddedIsSettledAndNothingIsSent() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        var a = try storedClip(projectID: projectID, mediaID: "clip-a", taskIdentifier: 991)
        var b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let c = try storedClip(projectID: projectID, mediaID: "clip-c", taskIdentifier: 993)
        a.uploadFailed = true
        b.uploadFailed = true
        let pick = PhotoSelectionEntry(assetIdentifier: "asset-a", recordID: a.id, mediaID: nil, role: .clip, itemID: nil, boundAt: nil)
        let coordinator = try attachChainCoordinator([a, b, c], projectID: projectID, ledger: [pick])
        for record in [a, b] {
            coordinator.reportFailure(id: record.id, projectID: projectID, role: .clip, filename: record.filename, message: "offline", cause: .uploadFailed)
        }

        await coordinator.settleAttached([a.id, c.id])

        XCTAssertEqual(coordinator.records.map(\.id), [b.id, c.id])
        XCTAssertEqual(coordinator.failures.map(\.id), [b.id])
        XCTAssertEqual(server.requests, [])
        XCTAssertFalse(FileManager.default.fileExists(atPath: a.localFilePath))
        XCTAssertEqual(coordinator.preselectedIdentifiers(projectID: projectID, role: .clip, itemID: nil, attachedMediaIDs: ["clip-a"]), ["asset-a"], "still ticked, so it is not added twice")
    }

    /// The same for a photo: the plan item lists it, so it was registered. A registration that was sent again when Kria
    /// was opened, and fails after that, leaves no error line for it.
    func testAFailedPhotoThePlanItemListsIsSettled() async throws {
        let projectID = UUID()
        func photo(_ reservation: String, task: Int) throws -> UploadRecoveryRecord {
            let file = FileManager.default.temporaryDirectory.appending(path: "photo-\(UUID().uuidString).jpg")
            try Data([0xFF, 0xD8, 0xFF, 0xD9]).write(to: file)
            addTeardownBlock { try? FileManager.default.removeItem(at: file) }
            return UploadRecoveryRecord(
                id: UUID(), projectID: projectID, localFilePath: file.path, filename: file.lastPathComponent, source: .photos,
                purpose: .cloudRenderSource, mediaID: reservation, gcsPath: "pool/\(reservation).jpg", contentType: "image/jpeg",
                uploadCompleted: true, taskIdentifier: task, retryCount: 1, mediaRole: .visual, itemID: "item", visualReservationID: reservation,
                uploadFailed: true
            )
        }
        let added = try photo("photo-1", task: 991), failed = try photo("photo-2", task: 992)
        let coordinator = try attachChainCoordinator([added, failed], projectID: projectID)
        let listed = try JSONDecoder().decode(CreationVisual.self, from: Data(#"{"id":"photo-1","kind":"image","status":"ready"}"#.utf8))

        var sentAgain: UploadRetryProtocol?
        UploadRetryProtocol.handler = { transport in
            if sentAgain == nil { sentAgain = transport } else { transport.loseConnection() }
        }
        let restore = Task { await coordinator.restorePendingTasks() }
        for _ in 0..<200 where sentAgain == nil { try await Task.sleep(for: .milliseconds(10)) }

        coordinator.settleRegistered([listed], itemID: "another item")
        XCTAssertEqual(coordinator.records.count, 2)
        coordinator.settleRegistered([listed], itemID: "item")
        XCTAssertEqual(coordinator.records.map(\.id), [failed.id])

        try XCTUnwrap(sentAgain).loseConnection()
        await restore.value
        XCTAssertEqual(coordinator.records.map(\.id), [failed.id])
        XCTAssertEqual(coordinator.failures.map(\.id), [failed.id])
    }

    // MARK: KRI-1941 the place of a clip that was sent again

    /// By Retry, or by itself when Kria is opened again: a failed clip, and one that was uploading or being prepared when
    /// Kria was closed, also when iOS finished its upload in the meantime.
    func testAClipSentAgainKeepsItsPlaceInTheChatForGood() async throws {
        enum Way: CaseIterable { case retry, failed, uploading, uploadedMeanwhile, preparing }
        let uploads = URLSession(configuration: UploadRetryProtocol.configuration())
        defer { uploads.invalidateAndCancel() }
        for way in Way.allCases {
            let (server, launch) = flakyServer()
            var first = launch()
            let id: UUID
            var uploaded: URLSessionTask?
            if way == .preparing {
                let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mov")
                try await writeTestVideo(staged)
                let entry = PreparingUpload(id: UUID(), projectID: server.projectID, localFilePath: staged.path, filename: "clip.mov", source: .photos,
                                            purpose: .analysisProxy, role: .clip, itemID: nil, lastHeartbeatAt: Date().addingTimeInterval(-120), launchToken: UUID())
                UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(server.key).preparing")
                id = entry.id
            } else {
                let picked = try await pickVideo(server, in: first)
                var record = try XCTUnwrap(picked)
                id = record.id
                if way == .uploadedMeanwhile {
                    server.offline = false
                    uploaded = await withCheckedContinuation { done in
                        nonisolated(unsafe) var task: URLSessionDataTask!
                        var request = URLRequest(url: URL(string: "https://uploads.test/put")!)
                        request.httpMethod = "PUT"
                        task = uploads.dataTask(with: request) { _, _, _ in done.resume(returning: task) }
                        task.resume()
                    }
                    record.taskIdentifier = try XCTUnwrap(uploaded).taskIdentifier
                    (record.mediaID, record.gcsPath, record.contentType) = (server.mediaID, "users/u/clip.mp4", "video/mp4")
                }
                if way == .uploading || way == .uploadedMeanwhile {
                    record.uploadFailed = nil
                    UserDefaults.standard.set(try JSONEncoder().encode([record]), forKey: server.key)
                    first = launch()
                }
            }
            first.rememberChatUploadAnchor(ChatPendingUpload(id: id, afterSequence: 4, localOrder: 2))
            XCTAssertTrue(first.placesOfClipsSentAgain.isEmpty, "\(way)")

            server.offline = false
            let sender = way == .retry ? first : launch()
            if way == .retry { await sender.retryUpload(recordID: id) } else if let uploaded {
                sender.urlSession(uploads, task: uploaded, didCompleteWithError: nil)
            } else {
                for task in sender.recoverInterruptedPreparations() { await task.value }
                await sender.restorePendingTasks()
            }
            for _ in 0..<400 where !sender.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

            XCTAssertEqual(server.attaches, 1, "\(way)")
            for coordinator in [sender, launch()] {
                let place = coordinator.placesOfClipsSentAgain[id]
                XCTAssertEqual([place?.afterSequence, place?.localOrder], [4, 2], "\(way)")
            }
        }
    }

    /// Also when a chat is opened, which looks for unfinished uploads, while the clip is still on its way.
    func testAClipThatNeverFailedKeepsNoPlace() async throws {
        let (server, launch) = flakyServer()
        server.offline = false
        let coordinator = launch()
        _ = try await pickVideo(server, in: coordinator)
        let id = try XCTUnwrap(ledger(server, coordinator)?.recordID)
        coordinator.rememberChatUploadAnchor(ChatPendingUpload(id: id, afterSequence: 4, localOrder: 2))
        await coordinator.restorePendingTasks()
        for _ in 0..<400 where !coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        XCTAssertGreaterThanOrEqual(server.attaches, 1)
        let later = launch()
        XCTAssertTrue(coordinator.placesOfClipsSentAgain.isEmpty && later.placesOfClipsSentAgain.isEmpty)
        XCTAssertNil(later.chatUploadAnchor(id))
    }

    // MARK: KRI-300 capture-context cleanup

    private func visualCoordinator(attach: Bool) throws -> (BackgroundUploadCoordinator, UUID, URL, () -> Void) {
        let key = "kria.test.visualcapture.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "photo-\(UUID().uuidString).jpg")
        try Data([0xFF, 0xD8, 0xFF, 0xD9]).write(to: source)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        UploadRetryProtocol.handler = { transport in
            let path = transport.request.url?.path ?? ""
            if transport.request.httpMethod == "PUT" { if attach { transport.finish(200, Data()) }; return }
            if path.hasSuffix("upload-urls") { transport.finish(200, Data(#"{"urls":[{"reservation_id":"res-1","upload_url":"https://uploads.test/put","gcs_path":"pool/photo.jpg","upload_headers":{}}]}"#.utf8)); return }
            if path.hasSuffix("/assets") { transport.finish(200, Data(#"{"id":"asset-1","kind":"image","status":"ready","source_filename":"photo.jpg","display_url":null,"preview_url":null,"retryable":false}"#.utf8)); return }
            if path.contains("creation-threads") { transport.finish(200, Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":1,"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[]}"#.utf8)); return }
            transport.finish(200, Data("{}".utf8))
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
        let cleanup = {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        return (coordinator, projectID, source, cleanup)
    }

    private let capturedRaw = ClipCaptureRaw(captureTime: Date(), latitude: 41.19, longitude: 28.74)

    func testVisualCaptureIsForgottenWhenTheUploadFailsBeforeItStarts() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        UploadRetryProtocol.handler = { $0.finish(500, Data()) }
        let recordID = UUID()
        ClipCaptureStore.shared.set(capturedRaw, for: recordID)
        defer { ClipCaptureStore.shared.remove(recordID) }

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .visual, itemID: "item-1", recordID: recordID)

        XCTAssertFalse(accepted)
        XCTAssertNil(ClipCaptureStore.shared.capture(for: recordID), "coarse lat/lon + time must not linger for an upload that never started")
    }

    func testVisualCaptureIsForgottenWhenTheUploadIsCancelled() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let recordID = UUID()
        ClipCaptureStore.shared.set(capturedRaw, for: recordID)
        defer { ClipCaptureStore.shared.remove(recordID) }

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .visual, itemID: "item-1", recordID: recordID)
        XCTAssertTrue(accepted)
        XCTAssertNotNil(ClipCaptureStore.shared.capture(for: recordID), "kept while the upload is in flight, the attach still needs it")

        await coordinator.cancel(recordID: recordID)

        XCTAssertNil(ClipCaptureStore.shared.capture(for: recordID))
    }

    func testVisualCaptureIsForgottenAfterTheUploadCompletes() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: true)
        defer { cleanup() }
        let recordID = UUID()
        ClipCaptureStore.shared.set(capturedRaw, for: recordID)
        defer { ClipCaptureStore.shared.remove(recordID) }

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .visual, itemID: "item-1", recordID: recordID)
        XCTAssertTrue(accepted)
        // Background URLSession's completion callback can arrive several seconds
        // after enqueue on a busy CI simulator. Keep polling for the actual
        // attach result instead of treating a five-second scheduling delay as
        // a privacy-cleanup failure.
        for _ in 0..<400 where ClipCaptureStore.shared.capture(for: recordID) != nil { try await Task.sleep(for: .milliseconds(50)) }

        XCTAssertNil(ClipCaptureStore.shared.capture(for: recordID), "removed once the visual is registered with the server")
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    func testDismissingAFinalFailureForgetsItsCaptureButARetryableOneKeepsIt() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let finalID = UUID()
        ClipCaptureStore.shared.set(capturedRaw, for: finalID)
        defer { ClipCaptureStore.shared.remove(finalID) }
        coordinator.reportFailure(id: finalID, projectID: projectID, role: .visual, filename: "a.jpg", message: "Couldn't attach")
        // A failed upload that still has a record listed for Retry.
        coordinator.seedFailedUploadForTesting(projectID: projectID)
        let retryableID = try XCTUnwrap(coordinator.records.last?.id)
        ClipCaptureStore.shared.set(capturedRaw, for: retryableID)
        defer { ClipCaptureStore.shared.remove(retryableID) }

        coordinator.dismissFailure(id: finalID)
        coordinator.dismissFailure(id: retryableID)

        XCTAssertNil(ClipCaptureStore.shared.capture(for: finalID), "a final failure must not leave coarse location behind")
        XCTAssertNotNil(ClipCaptureStore.shared.capture(for: retryableID), "Retry keeps the date and place")
    }

    func testClearingFailuresForARoleForgetsTheirFinalCaptures() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let recordID = UUID()
        ClipCaptureStore.shared.set(capturedRaw, for: recordID)
        defer { ClipCaptureStore.shared.remove(recordID) }
        coordinator.reportFailure(id: recordID, projectID: projectID, role: .visual, filename: "a.jpg", message: "Couldn't attach")

        coordinator.clearFailures(projectID: projectID, role: .visual)

        XCTAssertNil(ClipCaptureStore.shared.capture(for: recordID))
    }

    // MARK: Busy server (429/503) on reserve

    private static let reservationJSON = Data(#"{"urls":[{"reservation_id":"res-1","upload_url":"https://uploads.test/put","gcs_path":"pool/photo.jpg","upload_headers":{}}]}"#.utf8)

    /// Sleeps are recorded, not taken; jitter is pinned to 0 so the delays are exact.
    private func instant(_ coordinator: BackgroundUploadCoordinator, sleeps: SleepLog) {
        coordinator.transientRetryPolicy.jitter = { 0 }
        coordinator.backoffSleep = { sleeps.durations.append($0) }
    }

    @MainActor private final class SleepLog { var durations: [Duration] = [] }

    private func enqueueVisual(_ coordinator: BackgroundUploadCoordinator, _ projectID: UUID, _ source: URL, recordID: UUID = UUID()) async -> Bool {
        await coordinator.enqueue(fileURL: source, projectID: projectID, source: .files, consentGiven: true, purpose: .cloudRenderSource, role: .visual, itemID: "item-1", recordID: recordID)
    }

    func testReserve429ThenSuccessAttachesWithoutAFailureAndHonorsRetryAfter() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let sleeps = SleepLog(); instant(coordinator, sleeps: sleeps)
        var reservations = 0
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { return }
            if transport.request.url?.path.hasSuffix("upload-urls") == true {
                reservations += 1
                if reservations == 1 { transport.finish(429, Data(), headers: ["Retry-After": "2"]) } else { transport.finish(200, Self.reservationJSON) }
                return
            }
            transport.finish(200, Data("{}".utf8))
        }

        let accepted = await enqueueVisual(coordinator, projectID, source)

        XCTAssertTrue(accepted)
        XCTAssertEqual(reservations, 2)
        XCTAssertEqual(sleeps.durations, [.seconds(2)], "Retry-After wins over the exponential schedule")
        XCTAssertTrue(coordinator.failures.isEmpty)
    }

    func testPersistentReserve429BecomesOneRetryableUploadFailureNotUnreadable() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let sleeps = SleepLog(); instant(coordinator, sleeps: sleeps)
        var reservations = 0
        UploadRetryProtocol.handler = { transport in
            if transport.request.url?.path.hasSuffix("upload-urls") == true { reservations += 1 }
            transport.finish(429, Data())
        }

        let accepted = await enqueueVisual(coordinator, projectID, source)

        XCTAssertFalse(accepted)
        XCTAssertEqual(reservations, 6)
        XCTAssertEqual(sleeps.durations, [.milliseconds(500), .seconds(1), .seconds(2), .seconds(4), .seconds(8)])
        XCTAssertEqual(coordinator.failures.count, 1)
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .uploadFailed)
        XCTAssertEqual(failure.message, CreationUploadError.busyMessage)
        XCTAssertFalse(failure.message.contains("read"))
        XCTAssertTrue(UploadFailureBanner.canRetry(coordinator.failures))
        XCTAssertEqual(UploadFailureBanner.message(for: coordinator.failures), "1 file couldn’t upload")
    }

    func testRetryAfterAFailedIntakeReRunsItWhenTheServerRecovers() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        instant(coordinator, sleeps: SleepLog())
        var busy = true
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { return }
            if transport.request.url?.path.hasSuffix("upload-urls") == true {
                if busy { transport.finish(503, Data()) } else { transport.finish(200, Self.reservationJSON) }
                return
            }
            transport.finish(200, Data("{}".utf8))
        }
        _ = await enqueueVisual(coordinator, projectID, source)
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .uploadFailed)

        busy = false
        await coordinator.retryUpload(recordID: failure.id)

        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.count, 1, "the re-run reserved and started the upload")
    }

    func testCancelDuringBackoffEndsTheWaitWithoutAFailure() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.transientRetryPolicy.jitter = { 0 }
        var waiting = false
        coordinator.backoffSleep = { duration in waiting = true; try await Task.sleep(for: .seconds(30)) }
        var reservations = 0
        UploadRetryProtocol.handler = { transport in
            if transport.request.url?.path.hasSuffix("upload-urls") == true { reservations += 1 }
            transport.finish(429, Data())
        }
        let task = Task { await self.enqueueVisual(coordinator, projectID, source) }
        for _ in 0..<200 where !waiting { try await Task.sleep(for: .milliseconds(25)) }
        XCTAssertTrue(waiting)

        task.cancel()
        let accepted = await task.value

        XCTAssertFalse(accepted)
        XCTAssertEqual(reservations, 1, "no second request after the cancel")
        XCTAssertTrue(coordinator.failures.isEmpty, "un-choosing is not a failure")
    }

    func testNonBusyReserveFailureStaysUnreadableAndIsNotRetried() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let sleeps = SleepLog(); instant(coordinator, sleeps: sleeps)
        UploadRetryProtocol.handler = { $0.finish(500, Data()) }

        _ = await enqueueVisual(coordinator, projectID, source)

        XCTAssertTrue(sleeps.durations.isEmpty)
        XCTAssertEqual(coordinator.failures.first?.cause, .unreadable)
    }

    func testPhotosLoadFailureStaysUnreadable() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        let request = BackgroundUploadCoordinator.PhotoSelectionRequest(assetIdentifier: "asset-x", projectID: projectID, role: .visual, purpose: .cloudRenderSource, itemID: "item-1", limit: nil, attachedMediaIDs: [])
        coordinator.select(request) { throw URLError(.cannotOpenFile) }
        for _ in 0..<200 where coordinator.failures.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .unreadable)
        XCTAssertTrue(failure.message.contains("couldn’t be read"))
        XCTAssertFalse(UploadFailureBanner.canRetry(coordinator.failures))
    }

    func testPhotosPickBusyFailureRetriesByReRunningTheSelection() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        instant(coordinator, sleeps: SleepLog())
        var busy = true
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { return }
            if transport.request.url?.path.hasSuffix("upload-urls") == true {
                if busy { transport.finish(429, Data()) } else { transport.finish(200, Self.reservationJSON) }
                return
            }
            transport.finish(200, Data("{}".utf8))
        }
        var loads = 0
        let request = BackgroundUploadCoordinator.PhotoSelectionRequest(assetIdentifier: "asset-y", projectID: projectID, role: .visual, purpose: .cloudRenderSource, itemID: "item-1", limit: nil, attachedMediaIDs: [])
        coordinator.select(request) {
            loads += 1
            let copy = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-photo.jpg")
            try FileManager.default.copyItem(at: source, to: copy)
            return copy
        }
        for _ in 0..<200 where coordinator.failures.isEmpty { try await Task.sleep(for: .milliseconds(25)) }
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .uploadFailed)
        XCTAssertEqual(failure.message, CreationUploadError.busyMessage)

        busy = false
        await coordinator.retryUpload(recordID: failure.id)
        for _ in 0..<200 where coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        XCTAssertEqual(loads, 2)
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.count, 1)
    }

    // MARK: KRI-1840 a full iPhone names the space and offers Retry

    /// What the system throws when a write finds no room: Cocoa's code, wrapping the POSIX one.
    private static let diskFull = NSError(domain: NSCocoaErrorDomain, code: NSFileWriteOutOfSpaceError,
                                          userInfo: [NSUnderlyingErrorKey: NSError(domain: NSPOSIXErrorDomain, code: Int(ENOSPC))])
    /// A failure that says nothing about its reason, as the picker's hand-over can produce.
    private static let unexplained = NSError(domain: "CoreTransferable.TransferableError", code: 0)
    private static let plenty: Int64 = 50_000_000_000
    private static let nearlyFull: Int64 = 200_000_000

    private func photoRequest(_ asset: String, _ projectID: UUID) -> BackgroundUploadCoordinator.PhotoSelectionRequest {
        .init(assetIdentifier: asset, projectID: projectID, role: .visual, purpose: .cloudRenderSource, itemID: "item-1", limit: nil, attachedMediaIDs: [])
    }

    private func exportCopy(of source: URL) throws -> URL {
        let copy = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-photo.jpg")
        try FileManager.default.copyItem(at: source, to: copy)
        return copy
    }

    func testEveryOutOfSpaceDomainIsRecognised() {
        let errors: [Error] = [
            CocoaError(.fileWriteOutOfSpace), POSIXError(.ENOSPC), POSIXError(.EDQUOT),
            NSError(domain: PHPhotosErrorDomain, code: PHPhotosError.notEnoughSpace.rawValue),
            NSError(domain: AVFoundationErrorDomain, code: AVError.diskFull.rawValue),
            MediaEngineError.insufficientStorage,
        ]
        for error in errors { XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(error), "\(error)") }
    }

    func testOutOfSpaceIsFoundInsideWrappedErrors() {
        let inner = NSError(domain: NSPOSIXErrorDomain, code: Int(ENOSPC))
        let middle = NSError(domain: AVFoundationErrorDomain, code: AVError.unknown.rawValue, userInfo: [NSUnderlyingErrorKey: inner])
        let outer = NSError(domain: "CoreTransferable.TransferableError", code: 0, userInfo: [NSUnderlyingErrorKey: middle])
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(outer))
        let several = NSError(domain: NSCocoaErrorDomain, code: NSFileWriteUnknownError, userInfo: [
            NSMultipleUnderlyingErrorsKey: [NSError(domain: NSCocoaErrorDomain, code: NSFileReadNoSuchFileError), inner],
        ])
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(several))
    }

    func testOtherFailuresAreNeverCalledOutOfSpace() {
        let known: [Error] = [
            CreationUploadError.tooLarge, CreationUploadError.unsupportedType, CreationUploadError.tooLong(limitSeconds: 60, role: .clip),
            URLError(.notConnectedToInternet), APIError.requestFailed(status: 500), APIError.offline,
            LibraryAssetExportError.assetNotFound, LibraryAssetExportError.timedOut, CancellationError(),
            MediaEngineError.unsupportedCapability, MediaEngineError.waveformFailed,
        ]
        for error in known {
            XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(error), "\(error)")
            XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(error, freeBytes: 0), "\(error) keeps its own reason on a full phone")
        }
        XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(Self.unexplained))
        XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(Self.unexplained, freeBytes: Self.plenty))
        XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(nil, freeBytes: Self.plenty))
        XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(Self.unexplained, freeBytes: nil), "free space that can't be read proves nothing")
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(Self.unexplained, freeBytes: Self.nearlyFull))
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(nil, freeBytes: Self.nearlyFull))
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(LibraryAssetExportError.writeFailed, freeBytes: Self.nearlyFull))
        XCTAssertTrue(UploadIntakeFailure.isOutOfSpace(MediaEngineError.exportFailed, freeBytes: Self.nearlyFull))
        XCTAssertFalse(UploadIntakeFailure.isOutOfSpace(MediaEngineError.exportFailed, freeBytes: Self.plenty))
    }

    func testOutOfSpaceInEnqueueNamesTheSpaceAndRetryAddsTheFile() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        var full = true
        coordinator.linkIntoRecovery = { url in
            if full { throw Self.diskFull }
            return try BackgroundUploadCoordinator.linkIntoRecoveryDirectory(url)
        }

        let accepted = await enqueueVisual(coordinator, projectID, source)

        XCTAssertFalse(accepted)
        XCTAssertEqual(coordinator.failures.count, 1)
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .outOfSpace)
        XCTAssertEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertFalse(failure.message.contains("read"))
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(UploadFailureBanner.canRetry(coordinator.failures))
        XCTAssertEqual(UploadFailureBanner.message(for: coordinator.failures), "This iPhone is low on storage")
        XCTAssertEqual(UploadFailureBanner.detail(for: coordinator.failures), "Free up space, then try again.")

        full = false   // the creator freed space
        await coordinator.retryUpload(recordID: failure.id)

        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.count, 1, "Retry added the same file without picking it again")
    }

    func testRetryWhileStillFullKeepsOneLine() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        coordinator.linkIntoRecovery = { _ in throw Self.diskFull }
        _ = await enqueueVisual(coordinator, projectID, source)
        let first = try XCTUnwrap(coordinator.failures.first)

        await coordinator.retryUpload(recordID: first.id)
        await coordinator.retryUpload(recordID: first.id)

        XCTAssertEqual(coordinator.failures.count, 1)
        XCTAssertEqual(coordinator.failures.first?.cause, .outOfSpace)
        XCTAssertTrue(UploadFailureBanner.canRetry(coordinator.failures), "still retryable once space is freed")
        XCTAssertTrue(coordinator.inFlight.isEmpty, "a failed retry holds no slot against the limit")
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    func testRetryAfterOutOfSpaceOnAPhotosPickFetchesItAgain() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        var loads = 0
        coordinator.select(photoRequest("asset-full", projectID)) {
            loads += 1
            if loads == 1 { throw Self.diskFull }
            return try self.exportCopy(of: source)
        }
        for _ in 0..<200 where coordinator.failures.isEmpty { try await Task.sleep(for: .milliseconds(25)) }
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .outOfSpace)
        XCTAssertEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertTrue(UploadFailureBanner.canRetry(coordinator.failures))

        await coordinator.retryUpload(recordID: failure.id)
        for _ in 0..<200 where coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        XCTAssertEqual(loads, 2, "the export is gone, so Retry asks Photos for the file again")
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.count, 1)
    }

    func testAPhotosPickThatRunsOutOfSpaceWhileBeingPreparedRetriesByFetchingItAgain() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        var full = true
        coordinator.linkIntoRecovery = { url in
            if full { throw Self.diskFull }
            return try BackgroundUploadCoordinator.linkIntoRecoveryDirectory(url)
        }
        var loads = 0
        coordinator.select(photoRequest("asset-prep", projectID)) { loads += 1; return try self.exportCopy(of: source) }
        for _ in 0..<200 where coordinator.failures.isEmpty { try await Task.sleep(for: .milliseconds(25)) }
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .outOfSpace)

        full = false
        await coordinator.retryUpload(recordID: failure.id)
        for _ in 0..<200 where coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(25)) }

        XCTAssertEqual(loads, 2)
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.count, 1)
    }

    func testUnexplainedHandOverFailureOnANearlyFullPhoneNamesTheSpace() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.nearlyFull }
        await coordinator.select(photoRequest("asset-quiet", projectID)) { throw Self.unexplained }?.value

        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .outOfSpace)
        XCTAssertEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertTrue(UploadFailureBanner.canRetry(coordinator.failures))
    }

    func testUnexplainedFailureWithPlentyOfSpaceStaysUnreadable() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        await coordinator.select(photoRequest("asset-bad", projectID)) { throw Self.unexplained }?.value

        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .unreadable)
        XCTAssertEqual(failure.message, UploadIntakeFailure.unreadableMessage)
        XCTAssertFalse(UploadFailureBanner.canRetry(coordinator.failures))
        XCTAssertEqual(UploadFailureBanner.message(for: coordinator.failures), "1 file couldn’t be read and won’t be sent")
    }

    func testAKnownReasonIsNeverReplacedByTheLowSpaceLine() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { 0 }
        UploadRetryProtocol.handler = { $0.finish(500, Data()) }

        _ = await enqueueVisual(coordinator, projectID, source)
        await coordinator.select(photoRequest("asset-gone", projectID)) { throw LibraryAssetExportError.assetNotFound }?.value

        XCTAssertEqual(coordinator.failures.count, 2)
        for failure in coordinator.failures {
            XCTAssertEqual(failure.cause, .unreadable)
            XCTAssertNotEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        }
        XCTAssertFalse(UploadFailureBanner.canRetry(coordinator.failures))
    }

    func testCancellingDuringAnOutOfSpaceFailureShowsNothing() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { 0 }
        // Un-chosen while Photos was handing the file over.
        await coordinator.select(photoRequest("asset-unticked", projectID)) { throw CancellationError() }?.value
        // Un-chosen in the moment the disk filled up.
        coordinator.linkIntoRecovery = { _ in
            withUnsafeCurrentTask { $0?.cancel() }
            throw Self.diskFull
        }
        let accepted = await Task { await self.enqueueVisual(coordinator, projectID, source) }.value

        XCTAssertFalse(accepted)
        XCTAssertTrue(coordinator.failures.isEmpty, "un-choosing is not a failure")
    }

    func testRetryAfterOutOfSpaceOnAPickWithNoIdentifierLoadsItAgain() async throws {
        let (coordinator, projectID, source, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        coordinator.freeStorageBytes = { Self.plenty }
        let id = UUID()
        var loads = 0
        coordinator.markInFlight(id, projectID: projectID, role: .visual)

        await coordinator.enqueuePicked(recordID: id, projectID: projectID, role: .visual, purpose: .cloudRenderSource, itemID: "item-1", limit: nil) {
            loads += 1
            if loads == 1 { throw Self.diskFull }
            return try self.exportCopy(of: source)
        }

        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.id, id)
        XCTAssertEqual(failure.cause, .outOfSpace)
        XCTAssertEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertTrue(coordinator.inFlight.isEmpty)

        await coordinator.retryUpload(recordID: id)

        XCTAssertEqual(loads, 2)
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.map(\.id), [id])
    }

    func testAPickThatHandsOverNothingIsUnreadableUnlessThePhoneIsNearlyFull() async throws {
        let (coordinator, projectID, _, cleanup) = try visualCoordinator(attach: false)
        defer { cleanup() }
        func pick() async -> UploadFailure? {
            let id = UUID()
            coordinator.markInFlight(id, projectID: projectID, role: .visual)
            await coordinator.enqueuePicked(recordID: id, projectID: projectID, role: .visual, purpose: .cloudRenderSource, itemID: "item-1", limit: nil) { nil }
            return coordinator.failures.first { $0.id == id }
        }

        coordinator.freeStorageBytes = { Self.plenty }
        let unreadable = await pick()
        coordinator.freeStorageBytes = { Self.nearlyFull }
        let full = await pick()

        XCTAssertEqual(unreadable?.cause, .unreadable)
        XCTAssertEqual(unreadable?.message, UploadIntakeFailure.unreadableMessage)
        XCTAssertEqual(full?.cause, .outOfSpace)
        XCTAssertEqual(full?.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertTrue(coordinator.inFlight.isEmpty)
    }

    /// A Photos export is renamed into staging, and staging is removed when the attempt fails. With no way to fetch the
    /// file again there is nothing for Retry to run, so none is offered: the line still names the space.
    func testOutOfSpaceAfterTheFileWasTakenLeavesNothingBehindAndOffersNoDeadRetry() async throws {
        let key = "kria.test.full.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "full-\(UUID().uuidString).mp4")
        try Data("bytes that find no room".utf8).write(to: source)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        UploadRetryProtocol.handler = { $0.finish(200, Data("{}".utf8)) }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
        coordinator.freeStorageBytes = { Self.plenty }
        coordinator.linkIntoRecovery = { _ in throw Self.diskFull }
        let recovery = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "KriaUploads")

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .clip)

        XCTAssertFalse(accepted)
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.message, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertEqual(failure.cause, .unreadable, "nothing can re-run this intake, so it is not offered as retryable")
        XCTAssertFalse(UploadFailureBanner.canRetry(coordinator.failures))
        XCTAssertEqual(UploadFailureBanner.message(for: coordinator.failures), "1 file won’t be sent")
        XCTAssertEqual(UploadFailureBanner.detail(for: coordinator.failures), UploadIntakeFailure.outOfSpaceMessage)
        let left = ((try? FileManager.default.contentsOfDirectory(atPath: recovery.path)) ?? []).filter { $0.hasSuffix(source.lastPathComponent) }
        XCTAssertEqual(left, [], "the failed attempt must not make a full phone fuller")
        let originals = (try? FileManager.default.contentsOfDirectory(atPath: projectDirectory.originals.path)) ?? []
        XCTAssertEqual(originals, [])
        let stillStaged = UserDefaults.standard.data(forKey: "\(key).preparing").flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertTrue(stillStaged.isEmpty)
    }

    func testRerecordOutOfSpaceKeepsTheTakeAndCanRetry() async throws {
        let key = "kria.test.full.rerecord.\(UUID().uuidString)"
        let projectID = UUID()
        // A recorded take lives in the app's own storage and is linked, not moved, so it is still there to retry.
        let takes = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "KriaTestTakes-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: takes, withIntermediateDirectories: true)
        let take = takes.appending(path: "Take.mp4")
        try Data("a new take".utf8).write(to: take)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: takes)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        UploadRetryProtocol.handler = { transport in
            guard transport.request.httpMethod != "PUT" else { return }   // held open: the upload stays in flight
            transport.finish(200, Data(#"[{"media_id":"clip-new","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
        }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
        coordinator.freeStorageBytes = { Self.plenty }
        var full = true
        coordinator.linkIntoRecovery = { url in
            if full { throw Self.diskFull }
            return try BackgroundUploadCoordinator.linkIntoRecoveryDirectory(url)
        }
        let id = UUID()

        _ = await coordinator.enqueue(fileURL: take, projectID: projectID, source: .files, consentGiven: true, purpose: .cloudRenderSource, role: .clip, recordID: id, replacesMediaID: "media-old")

        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .outOfSpace)
        XCTAssertEqual(failure.message, "\(UploadIntakeFailure.outOfSpaceMessage) \(RerecordFailure.unchanged)")
        XCTAssertEqual(failure.replacesMediaID, "media-old")
        XCTAssertTrue(FileManager.default.fileExists(atPath: take.path), "the recording itself is kept")

        full = false
        await coordinator.retryUpload(recordID: id)

        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(coordinator.records.first?.replacesMediaID, "media-old", "the retry is still a swap of the same take")
        await coordinator.cancel(recordID: id)
    }

    func testTransientPolicySchedule() {
        var policy = TransientRetryPolicy()
        policy.jitter = { 0 }
        let busy = APIError.requestFailed(status: 429, detail: RequestFailureDetail(nil, retryAfter: 7))
        XCTAssertEqual(policy.delay(afterAttempt: 1, error: busy, waited: 0), 7)
        let longAdvice = APIError.requestFailed(status: 503, detail: RequestFailureDetail(nil, retryAfter: 600))
        XCTAssertEqual(policy.delay(afterAttempt: 1, error: longAdvice, waited: 0), 30, "a huge Retry-After is capped")
        XCTAssertNil(policy.delay(afterAttempt: 1, error: longAdvice, waited: 45), "would exceed the 60s budget")
        XCTAssertNil(policy.delay(afterAttempt: 6, error: busy, waited: 0), "six tries total")
        XCTAssertNil(policy.delay(afterAttempt: 1, error: APIError.requestFailed(status: 500), waited: 0))
        XCTAssertNil(policy.delay(afterAttempt: 1, error: APIError.offline, waited: 0))
    }

    func testProxyCannotEnterCloudSourceReservationContract() throws {
        XCTAssertThrowsError(try BackgroundUploadCoordinator.validateProjectUploadPurpose(.analysisProxy))
        XCTAssertNoThrow(try BackgroundUploadCoordinator.validateProjectUploadPurpose(.cloudRenderSource))
    }

    /// KRI-114 P0-4: an entry from a previous launch (a random, necessarily-
    /// stale `launchToken`) whose staged file still exists must be RESUMED —
    /// `prepare()` runs again — rather than silently discarded. The reservation
    /// stub fails with a transient (500) error, so this also proves the review
    /// follow-up: a transient failure must KEEP the staged file (`.retryLater`,
    /// fresh `launchToken`, no deletion) rather than treat it like a definitive
    /// rejection. What it also proves is that `prepare()` ran at all (the
    /// import side effect under the project's `originals/` directory), which
    /// the pre-fix behavior (unconditional delete, no resume) could never do.
    func testTransientResumeFailureKeepsStagedFileAndSchedulesRetry() async throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let projectID = UUID()
        let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: staged)
        // Backdated well past `resumeBackoffInterval` (60s): a heartbeat this
        // stale is what a genuine crash/relaunch looks like; a fresh one is
        // exercised separately below (`testRecentHeartbeatIsNotResumedYet`).
        let entry = PreparingUpload(id: UUID(), projectID: projectID, localFilePath: staged.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil, lastHeartbeatAt: Date().addingTimeInterval(-120), launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: staged)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        var reservationRequests = 0
        UploadRetryProtocol.handler = { transport in reservationRequests += 1; transport.finish(500, Data()) }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)

        let tasks = coordinator.recoverInterruptedPreparations()
        XCTAssertEqual(tasks.count, 1)
        for task in tasks { await task.value }

        XCTAssertEqual(coordinator.lastError, "Kria couldn't resume an interrupted upload. It will retry when you're back online.")
        XCTAssertTrue(FileManager.default.fileExists(atPath: staged.path), "a TRANSIENT resume failure must never destroy the staged original")
        let remaining = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertEqual(remaining.count, 1, "the entry must survive a transient failure for a later launch/openWorkspace to retry")
        XCTAssertEqual(remaining.first?.state, .retryLater)
        XCTAssertNotEqual(remaining.first?.launchToken, entry.launchToken, "launchToken must be rerolled so a later recovery pass sees this as orphaned again")
        XCTAssertTrue(coordinator.records.isEmpty, "reserve failed, so this never became a real upload task")
        // The reservation is only attempted after `prepare()` succeeds, so this proves the import step
        // actually ran against the staged file (which the pre-fix unconditional delete could never do).
        XCTAssertEqual(reservationRequests, 1, "prepare() must have run, and the failure must have come from the reservation")
        // The failed attempt's import is discarded: the retry re-imports from the staged file under a
        // fresh asset id, so leaving this one would strand a full-size copy that nothing references.
        let importedFiles = (try? FileManager.default.contentsOfDirectory(at: projectDirectory.originals, includingPropertiesForKeys: nil)) ?? []
        XCTAssertTrue(importedFiles.isEmpty, "a failed attempt must not leave its imported original behind")
    }

    /// KRI-114 P0-4 review follow-up: a DEFINITIVE rejection (here, a 409 the
    /// server didn't tag with a recognized `detail`, which `KriaAPI` surfaces as
    /// `APIError.conflict` -- not the ambiguous, retryable `.requestFailed`)
    /// must still drop the entry and its staged file with the original
    /// "choose the file again" messaging; retrying would fail identically.
    func testDefinitiveResumeFailureStillDropsEntryAndFile() async throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let projectID = UUID()
        let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: staged)
        let entry = PreparingUpload(id: UUID(), projectID: projectID, localFilePath: staged.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil, lastHeartbeatAt: Date().addingTimeInterval(-120), launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: staged)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        UploadRetryProtocol.handler = { transport in transport.finish(409, Data("{}".utf8)) }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)

        let tasks = coordinator.recoverInterruptedPreparations()
        XCTAssertEqual(tasks.count, 1)
        for task in tasks { await task.value }

        XCTAssertEqual(coordinator.lastError, "The original upload could not be resumed. Choose the file again.")
        XCTAssertFalse(FileManager.default.fileExists(atPath: staged.path), "a definitive resume failure must clean up its staged copy")
        let remaining = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertTrue(remaining.isEmpty)
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    /// KRI-114 P0-4 review follow-up: `recoverInterruptedPreparations()` runs on
    /// every `openWorkspace()`, so an orphaned entry with a recent heartbeat
    /// (< 60s old -- e.g. a previous resume attempt just failed transiently)
    /// must not be re-resumed immediately; that would re-run the transcode on
    /// every workspace open while offline.
    func testRecentHeartbeatIsNotResumedYet() throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: staged)
        let entry = PreparingUpload(id: UUID(), projectID: UUID(), localFilePath: staged.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil, state: .retryLater, lastHeartbeatAt: Date(), launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        defer {
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: staged)
        }
        let configuration = URLSessionConfiguration.ephemeral
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)

        let tasks = coordinator.recoverInterruptedPreparations()

        XCTAssertTrue(tasks.isEmpty, "a heartbeat this fresh must not trigger another resume attempt yet")
        XCTAssertNil(coordinator.lastError)
        XCTAssertTrue(FileManager.default.fileExists(atPath: staged.path))
        let remaining = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertEqual(remaining.count, 1, "the entry must survive untouched until the backoff elapses")
        XCTAssertEqual(remaining.first?.state, .retryLater, "left completely untouched, including its state")
    }

    func testRecentInterruptedPhotoPreparationsResumeOnFirstOpen() async throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let projectID = UUID()
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: folder)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }

        let states: [PreparationState] = [.preparing, .expired, .interrupted, .retryLater]
        var entries: [PreparingUpload] = []
        for (index, state) in states.enumerated() {
            let staged = folder.appending(path: "clip-\(index).mov")
            try await writeTestVideo(staged)
            entries.append(PreparingUpload(id: UUID(), projectID: projectID, localFilePath: staged.path,
                filename: staged.lastPathComponent, source: .photos, purpose: .analysisProxy,
                role: .clip, itemID: nil, state: state, launchToken: UUID()))
        }
        UserDefaults.standard.set(try JSONEncoder().encode(entries), forKey: "\(key).preparing")
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
        UploadRetryProtocol.handler = { transport in
            guard transport.request.httpMethod != "PUT" else { return }
            let mediaID = "analysis-proxy-\(UUID().uuidString).mp4"
            transport.finish(200, Data(#"[{"media_id":"\#(mediaID)","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
        }

        let tasks = coordinator.recoverInterruptedPreparations()
        XCTAssertEqual(coordinator.reservedCount(projectID: projectID, role: .clip), 3)
        XCTAssertTrue(coordinator.recoverInterruptedPreparations().isEmpty, "opening again must not start duplicates")
        for task in tasks { await task.value }

        let expected = Set(entries.prefix(3).map(\.id))
        XCTAssertEqual(Set(coordinator.records.map(\.id)), expected, "freshly interrupted clips must immediately reach the transfer queue")
        XCTAssertEqual(coordinator.records.count, expected.count)
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertTrue(FileManager.default.fileExists(atPath: entries[3].localFilePath), "explicit transient-failure backoff still applies")
        for record in coordinator.records { await coordinator.cancel(recordID: record.id) }
    }

    /// KRI-114 P0-4: when the staged file is already gone, there's genuinely
    /// nothing to resume from — this is the only case that still falls back to
    /// the old "choose the file again" messaging, and the orphaned entry is
    /// removed rather than retried forever.
    func testMissingStagedFileFallsBackToChooseFileAgain() throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let missing = FileManager.default.temporaryDirectory.appending(path: "missing-\(UUID().uuidString).mp4")
        let entry = PreparingUpload(id: UUID(), projectID: UUID(), localFilePath: missing.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil, launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        defer { UserDefaults.standard.removeObject(forKey: "\(key).preparing") }
        let configuration = URLSessionConfiguration.ephemeral
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)

        let tasks = coordinator.recoverInterruptedPreparations()

        XCTAssertTrue(tasks.isEmpty, "nothing to resume from -- no prepare() should be attempted")
        XCTAssertEqual(coordinator.lastError, "An upload was interrupted before it could start. Choose the file again.")
        let remaining = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertTrue(remaining.isEmpty)
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    /// KRI-114 P0-4 (a): recovery must never reap an entry whose `prepare()` is
    /// genuinely still running in this very process (e.g. `openWorkspace()` is
    /// re-entered while a just-picked file is mid-transcode) just because its
    /// on-disk `launchToken` happens to look stale.
    func testInFlightPreparationInSameProcessIsNotReaped() throws {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let staged = FileManager.default.temporaryDirectory.appending(path: "inflight-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: staged)
        let id = UUID()
        let entry = PreparingUpload(id: id, projectID: UUID(), localFilePath: staged.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil, launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        defer {
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: staged)
        }
        let configuration = URLSessionConfiguration.ephemeral
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)
        coordinator.test_markPreparationActive(id)
        defer { coordinator.test_clearPreparationActive(id) }

        let tasks = coordinator.recoverInterruptedPreparations()

        XCTAssertTrue(tasks.isEmpty, "an in-flight preparation must never be resumed a second time")
        XCTAssertNil(coordinator.lastError)
        XCTAssertTrue(FileManager.default.fileExists(atPath: staged.path))
        let remaining = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? []
        XCTAssertEqual(remaining.count, 1, "the untouched entry must still be there for the still-running prepare() to eventually clear")
    }

    func testNoInterruptedPreparationIsANoOp() {
        let key = "kria.test.preparing.\(UUID().uuidString)"
        let configuration = URLSessionConfiguration.ephemeral
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)
        XCTAssertTrue(coordinator.recoverInterruptedPreparations().isEmpty)
        XCTAssertNil(coordinator.lastError)
    }

    /// KRI-114 P0-4: the `beginBackgroundTask`/`endBackgroundTask` assertion
    /// around `enqueue()`'s prepare()+reserve() window must balance on both the
    /// success exit and the thrown-error exit.
    func testBackgroundActivityAssertionBalancedOnSuccessAndError() async throws {
        try await assertBackgroundActivityBalanced(reservationStatus: 200, expectSuccess: true)
        try await assertBackgroundActivityBalanced(reservationStatus: 500, expectSuccess: false)
    }

    private func assertBackgroundActivityBalanced(reservationStatus: Int, expectSuccess: Bool) async throws {
        let key = "kria.test.enqueue.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "source-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: source)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { transport.finish(200, Data()); return }
            let body = reservationStatus == 200
                ? Data(#"[{"media_id":"clip-1","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8)
                : Data()
            transport.finish(reservationStatus, body)
        }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let activity = RecordingBackgroundActivityAssertion()
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: activity)

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .files, consentGiven: true, purpose: .cloudRenderSource, role: .clip)

        XCTAssertEqual(accepted, expectSuccess)
        XCTAssertEqual(activity.beginCount, 1)
        XCTAssertEqual(activity.endCount, 1, "the assertion must end even when enqueue() throws")
    }

    /// KRI-125: a cloud clip used to be written to disk four times (Photos export, staging,
    /// `originals/`, upload file). Through a real `enqueue`, the bytes must now exist once —
    /// the same inode from the Photos export all the way to the file the URLSession reads —
    /// with exactly two names left (the project original and the upload file) and no staged
    /// leftover.
    func testEnqueueWritesACloudClipToDiskOnce() async throws {
        let key = "kria.test.enqueue.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "source-\(UUID().uuidString).mp4")
        try Data("one copy of these bytes".utf8).write(to: source)
        let exportIdentity = try XCTUnwrap(fileIdentity(source))
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        UploadRetryProtocol.handler = { transport in
            // Hold the PUT open so the upload stays in flight while the disk is inspected;
            // letting it finish would run the attach step against this stub.
            guard transport.request.httpMethod != "PUT" else { return }
            transport.finish(200, Data(#"[{"media_id":"clip-1","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
        }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())

        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .clip)

        XCTAssertTrue(accepted)
        let record = try XCTUnwrap(coordinator.records.first)
        let uploadFile = URL(fileURLWithPath: record.localFilePath)
        // Reproduce the instant when the background scrub writer has created its cache
        // beside the original, before it discovers that the fixture isn't a playable video.
        let cache = projectDirectory.originals.appendingPathComponent(TimelineScrubCopies.folderName, isDirectory: true)
        try FileManager.default.createDirectory(at: cache, withIntermediateDirectories: true)
        let originals = try FileManager.default.contentsOfDirectory(at: projectDirectory.originals, includingPropertiesForKeys: nil)
            .filter { !($0.hasDirectoryPath && $0.lastPathComponent == TimelineScrubCopies.folderName) }
        XCTAssertEqual(originals.count, 1, "Unexpected original entries: \(originals.map(\.lastPathComponent))")
        let original = try XCTUnwrap(originals.first)

        XCTAssertEqual(fileIdentity(original), exportIdentity, "project original must be the exported bytes, not a copy")
        XCTAssertEqual(fileIdentity(uploadFile), exportIdentity, "upload file must be the exported bytes, not a copy")
        let names = try XCTUnwrap((try FileManager.default.attributesOfItem(atPath: uploadFile.path))[.referenceCount] as? NSNumber).intValue
        XCTAssertEqual(names, 2, "original + upload file only; the staged name must be gone")
        XCTAssertFalse(FileManager.default.fileExists(atPath: source.path), "the Photos export was renamed into staging")
        let stillStaged = (UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) } ?? [])
        XCTAssertTrue(stillStaged.isEmpty)

        await coordinator.cancel(recordID: record.id)
    }

    /// Use take on a recorded take that sits in Application Support. Run through a real `enqueue`: the proxy upload
    /// reserved with the take's own digest, the digest and the transcode done during review rather than again after
    /// the tap, and the take itself still there for Retake and recovery.
    func testUseTakeReusesTheHashAndProxyMadeDuringReview() async throws {
        PerfCounters.shared.reset()
        let withReview = try await enqueueTake(prewarmFirst: true)
        XCTAssertEqual(PerfCounters.shared.snapshot()["talk.use.prewarmProxyUsed"], 1, "the proxy built during review is the one uploaded, not a second transcode")
        let without = try await enqueueTake(prewarmFirst: false)
        XCTAssertEqual(PerfCounters.shared.snapshot()["talk.use.prewarmProxyUsed"], 1, "no prewarm, no reuse: the intake transcoded for itself")
        defer { for run in [withReview, without] { try? FileManager.default.removeItem(at: run.take.deletingLastPathComponent()) } }

        XCTAssertEqual(without.hashed, 1, "without a prewarm the intake hashes the take itself")
        XCTAssertEqual(withReview.hashed, 0, "with one it hashes nothing: the digest from review is reused")
        for run in [withReview, without] {
            XCTAssertEqual(run.contractDigest, try SHA256Fingerprinter().fingerprint(file: run.take).hex, "the server is told the digest of the take's bytes")
            XCTAssertEqual(try FileManager.default.contentsOfDirectory(at: run.project.proxies, includingPropertiesForKeys: nil).count, 1)
            XCTAssertTrue(FileManager.default.fileExists(atPath: run.take.path), "the take is never consumed by its own upload")
        }
    }

    /// Returns how many files `enqueue` hashed, the digest in the reservation's contract, the take and the project folder.
    private func enqueueTake(prewarmFirst: Bool) async throws -> (hashed: Int, contractDigest: String?, take: URL, project: ProjectDirectory) {
        let key = "kria.test.enqueue.\(UUID().uuidString)"
        let projectID = UUID()
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appending(path: "KriaTestTakes/\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        let take = support.appending(path: "take.mov")
        try await writeTestVideo(take)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        addTeardownBlock {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        var contractDigest: String?
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { return }
            let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(transport.request))) as? [String: Any]
            let file = (body?["files"] as? [[String: Any]])?.first
            let proxy = (file?["upload_contract"] as? [String: Any])?["proxy"] as? [String: Any]
            contractDigest = (proxy?["original"] as? [String: Any])?["sha256"] as? String
            transport.finish(200, Data(#"[{"media_id":"analysis-proxy-1","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())

        if prewarmFirst {
            let finished = expectation(description: "proxy built during review")
            EngineSignpost.observer = { name, _, detail in if name == "talk.prewarm.proxy", detail == "ready" { finished.fulfill() } }
            SourcePrewarmer.shared.start(key: UUID(), source: take)
            await fulfillment(of: [finished], timeout: 60)
            EngineSignpost.observer = nil
            // The hash task is independent of the proxy: let it land before the tap.
            try await Task.sleep(for: .milliseconds(300))
        }
        let hashed = HashCount()
        SHA256Fingerprinter.observer = { _ in hashed.bump() }
        defer { SHA256Fingerprinter.observer = nil }

        let accepted = await coordinator.enqueue(fileURL: take, projectID: projectID, source: .files, consentGiven: true,
                                                 purpose: .analysisProxy, role: .clip, itemID: "item-1")
        XCTAssertTrue(accepted)
        if let record = coordinator.records.first { await coordinator.cancel(recordID: record.id) }
        return (hashed.count, contractDigest, take, projectDirectory)
    }

    private final class HashCount: @unchecked Sendable {
        private let lock = NSLock(); private var value = 0
        func bump() { lock.withLock { value += 1 } }
        var count: Int { lock.withLock { value } }
    }

    private func writeTestVideo(_ url: URL) async throws {
        let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 64, AVVideoHeightKey: 64])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB, kCVPixelBufferWidthKey as String: 64, kCVPixelBufferHeightKey as String: 64])
        writer.add(input); XCTAssertTrue(writer.startWriting()); writer.startSession(atSourceTime: .zero)
        for index in 0..<50 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixel = try XCTUnwrap(buffer); CVPixelBufferLockBaseAddress(pixel, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixel), width: 64, height: 64, bitsPerComponent: 8,
                bytesPerRow: CVPixelBufferGetBytesPerRow(pixel), space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor(UIColor(hue: CGFloat(index) / 50, saturation: 1, brightness: 1, alpha: 1).cgColor); context.fill(CGRect(x: 0, y: 0, width: 64, height: 64))
            CVPixelBufferUnlockBaseAddress(pixel, [])
            XCTAssertTrue(adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(index), timescale: 25)))
        }
        input.markAsFinished(); await writer.finishWriting(); XCTAssertEqual(writer.status, .completed)
    }

    /// KRI-114 P0-4: a background-task expiration must mark the entry `.expired`
    /// and leave the staged file alone -- never delete it -- so the next launch
    /// resumes it instead of finding nothing.
    func testExpirationMarksEntryExpiredWithoutDeletingStagedFile() async throws {
        let key = "kria.test.enqueue.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "source-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: source)
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        defer {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        }
        let configuration = UploadRetryProtocol.configuration()
        let started = expectation(description: "Reservation in flight")
        var held: UploadRetryProtocol?
        var requests = 0
        UploadRetryProtocol.handler = { transport in
            requests += 1
            // Hold only the first: an unexpected second request fails the count below, not the process.
            guard held == nil else { return }
            held = transport
            started.fulfill()
        }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let activity = RecordingBackgroundActivityAssertion()
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: activity)

        let enqueueTask = Task { await coordinator.enqueue(fileURL: source, projectID: projectID, source: .files, consentGiven: true, purpose: .cloudRenderSource, role: .clip) }
        await fulfillment(of: [started], timeout: 3)

        XCTAssertEqual(activity.beginCount, 1)
        XCTAssertEqual(held?.request.httpMethod, "POST", "the request in flight is the reservation, not an upload")
        activity.triggerExpiration()

        let staged = UserDefaults.standard.data(forKey: "\(key).preparing")
            .flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) }?.first
        let unwrappedStaged = try XCTUnwrap(staged)
        XCTAssertEqual(unwrappedStaged.state, .expired)
        XCTAssertTrue(FileManager.default.fileExists(atPath: unwrappedStaged.localFilePath), "expiration must never delete the staged copy")
        XCTAssertEqual(activity.endCount, 1, "iOS requires ending the assertion on expiration, not once the pending reservation returns")

        try XCTUnwrap(held).finish(500, Data())
        _ = await enqueueTask.value
        XCTAssertEqual(activity.endCount, 1)
        XCTAssertEqual(requests, 1, "expiring the preparation must not start another request")
    }

    func testConcurrentRetryReservesOnlyOneReplacement() async throws {
        let fixture = try makeCoordinator()
        defer { fixture.cleanup() }
        let started = expectation(description: "Reservation suspended")
        var held: UploadRetryProtocol?
        var reservations = 0
        UploadRetryProtocol.handler = { transport in
            reservations += 1
            guard held == nil else { return }   // a second reservation fails the count below
            held = transport
            started.fulfill()
        }
        let first = Task { await fixture.coordinator.retryUpload(recordID: fixture.record.id) }
        await fulfillment(of: [started], timeout: 3)
        await fixture.coordinator.retryUpload(recordID: fixture.record.id)
        XCTAssertEqual(reservations, 1)
        try XCTUnwrap(held).finish(500, Data())
        await first.value
        XCTAssertEqual(fixture.coordinator.records.count, 1)
        XCTAssertNotNil(fixture.coordinator.lastError)
        UploadRetryProtocol.handler = { transport in
            reservations += 1
            transport.finish(500, Data())
        }
        await fixture.coordinator.retryUpload(recordID: fixture.record.id)
        XCTAssertEqual(reservations, 2) // A failed attempt releases the retry guard.
    }

    func testCancellationWhileReservationIsPendingCannotRestartUpload() async throws {
        let fixture = try makeCoordinator()
        defer { fixture.cleanup() }
        let started = expectation(description: "Reservation suspended")
        var held: UploadRetryProtocol?
        var puts = 0
        var reservations = 0
        UploadRetryProtocol.handler = { transport in
            if transport.request.httpMethod == "PUT" { puts += 1; transport.finish(200, Data()); return }
            reservations += 1
            guard held == nil else { return }   // a second reservation fails the count below
            held = transport
            started.fulfill()
        }
        let retry = Task { await fixture.coordinator.retryUpload(recordID: fixture.record.id) }
        await fulfillment(of: [started], timeout: 3)
        await fixture.coordinator.cancel(recordID: fixture.record.id)
        XCTAssertTrue(fixture.coordinator.records.isEmpty)
        try XCTUnwrap(held).finish(200, Data(#"[{"media_id":"clip-1","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8))
        await retry.value
        XCTAssertTrue(fixture.coordinator.records.isEmpty)
        XCTAssertEqual(puts, 0)
        XCTAssertEqual(reservations, 1, "the cancelled retry must not reserve again")
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.record.localFilePath))
    }

    /// An upload killed by a crash that already used its automatic retry has no task and no live work. It must
    /// stop counting as in progress (and offer Retry), or the Send button stays gray with nothing to wait for.
    func testARelaunchedUploadOutOfAutomaticRetriesIsHandedToTheCreatorNotLeftPending() async throws {
        let fixture = try makeCoordinator(retryCount: 1)
        defer { fixture.cleanup() }

        await fixture.coordinator.restorePendingTasks()

        XCTAssertEqual(fixture.coordinator.records.count, 1, "kept so Retry still works")
        XCTAssertTrue(BackgroundUploadCoordinator.inProgressRecords(fixture.coordinator.records).isEmpty, "nothing is uploading, so Send must not wait")
        XCTAssertEqual(fixture.coordinator.failures.map(\.id), [fixture.record.id], "and the creator sees it with Retry")
    }

    /// The automatic retry itself failing (offline, server busy) leaves the same dead record behind.
    func testAnAutomaticRetryThatFailsHandsTheUploadToTheCreator() async throws {
        let fixture = try makeCoordinator()
        defer { fixture.cleanup() }
        UploadRetryProtocol.handler = { $0.finish(500, Data()) }

        await fixture.coordinator.restorePendingTasks()

        XCTAssertEqual(fixture.coordinator.records.count, 1)
        XCTAssertTrue(BackgroundUploadCoordinator.inProgressRecords(fixture.coordinator.records).isEmpty)
        XCTAssertEqual(fixture.coordinator.failures.map(\.id), [fixture.record.id])
    }

    /// KRI-1916 review: the failure line says why a clip failed, but Dismiss and a new batch drop it while the record
    /// stays listed. A leftover that cannot be resumed then offered a Retry that did nothing.
    /// Failure modes: it offers Retry once its line is gone; one of the three values attaching needs is forgotten, so the
    /// rule and the real attach disagree; a clip that can be resumed loses its Retry with its line.
    func testALeftoverThatCannotBeResumedNeverOffersRetryOnceItsFailureLineIsGone() async throws {
        UploadRetryProtocol.handler = { $0.finish(500, Data()) }
        let missing: [(String, WritableKeyPath<UploadRecoveryRecord, String?>)] = [
            ("server ID", \.mediaID), ("storage path", \.gcsPath), ("content type", \.contentType),
        ]
        for (name, value) in missing {
            let projectID = UUID()
            var leftover = try storedClip(projectID: projectID, mediaID: "clip-old", taskIdentifier: 993)
            leftover[keyPath: value] = nil
            let coordinator = try attachChainCoordinator([leftover], projectID: projectID)
            await coordinator.restorePendingTasks()
            XCTAssertEqual(coordinator.failures.map(\.cause), [.cannotResume], "without its \(name) the attach turns it down")
            XCTAssertEqual(coordinator.records.map(\.offersRetry), [false], name)

            coordinator.dismissFailure(id: leftover.id)
            XCTAssertTrue(coordinator.failures.isEmpty)
            XCTAssertEqual(coordinator.records.map(\.offersRetry), [false], "\(name), after Dismiss")

            await coordinator.restorePendingTasks()   // the next launch turns it down again
            XCTAssertEqual(coordinator.failures.map(\.cause), [.cannotResume], name)
            coordinator.clearFailures(projectID: projectID, role: .clip)
            XCTAssertTrue(coordinator.failures.isEmpty)
            XCTAssertEqual(coordinator.records.map(\.offersRetry), [false], "\(name), after a new batch")
        }

        // The upload itself failed: there is something to send again, with its line or without.
        let fixture = try makeCoordinator()
        defer { fixture.cleanup() }
        XCTAssertEqual(fixture.coordinator.records.map(\.offersRetry), [false], "nothing failed yet")
        await fixture.coordinator.retryUpload(recordID: fixture.record.id)
        XCTAssertEqual(fixture.coordinator.failures.map(\.cause), [.uploadFailed])
        XCTAssertEqual(fixture.coordinator.records.map(\.offersRetry), [true])
        fixture.coordinator.dismissFailure(id: fixture.record.id)
        XCTAssertEqual(fixture.coordinator.records.map(\.offersRetry), [true], "Dismiss takes the line, not the Retry")
    }

    private struct Fixture {
        let coordinator: BackgroundUploadCoordinator
        let record: UploadRecoveryRecord
        let key: String
        func cleanup() {
            UserDefaults.standard.removeObject(forKey: key)
            try? FileManager.default.removeItem(atPath: record.localFilePath)
        }
    }
    private func makeCoordinator(retryCount: Int = 0) throws -> Fixture {
        let key = "kria.test.retry.\(UUID().uuidString)"
        let file = FileManager.default.temporaryDirectory.appending(path: "retry-\(UUID().uuidString).mp4")
        try Data([1, 2, 3]).write(to: file)
        let record = UploadRecoveryRecord(id: UUID(), projectID: UUID(), localFilePath: file.path, filename: "clip.mp4", source: .files, purpose: .cloudRenderSource, taskIdentifier: 999, retryCount: retryCount)
        UserDefaults.standard.set(try JSONEncoder().encode([record]), forKey: key)
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        return Fixture(coordinator: BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration), record: record, key: key)
    }
}

/// Stubs every request of a session built from `configuration()`, one test at a time.
///
/// A coordinator outlives its test: its URLSession keeps it alive as the delegate, so work the test
/// left running (the PUT for a reservation answered just before it returned, an upload task that
/// starts late, an attach after a PUT succeeded) keeps sending requests after the test ends. With
/// one shared handler those reached a later test's handler: they inflated its request counts, or
/// fulfilled its one-shot expectation a second time, which crashes the whole test host. So each
/// test gets a scope, sent as a header on every request: only the current scope reaches `handler`,
/// any other request fails at once, and `endTest()` fails whatever the test left open.
private final class UploadRetryProtocol: URLProtocol, @unchecked Sendable {
    // Main thread only: setUp/tearDown, the test body, and the main-queue hop in `startLoading`.
    nonisolated(unsafe) static var handler: (@MainActor (UploadRetryProtocol) -> Void)?
    nonisolated(unsafe) private static var scope: String?
    nonisolated(unsafe) private static var delivered: [UploadRetryProtocol] = []
    private static let scopeHeader = "X-Kria-Test-Scope"

    static func beginTest() {
        precondition(Thread.isMainThread)
        scope = UUID().uuidString
        handler = nil
        delivered = []
    }

    static func endTest() {
        precondition(Thread.isMainThread)
        scope = nil
        handler = nil
        let leftOpen = delivered
        delivered = []
        for transport in leftOpen { transport.fail() }
    }

    /// An ephemeral configuration whose requests belong to the running test.
    static func configuration() -> URLSessionConfiguration {
        precondition(Thread.isMainThread)
        guard let scope else { preconditionFailure("call from a test, between beginTest() and endTest()") }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UploadRetryProtocol.self]
        configuration.httpAdditionalHeaders = [scopeHeader: scope]
        return configuration
    }

    private let lock = NSLock()
    private var stopped = false   // guarded by `lock`
    private var answered = false  // guarded by `lock`

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let requestScope = request.value(forHTTPHeaderField: Self.scopeHeader)
        let callback = Callback(transport: self)
        DispatchQueue.main.async {
            guard let requestScope, requestScope == UploadRetryProtocol.scope else { callback.transport.fail(); return }
            UploadRetryProtocol.delivered.append(callback.transport)
            UploadRetryProtocol.handler?(callback.transport)
        }
    }
    private struct Callback: @unchecked Sendable { let transport: UploadRetryProtocol }
    override func stopLoading() { lock.withLock { stopped = true } }

    @MainActor func finish(_ status: Int, _ data: Data, headers: [String: String] = [:]) {
        guard claimReply() else { return }
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"].merging(headers) { $1 })!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    private func fail() { fail(.cancelled) }

    /// No answer: the phone lost its connection.
    @MainActor func loseConnection() { fail(.notConnectedToInternet) }

    private func fail(_ code: URLError.Code) {
        guard claimReply() else { return }
        client?.urlProtocol(self, didFailWithError: URLError(code))
    }

    /// True once per request, and never after the client cancelled it.
    private func claimReply() -> Bool {
        lock.withLock {
            guard !stopped, !answered else { return false }
            answered = true
            return true
        }
    }
}

/// Test double for `BackgroundActivityAssertion`: records begin/end balance and
/// lets a test invoke the captured expiration handler on demand, without a real
/// `UIApplication` background-task runtime.
@MainActor private final class RecordingBackgroundActivityAssertion: BackgroundActivityAssertion, @unchecked Sendable {
    private(set) var beginCount = 0
    private(set) var endCount = 0
    private var lastExpirationHandler: (@Sendable () -> Void)?
    private var nextRawValue = 1
    func begin(name: String, expirationHandler: @escaping @Sendable () -> Void) -> UIBackgroundTaskIdentifier {
        beginCount += 1
        lastExpirationHandler = expirationHandler
        defer { nextRawValue += 1 }
        return UIBackgroundTaskIdentifier(rawValue: nextRawValue)
    }
    func end(_ identifier: UIBackgroundTaskIdentifier) { endCount += 1 }
    func triggerExpiration() { lastExpirationHandler?() }
}

private let reservationResponse = Data(#"[{"media_id":"clip-1","upload_url":"https://uploads.test/put","gcs_path":"users/u/clip.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8)

/// A coordinator wired to the URL-protocol stub. Reservations are answered at once, or held so a
/// test can see how many are in flight; every PUT is held so uploads stay in flight.
@MainActor private final class SelectionHarness {
    let coordinator: BackgroundUploadCoordinator
    let projectID: UUID
    private(set) var received = 0
    private(set) var pending: [UploadRetryProtocol] = []
    private let answerImmediately: Bool

    init(key: String, projectID: UUID, cloudSlots: Int, answerImmediately: Bool) {
        self.projectID = projectID
        self.answerImmediately = answerImmediately
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion(), maxConcurrentCloudPreparations: cloudSlots)
        coordinator.pickSettle = { _ in }
        coordinator.pickThumbnails = { _ in AsyncStream { $0.finish() } }
        // Weak: the harness is a test's local and can be gone before tearDown clears the handler.
        UploadRetryProtocol.handler = { [weak self] transport in
            guard let self, transport.request.httpMethod != "PUT" else { return }
            self.received += 1
            if self.answerImmediately { transport.finish(200, reservationResponse) } else { self.pending.append(transport) }
            self.wake()
        }
    }

    /// Returns once `count` requests have reached the server, or every selection started so far has ended
    /// without that many. Awaited, not polled against a deadline: a stalled runner makes it late, not wrong.
    /// It never ends while a selection is stuck with no request on its way; that is a hang, not a pass.
    func requests(_ count: Int) async {
        while received < count, selectionsRunning > 0 {
            await withCheckedContinuation { waiters.append($0) }
        }
    }

    /// Picks parked at their settle deadline, each with the time it still had to wait when it arrived.
    private(set) var settling: [Duration] = []

    /// Parks every pick at its settle deadline until its selection is cancelled: an untick inside the window.
    func parkPicksAtTheirSettleDeadline() {
        coordinator.pickSettle = { [weak self] deadline in
            self?.settling.append(deadline - ContinuousClock.now)
            self?.wake()
            try await Task.sleep(for: .seconds(3600))
        }
    }

    /// Returns once `count` picks are parked at their settle deadline, a request reached the server, or every
    /// selection ended.
    func parkedOrSent(_ count: Int) async {
        while settling.count < count, received == 0, selectionsRunning > 0 {
            await withCheckedContinuation { waiters.append($0) }
        }
    }

    private var selectionsRunning = 0
    private var waiters: [CheckedContinuation<Void, Never>] = []

    private func wake() {
        let waiting = waiters
        waiters = []
        for waiter in waiting { waiter.resume() }
    }

    func answerPending(_ count: Int) {
        let answered = pending.prefix(count)
        pending.removeFirst(answered.count)
        for transport in answered { transport.finish(200, reservationResponse) }
    }

    /// The selection work each `select` started; nil for a choice that started nothing.
    private(set) var started: [Task<Void, Never>?] = []

    @discardableResult
    /// `exporting`: Photos is still handing the file over, until the selection is cancelled.
    func select(_ identifier: String, role: CreationMediaRole = .clip, itemID: String? = nil, exporting: Bool = false, export: HeldExport? = nil, attached: Set<String> = [], contents: Data? = nil) throws -> URL {
        let file = FileManager.default.temporaryDirectory.appending(path: "pick-\(UUID().uuidString).mp4")
        try (contents ?? Data("clip \(identifier)".utf8)).write(to: file)
        let work = coordinator.select(.init(assetIdentifier: identifier, projectID: projectID, role: role, purpose: .cloudRenderSource, itemID: itemID, limit: nil, attachedMediaIDs: attached)) {
            if exporting { try await Task.sleep(for: .seconds(3600)) }
            try await export?.wait()
            return file
        }
        started.append(work)
        if let work {
            selectionsRunning += 1
            Task { await work.value; self.selectionsRunning -= 1; self.wake() }
        }
        return file
    }

    /// Waits for every selection started so far to finish: enqueued (reserved and recorded) or failed. Only for
    /// reservations answered at once; a held one would keep its selection waiting.
    func finishSelections() async {
        for work in started { await work?.value }
    }

    func deselect(_ identifier: String, role: CreationMediaRole = .clip, itemID: String? = nil) async -> DeselectOutcome {
        await coordinator.deselect(assetIdentifier: identifier, projectID: projectID, role: role, itemID: itemID)
    }
}

/// A `loadFile` the test keeps in flight: cancelling its selection does not end it, `release()` does.
@MainActor private final class HeldFile {
    private var waiting: CheckedContinuation<Void, Never>?
    private let (requests, noteRequested) = AsyncStream<Void>.makeStream()
    private let (cancellations, noteCancelled) = AsyncStream<Void>.makeStream()

    func load() async throws -> URL {
        noteRequested.yield()
        await withTaskCancellationHandler {
            await withCheckedContinuation { waiting = $0 }
        } onCancel: { [noteCancelled] in noteCancelled.yield() }
        throw CancellationError()
    }

    /// Returns once the selection is waiting for its file.
    func requested() async { for await _ in requests { return } }

    /// Returns once the selection waiting for its file has been cancelled.
    func cancelled() async { for await _ in cancellations { return } }

    func release() { waiting?.resume(); waiting = nil }
}

/// A Photos export the test ends: `finish()` hands the file over, `fail(_:)` throws.
@MainActor private final class HeldExport {
    private var waiting: CheckedContinuation<Void, Error>?

    func wait() async throws { try await withCheckedThrowingContinuation { waiting = $0 } }
    func finish() { waiting?.resume(); waiting = nil }
    func fail(_ error: Error) { waiting?.resume(throwing: error); waiting = nil }
}

/// The picker's images for one asset: `first` at once, `late` only when the test calls `deliverLate()`, the way an
/// opportunistic Photos request hands over a quick image and then a better one.
private final class PickerImages: @unchecked Sendable {
    private let first: UIImage
    private let late: UIImage
    private let (handedOver, noteHandedOver) = AsyncStream<Void>.makeStream()
    private let (lateGate, openLateGate) = AsyncStream<Void>.makeStream()
    private var delivered = 0

    init(first: UIImage = pickerImage(.red), late: UIImage = pickerImage(.blue)) {
        self.first = first
        self.late = late
    }

    var stream: AsyncStream<UIImage> {
        AsyncStream(unfolding: { [self] in
            delivered += 1
            switch delivered {
            case 1: return first
            case 2:
                // Asked for the next image, so the first has been dealt with.
                noteHandedOver.yield()
                for await _ in lateGate { break }
                return late
            default: return nil
            }
        })
    }

    /// Returns once the coordinator has taken the first image and asked for the next.
    func firstTaken() async { for await _ in handedOver { return } }

    func deliverLate() { openLateGate.yield(); openLateGate.finish() }
}

private func pickerImage(_ color: UIColor) -> UIImage {
    UIGraphicsImageRenderer(size: CGSize(width: 24, height: 40)).image { context in
        color.setFill()
        context.fill(CGRect(x: 0, y: 0, width: 24, height: 40))
    }
}

/// The persisted `PreparingUpload` entries under `key`, as `recoverInterruptedPreparations` sees them.
private func persistedPreparing(_ key: String) -> [PreparingUpload] {
    (UserDefaults.standard.data(forKey: "\(key).preparing").flatMap { try? JSONDecoder().decode([PreparingUpload].self, from: $0) }) ?? []
}

/// KRI-125: uploads start while the user is still choosing, and un-choosing unwinds them.
extension BackgroundUploadRetryTests {
    private func harness(key: String = "kria.test.select.\(UUID().uuidString)", projectID: UUID = UUID(), cloudSlots: Int = 2, answerImmediately: Bool = true) -> SelectionHarness {
        let project = BackgroundUploadCoordinator.projectDirectory(projectID).root
        addTeardownBlock {
            for suffix in ["", ".preparing", ".photo-selection"] { UserDefaults.standard.removeObject(forKey: key + suffix) }
            try? FileManager.default.removeItem(at: project)
        }
        return SelectionHarness(key: key, projectID: projectID, cloudSlots: cloudSlots, answerImmediately: answerImmediately)
    }

    private func waitUntil(timeout: Duration = .seconds(5), _ condition: () -> Bool) async -> Bool {
        let deadline = ContinuousClock.now + timeout
        while ContinuousClock.now < deadline {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return condition()
    }

    // Failure modes of the selection tests (KRI-1379): they polled for the selection's effects with a 5 s wall-clock
    // deadline, and a runner that stalled the test process for longer (CI: a synchronous test in this class took 21 s)
    // failed them with the work still pending; the negative checks slept 200 ms, which proves nothing about work that
    // has not run yet. They now await the selection work itself: it always ends (enqueued, failed or cancelled), so a
    // pass or a failure no longer depends on how fast the runner is, and "nothing more was sent" is checked after
    // everything that was started has finished.

    func testChoosingAnAssetStartsUploadingBeforeTheUserTapsDone() async throws {
        let h = harness()
        try h.select("asset-1")

        await h.finishSelections()

        XCTAssertEqual(h.coordinator.records.count, 1)
        XCTAssertEqual(h.coordinator.preselectedIdentifiers(projectID: h.projectID, role: .clip, attachedMediaIDs: []), ["asset-1"],
                       "reopening the picker shows it as already chosen while it uploads")
        XCTAssertEqual(h.coordinator.reservedCount(projectID: h.projectID, role: .clip), 0, "once recorded it counts through `records`, never twice")
    }

    func testChoosingTheSameAssetAgainUploadsItOnlyOnce() async throws {
        let h = harness()
        try h.select("asset-1")
        try h.select("asset-1")   // e.g. the picker re-fires while the first is still being prepared
        await h.finishSelections()
        XCTAssertEqual(h.coordinator.records.count, 1)

        try h.select("asset-1")   // and again once it is already on its way
        await h.finishSelections()

        XCTAssertEqual(h.received, 1, "one reservation, one upload")
        XCTAssertEqual(h.coordinator.records.count, 1)
    }

    func testChoosingAnAssetWhoseClipWasRemovedElsewhereUploadsItAgain() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let projectID = UUID()
        try seedLedger(key: key, projectID: projectID, PhotoSelectionEntry(assetIdentifier: "asset-1", recordID: UUID(), mediaID: "media-1", role: .clip, itemID: nil, boundAt: nil))
        let h = harness(key: key, projectID: projectID)

        try h.select("asset-1", attached: ["media-1"])   // media-1 is still attached: a genuine duplicate
        await h.finishSelections()
        XCTAssertEqual(h.received, 0, "a live duplicate must not upload")

        try h.select("asset-1", attached: [])            // media-1 was removed on the web: this is a fresh choice
        await h.finishSelections()
        XCTAssertEqual(h.received, 1, "a stale entry must never make an asset impossible to add again")
    }

    func testUnchoosingWhilePhotosIsStillExportingNeverReachesTheServer() async throws {
        let h = harness()
        try h.select("asset-1", exporting: true)

        let outcome = await h.deselect("asset-1")

        XCTAssertEqual(outcome, .discarded)
        XCTAssertEqual(h.received, 0)
        XCTAssertTrue(h.coordinator.photoSelections.isEmpty)
        XCTAssertNil(h.coordinator.lastError, "un-choosing is not an error")
        XCTAssertTrue(h.coordinator.failures.isEmpty)
    }

    /// KRI-1674: the export starts at the tap, but no reservation is sent until the pick has stayed chosen for
    /// `pickSettleDelay`. A cloud clip or a visual is ready long before then, so an untick inside the window finds it
    /// still local and costs no request (no endpoint cancels a reservation).
    func testUntickingAReadyPickInsideItsSettleWindowSendsNoRequest() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let h = harness(key: key)
        h.parkPicksAtTheirSettleDeadline()
        try h.select("clip")
        try h.select("visual", role: .visual, itemID: "item-1")

        await h.parkedOrSent(2)

        XCTAssertEqual(h.received, 0, "a ready pick waits for the settle window before reserving")
        XCTAssertEqual(h.settling.count, 2, "both the cloud clip and the visual wait")
        for remaining in h.settling {
            XCTAssertLessThanOrEqual(remaining, BackgroundUploadCoordinator.pickSettleDelay, "the window runs from the tap, not from when the pick was ready")
        }
        let clip = await h.deselect("clip")
        let visual = await h.deselect("visual", role: .visual, itemID: "item-1")
        await h.finishSelections()

        XCTAssertEqual(clip, .discarded)
        XCTAssertEqual(visual, .discarded)
        XCTAssertEqual(h.received, 0)
        XCTAssertTrue(h.coordinator.records.isEmpty)
        XCTAssertTrue(h.coordinator.failures.isEmpty)
        XCTAssertTrue(h.coordinator.photoSelections.isEmpty)
        XCTAssertTrue(persistedPreparing(key).isEmpty, "the staged copy is cleaned up")
    }

    func testUnchoosingWhileUploadingCancelsItAndCleansUp() async throws {
        let h = harness()
        try h.select("asset-1")
        await h.finishSelections()
        XCTAssertEqual(h.coordinator.records.count, 1)
        let uploadFile = try XCTUnwrap(h.coordinator.records.first).localFilePath

        let outcome = await h.deselect("asset-1")

        XCTAssertEqual(outcome, .cancelledUpload)
        XCTAssertTrue(h.coordinator.records.isEmpty)
        XCTAssertTrue(h.coordinator.photoSelections.isEmpty, "the asset can be chosen again")
        XCTAssertFalse(FileManager.default.fileExists(atPath: uploadFile))
        XCTAssertNil(h.coordinator.lastError)
    }

    /// The rule `ChatWorkspaceView` gates Continue on: an upload record only appears after a clip is
    /// prepared AND reserved, so counting records alone lets Continue through while chosen clips are
    /// still on their way — proceeding with fewer clips than the user picked.
    private func pendingCount(_ h: SelectionHarness) -> Int {
        let coordinator = h.coordinator
        let recorded = coordinator.records.filter { $0.projectID == h.projectID }.count
        let preparing = BackgroundUploadCoordinator.reservedCount(projectID: h.projectID, role: nil, inFlight: coordinator.inFlight, records: coordinator.records, selections: coordinator.photoSelections)
        return recorded + preparing
    }

    func testAChosenClipBlocksContinueBeforeItsUploadRecordExists() async throws {
        let h = harness(answerImmediately: false)
        try h.select("asset-1", exporting: true)   // chosen, Photos still exporting it

        XCTAssertTrue(h.coordinator.records.isEmpty)
        XCTAssertEqual(pendingCount(h), 1, "a clip that is only chosen already counts as on its way")
        XCTAssertFalse(FootageReadiness(attachedCount: 1, pendingCount: pendingCount(h)).canContinue)

        _ = await h.deselect("asset-1")
        XCTAssertEqual(pendingCount(h), 0, "un-choosing it releases the gate")
    }

    func testAClipBeingPreparedBlocksContinueAndIsNotCountedTwiceOnceRecorded() async throws {
        // This admission scenario needs readable media. Invalid-video handling has
        // separate coverage; do not make these reservation waits depend on it.
        let video = try Data(contentsOf: XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")))
        let h = harness(answerImmediately: false)
        try h.select("asset-1", contents: video)
        let reached = await waitUntil { h.received == 1 }   // the reservation is in flight: prepared, but no record yet
        XCTAssertTrue(reached)

        XCTAssertTrue(h.coordinator.records.isEmpty)
        XCTAssertEqual(pendingCount(h), 1)
        XCTAssertFalse(FootageReadiness(attachedCount: 1, pendingCount: pendingCount(h)).canContinue)

        h.answerPending(1)
        let recorded = await waitUntil { h.coordinator.records.count == 1 }
        XCTAssertTrue(recorded)
        XCTAssertEqual(pendingCount(h), 1, "once it has a record it counts through the record, not twice")
    }

    /// The picker re-diffs after an un-choose finishes. If a second `deselect` for the same asset just
    /// reported `.discarded` while the first was still running, that re-diff would find the same removal
    /// again (the ledger has not changed yet) and re-issue it in a loop for the length of the round trip.
    ///
    /// Ways this test can go wrong: the first call finishes before the second starts (then the second is a
    /// late call, not an overlapping one: CI run 45007886433 failed that way when the two were only started
    /// together); the first is cancelled before the selection reached its file, so nothing holds it; the
    /// second call starts first, claims the un-choose and waits on the held file, which nothing releases.
    /// So the first call is held on a file the test controls, and the second is issued only once the first
    /// has cancelled the selection, which it does after claiming the un-choose.
    func testASecondUnchooseWhileTheFirstIsRunningDefersToItInsteadOfLooping() async throws {
        let h = harness()
        let file = HeldFile()
        // A choice that starts no work would never ask for the file, and the wait below would not end.
        _ = try XCTUnwrap(h.coordinator.select(.init(assetIdentifier: "asset-1", projectID: h.projectID, role: .clip, purpose: .cloudRenderSource, itemID: nil, limit: nil, attachedMediaIDs: [])) { try await file.load() })
        await file.requested()

        let first = Task { await h.deselect("asset-1") }
        await file.cancelled()   // the first call owns the un-choose and waits for the selection to end

        // Only for a broken guard: the second call would then wait on the held file as well and nothing
        // would end the test. Started here and not earlier, because nothing can run between this line and
        // the second call's answer, so a slow runner cannot release the file before that answer.
        let unblock = Task { try await Task.sleep(for: .seconds(5)); file.release() }
        let second = await h.deselect("asset-1")
        unblock.cancel()
        XCTAssertEqual(second, .alreadyInProgress, "a call that overlaps the first must say it is deferring, not report a result")

        file.release()
        let firstOutcome = await first.value
        XCTAssertEqual(firstOutcome, .discarded, "the first call does the work")
        XCTAssertEqual(h.received, 0)

        // A call after the first has finished is not an overlap: the ledger is up to date, so the picker's
        // re-diff finds nothing to remove again.
        let late = await h.deselect("asset-1")
        XCTAssertEqual(late, .notTracked)
    }

    func testStartingANewBatchClearsThatRolesEarlierFailuresOnly() async throws {
        let h = harness()
        let bad = FileManager.default.temporaryDirectory.appending(path: "notes-\(UUID().uuidString).txt")
        try Data("not a video".utf8).write(to: bad)
        _ = await h.coordinator.enqueue(fileURL: bad, projectID: h.projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .clip)
        h.coordinator.reportFailure(projectID: h.projectID, role: .visual, filename: "card.png", message: "visual failed")
        XCTAssertEqual(h.coordinator.failures.count, 2)

        h.coordinator.clearFailures(projectID: h.projectID, role: .clip)

        XCTAssertEqual(h.coordinator.failures.map(\.role), [.visual], "a footage batch must not wipe a visual's failure")
    }

    /// B-roll of your own footage: one video chosen as a clip AND as a visual. Un-choosing one must not
    /// touch the other, and choosing the second must not be swallowed by the first.
    func testTheSameAssetChosenAsAClipAndAsAVisualAreIndependent() async throws {
        let h = harness()
        try h.select("shared", role: .clip, exporting: true)
        try h.select("shared", role: .visual, itemID: "item-1", exporting: true)
        XCTAssertEqual(h.coordinator.photoSelections[h.projectID.uuidString]?.entries.count, 2, "two choices, not one overwriting the other")

        let outcome = await h.deselect("shared", role: .clip)

        XCTAssertEqual(outcome, .discarded)
        XCTAssertEqual(h.coordinator.preselectedIdentifiers(projectID: h.projectID, role: .clip, attachedMediaIDs: []), [])
        XCTAssertEqual(h.coordinator.preselectedIdentifiers(projectID: h.projectID, role: .visual, itemID: "item-1", attachedMediaIDs: []), ["shared"],
                       "un-choosing the clip must leave the visual chosen")
        _ = await h.deselect("shared", role: .visual, itemID: "item-1")   // don't leave its export running
    }

    /// The moment between "attached" and "visible in the attached list" (a network refresh for visuals):
    /// the picker's still-ticked asset must not look newly chosen and upload a second time.
    func testAnAssetJustAttachedIsNotUploadedAgainBeforeTheAttachedListCatchesUp() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let projectID = UUID()
        try seedLedger(key: key, projectID: projectID, PhotoSelectionEntry(assetIdentifier: "asset-1", recordID: UUID(), mediaID: "media-1", role: .clip, itemID: nil, boundAt: Date()))
        let h = harness(key: key, projectID: projectID)

        try h.select("asset-1", attached: [])   // attached list has not caught up yet
        await h.finishSelections()

        XCTAssertEqual(h.received, 0, "a duplicate upload is exactly the bug this ticket is about")
    }

    /// A claim whose upload can no longer resume (its staged file is gone) must be released, or it
    /// counts as pending forever and keeps Continue disabled with no way out.
    func testARecoveredUploadWhoseStagedFileIsGoneReleasesItsClaim() throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let projectID = UUID()
        let recordID = UUID()
        try seedLedger(key: key, projectID: projectID, PhotoSelectionEntry(assetIdentifier: "asset-1", recordID: recordID, mediaID: nil, role: .clip, itemID: nil, boundAt: nil))
        let staged = PreparingUpload(id: recordID, projectID: projectID, localFilePath: "/nonexistent/\(UUID().uuidString).mp4", filename: "x.mp4", source: .photos, purpose: .cloudRenderSource, role: .clip, itemID: nil, launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([staged]), forKey: "\(key).preparing")
        let h = harness(key: key, projectID: projectID)
        XCTAssertEqual(h.coordinator.reservedCount(projectID: projectID, role: .clip), 1, "kept at launch: its staged entry was still there")

        _ = h.coordinator.recoverInterruptedPreparations()

        XCTAssertEqual(h.coordinator.reservedCount(projectID: projectID, role: .clip), 0, "nothing left to resume, so nothing is pending")
        XCTAssertTrue(h.coordinator.photoSelections.isEmpty)
    }

    /// After a relaunch there is no selection task to cancel, only a staged upload waiting to be resumed.
    /// Un-choosing must remove it, or it would be resumed later and attach a clip the user un-ticked.
    func testUnchoosingAfterARelaunchRemovesTheStagedUploadSoItIsNeverResumed() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let projectID = UUID()
        let recordID = UUID()
        let stagedFile = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mp4")
        try Data("staged".utf8).write(to: stagedFile)
        try seedLedger(key: key, projectID: projectID, PhotoSelectionEntry(assetIdentifier: "asset-1", recordID: recordID, mediaID: nil, role: .clip, itemID: nil, boundAt: nil))
        let staged = PreparingUpload(id: recordID, projectID: projectID, localFilePath: stagedFile.path, filename: "x.mp4", source: .photos, purpose: .cloudRenderSource, role: .clip, itemID: nil, launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([staged]), forKey: "\(key).preparing")
        let h = harness(key: key, projectID: projectID)

        let outcome = await h.deselect("asset-1")

        XCTAssertEqual(outcome, .discarded)
        XCTAssertTrue(persistedPreparing(key).isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: stagedFile.path))
        XCTAssertTrue(h.coordinator.recoverInterruptedPreparations().isEmpty, "nothing left to resume")
        XCTAssertEqual(h.received, 0)
    }

    /// A clip queued behind the gate is already staged (durable) but not yet running; un-choosing it must
    /// unwind that, leaving the running clip alone.
    func testUnchoosingAClipQueuedBehindTheGateRemovesItsStagedUpload() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let h = harness(key: key, cloudSlots: 1, answerImmediately: false)
        try h.select("running")
        let running = await waitUntil { h.received == 1 }   // holds the only slot, waiting on its reservation
        XCTAssertTrue(running)
        try h.select("queued")
        let queued = await waitUntil { persistedPreparing(key).count == 2 }   // staged, then waiting for the slot
        XCTAssertTrue(queued)

        let outcome = await h.deselect("queued")

        XCTAssertEqual(outcome, .discarded)
        XCTAssertEqual(persistedPreparing(key).count, 1, "only the running clip stays staged")
        XCTAssertEqual(h.coordinator.inFlight.count, 1)
        XCTAssertEqual(h.received, 1, "the queued clip never reached the server")
        h.answerPending(1)   // let the running one finish so nothing lingers past the test
    }

    /// The headline of KRI-125: the user sees each pick land. A thumbnail used to exist only after the clip
    /// had fully uploaded and attached; everything still in flight was a bare filename.
    ///
    /// Ways this test can go wrong: it asks for the thumbnail before the coordinator has started it (the
    /// clip is listed as in flight first, and the thumbnail starts a suspension later; on CI run 45031243802
    /// that gap was seconds long, `finishEarlyPreviewForTesting` found no work to wait for and the test read
    /// "no thumbnail"); it waits for the decode against a deadline a slow simulator outlasts; the
    /// reservation is answered, so the thumbnail it finds could have come from the upload.
    /// So it waits for the held reservation to arrive, which the coordinator sends only after it has staged
    /// the clip and started the thumbnail, and then for that thumbnail's own work.
    func testAChosenClipHasAThumbnailAndAFilenameBeforeItHasUploaded() async throws {
        let video = try Data(contentsOf: XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")))
        let h = harness(answerImmediately: false)   // hold the reservation: the clip never gets an upload record
        let file = try h.select("asset-1", contents: video)

        await h.requests(1)
        XCTAssertEqual(h.received, 1, "the clip is prepared and waiting on its held reservation")
        let previewID = try XCTUnwrap(h.coordinator.inFlight.first?.key)
        // The decode itself, however long it takes. The reservation stays held, so this still proves
        // visibility before upload.
        await h.coordinator.finishEarlyPreviewForTesting(recordID: previewID)

        XCTAssertGreaterThan(h.coordinator.previewVersion, 0, "a thumbnail is written as soon as the clip is chosen")
        XCTAssertTrue(h.coordinator.records.isEmpty, "…while it is still being prepared, not yet an upload")
        let inFlight = try XCTUnwrap(h.coordinator.inFlight.first)
        XCTAssertEqual(inFlight.value.filename, file.lastPathComponent, "and it can be listed by name")
        XCTAssertTrue(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: inFlight.key).path))

        _ = await h.deselect("asset-1")
        XCTAssertFalse(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: inFlight.key).path),
                       "un-choosing it must not leave its thumbnail behind")
    }

    // KRI-1700: the picker already holds a thumbnail for every tile, so a pick's row shows it from the tap instead of
    // waiting for Photos to hand the file over. Ways these can go wrong: the image is written after the row has been
    // read and nothing tells the row (`previewVersion`); a picker image that arrives late overwrites the export's own
    // frame, or rewrites a preview that an untick or a failed export already removed; the export's frame never
    // replaces the picker image, so the poster the clip keeps after attach (`finalize` moves it to the media id) is
    // the picker's square crop instead of a frame of the uploaded file.

    private func recordID(_ h: SelectionHarness, _ identifier: String) throws -> UUID {
        try XCTUnwrap(h.coordinator.photoSelections[h.projectID.uuidString]?.entries.values.first { $0.assetIdentifier == identifier }?.recordID)
    }

    func testAPickShowsThePickerThumbnailWhilePhotosIsStillExporting() async throws {
        let h = harness()
        h.coordinator.pickThumbnails = { _ in AsyncStream { $0.yield(pickerImage(.red)); $0.finish() } }
        try h.select("asset-1", exporting: true)
        let id = try recordID(h, "asset-1")

        await (try XCTUnwrap(h.coordinator.pickPreviewForTesting(recordID: id), "the pick starts its thumbnail at the tap")).value

        XCTAssertTrue(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path), "the row has an image")
        XCTAssertGreaterThan(h.coordinator.previewVersion, 0, "and the row is told to read it")
        XCTAssertEqual(h.received, 0, "while Photos is still exporting")
        XCTAssertTrue(h.coordinator.inFlight.isEmpty)
        _ = await h.deselect("asset-1")
    }

    func testUntickingAPickRemovesItsPickerThumbnailEvenIfAnotherImageArrives() async throws {
        let h = harness()
        let images = PickerImages()
        h.coordinator.pickThumbnails = { _ in images.stream }
        try h.select("asset-1", exporting: true)
        let id = try recordID(h, "asset-1")
        let preview = try XCTUnwrap(h.coordinator.pickPreviewForTesting(recordID: id), "the pick starts its thumbnail at the tap")
        await images.firstTaken()
        XCTAssertTrue(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path))

        let outcome = await h.deselect("asset-1")
        images.deliverLate()
        await preview.value

        XCTAssertEqual(outcome, .discarded)
        XCTAssertFalse(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path),
                       "an un-ticked pick leaves no thumbnail, even when Photos hands over a better image afterwards")
    }

    func testTheExportedFrameReplacesThePickerThumbnailAndALatePickerImageNeverOverwritesIt() async throws {
        let video = try Data(contentsOf: XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")))
        let h = harness(answerImmediately: false)
        let images = PickerImages()
        h.coordinator.pickThumbnails = { _ in images.stream }
        let export = HeldExport()
        try h.select("asset-1", export: export, contents: video)
        let id = try recordID(h, "asset-1")
        let url = CreationMediaPreview.url(recordID: id)
        let preview = try XCTUnwrap(h.coordinator.pickPreviewForTesting(recordID: id), "the pick starts its thumbnail at the tap")
        await images.firstTaken()
        let picker = try Data(contentsOf: url)

        export.finish()
        await h.requests(1)   // staged, early preview started, reservation held
        await h.coordinator.finishEarlyPreviewForTesting(recordID: id)
        let exported = try Data(contentsOf: url)
        XCTAssertNotEqual(exported, picker, "the uploaded file's own frame replaces the picker image")

        images.deliverLate()
        await preview.value
        XCTAssertEqual(try Data(contentsOf: url), exported, "a picker image that arrives later never overwrites the export's frame")
        _ = await h.deselect("asset-1")
    }

    func testAPickWhoseExportFailsLeavesNoThumbnail() async throws {
        let h = harness()
        let images = PickerImages()
        h.coordinator.pickThumbnails = { _ in images.stream }
        let export = HeldExport()
        try h.select("asset-1", export: export)
        let id = try recordID(h, "asset-1")
        let preview = try XCTUnwrap(h.coordinator.pickPreviewForTesting(recordID: id), "the pick starts its thumbnail at the tap")
        await images.firstTaken()
        XCTAssertTrue(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path))

        export.fail(LibraryAssetExportError.noResource)
        await h.finishSelections()
        images.deliverLate()
        await preview.value

        XCTAssertEqual(h.coordinator.failures.map(\.id), [id], "the failure is listed")
        XCTAssertFalse(FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path),
                       "and no thumbnail is left behind, even when Photos hands over a better image afterwards")
    }

    func testUnchoosingAnAssetTheCoordinatorNeverHeardOfIsHarmless() async {
        let h = harness()
        let outcome = await h.deselect("never-chosen")
        XCTAssertEqual(outcome, .notTracked)
    }

    func testOnlyTheConfiguredNumberOfClipsPrepareAtOnce() async throws {
        let h = harness(cloudSlots: 2, answerImmediately: false)
        for id in ["a", "b", "c", "d"] { try h.select(id) }

        var reached = await waitUntil { h.received == 2 }
        XCTAssertTrue(reached)
        try await Task.sleep(for: .milliseconds(250))
        XCTAssertEqual(h.received, 2, "the other two wait for a slot instead of piling on")
        XCTAssertEqual(h.coordinator.reservedCount(projectID: h.projectID, role: .clip), 4, "but all four already count against the clip limit")

        h.answerPending(2)
        reached = await waitUntil { h.received == 4 }
        XCTAssertTrue(reached, "finishing two frees their slots for the queued clips")
        h.answerPending(2)   // don't leave the last two reservations hanging past the test
    }

    func testAClipsFailureSurvivesALaterClipSucceeding() async throws {
        let h = harness()
        let bad = FileManager.default.temporaryDirectory.appending(path: "notes-\(UUID().uuidString).txt")
        try Data("not a video".utf8).write(to: bad)
        let good = FileManager.default.temporaryDirectory.appending(path: "good-\(UUID().uuidString).mp4")
        try Data("video".utf8).write(to: good)

        let first = await h.coordinator.enqueue(fileURL: bad, projectID: h.projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .clip)
        let second = await h.coordinator.enqueue(fileURL: good, projectID: h.projectID, source: .photos, consentGiven: true, purpose: .cloudRenderSource, role: .clip)

        XCTAssertFalse(first)
        XCTAssertTrue(second)
        XCTAssertEqual(h.coordinator.failures.count, 1, "the failed clip is reported in place")
        XCTAssertEqual(h.coordinator.failures.first?.filename, bad.lastPathComponent)
        XCTAssertNotNil(h.coordinator.lastError, "a later clip's enqueue used to erase this before anyone saw it")
    }

    func testStaleClaimsAreDroppedOnRelaunchButAttachedOnesSurvive() throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let projectID = UUID()
        try seedLedger(key: key, projectID: projectID,
                       PhotoSelectionEntry(assetIdentifier: "ghost", recordID: UUID(), mediaID: nil, role: .clip, itemID: nil, boundAt: nil),   // its upload died with the process
                       PhotoSelectionEntry(assetIdentifier: "attached", recordID: UUID(), mediaID: "media-1", role: .clip, itemID: nil, boundAt: nil))

        let h = harness(key: key, projectID: projectID)

        let restored = h.coordinator.photoSelections[projectID.uuidString]?.entries.values.map(\.assetIdentifier) ?? []
        XCTAssertFalse(restored.contains("ghost"), "a claim with no upload behind it would block re-choosing that asset")
        XCTAssertTrue(restored.contains("attached"), "an attached clip must still show as chosen after a relaunch")
    }

    // MARK: KRI-180: a failed clip stays ticked in the picker and used to be re-attempted on every change

    private struct Unreadable: Error {}

    /// Chooses `identifier` with a `loadFile` that fails, counting how often Photos was asked for the file. Returns the
    /// work the choice started (nil for a choice that is ignored), for the test to await.
    private func selectFailing(_ h: SelectionHarness, _ identifier: String, role: CreationMediaRole = .clip, itemID: String? = nil, loads: LoadCounter) -> Task<Void, Never>? {
        h.coordinator.select(.init(assetIdentifier: identifier, projectID: h.projectID, role: role, purpose: .cloudRenderSource, itemID: itemID, limit: nil, attachedMediaIDs: [])) {
            loads.count += 1
            throw Unreadable()
        }
    }

    @MainActor private final class LoadCounter { var count = 0 }

    /// REGRESSION: the picker re-diffs on every tap, and the failed asset (still ticked, no longer in the
    /// ledger) read as newly chosen each time. Each pass exported the file again and stacked another error.
    func testReSelectingAFailedAssetDoesNotRetryItOrStackAnotherError() async throws {
        let h = harness()
        let loads = LoadCounter()
        await selectFailing(h, "bad", loads: loads)?.value
        XCTAssertEqual(h.coordinator.failures.count, 1)

        for _ in 0..<8 {
            await selectFailing(h, "bad", loads: loads)?.value   // what each later picker change does
        }

        XCTAssertEqual(h.coordinator.failures.count, 1, "one line per failed clip, not one per tap")
        XCTAssertEqual(loads.count, 1, "the failed clip must not be exported from Photos again")
    }

    func testEachFailedAssetKeepsExactlyOneLine() async throws {
        let h = harness()
        let loads = LoadCounter()
        let first = selectFailing(h, "bad-1", loads: loads), second = selectFailing(h, "bad-2", loads: loads)
        await first?.value
        await second?.value
        XCTAssertEqual(h.coordinator.failures.count, 2)

        for _ in 0..<5 {
            await selectFailing(h, "bad-1", loads: loads)?.value
            await selectFailing(h, "bad-2", loads: loads)?.value
        }

        XCTAssertEqual(h.coordinator.failures.count, 2)
        XCTAssertEqual(loads.count, 2)
    }

    /// A failure that DID get past the guard (the line was dismissed, then the asset chosen again) must
    /// replace, not add to, whatever line the same asset already has.
    func testAFailureForTheSameAssetReplacesItsEarlierLine() async throws {
        let h = harness()
        let loads = LoadCounter()
        await selectFailing(h, "bad", loads: loads)?.value
        XCTAssertEqual(h.coordinator.failures.count, 1)
        let first = try XCTUnwrap(h.coordinator.failures.first)

        h.coordinator.dismissFailure(id: first.id)
        await selectFailing(h, "bad", loads: loads)?.value
        XCTAssertTrue(loads.count == 2 && h.coordinator.failures.count == 1, "dismissing makes it a real retry")

        XCTAssertNotEqual(h.coordinator.failures.first?.id, first.id, "a new attempt, a single line")
    }

    func testUnTickingAFailedAssetClearsItsErrorAndTickingItAgainRetries() async throws {
        let h = harness()
        let loads = LoadCounter()
        await selectFailing(h, "bad", loads: loads)?.value
        XCTAssertEqual(h.coordinator.failures.count, 1)

        h.coordinator.pruneSelectionFailures(projectID: h.projectID, role: .clip, itemID: nil, chosen: [])
        XCTAssertTrue(h.coordinator.failures.isEmpty, "un-ticked: its error goes with it")

        await selectFailing(h, "bad", loads: loads)?.value
        XCTAssertTrue(loads.count == 2 && h.coordinator.failures.count == 1, "ticked again: a real retry")
    }

    func testPruningKeepsTickedAssetsAndOtherRolesAndProjects() async throws {
        let h = harness()
        let loads = LoadCounter()
        await selectFailing(h, "still-ticked", loads: loads)?.value
        await selectFailing(h, "as-visual", role: .visual, itemID: "item-1", loads: loads)?.value
        XCTAssertEqual(h.coordinator.failures.count, 2)
        h.coordinator.reportFailure(projectID: UUID(), role: .clip, filename: "elsewhere.mov", message: "other project")
        h.coordinator.reportFailure(projectID: h.projectID, role: .clip, filename: "Selected item", message: "no asset key")

        h.coordinator.pruneSelectionFailures(projectID: h.projectID, role: .clip, itemID: nil, chosen: ["still-ticked"])

        XCTAssertEqual(h.coordinator.failures.count, 4, "still ticked, other role, other project and keyless lines all stay")
    }

    func testFailuresWithoutAnAssetKeyStillDedupeByIDOnly() {
        let h = harness()
        let id = UUID()
        h.coordinator.reportFailure(id: id, projectID: h.projectID, role: .clip, filename: "a", message: "one")
        h.coordinator.reportFailure(id: id, projectID: h.projectID, role: .clip, filename: "a", message: "two")
        h.coordinator.reportFailure(projectID: h.projectID, role: .clip, filename: "b", message: "three")

        XCTAssertEqual(h.coordinator.failures.map(\.message), ["two", "three"])
    }

    private func seedLedger(key: String, projectID: UUID, _ entries: PhotoSelectionEntry...) throws {
        var selection = ProjectPhotoSelection()
        for entry in entries {
            selection.entries[ProjectPhotoSelection.key(role: entry.role, itemID: entry.itemID, assetIdentifier: entry.assetIdentifier)] = entry
        }
        UserDefaults.standard.set(try JSONEncoder().encode([projectID.uuidString: selection]), forKey: "\(key).photo-selection")
    }
}

// MARK: Item 24: "Move to Overlays" on a Footage clip that is still uploading (review of #2112)

/// A server for one project: reserves `clip-1`, attaches it, and removes it only while it is attached (409 otherwise,
/// like `remove_media`). PUTs finish at once unless `holdPut`.
@MainActor private final class FootageMoveServer {
    let projectID: UUID
    private(set) var attached: Set<String> = []
    private(set) var removed: [String] = []
    var holdPut = false

    init(projectID: UUID) {
        self.projectID = projectID
        UploadRetryProtocol.handler = { [weak self] transport in
            guard let self else { return }
            let request = transport.request
            let path = request.url?.path ?? ""
            if request.httpMethod == "PUT" {
                if !self.holdPut { transport.finish(200, Data()) }
                return
            }
            if path.hasSuffix("/upload-urls") { transport.finish(200, reservationResponse); return }
            if path.hasSuffix("/media") {
                self.attached.insert("clip-1")
                transport.finish(200, self.thread())
                return
            }
            if path.hasSuffix("/actions") {
                let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(request))) as? [String: Any]
                let requested = (body?["payload"] as? [String: Any])?["media_id"] as? String
                guard let mediaID = requested, self.attached.remove(mediaID) != nil else {
                    transport.finish(409, Data(#"{"detail":"That media is no longer attached"}"#.utf8))
                    return
                }
                self.removed.append(mediaID)
                transport.finish(200, self.thread())
                return
            }
            transport.finish(200, self.thread())   // GET creation-threads/{id}
        }
    }

    func thread() -> Data {
        let media = attached.sorted().map { #"{"media_id":"\#($0)","filename":"Screen Recording.mov","kind":"video"}"# }.joined(separator: ",")
        return Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":1,"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[\#(media)]}}"#.utf8)
    }
}

/// A server for one project's attach chain (review of 100b8b5). Thread reads, attaches and `remove_media` are named
/// "read", "attach <media id>" and "remove <media id>", so a test can hold the next request of a name, see it arrive,
/// and answer it when it chooses, or have it answered 503 (a busy server) once. Every request's name is logged in
/// arrival order; attaches the server took are kept in order; `remove_media` succeeds only for attached media (409
/// otherwise, like the real route). Like the real route, an attach must name the current `revision` (409 otherwise),
/// and every change bumps it.
@MainActor private final class AttachChainServer {
    let projectID: UUID
    var revision = 1
    /// How many of the next project reads are followed by someone else's change, so the revision just read is stale.
    var movesAfterReads = 0
    private(set) var requests: [String] = []
    private(set) var attaches: [String] = []
    private(set) var removed: [String] = []
    private(set) var attached: Set<String> = []
    private var busy: Set<String> = []
    private var holds: [String: XCTestExpectation] = [:]
    private var held: [String: (transport: UploadRetryProtocol, mediaID: String?, expectedRevision: Int?)] = [:]

    init(projectID: UUID) {
        self.projectID = projectID
        UploadRetryProtocol.handler = { [weak self] transport in
            guard let self else { return }
            let request = AttachChainServer.describe(transport.request)
            self.requests.append(request.name)
            if self.busy.remove(request.name) != nil {
                transport.finish(503, Data(#"{"detail":"The server is busy"}"#.utf8))
                return
            }
            if let reached = self.holds.removeValue(forKey: request.name) {
                self.held[request.name] = (transport: transport, mediaID: request.mediaID, expectedRevision: request.expectedRevision)
                reached.fulfill()
                return
            }
            self.answer(transport, name: request.name, mediaID: request.mediaID, expectedRevision: request.expectedRevision)
        }
    }

    /// The next request called `name` waits for `release(name)`; `reached` is fulfilled when it arrives.
    func hold(_ name: String, reached: XCTestExpectation) { holds[name] = reached }

    /// The next request called `name` is answered 503, so the client backs off and tries again.
    func answerBusy(_ name: String) { busy.insert(name) }

    func release(_ name: String) {
        guard let request = held.removeValue(forKey: name) else {
            XCTFail("no request is held as \(name)")
            return
        }
        answer(request.transport, name: name, mediaID: request.mediaID, expectedRevision: request.expectedRevision)
    }

    private func answer(_ transport: UploadRetryProtocol, name: String, mediaID: String?, expectedRevision: Int?) {
        if name.hasPrefix("attach "), let mediaID {
            guard expectedRevision == revision else {
                transport.finish(409, Data(#"{"detail":"Creation thread changed"}"#.utf8))
                return
            }
            attaches.append(mediaID)
            attached.insert(mediaID)
            revision += 1
        } else if name.hasPrefix("remove ") {
            guard let mediaID, attached.remove(mediaID) != nil else {
                transport.finish(409, Data(#"{"detail":"That media is no longer attached"}"#.utf8))
                return
            }
            removed.append(mediaID)
            revision += 1
        }
        transport.finish(200, thread())
        if name == "read", movesAfterReads > 0 {
            movesAfterReads -= 1
            revision += 1
        }
    }

    private func thread() -> Data {
        let media = attached.sorted().map { #"{"media_id":"\#($0)","filename":"Screen Recording.mov","kind":"video"}"# }.joined(separator: ",")
        return Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":\#(revision),"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[\#(media)]}}"#.utf8)
    }

    /// The body is a stream that reads once, so the media id is taken here and kept with a held request.
    private static func describe(_ request: URLRequest) -> (name: String, mediaID: String?, expectedRevision: Int?) {
        let path = request.url?.path ?? ""
        if path.hasSuffix("/media") {
            let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(request))) as? [String: Any]
            let mediaID = (body?["media"] as? [[String: Any]])?.first?["media_id"] as? String
            return ("attach \(mediaID ?? "?")", mediaID, body?["expected_revision"] as? Int)
        }
        if path.hasSuffix("/actions") {
            let body = (try? JSONSerialization.jsonObject(with: NativeEditorTestSupport.bodyData(request))) as? [String: Any]
            let mediaID = (body?["payload"] as? [String: Any])?["media_id"] as? String
            return ("remove \(mediaID ?? "?")", mediaID, nil)
        }
        if request.httpMethod == "GET", path.contains("creation-threads") { return ("read", nil, nil) }
        return ("\(request.httpMethod ?? "?") \(path)", nil, nil)
    }
}

/// What `withdraw` or `deselect` returned, once it has returned.
@MainActor private final class OutcomeBox { var outcome: DeselectOutcome? }

/// Stands in for the coordinator's `backoffSleep`: a busy server's wait is held until `release()`, and `entered` is
/// fulfilled when a wait starts. No time passes, so a test decides exactly what happens during the backoff.
@MainActor private final class BackoffGate {
    private(set) var waits = 0
    var entered: XCTestExpectation?
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        waits += 1
        await withCheckedContinuation { continuation in
            waiting.append(continuation)
            entered?.fulfill()
        }
    }

    func release() {
        let saved = waiting
        waiting.removeAll()
        for waiter in saved { waiter.resume() }
    }
}

/// The move copies the clip and starts its overlay before it takes the clip out of Footage, so a Files clip (no Photos
/// ledger entry) that was still uploading can finish and attach in between. Ways it can fail, each checked below or by
/// the code it mirrors (`deselect`): the attach lands first and the clip stays in Footage with no warning (the review's
/// finding: `cancel(recordID:)` finds no record and returns); an upload still sending is not cancelled; a clip that left
/// without attaching gets a removal the server refuses (a false "Remove it from Footage"); the attach is in flight and
/// is cancelled under it (waits on the attach chain, as `deselect` does). Review of 100b8b5: the clip's own attach joins
/// the chain behind another one after `withdraw` started waiting, passes its first check when that one lands and is
/// still reading the project when `withdraw` resumes, so `withdraw` cancels it and says `.cancelledUpload` while the
/// attach carries on into Footage; and, more generally, an attach whose clip was cancelled during one of its waits
/// (place lookup, project read, a busy server's backoff) attaches it anyway. Review of 2a5fc19: the move's Photos path
/// (`deselect`) still waits on one captured attach link, so it cancels a clip whose attach was answered 429/503 and is
/// backing off, says `.cancelledUpload` (which the move accepts as done), and the retry after the backoff attaches it;
/// and that retry posts without checking the record, whoever cancelled it.
extension BackgroundUploadRetryTests {
    private func footageMove(holdPut: Bool) async throws -> (BackgroundUploadCoordinator, FootageMoveServer, UploadRecoveryRecord) {
        let key = "kria.test.move-to-overlays.\(UUID().uuidString)"
        let projectID = UUID()
        let source = FileManager.default.temporaryDirectory.appending(path: "Screen Recording \(UUID().uuidString).mov")
        try Data("a screen recording".utf8).write(to: source)
        let project = BackgroundUploadCoordinator.projectDirectory(projectID).root
        addTeardownBlock {
            for suffix in ["", ".preparing", ".photo-selection"] { UserDefaults.standard.removeObject(forKey: key + suffix) }
            try? FileManager.default.removeItem(at: source)
            try? FileManager.default.removeItem(at: project)
        }
        let server = FootageMoveServer(projectID: projectID)
        server.holdPut = holdPut
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
        let accepted = await coordinator.enqueue(fileURL: source, projectID: projectID, source: .files, consentGiven: true, purpose: .cloudRenderSource, role: .clip)
        XCTAssertTrue(accepted)
        let record = try XCTUnwrap(coordinator.records.first)
        return (coordinator, server, record)
    }

    func testMovingAFilesClipThatFinishedUploadingMeanwhileTakesItOutOfFootage() async throws {
        let (coordinator, server, record) = try await footageMove(holdPut: false)
        // While the overlay copy is made, the upload finishes and Footage attaches the clip. Background URLSession's
        // completion can take seconds on a busy CI simulator, so poll for the attach.
        for _ in 0..<400 where !coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        XCTAssertTrue(coordinator.records.isEmpty, "the upload finished and attached")
        XCTAssertEqual(server.attached, ["clip-1"])
        // What the move did before this fix: no record any more, so nothing happened and no warning was shown.
        await coordinator.cancel(recordID: record.id)
        XCTAssertEqual(server.attached, ["clip-1"], "a plain cancel leaves the attached clip in Footage")

        let outcome = await coordinator.withdraw(recordID: record.id, mediaID: record.mediaID, projectID: record.projectID)

        XCTAssertEqual(outcome, .detached)
        XCTAssertEqual(server.removed, ["clip-1"], "taken out of Footage: the file ends in Overlays only")
        XCTAssertTrue(server.attached.isEmpty)
    }

    func testMovingAFilesClipStillUploadingCancelsTheUpload() async throws {
        let (coordinator, server, record) = try await footageMove(holdPut: true)

        let outcome = await coordinator.withdraw(recordID: record.id, mediaID: record.mediaID, projectID: record.projectID)

        XCTAssertEqual(outcome, .cancelledUpload)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(server.attached.isEmpty, "a cancelled upload never attaches")
        XCTAssertTrue(server.removed.isEmpty)
    }

    func testMovingAClipThatLeftWithoutAttachingSendsNoRemoval() async throws {
        let (coordinator, server, record) = try await footageMove(holdPut: true)
        await coordinator.cancel(recordID: record.id)   // gone some other way, never attached

        let outcome = await coordinator.withdraw(recordID: record.id, mediaID: record.mediaID, projectID: record.projectID)

        XCTAssertEqual(outcome, .discarded, "nothing is in Footage, so no warning")
        XCTAssertTrue(server.removed.isEmpty)
    }

    /// A Footage clip whose bytes already reached storage and whose attach has not run yet: what a relaunch restores,
    /// or an attach that failed and waits for Retry. Its attach goes through the same `attach` an upload's completion uses.
    private func storedClip(projectID: UUID, mediaID: String, taskIdentifier: Int) throws -> UploadRecoveryRecord {
        let file = FileManager.default.temporaryDirectory.appending(path: "Screen Recording \(UUID().uuidString).mov")
        try Data("a screen recording".utf8).write(to: file)
        addTeardownBlock { try? FileManager.default.removeItem(at: file) }
        return UploadRecoveryRecord(
            id: UUID(), projectID: projectID, localFilePath: file.path, filename: file.lastPathComponent,
            source: .files, purpose: .cloudRenderSource, mediaID: mediaID, gcsPath: "users/u/\(mediaID).mov",
            contentType: "video/quicktime", uploadCompleted: true, taskIdentifier: taskIdentifier, retryCount: 0
        )
    }

    /// KRI-1752 (I37): a take-length background stays "in progress" after it is registered until the server says it is
    /// ready, so Create cannot start a render that would drop it. Other uploads of the project are not blocked by it.
    func testAHeldVisualStaysInProgressUntilTheServerSaysItIsReady() async throws {
        let projectID = UUID()
        let file = FileManager.default.temporaryDirectory.appending(path: "background-\(UUID().uuidString).mp4")
        try Data("a baked background".utf8).write(to: file)
        addTeardownBlock { try? FileManager.default.removeItem(at: file) }
        let background = UploadRecoveryRecord(
            id: UUID(), projectID: projectID, localFilePath: file.path, filename: file.lastPathComponent,
            source: .files, purpose: .cloudRenderSource, mediaID: "", gcsPath: "users/u/background.mp4",
            contentType: "video/mp4", uploadCompleted: true, taskIdentifier: 993, retryCount: 0,
            mediaRole: .visual, itemID: "item", visualReservationID: "visual-1"
        )
        let clip = try storedClip(projectID: projectID, mediaID: "clip-after", taskIdentifier: 994)
        let coordinator = try attachChainCoordinator([background, clip], projectID: projectID)
        coordinator.readyPollInterval = .milliseconds(20)
        var status = "queued"
        var polls = 0
        UploadRetryProtocol.handler = { transport in
            let path = transport.request.url?.path ?? ""
            let visual = #"{"id":"visual-1","kind":"video","status":"\#(status)"}"#
            if path.hasSuffix("/assets") {
                if transport.request.httpMethod == "GET" {
                    polls += 1
                    transport.finish(200, Data(#"{"assets":[\#(visual)],"max_assets":100}"#.utf8))
                } else {
                    transport.finish(200, Data(visual.utf8))
                }
            } else {
                transport.finish(200, Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":1,"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[]}}"#.utf8))
            }
        }
        coordinator.holdUntilReady(recordID: background.id)

        await coordinator.retryAttachment(recordID: background.id)
        XCTAssertTrue(coordinator.records.contains { $0.id == background.id }, "registered but not ready: still in progress")
        await coordinator.retryAttachment(recordID: clip.id)
        XCTAssertFalse(coordinator.records.contains { $0.id == clip.id }, "the next upload does not wait for the analysis")
        status = "analyzing"
        for _ in 0..<300 where polls < 3 { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertGreaterThanOrEqual(polls, 3)
        XCTAssertTrue(coordinator.records.contains { $0.id == background.id })

        status = "ready"
        for _ in 0..<300 where !coordinator.records.isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(coordinator.records.isEmpty, "released once ready")
    }

    /// `ledger`: Photos picks, as the picker's ledger holds them (a Photos clip in Footage is un-chosen with `deselect`).
    private func attachChainCoordinator(_ records: [UploadRecoveryRecord], projectID: UUID, ledger: [PhotoSelectionEntry] = []) throws -> BackgroundUploadCoordinator {
        let key = "kria.test.attach-chain.\(UUID().uuidString)"
        UserDefaults.standard.set(try JSONEncoder().encode(records), forKey: key)
        if !ledger.isEmpty {
            var selection = ProjectPhotoSelection()
            for entry in ledger {
                selection.entries[ProjectPhotoSelection.key(role: entry.role, itemID: entry.itemID, assetIdentifier: entry.assetIdentifier)] = entry
            }
            UserDefaults.standard.set(try JSONEncoder().encode([projectID.uuidString: selection]), forKey: "\(key).photo-selection")
        }
        let project = BackgroundUploadCoordinator.projectDirectory(projectID).root
        addTeardownBlock {
            for suffix in ["", ".preparing", ".photo-selection"] { UserDefaults.standard.removeObject(forKey: key + suffix) }
            try? FileManager.default.removeItem(at: project)
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        return BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
    }

    /// Review of 100b8b5, the interleaving the three tests above do not pin. Attach A is running for the project and
    /// clip B's bytes already reached storage. The move withdraws B: `withdraw` waits on the attach chain as it is then
    /// (A alone). B's attach joins the chain behind A afterwards; when A lands, B passes its first check and suspends in
    /// its project read. `withdraw` then found the record, cancelled it and returned `.cancelledUpload`, and B went on to
    /// attach: the file in Footage and in Overlays. No sleeps: every step waits on the server seeing a request, or on a
    /// task fulfilling an expectation in the same main-actor turn that it reaches its first wait.
    func testMovingAClipWhoseAttachQueuedBehindAnotherWaitsForItInsteadOfReportingItCancelled() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        let a = try storedClip(projectID: projectID, mediaID: "clip-a", taskIdentifier: 991)
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([a, b], projectID: projectID)

        // Hold A: its attach reaches the server and waits there.
        let aAttaching = expectation(description: "A's attach reached the server")
        server.hold("attach clip-a", reached: aAttaching)
        let attachA = Task { await coordinator.retryAttachment(recordID: a.id) }
        await fulfillment(of: [aAttaching], timeout: 10)

        // The move withdraws B. Its bytes are in storage, so `withdraw` waits on the attach chain, which is A's alone.
        let withdrawing = expectation(description: "withdraw is waiting on the attach chain")
        let decided = OutcomeBox()
        let withdrawal = Task { () -> DeselectOutcome in
            withdrawing.fulfill()
            let outcome = await coordinator.withdraw(recordID: b.id, mediaID: b.mediaID, projectID: projectID)
            decided.outcome = outcome
            return outcome
        }
        await fulfillment(of: [withdrawing], timeout: 10)

        // B's attach joins the chain behind A (`attach` links it before its first wait). Its post will be held.
        let bPosting = expectation(description: "B passed its checks and its attach reached the server")
        server.hold("attach clip-b", reached: bPosting)
        let queued = expectation(description: "B's attach is queued behind A")
        let attachB = Task {
            queued.fulfill()
            await coordinator.retryAttachment(recordID: b.id)
        }
        await fulfillment(of: [queued], timeout: 10)

        // A lands. B passes its checks and waits on its own post.
        server.release("attach clip-a")
        await fulfillment(of: [bPosting], timeout: 10)
        XCTAssertNil(decided.outcome, "withdraw must not decide while B's attach is still running")

        // Release B's I/O: B attaches, and only then does `withdraw` decide.
        server.release("attach clip-b")
        let outcome = await withdrawal.value
        await attachB.value
        await attachA.value

        XCTAssertEqual(outcome, .detached, "B attached, so it is taken out of Footage; never `.cancelledUpload`")
        XCTAssertEqual(server.attaches, ["clip-a", "clip-b"])
        XCTAssertEqual(server.removed, ["clip-b"], "the file ends in Overlays only")
        XCTAssertEqual(server.attached, ["clip-a"])
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    /// The same gap at its source: an attach whose clip was cancelled while it read the project (or looked up the place,
    /// or backed off a busy server) carried on and attached it. It must re-check after every wait before the attach call.
    func testAClipCancelledWhileItsAttachReadsTheProjectIsNeverAttached() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([b], projectID: projectID)
        let reading = expectation(description: "the attach passed its first check and is reading the project")
        server.hold("read", reached: reading)
        let attaching = Task { await coordinator.retryAttachment(recordID: b.id) }
        await fulfillment(of: [reading], timeout: 10)

        await coordinator.cancel(recordID: b.id)
        server.release("read")
        await attaching.value

        XCTAssertTrue(server.attaches.isEmpty, "a cancelled clip never reaches Footage")
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty, "a cancelled clip is not reported as a failed upload")
    }

    /// Review of 2a5fc19: the move's Photos path (`deselect`, as `removeFromFootage` calls it for a Photos clip) still
    /// waited on the one attach link it saw. Attach A is running and Photos clip B's bytes already reached storage:
    /// `deselect` waits on A, and B's attach joins the chain behind it. When A lands, B posts, the server answers 503,
    /// and B backs off. `deselect` could cancel the record in that wait and return `.cancelledUpload` (which the move
    /// accepts), and B's retry after the backoff attached it to Footage. The backoff is a gate: no time passes.
    func testMovingAPhotosClipWhoseAttachBacksOffWaitsForItAndTakesItOutOfFootage() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        let a = try storedClip(projectID: projectID, mediaID: "clip-a", taskIdentifier: 991)
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([a, b], projectID: projectID, ledger: [
            PhotoSelectionEntry(assetIdentifier: "photo-b", recordID: b.id, mediaID: nil, role: .clip, itemID: nil, boundAt: nil),
        ])
        let backoff = BackoffGate()
        defer { backoff.release() }
        coordinator.transientRetryPolicy.jitter = { 0 }
        coordinator.backoffSleep = { _ in await backoff.wait() }

        // Hold A: its attach reaches the server and waits there.
        let aAttaching = expectation(description: "A's attach reached the server")
        server.hold("attach clip-a", reached: aAttaching)
        let attachA = Task { await coordinator.retryAttachment(recordID: a.id) }
        await fulfillment(of: [aAttaching], timeout: 10)

        // The move un-chooses B. Its bytes are in storage, so `deselect` waits on the attach chain, which is A's alone.
        let deselecting = expectation(description: "deselect is waiting on the attach chain")
        let decided = OutcomeBox()
        let deselection = Task { () -> DeselectOutcome in
            deselecting.fulfill()
            let outcome = await coordinator.deselect(assetIdentifier: "photo-b", projectID: projectID, role: .clip, itemID: nil)
            decided.outcome = outcome
            return outcome
        }
        await fulfillment(of: [deselecting], timeout: 10)

        // B's attach joins the chain behind A. The server answers its first post 503, so it will back off.
        server.answerBusy("attach clip-b")
        let backingOff = expectation(description: "B's attach was answered 503 and is backing off")
        backoff.entered = backingOff
        let queued = expectation(description: "B's attach is queued behind A")
        let attachB = Task {
            queued.fulfill()
            await coordinator.retryAttachment(recordID: b.id)
        }
        await fulfillment(of: [queued], timeout: 10)

        // A lands. B passes its checks, posts, is refused as busy and waits.
        server.release("attach clip-a")
        await fulfillment(of: [backingOff], timeout: 10)
        XCTAssertNil(decided.outcome, "deselect must not decide while B's attach is backing off")
        XCTAssertEqual(server.attaches, ["clip-a"])

        // The backoff ends: B's retry posts and attaches, and only then does `deselect` decide.
        backoff.release()
        let outcome = await deselection.value
        await attachB.value
        await attachA.value

        XCTAssertEqual(outcome, .detached, "B attached on its retry, so it is taken out of Footage; never `.cancelledUpload`")
        XCTAssertEqual(server.requests.filter { $0 == "attach clip-b" }.count, 2, "the post answered 503, then the retry")
        XCTAssertEqual(server.attaches, ["clip-a", "clip-b"])
        XCTAssertEqual(server.removed, ["clip-b"], "the file ends in Overlays only")
        XCTAssertEqual(server.attached, ["clip-a"])
        XCTAssertEqual(backoff.waits, 1)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertNil(coordinator.photoSelections[projectID.uuidString], "the Photos pick is released")
    }

    /// The same gap at its source: an attach whose clip was cancelled while it backed off a busy server (429/503) tried
    /// again when the wait ended, and that post attached the clip to Footage. Every post must check the record first.
    func testAClipCancelledWhileItsAttachBacksOffIsNeverPostedAgain() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([b], projectID: projectID, ledger: [
            PhotoSelectionEntry(assetIdentifier: "photo-b", recordID: b.id, mediaID: nil, role: .clip, itemID: nil, boundAt: nil),
        ])
        let backoff = BackoffGate()
        defer { backoff.release() }
        coordinator.transientRetryPolicy.jitter = { 0 }
        coordinator.backoffSleep = { _ in await backoff.wait() }
        server.answerBusy("attach clip-b")
        let backingOff = expectation(description: "the attach was answered 503 and is backing off")
        backoff.entered = backingOff
        let attaching = Task { await coordinator.retryAttachment(recordID: b.id) }
        await fulfillment(of: [backingOff], timeout: 10)

        await coordinator.cancel(recordID: b.id)
        backoff.release()
        await attaching.value

        XCTAssertEqual(server.requests.filter { $0.hasPrefix("attach ") }, ["attach clip-b"], "only the post answered 503; none after the cancel")
        XCTAssertTrue(server.attaches.isEmpty, "a cancelled clip never reaches Footage")
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty, "a cancelled clip is not reported as a failed upload")
        XCTAssertNil(coordinator.photoSelections[projectID.uuidString], "cancelling released the Photos pick")
    }
}

// MARK: A picture the caller draws (KRI-1764)

/// A Talk to Camera take filmed in front of a background shows the speaker over that background on its upload card, drawn
/// by the camera's code, never a frame of the raw take. Ways it can go wrong: the queue writes the file's own frame (from
/// the take or its staged copy) before, after or instead of the drawn picture; a picture that can't be made falls back to
/// the raw frame; a relaunch mid-preparation forgets that the picture is drawn and writes the raw frame; a picture that
/// finishes after the upload was cancelled leaves a thumbnail behind; an upload with no drawn picture loses its own frame.
extension BackgroundUploadRetryTests {
    private func takeFile() throws -> URL {
        let file = FileManager.default.temporaryDirectory.appending(path: "take-\(UUID().uuidString).mov")
        try Data(contentsOf: XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))).write(to: file)
        addTeardownBlock { try? FileManager.default.removeItem(at: file) }
        return file
    }

    private func enqueueTake(_ h: SelectionHarness, id: UUID, drawnPreview: (@Sendable () async -> Data?)?) async throws -> Bool {
        await h.coordinator.enqueue(fileURL: try takeFile(), projectID: h.projectID, source: .files, consentGiven: true,
                                    purpose: .cloudRenderSource, role: .clip, recordID: id, drawnPreview: drawnPreview)
    }

    private func hasThumbnail(_ id: UUID) -> Bool { FileManager.default.fileExists(atPath: CreationMediaPreview.url(recordID: id).path) }

    func testATakeWithADrawnPictureShowsOnlyThatPictureWhileItUploads() async throws {
        let h = harness()
        let id = UUID()
        let drawn = Data("the speaker over the background".utf8)

        let accepted = try await enqueueTake(h, id: id, drawnPreview: { drawn })
        await h.coordinator.finishEarlyPreviewForTesting(recordID: id)

        XCTAssertTrue(accepted)
        XCTAssertTrue(h.coordinator.records.contains { $0.id == id }, "the take is still uploading")
        XCTAssertEqual(try Data(contentsOf: CreationMediaPreview.url(recordID: id)), drawn, "its card shows the drawn picture, not a frame of the take")
        XCTAssertGreaterThan(h.coordinator.previewVersion, 0, "and the card is told to read it")
        await h.coordinator.cancel(recordID: id)
        XCTAssertFalse(hasThumbnail(id), "cancelling the upload removes it")
    }

    func testADrawnPictureThatCantBeMadeLeavesThePlaceholderNotTheRawFrame() async throws {
        let h = harness()
        let id = UUID()

        let accepted = try await enqueueTake(h, id: id, drawnPreview: { nil })
        await h.coordinator.finishEarlyPreviewForTesting(recordID: id)

        XCTAssertTrue(accepted, "the upload itself goes on")
        XCTAssertFalse(hasThumbnail(id), "no picture: the card keeps its neutral placeholder, never the raw camera frame")
        await h.coordinator.cancel(recordID: id)
    }

    /// The negative control for the two above: the same take with no drawn picture gets a frame of its own file.
    func testATakeWithoutADrawnPictureStillShowsItsOwnFrame() async throws {
        let h = harness()
        let id = UUID()

        let accepted = try await enqueueTake(h, id: id, drawnPreview: nil)
        await h.coordinator.finishEarlyPreviewForTesting(recordID: id)

        XCTAssertTrue(accepted)
        XCTAssertNotNil(UIImage(contentsOfFile: CreationMediaPreview.url(recordID: id).path), "a frame of the take, as before")
        await h.coordinator.cancel(recordID: id)
    }

    func testAPictureFinishedAfterTheUploadWasCancelledLeavesNoThumbnail() async throws {
        let h = harness()
        let id = UUID()
        let gate = DrawGate()

        let accepted = try await enqueueTake(h, id: id, drawnPreview: { await gate.wait(); return Data("late".utf8) })
        XCTAssertTrue(accepted)
        await h.coordinator.cancel(recordID: id)
        gate.open()
        await h.coordinator.finishEarlyPreviewForTesting(recordID: id)

        XCTAssertFalse(hasThumbnail(id), "a cancelled take's card is gone; a late picture must not bring a thumbnail back")
    }

    func testTheDrawnPictureIsRememberedForARelaunchMidPreparation() async throws {
        let key = "kria.test.select.\(UUID().uuidString)"
        let h = harness(key: key, answerImmediately: false)
        let id = UUID()

        let enqueue = Task { try await enqueueTake(h, id: id, drawnPreview: { nil }) }
        let reserving = await waitUntil { h.received == 1 }
        XCTAssertTrue(reserving, "staged and waiting on its reservation")
        XCTAssertEqual(persistedPreparing(key).first { $0.id == id }?.drawnPreview, true, "a relaunch now would know the picture is drawn")

        h.answerPending(1)
        _ = try await enqueue.value
        await h.coordinator.cancel(recordID: id)
    }

    /// The resumed half of the relaunch: the take's staged copy is prepared again, and only an upload whose picture is not
    /// drawn gets a frame of it. Run with and without the flag, so the check would catch a resume that writes the frame.
    func testAResumedTakeWithADrawnPictureNeverGetsTheRawFrame() async throws {
        for drawn in [true, false] {
            let key = "kria.test.preparing.\(UUID().uuidString)"
            let projectID = UUID()
            var entry = PreparingUpload(id: UUID(), projectID: projectID, localFilePath: try takeFile().path, filename: "take.mov",
                                        source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil,
                                        lastHeartbeatAt: Date().addingTimeInterval(-120), launchToken: UUID())
            if drawn { entry.drawnPreview = true }
            UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
            defer {
                UserDefaults.standard.removeObject(forKey: "\(key).preparing")
                CreationMediaPreview.discard(recordID: entry.id)
                try? FileManager.default.removeItem(at: BackgroundUploadCoordinator.projectDirectory(projectID).root)
            }
            let configuration = UploadRetryProtocol.configuration()
            UploadRetryProtocol.handler = { $0.finish(500, Data()) }   // a transient failure: the staged take stays for later
            let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
            let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)

            for task in coordinator.recoverInterruptedPreparations() { await task.value }
            await coordinator.finishEarlyPreviewForTesting(recordID: entry.id)

            XCTAssertEqual(hasThumbnail(entry.id), !drawn, drawn ? "a drawn picture is never replaced by the raw frame" : "an ordinary upload gets its frame back")
        }
    }

    func testAnEntrySavedByAnOlderBuildIsNotADrawnPicture() throws {
        let entry = PreparingUpload(id: UUID(), projectID: UUID(), localFilePath: "/tmp/x.mov", filename: "x.mov", source: .files,
                                    purpose: .analysisProxy, role: .clip, itemID: nil, launchToken: UUID())
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(entry)) as? [String: Any]
        XCTAssertNil(json?["drawnPreview"], "an ordinary upload saves no flag")
        XCTAssertNil(try JSONDecoder().decode(PreparingUpload.self, from: JSONEncoder().encode(entry)).drawnPreview)
    }
}

// MARK: A slow upload of a take (KRI-1764 review)

/// Review ask: reproduce a slow upload with a photo and with a video background and confirm the card never flashes raw
/// footage; check that waiting for the picture doesn't delay ordinary uploads. Failure modes 11-15 in
/// `docs/reviews/kri-1764-upload-card-look.md`, written before this code. A slow connection is the upload request held
/// open at the server; the picture is drawn by the real `TalkingTakeLook` from synthetic movies, with a fixed speaker mask
/// in place of Vision; the card is the file it reads, looked at every time it is told to re-read (`previewVersion`).
extension BackgroundUploadRetryTests {
    private enum Backdrop { case photo, video, noBackground }

    /// A portrait take of a speaker (red, top half) in front of the room (blue, bottom half), filmed over `backdrop`. It
    /// lives where camera takes do (app-owned, not tmp), so staging links it instead of moving it away from the drawing.
    private func filmedTake(_ backdrop: Backdrop) async throws -> (take: URL, look: TalkingTakeLook.Source?, background: TalkingLookFixture.RGB) {
        let folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appending(path: "KriaTestTakes-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: folder) }
        let take = try await TalkingLookFixture.movie(in: folder, width: 96, height: 160) { _, y, _, h in y < h / 2 ? .red : .blue }
        switch backdrop {
        case .photo:
            let photo = try TalkingLookFixture.png(in: folder, width: 36, height: 64) { _, _, _, _ in .green }
            return (take, TalkingTakeLook.Source(take: take, background: photo, kind: .image), .green)
        case .video:
            let video = try await TalkingLookFixture.movie(in: folder, width: 96, height: 160) { _, _, _, _ in .magenta }
            return (take, TalkingTakeLook.Source(take: take, background: video, kind: .video), .magenta)
        case .noBackground:
            return (take, nil, .green)
        }
    }

    private func takeCoordinator(_ server: SlowTakeServer) -> BackgroundUploadCoordinator {
        let key = "kria.test.take-card.\(UUID().uuidString)"
        let project = BackgroundUploadCoordinator.projectDirectory(server.projectID).root
        addTeardownBlock {
            for suffix in ["", ".preparing", ".photo-selection"] { UserDefaults.standard.removeObject(forKey: key + suffix) }
            try? FileManager.default.removeItem(at: project)
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        return BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion())
    }

    private func useTake(_ file: URL, on coordinator: BackgroundUploadCoordinator, projectID: UUID, id: UUID,
                         drawnPreview: (@Sendable () async -> Data?)?) async -> Bool {
        await coordinator.enqueue(fileURL: file, projectID: projectID, source: .files, consentGiven: true,
                                  purpose: .cloudRenderSource, role: .clip, recordID: id, drawnPreview: drawnPreview)
    }

    private func forgetPoster() { try? FileManager.default.removeItem(at: CreationMediaPreview.url(mediaID: SlowTakeServer.mediaID)) }

    /// Use take over a connection slow enough that the bytes are still going up while the card is looked at, then the
    /// upload finishes and the clip attaches. Returns the row's look mid-upload, the clip's poster, and every look the card
    /// had in between.
    private func slowUpload(_ backdrop: Backdrop) async throws -> (midUpload: CardLook, poster: CardLook, all: [CardLook]) {
        let filmed = try await filmedTake(backdrop)
        let server = SlowTakeServer(projectID: UUID())
        let coordinator = takeCoordinator(server)
        let id = UUID()
        forgetPoster()
        let watcher = CardWatcher(coordinator, recordID: id, background: filmed.background)
        defer {
            watcher.stop()
            CreationMediaPreview.discard(recordID: id)
            forgetPoster()
        }
        var drawn: (@Sendable () async -> Data?)?
        if let look = filmed.look {
            // The camera's own drawing (`CreationAttachments.recordedLook`), the speaker being the top half of the frame.
            drawn = { await TalkingTakeLook.jpegData(look, segmenter: FixedSegmenter { _, y, _, h in y < h / 2 ? 255 : 0 }) }
        }

        let accepted = await useTake(filmed.take, on: coordinator, projectID: server.projectID, id: id, drawnPreview: drawn)
        XCTAssertTrue(accepted)
        let uploading = await waitUntil(timeout: .seconds(30)) { !server.heldUploads.isEmpty }
        XCTAssertTrue(uploading, "the take's bytes are on their way, held at the server")
        await coordinator.finishEarlyPreviewForTesting(recordID: id)
        XCTAssertTrue(coordinator.records.contains { $0.id == id }, "still uploading while the card is looked at")
        let midUpload = CardLook(CreationMediaPreview.url(recordID: id), background: filmed.background)

        server.releaseUploads()
        let attached = await waitUntil(timeout: .seconds(30)) { coordinator.records.isEmpty }
        XCTAssertTrue(attached, "the upload finished and the clip attached")
        XCTAssertEqual(server.attaches, 1)
        let poster = CardLook(CreationMediaPreview.url(mediaID: SlowTakeServer.mediaID), background: filmed.background)
        watcher.look()
        return (midUpload, poster, watcher.seen)
    }

    func testASlowUploadOfATakeOverAPhotoNeverShowsTheRawFrame() async throws {
        let upload = try await slowUpload(.photo)

        XCTAssertEqual(upload.midUpload, .composite, "mid-upload the card shows the speaker over the photo")
        XCTAssertEqual(upload.poster, .composite, "and the attached clip keeps that picture")
        XCTAssertEqual(upload.all.filter { $0 != .placeholder && $0 != .composite }, [], "never the raw frame, at any re-read: \(upload.all)")
    }

    func testASlowUploadOfATakeOverAVideoNeverShowsTheRawFrame() async throws {
        let upload = try await slowUpload(.video)

        XCTAssertEqual(upload.midUpload, .composite, "mid-upload the card shows the speaker over the video's frame")
        XCTAssertEqual(upload.poster, .composite, "and the attached clip keeps that picture")
        XCTAssertEqual(upload.all.filter { $0 != .placeholder && $0 != .composite }, [], "never the raw frame, at any re-read: \(upload.all)")
    }

    /// The control for the two above: the same slow upload of a take with no background shows its raw frame to the same
    /// watcher, so they could see one.
    func testTheSameSlowUploadOfATakeWithNoBackgroundShowsItsOwnFrame() async throws {
        let upload = try await slowUpload(.noBackground)

        XCTAssertEqual(upload.midUpload, .rawFrame, "an ordinary take's card shows a frame of its own file, as before")
        XCTAssertEqual(upload.poster, .rawFrame)
        XCTAssertTrue(upload.all.contains(.rawFrame), "the watcher sees it: \(upload.all)")
    }

    /// Holding the card's picture must not hold an ordinary upload: a clip with no drawn picture whose own frame is still
    /// being read (a slow decode) finishes uploading and attaches anyway.
    func testAnOrdinaryUploadAttachesWhileItsFrameIsStillBeingRead() async throws {
        let server = SlowTakeServer(projectID: UUID())
        server.holdUploads = false
        let coordinator = takeCoordinator(server)
        let gate = DrawGate()
        coordinator.saveFileFrame = { _, _ in await gate.wait(); return false }
        let id = UUID()
        let file = FileManager.default.temporaryDirectory.appending(path: "clip-\(UUID().uuidString).mov")
        try Data("an ordinary clip".utf8).write(to: file)
        forgetPoster()
        defer { gate.open(); CreationMediaPreview.discard(recordID: id); forgetPoster(); try? FileManager.default.removeItem(at: file) }

        let accepted = await useTake(file, on: coordinator, projectID: server.projectID, id: id, drawnPreview: nil)
        XCTAssertTrue(accepted)
        let attached = await waitUntil(timeout: .seconds(30)) { coordinator.records.isEmpty }

        XCTAssertTrue(attached, "attached while its frame is still being read")
        XCTAssertEqual(server.attaches, 1)
    }

    /// The control for the one above, so it can see a wait: a take whose drawn picture is still being made is uploaded
    /// and posted, then waits for its picture before it leaves the row, and the clip's poster is that picture.
    func testATakeWhoseDrawnPictureIsStillBeingMadeWaitsForItBeforeAttaching() async throws {
        let server = SlowTakeServer(projectID: UUID())
        server.holdUploads = false
        let coordinator = takeCoordinator(server)
        let gate = DrawGate()
        let picture = Data("the speaker over the background".utf8)
        let id = UUID()
        let file = FileManager.default.temporaryDirectory.appending(path: "take-\(UUID().uuidString).mov")
        try Data("a take".utf8).write(to: file)
        forgetPoster()
        defer { gate.open(); CreationMediaPreview.discard(recordID: id); forgetPoster(); try? FileManager.default.removeItem(at: file) }

        let accepted = await useTake(file, on: coordinator, projectID: server.projectID, id: id, drawnPreview: { await gate.wait(); return picture })
        XCTAssertTrue(accepted)
        let posted = await waitUntil(timeout: .seconds(30)) { server.attaches == 1 }
        XCTAssertTrue(posted, "uploaded, and the attach reached the server")
        XCTAssertTrue(coordinator.records.contains { $0.id == id }, "the clip waits for its picture")

        gate.open()
        let attached = await waitUntil(timeout: .seconds(30)) { coordinator.records.isEmpty }
        XCTAssertTrue(attached)
        XCTAssertEqual(try Data(contentsOf: CreationMediaPreview.url(mediaID: SlowTakeServer.mediaID)), picture,
                       "the poster is the drawn picture, not a frame read from the file")
    }
}

/// What an upload card shows. The take is a speaker (red) in front of the room (blue); below the speaker, the drawn
/// picture shows the background instead of the room.
private enum CardLook: Equatable {
    case placeholder, composite, rawFrame, other(String)

    @MainActor init(_ file: URL, background: TalkingLookFixture.RGB) {
        guard let data = try? Data(contentsOf: file) else { self = .placeholder; return }
        guard let image = UIImage(data: data)?.cgImage else { self = .other("not a picture"); return }
        let belowTheSpeaker = TalkingLookFixture.color(of: image, 0.5, 0.8)
        if belowTheSpeaker.isClose(to: .blue) { self = .rawFrame }
        else if belowTheSpeaker.isClose(to: background) { self = .composite }
        else { self = .other(belowTheSpeaker.description) }
    }
}

/// Looks at a take's card every time the coordinator tells cards to re-read their picture (`previewVersion`): the row's
/// picture while it uploads, and the clip's poster once attached. Every write is followed by that signal on the main
/// actor before anything else runs there, so no state the card could show is missed.
@MainActor private final class CardWatcher {
    private let recordID: UUID
    private let background: TalkingLookFixture.RGB
    private(set) var seen: [CardLook] = []
    private var subscription: AnyCancellable?

    init(_ coordinator: BackgroundUploadCoordinator, recordID: UUID, background: TalkingLookFixture.RGB) {
        self.recordID = recordID
        self.background = background
        subscription = coordinator.$previewVersion.sink { [weak self] _ in self?.look() }
    }

    func look() {
        seen.append(CardLook(CreationMediaPreview.url(recordID: recordID), background: background))
        seen.append(CardLook(CreationMediaPreview.url(mediaID: SlowTakeServer.mediaID), background: background))
    }

    func stop() { subscription = nil }
}

/// A server for one take: reserves it, holds every upload (PUT) while `holdUploads` (a slow connection: the bytes are
/// still going up) until `releaseUploads()`, then attaches it.
@MainActor private final class SlowTakeServer {
    static let mediaID = "talk-take"
    let projectID: UUID
    var holdUploads = true
    private(set) var heldUploads: [UploadRetryProtocol] = []
    private(set) var attaches = 0

    init(projectID: UUID) {
        self.projectID = projectID
        UploadRetryProtocol.handler = { [weak self] transport in
            guard let self else { return }
            let path = transport.request.url?.path ?? ""
            if transport.request.httpMethod == "PUT" {
                if self.holdUploads { self.heldUploads.append(transport) } else { transport.finish(200, Data()) }
                return
            }
            if path.hasSuffix("/upload-urls") { transport.finish(200, SlowTakeServer.reservation); return }
            if path.hasSuffix("/media") { self.attaches += 1 }
            transport.finish(200, self.thread())   // the attach, and any read of the project
        }
    }

    func releaseUploads() {
        holdUploads = false
        let held = heldUploads
        heldUploads = []
        for transport in held { transport.finish(200, Data()) }
    }

    private static let reservation = Data(#"[{"media_id":"talk-take","upload_url":"https://uploads.test/put","gcs_path":"users/u/take.mp4","content_type":"video/mp4","upload_headers":{}}]"#.utf8)

    private func thread() -> Data {
        let media = attaches > 0 ? #"{"media_id":"talk-take","filename":"take.mov","kind":"video"}"# : ""
        return Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"draft","revision":1,"runtime_version":2,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[\#(media)]}}"#.utf8)
    }
}

/// Holds a drawn picture until the test opens it.
private final class DrawGate: @unchecked Sendable {
    private let (opened, open_) = AsyncStream<Void>.makeStream()
    func wait() async { for await _ in opened { return } }
    func open() { open_.yield(); open_.finish() }
}

// MARK: Attach without reading the project first (KRI-1674 A5)

/// Ways the attach could go wrong once it stops reading the project first: it posts a revision the server refuses and
/// gives up (the clip is never attached, or shown as failed); it posts the same stale revision twice; the second clip of
/// a pick posts the revision the first one was attached against and is refused; it still reads before every attach.
extension BackgroundUploadRetryTests {
    func testTheSecondClipOfAPickAttachesWithTheRevisionTheFirstAttachReturned() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        let a = try storedClip(projectID: projectID, mediaID: "clip-a", taskIdentifier: 991)
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([a, b], projectID: projectID)

        await coordinator.retryAttachment(recordID: a.id)
        await coordinator.retryAttachment(recordID: b.id)

        XCTAssertEqual(server.requests, ["read", "attach clip-a", "attach clip-b"], "only the first attach, knowing no revision, reads")
        XCTAssertEqual(server.attaches, ["clip-a", "clip-b"])
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty)
    }

    func testAnAttachPostsTheRevisionTheChatAlreadyKnowsWithoutReading() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        server.revision = 4
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([b], projectID: projectID)
        coordinator.knownRevision = { $0 == projectID ? 4 : nil }

        await coordinator.retryAttachment(recordID: b.id)

        XCTAssertEqual(server.requests, ["attach clip-b"])
        XCTAssertEqual(server.attaches, ["clip-b"])
        XCTAssertTrue(coordinator.records.isEmpty)
    }

    /// A stale hint costs one post, not one of the two read attempts every attach had before it trusted hints: the
    /// project can still move between a read and the post that follows it.
    func testAStaleKnownRevisionStillLeavesTwoReadAttempts() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        server.revision = 7   // the project moved on (a turn, a rename) since the chat last read it
        server.movesAfterReads = 1   // and moves once more just after the attach reads it
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([b], projectID: projectID)
        coordinator.knownRevision = { _ in 5 }

        await coordinator.retryAttachment(recordID: b.id)

        XCTAssertEqual(server.requests, ["attach clip-b", "read", "attach clip-b", "read", "attach clip-b"],
                       "refused as stale, then read twice, as an attach without a hint would")
        XCTAssertEqual(server.attaches, ["clip-b"])
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty, "a refused stale revision is not a failed upload")
    }

    func testAnAttachReadsTheProjectAtMostTwice() async throws {
        let projectID = UUID()
        let server = AttachChainServer(projectID: projectID)
        server.revision = 7
        server.movesAfterReads = 10
        let b = try storedClip(projectID: projectID, mediaID: "clip-b", taskIdentifier: 992)
        let coordinator = try attachChainCoordinator([b], projectID: projectID)
        coordinator.knownRevision = { _ in 5 }

        await coordinator.retryAttachment(recordID: b.id)

        XCTAssertEqual(server.requests, ["attach clip-b", "read", "attach clip-b", "read", "attach clip-b"])
        XCTAssertTrue(server.attaches.isEmpty)
        XCTAssertEqual(coordinator.failures.count, 1, "a project that keeps moving ends in one failure line")
    }
}

// MARK: Re-record (swap a take instead of attaching a second one)

/// A re-record that is cut short must finish as a swap. Ways it can go wrong, written before the code: the recovered
/// upload attaches instead of swapping (a second speaker); a refused swap leaves a record that retries forever or a
/// failure that does not say the old take is intact; a retry re-sends under a new key and swaps twice; the replaced
/// clip is counted as an extra clip; a kill during preparation forgets which clip it replaces.
@MainActor final class RerecordUploadTests: XCTestCase {
    override func setUp() { super.setUp(); UploadRetryProtocol.beginTest() }
    override func tearDown() { UploadRetryProtocol.endTest(); super.tearDown() }

    private let projectID = UUID()
    private let oldClip = "analysis-proxy-old.mp4"
    private let newClip = "analysis-proxy-new.mp4"

    private final class Server {
        var reservationCalls = 0
        var replaceBodies: [[String: Any]] = []
        var attachCalls = 0
        var replaceStatuses: [(Int, String?)] = []   // consumed in order, then 200
    }

    private func threadJSON(revision: Int, clip: String, filename: String) -> Data {
        Data(#"{"id":"\#(projectID.uuidString)","title":"t","status":"active","revision":\#(revision),"runtime_version":1,"updated_at":"2026-09-09T12:00:00Z","events":[],"state":{"media":[{"media_id":"\#(clip)","kind":"video","filename":"\#(filename)"}]}}"#.utf8)
    }

    /// A relaunched app: a coordinator over the persisted records, as `restorePendingTasks` finds them.
    private func relaunch(record: UploadRecoveryRecord, server: Server) throws -> (BackgroundUploadCoordinator, String) {
        let key = "kria.test.rerecord.\(UUID().uuidString)"
        UserDefaults.standard.set(try JSONEncoder().encode([record]), forKey: key)
        UploadRetryProtocol.handler = { [self] transport in
            let path = transport.request.url?.path ?? ""
            if path.hasSuffix("/media/replace") {
                let body = (try? JSONSerialization.jsonObject(with: transport.requestBody)) as? [String: Any] ?? [:]
                server.replaceBodies.append(body)
                if !server.replaceStatuses.isEmpty {
                    let (status, code) = server.replaceStatuses.removeFirst()
                    transport.finish(status, Data(#"{"problem":{"code":"\#(code ?? "")","message":"x","phase":"accept","retryable":false,"recovery":"none"}}"#.utf8)); return
                }
                transport.finish(200, threadJSON(revision: 9, clip: newClip, filename: "Take.mov")); return
            }
            if path.hasSuffix("/media") { server.attachCalls += 1; transport.finish(400, Data()); return }
            transport.finish(200, threadJSON(revision: 7, clip: oldClip, filename: "Old.mov"))
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        return (BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration, backgroundActivity: RecordingBackgroundActivityAssertion()), key)
    }

    private func finishedUpload(replacing: String?) -> UploadRecoveryRecord {
        UploadRecoveryRecord(
            id: UUID(), projectID: projectID, localFilePath: "/tmp/kria-rerecord-\(UUID().uuidString).mp4", filename: "Take.mov",
            source: .files, purpose: .cloudRenderSource, reservationID: nil, clientUploadID: "ios-x", mediaID: newClip, gcsPath: "users/u/new.mp4",
            contentType: "video/mp4", uploadCompleted: true, retentionExpiresAt: nil, taskIdentifier: -1, retryCount: 0,
            mediaRole: .clip, replacesMediaID: replacing)
    }

    func testRecoveredReplacementUploadSwapsTheClipAndNeverAttachesASecondOne() async throws {
        let server = Server()
        let record = finishedUpload(replacing: oldClip)
        let (coordinator, key) = try relaunch(record: record, server: server)
        defer { UserDefaults.standard.removeObject(forKey: key) }

        await coordinator.restorePendingTasks()

        XCTAssertEqual(server.attachCalls, 0, "a recovered swap must not use the attach route")
        XCTAssertEqual(server.replaceBodies.count, 1)
        let body = try XCTUnwrap(server.replaceBodies.first)
        XCTAssertEqual(body["replaced_media_id"] as? String, oldClip)
        XCTAssertEqual(body["reason"] as? String, "retake")
        XCTAssertEqual(body["client_event_id"] as? String, "ios-replace-\(record.id.uuidString)")
        XCTAssertEqual(body["expected_revision"] as? Int, 7, "quotes the revision it just read")
        XCTAssertEqual((body["media"] as? [String: Any])?["media_id"] as? String, newClip)
        XCTAssertEqual((body["media"] as? [String: Any])?["kind"] as? String, "video")
        XCTAssertTrue(coordinator.records.isEmpty)
        let attached = CreationAttachedMedia.parse(try XCTUnwrap(coordinator.attachedThreads[projectID]?.state))
        XCTAssertEqual(attached.map(\.id), [newClip], "one clip, the new one")
    }

    func testRefusedSwapLeavesNoRecordAndSaysTheOldTakeIsUnchanged() async throws {
        let server = Server()
        server.replaceStatuses = [(422, "retake_has_no_audio"), (422, "retake_has_no_audio")]
        let (coordinator, key) = try relaunch(record: finishedUpload(replacing: oldClip), server: server)
        defer { UserDefaults.standard.removeObject(forKey: key) }

        await coordinator.restorePendingTasks()

        XCTAssertEqual(server.replaceBodies.count, 1, "the same bytes cannot succeed, so it is not sent twice")
        XCTAssertEqual(server.attachCalls, 0)
        XCTAssertTrue(coordinator.records.isEmpty, "nothing left to retry forever")
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.replacesMediaID, oldClip)
        XCTAssertTrue(failure.message.contains("no sound"))
        XCTAssertTrue(failure.message.contains("Your current take is unchanged."))
        XCTAssertNil(coordinator.attachedThreads[projectID], "the thread the chat shows is not replaced")
    }

    func testRetryableRefusalKeepsTheRecordAndTheRetryReusesTheSameKey() async throws {
        let server = Server()
        server.replaceStatuses = [(409, "render_in_progress"), (409, "render_in_progress")]
        let record = finishedUpload(replacing: oldClip)
        let (coordinator, key) = try relaunch(record: record, server: server)
        defer { UserDefaults.standard.removeObject(forKey: key) }

        await coordinator.restorePendingTasks()
        let failure = try XCTUnwrap(coordinator.failures.first)
        XCTAssertEqual(failure.cause, .uploadFailed)
        XCTAssertEqual(coordinator.records.first?.uploadFailed, true, "kept for Retry, and not counted as in progress")

        await coordinator.retryUpload(recordID: record.id)

        let keys = Set(server.replaceBodies.compactMap { $0["client_event_id"] as? String })
        XCTAssertEqual(keys, ["ios-replace-\(record.id.uuidString)"], "every attempt shares one idempotency key")
        XCTAssertGreaterThan(server.replaceBodies.count, 2)
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(coordinator.failures.isEmpty)
        XCTAssertEqual(server.attachCalls, 0)
    }

    func testReservationNamesTheReplacedClipOnlyForAReplacement() async throws {
        var bodies: [[String: Any]] = []
        UploadRetryProtocol.handler = { transport in
            bodies.append(((try? JSONSerialization.jsonObject(with: transport.requestBody)) as? [String: Any]) ?? [:])
            transport.finish(200, reservationResponse)
        }
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: UploadRetryProtocol.configuration()))

        _ = try await api.reserveProjectUpload(threadID: projectID, clientUploadID: "ios-a", filename: "a.mp4", contentType: "video/mp4", size: 10)
        _ = try await api.reserveProjectReplacementUpload(threadID: projectID, clientUploadID: "ios-b", filename: "b.mp4", contentType: "video/mp4", size: 10, replacing: oldClip)

        let files = bodies.compactMap { ($0["files"] as? [[String: Any]])?.first }
        XCTAssertNil(files[0]["replaces_media_id"], "an ordinary reservation is byte-identical to before")
        XCTAssertEqual(files[1]["replaces_media_id"] as? String, oldClip)
    }

    func testAReplacementDoesNotTakeAnotherClipSlot() {
        let project = projectID
        let inFlight = [UUID(): BackgroundUploadCoordinator.InFlightUpload(projectID: project, role: .clip, replacesMediaID: oldClip),
                        UUID(): BackgroundUploadCoordinator.InFlightUpload(projectID: project, role: .clip)]
        XCTAssertEqual(BackgroundUploadCoordinator.reservedCount(projectID: project, role: .clip, inFlight: inFlight, records: [], selections: [:]), 1)
    }

    private func interruptedReplacement(status: Int = 500, heartbeatAge: TimeInterval = 120, missing: Bool = false, state: PreparationState = .preparing) throws
        -> (coordinator: BackgroundUploadCoordinator, entry: PreparingUpload, server: Server, cleanup: () -> Void) {
        let key = "kria.test.rerecord-preparing.\(UUID().uuidString)"
        let staged = FileManager.default.temporaryDirectory.appending(path: "staged-\(UUID().uuidString).mp4")
        if !missing { try Data([1, 2, 3]).write(to: staged) }
        let entry = PreparingUpload(id: UUID(), projectID: projectID, localFilePath: staged.path, filename: "take.mp4",
                                    source: .files, purpose: .cloudRenderSource, role: .clip, itemID: nil,
                                    replacesMediaID: oldClip, state: state, lastHeartbeatAt: Date().addingTimeInterval(-heartbeatAge), launchToken: UUID())
        UserDefaults.standard.set(try JSONEncoder().encode([entry]), forKey: "\(key).preparing")
        let server = Server()
        UploadRetryProtocol.handler = { transport in
            server.reservationCalls += 1
            transport.finish(status, Data("{}".utf8))
        }
        let configuration = UploadRetryProtocol.configuration()
        let api = KriaAPI(baseURL: URL(string: "https://uploads.test")!, tokenStore: NativeEditorMemoryTokenStore(), session: URLSession(configuration: configuration))
        let coordinator = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration,
                                                     backgroundActivity: RecordingBackgroundActivityAssertion())
        let projectDirectory = BackgroundUploadCoordinator.projectDirectory(projectID)
        return (coordinator, entry, server, {
            UserDefaults.standard.removeObject(forKey: key)
            UserDefaults.standard.removeObject(forKey: "\(key).preparing")
            try? FileManager.default.removeItem(at: staged)
            try? FileManager.default.removeItem(at: projectDirectory.root)
        })
    }

    func testRecoveredReplacementKeepsItsLockThroughPreparationAndRetryBackoff() async throws {
        let fixture = try interruptedReplacement()
        defer { fixture.cleanup() }
        let coordinator = fixture.coordinator
        let tasks = coordinator.recoverInterruptedPreparations()
        XCTAssertEqual(tasks.count, 1)
        XCTAssertEqual(coordinator.inFlight[fixture.entry.id]?.replacesMediaID, oldClip)
        XCTAssertTrue(BackgroundUploadCoordinator.replacementUnderway(projectID: projectID, inFlight: coordinator.inFlight, records: coordinator.records))
        XCTAssertEqual(coordinator.reservedCount(projectID: projectID, role: .clip), 0, "the resumed take replaces an occupied slot")
        for task in tasks { await task.value }

        XCTAssertEqual(fixture.server.reservationCalls, 1, "the transient refusal comes from reservation, after preparation")
        XCTAssertTrue(coordinator.records.isEmpty)
        XCTAssertTrue(FileManager.default.fileExists(atPath: fixture.entry.localFilePath))
        XCTAssertEqual(coordinator.inFlight[fixture.entry.id]?.replacesMediaID, oldClip, "a staged retry still owns its replacement target")
        XCTAssertTrue(coordinator.recoverInterruptedPreparations().isEmpty, "opening the workspace does not bypass retry backoff")
        XCTAssertTrue(BackgroundUploadCoordinator.replacementUnderway(projectID: projectID, inFlight: coordinator.inFlight, records: coordinator.records))
        XCTAssertEqual(coordinator.reservedCount(projectID: projectID, role: .clip), 0)

        try FileManager.default.removeItem(atPath: fixture.entry.localFilePath)
        XCTAssertTrue(coordinator.recoverInterruptedPreparations().isEmpty)
        XCTAssertNil(coordinator.inFlight[fixture.entry.id], "discarding an unrecoverable staged take releases its lock")
        XCTAssertFalse(BackgroundUploadCoordinator.replacementUnderway(projectID: projectID, inFlight: coordinator.inFlight, records: coordinator.records))
        XCTAssertEqual(coordinator.failures.first?.replacesMediaID, oldClip)
    }

    func testRelaunchedReplacementInBackoffStillLocksTheOldTake() async throws {
        let fixture = try interruptedReplacement(heartbeatAge: 0, state: .retryLater)
        defer { fixture.cleanup() }
        XCTAssertTrue(fixture.coordinator.recoverInterruptedPreparations().isEmpty)
        XCTAssertEqual(fixture.coordinator.inFlight[fixture.entry.id]?.replacesMediaID, oldClip)
        XCTAssertTrue(BackgroundUploadCoordinator.replacementUnderway(projectID: projectID, inFlight: fixture.coordinator.inFlight, records: fixture.coordinator.records))
        XCTAssertEqual(fixture.coordinator.reservedCount(projectID: projectID, role: .clip), 0)
        XCTAssertEqual(fixture.server.reservationCalls, 0)
    }

    func testDefinitiveReplacementResumeFailureNamesTheUnchangedTake() async throws {
        let fixture = try interruptedReplacement(status: 409)
        defer { fixture.cleanup() }
        let tasks = fixture.coordinator.recoverInterruptedPreparations()
        for task in tasks { await task.value }
        XCTAssertEqual(fixture.server.reservationCalls, 1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: fixture.entry.localFilePath))
        XCTAssertNil(fixture.coordinator.inFlight[fixture.entry.id])
        XCTAssertTrue(fixture.coordinator.records.isEmpty)
        let failure = try XCTUnwrap(fixture.coordinator.failures.first)
        XCTAssertEqual(failure.replacesMediaID, oldClip)
        XCTAssertNotEqual(failure.cause, .uploadFailed, "a definitive refusal must not offer a retry without a staged take")
        XCTAssertTrue(failure.message.contains("Your current take is unchanged."))
        XCTAssertNil(fixture.coordinator.attachedThreads[projectID])
    }

    func testMissingStagedReplacementReportsAReRecordFailure() throws {
        let fixture = try interruptedReplacement(missing: true)
        defer { fixture.cleanup() }
        XCTAssertTrue(fixture.coordinator.recoverInterruptedPreparations().isEmpty)
        let failure = try XCTUnwrap(fixture.coordinator.failures.first)
        XCTAssertEqual(failure.replacesMediaID, oldClip)
        XCTAssertTrue(failure.message.contains("Your current take is unchanged."))
        XCTAssertNil(fixture.coordinator.inFlight[fixture.entry.id])
        XCTAssertEqual(fixture.server.reservationCalls, 0)
    }

    func testAKillDuringPreparationRemembersWhichClipItReplaces() throws {
        let entry = PreparingUpload(id: UUID(), projectID: projectID, localFilePath: "/tmp/x.mov", filename: "x.mov", source: .files,
                                    purpose: .analysisProxy, role: .clip, itemID: "item", replacesMediaID: oldClip, launchToken: UUID())
        let restored = try JSONDecoder().decode(PreparingUpload.self, from: JSONEncoder().encode(entry))
        XCTAssertEqual(restored.replacesMediaID, oldClip)
        var legacy = try JSONSerialization.jsonObject(with: JSONEncoder().encode(entry)) as! [String: Any]
        legacy.removeValue(forKey: "replacesMediaID")
        let older = try JSONDecoder().decode(PreparingUpload.self, from: JSONSerialization.data(withJSONObject: legacy))
        XCTAssertNil(older.replacesMediaID, "an entry saved by an older build still loads, as an ordinary upload")
    }
}

private extension UploadRetryProtocol {
    /// URLSession hands a protocol its body as a stream.
    var requestBody: Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open(); defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count <= 0 { break }
            data.append(buffer, count: count)
        }
        return data
    }
}
