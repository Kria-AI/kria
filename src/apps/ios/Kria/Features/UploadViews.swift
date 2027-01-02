import SwiftUI
import Photos
import PhotosUI
import UniformTypeIdentifiers
import CoreTransferable
import KriaMediaEngine

/// Montage stills use the visual pool; videos keep their original on device and upload an analysis copy.
struct MontagePhotoIntake {
    let maximum: Int
    let attached: Int
    let attachedIDs: Set<String>
    let limit: CreationMediaLimit?
}

struct MontageFootageBudget {
    var videos: Int
    var photos: Int

    mutating func accept(_ role: CreationMediaRole) -> Bool {
        switch role {
        case .clip where videos > 0: videos -= 1
        case .visual where photos > 0: photos -= 1
        default: return false
        }
        return true
    }
}

/// KRI-125 starts role-specific uploads on each tap when the picker has Photos access.
/// Mixed montage footage and the limited-access system picker commit only after confirmation.
struct FootagePickerView: View {
    let libraryEnabled: Bool
    let projectID: UUID
    let maximumClipCount: Int
    let attachedClipCount: Int
    /// Ids of the media currently attached for this role. Lets the picker tell an attached clip that is
    /// still there (show as chosen) from one that was removed elsewhere (don't).
    let attachedMediaIDs: Set<String>
    let role: CreationMediaRole
    let itemID: String?
    let limit: CreationMediaLimit?
    let destination: ProjectUploadDestination
    let montagePhotos: MontagePhotoIntake?
    /// KRI-175: called when a pick filled the live picker and it closed itself, so the host can return
    /// to chat too (one talking-to-camera clip: pick it and you're back).
    let onPickerFilled: (() -> Void)?
    /// Called after a picker has closed with newly selected footage. This is
    /// distinct from `onPickerFilled`, which is only the live-picker cap flow.
    let onSelectionCompleted: (() -> Void)?
    /// Voiceover and song preview flow: ownership of the copied local audio file passes
    /// to this callback. It deliberately does not enqueue an upload.
    let onAudioFileSelected: ((URL) -> Void)?
    let showsHeading: Bool
    /// Names the media in headings, the system picker title and the limit line. Slide posts pass
    /// `SlideMediaCopy.poolTitle` so their photos and videos are never called "visuals".
    let titleOverride: String?
    private var displayTitle: String { titleOverride ?? role.title }
    /// What the picker draws. Record | Upload tiles by default; the voiceover step draws its own row and only borrows
    /// this view's importers, so it asks for `.hidden` and starts them through `launchSource`.
    let controls: FootagePickerControls
    /// Set by a host (a chat tile, the camera's Upload) to start one source as soon as this view is on screen.
    let launchSource: Binding<FootageSourceKind?>
    /// Runs when a source the host launched ends with nothing chosen: its gallery, Files or Saved uploads was cancelled.
    /// Sources the creator starts from this view's own tiles never report it.
    let onLaunchedSourceCancelled: (() -> Void)?
    let showsReadyDestinationMessage: Bool
    @State private var hostLaunched = false
    @State private var showsSources = false
    @State private var savedUploadsToPhotos = false
    @ObservedObject private var uploads: BackgroundUploadCoordinator
    /// Upload rows say when they are waiting for a connection (KRI-294).
    @ObservedObject private var network = NetworkReachability.shared
    @State private var showingSavedUploads = false
    @State private var savedUploadsAdded = false
    @State private var photoItems: [PhotosPickerItem] = []
    @State private var showingPhotosPicker = false
    @State private var showingFileImporter = false
    @State private var libraryAuthorized = false
    /// How many of the chosen assets the library can still show. Fetched when the set changes, not
    /// per render: the picker's limit must count what it will actually display.
    @State private var showablePreselectedCount = 0
    @State private var selectionMessage: String?
    @State private var photosPickerHasNewFootage = false
    /// KRI-1981: while the library picker is open, clips the ledger held when it opened wait for Done to be let go.
    @State private var pickerVisit = PhotoPickerVisit()

    init(
        projectID: UUID,
        uploads: BackgroundUploadCoordinator,
        maximumClipCount: Int = 10,
        attachedClipCount: Int = 0,
        attachedMediaIDs: Set<String> = [],
        role: CreationMediaRole = .clip,
        itemID: String? = nil,
        limit: CreationMediaLimit? = nil,
        destination: ProjectUploadDestination = .cloud,
        montagePhotos: MontagePhotoIntake? = nil,
        onPickerFilled: (() -> Void)? = nil,
        onSelectionCompleted: (() -> Void)? = nil,
        onAudioFileSelected: ((URL) -> Void)? = nil,
        showsHeading: Bool = true,
        titleOverride: String? = nil,
        libraryEnabled: Bool = false,
        controls: FootagePickerControls = .tiles(),
        launchSource: Binding<FootageSourceKind?> = .constant(nil),
        onLaunchedSourceCancelled: (() -> Void)? = nil,
        showsReadyDestinationMessage: Bool = true
    ) {
        self.controls = controls
        self.launchSource = launchSource
        self.onLaunchedSourceCancelled = onLaunchedSourceCancelled
        self.showsReadyDestinationMessage = showsReadyDestinationMessage
        self.libraryEnabled = libraryEnabled
        self.titleOverride = titleOverride
        self.onPickerFilled = onPickerFilled
        self.onSelectionCompleted = onSelectionCompleted
        self.onAudioFileSelected = onAudioFileSelected
        self.showsHeading = showsHeading
        self.role = role
        self.itemID = itemID
        self.limit = limit
        self.destination = destination
        self.montagePhotos = montagePhotos
        self.projectID = projectID
        self.uploads = uploads
        self.maximumClipCount = max(0, maximumClipCount)
        self.attachedClipCount = max(0, attachedClipCount)
        self.attachedMediaIDs = attachedMediaIDs
    }

    /// What this project uploads: smaller analysis copies when it renders on the phone, originals when
    /// it renders in the cloud. Fixed by the project's destination, not something the user picks per
    /// upload. Agreement to share media with Kria's AI providers is given once, at account level
    /// (`AIConsentView` gates the whole workspace), so there is no per-upload consent screen.
    /// A voiceover always uploads through the existing cloud contract (KRI-132): `destination` can be
    /// `.phone` for this role once `narrationAudio` is verified, but that only unlocks the recorder/
    /// picker UI -- the bytes themselves never become a phone analysis proxy.
    private var uploadPurpose: UploadPurpose {
        // A song (KRI-374) is full bytes too: it never goes through the analysis-proxy contract.
        role.isAudio ? .cloudRenderSource : (destination == .phone ? .analysisProxy : .cloudRenderSource)
    }

    /// Non-blocking disclosure of what is uploaded, shown where the per-upload consent screen used to be.
    private var uploadDisclosure: String? {
        if role == .song { return nil } // The song step presents the notice with the upload action.
        if montagePhotos != nil { return String(localized: "Kria uploads smaller copies of your videos and full-quality photos. Your original videos stay on this iPhone.") }
        guard role != .voiceover else { return nil }
        switch destination {
        case .phone: return String(localized: "Kria uploads a smaller copy of each video to plan your edit. Full-quality originals stay on this iPhone.")
        case .cloud: return String(localized: "Kria uploads the full-quality originals you choose and keeps them with this project.")
        // A phone-rendered project still uploads Visuals at full quality (so the AI can plan around them)
        // and downloads them again to render. That is the disclosure the per-upload screen carried for
        // this case, so it must not be lost with the screen.
        case .phoneVisuals: return showsReadyDestinationMessage
            ? String(localized: "Kria uploads the full-quality visuals you choose and keeps them with this project so its AI can plan your edit. When your video renders on this iPhone, it downloads them again.")
            : String(localized: "Kria uploads full-quality overlays to use in this project.")
        default: return nil
        }
    }

    private var preselectedIdentifiers: [String] {
        uploads.preselectedIdentifiers(projectID: projectID, role: role, itemID: itemID, attachedMediaIDs: attachedMediaIDs)
    }

    private var selectionCapacity: ClipSelectionCapacity {
        ClipSelectionCapacity(
            maximum: maximumClipCount,
            existing: attachedClipCount + pendingUploadCount,
            reserved: uploads.reservedCount(projectID: projectID, role: role),
            preselected: libraryAuthorized ? showablePreselectedCount : 0
        )
    }
    private var montagePhotoRemaining: Int? {
        montagePhotos.map {
            let pending = uploads.records.filter { $0.projectID == projectID && $0.role == .visual && !uploads.isAwaitingReady($0) }.count
            return max(0, $0.maximum - $0.attached - pending - uploads.reservedCount(projectID: projectID, role: .visual))
        }
    }
    private var remaining: Int { selectionCapacity.remaining + (montagePhotoRemaining ?? 0) }
    private func matchesRole(_ candidate: CreationMediaRole) -> Bool {
        candidate == role || (montagePhotos != nil && candidate == .visual)
    }

