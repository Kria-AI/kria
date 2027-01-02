import XCTest
@testable import Kria

/// KRI-125: the rules behind "start uploading while choosing" and "show what's already chosen",
/// exercised without SwiftUI or the network.
@MainActor final class PhotoSelectionTests: XCTestCase {
    // MARK: diff

    func testDiffSplitsAddedFromRemovedAndKeepsPickerOrder() {
        let diff = PhotoSelectionDiff(current: ["c", "a", "d"], known: ["a", "b"])
        XCTAssertEqual(diff.added, ["c", "d"], "new picks start uploading in the order they were chosen")
        XCTAssertEqual(diff.removed, ["b"])
        XCTAssertFalse(diff.isEmpty)
    }

    func testDiffOfAnUnchangedSelectionIsEmpty() {
        XCTAssertTrue(PhotoSelectionDiff(current: ["a", "b"], known: ["b", "a"]).isEmpty,
                      "seeding the picker with what is already chosen must not look like a change")
    }

    // MARK: Apple's continuous picker (KRI-1981 follow-up)

    // Reopening the upload picker passes the earlier clips as `preselectedAssetIdentifiers`. iOS 26.1-26.3 ignore
    // that list (hosted CI, iOS 26.2: six earlier clips drawn unchecked; the first new tap returned only that clip, and
    // all six were detached with their Retry tiles). iOS 26.5 draws and returns them.
    // Failure modes, written before the fix:
    // 1. A callback without the earlier clips (preselection ignored) detaches every earlier clip and its Retry tile.
    // 2. A tap on an earlier clip the picker drew unchecked reads as "only this one" and drops the others.
    // 3. An empty callback (Apple's cancel delivers one) drops earlier clips.
    // 4. A callback that drops several clips at once (a glitch, a teardown) detaches them all: one tap changes one cell.
    // 5. A result without an asset identifier reads as the untick of the clip it may stand for.
    // 6. A missing item provider reads as an untick (preselected results never carry one): the reading takes
    //    identifiers only, so a provider cannot reach it.
    // 7. Kept earlier clips plus new picks pass the role's limit (6, 10, 16, 20), or a pick that did not fit still
    //    counts, or leaves without the count showing it.
    // 8. A pick that did not fit, which Apple failed to deselect, hides a later untick or is added past the limit.
    // 9. A real untick stops working: a clip ticked and unticked in one visit, with the preselection ignored or
    //    honoured, or (Tadic, 22:02) the creator's first action unticking a clip the picker drew as checked.
    // 10. The rule that lets a first untick through misfires where the preselection was ignored: with two earlier
    //     clips, a first tap returning one of them looks exactly like the untick of the other.
    // 11. A single-slot picker (limit 1, no preselection is passed) stops replacing its clip, or an empty first
    //     callback drops it.
    // 12. New picks stop uploading in the order chosen, or a picker that honours the preselection behaves differently.
    // Review of 7fcef1df1 (Tadic, 22:40):
    // 13. An incomplete callback, then a complete one, reads as the untick of a clip only the incomplete one showed.
    // 14. The creator's deliberate last untick (one clip, then `[]`) stops working.
    // 15. A `[]` that Cancel or a teardown delivers reads as that last untick, or any callback after Cancel, Done or a
    //     teardown changes the selection (Cancel has put the opening selection back).
    // 16. Cancel after picks or unticks restores only the count: the ledger has already let an earlier clip go (upload
    //     cancelled or detached, Retry tile pruned) and Cancel picks it again as a new upload. Ledger level:
    //     `BackgroundUploadRetryTests`, "KRI-1981 Cancel puts the ledger back".
    // Review of 331bee8a3 (Tadic, 23:18), at the role's limit: untick an attached clip, pick its replacement, then Done.
    // 17. The replacement starts at once and its reservation reaches a project the unticked clip still fills (it is
    //     only let go at Done), so the server refuses it; or it is reserved before that clip's removal is confirmed.
    // 18. It starts although that clip's removal was refused, or it stays chosen and a later re-diff starts it.
    // 19. Cancel leaves it started, or has touched the original clip.
    // 20. A pick that fits still waits: this visit's picks stop starting at once when the project has room.
    // 21. A re-diff while the removal runs starts it a second time, or hands it to a second removal run.
    //     Ledger level (17-19): `BackgroundUploadRetryTests`, "KRI-1981 a replacement at the limit".

