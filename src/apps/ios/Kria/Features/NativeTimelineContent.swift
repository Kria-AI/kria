import AVFoundation
import KriaMediaEngine
import SwiftUI

/// A source window in output seconds. Each piece keeps its own clock, even when
/// several cleanup cuts share one rounded outline or a song repeats.
struct TimelineSourceWindow: Hashable {
    let url: URL
    let start: Double
    let end: Double
    let sourceStart: Double
    let span: Double
    let rate: Double
    var loops = false

    func sourceTime(at time: Double) -> Double {
        sourceStart + min(max(0, time - start) * rate, max(0, span - 1 / 600))
    }
}

struct NativeTimelineContent {
    var pictures: [EditorSelection: [TimelineSourceWindow]] = [:]
    var sounds: [EditorSelection: [TimelineSourceWindow]] = [:]
    var original: [TimelineSourceWindow] = []

    init() {}

    @MainActor
    init(session: NativeEditorSession, snapshot: LivePreviewExportSnapshot?, rendered: URL?,
         sources: [Int: ResolvedEditorSource], items: [NativeEditorTimelineItem]) {
        let tracks = snapshot?.recipe.tracks ?? []
        let video = tracks.filter { $0.kind == .video }.flatMap(\.clips)
        let audio = tracks.filter { $0.kind == .audio }
        let overlays = tracks.filter { $0.kind == .overlay }.flatMap(\.clips)
        func segment(_ clip: TimelineClip) -> TimelineSourceWindow? {
            guard let url = snapshot?.assetURLs[clip.sourceAssetID] else { return nil }
            return TimelineSourceWindow(url: url, start: clip.timelineStart, end: clip.timelineStart + clip.duration,
                                        sourceStart: clip.sourceStart, span: clip.sourceDuration, rate: clip.rate)
        }
        // Placement changes immediately under the handle. The compiled preview can still
        // describe the previous placement until the gesture commits.
        func placedSource(_ item: NativeEditorTimelineItem, clip: TimelineClip?) -> TimelineSourceWindow? {
            let raw = session.visualRaw(item.selection)
            let compiled = clip.flatMap(segment)
            guard let url = session.footageSourceURL(for: item.selection) ?? compiled?.url else { return nil }
            func firstNumber(_ keys: String...) -> Double? {
                for key in keys {
                    if let value = raw?[key]?.numberValue { return value }
                }
                return nil
            }
            let sourceStart = firstNumber("trim_start_s", "clip_trim_start_s", "source_start_s")
            let start: Double = sourceStart ?? compiled?.sourceStart ?? 0
            let rate: Double = firstNumber("playback_rate") ?? compiled?.rate ?? 1
            let end = firstNumber("trim_end_s", "clip_trim_end_s", "source_duration_s")
            let defaultSpan = compiled?.span ?? (item.end - item.start) * rate
            let span = end.map { max(0, $0 - start) } ?? defaultSpan
            return TimelineSourceWindow(url: url, start: item.start, end: item.end, sourceStart: start, span: span, rate: rate)
        }
        func renderedSegment(_ start: Double, _ end: Double) -> TimelineSourceWindow? {
            guard let rendered else { return nil }
            return TimelineSourceWindow(url: rendered, start: start, end: end, sourceStart: start, span: end - start, rate: 1)
        }
        let footageCards = session.footageChangeCards
        for clip in session.timelineClips {
            guard let index = clip.sourceClipIndex else { continue }
            let selection = EditorSelection(kind: .clip, id: clip.id.uuidString)
            let compiled = video.first { $0.id == (clip.slotID ?? selection.id) }.flatMap(segment)
            let source: TimelineSourceWindow
            if let compiled, compiled.start == clip.start, abs(compiled.end - clip.end) < 0.001,
               compiled.sourceStart == clip.trimIn, sources[index]?.url == compiled.url || sources[index] == nil {
                source = compiled
            } else if let url = sources[index]?.url, let slot = session.document.clips.first(where: { $0.id == clip.slotID }) {
                let clock = NativeClipSourceClock(slot: slot)
                source = TimelineSourceWindow(url: url, start: clip.start, end: clip.end, sourceStart: clock.start,
                                              span: clock.end - clock.start, rate: clock.rate)
            } else if let fallback = renderedSegment(clip.start, clip.end) {
                pictures[selection] = [fallback]
                continue
            } else { continue }
            pictures[selection] = [source]
            // A clip changed with AI shows the change, over the seconds it covers.
            if let item = clip.slotID.flatMap(session.shotVersionItem) {
                let played = overlays.first { $0.id == "visual-\(item.id)-\(item.id)" }
                if let change = placedSource(item, clip: played) { pictures[selection] = [source, change] }
            }
            let changed = footageCards.filter { $0.slotID != nil && $0.slotID == clip.slotID }.map { "overlay:" + $0.card.id }
            pictures[selection]?.append(contentsOf: overlays.filter { changed.contains($0.id) }.compactMap(segment))
            if !clip.muted { original.append(source) }
        }
        for item in items {
            switch item.kind {
            case .music:
                let musicIDs = ["music", NativeEditorSongBed.trackID, "background-music"]
                sounds[item.selection] = audio.first { musicIDs.contains($0.id) }?.clips.compactMap(segment)
            case .soundEffect:
                if let clip = audio.first(where: { $0.id == "sfx:" + item.id })?.clips.first,
                   let source = segment(clip) {
                    sounds[item.selection] = [TimelineSourceWindow(url: source.url, start: item.start, end: item.end,
                        sourceStart: source.sourceStart, span: source.span, rate: source.rate)]
                }
            case .mediaOverlay:
                let clip = overlays.first { $0.id == "overlay:" + item.id }
                if let source = placedSource(item, clip: clip) { pictures[item.selection] = [source] }
            case .visualBlock:
                let prefix = "visual-" + item.id + "-"
                let block = session.document.visualBlocks.first { $0.id == item.id }
                if block?.kind == "media" {
                    let clip = overlays.first { $0.id == prefix + item.id }
                    if let source = placedSource(item, clip: clip) { pictures[item.selection] = [source] }
                } else {
                    pictures[item.selection] = overlays.filter { $0.id.hasPrefix(prefix) }.compactMap(segment)
                }
            case .speakerBackgroundWindow:
                guard let background = session.document.speakerBackground,
                      let media = session.backgroundBarMedia(id: item.id),
                      let url = snapshot?.assetURLs[EditorSpeakerBackground.assetID(forMediaID: media.mediaID)] else { continue }
                let window = background.windows.first { $0.localID == item.id }
                pictures[item.selection] = [TimelineSourceWindow(url: url, start: window == nil ? 0 : item.start, end: item.end,
                    sourceStart: window?.sourceStartS ?? background.sourceStartS, span: item.end, rate: 1, loops: media.kind == .video)]
            case .carousel:
                if let source = renderedSegment(item.start, item.end) { pictures[item.selection] = [source] }
            default: break
            }
        }
    }
}

