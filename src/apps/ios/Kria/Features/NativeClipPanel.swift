import KriaMediaEngine
import SwiftUI

enum NativeClipTab: String, CaseIterable {
    case edit = "Edit", speed = "Speed", transition = "Transition", sound = "Sound"
}

/// The sheets a Clip tile opens. The editor hosts them (`NativeEditorInspectorView`), so the panel stays open underneath.
enum NativeClipScreen { case range, crop, tilt, dim }

/// The selected clip, opened from the context strip's Adjust (Edit tab) and Transition (Transition tab) buttons.
/// Every value sits inside the control that changes it; the only captions are a disabled reason, the transition overlap
/// constraint and an action error.
/// Identifiers: `native-editor-clip-panel` / `-done` / `-tab-<Tab>` (from the lane panel's title), `native-editor-selected-clip-range`,
/// `native-editor-footage-crop`, `native-editor-clip-panel-tilt` / `-dim`, `native-editor-split-cut` / `-duplicate` / `-replace`,
/// `native-editor-clip-speaker-position`, `native-editor-clip-look-<preset>` / `-reset`, `native-editor-playback-rate` / `-reset`,
/// `native-editor-clip-transition-<value>` / `-length` / `-caption`, `native-editor-clip-source-volume`,
/// `native-editor-selected-clip-delete`.
struct NativeClipPanel: View {
    @Environment(\.nativeEditorPanelLifecycle) private var panelLifecycle
    @State private var lifecycleOwner = UUID()

    @ObservedObject var session: NativeEditorSession
    @Binding var tab: NativeClipTab
    let effects: CutEffectCoordinator
    let loadEffects: () async -> Void
    let onOpen: (NativeClipScreen, EditorSelection) -> Void
    let onDone: () -> Void
    @State private var showsReplaceSheet = false
    @State private var choosesReplacement = false

    private var selection: EditorSelection? {
        guard let selected = session.selection, selected.kind == .clip else { return nil }
        return selected
    }

    private var slot: EditorTimelineSlot? { session.sourceWindowSlot(for: selection)?.slot }
    private var isSplitMember: Bool { slot?.splitSectionID != nil }
    private var gone: Bool { slot == nil }

    private var isScene: Bool { slot?.isSceneClip == true }

    private var tabs: [NativeClipTab] {
        if isScene { return [.edit] }
        return NativeClipTab.allCases.filter {
            switch $0 {
            case .edit: true
            case .speed: !session.rendersOnDevice || session.serverOffersClipPlaybackRate
            case .transition: session.canEditOperation(["clips.transitions"], section: .timeline)
            case .sound: session.document.capabilities["clips.audio"] != nil
            }
        }
    }

    var body: some View {
        let shown = tabs
        let current = Binding(get: { shown.contains(tab) ? tab : .edit }, set: { tab = $0 })
        let onDelete: (() -> Void)? = session.canEditTimeline && !isScene ? { if let selection { _ = session.deleteSelection(selection) } } : nil
        NativeEditorLanePanel(
            title: "Clip", tabs: shown, tab: current, onDone: { session.endTransaction(); onDone() },
            heading: String(localized: "Clip"), onDelete: onDelete,
            removeLabel: String(localized: "Delete clip"), removeID: "native-editor-selected-clip-delete"
        ) {
            if isScene {
                NativeSceneClipLock()
            } else if let selection, slot != nil {
                VStack(alignment: .leading, spacing: 12) {
                    switch current.wrappedValue {
                    case .edit: edit(selection)
                    case .speed: speed(selection)
                    case .transition: transition(selection)
                    case .sound: sound(selection)
                    }
                }
            }
        }
        .sheet(isPresented: $showsReplaceSheet) {
            if let slotID = slot?.id { NativeSplitReplaceSheet(session: session, slotID: slotID) }
        }
        .confirmationDialog(Text("Replace footage"), isPresented: $choosesReplacement, titleVisibility: .visible) {
            ForEach(session.splitScreenSourceChoices, id: \.clipIndex) { source in
                Button(source.label) { session.replaceSelectedClipSource(clipIndex: source.clipIndex) }
            }
        }
        // The clip left the edit (Undo, Delete, another selection): nothing to edit here any more.
        .onChange(of: gone) { _, left in if left { onDone() } }
        .onAppear {
            panelLifecycle?.register(owner: lifecycleOwner) { session.endTransaction() }
            if gone { onDone() }
        }
        .onDisappear { panelLifecycle?.unregister(owner: lifecycleOwner); session.endTransaction() }
    }

