import Foundation

/// A picture change the creator asked for in the chat of a Montage, over one clip: her own footage changed, or a new
/// clip. The routes and the failure list (P1 to P10) are docs/pipelines/visual-asks.md.
struct VisualAsk: Decodable, Equatable, Sendable, Identifiable {
    enum State: String, Decodable, Sendable {
        case offered, making, ready, placed, removed, failed
        /// A state from a newer server: its sentence is shown and nothing is sold.
        case unrecognized

        init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unrecognized
        }
    }

    let id: String
    let kind: String
    let request: String
    let state: State
    /// nil once the clip it is about is gone.
    let start: Double?
    let length: Double?
    /// As the server wrote it, so the tap sends back the very price on the button.
    let estimateUSD: String?
    let code: String?
    let message: String?

    enum CodingKeys: String, CodingKey {
        case id = "ask_id", kind, request, state, start = "start_s", length = "covers_s", estimateUSD = "estimate_usd", code, message
    }

    var changesHerClip: Bool { kind == "change_clip" }
    var canBeMade: Bool { (state == .offered || state == .failed) && price != nil }
    /// nil: no price, or one that is not a number. Then nothing is offered for sale.
    var price: String? { estimateUSD.flatMap(Double.init).flatMap { $0.isFinite && $0 > 0 ? SceneCardText.price($0) : nil } }
    /// Being made, or finished while a chat turn holds the video.
    var isOnItsWay: Bool { state == .making || (state == .ready && code == "busy") }
    /// Its row in the video (`services/visual_asks.py`).
    var cardID: String { "visual-\(id)" }
}

/// The chat's card for one ask (`visual_offer`).
struct VisualOffer: Equatable, Sendable, Identifiable {
    static let eventType = "visual_offer"

    let askID: String
    let sequence: Int
    var id: String { "visual-ask-\(askID)" }

    static func offers(in events: [ThreadEvent], itemID: String?) -> [Self] {
        guard let itemID else { return [] }
        var seen: Set<String> = []
        return events.filter { $0.eventType == eventType }.sorted { $0.sequence < $1.sequence }.compactMap { event in
            guard let payload = event.payload, payload["v"]?.numberValue == 1,
                  let item = payload["item_id"]?.stringValue, item.caseInsensitiveCompare(itemID) == .orderedSame,
                  let askID = payload["ask_id"]?.stringValue, !askID.isEmpty, seen.insert(askID).inserted else { return nil }
            return Self(askID: askID, sequence: event.sequence)
        }
    }
}

protocol VisualAskClient: Sendable {
    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk
    /// Buys the clip for `estimateUSD`. The server makes one clip however often it is sent, until that one fails.
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String) async throws -> VisualAsk
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk
}

extension KriaAPIClient {
    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String) async throws -> VisualAsk { throw APIError.unsupported }
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
}

extension KriaAPI {
    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID, "GET") }
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String) async throws -> VisualAsk {
        try await sendVisualAsk(itemID, askID + "/make", "POST", ["estimate_usd": .string(estimateUSD)])
    }
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID + "/place", "POST", [:]) }
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID, "DELETE") }

    private func sendVisualAsk(_ itemID: String, _ path: String, _ method: String, _ body: [String: JSONValue]? = nil) async throws -> VisualAsk {
        try await request(path: "plan-items/\(itemID)/visual-asks/\(path)", method: method, bodyData: try body.map { try JSONEncoder().encode($0) },
                          decode: VisualAsk.self)
    }
}

/// Reads, buys and moves the asks of one video. Only `make` can pay, and only from her tap.
@MainActor final class VisualAskCoordinator: ObservableObject {
    enum Step: Equatable { case reading, making, placing, removing }

    private struct Edit {
        let client: any VisualAskClient
        let itemID: String
        let consent: () async -> GeneratedMediaConsentAnswer
        /// The server changed the video: the open editor reads it.
        let draftChanged: () async -> Void
    }

    /// About a minute without any connection. Then the card says so, and she checks again.
    private static let unansweredPolls = 20

    @Published private var asks: [String: VisualAsk] = [:]
    @Published private var steps: [String: Step] = [:]
    @Published private var problems: [String: String] = [:]
    /// Still on their way when their checks stopped.
    @Published private var unchecked: Set<String> = []

    private var edit: Edit?
    private var shown: Set<String> = []
    private var tasks: [String: Task<Void, Never>] = [:]
    private var polls: [String: Task<Void, Never>] = [:]
    /// A new video starts the next `watch` before the last one has ended.
    private var watchers = 0
    private var isClosed = false
    private let pollDelay: Duration

    init(pollDelay: Duration = .seconds(3)) { self.pollDelay = pollDelay }

    deinit { (Array(tasks.values) + Array(polls.values)).forEach { $0.cancel() } }

