import AVFoundation
import KriaMediaEngine
import SwiftUI
import UIKit

/// KRI-1582: one design option drawn on this iPhone: the server's text layers over a frame of the creator's own
/// clip, through the media engine's text pass (`TextLayerStill`), so the still shows what the export will draw.
enum DesignPreviewRenderer {
    /// What the still was drawn over, reported to VoiceOver and to UI tests.
    enum Backdrop: String, Sendable {
        case footage, poster, plain

        var spoken: String {
            switch self {
            case .footage: String(localized: "Preview drawn over your clip")
            case .poster: String(localized: "Preview drawn over your clip's poster")
            case .plain: String(localized: "Preview drawn without your clip")
            }
        }
    }

    struct Rendered: Sendable {
        let image: CGImage
        let backdrop: Backdrop
    }

    static let pixelWidth = 540

    /// `cards` (KRI-1615): her photos in an intro card look, drawn under the text the way the export draws them.
    @MainActor
    static func render(_ preview: ChoiceQuestion.Preview, projectID: UUID?,
                       cards: [IntroStylesOffer.PreviewCard] = []) async -> Rendered? {
        if !preview.panelIDs.isEmpty {
            var photos: [UIImage] = []
            var backdrop = Backdrop.footage
            for id in preview.panelIDs {
                if let url = ClipPreviewSource.localURL(mediaID: id, projectID: projectID),
                   let still = await frame(of: url, at: preview.atSeconds, isPhoto: false) {
                    photos.append(UIImage(cgImage: still))
                } else if let poster = await CreationMediaPreview.image(mediaID: id, projectID: projectID) {
                    photos.append(poster)
                    backdrop = .poster
                } else { return nil }
            }
            let panels = preview.panelIDs.map { SlidePanel(assetID: $0) }
            let layout = SlideLayout(kind: photos.count == 3 ? .triptych : .pair, panels: panels)
            let output = photos.count == 1 ? photos[0] : layout.draw(photos, pixels: CGSize(width: 540, height: 960))
            return output.cgImage.map { Rendered(image: $0, backdrop: backdrop) }
        }
        guard let fonts = Bundle.main.url(forResource: "fonts", withExtension: nil) else { return nil }
        let fontURLs = preview.fonts.mapValues { fonts.appendingPathComponent($0) }
        var backdrop = Backdrop.plain
        var picture: CGImage?
        if let original = ClipPreviewSource.localURL(mediaID: preview.mediaID, projectID: projectID),
           let frame = await frame(of: original, at: preview.atSeconds, isPhoto: preview.isPhoto) {
            picture = frame
            backdrop = .footage
        } else if let poster = await CreationMediaPreview.image(mediaID: preview.mediaID, projectID: projectID)?.cgImage {
            picture = poster
            backdrop = .poster
        }
        if !cards.isEmpty { picture = await withCards(cards, over: picture, projectID: projectID) }
        let layers = preview.layers, time = preview.timeSeconds, drawnOver = picture
        let canvas = preview.isLandscape ? Canvas(width: 1920, height: 1080) : .vertical1080
        let image = await Task.detached(priority: .userInitiated) {
            try? TextLayerStill.render(layers: layers, fontURLs: fontURLs, over: drawnOver, canvas: canvas,
                                       time: time, width: pixelWidth)
        }.value
        return image.map { Rendered(image: $0, backdrop: backdrop) }
    }

