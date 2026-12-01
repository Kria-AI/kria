import Foundation

/// One scene set as the thread last showed it (`scene_set` event, v1, `docs/pipelines/scene-sets.md`). The server writes
/// the whole set on every change, so the newest event of a `set_id` is the set.
struct SceneSet: Equatable, Identifiable, Sendable {
    enum Phase: String, Sendable { case ideas, making, done }

    struct Scene: Equatable, Identifiable, Sendable {
        enum State: String, Sendable { case idea, passed, making, ready, failed, undone }
        let id: String
        let title: String
        /// What Kria proposed the scene shows; an unedited pick is made from these words.
        let shows: String
        /// The creator's words the scene sits on; empty for an own prompt.
        let quote: String
        let quoteStart: Double?
        let start: Double?
        let length: Double?
        let own: Bool
        let prompt: String
        let state: State
        let retryable: Bool

        /// Only a failed scene whose reservation was released. `retryable: false` may already have been paid for.
        var canRetry: Bool { state == .failed && retryable }
    }

    let id: String
    let phase: Phase
    let maxScenes: Int
    let skipped: String?
    let scenes: [Scene]

    var picked: [Scene] { scenes.filter { $0.state != .idea && $0.state != .passed } }
    var readyCount: Int { scenes.filter { $0.state == .ready }.count }

    var answerText: String {
        let titles = picked.map(\.title)
        return titles.isEmpty ? String(localized: "Not now") : titles.formatted(.list(type: .and))
    }

    /// What the card draws. An answered set is a status card; the ideas are drawn only while they are the open ask.
    func askPhase(standing: AskFold.Standing?, isSending: Bool, failure: String?) -> AskPhase<String>? {
        guard phase == .ideas else { return .answered(answerText) }
        guard standing == .open else { return nil }
        if let failure { return .failed(failure) }
        return isSending ? .submitting("") : .open
    }

    /// Nil for a payload this build cannot read in full: an unknown version, phase or row state draws nothing.
    static func parse(_ payload: [String: JSONValue]?) -> SceneSet? {
        guard let payload, number(payload["v"]) == 1, let id = payload["set_id"]?.stringValue, !id.isEmpty,
              let phase = payload["phase"]?.stringValue.flatMap(Phase.init(rawValue:)) else { return nil }
        var scenes: [Scene] = []
        for case .object(let row) in payload["scenes"]?.arrayValue ?? [] {
            guard let rowID = row["id"]?.stringValue, let state = row["state"]?.stringValue.flatMap(Scene.State.init(rawValue:)) else { return nil }
            scenes.append(Scene(
                id: rowID, title: row["title"]?.stringValue ?? "", shows: row["shows"]?.stringValue ?? "",
                quote: row["quote"]?.stringValue ?? "", quoteStart: number(row["quote_start_s"]), start: number(row["start_s"]),
                length: number(row["length_s"]), own: row["own"] == .bool(true), prompt: row["prompt"]?.stringValue ?? "",
                state: state, retryable: row["retryable"] == .bool(true)))
        }
        return SceneSet(id: id, phase: phase, maxScenes: number(payload["max_scenes"]).map(Int.init) ?? 4,
                        skipped: payload["skipped"]?.stringValue, scenes: scenes)
    }

    private static func number(_ value: JSONValue?) -> Double? { if case .number(let number)? = value { number } else { nil } }
}

/// A set drawn in the thread: where it was first offered, and what it last looked like.
struct SceneSetEntry: Equatable, Identifiable {
    let set: SceneSet
    let anchorEventID: String
    let sequence: Int

    var id: String { "scene-set-\(set.id)" }

    /// Only the ideas are a question; every later phase is a status card and never holds the next ask. A typed reply
    /// closes ideas the creator walks away from.
    func askEntry(enabled: Set<AskKind>) -> AskFold.Entry {
        guard enabled.contains(.scene), set.phase == .ideas else { return AskFold.Entry(messageID: id) }
        return AskFold.Entry(messageID: id, asks: [.init(id: set.id, kind: .scene, closer: .confirmedReply)])
    }
}

enum SceneSetThread {
    /// One entry per `set_id`, in the order the sets were offered, each showing its newest event. A set whose newest
    /// event cannot be read is left out rather than shown from an older one.
    static func fold(_ events: [ThreadEvent]) -> [SceneSetEntry] {
        var order: [String] = []
        var anchors: [String: (event: String, sequence: Int)] = [:]
        var newest: [String: SceneSet?] = [:]
        for event in events.sorted(by: { ($0.sequence, $0.id) < ($1.sequence, $1.id) }) where event.eventType == "scene_set" {
            guard let id = event.payload?["set_id"]?.stringValue, !id.isEmpty else { continue }
            if anchors[id] == nil { anchors[id] = (event.id, event.sequence); order.append(id) }
            newest[id] = SceneSet.parse(event.payload)
        }
        return order.compactMap { id in
            guard let set = newest[id] ?? nil, let anchor = anchors[id] else { return nil }
            return SceneSetEntry(set: set, anchorEventID: anchor.event, sequence: anchor.sequence)
        }
    }
}

