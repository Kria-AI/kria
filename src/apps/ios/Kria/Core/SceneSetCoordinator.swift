import Foundation

/// Why a change of a made scene was refused before it was made. The scene in the card did not change.
enum SceneChangeRefusal: Equatable, Sendable {
    /// A 409: another change of the scene is being made, or the scene changed since the phone read it. The row's state
    /// says which, so the sentence is chosen where the row is drawn.
    case conflict
    /// The scene's words cannot be edited (an older scene); the server's sentence, in the edit's language.
    case outdated(String)
    /// These words cannot go on the scene: the server's sentence, and the word it is about ("" for the words as a whole).
    case words(key: String, message: String)
    case updateRequired
    case failed

    var message: String? {
        switch self {
        case .conflict, .words: nil
        case .outdated(let message): message
        case .updateRequired: String(localized: "Update Kria to change scenes.")
        case .failed: String(localized: "Couldn’t change this scene.")
        }
    }
}

/// The words of a made scene as the Edit words sheet loads them.
enum SceneWordsState: Equatable, Sendable {
    case loading
    case loaded(SceneWords)
    /// Words an older scene cannot change; Edit prompt and Try again still can.
    case outdated(String)
    case failed
}

/// Drives one chat's scene sets: the creator's pick, every make, every change of a made scene and every undo. The thread
/// is the state; this keeps the unsent pick and the open prompt, and starts each make or change at most once per run.
/// Each of them writes the same draft, so a set runs one at a time.
@MainActor final class SceneSetCoordinator: ObservableObject {
    private static let maxRounds = 60
    /// Passes of `maxRounds` a scene gets after its first, enough to outlast the server's 480 s make lease. A scene still
    /// being made after them waits for the next set change or relaunch, as before.
    private static let maxResumes = 3

    private enum Work: Equatable {
        case make(scene: String)
        /// A nil body polls a change this run did not start (a relaunch).
        case change(card: String, id: String, body: SceneChangeBody?)
    }

    private var api: (any SceneSetClient)?
    private var thread: UUID?
    private var refresh: () async -> Void = {}
    /// The draft a change or an undo wrote: the open editor reads it.
    private var draftChanged: () async -> Void = {}
    private let retryDelay: Duration

    @Published private(set) var drafts: [String: ScenePickDraft] = [:]
    @Published private(set) var sending: Set<String> = []
    @Published private(set) var failures: [String: String] = [:]
    @Published private(set) var answered: [String: SceneSet] = [:]
    @Published private(set) var retrying: Set<String> = []
    @Published private(set) var undoing: Set<String> = []
    @Published private(set) var undoFailures: [String: String] = [:]
    @Published private(set) var makeFailures: [String: String] = [:]
    /// Every set as last read, from the thread or a route's answer; the editor finds a selected card's scene here.
    @Published private(set) var latest: [String: SceneSet] = [:]
    /// Cards whose change this run is making, from the creator's tap until it settles.
    @Published private(set) var changing: Set<String> = []
    /// Cards whose new change has not had its first answer: a refusal comes back on it.
    @Published private(set) var submitting: Set<String> = []
    @Published private(set) var refusals: [String: SceneChangeRefusal] = [:]
    @Published private(set) var promptEdits: [String: String] = [:]
    @Published private(set) var words: [String: SceneWordsState] = [:]
    @Published private(set) var isOpening = false
    @Published private(set) var openFailed = false

    /// The set being asked for. Kept after a failure, so asking again cannot open a second one behind a lost answer.
    private var openingID: String?
    private var started: Set<String> = []
    private var resumes: [String: Int] = [:]
    private var queues: [String: [Work]] = [:]
    private var tasks: [String: Task<Void, Never>] = [:]

    init(retryDelay: Duration = .seconds(3)) { self.retryDelay = retryDelay }

    convenience init(client: any SceneSetClient, threadID: UUID, refresh: @escaping () async -> Void,
                     draftChanged: @escaping () async -> Void = {}, retryDelay: Duration = .seconds(3)) {
        self.init(retryDelay: retryDelay)
        configure(client: client, threadID: threadID, refresh: refresh, draftChanged: draftChanged)
    }

