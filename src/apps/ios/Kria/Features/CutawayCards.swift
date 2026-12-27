import SwiftUI

enum CutawayText {
    /// The isolates keep a right-to-left quote from reordering the marks around it.
    static func quote(_ words: String) -> String { "“\u{2068}\(words)\u{2069}”" }

    static func time(_ start: Double, _ end: Double) -> String {
        String(localized: "\(SceneCardText.clock(start)) to \(SceneCardText.clock(end))")
    }

    static func version(_ index: Int) -> String { String(localized: "Version \(index + 1)") }

    static var unchecked: String { String(localized: "Couldn’t check this version") }

    /// The server's own sentence when it has one; a version that is ready and not shown needs none.
    static func state(_ take: Cutaway.Take) -> String? {
        if let message = take.message, !message.isEmpty { return message }
        switch take.state {
        case .making: return String(localized: "Making")
        case .failed, .unknown: return String(localized: "Couldn’t make this one")
        case .ready, .unrecognized: return nil
        }
    }
}

extension Cutaway {
    /// Nothing is shown yet and something is on its way: a version being made, or one that waits for a chat turn.
    var isFirstOnItsWay: Bool { activeTakeID == nil && pending }
}

/// The offer to make a clip over words she says, and what became of it: in the chat, and on the "Joke clips" page.
struct CutawayRow: View {
    let offer: CutawayOffer
    @ObservedObject var clips: CutawayCoordinator
    /// In the editor, saves her edit before the server writes into the saved one.
    var settle: () async -> Bool = { true }
    let open: (_ card: String) -> Void

    private var id: String { offer.cutawayID }
    private var clip: Cutaway? { clips.cutaway(id) }
    private var step: CutawayCoordinator.Step? { clips.step(id) }
    /// A joke clip has a price only once she approved its idea (KRI-1826).
    private var canMake: Bool { offer.ideaID == nil || clips.joke(id)?.status == .approved }
    private var isUnread: Bool { offer.ideaID != nil && clips.joke(id) == nil }

    var body: some View {
        KriaQuestionCard(title: CutawayText.quote(offer.quote), helper: time) {
            if offer.ideaID != nil { JokeIdeaSection(id: id, clips: clips, settle: settle) }
            if let clip {
                progress(clip)
                if let reason = clip.speakerReason {
                    Text(reason).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("joke-speaker-shows")
                }
            } else if isUnread {
                if step != nil {
                    KriaActivity(size: 16)
                } else if clips.problem(id) != nil {
                    Button("Try again") { clips.make(id) }
                        .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                        .accessibilityIdentifier("joke-retry")
                }
            } else if canMake {
                Button("Make clip") { clips.make(id) }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: step != nil))
                    .disabled(step != nil)
                    .accessibilityIdentifier("cutaway-make")
            }
            if let problem = clips.problem(id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("cutaway-problem")
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("cutaway-card")
        .onChange(of: clips.isSettled, initial: true) { _, settled in if settled { clips.offer(offer) } }
        .onChange(of: clip.map { $0.activeTakeID != nil }) { before, now in
            if Self.announcesAdded(from: before, to: now) { KriaAnnouncements.post(String(localized: "Clip added"), repeatsAfter: 0) }
        }
    }

    /// KRI-1889: whether the clip shows a version (nil: the list has not named it yet). "Clip added" is said only when a
    /// clip that showed none now shows one: never at another version, and never when a read of the list first names a
    /// clip that was already there.
    static func announcesAdded(from before: Bool?, to now: Bool?) -> Bool { before == false && now == true }

    private var time: String? {
        if let start = clip?.start, let end = clip?.end { return CutawayText.time(start, end) }
        return clips.quote(id).map { CutawayText.time($0.start, $0.start + $0.length) }
    }

