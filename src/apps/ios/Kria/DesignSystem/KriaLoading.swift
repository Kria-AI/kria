import SwiftUI

/// Only the indicator subscribes to the clock. Never animate the surrounding preview or chat.
struct KriaLoadingGradient: View {
    enum Treatment { case ring, previewEdge(cornerRadius: CGFloat) }
    var treatment: Treatment = .ring
    @State private var visible = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.scenePhase) private var phase

    var body: some View {
        let moving = visible && phase == .active && !KriaMotion.isReduced(reduceMotion)
        GeometryReader { proxy in
            let size = proxy.size
            switch treatment {
            case .ring:
                let width = min(2, size.width * 0.12)
                let arc = Circle().inset(by: width).trim(from: 0, to: 0.74)
                let ring = ZStack {
                    arc.stroke(KriaColor.paper.opacity(0.65), style: StrokeStyle(lineWidth: width + 1, lineCap: .round))
                    arc.stroke(KriaColor.ink, style: StrokeStyle(lineWidth: width, lineCap: .round))
                }
                SwiftUI.TimelineView(.animation(paused: !moving)) { clock in
                    let fraction = moving ? clock.date.timeIntervalSinceReferenceDate
                        .truncatingRemainder(dividingBy: 0.9) / 0.9 : 0
                    ring.rotationEffect(.degrees(360 * fraction))
                }
            case .previewEdge(let radius):
                edge(size: size, radius: radius, moving: moving)
            }
        }
        .opacity(visible ? 1 : 0)
        .task {
            do { try await Task.sleep(for: .milliseconds(150)) } catch { return }
            visible = true
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    private func edge(size: CGSize, radius: CGFloat, moving: Bool) -> some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        let path = shape.inset(by: 1).path(in: CGRect(origin: .zero, size: size))
        // A fixed-size patch travels along the path, so the line won't stretch on tall previews.
        let span = min(72, min(size.width, size.height) * 0.45)
        let yellow = KriaColor.butterDeep
        let solid = KriaTransparency.isReduced(reduceTransparency)
        let patch = Circle().fill(RadialGradient(stops: [
            .init(color: yellow, location: 0.45),
            .init(color: solid ? yellow : yellow.opacity(0), location: 1)
        ], center: .center, startRadius: 0, endRadius: span / 2))
        .frame(width: span, height: span)

        return SwiftUI.TimelineView(.animation(paused: !moving)) { clock in
            let fraction = moving ? clock.date.timeIntervalSinceReferenceDate
                .truncatingRemainder(dividingBy: 3.6) / 3.6 : 0.06
            let point = path.trimmedPath(from: 0, to: max(0.0001, fraction)).currentPoint ?? .zero
            patch.offset(x: point.x - span / 2, y: point.y - span / 2)
        }
        .frame(width: size.width, height: size.height, alignment: .topLeading)
        .mask(shape.strokeBorder(lineWidth: 2))
    }
}

/// Reserve the control's icon slot even when the request finishes before the animation starts.
struct KriaActivity: View {
    var size: CGFloat = 18
    var body: some View {
        KriaLoadingGradient()
            .frame(width: size, height: size)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Loading…")
    }
}

extension View {
    /// Attach before an expanding frame so the edge follows the visible media.
    func kriaPreviewLoading(_ active: Bool, radius: CGFloat = 0) -> some View {
        overlay {
            if active {
                KriaLoadingGradient(treatment: .previewEdge(cornerRadius: radius))
            }
        }
    }
}

struct KriaContentSkeleton: View {
    enum Layout {
        case conversation
        case rows
        case gallery
        case tiles(spacing: CGFloat)
        case visuals
    }