    /// The subset of `ids` the library can still resolve. A clip attached from a photo the user has
    /// since deleted has no tick the picker can show, and the picker dropping it must never be read as
    /// the user un-choosing it — that would delete the clip from the project.
    private static func resolvable(_ ids: [String]) -> [String] {
        guard !ids.isEmpty else { return [] }
        var present = Set<String>()
        PHAsset.fetchAssets(withLocalIdentifiers: ids, options: nil).enumerateObjects { asset, _, _ in
            present.insert(asset.localIdentifier)
        }
        return ids.filter(present.contains)
    }

    private func refreshShowablePreselected() {
        showablePreselectedCount = libraryAuthorized ? Self.resolvable(preselectedIdentifiers).count : 0
    }

    private var pendingUploadCount: Int {
        uploads.records.filter { $0.projectID == projectID && $0.role == role }.count
    }

    /// At the cap the user can still open the picker to see (and un-choose) what is already there.
    private var photosDisabled: Bool {
        !destination.canUpload || (selectionCapacity.remaining == 0 && selectionCapacity.preselected == 0)
    }

    private var failures: [UploadFailure] {
        uploads.failures.filter { $0.projectID == projectID && matchesRole($0.role) }
    }

    private var separateFailures: [UploadFailure] {
        guard montagePhotos != nil else { return failures }
        let shownAsFailed = Set(pendingRecords.filter { $0.uploadFailed == true }.map(\.id))
        return failures.filter { $0.cause != .uploadFailed || !shownAsFailed.contains($0.id) }
    }

    /// Chosen clips that have no upload record yet (still importing or waiting for a slot), oldest first.
    private var preparingUploads: [(id: UUID, filename: String?)] {
        let recorded = Set(uploads.records.map(\.id))
        return uploads.inFlight
            .filter { $0.value.projectID == projectID && matchesRole($0.value.role) && !recorded.contains($0.key) }
            .sorted { $0.value.startedAt < $1.value.startedAt }
            .map { (id: $0.key, filename: $0.value.filename) }
    }

    private var pickerContent: some View {
        VStack(alignment: .leading, spacing: 14) {
            if showsHeading { KriaSectionLabel(title: String(localized: "Add \(displayTitle.lowercased())")) }
            sourceControls
            if let message = destination.message, showsReadyDestinationMessage || !destination.canUpload {
                Text(message).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            }
            if let disclosure = uploadDisclosure {
                Text(disclosure).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
            }
            if let selectionMessage, montagePhotos != nil || selectionCapacity.remaining > 0 {
                Text(selectionMessage).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("footage-selection-message")
            }
            // Clips still being prepared: not yet an upload record, but already chosen. Shown at once, with
            // their thumbnail, so the user sees each pick land instead of waiting for it to finish uploading.
            ForEach(preparingUploads, id: \.id) { item in
                KriaMediaRow(name: item.filename ?? String(localized: "Preparing…"), status: .preparing, onFill: true) {
                    CreationRecordThumbnail(recordID: item.id, version: uploads.previewVersion)
                }
            }
            ForEach(pendingRecords) { pendingUploadRow($0) }
            // A failed clip is reported next to the ones that worked. One shared line can't do that:
            // with uploads overlapping, a later clip's success would erase an earlier clip's failure.
            ForEach(separateFailures) { failure in
                KriaNoticeCard(tone: .failure, title: "\(BackgroundUploadCoordinator.displayFilename(failure.filename)): \(failure.message)",
                               // KRI-1840: a file the phone had no room for is added again from here, once space was freed.
                               action: failure.cause == .outOfSpace
                                   ? KriaNoticeAction(title: String(localized: "Retry")) { Task { await uploads.retryUpload(recordID: failure.id) } } : nil,
                               link: KriaNoticeAction(title: String(localized: "Dismiss")) { uploads.dismissFailure(id: failure.id) })
            }
            if let error = uploads.lastError, failures.isEmpty { Text(error).font(KriaFont.body(12)).foregroundStyle(KriaColor.zinc) }
        }
    }

    private var pendingRecords: [UploadRecoveryRecord] {
        uploads.records.filter { $0.projectID == projectID && matchesRole($0.role) && !uploads.isAwaitingReady($0) }
    }

    private func clearMatchingLegacyError(for id: UUID) {
        guard montagePhotos != nil, let failure = failures.first(where: { $0.id == id }),
              uploads.lastError == failure.message else { return }
        uploads.clearLastError()
    }

