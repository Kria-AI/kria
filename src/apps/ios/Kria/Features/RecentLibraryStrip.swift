import Photos
import SwiftUI

/// Newest library clips on the empty footage stage, so Montage and other upload-only formats
/// are not a single Upload tile. A tap toggles selection; See all opens the library picker.
struct RecentLibraryStrip: View {
    let takesPhotos: Bool
    let maximumClipCount: Int
    @Binding var selected: [String]
    let openLibrary: () -> Void
    @State private var identifiers: [String] = []
    @State private var durations: [String: TimeInterval] = [:]
    @State private var libraryGeneration = 0
    @State private var libraryObserver = RecentLibraryObserver()
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        // Keep a real container so `.task` still runs while the strip is empty.
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Recent").kriaType(.label).foregroundStyle(KriaColor.ink)
                Spacer(minLength: 0)
                Button("See all", action: openLibrary)
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
                    .accessibilityIdentifier(takesPhotos ? "choose-photos-videos" : "choose-videos")
            }
            if !identifiers.isEmpty {
                // The chat pins its own initial offset to the bottom; a nested horizontal strip
                // inherits that as trailing unless it names a leading start of its own.
                ScrollViewReader { proxy in
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(identifiers, id: \.self) { identifier in
                                let number = selected.firstIndex(of: identifier).map { $0 + 1 }
                                Button { toggle(identifier) } label: {
                                    RecentLibraryThumb(identifier: identifier)
                                        .modifier(GalleryTileChrome(number: number, duration: durations[identifier]))
                                }
                                .buttonStyle(KriaControlPressStyle())
                                .accessibilityLabel(String(localized: "Recent clip"))
                                .accessibilityValue(number.map { String(localized: "Selected, \($0)") } ?? String(localized: "Not selected"))
                                .accessibilityAddTraits(number != nil ? .isSelected : [])
                                .accessibilityIdentifier("recent-library-\(identifier)")
                                .id(identifier)
                            }
                        }
                    }
                    .defaultScrollAnchor(.leading)
                    .defaultScrollAnchor(.leading, for: .initialOffset)
                    .defaultScrollAnchor(.leading, for: .sizeChanges)
                    .onAppear { scrollToNewest(proxy) }
                    .onChange(of: identifiers) { _, _ in scrollToNewest(proxy) }
                    .accessibilityIdentifier("recent-library-strip")
                }
            }
        }
        .task { await loadUntilReady() }
        .onAppear {
            libraryObserver.onChange = { libraryGeneration += 1 }
            Task { await loadUntilReady() }
        }
        .onDisappear { libraryObserver.stop() }
        .onChange(of: libraryGeneration) { _, _ in Task { await loadUntilReady() } }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await loadUntilReady() } }
        }
    }

    private func toggle(_ identifier: String) {
        if let index = selected.firstIndex(of: identifier) {
            selected.remove(at: index)
        } else if selected.count < maximumClipCount {
            selected.append(identifier)
        }
    }

    /// Photos permission can still be settling on first paint, and the picker may seed or grant
    /// access after this strip has already loaded empty. Keep retrying until clips appear, access
    /// is refused, or the library reports a change. The picker asks for access; this strip never
    /// prompts on its own.
    private func loadUntilReady() async {
        for _ in 0..<40 {
            await load()
            if !identifiers.isEmpty { return }
            let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            if status == .denied || status == .restricted { return }
            try? await Task.sleep(for: .milliseconds(250))
        }
    }

    private func load() async {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited else { return }
        // Register only after access exists. Observing earlier can raise the Photos prompt
        // from the empty stage, which this strip must never do.
        libraryObserver.start()
        let options = PHFetchOptions()
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        options.fetchLimit = 12
        let mediaType: PHAssetMediaType? = takesPhotos ? nil : .video
        let result: PHFetchResult<PHAsset>
        if let mediaType {
            result = PHAsset.fetchAssets(with: mediaType, options: options)
        } else {
            result = PHAsset.fetchAssets(with: options)
        }
        var ids: [String] = []
        var lengths: [String: TimeInterval] = [:]
        result.enumerateObjects { asset, _, stop in
            if takesPhotos || asset.mediaType == .video {
                ids.append(asset.localIdentifier)
                if asset.mediaType == .video { lengths[asset.localIdentifier] = asset.duration }
            }
            if ids.count >= 12 { stop.pointee = true }
        }
        identifiers = ids
        durations = lengths
        selected.removeAll { !ids.contains($0) }
    }

    private func scrollToNewest(_ proxy: ScrollViewProxy) {
        guard let first = identifiers.first else { return }
        proxy.scrollTo(first, anchor: .leading)
    }
}

/// Reloads the recent strip when Photos finishes seeding or the user grants access in the picker.
private final class RecentLibraryObserver: NSObject, PHPhotoLibraryChangeObserver, @unchecked Sendable {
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

private struct RecentLibraryThumb: View {
    let identifier: String
    @State private var image: UIImage?

    var body: some View {
        ZStack {
            KriaColor.fill
            if let image {
                Image(uiImage: image).resizable().scaledToFill()
            } else {
                Image(systemName: "video.fill")
                    .font(.system(size: 16, weight: .medium))
                    .foregroundStyle(KriaColor.mutedInk)
            }
        }
        .frame(width: 64, height: 84)
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(KriaColor.line, lineWidth: 1)
        }
        .task {
            for await next in GalleryThumbnailLoader.shared.images(assetIdentifier: identifier) {
                image = next
            }
        }
    }
}
