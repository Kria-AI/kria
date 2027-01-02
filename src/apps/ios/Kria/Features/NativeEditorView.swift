import SwiftUI
import KriaMediaEngine

struct NativeEditorView: View {
    let project: ProjectSummary
    let libraryJobID: UUID?
    let onBack: () -> Void
    private let conversation: (() -> AnyView)?
    private let conversationAcceptedID: UUID?
    /// Changes when the conversation asks to close its sheet (its "Open editor" while this editor is open).
    private let conversationCloseID: UUID?
    private let conversationActivity: NativeEditorAIActivity?
    /// The conversation sheet's height, when the conversation's owner steers it (KRI-1842: it raises the sheet before
    /// the keyboard comes); nil keeps it here.
    private let conversationDetent: Binding<PresentationDetent>?
    /// The chat's scene sets (KRI-1713): a selected card that is a made scene can be changed from here. Nil when the
    /// editor was opened without its chat.
    private let sceneSets: SceneSetCoordinator?
    /// The chat's generated clips. Nil when the editor was opened without its chat; it then reads them itself.
    private let cutaways: CutawayCoordinator?
    @StateObject private var ownCutaways = CutawayCoordinator()
    /// The chat's, when it opened the editor.
    private let chatIdeas: VisualIdeasCoordinator?
    private let chatAsks: VisualAskCoordinator?
    @StateObject private var ownIdeas = VisualIdeasCoordinator()
    @StateObject private var ownAsks = VisualAskCoordinator()
    @State private var offersAIVisuals = false
    /// The idea the open shot was entered with.
    @State private var openedIdea: VisualIdea?
    private var visualIdeas: VisualIdeasCoordinator { chatIdeas ?? ownIdeas }
    private var visualAsks: VisualAskCoordinator { chatAsks ?? ownAsks }
    @State private var moments = SavedMomentCoordinator()
    @State private var intro = IllustratedIntroCoordinator()
    @State private var cutEffects = CutEffectCoordinator()
    /// The row whose own tool was opened from its moment, so its next selection does not lead back there.
    @State private var toolOutsideMoment: EditorSelection?
    @EnvironmentObject private var auth: AuthStore
    @EnvironmentObject private var model: AppModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var session: NativeEditorSession
    @StateObject private var exporter = NativeEditorExporter()
    @StateObject private var panelDrafts = NativeEditorPanelDrafts()
    @StateObject private var panelLifecycle = NativeEditorPanelLifecycle()
    @State private var panel: NativeEditorPanel?
    @State private var showsClipOrder = false
    /// A timeline gap tapped: the Split tool opens its picker aimed at that panel, then clears this.
    @State private var splitAddRequest: NativeSplitAddRequest?
    /// KRI-240: the caption line open in the caption editor (plan 026 D27: the
    /// source of truth for caption edit state; keyboard focus only follows it).
    @State private var captionEditingCueID: String?
    @State private var headerHeight: CGFloat = 0
    /// Preview taps while a caption line is open toggle its loop (plan 026 D5).
    @State private var captionLoopRequest = 0
    @ScaledMetric(relativeTo: .body) private var captionLineHeight: CGFloat = 22
    @State private var inspector: NativeEditorInspector?
    @State private var showsUnsavedExit = false
    /// "Review in chat" from the gallery editor: leaving (after the unsaved-changes prompt)
    /// opens the edit's conversation instead of going back to the video detail.
    @State private var exitsToChat = false
    @State private var showsDeviceRender = false
    @State private var showsResearchSources = false
    @State private var opensRetryConversation = false
    @State private var showsOriginalsRecovery = false
    @State private var showsConversation = false
    @State private var localConversationDetent: PresentationDetent = .medium
    /// KRI-589: Draw mode. `appendingTo` is the drawing "Draw more" adds to; nil starts a new drawing.
    @State private var drawMode: DrawMode?
    @StateObject private var sketch = NativeDrawingSketch()
    private struct DrawMode: Equatable { var appendingTo: String? }
    @State private var emptyAddClip: AddClipLaunch?
    @State private var selectedTextForActions: String?
    @State private var selectedSoundEffectForActions: String?
    /// KRI-185: a block opened from the Text tab's list edits its words first and
    /// returns to that list; one opened from the timeline keeps the old behaviour.
    @State private var textEditOrigin: TextEditOrigin = .timeline
    /// `.created`: a text just added from the Text tab, which still opens on Style.
    private enum TextEditOrigin { case timeline, list, created }
    /// KRI-508: lines in the Text panel's box while it has the keyboard; `nil` when it has none.
    /// Drives the compact bar, the preview taking the room above it and the header stepping away.
    @State private var textTypingLines: Int?
    @State private var keyboardVisible = false
    /// The software keyboard's height as last seen on this device; the panel anchor is derived from it.
    @AppStorage("kria.editor.softKeyboardHeight") private var storedKeyboardHeight: Double = 0
    /// KRI-170: the timeline handle and the panel handle are independent.
    /// `previewResize` is in points (positive shrinks the preview, negative
    /// grows it); `panelExpansion` is 0…1 and may lift the panel over the preview.
    @State private var previewResize: CGFloat = 0
    @State private var panelExpansion: CGFloat = 0
    /// KRI-253: points a drag has pulled the panel below its smallest size.
    @State private var panelDismissPull: CGFloat = 0
    @State private var topChromeHeight: CGFloat = 0
    /// `previewFullscreen` mounts the overlay; `fullscreenExpanded` drives its
    /// grow/shrink so the overlay can animate out before it is removed.
    @State private var fullscreenID: UUID?
    private var previewFullscreen: Bool { fullscreenID != nil }
    @State private var fullscreenExpanded = false
    @State private var previewGlobalFrame: CGRect = .zero
    @State private var wasPlayingBeforeFullscreen = false

    private var shouldReduceMotion: Bool {
        KriaMotion.isReduced(reduceMotion)
    }

    init(
        project: ProjectSummary,
        initialDraft: EditorDraft? = nil,
        initialPlaybackURL: URL? = nil,
        libraryJobID: UUID? = nil,
        sharedSession: NativeEditorSession? = nil,
        conversationAcceptedID: UUID? = nil,
        conversationCloseID: UUID? = nil,
        conversationActivity: NativeEditorAIActivity? = nil,
        conversationDetent: Binding<PresentationDetent>? = nil,
        conversation: (() -> AnyView)? = nil,
        sceneSets: SceneSetCoordinator? = nil,
        cutaways: CutawayCoordinator? = nil,
        visualIdeas: VisualIdeasCoordinator? = nil,
        visualAsks: VisualAskCoordinator? = nil,
        onBack: @escaping () -> Void
    ) {
        self.project = project
        self.libraryJobID = libraryJobID
        self.sceneSets = sceneSets
        self.cutaways = cutaways
        chatIdeas = visualIdeas
        chatAsks = visualAsks
        self.onBack = onBack
        self.conversation = conversation
        self.conversationAcceptedID = conversationAcceptedID
        self.conversationCloseID = conversationCloseID
        self.conversationActivity = conversationActivity
        self.conversationDetent = conversationDetent
        _session = StateObject(
            wrappedValue: sharedSession ?? initialDraft.map {
                NativeEditorSession(
                    draft: $0,
                    operations: LocalEditorOperations(),
                    initialPlaybackURL: initialPlaybackURL
                )
            }
                ?? NativeEditorSession(
                    project: project,
                    operations: LocalEditorOperations(),
                    initialPlaybackURL: initialPlaybackURL
                )
        )
    }

