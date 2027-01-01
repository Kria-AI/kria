import SwiftUI
import UIKit

/// One scene set in the transcript: Kria's ideas to pick from, the creator's own prompts, the making and the made
/// scenes with Open and Undo. A card holds controls and state text only; the thread says where it is and
/// `SceneSetCoordinator` makes the calls.
struct SceneSetRow: View {
    let current: SceneSet
    let phase: AskPhase<String>
    @ObservedObject var coordinator: SceneSetCoordinator
    /// The video is a Montage: nobody speaks in it, and a scene is a clip of its own (KRI-1741).
    var isMontage = false
    let open: (SceneSet.Scene) -> Void
    /// Brings the end of the chat into view, so the open prompt's Save sits above the keyboard and the composer.
    let revealEditor: () -> Void

    var body: some View {
        VStack(alignment: .trailing, spacing: 10) {
            switch phase {
            case .open, .submitting, .failed, .stale:
                SceneIdeasCard(current: current, phase: phase, isMontage: isMontage, coordinator: coordinator, revealEditor: revealEditor)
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

    /// KRI-1737, KRI-1741: a scene that pauses her video, or is a clip of its own in it, says so and how much longer the video gets. A cover, the usual case,
    /// says nothing.
    static func modeLine(_ mode: SceneSet.Scene.Mode, length: Double?) -> String? {
        guard mode != .cover else { return nil }
        guard let length else { return String(localized: "Plays on its own · video gets longer") }
        let added = Duration.seconds(length.rounded()).formatted(.units(allowed: [.seconds], width: .abbreviated))
        return String(localized: "Plays on its own · video gets \(added) longer")
    }

    static func timeLine(_ scene: SceneSet.Scene) -> String {
        guard let start = scene.start else { return String(localized: "Your scene") }
        guard let length = scene.length else { return clock(start) }
        return String(localized: "\(clock(start)) to \(clock(start + length))")
    }

    static func clock(_ seconds: Double) -> String {
        Duration.seconds(max(seconds, 0).rounded(.down)).formatted(.time(pattern: .minuteSecond))
    }

    /// One picture's price, in dollars, written the locale's way (`$0.04`, Turkish `$0,04`).
    static func price(_ usd: Double, locale: Locale = .current) -> String {
        usd.formatted(.currency(code: "USD").locale(locale))
    }

    /// KRI-1714: the set's picture notice, drawn above the confirm. It says "may": the designer decides a scene's
    /// pictures only when it makes the scene.
    static func pictureNotice(_ offer: SceneSet.PictureOffer, locale: Locale = .current) -> String {
        let price = price(offer.priceUSD, locale: locale)
        if offer.maxPictures == 1 { return String(localized: "Kria may make a picture for each scene, about \(price).") }
        return String(localized: "Kria may make up to \(offer.maxPictures) pictures for each scene, about \(price) each.")
    }

    static func pictureNote(_ note: SceneSet.Scene.PictureNote) -> String {
        switch note {
        case .refused: String(localized: "The image service turned down a picture, so the scene plays without it.")
        case .budget: String(localized: "Pictures are paused for now, so the scene plays without one.")
        case .failed: String(localized: "A picture couldn’t be made, so the scene plays without it.")
        case .off: String(localized: "Pictures were turned off, so the scene plays without them.")
        }
    }

    /// What a made scene says about its pictures: how many it draws, and why one it asked for is missing. The fields
    /// describe the first make, so nothing is said while a later version is shown (Undo would take one back) or made.
    static func pictureLines(_ scene: SceneSet.Scene) -> [String] {
        guard scene.state == .ready, scene.undoChangeID == nil, scene.change?.state != .making else { return [] }
        let made: String? = switch scene.picturesMade {
        case 0: nil
        case 1: String(localized: "1 generated picture")
        default: String(localized: "\(scene.picturesMade) generated pictures")
        }
        return [made, scene.picturesNote.map(pictureNote)].compactMap { $0 }
    }

    /// KRI-1732: what the frame check did, said only when it changed what she sees. A scene that passed, or that nothing
    /// looked at, says nothing.
    static func framesLine(_ scene: SceneSet.Scene) -> String? {
        guard scene.state == .ready || scene.isWaitingForVideo else { return nil }
        switch scene.frames {
        case .remade?: return String(localized: "Redesigned once after a quality check")
        case .fallback?: return String(localized: "Shows your words because the designs failed a quality check")
        default: return nil
        }
    }

    static func skipped(_ reason: String?, isMontage: Bool = false) -> String? {
        switch reason {
        case "no_speech" where isMontage:
            String(localized: "Describe a scene. It plays as its own clip, with no sound of its own, and makes your video longer.")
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
    let isMontage: Bool
    @ObservedObject var coordinator: SceneSetCoordinator
    let revealEditor: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    private var draft: ScenePickDraft { coordinator.draft(for: current) }

    /// KRI-1812: at the accessibility text sizes the open prompt is edited in `ScenePromptSheet` and the card keeps its
    /// picker. The sheet follows the draft's editor, so a card drawn again shows it again, and a text size change while
    /// it is open moves the prompt between the sheet and the card with its words kept. A swipe down is Cancel.
    private var editsInSheet: Binding<Bool> {
        Binding(get: { typeSize.isAccessibilitySize && draft.editor != nil },
                set: { shown in
                    guard !shown, typeSize.isAccessibilitySize, draft.editor != nil else { return }
                    coordinator.changeDraft(current) { $0.cancelEdit() }
                })
    }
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
            if let editor = draft.editor, !typeSize.isAccessibilitySize {
                SceneEditorCard(current: current, editor: editor, coordinator: coordinator)
            } else {
                picker
            }
        }
        .sensoryFeedback(.selection, trigger: draft.count)
        .onChange(of: draft.editor?.target) { _, target in if target != nil, !typeSize.isAccessibilitySize { revealEditor() } }
        .sheet(isPresented: editsInSheet) {
            if let editor = draft.editor { SceneEditorCard(current: current, editor: editor, coordinator: coordinator, inSheet: true) }
        }
    }

    private var picker: some View {
        KriaQuestionCard(title: String(localized: "Add scenes"), helper: ideas.isEmpty ? SceneCardText.skipped(current.skipped, isMontage: isMontage) : nil) {
            VStack(spacing: 8) {
                ForEach(Array(ideas.enumerated()), id: \.element.id) { index, scene in
                    SceneChoiceRow(title: scene.title, quote: SceneCardText.quoteLine(scene),
                                   mode: SceneCardText.modeLine(scene.mode, length: scene.length), prompt: draft.prompt(for: scene),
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
                if let offer = current.pictures {
                    // Her yes is recorded only once the notice is drawn above the confirm.
                    ScenePictureNotice(offer: offer).task(id: offer) { coordinator.showedPictures(current) }
                }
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

/// The set's picture notice: each picked scene may make generated pictures, at a price each.
private struct ScenePictureNotice: View {
    let offer: SceneSet.PictureOffer

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "photo").font(.system(size: 14, weight: .semibold)).foregroundStyle(KriaColor.mutedInk)
                .padding(.top, 2)
                .accessibilityHidden(true)
            Text(SceneCardText.pictureNotice(offer)).kriaType(.label).foregroundStyle(KriaColor.ink)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("scene-pictures-notice")
    }
}

/// An idea or an own prompt: the tick (the research-facts tick), its words, and the pencil that opens its prompt.
private struct SceneChoiceRow: View {
    let title: String
    let quote: String?
    var mode: String? = nil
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
                        if let mode {
                            Text(mode).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                        }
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

/// A scene's prompt field: it stops at the server's 500 characters and shows a count from 400. The field refuses what
/// does not fit before it lands (`SceneTextField`), so fast typing or a paste never leaves it longer than the draft
/// keeps (KRI-1729). `kept` is the draft's text it opens on.
private struct ScenePromptField: View {
    let kept: String
    /// `scene-editor` for a pick, `scene-change` for a made scene.
    let identifier: String
    /// In `ScenePromptSheet` the field takes the room above the keyboard and scrolls inside itself, so the line being
    /// typed stays in view; in the chat it grows from three to eight lines.
    let fillsSheet: Bool
    let changed: (String) -> Void
    @State private var text: String
    /// Reported by the UIKit field for the sheet's outline: `@FocusState` does not follow a `UIViewRepresentable`.
    @State private var focused = false
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.chatRowsReturn) private var rowsReturn

    init(kept: String, identifier: String, fillsSheet: Bool = false, changed: @escaping (String) -> Void) {
        self.kept = kept
        self.identifier = identifier
        self.fillsSheet = fillsSheet
        self.changed = changed
        _text = State(initialValue: kept)
    }

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            if fillsSheet { sheetField } else { inlineField }
            if let count = ScenePickDraft.promptCount(text) {
                Text(verbatim: count)
                    .kriaType(.caption).monospacedDigit()
                    .foregroundStyle(length >= ScenePickDraft.maxPromptLength ? KriaColor.failureText : KriaColor.mutedInk)
                    .accessibilityLabel(Text("\(length) of \(ScenePickDraft.maxPromptLength) characters"))
                    .accessibilityIdentifier("\(identifier)-count")
            }
        }
        .onChange(of: text) { _, value in changed(value) }
    }

    /// At the accessibility text sizes the keyboard leaves the chat a strip about 190 pt tall: a field that raised it on
    /// opening was scrolled into view and pushed Save and Cancel under the composer. There a tap types (KRI-1780).
    /// Drawn again by the chat's safety net it was open before, and the keyboard may be on the composer by now.
    private var inlineField: some View {
        SceneTextField(placeholder: placeholder, text: $text, limit: ScenePickDraft.maxPromptLength, lines: 3...8,
                       identifier: "\(identifier)-field", focusesOnAppear: !typeSize.isAccessibilitySize && !rowsReturn)
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    /// The sheet has the room and its Save and Cancel sit on top, so this field takes the keyboard at once. It fills the
    /// sheet above the keyboard and scrolls inside itself with its caret in view, outlined like the Edit words fields.
    private var sheetField: some View {
        SceneTextField(placeholder: placeholder, text: $text, limit: ScenePickDraft.maxPromptLength, lines: 3...8,
                       identifier: "\(identifier)-field", focusesOnAppear: true, focused: $focused, fills: true)
            .padding(14)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(focused ? KriaColor.border : KriaColor.line, lineWidth: focused ? 2 : 1)
                    .allowsHitTesting(false)
            }
    }

    private var placeholder: String { String(localized: "What should the scene show?") }
    private var length: Int { ScenePickDraft.length(text) }
}

/// KRI-1812: at the accessibility text sizes a scene's prompt is edited here, not in the chat. A field of up to eight
/// lines (about 407 pt) does not fit the strip the keyboard leaves the chat (about 164 pt), and the chat follows the
/// card's end, not the caret, so the line being typed sank under the composer. As in `SceneWordsSheet`, Cancel and Save
/// sit on top, out of the keyboard's way. Large only: at these sizes the medium height leaves the field almost no room
/// above the keyboard, as `KriaSourceWindowEditor` found.
private struct ScenePromptSheet<Field: View>: View {
    let title: String
    let helper: String?
    /// `scene-editor` or `scene-change`: Save and Cancel keep the card's identifiers.
    let identifier: String
    let canSave: Bool
    let save: () -> Void
    let cancel: () -> Void
    @ViewBuilder let field: Field

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 12) {
                if let helper {
                    Text(helper).kriaType(.label).foregroundStyle(KriaColor.mutedInk).lineLimit(2)
                }
                field
            }
            .padding(16)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(KriaColor.paper)
            .navigationTitle(Text(verbatim: title))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: cancel).accessibilityIdentifier("\(identifier)-cancel")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save", action: save).disabled(!canSave).accessibilityIdentifier("\(identifier)-save")
                }
            }
        }
        .presentationDetents([.large])
        .accessibilityIdentifier("\(identifier)-sheet")
    }
}

