import Foundation
import KriaMediaEngine

/// The effect groups on a cut (KRI-1830) or a loop (KRI-1831), as the edit holds them.
struct PlacedCutEffect: Equatable, Sendable {
    let id: String
    let isLoop: Bool
    let leftSlotID: String
    let rightSlotID: String
    let duration: Double
    let balance: Double
    let bypassed: Bool
    let activeTakeID: String?

    init?(_ group: JSONValue) {
        guard let raw = group.objectValue, let id = raw["id"]?.stringValue, let place = raw["placement"]?.objectValue,
              let type = place["type"]?.stringValue, ["cut", "loop"].contains(type),
              let left = place["left_slot_id"]?.stringValue, let right = place["right_slot_id"]?.stringValue,
              let duration = place["duration_s"]?.numberValue, duration.isFinite, duration > 0 else { return nil }
        self.id = id
        isLoop = type == "loop"
        (leftSlotID, rightSlotID, self.duration) = (left, right, duration)
        balance = isLoop ? 1 : place["balance"]?.numberValue ?? 0.5
        bypassed = place["bypassed"] == .bool(true)
        activeTakeID = raw["active_take_id"]?.stringValue
    }

    /// The whole output frames it covers, by the server's rules (`resolve_cut`, `resolve_loop`). nil: it does not fit here.
    func frames(in document: EditorDocument) -> Range<Int>? {
        let projection = NativeEditorInteraction.timelineProjection(slots: document.clips, carousel: document.carouselMoment,
                                                                    splitSections: document.splitScreenSections)
        let windows = projection.clipWindows.sorted { $0.start < $1.start }
        guard let left = windows.firstIndex(where: { document.clips[$0.sourceIndex].id == leftSlotID }),
              let right = windows.firstIndex(where: { document.clips[$0.sourceIndex].id == rightSlotID }) else { return nil }
        let count = max(1, Self.nearest(duration))
        if isLoop {
            guard left == windows.count - 1, right == 0 else { return nil }
            let total = Self.firstFrame(windows[left].end)
            guard total - count - 1 >= Self.firstFrame(windows[left].start) else { return nil }
            return (total - count)..<total
        }
        guard right == left + 1 else { return nil }
        let start = Self.firstFrame(windows[right].start) - Int((balance * Double(count) + 0.5).rounded(.down)), end = start + count
        // One frame of each clip stays visible.
        guard start - 1 >= Self.firstFrame(windows[left].start), end < Self.firstFrame(windows[right].end) else { return nil }
        return start..<end
    }

    static let fps = Double(EditorLimits.outputFPS)
    private static func nearest(_ seconds: Double) -> Int { Int((seconds * fps + 0.5).rounded(.down)) }
    private static func firstFrame(_ seconds: Double) -> Int { Int((seconds * fps - 0.001).rounded(.up)) }
}

/// The version as the live preview draws it: a full-screen card the document never holds.
struct CutEffectCard: Equatable {
    let card: EditorTimedEffect
    var item: NativeEditorTimelineItem {
        NativeEditorTimelineItem(selection: EditorSelection(kind: .mediaOverlay, id: card.id), start: card.startS, end: card.endS)
    }

    static func id(take: String) -> String { "cut-effect-" + take }

    init(take: String, file: String, frames: Range<Int>) {
        let start = Double(frames.lowerBound) / PlacedCutEffect.fps, end = Double(frames.upperBound) / PlacedCutEffect.fps
        let id = Self.id(take: take)
        // The version's first and last pictures are the clips' own, which are on screen already.
        card = EditorTimedEffect(id: id, startS: start, endS: end, kind: "video", raw: [
            "id": .string(id), "kind": .string("video"), "display_mode": .string("fullscreen"), "src_gcs_path": .string(file),
            "start_s": .number(start), "end_s": .number(end), "clip_trim_start_s": .number(1 / PlacedCutEffect.fps),
            "entrance_token": .string("none"), "exit_token": .string("none"),
        ])
    }
}

extension EditorDocument {
    var placedCutEffects: [PlacedCutEffect] { (effectGroups ?? []).compactMap(PlacedCutEffect.init) }
}

/// What the server last said about the effects, and the clips it said it about.
struct CutEffectReading: Equatable {
    var effects: [CutEffect] = []
    var clips: [EditorTimelineSlot] = []

