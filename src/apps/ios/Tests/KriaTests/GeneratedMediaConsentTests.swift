import XCTest
@testable import Kria

/// KRI-1837: the failure modes of the server-recorded generated-media notice, listed before the gate:
/// a stale or unknown version, an offline read, a 409 on save, a double tap, a sign-out while the notice is up,
/// and one account's consent reaching another.
@MainActor final class GeneratedMediaConsentTests: XCTestCase {
    private let shipped = GeneratedMediaConsentCopy.version

    func testAlreadyAcceptedAnswersTrueWithoutSheetOrSave() async throws {
        let rig = try Rig()
        rig.server.accept(owner: rig.owner("account-a"))
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(granted)
        XCTAssertEqual(rig.presenter.presents, 0)
        XCTAssertEqual(rig.server.posts.count, 0)
    }

    func testFirstUseShowsTheSheetAndAgreeRecordsTheShippedVersion() async throws {
        let rig = try Rig()
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        await rig.auth.generatedMediaConsent.agree()
        let result = await granted
        XCTAssertTrue(result)
        XCTAssertEqual(rig.server.posts.map(\.version), [shipped])
        XCTAssertEqual(rig.presenter.dismisses, 1)
    }

    func testNotNowAnswersFalseSendsNothingAndKeepsTheCreatorSignedIn() async throws {
        let rig = try Rig()
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        rig.auth.generatedMediaConsent.notNow()
        let result = await granted
        XCTAssertFalse(result)
        XCTAssertTrue(rig.auth.isSignedIn)
        XCTAssertEqual(rig.server.posts.count, 0)
    }

    func testOfflineReadFailsClosedWithoutASheet() async throws {
        let rig = try Rig()
        rig.server.readError = URLError(.notConnectedToInternet)
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertFalse(granted)
        XCTAssertEqual(rig.presenter.presents, 0)
    }

    func testServerVersionThisBuildDoesNotShipFailsClosedWithoutASheetOrSave() async throws {
        let rig = try Rig()
        rig.server.currentVersion = "2099-01-01"
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertFalse(granted)
        XCTAssertEqual(rig.presenter.presents, 0)
        XCTAssertEqual(rig.server.posts.count, 0)
    }

    func testAcceptanceOfAnOlderVersionAsksAgain() async throws {
        let rig = try Rig()
        rig.server.accept(owner: rig.owner("account-a"), version: "2025-01-01")
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        XCTAssertEqual(rig.presenter.presents, 1)
        rig.auth.generatedMediaConsent.notNow()
        let result = await granted
        XCTAssertFalse(result)
    }

    func testSaveConflictShowsOutOfDateAndNeverGrants() async throws {
        let rig = try Rig()
        rig.server.postErrors = [APIError.conflict(detail: ConflictDetail("Stale", code: "generated_media_consent_version_mismatch"))]
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        await rig.auth.generatedMediaConsent.agree()
        XCTAssertEqual(rig.auth.generatedMediaConsent.notice, .outOfDate)
        await rig.auth.generatedMediaConsent.agree()
        XCTAssertEqual(rig.server.posts.count, 1)
        rig.auth.generatedMediaConsent.notNow()
        let result = await granted
        XCTAssertFalse(result)
    }

    func testFailedSaveKeepsTheSheetAndARetryGrants() async throws {
        let rig = try Rig()
        rig.server.postErrors = [URLError(.timedOut)]
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        await rig.auth.generatedMediaConsent.agree()
        XCTAssertEqual(rig.auth.generatedMediaConsent.notice, .couldNotSave)
        XCTAssertFalse(rig.auth.generatedMediaConsent.isSaving)
        await rig.auth.generatedMediaConsent.agree()
        let result = await granted
        XCTAssertTrue(result)
        XCTAssertEqual(rig.server.posts.count, 2)
    }

    func testSaveReplyThatIsNotAcceptedDoesNotGrant() async throws {
        let rig = try Rig()
        rig.server.recordsAcceptance = false
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        await rig.auth.generatedMediaConsent.agree()
        XCTAssertEqual(rig.auth.generatedMediaConsent.notice, .couldNotSave)
        rig.auth.generatedMediaConsent.notNow()
        let result = await granted
        XCTAssertFalse(result)
    }