/// The prompt of one idea, one own prompt, or a new own prompt, edited inside the card, or in `ScenePromptSheet` at the
/// accessibility text sizes.
private struct SceneEditorCard: View {
    let current: SceneSet
    let editor: ScenePickDraft.Editor
    @ObservedObject var coordinator: SceneSetCoordinator
    var inSheet = false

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
        if inSheet {
            ScenePromptSheet(title: title, helper: scene.flatMap(SceneCardText.quoteLine), identifier: "scene-editor",
                             canSave: canSave, save: saveEdit, cancel: cancelEdit) { field(fillsSheet: true) }
        } else {
            KriaQuestionCard(title: title, helper: scene.flatMap(SceneCardText.quoteLine)) {
                field(fillsSheet: false)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { cancel; save }
                    VStack(spacing: 8) { save; cancel }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("scene-editor-card")
        }
    }

    private func field(fillsSheet: Bool) -> some View {
        ScenePromptField(kept: editor.text, identifier: "scene-editor", fillsSheet: fillsSheet) { text in
            coordinator.changeDraft(current) { $0.setText(text) }
        }
    }

    private var canSave: Bool { coordinator.draft(for: current).canSave }
    private func saveEdit() { coordinator.changeDraft(current) { $0.save(in: current) } }
    private func cancelEdit() { coordinator.changeDraft(current) { $0.cancelEdit() } }

