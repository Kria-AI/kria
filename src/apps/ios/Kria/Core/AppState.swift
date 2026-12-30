import Foundation
import KriaMediaEngine
import Combine
import SwiftData
import CryptoKit

enum ProjectCollectionState: Equatable, Sendable {
    case idle
    case loading
    case loaded
    case empty
    case failed(String)
}

enum ProfileFetchState: Equatable, Sendable {
    case idle
    case loading
    case loaded
    case failed
}

@MainActor final class AuthStore: ObservableObject {
    private static let invalidatedSessionKey = "kria.mobile-session.invalidated"
    private static let aiConsentVersion = "current2"
    @Published private(set) var isSignedIn = false
    @Published private(set) var displayName: String?
    // email/linkedProviders/profileState are in-memory only — refetched from
    // GET /auth/mobile/me on sign-in and on each AccountView appearance, never
    // written to the Keychain (avoids persisting PII at rest / migrating
    // already-stored sessions).
    @Published private(set) var email: String?
    @Published private(set) var linkedProviders: [String] = []
    @Published private(set) var profileState: ProfileFetchState = .idle
    @Published private(set) var hasAIConsent = false
    /// Stable account boundary for recoverable, device-only recording drafts.
    /// UI fixtures use their own identity and never read a developer's Keychain.
    var localStorageIdentity: String? {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-chat") { return "teleprompter-ui-fixture" }
        #endif
        guard isSignedIn else { lastKnownLocalIdentity = nil; return nil }
        let session: MobileSession?
        do { session = try tokenStore.read() }
        catch {
            // The Keychain could not be read (for example, the device is locked). That is an unknown
            // owner, not a different one: keep the identity this signed-in session already proved so
            // in-flight device renders are not torn down. Nothing here changes how the token is stored.
            return lastKnownLocalIdentity
        }
        guard let session, let subject = Self.jwtSubject(in: session.accessToken) else { lastKnownLocalIdentity = nil; return nil }
        let identity = AccountSnapshots.owner(subject: subject)
        lastKnownLocalIdentity = identity
        return identity
    }
    /// The owner the last successful token read proved. Cleared on sign-in, sign-out, expiry and any
    /// read that proves the session is gone or has no subject, so it can never outlive an account.
    private var lastKnownLocalIdentity: String?

    func clearLocalAccountMedia() {
        prewarmer.cancelAll()
        guard let identity = localStorageIdentity else { return }
        try? DeviceRenderIntentPersistence.store.removeAccount(owner: identity)
        try? TeleprompterStore.removeAccount(accountID: identity)
        try? RecapStore(owner: identity).removeAccount()
        try? MediaLibraryOriginals(owner: identity).removeAccount()
        Task { await TranscriptCache.shared.removeAccount(owner: identity) }
        Task { await AccountSnapshots.shared.removeAccount(owner: identity) }
        Task.detached { SlidePostImageCache.library.removeAll() }
        Task.detached { await TimelinePosterCache.shared.removeAll() }
    }
    private let tokenStore: TokenStore
    private let api: KriaAPIClient
    /// A recorded take's hash and proxy preparation; it belongs to the account that recorded it (see `signOut`).
    private let prewarmer: SourcePrewarmer
    private let defaults: UserDefaults
    private var sessionExpiredSubscription: AnyCancellable?
    private var projectDeletedSubscription: AnyCancellable?
    private let consentClient: any GeneratedMediaConsentClient
    private let consentPresenter: any GeneratedMediaConsentPresenting
    /// KRI-1837: the server-recorded notice before a generated clip. Built on first use because its owner
    /// check reads this store; nothing in it outlives an account change.
    private(set) lazy var generatedMediaConsent = GeneratedMediaConsentGate(
        client: consentClient, owner: { [weak self] in self?.localStorageIdentity }, presenter: consentPresenter)
    init(tokenStore: TokenStore = KeychainTokenStore(), api: (any KriaAPIClient)? = nil, defaults: UserDefaults = .standard,
         prewarmer: SourcePrewarmer = .shared, consentClient: (any GeneratedMediaConsentClient)? = nil,
         consentPresenter: (any GeneratedMediaConsentPresenting)? = nil) {
        self.prewarmer = prewarmer
        self.tokenStore = tokenStore
        let resolvedAPI = api ?? KriaAPI(tokenStore: tokenStore)
        self.api = resolvedAPI
        self.consentClient = consentClient ?? resolvedAPI
        self.consentPresenter = consentPresenter ?? GeneratedMediaConsentSheetPresenter()
        self.defaults = defaults
        let session = try? tokenStore.read()
        isSignedIn = !defaults.bool(forKey: Self.invalidatedSessionKey) && session != nil
        if isSignedIn, let session { hasAIConsent = defaults.bool(forKey: Self.aiConsentKey(for: session)) }
        sessionExpiredSubscription = NotificationCenter.default.publisher(for: .kriaSessionExpired)
            .receive(on: RunLoop.main)
            .sink { [weak self] notification in
                guard let self else { return }
                if notification.object is MobileSession {
                    do { guard try self.tokenStore.read() == nil else { return } }
                    catch { return }
                }
                self.expireSession()
            }
        projectDeletedSubscription = NotificationCenter.default.publisher(for: .kriaProjectDeleted)
            .receive(on: RunLoop.main)
            .sink { [weak self] notification in
                guard let projectID = notification.object as? UUID,
                      let identity = self?.localStorageIdentity else { return }
                try? DeviceRenderIntentPersistence.store.removeProject(owner: identity, projectID: projectID)
                try? TeleprompterStore.removeProject(accountID: identity, projectID: projectID)
                Task { await TranscriptCache.shared.remove(owner: identity, threadID: projectID) }
            }
        if isSignedIn {
            Task { [weak self] in await self?.refreshProfile() }
        }
    }
    func acceptAIConsent() {
        guard isSignedIn, let session = try? tokenStore.read() else { return }
        defaults.set(true, forKey: Self.aiConsentKey(for: session))
        hasAIConsent = true
    }
    /// The one entry point for every generated clip (KRI-1822 calls it): true only once the server holds the
    /// creator's consent to the generated-media notice. Declining never signs anyone out.
    func requireGeneratedMediaConsent() async -> Bool { await generatedMediaConsent.require() }
    func signIn(with session: MobileSession, displayName: String?) throws {
        generatedMediaConsent.accountChanged()
        try tokenStore.write(session)
        lastKnownLocalIdentity = nil
        defaults.set(false, forKey: Self.invalidatedSessionKey)
        self.displayName = displayName
        isSignedIn = true
        hasAIConsent = defaults.bool(forKey: Self.aiConsentKey(for: session))
        Task { [weak self] in await self?.refreshProfile() }
    }
    func signOut() {
        // A take's transcode and proxy belong to the signed-out account; nothing of it outlives the session.
        prewarmer.cancelAll()
        let refreshToken = try? tokenStore.read()?.refreshToken
        // Saved conversations go with an explicit sign-out (read the identity before the session is deleted).
        if let identity = localStorageIdentity {
            Task { await TranscriptCache.shared.removeAccount(owner: identity) }
            Task { await AccountSnapshots.shared.removeAccount(owner: identity) }
        }
        Task.detached { SlidePostImageCache.library.removeAll() }
        Task.detached { await TimelinePosterCache.shared.removeAll() }
        generatedMediaConsent.accountChanged()
        // Persist the logical logout before touching Keychain. If secure-item
        // deletion fails, a process restart must not resurrect that session.
        defaults.set(true, forKey: Self.invalidatedSessionKey)
        try? tokenStore.delete()
        lastKnownLocalIdentity = nil
        displayName = nil
        email = nil
        linkedProviders = []
        profileState = .idle
        isSignedIn = false
        if let refreshToken {
            Task { [api] in try? await api.revokeMobileSession(refreshToken) }
        }
    }
    private func expireSession() {
        generatedMediaConsent.accountChanged()
        prewarmer.cancelAll()
        defaults.set(true, forKey: Self.invalidatedSessionKey)
        try? tokenStore.delete()
        lastKnownLocalIdentity = nil
        displayName = nil
        email = nil
        linkedProviders = []
        profileState = .idle
        isSignedIn = false
    }
    /// Fail-open by design: a network error must never sign the user out or
    /// clear a value already on screen. AccountView retries by calling this
    /// again (e.g. its "Retry" row, or re-appearing).
    func refreshProfile() async {
        guard isSignedIn else { return }
        profileState = .loading
        do {
            let user = try await api.currentUser()
            email = user.email
            linkedProviders = user.linkedProviders
            if let name = user.name, !name.isEmpty { displayName = name }
            profileState = .loaded
        } catch {
            profileState = .failed
        }
    }