    /// The canvas with `picture` filled into it (as `TextLayerStill` would) and each card's photo in its box, in z order:
    /// the thumbnail this iPhone already has (a sticker's with its alpha), else a neutral plate. A tile never downloads; a
    /// card hanging past the side of the frame is cut by the canvas, as the export cuts it.
    @MainActor
    static func withCards(_ cards: [IntroStylesOffer.PreviewCard], over picture: CGImage?, projectID: UUID?) async -> CGImage? {
        var photos: [String: UIImage] = [:]
        for card in cards where photos[card.mediaID] == nil {
            photos[card.mediaID] = card.isSticker
                ? CreationMediaPreview.transparentImage(mediaID: card.mediaID, projectID: projectID)
                : await CreationMediaPreview.image(mediaID: card.mediaID, projectID: projectID)
        }
        let canvas = CGSize(width: 1080, height: 1920)
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 1
        func fill(_ size: CGSize, into box: CGRect) -> CGRect {
            let scale = max(box.width / size.width, box.height / size.height)
            return CGRect(x: box.midX - size.width * scale / 2, y: box.midY - size.height * scale / 2,
                          width: size.width * scale, height: size.height * scale)
        }
        return UIGraphicsImageRenderer(size: canvas, format: format).image { context in
            UIColor.black.setFill()
            context.fill(CGRect(origin: .zero, size: canvas))
            if let picture {
                UIImage(cgImage: picture).draw(in: fill(CGSize(width: picture.width, height: picture.height), into: CGRect(origin: .zero, size: canvas)))
            }
            for card in cards.sorted(by: { $0.z < $1.z }) {
                let box = CGRect(x: card.box.minX * canvas.width, y: card.box.minY * canvas.height,
                                 width: card.box.width * canvas.width, height: card.box.height * canvas.height)
                if let photo = photos[card.mediaID], photo.size.width > 0, photo.size.height > 0 {
                    context.cgContext.saveGState()
                    context.cgContext.clip(to: box)
                    photo.draw(in: fill(photo.size, into: box))
                    context.cgContext.restoreGState()
                } else {
                    UIColor(KriaColor.fill).setFill()
                    context.fill(box)
                }
            }
        }.cgImage
    }

    private static func frame(of url: URL, at seconds: Double, isPhoto: Bool) async -> CGImage? {
        if isPhoto {
            guard let image = UIImage(contentsOfFile: url.path), image.size.width > 0, image.size.height > 0 else { return nil }
            // Drawn once so the photo's EXIF orientation is applied, as an upright picture no larger than the canvas.
            let scale = min(1, 1920 / max(image.size.width, image.size.height))
            let size = CGSize(width: (image.size.width * scale).rounded(), height: (image.size.height * scale).rounded())
            let format = UIGraphicsImageRendererFormat.default()
            format.scale = 1
            return UIGraphicsImageRenderer(size: size, format: format).image { _ in
                image.draw(in: CGRect(origin: .zero, size: size))
            }.cgImage
        }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: 1080, height: 1920)
        generator.requestedTimeToleranceBefore = CMTime(seconds: 0.25, preferredTimescale: 600)
        generator.requestedTimeToleranceAfter = CMTime(seconds: 0.25, preferredTimescale: 600)
        return try? await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 600)).image
    }
}

/// Where the strip's tiles sit: 96pt stills in a 6pt wrap, so three fit a card down to a small iPhone and a fourth
/// scrolls in at full size.
enum DesignStripLayout {
    static let gap: CGFloat = 2
    static let wrap: CGFloat = 6
    static let labelInset: CGFloat = 2
    static let stillWidth: CGFloat = 96
    static let tileOuterWidth = stillWidth + 2 * wrap

    /// A still shows the whole output canvas so no title near its edge is cut off.
    static func stillHeight(width: CGFloat, landscape: Bool = false) -> CGFloat {
        landscape ? width * 9 / 16 : width * 16 / 9
    }

    static func landscapeTileWidth(stripWidth: CGFloat) -> CGFloat {
        guard stripWidth > 0 else { return 168 }
        return min(168, floor((stripWidth - gap) / 2))
    }

    /// `stripWidth` is the card's inner width plus the wrap it bleeds into the card padding (0 until measured).
    /// `allInView` narrows every tile into the card instead of scrolling a fourth in.
    static func tileWidth(stripWidth: CGFloat, count: Int, allInView: Bool = false) -> CGFloat {
        guard count >= 1, allInView || count <= 3, stripWidth > 0 else { return tileOuterWidth }
        return min(tileOuterWidth, floor((stripWidth - gap * CGFloat(count - 1)) / CGFloat(count)))
    }

