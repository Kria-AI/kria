import AVFoundation
import KriaMediaEngine
import SwiftUI

enum CutEffectText {
    static func state(_ take: CutEffect.Take, isPlaying: Bool) -> String? {
        switch take.state {
        case .making: String(localized: "Making")
        case .unknown: CutawayText.unchecked
        case .ready: isPlaying ? String(localized: "In the video") : nil
        case .alternative: String(localized: "Made for the cut as it was before")
        case .rejected: String(localized: "Didn’t pass the check")
        case .failed: String(localized: "Couldn’t make this one")
        case .unrecognized: nil
        }
    }

    static func seconds(_ value: Double) -> String { String(localized: "\(value, format: .number.precision(.fractionLength(1)))s") }
}

/// The generated transition on the cut after a clip (KRI-1830), or the loop after the last one (KRI-1831), under the
/// simple transitions. The failure list is docs/pipelines/cut-effects-iphone.md.
struct CutEffectPanel: View {
    @ObservedObject var session: NativeEditorSession
    let effects: CutEffectCoordinator
    let place: CutEffectPlace
    let stranded: [CutEffect]
    let load: () async -> Void

    private var isLoop: Bool { place == .loop }
    private var isBusy: Bool { effects.step != nil || session.isSaving }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if effects.isOffered(place) {
                Text(isLoop ? "Loop" : "Make a transition with AI").kriaType(.heading).accessibilityAddTraits(.isHeader)
                if let problem = effects.problem(at: place) {
                    KriaInlineFailure(text: problem).accessibilityIdentifier("cut-effect-problem")
                }
                if let effect = effects.effect(at: place) {
                    placed(effect)
                } else if isLoop, effects.loop?.openingCloses == true {
                    CutEffectNote(text: String(localized: "The opening already picks up from the last shot, so this video loops by itself."))
                        .accessibilityIdentifier("cut-effect-opening-closes")
                } else {
                    CutEffectVersions(session: session, effects: effects, effect: nil, place: place)
                    CutEffectIdeaList(session: session, effects: effects, place: place)
                }
                ForEach(stranded) { effect in strandedRow(effect) }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await load() }
    }

    // MARK: An effect

    @ViewBuilder private func placed(_ effect: CutEffect) -> some View {
        CutEffectVersions(session: session, effects: effects, effect: effect, place: place)
        if isLoop, effect.code == "loop_moved" {
            Button("Move the loop here") { Task { await effects.moveLoop() } }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: effects.step == .moving))
                .disabled(isBusy)
                .accessibilityIdentifier("cut-effect-move-loop")
        }
        CutEffectCheckAgain(effects: effects, place: place, isBusy: isBusy)
        if !effect.pending { CutEffectIdeaList(session: session, effects: effects, place: place) }
        if isLoop, effects.loop?.hasMusic == true, let sound = effect.sound {
            Toggle("Soften the music where it starts over", isOn: Binding(get: { sound == .fade }, set: { on in
                Task { await effects.change(place, ["sound": .string((on ? CutEffect.Sound.fade : .asIs).rawValue)]) }
            }))
            .kriaType(.body).frame(minHeight: 44).disabled(isBusy).accessibilityIdentifier("cut-effect-fade")
            if sound == .fade { words(String(localized: "You’ll hear this after you save.")) }
        }
        Button(isLoop ? "Remove loop" : "Remove transition") { Task { await effects.remove(place) } }
            .buttonStyle(KriaButtonStyle(role: .tertiaryDestructive, isLoading: effects.step == .removing))
            .disabled(isBusy)
            .accessibilityIdentifier("cut-effect-remove")
    }

    /// Its other clip is gone or somewhere else, so it cannot play. It waits, or she takes it out.
    private func strandedRow(_ effect: CutEffect) -> some View {
        let gone = CutEffectPlace.cut(left: effect.leftSlotID, right: effect.rightSlotID)
        return VStack(alignment: .leading, spacing: 8) {
            if let problem = effects.problem(at: gone) { KriaInlineFailure(text: problem) }
            words(effect.message ?? String(localized: "This clip has a transition to a shot that is no longer next to it."))
            Button("Remove transition") { Task { await effects.remove(gone) } }
                .buttonStyle(KriaButtonStyle(role: .tertiaryDestructive))
                .disabled(isBusy)
                .accessibilityIdentifier("cut-effect-remove-stranded")
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("cut-effect-stranded")
    }

    private func words(_ text: String) -> some View { CutEffectNote(text: text) }
}