    private var cancel: some View {
        Button("Cancel", action: cancelEdit)
            .buttonStyle(KriaButtonStyle(role: .secondary, onFill: true))
            .accessibilityIdentifier("scene-editor-cancel")
    }

    private var save: some View {
        Button("Save", action: saveEdit)
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
            .disabled(!canSave)
            .accessibilityIdentifier("scene-editor-save")
    }
}

private struct SceneStatusCard: View {
    let current: SceneSet
    @ObservedObject var coordinator: SceneSetCoordinator
    let open: (SceneSet.Scene) -> Void
    @Environment(\.dynamicTypeSize) private var typeSize
    /// KRI-1812: the chat's Edit prompt opened at an accessibility text size edits in `ScenePromptSheet`. The editor's
    /// panel opens the same prompt for its own inline field, so the sheet is this card's state, not the coordinator's:
    /// the chat under the editor never presents it. The sheet is tied to the tapped card, not to whichever prompt
    /// happens to be open: a text size change can hide one scene's inline edit while another scene's pencil is tapped.
    /// It stays open across a text size change, as the card behind it switches.
    @State private var sheetCard: String?
    /// `sheet(item:)` clears the item before `onDismiss`, so Cancel on a swipe still names the card the sheet showed.
    @State private var sheetDismissCard: String?

    private var picked: [SceneSet.Scene] { current.picked }
    private var title: String {
        if current.isMaking { return String(localized: "Making your scenes") }
        if current.scenes.contains(where: \.isWaitingForVideo) { return String(localized: "Scenes ready for your video") }
        return current.madeCount > 0 ? String(localized: "Scenes added") : String(localized: "Your scenes")
    }

    /// A made scene of this set whose prompt is open: the card becomes its editor, as the ideas card does, below the
    /// accessibility text sizes.
    private var editing: SceneSet.Scene? {
        picked.first { scene in scene.cardID.map { coordinator.promptEdits[$0] != nil } ?? false }
    }

