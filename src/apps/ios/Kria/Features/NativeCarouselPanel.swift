import SwiftUI

/// The selected carousel moment, opened from the timeline: where in the video it sits. Its span is the timeline bar's.
/// Identifiers: `native-editor-carousel-panel` / `-done` (from the lane panel's title), `native-editor-selected-carousel-position`,
/// `native-editor-selected-carousel-remove`.
struct NativeCarouselPanel: View {
    @Environment(\.nativeEditorPanelLifecycle) private var panelLifecycle
    @State private var lifecycleOwner = UUID()
    enum Tab: String { case carousel = "Carousel" }

    @ObservedObject var session: NativeEditorSession
    let onDone: () -> Void
    @State private var tab = Tab.carousel

    private var editable: Bool {
        nativeEditorEditable(session, keys: ["carousel", "carousel_moment"], fallback: session.canEdit(.carouselMoment))
    }

    private var position: Binding<String> {
        Binding(
            get: { session.document.carouselMoment?["position"]?.stringValue ?? "middle" },
            set: { next in
                guard next != session.document.carouselMoment?["position"]?.stringValue else { return }
                session.setCarouselMomentPosition(next)
            }
        )
    }

    var body: some View {
        NativeEditorLanePanel(
            title: "Carousel", tabs: [Tab](), tab: $tab, onDone: { session.endTransaction(); onDone() },
            heading: String(localized: "Carousel"),
            onDelete: editable ? { session.removeCarouselMoment() } : nil,
            removeLabel: String(localized: "Remove carousel moment"), removeID: "native-editor-selected-carousel-remove"
        ) {
            KriaSegmentedControl(
                options: [
                    (label: String(localized: "Intro", comment: "Carousel moment position"), value: "intro"),
                    (label: String(localized: "Middle", comment: "Carousel moment position"), value: "middle"),
                    (label: String(localized: "Outro", comment: "Carousel moment position"), value: "outro"),
                ],
                selection: position, fillsWidth: true
            )
            .accessibilityLabel("Position")
            .accessibilityIdentifier("native-editor-selected-carousel-position")
            .disabled(!editable)
        }
        // The moment left the edit (Undo, Remove): nothing to edit here any more.
        .onChange(of: session.document.carouselMoment == nil) { _, gone in if gone { onDone() } }
        .onAppear {
            panelLifecycle?.register(owner: lifecycleOwner) { session.endTransaction() }
            if session.document.carouselMoment == nil { onDone() }
        }
        .onDisappear { panelLifecycle?.unregister(owner: lifecycleOwner); session.endTransaction() }
    }
}