struct CutEffectNote: View {
    let text: String

    var body: some View {
        Text(text).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// The checks stopped while a version was still being made.
struct CutEffectCheckAgain: View {
    let effects: CutEffectCoordinator
    let place: CutEffectPlace
    let isBusy: Bool

    var body: some View {
        if effects.isUnchecked {
            CutEffectNote(text: String(localized: "Kria couldn’t check the new version."))
            Button("Check again") { Task { await effects.checkAgain(place) } }
                .buttonStyle(KriaButtonStyle(role: .secondary, isLoading: effects.step == .checking))
                .disabled(isBusy)
                .accessibilityIdentifier("cut-effect-check")
        }
    }
}

// MARK: Ideas

/// Ideas for one cut, for the loop, or for the whole video when `place` is nil: pick one or describe your own, then one
/// button makes it (Figma screen 17). Kria looks at the shots by itself when this opens. Nothing has to be filled in.
struct CutEffectIdeaList: View {
    @ObservedObject var session: NativeEditorSession
    let effects: CutEffectCoordinator
    let place: CutEffectPlace?
    @State private var wish = ""
    @State private var chosen: String?
    @State private var asked = false

    private var isBusy: Bool { effects.step != nil || session.isSaving }
    private var found: CutEffectIdeas? { effects.ideas[place] }
    private var ideas: [CutEffectIdea] { found?.ideas.filter(\.canMake) ?? [] }
    private var idea: CutEffectIdea? { ideas.first { $0.id == chosen } ?? ideas.first }

    var body: some View {
        ScrollViewReader { scroller in list.showsNewIdeas(first: ideas.first?.id, asked: $asked, scroller) }
    }

    private func ask(_ request: @escaping () async -> Bool) {
        asked = true
        Task {
            if await request() { chosen = nil } else { asked = false }
        }
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let found {
                if ideas.isEmpty { CutEffectNote(text: found.message).accessibilityIdentifier("cut-effect-advice") }
                VStack(spacing: 8) { ForEach(Array(ideas.enumerated()), id: \.element.id) { index, one in row(one, index) } }
            } else if effects.problem(at: place) != nil {
                Button("Look at my shots again") { Task { _ = await effects.think(place) } }
                    .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true))
                    .disabled(isBusy)
                    .accessibilityIdentifier("cut-effect-look")
            }
            if effects.step == .thinking {
                VisualWorkLine(text: String(localized: "Kria is looking at your shots…")).accessibilityIdentifier("cut-effect-looking")
            }
            CreatorWishField(wish: $wish, id: "cut-effect-wish", isBusy: isBusy,
                             placeholder: place == .loop ? String(localized: "Or describe the loop") : String(localized: "Or describe the transition")) {
                ask {
                    guard await effects.think(place, wish: wish) else { return false }
                    wish = ""
                    return true
                }
            }
            if let idea {
                Button(idea.place == .loop ? "Make loop" : "Make transition") { Task { await effects.make(idea, from: place) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: effects.step == .making(idea.id)))
                    .disabled(isBusy || effects.effect(at: idea.place)?.pending == true)
                    .accessibilityHint(idea.title)
                    .accessibilityIdentifier("cut-effect-make")
                Button("More ideas") { ask { await effects.think(place, another: true) } }
                    .buttonStyle(.kriaTertiary)
                    .disabled(isBusy)
                    .accessibilityIdentifier("cut-effect-other-ideas")
                    .padding(.leading, -12)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // Not `.task(id:)`: asking changes the answer, and that would cancel the request.
        .onChange(of: effects.wantsIdeas(place), initial: true) { _, wants in
            if wants { Task { _ = await effects.think(place) } }
        }
    }

    private func row(_ one: CutEffectIdea, _ index: Int) -> some View {
        let isChosen = one.id == idea?.id
        return Button { chosen = one.id } label: {
            HStack(alignment: .top, spacing: 12) {
                // On the page for the whole video the two shots say which cut it is.
                if place == nil { CutSidesStill(sides: session.cutSides(at: one.place)).frame(width: 64, height: 76).visualPicture(radius: 10) }
                VStack(alignment: .leading, spacing: 3) {
                    Text(one.title).kriaType(.button).foregroundStyle(KriaColor.ink)
                    Text(one.line).kriaType(.body).foregroundStyle(KriaColor.ink)
                    if place == nil {
                        Text(one.place == .loop ? String(localized: "From the end back to the start")
                                                : String(localized: "At \(CutEffectText.seconds(one.cutS))"))
                            .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    }
                }
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay { if isChosen { RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(KriaColor.sky, lineWidth: 3) } }
            .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .disabled(isBusy)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(isChosen ? .isSelected : [])
        .accessibilityIdentifier("cut-effect-idea-\(index)")
    }
}

extension View {
    /// New ideas are above the button that asked for them. Without this the panel would stay on an old idea.
    func showsNewIdeas(first: String?, asked: Binding<Bool>, _ scroller: ScrollViewProxy) -> some View {
        onChange(of: first) { _, first in
            guard asked.wrappedValue, let first else { return }
            asked.wrappedValue = false
            scroller.scrollTo(first, anchor: .top)
        }
    }
}

/// One field for the creator's own prompt, and the button that sends it once there is something in it.
struct CreatorWishField: View {
    @Binding var wish: String
    let id: String
    let isBusy: Bool
    var placeholder = String(localized: "Or describe your own idea")
    let send: () -> Void
    @FocusState private var isTyping: Bool

    var body: some View {
        // The button is beside the text: below it, the keyboard would cover it.
        HStack(alignment: .bottom, spacing: 4) {
            TextField(placeholder, text: Binding(get: { wish }, set: { wish = CutEffectWish.typed($0) }), axis: .vertical)
                .kriaType(.body)
                .lineLimit(1...5)
                .padding(.leading, 14).padding(.vertical, 12)
                .focused($isTyping)
                .accessibilityIdentifier(id)
            if !CutEffectWish.isEmpty(wish) {
                Button {
                    isTyping = false
                    send()
                } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(KriaColor.ink)
                        .frame(width: 36, height: 36)
                        .background(KriaColor.butter, in: Circle())
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Use my idea")
                .accessibilityIdentifier("\(id)-send")
            }
        }
        .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .disabled(isBusy)
    }
}

/// The "Transition ideas" page in Visuals: the best places of the whole video, and what was made for them.
struct CutEffectLibrary: View {
    @ObservedObject var session: NativeEditorSession
    let effects: CutEffectCoordinator
    let load: () async -> Void

    private var made: [CutEffect] { effects.all.filter { !$0.takes.isEmpty } }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            ForEach(made) { effect in
                let place: CutEffectPlace = effect.sound == nil ? .cut(left: effect.leftSlotID, right: effect.rightSlotID) : .loop
                VStack(alignment: .leading, spacing: 10) {
                    Text(place == .loop ? "Loop" : "Transition").kriaType(.button).accessibilityAddTraits(.isHeader)
                    if let problem = effects.problem(at: place) { KriaInlineFailure(text: problem) }
                    CutEffectVersions(session: session, effects: effects, effect: effect, place: place)
                    if effect.pending { CutEffectCheckAgain(effects: effects, place: place, isBusy: effects.step != nil) }
                }
            }
            if let problem = effects.problem(at: nil) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("cut-effect-problem")
            }
            CutEffectIdeaList(session: session, effects: effects, place: nil)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await load() }
    }
}

