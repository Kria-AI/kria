import XCTest
@testable import Kria

final class NativeMontageLayoutProposalTests: XCTestCase {
    func testCandidateBuildsDetachedThreePanelSectionWithoutChangingTimelineLength() throws {
        let document = fixtureDocument()
        let proposal = try proposal(layout: "three_way_split")

        let candidate = try XCTUnwrap(proposal.candidate(in: document, photoSlots: []))

        XCTAssertEqual(document.splitScreenSections, [])
        XCTAssertEqual(candidate.document.splitScreenSections.count, 1)
        XCTAssertEqual(candidate.document.splitScreenSections[0].panelCount, 3)
        XCTAssertNil(candidate.document.splitScreenSections[0].presentation)
        XCTAssertTrue(candidate.document.splitScreenIsValid)
        XCTAssertEqual(totalDuration(candidate.document), totalDuration(document), accuracy: 0.001)
        XCTAssertEqual(candidate.document.clips[0].id, "a")
        XCTAssertEqual(candidate.document.clips[0].raw["muted"], .bool(false))
        XCTAssertEqual(candidate.document.clips[1].raw["muted"], .bool(true))
        XCTAssertEqual(candidate.document.clips[2].raw["muted"], .bool(true))
        XCTAssertEqual(candidate.document.clips[3].inS, 1.5, accuracy: 0.001)
        XCTAssertNil(candidate.document.clips[3].splitSectionID)
    }

    func testCandidateKeepsAStillSourceAtItsOriginalSourcePosition() throws {
        var document = fixtureDocument()
        document.clips[0].inS = 7
        let proposal = try proposal(layout: "postcards")

        let candidate = try XCTUnwrap(proposal.candidate(in: document, photoSlots: ["a"]))

        XCTAssertEqual(candidate.document.clips[3].inS, 7, accuracy: 0.001)
        XCTAssertEqual(candidate.document.splitScreenSections[0].presentation, .postcards)
        XCTAssertEqual(candidate.document.splitScreenSections[0].panelOffsets?.count, 3)
    }

    func testCandidateRejectsStaleOrComplexAnchorInsteadOfChangingTheTimeline() throws {
        var transitioned = fixtureDocument()
        transitioned.clips[0].transitionAfter = "crossfade"
        XCTAssertNil(try proposal().candidate(in: transitioned, photoSlots: []))

        var sourceWindow = fixtureDocument()
        sourceWindow.clips[0].raw["source_end_s"] = .number(3)
        XCTAssertNil(try proposal().candidate(in: sourceWindow, photoSlots: []))

        XCTAssertNil(try proposal(start: 0.1).candidate(in: fixtureDocument(), photoSlots: []))
    }

    func testProposalDecoderRejectsUnknownFieldsAndSectionWireRejectsInvalidCreativeShape() throws {
        let malformed = #"{"layout":"postcards","anchor_slot_id":"a","source_slot_ids":["a","b","c"],"start_s":0,"duration_s":1.5,"is_advisory":true,"extra":true}"#.data(using: .utf8)!
        XCTAssertThrowsError(try JSONDecoder().decode(NativeMontageLayoutProposal.self, from: malformed))

        let invalid: JSONValue = .object([
            "id": .string("creative"), "duration_s": .number(1.5), "panel_count": .number(2),
            "presentation": .string("postcards"),
            "panel_offsets": .array([.object(["x": .number(0), "y": .number(0)])])
        ])
        XCTAssertNil(EditorSplitScreenSection(json: invalid))
    }

    func testContactSheetRevealKeepsTheAnchorPanelAcrossItsFinalThird() throws {
        let candidate = try XCTUnwrap(try proposal(layout: "contact_sheet_reveal").candidate(in: fixtureDocument(), photoSlots: []))
        let section = try XCTUnwrap(candidate.document.splitScreenSections.first)
        XCTAssertEqual(section.presentation, .contactSheetReveal)
        XCTAssertEqual(section.revealPanel, 0)
        let revealed = candidate.document.clips.filter { $0.splitSectionID == section.id && $0.splitPanelIndex == section.revealPanel }
        XCTAssertEqual(revealed.count, 1)
        XCTAssertEqual(revealed[0].splitOffsetS + (revealed[0].durationS ?? 0), section.durationS, accuracy: 0.001)
        var shortened = candidate.document
        let anchor = try XCTUnwrap(shortened.clips.firstIndex(where: { $0.id == revealed[0].id }))
        shortened.clips[anchor].durationS = 1.2
        XCTAssertFalse(shortened.splitScreenIsValid, "A reveal panel must cover the final third")
    }

    func testCreativeSectionResizeBorrowsOnlyFromItsAnchorTail() throws {
        let document = fixtureDocument()
        let candidate = try XCTUnwrap(try proposal(layout: "postcards").candidate(in: document, photoSlots: []))
        let resized = try XCTUnwrap(candidate.document.montageLayoutResizing(sectionID: candidate.sectionID, edge: .end, delta: 0.5, photoSlots: []))

        XCTAssertEqual(totalDuration(resized), totalDuration(document), accuracy: 0.001)
        XCTAssertEqual(resized.splitScreenSections[0].durationS, 2, accuracy: 0.001)
        XCTAssertEqual(try XCTUnwrap(resized.clips[3].durationS), 1, accuracy: 0.001)
        XCTAssertEqual(resized.clips[3].inS, 2, accuracy: 0.001)
        XCTAssertEqual(resized.clips.suffix(2).map(\.id), ["b", "c"])
    }

