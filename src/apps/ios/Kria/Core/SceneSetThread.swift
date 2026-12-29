import Foundation

/// One scene set as the thread last showed it (`scene_set` event, v1, `docs/pipelines/scene-sets.md`). The server writes
/// the whole set on every change, so the newest event of a `set_id` is the set.
struct SceneSet: Equatable, Identifiable, Sendable {
    enum Phase: String, Sendable { case ideas, making, done }

    struct Scene: Equatable, Identifiable, Sendable {
        enum State: String, Sendable { case idea, passed, making, ready, failed, undone }
        /// KRI-1737: `cover` plays over her video; `segment` pauses it, so the video grows by the scene's length.
        /// KRI-1741: `clip` is a clip of its own in a Montage, which grows the video too.
        enum Mode: String, Sendable { case cover, segment, clip }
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
        /// The scene the row shows now. A change is fenced on it: one made since the phone read the row is a 409.
        var operationID: String? = nil
        /// The id of the scene's full-screen card in the draft once it is placed, the same card after every change.
        var placementID: String? = nil
        var change: SceneChange? = nil
        /// The change Undo takes back. Nil: Undo takes the scene out.
        var undoChangeID: String? = nil
        /// What Kria proposed. A made scene says how it was placed: a build or edit that cannot pause gets a cover.
        var mode: Mode = .cover
        /// KRI-1714: generated pictures the scene draws as it was first made; a later change does not update this or
        /// `picturesNote`.
        var picturesMade: Int = 0
        var picturesNote: PictureNote? = nil
        /// KRI-1716: a `making` row whose scene is made before the thread's first video. Nothing is left to make: the
        /// first render takes it and the server places it once the video exists.
        var waitsForVideo = false
        /// KRI-1732: what the frame check did to the scene the row shows. A value this build does not know reads as none.
        var frames: Frames? = nil
        /// Why a failed row's last attempt failed, as the server wrote it (`visuals_full`, KRI-1727). Nil when it is not failed.
        var errorCode: String? = nil

        enum Frames: String, Sendable { case pass, remade, fallback, unchecked }

        /// Why a picture the design asked for is missing. A value this build does not know reads as none.
        enum PictureNote: String, CaseIterable, Sendable {
            case refused = "picture_refused", budget = "picture_budget", failed = "picture_failed", off = "pictures_off"
        }

        var placedMode: Mode {
            // A clip's placement `scene-<asset>` reads like a planned cover's, so the server names it (KRI-1741).
            guard let placementID, mode != .clip else { return mode }
            return placementID.hasPrefix("scene-segment-") ? .segment : .cover
        }

        /// Only a failed scene whose reservation was released. `retryable: false` may already have been paid for.
        var canRetry: Bool { state == .failed && retryable }
        /// Made, with no video to go into yet: shown as made, and not asked about again until a video exists.
        var isWaitingForVideo: Bool { state == .making && waitsForVideo }
        /// Still being made: the phone keeps asking about it.
        var isBeingMade: Bool { state == .making && !waitsForVideo }
        /// The card a made scene is changed through, from the chat or from the editor. A clip of a Montage has none: the
        /// server refuses to change one, and Undo takes it out.
        var cardID: String? { state == .ready && operationID != nil && mode != .clip ? placementID : nil }
    }

    let id: String
    let phase: Phase
    let maxScenes: Int
    let skipped: String?
    let scenes: [Scene]
    /// KRI-1714: nil when the set offers none (`max_pictures: 0`, an older server) or names no price.
    var pictures: PictureOffer? = nil
    /// The pick agreed to `pictures`.
    var picturesAgreed = false

    /// Each picked scene may make up to `maxPictures` generated pictures at `priceUSD` each. The designer decides a
    /// scene's pictures only when it is made, so the card says "may".
    struct PictureOffer: Equatable, Sendable {
        let maxPictures: Int
        let priceUSD: Double

        static func parse(max: Double?, price: Double?) -> PictureOffer? {
            guard let max, max >= 1, let price, price >= 0 else { return nil }
            return PictureOffer(maxPictures: Int(max), priceUSD: price)
        }
    }

    var picked: [Scene] { scenes.filter { $0.state != .idea && $0.state != .passed } }
    /// Made scenes: in the edit, or waiting for the first video.
    var madeCount: Int { scenes.filter { $0.state == .ready || $0.isWaitingForVideo }.count }
    /// Some picked scene is still being made. A scene that waits for the video is made, so it does not count.
    var isMaking: Bool { scenes.contains(where: \.isBeingMade) }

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
                state: state, retryable: row["retryable"] == .bool(true),
                operationID: row["operation_id"]?.stringValue, placementID: row["placement_id"]?.stringValue,
                change: SceneChange.parse(row["change"]), undoChangeID: row["undo_change_id"]?.stringValue,
                mode: row["mode"]?.stringValue.flatMap(Scene.Mode.init(rawValue:)) ?? .cover,
                picturesMade: number(row["pictures_made"]).map { max(Int($0), 0) } ?? 0,
                picturesNote: row["pictures_note"]?.stringValue.flatMap(Scene.PictureNote.init(rawValue:)),
                waitsForVideo: row["waits_for_video"] == .bool(true),
                frames: row["frames"]?.stringValue.flatMap(Scene.Frames.init(rawValue:)),
                errorCode: row["error_code"]?.stringValue))
        }
        return SceneSet(id: id, phase: phase, maxScenes: number(payload["max_scenes"]).map(Int.init) ?? 4,
                        skipped: payload["skipped"]?.stringValue, scenes: scenes,
                        pictures: PictureOffer.parse(max: number(payload["max_pictures"]), price: number(payload["picture_price_usd"])),
                        picturesAgreed: payload["pictures_agreed"] == .bool(true))
    }

    /// The made scene shown in `cardID`.
    func scene(card cardID: String) -> Scene? { scenes.first { $0.cardID == cardID } }

    private static func number(_ value: JSONValue?) -> Double? { if case .number(let number)? = value { number } else { nil } }
}

