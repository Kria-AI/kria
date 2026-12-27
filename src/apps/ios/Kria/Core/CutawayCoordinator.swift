import Foundation

/// Drives one edit's generated clips: the quote, the creator's approval, the poll while one is made, and every move between
/// versions. The server's list is the state; this holds only what is on its way. A clip takes one request at a time, and
/// every request is safe to repeat, so a lost answer sends the same one again.
@MainActor final class CutawayCoordinator: ObservableObject {
    enum Step: Equatable { case quoting, making, choosing(String), undoing, checking, answering(JokeChange), settingCue, asking }

    private struct Edit {
        let client: any CutawayClient
        let itemID: String
        let consent: () async -> GeneratedMediaConsentAnswer
        /// The server changed the draft: the open editor reads it.
        let draftChanged: () async -> Void
    }

    private static let attempts = 3
    /// The "Joke clips" page's form, which is no clip yet: its `step` and `problem` are kept under this.
    static let jokeForm = "joke-form"
    /// The price on the card no longer holds: the edit, or the joke idea it was for, is another one now.
    private static let staleQuote: Set<String> = ["quote_changed", "idea_not_approved", "idea_rejected", "idea_not_found"]
    /// About a minute without any connection. Then the screen says so, and the creator checks again.
    private static let unansweredPolls = 20

    @Published private(set) var isLoaded = false
    /// The list was asked for once, with or without an answer.
    @Published private(set) var isSettled = false
    @Published private var cutaways: [String: Cutaway] = [:]
    @Published private var quotes: [String: CutawayQuote] = [:]
    /// The joke ideas by the clip they become (KRI-1826).
    @Published private var jokes: [String: JokeIdea] = [:]
    /// Those clips in the server's order, oldest first. Nil until the server listed the ideas; an older one never does.
    @Published private var jokeOrder: [String]?
    /// Counts her answers and new ideas, so a list read across one is read again.
    private var jokeChanges = 0
    @Published private var steps: [String: Step] = [:]
    @Published private var problems: [String: String] = [:]
    /// Clips the server still called `pending` when their checks stopped: refused, unreadable, or no connection for too long.
    @Published private var unchecked: Set<String> = []

    /// KRI-1888: the version the editor shows for a clip and where it starts there, a trim not saved yet included. The
    /// editor that owns the session sets it. It is read as a move or a poll is sent, after the edit was settled.
    var shownVersion: @MainActor (Cutaway) -> CutawayLeaving? = { _ in nil }

    private var edit: Edit?
    private var offers: [String: CutawayOffer] = [:]
    private var tasks: [String: Task<Void, Never>] = [:]
    private let retryDelay: Duration
    private var watchers = 0
    /// Every screen that showed the clips went away, so nothing is polled for them.
    private var isClosed = false

    init(retryDelay: Duration = .seconds(3)) { self.retryDelay = retryDelay }

    deinit { tasks.values.forEach { $0.cancel() } }

    func configure(client: any CutawayClient, itemID: String, consent: @escaping () async -> GeneratedMediaConsentAnswer,
                   draftChanged: @escaping () async -> Void) {
        if edit?.itemID != itemID {
            tasks.values.forEach { $0.cancel() }
            (tasks, offers, cutaways, quotes, steps, problems, unchecked, isLoaded, isSettled) = ([:], [:], [:], [:], [:], [:], [], false, false)
            (jokes, jokeOrder) = ([:], nil)
        }
        edit = Edit(client: client, itemID: itemID, consent: consent, draftChanged: draftChanged)
    }

    // MARK: What the screens read

