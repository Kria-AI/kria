#if DEBUG
import Foundation
import KriaMediaEngine

/// The offline server's transitions and loop (`KRIA_EDITOR_CUT_EFFECT=1`, over `-ui-testing-editor-montage-layout`), with
/// the answers and rules of `routes/transitions.py` and `routes/loops.py`: adding buys nothing, an approval names the price
/// it was shown, the same approval finds the same version, and a version plays only once it is chosen.
///
/// `_REJECT=1`: the check refuses the first version. `_HOLD=1`: versions stay in the making. `_PLAIN=1`: the shots don't
/// connect. `_OPENING=1`: the opening closes the loop.
enum CutEffectUITestFixture {
    fileprivate static func flag(_ name: String) -> Bool { ProcessInfo.processInfo.environment["KRIA_EDITOR_CUT_EFFECT" + name] == "1" }

    static var isEnabled: Bool { flag("") }
    static let server = Server()

    private static let takes = (0..<4).map { "take-\($0)" }

    static let visuals: [CreationVisual] = takes.map {
        CreationVisual(cutaway: true, id: "asset-" + $0, kind: "video", status: "ready", sourceFilename: $0 + ".mp4", displayURL: nil,
                       previewURL: nil, retryable: nil, gcsPath: "users/fixture/plan/fixture/pool/\($0).mp4", durationS: 4)
    }

    /// Every version is a bundled portrait clip that looks nothing like the footage.
    static func media() -> [String: ResolvedEditorSource] {
        guard let url = Bundle.main.url(forResource: "featured-bosphorus", withExtension: "mp4"),
              let fingerprint = try? SHA256Fingerprinter().fingerprint(file: url) else { return [:] }
        return Dictionary(uniqueKeysWithValues: takes.map { take in
            ("overlay:" + CutEffectCard.id(take: take), ResolvedEditorSource(clipIndex: -1, mediaID: "featured-bosphorus", asset: MediaAsset(
                id: "featured-bosphorus", relativePath: url.lastPathComponent, fingerprint: fingerprint, duration: 4,
                naturalSize: MediaSize(width: 640, height: 1138)), url: url))
        })
    }

    final class Server: CutEffectClient, @unchecked Sendable {
        private struct Effect {
            let id: String, left: String, right: String, isLoop: Bool
            var duration: Double, balance: Double, bypassed = false, fades = false
            var active: String?
            var takes: [(id: String, state: String, idea: String, digest: String)] = []
        }

        private let lock = NSLock()
        private var effects: [Effect] = []
        private var orders = 0

        /// The draft's `effect_groups`.
        var groups: [JSONValue] {
            lock.withLock {
                effects.map { effect in
                    var place: [String: JSONValue] = ["type": .string(effect.isLoop ? "loop" : "cut"), "left_slot_id": .string(effect.left),
                                                      "right_slot_id": .string(effect.right), "duration_s": .number(effect.duration), "bypassed": .bool(effect.bypassed)]
                    if effect.isLoop { place["sound"] = .string(effect.fades ? "fade" : "as_is") } else { place["balance"] = .number(effect.balance) }
                    return .object(["id": .string(effect.id), "version": .number(effect.isLoop ? 2 : 1), "kind": .string(effect.isLoop ? "loop" : "cut_effect"),
                                    "placement": .object(place), "active_take_id": effect.active.map { .string($0) } ?? .null])
                }
            }
        }

        func transitions(itemID: String) async throws -> [CutEffect] {
            try lock.withLock { step(loops: false); return try effects.filter { !$0.isLoop }.map(view) }
        }

        func videoLoop(itemID: String) async throws -> VideoLoop { try lock.withLock { step(loops: true); return try loop() } }

        func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions {
            let plain = flag("_PLAIN"), isLoop = place == .loop
            var starter: [String: JSONValue] = isLoop ? ["detail": .string("the open sea"), "motif": .string("the sunlight")]
                : ["detail": .string("the wall tiles"), "opening": .string("a blue tile"), "reveal": .string("the harbour")]
            starter["id"] = .string("first")
            let recommended = plain ? (isLoop ? "original_end" : "plain_cut") : (isLoop ? "loop" : "transition")
            let message = plain ? "These two shots don’t share anything the camera could move through. The normal cut looks better."
                : "Both shots have blue that can fill the frame."
            let option: JSONValue = .object(["duration_s": .number(1), "balance": .number(0.5)])
            return try decode(.object(["recommended": .string(recommended), "message": .string(message),
                                       "options": .array([option]), "starters": .array([.object(starter)])]))
        }

        func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote {
            try lock.withLock {
                let effect = try effects[index(id)], idea = made(effect, idea), digest = "\(effect.takes.count)|" + idea
                let reuse = effect.takes.first { $0.idea == idea && $0.state == "ready" }?.id
                return try decode(.object(["digest": .string(digest), "estimate_usd": .string(reuse == nil ? "0.42" : "0.00"), "seconds": .number(3),
                                           "reuse_take_id": reuse.map { .string($0) } ?? .null]))
            }
        }

