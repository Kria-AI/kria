import SwiftUI
import UIKit

struct SlidePanel: Codable, Equatable, Hashable, Sendable {
    var assetID: String
    var x = 0.5
    var y = 0.5
    var zoom = 1.0
    enum CodingKeys: String, CodingKey { case assetID = "asset_id", x, y, zoom }
}

struct SlideLayout: Codable, Equatable, Hashable, Sendable {
    enum Kind: String, Codable, CaseIterable, Sendable {
        case pair, triptych, feature
        var count: Int { switch self { case .pair: 2; case .triptych: 3; case .feature: 1 } }
        var name: String {
            switch self {
            case .pair: String(localized: "Two panels")
            case .triptych: String(localized: "Three panels")
            case .feature: String(localized: "Photo and text")
            }
        }
    }
    var kind: Kind
    var panels: [SlidePanel]

    func valid(in slides: [SlidePostSlide]) -> Bool {
        let ids = Set(slides.filter { $0.kind == "image" }.map(\.assetID))
        return panels.count == kind.count && Set(panels.map(\.assetID)).count == kind.count &&
            panels.allSatisfy { ids.contains($0.assetID) && (0...1).contains($0.x) &&
                (0...1).contains($0.y) && (1...3).contains($0.zoom) }
    }

    /// x and y measure travel over the excess image, so zoom never exposes an edge.
    @MainActor func draw(_ photos: [UIImage], pixels: CGSize) -> UIImage {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        format.preferredRange = .standard
        return UIGraphicsImageRenderer(size: pixels, format: format).image { ctx in
            UIColor(red: 247/255, green: 244/255, blue: 237/255, alpha: 1).setFill()
            UIRectFill(CGRect(origin: .zero, size: pixels))
            let step = pixels.height / CGFloat(max(2, panels.count))
            for (index, entry) in zip(panels, photos).enumerated() {
                let (panel, image) = entry
                let top = floor(CGFloat(index) * step)
                let cell = CGRect(x: 0, y: top, width: pixels.width, height: floor(CGFloat(index + 1) * step) - top)
                let scale = max(cell.width / image.size.width, cell.height / image.size.height) * panel.zoom
                let w = image.size.width * scale, h = image.size.height * scale
                ctx.cgContext.saveGState()
                ctx.cgContext.clip(to: cell)
                image.draw(in: CGRect(x: (cell.width - w) * panel.x, y: top + (cell.height - h) * panel.y, width: w, height: h))
                ctx.cgContext.restoreGState()
            }
        }
    }
}

extension SlidePostSession {
    var layoutPhotos: [String] {
        guard let slide = selectedSlide, slide.kind == "image", let draft else { return [] }
        return [slide.assetID] + draft.slides.filter { $0.kind == "image" && $0.assetID != slide.assetID }.map(\.assetID)
    }

    func setLayout(_ layout: SlideLayout?, coalescing key: String? = nil) {
        guard !isBusy, !isChatting, var draft, let index = draft.slides.firstIndex(where: { $0.id == selectedSlide?.id }),
              draft.slides[index].kind == "image", layout?.valid(in: draft.slides) != false else { return }
        var edits = draft.slides[index].edits ?? SlidePostEdits()
        guard edits.layout != layout else { return }
        if layout != nil {
            edits.framing = nil
            edits.fit = nil
            edits.tilt = nil
        }
        edits.layout = layout
        draft.slides[index].edits = edits
        stageDraft(draft, coalescing: key)
    }
}

struct SlideLayoutPreview: View {
    let layout: SlideLayout
    let assets: [SlidePostAsset]
    let canvas: CGSize
    var preset = "none"
    var onExpired: (() async -> Void)?
    var thumbnail = false
    @State private var result: UIImage?
    @State private var failed = false
    @State private var retry = 0

    private struct Input: Equatable {
        let layout: SlideLayout
        let urls: [URL?]
        let canvas: CGSize
        let preset: String
        let retry: Int
    }

    var body: some View {
        let urls = layout.panels.map { panel in
            let source = assets.first { $0.id == panel.assetID }
            return thumbnail ? source?.thumbnailURL : source?.previewMediaURL
        }
        let input = Input(layout: layout, urls: urls, canvas: canvas, preset: preset, retry: retry)
        ZStack {
            if failed {
                Button { retry += 1 } label: { Image(systemName: "arrow.clockwise").accessibilityLabel("Retry") }
            } else if let result {
                Image(uiImage: result).resizable().scaledToFill()
            } else { ProgressView() }
        }
        .clipped()
        .task(id: input) {
            failed = false
            do {
                var photos: [UIImage] = []
                for (panel, url) in zip(layout.panels, urls) {
                    guard let url else { throw SlidePostImageCache.LoadError.failed }
                    photos.append(try await SlidePostImageCache.shared.image(assetID: panel.assetID,
                        variant: thumbnail ? .thumb : .preview, url: url))
                }
                try Task.checkCancellation()
                let width: CGFloat = thumbnail ? 180 : 720
                let pixels = CGSize(width: width, height: round(canvas.height * width / canvas.width))
                let base = layout.draw(photos, pixels: pixels)
                result = preset == "none" ? base : try SlidePostOnDeviceRender.lookedImage(base, pixels: pixels, preset: preset)
            } catch {
                guard !Task.isCancelled else { return }
                failed = true
                if error as? SlidePostImageCache.LoadError == .expired { await onExpired?() }
            }
        }
    }
}

struct SlideLayoutChoices: View {
    @ObservedObject var session: SlidePostSession