/// The newest change of a made scene (KRI-1713): Edit prompt, Try again or Edit words. The row stays `ready` while it is
/// made, because the earlier scene is in the draft until the new one replaces it.
struct SceneChange: Equatable, Sendable {
    enum Kind: String, Sendable { case prompt, again, words }
    enum State: String, Sendable { case making, ready, failed, undone }
    let id: String
    let kind: Kind
    let state: State
    let prompt: String
    let errorCode: String?

    /// Nil for no change, or for one this build cannot read in full; the row itself still draws.
    static func parse(_ value: JSONValue?) -> SceneChange? {
        guard case .object(let change)? = value, let id = change["id"]?.stringValue, !id.isEmpty,
              let kind = change["kind"]?.stringValue.flatMap(Kind.init(rawValue:)),
              let state = change["state"]?.stringValue.flatMap(State.init(rawValue:)) else { return nil }
        return SceneChange(id: id, kind: kind, state: state, prompt: change["prompt"]?.stringValue ?? "",
                           errorCode: change["error_code"]?.stringValue)
    }

    /// Why a change did not land, for the code the server wrote on it.
    static func reason(_ code: String?) -> String {
        switch code {
        case "scene_limit_reached": String(localized: "You’ve made all the scenes you can today.")
        case "visuals_full": String(localized: "Your Visuals are full. Remove one, then try again.")
        case "budget_reached": String(localized: "Scenes are paused for now. Try again later.")
        case "scenes_unavailable": String(localized: "Scenes aren’t available right now.")
        case "scene_update_required": String(localized: "Update Kria to use transparent scenes.")
        case "scene_not_designed", "scene_frames_failed":
            String(localized: "Kria couldn’t apply the requested changes. Your original scene is still in place.")
        case "scene_gone": String(localized: "This scene is no longer in your video.")
        case "passage_gone": String(localized: "Nothing is said under this scene anymore.")
        case "placement_refused": String(localized: "The new version didn’t fit in your video.")
        default: String(localized: "Couldn’t make a new version.")
        }
    }
}

/// `POST .../scene-cards/{card_id}/changes/{change_id}`. The first request names the change in full, and sending it
/// again polls it; a relaunch that only knows the change id polls with `{}` instead (a nil body).
struct SceneChangeBody: Equatable, Encodable, Sendable {
    struct Word: Equatable, Encodable, Sendable {
        let key: String
        let text: String
    }

    enum Request: Equatable, Sendable {
        case prompt(String)
        /// Only the words the creator changed.
        case words([Word])
    }

    /// The scene the creator read: a scene changed since is a 409.
    let operationID: String
    let request: Request

    enum CodingKeys: String, CodingKey { case kind, operationID = "operation_id", prompt, words }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(operationID, forKey: .operationID)
        switch request {
        case .prompt(let prompt):
            try container.encode(SceneChange.Kind.prompt.rawValue, forKey: .kind)
            try container.encode(prompt, forKey: .prompt)
        case .words(let words):
            try container.encode(SceneChange.Kind.words.rawValue, forKey: .kind)
            try container.encode(words, forKey: .words)
        }
    }
}

/// `GET .../scene-cards/{card_id}/words`: the words the card's scene shows, each with the key a words change names and
/// the most characters it may hold.
struct SceneWords: Equatable, Decodable, Sendable {
    struct Word: Equatable, Decodable, Sendable, Identifiable {
        let key: String
        let text: String
        let maxChars: Int
        var id: String { key }

        enum CodingKeys: String, CodingKey { case key, text, maxChars = "max_chars" }
    }

    let cardID: String
    /// The scene these words belong to; a words change is fenced on it.
    let operationID: String
    let words: [Word]

    enum CodingKeys: String, CodingKey { case cardID = "card_id", operationID = "operation_id", words }
}

/// The words being edited in the Edit words sheet. Each field stops at its word's limit, counted in code points as the
/// server counts them, and Save sends only the words that changed.
struct SceneWordsDraft: Equatable {
    let words: SceneWords
    private(set) var texts: [String: String]

    init(_ words: SceneWords) {
        self.words = words
        texts = Dictionary(uniqueKeysWithValues: words.words.map { ($0.key, $0.text) })
    }

