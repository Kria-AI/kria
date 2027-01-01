import SwiftUI

/// What the creator asked to see over one shot, and what became of it. Nothing is made before "Make clip" is tapped.
struct VisualAskRow: View {
    let offer: VisualOffer
    @ObservedObject var asks: VisualAskCoordinator
    /// Opens the shot in the editor, to say what should be different.
    let change: (_ ask: VisualAsk) -> Void
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var plays = false

    private var id: String { offer.askID }
    private var ask: VisualAsk? { asks.ask(id) }
    private var step: VisualAskCoordinator.Step? { asks.step(id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let ask {
                content(ask)
            } else if asks.problem(id) != nil {
                Button("Try again") { asks.read(id) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, onFill: true))
                    .accessibilityIdentifier("visual-ask-retry")
            } else {
                KriaActivity(size: 16)
            }
            if let problem = asks.problem(id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visual-ask-problem")
            }
            if asks.isUnchecked(id) {
                button(String(localized: "Check again"), "visual-ask-check", .reading) { asks.read(id) }
            }
        }
        .visualCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("visual-ask-card")
        .onAppear { asks.show(id) }
        .onChange(of: ask?.state) { before, now in
            guard now == .placed, before == .making || before == .ready else { return }
            KriaAnnouncements.post(ask?.isGraphic == true ? String(localized: "Animation added") : String(localized: "Clip added"), repeatsAfter: 0)
        }
    }

    @ViewBuilder private func content(_ ask: VisualAsk) -> some View {
        switch ask.state {
        case .offered where ask.canBeMade: offered(ask)
        // It plays over her clips, so the video shows it better than a card.
        case .placed where !ask.isGraphic: placed(ask)
        default: small(ask)
        }
    }

    // MARK: Before it is made

    @ViewBuilder private func offered(_ ask: VisualAsk) -> some View {
        VisualCompare(previews: asks.previews, id: ask.id, known: ask.previewURL, still: ask.stillURL, orders: ask.changesHerClip)
            .frame(height: 286)
            .visualPicture()
        words(ask, [ask.line, VisualText.place(ask), String(localized: "Goes into your video when ready. Your original stays.")])
        make(String(localized: "Make clip"))
    }

    private func make(_ title: String) -> some View {
        Button(title) { asks.make(id) }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, onFill: true, isLoading: step == .making))
            .disabled(step != nil)
            .accessibilityIdentifier("visual-ask-make")
    }

    // MARK: In the video

    @ViewBuilder private func placed(_ ask: VisualAsk) -> some View {
        VisualClip(link: ask.clipURL, poster: ask.posterURL, original: ask.stillURL, start: ask.trim, length: ask.length)
            .overlay(alignment: .topLeading) {
                VisualTag(text: ask.start.map { String(localized: "Added at \(SceneCardText.clock($0))") } ?? String(localized: "Added"),
                          symbol: "checkmark", color: KriaColor.success)
                    .accessibilityIdentifier("visual-ask-state")
                    .padding(10)
            }
            .frame(height: 380)
            .visualPicture()
        words(ask, [])
        let actions = Group {
            Button("Change clip") { change(ask) }
                .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true, onFill: true))
                .disabled(step != nil || ask.slotID == nil)
                .accessibilityIdentifier("visual-ask-change")
            button(String(localized: "Put original back"), "visual-ask-remove", .removing) { asks.remove(id) }
        }
        ViewThatFits(in: .horizontal) {
            if !typeSize.isAccessibilitySize { HStack(spacing: 8) { actions } }
            VStack(spacing: 8) { actions }
        }
    }

    // MARK: Being made, not in the video, or not made

    @ViewBuilder private func small(_ ask: VisualAsk) -> some View {
        let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 12)) : AnyLayout(HStackLayout(alignment: .center, spacing: 14))
        layout {
            thumbnail(ask)
            VStack(alignment: .leading, spacing: 4) {
                title(ask)
                if asks.isUnchecked(id) {
                    note(CutawayText.unchecked)
                } else if ask.isOnItsWay {
                    VisualWorkLine(text: ask.isGraphic ? String(localized: "Making your animation…") : String(localized: "Making your clip…")).accessibilityIdentifier("visual-ask-state")
                    Text("This can take several minutes. You can leave and come back.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        .fixedSize(horizontal: false, vertical: true)
                } else if let message = ask.message, !message.isEmpty {
                    // After a refusal the problem line already says it.
                    if message != asks.problem(id) { note(message) }
                } else if ask.isGraphic, ask.state == .placed {
                    note(ask.start.map { String(localized: "Added at \(SceneCardText.clock($0))") } ?? String(localized: "Added"))
                } else if ask.isGraphic, ask.state == .removed || ask.state == .ready {
                    note(String(localized: "This animation is not in your video now."))
                } else if ask.state == .removed {
                    note(String(localized: "Your original is back. This clip is still here."))
                } else if ask.state == .ready {
                    note(String(localized: "Your clip is ready"))
                } else if ask.state == .failed {
                    note(String(localized: "Couldn’t make this one"))
                }
            }
        }
        if !asks.isUnchecked(id) {
            if ask.state == .placed {
                button(String(localized: "Take it out"), "visual-ask-remove", .removing) { asks.remove(id) }
            } else if ask.state == .removed || (ask.state == .ready && !ask.isOnItsWay) {
                button(placeTitle(ask), "visual-ask-place", .placing) { asks.place(id) }
            } else if ask.canBeMade {
                make(String(localized: "Try again"))
            }
        }
    }

    private func placeTitle(_ ask: VisualAsk) -> String {
        if ask.isGraphic { return String(localized: "Add to video") }
        return ask.cameOutBadly ? String(localized: "Use anyway") : String(localized: "Use this clip")
    }

    /// A clip that waits for her can be watched here, before she decides.
    @ViewBuilder private func thumbnail(_ ask: VisualAsk) -> some View {
        if ask.clipURL != nil {
            Button { plays.toggle() } label: {
                VisualClip(link: ask.clipURL, poster: ask.posterURL, original: nil, start: ask.trim, length: ask.length, plays: plays)
                    .overlay {
                        if !plays { Image(systemName: "play.fill").font(.system(size: 18)).foregroundStyle(KriaColor.paper).shadow(radius: 3) }
                    }
                    .frame(width: plays ? 150 : 72, height: plays ? 225 : 108)
                    .visualPicture(radius: 12)
            }
            .buttonStyle(KriaControlPressStyle())
            .accessibilityLabel(plays ? String(localized: "Close clip") : String(localized: "Play clip"))
            .accessibilityIdentifier("visual-ask-play")
        } else {
            VisualPreviewStill(previews: asks.previews, id: ask.id, known: ask.previewURL, still: ask.stillURL, orders: false)
                // As in `VisualLookCard`: one picture, or the shot behind shows through the preview.
                .compositingGroup()
                .opacity(ask.isOnItsWay ? 0.6 : 1)
                .frame(width: 72, height: 108)
                .visualPicture(radius: 12)
        }
    }

    // MARK: Words and buttons

    private func title(_ ask: VisualAsk) -> some View {
        Text(ask.request).kriaType(.button).foregroundStyle(KriaColor.ink)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
            .accessibilityIdentifier("visual-ask-title")
    }

    private func words(_ ask: VisualAsk, _ lines: [String?]) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            title(ask)
            ForEach(lines.compactMap { $0 }.filter { !$0.isEmpty }, id: \.self) { line in
                Text(line).kriaType(.label).foregroundStyle(KriaColor.mutedInk).fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func note(_ text: String) -> some View {
        Text(text).kriaType(.body).foregroundStyle(KriaColor.mutedInk)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("visual-ask-state")
    }

    private func button(_ title: String, _ identifier: String, _ waits: VisualAskCoordinator.Step, _ tap: @escaping () -> Void) -> some View {
        Button(title, action: tap)
            .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true, onFill: true, isLoading: step == waits))
            .disabled(step != nil)
            .accessibilityIdentifier(identifier)
    }
}
