import CoreText
import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)

/// KRI-1777: Word by Word stays one word at a time whatever the font, size or caption-box width. A word wider than
/// the box used to make `compileSingleWords` return nil, and the editor then drew the whole cue as a full-line
/// karaoke layer (Anybody around 120 px). The cloud recipe (`phone_captions._compile_single_word_cue`) had the same
/// fallback; both now fit the word alone, checked against one shared fixture
/// (`src/apps/api/tests/fixtures/kri1777_single_word_fit.json`, also asserted by
/// `test_word_sizes_match_the_shared_ios_parity_fixture`).
///
/// Ways this can fail, written before the code:
/// 1. Some font/size/box still returns no single-word layer (the cue falls back to the full sentence).
/// 2. The fit shrinks or moves the neighbouring words instead of only the wide one.
/// 3. The wide word is broken into two runs (cut between letters), which the single-word contract refuses.
/// 4. The wide word is made smaller than it needs to be, or still runs past the box when it could fit.
/// 5. The preview picks a different size from the saved video (cloud), so the word jumps after Save.
/// 6. A token too wide even at the 24 px floor throws, or is cut, instead of staying whole.
final class SingleWordCaptionFitTests: XCTestCase {
    private struct Case: Decodable { let font_file: String; let size_px: Double; let max_width_frac: Double; let font_sizes: [Double] }
    private struct Fixture: Decodable { let canvas: [Int]; let words: [String]; let cases: [Case] }

    private var repo: URL {
        let root = #filePath.range(of: "/src/apps/ios/")!
        return URL(fileURLWithPath: String(#filePath[..<root.lowerBound]))
    }
    private func font(_ file: String) -> URL { repo.appendingPathComponent("src/apps/api/assets/fonts/" + file) }
    private let canvas = Canvas(width: 1080, height: 1920)
    private let white = TextInk(red: 1, green: 1, blue: 1, alpha: 1)

    private func width(_ word: String, file: String, points: Double) throws -> Double {
        let provider = try XCTUnwrap(CGDataProvider(url: font(file) as CFURL))
        let graphics = try XCTUnwrap(CGFont(provider))
        return AuthoredTextFit.width(word, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): NativeFontIdentity.font(graphics, size: points, variations: [:]),
            NSAttributedString.Key(kCTKernAttributeName as String): 0.0])
    }

    private func layer(_ words: [String], file: String, size: Double, box: Double) throws -> PortableTextLayer {
        let style = AuthoredTextLayout.Style(fontAssetID: "font", size: size, widthFraction: box, color: white)
        let layers = try AuthoredTextLayout.compileSingleWords(id: "cue", text: words.joined(separator: " "), start: 0, end: 3,
            starts: words.indices.map { Double($0) * 0.5 }, highlight: white, style: style, fontURL: font(file), canvas: canvas)
        XCTAssertEqual(layers.count, 1)
        return try XCTUnwrap(layers.first)
    }

    /// The report: every font, size (the slider today goes to 160; KRI-1779 may go further) and box width keeps the
    /// cue one word at a time. Only the word wider than the box shrinks, to the largest size that fits it; the words
    /// around it draw exactly as they would without it.
    func testAWordWiderThanTheBoxIsFittedAloneAndTheCueStaysOneWordAtATime() throws {
        let words = ["a", "unbelievable", "it"]
        for file in ["Anybody-ExpandedExtraBold.ttf", "TikTokSans-Regular.ttf", "Inter-Bold.ttf"] {
            for box in [0.5, 0.7, 0.9] {
                for size in stride(from: 36.0, through: 300, by: 12) {
                    let label = "\(file) \(size) box \(box)"
                    let cue = try layer(words, file: file, size: size, box: box)
                    XCTAssertEqual(cue.karaoke?.singleWord, true, label)
                    XCTAssertEqual(cue.runs.map(\.text), words, label)
                    let alone = try layer(["a", "it"], file: file, size: size, box: box)
                    XCTAssertEqual(cue.runs[0], alone.runs[0], label)
                    XCTAssertEqual(cue.runs[2], alone.runs[1], label)
                    let room = Double(canvas.width) * box
                    let wide = cue.runs[1]
                    if try width("unbelievable", file: file, points: size) <= room {
                        XCTAssertEqual(wide.fontSize, size, label)
                        continue
                    }
                    var largest = 24.0
                    for points in stride(from: 24.0, to: size, by: 1) {
                        if try width("unbelievable", file: file, points: points) <= room { largest = points }
                    }
                    XCTAssertEqual(wide.fontSize, largest, "the largest size that fits: \(label)")
                    let drawn = try width("unbelievable", file: file, points: wide.fontSize)
                    XCTAssertEqual(wide.x + drawn / 2, cue.anchorX, accuracy: 1, "on the caption anchor: \(label)")
                }
            }
        }
    }

    /// The editor preview picks the size the saved video (cloud recipe) draws, to the pixel.
    func testWordSizesMatchTheCloudParityFixture() throws {
        let url = repo.appendingPathComponent("src/apps/api/tests/fixtures/kri1777_single_word_fit.json")
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        XCTAssertEqual(fixture.canvas, [canvas.width, canvas.height])
        for item in fixture.cases {
            let label = "\(item.font_file) \(item.size_px) box \(item.max_width_frac)"
            let cue = try layer(fixture.words, file: item.font_file, size: item.size_px, box: item.max_width_frac)
            XCTAssertEqual(cue.runs.map(\.text), fixture.words, label)
            for (run, expected) in zip(cue.runs, item.font_sizes) {
                XCTAssertEqual(run.fontSize, expected, "\(run.text): \(label)")
            }
        }
    }

    /// A token too wide even at the floor stays whole at 24 px and the cue stays one word at a time.
    func testATokenTooWideEvenAtTheFloorStaysWhole() throws {
        let url = "https://example.com/" + String(repeating: "a-very-long-path-segment/", count: 12)
        let cue = try layer(["see", url, "now"], file: "Anybody-ExpandedExtraBold.ttf", size: 120, box: 0.9)
        XCTAssertEqual(cue.karaoke?.singleWord, true)
        XCTAssertEqual(cue.runs.map(\.text), ["see", url, "now"])
        XCTAssertEqual(cue.runs.map(\.fontSize), [120, 24, 120])
    }
}
#endif
