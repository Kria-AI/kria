import XCTest
@testable import Kria

/// KRI-1932: the chat places a scene in its own edit of the video and says "Added". A Save the Editor sent before it had read that
/// edit made a new video without the scene, and left the chat's edit behind on the old one: the scene was in no video, and no
/// later read brought it back.
///
/// The rule: a Save names the newest chat edit the Editor has read. The server refuses it while a newer one waits; the Editor then
/// reads that edit, puts it under the creator's own and sends the Save again.
/// Failure modes, written before the code. In each, the Save used to leave the scene out:
/// 1. the read is late: Save is tapped first;
/// 2. the read failed: no connection when the scene was placed, and again when Save asks for it;
/// 3. the read arrives while the Save is on its way, and is put off;
/// 4. the scene is placed while the Save is on its way;
/// 5. the Editor could not read the chat's edit when it opened;
/// 6. the chat took an edit back, and the Editor still shows it: the Save would put it in;
/// 7. a newer version of the video was saved elsewhere as well;
/// 8. the retry of a render that did not start makes a new video too.
/// And what the rule must not break:
/// 9. the creator's own unsaved edits stay, with the scene in the video once, also after the project is opened again;
/// 10. nothing gets through: the Save is not sent as if nothing were missing, the edits stay, and Save works later;
/// 11. a drag or text being typed is not disturbed;
/// 12. an edit of the creator's that the chat's replaces stays one Undo away, so it is not saved over her head;
/// 13. a chat that keeps editing cannot keep the Save going round;
/// 14. with nothing unread there is one request and no extra read, and a scene the creator took out stays out;
/// 15. a server from before this, or a project from before the chat's own edits: a Save works as it did.
/// Added after the review of #2972, written before their fix:
/// 16. the chat cannot be read any more (switched off, the project started over or deleted): the Save passes for one of an old app,
///     which names nothing, and leaves the edit out. Also when the Editor knew that before Save was tapped;
/// 17. after that, the Editor never asks again: no Save goes through once the chat is back, or the scene is not in it;
/// 18. the chat's newest draft is of another cut of the video: the Save names nothing, and an edit waiting on this cut is left out.
/// And after its second review, for an open Editor whose chat moves on to another cut of the same video:
/// 19. the Editor takes the other cut over without the chat's edit in it, and still counts that edit as read: the next Save leaves
///     it out. Also when the creator has an edit of their own, and when the next read does not get through;
/// 20. the Editor cannot take the other cut over yet (text is being typed): that draft must not count as this cut's either;
/// 21. the Save itself finds out that the chat has moved on: nothing may be saved over an edit that nobody has seen.
/// Each of them also for a draft of another item with the same cut name, which nothing but the item tells apart.
/// And after Gatekeeper's review of the same PR, for case 12 when it is not the Save's own read that replaces the edit:
/// 22. the recovery read fails once, and while it waits to retry a background sync applies a chat edit that replaces one of
///     the creator's: the next recovery sync finds the draft already applied, and the Save must still wait for her;
/// 23. the same while the Save waits for a clip that is still being added, before it has sent anything;
/// 24. and it must not outlive that Save: the next tap sends the video as the creator sees it, replaced edit or not.
@MainActor
final class UnreadChatEditSaveTests: XCTestCase {
    private static let jobID = UUID(uuidString: "11111111-1111-1111-1111-111111111111")!

    /// The rules of the server's Save and draft, as `test_save_unread_chat_edit_postgres.py` holds them to.
    @MainActor private final class Server {
        var generation = 1
        var cards: [JSONValue]
        var title = "Opening"
        var revision = 1
        var draftCards: [JSONValue]?
        /// The generation the chat's draft was made on.
        var draftGeneration = 1
        var knowsTheRule = true
        var startsRenders = true
        var beforeAnswer: (() -> Void)?
        var commits: [EditorCommitRequest] = []
        let cut: String, item: String
        let api: EditorCommitSpy

