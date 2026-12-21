import AVFoundation
import Combine
import KriaMediaEngine
import SwiftUI
import XCTest
@testable import Kria

/// KRI-1788, live preview during a timeline drag. Failure modes written down before the change:
/// - The shown frame trails the finger by a full decode (or more) on every step of a continuous drag.
/// - On a reversal the preview finishes the obsolete direction's decode first, so it pauses, or shows a frame
///   from the old direction (a backward jump away from the finger).
/// - A late frame for an earlier position replaces a newer one.
/// - Letting go at a cut settles on the neighbouring clip, or on a frame one step off.
/// - Thumbnail decoding running at the same time starves the preview's decodes.
///
/// Review follow-up (Tadic, 8 and 11 December): heavy media missed the 50 ms p95, the metric could credit a frame the
/// finger had already left, and the hosted run had a back-and-forth leg with no new frame. Written down before the
/// in-order reads:
/// - Each frame of a slow drag still costs a key-frame-to-frame decode, so heavy media cannot reach 50 ms.
/// - A read started for one direction keeps decoding after a turn and delays the new direction's frames.
/// - A read restarts on every finger sample during a fast drag and never delivers a frame.
/// - Read frames evict the frames a turn or a return trip needs, or the cache grows past its budget.
/// - A read's late frame for the old composition, or for a position the finger left, reaches the screen.
/// - A read running at release delays the exact still, or a read frame replaces it afterwards.
/// - A shown frame is counted as on time although the finger has moved on (the displayed frame's distance from the
///   finger at that moment is now measured separately).
///
/// Second review follow-up (Tadic, 12 December): the flick (65–107 ms) and the turns right after it (54–71 ms) still
/// missed 50 ms. Failure modes for keyframe-aimed lanes:
/// - Every flick frame is a decode from its keyframe, so frames land too far apart to follow 400 frames a second.
/// - Keyframe positions are wrong for a trimmed or moved segment, so the lane pays a full decode and gains nothing.
/// - The keyframe lane's first render sets up its decoder at the start of the flick.
/// - Renders aimed far ahead for the flick are still running when the finger stops and turns, delaying its frames.
/// - A keyframe rendered ahead shows before the finger reaches it (counted as a frame moving away).
/// Found on CI's slower simulator (12 December): with thumbnails loading, no new frame for 1.5 s after the flick.
/// - A read slows down on a busy device, but lanes keep skipping the frames it has yet to deliver, so nothing renders.
/// - The keyframe lane's generator, made on the drag's first sample, delays the next samples enough that a burst reads
///   as a fast move.
///
/// KRI-1895, with the stricter back-and-forth rule of KRI-1861 (`Pace`): it failed about 4 drives in 40 with thumbnails
/// loading, each a turn right after the flick with no new frame for 0.4-1.1 s while the flick's tiles decoded on the
/// one shared tile decoder. A moving drag now holds tile decodes (`TimelineThumbnailDragGate`).
/// The edit is real: draft slots compiled by `NativeEditorRenderCompiler`, played through `LivePreviewComposition`
/// (the editor's compositor), scrubbed through `NativeEditorSession.scrub(to:)` with the production frame renderer.
/// Every shown frame is identified from its pixels, never from the timestamp the session reports.
@MainActor
final class TimelineScrubFollowTests: XCTestCase {
    private var subscriptions: Set<AnyCancellable> = []

