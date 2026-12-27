import Foundation

/// A joke idea for a figurative phrase she says (KRI-1826): one object doing one thing. She approves it before anything is
/// priced, and the clip it becomes is an ordinary `Cutaway` with `joke` set. The routes and their answers are
/// docs/pipelines/generated-scenes.md, "Joke clips timed to the punchline".
struct JokeIdea: Decodable, Equatable, Sendable, Identifiable {
    enum Status: String, Decodable, Sendable {
        case proposed, approved, rejected
        /// A status from a newer server. The idea is shown and offers no clip.
        case unrecognized

        init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unrecognized
        }
    }

    let id: String
    let cutawayID: String
    /// The words she says, and when on the recording.
    let quote: String
    let saidAt: Double
    let object: String
    let action: String
    let status: Status

    enum CodingKeys: String, CodingKey { case id = "idea_id", cutawayID = "cutaway_id", quote, saidAt = "said_at_s", object, action, status }
}

struct JokeIdeaList: Decodable, Sendable { let ideas: [JokeIdea] }

enum JokeChange: Equatable, Sendable {
    case approve, reject
    /// Her own words. The idea goes back to be approved.
    case words(object: String, action: String)
    /// The second of the video where she reacts, which is where the clip ends.
    case reaction(Double)
}

/// What the "Joke clips" page sends: the words she says and, when the idea is hers, what it shows.
struct JokeRequest: Equatable, Sendable {
    struct Own: Equatable, Sendable {
        let object: String
        let action: String
    }

    static let longestQuote = 300

    let quote: String
    var own: Own? = nil
    /// A new idea beside the one these words already have.
    var another = false

    var body: [String: JSONValue] {
        var body: [String: JSONValue] = ["quote": .string(quote)]
        if let own { (body["object"], body["action"]) = (.string(own.object), .string(own.action)) }
        if another { body["another"] = .bool(true) }
        return body
    }
}

protocol JokeClient: Sendable {
    func jokeIdeas(itemID: String) async throws -> [JokeIdea]
    func askForJoke(itemID: String, _ request: JokeRequest) async throws -> JokeIdea
    func changeJoke(itemID: String, ideaID: String, _ change: JokeChange) async throws -> JokeIdea
    func makeJoke(itemID: String, ideaID: String, _ quote: CutawayQuote) async throws -> Cutaway
    /// The clip's cue sound, or none. The clip itself never changes.
    func setJokeCue(itemID: String, cutawayID: String, soundID: String?) async throws -> Cutaway
}

extension JokeClient {
    func jokeIdeas(itemID: String) async throws -> [JokeIdea] { throw APIError.unsupported }
    func askForJoke(itemID: String, _ request: JokeRequest) async throws -> JokeIdea { throw APIError.unsupported }
    func changeJoke(itemID: String, ideaID: String, _ change: JokeChange) async throws -> JokeIdea { throw APIError.unsupported }
    func makeJoke(itemID: String, ideaID: String, _ quote: CutawayQuote) async throws -> Cutaway { throw APIError.unsupported }
    func setJokeCue(itemID: String, cutawayID: String, soundID: String?) async throws -> Cutaway { throw APIError.unsupported }
}

extension KriaAPI {
    func jokeIdeas(itemID: String) async throws -> [JokeIdea] {
        try await request(path: "plan-items/\(itemID)/cutaways/ideas", method: "GET", bodyData: nil, decode: JokeIdeaList.self).ideas
    }
    func askForJoke(itemID: String, _ request: JokeRequest) async throws -> JokeIdea { try await joke(itemID, "/ideas", request.body) }
    func changeJoke(itemID: String, ideaID: String, _ change: JokeChange) async throws -> JokeIdea {
        switch change {
        case .approve: try await joke(itemID, "/ideas/\(ideaID)/approve", [:])
        case .reject: try await joke(itemID, "/ideas/\(ideaID)/reject", [:])
        case .words(let object, let action):
            try await joke(itemID, "/ideas/\(ideaID)", ["object": .string(object), "action": .string(action)], method: "PATCH")
        case .reaction(let second): try await joke(itemID, "/ideas/\(ideaID)", ["reaction_at_s": .number(second)], method: "PATCH")
        }
    }
    func makeJoke(itemID: String, ideaID: String, _ quote: CutawayQuote) async throws -> Cutaway {
        try await joke(itemID, "", ["idea_id": .string(ideaID), "digest": .string(quote.digest)])
    }
    func setJokeCue(itemID: String, cutawayID: String, soundID: String?) async throws -> Cutaway {
        try await joke(itemID, "/\(cutawayID)/cue", ["sound_effect_id": soundID.map(JSONValue.string) ?? .null])
    }
    private func joke<T: Decodable & Sendable>(_ itemID: String, _ path: String, _ body: [String: JSONValue], method: String = "POST") async throws -> T {
        try await request(path: "plan-items/\(itemID)/cutaways" + path, method: method, bodyData: JSONEncoder().encode(body), decode: T.self)
    }
}