    private func progress(_ clip: Cutaway) -> some View {
        ViewThatFits(in: .horizontal) {
            // At its own width, or the row counts as fitting with its words broken.
            HStack(spacing: 12) { state(clip); Spacer(minLength: 0); HStack(spacing: 8) { actions(clip) }.fixedSize() }
            VStack(alignment: .leading, spacing: 8) {
                state(clip)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { actions(clip) }.fixedSize()
                    VStack(alignment: .leading, spacing: 8) { actions(clip) }
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading)
        .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    @ViewBuilder private func state(_ clip: Cutaway) -> some View {
        Group {
            if clips.isUnchecked(clip.id) {
                Text(CutawayText.unchecked).foregroundStyle(KriaColor.ink)
            } else if clip.isMaking || clip.isFirstOnItsWay {
                HStack(spacing: 6) {
                    KriaActivity(size: 14)
                    Text(clip.activeTakeID == nil ? String(localized: "Making") : String(localized: "Making a new version"))
                        .foregroundStyle(KriaColor.mutedInk)
                }
            } else if clip.needsReview {
                Text("Check this clip").foregroundStyle(KriaColor.ink)
            } else if let newest = clip.takes.last, newest.id != clip.activeTakeID, let message = CutawayText.state(newest) {
                Text(message).foregroundStyle(KriaColor.ink)
            } else if clip.activeTakeID != nil {
                HStack(spacing: 4) {
                    Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).accessibilityHidden(true)
                    Text("Added")
                }
                .foregroundStyle(KriaColor.success)
            } else {
                Text("Taken out").foregroundStyle(KriaColor.mutedInk)
            }
        }
        .kriaType(.label)
        .multilineTextAlignment(.leading)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("cutaway-state")
    }

    @ViewBuilder private func actions(_ clip: Cutaway) -> some View {
        if clips.isUnchecked(clip.id) { CutawayCheckAgainButton(id: clip.id, clips: clips) }
        if let card = clip.cardID {
            Button("Open") { open(card) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityIdentifier("cutaway-open")
            if clip.undoChangeID != nil {
                Button("Undo") { clips.undo(id, settle: settle) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: step == .undoing))
                    .disabled(step != nil)
                    .accessibilityIdentifier("cutaway-undo")
            }
        } else if !clip.pending {
            if let ready = clip.takes.last(where: \.canChoose) {
                Button("Use this version") { clips.choose(id, take: ready.id, settle: settle) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: step == .choosing(ready.id)))
                    .disabled(step != nil)
                    .accessibilityIdentifier("cutaway-use")
            } else {
                CutawayAnotherButton(id: id, clips: clips)
            }
        }
    }
}

/// The checks stopped with a version still on its way. Asking again buys nothing.
private struct CutawayCheckAgainButton: View {
    let id: String
    @ObservedObject var clips: CutawayCoordinator
    var fullWidth = false

    var body: some View {
        Button("Check again") { clips.checkAgain(id) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: fullWidth, isLoading: clips.step(id) == .checking))
            .disabled(clips.step(id) != nil)
            .accessibilityIdentifier("cutaway-check-again")
    }
}

private struct CutawayAnotherButton: View {
    let id: String
    @ObservedObject var clips: CutawayCoordinator
    var fullWidth = false

    var body: some View {
        Button("Try another version") { clips.another(id) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: fullWidth, isLoading: clips.step(id) == .making))
            .disabled(clips.step(id) != nil || clips.cutaway(id)?.canMakeAnother != true)
            .accessibilityIdentifier("cutaway-another")
    }
}