    /// The version to draw for `placed`, or nil for the normal cut: only the server knows which versions fit, and what it
    /// said holds while the length and the two clips beside the join are the ones it saw.
    func take(_ id: String?, for placed: PlacedCutEffect, in document: EditorDocument) -> CutEffect.Take? {
        guard let effect = effects.first(where: { $0.id == placed.id }), effect.leftSlotID == placed.leftSlotID,
              effect.rightSlotID == placed.rightSlotID, abs(effect.duration - placed.duration) < 0.001,
              placed.isLoop || abs(effect.balance - placed.balance) < 0.001,
              [placed.leftSlotID, placed.rightSlotID].allSatisfy({ slot in
                  guard let now = document.clips.first(where: { $0.id == slot && !$0.removed }) else { return false }
                  return clips.first { $0.id == slot } == now
              }) else { return nil }
        return effect.usable(id)
    }

    /// `trial`: this version of one effect in place of the one it plays; a nil take is its normal cut.
    func cards(in document: EditorDocument, library: [CreationVisual], trial: (effect: String, take: String?)? = nil) -> [CutEffectCard] {
        document.placedCutEffects.compactMap { placed in
            let tried = trial.flatMap { $0.effect == placed.id ? $0 : nil }
            guard tried != nil || !placed.bypassed, let take = self.take(tried.map { $0.take } ?? placed.activeTakeID, for: placed, in: document),
                  let file = library.first(where: { $0.id == take.assetID && $0.kind == "video" && $0.status == "ready" })?.gcsPath,
                  let frames = placed.frames(in: document) else { return nil }
            return CutEffectCard(take: take.id, file: file, frames: frames)
        }
    }

    /// Files the preview needs and her Visuals do not list yet.
    func isMissingFile(in document: EditorDocument, library: [CreationVisual]) -> Bool {
        document.placedCutEffects.contains { placed in
            guard !placed.bypassed, let take = self.take(placed.activeTakeID, for: placed, in: document) else { return false }
            return !library.contains { $0.id == take.assetID }
        }
    }
}

/// A stretch of the edit to look at, with a version or without. A loop is two plays: the end of one, then the start of the next.
struct CutEffectPreview {
    struct Pass {
        let composition: LivePreviewComposition
        let from: Double
        let to: Double
    }

    let passes: [Pass]

    static let around = 1.5

    static func windows(_ frames: Range<Int>, isLoop: Bool, total: Double) -> [ClosedRange<Double>] {
        let from = max(0, Double(frames.lowerBound) / PlacedCutEffect.fps - around)
        guard isLoop else { return [from...min(total, Double(frames.upperBound) / PlacedCutEffect.fps + around)] }
        return [from...total, 0...min(total, around)]
    }
}

extension NativeEditorSession {
    /// Only a Montage the phone renders has them; whether this creator does is the server's answer.
    var canHaveCutEffects: Bool { rendersOnDevice && document.editFormat == "montage" }

    /// The cut after this clip, or the end of the video when nothing follows it.
    func cutEffectPlace(for selection: EditorSelection?) -> CutEffectPlace? {
        guard canHaveCutEffects, let slot = sourceWindowSlot(for: selection)?.slot, let id = slot.id, slot.splitSectionID == nil else { return nil }
        let played = document.clips.filter { !$0.removed }
        guard let index = played.firstIndex(where: { $0.id == id }) else { return nil }
        guard index + 1 < played.count else { return .loop }
        return played[index + 1].id.map { .cut(left: id, right: $0) }
    }

    /// Effects of this clip whose other clip is no longer beside it: they cannot play, and this is where she can take them out.
    func strandedCutEffects(for selection: EditorSelection?, among effects: [CutEffect]) -> [CutEffect] {
        guard case .cut(let left, let right)? = cutEffectPlace(for: selection) else {
            guard let id = sourceWindowSlot(for: selection)?.slot.id else { return [] }
            return effects.filter { $0.sound == nil && $0.leftSlotID == id }
        }
        let played = Set(document.clips.filter { !$0.removed }.compactMap(\.id))
        return effects.filter {
            guard $0.sound == nil else { return false }
            if $0.leftSlotID == left { return $0.rightSlotID != right }
            return $0.rightSlotID == left && !played.contains($0.leftSlotID)
        }
    }
}
