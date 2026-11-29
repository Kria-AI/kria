import SwiftUI

/// The selected music lane, opened from the timeline: how the track lines up with the cuts, where it starts, and the two levels.
/// Moving the music is the Music start slider; the track itself is chosen in the Sounds tool.
/// Identifiers: `native-editor-music-panel` / `-done` (from the lane panel's title), `native-editor-music-alignment`,
/// `native-editor-selected-music-start`, `native-editor-selected-music-volume`, `native-editor-original-mix`,
/// `native-editor-selected-music-remove`.
struct NativeMusicPanel: View {
    @Environment(\.nativeEditorPanelLifecycle) private var panelLifecycle
    @State private var lifecycleOwner = UUID()
    enum Tab: String { case music = "Music" }

    @ObservedObject var session: NativeEditorSession
    let onDone: () -> Void
    @State private var tab = Tab.music

    private var music: EditorMusic? { session.document.music }

    private var alignment: Binding<String> {
        Binding(
            get: {
                let stored = music?.alignment ?? ""
                return NativeEditorWireContract.musicAlignments.contains(stored) ? stored : "preserve_cuts"
            },
            set: { session.setMusicWindow(alignment: $0) }
        )
    }

    private var start: Binding<Double> {
        Binding(get: { music?.startS ?? 0 }, set: { session.setMusicWindow(startS: $0) })
    }

    // `mix.music_level` is the field `setMusicVolume` writes. The draft is only a fallback: it is empty for a track id that is not a UUID.
    private var musicLevel: Binding<Double> {
        Binding(
            get: { session.document.mix["music_level"]?.numberValue ?? session.draft.music?.volume ?? 1 },
            set: { session.setMusicVolume($0) }
        )
    }

    private var title: String {
        music?.raw["title"]?.stringValue ?? session.draft.music?.title ?? String(localized: "Music")
    }

    private var clipsLevel: Binding<Double> {
        Binding(get: { session.document.mix["original_level"]?.numberValue ?? 1 }, set: { session.setOriginalMixLevel($0) })
    }

    private func percent(_ value: Double) -> String { String(localized: "\(Int((value * 100).rounded()))%") }

    var body: some View {
        NativeEditorLanePanel(
            title: "Music", tabs: [Tab](), tab: $tab, onDone: { session.endTransaction(); onDone() },
            heading: title,
            onDelete: session.canEdit(.music) ? { session.removeMusic() } : nil,
            removeLabel: String(localized: "Remove music"), removeID: "native-editor-selected-music-remove"
        ) {
            VStack(alignment: .leading, spacing: 12) {
                KriaSegmentedControl(
                    options: NativeEditorWireContract.musicAlignments.map { (label: nativeEditorWireLabel($0), value: $0) },
                    selection: alignment, fillsWidth: true
                )
                .accessibilityLabel("Alignment")
                .accessibilityIdentifier("native-editor-music-alignment")
                .disabled(!session.canEdit(.music))
                NativeLabeledSlider(
                    session: session, title: String(localized: "Music start"), accessibilityName: String(localized: "Music start"),
                    value: start, in: 0...max(session.duration, 0.1), step: 0.1,
                    valueText: nativeTimecode(start.wrappedValue), accessibilityValue: nativeTimecode(start.wrappedValue),
                    identifier: "native-editor-selected-music-start"
                )
                .disabled(!session.canEdit(.music))
                NativeLabeledSlider(
                    session: session, title: String(localized: "Music"), accessibilityName: String(localized: "Music volume"),
                    value: musicLevel, in: 0...1, step: 0.01,
                    valueText: percent(musicLevel.wrappedValue), accessibilityValue: percent(musicLevel.wrappedValue),
                    identifier: "native-editor-selected-music-volume"
                )
                .disabled(!session.canEditMix)
                NativeLabeledSlider(
                    session: session, title: String(localized: "Your clips’ sound"), accessibilityName: String(localized: "Original audio level"),
                    value: clipsLevel, in: 0...1, step: 0.01,
                    valueText: percent(clipsLevel.wrappedValue), accessibilityValue: percent(clipsLevel.wrappedValue),
                    identifier: "native-editor-original-mix"
                )
                .disabled(!session.canEditMix)
                if !session.canEditMix {
                    Label("Music level is locked for this render.", systemImage: "lock")
                        .font(KriaFont.body(13)).foregroundStyle(KriaColor.mutedInk)
                }
            }
        }
        // The music left the edit (Undo, Remove): nothing to edit here any more.
        .onChange(of: music == nil) { _, gone in if gone { onDone() } }
        .onAppear {
            panelLifecycle?.register(owner: lifecycleOwner) { session.endTransaction() }
            if music == nil { onDone() }
        }
        .onDisappear { panelLifecycle?.unregister(owner: lifecycleOwner); session.endTransaction() }
    }
}
