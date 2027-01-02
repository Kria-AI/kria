import Photos
import PhotosUI
import SwiftUI

/// In-app Photos gallery for the start of creation (KRI-282 follow-up): newest first, video duration badges,
/// pick-order numbers, and Photos-style slide-to-select (the system picker can't be given that).
///
/// It edits the same `[PhotosPickerItem]` the system picker edits (built from `localIdentifier`s), so the
/// upload ledger, diffing, proxy and un-choose paths downstream are untouched. Used under full or limited
/// Photos access; denied access stays on the host sheet's empty state.
struct LibraryGalleryGrid: View {
    @Binding var selection: [PhotosPickerItem]
    let limit: Int
    let kinds: LibraryMediaKinds
    /// First cell of the grid: film instead of picking. Nil hides the cell.
    var onRecord: (() -> Void)?
    /// Bumped after the limited-library picker or a return from Settings so the grid re-fetches.
    var reloadToken = 0
    @State private var assets: PHFetchResult<PHAsset>?
    @State private var dragBase: LibraryGallerySelection?
    @State private var limitMessage: String?
    @State private var tapToken = 0
    private let loader = GalleryThumbnailLoader.shared
    private let columns = Array(repeating: GridItem(.flexible(), spacing: 2), count: 4)

    private var current: LibraryGallerySelection {
        LibraryGallerySelection(ids: selection.compactMap(\.itemIdentifier), limit: limit)
    }

    var body: some View {
        VStack(spacing: 0) {
            if let assets, assets.count > 0 {
                DragSelectScrollView(
                    isEnabled: true,
                    isSelected: { index in
                        guard index < assets.count else { return false }
                        return current.contains(assets.object(at: index).localIdentifier)
                    },
                    begin: { dragBase = current },
                    apply: { indices, isOn in
                        guard let base = dragBase else { return }
                        var next = base
                        next.apply(indices.filter { $0 < assets.count }.map { assets.object(at: $0).localIdentifier }, selected: isOn)
                        write(next)
                    },
                    end: { dragBase = nil }
                ) {
                    LazyVGrid(columns: columns, spacing: 2) {
                        if let onRecord { recordCell(onRecord) }
                        ForEach(0..<assets.count, id: \.self) { index in
                            tile(assets.object(at: index), index: index).dragSelectTile(index: index)
                        }
                    }
                }
                .accessibilityIdentifier("gallery-grid")
                .accessibilityValue("\(assets.count)")
            } else if assets != nil {
                ContentUnavailableView(emptyTitle, systemImage: "photo.on.rectangle")
                    .frame(maxHeight: .infinity)
            } else {
                KriaContentSkeleton(layout: .tiles(spacing: 2), label: "Loading…").frame(maxHeight: .infinity, alignment: .top)
            }
            if let limitMessage {
                Text(limitMessage).kriaType(.caption).foregroundStyle(KriaColor.mutedInk).frame(minHeight: 28)
                    .accessibilityIdentifier("gallery-limit")
            }
        }
        .sensoryFeedback(.selection, trigger: selection.count)
        .sensoryFeedback(.warning, trigger: tapToken)
        .task(id: reloadToken) { load() }
    }

    private var emptyTitle: String {
        kinds == .videos ? String(localized: "No videos in Photos") : kinds == .images ? String(localized: "No photos in Photos") : String(localized: "No photos or videos in Photos")
    }