    var body: some View {
        Group {
            // Keep the rows while the sheet is up, including after a drop back to the default size, so the inline
            // editor does not mount behind the sheet and take the keyboard.
            if sheetCard == nil, let editing, let card = editing.cardID, !typeSize.isAccessibilitySize {
                SceneChangePromptCard(scene: editing, card: card, coordinator: coordinator)
            } else {
                KriaQuestionCard(title: title, helper: current.isMaking ? String(localized: "\(current.madeCount) of \(picked.count) ready") : nil) {
                    VStack(spacing: 8) {
                        ForEach(Array(picked.enumerated()), id: \.element.id) { index, scene in
                            SceneProgressRow(setID: current.id, scene: scene, index: index, canUndo: coordinator.canUndo(current),
                                             coordinator: coordinator, open: open, editPrompt: editPrompt)
                        }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("scene-status-card")
                .onChange(of: current.madeCount) { _, ready in
                    KriaAnnouncements.post(String(localized: "\(ready) of \(picked.count) ready"), repeatsAfter: 0)
                }
            }
        }
        // Save closes it once a change was sent; Cancel and a swipe down close the prompt.
        .onChange(of: coordinator.promptEdits) { _, edits in
            if let card = sheetCard, edits[card] == nil { sheetCard = nil }
        }
        .sheet(item: sheetItem, onDismiss: {
            if let card = sheetDismissCard { coordinator.cancelPromptEdit(card: card) }
            sheetDismissCard = nil
        }) { item in
            if let scene = current.scene(card: item.id) {
                SceneChangePromptCard(scene: scene, card: item.id, coordinator: coordinator, inSheet: true)
                    .id(item.id)
            }
        }
    }

    private var sheetItem: Binding<ScenePromptSheetCard?> {
        Binding(get: { sheetCard.map(ScenePromptSheetCard.init(id:)) },
                set: { item in
                    if let item {
                        sheetCard = item.id
                        sheetDismissCard = item.id
                    } else {
                        // Save can clear `sheetCard` before the sheet finishes dismissing.
                        if sheetDismissCard == nil { sheetDismissCard = sheetCard }
                        sheetCard = nil
                    }
                })
    }

    private func editPrompt(card: String) {
        coordinator.beginPromptEdit(card: card)
        if typeSize.isAccessibilitySize, coordinator.promptEdits[card] != nil {
            sheetDismissCard = card
            sheetCard = card
        }
    }
}

/// The made-scene card whose prompt the accessibility sheet is editing.
private struct ScenePromptSheetCard: Identifiable {
    let id: String
}

/// A made scene's prompt, edited inside the card, or in `ScenePromptSheet` when the chat opens it at the accessibility
/// text sizes. Save makes a new version of the scene in the same card.
private struct SceneChangePromptCard: View {
    let scene: SceneSet.Scene
    let card: String
    @ObservedObject var coordinator: SceneSetCoordinator
    var inSheet = false

    var body: some View {
        if inSheet {
            ScenePromptSheet(title: scene.title, helper: SceneCardText.quoteLine(scene), identifier: "scene-change",
                             canSave: coordinator.canSavePrompt(card: card), save: saveEdit, cancel: cancelEdit) {
                field(fillsSheet: true)
            }
        } else {
            KriaQuestionCard(title: scene.title, helper: SceneCardText.quoteLine(scene)) {
                field(fillsSheet: false)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { cancel; save }
                    VStack(spacing: 8) { save; cancel }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("scene-change-editor")
        }
    }

    private func field(fillsSheet: Bool) -> some View {
        ScenePromptField(kept: coordinator.promptEdits[card] ?? scene.prompt, identifier: "scene-change", fillsSheet: fillsSheet) { text in
            coordinator.setPrompt(card: card, text)
        }
    }

    private func saveEdit() { coordinator.savePrompt(card: card) }
    private func cancelEdit() { coordinator.cancelPromptEdit(card: card) }

    private var cancel: some View {
        Button("Cancel", action: cancelEdit)
            .buttonStyle(KriaButtonStyle(role: .secondary, onFill: true))
            .accessibilityIdentifier("scene-change-cancel")
    }

    private var save: some View {
        Button("Save", action: saveEdit)
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
            .disabled(!coordinator.canSavePrompt(card: card))
            .accessibilityIdentifier("scene-change-save")
    }
}

/// The pencil on a made scene: Edit prompt or Edit words. Closed while anything of its set writes the draft.
private struct SceneChangeMenu: View {
    let title: String
    let card: String
    let identifier: String
    @ObservedObject var coordinator: SceneSetCoordinator
    @Binding var showsWords: Bool
    let editPrompt: () -> Void

    var body: some View {
        Menu {
            Button(action: editPrompt) { Label("Edit prompt", systemImage: "pencil") }
            Button { showsWords = true } label: { Label("Edit words", systemImage: "textformat") }
        } label: {
            Image(systemName: "pencil").font(.system(size: 15, weight: .semibold)).foregroundStyle(KriaColor.ink)
                .frame(width: 44, height: 44)
                .background(KriaColor.fill, in: Circle())
                .contentShape(Circle())
        }
        .disabled(!coordinator.canChange(card: card))
        .accessibilityLabel(Text("Change “\(title)”"))
        .accessibilityIdentifier(identifier)
    }
}

/// What a made scene's change is doing: being made, or why the last one did not land. Nil when there is nothing to say.
private struct SceneChangeNote: View {
    let scene: SceneSet.Scene
    let card: String
    let identifier: String
    @ObservedObject var coordinator: SceneSetCoordinator

    var body: some View {
        if coordinator.isChanging(card: card) {
            HStack(spacing: 6) {
                KriaActivity(size: 14)
                Text("Making a new version").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("\(identifier)-making")
            if coordinator.refusal(card: card) == .conflict {
                KriaInlineFailure(text: String(localized: "Kria is already making a new version of this scene."))
                    .accessibilityIdentifier("\(identifier)-failed")
            }
        } else if let reason {
            KriaInlineFailure(text: reason).accessibilityIdentifier("\(identifier)-failed")
        }
    }

    /// A request the server refused, else a change that failed after it was accepted. A refused word is shown at its
    /// field in the Edit words sheet, not here.
    private var reason: String? {
        switch coordinator.refusal(card: card) {
        case .conflict?: return String(localized: "This scene changed since you opened it. Try again.")
        case .words?: return nil
        case let refusal?: return refusal.message
        case nil: return scene.change?.state == .failed ? SceneChange.reason(scene.change?.errorCode) : nil
        }
    }
}

private struct SceneProgressRow: View {
    let setID: String
    let scene: SceneSet.Scene
    let index: Int
    let canUndo: Bool
    @ObservedObject var coordinator: SceneSetCoordinator
    let open: (SceneSet.Scene) -> Void
    let editPrompt: (String) -> Void
    @State private var showsWords = false

    private var isRetrying: Bool { coordinator.isRetrying(set: setID, scene: scene.id) }
    private var card: String? { scene.cardID }
    private var isChanging: Bool { card.map { coordinator.isChanging(card: $0) } ?? false }
    /// The newest change landed and Undo takes it back.
    private var showsNewVersion: Bool { scene.change.map { $0.state == .ready && $0.id == scene.undoChangeID } ?? false }
    /// The server refused the make for good (an older build, the feature turned off): the row stays `making` there.
    private var refusal: String? { scene.isBeingMade ? coordinator.makeFailure(set: setID, scene: scene.id) : nil }
    private var isMaking: Bool { (scene.isBeingMade && refusal == nil) || isRetrying }
    private var failed: Bool { (scene.state == .failed || refusal != nil) && !isRetrying }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 12) { words; Spacer(minLength: 0); actions }
                VStack(alignment: .leading, spacing: 8) { words; actions }
            }
            if let card {
                SceneChangeNote(scene: scene, card: card, identifier: "scene-change-\(index)", coordinator: coordinator)
            }
            if let failure = coordinator.undoFailure(set: setID, scene: scene.id) {
                KriaInlineFailure(text: failure).accessibilityIdentifier("scene-undo-failed-\(index)")
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading)
        .background(failed ? KriaColor.failureSoft : KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("scene-row-\(index)")
        .sheet(isPresented: $showsWords) {
            if let card { SceneWordsSheet(coordinator: coordinator, card: card) }
        }
    }

    private var words: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(scene.title).kriaType(.button).foregroundStyle(scene.state == .undone ? KriaColor.mutedInk : KriaColor.ink)
            Text(SceneCardText.timeLine(scene)).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            if scene.state == .making || scene.state == .ready, let mode = SceneCardText.modeLine(scene.placedMode, length: scene.length) {
                Text(mode).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("scene-mode-\(index)")
            }
            if let frames = SceneCardText.framesLine(scene) {
                Text(frames).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("scene-frames-\(index)")
            }
            let pictures = SceneCardText.pictureLines(scene)
            if !pictures.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(pictures, id: \.self) { Text($0).kriaType(.caption).foregroundStyle(KriaColor.mutedInk) }
                }
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("scene-pictures-\(index)")
            }
            state
        }
        .multilineTextAlignment(.leading)
        .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var state: some View {
        Group {
            if isMaking {
                HStack(spacing: 6) {
                    KriaActivity(size: 14)
                    Text("Making").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
            } else if let refusal {
                Text(refusal).kriaType(.label).foregroundStyle(KriaColor.failureText)
            } else if scene.isWaitingForVideo {
                HStack(spacing: 4) {
                    Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).accessibilityHidden(true)
                    Text("Ready for your video").kriaType(.label)
                }
                .foregroundStyle(KriaColor.success)
            } else {
                switch scene.state {
                case .ready:
                    HStack(spacing: 4) {
                        Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).accessibilityHidden(true)
                        Text(showsNewVersion ? String(localized: "New version added") : String(localized: "Added")).kriaType(.label)
                    }
                    .foregroundStyle(KriaColor.success)
                case .failed:
                    // KRI-1727: her Visuals filled while it was made; Retry works once one is removed.
                    Text(scene.errorCode == "visuals_full"
                         ? String(localized: "Your Visuals are full. Remove one, then tap Retry.")
                         : String(localized: "Couldn’t make this one"))
                        .kriaType(.label).foregroundStyle(KriaColor.failureText)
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
                if let card {
                    SceneChangeMenu(title: scene.title, card: card, identifier: "scene-change-\(index)", coordinator: coordinator,
                                    showsWords: $showsWords, editPrompt: { editPrompt(card) })
                }
                Button("Open") { open(scene) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                    .accessibilityIdentifier("scene-open-\(index)")
                // After a change, Undo brings the earlier scene back; with none to take back it takes the scene out.
                Button("Undo") { coordinator.undo(set: setID, scene: scene.id) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: coordinator.isUndoing(set: setID, scene: scene.id)))
                    .disabled(!canUndo || isChanging)
                    .accessibilityIdentifier("scene-undo-\(index)")
            }
        } else if failed, refusal == nil, scene.canRetry {
            Button("Retry") { coordinator.retry(set: setID, scene: scene.id) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityIdentifier("scene-retry-\(index)")
        }
    }
}

