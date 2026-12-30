import SwiftUI

enum JokeText {
    /// The isolates keep a right-to-left object or action from reordering the other.
    static func idea(_ object: String, _ action: String) -> String { "\u{2068}\(object)\u{2069}: \u{2068}\(action)\u{2069}" }

    /// Why the video shows the speaker where the joke clip would play (`services/punchline.py`).
    static func speakerShows(_ reason: String) -> String {
        switch reason {
        case "idea_rejected": String(localized: "You said no to this joke, so the video shows you here.")
        case "words_changed": String(localized: "These words changed, so the video shows you here.")
        case "too_short": String(localized: "There’s no room for the joke here, so the video shows you.")
        case "place_taken": String(localized: "Another visual is here, so the video shows you.")
        default: String(localized: "The joke can’t play here, so the video shows you.")
        }
    }
}

extension Cutaway {
    /// The reason to say, when the speaker shows and no clip is on its way.
    var speakerReason: String? { cardID == nil && !pending ? joke?.reason.map(JokeText.speakerShows) : nil }
}

/// A joke idea and her answer to it (KRI-1826), in the chat's card and under the selected clip in the editor. Nothing here
/// pays: a yes only lets the clip be made.
struct JokeIdeaSection: View {
    let id: String
    @ObservedObject var clips: CutawayCoordinator
    var settle: () async -> Bool = { true }

    @State private var isChanging = false
    @State private var object = ""
    @State private var action = ""

    static let longest = 120
    private var step: CutawayCoordinator.Step? { clips.step(id) }
    private var status: JokeIdea.Status? { clips.joke(id)?.status }
    private var words: (object: String, action: String)? {
        if let idea = clips.joke(id) { return (idea.object, idea.action) }
        return clips.cutaway(id)?.joke.map { ($0.object, $0.action) }
    }
    private var canSave: Bool {
        [object, action].allSatisfy { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && $0.count <= Self.longest }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if isChanging {
                form
            } else if let words {
                Text(JokeText.idea(words.object, words.action)).kriaType(.body).foregroundStyle(KriaColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("joke-idea")
                answers
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .keepsChatDraft($isChanging, "\(id)/joke")
        .keepsChatDraft($object, "\(id)/joke-object")
        .keepsChatDraft($action, "\(id)/joke-action")
        .task(id: clips.isSettled) { if clips.isSettled { await clips.loadJoke(id) } }
    }

    @ViewBuilder private var answers: some View {
        if status == .proposed || status == .rejected {
            Button("Use this joke") { clips.answer(id, .approve, settle: settle) }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: step == .answering(.approve)))
                .disabled(step != nil)
                .accessibilityIdentifier("joke-approve")
        }
        if status != nil {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { smaller }.fixedSize()
                VStack(alignment: .leading, spacing: 8) { smaller }
            }
        }
        if status == .rejected {
            Text("You said no to this joke. Ask Kria for another idea.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("joke-rejected")
        }
    }

    @ViewBuilder private var smaller: some View {
        Button("Change joke") {
            (object, action) = (words?.object ?? "", words?.action ?? "")
            isChanging = true
        }
        .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
        .disabled(step != nil)
        .accessibilityIdentifier("joke-change")
        if status != .rejected {
            Button("Not this joke") { clips.answer(id, .reject, settle: settle) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: step == .answering(.reject)))
                .disabled(step != nil)
                .accessibilityIdentifier("joke-reject")
        }
    }

    @ViewBuilder private var form: some View {
        KriaField(label: String(localized: "What we see"), text: $object, maxCount: Self.longest)
            .accessibilityIdentifier("joke-object")
        KriaField(label: String(localized: "What it does"), text: $action, maxCount: Self.longest)
            .accessibilityIdentifier("joke-action")
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { formButtons }.fixedSize()
            VStack(alignment: .leading, spacing: 8) { formButtons }
        }
    }

    @ViewBuilder private var formButtons: some View {
        Button("Save joke") {
            isChanging = false
            clips.answer(id, .words(object: object.trimmingCharacters(in: .whitespacesAndNewlines),
                                    action: action.trimmingCharacters(in: .whitespacesAndNewlines)), settle: settle)
        }
        .buttonStyle(KriaButtonStyle(role: .primary, size: .medium))
        .disabled(!canSave || step != nil)
        .accessibilityIdentifier("joke-save")
        Button("Cancel") { isChanging = false }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
            .accessibilityIdentifier("joke-cancel")
    }
}

