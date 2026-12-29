#if DEBUG
import Foundation

/// The offline server's generated clips (`KRIA_CHAT_CUTAWAY=1`), with the answers and the rules of `routes/cutaways.py`:
/// a quote names the edit as it is, an approval of another quote is 409 `quote_changed`, the same approval again answers
/// the same clip, and a poll moves the version on. The chat's offer comes once the video is ready.
///
/// `KRIA_CHAT_CUTAWAY_HOLD=1`: a version stays in the making. `_STALE=1`: the edit changes once after the first quote.
/// `_FAIL=1`: the first version fails. `_STATE=<name>`: the first version ends in a state this app does not know.
/// `_REFUSE=1`: the first check is refused. `_REVIEW=1`: the first version is to be checked once it is shown.
/// `_JOKE=1` (KRI-1826): the offer is a joke idea, which has a price only once it is approved, and the clip has a cue sound.
/// More ideas can be asked for (`asked`); they get a price like the first and are never made here.
/// `_CAPABILITY=0`: the offer arrives but the account has no clips.
enum CutawayUITestFixture {
    private static var environment: [String: String] { ProcessInfo.processInfo.environment }
    private static func flag(_ name: String) -> Bool { environment["KRIA_CHAT_CUTAWAY_" + name] == "1" }

    static var isEnabled: Bool { environment["KRIA_CHAT_CUTAWAY"] == "1" }
    static var isAvailable: Bool { isEnabled && environment["KRIA_CHAT_CUTAWAY_CAPABILITY"] != "0" }
    static let cutawayID = "97c7e6d8-4959-539a-af9f-a603ca9e7cce"
    private static var quote: String { environment["KRIA_CHAT_CUTAWAY_QUOTE"] ?? "I scored 12 goals" }
    private static let ideaID = "2f0b7a52-6c0e-4c53-9d0b-0f3c1b9a7e11"
    static var eventType: String { flag("JOKE") ? CutawayOffer.ideaEventType : CutawayOffer.eventType }

    static func offerIfVideoReady(thread: inout [String: Any], itemID: String) -> [String: Any]? {
        guard isEnabled, thread["cutaway_fixture"] == nil, (thread["job"] as? [String: Any])?["status"] as? String == "ready" else { return nil }
        thread["cutaway_fixture"] = start()
        let offer: [String: Any] = ["v": 1, "item_id": itemID, "cutaway_id": cutawayID, "quote": quote, "said_at_s": 9.8]
        return flag("JOKE") ? offer.merging(["idea_id": ideaID]) { $1 } : offer
    }

    /// `edit` counts the changes of the edit; `takes` are the versions; `active` is the shown one's place in them.
    static func start(takes: [[String: Any]] = [], active: Int? = nil, review: Bool = false) -> [String: Any] {
        ["edit": 0, "takes": takes, "active": active as Any? ?? NSNull(), "undo": NSNull(), "approved": [String](), "review": review,
         "idea": ["object": "Grass brain", "action": "wobbles on a football", "status": takes.isEmpty ? "proposed" : "approved"]]
    }

    static func take(_ index: Int, _ state: String) -> [String: Any] {
        ["take_id": "take-\(index)", "state": state, "can_choose": state == "ready", "asset_id": state == "ready" ? "clip-\(index)" as Any : NSNull(),
         "code": NSNull(), "message": NSNull(), "created_at": "2026-12-19T10:44:5\(index % 10).000000Z"]
    }

    private static func body(_ clip: [String: Any]) -> [String: Any] {
        let takes = clip["takes"] as? [[String: Any]] ?? []
        let active = clip["active"] as? Int
        let idea = clip["idea"] as? [String: Any] ?? [:]
        let sound = clip["cue"] as? String
        let joke: [String: Any] = [
            "idea_id": ideaID, "object": idea["object"] ?? "", "action": idea["action"] ?? "", "shows": active == nil ? "speaker" : "clip",
            "reason": idea["status"] as? String == "rejected" ? "idea_rejected" as Any : NSNull(),
            "cue_id": sound == nil ? NSNull() : "cue-1" as Any, "cue_sound_effect_id": sound as Any? ?? NSNull(),
        ]
        return ["punchline": flag("JOKE") ? joke as Any : NSNull(), "cutaway": true, "cutaway_id": cutawayID, "quote": quote, "pending": takes.contains { $0["state"] as? String == "making" },
                "needs_review": clip["review"] as? Bool ?? false, "active_take_id": active.map { takes[$0]["take_id"] as Any } ?? NSNull(),
                "card_id": active == nil ? NSNull() : card as Any, "start_s": active == nil ? NSNull() : 8.8 as Any,
                "end_s": active == nil ? NSNull() : 10.8 as Any, "undo_change_id": clip["undo"] ?? NSNull(), "takes": takes]
    }

