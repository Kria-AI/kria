import AVFoundation
import Foundation
import os

/// KRI-1788: a small copy of a source clip in which every frame decodes on its own, for a drag's preview.
///
/// A drag renders composition frames at arbitrary times. In a source with one key frame a second, each such frame is
/// a decode from its key frame: about 60 ms for 1080p HEVC, too slow for a flick. The copy is 640 px on its long side
/// with a key frame every fourth frame, so a frame costs a few milliseconds. The frame shown when the finger lets go still
/// comes from the original.
enum TimelineScrubCopyWriter {
    static let longSide: CGFloat = 640
    /// A key frame every fourth frame: any frame decodes in at most four small steps. Every frame a key frame was no
    /// faster on a drag and 2.5 times the size (KRI-1788 measurements, 13 December).
    static let keyFrameInterval = 4
    /// About 14 MB a minute.
    static let bitRate = 1_500_000

    /// Writes the copy of `source` to `destination`, which must not exist. Throws on any failure and leaves nothing at
    /// `destination` (the caller writes to a temporary name and renames it once complete).
    static func write(from source: URL, to destination: URL) async throws {
        try await write(from: source, to: destination, stopsWriterAfter: nil)
    }

    #if DEBUG
    /// Tests: the writer is cancelled from another thread once `frames` frames are in, as when it fails part-way.
    static func writeForTesting(from source: URL, to destination: URL, stopsWriterAfter frames: Int) async throws {
        try await write(from: source, to: destination, stopsWriterAfter: frames)
    }
    #endif

    private static func write(from source: URL, to destination: URL, stopsWriterAfter frames: Int?) async throws {
        let asset = AVURLAsset(url: source)
        guard let track = try await asset.loadTracks(withMediaType: .video).first else { throw CocoaError(.fileReadCorruptFile) }
        let (natural, transform, duration) = try await track.load(.naturalSize, .preferredTransform, .timeRange)
        let scale = min(1, longSide / max(natural.width, natural.height, 1))
        // H.264 needs even dimensions.
        let width = max(2, Int((natural.width * scale / 2).rounded()) * 2)
        let height = max(2, Int((natural.height * scale / 2).rounded()) * 2)

        let reader = try AVAssetReader(asset: asset)
        let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
        ])
        output.alwaysCopiesSampleData = false
        guard reader.canAdd(output) else { throw CocoaError(.fileReadCorruptFile) }
        reader.add(output)

        let writer = try AVAssetWriter(outputURL: destination, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264,
            AVVideoWidthKey: width,
            AVVideoHeightKey: height,
            AVVideoScalingModeKey: AVVideoScalingModeResizeAspectFill,
            AVVideoCompressionPropertiesKey: [
                AVVideoMaxKeyFrameIntervalKey: keyFrameInterval,
                AVVideoAllowFrameReorderingKey: false,
                AVVideoAverageBitRateKey: bitRate,
                AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
            ] as [String: Any],
        ])
        input.expectsMediaDataInRealTime = false
        input.transform = transform
        guard writer.canAdd(input) else { throw CocoaError(.fileWriteUnknown) }
        writer.add(input)

        guard reader.startReading(), writer.startWriting() else {
            reader.cancelReading()
            writer.cancelWriting()
            throw writer.error ?? reader.error ?? CocoaError(.fileWriteUnknown)
        }
        // At zero, so each sample keeps its own time: a session started at the track's start would move every frame
        // of a clip whose track starts after zero (an initial empty edit) that much earlier.
        writer.startSession(atSourceTime: .zero)
        let pump = Pump(reader: reader, output: output, writer: writer, input: input, stopsWriterAfter: frames)
        let finishedReading = await withTaskCancellationHandler {
            await pump.run()
        } onCancel: {
            pump.cancel()
        }
        guard finishedReading, !Task.isCancelled else {
            if writer.status == .writing { writer.cancelWriting() }
            try? FileManager.default.removeItem(at: destination)
            if Task.isCancelled { throw CancellationError() }
            throw reader.error ?? writer.error ?? CocoaError(.fileReadCorruptFile)
        }
        // The copy ends where the source track does, so a composition built over it keeps the same time ranges.
        writer.endSession(atSourceTime: duration.end)
        await writer.finishWriting()
        guard writer.status == .completed else {
            try? FileManager.default.removeItem(at: destination)
            throw writer.error ?? CocoaError(.fileWriteUnknown)
        }
    }
}

