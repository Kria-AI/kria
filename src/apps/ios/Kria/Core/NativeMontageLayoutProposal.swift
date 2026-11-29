import Foundation
import KriaMediaEngine

/// A server suggestion is an advisory reference to existing timeline occurrences.
/// Applying it is pure and detached until the editor explicitly accepts the candidate.
struct NativeMontageLayoutProposal: Decodable, Equatable, Sendable {
    enum Layout: String, Decodable, Equatable, Sendable {
        case postcards
        case threeWaySplit = "three_way_split"
        case contactSheetReveal = "contact_sheet_reveal"
    }

    let layout: Layout
    let anchorSlotID: String
    let sourceSlotIDs: [String]
    let startS: Double
    let durationS: Double
    let isAdvisory: Bool

    private enum CodingKeys: String, CodingKey, CaseIterable {
        case layout
        case anchorSlotID = "anchor_slot_id"
        case sourceSlotIDs = "source_slot_ids"
        case startS = "start_s"
        case durationS = "duration_s"
        case isAdvisory = "is_advisory"
    }

    init(from decoder: Decoder) throws {
        let all = try decoder.container(keyedBy: AnyCodingKey.self)
        let permitted = Set(CodingKeys.allCases.map(\.rawValue))
        guard Set(all.allKeys.map(\.stringValue)).isSubset(of: permitted) else {
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath, debugDescription: "unknown_montage_layout_field"))
        }
        let values = try decoder.container(keyedBy: CodingKeys.self)
        layout = try values.decode(Layout.self, forKey: .layout)
        anchorSlotID = try values.decode(String.self, forKey: .anchorSlotID)
        sourceSlotIDs = try values.decode([String].self, forKey: .sourceSlotIDs)
        startS = try values.decode(Double.self, forKey: .startS)
        durationS = try values.decode(Double.self, forKey: .durationS)
        isAdvisory = try values.decode(Bool.self, forKey: .isAdvisory)
        guard isAdvisory else {
            throw DecodingError.dataCorruptedError(forKey: .isAdvisory, in: values, debugDescription: "montage_layout_not_advisory")
        }
    }

    func candidate(in document: EditorDocument, photoSlots: Set<String>) -> NativeMontageLayoutCandidate? {
        guard startS.isFinite, durationS.isFinite, durationS >= EditorLimits.minClipSeconds,
              !anchorSlotID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              sourceSlotIDs.count == 3, sourceSlotIDs.first == anchorSlotID,
              Set(sourceSlotIDs).count == sourceSlotIDs.count else { return nil }
        let projection = NativeEditorInteraction.timelineProjection(slots: document.clips, carousel: document.carouselMoment,
                                                                    splitSections: document.splitScreenSections)
        guard let anchorIndex = document.clips.firstIndex(where: { $0.id == anchorSlotID && !$0.removed }),
              let anchorWindow = projection.clipWindows.first(where: { $0.sourceIndex == anchorIndex }),
              abs(anchorWindow.start - startS) <= 0.001,
              anchorWindow.end >= startS + durationS - 0.001 else { return nil }
        let sourceIndices = sourceSlotIDs.compactMap { id in document.clips.firstIndex(where: { $0.id == id && !$0.removed }) }
        guard sourceIndices.count == 3, sourceIndices.allSatisfy({ isSimpleLayoutSource(document.clips[$0]) }),
              document.clips[anchorIndex].durationS.map({ $0 >= durationS - 0.001 }) == true else { return nil }

        let sectionID = "montage-layout-\(UUID().uuidString)"
        var candidate = document
        let anchor = document.clips[anchorIndex]
        guard let anchorDuration = anchor.durationS else { return nil }
        var splitAnchor = anchor
        splitAnchor.durationS = durationS
        splitAnchor.transitionAfter = "cut"
        splitAnchor.transitionDurationS = nil
        splitAnchor.setSplitMembership(sectionID: sectionID, panelIndex: 0, offset: 0)

        var members = [splitAnchor]
        for (panel, sourceIndex) in sourceIndices.dropFirst().enumerated() {
            var support = document.clips[sourceIndex]
            support.id = "\(sectionID)-panel-\(panel + 1)"
            support.durationS = durationS
            support.transitionAfter = "cut"
            support.transitionDurationS = nil
            support.raw["muted"] = .bool(true)
            support.setSplitMembership(sectionID: sectionID, panelIndex: panel + 1, offset: 0)
            members.append(support)
        }

        var replacement = members
        let tailDuration = anchorDuration - durationS
        if tailDuration > 0.001 {
            var tail = anchor
            tail.id = "\(sectionID)-tail"
            tail.durationS = tailDuration
            tail.transitionAfter = anchor.transitionAfter
            tail.transitionDurationS = anchor.transitionDurationS
            if !photoSlots.contains(anchorSlotID) { tail.inS += durationS }
            tail.clearSplitMembership()
            replacement.append(tail)
        }
        candidate.clips.replaceSubrange(anchorIndex...anchorIndex, with: replacement)
        candidate.splitScreenSections.append(section(for: sectionID))
        guard candidate.splitScreenIsValid,
              let result = NativeEditorInteraction.timelineProjection(slots: candidate.clips, carousel: candidate.carouselMoment,
                                                                        splitSections: candidate.splitScreenSections).clipWindows.first(where: { $0.sourceIndex == anchorIndex }),
              abs(result.start - anchorWindow.start) <= 0.001 else { return nil }
        return NativeMontageLayoutCandidate(document: candidate, sectionID: sectionID)
    }

    private func section(for id: String) -> EditorSplitScreenSection {
        switch layout {
        case .threeWaySplit:
            return .init(id: id, durationS: durationS, panelCount: 3)
        case .postcards:
            return .init(id: id, durationS: durationS, panelCount: 3, backgroundColor: "#FFFFFF", presentation: .postcards,
                         panelOffsets: [.init(x: -0.06, y: 0.04), .init(x: 0.04, y: 0), .init(x: -0.03, y: -0.04)])
        case .contactSheetReveal:
            return .init(id: id, durationS: durationS, panelCount: 3, presentation: .contactSheetReveal, revealPanel: 0)
        }
    }

    private func isSimpleLayoutSource(_ slot: EditorTimelineSlot) -> Bool {
        guard slot.splitSectionID == nil, !slot.isBlank, slot.durationS.map({ $0.isFinite && $0 >= durationS - 0.001 }) == true,
              slot.transitionAfter == "cut", slot.transitionDurationS == nil else { return false }
        let raw = slot.raw
        func absent(_ key: String) -> Bool { raw[key] == nil || raw[key] == .null }
        return absent("source_end_s") && absent("freeze_frame_s") && absent("freeze_hold_s")
            && absent("native_source_span_s") && raw["timing_mode"]?.stringValue != "rendered"
            && (raw["playback_rate"]?.numberValue ?? 1) == 1
            && !NativeLegacySourceWindow.preservesAuthoredClock(slot)
    }
}