// MARK: Versions

/// The normal cut and every version made for it, as pictures (Figma screen 17). The one with the blue edge is in the
/// video; a tap on another one puts that in. What the server says about them is under the pictures.
struct CutEffectVersions: View {
    @ObservedObject var session: NativeEditorSession
    let effects: CutEffectCoordinator
    /// nil: nothing was made for this place yet.
    let effect: CutEffect?
    let place: CutEffectPlace
    @State private var trial: Trial?

    struct Trial: Identifiable {
        let take: CutEffect.Take
        let name: String
        var id: String { take.id }
    }

    private var isBusy: Bool { effects.step != nil || session.isSaving }
    private var takes: [CutEffect.Take] { effect?.takes ?? [] }
    private var normal: String { place == .loop ? String(localized: "Original end") : String(localized: "Normal cut") }
    /// What Compare plays: the version in the video, or else the newest one that could be.
    private var compared: Trial? {
        guard let take = effect?.playing ?? takes.last(where: \.canChoose), let index = takes.firstIndex(of: take) else { return nil }
        return Trial(take: take, name: CutawayText.version(index))
    }
    /// Versions whose picture her Visuals do not list yet.
    private var missing: [String] {
        let known = Set(session.visualLibrary.map(\.id))
        return takes.compactMap(\.assetID).filter { !known.contains($0) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: 10) {
                    Button { Task { await effects.show(nil, at: place) } } label: {
                        PictureTile(title: normal, width: 111, height: 130, radius: 14, isSelected: effect?.playing == nil) {
                            CutSidesStill(sides: session.cutSides(at: place))
                        }
                    }
                    .buttonStyle(KriaControlPressStyle())
                    .disabled(isBusy)
                    .accessibilityAddTraits(effect?.playing == nil ? .isSelected : [])
                    .accessibilityIdentifier("cut-effect-normal")
                    ForEach(Array(takes.enumerated()), id: \.element.id) { index, take in tile(take, index) }
                }
                .padding(3)
            }
            .scrollClipDisabled()
            ForEach(Array(takes.enumerated()), id: \.element.id) { index, take in
                if let message = take.message { CutEffectNote(text: "\(CutawayText.version(index)): \(message)") }
            }
            if let message = effect?.message { CutEffectNote(text: message).accessibilityIdentifier("cut-effect-state") }
            if let compared {
                Button("Compare") { trial = compared }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                    .disabled(isBusy)
                    .accessibilityLabel("Compare \(compared.name) with the original")
                    .accessibilityIdentifier("cut-effect-compare")
            }
        }
        .task(id: missing) { if !missing.isEmpty { await session.refreshVisualLibrary() } }
        .sheet(item: $trial) { trial in
            if let effect { CutEffectPreviewSheet(session: session, effect: effect, take: trial.take, name: trial.name, isLoop: place == .loop) }
        }
    }

    private func tile(_ take: CutEffect.Take, _ index: Int) -> some View {
        let isPlaying = take.id == effect?.playing?.id
        let isOnItsWay = (take.state == .making && !effects.isUnchecked) || effects.step == .choosing(take.id)
        return Button { Task { await effects.show(take.id, at: place) } } label: {
            PictureTile(title: CutawayText.version(index), note: CutEffectText.state(take, isPlaying: isPlaying), width: 111, height: 130, radius: 14,
                        isSelected: isPlaying, isBusy: isOnItsWay) {
                if let point = picture(take) { FrameStill(point: point) } else if isOnItsWay { KriaColor.fill } else {
                    KriaColor.fill.overlay { Image(systemName: "film").font(.system(size: 20)).foregroundStyle(KriaColor.mutedInk).accessibilityHidden(true) }
                }
            }
        }
        .buttonStyle(KriaControlPressStyle())
        .disabled(isBusy || !take.canChoose)
        .accessibilityAddTraits(isPlaying ? .isSelected : [])
        .accessibilityIdentifier("cut-effect-version-\(index)")
    }

    /// The middle of the version: it starts and ends on her own shots.
    private func picture(_ take: CutEffect.Take) -> FramePoint? {
        guard let asset = session.visualLibrary.first(where: { $0.id == take.assetID }), let url = asset.originalMediaURL else { return nil }
        return FramePoint(url: url, time: (asset.durationS ?? effect?.duration ?? 2) / 2)
    }
}

