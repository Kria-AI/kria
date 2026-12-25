import AVFoundation
import KriaMediaEngine
import os
import SwiftUI
import UIKit

// KRI-717: the Range picker. Slide a window across the WHOLE original clip and drag its edges to choose which part
// of it a slot plays, like Crop does for the frame. It edits the slot's `in_s` + `duration_s`, which both the phone
// renderer and the server already honour, so there is no new wire key.

// MARK: - Filmstrip loading

/// Thumbnails spread across a whole source file, generated in one batch and cached per file and tile count.
/// Settings follow `KriaCropFrameLoader.videoFrame` (upright frames, loose time tolerance); the bucketing follows
/// the web `Filmstrip.tsx` (one tile per ~56 points, sampled at the middle of each slice).
actor KriaSourceFilmstripLoader {
    static let shared = KriaSourceFilmstripLoader()

    struct Sample: Hashable, Sendable {
        let url: URL
        let tick: Int64
        let loopStart: Double?

        init(url: URL, time: Double, loopStart: Double?) {
            self.url = url
            self.tick = CMTime(seconds: time, preferredTimescale: 600).value
            self.loopStart = loopStart
        }
    }

    /// A tile on screen now, one just past the edge that should be ready before it scrolls in, or one elsewhere on the
    /// timeline that a fast scroll may reach (`prefetch`).
    enum Urgency: Int, Comparable, Sendable {
        case visible, nearby, idle
        static func < (lhs: Self, rhs: Self) -> Bool { lhs.rawValue < rhs.rawValue }
    }

    private struct Job {
        var urgency: Urgency
        var order: UInt64
        var waiters: [UInt64: CheckedContinuation<UIImage?, Never>] = [:]
        let queued = ContinuousClock.now
    }

    nonisolated let store: TimelineThumbnailStore
    private var jobs: [Sample: Job] = [:]
    private var running: Sample?
    private var pumping = false
    private var counter: UInt64 = 0
    /// A decoder reads the file as it was when it opened it, so each one is tagged with the store's generation of
    /// that file and is replaced once the file changes on disk.
    private var generators: [URL: (generator: AVAssetImageGenerator, generation: Int)] = [:]
    private var generatorOrder: [URL] = []
    private var idle: [Sample] = []
    private var idlePressure = 0
    /// KRI-1895: a moving timeline drag holds tile decodes so the drag's preview renders get the device
    /// (`TimelineThumbnailDragGate`). Set from the main actor without a hop (`dragMoved`, `dragReleased`), so a late
    /// sample can never land after its release.
    private nonisolated let dragGate = OSAllocatedUnfairLock(initialState: TimelineThumbnailDragGate())
    /// How often a waiting pump looks at the gate again; a release is picked up within this.
    private static let dragGatePoll: Duration = .milliseconds(25)

    init(store: TimelineThumbnailStore = .shared) { self.store = store }

    #if DEBUG
    struct Stats: Sendable {
        var requests = 0, rawHits = 0, normalizedHits = 0, decodes = 0, duplicateDecodes = 0, cancelled = 0, idleDecodes = 0
        var waitSeconds = 0.0, decodeSeconds = 0.0
    }
    private(set) var stats = Stats()
    private var decodedKeys: Set<Sample> = []
    private var afterDecode: (@Sendable (Sample) async -> Void)?
    /// Runs after each decode, before its picture is kept, so a test can rewrite the file in between.
    func setAfterDecodeForTesting(_ hook: (@Sendable (Sample) async -> Void)?) { afterDecode = hook }
    func resetForTesting() {
        stats = Stats(); decodedKeys = []; generators = [:]; generatorOrder = []; idle = []
        store.removeAll()
        dragReleased()
    }
    #endif

    /// KRI-1895: the editor's preview is following a timeline drag; call on every finger sample (`NativeEditorSession`).
    nonisolated func dragMoved() { dragGate.withLock { $0.moved(at: .now) } }
    /// The drag ended: held tiles decode at once. A release that never comes ends the hold by itself (`restGap`).
    nonisolated func dragReleased() { dragGate.withLock { $0.released() } }

    /// KRI-1788: one decoder serves every timeline tile (the live preview has its own). A picture decoded once is kept
    /// in `store`, so a tile scrolling back in draws it on its first frame. Requests for the same picture share one
    /// decode; visible tiles go before nearby ones and the newest request first; a request whose tile left the screen
    /// is withdrawn instead of holding the queue.
    func thumbnail(_ request: Sample, urgency: Urgency = .visible) async -> UIImage? {
        #if DEBUG
        stats.requests += 1
        #endif
        if let hit = store.image(for: request) {
            #if DEBUG
            stats.rawHits += 1
            #endif
            return hit
        }
        guard let key = await resolve(request) else { return nil }
        if let hit = store.image(for: key) {
            #if DEBUG
            stats.normalizedHits += 1
            #endif
            return hit
        }
        counter += 1
        let id = counter
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                guard !Task.isCancelled else { continuation.resume(returning: nil); return }
                var job = jobs[key] ?? Job(urgency: urgency, order: id)
                job.urgency = min(job.urgency, urgency)
                job.order = max(job.order, id)
                job.waiters[id] = continuation
                jobs[key] = job
                if !pumping {
                    pumping = true
                    Task { await self.pump() }
                }
            }
        } onCancel: {
            Task { await self.withdraw(id, from: key) }
        }
    }

    /// KRI-1788: every tile of the timeline at its current zoom, nearest the playhead first, replacing the last plan.
    /// They decode one at a time whenever no tile on screen or near it waits, while the store has room, so a fast
    /// scroll into footage not yet shown finds its tiles ready. A memory warning drops the plan.
    func prefetch(_ requests: [Sample]) {
        idle = requests
        idlePressure = store.pressure
        if !pumping {
            pumping = true
            Task { await self.pump() }
        }
    }

    /// The picture a request maps to: a photo has one frame, a loop repeats inside its file.
    private func resolve(_ request: Sample) async -> Sample? {
        if let key = store.key(for: request) { return key }
        let url = request.url
        let still = NativeDownloadedMedia.isStillImage(url)
        let length = !still && request.loopStart != nil ? await duration(of: url) : nil
        store.remember(url: url, still: still, duration: length)
        return store.key(for: request)
    }

    private func withdraw(_ id: UInt64, from key: Sample) {
        guard var job = jobs[key], let waiter = job.waiters.removeValue(forKey: id) else { return }
        waiter.resume(returning: nil)
        #if DEBUG
        stats.cancelled += 1
        #endif
        // A decode already under way finishes into the store; a queued one nobody waits for is dropped.
        jobs[key] = job.waiters.isEmpty && running != key ? nil : job
    }

    private func pump() async {
        while true {
            let key: Sample
            let now = ContinuousClock.now
            let gate = dragGate.withLock { $0 }
            if let waiting = jobs.filter({ $0.key != running }).min(by: { lhs, rhs in
                lhs.value.urgency != rhs.value.urgency ? lhs.value.urgency < rhs.value.urgency : lhs.value.order > rhs.value.order
            }) {
                // KRI-1895: during a moving drag the best waiting tile may have to wait; it is looked at again, and
                // anything requested meanwhile joins the queue (the actor is free while the pump sleeps).
                guard gate.mayDecode(waiting.value.urgency, at: now) else {
                    try? await Task.sleep(for: Self.dragGatePoll)
                    continue
                }
                key = waiting.key
            } else if gate.isHeld(at: now) {
                // The prefetch plan waits for the drag too, kept as it is for after release.
                guard !idle.isEmpty else { break }
                try? await Task.sleep(for: Self.dragGatePoll)
                continue
            } else if let planned = await nextIdle() {
                // A tile that asks for this picture meanwhile joins the decode instead of starting another.
                key = planned
                jobs[key] = Job(urgency: .idle, order: 0)
                #if DEBUG
                stats.idleDecodes += 1
                #endif
            } else {
                break
            }
            running = key
            #if DEBUG
            if let queued = jobs[key]?.queued { stats.waitSeconds += (ContinuousClock.now - queued) / .seconds(1) }
            #endif
            // A file forgotten because it changed is looked at again, so its new picture can be found once decoded.
            if store.key(for: key) == nil { _ = await resolve(key) }
            let generation = store.generation(of: key.url)
            let posterVersion = store.posters.versionToKeep(key.url)
            let image = await decode(key, generation: generation)
            dragGate.withLock { $0.finishedDecode(at: .now) }
            #if DEBUG
            if let afterDecode { await afterDecode(key) }
            #endif
            running = nil
            // The file changed on disk while it decoded: keep nothing, and decode it again for any tile still waiting.
            if let image, !store.insert(image, for: key, generation: generation) {
                if jobs[key]?.waiters.isEmpty ?? true { jobs[key] = nil }
                continue
            }
            // A file whose import wrote no poster keeps its first decoded tile as one, for its next open.
            if let image, let posterVersion { store.posters.keep(image, for: key.url, decodedFrom: posterVersion) }
            jobs.removeValue(forKey: key)?.waiters.values.forEach { $0.resume(returning: image) }
        }
        pumping = false
    }

    private func nextIdle() async -> Sample? {
        while !idle.isEmpty {
            guard store.pressure == idlePressure, store.hasRoomForPrefetch else {
                idle = []
                return nil
            }
            let request = idle.removeFirst()
            if store.contains(request) { continue }
            guard let key = await resolve(request), !store.contains(key), jobs[key] == nil, running != key else { continue }
            return key
        }
        return nil
    }

    private func decode(_ key: Sample, generation: Int) async -> UIImage? {
        #if DEBUG
        let started = ContinuousClock.now
        stats.decodes += 1
        if !decodedKeys.insert(key).inserted { stats.duplicateDecodes += 1 }
        defer { stats.decodeSeconds += (ContinuousClock.now - started) / .seconds(1) }
        #endif
        let url = key.url
        if store.isStill(url) { return KriaCropFrameLoader.photo(at: url, maxPixel: 192) }
        let generator: AVAssetImageGenerator
        if let existing = generators[url], existing.generation == generation {
            generator = existing.generator
            generatorOrder.removeAll { $0 == url }
        } else {
            generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
            generator.appliesPreferredTrackTransform = true
            generator.maximumSize = CGSize(width: 192, height: 192)
            generator.requestedTimeToleranceBefore = CMTime(value: 1, timescale: 30)
            generator.requestedTimeToleranceAfter = .zero
            generators[url] = (generator, generation)
            generatorOrder.removeAll { $0 == url }
        }
        generatorOrder.append(url)
        if generatorOrder.count > 4 { generators[generatorOrder.removeFirst()] = nil }
        let frame: CGImage? = await withCheckedContinuation { continuation in
            generator.generateCGImageAsynchronously(for: CMTime(value: key.tick, timescale: 600)) { image, _, _ in
                continuation.resume(returning: image)
            }
        }
        return frame.map(UIImage.init(cgImage:))
    }

    private struct Key: Hashable { let url: URL; let count: Int; let height: Int }
    private var cache: [Key: [UIImage?]] = [:]
    private var order: [Key] = []
    private let capacity = 8

    /// Length of the file in seconds, or nil when it cannot be read.
    func duration(of url: URL) async -> Double? {
        guard let value = try? await AVURLAsset(url: url).load(.duration).seconds, value.isFinite, value > 0 else { return nil }
        return value
    }

    /// One image per sample time; an entry is nil when that frame could not be decoded.
    func frames(url: URL, sourceDuration: Double, count: Int, tileHeight: CGFloat) async -> [UIImage?] {
        let times = KriaSourceWindowGeometry.sampleTimes(sourceDuration: sourceDuration, count: count)
        guard !times.isEmpty else { return [] }
        let key = Key(url: url, count: count, height: Int(tileHeight))
        if let cached = cache[key] { return cached }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: tileHeight * 3, height: tileHeight * 3)
        generator.requestedTimeToleranceBefore = .positiveInfinity
        generator.requestedTimeToleranceAfter = .positiveInfinity
        var result = [UIImage?](repeating: nil, count: times.count)
        for (index, time) in times.enumerated() {
            if Task.isCancelled { return result }
            if let frame = try? await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image {
                result[index] = UIImage(cgImage: frame)
            }
        }
        // A cancelled or fully failed run is not worth keeping: the next open should try again.
        if result.contains(where: { $0 != nil }) {
            cache[key] = result
            order.append(key)
            if order.count > capacity { cache[order.removeFirst()] = nil }
        }
        return result
    }
}

