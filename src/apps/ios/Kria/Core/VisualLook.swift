import Foundation

/// One look over every shot of a Montage, asked for in its chat. A group of ordinary asks (`VisualAsk`) that are made, put in
/// and taken out together. The routes and the failure list (K1 to K7) are in docs/pipelines/visual-asks.md.
struct VisualLook: Decodable, Equatable, Sendable, Identifiable {
    let id: String
    let title: String
    let state: VisualAsk.State
    /// Shots it can change, all shots of the video, and the ones that have it now.
    let shots: Int
    let of: Int
    let placed: Int
    /// As the server wrote it, for the shots another tap would make. nil: there are none.
    let estimateUSD: String?
    /// The ones for the card come first.
    let asks: [VisualAsk]

    enum CodingKeys: String, CodingKey { case id = "look_id", title, state, shots, of, placed, estimateUSD = "estimate_usd", asks }

    var canBeMade: Bool {
        state != .making && state != .unrecognized && estimateUSD.flatMap(Double.init).map { $0.isFinite && $0 > 0 } == true
    }
    /// Why it is not in the video, when a shot says so.
    var message: String? { asks.lazy.compactMap(\.message).first { !$0.isEmpty } }
}

/// The chat's card for one look (`visual_look_offer`).
struct VisualLookOffer: Equatable, Sendable, Identifiable {
    static let eventType = "visual_look_offer"

    let lookID: String
    let sequence: Int
    var id: String { "visual-look-\(lookID)" }

    static func offers(in events: [ThreadEvent], itemID: String?) -> [Self] {
        guard let itemID else { return [] }
        var seen: Set<String> = []
        return events.filter { $0.eventType == eventType }.sorted { $0.sequence < $1.sequence }.compactMap { event in
            guard let payload = event.payload, payload["v"]?.numberValue == 1,
                  let item = payload["item_id"]?.stringValue, item.caseInsensitiveCompare(itemID) == .orderedSame,
                  let lookID = payload["look_id"]?.stringValue, !lookID.isEmpty, seen.insert(lookID).inserted else { return nil }
            return Self(lookID: lookID, sequence: event.sequence)
        }
    }
}

protocol VisualLookClient: Sendable {
    func visualLook(itemID: String, lookID: String) async throws -> VisualLook
    /// Buys a clip for every shot that has none, for `estimateUSD` in all.
    func makeVisualLook(itemID: String, lookID: String, estimateUSD: String) async throws -> VisualLook
    func placeVisualLook(itemID: String, lookID: String) async throws -> VisualLook
    func removeVisualLook(itemID: String, lookID: String) async throws -> VisualLook
}

extension KriaAPIClient {
    func visualLook(itemID: String, lookID: String) async throws -> VisualLook { throw APIError.unsupported }
    func makeVisualLook(itemID: String, lookID: String, estimateUSD: String) async throws -> VisualLook { throw APIError.unsupported }
    func placeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { throw APIError.unsupported }
    func removeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { throw APIError.unsupported }
}

extension KriaAPI {
    func visualLook(itemID: String, lookID: String) async throws -> VisualLook { try await sendVisualLook(itemID, lookID, "GET") }
    func makeVisualLook(itemID: String, lookID: String, estimateUSD: String) async throws -> VisualLook {
        try await sendVisualLook(itemID, lookID + "/make", "POST", ["estimate_usd": .string(estimateUSD)])
    }
    func placeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { try await sendVisualLook(itemID, lookID + "/place", "POST") }
    func removeVisualLook(itemID: String, lookID: String) async throws -> VisualLook { try await sendVisualLook(itemID, lookID, "DELETE") }

    private func sendVisualLook(_ itemID: String, _ path: String, _ method: String, _ body: [String: JSONValue]? = nil) async throws -> VisualLook {
        try await request(path: "plan-items/\(itemID)/visual-looks/\(path)", method: method, bodyData: try body.map { try JSONEncoder().encode($0) },
                          decode: VisualLook.self)
    }
}

/// Reads, buys and moves the looks of one video. Only `make` can pay, and only from her tap.
@MainActor final class VisualLookCoordinator: ObservableObject {
    enum Step: Equatable { case reading, making, placing, removing }

    private struct Edit {
        let client: any VisualLookClient
        let itemID: String
        let consent: () async -> GeneratedMediaConsentAnswer
        let settle: () async -> Bool
        let draftChanged: () async -> Void
    }

    /// As for a single ask: about a minute without any connection.
    private static let unansweredPolls = 20

    @Published private var looks: [String: VisualLook] = [:]
    @Published private var steps: [String: Step] = [:]
    @Published private var problems: [String: String] = [:]
    @Published private var unchecked: Set<String> = []

    private var edit: Edit?
    private var shown: Set<String> = []
    private var tasks: [String: Task<Void, Never>] = [:]
    private var polls: [String: Task<Void, Never>] = [:]
    private var watchers = 0
    private var isClosed = false
    private let pollDelay: Duration

    init(pollDelay: Duration = .seconds(4)) { self.pollDelay = pollDelay }

    deinit { (Array(tasks.values) + Array(polls.values)).forEach { $0.cancel() } }