    func configure(client: any SceneSetClient, threadID: UUID, refresh: @escaping () async -> Void,
                   draftChanged: @escaping () async -> Void = {}) {
        api = client
        thread = threadID
        self.refresh = refresh
        self.draftChanged = draftChanged
    }

    /// The set as it is drawn: ideas the server already took the pick for read as answered until the thread says so.
    func shown(_ set: SceneSet) -> SceneSet { set.phase == .ideas ? answered[set.id] ?? set : set }

    func draft(for set: SceneSet) -> ScenePickDraft { drafts[set.id] ?? ScenePickDraft(maxScenes: set.maxScenes) }
    func failure(for setID: String) -> String? { failures[setID] }
    func isSending(_ setID: String) -> Bool { sending.contains(setID) }
    func isRetrying(set: String, scene: String) -> Bool { retrying.contains(Self.key(set, scene)) }
    func isUndoing(set: String, scene: String) -> Bool { undoing.contains(Self.key(set, scene)) }
    func undoFailed(set: String, scene: String) -> Bool { undoFailures[Self.key(set, scene)] != nil }
    func undoFailure(set: String, scene: String) -> String? { undoFailures[Self.key(set, scene)] }
    func makeFailure(set: String, scene: String) -> String? { makeFailures[Self.key(set, scene)] }
    /// Undo and a change wait for every other make, change and undo of the set, wherever it was started.
    func canUndo(_ set: SceneSet) -> Bool { !isBusy(set) }

    /// The creator asks for a scene herself (KRI-1741): the server writes a set she describes her scenes in.
    func openNew() {
        guard !isOpening else { return }
        let setID = openingID ?? UUID().uuidString.lowercased()
        openingID = setID
        isOpening = true
        openFailed = false
        run("open") { [self] in
            do {
                reconcile([try await requireAPI().openSceneSet(threadID: requireThread(), setID: setID)])
                openingID = nil
                await refresh()
            } catch {
                openFailed = true
            }
            isOpening = false
        }
    }

    func waitForIdle() async {
        while let task = tasks.values.first { await task.value }
    }

    func changeDraft(_ set: SceneSet, _ change: (inout ScenePickDraft) -> Void) {
        var draft = draft(for: set)
        change(&draft)
        drafts[set.id] = draft
        failures[set.id] = nil
    }

    /// The card drew the set's picture notice above its confirm. Unlike a draft edit this keeps a failed pick's message:
    /// the notice comes back into view without anything changing.
    func showedPictures(_ set: SceneSet) {
        guard let offer = set.pictures, draft(for: set).shownPictures != offer else { return }
        var draft = draft(for: set)
        draft.showedPictures(offer)
        drafts[set.id] = draft
    }

    func pick(_ set: SceneSet) {
        let body = draft(for: set).body(for: set)
        guard !body.picks.isEmpty || !body.own.isEmpty else { return }
        send(set.id, body)
    }

    func notNow(_ set: SceneSet) { send(set.id, ScenePickBody(picks: [], own: [])) }

    func retry(set setID: String, scene sceneID: String) {
        guard latest[setID]?.scenes.first(where: { $0.id == sceneID })?.canRetry == true else { return }
        let key = Self.key(setID, sceneID)
        guard !retrying.contains(key), !inSet(undoing, setID) else { return }
        retrying.insert(key)
        enqueue(setID, .make(scene: sceneID))
    }

    func undo(set setID: String, scene sceneID: String) {
        let key = Self.key(setID, sceneID)
        guard let set = latest[setID], let scene = set.scenes.first(where: { $0.id == sceneID }), scene.state == .ready,
              !isBusy(set) else { return }
        undoing.insert(key)
        undoFailures[key] = nil
        run("undo/\(key)") { [self] in
            if let card = scene.placementID, let changeID = scene.undoChangeID {
                await undoChange(key, card: card, changeID: changeID)
            } else {
                do {
                    fold(try await requireAPI().undoScene(threadID: requireThread(), setID: setID, sceneID: sceneID))
                    await refresh()
                    await draftChanged()
                } catch {
                    undoFailures[key] = String(localized: "Couldn’t take this scene out.")
                }
            }
            undoing.remove(key)
        }
    }