/// KRI-1895: while a timeline drag is moving, the preview's renders go before thumbnail decodes. One decoder serves
/// every tile, and on a device without spare decode capacity (software decode on the simulator) its decodes slowed the
/// drag's preview renders enough that a turn right after a flick showed no new frame for up to a second.
/// - Tiles off screen (`nearby`, the prefetch plan) wait until the drag ends or the finger rests.
/// - A tile on screen decodes at most once per `visibleSpacing`, counted from the drag's start or the last decode's end,
///   so a long drag still fills the screen, slowly.
/// - The hold is a lease renewed by every finger sample: with no sample for `restGap` (a finger at rest, or a release
///   that never arrived) it ends on its own, and every tile decodes again.
/// The clock is passed in so the rule is tested without timing (`TimelineThumbnailDragGateTests`).
struct TimelineThumbnailDragGate: Sendable {
    static let restGap: Duration = .milliseconds(250)
    static let visibleSpacing: Duration = .seconds(1)

    private var lastMove: ContinuousClock.Instant?
    private var holdBegan: ContinuousClock.Instant?
    private var lastDecodeEnd: ContinuousClock.Instant?

    func isHeld(at now: ContinuousClock.Instant) -> Bool {
        guard let lastMove else { return false }
        return now - lastMove < Self.restGap
    }

