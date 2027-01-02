import SwiftUI
import Photos
import PhotosUI
import UIKit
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
/// Mixed montage footage commits only after confirmation. Limited access uses the Kria grid.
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
    @State private var photosAccess = LibraryPhotosPickerSheet.PhotosLibraryAccess.denied
    /// How many of the chosen assets the library can still show. Fetched when the set changes, not
    /// per render: the picker's limit must count what it will actually display.
    @State private var showablePreselectedCount = 0
    @State private var selectionMessage: String?
    @State private var photosPickerHasNewFootage = false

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
            let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            libraryAuthorized = status == .authorized || status == .limited
            refreshShowablePreselected()
            startLaunchedSource()
        }
        .onChange(of: launchSource.wrappedValue) { _, _ in startLaunchedSource() }
        .onChange(of: preselectedIdentifiers) { _, _ in refreshShowablePreselected() }
        .modifier(photosPicker)
        .onChange(of: photoItems) { _, items in
            // Mixed montage picks and picks made without Photos access commit on Done, not on each tick.
            if montagePhotos == nil, libraryAuthorized { reconcile(items) }
        }
        .fileImporter(
            isPresented: $showingFileImporter,
            allowedContentTypes: role.isAudio ? [.audio] : role == .visual || montagePhotos != nil ? visualContentTypes : [.movie],
            allowsMultipleSelection: role.isAudio && onAudioFileSelected != nil ? false : remaining > 1,
            onCompletion: importFiles,
            onCancellation: launchedSourceCancelled
        )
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
        let onConfirmed: (([PhotosPickerItem]) -> Void)? = mixed
            ? { importMontagePhotos($0) }
            : libraryAuthorized ? nil : { importUnidentified($0) }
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
            photosAccess: photosAccess,
            heading: heading,
            offersSaved: libraryEnabled,
            savedUploads: libraryEnabled ? SavedUploadsPickerHost(
                projectID: projectID, itemID: itemID, role: role, destination: destination,
                capacity: selectionCapacity.remaining, uploads: uploads,
                montagePhotoCapacity: montagePhotoRemaining,
                onAdded: { photosPickerHasNewFootage = true }
            ) : nil,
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
                    action: {
                        hostLaunched = false
                        if uploadsDirectly { beginImport(source: .files) }
                        else if role.isAudio { openSources() }
                        else { start(.photos) }
                    }),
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
        case .sources: if role.isAudio { openSources() } else { beginImport(source: .photos) }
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
        photosAccess = await LibraryPhotosPickerSheet.photosAccess()
        libraryAuthorized = photosAccess == .full || photosAccess == .limited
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
        // A failed clip stays ticked in the picker. Its error line goes when the user un-ticks it.
        uploads.pruneSelectionFailures(projectID: projectID, role: role, itemID: itemID, chosen: Set(items.compactMap(\.itemIdentifier)))
        // Diff against what the coordinator already knows, never against `@State`: `.id(role)`
        // resets `@State`, and a seeded selection would then read as "everything is new" and
        // upload every clip again.
        let diff = PhotoSelectionDiff(current: items.compactMap(\.itemIdentifier), known: preselectedIdentifiers)
        guard !diff.isEmpty else { return }
        if reportsPickerSelection, !diff.added.isEmpty { photosPickerHasNewFootage = true }
        let byIdentifier = Dictionary(items.compactMap { item in item.itemIdentifier.map { ($0, item) } }, uniquingKeysWith: { first, _ in first })
        for identifier in diff.added {
            guard let item = byIdentifier[identifier] else { continue }
            uploads.select(.init(assetIdentifier: identifier, projectID: projectID, role: role, purpose: uploadPurpose, itemID: itemID, limit: limit, attachedMediaIDs: attachedMediaIDs)) {
                // Gallery picks have no item provider (KRI-282 regression): PhotoItemFileLoader reads them from Photos.
                try await PhotoItemFileLoader().load(item: item, identifier: identifier)
            }
        }
        // Only what the library can still show can have been un-ticked. Anything else was dropped by the
        // picker (a deleted photo, an over-limit seed), which must never be treated as the user's
        // decision: it would remove the clip from the project.
        let removable = Set(Self.resolvable(diff.removed))
        for identifier in diff.removed where removable.contains(identifier) { Task { await unchoose(identifier) } }
    }

    private func unchoose(_ identifier: String) async {
        let outcome = await uploads.deselect(assetIdentifier: identifier, projectID: projectID, role: role, itemID: itemID)
        // The first call for this asset will decide, and re-diffing before it finishes would find the
        // same removal again and re-issue it in a loop.
        if outcome == .alreadyInProgress { return }
        if case .refused(let reason) = outcome {
            // Put it back: leaving it un-chosen would show a screen that disagrees with the project.
            selectionMessage = reason
            if !photoItems.contains(where: { $0.itemIdentifier == identifier }) {
                photoItems.append(PhotosPickerItem(itemIdentifier: identifier))
            }
            return
        }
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
        if !libraryAuthorized { photoItems = [] }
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


/// Hosts the one upload screen for every Photos access: real checkmarks and live selection when the library can be
/// read, and an explanation with the permission-free system picker when it can't.
///
/// KRI-175: continuous selection drops the system picker's Add/Cancel, and `.photosPicker` can't be
/// given toolbar items, so the library-backed picker is hosted inline in our own screen with a Done
/// button.
private struct FootagePhotosPicker: ViewModifier {
    @Binding var isPresented: Bool
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let kinds: LibraryMediaKinds
    let albumBudget: MontageFootageBudget?
    let libraryBacked: Bool
    var photosAccess: LibraryPhotosPickerSheet.PhotosLibraryAccess = .full
    let heading: String
    let offersSaved: Bool
    var savedUploads: SavedUploadsPickerHost? = nil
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
    @State private var cancelled = false
    @State private var afterDismiss: (() -> Void)?

    private func completeSelectionIfNeeded() {
        guard didChooseNewFootage else { return }
        didChooseNewFootage = false
        onSelectionCompleted?()
    }

    func body(content: Content) -> some View {
        // Always host the unified sheet. Limited or denied Photos access used to fall through to the
        // system picker, which has no Files or Saved uploads controls.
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
                heading: heading, offersSaved: offersSaved, savedUploads: savedUploads,
                selection: $selection, limit: limit, filter: filter, kinds: kinds,
                albumBudget: albumBudget, libraryBacked: libraryBacked,
                photosAccess: photosAccess,
                onRecord: onRecord.map { record in { afterDismiss = record; isPresented = false } },
                onSwitch: onSwitch.map { switchTo in { kind in afterDismiss = { switchTo(kind) }; isPresented = false } },
                cancel: { cancelled = true; isPresented = false },
                savedFinished: {
                    // Photos ticked before switching to Saved uploads still land. Live selection has already sent its
                    // own (`onConfirmed` is nil then); every other access commits them here.
                    if !selection.isEmpty { onConfirmed?(selection) }
                    didChooseNewFootage = true
                    isPresented = false
                }
            ) { filled in
                onConfirmed?(selection)
                closedByFilling = filled
                isPresented = false
            }
        }
    }
}

