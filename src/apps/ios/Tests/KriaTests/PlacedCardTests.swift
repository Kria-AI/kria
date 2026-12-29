import XCTest
@testable import Kria

/// KRI-1930, the phone test of 26 December (TestFlight 2273): the server had placed a made scene in the chat's edit, the Editor had not
/// read that edit, and Open on the scene's chat card offered the scene as a new one to add. The copy the creator added
/// that way is what the Save sent; the scene the server had placed was in no video.
///
/// The rule: a card the server placed counts as gone only when the chat's edit was read and the card is not in it.
/// Failure modes, written before the code. In each the old rule (one read, then "not in the video") offers a second one:
/// 1. that one read fails: no connection, or the server answers 503;
/// 2. a Save holds the document when Open is tapped;
/// 3. the Editor is still opening, from this iPhone's copy of before the scene was placed
///    (`NativeEditorSessionTests.testAPlacedSceneIsFoundInAnEditorStillOpeningFromThisIPhone`);
/// 4. the chat reads the edit at the same moment, and its read takes over;
/// 5. text being typed, or a drag, holds the document;
/// 6. the chat's edit belongs to another video of the project, which has still to load;
/// 7. the chat's edit can no longer be read (the chat runtime was switched off);
/// 8. there is no chat to read: the video was opened without one.
/// And in the wait itself, each found in review and written before its code:
/// 9. the creator goes to another project, signs in as someone else or closes the panel while Kria waits. A card with the
///    same id there is not the one she asked for;
/// 10. what Kria waits for (a Save, a read) goes on after that. The wait has to end with the question, not with the Save;
/// 11. what Kria waits for never ends. The creator gets an answer all the same, and the next Open works.
/// And what has to stay: a scene the creator took out, or one the chat's edit no longer has, can be added again.
@MainActor
final class PlacedCardTests: XCTestCase {
    private static let card = "03fb33dda1e04be7967136ca30e87237"
    private static let jobID = UUID(uuidString: "11111111-1111-1111-1111-111111111111")!

    private static func variant() -> [String: JSONValue] {
        ["variant_id": .string("initial"), "render_generation_id": .string("g1"), "render_status": .string("ready"), "duration_s": .number(6),
         "output_url": .string("file:///tmp/kria-placed-card.mp4"), "resolved_archetype": .string("subtitled"),
         "editor_capabilities": .object(["timeline": .bool(true), "text_elements": .bool(true), "media_overlays": .object(["editable": .bool(true)])]),
         "user_timeline": .object(["slots": .array([.object(["slot_id": .string("s1"), "clip_index": .number(0), "in_s": .number(0),
             "duration_s": .number(6), "source_duration_s": .number(6), "removed": .bool(false)])])])]
    }

    /// The chat's edit as `scene_placement.place` leaves it: the scene's card, on the saved video of `job`.
    private static func draft(placed: Bool = true, revision: Int = 2, job: UUID = jobID) -> DraftSnapshot {
        let row: JSONValue = .object([
            "id": .string(card), "kind": .string("video"), "src_gcs_path": .string("users/a/scene.mp4"), "start_s": .number(2.5),
            "end_s": .number(5.5), "clip_trim_start_s": .number(0), "display_mode": .string("fullscreen"), "position": .string("custom"),
            "x_frac": .number(0.5), "y_frac": .number(0.5), "scale": .number(1), "z": .number(1)])
        return DraftSnapshot(draftID: "d\(revision)", itemID: "item", variantKey: "initial", draftRevision: revision, snapshotHash: "h", etag: "e",
            baseJobID: job.uuidString, baseGenerationID: "g1", snapshot: ["kind": .string("editor"), "editor_payload": .object([
                "base_generation": .string("g1"), "media_overlays": .array(placed ? [row] : [])])], canUndo: true, createdAt: .now)
    }

    /// An Editor that opened before the scene was placed.
    private func opened() async -> (NativeEditorSession, EditorCommitSpy) {
        let fake = EditorCommitSpy(draftSnapshot: Self.draft(placed: false, revision: 1), authoritativeVariant: Self.variant(),
            commitResponse: EditorCommitResponse(ok: true, generation: "g1",
                sections: EditorCommitSections(textElements: false, captionMeta: false, timeline: true, mix: false),
                revisionNumber: 2, revisionHash: "r2", expectedDuration: nil))
        let session = NativeEditorSession()
        await session.load(api: fake, threadID: UUID())
        session.refreshRetryDelays = [.milliseconds(30), .milliseconds(60)]
        XCTAssertEqual(session.loadState, .loaded)
        XCTAssertFalse(session.timelineItems.contains { $0.id == Self.card })
        fake.draftSnapshot = Self.draft()
        return (session, fake)
    }

