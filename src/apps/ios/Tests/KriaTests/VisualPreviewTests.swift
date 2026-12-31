import XCTest
@testable import Kria

/// The picture before a clip is made. The X numbers are those of "On the iPhone" in docs/pipelines/visual-asks.md.
@MainActor final class VisualPreviewTests: XCTestCase {
    private static let drawing = VisualPreview(isDrawing: true, link: nil)
    private static let ready = VisualPreview(isDrawing: false, link: "https://example.com/a-preview.jpg")
    private static let none = VisualPreview(isDrawing: false, link: nil)

    private func rig(_ client: FakeVisualPreviewClient) -> VisualPreviews {
        let previews = VisualPreviews(pollDelay: .milliseconds(1))
        previews.configure(client: client, itemID: "item")
        return previews
    }

    func testX1AnOlderServerIsNeverAsked() async throws {
        let old = try JSONDecoder().decode(CreationCapabilities.self, from: Data(#"{"formats": [], "runtime_versions": [1], "visual_ideas": true}"#.utf8))
        XCTAssertFalse(old.visualPreviewsEnabled)
        let previews = VisualPreviews(pollDelay: .milliseconds(1))
        await previews.follow("a")
        XCTAssertNil(previews.link("a", known: nil))
        XCTAssertFalse(previews.isOffered)
    }

    func testX3ItReadsUntilThereIsAPictureAndNeverAgain() async {
        let client = FakeVisualPreviewClient([.success(Self.drawing), .failure(APIError.offline), .success(Self.drawing), .success(Self.ready)])
        let previews = rig(client)
        await previews.follow("a")
        XCTAssertEqual(previews.link("a", known: nil), Self.ready.link)
        XCTAssertFalse(previews.isDrawing("a"))
        XCTAssertFalse(previews.isSeen("a"), "drawn is not seen")
        await previews.follow("a")
        XCTAssertEqual(client.calls, 4)
    }

    func testX3WhereThereWillBeNoneItStops() async {
        let refused = APIError.conflict(detail: ConflictDetail("Not now.", code: "ask_unavailable"))
        let ends: [([Result<VisualPreview, Error>], Int)] = [
            ([.success(Self.drawing), .success(Self.none)], 2), ([.success(Self.drawing), .failure(refused)], 2),
            ([.success(Self.drawing), .failure(APIError.offline)], 6),
        ]
        for (answers, calls) in ends {
            let client = FakeVisualPreviewClient(answers)
            let previews = rig(client)
            await previews.follow("a")
            XCTAssertEqual(client.calls, calls)
            XCTAssertFalse(previews.isDrawing("a"), "nothing says it is still being made")
        }
    }

    func testX3ItEndsWithTheScreen() async {
        let client = FakeVisualPreviewClient([.success(Self.drawing)])
        let previews = rig(client)
        let screen = Task { await previews.follow("a") }
        while client.calls < 2 { await Task.yield() }
        screen.cancel()
        await screen.value
        let calls = client.calls
        try? await Task.sleep(for: .milliseconds(20))
        XCTAssertEqual(client.calls, calls)
    }

    func testX4APictureOfAnotherVideoIsDropped() async {
        let client = FakeVisualPreviewClient([.success(Self.ready)])
        let previews = rig(client)
        client.onCall = { previews.configure(client: client, itemID: "other") }
        await previews.follow("a")
        XCTAssertNil(previews.link("a", known: nil))
        XCTAssertTrue(previews.isOffered)
    }
}

private final class FakeVisualPreviewClient: VisualPreviewClient, @unchecked Sendable {
    private let lock = NSLock()
    private var answers: [Result<VisualPreview, Error>]
    private var count = 0
    var onCall: (@MainActor () -> Void)?

    /// The last answer is given again and again.
    init(_ answers: [Result<VisualPreview, Error>]) { self.answers = answers }

    var calls: Int { lock.withLock { count } }

    func visualPreview(itemID: String, id: String) async throws -> VisualPreview {
        await onCall?()
        return try lock.withLock {
            count += 1
            return try (answers.count > 1 ? answers.removeFirst() : answers[0]).get()
        }
    }
}