        /// `api`: that of another cut of the same video. The chat is on this one from now on.
        init(cards: [JSONValue] = [], cut: String = "initial", item: String = "item", generation: Int = 1, revision: Int = 1,
             api shared: EditorCommitSpy? = nil) {
            self.cards = cards; self.cut = cut; self.item = item; self.generation = generation; self.revision = revision; draftGeneration = generation
            api = shared ?? EditorCommitSpy(draftSnapshot: Self.draft(1, 1, nil, cut: cut, item: item))
            api.commitHandler = { [unowned self] in try commit($0) }
            publish()
        }

        static func card(_ id: String, start: Double = 2.5) -> JSONValue {
            .object(["id": .string(id), "kind": .string("video"), "src_gcs_path": .string("users/a/\(id).mp4"), "start_s": .number(start),
                     "end_s": .number(start + 2), "clip_trim_start_s": .number(0), "display_mode": .string("fullscreen"),
                     "position": .string("custom"), "x_frac": .number(0.5), "y_frac": .number(0.5), "scale": .number(1), "z": .number(1)])
        }

        private static func draft(_ revision: Int, _ generation: Int, _ cards: [JSONValue]?, cut: String, item: String) -> DraftSnapshot {
            var payload: [String: JSONValue] = ["base_generation": .string("g\(generation)")]
            if let cards { payload["media_overlays"] = .array(cards) }
            return DraftSnapshot(draftID: "d\(revision)", itemID: item, variantKey: cut, draftRevision: revision, snapshotHash: "h", etag: "e",
                baseJobID: UnreadChatEditSaveTests.jobID.uuidString, baseGenerationID: "g\(generation)",
                snapshot: ["kind": .string("editor"), "editor_payload": .object(payload)], canUndo: true, createdAt: .now)
        }

        func publish() {
            api.draftSnapshot = Self.draft(revision, draftGeneration, draftCards, cut: cut, item: item)
            api.authoritativeVariant = [
                "variant_id": .string(cut), "render_generation_id": .string("g\(generation)"), "render_status": .string("ready"),
                "duration_s": .number(6), "output_url": .string("file:///tmp/kria-unread-chat-edit.mp4"),
                "resolved_archetype": .string("subtitled"), "media_overlays": .array(cards),
                "text_elements": .array([.object(["id": .string("title"), "text": .string(title), "start_s": .number(0), "end_s": .number(2)])]),
                "editor_capabilities": .object(["timeline": .bool(true), "text_elements": .bool(true), "media_overlays": .object(["editable": .bool(true)])]),
                "user_timeline": .object(["slots": .array([.object(["slot_id": .string("s1"), "clip_index": .number(0), "in_s": .number(0),
                    "duration_s": .number(6), "source_duration_s": .number(6), "removed": .bool(false)])])])]
        }

        /// The chat edits the cards of the video as it is now.
        func chatSets(_ rows: [JSONValue]) {
            revision += 1; draftGeneration = generation; draftCards = rows; publish()
        }

        func savedElsewhere() { generation += 1; publish() }

        func commit(_ request: EditorCommitRequest) throws -> EditorCommitResponse {
            commits.append(request)
            beforeAnswer?()
            guard request.baseGeneration == "g\(generation)" else {
                throw APIError.conflict(detail: ConflictDetail(nil, code: ConflictDetail.baselineConflictCode, recovery: "reload"))
            }
            let unread = switch request.chatDraft {
            case .omitted: false
            case .unread: draftCards != nil
            case .read(let seen): revision > seen
            }
            if knowsTheRule, draftGeneration == generation, unread {
                throw APIError.conflict(detail: ConflictDetail(nil, code: "chat_edit_unread", recovery: "none"))
            }
            if let rows = request.mediaOverlays { cards = rows }
            if let saved = request.textElements?.first?.objectValue?["text"]?.stringValue { title = saved }
            generation += 1; revision += 1; draftGeneration = generation; draftCards = nil
            publish()
            return EditorCommitResponse(ok: true, generation: "g\(generation)",
                sections: EditorCommitSections(textElements: request.textElements != nil, captionMeta: false, timeline: request.timelineSlots != nil, mix: false,
                                               mediaOverlays: request.mediaOverlays != nil),
                revisionNumber: nil, revisionHash: nil, expectedDuration: 6, draft: api.draftSnapshot, renderStarted: startsRenders)
        }