        func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer {
            try lock.withLock {
                switch move {
                case .add(let place, let duration, let balance):
                    var (left, right) = ("slot-1702", "slot-1700")
                    if case .cut(let from, let to) = place { (left, right) = (from, to) }
                    let isLoop = place == .loop
                    effects.removeAll { isLoop && $0.isLoop }
                    effects.append(Effect(id: isLoop ? "loop-1" : "cut-\(left)", left: left, right: right, isLoop: isLoop, duration: duration, balance: balance))
                    return try answer(effects.count - 1)
                case .change(_, let id, let patch):
                    let at = try index(id)
                    if let value = patch["duration_s"]?.numberValue { effects[at].duration = value; stale(at) }
                    if let value = patch["balance"]?.numberValue { effects[at].balance = value; stale(at) }
                    if let value = patch["bypassed"]?.boolValue { effects[at].bypassed = value }
                    if let value = patch["sound"]?.stringValue { effects[at].fades = value == "fade" }
                    return try answer(at)
                case .remove(let place, let id):
                    effects.remove(at: try index(id))
                    return place == .loop ? .loop(try loop()) : .removed
                case .make(_, let id, let idea, let digest):
                    let at = try index(id)
                    // The same approval finds the version it bought.
                    if effects[at].takes.contains(where: { $0.digest == digest }) { return try answer(at) }
                    let idea = made(effects[at], idea)
                    guard digest == "\(effects[at].takes.count)|" + idea else {
                        throw CutawayProblem.refused(code: "quote_changed", message: "The edit changed, so the price has to be checked again.")
                    }
                    effects[at].takes.append((id: "take-\(orders)", state: "making", idea: idea, digest: digest))
                    orders += 1
                    return try answer(at)
                case .choose(_, let id, let take):
                    let at = try index(id)
                    effects[at].active = take
                    return try answer(at)
                }
            }
        }

        // MARK: Rules

        private func index(_ id: String) throws -> Int {
            guard let at = effects.firstIndex(where: { $0.id == id }) else {
                throw CutawayProblem.refused(code: "effect_group_missing", message: "This effect is no longer in the video.")
            }
            return at
        }

        /// What a version is made from.
        private func made(_ effect: Effect, _ idea: CutEffectIdea) -> String {
            "\(effect.duration)|\(effect.balance)|" + idea.parts.keys.sorted().map { idea.parts[$0] ?? "" }.joined(separator: "|")
        }

        /// A poll moves the version on.
        private func step(loops: Bool) {
            guard !flag("_HOLD") else { return }
            for at in effects.indices where effects[at].isLoop == loops {
                for take in effects[at].takes.indices where effects[at].takes[take].state == "making" {
                    effects[at].takes[take].state = flag("_REJECT") && effects[at].takes[take].id == "take-0" ? "rejected" : "ready"
                }
            }
        }

        private func stale(_ at: Int) {
            for take in effects[at].takes.indices where effects[at].takes[take].state == "ready" { effects[at].takes[take].state = "alternative" }
        }

        private func answer(_ at: Int) throws -> CutEffectAnswer { effects[at].isLoop ? .loop(try loop()) : .effect(try view(effects[at])) }

        private func loop() throws -> VideoLoop {
            VideoLoop(loop: try effects.first(where: \.isLoop).map(view), openingCloses: flag("_OPENING"), hasMusic: true)
        }

        private func view(_ effect: Effect) throws -> CutEffect {
            let plays = effect.takes.contains { $0.id == effect.active && $0.state == "ready" }
            let waiting = effect.isLoop ? "The video keeps its end until you use a version." : "The normal cut plays until you use a version."
            let takes: [JSONValue] = effect.takes.map { take in
                let asset: JSONValue = take.state == "making" ? .null : .string("asset-" + take.id)
                let message: JSONValue = take.state == "rejected" ? .string("The picture jumps in the middle.") : .null
                return .object(["take_id": .string(take.id), "state": .string(take.state), "can_choose": .bool(take.state == "ready"),
                                "asset_id": asset, "message": message])
            }
            var answer: [String: JSONValue] = [
                "group_id": .string(effect.id), "left_slot_id": .string(effect.left), "right_slot_id": .string(effect.right),
                "duration_s": .number(effect.duration), "balance": .number(effect.balance), "bypassed": .bool(effect.bypassed),
                "pending": .bool(effect.takes.contains { $0.state == "making" }), "takes": .array(takes),
                "note": .string("Titles, captions, music and sound stay as they are. The camera movement is part of the clip."),
            ]
            if !plays { answer["message"] = .string(waiting) }
            if let active = effect.active { answer["active_take_id"] = .string(active) }
            if effect.isLoop { answer["sound"] = .string(effect.fades ? "fade" : "as_is") }
            return try decode(.object(answer))
        }

        private func flag(_ name: String) -> Bool { CutEffectUITestFixture.flag(name) }

        private func decode<T: Decodable>(_ value: JSONValue) throws -> T { try JSONDecoder().decode(T.self, from: JSONEncoder().encode(value)) }
    }
}
#endif