    private func pendingUploadRow(_ record: UploadRecoveryRecord) -> some View {
        let progress = uploads.progress[record.id] ?? 0
        let failed = record.uploadFailed == true
        let uploaded = record.uploadCompleted == true
        let status: KriaMediaRow<CreationRecordThumbnail>.Status = failed
            ? .failed(String(localized: "Upload failed")) : .uploading(progress)
        return VStack(alignment: .leading, spacing: 4) {
            KriaMediaRow(
                name: BackgroundUploadCoordinator.displayFilename(record.filename), status: status,
                trailing: .remove(label: uploaded ? String(localized: "Remove") : String(localized: "Cancel")) {
                    clearMatchingLegacyError(for: record.id)
                    Task { await uploads.cancel(recordID: record.id) }
                },
                onRetry: record.offersRetry ? {
                    clearMatchingLegacyError(for: record.id)
                    Task { await uploads.retryUpload(recordID: record.id) }
                } : nil,
                onFill: true
            ) {
                CreationRecordThumbnail(recordID: record.id, version: uploads.previewVersion)
            }
            // Not for a leftover that cannot be resumed: this runs the attach that already turned it down (KRI-1916).
            if uploaded, !failed || (montagePhotos == nil && record.offersRetry) {
                Button("Retry attach") { Task { await uploads.retryAttachment(recordID: record.id) } }
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
            }
            if !failed {
                Text(UploadProgressCaption.text(progress: progress, completed: uploaded, online: network.isOnline))
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk).monospacedDigit()
                    .accessibilityIdentifier("upload-progress-caption")
            }
            if let deadline = record.retentionExpiresAt {
                Text("Temporary source removed by \(deadline.formatted(date: .abbreviated, time: .shortened)).")
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
            }
        }
    }

    var body: some View {
        pickerContent
        .accessibilityElement(children: .contain)
        .task {
            libraryAuthorized = PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized
            refreshShowablePreselected()
            startLaunchedSource()
        }
        .onChange(of: launchSource.wrappedValue) { _, _ in startLaunchedSource() }
        .onChange(of: preselectedIdentifiers) { _, _ in refreshShowablePreselected() }
        .modifier(photosPicker)
        .onChange(of: photoItems) { _, items in
            if montagePhotos == nil { reconcile(items) }
            else if !libraryAuthorized, !items.isEmpty { importMontagePhotos(items) }
        }
        .fileImporter(
            isPresented: $showingFileImporter,
            allowedContentTypes: role.isAudio ? [.audio] : role == .visual || montagePhotos != nil ? visualContentTypes : [.movie],
            allowsMultipleSelection: role.isAudio && onAudioFileSelected != nil ? false : remaining > 1,
            onCompletion: importFiles,
            onCancellation: launchedSourceCancelled
        )
        .onChange(of: showingPhotosPicker) { _, showing in
            // Done lets go the clips unticked during the visit; after Cancel the selection is the opening one again.
            guard !showing, pickerVisit.isOpen else { return }
            pickerVisit.close()
            reconcile(photoItems)
        }
        .sheet(isPresented: $showingSavedUploads, onDismiss: {
            let chose = savedUploadsAdded || savedUploadsToPhotos
            if savedUploadsAdded { savedUploadsAdded = false; onSelectionCompleted?() }
            if savedUploadsToPhotos { savedUploadsToPhotos = false; start(.photos) }
            if !chose { launchedSourceCancelled() }
        }) {
            SavedUploadsView(projectID: projectID, itemID: itemID, role: role, destination: destination,
                             capacity: selectionCapacity.remaining, uploads: uploads, onAdded: {
                savedUploadsAdded = true
            }, onChoosePhotos: role.isAudio ? nil : { savedUploadsToPhotos = true; showingSavedUploads = false },
                             montagePhotoCapacity: montagePhotoRemaining)
        }
        .sheet(isPresented: $showsSources) {
            UploadSourcesSheet(noun: sourcesNoun, offersPhotos: !role.isAudio, offersSaved: libraryEnabled) { kind in
                showsSources = false
                // The next sheet waits for this one to finish closing.
                Task { @MainActor in
                    try? await Task.sleep(for: .milliseconds(350))
                    start(kind)
                }
            }
            .modifier(UploadSourcesDetents(rows: (role.isAudio ? 0 : 1) + (libraryEnabled ? 1 : 0) + 1))
            .presentationDragIndicator(.visible)
        }
    }

    private var photosPicker: FootagePhotosPicker {
        let mixed = montagePhotos != nil
        let useVisualTypes = role == .visual || mixed
        let onConfirmed: (([PhotosPickerItem]) -> Void)? = mixed ? { importMontagePhotos($0) } : nil
        let heading = mixed ? String(localized: "Choose photos and videos")
            : role == .clip ? String(localized: "Choose clips") : String(localized: "Choose \(displayTitle.lowercased())")
        return FootagePhotosPicker(
            isPresented: $showingPhotosPicker,
            selection: $photoItems,
            limit: mixed ? max(1, remaining) : selectionCapacity.pickerSelectionLimit,
            filter: useVisualTypes ? visualPickerFilter : .videos,
            kinds: useVisualTypes ? visualGalleryKinds : .videos,
            albumBudget: montagePhotoRemaining.map { MontageFootageBudget(videos: selectionCapacity.remaining, photos: $0) },
            libraryBacked: libraryAuthorized,
            heading: heading,
            offersSaved: libraryEnabled,
            onFilled: onPickerFilled,
            didChooseNewFootage: $photosPickerHasNewFootage,
            onSelectionCompleted: onSelectionCompleted,
            onRecord: selectionCapacity.remaining > 0 ? recordAction : nil,
            onSwitch: { start($0) },
            onCancelled: launchedSourceCancelled,
            emptyCloseCancels: role == .clip,
            onConfirmed: onConfirmed
        )
    }

    private var sourcesNoun: String {
        if montagePhotos != nil { return String(localized: "photos and videos") }
        return switch role {
        case .song: String(localized: "songs")
        case .voiceover: String(localized: "audio files")
        case .visual: String(localized: "photos and videos")
        case .clip: String(localized: "videos")
        }
    }

    // MARK: Sources

    private var reportsPickerSelection: Bool {
        if case .sources = controls { return true }
        return role == .clip
    }

    @ViewBuilder private var sourceControls: some View {
        if case .sources = controls {
            UploadSourceRows(noun: sourcesNoun, offersPhotos: !role.isAudio, offersSaved: libraryEnabled,
                             canChoose: { $0 == .photos ? !photosDisabled : destination.canUpload && remaining > 0 },
                             choose: start)
        } else if case .tiles(let record, let third) = controls {
            let blocked = remaining == 0 || !destination.canUpload
            // Audio has no Photos source: with no saved library it goes straight to Files.
            let uploadsDirectly = role.isAudio && !libraryEnabled
            let options: [KriaSourceOption] = [
                record.map { action in
                    KriaSourceOption.record(caption: role == .voiceover ? String(localized: "Use your mic") : String(localized: "Film now"),
                                            isEnabled: destination.canUpload && selectionCapacity.remaining > 0, action: action)
                },
                KriaSourceOption.upload(
                    symbol: role.isAudio ? "music.note" : KriaSourceOption.uploadSymbol,
                    caption: montagePhotos != nil ? String(localized: "Photos and videos")
                        : role == .voiceover ? String(localized: "Use an audio file") : role == .song ? String(localized: "From Files") : role == .visual ? String(localized: "Use existing media") : String(localized: "Use existing video"),
                    identifier: montagePhotos != nil ? "montage-footage-upload" : nil,
                    isEnabled: !blocked || (montagePhotos == nil && selectionCapacity.preselected > 0 && !role.isAudio),
                    action: { hostLaunched = false; if uploadsDirectly { beginImport(source: .files) } else { openSources() } }),
                third
            ].compactMap { $0 }
            KriaSourceRow(options: options,
                          disabledReason: remaining == 0 && destination.canUpload && !role.isAudio
                            ? (role == .visual ? String(localized: "You’ve added \(max(maximumClipCount, attachedClipCount)) items, the most for this edit.") : String(localized: "You’ve added \(max(maximumClipCount, attachedClipCount)) clips, the most for this edit.")) : nil)
        }
    }

    private var recordAction: (() -> Void)? {
        if case .tiles(let record, _) = controls { return record }
        return nil
    }

    private func openSources() {
        guard destination.canUpload else { return }
        showsSources = true
    }

    private func startLaunchedSource() {
        guard let kind = launchSource.wrappedValue else { return }
        launchSource.wrappedValue = nil
        hostLaunched = true
        start(kind)
    }

    private func launchedSourceCancelled() {
        guard hostLaunched else { return }
        hostLaunched = false
        onLaunchedSourceCancelled?()
    }

    private func start(_ kind: FootageSourceKind) {
        switch kind {
        case .photos: beginImport(source: .photos)
        case .savedUploads: if libraryEnabled { showingSavedUploads = true }
        case .files: beginImport(source: .files)
        case .sources: openSources()
        }
    }
    /// An iPhone-rendered project only takes the Visuals kinds this iPhone can draw.
    private var visualPickerFilter: PHPickerFilter {
        switch destination.visualKinds {
        case [.image]: .images
        case [.video]: .videos
        default: .any(of: [.videos, .images])
        }
    }
    private var visualGalleryKinds: LibraryMediaKinds {
        switch destination.visualKinds {
        case [.image]: .images
        case [.video]: .videos
        default: [.videos, .images]
        }
    }
    private var visualContentTypes: [UTType] {
        switch destination.visualKinds {
        case [.image]: [.image]
        case [.video]: [.movie]
        default: [.movie, .image]
        }
    }

    private func beginImport(source: UploadSource) {
        guard destination.canUpload else { return }
        uploads.clearLastError()
        // A new batch starts clean: earlier failures were already shown, and one for a clip the user is
        // now adding again would otherwise sit there forever after the retry succeeds.
        uploads.clearFailures(projectID: projectID, role: role)
        if montagePhotos != nil { uploads.clearFailures(projectID: projectID, role: .visual) }
        selectionMessage = nil
        if source == .photos { Task { await presentPhotosPicker() } }
        else { showingFileImporter = true }
    }

    /// The Photos permission prompt comes here, only when the user actually asks for Photos.
    private func presentPhotosPicker() async {
        let wasAuthorized = libraryAuthorized
        libraryAuthorized = await LibraryPhotosPickerSheet.hasFullAccess()
        if libraryAuthorized, ProcessInfo.processInfo.arguments.contains("-ui-testing-seed-photo-video") { await Self.seedUITestVideo() }
        #if DEBUG
        if libraryAuthorized, ProcessInfo.processInfo.arguments.contains("-ui-testing-mixed-montage-photos") {
            await ChatUITestTransport.seedMontagePhotos()
        }
        #endif
        refreshShowablePreselected()
        // Seed with what is already chosen, so those clips render as selected and can't be re-picked.
        // Only assets the library can still show: seeding one it can't resolve would have the picker
        // drop it, and that must not be able to look like the user un-choosing it.
        if libraryAuthorized, montagePhotos == nil { pickerVisit.open(ledger: preselectedIdentifiers) }
        photoItems = libraryAuthorized && montagePhotos == nil ? Self.resolvable(preselectedIdentifiers).map { PhotosPickerItem(itemIdentifier: $0) } : []
        // The first time access is granted, the picker modifier below swaps to the library-backed
        // variant. Presenting in the same pass as that swap can silently fail to present, so give the
        // new modifier a moment to install. Happens once per permission grant, not per presentation.
        if libraryAuthorized != wasAuthorized { try? await Task.sleep(for: .milliseconds(150)) }
        showingPhotosPicker = true
    }

    /// UI tests only: the simulator's sample library has no videos, and Footage only offers videos.
    /// `nonisolated` so the change block isn't MainActor-isolated: Photos runs it on its own queue,
    /// and the isolation check traps (SIGTRAP) there.
    private nonisolated static func seedUITestVideo() async {
        let wanted = ProcessInfo.processInfo.arguments.contains("-ui-testing-seed-photo-videos")
            ? (ProcessInfo.processInfo.environment["KRIA_SEED_PHOTO_VIDEO_COUNT"].flatMap(Int.init) ?? 6) : 1
        let existing = PHAsset.fetchAssets(with: .video, options: nil).count
        if existing < wanted, let url = KriaBranding.outroURL() {
            try? await PHPhotoLibrary.shared().performChanges {
                for _ in existing..<wanted { _ = PHAssetCreationRequest.creationRequestForAssetFromVideo(atFileURL: url) }
            }
        }
        guard let title = ProcessInfo.processInfo.environment["KRIA_SEED_ALBUM"] else { return }
        let options = PHFetchOptions()
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        options.fetchLimit = wanted
        let videos = PHAsset.fetchAssets(with: .video, options: options)
        let albums = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .albumRegular, options: nil)
        guard !(0..<albums.count).contains(where: { albums.object(at: $0).localizedTitle == title }) else { return }
        try? await PHPhotoLibrary.shared().performChanges {
            let album = PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: title)
            album.addAssets(videos)
        }
    }

    /// Called on every change of the live selection. Deliberately does nothing but diff and delegate:
    /// it must not touch presentation state, which fights the picker sheet that is still open.
    private func reconcile(_ items: [PhotosPickerItem]) {
        guard libraryAuthorized else { importUnidentified(items); return }
        // Diff against what the coordinator already knows, never against `@State`: `.id(role)`
        // resets `@State`, and a seeded selection would then read as "everything is new" and
        // upload every clip again. KRI-1981: a clip the ledger held when the sheet opened, un-ticked
        // while it is open, waits for Done (`PhotoPickerVisit`), so Cancel leaves it as it was; and a
        // pick that only fits in its place waits with it.
        let changes = pickerVisit.changes(selection: items.compactMap(\.itemIdentifier), ledger: preselectedIdentifiers,
                                          room: selectionCapacity.remaining)
        // A failed clip stays ticked in the picker. Its error line goes when the user un-ticks it.
        uploads.pruneSelectionFailures(projectID: projectID, role: role, itemID: itemID, chosen: changes.kept)
        guard !changes.isEmpty else { return }
        if reportsPickerSelection, !changes.add.isEmpty || !changes.afterRemovals.isEmpty { photosPickerHasNewFootage = true }
        for identifier in changes.add { _ = startPick(identifier, in: items) }
        // Only what the library can still show can have been un-ticked. Anything else was dropped by the
        // picker (a deleted photo, an over-limit seed), which must never be treated as the user's
        // decision: it would remove the clip from the project.
        let removable = Set(Self.resolvable(changes.remove))
        let removals = changes.remove.filter(removable.contains)
        guard !changes.afterRemovals.isEmpty else {
            for identifier in removals { Task { await unchoose([identifier], then: []) } }
            return
        }
        // After Done, the picks waiting for a place start one by one as the clips they replace leave.
        let waiting = changes.afterRemovals
        pickerVisit.handOver(waiting)
        Task {
            await unchoose(removals, then: waiting)
            pickerVisit.release(waiting)
        }
    }

    /// Starts uploading one chosen asset. False when it is no longer chosen, or was already on its way.
    private func startPick(_ identifier: String, in items: [PhotosPickerItem]) -> Bool {
        guard let item = items.first(where: { $0.itemIdentifier == identifier }) else { return false }
        return uploads.select(.init(assetIdentifier: identifier, projectID: projectID, role: role, purpose: uploadPurpose, itemID: itemID, limit: limit, attachedMediaIDs: attachedMediaIDs)) {
            // Gallery picks have no item provider (KRI-282 regression): PhotoItemFileLoader reads them from Photos.
            try await PhotoItemFileLoader().load(item: item, identifier: identifier)
        } != nil
    }

    /// Takes `identifiers` out of the project, one at a time, and starts one of `waiting` in each place that frees.
    private func unchoose(_ identifiers: [String], then waiting: [String]) async {
        let result = await uploads.deselect(identifiers, projectID: projectID, role: role, itemID: itemID, thenStart: waiting) {
            startPick($0, in: photoItems)
        }
        for (identifier, outcome) in zip(identifiers, result.outcomes) {
            guard case .refused(let reason) = outcome else { continue }
            // Put it back: leaving it un-chosen would show a screen that disagrees with the project.
            selectionMessage = reason
            if !photoItems.contains(where: { $0.itemIdentifier == identifier }) {
                photoItems.append(PhotosPickerItem(itemIdentifier: identifier))
            }
        }
        // A pick that got no place stays out: its reservation would reach a project that is still full.
        if !result.leftOut.isEmpty { photoItems.removeAll { $0.itemIdentifier.map(result.leftOut.contains) == true } }
        // The first call for an asset decides, and re-diffing before it finishes would find the same removal again and
        // re-issue it in a loop. A refusal was put back above, and that change re-diffs by itself.
        let decided = result.outcomes.contains { outcome in
            if case .refused = outcome { return false }
            return outcome != .alreadyInProgress
        }
        guard decided else { return }
        // The user may have chosen this asset again while the removal was still running (a detach is
        // a network round trip). That change was diffed against a ledger that still contained it, so
        // it looked like no change and nothing was started; the picker would show it selected while
        // the coordinator has released it. Diff again now that the ledger is up to date.
        reconcile(photoItems)
    }

    private func montageRole(types: [UTType]) -> CreationMediaRole? {
        if types.contains(where: { $0.conforms(to: .movie) || $0.conforms(to: .video) }) { return .clip }
        if types.contains(where: { $0.conforms(to: .image) }) { return .visual }
        return nil
    }

    private func importMontagePhotos(_ items: [PhotosPickerItem]) {
        guard let montagePhotos, !items.isEmpty else { return }
        var knownKinds: [String: CreationMediaRole] = [:]
        PHAsset.fetchAssets(withLocalIdentifiers: items.compactMap(\.itemIdentifier), options: nil).enumerateObjects { asset, _, _ in
            if asset.mediaType == .video { knownKinds[asset.localIdentifier] = .clip }
            if asset.mediaType == .image { knownKinds[asset.localIdentifier] = .visual }
        }
        let known = Set(preselectedIdentifiers + uploads.preselectedIdentifiers(
            projectID: projectID, role: .visual, itemID: itemID, attachedMediaIDs: montagePhotos.attachedIDs
        ))
        var budget = MontageFootageBudget(videos: selectionCapacity.remaining, photos: montagePhotoRemaining ?? 0)
        var didStart = false
        for item in items {
            let identifier = item.itemIdentifier
            if let identifier, known.contains(identifier) { continue }
            guard let target = identifier.flatMap({ knownKinds[$0] }) ?? montageRole(types: item.supportedContentTypes) else {
                selectionMessage = CreationUploadError.unsupportedType.localizedDescription
                continue
            }
            guard budget.accept(target) else { showMontageCapacityMessage(); continue }
            let purpose: UploadPurpose = target == .clip ? .analysisProxy : .cloudRenderSource
            let targetLimit = target == .clip ? limit : montagePhotos.limit
            if let identifier, libraryAuthorized {
                let knownAttached = target == .clip ? attachedMediaIDs : montagePhotos.attachedIDs
                let work = uploads.select(.init(assetIdentifier: identifier, projectID: projectID, role: target, purpose: purpose,
                                                itemID: itemID, limit: targetLimit, attachedMediaIDs: knownAttached),
                                          montageFootage: true) {
                    try await PhotoItemFileLoader().load(item: item, identifier: identifier)
                }
                didStart = didStart || work != nil
            } else {
                let id = UUID()
                uploads.rememberMontageFootage([id.uuidString], projectID: projectID)
                uploads.markInFlight(id, projectID: projectID, role: target)
                didStart = true
                Task {
                    await uploads.enqueuePicked(recordID: id, projectID: projectID, role: target, purpose: purpose, itemID: itemID, limit: targetLimit) {
                        try await item.loadTransferable(type: ImportedMedia.self)?.url
                    }
                }
            }
        }
        photosPickerHasNewFootage = didStart
        if !libraryAuthorized {
            photoItems = []
            if didStart {
                Task { @MainActor in
                    await Task.yield()
                    guard !showingPhotosPicker, photosPickerHasNewFootage else { return }
                    photosPickerHasNewFootage = false
                    onSelectionCompleted?()
                }
            }
        }
    }

    private func showMontageCapacityMessage() {
        selectionMessage = String(localized: "Some picks didn’t fit. This edit has separate limits for photos and videos.")
    }

    private func importMontageFiles(_ urls: [URL], photos: MontagePhotoIntake) {
        var budget = MontageFootageBudget(videos: selectionCapacity.remaining, photos: montagePhotoRemaining ?? 0)
        let accepted = urls.compactMap { url -> (URL, UUID, CreationMediaRole)? in
            let accessed = url.startAccessingSecurityScopedResource()
            defer { if accessed { url.stopAccessingSecurityScopedResource() } }
            let contentType = (try? url.resourceValues(forKeys: [.contentTypeKey]))?.contentType
                ?? UTType(filenameExtension: url.pathExtension)
            guard let contentType, let target = montageRole(types: [contentType]) else {
                uploads.reportFailure(projectID: projectID, role: .clip, filename: url.lastPathComponent,
                                      message: CreationUploadError.unsupportedType.localizedDescription)
                return nil
            }
            guard budget.accept(target) else { showMontageCapacityMessage(); return nil }
            return (url, UUID(), target)
        }
        guard !accepted.isEmpty else { return }
        uploads.rememberMontageFootage(accepted.map { $0.1.uuidString }, projectID: projectID)
        for (url, id, target) in accepted { uploads.markInFlight(id, projectID: projectID, role: target, filename: url.lastPathComponent) }
        Task {
            onSelectionCompleted?()
            for (url, id, target) in accepted {
                let accessed = url.startAccessingSecurityScopedResource()
                defer { if accessed { url.stopAccessingSecurityScopedResource() } }
                _ = await uploads.enqueue(fileURL: url, projectID: projectID, source: .files, consentGiven: true,
                                          purpose: target == .clip ? .analysisProxy : .cloudRenderSource, role: target,
                                          itemID: itemID, limit: target == .clip ? limit : photos.limit, recordID: id, keepsWhenOffline: true)
            }
        }
    }

    /// No-Photos-access path: today's commit-on-Done behavior, minus the one-at-a-time wait.
    private func importUnidentified(_ items: [PhotosPickerItem]) {
        guard !items.isEmpty else { return }
        let purpose = uploadPurpose
        let acceptedCount = selectionCapacity.acceptedCount(requested: items.count)
        if acceptedCount < items.count {
            selectionMessage = String(localized: "Only \(acceptedCount) more clips can be added in this format.")
        }
        let chosen = Array(items.prefix(acceptedCount))
        if reportsPickerSelection, !chosen.isEmpty {
            photosPickerHasNewFootage = true
            // The permission-free picker only commits this binding after it
            // has closed. Yield once so its dismissal state is visible even
            // when PhotosUI delivers the binding before `isPresented` flips.
            Task { @MainActor in
                await Task.yield()
                guard !showingPhotosPicker, photosPickerHasNewFootage else { return }
                photosPickerHasNewFootage = false
                onSelectionCompleted?()
            }
        }
        photoItems = []
        let ids = chosen.map { _ in UUID() }
        // Count them against the limit while their files are still being fetched.
        for id in ids { uploads.markInFlight(id, projectID: projectID, role: role) }
        for (item, id) in zip(chosen, ids) {
            Task {
                await uploads.enqueuePicked(recordID: id, projectID: projectID, role: role, purpose: purpose, itemID: itemID, limit: limit) {
                    try await item.loadTransferable(type: ImportedMedia.self)?.url
                }
            }
        }
    }

    /// Files/iCloud stays one clip at a time: an external file is genuinely copied (never linked, so
    /// the user editing it mid-upload can't change what is sent), and overlapping N real copies
    /// would only thrash the disk.
    private func importFiles(_ result: Result<[URL], any Error>) {
        guard case .success(let urls) = result else {
            if montagePhotos != nil, case .failure(let error) = result { selectionMessage = error.localizedDescription }
            return
        }
        if let montagePhotos { importMontageFiles(urls, photos: montagePhotos); return }
        if role.isAudio, let onAudioFileSelected {
            importVoiceoverPreview(urls, onAudioFileSelected: onAudioFileSelected)
            return
        }
        let purpose = uploadPurpose
        let acceptedCount = selectionCapacity.acceptedCount(requested: urls.count)
        if acceptedCount < urls.count {
            selectionMessage = String(localized: "Only \(acceptedCount) more clips can be added in this format.")
        }
        let chosen = Array(urls.prefix(acceptedCount))
        if reportsPickerSelection, !chosen.isEmpty {
            Task { @MainActor in onSelectionCompleted?() }
        }
        let ids = chosen.map { _ in UUID() }
        for (url, id) in zip(chosen, ids) { uploads.markInFlight(id, projectID: projectID, role: role, filename: url.lastPathComponent) }
        Task {
            for (url, id) in zip(chosen, ids) {
                _ = await uploads.enqueue(fileURL: url, projectID: projectID, source: .files, consentGiven: true, purpose: purpose, role: role, itemID: itemID, limit: limit, recordID: id, keepsWhenOffline: true)
            }
            for id in ids { uploads.clearInFlight(id) }
        }
    }

    /// File importer URLs may be security-scoped and stop being readable as
    /// soon as this callback returns. Copy first, then hand the caller a stable
    /// temporary file for recording/import preview; the caller owns deletion or
    /// later enqueueing after the creator taps Use voiceover.
    private func importVoiceoverPreview(_ urls: [URL], onAudioFileSelected: @escaping (URL) -> Void) {
        guard destination.canUpload else {
            selectionMessage = destination.message
            return
        }
        let acceptedCount = selectionCapacity.acceptedCount(requested: urls.count)
        guard acceptedCount > 0, let source = urls.first else {
            selectionMessage = String(localized: "You’ve reached the limit for \(role.title.lowercased()).")
            return
        }
        let accessed = source.startAccessingSecurityScopedResource()
        defer { if accessed { source.stopAccessingSecurityScopedResource() } }
        do {
            let values = try source.resourceValues(forKeys: [.fileSizeKey, .contentTypeKey])
            guard let size = values.fileSize, size > 0 else { throw CreationUploadError.unsupportedType }
            let contentType = values.contentType?.preferredMIMEType ?? "application/octet-stream"
            guard role.accepts(contentType) else { throw CreationUploadError.unsupportedType }
            if let limit, !limit.contentTypes.contains(contentType) { throw CreationUploadError.unsupportedType }
            if let limit, let maximum = limit.byteLimit(contentType: contentType), Int64(size) > maximum { throw CreationUploadError.tooLarge }
            let destination = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-\(source.lastPathComponent)")
            try FileManager.default.copyItem(at: source, to: destination)
            onAudioFileSelected(destination)
        } catch {
            selectionMessage = error.localizedDescription
        }
    }
}