/// Edit words: one field per word the scene shows, each stopping at its word's limit, with a count near it. Save sends
/// only the words that changed. A word the server refuses keeps its text, and its reason shows under it.
private struct SceneWordsSheet: View {
    @ObservedObject var coordinator: SceneSetCoordinator
    let card: String
    @Environment(\.dismiss) private var dismiss
    @State private var draft: SceneWordsDraft?
    /// Save was tapped: the sheet closes on the change's first answer unless a word was refused.
    @State private var saving = false

    private var refusal: (key: String, message: String)? {
        if case .words(let key, let message)? = coordinator.refusal(card: card) { (key, message) } else { nil }
    }
    private var submitting: Bool { coordinator.isSubmitting(card: card) }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) { SceneWordsForm(coordinator: coordinator, card: card, draft: $draft) }
                    .disabled(submitting)
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(KriaColor.paper)
            .navigationTitle(Text("Edit words"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.accessibilityIdentifier("scene-words-cancel")
                }
                ToolbarItem(placement: .confirmationAction) {
                    if submitting {
                        KriaActivity(size: 16).accessibilityIdentifier("scene-words-saving")
                    } else {
                        Button("Save") {
                            guard let draft else { return }
                            saving = true
                            coordinator.saveWords(card: card, draft)
                        }
                        .disabled((draft?.changed.isEmpty ?? true) || !coordinator.canChange(card: card))
                        .accessibilityIdentifier("scene-words-save")
                    }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .accessibilityIdentifier("scene-words-sheet")
        .onAppear { coordinator.loadWords(card: card) }
        .onChange(of: coordinator.words[card], initial: true) { _, state in
            if case .loaded(let words)? = state, draft?.words != words { draft = SceneWordsDraft(words) }
        }
        .onChange(of: submitting) { _, now in
            guard saving, !now else { return }
            saving = false
            if refusal == nil { dismiss() }
        }
    }

}