    /// A scene still `making` is asked for again: the first make, or the repeat after a relaunch that polls the one in
    /// flight. A scene that waits for the video is asked once per run, and then only when a video is made. A change
    /// still `making` is polled the same way. A failed scene is never made from here; retrying one is the creator's tap.
    func reconcile(_ sets: [SceneSet]) {
        for set in sets {
            if latest[set.id] != set { latest[set.id] = set }
            for scene in set.scenes where scene.state == .making && !started.contains(Self.key(set.id, scene.id)) {
                enqueue(set.id, .make(scene: scene.id))
            }
            for scene in set.scenes {
                guard let card = scene.placementID, let change = scene.change, change.state == .making,
                      !started.contains(Self.changeKey(change.id)) else { continue }
                changing.insert(card)
                enqueue(set.id, .change(card: card, id: change.id, body: nil))
            }
        }
    }

    /// The thread's newest video changed: each scene that waited for a video is asked once more, so one the server has
    /// not placed yet is placed now.
    func videoMade() {
        for set in latest.values {
            for scene in set.scenes where scene.isWaitingForVideo { started.remove(Self.key(set.id, scene.id)) }
        }
        reconcile(Array(latest.values))
    }

    // MARK: Changing a made scene (KRI-1713)

    func openSceneUse(card: String) async throws {
        let owner = try requireThread()
        let record = try await requireAPI().sceneCardSource(threadID: owner, cardID: card)
        guard thread == owner, record.scene(card: card) != nil else { throw APIError.conflict }
        fold(record)
    }

    /// The made scene shown in `card`, and its set.
    func madeScene(card: String) -> (set: SceneSet, scene: SceneSet.Scene)? {
        for set in latest.values { if let scene = set.scene(card: card) { return (set, scene) } }
        return nil
    }

    /// Being made on this phone, or by a request the thread shows in flight (another device, a run before a relaunch).
    func isChanging(card: String) -> Bool { changing.contains(card) || madeScene(card: card)?.scene.change?.state == .making }
    func isSubmitting(card: String) -> Bool { submitting.contains(card) }
    func refusal(card: String) -> SceneChangeRefusal? { refusals[card] }
    func canChange(card: String) -> Bool { madeScene(card: card).map { !isBusy($0.set) } ?? false }

    func beginPromptEdit(card: String) {
        guard let made = madeScene(card: card), canChange(card: card) else { return }
        refusals[card] = nil
        // A text size change can hide an open edit. Opening it again must keep the unsaved words.
        if promptEdits[card] != nil { return }
        if let change = made.scene.change, change.kind == .prompt, change.state == .failed, !change.prompt.isEmpty {
            promptEdits[card] = change.prompt
        } else {
            promptEdits[card] = made.scene.prompt
        }
    }

    func setPrompt(card: String, _ text: String) {
        guard promptEdits[card] != nil else { return }
        promptEdits[card] = ScenePickDraft.capped(text)
    }

    func canSavePrompt(card: String) -> Bool {
        guard let original = madeScene(card: card)?.scene.prompt, let edited = promptEdits[card] else { return false }
        let prompt = ScenePickDraft.clean(edited)
        return !prompt.isEmpty && prompt != ScenePickDraft.clean(original) && canChange(card: card)
    }
    func cancelPromptEdit(card: String) { promptEdits[card] = nil }

    func savePrompt(card: String) {
        guard canSavePrompt(card: card), let text = promptEdits[card] else { return }
        // The prompt stays open unless a change was sent with it.
        if startChange(card: card, .prompt(ScenePickDraft.clean(text)), operationID: nil) { promptEdits[card] = nil }
    }

    /// Reads the words for the Edit words sheet. The change they make is fenced on the scene they came from.
    func loadWords(card: String) {
        words[card] = .loading
        refusals[card] = nil
        run("words/\(card)") { [self] in
            do {
                words[card] = .loaded(try await requireAPI().sceneWords(threadID: requireThread(), cardID: card))
            } catch let APIError.conflict(detail) where detail.code == "scene_outdated" {
                words[card] = .outdated(String(localized: "This scene was made by an older version of Kria. You can edit its prompt."))
            } catch {
                words[card] = .failed
            }
        }
    }

