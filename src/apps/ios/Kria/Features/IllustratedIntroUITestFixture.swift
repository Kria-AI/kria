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

        func introIdeas(itemID: String, wish: String, another: Bool) async throws -> IllustratedIntroIdeas {
            func idea(_ id: String, _ name: String, _ line: String, _ media: String) -> IllustratedIntroIdea {
                .init(id: id, name: name, line: line, title: "Lisboa", subtitle: "The gelato run", start: .init(mediaID: media, sourceS: 1, zoom: 1.5),
                      seconds: 3, estimateUSD: "0.30")
            }
            let ready = [idea("ink", "Gelato into ink street", "The gelato melts into a drawn street.", "clip-1"),
                         idea("chalk", "Tram light into chalk", "The lamp draws the street in chalk.", "clip-2")]
            return .init(message: "Kria looked at your video. Pick an opening, or describe your own.",
                         ideas: (wish.isEmpty ? [] : [idea("own", "Your idea", wish, "clip-1")]) + ready)
        }

        func makeIntro(itemID: String, _ idea: IllustratedIntroIdea, tap: UUID) async throws -> IllustratedIntroMade {
            lock.withLock { orders += 1; polls = 0 }
            return .init(order: .init(takeID: "take-1", placement: .insert, locale: "tr",
                                      words: ["en": .init(title: idea.title, subtitle: idea.subtitle), "tr": .init(title: "Lizbon")]), state: .making)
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
