import SwiftUI

/// "Change with AI" on one shot (Figma screens 15 and 16): Kria's ideas for it or the creator's own words, and, once the
/// shot has been changed, every version of it with the original first.
struct VisualShotPanel: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var suggestions: VisualIdeasCoordinator
    @ObservedObject var asks: VisualAskCoordinator
    let slotID: String
    /// The idea she opened the shot with, from Visuals or from the preview.
    var opened: VisualIdea? = nil
    let onDone: () -> Void

    private enum Tab: String, CaseIterable { case shot }
    @State private var tab = Tab.shot
    @State private var makesNew = false
    @State private var chosen: String?
    @State private var wish = ""
    /// The change she tapped last, so that a clip that could not be made says so here.
    @State private var current: String?

    private var place: VisualIdeasCoordinator.Place { .shot(slotID) }
    private var versions: [VisualAsk] { asks.versions(of: slotID) }
    private var showsVersions: Bool { !versions.isEmpty && !makesNew }
    private var shot: Int? {
        session.document.clips.filter { !$0.removed }.firstIndex { $0.id == slotID }.map { $0 + 1 }
    }
    private var ideas: [VisualIdea] {
        let found = suggestions.ideas(place)
        guard let opened, !opened.isAsked, !suggestions.taken.contains(opened.id), !found.contains(where: { $0.id == opened.id }) else { return found }
        // Her own words stay first.
        return (found.first?.why.isEmpty == true ? [found[0], opened] + found.dropFirst() : [opened] + found)
    }
    private var idea: VisualIdea? { ideas.first { $0.id == chosen } ?? ideas.first }

    private var heading: String {
        guard let shot else { return String(localized: "Change with AI") }
        return showsVersions ? String(localized: "Shot \(shot)") : String(localized: "Change shot \(shot) with AI")
    }

    var body: some View {
        NativeEditorLanePanel(title: "Shot", tabs: [Tab.shot], tab: $tab, onDone: onDone, heading: heading,
                              onBack: makesNew && !versions.isEmpty ? { makesNew = false } : nil, backLabel: String(localized: "Back to versions")) {
            VStack(alignment: .leading, spacing: 16) {
                if showsVersions { made } else { fresh }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .task {
            await asks.load()
            if versions.isEmpty, opened == nil { await look() }
        }
        // The editor shows the chosen idea over its own picture.
        .onChange(of: showsVersions ? nil : idea, initial: true) { _, now in suggestions.compared = now }
        .onDisappear { if suggestions.compared?.slotID == slotID { suggestions.compared = nil } }
        .onChange(of: makesNew) { _, now in
            if now, ideas.isEmpty { Task { await look() } }
        }
    }

    private func look(another: Bool = false) async {
        guard suggestions.answer(place) == nil || another || suggestions.problem(place) != nil else { return }
        await suggestions.look(place, another: another)
    }

    private func useWish() {
        let words = wish
        guard !CutEffectWish.isEmpty(words), !suggestions.isLooking(place) else { return }
        makesNew = true
        Task {
            guard let answer = await suggestions.look(place, wish: words), let first = answer.ideas.first else { return }
            wish = ""
            chosen = first.id
        }
    }

    // MARK: What to make

    @ViewBuilder private var fresh: some View {
        if !ideas.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: 12) {
                    ForEach(ideas) { one in
                        Button { chosen = one.id } label: {
                            VisualTile(title: one.title, link: one.stillURL, preview: .init(previews: asks.previews, idea: one), width: 111, height: 130, radius: 14, isSelected: one.id == idea?.id)
                        }
                        .buttonStyle(KriaControlPressStyle())
                        .accessibilityAddTraits(one.id == idea?.id ? .isSelected : [])
                        .accessibilityIdentifier("visual-shot-idea")
                    }
                }
                .padding(3)
            }
            .scrollClipDisabled()
        }
        if let idea {
            // Not every idea has a picture, so the words say what would change.
            VStack(alignment: .leading, spacing: 2) {
                Text(idea.line).kriaType(.body).foregroundStyle(KriaColor.ink)
                if !idea.why.isEmpty { Text(idea.why).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
            }
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("visual-shot-line")
            // Right under the idea: at the end of the panel the tool bar would cover it.
            Button("Make clip") { make(idea) }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: suggestions.picking != nil))
                .disabled(suggestions.picking != nil || suggestions.isLooking(place))
                .accessibilityIdentifier("visual-shot-make")
        }
        if suggestions.isLooking(place) {
            VisualWorkLine(text: String(localized: "Looking for ideas for this shot…")).accessibilityIdentifier("visual-shot-looking")
        } else if let problem = suggestions.problem(place) {
            KriaInlineFailure(text: problem).accessibilityIdentifier("visual-shot-problem")
            if ideas.isEmpty { retry }
        } else if ideas.isEmpty, let answer = suggestions.answer(place) {
            Text(answer.message.isEmpty ? String(localized: "No idea fits this shot. Say what you want to see.") : answer.message)
                .kriaType(.body).foregroundStyle(KriaColor.mutedInk).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("visual-shot-none")
        } else if !ideas.isEmpty {
            Button("More ideas") { Task { await look(another: suggestions.answer(place) != nil) } }
                .buttonStyle(.kriaTertiary)
                .disabled(suggestions.picking != nil)
                .accessibilityIdentifier("visual-shot-more")
                .padding(.leading, -12)
        }
        CreatorWishField(wish: $wish, id: "visual-shot-wish", isBusy: suggestions.isLooking(place) || suggestions.picking != nil,
                         placeholder: String(localized: "Or say what you want to see"), send: useWish)
    }

    private var retry: some View {
        Button("Try again") { Task { await look() } }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
            .accessibilityIdentifier("visual-shot-retry")
    }

    private func make(_ idea: VisualIdea) {
        Task {
            guard let ask = await suggestions.pick(idea, at: place) else { return }
            asks.adopt(ask)
            current = ask.id
            asks.make(ask.id)
            makesNew = false
        }
    }

    // MARK: Versions

    @ViewBuilder private var made: some View {
        let placed = versions.last { $0.state == .placed }
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(alignment: .top, spacing: 12) {
                Button { if let placed { show(placed.id) { asks.remove(placed.id) } } } label: {
                    VisualTile(title: String(localized: "Original"), link: versions.first?.stillURL, width: 88, height: 112, radius: 12, isSelected: placed == nil)
                }
                .buttonStyle(KriaControlPressStyle())
                .accessibilityAddTraits(placed == nil ? .isSelected : [])
                .accessibilityIdentifier("visual-version-original")
                ForEach(versions) { version in
                    Button { tap(version) } label: {
                        VisualTile(title: version.request, link: version.posterURL ?? version.previewURL ?? version.stillURL, width: 88, height: 112, radius: 12,
                                   isSelected: version.id == placed?.id, isBusy: version.isOnItsWay || asks.step(version.id) != nil)
                    }
                    .buttonStyle(KriaControlPressStyle())
                    .accessibilityAddTraits(version.id == placed?.id ? .isSelected : [])
                    .accessibilityIdentifier("visual-version")
                }
                Button { makesNew = true } label: {
                    VisualTile(title: String(localized: "Make new"), symbol: "plus", width: 88, height: 112, radius: 12)
                }
                .buttonStyle(KriaControlPressStyle())
                .accessibilityIdentifier("visual-version-new")
            }
            .padding(3)
            .disabled(versions.contains { asks.step($0.id) == .placing || asks.step($0.id) == .removing })
        }
        .scrollClipDisabled()
        notes
        CreatorWishField(wish: $wish, id: "visual-shot-wish", isBusy: suggestions.isLooking(place),
                         placeholder: String(localized: "Say what to change, like “bigger splash”"), send: useWish)
        Text("Tap a version to use it. Your original stays here.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func tap(_ version: VisualAsk) {
        guard version.state != .placed, !version.isOnItsWay else { return current = version.id }
        // One that came out badly says why first; the button under it uses it.
        if version.cameOutBadly, current != version.id { return current = version.id }
        show(version.id) { asks.place(version.id) }
    }

    private func show(_ id: String, _ work: () -> Void) {
        current = id
        work()
    }

    /// About the version she tapped last, or the newest that is on its way.
    @ViewBuilder private var notes: some View {
        if let id = current ?? versions.last(where: \.isOnItsWay)?.id, let ask = asks.ask(id) {
            if let problem = asks.problem(id) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visual-version-problem")
                if ask.canBeMade { again(id) }
            } else if asks.isUnchecked(id) {
                Button("Check again") { asks.read(id) }.buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
            } else if ask.isOnItsWay {
                VisualWorkLine(text: String(localized: "Making your clip…")).accessibilityIdentifier("visual-version-making")
            } else if let message = ask.message, !message.isEmpty {
                Text(message).kriaType(.label).foregroundStyle(KriaColor.mutedInk).fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("visual-version-note")
                if ask.cameOutBadly {
                    Button("Use anyway") { asks.place(id) }.buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                        .accessibilityIdentifier("visual-version-use")
                } else if ask.state == .failed, ask.canBeMade { again(id) }
            }
        }
    }

    private func again(_ id: String) -> some View {
        Button("Try again") { asks.make(id) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, isLoading: asks.step(id) == .making))
            .disabled(asks.step(id) != nil)
    }
}

