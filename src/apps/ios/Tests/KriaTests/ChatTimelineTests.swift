import XCTest
@testable import Kria

final class ChatTimelineTests: XCTestCase {
    func testServerMediaStageAndPendingRowsUseStableOrdering() {
        let pendingID = UUID(uuidString: "00000000-0000-0000-0000-000000000001")!
        let entries = ChatTimeline.build(
            events: [
                event(id: "user", sequence: 1, role: "user", type: "user_message", content: "Make it warm"),
                event(id: "media", sequence: 2, role: "system", type: "media_added", content: nil),
                event(id: "assistant", sequence: 3, role: "assistant", type: "assistant_response", content: "I can do that"),
            ],
            pending: [ChatPendingMessage(content: "Make it warm", clientEventID: "client-1", afterSequence: 1, id: pendingID)],
            stage: ChatTimelineStageAnchor(eventID: nil, afterSequence: 2)
        )

        XCTAssertEqual(entries.map(\.id), ["user", "pending-00000000-0000-0000-0000-000000000001", "media", "stage", "assistant"])
        if case .media(let media) = entries[2].content {
            XCTAssertEqual(media.id, "media")
        } else {
            XCTFail("Expected media row")
        }
        if case .stage(nil) = entries[3].content {} else { XCTFail("Expected stage row") }
    }

    func testPendingUserStaysBeforeLaterAssistantResponse() {
        let pending = ChatPendingMessage(
            content: "Use the sunset clip",
            clientEventID: "client-1",
            afterSequence: 4,
            id: UUID(uuidString: "00000000-0000-0000-0000-000000000002")!
        )
        let entries = ChatTimeline.build(
            events: [event(id: "assistant", sequence: 5, role: "assistant", type: "assistant_response", content: "I will use it")],
            pending: [pending],
            stage: nil
        )

        XCTAssertEqual(entries.map(\.id), [pending.transcriptMessage.id, "assistant"])
    }

    func testTimelineDeduplicatesByServerEventID() {
        let entries = ChatTimeline.build(
            events: [
                event(id: "same", sequence: 2, role: "assistant", type: "assistant_response", content: "First"),
                event(id: "same", sequence: 4, role: "assistant", type: "assistant_response", content: "Latest"),
            ],
            pending: [],
            stage: nil
        )

        XCTAssertEqual(entries.count, 1)
        if case .message(let message) = entries[0].content {
            XCTAssertEqual(message.id, "same")
            XCTAssertEqual(message.content, "Latest")
        } else {
            XCTFail("Expected message row")
        }
    }

    func testSameTurnReviewReplacesOnlyItsNeutralDraftPlaceholder() {
        let neutral: [String: JSONValue] = [
            "requirement_id": .string("hook"), "status": .string("partial"), "verification": .string("unchecked"),
            "reason": .string("I can't verify this one automatically yet."),
        ]
        let entries = ChatTimeline.build(
            events: [
                event(id: "draft", sequence: 2, role: "assistant", type: "draft_applied",
                      content: "Have a look at these in the video:",
                      payload: ["turn_id": .string("turn"), "changes": .array([]), "render_requested": .bool(false),
                                "requirement_receipts": .array([.object(neutral)])]),
                event(id: "review", sequence: 3, role: "assistant", type: "assistant_review",
                      content: "Have a look at these in the video:\n- Must visit night out spot in London",
                      payload: ["turn_id": .string("turn"), "requirement_receipts": .array([.object(neutral)])]),
            ], pending: [], stage: nil
        )
        XCTAssertEqual(entries.map(\.id), ["draft"], "the review fills in the placeholder's row")
        XCTAssertEqual(entries.first?.message?.id, "review")
    }

    func testReviewDoesNotHideDraftWithDistinctChangeOrReceipt() {
        let neutral: [String: JSONValue] = [
            "requirement_id": .string("hook"), "status": .string("partial"), "verification": .string("unchecked"),
            "reason": .string("I can't verify this one automatically yet."),
        ]
        let entries = ChatTimeline.build(
            events: [
                event(id: "draft", sequence: 2, role: "assistant", type: "draft_applied",
                      content: "Have a look at these in the video:\nI retimed the ending.",
                      payload: ["turn_id": .string("turn"), "changes": .array([.string("title")]),
                                "requirement_receipts": .array([.object(neutral)])]),
                event(id: "review", sequence: 3, role: "assistant", type: "assistant_review",
                      content: "Have a look at these in the video:\n- Must visit night out spot in London",
                      payload: ["turn_id": .string("turn"), "requirement_receipts": .array([.object(neutral)])]),
            ], pending: [], stage: nil
        )
        XCTAssertEqual(entries.map(\.id), ["draft", "review"])
    }

    func testDurableMediaEventReplacesMatchingPendingUploadByAttachClientID() {
        let uploadID = UUID(uuidString: "00000000-0000-0000-0000-000000000021")!
        let entries = ChatTimeline.build(
            events: [event(
                id: "media-server",
                sequence: 5,
                role: "user",
                type: "media_added",
                content: nil,
                clientEventID: "ios-attach-\(uploadID.uuidString)"
            )],
            pending: [],
            stage: nil,
            uploads: [ChatPendingUpload(id: uploadID, afterSequence: 2, localOrder: 0)]
        )

        XCTAssertEqual(entries.map(\.id), ["upload-\(uploadID.uuidString)"])
        if case .media(let media) = entries[0].content {
            XCTAssertEqual(media.id, "media-server")
            XCTAssertEqual(media.clientEventID, "ios-attach-\(uploadID.uuidString)")
        } else {
            XCTFail("Expected the durable media row")
        }
    }

