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

/// The illustrated opening of a Montage (KRI-1828, Figma screen 18): openings to pick from, shown over the editor's picture
/// with their title, one field for the creator's own idea, and once it is made where it plays and its language. Title, subtitle, stars, sound, framing and colors are parts of the moment it becomes (`MomentPanel`).
struct IllustratedIntroPanel: View {
    private enum Tab: String { case intro = "Intro" }

    @ObservedObject var session: NativeEditorSession
    let intro: IllustratedIntroCoordinator
    let openParts: (_ moment: String) -> Void
    let onDone: () -> Void
    @State private var tab = Tab.intro
    @State private var makingAnother = false
    @State private var wish = ""
    @State private var chosen: String?
    @State private var asked = false

    private var showsIdeas: Bool { intro.order == nil && intro.answer?.canMake == true && (intro.intro == nil || makingAnother) }
    private var openings: [IllustratedIntroIdea] { intro.ideas?.ideas.filter(\.canMake) ?? [] }
    private var idea: IllustratedIntroIdea? { openings.first { $0.id == chosen } ?? openings.first }

    var body: some View {
        ScrollViewReader { scroller in panel.showsNewIdeas(first: openings.first?.id, asked: $asked, scroller) }
            .onChange(of: showsIdeas ? idea : nil, initial: true) { _, now in intro.shown = now }
            .onDisappear { intro.shown = nil }
    }

    private func ask(_ request: @escaping () async -> Bool) {
        asked = true
        Task {
            if await request() { chosen = nil } else { asked = false }
        }
    }

    private var panel: some View {
        NativeEditorLanePanel(title: "Intro", tabs: [Tab.intro], tab: $tab, onDone: onDone, heading: String(localized: "Opening")) {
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

    // MARK: The intro in the video

    @ViewBuilder private func settings(_ placed: IllustratedIntro) -> some View {
        if !placed.endsOnOpening {
            Text("The start of your video changed, so the opening no longer ends on the picture that follows it. A new version fixes that.")
                .kriaType(.label).foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("intro-ends-elsewhere")
        }
        titleStyle(placed)
        placementChoice(selected: placed.placement) { choice in Task { await intro.move(to: choice) } }
        if placed.locales.count > 1 {
            languageChoice(placed.locales, selected: placed.locale) { code in Task { await intro.show(locale: code) } }
        }
        Button("Change words, sound and colors") { openParts(placed.groupID) }
            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
            .accessibilityIdentifier("intro-open-parts")
        Button("Take the opening out") { Task { await intro.remove() } }
            .buttonStyle(KriaButtonStyle(role: .tertiaryDestructive, size: .medium, fullWidth: true, isLoading: intro.step == .removing))
            .accessibilityIdentifier("intro-remove")
    }

    // MARK: The clip on its way

    @ViewBuilder private var waiting: some View {
        VStack(alignment: .leading, spacing: 10) {
            switch intro.orderState {
            case .making:
                KriaWorkStatus(title: String(localized: "Making your opening…"))
                Text("You can close this. It is not in your video until you add it.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            case .ready:
                Text("Your opening is ready").kriaType(.heading).accessibilityAddTraits(.isHeader)
                Button("Add to video") { Task { await intro.place(); if intro.order == nil { makingAnother = false } } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: intro.step == .placing))
                    .accessibilityIdentifier("intro-place")
                drop
            case .failed:
                Text("Kria couldn’t make this opening.").kriaType(.body)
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
            if openings.isEmpty {
                CutEffectNote(text: found.message).accessibilityIdentifier("intro-advice")
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(alignment: .top, spacing: 12) {
                        ForEach(Array(openings.enumerated()), id: \.element.id) { index, one in
                            Button { chosen = one.id } label: {
                                PictureTile(title: one.name, width: 111, height: 130, radius: 14, isSelected: one.id == idea?.id) {
                                    IntroFrame(source: one.source(in: session), shot: one.start, canvasAspect: 111.0 / 130)
                                }
                            }
                            .buttonStyle(KriaControlPressStyle())
                            .accessibilityAddTraits(one.id == idea?.id ? .isSelected : [])
                            .accessibilityIdentifier("intro-idea-\(index)")
                        }
                    }
                    .padding(3)
                }
                .scrollClipDisabled()
            }
            if let idea {
                Text(idea.line).kriaType(.body).foregroundStyle(KriaColor.ink).fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("intro-line")
                Button("Make opening") { Task { await intro.make(idea) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: intro.step == .ordering(idea.id)))
                    .accessibilityHint(idea.name)
                    .accessibilityIdentifier("intro-make")
                CutEffectNote(text: String(localized: "You can change the text later without making the opening again."))
            }
        } else if intro.problem != nil {
            Button("Look at my shots again") { Task { _ = await intro.think() } }
                .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true))
                .accessibilityIdentifier("intro-look")
        }
        if intro.step == .thinking { VisualWorkLine(text: String(localized: "Kria is looking at your shots…")).accessibilityIdentifier("intro-looking") }
        CreatorWishField(wish: $wish, id: "intro-wish", isBusy: isBusy, placeholder: String(localized: "Or describe the opening")) {
            ask {
                guard await intro.think(wish: wish) else { return false }
                wish = ""
                return true
            }
        }
        if !openings.isEmpty {
            Button("More ideas") { ask { await intro.think(another: true) } }
                .buttonStyle(.kriaTertiary)
                .accessibilityIdentifier("intro-other-ideas")
                .padding(.leading, -12)
        }
    }

