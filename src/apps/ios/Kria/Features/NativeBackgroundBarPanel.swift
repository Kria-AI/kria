import KriaMediaEngine
import SwiftUI

/// One Talk-to-camera background bar, opened from the BACKGROUND lane. A photo or video bar offers Crop and Replace (each its own
/// screen, a sheet: a lane panel has no navigation stack) and the header's trash; a colour bar offers the colours. Its span is
/// the timeline bar's to edit.
/// Identifiers: `native-editor-bar-panel` / `-done` (from the lane panel's title), `native-editor-selected-background-crop`,
/// `-replace`, `-remove` and `-color-<id>`, `native-editor-background-screen-done` (the sheet's Done).
struct NativeBackgroundBarPanel: View {
    @Environment(\.nativeEditorPanelLifecycle) private var panelLifecycle
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var lifecycleOwner = UUID()
    enum Tab: String { case bar = "Bar" }
    private enum Screen: String, Identifiable { case crop, replace; var id: String { rawValue } }

    @ObservedObject var session: NativeEditorSession
    let barID: String
    let onDone: () -> Void
    @State private var tab = Tab.bar
    @State private var screen: Screen?

    private var exists: Bool { session.backgroundBarExists(id: barID) }
    /// A trim or move of the bar is in flight: the bar may briefly leave the document, and the gesture owns the selection.
    private var vanished: Bool { !exists && !session.isTimingGestureActive }
    private var media: (mediaID: String, kind: VisualMediaKind)? { session.backgroundBarMedia(id: barID) }

    private var canRemove: Bool { exists && session.canRemoveBackgroundBar(id: barID) }

    @ViewBuilder private var controls: some View {
        if media != nil {
            mediaActions
        } else if exists, let hex = session.speakerBackgroundColor {
            colourSwatches(current: hex)
        }
    }

    var body: some View {
        let onDelete: (() -> Void)? = canRemove ? { remove() } : nil
        NativeEditorLanePanel(
            title: "Bar", tabs: [Tab](), tab: $tab, onDone: { session.endTransaction(); onDone() },
            heading: String(localized: "Background"), onDelete: onDelete,
            removeLabel: String(localized: "Remove"), removeID: "native-editor-selected-background-remove"
        ) {
            controls
        }
        // The bar left the edit (undo, another gesture): there is nothing to edit here any more.
        .onChange(of: vanished) { _, gone in if gone { screen = nil; onDone() } }
        .onAppear {
            panelLifecycle?.register(owner: lifecycleOwner) { session.endTransaction() }
            if vanished { onDone() }
        }
        .onDisappear { panelLifecycle?.unregister(owner: lifecycleOwner); session.endTransaction() }
        .sheet(item: $screen) { screen in sheet(for: screen) }
    }

    private func remove() {
        guard session.removeSpeakerBackgroundBar(id: barID) else { return }
        session.select(nil, seekToStart: false)
    }

    private var mediaActions: some View {
        NativeEditorTileGrid(columns: 2) {
            if session.canEditSpeakerBackgroundFocus || session.speakerBackgroundFocus(barID: barID) != nil {
                NativeEditorTile(title: String(localized: "Crop"), systemImage: "crop", identifier: "native-editor-selected-background-crop") {
                    screen = .crop
                }
            }
            NativeEditorTile(
                title: String(localized: "Replace"), systemImage: "arrow.triangle.2.circlepath", identifier: "native-editor-selected-background-replace"
            ) { screen = .replace }
            .disabled(!session.canReplaceBackgroundBar(id: barID))
        }
    }

    private func colourSwatches(current: String) -> some View {
        HStack(spacing: 6) {
            ForEach(NativeBackgroundPanel.colorSwatches, id: \.id) { swatch in
                let selected = current == swatch.hex
                Button {
                    session.endTransaction()
                    _ = session.setSpeakerBackgroundColor(hex: swatch.hex)
                } label: {
                    Circle()
                        .fill(nativeEditorColor(swatch.hex))
                        .overlay(Circle().stroke(KriaColor.line, lineWidth: 1))
                        .overlay {
                            if selected {
                                Image(systemName: "checkmark").font(.system(size: 11, weight: .bold))
                                    .foregroundStyle(.white).frame(width: 20, height: 20).background(KriaColor.ink, in: Circle())
                            }
                        }
                        .frame(width: 32, height: 32)
                        .padding(6)
                        .background(selected ? KriaColor.sage : .clear, in: Circle())
                        .frame(width: 44, height: 44)
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(swatch.name)
                .accessibilityAddTraits(selected ? .isSelected : [])
                .accessibilityIdentifier("native-editor-selected-background-color-" + swatch.id)
            }
            Spacer(minLength: 0)
        }
        .disabled(!session.canEditSpeakerBackgroundColor)
    }

    @ViewBuilder private func sheet(for screen: Screen) -> some View {
        NavigationStack {
            Group {
                switch screen {
                case .crop: NativeBackgroundCropView(session: session, barID: barID)
                case .replace: NativeBackgroundReplaceGrid(session: session, barID: barID)
                }
            }
            .navigationTitle(screen == .crop ? String(localized: "Crop") : String(localized: "Replace"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { self.screen = nil }
                        .accessibilityIdentifier("native-editor-background-screen-done")
                }
            }
        }
        .tint(KriaColor.ink)
        // The sheet is its own presentation; hand it the editor's text size explicitly.
        .environment(\.dynamicTypeSize, dynamicTypeSize)
        .presentationDetents(screen == .crop ? [.large] : [.medium, .large])
        .presentationDragIndicator(.visible)
        .onDisappear { session.endTransaction() }
    }
}
