@preconcurrency import AVFoundation
import KriaMediaEngine
import SwiftUI

struct NativeVisualPanel: View {
    @Environment(\.nativeEditorPanelLifecycle) private var panelLifecycle
    @State private var lifecycleOwner = UUID()
    private enum LibraryTab: String, CaseIterable { case available, inVideo }
    enum Tab: String, CaseIterable { case edit = "Edit", style = "Style", animation = "Animation" }
    @State private var tab: Tab = .edit
    enum Category: String, CaseIterable { case media = "Media", cards = "Text cards", motion = "Motion", camera = "Camera FX", transitions = "Transitions" }
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var uploads: BackgroundUploadCoordinator
    @ObservedObject private var network = NetworkReachability.shared
    let projectID: UUID
    @ObservedObject var panelDrafts: NativeEditorPanelDrafts
    var sceneSets: SceneSetCoordinator? = nil
    @ObservedObject var cutaways: CutawayCoordinator
    /// KRI-1828: nil where no illustrated intro can be made and none is there.
    var openIntro: (() -> Void)? = nil
    /// KRI-1830, KRI-1831: nil outside the editor.
    var cutEffects: CutEffectCoordinator? = nil
    var loadCutEffects: () async -> Void = {}
    /// nil where Kria may not suggest anything for this video.
    var suggestions: VisualIdeasCoordinator? = nil
    var previews: VisualPreviews? = nil
    var openIdea: (VisualIdea) -> Void = { _ in }
    var chatRequest: [String: JSONValue]? = nil
    @State private var sceneSheet: VisualSceneSheet.Target?
    private var canCreateScene: Bool {
        pictureCapabilities?.scenePreviews == true && session.canEdit(.mediaOverlays) && session.overlayPlanScope != nil
    }
    var composePicture: (() -> Void)? = nil
    var onPlaced: (() -> Void)? = nil
    let onDone: () -> Void
    @EnvironmentObject private var auth: AuthStore
    @Environment(\.dynamicTypeSize) private var typeSize
    private var picks: Set<String> {
        get { panelDrafts.selectedVisualIDs.intersection(session.visualLibrary.map(\.id)) }
        nonmutating set { panelDrafts.selectedVisualIDs = newValue }
    }
    @State private var chosenLibraryTab: Bool?
    private var inVideo: Bool {
        get { chosenLibraryTab ?? (picks.isEmpty && available.isEmpty && !placedItems.isEmpty) }
        nonmutating set { chosenLibraryTab = newValue }
    }
    @State private var adding = false
    @State private var showsTools = false
    @State private var placing = false
    @State private var findingCard = false
    @State private var manualAssetID: String?
    @State private var hintFingerprint: String?
    @State private var placementError: String?
    @State private var choosingCreation = false
    @State private var newPicture: GeneratedMediaDraft?
    @State private var showsGenerator = false
    @State private var showsJokes = false
    @State private var showsCutIdeas = false
    @State private var showsImporter = false
    private enum AnimationScope: String { case one, all }
    @StateObject private var animationClock = NativeTextAnimationPreviewClock()
    @Environment(\.nativeEditorPanelContentWidth) private var panelWidth
    @State private var batchTargets: Set<EditorSelection>?
    @State private var importBaseline: Set<String>?
    @State private var trackedImportIDs: Set<String> = []
    @State private var variation: VisualVariation?
    @State private var pictureCapabilities: CreationCapabilities?
    private struct VisualVariation: Identifiable {
        let id = UUID()
        let draft: GeneratedMediaDraft
        let target: EditorSelection
        let originalID: String
        let scope: String
        let itemID: String
    }
    private var eligibleAnimations: Set<EditorSelection> {
        Set(placedItems.map(\.selection).filter { target in
            session.canStyleVisual(target) && (target.kind == .visualBlock ? session.canAuthorVisuals : session.canEdit(session.mediaOverlaySection(id: target.id)))
        })
    }
    private var selectedAsset: CreationVisual? {
        guard let selected, let item = placedItems.first(where: { $0.selection == selected }) else { return nil }
        return session.visualLibrary.first { $0.id == assetID(item) }
    }
    @FocusState private var editingText: Bool
    private let visualKinds: Set<EditorSelectionKind> = [.mediaOverlay, .visualBlock, .motionScene, .cameraEffect]
    private var selected: EditorSelection? { session.selection.flatMap { visualKinds.contains($0.kind) ? $0 : nil } }
    /// A Talking picture card can still turn when the rest of the style is closed (KRI-1141).
    private var styleUnavailableNote: String {
        if selected.map(session.visualStyleNeedsOnTop) ?? false {
            return String(localized: "Zoom and animation work on a picture on top of the video. Set Display to Overlay to animate this one.")
        }
        let canTurn = selected.map { session.canRotateVisual($0) } ?? false
        if canTurn { return String(localized: "Zoom, fit and animation aren’t available for this edit yet. Placement, timing and rotation are still editable.") }
        return String(localized: "Advanced visual editing isn’t available for this edit yet. Placement and timing are still editable.")
    }
    private var raw: [String: JSONValue] { selected.flatMap(session.visualRaw) ?? [:] }
    private var block: EditorVisualBlock? { session.document.visualBlocks.first { $0.id == selected?.id } }
    private var cardElement: EditorTextElement? {
        guard let block, block.kind == "text_card" else { return nil }
        return session.document.textElements.first { $0.raw["visual_block_id"] == .string(block.id) }
    }
    private var style: [String: JSONValue] { NativeVisualAuthoring.style(for: raw) }
    private var animation: [String: JSONValue] { style["animation"]?.objectValue ?? [:] }
    private var mediaSelected: Bool { selected?.kind == .mediaOverlay || block?.kind == "media" }
    private var sceneSegmentSelected: Bool { session.isSceneSegment(selected) }
    private var canEditSelection: Bool {
        switch selected?.kind {
        case .mediaOverlay: return selected.map { session.canEdit(session.mediaOverlaySection(id: $0.id)) && !session.isSceneSegment($0) } ?? false
        case .visualBlock: return session.canEdit(.visualBlocks)
        case .motionScene: return session.canEdit(.motionScenes)
        case .cameraEffect: return session.canEdit(.cameraEffects)
        default: return false
        }
    }

    private var editorTabs: [Tab] {
        guard selected != nil, !sceneSegmentSelected else { return [] }
        if mediaSelected { return [.edit, .style, .animation] }
        return cardElement != nil ? [.edit, .animation] : [.edit]
    }
    // Transitions is the one Visuals category deliberately available on
    // device: unlike cards/motion/camera (not phone-compiled at all),
    // transitions already are (NativeEditorRenderCompiler maps crossfade/
    // dip_to_black/flash). Hidden entirely -- not shown-disabled -- when the
    // capability is closed or there are fewer than 2 active clips (no
    // boundary to set).
    private var transitionsCategoryAvailable: Bool {
        session.canEditOperation(["clips.transitions"], section: .timeline) && session.document.clips.count > 1
    }
    private var availableCategories: [Category] {
        let base: [Category] = session.rendersOnDevice ? [.media] : [.media, .cards, .motion, .camera]
        return transitionsCategoryAvailable ? base + [.transitions] : base
    }
    // nil falls back to NativeEditorLanePanel's own "Visuals" title. "Add
    // visual" is specific to the Media category's add flow -- it shouldn't
    // show while browsing Cards/Motion/Camera FX/Transitions, which aren't
    // about adding a visual at all.
    private var selectedClip: Cutaway? { selected.flatMap { cutaways.cutaway(card: $0.id) } }
    /// A generated clip, or a duplicate of one: no scene route knows it.
    private var selectedIsClip: Bool { selectedClip != nil || selectedAsset.map { $0.cutaway == true || cutaways.isClip(asset: $0.id) } ?? false }

    private var editorHeading: String? {
        if let selected {
            if selectedIsClip { return String(localized: "Edit clip") }
            if sceneSegmentSelected || selectedAsset?.generatedScene == true || sceneSets?.madeScene(card: selected.id) != nil {
                return String(localized: "Edit scene")
            }
            return String(localized: "Edit \(label(selected).lowercased())")
        }
        if showsJokes { return String(localized: "Joke clips") }
        if showsCutIdeas { return String(localized: "Transition ideas") }
        return nil
    }
    private var hasLibraryContent: Bool { !session.visualLibrary.isEmpty || !placedItems.isEmpty }
    private var addAction: (() -> Void)? {
        if selected != nil { return nil }
        guard !showsGenerator, !showsJokes, !showsCutIdeas, panelDrafts.visualCategory == .media, hasLibraryContent else { return nil }
        return { showsTools = false; adding.toggle() }
    }

    private var removeAction: (() -> Void)? {
        guard let selected, !session.isSceneSegment(selected) else { return nil }
        return { session.removeVisualSelection(selected); openLibrary() }
    }

