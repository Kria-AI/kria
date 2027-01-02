import SwiftUI

/// One look for the whole video: a few shots with the change drawn on them above the shots as they are (Figma screen 5).
/// Nothing is made before the button is tapped.
struct VisualLookRow: View {
    let offer: VisualLookOffer
    @ObservedObject var looks: VisualLookCoordinator
    let previews: VisualPreviews

    private static let columns = 3

    private var id: String { offer.lookID }
    private var look: VisualLook? { looks.look(id) }
    private var step: VisualLookCoordinator.Step? { looks.step(id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let look {
                content(look)
            } else if looks.problem(id) != nil {
                button(String(localized: "Try again"), "visual-look-retry", .reading) { looks.read(id) }
            } else {
                KriaActivity(size: 16)
            }
            if let problem = looks.problem(id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visual-look-problem")
            }
            if looks.isUnchecked(id) {
                button(String(localized: "Check again"), "visual-look-check", .reading) { looks.read(id) }
            }
        }
        .visualCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("visual-look-card")
        .onAppear { looks.show(id) }
        .onChange(of: look?.state) { before, now in
            if now == .placed, before == .making { KriaAnnouncements.post(String(localized: "Clips added"), repeatsAfter: 0) }
        }
    }

    @ViewBuilder private func content(_ look: VisualLook) -> some View {
        let shown = Array(look.asks.prefix(Self.columns))
        if !shown.isEmpty {
            HStack(alignment: .top, spacing: 8) {
                ForEach(shown) { ask in column(ask, isFirst: ask.id == shown.first?.id, state: look.state) }
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(pictures(look.state))
            .accessibilityIdentifier("visual-look-pictures")
        }
        VStack(alignment: .leading, spacing: 2) {
            Text(look.title).kriaType(.button).foregroundStyle(KriaColor.ink)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier("visual-look-title")
            if look.state == .making, !looks.isUnchecked(id) {
                VisualWorkLine(text: String(localized: "Making your clips…"))
            }
            Text(line(look)).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                .accessibilityIdentifier("visual-look-state")
        }
        .fixedSize(horizontal: false, vertical: true)
        .frame(maxWidth: .infinity, alignment: .leading)
        if !looks.isUnchecked(id) { actions(look) }
    }

    // MARK: Pictures

    private func column(_ ask: VisualAsk, isFirst: Bool, state: VisualAsk.State) -> some View {
        let isIn = ask.state == .placed
        return VStack(spacing: 6) {
            Group {
                if isIn || ask.state == .removed {
                    VisualStill(link: ask.posterURL ?? ask.previewURL ?? ask.stillURL)
                } else {
                    VisualPreviewStill(previews: previews, id: ask.id, known: ask.previewURL, still: ask.stillURL, isLabelled: isFirst)
                        // As one picture: each layer on its own would let the shot behind show through the preview.
                        .compositingGroup()
                        .opacity(ask.isOnItsWay ? 0.6 : 1)
                }
            }
            .overlay(alignment: .topTrailing) {
                if isIn {
                    Image(systemName: "checkmark.circle.fill").font(.system(size: 20)).symbolRenderingMode(.palette)
                        .foregroundStyle(KriaColor.success, KriaColor.paper).padding(6)
                }
            }
            .frame(height: 214)
            .visualPicture(radius: 12)
            VisualStill(link: ask.stillURL)
                .overlay(alignment: .bottomLeading) {
                    if isFirst { VisualTag(text: String(localized: "Original")).fixedSize().padding(6) }
                }
                .frame(height: 72)
                .visualPicture(radius: 10)
        }
        .frame(maxWidth: .infinity)
        // Labels on small pictures: the words are in the text below as well.
        .dynamicTypeSize(...DynamicTypeSize.large)
    }

    private func pictures(_ state: VisualAsk.State) -> String {
        state == .placed || state == .removed ? String(localized: "Your new clips above the originals") : String(localized: "Previews above the originals")
    }

    // MARK: Words

    private func line(_ look: VisualLook) -> String {
        if looks.isUnchecked(id) { return CutawayText.unchecked }
        switch look.state {
        case .making:
            let wait = String(localized: "This can take several minutes. You can leave and come back.")
            return look.placed > 0 ? String(localized: "\(look.placed) of \(look.shots) shots done.") + " " + wait : wait
        case .placed:
            return look.placed == look.of ? String(localized: "All shots have this look. Your cuts, titles and music are the same.")
                : String(localized: "\(look.placed) of \(look.of) shots have this look. Your cuts, titles and music are the same.")
        case .removed:
            return String(localized: "Your originals are back. These clips are still here.")
        case .offered where look.canBeMade:
            return look.shots == look.of ? String(localized: "All \(look.of) shots. Your cuts, titles and music stay the same.")
                : String(localized: "\(look.shots) of \(look.of) shots. Your cuts, titles and music stay the same.")
        default:
            // After a refusal the problem line already says it.
            return look.message.flatMap { $0 == looks.problem(id) ? nil : $0 } ?? String(localized: "Couldn’t make these clips")
        }
    }

    // MARK: Buttons

    @ViewBuilder private func actions(_ look: VisualLook) -> some View {
        switch look.state {
        case .making, .unrecognized: EmptyView()
        case .placed, .ready:
            if look.canBeMade { make(String(localized: "Make the missing clips")) }
            button(String(localized: "Put originals back"), "visual-look-remove", .removing) { looks.remove(id) }
        case .removed:
            button(String(localized: "Use these clips"), "visual-look-place", .placing) { looks.place(id) }
        case .offered:
            if look.canBeMade { make(look.shots == 1 ? String(localized: "Make clip") : String(localized: "Make all \(look.shots) clips")) }
        case .failed:
            if look.canBeMade { make(String(localized: "Try again")) }
        }
    }

    private func make(_ title: String) -> some View {
        Button(title) { looks.make(id) }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, onFill: true, isLoading: step == .making))
            .disabled(step != nil)
            .accessibilityIdentifier("visual-look-make")
    }

    private func button(_ title: String, _ identifier: String, _ waits: VisualLookCoordinator.Step, _ tap: @escaping () -> Void) -> some View {
        Button(title, action: tap)
            .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true, onFill: true, isLoading: step == waits))
            .disabled(step != nil)
            .accessibilityIdentifier(identifier)
    }
}
