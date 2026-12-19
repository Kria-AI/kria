import AVFoundation
import XCTest
@testable import Kria

/// KRI-1788 (Tadic, 13 December: the heavy fast flick and the turns after it must reach 50 ms p95). A drag renders from
/// a small copy of each clip in which every few frames decode on their own. Failure modes written down before the copies:
/// - Storage: a copy per clip that is a large share of its original, or copies that pile up after their media is gone.
/// - Import time: writing copies slows the upload, or many clips encode at once.
/// - Copy not ready: a drag waits for it, or shows nothing (the drag must use the original until it exists).
/// - Media replaced in place: the old file's copy is shown for the new file.
/// - Media removed: its copy stays on the phone, including when no other copy is ever written in its folder.
/// - A clip that is not fully local (Photos/iCloud still downloading, a truncated file): the write fails half-way and
///   leaves a broken copy that is used.
/// - The app is killed mid-write: a partial copy is used later, or stays on disk for good.
/// - Low disk: copies are written when the phone is nearly full.
/// - A write that cannot finish: the clip's folder or the copy's folder is deleted while it is written (a project deleted
///   mid-import, a test's clean-up), the writer fails or stops after taking frames, or the write is cancelled. It must
///   end with no copy instead of waiting for good, since every later copy queues behind it (KRI-1788 CI, 14 December:
///   a drag test waited 90 minutes for its copy).
/// - Copies inflate the creator's iCloud backup.
/// - A copy's timing differs from its original, so a drag shows a neighbouring frame of the wrong clip, including a clip
///   whose first frame comes after an empty stretch (an initial empty edit).
/// - An HDR clip (what an iPhone records by default) is copied with other colours, so a drag looks different from the
///   frame shown on release, which comes from the original.
/// The drag side (copies used during a drag, the exact original frame on release, the 50 ms bar) is covered by
/// `TimelineScrubFollowTests`.
final class TimelineScrubCopiesTests: XCTestCase {
    private var directory: URL!

    override func setUp() async throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-copies-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDown() async throws {
        try? FileManager.default.removeItem(at: directory)
    }

    private func video(_ name: String, clip: Int, seconds: Double = 2) async throws -> URL {
        var spec = TimelineBenchmarkMedia.Spec.current
        spec.seconds = seconds
        let url = directory.appendingPathComponent(name)
        try await TimelineBenchmarkMedia.writeVideo(to: url, clip: clip, spec: spec)
        return url
    }

    private var copiesFolder: URL { directory.appendingPathComponent(TimelineScrubCopies.folderName, isDirectory: true) }

    private func names() -> [String] {
        ((try? FileManager.default.contentsOfDirectory(atPath: copiesFolder.path)) ?? []).sorted()
    }

    /// The clip a frame of `url` at `time` shows, read from its pixels.
    private func identity(_ url: URL, at time: Double) async throws -> TimelineBenchmarkMedia.Identity {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
        return try XCTUnwrap(TimelineBenchmarkMedia.identity(of: image), "unreadable frame at \(time)")
    }

    func testACopyHasTheOriginalsFramesAtTheSameTimesAndIsSmall() async throws {
        let original = try await video("clip.mp4", clip: 2, seconds: 4)
        let copies = TimelineScrubCopies()
        let made = await copies.prepare(for: original)
        let copy = try XCTUnwrap(made)
        XCTAssertEqual(TimelineScrubCopies.copy(for: original), copy)

        let originalTracks = try await AVURLAsset(url: original).loadTracks(withMediaType: .video)
        let copyTracks = try await AVURLAsset(url: copy).loadTracks(withMediaType: .video)
        let originalTrack = try XCTUnwrap(originalTracks.first), copyTrack = try XCTUnwrap(copyTracks.first)
        let originalRange = try await originalTrack.load(.timeRange), copyRange = try await copyTrack.load(.timeRange)
        XCTAssertEqual(copyRange.duration.seconds, originalRange.duration.seconds, accuracy: 1.0 / 60)
        for time in [0.0, 1.1, 2.5, 3.9] {
            let want = try await identity(original, at: time), got = try await identity(copy, at: time)
            XCTAssertEqual(got.clip, want.clip)
            XCTAssertEqual(got.frame, want.frame, "Frame at \(time) s")
        }
        let size = try await copyTrack.load(.naturalSize)
        XCTAssertLessThanOrEqual(max(size.width, size.height), TimelineScrubCopyWriter.longSide)
        let bytes = try XCTUnwrap(copy.resourceValues(forKeys: [.fileSizeKey]).fileSize)
        let perMinute = Double(bytes) / originalRange.duration.seconds * 60
        XCTAssertLessThan(perMinute, 20e6, "A copy must stay small: \(Int(perMinute / 1e6)) MB a minute")
        XCTAssertEqual(try copiesFolder.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true,
                       "Copies must not go into the creator's backup")
    }