/// Applies the library-backed picker (real checkmarks, live selection, non-nil `itemIdentifier`)
/// when Photos access was granted, and today's permission-free picker otherwise.
///
/// KRI-175: continuous selection drops the system picker's Add/Cancel, and `.photosPicker` can't be
/// given toolbar items, so the library-backed picker is hosted inline in our own sheet with a Done
/// button. Without it the only way back was an undiscoverable swipe-down.
private struct FootagePhotosPicker: ViewModifier {
    @Binding var isPresented: Bool
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let kinds: LibraryMediaKinds
    let albumBudget: MontageFootageBudget?
    let libraryBacked: Bool
    let heading: String
    let offersSaved: Bool
    /// Runs once the sheet has closed itself because a pick filled it, so the host can go further back.
    let onFilled: (() -> Void)?
    @Binding var didChooseNewFootage: Bool
    let onSelectionCompleted: (() -> Void)?
    /// The gallery's Record cell and its Saved uploads / Files switches. Each closes the gallery first, then runs.
    var onRecord: (() -> Void)?
    var onSwitch: ((FootageSourceKind) -> Void)?
    /// Runs once the picker has closed with nothing chosen and no switch to another source pending.
    var onCancelled: (() -> Void)?
    /// Whether closing without a new pick (Done with nothing added, a swipe down) counts as a cancel. Only clips report
    /// what they chose, so only they can tell.
    var emptyCloseCancels = false
    var onConfirmed: (([PhotosPickerItem]) -> Void)? = nil
    @State private var closedByFilling = false
    @State private var sawSystemSelection = false
    @State private var cancelled = false
    @State private var afterDismiss: (() -> Void)?