    mutating func moved(at now: ContinuousClock.Instant) {
        if !isHeld(at: now) { holdBegan = now }
        lastMove = now
    }

    mutating func released() {
        lastMove = nil
        holdBegan = nil
    }

    mutating func finishedDecode(at now: ContinuousClock.Instant) { lastDecodeEnd = now }

    func mayDecode(_ urgency: KriaSourceFilmstripLoader.Urgency, at now: ContinuousClock.Instant) -> Bool {
        guard isHeld(at: now) else { return true }
        guard urgency == .visible, let holdBegan else { return false }
        let since = lastDecodeEnd.map { max($0, holdBegan) } ?? holdBegan
        return now - since >= Self.visibleSpacing
    }
}

/// KRI-1788: decoded timeline tiles, readable without waiting, so a tile that scrolls back into view draws its picture
/// on its first frame. Bounded by decoded bytes with the least recently used out first, emptied on a memory warning,
/// and a file that changed on disk loses its pictures (`forgetChanged`).
final class TimelineThumbnailStore: @unchecked Sendable {
    typealias Sample = KriaSourceFilmstripLoader.Sample
    static let shared = TimelineThumbnailStore()

    private struct Entry { let image: UIImage; let cost: Int; var used: UInt64 }
    private struct FileStamp: Equatable { let size: Int?; let modified: Date? }
    private let lock = NSLock()
    private var entries: [Sample: Entry] = [:]
    /// The decoded samples of each file, for `nearest(to:)`.
    private var samplesByFile: [URL: Set<Sample>] = [:]
    private var stills: [URL: Bool] = [:]
    private var durations: [URL: Double] = [:]
    private var stamps: [URL: FileStamp] = [:]
    /// Raised each time a file's pictures are dropped because it changed on disk.
    private var generations: [URL: Int] = [:]
    private var clock: UInt64 = 0
    private var cost = 0
    private var warnings = 0
    let costLimit: Int
    /// A picture per file that needs no decoding, shown until any of the file's own pictures is in (KRI-1788).
    let posters: TimelinePosterCache
    private var memoryWarning: NSObjectProtocol?

