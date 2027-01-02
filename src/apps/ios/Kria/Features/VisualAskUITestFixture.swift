#if DEBUG
import Foundation

/// The offline server's picture change (`KRIA_CHAT_VISUAL_ASK=1`), with the answers and rules of `routes/visual_asks.py`:
/// the price must be the one the app read, one clip per ask, placed by the first read after it is finished.
/// `KRIA_CHAT_VISUAL_ASK_PRICE=1`: the price changes once, as she taps. `KRIA_CHAT_VISUAL_ASK_REQUEST`: her words.
/// `KRIA_CHAT_VISUAL_ASK_BAD=1`: the clip came out badly twice, so it waits for "Use anyway".
/// `KRIA_CHAT_VISUAL_ASK_GRAPHIC=1`: an animation on top instead. It is being made already, fails once and has no price.
enum VisualAskUITestFixture {
    fileprivate static var environment: [String: String] { ProcessInfo.processInfo.environment }
    static var isEnabled: Bool { environment["KRIA_CHAT_VISUAL_ASK"] == "1" }
    private static var isGraphic: Bool { environment["KRIA_CHAT_VISUAL_ASK_GRAPHIC"] == "1" }
    static let askID = "5b0f6f0e-7c1a-4d43-9b2e-8f2f6f1a7c11"
    static let bad = "Kria checked this clip twice and it still doesn’t show what you asked for."

    static func picture(_ name: String, _ type: String = "jpg") -> String { Bundle.main.url(forResource: name, withExtension: type)?.absoluteString ?? "" }

    static func offerIfVideoReady(thread: inout [String: Any], itemID: String) -> [String: Any]? {
        guard (thread["job"] as? [String: Any])?["status"] as? String == "ready" else { return nil }
        if isEnabled, thread["visual_ask_fixture"] == nil { thread["visual_ask_fixture"] = ["state": isGraphic ? "making" : "offered", "price": isGraphic ? "0" : "0.60", "polls": 0] }
        guard var ask = thread["visual_ask_fixture"] as? [String: Any], ask["posted"] == nil else { return nil }
        ask["posted"] = true
        thread["visual_ask_fixture"] = ask
        return ["v": 1, "item_id": itemID, "ask_id": askID]
    }

    static func respond(method: String, path: [String], body sent: [String: Any], features: String?, ask: inout [String: Any]) -> (Int, Any) {
        func refuse(_ code: String, _ message: String) -> (Int, Any) { (409, ["detail": ["code": code, "message": message]]) }
        guard (features ?? "").split(separator: ",").contains("clipEdits") else { return (426, ["detail": "Update Kria to continue"]) }
        guard path.first == askID else { return (404, ["detail": ["code": "ask_not_found", "message": "This request is no longer here."]]) }
        let state = ask["state"] as? String ?? "offered"
        switch (method, path.dropFirst().first) {
        case ("POST", "make"?):
            if environment["KRIA_CHAT_VISUAL_ASK_PRICE"] == "1", ask["price"] as? String == "0.60" { ask["price"] = "0.80" }
            guard sent["estimate_usd"] as? String == ask["price"] as? String else {
                return refuse("ask_changed", "The clip has changed. Check it and tap again.")
            }
            if state == "offered" || state == "failed" { ask["state"] = "making" }
        case ("POST", "place"?): if state == "removed" || state == "ready" { ask["state"] = "placed" }
        case ("DELETE", nil): if state == "placed" { ask["state"] = "removed" }
        case ("GET", nil):
            if state == "making" {
                let polls = (ask["polls"] as? Int ?? 0) + 1
                ask["polls"] = polls
                if isGraphic, polls == 2 {
                    ask["state"] = "failed"
                    return (200, view(ask))
                }
                if polls >= 2 { ask["state"] = environment["KRIA_CHAT_VISUAL_ASK_BAD"] == "1" ? "ready" : "placed" }
            }
        default: return (404, ["detail": "Not Found"])
        }
        return (200, view(ask))
    }

    private static func graphic(_ state: String) -> [String: Any] {
        ["ask_id": askID, "kind": "add_graphic", "request": environment["KRIA_CHAT_VISUAL_ASK_REQUEST"] ?? "A hand drawn sun in the corner",
         "start_s": 2.0, "covers_s": 3.0, "state": state, "code": state == "failed" ? "graphic_failed" : NSNull(),
         "message": state == "failed" ? "This animation could not be made. You can try again." : NSNull(),
         "slot_id": "slot-2", "shot": 2, "line": "", "still_url": picture("trulli-street")]
    }