    private func completeSelectionIfNeeded() {
        guard didChooseNewFootage else { return }
        didChooseNewFootage = false
        onSelectionCompleted?()
    }

    func body(content: Content) -> some View {
        if libraryBacked {
            content.fullScreenCover(isPresented: $isPresented, onDismiss: {
                // After the dismissal, not with it: the host closing its own sheet while this one is
                // still on screen would tear both down mid-animation.
                var endedEmpty = emptyCloseCancels && !didChooseNewFootage
                if cancelled {
                    // Cancel put the selection back; nothing new was chosen, so the host must not move on.
                    cancelled = false; closedByFilling = false; didChooseNewFootage = false
                    endedEmpty = true
                } else {
                    if closedByFilling { closedByFilling = false; onFilled?() }
                    completeSelectionIfNeeded()
                }
                if let next = afterDismiss { afterDismiss = nil; next() }
                else if endedEmpty { onCancelled?() }
            }) {
                LibraryPhotosPickerSheet(
                    heading: heading, offersSaved: offersSaved, selection: $selection, limit: limit, filter: filter, kinds: kinds, albumBudget: albumBudget,
                    onRecord: onRecord.map { record in { afterDismiss = record; isPresented = false } },
                    onSwitch: onSwitch.map { switchTo in { kind in afterDismiss = { switchTo(kind) }; isPresented = false } },
                    cancel: { cancelled = true; isPresented = false }
                ) { filled in
                    onConfirmed?(selection)
                    closedByFilling = filled
                    isPresented = false
                }
            }
        } else {
            content.photosPicker(isPresented: $isPresented, selection: $selection, maxSelectionCount: limit, selectionBehavior: .ordered, matching: filter)
                .onChange(of: selection) { _, items in if !items.isEmpty { sawSystemSelection = true } }
                .onChange(of: isPresented) { _, presented in
                    if presented { sawSystemSelection = false; return }
                    completeSelectionIfNeeded()
                    // The system picker hands its choice back after it closes, so wait for it before calling this a cancel.
                    Task { @MainActor in
                        try? await Task.sleep(for: .milliseconds(600))
                        if !sawSystemSelection { onCancelled?() }
                    }
                }
        }
    }
}

