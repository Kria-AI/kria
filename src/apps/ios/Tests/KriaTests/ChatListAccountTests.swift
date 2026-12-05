import SwiftData
import XCTest
@testable import Kria

/// KRI-1687: the chat list belongs to the account that is signed in, on screen and in the phone's cache.
///
/// Real sign-in and sign-out (`AuthStore`), the real client and an on-disk SwiftData store like the one the app builds at
/// launch (each launch reads it through a fresh context, so nothing carries over in memory), and a server that answers
/// each account's token with that account's chats. `adoptProjectsOwner()` is called where `RootView` calls it: when `auth.localStorageIdentity`
/// changes.
@MainActor final class ChatListAccountTests: XCTestCase {
    private var directory: URL!
    private var suite: String!
    private var defaults: UserDefaults!
    private var store: ModelContainer!

    override func setUp() {
        super.setUp()
        directory = FileManager.default.temporaryDirectory.appending(path: "chat-list-account-\(UUID().uuidString)", directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        suite = "chat-list-account-\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
        let schema = Schema([CachedProject.self, CachedAsset.self, CachedUploadJob.self, CachedReceipt.self])
        store = try? ModelContainer(for: schema, configurations: ModelConfiguration(schema: schema, url: directory.appending(path: "Kria.store")))
        let (aToken, bToken, aList, bList) = (Self.bearer("creator-a"), Self.bearer("creator-b"), Self.aList, Self.bList)
        NativeEditorURLProtocol.handler = { request in
            guard request.url?.path == "/creation-threads" else { return (503, Data()) }
            let token = request.value(forHTTPHeaderField: "Authorization")
            if token == aToken { return (200, aList) }
            if token == bToken { return (200, bList) }
            return (403, Data())
        }
    }

    override func tearDown() {
        NativeEditorURLProtocol.handler = nil
        store = nil
        defaults.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: directory)
        super.tearDown()
    }