    // MARK: Edit

    @ViewBuilder private func edit(_ selection: EditorSelection) -> some View {
        let rangeBlocked = session.sourceWindowBlockedReason(for: selection)
        let cropBlocked = session.cropBlockedReason(for: selection)
        let canSetLook = session.rendersOnDevice ? session.canSetPhoneClipLook : session.canEditOperation(["clips.looks"], section: .timeline)
        NativeEditorTileGrid(columns: 4) {
            NativeEditorTile(
                title: String(localized: "Range"), systemImage: "arrow.left.and.right.square", identifier: "native-editor-selected-clip-range",
                hint: rangeBlocked ?? String(localized: "Choose which part of the original clip plays")
            ) { onOpen(.range, selection) }
            .disabled(rangeBlocked != nil && !session.sourceWindowExplainsOnTap(for: selection))

            if !session.availableClipCaptions(selection).isEmpty {
                NativeEditorTile(
                    title: String(localized: "Caption clip"), systemImage: "captions.bubble", identifier: "native-editor-clip-captions",
                    hint: String(localized: "Add the spoken lines from this cut as editable text")
                ) { session.captionClip(selection) }
            }
            if session.serverOffersClipCrop || session.footageCrop(for: selection) != nil {
                NativeEditorTile(
                    title: String(localized: "Crop"), systemImage: "crop", identifier: "native-editor-footage-crop",
                    hint: cropBlocked ?? String(localized: "Choose which part of this clip shows")
                ) { onOpen(.crop, selection) }
                .disabled(cropBlocked != nil || !session.canEdit(.timeline))
            }
            if session.canTiltClips {
                let blocked = session.tiltBlockedReason(for: selection)
                NativeEditorTile(
                    title: String(localized: "Tilt"), systemImage: "rotate.right", identifier: "native-editor-clip-panel-tilt",
                    hint: blocked ?? String(localized: "Turn this clip to any angle")
                ) { onOpen(.tilt, selection) }
                .disabled(blocked != nil || !session.canEdit(.timeline))
            }
            if session.canDimClips {
                let blocked = session.dimBlockedReason(for: selection)
                NativeEditorTile(
                    title: String(localized: "Dim"), systemImage: "circle.lefthalf.filled", identifier: "native-editor-clip-panel-dim",
                    hint: blocked ?? String(localized: "Darken this clip's picture")
                ) { onOpen(.dim, selection) }
                .disabled(blocked != nil || !session.canEdit(.timeline))
            }
            Group {
                NativeEditorTile(
                    title: String(localized: "Split here"), systemImage: "scissors", identifier: "native-editor-split-cut",
                    hint: String(localized: "Move the playhead inside this clip to cut it into two clips")
                ) { session.splitSelectedClip() }
                .disabled(!session.canSplitSelectedClip)
                NativeEditorTile(
                    title: String(localized: "Duplicate"), systemImage: "plus.square.on.square", identifier: "native-editor-split-duplicate",
                    accessibilityLabel: String(localized: "Duplicate clip"),
                    hint: isSplitMember ? String(localized: "Requires enough unused time after this clip in the same panel") : String(localized: "Adds another copy after this clip")
                ) { session.duplicateSelectedClip() }
                .disabled(!session.canDuplicateSelectedClip)
                replaceTile
                if let speaker = session.speakerSelection(forClip: selection) {
                    NativeEditorTile(
                        title: String(localized: "Speaker"), systemImage: "person.crop.square", identifier: "native-editor-clip-speaker-position",
                        accessibilityLabel: String(localized: "Speaker position")
                    ) { session.select(speaker, seekToStart: false) }
                }
            }
            .disabled(isSplitMember ? !session.canEditSplitScreen : !session.canEditTimeline)
        }
        looks(selection, canSetLook: canSetLook)
        if !session.canEditTimeline {
            caption(rangeBlocked == nil ? String(localized: "Only Range can change in this render.") : String(localized: "Clip edits are locked for this render."))
        } else if let rangeBlocked, !session.sourceWindowExplainsOnTap(for: selection) {
            caption(rangeBlocked)
        }
        if let cropBlocked, session.serverOffersClipCrop { caption(cropBlocked) }
        if let reason = session.addClipUnavailableReason, isSplitMember, !session.canReplaceTimelineMedia { caption(reason) }
        errorLine(session.splitScreenActionError, id: "native-editor-split-error")
        errorLine(session.addClipError, id: "native-editor-split-source-error")
    }