    static func view(_ ask: [String: Any]) -> [String: Any] {
        let state = ask["state"] as? String ?? "offered"
        if isGraphic { return graphic(state) }
        let isMade = ["ready", "placed", "removed"].contains(state)
        return ["ask_id": askID, "kind": "change_clip", "request": ask["request"] ?? environment["KRIA_CHAT_VISUAL_ASK_REQUEST"] ?? "Make it snow in this shot",
                "start_s": ask["start_s"] ?? 2.0, "covers_s": 3.0, "seconds": 3, "estimate_usd": ask["price"] ?? "0.60", "state": state,
                "code": state == "ready" ? "ask_not_good" : NSNull(), "message": state == "ready" ? bad : NSNull(),
                "slot_id": "slot-\(ask["shot"] ?? 2)", "shot": ask["shot"] ?? 2, "line": ask["line"] ?? NSNull(), "still_url": picture("trulli-street"),
                "clip_url": isMade ? picture("featured-bosphorus", "mp4") : NSNull(), "poster_url": isMade ? picture("lisbon") : NSNull(), "trim_s": 0.0]
    }
}

/// One look for the whole video, offline (`KRIA_CHAT_VISUAL_LOOK=1`), with the answers and rules of `routes/visual_asks.py`. One
/// of its five clips fails the first time, so the second tap makes only that one.
enum VisualLookUITestFixture {
    static var isEnabled: Bool { VisualAskUITestFixture.environment["KRIA_CHAT_VISUAL_LOOK"] == "1" }
    static let lookID = "0d6f3a52-5a0e-4c1e-9f39-2f6f0a1b7c55"
    private static let shots = 5
    private static let pictures = ["trulli-street", "lisbon", "trulli-street", "lisbon", "trulli-street"]

    static func offerIfVideoReady(thread: inout [String: Any], itemID: String) -> [String: Any]? {
        guard isEnabled, (thread["job"] as? [String: Any])?["status"] as? String == "ready",
              thread["visual_look_fixture"] == nil else { return nil }
        thread["visual_look_fixture"] = ["state": "offered", "made": 0, "taps": 0]
        return ["v": 1, "item_id": itemID, "look_id": lookID]
    }

    static func respond(method: String, path: [String], body sent: [String: Any], features: String?, look: inout [String: Any]) -> (Int, Any) {
        guard (features ?? "").split(separator: ",").contains("visualLooks"), path.first == lookID else {
            return (404, ["detail": ["code": "ask_not_found", "message": "This request is no longer here."]])
        }
        let state = look["state"] as? String ?? "offered"
        var made = look["made"] as? Int ?? 0, taps = look["taps"] as? Int ?? 0
        switch (method, path.dropFirst().first) {
        case ("POST", "make"?):
            guard sent["estimate_usd"] as? String == price(made) else {
                return (409, ["detail": ["code": "ask_changed", "message": "The clip has changed. Check it and tap again."]])
            }
            taps += 1
            look["state"] = "making"
        case ("POST", "place"?): look["state"] = "placed"
        case ("DELETE", nil): look["state"] = "removed"
        case ("GET", nil):
            if state == "making" {
                made = min(made + 2, taps == 1 ? shots - 1 : shots)
                if made == (taps == 1 ? shots - 1 : shots) { look["state"] = "placed" }
            }
        default: return (404, ["detail": "Not Found"])
        }
        (look["made"], look["taps"]) = (made, taps)
        return (200, view(look["state"] as? String ?? state, made: made, taps: taps))
    }

    private static func price(_ made: Int) -> String { String(format: "%.2f", Double(shots - made) * 0.6) }

    private static func view(_ state: String, made: Int, taps: Int) -> [String: Any] {
        let asks: [[String: Any]] = (0..<shots).map { index in
            let isMade = index < made
            let own = isMade ? (state == "removed" ? "removed" : "placed") : state == "making" ? "making" : taps > 0 ? "failed" : "offered"
            return ["ask_id": "look-ask-\(index)", "kind": "change_clip", "request": "Make my video feel like this", "start_s": Double(index) * 2, "covers_s": 2.0,
                    "estimate_usd": "0.60", "state": own, "code": NSNull(), "message": NSNull(), "slot_id": "slot-\(index + 1)", "shot": index + 1,
                    "still_url": index < 3 ? VisualAskUITestFixture.picture(pictures[index]) : NSNull() as Any,
                    "poster_url": isMade ? VisualAskUITestFixture.picture("lisbon") : NSNull() as Any]
        }
        return ["look_id": lookID, "title": VisualAskUITestFixture.environment["KRIA_CHAT_VISUAL_LOOK_TITLE"] ?? "Late summer film", "request": "Make my video feel like this",
                "state": state, "shots": shots, "of": shots, "placed": state == "removed" ? 0 : made, "missing": shots - made,
                "estimate_usd": made < shots ? price(made) : NSNull() as Any, "asks": asks]
    }
}