struct NativeTimelineArtwork: View {
    let pictures: [TimelineSourceWindow]
    let sounds: [TimelineSourceWindow]
    let start: Double
    let pixelsPerSecond: CGFloat
    let visible: CGRect

    /// KRI-1788: tiles this far past either screen edge are mounted, so they decode before they scroll in.
    static func prefetchMargin(viewportWidth: CGFloat) -> CGFloat { viewportWidth * 0.75 }

    var body: some View {
        GeometryReader { proxy in
            let bounds = CGRect(origin: .zero, size: proxy.size)
            let viewport = bounds.intersection(visible)
            let reach = bounds.intersection(visible.insetBy(dx: -Self.prefetchMargin(viewportWidth: visible.width), dy: 0))
            if !reach.isNull, reach.width > 0, bounds.height > 0 {
                ForEach(pictures, id: \.self) { source in
                    tiles(source, in: bounds, viewport: viewport, reach: reach)
                }
                if !viewport.isNull, viewport.width > 0 {
                    ForEach(sounds, id: \.self) { source in
                        let left = max(viewport.minX, (source.start - start) * pixelsPerSecond)
                        let right = min(viewport.maxX, (source.end - start) * pixelsPerSecond)
                        if right > left {
                            TimelineWaveform(source: source, start: start + left / pixelsPerSecond, pixelsPerSecond: pixelsPerSecond)
                                .frame(width: right - left, height: bounds.height)
                                .offset(x: left)
                        }
                    }
                }
            }
        }
        .clipped()
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    /// One picture's tiles across an artwork: square-ish, filling the picture's span. The tiles a lane mounts and the
    /// ones `NativeTimelineTilePrefetch` plans come from here, so they ask for the same pictures.
    struct TileRow {
        let left: CGFloat
        let width: CGFloat
        let count: Int

        init?(_ source: TimelineSourceWindow, start: Double, pixelsPerSecond: CGFloat, size: CGSize) {
            let left = max(0, (source.start - start) * pixelsPerSecond)
            let right = min(size.width, (source.end - start) * pixelsPerSecond)
            guard right > left, size.height > 0 else { return nil }
            count = max(1, Int(((right - left) / size.height).rounded(.up)))
            width = (right - left) / CGFloat(count)
            self.left = left
        }

        var right: CGFloat { left + width * CGFloat(count) }
        func center(_ index: Int) -> CGFloat { left + (CGFloat(index) + 0.5) * width }

        func request(_ index: Int, of source: TimelineSourceWindow, start: Double,
                     pixelsPerSecond: CGFloat) -> KriaSourceFilmstripLoader.Sample {
            .init(url: source.url, time: source.sourceTime(at: start + center(index) / pixelsPerSecond),
                  loopStart: source.loops ? source.sourceStart : nil)
        }
    }

    @ViewBuilder private func tiles(_ source: TimelineSourceWindow, in bounds: CGRect, viewport: CGRect, reach: CGRect) -> some View {
        if let row = TileRow(source, start: start, pixelsPerSecond: pixelsPerSecond, size: bounds.size),
           row.right > reach.minX, row.left < reach.maxX {
            let first = max(0, Int((reach.minX - row.left) / row.width) - 1)
            let limit = min(row.count, Int(ceil((reach.maxX - row.left) / row.width)) + 1)
            ForEach(first..<limit, id: \.self) { index in
                let center = row.center(index)
                let onScreen = !viewport.isNull && center + row.width / 2 >= viewport.minX && center - row.width / 2 <= viewport.maxX
                TimelineTile(request: row.request(index, of: source, start: start, pixelsPerSecond: pixelsPerSecond),
                             urgency: onScreen ? .visible : .nearby)
                    .frame(width: row.width, height: bounds.height)
                    .clipped()
                    .position(x: center, y: bounds.midY)
            }
        }
    }
}

/// KRI-1788: plans every tile of a footage lane at its current zoom, nearest the playhead first, for the loader to
/// decode while nothing on screen waits. Tiles only mount near the screen, so without this a fast scroll into footage
/// not yet shown outruns the decoder and shows blank tiles. A new zoom or edit replaces the plan.
struct NativeTimelineTilePrefetch: View {
    struct Strip: Hashable {
        let pictures: [TimelineSourceWindow]
        let start: Double
        let width: CGFloat
        let height: CGFloat
    }

