import Foundation
import UIKit

/// KRI-1787: the intro-style looks this iPhone already has, so "Try intro styles" opens on them instead of an empty picker.
///
/// An offer is the route's (`IntroStylesOffer.parse`) for ONE title: the key is the account, the item and variant, the
/// saved edit the editor loaded (`base_generation`) and her title rows as they are now (words, ids and window). Anything
/// else gets its own offer, so a changed title, another edit, another video or another account never shows these
/// looks. The route stores nothing and is deterministic for that key; an offer is kept ten minutes at most, a bound on
/// what the key does not see (a photo added to her card pool, a server switch). Only offers are kept: "nothing fits"
/// can change with what the key does not see (a photo she adds to her cards), so the panel asks again on every open.
/// Sign-out empties it.
@MainActor
final class IntroStylesStore {
    static let shared = IntroStylesStore()

    static let lifetime: TimeInterval = 600
    static let capacity = 8

    private struct Entry {
        let offer: IntroStylesOffer
        let stored: Date
    }

    private var entries: [String: Entry] = [:]
    /// Oldest first, for eviction.
    private var order: [String] = []
    private let now: () -> Date

    init(now: @escaping () -> Date = Date.init) { self.now = now }

    /// The offer for `key` while it is fresh.
    func offer(for key: String) -> IntroStylesOffer? {
        guard let entry = entries[key] else { return nil }
        guard now().timeIntervalSince(entry.stored) < Self.lifetime else {
            remove(key)
            return nil
        }
        return entry.offer
    }

    func store(_ offer: IntroStylesOffer, for key: String) {
        remove(key)
        entries[key] = Entry(offer: offer, stored: now())
        order.append(key)
        while order.count > Self.capacity { remove(order[0]) }
    }

    func remove(_ key: String) {
        entries[key] = nil
        order.removeAll { $0 == key }
    }

    func removeAll() {
        entries.removeAll()
        order.removeAll()
    }
}

/// KRI-1787: each look's still, drawn once and reused while the look is the same, so a tile shows its picture on the
/// panel's first frame. A still is kept only for an option equal to the one it was drawn for (rows, preview layers,
/// cards), on the same project; a look the server changes is drawn again. Bounded by memory (`NSCache`), emptied on
/// sign-out.
@MainActor
final class IntroStylePreviewStore {
    static let shared = IntroStylePreviewStore()

    private final class Still {
        let option: IntroStylesOffer.Option
        let rendered: DesignPreviewRenderer.Rendered
        init(option: IntroStylesOffer.Option, rendered: DesignPreviewRenderer.Rendered) {
            self.option = option
            self.rendered = rendered
        }
    }

    private let stills = NSCache<NSString, Still>()
    private var drawing: [String: Task<DesignPreviewRenderer.Rendered?, Never>] = [:]

    init() {
        // A 540 x 960 still is ~2 MB decoded: about two offers' worth.
        stills.totalCostLimit = 24 << 20
    }

    private static func key(_ option: IntroStylesOffer.Option, scope: String, projectID: UUID?) -> String {
        [scope, projectID?.uuidString ?? "", option.key].joined(separator: "\u{1}")
    }

    /// The still already drawn for exactly this option, if any.
    func still(for option: IntroStylesOffer.Option, scope: String, projectID: UUID?) -> DesignPreviewRenderer.Rendered? {
        guard let still = stills.object(forKey: Self.key(option, scope: scope, projectID: projectID) as NSString),
              still.option == option else { return nil }
        return still.rendered
    }

    /// The option's still: the stored one, the drawing already under way, or a new drawing. A still drawn over the
    /// poster or no picture is returned but drawn again next time (her clip may be on the phone by then).
    func render(_ option: IntroStylesOffer.Option, scope: String, projectID: UUID?) async -> DesignPreviewRenderer.Rendered? {
        guard let preview = option.preview else { return nil }
        let key = Self.key(option, scope: scope, projectID: projectID)
        if let still = still(for: option, scope: scope, projectID: projectID), still.backdrop == .footage { return still }
        if let running = drawing[key] { return await running.value }
        let task = Task { @MainActor in
            await Perf.measureAsync("introStyles.preview", option.key) {
                await DesignPreviewRenderer.render(preview, projectID: projectID, cards: option.previewCards)
            }
        }
        drawing[key] = task
        let rendered = await task.value
        drawing[key] = nil
        if let rendered {
            stills.setObject(Still(option: option, rendered: rendered), forKey: key as NSString,
                             cost: rendered.image.bytesPerRow * rendered.image.height)
        }
        return rendered
    }

    /// Draws every look of `offer` that has no still yet, one at a time, so the panel opens on pictures.
    func prepare(_ offer: IntroStylesOffer, scope: String, projectID: UUID?) async {
        for option in offer.options where option.preview != nil {
            if Task.isCancelled { return }
            if still(for: option, scope: scope, projectID: projectID)?.backdrop == .footage { continue }
            _ = await render(option, scope: scope, projectID: projectID)
        }
    }

    func removeAll() {
        stills.removeAllObjects()
        drawing.values.forEach { $0.cancel() }
        drawing.removeAll()
    }
}

/// KRI-1787: what the editor's prefetch waits on: the editor's last document change (an edit, maybe to the title; the
/// session decides whether there is a title to fetch for), and whether the "Try intro styles" entry is on screen (then
/// the looks are fetched sooner). Two integers, so an editor redraw never walks her text rows to build it.
struct IntroStylesPrefetch: Equatable {
    let documentChange: Int
    let entryOnScreen: Bool
}