/// Kria's own ideas, offline: in the chat (`KRIA_CHAT_VISUAL_IDEAS=1`, or `none` for a video without a good one) and in the
/// editor (`KRIA_EDITOR_VISUAL_IDEAS=1`, over `-ui-testing-editor-montage-layout`).
enum VisualIdeasUITestFixture {
    static var isInChat: Bool { ["1", "none"].contains(VisualAskUITestFixture.environment["KRIA_CHAT_VISUAL_IDEAS"]) }
    static var isInEditor: Bool { VisualAskUITestFixture.environment["KRIA_EDITOR_VISUAL_IDEAS"] == "1" }

    private static let all: [(title: String, line: String, why: String, picture: String)] = [
        ("The street in watercolour", "The white walls turn into loose watercolour while the people stay real.", "The bright walls give the paint room.", "trulli-street"),
        ("Petals over the roofs", "White petals drift slowly across the whole view.", "The sky here is calm and empty.", "lisbon"),
        ("A giant paper kite", "One tall paper kite floats above the houses.", "It gives your last shot something to remember.", "trulli-street"),
    ]

    static func idea(_ index: Int, slot: String, shot: Int, start: Double, wish: String? = nil) -> [String: Any] {
        let one = all[index % all.count]
        return ["id": wish.map { "wish-\($0)" } ?? "idea-\(index)", "title": wish ?? one.title, "line": wish ?? one.line, "why": wish == nil ? one.why : "",
                "slot_id": slot, "start_s": start, "shot": shot, "asked": false, "still_url": VisualAskUITestFixture.picture(one.picture)]
    }

    /// Drawn at the second read. The picture is another place, so a screenshot shows which one it is.
    static func preview(reads: Int) -> [String: Any] {
        ["state": reads == 0 ? "drawing" : "ready", "preview_url": reads == 0 ? NSNull() : VisualAskUITestFixture.picture("lisbon") as Any]
    }

    static func respond(path: [String], body: [String: Any], thread: inout [String: Any]) -> (Int, Any) {
        guard isInChat else { return (404, ["detail": "Not Found"]) }
        var gone = thread["visual_ideas_gone"] as? [String] ?? []
        let ideas = VisualAskUITestFixture.environment["KRIA_CHAT_VISUAL_IDEAS"] == "none" ? [] : (0..<3).map { idea($0, slot: "slot-\($0 + 1)", shot: $0 + 1, start: Double($0) * 2) }
        if path.count == 2, let id = path.first, let one = ideas.first(where: { $0["id"] as? String == id }) {
            if path[1] == "ask" {
                gone.append(id)
                thread["visual_ideas_gone"] = gone
                let ask: [String: Any] = ["state": "offered", "price": "0.60", "polls": 0, "request": one["title"] ?? "", "line": one["line"] ?? "",
                                          "shot": one["shot"] ?? 2, "start_s": one["start_s"] ?? 2.0]
                thread["visual_ask_fixture"] = ask
                return (200, VisualAskUITestFixture.view(ask))
            }
            if body["dismissed"] as? Bool == true { gone.append(id) } else { gone.removeAll { $0 == id } }
            thread["visual_ideas_gone"] = gone
        }
        let left = ideas.filter { !gone.contains($0["id"] as? String ?? "") }
        return (200, ["code": left.isEmpty ? "none" : "ok", "message": "", "ideas": left, "skipped": [] as [Any]])
    }

    @MainActor private static var server: EditorServer?
    @MainActor static func editorServer(_ session: NativeEditorSession) -> EditorServer? {
        guard isInEditor else { return nil }
        let clips = session.timelineClips.compactMap { clip in clip.slotID.map { (slot: $0, start: clip.start) } }
        guard !clips.isEmpty else { return nil }
        if let server { return server }
        let made = EditorServer(clips: clips)
        server = made
        return made
    }

    /// Ideas for the editor's own shots, and versions that are finished at the second read.
    final class EditorServer: VisualIdeasClient, VisualAskClient, VisualPreviewClient, @unchecked Sendable {
        private struct Version { let id: String, slot: String, title: String, line: String; var state: String; var polls = 0 }
        private let lock = NSLock()
        private let clips: [(slot: String, start: Double)]
        private var versions: [Version] = []
        private var gone: Set<String> = []
        private var wishes: [[String: Any]] = []
        private var previewReads: [String: Int] = [:]

        init(clips: [(slot: String, start: Double)]) { self.clips = clips }

        private func decode<T: Decodable>(_ body: Any) throws -> T { try JSONDecoder().decode(T.self, from: JSONSerialization.data(withJSONObject: body)) }

        private func index(_ slot: String?) -> Int { clips.firstIndex { $0.slot == slot } ?? 0 }

