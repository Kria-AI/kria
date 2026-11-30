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

        let identity = NativeMontageOccurrenceIdentity(namespace: UUID())
        let sectionID = identity.sectionID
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
            support.id = identity.slotID(panel == 0 ? .firstSupport : .secondSupport)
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
            tail.id = identity.slotID(.tail)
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

/// Occurrence IDs must be UUIDs, even before they first appear in the server's timeline.
struct NativeMontageOccurrenceIdentity {
    enum Role: String {
        case lead
        case tail
        case firstSupport
        case secondSupport
    }

    let namespace: UUID
    private static let prefix = "montage-layout-"
    var sectionID: String { Self.prefix + namespace.uuidString }

    init(namespace: UUID) { self.namespace = namespace }

    init?(sectionID: String) {
        guard sectionID.hasPrefix(Self.prefix),
              let namespace = UUID(uuidString: String(sectionID.dropFirst(Self.prefix.count))) else { return nil }
        self.namespace = namespace
    }

    func slotID(_ role: Role) -> String {
        EditorCompatibilityClipIdentity.id(projectID: namespace, slotID: "montage-\(role.rawValue)").uuidString
    }
}

enum NativeMontageBoundary {
    case start
    case end

    var flankRole: NativeMontageOccurrenceIdentity.Role { self == .start ? .lead : .tail }
    var opposite: Self { self == .start ? .end : .start }

    func flankIndex(first: Int, last: Int) -> Int { self == .start ? first - 1 : last + 1 }
}

extension EditorDocument {
    /// Exchanges footage between the layout and its own full-screen continuation, without rippling the cut.
    func montageLayoutResizing(sectionID: String, edge: NativeMontageBoundary, delta: Double,
                               photoSlots: Set<String>) -> EditorDocument? {
        let tolerance = 0.000_001
        guard delta.isFinite, abs(delta) > tolerance,
              let identity = NativeMontageOccurrenceIdentity(sectionID: sectionID),
              let sectionIndex = splitScreenSections.firstIndex(where: { $0.id == sectionID }),
              splitScreenSections[sectionIndex].isCreativeMontageWindow else { return nil }
        let section = splitScreenSections[sectionIndex]
        let resizingBy = edge == .start ? -delta : delta
        let nextDuration = section.durationS + resizingBy
        guard nextDuration >= EditorLimits.minClipSeconds - tolerance else { return nil }
        let members = clips.indices.filter { !clips[$0].removed && clips[$0].splitSectionID == sectionID }
        let supportIDs = Set([identity.slotID(.firstSupport), identity.slotID(.secondSupport)])
        guard members.count == 3, let first = members.first, let last = members.last, last - first == 2,
              let anchorIndex = members.first(where: { clips[$0].id.map { !supportIDs.contains($0) } == true }) else { return nil }
        let anchor = clips[anchorIndex]
        func still(_ slot: EditorTimelineSlot) -> Bool { slot.id.map(photoSlots.contains) ?? false }
        let anchorStill = still(anchor)
        guard abs(anchor.splitOffsetS) <= tolerance, abs((anchor.durationS ?? 0) - section.durationS) <= tolerance else { return nil }

        func continuation(_ side: NativeMontageBoundary) -> (index: Int, slot: EditorTimelineSlot)? {
            let index = side.flankIndex(first: first, last: last)
            guard clips.indices.contains(index) else { return nil }
            let slot = clips[index]
            return slot.id == identity.slotID(side.flankRole) ? (index, slot) : nil
        }
        func compatible(_ own: EditorTimelineSlot, side: NativeMontageBoundary) -> Bool {
            guard !own.removed, own.splitSectionID == nil, own.clipIndex == anchor.clipIndex,
                  own.raw["muted"] == anchor.raw["muted"],
                  let length = own.durationS, length.isFinite, length > 0,
                  own.hasSimpleMontageClock(isStill: anchorStill) else { return false }
            if anchorStill { return abs(own.inS - anchor.inS) <= tolerance }
            return side == .start
                ? abs(own.inS + length - anchor.inS) <= 0.001
                : abs(own.inS - anchor.inS - section.durationS) <= 0.001
        }

        let own = continuation(edge)
        if let own, !compatible(own.slot, side: edge) { return nil }
        let opposite = continuation(edge.opposite).flatMap { compatible($0.slot, side: edge.opposite) ? $0.slot : nil }
        let flankDuration = (own?.slot.durationS ?? 0) - resizingBy
        guard flankDuration >= -tolerance,
              abs(flankDuration) <= tolerance || flankDuration >= EditorLimits.minClipSeconds - tolerance else { return nil }

        // Work on the old section's output clock. A panel keeps its source time at every shared output frame.
        let begin = edge == .start ? delta : 0
        let end = edge == .end ? nextDuration : section.durationS
        var resized = self
        resized.splitScreenSections[sectionIndex].durationS = nextDuration
        for index in members {
            let panel = clips[index]
            let isStill = still(panel)
            guard panel.hasSimpleMontageClock(isStill: isStill), let duration = panel.durationS,
                  let panelIndex = panel.splitPanelIndex else { return nil }
            let oldBegin = panel.splitOffsetS
            let oldEnd = oldBegin + duration
            let panelBegin = abs(oldBegin) <= tolerance ? begin : max(oldBegin, begin)
            let panelEnd = abs(oldEnd - section.durationS) <= tolerance ? end : min(oldEnd, end)
            let length = panelEnd - panelBegin
            guard length >= EditorLimits.minClipSeconds - tolerance else { return nil }
            let inPoint = isStill ? panel.inS : panel.inS + panelBegin - oldBegin
            if !isStill && index != anchorIndex && (panelBegin < oldBegin - tolerance || panelEnd > oldEnd + tolerance) {
                guard inPoint >= -tolerance, clips.contains(where: { original in
                    !original.removed && original.splitSectionID == nil && original.clipIndex == panel.clipIndex
                        && original.hasSimpleMontageClock(isStill: false) && original.inS <= inPoint + tolerance
                        && original.inS + (original.durationS ?? 0) >= inPoint + length - tolerance
                }) else { return nil }
            }
            resized.clips[index].setMontageWindow(inPoint: inPoint, duration: length)
            resized.clips[index].setSplitMembership(sectionID: sectionID, panelIndex: panelIndex, offset: panelBegin - begin)
        }

        if abs(flankDuration) <= tolerance {
            if let own { resized.clips.remove(at: own.index) }
        } else {
            var flank = own?.slot ?? opposite ?? anchor
            flank.id = identity.slotID(edge.flankRole)
            flank.clearSplitMembership()
            let inPoint = anchorStill ? anchor.inS : (edge == .start ? anchor.inS + delta - flankDuration : anchor.inS + end)
            flank.setMontageWindow(inPoint: inPoint, duration: flankDuration)
            if let own { resized.clips[own.index] = flank }
            else { resized.clips.insert(flank, at: edge == .start ? first : last + 1) }
        }

        guard resized.splitScreenIsValid,
              preservesUnrelatedMontageWindows(resized, identity: identity) else { return nil }
        return resized
    }