    private func assertShown(_ found: NativeEditorSession.PlacedCard, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        guard case .shown(let item) = found else { return XCTFail("\(message): \(found)", file: file, line: line) }
        XCTAssertEqual(item.id, Self.card, message, file: file, line: line)
        XCTAssertEqual(item.start, 2.5, accuracy: 0.001, message, file: file, line: line)
    }

    private func settle(_ condition: () -> Bool) async -> Bool {
        for _ in 0..<500 where !condition() { try? await Task.sleep(for: .milliseconds(10)) }
        return condition()
    }

    /// An answer within two seconds, while what `placedCard` waited for still goes on.
    private func assertUnreadSoon(_ message: String, file: StaticString = #filePath, line: UInt = #line,
                                  _ found: () -> NativeEditorSession.PlacedCard?) async {
        for _ in 0..<200 where found() == nil { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(found(), .unread, message, file: file, line: line)
    }

    func testAPlacedCardTheEditorHadNotReadIsShown() async throws {
        let (session, fake) = await opened()
        let reads = fake.draftCallCount
        assertShown(await session.placedCard(Self.card), "one read brings it")
        XCTAssertEqual(fake.draftCallCount, reads + 1)
        assertShown(await session.placedCard(Self.card), "a card that is here is shown at once")
        XCTAssertEqual(fake.draftCallCount, reads + 1, "without another read")
    }

    // 1
    func testAFailedReadIsNotTakenForACardThatIsGone() async throws {
        for failure in [APIError.offline, .requestFailed(status: 503)] {
            let (session, fake) = await opened()
            fake.draftError = failure
            let first = fake.draftCallCount
            let opening = Task { await session.placedCard(Self.card) }
            let refused = await settle { fake.draftCallCount > first }
            XCTAssertTrue(refused)
            fake.draftError = nil
            assertShown(await opening.value, "\(failure): the next read brings it")
        }
    }

    // 1
    func testWithNoReadGettingThroughNobodyKnows() async throws {
        let (session, fake) = await opened()
        fake.draftError = .offline
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(found, .unread)
    }

    // 2
    func testACardAskedForDuringASaveIsShownAfterIt() async throws {
        let (session, fake) = await opened()
        session.setClipTiming(clipID: "s1", durationS: 5)
        fake.suspendNextCommit = true
        let saving = Task { await session.save() }
        let held = await settle { fake.commitIsSuspended }
        XCTAssertTrue(held)
        let opening = Task { await session.placedCard(Self.card) }
        try await Task.sleep(for: .milliseconds(200))
        fake.resumeCommit()
        await saving.value
        assertShown(await opening.value, "it is shown once the Save lets go")
    }

    // 4
    func testAReadTakenOverByTheChatsOwnIsNotACardThatIsGone() async throws {
        let (session, fake) = await opened()
        fake.suspendNextDraft = true
        let opening = Task { await session.placedCard(Self.card) }
        let held = await settle { fake.draftIsSuspended }
        XCTAssertTrue(held)
        // The chat asks too. Its read is the newer one, and it finds no connection.
        fake.draftError = .offline
        await session.synchronizePromptRevision()
        fake.resumeDraft()
        try await Task.sleep(for: .milliseconds(10))
        fake.draftError = nil
        assertShown(await opening.value, "it is read again")
    }

    // 5
    func testACardAskedForWhileTheDocumentIsHeldIsNotGone() async throws {
        for busy in ["gesture", "typing"] {
            let (session, _) = await opened()
            if busy == "gesture" { session.beginTransaction() } else { session.beginTextCreation() }
            let found = await session.placedCard(Self.card)
            XCTAssertEqual(found, .unread, busy)
            if busy == "gesture" { session.endTransaction() } else { session.cancelTextCreation() }
            assertShown(await session.placedCard(Self.card), "\(busy): it is shown once that ends")
        }
    }

    // 6
    func testACardOfAVideoStillToLoadIsNotGone() async throws {
        let (session, fake) = await opened()
        fake.draftSnapshot = Self.draft(job: UUID())
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(found, .unread)
    }

    // 7
    func testACardThatCanNoLongerBeReadIsNotGone() async throws {
        let (session, fake) = await opened()
        fake.draftError = .requestFailed(status: 404, detail: RequestFailureDetail(nil, code: "kria_runtime_unavailable"))
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(found, .unread)
    }

    // 8
    func testACardOfAVideoOpenedWithoutAChatIsNotGone() async throws {
        let fake = EditorCommitSpy(draftSnapshot: Self.draft(), openReceipt: OpenInEditorResponse(planItemID: "item", variantID: "initial"),
                                   authoritativeVariant: Self.variant())
        let session = NativeEditorSession()
        await session.load(libraryJobID: Self.jobID, api: fake)
        session.refreshRetryDelays = [.milliseconds(30), .milliseconds(60)]
        XCTAssertEqual(session.loadState, .loaded)
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(fake.draftCallCount, 0, "there is no chat to read")
        XCTAssertEqual(found, .unread)
    }

    // 9
    func testACardOfAnotherProjectOrAccountIsNotShown() async throws {
        for change in ["project", "account"] {
            let (session, fake) = await opened()
            session.refreshRetryDelays = [.milliseconds(400), .milliseconds(400)]
            fake.draftError = .offline
            let first = fake.draftCallCount
            let opening = Task { await session.placedCard(Self.card) }
            let refused = await settle { fake.draftCallCount > first }
            XCTAssertTrue(refused)
            // Before the next try she is somewhere else, where the same id is in the video.
            fake.draftError = nil
            if change == "project" { await session.load(api: fake, threadID: UUID()) } else {
                fake.mediaLibraryOwner = "someone else"
                await session.synchronizePromptRevision()
            }
            XCTAssertTrue(session.timelineItems.contains { $0.id == Self.card }, change)
            let found = await opening.value
            XCTAssertEqual(found, .unread, change)
        }
    }

    // 9
    func testAPanelThatIsClosedGetsNoCard() async throws {
        let (session, _) = await opened()
        assertShown(await session.placedCard(Self.card), "it is in the video")
        let opening = Task { await session.placedCard(Self.card) }
        opening.cancel()
        let found = await opening.value
        XCTAssertEqual(found, .unread)
    }

    // 10
    func testTheWaitForASaveEndsWithTheProjectItWasFor() async throws {
        for change in ["project", "account", "closed"] {
            let (session, fake) = await opened()
            session.setClipTiming(clipID: "s1", durationS: 5)
            fake.suspendNextCommit = true
            let saving = Task { await session.save() }
            let held = await settle { fake.commitIsSuspended }
            XCTAssertTrue(held)
            var found: NativeEditorSession.PlacedCard?
            let opening = Task { found = await session.placedCard(Self.card) }
            try await Task.sleep(for: .milliseconds(100))
            XCTAssertNil(found, "it waits for the Save")
            switch change {
            case "project":
                let other = EditorCommitSpy(draftSnapshot: Self.draft(placed: false, revision: 1), authoritativeVariant: Self.variant())
                other.suspendNextDraft = true // the other project takes its time too
                let loading = Task { await session.load(api: other, threadID: UUID()) }
                let asked = await settle { other.draftIsSuspended }
                XCTAssertTrue(asked)
                await assertUnreadSoon(change) { found }
                other.resumeDraft()
                await loading.value
            case "account":
                fake.mediaLibraryOwner = "someone else"
                await assertUnreadSoon(change) { found }
            default:
                opening.cancel()
                await assertUnreadSoon(change) { found }
            }
            fake.resumeCommit()
            await saving.value
            await opening.value
        }
    }

    // 11
    func testNothingKeepsOpenWaitingForever() async throws {
        for busy in ["a Save", "a read"] {
            let (session, fake) = await opened()
            session.placedCardBound = .milliseconds(300)
            var saving: Task<Void, Never>?
            if busy == "a Save" {
                session.setClipTiming(clipID: "s1", durationS: 5)
                fake.suspendNextCommit = true
                saving = Task { await session.save() }
            } else { fake.suspendNextDraft = true }
            var found: NativeEditorSession.PlacedCard?
            let opening = Task { found = await session.placedCard(Self.card) }
            let held = await settle { fake.commitIsSuspended || fake.draftIsSuspended }
            XCTAssertTrue(held, busy)
            await assertUnreadSoon(busy) { found }
            // It ends after all, and Open is tapped again.
            if saving == nil { fake.resumeDraft() } else { fake.resumeCommit() }
            await saving?.value
            await opening.value
            session.placedCardBound = .seconds(30)
            assertShown(await session.placedCard(Self.card), "\(busy): the next Open shows it")
        }
    }

    func testACardTheChatsEditNoLongerHasCanBeAddedAgain() async throws {
        let (session, fake) = await opened()
        fake.draftSnapshot = Self.draft(placed: false)
        let reads = fake.draftCallCount
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(found, .absent)
        XCTAssertEqual(fake.draftCallCount, reads + 1, "one read answers it")
    }

    func testACardTheCreatorTookOutCanBeAddedAgain() async throws {
        let (session, _) = await opened()
        guard case .shown(let item) = await session.placedCard(Self.card) else { return XCTFail("the card is there first") }
        session.removeVisualSelection(item.selection)
        let found = await session.placedCard(Self.card)
        XCTAssertEqual(found, .absent)
    }
}