    var body: some View {
        GeometryReader { viewport in
            editorLifecycle(editorExitControls(editorPresentations(editorSurface(viewport: viewport))))
        }
        .overlay(alignment: .topLeading) {
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-document-snapshot") {
                Text("Editor document snapshot")
                    .font(.system(size: 1))
                    .frame(width: 1, height: 1)
                    .clipped()
                    .opacity(0.01)
                    .allowsHitTesting(false)
                    .accessibilityLabel("Editor document snapshot")
                    .accessibilityValue(testDocumentSnapshot)
                    .accessibilityIdentifier("native-editor-test-document")
            }
            #endif
        }
    }

    #if DEBUG
    private var testDocumentSnapshot: String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let data = try? encoder.encode(session.document.encodeSnapshot()) else { return "" }
        return String(data: data, encoding: .utf8) ?? ""
    }
    #endif

    private func editorSurface(viewport: GeometryProxy) -> some View {
        Group {
            switch session.loadState {
            case .loaded:
                editor(viewport: viewport)
            case .idle, .loading:
                if session.canDisplayCurrentPlayer {
                    editor(viewport: viewport)
                } else {
                    NativeEditorLoadSurface(
                        title: String(localized: "Opening the editor…"),
                        detail: session.loadWaitingMessage ?? String(localized: "Loading the latest cut and its editing controls."),
                        projectTitle: project.workspaceTitle,
                        loadingProject: project,
                        onBack: requestBack,
                        retry: nil
                    )
                }
            case .failed(let message):
                NativeEditorLoadSurface(
                    title: String(localized: "The editor couldn’t open"),
                    detail: message,
                    projectTitle: project.workspaceTitle,
                    loadingProject: nil,
                    onBack: requestBack,
                    retry: { Task { await loadEditor() } }
                )
            }
        }
        .frame(width: viewport.size.width, height: viewport.size.height, alignment: .top)
        .font(KriaFont.body())
        .foregroundStyle(KriaColor.ink)
        .background(KriaColor.paper)
        .overlay {
            if previewFullscreen {
                fullscreenOverlay(viewport: viewport)
            }
        }
        .navigationBarBackButtonHidden(true)
        .sheet(isPresented: $showsResearchSources) { NativeResearchSourcesView(document: session.document) }
        .sheet(item: $inspector) { inspector in
            NativeEditorInspectorView(inspector: inspector, session: session, uploads: model.uploads, projectID: project.id)
                // The sheet is its own presentation; hand it the editor's text size explicitly.
                .environment(\.dynamicTypeSize, dynamicTypeSize)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .onChange(of: session.selectionRequest) { _, _ in routeSelection() }
        .onChange(of: (session.wantsKriaOverlayChoice || session.hasReviewLibrarySelection || session.sceneToOpen != nil || session.clipToOpen != nil) && session.loadState == .loaded, initial: true) { _, wanted in
            guard wanted else { return }
            changePanel(to: .visuals)
            session.select(nil)
        }
        .onReceive(visualIdeas.$isOffered) { offersAIVisuals = $0 }
        .task(id: session.visualItemID) { await loadOwnVisuals() }
        .onChange(of: session.shotToChange != nil && session.loadState == .loaded, initial: true) { _, wanted in
            guard wanted, let slotID = session.shotToChange else { return }
            session.shotToChange = nil
            if session.document.clips.contains(where: { $0.id == slotID && !$0.removed }) { openShot(slotID) }
        }
        // A tall panel is a per-session choice: opening a tool later must
        // never start out covering the preview.
        .onChange(of: panel == nil) { _, closed in
            if closed { panelExpansion = 0 }
        }
        // A drag on an outgoing panel can't end on it.
        .onChange(of: panel) { old, new in
            if new != nil { Perf.endOpenOnNextFrame("editor.tool.toPanel") }
            panelDismissPull = 0
            // KRI-1759: leaving Visuals before the request was answered drops it, so it cannot plan later unasked.
            if old == .visuals, new != .visuals { session.wantsKriaOverlayChoice = false }
        }
        .onChange(of: session.pendingText == nil) { _, finished in
            if finished {
                resignKeyboard()
                if case .textCreation = panel { changePanel(to: nil) }
            }
        }
    }

    private func editorPresentations<Content: View>(_ content: Content) -> some View {
        content
            .sheet(isPresented: $showsDeviceRender, onDismiss: {
                if opensRetryConversation {
                    opensRetryConversation = false
                    reviewRetryInChat()
                }
            }) {
                if let key = session.deviceRenderKey {
                    DeviceRenderPanel(key: key, sessions: model.deviceRenders,
                        retryApproved: model.deviceRenders.retryNeedsApproval(key) ? {
                            opensRetryConversation = true
                            showsDeviceRender = false
                        } : nil,
                        reviewInChat: {
                            opensRetryConversation = true
                            showsDeviceRender = false
                        },
                        retry: { await session.refreshDeviceRender(retry: true) })
                        .padding(20)
                        .presentationDetents([.medium, .large])
                        .presentationDragIndicator(.visible)
                }
            }
            .sheet(isPresented: $showsOriginalsRecovery) {
                EditorOriginalsRecoveryView(session: session)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .sheet(item: $emptyAddClip) { NativeEditorAddClipSheet(session: session, launch: $0) }
            .sheet(isPresented: $showsClipOrder) { NativeEditorClipOrderSheet(session: session) }
            .onChange(of: deviceLocalFile) { _, file in
                if let file { session.showDeviceOutput(file) }
            }
            .sheet(isPresented: $showsConversation) {
                if let conversation {
                    conversation()
                        .presentationDetents([.medium, .large], selection: conversationDetent ?? $localConversationDetent)
                        .presentationDragIndicator(.visible)
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { note in
                keyboardVisible = true
                // A hardware keyboard only shows a thin shortcut bar; keep the last full-height reading.
                if let frame = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect, frame.height >= 200,
                   abs(frame.height - storedKeyboardHeight) > 0.5 {
                    storedKeyboardHeight = frame.height
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in keyboardVisible = false }
            // The sheet's "Open editor" lands back here.
            .onChange(of: conversationCloseID) { _, _ in showsConversation = false }
            // Sending from the conversation sheet must not dismiss it (only the
            // creator closes it); `conversationAcceptedID` is intentionally unused here.
            // A re-plan can finish as a NEW job while this editor is open: show it.
            .onChange(of: project.activeJobID) { _, _ in Task { await loadEditor() } }
            .safeAreaInset(edge: .top) { topNotice }
    }

    @ViewBuilder private var topNotice: some View {
        let reduced = KriaMotion.isReduced(reduceMotion)
        // Padding belongs to the notice: an empty inset must take no height from the editor.
        Group {
            if topNoticeKey != "none" {
                noticeCard
                    .padding(.horizontal, 16)
                    .padding(.vertical, 8)
                    .transition(reduced ? .opacity : .move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(reduced ? nil : .easeOut(duration: 0.25), value: topNoticeKey)
    }

    @ViewBuilder private var noticeCard: some View {
        Group {
            if let newer = session.newerJobPrompt {
                NativeEditorNoticeCard(
                    title: String(localized: "A new version of your video is ready"),
                    message: String(localized: "Switching discards your unsaved edits."),
                    primary: NativeEditorNoticeAction(title: String(localized: "Use latest version"), identifier: "native-editor-switch-job") {
                        Task { await session.switchToLatestJob(newer, api: model.api) }
                    },
                    secondary: NativeEditorNoticeAction(title: String(localized: "Keep mine"), identifier: "native-editor-keep-editing") {
                        session.keepEditingCurrentJob()
                    })
            } else if let message = session.mediaOverlayTimingMessage, session.convergeNotice == nil {
                // KRI-1769: answers the drag the creator just made and leaves by itself, so a waiting moment comes after it.
                // "Some of your edits were replaced" also leaves by itself and matters more: it keeps its place.
                NativeEditorNoticeCard(message: message)
            } else if let waiting = moments.waiting, panel != .moment(waiting) {
                NativeEditorNoticeCard(
                    title: String(localized: "A new version of a moment is ready"),
                    message: String(localized: "It is not in your video until you use it."),
                    primary: NativeEditorNoticeAction(title: String(localized: "Look at it"), identifier: "moment-waiting") {
                        changePanel(to: .moment(waiting))
                    })
            } else if let message = session.convergeNotice ?? session.latestJobRefreshMessage {
                NativeEditorNoticeCard(message: message)
            }
        }
    }

    private var topNoticeKey: String {
        if let newer = session.newerJobPrompt { return "newer:\(newer.id)" }
        if let message = session.mediaOverlayTimingMessage, session.convergeNotice == nil { return "refresh:\(message)" }
        if let waiting = moments.waiting, panel != .moment(waiting) { return "moment:\(waiting)" }
        return (session.convergeNotice ?? session.latestJobRefreshMessage).map { "refresh:\($0)" } ?? "none"
    }

    private func editorExitControls<Content: View>(_ content: Content) -> some View {
        content
            .sheet(isPresented: $exporter.isSharing, onDismiss: exporter.removeSharedFile) {
                if let file = exporter.sharedFile { ShareSheetView(url: file) }
            }
            .interactiveDismissDisabled(session.hasUnsavedChanges)
            .confirmationDialog(
                "Save your changes before leaving?",
                isPresented: $showsUnsavedExit,
                titleVisibility: .visible
            ) {
                Button("Save and exit") { Task { await saveAndExit() } }
                if session.canDiscardChanges {
                    Button("Discard changes", role: .destructive) { if session.discardChanges() { leave() } }
                }
                Button("Stay", role: .cancel) {}
            } message: {
                Text("Stay in the editor to keep working, or save before leaving. Discarding loses your unsaved changes.")
            }
    }

    private func editorLifecycle<Content: View>(_ content: Content) -> some View {
        content
            #if DEBUG
            .overlay(alignment: .topLeading) {
                if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-gameday-add") {
                    VStack {
                        Text(session.gamedayFixtureSummary).font(.system(size: 1)).frame(height: 1)
                            .accessibilityIdentifier("gameday-fixture-state")
                        if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-split-import") {
                            SwiftUI.TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                                Button("Release registered import") { NativeEditorUITestCommitTransport.releaseSplitImport() }
                                    .disabled(!NativeEditorUITestCommitTransport.splitImportWaiting)
                                    .accessibilityIdentifier("split-import-release")
                            }
                        }
                        Button("Retain fixture edit") { Task { await session.saveGamedayFixture() } }
                            .accessibilityIdentifier("gameday-fixture-save")
                    }
                }
                // KRI-1790: her Visuals answer arrives only when the test lets it through.
                if NativeEditorUITestFixtures.sceneTrimSlowVisuals {
                    SwiftUI.TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                        Button("Release visuals") { NativeEditorUITestCommitTransport.releaseSceneTrimVisuals() }
                            .font(.system(size: 6)).frame(width: 8, height: 8)
                            .disabled(!NativeEditorUITestCommitTransport.sceneTrimVisualsWaiting)
                            .accessibilityIdentifier("scene-trim-release-visuals")
                    }
                }
            }
            #endif
            .task { session.setObserversVisible(scenePhase == .active); await loadEditor(); await session.resumeEditorImports(); await (cutaways ?? ownCutaways).watch() }
            // KRI-1819: a video without moments asks for nothing and shows nothing.
            .task(id: session.document.effectGroups) { await loadMoments(); await loadIntro() }
            .task(id: session.document.footageChanges) { await session.loadFootageChanges() }
            .task(id: session.visualItemID) { await loadIntro() }
            // KRI-1830: a video without an effect on a cut asks for nothing; its Transition tab does when it opens.
            .modifier(CutEffectWatch(session: session, effects: cutEffects, load: loadCutEffects))
            // KRI-1888: each move of a clip says which version its card shows and where in its file it starts.
            .onAppear { (cutaways ?? ownCutaways).shownVersion = { [weak session] in session?.shownVersion(of: $0) } }
            // KRI-1787: the looks (and their stills) are fetched before she taps "Try intro styles", once the editor has
            // finished opening; sooner when the Text tool shows the entry.
            .task(id: introStylesPrefetch) {
                guard let prefetch = introStylesPrefetch else { return }
                do { try await Task.sleep(for: prefetch.entryOnScreen ? .milliseconds(250) : .seconds(1.5)) } catch { return }
                session.prepareIntroStyles(projectID: project.id)
            }
            .onReceive(model.uploads.$pendingEditorPlacements) { _ in
                Task { await session.resumePendingEditorPlacements() }
            }
            // A source import outlives the screen: the upload runs in a
            // background URLSession, so the app can be suspended (or woken in
            // the background) while the editor's in-process waiter is gone,
            // and returning to the app doesn't re-run `.task`. Re-arm the
            // waiter whenever the app becomes active again so a finished
            // server probe is picked up instead of leaving "Preparing media
            // import…" up until a relaunch.
            .onChange(of: scenePhase) { _, phase in
                session.setObserversVisible(phase == .active)
                if phase == .active {
                    Task { await session.resumeEditorImports() }
                    Task { await session.resumeRefreshSync(); await session.resumeFailedPreview() }
                }
            }
            // A refresh waiting out its backoff runs as soon as the connection is back.
            .onReceive(NetworkReachability.shared.$isOnline.removeDuplicates()) { online in
                if online { Task { await session.resumeRefreshSync(); await session.resumeFailedPreview() } }
            }
            .onAppear { session.beginPreviewPresentation() }
            .onDisappear {
                fullscreenID = nil
                fullscreenExpanded = false
                session.setObserversVisible(false)
                session.endPreviewPresentation()
                finishPanelEditing(resigningKeyboard: false)
                session.suspendEditorImports()
                session.pausePlayback()
                exporter.removeSharedFile()
            }
    }

    @ViewBuilder private func editor(viewport: GeometryProxy) -> some View {
        let metrics = NativeEditorLayoutMetrics(
            viewportSize: viewport.size,
            safeAreaTop: viewport.safeAreaInsets.top,
            safeAreaBottom: viewport.safeAreaInsets.bottom,
            topChromeHeight: topChromeHeight,
            previewAspectRatio: session.previewAspectRatio,
            keyboardVisible: keyboardVisible,
            isAccessibilitySize: dynamicTypeSize.isAccessibilitySize,
            reservesSongReferencePreviewFloor: session.editorSongReferencePresentation != nil,
            shrinksPreviewWhileTyping: panel?.tool == .text,
            captionEditBarHeight: captionEditing ? CaptionEditBar.height(lineHeight: captionLineHeight, lines: captionEditLines(viewport: viewport)) : nil,
            textEditBarHeight: textEditing ? textTypingLines.map { TextEditBar.height(lines: $0) } : nil,
            anchoredPanelTop: panelIsOpen ? NativeEditorLayoutMetrics.panelAnchorTop(
                screenHeight: UIScreen.main.bounds.height, safeAreaTop: viewport.safeAreaInsets.top,
                keyboardHeight: storedKeyboardHeight > 0
                    ? storedKeyboardHeight
                    : NativeEditorLayoutMetrics.estimatedKeyboardHeight(screenHeight: UIScreen.main.bounds.height),
                oneLineBar: TextEditBar.height(lines: 1)
            ) : nil,
            measuredHeaderHeight: panelIsOpen ? 0 : (headerHeight > 0 ? headerHeight : nil)
        )
        let showsTimeline = panel == nil
        let showsContext = showsTimeline && (session.selection?.kind == .text || session.selectedClipID != nil)
        // KRI-131: the context capsule now floats over the timeline instead
        // of pushing it up, so selecting a clip/text no longer shrinks the
        // preview.
        let previewHeight = metrics.previewHeight(resize: previewResize)
        VStack(spacing: 0) {
            // KRI-508: while a tool panel is open the header steps up and away so the video gets the
            // screen and the panel keeps one height across tabs; it slides back when the panel closes.
            if !panelIsOpen {
                NativeEditorProjectHeader(
                    title: project.workspaceTitle, session: session, exporter: exporter,
                    onBack: requestBack, onChat: conversation == nil ? requestBack : onBack,
                    onSaveToPhotos: { Task { await exporter.saveToPhotos(from: session, api: model.api, deviceLocalFile: deviceLocalFile) } },
                    onShare: { Task { await exporter.share(from: session, api: model.api, deviceLocalFile: deviceLocalFile) } },
                    beforeSave: { if captionEditing { panelLifecycle.prepareToClose(); resignKeyboard() } },
                    onVideoShape: { changePanel(to: nil); inspector = .videoShape },
                    onSources: { showsResearchSources = true }
                )
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { headerHeight = $0 }
                .transition(shouldReduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
            }
            VStack(spacing: 0) {
                NativeEditorSaveBanner(session: session,
                    retryApproved: session.deviceRenderKey.map { model.deviceRenders.retryNeedsApproval($0) } == true ? { reviewRetryInChat() } : nil,
                    reviewInChat: { reviewRetryInChat() })
                NativeEditorExportBanner(exporter: exporter)
                NativeEditorRefreshIndicator(session: session, onBackToChat: conversation == nil ? requestBack : onBack)
                if let message = session.cloudEditorUnavailableMessage {
                    Label(message, systemImage: "lock")
                        .font(KriaFont.body(13))
                        .foregroundStyle(KriaColor.zinc)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 8)
                        .accessibilityIdentifier("native-editor-cloud-read-only")
                }
                if let presentation = session.editorSongReferencePresentation {
                    NativeSongReferenceCard(presentation: presentation)
                        .padding(.horizontal, 16)
                        .padding(.bottom, 4)
                }
                if let key = session.deviceRenderKey, let presentation = model.deviceRenders.presentations[key] {
                    Button(DeviceRenderButtonTitle.for(presentation: presentation)) { showsDeviceRender = true }
                        .font(KriaFont.body(12).weight(.semibold))
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .accessibilityIdentifier("native-editor-device-render")
                }
            }
            // Measure at the ideal height; a compressed measurement would feed
            // back into the preview budget.
            .fixedSize(horizontal: false, vertical: true)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { topChromeHeight = $0 }

            NativeVideoPreview(
                session: session, loadingProject: project, onEmptyTap: handleEmptyPreviewTap,
                onFindOriginals: { showsOriginalsRecovery = true },
                onCorrectPreview: { if panel?.tool != $0 { selectTool($0) } },
                onReviewInChat: { reviewRetryInChat() },
                onAddClip: { emptyAddClip = $0 }
            )
                .frame(width: previewHeight * session.previewAspectRatio, height: previewHeight)
                .clipped()
                .kriaPreviewLoading(previewBusy && !previewFullscreen && !showsConversation)
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { previewGlobalFrame = $0 }
                .overlay {
                    // KRI-240 (plan 026 R10): the finished render still shows the old
                    // caption, so say so instead of looking like the fix didn't take.
                    if captionEditing, session.sourcePreviewState.isFailure || session.sourcePreviewState == .originalsUnavailable {
                        ZStack {
                            KriaColor.paper.opacity(0.5)
                            Text("Preview shows your last render. Your fix appears after Save.")
                                .font(KriaFont.body(13)).foregroundStyle(KriaColor.mutedInk)
                                .multilineTextAlignment(.center).padding(12)
                        }
                        .allowsHitTesting(false)
                        .accessibilityIdentifier("native-editor-caption-stale-preview")
                    }
                }
                .accessibilityIdentifier("native-editor-preview")
                .overlay {
                    // KRI-589: the finger canvas in Draw mode, else the selected drawing's move / scale / rotate layer.
                    // After the preview's identifier: a parent's identifier masks its children's.
                    if !session.isShowingPreviousPreview, drawMode != nil {
                        NativeDrawingCanvas(sketch: sketch)
                    } else if !session.isShowingPreviousPreview, let selection = session.selection, selection.kind == .drawing {
                        NativeDrawingTransformLayer(session: session, id: selection.id)
                    }
                }
                .overlay { shotCompare }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 5)
                .overlay(alignment: .bottom) {
                    if session.pendingText == nil, !lineEditing {
                        HStack(alignment: .bottom, spacing: 8) {
                            if showsVisualHint, !showsContext {
                                VisualHintPill(session: session, suggestions: visualIdeas, previews: visualAsks.previews, open: openIdea)
                                    .padding(.leading, 12)
                            }
                            Spacer(minLength: 8)
                            if conversation != nil {
                                KriaAIButton(
                                    identifier: "native-editor-conversation", activity: aiStatus
                                ) { showsConversation = true }
                            }
                        }
                    }
                }
                // The centered preview leaves horizontal editor margins on
                // wider layouts. Keep their tap surface behind the preview
                // and conversation control so it only dismisses context.
                .background {
                    Color.clear
                        .contentShape(Rectangle())
                        .onTapGesture { dismissSelectedClipContext() }
                }

            if !panelIsOpen { timelineResizeHandle(metrics: metrics) }
            connectedEditorArea(viewport: viewport, showsContext: showsContext, metrics: metrics, previewHeight: previewHeight)
                // The panel may rise over the preview; paint and hit-test it
                // above the preview and the timeline handle.
                .zIndex(1)
        }
        .environment(\.nativeEditorConnectedPanel, true)
        .environment(\.nativeEditorPanelLifecycle, panelLifecycle)
    }

    private var panelIsOpen: Bool { panel != nil }

    /// KRI-508: the Text panel's box has the keyboard.
    private var textEditing: Bool {
        if case .text = panel { return textTypingLines != nil }
        return false
    }
    /// A line editor (caption or text) owns the screen: transport, tool rail and resize handles step aside.
    private var lineEditing: Bool { captionEditing || textEditing }
    /// The box grows a line at a time; the layout follows without a bounce.
    private func setTextTypingLines(_ lines: Int?) {
        guard lines != textTypingLines else { return }
        withAnimation(shouldReduceMotion ? nil : .spring(response: 0.3, dampingFraction: 0.9)) {
            textTypingLines = lines
        }
    }

    /// KRI-240: a caption line is open in the caption editor (Variant A edit state).
    /// The line must still exist: if a save or reload drops it, the chrome comes back
    /// in the same pass rather than staying hidden over the caption list.
    private var captionEditing: Bool {
        guard panel?.tool == .captions, let id = captionEditingCueID else { return false }
        return session.document.captionUnits.contains { $0.id == id }
    }

    /// Field lines in the caption edit bar. Computed once here and handed to the panel,
    /// so the height the layout reserves is the height the bar draws.
    private func captionEditLines(viewport: GeometryProxy) -> Int {
        // The screen, not the viewport: the viewport shrinks by the keyboard, which
        // would make every phone "short" the moment the keyboard rises.
        CaptionEditBar.fieldLineCount(
            isAccessibilitySize: dynamicTypeSize.isAccessibilitySize,
            screenHeight: UIScreen.main.bounds.height,
            contentWidth: max(0, viewport.size.width - 72)
        )
    }

    private var fullscreenSpring: Animation {
        shouldReduceMotion ? KriaMotion.fade : KriaMotion.fullscreen
    }

    /// Empty preview taps and the VoiceOver "Expand preview" action land here.
    /// The grow animation starts first; playback (which synchronously
    /// activates the audio session) waits until it settles so it can't stall
    /// the animation. Playback is restored on exit. At the end of the timeline
    /// `togglePlayback()` restarts from 0.
    private func enterFullscreen() {
        guard !previewFullscreen, !keyboardVisible, !captionEditing, session.pendingText == nil,
              session.canDisplayCurrentPlayer else { return }
        wasPlayingBeforeFullscreen = session.isPlaying
        fullscreenExpanded = false
        let id = UUID()
        fullscreenID = id
        DispatchQueue.main.async {
            guard fullscreenID == id else { return }
            withAnimation(fullscreenSpring, completionCriteria: .logicallyComplete) {
                fullscreenExpanded = true
            } completion: {
                guard fullscreenID == id, fullscreenExpanded, scenePhase == .active,
                      !wasPlayingBeforeFullscreen, !session.isPlaying, session.canDisplayCurrentPlayer else { return }
                session.togglePlayback()
            }
        }
    }

    /// An empty preview tap first closes clip-only context. Once nothing is
    /// selected, the next tap retains the established fullscreen behavior.
    private func handleEmptyPreviewTap() {
        if captionEditing {
            captionLoopRequest += 1
            return
        }
        guard !dismissSelectedClipContext() else { return }
        enterFullscreen()
    }

    @discardableResult
    private func dismissSelectedClipContext() -> Bool {
        guard session.selection?.kind == .clip else { return false }
        session.select(nil)
        return true
    }

    private func exitFullscreen() {
        guard let id = fullscreenID else { return }
        if !wasPlayingBeforeFullscreen { session.pausePlayback() }
        withAnimation(fullscreenSpring, completionCriteria: .logicallyComplete) {
            fullscreenExpanded = false
        } completion: {
            if fullscreenID == id && !fullscreenExpanded { fullscreenID = nil }
        }
    }

    private func fullscreenOverlay(viewport: GeometryProxy) -> some View {
        let screen = CGSize(
            width: viewport.size.width,
            height: viewport.size.height + viewport.safeAreaInsets.top + viewport.safeAreaInsets.bottom
        )
        let size = NativeEditorLayoutMetrics.fullscreenSize(screen: screen, aspect: session.previewAspectRatio)
        let collapsedScale = size.width > 0 ? max(0.05, previewGlobalFrame.width / size.width) : 1
        let collapsedOffset = CGSize(
            width: previewGlobalFrame.midX - screen.width / 2,
            height: previewGlobalFrame.midY - screen.height / 2
        )
        return ZStack {
            Color.black.opacity(fullscreenExpanded ? 0.8 : 0)
            NativeEditorFullscreenPreview(
                session: session,
                size: size,
                loading: previewBusy,
                reduceMotion: shouldReduceMotion,
                expanded: fullscreenExpanded,
                collapsedScale: collapsedScale,
                collapsedOffset: collapsedOffset
            )
        }
        .ignoresSafeArea()
        .contentShape(Rectangle())
        .onTapGesture(perform: exitFullscreen)
        .accessibilityAddTraits(.isModal)
        .accessibilityAction(.escape, exitFullscreen)
        .accessibilityAction(named: "Close fullscreen", exitFullscreen)
    }

    private var panelTransition: AnyTransition {
        .opacity.animation(shouldReduceMotion ? KriaMotion.fade : KriaMotion.easeOut(0.16))
    }

    private func connectedEditorArea(
        viewport: GeometryProxy, showsContext: Bool, metrics: NativeEditorLayoutMetrics, previewHeight: CGFloat
    ) -> some View {
        let bottomInset = viewport.safeAreaInsets.bottom
        let clearance = NativeEditorIslandMetrics.bottomClearance(showsContext: showsContext, safeAreaBottom: bottomInset)
        return GeometryReader { area in
            ZStack(alignment: .bottom) {
                NativeEditorTimeline(
                    session: session, uploads: model.uploads, bottomClearance: clearance, isCovered: panelIsOpen,
                    onSelectVisual: { selectTool(.visuals) }, onSelectText: { selectTool(.text) },
                    onSelectDrawing: session.canAddDrawing ? { selectTool(.draw) } : nil,
                    onOpenSplitAdd: { sectionID, panel in
                        splitAddRequest = NativeSplitAddRequest(sectionID: sectionID, panel: panel)
                        changePanel(to: .split)
                    }
                )
                    .ignoresSafeArea(.container, edges: .bottom)
                    // Safe-area expansion must not let the retained timeline
                    // paint over the preview when the keyboard shortens us.
                    .frame(width: area.size.width, height: area.size.height, alignment: .top)
                    .clipped()
                    .allowsHitTesting(!panelIsOpen)
                    .disabled(panelIsOpen)
                    .scrollDisabled(panelIsOpen)
                    .accessibilityHidden(panelIsOpen)

                VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    NativeEditorIslandScrim(showsContext: showsContext, safeAreaBottom: bottomInset)
                }
                .ignoresSafeArea(.container, edges: .bottom)
                .allowsHitTesting(false)

                // The transport row is there on every text tab, also while the box has the keyboard.
                if panelIsOpen && !captionEditing && (!keyboardVisible || textEditing) {
                    // Stays pinned to the top of the area; a tall panel rises
                    // over it rather than dragging it along. Fixed to the
                    // area's height so the taller ZStack can't stretch it.
                    NativeEditorTransport(session: session)
                        .frame(height: area.size.height, alignment: .top)
                        .transition(.opacity)
                }

                NativeEditorIslandGroup {
                    VStack(spacing: NativeEditorIslandMetrics.stackSpacing) {
                        if showsContext {
                            if let selection = session.selection, selection.kind == .text {
                                NativeEditorTextContextStrip(
                                    onEdit: { changePanel(to: .text(selection.id)) },
                                    onDeselect: { session.select(nil) },
                                    onDelete: { session.deleteText(id: selection.id) },
                                    deleteBlockedReason: blockedReason(session.textDeletion(id: selection.id))
                                )
                                .transition(panelTransition)
                            } else if let selection = session.selection, selection.kind == .clip {
                                NativeEditorContextStrip(
                                    session: session,
                                    onAdjust: { openClipPanel(.edit) },
                                    onCrop: { inspector = .crop(selection) },
                                    onTilt: { inspector = .tilt(selection) },
                                    onDim: { inspector = .dim(selection) },
                                    onRange: { inspector = .sourceWindow(selection) },
                                    onChangeWithAI: changeableShot(selection).map { slotID in { openShot(slotID) } },
                                    onTransition: { openClipPanel(.transition) }
                                )
                                    .transition(panelTransition)
                            }
                        }
                        VStack(spacing: 0) {
                            if panelIsOpen {
                                let panelRange = metrics.panelRange(areaHeight: area.size.height, previewHeight: previewHeight)
                                let panelDismiss = NativeEditorPanelDismiss(pull: $panelDismissPull, complete: completePanel)
                                panelContent(captionEditLines: captionEditLines(viewport: viewport))
                                    .id(panel?.tool)
                                    .environment(\.nativeEditorPanelContentWidth, max(0, area.size.width - 72))
                                    .environment(\.nativeEditorPanelResize, NativeEditorPanelResize(
                                        expansion: $panelExpansion, range: panelRange, dismiss: panelDismiss
                                    ))
                                    .padding(.top, captionEditing ? 0 : 18)
                                    .overlay(alignment: .top) {
                                        // The band beside the grabber resizes too (KRI-235).
                                        if !captionEditing {
                                            Color.clear.frame(height: 18).contentShape(Rectangle())
                                                .modifier(NativeEditorPanelResizeDrag(
                                                    expansion: $panelExpansion, range: panelRange, minimumDistance: 8, dismiss: panelDismiss
                                                ))
                                        }
                                    }
                                    .overlay(alignment: .top) {
                                        if !captionEditing {
                                            NativeEditorPanelResizeGrabber(
                                                expansion: $panelExpansion,
                                                range: panelRange,
                                                reduceMotion: shouldReduceMotion,
                                                accessibilityIdentifier: "native-editor-panel-resize",
                                                topAligned: true,
                                                accessibilityTitle: String(localized: "Editor panel size"),
                                                accessibilityHint: String(localized: "Swipe up or down to resize the editor panel"),
                                                dismiss: panelDismiss
                                            )
                                        }
                                    }
                                    .transition(panelTransition)
                            }
                            if !keyboardVisible && !lineEditing {
                                NativeEditorToolRail(
                                    selected: panel?.tool, connected: true,
                                    showsDraw: session.canAddDrawing,
                                    showsBackground: session.canEditSpeakerBackground,
                                    showsSplit: session.canEditSplitScreen,
                                    showsReorder: session.canReorderClips && session.clipOrderItems.count > 1,
                                    onSelect: selectTool
                                )
                            }
                        }
                        .frame(width: panelIsOpen ? max(0, area.size.width - 24) : min(328, max(0, area.size.width - 24)))
                        .frame(height: panelIsOpen
                            ? metrics.panelHeight(areaHeight: area.size.height, previewHeight: previewHeight, expansion: panelExpansion)
                            : NativeEditorIslandMetrics.islandHeight)
                        .nativeEditorIslandSurface(cornerRadius: panelIsOpen ? 32 : 999)
                        // The marker must remain a plain leaf: glass ancestors
                        // corrupt AX frames on iOS 26 (see island surface).
                        .background {
                            if panelIsOpen {
                                Color.clear.accessibilityElement().accessibilityLabel("Editor controls")
                                    .accessibilityAddTraits(.isHeader)
                                    .accessibilityIdentifier("native-editor-connected-panel")
                            }
                        }
                        // KRI-253: the panel follows a drag past its smallest
                        // size and springs back when the drag ends (the spring lives in
                        // NativeEditorPanelResizeDrag so it can continue at the release speed).
                        .offset(y: NativeEditorPanelDismissRule.offset(forPull: panelDismissPull))
                    }
                }
                .padding(.bottom, NativeEditorIslandMetrics.bottomPadding)
            }
            .overlay {
                // KRI-589: Draw mode owns the whole area under the preview: the timeline and tool rail step aside.
                if drawMode != nil {
                    NativeDrawingToolbar(sketch: sketch, onCancel: { leaveDrawMode(save: false) }, onDone: { leaveDrawMode(save: true) })
                        .transition(.opacity)
                }
            }
            .frame(width: area.size.width, height: area.size.height, alignment: .bottom)
        }
        .frame(maxHeight: .infinity)
        .layoutPriority(1)
    }

    @ViewBuilder private func panelContent(captionEditLines: Int) -> some View {
        switch panel {
        case .textCreation:
            NativeTextCreationPanel(session: session, onDone: textCreated, onSelectBlock: { openTextBlock($0) },
                                    onOpenIntroStyles: session.canOfferIntroStyles ? { openIntroStyles() } : nil)
        case .introStyles:
            NativeIntroStylesPanel(session: session, projectID: project.id) { changePanel(to: nil) }
        case .text(let id):
            // KRI-508: an existing text opens on Edit text with the keyboard up; a text just created
            // from the Text tab keeps opening on Style.
            let startsOnEdit = textEditOrigin != .created
            NativeEditorTextPanel(
                id: id, session: session, initialTab: startsOnEdit ? .edit : .style,
                configuration: NativeTextPanelConfiguration(
                    focusesContentOnAppear: startsOnEdit,
                    onTypingChange: { setTextTypingLines($0) },
                    onOpenIntroStyles: session.isIntroStyleTitleRow(id) ? { openIntroStyles() } : nil
                ),
                onDone: textEditingDone
            ).id(id)
        case .captions:
            NativeCaptionPanel(
                session: session, editingCueID: $captionEditingCueID,
                loopToggleRequest: captionLoopRequest, editLines: captionEditLines, editLineHeight: captionLineHeight,
                onOpenTranslation: { changePanel(to: .translation) }
            ) { changePanel(to: nil) }
        case .translation:
            NativeCaptionTranslationPanel(session: session) { changePanel(to: nil) }
        case .visuals:
            NativeVisualPanel(session: session, uploads: model.uploads, projectID: project.id, panelDrafts: session.visualPanelDrafts, sceneSets: sceneSets,
                              cutaways: cutaways ?? ownCutaways,
                              openIntro: intro.isOffered ? { changePanel(to: .intro) } : nil,
                              cutEffects: cutEffects, loadCutEffects: loadCutEffects,
                              suggestions: offersAIVisuals ? visualIdeas : nil, previews: visualAsks.previews, openIdea: openIdea) { changePanel(to: nil) }
                .task(id: session.visualItemID) { await loadOwnCutaways() }
        case .background:
            NativeBackgroundPanel(session: session, uploads: model.uploads, projectID: project.id) { changePanel(to: nil) }
        case .speaker:
            NativeSpeakerPanel(session: session) {
                if session.selection?.kind == .speaker { session.select(nil, seekToStart: false) }
                changePanel(to: nil)
            }
        case .sounds:
            NativeSoundsPanel(session: session, panelDrafts: panelDrafts) { changePanel(to: nil) }
        case .drawing(let id):
            NativeDrawingPanel(session: session, id: id, onDrawMore: { enterDrawMode(appendingTo: id) }, onDone: { changePanel(to: nil) }).id(id)
        case .split:
            NativeSplitPanel(session: session, addRequest: $splitAddRequest) { changePanel(to: nil) }
        case .music:
            NativeMusicPanel(session: session) { changePanel(to: nil) }
        case .carousel:
            NativeCarouselPanel(session: session) { changePanel(to: nil) }
        case .backgroundBar(let id):
            // The panel covers the timeline, so Done keeps the bar selected: its trim handles are what the creator closes the panel for.
            NativeBackgroundBarPanel(session: session, barID: id) { changePanel(to: nil) }.id(id)
        case .clip:
            // The sheets keep the panel open underneath; `changePanel` is what clears them.
            NativeClipPanel(session: session, tab: $panelDrafts.clipTab, effects: cutEffects, loadEffects: loadCutEffects, onOpen: { screen, selection in
                switch screen {
                case .range: inspector = .sourceWindow(selection)
                case .crop: inspector = .crop(selection)
                case .tilt: inspector = .tilt(selection)
                case .dim: inspector = .dim(selection)
                }
            }) { changePanel(to: nil) }
        case .moment(let id):
            MomentPanel(session: session, moments: moments, clips: cutaways ?? ownCutaways, momentID: id,
                        openTool: openOwnTool,
                        openIntro: intro.intro?.groupID == id ? { changePanel(to: .intro) } : nil) { changePanel(to: nil) }.id(id)
        case .intro:
            IllustratedIntroPanel(session: session, intro: intro,
                                  openParts: { changePanel(to: .moment($0)) }) { changePanel(to: nil) }
        case .shotAI(let slotID):
            VisualShotPanel(session: session, suggestions: visualIdeas, asks: visualAsks, slotID: slotID, opened: openedIdea) { changePanel(to: nil) }.id(slotID)
        case nil:
            EmptyView()
        }
    }

    @ViewBuilder private var shotCompare: some View {
        if case .intro = panel { IntroOpeningPreview(session: session, intro: intro) }
        if case .shotAI = panel { VisualShotCompare(suggestions: visualIdeas, previews: visualAsks.previews) }
    }

    private var showsVisualHint: Bool {
        offersAIVisuals && !panelIsOpen && drawMode == nil && session.selection == nil && !session.isShowingPreviousPreview
    }

    private func changeableShot(_ selection: EditorSelection) -> String? {
        guard offersAIVisuals, !session.isSceneClip(selection) else { return nil }
        return session.sourceWindowSlot(for: selection)?.slot.id
    }

    private func openIdea(_ idea: VisualIdea) {
        openShot(session.editorSlotID(among: [idea.slotID] + (idea.slotIDs ?? [])) ?? idea.slotID, idea: idea)
    }

    private func openShot(_ slotID: String, idea: VisualIdea? = nil) {
        openedIdea = idea
        // The preview stands on the shot the panel is about.
        if session.selection == nil, let clip = session.timelineClips.first(where: { $0.slotID == slotID }) { session.seek(to: clip.start) }
        changePanel(to: .shotAI(slotID))
    }

    /// The two of an editor that was opened without the chat.
    private func loadOwnVisuals() async {
        guard chatIdeas == nil else { return }
        #if DEBUG
        if let server = VisualIdeasUITestFixture.editorServer(session) {
            ownAsks.configure(client: server, itemID: "fixture", consent: { .granted }, draftChanged: { [weak session] in if let session { server.show(in: session) } })
            ownAsks.previews.configure(client: server, itemID: "fixture")
            return ownIdeas.configure(client: server, itemID: "fixture", settle: { true })
        }
        #endif
        guard let itemID = session.visualItemID else { return ownIdeas.clear() }
        guard let offered = try? await model.api.creationCapabilities(), offered.visualIdeasEnabled, !Task.isCancelled else { return }
        while session.loadState != .loaded, !Task.isCancelled { try? await Task.sleep(for: .milliseconds(200)) }
        guard !Task.isCancelled, session.canChangeShots else { return }
        ownAsks.configure(client: model.api, itemID: itemID, consent: { [auth] in await auth.generatedMediaConsent.answer() },
                          settle: { [weak session] in await session?.settleForVisuals() ?? false },
                          draftChanged: { [weak session] in await session?.synchronizePromptRevision() })
        if offered.visualPreviewsEnabled { ownAsks.previews.configure(client: model.api, itemID: itemID) }
        ownIdeas.configure(client: model.api, itemID: itemID, settle: { [weak session] in await session?.settleForVisuals() ?? false })
    }

    private func openOwnTool(_ row: EditorSelection) {
        toolOutsideMoment = row
        changePanel(to: nil)
        switch row.kind {
        case .text: selectedTextForActions = row.id
        case .soundEffect: selectedSoundEffectForActions = row.id
        default: break
        }
        session.select(row, seekToStart: false)
        routeSelection()
    }

    private func textCreated(_ selection: EditorSelection) {
        selectedTextForActions = selection.id
        textEditOrigin = .created
        changePanel(to: .text(selection.id))
    }

    private func textEditingDone() {
        if textEditOrigin == .list { showTextTab() } else { changePanel(to: nil) }
    }

    /// The open panel's Done, for a drag that pulls the panel closed (KRI-253).
    /// The panels' draft cleanup still runs: `changePanel` and `showTextTab`
    /// flush it through `panelLifecycle`.
    private func completePanel() {
        switch panel {
        case .textCreation:
            // An empty draft returns nil and the pending-text observer closes the panel.
            if let selection = session.finishTextCreation() { textCreated(selection) }
        case .text: textEditingDone()
        case .captions, .translation, .visuals, .background, .sounds, .drawing, .split, .introStyles, .music, .carousel, .backgroundBar, .clip, .moment, .intro, .shotAI: changePanel(to: nil)
        case .speaker:
            if session.selection?.kind == .speaker { session.select(nil, seekToStart: false) }
            changePanel(to: nil)
        case nil: break
        }
    }

    private func resignKeyboard() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
    }

    /// `resigningKeyboard: false` once the editor has left the screen (KRI-1849). `resignKeyboard()` asks whatever has
    /// the keyboard, app-wide, to give it up; the editor's own fields left the window with it and lost the keyboard then,
    /// so by `.onDisappear` (which runs after the chat is back and tappable) the only field it could reach is the chat's
    /// composer the creator just tapped.
    private func finishPanelEditing(resigningKeyboard: Bool = true) {
        panelLifecycle.prepareToClose()
        if resigningKeyboard { resignKeyboard() }
        session.endTransaction()
    }

    private func changePanel(to destination: NativeEditorPanel?) {
        guard panel != destination else { return }
        finishPanelEditing()
        inspector = nil
        if case .text = destination {} else { textEditOrigin = .timeline }
        if destination?.tool != .captions { captionEditingCueID = nil }
        // An existing text opens with the keyboard, so the compact layout starts with the panel
        // rather than a frame later (the panel then keeps it in step with the box).
        var opensTyping = false
        if case .text = destination, textEditOrigin != .created { opensTyping = true }
        withAnimation(shouldReduceMotion ? nil : KriaMotion.panel) {
            panel = destination
            textTypingLines = opensTyping ? 1 : nil
        }
    }

    /// The context strip's Adjust and Transition buttons. The tab is chosen before the panel opens, so a tap while it is open switches tabs.
    private func openClipPanel(_ tab: NativeClipTab) {
        panelDrafts.clipTab = tab
        changePanel(to: .clip)
    }

    private func selectTool(_ tool: NativeEditorTool) {
        if panel?.tool == tool {
            changePanel(to: nil)
            return
        }
        if tool != .draw && tool != .reorder && tool != .kria { Perf.begin("editor.tool.toPanel") }
        switch tool {
        case .text:
            if session.pendingText != nil {
                if panel?.tool != .text { changePanel(to: .textCreation) }
            } else {
                // Finish the outgoing destination before creating the draft,
                // then install the creation destination directly. This keeps
                // the panel mounted throughout the transition.
                showTextTab()
            }
        case .captions: changePanel(to: .captions)
        case .visuals:
            changePanel(to: .visuals)
            session.select(nil)
        case .reorder:
            changePanel(to: nil)
            showsClipOrder = true
        case .background: changePanel(to: .background)
        case .sounds: changePanel(to: .sounds)
        case .split: changePanel(to: .split)
        case .draw: enterDrawMode()
        default:
            changePanel(to: nil)
            inspector = .tool(tool)
        }
    }

    /// Opens the Text tab: the new-text field with the list of existing blocks.
    private func showTextTab() {
        finishPanelEditing()
        textEditOrigin = .timeline
        session.beginTextCreation()
        guard session.pendingText != nil else {
            Perf.abandon("editor.tool.toPanel")
            return
        }
        inspector = nil
        withAnimation(shouldReduceMotion ? nil : KriaMotion.panel) {
            panel = .textCreation
            // The default panel fits about one row; open taller when there is a list to
            // browse. The handle still resizes it, and closing the panel resets it.
            if session.document.textBlocks.count > 1 { panelExpansion = max(panelExpansion, 0.55) }
        }
    }

    /// A row in the Text tab's list: jump to the block and edit its words. The
    /// timeline is disabled while a panel is open, so this selects the block itself.
    private func openTextBlock(_ id: String) {
        guard session.document.textElements.contains(where: { $0.id == id }),
              EditorTextBlock.listIsInteractive(draft: session.pendingText?.text, canEdit: session.canEdit(.text))
        else { return }
        session.cancelTextCreation()
        // The raised list would hide the very text being edited under the panel.
        withAnimation(shouldReduceMotion ? nil : KriaMotion.panel) {
            panelExpansion = 0
        }
        selectedTextForActions = id
        textEditOrigin = .list
        session.select(EditorSelection(kind: .text, id: id))
        changePanel(to: .text(id))
    }

    /// KRI-1787: when to fetch the looks ahead of the tap: once the editor has opened, again after each edit (the session
    /// asks only for a title it has not asked for), sooner when the Text tool shows the entry. Nil while the editor is
    /// opening. Read on every redraw, so it is built from counters, never from her text rows.
    private var introStylesPrefetch: IntroStylesPrefetch? {
        guard !session.isLoadingEditor, session.loadState == .loaded else { return nil }
        #if DEBUG
        if IntroStylesUITestFixture.prefetchOff { return nil }
        #endif
        return IntroStylesPrefetch(documentChange: session.documentChangeCount, entryOnScreen: panel == .textCreation)
    }

    /// KRI-1633: "Try intro styles". Leaves the new-text draft (as opening a text row does) so the swap is its own undo step.
    private func openIntroStyles() {
        guard session.canOfferIntroStyles else { return }
        // KRI-1787: tap to the panel's first frame, to the first look she can pick, and to every tile drawn.
        NativeIntroStylesPanel.beginOpenIntervals()
        session.cancelTextCreation()
        withAnimation(shouldReduceMotion ? nil : KriaMotion.panel) {
            panelExpansion = max(panelExpansion, 0.55)
        }
        changePanel(to: .introStyles)
    }

    /// KRI-589: opens Draw mode. Playback pauses, the panel closes, the finger canvas covers the preview and a
    /// toolbar replaces the timeline (so nothing can be scrubbed or selected underneath). "Draw more" first
    /// shows the drawing finished, so the new strokes land against what is already there.
    private func enterDrawMode(appendingTo id: String? = nil) {
        guard drawMode == nil, id == nil ? session.canAddDrawing : session.canEditDrawings else { return }
        session.pausePlayback()
        finishPanelEditing()
        if let id, let drawing = session.drawing(id: id) {
            session.seek(to: min(drawing.endS - 0.05, max(session.currentTime, drawing.startS + drawing.drawDurationS)))
        } else {
            session.select(nil)
        }
        changePanel(to: nil)
        sketch.reset(canvasAspect: session.previewAspectRatio) { [session] points, strokes in
            session.drawingCapMessage(extraPoints: points, extraStrokes: strokes, editing: id)
        }
        withAnimation(shouldReduceMotion ? nil : .easeOut(duration: 0.2)) { drawMode = DrawMode(appendingTo: id) }
    }

    private func leaveDrawMode(save: Bool) {
        guard let mode = drawMode else { return }
        let strokes = save ? sketch.finishedStrokes() : []
        withAnimation(shouldReduceMotion ? nil : .easeOut(duration: 0.2)) { drawMode = nil }
        guard !strokes.isEmpty else { return }
        if let id = mode.appendingTo {
            if session.appendDrawingStrokes(id: id, previewStrokes: strokes) { changePanel(to: .drawing(id)) }
        } else {
            session.addDrawing(strokes: strokes, canvasAspect: session.previewAspectRatio)
        }
    }

    private func routeSelection() {
        guard !session.isDirectManipulating, !session.isTimingGestureActive else { return }
        guard let selection = session.selection else {
            if case .text = panel { changePanel(to: nil) }
            if panel == .speaker { changePanel(to: nil) }
            switch panel {
            case .music, .carousel, .backgroundBar, .clip, .moment: changePanel(to: nil)
            default: break
            }
            selectedTextForActions = nil
            selectedSoundEffectForActions = nil
            return
        }
        if selection != toolOutsideMoment {
            toolOutsideMoment = nil
            if let lane = SavedMoment.lane(selection.kind), let moment = moments.moment(row: selection.id, lane: lane) {
                changePanel(to: .moment(moment))
                return
            }
        }
        if selection.kind != .soundEffect { selectedSoundEffectForActions = nil }
        if [.mediaOverlay, .visualBlock, .motionScene, .cameraEffect].contains(selection.kind) {
            changePanel(to: .visuals)
            return
        }
        if selection.kind == .speaker {
            changePanel(to: .speaker)
            return
        }
        if selection.kind == .drawing {
            guard drawMode == nil else { return }
            changePanel(to: .drawing(selection.id))
            return
        }
        if selection.kind == .soundEffect {
            guard panel == .sounds || selectedSoundEffectForActions == selection.id else {
                changePanel(to: nil)
                selectedSoundEffectForActions = selection.id
                return
            }
            panelDrafts.soundsTab = .effects
            panelDrafts.sfxScreen = .home
            changePanel(to: .sounds)
            return
        }
        // Guided-story captions are text bars tagged as caption_cue.
        let isTextLaneCaption = selection.kind == .text
            && session.document.textElements.first(where: { $0.id == selection.id })?.isCaption == true
        if selection.kind == .captionCue || isTextLaneCaption {
            changePanel(to: .captions)
            return
        }
        if selection.kind == .captionTranslation {
            changePanel(to: .translation)
            return
        }
        if selection.kind == .text {
            if selectedTextForActions == selection.id { changePanel(to: .text(selection.id)) }
            else {
                changePanel(to: nil)
                selectedTextForActions = selection.id
            }
            return
        }
        selectedTextForActions = nil
        if selection.kind == .music {
            changePanel(to: .music)
            return
        }
        if selection.kind == .carousel {
            changePanel(to: .carousel)
            return
        }
        if selection.kind == .speakerBackgroundWindow {
            changePanel(to: .backgroundBar(selection.id))
            return
        }
        // The Split panel selects clips itself (this clip, a panel's member), and a Clip panel's Duplicate selects the copy; neither closes it.
        if panel == .split || panel == .clip, selection.kind == .clip { return }
        changePanel(to: nil)
        if selection.kind != .clip { inspector = .selection(selection) }
    }

    /// Drag up shrinks the preview, drag down grows it (KRI-170). Values are
    /// points, so the finger tracks the preview edge 1:1.
    private func timelineResizeHandle(metrics: NativeEditorLayoutMetrics) -> some View {
        NativeEditorPanelResizeGrabber(
            expansion: $previewResize,
            range: 1,
            reduceMotion: shouldReduceMotion,
            accessibilityIdentifier: "native-editor-timeline-resize",
            bounds: -metrics.growRange...metrics.shrinkRange,
            accessibilityTitle: String(localized: "Preview size"),
            accessibilityHint: String(localized: "Swipe up to shrink or down to enlarge the video preview"),
            describe: { value, bounds in
                let span = max(0.0001, bounds.upperBound - bounds.lowerBound)
                return String(localized: "\(Int(((bounds.upperBound - value) / span) * 100)) percent of maximum size")
            },
            incrementFraction: -0.25,
            spansRow: true
        )
    }

    private var deviceLocalFile: URL? {
        guard let key = session.deviceRenderKey else { return nil }
        return model.deviceRenders.presentations[key]?.localFile
    }

    private var previewBusy: Bool {
        guard session.document.editorState != "empty" else { return false }
        if let previous = session.previousPreviewPresentation {
            return previous.status == .updating || previous.status == .slow
        }
        guard !session.sourcePreviewState.isFailure, session.sourcePreviewState != .originalsUnavailable else { return false }
        return session.isLoadingEditor || session.sourcePreviewState == .preparing || aiStatus != nil
    }

    private var aiStatus: NativeEditorAIStatus? {
        let render = session.deviceRenderKey.flatMap { key in
            key.projectID == project.id ? model.deviceRenders.presentations[key] : nil
        }
        return NativeEditorAIStatus.current(
            projectID: project.id, conversation: conversationActivity,
            refresh: session.refreshSync, preview: session.sourcePreviewState,
            previewIsUpdating: session.isPreparingCurrentPreview, render: render
        )
    }

    private func loadOwnCutaways() async {
        guard cutaways == nil, let itemID = session.visualItemID,
              (try? await model.api.creationCapabilities())?.cutawaysEnabled == true, !Task.isCancelled else { return }
        ownCutaways.configure(client: model.api, itemID: itemID, consent: { [auth] in await auth.generatedMediaConsent.answer() },
                              draftChanged: { [weak session] in await session?.synchronizePromptRevision() })
        await ownCutaways.load()
    }

    private func loadMoments() async {
        guard session.document.effectGroups?.isEmpty == false else { return moments.clear() }
        #if DEBUG
        if SavedMomentUITestFixture.isEnabled {
            let server = SavedMomentUITestFixture.server
            moments.configure(.init(client: server, itemID: "fixture", settle: { true }, draftChanged: { [weak session] in session?.showFixtureMoment(server.titleRows) }))
            return await moments.load()
        }
        #endif
        guard let itemID = session.visualItemID else { return moments.clear() }
        moments.configure(.init(client: model.api, itemID: itemID, settle: { [weak session] in await session?.storeMomentLanes() ?? false },
                                draftChanged: { [weak session] in await session?.synchronizePromptRevision() }))
        await moments.load()
    }

    /// KRI-1828: only a build and an account that may make an intro, or an edit that has one, sees anything of it.
    private func loadIntro() async {
        #if DEBUG
        if let server = IllustratedIntroUITestFixture.server {
            intro.configure(.init(client: server, itemID: "fixture", consent: { .granted }, settle: { true }, draftChanged: {}))
            return await intro.load()
        }
        #endif
        guard let itemID = session.visualItemID else { return intro.clear() }
        intro.configure(.init(client: model.api, itemID: itemID, consent: { [auth] in await auth.generatedMediaConsent.answer() },
                              settle: { [weak session] in await session?.storeForIntro() ?? false },
                              draftChanged: { [weak session] in await session?.synchronizePromptRevision() }))
        await intro.load()
    }

    private func loadCutEffects() async {
        #if DEBUG
        if CutEffectUITestFixture.isEnabled {
            let server = CutEffectUITestFixture.server
            cutEffects.configure(.init(client: server, itemID: "fixture", consent: { .granted }, settle: { true },
                                       draftChanged: { [weak session] in session?.showFixtureCutEffects(server.groups) }))
            return await cutEffects.load()
        }
        #endif
        guard session.canHaveCutEffects, let itemID = session.visualItemID else { return cutEffects.clear() }
        cutEffects.configure(.init(client: model.api, itemID: itemID, consent: { [auth] in await auth.generatedMediaConsent.answer() },
                                   settle: { [weak session] in await session?.storeForCutEffects() ?? false },
                                   draftChanged: { [weak session] in await session?.synchronizePromptRevision() }))
        await cutEffects.load()
    }

    private func loadEditor() async {
        if session.isLocalRecap { await session.prepareRecapPreview(); return }
        session.isClipCard = { [weak clips = cutaways ?? ownCutaways] card in
            guard let clips else { return false }
            return clips.isClip(card: card)
        }
        #if DEBUG
        let arguments = ProcessInfo.processInfo.arguments
        if arguments.contains("-ui-testing-editor-overlays") {
            await session.prepareGamedayFixture(url: Bundle.main.url(forResource: "montage", withExtension: "mp4")!, overlays: true)
            return
        }
        if arguments.contains("-ui-testing-editor-gameday-add") {
            await session.prepareGamedayFixture(url: Bundle.main.url(forResource: "montage", withExtension: "mp4")!)
            return
        }
        // A generic failure is retryable; missing originals are not (KRI-211), so they
        // are separate fixtures with separate recovery UI.
        let forcedFailure: Error? = arguments.contains("-ui-testing-editor-missing-originals")
            ? SourceAssetError.missingOriginal("fixture-source")
            : arguments.contains("-ui-testing-editor-source-failure-permanent") ? NativeEditorRenderError.missingVideoTrack
            : arguments.contains("-ui-testing-editor-source-failure") ? APIError.invalidResponse : nil
        if forcedFailure != nil || arguments.contains("-ui-testing-editor-source-text") || arguments.contains("-ui-testing-editor-live-preview") || arguments.contains("-ui-testing-editor-selection-boundary") || arguments.contains("-ui-testing-editor-captured-creation") {
            let delayed = ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-delayed-source")
            if delayed, session.loadState == .loaded { return }
            let url = forcedFailure != nil
                ? URL(fileURLWithPath: "/tmp/kria-missing-source-preview.mp4")
                : Bundle.main.url(forResource: "montage", withExtension: "mp4")!
            let scenes = arguments.contains("-ui-testing-editor-scene-segments")
            let sceneTrim = arguments.contains("-ui-testing-editor-scene-trim")
            await session.prepareFixtureSourcePreview(
                url: url, delayedLoad: delayed,
                mediaSources: scenes ? Self.sceneSegmentFixtureMedia() : sceneTrim ? Self.sceneTrimFixtureMedia()
                    : CutEffectUITestFixture.isEnabled ? CutEffectUITestFixture.media() : [:],
                forceFailure: forcedFailure != nil, failure: forcedFailure ?? NativeEditorRenderError.missingVideoTrack
            )
            if scenes, NativeEditorUITestFixtures.sceneSegmentsStagedWhilePlaying {
                // The test presses play once the preview shows the first scene; the second one then lands mid-play.
                session.stageSceneSegmentBeforeFixtureDraft()
                while !(session.isPlaying && session.currentTime > 0.2) {
                    do { try await Task.sleep(for: .milliseconds(50)) } catch { return }
                }
            }
            if scenes { session.stageSceneSegmentFixtureDrafts() }
            return
        }
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor") || ProcessInfo.processInfo.arguments.contains("-ui-testing-brand") { return }
        #endif
        await session.openOrWarm(project: project, libraryJobID: libraryJobID, api: model.api,
                                 deviceRenders: model.deviceRenders, uploads: model.uploads)
    }

    #if DEBUG
    /// KRI-1737: the fixture scenes are two bundled portrait clips that look nothing like the landscape take.
    private static func sceneSegmentFixtureMedia() -> [String: ResolvedEditorSource] {
        var media: [String: ResolvedEditorSource] = [:]
        // While playing, both scenes are clips that stay one shot throughout and never look like each other.
        let files = NativeEditorUITestFixtures.sceneSegmentsStagedWhilePlaying
            ? [("before", "featured-lipsync"), ("before-again", "featured-lipsync"),
               ("opening", "featured-talking"), ("opening-again", "featured-talking")]
            : [("opening", "featured-bosphorus"), ("between", "featured-talking")]
        for (scene, file) in files {
            guard let url = Bundle.main.url(forResource: file, withExtension: "mp4"),
                  let fingerprint = try? SHA256Fingerprinter().fingerprint(file: url) else { continue }
            media["overlay:scene-segment-" + scene] = ResolvedEditorSource(clipIndex: -1, mediaID: file, asset: MediaAsset(id: file,
                relativePath: url.lastPathComponent, fingerprint: fingerprint,
                duration: scene.hasPrefix("before") ? NativeEditorUITestFixtures.sceneSegmentBeforeS : max(10, NativeEditorUITestFixtures.sceneSegmentOpeningS), naturalSize: MediaSize(width: 640, height: 1138)), url: url)
        }
        return media
    }

    /// KRI-1790: the scene is the first 2 s of a bundled portrait clip; the uploaded video on top is another.
    private static func sceneTrimFixtureMedia() -> [String: ResolvedEditorSource] {
        var media: [String: ResolvedEditorSource] = [:]
        for (card, file, length) in [("scene-cover", "featured-bosphorus", NativeEditorUITestFixtures.sceneTrimSceneS),
                                     ("upload-on-top", "featured-talking", 4.0)] {
            guard let url = Bundle.main.url(forResource: file, withExtension: "mp4"),
                  let fingerprint = try? SHA256Fingerprinter().fingerprint(file: url) else { continue }
            media["overlay:" + card] = ResolvedEditorSource(clipIndex: -1, mediaID: file, asset: MediaAsset(id: file,
                relativePath: url.lastPathComponent, fingerprint: fingerprint, duration: length, naturalSize: MediaSize(width: 640, height: 1138)), url: url)
        }
        return media
    }
    #endif

    private func blockedReason(_ deletion: NativeEditorSession.TextDeletion) -> String? {
        if case let .blocked(reason) = deletion { return reason }
        return nil
    }

    private func reviewRetryInChat() {
        if conversation != nil { showsConversation = true; return }
        // Opened from the gallery: no conversation underneath. Open this edit's own
        // creation thread (open-in-editor names it); going back would only reach the
        // video detail, which has no chat and no render card. Unsaved changes get the same
        // "Save your changes before leaving?" prompt, and leaving goes to that thread.
        exitsToChat = true
        finishPanelEditing()
        if session.hasUnsavedChanges { showsUnsavedExit = true }
        else { leave() }
    }

    private func requestBack() {
        exitsToChat = false
        if session.pendingText != nil { session.cancelTextCreation(); resignKeyboard(); return }
        if panel != nil { changePanel(to: nil); return }
        finishPanelEditing()
        if session.hasUnsavedChanges { showsUnsavedExit = true }
        else { leave() }
    }

    /// Back to where the editor came from, or ("Review in chat" from the gallery) to the
    /// edit's own conversation, which also keeps this video's phone render card in view.
    private func leave() {
        guard exitsToChat else { onBack(); return }
        exitsToChat = false
        let threadID = session.creationThreadID, key = session.deviceRenderKey
        Task { await model.openCreationThread(threadID, deviceRender: key) }
    }

    private func saveAndExit() async {
        if await session.saveForExit() { leave() }
    }
}

