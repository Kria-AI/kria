import XCTest
@testable import Kria

/// Chat thumbnails come from the identity-keyed image cache (KRI-1699). A chat read again re-signs every URL, so the
/// same picture must not download twice; a picture replaced on the server must download exactly once and show.
final class ChatImageIdentityTests: XCTestCase {
    private var directory: URL!
    override func setUp() {
        super.setUp()
        directory = FileManager.default.temporaryDirectory.appending(path: "ChatImageIdentityTests-\(UUID().uuidString)")
    }
    override func tearDown() { try? FileManager.default.removeItem(at: directory); super.tearDown() }

    private final class Server: @unchecked Sendable {
        private let lock = NSLock()
        private var pictures: [String: UIColor] = [:]
        private var count = 0
        func put(_ path: String, _ color: UIColor) { lock.withLock { pictures[path] = color } }
        var fetches: Int { lock.withLock { count } }
        func serve(_ url: URL) throws -> Data {
            let color = try lock.withLock { () throws -> UIColor in
                count += 1
                guard let color = pictures[url.path] else { throw URLError(.fileDoesNotExist) }
                return color
            }
            let format = UIGraphicsImageRendererFormat(); format.scale = 1
            return UIGraphicsImageRenderer(size: CGSize(width: 64, height: 64), format: format)
                .jpegData(withCompressionQuality: 0.9) { ctx in color.setFill(); ctx.fill(CGRect(x: 0, y: 0, width: 64, height: 64)) }
        }
    }

    private func cache(_ server: Server) -> SlidePostImageCache {
        SlidePostImageCache(directory: directory) { url in try server.serve(url) }
    }

    private func signed(_ path: String) -> String { "https://storage.test\(path)?X-Goog-Signature=\(UUID().uuidString)" }

    private func media(_ id: String, posterPath: String) -> CreationAttachedMedia {
        let state: [String: JSONValue] = ["media": .array([.object([
            "media_id": .string(id), "kind": .string("video"), "filename": .string("Clip.mp4"),
            "poster_url": .string(signed(posterPath)),
        ])])]
        return CreationAttachedMedia.parse(state)[0]
    }

    private func visual(_ id: String, previewPath: String, generation: String) throws -> CreationVisual {
        let json = """
        {"id": "\(id)", "kind": "image", "status": "ready", "preview_url": "\(signed(previewPath))", "generation": "\(generation)"}
        """
        return try JSONDecoder().decode(CreationVisual.self, from: Data(json.utf8))
    }

    private func planClip(_ mediaID: String, path: String) throws -> PlanClipItem {
        let json = """
        {"index": 0, "media_id": "\(mediaID)", "kind": "image", "start_s": 0, "end_s": 2, "thumbnail_url": "\(signed(path))"}
        """
        return try JSONDecoder().decode(PlanClipItem.self, from: Data(json.utf8))
    }

    private func load(_ cache: SlidePostImageCache, key: String?, url: URL?) async throws -> UIColor {
        let key = try XCTUnwrap(key), url = try XCTUnwrap(url)
        let image = try await cache.image(assetID: key, variant: .thumb, url: url)
        return try XCTUnwrap(Self.centerColor(image))
    }

    private static func centerColor(_ image: UIImage) -> UIColor? {
        guard let cg = image.cgImage else { return nil }
        var pixel = [UInt8](repeating: 0, count: 4)
        let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        context?.draw(cg, in: CGRect(x: -CGFloat(cg.width) / 2, y: -CGFloat(cg.height) / 2, width: CGFloat(cg.width), height: CGFloat(cg.height)))
        return UIColor(red: CGFloat(pixel[0]) / 255, green: CGFloat(pixel[1]) / 255, blue: CGFloat(pixel[2]) / 255, alpha: 1)
    }

    private func assertRed(_ color: UIColor, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        color.getRed(&r, green: &g, blue: &b, alpha: &a)
        XCTAssertTrue(r > 0.8 && g < 0.2 && b < 0.2, message, file: file, line: line)
    }
    private func assertBlue(_ color: UIColor, _ message: String, file: StaticString = #filePath, line: UInt = #line) {
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        color.getRed(&r, green: &g, blue: &b, alpha: &a)
        XCTAssertTrue(b > 0.8 && r < 0.2 && g < 0.2, message, file: file, line: line)
    }