    /// A placed card may still turn out to be a clip.
    var isReading: Bool { edit != nil && !isSettled }
    func cutaway(_ id: String) -> Cutaway? { cutaways[id] }
    func cutaway(card: String) -> Cutaway? { cutaways.values.first { $0.cardID == card } }
    /// KRI-1889: true for a card the list names, false for any other once the list was read (or this edit has no clips),
    /// and nil while it is unread, on its way or failed.
    func isClip(card: String) -> Bool? {
        if cutaway(card: card) != nil { return true }
        return edit == nil || isLoaded ? false : nil
    }
    func isClip(asset: String) -> Bool { cutaways.values.contains { $0.takes.contains { $0.assetID == asset } } }
    func quote(_ id: String) -> CutawayQuote? { quotes[id] }
    func joke(_ id: String) -> JokeIdea? { jokes[id] }
    /// Every idea of the edit, newest first, or nil while the server has not listed them.
    var jokeIdeas: [JokeIdea]? { jokeOrder.map { $0.reversed().compactMap { jokes[$0] } } }
    /// The idea as the card the chat draws.
    func offer(for idea: JokeIdea) -> CutawayOffer {
        CutawayOffer(itemID: edit?.itemID ?? "", offerID: idea.id, cutawayID: idea.cutawayID, quote: idea.quote, saidAt: idea.saidAt,
                     sequence: 0, ideaID: idea.id)
    }
    func step(_ id: String) -> Step? { steps[id] }
    func problem(_ id: String) -> String? { problems[id] }
    /// Nobody asks about this clip any more, so it must not look as if it were being made.
    func isUnchecked(_ id: String) -> Bool { unchecked.contains(id) }

    func waitForIdle() async {
        while let task = tasks.values.first { await task.value }
    }

    // MARK: What the creator does

    /// Keeps the checks going until the screen that awaits this goes away. The chat and the editor over it share one
    /// coordinator, so they end with the last of the two.
    func watch() async {
        watchers += 1
        isClosed = false
        for clip in cutaways.values where clip.pending && !unchecked.contains(clip.id) { poll(clip.id) }
        while !Task.isCancelled { try? await Task.sleep(for: .seconds(3600)) }
        watchers -= 1
        guard watchers == 0 else { return }
        isClosed = true
        for key in tasks.keys where key.hasPrefix("poll/") { tasks.removeValue(forKey: key)?.cancel() }
    }

    /// Reads the list, and goes on with every clip still being made.
    func load() async {
        guard edit != nil else { return }
        run("list") { [weak self] in
            await self?.readList()
            if !Task.isCancelled { self?.isSettled = true }
        }
        await tasks["list"]?.value
    }

    /// The chat drew this offer. Its quote pays nothing and gives the place in the video.
    func offer(_ offer: CutawayOffer) {
        offers[offer.cutawayID] = offer
        guard cutaways[offer.cutawayID] == nil, quotes[offer.cutawayID] == nil, problems[offer.cutawayID] == nil else { return }
        if offer.ideaID != nil, let joke = jokes[offer.cutawayID], joke.status != .approved { return }
        begin(offer.cutawayID, .quoting) { await $0.askQuote(offer) }
    }

    /// "Make clip": approves the quote on the card. Without one, the tap only asks for it.
    func make(_ id: String) {
        guard let quote = quotes[id] else {
            if let offer = offers[id] { begin(id, .quoting) { await $0.askQuote(offer) } }
            return
        }
        begin(id, .making) { clips in
            guard await clips.agreed(id) else { return }
            do {
                let ideaID = clips.offers[id]?.ideaID
                clips.take(try await clips.send {
                    if let ideaID { return try await $0.client.makeJoke(itemID: $0.itemID, ideaID: ideaID, quote) }
                    return try await $0.client.makeCutaway(itemID: $0.itemID, quote)
                })
            } catch {
                await clips.refused(id, error)
                if case .refused(let code, _) = CutawayProblem(error), Self.staleQuote.contains(code), let offer = clips.offers[id] {
                    clips.quotes[id] = nil
                    await clips.askQuote(offer, keeping: clips.problems[id])
                }
            }
        }
    }

    /// "Try another version": one tap quotes the clip and approves that quote. A quote whose approval got no answer is
    /// kept, because a new one could buy a second version.
    func another(_ id: String) {
        guard cutaways[id]?.canMakeAnother == true else { return }
        begin(id, .making) { clips in
            guard await clips.agreed(id) else { return }
            do {
                let quote: CutawayQuote
                if let unanswered = clips.quotes[id] { quote = unanswered } else {
                    quote = try await clips.send { try await $0.client.quoteCutaway(itemID: $0.itemID, .cutaway(id)) }
                }
                try Task.checkCancellation()
                clips.quotes[id] = quote
                clips.take(try await clips.send { try await $0.client.makeCutawayTake(itemID: $0.itemID, quote) })
            } catch {
                if CutawayProblem(error) != .unreachable { clips.quotes[id] = nil }
                await clips.refused(id, error)
            }
        }
    }

