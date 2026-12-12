import SwiftUI
import XCTest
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
        var blankSince: [Key: Double] = [:], longestBlank = 0.0, coldOpenFilled: Double?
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
                if frames == 1 {
                    XCTAssertTrue(blank.allSatisfy { $0 }, "Detector check: nothing can be decoded before the first frame")
                }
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

        // A flick straight after opening: how much of the lane the background plan has decoded by then.
        await KriaSourceFilmstripLoader.shared.resetForTesting()
        let freshModel = TimelineBenchLaneModel()
        let fresh = TimelineBenchHost(TimelineBenchLane(model: freshModel, clips: clips, geometry: geometry))
        defer { fresh.close() }
        var freshSeen = Set<Key>(), freshCold = 0, freshColdBlank = 0, freshBorrowed = 0
        let freshBegan = clock.now
        let openFor = 0.8, flickFor = flickEnd / 30
        while true {
            let now = (clock.now - freshBegan) / .seconds(1)
            freshModel.time = min(flickEnd, max(0, (now - openFor) * 30))
            let tiles = geometry.visibleTiles(clips, time: freshModel.time)
            let blank = fresh.blankTiles(at: tiles.map(\.center))
            for (index, tile) in tiles.enumerated() where freshSeen.insert(tile.key).inserted && now >= openFor {
                freshCold += 1
                if blank[index] {
                    freshColdBlank += 1
                } else if let request = geometry.request(tile.key, clips: clips),
                          !KriaSourceFilmstripLoader.shared.store.contains(request) {
                    freshBorrowed += 1
                }
            }
            if now >= openFor + flickFor { break }
            try await Task.sleep(for: .milliseconds(16))
        }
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
            "flick-after-open": "cold \(freshColdBlank)/\(freshCold) blank on entry, flick starts 0.8 s after opening",
            "flick-after-open_borrowed_on_entry": freshBorrowed,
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
        XCTAssertEqual(freshColdBlank, 0, "A flick 0.8 s after opening must not meet blank tiles")
    }
}
