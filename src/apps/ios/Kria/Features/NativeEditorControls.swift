import SwiftUI

/// A tool tile for editor bottom panels: icon over label on a fill, selectionSoft while `isOn`.
/// Disabled follows the environment (`.disabled(_:)` on the tile or any ancestor).
struct NativeEditorTile: View {
    let title: String
    let systemImage: String
    let identifier: String
    var accessibilityLabel: String?
    var isOn = false
    var hint = ""
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 6) {
                Image(systemName: systemImage).font(.system(size: 20, weight: .regular))
                Text(title).kriaType(.label).lineLimit(2).minimumScaleFactor(0.8).multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity, minHeight: 76)
            .padding(.horizontal, 6)
            .contentShape(RoundedRectangle(cornerRadius: 14))
        }
        .buttonStyle(NativeEditorTileStyle(isOn: isOn))
        .accessibilityLabel(accessibilityLabel ?? title)
        .accessibilityHint(hint)
        .accessibilityAddTraits(isOn ? .isSelected : [])
        .accessibilityIdentifier(identifier)
    }
}

private struct NativeEditorTileStyle: ButtonStyle {
    let isOn: Bool
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(isEnabled ? KriaColor.ink : KriaColor.zinc)
            .background(fill(pressed: configuration.isPressed), in: RoundedRectangle(cornerRadius: 14))
    }

    private func fill(pressed: Bool) -> Color {
        if isOn { return KriaColor.selectionSoft }
        return isEnabled && pressed ? KriaColor.fillPressed : KriaColor.fill
    }
}

/// Lays tiles out in `columns` equal columns. Accessibility text sizes fall to one column so labels keep their width.
struct NativeEditorTileGrid<Content: View>: View {
    var columns = 4
    @ViewBuilder let content: () -> Content
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        let count = dynamicTypeSize.isAccessibilitySize ? 1 : max(1, columns)
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: count), spacing: 8) {
            content()
        }
    }
}

/// A slider with its title and readout. The identifier, label and value sit on the slider itself, so a test reads
/// `app.sliders[identifier].value`; the readout is hidden from VoiceOver because the slider already speaks it.
struct NativeLabeledSlider<Session: NativeTransactionControlling>: View {
    enum Layout {
        /// Title, slider and readout on one line; the title stacks above them when `usesAccessibilityLayout`.
        case inline
        /// Title left and readout right on one line, the slider below.
        case stacked
    }

    @ObservedObject var session: Session
    let title: String
    let accessibilityName: String
    @Binding private var value: Double
    let range: ClosedRange<Double>
    let step: Double?
    let valueText: String
    let accessibilityValue: String
    let identifier: String
    let layout: Layout
    let usesAccessibilityLayout: Bool
    let onEditingChanged: ((Bool) -> Void)?

    init(
        session: Session, title: String, accessibilityName: String, value: Binding<Double>, in range: ClosedRange<Double>,
        step: Double? = nil, valueText: String, accessibilityValue: String, identifier: String,
        layout: Layout = .stacked, usesAccessibilityLayout: Bool = false, onEditingChanged: ((Bool) -> Void)? = nil
    ) {
        self.session = session
        self.title = title
        self.accessibilityName = accessibilityName
        self._value = value
        self.range = range
        self.step = step
        self.valueText = valueText
        self.accessibilityValue = accessibilityValue
        self.identifier = identifier
        self.layout = layout
        self.usesAccessibilityLayout = usesAccessibilityLayout
        self.onEditingChanged = onEditingChanged
    }

    var body: some View {
        switch layout {
        case .inline: inline
        case .stacked: stacked
        }
    }

    // The value is rounded to `step` as it is written, so a stepped slider draws no row of tick marks.
    private var slider: some View {
        NativeTouchSlider(
            session: session, value: $value, range: range, step: step, accessibilityName: accessibilityName,
            accessibilityValue: accessibilityValue, identifier: identifier, onEditingChanged: onEditingChanged
        )
        .frame(maxWidth: .infinity, minHeight: 44)
    }

    private var inline: some View {
        let readout = Text(valueText).font(KriaFont.body(14)).monospacedDigit().frame(minWidth: 52, alignment: .trailing)
            .accessibilityHidden(true)
        return Group {
            if usesAccessibilityLayout {
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).accessibilityHidden(true)
                    HStack(spacing: 12) { slider; readout }
                }
            } else {
                HStack(spacing: 12) {
                    Text(title).frame(width: 78, alignment: .leading).accessibilityHidden(true)
                    slider
                    readout
                }
            }
        }
        .frame(minHeight: 44)
    }

    private var stacked: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(title).kriaType(.label).foregroundStyle(KriaColor.mutedInk).accessibilityHidden(true)
                Spacer(minLength: 8)
                Text(valueText).kriaType(.label).monospacedDigit().foregroundStyle(KriaColor.zinc)
                    .accessibilityHidden(true)
            }
            slider
        }
    }
}

