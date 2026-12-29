import Photos
import SwiftUI

/// Newest library clips on the empty footage stage, so Montage and other upload-only formats
/// are not a single Upload tile. A tap opens the same library picker as Upload.
struct RecentLibraryStrip: View {
    let takesPhotos: Bool
    let openLibrary: () -> Void
    @State private var identifiers: [String] = []
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        // Keep a real container so `.task` still runs while the strip is empty.
        VStack(alignment: .leading, spacing: 8) {
            if !identifiers.isEmpty {
                HStack {
                    Text("Recent").kriaType(.label).foregroundStyle(KriaColor.ink)
                    Spacer(minLength: 0)
                    Button("See all", action: openLibrary)
                        .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
                        .accessibilityIdentifier("recent-library-see-all")
                }
                // The chat pins its own initial offset to the bottom; a nested horizontal strip
                // inherits that as trailing unless it names a leading start of its own.
                ScrollViewReader { proxy in
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(identifiers, id: \.self) { identifier in
                                Button(action: openLibrary) {
                                    RecentLibraryThumb(identifier: identifier)
                                }
                                .buttonStyle(KriaControlPressStyle())
                                .accessibilityLabel(String(localized: "Recent clip"))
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
        .onAppear { Task { await loadUntilReady() } }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await loadUntilReady() } }
        }
    }

    /// Photos permission can still be settling on first paint. Retry briefly so the strip appears
    /// once access is granted. The picker asks for access; this strip never prompts on its own.
    private func loadUntilReady() async {
        for _ in 0..<20 {
            await load()
            if !identifiers.isEmpty { return }
            let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            if status == .denied || status == .restricted || status == .notDetermined { return }
            try? await Task.sleep(for: .milliseconds(250))
        }
    }

    private func load() async {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited else { return }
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
        result.enumerateObjects { asset, _, stop in
            if takesPhotos || asset.mediaType == .video {
                ids.append(asset.localIdentifier)
            }
            if ids.count >= 12 { stop.pointee = true }
        }
        identifiers = ids
    }

    private func scrollToNewest(_ proxy: ScrollViewProxy) {
        guard let first = identifiers.first else { return }
        proxy.scrollTo(first, anchor: .leading)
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