    private let earlier = ["e1", "e2", "e3", "e4", "e5", "e6"]

    /// One visit: Kria's selection starts at the preselection (or `current`) and takes each outcome, as the
    /// coordinator writes it back. `closesBefore`: the sheet closes before that callback arrives, by Cancel, which puts
    /// the opening selection back, or (`cancelled: false`) by Done or a teardown, which leave it as it is.
    private func visit(_ callbacks: [[String?]], preselected: [String], current: [String]? = nil, limit: Int = 10,
                       closesBefore closing: Int? = nil, cancelled: Bool = true) -> [ContinuousPickerSelection.Outcome] {
        var picker = ContinuousPickerSelection(preselected: preselected, limit: limit)
        let opening = current ?? preselected
        var selection = opening
        return callbacks.enumerated().map { index, returned in
            if index == closing {
                picker.close()
                if cancelled { selection = opening }
            }
            let outcome = picker.receive(returned, current: selection)
            selection = outcome.selection
            return outcome
        }
    }

    private func without(_ id: String, _ ids: [String]) -> [String] { ids.filter { $0 != id } }

    func testAPickerThatIgnoresThePreselectionKeepsEveryEarlierClip() {
        let outcomes = visit([["new"], ["new", "new2"]], preselected: earlier)
        XCTAssertEqual(outcomes.map(\.selection), [earlier + ["new"], earlier + ["new", "new2"]],
                       "hosted 26.2 returned only the new clip, and all six earlier clips were detached")
        XCTAssertEqual(outcomes.map(\.refused), [[], []])
    }

    /// The working-preselection control (iOS 26.5 returned the preselection, in its order, then each new pick).
    func testAPickerThatHonoursThePreselectionAddsOnlyTheNewPicks() {
        let five = Array(earlier.prefix(5))
        let outcomes = visit([five + ["new"], five + ["new", "new2"]], preselected: five)
        XCTAssertEqual(outcomes.map(\.selection), [five + ["new"], five + ["new", "new2"]])
    }

    /// Tadic (22:02): the creator's first action unticks a clip the picker drew as checked. With three or more earlier
    /// clips the callback is the preselection, in its order, minus that one clip; a picker that drew nothing returns
    /// one clip after one tap, so this can only be the untick.
    func testUntickingAClipThePickerDrewAsCheckedFirstRemovesIt() {
        XCTAssertEqual(visit([without("e3", earlier)], preselected: earlier).last?.selection, without("e3", earlier))
        let album = ["v0", "v1", "v2"]
        XCTAssertEqual(visit([["v0", "v2"]], preselected: album).last?.selection, ["v0", "v2"], "the album reopened with three")
    }

    func testATapOnAnEarlierClipThePickerDrewUncheckedKeepsTheOthers() {
        let outcomes = visit([["e2"], [], ["e2"]], preselected: earlier)
        XCTAssertEqual(outcomes[0].selection, earlier, "the tap only shows what was already chosen")
        XCTAssertEqual(outcomes[1].selection, without("e2", earlier), "returned, then dropped: a real untick")
        XCTAssertEqual(outcomes[2].selection, without("e2", earlier) + ["e2"])
        let album = ["v0", "v1", "v2"]
        XCTAssertEqual(visit([["v1"]], preselected: album).last?.selection, album, "the album reopened with three")
    }

    /// With two earlier clips, "drawn checked, one unticked" and "drawn unchecked, the other tapped" return the same
    /// list. Both stay: detaching on a guess is the bug. The creator still sees the true count.
    func testTwoEarlierClipsWithOneReturnedFirstKeepsBoth() {
        XCTAssertEqual(visit([["z"]], preselected: ["x", "z"]).last?.selection, ["x", "z"])
    }

    func testAFirstCallbackThatIsNotThePreselectionLessOneKeepsTheMissingClips() {
        XCTAssertEqual(visit([["e1", "e3", "e5", "e6"]], preselected: earlier).last?.selection, earlier, "two missing")
        XCTAssertEqual(visit([["e2", "e1", "e4", "e5", "e6"]], preselected: earlier).last?.selection, earlier,
                       "not in the preselection's order")
        XCTAssertEqual(visit([["e1", "e2", "e4", "e5", "e6", "new"]], preselected: earlier).last?.selection, earlier + ["new"],
                       "one missing and one added is two changes")
    }