    /// A frame as the preview draws it: through a composition in BT.709, as `Composition` sets up every recipe.
    private func previewFrame(_ url: URL, at time: Double, size: CGSize) async throws -> CGImage {
        let asset = AVURLAsset(url: url)
        let composition = try await AVMutableVideoComposition.videoComposition(withPropertiesOf: asset)
        composition.colorPrimaries = AVVideoColorPrimaries_ITU_R_709_2
        composition.colorTransferFunction = AVVideoTransferFunction_ITU_R_709_2
        composition.colorYCbCrMatrix = AVVideoYCbCrMatrix_ITU_R_709_2
        let generator = AVAssetImageGenerator(asset: asset)
        generator.videoComposition = composition
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = size
        return try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
    }

    func testAnHDRClipsCopyLooksLikeItsOriginalInThePreview() async throws {
        var spec = TimelineBenchmarkMedia.Spec.current
        spec.seconds = 2
        let plain = directory.appendingPathComponent("plain.mp4")
        try await TimelineBenchmarkMedia.writeVideo(to: plain, clip: 2, spec: spec)
        spec.hdr = true
        let hdr = directory.appendingPathComponent("hdr.mov")
        try await TimelineBenchmarkMedia.writeVideo(to: hdr, clip: 2, spec: spec)
        let hdrTracks = try await AVURLAsset(url: hdr).loadTracks(withMediaType: .video)
        let formats = try await XCTUnwrap(hdrTracks.first).load(.formatDescriptions)
        let transfer = formats.first.flatMap { CMFormatDescriptionGetExtension($0, extensionKey: kCMFormatDescriptionExtension_TransferFunction) as? String }
        XCTAssertEqual(transfer, kCVImageBufferTransferFunction_ITU_R_2100_HLG as String, "The fixture must be HLG")

        let copies = TimelineScrubCopies()
        let plainMade = await copies.prepare(for: plain), hdrMade = await copies.prepare(for: hdr)
        let plainCopy = try XCTUnwrap(plainMade), hdrCopy = try XCTUnwrap(hdrMade)
        // At the copy's own size, so scaling is the same on both sides. A copy in its original's colours differs from
        // it by 4-7 (compression and scaling); a copy with a wrong colour tag by about 40 (KRI-1788 mutation runs).
        let size = CGSize(width: TimelineScrubCopyWriter.longSide, height: TimelineScrubCopyWriter.longSide)
        for time in [0.4, 1.3] {
            let plainDifference = TimelineBenchmarkMedia.meanDifference(
                try await previewFrame(plain, at: time, size: size), try await previewFrame(plainCopy, at: time, size: size))
            let hdrDifference = TimelineBenchmarkMedia.meanDifference(
                try await previewFrame(hdr, at: time, size: size), try await previewFrame(hdrCopy, at: time, size: size))
            print("KRI1788-HDR time=\(time) hdr_copy_difference=\(hdrDifference) sdr_copy_difference=\(plainDifference)")
            XCTAssertLessThan(hdrDifference, 12, "At \(time) s the HDR copy's colours differ from its original's")
            XCTAssertLessThan(plainDifference, 12, "At \(time) s the SDR copy's colours differ from its original's")
        }
    }