private struct NativeEditorLoadSurface: View {
    let title: String
    let detail: String
    let projectTitle: String
    let loadingProject: ProjectSummary?
    let onBack: () -> Void
    let retry: (() -> Void)?

    var body: some View {
        VStack(spacing: 0) {
            NativeEditorTopBar(title: projectTitle, onBack: onBack)
            VStack(alignment: .leading, spacing: 14) {
                if let loadingProject {
                    ProjectLoadingPoster(project: loadingProject)
                        .aspectRatio(9 / 16, contentMode: .fit)
                        .frame(maxHeight: 340)
                        .clipShape(RoundedRectangle(cornerRadius: 18))
                        .kriaPreviewLoading(true, radius: 18)
                        .frame(maxWidth: .infinity)
                }
                Text(title).font(KriaFont.headline(29))
                Text(detail).font(KriaFont.body(14)).foregroundStyle(KriaColor.zinc)
                if let retry {
                    Button("Try again", action: retry)
                        .buttonStyle(KriaPrimaryButtonStyle())
                        .accessibilityIdentifier("native-editor-load-retry")
                }
            }
            .padding(24)
            .frame(maxWidth: 480, maxHeight: .infinity, alignment: .leading)
        }
        .background(KriaColor.paper)
        .accessibilityIdentifier(loadingProject != nil ? "native-editor-loading" : "native-editor-load-failed")
    }
}

