#if DEBUG
import Foundation

/// The offline server's scene sets (`KRIA_CHAT_SCENE_SETS=1`), in the shape of `scene_set.event_payload` and with the
/// route rules of `app/kria/scene_set.py`: one event per change, each the whole set; the same pick again answers the
/// stored set and a different one is a 409; a make repeated for a scene in flight polls it and pays nothing more.
/// Like the server, it opens one set (origin `server`) once the chat's video is ready.
///
/// Each make answers `making` once (the scene is in flight) and `ready` on the next request.
/// `KRIA_CHAT_SCENE_ECHO=1`: a scene's title says how many attempts were paid for and whether its prompt was edited, so a
///   UI test reads "no second charge" and "the edit arrived" off the screen.
/// `KRIA_CHAT_SCENE_FAIL=first`: the first picked scene's first attempt fails, retryable.
/// `KRIA_CHAT_SCENE_HOLD=1`: the last picked scene never settles (its operation stays in flight).
/// `KRIA_CHAT_SCENE_IDEAS=long`: long Turkish titles and a right-to-left quote.
///
/// A made scene is changed through its card (KRI-1713, the rules of `app/kria/scene_change.py`): a change answers
/// `making` once and settles on the next request, and Undo brings the earlier scene back. With `KRIA_CHAT_SCENE_ECHO=1` a
/// changed scene's title says the version it shows and how many change ids reached the server (`[v2] [sent 1]`).
/// `KRIA_CHAT_SCENE_CHANGE=hold`: a change never settles. `=elsewhere`: the first change of a scene finds one from
/// another device in flight (409); that one settles when polled. `=outdated`: the words cannot be read (409
/// `scene_outdated`). `=fail`: a change fails with `scene_limit_reached`.
/// Pictures (KRI-1714): `KRIA_CHAT_SCENE_PICTURES=<n>` offers each scene up to n pictures at $0.04 (`max_pictures`;
/// unset or 0 offers none, as the server does with its switch off). A pick's `pictures: true` agrees to the offer, never
/// more, and a made scene draws all n. With `KRIA_CHAT_SCENE_ECHO=1` and the offer variable set, a picked scene's title
/// says what the phone sent, `[pictures yes]` or `[pictures no]`, even where the offer is 0.
/// `KRIA_CHAT_SCENE_PICTURE_NOTE=<code>`: one picture of the first picked scene is missing for that `pictures_note`.
/// `KRIA_CHAT_SCENE_PLANNED=1` (KRI-1716): the set opens beside the render approval, before the video. A scene made before
///   the video waits for it (`waits_for_video`); with `KRIA_CHAT_SCENE_ECHO=1` every ask about a waiting scene is written to
///   the thread with `[asked n]` in its title, so a test sees the phone stop asking. Once the video is ready the server
///   places every waiting scene. `KRIA_CHAT_SCENE_FRAMES=<value>`: the first picked scene's `frames`.
/// Words are refused as the server refuses them, in the app's language: an empty word, one over its limit, and one
/// longer than two thirds of its limit (it does not fit its place).
enum SceneSetUITestFixture {
    private static var environment: [String: String] { ProcessInfo.processInfo.environment }
    private static let maxScenes = 4
    private static let maxPrompt = 500
    private static var maxPictures: Int { max(Int(environment["KRIA_CHAT_SCENE_PICTURES"] ?? "") ?? 0, 0) }

    static var isEnabled: Bool { environment["KRIA_CHAT_SCENE_SETS"] == "1" }
    private static var planned: Bool { environment["KRIA_CHAT_SCENE_PLANNED"] == "1" }
    private static func videoReady(_ thread: [String: Any]) -> Bool { (thread["job"] as? [String: Any])?["status"] as? String == "ready" }

