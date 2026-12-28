import Foundation

/// A generated clip over words the creator says: every version made for one passage of one edit. The routes and their
/// answers are docs/pipelines/generated-scenes.md, "Generated cutaways"; the server's list is the only state.
struct Cutaway: Decodable, Equatable, Sendable, Identifiable {
    struct Take: Decodable, Equatable, Sendable, Identifiable {
        enum State: String, Decodable, Sendable {
            case making, ready, failed, unknown
            /// A state from a newer server. The version is listed with the server's sentence.
            case unrecognized

            init(from decoder: Decoder) throws {
                self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unrecognized
            }
        }

        let id: String
        let state: State
        let canChoose: Bool
        let assetID: String?
        let message: String?

        enum CodingKeys: String, CodingKey { case id = "take_id", state, canChoose = "can_choose", assetID = "asset_id", message }
    }

    /// What a joke clip shows and why it may be out of the video (KRI-1826).
    struct Joke: Decodable, Equatable, Sendable {
        let ideaID: String
        let object: String
        let action: String
        /// Why the speaker shows instead of the clip: a code, nil while the clip may play.
        let reason: String?
        let cueID: String?
        let cueSoundID: String?

        enum CodingKeys: String, CodingKey {
            case ideaID = "idea_id", object, action, reason, cueID = "cue_id", cueSoundID = "cue_sound_effect_id"
        }

        /// A joke's card and its sound carry this and the clip's id as `effect_group_id` (`services/punchline.py`).
        static let groupPrefix = "punchline:"
    }

    let id: String
    let quote: String
    /// Poll again: a version is being made, or a chat turn holds the edit.
    let pending: Bool
    let needsReview: Bool
    let activeTakeID: String?
    let cardID: String?
    let start: Double?
    let end: Double?
    let undoChangeID: String?
    let takes: [Take]
    /// Only a joke clip has one. An older server sends none.
    let joke: Joke?

    enum CodingKeys: String, CodingKey {
        case id = "cutaway_id", quote, pending, needsReview = "needs_review", activeTakeID = "active_take_id", cardID = "card_id"
        case start = "start_s", end = "end_s", undoChangeID = "undo_change_id", takes, joke = "punchline"
    }

    var isMaking: Bool { takes.contains { $0.state == .making } }
    var canMakeAnother: Bool { !isMaking }
    var activeTake: Take? { takes.first { $0.id == activeTakeID } }
}

struct CutawayList: Decodable, Sendable { let cutaways: [Cutaway] }

/// What one tap approves: these words at this place in the edit, and the digest that names them.
struct CutawayQuote: Codable, Equatable, Sendable {
    let cutawayID: String
    let quote: String
    let saidAt: Double
    let digest: String
    let start: Double
    let length: Double

    enum CodingKeys: String, CodingKey {
        case cutawayID = "cutaway_id", quote, saidAt = "said_at_s", digest, start = "start_s", length = "length_s"
    }
}

/// KRI-1888: the version a move may take off the card, and where in its file the phone shows it start. The phone never
/// writes the draft, so a trim made here and not saved yet reaches the server only this way; the server keeps it for when
/// she comes back to that version. Without it the server keeps the draft's own trim.
struct CutawayLeaving: Equatable, Sendable {
    let takeID: String
    let trimS: Double

    var body: [String: JSONValue] { ["left_take_id": .string(takeID), "left_trim_s": .number(trimS)] }
}

enum CutawayAsk: Equatable, Sendable {
    case words(String, saidAt: Double)
    case cutaway(String)
    case joke(ideaID: String)
}

/// The chat's offer to make a clip (`cutaway_offer`), or its joke idea to approve first (`cutaway_idea`, KRI-1826).
struct CutawayOffer: Equatable, Sendable, Identifiable {
    static let eventType = "cutaway_offer"
    static let ideaEventType = "cutaway_idea"

    let itemID: String
    let offerID: String
    let cutawayID: String
    let quote: String
    let saidAt: Double
    let sequence: Int
    /// The joke idea this card asks about. Its clip can be made once she approves it.
    var ideaID: String? = nil

    var id: String { "cutaway-\(offerID.isEmpty ? cutawayID : offerID)" }

    /// One card per offer of this edit. Asking again posts a new offer_id, so a new card shows.
    /// An older event with no offer_id still draws once per clip, where it was first made.
    static func offers(in events: [ThreadEvent], itemID: String?) -> [Self] {
        guard let itemID else { return [] }
        var seen: Set<String> = []
        return events.filter { $0.eventType == eventType || $0.eventType == ideaEventType }.sorted { $0.sequence < $1.sequence }.compactMap { event in
            guard let payload = event.payload, payload["v"]?.numberValue == 1,
                  let item = payload["item_id"]?.stringValue, item.caseInsensitiveCompare(itemID) == .orderedSame,
                  let cutawayID = payload["cutaway_id"]?.stringValue, !cutawayID.isEmpty,
                  let quote = payload["quote"]?.stringValue, !quote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  let saidAt = payload["said_at_s"]?.numberValue else { return nil }
            let ideaID = payload["idea_id"]?.stringValue ?? ""
            let isIdea = event.eventType == ideaEventType
            guard !isIdea || !ideaID.isEmpty else { return nil }
            let offerID = isIdea ? ideaID : payload["offer_id"]?.stringValue ?? ""
            let key = offerID.isEmpty ? cutawayID : offerID
            guard seen.insert(key).inserted else { return nil }
            return Self(itemID: item, offerID: offerID, cutawayID: cutawayID, quote: quote, saidAt: saidAt, sequence: event.sequence,
                        ideaID: isIdea ? ideaID : nil)
        }
    }
}

