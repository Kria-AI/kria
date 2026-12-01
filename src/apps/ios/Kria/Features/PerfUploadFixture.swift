#if DEBUG
import Foundation
import KriaMediaEngine
import SwiftUI
import UIKit

/// Upload bench (KRI-1673): what stands in for Photos and for the storage uplink when `KRIA_FIXTURE_UPLOAD_BENCH=1`,
/// and the counts of what the upload pipeline then did. The pipeline itself is the app's own: `select`,
/// the export seam, staging, import, proxy transcode, reserve, PUT and attach all run unchanged.
///
/// Counters (all in `perf-counters`): `upload.reserves` / `upload.puts` / `upload.attached` (requests the fixture
/// server answered), `upload.fullReads` (full chat reads that arrived between the first reservation and the last
/// attach), `upload.turns.beforeLastAttach` / `.afterLastAttach`, `export.started`, `export.startDelayMs` (pick to the
/// first export call), `upload.purpose.analysisProxy` (clips picked for a phone-rendering account),
/// `reserve.overlappingTranscodes` (proxy transcodes that started while the held reservation waited for its answer),
/// `gate.proxy.duringReserve` / `gate.proxy.maxActive`, `sha256.pickFiles` / `sha256.pickBytes` (hashes of a file as
/// large as a picked original), and the `untick.*`, `thumb.*`, `put.*` and `upload.leftover.*` readings the
/// scenarios' variants need.
///
/// A reservation belongs to the clip whose original it describes: the five picks differ in size, so the original's
/// byte count (the proxy contract's `original.byte_count`, else the file's own size) names the clip whatever the
/// upload is called. Later requests belong to a reservation by the media id the fixture handed out for it.
final class PerfUploadBench: @unchecked Sendable {
    static let shared = PerfUploadBench()

    static let clipCount = 5
    /// The pick that plays the asset still in iCloud: its export takes two seconds longer than the others.
    static let slowClip = 3
    static let slowClipMS = 2000
    /// The clip `KRIA_FIXTURE_UNTICK_AFTER_MS` takes back out.
    static let untickedClip = 0
    private static let sources = ["montage", "istanbul"]
    private static let namePrefix = "perf-clip-"

    static func identifier(_ index: Int) -> String { "\(namePrefix)\(index)" }

    /// Each pick is one of the bundled clips with a `free` box of its own length appended, so the five files differ in
    /// bytes and in size (a hash of "one of the picked originals" is then recognisable by its byte count alone).
    private static func clipData(_ index: Int) -> Data? {
        guard let file = Bundle.main.url(forResource: sources[index % sources.count], withExtension: "mp4"),
              var data = try? Data(contentsOf: file) else { return nil }
        let size = UInt32(8 + index)
        data.append(contentsOf: [UInt8(size >> 24), UInt8(size >> 16 & 0xFF), UInt8(size >> 8 & 0xFF), UInt8(size & 0xFF)])
        data.append(contentsOf: Array("free".utf8) + [UInt8](repeating: 0, count: index))
        return data
    }

    /// Clip index by the byte count of its original.
    static let clipsBySize: [Int64: Int] = Dictionary(uniqueKeysWithValues: (0..<clipCount).compactMap { index in
        clipData(index).map { (Int64($0.count), index) }
    })

    private let lock = NSLock()
    private var pickedAt: UInt64?
    private var expectedAttaches = clipCount
    private var reservedClips: [String: Int] = [:]
    private var reservedBytes: [String: Int64] = [:]
    private var attachedIDs: Set<String> = []
    private var fullReads = 0
    private var uplinkFreeAt: UInt64 = 0
    private var heldFirstPut = false
    private var heldFirstReserve = false
    private var transcodesAtHeldReserve: Int?
    /// What the picker would upload for this account, read when the bench is mounted so the pick itself waits for nothing.
    @MainActor private var purpose: UploadPurpose?

    private var counters: PerfCounters { PerfCounters.shared }

    private func sincePick() -> Int {
        lock.lock(); defer { lock.unlock() }
        guard let pickedAt else { return 0 }
        return Int((DispatchTime.now().uptimeNanoseconds - pickedAt) / 1_000_000)
    }