    /// KRI-1941: a message came between the batch and the clip that was sent again. A clip that never failed stays where
    /// the server added it, and the server's order of the rows, which the questions are read in, does not change.
    func testAnAddedClipThatWasSentAgainStaysWithItsBatch() {
        let (batch, again, late) = (UUID(), UUID(), UUID())
        func added(_ id: UUID, _ sequence: Int) -> ThreadEvent {
            event(id: "media-\(sequence)", sequence: sequence, role: "user", type: "media_added", content: nil, clientEventID: "ios-attach-\(id.uuidString)")
        }
        func row(_ id: UUID) -> String { "upload-\(id.uuidString)" }
        let entries = ChatTimeline.build(
            events: [
                event(id: "question", sequence: 1, role: "assistant", type: "assistant_response", content: "What are we making?"),
                added(batch, 2),
                event(id: "message", sequence: 3, role: "user", type: "user_message", content: "Cut the pauses"),
                event(id: "reply", sequence: 4, role: "assistant", type: "assistant_response", content: "Got it"),
                added(again, 5), added(late, 6),
            ],
            pending: [], stage: nil,
            sentAgain: [again: ChatPendingUpload(id: again, afterSequence: 1, localOrder: 2)]
        )

        XCTAssertEqual(entries.map(\.id), ["question", row(again), row(batch), "message", "reply", row(late)])
        XCTAssertEqual(ChatTimeline.serverOrder(entries).map(\.id), ["question", row(batch), "message", "reply", row(again), row(late)])
    }

    /// KRI-1973: clips on both sides of a message that waited while they were sent again. The server lists the message
    /// after all of them, so after a relaunch (no `sent` bubble) the later ones follow it, whatever became of them.
    func testClipsChosenAfterAWaitingMessageStayBelowItOnceTheServerHasIt() {
        let (before, after, failed) = (UUID(), UUID(), UUID())
        func added(_ id: UUID, _ sequence: Int) -> ThreadEvent {
            event(id: "media-\(sequence)", sequence: sequence, role: "user", type: "media_added", content: nil, clientEventID: "ios-attach-\(id.uuidString)")
        }
        func row(_ id: UUID) -> String { "upload-\(id.uuidString)" }
        let added2 = [event(id: "question", sequence: 1, role: "assistant", type: "assistant_response", content: "What are we making?"),
                      added(before, 2), added(after, 3)]
        let sent = [event(id: "message", sequence: 4, role: "user", type: "user_message", content: "Cut the pauses", clientEventID: "turn-1"),
                    event(id: "reply", sequence: 5, role: "assistant", type: "assistant_response", content: "Got it")]
        let waiting = ChatPendingMessage(content: "Cut the pauses", clientEventID: "turn-1", afterSequence: 1, localOrder: 2)
        func rows(_ events: [ThreadEvent], pending: [ChatPendingMessage] = [], sent: [ChatPendingMessage] = []) -> [String] {
            ChatTimeline.build(
                events: events, pending: pending, sent: sent, stage: nil,
                uploads: [ChatPendingUpload(id: failed, afterSequence: 1, localOrder: 4, afterMessage: "turn-1")],
                sentAgain: [before: ChatPendingUpload(id: before, afterSequence: 1, localOrder: 1),
                            after: ChatPendingUpload(id: after, afterSequence: 1, localOrder: 3, afterMessage: "turn-1")],
                photos: [ChatPhotoEntry(assetID: "photo", rowID: "photo-row", afterSequence: 1, localOrder: 5, afterMessage: "turn-1", orderKeys: [])]
            ).map(\.id)
        }
        let bubble = waiting.transcriptMessage.id, below = [row(after), row(failed), "photo-row"]
        XCTAssertEqual(rows(added2, pending: [waiting]), ["question", row(before), bubble] + below, "it waits")
        XCTAssertEqual(rows(added2 + sent, sent: [waiting]), ["question", row(before), bubble] + below + ["reply"], "it went")
        XCTAssertEqual(rows(added2 + sent), ["question", row(before), "message"] + below + ["reply"], "after a relaunch")
        // The message was taken back: the clips stay where they were chosen.
        XCTAssertEqual(rows(added2), ["question", row(before)] + below, "taken back")
    }

    /// KRI-1973, found in review. The places of two launches: the phone counts again after a relaunch, so clips of two
    /// batches can have the same `localOrder`; and a message that waited behind a running turn joins just above the reply
    /// that ended its wait.
    func testClipsBelowAMessageKeepTheirBatchesAndStayAboveTheReply() {
        let first = [UUID(), UUID(), UUID()], second = [UUID(), UUID()]
        func row(_ id: UUID) -> String { "upload-\(id.uuidString)" }
        // Fixed order whatever the ids: the second batch was chosen later (`afterSequence` 3) with the first one's numbers.
        let uploads = first.enumerated().map { ChatPendingUpload(id: $1, afterSequence: 1, localOrder: 3 + $0, afterMessage: "turn-1") }
            + second.enumerated().map { ChatPendingUpload(id: $1, afterSequence: 3, localOrder: 3 + $0, afterMessage: "turn-1") }
        let queued: [String: JSONValue] = ["turn_id": .string("turn-b"), "turn_status": .string("queued"), "queued_behind_turn_id": .string("turn-a")]
        let events = [
            event(id: "question", sequence: 1, role: "assistant", type: "assistant_response", content: "What are we making?"),
            event(id: "message", sequence: 4, role: "user", type: "user_message", content: "Cut the pauses", clientEventID: "turn-1", payload: queued),
            event(id: "earlier", sequence: 5, role: "assistant", type: "assistant_response", content: "Done with that", payload: ["turn_id": .string("turn-a")]),
            event(id: "reply", sequence: 6, role: "assistant", type: "assistant_response", content: "Got it", payload: ["turn_id": .string("turn-b")]),
        ]
        let clips = (first + second).map(row)
        XCTAssertEqual(ChatTimeline.build(events: events, pending: [], stage: nil, uploads: uploads).map(\.id),
                       ["question", "message"] + clips + ["earlier", "reply"])
        XCTAssertEqual(ChatTimeline.build(events: events, pending: [], stage: nil, hidesWaitingMessages: true, uploads: uploads).map(\.id),
                       ["question", "earlier", "message"] + clips + ["reply"])
    }