    private static func aiConsentKey(for session: MobileSession) -> String {
        let identity = jwtSubject(in: session.accessToken) ?? "refresh:\(session.refreshToken)"
        let digest = SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
        return "kria.ai-consent.version/\(aiConsentVersion).\(digest)"
    }

    private static func jwtSubject(in token: String) -> String? {
        let parts = token.split(separator: ".")
        guard parts.count >= 2 else { return nil }
        var value = String(parts[1]).replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        value += String(repeating: "=", count: (4 - value.count % 4) % 4)
        guard let data = Data(base64Encoded: value),
              let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return ["sub", "user_id", "email"].compactMap { payload[$0] as? String }.first
    }
}

/// Pure text rules for the Account identity block (KRI-113). Kept out of the
/// view so the two-line collapse and the Apple-relay caption are each one
/// unit-testable function, not per-view string-building.
enum AccountIdentity {
    static let privateRelaySuffix = "@privaterelay.appleid.com"

    static func isPrivateRelay(email: String) -> Bool {
        email.lowercased().hasSuffix(privateRelaySuffix)
    }

    /// Line 1: the name if we have one, else the email.
    static func primaryLine(name: String?, email: String?) -> String? {
        let trimmedName = name?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let trimmedName, !trimmedName.isEmpty { return trimmedName }
        return email
    }

    /// Line 2: combines email + provider when a name is known ("email · Google");
    /// otherwise line 1 already holds the email, so this becomes the provider
    /// line, with an explicit "hidden email" note for an Apple private-relay
    /// address so it doesn't read as a bug.
    static func detailLine(name: String?, email: String?, providers: [String]) -> String? {
        let trimmedName = name?.trimmingCharacters(in: .whitespacesAndNewlines)
        let provider = providers.first?.capitalized
        let signedInWith = provider.map { String(localized: "Signed in with \($0)") }
        if let trimmedName, !trimmedName.isEmpty {
            guard let email, !email.isEmpty else { return signedInWith }
            guard let provider else { return email }
            return "\(email) · \(provider)"
        }
        guard let signedInWith else { return nil }
        if let email, isPrivateRelay(email: email) { return String(localized: "\(signedInWith) · hidden email") }
        return signedInWith
    }

    /// Avatar initial: first character of the name, else the email, else "?".
    static func initial(name: String?, email: String?) -> String {
        let trimmedName = name?.trimmingCharacters(in: .whitespacesAndNewlines)
        let source = (trimmedName?.isEmpty == false ? trimmedName : nil) ?? email
        guard let first = source?.first else { return "?" }
        return String(first).uppercased()
    }
}

/// A full-screen place in the workspace, chosen from the projects drawer.
enum WorkspaceDestination: Equatable, Sendable {
    case chat(UUID)
    case cameraRoll
}

@MainActor final class AppModel: ObservableObject {
    @Published var projects: [ProjectSummary] = []
    @Published var libraryProjects: [ProjectSummary] = []
    @Published var recapTarget: (thread: UUID, target: LocalRecapTarget)?

    // Issued after the saved-recaps cover dismisses. The selected chat owns
    // presentation, including when the user reopens the same project.
    @Published var recapEditorRequest: UUID?
    private var recapIndex = [UUID: RecapChatContext]()

    func recapSummary(_ project: ProjectSummary) -> ProjectSummary {
        guard let context = recapIndex[project.id] else { return project }
        var result = project
        if !result.hasNamedWorkspaceTitle {
            result.title = String(localized: "Year recap") + " · " + String(context.year)
        }
        if context.draft != nil { result.status = .ready }
        return result
    }

    func bindRecap(_ target: LocalRecapTarget?, thread: UUID) throws {
        guard let owner = localOwner(), owner == projectsOwner, selectedProject?.id == thread else {
            throw RecapRequest.Problem.chat
        }
        try RecapStore(owner:owner).bindChat(thread,to:target)
        recapIndex[thread] = target?.context
        recapTarget = target.map { (thread,$0) }
    }

