import SwiftUI
import KriaMediaEngine

struct NativeFootagePanel: View {
    @ObservedObject var session: NativeEditorSession
    let selection: EditorSelection
    @State private var showCrop = false
    @State private var showTrim = false

    var body: some View {
        visualControls
            // Recreate the controls when the inspector follows another item.
            .id(selection)
    }

    /// Crop opens the shared editor; an overlay's or visual's section decides.
    @ViewBuilder private var cropRow: some View {
        Button { showCrop = true } label: {
            HStack {
                Label("Crop…", systemImage: "crop")
                Spacer()
                if session.footageCrop(for: selection) != nil { Text("Cropped").foregroundStyle(.secondary) }
            }
        }
        .accessibilityIdentifier("native-editor-footage-crop")
        .sheet(isPresented: $showCrop) { NativeCropSheet(session: session, selection: selection) }
    }

    /// KRI-1769: Trim opens the clip's Range editor for a placed uploaded video; its length stays the visual's Timing.
    @ViewBuilder private var trimRow: some View {
        if session.isTrimmableFootage(selection) {
            Button { showTrim = true } label: {
                HStack {
                    Label("Trim…", systemImage: "arrow.left.and.right.square")
                    Spacer()
                    if session.isFootageTrimmed(selection) { Text("Trimmed").foregroundStyle(.secondary) }
                }
            }
            .disabled(session.footageTrimBlockedReason(for: selection) != nil)
            .frame(minHeight: 44)
            .accessibilityHint(Text("Choose which part of this video plays"))
            .accessibilityIdentifier("native-editor-footage-trim")
            .sheet(isPresented: $showTrim) { NativeSourceWindowSheet(session: session, selection: selection, title: "Trim video") }
        }
    }

    /// An overlay or visual in the Visuals panel. The phone has no playback-speed path for it, so Speed appears
    /// only where the cloud renderer honours it; a crop or speed saved earlier stays clearable on the phone.
    @ViewBuilder private var visualControls: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !session.rendersOnDevice || session.canEdit("visual_source_crop") {
                cropRow.frame(minHeight: 44)
            } else if session.footageCrop(for: selection) != nil {
                Button("Reset crop") { session.setFootageCrop(selection, crop: nil) }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            }
            trimRow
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