/// A picture with its name under it.
struct VisualTile: View {
    struct Preview {
        let previews: VisualPreviews
        let idea: VisualIdea
    }

    let title: String
    var link: String? = nil
    var preview: Preview? = nil
    var symbol: String? = nil
    var note: String? = nil
    let width: CGFloat
    let height: CGFloat
    let radius: CGFloat
    var isSelected = false
    var isBusy = false
    @Environment(\.dynamicTypeSize) private var typeSize

    /// Large text needs room for a whole word.
    private var fullWidth: CGFloat { typeSize.isAccessibilitySize ? max(width * 2, 220) : width }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Group {
                if let symbol {
                    KriaColor.fill.overlay { Image(systemName: symbol).font(.system(size: 20, weight: .semibold)).foregroundStyle(KriaColor.ink) }
                } else if let preview {
                    VisualPreviewStill(previews: preview.previews, id: preview.idea.id, known: preview.idea.previewURL, still: link)
                } else { VisualStill(link: link) }
            }
            .opacity(isBusy ? 0.5 : 1)
            .overlay { if isBusy { KriaActivity(size: 18) } }
            .frame(width: fullWidth, height: height)
            .visualPicture(radius: radius)
            .overlay {
                if isSelected { RoundedRectangle(cornerRadius: radius, style: .continuous).strokeBorder(KriaColor.sky, lineWidth: 3) }
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(title).kriaType(.label).foregroundStyle(KriaColor.ink).lineLimit(3)
                if let note { Text(note).kriaType(.caption).foregroundStyle(KriaColor.mutedInk) }
            }
            .multilineTextAlignment(.leading)
            .frame(width: fullWidth, alignment: .leading)
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityValue(isBusy ? String(localized: "Making") : "")
    }
}