    init(costLimit: Int = 32 << 20, posters: TimelinePosterCache = .shared) {
        self.costLimit = costLimit
        self.posters = posters
        memoryWarning = NotificationCenter.default.addObserver(forName: UIApplication.didReceiveMemoryWarningNotification,
            object: nil, queue: nil) { [weak self] _ in
            guard let self else { return }
            self.removeAll()
            self.lock.lock(); self.warnings += 1; self.lock.unlock()
        }
    }

    deinit { memoryWarning.map(NotificationCenter.default.removeObserver) }

    /// The picture for a tile when it was decoded before (a cheap, locked lookup: safe to call from a view body).
    func image(for request: Sample) -> UIImage? {
        lock.lock(); defer { lock.unlock() }
        guard let key = keyLocked(request), var entry = entries[key] else { return nil }
        clock += 1
        entry.used = clock
        entries[key] = entry
        return entry.image
    }

    /// KRI-1788: the decoded picture of the same file nearest in time, shown while a tile's own picture decodes, so a
    /// tile is never blank once any picture of its file is in. Nil before the first one is.
    func nearest(to request: Sample) -> UIImage? {
        lock.lock(); defer { lock.unlock() }
        guard let key = keyLocked(request), let samples = samplesByFile[key.url] else { return nil }
        let closest = samples.min { abs($0.tick - key.tick) < abs($1.tick - key.tick) }
        return closest.flatMap { entries[$0]?.image }
    }