/// Host data for the Saved uploads tab inside the unified picker.
struct SavedUploadsPickerHost {
    let projectID: UUID
    let itemID: String?
    let role: CreationMediaRole
    let destination: ProjectUploadDestination
    let capacity: Int
    let uploads: BackgroundUploadCoordinator
    let montagePhotoCapacity: Int?
    let onAdded: () -> Void
}

private struct UploadPhotosPicker: UIViewControllerRepresentable {
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let initialIDs: [String]

    func makeUIViewController(context: Context) -> PHPickerViewController {
        var config = PHPickerConfiguration(photoLibrary: .shared())
        config.filter = filter
        config.selectionLimit = limit
        config.selection = .continuousAndOrdered
        config.disabledCapabilities = [.selectionActions]
        if limit > 1 { config.preselectedAssetIdentifiers = initialIDs }
        let picker = PHPickerViewController(configuration: config)
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ controller: PHPickerViewController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(selection: $selection) }

    final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let selection: Binding<[PhotosPickerItem]>

        init(selection: Binding<[PhotosPickerItem]>) { self.selection = selection }

        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            selection.wrappedValue = results.compactMap { result in
                result.assetIdentifier.map { PhotosPickerItem(itemIdentifier: $0) }
            }
        }
    }
}

struct LibraryPhotosPickerSheet: View {
    enum PhotosLibraryAccess { case full, limited, denied }