    // MARK: The pick

    /// What the picker does for five ticked assets: one `select` each, the file read through the
    /// export seam. Opens the four pick intervals; they close where the app or the fixture server reaches each point.
    @MainActor func pick(_ model: AppModel) {
        guard let project = model.selectedProject, let purpose else { return }
        lock.withLock { pickedAt = DispatchTime.now().uptimeNanoseconds }
        Perf.begin("upload.pick.toThumbnail")
        Perf.begin("upload.pick.toSendEnabled")
        Perf.begin("upload.pick.toTurnAccepted")
        Perf.begin("upload.pick.toLastAttached")
        counters.increment("upload.picks")
        for index in 0..<Self.clipCount {
            let identifier = Self.identifier(index)
            if purpose == .analysisProxy { counters.increment("upload.purpose.analysisProxy") }
            model.uploads.select(.init(assetIdentifier: identifier, projectID: project.id, role: .clip, purpose: purpose,
                                       itemID: nil, limit: nil, attachedMediaIDs: [])) {
                try await PhotoItemFileLoader(exporter: PerfLibraryExporter()).load(identifier: identifier, hasProvider: false) { @Sendable in nil }
            }
        }
        closeSendIntervalIfNeverBlocked()
        if let after = PerfFixture.untickAfterMS {
            Task { @MainActor in await untick(model, projectID: project.id, afterMS: after) }
        }
    }

    /// The upload purpose the real picker resolves from the account's capabilities (`AttachmentSheet.uploadPurpose`).
    /// `upload.ready` appears in the counters once it is known; a pick before that does nothing.
    @MainActor func prepare(_ model: AppModel) async {
        let capabilities = try? await model.api.creationCapabilities()
        let destination = ProjectUploadDestination.resolve(
            capabilities: capabilities?.phoneRendering, creationMode: capabilities?.creationMode,
            capabilitiesLoaded: capabilities != nil, sourcePurposes: [], role: .clip)
        purpose = destination == .phone ? .analysisProxy : .cloudRenderSource
        model.uploads.pickThumbnails = { identifier in
            AsyncStream { continuation in
                if let image = Self.tiles[identifier] { continuation.yield(image) }
                continuation.finish()
            }
        }
        counters.set("upload.ready", 1)
    }

    /// What the picker's image cache holds for each pick: the tile it already drew. The bench's picks are not Photos
    /// assets, so these stand in; the coordinator writes them the way it writes a real one.
    private static let tiles: [String: UIImage] = Dictionary(uniqueKeysWithValues: (0..<clipCount).map { index in
        let size = CGSize(width: 240, height: 427)
        let image = UIGraphicsImageRenderer(size: size).image { context in
            UIColor(hue: CGFloat(index) / CGFloat(clipCount), saturation: 0.5, brightness: 0.8, alpha: 1).setFill()
            context.fill(CGRect(origin: .zero, size: size))
        }
        return (identifier(index), image)
    })