    /// Asks what became of a clip whose checks stopped. It approves nothing, so it pays nothing.
    func checkAgain(_ id: String) {
        guard unchecked.contains(id) else { return }
        begin(id, .checking) { clips in
            do {
                let list = try await clips.send { try await $0.client.cutaways(itemID: $0.itemID) }
                if let clip = list.first(where: { $0.id == id }) { clips.take(clip) }
            } catch {
                guard !Task.isCancelled else { return }
                clips.problems[id] = CutawayProblem(error).message
            }
        }
    }

    /// `settle` saves an edit the server does not have yet. False sends nothing.
    func choose(_ id: String, take: String, settle: @escaping () async -> Bool = { true }) {
        move(id, .choosing(take), settle) {
            try await $0.client.chooseCutawayTake(itemID: $0.itemID, cutawayID: id, takeID: take, leaving: $1)
        }
    }

    func undo(_ id: String, settle: @escaping () async -> Bool = { true }) {
        guard let change = cutaways[id]?.undoChangeID else { return }
        move(id, .undoing, settle) {
            try await $0.client.undoCutawayChange(itemID: $0.itemID, cutawayID: id, changeID: change, leaving: $1)
        }
    }

    // MARK: Joke clips (KRI-1826)

    /// Her answer to a joke idea, or a change of it. Nothing here pays. A clip already in the video follows: it leaves with
    /// a no, comes back with a yes and moves with the reaction, so the list is read again.
    func answer(_ id: String, _ change: JokeChange, settle: @escaping () async -> Bool = { true }) {
        guard let ideaID = jokes[id]?.id ?? offers[id]?.ideaID ?? cutaways[id]?.joke?.ideaID else { return }
        begin(id, .answering(change)) { clips in
            guard await settle() else {
                clips.problems[id] = CutawayProblem.failed.message
                return
            }
            do {
                let idea = try await clips.send { try await $0.client.changeJoke(itemID: $0.itemID, ideaID: ideaID, change) }
                guard !Task.isCancelled else { return }
                clips.keep(idea)
                clips.quotes[id] = nil
                if clips.cutaways[id] != nil {
                    await clips.readList()
                } else if let offer = clips.offers[id] {
                    await clips.askQuote(offer)
                }
            } catch {
                await clips.refused(id, error)
                await clips.readJokes()
            }
        }
    }

    /// The ideas, for a screen that shows one. A read that fails leaves the clip's own words, without her answers.
    func loadJoke(_ id: String) async {
        guard edit != nil, jokes[id] == nil else { return }
        await readJokes()
    }

    /// All the ideas, for the "Joke clips" page.
    func loadJokes() async {
        guard edit != nil else { return }
        await readJokes()
    }

    /// Asks for an idea without the chat. The server answers words that have an open idea with that idea, so one she can
    /// already see is asked for again as another. Her own idea, and another one, are stored each time they are asked for:
    /// those go out once, and the list says whether a lost answer had stored it. `added` runs once a new idea is there.
    func askForJoke(_ request: JokeRequest, settle: @escaping () async -> Bool = { true }, added: @escaping () -> Void = {}) {
        begin(Self.jokeForm, .asking) { clips in
            guard await settle() else {
                clips.problems[Self.jokeForm] = CutawayProblem.failed.message
                return
            }
            let before = Set(clips.jokes.values.map(\.id))
            do {
                var idea = try await clips.send(attempts: request.own == nil && !request.another ? Self.attempts : 1) {
                    try await $0.client.askForJoke(itemID: $0.itemID, request)
                }
                if request.own == nil, before.contains(idea.id) {
                    var another = request
                    another.another = true
                    idea = try await clips.send(attempts: 1) { [another] in try await $0.client.askForJoke(itemID: $0.itemID, another) }
                }
                guard !Task.isCancelled else { return }
                clips.keep(idea)
                added()
            } catch {
                guard !Task.isCancelled else { return }
                if CutawayProblem(error) == .unreachable, await clips.readJokes() == nil,
                   clips.jokes.values.contains(where: { !before.contains($0.id) && $0.quote == request.quote }) {
                    added()
                } else if !Task.isCancelled {
                    clips.problems[Self.jokeForm] = CutawayProblem(error).message
                }
            }
        }
    }