    /// Only `.authorized`. Editor galleries still require full access.
    static func hasFullAccess() async -> Bool {
        await photosAccess() == .full
    }

    /// Uploads show Apple's picker under full access and the Kria grid under limited access. Denied stays on this
    /// sheet with an empty state.
    static func photosAccess() async -> PhotosLibraryAccess {
        let args = ProcessInfo.processInfo.arguments
        if args.contains("-ui-testing-no-photo-library") || args.contains("-ui-testing-photo-library-denied") {
            return .denied
        }
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        let resolved = status == .notDetermined ? await PHPhotoLibrary.requestAuthorization(for: .readWrite) : status
        if args.contains("-ui-testing-photo-library-limited") {
            return (resolved == .authorized || resolved == .limited) ? .limited : .denied
        }
        switch resolved {
        case .authorized: return .full
        case .limited: return .limited
        default: return .denied
        }
    }

    let heading: String
    var confirmationTitle: String? = nil
    var confirmationDetail: String? = nil
    let offersSaved: Bool
    var savedUploads: SavedUploadsPickerHost? = nil
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let filter: PHPickerFilter
    let kinds: LibraryMediaKinds
    var albumBudget: MontageFootageBudget? = nil
    /// True when Photos access is full or limited, so ticks carry the identifier of their library item.
    var libraryBacked = true
    var photosAccess: PhotosLibraryAccess = .full
    let onRecord: (() -> Void)?
    let onSwitch: ((FootageSourceKind) -> Void)?
    /// Puts back what was ticked when the sheet opened, then closes without moving the host on.
    let cancel: () -> Void
    var savedFinished: (() -> Void)? = nil
    let close: (_ filled: Bool) -> Void
    @State private var showsSystemFallback = false
    @State private var galleryReload = 0
    @State private var limitedLibraryObserver = LimitedLibraryReloadObserver()
    @State private var limitedLibraryChanges = LimitedLibraryChangeSource()
    @State private var segment = GallerySegment.photos
    /// Saved uploads are being attached: leaving now would close the sheet again once they finish.
    @State private var savedBusy = false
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

    private enum GallerySegment: Hashable { case photos, saved }

    private var showsSaved: Bool { segment == .saved && savedUploads != nil }
    /// Apple's picker needs full access: under limited access the Kria grid shows the allowed items instead.
    private var usesApplePicker: Bool { onSwitch != nil && photosAccess == .full && libraryBacked }
    private var count: Int {
        libraryBacked ? selection.compactMap(\.itemIdentifier).count : selection.count
    }
    private var openingIDs: Set<String> { Set((opening ?? selection).compactMap(\.itemIdentifier)) }
    private var addedCount: Int {
        if libraryBacked { return selection.compactMap(\.itemIdentifier).filter { !openingIDs.contains($0) }.count }
        return max(0, selection.count - (opening ?? []).count)
    }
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

    /// Cancel, the album or title, and Record. The limited grid has its own Record cell.
    private var uploadBar: some View {
        HStack {
            cancelButton.disabled(savedBusy)
            Spacer(minLength: 4)
            if albums.isEmpty || showsSaved { title } else { albumMenu }
            Spacer(minLength: 4)
            if let onRecord, photosAccess != .limited {
                Button(action: onRecord) {
                    Image(systemName: KriaSourceOption.recordSymbol).font(.title3).frame(minWidth: 44, minHeight: 44)
                }
                .accessibilityLabel("Record")
                .accessibilityIdentifier("gallery-record")
                .foregroundStyle(KriaColor.ink)
                .disabled(savedBusy)
            } else {
                // Keeps the title centred.
                Color.clear.frame(width: 44, height: 44).accessibilityHidden(true)
            }
        }
        .padding(.horizontal, 12)
        .frame(minHeight: 52)
    }

