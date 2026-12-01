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

extension CreationVisual {
    var thumbnailURL: URL? { previewURL ?? (kind == "image" ? displayURL : nil) }
    /// Path plus the source generation: an edited image can keep its path.
    var thumbnailCacheKey: String? { thumbnailURL.map { "visual|\(id)|\($0.path)|\(sourceGeneration ?? "")" } }
}
