import Foundation

/// The illustrated opening of a Montage (KRI-1828). The routes and their answers are docs/pipelines/illustrated-intro.md,
/// "Wire contract"; its parts are changed through `SavedMoment`.
struct IllustratedIntro: Decodable, Equatable, Sendable {
    /// Neither is a default: the creator names one.
    enum Placement: String, Codable, CaseIterable, Sendable { case insert, cover }

    let groupID: String
    let placement: Placement
    let takeID: String?
    let locale: String?
    let locales: [String]
    /// False: the first clip or the placement changed, so the clip no longer ends on the picture that follows it.
    let endsOnOpening: Bool

    enum CodingKeys: String, CodingKey {
        case groupID = "group_id", placement, takeID = "take_id", locale, locales, endsOnOpening = "ends_on_opening"
    }
}

struct IllustratedIntroAnswer: Decodable, Equatable, Sendable {
    let intro: IllustratedIntro?
    let canMake: Bool

    enum CodingKeys: String, CodingKey { case intro, canMake = "can_make" }
}

/// What the paid clip is made from: one picture of her footage, and what it turns into. The words are never part of it.
struct IllustratedIntroRequest: Codable, Equatable, Sendable {
    struct Shot: Codable, Equatable, Sendable {
        var mediaID: String
        var sourceS: Double
        var zoom = 1.0
        var centerX = 0.5
        var centerY = 0.5

        enum CodingKeys: String, CodingKey { case mediaID = "media_id", sourceS = "source_s", zoom, centerX = "center_x", centerY = "center_y" }
    }

    struct Look: Codable, Equatable, Sendable {
        var sourceObject = ""
        var texture = ""
        var medium = ""
        var destination = ""

        enum CodingKeys: String, CodingKey { case sourceObject = "source_object", texture, medium, destination }

        var isComplete: Bool { [sourceObject, texture, medium, destination].allSatisfy { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty } }
    }

    var placement: IllustratedIntro.Placement
    var start: Shot
    var look: Look
}

struct IllustratedIntroQuote: Decodable, Equatable, Sendable {
    let version: Int
    let attempt: Int
    let seconds: Int
    let estimateUSD: Double
    let approvedDigest: String
    /// A finished clip of exactly this request. Using it costs nothing.
    let takeID: String?

    enum CodingKeys: String, CodingKey {
        case version, attempt, seconds, estimateUSD = "estimate_usd", approvedDigest = "approved_digest", takeID = "take_id"
    }
}

struct IllustratedIntroTake: Decodable, Equatable, Sendable {
    enum State: String, Decodable, Sendable { case making, ready, failed }
    let id: String
    let state: State

    enum CodingKeys: String, CodingKey { case id = "take_id", state }
}

struct IllustratedIntroWords: Codable, Equatable, Sendable {
    var title = ""
    var subtitle = ""

    /// Without a title the language is not sent. An empty subtitle is left out, because the server takes none that is blank.
    var body: JSONValue? {
        let title = title.trimmingCharacters(in: .whitespacesAndNewlines), subtitle = subtitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return nil }
        return .object(["title": .string(title)].merging(subtitle.isEmpty ? [:] : ["subtitle": .string(subtitle)]) { $1 })
    }
}

/// A clip that was ordered and is not in the video yet, with what she chose for it. Kept on the phone, so closing the
/// editor while it is made loses neither the clip nor her words.
struct IllustratedIntroOrder: Codable, Equatable, Sendable {
    var takeID: String
    var placement: IllustratedIntro.Placement
    var locale: String
    var words: [String: IllustratedIntroWords]
}

protocol IllustratedIntroClient: Sendable {
    func intro(itemID: String) async throws -> IllustratedIntroAnswer
    func quoteIntro(itemID: String, _ request: IllustratedIntroRequest) async throws -> IllustratedIntroQuote
    func orderIntro(itemID: String, _ request: IllustratedIntroRequest, quote: IllustratedIntroQuote) async throws -> IllustratedIntroTake
    func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake
    func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer
    func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer
    func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer
}

extension KriaAPIClient {
    func intro(itemID: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func quoteIntro(itemID: String, _ request: IllustratedIntroRequest) async throws -> IllustratedIntroQuote { throw APIError.unsupported }
    func orderIntro(itemID: String, _ request: IllustratedIntroRequest, quote: IllustratedIntroQuote) async throws -> IllustratedIntroTake { throw APIError.unsupported }
    func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake { throw APIError.unsupported }
    func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
}

extension KriaAPI {
    func intro(itemID: String) async throws -> IllustratedIntroAnswer { try await sendIntro(itemID, "", "GET") }

