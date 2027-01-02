import Foundation
import KriaMediaEngine

/// A shot Kria changed with AI. The server keeps the change as a full-screen picture over the shot (`visual-<ask>`), so
/// her own clip, its sound and its trims stay as they are underneath. The editor shows the two as one clip: the change
/// has no bar of its own, and goes wherever the seconds it was made from go. S rows in docs/pipelines/visual-asks.md.
enum NativeShotVersions {
    private static let prefix = "visual-"
    private static let idLength = UUID().uuidString.count
    /// The server refuses a shorter picture (`MIN_MEDIA_DURATION_S`).
    private static let shortest = 0.1
    private static let frame = 1.0 / Double(EditorLimits.outputFPS)

    /// The ask a row belongs to. A clip that was cut in two has a second row, `visual-<ask>~2`.
    static func askID(_ rowID: String) -> String? {
        guard rowID.hasPrefix(prefix) else { return nil }
        let rest = rowID.dropFirst(prefix.count), id = String(rest.prefix(idLength))
        guard UUID(uuidString: id) != nil, rest.count == idLength || rest.dropFirst(idLength).first == "~" else { return nil }
        return id
    }

    static func isVersion(_ block: EditorVisualBlock) -> Bool {
        block.kind == "media" && askID(block.id) != nil && block.raw["display_mode"]?.stringValue != "overlay"
    }

    /// How many more visuals of her own fit: the server takes twenty and does not count what Kria made for her, the AI
    /// versions of her clips and the animations on top (`VisualAsk.cardID`).
    static func room(_ document: EditorDocument) -> Int {
        max(0, 20 - document.visualBlocks.filter { askID($0.id) == nil && !$0.id.hasPrefix("graphic-") }.count)
    }

    static func hasRoom(_ document: EditorDocument) -> Bool { room(document) > 0 }

    private typealias Window = (slot: EditorTimelineSlot, index: Int, start: Double, end: Double)

    private static func windows(_ document: EditorDocument) -> [Window] {
        NativeEditorInteraction.timelineProjection(slots: document.clips, carousel: nil, splitSections: document.splitScreenSections)
            .baseClipWindows.compactMap { window in
                let slot = document.clips[window.sourceIndex]
                return slot.removed || slot.id == nil ? nil : (slot, window.sourceIndex, window.start, window.end)
            }
    }

    /// The one it starts in and does not play past. Two clips share the seconds of a transition: the later one counts.
    private static func owner(_ block: EditorVisualBlock, _ windows: [Window]) -> Window? {
        let starts = block.startS + frame, ends = block.endS - frame
        return windows.last { window in
            guard window.start <= starts, starts < window.end else { return false }
            return ends <= window.end
        }
    }

    /// The change over each clip, by the clip's `slot_id`.
    static func bySlot(_ document: EditorDocument) -> [String: EditorVisualBlock] {
        let changes = document.visualBlocks.filter(isVersion)
        guard !changes.isEmpty else { return [:] }
        let places = windows(document)
        return changes.reduce(into: [:]) { found, block in
            if let id = owner(block, places)?.slot.id { found[id] = block }
        }
    }

    struct Followed: Equatable {
        var removed: [String] = []
        /// A new row and the one it was copied from.
        var copies: [String: String] = [:]
        var isChanged = false
    }

    /// Puts every change of `previous` that the edit itself left alone back over its own footage in `next`.
    static func follow(_ next: inout EditorDocument, from previous: EditorDocument, kept: Set<String>) -> Followed {
        var result = Followed()
        let changes = previous.visualBlocks.filter { isVersion($0) && kept.contains($0.id) }
        guard !changes.isEmpty else { return result }
        let before = windows(previous), after = windows(next), known = Set(before.compactMap(\.slot.id))
        for block in changes {
            guard let old = owner(block, before), let oldID = old.slot.id else { continue }
            var pieces: [EditorVisualBlock] = []
            for place in after where belongs(place, to: old, known: known, next: next) {
                guard let piece = piece(of: block, over: old, on: place) else { continue }
                pieces.append(piece)
            }
            // The clip itself first: it keeps the row the server knows.
            if let own = pieces.firstIndex(where: { $0.raw[mark]?.stringValue == oldID }) { pieces.insert(pieces.remove(at: own), at: 0) }
            var used = Set(next.visualBlocks.map(\.id)).union(previous.visualBlocks.map(\.id))
            for at in pieces.indices {
                pieces[at].raw.removeValue(forKey: mark)
                guard at > 0, let ask = askID(block.id) else { continue }
                var number = 2
                while used.contains("\(prefix)\(ask)~\(number)") { number += 1 }
                pieces[at].id = "\(prefix)\(ask)~\(number)"
                pieces[at].raw["id"] = .string(pieces[at].id)
                used.insert(pieces[at].id)
                result.copies[pieces[at].id] = block.id
            }
            let index = next.visualBlocks.firstIndex { $0.id == block.id }
            if let index, pieces.count == 1, next.visualBlocks[index] == pieces[0] {
                if pieces[0] != block { result.isChanged = true }
                continue
            }
            if let index { next.visualBlocks.remove(at: index) }
            next.visualBlocks.insert(contentsOf: pieces, at: min(index ?? next.visualBlocks.count, next.visualBlocks.count))
            if pieces.isEmpty { result.removed.append(block.id) }
            result.isChanged = true
        }
        return result
    }

    /// Which clip a piece came from, while `follow` works.
    private static let mark = "_slot"

    /// The clip itself, the other half of a cut, or a duplicate right behind it.
    private static func belongs(_ place: Window, to old: Window, known: Set<String>, next: EditorDocument) -> Bool {
        guard place.slot.clipIndex == old.slot.clipIndex, let id = place.slot.id else { return false }
        if id == old.slot.id { return true }
        guard !known.contains(id) else { return false }
        if place.slot.parentSegmentID == old.slot.id { return true }
        return place.slot.parentSegmentID == nil && place.index > 0 && next.clips[place.index - 1].id == old.slot.id
            && place.slot.inS == old.slot.inS && place.slot.durationS == old.slot.durationS
    }

    private static func piece(of block: EditorVisualBlock, over old: Window, on place: Window) -> EditorVisualBlock? {
        var piece = block
        piece.raw[mark] = place.slot.id.map(JSONValue.string) ?? .null
        let was = NativeClipSourceClock(slot: old.slot), now = NativeClipSourceClock(slot: place.slot)
        let length = old.end - old.start
        if abs(was.start - now.start) < 0.000001, abs(was.rate - now.rate) < 0.000001, abs(length - (place.end - place.start)) < 0.000001 {
            // Only its place changed.
            let moved = place.start - old.start
            guard abs(moved) > 0.000001 else { return piece }
            piece.startS += moved
            piece.endS += moved
            return piece
        }
        let trim = block.raw["trim_start_s"]?.numberValue ?? 0
        let made = block.raw["source_duration_s"]?.numberValue ?? trim + block.endS - block.startS
        let last = min(made, block.raw["trim_end_s"]?.numberValue ?? made)
        // The second of her footage at which the AI clip starts.
        let origin = was.start + (block.startS - old.start - trim) * was.rate
        let begins = (origin - now.start) / now.rate
        let start = max(0, begins), end = min(place.end - place.start, begins + last)
        guard end - start >= shortest else { return nil }
        piece.startS = place.start + start
        piece.endS = place.start + end
        piece.raw["trim_start_s"] = .number(max(0, start - begins))
        return piece
    }
}
