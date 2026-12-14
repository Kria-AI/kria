import AVFoundation
import CryptoKit
import UIKit

/// KRI-1788: one small picture per source file, kept on disk, that a timeline tile shows until a frame of its own
/// decodes. With it the timeline is not blank on open, and a flick that outruns a slow decoder still meets pictures.
///
/// Written at import (`prepare(for:)`) and from a file's first decoded tile when the import wrote none (`keep(_:for:)`:
/// server downloads, clips imported before posters). Read from disk once per file and then held, so a tile has it on
/// its first frame (`poster(for:)`). The disk name is the file's path under the app's home folder (the container path
/// moves between app updates) plus its size and modification date, so a file changed on disk never finds its old
/// picture; one already read is dropped by `forgetChanged`.
final class TimelinePosterCache: @unchecked Sendable {
    static let shared = TimelinePosterCache(directory: FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        .appendingPathComponent("KriaTimelinePosters", isDirectory: true))
    static let maxPixel: CGFloat = 192

    fileprivate struct Stamp: Equatable, Sendable { let size: Int; let modified: Int64 }
    private struct Held { let stamp: Stamp?; let image: UIImage? }

    private let directory: URL
    private let home: String
    private let limit: Int
    private let lock = NSLock()
    /// What a look at the disk found per file, a miss included, so a view body never reads the disk twice.
    private var held: [URL: Held] = [:]
    private var writes: [UUID: Task<Void, Never>] = [:]
    /// Moved on by `removeAll` (sign-out). Work that began before it (an import poster still decoding, a version taken
    /// before a tile decoded, a disk read) lands holding and writing nothing, so no picture of the signed-out account's
    /// clips is made after its posters were deleted.
    private var account = 0
    private var memoryWarning: NSObjectProtocol?
    /// The import poster's decode; a test holds it open to sign out while it runs.
    private let firstFrame: @Sendable (URL) async -> UIImage?

    init(directory: URL, home: String = NSHomeDirectory(), limit: Int = 600,
         firstFrame: @escaping @Sendable (URL) async -> UIImage? = { await TimelinePosterCache.firstFrame(of: $0) }) {
        self.directory = directory
        self.home = URL(fileURLWithPath: home).resolvingSymlinksInPath().path
        self.limit = limit
        self.firstFrame = firstFrame
        memoryWarning = NotificationCenter.default.addObserver(forName: UIApplication.didReceiveMemoryWarningNotification,
            object: nil, queue: nil) { [weak self] _ in self?.removeHeld() }
    }

    deinit { memoryWarning.map(NotificationCenter.default.removeObserver) }

    /// The file's poster, or nil when none was written for this version of the file. The first look reads the disk
    /// (a ~10 KB JPEG); later ones are a locked lookup, safe from a view body.
    func poster(for url: URL) -> UIImage? {
        lock.lock()
        if let known = held[url] { lock.unlock(); return known.image }
        let started = account
        lock.unlock()
        let stamp = Self.stamp(url)
        let image = stamp.flatMap { UIImage(contentsOfFile: path(url, $0).path)?.preparingForDisplay() }
        lock.lock(); defer { lock.unlock() }
        if let known = held[url] { return known.image }
        guard account == started else { return nil }
        holdLocked(url, Held(stamp: stamp, image: image))
        return image
    }

    /// About 80 KB a poster: past `heldLimit` files (many projects in one session) the next looks read the disk again.
    private let heldLimit = 300
    private func holdLocked(_ url: URL, _ entry: Held) {
        if held[url] == nil, held.count >= heldLimit { held.removeAll() }
        held[url] = entry
    }

    /// Import: writes a poster from the file's first frame, unless this version of the file has one. A file that is
    /// missing, unreadable or not fully local gets none, and nothing is left behind.
    func prepare(for url: URL) async {
        let started = lock.withLock { account }
        guard let stamp = Self.stamp(url), !FileManager.default.fileExists(atPath: path(url, stamp).path),
              let image = await firstFrame(url) else { return }
        // The file changed while its frame decoded: that frame belongs to neither version.
        guard Self.stamp(url) == stamp else { return }
        // Written here, on the caller's own task: the editor's resolver waits for this, and a write handed to another
        // task waited for that task to be scheduled (seconds on a busy phone or CI simulator). It is registered under the
        // lock after the account check, so `removeAll` waits for it or it never starts.
        let (finished, finish) = AsyncStream<Never>.makeStream()
        let id = UUID()
        let registered = lock.withLock { () -> Bool in
            guard account == started else { return false }
            holdLocked(url, Held(stamp: stamp, image: image))
            writes[id] = Task { for await _ in finished {} }
            return true
        }
        guard registered else { return }
        if !FileManager.default.fileExists(atPath: path(url, stamp).path) { write(image, for: url, stamp: stamp) }
        finish.finish()
        lock.withLock { writes[id] = nil }
    }

    /// Which version of a file a decode is about to read, or nil when the file already has a poster held (nothing to
    /// keep). Taken before the decode, so `keep` never files a picture of the old file under the new one's name.
    struct Version: Equatable, Sendable { fileprivate let stamp: Stamp; fileprivate let account: Int }