    private func openLibrary() {
        editingText = false
        showsGenerator = false
        showsJokes = false
        showsCutIdeas = false
        showsTools = false
        adding = false
        panelDrafts.visualCategory = .media
        session.endTransaction()
        session.select(nil)
        tab = .edit
        panelDrafts.cardPreset = nil
        panelDrafts.motionPreset = nil
    }

    private var lanePanel: some View {
        NativeEditorLanePanel(title: "Visuals", tabs: editorTabs, tab: $tab, onDone: {
            editingText = false; session.endTransaction(); onDone()
        }, heading: editorHeading ?? String(localized: "Visuals"), onBack: selected == nil && !showsJokes && !showsCutIdeas ? nil : { openLibrary() }, onAdd: addAction,
            onDelete: removeAction, addLabel: String(localized: "Add visuals"),
            addID: "visuals-add-sources",
            showsHeader: !showsGenerator || selected != nil) {
            VStack(spacing: 12) {
                if findingCard || (session.isAddingVisual && !placing) { KriaWorkStatus(title: String(localized: "Opening visual…")).frame(minHeight: 44) }
                ForEach(session.pendingEditorImports.filter { $0.lane == .visual }) { pending in
                    HStack(spacing: 8) {
                        if pending.status == "failed" { Image(systemName: "exclamationmark.circle").foregroundStyle(KriaColor.failureText) }
                        else { KriaActivity(size: 16) }
                        Text(pending.status == "failed" ? (pending.error ?? String(localized: "Couldn’t prepare visual.")) : String(localized: "Preparing visual import…"))
                            .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                        Spacer()
                        if pending.status == "failed" && pending.retryable {
                            Button("Retry") { Task { await session.retryPendingEditorImport(pending) } }
                                .font(KriaFont.body(12)).frame(minHeight: 44)
                        }
                        Button("Remove", role: .destructive) { Task { await session.dismissPendingEditorImport(pending) } }
                            .font(KriaFont.body(12)).frame(minHeight: 44)
                    }
                    .accessibilityIdentifier("native-editor-pending-visual-import")
                }
                if selected == nil {
                    if showsGenerator {
                        NativeOverlayGenerationPanel(session: session, onBack: { showsGenerator = false }, onClose: onDone, onPicturesReady: { ids in
                            showsGenerator = false
                            panelDrafts.selectedVisualIDs.formUnion(ids)
                            inVideo = false
                            Task { await session.refreshVisualLibrary() }
                        }, onReference: { showsImporter = true }, onAdded: { row in
                            showsGenerator = false
                            session.select(.init(kind: row.kind == .text ? .text : .visualBlock, id: row.id))
                        })
                    } else if showsJokes {
                        JokeList(session: session, clips: cutaways, open: openJokeClip)
                    } else if showsCutIdeas, let cutEffects {
                        CutEffectLibrary(session: session, effects: cutEffects, load: loadCutEffects)
                    } else {
                        if let suggestions, let previews, panelDrafts.visualCategory == .media { VisualIdeasShelf(suggestions: suggestions, previews: previews, open: openIdea) }
                        if offersJokes { jokesRow }
                        if offersCutIdeas { cutIdeasRow }
                        browse
                    }
                } else if sceneSegmentSelected {
                    if let sceneSets, let selected { SceneCardChanges(coordinator: sceneSets, card: selected.id) }
                    // KRI-1737: the take pauses for this scene; nothing here moves or changes it. KRI-1790: unlike a scene
                    // over the video it has no trim handles, because the pause is always the whole scene.
                    Text("This scene plays as its own part of the video, so it keeps its whole length. To take it out, use Undo or ask Kria.")
                        .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityIdentifier("native-editor-scene-segment-locked")
                } else {
                    switch tab {
                    case .edit:
                        if let selected, selected.kind == .mediaOverlay {
                            let scene = selectedAsset?.generatedScene == true && !selectedIsClip && !cutaways.isReading
                            if let clip = selectedClip {
                                CutawayVersions(session: session, clips: cutaways, clip: clip, shownAssetID: selectedAsset?.id).id(clip.id)
                            }
                            if (scene || sceneSets?.madeScene(card: selected.id) != nil) && canEditSelection {
                                displayPicker(selected)
                            }
                            if let sceneSets {
                                SceneCardChanges(versionName: scene ? selectedAsset?.displayName : nil,
                                                 coordinator: sceneSets, card: selected.id).id(selected.id)
                            }
                        }
                        placement
                    case .style:
                        if let selected, mediaSelected { mediaStyle(selected).disabled(!canEditSelection) }
                    case .animation: animations
                    }
                }
                // KRI-1264: a Talking card that zooms and animates has only its fit closed, and the Fit row says so.
                if tab != .edit && mediaSelected && !sceneSegmentSelected && !(selected.map { session.canStyleVisual($0) } ?? false) {
                    Text(styleUnavailableNote)
                        .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                        .accessibilityIdentifier("native-editor-visual-style-unavailable")
                }
                if let error = session.visualError {
                    Text(error).foregroundStyle(KriaColor.failureText).font(KriaFont.body(12))
                        .accessibilityIdentifier("native-editor-visual-error")
                }
            }
        }
    }