    func testAClipTickedAndUntickedInOneVisitLeaves() {
        XCTAssertEqual(visit([["new"], []], preselected: earlier).last?.selection, earlier, "preselection ignored")
        XCTAssertEqual(visit([earlier + ["new"], earlier], preselected: earlier).last?.selection, earlier, "preselection honoured")
        XCTAssertEqual(visit([earlier + ["new"], without("e1", earlier) + ["new"]], preselected: earlier).last?.selection,
                       without("e1", earlier) + ["new"], "an earlier clip the picker returned, unticked later")
    }

    /// Apple's cancel delivers an empty list; so can a glitch. None of it is a tap.
    func testAnEmptyCallbackNeverDropsEarlierClips() {
        XCTAssertEqual(visit([[]], preselected: ["only"]).last?.selection, ["only"])
        XCTAssertEqual(visit([[]], preselected: earlier).last?.selection, earlier)
        XCTAssertEqual(visit([earlier + ["new"], []], preselected: earlier).last?.selection, earlier + ["new"],
                       "seven clips cannot leave in one tap")
    }

    func testACallbackThatDropsSeveralClipsAtOnceKeepsThem() {
        let outcomes = visit([earlier + ["n1"], ["e3", "e4", "e5", "e6", "n1"], ["e3", "e4", "e5", "e6", "n1", "n2"]],
                             preselected: earlier)
        XCTAssertEqual(outcomes.map(\.selection), [earlier + ["n1"], earlier + ["n1"], earlier + ["n1", "n2"]])
    }

    func testAResultWithoutAnIdentifierIsNoEvidenceOfAnUntick() {
        let unidentified: [String?] = [nil]
        let laterShort: [String?] = unidentified + without("e1", earlier).map(Optional.some) + ["new"]
        XCTAssertEqual(visit([earlier + ["new"], laterShort], preselected: earlier).last?.selection, earlier + ["new"])
        let firstShort: [String?] = unidentified + without("e1", earlier).map(Optional.some)
        XCTAssertEqual(visit([firstShort], preselected: earlier).last?.selection, earlier)
    }

    /// Tadic (22:40): a removal needs two complete callbacks in a row. An incomplete one breaks the chain, so the next
    /// complete one cannot drop a clip it did not also see completely before.
    func testAnIncompleteCallbackIsNoEvidenceForTheNextCompleteOne() {
        let three = ["A", "B", "C"]
        XCTAssertEqual(visit([["A", "B", nil], ["A"]], preselected: three).last?.selection, three,
                       "B was only ever in an incomplete callback")
        XCTAssertEqual(visit([["A", "B", nil], ["A"], []], preselected: three).last?.selection, ["B", "C"],
                       "two complete callbacks in a row: A was unticked")
        let gap: [String?] = [nil] + without("e1", earlier).map(Optional.some) + ["new"]
        XCTAssertEqual(visit([earlier + ["new"], gap, without("e1", earlier) + ["new"]], preselected: earlier).last?.selection,
                       earlier + ["new"], "the callback before the drop was incomplete")
    }

    /// Tadic (22:40): `[]` after a callback of one clip is the creator unticking that last clip, but only while the
    /// sheet is open. Apple's cancel delivers `[]` too, and after Kria's Cancel, Done or a teardown no callback changes
    /// the selection: Cancel has put the opening selection back.
    func testAnEmptyCallbackIsTheLastUntickOnlyWhileTheSheetIsOpen() {
        XCTAssertEqual(visit([["e2"], []], preselected: earlier).last?.selection, without("e2", earlier), "open: the last untick")
        XCTAssertEqual(visit([["new"], []], preselected: earlier).last?.selection, earlier)
        XCTAssertEqual(visit([["e2"], []], preselected: earlier, closesBefore: 1).last?.selection, earlier, "after Cancel")
        XCTAssertEqual(visit([["new"], []], preselected: earlier, closesBefore: 1).last?.selection, earlier,
                       "after Cancel, which put the opening selection back")
        XCTAssertEqual(visit([["new"], []], preselected: earlier, closesBefore: 1, cancelled: false).last?.selection,
                       earlier + ["new"], "after Done or a teardown")
        XCTAssertEqual(visit([["new"], ["new", "late"]], preselected: earlier, closesBefore: 1, cancelled: false).last?.selection,
                       earlier + ["new"], "nothing is added once the sheet has closed either")
    }