    func testAttachedClipReadAgainWithFreshSignatureIsNotFetchedAgain() async throws {
        let server = Server(); server.put("/bucket/u/poster-a.jpg", .red)
        let cache = cache(server)
        let first = media("m-1", posterPath: "/bucket/u/poster-a.jpg")
        _ = try await load(cache, key: first.thumbnailCacheKey, url: first.previewURL)
        let reread = media("m-1", posterPath: "/bucket/u/poster-a.jpg")
        XCTAssertNotEqual(first.previewURL, reread.previewURL, "the chat read re-signed the URL")
        assertRed(try await load(cache, key: reread.thumbnailCacheKey, url: reread.previewURL), "same picture")
        XCTAssertEqual(server.fetches, 1, "a re-signed URL for the same object must not download again")
    }

    func testAttachedClipWhosePosterObjectChangedIsFetchedOnceAndShowsTheNewPicture() async throws {
        let server = Server(); server.put("/bucket/u/poster-a.jpg", .red); server.put("/bucket/u/poster-b.jpg", .blue)
        let cache = cache(server)
        let before = media("m-1", posterPath: "/bucket/u/poster-a.jpg")
        assertRed(try await load(cache, key: before.thumbnailCacheKey, url: before.previewURL), "old picture")
        let after = media("m-1", posterPath: "/bucket/u/poster-b.jpg")
        assertBlue(try await load(cache, key: after.thumbnailCacheKey, url: after.previewURL), "the new picture, not the cached old one")
        assertBlue(try await load(cache, key: media("m-1", posterPath: "/bucket/u/poster-b.jpg").thumbnailCacheKey,
                                  url: after.previewURL), "and it stays")
        XCTAssertEqual(server.fetches, 2, "exactly one fetch for the replaced picture")
    }

    func testVisualReplacedBehindTheSamePathIsFetchedOnceByItsGeneration() async throws {
        let server = Server(); server.put("/bucket/v/preview.jpg", .red)
        let cache = cache(server)
        let before = try visual("v-1", previewPath: "/bucket/v/preview.jpg", generation: "100")
        assertRed(try await load(cache, key: before.thumbnailCacheKey, url: before.thumbnailURL), "old picture")
        _ = try await load(cache, key: try visual("v-1", previewPath: "/bucket/v/preview.jpg", generation: "100").thumbnailCacheKey,
                           url: before.thumbnailURL)
        XCTAssertEqual(server.fetches, 1, "same generation, re-signed: no second download")
        server.put("/bucket/v/preview.jpg", .blue)
        let edited = try visual("v-1", previewPath: "/bucket/v/preview.jpg", generation: "101")
        assertBlue(try await load(cache, key: edited.thumbnailCacheKey, url: edited.thumbnailURL), "the edited picture")
        XCTAssertEqual(server.fetches, 2, "exactly one fetch for the new generation")
    }

    private func songArt(track: String, art: String) throws -> PlanMusicPayload {
        let json = #"{"source": "catalog", "track_id": "\#(track)", "title": "Song", "art_url": "\#(art)"}"#
        return try JSONDecoder().decode(PlanMusicPayload.self, from: Data(json.utf8))
    }

    private func operation(_ id: String, path: String) throws -> GeneratedMediaOperation {
        let json = """
        {"id": "\(id)", "state": "ready", "capability": "image", "retryable": false, "asset_id": "a-\(id)",
         "preview_url": "\(signed(path))", "source_url": "\(signed(path))"}
        """
        return try JSONDecoder().decode(GeneratedMediaOperation.self, from: Data(json.utf8))
    }

    private func load(_ cache: SlidePostImageCache, _ picture: CachedPicture?) async throws -> UIColor {
        let picture = try XCTUnwrap(picture)
        return try await load(cache, key: picture.key, url: picture.url)
    }

    /// The Review sheet reads the plan again on every open; the song's art (a stored, unsigned URL) must come from
    /// the phone. An admin who changes the track's art changes the URL, and that one new picture is fetched once.
    func testSongArtReadAgainIsNotFetchedAgainAndChangedArtIsFetchedOnce() async throws {
        let server = Server(); server.put("/vi/a/hq.jpg", .red); server.put("/vi/b/hq.jpg", .blue)
        let cache = cache(server)
        let first = try songArt(track: "t-1", art: "https://img.test/vi/a/hq.jpg")
        assertRed(try await load(cache, first.art), "the art")
        assertRed(try await load(cache, try songArt(track: "t-1", art: "https://img.test/vi/a/hq.jpg").art), "read again")
        XCTAssertEqual(server.fetches, 1, "the same art must not download again")
        let changed = try songArt(track: "t-1", art: "https://img.test/vi/b/hq.jpg")
        assertBlue(try await load(cache, changed.art), "the new art, not the cached old one")
        assertBlue(try await load(cache, try songArt(track: "t-1", art: "https://img.test/vi/b/hq.jpg").art), "and it stays")
        XCTAssertEqual(server.fetches, 2, "exactly one fetch for the changed art")
    }

