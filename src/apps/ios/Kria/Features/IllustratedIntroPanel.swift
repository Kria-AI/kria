import SwiftUI
import UIKit

/// One of her own videos, for the first picture of an intro.
struct IllustratedIntroSource: Identifiable, Equatable, Sendable {
    let mediaID: String
    let url: URL
    let duration: Double
    var id: String { mediaID }
}

/// The part of a picture a zoom about a center shows on the canvas, moved inside: `illustrated_intro._window`.
enum IllustratedIntroFraming {
    static func window(size: CGSize, canvasAspect: Double, zoom: Double, centerX: Double, centerY: Double) -> CGRect {
        let shape = canvasAspect / (size.width / size.height)
        let width = min(1, shape) / zoom, height = min(1, 1 / shape) / zoom
        return CGRect(x: min(max(centerX - width / 2, 0), 1 - width), y: min(max(centerY - height / 2, 0), 1 - height), width: width, height: height)
    }
}

/// The illustrated intro of a Montage (KRI-1828): ready openings with their price, one field for the creator's own idea, where
/// it plays and its language. Title, subtitle, stars, sound, framing and colors are parts of the moment it becomes (`MomentPanel`).
struct IllustratedIntroPanel: View {
    private enum Tab: String { case intro = "Intro" }

    @ObservedObject var session: NativeEditorSession
    let intro: IllustratedIntroCoordinator
    let openParts: (_ moment: String) -> Void
    let onDone: () -> Void
    @State private var tab = Tab.intro
    @State private var makingAnother = false
    @State private var wish = ""
    @State private var asked = false

    private var showsIdeas: Bool { intro.order == nil && intro.answer?.canMake == true && (intro.intro == nil || makingAnother) }

    var body: some View {
        ScrollViewReader { scroller in panel.showsNewIdeas(first: intro.ideas?.ideas.first?.id, asked: $asked, scroller) }
    }

    private func ask(_ request: @escaping () async -> Bool) {
        asked = true
        Task { if await !request() { asked = false } }
    }