    func testDoubleAgreeWhileSavingSendsOneSave() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        let first = Task { await rig.auth.generatedMediaConsent.agree() }
        await rig.untilSaving()
        await rig.auth.generatedMediaConsent.agree()
        rig.server.releasePost()
        await first.value
        let result = await granted
        XCTAssertTrue(result)
        XCTAssertEqual(rig.server.posts.count, 1)
    }

    func testConcurrentCallersShareOneReadAndOneSheet() async throws {
        let rig = try Rig()
        async let first = rig.auth.requireGeneratedMediaConsent()
        async let second = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        await rig.auth.generatedMediaConsent.agree()
        let results = await [first, second]
        XCTAssertEqual(results, [true, true])
        XCTAssertEqual(rig.presenter.presents, 1)
        XCTAssertEqual(rig.server.reads, 1)
    }

    func testSignOutWhileTheSheetIsUpAnswersFalseAndALateSaveIsIgnored() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        let saving = Task { await rig.auth.generatedMediaConsent.agree() }
        await rig.untilSaving()
        rig.auth.signOut()
        let result = await granted
        XCTAssertFalse(result)
        XCTAssertEqual(rig.presenter.dismisses, 1)
        rig.server.releasePost()
        await saving.value
        XCTAssertFalse(rig.auth.generatedMediaConsent.isSaving)
        XCTAssertEqual(rig.presenter.dismisses, 1)
    }

    func testSheetClosedByTheSystemAnswersFalseAndTheNextCallAsksAgain() async throws {
        let rig = try Rig()
        async let first = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        rig.presenter.closedFromOutside(rig.auth.generatedMediaConsent)
        let firstResult = await first
        XCTAssertFalse(firstResult)
        async let second = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked(count: 2)
        await rig.auth.generatedMediaConsent.agree()
        let secondResult = await second
        XCTAssertTrue(secondResult)
        XCTAssertEqual(rig.server.reads, 2)
    }

    func testSignedOutCallerAnswersFalseWithoutTouchingTheNetwork() async throws {
        let rig = try Rig()
        rig.auth.signOut()
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertFalse(granted)
        XCTAssertEqual(rig.server.reads, 0)
    }

    func testAccountSwitchNeverReusesAnotherAccountsConsent() async throws {
        let rig = try Rig()
        rig.server.accept(owner: rig.owner("account-a"))
        let first = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(first)
        try rig.signIn("account-b")
        async let second = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        XCTAssertEqual(rig.presenter.presents, 1)
        rig.auth.generatedMediaConsent.notNow()
        let result = await second
        XCTAssertFalse(result)
        XCTAssertEqual(rig.server.reads, 2)
    }

    func testAccountSwitchDuringASaveDoesNotGrantTheNewAccount() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        async let granted = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked()
        let saving = Task { await rig.auth.generatedMediaConsent.agree() }
        await rig.untilSaving()
        try rig.signIn("account-b")
        let result = await granted
        XCTAssertFalse(result)
        rig.server.releasePost()
        await saving.value
        rig.server.holdsPosts = false
        async let again = rig.auth.requireGeneratedMediaConsent()
        await rig.untilAsked(count: 2)
        XCTAssertEqual(rig.presenter.presents, 2)
        rig.auth.generatedMediaConsent.notNow()
        let secondResult = await again
        XCTAssertFalse(secondResult)
    }
}

@MainActor private final class Rig {
    let server = FakeConsentServer()
    let presenter = SpyPresenter()
    let store = GatedTokenStore()
    let auth: AuthStore
    private let suite = "kria.tests.generated-consent.\(UUID().uuidString)"

