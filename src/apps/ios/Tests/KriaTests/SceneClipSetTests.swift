import XCTest
@testable import Kria

/// KRI-1741: the creator asks for a scene in a Montage, where a scene is a clip of its own. Failure modes pinned here:
/// a second tap or a retry after a lost answer opening two sets; a failed open saying nothing; the opened set not
/// reaching the coordinator; a clip read as a cover, so its row offers the change actions the server refuses and does
/// not say the video gets longer; the card of a Montage saying Kria "found no spoken words".
@MainActor
final class SceneClipSetTests: XCTestCase {
    private func set(_ id: String = "s1", mode: String = "clip") throws -> SceneSet {
        let body: [String: Any] = ["v": 1, "set_id": id, "phase": "done", "origin": "creator", "request": "", "max_scenes": 4,
                                   "skipped": "no_speech", "scenes": [[
                                       "id": "o1", "title": "A big 3", "shows": "A big 3", "mode": mode, "quote": "", "own": true, "prompt": "A big 3",
                                       "state": "ready", "operation_id": "op", "start_s": 0, "length_s": 6, "retryable": false,
                                       "placement_id": "scene-0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c01"]]]
        return try XCTUnwrap(SceneSet.parse(JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: body))))
    }

    func testAClipSaysTheVideoGetsLongerAndOffersNoChange() throws {
        let set = try set(), clip = try XCTUnwrap(set.scenes.first)
        XCTAssertEqual(clip.placedMode, .clip)
        XCTAssertNil(clip.cardID, "the server refuses every change of a clip")
        XCTAssertNil(set.scene(card: "scene-0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c01"))
        XCTAssertNotNil(SceneCardText.modeLine(clip.placedMode, length: clip.length))
        // The same placement id on a planned Talking cover stays a cover that can be changed.
        let cover = try XCTUnwrap(self.set(mode: "cover").scenes.first)
        XCTAssertEqual(cover.placedMode, .cover)
        XCTAssertNotNil(cover.cardID)
    }

    func testAMontageAsksForADescriptionInsteadOfBlamingMissingWords() throws {
        let montage = try XCTUnwrap(SceneCardText.skipped("no_speech", isMontage: true))
        XCTAssertNotEqual(montage, SceneCardText.skipped("no_speech"))
        XCTAssertEqual(SceneCardText.skipped("too_short", isMontage: true), SceneCardText.skipped("too_short"))
    }

    func testAskingOpensOneSetAndARetryAsksForTheSameOne() async throws {
        let client = OpenClient(answer: try set("ignored"))
        client.failures = 1
        var refreshes = 0
        let coordinator = SceneSetCoordinator(client: client, threadID: UUID(), refresh: { refreshes += 1 }, retryDelay: .milliseconds(1))
        coordinator.openNew()
        coordinator.openNew()
        await coordinator.waitForIdle()
        XCTAssertEqual(client.opened.count, 1, "a second tap waits for the first")
        XCTAssertTrue(coordinator.openFailed)
        XCTAssertFalse(coordinator.isOpening)

        coordinator.openNew()
        await coordinator.waitForIdle()
        XCTAssertEqual(client.opened.count, 2)
        XCTAssertEqual(Set(client.opened).count, 1, "the lost answer may have written the set")
        XCTAssertFalse(coordinator.openFailed)
        XCTAssertEqual(coordinator.latest.count, 1)
        XCTAssertEqual(refreshes, 1)

        coordinator.openNew()
        await coordinator.waitForIdle()
        XCTAssertEqual(Set(client.opened).count, 2, "a new ask is a new set")
    }

    func testTheOpenRequestNamesTheSet() async throws {
        OpenRequestStub.handler = { request in
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertEqual(request.url?.path, "/creation-threads/\(PreviewFixtures.projectID.uuidString)/scene-sets")
            var data = request.httpBody ?? Data()
            if data.isEmpty, let stream = request.httpBodyStream {
                stream.open(); defer { stream.close() }
                var buffer = [UInt8](repeating: 0, count: 1024)
                while case let count = stream.read(&buffer, maxLength: buffer.count), count > 0 { data.append(buffer, count: count) }
            }
            XCTAssertEqual(try JSONSerialization.jsonObject(with: data) as? [String: String], ["set_id": "new-set"])
            return (200, Data(#"{"v":1,"set_id":"new-set","phase":"ideas","max_scenes":4,"skipped":"no_speech","scenes":[]}"#.utf8))
        }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [OpenRequestStub.self]
        let api = KriaAPI(baseURL: URL(string: "https://api.example.test")!, tokenStore: NoTokens(), session: URLSession(configuration: configuration))
        let opened = try await api.openSceneSet(threadID: PreviewFixtures.projectID, setID: "new-set")
        XCTAssertEqual(opened.id, "new-set")
        XCTAssertEqual(opened.phase, .ideas)
    }
}

private final class OpenClient: SceneSetClient, @unchecked Sendable {
    private let answer: SceneSet
    var failures = 0
    private(set) var opened: [String] = []
    init(answer: SceneSet) { self.answer = answer }

    func openSceneSet(threadID: UUID, setID: String) async throws -> SceneSet {
        opened.append(setID)
        try? await Task.sleep(for: .milliseconds(5))
        if failures > 0 { failures -= 1; throw APIError.offline }
        return answer
    }
    func pickScenes(threadID: UUID, setID: String, body: ScenePickBody) async throws -> SceneSet { answer }
    func makeScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet { answer }
    func undoScene(threadID: UUID, setID: String, sceneID: String) async throws -> SceneSet { answer }
    func sceneWords(threadID: UUID, cardID: String) async throws -> SceneWords { throw APIError.unsupported }
    func changeScene(threadID: UUID, cardID: String, changeID: String, body: SceneChangeBody?) async throws -> SceneSet { answer }
    func undoSceneChange(threadID: UUID, cardID: String, changeID: String) async throws -> SceneSet { answer }
}

private struct NoTokens: TokenStore {
    func read() throws -> MobileSession? { nil }
    func write(_ session: MobileSession) throws {}
    func delete() throws {}
}

private final class OpenRequestStub: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (Int, Data))?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        do {
            let (status, data) = try Self.handler?(request) ?? (500, Data())
            client?.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}