    var body: some View {
        let ids = session.layoutPhotos
        let current = session.selectedSlide?.edits?.layout
        let assets = session.state?.assets ?? []
        let canvas = SlidePostOnDeviceRender.canvas(profile: session.draft?.platformProfile ?? "instagram_carousel", aspect: session.draft?.aspect)
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Photo layout").font(.headline)
                Spacer()
                if let slide = session.selectedSlide, !ids.isEmpty {
                    Button("Let Kria choose") {
                        let lines = slide.edits?.effectiveTexts ?? []
                        let needsSpace = lines.count > 1 || (lines.first?.text.count ?? 0) > 32
                        let kind: SlideLayout.Kind = needsSpace || ids.count == 1 ? .feature : (ids.count == 2 ? .pair : .triptych)
                        session.setLayout(SlideLayout(kind: kind, panels: ids.prefix(kind.count).map { SlidePanel(assetID: $0) }))
                    }.font(.subheadline)
                }
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: 12) {
                    if let first = ids.first {
                        choice(String(localized: "Full photo"), selected: current == nil, canvas: canvas, apply: { session.setLayout(nil) }) {
                            SlidePostCachedImage(assetID: first, variant: .thumb, url: assets.first { $0.id == first }?.thumbnailURL)
                        }
                    }
                    ForEach(SlideLayout.Kind.allCases.filter { $0.count <= ids.count }, id: \.self) { kind in
                        let model = current.flatMap { $0.kind == kind ? $0 : nil } ?? SlideLayout(kind: kind, panels: ids.prefix(kind.count).map { SlidePanel(assetID: $0) })
                        choice(kind.name, selected: current?.kind == kind, canvas: canvas, apply: { session.setLayout(model) }) {
                            SlideLayoutPreview(layout: model, assets: assets, canvas: canvas, thumbnail: true)
                        }
                    }
                }.padding(3)
            }
            if session.selectedSlide?.edits?.framing != nil || session.selectedSlide?.edits?.fit != nil || session.selectedSlide?.edits?.tilt != nil {
                Text("Choosing a layout resets this slide’s crop, fit and tilt.").font(.footnote)
            }
            if current?.kind == .feature {
                Text("Use Add text to write in the space below the photo.").font(.footnote)
            }
        }.accessibilityIdentifier("slidepost-layout-choices")
    }

    private func choice<Content: View>(_ title: String, selected: Bool, canvas: CGSize, apply: @escaping () -> Void,
                                       @ViewBuilder content: () -> Content) -> some View {
        Button(action: apply) {
            VStack(spacing: 8) {
                content().frame(width: 85, height: 85 * canvas.height / canvas.width)
                    .clipShape(RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(selected ? Color.primary : Color.clear, lineWidth: 3))
                Text(title).font(.caption).multilineTextAlignment(.center).frame(width: 85)
            }
        }.buttonStyle(.plain).accessibilityLabel(title).accessibilityAddTraits(selected ? .isSelected : [])
    }
}

struct SlideLayoutEditor: View {
    @ObservedObject var session: SlidePostSession
    @Environment(\.dismiss) private var dismiss
    @State private var panel = 0

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 20) {
                    SlideLayoutChoices(session: session)
                    if let layout = session.selectedSlide?.edits?.layout, layout.panels.indices.contains(panel) {
                        let canvas = SlidePostOnDeviceRender.canvas(profile: session.draft?.platformProfile ?? "instagram_carousel", aspect: session.draft?.aspect)
                        SlideLayoutPreview(layout: layout, assets: session.state?.assets ?? [], canvas: canvas)
                            .aspectRatio(canvas, contentMode: .fit).frame(height: 255)
                        if layout.panels.count > 1 {
                            Picker("Panel", selection: $panel) {
                                ForEach(layout.panels.indices, id: \.self) { index in Text("\(index + 1)").tag(index) }
                            }.pickerStyle(.segmented)
                        }
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack {
                                ForEach(session.layoutPhotos, id: \.self) { id in
                                    Button { replace(in: layout, with: id) } label: {
                                        SlidePostCachedImage(assetID: id, variant: .thumb, url: session.state?.assets.first { $0.id == id }?.thumbnailURL)
                                            .frame(width: 54, height: 65).clipped()
                                            .overlay(Rectangle().strokeBorder(id == layout.panels[panel].assetID ? Color.primary : Color.clear, lineWidth: 3))
                                    }.accessibilityLabel(session.state?.assets.first { $0.id == id }?.sourceFilename ?? String(localized: "Photo"))
                                }
                            }
                        }
                        adjustment(String(localized: "Zoom"), \.zoom, 1...3)
                        adjustment(String(localized: "Horizontal position"), \.x, 0...1)
                        adjustment(String(localized: "Vertical position"), \.y, 0...1)
                    }
                }.padding().disabled(session.isBusy || session.isChatting)
            }
            .onChange(of: session.selectedSlide?.edits?.layout?.kind) { panel = 0 }
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }

    private func replace(in layout: SlideLayout, with id: String) {
        var next = layout
        if let other = next.panels.firstIndex(where: { $0.assetID == id }) { next.panels.swapAt(other, panel) }
        else { next.panels[panel] = SlidePanel(assetID: id) }
        session.setLayout(next)
    }

    private func adjustment(_ name: String, _ path: WritableKeyPath<SlidePanel, Double>, _ range: ClosedRange<Double>) -> some View {
        VStack(alignment: .leading) {
            Text(name).font(.subheadline)
            Slider(value: Binding(get: {
                guard let layout = session.selectedSlide?.edits?.layout, layout.panels.indices.contains(panel) else { return range.lowerBound }
                return layout.panels[panel][keyPath: path]
            }, set: { value in
                guard var layout = session.selectedSlide?.edits?.layout, layout.panels.indices.contains(panel) else { return }
                layout.panels[panel][keyPath: path] = value
                session.setLayout(layout, coalescing: "panel-\(panel)-\(name)")
            }), in: range).accessibilityLabel(name)
        }
    }
}