/// Moves decoded frames from the reader into the writer on one serial queue, the only place either is touched while
/// the copy is written. It checks the writer itself rather than waiting on `requestMediaDataWhenReady`, whose block
/// is not called again once the writer fails or is cancelled part-way: such a write, or one that stops taking frames,
/// ends with no copy instead of waiting for good with every later copy queued behind it (KRI-1788 CI, 14 December).
private final class Pump: @unchecked Sendable {
    /// A write that takes no frame for this long has stopped.
    static let stallLimit: Duration = .seconds(20)

    private let reader: AVAssetReader
    private let output: AVAssetReaderTrackOutput
    private let writer: AVAssetWriter
    private let input: AVAssetWriterInput
    private let stopsWriterAfter: Int?
    private let queue = DispatchQueue(label: "kria.scrub-copy", qos: .utility)
    private let cancelled = OSAllocatedUnfairLock(initialState: false)

    init(reader: AVAssetReader, output: AVAssetReaderTrackOutput, writer: AVAssetWriter, input: AVAssetWriterInput,
         stopsWriterAfter: Int?) {
        self.reader = reader
        self.output = output
        self.writer = writer
        self.input = input
        self.stopsWriterAfter = stopsWriterAfter
    }

    /// True once every frame was read and appended.
    func run() async -> Bool {
        await withCheckedContinuation { (done: CheckedContinuation<Bool, Never>) in
            queue.async { [self] in done.resume(returning: pump()) }
        }
    }

    private func pump() -> Bool {
        let clock = ContinuousClock()
        var progressed = clock.now
        var appended = 0
        while true {
            guard !cancelled.withLock({ $0 }), writer.status == .writing, clock.now - progressed < Self.stallLimit else {
                if reader.status == .reading { reader.cancelReading() }
                return false
            }
            guard input.isReadyForMoreMediaData else {
                usleep(2_000)
                continue
            }
            guard reader.status == .reading, let sample = output.copyNextSampleBuffer() else {
                input.markAsFinished()
                return reader.status == .completed
            }
            guard input.append(sample) else {
                reader.cancelReading()
                return false
            }
            progressed = clock.now
            #if DEBUG
            appended += 1
            if appended == stopsWriterAfter { stopWriter() }
            #endif
        }
    }

    #if DEBUG
    /// Tests: cancels the writer from another thread, as an encoder failure part-way stops it.
    private func stopWriter() {
        let stopped = DispatchSemaphore(value: 0)
        DispatchQueue.global().async { [writer] in writer.cancelWriting(); stopped.signal() }
        stopped.wait()
    }
    #endif

    func cancel() { cancelled.withLock { $0 = true } }
}