    private static func refuse(_ code: String, _ message: String) -> (Int, [String: Any]) { (409, ["detail": ["code": code, "message": message]]) }

    static func respond(method: String, path: [String], body sent: [String: Any], features: String?, clip: inout [String: Any]) -> (Int, Any) {
        guard (features ?? "").split(separator: ",").contains("generatedCutaways") else { return (426, ["detail": "Update Kria to continue"]) }
        var takes = clip["takes"] as? [[String: Any]] ?? []
        var edit = clip["edit"] as? Int ?? 0
        defer { clip["takes"] = takes; clip["edit"] = edit }
        func answer() -> (Int, Any) { clip["takes"] = takes; return (200, body(clip)) }
        func show(_ index: Int?) {
            clip["undo"] = "\((clip["active"] as? Int).map(String.init) ?? "none")"
            clip["active"] = index as Any? ?? NSNull()
            clip["review"] = false
            edit += 1
        }
        let digest = "digest-\(edit)-\(takes.count)"
        if flag("JOKE"), let answered = respondToJoke(method: method, path: path, body: sent, clip: &clip, edit: &edit) {
            return answered.0 == 200 && path.last == "cue" ? answer() : answered
        }
        switch (method, path.first, path.last) {
        case ("GET", nil, _):
            return (200, ["cutaways": takes.isEmpty ? [] : [body(clip)]])
        case ("POST", "quote"?, _):
            // Only the stale edit moves the clip: her answers to a joke idea change the edit too.
            let moved = flag("STALE") && edit > 0 && takes.isEmpty
            return (200, ["cutaway_id": cutawayID, "quote": quote, "said_at_s": 9.8, "digest": digest, "start_s": moved ? 5.8 : 8.8, "length_s": 2.0])
        case ("POST", nil, _), ("POST", _, "takes"?):
            var approved = clip["approved"] as? [String] ?? []
            let asked = sent["digest"] as? String ?? ""
            if approved.contains(asked) { return answer() }
            if flag("STALE"), takes.isEmpty, edit == 0 { edit = 1 }
            guard asked == "digest-\(edit)-\(takes.count)" else { return refuse("quote_changed", "The edit has changed. Check the words and try again.") }
            approved.append(asked)
            clip["approved"] = approved
            takes.append(take(takes.count, "making"))
            return answer()
        case ("POST", _, "poll"?):
            guard let index = takes.firstIndex(where: { $0["state"] as? String == "making" }) else { return answer() }
            if flag("REFUSE"), clip["refused"] == nil {
                clip["refused"] = true
                return refuse("not_now", "This clip can’t be read now.")
            }
            let polls = (clip["polls"] as? Int ?? 0) + 1
            clip["polls"] = polls
            guard polls >= 2, !flag("HOLD") else { return answer() }
            clip["polls"] = 0
            if index == 0, flag("FAIL") {
                takes[0] = take(0, "failed").merging(["code": "take_failed", "message": "This version could not be made. Try another one."]) { $1 }
            } else if index == 0, let state = environment["KRIA_CHAT_CUTAWAY_STATE"] {
                takes[0] = take(0, state).merging(["code": "later", "message": "Kria paused this version."]) { $1 }
            } else {
                takes[index] = take(index, "ready")
                show(index)
                if flag("REVIEW") { clip["review"] = true }
            }
            return answer()
        case ("POST", _, "choose"?):
            guard let index = takes.firstIndex(where: { $0["take_id"] as? String == path[2] }) else { return (404, ["detail": ["code": "not_found", "message": "Not found."]]) }
            if clip["active"] as? Int != index { show(index) } else { clip["review"] = false }
            return answer()
        case ("POST", _, "undo"?):
            let back = (clip["undo"] as? String).flatMap(Int.init)
            show(back)
            clip["undo"] = NSNull()
            return answer()
        default:
            return (404, ["detail": ["code": "not_found", "message": "Not found."]])
        }
    }

