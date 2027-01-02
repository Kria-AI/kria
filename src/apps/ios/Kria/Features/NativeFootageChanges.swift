import Foundation
import KriaMediaEngine

/// Her footage changed with AI in a Talking or Voiceover edit, as the edit holds it: an effect group over seconds of one
/// file (`footage_change`). It plays wherever those seconds play, under every card, and her own sound stays. The T rows are
/// docs/pipelines/visual-asks.md, the server's twin is `pipeline/phone_footage_changes.py`.
struct PlacedFootageChange: Equatable, Sendable {
    static let prefix = "visual-"

    let id: String
    let mediaID: String
    let start: Double
    let end: Double
    /// The second of the version that shows `start`.
    let trim: Double
    let isWide: Bool
    let bypassed: Bool
    let takeID: String
    let assetID: String

    init?(_ group: JSONValue) {
        guard let raw = group.objectValue, let id = raw["id"]?.stringValue, let place = raw["placement"]?.objectValue,
              place["type"]?.stringValue == "footage", let mediaID = place["media_id"]?.stringValue,
              let start = place["start_s"]?.numberValue, let end = place["end_s"]?.numberValue,
              let active = raw["active_take_id"]?.stringValue,
              let take = raw["takes"]?.arrayValue?.compactMap(\.objectValue).first(where: { $0["id"]?.stringValue == active }),
              let assetID = take["asset_id"]?.stringValue, let length = take["duration_s"]?.numberValue,
              [start, end, length].allSatisfy(\.isFinite) else { return nil }
        let trim = place["trim_s"]?.numberValue ?? 0
        let last = min(end, start + length - trim)
        guard last > start else { return nil }
        (self.id, self.mediaID, self.start, self.end, self.trim) = (id, mediaID, start, last, trim)
        (takeID, self.assetID) = (active, assetID)
        isWide = place["canvas"]?.stringValue == "landscape"
        bypassed = place["bypassed"] == .bool(true)
    }

    /// The ask it came from.
    var askID: String { id.hasPrefix(Self.prefix) ? String(id.dropFirst(Self.prefix.count)) : id }
}

/// A piece of her footage as the video plays it.
struct PlayedFootage: Equatable {
    var slotID: String?
    let mediaID: String
    let start: Double
    let end: Double
    let sourceStart: Double
    var rate = 1.0

    /// When the video shows this second of the file.
    func time(of second: Double) -> Double { start + (second - sourceStart) / rate }
}

/// The version as the live preview draws it: a full-screen card the document never holds.
struct FootageChangeCard: Equatable {
    /// The clip it lies over, for the compiler: the card follows that clip's black bars and stays under every other card.
    static let slotKey = "native_footage_slot"
    static let wideKey = "native_footage_wide"
    private static let shortest = 0.1

    let slotID: String?
    let card: EditorTimedEffect

    var item: NativeEditorTimelineItem {
        NativeEditorTimelineItem(selection: EditorSelection(kind: .mediaOverlay, id: card.id), start: card.startS, end: card.endS)
    }

    /// Over every piece of footage, the newest change that covers each second (rows T1, T3 and T12). `hidden`: seconds of
    /// the video where nothing may lie over her own picture.
    static func cards(_ changes: [PlacedFootageChange], over footage: [PlayedFootage], hidden: [ClosedRange<Double>],
                      file: (String) -> String?) -> [Self] {
        var result: [Self] = []
        var numbers: [String: Int] = [:]
        for piece in footage {
            var free = hidden.reduce([piece.start...max(piece.start, piece.end)], minus)
            for change in changes.reversed() where !change.bypassed && change.mediaID == piece.mediaID {
                guard let path = file(change.assetID) else { continue }
                let from = piece.time(of: change.start), to = piece.time(of: change.end)
                for span in free {
                    let start = max(span.lowerBound, from), end = min(span.upperBound, to)
                    guard end - start >= shortest - 0.000001 else { continue }
                    let number = numbers[change.takeID, default: 0]
                    numbers[change.takeID] = number + 1
                    let second = piece.sourceStart + (start - piece.start) * piece.rate
                    result.append(Self(change, piece, path: path, number: number, start: start, end: end,
                                       trim: max(0, change.trim + second - change.start)))
                }
                if to > from { free = minus(free, from...to) }
            }
        }
        return result
    }

    private static func minus(_ spans: [ClosedRange<Double>], _ taken: ClosedRange<Double>) -> [ClosedRange<Double>] {
        spans.flatMap { span -> [ClosedRange<Double>] in
            guard taken.lowerBound < span.upperBound, taken.upperBound > span.lowerBound else { return [span] }
            var left: [ClosedRange<Double>] = []
            if taken.lowerBound > span.lowerBound { left.append(span.lowerBound...taken.lowerBound) }
            if taken.upperBound < span.upperBound { left.append(taken.upperBound...span.upperBound) }
            return left
        }
    }