    /// Whether a request's picture is held, without counting it as used.
    func contains(_ request: Sample) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return keyLocked(request).map { entries[$0] != nil } ?? false
    }

    /// Prefetching stops at three quarters of the budget, so it never evicts a picture a tile showed.
    var hasRoomForPrefetch: Bool {
        lock.lock(); defer { lock.unlock() }
        return cost < costLimit * 3 / 4
    }

    /// Memory warnings so far; a prefetch plan made before the latest one is dropped.
    var pressure: Int {
        lock.lock(); defer { lock.unlock() }
        return warnings
    }

    /// The frame a request decodes to, once the file is known to be a photo or a video (and a loop's length).
    func key(for request: Sample) -> Sample? {
        lock.lock(); defer { lock.unlock() }
        return keyLocked(request)
    }

    func isStill(_ url: URL) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return stills[url] == true
    }

    func remember(url: URL, still: Bool, duration: Double?) {
        lock.lock(); defer { lock.unlock() }
        if stills.count > 256 { stills.removeAll(); durations.removeAll() }
        stills[url] = still
        if let duration { durations[url] = duration }
        if stamps[url] == nil { stamps[url] = Self.stamp(url) }
    }

    /// How many times a file's pictures were dropped because it changed; a decode started under an older value read
    /// the old file.
    func generation(of url: URL) -> Int {
        lock.lock(); defer { lock.unlock() }
        return generations[url, default: 0]
    }

    /// Keeps a decoded picture, unless its file changed since `generation` was read: then the picture shows the old
    /// file and is refused.
    @discardableResult
    func insert(_ image: UIImage, for key: Sample, generation: Int) -> Bool {
        let bytes = image.cgImage.map { $0.bytesPerRow * $0.height } ?? 192 * 192 * 4
        lock.lock(); defer { lock.unlock() }
        guard generations[key.url, default: 0] == generation else { return false }
        clock += 1
        if let old = entries.updateValue(Entry(image: image, cost: bytes, used: clock), forKey: key) { cost -= old.cost }
        samplesByFile[key.url, default: []].insert(key)
        cost += bytes
        guard cost > costLimit else { return true }
        // Evict down to 90% so a full store does not sort on every insert.
        for (old, entry) in entries.sorted(by: { $0.value.used < $1.value.used }) where cost > costLimit * 9 / 10 {
            entries[old] = nil
            samplesByFile[old.url]?.remove(old)
            cost -= entry.cost
        }
        return true
    }

    /// Drops every picture of a file whose size or date changed since its first decode, and returns those files.
    @discardableResult
    func forgetChanged(_ urls: some Sequence<URL>) -> [URL] {
        let urls = Set(urls)
        posters.forgetChanged(urls)
        let known: [(URL, FileStamp)] = {
            lock.lock(); defer { lock.unlock() }
            return urls.compactMap { url in stamps[url].map { (url, $0) } }
        }()
        let changed = known.filter { Self.stamp($0.0) != $0.1 }.map(\.0)
        guard !changed.isEmpty else { return [] }
        lock.lock(); defer { lock.unlock() }
        for url in changed {
            stills[url] = nil; durations[url] = nil; stamps[url] = nil; samplesByFile[url] = nil
            generations[url, default: 0] += 1
            for (key, entry) in entries where key.url == url {
                entries[key] = nil
                cost -= entry.cost
            }
        }
        return changed
    }

    func removeAll() {
        posters.removeHeld()
        lock.lock(); defer { lock.unlock() }
        entries.removeAll(); samplesByFile.removeAll(); stills.removeAll(); durations.removeAll(); stamps.removeAll()
        cost = 0
    }

    private func keyLocked(_ request: Sample) -> Sample? {
        guard let still = stills[request.url] else { return nil }
        if still { return Sample(url: request.url, time: 0, loopStart: nil) }
        guard let start = request.loopStart else { return request }
        guard let duration = durations[request.url], duration > start else { return nil }
        let seconds = Double(request.tick) / 600
        return Sample(url: request.url, time: start + (seconds - start).truncatingRemainder(dividingBy: duration - start),
                      loopStart: nil)
    }

    private static func stamp(_ url: URL) -> FileStamp {
        let values = try? url.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
        return FileStamp(size: values?.fileSize, modified: values?.contentModificationDate)
    }
}

// MARK: - Looping preview

/// Plays one source window, muted, on a loop. Seeks use a loose tolerance while a finger is moving the window.
@MainActor
final class KriaSourceWindowPlayer: ObservableObject {
    let player = AVPlayer()
    private var observer: Any?
    private var loadedURL: URL?
    private var start = 0.0
    private var end = 0.0
    private var rate: Float = 1

    init() {
        player.isMuted = true
        player.actionAtItemEnd = .pause
        observer = player.addPeriodicTimeObserver(forInterval: CMTime(seconds: 1.0 / 30, preferredTimescale: 600), queue: .main) { [weak self] time in
            MainActor.assumeIsolated { self?.tick(time.seconds) }
        }
    }

    deinit {
        MainActor.assumeIsolated {
            if let observer { player.removeTimeObserver(observer) }
            player.pause()
        }
    }

    func load(_ url: URL) {
        guard loadedURL != url else { return }
        loadedURL = url
        player.replaceCurrentItem(with: AVPlayerItem(url: url))
    }