    /// The routes only a joke has, and the price an idea has only once it is approved. nil: the clip's own rules answer.
    private static func respondToJoke(method: String, path: [String], body sent: [String: Any], clip: inout [String: Any],
                                      edit: inout Int) -> (Int, Any)? {
        var idea = clip["idea"] as? [String: Any] ?? [:]
        var asked = clip["asked"] as? [[String: Any]] ?? []
        func refused(_ code: String, _ message: String) -> (Int, Any) { (409, ["detail": ["code": code, "message": message]]) }
        func shown() -> [String: Any] {
            idea.merging(["idea_id": ideaID, "cutaway_id": cutawayID, "quote": quote, "said_at_s": 9.8, "by": "kria", "basis": "pause"]) { $1 }
        }
        switch (method, path.first, path.last) {
        case ("GET", "ideas"?, _):
            return (200, ["ideas": [shown()] + asked])
        case ("POST", "ideas"?, "ideas"?):
            let words = sent["quote"] as? String ?? ""
            if words.contains("never said") { return refused("quote_not_found", "The video doesn’t say these words.") }
            if words == quote, sent["object"] == nil, sent["another"] == nil, idea["status"] as? String != "rejected" { return (200, shown()) }
            asked.append(["idea_id": "asked-\(asked.count)", "cutaway_id": "asked-clip-\(asked.count)", "quote": words, "said_at_s": 3.0,
                          "object": sent["object"] ?? "Tiny goalkeeper", "action": sent["action"] ?? "sleeps in the net",
                          "status": "proposed", "by": sent["object"] == nil ? "kria" : "creator", "basis": "pause"])
            clip["asked"] = asked
            return (200, asked[asked.count - 1])
        case (_, "ideas"?, let last?) where asked.contains { $0["idea_id"] as? String == path[1] }:
            guard let place = asked.firstIndex(where: { $0["idea_id"] as? String == path[1] }) else { return nil }
            if last == "approve" { asked[place]["status"] = "approved" }
            if last == "reject" { asked[place]["status"] = "rejected" }
            if method == "PATCH", let object = sent["object"], let action = sent["action"] {
                asked[place].merge(["object": object, "action": action, "status": "proposed"]) { $1 }
            }
            clip["asked"] = asked
            return (200, asked[place])
        case ("POST", "quote"?, _) where asked.contains { $0["idea_id"] as? String == sent["idea_id"] as? String }:
            guard let priced = asked.first(where: { $0["idea_id"] as? String == sent["idea_id"] as? String }) else { return nil }
            guard priced["status"] as? String == "approved" else { return refused("idea_not_approved", "Approve the joke idea first.") }
            return (200, ["cutaway_id": priced["cutaway_id"] ?? "", "quote": priced["quote"] ?? "", "said_at_s": 3.0, "digest": "digest-asked",
                          "start_s": 2.0, "length_s": 2.0])
        case (_, "ideas"?, let last?):
            if last == "approve" { idea["status"] = "approved" }
            if last == "reject" {
                idea["status"] = "rejected"
                clip["active"] = NSNull()
                clip["undo"] = NSNull()
            }
            if method == "PATCH", let object = sent["object"], let action = sent["action"] {
                (idea["object"], idea["action"], idea["status"]) = (object, action, "proposed")
            }
            clip["idea"] = idea
            edit += 1
            return (200, shown())
        case ("POST", _, "cue"?):
            guard clip["active"] is Int else { return refused("cue_needs_clip", "Put the joke clip in the video first, then add its sound.") }
            clip["cue"] = sent["sound_effect_id"] as? String as Any? ?? NSNull()
            return (200, [:] as [String: Any])
        case ("POST", "quote"?, _), ("POST", nil, _):
            guard sent["idea_id"] != nil || sent["cutaway_id"] != nil else { return (422, ["detail": "a joke clip is asked for by its idea"]) }
            if idea["status"] as? String == "approved" { return nil }
            return refused("idea_not_approved", "Approve the joke idea first.")
        default:
            return nil
        }
    }

    /// The creator has agreed to the generated-media notice; `GeneratedMediaConsentTests` holds the notice itself.
    struct Consented: GeneratedMediaConsentClient {
        private let agreed = GeneratedMediaConsentState(accepted: true, version: GeneratedMediaConsentCopy.version,
                                                        acceptedVersion: GeneratedMediaConsentCopy.version, acceptedAt: nil)
        func generatedMediaConsent(expectedOwner: String?) async throws -> GeneratedMediaConsentState { agreed }
        func acceptGeneratedMediaConsent(version: String, expectedOwner: String?) async throws -> GeneratedMediaConsentState { agreed }
    }