/// Keeps the live preview and the server's answers together while the editor is open.
struct CutEffectWatch: ViewModifier {
    private struct Edit: Equatable { let placed: [PlacedCutEffect]; let generation: String? }

    @ObservedObject var session: NativeEditorSession
    let effects: CutEffectCoordinator
    let load: () async -> Void

    func body(content: Content) -> some View {
        content
            // Again after each Save: which versions fit depends on the clips the server has.
            .task(id: Edit(placed: session.document.placedCutEffects, generation: session.document.revision.baseGeneration)) {
                guard !session.document.placedCutEffects.isEmpty || effects.isConfigured else { return }
                if effects.step == nil, session.hasUnstoredCutEffects { _ = await session.storeMomentLanes() }
                guard !Task.isCancelled else { return }
                await load()
            }
            .task(id: effects.isMaking && !effects.isUnchecked) { await effects.poll() }
            .onChange(of: effects.answers) { session.showCutEffects(effects.all) }
            .onDisappear { effects.clear() }
    }
}

// MARK: Compare

/// The seconds around the cut with a version and without it. A loop plays the end into the start, over and over.
struct CutEffectPreviewSheet: View {
    let session: NativeEditorSession
    let effect: CutEffect
    let take: CutEffect.Take
    let name: String
    let isLoop: Bool
    @Environment(\.dismiss) private var dismiss
    @State private var showsVersion = true
    @State private var playback = CutEffectPlayback()
    @State private var failed = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 16) {
                Picker("Compare", selection: $showsVersion) {
                    Text(name).tag(true)
                    Text(isLoop ? "Original end" : "Normal cut").tag(false)
                }
                .pickerStyle(.segmented)
                .accessibilityIdentifier("cut-effect-compare-picker")
                ZStack {
                    Color.black
                    if let player = playback.player {
                        SlidePostVideoSurface(player: player, gravity: .resizeAspect)
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel(showsVersion ? name : isLoop ? String(localized: "Original end") : String(localized: "Normal cut"))
                            .accessibilityValue(playback.trace)
                            .accessibilityIdentifier("cut-effect-compare-video")
                    }
                }
                .aspectRatio(9.0 / 16.0, contentMode: .fit)
                .clipShape(RoundedRectangle(cornerRadius: 20))
                .kriaPreviewLoading(playback.player == nil && !failed, radius: 20)
                if failed {
                    KriaInlineFailure(text: String(localized: "This couldn’t be played. Your edit is unchanged."))
                        .accessibilityIdentifier("cut-effect-compare-failed")
                }
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(KriaColor.paper)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
        .task(id: showsVersion) {
            playback.stop()
            failed = false
            do {
                let preview = try await session.buildCutEffectPreview(effect: effect.id, take: showsVersion ? take.id : nil)
                try Task.checkCancellation()
                await playback.play(preview)
            } catch {
                if !Task.isCancelled { failed = true }
            }
        }
        .onDisappear { playback.stop() }
    }
}

