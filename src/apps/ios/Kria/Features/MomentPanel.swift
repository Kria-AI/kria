import AVKit
import SwiftUI

enum MomentText {
    static func role(_ role: String) -> String {
        switch role {
        case "picture": String(localized: "Picture")
        case "image": String(localized: "Image")
        case "title": String(localized: "Title")
        case "subtitle": String(localized: "Subtitle")
        case "decoration": String(localized: "Decoration")
        case "path": String(localized: "Line")
        case "caption": String(localized: "Caption")
        case "cue": String(localized: "Sound")
        case "grade": String(localized: "Colors")
        default: String(localized: "Other part")
        }
    }

    static func field(_ field: String) -> String {
        switch field {
        case "image": String(localized: "Picture")
        case "framing": String(localized: "Framing")
        case "visible": String(localized: "Show in video")
        case "text", "texts": String(localized: "Text")
        case "x_frac": String(localized: "Left to right")
        case "y_frac": String(localized: "Up and down")
        case "scale", "size_px": String(localized: "Size")
        case "color": String(localized: "Color")
        case "font_family": String(localized: "Font")
        case "start_s": String(localized: "Starts")
        case "end_s": String(localized: "Ends")
        case "at_s": String(localized: "Plays at")
        case "gain": String(localized: "Volume")
        case "brightness": String(localized: "Brightness")
        case "contrast": String(localized: "Contrast")
        case "saturation": String(localized: "Saturation")
        case "warmth": String(localized: "Warmth")
        default: String(localized: "Other setting")
        }
    }

    /// nil: the layer has no such field.
    static func reason(_ reason: String?) -> String? {
        switch reason {
        case "not_this_layer": nil
        case "own_tool": String(localized: "Change this in its own tool.")
        case "hidden": String(localized: "Show it again to change it.")
        case "layer_missing": String(localized: "This part is no longer in the video.")
        case "plays_whole": String(localized: "It plays whole, so this can’t change.")
        case "full_screen": String(localized: "It fills the screen, so this can’t change.")
        default: String(localized: "This can’t change here yet.")
        }
    }

    static func state(_ state: SavedMoment.Take.State) -> String? {
        switch state {
        case .active: String(localized: "In the video")
        case .earlier: String(localized: "Used before")
        case .candidate: String(localized: "New")
        case .rejected: String(localized: "Not used")
        case .unrecognized: nil
        }
    }
}

extension SavedMoment {
    /// The row as the editor selects it. nil for a part without one of its own, such as the colors.
    static func selection(lane: String?, row: String?) -> EditorSelection? {
        guard let row, let kind = lane.flatMap({ kinds[$0] }) else { return nil }
        return EditorSelection(kind: kind, id: row)
    }

    static func lane(_ kind: EditorSelectionKind) -> String? { kinds.first { $0.value == kind }?.key }

    private static let kinds: [String: EditorSelectionKind] = [
        "text_elements": .text, "media_overlays": .mediaOverlay, "sound_effects": .soundEffect,
        "visual_blocks": .visualBlock, "motion_scenes": .motionScene, "caption_cues": .captionCue, "drawings": .drawing,
    ]
}

/// One generated moment: its picture, words, decorations and sound, and the versions of its picture (KRI-1819). Each
/// part shows the fields the server lists for it.
struct MomentPanel: View {
    private enum Tab: String { case moment = "Moment" }

    @ObservedObject var session: NativeEditorSession
    let moments: SavedMomentCoordinator
    @ObservedObject var clips: CutawayCoordinator
    let momentID: String
    let openTool: (EditorSelection) -> Void
    /// KRI-1828: this moment is the video's illustrated intro, whose place and language have their own screen.
    var openIntro: (() -> Void)? = nil
    let onDone: () -> Void
    @State private var tab = Tab.moment