    func testPreviewFollowsDragsAndReversalsAndSettlesOnTheCutFrame() async throws {
        let spec = TimelineBenchmarkMedia.Spec.current
        let bench = ProcessInfo.processInfo.environment["KRIA_TIMELINE_BENCH"] == "1"
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-scrub-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let count = bench ? 6 : 3
        var urls: [URL] = []
        for index in 0..<count {
            let url = directory.appendingPathComponent("clip-\(index).mp4")
            try await TimelineBenchmarkMedia.writeVideo(to: url, clip: index, spec: spec)
            urls.append(url)
        }
        let slot = spec.seconds - 1
        let fps = Double(spec.fps)
        // What import does for each clip (`TimelineScrubCopies`), measured for its cost and size.
        let copyBegan = ContinuousClock.now
        var copyBytes = 0
        // A store of its own: the shared one may still be copying other tests' clips.
        let copies = TimelineScrubCopies()
        for url in urls {
            let made = try await bounded("the scrub copy of \(url.lastPathComponent)") { await copies.prepare(for: url) }
            let copy = try XCTUnwrap(made, "A scrub copy of \(url.lastPathComponent)")
            copyBytes += try XCTUnwrap(copy.resourceValues(forKeys: [.fileSizeKey]).fileSize)
        }
        let copyMs = Int((ContinuousClock.now - copyBegan) / .milliseconds(1))
        let footageMinutes = Double(count) * spec.seconds / 60

        var reports: [[String: Any]] = []
        for thumbnails in [false, true] {
            let rig = try await Rig.make(urls: urls, slot: slot)
            var lane: TimelineBenchHost?
            let laneModel = TimelineBenchLaneModel()
            if thumbnails {
                await KriaSourceFilmstripLoader.shared.resetForTesting()
                let clips = urls.enumerated().map { index, url in
                    let start = Double(index) * slot
                    return TimelineBenchClip(start: start, end: start + slot, window: TimelineSourceWindow(
                        url: url, start: start, end: start + slot, sourceStart: 0, span: slot, rate: 1))
                }
                lane = TimelineBenchHost(TimelineBenchLane(model: laneModel, clips: clips, geometry: TimelineBenchGeometry()))
            }
            defer { lane?.close() }
            let pace = Pace(turnCost: try await reversalRenderSeconds(rig: rig, fps: fps))
            let trace = try await drive(rig: rig, slot: slot, fps: fps, leg: pace.leg) { laneModel.time = $0 }
            let (values, legs) = trace.report(fps: fps, framesPerSlot: Int((slot * fps).rounded()), pace: pace)
            var report = values
            report["thumbnails_loading"] = thumbnails
            report["scrub_copies_import_ms_per_minute"] = Int(Double(copyMs) / footageMinutes)
            report["scrub_copies_composition_build_ms"] = rig.copiesBuildMs
            report["scrub_copies_mb_per_minute"] = (Double(copyBytes) / 1e6 / footageMinutes * 10).rounded() / 10
            let release = try await releasedFrameAgainstOriginal(rig: rig)
            report["release_frame_difference_from_original"] = release.original
            report["release_frame_difference_from_copy"] = release.copy
            report["media"] = "\(spec.width)x\(spec.height) \(spec.hevc ? "hevc" : "h264") x\(count), gop \(spec.keyFrameInterval)"
            reports.append(report)

            XCTAssertEqual(trace.settled, trace.expected, "Letting go just after the cut must show that exact frame")
            XCTAssertLessThan(release.original, 1, "The frame shown on release must be the original's, not the scrub copy's")
            XCTAssertEqual(report["stale_jumps"] as? Int, 0, "A frame must never move the preview away from the finger")
            // Each leg lasts half again two turn renders on this machine (`Pace`), so every leg is held to the rule and
            // none is decided by timer jitter at its limit; the first turn after the flick has its own budget (KRI-1861).
            // The message names each failing leg, its length against its limit and what the screen showed.
            let failing = legs.filter(\.fails)
            XCTAssertTrue(failing.isEmpty, "Every leg of a rapid back-and-forth must show a new frame, the first turn after the flick"
                          + " within \(Int(pace.postFlickBudget * 1000)) ms (thumbnails \(thumbnails ? "loading" : "off")): "
                          + failing.map(\.description).joined(separator: "; "))
            if ProcessInfo.processInfo.environment["KRIA_TIMELINE_GATE"] == "1" {
                XCTAssertLessThanOrEqual(report["input_to_frame_p95_ms"] as? Double ?? .infinity, 50)
                // Review acceptance (12 December): the flick, and the turns right after it, each on its own.
                let byPhase = report["input_to_frame_p95_ms_by_phase"] as? [String: Double] ?? [:]
                for phase in ["flick", "back_and_forth"] {
                    XCTAssertLessThanOrEqual(byPhase[phase] ?? .infinity, 50, "Input to frame p95 during \(phase)")
                }
            }
        }
        let json = try JSONSerialization.data(withJSONObject: reports, options: [.sortedKeys])
        print("KRI1788-SCRUB " + String(decoding: json, as: UTF8.self))
        let attachment = XCTAttachment(data: json, uniformTypeIdentifier: "public.json")
        attachment.name = "kri1788-scrub"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// KRI-1861 red control: the back-and-forth rule above still fails a preview that stops following. The session shows
    /// no new drag still (`withholdsScrubStillsForTesting`) for one leg well after the flick, then from the first turn
    /// after the flick until release. Sizing legs from this machine's speed and giving that turn its own budget must
    /// not have made either unfailable.
    func testTheBackAndForthRuleFailsWhenThePreviewStopsFollowing() async throws {
        let spec = TimelineBenchmarkMedia.Spec()
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1861-red-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let copies = TimelineScrubCopies()
        var urls: [URL] = []
        for index in 0..<3 {
            let url = directory.appendingPathComponent("clip-\(index).mp4")
            try await TimelineBenchmarkMedia.writeVideo(to: url, clip: index, spec: spec)
            let made = try await bounded("the scrub copy of \(url.lastPathComponent)") { await copies.prepare(for: url) }
            XCTAssertNotNil(made, "A scrub copy of \(url.lastPathComponent)")
            urls.append(url)
        }
        let slot = spec.seconds - 1, fps = Double(spec.fps)
        let framesPerSlot = Int((slot * fps).rounded())
        let rig = try await Rig.make(urls: urls, slot: slot)
        let pace = Pace(turnCost: try await reversalRenderSeconds(rig: rig, fps: fps))

        // Leg 4 begins three legs (4.5 floors) after the first turn after the flick, past that turn's own wait for a frame
        // (0.24-0.63 s on CI, against 4.5 floors of 0.75-1.3 s), so it is held to the rule.
        let quiet = try await drive(rig: rig, slot: slot, fps: fps, leg: pace.leg, withholding: 4...4) { _ in }
        let quietLegs = quiet.report(fps: fps, framesPerSlot: framesPerSlot, pace: pace).legs
        let fourth = try XCTUnwrap(quietLegs.first { $0.number == 4 })
        XCTAssertEqual(fourth.verdict, .silent, "A leg with no new frame fails: \(fourth)")

        let fresh = try await Rig.make(urls: urls, slot: slot)
        let stalled = try await drive(rig: fresh, slot: slot, fps: fps, leg: pace.leg, withholding: 1...6) { _ in }
        let first = try XCTUnwrap(stalled.report(fps: fps, framesPerSlot: framesPerSlot, pace: pace).legs.first)
        XCTAssertEqual(first.verdict, .overBudget, "A first turn after the flick that shows nothing fails its budget: \(first)")
    }

    /// Mean per-channel difference (0-255) of the still shown after release from the same frame rendered fresh from
    /// the original composition, and from the scrub copies' composition for contrast.
    private func releasedFrameAgainstOriginal(rig: Rig) async throws -> (original: Double, copy: Double) {
        let shown = try XCTUnwrap(rig.session.scrubPreviewFrame?.cgImage, "A still after release")
        let time = CMTime(seconds: try XCTUnwrap(rig.session.scrubPreviewTime), preferredTimescale: 600)
        let size = CGSize(width: shown.width, height: shown.height)
        let item = rig.preview.preview.playerItem
        let original = try await Self.render(item.asset, item.videoComposition, at: time, size: size)
        var urls: [String: URL] = [:]
        let snapshot = rig.preview.exportSnapshot()
        for (id, url) in snapshot.assetURLs { urls[id] = TimelineScrubCopies.copy(for: url) ?? url }
        var recipe = snapshot.recipe
        recipe.audio.duckOriginalDuringMusic = false
        let copies = try await LivePreviewComposition(recipe: recipe, assetURLs: urls)
        let copy = try await Self.render(copies.preview.playerItem.asset, copies.preview.playerItem.videoComposition, at: time, size: size)
        return (TimelineBenchmarkMedia.meanDifference(shown, original), TimelineBenchmarkMedia.meanDifference(shown, copy))
    }

    private nonisolated static func render(_ asset: AVAsset, _ composition: AVVideoComposition?, at time: CMTime,
                                           size: CGSize) async throws -> CGImage {
        let generator = AVAssetImageGenerator(asset: asset)
        generator.videoComposition = composition
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = size
        return try await generator.image(at: time).image
    }

    // MARK: - Gesture

    private struct Segment { let from: Double; let to: Double; let seconds: Double; var phase = "" }

    /// `leg`: how long each back-and-forth leg lasts (`Pace.leg`). `withholding`: the legs (numbered from the first turn)
    /// during which the session shows no new drag still, for the red control.
    private func drive(rig: Rig, slot: Double, fps: Double, leg: Double, withholding: ClosedRange<Int>? = nil,
                       scroll: (Double) -> Void) async throws -> Trace {
        let cut1 = slot, cut2 = 2 * slot
        let release = cut2 + 2.25 / fps
        // A slow drag across a cut, a flick, a rapid back-and-forth, a slow drag back over the next cut, then a quick
        // turn onto a known frame just after it.
        var segments = [Segment(from: cut1 - 1.2, to: cut1 + 1.2, seconds: 2.0, phase: "slow_drag"),
                        Segment(from: cut1 + 1.2, to: cut2 + 1.0, seconds: 0.35, phase: "flick")]
        let pivot = cut2 + 1.0
        for half in 0..<6 {
            let up = half.isMultiple(of: 2)
            let from = half == 0 ? pivot : (up ? pivot - 0.4 : pivot + 0.4)
            segments.append(Segment(from: from, to: up ? pivot + 0.4 : pivot - 0.4, seconds: half == 0 ? 0.1 : leg,
                                    phase: "back_and_forth"))
        }
        segments.append(Segment(from: pivot - 0.4, to: cut2 - 0.6, seconds: 1.4, phase: "slow_back"))
        segments.append(Segment(from: cut2 - 0.6, to: release, seconds: 0.25, phase: "quick_turn"))

        var trace = Trace(expected: .init(clip: 2, frame: 2))
        let clock = ContinuousClock(), began = clock.now
        func now() -> Double { (clock.now - began) / .seconds(1) }
        rig.session.$scrubPreviewFrame.sink { image in
            guard let cgImage = image?.cgImage else { return }
            trace.shown.append((now(), TimelineBenchmarkMedia.identity(of: cgImage)))
        }.store(in: &subscriptions)
        defer { subscriptions.removeAll() }

        // Start from a settled frame before the cut, the way a creator starts a drag from a paused edit.
        rig.session.seek(to: segments[0].from)
        await rig.session.finishScrubFramesForTesting()
        scroll(segments[0].from)
        trace.shown.removeAll()
        trace.start = now()
        // The settled frame is on screen when the drag begins, so a first input on that frame waits for nothing.
        if let settled = rig.session.scrubPreviewFrame?.cgImage {
            trace.shown.append((trace.start, TimelineBenchmarkMedia.identity(of: settled)))
        }
        for (index, segment) in segments.enumerated() {
            let segmentStart = now()
            if index > 0 {
                let previous = segments[index - 1]
                let before = previous.to - previous.from, after = segment.to - segment.from
                if before * after < 0 { trace.reversals.append((segmentStart, after > 0 ? 1 : -1, segment.phase)) }
            }
            if let withholding { rig.session.withholdsScrubStillsForTesting = withholding.contains(trace.reversals.count) }
            while true {
                let progress = min(1, (now() - segmentStart) / segment.seconds)
                let position = segment.from + (segment.to - segment.from) * progress
                trace.inputs.append((now(), position, segment.phase))
                scroll(position)
                rig.session.scrub(to: position)
                if progress >= 1 { break }
                try await Task.sleep(for: .microseconds(16_667))
            }
        }
        trace.release = now()
        rig.session.withholdsScrubStillsForTesting = false
        rig.session.finishScrubbing()
        let deadline = now() + 3
        while now() < deadline, trace.shown.last?.identity != trace.expected || now() < trace.release + 0.5 {
            try await Task.sleep(for: .milliseconds(10))
        }
        await rig.session.finishScrubFramesForTesting()
        trace.settled = rig.session.scrubPreviewFrame?.cgImage.flatMap(TimelineBenchmarkMedia.identity)
        return trace
    }

    // MARK: - Measurements

    /// What a reversal costs this machine before any design can show the new direction: a lane-sized render
    /// cancelled mid-decode (the old direction's frame), then a render elsewhere on the same generator. A leg shorter
    /// than two of these cannot show a new frame however lanes are scheduled; a CI runner without hardware decode
    /// measured about a second for the first turn after a flick, a Mac simulator tens of milliseconds.
    private func reversalRenderSeconds(rig: Rig, fps: Double) async throws -> Double {
        let item = try XCTUnwrap(rig.session.player?.currentItem)
        let composition = try XCTUnwrap(item.videoComposition)
        let generator = AVAssetImageGenerator(asset: item.asset)
        generator.videoComposition = composition
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = CGSize(width: 360, height: 640)
        let duration = try await item.asset.load(.duration).seconds
        func time(_ fraction: Double) -> CMTime {
            CMTime(value: CMTimeValue((duration * fraction * fps).rounded(.down)), timescale: CMTimeScale(fps))
        }
        let clock = ContinuousClock()
        var samples: [Double] = []
        for step in 0..<5 {
            // Mid-GOP spots on different clips, so neither render reuses the other's decode.
            let abandoned = Task { @MainActor in
                try await NativePreviewImageRequest.render(generator: generator, time: time((Double(step) + 0.45) / 5))
            }
            try await Task.sleep(for: .milliseconds(5))
            abandoned.cancel()
            let began = clock.now
            let elsewhere = ((Double(step) + 0.45) / 5 + 0.4).truncatingRemainder(dividingBy: 1)
            _ = try await NativePreviewImageRequest.render(generator: generator, time: time(elsewhere))
            samples.append((clock.now - began) / .seconds(1))
            _ = await abandoned.result
        }
        return TimelineBenchStats.percentile(samples, 0.5)
    }

    /// How fast the back-and-forth goes on this machine, and what it is held to (KRI-1861). Failure modes written down
    /// before the change: a leg barely longer than its limit is passed or failed by timer jitter (CI: 200 ms legs
    /// against limits of 212-286 ms); the idle calibration misses what the first turn after the flick costs (the preview
    /// is still catching up on the flick); a longer leg or a looser rule lets a preview that stopped following pass.
    private struct Pace {
        /// Two turn renders (`reversalRenderSeconds`): a leg shorter than this cannot show a new frame on this machine
        /// however lanes are scheduled. About 80 ms on a Mac simulator, 160-290 ms on a CI runner.
        let legFloor: Double
        /// Each back-and-forth leg lasts half again the floor, so every leg is held to the rule; never under the 200 ms
        /// the gesture was designed with (a Mac keeps the measured gesture).
        var leg: Double { max(0.2, 1.5 * legFloor) }
        /// The first turn after the flick, counted to the first frame shown after it: about a second on a CI runner
        /// without hardware decode (the flick's backlog), tens of milliseconds on a Mac. 1.5 s, or three floors on a
        /// machine slower still.
        var postFlickBudget: Double { max(1.5, 3 * legFloor) }

        init(turnCost: Double) { legFloor = 2 * turnCost }
    }

    /// One leg of the gesture, from a turn to the next turn (or to release), as the screen showed it (KRI-1861).
    private struct Leg: CustomStringConvertible {
        /// `postFlick`: no new frame while the first turn after the flick was still waiting within its budget.
        /// `overBudget`: the first turn after the flick showed nothing within its budget.
        enum Verdict: String { case shown, short, silent, postFlick = "post_flick", overBudget = "over_budget" }
        let number: Int
        let phase: String
        /// When the turn came, from the start of the gesture.
        let at: Double
        let length: Double
        /// The shortest leg this one is held to.
        let limit: Double
        /// From the turn to the first frame the leg showed; nil when it showed none.
        let firstFrame: Double?
        /// The timeline frame on screen, and under the finger, at the turn.
        let display: Int?
        let finger: Int
        let verdict: Verdict

        var fails: Bool { verdict == .silent || verdict == .overBudget }
        var json: [String: Any] {
            ["leg": number, "phase": phase, "at_ms": Self.ms(at), "length_ms": Self.ms(length), "limit_ms": Self.ms(limit),
             "first_frame_ms": firstFrame.map(Self.ms) ?? -1, "display_frame": display ?? -1, "finger_frame": finger,
             "verdict": verdict.rawValue]
        }
        var description: String {
            "leg \(number) (\(phase)) at \(Self.ms(at)) ms, \(Self.ms(length)) ms long, limit \(Self.ms(limit)) ms: "
                + (firstFrame.map { "first new frame after \(Self.ms($0)) ms" } ?? "no new frame")
                + ", display f\(display.map(String.init) ?? "none") vs finger f\(finger) at the turn, \(verdict.rawValue)"
        }
        private static func ms(_ seconds: Double) -> Int { Int((seconds * 1000).rounded()) }
    }

    private struct Trace {
        typealias Identity = TimelineBenchmarkMedia.Identity
        let expected: Identity
        var start = 0.0
        var release = 0.0
        var inputs: [(time: Double, position: Double, phase: String)] = []
        var shown: [(time: Double, identity: Identity?)] = []
        var reversals: [(time: Double, direction: Int, phase: String)] = []
        var settled: Identity?

        func report(fps: Double, framesPerSlot: Int, pace: Pace) -> (values: [String: Any], legs: [Leg]) {
            let legFloor = pace.legFloor
            func timelineFrame(_ identity: Identity?) -> Int? { identity.map { $0.clip * framesPerSlot + $0.frame } }
            func fingerFrame(_ position: Double) -> Int { Int((position * fps + 1e-6).rounded(.down)) }
            let gesture = shown.filter { $0.time <= release }
            // What is on screen at a moment: the newest frame published at or before it.
            func display(at time: Double) -> Int? {
                var last: Int?
                for event in gesture where event.time <= time { last = timelineFrame(event.identity) ?? last }
                return last
            }
            func finger(at time: Double) -> Int {
                var position = inputs.first?.position ?? 0
                for input in inputs where input.time <= time { position = input.position }
                return fingerFrame(position)
            }

            // 1. Input to frame: from each finger sample until the screen shows a frame the finger has been on since.
            var latencies: [Double] = []
            var behind = 0
            for (index, input) in inputs.enumerated() {
                var low = fingerFrame(input.position), high = low
                if display(at: input.time) == low { latencies.append(0); continue }
                var caught: Double?
                var cursor = index
                for event in gesture where event.time > input.time {
                    while cursor + 1 < inputs.count, inputs[cursor + 1].time <= event.time {
                        cursor += 1
                        let frame = fingerFrame(inputs[cursor].position)
                        low = min(low, frame); high = max(high, frame)
                    }
                    if let frame = timelineFrame(event.identity), frame >= low, frame <= high { caught = event.time; break }
                }
                if let caught { latencies.append(caught - input.time) } else { behind += 1; latencies.append(release - input.time) }
            }

            // 2. Longest visible stall and stale jumps, sampled every 2 ms.
            var stall = 0.0, stallStart: Double?, lastShown: Int?, time = start
            var stale = 0
            var previousShown: Int?
            for event in gesture {
                guard let frame = timelineFrame(event.identity) else { continue }
                if let previousShown {
                    let target = finger(at: event.time)
                    if abs(frame - target) > abs(previousShown - target) + 1 { stale += 1 }
                }
                previousShown = frame
            }
            while time <= release {
                let shownFrame = display(at: time), target = finger(at: time)
                if shownFrame != lastShown { stallStart = nil; lastShown = shownFrame }
                if shownFrame != target {
                    if stallStart == nil { stallStart = time }
                    stall = max(stall, time - (stallStart ?? time))
                } else { stallStart = nil }
                time += 0.002
            }

            // 3. Reversals: time until the preview moves in the new direction, time until it shows the finger's frame
            // (within one frame of where the finger is at that moment), and legs with no new frame at all.
            var reversalLatencies: [Double] = []
            var reversalToFinger: [Int] = []
            var silentLegs = 0, shortSilentLegs = 0
            var legs: [Leg] = []
            // The first turn after the flick is held to its own budget, counted to the first frame shown after it; a leg
            // that begins while that turn is still waiting within the budget is part of it. Any later leg is held to the
            // rule, and so is every leg once the budget has run out.
            let firstTurnWait = reversals.first.flatMap { turn in gesture.first { $0.time > turn.time }.map { $0.time - turn.time } }
            let postFlickEnd = reversals.first.map { $0.time + min(firstTurnWait ?? .infinity, pace.postFlickBudget) } ?? start
            for (index, reversal) in reversals.enumerated() {
                let origin = display(at: reversal.time)
                let next = index + 1 < reversals.count ? reversals[index + 1].time : release
                let moved = gesture.first { event in
                    guard event.time > reversal.time, let frame = timelineFrame(event.identity), let origin else { return false }
                    return (frame - origin) * reversal.direction > 0
                }
                if let moved { reversalLatencies.append(moved.time - reversal.time) }
                let atFinger = gesture.first { event in
                    guard event.time > reversal.time, let frame = timelineFrame(event.identity) else { return false }
                    return abs(frame - finger(at: event.time)) <= 1
                }
                reversalToFinger.append(atFinger.map { Int((($0.time - reversal.time) * 1000).rounded()) } ?? -1)
                let firstFrame = gesture.first { $0.time > reversal.time && $0.time <= next }
                let length = next - reversal.time
                if firstFrame == nil {
                    silentLegs += 1
                    if length < legFloor { shortSilentLegs += 1 }
                }
                let verdict: Leg.Verdict
                if index == 0, (firstTurnWait ?? .infinity) > pace.postFlickBudget { verdict = .overBudget }
                else if firstFrame != nil { verdict = .shown }
                else if reversal.time < postFlickEnd { verdict = .postFlick }
                else if length < legFloor { verdict = .short }
                else { verdict = .silent }
                legs.append(Leg(number: index + 1, phase: reversal.phase, at: reversal.time - start, length: length,
                                limit: index == 0 ? pace.postFlickBudget : legFloor,
                                firstFrame: firstFrame.map { $0.time - reversal.time }, display: origin,
                                finger: finger(at: reversal.time), verdict: verdict))
            }

            // 4. What the screen shows against the finger at every moment: distance in frames, sampled every 2 ms.
            var distances: [Double] = []
            var distancesByPhase: [String: [Double]] = [:]
            var sample = start
            var phaseCursor = 0
            while sample <= release {
                while phaseCursor + 1 < inputs.count, inputs[phaseCursor + 1].time <= sample { phaseCursor += 1 }
                if let shownFrame = display(at: sample) {
                    let distance = Double(abs(shownFrame - finger(at: sample)))
                    distances.append(distance)
                    distancesByPhase[inputs[phaseCursor].phase, default: []].append(distance)
                }
                sample += 0.002
            }

            // Where the slow inputs are: the 95th percentile of each part of the gesture.
            var phases: [String: Double] = [:]
            for phase in Set(inputs.map(\.phase)) {
                let values = inputs.indices.filter { inputs[$0].phase == phase }.map { latencies[$0] }
                phases[phase] = (TimelineBenchStats.percentile(values, 0.95) * 1000).rounded()
            }
            // Each input over 50 ms: phase, ms since the gesture began, the finger's frame and how long it waited.
            let slowInputs = inputs.indices.filter { latencies[$0] > 0.05 }.map { index in
                "\(inputs[index].phase) @\(Int(((inputs[index].time - start) * 1000).rounded())) f\(fingerFrame(inputs[index].position)) \(Int((latencies[index] * 1000).rounded()))ms"
            }
            let settle = shown.first { $0.time >= release && $0.identity == expected }.map { $0.time - release }
            let unreadable = shown.filter { $0.identity == nil }.count
            let values: [String: Any] = [
                "inputs": inputs.count,
                "frames_shown": gesture.count,
                "updates_per_s": Double(gesture.count) / max(0.001, release - start),
                "input_to_frame_p50_ms": latencies.isEmpty ? 0 : TimelineBenchStats.percentile(latencies, 0.5) * 1000,
                "input_to_frame_p95_ms": latencies.isEmpty ? 0 : TimelineBenchStats.percentile(latencies, 0.95) * 1000,
                "input_to_frame_max_ms": (latencies.max() ?? 0) * 1000,
                "input_to_frame_p95_ms_by_phase": phases,
                "inputs_over_50_ms": slowInputs,
                "inputs_never_caught": behind,
                "longest_stall_ms": stall * 1000,
                "stale_jumps": stale,
                "reversal_to_new_direction_ms": reversalLatencies.map { Int($0 * 1000) },
                "reversal_to_finger_frame_ms": reversalToFinger,
                "reversal_legs": reversals.count,
                "reversal_legs_without_new_frame": silentLegs,
                "reversal_legs_without_new_frame_shorter_than_two_turn_renders": shortSilentLegs,
                "two_turn_renders_ms": Int(legFloor * 1000),
                "back_and_forth_leg_ms": Int(pace.leg * 1000),
                "post_flick_budget_ms": Int(pace.postFlickBudget * 1000),
                "first_turn_after_flick_ms": firstTurnWait.map { Int(($0 * 1000).rounded()) } ?? -1,
                "reversal_legs_failing": legs.filter(\.fails).count,
                "display_to_finger_frames_p50": TimelineBenchStats.percentile(distances, 0.5),
                "display_to_finger_frames_p95": TimelineBenchStats.percentile(distances, 0.95),
                "display_to_finger_frames_max": distances.max() ?? 0,
                "display_to_finger_frames_p95_by_phase": distancesByPhase.mapValues { TimelineBenchStats.percentile($0, 0.95) },
                "release_to_exact_frame_ms": settle.map { $0 * 1000 } ?? -1,
                "settled": settled?.description ?? "unreadable",
                "unreadable_frames": unreadable,
                "legs": legs.map(\.json),
            ]
            return (values, legs)
        }
    }

    // MARK: - Edit

    /// A clip's speech played over another clip (the clip-audio lane, KRI-282) names the same file as that clip's
    /// picture. The scrub copies have no sound, and drags must still read them in such an edit.
    func testDragsReadTheCopiesWhenAClipsSpeechAlsoPlaysOverAnotherClip() async throws {
        var spec = TimelineBenchmarkMedia.Spec()
        spec.seconds = 3
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-speech-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        var urls: [URL] = []
        let copies = TimelineScrubCopies()
        for index in 0..<2 {
            let url = directory.appendingPathComponent("talk-\(index).mov")
            try await bounded("the clip with sound \(index)") { [spec] in
                try await TimelineBenchmarkMedia.writeVideoWithSound(to: url, clip: index, spec: spec)
            }
            let made = try await bounded("the scrub copy of \(url.lastPathComponent)") { await copies.prepare(for: url) }
            XCTAssertNotNil(made, "A scrub copy of \(url.lastPathComponent)")
            urls.append(url)
        }
        let slot = spec.seconds - 1
        let speech: JSONValue = .object(["id": .string("speech-1"), "source_clip_index": .number(0),
            "source_start_s": .number(0.2), "source_end_s": .number(1.2), "start_s": .number(slot + 0.2)])
        // `Rig.make` fails unless drags read the copies' composition.
        let rig = try await bounded("the editor over the copies") { [urls] in
            try await Rig.make(urls: urls, slot: slot, clipAudio: [speech])
        }
        XCTAssertTrue(rig.preview.exportSnapshot().recipe.tracks.contains { $0.kind == .audio && $0.clips.contains { $0.sourceAssetID == "source-0" } },
                      "The edit must play clip 0's speech from its own file")
    }

    /// Runs `step`, failing the test after `seconds` instead of holding up the whole suite when the step never ends
    /// (KRI-1788 CI, 14 December: this test waited 90 minutes for a copy and the job was cancelled with no result).
    private func bounded<T: Sendable>(_ name: String, seconds: TimeInterval = 180,
                                      _ step: @escaping @Sendable () async throws -> T) async throws -> T {
        let outcome = Outcome<T>()
        let ended = expectation(description: "\(name) ended")
        Task.detached {
            do { await outcome.set(.success(try await step())) } catch { await outcome.set(.failure(error)) }
            ended.fulfill()
        }
        await fulfillment(of: [ended], timeout: seconds)
        guard let result = await outcome.value else { throw StepTimedOut(step: name, seconds: seconds) }
        return try result.get()
    }

    private actor Outcome<T: Sendable> {
        var value: Result<T, Error>?
        func set(_ result: Result<T, Error>) { value = result }
    }

    private struct StepTimedOut: Error, CustomStringConvertible {
        let step: String
        let seconds: TimeInterval
        var description: String { "\(step) did not finish within \(Int(seconds)) s" }
    }

    @MainActor
    private struct Rig {
        let session: NativeEditorSession
        let preview: LivePreviewComposition
        /// How long the drag's composition over the copies took to build after the preview was installed.
        var copiesBuildMs = 0

        static func make(urls: [URL], slot: Double, clipAudio: [JSONValue] = []) async throws -> Rig {
            var slots: [JSONValue] = []
            var sources: [Int: ResolvedEditorSource] = [:]
            for (index, url) in urls.enumerated() {
                let duration = try await AVURLAsset(url: url).load(.duration).seconds
                slots.append(.object(["slot_id": .string("slot-\(index)"), "clip_index": .number(Double(index)),
                    "in_s": .number(0), "duration_s": .number(slot), "source_duration_s": .number(duration)]))
                sources[index] = ResolvedEditorSource(clipIndex: index, mediaID: "source-\(index)",
                    asset: MediaAsset(id: "source-\(index)", relativePath: url.lastPathComponent,
                        fingerprint: try SHA256Fingerprinter().fingerprint(file: url), duration: duration), url: url)
            }
            var sections: [String: JSONValue] = ["timeline_slots": .array(slots)]
            if !clipAudio.isEmpty { sections["clip_audio"] = .array(clipAudio) }
            let saved = DraftSnapshot(draftID: "kri1788", itemID: "kri1788", variantKey: "guided_story",
                draftRevision: 0, snapshotHash: "", etag: "", baseJobID: nil, baseGenerationID: nil,
                snapshot: ["editor_payload": .object(["sections": .object(sections)])],
                canUndo: false, createdAt: .now)
            // `KRIA_SCRUB_READS=0` measures the drag lanes alone, for a before/after comparison.
            let session = NativeEditorSession(draft: saved.editorDraft(projectID: UUID()),
                readsScrubFramesInOrder: ProcessInfo.processInfo.environment["KRIA_SCRUB_READS"] != "0")
            let compiler = try NativeEditorRenderCompiler(fontDirectory:
                XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
            let program = try compiler.compile(document: session.document, clips: session.timelineClips,
                items: session.timelineItems, sources: sources)
            let preview = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
            session.duration = TimelineMath.totalDuration(of: program.recipe)
            session.installLivePreviewForTesting(preview)
            // The import has written each clip's scrub copy (`BackgroundUploads`); the session builds the drag's
            // composition over them as soon as the preview is installed.
            let began = ContinuousClock.now
            let ready = await session.scrubCopiesReadyForTesting()
            XCTAssertTrue(ready, "Drags must read the scrub copies once they exist")
            return Rig(session: session, preview: preview,
                       copiesBuildMs: Int((ContinuousClock.now - began) / .milliseconds(1)))
        }
    }
}