    /// The names' scale at which the widest word of any name fits a tile of `tileWidth` on one line, so a narrowed
    /// tile never breaks a word in two; 1 when it fits, and never below 0.75 to stay legible.
    static func labelScale(widestWord: CGFloat, tileWidth: CGFloat) -> CGFloat {
        let room = tileWidth - 2 * wrap - labelInset
        guard widestWord > room, room > 0 else { return 1 }
        return max(0.75, room / widestWord)
    }
}

/// The creator's pick in a strip: which style is selected, which one is out for sending, and which one a refused
/// send leaves behind for Try again. A tile only selects and the primary sends, unless a tile is the answer
/// (`tileAnswers`): then nothing starts selected and the tapped tile sends.
struct DesignPick: Equatable {
    private(set) var selected: String?
    private(set) var sent: String?
    private(set) var failed: String?

    init(_ question: ChoiceQuestion) {
        selected = question.tileAnswers ? nil : (question.options.first(where: \.recommended) ?? question.options[0]).key
    }

    var isSubmitting: Bool { sent != nil }

    mutating func select(_ key: String) {
        guard sent == nil else { return }
        selected = key
        failed = nil
    }

    mutating func send() -> String? {
        guard let selected else { return nil }
        sent = selected
        failed = nil
        return selected
    }

    mutating func sendEnded() {
        guard let key = sent else { return }
        sent = nil
        failed = key
    }

    mutating func retry() -> String? {
        guard let key = failed else { return nil }
        failed = nil
        sent = key
        return key
    }

    func opacity(of key: String) -> Double { sent != nil && key != sent ? 0.4 : 1 }

    func primaryTitle(in question: ChoiceQuestion) -> String {
        let name = (sent ?? selected).flatMap(question.option(key:))?.label ?? ""
        return sent == nil ? String(localized: "Use \(name)") : String(localized: "Applying \(name)")
    }
}

extension ChoiceQuestion {
    /// KRI-1660: the intro look has no default to start from, so a tap on a tile is her answer and every tile, "Just
    /// the title" included, sits in the card. The text design picker (KRI-1582) starts on its recommended design.
    var tileAnswers: Bool { kind == "intro_look" || kind == "caption_look" || kind == "label_look" || kind == "picture_layout" }

    /// The style the receipt draws: the option the creator's answer names, when it has a preview. A typed answer or
    /// "Let Kria decide" names none, so its receipt is the plain capsule.
    func previewedOption(answered summary: String) -> Option? {
        options.first { $0.label == summary && $0.preview != nil }
    }
}

/// The design options as a strip of stills in the question card: each tile is the creator's own clip in that design with its
/// name under it. A tile selects, the primary "Use <style>" sends it, and "Type my own" stays under the strip; where a
/// tile is the answer (`tileAnswers`) the tile sends and there is no primary.
struct DesignPreviewStrip: View {
    let question: ChoiceQuestion
    let projectID: UUID?
    let isSending: Bool
    var isLocked = false
    var typeMyOwn: (() -> Void)?
    let submit: (ChoiceQuestion.Option, String) -> Void

    @State private var pick: DesignPick
    @State private var stripWidth: CGFloat = 0
    @State private var widestWord: CGFloat = 0

    init(question: ChoiceQuestion, projectID: UUID?, isSending: Bool, isLocked: Bool = false,
         typeMyOwn: (() -> Void)? = nil, submit: @escaping (ChoiceQuestion.Option, String) -> Void) {
        self.question = question
        self.projectID = projectID
        self.isSending = isSending
        self.isLocked = isLocked
        self.typeMyOwn = typeMyOwn
        self.submit = submit
        _pick = State(initialValue: DesignPick(question))
    }