    func testBothCreativeBoundariesPreserveOutsideClockAndPanelChoices() throws {
        for layout in ["three_way_split", "postcards", "contact_sheet_reveal"] {
            let candidate = try XCTUnwrap(try proposal(layout: layout).candidate(in: fixtureDocument(), photoSlots: ["b"]))
            var seeded = candidate.document
            let sectionID = candidate.sectionID
            let identity = try XCTUnwrap(NativeMontageOccurrenceIdentity(sectionID: sectionID))
            let still = identity.slotID(.firstSupport)
            seeded.clips[0].raw["source_crop"] = .object(["x": .number(0.1), "width": .number(0.8)])
            let originalPanel = seeded.clips[0]
            let adjusted = try XCTUnwrap(seeded.montageLayoutResizing(sectionID: sectionID, edge: .start, delta: 0.2, photoSlots: [still]))
            let resized = try XCTUnwrap(adjusted.montageLayoutResizing(sectionID: sectionID, edge: .end, delta: 0.3, photoSlots: [still]))
            XCTAssertEqual(totalDuration(resized), totalDuration(seeded), accuracy: 0.000001, layout)
            XCTAssertEqual(resized.clips.suffix(2), seeded.clips.suffix(2), layout)
            XCTAssertEqual(resized.clips[0].id, identity.slotID(.lead))
            XCTAssertEqual(resized.clips[4].id, identity.slotID(.tail))
            XCTAssertNotNil(UUID(uuidString: still))
            XCTAssertEqual(resized.clips[0].inS, 0, accuracy: 0.000001, layout)
            XCTAssertEqual(try XCTUnwrap(resized.clips[0].durationS), 0.2, accuracy: 0.000001, layout)
            XCTAssertNil(resized.clips[0].raw["source_crop"], "Full-screen anchor retains its original crop")
            XCTAssertEqual(resized.clips[1].raw["source_crop"], originalPanel.raw["source_crop"], layout)
            XCTAssertEqual(resized.clips[1].inS, 0.2, accuracy: 0.000001, layout)
            XCTAssertEqual(resized.clips[2].inS, 3, accuracy: 0.000001, "A still hold never consumes source time")
            XCTAssertEqual(resized.clips[4].inS, 1.8, accuracy: 0.000001, layout)
            XCTAssertEqual(resized.splitScreenSections[0].panelOffsets, seeded.splitScreenSections[0].panelOffsets, layout)
            XCTAssertEqual(resized.splitScreenSections[0].revealPanel, seeded.splitScreenSections[0].revealPanel, layout)

            let reopened = EditorDocument(snapshot: resized.encodeSnapshot())
            let restored = try XCTUnwrap(reopened.montageLayoutResizing(sectionID: sectionID, edge: .start, delta: -0.2, photoSlots: [still]))
            XCTAssertFalse(restored.clips.contains { $0.id == identity.slotID(.lead) }, layout)
            XCTAssertEqual(restored.clips[0].inS, 0, accuracy: 0.000001, layout)
            XCTAssertEqual(try XCTUnwrap(restored.clips[0].durationS), 1.8, accuracy: 0.000001, layout)
        }
    }

    func testCreativeStartRefusesToBorrowAnUnrelatedPrecedingClip() throws {
        var document = fixtureDocument()
        document.clips.insert(.init(id: "unrelated", clipIndex: 4, inS: 0, durationS: 1), at: 0)
        let candidate = try XCTUnwrap(try proposal(start: 1).candidate(in: document, photoSlots: []))
        XCTAssertNil(candidate.document.montageLayoutResizing(sectionID: candidate.sectionID, edge: .start, delta: -0.2, photoSlots: []))
    }

    private func fixtureDocument() -> EditorDocument {
        EditorDocument(clips: [
            .init(id: "a", clipIndex: 0, inS: 0, durationS: 3, raw: ["muted": .bool(false)]),
            .init(id: "b", clipIndex: 1, inS: 3, durationS: 3),
            .init(id: "c", clipIndex: 2, inS: 6, durationS: 3)
        ])
    }

    private func proposal(layout: String = "three_way_split", start: Double = 0) throws -> NativeMontageLayoutProposal {
        let data = #"{"layout":"\#(layout)","anchor_slot_id":"a","source_slot_ids":["a","b","c"],"start_s":\#(start),"duration_s":1.5,"is_advisory":true}"#.data(using: .utf8)!
        return try JSONDecoder().decode(NativeMontageLayoutProposal.self, from: data)
    }

    private func totalDuration(_ document: EditorDocument) -> Double {
        NativeEditorInteraction.timelineProjection(slots: document.clips, carousel: document.carouselMoment,
                                                   splitSections: document.splitScreenSections).totalDuration
    }
}