private enum NativeEditorInspector: Identifiable {
    case tool(NativeEditorTool)
    case selection(EditorSelection)
    /// KRI-44: the shared Crop editor for the selected clip.
    case crop(EditorSelection)
    /// KRI-1136: turn the selected clip to any angle and pick its corner background.
    case tilt(EditorSelection)
    /// Darken the selected clip's picture, or every clip's.
    case dim(EditorSelection)
    /// KRI-717: the Range picker for the selected clip's source window.
    case sourceWindow(EditorSelection)
    /// KRI-306: Vertical / Landscape and Black bars / Crop for the finished video.
    case videoShape

    var id: String {
        switch self {
        case .tool(let tool): return "tool-\(tool.rawValue)"
        case .selection(let selection): return "selection-\(selection.kind.rawValue)-\(selection.id)"
        case .crop(let selection): return "crop-\(selection.kind.rawValue)-\(selection.id)"
        case .tilt(let selection): return "tilt-\(selection.kind.rawValue)-\(selection.id)"
        case .dim(let selection): return "dim-\(selection.kind.rawValue)-\(selection.id)"
        case .sourceWindow(let selection): return "range-\(selection.kind.rawValue)-\(selection.id)"
        case .videoShape: return "video-shape"
        }
    }

    var title: String {
        switch self {
        case .tool(let tool): return tool.title
        case .selection(let selection):
            switch selection.kind {
            case .clip: return String(localized: "Clip", comment: "Kind of timeline item")
            case .text: return String(localized: "Text", comment: "Kind of timeline item")
            case .captionCue: return String(localized: "Caption", comment: "Kind of timeline item")
            case .captionTranslation: return String(localized: "Translated caption", comment: "Editor object name: the smaller translated line under a caption")
            case .music: return String(localized: "Music", comment: "Kind of timeline item")
            case .soundEffect: return String(localized: "Sound effect")
            case .mediaOverlay: return String(localized: "Overlay", comment: "Kind of timeline item")
            case .visualBlock, .motionScene, .cameraEffect: return String(localized: "Visual", comment: "Kind of timeline item")
            case .drawing: return String(localized: "Drawing")
            case .carousel: return String(localized: "Carousel")
            case .speakerBackgroundWindow: return String(localized: "Background", comment: "Kind of timeline item")
            case .speaker: return String(localized: "You", comment: "Timeline item: the speaker in the video")
            }
        case .crop: return String(localized: "Crop", comment: "Editor inspector title")
        case .tilt: return String(localized: "Tilt", comment: "Editor inspector title")
        case .dim: return String(localized: "Dim", comment: "Editor inspector title: darken a clip's picture")
        case .sourceWindow: return String(localized: "Range", comment: "Editor inspector title: the part of the source clip used")
        case .videoShape: return String(localized: "Video shape")
        }
    }