    func testNewPicksStopAtTheRolesLimitCountingTheClipsKept() {
        for limit in [6, 10, 16, 20] {
            let kept = (1...limit - 2).map { "e\($0)" }
            let outcomes = visit([["a"], ["a", "b"], ["a", "b", "c"]], preselected: kept, limit: limit)
            XCTAssertEqual(outcomes.last?.selection, kept + ["a", "b"], "limit \(limit)")
            XCTAssertEqual(outcomes.map(\.refused), [[], [], ["c"]], "limit \(limit): the picker is told to deselect it")
            let together = visit([["a", "b", "c"]], preselected: kept, limit: limit).last
            XCTAssertEqual(together?.selection, kept + ["a", "b"], "limit \(limit), three in one callback")
            XCTAssertEqual(together?.refused, ["c"])
        }
    }

    func testAPickThatDidNotFitDoesNotHideALaterUntick() {
        let kept = (1...8).map { "e\($0)" }
        // Apple left "c" checked after being told to deselect it, then the creator unticks "a".
        let stillShown = visit([["a"], ["a", "b"], ["a", "b", "c"], ["b", "c"]], preselected: kept)
        XCTAssertEqual(stillShown.map(\.refused), [[], [], ["c"], []])
        XCTAssertEqual(stillShown.last?.selection, kept + ["b", "c"], "a leaves, and c, still checked, now fits")
        // Apple did deselect "c" (no callback for it), then the creator unticks "a".
        let deselected = visit([["a"], ["a", "b"], ["a", "b", "c"], ["b"]], preselected: kept)
        XCTAssertEqual(deselected.last?.selection, kept + ["b"])
    }

    /// With a limit of 1 the picker gets no preselection (Apple's rule) and is one slot: a pick replaces the clip there.
    func testASingleSlotPickReplacesTheClipThere() {
        XCTAssertEqual(visit([["new"]], preselected: [], current: ["old"], limit: 1).last?.selection, ["new"])
        XCTAssertEqual(visit([[]], preselected: [], current: ["old"], limit: 1).last?.selection, ["old"])
    }

    /// Tadic (23:18): at the role's limit an unticked earlier clip keeps its place until Done, so a pick that needs that
    /// place waits for it rather than send a reservation the full project refuses. Picks that fit start at once.
    func testAPickPastTheRoomWaitsForThePlaceAnUntickedEarlierClipHolds() {
        let opening = ["e1", "e2"]
        var visit = PhotoPickerVisit()
        visit.open(ledger: opening)
        let full = visit.changes(selection: ["e2", "new"], ledger: opening, room: 0)
        XCTAssertEqual(full.add, [], "nothing is sent while e1 still holds its place")
        XCTAssertEqual(full.remove, [], "e1 waits for Done")
        XCTAssertEqual(full.afterRemovals, [], "the sheet is open: the pick waits, ticked")
        XCTAssertEqual(full.kept, ["e1", "e2", "new"])
        XCTAssertEqual(visit.changes(selection: ["e2", "new"], ledger: opening, room: 1).add, ["new"], "room for it: it starts now")
        XCTAssertEqual(visit.changes(selection: ["e2", "new", "more"], ledger: opening, room: 0).add, ["more"],
                       "one place is held, so only one pick waits; one past it starts, and the server answers it, as before")
        XCTAssertTrue(visit.changes(selection: opening, ledger: opening, room: 0).isEmpty, "Cancel: nothing waits or starts")

        visit.close()   // Done
        let done = visit.changes(selection: ["e2", "new"], ledger: opening, room: 0)
        XCTAssertEqual(done.remove, ["e1"])
        XCTAssertEqual(done.add, [])
        XCTAssertEqual(done.afterRemovals, ["new"], "it starts in e1's place once e1 is out")

        // While that removal runs, a re-diff neither starts the pick nor hands it to a second run.
        visit.handOver(done.afterRemovals)
        let during = visit.changes(selection: ["e2", "new"], ledger: opening, room: 0)
        XCTAssertEqual(during.add, [])
        XCTAssertEqual(during.afterRemovals, [])
        XCTAssertEqual(during.kept, ["e2", "new"])
        visit.release(done.afterRemovals)
        XCTAssertEqual(visit.changes(selection: ["e2", "new"], ledger: opening, room: 0).afterRemovals, ["new"])
    }

    // MARK: ledger reconciliation