/// Plays the passes back to back and starts over. The next pass waits in the queue, so a loop's join has no gap.
@MainActor @Observable final class CutEffectPlayback {
    private(set) var player: AVQueuePlayer?
    @ObservationIgnored private var preview: CutEffectPreview?
    @ObservationIgnored private var observer: NSObjectProtocol?
    private var ended = 0

    /// For the tests: how many passes have played.
    var trace: String {
        #if DEBUG
        return String(ended)
        #else
        return ""
        #endif
    }

    func play(_ next: CutEffectPreview) async {
        stop()
        preview = next
        for pass in next.passes {
            pass.composition.preview.playerItem.forwardPlaybackEndTime = Self.time(pass.to)
            await Self.rewind(pass)
        }
        guard !Task.isCancelled, preview?.passes.first?.composition === next.passes.first?.composition else { return }
        let queue = AVQueuePlayer(items: next.passes.map { $0.composition.preview.playerItem })
        queue.actionAtItemEnd = next.passes.count > 1 ? .advance : .pause
        observer = NotificationCenter.default.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: nil, queue: .main) { [weak self] note in
            let item = (note.object as? AVPlayerItem).map(ObjectIdentifier.init)
            Task { @MainActor in await self?.passEnded(item) }
        }
        player = queue
        queue.play()
    }

    private func passEnded(_ item: ObjectIdentifier?) async {
        guard let preview, let player, let index = preview.passes.firstIndex(where: { ObjectIdentifier($0.composition.preview.playerItem) == item }) else { return }
        ended += 1
        let pass = preview.passes[index], played = pass.composition.preview.playerItem
        if preview.passes.count > 1 { player.remove(played) }
        await Self.rewind(pass)
        guard self.player === player else { return }
        if preview.passes.count == 1 {
            player.play()
        } else if player.canInsert(played, after: nil) {
            player.insert(played, after: nil)
            player.play()
        }
    }

    func stop() {
        player?.pause()
        player?.removeAllItems()
        if let observer { NotificationCenter.default.removeObserver(observer) }
        (player, preview, observer, ended) = (nil, nil, nil, 0)
    }

    private static func rewind(_ pass: CutEffectPreview.Pass) async {
        await pass.composition.preview.playerItem.seek(to: time(pass.from), toleranceBefore: .zero, toleranceAfter: .zero)
    }

    private static func time(_ seconds: Double) -> CMTime { CMTime(seconds: seconds, preferredTimescale: 60_000) }
}
