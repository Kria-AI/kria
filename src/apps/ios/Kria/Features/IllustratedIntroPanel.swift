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

/// The illustrated intro of a Montage (KRI-1828): what it starts on, what it turns into, its price, where it plays and its
/// language. Title, subtitle, stars, sound, framing and colors are parts of the moment it becomes (`MomentPanel`).
struct IllustratedIntroPanel: View {
    private enum Tab: String { case intro = "Intro" }
    static let languages = ["en", "tr", "de"]

    @ObservedObject var session: NativeEditorSession
    let intro: IllustratedIntroCoordinator
    let openParts: (_ moment: String) -> Void
    let onDone: () -> Void
    @State private var tab = Tab.intro
    @State private var makingAnother = false
    @State private var placement: IllustratedIntro.Placement?
    @State private var shot = IllustratedIntroRequest.Shot(mediaID: "", sourceS: 0)
    @State private var look = IllustratedIntroRequest.Look()
    @State private var words: [String: IllustratedIntroWords] = [:]
    @State private var language = Self.languages.first { $0 == Locale.current.language.languageCode?.identifier } ?? "en"

    var body: some View {
        NativeEditorLanePanel(title: "Intro", tabs: [Tab.intro], tab: $tab, onDone: onDone, heading: String(localized: "Illustrated intro")) {
            VStack(alignment: .leading, spacing: 20) {
                if let problem = intro.problem {
                    KriaInlineFailure(text: problem).accessibilityIdentifier("intro-problem")
                }
                if intro.order != nil { waiting }
                if let placed = intro.intro { settings(placed) }
                if intro.order == nil, intro.answer?.canMake == true {
                    if intro.intro == nil || makingAnother {
                        form
                    } else {
                        Button("Make a new version") { makingAnother = true }
                            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                            .accessibilityIdentifier("intro-another")
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .disabled(isBusy)
        }
        .task { await intro.load() }
        .onChange(of: request) { _, next in intro.edited(next) }
        .onChange(of: sources, initial: true) { _, known in
            if !known.contains(where: { $0.mediaID == shot.mediaID }), let first = known.first { shot = .init(mediaID: first.mediaID, sourceS: 0) }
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

    private var request: IllustratedIntroRequest? {
        guard let placement, !shot.mediaID.isEmpty, look.isComplete else { return nil }
        return .init(placement: placement, start: shot, look: look)
    }

    private var isWorded: Bool { words[language]?.body != nil }

    @ViewBuilder private var form: some View {
        placementChoice(selected: placement) { placement = $0 }
        firstPicture
        VStack(alignment: .leading, spacing: 12) {
            heading(String(localized: "What it turns into"))
            IntroTextField(title: String(localized: "Object in the picture"), example: String(localized: "the gelato cup"), id: "object", text: $look.sourceObject)
            IntroTextField(title: String(localized: "How it changes"), example: String(localized: "melting swirl"), id: "texture", text: $look.texture)
            IntroTextField(title: String(localized: "Drawing style"), example: String(localized: "loose blue ink lines"), id: "medium", text: $look.medium)
            IntroTextField(title: String(localized: "What is drawn at the end"), example: String(localized: "a steep Lisbon street"), id: "destination", text: $look.destination)
        }
        VStack(alignment: .leading, spacing: 12) {
            heading(String(localized: "Words"))
            languageChoice(Self.languages, selected: language) { language = $0 }
            IntroTextField(title: String(localized: "Title"), id: "title", text: wording(\.title))
            IntroTextField(title: String(localized: "Subtitle"), id: "subtitle", text: wording(\.subtitle))
            Text("Fill in more than one language to switch later for free.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
        }
        price
    }

    private var firstPicture: some View {
        VStack(alignment: .leading, spacing: 8) {
            heading(String(localized: "First picture"))
            if let source = sources.first(where: { $0.mediaID == shot.mediaID }) {
                if sources.count > 1 {
                    Picker("Clip", selection: Binding(get: { shot.mediaID }, set: { shot = .init(mediaID: $0, sourceS: 0) })) {
                        ForEach(Array(sources.enumerated()), id: \.element.id) { index, source in
                            Text("Clip \(index + 1)").tag(source.mediaID)
                        }
                    }
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("intro-clip")
                }
                IntroFrame(source: source, shot: shot, canvasAspect: Double(session.previewAspectRatio))
                MomentSlider(title: String(localized: "Second"), id: "intro-second", value: shot.sourceS, range: 0...max(source.duration - 0.1, 0.1), step: 0.1,
                             format: { $0.formatted(.number.precision(.fractionLength(1))) }) { shot.sourceS = $0 }
                MomentSlider(title: String(localized: "Zoom"), id: "intro-zoom", value: shot.zoom, range: 1...4, step: 0.01, format: Self.percent) { shot.zoom = $0 }
                if shot.zoom > 1 {
                    MomentSlider(title: String(localized: "Left to right"), id: "intro-center-x", value: shot.centerX, range: 0...1, step: 0.01, format: Self.percent) { shot.centerX = $0 }
                    MomentSlider(title: String(localized: "Up and down"), id: "intro-center-y", value: shot.centerY, range: 0...1, step: 0.01, format: Self.percent) { shot.centerY = $0 }
                }
            } else {
                Text("Your video clips are still loading.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            }
        }
    }

    /// The price is on screen before the button that pays it.
    @ViewBuilder private var price: some View {
        if let quote = intro.quote, let request, request == intro.quoted {
            Text(quote.takeID == nil ? String(localized: "This makes one \(quote.seconds)-second clip for about \(SceneCardText.price(quote.estimateUSD)). Changing the words later is free.")
                                     : String(localized: "You already have this clip, so it’s free."))
                .kriaType(.body)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("intro-price")
            Button(quote.takeID == nil ? "Make intro" : "Use this clip") {
                Task { await intro.approve(words: words.filter { $0.value.body != nil }, locale: language) }
            }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: intro.step == .ordering))
            .disabled(!isWorded)
            .accessibilityIdentifier("intro-make")
        } else {
            Button("See the price") { if let request { Task { await intro.ask(request) } } }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: intro.step == .quoting))
                .disabled(request == nil || !isWorded)
                .accessibilityIdentifier("intro-quote")
        }
    }

    // MARK: Pieces

    private static func percent(_ value: Double) -> String { value.formatted(.percent.precision(.fractionLength(0))) }

    private func wording(_ part: WritableKeyPath<IllustratedIntroWords, String>) -> Binding<String> {
        Binding(get: { words[language]?[keyPath: part] ?? "" }, set: { words[language, default: .init()][keyPath: part] = $0 })
    }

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

private struct IntroTextField: View {
    let title: String
    var example = ""
    let id: String
    @Binding var text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).kriaType(.label).accessibilityHidden(true)
            // The server takes 120 characters.
            TextField(title, text: Binding(get: { text }, set: { text = String($0.prefix(120)) }), prompt: Text(example))
                .kriaType(.body)
                // The words are often not in the language of the keyboard.
                .autocorrectionDisabled()
                .padding(.horizontal, 14).padding(.vertical, 12)
                .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .accessibilityLabel(title)
                .accessibilityIdentifier("intro-field-\(id)")
        }
    }
}

/// The picture the clip starts on, cut as the server cuts it.
private struct IntroFrame: View {
    let source: IllustratedIntroSource
    let shot: IllustratedIntroRequest.Shot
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
