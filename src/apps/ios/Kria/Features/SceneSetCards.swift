import SwiftUI

/// One scene set in the transcript: Kria's ideas to pick from, the creator's own prompts, the making and the made
/// scenes with Open and Undo. A card holds controls and state text only; the thread says where it is and
/// `SceneSetCoordinator` makes the calls.
struct SceneSetRow: View {
    let current: SceneSet
    let phase: AskPhase<String>
    @ObservedObject var coordinator: SceneSetCoordinator
    let open: () -> Void
    /// Brings the end of the chat into view, so the open prompt's Save sits above the keyboard and the composer.
    let revealEditor: () -> Void

    var body: some View {
        VStack(alignment: .trailing, spacing: 10) {
            switch phase {
            case .open, .submitting, .failed, .stale:
                SceneIdeasCard(current: current, phase: phase, coordinator: coordinator, revealEditor: revealEditor)
            case .answered(let text):
                KriaYouChose(text: text).accessibilityIdentifier("scene-you-chose")
                if !current.picked.isEmpty {
                    SceneStatusCard(current: current, coordinator: coordinator, open: open)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

enum SceneCardText {
    /// `“words” · 0:12`. The isolates keep a right-to-left quote from reordering the marks and the time around it.
    static func quoteLine(_ scene: SceneSet.Scene) -> String? {
        guard !scene.quote.isEmpty else { return nil }
        let quote = "“\u{2068}\(scene.quote)\u{2069}”"
        return scene.quoteStart.map { "\(quote) · \(clock($0))" } ?? quote
    }

    static func timeLine(_ scene: SceneSet.Scene) -> String {
        guard let start = scene.start else { return String(localized: "Your scene") }
        guard let length = scene.length else { return clock(start) }
        return String(localized: "\(clock(start)) to \(clock(start + length))")
    }

    static func clock(_ seconds: Double) -> String {
        Duration.seconds(max(seconds, 0).rounded(.down)).formatted(.time(pattern: .minuteSecond))
    }

    static func skipped(_ reason: String?) -> String? {
        switch reason {
        case "no_speech": String(localized: "Kria found no spoken words to build scenes on.")
        case "too_short": String(localized: "This video is too short for scene ideas.")
        case "too_long": String(localized: "This video is too long for scene ideas.")
        case "no_room": String(localized: "Your video has no free moment for another scene.")
        default: nil
        }
    }
}

private struct SceneIdeasCard: View {
    let current: SceneSet
    let phase: AskPhase<String>
    @ObservedObject var coordinator: SceneSetCoordinator
    let revealEditor: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var draft: ScenePickDraft { coordinator.draft(for: current) }
    private var ideas: [SceneSet.Scene] { current.scenes.filter { $0.state == .idea } }
    private var isSending: Bool { if case .submitting = phase { true } else { false } }
    private var failure: String? { if case .failed(let text) = phase { text } else { nil } }

    private var makeTitle: String {
        switch draft.count {
        case 0: String(localized: "Make scenes")
        case 1: String(localized: "Make 1 scene")
        default: String(localized: "Make \(draft.count) scenes")
        }
    }

    var body: some View {
        Group {
            if let editor = draft.editor {
                SceneEditorCard(current: current, editor: editor, coordinator: coordinator)
            } else {
                picker
            }
        }
        .sensoryFeedback(.selection, trigger: draft.count)
        .onChange(of: draft.editor?.target) { _, target in if target != nil { revealEditor() } }
    }

    private var picker: some View {
        KriaQuestionCard(title: String(localized: "Add scenes"), helper: ideas.isEmpty ? SceneCardText.skipped(current.skipped) : nil) {
            VStack(spacing: 8) {
                ForEach(Array(ideas.enumerated()), id: \.element.id) { index, scene in
                    SceneChoiceRow(title: scene.title, quote: SceneCardText.quoteLine(scene), prompt: draft.prompt(for: scene),
                                   isEdited: draft.isEdited(scene.id), isPicked: draft.isPicked(scene.id),
                                   isLocked: isSending || (draft.isFull && !draft.isPicked(scene.id)), identifier: "scene-idea-\(index)",
                                   toggle: { change { $0.toggle(idea: scene.id) } }, edit: { change { $0.beginEdit(scene) } })
                }
                ForEach(Array(draft.own.enumerated()), id: \.element.id) { index, own in
                    SceneChoiceRow(title: String(localized: "Your scene"), quote: nil, prompt: own.prompt, isEdited: false, isPicked: own.isPicked,
                                   isLocked: isSending || (draft.isFull && !own.isPicked), identifier: "scene-own-\(index)",
                                   toggle: { change { $0.toggle(own: own.id) } }, edit: { change { $0.beginOwn(own.id) } })
                }
                if draft.isFull {
                    Text("Up to \(current.maxScenes) scenes").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 4)
                        .accessibilityIdentifier("scene-cap")
                } else {
                    describeOwn
                }
            }
            VStack(spacing: 8) {
                if let failure {
                    KriaInlineFailure(text: failure).accessibilityIdentifier("scene-pick-failed")
                }
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { notNow; make }
                    VStack(spacing: 8) { make; notNow }
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("scene-ideas-card")
    }

    private var describeOwn: some View {
        Button { change { $0.beginOwn(nil) } } label: {
            HStack(spacing: 12) {
                Image(systemName: "plus").font(.system(size: 15, weight: .semibold)).accessibilityHidden(true)
                Text("Describe your own scene").kriaType(.button).multilineTextAlignment(.leading)
                Spacer(minLength: 0)
            }
            .foregroundStyle(KriaColor.mutedInk)
            .padding(.horizontal, 14).frame(maxWidth: .infinity, minHeight: 52)
            .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(isSending)
        .accessibilityIdentifier("scene-describe-own")
    }

    private var notNow: some View {
        Button("Not now") { coordinator.notNow(current) }
            .buttonStyle(KriaButtonStyle(role: .secondary, onFill: true))
            .disabled(isSending)
            .accessibilityIdentifier("scene-not-now")
    }

    private var make: some View {
        Button(makeTitle) { coordinator.pick(current) }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: isSending))
            .disabled(draft.count == 0)
            .accessibilityIdentifier("scene-make")
    }

    private func change(_ edit: (inout ScenePickDraft) -> Void) {
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) { coordinator.changeDraft(current, edit) }
    }
}

/// An idea or an own prompt: the tick (the research-facts tick), its words, and the pencil that opens its prompt.
private struct SceneChoiceRow: View {
    let title: String
    let quote: String?
    let prompt: String
    let isEdited: Bool
    let isPicked: Bool
    let isLocked: Bool
    let identifier: String
    let toggle: () -> Void
    let edit: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 4) {
            Button(action: toggle) {
                HStack(alignment: .top, spacing: 12) {
                    tick
                    VStack(alignment: .leading, spacing: 3) {
                        Text(title).kriaType(.button).foregroundStyle(KriaColor.ink)
                        if let quote {
                            Text(quote).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        }
                        Text(prompt).kriaType(.label).foregroundStyle(KriaColor.ink)
                        if isEdited {
                            Text("Edited").kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                        }
                    }
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, 12).padding(.leading, 14)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(isPicked ? .isSelected : [])
            .accessibilityIdentifier(identifier)
            Button(action: edit) {
                Image(systemName: "pencil").font(.system(size: 15, weight: .semibold)).foregroundStyle(KriaColor.mutedInk)
                    .frame(width: 44, height: 44)
            }
            .buttonStyle(.plain)
            .padding(.top, 2).padding(.trailing, 2)
            .accessibilityLabel(Text("Edit “\(title)”"))
            .accessibilityIdentifier("\(identifier)-edit")
        }
        .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .opacity(isLocked && !isPicked ? 0.4 : 1)
        .disabled(isLocked)
    }

    private var tick: some View {
        RoundedRectangle(cornerRadius: 7, style: .continuous)
            .fill(isPicked ? KriaColor.ink : KriaColor.fillPressed)
            .frame(width: 22, height: 22)
            .overlay {
                if isPicked { Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).foregroundStyle(KriaColor.paper) }
            }
            .padding(.top, 1)
            .accessibilityHidden(true)
    }
}

/// The prompt of one idea, one own prompt, or a new own prompt, edited inside the card.
private struct SceneEditorCard: View {
    private static let counterFrom = 400

    let current: SceneSet
    let editor: ScenePickDraft.Editor
    @ObservedObject var coordinator: SceneSetCoordinator
    @FocusState private var focused: Bool
    /// The field's own text: a binding whose setter shortens the value leaves the field showing what was typed, so the
    /// limit is applied here, where the field sees it.
    @State private var text: String

    init(current: SceneSet, editor: ScenePickDraft.Editor, coordinator: SceneSetCoordinator) {
        self.current = current
        self.editor = editor
        self.coordinator = coordinator
        _text = State(initialValue: editor.text)
    }

    private var scene: SceneSet.Scene? {
        if case .idea(let id) = editor.target { current.scenes.first { $0.id == id } } else { nil }
    }

    private var title: String {
        switch editor.target {
        case .idea: scene?.title ?? ""
        case .own: String(localized: "Your scene")
        case .newOwn: String(localized: "Describe your own scene")
        }
    }

    var body: some View {
        KriaQuestionCard(title: title, helper: scene.flatMap(SceneCardText.quoteLine)) {
            VStack(alignment: .trailing, spacing: 6) {
                TextField(String(localized: "What should the scene show?"), text: $text, axis: .vertical)
                    .kriaType(.button).foregroundStyle(KriaColor.ink).tint(KriaColor.sky)
                    .lineLimit(3...8)
                    .focused($focused)
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .accessibilityIdentifier("scene-editor-field")
                if length >= Self.counterFrom {
                    Text(verbatim: "\(length)/\(ScenePickDraft.maxPromptLength)")
                        .kriaType(.caption).monospacedDigit()
                        .foregroundStyle(length >= ScenePickDraft.maxPromptLength ? KriaColor.failureText : KriaColor.mutedInk)
                        .accessibilityLabel(Text("\(length) of \(ScenePickDraft.maxPromptLength) characters"))
                        .accessibilityIdentifier("scene-editor-count")
                }
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { cancel; save }
                VStack(spacing: 8) { save; cancel }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("scene-editor-card")
        .onAppear { focused = true }
        .onChange(of: text) { _, value in
            let capped = ScenePickDraft.capped(value)
            if capped != value { text = capped }
            coordinator.changeDraft(current) { $0.setText(capped) }
        }
    }

    private var length: Int { ScenePickDraft.length(editor.text) }

    private var cancel: some View {
        Button("Cancel") { coordinator.changeDraft(current) { $0.cancelEdit() } }
            .buttonStyle(KriaButtonStyle(role: .secondary, onFill: true))
            .accessibilityIdentifier("scene-editor-cancel")
    }

    private var save: some View {
        Button("Save") { coordinator.changeDraft(current) { $0.save(in: current) } }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
            .disabled(!coordinator.draft(for: current).canSave)
            .accessibilityIdentifier("scene-editor-save")
    }
}

private struct SceneStatusCard: View {
    let current: SceneSet
    @ObservedObject var coordinator: SceneSetCoordinator
    let open: () -> Void

    private var picked: [SceneSet.Scene] { current.picked }
    private var title: String {
        if current.phase == .making { return String(localized: "Making your scenes") }
        return current.readyCount > 0 ? String(localized: "Scenes added") : String(localized: "Your scenes")
    }

    var body: some View {
        KriaQuestionCard(title: title, helper: current.phase == .making ? String(localized: "\(current.readyCount) of \(picked.count) ready") : nil) {
            VStack(spacing: 8) {
                ForEach(Array(picked.enumerated()), id: \.element.id) { index, scene in
                    SceneProgressRow(setID: current.id, scene: scene, index: index, canUndo: coordinator.canUndo(current),
                                     coordinator: coordinator, open: open)
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("scene-status-card")
        .onChange(of: current.readyCount) { _, ready in
            KriaAnnouncements.post(String(localized: "\(ready) of \(picked.count) ready"), repeatsAfter: 0)
        }
    }
}

private struct SceneProgressRow: View {
    let setID: String
    let scene: SceneSet.Scene
    let index: Int
    let canUndo: Bool
    @ObservedObject var coordinator: SceneSetCoordinator
    let open: () -> Void

    private var isRetrying: Bool { coordinator.isRetrying(set: setID, scene: scene.id) }
    /// The server refused the make for good (an older build, the feature turned off): the row stays `making` there.
    private var refusal: String? { scene.state == .making ? coordinator.makeFailure(set: setID, scene: scene.id) : nil }
    private var isMaking: Bool { (scene.state == .making && refusal == nil) || isRetrying }
    private var failed: Bool { (scene.state == .failed || refusal != nil) && !isRetrying }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 12) { words; Spacer(minLength: 0); actions }
                VStack(alignment: .leading, spacing: 8) { words; actions }
            }
            if coordinator.undoFailed(set: setID, scene: scene.id) {
                KriaInlineFailure(text: String(localized: "Couldn’t take this scene out.")).accessibilityIdentifier("scene-undo-failed-\(index)")
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading)
        .background(failed ? KriaColor.failureSoft : KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("scene-row-\(index)")
    }

    private var words: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(scene.title).kriaType(.button).foregroundStyle(scene.state == .undone ? KriaColor.mutedInk : KriaColor.ink)
            Text(SceneCardText.timeLine(scene)).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            state
        }
        .multilineTextAlignment(.leading)
        .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var state: some View {
        Group {
            if isMaking {
                HStack(spacing: 6) {
                    KriaSpinner(size: 14)
                    Text("Making").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
            } else if let refusal {
                Text(refusal).kriaType(.label).foregroundStyle(KriaColor.failureText)
            } else {
                switch scene.state {
                case .ready:
                    HStack(spacing: 4) {
                        Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).accessibilityHidden(true)
                        Text("Added").kriaType(.label)
                    }
                    .foregroundStyle(KriaColor.success)
                case .failed:
                    Text("Couldn’t make this one").kriaType(.label).foregroundStyle(KriaColor.failureText)
                case .undone:
                    Text("Taken out").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                default:
                    EmptyView()
                }
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("scene-state-\(index)")
    }

    @ViewBuilder private var actions: some View {
        if scene.state == .ready {
            HStack(spacing: 8) {
                Button("Open", action: open)
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                    .accessibilityIdentifier("scene-open-\(index)")
                Button("Undo") { coordinator.undo(set: setID, scene: scene.id) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: coordinator.isUndoing(set: setID, scene: scene.id)))
                    .disabled(!canUndo)
                    .accessibilityIdentifier("scene-undo-\(index)")
            }
        } else if failed, refusal == nil, scene.canRetry {
            Button("Retry") { coordinator.retry(set: setID, scene: scene.id) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityIdentifier("scene-retry-\(index)")
        }
    }
}
