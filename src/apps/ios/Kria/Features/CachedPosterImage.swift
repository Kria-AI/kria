import SwiftUI

/// `AsyncImage` that remembers pictures by identity (`SlidePostImageCache.library`). A poster's signed URL changes on
/// every fetch of the library, so `AsyncImage` (keyed by URL) downloaded every poster again each time the gallery
/// opened; here the same picture is found in memory, then on disk, and only then fetched.
struct CachedPosterImage<Content: View>: View {
    let url: URL
    /// Stable identity of the picture (`ProjectSummary.posterCacheKey`), never the URL.
    let key: String
    /// Only the image cache, never `url`: a row restored from an earlier launch, whose signed URL may have expired.
    var cacheOnly = false
    var variant: SlidePostImageCache.Variant = .poster
    let content: (AsyncImagePhase) -> Content
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var phase: AsyncImagePhase
    @State private var shownKey: String?

    init(url: URL, key: String, cacheOnly: Bool = false, variant: SlidePostImageCache.Variant = .poster,
         @ViewBuilder content: @escaping (AsyncImagePhase) -> Content) {
        self.url = url
        self.key = key
        self.cacheOnly = cacheOnly
        self.variant = variant
        self.content = content
        // A picture already decoded in memory is on the first frame, with no placeholder in between.
        if let hit = SlidePostImageCache.library.cachedImage(assetID: key, variant: variant) {
            _phase = State(initialValue: .success(Image(uiImage: hit)))
            _shownKey = State(initialValue: key)
        } else {
            _phase = State(initialValue: .empty)
            _shownKey = State(initialValue: nil)
        }
    }

    var body: some View {
        // Until a picture is shown, a freshly signed URL retries (a failed or expired one never reloads by itself);
        // once shown, re-signs change nothing.
        content(phase)
            .animation(KriaMotion.isReduced(reduceMotion) ? nil : .easeOut(duration: 0.16), value: phase.image != nil)
            .task(id: "\(key)|\(cacheOnly)|\(shownKey == key ? "" : url.absoluteString)") { await load() }
    }

    private func load() async {
        guard shownKey != key else { return }
        phase = .empty
        if cacheOnly {
            if let image = await SlidePostImageCache.library.storedImage(assetID: key, variant: variant) {
                phase = .success(Image(uiImage: image))
                shownKey = key
            }
            return
        }
        do {
            let image = try await SlidePostImageCache.library.image(assetID: key, variant: variant, url: url)
            phase = .success(Image(uiImage: image))
            shownKey = key
        } catch {
            phase = .failure(error)
        }
    }
}
