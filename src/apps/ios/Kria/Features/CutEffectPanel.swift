import AVFoundation
import KriaMediaEngine
import SwiftUI

enum CutEffectText {
    static func field(_ field: String, of place: CutEffectPlace) -> String {
        switch (field, place) {
        case ("detail", .loop): String(localized: "What the last shot moves into")
        case ("motif", _): String(localized: "What carries it back to the start")
        case ("detail", _): String(localized: "What the camera moves into")
        case ("opening", _): String(localized: "What fills the frame")
        default: String(localized: "What it reveals")
        }
    }

    static func state(_ take: CutEffect.Take, isPlaying: Bool) -> String? {
        switch take.state {
        case .making: String(localized: "Making")
        case .unknown: CutawayText.unchecked
        case .ready: isPlaying ? String(localized: "In the video") : String(localized: "New")
        case .alternative: String(localized: "Made for the cut as it was before")
        case .rejected: String(localized: "Didn’t pass the check")
        case .failed: String(localized: "Couldn’t make this one")
        case .unrecognized: nil
        }
    }

    /// The server's decimal in dollars. nil: it is not a number, and then nothing is offered for sale.
    static func price(_ quote: CutEffectQuote) -> String? {
        Double(quote.estimateUSD).flatMap { $0.isFinite && $0 >= 0 ? SceneCardText.price($0) : nil }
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
    @State private var idea = CutEffectIdea(parts: [:])
    @State private var trial: Trial?

    struct Trial: Identifiable {
        let effect: CutEffect
        let take: CutEffect.Take
        let name: String
        var id: String { take.id }
    }

    private var isLoop: Bool { place == .loop }
    private var effect: CutEffect? { effects.effect(at: place) }
    private var isBusy: Bool { effects.step != nil || session.isSaving }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if effects.isOffered(place) {
                Text(isLoop ? "Loop" : "Generated transition").kriaType(.heading).accessibilityAddTraits(.isHeader)
                if let problem = effects.problem(at: place) {
                    KriaInlineFailure(text: problem).accessibilityIdentifier("cut-effect-problem")
                }
                if let effect { placed(effect) } else { empty }
                ForEach(stranded) { effect in strandedRow(effect) }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await load() }
        .onChange(of: place) { idea = CutEffectIdea(parts: [:]) }
        .sheet(item: $trial) { trial in
            CutEffectPreviewSheet(session: session, effect: trial.effect, take: trial.take, name: trial.name, isLoop: isLoop)
        }
    }

    // MARK: Nothing here yet