    var body: some View {
        ScrollViewReader { scroll in
            lanePanel.onChange(of: adding) { _, isOpen in
                if isOpen { scroll.scrollTo("visual-library-tabs", anchor: .top) }
            }
            .task(id: cutaways.isLoaded) {
                if cutaways.isLoaded, session.isTalkingEdit { await cutaways.loadJokes() }
            }
            // Whether the page is offered is the server's answer.
            .task { if cutEffects?.isConfigured == false { await loadCutEffects() } }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if selected == nil, !showsGenerator, !showsJokes, !showsCutIdeas, panelDrafts.visualCategory == .media, !inVideo, !picks.isEmpty {
                placementBar
            }
        }
        .onChange(of: session.document, initial: true) { _, _ in hintFingerprint = try? session.overlayDocumentFingerprint() }
        .onChange(of: session.reviewLibraryIDs, initial: true) { _, ids in
            guard session.hasReviewLibrarySelection, let ids else { return }
            openLibrary()
            panelDrafts.visualCategory = .media
            showsGenerator = false
            inVideo = false
            manualAssetID = nil
            panelDrafts.selectedVisualIDs.formUnion(ids)
            session.reviewLibraryIDs = nil
            Task {
                await session.refreshVisualLibrary()
                if ids.count == 1, let id = ids.first {
                    let matches = placedItems.filter { assetID($0) == id }
                    if matches.count == 1, let use = matches.first { picks.remove(id); session.select(use) }
                }
            }
        }
        .confirmationDialog("Create with Kria", isPresented: $choosingCreation, titleVisibility: .visible) {
            if canCreatePicture {
                Button("Picture") { createPicture() }
            }
            if canCreateScene { Button("Animated scene") { showScene() } }
        }
        .sheet(item: $sceneSheet) { target in
            VisualSceneSheet(session: session, target: target) {
                sceneSheet = nil
                tab = .edit
                onPlaced?()
            }
        }
        .task(id: session.sceneToOpen) {
            guard let scene = session.sceneToOpen else { return }
            await openChatScene(scene)
        }
        .task(id: session.clipToOpen) {
            guard let card = session.clipToOpen else { return }
            await openChatClip(card)
        }
        .sheet(item: $newPicture) { draft in
            if let itemID = session.visualItemID {
                GeneratedMediaSheet(itemID: itemID, draft: draft, accepted: { newPicture = nil }, useImage: { operation in
                    guard let id = operation.assetID, session.visualItemID == itemID else { throw APIError.conflict }
                    await session.refreshVisualLibrary()
                    panelDrafts.selectedVisualIDs.insert(id)
                    inVideo = false
                }, useLabel: String(localized: "Save to Visuals"), apiOverride: session.overlayGenerationAPI)
            }
        }
        .onChange(of: variationSource, initial: true) { _, source in
            guard let source, let asset = selectedAsset, let caps = pictureCapabilities else { variation = nil; return }
            if variation?.target != source.target || variation?.originalID != asset.id || variation?.scope != source.scope {
                startVariation(asset, target: source.target, scope: source.scope, itemID: source.itemID, capabilities: caps)
            }
        }
        .task(id: chatRequest) {
            guard let request = chatRequest else { return }
            // The panel and chat can open the same project at once.
            while session.visualLibraryLoading, !Task.isCancelled { try? await Task.sleep(for: .milliseconds(80)) }
            guard !Task.isCancelled else { return }
            await session.refreshVisualLibrary()
            guard !Task.isCancelled else { return }
            guard let itemID = session.visualItemID, request["item_id"]?.stringValue?.caseInsensitiveCompare(itemID) == .orderedSame, let scope = session.overlayPlanScope,
                  let job = request["job_id"]?.stringValue, let variant = request["variant_id"]?.stringValue,
                  scope.caseInsensitiveCompare([itemID, job, variant].joined(separator: ".")) == .orderedSame else {
                session.visualError = String(localized: "This visual has changed."); return
            }
            if request["new_picture"] == .bool(true), let prompt = request["prompt"]?.stringValue, !prompt.isEmpty {
                guard let caps = try? await session.overlayGenerationAPI?.creationCapabilities(), caps.generatedImages == true,
                      !Task.isCancelled, session.overlayPlanScope == scope else { session.visualError = String(localized: "This visual is unavailable."); return }
                openLibrary()
                openPicturePrompt(itemID: itemID, prompt: prompt)
                return
            }
            if let requested = request["asset_ids"]?.arrayValue?.compactMap(\.stringValue) {
                let ids = Set(requested)
                let available = Set(session.visualLibrary.filter { $0.status == "ready" && ($0.generatedScene == true ? session.canEdit(.mediaOverlays) : session.canAuthorVisuals) }.map(\.id))
                guard !ids.isEmpty, ids.isSubset(of: available) else { session.visualError = String(localized: "This visual is unavailable."); return }
                openLibrary(); panelDrafts.selectedVisualIDs = ids; inVideo = false
                return
            }
            guard let id = request["placement_id"]?.stringValue, let original = request["asset_id"]?.stringValue,
                  let target = placedItems.first(where: { $0.id == id && assetID($0)?.caseInsensitiveCompare(original) == .orderedSame }),
                  !session.isSceneSegment(target.selection) else {
                session.visualError = String(localized: "This visual has changed."); return
            }
            let api = session.overlayGenerationAPI
            guard let library = try? await api?.visuals(itemID: itemID),
                  let caps = try? await api?.creationCapabilities(), !Task.isCancelled,
                  let asset = library.assets.first(where: { $0.id == original && $0.kind == "image" }),
                  (asset.generationPrompt != nil && caps.generatedImages == true) || caps.generatedImageEditing == true
            else { session.visualError = String(localized: "This visual is unavailable."); return }
            pictureCapabilities = caps
            session.select(target)
            tab = .edit
            startVariation(asset, target: target.selection, scope: scope, itemID: itemID, capabilities: caps,
                           prompt: request["prompt"]?.stringValue)
        }
        .task(id: raw["src_gcs_path"]?.stringValue) {
            guard let selected, selectedClip != nil || sceneSets?.madeScene(card: selected.id) != nil, selectedAsset == nil else { return }
            await session.refreshVisualLibrary()
        }
        .task(id: selected) {
            if pictureCapabilities == nil { pictureCapabilities = try? await session.overlayGenerationAPI?.creationCapabilities() }
        }
        .onChange(of: session.visualLibrary.map(\.id)) { old, new in
            guard let baseline = importBaseline else { return }
            let added = Set(new).subtracting(baseline).intersection(trackedImportIDs)
            if !added.isEmpty { panelDrafts.selectedVisualIDs.formUnion(added); importBaseline?.formUnion(added); trackedImportIDs.subtract(added); inVideo = false }
        }
        .onChange(of: trackedImportIDs) { _, ids in
            if let baseline = importBaseline {
                let ready = ids.intersection(session.visualLibrary.map(\.id)).subtracting(baseline)
                if !ready.isEmpty { panelDrafts.selectedVisualIDs.formUnion(ready); importBaseline?.formUnion(ready); trackedImportIDs.subtract(ready); inVideo = false }
            }
        }
        .sheet(isPresented: $showsImporter, onDismiss: { Task { await session.refreshVisualLibrary() } }) { visualImporter }
        .onChange(of: uploads.records) { old, new in
            if importBaseline != nil { trackedImportIDs.formUnion((old + new).filter { $0.projectID == projectID && $0.role == .visual && $0.itemID == session.visualItemID }.compactMap(\.visualReservationID)) }
            Task { await session.refreshVisualLibrary() }
        }
        // Un-choosing a visual in the picker removes it server-side without touching `records`.
        .onChange(of: uploads.photoSelections) { _, new in
            if importBaseline != nil, let entries = new[projectID.uuidString]?.entries.values { trackedImportIDs.formUnion(entries.filter { $0.role == .visual && $0.itemID == session.visualItemID }.compactMap(\.mediaID)) }
            Task { await session.refreshVisualLibrary() }
        }
        .task {
            await session.pollVisualLibrary()
            // Pending assets may finish analysis after the upload record is
            // removed, and transient failures retry on their own while polled.
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(3)) } catch { return }
                if session.visualLibraryNeedsPolling { await session.pollVisualLibrary() }
            }
        }
        .onChange(of: session.wantsKriaOverlayChoice, initial: true) { _, wanted in
            guard wanted else { return }
            openLibrary()
            panelDrafts.visualCategory = .media
            showsGenerator = true
        }
        .onChange(of: selected) { _, _ in
            editingText = false
            batchTargets = nil
            tab = .edit
        }
        .onChange(of: editingText) { _, focused in
            if focused { session.beginTransaction() } else { session.endTransaction() }
        }
        .onChange(of: tab) { _, _ in editingText = false; session.endTransaction() }
        .onAppear {
            panelLifecycle?.register(owner: lifecycleOwner) { editingText = false; session.endTransaction() }
        }
        .onDisappear {
            panelLifecycle?.unregister(owner: lifecycleOwner)
            session.endTransaction()
        }
    }

    private var visualImporter: some View {
        NavigationStack {
            ScrollView {
                FootagePickerView(
                    projectID: projectID,
                    uploads: uploads,
                    maximumClipCount: session.visualLibraryLimit,
                    attachedClipCount: session.visualLibrary.count,
                    attachedMediaIDs: Set(session.visualLibrary.map(\.id)),
                    role: .visual,
                    itemID: session.visualItemID,
                    onSelectionCompleted: { showsImporter = false },
                    showsHeading: false,
                    controls: .sources,
                    showsReadyDestinationMessage: false
                )
                .padding(16)
            }
            .navigationTitle("Add photo or video")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { showsImporter = false }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private var browse: some View {
        VStack(spacing: 12) {
            if panelDrafts.visualCategory != .media {
                HStack {
                    Text(String(localized: String.LocalizationValue(panelDrafts.visualCategory.rawValue))).font(.headline)
                    Spacer()
                    toolsMenu
                }
                if showsTools { toolChoices }
            }
            switch panelDrafts.visualCategory {
            case .media: mediaLibrary
            case .cards: cards
            case .motion: motion
            case .camera: camera
            case .transitions: transitionsCategory
            }

        }
    }

    private var toolsMenu: some View {
        Button { showsTools.toggle() } label: {
            Text("More tools").frame(minHeight: 44)
        }
        .accessibilityLabel("More tools")
        .accessibilityIdentifier("visuals-tools")
    }

    private var toolChoices: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(availableCategories.filter { $0 != panelDrafts.visualCategory }, id: \.self) { category in
                Button {
                    panelDrafts.visualCategory = category
                    panelDrafts.cardPreset = nil
                    panelDrafts.motionPreset = nil
                    showsTools = false
                } label: {
                    Text(category == .media ? String(localized: "Photos and videos") : String(localized: String.LocalizationValue(category.rawValue)))
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
            }
        }
    }

    private var placedItems: [NativeEditorTimelineItem] {
        session.timelineItems.filter { item in
            item.kind == .mediaOverlay || (item.kind == .visualBlock && session.document.visualBlocks.contains { $0.id == item.id && $0.kind == "media" })
        }.sorted { ($0.start, $0.id) < ($1.start, $1.id) }
    }

    private func assetID(_ item: NativeEditorTimelineItem) -> String? {
        guard let raw = session.visualRaw(item.selection) else { return nil }
        if let id = (raw["asset_id"] ?? raw["media_asset_id"] ?? raw["media_id"])?.stringValue { return id }
        guard let path = (raw["src_gcs_path"] ?? raw["gcs_path"])?.stringValue else { return nil }
        return session.visualLibrary.first { $0.gcsPath == path }?.id
    }
    private var placedIDs: Set<String> { Set(placedItems.compactMap(assetID)) }
    private var available: [CreationVisual] {
        let used = placedIDs
        return session.visualLibrary.filter { !used.contains($0.id) }
    }

    private var canCreatePicture: Bool { session.canGenerateOverlayPlan || pictureCapabilities?.generatedImages == true }

    private func showScene(_ assetID: String? = nil) {
        guard let scope = session.overlayPlanScope, let item = session.visualItemID else { return }
        session.pausePlayback()
        inVideo = false
        sceneSheet = .init(threadID: projectID, itemID: item, scope: scope, assetID: assetID,
                           account: auth.localStorageIdentity, start: session.currentTime)
    }

    /// A joke needs her speaking to the camera, and a server that lists the ideas (KRI-1826).
    private var offersJokes: Bool { panelDrafts.visualCategory == .media && session.isTalkingEdit && cutaways.jokeIdeas != nil }

    private var jokesRow: some View {
        NativeEditorDestinationRow(title: String(localized: "Joke clips"), identifier: "visuals-jokes") {
            showsTools = false
            adding = false
            showsJokes = true
        }
    }

    private var offersCutIdeas: Bool {
        panelDrafts.visualCategory == .media && session.canHaveCutEffects && (cutEffects?.transitions != nil || cutEffects?.loop != nil)
    }

    private var cutIdeasRow: some View {
        NativeEditorDestinationRow(title: String(localized: "Transition ideas"), identifier: "visuals-transition-ideas") {
            showsTools = false
            adding = false
            showsCutIdeas = true
        }
    }

    private func openJokeClip(_ card: String) {
        if let item = session.timelineItems.first(where: { $0.id == card }) { session.select(item) }
        else { session.visualError = String(localized: "This visual is unavailable.") }
    }

    private func openChatClip(_ card: String) async {
        let found = await placedCard(card)
        guard !Task.isCancelled else { return }
        switch found {
        case .shown(let item): session.select(item)
        case .absent: session.visualError = String(localized: "This visual is unavailable.")
        case .unread: session.visualError = String(localized: "Couldn’t open this visual. Try again.")
        }
        session.clipToOpen = nil
    }

    private func placedCard(_ id: String) async -> NativeEditorSession.PlacedCard {
        session.visualError = nil
        findingCard = true
        defer { findingCard = false }
        return await session.placedCard(id)
    }

    /// Opening the editor starts its own read of the draft, which overtakes the one above and leaves it empty-handed: look
    /// again until that read has put the clip in the timeline. The library cannot help, a clip is not one of its visuals.
    private func openSceneClip(_ scene: SceneSet.Scene, scope: String) async {
        for attempt in 0..<20 {
            if let clip = scene.placementID.flatMap(session.sceneClipItem(slotID:)) {
                session.select(clip)
                return
            }
            if attempt > 0, attempt.isMultiple(of: 5) { await session.synchronizePromptRevision() }
            try? await Task.sleep(for: .milliseconds(250))
            guard !Task.isCancelled, session.overlayPlanScope == scope else { return }
        }
        session.visualError = String(localized: "This visual is unavailable.")
    }

    private func openChatScene(_ scene: SceneSet.Scene) async {
        guard let scope = session.overlayPlanScope, let itemID = session.visualItemID else { return }
        defer { if session.sceneToOpen == scene && !Task.isCancelled { session.sceneToOpen = nil } }
        if scene.mode == .clip {
            await session.synchronizePromptRevision()
            guard !Task.isCancelled, session.overlayPlanScope == scope else { return }
            await openSceneClip(scene, scope: scope)
            return
        }
        if let placement = scene.placementID {
            let found = await placedCard(placement)
            guard !Task.isCancelled, session.overlayPlanScope == scope else { return }
            switch found {
            case .shown(let item): session.select(item); return
            case .unread: session.visualError = String(localized: "Couldn’t open this visual. Try again."); return
            case .absent: break  // It was taken out of the video, so it can be added again.
            }
        } else {
            await session.synchronizePromptRevision()
            guard !Task.isCancelled, session.overlayPlanScope == scope else { return }
        }
        guard let operation = scene.operationID, let api = session.overlayGenerationAPI else {
            session.visualError = String(localized: "This visual is unavailable.")
            return
        }
        do {
            let response = try await api.sceneAsset(itemID: itemID, operationID: operation)
            guard let assetID = response.assetID, response.state == .ready else { throw APIError.invalidResponse }
            _ = try await session.sceneAssetInLibrary(assetID)
            guard session.overlayPlanScope == scope, !Task.isCancelled else { return }
            if let existing = placedItems.first(where: { self.assetID($0) == assetID }) {
                session.select(existing)
            } else if session.canEdit(.mediaOverlays) {
                showScene(assetID)
            } else {
                session.visualError = String(localized: "This visual is unavailable.")
            }
        } catch {
            if !Task.isCancelled { session.visualError = String(localized: "Couldn’t open this visual. Try again.") }
        }
    }

    private func createPicture() {
        if let composePicture { composePicture(); return }
        if session.canGenerateOverlayPlan { showsGenerator = true; return }
        guard let itemID = session.visualItemID else { return }
        openPicturePrompt(itemID: itemID)
    }

    private func openPicturePrompt(itemID: String, prompt: String = "") {
        let draft = GeneratedMediaDraft(capability: .image)
        draft.prompt = prompt
        let key = prompt.isEmpty ? "visual-library" : "chat-" + OverlayProposal.stableID(prompt).uuidString
        if let account = auth.localStorageIdentity { draft.configureRecovery(accountID: account, itemID: itemID, placementID: key) }
        newPicture = draft
    }

    @ViewBuilder private var sourceButtons: some View {
        NativeEditorDestinationRow(title: String(localized: "From Photos or Files"), identifier: "native-editor-import-visual") {
            importBaseline = Set(session.visualLibrary.map(\.id)); adding = false; showsImporter = true
        }.disabled(!session.canImportVisuals)
        if canCreatePicture || canCreateScene {
            NativeEditorDestinationRow(title: String(localized: "Create with Kria"), identifier: "native-editor-generate-media") {
                adding = false
                if canCreateScene { choosingCreation = true } else { createPicture() }
            }
        }
        if let openIntro {
            NativeEditorDestinationRow(title: String(localized: "Opening"), identifier: "native-editor-open-intro") {
                adding = false
                openIntro()
            }
        }
    }

    private func hint(_ id: String) -> VisualSpeechHint? {
        guard let account = auth.localStorageIdentity, let scope = session.overlayPlanScope else { return nil }
        return VisualSpeechHint.read(account: account, scope: scope, asset: id)
    }

    private func stamp(_ seconds: Double) -> String {
        Duration.seconds(seconds).formatted(.time(pattern: .minuteSecond))
    }
    private var mediaLibrary: some View {
        VStack(alignment: .leading, spacing: 12) {
            if hasLibraryContent {
                HStack(spacing: 6) {
                    NativeEditorPanelTabs(tabs: LibraryTab.allCases,
                        selection: Binding(get: { inVideo ? .inVideo : .available }, set: { inVideo = $0 == .inVideo }),
                        accessibilityPrefix: "visuals-library", title: { tab in
                            tab == .available ? String(localized: "Library") : String(localized: "In video · \(placedItems.count)")
                        })
                }.id("visual-library-tabs")
                if adding {
                    sourceButtons
                    if availableCategories.count > 1 { toolsMenu }
                }
            }
            if showsTools { toolChoices }
            if inVideo {
                if placedItems.isEmpty { Text("No visuals in this video yet.").foregroundStyle(KriaColor.mutedInk) }
                ForEach(placedItems, id: \.selection) { item in
                    Button {
                        session.select(item)
                    } label: {
                        HStack {
                            if let asset = session.visualLibrary.first(where: { $0.id == assetID(item) }) {
                                NativeVisualThumbnail(asset: asset).frame(width: 44,height: 44).clipped()
                                Text(asset.displayName)
                            } else { Text("Visual") }
                            Spacer()
                            Text(stamp(item.start)).monospacedDigit()
                            Image(systemName: "chevron.right")
                        }.frame(minHeight: 44)
                    }.accessibilityIdentifier("visuals-placement-" + item.id)
                }
            } else {
                if let message = session.visualImportUnavailableMessage { Text(message).foregroundStyle(KriaColor.mutedInk) }
                if let summary = VisualPreparationSummary(assets: session.visualLibrary, uploading: uploads.activeUploadCount(projectID: projectID, role: .visual), online: network.isOnline, slowIDs: session.visualPreparation.slowIDs, surface: .editorLibrary) {
                    VisualPreparationSummaryView(summary: summary)
                }
                if session.visualLibraryLoading && session.visualLibrary.isEmpty { KriaContentSkeleton(layout: .visuals, label: "Loading visuals…") }
                else if session.visualLibrary.isEmpty && placedItems.isEmpty {
                    sourceButtons
                    if availableCategories.count > 1 { toolsMenu }
                }
                let columns = typeSize.isAccessibilitySize ? 1 : 3
                let assets = session.visualLibrary
                Grid(alignment: .top, horizontalSpacing: 10, verticalSpacing: 12) {
                    ForEach(Array(stride(from: 0, to: assets.count, by: columns)), id: \.self) { start in
                        GridRow {
                            ForEach(0..<columns, id: \.self) { column in
                                if start + column < assets.count { libraryTile(assets[start + column]) }
                                else { Color.clear.frame(maxWidth: .infinity, minHeight: 1) }
                            }
                        }
                    }
                }
                if session.visualError != nil { Button("Retry loading visuals") { Task { await session.refreshVisualLibrary() } } }
            }
        }
    }

    private func libraryTile(_ asset: CreationVisual) -> some View {
        VStack {
            let selected = picks.contains(asset.id)
            Button {
                if asset.generatedScene == true { showScene(asset.id); return }
                manualAssetID = nil
                if selected { picks.remove(asset.id) } else { picks.insert(asset.id) }
                placementError = nil
            } label: {
                assetTile(asset).overlay(alignment: .topTrailing) {
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(selected ? KriaColor.ink : KriaColor.zinc)
                        .background(Circle().fill(KriaColor.paper))
                }
            }.disabled(asset.status != "ready" || placing || (asset.generatedScene == true ? !session.canEdit(.mediaOverlays) : !session.canAuthorVisuals))
            .accessibilityLabel(Self.assetAccessibilityLabel(asset, retryingAutomatically: session.visualAutoRetry.isRetryPending(asset.id)))
            .accessibilityValue(placedIDs.contains(asset.id) ? String(localized: "In video · \(placedItems.filter { assetID($0) == asset.id }.count)") : "")
            .accessibilityAddTraits(selected ? .isSelected : [])
            .accessibilityIdentifier("native-editor-add-visual-" + asset.id)
            if selected, let hint = hint(asset.id), hint.fingerprint == hintFingerprint {
                Text("\(stamp(session.overlayOutputTime(hint.start))) · “\(hint.quote)”").font(.caption)
            }
            if let unplaced = session.visualPlacementReceipt?.unplaced, let reason = unplaced[asset.id] {
                Text(Self.reasonText(reason)).font(.caption)
                switch Self.nextStep(reason) {
                case .chooseTime:
                    Button("Choose a time") { picks = [asset.id]; manualAssetID = asset.id; placementError = nil }
                        .disabled(placing)
                case .tryAgain:
                    // With the others that are still ticked, so each of them keeps its own reason and button.
                    Button("Try again") { place(picks.intersection(unplaced.keys).union([asset.id])) }
                        .disabled(placing || session.isAddingVisual)
                case nil: EmptyView()
                }
            }
            if asset.retryable == true {
                Button("Retry") { Task { await session.retryLibraryVisual(asset.id) } }
                    .disabled(!session.visualAutoRetry.canRetryManually(asset.id))
            }
        }
    }

    enum NextStep { case chooseTime, tryAgain }

    /// What gets a visual past ``reason``: its own time, or a new try for one that did not open. Nothing here helps
    /// one that is in the video or gone, or a video that is full.
    static func nextStep(_ reason: String) -> NextStep? {
        switch reason {
        case "full", "already_placed", "unavailable": nil
        case "prepare_failed": .tryAgain
        default: .chooseTime
        }
    }

    /// What the panel says when none of the visuals was added.
    static func nothingAdded(_ reasons: Set<String>) -> String {
        let steps = Set(reasons.map(nextStep))
        if steps == [.chooseTime] { return String(localized: "Nothing was added. Choose a time for each visual.") }
        if steps == [nil] { return reasons.sorted().map(reasonText).joined(separator: " · ") }
        return String(localized: "Couldn’t place these visuals. Try again or choose a time.")
    }

    private static func reasonText(_ reason: String) -> String {
        switch reason {
        case "no_speech": String(localized: "No timed speech is available.")
        case "occupied": String(localized: "That moment is already occupied.")
        case "full": String(localized: "The video is full.")
        case "timing_unavailable": String(localized: "No timed speech is available.")
        case "already_placed": String(localized: "Already in video")
        case "prepare_failed": String(localized: "Couldn’t open this visual. Try again.")
        case "unavailable": String(localized: "This visual is unavailable.")
        default: String(localized: "No matching spoken line.")
        }
    }

    private var placementBar: some View {
        VStack(spacing: 4) {
            if let placementError { Text(placementError).font(.caption).foregroundStyle(KriaColor.failureText) }
            let asset = picks.count == 1 ? session.visualLibrary.first { picks.contains($0.id) } : nil
            let reuse = asset.map { placedIDs.contains($0.id) } == true
            let choosesTime = asset != nil && manualAssetID == asset?.id && !reuse && asset?.generatedScene != true
            if !choosesTime && !reuse && asset?.generatedScene != true { smartPlaceButton }
            if choosesTime { VisualStartTime(session: session).disabled(placing || session.isAddingVisual) }
            if let asset {
                Button {
                    // Where it was when tapped: the playhead can move on while the visual is prepared.
                    let time = choosesTime ? VisualStartTime.chosen(session) : session.currentTime
                    Task {
                        guard !placing else { return }
                        placing = true
                        defer { placing = false }
                        let before = Set(placedItems.map(\.selection))
                        if placedIDs.contains(asset.id) || asset.generatedScene == true {
                            do { try await session.reuseLibraryVisual(asset, at: time) }
                            catch { placementError = String(localized: "Couldn’t place these visuals. Try again or choose a time."); return }
                        } else {
                            await session.addLibraryVisual(asset, at: time)
                            // The library's own error line can be scrolled out of sight.
                            if choosesTime { placementError = session.visualError }
                        }
                        if let placed = session.selection, !before.contains(placed), placedItems.contains(where: { $0.selection == placed }) {
                            picks.remove(asset.id)
                            self.manualAssetID = nil
                            onPlaced?()
                        }
                    }
                } label: {
                    if reuse { Label("Duplicate", systemImage: "plus.square.on.square") }
                    else if choosesTime { Text("Add to video") }
                    else { Text("Place at playhead") }
                }.frame(minHeight: 44).disabled(placing || session.isAddingVisual).accessibilityIdentifier("visuals-manual-place")
            }
        }.padding(.horizontal).background(KriaColor.paper)
    }

    @ViewBuilder private var fullScreenAction: some View {
        if let selected, selected.kind == .visualBlock, session.canMakePhotoFullScreen(blockID: selected.id) {
            Button { Task { await session.makePhotoFullScreen(blockID: selected.id) } } label: {
                Label("Make full screen", systemImage: "arrow.up.left.and.arrow.down.right")
            }
            .buttonStyle(.kriaSecondary)
            .accessibilityIdentifier("native-editor-photo-make-fullscreen")
            .disabled(session.isConvertingPhoto || session.isSaving)
        }
    }

    @ViewBuilder private var duplicateAction: some View {
        if let asset = selectedAsset, canEditSelection {
            if session.canAuthorVisuals || (asset.generatedScene == true && session.canEdit(.mediaOverlays)) {
                Button {
                    let time = session.currentTime
                    guard !placing, !session.isAddingVisual else { return }
                    placing = true
                    Task {
                        defer { placing = false }
                        do { try await session.reuseLibraryVisual(asset, at: time) }
                        catch { session.visualError = String(localized: "Couldn’t place these visuals. Try again or choose a time.") }
                    }
                } label: { Label("Duplicate", systemImage: "plus.square.on.square") }
                .buttonStyle(.kriaSecondary)
                .accessibilityIdentifier("visuals-reuse-at-time")
                .accessibilityHint(Text("Place at playhead"))
                .disabled(placing || session.isAddingVisual || session.isSaving)
            }
        }
    }

    @ViewBuilder private var selectedSourceActions: some View {
        if let asset = selectedAsset, let selected, canEditSelection {
            if asset.generatedScene == true, !selectedIsClip, !cutaways.isReading, selected.kind == .mediaOverlay,
               session.mediaOverlaySection(id: selected.id) == .mediaOverlays,
               let sceneSets {
                SceneUseLoader(session: session, coordinator: sceneSets, target: selected).id(selected)
            }
            if let edit = variation, edit.target == selected, edit.originalID == asset.id, edit.scope == session.overlayPlanScope {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Edit content").kriaType(.label).accessibilityAddTraits(.isHeader)
                    GeneratedMediaSheet(itemID: edit.itemID, draft: edit.draft, accepted: {}, useImage: { operation in
                        guard let id = operation.assetID else { throw APIError.invalidResponse }
                        try await session.replaceVisualPicture(edit.target, originalID: edit.originalID, assetID: id, scope: edit.scope)
                    }, useLabel: String(localized: "Use this version"), comparing: asset, embedded: true,
                       apiOverride: session.overlayGenerationAPI)
                    .id(edit.id)
                }
            }
        }
    }

    private struct VariationSource: Equatable {
        let target: EditorSelection
        let assetID: String
        let scope: String
        let itemID: String
    }
    private var variationSource: VariationSource? {
        guard canEditSelection, let selected, let asset = selectedAsset, asset.kind == "image",
              selected.kind == .visualBlock || (selected.kind == .mediaOverlay && session.mediaOverlaySection(id: selected.id) == .mediaOverlays),
              let scope = session.overlayPlanScope, let itemID = session.visualItemID,
              (asset.generationPrompt != nil && pictureCapabilities?.generatedImages == true) || pictureCapabilities?.generatedImageEditing == true
        else { return nil }
        return VariationSource(target: selected, assetID: asset.id, scope: scope, itemID: itemID)
    }

    private func startVariation(_ asset: CreationVisual, target: EditorSelection, scope: String, itemID: String,
                                capabilities: CreationCapabilities, prompt: String? = nil) {
        let fromPrompt = asset.generationPrompt != nil && capabilities.generatedImages == true && (prompt == nil || capabilities.generatedImageEditing != true)
        let draft = GeneratedMediaDraft(capability: fromPrompt ? .image : .imageEdit, source: fromPrompt ? nil : asset)
        draft.prompt = prompt ?? (fromPrompt ? asset.generationPrompt ?? "" : "")
        draft.title = asset.displayName
        if let account = auth.localStorageIdentity {
            draft.configureRecovery(accountID: account, itemID: itemID, placementID: scope + "/" + target.id + "/" + asset.id)
        }
        variation = VisualVariation(draft: draft, target: target, originalID: asset.id, scope: scope, itemID: itemID)
    }

    private func place(_ ids: Set<String>) {
        guard !placing else { return }
        placing = true
        placementError = nil
        manualAssetID = nil
        picks = ids
        let anchors = Dictionary(uniqueKeysWithValues: ids.compactMap { id in hint(id).map { (id, $0.quote) } })
        Task { @MainActor in
            defer { placing = false }
            do {
                let receipt = try await session.placeLibrarySelection(ids, anchors: anchors)
                picks = Set(receipt.unplaced.keys)
                guard !receipt.placed.isEmpty else {
                    // Each tile says why. One visual gets its start time to choose at once.
                    let message = Self.nothingAdded(Set(receipt.unplaced.values))
                    placementError = message
                    if receipt.unplaced.count == 1, let (id, reason) = receipt.unplaced.first,
                       Self.nextStep(reason) == .chooseTime { manualAssetID = id }
                    KriaAnnouncements.post(message, repeatsAfter: 0)
                    return
                }
                KriaAnnouncements.post(receipt.message, repeatsAfter: 0)
                (onPlaced ?? onDone)()
            } catch {
                placementError = String(localized: "Couldn’t place these visuals. Try again or choose a time.")
            }
        }
    }

    private var smartPlaceButton: some View {
        Button { place(picks) } label: { Text(placing ? String(localized: "Placing…") : String(localized: "Place \(picks.count) in video")) }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true)).disabled(placing || session.isAddingVisual)
            .accessibilityIdentifier("visuals-place")
    }

    private func assetTile(_ asset: CreationVisual) -> some View {
        VStack(spacing: 6) {
            NativeVisualThumbnail(asset: asset)
                .frame(height: 76).clipped().clipShape(RoundedRectangle(cornerRadius: 9))
            Text(asset.displayName).truncationMode(.middle).font(typeSize.isAccessibilitySize ? .body : KriaFont.body(11)).lineLimit(typeSize.isAccessibilitySize ? 2 : 1)
            if asset.status == "failed" {
                // A 3-up tile fits only part of the server's explanation, so it
                // truncates; the next step keeps its own line so truncation never
                // cuts it off, and the tile's accessibility label reads it all.
                let caption = asset.statusCaptionParts(retryingAutomatically: session.visualAutoRetry.isRetryPending(asset.id))
                Text(caption.explanation)
                    .font(KriaFont.body(11)).foregroundStyle(KriaColor.failureText)
                    .multilineTextAlignment(.center).lineLimit(3)
                if let nextStep = caption.nextStep {
                    Text(nextStep)
                        .font(KriaFont.body(11).weight(.medium)).foregroundStyle(KriaColor.ink)
                        .multilineTextAlignment(.center).lineLimit(2)
                }
            } else if asset.status == "ready" {
                let uses = placedItems.filter { assetID($0) == asset.id }.count
                if uses > 0 { Text("In video · \(uses)").font(.caption2).foregroundStyle(KriaColor.mutedInk) }
            } else {
                VisualStatusLine(text: asset.preparationCaption(short: true) ?? asset.status.capitalized,
                                 preparing: asset.preparationStage != nil, color: KriaColor.mutedInk)
                    .font(KriaFont.body(11)).lineLimit(1).frame(height: 14)
                    .accessibilityHidden(asset.status == "ready")
            }
        }
    }

    /// The library tile's VoiceOver label: its filename and, unless it's
    /// ready, the whole status caption the tile may only show in part.
    static func assetAccessibilityLabel(_ asset: CreationVisual, retryingAutomatically: Bool) -> String {
        let name = asset.displayName
        guard asset.status != "ready" else { return name }
        return name + ", " + asset.statusCaption(retryingAutomatically: retryingAutomatically)
    }

    private var cards: some View {
        VStack(spacing: 12) {
            HStack(spacing: 10) {
                ForEach(["Simple", "Bold"], id: \.self) { preset in
                    Button { panelDrafts.cardPreset = preset; panelDrafts.cardText = "" } label: {
                        VStack(spacing: 8) {
                            Text("Your\nstory.").font(KriaFont.body(preset == "Bold" ? 28 : 22).weight(preset == "Bold" ? .bold : .regular))
                                .foregroundStyle(preset == "Bold" ? .white : KriaColor.ink)
                                .frame(maxWidth: .infinity, minHeight: 100)
                                .background(preset == "Bold" ? KriaColor.ink : KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 10))
                            Text(preset == "Bold" ? String(localized: "Bold", comment: "Text card style") : String(localized: "Simple", comment: "Text card style")).font(KriaFont.body(13))
                        }
                    }.disabled(!session.canAuthorVisuals || !session.canEdit(.text))
                        .accessibilityIdentifier("native-editor-card-preset-" + preset.lowercased())
                }
            }
            if let cardPreset = panelDrafts.cardPreset {
                TextField("Card text", text: $panelDrafts.cardText, axis: .vertical).lineLimit(2...4)
                    .padding(12).background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 10))
                    .accessibilityIdentifier("native-editor-new-card-text")
                HStack {
                    Button("Cancel") { panelDrafts.cardPreset = nil }
                    Spacer()
                    Button("Add card") {
                        if session.addTextCard(text: panelDrafts.cardText, bold: cardPreset == "Bold") != nil {
                            panelDrafts.cardPreset = nil
                            tab = .edit
                        }
                    }.disabled(panelDrafts.cardText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }.frame(minHeight: 44)
            } else {
                Text("Choose a card, then edit its text and style.").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            }
        }
    }

    private var motion: some View {
        VStack(spacing: 12) {
            HStack(spacing: 10) {
                ForEach(["card_stack", "film_strip"], id: \.self) { preset in
                    Button { panelDrafts.motionPreset = preset; panelDrafts.motionAssetIDs = [] } label: {
                        VStack(spacing: 8) {
                            ZStack {
                                RoundedRectangle(cornerRadius: 10).fill(KriaColor.softZinc)
                                HStack(spacing: preset == "card_stack" ? -4 : 4) {
                                    Rectangle().fill(Color(red: 0.87, green: 0.90, blue: 0.79))
                                        .overlay(Rectangle().stroke(.white, lineWidth: 2))
                                        .rotationEffect(.degrees(preset == "card_stack" ? -10 : 0))
                                    Rectangle().fill(KriaColor.sky)
                                        .overlay(Rectangle().stroke(.white, lineWidth: 2))
                                        .rotationEffect(.degrees(preset == "card_stack" ? 8 : 0))
                                }.frame(height: 66).padding(.horizontal, 18)
                            }.frame(maxWidth: .infinity, minHeight: 100)
                            Text(preset == "card_stack" ? String(localized: "Card stack") : String(localized: "Film strip"))
                        }
                    }.disabled(!session.canEdit(.motionScenes))
                }
            }
            if let motionPreset = panelDrafts.motionPreset {
                let minimum = motionPreset == "card_stack" ? 2 : 3
                let maximum = motionPreset == "card_stack" ? 6 : 8
                Text("Choose \(minimum)–\(maximum) photos in playback order.").font(KriaFont.body(12))
                LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible()), GridItem(.flexible())], spacing: 10) {
                    ForEach(session.visualLibrary.filter { $0.kind == "image" && $0.status == "ready" }) { asset in
                        Button {
                            if panelDrafts.motionAssetIDs.contains(asset.id) { panelDrafts.motionAssetIDs.removeAll { $0 == asset.id } }
                            else if panelDrafts.motionAssetIDs.count < maximum { panelDrafts.motionAssetIDs.append(asset.id) }
                        } label: {
                            assetTile(asset).overlay(alignment: .topTrailing) {
                                if let index = panelDrafts.motionAssetIDs.firstIndex(of: asset.id) {
                                    Text(String(index + 1)).padding(6).background(KriaColor.sky, in: Circle())
                                }
                            }
                        }.accessibilityAddTraits(panelDrafts.motionAssetIDs.contains(asset.id) ? .isSelected : [])
                    }
                }
                Button("Add composition") {
                    let assets = panelDrafts.motionAssetIDs.compactMap { id in session.visualLibrary.first { $0.id == id } }
                    Task { await session.addMotionComposition(preset: motionPreset, assets: assets) }
                }.frame(minHeight: 44).disabled(panelDrafts.motionAssetIDs.count < minimum || session.isAddingVisual)
            } else {
                Text("Arrange your added photos into a moving composition.").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            }
        }
    }

    private var camera: some View {
        VStack(spacing: 12) {
            cameraOption(
                easing: CameraEmphasis.holdEasing,
                icon: "plus.magnifyingglass",
                title: String(localized: "Zoom in"),
                detail: String(localized: "Pushes in, holds through the moment, then eases back out.")
            )
            cameraOption(
                easing: CameraEmphasis.pulseEasing,
                icon: "viewfinder",
                title: String(localized: "Zoom pulse"),
                detail: String(localized: "A gentle push in and back out to emphasize a moment.")
            )
            Text("Applies to footage. Adjust its range on the timeline.").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
        }
    }

    private func cameraOption(easing: String, icon: String, title: String, detail: String) -> some View {
        Button { session.addCameraPulse(easing: easing, intensity: panelDrafts.cameraIntensity) } label: {
            HStack(spacing: 14) {
                Image(systemName: icon).font(.system(size: 40)).frame(width: 90, height: 80)
                    .background(KriaColor.selectionSoft, in: RoundedRectangle(cornerRadius: 10))
                VStack(alignment: .leading, spacing: 8) {
                    Text(title).fontWeight(.semibold)
                    Text(detail).font(KriaFont.body(13))
                }
            }
        }
        .disabled(!session.canEdit(.cameraEffects))
        .accessibilityIdentifier("native-visual-add-camera-\(easing)")
    }

    private var transitionsCategory: some View {
        VStack(spacing: 12) {
            if let error = session.splitScreenActionError {
                Text(error).font(.footnote).foregroundStyle(KriaColor.failureText)
                    .accessibilityIdentifier("native-editor-transition-error")
            }
            Picker("Transition", selection: $panelDrafts.wholeVideoTransition) {
                ForEach(NativeEditorWireContract.transitions, id: \.self) { value in
                    Text(nativeEditorWireLabel(value)).tag(value)
                }
            }
            .accessibilityIdentifier("native-editor-visuals-transition-picker")
            if panelDrafts.wholeVideoTransition != "cut" {
                slider(String(localized: "Duration"), id: "native-editor-visuals-transition-duration", value: $panelDrafts.wholeVideoTransitionDuration, range: 0.1...0.3)
            }
            Button {
                session.setTransitionAcrossVideo(
                    transition: panelDrafts.wholeVideoTransition,
                    durationS: panelDrafts.wholeVideoTransitionDuration
                )
            } label: {
                // kriaPage()'s app-wide .foregroundStyle(KriaColor.ink) wins
                // over .borderedProminent's automatic white label unless the
                // label sets its own color explicitly -- ink text on an
                // ink-tinted fill was unreadable on device.
                Text("Apply to whole video").foregroundStyle(KriaColor.paper)
            }
            .frame(maxWidth: .infinity, minHeight: 44)
            .buttonStyle(.borderedProminent)
            .tint(KriaColor.ink)
            .accessibilityIdentifier("native-editor-visuals-apply-transition")
        }
    }

    @ViewBuilder private var placement: some View {
        if let selected {
            VStack(spacing: 8) {
                if mediaSelected {
                    NativeFootagePanel(session: session, selection: selected) { duplicateAction; fullScreenAction } sourceActions: { selectedSourceActions }
                } else if selected.kind == .cameraEffect {
                    slider(String(localized: "Intensity"), id: "native-editor-visual-intensity", value: Binding(get: { raw["intensity"]?.numberValue ?? 0.04 }, set: { session.setCameraEffectIntensity(id: selected.id, intensity: $0) }), range: 0.01...0.08)
                } else if let element = cardElement {
                    TextField("Card text", text: Binding(get: { cardElement?.text ?? "" }, set: { session.updateTextContent(id: element.id, content: $0) }), axis: .vertical)
                        .focused($editingText).padding(12).background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 10))
                    NativeFontPicker(
                        selection: cardElement?.fontFamily ?? EditorTextElement.defaultFontFamily,
                        accessibilityID: "native-editor-card-font"
                    ) { if let family = $0 { session.setTextStyle(id: element.id, style: family) } }
                    ColorPicker("Text color", selection: Binding(get: { nativeEditorColor(cardElement?.raw["color"]?.stringValue ?? "#FFFFFF") }, set: { session.setTextColor(id: element.id, color: nativeEditorHex($0)) }), supportsOpacity: false).frame(minHeight: 44)
                    slider(String(localized: "Size"), id: "native-editor-card-size", value: Binding(get: { cardElement.map(NativeEditorSession.textSize) ?? 72 }, set: { session.setTextSize(id: element.id, sizePX: $0) }), range: 8...240)
                } else if selected.kind == .motionScene {
                    if session.canAdjustMotionSpeed(id: selected.id) {
                        slider(String(localized: "Speed"), id: "native-editor-motion-speed", value: Binding(get: { raw["motion"]?.objectValue?["speed"]?.numberValue ?? 1 }, set: { session.setMotionSpeed(id: selected.id, speed: $0) }), range: 0.5...4)
                    } else {
                        Text("This saved composition keeps its original animation.").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                    }
                }
            }.disabled(!canEditSelection)
            if !canEditSelection {
                Text("This visual is read-only in this edit.").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            }
        } else { Text("Choose a visual on the timeline to edit it.").frame(minHeight: 80) }
    }

    private func displayPicker(_ selected: EditorSelection) -> some View {
        KriaSegmentedControl(options: [
            (String(localized: "Overlay"), "overlay"),
            (String(localized: "Fullscreen"), "fullscreen")
        ], selection: Binding(get: { displayMode }, set: { mode in
            if selected.kind == .mediaOverlay {
                session.setMediaOverlayDisplayMode(id: selected.id, mode: mode == "overlay" ? "pip" : mode)
            } else { session.setVisualBlockDisplayMode(id: selected.id, mode: mode) }
        }), fillsWidth: true)
        .accessibilityIdentifier("native-editor-visual-display")
    }

    private func mediaStyle(_ selected: EditorSelection) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            displayPicker(selected)
            if displayMode == "fullscreen" {
                NativeEditorMenuRow(title: String(localized: "Fit", comment: "Visual fit setting: whole frame or fill"), value: style["fit_mode"] == .string("contain") ? String(localized: "Fit", comment: "Video shape option: show whole frame with black bars") : String(localized: "Fill", comment: "Video shape option: fill the frame, cropping edges")) {
                    Button("Fill") { session.setVisualEditorStyle(selected, key: "fit_mode", value: .string("cover")) }
                    Button("Fit") { session.setVisualEditorStyle(selected, key: "fit_mode", value: .string("contain")) }
                }.disabled(!session.canEdit("visual_editor_style"))
            }
            let peers = session.visualLayerSelections(for: selected)
            let layerIndex = peers.firstIndex(of: selected) ?? 0
            PlanChipFlow(spacing: 8) {
                NativeEditorChip(title: String(localized: "Bring forward"), identifier: "native-editor-visual-layer-forward") {
                    session.moveVisualLayer(selected, by: 1)
                }.disabled(layerIndex >= peers.count - 1)
                NativeEditorChip(title: String(localized: "Send back", comment: "Visual layer: move one step behind the others"), identifier: "native-editor-visual-layer-back") {
                    session.moveVisualLayer(selected, by: -1)
                }.disabled(layerIndex == 0)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            let zoom = style["zoom"]?.numberValue ?? 1
            let rotation = style["rotation_deg"]?.numberValue ?? 0
            slider(String(localized: "Zoom"), id: "native-editor-visual-zoom", value: Binding(get: { zoom }, set: { session.setVisualEditorStyle(selected, key: "zoom", value: .number($0)) }), range: 1...4, valueText: "\(zoom.formatted(.number.precision(.fractionLength(0...2))))×").disabled(!session.canStyleVisual(selected))
            slider(String(localized: "Rotation"), id: "native-editor-visual-rotation", value: Binding(get: { rotation }, set: { session.setVisualEditorStyle(selected, key: "rotation_deg", value: .number($0)) }), range: -180...180, valueText: "\(Int(rotation.rounded()))°").disabled(!session.canRotateVisual(selected))
        }
    }

    @ViewBuilder private var animations: some View {
        if let selected, mediaSelected {
            VStack(spacing: 14) {
                let eligible = eligibleAnimations
                if eligible.count > 1 {
                    NativeEditorPanelTabs(tabs: [AnimationScope.one, .all], selection: Binding(
                        get: { batchTargets == nil ? .one : .all },
                        set: { batchTargets = $0 == .all ? eligible : nil }
                    ), accessibilityPrefix: "visuals-animate", identifier: { "visuals-animate-" + $0.rawValue },
                    title: { $0 == .one ? String(localized: "This visual") : String(localized: "All visuals (\(eligible.count))") })
                    if batchTargets != nil, placedItems.count > eligible.count {
                        Text("\(placedItems.count - eligible.count) locked visuals keep their animation.").font(.caption)
                    }
                }
                NativeAnimationPhasePicker(session: session, clock: animationClock, phases: animation,
                    identifierPrefix: "native-editor-visual-animation", media: true,
                    mixedKeys: mixedAnimationKeys,
                    usesAccessibilityLayout: typeSize.isAccessibilitySize || panelWidth < 300,
                    onEffect: { setAnimation($0, value: .string($1), selected: selected) },
                    onSpeed: { setAnimation("speed", value: .number($0), selected: selected) })
            }.disabled(!eligibleAnimations.contains(selected))
                .onDisappear { batchTargets = nil }
        } else if let element = cardElement {
            NativeEditorTextPanel(id: element.id, session: session, initialTab: .animation, embeddedAnimation: true, onDone: { tab = .edit })
        } else if selected?.kind == .motionScene || selected?.kind == .cameraEffect {
            placement
        } else { Text("Select a visual to animate.").frame(minHeight: 80) }
    }

    private var displayMode: String { raw["display_mode"]?.stringValue == "fullscreen" ? "fullscreen" : "overlay" }
    private var mixedAnimationKeys: Set<String> {
        guard let targets = batchTargets else { return [] }
        let values = targets.map { NativeVisualAuthoring.style(for: session.visualRaw($0) ?? [:])["animation"]?.objectValue ?? [:] }
        return Set(["entrance", "exit", "loop", "speed"].filter { key in
            let fallback: JSONValue = key == "speed" ? .number(1) : .string("none")
            return values.contains { ($0[key] ?? fallback) != (animation[key] ?? fallback) }
        })
    }

    private func setAnimation(_ key: String, value: JSONValue, selected: EditorSelection) {
        guard batchTargets == nil || batchTargets == eligibleAnimations else {
            batchTargets = nil
            session.visualError = String(localized: "The selection changed. Choose the visuals again.")
            return
        }
        session.setVisualAnimation(batchTargets ?? [selected], key: key, value: value)
    }
    private func slider(_ title: String, id: String, value: Binding<Double>, range: ClosedRange<Double>, valueText: String? = nil) -> some View {
        let shown = valueText ?? value.wrappedValue.formatted(.number.precision(.fractionLength(0...2)))
        return NativeLabeledSlider(
            session: session, title: title, accessibilityName: title, value: value, in: range,
            valueText: shown, accessibilityValue: shown, identifier: id
        )
    }
    private func label(_ selected: EditorSelection) -> String {
        switch selected.kind {
        case .mediaOverlay: return (raw["media_kind"] ?? raw["kind"]) == .string("video") ? String(localized: "Video") : String(localized: "Photo")
        case .motionScene: return session.document.motionScenes.first { $0.id == selected.id }?.preset?.replacingOccurrences(of: "_", with: " ").capitalized ?? String(localized: "Motion")
        case .cameraEffect: return String(localized: "Zoom pulse")
        default: return session.document.visualBlocks.first { $0.id == selected.id }?.kind == "text_card" ? String(localized: "Text card") : ((raw["media_kind"] ?? raw["kind"]) == .string("video") ? String(localized: "Video") : String(localized: "Photo"))
        }
    }
    private func symbol(_ selected: EditorSelection) -> String {
        switch selected.kind { case .motionScene: return "rectangle.stack"; case .cameraEffect: return "viewfinder"; default: return "photo" }
    }
}