    /// `KRIA_CHAT_SCENE_SEGMENT_IDEA=1`: the second idea pauses the video (`segment`, KRI-1737); otherwise every idea
    /// plays over it.
    private static var ideas: [(title: String, shows: String, quote: String, start: Double, length: Double, mode: String)] {
        if let idea = SceneChangeExportFixture.idea { return [idea] }
        let second = environment["KRIA_CHAT_SCENE_SEGMENT_IDEA"] == "1" ? "segment" : "cover"
        if environment["KRIA_CHAT_SCENE_IDEAS"] == "long" {
            return [
                ("İkinci yarıda dörtlü savunmadan üçlü savunmaya geçişin bütün hikâyesi", "Yeşil bir saha, on bir nokta 4-4-2'den 4-3-3'e kayıyor ve ortada büyük bir başlık beliriyor.", "ikinci yarıda dörtlü savunmayı bıraktık", 12, 4, "cover"),
                ("Topa sahip olma oranı yüzde altmış sekiz", "Büyük bir sayı sıfırdan altmış sekize sayıyor.", "الاستحواذ كان ثمانية وستين بالمئة", 31, 3, second),
                ("Maçı değiştiren üç şey", "Her biri söylendiğinde beliren üç satırlık bir liste.", "üç şey değişti", 44, 6, "cover"),
            ]
        }
        return [
            ("The 4-3-3 switch", "Eleven dots move from a 4-4-2 to a 4-3-3.", "a 4-3-3 after half-time", 12, 4, "cover"),
            ("68% of the ball", "A big number counts up to 68%.", "68 percent possession", 31, 3, second),
            ("Three things that changed", "A list, one line as you say each.", "three things changed", 44, 6, "cover"),
        ]
    }

    private static func clean(_ text: String) -> String { text.split(whereSeparator: \.isWhitespace).joined(separator: " ") }

    private static func phase(_ rec: [String: Any]) -> String {
        guard rec["answer"] != nil, !(rec["answer"] is NSNull) else { return "ideas" }
        return (rec["scenes"] as? [[String: Any]] ?? []).contains { $0["state"] as? String == "making" } ? "making" : "done"
    }

    private static func payload(_ setID: String, _ rec: [String: Any]) -> [String: Any] {
        let echo = environment["KRIA_CHAT_SCENE_ECHO"] == "1"
        let rows = (rec["scenes"] as? [[String: Any]] ?? []).map { row -> [String: Any] in
            var shown = row
            let changes = row["changes"] as? [[String: Any]] ?? []
            if echo, rec["answer"] != nil, !(rec["answer"] is NSNull), ["making", "ready", "failed", "undone"].contains(row["state"] as? String) {
                let edited = row["own"] as? Bool != true && row["prompt"] as? String != row["shows"] as? String
                shown["title"] = (row["title"] as? String ?? "") + " [paid \(row["paid"] as? Int ?? 0)]" + (edited ? " [edited]" : "")
                if !changes.isEmpty {
                    let version = 1 + changes.filter { $0["state"] as? String == "ready" }.count
                    shown["title"] = (shown["title"] as? String ?? "") + " [v\(version)] [sent \(row["sent"] as? Int ?? 0)]"
                }
                if let asked = row["asked"] as? Int { shown["title"] = (shown["title"] as? String ?? "") + " [asked \(asked)]" }
            }
            // `scene_set.undoable_change`: the newest change the card shows, while no other change is being made.
            let making = changes.contains { $0["state"] as? String == "making" }
            let undoable = making ? nil : changes.last { $0["state"] as? String == "ready" && $0["operation_id"] as? String == row["operation_id"] as? String }
            shown["change"] = changes.last.map { change -> [String: Any] in
                ["id": change["id"] ?? "", "kind": change["kind"] ?? "", "state": change["state"] ?? "", "prompt": change["prompt"] ?? "",
                 "error_code": change["error_code"] ?? NSNull()]
            } ?? NSNull()
            shown["undo_change_id"] = undoable?["id"] ?? NSNull()
            if echo, environment["KRIA_CHAT_SCENE_PICTURES"] != nil, rec["answer"] != nil, !(rec["answer"] is NSNull),
               row["state"] as? String != "passed" {
                shown["title"] = (shown["title"] as? String ?? "") + (rec["pictures_sent"] as? Bool == true ? " [pictures yes]" : " [pictures no]")
            }
            for key in ["paid", "attempt", "polls", "changes", "sent", "words", "asked"] { shown.removeValue(forKey: key) }
            return shown
        }
        return ["v": 1, "set_id": setID, "phase": phase(rec), "origin": rec["origin"] ?? "server", "request": "", "max_scenes": maxScenes, "skipped": rec["skipped"] ?? NSNull(),
                "max_pictures": maxPictures, "picture_price_usd": 0.04, "pictures_agreed": (rec["pictures"] as? Int ?? 0) > 0,
                "scenes": rows, "scene_ids": rows.filter { $0["state"] as? String == "ready" }.compactMap { $0["id"] }]
    }

