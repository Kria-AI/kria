import Foundation

/// A generated moment and what may change in each of its parts (KRI-1819). The routes and their answers are
/// docs/pipelines/video-groups.md, "Changing one part"; the server decides what a field allows, the phone draws it.
struct SavedMoment: Decodable, Equatable, Sendable, Identifiable {
    struct Field: Decodable, Equatable, Sendable {
        enum Edit: String, Decodable, Sendable {
            case local, newTake = "new_take", unavailable

            /// A word from a newer server: shown closed, never guessed.
            init(from decoder: Decoder) throws {
                self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unavailable
            }
        }

        let edit: Edit
        let value: JSONValue?
        let reason: String?
    }

    struct Part: Decodable, Equatable, Sendable, Identifiable {
        let id: String
        let role: String
        let lane: String?
        let rowID: String?
        let hidden: Bool
        let fields: [String: Field]

        enum CodingKeys: String, CodingKey { case id = "child_id", role, lane, rowID = "row_id", hidden, fields }
    }

    struct Take: Decodable, Equatable, Sendable, Identifiable {
        enum State: String, Decodable, Sendable {
            case active, earlier, candidate, rejected, unrecognized

            init(from decoder: Decoder) throws {
                self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unrecognized
            }
        }

        let id: String
        let assetID: String
        let state: State
        let available: Bool

        enum CodingKeys: String, CodingKey { case id = "take_id", assetID = "asset_id", state, available }
    }

    private struct NewTake: Decodable, Equatable, Sendable {
        let cutawayID: String?
        enum CodingKeys: String, CodingKey { case cutawayID = "cutaway_id" }
    }

    let id: String
    let kind: String
    let locale: String?
    let parts: [Part]
    let takes: [Take]
    private let newTake: NewTake?

    enum CodingKeys: String, CodingKey { case id = "group_id", kind, locale, parts = "children", takes, newTake = "new_take" }

    /// The clip whose quote and approval make another version. Nothing else here can lead to a paid request.
    var cutawayID: String? { newTake?.cutawayID }
    var candidates: [Take] { takes.filter { $0.state == .candidate && $0.available } }
}

struct SavedMoments: Decodable, Equatable, Sendable {
    let draftRevision: Int?
    let baseGeneration: String
    let moments: [SavedMoment]

    enum CodingKeys: String, CodingKey { case draftRevision = "draft_revision", baseGeneration = "base_generation", moments = "groups" }
}

enum MomentChange: Equatable, Sendable {
    case patch(part: String, [String: JSONValue])
    case accept(take: String)
    case reject(take: String)
    case undo
}

protocol SavedMomentClient: Sendable {
    func savedMoments(itemID: String) async throws -> SavedMoments
    /// `seen` is the listing the change was made on; the server refuses it once that part is no longer the same.
    func changeMoment(itemID: String, moment: String, _ change: MomentChange, seen: SavedMoments) async throws -> SavedMoments
}

extension KriaAPIClient {
    func savedMoments(itemID: String) async throws -> SavedMoments { throw APIError.unsupported }
    func changeMoment(itemID: String, moment: String, _ change: MomentChange, seen: SavedMoments) async throws -> SavedMoments {
        throw APIError.unsupported
    }
}

extension KriaAPI {
    func savedMoments(itemID: String) async throws -> SavedMoments {
        try await request(path: "plan-items/\(itemID)/effect-groups", method: "GET", bodyData: nil, decode: SavedMoments.self)
    }

    func changeMoment(itemID: String, moment: String, _ change: MomentChange, seen: SavedMoments) async throws -> SavedMoments {
        var body: [String: JSONValue] = ["draft_revision": seen.draftRevision.map { .number(Double($0)) } ?? .null,
                                         "base_generation": .string(seen.baseGeneration)]
        let path: String, method: String
        switch change {
        case .patch(let part, let patch): (path, method) = ("/children/\(part)", "PATCH"); body["patch"] = .object(patch)
        case .accept(let take): (path, method) = ("/takes/\(take)/accept", "POST")
        case .reject(let take): (path, method) = ("/takes/\(take)/reject", "POST")
        case .undo: (path, method) = ("/undo", "POST")
        }
        return try await request(path: "plan-items/\(itemID)/effect-groups/\(moment)" + path, method: method,
                                 bodyData: JSONEncoder().encode(body), decode: SavedMoments.self)
    }
}

/// Drives the moments of one edit. The server's listing is the state. One change is on its way at a time, and it names
/// the listing it was made on, so an answer that says the part has changed reloads and writes nothing.
@MainActor @Observable final class SavedMomentCoordinator {
    struct Edit {
        let client: any SavedMomentClient
        let itemID: String
        /// Puts what the phone changed and has not stored into the draft. False: it could not.
        let settle: () async -> Bool
        /// The server wrote the draft: the open editor reads it.
        let draftChanged: () async -> Void
    }