private struct SceneWordsForm: View {
    @ObservedObject var coordinator: SceneSetCoordinator
    let card: String
    @Binding var draft: SceneWordsDraft?

    private var refusal: (key: String, message: String)? {
        if case .words(let key, let message)? = coordinator.refusal(card: card) { (key, message) } else { nil }
    }

    @ViewBuilder var body: some View {
        switch coordinator.words[card] {
        case .loaded?:
            if let draft {
                if let refusal, !draft.words.words.contains(where: { $0.key == refusal.key }) {
                    KriaInlineFailure(text: refusal.message).accessibilityIdentifier("scene-words-refused")
                }
                ForEach(Array(draft.words.words.enumerated()), id: \.element.id) { index, word in
                    SceneWordField(word: word, initial: draft.text(word.key), index: index,
                                   refusal: refusal?.key == word.key ? refusal?.message : nil) { text in
                        self.draft?.set(word.key, text)
                        coordinator.clearRefusal(card: card)
                    }
                    .id(draft.words.operationID + "/" + word.key)
                }
            }
        case .outdated(let message)?:
            Text(message).kriaType(.body).foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("scene-words-outdated")
        case .failed?:
            KriaInlineFailure(text: String(localized: "Couldn’t load this scene’s words.")).accessibilityIdentifier("scene-words-failed")
            Button("Retry") { coordinator.loadWords(card: card) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
        case .loading?, nil:
            KriaActivity(size: 20).frame(maxWidth: .infinity, minHeight: 88)
        }
    }
}

/// One word of a scene. Its field refuses what does not fit its `maxChars` before it lands, as the prompt's does.
private struct SceneWordField: View {
    let word: SceneWords.Word
    let index: Int
    let refusal: String?
    let changed: (String) -> Void
    /// Reported by the UIKit field: `@FocusState` does not follow a `UIViewRepresentable`'s first responder.
    @State private var focused = false
    @State private var text: String

    init(word: SceneWords.Word, initial: String, index: Int, refusal: String?, changed: @escaping (String) -> Void) {
        self.word = word
        self.index = index
        self.refusal = refusal
        self.changed = changed
        _text = State(initialValue: initial)
    }