    private static func row(id: String, title: String, shows: String, quote: String, start: Double?, length: Double?, own: Bool,
                            mode: String = "cover") -> [String: Any] {
        ["id": id, "title": title, "shows": shows, "mode": mode, "quote": quote,
         "quote_start_s": start.map { $0 as Any } ?? NSNull(), "quote_end_s": start.map { ($0 + 2) as Any } ?? NSNull(),
         "start_s": start.map { $0 as Any } ?? NSNull(), "length_s": length.map { $0 as Any } ?? NSNull(), "own": own,
         "prompt": shows, "state": own ? "making" : "idea", "operation_id": NSNull(), "placement_id": NSNull(), "error_code": NSNull(),
         "retryable": false, "pictures_made": 0, "pictures_note": NSNull(), "attempt": 0, "paid": 0, "polls": 0]
    }

    /// The ideas event the server writes once the chat's video is ready (planned: once its render approval waits and
    /// there is no video yet), or nil.
    static func openIfVideoReady(thread: inout [String: Any]) -> [String: Any]? {
        let approval = (thread["events"] as? [[String: Any]] ?? []).contains { $0["event_type"] as? String == "approval_requested" }
        let opens = planned ? approval && !videoReady(thread) : videoReady(thread)
        // The server open writes nothing on a Montage that takes scenes as clips: it has no ideas (KRI-1741).
        guard isEnabled, !SceneClipUITestFixture.isEnabled, thread["scene_fixture"] == nil, opens else { return nil }
        let setID = UUID().uuidString.lowercased()
        let rec: [String: Any] = ["answer": NSNull(), "scenes": ideas.map {
            row(id: UUID().uuidString.lowercased(), title: $0.title, shows: $0.shows, quote: $0.quote, start: $0.start, length: $0.length, own: false,
                mode: $0.mode)
        }]
        thread["scene_fixture"] = ["set_id": setID, "rec": rec]
        return payload(setID, rec)
    }

    /// `POST .../scene-sets` on a Montage (KRI-1741): a set with no rows for a build that names `sceneClips`, and the
    /// closed gate's 502 for any other.
    private static func open(body: [String: Any], features: String?, thread: inout [String: Any]) -> (Int, Any) {
        guard SceneClipUITestFixture.offersClips(features) else { return (502, ["detail": "Could not find scene ideas right now"]) }
        guard let setID = body["set_id"] as? String, UUID(uuidString: setID) != nil else { return (422, ["detail": "Invalid set_id"]) }
        if let fixture = thread["scene_fixture"] as? [String: Any], fixture["set_id"] as? String == setID,
           let rec = fixture["rec"] as? [String: Any] { return (200, payload(setID, rec)) }
        let rec: [String: Any] = ["answer": NSNull(), "scenes": [[String: Any]](), "origin": "creator", "skipped": "no_speech"]
        let value = payload(setID, rec), revision = (thread["revision"] as? Int ?? 0) + 1
        var events = thread["events"] as? [[String: Any]] ?? []
        events.append(["id": UUID().uuidString, "sequence": events.count, "revision": revision, "role": "assistant", "event_type": "scene_set",
                       "content": "", "payload": value, "created_at": "2026-12-01T10:00:00Z"])
        thread["scene_fixture"] = ["set_id": setID, "rec": rec]
        thread["events"] = events
        thread["revision"] = revision
        return (200, value)
    }

    /// `scene_set_open.settle_planned`: once the video is ready, every scene that waited for it is placed, or nil.
    static func settleIfVideoReady(thread: inout [String: Any]) -> [String: Any]? {
        guard isEnabled, planned, videoReady(thread), var fixture = thread["scene_fixture"] as? [String: Any],
              let setID = fixture["set_id"] as? String, var rec = fixture["rec"] as? [String: Any] else { return nil }
        var scenes = rec["scenes"] as? [[String: Any]] ?? []
        let waiting = scenes.indices.filter { scenes[$0]["waits_for_video"] as? Bool == true }
        guard !waiting.isEmpty else { return nil }
        for index in waiting {
            scenes[index]["state"] = "ready"
            scenes[index]["waits_for_video"] = false
            scenes[index]["placement_id"] = "placement-" + (scenes[index]["id"] as? String ?? "")
        }
        rec["scenes"] = scenes
        fixture["rec"] = rec
        thread["scene_fixture"] = fixture
        return payload(setID, rec)
    }