    var body: some View {
        KriaQuestionCard {
            strip
            if question.tileAnswers, let recommended = question.options.first(where: \.recommended), pick.failed == nil {
                Button("Let Kria decide") {
                    pick.select(recommended.key)
                    if let key = pick.send() { send(key) }
                }
                .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium, fullWidth: true))
                .disabled(isSending || isLocked || pick.isSubmitting)
            }
            if pick.failed != nil || !question.tileAnswers || typeMyOwn != nil {
                actions
            }
        }
        .keepsChatDraft($pick, "\(question.questionID)/pick") { !$0.isSubmitting }
        .onChange(of: isSending) { wasSending, nowSending in
            guard wasSending, !nowSending, pick.isSubmitting else { return }
            pick.sendEnded()
            KriaAnnouncements.post(failureText, highPriority: true, repeatsAfter: 0)
        }
    }

    private var actions: some View {
        VStack(spacing: 8) {
            if pick.failed != nil {
                KriaInlineFailure(text: failureText, announces: false).accessibilityIdentifier("answer-send-failed")
                Button("Try again") { if let key = pick.retry() { send(key) } }
                    .buttonStyle(KriaButtonStyle(role: .ink, fullWidth: true))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("answer-try-again")
            } else if !question.tileAnswers {
                Button(pick.primaryTitle(in: question)) { if let key = pick.send() { send(key) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: pick.isSubmitting))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("choice-use-style")
            }
            if let typeMyOwn {
                Button("Type my own", action: typeMyOwn)
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium, fullWidth: true))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("answer-type-my-own")
            }
        }
    }

    private var failureText: String { String(localized: "Couldn’t apply that style.") }

    private var strip: some View {
        let landscape = question.options.first?.preview?.isLandscape == true
        let width = landscape
            ? DesignStripLayout.landscapeTileWidth(stripWidth: stripWidth)
            : DesignStripLayout.tileWidth(stripWidth: stripWidth, count: question.options.count, allInView: question.tileAnswers)
        return Group {
            if landscape {
                LazyVGrid(columns: Array(repeating: GridItem(.fixed(width), spacing: DesignStripLayout.gap, alignment: .top), count: 2),
                          alignment: .leading, spacing: DesignStripLayout.gap) {
                    ForEach(question.options) { tile($0, width: width) }
                }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(alignment: .top, spacing: DesignStripLayout.gap) {
                        ForEach(question.options) { tile($0, width: width) }
                    }
                }
            }
        }
        .padding(.horizontal, -DesignStripLayout.wrap)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { stripWidth = $0 }
        // Before the background: an identifier set after it lands on the unseen `words` too, as a second,
        // empty "design-preview-strip" that a test (or anything else looking the strip up) finds first.
        .accessibilityIdentifier("design-preview-strip")
        .background(alignment: .topLeading) { words }
    }

    private func tile(_ option: ChoiceQuestion.Option, width: CGFloat) -> some View {
        DesignPreviewTile(option: option, projectID: projectID, width: width,
                          labelScale: DesignStripLayout.labelScale(widestWord: widestWord, tileWidth: width),
                          isSelected: pick.selected == option.key, opacity: isLocked ? 0.4 : pick.opacity(of: option.key)) {
            pick.select(option.key)
            if question.tileAnswers, let key = pick.send() { send(key) }
        }
        .disabled(isSending || isLocked || pick.isSubmitting)
    }

    /// Every word of every name on its own line at the selected weight, unseen: its width is the widest word.
    private var words: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(Set(question.options.flatMap { $0.label.split(separator: " ").map(String.init) })), id: \.self) {
                Text($0).kriaType(.label).fontWeight(.semibold)
            }
        }
        .fixedSize()
        .hidden()
        .accessibilityHidden(true)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { widestWord = $0 }
    }

    private func send(_ key: String) {
        guard let option = question.option(key: key) else { return }
        submit(option, question.message(for: option))
    }
}

/// The answered receipt of a style question: the style she chose as a small still inside the "You chose" bubble,
/// then its name. Falls back to the plain capsule when the still cannot be drawn.
struct DesignYouChose: View {
    let option: ChoiceQuestion.Option
    let projectID: UUID?
    @State private var rendered: DesignPreviewRenderer.Rendered?
    @State private var finished = false

    private var stillWidth: CGFloat { option.preview?.isLandscape == true ? 144 : 84 }

