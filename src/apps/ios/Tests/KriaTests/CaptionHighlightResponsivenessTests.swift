import AVFoundation
import UIKit
import XCTest
@testable import Kria

/// KRI-1735: turning on "Highlight spoken word" froze the editor on a long Talking video. This drives the editor
/// session the way the toggle does, on a 143 s edit with 65 Turkish caption cues (about 350 timed words) and an opening
/// title, and records how long the main thread was unreachable, paused and while the preview plays.
///
/// Run with `TEST_RUNNER_KRIA_TALK_BENCH=1` to also read the `editor.edit.*` interval of each toggle; the results are
/// written to `KRIA_HL_OUT` (default: the test's temporary directory).
@MainActor
final class CaptionHighlightResponsivenessTests: XCTestCase {
    private static let words = [
        "bugün", "size", "çok", "önemli", "bir", "şey", "anlatacağım", "çünkü", "herkes", "aynı", "hatayı", "yapıyor",
        "videoyu", "çekerken", "ışığa", "dikkat", "etmek", "gerekiyor", "yoksa", "görüntü", "bozuluyor", "ve", "sesi",
        "kaydetmek", "için", "mikrofonu", "yakın", "tutun", "İstanbul’da", "geçen", "hafta", "denedim", "işe", "yaradı",
        "öğrendiğim", "en", "güzel", "numara", "şuydu", "ğ", "sabırlı", "olmak", "ve", "üç", "kez", "denemek",
    ]

    private struct Fixture {
        var draft: EditorDraft
        var wordCount: Int
    }

    private static func fixture(duration: Double = 143, cueCount: Int = 65) -> Fixture {
        var value = NativeEditorUITestFixtures.talkingCaptions
        let clip = EditorClip(id: value.clips[0].id, assetID: value.clips[0].assetID, sourceClipIndex: 0,
                              start: 0, end: duration, trimIn: 0, trimOut: duration, sourceDuration: duration, slotID: "slot-hl")
        value.clips = [clip]
        var cueRows: [JSONValue] = []
        var cursor = 0, total = 0
        let slot = duration / Double(cueCount)
        for index in 0..<cueCount {
            let count = [5, 6, 5, 6, 5, 6, 5, 5][index % 8]
            let tokens = (0..<count).map { words[(cursor + $0 * 7 + index) % words.count] }
            cursor += count
            total += count
            let start = Double(index) * slot + 0.05, end = Double(index) * slot + slot - 0.05
            let step = (end - start) / Double(count)
            cueRows.append(.object([
                "id": .string("cue-\(index)"), "text": .string(tokens.joined(separator: " ")),
                "start_s": .number(start), "end_s": .number(end),
                "words": .array(tokens.enumerated().map { offset, token in .object([
                    "text": .string(token), "start_s": .number(start + Double(offset) * step), "end_s": .number(start + Double(offset + 1) * step),
                ]) }),
            ]))
        }
        let title: JSONValue = .object([
            "id": .string("00000000-0000-4000-8000-000000000a01"), "text": .string("Bu hatayı herkes yapıyor"),
            "start_s": .number(0), "end_s": .number(3), "x_frac": .number(0.5), "y_frac": .number(0.22),
            "font_family": .string("Inter"), "z": .number(1),
        ])
        if case .object(var payload)? = value.serverSnapshot["editor_payload"], case .object(var sections)? = payload["sections"] {
            sections["timeline_slots"] = .array([.object([
                "slot_id": .string("slot-hl"), "clip_index": .number(0), "in_s": .number(0), "duration_s": .number(duration),
                "source_duration_s": .number(duration), "removed": .bool(false),
            ])])
            sections["caption_cues"] = .array(cueRows)
            sections["caption_meta"] = .object(["enabled": .bool(true), "style": .string("sentence")])
            sections["text_elements"] = .array([title])
            payload["sections"] = .object(sections)
            value.serverSnapshot["editor_payload"] = .object(payload)
        }
        return Fixture(draft: value, wordCount: total)
    }