    private var length: Int { ScenePickDraft.length(text) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 4) {
                SceneTextField(placeholder: "", label: word.text, text: $text, limit: word.maxChars, lines: 1...4,
                               identifier: "scene-word-\(index)", type: .body, tint: KriaColor.ink, focused: $focused)
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .overlay {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .strokeBorder(refusal != nil ? KriaColor.failureText : focused ? KriaColor.border : KriaColor.line,
                                          lineWidth: focused ? 2 : 1)
                            .allowsHitTesting(false)
                    }
                let cleared = text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                Button {
                    text = cleared ? word.text : ""
                } label: {
                    Image(systemName: cleared ? "arrow.uturn.backward" : "trash")
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel(cleared ? Text("Undo") : Text("Remove"))
                .accessibilityIdentifier("scene-word-remove-\(index)")
            }
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let refusal {
                    Text(refusal).kriaType(.label).foregroundStyle(KriaColor.failureText)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("scene-word-refusal-\(index)")
                }
                Spacer(minLength: 0)
                if length * 5 >= word.maxChars * 4 {
                    Text(verbatim: "\(length)/\(word.maxChars)")
                        .kriaType(.caption).monospacedDigit()
                        .foregroundStyle(length >= word.maxChars ? KriaColor.failureText : KriaColor.mutedInk)
                        .accessibilityLabel(Text("\(length) of \(word.maxChars) characters"))
                        .accessibilityIdentifier("scene-word-count-\(index)")
                }
            }
        }
        .onChange(of: text) { _, value in changed(value) }
    }
}

struct SceneCardChanges: View {
    @State private var showsWords = false
    var versionName: String? = nil
    @ObservedObject var coordinator: SceneSetCoordinator
    let card: String