    private func preservesUnrelatedMontageWindows(_ next: EditorDocument, identity: NativeMontageOccurrenceIdentity) -> Bool {
        let continuations = Set([identity.slotID(.lead), identity.slotID(.tail)])
        func projection(_ document: EditorDocument) -> NativeEditorTimelineProjection {
            NativeEditorInteraction.timelineProjection(slots: document.clips, carousel: document.carouselMoment,
                                                       splitSections: document.splitScreenSections)
        }
        func unrelated(_ document: EditorDocument, _ clock: NativeEditorTimelineProjection) -> [NativeEditorClipWindow] {
            clock.clipWindows.filter { window in
                let slot = document.clips[window.sourceIndex]
                return slot.splitSectionID != identity.sectionID && slot.id.map(continuations.contains) != true
            }
        }
        let before = projection(self), after = projection(next)
        let oldWindows = unrelated(self, before), newWindows = unrelated(next, after)
        return abs(before.totalDuration - after.totalDuration) <= 0.001 && oldWindows.count == newWindows.count
            && zip(oldWindows, newWindows).allSatisfy { left, right in
                abs(left.start - right.start) <= 0.001 && abs(left.end - right.end) <= 0.001
            }
    }
}

private extension EditorTimelineSlot {
    func hasSimpleMontageClock(isStill: Bool) -> Bool {
        guard transitionAfter == "cut", transitionDurationS == nil, inS.isFinite,
              (raw["playback_rate"]?.numberValue ?? 1) == 1,
              raw["freeze_hold_s"]?.numberValue == nil, raw["freeze_frame_s"]?.numberValue == nil,
              raw["native_source_span_s"]?.numberValue == nil,
              raw["timing_mode"]?.stringValue != "rendered" else { return false }
        guard let endpoint = raw["source_end_s"]?.numberValue else { return true }
        return !isStill && abs(endpoint - inS - (durationS ?? 0)) <= 0.001
    }

    mutating func setMontageWindow(inPoint: Double, duration: Double) {
        inS = inPoint
        durationS = duration
        durationBeats = nil
        if raw["source_end_s"]?.numberValue != nil { raw["source_end_s"] = .number(inPoint + duration) }
    }
}

private struct AnyCodingKey: CodingKey {
    var stringValue: String
    var intValue: Int?

    init?(stringValue: String) { self.stringValue = stringValue; intValue = nil }
    init?(intValue: Int) { stringValue = "\(intValue)"; self.intValue = intValue }
}
