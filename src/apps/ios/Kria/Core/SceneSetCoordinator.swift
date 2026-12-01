import Foundation

/// Drives one chat's scene sets: the creator's pick, every make and every undo. The thread is the state; this keeps
/// the unsent pick and starts each make at most once per run. Each make places its scene into the same draft and each
/// undo takes one out, so a set runs one of them at a time.
@MainActor final class SceneSetCoordinator: ObservableObject {
    private static let maxRounds = 60

    private var api: (any SceneSetClient)?
    private var thread: UUID?
    private var refresh: () async -> Void = {}
    private let retryDelay: Duration

    @Published private(set) var drafts: [String: ScenePickDraft] = [:]
    @Published private(set) var sending: Set<String> = []
    @Published private(set) var failures: [String: String] = [:]
    @Published private(set) var answered: [String: SceneSet] = [:]
    @Published private(set) var retrying: Set<String> = []
    @Published private(set) var undoing: Set<String> = []
    @Published private(set) var failedUndos: Set<String> = []
    @Published private(set) var makeFailures: [String: String] = [:]

    private var latest: [String: SceneSet] = [:]
    private var started: Set<String> = []
    private var queues: [String: [String]] = [:]
    private var tasks: [String: Task<Void, Never>] = [:]

    init(retryDelay: Duration = .seconds(3)) { self.retryDelay = retryDelay }

    convenience init(client: any SceneSetClient, threadID: UUID, refresh: @escaping () async -> Void, retryDelay: Duration = .seconds(3)) {
        self.init(retryDelay: retryDelay)
        configure(client: client, threadID: threadID, refresh: refresh)
    }

    func configure(client: any SceneSetClient, threadID: UUID, refresh: @escaping () async -> Void) {
        api = client
        thread = threadID
        self.refresh = refresh
    }

    /// The set as it is drawn: ideas the server already took the pick for read as answered until the thread says so.
    func shown(_ set: SceneSet) -> SceneSet { set.phase == .ideas ? answered[set.id] ?? set : set }

    func draft(for set: SceneSet) -> ScenePickDraft { drafts[set.id] ?? ScenePickDraft(maxScenes: set.maxScenes) }
    func failure(for setID: String) -> String? { failures[setID] }
    func isSending(_ setID: String) -> Bool { sending.contains(setID) }
    func isRetrying(set: String, scene: String) -> Bool { retrying.contains(Self.key(set, scene)) }
    func isUndoing(set: String, scene: String) -> Bool { undoing.contains(Self.key(set, scene)) }
    func undoFailed(set: String, scene: String) -> Bool { failedUndos.contains(Self.key(set, scene)) }
    func makeFailure(set: String, scene: String) -> String? { makeFailures[Self.key(set, scene)] }
    func canUndo(_ set: SceneSet) -> Bool { set.phase != .making && !inSet(retrying, set.id) && !inSet(undoing, set.id) }

    func waitForIdle() async {
        while let task = tasks.values.first { await task.value }
    }

    func changeDraft(_ set: SceneSet, _ change: (inout ScenePickDraft) -> Void) {
        var draft = draft(for: set)
        change(&draft)
        drafts[set.id] = draft
        failures[set.id] = nil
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
        enqueue(setID, sceneID)
    }

    func undo(set setID: String, scene sceneID: String) {
        let key = Self.key(setID, sceneID)
        guard let set = latest[setID], set.scenes.first(where: { $0.id == sceneID })?.state == .ready, canUndo(set),
              queues[setID] == nil else { return }
        undoing.insert(key)
        failedUndos.remove(key)
        run("undo/\(key)") { [self] in
            do {
                _ = try await requireAPI().undoScene(threadID: requireThread(), setID: setID, sceneID: sceneID)
                await refresh()
            } catch {
                failedUndos.insert(key)
            }
            undoing.remove(key)
        }
    }

    /// A scene still `making` is asked for again: the first make, or the repeat after a relaunch that polls the one in
    /// flight. A failed scene is never made from here; retrying one is the creator's tap.
    func reconcile(_ sets: [SceneSet]) {
        for set in sets {
            latest[set.id] = set
            for scene in set.scenes where scene.state == .making && !started.contains(Self.key(set.id, scene.id)) {
                enqueue(set.id, scene.id)
            }
        }
    }

    private static func key(_ set: String, _ scene: String) -> String { "\(set)/\(scene)" }

    private func inSet(_ keys: Set<String>, _ setID: String) -> Bool { keys.contains { $0.hasPrefix("\(setID)/") } }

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

    private func enqueue(_ setID: String, _ sceneID: String) {
        started.insert(Self.key(setID, sceneID))
        makeFailures[Self.key(setID, sceneID)] = nil
        guard !(queues[setID] ?? []).contains(sceneID) else { return }
        queues[setID, default: []].append(sceneID)
        run("make/\(setID)") { [self] in
            while let next = queues[setID]?.first {
                await make(setID, next)
                queues[setID]?.removeFirst()
            }
            queues[setID] = nil
        }
    }

    /// Repeats the make while the scene is still in flight, and while the phone is offline. Rounds that run out leave the
    /// scene to the next reconcile (a later thread read, or a relaunch).
    private func make(_ setID: String, _ sceneID: String) async {
        let key = Self.key(setID, sceneID)
        var settled = false
        for _ in 0..<Self.maxRounds {
            do {
                let result = try await requireAPI().makeScene(threadID: requireThread(), setID: setID, sceneID: sceneID)
                if result.scenes.first(where: { $0.id == sceneID })?.state != .making { settled = true; break }
            } catch {
                if !Self.isTransient(error) {
                    settled = true
                    makeFailures[key] = Self.isUpdateRequired(error) ? String(localized: "Update Kria to add scenes.") : String(localized: "Couldn’t make this one")
                    break
                }
            }
            try? await Task.sleep(for: retryDelay)
        }
        if !settled { started.remove(key) }
        await refresh()
        retrying.remove(key)
    }

    private static func isUpdateRequired(_ error: Error) -> Bool {
        if case .requestFailed(426, _)? = error as? APIError { true } else { false }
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