private struct UploadPhotosPicker: UIViewControllerRepresentable {
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let initialIDs: [String]
    /// Apple takes no preselection with a limit of 1.
    private var preselected: [String] { limit > 1 ? initialIDs : [] }

    func makeUIViewController(context: Context) -> PHPickerViewController {
        var config = PHPickerConfiguration(photoLibrary: .shared())
        config.filter = filter
        config.selectionLimit = limit
        config.selection = .continuousAndOrdered
        config.disabledCapabilities = [.selectionActions]
        config.preselectedAssetIdentifiers = preselected
        let picker = PHPickerViewController(configuration: config)
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ controller: PHPickerViewController, context: Context) {}

    /// An album rebuild (`.id`) or the sheet's teardown: a late callback from this picker must not change the selection.
    static func dismantleUIViewController(_ controller: PHPickerViewController, coordinator: Coordinator) {
        coordinator.picks.close()
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(selection: $selection, picks: ContinuousPickerSelection(preselected: preselected, limit: limit))
    }

    @MainActor final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let selection: Binding<[PhotosPickerItem]>
        /// This picker's callbacks so far. A rebuilt picker (an album chosen) starts its own.
        var picks: ContinuousPickerSelection

        init(selection: Binding<[PhotosPickerItem]>, picks: ContinuousPickerSelection) {
            self.selection = selection
            self.picks = picks
        }

        /// KRI-1981: never the callback's list as is. iOS 26.1-26.3 draw the earlier clips unchecked and leave them
        /// out, and taking the list detached them all (`ContinuousPickerSelection`).
        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            // Cancel and Done dismiss the sheet; Apple's cancel delivers `[]`. Neither is the creator choosing.
            if !Self.isShowing(picker) { picks.close() }
            let current = selection.wrappedValue
            let currentIDs = current.compactMap(\.itemIdentifier)
            let outcome = picks.receive(results.map(\.assetIdentifier), current: currentIDs)
            if outcome.selection != currentIDs {
                let items = Dictionary(current.compactMap { item in item.itemIdentifier.map { ($0, item) } }, uniquingKeysWith: { first, _ in first })
                selection.wrappedValue = outcome.selection.map { items[$0] ?? PhotosPickerItem(itemIdentifier: $0) }
            }
            // After the write, so a callback this may send reads the new selection. The count never included them.
            if !outcome.refused.isEmpty { picker.deselectAssets(withIdentifiers: outcome.refused) }
        }

        /// On screen and not on its way out. The sheet is presented, so its dismissal shows as `isBeingDismissed` on
        /// the topmost parent; an album rebuild removes the picker from its parent.
        private static func isShowing(_ picker: PHPickerViewController) -> Bool {
            guard picker.viewIfLoaded?.window != nil else { return false }
            var controller: UIViewController? = picker
            while let current = controller {
                if current.isBeingDismissed || current.isMovingFromParent { return false }
                controller = current.parent
            }
            return true
        }
    }
}

struct LibraryPhotosPickerSheet: View {
    /// Only `.authorized`. `.limited` is deliberately excluded: a library-backed picker under limited
    /// access doesn't reliably show the whole library, and silently hiding footage is worse than
    /// having no checkmarks.
    static func hasFullAccess() async -> Bool {
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-no-photo-library") { return false }
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        let resolved = status == .notDetermined ? await PHPhotoLibrary.requestAuthorization(for: .readWrite) : status
        return resolved == .authorized
    }

    let heading: String
    var confirmationTitle: String? = nil
    var confirmationDetail: String? = nil
    let offersSaved: Bool
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let kinds: LibraryMediaKinds
    var albumBudget: MontageFootageBudget? = nil
    let onRecord: (() -> Void)?
    let onSwitch: ((FootageSourceKind) -> Void)?
    /// Puts back what was ticked when the sheet opened, then closes without moving the host on.
    let cancel: () -> Void
    let close: (_ filled: Bool) -> Void
    @State private var albums: [PHAssetCollection] = []
    @State private var albumMessage: String?
    // PhotosUI reads preselected identifiers only when the controller is created.
    private struct AlbumSelection: Identifiable {
        let id = UUID()
        let identifiers: [String]
    }

    @State private var albumSelection: AlbumSelection?
    /// What was ticked when the sheet opened: the baseline Cancel returns to and the primary counts against.
    @State private var opening: [PhotosPickerItem]?
    @Environment(\.dynamicTypeSize) private var typeSize

    private var count: Int { selection.compactMap(\.itemIdentifier).count }
    private var openingIDs: Set<String> { Set((opening ?? selection).compactMap(\.itemIdentifier)) }
    private var addedCount: Int { selection.compactMap(\.itemIdentifier).filter { !openingIDs.contains($0) }.count }
    private var removedAny: Bool { openingIDs.contains { id in !selection.contains { $0.itemIdentifier == id } } }

