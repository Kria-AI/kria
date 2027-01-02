import SwiftUI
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

/// KRI-1729: where the caret stands after a paste that is cut to fit. The field refuses UIKit's paste and puts in the part
/// that fits; UIKit then puts the caret back where the old text ended. Failure modes pinned here:
///
/// - the caret staying in front of what went in, or going past the words after it;
/// - a caret, a selection, a composition or a change of field right after the paste being undone by a late repair;
/// - the caret in the right place but below the visible lines, so the end of what went in is not shown;
/// - text that was cut but not pasted (dictation, a suggested word) leaving a repair behind that moves her next tap.
///
/// The real field is hosted in a window and pasted into through UIKit. `then` runs right after UIKit's last step of the
/// paste, ahead of anything the field might have put off, so a repair that waits for its turn fails these.
@MainActor
final class SceneTextCutPasteTests: XCTestCase {
    private final class Draft: ObservableObject {
        @Published var text: String
        var changed: (() -> Void)?
        init(_ text: String) { self.text = text }
    }

    private struct Host: View {
        @ObservedObject var draft: Draft
        let limit: Int
        var body: some View {
            SceneTextField(placeholder: "", text: Binding(get: { draft.text }, set: { draft.text = $0; draft.changed?() }),
                           limit: limit, lines: 3...8, identifier: "cut-paste-field")
        }
    }

    private var window: UIWindow?

    override func tearDown() async throws {
        window?.endEditing(true)
        window?.isHidden = true
        window = nil
    }

    private func field(_ draft: Draft, limit: Int) async throws -> UITextView {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: Host(draft: draft, limit: limit))
        window.makeKeyAndVisible()
        self.window = window
        func find(_ view: UIView) -> UITextView? { view as? UITextView ?? view.subviews.lazy.compactMap(find).first }
        for _ in 0..<100 {
            window.layoutIfNeeded()
            if let view = find(window), view.becomeFirstResponder() { return view }
            try await Task.sleep(for: .milliseconds(20))
        }
        return try XCTUnwrap(nil as UITextView?, "the field never took the keyboard")
    }

    private func paste(over selection: NSRange, of start: String, limit: Int = 60, then act: ((UITextView) -> Void)? = nil) async throws -> UITextView {
        let draft = Draft(start), view = try await field(draft, limit: limit)
        view.selectedRange = selection
        let pasted = expectation(description: "the paste went in")
        draft.changed = {
            draft.changed = nil
            DispatchQueue.main.async { act?(view); pasted.fulfill() }
        }
        UIPasteboard.general.string = String(repeating: "Goal. ", count: 100)
        view.paste(nil)
        await fulfillment(of: [pasted], timeout: 5)
        try await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(ScenePickDraft.length(view.text.replacingOccurrences(of: "か", with: "")), limit, "the paste was cut to fit")
        XCTAssertEqual(draft.text, view.text)
        return view
    }

    private func caret(_ location: Int) -> NSRange { NSRange(location: location, length: 0) }

    func testTheCaretStandsBetweenTheCutPasteAndTheWordsAfterIt() async throws {
        for (start, selection, limit, after) in [
            ("", caret(0), 60, ""), ("abc", caret(3), 60, ""), ("end", caret(0), 60, "end"), ("first last", caret(5), 60, " last"),
            ("first last", NSRange(location: 0, length: 5), 60, " last"), ("The switch", NSRange(location: 0, length: 10), 24, ""),
        ] {
            let view = try await paste(over: selection, of: start, limit: limit)
            XCTAssertTrue(view.text.hasSuffix(after), "\(start) \(selection)")
            XCTAssertEqual(view.selectedRange, caret((view.text as NSString).length - (after as NSString).length), "\(start) \(selection)")
            view.deleteBackward()
            view.insertText("Z")
            XCTAssertTrue(view.text.hasSuffix("Z" + after), "\(start) \(selection): the next letter goes after the paste")
        }
    }

    func testTheEndOfALongCutPasteIsShown() async throws {
        let view = try await paste(over: caret(0), of: "", limit: 500)
        let end = view.caretRect(for: view.endOfDocument)
        XCTAssertGreaterThan(end.maxY, view.bounds.height, "the text is longer than the field shows at once")
        func shown() -> Bool { view.bounds.insetBy(dx: -4, dy: -4).contains(end) }
        // UIKit animates the scroll.
        for _ in 0..<40 where !shown() { try await Task.sleep(for: .milliseconds(50)) }
        XCTAssertTrue(shown(), "the caret \(end) is inside what the field shows, \(view.bounds)")
    }

    func testWhatSheDoesRightAfterACutPasteStays() async throws {
        let middle = caret(5)
        for (name, wanted) in [("moves the caret", caret(7)), ("moves it to where UIKit had put it", middle), ("selects a word", NSRange(location: 6, length: 4))] {
            let view = try await paste(over: middle, of: "first last") { $0.selectedRange = wanted }
            XCTAssertEqual(view.selectedRange, wanted, name)
        }
    }

    func testACompositionRightAfterACutPasteGoesOn() async throws {
        let view = try await paste(over: caret(5), of: "first last") {
            $0.selectedRange = NSRange(location: 7, length: 0)
            $0.setMarkedText("か", selectedRange: NSRange(location: 1, length: 0))
        }
        XCTAssertEqual(view.selectedRange, caret(8))
        let marked = try XCTUnwrap(view.markedTextRange, "the composition is still open")
        XCTAssertEqual(view.text(in: marked), "か")
    }

    func testLeavingTheFieldRightAfterACutPasteStays() async throws {
        let view = try await paste(over: caret(5), of: "first last") { $0.resignFirstResponder() }
        XCTAssertFalse(view.isFirstResponder, "the keyboard does not come back")
    }

    func testCutTextThatWasNotPastedLeavesHerNextMoveAlone() async throws {
        let view = try await field(Draft("first last"), limit: 60)
        view.selectedRange = caret(5)
        XCTAssertEqual(view.delegate?.textView?(view, shouldChangeTextIn: caret(5), replacementText: String(repeating: "word ", count: 40)), false)
        XCTAssertEqual(view.selectedRange, caret(55), "the caret stands after what went in")
        try await Task.sleep(for: .milliseconds(50))
        view.selectedRange = caret(5)
        XCTAssertEqual(view.selectedRange, caret(5))
    }
}
