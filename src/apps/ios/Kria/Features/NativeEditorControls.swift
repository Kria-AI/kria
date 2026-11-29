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

    // No `step:` on the slider itself: iOS draws a row of tick marks under a stepped slider. The value is
    // rounded to `step` as it is written instead, so the control behaves the same without the line.
    private var slider: some View {
        let quantized = Binding<Double>(
            get: { value },
            set: { next in value = step.map { (next / $0).rounded() * $0 } ?? next }
        )
        return NativeEditorSlider(session: session, value: quantized, in: range, onEditingChanged: onEditingChanged) { Text(title) }
            .frame(minHeight: 44)
            .accessibilityLabel(accessibilityName)
            .accessibilityValue(accessibilityValue)
            .accessibilityIdentifier(identifier)
    }

    private var inline: some View {
        let readout = Text(valueText).font(KriaFont.body(14)).monospacedDigit().frame(minWidth: 52, alignment: .trailing)
            .accessibilityHidden(true)
        return Group {
            if usesAccessibilityLayout {
                VStack(alignment: .leading, spacing: 4) {
                    Text(title)
                    HStack(spacing: 12) { slider; readout }
                }
            } else {
                HStack(spacing: 12) {
                    Text(title).frame(width: 78, alignment: .leading)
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
                Text(title).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                Spacer(minLength: 8)
                Text(valueText).kriaType(.label).monospacedDigit().foregroundStyle(KriaColor.zinc)
                    .accessibilityHidden(true)
            }
            slider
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