    var body: some View {
        if let made = coordinator.madeScene(card: card) {
            VStack(alignment: .leading, spacing: 10) {
                if coordinator.promptEdits[card] != nil {
                    SceneChangePromptCard(scene: made.scene, card: card, coordinator: coordinator)
                } else {
                    Text(versionName ?? made.scene.title).kriaType(.button).foregroundStyle(KriaColor.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    NativeEditorDestinationRow(title: String(localized: "Edit prompt"), identifier: "native-editor-scene-edit-prompt") {
                        coordinator.beginPromptEdit(card: card)
                    }.disabled(!coordinator.canChange(card: card))
                    NativeEditorDestinationRow(title: String(localized: "Edit words"), identifier: "native-editor-scene-edit-words") {
                        showsWords = true
                    }.disabled(!coordinator.canChange(card: card))
                }
                SceneChangeNote(scene: made.scene, card: card, identifier: "native-editor-scene-change", coordinator: coordinator)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("native-editor-scene-changes")
            .sheet(isPresented: $showsWords) { SceneWordsSheet(coordinator: coordinator, card: card) }
        }
    }
}

/// A scene card's text field: it never holds more than `limit` code points (KRI-1729). SwiftUI's `TextField` takes a
/// keystroke before its binding sees it, and a value shortened in `onChange` does not always reach a field that is still
/// taking fast input: a prompt held 511 characters while its count said 500. This field decides each change before UIKit
/// applies it (`ScenePickDraft.fitting`), so typing at the limit puts nothing in and a paste puts in what fits; a change
/// that went around that (the end of a composition) is cut back at once.
///
/// It grows from `lines.lowerBound` to `lines.upperBound` lines and then scrolls, in `type` with Dynamic Type, and
/// `placeholder` is its prompt and, unless `label` names one, its VoiceOver label. `focused` follows the keyboard, for a field
/// that draws its own focus. A field that `fills` takes the height it is offered instead and scrolls inside it, keeping the
/// caret in view as the keyboard comes and goes (`ScenePromptSheet`, KRI-1812).
private struct SceneTextField: View {
    let placeholder: String
    var label: String? = nil
    @Binding var text: String
    let limit: Int
    let lines: ClosedRange<Int>
    let identifier: String
    var focusesOnAppear = false
    var type: KriaType = .button
    var tint: Color = KriaColor.sky
    var focused: Binding<Bool> = .constant(false)
    var fills = false

    var body: some View {
        SceneTextView(label: label ?? placeholder, text: $text, limit: limit, lines: lines, identifier: identifier,
                      focusesOnAppear: focusesOnAppear, type: type, tint: tint, focused: focused, fills: fills)
            .overlay(alignment: .topLeading) {
                if text.isEmpty, !placeholder.isEmpty {
                    Text(placeholder).kriaType(type).foregroundStyle(KriaColor.mutedInk)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
    }
}

/// The UIKit font of a scene text field.
enum SceneFieldFont {
    /// The face `.kriaType(type)` draws, at its size, scaled like body text. `traits` picks a text size other than the
    /// current one. The app bundles Inter 400, 500 and 700 only: for `.button`'s and `.heading`'s semibold SwiftUI draws
    /// Inter-Medium, while a UIKit descriptor asking for semibold resolves to Inter-Bold, so the field asks for medium
    /// (pinned by `SceneTextFontTests`).
    static func font(_ type: KriaType, compatibleWith traits: UITraitCollection? = nil) -> UIFont {
        let weight: UIFont.Weight = switch type {
        case .title, .display: .bold
        case .heading, .button, .label: .medium
        case .body, .caption: .regular
        }
        let inter = UIFontDescriptor(fontAttributes: [.family: "Inter", .traits: [UIFontDescriptor.TraitKey.weight: weight]])
        let base = UIFont(descriptor: inter, size: type.size), metrics = UIFontMetrics(forTextStyle: .body)
        return traits.map { metrics.scaledFont(for: base, compatibleWith: $0) } ?? metrics.scaledFont(for: base)
    }
}

private struct SceneTextView: UIViewRepresentable {
    let label: String
    @Binding var text: String
    let limit: Int
    let lines: ClosedRange<Int>
    let identifier: String
    let focusesOnAppear: Bool
    let type: KriaType
    let tint: Color
    @Binding var focused: Bool
    let fills: Bool

    private var font: UIFont { SceneFieldFont.font(type) }

    func makeUIView(context: Context) -> FocusingTextView {
        let view = FocusingTextView()
        view.delegate = context.coordinator
        view.font = font
        view.adjustsFontForContentSizeCategory = true
        view.textColor = UIColor(KriaColor.ink)
        view.tintColor = UIColor(tint)
        view.backgroundColor = .clear
        view.textContainerInset = .zero
        view.textContainer.lineFragmentPadding = 0
        view.isScrollEnabled = fills
        view.keepsCaretInView = fills
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.text = text
        view.focusesOnAppear = focusesOnAppear
        context.coordinator.committed = ScenePickDraft.length(text)
        return view
    }

    func updateUIView(_ view: FocusingTextView, context: Context) {
        context.coordinator.parent = self
        view.accessibilityLabel = label
        view.accessibilityIdentifier = identifier
        if view.markedTextRange == nil, view.text != text {
            view.text = text
            context.coordinator.committed = ScenePickDraft.length(text)
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView view: FocusingTextView, context: Context) -> CGSize? {
        let width = proposal.width.flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? (view.bounds.width > 0 ? view.bounds.width : 320)
        let line = (view.font ?? font).lineHeight
        if fills {
            let height = proposal.height.flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? ceil(line * CGFloat(lines.upperBound))
            return CGSize(width: width, height: height)
        }
        let content = ceil(view.sizeThatFits(CGSize(width: width, height: .greatestFiniteMagnitude)).height)
        let highest = ceil(line * CGFloat(lines.upperBound))
        view.isScrollEnabled = content > highest
        return CGSize(width: width, height: min(max(content, ceil(line * CGFloat(lines.lowerBound))), highest))
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    final class Coordinator: NSObject, UITextViewDelegate {
        var parent: SceneTextView
        /// The length of the text while no composition was open: the most a finished composition may leave.
        var committed = 0

        init(_ parent: SceneTextView) { self.parent = parent }

        func textView(_ textView: UITextView, shouldChangeTextIn range: NSRange, replacementText text: String) -> Bool {
            // A composition (Japanese, Chinese) rewrites its marked text many times; `textViewDidChange` cuts what it commits.
            if textView.markedTextRange != nil { return true }
            let fitting = ScenePickDraft.fitting(text, replacing: range, in: textView.text ?? "", limit: parent.limit)
            if fitting == text { return true }
            if !fitting.isEmpty, let start = textView.position(from: textView.beginningOfDocument, offset: range.location),
               let end = textView.position(from: start, offset: range.length),
               let target = textView.textRange(from: start, to: end) {
                textView.replace(target, withText: fitting)
                if textView.text != parent.text { textViewDidChange(textView) }
            }
            return false
        }

        func textViewDidChange(_ textView: UITextView) {
            if textView.markedTextRange == nil {
                let ceiling = max(parent.limit, committed)
                if ScenePickDraft.length(textView.text ?? "") > ceiling { textView.text = ScenePickDraft.capped(textView.text ?? "", to: ceiling) }
                committed = ScenePickDraft.length(textView.text ?? "")
            }
            parent.text = textView.text ?? ""
            textView.invalidateIntrinsicContentSize()
        }

        func textViewDidBeginEditing(_ textView: UITextView) { parent.focused = true }

        func textViewDidEndEditing(_ textView: UITextView) { parent.focused = false }
    }
}

/// Takes the keyboard once, when it first appears in a window, with the caret after its text.
private final class FocusingTextView: UITextView {
    var focusesOnAppear = false
    /// For a field that fills a sheet: when the keyboard shortens it, it scrolls the caret's line back into view.
    var keepsCaretInView = false
    private var laidOutHeight: CGFloat = 0

    override func layoutSubviews() {
        super.layoutSubviews()
        guard keepsCaretInView, bounds.height != laidOutHeight else { return }
        laidOutHeight = bounds.height
        if isFirstResponder { scrollRangeToVisible(selectedRange) }
    }

    /// UIKit puts a text view's activation point on the top edge of its first character. XCUITest taps there, and in the
    /// editor's Edit words sheet that tap missed the one-line word field, so the keyboard never came up. The middle of the
    /// field is where a finger lands.
    override var accessibilityActivationPoint: CGPoint {
        get { CGPoint(x: accessibilityFrame.midX, y: accessibilityFrame.midY) }
        set { super.accessibilityActivationPoint = newValue }
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        guard window != nil, focusesOnAppear else { return }
        focusesOnAppear = false
        DispatchQueue.main.async { [weak self] in
            guard let self, self.window != nil, self.becomeFirstResponder() else { return }
            self.selectedRange = NSRange(location: (self.text as NSString).length, length: 0)
        }
    }
}
