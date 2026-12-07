import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)

/// KRI-1782: a full-line karaoke caption keeps a very wide word inside the frame, and the phone recipe the server
/// compiles (`portable_text_layout._compile_karaoke_overlay`) draws it at the size this editor compile picks.
/// The server used to keep the word at the asked size, so it ran off both screen edges in the first draft while the
/// editor (this function, KRI-1192) shrank the cue. One shared fixture,
/// `src/apps/api/tests/fixtures/kri1782_karaoke_fit.json`, is asserted here and by
/// `test_karaoke_sizes_match_the_ios_parity_fixture`.
///
/// Ways this can fail, written before the code:
/// 1. The two sides use a different step rule, room (box vs frame) or trigger, so the word jumps after a re-edit.
/// 2. Words of one cue end up at different sizes, or a word is cut between letters.
/// 3. A token too wide even at the 24 px floor throws instead of staying whole.
final class HighlightedWordsFitTests: XCTestCase {
    private struct Case: Decodable {
        let font_file: String; let text: String; let size_px: Double; let max_width_frac: Double; let font_size: Double
    }
    private struct Fixture: Decodable { let canvas: [Int]; let cases: [Case] }

    private var repo: URL {
        let root = #filePath.range(of: "/src/apps/ios/")!
        return URL(fileURLWithPath: String(#filePath[..<root.lowerBound]))
    }
    private let canvas = Canvas(width: 1080, height: 1920)
    private let white = TextInk(red: 1, green: 1, blue: 1, alpha: 1)

    func testCueSizesMatchTheCloudParityFixture() throws {
        let url = repo.appendingPathComponent("src/apps/api/tests/fixtures/kri1782_karaoke_fit.json")
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        XCTAssertEqual(fixture.canvas, [canvas.width, canvas.height])
        XCTAssertGreaterThan(fixture.cases.count, 100)
        for item in fixture.cases {
            let label = "\(item.font_file) \(item.size_px) box \(item.max_width_frac): \(item.text.prefix(30))"
            let words = item.text.split(whereSeparator: \.isWhitespace).map(String.init)
            let style = AuthoredTextLayout.Style(fontAssetID: "font", size: item.size_px, widthFraction: item.max_width_frac,
                                                 color: white)
            let layer = try AuthoredTextLayout.compileHighlightedWords(
                id: "cue", text: item.text, start: 0, end: 0.5 * Double(words.count),
                starts: words.indices.map { 0.5 * Double($0) }, highlight: white, style: style,
                fontURL: repo.appendingPathComponent("src/apps/api/assets/fonts/" + item.font_file), canvas: canvas)
            XCTAssertEqual(layer.runs.map(\.text), words, label)
            XCTAssertEqual(Set(layer.runs.map(\.fontSize)), [item.font_size], label)
        }
    }
}
#endif
