import SwiftUI
import KriaMediaEngine

struct NativeFootagePanel<DuplicateAction: View, SourceActions: View>: View {
    @ObservedObject var session: NativeEditorSession
    let selection: EditorSelection
    @ViewBuilder let duplicateAction: () -> DuplicateAction
    @ViewBuilder let sourceActions: () -> SourceActions
    @State private var showTrim = false

    private struct CropFrameKey: Hashable { let url: URL?; let time: Double }

    var body: some View {
        visualControls
            // Recreate the controls when the inspector follows another item.
            .id(selection)
            .sheet(isPresented: $showTrim) { NativeSourceWindowSheet(session: session, selection: selection, title: "Trim video") }
    }

    /// KRI-1769: Trim opens the clip's Range editor for a placed uploaded video; its length stays the visual's Timing.
    @ViewBuilder private var trimRow: some View {
        if session.isTrimmableFootage(selection) {
            let trimmed = session.isFootageTrimmed(selection)
            Button { showTrim = true } label: { Label("Trim", systemImage: "scissors") }
                .buttonStyle(.kriaSecondary)
                .accessibilityIdentifier("native-editor-footage-trim")
                .accessibilityValue(trimmed ? String(localized: "Trimmed") : "")
                .accessibilityHint(session.footageTrimBlockedReason(for: selection) ?? String(localized: "Choose which part of this video plays"))
                .disabled(session.footageTrimBlockedReason(for: selection) != nil)
        }
    }

    /// An overlay or visual in the Visuals panel. The phone has no playback-speed path for it, so Speed appears
    /// only where the cloud renderer honours it; a crop or speed saved earlier stays clearable on the phone.
    @ViewBuilder private var visualControls: some View {
        VStack(alignment: .leading, spacing: 12) {
            PlanChipFlow(spacing: 8) { duplicateAction(); trimRow }
            sourceActions()
            if !session.rendersOnDevice || session.canEdit("visual_source_crop") {
                let sourceWindow = session.sourceWindowContext(for: selection)
                VStack(alignment: .leading, spacing: 6) {
                    Text("Crop").kriaType(.label).accessibilityAddTraits(.isHeader)
                    NativeCropSheet(session: session, selection: selection, embedded: true, inline: true)
                        .id(CropFrameKey(url: session.footageSourceURL(for: selection), time: sourceWindow?.window.start ?? 0))
                }
            } else if session.footageCrop(for: selection) != nil {
                NativeEditorChip(title: String(localized: "Reset crop"), identifier: "native-editor-reset-footage-crop") { session.setFootageCrop(selection, crop: nil) }
            }
            let rate = session.footagePlaybackRate(for: selection)
            if !session.rendersOnDevice && session.isTrimmableFootage(selection) {
                NativeLabeledSlider(
                    session: session, title: String(localized: "Speed"), accessibilityName: String(localized: "Playback rate"),
                    value: Binding(get: { rate }, set: { session.setFootagePlaybackRate(selection, rate: $0) }),
                    in: EditorLimits.playbackRate, step: 0.05,
                    valueText: String(localized: "\(rate, format: .number.precision(.fractionLength(0...2)))×", comment: "Playback speed multiplier, e.g. 1.5×"),
                    accessibilityValue: String(localized: "\(rate, format: .number.precision(.fractionLength(2)))x", comment: "Playback speed multiplier read by VoiceOver"),
                    identifier: "native-editor-visual-playback-rate"
                )
            } else if abs(rate - 1) > 0.000_001 {
                NativeEditorChip(title: String(localized: "Reset speed"), identifier: "native-editor-visual-reset-speed") {
                    session.setFootagePlaybackRate(selection, rate: 1)
                }
            }
        }
    }
}

/// The shared Crop editor (KRI-44) for a clip, overlay or visual, writing through `setFootageCrop`.
/// `embedded` = already inside the editor inspector's navigation stack (and its Done button).
struct NativeCropSheet: View {
    @ObservedObject var session: NativeEditorSession
    let selection: EditorSelection
    var embedded = false
    var inline = false
    @Environment(\.dismiss) private var dismiss

    private var content: some View {
        KriaCropFrameHost(
            load: { await session.cropSourceFrame(for: selection) },
            outputAspect: session.cropOutputAspect,
            crop: Binding(
                get: { session.footageCrop(for: selection) },
                set: { session.setFootageCrop(selection, crop: $0) }
            ),
            onEditingChanged: { editing in
                if editing { session.beginTransaction() } else { session.endTransaction() }
            },
            options: KriaCropOptions(canvasHeight: inline ? 180 : nil)
        )
        .padding(inline ? 0 : 16)
        .background(KriaColor.paper)
        .accessibilityIdentifier("native-editor-crop-sheet")
    }

    var body: some View {
        if embedded {
            content
        } else {
            NavigationStack {
                content
                    .navigationTitle("Crop")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button("Done") { dismiss() }.accessibilityIdentifier("native-editor-crop-done")
                        }
                    }
            }
            .tint(KriaColor.ink)
            .presentationDetents([.large])
        }
    }
}