    func testPendingUploadAnchorStaysBeforeLaterAssistantResponse() {
        let uploadID = UUID(uuidString: "00000000-0000-0000-0000-000000000022")!
        let entries = ChatTimeline.build(
            events: [event(id: "assistant", sequence: 3, role: "assistant", type: "assistant_response", content: "I can use it")],
            pending: [],
            stage: nil,
            uploads: [ChatPendingUpload(id: uploadID, afterSequence: 2, localOrder: 0)]
        )

        XCTAssertEqual(entries.map(\.id), ["upload-\(uploadID.uuidString)", "assistant"])
        if case .pendingUpload(let recordID) = entries[0].content {
            XCTAssertEqual(recordID, uploadID)
        } else {
            XCTFail("Expected the pending upload row")
        }
    }

    /// KRI-1351: every file of a media receipt is its own lazy row (a run of fifteen as one row blanked the chat
    /// after Send with the keyboard up); only a row directly under another file joins its strip.
    func testEveryMediaFileIsItsOwnRowAndOnlyContiguousFilesJoinAStrip() {
        let firstID = UUID(uuidString: "00000000-0000-0000-0000-000000000031")!
        let secondID = UUID(uuidString: "00000000-0000-0000-0000-000000000032")!
        let thirdID = UUID(uuidString: "00000000-0000-0000-0000-000000000033")!
        func media(_ ids: String...) -> [String: JSONValue] {
            ["media": .array(ids.map { .object(["media_id": .string($0), "kind": .string("video"), "filename": .string("\($0).mp4")]) })]
        }
        let entries = ChatTimeline.build(
            events: [
                event(id: "media-1", sequence: 1, role: "user", type: "media_added", content: nil, clientEventID: "ios-attach-\(firstID.uuidString)", payload: media("a")),
                event(id: "media-2", sequence: 2, role: "user", type: "media_added", content: nil, clientEventID: "ios-attach-\(secondID.uuidString)", payload: media("b", "c")),
                event(id: "assistant", sequence: 3, role: "assistant", type: "assistant_response", content: "Looks good"),
                event(id: "media-3", sequence: 4, role: "user", type: "media_added", content: nil, clientEventID: "ios-attach-\(thirdID.uuidString)", payload: media("d")),
            ],
            pending: [],
            stage: nil
        )

        let rows = ChatTimelineRow.rows(entries)
        XCTAssertEqual(rows.map(\.id), [
            "upload-\(firstID.uuidString)", "upload-\(secondID.uuidString)", "upload-\(secondID.uuidString)#1",
            "assistant", "upload-\(thirdID.uuidString)",
        ])
        XCTAssertEqual(rows.map(\.mediaIndex), [0, 0, 1, nil, 0])
        XCTAssertEqual(rows.map(\.joinsMediaAbove), [false, true, true, false, false])
        XCTAssertEqual(rows.map(\.entry.id), [
            "upload-\(firstID.uuidString)", "upload-\(secondID.uuidString)", "upload-\(secondID.uuidString)",
            "assistant", "upload-\(thirdID.uuidString)",
        ])
    }

    func testSameTextWithDistinctClientIDsRemainsTwoServerMessages() {
        let entries = ChatTimeline.build(
            events: [
                event(id: "server-1", sequence: 1, role: "user", type: "user_message", content: "Keep it short", clientEventID: "client-1"),
                event(id: "server-2", sequence: 2, role: "user", type: "user_message", content: "Keep it short", clientEventID: "client-2"),
            ],
            pending: [],
            stage: nil
        )

        XCTAssertEqual(entries.map(\.id), ["server-1", "server-2"])
    }

    func testLegacyReconciliationRequiresEventAfterAnchorAndMatchesOneToOne() {
        let first = ChatPendingMessage(content: "  Keep   it short ", clientEventID: "client-1", afterSequence: 4, localOrder: 0, id: UUID(uuidString: "00000000-0000-0000-0000-000000000011")!)
        let second = ChatPendingMessage(content: "Keep it short", clientEventID: "client-2", afterSequence: 4, localOrder: 1, id: UUID(uuidString: "00000000-0000-0000-0000-000000000012")!)
        let acknowledged = ChatPendingReconciliation.acknowledged(
            [first, second],
            events: [
                event(id: "before-anchor", sequence: 3, role: "user", type: "user_message", content: "Keep it short"),
                event(id: "after-anchor", sequence: 5, role: "user", type: "user_message", content: "Keep it short"),
            ]
        )

        XCTAssertEqual(acknowledged, [first.id])
    }

    func testExactClientEventIDsReconcileEvenWhenTextDiffers() {
        let pending = ChatPendingMessage(content: "New wording", clientEventID: "retry-2", afterSequence: 8, id: UUID(uuidString: "00000000-0000-0000-0000-000000000013")!)
        let acknowledged = ChatPendingReconciliation.acknowledged(
            [pending],
            events: [event(id: "server", sequence: 9, role: "user", type: "user_message", content: "Old wording", clientEventID: "retry-2")]
        )

        XCTAssertEqual(acknowledged, [pending.id])
    }

