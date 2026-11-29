import AVKit
import KriaMediaEngine
import SwiftUI

struct NativeMontageLayoutPreview {
    let baseline: EditorDocument
    let candidate: NativeMontageLayoutCandidate
    let composition: LivePreviewComposition
}

#if DEBUG
/// Test-only evidence from the same AVPlayer that renders the advisory composition.
/// It is deliberately a small state model instead of separate booleans, so a test can
/// prove both the clock advance and the contact-sheet transition without changing the edit.
private struct NativeMontagePreviewPlaybackState {
    enum Phase: String { case layout, contactSheet, reveal }

    private(set) var timeS = 0.0
    private(set) var observed: [Phase] = []
    private(set) var replaySeekS: Double?

    mutating func observe(timeS: Double, proposal: NativeMontageLayoutProposal) {
        self.timeS = timeS
        let phase: Phase
        if proposal.layout == .contactSheetReveal {
            phase = timeS - proposal.startS >= proposal.durationS * (2.0 / 3.0) ? .reveal : .contactSheet
        } else {
            phase = .layout
        }
        if observed.last != phase { observed.append(phase) }
    }

    var accessibilityValue: String {
        var values = ["time_s=\(String(format: "%.3f", timeS))", "phases=\(observed.map(\.rawValue).joined(separator: ","))"]
        if let replaySeekS { values.append("replay_seek_s=\(String(format: "%.3f", replaySeekS))") }
        return values.joined(separator: ";")
    }

    mutating func recordReplaySeek(_ timeS: Double) { replaySeekS = timeS }
}
#endif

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
    @State private var isPlaying = false
    @State private var reachedEnd = false
    @State private var endObserver: NSObjectProtocol?
#if DEBUG
    @State private var playbackState = NativeMontagePreviewPlaybackState()
    @State private var playbackObserver: Any?
#endif

    var body: some View {
        NavigationStack {
            VStack(spacing: 16) {
                Text("Preview suggestion").kriaType(.heading)
                let start = nativeTimecode(proposal.startS, padMinutes: false)
                let end = nativeTimecode(proposal.startS + proposal.durationS, padMinutes: false)
                Text("\(start) to \(end)")
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("native-montage-preview-range")
                ZStack {
                    Color.black
                    if let player {
                        SlidePostVideoSurface(player: player, gravity: .resizeAspect)
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel("Preview suggestion")
                            .accessibilityIdentifier("native-montage-preview-video")
                    } else if failure == nil {
                        ProgressView().tint(.white)
                    }
                }
                .aspectRatio(9.0 / 16.0, contentMode: .fit)
                .frame(maxHeight: 400)
                .clipShape(RoundedRectangle(cornerRadius: 20))
#if DEBUG
                .overlay(alignment: .topLeading) {
                    Color.clear
                        .frame(width: 1, height: 1)
                        .accessibilityElement()
                        .accessibilityIdentifier("native-montage-preview-playback")
                        .accessibilityValue(playbackState.accessibilityValue)
                }
#endif
                Button(action: togglePlayback) {
                    Label(isPlaying ? String(localized: "Pause preview") : reachedEnd ? String(localized: "Replay") : String(localized: "Play preview"),
                          systemImage: isPlaying ? "pause.fill" : "play.fill")
                }
                .buttonStyle(KriaButtonStyle(role: .secondary, fullWidth: true))
                .disabled(player == nil || failure != nil)
                .accessibilityIdentifier("native-montage-preview-playback-toggle")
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
                installEndObserver(on: playback)
#if DEBUG
                installPlaybackObserver(on: playback)
#endif
                playback.playImmediately(atRate: previewPlaybackRate)
                isPlaying = true
                reachedEnd = false
            } catch is CancellationError {
                return
            } catch {
                failure = String(localized: "This suggestion could not be previewed. Your edit is unchanged.")
            }
        }
        .onDisappear {
            player?.pause()
            removeEndObserver()
#if DEBUG
            removePlaybackObserver()
#endif
            player = nil
        }
    }

    private var previewPlaybackRate: Float {
#if DEBUG
        if let raw = ProcessInfo.processInfo.environment["UI_TEST_MONTAGE_PREVIEW_PLAYBACK_RATE"],
           let value = Float(raw), value > 0, value <= 1 {
            return value
        }
#endif
        return 1
    }

    private func togglePlayback() {
        guard let player else { return }
        if isPlaying {
            player.pause()
            isPlaying = false
            return
        }
        let end = proposal.startS + proposal.durationS
        if player.currentTime().seconds >= end - 1.0 / 60.0 {
            Task { @MainActor in
                await player.seek(to: CMTime(seconds: proposal.startS, preferredTimescale: 60_000),
                                  toleranceBefore: .zero, toleranceAfter: .zero)
                guard self.player === player else { return }
#if DEBUG
                playbackState.recordReplaySeek(player.currentTime().seconds)
#endif
                player.playImmediately(atRate: previewPlaybackRate)
                isPlaying = true
                reachedEnd = false
            }
            return
        }
        player.playImmediately(atRate: previewPlaybackRate)
        isPlaying = true
        reachedEnd = false
    }

    private func installEndObserver(on player: AVPlayer) {
        removeEndObserver()
        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime, object: player.currentItem, queue: .main
        ) { _ in
            Task { @MainActor in
                isPlaying = false
                reachedEnd = true
            }
        }
    }

    private func removeEndObserver() {
        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        endObserver = nil
    }

#if DEBUG
    private func installPlaybackObserver(on player: AVPlayer) {
        removePlaybackObserver()
        playbackState.observe(timeS: proposal.startS, proposal: proposal)
        playbackObserver = player.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 1.0 / 30.0, preferredTimescale: 600), queue: .main
        ) { time in
            Task { @MainActor in
                playbackState.observe(timeS: time.seconds, proposal: proposal)
            }
        }
    }

    private func removePlaybackObserver() {
        if let playbackObserver, let player { player.removeTimeObserver(playbackObserver) }
        playbackObserver = nil
    }
#endif
}