    /// Shows the window's first frame and keeps looping it. `scrubbing` seeks fast and approximately.
    func show(start: Double, end: Double, rate: Double, scrubbing: Bool) {
        self.start = start
        self.end = max(end, start + 0.05)
        self.rate = Float(min(max(rate, EditorLimits.playbackRate.lowerBound), EditorLimits.playbackRate.upperBound))
        seek(to: start, precise: !scrubbing)
        player.playImmediately(atRate: self.rate)
    }

    func pause() { player.pause() }

    private func tick(_ seconds: Double) {
        guard end > start, seconds.isFinite else { return }
        // The window can end past the file (a slot within the server's slack, or slowed narration); the item pauses
        // at its own end, so loop there instead of waiting for a time it never reaches.
        var limit = end
        if let length = player.currentItem?.duration.seconds, length.isFinite, length > 0 { limit = min(limit, length) }
        if seconds >= limit - 0.02 || seconds < start - 0.5 { seek(to: start, precise: true) }
    }

    private func seek(to seconds: Double, precise: Bool) {
        // Never land before the in-point: a loose seek may only overshoot forward.
        let after: CMTime = precise ? .zero : CMTime(seconds: 0.25, preferredTimescale: 600)
        player.seek(to: CMTime(seconds: max(0, seconds), preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: after)
    }
}

// MARK: - Editor

/// The strip: the whole source as a filmstrip, dimmed outside a bright window with a handle on each edge.
/// Drag the body to slide, drag a handle to change the length. All math lives in `KriaSourceWindowGeometry`.
struct KriaSourceWindowStrip: View {
    typealias Window = KriaSourceWindowGeometry.Window

    let window: Window
    let rate: Double
    let sourceDuration: Double
    let url: URL
    /// False draws no edge handles: the window only slides (a placed visual, whose Timing owns the length).
    var resizable = true
    /// Called with the new window on every change; `final` is true once the finger lifts.
    var onChange: (Window, _ final: Bool) -> Void

    static let tileHeight: CGFloat = 64
    private let handleWidth: CGFloat = 44

    @State private var base: Window?
    /// True while a finger is down on any drag. SwiftUI resets it when a gesture is cancelled, which `onEnded` never reports.
    @GestureState private var touching = false
    @State private var frames: [UIImage?] = []

    var body: some View {
        GeometryReader { proxy in
            let width = max(1, proxy.size.width)
            let span = KriaSourceWindowGeometry.stripSpan(window, rate: rate, sourceDuration: sourceDuration, width: width)
            let perPoint = sourceDuration / width
            ZStack(alignment: .topLeading) {
                tiles(width: width)
                // Dim everything outside the window.
                Rectangle().fill(Color.black.opacity(0.6)).frame(width: span.x).allowsHitTesting(false)
                Rectangle().fill(Color.black.opacity(0.6)).frame(width: max(0, width - span.x - span.width))
                    .offset(x: span.x + span.width).allowsHitTesting(false)
                // The window: a bright frame that slides on drag.
                Rectangle().fill(Color.white.opacity(0.001))
                    .frame(width: span.width)
                    .overlay(Rectangle().strokeBorder(KriaColor.butter, lineWidth: 3))
                    .overlay {
                        if !resizable && span.width >= 44 {
                            Image(systemName: "arrow.left.and.right")
                                .font(.caption.weight(.semibold)).foregroundStyle(.white)
                                .padding(.horizontal, 6).padding(.vertical, 4)
                                .background(.black.opacity(0.65), in: Capsule())
                                .allowsHitTesting(false).accessibilityHidden(true)
                        }
                    }
                    .offset(x: span.x)
                    .gesture(drag(perPoint: perPoint) { base, delta in
                        KriaSourceWindowGeometry.slid(base, by: delta, rate: rate, sourceDuration: sourceDuration)
                    })
                    .accessibilityElement()
                    .accessibilityLabel("Source window")
                    .accessibilityValue(KriaSourceWindowGeometry.label(window, rate: rate))
                    .accessibilityIdentifier("kria-source-window-body")
                    .accessibilityAdjustableAction { direction in
                        let step = direction == .increment ? 0.1 : -0.1
                        onChange(KriaSourceWindowGeometry.slid(window, by: step, rate: rate, sourceDuration: sourceDuration), true)
                    }
                if resizable {
                    handle(systemImage: "chevron.compact.left", x: span.x - handleWidth + 14, id: "kria-source-window-leading",
                           label: String(localized: "Window start"), perPoint: perPoint) { base, delta in
                        KriaSourceWindowGeometry.resizedLeading(base, by: delta, rate: rate)
                    }
                    handle(systemImage: "chevron.compact.right", x: span.x + span.width - 14, id: "kria-source-window-trailing",
                           label: String(localized: "Window end"), perPoint: perPoint) { base, delta in
                        KriaSourceWindowGeometry.resizedTrailing(base, by: delta, rate: rate, sourceDuration: sourceDuration)
                    }
                }
            }
            .frame(width: width, height: Self.tileHeight)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .onChange(of: touching) { _, isTouching in
                // A cancelled drag (system interruption, sheet pan) never reaches `onEnded`: finish it where it stands.
                if !isTouching, base != nil { base = nil; onChange(window, true) }
            }
            .task(id: "\(url.absoluteString)-\(KriaSourceWindowGeometry.tileCount(width: width))") {
                let count = KriaSourceWindowGeometry.tileCount(width: width)
                let loaded = await KriaSourceFilmstripLoader.shared.frames(url: url, sourceDuration: sourceDuration, count: count, tileHeight: Self.tileHeight)
                // A superseded task returns a partial array; only the current one may store frames.
                guard !Task.isCancelled else { return }
                frames = loaded
            }
        }
        .frame(height: Self.tileHeight)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("kria-source-window-strip")
    }