    private var cancelButton: some View {
        Button("Cancel") {
            if let opening { selection = opening }
            cancel()
        }
        .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium)).accessibilityIdentifier("gallery-cancel")
    }

    private var title: some View {
        Text(heading).kriaType(.button).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
    }

    /// Cancel and the title share a row; at accessibility sizes they stack so neither overlaps or truncates.
    @ViewBuilder private var header: some View {
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 4) { cancelButton; title.padding(.horizontal, 12) }
        } else {
            // Long translations can collide with Cancel even at standard text sizes.
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    cancelButton
                    Spacer(minLength: 0)
                    title
                    Spacer(minLength: 0)
                    cancelButton.hidden().accessibilityHidden(true)
                }
                HStack(spacing: 8) {
                    cancelButton.fixedSize()
                    title.fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                }
            }
        }
    }

    private func selectAlbum(_ album: PHAssetCollection) {
        let options = PHFetchOptions()
        options.predicate = NSCompoundPredicate(orPredicateWithSubpredicates: kinds.mediaTypes.map {
            NSPredicate(format: "mediaType == %d", $0.rawValue)
        })
        let assets = PHAsset.fetchAssets(in: album, options: options)
        guard assets.count > 0 else {
            albumMessage = String(localized: "No matching items in this album")
            return
        }
        var ids = Set(selection.compactMap(\.itemIdentifier))
        var items = selection
        for index in 0..<assets.count {
            let id = assets.object(at: index).localIdentifier
            guard ids.insert(id).inserted else { continue }
            guard items.count < limit else {
                albumMessage = String(localized: "This album won’t fit. Choose up to \(limit) items in total.")
                return
            }
            items.append(PhotosPickerItem(itemIdentifier: id))
        }
        if let albumBudget {
            var budget = albumBudget
            let picked = PHAsset.fetchAssets(withLocalIdentifiers: Array(ids), options: nil)
            for index in 0..<picked.count {
                guard budget.accept(picked.object(at: index).mediaType == .video ? .clip : .visual) else {
                    albumMessage = String(localized: "Choose up to \(albumBudget.photos) photos and \(albumBudget.videos) videos.")
                    return
                }
            }
        }
        albumMessage = nil
        albumSelection = AlbumSelection(identifiers: items.compactMap(\.itemIdentifier))
        selection = items
    }

    private var albumMenu: some View {
        Menu {
            ForEach(albums, id: \.localIdentifier) { album in
                Button(album.localizedTitle ?? String(localized: "Untitled album")) { selectAlbum(album) }
            }
        } label: {
            HStack(spacing: 5) {
                Text("Select album").kriaType(.button)
                Image(systemName: "chevron.down").font(.caption.weight(.semibold))
            }
            .frame(minHeight: 44)
        }
        .foregroundStyle(KriaColor.ink)
        .accessibilityIdentifier("gallery-albums")
    }

    private func uploadBar(_ switchTo: @escaping (FootageSourceKind) -> Void) -> some View {
        HStack {
            cancelButton
            Spacer(minLength: 4)
            if albums.isEmpty { title } else { albumMenu }
            Spacer(minLength: 4)
            Menu {
                if let onRecord { Button("Record", systemImage: "video", action: onRecord) }
                Button("Files", systemImage: "folder") { switchTo(.files) }
                if offersSaved { Button("Saved uploads", systemImage: "tray") { switchTo(.savedUploads) } }
            } label: {
                Image(systemName: "ellipsis.circle").font(.title2).frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel("More")
            .foregroundStyle(KriaColor.ink)
        }
        .padding(.horizontal, 12)
        .frame(minHeight: 52)
    }

    var body: some View {
        VStack(spacing: 0) {
            if let onSwitch {
                uploadBar(onSwitch)
            } else {
                header.padding(.horizontal, 12).frame(minHeight: 56)
            }
            if let albumMessage {
                Text(albumMessage).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("gallery-limit")
            }
            Group {
                if onSwitch != nil {
                    UploadPhotosPicker(selection: $selection, limit: limit, filter: filter,
                                       initialIDs: albumSelection?.identifiers ?? selection.compactMap(\.itemIdentifier))
                        .id(albumSelection?.id)
                } else {
                    LibraryGalleryGrid(selection: $selection, limit: limit, kinds: kinds, onRecord: onRecord)
                }
            }
            let layout = onSwitch == nil || typeSize.isAccessibilitySize || confirmationDetail != nil
                ? AnyLayout(VStackLayout(spacing: 8)) : AnyLayout(HStackLayout(spacing: 12))
            layout {
                if let confirmationDetail {
                    Text(confirmationDetail).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                        .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
                } else {
                    Text("\(count) of \(limit) selected").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        .accessibilityIdentifier("gallery-count")
                        .layoutPriority(1)
                }
                // Counts only what this visit added: clips that were already attached when it opened are not "added".
                let changed = addedCount > 0 || removedAny
                let primaryTitle: String = {
                    if addedCount > 0 { return kinds == .videos ? String(localized: "Add \(addedCount) clips") : String(localized: "Add \(addedCount) items") }
                    if removedAny { return String(localized: "Done") }
                    return kinds == .videos ? String(localized: "Choose clips") : String(localized: "Choose items")
                }()
                Button(confirmationTitle ?? primaryTitle) { close(addedCount > 0 && count >= limit) }
                    .buttonStyle(KriaButtonStyle(role: changed ? .primary : .secondary, fullWidth: true))
                    .disabled(!changed).accessibilityIdentifier("photos-picker-done")
            }
            .padding(.horizontal, 24).padding(.top, 8).padding(.bottom, 12).background(KriaColor.paper)
        }
        .background(KriaColor.paper)
        .onAppear { if opening == nil { opening = selection } }
        .onChange(of: selection) { albumMessage = nil }
        .task {
            guard onSwitch != nil, limit > 1 else { return }
            let result = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
            albums = (0..<result.count).map { result.object(at: $0) }
        }
    }
}

struct ClipSelectionCapacity: Equatable, Sendable {
    let maximum: Int
    let existing: Int
    let reserved: Int
    /// Clips the library-backed picker will show pre-selected. They are already counted in
    /// `existing`/`reserved`, and they count against the picker's own selection limit too.
    var preselected = 0

    var remaining: Int { max(0, maximum - existing - reserved) }

    /// What to pass as `maxSelectionCount`. Preselected items occupy picker slots, but clips added
    /// via Files or a voiceover occupy project slots the picker can never show — so this is the
    /// project cap minus everything that is invisible to the picker as a selection.
    /// `max(1, …)` because PhotosUI treats 0 as "unlimited".
    var pickerSelectionLimit: Int {
        // Never below what is already seeded: a limit under the seed would make the picker drop items,
        // which reads as un-choosing them. Reachable when the cap drops under what is attached (a
        // format switch, or capabilities falling back), and then there is simply no room to add more.
        max(1, preselected, min(maximum, maximum - max(0, existing + reserved - preselected)))
    }

    func acceptedCount(requested: Int) -> Int {
        min(max(0, requested), remaining)
    }
}

/// KRI-1981 follow-up: what one callback of Apple's continuous picker means for the clips Kria already counts.
///
/// The picker runs out of process: the app never sees which cells are checked, only each callback's whole list, one
/// callback per change (`.continuousAndOrdered`). A reopened picker gets the earlier clips as
/// `preselectedAssetIdentifiers`, and iOS 26.1-26.3 ignore that list: on hosted CI (26.2) six earlier clips were drawn
/// unchecked and the first new tap returned only itself, which read as six unticks. So a clip missing from a callback
/// is not by itself an untick. A clip Kria counts leaves only on proof that the picker held it and let it go:
/// - an earlier callback of this picker returned it, and this one drops exactly that clip and adds nothing; or
/// - this is the first callback, and it is the preselection, in its order, less exactly that clip, with two or more
///   left. A picker that drew nothing returns one clip after one tap, so this is the creator unticking a clip the
///   picker drew as checked.
/// Only complete callbacks count (every result has an identifier), and the first reading needs the callback before it
/// complete as well: an incomplete callback breaks the chain, so the next one cannot drop a clip it did not also see
/// completely before. `[]` is the untick of a last single clip only. Anything else keeps every clip: a callback that
/// drops several at once, an empty first callback, or a first callback that fits both readings (two earlier clips, one
/// returned). Once the sheet is closing (`close()`: Cancel, Done, a rebuild or teardown) no callback changes anything;
/// Apple's cancel delivers `[]` as well, and Cancel has already put the opening selection back. New picks fill up to
/// `limit` in total, counting the clips kept; the rest are refused, for the picker to deselect. With a limit of 1 the
/// picker gets no preselection and is one slot, so a pick replaces the clip there.
struct ContinuousPickerSelection: Equatable, Sendable {
    struct Outcome: Equatable, Sendable {
        /// Kria's selection after the callback.
        var selection: [String]
        /// New picks that do not fit under `limit`; the picker must be told to deselect them.
        var refused: [String] = []
    }

    /// The identifiers passed to the picker as `preselectedAssetIdentifiers` (none when `limit` is 1).
    let preselected: [String]
    /// The picker's own `selectionLimit`: what the creator saw they could choose when it opened.
    let limit: Int
    /// What the last callback returned, if it was complete; nil before the first and after an incomplete one.
    private var held: [String]?
    private var started = false
    private var closed = false
    /// Picks refused last time, which the picker may still show: dropping one is not the creator's untick.
    private var refusedLastTime: Set<String> = []

    init(preselected: [String], limit: Int) {
        self.preselected = preselected
        self.limit = limit
    }

    /// `returned`: the callback's asset identifiers, in its order (nil for a result without one). `current`: Kria's
    /// selection when the callback arrives.
    mutating func receive(_ returned: [String?], current: [String]) -> Outcome {
        guard !closed else { return Outcome(selection: current) }
        let ids = returned.compactMap { $0 }
        let returnedSet = Set(ids)
        let complete = !returned.contains(nil)
        var unticked: String?
        if complete, let held {
            let dropped = held.filter { !returnedSet.contains($0) && !refusedLastTime.contains($0) }
            if dropped.count == 1, returnedSet.isSubset(of: Set(held)), !ids.isEmpty || held.count == 1 { unticked = dropped[0] }
        } else if complete, !started {
            let missing = preselected.filter { !returnedSet.contains($0) }
            if missing.count == 1, ids.count >= 2, ids == preselected.filter({ $0 != missing[0] }) { unticked = missing[0] }
        }
        started = true
        held = complete ? ids : nil
        var selection = current.filter { $0 != unticked }
        var refused: [String] = []
        for id in ids where !selection.contains(id) {
            if limit <= 1 { selection = [id] } else if selection.count < limit { selection.append(id) } else { refused.append(id) }
        }
        refusedLastTime = Set(refused)
        return Outcome(selection: selection, refused: refused)
    }