    // MARK: The editor fixture's clip

    /// `KRIA_EDITOR_CUTAWAY_CARD`: this card of the editor fixture is a clip with two versions, the second one shown and to be
    /// checked. Each version is a file of her Visuals, and the card shows the shown version's file.
    ///
    /// KRI-1888: like `routes/cutaways.py`, a move keeps where in its file the version it leaves starts (where the move says
    /// the editor shows it, else the draft's start) and brings a version back where it was kept. The draft's card then goes
    /// onto the editor (`showsCard`), as the real editor reads the draft again. `KRIA_GENERATED_MEDIA_PERSIST` keeps the
    /// clip and its draft card for a relaunch, which reopens the editor on that card (`savedEditorCard`).
    static var editorCardID: String? { environment["KRIA_EDITOR_CUTAWAY_CARD"] }
    private static var card: String { editorCardID ?? "card-1" }
    /// Where the fixture draft places the clip in its file (`NativeEditorUITestFixtures.sceneTrim`), and each file's length.
    private static let placedStartS = 0.5
    private static let versionLengthS = NativeEditorUITestFixtures.sceneTrimSceneS

    /// The second version is the fixture card's own scene; the others are files of their own.
    private static func editorPath(takeID: String) -> String {
        takeID == "take-1" ? NativeEditorUITestFixtures.sceneTrimScenePath : "users/fixture/plan/fixture/pool/scene-op/\(takeID).mp4"
    }

    private static func editorAsset(takeID: String) -> String { takeID == "take-1" ? "fixture-scene" : "fixture-\(takeID)" }

    /// Her Visuals hold the first version's file too, so the editor can say which version its card shows.
    static var editorVisuals: [CreationVisual] {
        guard editorCardID != nil else { return [] }
        return [CreationVisual(generatedScene: true, cutaway: false, id: editorAsset(takeID: "take-0"), kind: "video", status: "ready",
                               sourceFilename: "take-0.mp4", displayURL: nil, previewURL: nil, retryable: nil,
                               gcsPath: editorPath(takeID: "take-0"), durationS: versionLengthS)]
    }

    /// Set by the editor fixture: puts the draft's card (its file and where in it the card starts) on the editor.
    @MainActor static var showsCard: ((_ path: String, _ fromS: Double) -> Void)?

    private static var editorKey: String? { environment["KRIA_GENERATED_MEDIA_PERSIST"].map { "kria.cutaway-editor-fixture." + $0 } }