struct NativeVisualThumbnail: View {
    let asset: CreationVisual
    @State private var videoFrame: UIImage?
    static func thumbnailURL(for asset: CreationVisual) -> URL? {
        // Video preview_url is a still image, not a playable video asset.
        // Originals are available before AI analysis finishes.
        return asset.sourceURL ?? asset.displayURL
    }
    // Re-signing an unchanged object during polling must not restart decoding.
    static func thumbnailIdentity(for asset: CreationVisual) -> String {
        let url = thumbnailURL(for: asset)
        return [asset.id, asset.kind, url?.host ?? "", url?.path ?? ""].joined(separator: "|")
    }
    /// The still a tile shows: a video's preview frame, an image's display (or original) picture.
    static func still(for asset: CreationVisual) -> CachedPicture? {
        (asset.kind == "video" ? asset.previewURL : asset.displayURL ?? asset.sourceURL).map(asset.picture(at:))
    }
    private var sourceURL: URL? { Self.thumbnailURL(for: asset) }
    var body: some View {
        GeometryReader { geometry in
            Group {
            if let still = Self.still(for: asset) {
                CachedPosterImage(url: still.url, key: still.key) { phase in
                    if let image = phase.image { image.resizable().scaledToFill() }
                    else if asset.kind == "video" { videoFallback }
                    else { placeholder }
                }
            } else if asset.kind == "video" { videoFallback } else { placeholder }
            }
            .frame(width: geometry.size.width, height: geometry.size.height)
            .clipped()
        }.accessibilityHidden(true)
            .task(id: Self.thumbnailIdentity(for: asset)) {
                guard asset.kind == "video", let sourceURL else { return }
                let frame = try? await Self.videoThumbnail(url: sourceURL)
                guard !Task.isCancelled else { return }
                videoFrame = frame
            }
    }
    @ViewBuilder private var videoFallback: some View {
        if let videoFrame { Image(uiImage: videoFrame).resizable().scaledToFill() }
        else { placeholder }
    }
    private var placeholder: some View {
        ZStack { KriaColor.softZinc; Image(systemName: asset.kind == "image" ? "photo" : "video") }
    }
    @MainActor static func videoThumbnail(url: URL) async throws -> UIImage {
        let task = Task.detached(priority: .utility) {
            let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
            generator.appliesPreferredTrackTransform = true
            generator.maximumSize = CGSize(width: 256, height: 256)
            return try await withTaskCancellationHandler {
                try Task.checkCancellation()
                return try await generator.image(at: .zero).image
            } onCancel: {
                generator.cancelAllCGImageGeneration()
            }
        }
        let image = try await withTaskCancellationHandler {
            try await task.value
        } onCancel: {
            task.cancel()
        }
        return UIImage(cgImage: image)
    }
}