    /// Today the pick disables Send and the composer closes the interval when it comes back. A build that never
    /// disables it has no change to report, so two frames after the pick an enabled Send closes it here.
    @MainActor private func closeSendIntervalIfNeverBlocked() {
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(34))
            if PerfCounters.shared.snapshot()["composer.canSend"] == 1 { Perf.end("upload.pick.toSendEnabled") }
        }
    }

    @MainActor private func untick(_ model: AppModel, projectID: UUID, afterMS: Int) async {
        try? await Task.sleep(for: .milliseconds(afterMS))
        counters.set("untick.afterMs", sincePick())
        lock.withLock { expectedAttaches = Self.clipCount - 1 }
        let outcome = await model.uploads.deselect(assetIdentifier: Self.identifier(Self.untickedClip), projectID: projectID, role: .clip, itemID: nil)
        counters.set("untick.outcome.\(String(describing: outcome).prefix { $0.isLetter })", 1)
    }

    // MARK: Photos stand-in

    func exportStarted(_ index: Int) {
        counters.setOnce("export.startDelayMs", sincePick())
        counters.increment("export.started")
        if index == Self.untickedClip, PerfFixture.untickAfterMS != nil { counters.increment("untick.exports") }
        sampleGate()
    }

    /// The first export to come out of its hold: whether any pending row had drawn a thumbnail by then.
    func exportHoldEnded(afterMS: Int) {
        guard PerfFixture.exportHoldMS > 0 else { return }
        counters.setOnce("export.blockedMs", afterMS)
        counters.setOnce("thumb.whileExportBlocked", (counters.snapshot()["upload.thumbnail.shown"] ?? 0) > 0 ? 1 : 0)
    }

    fileprivate static func write(_ index: Int) throws -> URL {
        guard let data = clipData(index) else { throw LibraryAssetExportError.noResource }
        let destination = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-\(identifier(index)).mp4")
        try data.write(to: destination)
        // What `PhotosLibraryAssetExporter` reports for the bytes it streamed (its own check is in the unit tests).
        var digest = StreamingSHA256()
        digest.update(data)
        ExportedFingerprints.record(KnownFingerprint(identity: try FileIdentity(of: destination),
                                                     fingerprint: AssetFingerprint(hex: digest.finalize(), byteCount: Int64(data.count))))
        return destination
    }

    // MARK: Fixture server

    private func sampleGate() {
        DispatchQueue.main.async {
            PerfCounters.shared.raise("gate.proxy.maxActive", to: UploadAdmissionGate.proxyExports.activeCount)
            PerfCounters.shared.raise("gate.proxy.maxWaiting", to: UploadAdmissionGate.proxyExports.waitingCount)
        }
    }

    /// A request reached the fixture server (before its latency).
    func arrived(_ request: URLRequest) {
        let method = request.httpMethod ?? "GET", path = request.url?.path ?? ""
        if method == "POST", path.hasSuffix("/upload-urls") {
            // The coordinator is suspended in `reserve` for at least the fixture latency, so this reads the gate as it
            // is held across the call.
            DispatchQueue.main.async {
                let active = UploadAdmissionGate.proxyExports.activeCount
                PerfCounters.shared.raise("gate.proxy.duringReserve", to: active)
                PerfCounters.shared.raise("gate.proxy.maxActive", to: active)
            }
            if PerfFixture.reserveDelayMS > 0 { counters.setOnce("reserve.delayMs", PerfFixture.reserveDelayMS) }
        } else if PerfFixture.isFullProjectionRead(request) {
            lock.lock(); defer { lock.unlock() }
            guard !reservedBytes.isEmpty, attachedIDs.count < expectedAttaches else { return }
            fullReads += 1
            counters.set("upload.fullReads", fullReads)
        }
    }

    /// `KRIA_FIXTURE_RESERVE_DELAY_MS`: how long the first reservation is held, or nil for any other request. Only the
    /// first: while it waits, the other clips are still to be transcoded, and `heldReserveAnswered` counts how many
    /// started meanwhile. Today the reserving clip keeps the one proxy-export slot across the call, so none can.
    func reserveHold(for request: URLRequest) -> TimeInterval? {
        guard PerfFixture.reserveDelayMS > 0, request.httpMethod == "POST", request.url?.path.hasSuffix("/upload-urls") == true else { return nil }
        lock.lock(); defer { lock.unlock() }
        guard !heldFirstReserve else { return nil }
        heldFirstReserve = true
        transcodesAtHeldReserve = counters.snapshot()["upload.proxyTranscode.started"] ?? 0
        counters.setOnce("reserve.delayMs", PerfFixture.reserveDelayMS)
        return TimeInterval(PerfFixture.reserveDelayMS) / 1000 + PerfFixture.delay(for: request)
    }

    func heldReserveAnswered() {
        lock.lock(); defer { lock.unlock() }
        guard let before = transcodesAtHeldReserve else { return }
        counters.setOnce("reserve.overlappingTranscodes", (counters.snapshot()["upload.proxyTranscode.started"] ?? 0) - before)
    }

    /// How long the storage PUT takes: the hold, its turn on the uplink (one upload's bytes at a time, which costs the
    /// same total as sharing the rate), then its bytes at `KRIA_FIXTURE_UPLINK_KBPS`. Nil for any other request.
    /// The first held PUT sets `put.holding` when it arrives, so a test can look at the composer while storage has
    /// taken nothing yet (`upload.puts`, counted at the answer, is still 0 then).
    func putDelay(for request: URLRequest) -> TimeInterval? {
        guard request.httpMethod == "PUT", request.url?.host == "fixture.invalid", let mediaID = request.url?.lastPathComponent else { return nil }
        let hold = PerfFixture.putHoldMS
        lock.lock(); defer { lock.unlock() }
        let now = DispatchTime.now().uptimeNanoseconds
        var finish = now + UInt64(hold) * 1_000_000
        if PerfFixture.uplinkKbps > 0, let bytes = reservedBytes[mediaID] {
            let start = max(finish, uplinkFreeAt)
            finish = start + UInt64(Double(bytes) * 8 / Double(PerfFixture.uplinkKbps) * 1_000_000)
            uplinkFreeAt = finish
        }
        if hold > 0, !heldFirstPut {
            heldFirstPut = true
            counters.setOnce("put.holdMs", hold)
            counters.set("put.holding", 1)
        }
        return TimeInterval(finish - now) / 1_000_000_000 + PerfFixture.delay(for: request)
    }

    /// The reservations the fixture server just issued, with the files they were asked for.
    func reserved(files: [[String: Any]], reservations: [[String: Any]]) {
        lock.lock(); defer { lock.unlock() }
        for (file, reservation) in zip(files, reservations) {
            guard let mediaID = reservation["media_id"] as? String else { continue }
            counters.increment("upload.reserves")
            let size = (file["file_size_bytes"] as? NSNumber)?.int64Value ?? 0
            reservedBytes[mediaID] = size
            let contract = (file["upload_contract"] as? [String: Any])?["proxy"] as? [String: Any]
            let originalSize = ((contract?["original"] as? [String: Any])?["byte_count"] as? NSNumber)?.int64Value ?? size
            guard let clip = Self.clipsBySize[originalSize] else { continue }
            reservedClips[mediaID] = clip
            if clip == Self.untickedClip, PerfFixture.untickAfterMS != nil { counters.increment("untick.requests") }
        }
    }

    /// A request the fixture server is answering now (after its latency), with its decoded JSON body.
    func answered(_ request: URLRequest, body: [String: Any]) {
        let method = request.httpMethod ?? "GET", path = request.url?.path ?? ""
        lock.lock(); defer { lock.unlock() }
        if PerfFixture.untickAfterMS != nil, !path.hasSuffix("/upload-urls") {
            let text = (request.url?.absoluteString ?? "") + String(describing: body)
            if reservedClips.contains(where: { $0.value == Self.untickedClip && text.contains($0.key) }) { counters.increment("untick.requests") }
        }
        if method == "PUT", request.url?.host == "fixture.invalid" {
            counters.increment("upload.puts")
        } else if method == "POST", path.hasSuffix("/media") {
            let ids = (body["media"] as? [[String: Any]] ?? []).compactMap { $0["media_id"] as? String }
            attachedIDs.formUnion(ids)
            counters.set("upload.attached", attachedIDs.count)
            if attachedIDs.count >= expectedAttaches { Perf.end("upload.pick.toLastAttached") }
        } else if method == "POST", path.hasSuffix("/turns") {
            counters.increment(attachedIDs.count >= expectedAttaches ? "upload.turns.afterLastAttach" : "upload.turns.beforeLastAttach")
            Perf.end("upload.pick.toTurnAccepted")
        }
    }

    // MARK: Disk

    private static var recoveryDirectory: URL { URL.applicationSupportDirectory.appending(path: "KriaUploads", directoryHint: .isDirectory) }

    private static func names(in directory: URL) -> [String] {
        (try? FileManager.default.contentsOfDirectory(atPath: directory.path)) ?? []
    }

    /// Every launch of the bench starts with no earlier run's exports, staged uploads or imported originals.
    static func wipeDisk() {
        let fm = FileManager.default
        for name in names(in: fm.temporaryDirectory) where name.contains(namePrefix) {
            try? fm.removeItem(at: fm.temporaryDirectory.appending(path: name))
        }
        try? fm.removeItem(at: recoveryDirectory)
        for index in 0..<max(PerfFixture.seedThreadCount, 0) {
            guard let id = UUID(uuidString: PerfFixture.seededThreadID(index)) else { continue }
            try? fm.removeItem(at: BackgroundUploadCoordinator.projectDirectory(id).root)
        }
    }

    /// Once the uploads have settled: what is left on disk beyond one original and one proxy per attached clip, and
    /// what the coordinator still holds. `untick.tmpFiles` is the sum of the leftovers.
    @MainActor func audit(_ model: AppModel) {
        guard let project = model.selectedProject else { return }
        let directory = BackgroundUploadCoordinator.projectDirectory(project.id)
        let attached = lock.withLock { attachedIDs.count }
        let exported = Self.names(in: FileManager.default.temporaryDirectory).filter { $0.contains(Self.namePrefix) }.count
        let recovery = Self.names(in: Self.recoveryDirectory).count
        let originals = max(0, Self.names(in: directory.originals).count - attached)
        let proxies = max(0, Self.names(in: directory.proxies).count - attached)
        counters.set("upload.leftover.exports", exported)
        counters.set("upload.leftover.recovery", recovery)
        counters.set("upload.leftover.originals", originals)
        counters.set("upload.leftover.proxies", proxies)
        if PerfFixture.untickAfterMS != nil { counters.set("untick.tmpFiles", exported + recovery + originals + proxies) }
        counters.set("upload.failures", model.uploads.failures.filter { $0.projectID == project.id }.count)
        counters.set("upload.recordsLeft", model.uploads.records.count + model.uploads.inFlight.count)
        counters.increment("upload.audits")
    }
}