    func quoteIntro(itemID: String, _ request: IllustratedIntroRequest) async throws -> IllustratedIntroQuote {
        try await sendIntro(itemID, "/quote", "POST", Self.fields(request))
    }

    func orderIntro(itemID: String, _ request: IllustratedIntroRequest, quote: IllustratedIntroQuote) async throws -> IllustratedIntroTake {
        let approved: [String: JSONValue] = ["version": .number(Double(quote.version)), "attempt": .number(Double(quote.attempt)),
                                             "approved_digest": .string(quote.approvedDigest)]
        return try await sendIntro(itemID, "/takes", "POST", Self.fields(request).merging(approved) { $1 })
    }

    func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake { try await sendIntro(itemID, "/takes/\(takeID)", "GET") }

    func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer {
        try await sendIntro(itemID, "", "POST", ["take_id": .string(order.takeID), "placement": .string(order.placement.rawValue),
                                                 "locale": .string(order.locale), "words": .object(order.words.compactMapValues(\.body))])
    }

    func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer {
        try await sendIntro(itemID, "/locale", "POST", ["locale": .string(locale)])
    }

    func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer { try await sendIntro(itemID, "", "DELETE") }

    private static func fields(_ request: IllustratedIntroRequest) throws -> [String: JSONValue] {
        try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(request))
    }

    private func sendIntro<Answer: Decodable>(_ itemID: String, _ path: String, _ method: String, _ body: [String: JSONValue]? = nil) async throws -> Answer {
        try await request(path: "plan-items/\(itemID)/illustrated-intro" + path, method: method,
                          bodyData: body.map { try JSONEncoder().encode($0) }, decode: Answer.self)
    }
}

/// Drives the intro of one edit. The price comes first, only `order` can pay, and a finished clip waits until she adds it.
@MainActor @Observable final class IllustratedIntroCoordinator {
    enum Step: Equatable { case quoting, ordering, placing, switching(String), removing }

    struct Edit {
        let client: any IllustratedIntroClient
        let itemID: String
        let consent: () async -> GeneratedMediaConsentAnswer
        /// Puts what the phone changed and has not stored into the draft. False: it could not.
        let settle: () async -> Bool
        /// The server wrote the draft: the open editor reads it.
        let draftChanged: () async -> Void
    }

    private(set) var answer: IllustratedIntroAnswer?
    private(set) var step: Step?
    private(set) var problem: String?
    /// The price of `quoted`. Any change to the request takes it away again.
    private(set) var quote: IllustratedIntroQuote?
    private(set) var quoted: IllustratedIntroRequest?
    private(set) var order: IllustratedIntroOrder?
    private(set) var orderState: IllustratedIntroTake.State?

    @ObservationIgnored private var edit: Edit?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var poll: Task<Void, Never>?
    @ObservationIgnored private let store: UserDefaults
    @ObservationIgnored private let pollDelay: Duration

    init(store: UserDefaults = .standard, pollDelay: Duration = .seconds(3)) { self.store = store; self.pollDelay = pollDelay }

    deinit { poll?.cancel() }

    var intro: IllustratedIntro? { answer?.intro }
    /// Shown at all: one is there, one is being made, or this build and server can make one.
    var isOffered: Bool { answer.map { $0.canMake || $0.intro != nil || order != nil } ?? false }

    func configure(_ next: Edit) {
        if edit?.itemID != next.itemID { clear() }
        edit = next
    }

    func clear() {
        poll?.cancel()
        (edit, answer, step, problem, quote, quoted, order, orderState, poll) = (nil, nil, nil, nil, nil, nil, nil, nil, nil)
        generation += 1
    }

    /// An edit without intros (another format, the switch off) answers with a refusal, and nothing is shown for it.
    func load() async {
        guard let edit, step == nil else { return }
        let started = generation
        guard let read = try? await edit.client.intro(itemID: edit.itemID), started == generation, step == nil else { return }
        answer = read
        guard order == nil, let kept = store.data(forKey: key(edit)).flatMap({ try? JSONDecoder().decode(IllustratedIntroOrder.self, from: $0) }) else { return }
        if read.intro?.takeID == kept.takeID { return keep(nil) }
        order = kept
        watch()
    }

    func ask(_ request: IllustratedIntroRequest) async {
        await run(.quoting) { edit, isCurrent in
            quote = nil; quoted = nil
            guard await edit.settle() else { throw CutawayProblem.failed }
            let price = try await edit.client.quoteIntro(itemID: edit.itemID, request)
            guard isCurrent() else { return }
            quote = price; quoted = request
        }
    }

    /// The price belongs to one request. A changed one has none.
    func edited(_ request: IllustratedIntroRequest?) { if request != quoted { quote = nil; quoted = nil } }