/// The creator's one answer (`POST .../scene-sets/{set_id}/pick`). Both lists empty is "not now".
struct ScenePickBody: Equatable, Encodable, Sendable {
    struct Pick: Equatable, Encodable, Sendable {
        let sceneID: String
        /// Only an edited idea carries one; the server makes an unedited pick from the idea's own words.
        let prompt: String?

        enum CodingKeys: String, CodingKey { case sceneID = "scene_id", prompt }

        func encode(to encoder: Encoder) throws {
            var container = encoder.container(keyedBy: CodingKeys.self)
            try container.encode(sceneID, forKey: .sceneID)
            try container.encodeIfPresent(prompt, forKey: .prompt)
        }
    }

    let picks: [Pick]
    let own: [String]
}

/// The pick being made on an open ideas card: which ideas are ticked, the edited words of any, the creator's own
/// prompts, and the one prompt open in the editor. The server takes at most `max_scenes` in all and a prompt of at
/// most 500 code points (after runs of whitespace become one space), so the field stops there rather than send more.
struct ScenePickDraft: Equatable {
    static let maxPromptLength = 500

    struct Own: Equatable, Identifiable {
        let id: UUID
        var prompt: String
        var isPicked: Bool
    }

    enum Target: Equatable { case idea(String), own(UUID), newOwn }

    struct Editor: Equatable {
        let target: Target
        var text: String
    }

    let maxScenes: Int
    private(set) var picked: Set<String> = []
    private(set) var edits: [String: String] = [:]
    private(set) var own: [Own] = []
    private(set) var editor: Editor?

    init(maxScenes: Int) { self.maxScenes = max(maxScenes, 1) }

    var count: Int { picked.count + own.filter(\.isPicked).count }
    var isFull: Bool { count >= maxScenes }
    var canSave: Bool {
        guard let editor else { return false }
        if case .idea = editor.target { return true }
        return !Self.clean(editor.text).isEmpty
    }

    func isPicked(_ id: String) -> Bool { picked.contains(id) }
    func isEdited(_ id: String) -> Bool { edits[id] != nil }
    func prompt(for scene: SceneSet.Scene) -> String { edits[scene.id] ?? scene.shows }

    mutating func toggle(idea id: String) {
        if picked.contains(id) { picked.remove(id) } else if !isFull { picked.insert(id) }
    }

    mutating func toggle(own id: UUID) {
        guard let index = own.firstIndex(where: { $0.id == id }) else { return }
        if own[index].isPicked || !isFull { own[index].isPicked.toggle() }
    }

    mutating func beginEdit(_ scene: SceneSet.Scene) { editor = Editor(target: .idea(scene.id), text: prompt(for: scene)) }

    /// `nil` starts a new own prompt, which only fits below the cap.
    mutating func beginOwn(_ id: UUID?) {
        if let id, let row = own.first(where: { $0.id == id }) {
            editor = Editor(target: .own(id), text: row.prompt)
        } else if id == nil, !isFull {
            editor = Editor(target: .newOwn, text: "")
        }
    }

    mutating func setText(_ text: String) { editor?.text = Self.capped(text) }

    /// What the server counts: code points, so an emoji with a skin tone counts two.
    static func length(_ text: String) -> Int { text.unicodeScalars.count }

    /// The longest start of `text` within the limit, cut between characters, never inside one.
    static func capped(_ text: String) -> String {
        var used = 0
        for index in text.indices {
            used += text[index].unicodeScalars.count
            if used > maxPromptLength { return String(text[..<index]) }
        }
        return text
    }

    mutating func cancelEdit() { editor = nil }

    /// An edit back to the idea's own words, or a blank one, is no edit. Editing an idea also ticks it when there is room.
    mutating func save(in set: SceneSet) {
        guard let editor, canSave else { return }
        let text = Self.clean(editor.text)
        switch editor.target {
        case .idea(let id):
            guard let scene = set.scenes.first(where: { $0.id == id }) else { break }
            edits[id] = text.isEmpty || text == Self.clean(scene.shows) ? nil : text
            if !isFull { picked.insert(id) }
        case .own(let id):
            if let index = own.firstIndex(where: { $0.id == id }) { own[index].prompt = text }
        case .newOwn:
            if !isFull { own.append(Own(id: UUID(), prompt: text, isPicked: true)) }
        }
        self.editor = nil
    }

    func body(for set: SceneSet) -> ScenePickBody {
        ScenePickBody(picks: set.scenes.filter { picked.contains($0.id) }.map { .init(sceneID: $0.id, prompt: edits[$0.id]) },
                      own: own.filter(\.isPicked).map(\.prompt))
    }

    private static func clean(_ text: String) -> String { text.split(whereSeparator: \.isWhitespace).joined(separator: " ") }
}

protocol SceneSetClient: Sendable {
    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet
    /// One call serves the first make, a repeat after a relaunch or while the scene is still in flight, and the retry of a
    /// failed, retryable scene.
    func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet
    func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet
}