/// A saved copy can resolve its own scene as soon as Edit opens. Only unsaved copies need a Save action.
private struct SceneUseLoader: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var coordinator: SceneSetCoordinator
    let target: EditorSelection
    @State private var failed = false
    @State private var loading = false

    var body: some View {
        if coordinator.madeScene(card: target.id) == nil {
            if session.hasUnsavedChanges || failed {
                NativeEditorDestinationRow(title: session.hasUnsavedChanges ? String(localized: "Save and edit scene") : String(localized: "Retry"),
                                           identifier: "visuals-edit-scene-copy") {
                    Task { await load(saveFirst: true) }
                }.disabled(session.isSaving || loading)
            } else {
                KriaActivity(size: 16).task { await load(saveFirst: false) }
            }
        }
    }

    private func load(saveFirst: Bool) async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        if saveFirst, session.hasUnsavedChanges { await session.save() }
        guard !session.hasUnsavedChanges, session.selection == target else { return }
        do { try await coordinator.openSceneUse(card: target.id) }
        catch {
            guard !Task.isCancelled, session.selection == target else { return }
            failed = true
            session.visualError = String(localized: "Couldn’t change this scene.")
        }
    }
}

/// "Choose a time" for a visual (KRI-1949). The playhead is where it goes, so the preview shows the
/// moment being chosen. Its own view: only it follows the clock.
private struct VisualStartTime: View {
    let session: NativeEditorSession
    @ObservedObject private var clock: NativeEditorPlaybackClock