    let strips: [Strip]
    let pixelsPerSecond: CGFloat
    let playhead: Double

    private struct Plan: Equatable { let strips: [Strip]; let pixelsPerSecond: CGFloat }

    var body: some View {
        Color.clear
            .frame(width: 0, height: 0)
            .task(id: Plan(strips: strips, pixelsPerSecond: pixelsPerSecond), priority: .utility) {
                // One picture per file first, nearest the playhead: every tile of that file can show it until its own
                // decodes. Then every tile, nearest the playhead first.
                var firsts: [URL: (distance: Double, request: KriaSourceFilmstripLoader.Sample)] = [:]
                var planned: [(distance: Double, request: KriaSourceFilmstripLoader.Sample)] = []
                for strip in strips {
                    for source in strip.pictures {
                        guard let row = NativeTimelineArtwork.TileRow(source, start: strip.start, pixelsPerSecond: pixelsPerSecond,
                                                                      size: CGSize(width: strip.width, height: strip.height)) else { continue }
                        for index in 0..<row.count {
                            let time = strip.start + row.center(index) / pixelsPerSecond
                            let tile = (distance: abs(time - playhead),
                                        request: row.request(index, of: source, start: strip.start, pixelsPerSecond: pixelsPerSecond))
                            planned.append(tile)
                            if tile.distance < firsts[source.url]?.distance ?? .infinity { firsts[source.url] = tile }
                        }
                    }
                }
                let posters = firsts.values.sorted { $0.distance < $1.distance }.map(\.request)
                await KriaSourceFilmstripLoader.shared.prefetch(posters + planned.sorted { $0.distance < $1.distance }.map(\.request))
            }
            .accessibilityHidden(true)
    }
}

private struct TimelineTile: View {
    let request: KriaSourceFilmstripLoader.Sample
    let urgency: KriaSourceFilmstripLoader.Urgency
    @State private var loaded: (sample: KriaSourceFilmstripLoader.Sample, image: UIImage)?