    func versionToKeep(_ url: URL) -> Version? {
        lock.lock()
        let hasPoster = held[url]?.image != nil, current = account
        lock.unlock()
        return hasPoster ? nil : Self.stamp(url).map { Version(stamp: $0, account: current) }
    }

    /// A decoded tile becomes the poster of a file whose import wrote none, so its next open starts from a picture.
    /// Nothing is kept when the file changed since `version` was taken. The disk write runs off the caller.
    func keep(_ image: UIImage, for url: URL, decodedFrom version: Version) {
        guard Self.stamp(url) == version.stamp else { return }
        lock.lock(); defer { lock.unlock() }
        guard version.account == account, held[url]?.image == nil else { return }
        holdLocked(url, Held(stamp: version.stamp, image: image))
        startWriteLocked(image, for: url, stamp: version.stamp)
    }

    /// Started under the lock after the account was checked, so `removeAll` either waits for this write or it is never
    /// started; and its own removal from `writes` always runs after this insert.
    private func startWriteLocked(_ image: UIImage, for url: URL, stamp: Stamp) {
        let id = UUID()
        let task = Task.detached(priority: .utility) { [self] in
            if !FileManager.default.fileExists(atPath: path(url, stamp).path) { write(image, for: url, stamp: stamp) }
            lock.withLock { writes[id] = nil }
        }
        writes[id] = task
    }

    /// Drops the held poster of every file whose size or date changed since it was read, and returns those files.
    @discardableResult
    func forgetChanged(_ urls: some Sequence<URL>) -> [URL] {
        let known: [(URL, Stamp?)] = {
            lock.lock(); defer { lock.unlock() }
            return Set(urls).compactMap { url in held[url].map { (url, $0.stamp) } }
        }()
        let changed = known.filter { Self.stamp($0.0) != $0.1 }.map(\.0)
        guard !changed.isEmpty else { return [] }
        lock.lock(); defer { lock.unlock() }
        for url in changed { held[url] = nil }
        return changed
    }

    /// Posters stay on disk; the next look reads them again.
    func removeHeld() {
        lock.lock(); defer { lock.unlock() }
        held.removeAll()
    }

    /// Sign-out: no picture of the account's clips stays on the phone, held or on disk, and none is made afterwards by
    /// work that was still running.
    func removeAll() async {
        lock.withLock { account += 1 }
        await writesFinished()
        removeHeld()
        try? FileManager.default.removeItem(at: directory)
    }

    /// Waits for the disk writes `prepare` and `keep` started.
    func writesFinished() async {
        let pending: [Task<Void, Never>] = { lock.lock(); defer { lock.unlock() }; return Array(writes.values) }()
        for task in pending { await task.value }
    }

    // MARK: - Disk

    private func key(_ url: URL) -> String {
        var path = url.resolvingSymlinksInPath().path
        if path.hasPrefix(home + "/") { path.removeFirst(home.count) }
        return SHA256.hash(data: Data(path.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined()
    }

    private func path(_ url: URL, _ stamp: Stamp) -> URL {
        directory.appendingPathComponent("\(key(url))-\(stamp.size)-\(stamp.modified).jpg")
    }

    private func write(_ image: UIImage, for url: URL, stamp: Stamp) {
        guard let data = image.jpegData(compressionQuality: 0.7) else { return }
        let fileManager = FileManager.default
        try? fileManager.createDirectory(at: directory, withIntermediateDirectories: true)
        let target = path(url, stamp)
        // Atomic: a write cut short by the app being killed leaves no half poster under the real name.
        guard (try? data.write(to: target, options: .atomic)) != nil else { return }
        let names = (try? fileManager.contentsOfDirectory(atPath: directory.path)) ?? []
        // Older versions of this file's poster are never read again.
        let prefix = key(url) + "-"
        for name in names where name.hasPrefix(prefix) && name != target.lastPathComponent {
            try? fileManager.removeItem(at: directory.appendingPathComponent(name))
        }
        if names.count > limit { prune() }
    }

    /// Keeps the newest posters, down to five sixths of the limit, so a full folder does not prune on every write.
    private func prune() {
        let fileManager = FileManager.default
        let files = ((try? fileManager.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.contentModificationDateKey])) ?? [])
            .filter { $0.pathExtension == "jpg" }
            .map { ($0, (try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast) }
            .sorted { $0.1 > $1.1 }
        for (file, _) in files.dropFirst(limit * 5 / 6) { try? fileManager.removeItem(at: file) }
    }

    private static func stamp(_ url: URL) -> Stamp? {
        guard let values = try? url.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey]),
              let size = values.fileSize, let modified = values.contentModificationDate else { return nil }
        return Stamp(size: size, modified: Int64((modified.timeIntervalSince1970 * 1000).rounded()))
    }

    static func firstFrame(of url: URL) async -> UIImage? {
        if NativeDownloadedMedia.isStillImage(url) { return KriaCropFrameLoader.photo(at: url, maxPixel: maxPixel) }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: maxPixel, height: maxPixel)
        // The first key frame: it needs no other frame to decode.
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = CMTime(value: 1, timescale: 1)
        guard let frame = try? await generator.image(at: .zero).image else { return nil }
        return UIImage(cgImage: frame)
    }
}
