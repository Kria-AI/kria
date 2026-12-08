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
                            if isBlank { tally.coldMiss += 1 }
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
        var report: [String: Any] = [
            "media": "\(spec.width)x\(spec.height) \(spec.hevc ? "hevc" : "h264") \(kinds.joined(separator: ","))",
            "frames": frames, "visible_tile_frames": visibleTileFrames, "blank_tile_frames": blankTileFrames,
            "reload_flashes": flashes, "longest_visible_blank_ms": Int(longestBlank * 1000),
            "cold_open_all_visible_ms": coldOpenFilled.map { Int($0 * 1000) } ?? -1,
            "loader_requests": stats.requests, "loader_raw_hits": stats.rawHits,
            "loader_normalized_hits": stats.normalizedHits, "loader_decodes": stats.decodes,
            "loader_duplicate_decodes": stats.duplicateDecodes, "loader_cancelled": stats.cancelled,
            "loader_wait_ms": Int(stats.waitSeconds * 1000), "loader_decode_ms": Int(stats.decodeSeconds * 1000),
        ]
        for phase in phases.map(\.name) {
            let tally = entries[phase] ?? (0, 0, 0, 0)
            report[phase] = "cold \(tally.coldMiss)/\(tally.cold) blank on entry, warm \(tally.warmMiss)/\(tally.warm) blank on entry"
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
    }
}
