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
enum SceneSetUITestFixture {
    private static var environment: [String: String] { ProcessInfo.processInfo.environment }
    private static let maxScenes = 4
    private static let maxPrompt = 500

    static var isEnabled: Bool { environment["KRIA_CHAT_SCENE_SETS"] == "1" }

    private static var ideas: [(title: String, shows: String, quote: String, start: Double, length: Double)] {
        if environment["KRIA_CHAT_SCENE_IDEAS"] == "long" {
            return [
                ("İkinci yarıda dörtlü savunmadan üçlü savunmaya geçişin bütün hikâyesi", "Yeşil bir saha, on bir nokta 4-4-2'den 4-3-3'e kayıyor ve ortada büyük bir başlık beliriyor.", "ikinci yarıda dörtlü savunmayı bıraktık", 12, 4),
                ("Topa sahip olma oranı yüzde altmış sekiz", "Büyük bir sayı sıfırdan altmış sekize sayıyor.", "الاستحواذ كان ثمانية وستين بالمئة", 31, 3),
                ("Maçı değiştiren üç şey", "Her biri söylendiğinde beliren üç satırlık bir liste.", "üç şey değişti", 44, 6),
            ]
        }
        return [
            ("The 4-3-3 switch", "Eleven dots move from a 4-4-2 to a 4-3-3.", "a 4-3-3 after half-time", 12, 4),
            ("68% of the ball", "A big number counts up to 68%.", "68 percent possession", 31, 3),
            ("Three things that changed", "A list, one line as you say each.", "three things changed", 44, 6),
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
            if echo, rec["answer"] != nil, !(rec["answer"] is NSNull), ["making", "ready", "failed", "undone"].contains(row["state"] as? String) {
                let edited = row["own"] as? Bool != true && row["prompt"] as? String != row["shows"] as? String
                shown["title"] = (row["title"] as? String ?? "") + " [paid \(row["paid"] as? Int ?? 0)]" + (edited ? " [edited]" : "")
            }
            shown.removeValue(forKey: "paid"); shown.removeValue(forKey: "attempt"); shown.removeValue(forKey: "polls")
            return shown
        }
        return ["v": 1, "set_id": setID, "phase": phase(rec), "origin": "server", "request": "", "max_scenes": maxScenes, "skipped": NSNull(),
                "scenes": rows, "scene_ids": rows.filter { $0["state"] as? String == "ready" }.compactMap { $0["id"] }]
    }

    private static func row(id: String, title: String, shows: String, quote: String, start: Double?, length: Double?, own: Bool) -> [String: Any] {
        ["id": id, "title": title, "shows": shows, "mode": "cover", "quote": quote,
         "quote_start_s": start.map { $0 as Any } ?? NSNull(), "quote_end_s": start.map { ($0 + 2) as Any } ?? NSNull(),
         "start_s": start.map { $0 as Any } ?? NSNull(), "length_s": length.map { $0 as Any } ?? NSNull(), "own": own,
         "prompt": shows, "state": own ? "making" : "idea", "operation_id": NSNull(), "placement_id": NSNull(), "error_code": NSNull(),
         "retryable": false, "attempt": 0, "paid": 0, "polls": 0]
    }

    /// The ideas event the server writes once the chat's video is ready, or nil.
    static func openIfVideoReady(thread: inout [String: Any]) -> [String: Any]? {
        guard isEnabled, thread["scene_fixture"] == nil, (thread["job"] as? [String: Any])?["status"] as? String == "ready" else { return nil }
        let setID = UUID().uuidString.lowercased()
        let rec: [String: Any] = ["answer": NSNull(), "scenes": ideas.map {
            row(id: UUID().uuidString.lowercased(), title: $0.title, shows: $0.shows, quote: $0.quote, start: $0.start, length: $0.length, own: false)
        }]
        thread["scene_fixture"] = ["set_id": setID, "rec": rec]
        return payload(setID, rec)
    }

    /// Answers one scene-set route, or nil when `parts` is not one. Writes the event it publishes into `thread`.
    static func respond(method: String?, parts: [String], body: [String: Any], features: String?, thread: inout [String: Any]) -> (Int, Any)? {
        guard isEnabled, method == "POST", parts.count >= 4, parts[2] == "scene-sets" else { return nil }
        guard (features ?? "").split(separator: ",").contains("sceneSets") else { return (426, ["detail": "Update Kria to continue"]) }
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
            let answer = ["picks": zip(picks, edits).map { "\($0.0["scene_id"] as? String ?? "")=\($0.1)" }.sorted(), "own": own]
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
            update { $0["state"] = "undone" }
            return (200, publish())
        case ("undo", "undone"):
            return (200, payload(setID, rec))
        case ("undo", _):
            return (409, ["detail": "Only a finished scene can be undone"])
        default:
            return (404, ["detail": "Fixture route missing"])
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
        } else {
            update { $0["state"] = "ready"; $0["placement_id"] = "placement-\($0["id"] as? String ?? "")" }
        }
        return (200, publish())
    }
}
#endif