/// The idea for the shot under the playhead, quiet over the preview (Figma screen 8).
struct VisualHintPill: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var suggestions: VisualIdeasCoordinator
    @ObservedObject var previews: VisualPreviews
    @ObservedObject private var clock: NativeEditorPlaybackClock
    let open: (VisualIdea) -> Void

    init(session: NativeEditorSession, suggestions: VisualIdeasCoordinator, previews: VisualPreviews, open: @escaping (VisualIdea) -> Void) {
        (self.session, self.suggestions, self.previews, self.open) = (session, suggestions, previews, open)
        _clock = ObservedObject(wrappedValue: session.playbackClock)
    }

    private var idea: VisualIdea? {
        guard !session.isPlaying else { return nil }
        let time = clock.currentTime
        return suggestions.hint(for: session.timelineClips.first { $0.start <= time + 0.001 && time < $0.end }?.slotID)
    }

    var body: some View {
        if let idea {
            HStack(spacing: 10) {
                VisualPreviewStill(previews: previews, id: idea.id, known: idea.previewURL, still: idea.stillURL).frame(width: 44, height: 58).visualPicture(radius: 10)
                VStack(alignment: .leading, spacing: 2) {
                    Text(idea.title).kriaType(.label).foregroundStyle(KriaColor.ink).lineLimit(2)
                    Text("Idea for this shot").kriaType(.caption).foregroundStyle(KriaColor.mutedInk).lineLimit(1)
                }
                Spacer(minLength: 0)
                Button(previews.isSeen(idea.id) ? String(localized: "Preview") : String(localized: "See idea")) { open(idea) }
                    .buttonStyle(KriaButtonStyle(role: .primary, size: .medium))
                    .accessibilityIdentifier("visual-hint-open")
                Button { suggestions.closeHint(idea) } label: {
                    Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)).foregroundStyle(KriaColor.ink)
                        .frame(width: 44, height: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Close idea")
                .accessibilityIdentifier("visual-hint-close")
            }
            .padding(.leading, 8).padding(.vertical, 8)
            .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            .shadow(color: KriaColor.ink.opacity(0.12), radius: 10, y: 3)
            // The pill is one line high at every text size; the panel it opens shows everything.
            .dynamicTypeSize(...DynamicTypeSize.xxLarge)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("visual-hint")
        }
    }
}

