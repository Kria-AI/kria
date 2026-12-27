import Foundation

/// A generated clip over a cut of a Montage (KRI-1830), or over its end so that it loops (KRI-1831). The routes and their
/// answers are docs/pipelines/transitions.md and loops.md; the server decides what fits, the phone draws it.
struct CutEffect: Decodable, Equatable, Sendable, Identifiable {
    struct Take: Decodable, Equatable, Sendable, Identifiable {
        enum State: String, Decodable, Sendable {
            case making, ready, alternative, rejected, failed, unknown
            /// A state from a newer server. The version is listed with the server's sentence.
            case unrecognized

            init(from decoder: Decoder) throws {
                self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unrecognized
            }
        }

        let id: String
        let state: State
        let message: String?
        let canChoose: Bool
        let assetID: String?

        enum CodingKeys: String, CodingKey { case id = "take_id", state, message, canChoose = "can_choose", assetID = "asset_id" }
    }

    enum Sound: String, Codable, Sendable {
        case asIs = "as_is", fade

        init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .asIs
        }
    }

    let id: String
    /// Why it does not play, and the server's words for it.
    let code: String?
    let message: String?
    let leftSlotID: String
    let rightSlotID: String
    let duration: Double
    let balance: Double
    let bypassed: Bool
    let activeTakeID: String?
    /// Poll again: a version is being made.
    let pending: Bool
    let takes: [Take]
    /// What a version holds that cannot be changed afterwards.
    let note: String
    /// Only a loop has one.
    let sound: Sound?

    enum CodingKeys: String, CodingKey {
        case id = "group_id", code, message, leftSlotID = "left_slot_id", rightSlotID = "right_slot_id", duration = "duration_s", balance, bypassed
        case activeTakeID = "active_take_id", pending, takes, note, sound
    }

    /// The version as the server says it may play now.
    func usable(_ take: String?) -> Take? { takes.first { $0.id == take && $0.canChoose && $0.assetID != nil } }
}

struct VideoLoop: Decodable, Equatable, Sendable {
    let loop: CutEffect?
    /// The illustrated opening already leads from the last shot to the first.
    let openingCloses: Bool
    let hasMusic: Bool

    enum CodingKeys: String, CodingKey { case loop, openingCloses = "opening_closes", hasMusic = "has_music" }
}

/// The creator's idea in the server's own fields: three for a transition, two for a loop.
struct CutEffectIdea: Equatable, Sendable {
    static let transitionFields = ["detail", "opening", "reveal"], loopFields = ["detail", "motif"]
    /// In code points, as the server counts.
    static let longest = 160

    var parts: [String: String]

    /// What the field keeps of `text`. The server refuses a line break, a control character or a joiner, so a line break
    /// becomes a space and the others go.
    static func typed(_ text: String) -> String {
        var kept = String.UnicodeScalarView()
        for scalar in text.unicodeScalars where kept.count < longest {
            switch scalar.properties.generalCategory {
            case .control where scalar.properties.isWhitespace: kept.append(" ")
            case .control, .format, .surrogate, .privateUse, .unassigned: continue
            default: kept.append(scalar)
            }
        }
        return String(kept)
    }

