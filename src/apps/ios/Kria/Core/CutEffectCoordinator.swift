import Foundation

/// Drives the generated transitions and the loop of one edit. The server's answers are the state. One request is on its way
/// at a time, and only `make` can lead to a paid clip: it sends the server's estimate and the name of the tap, so sending it
/// again finds the same version.
@MainActor @Observable final class CutEffectCoordinator {
    struct Edit {
        let client: any CutEffectClient
        let itemID: String
        let consent: () async -> GeneratedMediaConsentAnswer
        /// Puts what the phone changed and has not stored where the server reads it. False: it could not.
        let settle: () async -> Bool
        /// The server wrote the draft: the open editor reads it.
        let draftChanged: () async -> Void
    }

    enum Step: Equatable { case thinking, moving, changing, removing, making(String), choosing(String), checking }

    private static let attempts = 3
    /// About a minute without any answer. Then the panel says so, and the creator checks again.
    private static let unansweredPolls = 20

    /// nil: not read yet, or not answered.
    private(set) var transitions: [CutEffect]?
    private(set) var loop: VideoLoop?
    /// By place; the ideas for the whole video are under nil.
    private(set) var ideas: [CutEffectPlace?: CutEffectIdeas] = [:]
    private(set) var step: Step?
    private(set) var problem: (place: CutEffectPlace?, text: String)?
    /// Counts the answers, also one that says the same again: it may be about an edit that was saved since.
    private(set) var answers = 0
    /// The checks stopped with a version still being made.
    private(set) var isUnchecked = false

    /// Taps on an idea that got no answer. The next tap on it is the same one.
    @ObservationIgnored private var taps: [String: UUID] = [:]
    @ObservationIgnored private var edit: Edit?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private let retryDelay: Duration

    init(retryDelay: Duration = .seconds(3)) { self.retryDelay = retryDelay }

    func configure(_ next: Edit) {
        if edit?.itemID != next.itemID { clear() }
        edit = next
    }

    /// An answer still on its way belongs to the edit that was closed, so it is dropped.
    func clear() {
        (edit, transitions, loop, ideas, taps, step, problem, isUnchecked) = (nil, nil, nil, [:], [:], nil, nil, false)
        generation += 1
    }

    // MARK: What the screens read

    var isConfigured: Bool { edit != nil }

    /// The server has this place's feature on for this creator.
    func isOffered(_ place: CutEffectPlace) -> Bool { place == .loop ? loop != nil : transitions != nil }

    func effect(at place: CutEffectPlace) -> CutEffect? {
        guard case .cut(let left, let right) = place else { return loop?.loop }
        return transitions?.first { $0.leftSlotID == left && $0.rightSlotID == right }
    }

    /// Every effect the server knows, for the live preview.
    var all: [CutEffect] { (transitions ?? []) + [loop?.loop].compactMap { $0 } }

    var isMaking: Bool { all.contains(where: \.pending) }

    /// Whether the open screen should ask for the ideas of `place` by itself. After a failure the creator asks again.
    func wantsIdeas(_ place: CutEffectPlace?) -> Bool {
        let offered = place.map(isOffered) ?? (isOffered(.loop) || transitions != nil)
        return offered && ideas[place] == nil && step == nil && problem == nil
    }

    func problem(at place: CutEffectPlace?) -> String? { problem.flatMap { $0.place == place ? $0.text : nil } }

    // MARK: Reading

    func load() async {
        guard let edit, step == nil else { return }
        let started = generation
        // The clips may have changed since. The server keeps what it saw, so asking again is quick and free.
        ideas = [:]
        await read(edit, started)
    }

    /// Asks every few seconds while a version is being made. The screen that awaits this ends it.
    func poll() async {
        guard let edit, isMaking, !isUnchecked else { return }
        let started = generation
        var unanswered = 0
        while isMaking {
            try? await Task.sleep(for: retryDelay)
            guard !Task.isCancelled, started == generation else { return }
            // A move's own answer is newer than a read that began before it.
            guard step == nil else { continue }
            if await read(edit, started) { unanswered = 0 } else { unanswered += 1 }
            guard unanswered < Self.unansweredPolls else {
                if started == generation { isUnchecked = true }
                return
            }
        }
    }

    func checkAgain(_ place: CutEffectPlace) async {
        await run(.checking, place) { edit, started in
            if await self.read(edit, started, during: .checking) { self.isUnchecked = false } else { throw CutawayProblem.unreachable }
        }
    }

    /// False: no answer. A refusal says that the feature is off here, and then nothing is offered.
    @discardableResult private func read(_ edit: Edit, _ started: Int, during own: Step? = nil) async -> Bool {
        var answered = true
        do {
            let listed = try await edit.client.transitions(itemID: edit.itemID)
            guard current(started, own) else { return true }
            if transitions != listed { transitions = listed }
        } catch {
            guard current(started, own) else { return true }
            if CutawayProblem(error) == .unreachable { answered = false } else { transitions = nil }
        }
        do {
            let read = try await edit.client.videoLoop(itemID: edit.itemID)
            guard current(started, own) else { return true }
            if loop != read { loop = read }
        } catch {
            guard current(started, own) else { return true }
            if CutawayProblem(error) == .unreachable { answered = false } else { loop = nil }
        }
        if answered { answers += 1 }
        return answered
    }

    private func current(_ started: Int, _ own: Step?) -> Bool { started == generation && step == own && !Task.isCancelled }

    // MARK: What the creator does