    func configure(client: any VisualAskClient, itemID: String, consent: @escaping () async -> GeneratedMediaConsentAnswer,
                   draftChanged: @escaping () async -> Void) {
        if edit?.itemID != itemID {
            (Array(tasks.values) + Array(polls.values)).forEach { $0.cancel() }
            (tasks, polls, asks, steps, problems, unchecked) = ([:], [:], [:], [:], [:], [])
        }
        edit = Edit(client: client, itemID: itemID, consent: consent, draftChanged: draftChanged)
        // Cards drawn before the video was known.
        for id in shown { show(id) }
    }

    func ask(_ id: String) -> VisualAsk? { asks[id] }
    func step(_ id: String) -> Step? { steps[id] }
    func problem(_ id: String) -> String? { problems[id] }
    func isUnchecked(_ id: String) -> Bool { unchecked.contains(id) }

    func waitForIdle() async {
        while let task = tasks.values.first ?? polls.values.first { await task.value }
    }

    /// Keeps the checks going until the chat that awaits this goes away. What was read is read again: a new video or a
    /// Save may have moved the clips.
    func watch() async {
        watchers += 1
        isClosed = false
        for id in asks.keys { read(id) }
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
        guard edit != nil, asks[id] == nil, problems[id] == nil else { return }
        read(id)
    }

    /// Reads the ask again. Buys nothing.
    func read(_ id: String) {
        run(id, .reading) { [weak self] edit in
            let next = try await edit.client.visualAsk(itemID: edit.itemID, askID: id)
            await self?.take(next, edit)
        }
    }

    /// Buys the clip for the price on her button.
    func make(_ id: String) {
        guard let ask = asks[id], ask.canBeMade, let estimate = ask.estimateUSD else { return }
        run(id, .making) { [weak self] edit in
            switch await edit.consent() {
            case .granted: break
            case .declined: return
            case .outOfDate: throw CutawayProblem.updateRequired
            case .unavailable: throw CutawayProblem.unreachable
            }
            try Task.checkCancellation()
            let next = try await edit.client.makeVisualAsk(itemID: edit.itemID, askID: id, estimateUSD: estimate)
            await self?.take(next, edit)
        }
    }

    func place(_ id: String) { move(id, .placing) { try await $0.client.placeVisualAsk(itemID: $0.itemID, askID: id) } }
    func remove(_ id: String) { move(id, .removing) { try await $0.client.removeVisualAsk(itemID: $0.itemID, askID: id) } }

    // MARK: Requests

    private func move(_ id: String, _ step: Step, _ send: @escaping @MainActor (Edit) async throws -> VisualAsk) {
        run(id, step) { [weak self] edit in
            let next = try await send(edit)
            await self?.take(next, edit)
        }
    }

    private func run(_ id: String, _ step: Step, _ work: @escaping @MainActor (Edit) async throws -> Void) {
        guard let edit, tasks[id] == nil else { return }
        polls.removeValue(forKey: id)?.cancel()
        steps[id] = step
        problems[id] = nil
        unchecked.remove(id)
        tasks[id] = Task { [weak self] in
            do { try await work(edit) } catch {
                guard let self, !Task.isCancelled else { return }
                let problem = CutawayProblem(error)
                // What the server holds now: another price, a clip that is gone, or an order whose answer was lost.
                if step != .reading, let now = try? await edit.client.visualAsk(itemID: edit.itemID, askID: id) {
                    guard !Task.isCancelled else { return }
                    await self.take(now, edit)
                    guard !Task.isCancelled else { return }
                    // The order did arrive.
                    self.problems[id] = problem == .unreachable && step == .making && !now.canBeMade ? nil : problem.message
                } else {
                    guard !Task.isCancelled else { return }
                    self.problems[id] = problem.message
                }
            }
            guard let self, !Task.isCancelled else { return }
            self.tasks[id] = nil
            self.steps[id] = nil
            self.poll(id)
        }
    }

    private func take(_ next: VisualAsk, _ edit: Edit) async {
        guard !Task.isCancelled else { return }
        let before = asks[next.id]
        asks[next.id] = next
        // A first read may be the one that placed it.
        if (before?.state == .placed) != (next.state == .placed) { await edit.draftChanged() }
    }

    private func poll(_ id: String) {
        guard let edit, !isClosed, polls[id] == nil, asks[id]?.isOnItsWay == true else { return }
        polls[id] = Task { [weak self, pollDelay] in
            var silent = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: pollDelay)
                guard !Task.isCancelled else { return }
                do {
                    let next = try await edit.client.visualAsk(itemID: edit.itemID, askID: id)
                    guard let self, !Task.isCancelled else { return }
                    silent = 0
                    self.problems[id] = nil
                    await self.take(next, edit)
                    if !next.isOnItsWay { break }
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