    func isComplete(_ fields: [String]) -> Bool {
        fields.allSatisfy { !(parts[$0] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    var json: JSONValue { .object(parts.mapValues { .string($0) }) }
}

struct CutEffectOptions: Decodable, Equatable, Sendable {
    struct Option: Decodable, Equatable, Sendable {
        let duration: Double
        let balance: Double
        enum CodingKeys: String, CodingKey { case duration = "duration_s", balance }
    }

    struct Starter: Decodable, Equatable, Sendable, Identifiable {
        let id: String
        let idea: CutEffectIdea

        init(from decoder: Decoder) throws {
            var parts = try [String: String](from: decoder)
            id = parts.removeValue(forKey: "id") ?? ""
            idea = CutEffectIdea(parts: parts)
        }
    }

    let recommended: String
    let message: String
    let options: [Option]
    let starters: [Starter]

    /// The server found something the two pictures share. A word this build does not know is not a recommendation.
    var connects: Bool { recommended == "transition" || recommended == "loop" }
}

struct CutEffectQuote: Decodable, Equatable, Sendable {
    let digest: String
    let estimateUSD: String
    let seconds: Int
    /// A finished version made from exactly this. Using it costs nothing.
    let reuseTakeID: String?

    enum CodingKeys: String, CodingKey { case digest, estimateUSD = "estimate_usd", seconds, reuseTakeID = "reuse_take_id" }
}

/// Where an effect is, or could be.
enum CutEffectPlace: Hashable, Sendable {
    case cut(left: String, right: String)
    case loop

    var fields: [String] { self == .loop ? CutEffectIdea.loopFields : CutEffectIdea.transitionFields }
}

/// One request that writes. `path` is under `/plan-items/{item_id}`.
enum CutEffectMove: Equatable, Sendable {
    case add(CutEffectPlace, duration: Double, balance: Double)
    case change(CutEffectPlace, id: String, [String: JSONValue])
    case remove(CutEffectPlace, id: String)
    /// Buys the version `digest` names, once.
    case make(CutEffectPlace, id: String, CutEffectIdea, digest: String)
    case choose(CutEffectPlace, id: String, take: String)

    var place: CutEffectPlace {
        switch self {
        case .add(let place, _, _), .change(let place, _, _), .remove(let place, _), .make(let place, _, _, _), .choose(let place, _, _): place
        }
    }

    var method: String { if case .remove = self { "DELETE" } else { "POST" } }

    var path: String {
        switch self {
        case .add(.loop, _, _), .remove(.loop, _): "/loop"
        case .change(.loop, _, _): "/loop/change"
        case .make(.loop, _, _, _): "/loop/takes"
        case .choose(.loop, _, let take): "/loop/takes/\(take)/choose"
        case .add: "/transitions"
        case .change(_, let id, _), .remove(_, let id): "/transitions/\(id)"
        case .make(_, let id, _, _): "/transitions/\(id)/takes"
        case .choose(_, let id, let take): "/transitions/\(id)/takes/\(take)/choose"
        }
    }

    var body: [String: JSONValue]? {
        switch self {
        case .add(.loop, let duration, _): ["duration_s": .number(duration)]
        case .add(.cut(let left, let right), let duration, let balance):
            ["left_slot_id": .string(left), "right_slot_id": .string(right), "duration_s": .number(duration), "balance": .number(balance)]
        case .change(_, _, let patch): patch
        case .make(_, _, let idea, let digest): ["idea": idea.json, "digest": .string(digest)]
        case .remove, .choose: nil
        }
    }
}

enum CutEffectAnswer: Equatable, Sendable {
    case effect(CutEffect), loop(VideoLoop), removed
}

protocol CutEffectClient: Sendable {
    func transitions(itemID: String) async throws -> [CutEffect]
    func videoLoop(itemID: String) async throws -> VideoLoop
    func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions
    func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote
    func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer
}

extension KriaAPIClient {
    func transitions(itemID: String) async throws -> [CutEffect] { throw APIError.unsupported }
    func videoLoop(itemID: String) async throws -> VideoLoop { throw APIError.unsupported }
    func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions { throw APIError.unsupported }
    func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote {
        throw APIError.unsupported
    }
    func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer { throw APIError.unsupported }
}

extension KriaAPI {
    private struct Listed: Decodable { let transitions: [CutEffect] }

    func transitions(itemID: String) async throws -> [CutEffect] {
        try await request(path: "plan-items/\(itemID)/transitions", method: "GET", bodyData: nil, decode: Listed.self).transitions
    }

    func videoLoop(itemID: String) async throws -> VideoLoop {
        try await request(path: "plan-items/\(itemID)/loop", method: "GET", bodyData: nil, decode: VideoLoop.self)
    }

    func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions {
        guard case .cut(let left, let right) = place else {
            return try await request(path: "plan-items/\(itemID)/loop/options", method: "POST", bodyData: nil, decode: CutEffectOptions.self)
        }
        return try await request(path: "plan-items/\(itemID)/transitions/options", method: "POST",
                                 bodyData: JSONEncoder().encode(["left_slot_id": left, "right_slot_id": right]), decode: CutEffectOptions.self)
    }

    func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote {
        let path = place == .loop ? "/loop/quote" : "/transitions/\(id)/quote"
        return try await request(path: "plan-items/\(itemID)" + path, method: "POST", bodyData: JSONEncoder().encode(["idea": idea.json]),
                                 decode: CutEffectQuote.self)
    }

    func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer {
        let path = "plan-items/\(itemID)" + move.path
        let body = try move.body.map { try JSONEncoder().encode($0) }
        if move.place == .loop {
            return .loop(try await request(path: path, method: move.method, bodyData: body, decode: VideoLoop.self))
        }
        if case .remove = move {
            _ = try await request(path: path, method: move.method, bodyData: body, decode: EmptyProjectResponse.self)
            return .removed
        }
        return .effect(try await request(path: path, method: move.method, bodyData: body, decode: CutEffect.self))
    }
}