    /// 2 fps solid frames: the footage's content does not matter, its length does.
    private func makeVideo(_ url: URL, seconds: Int) async throws {
        let width = 180, height = 320, fps: Int32 = 2
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
            kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
        writer.add(input)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        let frames = seconds * Int(fps)
        for index in 0..<frames {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixel = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(pixel, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixel), width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pixel), space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor(UIColor(red: 0.20, green: 0.33 + Double(index % 20) * 0.01, blue: 0.55, alpha: 1).cgColor)
            context.fill(CGRect(x: 0, y: 0, width: width, height: height))
            CVPixelBufferUnlockBaseAddress(pixel, [])
            XCTAssertTrue(adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(index), timescale: fps)))
        }
        writer.endSession(atSourceTime: CMTime(value: Int64(frames), timescale: fps))
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
    }

    /// Pings the main queue from a background thread and keeps every wait longer than `floorMs`, which is how long the
    /// main thread was unreachable.
    private final class MainStallWatchdog: @unchecked Sendable {
        private let lock = NSLock()
        private var running = false
        private var found: [(at: Double, ms: Double)] = []
        private static func now() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1_000_000 }

        func start() {
            lock.lock(); running = true; lock.unlock()
            let thread = Thread { [self] in
                while true {
                    lock.lock(); let live = running; lock.unlock()
                    guard live else { return }
                    let sent = Self.now()
                    let reply = DispatchSemaphore(value: 0)
                    DispatchQueue.main.async { reply.signal() }
                    reply.wait()
                    let waited = Self.now() - sent
                    if waited > 30 { lock.lock(); found.append((sent, waited)); lock.unlock() }
                    Thread.sleep(forTimeInterval: 0.004)
                }
            }
            thread.qualityOfService = .userInteractive
            thread.start()
        }

        func stop() { lock.lock(); running = false; lock.unlock() }

        func longestWait(since mark: Double) -> Double {
            lock.lock(); defer { lock.unlock() }
            return found.filter { $0.at + $0.ms >= mark }.map(\.ms).max() ?? 0
        }

        static func clock() -> Double { now() }
    }

    private struct Sample: Encodable {
        var scenario: String
        var round: Int
        var highlight: Bool
        var toAppliedMs: Double
        var longestMainStallMs: Double
        var intervalsMs: [String: Double]
    }

    private func benchIntervals(after seen: inout [String: Int]) -> [String: Double] {
        guard TalkBench.isEnabled else { return [:] }
        TalkBench.shared.flushNow()
        let url = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appending(path: "talk-bench/summary.json")
        guard let data = try? Data(contentsOf: url),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let intervals = root["intervals"] as? [String: [[Any]]] else { return [:] }
        var result: [String: Double] = [:]
        for name in ["editor.edit.compile", "editor.edit.inPlace", "editor.edit.textStore", "editor.edit.composition"] {
            let rows = intervals[name] ?? []
            let fresh = rows.dropFirst(seen[name] ?? 0)
            seen[name] = rows.count
            if !fresh.isEmpty { result[name] = fresh.compactMap { ($0[1] as? NSNumber)?.doubleValue }.reduce(0, +) }
        }
        return result
    }

    private func rhythmSession(_ draft: EditorDraft) async throws -> NativeEditorSession {
        let payload = try XCTUnwrap(draft.serverSnapshot["editor_payload"]?.objectValue)
        let sections = try XCTUnwrap(payload["sections"]?.objectValue)
        var variant = draft.serverSnapshot
        variant.merge(sections) { _, new in new }
        let thread = draft.projectID
        let api = EditorCommitSpy(draftSnapshot: DraftSnapshot(draftID: "d", itemID: "item", variantKey: "variant",
            draftRevision: 1, snapshotHash: "h", etag: "e", baseJobID: thread.uuidString, baseGenerationID: "fixture-generation",
            snapshot: draft.serverSnapshot, canUndo: false, createdAt: .now), authoritativeVariant: variant)
        let session = NativeEditorSession(draft: draft, operations: LocalEditorOperations())
        await session.load(api: api, threadID: thread)
        XCTAssertTrue(session.availableCaptionDisplays.contains(.frequent))
        return session
    }

    func testRapidRhythmTapsUpdateTheCurrentPlayerWithoutMovingThePlayhead() async throws {
        var draft = Self.fixture(duration: 30, cueCount: 12).draft
        var caps = draft.serverSnapshot["editor_capabilities"]?.objectValue ?? [:]
        caps["caption_editor_style"] = .bool(true)
        draft.serverSnapshot["editor_capabilities"] = .object(caps)
        let video = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID()).mp4")
        defer { try? FileManager.default.removeItem(at: video) }
        try await makeVideo(video, seconds: 30)
        let session = try await rhythmSession(draft)
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation(); session.setObserversVisible(false) }
        await session.prepareFixtureSourcePreview(url: video)
        let item = try XCTUnwrap(session.player?.currentItem)
        session.seek(to: 8.5)
        let time = session.currentTime
        let initial = try XCTUnwrap(session.displayedSourcePreviewRecipe)
        await session.prepareCaptionDisplays()
        XCTAssertEqual(session.displayedSourcePreviewRecipe, initial)
        var captions: [[String]] = []
        for mode in ["alternating", "frequent", "steady", "alternating"] {
            let previous = session.scrubPreviewFrame
            session.setCaptionDisplay(mode)
            XCTAssertNotNil(session.scrubPreviewFrame)
            XCTAssertFalse(session.scrubPreviewFrame === previous)
            XCTAssertEqual(session.scrubPreviewTime ?? -1, time, accuracy: 0.05)
            XCTAssertEqual(session.captionDisplay.rawValue, mode)
            XCTAssertTrue(session.player?.currentItem === item)
            XCTAssertEqual(session.currentTime, time, accuracy: 0.001)
            XCTAssertFalse(session.isPlaying)
            let recipe = try XCTUnwrap(session.displayedSourcePreviewRecipe)
            captions.append(recipe.textLayers.filter { $0.id.hasPrefix("caption-") }.map(\.id))
        }
        XCTAssertLessThan(captions[0].count, captions[2].count)
        XCTAssertLessThan(captions[2].count, captions[1].count)
        XCTAssertEqual(captions.first, captions.last)
        session.undo()
        XCTAssertEqual(session.captionDisplay, .steady)
    }

    func testHighlightToggleKeepsTheMainThreadReachable() async throws {
        let fixture = Self.fixture()
        XCTAssertEqual(fixture.draft.clips.count, 1)
        let video = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).mp4")
        defer { try? FileManager.default.removeItem(at: video) }
        try await makeVideo(video, seconds: 143)

        let session = NativeEditorSession(draft: fixture.draft, operations: LocalEditorOperations())
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation(); session.setObserversVisible(false) }
        XCTAssertEqual(session.document.captionCues.count, 65)
        await session.prepareFixtureSourcePreview(url: video)
        XCTAssertEqual(session.sourcePreviewState, .ready)
        let recipe = try XCTUnwrap(session.displayedSourcePreviewRecipe)
        let wordsInCues = session.document.captionCues.reduce(0) { $0 + $1.text.split(separator: " ").count }
        print("HLBENCH fixture cues=\(session.document.captionCues.count) words=\(wordsInCues) layers=\(recipe.textLayers.count) simulator=\(ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] ?? "device")")

        let watchdog = MainStallWatchdog()
        watchdog.start()
        defer { watchdog.stop() }
        var seen: [String: Int] = [:]
        _ = benchIntervals(after: &seen)
        var samples: [Sample] = []

        func toggle(_ on: Bool, scenario: String, round: Int) async throws {
            let before = session.sourcePreviewCompileCount
            let counters = PerfCounters.shared.snapshot()
            let mark = MainStallWatchdog.clock()
            session.transactDocument(section: .captionMeta) {
                var appearance = $0.captionMeta["appearance"]?.objectValue ?? [:]
                appearance["highlight_spoken_word"] = .bool(on)
                $0.captionMeta["appearance"] = .object(appearance)
            }
            func applied(_ counts: [String: Int]) -> Int { (counts["editor.preview.inPlace"] ?? 0) + (counts["editor.preview.rebuilt"] ?? 0) }
            let appliedBefore = applied(counters)
            while applied(PerfCounters.shared.snapshot()) == appliedBefore {
                try await Task.sleep(for: .milliseconds(2))
                if MainStallWatchdog.clock() - mark > 30_000 { XCTFail("the preview never applied the toggle (compile count \(before) -> \(session.sourcePreviewCompileCount))"); return }
            }
            let settled = MainStallWatchdog.clock() - mark
            try await Task.sleep(for: .milliseconds(600))
            let after = PerfCounters.shared.snapshot()
            let inPlace = (after["editor.preview.inPlace"] ?? 0) - (counters["editor.preview.inPlace"] ?? 0)
            let rebuilt = (after["editor.preview.rebuilt"] ?? 0) - (counters["editor.preview.rebuilt"] ?? 0)
            var intervals = benchIntervals(after: &seen)
            intervals["path.inPlace"] = Double(inPlace)
            intervals["path.rebuilt"] = Double(rebuilt)
            samples.append(Sample(scenario: scenario, round: round, highlight: on, toAppliedMs: settled,
                                  longestMainStallMs: watchdog.longestWait(since: mark), intervalsMs: intervals))
            let last = samples[samples.count - 1]
            print("HLBENCH \(scenario) round=\(round) highlight=\(on) toApplied=\(Int(last.toAppliedMs))ms longestMainStall=\(Int(last.longestMainStallMs))ms intervals=\(last.intervalsMs.sorted { $0.key < $1.key }.map { "\($0.key)=\(Int($0.value))" }.joined(separator: " "))")
        }

        session.seek(to: 20)
        try await Task.sleep(for: .milliseconds(500))
        for round in 0..<3 {
            try await toggle(true, scenario: "paused", round: round)
            try await toggle(false, scenario: "paused", round: round)
        }
        session.togglePlayback()
        XCTAssertTrue(session.isPlaying)
        try await Task.sleep(for: .seconds(2))
        for round in 0..<3 {
            try await toggle(true, scenario: "playing", round: round)
            try await Task.sleep(for: .milliseconds(1_200))
            try await toggle(false, scenario: "playing", round: round)
            try await Task.sleep(for: .milliseconds(1_200))
        }
        XCTAssertTrue(session.isPlaying, "the preview kept playing through the toggles")
        session.togglePlayback()

        let out = URL(fileURLWithPath: ProcessInfo.processInfo.environment["KRIA_HL_OUT"] ?? FileManager.default.temporaryDirectory.appendingPathComponent("kria-highlight-bench.json").path)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(samples).write(to: out)
        print("HLBENCH wrote \(out.path)")

        let turnedOn = samples.filter(\.highlight)
        XCTAssertEqual(turnedOn.count, 6)
        for sample in samples {
            XCTAssertEqual(sample.intervalsMs["path.inPlace"], 1, "\(sample.scenario) round \(sample.round) took the full rebuild")
        }

        // Before the fix the store was built on the main actor, so the main thread was unreachable for the whole toggle
        // (stall / toggle-to-applied of 0.96 to 1.0 on a quiet Mac). After it the store builds off the main actor and the
        // stall is a small share of the toggle (0.1 to 0.15 on the hosted runner, which is 5 to 10 times slower than a
        // Mac in both numbers). Comparing the stall with the same toggle's own duration cancels runner speed and load, and
        // the median of 3 rounds drops a single scheduling spike. Under `maxImperceptibleStallMs` a stall is not a hang
        // whatever its share is.
        for scenario in ["paused", "playing"] {
            for highlight in [true, false] {
                let group = samples.filter { $0.scenario == scenario && $0.highlight == highlight }
                XCTAssertEqual(group.count, 3)
                let share = Self.median(group.map { $0.longestMainStallMs / max($0.toAppliedMs, 1) })
                let stall = Self.median(group.map(\.longestMainStallMs))
                let label = "\(scenario) highlight=\(highlight): median main stall \(Int(stall)) ms, \(Int(share * 100))% of the toggle"
                print("HLBENCH verdict \(label)")
                XCTAssertFalse(stall > Self.maxImperceptibleStallMs && share > Self.maxStallShareOfToggle,
                               "the main thread was unreachable for most of the toggle (\(label)); the caption store is being built on the main actor again")
            }
        }
    }

    private static let maxImperceptibleStallMs = 100.0
    private static let maxStallShareOfToggle = 0.5

    private static func median(_ values: [Double]) -> Double {
        let sorted = values.sorted()
        return sorted[sorted.count / 2]
    }
}