    /// A recap or split clip swaps its footage through the Gallery | Saved picker; any other clip picks from the footage already in the edit.
    @ViewBuilder private var replaceTile: some View {
        let choices = session.splitScreenSourceChoices
        NativeEditorTile(
            title: String(localized: "Replace"), systemImage: "arrow.triangle.2.circlepath", identifier: "native-editor-split-replace",
            accessibilityLabel: String(localized: "Replace footage")
        ) {
            if isSplitMember || session.isLocalRecap { showsReplaceSheet = true } else { choosesReplacement = true }
        }
        .disabled(isSplitMember || session.isLocalRecap
            ? ((!session.canReplaceTimelineMedia && choices.isEmpty) || session.isAddingClip)
            : choices.isEmpty)
    }

    /// Cloud edits pick one of the six looks. A phone-rendered edit offers Golden Hour where the server opens it (KRI-1996);
    /// elsewhere it only offers to clear a look saved earlier (otherwise Save would stay blocked).
    @ViewBuilder private func looks(_ selection: EditorSelection, canSetLook: Bool) -> some View {
        let saved = slot.map { ($0.lookPreset ?? "none") != "none" || $0.lookAdjustments?.isEmpty == false } ?? false
        let phone = session.rendersOnDevice
        let blocked = phone ? slot.flatMap { session.phoneLookBlockedReason(for: $0) } : nil
        if !phone || canSetLook {
            VStack(alignment: .leading, spacing: 8) {
                Text("Look").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                if let blocked { Text(blocked).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
                PlanChipFlow(spacing: 8) {
                    ForEach(phone ? ["none", "golden_hour"] : NativeEditorWireContract.lookPresets, id: \.self) { value in
                        let current = NativeEditorWireContract.lookPresets.contains(slot?.lookPreset ?? "") ? slot?.lookPreset ?? "none" : "none"
                        NativeEditorChip(title: nativeEditorWireLabel(value), isOn: current == value, identifier: "native-editor-clip-look-\(value)") {
                            session.setClipLookPreset(clipID: selection.id, preset: value)
                        }
                        .disabled(blocked != nil && value != "none")
                    }
                }
            }
            .disabled(!canSetLook)
        } else if saved {
            NativeEditorChip(title: String(localized: "Reset look"), identifier: "native-editor-clip-look-reset") {
                session.beginTransaction()
                session.setClipLookPreset(clipID: selection.id, preset: "none")
                session.setClipLookAdjustments(clipID: selection.id, adjustments: nil)
                session.endTransaction()
            }
        }
    }

    // MARK: Speed

    @ViewBuilder private func speed(_ selection: EditorSelection) -> some View {
        let rate = session.footagePlaybackRate(for: selection)
        let blocked = session.speedBlockedReason(for: selection)
        let unavailable = blocked != nil || (session.rendersOnDevice && !session.canSetClipPlaybackRate)
        NativeLabeledSlider(
            session: session, title: String(localized: "Speed"), accessibilityName: String(localized: "Playback rate"),
            value: Binding(get: { session.footagePlaybackRate(for: selection) }, set: { session.setFootagePlaybackRate(selection, rate: $0) }),
            in: EditorLimits.playbackRate, step: 0.05,
            valueText: String(localized: "\(rate, format: .number)×", comment: "Playback speed multiplier, e.g. 1.5×"),
            accessibilityValue: String(localized: "\(rate, format: .number.precision(.fractionLength(2)))x", comment: "Playback speed multiplier read by VoiceOver"),
            identifier: "native-editor-playback-rate"
        )
        .disabled(unavailable)
        if abs(rate - 1) > 0.000_001 {
            NativeEditorChip(title: String(localized: "Reset to 1×"), identifier: "native-editor-playback-reset") {
                session.setFootagePlaybackRate(selection, rate: 1)
            }
            .disabled(unavailable)
        }
        if let blocked {
            caption(blocked)
        } else if session.rendersOnDevice && !session.canSetClipPlaybackRate {
            caption(String(localized: "Speed isn’t available for this edit."))
        }
    }

    // MARK: Transition

    private static let transitionSymbols = ["cut": "rectangle.split.2x1", "crossfade": "square.on.square", "dip_to_black": "circle.fill", "flash": "bolt.fill"]

    private var transitionValue: String { slot?.transitionAfter ?? "cut" }
    private var transitionLength: Double { min(max(0.1, slot?.transitionDurationS ?? 0.1), 0.3) }

    @ViewBuilder private func transition(_ selection: EditorSelection) -> some View {
        let blocked = session.transitionBlockedReason(for: selection)
        NativeEditorTileGrid(columns: 4) {
            ForEach(NativeEditorWireContract.transitions, id: \.self) { value in
                NativeEditorTile(
                    title: nativeEditorWireLabel(value), systemImage: Self.transitionSymbols[value] ?? "square.on.square",
                    identifier: "native-editor-clip-transition-\(value)", isOn: transitionValue == value
                ) { session.setClipTransition(clipID: selection.id, transition: value, durationS: transitionLength) }
            }
        }
        .disabled(!session.canEditTimeline || blocked != nil)
        if let blocked { caption(blocked).accessibilityIdentifier("native-editor-clip-transition-blocked") }
        if transitionValue != "cut" {
            let length = transitionLength
            let text = String(localized: "\(length, format: .number.precision(.fractionLength(2)))s")
            NativeLabeledSlider(
                session: session, title: String(localized: "Length"), accessibilityName: String(localized: "Transition duration"),
                value: Binding(get: { transitionLength }, set: { session.setClipTransition(clipID: selection.id, transition: transitionValue, durationS: $0) }),
                in: 0.1...0.3, step: 0.05, valueText: text, accessibilityValue: text, identifier: "native-editor-clip-transition-length"
            )
            .disabled(!session.canEditTimeline)
        }
        if let overlap = overlapCaption { caption(overlap).accessibilityIdentifier("native-editor-clip-transition-caption") }
        if blocked == nil, let place = session.cutEffectPlace(for: selection) {
            CutEffectPanel(session: session, effects: effects, place: place,
                           stranded: session.strandedCutEffects(for: selection, among: effects.transitions ?? []), load: loadEffects)
                .id(selection.id)
        }
        errorLine(session.splitScreenActionError, id: "native-editor-split-error")
    }

    /// Mirrors the server/timeline overlap math (`NativeEditorInteraction.transitionOverlap`) so a transition longer than a short
    /// neighbouring clip can fit shows why the render differs from the slider, instead of surprising the creator after Save.
    private var overlapCaption: String? {
        guard transitionValue != "cut", let slot,
              let leftDuration = slot.durationS,
              let index = session.document.clips.firstIndex(where: { $0.id == slot.id }),
              index + 1 < session.document.clips.count,
              let rightDuration = session.document.clips[index + 1].durationS
        else { return nil }
        let length = transitionLength
        var probe = slot
        probe.transitionAfter = transitionValue
        probe.transitionDurationS = length
        let overlap = NativeEditorInteraction.transitionOverlap(left: probe, leftDuration: leftDuration, rightDuration: rightDuration)
        if overlap <= 0 { return String(localized: "This clip is too short for a transition here — it will render as a cut.") }
        if overlap + 0.005 < length { return String(localized: "Shortened to \(overlap, format: .number.precision(.fractionLength(2)))s to fit this clip.") }
        return nil
    }

    // MARK: Sound

    @ViewBuilder private func sound(_ selection: EditorSelection) -> some View {
        let volume = session.clipVolume(clipID: selection.id)
        let percent = String(localized: "\(Int((volume * 100).rounded()))%")
        let off = volume <= 0
        NativeLabeledSlider(
            session: session, title: String(localized: "Volume"), accessibilityName: String(localized: "Volume"),
            value: Binding(get: { session.clipVolume(clipID: selection.id) }, set: { session.setClipVolume(clipID: selection.id, volume: $0) }),
            in: 0...2, step: 0.05, valueText: percent, accessibilityValue: String(localized: "\(Int((volume * 100).rounded())) percent"),
            identifier: "native-editor-clip-source-volume"
        )
        .disabled(!session.canEditClipAudio || (off && !session.canEditOriginalAudio))
        if !session.canEditClipAudio {
            caption(String(localized: "Per-clip audio isn't available for this edit."))
        } else if off && !session.canEditOriginalAudio {
            caption(String(localized: "Original audio can't be changed for this edit."))
        }
    }

    // MARK: Shared

    private func caption(_ text: String) -> some View {
        Text(text).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private func errorLine(_ text: String?, id: String) -> some View {
        if let text {
            Text(text).kriaType(.label).foregroundStyle(KriaColor.failureText)
                .frame(maxWidth: .infinity, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier(id)
        }
    }
}