    init(tool: NativeEditorTool) {
        self = .tool(tool)
    }
}

private struct NativeEditorInspectorView: View {
    let inspector: NativeEditorInspector
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var uploads: BackgroundUploadCoordinator
    let projectID: UUID
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                switch inspector {
                case .tool(.kria): NativeKriaInspector(session: session)
                case .tool(.text): NativeTextInspector(session: session)
                case .tool(.captions): NativeCaptionsInspector(session: session)
                case .tool(.visuals): NativeEffectBrowserInspector(session: session, kinds: [.visualBlock, .motionScene, .cameraEffect, .carousel], title: String(localized: "Visual lanes"))
                case .tool(.sounds): NativeSoundsInspector(session: session)
                case .tool: NativeEditorUnavailableView(title: String(localized: "Editor"), reason: String(localized: "This tool is not available for the current render."), systemImage: "lock")
                case .selection(let selection): NativeSelectionInspector(selection: selection, session: session)
                case .crop(let selection): NativeCropSheet(session: session, selection: selection, embedded: true, cancellable: true)
                case .tilt(let selection): NativeTiltSheet(session: session, uploads: uploads, projectID: projectID, selection: selection)
                case .dim(let selection): NativeDimSheet(session: session, selection: selection)
                case .sourceWindow(let selection): NativeSourceWindowSheet(session: session, selection: selection, embedded: true)
                case .videoShape: NativeVideoShapeInspector(session: session)
                }
            }
            .navigationTitle(inspector.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .accessibilityIdentifier("native-editor-inspector-done")
                }
            }
        }
        .tint(KriaColor.ink)
        .onDisappear { session.endTransaction() }
    }
}