        private func answer(_ slot: String?) throws -> VisualIdeas {
            let places = slot.map { [index($0), index($0), index($0)] } ?? Array(clips.indices.prefix(3))
            let own = wishes.filter { slot == nil || $0["slot_id"] as? String == slot }
            let ideas = own + places.enumerated().map { offset, clip in
                VisualIdeasUITestFixture.idea(offset, slot: clips[clip].slot, shot: clip + 1, start: clips[clip].start)
            }
            return try decode(["code": "ok", "message": "", "ideas": ideas.filter { !gone.contains($0["id"] as? String ?? "") },
                               "skipped": slot == nil ? [["slot_id": clips[clips.count - 1].slot, "shot": clips.count]] : []])
        }

        private func view(_ version: Version) throws -> VisualAsk {
            let clip = index(version.slot), isMade = ["placed", "removed"].contains(version.state)
            return try decode(["ask_id": version.id, "kind": "change_clip", "request": version.title, "start_s": clips[clip].start, "covers_s": 2.0,
                               "estimate_usd": "0.60", "state": version.state, "code": NSNull(), "message": NSNull(), "slot_id": version.slot, "shot": clip + 1,
                               "line": version.line, "still_url": VisualAskUITestFixture.picture("trulli-street"),
                               "clip_url": isMade ? VisualAskUITestFixture.picture("featured-bosphorus", "mp4") : NSNull(),
                               "poster_url": isMade ? VisualAskUITestFixture.picture("lisbon") : NSNull()] as [String: Any])
        }

        private func change(_ id: String, _ work: (inout Version) -> Void) throws -> VisualAsk {
            try lock.withLock {
                guard let at = versions.firstIndex(where: { $0.id == id }) else { throw APIError.offline }
                work(&versions[at])
                if versions[at].state == "placed" {
                    for other in versions.indices where other != at && versions[other].slot == versions[at].slot && versions[other].state == "placed" { versions[other].state = "removed" }
                }
                return try view(versions[at])
            }
        }

        func visualIdeas(itemID: String, wish: String, another: Bool, slotID: String?) async throws -> VisualIdeas {
            try lock.withLock {
                if !wish.isEmpty { wishes.insert(VisualIdeasUITestFixture.idea(0, slot: slotID ?? clips[0].slot, shot: index(slotID) + 1, start: clips[index(slotID)].start, wish: wish), at: 0) }
                return try answer(slotID)
            }
        }
        func pickVisualIdea(itemID: String, ideaID: String) async throws -> VisualAsk {
            try lock.withLock {
                gone.insert(ideaID)
                let known = wishes + clips.indices.prefix(3).map { VisualIdeasUITestFixture.idea($0, slot: clips[$0].slot, shot: $0 + 1, start: clips[$0].start) }
                let idea = known.first { $0["id"] as? String == ideaID } ?? known[0]
                let version = Version(id: UUID().uuidString.lowercased(), slot: idea["slot_id"] as? String ?? clips[0].slot,
                                      title: idea["title"] as? String ?? "", line: idea["line"] as? String ?? "", state: "offered")
                versions.append(version)
                return try view(version)
            }
        }
        func dismissVisualIdea(itemID: String, ideaID: String, dismissed: Bool) async throws -> VisualIdeas {
            try lock.withLock {
                if dismissed { gone.insert(ideaID) } else { gone.remove(ideaID) }
                return try answer(nil)
            }
        }
        /// The editor reads the video the server changed.
        @MainActor func show(in session: NativeEditorSession) {
            guard let file = Bundle.main.url(forResource: "featured-bosphorus", withExtension: "mp4") else { return }
            for version in lock.withLock({ versions.filter { $0.state == "placed" } }) {
                try? session.placeFixtureVersion(id: "visual-" + version.id, slotID: version.slot, file: file)
            }
        }

        func visualAsks(itemID: String) async throws -> [VisualAsk] { try lock.withLock { try versions.map(view) } }
        func visualAsk(itemID: String, askID: String) async throws -> VisualAsk {
            try change(askID) { if $0.state == "making" { $0.polls += 1; if $0.polls >= 2 { $0.state = "placed" } } }
        }
        func makeVisualAsk(itemID: String, askID: String, estimateUSD: String, withPreview: Bool) async throws -> VisualAsk { try change(askID) { if $0.state == "offered" { $0.state = "making" } } }
        func visualPreview(itemID: String, id: String) async throws -> VisualPreview {
            try lock.withLock {
                previewReads[id, default: -1] += 1
                return try decode(VisualIdeasUITestFixture.preview(reads: previewReads[id] ?? 0))
            }
        }
        func placeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try change(askID) { $0.state = "placed" } }
        func removeVisualAsk(itemID: String, askID: String) async throws -> VisualAsk { try change(askID) { $0.state = "removed" } }
    }
}
#endif