    private func entry(_ id: String, _ mediaID: String?, role: CreationMediaRole = .clip, itemID: String? = nil, boundAt: Date? = nil) -> PhotoSelectionEntry {
        PhotoSelectionEntry(assetIdentifier: id, recordID: UUID(), mediaID: mediaID, role: role,
                            itemID: ProjectPhotoSelection.scopedItemID(role: role, itemID: itemID), boundAt: boundAt)
    }

    private func ledger(_ entries: PhotoSelectionEntry...) -> ProjectPhotoSelection {
        var selection = ProjectPhotoSelection()
        for entry in entries {
            selection.entries[ProjectPhotoSelection.key(role: entry.role, itemID: entry.itemID, assetIdentifier: entry.assetIdentifier)] = entry
        }
        return selection
    }

    func testPreselectedIncludesInFlightAndStillAttachedButNotRemovedMedia() {
        let selection = ledger(entry("uploading", nil), entry("attached", "media-1"), entry("removed-on-web", "media-2"))
        XCTAssertEqual(selection.preselected(role: .clip, attachedMediaIDs: ["media-1"]), ["attached", "uploading"],
                       "an entry whose clip is gone must stop counting, or it could never be added again")
    }

    func testPreselectedIsScopedToTheRole() {
        let selection = ledger(entry("clip", nil, role: .clip), entry("visual", nil, role: .visual))
        XCTAssertEqual(selection.preselected(role: .visual, attachedMediaIDs: []), ["visual"])
    }

    /// B-roll of your own footage: the same video is a clip and a visual. Those are two choices; one
    /// must not overwrite or hide the other.
    func testTheSameAssetAsAClipAndAsAVisualAreIndependentChoices() {
        let selection = ledger(entry("shared", "clip-media", role: .clip), entry("shared", nil, role: .visual, itemID: "item-1"))
        XCTAssertEqual(selection.entries.count, 2)
        XCTAssertEqual(selection.preselected(role: .clip, attachedMediaIDs: ["clip-media"]), ["shared"])
        XCTAssertEqual(selection.preselected(role: .visual, itemID: "item-1", attachedMediaIDs: []), ["shared"])
    }

    func testVisualsAreScopedToTheirPlanItemButClipsAreNot() {
        let selection = ledger(entry("v", nil, role: .visual, itemID: "item-1"), entry("c", nil, role: .clip, itemID: "item-1"))
        XCTAssertEqual(selection.preselected(role: .visual, itemID: "item-2", attachedMediaIDs: []), [], "another item's visual pool")
        XCTAssertEqual(selection.preselected(role: .visual, itemID: "item-1", attachedMediaIDs: []), ["v"])
        XCTAssertEqual(selection.preselected(role: .clip, itemID: "anything", attachedMediaIDs: []), ["c"], "clips belong to the project")
    }

    /// Between "bound" and "visible in the attached list" (fetched separately, over the network for
    /// visuals) the picker's still-ticked asset would look newly chosen and the next tap would upload
    /// it a second time.
    func testABoundAssetKeepsCountingAsChosenBrieflyWhileTheAttachedListCatchesUp() {
        let now = Date()
        let justBound = entry("a", "media-1", boundAt: now.addingTimeInterval(-5))
        XCTAssertTrue(justBound.isLive(attachedMediaIDs: [], now: now), "attached list hasn't caught up yet")
        let longAgo = entry("a", "media-1", boundAt: now.addingTimeInterval(-(ProjectPhotoSelection.bindGrace + 1)))
        XCTAssertFalse(longAgo.isLive(attachedMediaIDs: [], now: now), "past the grace window, absence means it was removed")
        XCTAssertTrue(longAgo.isLive(attachedMediaIDs: ["media-1"], now: now), "and being attached always counts")
        XCTAssertFalse(entry("a", "media-1", boundAt: nil).isLive(attachedMediaIDs: [], now: now), "never bound recently")
    }

    func testLedgerRoundTripsThroughJSON() throws {
        let original = ledger(entry("asset", "media-1", boundAt: Date(timeIntervalSince1970: 1_700_000_000)))
        let decoded = try JSONDecoder().decode(ProjectPhotoSelection.self, from: JSONEncoder().encode(original))
        XCTAssertEqual(decoded, original)
    }

    // MARK: display name