    /// Reuse the conversation linked to this account and this exact draft.
    /// A missing page in the project list doesn't mean the thread was deleted.
    func connectRecap(_ target: LocalRecapTarget) async throws {
        guard let owner = localOwner(), owner == projectsOwner, !isCreatingProject else {
            throw RecapRequest.Problem.chat
        }
        let store = try RecapStore(owner: owner)
        let previous = selectedProject?.id
        if let draft = target.context.draft {
            let links = recapIndex.filter { $0.value.draft == draft }
            let ids = links.keys.sorted {
                if $0 == $1 { return false }
                if $0 == previous { return true }
                if $1 == previous { return false }
                return (links[$0]?.revision ?? 0) > (links[$1]?.revision ?? 0)
            }
            for id in ids where !deletedProjectIDs.contains(id) {
                let existing: ProjectSummary
                if let cached = projects.first(where: { $0.id == id }) {
                    existing = cached
                } else {
                    do { existing = try await api.project(threadID: id).summary }
                    catch APIError.requestFailed(status: 404, detail: _) { continue }
                }
                guard existing.id == id, existing.runtimeVersion == 2 else { continue }
                try Task.checkCancellation()
                guard owner == localOwner(), owner == projectsOwner, selectedProject?.id == previous,
                      try store.chatTarget(id)?.context.draft == draft,
                      try RecapChatContext(draft: store.read(draft)) == target.context,
                      selectProject(existing) else { throw RecapRequest.Problem.stale }
                try bindRecap(target, thread: id)
                return
            }
        }
        // An unlinked local draft gets its own conversation. Never attach it
        // to a different chat that happened to become active during creation.
        guard let token = beginCreation() else { throw RecapRequest.Problem.chat }
        let created = await finishCreation(token)
        guard let created, selectedProject?.id == created, selectedProject?.runtimeVersion == 2,
              owner == localOwner(), owner == projectsOwner else {
            if pendingNewChat?.id == token { cancelPendingNewChat() }
            throw RecapRequest.Problem.chat
        }
        try Task.checkCancellation()
        try bindRecap(target, thread: created)
    }

    private func hasLocalRecap(_ thread: UUID) -> Bool {
        guard let owner = projectsOwner, owner == localOwner() else { return false }
        do { return try RecapStore(owner: owner).chatTarget(thread) != nil }
        catch { return true }
    }