    var body: some View {
        NativeEditorLanePanel(title: "Moment", tabs: [Tab.moment], tab: $tab, onDone: onDone, heading: String(localized: "Moment")) {
            VStack(alignment: .leading, spacing: 20) {
                if let problem = moments.problem, fieldProblem == nil {
                    KriaInlineFailure(text: problem).accessibilityIdentifier("moment-problem")
                }
                if let moment = moments.moment(momentID) {
                    content(moment)
                } else if moments.isLoading {
                    KriaWorkStatus(title: String(localized: "Opening moment…"))
                } else {
                    Text("This moment is no longer in the video.").kriaType(.body).foregroundStyle(KriaColor.mutedInk)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        // A drag on the preview changes the document many times; the last one is read.
        .task(id: session.document.momentRows) {
            try? await Task.sleep(for: .milliseconds(400))
            guard !Task.isCancelled, !session.isDirectManipulating, !session.isTimingGestureActive else { return }
            await moments.load(settling: true)
        }
    }

    @ViewBuilder private func content(_ moment: SavedMoment) -> some View {
        let isBusy = moments.sending != nil || session.isSaving
        let versions = MomentVersions(moment: moment, library: session.visualLibrary, sending: moments.sending?.change, isBusy: isBusy,
                                      refresh: { await session.refreshVisualLibrary() }, send: send)
        if let openIntro {
            Button("Opening settings", action: openIntro)
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                .accessibilityIdentifier("moment-open-intro")
        }
        if !moment.candidates.isEmpty { versions }
        ForEach(moment.parts) { part in
            MomentPartFields(part: part, locale: moment.locale, duration: session.duration, isBusy: isBusy,
                             problem: fieldProblem.flatMap { $0.part == part.id ? ($0.fields, $0.text) : nil },
                             openTool: SavedMoment.selection(lane: part.lane, row: part.rowID).map { row in { openTool(row) } },
                             change: { patch, shown in send(.patch(part: part.id, patch), shown) })
        }
        if moment.candidates.isEmpty { versions }
        if let clip = moment.cutawayID.flatMap({ id in clips.cutaway(id) }) {
            VStack(alignment: .leading, spacing: 8) {
                CutawayAnotherButton(id: clip.id, clips: clips, fullWidth: true)
                if clip.isMaking {
                    HStack(spacing: 6) { KriaActivity(size: 14); Text("Making a new version").kriaType(.label) }
                        .foregroundStyle(KriaColor.mutedInk)
                        .accessibilityElement(children: .combine)
                }
                if let problem = clips.problem(clip.id) { KriaInlineFailure(text: problem) }
            }
        }
        Button("Undo last change to this moment") { send(.undo, [:]) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true, isLoading: moments.sending?.change == .undo))
            .disabled(isBusy)
            .accessibilityIdentifier("moment-undo")
    }

    /// What went wrong with one field, said where she changed it. nil when that field is no longer there.
    private var fieldProblem: (part: String, fields: Set<String>, text: String)? {
        guard let text = moments.problem, case .patch(let id, let patch) = moments.refused,
              let part = moments.moment(momentID)?.parts.first(where: { $0.id == id }),
              patch.keys.contains(where: { part.fields[$0]?.edit == .local }) else { return nil }
        return (id, Set(patch.keys), text)
    }

    private func send(_ change: MomentChange, _ shown: [String: JSONValue]) {
        Task { await moments.send(change, to: momentID, shown: shown) }
    }
}

// MARK: Versions

/// A finished version waits here until she uses it or puts it aside, so it comes first.
private struct MomentVersions: View {
    let moment: SavedMoment
    let library: [CreationVisual]
    let sending: MomentChange?
    let isBusy: Bool
    let refresh: () async -> Void
    let send: (MomentChange, [String: JSONValue]) -> Void
    @State private var preview: CreationVisual?

    private var missing: [String] {
        let known = Set(library.map(\.id))
        return moment.takes.map(\.assetID).filter { !known.contains($0) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !moment.takes.isEmpty {
                Text("Versions").kriaType(.heading).accessibilityAddTraits(.isHeader)
            }
            ForEach(ordered, id: \.take.id) { entry in
                MomentVersionRow(name: CutawayText.version(entry.index), take: entry.take,
                                 asset: library.first { $0.id == entry.take.assetID }, sending: sending, isBusy: isBusy,
                                 preview: { preview = $0 }, send: { send($0, [:]) })
            }
        }
        .task(id: missing) { if !missing.isEmpty { await refresh() } }
        .sheet(item: $preview) { MomentPreview(asset: $0) }
    }

    /// Numbered as they were made; the ones that wait for her are on top.
    private var ordered: [(index: Int, take: SavedMoment.Take)] {
        let all = moment.takes.enumerated().map { (index: $0.offset, take: $0.element) }
        return all.filter { $0.take.state == .candidate } + all.filter { $0.take.state != .candidate }
    }
}

private struct MomentVersionRow: View {
    let name: String
    let take: SavedMoment.Take
    let asset: CreationVisual?
    let sending: MomentChange?
    let isBusy: Bool
    let preview: (CreationVisual) -> Void
    let send: (MomentChange) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                Group { if let asset { NativeVisualThumbnail(asset: asset) } else { KriaColor.softZinc } }
                    .dynamicTypeSize(.large) // its icon stays inside a picture that does not grow
                    .frame(width: 36, height: 64)
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text(name).kriaType(.button).foregroundStyle(KriaColor.ink)
                    if let state { Text(state).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
                }
                .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .accessibilityElement(children: .combine)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { actions }.fixedSize()
                VStack(alignment: .leading, spacing: 8) { actions }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(take.state == .candidate ? KriaColor.selectionSoft : KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("moment-version-\(take.id)")
    }

    private var state: String? {
        take.available ? MomentText.state(take.state) : String(localized: "This version can’t be used any more")
    }

    @ViewBuilder private var actions: some View {
        if let asset, asset.sourceURL != nil {
            Button("Preview") { preview(asset) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityLabel("Preview \(name)")
                .accessibilityIdentifier("moment-preview")
        }
        if take.available, take.state != .active, take.state != .unrecognized {
            Button(take.state == .candidate ? "Use" : "Bring back") { send(.accept(take: take.id)) }
                .buttonStyle(KriaButtonStyle(role: take.state == .candidate ? .primary : .secondary, size: .medium,
                                             isLoading: sending == .accept(take: take.id)))
                .disabled(isBusy)
                .accessibilityLabel(take.state == .candidate ? "Use \(name)" : "Bring back \(name)")
                .accessibilityIdentifier("moment-use")
        }
        if take.state == .candidate {
            Button("Don’t use") { send(.reject(take: take.id)) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: sending == .reject(take: take.id)))
                .disabled(isBusy)
                .accessibilityLabel("Don’t use \(name)")
                .accessibilityIdentifier("moment-reject")
        }
    }
}

private struct MomentPreview: View {
    let asset: CreationVisual
    @Environment(\.dismiss) private var dismiss
    @State private var player: AVPlayer?

    var body: some View {
        NavigationStack {
            VideoPlayer(player: player)
                .aspectRatio(9.0 / 16.0, contentMode: .fit)
                .clipShape(RoundedRectangle(cornerRadius: 16))
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(KriaColor.paper)
                .accessibilityIdentifier("moment-preview-video")
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
        .task {
            guard let url = asset.sourceURL else { return }
            let player = AVPlayer(url: url)
            player.isMuted = true
            self.player = player
            player.play()
        }
        .onDisappear { player?.pause() }
    }
}

// MARK: One part

private struct MomentPartFields: View {
    let part: SavedMoment.Part
    let locale: String?
    let duration: Double
    let isBusy: Bool
    let problem: (fields: Set<String>, text: String)?
    let openTool: (() -> Void)?
    let change: (_ patch: [String: JSONValue], _ shown: [String: JSONValue]) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ViewThatFits(in: .horizontal) {
                HStack { title; Spacer(minLength: 8); tool }
                VStack(alignment: .leading, spacing: 8) { title; tool }
            }
            ForEach(MomentField.order.filter { part.fields[$0]?.edit == .local }, id: \.self) { name in
                if name == "texts" {
                    otherLanguages
                } else if let field = part.fields[name] {
                    MomentField(name: name, value: field.value, duration: duration) { change([name: $0], [name: field.value ?? .null]) }
                        .disabled(isBusy)
                }
                if let problem, problem.fields.contains(name) {
                    KriaInlineFailure(text: problem.text).accessibilityIdentifier("moment-problem")
                }
            }
            ForEach(closed, id: \.reason) { entry in
                VStack(alignment: .leading, spacing: 2) {
                    Text(entry.names.formatted(.list(type: .and))).kriaType(.label).foregroundStyle(KriaColor.ink)
                    Text(entry.reason).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("moment-closed-\(part.id)")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("moment-part-\(part.id)")
    }

    private var title: some View {
        Text(MomentText.role(part.role)).kriaType(.heading).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
    }

    @ViewBuilder private var tool: some View {
        if let openTool, !part.hidden {
            Button("Open its tool", action: openTool)
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityLabel("Open the tool for \(MomentText.role(part.role))")
                .accessibilityIdentifier("moment-tool-\(part.id)")
        }
    }

    /// One line for each reason, with every field it closes.
    private var closed: [(reason: String, names: [String])] {
        var entries: [(reason: String, names: [String])] = []
        for name in MomentField.order {
            guard let field = part.fields[name], field.edit == .unavailable, let reason = MomentText.reason(field.reason) else { continue }
            let title = MomentText.field(name)
            if let index = entries.firstIndex(where: { $0.reason == reason }) {
                if !entries[index].names.contains(title) { entries[index].names.append(title) }
            } else { entries.append((reason, [title])) }
        }
        return entries
    }

    /// The language on screen is the row's own text; the others are kept beside it.
    @ViewBuilder private var otherLanguages: some View {
        let texts = part.fields["texts"]?.value
        ForEach((texts?.objectValue ?? [:]).keys.filter { $0 != locale }.sorted(), id: \.self) { language in
            let text = texts?.objectValue?[language]?.objectValue?["text"]?.stringValue ?? ""
            MomentTextField(title: Locale.current.localizedString(forIdentifier: language) ?? language, id: "moment-field-text-\(language)", text: text) {
                change(["texts": .object([language: .object(["text": .string($0)])])], ["texts": texts ?? .null])
            }
            .disabled(isBusy)
        }
    }
}

/// One field that may change. A value is sent once, when she lets go or finishes typing.
private struct MomentField: View {
    static let order = ["visible", "text", "texts", "x_frac", "y_frac", "scale", "size_px", "color", "font_family", "start_s", "end_s",
                        "at_s", "gain", "brightness", "contrast", "saturation", "warmth", "framing"]

    let name: String
    let value: JSONValue?
    let duration: Double
    let commit: (JSONValue) -> Void

    private var id: String { "moment-field-\(name)" }
    private var title: String { MomentText.field(name) }

    var body: some View {
        switch name {
        case "visible":
            Toggle(title, isOn: Binding(get: { value?.boolValue ?? true }, set: { commit(.bool($0)) }))
                .kriaType(.body)
                // The system draws the switch a little wider than its frame, and the panel's scroll view clips there.
                .padding(.trailing, 6)
                .frame(minHeight: 44).accessibilityIdentifier(id)
        case "text":
            MomentTextField(title: title, id: id, text: value?.stringValue ?? "") { commit(.string($0)) }
        case "color":
            MomentColorField(title: title, id: id, hex: value?.stringValue ?? "#FFFFFF") { commit(.string($0)) }
        case "font_family":
            VStack(alignment: .leading, spacing: 4) {
                Text(title).kriaType(.label).accessibilityHidden(true)
                NativeFontPicker(selection: value?.stringValue ?? EditorTextElement.defaultFontFamily, accessibilityID: id) {
                    if let family = $0 { commit(.string(family)) }
                }
            }
        case "size_px": slider(24...240, step: 1, format: { String(Int($0.rounded())) })
        case "x_frac", "y_frac", "gain": slider(0...1, step: 0.01, format: percent)
        case "scale": slider(0.05...1, step: 0.01, format: percent)
        case "brightness", "contrast", "saturation", "warmth": slider(-1...1, step: 0.01, format: percent)
        case "start_s", "end_s", "at_s":
            slider(0...max(duration, 0.1), step: 0.1, format: { Measurement(value: $0, unit: UnitDuration.seconds)
                .formatted(.measurement(width: .abbreviated, numberFormatStyle: .number.precision(.fractionLength(1)))) })
        // A field this build has no control for is not offered.
        default: EmptyView()
        }
    }

    private func percent(_ value: Double) -> String { value.formatted(.percent.precision(.fractionLength(0))) }

    private func slider(_ range: ClosedRange<Double>, step: Double, format: @escaping (Double) -> String) -> some View {
        let shown = value?.numberValue ?? (name == "gain" ? 1 : range.lowerBound)
        return MomentSlider(title: title, id: id, value: shown, range: min(range.lowerBound, shown)...max(range.upperBound, shown),
                            step: step, format: format) { commit(.number($0)) }
    }
}

struct MomentSlider: View {
    let title: String
    let id: String
    let value: Double
    let range: ClosedRange<Double>
    let step: Double
    let format: (Double) -> String
    let commit: (Double) -> Void
    @State private var draft: Double?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(title)
                Spacer(minLength: 8)
                Text(format(draft ?? value)).monospacedDigit()
            }
            .kriaType(.label)
            .accessibilityHidden(true)
            Slider(value: Binding(get: { draft ?? value }, set: { draft = ($0 / step).rounded() * step }), in: range) { editing in
                guard !editing, let draft, abs(draft - value) >= step / 2 else { return }
                commit(min(range.upperBound, max(range.lowerBound, draft)))
            }
            .frame(minHeight: 44)
            .accessibilityLabel(title)
            .accessibilityValue(format(draft ?? value))
            .accessibilityIdentifier(id)
        }
        .onChange(of: value) { draft = nil }
    }
}

private struct MomentTextField: View {
    let title: String
    let id: String
    let text: String
    let commit: (String) -> Void
    @State private var draft: String?
    @FocusState private var focused: Bool

