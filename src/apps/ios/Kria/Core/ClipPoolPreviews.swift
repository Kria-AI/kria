import Combine
import Foundation

/// The plan item's Visuals, read for the clips the chat cards show by id. A pool photo or video (`asset-<uuid>`) is
/// not chat media, so the thread state never lists it and a card event carries no picture URL on purpose (events keep
/// signed URLs forever). The iPhone looks the pictures up here instead: once per set of ids, not once per redraw.
///
/// A read that fails leaves `status == .failed` so the card can say so and offer a retry. A read older than
/// `refreshAfter` (the signed URLs live an hour) or a picture that failed to load re-reads once, so an expired URL
/// is replaced rather than left as a grey tile.
@MainActor final class ClipPoolPreviews: ObservableObject {
    enum Status: Equatable { case idle, loading, loaded, failed }
    typealias Fetch = @MainActor (String) async throws -> [CreationVisual]

    /// The signed URLs last an hour; read again well before they end.
    nonisolated static let refreshAfter: TimeInterval = 45 * 60

    @Published private(set) var visuals: [CreationVisual] = []
    @Published private(set) var status: Status = .idle

    private struct Request { var ids: [String]; var itemID: String; var fetch: Fetch }
    private var request: Request?
    private var loadedAt: Date?
    /// Pool ids the last successful read did not list (removed from Visuals): never read again for their sake alone.
    private var absent: Set<String> = []
    /// Media ids whose picture failed to load and were already answered with a fresh read.
    private var refreshedFor: Set<String> = []
    private var task: Task<Void, Never>?
    private var dirty = false
    private var clock: () -> Date

    init(clock: @escaping () -> Date = Date.init) { self.clock = clock }

    /// Makes sure the pictures for `ids` are on hand. Only `asset-` ids count; nothing happens without any.
    func ensure(ids: [String], itemID: String?, fetch: @escaping Fetch) {
        let pool = ClipPoolMedia.poolIDs(in: ids)
        guard !pool.isEmpty, let itemID else { return }
        if request?.itemID != itemID { visuals = []; loadedAt = nil; absent = []; refreshedFor = []; status = .idle }
        request = Request(ids: pool, itemID: itemID, fetch: fetch)
        guard needsRead else { return }
        start()
    }

    /// The creator asked again after a failure.
    func retry() {
        guard request != nil else { return }
        start()
    }

    /// Back in the foreground: re-read when what is on hand is old enough that its URLs may have ended.
    func refreshIfStale() {
        guard request != nil, isStale else { return }
        start()
    }

    /// A picture would not load (a signed URL that ended first). One fresh read per media id, never a loop.
    func imageFailed(mediaID: String) {
        guard request != nil, refreshedFor.insert(mediaID).inserted else { return }
        start()
    }

    /// Resolves when the read in flight (and any read queued behind it) has finished. For tests.
    func settled() async {
        while let task { await task.value }
    }

    private var isStale: Bool { loadedAt.map { clock().timeIntervalSince($0) > Self.refreshAfter } ?? true }

    private var needsRead: Bool {
        guard let request else { return false }
        if isStale { return true }
        let have = Set(visuals.map { "asset-" + $0.id.lowercased() })
        return request.ids.contains { !have.contains($0.lowercased()) && !absent.contains($0) }
    }

    private func start() {
        guard task == nil else { dirty = true; return }
        guard let request else { return }
        status = .loading
        task = Task { [weak self] in
            var read: Request? = request
            while let current = read, let self {
                self.dirty = false
                let outcome: Result<[CreationVisual], Error>
                do { outcome = .success(try await current.fetch(current.itemID)) } catch { outcome = .failure(error) }
                let succeeded = self.finish(outcome, for: current)
                // Another read only for what changed meanwhile; a failed read is never repeated on its own.
                read = self.dirty || (succeeded && self.needsRead) ? self.request : nil
            }
            self?.task = nil
        }
    }

    @discardableResult
    private func finish(_ outcome: Result<[CreationVisual], Error>, for read: Request) -> Bool {
        guard read.itemID == request?.itemID else { return false }
        switch outcome {
        case .success(let assets):
            visuals = assets
            loadedAt = clock()
            let have = Set(assets.map { "asset-" + $0.id.lowercased() })
            absent = Set((request?.ids ?? read.ids).filter { !have.contains($0.lowercased()) })
            status = .loaded
            return true
        case .failure:
            // A refresh that fails keeps the pictures already on hand; only a card with a picture still missing says so.
            let have = Set(visuals.map { "asset-" + $0.id.lowercased() })
            let missing = (request?.ids ?? read.ids).contains { !have.contains($0.lowercased()) }
            status = missing || visuals.isEmpty ? .failed : .loaded
            return false
        }
    }
}
