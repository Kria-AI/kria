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
    /// The clip it is about, and that clip's number in the video now.
    var slotID: String? = nil
    /// Every name of it: in a Talking video the shot can be several pieces with pauses cut out between them.
    var slotIDs: [String]? = nil
    var shot: Int? = nil
    /// What will be seen, for an idea of Kria's.
    var line: String? = nil
    /// Links that work for an hour: the shot as the video shows it, the change drawn on it, the finished clip and its first picture.
    var stillURL: String? = nil
    var previewURL: String? = nil
    var clipURL: String? = nil
    var posterURL: String? = nil
    /// Where in the finished clip the change starts.
    var trim: Double? = nil

    enum CodingKeys: String, CodingKey {
        case id = "ask_id", kind, request, state, start = "start_s", length = "covers_s", estimateUSD = "estimate_usd", code, message
        case slotID = "slot_id", slotIDs = "slot_ids", shot, line, stillURL = "still_url", previewURL = "preview_url", clipURL = "clip_url", posterURL = "poster_url", trim = "trim_s"
    }

    func isAbout(_ slot: String) -> Bool { slotID == slot || slotIDs?.contains(slot) == true }
    var changesHerClip: Bool { kind == "change_clip" }
    /// An animation, words or a sticker on top of her clips. Kria makes it by itself, so it has no price and no first tap.
    /// docs/pipelines/visual-graphics.md.
    var isGraphic: Bool { kind == "add_graphic" }
    var canBeMade: Bool { isGraphic ? state == .failed : (state == .offered || state == .failed) && price != nil }
    /// nil: no price, or one that is not a number. Then nothing is offered for sale.
    var price: String? { estimateUSD.flatMap(Double.init).flatMap { $0.isFinite && $0 > 0 ? SceneCardText.price($0) : nil } }
    /// Being made, or finished while a chat turn holds the video.
    var isOnItsWay: Bool { state == .making || (state == .ready && code == "busy") }
    /// Kria looked at the finished clip twice and it still is not what she asked for.
    var cameOutBadly: Bool { state == .ready && code == "ask_not_good" }
    /// A clip she can put in the video, or one that is on its way.
    var isVersion: Bool { state == .making || state == .ready || state == .placed || state == .removed }
    /// Its row in the video (`services/visual_asks.py`).
    var cardID: String { isGraphic ? "graphic-\(id)" : "visual-\(id)" }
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
    /// `withPreview`: the clip follows the picture she saw.
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String, withPreview: Bool) async throws -> VisualAsk
    /// Also over a newer version: she tapped this one.
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk
    /// Every change asked for in this video, oldest first. Changes nothing.
    func visualAsks(itemID: String) async throws -> [VisualAsk]
}

extension KriaAPIClient {
    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String, withPreview: Bool) async throws -> VisualAsk { throw APIError.unsupported }
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { throw APIError.unsupported }
    func visualAsks(itemID: String) async throws -> [VisualAsk] { throw APIError.unsupported }
}

extension KriaAPI {
    func visualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID, "GET") }
    func makeVisualAsk(itemID: String, askID: String, estimateUSD: String, withPreview: Bool) async throws -> VisualAsk {
        var body: [String: JSONValue] = ["estimate_usd": .string(estimateUSD)]
        // A server without previews refuses the key.
        if withPreview { body["with_preview"] = .bool(true) }
        return try await sendVisualAsk(itemID, askID + "/make", "POST", body)
    }
    func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID + "/place", "POST", ["replace": .bool(true)]) }
    func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try await sendVisualAsk(itemID, askID, "DELETE") }
    func visualAsks(itemID: String) async throws -> [VisualAsk] {
        struct Listed: Decodable { let asks: [VisualAsk] }
        return try await request(path: "plan-items/\(itemID)/visual-asks", method: "GET", bodyData: nil, decode: Listed.self).asks
    }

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
        /// Saves what the open editor holds, because the server works on its own copy. False: it could not be.
        let settle: () async -> Bool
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
    /// Oldest first.
    @Published private var order: [String] = []

    /// The pictures shown before a clip is made. The ideas use them too.
    let previews = VisualPreviews()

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
                   settle: @escaping () async -> Bool = { true }, draftChanged: @escaping () async -> Void) {
        if edit?.itemID != itemID {
            (Array(tasks.values) + Array(polls.values)).forEach { $0.cancel() }
            (tasks, polls, asks, steps, problems, unchecked, order) = ([:], [:], [:], [:], [:], [], [])
        }
        edit = Edit(client: client, itemID: itemID, consent: consent, settle: settle, draftChanged: draftChanged)
        // Cards drawn before the video was known.
        for id in shown { show(id) }
    }

    func ask(_ id: String) -> VisualAsk? { asks[id] }
    func step(_ id: String) -> Step? { steps[id] }
    func problem(_ id: String) -> String? { problems[id] }
    func isUnchecked(_ id: String) -> Bool { unchecked.contains(id) }
    var hasAsks: Bool { !asks.isEmpty }
    /// The changes of one clip that were made or are being made, oldest first.
    func versions(of slotID: String) -> [VisualAsk] { order.compactMap { asks[$0] }.filter { $0.isAbout(slotID) && $0.isVersion && !$0.isGraphic } }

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

    /// Reads every version of this video. One that is on its way, or finished and not in the video yet, is read by itself.
    func load() async {
        guard let edit, let listed = try? await edit.client.visualAsks(itemID: edit.itemID), !Task.isCancelled, self.edit?.itemID == edit.itemID else { return }
        order = listed.map(\.id)
        for ask in listed where tasks[ask.id] == nil {
            if asks[ask.id] != ask { asks[ask.id] = ask }
            if ask.isOnItsWay || (ask.state == .ready && ask.code == nil) { read(ask.id) }
        }
    }

    /// An idea became this ask.
    func adopt(_ ask: VisualAsk) {
        asks[ask.id] = ask
        if !order.contains(ask.id) { order.append(ask.id) }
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

    /// Buys the clip for the price on her button. A graphic has none: it is only tried again.
    func make(_ id: String) {
        guard let ask = asks[id], ask.canBeMade, let estimate = ask.isGraphic ? "0" : ask.estimateUSD else { return }
        // What was on the screen when she tapped, not what arrives later.
        let withPreview = previews.isSeen(id)
        run(id, .making) { [weak self] edit in
            // None of her footage is sent for a graphic.
            let consent: GeneratedMediaConsentAnswer
            if ask.isGraphic { consent = .granted } else { consent = await edit.consent() }
            switch consent {
            case .granted: break
            case .declined: return
            case .outOfDate: throw CutawayProblem.updateRequired
            case .unavailable: throw CutawayProblem.unreachable
            }
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            try Task.checkCancellation()
            let next = try await edit.client.makeVisualAsk(itemID: edit.itemID, askID: id, estimateUSD: estimate, withPreview: withPreview)
            await self?.take(next, edit)
        }
    }

    func place(_ id: String) { move(id, .placing) { try await $0.client.placeVisualAsk(itemID: $0.itemID, askID: id) } }
    func remove(_ id: String) { move(id, .removing) { try await $0.client.removeVisualAsk(itemID: $0.itemID, askID: id) } }

    // MARK: Requests

    private func move(_ id: String, _ step: Step, _ send: @escaping @MainActor (Edit) async throws -> VisualAsk) {
        run(id, step) { [weak self] edit in
            guard await edit.settle() else { throw CutawayProblem.unreachable }
            let next = try await send(edit)
            await self?.take(next, edit)
            // Another version of the same clip may have gone.
            await self?.load()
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
        adopt(next)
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
