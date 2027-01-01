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

/// An opening that Kria wrote after looking at the video, or the creator's own. The estimate goes back with the order and is not shown.
struct IllustratedIntroIdea: Decodable, Equatable, Sendable, Identifiable {
    /// The moment of the creator's footage it starts on, and how close.
    struct Shot: Decodable, Equatable, Sendable {
        var mediaID: String
        var sourceS: Double
        var zoom = 1.0
        var centerX = 0.5
        var centerY = 0.5

        enum CodingKeys: String, CodingKey { case mediaID = "media_id", sourceS = "source_s", zoom, centerX = "center_x", centerY = "center_y" }
    }

    let id: String
    let name: String
    let line: String
    /// The words over it. They are never in the picture, so they can be changed for free.
    let title: String
    let subtitle: String
    let start: Shot
    let seconds: Int
    let estimateUSD: String

    enum CodingKeys: String, CodingKey { case id, name, line, title, subtitle, start, seconds, estimateUSD = "estimate_usd" }

    /// The server's estimate is no number: then nothing could be ordered with it.
    var canMake: Bool { Double(estimateUSD).map { $0.isFinite && $0 >= 0 } ?? false }
}

struct IllustratedIntroIdeas: Decodable, Equatable, Sendable {
    let message: String
    let ideas: [IllustratedIntroIdea]
}

/// The clip an idea ordered, and what the server chose for placing it.
struct IllustratedIntroMade: Decodable, Equatable, Sendable {
    let order: IllustratedIntroOrder
    let state: IllustratedIntroTake.State

    enum CodingKeys: String, CodingKey { case takeID = "take_id", state, placement, locale, words }

    init(order: IllustratedIntroOrder, state: IllustratedIntroTake.State) { self.order = order; self.state = state }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        state = try values.decode(IllustratedIntroTake.State.self, forKey: .state)
        order = .init(takeID: try values.decode(String.self, forKey: .takeID), placement: try values.decode(IllustratedIntro.Placement.self, forKey: .placement),
                      locale: try values.decode(String.self, forKey: .locale), words: try values.decode([String: IllustratedIntroWords].self, forKey: .words))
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

    enum CodingKeys: String, CodingKey { case title, subtitle }

    /// Without a title the language is not sent. An empty subtitle is left out, because the server takes none that is blank.
    var body: JSONValue? {
        let title = title.trimmingCharacters(in: .whitespacesAndNewlines), subtitle = subtitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return nil }
        return .object(["title": .string(title)].merging(subtitle.isEmpty ? [:] : ["subtitle": .string(subtitle)]) { $1 })
    }
}

extension IllustratedIntroWords {
    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        self.init(title: try values.decode(String.self, forKey: .title), subtitle: try values.decodeIfPresent(String.self, forKey: .subtitle) ?? "")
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
    /// Buys no clip. It may take most of a minute, because the video is looked at.
    func introIdeas(itemID: String, wish: String, another: Bool) async throws -> IllustratedIntroIdeas
    /// Orders the clip of `idea`. `tap` names the tap, so sending it again finds what it ordered.
    func makeIntro(itemID: String, _ idea: IllustratedIntroIdea, tap: UUID) async throws -> IllustratedIntroMade
    func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake
    func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer
    func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer
    func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer
}

extension KriaAPIClient {
    func intro(itemID: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func introIdeas(itemID: String, wish: String, another: Bool) async throws -> IllustratedIntroIdeas { throw APIError.unsupported }
    func makeIntro(itemID: String, _ idea: IllustratedIntroIdea, tap: UUID) async throws -> IllustratedIntroMade { throw APIError.unsupported }
    func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake { throw APIError.unsupported }
    func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
    func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer { throw APIError.unsupported }
}

extension KriaAPI {
    func intro(itemID: String) async throws -> IllustratedIntroAnswer { try await sendIntro(itemID, "", "GET") }

    func introIdeas(itemID: String, wish: String, another: Bool) async throws -> IllustratedIntroIdeas {
        try await sendIntro(itemID, "/ideas", "POST", ["wish": .string(wish), "another": .bool(another)], timeout: 120)
    }