    func saveWords(card: String, _ draft: SceneWordsDraft) {
        let changed = draft.changed
        guard !changed.isEmpty else { return }
        _ = startChange(card: card, .words(changed), operationID: draft.words.operationID)
    }

    /// The creator edited a word the server refused: the old reason no longer describes it.
    func clearRefusal(card: String) { refusals[card] = nil }

    /// One change id per tap: a second tap finds the card busy and sends nothing, and every repeat of the request
    /// (a lost answer, an offline round) sends the same id and body, which the server answers as a poll.
    @discardableResult
    private func startChange(card: String, _ request: SceneChangeBody.Request, operationID: String?) -> Bool {
        guard let made = madeScene(card: card), !isBusy(made.set),
              let fence = operationID ?? made.scene.operationID else { return false }
        let id = UUID().uuidString.lowercased()
        started.insert(Self.changeKey(id))
        changing.insert(card)
        submitting.insert(card)
        refusals[card] = nil
        enqueue(made.set.id, .change(card: card, id: id, body: SceneChangeBody(operationID: fence, request: request)))
        return true
    }

    private func change(card: String, id: String, body: SceneChangeBody?) async {
        var settled = false
        for _ in 0..<Self.maxRounds {
            do {
                let set = try await requireAPI().changeScene(threadID: requireThread(), cardID: card, changeID: id, body: body)
                fold(set)
                submitting.remove(card)
                let shown = set.scenes.first { $0.placementID == card }?.change
                if shown?.id != id || shown?.state != .making { settled = true; break }
            } catch {
                if !Self.isTransient(error) {
                    settled = true
                    refusals[card] = Self.refusal(error)
                    break
                }
            }
            try? await Task.sleep(for: retryDelay)
        }
        if !settled { started.remove(Self.changeKey(id)) }
        submitting.remove(card)
        await refresh()
        await draftChanged()
        changing.remove(card)
    }

    private func undoChange(_ key: String, card: String, changeID: String) async {
        do {
            fold(try await requireAPI().undoSceneChange(threadID: requireThread(), cardID: card, changeID: changeID))
            await refresh()
            await draftChanged()
        } catch let APIError.conflict(detail) where detail.code == "scene_gone" {
            undoFailures[key] = SceneChange.reason("scene_gone")
            await refresh()
        } catch {
            undoFailures[key] = String(localized: "Couldn’t bring back the earlier scene.")
        }
    }

    private static func refusal(_ error: Error) -> SceneChangeRefusal {
        switch error {
        case let APIError.conflict(detail) where detail.code == "scene_outdated":
            return .outdated(detail.message ?? "")
        case APIError.conflict:
            return .conflict
        case let APIError.requestFailed(422, detail):
            guard let object = detail.object, let message = object["message"]?.stringValue, !message.isEmpty else { return .failed }
            return .words(key: object["key"]?.stringValue ?? "", message: message)
        case _ where isUpdateRequired(error):
            return .updateRequired
        default:
            return .failed
        }
    }

    // MARK: Runs

    private static func key(_ set: String, _ scene: String) -> String { "\(set)/\(scene)" }
    private static func changeKey(_ id: String) -> String { "change/\(id)" }

    private func inSet(_ keys: Set<String>, _ setID: String) -> Bool { keys.contains { $0.hasPrefix("\(setID)/") } }

    /// Something of this set is writing its draft: a make, a change, an undo or a retry, on this phone or shown in flight.
    private func isBusy(_ set: SceneSet) -> Bool {
        set.isMaking || queues[set.id] != nil || inSet(retrying, set.id) || inSet(undoing, set.id)
            || set.scenes.contains { $0.change?.state == .making || $0.placementID.map(changing.contains) == true }
    }

    /// A route's answer is the whole set as the server holds it now.
    private func fold(_ set: SceneSet) {
        if latest[set.id] != set { latest[set.id] = set }
    }