    /// Kria looks at the shots and writes ideas. It buys no clip. With `wish` the first idea is the creator's own.
    /// Not sent again by itself: every look is paid for.
    func think(_ place: CutEffectPlace?, wish: String = "", another: Bool = false) async -> Bool {
        var answered = false
        await run(.thinking, place, settles: true) { edit, started in
            let found = try await edit.client.cutEffectIdeas(itemID: edit.itemID, .init(place: place, wish: wish, another: another))
            guard started == self.generation else { return }
            self.ideas[place] = found
            answered = true
        }
        return answered
    }

    /// The video starts or ends with another clip now: the loop goes there with its versions.
    func moveLoop() async {
        guard let duration = loop?.loop?.duration else { return }
        await move(.moving, .moveLoop(duration: duration))
    }

    /// `patch` holds only what changed: `duration_s`, `balance`, `bypassed` or `sound`.
    func change(_ place: CutEffectPlace, _ patch: [String: JSONValue]) async {
        guard let id = effect(at: place)?.id else { return }
        await move(.changing, .change(place, id: id, patch))
    }

    func remove(_ place: CutEffectPlace) async {
        guard let id = effect(at: place)?.id else { return }
        await move(.removing, .remove(place, id: id))
    }

    /// Plays this version, a new or an earlier one. Nothing else makes a version play.
    func choose(_ place: CutEffectPlace, take: String) async {
        guard let id = effect(at: place)?.id else { return }
        await move(.choosing(take), .choose(place, id: id, take: take))
    }

    /// The picture the creator tapped: a version, or nil for the normal cut. The normal cut only hides the version, so
    /// tapping that one again brings it back.
    func show(_ take: String?, at place: CutEffectPlace) async {
        guard let effect = effect(at: place) else { return }
        guard let take else {
            if effect.playing != nil { await change(place, ["bypassed": .bool(true)]) }
            return
        }
        if effect.activeTakeID != take { await choose(place, take: take) }
        if problem == nil, self.effect(at: place)?.bypassed == true { await change(place, ["bypassed": .bool(false)]) }
    }

    /// Orders one version of `idea`, for no more than the server's own estimate. `screen` is where the creator tapped it.
    func make(_ idea: CutEffectIdea, from screen: CutEffectPlace?) async {
        await run(.making(idea.id), screen, settles: true) { edit, started in
            guard try await self.agreed(edit), started == self.generation else { return }
            let tap = self.taps[idea.id] ?? UUID()
            self.taps[idea.id] = tap
            do {
                try await self.send { try await edit.client.makeCutEffect(itemID: edit.itemID, idea, tap: tap) }
            } catch {
                if started == self.generation, CutawayProblem(error) != .unreachable { self.taps[idea.id] = nil }
                throw error
            }
            guard started == self.generation else { return }
            self.taps[idea.id] = nil
            self.isUnchecked = false
            await edit.draftChanged()
            await self.read(edit, started, during: .making(idea.id))
        }
    }

    // MARK: Requests

    private func move(_ step: Step, _ move: CutEffectMove) async {
        await run(step, move.place, settles: true) { edit, started in
            let answer = try await self.send { try await edit.client.moveCutEffect(itemID: edit.itemID, move) }
            guard started == self.generation else { return }
            self.take(answer, for: move.place)
            // The ideas and their prices are for the cuts as they were.
            if case .choose = move {} else { self.ideas = [:] }
            await edit.draftChanged()
        }
    }

    private func take(_ answer: CutEffectAnswer, for place: CutEffectPlace) {
        switch answer {
        case .loop(let read): loop = read
        case .effect(let effect):
            var listed = transitions ?? []
            if let index = listed.firstIndex(where: { $0.id == effect.id }) { listed[index] = effect } else { listed.append(effect) }
            transitions = listed
        case .removed:
            guard let id = effect(at: place)?.id else { return }
            transitions?.removeAll { $0.id == id }
        }
        answers += 1
    }

    private func agreed(_ edit: Edit) async throws -> Bool {
        switch await edit.consent() {
        case .granted: return true
        case .declined: return false
        case .outOfDate: throw CutawayProblem.updateRequired
        case .unavailable: throw CutawayProblem.unreachable
        }
    }

    /// The step is set before anything is awaited, so a second tap finds the panel busy.
    private func run(_ step: Step, _ place: CutEffectPlace?, settles: Bool = false,
                     _ body: @escaping @MainActor (Edit, Int) async throws -> Void) async {
        guard let edit, self.step == nil else { return }
        let started = generation
        self.step = step
        problem = nil
        do {
            if settles {
                guard await edit.settle() else { throw CutawayProblem.failed }
                guard started == generation else { return }
            }
            try await body(edit, started)
        } catch {
            guard started == generation else { return }
            problem = (place, CutawayProblem(error).message)
            self.step = nil
            // What the server has now: the edit may have changed, or the lost answer may have been a yes.
            await read(edit, started)
            return
        }
        guard started == generation else { return }
        self.step = nil
        // Storing the edit may have changed what the server says about the other effects.
        if settles, !all.isEmpty { await read(edit, started) }
    }

    /// Every request here is safe to repeat: a move says what the effect should be, and an approval names one version.
    private func send<T: Sendable>(_ request: @MainActor () async throws -> T) async throws -> T {
        for attempt in 1..<Self.attempts {
            do { return try await request() } catch {
                guard CutawayProblem(error) == .unreachable else { throw error }
                try await Task.sleep(for: retryDelay * attempt)
            }
        }
        return try await request()
    }
}