/// The Photos export of one picked asset: a private temp file, after the hold an iCloud download would take.
/// Cancelling the task ends the hold, as cancelling the Photos request does.
struct PerfLibraryExporter: LibraryAssetExporting {
    func exportFile(localIdentifier: String) async throws -> URL {
        guard let index = Int(localIdentifier.drop { !$0.isNumber }), index < PerfUploadBench.clipCount else {
            throw LibraryAssetExportError.assetNotFound
        }
        PerfUploadBench.shared.exportStarted(index)
        let hold = PerfFixture.exportHoldMS + (index == PerfUploadBench.slowClip ? PerfUploadBench.slowClipMS : 0)
        if hold > 0 {
            try await Task.sleep(for: .milliseconds(hold))
            PerfUploadBench.shared.exportHoldEnded(afterMS: hold)
        }
        return try PerfUploadBench.write(index)
    }
}

/// The bench's two controls, in a window of their own beside the chat: `perf-pick-five` is the tap that picks the
/// clips, `perf-upload-audit` takes the settled reading.
@MainActor enum PerfUploadHooks {
    private static var window: UIWindow?

    static func installIfNeeded(model: AppModel) {
        guard PerfFixture.uploadBench, window == nil,
              let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else { return }
        let overlay = UIWindow(windowScene: scene)
        overlay.windowLevel = .alert + 1
        let host = UIHostingController(rootView: VStack(spacing: 0) {
            hook("perf-pick-five") { PerfUploadBench.shared.pick(model) }
            hook("perf-upload-audit") { PerfUploadBench.shared.audit(model) }
        }.ignoresSafeArea())
        // Without this the content is laid out below the status-bar inset, outside this small window, where no touch
        // is delivered to it.
        host.safeAreaRegions = []
        host.view.backgroundColor = .clear
        overlay.rootViewController = host
        overlay.frame = CGRect(x: 0, y: scene.screen.bounds.height * 0.4, width: 24, height: 48)
        overlay.isHidden = false
        window = overlay
        Task { await PerfUploadBench.shared.prepare(model) }
    }

    private static func hook(_ identifier: String, _ action: @escaping @MainActor () -> Void) -> some View {
        Button(action: action) { Color.white.opacity(0.01).frame(width: 24, height: 24) }
            .accessibilityIdentifier(identifier)
    }
}
#endif