    /// Approves the price on screen. A clip she already has for this request is used, and nothing is ordered.
    func approve(words: [String: IllustratedIntroWords], locale: String) async {
        guard let quote, let quoted else { return }
        await run(.ordering) { edit, isCurrent in
            let take: IllustratedIntroTake
            if let made = quote.takeID {
                take = .init(id: made, state: .ready)
            } else {
                switch await edit.consent() {
                case .granted: break
                case .declined: return
                case .outOfDate: throw CutawayProblem.updateRequired
                case .unavailable: throw CutawayProblem.unreachable
                }
                guard isCurrent() else { return }
                do { take = try await edit.client.orderIntro(itemID: edit.itemID, quoted, quote: quote) } catch {
                    // Without an answer the same approval may be sent again: it returns the same clip.
                    if CutawayProblem(error) != .unreachable, isCurrent() { self.quote = nil; self.quoted = nil }
                    throw error
                }
            }
            guard isCurrent() else { return }
            keep(.init(takeID: take.id, placement: quoted.placement, locale: locale, words: words))
            orderState = take.state
            self.quote = nil; self.quoted = nil
            if take.state == .making { watch() }
        }
    }

    /// Puts the finished clip and its words in the video. Free, and one Undo of the edit.
    func place() async {
        guard let order, orderState == .ready else { return }
        await change(.placing) { try await $0.client.placeIntro(itemID: $0.itemID, order) }
        if problem == nil, intro?.takeID == order.takeID { keep(nil) }
    }

    /// The same clip on the other side of the choice. Its words stay the ones in the video.
    func move(to placement: IllustratedIntro.Placement) async {
        guard let intro, let take = intro.takeID, intro.placement != placement else { return }
        let moved = IllustratedIntroOrder(takeID: take, placement: placement, locale: intro.locale ?? "en", words: [:])
        await change(.placing) { try await $0.client.placeIntro(itemID: $0.itemID, moved) }
    }

    func show(locale: String) async {
        guard intro?.locale != locale else { return }
        await change(.switching(locale)) { try await $0.client.switchIntro(itemID: $0.itemID, locale: locale) }
    }

    func remove() async { await change(.removing) { try await $0.client.removeIntro(itemID: $0.itemID) } }

    /// A clip that failed, or that she does not want. The clip itself stays in Visuals.
    func dropOrder() { keep(nil) }

    /// Asks again about a clip whose checks stopped.
    func checkAgain() { problem = nil; watch() }

    func waitForIdle() async { await poll?.value }

    // MARK: Requests

    private func change(_ step: Step, _ send: @MainActor (Edit) async throws -> IllustratedIntroAnswer) async {
        await run(step) { edit, isCurrent in
            guard await edit.settle() else { throw CutawayProblem.failed }
            let next = try await send(edit)
            guard isCurrent() else { return }
            answer = next
            await edit.draftChanged()
        }
    }

    private func run(_ next: Step, _ work: @MainActor (Edit, @MainActor () -> Bool) async throws -> Void) async {
        guard let edit, step == nil else { return }
        let started = generation
        step = next
        problem = nil
        do { try await work(edit, { started == generation }) } catch {
            if started == generation { problem = CutawayProblem(error).message }
        }
        if started == generation { step = nil }
    }

    private func watch() {
        guard let edit, let order else { return }
        let started = generation
        poll?.cancel()
        poll = Task { [weak self, pollDelay] in
            var silent = 0
            while !Task.isCancelled {
                do {
                    let take = try await edit.client.introTake(itemID: edit.itemID, takeID: order.takeID)
                    guard let self, started == self.generation, self.order?.takeID == order.takeID, !Task.isCancelled else { return }
                    silent = 0
                    self.orderState = take.state
                    if take.state != .making { return }
                } catch {
                    guard let self, started == self.generation, self.order?.takeID == order.takeID, !Task.isCancelled else { return }
                    silent += 1
                    guard CutawayProblem(error) == .unreachable, silent < 20 else {
                        self.orderState = nil
                        self.problem = CutawayProblem(error).message
                        return
                    }
                }
                try? await Task.sleep(for: pollDelay)
            }
        }
    }

    private func key(_ edit: Edit) -> String { "illustrated-intro.\(edit.itemID)" }

    private func keep(_ next: IllustratedIntroOrder?) {
        order = next
        if next == nil { orderState = nil; poll?.cancel() }
        guard let edit else { return }
        if let data = next.flatMap({ try? JSONEncoder().encode($0) }) { store.set(data, forKey: key(edit)) } else { store.removeObject(forKey: key(edit)) }
    }
}
