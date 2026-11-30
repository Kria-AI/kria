import Foundation
import XCTest
@testable import Kria

/// What launch shows before the network answers: the last capabilities and gallery page this account saw. Each test
/// stands for two launches (two clients over one snapshot folder) and checks that the saved answer appears with no
/// request, that the server's next answer replaces it, and that another account never sees it.
@MainActor final class LaunchSnapshotTests: XCTestCase {
    private var root: URL!
    private var snapshots: AccountSnapshots!

    override func setUp() {
        super.setUp()
        root = FileManager.default.temporaryDirectory.appending(path: "launch-snapshots-\(UUID().uuidString)", directoryHint: .isDirectory)
        snapshots = AccountSnapshots(root: root)
    }

    override func tearDown() {
        NativeEditorURLProtocol.handler = nil
        try? FileManager.default.removeItem(at: root)
        super.tearDown()
    }

    private func tokens(subject: String) -> NativeEditorMemoryTokenStore {
        let payload = Data(#"{"sub":"\#(subject)"}"#.utf8).base64EncodedString()
            .replacingOccurrences(of: "=", with: "").replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
        return NativeEditorMemoryTokenStore(MobileSession(accessToken: "fixture.\(payload).fixture", refreshToken: "refresh-\(subject)", expiresIn: 3600))
    }

    private func api(subject: String) -> KriaAPI {
        KriaAPI(baseURL: URL(string: "https://native-editor.test")!, tokenStore: tokens(subject: subject), session: NativeEditorTestSupport.session(), snapshots: snapshots)
    }

    nonisolated private static func capabilities(collections: Bool) -> Data {
        Data(#"{"formats":[],"media_collections":\#(collections)}"#.utf8)
    }

    func testSavedCapabilitiesAnswerTheNextLaunchUntilTheServerSaysOtherwise() async throws {
        let enabled = Self.capabilities(collections: true), disabled = Self.capabilities(collections: false)
        NativeEditorURLProtocol.handler = { _ in (200, enabled) }
        _ = try await api(subject: "creator-a").creationCapabilities()

        NativeEditorURLProtocol.handler = { request in
            XCTFail("the saved answer must not need a request: \(request.url?.path ?? "")")
            return (500, Data())
        }
        let relaunched = api(subject: "creator-a")
        let known = await relaunched.lastKnownCreationCapabilities()
        XCTAssertEqual(known?.mediaCollections, true)
        let recent = await relaunched.recentCreationCapabilities(maxAge: CreationCapabilitiesCache.reuseWindow)
        XCTAssertNil(recent, "an earlier launch's copy must never pass for a read from this launch")

        NativeEditorURLProtocol.handler = { _ in (200, disabled) }
        let fresh = try await relaunched.creationCapabilities()
        XCTAssertEqual(fresh.mediaCollections, false)
        let afterRead = await relaunched.lastKnownCreationCapabilities()
        XCTAssertEqual(afterRead?.mediaCollections, false, "the server's change applies once its answer lands")
        let nextLaunch = await api(subject: "creator-a").lastKnownCreationCapabilities()
        XCTAssertEqual(nextLaunch?.mediaCollections, false, "and is what the launch after that starts from")
    }

    func testSavedCapabilitiesBelongToOneAccount() async throws {
        let enabled = Self.capabilities(collections: true)
        NativeEditorURLProtocol.handler = { _ in (200, enabled) }
        _ = try await api(subject: "creator-a").creationCapabilities()

        let other = await api(subject: "creator-b").lastKnownCreationCapabilities()
        XCTAssertNil(other)
        await snapshots.removeAccount(owner: AccountSnapshots.owner(subject: "creator-a"))
        let afterSignOut = await api(subject: "creator-a").lastKnownCreationCapabilities()
        XCTAssertNil(afterSignOut)
    }

    /// Nonisolated: handlers run on CFNetwork's thread, and a closure written in this @MainActor class would trap there.
    nonisolated private static func libraryPage(_ jobs: [(UUID, String)]) -> Data {
        let rows: [[String: Any]] = jobs.map { id, title in
            ["id": id.uuidString, "mode": "generative", "status": "ready", "title": title, "created_at": "2026-09-10T10:00:00Z",
             "poster_url": "https://media.example/\(id.uuidString).jpg?sig=1", "poster_identity": "selected:\(id.uuidString)"]
        }
        return try! JSONSerialization.data(withJSONObject: ["jobs": rows])
    }

    func testSavedGalleryShowsBeforeTheListAndTheListReplacesIt() async throws {
        let kept = UUID(), removed = UUID()
        let owner = AccountSnapshots.owner(subject: "creator-a")
        let firstPage = Self.libraryPage([(kept, "First title"), (removed, "Deleted later")])
        let changedPage = Self.libraryPage([(kept, "Renamed on the server")])
        NativeEditorURLProtocol.handler = { _ in (200, firstPage) }
        let first = AppModel(api: NativeEditorTestSupport.api(), renderOwner: { owner }, snapshots: snapshots)
        await first.loadLibrary()
        XCTAssertEqual(first.libraryProjects.count, 2)

        NativeEditorURLProtocol.handler = { request in
            XCTFail("the saved page must not need a request: \(request.url?.path ?? "")")
            return (500, Data())
        }
        let relaunched = AppModel(api: NativeEditorTestSupport.api(), renderOwner: { owner }, snapshots: snapshots)
        await relaunched.restoreLibrary()
        XCTAssertEqual(relaunched.libraryProjects.map(\.id), [kept, removed])
        XCTAssertTrue(relaunched.libraryIsRestored)
        XCTAssertEqual(relaunched.libraryState, .loaded)

        NativeEditorURLProtocol.handler = { _ in (200, changedPage) }
        await relaunched.loadLibrary()
        XCTAssertEqual(relaunched.libraryProjects.map(\.id), [kept], "a job the server no longer lists goes")
        XCTAssertEqual(relaunched.libraryProjects.first?.title, "Renamed on the server")
        XCTAssertFalse(relaunched.libraryIsRestored)
    }

    func testSavedGalleryBelongsToOneAccount() async throws {
        var current = AccountSnapshots.owner(subject: "creator-a")
        let page = Self.libraryPage([(UUID(), "A's cut")])
        NativeEditorURLProtocol.handler = { _ in (200, page) }
        let model = AppModel(api: NativeEditorTestSupport.api(), renderOwner: { current }, snapshots: snapshots)
        await model.loadLibrary()

        current = AccountSnapshots.owner(subject: "creator-b")
        model.adoptLibraryOwner()
        XCTAssertTrue(model.libraryProjects.isEmpty, "another account's rows leave the screen with the switch")
        await model.restoreLibrary()
        XCTAssertTrue(model.libraryProjects.isEmpty, "and its saved page is not this account's")

        let relaunched = AppModel(api: NativeEditorTestSupport.api(), renderOwner: { AccountSnapshots.owner(subject: "creator-a") }, snapshots: snapshots)
        await snapshots.removeAccount(owner: AccountSnapshots.owner(subject: "creator-a"))
        await relaunched.restoreLibrary()
        XCTAssertTrue(relaunched.libraryProjects.isEmpty, "sign-out deletes the saved page")
    }
}