/// The top of Visuals (Figma screens 9 and 19): ask for anything, or take one of Kria's ideas.
struct VisualIdeasShelf: View {
    @ObservedObject var suggestions: VisualIdeasCoordinator
    let previews: VisualPreviews
    let open: (VisualIdea) -> Void
    @State private var wish = ""

    private var ideas: [VisualIdea] { suggestions.ideas(.video) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            CreatorWishField(wish: $wish, id: "visuals-create", isBusy: suggestions.isLooking(.video), placeholder: String(localized: "Create anything"), send: use)
            if suggestions.isLooking(.video) {
                VisualWorkLine(text: String(localized: "Looking through your shots for ideas…")).accessibilityIdentifier("visuals-ideas-looking")
            } else if let problem = suggestions.problem(.video) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("visuals-ideas-problem")
                Button("Try again") { Task { await suggestions.look(.video) } }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                    .accessibilityIdentifier("visuals-ideas-retry")
            }
            if !ideas.isEmpty {
                Text("Suggested for this video").kriaType(.label).foregroundStyle(KriaColor.mutedInk).accessibilityAddTraits(.isHeader)
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(alignment: .top, spacing: 12) {
                        ForEach(ideas) { idea in
                            Button { open(idea) } label: {
                                VisualTile(title: idea.title, link: idea.stillURL, preview: .init(previews: previews, idea: idea), note: VisualText.place(idea), width: 128, height: 136, radius: 14)
                            }
                            .buttonStyle(KriaControlPressStyle())
                            .accessibilityIdentifier("visuals-idea")
                        }
                    }
                }
                .scrollClipDisabled()
            }
            if let skipped = suggestions.answer(.video)?.skipped, let first = skipped.first {
                HStack(spacing: 10) {
                    Image(systemName: "photo").font(.system(size: 17)).foregroundStyle(KriaColor.mutedInk)
                        .frame(width: 44, height: 44).background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .accessibilityHidden(true)
                    Text(skipped.count == 1 ? String(localized: "Kria couldn’t open shot \(first.shot), so it has no ideas for it. It’s still in your video.")
                                            : String(localized: "Kria couldn’t open \(skipped.count) shots, so it has no ideas for them. They’re still in your video."))
                        .kriaType(.label).foregroundStyle(KriaColor.ink).fixedSize(horizontal: false, vertical: true)
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("visuals-ideas-skipped")
            }
            Text("Your photos and videos").kriaType(.label).foregroundStyle(KriaColor.mutedInk).accessibilityAddTraits(.isHeader)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            if suggestions.answer(.video) == nil, suggestions.problem(.video) == nil { await suggestions.look(.video) }
        }
    }

    private func use() {
        let words = wish
        Task {
            guard let answer = await suggestions.look(.video, wish: words), let first = answer.ideas.first else { return }
            wish = ""
            open(first)
        }
    }
}