    private static var savedEditor: [String: Any]? {
        guard let editorKey, let data = UserDefaults.standard.data(forKey: editorKey) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    /// The card the clip's draft showed when the app was closed.
    static var savedEditorCard: (path: String, fromS: Double)? {
        guard let card = savedEditor?["card"] as? [String: Any], let path = card["path"] as? String,
              let fromS = card["from_s"] as? Double else { return nil }
        return (path, fromS)
    }

    @MainActor static func editorCoordinator() -> CutawayCoordinator? {
        guard editorCardID != nil else { return nil }
        let clips = CutawayCoordinator(retryDelay: .milliseconds(300))
        let client = EditorClient()
        clips.configure(client: client, itemID: "fixture", consent: { .granted }, draftChanged: { [client] in
            guard let card = client.draftCard else { return }
            await MainActor.run { showsCard?(card.path, card.fromS) }
        })
        Task { await clips.load() }
        return clips
    }

    /// The same routes, called in process: the editor fixture has no chat transport.
    private final class EditorClient: CutawayClient, @unchecked Sendable {
        private let lock = NSLock()
        private var clip: [String: Any]
        /// Where in its file each version starts again when it comes back.
        private var kept: [String: Double]
        /// Where in its file the draft's card starts.
        private var cardFromS: Double

        init() {
            let saved = savedEditor
            var first = take(0, "ready"), second = take(1, "ready")
            first["asset_id"] = editorAsset(takeID: "take-0")
            second["asset_id"] = editorAsset(takeID: "take-1")
            clip = saved?["clip"] as? [String: Any] ?? start(takes: [first, second], active: 1, review: true)
            kept = saved?["kept"] as? [String: Double] ?? [:]
            cardFromS = savedEditorCard?.fromS ?? placedStartS
        }

        var draftCard: (path: String, fromS: Double)? { lock.withLock { shownTake.map { (editorPath(takeID: $0), cardFromS) } } }

        private var shownTake: String? {
            guard let index = clip["active"] as? Int, let takes = clip["takes"] as? [[String: Any]], takes.indices.contains(index) else { return nil }
            return takes[index]["take_id"] as? String
        }

        private func call<T: Decodable>(_ method: String, _ path: [String], _ sent: [String: Any] = [:], leaving: CutawayLeaving? = nil) throws -> T {
            let (status, reply) = lock.withLock {
                let before = shownTake
                let answer = respond(method: method, path: path, body: sent, features: "generatedCutaways", clip: &clip)
                if let after = shownTake, after != before { moved(from: before, to: after, leaving: leaving) }
                save()
                return answer
            }
            guard status == 200 else {
                let detail = (reply as? [String: Any])?["detail"] as? [String: Any]
                guard let code = detail?["code"] as? String, let message = detail?["message"] as? String else { throw APIError.requestFailed(status: status) }
                throw CutawayProblem.refused(code: code, message: message)
            }
            return try JSONDecoder().decode(T.self, from: JSONSerialization.data(withJSONObject: reply))
        }

        /// `_leave` and `_starts_at` in `services/cutaways.py`.
        private func moved(from before: String?, to after: String, leaving: CutawayLeaving?) {
            if let before {
                let phone = leaving.flatMap { $0.takeID == before && $0.trimS < versionLengthS - 0.001 ? $0.trimS : nil }
                kept[before] = phone ?? cardFromS
            }
            cardFromS = kept[after] ?? placedStartS
        }

        private func save() {
            guard let editorKey else { return }
            var value: [String: Any] = ["clip": clip, "kept": kept]
            if let shownTake { value["card"] = ["path": editorPath(takeID: shownTake), "from_s": cardFromS] }
            if let data = try? JSONSerialization.data(withJSONObject: value) { UserDefaults.standard.set(data, forKey: editorKey) }
        }

        func cutaways(itemID: String) async throws -> [Cutaway] { (try call("GET", []) as CutawayList).cutaways }
        func quoteCutaway(itemID: String, _ ask: CutawayAsk) async throws -> CutawayQuote { 
            if case .joke(let ideaID) = ask { return try call("POST", ["quote"], ["idea_id": ideaID]) }
            return try call("POST", ["quote"], ["cutaway_id": cutawayID])
        }
        func jokeIdeas(itemID: String) async throws -> [JokeIdea] { (try call("GET", ["ideas"]) as JokeIdeaList).ideas }
        func askForJoke(itemID: String, _ request: JokeRequest) async throws -> JokeIdea {
            var sent: [String: Any] = ["quote": request.quote]
            if let own = request.own { (sent["object"], sent["action"]) = (own.object, own.action) }
            if request.another { sent["another"] = true }
            return try call("POST", ["ideas"], sent)
        }
        func changeJoke(itemID: String, ideaID: String, _ change: JokeChange) async throws -> JokeIdea {
            switch change {
            case .approve: try call("POST", ["ideas", ideaID, "approve"])
            case .reject: try call("POST", ["ideas", ideaID, "reject"])
            case .words(let object, let action): try call("PATCH", ["ideas", ideaID], ["object": object, "action": action])
            case .reaction(let second): try call("PATCH", ["ideas", ideaID], ["reaction_at_s": second])
            }
        }
        func setJokeCue(itemID: String, cutawayID: String, soundID: String?) async throws -> Cutaway {
            try call("POST", [cutawayID, "cue"], ["sound_effect_id": soundID as Any? ?? NSNull()])
        }
        func makeCutaway(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway { try call("POST", [], ["digest": quote.digest]) }
        func makeCutawayTake(itemID: String, _ quote: CutawayQuote) async throws -> Cutaway { try call("POST", [quote.cutawayID, "takes"], ["digest": quote.digest]) }
        func pollCutaway(itemID: String, cutawayID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
            try call("POST", [cutawayID, "poll"], leaving: leaving)
        }
        func chooseCutawayTake(itemID: String, cutawayID: String, takeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
            try call("POST", [cutawayID, "takes", takeID, "choose"], leaving: leaving)
        }
        func undoCutawayChange(itemID: String, cutawayID: String, changeID: String, leaving: CutawayLeaving?) async throws -> Cutaway {
            try call("POST", [cutawayID, "changes", changeID, "undo"], leaving: leaving)
        }
    }
}
#endif