    init() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        auth = AuthStore(tokenStore: store, defaults: defaults, consentClient: server, consentPresenter: presenter)
        try signIn("account-a")
    }

    deinit { UserDefaults.standard.removePersistentDomain(forName: suite) }

    func owner(_ subject: String) -> String { AccountSnapshots.owner(subject: subject) }

    func signIn(_ subject: String) throws {
        let header = Data(#"{"alg":"none"}"#.utf8).base64EncodedString().trimmingCharacters(in: CharacterSet(charactersIn: "="))
        let payload = Data(#"{"sub":"\#(subject)"}"#.utf8).base64EncodedString().trimmingCharacters(in: CharacterSet(charactersIn: "="))
        try auth.signIn(with: MobileSession(accessToken: "\(header).\(payload).signature", refreshToken: "refresh-\(subject)", expiresIn: 3600), displayName: nil)
    }

    func untilAsked(count: Int = 1) async { await wait { self.presenter.presents >= count } }
    func untilSaving() async { await wait { self.auth.generatedMediaConsent.isSaving } }

    private func wait(_ condition: @escaping () -> Bool) async {
        for _ in 0..<500 where !condition() { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(condition(), "timed out")
    }
}

@MainActor private final class SpyPresenter: GeneratedMediaConsentPresenting {
    private(set) var presents = 0
    private(set) var dismisses = 0
    func present(_ gate: GeneratedMediaConsentGate) { presents += 1 }
    func dismiss() { dismisses += 1 }
    func closedFromOutside(_ gate: GeneratedMediaConsentGate) { gate.notNow() }
}

private final class FakeConsentServer: GeneratedMediaConsentClient, @unchecked Sendable {
    private let lock = NSLock()
    private var accepted: [String: String] = [:]
    private var held: CheckedContinuation<Void, Never>?
    private var releasedEarly = false
    private var _reads = 0
    private var _posts: [(owner: String, version: String)] = []
    var currentVersion = GeneratedMediaConsentCopy.version
    var readError: Error?
    var postErrors: [Error] = []
    var recordsAcceptance = true
    var holdsPosts = false

    var reads: Int { lock.withLock { _reads } }
    var posts: [(owner: String, version: String)] { lock.withLock { _posts } }

    func accept(owner: String, version: String = GeneratedMediaConsentCopy.version) {
        lock.withLock { accepted[owner] = version }
    }

    func releasePost() {
        let continuation: CheckedContinuation<Void, Never>? = lock.withLock {
            defer { held = nil }
            if held == nil { releasedEarly = true }
            return held
        }
        continuation?.resume()
    }

    func generatedMediaConsent(expectedOwner: String?) async throws -> GeneratedMediaConsentState {
        let (error, row, version) = lock.withLock { _reads += 1; return (readError, accepted[expectedOwner ?? ""], currentVersion) }
        if let error { throw error }
        return state(accepted: row == version, version: version, acceptedVersion: row)
    }

    func acceptGeneratedMediaConsent(version: String, expectedOwner: String?) async throws -> GeneratedMediaConsentState {
        let owner = expectedOwner ?? ""
        let shouldHold: Bool = lock.withLock { _posts.append((owner, version)); return holdsPosts }
        if shouldHold {
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                let early = lock.withLock { () -> Bool in
                    if releasedEarly { releasedEarly = false; return true }
                    held = continuation
                    return false
                }
                if early { continuation.resume() }
            }
        }
        let failure: Error? = lock.withLock { postErrors.isEmpty ? nil : postErrors.removeFirst() }
        if let failure { throw failure }
        guard recordsAcceptance else { return state(accepted: false, version: currentVersion, acceptedVersion: nil) }
        lock.withLock { accepted[owner] = version }
        return state(accepted: true, version: currentVersion, acceptedVersion: version)
    }

    private func state(accepted: Bool, version: String, acceptedVersion: String?) -> GeneratedMediaConsentState {
        GeneratedMediaConsentState(accepted: accepted, version: version, acceptedVersion: acceptedVersion, acceptedAt: nil)
    }
}

private final class GatedTokenStore: TokenStore, @unchecked Sendable {
    private let lock = NSLock()
    private var session: MobileSession?
    func read() throws -> MobileSession? { lock.withLock { session } }
    func write(_ session: MobileSession) throws { lock.withLock { self.session = session } }
    func delete() throws { lock.withLock { session = nil } }
    func updateSession(_ replacement: MobileSession?, ifCurrent expected: MobileSession) throws -> SessionStoreUpdate {
        lock.withLock {
            guard session == expected else { return SessionStoreUpdate(applied: false, current: session) }
            session = replacement
            return SessionStoreUpdate(applied: true, current: session)
        }
    }
}