        var savedCards: [String] { cards.compactMap { $0.objectValue?["id"]?.stringValue } }
    }

    private func open(_ server: Server, runtime: Int = 2) async -> NativeEditorSession {
        let session = NativeEditorSession()
        await session.load(project: ProjectSummary(id: UUID(), title: "Project", status: .ready, updatedAt: .now, posterURL: nil, outputVariantID: server.cut,
            runtimeVersion: runtime, activeJobID: Self.jobID, activePlanItemID: server.item), api: server.api)
        session.refreshRetryDelays = [.milliseconds(30), .milliseconds(60)]
        XCTAssertEqual(session.loadState, .loaded)
        return session
    }

    /// The Editor is open, the creator has an edit of their own, and then the chat places a scene.
    private func opened(_ server: Server = Server(), placed: Bool = true) async -> (NativeEditorSession, Server) {
        let session = await open(server)
        session.updateTextContent(id: "title", content: "Mine")
        XCTAssertTrue(session.hasUnsavedChanges)
        if placed { server.chatSets(server.cards + [Server.card("scene")]) }
        return (session, server)
    }

    /// The video has both, and so does the project when it is opened again.
    private func assertSaved(_ session: NativeEditorSession, _ server: Server, cards: [String] = ["scene"], _ message: String = "",
                             file: StaticString = #filePath, line: UInt = #line) async {
        XCTAssertEqual(server.savedCards, cards, "the scene is in the video, once. \(message)", file: file, line: line)
        XCTAssertEqual(server.title, "Mine", "with the creator's own edit. \(message)", file: file, line: line)
        XCTAssertFalse(session.hasUnsavedChanges, message, file: file, line: line)
        for shown in [session, await open(server)] {
            XCTAssertEqual(shown.document.mediaOverlays.map(\.id), cards, message, file: file, line: line)
            XCTAssertEqual(shown.document.textElements.map(\.text), ["Mine"], message, file: file, line: line)
        }
    }

    private func assertNothingSaved(_ session: NativeEditorSession, _ server: Server, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(server.generation, 1, "no video without the scene", file: file, line: line)
        XCTAssertTrue(session.hasUnsavedChanges, file: file, line: line)
        XCTAssertEqual(session.document.textElements.map(\.text), ["Mine"], "the creator's edit is still here", file: file, line: line)
        guard case .failed = session.saveState else { return XCTFail("\(session.saveState)", file: file, line: line) }
    }

    private func settle(_ condition: () -> Bool) async -> Bool {
        for _ in 0..<500 where !condition() { try? await Task.sleep(for: .milliseconds(10)) }
        return condition()
    }

