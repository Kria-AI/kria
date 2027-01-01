#if DEBUG
import Foundation
import KriaMediaEngine

/// The offline server's transitions and loop (`KRIA_EDITOR_CUT_EFFECT=1`, over `-ui-testing-editor-montage-layout`), with
/// the answers and rules of `routes/transitions.py` and `routes/loops.py`: ideas buy nothing, one tap on an idea puts it on its
/// cut and orders one version, the same tap finds the same version, and a version plays only once it is chosen.
///
/// `_REJECT=1`: the check refuses the first version. `_HOLD=1`: versions stay in the making. `_PLAIN=1`: the shots don't
/// connect. `_OPENING=1`: the opening closes the loop.
enum CutEffectUITestFixture {
    fileprivate static func flag(_ name: String) -> Bool { ProcessInfo.processInfo.environment["KRIA_EDITOR_CUT_EFFECT" + name] == "1" }

    static var isEnabled: Bool { flag("") }
    static let server = Server()

    private static let takes = (0..<4).map { "take-\($0)" }

    static let visuals: [CreationVisual] = takes.map {
        CreationVisual(cutaway: true, id: "asset-" + $0, kind: "video", status: "ready", sourceFilename: $0 + ".mp4", displayURL: Bundle.main.url(forResource: "featured-bosphorus", withExtension: "mp4"),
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
            var takes: [(id: String, state: String, tap: UUID)] = []
        }

        private let lock = NSLock()
        private var effects: [Effect] = []
        private var orders = 0
        private var asked = 0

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

        func cutEffectIdeas(itemID: String, _ question: CutEffectQuestion) async throws -> CutEffectIdeas {
            try lock.withLock {
                asked += 1
                let plain = flag("_PLAIN") && question.wish.isEmpty
                let places: [(kind: String, left: String, right: String)] = switch question.place {
                case .cut(let left, let right): [("cut", left, right)]
                case .loop: [("loop", "slot-1702", "slot-1700")]
                case nil: [("cut", "slot-1700", "slot-1701"), ("loop", "slot-1702", "slot-1700")]
                }
                let ideas: [JSONValue] = plain ? [] : places.enumerated().map { index, place -> JSONValue in
                    let own = index == 0 && !question.wish.isEmpty
                    return .object(["id": .string("idea-\(asked)-\(index)"), "kind": .string(place.kind),
                                    "title": .string(own ? "Your idea" : place.kind == "loop" ? "Sunlight back to the start" : "Tile into harbour"),
                                    "line": .string(own ? question.wish : "The camera moves through the blue and comes out in the next shot."),
                                    "left_slot_id": .string(place.left), "right_slot_id": .string(place.right),
                                    "start_s": .number(3), "cut_s": .number(4), "end_s": .number(5), "seconds": .number(2), "estimate_usd": .string("0.20")])
                }
                let message = plain ? "These two shots don’t share anything the camera could move through. The normal cut looks better."
                    : "Kria looked at your shots. Pick an idea, or describe your own."
                return try decode(.object(["code": .string(plain ? "no_ideas" : "ideas"), "message": .string(message), "ideas": .array(ideas)]))
            }
        }

        func makeCutEffect(itemID: String, _ idea: CutEffectIdea, tap: UUID) async throws {
            lock.withLock {
                let isLoop = idea.place == .loop, id = isLoop ? "loop-1" : "cut-\(idea.leftSlotID)"
                if !effects.contains(where: { $0.id == id }) {
                    effects.append(Effect(id: id, left: idea.leftSlotID, right: idea.rightSlotID, isLoop: isLoop, duration: 1, balance: isLoop ? 1 : 0.5))
                }
                guard let at = effects.firstIndex(where: { $0.id == id }), !effects[at].takes.contains(where: { $0.tap == tap }) else { return }
                effects[at].takes.append((id: "take-\(orders)", state: "making", tap: tap))
                orders += 1
            }
        }

        func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer {
            try lock.withLock {
                switch move {
                case .moveLoop(let duration):
                    let at = try index("loop-1")
                    effects[at].duration = duration
                    return try answer(at)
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
