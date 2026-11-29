import SwiftUI

/// The footage's own ("original" / camera) sound in the Sounds tab: one level for the whole video.
///
/// A creator-song video plays the song alone by default, which makes a take's own audio impossible to
/// check while debugging a lip-sync cut. This row turns the camera audio up (it then plays WITH the song,
/// each at its own level) or back down to 0. It edits `mix.original_level` in the editor document, so Undo,
/// Save and the live preview behave like every other Sounds control, and it is gated by the server's
/// `original_audio` capability (phone-rendered guided edits), so it never shows where the render would ignore it.
struct NativeEditorOriginalAudioRow: View {
    @ObservedObject var session: NativeEditorSession

    private var levelBinding: Binding<Double> {
        Binding(get: { session.originalAudioLevel }, set: { session.setOriginalAudioLevel($0) })
    }

    var body: some View {
        let percent = Int((session.originalAudioLevel * 100).rounded())
        VStack(alignment: .leading, spacing: 8) {
            NativeLabeledSlider(
                session: session, title: String(localized: "Original audio"), accessibilityName: String(localized: "Original audio volume"),
                value: levelBinding, in: 0...1, step: 0.01, valueText: "\(percent)%", accessibilityValue: "\(percent)%",
                identifier: "native-editor-original-audio-volume"
            )
            .disabled(!session.canEditOriginalAudio)
            if !session.canEditOriginalAudio {
                Label("Original audio can't be changed for this edit.", systemImage: "lock")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("native-editor-original-audio-note")
            }
        }
    }
}

/// The per-clip audio switch shown in the clip inspectors: on = this clip's own sound is heard.
struct NativeClipAudioSection: View {
    let clipID: String
    @ObservedObject var session: NativeEditorSession

    var body: some View {
        let isOn = session.isClipAudioOn(clipID: clipID)
        Section("Clip audio") {
            Button { session.toggleClipAudio(clipID: clipID) } label: {
                Label(isOn ? String(localized: "Original audio on") : String(localized: "Original audio off"), systemImage: isOn ? "speaker.wave.2" : "speaker.slash")
                    .frame(minHeight: 44, alignment: .leading)
            }
            .disabled(!session.canEditClipAudio || !session.canEditOriginalAudio)
            .accessibilityIdentifier("native-editor-clip-audio-toggle")
            .accessibilityValue(isOn ? String(localized: "On") : String(localized: "Off"))
            if session.selection?.id == clipID, session.canEditTimeline {
                NativeEditorSlider(session: session, value: Binding(
                    get: { session.selectedClipSourceVolume },
                    set: { session.setSelectedClipSourceVolume($0) }
                ), in: 0...2, step: 0.05) { Text("Source volume") }
                .disabled(!isOn)
                .accessibilityIdentifier("native-editor-clip-source-volume")
                .accessibilityValue(String(localized: "\(Int((session.selectedClipSourceVolume * 100).rounded())) percent"))
            }
            if session.canEditClipAudio, session.originalAudioLevel <= 0 {
                Text("Original audio is off for the whole video. Turning this clip on also turns the others off, so you hear just this one.")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
            }
            if !session.canEditClipAudio {
                Text("Per-clip audio isn't available for this edit.")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
            }
        }
    }
}