    func restoreRecapTarget(_ thread: UUID) {
        guard let owner = localOwner(), owner == projectsOwner, selectedProject?.id == thread else { return }
        let target = try? RecapStore(owner:owner).chatTarget(thread)
        recapIndex[thread] = target?.context
        recapTarget = target.map { (thread,$0) }
    }
    @Published var selectedProject: ProjectSummary?
    /// What the workspace shows beside the drawer. Nil until the creator picks something other than the
    /// default: the selected project's chat.
    @Published private(set) var destination: WorkspaceDestination?
    @Published private(set) var isCreatingProject = false
    @Published var isLoading = false
    @Published var errorMessage: String?
    @Published private(set) var projectsState: ProjectCollectionState = .idle
    @Published private(set) var libraryState: ProjectCollectionState = .idle
    /// Where the next page of older videos starts; nil when the whole library is loaded.
    @Published private(set) var libraryNextCursor: String?
    /// The gallery is showing the first page saved by an earlier launch, not yet this launch's own list. Its signed
    /// URLs may have expired, so posters come only from the image cache until the list lands.
    @Published private(set) var libraryIsRestored = false
    /// The account the gallery rows belong to (local storage identity).
    private var libraryOwner: String?
    private let snapshots: AccountSnapshots
    private var lastLibraryLoad: Date?
    private var isLoadingMoreLibrary = false
    static let libraryPageSize = 24
    @Published private(set) var libraryPosterRecoveryVersion = 0
    @Published private(set) var recoveringPosterIDs: Set<UUID> = []
    @Published private(set) var posterLoadRevisions: [UUID: Int] = [:]
    private var librarySnapshot = 0
    private var galleryIsVisible = false
    private var posterRecoveryRun = UUID()
    private var posterAttempts: [LibraryPosterKey: Int] = [:]
    private var failedPosters: Set<LibraryPosterKey> = []
    let api: KriaAPIClient
    let editorOperations: EditorOperations
    let uploads: BackgroundUploadCoordinator
    let deviceRenders: DeviceRenderSessions
    /// The phone's chat list, limited to `projectsOwner`'s rows.
    private var cache: CacheRepository?
    /// The account `projects` and `cache` belong to (local storage identity). See `adoptProjectsOwner`.
    private var projectsOwner: String?
    private var deletedProjectIDs: Set<UUID> = []
    private var reapingChatIDs: Set<UUID> = []
    /// KRI-640: the full chat a create call returned, held until its screen opens so the
    /// new chat shows at once instead of reading itself back from the server first.
    private var createdThreads: [UUID: CreationThread] = [:]
    /// Chats this launch made. The launch sweep is for chats a killed app left behind, never for one the
    /// creator just opened, which New chat now allows while the first project list is still loading.
    private var chatsCreatedThisLaunch: Set<UUID> = []
    let chatDrafts: ChatDraftStore
    /// KRI-1676: decides when a composer message is posted, including one held while its footage uploads.
    let sendDispatcher: ChatSendDispatcher
    let chatKeepers = ChatKeeperStore()
    /// Where the next page of older chats starts; nil when the list is complete.
    @Published private(set) var projectsNextCursor: String?
    private var isLoadingMoreProjects = false
    private var collectionGeneration = 0
    /// The signed-in account's local storage owner (the same identity device renders use), for on-device recordings.
    @ObservationIgnored private let localOwner: @MainActor () -> String?
    var localAccountID: String? { localOwner() }
    init(
        api: KriaAPIClient = KriaAPI(),
        editorOperations: EditorOperations = LocalEditorOperations(),
        cache: CacheRepository? = nil,
        chatDrafts: ChatDraftStore = ChatDraftStore(),
        renderOwner: @escaping @MainActor () -> String? = { nil },
        uploadSessionConfiguration: URLSessionConfiguration? = nil,
        snapshots: AccountSnapshots = .shared
    ) {
        Perf.begin("appmodel.init")
        defer { Perf.end("appmodel.init") }
        self.chatDrafts = chatDrafts
        self.localOwner = renderOwner
        self.api = api
        self.editorOperations = editorOperations
        let sessionUploads = uploadSessionConfiguration.map { BackgroundUploadCoordinator(api: api, defaultsKey: "kria.rerecord-ui-fixture.uploads", sessionConfiguration: $0) }
        let uploads = sessionUploads ?? BackgroundUploadCoordinator(api: api)
        self.uploads = uploads
        self.sendDispatcher = ChatSendDispatcher(drafts: chatDrafts, uploads: uploads, api: api)
        self.deviceRenders = DeviceRenderSessions(api: api, ownerIdentity: renderOwner)
        self.snapshots = snapshots
        Perf.begin("cache.load")
        // Only the signed-in account's saved chats are listed before the network answers (KRI-1687). With the owner
        // known, rows of any other (a sign-out an earlier build left, or rows saved before chats had an owner) go.
        let owner = renderOwner()
        projectsOwner = owner
        recapIndex = owner.flatMap { try? RecapStore(owner: $0).chatIndex() } ?? [:]
        self.cache = cache?.owned(by: owner)
        if owner != nil { try? self.cache?.removeOtherAccounts() }
        if let cache = self.cache, let cached = try? cache.projects(), !cached.isEmpty {
            projects = cached.map(\.summary).filter { !deletedProjectIDs.contains($0.id) }
            projectsState = .loaded
            // Selected before the first frame, so the workspace never renders "loaded, nothing selected".
            selectWorkspaceProject(preferredProjectID: Self.rememberedProjectID)
        }
        Perf.end("cache.load")
        uploads.knownRevision = { [weak self] id in self?.projects.first { $0.id == id }?.serverRevision }
        sendDispatcher.recordSendState(reason: "launch")
    }
    /// Where the workspace remembers the chat that was open last (`ChatWorkspaceView`'s `@AppStorage`).
    static let lastProjectDefaultsKey = "kria.workspace.last-project-id"
    private static var rememberedProjectID: UUID? {
        UserDefaults.standard.string(forKey: lastProjectDefaultsKey).flatMap(UUID.init(uuidString:))
    }
    func loadProjects() async {
        adoptProjectsOwner()
        if let cache, let cached = try? cache.projects(), !cached.isEmpty {
            projects = cached.map(\.summary).filter { !deletedProjectIDs.contains($0.id) }
        }
        let generation = collectionGeneration
        isLoading = true
        if projects.isEmpty { projectsState = .loading }
        defer { isLoading = false }
        do {
            let page = try await api.projectsPage(cursor: nil)
            guard generation == collectionGeneration else { return }
            // Merge, never replace: the first page is only the newest chats, and the cached older ones must stay
            // reachable (and drop out only when the server stops listing them).
            let before = projects
            let fetched = page.projects.filter { !deletedProjectIDs.contains($0.id) }.map { incoming in
                if let current = projects.first(where: { $0.id == incoming.id }), current.serverRevision > incoming.serverRevision { return current }
                return incoming
            }
            projects = ProjectListMerge.apply(existing: projects, page: fetched, isFirstPage: true, hasMore: page.nextCursor != nil)
            projectsNextCursor = page.nextCursor
            try? cache?.removeProjects(before.map(\.id).filter { id in !projects.contains { $0.id == id } })
            projectsState = projects.isEmpty ? .empty : .loaded
            errorMessage = nil
            if let selectedProject,
               let refreshed = projects.first(where: { $0.id == selectedProject.id }) {
                self.selectedProject = refreshed
            }
            try? cache?.upsert(projects)
        }
        catch {
            guard generation == collectionGeneration else { return }
            #if DEBUG
            if projects.isEmpty {
                projects = PreviewFixtures.projects.filter { !deletedProjectIDs.contains($0.id) }
                projectsState = .loaded
            }
            #else
            // Keep Kria's own copy rather than raw system text, and mention the
            // connection only when the request never got a response.
            let message = RequestFailureCause(error) == .connection
                ? APIError.offline.localizedDescription
                : ((error as? APIError) ?? .invalidResponse).localizedDescription
            errorMessage = message
            projectsState = projects.isEmpty ? .failed(message) : .loaded
            #endif
        }
    }
    /// The newest videos only: the first page shows as soon as it arrives instead of after every page of a large
    /// library, and older ones follow as the grid scrolls (`loadMoreLibrary`).
    func loadLibrary() async {
        await restoreLibrary()
        let generation = collectionGeneration
        librarySnapshot += 1
        let snapshot = librarySnapshot
        if libraryProjects.isEmpty { libraryState = .loading }
        do {
            let page = try await api.libraryPage(cursor: nil, limit: Self.libraryPageSize)
            guard generation == collectionGeneration, snapshot == librarySnapshot, !Task.isCancelled else { return }
            // A restored page is replaced, not merged: it is an earlier launch's first page, and nothing in it is
            // newer than what the server just said.
            libraryProjects = libraryIsRestored
                ? page.projects
                : ProjectListMerge.apply(existing: libraryProjects, page: page.projects, isFirstPage: true, hasMore: page.nextCursor != nil)
            libraryIsRestored = false
            libraryNextCursor = page.nextCursor
            lastLibraryLoad = .now
            libraryState = libraryProjects.isEmpty ? .empty : .loaded
            errorMessage = nil
            libraryPosterRecoveryVersion += 1
            if let owner = libraryOwner { await snapshots.save(page.projects, owner: owner, name: .gallery) }
        }
        catch {
            guard generation == collectionGeneration, snapshot == librarySnapshot, !Task.isCancelled else { return }
            errorMessage = error.localizedDescription
            libraryState = libraryProjects.isEmpty ? .failed(error.localizedDescription) : .loaded
            libraryPosterRecoveryVersion += 1
        }
    }
    /// Refreshes the library only when the last load is older than `maxAge` (opening the drawer used to reload
    /// every page each time just to update the "N videos" label).
    func loadLibraryIfStale(maxAge: TimeInterval = 60) async {
        adoptLibraryOwner()
        if let last = lastLibraryLoad, Date.now.timeIntervalSince(last) < maxAge, !libraryProjects.isEmpty { return }
        await loadLibrary()
    }
    /// The next page of older videos, when the grid has scrolled to the end of what it has.
    func loadMoreLibrary() async {
        guard let cursor = libraryNextCursor, !isLoadingMoreLibrary else { return }
        isLoadingMoreLibrary = true
        defer { isLoadingMoreLibrary = false }
        let generation = collectionGeneration
        guard let page = try? await api.libraryPage(cursor: cursor, limit: Self.libraryPageSize), generation == collectionGeneration else { return }
        libraryProjects = ProjectListMerge.apply(existing: libraryProjects, page: page.projects, isFirstPage: false, hasMore: page.nextCursor != nil)
        libraryNextCursor = page.nextCursor
        libraryPosterRecoveryVersion += 1
    }
    /// Shows the first page an earlier launch saved for this account while the gallery has nothing else; the next
    /// `loadLibrary` answer replaces it.
    func restoreLibrary() async {
        adoptLibraryOwner()
        guard libraryProjects.isEmpty, let owner = libraryOwner else { return }
        let generation = collectionGeneration
        let snapshot = librarySnapshot
        guard let saved = await snapshots.load([ProjectSummary].self, owner: owner, name: .gallery), !saved.isEmpty,
              libraryProjects.isEmpty, owner == libraryOwner, generation == collectionGeneration, snapshot == librarySnapshot
        else { return }
        libraryProjects = saved
        libraryIsRestored = true
        libraryState = .loaded
    }
    /// Empties the chat list when the signed-in account is not the one it belongs to (KRI-1687): sign-out, account
    /// deletion, or another account signing in. The previous account's saved chats are deleted from the phone, anything
    /// still loading for it lands nowhere, and the new account's own saved chats (if any) are listed.
    func adoptProjectsOwner() {
        let owner = localOwner()
        guard owner != projectsOwner else { return }
        projectsOwner = owner
        recapIndex = owner.flatMap { try? RecapStore(owner: $0).chatIndex() } ?? [:]
        cache = cache?.owned(by: owner)
        collectionGeneration += 1
        projects = []
        projectsNextCursor = nil
        projectsState = .idle
        selectedProject = nil
        recapTarget = nil
        recapEditorRequest = nil
        destination = nil
        createdThreads = [:]
        chatsCreatedThisLaunch = []
        pendingNewChat = nil
        abandonedNewChatDrafts = [:]
        unsentNewChatDraft = nil
        try? cache?.removeOtherAccounts()
        if let cached = try? cache?.projects(), !cached.isEmpty {
            projects = cached.map(\.summary).filter { !deletedProjectIDs.contains($0.id) }
            projectsState = .loaded
        }
    }
    /// Drops the gallery rows (and any list still loading) when the signed-in account is not the one they belong to.
    func adoptLibraryOwner() {
        let owner = localOwner()
        guard owner != libraryOwner else { return }
        libraryOwner = owner
        librarySnapshot += 1
        libraryProjects = []
        libraryNextCursor = nil
        libraryIsRestored = false
        lastLibraryLoad = nil
        libraryState = .idle
    }
    func beginLibraryPosterRecovery() {
        galleryIsVisible = true
        posterAttempts.removeAll()
        failedPosters.removeAll()
        libraryPosterRecoveryVersion += 1
    }
    func endLibraryPosterRecovery() {
        galleryIsVisible = false
        posterRecoveryRun = UUID()
        recoveringPosterIDs = []
    }
    func libraryPosterLoaded(_ project: ProjectSummary, revision: Int, succeeded: Bool) {
        guard galleryIsVisible,
              posterLoadRevisions[project.id, default: 0] == revision,
              let current = libraryProjects.first(where: { $0.id == project.id }),
              LibraryPosterKey(current) == LibraryPosterKey(project),
              current.posterURL == project.posterURL else { return }
        let key = LibraryPosterKey(current)
        if succeeded {
            failedPosters.remove(key)
            recoveringPosterIDs.remove(current.id)
        } else if failedPosters.insert(key).inserted {
            libraryPosterRecoveryVersion += 1
        }
    }
    /// SwiftUI owns cancellation through Gallery's .task(id:). Budgets belong
    /// to the source identity, so freshly signed URLs cannot reset retries.
    func recoverLibraryPosters(
        sleep: @Sendable (TimeInterval) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }
    ) async {
        // A restored page's posters wait for this launch's list, which carries fresh URLs.
        guard galleryIsVisible, !libraryIsRestored else { return }
        let run = UUID()
        posterRecoveryRun = run
        let snapshot = librarySnapshot
        let generation = collectionGeneration
        defer {
            if posterRecoveryRun == run { recoveringPosterIDs = [] }
        }
        func current() -> Bool {
            galleryIsVisible && posterRecoveryRun == run && snapshot == librarySnapshot
                && generation == collectionGeneration && !Task.isCancelled
        }
        func eligible(_ project: ProjectSummary) -> Bool {
            project.status == .ready && project.posterStatus != "unavailable"
                && (project.posterURL == nil || failedPosters.contains(LibraryPosterKey(project)))
                && posterAttempts[LibraryPosterKey(project), default: 0] < 8
        }
        while current() {
            let candidates = libraryProjects.filter(eligible)
            guard !candidates.isEmpty else { return }
            // Spin only while the first repair round is in flight. Later
            // rounds keep retrying quietly behind the unavailable fallback,
            // so a poster that never arrives can't hold a spinner for minutes
            // (KRI-231); a late success still swaps in via the load revision.
            recoveringPosterIDs = Set(candidates.filter { posterAttempts[LibraryPosterKey($0), default: 0] == 0 }.map(\.id))
            // Coalesce image failures, then allow asynchronous server repairs
            // to finish. Every eligible row gets its turn before another round.
            let attempt = candidates.map { posterAttempts[LibraryPosterKey($0), default: 0] }.max() ?? 0
            do { try await sleep([0.25, 2, 5, 10, 20, 30, 45, 60][min(attempt, 7)]) }
            catch { return }
            guard current() else { return }
            for offset in stride(from: 0, to: candidates.count, by: 20) {
                guard current() else { return }
                let batch = Array(candidates[offset..<min(offset + 20, candidates.count)])
                    .filter { requested in
                        libraryProjects.contains { $0.id == requested.id && LibraryPosterKey($0) == LibraryPosterKey(requested) && eligible($0) }
                    }
                if batch.isEmpty { continue }
                let broken = batch.filter { failedPosters.contains(LibraryPosterKey($0)) }.map(\.id)
                for project in batch { posterAttempts[LibraryPosterKey(project), default: 0] += 1 }
                do {
                    let posters = try await api.refreshLibraryPosters(jobIDs: batch.map(\.id), brokenJobIDs: broken)
                    guard current() else { return }
                    for poster in posters {
                        guard let requested = batch.first(where: { $0.id == poster.id }),
                              let index = libraryProjects.firstIndex(where: { $0.id == poster.id }),
                              LibraryPosterKey(libraryProjects[index]) == LibraryPosterKey(requested),
                              libraryProjects[index].posterURL == requested.posterURL else { continue }
                        // A selection/render changed on the server while this
                        // grid was open. Fetch its whole paired media projection.
                        if poster.posterIdentity != requested.posterIdentity {
                            await loadLibrary()
                            return
                        }
                        libraryProjects[index].posterURL = poster.posterURL
                        libraryProjects[index].posterIdentity = poster.posterIdentity
                        libraryProjects[index].posterStatus = poster.posterStatus
                        if poster.posterURL != nil || poster.posterStatus == "unavailable" {
                            failedPosters.remove(LibraryPosterKey(requested))
                            recoveringPosterIDs.remove(poster.id)
                            posterLoadRevisions[poster.id, default: 0] += 1
                        }
                    }
                } catch {
                    guard current() else { return }
                    if let error = error as? APIError, error == .unsupported || error == .sessionExpired { return }
                    // Keep the last projection; failed requests consume the
                    // same bounded budget as unsuccessful repair responses.
                }
            }
        }
    }
    /// The conversation New chat shows the moment it is tapped, before the server has made it. Nothing can
    /// be sent or uploaded to it: that needs the thread's real id, which only the create reply carries.
    struct PendingNewChat: Equatable {
        let id = UUID()
        var failure: String?
        /// What the creator typed while the chat was being made. It is theirs for the NEW chat only: it moves
        /// into that chat's own draft once the server's thread exists, and never into any other conversation.
        var draft = ""
    }
    @Published private(set) var pendingNewChat: PendingNewChat?
    /// Text typed into a pending chat the creator then walked away from while its create was still running.
    private var abandonedNewChatDrafts: [UUID: String] = [:]
    /// Text from a pending chat whose create failed after (or while) the creator left it. Nothing is selected for
    /// them; the next New chat starts with this text.
    @Published private(set) var unsentNewChatDraft: String?

    func setPendingNewChatDraft(_ text: String) { pendingNewChat?.draft = text }

    /// Leaves the pending conversation without ending its create. A create still running keeps the typed text
    /// for the chat it makes; a failed one has nothing to keep it for.
    private func leavePendingNewChat() {
        guard let pending = pendingNewChat else { return }
        if !pending.draft.isEmpty {
            if isCreatingProject { abandonedNewChatDrafts[pending.id] = pending.draft }
            else if pending.failure != nil { unsentNewChatDraft = pending.draft }
        }
        pendingNewChat = nil
    }

    /// Synchronous half of New chat: the pending conversation is on screen before this returns.
    /// Nil while a create is already running, so repeated taps are one chat.
    private func beginCreation() -> UUID? {
        guard !isCreatingProject else { return nil }
        isCreatingProject = true
        errorMessage = nil
        // A retry after a failure is the same conversation: what was typed stays.
        var pending = PendingNewChat()
        if let failed = pendingNewChat, failed.failure != nil { pending.draft = failed.draft }
        else if let unsent = unsentNewChatDraft { pending.draft = unsent }
        unsentNewChatDraft = nil
        pendingNewChat = pending
        return pending.id
    }
    /// New chat from a tap: shows the pending conversation at once and creates it in the background.
    func startNewChat() {
        guard let token = beginCreation() else { return }
        Task { await finishCreation(token) }
    }
    func createProject() async {
        guard let token = beginCreation() else { return }
        await finishCreation(token)
    }
    /// Leaves the pending conversation (or its failure) for the chat that was open before.
    func cancelPendingNewChat() { pendingNewChat = nil }

    @discardableResult private func finishCreation(_ token: UUID) async -> UUID? {
        defer { isCreatingProject = false }
        let owner = projectsOwner
        do {
            let thread = try await api.createThread(message: nil)
            // Made for an account that has since signed out: never listed (or saved) as the new account's.
            guard owner == projectsOwner else { return nil }
            let project = thread.summary
            collectionGeneration += 1
            projects.insert(project, at: 0)
            projectsState = .loaded
            try? cache?.upsert([project])
            // The text typed while waiting belongs to this new chat, kept as its own unsent draft.
            let typed = pendingNewChat?.id == token ? (pendingNewChat?.draft ?? "") : (abandonedNewChatDrafts.removeValue(forKey: token) ?? "")
            if !typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { chatDrafts.setDraft(typed, for: project.id) }
            // The creator may have opened another chat while this was being made. That is their latest
            // choice: the new chat is then cleaned up (unless it holds their text) instead of pulling them back.
            guard pendingNewChat?.id == token else {
                Task { await discardIfAbandoned(project.id) }
                return nil
            }
            createdThreads[project.id] = thread
            chatsCreatedThisLaunch.insert(project.id)
            pendingNewChat = nil
            selectedProject = project
            destination = .chat(project.id)
            return project.id
        } catch {
            let left = abandonedNewChatDrafts.removeValue(forKey: token)
            guard pendingNewChat?.id == token else {
                if let left, !left.isEmpty { unsentNewChatDraft = left }
                return nil
            }
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("-ui-testing-chat") {
                let project = ProjectSummary(id: TalkBench.fixedProjectID ?? UUID(), title: "Untitled project", status: .draft, updatedAt: .now, posterURL: nil)
                projects.insert(project, at: 0); pendingNewChat = nil; selectedProject = project; destination = .chat(project.id); projectsState = .loaded
                return nil
            }
            #endif
            errorMessage = error.localizedDescription
            pendingNewChat?.failure = error.localizedDescription
            return nil
        }
    }
    func takeCreatedThread(_ id: UUID) -> CreationThread? { createdThreads.removeValue(forKey: id) }
    func openWorkspace(preferredProjectID: UUID? = nil) async {
        adoptProjectsOwner()
        selectWorkspaceProject(preferredProjectID: preferredProjectID)
        Perf.mark("workspace.selected")
        uploads.recoverInterruptedPreparations()
        Perf.mark("uploads.recovered")
        // KRI-640: New chat (even from the empty workspace) then needs no capabilities read on tap.
        let api = api
        async let capabilitiesPrefetch: Void = api.prefetchCreationCapabilities()
        async let uploadRecovery: Void = uploads.restorePendingTasks()
        async let libraryRestore: Void = restoreLibrary()
        let selectedBeforeLoad = selectedProject?.id
        await loadProjects()
        // New chat works while this list loads. A chat the creator opened meanwhile (New chat, a drawer
        // pick) is their latest choice; restoring the remembered one would pull them off it.
        let creatorMovedOn = selectedProject?.id != selectedBeforeLoad
        selectWorkspaceProject(preferredProjectID: creatorMovedOn ? nil : preferredProjectID)
        await uploadRecovery
        await libraryRestore
        await capabilitiesPrefetch
    }
    private func selectWorkspaceProject(preferredProjectID: UUID?) {
        if let preferredProjectID,
           let preferred = projects.first(where: { $0.id == preferredProjectID }) {
            selectedProject = preferred
        } else if let selectedProject,
                  let refreshed = projects.first(where: { $0.id == selectedProject.id }) {
            self.selectedProject = refreshed
        } else if let newest = projects.first {
            selectedProject = newest
        }
    }
    /// Asks the chat workspace to show a conversation (the gallery editor has none
    /// underneath it). `threadID` nil: the conversation is unknown, so the workspace opens
    /// the projects drawer instead of a dead end.
    struct ChatRouteRequest: Equatable { let id = UUID(); let threadID: UUID? }
    @Published private(set) var chatRouteRequest: ChatRouteRequest?
    /// The phone render of the video "Review in chat" came from. The conversation polls and
    /// shows its card when it is not the thread's current job (a gallery video of an older
    /// version), so that video's way forward stays on screen.
    @Published private(set) var chatDeviceRenderFocus: DeviceRenderKey?

    /// Opens the creation thread an edit came from, from anywhere (the gallery editor's
    /// "Review in chat"): selects that project, then asks the workspace to close the
    /// gallery and show it. `deviceRender`: the edit's own phone render, kept in view there.
    func openCreationThread(_ threadID: UUID?, deviceRender: DeviceRenderKey? = nil) async {
        let owner = projectsOwner
        if let threadID {
            if let known = projects.first(where: { $0.id == threadID }) {
                selectProject(known)
            } else if let thread = try? await api.project(threadID: threadID) {
                // Asked for by an account that has since signed out (KRI-1687): not the new account's to list or open.
                guard owner == projectsOwner else { return }
                let project = thread.summary
                if !projects.contains(where: { $0.id == project.id }) { projects.insert(project, at: 0) }
                selectProject(project)
            }
        }
        let opened = threadID.map { id in selectedProject?.id == id } ?? false
        chatDeviceRenderFocus = opened ? deviceRender : nil
        chatRouteRequest = ChatRouteRequest(threadID: opened ? threadID : nil)
    }

    /// The creator sent a message in that conversation: a change makes a new job there, and
    /// the older video's card would only repeat what it asked for.
    func clearChatDeviceRenderFocus() { chatDeviceRenderFocus = nil }

    /// False when the chat was deleted on this phone, which never reopens it.
    @discardableResult func selectProject(_ project: ProjectSummary) -> Bool {
        guard !deletedProjectIDs.contains(project.id) else { return false }
        leavePendingNewChat()
        selectedProject = projects.first(where: { $0.id == project.id }) ?? project
        destination = .chat(project.id)
        errorMessage = nil
        return true
    }

    @discardableResult func openNativeActivity(id: UUID, expectedOwner: String?) async throws -> Bool {
        guard let expectedOwner, expectedOwner == api.mediaLibraryOwner, !Task.isCancelled else { return false }
        let activity = try await api.nativeActivity(id: id, owner: expectedOwner)
        guard expectedOwner == api.mediaLibraryOwner, !Task.isCancelled else { return false }
        let project = try await api.nativeActivityProject(threadID: activity.threadID, owner: expectedOwner)
        guard expectedOwner == api.mediaLibraryOwner, !Task.isCancelled else { return false }
        _ = try await api.readNativeActivity(id: id, owner: expectedOwner)
        guard expectedOwner == api.mediaLibraryOwner, !Task.isCancelled else { return false }
        return selectProject(project.summary)
    }

    /// Shows the camera roll in the workspace. The selected project stays selected underneath, so closing the
    /// camera roll by choosing a chat needs no extra state.
    func openCameraRoll() { leavePendingNewChat(); destination = .cameraRoll }
    var showsCameraRoll: Bool { destination == .cameraRoll }
    func renameProject(_ project: ProjectSummary, title: String, clientEventID: String) async throws {
        do {
            let updated = try await api.renameProject(project, title: title, clientEventID: clientEventID).summary
            updateProject(updated)
        } catch {
            if error as? APIError == .conflict, let latest = try? await api.project(threadID: project.id) {
                updateProject(latest.summary)
            }
            throw error
        }
    }
    func deleteProject(_ project: ProjectSummary) async throws {
        guard project.status != .rendering, !uploads.records.contains(where: { $0.projectID == project.id }) else { throw APIError.conflict }
        do { try await api.deleteProject(project) }
        catch {
            if error as? APIError == .conflict, let latest = try? await api.project(threadID: project.id) {
                updateProject(latest.summary)
            }
            throw error
        }
        if recapIndex.removeValue(forKey: project.id) != nil, let owner = projectsOwner {
            try? RecapStore(owner: owner).bindChat(project.id, to: nil)
            if recapTarget?.thread == project.id { recapTarget = nil }
        }
        deletedProjectIDs.insert(project.id)
        NotificationCenter.default.post(name: .kriaProjectDeleted, object: project.id)
        collectionGeneration += 1
        var cacheWarning: String?
        // The server deletion is already committed; never present it as a failed
        // delete just because the recoverable device cache cannot save.
        do { try cache?.removeProject(project.id) }
        catch { cacheWarning = String(localized: "Project deleted. Device storage couldn’t finish updating.") }
        projects.removeAll { $0.id == project.id }
        libraryProjects.removeAll { $0.id == project.id || $0.id == project.activeJobID }
        if selectedProject?.id == project.id { selectedProject = projects.first }
        projectsState = projects.isEmpty ? .empty : .loaded
        await loadLibrary()
        libraryProjects.removeAll { $0.id == project.id || $0.id == project.activeJobID }
        if let cacheWarning { errorMessage = cacheWarning }
    }
    /// Silently deletes a chat the user walked away from without sending anything, staging media,
    /// or leaving unsent text. Any doubt (fetch failure, conflict, still uploading) keeps the chat.
    func discardIfAbandoned(_ id: UUID) async {
        // A local recap can be created without a single remote user turn.
        guard chatDrafts.submission(for: id) == nil, !hasLocalRecap(id) else { return }
        guard !deletedProjectIDs.contains(id), !reapingChatIDs.contains(id), !chatKeepers.contains(id),
              let project = projects.first(where: { $0.id == id }), project.status == .draft else { return }
        reapingChatIDs.insert(id)
        defer { reapingChatIDs.remove(id) }
        guard let thread = try? await api.project(threadID: id) else { return }
        if thread.events.contains(where: { $0.role == "user" }) { chatKeepers.insert(id) }
        guard AbandonedChat.isEmpty(
                thread: thread,
                draft: chatDrafts.draft(for: id),
                hasPendingUploads: uploads.records.contains { $0.projectID == id }
              ) else { return }
        // The user may have come back and typed while the thread was loading.
        guard chatDrafts.submission(for: id) == nil,
              chatDrafts.draft(for: id).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        guard !hasLocalRecap(id) else { return }
        try? await deleteProject(thread.summary)
        chatDrafts.setDraft("", for: id)
    }
    /// Cleans up empty chats left by a killed app, keeping whichever chat is open when
    /// `keeping` is given (the app is foregrounded on it).
    func sweepAbandonedChats(keeping: UUID? = nil) async {
        for project in projects where project.status == .draft && project.id != keeping && !project.awaitsConfirmation
            && !chatKeepers.contains(project.id) && !chatsCreatedThisLaunch.contains(project.id) {
            await discardIfAbandoned(project.id)
        }
    }
    /// The next page of older chats, when the drawer has scrolled to the end of what it has.
    func loadMoreProjects() async {
        guard let cursor = projectsNextCursor, !isLoadingMoreProjects else { return }
        isLoadingMoreProjects = true
        defer { isLoadingMoreProjects = false }
        let generation = collectionGeneration
        guard let page = try? await api.projectsPage(cursor: cursor), generation == collectionGeneration else { return }
        let before = projects
        let fetched = page.projects.filter { !deletedProjectIDs.contains($0.id) }
        projects = ProjectListMerge.apply(existing: projects, page: fetched, isFirstPage: false, hasMore: page.nextCursor != nil)
        projectsNextCursor = page.nextCursor
        try? cache?.upsert(fetched)
        try? cache?.removeProjects(before.map(\.id).filter { id in !projects.contains { $0.id == id } })
    }
    /// A chat's newer state from a rename or a chat screen's read, into the list and the phone's copy. A chat the list
    /// doesn't have is added only when it is the one on screen (opened from a notification before the list had it). That
    /// keeps a late answer for another account's chat out (KRI-1687): after an account switch the list and the selection
    /// are the new account's, and chat ids are never shared between accounts.
    func updateProject(_ project: ProjectSummary) {
        guard !deletedProjectIDs.contains(project.id) else { return }
        if let index = projects.firstIndex(where: { $0.id == project.id }) {
            guard project.serverRevision >= projects[index].serverRevision else { return }
            projects[index] = project
        } else {
            guard selectedProject?.id == project.id else { return }
            projects.insert(project, at: 0)
        }
        if selectedProject?.id == project.id { selectedProject = project }
        try? cache?.upsert([project])
    }
}

