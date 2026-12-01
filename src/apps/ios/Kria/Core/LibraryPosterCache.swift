import Foundation

extension SlidePostImageCache {
    /// Gallery posters, keyed by poster identity: a freshly signed URL for a poster already seen never downloads it
    /// again. Lives in Caches (the system may reclaim it) and is removed on sign-out.
    static let library = SlidePostImageCache(
        directory: FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appending(path: "LibraryPosters", directoryHint: .isDirectory),
        fetch: { url in
            #if DEBUG
            if let data = try await PerfFixture.posterData(for: url) { return data }
            #endif
            return try await SlidePostImageCache.defaultFetch(url)
        }
    )
}

extension ProjectSummary {
    /// What identifies this poster's picture. The server's poster identity when it sends one (it changes when the
    /// selected render or frame does); otherwise the object path of the signed URL, which stays the same across
    /// re-signs. Nil without a poster.
    var posterCacheKey: String? {
        guard let posterURL else { return nil }
        return "\(id.uuidString)|\(posterIdentity ?? posterURL.path)"
    }
}

extension CreationAttachedMedia {
    /// The object path of the poster, which a re-sign keeps. Chat uploads are create-only
    /// (`x-goog-if-generation-match: 0`), so a new picture arrives under a new path or media id.
    var thumbnailCacheKey: String? { previewURL.map { "media|\(id)|\($0.path)" } }
}

extension PlanClipItem {
    var thumbnailCacheKey: String? { thumbnailURL.map { ["plan-clip", mediaID ?? "", $0.path].joined(separator: "|") } }
}

/// A picture's signed URL and its stable identity in `SlidePostImageCache.library` (see `CachedPosterImage`).
struct CachedPicture: Equatable {
    let url: URL
    let key: String
}

extension CreationVisual {
    var thumbnailURL: URL? { previewURL ?? (kind == "image" ? displayURL : nil) }
    var thumbnailCacheKey: String? { thumbnailURL.map { picture(at: $0).key } }
    /// Path plus the source generation: an edited image can keep its path.
    func picture(at url: URL) -> CachedPicture { CachedPicture(url: url, key: "visual|\(id)|\(url.path)|\(sourceGeneration ?? "")") }
}

extension PlanMusicPayload {
    /// The track's stored art URL is not signed and stays the same across plan reads; new art is a new URL.
    var art: CachedPicture? { artURL.map { CachedPicture(url: $0, key: "song-art|\($0.absoluteString)") } }
}

extension GeneratedMediaOperation {
    var preview: CachedPicture? { (previewURL ?? sourceURL).map { Self.preview(operationID: id, url: $0) } }
    /// Each operation writes its output once (`upload_local_file_immutable`), so its object path never changes bytes.
    static func preview(operationID: String, url: URL) -> CachedPicture {
        CachedPicture(url: url, key: "generated|\(operationID)|\(url.path)")
    }
}
