import Foundation

/// KRI-1837: the server-recorded notice a creator accepts before Kria sends a prompt or frames to a
/// generation provider. It is separate from `AuthStore.hasAIConsent`, which stays device-only.
enum GeneratedMediaConsentCopy {
    /// Changes with the sheet's wording. Consent is recorded only against the text this build shows, never
    /// against a version the server reports.
    static let version = "2026-12-16"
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
    /// "Not now", or the account changed.
    case declined
    /// The server wants a wording this build does not carry.
    case outOfDate
    case unavailable
}

/// Shows and removes the notice. The production one presents from the top-most view controller, so the
/// notice appears over whichever sheet the creator is in when a generated clip is asked for.
@MainActor protocol GeneratedMediaConsentPresenting: AnyObject {
    func present(_ gate: GeneratedMediaConsentGate)
    func dismiss()
}

/// One decision at a time: either no notice is up, or one is waiting on the creator. Nothing here survives an
/// account change, and nothing is remembered between calls: every `require()` reads the server.
@MainActor final class GeneratedMediaConsentGate: ObservableObject {
    enum Notice: Equatable { case couldNotSave, outOfDate }

    @Published private(set) var isSaving = false
    @Published private(set) var notice: Notice?

    private struct Asking: Equatable {
        let id = UUID()
        let owner: String
    }

    private let client: any GeneratedMediaConsentClient
    private let owner: () -> String?
    private let presenter: any GeneratedMediaConsentPresenting
    private var epoch = 0
    private var flight: Task<GeneratedMediaConsentAnswer, Never>?
    private var asking: Asking?
    private var decision: CheckedContinuation<GeneratedMediaConsentAnswer, Never>?

    init(client: any GeneratedMediaConsentClient, owner: @escaping () -> String?, presenter: any GeneratedMediaConsentPresenting) {
        self.client = client
        self.owner = owner
        self.presenter = presenter
    }

    /// True only after the server holds this creator's consent to the shipped wording. A read or save that
    /// fails, a "Not now", and an account change all answer false.
    func require() async -> Bool { await answer() == .granted }

    /// `require()`, for a screen that tells "Not now" from a notice that could not be shown.
    func answer() async -> GeneratedMediaConsentAnswer {
        if let flight { return await flight.value }
        let epoch = epoch
        let task = Task { await self.run(epoch: epoch) }
        flight = task
        return await task.value
    }

    /// Sign-in, sign-out and session expiry call this: whatever is asking or in flight ends false.
    func accountChanged() {
        epoch += 1
        flight?.cancel()
        flight = nil
        if asking != nil { resolve(.declined) }
    }

    func agree() async {
        guard let asking, !isSaving, notice != .outOfDate else { return }
        isSaving = true
        notice = nil
        do {
            let saved = try await client.acceptGeneratedMediaConsent(version: GeneratedMediaConsentCopy.version, expectedOwner: asking.owner)
            guard self.asking == asking else { return }
            if owner() != asking.owner {
                resolve(.declined)
            } else if saved.coversShippedCopy {
                resolve(.granted)
            } else {
                isSaving = false
                notice = .couldNotSave
            }
        } catch {
            guard self.asking == asking else { return }
            isSaving = false
            // Any 409 from this route means the server wants a wording this build does not carry.
            if case APIError.conflict = error { notice = .outOfDate } else { notice = .couldNotSave }
        }
    }

    func notNow() {
        guard asking != nil else { return }
        resolve(.declined)
    }

    private func run(epoch: Int) async -> GeneratedMediaConsentAnswer {
        defer { if self.epoch == epoch { flight = nil } }
        guard let owner = owner() else { return .declined }
        let state: GeneratedMediaConsentState
        do { state = try await client.generatedMediaConsent(expectedOwner: owner) } catch { return .unavailable }
        guard self.epoch == epoch, self.owner() == owner else { return .declined }
        guard state.version == GeneratedMediaConsentCopy.version else { return .outOfDate }
        if state.coversShippedCopy { return .granted }
        return await ask(owner: owner)
    }

    private func ask(owner: String) async -> GeneratedMediaConsentAnswer {
        await withCheckedContinuation { continuation in
            decision = continuation
            asking = Asking(owner: owner)
            presenter.present(self)
        }
    }

    private func resolve(_ answer: GeneratedMediaConsentAnswer) {
        let continuation = decision
        decision = nil
        asking = nil
        isSaving = false
        notice = nil
        presenter.dismiss()
        continuation?.resume(returning: answer)
    }
}