    /// The sheet is closing (Cancel, Done, a rebuild or teardown): later callbacks are no longer the creator choosing.
    mutating func close() { closed = true }
}

/// KRI-1981 (review of 7fcef1df1): what one change of the picker's selection does to the ledger. While the sheet is
/// open, a clip the ledger held when it opened is let go only when the sheet closes by Done. An untick that reached the
/// ledger at once cancelled or detached that upload and pruned its Retry line, so Cancel, which puts the opening
/// selection back, could only pick it again as a new upload. Clips picked during the visit start and leave at once.
///
/// Review of 331bee8a3: that clip keeps its place in the project until Done, so at the role's limit a new pick that
/// needs its place waits for it. Started at once, its reservation reached a project the unticked clip still filled, and
/// the server refused it. A pick waits only for a place such a clip holds; picks that fit the room left start at once.
struct PhotoPickerVisit: Equatable, Sendable {
    struct Changes: Equatable, Sendable {
        /// Start these, in the order picked.
        var add: [String]
        /// Let these go now. The view still skips any that Photos can no longer show.
        var remove: [String]
        /// Chosen for now: their failure lines, with Retry, stay.
        var kept: Set<String>
        /// Start one of these in each place a removal in `remove` frees, once the removal is confirmed
        /// (`BackgroundUploadCoordinator.deselect(_:projectID:role:itemID:thenStart:start:)`). Only once the sheet has
        /// closed: while it is open these picks stay ticked and unsent.
        var afterRemovals: [String] = []

        var isEmpty: Bool { add.isEmpty && remove.isEmpty && afterRemovals.isEmpty }
    }

    /// The ledger's identifiers when the sheet opened; nil while it is closed.
    private(set) var opening: Set<String>?
    /// Picks given to a removal run after Done. Nothing else starts them, or gives them to a second run.
    private(set) var handedOver: Set<String> = []

    var isOpen: Bool { opening != nil }

    /// The sheet opened on `ledger`, the identifiers the ledger held then.
    mutating func open(ledger: [String]) { opening = Set(ledger) }
    /// The sheet closed, by Done, Cancel or a switch to another source.
    mutating func close() { opening = nil }
    /// `afterRemovals` of a change, as its removal run starts.
    mutating func handOver(_ picks: [String]) { handedOver.formUnion(picks) }
    /// That run has ended: each pick was started or left out.
    mutating func release(_ picks: [String]) { handedOver.subtract(picks) }

    /// `room`: how many more clips the project takes now, as `ClipSelectionCapacity.remaining` counts them. It counts
    /// the clips this visit has unticked but not let go, so a pick past it needs one of their places.
    func changes(selection: [String], ledger: [String], room: Int = .max) -> Changes {
        let diff = PhotoSelectionDiff(current: selection, known: ledger)
        let held = Set(diff.removed.filter { opening?.contains($0) == true })
        let remove = diff.removed.filter { !held.contains($0) }
        let added = diff.added.filter { !handedOver.contains($0) }
        // While the sheet is open the places are the unticked earlier clips', freed at Done; once it has closed they are
        // those of the removals that run now. A pick past those places starts as before, and the server answers it.
        let places = isOpen ? held.count : remove.count
        let waiting = Array(added.dropFirst(max(0, room)).prefix(places))
        return Changes(add: added.filter { !waiting.contains($0) }, remove: remove, kept: Set(selection).union(held),
                       afterRemovals: isOpen ? [] : waiting)
    }
}

extension DeselectOutcome {
    /// The clip left the project, or never reached it: its place is free for another pick (KRI-1981).
    var freesPlace: Bool {
        switch self {
        case .discarded, .cancelledUpload, .detached: true
        case .refused, .notTracked, .alreadyInProgress: false
        }
    }
}

/// What `BackgroundUploadCoordinator.deselect(_:projectID:role:itemID:thenStart:start:)` did: each removal's outcome,
/// in order, the picks it started, and the picks it left out because no removal made room for them.
struct RemovalsThenPicks: Equatable, Sendable {
    var outcomes: [DeselectOutcome] = []
    var started: [String] = []
    var leftOut: [String] = []
}

extension BackgroundUploadCoordinator {
    /// KRI-1981 (review of 331bee8a3): Done after unticking clips and picking others that only fit once those are out.
    /// Takes `removals` out one at a time, each awaited, and after each one that left starts the next of `picks` through
    /// `start` (false when it is no longer chosen, or already on its way). So a pick never sends its reservation while the
    /// project is still full, and none starts in the place of a clip whose removal was refused, found nothing to take
    /// out, or is still being decided by another call: those picks come back as `leftOut`, for the picker to drop.
    func deselect(_ removals: [String], projectID: UUID, role: CreationMediaRole, itemID: String?,
                  thenStart picks: [String], start: (String) -> Bool) async -> RemovalsThenPicks {
        var result = RemovalsThenPicks()
        var waiting = picks[...]
        for identifier in removals {
            let outcome = await deselect(assetIdentifier: identifier, projectID: projectID, role: role, itemID: itemID)
            result.outcomes.append(outcome)
            guard outcome.freesPlace, let next = waiting.popFirst() else { continue }
            if start(next) { result.started.append(next) }
        }
        result.leftOut = Array(waiting)
        return result
    }
}

struct ImportedMedia: Transferable {
    let url: URL
    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .movie) { try imported($0) }
        FileRepresentation(importedContentType: .image) { try imported($0) }
    }
    private static func imported(_ received: ReceivedTransferredFile) throws -> ImportedMedia {
        let destination = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString)-\(received.file.lastPathComponent)")
        try FileManager.default.copyItem(at: received.file, to: destination)
        return ImportedMedia(url: destination)
    }
}

enum FootageSourceKind: Equatable {
    case photos, savedUploads, files
    /// Not a source: opens the "Upload from" list.
    case sources
}

/// What a `FootagePickerView` draws for choosing media.
enum FootagePickerControls {
    /// Record | Upload (| third). `record` is nil where the surface cannot film.
    case tiles(record: (() -> Void)? = nil, third: KriaSourceOption? = nil)
    case sources
    case hidden
}

/// The second step after Upload (Paper S3.05d): where the media comes from.
struct UploadSourceRows: View {
    let noun: String
    var offersPhotos = true
    let offersSaved: Bool
    var canChoose: (FootageSourceKind) -> Bool = { _ in true }
    let choose: (FootageSourceKind) -> Void

    var body: some View {
        VStack(spacing: 4) {
            if offersPhotos { row("photo.on.rectangle.angled", String(localized: "Photos"), String(localized: "Pick \(noun) from your library"), .photos, id: "upload-source-photos") }
            if offersSaved { row("play.rectangle", String(localized: "Saved uploads"), String(localized: "\(noun.prefix(1).uppercased() + noun.dropFirst()) you have used before"), .savedUploads, id: "saved-uploads-open") }
            row("folder", String(localized: "Files"), String(localized: "From Files or iCloud"), .files, id: "upload-source-files")
        }
    }

    private func row(_ symbol: String, _ title: String, _ detail: String, _ kind: FootageSourceKind, id: String) -> some View {
        Button { choose(kind) } label: {
            HStack(spacing: 12) {
                Image(systemName: symbol).font(.system(size: 18)).foregroundStyle(KriaColor.ink)
                    .frame(width: 40, height: 40).background(KriaColor.fill, in: Circle())
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).kriaType(.button).foregroundStyle(KriaColor.ink)
                    Text(detail).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                }
                Spacer(minLength: 0)
            }
            .frame(minHeight: 52).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!canChoose(kind))
        .accessibilityLabel("\(title), \(detail)")
        .accessibilityIdentifier(id)
    }
}

/// Upload's source list as a short sheet, for the surfaces that are not the composer's tray.
struct UploadSourcesSheet: View {
    let noun: String
    var offersPhotos = true
    let offersSaved: Bool
    let choose: (FootageSourceKind) -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                Text("Upload from").kriaType(.heading).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
                UploadSourceRows(noun: noun, offersPhotos: offersPhotos, offersSaved: offersSaved, choose: choose)
            }
            .padding(24).frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .background(KriaColor.paper)
    }
}

/// A short sheet at normal text sizes; at accessibility sizes the rows grow, so it opens full height (and scrolls).
struct UploadSourcesDetents: ViewModifier {
    let rows: Int
    @Environment(\.dynamicTypeSize) private var typeSize

    func body(content: Content) -> some View {
        if typeSize.isAccessibilitySize {
            content.presentationDetents([.large])
        } else {
            content.presentationDetents([.height(CGFloat(120 + rows * 70)), .large])
        }
    }
}
