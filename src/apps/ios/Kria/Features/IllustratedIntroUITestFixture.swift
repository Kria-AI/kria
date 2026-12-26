#if DEBUG
import Foundation

/// The offline server of the illustrated intro (`KRIA_EDITOR_INTRO=1`), with the answers and rules of
/// `routes/illustrated_intro.py`. `illustrated_intro.json` holds what the real routes answer; this one only moves the screens.
enum IllustratedIntroUITestFixture {
    static let server: Server? = ProcessInfo.processInfo.environment["KRIA_EDITOR_INTRO"] == "1" ? Server() : nil
    static let sources: [IllustratedIntroSource] = Bundle.main.url(forResource: "montage", withExtension: "mp4")
        .map { [IllustratedIntroSource(mediaID: "clip-1", url: $0, duration: 3), .init(mediaID: "clip-2", url: $0, duration: 3)] } ?? []

    final class Server: IllustratedIntroClient, @unchecked Sendable {
        private let lock = NSLock()
        private var placed: IllustratedIntro?
        private var polls = 0
        /// Every paid order.
        private(set) var orders = 0

        private func answer() -> IllustratedIntroAnswer { .init(intro: placed, canMake: true) }

        func intro(itemID: String) async throws -> IllustratedIntroAnswer { lock.withLock { answer() } }

        func quoteIntro(itemID: String, _ request: IllustratedIntroRequest) async throws -> IllustratedIntroQuote {
            .init(version: 1, attempt: 0, seconds: 3, estimateUSD: 0.3, approvedDigest: "digest", takeID: nil)
        }

        func orderIntro(itemID: String, _ request: IllustratedIntroRequest, quote: IllustratedIntroQuote) async throws -> IllustratedIntroTake {
            lock.withLock { orders += 1; polls = 0 }
            return .init(id: "take-1", state: .making)
        }

        func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake {
            lock.withLock { polls += 1; return .init(id: takeID, state: polls > 1 ? .ready : .making) }
        }

        func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer {
            lock.withLock {
                placed = .init(groupID: "opening", placement: order.placement, takeID: order.takeID, locale: placed?.locale ?? order.locale,
                               locales: placed?.locales ?? order.words.keys.sorted(), endsOnOpening: placed == nil || placed?.placement == order.placement)
                return answer()
            }
        }

        func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer {
            lock.withLock {
                placed = placed.map { .init(groupID: $0.groupID, placement: $0.placement, takeID: $0.takeID, locale: locale, locales: $0.locales, endsOnOpening: $0.endsOnOpening) }
                return answer()
            }
        }

        func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer { lock.withLock { placed = nil; return answer() } }
    }
}
#endif