    /// She changed what the form asks for, so what the server said about it no longer holds.
    func forgetJokeProblem() { problems[Self.jokeForm] = nil }

    /// The joke's cue sound, or nil to take it out. The clip and its versions stay as they are.
    func setCue(_ id: String, sound: String?, settle: @escaping () async -> Bool = { true }) {
        guard cutaways[id]?.joke != nil else { return }
        move(id, .settingCue, settle) { edit, _ in
            try await edit.client.setJokeCue(itemID: edit.itemID, cutawayID: id, soundID: sound)
        }
    }

    // MARK: Requests

    @discardableResult private func readJokes() async -> Error? {
        do {
            var ideas: [JokeIdea], changes: Int
            repeat {
                changes = jokeChanges
                ideas = try await send { try await $0.client.jokeIdeas(itemID: $0.itemID) }
                guard !Task.isCancelled else { return nil }
            } while changes != jokeChanges
            jokes = Dictionary(ideas.map { ($0.cutawayID, $0) }, uniquingKeysWith: { $1 })
            jokeOrder = ideas.map(\.cutawayID)
            return nil
        } catch {
            return error
        }
    }

    private func keep(_ idea: JokeIdea) {
        jokes[idea.cutawayID] = idea
        if let order = jokeOrder, !order.contains(idea.cutawayID) { jokeOrder = order + [idea.cutawayID] }
        jokeChanges += 1
    }

    private func move(_ id: String, _ step: Step, _ settle: @escaping () async -> Bool,
                      _ request: @escaping @MainActor (Edit, CutawayLeaving?) async throws -> Cutaway) {
        begin(id, step) { clips in
            guard await settle() else {
                clips.problems[id] = CutawayProblem.failed.message
                return
            }
            let leaving = clips.leaving(id)
            do {
                let moved = try await clips.send { try await request($0, leaving) }
                guard !Task.isCancelled else { return }
                clips.take(moved, draftWritten: true)
                await clips.edit?.draftChanged()
            } catch {
                await clips.refused(id, error)
            }
        }
    }

    private func agreed(_ id: String) async -> Bool {
        guard let answer = await edit?.consent(), !Task.isCancelled else { return false }
        switch answer {
        case .granted: return true
        case .declined: break
        case .outOfDate: problems[id] = CutawayProblem.updateRequired.message
        case .unavailable: problems[id] = CutawayProblem.unreachable.message
        }
        return false
    }

    private func askQuote(_ offer: CutawayOffer, keeping problem: String? = nil) async {
        if isSettled, !isLoaded {
            await readList()
            guard cutaways[offer.cutawayID] == nil else { return }
        }
        if offer.ideaID != nil {
            // Only an approved idea has a price.
            if jokes[offer.cutawayID] == nil || problem != nil {
                let unread = await readJokes()
                guard !Task.isCancelled else { return }
                if let unread {
                    problems[offer.cutawayID] = CutawayProblem(unread).message
                    return
                }
            }
            guard let joke = jokes[offer.cutawayID] else {
                problems[offer.cutawayID] = String(localized: "This joke idea is gone. Ask for a new one.")
                return
            }
            guard joke.status == .approved else {
                problems[offer.cutawayID] = problem
                return
            }
        }
        do {
            let ask: CutawayAsk = offer.ideaID.map { .joke(ideaID: $0) } ?? .words(offer.quote, saidAt: offer.saidAt)
            let quote = try await send { try await $0.client.quoteCutaway(itemID: $0.itemID, ask) }
            guard !Task.isCancelled else { return }
            quotes[offer.cutawayID] = quote
            problems[offer.cutawayID] = problem
        } catch {
            guard !Task.isCancelled else { return }
            problems[offer.cutawayID] = CutawayProblem(error).message
        }
    }

