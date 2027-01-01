import Foundation

/// KRI-1837: the server's record that a creator agreed to Kria sending prompts, frames and short silent pieces of
/// footage to a generation provider. She agrees once, in onboarding (`AIConsentView`), which names the providers.
enum GeneratedMediaConsentCopy {
    /// What `AIConsentView` says may be sent. When that grows, move this, the server's version and
    /// `AuthStore.aiConsentVersion` together. Consent is recorded only against this, never against a version the
    /// server reports.
    static let version = "2026-12-29"
}

struct GeneratedMediaConsentState: Decodable, Equatable, Sendable {
    let accepted: Bool
    let version: String
    let acceptedVersion: String?
    let acceptedAt: String?

    enum CodingKeys: String, CodingKey {
        case accepted, version, acceptedVersion = "accepted_version", acceptedAt = "accepted_at"
    }

    /// True only for consent to the wording this build ships. A server version this build does not know, or
    /// an acceptance of an older one, never counts.
    var coversShippedCopy: Bool {
        accepted && version == GeneratedMediaConsentCopy.version
            && (acceptedVersion ?? version) == GeneratedMediaConsentCopy.version
    }
}

protocol GeneratedMediaConsentClient: Sendable {
    func generatedMediaConsent(expectedOwner: String?) async throws -> GeneratedMediaConsentState
    func acceptGeneratedMediaConsent(version: String, expectedOwner: String?) async throws -> GeneratedMediaConsentState
}

extension KriaAPIClient {
    func generatedMediaConsent(expectedOwner: String?) async throws -> GeneratedMediaConsentState { throw APIError.unsupported }
    func acceptGeneratedMediaConsent(version: String, expectedOwner: String?) async throws -> GeneratedMediaConsentState { throw APIError.unsupported }
}

extension KriaAPI {
    func generatedMediaConsent(expectedOwner: String?) async throws -> GeneratedMediaConsentState {
        try await request(path: "me/generated-media-consent", method: "GET", bodyData: nil,
                          decode: GeneratedMediaConsentState.self, expectedOwner: expectedOwner)
    }
    func acceptGeneratedMediaConsent(version: String, expectedOwner: String?) async throws -> GeneratedMediaConsentState {
        try await request(path: "me/generated-media-consent", method: "POST",
                          bodyData: JSONEncoder().encode(["version": version]),
                          decode: GeneratedMediaConsentState.self, expectedOwner: expectedOwner)
    }
}

/// What `GeneratedMediaConsentGate.answer()` learned. Only `granted` lets anything be sent.
enum GeneratedMediaConsentAnswer: Equatable, Sendable {
    case granted
    /// She has not agreed in onboarding, or the account changed.
    case declined
    /// The server wants a notice this build does not carry.
    case outOfDate
    case unavailable
}

/// Tells the server what she agreed to in onboarding (`AIConsentView`). It never asks anything itself: without that
/// agreement nothing is recorded, and the server refuses to send. Nothing here survives an account change, and
/// nothing is remembered between calls: every `require()` reads the server.
@MainActor final class GeneratedMediaConsentGate {
    private let client: any GeneratedMediaConsentClient
    private let owner: () -> String?
    private let agreedInOnboarding: () -> Bool
    private var epoch = 0
    private var flight: Task<GeneratedMediaConsentAnswer, Never>?

    init(client: any GeneratedMediaConsentClient, owner: @escaping () -> String?, agreedInOnboarding: @escaping () -> Bool) {
        self.client = client
        self.owner = owner
        self.agreedInOnboarding = agreedInOnboarding
    }

    /// True only after the server holds this creator's consent. A read or save that fails and an account change
    /// answer false.
    func require() async -> Bool { await answer() == .granted }

    /// `require()`, for a screen that tells why nothing may be sent.
    func answer() async -> GeneratedMediaConsentAnswer {
        if let flight { return await flight.value }
        let epoch = epoch
        let task = Task { await self.run(epoch: epoch) }
        flight = task
        return await task.value
    }

    /// Sign-in, sign-out and session expiry call this: whatever is in flight ends without a grant.
    func accountChanged() {
        epoch += 1
        flight?.cancel()
        flight = nil
    }

    private func run(epoch: Int) async -> GeneratedMediaConsentAnswer {
        defer { if self.epoch == epoch { flight = nil } }
        guard self.epoch == epoch, let owner = owner() else { return .declined }
        let state: GeneratedMediaConsentState
        do { state = try await client.generatedMediaConsent(expectedOwner: owner) }
        catch { return isCurrent(epoch, owner) ? .unavailable : .declined }
        guard isCurrent(epoch, owner) else { return .declined }
        guard state.version == GeneratedMediaConsentCopy.version else { return .outOfDate }
        if state.coversShippedCopy { return .granted }
        guard agreedInOnboarding() else { return .declined }
        do {
            let saved = try await client.acceptGeneratedMediaConsent(version: GeneratedMediaConsentCopy.version, expectedOwner: owner)
            guard isCurrent(epoch, owner) else { return .declined }
            return saved.coversShippedCopy ? .granted : .unavailable
        } catch {
            guard isCurrent(epoch, owner) else { return .declined }
            // Any 409 from this route means the server wants a notice this build does not carry.
            if case APIError.conflict = error { return .outOfDate }
            return .unavailable
        }
    }

    private func isCurrent(_ epoch: Int, _ owner: String) -> Bool { self.epoch == epoch && self.owner() == owner }
}