    private func requireAPI() throws -> any SceneSetClient {
        guard let api else { throw APIError.unsupported }
        return api
    }

    private func requireThread() throws -> UUID {
        guard let thread else { throw APIError.unsupported }
        return thread
    }

    private func run(_ key: String, _ body: @escaping @MainActor () async -> Void) {
        guard tasks[key] == nil else { return }
        tasks[key] = Task { @MainActor [weak self] in
            await body()
            self?.tasks[key] = nil
        }
    }

    private func send(_ setID: String, _ body: ScenePickBody) {
        guard !sending.contains(setID) else { return }
        sending.insert(setID)
        failures[setID] = nil
        run("pick/\(setID)") { [self] in
            defer { sending.remove(setID) }
            do {
                let stored = try await requireAPI().pickScenes(threadID: requireThread(), setID: setID, body: body)
                answered[setID] = stored
                drafts[setID] = nil
                reconcile([stored])
                Task { await refresh() }
            } catch APIError.conflict {
                await refresh()
            } catch where Self.isUpdateRequired(error) {
                failures[setID] = String(localized: "Update Kria to add scenes.")
            } catch {
                failures[setID] = String(localized: "Couldn’t send your answer.")
            }
        }
    }

    private func enqueue(_ setID: String, _ work: Work) {
        switch work {
        case .make(let scene):
            started.insert(Self.key(setID, scene))
            makeFailures[Self.key(setID, scene)] = nil
        case .change(_, let id, _):
            started.insert(Self.changeKey(id))
        }
        guard !(queues[setID] ?? []).contains(work) else { return }
        queues[setID, default: []].append(work)
        run("set/\(setID)") { [self] in
            while let next = queues[setID]?.first {
                switch next {
                case .make(let scene): await make(setID, scene)
                case .change(let card, let id, let body): await change(card: card, id: id, body: body)
                }
                queues[setID]?.removeFirst()
            }
            queues[setID] = nil
        }
    }

    /// Repeats the make while the scene is still being made, and while the phone is offline. A scene that waits for the
    /// video is made: nothing more is asked, so the set's next scene starts. Rounds that run out try again a little later,
    /// after the set's other scenes, up to `maxResumes` times: the server may be waiting out a lease longer than the
    /// rounds.
    private func make(_ setID: String, _ sceneID: String) async {
        let key = Self.key(setID, sceneID)
        var settled = false
        for _ in 0..<Self.maxRounds {
            do {
                let result = try await requireAPI().makeScene(threadID: requireThread(), setID: setID, sceneID: sceneID)
                if result.scenes.first(where: { $0.id == sceneID })?.isBeingMade != true { settled = true; break }
            } catch {
                if !Self.isTransient(error) {
                    settled = true
                    makeFailures[key] = Self.isUpdateRequired(error) ? String(localized: "Update Kria to add scenes.") : String(localized: "Couldn’t make this one")
                    break
                }
            }
            try? await Task.sleep(for: retryDelay)
        }
        if settled {
            resumes[key] = nil
        } else {
            started.remove(key)
            if resumes[key, default: 0] < Self.maxResumes {
                resumes[key, default: 0] += 1
                resumeLater()
            }
        }
        await refresh()
        retrying.remove(key)
    }

    /// A chat closed meanwhile has let its coordinator go, and nothing resumes.
    private func resumeLater() {
        Task { @MainActor [weak self, retryDelay] in
            try? await Task.sleep(for: retryDelay * 10)
            guard let self else { return }
            reconcile(Array(latest.values))
        }
    }

    private static func isUpdateRequired(_ error: Error) -> Bool {
        switch error as? APIError {
        case .requestFailed(426, _)?, .nativeUpdateRequired?: true
        default: false
        }
    }

    private static func isTransient(_ error: Error) -> Bool {
        if error is URLError { return true }
        guard let api = error as? APIError else { return false }
        switch api {
        case .offline: return true
        case .requestFailed(let status, _): return status >= 500 || status == 408 || status == 429
        default: return false
        }
    }
}