    private var panel: some View {
        NativeEditorLanePanel(title: "Intro", tabs: [Tab.intro], tab: $tab, onDone: onDone, heading: String(localized: "Illustrated intro")) {
            VStack(alignment: .leading, spacing: 20) {
                if let problem = intro.problem {
                    KriaInlineFailure(text: problem).accessibilityIdentifier("intro-problem")
                }
                if intro.order != nil { waiting }
                if let placed = intro.intro { settings(placed) }
                if showsIdeas {
                    ideas
                } else if intro.order == nil, intro.answer?.canMake == true {
                    Button("Make a new version") { makingAnother = true }
                        .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                        .accessibilityIdentifier("intro-another")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .disabled(isBusy)
        }
        .task { await intro.load() }
        // Not `.task(id:)`: asking changes the answer, and that would cancel the request.
        .onChange(of: showsIdeas && intro.wantsIdeas, initial: true) { _, wants in
            if wants { Task { _ = await intro.think() } }
        }
    }

    private var isBusy: Bool { intro.step != nil || session.isSaving }
    private var sources: [IllustratedIntroSource] {
        #if DEBUG
        if IllustratedIntroUITestFixture.server != nil { return IllustratedIntroUITestFixture.sources }
        #endif
        return session.introSources
    }

    // MARK: The intro in the video

    @ViewBuilder private func settings(_ placed: IllustratedIntro) -> some View {
        if !placed.endsOnOpening {
            Text("The start of your video changed, so the intro no longer ends on the picture that follows it. A new version fixes that.")
                .kriaType(.label).foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("intro-ends-elsewhere")
        }
        placementChoice(selected: placed.placement) { choice in Task { await intro.move(to: choice) } }
        if placed.locales.count > 1 {
            languageChoice(placed.locales, selected: placed.locale) { code in Task { await intro.show(locale: code) } }
        }
        Button("Change words, sound and colors") { openParts(placed.groupID) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
            .accessibilityIdentifier("intro-open-parts")
        Button("Take the intro out") { Task { await intro.remove() } }
            .buttonStyle(KriaButtonStyle(role: .tertiaryDestructive, size: .medium, fullWidth: true, isLoading: intro.step == .removing))
            .accessibilityIdentifier("intro-remove")
    }

    // MARK: The clip on its way

    @ViewBuilder private var waiting: some View {
        VStack(alignment: .leading, spacing: 10) {
            switch intro.orderState {
            case .making:
                KriaWorkStatus(title: String(localized: "Making your intro…"))
                Text("You can close this. It is not in your video until you add it.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            case .ready:
                Text("Your intro is ready").kriaType(.heading).accessibilityAddTraits(.isHeader)
                Button("Add to video") { Task { await intro.place(); if intro.order == nil { makingAnother = false } } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: intro.step == .placing))
                    .accessibilityIdentifier("intro-place")
                drop
            case .failed:
                Text("Kria couldn’t make this intro.").kriaType(.body)
                drop
            case nil:
                Button("Check again") { intro.checkAgain() }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                    .accessibilityIdentifier("intro-check-again")
                drop
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var drop: some View {
        Button("Don’t use") { intro.dropOrder() }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
            .accessibilityIdentifier("intro-drop")
    }

    // MARK: Making one

    @ViewBuilder private var ideas: some View {
        if let found = intro.ideas {
            CutEffectNote(text: found.message).accessibilityIdentifier("intro-advice")
            ForEach(Array(found.ideas.enumerated()), id: \.element.id) { index, idea in card(idea, index) }
            if !found.ideas.isEmpty {
                Button("Other ideas") { ask { await intro.think(another: true) } }
                    .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                    .accessibilityIdentifier("intro-other-ideas")
            }
        } else if intro.problem != nil {
            Button("Look at my shots again") { Task { _ = await intro.think() } }
                .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true))
                .accessibilityIdentifier("intro-look")
        }
        if intro.step == .thinking { KriaWorkStatus(title: String(localized: "Kria is looking at your shots…")) }
        CreatorWishField(wish: $wish, id: "intro-wish", isBusy: isBusy) {
            ask {
                guard await intro.think(wish: wish) else { return false }
                wish = ""
                return true
            }
        }
        CutEffectNote(text: String(localized: "You see the price before anything is made. You can change the words afterwards for free."))
    }

    /// The price is on the button that pays it.
    private func card(_ idea: IllustratedIntroIdea, _ index: Int) -> some View {
        let words = idea.subtitle.isEmpty ? idea.title : "\(idea.title), \(idea.subtitle)"
        return VStack(alignment: .leading, spacing: 10) {
            if let source = sources.first(where: { $0.mediaID == idea.start.mediaID }) {
                IntroFrame(source: source, shot: idea.start, canvasAspect: Double(session.previewAspectRatio))
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(idea.name).kriaType(.button).foregroundStyle(KriaColor.ink)
                Text(idea.line).kriaType(.body).foregroundStyle(KriaColor.ink)
                Text("Title: \(words)")
                    .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            }
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
            if let price = idea.price {
                Button("Make it for about \(price)") { Task { await intro.make(idea) } }
                    .buttonStyle(KriaButtonStyle(role: index == 0 ? .primary : .secondary, size: .medium, fullWidth: true,
                                                 isLoading: intro.step == .ordering(idea.id)))
                    .accessibilityHint(idea.name)
                    .accessibilityIdentifier("intro-make-\(index)")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.paper, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("intro-idea-\(index)")
    }

    // MARK: Pieces

    private func heading(_ text: String) -> some View {
        Text(text).kriaType(.heading).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
    }

    private func placementChoice(selected: IllustratedIntro.Placement?, choose: @escaping (IllustratedIntro.Placement) -> Void) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            heading(String(localized: "Where it plays"))
            choice(String(localized: "Before the first clip"), String(localized: "Your video gets 3 seconds longer."), "intro-placement-insert",
                   selected: selected == .insert) { choose(.insert) }
            choice(String(localized: "Over the first clip"), String(localized: "It covers the first 3 seconds. Nothing moves."), "intro-placement-cover",
                   selected: selected == .cover) { choose(.cover) }
        }
    }

    private func languageChoice(_ codes: [String], selected: String?, choose: @escaping (String) -> Void) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Language").kriaType(.label)
            ForEach(codes, id: \.self) { code in
                choice(Locale.current.localizedString(forIdentifier: code) ?? code, nil, "intro-language-\(code)", selected: selected == code) { choose(code) }
            }
        }
    }

    private func choice(_ title: String, _ detail: String?, _ id: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).kriaType(.button).foregroundStyle(KriaColor.ink)
                    if let detail { Text(detail).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
                }
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                if selected {
                    Image(systemName: "checkmark").font(.footnote.weight(.bold)).foregroundStyle(KriaColor.ink).accessibilityHidden(true)
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .background(selected ? KriaColor.selectionSoft : KriaColor.fill, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier(id)
    }
}

/// The picture the clip starts on, cut as the server cuts it.
private struct IntroFrame: View {
    let source: IllustratedIntroSource
    let shot: IllustratedIntroIdea.Shot
    let canvasAspect: Double
    @State private var frame: UIImage?

    private var shown: UIImage? {
        guard let picture = frame?.cgImage, picture.width > 0, picture.height > 0 else { return nil }
        let size = CGSize(width: picture.width, height: picture.height)
        let part = IllustratedIntroFraming.window(size: size, canvasAspect: canvasAspect, zoom: shot.zoom, centerX: shot.centerX, centerY: shot.centerY)
        return picture.cropping(to: CGRect(x: part.minX * size.width, y: part.minY * size.height, width: part.width * size.width, height: part.height * size.height))
            .map(UIImage.init(cgImage:))
    }

    var body: some View {
        Group {
            if let shown { Image(uiImage: shown).resizable() } else { KriaColor.softZinc }
        }
        .aspectRatio(canvasAspect, contentMode: .fit)
        .frame(maxHeight: 180)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .frame(maxWidth: .infinity)
        .accessibilityHidden(true)
        .task(id: KriaSourceFilmstripLoader.Sample(url: source.url, time: shot.sourceS, loopStart: nil)) {
            let next = await KriaSourceFilmstripLoader.shared.thumbnail(.init(url: source.url, time: shot.sourceS, loopStart: nil))
            if !Task.isCancelled { frame = next }
        }
    }
}