    func text(_ key: String) -> String { texts[key] ?? "" }

    mutating func set(_ key: String, _ text: String) {
        guard let word = words.words.first(where: { $0.key == key }) else { return }
        texts[key] = ScenePickDraft.capped(text, to: word.maxChars)
    }

    var changed: [SceneChangeBody.Word] {
        words.words.compactMap { word in
            let text = texts[word.key] ?? word.text
            return text == word.text ? nil : SceneChangeBody.Word(key: word.key, text: text)
        }
    }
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

/// The creator's one answer (`POST .../scene-sets/{set_id}/pick`). Both lists empty is "not now". `pictures` is her yes to
/// the set's pictures; like the server's stored answer it is written only when true, so every other pick keeps its shape.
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
    var pictures = false

    enum CodingKeys: String, CodingKey { case picks, own, pictures }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(picks, forKey: .picks)
        try container.encode(own, forKey: .own)
        if pictures { try container.encode(true, forKey: .pictures) }
    }
}

/// The pick being made on an open ideas card: which ideas are ticked, the edited words of any, the creator's own
/// prompts, the one prompt open in the editor, and the picture offer the card drew. The server takes at most
/// `max_scenes` in all and a prompt of at most 500 code points (after runs of whitespace become one space), so the
/// field stops there rather than send more.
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
    /// The picture notice this card drew before the pick. Only a pick whose set still offers exactly this agrees to
    /// pictures: a card that never drew it (a relaunch, a draft picked before it appeared) says no.
    private(set) var shownPictures: SceneSet.PictureOffer?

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

    /// The count under a prompt field from 400 code points (`420/500`), nil below. One rule for the chat's field and the
    /// sheet the largest text sizes edit in (KRI-1812).
    static func promptCount(_ text: String) -> String? {
        let used = length(text)
        return used >= 400 ? "\(used)/\(maxPromptLength)" : nil
    }

    /// The longest start of `text` within the limit, cut between characters, never inside one.
    static func capped(_ text: String, to limit: Int = maxPromptLength) -> String {
        var used = 0
        for index in text.indices {
            used += text[index].unicodeScalars.count
            if used > limit { return String(text[..<index]) }
        }
        return text
    }

    /// What of `replacement` a field may put in place of `range` (UTF-16, as UIKit gives it) of `current`: all of it while
    /// the text stays within `limit`, else the longest start that fits (KRI-1729). A text already past the limit can be
    /// shortened and edited, never lengthened. A range past the end takes nothing.
    static func fitting(_ replacement: String, replacing range: NSRange, in current: String, limit: Int = maxPromptLength) -> String {
        let utf16 = current as NSString
        guard range.location != NSNotFound, NSMaxRange(range) <= utf16.length else { return "" }
        let kept = length(current) - length(utf16.substring(with: range))
        return capped(replacement, to: max(limit, length(current)) - kept)
    }

    /// The prompt as the server stores it: every run of whitespace one space.
    static func clean(_ text: String) -> String { text.split(whereSeparator: \.isWhitespace).joined(separator: " ") }

    mutating func cancelEdit() { editor = nil }

    mutating func showedPictures(_ offer: SceneSet.PictureOffer) { shownPictures = offer }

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
                      own: own.filter(\.isPicked).map(\.prompt), pictures: set.pictures != nil && shownPictures == set.pictures)
    }
}

protocol SceneSetClient: Sendable {
    /// Opens a set the creator asked for; the same `setID` again returns the stored set.
    func openSceneSet(threadID: UUID, setID: String) async throws -> SceneSet
    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet
    /// One call serves the first make, a repeat after a relaunch or while the scene is still in flight, and the retry of a
    /// failed, retryable scene.
    func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet
    func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet
    /// A made scene is named by its card (KRI-1713), from the chat or from the editor.
    func sceneCardSource(threadID: UUID, cardID: String) async throws -> SceneSet
    func sceneWords(threadID: UUID, cardID: String) async throws -> SceneWords
    /// Starts the change, and every repeat of it polls it. A nil body polls a change this run did not start.
    func changeScene(threadID: UUID, cardID: String, changeID: String, body: SceneChangeBody?) async throws -> SceneSet
    func undoSceneChange(threadID: UUID, cardID: String, changeID: String) async throws -> SceneSet
}

extension SceneSetClient {
    func openSceneSet(threadID: UUID, setID: String) async throws -> SceneSet { throw APIError.unsupported }
    func sceneCardSource(threadID: UUID, cardID: String) async throws -> SceneSet { throw APIError.unsupported }
}

struct ScenePreviewRequest: Codable, Equatable {
    let itemID: String
    let clientEventID: UUID
    let prompt: String

    enum CodingKeys: String, CodingKey {
        case itemID = "item_id", clientEventID = "client_event_id", prompt
    }
}

struct ScenePreviewResult: Decodable, Sendable {
    enum State: String, Decodable { case making, ready, failed, unknown }
    let state: State
    let assetID: String?
    let errorCode: String?

    enum CodingKeys: String, CodingKey {
        case state, assetID = "asset_id", errorCode = "error_code"
    }
}
