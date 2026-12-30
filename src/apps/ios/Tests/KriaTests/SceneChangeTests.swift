import XCTest
@testable import Kria

/// KRI-1713: a made scene is changed from the chat or from the editor (Edit prompt, Try again, Edit words) and the
/// change taken back with Undo. The card id is the handle. Failure modes pinned here, written before the code:
///
/// - a `change` of an unknown kind or state drawing a half-read change, or taking the whole row down with it;
/// - a row that is not ready, or not placed, offered as a card to change;
/// - a double tap, or Try again while the previous change is in flight, sending a second change id;
/// - a change started while any make, change or undo of the set is in flight, including one the thread shows in
///   flight from another device or from a run before a relaunch (each of them writes the same draft);
/// - a repeat of a first request whose answer was lost sent as `{}` (the server answers 404) instead of the same id
///   and body, or an offline change giving up;
/// - a relaunch mid-change never finishing, or starting a new change instead of polling the one in flight with `{}`;
/// - a change fenced on a stale scene: Edit prompt and Try again name the row's scene now, Edit words the scene its
///   words were read from;
/// - a 409 drawn as a plain failure, or a 422 losing the word it is about or its reason;
/// - words an older scene cannot edit (`scene_outdated`) taking Edit prompt and Try again away too;
/// - Undo after a change taking the scene out instead of bringing the earlier scene back, or Undo with no change to
///   take back calling the change route; Undo while a change is in flight;
/// - a words field holding more than its word's limit, a character cut in half, or Save sending unchanged words;
/// - the open editor not reading the draft a change or an undo wrote;
/// - Edit prompt on a prompt that is already open rewriting it with the scene's original words (KRI-1812: a text size
///   change can hide the open edit, and tapping Edit prompt again must keep the unsaved words).
@MainActor
final class SceneChangeTests: XCTestCase {
    private func payload(_ rows: [[String: Any]], phase: String = "done") -> [String: JSONValue] {
        let body: [String: Any] = ["v": 1, "set_id": "s1", "phase": phase, "origin": "server", "request": "", "max_scenes": 4,
                                   "skipped": NSNull(), "scenes": rows, "scene_ids": []]
        return try! JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: body))
    }

    private func row(_ id: String, _ state: String, change: [String: Any]? = nil, undo: String? = nil, operation: String? = nil) -> [String: Any] {
        ["id": id, "title": "Title \(id)", "shows": "Shows \(id)", "mode": "cover", "quote": "q", "quote_start_s": 1.0,
         "quote_end_s": 2.0, "start_s": 1.0, "length_s": 3.0, "own": false, "prompt": "Prompt \(id)", "state": state,
         "operation_id": state == "ready" ? (operation ?? "op-\(id)") as Any : NSNull(),
         "placement_id": state == "ready" || state == "undone" ? "card-\(id)" as Any : NSNull(),
         "error_code": NSNull(), "retryable": false, "change": change as Any? ?? NSNull(), "undo_change_id": undo as Any? ?? NSNull()]
    }

    private func set(_ rows: [[String: Any]], phase: String = "done") -> SceneSet { SceneSet.parse(payload(rows, phase: phase))! }

    private func coordinator(_ client: FakeChangeClient, drafts: @escaping () -> Void = {}) -> SceneSetCoordinator {
        SceneSetCoordinator(client: client, threadID: UUID(), refresh: {}, draftChanged: drafts, retryDelay: .milliseconds(1))
    }

    private func editPrompt(_ coordinator: SceneSetCoordinator, card: String) {
        coordinator.beginPromptEdit(card: card)
        coordinator.setPrompt(card: card, "A new map")
        coordinator.savePrompt(card: card)
    }

    func testLibraryNamesEachSceneVersionInCreationOrder() {
        func scene(_ id: String, _ title: String) -> CreationVisual {
            CreationVisual(generatedScene: true, subject: title, id: id, kind: "video", status: "ready",
                           sourceFilename: "scene.mp4", displayURL: nil, previewURL: nil, retryable: nil)
        }
        let library = CreationVisuals(assets: [scene("1", "Formation"), scene("2", "Pressing"), scene("3", "Formation")],
                                      maxAssets: 12, occupiedAssets: 3)
        XCTAssertEqual(library.versionedAssets.map(\.displayName), ["Formation_v1", "Pressing_v1", "Formation_v2"])
    }

    func testAChangeIsReadAndAnUnreadableOneLeavesTheRowDrawn() throws {
        let parsed = set([
            row("a", "ready", change: ["id": "c1", "kind": "words", "state": "making", "prompt": "Prompt a", "error_code": NSNull()], undo: nil),
            row("b", "ready", change: ["id": "c2", "kind": "remix", "state": "making", "prompt": ""]),
            row("c", "ready", change: ["id": "c3", "kind": "again", "state": "ready", "prompt": "Prompt c"], undo: "c3"),
        ])
        XCTAssertEqual(parsed.scenes[0].change, SceneChange(id: "c1", kind: .words, state: .making, prompt: "Prompt a", errorCode: nil))
        XCTAssertNil(parsed.scenes[1].change, "a kind this build does not know is no change")
        XCTAssertEqual(parsed.scenes[1].state, .ready, "the row itself still draws")
        XCTAssertEqual(parsed.scenes[2].undoChangeID, "c3")
        XCTAssertEqual(parsed.scenes[2].operationID, "op-c")
        XCTAssertNil(parsed.scenes[0].undoChangeID, "nil: Undo takes the scene out")
    }

    func testOnlyAPlacedReadySceneIsACard() {
        let parsed = set([row("a", "ready"), row("b", "undone"), row("m", "making")], phase: "making")
        XCTAssertEqual(parsed.scene(card: "card-a")?.id, "a")
        XCTAssertNil(parsed.scene(card: "card-b"), "a scene taken out has no card to change")
        XCTAssertNil(parsed.scenes[2].cardID, "a scene still being made has no card yet")
    }

    func testTheChangeBodyEncodesTheRoutesShape() throws {
        func json(_ body: SceneChangeBody) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        }
        let prompt = try json(SceneChangeBody(operationID: "op", request: .prompt("A map")))
        XCTAssertEqual(prompt as NSDictionary, ["kind": "prompt", "operation_id": "op", "prompt": "A map"] as NSDictionary)
        let words = try json(SceneChangeBody(operationID: "op", request: .words([.init(key: "nodes.0.text", text: "Dörtlü")])))
        XCTAssertEqual(words as NSDictionary,
                       ["kind": "words", "operation_id": "op", "words": [["key": "nodes.0.text", "text": "Dörtlü"]]] as NSDictionary)
    }

    func testADoubleTapSendsOneChangeAndItsRepeatsSendTheSameIdAndBody() async throws {
        let client = FakeChangeClient()
        client.answers = [.making, .making, .ready]
        var drafts = 0
        let coordinator = coordinator(client) { drafts += 1 }
        coordinator.reconcile([set([row("a", "ready")])])
        editPrompt(coordinator, card: "card-a")
        editPrompt(coordinator, card: "card-a")
        XCTAssertTrue(coordinator.isChanging(card: "card-a"))
        XCTAssertFalse(coordinator.canChange(card: "card-a"), "the menu is closed while the change is made")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.count, 3, "polled until it settled")
        XCTAssertEqual(Set(client.changes.map(\.id)).count, 1, "one change id for the tap")
        XCTAssertTrue(client.changes.allSatisfy { $0.body == SceneChangeBody(operationID: "op-a", request: .prompt("A new map")) },
                      "every repeat names the change in full, so a lost first answer is never a 404")
        XCTAssertFalse(coordinator.isChanging(card: "card-a"))
        XCTAssertEqual(drafts, 1, "the open editor reads the draft the change wrote")
    }

    func testAnOfflineChangeKeepsTryingWithTheSameId() async {
        let client = FakeChangeClient()
        client.offline = 2
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready")])])
        editPrompt(coordinator, card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.count, 3)
        XCTAssertEqual(Set(client.changes.map(\.id)).count, 1)
        XCTAssertNil(coordinator.refusal(card: "card-a"))
    }

    func testNoChangeStartsWhileAnythingOfTheSetWritesTheDraft() async {
        let client = FakeChangeClient()
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready"), row("m", "making")], phase: "making")])
        XCTAssertFalse(coordinator.canChange(card: "card-a"), "a make of the set is in flight")
        editPrompt(coordinator, card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertTrue(client.changes.isEmpty)
        XCTAssertEqual(client.makes, ["s1/m"])

        let other = FakeChangeClient()
        let elsewhere = self.coordinator(other)
        let inFlight = set([row("a", "ready"), row("b", "ready", change: ["id": "far", "kind": "prompt", "state": "making", "prompt": "x"])])
        elsewhere.reconcile([inFlight])
        XCTAssertFalse(elsewhere.canChange(card: "card-a"), "another device is changing a scene of this set")
        XCTAssertFalse(elsewhere.canUndo(inFlight), "Undo would race it too")
        elsewhere.undo(set: "s1", scene: "a")
        editPrompt(elsewhere, card: "card-a")
        await elsewhere.waitForIdle()
        XCTAssertEqual(other.changes.map(\.id), ["far"], "only the change in flight is polled")
        XCTAssertTrue(other.undos.isEmpty)
    }

    func testARelaunchPollsTheChangeInFlightWithAnEmptyBodyOnce() async {
        let client = FakeChangeClient()
        client.answers = [.making, .ready]
        let relaunched = coordinator(client)
        let inFlight = set([row("a", "ready", change: ["id": "c1", "kind": "words", "state": "making", "prompt": "Prompt a"])])
        relaunched.reconcile([inFlight])
        relaunched.reconcile([inFlight])
        await relaunched.waitForIdle()
        XCTAssertEqual(client.changes.map(\.id), ["c1", "c1"], "polled until it settled, never a second change")
        XCTAssertTrue(client.changes.allSatisfy { $0.body == nil }, "a relaunch knows only the id: `{}`")
        relaunched.reconcile([inFlight])
        await relaunched.waitForIdle()
        XCTAssertEqual(client.changes.count, 2, "a stale event after it settled does not poll it again")
    }

    func testEditPromptIsFencedOnTheRowsSceneAndEditWordsOnTheScenesWordsWereReadFrom() async throws {
        let client = FakeChangeClient()
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready", operation: "op-now")])])
        coordinator.beginPromptEdit(card: "card-a")
        XCTAssertEqual(coordinator.promptEdits["card-a"], "Prompt a", "the editor opens on the scene's prompt")
        coordinator.setPrompt(card: "card-a", "   ")
        XCTAssertFalse(coordinator.canSavePrompt(card: "card-a"), "a blank prompt cannot be saved")
        coordinator.setPrompt(card: "card-a", "  A   stadium map ")
        coordinator.savePrompt(card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.first?.body, SceneChangeBody(operationID: "op-now", request: .prompt("A stadium map")))
        XCTAssertNil(coordinator.promptEdits["card-a"])

        coordinator.loadWords(card: "card-a")
        await coordinator.waitForIdle()
        guard case .loaded(let words)? = coordinator.words["card-a"] else { return XCTFail("words load") }
        var draft = SceneWordsDraft(words)
        draft.set("nodes.1.items.0", "Back three")
        coordinator.saveWords(card: "card-a", draft)
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.last?.body, SceneChangeBody(operationID: "op-read", request: .words([.init(key: "nodes.1.items.0", text: "Back three")])),
                       "only the changed word, fenced on the scene the words came from")
    }

    func testOpeningAnAlreadyOpenPromptKeepsTheUnsavedWords() {
        let coordinator = coordinator(FakeChangeClient())
        coordinator.reconcile([set([row("a", "ready")])])
        coordinator.beginPromptEdit(card: "card-a")
        coordinator.setPrompt(card: "card-a", "A stadium map")
        coordinator.beginPromptEdit(card: "card-a")
        XCTAssertEqual(coordinator.promptEdits["card-a"], "A stadium map",
                       "Edit prompt on a prompt that is already open keeps the unsaved words")
    }

    func testAPromptSavedWhileAnotherSceneOfTheSetChangesStaysOpenAndSendsNothing() async {
        let client = FakeChangeClient()
        client.answers = [.making, .ready]
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready"), row("b", "ready")])])
        coordinator.beginPromptEdit(card: "card-a")
        coordinator.setPrompt(card: "card-a", "A stadium map")
        editPrompt(coordinator, card: "card-b")
        XCTAssertFalse(coordinator.canSavePrompt(card: "card-a"), "Save waits while the set writes its draft")
        coordinator.savePrompt(card: "card-a")
        XCTAssertEqual(coordinator.promptEdits["card-a"], "A stadium map", "her words are kept, not dropped")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.map(\.card), ["card-b", "card-b"], "nothing was sent for the open prompt")
    }

    func testA409IsAConflictAndA422KeepsTheWordAndItsReason() async {
        let client = FakeChangeClient()
        client.failure = APIError.conflict(detail: ConflictDetail("This scene is still changing"))
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready")])])
        editPrompt(coordinator, card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertEqual(coordinator.refusal(card: "card-a"), .conflict)
        XCTAssertEqual(client.changes.count, 1, "a refusal is not repeated")

        client.failure = APIError.requestFailed(status: 422, detail: RequestFailureDetail(nil, object: [
            "code": .string("text_overflow"), "message": .string("“Dörtlü savunmadan üçlüye” yerine sığmıyor. Daha kısa kelimeler kullan."),
            "key": .string("nodes.0.text")]))
        let words = SceneWords(cardID: "card-a", operationID: "op-a", words: [.init(key: "nodes.0.text", text: "Big title", maxChars: 24)])
        var draft = SceneWordsDraft(words)
        draft.set("nodes.0.text", "Dörtlü savunmadan üçlüye")
        coordinator.saveWords(card: "card-a", draft)
        XCTAssertTrue(coordinator.isSubmitting(card: "card-a"))
        await coordinator.waitForIdle()
        XCTAssertFalse(coordinator.isSubmitting(card: "card-a"))
        XCTAssertEqual(coordinator.refusal(card: "card-a"),
                       .words(key: "nodes.0.text", message: "“Dörtlü savunmadan üçlüye” yerine sığmıyor. Daha kısa kelimeler kullan."))
        XCTAssertTrue(coordinator.canChange(card: "card-a"), "the creator can fix the word and send again")
    }

    func testOutdatedWordsSayWhyAndLeaveEditPromptAndTryAgain() async {
        let client = FakeChangeClient()
        client.wordsFailure = APIError.conflict(detail: ConflictDetail("This scene was made by an older version of Kria", code: "scene_outdated"))
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready")])])
        coordinator.loadWords(card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertEqual(coordinator.words["card-a"], .outdated(String(localized: "This scene was made by an older version of Kria. You can edit its prompt.")))
        XCTAssertTrue(coordinator.canChange(card: "card-a"))
        editPrompt(coordinator, card: "card-a")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.changes.map(\.body?.request), [.prompt("A new map")])
    }

    func testUndoBringsTheEarlierSceneBackOnlyWhenTheRowNamesAChange() async {
        let client = FakeChangeClient()
        var drafts = 0
        let coordinator = coordinator(client) { drafts += 1 }
        let both = set([row("a", "ready", change: ["id": "c1", "kind": "again", "state": "ready", "prompt": "p"], undo: "c1"),
                        row("b", "ready")])
        coordinator.reconcile([both])
        coordinator.undo(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        coordinator.reconcile([both])
        coordinator.undo(set: "s1", scene: "b")
        await coordinator.waitForIdle()
        XCTAssertEqual(client.undoChanges, ["card-a/c1"], "Undo after a change takes back that change")
        XCTAssertEqual(client.undos, ["s1/b"], "a scene with no change to take back is taken out")
        XCTAssertEqual(drafts, 2, "the open editor reads both drafts")
    }

    func testAnUndoOfAChangeTheCardNoLongerHoldsSaysSo() async {
        let client = FakeChangeClient()
        client.undoChangeFailure = APIError.conflict(detail: ConflictDetail(nil, code: "scene_gone"))
        let coordinator = coordinator(client)
        coordinator.reconcile([set([row("a", "ready", change: ["id": "c1", "kind": "again", "state": "ready", "prompt": "p"], undo: "c1")])])
        coordinator.undo(set: "s1", scene: "a")
        await coordinator.waitForIdle()
        XCTAssertEqual(coordinator.undoFailure(set: "s1", scene: "a"), SceneChange.reason("scene_gone"))
        XCTAssertNotEqual(SceneChange.reason("scene_gone"), SceneChange.reason(nil), "it names why, not a generic failure")
    }

    func testAWordsFieldStopsAtItsLimitAndSaveSendsOnlyChangedWords() {
        let words = SceneWords(cardID: "c", operationID: "op", words: [
            .init(key: "a", text: "Back four", maxChars: 7), .init(key: "b", text: "Front", maxChars: 14)])
        var draft = SceneWordsDraft(words)
        XCTAssertTrue(draft.changed.isEmpty, "nothing to send before an edit")
        draft.set("a", "Kadın 👩🏽 dört")
        XCTAssertEqual(draft.text("a"), "Kadın ", "a skin-toned emoji counts two code points and is never cut in half")
        draft.set("b", "Front")
        XCTAssertEqual(draft.changed, [.init(key: "a", text: "Kadın ")], "a word typed back to its own text is not sent")
        draft.set("unknown", "x")
        XCTAssertEqual(draft.changed.count, 1)
    }
}

private final class FakeChangeClient: SceneSetClient, @unchecked Sendable {
    enum Answer { case making, ready, failed }
    struct Change: Equatable { let card: String; let id: String; let body: SceneChangeBody? }
    private let lock = NSLock()
    private var recordedChanges: [Change] = []
    private var recordedMakes: [String] = []
    private var recordedUndos: [String] = []
    private var recordedUndoChanges: [String] = []
    var answers: [Answer] = []
    var offline = 0
    var failure: APIError?
    var wordsFailure: APIError?
    var undoChangeFailure: APIError?

    var changes: [Change] { lock.withLock { recordedChanges } }
    var makes: [String] { lock.withLock { recordedMakes } }
    var undos: [String] { lock.withLock { recordedUndos } }
    var undoChanges: [String] { lock.withLock { recordedUndoChanges } }

    private func answer(card: String, change: SceneChange?) -> SceneSet {
        SceneSet(id: "s1", phase: .done, maxScenes: 4, skipped: nil, scenes: [
            SceneSet.Scene(id: "a", title: "t", shows: "s", quote: "", quoteStart: nil, start: nil, length: nil, own: false, prompt: "p",
                           state: .ready, retryable: false, operationID: "op-next", placementID: card, change: change)])
    }

    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet { throw APIError.unsupported }

    func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
        lock.withLock { recordedMakes.append("\(setID)/\(sceneID)") }
        return SceneSet(id: setID, phase: .done, maxScenes: 4, skipped: nil, scenes: [])
    }

    func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet {
        lock.withLock { recordedUndos.append("\(setID)/\(sceneID)") }
        return SceneSet(id: setID, phase: .done, maxScenes: 4, skipped: nil, scenes: [])
    }

    func sceneWords(threadID: UUID, cardID: String) async throws -> SceneWords {
        if let wordsFailure { throw wordsFailure }
        return SceneWords(cardID: cardID, operationID: "op-read", words: [
            .init(key: "nodes.0.text", text: "Big title", maxChars: 24), .init(key: "nodes.1.items.0", text: "Back four", maxChars: 14)])
    }

    func changeScene(threadID: UUID, cardID: String, changeID: String, body: SceneChangeBody?) async throws -> SceneSet {
        lock.withLock { recordedChanges.append(Change(card: cardID, id: changeID, body: body)) }
        try? await Task.sleep(for: .milliseconds(2))
        let next: (offline: Bool, failure: APIError?, answer: Answer) = lock.withLock {
            if offline > 0 { offline -= 1; return (true, nil, .ready) }
            if let failure { return (false, failure, .ready) }
            return (false, nil, answers.isEmpty ? .ready : answers.removeFirst())
        }
        if next.offline { throw APIError.offline }
        if let failure = next.failure { throw failure }
        let state: SceneChange.State = next.answer == .making ? .making : (next.answer == .ready ? .ready : .failed)
        return answer(card: cardID, change: SceneChange(id: changeID, kind: .again, state: state, prompt: "p", errorCode: nil))
    }

    func undoSceneChange(threadID: UUID, cardID: String, changeID: String) async throws -> SceneSet {
        lock.withLock { recordedUndoChanges.append("\(cardID)/\(changeID)") }
        if let undoChangeFailure { throw undoChangeFailure }
        return answer(card: cardID, change: SceneChange(id: changeID, kind: .again, state: .undone, prompt: "p", errorCode: nil))
    }
}