    private struct Work: Equatable {
        let request: KriaSourceFilmstripLoader.Sample
        let urgency: KriaSourceFilmstripLoader.Urgency
    }

    /// A picture decoded before draws on the tile's first frame. While a new sample of the same file loads (a zoom),
    /// the tile keeps its previous picture instead of going blank; with none, it shows the file's decoded picture
    /// nearest in time, and before any is decoded the file's poster, until its own arrives (KRI-1788).
    private var image: UIImage? {
        if let loaded, loaded.sample == request { return loaded.image }
        let store = KriaSourceFilmstripLoader.shared.store
        return store.image(for: request)
            ?? loaded.flatMap { $0.sample.url == request.url ? $0.image : nil }
            ?? store.nearest(to: request)
            ?? store.posters.poster(for: request.url)
    }

    var body: some View {
        Color.clear.overlay {
            if let image { Image(uiImage: image).resizable().scaledToFill() }
        }
        .task(id: Work(request: request, urgency: urgency), priority: urgency == .visible ? .userInitiated : .utility) {
            if loaded?.sample == request { return }
            guard let image = await KriaSourceFilmstripLoader.shared.thumbnail(request, urgency: urgency),
                  !Task.isCancelled else { return }
            loaded = (request, image)
        }
    }
}

private struct TimelineWaveform: View {
    let source: TimelineSourceWindow
    let start: Double
    let pixelsPerSecond: CGFloat
    @State private var waveform: TimelineAudioCache.Waveform?

    var body: some View {
        Canvas { context, size in
            guard let waveform, waveform.url == source.url else { return }
            var path = Path()
            for x in stride(from: 1.0, to: size.width, by: 3) {
                let elapsed = (start + x / pixelsPerSecond - source.start) * source.rate
                guard elapsed >= 0, elapsed < source.span else { continue }
                let index = Int((source.sourceStart + elapsed) / waveform.duration * Double(waveform.peaks.count))
                guard waveform.peaks.indices.contains(index) else { continue }
                let half = CGFloat(waveform.peaks[index]) * size.height * 0.42
                path.move(to: CGPoint(x: x, y: size.height / 2 - half))
                path.addLine(to: CGPoint(x: x, y: size.height / 2 + half))
            }
            context.stroke(path, with: .color(KriaColor.mutedInk.opacity(0.65)), style: StrokeStyle(lineWidth: 1.6, lineCap: .round))
        }
        .task(id: source.url, priority: .utility) {
            let value = await TimelineAudioCache.shared.waveform(for: source.url)
            if !Task.isCancelled { waveform = value }
        }
    }
}

private actor TimelineAudioCache {
    struct Waveform: Sendable {
        let url: URL
        let duration: Double
        let peaks: [Float]
    }
    static let shared = TimelineAudioCache()
    private var entries: [URL: Task<Waveform?, Never>] = [:]
    private var order: [URL] = []

    func waveform(for url: URL) async -> Waveform? {
        guard url.isFileURL else { return nil }
        if let existing = entries[url] { return await existing.value }
        let task = Task(priority: .utility) { () -> Waveform? in
            guard let duration = try? await AVURLAsset(url: url).load(.duration).seconds,
                  duration.isFinite, duration > 0,
                  let peaks = await NativeSfxWaveformPeaks.load(url: url, buckets: Int(min(30000, ceil(duration * 60)))) else { return nil }
            return Waveform(url: url, duration: duration, peaks: peaks)
        }
        entries[url] = task
        order.append(url)
        if order.count > 24 { entries.removeValue(forKey: order.removeFirst())?.cancel() }
        return await task.value
    }
}
