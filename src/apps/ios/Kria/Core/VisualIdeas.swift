import Foundation

/// A change of one shot that Kria suggests after looking at the video (`routes/visual_asks.py`). Picking one makes it a
/// `VisualAsk`; nothing is made before that one is tapped.
struct VisualIdea: Decodable, Equatable, Sendable, Identifiable {
    let id: String
    let title: String
    /// What will be seen, in one sentence.
    let line: String
    /// Why this shot; empty when the idea is the creator's own.
    let why: String
    let slotID: String
    /// Every name of the shot, as in `VisualAsk`.
    var slotIDs: [String]? = nil
    let start: Double
    /// The clip's number in the video, from 1.
    let shot: Int
    let isAsked: Bool
    /// The shot as the video shows it. The link works for an hour.
    let stillURL: String?
    /// The change on it, once that picture is drawn.
    var previewURL: String? = nil

    enum CodingKeys: String, CodingKey {
        case id, title, line, why, slotID = "slot_id", slotIDs = "slot_ids", start = "start_s", shot, isAsked = "asked", stillURL = "still_url", previewURL = "preview_url"
    }

    func isAbout(_ slot: String) -> Bool { slotID == slot || slotIDs?.contains(slot) == true }
}

struct VisualIdeas: Decodable, Equatable, Sendable {
    /// A shot whose file did not open, so there is no idea for it.
    struct Skipped: Decodable, Equatable, Sendable {
        let slotID: String
        let shot: Int
        enum CodingKeys: String, CodingKey { case slotID = "slot_id", shot }
    }

    let code: String
    let message: String
    var ideas: [VisualIdea]
    let skipped: [Skipped]
}

protocol VisualIdeasClient: Sendable {
    /// Kria may look at the shots, which takes up to a minute. No clip is made.
    func visualIdeas(itemID: String, wish: String, another: Bool, slotID: String?) async throws -> VisualIdeas
    func pickVisualIdea(itemID: String, ideaID: String) async throws -> VisualAsk
    /// "Not for me", or its Undo. Answers with the ideas of the whole video.
    func dismissVisualIdea(itemID: String, ideaID: String, dismissed: Bool) async throws -> VisualIdeas
}

extension KriaAPIClient {
    func visualIdeas(itemID: String, wish: String, another: Bool, slotID: String?) async throws -> VisualIdeas { throw APIError.unsupported }
    func pickVisualIdea(itemID: String, ideaID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func dismissVisualIdea(itemID: String, ideaID: String, dismissed: Bool) async throws -> VisualIdeas { throw APIError.unsupported }
}

extension KriaAPI {
    func visualIdeas(itemID: String, wish: String, another: Bool, slotID: String?) async throws -> VisualIdeas {
        var body: [String: JSONValue] = ["wish": .string(wish), "another": .bool(another)]
        if let slotID { body["slot_id"] = .string(slotID) }
        return try await request(path: "plan-items/\(itemID)/visual-ideas", method: "POST", bodyData: JSONEncoder().encode(body),
                                 decode: VisualIdeas.self, timeoutInterval: 120)
    }

    func pickVisualIdea(itemID: String, ideaID: String) async throws -> VisualAsk {
        try await request(path: "plan-items/\(itemID)/visual-ideas/\(ideaID)/ask", method: "POST", bodyData: nil, decode: VisualAsk.self)
    }

    func dismissVisualIdea(itemID: String, ideaID: String, dismissed: Bool) async throws -> VisualIdeas {
        try await request(path: "plan-items/\(itemID)/visual-ideas/\(ideaID)/dismiss", method: "POST",
                          bodyData: JSONEncoder().encode(["dismissed": JSONValue.bool(dismissed)]), decode: VisualIdeas.self)
    }
}

/// Kria's ideas for one video: for all of it, and for a shot she picked. The chat and the editor share it. The failure
/// list (D1 to D10) is in docs/pipelines/visual-asks.md.
@MainActor final class VisualIdeasCoordinator: ObservableObject {
    enum Place: Hashable, Sendable { case video, shot(String) }

    private struct Edit {
        let client: any VisualIdeasClient
        let itemID: String
        let settle: () async -> Bool
    }

    @Published private var found: [Place: VisualIdeas] = [:]
    @Published private(set) var looking: Set<Place> = []
    @Published private var problems: [Place: String] = [:]
    /// The idea whose tap is on its way.
    @Published private(set) var picking: String?
    /// The one she just sent away, until she looks again.
    @Published private(set) var sentAway: VisualIdea?
    /// Ideas she closed in the editor. They stay in Visuals.
    @Published private var closedHints: Set<String> = []

