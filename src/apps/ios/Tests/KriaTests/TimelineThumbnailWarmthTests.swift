import SwiftUI
import XCTest
import KriaMediaEngine
@testable import Kria

/// KRI-1788, thumbnails. Failure modes written down before the change:
/// - A tile scrolled back into view starts blank for a frame or more although its picture was decoded moments ago
///   (the tile's state is recreated empty and only fills after an asynchronous lookup).
/// - A still photo or a looping overlay re-enters view and waits behind queued video decodes for a cache hit.
/// - Tiles just past the edge are only requested when they enter view, so a steady scroll shows blank tiles arriving.
/// - The same picture is decoded more than once on a return trip (eviction too small, or not least-recently-used).
/// - A tile that stays on screen goes blank again (a reload flash) when its request is recreated.
///
/// Review follow-up (Tadic, 8 and 11 December: blank tiles on a fast cold scroll). Written down before the lane plans
/// every tile in the background:
/// - A 30 s/s flick into footage never shown outruns one decoder that only sees tiles near the screen.
/// - Background decoding delays a visible or nearby tile, so a steady scroll shows blank tiles again.
/// - Background decoding evicts pictures a tile already showed, so a return trip comes back blank.
/// - A plan for an old zoom or edit keeps decoding, or decodes a picture twice.
/// - A memory warning empties the store and the plan fills it straight back up.
///
/// Second review follow-up (Tadic, 12 December: a flick 0.8 s after opening still met 46 of 88 blank tiles, and "no
/// blanks after prefetch" is not "no blanks on open"). Written down before tiles borrow a decoded picture:
/// - The background pass decodes tiles in playhead order, so at 0.8 s most clips have no picture at all.
/// - A borrowed picture comes from another file, or from a stale entry of a file that changed on disk.
/// - A tile keeps the borrowed picture after its own decodes, or flashes blank between the two.
/// - Borrowing hides a decoder that never delivers: the report must still say how many tiles showed their own picture.
/// - Opening still shows blank tiles until the first picture of each visible clip decodes.
///
/// Third review follow-up (Tadic, 13 December: main failed the flick on a runner decoding at about 86 ms; the matched
/// replay showed both revisions break between 50 and 62 ms per decode). Written down before tiles show posters:
/// - Nothing exists for a file before its first decode, so opening and an early flick depend on decoder speed.
/// - A poster is drawn over a tile's own picture once that decodes, or the tile flashes blank between the two.
/// - The detector check ("all blank on the first frame") passes vacuously once posters exist, so it needs files that
///   have none.
/// - The slowed-decode pass leaves its hold on the shared loader and slows every later test.
/// - A clip downloaded from the server has no import poster, so its first open is blank, and a poster kept from its
///   first decode only helps the next open (Tadic: measure the true first open of a server download).
///
/// The lane is the production artwork view, hosted in a window and snapshotted on the first frame after every move.
@MainActor
final class TimelineThumbnailWarmthTests: XCTestCase {
    func testThumbnailsAreWarmOnReturnAndAheadOfAScroll() async throws {
        let spec = TimelineBenchmarkMedia.Spec.current
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-thumbs-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        // Mixed footage: video, a still photo, video, and a short clip that loops under a longer window.
        let bench = ProcessInfo.processInfo.environment["KRIA_TIMELINE_BENCH"] == "1"
        // About four screens of timeline by default, ten in the measured configuration.
        let pattern = ["video", "photo", "video", "loop", "video", "video"]
        let kinds = (0..<(bench ? 12 : 8)).map { pattern[$0 % pattern.count] }
        let slot = spec.seconds - 1
        var clips: [TimelineBenchClip] = []
        for (index, kind) in kinds.enumerated() {
            let start = Double(index) * slot
            let window: TimelineSourceWindow
            switch kind {
            case "photo":
                let url = directory.appendingPathComponent("clip-\(index).png")
                try TimelineBenchmarkMedia.writePhoto(to: url, clip: index)
                window = TimelineSourceWindow(url: url, start: start, end: start + slot, sourceStart: 0, span: slot, rate: 1)
            case "loop":
                var short = spec
                short.seconds = 1.5
                let url = directory.appendingPathComponent("clip-\(index).mp4")
                try await TimelineBenchmarkMedia.writeVideo(to: url, clip: index, spec: short)
                window = TimelineSourceWindow(url: url, start: start, end: start + slot, sourceStart: 0, span: slot, rate: 1, loops: true)
            default:
                let url = directory.appendingPathComponent("clip-\(index).mp4")
                try await TimelineBenchmarkMedia.writeVideo(to: url, clip: index, spec: spec)
                window = TimelineSourceWindow(url: url, start: start, end: start + slot, sourceStart: 0, span: slot, rate: 1)
            }
            clips.append(TimelineBenchClip(start: start, end: start + slot, window: window))
        }
        let total = Double(kinds.count) * slot
        try await assertDetectorSeesBlankTiles(clips, in: directory)

        // The import writes each file's poster (`BackgroundUploads`) before the editor ever opens it.
        let importBegan = ContinuousClock.now
        for clip in clips { await KriaSourceFilmstripLoader.shared.store.posters.prepare(for: clip.window.url) }
        let posterMs = Int((ContinuousClock.now - importBegan) / .milliseconds(1))
        await KriaSourceFilmstripLoader.shared.resetForTesting()

        let model = TimelineBenchLaneModel()
        let geometry = TimelineBenchGeometry()
        let host = TimelineBenchHost(TimelineBenchLane(model: model, clips: clips, geometry: geometry))
        defer { host.close() }

        // Cold open, a steady scroll into unseen footage, a flick, an immediate reversal and the trip home.
        let slowForward = 0.45 * total, flickEnd = 0.92 * total
        let phases: [(name: String, from: Double, to: Double, seconds: Double)] = [
            ("cold-open", 0, 0, 0.8),
            ("scroll-forward", 0, slowForward, slowForward / 2.5),
            ("flick", slowForward, flickEnd, (flickEnd - slowForward) / 30),
            ("reverse", flickEnd, slowForward, (flickEnd - slowForward) / 30),
            ("back-home", slowForward, 0, slowForward / 3),
            ("rest", 0, 0, 0.3),
        ]

        typealias Key = TimelineBenchGeometry.TileKey
        var loadedOnce = Set<Key>(), previous: [Key: Bool] = [:]
        var entries: [String: (cold: Int, coldMiss: Int, warm: Int, warmMiss: Int)] = [:]
        var flashes = 0, blankTileFrames = 0, visibleTileFrames = 0, frames = 0
        var borrowed: [String: Int] = [:]
        var blankSince: [Key: Double] = [:], longestBlank = 0.0, coldOpenFilled: Double?, openBlank = (blank: 0, tiles: 0)
        let clock = ContinuousClock(), began = clock.now
        var phaseStart = 0.0
        for phase in phases {
            var tally = entries[phase.name] ?? (0, 0, 0, 0)
            while true {
                let now = (clock.now - began) / .seconds(1)
                let progress = phase.seconds > 0 ? min(1, (now - phaseStart) / phase.seconds) : 1
                model.time = min(total, max(0, phase.from + (phase.to - phase.from) * progress))
                let tiles = geometry.visibleTiles(clips, time: model.time)
                let blank = host.blankTiles(at: tiles.map(\.center))
                frames += 1
                var current: [Key: Bool] = [:]
                for (index, tile) in tiles.enumerated() {
                    let isBlank = blank[index]
                    current[tile.key] = isBlank
                    visibleTileFrames += 1
                    if isBlank { blankTileFrames += 1 }
                    if previous[tile.key] == nil {
                        if loadedOnce.contains(tile.key) {
                            tally.warm += 1
                            if isBlank { tally.warmMiss += 1 }
                        } else {
                            tally.cold += 1
                            if isBlank {
                                tally.coldMiss += 1
                            } else if let request = geometry.request(tile.key, clips: clips),
                                      !KriaSourceFilmstripLoader.shared.store.contains(request) {
                                borrowed[phase.name, default: 0] += 1
                            }
                        }
                    } else if previous[tile.key] == false, isBlank {
                        flashes += 1
                    }
                    if isBlank {
                        if blankSince[tile.key] == nil { blankSince[tile.key] = now }
                    } else {
                        loadedOnce.insert(tile.key)
                        if let since = blankSince.removeValue(forKey: tile.key) { longestBlank = max(longestBlank, now - since) }
                    }
                }
                for key in blankSince.keys where current[key] == nil { blankSince[key] = nil }
                if frames == 1 { openBlank = (blank.filter { $0 }.count, blank.count) }
                if phase.name == "cold-open", coldOpenFilled == nil, !blank.contains(true) { coldOpenFilled = now - phaseStart }
                previous = current
                if progress >= 1 { break }
                try await Task.sleep(for: .milliseconds(16))
            }
            entries[phase.name] = tally
            phaseStart = (clock.now - began) / .seconds(1)
        }
        for (key, since) in blankSince { _ = key; longestBlank = max(longestBlank, phaseStart - since) }

        let stats = await KriaSourceFilmstripLoader.shared.stats
        host.close()

        // A flick straight after opening: how much of the lane is decoded by then, and what the rest shows.
        let fresh = try await flickAfterOpen(clips, geometry: geometry, flickEnd: flickEnd)
        // The same flick when every decode takes 75 ms longer: hosted CI failed at about 86 ms per decode, and a slow
        // phone decodes like that (KRI-1788 matched replay, 13 December). Posters need no decoding, so it must hold.
        let slowLoader = KriaSourceFilmstripLoader.shared
        await slowLoader.setAfterDecodeForTesting { _ in try? await Task.sleep(for: .milliseconds(75)) }
        let slowResult: Result<(FlickTally, ServedOpen), Error>
        do {
            let slow = try await flickAfterOpen(clips, geometry: geometry, flickEnd: flickEnd)
            // The first open of the same footage downloaded from the server: no import, no poster cached before it.
            let served = try await serverDownloadFirstOpen(clips, in: directory, geometry: geometry, flickEnd: flickEnd)
            slowResult = .success((slow, served))
        } catch {
            slowResult = .failure(error)
        }
        await slowLoader.setAfterDecodeForTesting(nil)
        let (slow, served) = try slowResult.get()
        var report: [String: Any] = [
            "media": "\(spec.width)x\(spec.height) \(spec.hevc ? "hevc" : "h264") \(kinds.joined(separator: ","))",
            "frames": frames, "visible_tile_frames": visibleTileFrames, "blank_tile_frames": blankTileFrames,
            "reload_flashes": flashes, "longest_visible_blank_ms": Int(longestBlank * 1000),
            "cold_open_all_visible_ms": coldOpenFilled.map { Int($0 * 1000) } ?? -1,
            "loader_requests": stats.requests, "loader_raw_hits": stats.rawHits,
            "loader_normalized_hits": stats.normalizedHits, "loader_decodes": stats.decodes,
            "loader_duplicate_decodes": stats.duplicateDecodes, "loader_cancelled": stats.cancelled,
            "loader_wait_ms": Int(stats.waitSeconds * 1000), "loader_decode_ms": Int(stats.decodeSeconds * 1000),
            "loader_idle_decodes": stats.idleDecodes,
            "flick-after-open": "cold \(fresh.blank)/\(fresh.cold) blank on entry, flick starts 0.8 s after opening",
            "flick-after-open_borrowed_on_entry": fresh.borrowed,
            "flick-after-open_poster_on_entry": fresh.poster,
            "flick-after-open-slow-decode": "cold \(slow.blank)/\(slow.cold) blank on entry, each decode held 75 ms",
            "flick-after-open-slow-decode_poster_on_entry": slow.poster,
            "open_first_frame": "\(openBlank.blank)/\(openBlank.tiles) blank",
            "import_posters_ms": posterMs,
            "server-download-first-open": "\(served.tally.openBlank)/\(served.tally.openTiles) blank on the first frame; flick 0.8 s after opening cold \(served.tally.blank)/\(served.tally.cold) blank on entry, each decode held 75 ms",
            "server-download-first-open_poster_on_entry": served.tally.poster,
            "server_download_resolve_ms": served.resolveMs,
        ]
        for phase in phases.map(\.name) {
            let tally = entries[phase] ?? (0, 0, 0, 0)
            report[phase] = "cold \(tally.coldMiss)/\(tally.cold) blank on entry (\(borrowed[phase] ?? 0) borrowed), warm \(tally.warmMiss)/\(tally.warm) blank on entry"
        }
        let json = try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])
        print("KRI1788-THUMBS " + String(decoding: json, as: UTF8.self))
        let attachment = XCTAttachment(data: json, uniformTypeIdentifier: "public.json")
        attachment.name = "kri1788-thumbnails"
        attachment.lifetime = .keepAlways
        add(attachment)

        let warmMisses = entries.values.reduce(0) { $0 + $1.warmMiss }
        XCTAssertEqual(warmMisses, 0, "A tile that already showed its picture must not come back blank")
        XCTAssertEqual(flashes, 0, "A tile on screen must not blank out again")
        XCTAssertEqual(stats.duplicateDecodes, 0, "A return trip must reuse decoded pictures instead of decoding again")
        let steady = entries["scroll-forward"] ?? (0, 0, 0, 0)
        XCTAssertEqual(steady.coldMiss, 0, "Tiles just past the edge must be ready before a steady scroll shows them")
        let flick = entries["flick"] ?? (0, 0, 0, 0)
        XCTAssertEqual(flick.coldMiss, 0, "A fast scroll into footage not yet shown must find its tiles decoded")
        XCTAssertEqual(fresh.blank, 0, "A flick 0.8 s after opening must not meet blank tiles")
        XCTAssertEqual(openBlank.blank, 0, "Opening must show no blank tile, before any frame of its own decodes")
        XCTAssertGreaterThan(openBlank.tiles, 0)
        XCTAssertEqual(slow.blank, 0, "A flick 0.8 s after opening must not meet blank tiles when decoding is slow")
        XCTAssertGreaterThan(served.tally.openTiles, 0)
        XCTAssertEqual(served.tally.openBlank, 0, "The first open of a server download must show no blank tile")
        XCTAssertEqual(served.tally.blank, 0, "A flick 0.8 s after the first open of a server download must not meet blank tiles")
    }

    /// `openTiles`/`openBlank`: the tiles on the first frame of the open, before anything can have decoded.
    struct FlickTally { var cold = 0, blank = 0, borrowed = 0, poster = 0, openTiles = 0, openBlank = 0 }
    struct ServedOpen { var tally: FlickTally; var resolveMs: Int }

    /// Serves the clips from a storage bucket and resolves them as the editor does for media it does not have
    /// (`NativeEditorSourceResolver`: download, import into the preview cache), then opens a lane over the downloaded
    /// files. Nothing has seen those files before, so any poster comes from the open itself.
    private func serverDownloadFirstOpen(_ clips: [TimelineBenchClip], in directory: URL, geometry: TimelineBenchGeometry,
                                         flickEnd: Double) async throws -> ServedOpen {
        let root = directory.appendingPathComponent("served", isDirectory: true)
        TimelineBucketProtocol.files = Dictionary(uniqueKeysWithValues: clips.enumerated().map {
            ("/bucket/\($0.offset)/\($0.element.window.url.lastPathComponent)", $0.element.window.url)
        })
        defer { TimelineBucketProtocol.files = [:] }
        let pool = NativeEditorSourcePool(clips: clips.indices.map { index in
            .init(clipIndex: index, nativeSource: .init(mediaID: "served-\(index)", sourceURL: URL(string:
                "https://bucket.example/bucket/\(index)/\(clips[index].window.url.lastPathComponent)")!, original: nil,
                localRequired: false))
        }, baseGeneration: "served-1")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [TimelineBucketProtocol.self]
        let resolver = NativeEditorSourceResolver(project: ProjectDirectory(root: root.appendingPathComponent("project")),
            cacheDirectory: root.appendingPathComponent("cache"), jobID: UUID(), identityKeyed: true,
            downloads: URLSession(configuration: configuration))
        let began = ContinuousClock.now
        let resolved = try await resolver.resolve(pool, generation: "served-1")
        let resolveMs = Int((ContinuousClock.now - began) / .milliseconds(1))
        let downloaded = try clips.enumerated().map { index, clip in
            let window = clip.window, url = try XCTUnwrap(resolved[index]?.url)
            XCTAssertTrue(url.path.hasPrefix(root.path), "The lane must read the downloaded copy, not the fixture")
            return TimelineBenchClip(start: clip.start, end: clip.end, window: TimelineSourceWindow(
                url: url, start: window.start, end: window.end, sourceStart: window.sourceStart, span: window.span,
                rate: window.rate, loops: window.loops))
        }
        return ServedOpen(tally: try await flickAfterOpen(downloaded, geometry: geometry, flickEnd: flickEnd), resolveMs: resolveMs)
    }

    /// Opens a new lane on a cleared loader (posters stay on disk, as after a relaunch) and flicks to `flickEnd` at
    /// 30 s/s from 0.8 s after opening, counting each tile when it first comes into view.
    private func flickAfterOpen(_ clips: [TimelineBenchClip], geometry: TimelineBenchGeometry,
                                flickEnd: Double) async throws -> FlickTally {
        typealias Key = TimelineBenchGeometry.TileKey
        await KriaSourceFilmstripLoader.shared.resetForTesting()
        let store = KriaSourceFilmstripLoader.shared.store
        let model = TimelineBenchLaneModel()
        let host = TimelineBenchHost(TimelineBenchLane(model: model, clips: clips, geometry: geometry))
        defer { host.close() }
        var seen = Set<Key>(), tally = FlickTally()
        let clock = ContinuousClock(), began = clock.now
        let openFor = 0.8, flickFor = flickEnd / 30
        while true {
            let now = (clock.now - began) / .seconds(1)
            model.time = min(flickEnd, max(0, (now - openFor) * 30))
            let tiles = geometry.visibleTiles(clips, time: model.time)
            let blank = host.blankTiles(at: tiles.map(\.center))
            if tally.openTiles == 0 { (tally.openTiles, tally.openBlank) = (blank.count, blank.filter { $0 }.count) }
            for (index, tile) in tiles.enumerated() where seen.insert(tile.key).inserted && now >= openFor {
                tally.cold += 1
                guard !blank[index] else { tally.blank += 1; continue }
                guard let request = geometry.request(tile.key, clips: clips), !store.contains(request) else { continue }
                if store.nearest(to: request) != nil { tally.borrowed += 1 } else { tally.poster += 1 }
            }
            if now >= openFor + flickFor { break }
            try await Task.sleep(for: .milliseconds(16))
        }
        return tally
    }

    /// A "no blank tile" result proves nothing unless the detector sees blank tiles where nothing can be drawn yet: the
    /// first frame of a lane over copies no import has seen (no poster) and nothing has decoded.
    private func assertDetectorSeesBlankTiles(_ clips: [TimelineBenchClip], in directory: URL) async throws {
        let unseen = directory.appendingPathComponent("unseen", isDirectory: true)
        try FileManager.default.createDirectory(at: unseen, withIntermediateDirectories: true)
        let copies = try clips.map { clip in
            let window = clip.window, copy = unseen.appendingPathComponent(window.url.lastPathComponent)
            try FileManager.default.copyItem(at: window.url, to: copy)
            return TimelineBenchClip(start: clip.start, end: clip.end, window: TimelineSourceWindow(
                url: copy, start: window.start, end: window.end, sourceStart: window.sourceStart, span: window.span,
                rate: window.rate, loops: window.loops))
        }
        await KriaSourceFilmstripLoader.shared.resetForTesting()
        let geometry = TimelineBenchGeometry()
        let host = TimelineBenchHost(TimelineBenchLane(model: TimelineBenchLaneModel(), clips: copies, geometry: geometry))
        defer { host.close() }
        let blank = host.blankTiles(at: geometry.visibleTiles(copies, time: 0).map(\.center))
        XCTAssertFalse(blank.isEmpty)
        XCTAssertTrue(blank.allSatisfy { $0 }, "Detector check: with no poster, nothing can be drawn on the first frame")
    }
}

/// A storage bucket for `serverDownloadFirstOpen`: each path serves its file with the content type a bucket sends.
private final class TimelineBucketProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var files: [String: URL] = [:]

    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == "bucket.example" }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let url = request.url, let file = Self.files[url.path], let data = try? Data(contentsOf: file),
              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: [
                  "Content-Type": file.pathExtension == "png" ? "image/png" : "video/mp4"]) else {
            client?.urlProtocol(self, didFailWithError: URLError(.fileDoesNotExist))
            return
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
