import SwiftUI

/// Under the finished video in the chat: Kria's best idea with its reason, and the others a tap away. Nothing shows when
/// nothing is good enough, or when Kria could not look.
struct VisualIdeasCard: View {
    @ObservedObject var suggestions: VisualIdeasCoordinator
    @ObservedObject var asks: VisualAskCoordinator
    /// The idea became an ask; the chat reads its card.
    let picked: () -> Void
    @State private var showsMore = false

    private var ideas: [VisualIdea] { suggestions.ideas(.video) }
    /// Once she has asked for something, the ideas step back to one row.
    private var first: VisualIdea? { asks.hasAsks ? nil : ideas.first }
    private var others: [VisualIdea] { first == nil ? ideas : Array(ideas.dropFirst()) }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if suggestions.isLooking(.video), ideas.isEmpty {
                VisualWorkLine(text: String(localized: "Looking through your shots for ideas…")).accessibilityIdentifier("visual-ideas-looking")
            }
            if let first { best(first) }
            if suggestions.sentAway != nil { sentAway }
            if !ideas.isEmpty, let problem = suggestions.problem(.video) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visual-ideas-problem")
            }
            if !others.isEmpty { more }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("visual-ideas")
    }

    @ViewBuilder private func best(_ idea: VisualIdea) -> some View {
        Text("Your first cut is ready. One idea stands out.").kriaType(.body).foregroundStyle(KriaColor.ink)
            .fixedSize(horizontal: false, vertical: true)
        VStack(alignment: .leading, spacing: 12) {
            VisualPreviewStill(previews: asks.previews, id: idea.id, known: idea.previewURL, still: idea.stillURL, isLabelled: true)
                .overlay(alignment: .topLeading) { VisualTag(text: VisualText.place(idea)).padding(10) }
                .frame(height: 286)
                .visualPicture()
            VStack(alignment: .leading, spacing: 2) {
                Text(idea.title).kriaType(.button).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
                    .accessibilityIdentifier("visual-idea-title")
                // The picture may still be her own shot, so the words say what would change.
                Text(idea.line).kriaType(.label).foregroundStyle(KriaColor.ink)
                if !idea.why.isEmpty { Text(idea.why).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
            }
            .fixedSize(horizontal: false, vertical: true)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { notForMe(idea).fixedSize(); make(idea) }
                VStack(spacing: 8) { make(idea); notForMe(idea) }
            }
        }
        .visualCard()
    }

    private func notForMe(_ idea: VisualIdea) -> some View {
        Button("Not for me") { Task { await suggestions.sendAway(idea) } }
            .buttonStyle(KriaButtonStyle(role: .secondary, onFill: true))
            .disabled(suggestions.picking != nil)
            .accessibilityIdentifier("visual-idea-dismiss")
    }

    private func make(_ idea: VisualIdea) -> some View {
        Button("Make clip") {
            Task {
                guard let ask = await suggestions.pick(idea, at: .video) else { return }
                showsMore = false
                asks.adopt(ask)
                asks.make(ask.id)
                picked()
            }
        }
        .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, onFill: true, isLoading: suggestions.picking == idea.id))
        .disabled(suggestions.picking != nil)
        .accessibilityIdentifier("visual-idea-make")
    }

    private var sentAway: some View {
        HStack(spacing: 8) {
            Text("Kria won’t suggest that again.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            Button("Undo") { Task { await suggestions.bringBack() } }
                .buttonStyle(.kriaTertiary)
                .accessibilityIdentifier("visual-idea-undo")
        }
    }

    // MARK: The others

    @ViewBuilder private var more: some View {
        Button { showsMore.toggle() } label: {
            HStack(spacing: 12) {
                HStack(spacing: 4) {
                    ForEach(others.prefix(2)) { VisualPreviewStill(previews: asks.previews, id: $0.id, known: $0.previewURL, still: $0.stillURL, orders: false).frame(width: 34, height: 48).visualPicture(radius: 8) }
                }
                Text(first == nil ? String(localized: "\(others.count) ideas for this video") : String(localized: "\(others.count) more ideas"))
                    .kriaType(.button).foregroundStyle(KriaColor.ink).multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: showsMore ? "chevron.down" : "chevron.forward").font(.system(size: 14, weight: .semibold)).foregroundStyle(KriaColor.ink)
                    .accessibilityHidden(true)
            }
            .frame(minHeight: 48)
            .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityValue(showsMore ? String(localized: "Open") : "")
        .accessibilityIdentifier("visual-ideas-more")
        if showsMore {
            VStack(alignment: .leading, spacing: 4) {
                Text("What do you want to see?").kriaType(.title).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
                Text("Describe anything. Kria makes it for your video.").kriaType(.body).foregroundStyle(KriaColor.mutedInk)
            }
            .fixedSize(horizontal: false, vertical: true)
            VStack(spacing: 14) { ForEach(others) { row($0) } }
        }
    }

    /// Asks for it. The card that follows in the chat makes it.
    private func row(_ idea: VisualIdea) -> some View {
        Button {
            Task {
                guard let ask = await suggestions.pick(idea, at: .video) else { return }
                showsMore = false
                asks.adopt(ask)
                picked()
            }
        } label: {
            HStack(spacing: 14) {
                VisualPreviewStill(previews: asks.previews, id: idea.id, known: idea.previewURL, still: idea.stillURL).frame(width: 60, height: 76).visualPicture(radius: 12)
                VStack(alignment: .leading, spacing: 2) {
                    Text(idea.title).kriaType(.button).foregroundStyle(KriaColor.ink)
                    Text(idea.line).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Group {
                    if suggestions.picking == idea.id { KriaActivity(size: 16) }
                    else { Image(systemName: "arrow.up").font(.system(size: 15, weight: .semibold)).foregroundStyle(KriaColor.ink) }
                }
                .frame(width: 20).accessibilityHidden(true)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .disabled(suggestions.picking != nil)
        .accessibilityIdentifier("visual-idea-row")
    }
}