    /// The idea chosen in the open shot panel: the editor shows it next to her own shot.
    @Published var compared: VisualIdea?

    /// Ideas she took: each is an ask now.
    private(set) var taken: Set<String> = []
    @Published private(set) var isOffered = false

    private var edit: Edit?
    /// Answers of another video are dropped.
    private var generation = 0

    func configure(client: any VisualIdeasClient, itemID: String, settle: @escaping () async -> Bool) {
        if edit?.itemID != itemID { clear() }
        edit = Edit(client: client, itemID: itemID, settle: settle)
        if !isOffered { isOffered = true }
    }

    func clear() {
        generation += 1
        (edit, found, looking, problems, picking, sentAway, closedHints, taken) = (nil, [:], [], [:], nil, nil, [], [])
        if compared != nil { compared = nil }
        if isOffered { isOffered = false }
    }

    // MARK: What the screens read

    func answer(_ place: Place) -> VisualIdeas? { found[place] }
    func ideas(_ place: Place) -> [VisualIdea] { (found[place]?.ideas ?? []).filter { !$0.isAsked } }
    func problem(_ place: Place) -> String? { problems[place] }
    func isLooking(_ place: Place) -> Bool { looking.contains(place) }

    func hint(for slotID: String?) -> VisualIdea? {
        guard let slotID else { return nil }
        return ideas(.video).first { $0.isAbout(slotID) && !closedHints.contains($0.id) }
    }

    func closeHint(_ idea: VisualIdea) { closedHints.insert(idea.id) }

    // MARK: What the creator does

    /// Asked once per screen. The server keeps what it saw, so asking again for the same video is quick and free. With
    /// `wish` the first idea is the creator's own. Not sent again by itself.
    @discardableResult func look(_ place: Place, wish: String = "", another: Bool = false) async -> VisualIdeas? {
        guard let edit, !looking.contains(place) else { return nil }
        let started = generation
        looking.insert(place)
        problems[place] = nil
        sentAway = nil
        defer { if started == generation { looking.remove(place) } }
        do {
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            let slotID: String? = if case .shot(let id) = place { id } else { nil }
            let answer = try await edit.client.visualIdeas(itemID: edit.itemID, wish: wish, another: another, slotID: slotID)
            guard started == generation else { return nil }
            found[place] = answer
            return answer
        } catch {
            if started == generation, !Task.isCancelled { problems[place] = CutawayProblem(error).message }
            return nil
        }
    }

    /// The idea as something Kria can make. Tapping it again finds the same one.
    func pick(_ idea: VisualIdea, at place: Place) async -> VisualAsk? {
        guard let edit, picking == nil else { return nil }
        let started = generation
        picking = idea.id
        problems[place] = nil
        defer { if started == generation { picking = nil } }
        do {
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            let ask = try await edit.client.pickVisualIdea(itemID: edit.itemID, ideaID: idea.id)
            guard started == generation else { return nil }
            taken.insert(idea.id)
            hide(idea)
            return ask
        } catch {
            if started == generation, !Task.isCancelled { problems[place] = CutawayProblem(error).message }
            return nil
        }
    }

    func sendAway(_ idea: VisualIdea) async {
        let before = found
        hide(idea)
        sentAway = idea
        if await !dismiss(idea, true) { (found, sentAway) = (before, nil) }
    }

    func bringBack() async {
        guard let idea = sentAway else { return }
        if await dismiss(idea, false) { sentAway = nil }
    }

    private func dismiss(_ idea: VisualIdea, _ dismissed: Bool) async -> Bool {
        guard let edit else { return false }
        let started = generation
        problems[.video] = nil
        do {
            let answer = try await edit.client.dismissVisualIdea(itemID: edit.itemID, ideaID: idea.id, dismissed: dismissed)
            guard started == generation else { return true }
            found[.video] = answer
            if !dismissed {
                found = found.filter { place, _ in if case .shot(let slot) = place { !idea.isAbout(slot) } else { true } }
            }
            return true
        } catch {
            if started == generation { problems[.video] = CutawayProblem(error).message }
            return started != generation
        }
    }

    private func hide(_ idea: VisualIdea) {
        for place in found.keys { found[place]?.ideas.removeAll { $0.id == idea.id } }
    }
}
