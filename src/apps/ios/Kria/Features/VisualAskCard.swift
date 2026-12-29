import SwiftUI

/// What the creator asked to see over one clip, its price, and what became of it.
struct VisualAskRow: View {
    let offer: VisualOffer
    @ObservedObject var asks: VisualAskCoordinator
    let open: (_ card: String) -> Void

    private var id: String { offer.askID }
    private var ask: VisualAsk? { asks.ask(id) }
    private var step: VisualAskCoordinator.Step? { asks.step(id) }

    var body: some View {
        KriaQuestionCard(title: ask.map { CutawayText.quote($0.request) }, helper: time) {
            if let ask {
                content(ask)
            } else if asks.problem(id) != nil {
                Button("Try again") { asks.read(id) }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                    .accessibilityIdentifier("visual-ask-retry")
            } else {
                KriaActivity(size: 16)
            }
            if let problem = asks.problem(id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visual-ask-problem")
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("visual-ask-card")
        .onAppear { asks.show(id) }
        .onChange(of: ask?.state) { before, now in
            if now == .placed, before == .making || before == .ready { KriaAnnouncements.post(String(localized: "Clip added"), repeatsAfter: 0) }
        }
    }

    private var time: String? {
        guard let start = ask?.start, let length = ask?.length else { return nil }
        return CutawayText.time(start, start + length)
    }

    @ViewBuilder private func content(_ ask: VisualAsk) -> some View {
        switch ask.state {
        case .offered, .failed:
            // After a refusal the problem line already says it.
            if let message = ask.message, message != asks.problem(id) { note(message) }
            if ask.canBeMade, let price = ask.price {
                if ask.state == .offered { note(ask.changesHerClip ? String(localized: "Kria changes this clip. Your original stays underneath.")
                                                                   : String(localized: "Kria makes a new clip and plays it over this one.")) }
                Button("Make it for about \(price)") { asks.make(id) }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: step == .making))
                    .disabled(step != nil)
                    .accessibilityIdentifier("visual-ask-make")
            }
        case .making, .ready, .placed, .removed, .unrecognized:
            progress(ask)
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("visual-ask-note")
    }

    private func progress(_ ask: VisualAsk) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) { state(ask); Spacer(minLength: 0); HStack(spacing: 8) { actions(ask) }.fixedSize() }
            VStack(alignment: .leading, spacing: 8) {
                state(ask)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) { actions(ask) }.fixedSize()
                    VStack(alignment: .leading, spacing: 8) { actions(ask) }
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 68, alignment: .leading)
        .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    @ViewBuilder private func state(_ ask: VisualAsk) -> some View {
        Group {
            if asks.isUnchecked(id) {
                Text(CutawayText.unchecked).foregroundStyle(KriaColor.ink)
            } else if ask.isOnItsWay {
                HStack(spacing: 6) {
                    KriaActivity(size: 14)
                    Text("Making").foregroundStyle(KriaColor.mutedInk)
                }
            } else if ask.state == .placed {
                HStack(spacing: 4) {
                    Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).accessibilityHidden(true)
                    Text("Added")
                }
                .foregroundStyle(KriaColor.success)
            } else if let message = ask.message, !message.isEmpty {
                Text(message).foregroundStyle(KriaColor.ink)
            } else if ask.state == .removed {
                Text("Taken out").foregroundStyle(KriaColor.mutedInk)
            } else if ask.state == .ready {
                Text("Your clip is ready").foregroundStyle(KriaColor.ink)
            }
        }
        .kriaType(.label)
        .multilineTextAlignment(.leading)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("visual-ask-state")
    }

    @ViewBuilder private func actions(_ ask: VisualAsk) -> some View {
        if asks.isUnchecked(id) {
            action("Check again", "visual-ask-check", .reading) { asks.read(id) }
        } else if ask.state == .placed {
            Button("Open") { open(ask.cardID) }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                .accessibilityIdentifier("visual-ask-open")
            action("Take out", "visual-ask-remove", .removing) { asks.remove(id) }
        } else if ask.state == .removed || (ask.state == .ready && !ask.isOnItsWay) {
            action("Add to video", "visual-ask-place", .placing) { asks.place(id) }
        }
    }

    private func action(_ title: LocalizedStringKey, _ identifier: String, _ waits: VisualAskCoordinator.Step, _ tap: @escaping () -> Void) -> some View {
        Button(title, action: tap)
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: step == waits))
            .disabled(step != nil)
            .accessibilityIdentifier(identifier)
    }
}