private struct NativeKriaInspector: View {
    @ObservedObject var session: NativeEditorSession

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("A considered next move")
                    .font(KriaFont.headline(29))
                NativeProposalCard(title: String(localized: "Give the story a starting point"), detail: String(localized: "Add a clean text hook to the opening frame."), actionTitle: String(localized: "Add hook")) {
                    session.addText()
                }
                .disabled(!session.canEditText)
                NativeProposalCard(title: String(localized: "Make speech easier to follow"), detail: String(localized: "Turn on captions so the cut still works without sound."), actionTitle: session.draft.captions.enabled ? String(localized: "Captions on") : String(localized: "Turn on captions")) {
                    if !session.draft.captions.enabled { session.toggleCaptions() }
                }
                // toggleCaptions() writes caption_meta ("enabled"), so this is
                // gated by the meta capability (KRI-216), not the coarse
                // canEditCaptions, which can be true from cues alone.
                .disabled(!session.canEditCaptionMeta)
                NativeDocumentInspector(session: session)
            }
            .padding(24)
        }
    }
}

private struct NativeProposalCard: View {
    let title: String
    let detail: String
    let actionTitle: String
    let action: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).font(KriaFont.body(16).weight(.semibold))
            Text(detail).font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
            Button(actionTitle, action: action)
                .buttonStyle(KriaSecondaryButtonStyle())
                .accessibilityIdentifier("native-editor-proposal-\(actionTitle.lowercased().replacingOccurrences(of: " ", with: "-"))")
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.softZinc)
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}