    private var changed: Bool {
        guard let draft else { return false }
        return draft != text && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).kriaType(.label).accessibilityHidden(true)
            TextField(title, text: Binding(get: { draft ?? text }, set: { draft = String($0.prefix(500)) }), axis: .vertical)
                .kriaType(.body)
                .lineLimit(1...5)
                .focused($focused)
                .padding(.horizontal, 14).padding(.vertical, 12)
                .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .accessibilityLabel(title)
                .accessibilityIdentifier(id)
            if changed {
                Button("Save text") { focused = false; if let draft { commit(draft) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, size: .medium))
                    .accessibilityIdentifier("\(id)-save")
            }
        }
        .onChange(of: text) { draft = nil }
    }
}

private struct MomentColorField: View {
    let title: String
    let id: String
    let hex: String
    let commit: (String) -> Void
    @State private var draft: Color?

    var body: some View {
        ColorPicker(title, selection: Binding(get: { draft ?? nativeEditorColor(hex) }, set: { draft = $0 }), supportsOpacity: false)
            .kriaType(.body).frame(minHeight: 44)
            .accessibilityIdentifier(id)
            // The picker reports every point of a drag. The last one is sent.
            .task(id: draft) {
                guard let draft else { return }
                try? await Task.sleep(for: .milliseconds(600))
                let next = nativeEditorHex(draft)
                guard !Task.isCancelled, next.caseInsensitiveCompare(hex) != .orderedSame else { return }
                commit(next)
            }
            .onChange(of: hex) { draft = nil }
    }
}