    nonisolated private static func session(_ subject: String) -> MobileSession {
        let payload = Data(#"{"sub":"\#(subject)"}"#.utf8).base64EncodedString()
            .replacingOccurrences(of: "=", with: "").replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
        return MobileSession(accessToken: "fixture.\(payload).fixture", refreshToken: "refresh-\(subject)", expiresIn: 3600)
    }

    nonisolated private static func bearer(_ subject: String) -> String { "Bearer " + session(subject).accessToken }

    nonisolated private static func list(_ chats: [(String, String)]) -> Data {
        let rows: [[String: Any]] = chats.map { title, updatedAt in
            ["id": UUID().uuidString, "title": title, "status": "draft", "revision": 1, "runtime_version": 2, "updated_at": updatedAt]
        }
        return try! JSONSerialization.data(withJSONObject: rows)
    }

    nonisolated private static let aList = list([("A newest", "2026-12-01T12:00:00Z"), ("A older", "2026-11-20T12:00:00Z")])
    nonisolated private static let bList = list([("B only", "2026-12-02T12:00:00Z")])

    /// What `KriaApp.init` builds: sign-in state from the token store, then the model over the phone's store.
    private func launch(tokens: NativeEditorMemoryTokenStore) throws -> (auth: AuthStore, model: AppModel) {
        let api = KriaAPI(baseURL: URL(string: "https://native-editor.test")!, tokenStore: tokens, session: NativeEditorTestSupport.session())
        let auth = AuthStore(tokenStore: tokens, api: api, defaults: defaults)
        let context = ModelContext(try XCTUnwrap(store))
        let model = AppModel(api: api, cache: CacheRepository(context: context), renderOwner: { [weak auth] in auth?.localStorageIdentity })
        return (auth, model)
    }

    /// Titles saved on the phone, read the way the next launch reads them.
    private func savedTitles() throws -> [String] {
        try ModelContext(XCTUnwrap(store)).fetch(FetchDescriptor<CachedProject>(sortBy: [SortDescriptor(\.updatedAt, order: .reverse)])).map(\.title)
    }

    /// The issue's case: sign in as A, sign out, sign in as B. None of A's chats are listed before B's first read,
    /// and none are left on the phone.
    func testSignOutThenAnotherAccountListsNoneOfTheFirstAccountsChats() async throws {
        let (auth, model) = try launch(tokens: NativeEditorMemoryTokenStore())
        try auth.signIn(with: Self.session("creator-a"), displayName: nil)
        model.adoptProjectsOwner()
        await model.loadProjects()
        XCTAssertEqual(model.projects.map(\.title), ["A newest", "A older"])
        XCTAssertEqual(try savedTitles(), ["A newest", "A older"])
        model.selectProject(model.projects[0])

        auth.signOut()
        model.adoptProjectsOwner()
        XCTAssertEqual(model.projects.map(\.title), [], "A's chats leave the screen with the sign-out")
        XCTAssertNil(model.selectedProject)
        XCTAssertEqual(try savedTitles(), [], "and the phone forgets them")

        try auth.signIn(with: Self.session("creator-b"), displayName: nil)
        model.adoptProjectsOwner()
        XCTAssertEqual(model.projects.map(\.title), [], "B's list starts with nothing of A's, before its first read")
        XCTAssertNil(model.selectedProject)

        await model.loadProjects()
        XCTAssertEqual(model.projects.map(\.title), ["B only"])
        XCTAssertEqual(try savedTitles(), ["B only"])
    }

    /// The same account's next launch lists its saved chats before the network answers. A launch where another account
    /// holds the session (A's rows were left behind) lists none of them, and drops them from the phone.
    func testRelaunchListsSavedChatsOnlyForTheAccountThatSavedThem() async throws {
        let tokens = NativeEditorMemoryTokenStore(Self.session("creator-a"))
        let first = try launch(tokens: tokens)
        await first.model.loadProjects()
        XCTAssertEqual(try savedTitles(), ["A newest", "A older"])

        let sameAccount = try launch(tokens: tokens)
        XCTAssertEqual(sameAccount.model.projects.map(\.title), ["A newest", "A older"], "listed from the phone, before any read")
        XCTAssertEqual(sameAccount.model.projectsState, .loaded)

        try tokens.write(Self.session("creator-b"))
        let otherAccount = try launch(tokens: tokens)
        XCTAssertEqual(otherAccount.model.projects.map(\.title), [], "another account's launch lists none of A's chats")
        XCTAssertNil(otherAccount.model.selectedProject)
        XCTAssertEqual(try savedTitles(), [], "and A's rows go once B is known to hold the phone")

        await otherAccount.model.loadProjects()
        XCTAssertEqual(otherAccount.model.projects.map(\.title), ["B only"])
        withExtendedLifetime((first.auth, sameAccount.auth, otherAccount.auth)) {}
    }

    /// Rows saved before chats had an owner could be anyone's: no signed-in account is shown them, and they go.
    func testChatsSavedBeforeTheyHadAnOwnerAreNeverListed() throws {
        try CacheRepository(context: ModelContext(XCTUnwrap(store))).upsert([
            ProjectSummary(id: UUID(), title: "Saved by an earlier build", status: .draft, updatedAt: .now, posterURL: nil),
        ])

        let launched = try launch(tokens: NativeEditorMemoryTokenStore(Self.session("creator-b")))
        XCTAssertEqual(launched.model.projects.map(\.title), [])
        XCTAssertEqual(try savedTitles(), [])
        withExtendedLifetime(launched.auth) {}
    }

    /// A's first page answering after the switch to B is not B's list, on screen or on the phone.
    func testFirstAccountsLateAnswerLandsNowhereAfterTheSwitch() async throws {
        let started = DispatchSemaphore(value: 0), release = DispatchSemaphore(value: 0)
        let (aToken, aList, bList) = (Self.bearer("creator-a"), Self.aList, Self.bList)
        NativeEditorURLProtocol.handler = { request in
            guard request.url?.path == "/creation-threads" else { return (503, Data()) }
            guard request.value(forHTTPHeaderField: "Authorization") == aToken else { return (200, bList) }
            started.signal()
            _ = release.wait(timeout: .now() + 10)
            return (200, aList)
        }
        let (auth, model) = try launch(tokens: NativeEditorMemoryTokenStore(Self.session("creator-a")))
        let loading = Task { await model.loadProjects() }
        // Waited for off the main actor, which `loadProjects` needs to send the request.
        let sent = await withCheckedContinuation { continuation in
            DispatchQueue.global().async { continuation.resume(returning: started.wait(timeout: .now() + 10)) }
        }
        XCTAssertEqual(sent, .success, "A's list request must be in flight before the switch")

        auth.signOut()
        model.adoptProjectsOwner()
        try auth.signIn(with: Self.session("creator-b"), displayName: nil)
        model.adoptProjectsOwner()
        release.signal()
        await loading.value

        XCTAssertEqual(model.projects.map(\.title), [], "A's page arrived for an account that is no longer signed in")
        XCTAssertEqual(try savedTitles(), [])
    }
}