    // 1, 9
    func testASaveBeforeTheChatsEditIsReadHasIt() async {
        let (session, server) = await opened()
        await session.save()
        await assertSaved(session, server)
        XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1), .read(2)])
    }

    func testSaveAndExitWaitsForTheChatsEdit() async {
        let (session, server) = await opened()
        let exits = await session.saveForExit()
        XCTAssertTrue(exits)
        await assertSaved(session, server)
    }

    // 2
    func testAReadThatFailsOnceIsTriedAgain() async {
        let (session, server) = await opened()
        server.api.draftError = .offline
        await session.synchronizePromptRevision()
        let reads = server.api.draftCallCount
        let saving = Task { await session.save() }
        let asked = await settle { server.api.draftCallCount > reads && !server.commits.isEmpty }
        XCTAssertTrue(asked)
        server.api.draftError = nil
        await saving.value
        await assertSaved(session, server)
    }

    // 10
    func testWithNoReadGettingThroughNothingIsSaved() async {
        let (session, server) = await opened()
        server.api.draftError = .offline
        await session.save()
        assertNothingSaved(session, server)
        XCTAssertEqual(server.commits.count, 1)
        server.api.draftError = nil
        await session.save()
        await assertSaved(session, server, "once the connection is back")
    }

    // 3, 4
    func testAnEditThatArrivesDuringTheSaveIsInIt() async {
        for reads in [true, false] {
            let (session, server) = await opened(placed: false)
            server.api.suspendNextCommit = true
            let saving = Task { await session.save() }
            let held = await settle { server.api.commitIsSuspended }
            XCTAssertTrue(held)
            server.chatSets([Server.card("scene")])
            if reads { await session.synchronizePromptRevision() }
            server.api.resumeCommit()
            await saving.value
            await assertSaved(session, server, "the chat's read arrived meanwhile: \(reads)")
        }
    }

    // 5
    func testAnEditorThatOpenedWithoutTheChatsEditSavesWithIt() async {
        let server = Server()
        server.chatSets([Server.card("scene")])
        server.api.draftError = .offline
        let session = await open(server)
        session.refreshRetryTask?.cancel()
        session.updateTextContent(id: "title", content: "Mine")
        server.api.draftError = nil
        await session.save()
        await assertSaved(session, server)
        XCTAssertEqual(server.commits.map(\.chatDraft), [.unread, .read(2)])
    }

    // 6
    func testAnEditTheChatTookBackIsNotSaved() async {
        let (session, server) = await opened()
        await session.synchronizePromptRevision()
        XCTAssertEqual(session.document.mediaOverlays.map(\.id), ["scene"])
        server.chatSets([])
        await session.save()
        await assertSaved(session, server, cards: [])
    }

    // 7
    func testANewerVersionAndAnUnreadEditAreBothTakenIn() async {
        for lost in [false, true] {
            let (session, server) = await opened(placed: false)
            server.savedElsewhere()
            server.chatSets([Server.card("scene")])
            if lost {
                // The converge onto the newer version cannot read the chat's edit; the Save after it can.
                server.api.draftError = .offline
                server.beforeAnswer = { [unowned server] in if server.commits.count == 2 { server.api.draftError = nil } }
            }
            await session.save()
            await assertSaved(session, server, "the draft could not be read at first: \(lost)")
        }
    }

    // 8
    func testTheRetryOfARenderHasTheChatsEdit() async {
        let (session, server) = await opened(placed: false)
        server.startsRenders = false
        await session.save()
        XCTAssertTrue(session.hasPendingRenderRetry)
        server.startsRenders = true
        server.chatSets([Server.card("scene")])
        await session.retryRender()
        await assertSaved(session, server)
    }

    // 11
    func testADragIsWaitedFor() async {
        let (session, server) = await opened()
        server.api.suspendNextCommit = true
        let saving = Task { await session.save() }
        let held = await settle { server.api.commitIsSuspended }
        XCTAssertTrue(held)
        session.beginTransaction()
        server.api.resumeCommit()
        try? await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(server.generation, 1)
        XCTAssertTrue(session.document.mediaOverlays.isEmpty, "nothing changes under the finger")
        session.endTransaction()
        await saving.value
        await assertSaved(session, server)
    }

    /// The same card moved by the creator and by the chat; and a clip the creator cut shorter, which the editor never mixes
    /// with another's timed edits.
    private func openedWithAnEditTheChatReplaces(trims: Bool) async -> (NativeEditorSession, Server, edited: () -> Bool) {
        let server = Server(cards: [Server.card("own", start: 0)])
        let session = await open(server)
        let edited = { trims ? session.document.clips.first?.durationS == 5 : session.document.mediaOverlays.first?.startS == 1 }
        if trims { session.setClipTiming(clipID: "s1", durationS: 5) } else { session.setMediaOverlayTiming(id: "own", startS: 1, endS: 3) }
        XCTAssertTrue(edited())
        server.chatSets([Server.card("own", start: 3)])
        return (session, server, edited)
    }

    /// The Save stopped without a new video, and the creator sees what the chat replaced.
    private func assertWaitsForTheCreator(_ session: NativeEditorSession, _ server: Server, edited: () -> Bool, _ message: String = "",
                                          file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(server.generation, 1, "nothing is saved until the creator has seen it. \(message)", file: file, line: line)
        XCTAssertEqual(session.saveState, .idle, message, file: file, line: line)
        XCTAssertTrue(session.hasUnsavedChanges, message, file: file, line: line)
        XCTAssertEqual(session.document.mediaOverlays.first?.startS, 3, message, file: file, line: line)
        XCTAssertFalse(edited(), message, file: file, line: line)
        XCTAssertEqual(session.convergeNotice, String(localized: "Updated to the latest version. Some of your edits were replaced. Undo to restore them."),
                       message, file: file, line: line)
    }

    // 12
    func testAnEditTheChatReplacesIsNotSavedOverTheCreatorsHead() async {
        for trims in [false, true] {
            let (session, server, edited) = await openedWithAnEditTheChatReplaces(trims: trims)
            await session.save()
            assertWaitsForTheCreator(session, server, edited: edited)
            session.undo()
            XCTAssertTrue(edited(), "the creator's edit is one Undo away")
            await session.save()
            XCTAssertEqual(server.generation, 2)
            XCTAssertEqual(server.commits.count, 2)
        }
    }

    // 22
    func testAReplacementDuringAFailedRecoveryReadIsNotSavedOverTheCreatorsHead() async {
        // The same card moved by both; and a clip cut shorter, which the editor never mixes with another's timed edits.
        for trims in [false, true] {
            let what = "the creator trimmed a clip: \(trims)"
            let server = Server(cards: [Server.card("own", start: 0)])
            let session = await open(server)
            // Long enough that recovery is still waiting when the background sync applies the chat's edit.
            session.refreshRetryDelays = [.seconds(2), .seconds(2)]
            let edited = { trims ? session.document.clips.first?.durationS == 5 : session.document.mediaOverlays.first?.startS == 1 }
            if trims { session.setClipTiming(clipID: "s1", durationS: 5) } else { session.setMediaOverlayTiming(id: "own", startS: 1, endS: 3) }
            XCTAssertTrue(edited(), what)
            server.chatSets([Server.card("own", start: 3)])
            server.api.draftError = .offline
            let reads = server.api.draftCallCount
            let saving = Task { await session.save() }
            let recoveryReadFailed = await settle { !server.commits.isEmpty && server.api.draftCallCount > reads }
            XCTAssertTrue(recoveryReadFailed, "setup: the Save was refused and the recovery read failed, \(what)")
            XCTAssertEqual(session.saveState, .saving, "setup: recovery is still waiting to retry, \(what)")
            XCTAssertTrue(edited(), "setup: the creator's edit is still here, \(what)")
            session.refreshRetryTask?.cancel()
            server.api.draftError = nil
            await session.synchronizePromptRevision()
            XCTAssertEqual(session.document.mediaOverlays.first?.startS, 3, "the background sync applied the chat's edit, \(what)")
            XCTAssertFalse(edited(), "and replaced the creator's, \(what)")
            XCTAssertEqual(session.saveState, .saving, "setup: recovery has not finished yet, \(what)")
            await saving.value
            XCTAssertEqual(server.generation, 1, "nothing is saved until the creator has seen it, \(what)")
            XCTAssertEqual(session.saveState, .idle, what)
            XCTAssertTrue(session.hasUnsavedChanges, what)
            XCTAssertEqual(session.convergeNotice, String(localized: "Updated to the latest version. Some of your edits were replaced. Undo to restore them."), what)
            session.undo()
            XCTAssertTrue(edited(), "the creator's edit is one Undo away, \(what)")
            await session.save()
            XCTAssertEqual(server.generation, 2, what)
        }
    }

    // 23, 24
    func testAnEditReplacedWhileTheSaveWaitsForAClipIsNotSavedOver() async {
        let (session, server, edited) = await openedWithAnEditTheChatReplaces(trims: false)
        var picked: CheckedContinuation<Void, Never>?
        let adding = Task {
            await session.addClip(source: { await withCheckedContinuation { picked = $0 }; throw APIError.offline })
        }
        let reading = await settle { picked != nil }
        XCTAssertTrue(reading)
        let saving = Task { await session.save() }
        let waits = await settle { session.finishingUploadCount > 0 }
        XCTAssertTrue(waits)
        await session.synchronizePromptRevision()
        XCTAssertFalse(edited(), "setup: the chat's edit came in")
        picked?.resume()
        await adding.value
        await saving.value
        assertWaitsForTheCreator(session, server, edited: edited)
        XCTAssertTrue(server.commits.isEmpty)
        await session.save()
        XCTAssertEqual(server.generation, 2, "the next tap saves what the creator sees")
        XCTAssertEqual(server.commits.map(\.chatDraft), [.read(2)])
    }

    // 24
    func testAnEditReplacedBeforeSaveWasTappedDoesNotStopIt() async {
        let (session, server, edited) = await openedWithAnEditTheChatReplaces(trims: false)
        await session.synchronizePromptRevision()
        XCTAssertFalse(edited())
        await session.save()
        XCTAssertEqual(server.generation, 2)
        XCTAssertEqual(server.commits.count, 1)
    }

    /// A draft of an earlier video counts as read: the chat's next edit has a higher number.
    func testADraftOfAnEarlierVideoDoesNotHideTheNextEdit() async {
        let server = Server()
        server.chatSets([Server.card("before")])
        server.savedElsewhere()
        let (session, _) = await opened(server)
        await session.save()
        await assertSaved(session, server)
        XCTAssertEqual(server.commits.map(\.chatDraft), [.read(2), .read(3)])
    }

    // 13
    func testAChatThatKeepsEditingDoesNotKeepTheSaveGoing() async {
        let (session, server) = await opened()
        server.beforeAnswer = { [unowned server] in
            server.chatSets((server.draftCards ?? []) + [Server.card("more\(server.commits.count)")])
        }
        await session.save()
        assertNothingSaved(session, server)
        XCTAssertEqual(server.commits.count, 2)
        server.beforeAnswer = nil
        await session.save()
        await assertSaved(session, server, cards: ["scene", "more1", "more2"])
    }

    // 14
    func testWithNothingUnreadASaveIsOneRequest() async {
        let (session, server) = await opened(placed: false)
        let reads = server.api.draftCallCount
        await session.save()
        session.updateTextContent(id: "title", content: "Mine too")
        await session.save()
        XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1), .read(2)], "a Save's own draft is not an unread chat edit")
        XCTAssertEqual(server.api.draftCallCount, reads)
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    func testASceneTheCreatorTookOutStaysOut() async {
        let (session, server) = await opened()
        await session.synchronizePromptRevision()
        guard let item = session.timelineItems.first(where: { $0.id == "scene" }) else { return XCTFail("the scene is there first") }
        session.removeVisualSelection(item.selection)
        await session.save()
        await assertSaved(session, server, cards: [])
        XCTAssertEqual(server.commits.count, 1)
    }

    // 15
    func testAServerFromBeforeThisSavesAsItDid() async {
        let (session, server) = await opened()
        server.knowsTheRule = false
        await session.save()
        XCTAssertEqual(server.commits.count, 1)
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    func testAProjectFromBeforeTheChatsOwnEditsNamesNothing() async {
        let server = Server()
        let session = await open(server, runtime: 1)
        session.updateTextContent(id: "title", content: "Mine")
        await session.save()
        XCTAssertEqual(server.commits.map(\.chatDraft), [.omitted])
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    // 16, 17
    func testNothingIsSavedWhileTheChatThatHasTheEditCannotBeRead() async {
        for code in ["kria_runtime_unavailable", "draft_target_missing", "thread_not_found", "thread_deleted"] {
            for knewBefore in [false, true] {
                let what = "\(code), known before the Save: \(knewBefore)"
                let (session, server) = await opened()
                server.api.draftError = .requestFailed(status: 404, detail: RequestFailureDetail(nil, code: code))
                if knewBefore { await session.synchronizePromptRevision() }
                for tap in 1...2 {
                    await session.save()
                    assertNothingSaved(session, server)
                    XCTAssertEqual(server.commits.map(\.chatDraft), Array(repeating: .read(1), count: tap), what)
                }
                server.api.draftError = nil
                await session.save()
                await assertSaved(session, server, what)
                XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1), .read(1), .read(1), .read(2)], what)
                XCTAssertEqual(session.refreshSync, .idle, "\(what): it no longer says that the edit is not linked to the project")
            }
        }
    }

    /// Nothing waits, so the server takes the Save although the chat cannot be read.
    func testAChatThatCannotBeReadDoesNotStopASaveThatMissesNothing() async {
        let (session, server) = await opened(placed: false)
        server.api.draftError = .requestFailed(status: 404, detail: RequestFailureDetail(nil, code: "kria_runtime_unavailable"))
        await session.synchronizePromptRevision()
        await session.save()
        XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1)])
        XCTAssertEqual(server.title, "Mine")
        XCTAssertFalse(session.hasUnsavedChanges)
    }

    // 18
    func testADraftOfAnotherCutDoesNotHideTheEditOfThisOne() async {
        for waits in [false, true] {
            let server = Server()
            if waits { server.chatSets([Server.card("scene")]) }
            let head = server.api.draftSnapshot
            server.api.draftSnapshot = DraftSnapshot(draftID: "other", itemID: "item", variantKey: "other", draftRevision: 9, snapshotHash: "h", etag: "e",
                baseJobID: Self.jobID.uuidString, baseGenerationID: "g1", snapshot: [:], canUndo: false, createdAt: .now)
            let session = await open(server)
            session.updateTextContent(id: "title", content: "Mine")
            if waits { server.beforeAnswer = { [unowned server] in server.api.draftSnapshot = head } }
            await session.save()
            XCTAssertEqual(server.commits.first?.chatDraft, .unread)
            if waits { await assertSaved(session, server) } else { XCTAssertEqual(server.commits.count, 1) }
            XCTAssertFalse(session.hasUnsavedChanges, "an edit waits: \(waits)")
        }
    }

    private static let elsewhere = [(name: "another cut", cut: "other", item: "item"), (name: "another item", cut: "initial", item: "other item")]

    /// The chat moves on from the edit that `server` has open, and places a scene there.
    private func chatMoves(from server: Server, to place: (name: String, cut: String, item: String)) -> Server {
        let other = Server(cut: place.cut, item: place.item, generation: 10, revision: 8, api: server.api)
        other.chatSets([Server.card("scene")])
        return other
    }

    // 19
    func testAnotherCutIsTakenOverWithTheChatsEditInIt() async {
        for place in Self.elsewhere {
            for mine in [false, true] {
                let what = "\(place.name), the creator has an edit of their own: \(mine)"
                let server = Server(), session = await open(server)
                if mine { session.updateTextContent(id: "title", content: "Mine") }
                let other = chatMoves(from: server, to: place)
                await session.synchronizePromptRevision()
                XCTAssertEqual(session.document.mediaOverlays.map(\.id), ["scene"], "the scene is there before any Save, \(what)")
                session.updateTextContent(id: "title", content: "Mine")
                await session.save()
                XCTAssertEqual(server.api.lastItemID, place.item, what)
                await assertSaved(session, other, what)
                XCTAssertEqual(other.commits.map(\.chatDraft), [.read(9)], what)
                XCTAssertTrue(server.commits.isEmpty, what)
            }
        }
    }

    func testTheOtherCutsEditIsNotCountedAsReadBeforeItIsShown() async {
        for place in Self.elsewhere {
            for mine in [false, true] {
                let what = "\(place.name), the creator has an edit of their own: \(mine)"
                let server = Server(), session = await open(server)
                if mine { session.updateTextContent(id: "title", content: "Mine") }
                session.refreshRetryDelays = [.seconds(30)]
                let other = chatMoves(from: server, to: place)
                // The read that takes the other cut over gets through, the one for the chat's edit in it does not.
                server.api.editorVariantScript = [.success(server.api.authoritativeVariant ?? [:]), .failure(.requestFailed(status: 503))]
                await session.synchronizePromptRevision()
                XCTAssertEqual(session.document.mediaOverlays.map(\.id), [], "setup: the scene has not been read, \(what)")
                session.updateTextContent(id: "title", content: "Mine")
                await session.save()
                await assertSaved(session, other, what)
                XCTAssertEqual(other.commits.map(\.chatDraft), [.unread, .read(9)], what)
            }
        }
    }

    // 20
    func testADraftOfAnotherCutIsNotCountedForThisOneWhileTextIsTyped() async throws {
        for place in Self.elsewhere {
            let (session, server) = await opened()
            session.refreshRetryDelays = [.seconds(30)]
            let head = server.api.draftSnapshot, variant = server.api.authoritativeVariant
            _ = chatMoves(from: server, to: place)
            session.beginTextCreation()
            await session.synchronizePromptRevision()
            session.cancelTextCreation()
            server.api.draftSnapshot = head; server.api.authoritativeVariant = variant
            server.api.commitHandler = { [unowned server] in try server.commit($0) }
            await session.save()
            XCTAssertEqual(server.api.lastItemID, "item", place.name)
            await assertSaved(session, server, place.name)
            XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1), .read(2)], place.name)
        }
    }

    // 21
    func testASaveThatFindsTheChatOnAnotherCutSavesNothingUnseen() async {
        for place in Self.elsewhere {
            let (session, server) = await opened()
            let other = chatMoves(from: server, to: place)
            server.api.commitHandler = { [unowned server, unowned other] in try ($0.baseGeneration == "g1" ? server : other).commit($0) }
            await session.save()
            XCTAssertEqual(server.commits.map(\.chatDraft), [.read(1)], place.name)
            XCTAssertEqual(server.generation, 1, "the first edit has a scene nobody has seen, so it is not saved, \(place.name)")
            XCTAssertTrue(other.commits.isEmpty, "and the other one only when the creator taps Save on it, \(place.name)")
            XCTAssertTrue(session.hasUnsavedChanges, place.name)
            XCTAssertEqual(session.saveState, .idle, place.name)
            XCTAssertEqual(session.document.mediaOverlays.map(\.id), ["scene"], place.name)
            XCTAssertEqual(session.document.textElements.map(\.text), ["Mine"], place.name)
            await session.save()
            await assertSaved(session, other, place.name)
            XCTAssertEqual(other.commits.map(\.chatDraft), [.read(9)], place.name)
        }
    }

    func testASaveNamesItsDraftOnlyWhenItHasSomethingToTell() throws {
        for (read, json) in [(EditorChatDraftRead.omitted, nil), (.unread, .null), (.read(7), .number(7))] as [(EditorChatDraftRead, JSONValue?)] {
            var request = EditorCommitRequest(baseGeneration: "g1")
            request.chatDraft = read
            let data = try JSONEncoder().encode(request)
            XCTAssertEqual(try JSONDecoder().decode([String: JSONValue].self, from: data)["chat_draft_revision"], json)
            XCTAssertEqual(try JSONDecoder().decode(EditorCommitRequest.self, from: data).chatDraft, read)
        }
    }
}