    func makeIntro(itemID: String, _ idea: IllustratedIntroIdea, tap: UUID) async throws -> IllustratedIntroMade {
        try await sendIntro(itemID, "/ideas/\(idea.id)/make", "POST",
                            ["tap": .string(tap.uuidString.lowercased()), "estimate_usd": .string(idea.estimateUSD)])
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

    private func sendIntro<Answer: Decodable>(_ itemID: String, _ path: String, _ method: String, _ body: [String: JSONValue]? = nil,
                                              timeout: TimeInterval? = nil) async throws -> Answer {
        try await request(path: "plan-items/\(itemID)/illustrated-intro" + path, method: method,
                          bodyData: body.map { try JSONEncoder().encode($0) }, decode: Answer.self, timeoutInterval: timeout)
    }
}

/// Drives the intro of one edit. Every idea carries its price, only `make` can pay, and a finished clip waits until the creator
/// adds it.
@MainActor @Observable final class IllustratedIntroCoordinator {
    enum Step: Equatable { case thinking, ordering(String), placing, switching(String), removing }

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
    private(set) var ideas: IllustratedIntroIdeas?
    private(set) var order: IllustratedIntroOrder?
    private(set) var orderState: IllustratedIntroTake.State?
    /// The opening picked in the panel, which the editor shows over its own picture.
    var shown: IllustratedIntroIdea?

    /// Taps on an idea that got no answer. The next tap on it is the same one.
    @ObservationIgnored private var taps: [String: UUID] = [:]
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
        (edit, answer, step, problem, ideas, taps, order, orderState, shown, poll) = (nil, nil, nil, nil, nil, [:], nil, nil, nil, nil)
        generation += 1
    }

    /// An edit without intros (another format, the switch off) answers with a refusal, and nothing is shown for it.
    func load() async {
        guard let edit, step == nil else { return }
        let started = generation
        guard let read = try? await edit.client.intro(itemID: edit.itemID), started == generation, step == nil else { return }
        answer = read
        // The first clip may have changed since. The server keeps what it saw, so asking again is quick and free.
        ideas = nil
        guard order == nil, let kept = store.data(forKey: key(edit)).flatMap({ try? JSONDecoder().decode(IllustratedIntroOrder.self, from: $0) }) else { return }
        if read.intro?.takeID == kept.takeID { return keep(nil) }
        order = kept
        watch()
    }

    /// Whether the open screen should ask for ideas by itself. After a failure the creator asks again.
    var wantsIdeas: Bool { answer?.canMake == true && order == nil && ideas == nil && step == nil && problem == nil }

    /// Kria looks at the video and writes openings. It buys no clip. With `wish` the first one is the creator's own.
    /// Not sent again by itself: every look is paid for.
    func think(wish: String = "", another: Bool = false) async -> Bool {
        var answered = false
        await run(.thinking) { edit, isCurrent in
            guard await edit.settle() else { throw CutawayProblem.failed }
            let found = try await edit.client.introIdeas(itemID: edit.itemID, wish: wish, another: another)
            guard isCurrent() else { return }
            ideas = found
            answered = true
        }
        return answered
    }

    /// Orders the clip of `idea`, for no more than the server's own estimate. A clip the creator already has for it is used.
    func make(_ idea: IllustratedIntroIdea) async {
        await run(.ordering(idea.id)) { edit, isCurrent in
            switch await edit.consent() {
            case .granted: break
            case .declined: return
            case .outOfDate: throw CutawayProblem.updateRequired
            case .unavailable: throw CutawayProblem.unreachable
            }
            guard isCurrent() else { return }
            // The order is for the first clip as it is now.
            guard await edit.settle() else { throw CutawayProblem.failed }
            guard isCurrent() else { return }
            let tap = taps[idea.id] ?? UUID()
            taps[idea.id] = tap
            let made: IllustratedIntroMade
            do { made = try await edit.client.makeIntro(itemID: edit.itemID, idea, tap: tap) } catch {
                // Without an answer the same tap may be sent again: it returns the same clip.
                if CutawayProblem(error) != .unreachable, isCurrent() { taps[idea.id] = nil; ideas = nil }
                throw error
            }
            guard isCurrent() else { return }
            taps[idea.id] = nil
            keep(made.order)
            orderState = made.state
            if made.state == .making { watch() }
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
