import XCTest
@testable import Kria

/// KRI-1837: she agrees to generated clips in onboarding, and the server keeps the record. The failure modes, listed
/// before the gate was changed to ask nothing itself: something is sent for a creator who has not agreed to the page
/// that names the providers, a yes to the older page counts for this one, a yes given offline is never recorded, a
/// stale or unknown server version is granted, two callers save twice, and one account's consent reaches another.
@MainActor final class GeneratedMediaConsentTests: XCTestCase {
    private let shipped = GeneratedMediaConsentCopy.version

    func testAgreeingInOnboardingRecordsTheShippedVersion() async throws {
        let rig = try Rig()
        rig.auth.acceptAIConsent()
        await rig.untilSaved()
        XCTAssertEqual(rig.server.posts.map(\.version), [shipped])
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(granted)
        XCTAssertEqual(rig.server.posts.count, 1)
    }

    func testAlreadyRecordedAnswersTrueWithoutASave() async throws {
        let rig = try Rig()
        rig.server.accept(owner: rig.owner("account-a"))
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(granted)
        XCTAssertEqual(rig.server.posts.count, 0)
    }

    func testWithoutTheOnboardingYesNothingIsRecorded() async throws {
        let rig = try Rig()
        let answer = await rig.auth.generatedMediaConsent.answer()
        XCTAssertEqual(answer, .declined)
        XCTAssertEqual(rig.server.posts.count, 0)
        XCTAssertTrue(rig.auth.isSignedIn)
    }

    func testAYesToTheOlderOnboardingPageDoesNotCount() throws {
        let rig = try Rig()
        rig.auth.acceptAIConsent()
        let key = try XCTUnwrap(rig.defaults.dictionaryRepresentation().keys.first { $0.hasPrefix("kria.ai-consent.version/") })
        rig.defaults.removeObject(forKey: key)
        // The page before this one said "up to five seconds" of a clip.
        rig.defaults.set(true, forKey: key.replacingOccurrences(of: "current4", with: "current3"))
        XCTAssertTrue(key.contains("current4"))
        try rig.signIn("account-a")
        XCTAssertFalse(rig.auth.hasAIConsent)
    }

    func testAYesGivenOfflineIsRecordedByTheFirstClip() async throws {
        let rig = try Rig()
        rig.server.readError = URLError(.notConnectedToInternet)
        rig.auth.acceptAIConsent()
        let offline = await rig.auth.generatedMediaConsent.answer()
        XCTAssertEqual(offline, .unavailable)
        XCTAssertTrue(rig.auth.hasAIConsent)
        rig.server.readError = nil
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(granted)
        XCTAssertEqual(rig.server.posts.count, 1)
    }

    func testServerVersionThisBuildDoesNotShipIsNeverGrantedOrSaved() async throws {
        let rig = try Rig()
        rig.server.currentVersion = "2099-01-01"
        rig.auth.acceptAIConsent()
        let answer = await rig.auth.generatedMediaConsent.answer()
        XCTAssertEqual(answer, .outOfDate)
        XCTAssertEqual(rig.server.posts.count, 0)
    }

    func testAnOlderRecordedVersionIsReplacedByTheOnboardingYes() async throws {
        let rig = try Rig()
        rig.server.accept(owner: rig.owner("account-a"), version: "2025-01-01")
        rig.auth.acceptAIConsent()
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertTrue(granted)
        XCTAssertEqual(rig.server.posts.map(\.version), [shipped])
    }

    func testAFailedRefusedOrUnrecordedSaveNeverGrants() async throws {
        let failures: [(Error, GeneratedMediaConsentAnswer)] = [
            (URLError(.timedOut), .unavailable),
            (APIError.conflict(detail: ConflictDetail("Stale", code: "generated_media_consent_version_mismatch")), .outOfDate),
        ]
        for (error, expected) in failures {
            let rig = try Rig()
            rig.server.postErrors = [error]
            rig.auth.acceptAIConsent()
            let answer = await rig.auth.generatedMediaConsent.answer()
            XCTAssertEqual(answer, expected)
        }
        let rig = try Rig()
        rig.server.recordsAcceptance = false
        rig.auth.acceptAIConsent()
        let answer = await rig.auth.generatedMediaConsent.answer()
        XCTAssertEqual(answer, .unavailable)
    }

    func testCallersAtOnceShareOneReadAndOneSave() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        rig.auth.acceptAIConsent()
        await rig.untilSaved()
        async let first = rig.auth.requireGeneratedMediaConsent()
        async let second = rig.auth.requireGeneratedMediaConsent()
        await Task.yield()
        rig.server.holdsPosts = false
        rig.server.releasePost()
        let results = await [first, second]
        XCTAssertEqual(results, [true, true])
        XCTAssertEqual(rig.server.posts.count, 1)
    }

    func testSignOutDuringASaveAnswersFalse() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        rig.auth.acceptAIConsent()
        await rig.untilSaved()
        // Joins the save that is under way.
        let waiting = Task { await rig.auth.requireGeneratedMediaConsent() }
        await Task.yield()
        rig.auth.signOut()
        rig.server.releasePost()
        let granted = await waiting.value
        XCTAssertFalse(granted)
    }

    func testSignedOutCallerAnswersFalseWithoutTouchingTheNetwork() async throws {
        let rig = try Rig()
        rig.auth.signOut()
        let granted = await rig.auth.requireGeneratedMediaConsent()
        XCTAssertFalse(granted)
        XCTAssertEqual(rig.server.reads, 0)
    }

    func testAnotherAccountNeverGetsThisAccountsConsent() async throws {
        let rig = try Rig()
        rig.server.holdsPosts = true
        rig.auth.acceptAIConsent()
        await rig.untilSaved()
        try rig.signIn("account-b")
        rig.server.holdsPosts = false
        rig.server.releasePost()
        XCTAssertFalse(rig.auth.hasAIConsent)
        let answer = await rig.auth.generatedMediaConsent.answer()
        XCTAssertEqual(answer, .declined)
        XCTAssertEqual(rig.server.posts.map(\.owner), [rig.owner("account-a")])
    }
}

@MainActor private final class Rig {
    let server = FakeConsentServer()
    let store = GatedTokenStore()
    let auth: AuthStore
    let defaults: UserDefaults
    private let suite = "kria.tests.generated-consent.\(UUID().uuidString)"

    init() throws {
        defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        auth = AuthStore(tokenStore: store, defaults: defaults, consentClient: server)
        try signIn("account-a")
    }

    deinit { UserDefaults.standard.removePersistentDomain(forName: suite) }

    func owner(_ subject: String) -> String { AccountSnapshots.owner(subject: subject) }

    func signIn(_ subject: String) throws {
        let header = Data(#"{"alg":"none"}"#.utf8).base64EncodedString().trimmingCharacters(in: CharacterSet(charactersIn: "="))
        let payload = Data(#"{"sub":"\#(subject)"}"#.utf8).base64EncodedString().trimmingCharacters(in: CharacterSet(charactersIn: "="))
        try auth.signIn(with: MobileSession(accessToken: "\(header).\(payload).signature", refreshToken: "refresh-\(subject)", expiresIn: 3600), displayName: nil)
    }

    /// The save has reached the server; it may still be held there.
    func untilSaved() async { await wait { self.server.posts.count == 1 } }

    private func wait(_ condition: @escaping () -> Bool) async {
        for _ in 0..<500 where !condition() { try? await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(condition(), "timed out")
    }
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