    func testThreadEventClientEventIDCodableSupportsMissingAndPresentValues() throws {
        let present = event(id: "present", sequence: 1, role: "user", type: "user_message", content: "Hello", clientEventID: "client-1")
        let encoded = try JSONEncoder().encode(present)
        let decodedPresent = try JSONDecoder().decode(ThreadEvent.self, from: encoded)
        XCTAssertEqual(decodedPresent.clientEventID, "client-1")

        var object = try XCTUnwrap(try JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        object.removeValue(forKey: "client_event_id")
        let missing = try JSONSerialization.data(withJSONObject: object)
        let decodedMissing = try JSONDecoder().decode(ThreadEvent.self, from: missing)
        XCTAssertNil(decodedMissing.clientEventID)
    }

    func testChatSubmissionUsesMediaFallbackOnlyWhenReady() {
        func message(_ text: String, ready: Int, pending: Int) -> String? {
            ChatSendGate(holdsForFootage: false, awaitedUploads: pending, readyMedia: ready).message(text: text)
        }
        XCTAssertEqual(message("  ", ready: 2, pending: 0), ChatSubmission.mediaOnlyMessage)
        XCTAssertNil(message("  ", ready: 0, pending: 0))
        XCTAssertNil(message("Make it cinematic", ready: 2, pending: 1))
        XCTAssertEqual(message("  Make it cinematic \n", ready: 0, pending: 0), "Make it cinematic")
    }

    private func uploadFailure(_ cause: UploadFailure.Cause, _ message: String = UploadIntakeFailure.unreadableMessage) -> UploadFailure {
        UploadFailure(id: UUID(), projectID: UUID(), role: .clip, filename: "a.mov", message: message, cause: cause)
    }

    /// KRI-211: the banner says what actually happened, and only an upload that failed on the way (and
    /// still has its record) offers Retry. A network failure is never "couldn't be read".
    func testUploadFailureBannerCopyFollowsTheCause() {
        XCTAssertEqual(UploadFailureBanner.message(for: [uploadFailure(.unreadable)]), "1 file couldn’t be read and won’t be sent")
        XCTAssertEqual(UploadFailureBanner.message(for: [uploadFailure(.unreadable), uploadFailure(.unreadable)]), "2 files couldn’t be read and won’t be sent")
        XCTAssertEqual(UploadFailureBanner.message(for: [uploadFailure(.uploadFailed, "x")]), "1 file couldn’t upload")
        XCTAssertEqual(UploadFailureBanner.message(for: [uploadFailure(.cannotResume, "x")]), "1 file couldn’t be resumed and won’t be sent")
        XCTAssertEqual(UploadFailureBanner.message(for: [uploadFailure(.unreadable), uploadFailure(.uploadFailed, "x")]), "2 files won’t be sent")
        XCTAssertFalse(UploadFailureBanner.canRetry([uploadFailure(.unreadable), uploadFailure(.cannotResume, "x")]))
        XCTAssertTrue(UploadFailureBanner.canRetry([uploadFailure(.unreadable), uploadFailure(.uploadFailed, "x")]))
    }

    /// KRI-1840: a full iPhone is named, with Retry, instead of "couldn't be read".
    func testUploadFailureBannerNamesAFullPhoneAndOffersRetry() {
        let full = uploadFailure(.outOfSpace, UploadIntakeFailure.outOfSpaceMessage)
        XCTAssertEqual(UploadFailureBanner.message(for: [full]), "This iPhone is low on storage")
        XCTAssertEqual(UploadFailureBanner.detail(for: [full]), "Free up space, then try again.")
        XCTAssertTrue(UploadFailureBanner.canRetry([full]))
        XCTAssertEqual(UploadFailureBanner.message(for: [full, uploadFailure(.outOfSpace, UploadIntakeFailure.outOfSpaceMessage)]), "This iPhone is low on storage")
        // Next to a file that failed for another reason: the count, and Retry for the one that can use it.
        let mixed = [full, uploadFailure(.unreadable)]
        XCTAssertEqual(UploadFailureBanner.message(for: mixed), "2 files won’t be sent")
        XCTAssertNil(UploadFailureBanner.detail(for: mixed))
        XCTAssertTrue(UploadFailureBanner.canRetry(mixed))
    }

    /// KRI-1840: a file that was read but refused says why, never "couldn't be read".
    func testUploadFailureBannerShowsAFailuresOwnReason() {
        let tooLong = uploadFailure(.unreadable, "This video is too long.")
        XCTAssertEqual(UploadFailureBanner.message(for: [tooLong]), "1 file won’t be sent")
        XCTAssertEqual(UploadFailureBanner.detail(for: [tooLong]), "This video is too long.")
        XCTAssertEqual(UploadFailureBanner.detail(for: [tooLong, uploadFailure(.unreadable, "This video is too long.")]), "This video is too long.", "a shared reason is said once")
        XCTAssertNil(UploadFailureBanner.detail(for: [tooLong, uploadFailure(.unreadable, "This file type is not supported here.")]))
        XCTAssertNil(UploadFailureBanner.detail(for: [uploadFailure(.unreadable)]), "the title already says it couldn't be read")
        XCTAssertNil(UploadFailureBanner.detail(for: [uploadFailure(.uploadFailed, "The network connection was lost.")]), "\"couldn't upload\" already says what happened")
    }

    /// KRI-211: a record whose upload/attach failed stays for Retry but Send must not wait for it;
    /// one still uploading (or retried) does.
    func testFailedUploadRecordIsNotInProgress() {
        func record(failed: Bool?) -> UploadRecoveryRecord {
            UploadRecoveryRecord(id: UUID(), projectID: UUID(), localFilePath: "/tmp/a.mov", filename: "a.mov",
                                 source: .files, purpose: .cloudRenderSource, taskIdentifier: 1, retryCount: 0, uploadFailed: failed)
        }
        let active = record(failed: nil), failed = record(failed: true)
        XCTAssertEqual(BackgroundUploadCoordinator.inProgressRecords([active, failed]).map(\.id), [active.id])
        XCTAssertEqual(BackgroundUploadCoordinator.inProgressRecords([record(failed: false)]).count, 1)
    }

    func testCompletedThoughtIsPlacedAfterItsUserRequestBeforeReply() {
        let thought = KriaThoughtSummary(
            id: "thought-1", clientRequestID: "request-1", status: .completed,
            text: "I matched the pace to the clip.", startedAt: .now, durationMS: 1200
        )
        let entries = ChatTimeline.build(
            events: [
                event(id: "user", sequence: 4, role: "user", type: "user_message", content: "Make it quicker", clientEventID: "request-1"),
                event(id: "reply", sequence: 5, role: "assistant", type: "assistant_response", content: "Done"),
            ], pending: [], stage: nil, thoughtSummaries: ["request-1": [thought]]
        )

        XCTAssertEqual(entries.map(\.id), ["user", "reply"])
        XCTAssertEqual(entries[0].thoughts, [thought], "the thought is drawn under its request, above the reply")
    }

    /// A removal is an `action_remove_media` event after the `media_added` it undoes. Failure modes: a multi-file
    /// receipt losing the wrong row, an emptied receipt leaving a ghost entry, a re-attached file staying hidden,
    /// a removal with no id or for an unknown id changing anything.
    func testRemovedMediaLeavesTheReceiptUnlessAttachedAgainLater() {
        func media(_ ids: String...) -> [String: JSONValue] {
            ["media": .array(ids.map { .object(["media_id": .string($0), "kind": .string("video"), "filename": .string("\($0).mp4")]) })]
        }
        func removal(_ sequence: Int, _ id: String?) -> ThreadEvent {
            event(id: "rm-\(sequence)", sequence: sequence, role: "user", type: "action_remove_media", content: nil,
                  payload: id.map { ["action": .string("remove_media"), "media_id": .string($0)] } ?? ["action": .string("remove_media")])
        }
        func ids(_ events: [ThreadEvent]) -> [[String]] {
            ChatTimeline.build(events: events, pending: [], stage: nil).compactMap { entry in
                guard case .media(let e) = entry.content else { return nil }
                return CreationAttachedMedia.parse(e.payload ?? [:]).map(\.id)
            }
        }
        let added = [event(id: "m1", sequence: 1, role: "user", type: "media_added", content: nil, payload: media("a", "b", "c"))]
        XCTAssertEqual(ids(added + [removal(2, "b")]), [["a", "c"]], "only the removed file goes")
        XCTAssertEqual(ChatTimelineRow.rows(ChatTimeline.build(events: added + [removal(2, "b")], pending: [], stage: nil)).map(\.mediaIndex), [0, 1])
        XCTAssertEqual(ids(added + [removal(2, "a"), removal(3, "b"), removal(4, "c")]), [], "an emptied receipt is dropped")
        XCTAssertEqual(ids(added + [removal(2, nil), removal(3, "zzz")]), [["a", "b", "c"]], "no id, or an unknown id, hides nothing")
        let again = added + [removal(2, "a"), event(id: "m2", sequence: 3, role: "user", type: "media_added", content: nil, payload: media("a"))]
        XCTAssertEqual(ids(again), [["b", "c"], ["a"]], "the same id attached after its removal shows again")
    }

    // MARK: - The chat only grows at the bottom

    /// Failure modes, each a scenario below: a message that waited behind a running turn shows above that turn's
    /// reply (1); the one stage card attaches to the previous turn's event while the job status is ahead of the
    /// events, changes identity as the stage moves, and takes the earlier video card out of the history (2); an ask
    /// held behind another shows above the answer that released it (3, and answered out of order); the format
    /// prompt and the proposal a card stood for come back above the card, a neutral draft is deleted, and a
    /// completed thought is inserted under an old request (4); the sent bubble changes identity and moves below an
    /// event that landed while it was in flight (5); a second render; a relaunch ordering rows differently from the
    /// live chat; a delta and a full projection disagreeing; a message removed while it waited.

    /// One moment of a chat as the app holds it.
    private struct Step {
        var events: [ThreadEvent]
        var pending: [ChatPendingMessage] = []
        /// Sent messages the server acknowledged after their bubble was on screen.
        var sent: [ChatPendingMessage] = []
        var waitingClientEventID: String?
        var phase: WorkspaceStage?
        /// The approval card's turn, or the approved turn whose render the events do not show yet.
        var turnID: String?
        var asks: [String: [AskFold.Ask]] = [:]
        var answers: [String: Set<AskFold.AnswerKey>] = [:]
        var thoughts: [String: [KriaThoughtSummary]] = [:]
        /// Rows this step may take away, each for a reason the creator caused (a sent message moving to the bar).
        var removes: Set<String> = []
    }

    /// What the chat draws for a step, through the same calls the workspace makes.
    private func rows(_ step: Step) -> [ChatTimelineEntry] {
        let events = ChatTranscriptHistory.merge([], with: step.events)
        let proposal: ThreadEvent? = step.phase == .direction ? step.turnID.flatMap { turn in
            events.last { $0.eventType == "draft_applied" && $0.payload?["turn_id"]?.stringValue == turn }
        } : nil
        let stage = step.phase.map {
            ChatTimelineStageAnchor.resolve($0, events: events, proposal: proposal,
                                            dispatchTurnID: $0 == .rendering ? step.turnID : nil, afterSequence: events.last?.sequence ?? 0)
        }
        let entries = ChatTimeline.build(events: events, pending: step.pending.filter { $0.clientEventID != step.waitingClientEventID },
                                         sent: step.sent, stage: stage, hidesWaitingMessages: true, thoughtSummaries: step.thoughts)
        let fold = AskFold.fold(ChatTimeline.serverOrder(entries).compactMap { askEntry($0, step) })
        return ChatTimeline.placingAsks(entries, fold: fold)
    }

    private func askEntry(_ entry: ChatTimelineEntry, _ step: Step) -> AskFold.Entry? {
        guard let message = entry.message else { return nil }
        return AskFold.Entry(messageID: message.id, asks: step.asks[message.id] ?? [], isUser: message.role == .user,
                             isPending: message.isPending, answers: step.answers[message.id] ?? [])
    }

    /// Every row still shown keeps its place, nothing new lands above a row that was already there, and a row
    /// leaves only for the reason its step names. Returns the rows of each step.
    @discardableResult
    private func assertAppendOnly(_ steps: [Step], file: StaticString = #filePath, line: UInt = #line) -> [[String]] {
        var shown: [[String]] = []
        for (index, step) in steps.enumerated() {
            let ids = rows(step).map(\.id)
            if let previous = shown.last {
                let kept = previous.filter(ids.contains)
                let gone = Set(previous).subtracting(kept).subtracting(step.removes)
                XCTAssertTrue(gone.isEmpty, "step \(index): \(gone.sorted()) left the chat", file: file, line: line)
                XCTAssertEqual(Array(ids.prefix(kept.count)), kept, "step \(index): \(previous) -> \(ids)", file: file, line: line)
            }
            shown.append(ids)
        }
        return shown
    }

    private func turnEvent(_ id: String, _ sequence: Int, _ turn: String, _ type: String, _ content: String? = nil,
                           role: String = "assistant", clientEventID: String? = nil,
                           extra: [String: JSONValue] = [:]) -> ThreadEvent {
        event(id: id, sequence: sequence, role: role, type: type, content: content, clientEventID: clientEventID,
              payload: ["turn_id": .string(turn)].merging(extra) { _, new in new })
    }

    private func pendingID(_ number: Int) -> UUID {
        UUID(uuidString: String(format: "00000000-0000-0000-0000-%012d", number))!
    }

    /// Bug 1: a message sent while a turn runs waits in the bar; when its turn starts it joins the bottom of the
    /// chat, after the earlier turn's reply, live and after a relaunch.
    func testWaitingMessageJoinsTheBottomWhenItsTurnStarts() {
        let sent = ChatPendingMessage(content: "Make it blue", clientEventID: "c2", afterSequence: 1, id: pendingID(2))
        let first = turnEvent("u1", 1, "t1", "user_message", "Make a video", role: "user", clientEventID: "c1")
        let queued = turnEvent("m2", 2, "t2", "user_message", "Make it blue", role: "user", clientEventID: "c2",
                               extra: ["turn_status": .string("queued"), "queued_behind_turn_id": .string("t1")])
        let reply = turnEvent("r1", 3, "t1", "assistant_response", "Here is the first idea")
        let next = turnEvent("r2", 4, "t2", "assistant_response", "Blue it is")
        let steps = [
            Step(events: [first], pending: [sent]),
            Step(events: [first, queued], sent: [sent], waitingClientEventID: "c2", removes: [sent.transcriptMessage.id]),
            Step(events: [first, queued, reply], sent: [sent], waitingClientEventID: "c2"),
            Step(events: [first, queued, reply, next], sent: [sent]),
        ]
        let shown = assertAppendOnly(steps)
        XCTAssertEqual(shown.last, ["u1", "r1", sent.transcriptMessage.id, "r2"])
        XCTAssertEqual(rows(Step(events: [first, queued, reply, next])).map(\.id), ["u1", "r1", "m2", "r2"], "a relaunch keeps the live order")
    }

    /// The server picks a waiting message up without writing an event. It shows once a newer message waits behind
    /// it (the one queue slot is free again), before its own turn has said anything, and must not move when it does.
    func testSilentlyPickedUpMessageJoinsWhenTheNextOneWaits() {
        let first = turnEvent("u1", 1, "t1", "user_message", "Make a video", role: "user")
        let second = turnEvent("m2", 2, "t2", "user_message", "Make it blue", role: "user",
                               extra: ["turn_status": .string("queued"), "queued_behind_turn_id": .string("t1")])
        let reply = turnEvent("r1", 3, "t1", "assistant_response", "Here is the first idea")
        let third = turnEvent("m3", 4, "t3", "user_message", "And shorter", role: "user",
                              extra: ["turn_status": .string("queued"), "queued_behind_turn_id": .string("t2")])
        let answer = turnEvent("r2", 5, "t2", "assistant_response", "Blue it is")
        let steps = [
            Step(events: [first, second, reply]),
            Step(events: [first, second, reply, third]),
            Step(events: [first, second, reply, third, answer]),
        ]
        let shown = assertAppendOnly(steps)
        XCTAssertEqual(shown.last, ["u1", "r1", "m2", "r2"])
    }

    /// Bug 2 and a second render: each turn keeps its own card where it first showed, the job status running ahead
    /// of the events never moves it onto an earlier turn, and the first video stays in the history.
    func testEachTurnKeepsItsCardAndTheFirstVideoStaysInHistory() {
        let base = [
            turnEvent("u1", 1, "t1", "user_message", "Make a video", role: "user"),
            turnEvent("d1", 2, "t1", "draft_applied", "Here is the plan"),
            turnEvent("q1", 3, "t1", "approval_requested"),
        ]
        let render1 = [turnEvent("a1", 4, "t1", "approval_approved", role: "system"), turnEvent("rq1", 5, "t1", "render_queued", role: "system")]
        let ready1 = [turnEvent("g1", 6, "t1", "generation_ready", extra: ["job_id": .string("job-1")]),
                      turnEvent("rv1", 7, "t1", "assistant_review", "Your first cut", extra: ["job_id": .string("job-1"), "render_generation_id": .string("gen-1")])]
        let ask2 = [turnEvent("u2", 8, "t2", "user_message", "Make it shorter", role: "user"),
                    turnEvent("d2", 9, "t2", "draft_applied", "A shorter cut"), turnEvent("q2", 10, "t2", "approval_requested")]
        let render2 = [turnEvent("a2", 11, "t2", "approval_approved", role: "system"), turnEvent("rq2", 12, "t2", "render_queued", role: "system")]
        let ready2 = [turnEvent("g2", 13, "t2", "generation_ready", extra: ["job_id": .string("job-2")]),
                      turnEvent("rv2", 14, "t2", "assistant_review", "Your shorter cut", extra: ["job_id": .string("job-2"), "render_generation_id": .string("gen-2")])]
        let steps = [
            Step(events: base, phase: .direction, turnID: "t1"),
            Step(events: base, phase: .rendering, turnID: "t1"),
            Step(events: base + render1, phase: .rendering),
            Step(events: base + render1 + ready1, phase: .ready),
            Step(events: base + render1 + ready1 + ask2.prefix(1), phase: .ready),
            Step(events: base + render1 + ready1 + ask2, phase: .direction, turnID: "t2"),
            Step(events: base + render1 + ready1 + ask2, phase: .rendering, turnID: "t2"),
            Step(events: base + render1 + ready1 + ask2 + render2, phase: .rendering),
            Step(events: base + render1 + ready1 + ask2 + render2 + ready2, phase: .ready),
        ]
        let shown = assertAppendOnly(steps)
        XCTAssertEqual(rows(Step(events: base + render1 + ready1 + ask2 + render2 + ready2, phase: .ready)).map(\.id), shown.last,
                       "a relaunch keeps the live order")
    }

    /// Bug 3: an ask held behind an open one appears after the answer that released it, never above it.
    func testHeldAskAppearsAfterTheAnswerThatReleasedIt() {
        let reply = ChatPendingMessage(content: "The second one", clientEventID: "c3", afterSequence: 3, id: pendingID(3))
        let events = [
            event(id: "u1", sequence: 1, role: "user", type: "user_message", content: "Make a video"),
            event(id: "m1", sequence: 2, role: "assistant", type: "assistant_question", content: "Which look?"),
            event(id: "m2", sequence: 3, role: "assistant", type: "assistant_question", content: "Which moments?"),
        ]
        let answered = event(id: "e3", sequence: 4, role: "user", type: "user_message", content: "The second one", clientEventID: "c3")
        let asks: [String: [AskFold.Ask]] = ["m1": [.init(id: "c1", kind: .choice, closer: .confirmedReply)],
                                             "m2": [.init(id: "q2", kind: .moment, closer: .answer("q2"))]]
        let steps = [
            Step(events: events, asks: asks),
            Step(events: events, pending: [reply], asks: asks),
            Step(events: events + [answered], sent: [reply], asks: asks),
        ]
        let shown = assertAppendOnly(steps)
        XCTAssertEqual(shown.last, ["u1", "m1", reply.transcriptMessage.id, "m2"])
        XCTAssertEqual(rows(Step(events: events + [answered], asks: asks)).map(\.id), ["u1", "m1", "e3", "m2"], "a relaunch keeps the live order")
    }

    /// An ask answered before the one in front of it (a structured answer for the held card) shows after that answer.
    func testAskAnsweredOutOfOrderShowsAfterItsAnswer() {
        let answer = ChatPendingMessage(content: "Moments 2 and 3", clientEventID: "c3", afterSequence: 3, id: pendingID(4))
        let events = [
            event(id: "m1", sequence: 2, role: "assistant", type: "assistant_question", content: "Which look?"),
            event(id: "m2", sequence: 3, role: "assistant", type: "assistant_question", content: "Which moments?"),
        ]
        let asks: [String: [AskFold.Ask]] = ["m1": [.init(id: "c1", kind: .choice, closer: .confirmedReply)],
                                             "m2": [.init(id: "q2", kind: .moment, closer: .answer("q2"))]]
        let answers: [String: Set<AskFold.AnswerKey>] = [answer.transcriptMessage.id: [.init(kind: .moment, value: "q2")]]
        let shown = assertAppendOnly([
            Step(events: events, asks: asks),
            Step(events: events, pending: [answer], asks: asks, answers: answers),
        ])
        XCTAssertEqual(shown.last, ["m1", answer.transcriptMessage.id, "m2"])
    }

    /// Bug 4: the format prompt and the proposal a card stood for come back in the card's place, not above it.
    func testCardsTurnBackIntoTheMessagesTheyStoodFor() {
        let prompt = event(id: "fp", sequence: 1, role: "assistant", type: "format_prompt", content: "What are you making?")
        let chosen = event(id: "sf", sequence: 2, role: "user", type: "action_select_format", content: nil, payload: ["format": .string("montage")])
        assertAppendOnly([
            Step(events: [prompt], phase: .format),
            Step(events: [prompt, chosen], phase: .footage),
        ])
    }

    /// Bug 4: a neutral draft the same turn's review repeats is filled in by that review in its own place.
    func testReviewFillsInTheNeutralDraftInPlace() {
        let neutral: [String: JSONValue] = [
            "requirement_id": .string("hook"), "status": .string("partial"), "verification": .string("unchecked"),
            "reason": .string("I can't verify this one automatically yet."),
        ]
        let draft = turnEvent("draft", 2, "turn", "draft_applied", "Have a look at these in the video:",
                              extra: ["changes": .array([]), "render_requested": .bool(false), "requirement_receipts": .array([.object(neutral)])])
        let review = turnEvent("review", 3, "turn", "assistant_review", "Have a look at these in the video:\n- Must visit night out spot in London",
                               extra: ["requirement_receipts": .array([.object(neutral)])])
        let shown = assertAppendOnly([Step(events: [draft]), Step(events: [draft, review])])
        XCTAssertEqual(shown.last?.count, 1, "the review's lines are drawn once")
    }

    /// Bug 4: a completed thought loaded after the transcript is drawn sits inside its request's row.
    func testCompletedThoughtLoadedLaterInsertsNoRow() {
        let thought = KriaThoughtSummary(id: "thought-1", clientRequestID: "c1", status: .completed, text: "I matched the pace.",
                                         startedAt: .now, durationMS: 1200)
        let events = [event(id: "u1", sequence: 1, role: "user", type: "user_message", content: "Make it quicker", clientEventID: "c1"),
                      event(id: "r1", sequence: 2, role: "assistant", type: "assistant_response", content: "Done")]
        assertAppendOnly([Step(events: events), Step(events: events, thoughts: ["c1": [thought]])])
    }

    /// Bug 5: the sent bubble keeps its row when the server acknowledges it, even after an event landed below it.
    func testSentBubbleKeepsItsRowWhenAcknowledged() {
        let sent = ChatPendingMessage(content: "Make it warm", clientEventID: "c1", afterSequence: 2, id: pendingID(5))
        let history = [event(id: "u0", sequence: 1, role: "user", type: "user_message", content: "Hi"),
                       event(id: "r0", sequence: 2, role: "assistant", type: "assistant_response", content: "Hello")]
        let late = event(id: "e3", sequence: 3, role: "assistant", type: "assistant_response", content: "One more thing")
        let acknowledged = event(id: "u1", sequence: 4, role: "user", type: "user_message", content: "Make it warm", clientEventID: "c1")
        let shown = assertAppendOnly([
            Step(events: history, pending: [sent]),
            Step(events: history + [late], pending: [sent]),
            Step(events: history + [late, acknowledged], sent: [sent]),
        ])
        XCTAssertEqual(shown.last, ["u0", "r0", sent.transcriptMessage.id, "e3"])
        XCTAssertEqual(rows(Step(events: history + [late, acknowledged])).map(\.id), ["u0", "r0", "e3", "u1"],
                       "a relaunch has no bubble to keep, so it reads the server's order")
    }

    /// A delta and the full projection that repeats it give one chat.
    func testDeltaThenFullProjectionMatchesOneFullProjection() {
        let first = [event(id: "u1", sequence: 1, role: "user", type: "user_message", content: "Hi"),
                     event(id: "r1", sequence: 2, role: "assistant", type: "assistant_response", content: "Hello")]
        let delta = [event(id: "u2", sequence: 3, role: "user", type: "user_message", content: "Warmer")]
        var live = ChatEventLog()
        live.merge(first)
        live.merge(delta)
        live.merge(first + delta)
        var full = ChatEventLog()
        full.merge(first + delta)
        XCTAssertEqual(rows(Step(events: live.events)).map(\.id), rows(Step(events: full.events)).map(\.id))
        assertAppendOnly([Step(events: first), Step(events: live.events)])
    }

    /// A waiting message the creator removed never joins the chat.
    func testWaitingMessageRemovedWhileItWaitedNeverShows() {
        let first = turnEvent("u1", 1, "t1", "user_message", "Make a video", role: "user")
        let queued = turnEvent("m2", 2, "t2", "user_message", "Make it blue", role: "user",
                               extra: ["turn_status": .string("queued"), "queued_behind_turn_id": .string("t1")])
        let removed = turnEvent("x2", 3, "t2", "turn_cancelled", role: "system", extra: ["removed_while_waiting": .bool(true)])
        let reply = turnEvent("r1", 4, "t1", "assistant_response", "Here is the first idea")
        let shown = assertAppendOnly([Step(events: [first, queued]), Step(events: [first, queued, removed, reply])])
        XCTAssertEqual(shown.last, ["u1", "r1"])
    }

    private func event(
        id: String,
        sequence: Int,
        role: String,
        type: String,
        content: String?,
        clientEventID: String? = nil,
        payload: [String: JSONValue]? = nil
    ) -> ThreadEvent {
        ThreadEvent(
            id: id,
            sequence: sequence,
            revision: sequence,
            role: role,
            eventType: type,
            content: content,
            payload: payload,
            createdAt: Date(timeIntervalSince1970: TimeInterval(sequence)),
            clientEventID: clientEventID
        )
    }
}