    /// Photos | Saved uploads, and Files: on screen whatever the Photos access is.
    private var sourceRow: some View {
        HStack(spacing: 8) {
            if offersSaved {
                KriaSegmentedControl(options: [(String(localized: "Photos"), GallerySegment.photos), (String(localized: "Saved uploads"), .saved)], selection: Binding(
                    get: { segment },
                    set: { next in
                        show(next)
                        if next == .saved, savedUploads == nil { onSwitch?(.savedUploads) }
                    }), fillsWidth: true, paperSelection: true)
                    .accessibilityIdentifier("gallery-segments")
            } else {
                Spacer(minLength: 0)
            }
            Button { onSwitch?(.files) } label: { Label("Files", systemImage: "folder") }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium)).accessibilityIdentifier("gallery-files")
        }
        .padding(.horizontal, 16).padding(.bottom, 8)
        .disabled(savedBusy)
    }

    var body: some View {
        VStack(spacing: 0) {
            if onSwitch != nil {
                uploadBar
                sourceRow
            } else {
                header.padding(.horizontal, 12).frame(minHeight: 56)
            }
            if let albumMessage, !showsSaved {
                Text(albumMessage).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("gallery-limit")
            }
            mediaContent
            if !showsSaved { footer }
        }
        .background(KriaColor.paper)
        .photosPicker(isPresented: $showsSystemFallback, selection: $selection, maxSelectionCount: limit,
                      selectionBehavior: .ordered, matching: filter, photoLibrary: .shared())
        .onAppear {
            if opening == nil { opening = selection }
            if photosAccess == .limited { startLimitedLibraryObserver() }
        }
        .onDisappear { stopLimitedLibraryObserver() }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)) { _ in
            galleryReload += 1
        }
        .onChange(of: selection) { albumMessage = nil }
        .task {
            guard usesApplePicker, limit > 1 else { return }
            let result = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
            albums = (0..<result.count).map { result.object(at: $0) }
        }
    }

    @ViewBuilder private var mediaContent: some View {
        if showsSaved, let savedUploads {
            SavedUploadsView(
                projectID: savedUploads.projectID, itemID: savedUploads.itemID, role: savedUploads.role,
                destination: savedUploads.destination, capacity: savedUploads.capacity, uploads: savedUploads.uploads,
                onAdded: savedUploads.onAdded,
                onChoosePhotos: { show(.photos) },
                montagePhotoCapacity: savedUploads.montagePhotoCapacity,
                embeddedInPicker: true,
                onEmbeddedFinished: { savedFinished?() },
                onEmbeddedBusy: { savedBusy = $0 }
            )
        } else if photosAccess == .denied || !libraryBacked {
            deniedPhotosState
        } else if usesApplePicker {
            UploadPhotosPicker(selection: $selection, limit: limit, filter: filter,
                               initialIDs: albumSelection?.identifiers ?? selection.compactMap(\.itemIdentifier))
                .id(albumSelection?.id)
        } else {
            VStack(spacing: 0) {
                if photosAccess == .limited {
                    addMorePhotosRow
                }
                LibraryGalleryGrid(selection: $selection, limit: limit, kinds: kinds, onRecord: onRecord, reloadToken: galleryReload)
            }
        }
    }

    /// How many are ticked, and the one button that leaves with them.
    private var footer: some View {
        let layout = onSwitch == nil || typeSize.isAccessibilitySize || confirmationDetail != nil
            ? AnyLayout(VStackLayout(spacing: 8)) : AnyLayout(HStackLayout(spacing: 12))
        return layout {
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

    private func show(_ next: GallerySegment) {
        // The picker is created again when Photos comes back, and reads its preselection then: the current ticks,
        // not the ones of the last album chosen.
        albumSelection = nil
        segment = next
    }

    private var addMorePhotosRow: some View {
        Button(action: presentLimitedLibraryPicker) {
            HStack(spacing: 8) {
                Image(systemName: "plus").font(.system(size: 15, weight: .semibold))
                Text("Add more photos").kriaType(.button)
                Spacer(minLength: 0)
            }
            .foregroundStyle(KriaColor.ink)
            .padding(.horizontal, 16)
            .frame(maxWidth: .infinity, minHeight: 44)
            .background(KriaColor.fill)
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("gallery-add-more-photos")
    }

    private var deniedPhotosState: some View {
        VStack(spacing: 16) {
            Text("Kria can't see your photos.")
                .kriaType(.body)
                .foregroundStyle(KriaColor.mutedInk)
                .multilineTextAlignment(.center)
            Button("Allow access", action: openAppSettings)
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                .accessibilityIdentifier("gallery-allow-access")
            Button("Choose without access") { showsSystemFallback = true }
                .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
                .accessibilityIdentifier("gallery-choose-without-access")
        }
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("gallery-photos-denied")
    }

    private func presentLimitedLibraryPicker() {
        #if DEBUG
        // UI tests cannot drive the system limited-library picker. Add one video to Photos, then
        // report the change through the same source the picker completion and library observer feed.
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-limited-library-adds") {
            Task {
                await Self.seedOneMoreUITestVideo()
                limitedLibraryChanges.noteChange()
            }
            return
        }
        #endif
        guard let controller = Self.topViewController() else { return }
        // The picker returns as soon as it is presented. Reload only after it closes, so newly
        // allowed items land in the same grid without dismissing the sheet.
        PHPhotoLibrary.shared().presentLimitedLibraryPicker(from: controller) { _ in
            Task { @MainActor in limitedLibraryChanges.noteChange() }
        }
    }

    #if DEBUG
    /// UI tests only: add one video after the limited grid is already showing.
    private nonisolated static func seedOneMoreUITestVideo() async {
        guard let url = KriaBranding.outroURL() else { return }
        try? await PHPhotoLibrary.shared().performChanges {
            _ = PHAssetCreationRequest.creationRequestForAssetFromVideo(atFileURL: url)
        }
    }
    #endif

    private func startLimitedLibraryObserver() {
        limitedLibraryChanges.onChange = { galleryReload += 1 }
        limitedLibraryObserver.onChange = { limitedLibraryChanges.noteChange() }
        limitedLibraryObserver.start()
    }

    private func stopLimitedLibraryObserver() {
        limitedLibraryObserver.stop()
        limitedLibraryObserver.onChange = nil
        limitedLibraryChanges.onChange = nil
    }

    private func openAppSettings() {
        guard let url = URL(string: UIApplication.openSettingsURLString) else { return }
        UIApplication.shared.open(url)
    }

    private static func topViewController() -> UIViewController? {
        guard var controller = UIApplication.shared.connectedScenes
            .compactMap({ ($0 as? UIWindowScene)?.keyWindow?.rootViewController }).first else { return nil }
        while let presented = controller.presentedViewController { controller = presented }
        return controller
    }
}

/// One reload signal for the limited grid. The Photos observer and the limited-picker completion both feed it.
@MainActor
private final class LimitedLibraryChangeSource {
    var onChange: (() -> Void)?
    func noteChange() { onChange?() }
}

/// Reloads the limited-access grid after Photos finishes changing the allowed set.
private final class LimitedLibraryReloadObserver: NSObject, PHPhotoLibraryChangeObserver, @unchecked Sendable {
    var onChange: (@MainActor () -> Void)?
    private var started = false

    func start() {
        guard !started else { return }
        started = true
        PHPhotoLibrary.shared().register(self)
    }

    func stop() {
        guard started else { return }
        started = false
        PHPhotoLibrary.shared().unregisterChangeObserver(self)
    }

    nonisolated func photoLibraryDidChange(_ changeInstance: PHChange) {
        Task { @MainActor in self.onChange?() }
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