enum PreviewFixtures {
    static let projectID = UUID(uuidString: "B8D594F1-5D75-4C52-BF94-9EA05B9C0D9B")!
    static let projects = [
        ProjectSummary(id: projectID, title: "Untitled project", status: .draft, updatedAt: Date(timeIntervalSince1970: 1_756_000_000), posterURL: nil),
        ProjectSummary(id: UUID(), title: "A quiet Sunday", status: .ready, updatedAt: .now.addingTimeInterval(-1800), posterURL: nil),
        ProjectSummary(id: UUID(), title: "Matcha launch", status: .rendering, updatedAt: .now.addingTimeInterval(-3600), posterURL: nil)
    ]
    static let editorProject = ProjectSummary(id: projectID, title: "Sunday reset", status: .ready, updatedAt: .now, posterURL: nil)
    static let editorDraft = EditorDraft(
        projectID: projectID,
        clips: [
            EditorClip(id: UUID(uuidString: "56B34C9B-295A-4C4F-9E87-A88739FD6ED0")!, assetID: UUID(uuidString: "1F489F59-D2D2-4521-824A-E95832333119")!, sourceClipIndex: 0, start: 0, end: 3.6, trimIn: 0.4, trimOut: 4, sourceDuration: 7.2, slotID: "opening"),
            EditorClip(id: UUID(uuidString: "2FD4D14D-E2D7-4AB8-A6FE-98382C8D48A4")!, assetID: UUID(uuidString: "7B698578-A697-4925-90F5-3AF9303568F3")!, sourceClipIndex: 1, start: 3.6, end: 7.8, trimIn: 1.1, trimOut: 5.3, sourceDuration: 8.5, slotID: "middle"),
            EditorClip(id: UUID(uuidString: "4C07E934-EFDA-4067-A120-679DA7D8F8D2")!, assetID: UUID(uuidString: "F9E1261F-3F53-47A6-B488-76268B26C739")!, sourceClipIndex: 2, start: 7.8, end: 11.4, trimIn: 0, trimOut: 3.6, sourceDuration: 5.4, slotID: "close"),
        ],
        text: [TextLayer(id: UUID(uuidString: "47D01220-F257-4ED9-A73A-00D8077B8B0B")!, content: "Slow mornings", position: CGPoint(x: 0.5, y: 0.28), style: "Fraunces")],
        captions: CaptionStyle(enabled: true, style: "sentence"),
        music: MusicSelection(trackID: UUID(uuidString: "E228BD50-10F2-4D48-BD42-E05D447BA632")!, title: "Soft focus", start: 0, volume: 0.72),
        revision: 3
    )
    static let draft = EditorDraft(projectID: projectID, clips: [EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 4.2, trimIn: 0, trimOut: 4.2), EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 1, start: 4.2, end: 9.8, trimIn: 0, trimOut: 5.6)], text: [], captions: CaptionStyle(enabled: false, style: "sentence"), music: nil, revision: 0)
}