    /// The closures are those of `VisualAskCoordinator.configure`.
    func configure(client: any VisualLookClient, itemID: String, consent: @escaping () async -> GeneratedMediaConsentAnswer,
                   settle: @escaping () async -> Bool = { true }, draftChanged: @escaping () async -> Void) {
        if edit?.itemID != itemID {
            (Array(tasks.values) + Array(polls.values)).forEach { $0.cancel() }
            (tasks, polls, looks, steps, problems, unchecked) = ([:], [:], [:], [:], [:], [])
        }
        edit = Edit(client: client, itemID: itemID, consent: consent, settle: settle, draftChanged: draftChanged)
        // Cards drawn before the video was known.
        for id in shown { show(id) }
    }

    func look(_ id: String) -> VisualLook? { looks[id] }
    func step(_ id: String) -> Step? { steps[id] }
    func problem(_ id: String) -> String? { problems[id] }
    func isUnchecked(_ id: String) -> Bool { unchecked.contains(id) }
    var hasLooks: Bool { !looks.isEmpty }

    func waitForIdle() async {
        while let task = tasks.values.first ?? polls.values.first { await task.value }
    }

    /// Keeps the checks going until the chat that awaits this goes away.
    func watch() async {
        watchers += 1
        isClosed = false
        for id in looks.keys { read(id) }
        while !Task.isCancelled { try? await Task.sleep(for: .seconds(3600)) }
        watchers -= 1
        guard watchers == 0 else { return }
        isClosed = true
        polls.values.forEach { $0.cancel() }
        polls = [:]
    }

    /// The chat drew this card.
    func show(_ id: String) {
        shown.insert(id)
        guard edit != nil, looks[id] == nil, problems[id] == nil else { return }
        read(id)
    }

    /// Reads the look again. Buys nothing.
    func read(_ id: String) {
        run(id, .reading) { try await $0.client.visualLook(itemID: $0.itemID, lookID: id) }
    }

    /// Makes every shot that has no clip yet.
    func make(_ id: String) {
        guard let look = looks[id], look.canBeMade, let estimate = look.estimateUSD else { return }
        run(id, .making) { edit in
            switch await edit.consent() {
            case .granted: break
            case .declined: return nil
            case .outOfDate: throw CutawayProblem.updateRequired
            case .unavailable: throw CutawayProblem.unreachable
            }
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            try Task.checkCancellation()
            return try await edit.client.makeVisualLook(itemID: edit.itemID, lookID: id, estimateUSD: estimate)
        }
    }

    func place(_ id: String) {
        run(id, .placing) { edit in
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            return try await edit.client.placeVisualLook(itemID: edit.itemID, lookID: id)
        }
    }

    /// All of her originals, in one step.
    func remove(_ id: String) {
        run(id, .removing) { edit in
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            return try await edit.client.removeVisualLook(itemID: edit.itemID, lookID: id)
        }
    }

    // MARK: Requests

    private func run(_ id: String, _ step: Step, _ work: @escaping @MainActor (Edit) async throws -> VisualLook?) {
        guard let edit, tasks[id] == nil else { return }
        polls.removeValue(forKey: id)?.cancel()
        steps[id] = step
        problems[id] = nil
        unchecked.remove(id)
        tasks[id] = Task { [weak self] in
            do {
                if let next = try await work(edit) { await self?.take(next, edit) }
            } catch {
                guard let self, !Task.isCancelled else { return }
                let problem = CutawayProblem(error)
                // What the server holds now: another price, fewer shots, or an order whose answer was lost.
                let now = step == .reading ? nil : try? await edit.client.visualLook(itemID: edit.itemID, lookID: id)
                guard !Task.isCancelled else { return }
                if let now { await self.take(now, edit) }
                guard !Task.isCancelled else { return }
                let arrived = problem == .unreachable && step == .making && now?.canBeMade == false
                self.problems[id] = arrived ? nil : problem.message
            }
            guard let self, !Task.isCancelled else { return }
            self.tasks[id] = nil
            self.steps[id] = nil
            self.poll(id)
        }
    }

    private func take(_ next: VisualLook, _ edit: Edit) async {
        guard !Task.isCancelled else { return }
        let before = looks[next.id]
        if before != next { looks[next.id] = next }
        // Clips go in one by one while the others are made, and a first read may be the one that placed them.
        if (before?.placed ?? 0) != next.placed { await edit.draftChanged() }
    }

    private func poll(_ id: String) {
        guard let edit, !isClosed, polls[id] == nil, looks[id]?.state == .making else { return }
        polls[id] = Task { [weak self, pollDelay] in
            var silent = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: pollDelay)
                guard !Task.isCancelled else { return }
                do {
                    let next = try await edit.client.visualLook(itemID: edit.itemID, lookID: id)
                    guard let self, !Task.isCancelled else { return }
                    silent = 0
                    self.problems[id] = nil
                    await self.take(next, edit)
                    if next.state != .making { break }
                } catch {
                    guard let self, !Task.isCancelled else { return }
                    silent += 1
                    let problem = CutawayProblem(error)
                    guard problem == .unreachable, silent < Self.unansweredPolls else {
                        self.problems[id] = problem.message
                        self.unchecked.insert(id)
                        break
                    }
                }
            }
            guard !Task.isCancelled else { return }
            self?.polls[id] = nil
        }
    }
}