    /// Answers one scene-set route, or nil when `parts` is not one. Writes the event it publishes into `thread`.
    static func respond(method: String?, parts: [String], body: [String: Any], features: String?, thread: inout [String: Any]) -> (Int, Any)? {
        if isEnabled, method == "POST", parts.count == 3, parts[2] == "scene-sets" { return open(body: body, features: features, thread: &thread) }
        guard isEnabled, parts.count >= 4, ["scene-sets", "scene-cards"].contains(parts[2]) else { return nil }
        guard method == "POST" || parts[2] == "scene-cards" else { return nil }
        guard (features ?? "").split(separator: ",").contains("sceneSets") else { return (426, ["detail": "Update Kria to continue"]) }
        if parts[2] == "scene-cards" { return respondCard(method: method, parts: parts, body: body, thread: &thread) }
        guard var fixture = thread["scene_fixture"] as? [String: Any], let setID = fixture["set_id"] as? String, parts[3] == setID,
              var rec = fixture["rec"] as? [String: Any] else { return (404, ["detail": "Scene set not found"]) }
        var events = thread["events"] as? [[String: Any]] ?? []
        var revision = thread["revision"] as? Int ?? 0
        func publish(role: String = "assistant") -> [String: Any] {
            revision += 1
            let value = payload(setID, rec)
            events.append(["id": UUID().uuidString, "sequence": events.count, "revision": revision, "role": role, "event_type": "scene_set",
                           "content": "", "payload": value, "created_at": "2026-12-01T10:00:00Z"])
            return value
        }
        defer {
            fixture["rec"] = rec
            thread["scene_fixture"] = fixture
            thread["events"] = events
            thread["revision"] = revision
        }
        var scenes = rec["scenes"] as? [[String: Any]] ?? []

        if parts.count == 5, parts[4] == "pick" {
            let picks = body["picks"] as? [[String: Any]] ?? []
            let own = (body["own"] as? [String] ?? []).map(clean)
            let edits = picks.map { ($0["prompt"] as? String).map(clean) ?? "" }
            guard picks.count + own.count <= maxScenes, !own.contains(where: \.isEmpty),
                  !(own + edits).contains(where: { $0.unicodeScalars.count > maxPrompt }) else { return (422, ["detail": "Invalid pick"]) }
            // Like `ScenePickBody.normal_form`: `pictures` is part of the answer only when true.
            let sentPictures = body["pictures"] as? Bool == true
            var answer: [String: Any] = ["picks": zip(picks, edits).map { "\($0.0["scene_id"] as? String ?? "")=\($0.1)" }.sorted(), "own": own]
            if sentPictures { answer["pictures"] = true }
            if let stored = rec["answer"] as? [String: Any] {
                return NSDictionary(dictionary: stored).isEqual(to: answer) ? (200, payload(setID, rec)) : (409, ["detail": "This set was already answered"])
            }
            let ids = picks.compactMap { $0["scene_id"] as? String }
            guard Set(ids).count == picks.count else { return (422, ["detail": "A scene can be picked once"]) }
            let picked = Dictionary(uniqueKeysWithValues: zip(ids, edits))
            guard Set(picked.keys).isSubset(of: scenes.compactMap { $0["id"] as? String }) else { return (404, ["detail": "Scene not found"]) }
            for index in scenes.indices {
                guard let id = scenes[index]["id"] as? String else { continue }
                if let edit = picked[id] {
                    scenes[index]["state"] = "making"
                    scenes[index]["prompt"] = edit.isEmpty ? scenes[index]["shows"] : edit
                } else {
                    scenes[index]["state"] = "passed"
                }
            }
            for (index, prompt) in own.enumerated() {
                var mine = row(id: "own-\(setID)-\(index)", title: String(prompt.prefix(60)), shows: prompt, quote: "", start: nil, length: nil, own: true)
                mine["prompt"] = prompt
                scenes.append(mine)
            }
            rec["scenes"] = scenes
            rec["answer"] = answer
            // Her yes covers what the card showed, never more: a set opened with none offered stays none.
            rec["pictures"] = sentPictures ? maxPictures : 0
            rec["pictures_sent"] = sentPictures
            return (200, publish(role: "user"))
        }

        guard parts.count == 7, parts[4] == "scenes", let index = scenes.firstIndex(where: { $0["id"] as? String == parts[5] }) else {
            return (404, ["detail": "Scene not found"])
        }
        func update(_ change: (inout [String: Any]) -> Void) {
            change(&scenes[index])
            rec["scenes"] = scenes
        }
        let picked = scenes.indices.filter { ["making", "ready", "failed", "undone"].contains(scenes[$0]["state"] as? String) }
        switch (parts[6], scenes[index]["state"] as? String) {
        case ("make", "idea"), ("make", "passed"):
            return (409, ["detail": "Pick this scene first"])
        case ("make", "ready"), ("make", "undone"):
            return (200, payload(setID, rec))
        case ("make", "failed"):
            guard scenes[index]["retryable"] as? Bool == true else { return (409, ["detail": "This scene cannot be made again"]) }
            update {
                $0["state"] = "making"; $0["attempt"] = ($0["attempt"] as? Int ?? 0) + 1; $0["polls"] = 0
                $0["error_code"] = NSNull(); $0["retryable"] = false
            }
            _ = publish()
        case ("make", "making"):
            break
        case ("undo", "ready"):
            if SceneClipUITestFixture.isEnabled { SceneClipUITestFixture.remove(scenes[index]["placement_id"] as? String ?? "") }
            update { $0["state"] = "undone" }
            return (200, publish())
        case ("undo", "undone"):
            return (200, payload(setID, rec))
        case ("undo", _):
            return (409, ["detail": "Only a finished scene can be undone"])
        default:
            return (404, ["detail": "Fixture route missing"])
        }
        if scenes[index]["waits_for_video"] as? Bool == true {
            // Like `finish_make`, a waiting scene is written again only when something changed: here, each ask is echoed.
            guard environment["KRIA_CHAT_SCENE_ECHO"] == "1" else { return (200, payload(setID, rec)) }
            update { $0["asked"] = ($0["asked"] as? Int ?? 0) + 1 }
            return (200, publish())
        }
        let attempt = scenes[index]["attempt"] as? Int ?? 0
        let operation = "scene-op-\(scenes[index]["id"] as? String ?? "")-\(attempt)"
        let started = scenes[index]["operation_id"] as? String != operation
        update {
            $0["paid"] = max($0["paid"] as? Int ?? 0, attempt + 1)
            $0["polls"] = ($0["polls"] as? Int ?? 0) + 1
            $0["operation_id"] = operation
        }
        // Like `finish_make`, an operation still in flight is written to the thread once, when it starts.
        let held = environment["KRIA_CHAT_SCENE_HOLD"] == "1" && index == picked.last
        if held || scenes[index]["polls"] as? Int ?? 0 < 2 { return (200, started ? publish() : payload(setID, rec)) }
        if environment["KRIA_CHAT_SCENE_FAIL"] == "first", index == picked.first, attempt == 0 {
            update { $0["state"] = "failed"; $0["error_code"] = "provider_rejected"; $0["retryable"] = true }
        } else if SceneClipUITestFixture.isEnabled {
            let clip = SceneClipUITestFixture.place()
            update {
                $0["state"] = clip == nil ? "failed" : "ready"
                $0["error_code"] = clip == nil ? "placement_refused" as Any : NSNull()
                if let clip { $0["mode"] = "clip"; $0["placement_id"] = clip.id; $0["start_s"] = clip.start; $0["length_s"] = clip.length }
            }
        } else {
            // Like `scene_set_backend._pause_at`: a segment idea pauses the video only for a build naming `sceneSegments`.
            let pauses = scenes[index]["mode"] as? String == "segment" && (features ?? "").split(separator: ",").contains("sceneSegments")
            let pictures = rec["pictures"] as? Int ?? 0
            let note = index == picked.first && pictures > 0 ? environment["KRIA_CHAT_SCENE_PICTURE_NOTE"] : nil
            let waits = planned && !videoReady(thread)
            let frames = index == picked.first ? environment["KRIA_CHAT_SCENE_FRAMES"] : nil
            update {
                if waits {
                    $0["waits_for_video"] = true
                    $0["asked"] = 1
                } else {
                    $0["state"] = "ready"
                    $0["placement_id"] = pauses ? "scene-segment-" + ($0["id"] as? String ?? "")
                        : SceneChangeExportFixture.cardID ?? "placement-" + ($0["id"] as? String ?? "")
                }
                $0["frames"] = frames ?? NSNull()
                $0["pictures_made"] = note == nil ? pictures : pictures - 1
                $0["pictures_note"] = note ?? NSNull()
            }
        }
        return (200, publish())
    }

