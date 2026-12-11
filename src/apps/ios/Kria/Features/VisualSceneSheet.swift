import AVKit
import KriaMediaEngine
import SwiftUI

enum ScenePreviewError: Error { case occupied }

struct NativeScenePreview {
    let baseline: EditorDocument
    let scope: String
    let card: EditorTimedEffect
    let composition: LivePreviewComposition
    let start: Double
    let end: Double
}

struct VisualSceneSheet: View {
    struct Target: Identifiable {
        let id = UUID()
        let threadID: UUID
        let itemID: String
        let scope: String
        let assetID: String?
        let account: String?
        let start: Double

        @MainActor var recoveryKey: String? {
            guard let account else { return nil }
            return "visual-scene." + GeneratedMediaDraft.digest(account + "/" + scope)
        }
    }

    private enum Phase: Equatable {
        case prompt
        case generating(ScenePreviewRequest)
        case interrupted(ScenePreviewRequest)
        case loading(String)
        case reviewing(String)
        case unavailable(String, retryable: Bool)
    }

    @ObservedObject var session: NativeEditorSession
    let target: Target
    let placed: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var phase: Phase = .prompt
    @State private var prompt = ""
    @State private var message: String?
    @State private var preview: NativeScenePreview?
    @State private var player: AVPlayer?
    @State private var time = 0.0
    @State private var opened = false
    @FocusState private var focused: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 16) {
                switch phase {
                case .prompt:
                    TextField("Describe your animation", text: $prompt, axis: .vertical)
                        .lineLimit(3...8)
                        .focused($focused)
                        .padding(14)
                        .background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 16))
                        .accessibilityIdentifier("visuals-scene-prompt")
                        .onChange(of: prompt) { _, value in
                            if ScenePickDraft.length(value) > ScenePickDraft.maxPromptLength { prompt = ScenePickDraft.capped(value) }
                        }
                    if ScenePickDraft.length(prompt) >= 400 {
                        Text(verbatim: "\(ScenePickDraft.length(prompt))/\(ScenePickDraft.maxPromptLength)").kriaType(.caption).frame(maxWidth: .infinity, alignment: .trailing)
                    }
                    Button("Generate") { generate() }
                        .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                        .disabled(prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        .accessibilityIdentifier("visuals-scene-generate")
                case .generating:
                    KriaWorkStatus(title: String(localized: "Making your animation…"))
                case .interrupted(let request):
                    Button("Retry") { phase = .generating(request) }
                        .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                case .loading:
                    KriaWorkStatus(title: String(localized: "Opening visual…"))
                case .reviewing(let id), .unavailable(let id, _):
                    if let player {
                        VideoPlayer(player: player)
                            .aspectRatio(9.0 / 16.0, contentMode: .fit)
                            .clipShape(RoundedRectangle(cornerRadius: 16))
                            .accessibilityIdentifier("visuals-scene-video")
                    } else if let message {
                        RoundedRectangle(cornerRadius: 16)
                            .fill(KriaColor.softZinc)
                            .aspectRatio(9.0 / 16.0, contentMode: .fit)
                            .overlay { KriaInlineFailure(text: message).padding() }
                    }
                    Text(NativeSfxFormat.clock(time)).monospacedDigit()
                    Slider(value: $time, in: 0...max(session.duration, 0.01)) { editing in
                        if editing { player?.pause(); preview = nil }
                        else { phase = .loading(id) }
                    }
                    .accessibilityLabel("Start time")
                    if let preview {
                        Button("Add to video") { add(preview) }
                            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                            .accessibilityIdentifier("visuals-scene-add")
                    } else if case .unavailable(_, true) = phase {
                        Button("Retry") { phase = .loading(id) }.buttonStyle(.kriaSecondary)
                    }
                }
                if let message, !showsPreviewError { KriaInlineFailure(text: message) }
                Spacer(minLength: 0)
            }
            .padding(20)
            .background(KriaColor.paper)
            .navigationTitle("Animated scene")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
        .onAppear {
            guard !opened else { return }
            opened = true
            time = target.start
            if let asset = target.assetID { phase = .loading(asset) }
            else if let key = target.recoveryKey, let data = UserDefaults.standard.data(forKey: key),
                    let request = try? JSONDecoder().decode(ScenePreviewRequest.self, from: data) {
                prompt = request.prompt
                phase = .generating(request)
            } else { focused = true }
        }
        .onDisappear { player?.pause() }
        .onChange(of: session.overlayPlanScope) { _, scope in if scope != target.scope { dismiss() } }
        .task(id: phase) {
            switch phase {
            case .generating(let request): await make(request)
            case .loading(let id): await load(id)
            default: break
            }
        }
    }

    private var showsPreviewError: Bool {
        if case .unavailable = phase { return true }
        return false
    }

    private func generate() {
        focused = false
        let request = ScenePreviewRequest(itemID: target.itemID, clientEventID: UUID(),
                                          prompt: prompt.trimmingCharacters(in: .whitespacesAndNewlines))
        if let key = target.recoveryKey { UserDefaults.standard.set(try? JSONEncoder().encode(request), forKey: key) }
        phase = .generating(request)
    }

    private func make(_ request: ScenePreviewRequest) async {
        message = nil
        do {
            guard let api = session.overlayGenerationAPI else { throw APIError.unsupported }
            while !Task.isCancelled, target.scope == session.overlayPlanScope {
                let result = try await api.previewScene(threadID: target.threadID, request: request)
                guard !Task.isCancelled, target.scope == session.overlayPlanScope else { return }
                if result.state == .making {
                    try await Task.sleep(for: .seconds(3))
                    continue
                }
                if let key = target.recoveryKey { UserDefaults.standard.removeObject(forKey: key) }
                if result.state == .ready, let id = result.assetID {
                    phase = .loading(id)
                } else {
                    message = result.errorCode == "scene_limit_reached" ? String(localized: "You’ve reached today’s scene limit.") : String(localized: "Couldn’t make this one")
                    phase = .prompt
                }
                return
            }
        } catch {
            guard !Task.isCancelled else { return }
            if GeneratedMediaRequestFailure.isDefiniteRejection(error) {
                if let key = target.recoveryKey { UserDefaults.standard.removeObject(forKey: key) }
                phase = .prompt
            } else { phase = .interrupted(request) }
            message = String(localized: "Couldn’t make this one")
        }
    }

    private func load(_ id: String) async {
        player?.pause()
        player = nil
        preview = nil
        message = nil
        do {
            let asset = try await session.sceneAssetInLibrary(id)
            guard target.scope == session.overlayPlanScope else { throw APIError.conflict }
            let result = try await session.buildScenePreview(asset, at: time)
            let item = result.composition.preview.playerItem
            item.forwardPlaybackEndTime = CMTime(seconds: result.end, preferredTimescale: 60_000)
            let playback = AVPlayer(playerItem: item)
            guard await playback.seek(to: CMTime(seconds: result.start, preferredTimescale: 60_000),
                                      toleranceBefore: .zero, toleranceAfter: .zero),
                  item.status != .failed else { throw APIError.invalidResponse }
            try Task.checkCancellation()
            preview = result
            player = playback
            phase = .reviewing(id)
            playback.play()
        } catch {
            guard !Task.isCancelled else { return }
            message = error is ScenePreviewError ? String(localized: "Choose a time with room for the whole animation.") : String(localized: "Couldn’t open this visual. Try again.")
            phase = .unavailable(id, retryable: !(error is ScenePreviewError))
        }
    }

    private func add(_ result: NativeScenePreview) {
        do {
            try session.addScenePreview(result)
            player?.pause()
            placed()
        } catch {
            message = String(localized: "This visual has changed.")
        }
    }
}
