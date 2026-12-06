import SwiftUI
import KriaMediaEngine

struct NativeFootagePanel<SourceActions: View>: View {
    @ObservedObject var session: NativeEditorSession
    let selection: EditorSelection
    @ViewBuilder let sourceActions: () -> SourceActions
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var showCrop = false
    @State private var showTrim = false

    var body: some View {
        visualControls
            // Recreate the controls when the inspector follows another item.
            .id(selection)
    }

    /// Crop opens the shared editor; an overlay's or visual's section decides.
    @ViewBuilder private var cropRow: some View {
        let cropped = session.footageCrop(for: selection) != nil
        NativeEditorTile(title: cropped ? String(localized: "Cropped") : String(localized: "Crop"),
                         systemImage: "crop", identifier: "native-editor-footage-crop", isOn: cropped) { showCrop = true }
        .sheet(isPresented: $showCrop) { NativeCropSheet(session: session, selection: selection) }
    }

    /// KRI-1769: Trim opens the clip's Range editor for a placed uploaded video; its length stays the visual's Timing.
    @ViewBuilder private var trimRow: some View {
        if session.isTrimmableFootage(selection) {
            let trimmed = session.isFootageTrimmed(selection)
            NativeEditorTile(title: trimmed ? String(localized: "Trimmed") : String(localized: "Trim"),
                             systemImage: "timeline.selection", identifier: "native-editor-footage-trim", isOn: trimmed,
                             hint: String(localized: "Choose which part of this video plays")) { showTrim = true }
                .disabled(session.footageTrimBlockedReason(for: selection) != nil)
            .sheet(isPresented: $showTrim) { NativeSourceWindowSheet(session: session, selection: selection, title: "Trim video") }
        }
    }

    /// An overlay or visual in the Visuals panel. The phone has no playback-speed path for it, so Speed appears
    /// only where the cloud renderer honours it; a crop or speed saved earlier stays clearable on the phone.
    @ViewBuilder private var visualControls: some View {
        VStack(alignment: .leading, spacing: 12) {
            let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: 8)) : AnyLayout(HStackLayout(spacing: 8))
            layout {
                sourceActions()
                if !session.rendersOnDevice || session.canEdit("visual_source_crop") {
                    cropRow
                } else if session.footageCrop(for: selection) != nil {
                    NativeEditorTile(title: String(localized: "Reset crop"), systemImage: "crop",
                                     identifier: "native-editor-reset-footage-crop") { session.setFootageCrop(selection, crop: nil) }
                }
                trimRow
            }
            if !session.rendersOnDevice {
                let rate = session.footagePlaybackRate(for: selection)
                NativeLabeledSlider(
                    session: session, title: String(localized: "Speed"), accessibilityName: String(localized: "Playback rate"),
                    value: Binding(get: { rate }, set: { session.setFootagePlaybackRate(selection, rate: $0) }),
                    in: EditorLimits.playbackRate, step: 0.05,
                    valueText: String(localized: "\(rate, format: .number.precision(.fractionLength(0...2)))×", comment: "Playback speed multiplier, e.g. 1.5×"),
                    accessibilityValue: String(localized: "\(rate, format: .number.precision(.fractionLength(2)))x", comment: "Playback speed multiplier read by VoiceOver"),
                    identifier: "native-editor-visual-playback-rate"
                )
            } else {
                if abs(session.footagePlaybackRate(for: selection) - 1) > 0.000_001 {
                    Button("Reset speed") { session.setFootagePlaybackRate(selection, rate: 1) }
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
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
    @Environment(\.dismiss) private var dismiss
    @State private var crop: NormalizedSourceRect?

    private var content: some View {
        KriaCropFrameHost(
            load: { await session.cropSourceFrame(for: selection) },
            outputAspect: session.cropOutputAspect,
            crop: Binding(
                get: { crop },
                set: { crop = $0; session.setFootageCrop(selection, crop: $0) }
            ),
            onEditingChanged: { editing in
                if editing { session.beginTransaction() } else { session.endTransaction() }
            }
        )
        .padding(16)
        .background(KriaColor.paper)
        .onAppear { crop = session.footageCrop(for: selection) }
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