    @ViewBuilder private var empty: some View {
        if isLoop, effects.loop?.openingCloses == true {
            words(String(localized: "The opening already picks up from the last shot, so this video loops by itself."))
                .accessibilityIdentifier("cut-effect-opening-closes")
        } else {
            let options = effects.options[place]
            words(options?.message ?? (isLoop
                ? String(localized: "A short generated clip can carry the last shot back to the first, so the video plays round and round.")
                : String(localized: "A short generated clip can carry this shot into the next one.")))
                .accessibilityIdentifier("cut-effect-advice")
            if let options {
                if let best = options.options.first {
                    Button(isLoop ? "Add a loop" : "Add a transition") { Task { await effects.add(place, best) } }
                        .buttonStyle(KriaButtonStyle(role: options.connects ? .primary : .secondary, fullWidth: true, isLoading: effects.step == .adding))
                        .disabled(isBusy)
                        .accessibilityIdentifier("cut-effect-add")
                    words(isLoop ? String(localized: "This costs nothing yet. The video keeps its end until you use a version.")
                                 : String(localized: "This costs nothing yet. The normal cut plays until you use a version."))
                }
            } else {
                Button(isLoop ? "See if the end meets the start" : "See if these shots connect") { Task { await effects.look(place) } }
                    .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true, isLoading: effects.step == .looking))
                    .disabled(isBusy)
                    .accessibilityIdentifier("cut-effect-look")
            }
        }
    }

    // MARK: An effect

    @ViewBuilder private func placed(_ effect: CutEffect) -> some View {
        if let message = effect.message { words(message).accessibilityIdentifier("cut-effect-state") }
        if isLoop, effect.code == "loop_moved" {
            Button("Move the loop here") { Task { await effects.add(.loop, .init(duration: effect.duration, balance: effect.balance)) } }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: effects.step == .adding))
                .disabled(isBusy)
                .accessibilityIdentifier("cut-effect-move-loop")
        }
        versions(effect)
        if effects.isUnchecked {
            words(String(localized: "Kria couldn’t check the new version. Checking again costs nothing."))
            Button("Check again") { Task { await effects.checkAgain(place) } }
                .buttonStyle(KriaButtonStyle(role: .secondary, isLoading: effects.step == .checking))
                .disabled(isBusy)
                .accessibilityIdentifier("cut-effect-check")
        }
        maker(effect)
        settings(effect)
        words(effect.note)
        Button(isLoop ? "Remove loop" : "Remove transition") { Task { await effects.remove(place) } }
            .buttonStyle(KriaButtonStyle(role: .tertiaryDestructive, isLoading: effects.step == .removing))
            .disabled(isBusy)
            .accessibilityIdentifier("cut-effect-remove")
    }

    @ViewBuilder private func versions(_ effect: CutEffect) -> some View {
        ForEach(Array(effect.takes.enumerated()), id: \.element.id) { index, take in
            let name = CutawayText.version(index)
            let isPlaying = take.id == effect.activeTakeID && take.canChoose
            VStack(alignment: .leading, spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(name).kriaType(.button).foregroundStyle(KriaColor.ink)
                    HStack(spacing: 6) {
                        if take.state == .making, !effects.isUnchecked { KriaActivity(size: 14) }
                        if let state = CutEffectText.state(take, isPlaying: isPlaying) { Text(state).kriaType(.label) }
                    }
                    if let message = take.message { Text(message).kriaType(.label) }
                }
                .foregroundStyle(KriaColor.mutedInk)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
                if take.canChoose {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 8) { actions(effect, take, name, isPlaying) }.fixedSize()
                        VStack(alignment: .leading, spacing: 8) { actions(effect, take, name, isPlaying) }
                    }
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(isPlaying ? KriaColor.selectionSoft : KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("cut-effect-version-\(index)")
        }
    }

    @ViewBuilder private func actions(_ effect: CutEffect, _ take: CutEffect.Take, _ name: String, _ isPlaying: Bool) -> some View {
        Button("Compare") { trial = Trial(effect: effect, take: take, name: name) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
            .disabled(isBusy)
            .accessibilityLabel("Compare \(name) with the original")
            .accessibilityIdentifier("cut-effect-compare")
        if !isPlaying {
            Button("Use") { Task { await effects.choose(place, take: take.id) } }
                .buttonStyle(KriaButtonStyle(role: .primary, size: .medium, isLoading: effects.step == .choosing(take.id)))
                .disabled(isBusy)
                .accessibilityLabel("Use \(name)")
                .accessibilityIdentifier("cut-effect-use")
        }
    }

    // MARK: Another version

    @ViewBuilder private func maker(_ effect: CutEffect) -> some View {
        if !effect.pending {
            VStack(alignment: .leading, spacing: 12) {
                Text(effect.takes.isEmpty ? "Your idea" : "Another version").kriaType(.button).accessibilityAddTraits(.isHeader)
                if let starters = effects.options[place]?.starters, !starters.isEmpty {
                    PlanChipFlow(spacing: 8) {
                        ForEach(starters) { starter in
                            NativeEditorChip(title: starter.idea.parts["detail"] ?? starter.id, isOn: idea == starter.idea,
                                             identifier: "cut-effect-starter-\(starter.id)") { idea = starter.idea }
                        }
                    }
                } else if effects.options[place] == nil {
                    Button("Show ideas") { Task { await effects.look(place) } }
                        .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: effects.step == .looking))
                        .disabled(isBusy)
                        .accessibilityIdentifier("cut-effect-ideas")
                }
                ForEach(place.fields, id: \.self) { field in
                    let title = CutEffectText.field(field, of: place)
                    VStack(alignment: .leading, spacing: 6) {
                        Text(title).kriaType(.label).accessibilityHidden(true)
                        TextField(title, text: Binding(get: { idea.parts[field] ?? "" },
                                                       set: { idea.parts[field] = String($0.prefix(CutEffectIdea.longest)) }), axis: .vertical)
                            .kriaType(.body)
                            .lineLimit(1...3)
                            .padding(.horizontal, 14).padding(.vertical, 12)
                            .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                            .accessibilityLabel(title)
                            .accessibilityIdentifier("cut-effect-idea-\(field)")
                    }
                }
                order
            }
            .disabled(effects.step == .making)
        }
    }

    @ViewBuilder private var order: some View {
        if let quote = effects.offer(for: place, idea), let price = CutEffectText.price(quote) {
            if let made = quote.reuseTakeID {
                words(String(localized: "You already have this version, so it costs nothing."))
                Button("Use it") { Task { await effects.choose(place, take: made) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: effects.step == .choosing(made)))
                    .disabled(isBusy)
                    .accessibilityIdentifier("cut-effect-reuse")
            } else {
                Button("Make it for about \(price)") { Task { await effects.make(place, idea) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: effects.step == .making))
                    .disabled(isBusy)
                    .accessibilityIdentifier("cut-effect-make")
                words(String(localized: "One version, \(quote.seconds) seconds long. If it doesn’t work, the video stays as it is and nothing else is ordered."))
            }
        } else {
            Button("See price") { Task { await effects.price(place, idea) } }
                .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true, isLoading: effects.step == .pricing))
                .disabled(isBusy || !idea.isComplete(place.fields))
                .accessibilityIdentifier("cut-effect-price")
        }
    }

    // MARK: Settings

    @ViewBuilder private func settings(_ effect: CutEffect) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            toggle(String(localized: "Show in video"), "cut-effect-on", isOn: !effect.bypassed) { ["bypassed": .bool(!$0)] }
            if isLoop, effects.loop?.hasMusic == true, let sound = effect.sound {
                toggle(String(localized: "Soften the music where it starts over"), "cut-effect-fade", isOn: sound == .fade) {
                    ["sound": .string(($0 ? CutEffect.Sound.fade : .asIs).rawValue)]
                }
                if sound == .fade { words(String(localized: "You’ll hear this after you save.")) }
            }
            CutEffectSlider(title: String(localized: "Length"), id: "cut-effect-length", value: effect.duration, range: 0.5...3, step: 0.5,
                            format: CutEffectText.seconds) { value in Task { await effects.change(place, ["duration_s": .number(value)]) } }
            if !isLoop {
                CutEffectSlider(title: String(localized: "Before the cut"), id: "cut-effect-balance", value: effect.balance, range: 0...1, step: 0.25,
                                format: { $0.formatted(.percent.precision(.fractionLength(0))) }) { value in
                    Task { await effects.change(place, ["balance": .number(value)]) }
                }
            }
            words(isLoop ? String(localized: "Another length needs a new version.") : String(localized: "Another length or place needs a new version."))
        }
        .disabled(isBusy)
    }

    private func toggle(_ title: String, _ id: String, isOn: Bool, patch: @escaping (Bool) -> [String: JSONValue]) -> some View {
        Toggle(title, isOn: Binding(get: { isOn }, set: { value in Task { await effects.change(place, patch(value)) } }))
            .kriaType(.body).frame(minHeight: 44).accessibilityIdentifier(id)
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

    private func words(_ text: String) -> some View {
        Text(text).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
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

/// Sends the value the finger leaves it on, not every one on the way.
private struct CutEffectSlider: View {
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