    /// `source`'s video samples moved `offset` later, behind an empty edit.
    private func startingLater(_ source: URL, by offset: Double, name: String) async throws -> URL {
        let asset = AVURLAsset(url: source)
        let tracks = try await asset.loadTracks(withMediaType: .video)
        let track = try XCTUnwrap(tracks.first)
        let (formats, transform) = try await track.load(.formatDescriptions, .preferredTransform)
        let reader = try AVAssetReader(asset: asset)
        let output = AVAssetReaderTrackOutput(track: track, outputSettings: nil)
        reader.add(output)
        let url = directory.appendingPathComponent(name)
        let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: nil, sourceFormatHint: formats.first)
        input.transform = transform
        input.expectsMediaDataInRealTime = false
        writer.add(input)
        XCTAssertTrue(reader.startReading())
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        let shift = CMTime(seconds: offset, preferredTimescale: 600)
        while let sample = output.copyNextSampleBuffer() {
            var count: CMItemCount = 0
            CMSampleBufferGetSampleTimingInfoArray(sample, entryCount: 0, arrayToFill: nil, entriesNeededOut: &count)
            var timing = [CMSampleTimingInfo](repeating: CMSampleTimingInfo(), count: count)
            CMSampleBufferGetSampleTimingInfoArray(sample, entryCount: count, arrayToFill: &timing, entriesNeededOut: &count)
            for index in timing.indices {
                timing[index].presentationTimeStamp = timing[index].presentationTimeStamp + shift
                if timing[index].decodeTimeStamp.isValid { timing[index].decodeTimeStamp = timing[index].decodeTimeStamp + shift }
            }
            var moved: CMSampleBuffer?
            CMSampleBufferCreateCopyWithNewTiming(allocator: nil, sampleBuffer: sample, sampleTimingEntryCount: count,
                                                  sampleTimingArray: &timing, sampleBufferOut: &moved)
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertTrue(input.append(try XCTUnwrap(moved)))
        }
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed, "\(String(describing: writer.error))")
        return url
    }

    func testACopyOfAClipWhoseFramesStartLateShowsTheSameFramesAtTheSameTimes() async throws {
        let plain = try await video("plain.mp4", clip: 4, seconds: 2)
        let original = try await startingLater(plain, by: 0.5, name: "late.mov")
        let moved = try await identity(original, at: 0.6), source = try await identity(plain, at: 0.1)
        // Within a frame (the edit's rounding); without the move it would be 15 frames off.
        XCTAssertLessThanOrEqual(abs(moved.frame - source.frame), 1, "The fixture's frames must come 0.5 s later than its source's")

        let copies = TimelineScrubCopies()
        let made = await copies.prepare(for: original)
        let copy = try XCTUnwrap(made)
        for time in [0.6, 1.3, 2.4] {
            let want = try await identity(original, at: time), got = try await identity(copy, at: time)
            XCTAssertEqual(got.clip, want.clip)
            XCTAssertEqual(got.frame, want.frame, "Frame at \(time) s: the copy must keep the original's timeline")
        }
    }

    func testCopiesOfRemovedClipsGoAtTheLaunchSweepWithoutAnotherWrite() async throws {
        let removed = try await video("removed.mp4", clip: 1)
        let otherFolder = directory.appendingPathComponent("other", isDirectory: true)
        try FileManager.default.createDirectory(at: otherFolder, withIntermediateDirectories: true)
        let kept = otherFolder.appendingPathComponent("kept.mp4")
        try FileManager.default.copyItem(at: try await video("kept-source.mp4", clip: 2), to: kept)
        let copies = TimelineScrubCopies()
        let removedCopy = await copies.prepare(for: removed), keptCopy = await copies.prepare(for: kept)
        XCTAssertNotNil(removedCopy)
        let keptLocation = try XCTUnwrap(keptCopy)
        // A write the app was killed during, in the removed clip's folder.
        try Data(repeating: 1, count: 64).write(to: copiesFolder.appendingPathComponent(TimelineScrubCopies.partialPrefix + "killed.mp4"))
        try FileManager.default.removeItem(at: removed)

        await copies.sweepAll(under: [directory])
        XCTAssertFalse(FileManager.default.fileExists(atPath: copiesFolder.path),
                       "The removed clip's copy and the partial must go with no later write: \(names())")
        XCTAssertTrue(FileManager.default.fileExists(atPath: keptLocation.path), "A copy whose clip is still there stays")
    }

    func testAFileReplacedInPlaceNeverFindsItsOldCopy() async throws {
        let original = try await video("clip.mp4", clip: 1)
        let copies = TimelineScrubCopies()
        let first = await copies.prepare(for: original)
        XCTAssertNotNil(first)

        let replacement = try await video("replacement.mp4", clip: 3)
        _ = try FileManager.default.replaceItemAt(original, withItemAt: replacement)
        XCTAssertNil(TimelineScrubCopies.copy(for: original), "The old file's copy must not stand in for the new file")
        let remade = await copies.prepare(for: original)
        let copy = try XCTUnwrap(remade)
        let shown = try await identity(copy, at: 0.5)
        XCTAssertEqual(shown.clip, 3)
        XCTAssertEqual(names().count, 1, "The old file's copy is never read again, so it must be deleted: \(names())")
    }

    func testARemovedFilesCopyGoesToo() async throws {
        let removed = try await video("removed.mp4", clip: 1)
        let kept = try await video("kept.mp4", clip: 2)
        let copies = TimelineScrubCopies()
        let first = await copies.prepare(for: removed)
        XCTAssertNotNil(first)
        try FileManager.default.removeItem(at: removed)
        XCTAssertNil(TimelineScrubCopies.copy(for: removed))

        let second = await copies.prepare(for: kept)
        XCTAssertNotNil(second)
        XCTAssertEqual(names().count, 1, "Only the kept file's copy may remain: \(names())")
        // The copies live in the media's own folder, so removing a project removes them with it.
        XCTAssertEqual(copiesFolder.deletingLastPathComponent().standardizedFileURL, kept.deletingLastPathComponent().standardizedFileURL)
    }

    func testAnUnreadableOrStillDownloadingFileGetsNoCopyAndLeavesNothing() async throws {
        let full = try await video("full.mp4", clip: 1)
        let truncated = directory.appendingPathComponent("truncated.mp4")
        let data = try Data(contentsOf: full)
        try data.prefix(data.count / 2).write(to: truncated)
        let garbage = directory.appendingPathComponent("garbage.mp4")
        try Data(repeating: 7, count: 4096).write(to: garbage)
        let photo = directory.appendingPathComponent("photo.png")
        try TimelineBenchmarkMedia.writePhoto(to: photo, clip: 1)

        let copies = TimelineScrubCopies()
        for url in [truncated, garbage, photo, directory.appendingPathComponent("missing.mp4")] {
            let copy = await copies.prepare(for: url)
            XCTAssertNil(copy, "\(url.lastPathComponent) must get no copy")
            XCTAssertNil(TimelineScrubCopies.copy(for: url))
        }
        XCTAssertTrue(names().isEmpty, "Nothing may be left behind: \(names())")
    }

    func testAPartialCopyFromAKilledWriteIsNeverUsedAndIsCleanedUp() async throws {
        let original = try await video("clip.mp4", clip: 1)
        try FileManager.default.createDirectory(at: copiesFolder, withIntermediateDirectories: true)
        // What a write cut short by the app being killed leaves: bytes under a temporary name.
        let partial = copiesFolder.appendingPathComponent(TimelineScrubCopies.partialPrefix + UUID().uuidString + ".mp4")
        try Data(repeating: 1, count: 1024).write(to: partial)
        XCTAssertNil(TimelineScrubCopies.copy(for: original))

        let made = await TimelineScrubCopies().prepare(for: original)
        let copy = try XCTUnwrap(made)
        XCTAssertEqual(names(), [copy.lastPathComponent], "The partial copy must be deleted")
    }

    func testLowDiskWritesNoCopy() async throws {
        let original = try await video("clip.mp4", clip: 1)
        let copies = TimelineScrubCopies(minimumFreeBytes: 2 << 30, freeBytes: { _ in 500 << 20 })
        let copy = await copies.prepare(for: original)
        XCTAssertNil(copy)
        XCTAssertTrue(names().isEmpty, "\(names())")
    }

    /// Starts `prepare` for each URL in turn and waits up to `timeout` for all of them; a write that never ends fails
    /// the test here instead of hanging the suite.
    private func prepared(_ urls: [URL], by copies: TimelineScrubCopies, within timeout: TimeInterval,
                          whileWriting: (() throws -> Void)? = nil) async throws -> [URL?] {
        let results = Results()
        var finished: [XCTestExpectation] = []
        for (index, url) in urls.enumerated() {
            let done = expectation(description: "copy of \(url.lastPathComponent) ended")
            finished.append(done)
            Task.detached { await results.set(index, await copies.prepare(for: url)); done.fulfill() }
            if index == 0, let whileWriting {
                let deadline = Date().addingTimeInterval(30)
                while !names().contains(where: { $0.hasPrefix(TimelineScrubCopies.partialPrefix) }), Date() < deadline {
                    try await Task.sleep(for: .milliseconds(5))
                }
                XCTAssertTrue(names().contains { $0.hasPrefix(TimelineScrubCopies.partialPrefix) }, "The first copy must be mid-write")
                try whileWriting()
            }
        }
        await fulfillment(of: finished, timeout: timeout)
        return await (0..<urls.count).asyncMap { await results.get($0) }
    }

    private actor Results {
        private var values: [Int: URL?] = [:]
        func set(_ index: Int, _ value: URL?) { values[index] = value }
        func get(_ index: Int) -> URL? { values[index] ?? nil }
    }

    func testACopyWhoseClipsFolderGoesMidWriteEndsAndTheNextCopyIsStillWritten() async throws {
        let long = try await video("long.mp4", clip: 1, seconds: 6)
        let elsewhere = FileManager.default.temporaryDirectory.appendingPathComponent("kri1788-next-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: elsewhere, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: elsewhere) }
        var spec = TimelineBenchmarkMedia.Spec.current
        spec.seconds = 2
        let next = elsewhere.appendingPathComponent("next.mp4")
        try await TimelineBenchmarkMedia.writeVideo(to: next, clip: 2, spec: spec)
        let copies = TimelineScrubCopies()
        let made = try await prepared([long, next], by: copies, within: 60) {
            try FileManager.default.removeItem(at: self.directory)
        }
        XCTAssertNil(made[0], "A clip deleted mid-write has no copy")
        XCTAssertNotNil(made[1], "The copy queued behind it must still be written")
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.path), "Nothing may be recreated for a deleted clip")
    }

    func testACopyWhoseCopiesFolderGoesMidWriteEndsAndTheClipCanBeCopiedAgain() async throws {
        let long = try await video("long.mp4", clip: 1, seconds: 6)
        let copies = TimelineScrubCopies()
        let made = try await prepared([long], by: copies, within: 60) {
            try FileManager.default.removeItem(at: self.copiesFolder)
        }
        XCTAssertNil(made[0], "A copy whose folder went mid-write is not kept")
        XCTAssertNil(TimelineScrubCopies.copy(for: long))
        let again = try await prepared([long], by: copies, within: 60)
        XCTAssertNotNil(again[0], "The clip must get its copy on the next try")
    }

    func testAWriteWhoseWriterStopsPartWayEndsWithNoCopyAndTheNextCopyIsStillWritten() async throws {
        let original = try await video("clip.mp4", clip: 1, seconds: 4)
        let partial = directory.appendingPathComponent(TimelineScrubCopies.partialPrefix + "stopped.mp4")
        let ended = expectation(description: "the stopped write ended")
        let outcome = Results()
        Task.detached {
            do {
                try await TimelineScrubCopyWriter.writeForTesting(from: original, to: partial, stopsWriterAfter: 10)
                await outcome.set(0, partial)
            } catch {
                await outcome.set(0, nil)
            }
            ended.fulfill()
        }
        await fulfillment(of: [ended], timeout: 30)
        let wrote = await outcome.get(0)
        XCTAssertNil(wrote, "A write whose writer stopped must fail, not produce a copy")
        XCTAssertFalse(FileManager.default.fileExists(atPath: partial.path), "Nothing may be left behind")
        let next = try await prepared([original], by: TimelineScrubCopies(), within: 60)
        XCTAssertNotNil(next[0], "The clip must still get its copy afterwards")
    }

    func testCopiesAreWrittenOneAtATime() async throws {
        var urls: [URL] = []
        for index in 0..<3 { urls.append(try await video("clip-\(index).mp4", clip: index)) }
        let copies = TimelineScrubCopies()
        let made = await withTaskGroup(of: URL?.self) { group in
            for url in urls { group.addTask { await copies.prepare(for: url) } }
            return await group.reduce(into: [URL?]()) { $0.append($1) }
        }
        XCTAssertEqual(made.compactMap { $0 }.count, 3)
        let most = await copies.mostWritingAtOnce
        XCTAssertEqual(most, 1, "An import of many clips must not encode them all at once")
    }
}

private extension Sequence {
    func asyncMap<T>(_ transform: (Element) async -> T) async -> [T] {
        var values: [T] = []
        for element in self { values.append(await transform(element)) }
        return values
    }
}
