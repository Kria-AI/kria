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

    /// The version in the video now. nil: the normal cut plays.
    var playing: Take? { bypassed ? nil : usable(activeTakeID) }
}

struct VideoLoop: Decodable, Equatable, Sendable {
    let loop: CutEffect?
    /// The illustrated opening already leads from the last shot to the first.
    let openingCloses: Bool
    let hasMusic: Bool

    enum CodingKeys: String, CodingKey { case loop, openingCloses = "opening_closes", hasMusic = "has_music" }
}

/// The one prompt a creator may type. The server takes 1000 code points of it.
enum CutEffectWish {
    static let longest = 1000

    /// What the field keeps of `text`: a line break becomes a space, and joiners and control characters go.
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

    static func isEmpty(_ text: String) -> Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
}

/// What Kria wrote after looking at the shots, for one cut or the loop. The estimate goes back with the order and is not shown.
struct CutEffectIdea: Decodable, Equatable, Sendable, Identifiable {
    let id: String
    let kind: String
    let title: String
    let line: String
    let leftSlotID: String
    let rightSlotID: String
    let cutS: Double
    let seconds: Int
    let estimateUSD: String

    enum CodingKeys: String, CodingKey {
        case id, kind, title, line, leftSlotID = "left_slot_id", rightSlotID = "right_slot_id", cutS = "cut_s", seconds, estimateUSD = "estimate_usd"
    }

    /// The server's estimate is no number: then nothing could be ordered with it.
    var canMake: Bool { Double(estimateUSD).map { $0.isFinite && $0 >= 0 } ?? false }
    var place: CutEffectPlace { kind == "loop" ? .loop : .cut(left: leftSlotID, right: rightSlotID) }
}

struct CutEffectIdeas: Decodable, Equatable, Sendable {
    let message: String
    let ideas: [CutEffectIdea]
}

/// Where an effect is, or could be.
enum CutEffectPlace: Hashable, Sendable {
    case cut(left: String, right: String)
    case loop
}

/// What is asked about the shots. `place` nil is the whole video.
struct CutEffectQuestion: Equatable, Sendable {
    var place: CutEffectPlace?
    var wish = ""
    var another = false

    var body: [String: JSONValue] {
        var body: [String: JSONValue] = ["wish": .string(wish), "another": .bool(another)]
        switch place {
        case .cut(let left, let right): body["cut"] = .object(["left_slot_id": .string(left), "right_slot_id": .string(right)])
        case .loop: body["loop"] = .bool(true)
        case nil: break
        }
        return body
    }
}

/// One request that writes. `path` is under `/plan-items/{item_id}`.
enum CutEffectMove: Equatable, Sendable {
    /// Puts the loop where the video ends now, with the versions it has.
    case moveLoop(duration: Double)
    case change(CutEffectPlace, id: String, [String: JSONValue])
    case remove(CutEffectPlace, id: String)
    case choose(CutEffectPlace, id: String, take: String)

    var place: CutEffectPlace {
        switch self {
        case .moveLoop: .loop
        case .change(let place, _, _), .remove(let place, _), .choose(let place, _, _): place
        }
    }

    var method: String { if case .remove = self { "DELETE" } else { "POST" } }

    var path: String {
        switch self {
        case .moveLoop, .remove(.loop, _): "/loop"
        case .change(.loop, _, _): "/loop/change"
        case .choose(.loop, _, let take): "/loop/takes/\(take)/choose"
        case .change(_, let id, _), .remove(_, let id): "/transitions/\(id)"
        case .choose(_, let id, let take): "/transitions/\(id)/takes/\(take)/choose"
        }
    }

    var body: [String: JSONValue]? {
        switch self {
        case .moveLoop(let duration): ["duration_s": .number(duration)]
        case .change(_, _, let patch): patch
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
    /// Buys no clip. It may take most of a minute, because the shots are looked at.
    func cutEffectIdeas(itemID: String, _ question: CutEffectQuestion) async throws -> CutEffectIdeas
    /// Orders one version of `idea`. `tap` names the tap, so sending it again finds what it ordered.
    func makeCutEffect(itemID: String, _ idea: CutEffectIdea, tap: UUID) async throws
    func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer
}

extension KriaAPIClient {
    func transitions(itemID: String) async throws -> [CutEffect] { throw APIError.unsupported }
    func videoLoop(itemID: String) async throws -> VideoLoop { throw APIError.unsupported }
    func cutEffectIdeas(itemID: String, _ question: CutEffectQuestion) async throws -> CutEffectIdeas { throw APIError.unsupported }
    func makeCutEffect(itemID: String, _ idea: CutEffectIdea, tap: UUID) async throws { throw APIError.unsupported }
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

    func cutEffectIdeas(itemID: String, _ question: CutEffectQuestion) async throws -> CutEffectIdeas {
        try await request(path: "plan-items/\(itemID)/transitions/ideas", method: "POST", bodyData: JSONEncoder().encode(question.body),
                          decode: CutEffectIdeas.self, timeoutInterval: 120)
    }

    func makeCutEffect(itemID: String, _ idea: CutEffectIdea, tap: UUID) async throws {
        struct Made: Decodable { let kind: String }
        let body: [String: JSONValue] = ["tap": .string(tap.uuidString.lowercased()), "estimate_usd": .string(idea.estimateUSD)]
        _ = try await request(path: "plan-items/\(itemID)/transitions/ideas/\(idea.id)/make", method: "POST", bodyData: JSONEncoder().encode(body),
                              decode: Made.self)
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