private struct NativeTextInspector: View {
    @ObservedObject var session: NativeEditorSession
    @State private var newText = "Your story"
    @State private var editingTextID: UUID?

    var body: some View {
        Form {
            Section("Add text") {
                TextField("Write a short line", text: $newText)
                    .accessibilityIdentifier("native-editor-text-input")
                Button("Add text to preview") {
                    session.addText(content: newText)
                    newText = "Your story"
                }
                .buttonStyle(KriaPrimaryButtonStyle())
                .disabled(newText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .accessibilityIdentifier("native-editor-add-text")
            }
            .disabled(!session.canEditText)
            if !session.canEditText {
                Section { Label("Text editing is unavailable for this render.", systemImage: "lock") }
            }
            Section("Existing text") {
                if session.draft.text.isEmpty {
                    Text("No text layers yet. Add one above, then adjust its style below.")
                        .foregroundStyle(KriaColor.zinc)
                } else {
                    ForEach(session.draft.text) { layer in
                        Text(layer.content)
                            .font(KriaFont.body(15).weight(.medium))
                            .contentShape(Rectangle())
                            .onTapGesture { editingTextID = layer.id }
                            .accessibilityIdentifier("native-editor-text-\(layer.id.uuidString)")
                    }
                    Text("Tap a line to select it. Content editing is kept local until you save the draft.")
                        .font(KriaFont.body(12))
                        .foregroundStyle(KriaColor.zinc)
                }
            }
        }
        .sheet(item: Binding(get: { editingTextID.map { NativeTextEditItem(id: $0) } }, set: { editingTextID = $0?.id })) { item in
            NativeTextEditSheet(session: session, layerID: item.id)
        }
    }
}

private struct NativeTextEditItem: Identifiable { let id: UUID }

private struct NativeTextEditSheet: View {
    @ObservedObject var session: NativeEditorSession
    let layerID: UUID
    @Environment(\.dismiss) private var dismiss
    @State private var value = ""