/// A system slider laid out as a full 44 pt row. SwiftUI's own `Slider` reports a 31 pt accessibility frame whatever
/// frame it sits in, which is the touch target VoiceOver and UI tests see. The one UIKit element carries the label,
/// value and identifier.
private struct NativeTouchSlider<Session: NativeTransactionControlling>: UIViewRepresentable {
    let session: Session
    @Binding var value: Double
    let range: ClosedRange<Double>
    let step: Double?
    let accessibilityName: String
    let accessibilityValue: String
    let identifier: String
    let onEditingChanged: ((Bool) -> Void)?

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> UISlider {
        let slider = UISlider()
        slider.addTarget(context.coordinator, action: #selector(Coordinator.begin), for: .touchDown)
        slider.addTarget(context.coordinator, action: #selector(Coordinator.changed(_:)), for: .valueChanged)
        slider.addTarget(context.coordinator, action: #selector(Coordinator.end), for: [.touchUpInside, .touchUpOutside, .touchCancel])
        return slider
    }

    func updateUIView(_ slider: UISlider, context: Context) {
        context.coordinator.parent = self
        slider.minimumValue = Float(range.lowerBound)
        slider.maximumValue = Float(range.upperBound)
        if !slider.isTracking { slider.value = Float(value) }
        slider.isEnabled = context.environment.isEnabled
        slider.accessibilityLabel = accessibilityName
        slider.accessibilityValue = accessibilityValue
        slider.accessibilityIdentifier = identifier
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: UISlider, context: Context) -> CGSize? {
        CGSize(width: proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? 150, height: 44)
    }

    @MainActor final class Coordinator: NSObject {
        var parent: NativeTouchSlider
        private var editing = false
        init(_ parent: NativeTouchSlider) { self.parent = parent }

        @objc func begin() {
            editing = true
            parent.session.beginTransaction()
            parent.onEditingChanged?(true)
        }

        @objc func changed(_ sender: UISlider) {
            // VoiceOver adjusts without a touch: that change is its own one-step transaction.
            let single = !editing
            if single { parent.session.beginTransaction() }
            var next = Double(sender.value)
            if let step = parent.step { next = (next / step).rounded() * step }
            next = min(parent.range.upperBound, max(parent.range.lowerBound, next))
            sender.value = Float(next)
            parent.value = next
            if single { parent.session.endTransaction() }
        }

        @objc func end() {
            editing = false
            parent.session.endTransaction()
            parent.onEditingChanged?(false)
        }
    }
}

#if DEBUG
@MainActor private final class NativeEditorControlsPreviewSession: NativeTransactionControlling {
    func beginTransaction() {}
    func endTransaction() {}
}

private struct NativeEditorControlsPreview: View {
    @StateObject private var session = NativeEditorControlsPreviewSession()
    @State private var rotation = 0.0
    @State private var bend = 20.0
    @State private var chosen = "left"

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            NativeEditorTileGrid(columns: 4) {
                NativeEditorTile(title: "a", systemImage: "align.horizontal.left", identifier: "preview-left", isOn: chosen == "left") { chosen = "left" }
                NativeEditorTile(title: "b", systemImage: "align.horizontal.center", identifier: "preview-center", isOn: chosen == "center") { chosen = "center" }
                NativeEditorTile(title: "c", systemImage: "plus.square.on.square", identifier: "preview-duplicate") {}
                NativeEditorTile(title: "d", systemImage: "scissors", identifier: "preview-split") {}.disabled(true)
            }
            NativeLabeledSlider(
                session: session, title: "Rotation", accessibilityName: "Rotation", value: $rotation, in: -180...180, step: 1,
                valueText: "\(Int(rotation))°", accessibilityValue: "\(Int(rotation)) degrees", identifier: "preview-rotation"
            )
            NativeLabeledSlider(
                session: session, title: "Bend", accessibilityName: "Bend", value: $bend, in: -100...100, step: 1,
                valueText: "\(Int(bend))", accessibilityValue: "\(Int(bend))", identifier: "preview-bend", layout: .inline
            )
        }
        .padding(16)
    }
}

#Preview { NativeEditorControlsPreview() }
#endif

/// A capsule choice or action in a panel: fill, `selectionSoft` while it is the current value.
struct NativeEditorChip: View {
    let title: String
    var isOn = false
    let identifier: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title).kriaType(.label).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 14)
                .frame(minHeight: 44)
                .contentShape(Capsule())
        }
        .buttonStyle(NativeEditorChipStyle(isOn: isOn))
        .accessibilityAddTraits(isOn ? .isSelected : [])
        .accessibilityIdentifier(identifier)
    }
}

private struct NativeEditorChipStyle: ButtonStyle {
    let isOn: Bool
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(isEnabled ? KriaColor.ink : KriaColor.zinc)
            .background(isOn ? KriaColor.selectionSoft : (isEnabled && configuration.isPressed ? KriaColor.fillPressed : KriaColor.fill), in: Capsule())
    }
}

/// A destination in an inspector. Selections use tiles or segments, while a destination keeps its chevron.
struct NativeEditorDestinationRow: View {
    let title: String
    var detail: String = ""
    let identifier: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Text(title).kriaType(.button)
                Spacer()
                if !detail.isEmpty { Text(detail).kriaType(.label).foregroundStyle(KriaColor.mutedInk) }
                Image(systemName: "chevron.forward").font(.footnote.weight(.semibold)).foregroundStyle(KriaColor.mutedInk)
            }
            .padding(.horizontal, 12).frame(minHeight: 44)
            .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 10))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title).accessibilityValue(detail)
        .accessibilityIdentifier(identifier)
    }
}