    private func send<T: Sendable>(attempts: Int = CutawayCoordinator.attempts, _ request: @MainActor (Edit) async throws -> T) async throws -> T {
        guard let edit else { throw CutawayProblem.failed }
        for attempt in 1... {
            do { return try await request(edit) } catch {
                try Task.checkCancellation()
                guard attempt < attempts, CutawayProblem(error) == .unreachable else { throw error }
                try await Task.sleep(for: retryDelay)
            }
        }
        throw CutawayProblem.unreachable
    }

    private func refused(_ id: String, _ error: Error) async {
        guard !Task.isCancelled else { return }
        let before = cutaways[id]
        problems[id] = CutawayProblem(error).message
        await readList()
        // The request whose answer was lost did arrive.
        if CutawayProblem(error) == .unreachable, let now = cutaways[id], now != before { problems[id] = nil }
    }

    private func readList() async {
        guard let edit, let list = try? await edit.client.cutaways(itemID: edit.itemID), !Task.isCancelled else { return }
        let first = !isLoaded
        isLoaded = true
        var moved = false
        for cutaway in list {
            if !cutaway.isPlaced(like: cutaways[cutaway.id]) { moved = true }
            take(cutaway, draftWritten: true)
        }
        if moved, !first { await edit.draftChanged() }
    }

    /// The server's answer about one clip.
    private func take(_ cutaway: Cutaway, draftWritten: Bool = false) {
        guard !Task.isCancelled else { return }
        let before = cutaways[cutaway.id]
        if before != cutaway { cutaways[cutaway.id] = cutaway }
        if before?.takes.count != cutaway.takes.count { quotes[cutaway.id] = nil }
        if cutaway.pending { poll(cutaway.id) } else { clearUnchecked(cutaway.id) }
        if !draftWritten, !cutaway.isPlaced(like: before) { run("draft") { [weak self] in await self?.edit?.draftChanged() } }
    }

    /// Every 3 s while the server says `pending`, through a bad connection but not for ever. `watch` ends it with the screen.
    private func poll(_ id: String) {
        guard let edit, !isClosed else { return }
        clearUnchecked(id)
        run("poll/\(id)") { [weak self, retryDelay] in
            var unanswered = 0
            while self?.cutaways[id]?.pending == true {
                try? await Task.sleep(for: retryDelay)
                guard !Task.isCancelled else { return }
                do {
                    let answer = try await edit.client.pollCutaway(itemID: edit.itemID, cutawayID: id, leaving: self?.leaving(id))
                    unanswered = 0
                    self?.take(answer)
                } catch {
                    guard !Task.isCancelled else { return }
                    let problem = CutawayProblem(error)
                    unanswered += 1
                    guard problem == .unreachable, unanswered < Self.unansweredPolls else {
                        self?.problems[id] = problem.message
                        self?.unchecked.insert(id)
                        return
                    }
                }
            }
        }
    }

    private func leaving(_ id: String) -> CutawayLeaving? {
        guard let clip = cutaways[id] else { return nil }
        return shownVersion(clip)
    }

    private func clearUnchecked(_ id: String) {
        guard unchecked.contains(id) else { return }
        unchecked.remove(id)
        problems[id] = nil
    }

    /// The step is set before anything is awaited, so a second tap finds the clip busy.
    private func begin(_ id: String, _ step: Step, _ body: @escaping @MainActor (CutawayCoordinator) async -> Void) {
        guard steps[id] == nil else { return }
        steps[id] = step
        problems[id] = nil
        run("step/\(id)") { [weak self] in
            guard let self else { return }
            await body(self)
            if !Task.isCancelled { steps[id] = nil }
        }
    }

    private func run(_ key: String, _ body: @escaping @MainActor () async -> Void) {
        guard tasks[key] == nil else { return }
        tasks[key] = Task { @MainActor [weak self] in
            await body()
            if !Task.isCancelled { self?.tasks[key] = nil }
        }
    }
}

private extension Cutaway {
    func isPlaced(like other: Cutaway?) -> Bool {
        cardID == other?.cardID && activeTakeID == other?.activeTakeID && start == other?.start && end == other?.end
    }
}