    // MARK: Changing a made scene (KRI-1713)

    private static var defaultWords: [[String: Any]] { [
        ["key": "nodes.0.text", "text": "The switch", "max_chars": 24],
        ["key": "nodes.1.items.0", "text": "Back four", "max_chars": 14],
        ["key": "nodes.1.items.1", "text": "Front three", "max_chars": 14],
    ] }

    private static var turkish: Bool { Locale.preferredLanguages.first?.hasPrefix("tr") == true }

    /// `scene_change.word_refusal`, in the app's language as the server answers in the thread's.
    private static func refusal(_ code: String, key: String, text: String = "", limit: Int = 0) -> (Int, Any) {
        let message: String = switch code {
        case "text_overflow": turkish ? "“\(text)” yerine sığmıyor. Daha kısa kelimeler kullan." : "“\(text)” doesn't fit in its place. Use shorter words."
        case "word_too_long": turkish ? "“\(text)” burada çok uzun. \(limit) karakterin altında tut." : "“\(text)” is too long here. Keep it under \(limit) characters."
        case "empty_words": turkish ? "Sahnedeki bir yazı boş olamaz." : "A word on the scene can't be empty."
        case "words_unchanged": turkish ? "Yazılar öncekiyle aynı." : "The words are the same as before."
        case "scene_outdated": turkish
            ? "Bu sahne Kria'nın eski bir sürümüyle yapıldı, bu yüzden yazıları düzenlenemiyor. Bunun yerine istemini düzenle ya da yeniden dene."
            : "This scene was made by an older version of Kria, so its words can't be edited. Edit its prompt or try again instead."
        default: turkish ? "Bu yazılar bu sahneye konamıyor." : "These words can't go on this scene."
        }
        return (code == "scene_outdated" ? 409 : 422, ["detail": ["code": code, "message": message, "key": key]])
    }

