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