    init(session: NativeEditorSession) {
        self.session = session
        _clock = ObservedObject(wrappedValue: session.playbackClock)
    }

    /// The latest start leaves the visual a second to be seen.
    private static func latest(_ session: NativeEditorSession) -> Double { max(0, session.duration - 1) }
    static func chosen(_ session: NativeEditorSession) -> Double { min(session.currentTime, latest(session)) }

    var body: some View {
        let latest = Self.latest(session)
        let time = min(clock.currentTime, latest)
        VStack(spacing: 2) {
            HStack {
                Text("Start time")
                Spacer()
                Text(NativeSfxFormat.clock(time)).monospacedDigit()
            }
            .font(.caption)
            .accessibilityHidden(true)
            Slider(value: Binding(get: { time }, set: { session.scrub(to: $0) }), in: 0...max(latest, 0.01)) { editing in
                if !editing { session.finishScrubbing() }
            }
            .accessibilityLabel("Start time")
            .accessibilityValue(NativeSfxFormat.clock(time))
            .accessibilityIdentifier("visuals-start-time")
            .accessibilityAdjustableAction { direction in
                session.scrub(to: min(max(0, time + (direction == .increment ? 0.5 : -0.5)), latest))
                session.finishScrubbing()
            }
        }
        .padding(.top, 8)
    }
}