    private func tiles(width: CGFloat) -> some View {
        let count = max(1, KriaSourceWindowGeometry.tileCount(width: width))
        let tile = width / CGFloat(count)
        return HStack(spacing: 0) {
            ForEach(0..<count, id: \.self) { index in
                ZStack {
                    KriaColor.fill
                    // Frames belong to the tile count they were made for; a stale count would sit at the wrong spots.
                    if frames.count == count, let image = frames[index] {
                        Image(uiImage: image).resizable().scaledToFill()
                    }
                }
                .frame(width: tile, height: Self.tileHeight)
                .clipped()
            }
        }
        .frame(width: width, height: Self.tileHeight, alignment: .leading)
        .allowsHitTesting(false)
    }

    private func handle(systemImage: String, x: CGFloat, id: String, label: String, perPoint: Double,
                        apply: @escaping (Window, Double) -> Window) -> some View {
        ZStack {
            Color.clear.contentShape(Rectangle())
            RoundedRectangle(cornerRadius: 3).fill(KriaColor.butter).frame(width: 14, height: Self.tileHeight)
                .overlay(Image(systemName: systemImage).font(.system(size: 12, weight: .bold)).foregroundStyle(KriaColor.ink))
        }
        .frame(width: handleWidth, height: Self.tileHeight)
        .offset(x: x)
        .gesture(drag(perPoint: perPoint, apply: apply))
        .accessibilityLabel(label)
        .accessibilityIdentifier(id)
        .accessibilityAdjustableAction { direction in
            let step = direction == .increment ? 0.1 : -0.1
            onChange(apply(window, step), true)
        }
    }

    private func drag(perPoint: Double, apply: @escaping (Window, Double) -> Window) -> some Gesture {
        DragGesture(minimumDistance: 1)
            .updating($touching) { _, state, _ in state = true }
            .onChanged { value in
                let origin = base ?? window
                base = origin
                onChange(apply(origin, Double(value.translation.width) * perPoint), false)
            }
            .onEnded { value in
                let origin = base ?? window
                base = nil
                onChange(apply(origin, Double(value.translation.width) * perPoint), true)
            }
    }
}

/// The Range picker body: a looping preview of the window above the full-source strip and its label.
struct KriaSourceWindowEditor: View {
    typealias Window = KriaSourceWindowGeometry.Window

    let url: URL
    let rate: Double
    let sourceDuration: Double
    /// The window the session holds (follows undo and AI edits).
    let committed: Window
    /// False: the window only slides (see `KriaSourceWindowStrip.resizable`).
    var resizable = true
    /// Commits a window; `final` is true when a gesture ends.
    var onCommit: (Window, _ final: Bool) -> Void
    var onEditingChanged: (Bool) -> Void = { _ in }

    @StateObject private var player = KriaSourceWindowPlayer()
    @State private var working: Window?
    @State private var dragging = false
    @State private var sourceAspect: CGFloat?

    private var shown: Window { working ?? committed }