/// What only a joke clip has in the editor: its idea, where it ends and its cue sound. None of them makes a new clip.
struct JokeClipControls: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var clips: CutawayCoordinator
    let clip: Cutaway
    let joke: Cutaway.Joke

    @StateObject private var player = NativeSfxAuditionPlayer()
    @State private var isChoosing = false

    private var step: CutawayCoordinator.Step? { clips.step(clip.id) }
    private var isBusy: Bool { step != nil || session.isSaving }
    private var isEndingHere: Bool { if case .answering(.reaction) = step { true } else { false } }
    private var sound: NativeEditorSoundEffect? { session.soundEffectCatalog.first { $0.id == joke.cueSoundID } }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            JokeIdeaSection(id: clip.id, clips: clips, settle: settle)
            Button("End the joke at the playhead") { clips.answer(clip.id, .reaction(session.currentTime), settle: settle) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true, isLoading: isEndingHere))
                .disabled(isBusy)
                .accessibilityIdentifier("joke-end-here")
            cue
        }
        .task { await session.loadSoundEffectCatalog() }
        .onDisappear { player.stop() }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in player.stop() }
    }

    @ViewBuilder private var cue: some View {
        HStack(spacing: 8) {
            if let sound, !isChoosing { playButton(sound) }
            VStack(alignment: .leading, spacing: 2) {
                Text("Joke sound").kriaType(.button).foregroundStyle(KriaColor.ink)
                Text(joke.cueID == nil ? String(localized: "No sound") : sound?.name ?? String(localized: "Sound effect"))
                    .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("joke-cue-name")
            }
            Spacer(minLength: 0)
            if step == .settingCue { KriaActivity(size: 16) }
        }
        .frame(minHeight: 44)
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { cueButtons }.fixedSize()
            VStack(alignment: .leading, spacing: 8) { cueButtons }
        }
        if isChoosing { sounds }
    }

    @ViewBuilder private var cueButtons: some View {
        Button(isChoosing ? String(localized: "Close sounds") : String(localized: "Choose a sound")) {
            player.stop()
            isChoosing.toggle()
        }
        .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
        .disabled(isBusy)
        .accessibilityIdentifier("joke-cue-choose")
        if joke.cueID != nil {
            Button("Remove sound") { set(nil) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .disabled(isBusy)
                .accessibilityIdentifier("joke-cue-remove")
        }
    }

    @ViewBuilder private var sounds: some View {
        if session.soundEffectCatalogLoading && session.soundEffectCatalog.isEmpty {
            KriaContentSkeleton(layout: .rows, label: "Loading sounds…").frame(maxWidth: .infinity, minHeight: 44)
        } else if session.soundEffectCatalog.isEmpty {
            Text("Sounds couldn’t load").kriaType(.label).foregroundStyle(KriaColor.ink)
            Button("Try again") { Task { await session.loadSoundEffectCatalog() } }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityIdentifier("joke-cue-retry")
        } else {
            ForEach(NativeSfxBrowse.groupEffects(session.soundEffectCatalog, query: ""), id: \.key) { group in
                ForEach(group.effects) { effect in
                    HStack(spacing: 8) {
                        playButton(effect)
                        Text(effect.name).kriaType(.body).foregroundStyle(KriaColor.ink)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                        Button("Use") { set(effect.id) }
                            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                            .disabled(isBusy || effect.id == joke.cueSoundID)
                            .accessibilityLabel("Use \(effect.name)")
                            .accessibilityIdentifier("joke-cue-use-\(effect.id)")
                    }
                }
            }
        }
    }

    private func playButton(_ effect: NativeEditorSoundEffect) -> some View {
        NativeSfxPlayButton(player: player, id: effect.id, name: effect.name) {
            player.toggle(id: effect.id, url: effect.previewAudioURL)
        }
    }

    private func set(_ sound: String?) {
        player.stop()
        isChoosing = false
        clips.setCue(clip.id, sound: sound, settle: settle)
    }

    private func settle() async -> Bool { await JokeEdit.settle(session) }
}

enum JokeEdit {
    /// The server writes into the saved edit, so hers is saved first: a second of the video means the video she sees.
    @MainActor static func settle(_ session: NativeEditorSession) async -> Bool {
        guard session.hasUnsavedChanges else { return true }
        await session.save()
        return !session.hasUnsavedChanges
    }
}