    // MARK: The title in the video

    /// Font, color and position as they are now. Each opens the opening's parts, where they change without a new clip.
    @ViewBuilder private func titleStyle(_ placed: IllustratedIntro) -> some View {
        if let title = session.document.textElements.first(where: { $0.id == "\(placed.groupID)-title" }) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    chip(String(localized: "Font: \(fontName(title.fontFamily))"), "intro-font", placed)
                    chip(String(localized: "Color: \(colorName(title.raw["color"]?.stringValue))"), "intro-color", placed)
                    chip(String(localized: "Position: \(positionName(title.anchor.y))"), "intro-position", placed)
                }
            }
            .scrollClipDisabled()
        }
    }

    private func chip(_ text: String, _ id: String, _ placed: IllustratedIntro) -> some View {
        Button { openParts(placed.groupID) } label: {
            Text(text).kriaType(.label).foregroundStyle(KriaColor.ink)
                .padding(.horizontal, 16).padding(.vertical, 11).frame(minHeight: 44)
                .background(KriaColor.fill, in: Capsule())
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityIdentifier(id)
    }

    private func colorName(_ hex: String?) -> String {
        switch hex?.uppercased() ?? "#FFFFFF" {
        case "#FFFFFF": String(localized: "White")
        case "#000000", "#30352C": String(localized: "Dark")
        case let other: other
        }
    }

    /// Some rows name the file and not the family.
    private func fontName(_ name: String) -> String { NativeGlyphFallback.legacyAliases[name] ?? name }

    private func positionName(_ y: Double) -> String {
        switch y {
        case ..<0.36: String(localized: "Top")
        case ..<0.64: String(localized: "Middle")
        default: String(localized: "Bottom")
        }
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
    let source: IllustratedIntroSource?
    let shot: IllustratedIntroIdea.Shot
    let canvasAspect: Double
    @State private var frame = FramePicture()

    private var point: FramePoint? { source.map { FramePoint(url: $0.url, time: shot.sourceS) } }
    private var shown: UIImage? {
        guard let picture = frame.image(of: point)?.cgImage, picture.width > 0, picture.height > 0 else { return nil }
        let size = CGSize(width: picture.width, height: picture.height)
        let part = IllustratedIntroFraming.window(size: size, canvasAspect: canvasAspect, zoom: shot.zoom, centerX: shot.centerX, centerY: shot.centerY)
        return picture.cropping(to: CGRect(x: part.minX * size.width, y: part.minY * size.height, width: part.width * size.width, height: part.height * size.height))
            .map(UIImage.init(cgImage:))
    }

    var body: some View {
        KriaColor.softZinc
            .overlay { if let shown { Image(uiImage: shown).resizable().scaledToFill() } }
            .clipped()
            .accessibilityHidden(true)
            .task(id: point) { await frame.load(point) { await $0.image(maxPixel: 1080) } }
    }
}

/// The opening picked in the panel, over the editor's own picture: the shot it starts on, with the title and subtitle in
/// the font and at the place the video gets them (`illustrated_intro._STYLE`).
struct IntroOpeningPreview: View {
    @ObservedObject var session: NativeEditorSession
    let intro: IllustratedIntroCoordinator

    var body: some View {
        if let idea = intro.shown {
            GeometryReader { geometry in
                let size = geometry.size
                // The sizes are for a canvas whose short side is 1080.
                let scale = min(size.width, size.height) / 1080
                ZStack {
                    IntroFrame(source: idea.source(in: session), shot: idea.start, canvasAspect: size.height > 0 ? size.width / size.height : 9.0 / 16)
                    words(idea.title, "PlayfairDisplay-Bold", 150 * scale, size).position(x: size.width / 2, y: size.height * 0.44)
                    words(idea.subtitle, "Inter-Bold", 58 * scale, size).position(x: size.width / 2, y: size.height * 0.56)
                }
                .overlay(alignment: .bottom) {
                    // Two lines on the editor's small video, which is narrower than the words.
                    VisualTag(text: String(localized: "First picture of the opening")).multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true).padding(8)
                }
                // Part of a picture, so it does not grow with the text size.
                .dynamicTypeSize(.large)
            }
            .allowsHitTesting(false)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Opening: \(idea.title)")
            .accessibilityIdentifier("intro-preview")
        }
    }

    @ViewBuilder private func words(_ text: String, _ font: String, _ points: CGFloat, _ size: CGSize) -> some View {
        if !text.isEmpty {
            Text(text)
                .font(NativeFontCatalog.shared.fixedFont(font, size: max(1, points)))
                .foregroundStyle(.white)
                .multilineTextAlignment(.center)
                .minimumScaleFactor(0.4)
                .frame(maxWidth: size.width * 0.9)
        }
    }
}

extension IllustratedIntroIdea {
    /// Her video that the opening starts on.
    @MainActor func source(in session: NativeEditorSession) -> IllustratedIntroSource? {
        #if DEBUG
        if IllustratedIntroUITestFixture.server != nil { return IllustratedIntroUITestFixture.sources.first { $0.mediaID == start.mediaID } }
        #endif
        return session.introSources.first { $0.mediaID == start.mediaID }
    }
}