    var body: some View {
        NavigationStack {
            Form { TextField("Text", text: $value, axis: .vertical).lineLimit(1...4).accessibilityIdentifier("native-editor-edit-text-input") }
                .navigationTitle("Edit text")
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { apply(); dismiss() } } }
                .task { value = session.draft.text.first(where: { $0.id == layerID })?.content ?? "" }
        }
    }

    private func apply() {
        session.updateText(id: layerID, content: value)
    }
}

private struct NativeCaptionsInspector: View {
    @ObservedObject var session: NativeEditorSession

    var body: some View {
        Form {
            Section {
                // toggleCaptions()/setCaptionStyle() both write caption_meta,
                // so these are gated by the meta capability (KRI-216) rather
                // than the coarse canEditCaptions.
                Toggle("Captions", isOn: Binding(get: { session.draft.captions.enabled }, set: { _ in session.toggleCaptions() }))
                    .disabled(!session.canEditCaptionMeta)
                    .accessibilityIdentifier("native-editor-captions-toggle")
            } footer: {
                Text("Captions stay synchronized to the cut. Toggle them on to preview the readable version.")
            }
            Section("Style") {
                Picker("Caption style", selection: Binding(
                    get: { session.captionDisplay }, set: { session.setCaptionStyle($0.rawValue) }
                )) {
                    ForEach(session.availableCaptionDisplays, id: \.self) { Text(verbatim: $0.title).tag($0) }
                }
                .pickerStyle(.menu)
                    .disabled(!session.canEditCaptionMeta)
                    .accessibilityIdentifier("native-editor-caption-style")
            }
            if !session.canEditCaptionMeta {
                Section { Label("This video has no caption-safe render base, so caption changes are unavailable.", systemImage: "lock") }
            }
        }
    }
}

private struct NativeSoundsInspector: View {
    @ObservedObject var session: NativeEditorSession
    @StateObject private var panelDrafts = NativeEditorPanelDrafts()
    var body: some View {
        ScrollView { NativeSoundsControls(session: session, panelDrafts: panelDrafts).padding(24) }
    }
}

private struct NativeSoundsPanel: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var panelDrafts: NativeEditorPanelDrafts
    let onDone: () -> Void
    @StateObject private var player = NativeSfxAuditionPlayer()
    @StateObject private var waveforms = NativeSfxWaveformStore()

    private var selectedSfx: EditorTimedEffect? {
        panelDrafts.soundsTab == .effects ? NativeSoundEffectsPanelBody.selectedEffect(session) : nil
    }
    private var heading: String? { selectedSfx == nil ? String(localized: "Sounds") : String(localized: "Edit sound") }

    var body: some View {
        NativeEditorLanePanel(
            title: "Sounds", tabs: selectedSfx == nil ? [NativeSoundsTab.music, NativeSoundsTab.effects] : [],
            tab: $panelDrafts.soundsTab,
            onDone: { player.stop(); if selectedSfx != nil { session.select(nil) }; panelDrafts.sfxScreen = .home; onDone() },
            heading: heading,
            onAdd: selectedSfx == nil ? nil : { session.select(nil); panelDrafts.sfxScreen = .library },
            onDelete: selectedSfx.map { effect in { player.stop(); session.removeSoundEffect(id: effect.id); panelDrafts.sfxScreen = .home } },
            addLabel: String(localized: "Add sound"), addID: "native-editor-add-another-sfx",
            removeLabel: String(localized: "Remove sound"), removeID: "native-editor-remove-sfx"
        ) {
            switch panelDrafts.soundsTab {
            case .music: NativeSoundsControls(session: session, panelDrafts: panelDrafts)
            case .effects:
                NativeSoundEffectsPanelBody(session: session, panelDrafts: panelDrafts, player: player, waveforms: waveforms)
            }
        }
        .onChange(of: panelDrafts.soundsTab) { _, _ in player.stop(); session.songAudition.cancel() }
        .onDisappear { player.stop(); session.songAudition.cancel(); session.endTransaction() }
    }
}

private struct NativeSoundsControls: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var panelDrafts: NativeEditorPanelDrafts
    private var volume: Binding<Double> {
        Binding(get: { session.draft.music?.volume ?? 0 }, set: { session.setMusicVolume($0) })
    }
    private var musicPercent: Int { Int((volume.wrappedValue * 100).rounded()) }
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let song = session.yourSong {
                // KRI-374: the creator's own song is the soundtrack; no catalog entry, mix or alignment applies.
                NativeEditorYourSongRow(song: song, session: session)
            } else if session.userSongRemoved {
                // KRI-428: removed but unsaved. No catalog controls: the variant is reference-only, and
                // Undo (or leaving without saving) brings the song back.
                Label(session.songPlaysUnderVoice ? NativeEditorYourSong.removedUnderVoiceHelperCopy : NativeEditorYourSong.removedHelperCopy,
                      systemImage: "speaker.wave.2")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("native-editor-your-song-removed")
            } else if session.document.music == nil {
                Text("Add music").font(KriaFont.body(15).weight(.semibold))
                TextField("Music track ID", text: $panelDrafts.musicTrackID)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .padding(.horizontal, 12).frame(minHeight: 44)
                    .background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 12))
                    .disabled(!session.canEdit(.music))
                    .accessibilityIdentifier("native-editor-music-track-input")
                Button("Add music lane") {
                    session.setMusic(trackID: panelDrafts.musicTrackID.trimmingCharacters(in: .whitespacesAndNewlines))
                }
                .buttonStyle(KriaSecondaryButtonStyle())
                .disabled(!session.canEdit(.music) || panelDrafts.musicTrackID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .accessibilityIdentifier("native-editor-add-music")
            } else {
                HStack(spacing: 12) {
                    Image(systemName: "music.note").frame(width: 44, height: 44)
                        .background(KriaColor.sage, in: RoundedRectangle(cornerRadius: 12))
                        .accessibilityHidden(true)
                    Text(session.draft.music?.title ?? String(localized: "Music")).font(KriaFont.body(15).weight(.semibold))
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 44)
                NativeLabeledSlider(
                    session: session, title: String(localized: "Music"), accessibilityName: String(localized: "Music volume"),
                    value: volume, in: 0...1, step: 0.01, valueText: "\(musicPercent)%", accessibilityValue: "\(musicPercent)%",
                    identifier: "native-editor-music-volume"
                )
                .disabled(!session.canEditMix)
            }
            if session.hasOriginalAudioControl {
                NativeEditorOriginalAudioRow(session: session)
            }
            if session.yourSong == nil, !session.userSongRemoved, !session.canEditMix {
                Label("Music level is unavailable for this edit. Existing audio stays unchanged.", systemImage: "lock")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

private struct NativeStylesInspector: View {
    @ObservedObject var session: NativeEditorSession
    @State private var selected = "Fraunces"
    private var presets: [String] { NativeFontCatalog.shared.pickerFonts }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Type sets the feeling before anyone reads the words.")
                .font(KriaFont.body(15))
                .foregroundStyle(KriaColor.zinc)
            ScrollView {
                LazyVStack(spacing: 8) {
                    ForEach(presets, id: \.self) { preset in
                        Button {
                            selected = preset
                            session.setTextStyle(id: nil, style: preset)
                        } label: {
                            HStack {
                                Text(preset).font(NativeFontCatalog.shared.previewFont(preset, size: 22))
                                Spacer()
                                Image(systemName: selected == preset ? "checkmark.circle.fill" : "circle")
                            }
                            .foregroundStyle(KriaColor.ink)
                            .padding(15)
                            .background(selected == preset ? KriaColor.sage : KriaColor.softZinc)
                            .clipShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
                        }
                        .accessibilityIdentifier("native-editor-style-\(preset.lowercased())")
                        .frame(minHeight: 50)
                        .disabled(!session.canEditText)
                    }
                }
            }
            if session.draft.text.isEmpty {
                Label("Add text first to apply a type preset.", systemImage: "info.circle")
                    .font(KriaFont.body(13))
                    .foregroundStyle(KriaColor.zinc)
            }
            Spacer()
        }
        .padding(24)
        .onAppear { selected = session.draft.text.last?.style ?? "Fraunces" }
    }
}