    private(set) var listing: SavedMoments?
    private(set) var problem: String?
    /// The change `problem` is about; nil when the list itself could not be read.
    private(set) var refused: MomentChange?
    /// The moment and change that is on its way.
    private(set) var sending: (moment: String, change: MomentChange)?
    private(set) var isLoading = false

    @ObservationIgnored private var edit: Edit?
    @ObservationIgnored private var generation = 0

    func configure(_ next: Edit) {
        if edit?.itemID != next.itemID { clear() }
        edit = next
    }

    /// A change still on its way belongs to the edit that was closed: its answer is dropped, so it holds nothing back.
    func clear() { edit = nil; listing = nil; problem = nil; refused = nil; sending = nil; generation += 1 }

    func moment(_ id: String) -> SavedMoment? { listing?.moments.first { $0.id == id } }

    /// The moment a row on the timeline or the preview belongs to.
    func moment(row: String, lane: String) -> String? {
        listing?.moments.first { $0.parts.contains { $0.rowID == row && $0.lane == lane } }?.id
    }

    /// A finished version that nobody has looked at yet.
    var waiting: String? { listing?.moments.first { !$0.candidates.isEmpty }?.id }

    /// `settling` first stores what the phone changed, so the listing says what the screen shows. A read that began
    /// before a change does not replace the change's answer.
    func load(settling: Bool = false) async {
        guard let edit, sending == nil else { return }
        if settling, !(await edit.settle()) { return }
        guard !Task.isCancelled, sending == nil else { return }
        let started = generation
        isLoading = true
        defer { isLoading = false }
        do {
            let read = try await edit.client.savedMoments(itemID: edit.itemID)
            guard started == generation, sending == nil, !Task.isCancelled else { return }
            if listing == nil { problem = nil }
            listing = read
        } catch {
            guard started == generation, !Task.isCancelled else { return }
            if listing == nil { problem = CutawayProblem(error).message }
        }
    }

    /// `shown` is what the creator saw in the fields she changed. After the phone's own edits were stored the listing is
    /// read again; if a field is no longer what she saw, somebody else changed it, and her tap is not sent.
    func send(_ change: MomentChange, to moment: String, shown: [String: JSONValue] = [:]) async {
        guard let edit, sending == nil, var seen = listing else { return }
        generation += 1
        let started = generation
        sending = (moment, change)
        problem = nil
        refused = change
        defer { if started == generation { sending = nil } }
        var repeated = false
        guard await edit.settle() else { return fail(CutawayProblem.failed.message, started) }
        do {
            let now = try await edit.client.savedMoments(itemID: edit.itemID)
            guard started == generation else { return }
            listing = now
            guard Self.same(change, moment, shown: shown, then: seen, now: now) else {
                await edit.draftChanged()
                return fail(String(localized: "This part changed since you opened it. Check it, then try again."), started)
            }
            seen = now
            let answer: SavedMoments
            do { answer = try await edit.client.changeMoment(itemID: edit.itemID, moment: moment, change, seen: seen) } catch {
                guard CutawayProblem(error) == .unreachable else { throw error }
                repeated = true
                answer = try await edit.client.changeMoment(itemID: edit.itemID, moment: moment, change, seen: seen)
            }
            guard started == generation else { return }
            listing = answer
            await edit.draftChanged()
        } catch {
            guard started == generation else { return }
            // The first request arrived and only its answer was lost, so the repeat finds the part changed: by her.
            if !(repeated && Self.isStale(error)) { fail(CutawayProblem(error).message, started) }
            if let now = try? await edit.client.savedMoments(itemID: edit.itemID), started == generation { listing = now }
            await edit.draftChanged()
        }
    }

    private func fail(_ message: String, _ started: Int) { if started == generation { problem = message } }

    private static func isStale(_ error: Error) -> Bool {
        if case .refused("effect_group_child_changed", _) = CutawayProblem(error) { true } else { false }
    }

    private static func same(_ change: MomentChange, _ moment: String, shown: [String: JSONValue], then: SavedMoments, now: SavedMoments) -> Bool {
        guard let before = then.moments.first(where: { $0.id == moment }), let after = now.moments.first(where: { $0.id == moment }) else { return false }
        switch change {
        case .patch(let part, let patch):
            guard let field = after.parts.first(where: { $0.id == part })?.fields else { return false }
            let old = before.parts.first { $0.id == part }?.fields
            return patch.keys.allSatisfy { key in close(shown[key] ?? old?[key]?.value, field[key]?.value) }
        case .accept, .reject:
            return before.takes.first { $0.state == .active }?.id == after.takes.first { $0.state == .active }?.id
        case .undo:
            return before.parts == after.parts && before.takes == after.takes
        }
    }

    private static func close(_ a: JSONValue?, _ b: JSONValue?) -> Bool {
        if let a = a?.numberValue, let b = b?.numberValue { return abs(a - b) < 1e-3 }
        return (a ?? .null) == (b ?? .null)
    }
}