    /// The first refusal for `edits`, checked before anything is recorded (`scene_words.reword`). A word longer than two
    /// thirds of its limit stands in for one the renderer cannot fit in its box.
    private static func wordRefusal(_ edits: [[String: Any]], words: [[String: Any]]) -> (Int, Any)? {
        var changed = false
        for edit in edits {
            let key = edit["key"] as? String ?? "", text = edit["text"] as? String ?? ""
            guard let word = words.first(where: { $0["key"] as? String == key }), let limit = word["max_chars"] as? Int else {
                return refusal("unknown_word", key: key)
            }
            let value = text.trimmingCharacters(in: .whitespacesAndNewlines)
            let length = value.unicodeScalars.count
            if value.isEmpty && words.count == 1 { return refusal("empty_words", key: key) }
            if length > limit { return refusal("word_too_long", key: key, text: value, limit: limit) }
            if length * 3 > limit * 2 { return refusal("text_overflow", key: key, text: value) }
            if value != word["text"] as? String { changed = true }
        }
        return changed ? nil : refusal("words_unchanged", key: "")
    }

    private static func respondCard(method: String?, parts: [String], body: [String: Any], thread: inout [String: Any]) -> (Int, Any) {
        guard var fixture = thread["scene_fixture"] as? [String: Any], let setID = fixture["set_id"] as? String,
              var rec = fixture["rec"] as? [String: Any] else { return (404, ["detail": "Scene not found"]) }
        var scenes = rec["scenes"] as? [[String: Any]] ?? []
        let card = parts[3]
        func on(_ state: String) -> Int? { scenes.firstIndex { $0["placement_id"] as? String == card && $0["state"] as? String == state } }
        guard let index = on("ready") ?? on("undone") else { return (404, ["detail": "Scene not found"]) }
        var events = thread["events"] as? [[String: Any]] ?? []
        var revision = thread["revision"] as? Int ?? 0
        var row = scenes[index]
        var changes = row["changes"] as? [[String: Any]] ?? []
        let mode = environment["KRIA_CHAT_SCENE_CHANGE"]
        func save() {
            row["changes"] = changes
            scenes[index] = row
            rec["scenes"] = scenes
            fixture["rec"] = rec
            thread["scene_fixture"] = fixture
        }
        func publish() -> [String: Any] {
            save()
            revision += 1
            let value = payload(setID, rec)
            events.append(["id": UUID().uuidString, "sequence": events.count, "revision": revision, "role": "assistant", "event_type": "scene_set",
                           "content": "", "payload": value, "created_at": "2026-12-01T10:00:00Z"])
            thread["events"] = events
            thread["revision"] = revision
            return value
        }
        let words = row["words"] as? [[String: Any]] ?? SceneChangeExportFixture.words ?? defaultWords

        if parts.count == 5, parts[4] == "words", method == "GET" {
            if mode == "outdated" { return refusal("scene_outdated", key: "") }
            return (200, ["card_id": card, "operation_id": row["operation_id"] ?? NSNull(), "words": words])
        }
        guard method == "POST", parts.count >= 6, parts[4] == "changes" else { return (404, ["detail": "Fixture route missing"]) }
        let changeID = parts[5]
        let at = changes.firstIndex { $0["id"] as? String == changeID }

        if parts.count == 7, parts[6] == "undo" {
            guard let at else { return (404, ["detail": "Change not found"]) }
            if changes[at]["state"] as? String == "undone" { return (200, payload(setID, rec)) }
            guard row["state"] as? String == "ready" else { return (409, ["detail": ["code": "scene_gone", "message": "", "key": ""]]) }
            let newest = changes.lastIndex { $0["state"] as? String == "ready" && $0["operation_id"] as? String == row["operation_id"] as? String }
            guard !changes.contains(where: { $0["state"] as? String == "making" }), newest == at else {
                return (409, ["detail": "Only the newest change can be undone"])
            }
            changes[at]["state"] = "undone"
            row["operation_id"] = changes[at]["from_operation_id"] ?? NSNull()
            row["prompt"] = changes[at]["from_prompt"] ?? row["prompt"] ?? ""
            row["words"] = changes[at]["from_words"] ?? words
            return (200, publish())
        }
        guard parts.count == 6 else { return (404, ["detail": "Fixture route missing"]) }

        if let at {
            if !body.isEmpty, !NSDictionary(dictionary: body).isEqual(to: changes[at]["body"] as? [String: Any] ?? [:]) {
                return (409, ["detail": "This change was already sent with other details"])
            }
            guard changes[at]["state"] as? String == "making" else { return (200, payload(setID, rec)) }
            // A change is in flight for one answer; the next request finds it settled. One from another device takes a
            // second poll, so the phone shows it in flight.
            changes[at]["polls"] = (changes[at]["polls"] as? Int ?? 0) + 1
            if mode == "hold", changes[at]["by"] == nil { return (200, payload(setID, rec)) }
            if changes[at]["by"] as? String == "elsewhere", changes[at]["polls"] as? Int ?? 0 < 2 {
                save()
                return (200, payload(setID, rec))
            }
            if mode == "fail", changes[at]["by"] == nil {
                changes[at]["state"] = "failed"
                changes[at]["error_code"] = "scene_limit_reached"
                return (200, publish())
            }
            let operation = "scene-op-\(row["id"] as? String ?? "")-change-\(at + 1)"
            changes[at]["state"] = "ready"
            changes[at]["operation_id"] = operation
            SceneChangeExportFixture.settled(changes[at]["body"] as? [String: Any] ?? [:])
            row["operation_id"] = operation
            row["prompt"] = changes[at]["prompt"] ?? row["prompt"] ?? ""
            if let edits = changes[at]["edits"] as? [[String: Any]] {
                row["words"] = words.compactMap { word -> [String: Any]? in
                    guard let edit = edits.first(where: { $0["key"] as? String == word["key"] as? String }) else { return word }
                    var next = word
                    next["text"] = (edit["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    return next["text"] as? String == "" ? nil : next
                }
            }
            return (200, publish())
        }
        guard !body.isEmpty else { return (404, ["detail": "Change not found"]) }
        guard row["state"] as? String == "ready" else { return (409, ["detail": "Only a finished scene can be changed"]) }
        guard !changes.contains(where: { $0["state"] as? String == "making" }) else { return (409, ["detail": "This scene is still changing"]) }
        guard body["operation_id"] as? String == row["operation_id"] as? String else {
            return (409, ["detail": "This scene changed since you opened it"])
        }
        if mode == "elsewhere", !changes.contains(where: { $0["by"] as? String == "elsewhere" }) {
            changes.append(["id": "elsewhere-\(row["id"] as? String ?? "")", "kind": "again", "state": "making", "prompt": row["prompt"] ?? "",
                            "error_code": NSNull(), "by": "elsewhere", "body": [String: Any](), "operation_id": NSNull(),
                            "from_operation_id": row["operation_id"] ?? NSNull(), "from_prompt": row["prompt"] ?? "", "from_words": words])
            _ = publish()
            return (409, ["detail": "This scene is still changing"])
        }
        let kind = body["kind"] as? String ?? ""
        let edits = body["words"] as? [[String: Any]]
        if kind == "words", let refused = wordRefusal(edits ?? [], words: words) { return refused }
        if let refused = SceneChangeExportFixture.refusal(for: body) { return refused }
        var change: [String: Any] = ["id": changeID, "kind": kind, "state": "making",
                                     "prompt": kind == "prompt" ? body["prompt"] ?? "" : row["prompt"] ?? "", "error_code": NSNull(),
                                     "body": body, "operation_id": NSNull(), "from_operation_id": row["operation_id"] ?? NSNull(),
                                     "from_prompt": row["prompt"] ?? "", "from_words": words]
        if let edits { change["edits"] = edits }
        changes.append(change)
        row["sent"] = (row["sent"] as? Int ?? 0) + 1
        return (200, publish())
    }

    // MARK: The editor fixture's scene (KRI-1713)

    /// `KRIA_EDITOR_SCENE_CARD`: the editor fixture's media card `id` is a made scene of a set this stub holds in memory,
    /// so the editor's scene controls run against the same route rules as the chat's.
    static var editorCard: String? { isEnabled ? environment["KRIA_EDITOR_SCENE_CARD"] : nil }

    @MainActor static func editorCoordinator() -> SceneSetCoordinator? {
        guard let editorCard else { return nil }
        let client = EditorClient(card: editorCard)
        let coordinator = SceneSetCoordinator()
        coordinator.configure(client: client, threadID: UUID(), refresh: { [weak coordinator] in
            if let set = client.current() { coordinator?.reconcile([set]) }
        })
        if let set = client.current() { coordinator.reconcile([set]) }
        return coordinator
    }

    /// The routes of `respond`, called in process: the editor fixture has no chat transport.
    final class EditorClient: SceneSetClient, @unchecked Sendable {
        private let lock = NSLock()
        private var thread: [String: Any]

        init(card: String) {
            let setID = "editor-scene-set"
            var row = SceneSetUITestFixture.row(id: "editor-scene", title: "The 4-3-3 switch", shows: "Eleven dots move from a 4-4-2 to a 4-3-3.",
                                                quote: "a 4-3-3 after half-time", start: 1, length: 1, own: false)
            row["state"] = "ready"; row["placement_id"] = card; row["operation_id"] = "scene-op-editor-0"; row["paid"] = 1
            thread = ["scene_fixture": ["set_id": setID, "rec": ["answer": ["picks": ["editor-scene="], "own": [String]()], "scenes": [row]]],
                      "events": [[String: Any]](), "revision": 0]
        }

        func current() -> SceneSet? {
            lock.withLock {
                guard let fixture = thread["scene_fixture"] as? [String: Any], let setID = fixture["set_id"] as? String,
                      let rec = fixture["rec"] as? [String: Any] else { return nil }
                return Self.decode(SceneSetUITestFixture.payload(setID, rec)).flatMap(SceneSet.parse)
            }
        }

        private static func decode(_ value: Any) -> [String: JSONValue]? {
            guard let data = try? JSONSerialization.data(withJSONObject: value) else { return nil }
            return try? JSONDecoder().decode([String: JSONValue].self, from: data)
        }

        private func call(_ method: String, _ path: [String], _ body: [String: Any]) throws -> [String: JSONValue] {
            let (status, reply) = lock.withLock {
                SceneSetUITestFixture.respond(method: method, parts: ["creation-threads", "editor"] + path, body: body,
                                              features: "sceneSets", thread: &thread) ?? (404, ["detail": "Fixture route missing"])
            }
            let value = Self.decode(reply) ?? [:]
            guard (200..<300).contains(status) else {
                let detail = value["detail"]
                switch (status, detail) {
                case (409, .string(let message)?): throw APIError.conflict(detail: ConflictDetail(message))
                case (409, .object(let object)?):
                    throw APIError.conflict(detail: ConflictDetail(object["message"]?.stringValue, code: object["code"]?.stringValue))
                case (_, .object(let object)?): throw APIError.requestFailed(status: status, detail: RequestFailureDetail(nil, object: object))
                default: throw APIError.requestFailed(status: status)
                }
            }
            return value
        }

        private func set(_ value: [String: JSONValue]) throws -> SceneSet {
            guard let set = SceneSet.parse(value) else { throw APIError.invalidResponse }
            return set
        }

        func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet { throw APIError.unsupported }
        func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
            try set(call("POST", ["scene-sets", setID, "scenes", sceneID, "make"], [:]))
        }
        func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
            try set(call("POST", ["scene-sets", setID, "scenes", sceneID, "undo"], [:]))
        }
        func sceneWords(threadID: UUID, cardID: String) async throws -> SceneWords {
            let value = try call("GET", ["scene-cards", cardID, "words"], [:])
            return try JSONDecoder().decode(SceneWords.self, from: JSONEncoder().encode(value))
        }
        func changeScene(threadID: UUID, cardID: String, changeID: String, body: SceneChangeBody?) async throws -> SceneSet {
            let raw = try body.map { try JSONSerialization.jsonObject(with: JSONEncoder().encode($0)) as? [String: Any] ?? [:] } ?? [:]
            return try set(call("POST", ["scene-cards", cardID, "changes", changeID], raw))
        }
        func undoSceneChange(threadID: UUID, cardID: String, changeID: String) async throws -> SceneSet {
            try set(call("POST", ["scene-cards", cardID, "changes", changeID, "undo"], [:]))
        }
    }
}
#endif