    private func recordCell(_ record: @escaping () -> Void) -> some View {
        Button(action: record) {
            VStack(spacing: 8) {
                Image(systemName: KriaSourceOption.recordSymbol).font(.system(size: 24)).foregroundStyle(KriaColor.ink)
                Text("Record").kriaType(.label).foregroundStyle(KriaColor.ink).lineLimit(1).minimumScaleFactor(0.5)
            }
            .padding(.horizontal, 4)
            .frame(maxWidth: .infinity).aspectRatio(1, contentMode: .fit)
            .background(KriaColor.fill).contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityIdentifier("gallery-record")
    }

    private func load() {
        let options = PHFetchOptions()
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        let types = kinds.mediaTypes
        options.predicate = NSCompoundPredicate(orPredicateWithSubpredicates: types.map { NSPredicate(format: "mediaType == %d", $0.rawValue) })
        assets = PHAsset.fetchAssets(with: options)
    }

    private func write(_ next: LibraryGallerySelection) {
        guard next.ids != selection.compactMap(\.itemIdentifier) else { return }
        let existing = Dictionary(selection.compactMap { item in item.itemIdentifier.map { ($0, item) } }, uniquingKeysWith: { first, _ in first })
        selection = next.ids.map { existing[$0] ?? PhotosPickerItem(itemIdentifier: $0) }
        limitMessage = nil
    }

    private func tap(_ id: String) {
        var next = current
        if next.toggle(id) == .refusedAtLimit {
            limitMessage = String(localized: "You can choose up to \(limit) here.")
            tapToken += 1
            return
        }
        write(next)
    }

    private func tile(_ asset: PHAsset, index: Int) -> some View {
        let id = asset.localIdentifier
        let number = current.number(of: id)
        return Button { tap(id) } label: {
            Color.clear
                .aspectRatio(1, contentMode: .fit)
                .overlay { GalleryThumbnail(asset: asset, loader: loader) }
                .clipped()
                .modifier(GalleryTileChrome(number: number, duration: asset.mediaType == .video ? asset.duration : nil))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(asset.mediaType == .video ? String(localized: "Video, \(Self.duration(asset.duration))") : String(localized: "Photo"))
        .accessibilityValue(number.map { String(localized: "Selected, \($0)") } ?? String(localized: "Not selected"))
        .accessibilityAddTraits(number != nil ? .isSelected : [])
        .accessibilityIdentifier("gallery-tile-\(index)")
    }

    static func duration(_ seconds: TimeInterval) -> String { GalleryTileChrome.duration(seconds) }
}

/// One thumbnail: opportunistic request (fast low-res first), network access on so iCloud-only assets still
/// show a poster. Cancelled when the tile scrolls away.
struct GalleryThumbnail: View {
    let asset: PHAsset
    let loader: GalleryThumbnailLoader
    @State private var image: UIImage?

    var body: some View {
        ZStack {
            KriaColor.zinc.opacity(0.14)
            if let image { Image(uiImage: image).resizable().scaledToFill() }
        }
        .clipped()
        .task(id: asset.localIdentifier) {
            let stream = loader.images(for: asset)
            for await next in stream { image = next }
        }
        .accessibilityHidden(true)
    }
}

final class GalleryThumbnailLoader: @unchecked Sendable {
    /// One for the app, so a picked clip's row asks the manager that just drew its tile, with the same request.
    static let shared = GalleryThumbnailLoader()
    private let manager = PHCachingImageManager()
    private let size = CGSize(width: 240, height: 240)

    /// The tile's images for an asset known only by its identifier. Empty without library access: fetching would
    /// otherwise prompt for it.
    func images(assetIdentifier: String) -> AsyncStream<UIImage> {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited,
              let asset = PHAsset.fetchAssets(withLocalIdentifiers: [assetIdentifier], options: nil).firstObject else {
            return AsyncStream { $0.finish() }
        }
        return images(for: asset)
    }

    func images(for asset: PHAsset) -> AsyncStream<UIImage> {
        AsyncStream { continuation in
            let options = PHImageRequestOptions()
            options.deliveryMode = .opportunistic
            options.resizeMode = .fast
            options.isNetworkAccessAllowed = true
            let request = manager.requestImage(for: asset, targetSize: size, contentMode: .aspectFill, options: options) { image, info in
                if let image { continuation.yield(image) }
                let degraded = (info?[PHImageResultIsDegradedKey] as? Bool) ?? false
                if !degraded || (info?[PHImageCancelledKey] as? Bool) == true || info?[PHImageErrorKey] != nil { continuation.finish() }
            }
            continuation.onTermination = { [manager] _ in manager.cancelImageRequest(request) }
        }
    }
}