struct NativeMontageLayoutCandidate: Equatable, Sendable {
    let document: EditorDocument
    let sectionID: String
}

extension EditorDocument {
    /// Resizes only a proposal-built creative section by borrowing from, or
    /// returning time to, its immediately following full-screen anchor tail.
    /// Every unrelated timeline row keeps its output window.
    func montageLayoutResizingEnd(sectionID: String, delta: Double, photoSlots: Set<String>) -> EditorDocument? {
        guard delta.isFinite, abs(delta) > 0.000_001,
              let sectionIndex = splitScreenSections.firstIndex(where: { $0.id == sectionID }),
              splitScreenSections[sectionIndex].isCreativeMontageWindow else { return nil }
        let section = splitScreenSections[sectionIndex]
        let members = clips.indices.filter { !clips[$0].removed && clips[$0].splitSectionID == sectionID }
        guard members.count == 3, let first = members.first, let last = members.last, last - first == 2,
              members.allSatisfy({ clips[$0].splitOffsetS == 0 && clips[$0].durationS == section.durationS }),
              clips.indices.contains(last + 1) else { return nil }
        let tailIndex = last + 1
        let tail = clips[tailIndex]
        guard tail.id == "\(sectionID)-tail", !tail.removed, tail.splitSectionID == nil,
              let tailDuration = tail.durationS,
              let anchorIndex = members.first(where: { clips[$0].id?.hasPrefix("\(sectionID)-panel-") == false }),
              clips[anchorIndex].clipIndex == tail.clipIndex else { return nil }
        let anchor = clips[anchorIndex]
        guard anchor.raw["muted"] == tail.raw["muted"],
              anchor.transitionAfter == tail.transitionAfter, anchor.transitionDurationS == tail.transitionDurationS else { return nil }
        let anchorIsPhoto = anchor.id.map(photoSlots.contains) ?? false
        guard anchorIsPhoto ? tail.inS == anchor.inS : abs(tail.inS - (anchor.inS + section.durationS)) <= 0.001 else { return nil }
        let nextDuration = section.durationS + delta
        let nextTailDuration = tailDuration - delta
        guard nextDuration >= EditorLimits.minClipSeconds, nextTailDuration >= EditorLimits.minClipSeconds else { return nil }

        // A video side panel can extend only within a known source window.
        // A photo can hold without consuming source time.
        if delta > 0 {
            for index in members where index != anchorIndex {
                let panel = clips[index]
                if panel.id.map(photoSlots.contains) == true { continue }
                guard clips.contains(where: { original in
                    !original.removed && original.splitSectionID == nil
                        && original.clipIndex == panel.clipIndex && abs(original.inS - panel.inS) <= 0.001
                        && (original.durationS ?? 0) >= nextDuration - 0.001
                }) else { return nil }
            }
        }

        let before = NativeEditorInteraction.timelineProjection(slots: clips, carousel: carouselMoment,
                                                                 splitSections: splitScreenSections).totalDuration
        var resized = self
        resized.splitScreenSections[sectionIndex].durationS = nextDuration
        for index in members { resized.clips[index].durationS = nextDuration }
        resized.clips[tailIndex].durationS = nextTailDuration
        if !anchorIsPhoto { resized.clips[tailIndex].inS = anchor.inS + nextDuration }
        let after = NativeEditorInteraction.timelineProjection(slots: resized.clips, carousel: resized.carouselMoment,
                                                                splitSections: resized.splitScreenSections).totalDuration
        guard resized.splitScreenIsValid, abs(after - before) <= 0.001 else { return nil }
        return resized
    }
}

private struct AnyCodingKey: CodingKey {
    var stringValue: String
    var intValue: Int?

    init?(stringValue: String) { self.stringValue = stringValue; intValue = nil }
    init?(intValue: Int) { stringValue = "\(intValue)"; self.intValue = intValue }
}