/// Why a request about a clip did not go through.
enum CutawayProblem: Error, Equatable, Sendable {
    /// The server's refusal and its own sentence, whatever the code.
    case refused(code: String, message: String)
    /// No answer, or one that says to send the same request again. Every clip route takes a repeat.
    case unreachable
    case updateRequired
    case failed

    init(_ error: Error) {
        switch error {
        case let problem as Self: self = problem
        case let APIError.conflict(detail):
            if let code = detail.code, let message = detail.message { self = .refused(code: code, message: message) } else { self = .unreachable }
        case APIError.nativeUpdateRequired: self = .updateRequired
        case APIError.offline: self = .unreachable
        case let APIError.requestFailed(status, detail):
            if let code = detail.object?["code"]?.stringValue, let message = detail.object?["message"]?.stringValue {
                self = .refused(code: code, message: message)
            } else {
                self = status >= 500 || status == 408 || status == 429 ? .unreachable : .failed
            }
        case is URLError: self = .unreachable
        default: self = .failed
        }
    }

    var message: String {
        switch self {
        case .refused(_, let message): message
        case .unreachable: String(localized: "Couldn’t reach Kria. Try again.")
        case .updateRequired: String(localized: "Update Kria to make clips.")
        case .failed: String(localized: "That didn’t work. Try again.")
        }
    }
}

protocol CutawayClient: JokeClient {
    func cutaways(itemID: String) async throws -> [Cutaway]
    func quoteCutaway(itemID: String, _ ask: CutawayAsk) async throws -> CutawayQuote
    func makeCutaway(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway
    func makeCutawayTake(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway
    func pollCutaway(itemID: String, cutawayID: String, leaving: CutawayLeaving?) async throws -> Cutaway
    func chooseCutawayTake(itemID: String, cutawayID: String, takeID: String, leaving: CutawayLeaving?) async throws -> Cutaway
    func undoCutawayChange(itemID: String, cutawayID: String, changeID: String, leaving: CutawayLeaving?) async throws -> Cutaway
}

extension KriaAPIClient {
    func cutaways(itemID: String) async throws -> [Cutaway] { throw APIError.unsupported }
    func quoteCutaway(itemID: String, _ ask: CutawayAsk) async throws -> CutawayQuote { throw APIError.unsupported }
    func makeCutaway(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway { throw APIError.unsupported }
    func makeCutawayTake(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway { throw APIError.unsupported }
    func pollCutaway(itemID: String, cutawayID: String, leaving: CutawayLeaving?) async throws -> Cutaway { throw APIError.unsupported }
    func chooseCutawayTake(itemID: String, cutawayID: String, takeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        throw APIError.unsupported
    }
    func undoCutawayChange(itemID: String, cutawayID: String, changeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        throw APIError.unsupported
    }
}

extension KriaAPI {
    func cutaways(itemID: String) async throws -> [Cutaway] {
        try await request(path: "plan-items/\(itemID)/cutaways", method: "GET", bodyData: nil, decode: CutawayList.self).cutaways
    }
    func quoteCutaway(itemID: String, _ ask: CutawayAsk) async throws -> CutawayQuote {
        let body: [String: JSONValue] = switch ask {
        case .words(let quote, let saidAt): ["quote": .string(quote), "said_at_s": .number(saidAt)]
        case .cutaway(let id): ["cutaway_id": .string(id)]
        case .joke(let ideaID): ["idea_id": .string(ideaID)]
        }
        return try await cutaway(itemID, "/quote", body)
    }
    func makeCutaway(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        try await cutaway(itemID, "", ["quote": .string(quote.quote), "said_at_s": .number(quote.saidAt), "digest": .string(quote.digest)])
    }
    func makeCutawayTake(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        try await cutaway(itemID, "/\(quote.cutawayID)/takes", ["digest": .string(quote.digest)])
    }
    func pollCutaway(itemID: String, cutawayID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        try await cutaway(itemID, "/\(cutawayID)/poll", leaving?.body ?? [:])
    }
    func chooseCutawayTake(itemID: String, cutawayID: String, takeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        try await cutaway(itemID, "/\(cutawayID)/takes/\(takeID)/choose", leaving?.body ?? [:])
    }
    func undoCutawayChange(itemID: String, cutawayID: String, changeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
        try await cutaway(itemID, "/\(cutawayID)/changes/\(changeID)/undo", leaving?.body ?? [:])
    }
    private func cutaway<T: Decodable & Sendable>(_ itemID: String, _ path: String, _ body: [String: JSONValue]) async throws -> T {
        try await request(path: "plan-items/\(itemID)/cutaways" + path, method: "POST", bodyData: JSONEncoder().encode(body), decode: T.self)
    }
}