    /// Editor tiles show an image's display (or original) picture, keyed by that object and the source generation.
    func testEditorImageTileIsKeyedByTheObjectItShowsAndItsGeneration() async throws {
        let server = Server(); server.put("/bucket/v/original.png", .red)
        let cache = cache(server)
        func original(_ generation: String) throws -> CreationVisual {
            let json = """
            {"id": "v-1", "kind": "image", "status": "ready", "source_url": "\(signed("/bucket/v/original.png"))", "generation": "\(generation)"}
            """
            return try JSONDecoder().decode(CreationVisual.self, from: Data(json.utf8))
        }
        assertRed(try await load(cache, NativeVisualThumbnail.still(for: try original("100"))), "the original")
        _ = try await load(cache, NativeVisualThumbnail.still(for: try original("100")))
        XCTAssertEqual(server.fetches, 1, "re-signed, same generation: no second download")
        server.put("/bucket/v/original.png", .blue)
        assertBlue(try await load(cache, NativeVisualThumbnail.still(for: try original("101"))), "the edited picture")
        XCTAssertEqual(server.fetches, 2, "exactly one fetch for the new generation")
    }

    /// A made overlay is an immutable object per operation: a re-signed preview never downloads again, a new
    /// operation's picture downloads once.
    func testGeneratedOverlayPreviewIsKeyedByOperationNotSignature() async throws {
        let server = Server(); server.put("/bucket/g/op-1.png", .red); server.put("/bucket/g/op-2.png", .blue)
        let cache = cache(server)
        assertRed(try await load(cache, try operation("op-1", path: "/bucket/g/op-1.png").preview), "first overlay")
        _ = try await load(cache, try operation("op-1", path: "/bucket/g/op-1.png").preview)
        XCTAssertEqual(server.fetches, 1)
        assertBlue(try await load(cache, try operation("op-2", path: "/bucket/g/op-2.png").preview), "the remade overlay")
        XCTAssertEqual(server.fetches, 2)
    }

    /// Transparent overlays and stickers sit on a coloured wash: the copy read back from disk must stay transparent.
    func testTransparentPictureStaysTransparentWhenReadBackFromDisk() async throws {
        let format = UIGraphicsImageRendererFormat(); format.scale = 1; format.opaque = false
        let png = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 64), format: format).pngData { ctx in
            UIColor.red.setFill(); ctx.fill(CGRect(x: 0, y: 0, width: 8, height: 8))
        }
        let url = URL(string: signed("/bucket/g/sticker.png"))!
        _ = try await SlidePostImageCache(directory: directory) { _ in png }.image(assetID: "sticker", variant: .thumb, url: url)
        let reread = SlidePostImageCache(directory: directory) { _ in throw URLError(.notConnectedToInternet) }
        let image = try await reread.image(assetID: "sticker", variant: .thumb, url: url)
        let cg = try XCTUnwrap(image.cgImage)
        var pixel = [UInt8](repeating: 0, count: 4)
        let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        context?.draw(cg, in: CGRect(x: -CGFloat(cg.width) / 2, y: -CGFloat(cg.height) / 2, width: CGFloat(cg.width), height: CGFloat(cg.height)))
        XCTAssertEqual(pixel[3], 0, "the clear centre must stay clear after a disk round trip")
    }

    func testOpaquePhotoIsStillStoredAsJPEG() async throws {
        let server = Server(); server.put("/bucket/p/photo.jpg", .red)
        _ = try await load(cache(server), key: "photo", url: URL(string: signed("/bucket/p/photo.jpg")))
        let files = try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        XCTAssertEqual(files.count, 1)
        XCTAssertEqual(try Data(contentsOf: try XCTUnwrap(files.first)).prefix(2), Data([0xFF, 0xD8]), "a photo stays a small JPEG on disk")
    }

    func testPlanClipThumbnailIsKeyedByObjectNotSignature() async throws {
        let server = Server(); server.put("/bucket/p/photo.jpg", .red); server.put("/bucket/p/other.jpg", .blue)
        let cache = cache(server)
        let first = try planClip("p-1", path: "/bucket/p/photo.jpg")
        _ = try await load(cache, key: first.thumbnailCacheKey, url: first.thumbnailURL)
        let again = try planClip("p-1", path: "/bucket/p/photo.jpg")
        _ = try await load(cache, key: again.thumbnailCacheKey, url: again.thumbnailURL)
        XCTAssertEqual(server.fetches, 1)
        let swapped = try planClip("p-1", path: "/bucket/p/other.jpg")
        assertBlue(try await load(cache, key: swapped.thumbnailCacheKey, url: swapped.thumbnailURL), "a different object is a different picture")
        XCTAssertEqual(server.fetches, 2)
    }
}
