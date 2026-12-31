import Foundation

/// The picture of a change on the creator's own shot, before a clip of it is made (`services/visual_previews.py`).
struct VisualPreview: Decodable, Equatable, Sendable {
    let isDrawing: Bool
    /// Works for an hour.
    let link: String?

    init(isDrawing: Bool, link: String?) { (self.isDrawing, self.link) = (isDrawing, link) }

    private enum CodingKeys: String, CodingKey { case state, link = "preview_url" }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        link = try container.decodeIfPresent(String.self, forKey: .link)
        // Any other state, also a newer server's: there is nothing to wait for.
        isDrawing = try container.decode(String.self, forKey: .state) == "drawing"
    }
}

protocol VisualPreviewClient: Sendable {
    /// `id`: an idea, or the ask it became; they share it. The first call starts the picture, later ones read it.
    func visualPreview(itemID: String, id: String) async throws -> VisualPreview
}

extension KriaAPIClient {
    func visualPreview(itemID: String, id: String) async throws -> VisualPreview { throw APIError.unsupported }
}

extension KriaAPI {
    func visualPreview(itemID: String, id: String) async throws -> VisualPreview {
        try await request(path: "plan-items/\(itemID)/visual-previews/\(id)", method: "POST", bodyData: nil, decode: VisualPreview.self)
    }
}

/// The previews of one video, for every screen that shows an idea or an ask. A picture is ordered when its idea is on the
/// screen. The failure list (X1 to X7) is in docs/pipelines/visual-asks.md.
@MainActor final class VisualPreviews: ObservableObject {
    private static let unansweredReads = 5

    @Published private var found: [String: VisualPreview] = [:]
    /// Pictures that were really on the screen. Only such a one is sent along with "Make clip".
    @Published private(set) var seen: Set<String> = []
    @Published private(set) var isOffered = false

    private var edit: (client: any VisualPreviewClient, itemID: String)?
    /// Answers for another video are dropped.
    private var generation = 0
    private let pollDelay: Duration

    init(pollDelay: Duration = .seconds(3)) { self.pollDelay = pollDelay }

    func configure(client: any VisualPreviewClient, itemID: String) {
        if edit?.itemID != itemID { clear() }
        edit = (client, itemID)
        if !isOffered { isOffered = true }
    }

    func clear() {
        generation += 1
        (edit, found, seen) = (nil, [:], [])
        if isOffered { isOffered = false }
    }

    /// `known`: the link that came with the idea or the ask.
    func link(_ id: String, known: String?) -> String? { known ?? found[id]?.link }
    func isDrawing(_ id: String) -> Bool { found[id]?.isDrawing == true }
    func isSeen(_ id: String) -> Bool { seen.contains(id) }
    func saw(_ id: String) { if !seen.contains(id) { seen.insert(id) } }

    /// Orders the picture and reads it until there is one or there will be none. It ends with the view that awaits it.
    func follow(_ id: String) async {
        guard let edit, found[id].map(\.isDrawing) != false else { return }
        let started = generation
        var silent = 0
        while !Task.isCancelled {
            do {
                let next = try await edit.client.visualPreview(itemID: edit.itemID, id: id)
                guard started == generation else { return }
                if found[id] != next { found[id] = next }
                guard next.isDrawing else { return }
                silent = 0
            } catch {
                guard started == generation, !Task.isCancelled else { return }
                silent += 1
                // The card is whole without the picture, so this is no message to her. The next time it appears it asks again.
                guard CutawayProblem(error) == .unreachable, silent < Self.unansweredReads else { return found[id] = nil }
            }
            try? await Task.sleep(for: pollDelay)
            guard started == generation else { return }
        }
    }
}