    var body: some View {
        if finished, rendered == nil {
            KriaYouChose(text: option.label)
        } else {
            VStack(alignment: .trailing, spacing: 8) {
                Text("You chose").kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                VStack(spacing: 6) {
                    Group {
                        if let rendered {
                            Image(decorative: rendered.image, scale: 1).resizable().scaledToFit()
                        } else {
                            KriaColor.mutedInk
                        }
                    }
                    .frame(width: stillWidth, height: DesignStripLayout.stillHeight(width: stillWidth, landscape: option.preview?.isLandscape == true))
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    Text(option.label).kriaType(.label).foregroundStyle(KriaColor.ink)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: stillWidth)
                        .padding(.bottom, 4)
                }
                .padding(8)
                .background(KriaColor.selectionSoft, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("You chose: \(option.label)")
            .accessibilityValue(rendered?.backdrop.spoken ?? "")
            .task {
                guard let preview = option.preview else { finished = true; return }
                rendered = await DesignPreviewRenderer.render(preview, projectID: projectID)
                finished = true
            }
        }
    }
}

/// Plain, without the system's disabled dimming: the strip sets each tile's own opacity, so the chosen tile stays at
/// full strength while its siblings fall to 40 percent.
private struct DesignTileButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.opacity(configuration.isPressed ? 0.85 : 1)
    }
}

private struct DesignPreviewTile: View {
    let option: ChoiceQuestion.Option
    let projectID: UUID?
    let width: CGFloat
    let labelScale: CGFloat
    let isSelected: Bool
    let opacity: Double
    let select: () -> Void
    @State private var rendered: DesignPreviewRenderer.Rendered?
    @State private var finished = false

    private var stillSize: CGSize {
        let w = width - 2 * DesignStripLayout.wrap
        return CGSize(width: w, height: DesignStripLayout.stillHeight(width: w, landscape: option.preview?.isLandscape == true))
    }

    var body: some View {
        Button(action: select) {
            VStack(alignment: .leading, spacing: 6) {
                still
                    .frame(width: stillSize.width, height: stillSize.height)
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(alignment: .topTrailing) {
                        if isSelected {
                            Image(systemName: "checkmark").font(.system(size: 11, weight: .bold)).foregroundStyle(KriaColor.paper)
                                .frame(width: 22, height: 22).background(KriaColor.ink, in: Circle())
                                .padding(6)
                        }
                    }
                    // The tile's label, value and selected trait already say what this shows. Left in the tile's
                    // accessibility subtree, the finished preview replacing the placeholder makes SwiftUI swap the tile's
                    // accessibility node for a new one, and hit tests keep finding the old node until the tile redraws:
                    // Voice Control and XCUITest get no tap point (`isHittable` false) for up to seconds (KRI-1814).
                    .accessibilityHidden(true)
                Text(option.label).kriaType(.label, scale: labelScale).fontWeight(isSelected ? .semibold : .medium)
                    .foregroundStyle(KriaColor.ink)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, DesignStripLayout.labelInset)
            }
            .padding(DesignStripLayout.wrap)
            .frame(width: width, alignment: .topLeading)
            .background(isSelected ? KriaColor.selectionSoft : Color.clear, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            .opacity(opacity)
            .contentShape(Rectangle())
        }
        .buttonStyle(DesignTileButtonStyle())
        .accessibilityLabel([option.label, option.detail, option.recommended ? String(localized: "recommended") : nil]
            .compactMap { $0 }.joined(separator: ", "))
        .accessibilityValue(previewState)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityIdentifier("choice-option-\(option.key)")
        .task(id: option.key) {
            guard let preview = option.preview else { finished = true; return }
            rendered = await DesignPreviewRenderer.render(preview, projectID: projectID)
            finished = true
        }
    }

    @ViewBuilder private var still: some View {
        if let rendered {
            Image(decorative: rendered.image, scale: 1).resizable().scaledToFit()
        } else {
            ZStack {
                KriaColor.ink
                if !finished { KriaColor.fill }
            }
        }
    }

    /// "Preview drawn over your clip" (or its poster, or no picture), or that none could be drawn.
    private var previewState: String {
        rendered?.backdrop.spoken ?? (finished ? String(localized: "No preview") : String(localized: "Drawing preview"))
    }
}