/// The versions of the clip selected in the editor.
struct CutawayVersions: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var clips: CutawayCoordinator
    let clip: Cutaway
    /// The version this phone shows. It differs from the server's after the editor's own Undo, until the edit is saved.
    let shownAssetID: String?

    private var step: CutawayCoordinator.Step? { clips.step(clip.id) }
    private var shownTakeID: String? { clip.takes.first { $0.assetID != nil && $0.assetID == shownAssetID }?.id ?? clip.activeTakeID }
    private var isBehind: Bool { shownTakeID != clip.activeTakeID }
    private var missingAssets: [String] {
        let known = Set(session.visualLibrary.map(\.id))
        return clip.takes.compactMap(\.assetID).filter { !known.contains($0) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(CutawayText.quote(clip.quote)).kriaType(.button).foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
            if clip.needsReview {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 12) { check; Spacer(minLength: 0); keep }
                    VStack(alignment: .leading, spacing: 8) { check; keep }
                }
            }
            VStack(spacing: 8) {
                ForEach(Array(clip.takes.enumerated()), id: \.element.id) { index, take in row(index, take) }
            }
            if let joke = clip.joke { JokeClipControls(session: session, clips: clips, clip: clip, joke: joke) }
            if let problem = clips.problem(clip.id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("cutaway-problem")
            }
            if clips.isUnchecked(clip.id) { CutawayCheckAgainButton(id: clip.id, clips: clips, fullWidth: true) }
            CutawayAnotherButton(id: clip.id, clips: clips, fullWidth: true)
            if clip.undoChangeID != nil, !isBehind {
                Button("Undo") { clips.undo(clip.id, settle: settle) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true, isLoading: step == .undoing))
                    .disabled(step != nil || session.isSaving)
                    .accessibilityIdentifier("cutaway-undo")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("cutaway-versions")
        .task(id: missingAssets) { if !missingAssets.isEmpty { await session.refreshVisualLibrary() } }
        .onChange(of: session.isSaving) { _, saving in if !saving { Task { await clips.load() } } }
    }

    private var check: some View {
        Text("Check this clip").kriaType(.label).foregroundStyle(KriaColor.ink)
            .accessibilityIdentifier("cutaway-check")
    }

    /// Choosing the version that shows is how the server hears that she looked.
    private var keep: some View {
        Button("Keep it") { if let take = shownTakeID { choose(take) } }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
            .disabled(step != nil || session.isSaving || shownTakeID == nil)
            .accessibilityIdentifier("cutaway-keep")
    }

    private func row(_ index: Int, _ take: Cutaway.Take) -> some View {
        let shown = take.id == shownTakeID
        return Group {
            if take.canChoose {
                Button { if !shown { choose(take.id) } } label: { label(index, take, shown: shown) }
                    .buttonStyle(.plain)
                    .disabled(step != nil || session.isSaving)
                    .accessibilityAddTraits(shown ? .isSelected : [])
            } else {
                label(index, take, shown: shown).accessibilityElement(children: .ignore)
            }
        }
        .accessibilityLabel(CutawayText.version(index))
        .accessibilityValue(state(take) ?? "")
        .accessibilityIdentifier("cutaway-version-\(index)")
    }

    private func label(_ index: Int, _ take: Cutaway.Take, shown: Bool) -> some View {
        HStack(spacing: 12) {
            Group {
                if let asset = session.visualLibrary.first(where: { $0.id == take.assetID }) { NativeVisualThumbnail(asset: asset) }
                else { KriaColor.softZinc }
            }
            .frame(width: 36, height: 64)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            VStack(alignment: .leading, spacing: 3) {
                Text(CutawayText.version(index)).kriaType(.button).foregroundStyle(KriaColor.ink)
                if let state = state(take) {
                    Text(state).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
            }
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if take.state == .making && !clips.isUnchecked(clip.id) || step == .choosing(take.id) {
                KriaActivity(size: 16).accessibilityHidden(true)
            } else if shown {
                Image(systemName: "checkmark").font(.footnote.weight(.bold)).foregroundStyle(KriaColor.ink).accessibilityHidden(true)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .contentShape(Rectangle())
    }

    private func state(_ take: Cutaway.Take) -> String? {
        take.state == .making && clips.isUnchecked(clip.id) ? CutawayText.unchecked : CutawayText.state(take)
    }

    private func choose(_ take: String) { clips.choose(clip.id, take: take, settle: settle) }

    /// The server moves from the version it has. One she took back with the editor's Undo is saved first.
    private func settle() async -> Bool {
        guard isBehind else { return true }
        await session.save()
        return !session.hasUnsavedChanges
    }
}