    func testDisplayFilenameStripsThePhotosExportPrefix() {
        let name = "\(UUID().uuidString)-IMG_0042.MOV"
        XCTAssertEqual(BackgroundUploadCoordinator.displayFilename(name), "IMG_0042.MOV")
        XCTAssertEqual(BackgroundUploadCoordinator.displayFilename("IMG_0042.MOV"), "IMG_0042.MOV")
        XCTAssertEqual(BackgroundUploadCoordinator.displayFilename("my-holiday-video.mov"), "my-holiday-video.mov", "a dash alone is not a prefix")
        let bare = UUID().uuidString
        XCTAssertEqual(BackgroundUploadCoordinator.displayFilename(bare), bare, "a bare UUID with no name after it is left alone")
    }

    func testAttachedMediaShowsTheNameTheCreatorKnows() {
        // KRI-518: the server echoes the upload's own name back; the chat showed "F7B6D371-1487-4CDF-8668-74…".
        let media = CreationAttachedMedia.parse(["media": .array([
            .object(["media_id": .string("analysis-proxy-ios-1.mp4"), "filename": .string("F7B6D371-1487-4CDF-8668-7458EC781355-T2_01_footage.mp4")]),
            .object(["media_id": .string("ios-2.m4a"), "kind": .string("audio"), "filename": .string("voiceover.m4a")]),
            .object(["media_id": .string("asset-3")]),
        ])])
        XCTAssertEqual(media.map(\.displayName), ["T2_01_footage.mp4", "voiceover.m4a", "Attached media"])
        XCTAssertEqual(media[0].filename, "F7B6D371-1487-4CDF-8668-7458EC781355-T2_01_footage.mp4", "the stored name is untouched")
    }

    // MARK: admission gate

    func testGateAdmitsUpToItsLimitThenQueues() async throws {
        let gate = UploadAdmissionGate(limit: 2)
        try await gate.acquire()
        try await gate.acquire()
        XCTAssertEqual(gate.activeCount, 2)

        let third = Task { try await gate.acquire() }
        while gate.waitingCount < 1 { await Task.yield() }
        XCTAssertEqual(gate.activeCount, 2, "a third caller waits instead of running")

        gate.release()
        try await third.value
        XCTAssertEqual(gate.activeCount, 2, "the freed slot passes straight to the waiter")
        XCTAssertEqual(gate.waitingCount, 0)
    }

    func testGateWakesWaitersInArrivalOrder() async throws {
        let gate = UploadAdmissionGate(limit: 1)
        try await gate.acquire()
        let log = OrderLog()
        var tasks: [Task<Void, Error>] = []
        for index in 1...3 {
            tasks.append(Task { @MainActor in
                try await gate.acquire()
                log.values.append(index)
                gate.release()
            })
            while gate.waitingCount < index { await Task.yield() }   // enqueue them in a known order
        }

        gate.release()
        for task in tasks { try await task.value }

        XCTAssertEqual(log.values, [1, 2, 3], "uploads must start in the order the user chose them")
        XCTAssertEqual(gate.activeCount, 0)
    }

    func testCancelledWaiterLeavesTheQueueAndNeverHoldsASlot() async throws {
        let gate = UploadAdmissionGate(limit: 1)
        try await gate.acquire()
        let waiter = Task { try await gate.acquire() }
        while gate.waitingCount < 1 { await Task.yield() }

        waiter.cancel()
        do {
            try await waiter.value
            XCTFail("a cancelled waiter must throw")
        } catch { XCTAssertTrue(error is CancellationError) }

        XCTAssertEqual(gate.waitingCount, 0)
        XCTAssertEqual(gate.activeCount, 1, "the running caller's slot is untouched")
        gate.release()
        XCTAssertEqual(gate.activeCount, 0, "and nothing was leaked: the slot is genuinely free")
    }

    func testAlreadyCancelledCallerNeverTakesASlot() async {
        let gate = UploadAdmissionGate(limit: 1)
        let task = Task { try await gate.acquire() }
        task.cancel()
        _ = try? await task.value
        XCTAssertEqual(gate.activeCount, 0)
    }

    func testGateLimitIsAtLeastOne() async throws {
        let gate = UploadAdmissionGate(limit: 0)
        try await gate.acquire()
        XCTAssertEqual(gate.activeCount, 1, "a zero limit would deadlock every upload")
    }
}

/// Shared by two main-actor closures; a captured `var` would not be allowed under Swift 6.
@MainActor private final class OrderLog { var values: [Int] = [] }