/// Each source clip's scrub copy (`TimelineScrubCopyWriter`), next to the clip in a `.scrub-copies` folder: a project's
/// copies go when its media goes. A copy is named by its clip's file name, size and modification date, so a clip
/// replaced in place never finds the old clip's copy.
actor TimelineScrubCopies {
    static let shared = TimelineScrubCopies()
    static let folderName = ".scrub-copies"
    static let partialPrefix = ".partial-"
    /// Below this much free space no copy is written: a drag then reads the original, as before copies existed.
    static let defaultMinimumFreeBytes: Int64 = 2 << 30

    private let minimumFreeBytes: Int64
    private let freeBytes: @Sendable (URL) -> Int64?
    /// Copies run one after another: an import of many clips must not encode them all at once.
    private var queue: Task<Void, Never>?
    private var writing: Set<String> = []
    private(set) var mostWritingAtOnce = 0

    init(minimumFreeBytes: Int64 = TimelineScrubCopies.defaultMinimumFreeBytes,
         freeBytes: @escaping @Sendable (URL) -> Int64? = TimelineScrubCopies.availableBytes) {
        self.minimumFreeBytes = minimumFreeBytes
        self.freeBytes = freeBytes
    }

    /// The ready copy of this version of `original`, or nil. Two file checks, safe from the main thread.
    nonisolated static func copy(for original: URL) -> URL? {
        guard let location = location(for: original), FileManager.default.fileExists(atPath: location.path) else { return nil }
        return location
    }

    /// Writes the copy of `original` unless it has one, after any copies already queued. Returns the copy, or nil when
    /// there is none: not a video, unreadable or incomplete, too little free space, or the file changed meanwhile.
    @discardableResult
    func prepare(for original: URL) async -> URL? {
        if let ready = Self.copy(for: original) { return ready }
        let previous = queue
        let job = Task { () -> URL? in
            await previous?.value
            return await self.write(original)
        }
        queue = Task { _ = await job.value }
        return await job.value
    }

    private func write(_ original: URL) async -> URL? {
        if let ready = Self.copy(for: original) { return ready }
        guard let location = Self.location(for: original), !NativeDownloadedMedia.isStillImage(original),
              (freeBytes(original) ?? 0) >= minimumFreeBytes else { return nil }
        let folder = location.deletingLastPathComponent()
        let partial = folder.appendingPathComponent(Self.partialPrefix + UUID().uuidString + ".mp4")
        writing.insert(partial.lastPathComponent)
        mostWritingAtOnce = max(mostWritingAtOnce, writing.count)
        defer { writing.remove(partial.lastPathComponent) }
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            var excluded = folder
            try? excluded.setResourceValues(values)
            try await TimelineScrubCopyWriter.write(from: original, to: partial)
            // A clip changed while it was copied: the copy belongs to neither version.
            guard Self.location(for: original) == location else {
                try? FileManager.default.removeItem(at: partial)
                return nil
            }
            try FileManager.default.moveItem(at: partial, to: location)
        } catch {
            try? FileManager.default.removeItem(at: partial)
            sweep(folder)
            return nil
        }
        sweep(folder)
        return location
    }

    /// Deletes copies no clip will read again: of a clip removed from the folder or changed since, and partial copies
    /// no write is still making (left by a write the app was killed during).
    private func sweep(_ folder: URL) {
        let fileManager = FileManager.default
        let media = folder.deletingLastPathComponent()
        for name in (try? fileManager.contentsOfDirectory(atPath: folder.path)) ?? [] where !writing.contains(name) {
            let file = folder.appendingPathComponent(name)
            if name.hasPrefix(Self.partialPrefix) { try? fileManager.removeItem(at: file); continue }
            guard let original = Self.originalName(ofCopy: name) else { continue }
            let source = media.appendingPathComponent(original)
            if Self.location(for: source)?.lastPathComponent != name { try? fileManager.removeItem(at: file) }
        }
        if ((try? fileManager.contentsOfDirectory(atPath: folder.path)) ?? []).isEmpty { try? fileManager.removeItem(at: folder) }
    }

    /// Sweeps every copies folder under `roots`, once per launch: copies of clips removed or changed since, and
    /// partials of a write the app was killed during, go even when no other copy is written in their folder.
    func sweepAll(under roots: [URL]) {
        let fileManager = FileManager.default
        for root in roots {
            guard let items = fileManager.enumerator(at: root, includingPropertiesForKeys: [.isDirectoryKey]) else { continue }
            for case let url as URL in items where url.lastPathComponent == Self.folderName {
                items.skipDescendants()
                sweep(url)
            }
        }
    }

    /// Where copies are written: next to project media and next to downloaded clips.
    nonisolated static var sweepRoots: [URL] {
        let fileManager = FileManager.default
        return [fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?.appending(path: "KriaProjects", directoryHint: .isDirectory),
                fileManager.urls(for: .cachesDirectory, in: .userDomainMask).first].compactMap { $0 }
    }


    /// `<folder>/.scrub-copies/<name>~<size>~<modified ms>.mp4`, or nil when the clip cannot be read.
    nonisolated static func location(for original: URL) -> URL? {
        // Read from the file system each time: a URL caches its resource values, so a removed or replaced file would
        // still report the old size and date through the same URL.
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: original.path),
              attributes[.type] as? FileAttributeType == .typeRegular,
              let size = (attributes[.size] as? NSNumber)?.int64Value, size > 0,
              let modified = attributes[.modificationDate] as? Date else { return nil }
        let stamp = Int64((modified.timeIntervalSince1970 * 1000).rounded())
        return original.deletingLastPathComponent().appendingPathComponent(folderName, isDirectory: true)
            .appendingPathComponent("\(original.lastPathComponent)~\(size)~\(stamp).mp4")
    }

    private static func originalName(ofCopy name: String) -> String? {
        let parts = name.components(separatedBy: "~")
        guard parts.count >= 3, name.hasSuffix(".mp4") else { return nil }
        return parts.dropLast(2).joined(separator: "~")
    }

    @Sendable static func availableBytes(_ url: URL) -> Int64? {
        let folder = url.deletingLastPathComponent()
        return (try? folder.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]))?
            .volumeAvailableCapacityForImportantUsage
    }
}