    var body: some View {
        VStack(spacing: 16) {
            if resizable {
                SongOrderPlayerSurface(player: player.player)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(.black, in: RoundedRectangle(cornerRadius: 12))
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .accessibilityIdentifier("kria-source-window-preview")
            } else {
                SongOrderPlayerSurface(player: player.player)
                    .aspectRatio(sourceAspect ?? 16.0 / 9, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .accessibilityIdentifier("kria-source-window-preview")
                    .task(id: url) {
                        sourceAspect = nil
                        guard let track = try? await AVURLAsset(url: url).loadTracks(withMediaType: .video).first,
                              let size = try? await track.load(.naturalSize),
                              let transform = try? await track.load(.preferredTransform), !Task.isCancelled else { return }
                        let upright = CGRect(origin: .zero, size: size).applying(transform)
                        if upright.width > 0 && upright.height > 0 { sourceAspect = upright.width / upright.height }
                    }
            }
            Text(KriaSourceWindowGeometry.label(shown, rate: rate))
                .font(KriaFont.body(17).monospacedDigit())
                .foregroundStyle(KriaColor.ink)
                .accessibilityIdentifier("kria-source-window-label")
            KriaSourceWindowStrip(window: shown, rate: rate, sourceDuration: sourceDuration, url: url, resizable: resizable) { next, final in
                if !dragging { dragging = true; onEditingChanged(true) }
                working = next
                player.show(start: next.start, end: KriaSourceWindowGeometry.sourceEnd(next, rate: rate), rate: rate, scrubbing: !final)
                if final {
                    onCommit(next, true)
                    working = nil
                    dragging = false
                    onEditingChanged(false)
                }
            }
            if resizable {
                Text("Drag the box to slide it. Drag an edge to make it longer or shorter.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk).multilineTextAlignment(.center)
            }
        }
        .onAppear {
            player.load(url)
            player.show(start: committed.start, end: KriaSourceWindowGeometry.sourceEnd(committed, rate: rate), rate: rate, scrubbing: false)
        }
        .onDisappear {
            player.pause()
            // Dismissed mid-drag: close the undo transaction the drag opened.
            if dragging { dragging = false; working = nil; onEditingChanged(false) }
        }
        .onChange(of: committed) { _, new in
            // Undo, an AI edit or a reset changed the window under us.
            guard working == nil else { return }
            player.show(start: new.start, end: KriaSourceWindowGeometry.sourceEnd(new, rate: rate), rate: rate, scrubbing: false)
        }
    }
}

// MARK: - Sheet

/// Range for one clip, or Trim for a placed visual (KRI-1769), writing through `NativeEditorSession.setSourceWindow`.
/// `embedded` = already inside the editor inspector's navigation stack (and its Done button).
struct NativeSourceWindowSheet: View {
    @ObservedObject var session: NativeEditorSession
    let selection: EditorSelection
    var embedded = false
    var title: LocalizedStringKey = "Range"
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var loadedDuration: Double?
    @State private var triedLoading = false

    private var context: NativeEditorSession.SourceWindowContext? { session.sourceWindowContext(for: selection) }

    @ViewBuilder private var content: some View {
        Group {
            if let context, session.sourceWindowBlockedReason(for: selection) == nil {
                if let duration = context.sourceDuration ?? loadedDuration {
                    KriaSourceWindowEditor(
                        url: context.url, rate: context.rate, sourceDuration: duration, committed: context.window,
                        resizable: context.resizable,
                        onCommit: { window, _ in
                            session.setSourceWindow(for: selection, window, rate: context.rate, sourceDuration: duration)
                        },
                        onEditingChanged: { editing in
                            if editing { session.beginTransaction() } else { session.endTransaction() }
                        }
                    )
                } else if triedLoading {
                    unavailable
                } else {
                    KriaColor.fill.clipShape(RoundedRectangle(cornerRadius: 12))
                    .kriaPreviewLoading(true, radius: 12)
                    .accessibilityLabel("Preparing preview")
                }
            } else {
                unavailable
            }
        }
        .task(id: context?.url) {
            guard let context, context.sourceDuration == nil else { return }
            loadedDuration = await KriaSourceFilmstripLoader.shared.duration(of: context.url)
            triedLoading = true
        }
        .padding(16)
        .background(KriaColor.paper)
        // `.contain` keeps the sheet id on the container instead of stamping it over every child's own id.
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("native-editor-range-sheet")
    }

    private var unavailable: some View {
        VStack(spacing: 8) {
            Image(systemName: "film").font(.system(size: 28)).foregroundStyle(KriaColor.zinc)
            Text(session.sourceWindowBlockedReason(for: selection) ?? String(localized: "Couldn’t load this clip to choose its range."))
                .font(KriaFont.body(14)).foregroundStyle(KriaColor.mutedInk).multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityIdentifier("kria-source-window-unavailable")
    }

    var body: some View {
        if embedded {
            content
        } else {
            NavigationStack {
                content
                    .navigationTitle(title)
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button("Done") { dismiss() }.accessibilityIdentifier("native-editor-range-done")
                        }
                    }
            }
            .tint(KriaColor.ink)
            .presentationDetents(selection.kind == .clip || typeSize.isAccessibilitySize ? [.large] : [.fraction(0.62), .large])
        }
    }
}
