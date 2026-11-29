import XCTest
import KriaMediaEngine
@testable import Kria

@MainActor
final class NativeMontagePanelEditingTests: XCTestCase {
    private enum Layout: String, CaseIterable {
        case postcards
        case threeWay = "three_way_split"
        case contactSheet = "contact_sheet_reveal"
    }

    func testCreativePanelsKeepPeersAndOutsideTimelineThroughCropReplaceTrimAndUndo() throws {
        for layout in Layout.allCases {
            let (session, sectionID) = try makeSession(layout: layout)
            let original = session.document

            session.selectSplitPanel(sectionID: sectionID, panel: 1)
            let selected = try XCTUnwrap(session.selection)
            let selectedID = try XCTUnwrap(UUID(uuidString: selected.id))
            let originalPanel = try XCTUnwrap(session.sourceWindowSlot(for: selected)?.slot)
            let originalPeers = peers(of: originalPanel.id, in: original, sectionID: sectionID)
            let originalOutside = outsideSection(in: original, sectionID: sectionID)

            let crop = NormalizedSourceRect(x: 0.1, y: 0.2, width: 0.7, height: 0.6)
            session.setFootageCrop(selected, crop: crop)
            let cropped = session.document
            XCTAssertEqual(session.footageCrop(for: selected), crop, "\(layout.rawValue) keeps crop on its selected panel")
            XCTAssertEqual(peers(of: originalPanel.id, in: cropped, sectionID: sectionID), originalPeers,
                           "\(layout.rawValue) crop does not move a peer")
            XCTAssertEqual(outsideSection(in: cropped, sectionID: sectionID), originalOutside,
                           "\(layout.rawValue) crop does not move outside footage")

            session.replaceSelectedClipSource(clipIndex: 3)
            let replaced = session.document
            let replacement = try XCTUnwrap(replaced.clips.first { $0.id == originalPanel.id })
            XCTAssertEqual(replacement.clipIndex, 3, "\(layout.rawValue) replaces only the selected panel source")
            XCTAssertEqual(replacement.splitSectionID, originalPanel.splitSectionID)
            XCTAssertEqual(replacement.splitPanelIndex, originalPanel.splitPanelIndex)
            XCTAssertEqual(replacement.splitOffsetS, originalPanel.splitOffsetS, accuracy: 0.000_001)
            XCTAssertEqual(replacement.raw["source_crop"], cropped.clips.first { $0.id == originalPanel.id }?.raw["source_crop"])
            XCTAssertEqual(peers(of: originalPanel.id, in: replaced, sectionID: sectionID), originalPeers,
                           "\(layout.rawValue) replacement leaves peers untouched")
            XCTAssertEqual(outsideSection(in: replaced, sectionID: sectionID), originalOutside,
                           "\(layout.rawValue) replacement leaves outside footage untouched")

            XCTAssertTrue(session.beginTrim(clipID: selectedID, edge: .trailing), "\(layout.rawValue) opens the native trailing handle")
            session.updateTrim(by: -0.4)
            session.endTrim()
            let trimmed = session.document
            let trimmedPanel = try XCTUnwrap(trimmed.clips.first { $0.id == originalPanel.id })
            XCTAssertEqual(try XCTUnwrap(trimmedPanel.durationS), try XCTUnwrap(replacement.durationS) - 0.4, accuracy: 0.000_001,
                           "\(layout.rawValue) trim changes the selected panel hold")
            XCTAssertEqual(peers(of: originalPanel.id, in: trimmed, sectionID: sectionID), originalPeers,
                           "\(layout.rawValue) trim preserves peers")
            XCTAssertEqual(outsideSection(in: trimmed, sectionID: sectionID), originalOutside,
                           "\(layout.rawValue) trim preserves outside footage")

            session.undo()
            XCTAssertEqual(session.document, replaced, "\(layout.rawValue) undo restores the panel trim")
            session.undo()
            XCTAssertEqual(session.document, cropped, "\(layout.rawValue) undo restores the panel source")
            session.undo()
            XCTAssertEqual(session.document, original, "\(layout.rawValue) undo restores the panel crop")
        }
    }

    func testStartAndEndHaveIndependentUndoAndRedoEntries() throws {
        for layout in Layout.allCases {
            let (session, sectionID) = try makeSession(layout: layout)
            let original = session.document
            session.resizeMontageBoundary(sectionID: sectionID, edge: .start, delta: 0.2)
            let afterStart = session.document
            XCTAssertNotEqual(afterStart, original, layout.rawValue)
            session.resizeMontageBoundary(sectionID: sectionID, edge: .end, delta: 0.2)
            let afterEnd = session.document
            XCTAssertNotEqual(afterEnd, afterStart, layout.rawValue)

            session.undo()
            XCTAssertEqual(session.document, afterStart, layout.rawValue)
            session.undo()
            XCTAssertEqual(session.document, original, layout.rawValue)
            session.redo()
            XCTAssertEqual(session.document, afterStart, layout.rawValue)
            session.redo()
            XCTAssertEqual(session.document, afterEnd, layout.rawValue)
        }
    }

    private func makeSession(layout: Layout) throws -> (NativeEditorSession, String) {
        let ids = (0..<4).map { _ in UUID().uuidString }
        let document = EditorDocument(
            clips: ids.enumerated().map { index, id in
                EditorTimelineSlot(id: id, clipIndex: index, inS: 0, durationS: 3,
                                   raw: ["source_duration_s": .number(20), "media_kind": .string("video")])
            },
            capabilities: [
                "timeline": .init(editable: true),
                "split_screen": .init(editable: true),
                "clips.source_crop": .init(editable: true),
            ]
        )
        let proposalData = """
        {"layout":"\(layout.rawValue)","anchor_slot_id":"\(ids[0])","source_slot_ids":["\(ids[0])","\(ids[1])","\(ids[2])"],"start_s":0,"duration_s":1.5,"is_advisory":true}
        """.data(using: .utf8)!
        let proposal = try JSONDecoder().decode(NativeMontageLayoutProposal.self, from: proposalData)
        let candidate = try XCTUnwrap(proposal.candidate(in: document, photoSlots: []))
        let draft = EditorDraft(projectID: UUID(), clips: [], text: [], captions: .init(enabled: false, style: "sentence"),
                                music: nil, revision: 0, serverSnapshot: ["render_destination": .string("device")])
        let session = NativeEditorSession(draft: draft)
        session.replaceDocumentForTesting(candidate.document)
        session.currentTime = 0.25
        return (session, candidate.sectionID)
    }

    private func peers(of selectedID: String?, in document: EditorDocument, sectionID: String) -> [EditorTimelineSlot] {
        document.clips.filter { $0.id != selectedID && $0.splitSectionID == sectionID }
    }

    private func outsideSection(in document: EditorDocument, sectionID: String) -> [EditorTimelineSlot] {
        document.clips.filter { $0.splitSectionID != sectionID }
    }
}