    let layout: Layout
    let label: LocalizedStringKey
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        placeholders.hidden()
            .overlay { KriaSkeletonSurface().mask { placeholders } }
            .allowsHitTesting(false)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Text(label))
    }

    @ViewBuilder private var placeholders: some View {
        switch layout {
        case .conversation:
            VStack(alignment: .leading, spacing: 18) {
                RoundedRectangle(cornerRadius: 18)
                    .frame(minHeight: 24, idealHeight: 48, maxHeight: 48)
                    .padding(.leading, 88)
                VStack(alignment: .leading, spacing: 9) {
                    Capsule().frame(height: 12).padding(.trailing, 32)
                    Capsule().frame(height: 12).padding(.trailing, 92)
                }
                RoundedRectangle(cornerRadius: 18)
                    .frame(minHeight: 24, idealHeight: 96, maxHeight: 96)
                    .padding(.trailing, 56)
            }
        case .rows:
            VStack(alignment: .leading, spacing: 18) {
                ForEach(0..<3) { row in
                    HStack(spacing: 12) {
                        RoundedRectangle(cornerRadius: 10).frame(width: 44, height: 44)
                        VStack(alignment: .leading, spacing: 8) {
                            Capsule().frame(height: 12).padding(.trailing, row == 1 ? 68 : 24)
                            Capsule().frame(height: 9).padding(.trailing, row == 1 ? 36 : 92)
                        }
                    }
                }
            }
        case .gallery:
            let count = typeSize.isAccessibilitySize ? 1 : 2
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: count), spacing: 20) {
                ForEach(0..<(count * 2), id: \.self) { _ in
                    VStack(alignment: .leading, spacing: 8) {
                        RoundedRectangle(cornerRadius: 10).aspectRatio(174 / 246, contentMode: .fit)
                        Capsule().frame(height: 12).padding(.trailing, 36)
                    }
                }
            }
        case .visuals:
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 10), count: 3), spacing: 10) {
                ForEach(0..<6) { _ in
                    VStack(spacing: 10) {
                        RoundedRectangle(cornerRadius: 9).frame(height: 76)
                        Capsule().frame(height: 10).padding(.horizontal, 8)
                        Capsule().frame(height: 10).padding(.horizontal, 20)
                    }
                }
            }
        case .tiles(let spacing):
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: spacing), count: 4), spacing: spacing) {
                ForEach(0..<12) { _ in
                    Rectangle().aspectRatio(1, contentMode: .fit)
                }
            }
        }
    }
}

/// Place a single sweep behind the entire grid. Only the empty slots expose this background.
struct KriaSkeletonSurface: View {
    var body: some View {
        KriaColor.fill.overlay { KriaLoadingSweep() }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

struct KriaLoadingSweep: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var phase
    @State private var crossed = false

    var body: some View {
        let moving = phase == .active && !KriaMotion.isReduced(reduceMotion)
        Color.clear
            .overlay {
                if moving {
                    GeometryReader { proxy in
                        LinearGradient(colors: [.clear, KriaColor.paper.opacity(0.76), .clear],
                                       startPoint: .leading, endPoint: .trailing)
                            .frame(width: proxy.size.width * 0.65)
                            .offset(x: proxy.size.width * (crossed ? 1 : -0.65))
                            .animation(crossed ? .linear(duration: 0.58) : nil, value: crossed)
                    }
                }
            }
            .clipped()
            .allowsHitTesting(false)
            .accessibilityHidden(true)
            .task(id: moving) {
                guard moving else { return }
                do {
                    while !Task.isCancelled {
                        crossed = false
                        try await Task.sleep(for: .milliseconds(1670))
                        crossed = true
                        try await Task.sleep(for: .milliseconds(580))
                    }
                } catch { return }
            }
    }
}

/// Keep the reserved space and the actual content in the same layout throughout a reveal.
struct KriaLoadingReveal<Content: View>: View {
    let ready: Bool
    var duration = 0.16
    @ViewBuilder let content: () -> Content
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        content()
            .animation(KriaMotion.isReduced(reduceMotion) ? nil : .easeOut(duration: duration)) {
                $0.opacity(ready ? 1 : 0)
            }
            .accessibilityHidden(!ready)
            .allowsHitTesting(ready)
    }
}

struct KriaWorkStatus: View {
    let title: String
    var progress: Double?
    var thinking = false
    var font: Font = KriaType.body.font
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let reduced = KriaMotion.isReduced(reduceMotion)
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                if progress == nil && !thinking { KriaLoadingGradient().frame(width: 18, height: 18) }
                KriaShimmerText(title, font: font, color: KriaColor.ink,
                                isShimmering: thinking && !reduced)
                    .fixedSize(horizontal: false, vertical: true)
                    .contentTransition(.opacity)
                    .animation(reduced ? nil : .easeOut(duration: 0.18), value: title)
            }
            if let progress {
                KriaProgressTrack(progress: progress)
                    .accessibilityHidden(true)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
    }
}
