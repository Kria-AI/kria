import AVKit
import KriaMediaEngine
import SwiftUI

struct NativeMontageLayoutPreview {
    let baseline: EditorDocument
    let candidate: NativeMontageLayoutCandidate
    let composition: LivePreviewComposition
}

extension EditorSplitScreenSection {
    var isCreativeMontageWindow: Bool { presentation != nil || id.hasPrefix("montage-layout-") }
}

extension NativeMontageLayoutProposal {
    var previewTitle: String {
        switch layout {
        case .postcards: String(localized: "Postcards")
        case .threeWaySplit: String(localized: "Three-way split")
        case .contactSheetReveal: String(localized: "Contact sheet reveal")
        }
    }
}

struct NativeMontageLayoutPreviewSheet: View {
    let proposal: NativeMontageLayoutProposal
    @ObservedObject var session: NativeEditorSession
    @Environment(\.dismiss) private var dismiss
    @State private var preview: NativeMontageLayoutPreview?
    @State private var player: AVPlayer?
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            VStack(spacing: 16) {
                Text("Preview suggestion").kriaType(.heading)
                Text("\(NativeSfxFormat.clock(proposal.startS)) to \(NativeSfxFormat.clock(proposal.startS + proposal.durationS))")
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("native-montage-preview-range")
                ZStack {
                    Color.black
                    if let player {
                        VideoPlayer(player: player)
                            .accessibilityIdentifier("native-montage-preview-video")
                    } else if failure == nil {
                        ProgressView().tint(.white)
                    }
                }
                .aspectRatio(9.0 / 16.0, contentMode: .fit)
                .frame(maxHeight: 400)
                .clipShape(RoundedRectangle(cornerRadius: 20))
                if let failure {
                    Text(failure).kriaType(.caption).foregroundStyle(KriaColor.failureText)
                        .accessibilityIdentifier("native-montage-preview-error")
                }
                Button("Apply") {
                    guard let preview, session.applyMontageLayout(preview, start: proposal.startS) else {
                        failure = String(localized: "The edit changed. Close this suggestion and try again.")
                        return
                    }
                    dismiss()
                }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                .disabled(preview == nil || failure != nil)
                .accessibilityIdentifier("native-montage-preview-apply")
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(KriaColor.paper)
            .navigationTitle(proposal.previewTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Dismiss") { dismiss() }.accessibilityIdentifier("native-montage-preview-dismiss")
                }
            }
        }
        .task {
            do {
                let result = try await session.buildMontageLayoutPreview(proposal)
                try Task.checkCancellation()
                let item = result.composition.preview.playerItem
                item.forwardPlaybackEndTime = CMTime(seconds: proposal.startS + proposal.durationS, preferredTimescale: 60_000)
                let playback = AVPlayer(playerItem: item)
                await playback.seek(to: CMTime(seconds: proposal.startS, preferredTimescale: 60_000),
                                    toleranceBefore: .zero, toleranceAfter: .zero)
                try Task.checkCancellation()
                preview = result
                player = playback
                playback.play()
            } catch is CancellationError {
                return
            } catch {
                failure = String(localized: "This suggestion could not be previewed. Your edit is unchanged.")
            }
        }
        .onDisappear { player?.pause() }
    }
}
