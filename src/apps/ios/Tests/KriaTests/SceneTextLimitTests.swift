import XCTest
@testable import Kria

/// KRI-1729: a scene prompt field held 511 characters while its count said 500 of 500, because SwiftUI's text field took
/// fast typing before the cap in `onChange` reached it. The field now decides each change before UIKit applies it
/// (`ScenePickDraft.fitting`). Failure modes pinned here, written before the code:
///
/// - typing at the limit still putting a character in;
/// - a paste that crosses the limit going in whole, or being refused whole when part of it fits;
/// - a paste or a word typed into the middle cutting the end of her text instead of the new words;
/// - a replaced selection not counting as room;
/// - counting characters where the server counts code points (an emoji with a skin tone is two), so the field allows
///   a prompt the server refuses (422);
/// - the cut splitting a character (half an emoji, a letter without its accent);
/// - UIKit's UTF-16 range read as code points, so text after an emoji is measured wrong;
/// - a text already over the limit (an older prompt) that can no longer be shortened or edited;
/// - a range UIKit should never send (past the end) crashing instead of putting nothing in.
@MainActor
final class SceneTextLimitTests: XCTestCase {
    private let limit = 500

    private func full(_ count: Int = 500) -> String { String(repeating: "a", count: count) }

    private func end(_ text: String) -> NSRange { NSRange(location: (text as NSString).length, length: 0) }

    func testTypingAtTheLimitPutsNothingInAndBelowItPutsTheKeyIn() {
        XCTAssertEqual(ScenePickDraft.fitting("b", replacing: end(full()), in: full(), limit: limit), "")
        XCTAssertEqual(ScenePickDraft.fitting("b", replacing: end(full(499)), in: full(499), limit: limit), "b")
    }

    func testAPasteCrossingTheLimitPutsInTheStartThatFits() {
        XCTAssertEqual(ScenePickDraft.fitting("abcdefghij", replacing: end(full(495)), in: full(495), limit: limit), "abcde")
        XCTAssertEqual(ScenePickDraft.fitting(full(600), replacing: NSRange(location: 0, length: 0), in: "", limit: limit), full())
    }

    func testAnInsertionInTheMiddleIsClippedAndHerEndIsKept() {
        let text = "Hello world"
        XCTAssertEqual(ScenePickDraft.fitting(" big beautiful", replacing: NSRange(location: 5, length: 0), in: text, limit: 15), " big",
                       "the insertion is clipped; the view keeps \" world\" after it")
    }

    func testAReplacedSelectionCountsAsRoom() {
        XCTAssertEqual(ScenePickDraft.fitting("XYZW", replacing: NSRange(location: 2, length: 3), in: "abcdefghij", limit: 10), "XYZ")
        XCTAssertEqual(ScenePickDraft.fitting("Q", replacing: NSRange(location: 0, length: 500), in: full(), limit: limit), "Q")
    }

    func testCodePointsAreCountedAndACharacterIsNeverSplit() {
        XCTAssertEqual(ScenePickDraft.fitting("👍🏽👍🏽", replacing: end(full(497)), in: full(497), limit: limit), "👍🏽",
                       "a thumbs up with a skin tone is two code points")
        XCTAssertEqual(ScenePickDraft.fitting("👍🏽", replacing: end(full(499)), in: full(499), limit: limit), "",
                       "one code point of room never takes half the emoji")
        XCTAssertEqual(ScenePickDraft.fitting("e\u{301}x", replacing: end(full(499)), in: full(499), limit: limit), "",
                       "a letter is never put in without its accent")
        XCTAssertEqual(ScenePickDraft.fitting("🇹🇷 ok", replacing: end(full(496)), in: full(496), limit: limit), "🇹🇷 o")
    }

    func testTheRangeIsReadInUTF16AfterAnEmoji() {
        let text = "👍🏽" + full(497)
        XCTAssertEqual(ScenePickDraft.length(text), 499)
        XCTAssertEqual(ScenePickDraft.fitting("xyz", replacing: end(text), in: text, limit: limit), "x")
    }

    func testATextAlreadyOverTheLimitCanBeShortenedButNeverLengthened() {
        let long = full(510)
        XCTAssertEqual(ScenePickDraft.fitting("", replacing: NSRange(location: 509, length: 1), in: long, limit: limit), "")
        XCTAssertEqual(ScenePickDraft.fitting("xy", replacing: NSRange(location: 0, length: 3), in: long, limit: limit), "xy",
                       "a shorter replacement goes in whole")
        XCTAssertEqual(ScenePickDraft.fitting("xy", replacing: NSRange(location: 0, length: 1), in: long, limit: limit), "x",
                       "a replacement that would lengthen it keeps its length")
    }

    func testARangePastTheEndPutsNothingIn() {
        XCTAssertEqual(ScenePickDraft.fitting("x", replacing: NSRange(location: 20, length: 0), in: "short", limit: limit), "")
    }

    func testTheLimitDefaultsToTheServersPromptLimit() {
        XCTAssertEqual(ScenePickDraft.fitting(full(30), replacing: end(full(480)), in: full(480)), full(20))
    }
}