    private init(_ change: PlacedFootageChange, _ piece: PlayedFootage, path: String, number: Int, start: Double, end: Double, trim: Double) {
        slotID = piece.slotID
        let id = "footage-change-\(change.takeID)-\(number)"
        var raw: [String: JSONValue] = [
            "id": .string(id), "kind": .string("video"), "display_mode": .string("fullscreen"), "src_gcs_path": .string(path),
            "start_s": .number(start), "end_s": .number(end), "clip_trim_start_s": .number(trim), "playback_rate": .number(piece.rate),
            "entrance_token": .string("none"), "exit_token": .string("none"),
            Self.wideKey: .bool(change.isWide),
        ]
        if let slotID { raw[Self.slotKey] = .string(slotID) }
        card = EditorTimedEffect(id: id, startS: start, endS: end, kind: "video", raw: raw)
    }
}

extension EditorDocument {
    /// Oldest first: a later one plays over an earlier one.
    var footageChanges: [PlacedFootageChange] { (effectGroups ?? []).compactMap(PlacedFootageChange.init) }

    /// `footage` changed back to her own, or to the version again. Nothing is asked of the server.
    mutating func setBypassed(_ bypassed: Bool, footageChanges ids: Set<String>) {
        guard let groups = effectGroups else { return }
        effectGroups = groups.map { group in
            guard var raw = group.objectValue, let id = raw["id"]?.stringValue, ids.contains(id),
                  var place = raw["placement"]?.objectValue, place["type"]?.stringValue == "footage" else { return group }
            place["bypassed"] = .bool(bypassed)
            raw["placement"] = .object(place)
            return .object(raw)
        }
    }
}

extension NativeEditorSession {
    /// Only a video the phone renders has changes with AI: a Montage as pictures over its clips, a Talking or Voiceover
    /// video as changes of the footage itself. Whether this creator can ask for one is the server's answer.
    var canChangeShots: Bool { canHaveCutEffects || changesFootage }

    /// A version of this clip is what the video shows.
    func showsShotVersion(slotID: String) -> Bool { shotVersionAskID(slotID: slotID) != nil }

    /// The ask whose version this clip shows, the newest first.
    func shotVersionAskID(slotID: String) -> String? {
        guard changesFootage else { return shotVersions[slotID].flatMap { NativeShotVersions.askID($0.id) } }
        return changes(of: slotID).last { !$0.bypassed }?.askID
    }

    /// Her own clip, at once and in one undo step.
    @discardableResult
    func useOriginalShot(slotID: String) -> Bool {
        guard changesFootage else { return showOriginalShot(slotID: slotID) }
        return setBypassed(true, changes(of: slotID).filter { !$0.bypassed })
    }

    func canUseShotVersionAgain(_ selection: EditorSelection?) -> Bool {
        guard changesFootage else { return canShowShotVersionAgain(selection) }
        return shotSlotID(selection).map { !changes(of: $0).isEmpty && !showsShotVersion(slotID: $0) } ?? false
    }

    /// The version she put aside on this clip. `ask`: only that one.
    @discardableResult
    func useShotVersionAgain(slotID: String, ask: String? = nil) -> Bool {
        guard changesFootage else {
            if let ask, setAsideShotVersionID(slotID: slotID).flatMap(NativeShotVersions.askID) != ask { return false }
            return showShotVersionAgain(slotID: slotID)
        }
        return setBypassed(false, changes(of: slotID).filter { $0.bypassed && (ask == nil || $0.askID == ask) })
    }

    private func setBypassed(_ bypassed: Bool, _ changes: [PlacedFootageChange]) -> Bool {
        guard !changes.isEmpty else { return false }
        return transactDocument(sections: [.effectGroups]) { $0.setBypassed(bypassed, footageChanges: Set(changes.map(\.id))) }
    }

    /// The changes of any second this clip plays, oldest first.
    private func changes(of slotID: String) -> [PlacedFootageChange] {
        guard let piece = playedFootage.first(where: { $0.slotID == slotID }) else { return [] }
        return document.footageChanges.filter {
            $0.mediaID == piece.mediaID && min(piece.time(of: $0.end), piece.end) - max(piece.time(of: $0.start), piece.start) >= 0.1
        }
    }

    /// The name the open editor has for a shot the server named.
    func editorSlotID(among names: [String]) -> String? {
        let known = Set(document.clips.filter { !$0.removed }.compactMap(\.id))
        return names.first(where: known.contains)
    }
}
