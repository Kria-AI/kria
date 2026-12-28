import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)

/// KRI-1778: an automatic Talking caption is shown one row at a time at the creator's size, split the same way in the
/// editor preview (this engine's `CaptionLineFit`, measured with CoreText) and the saved video (the server's
/// `phone_captions.single_line_pieces`, measured with Skia). `src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json`
/// holds the server's pieces for English and Turkish lines, short and long words, an unbreakable token, four fonts,
/// sizes 78-160 and box widths from a narrow 400 px to a landscape 1628 px; it is regenerated and drift-checked by the
/// API's `tests/pipeline/test_caption_single_line_fit.py`.
///
/// Ways this can fail, written before the code:
/// 1. a piece measured to fit is still wrapped onto a second row by the layout;
/// 2. pieces are grouped at another size than the one drawn (the old 44 px floor), so a line is shrunk;
/// 3. a piece of two or more words, or a word that fits, is drawn below the chosen size;
/// 4. a word is dropped, repeated or reordered, or a grapheme cluster is split;
/// 5. an unusually long word shrinks its neighbours or drops below 24 px;
/// 6. the preview's CoreText widths split a line where the server's Skia widths do not.
final class CaptionLineFitTests: XCTestCase {
    private struct Piece: Decodable, Equatable {
        let text: String
        let size_px: Double
        let start: [Double]
        let end: [Double]
    }
    private struct Case: Decodable {
        let name: String
        let font_file: String
        let size_px: Double
        let limit_px: Double
        let text: String
        let pieces: [Piece]
    }
    private struct Fixture: Decodable { let minimum_size_px: Double; let pieces: [Case] }

    private var repo: URL {
        let root = #filePath.range(of: "/src/apps/ios/")!
        return URL(fileURLWithPath: String(#filePath[..<root.lowerBound]))
    }

    private func fixture() throws -> Fixture {
        let url = repo.appendingPathComponent("src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json")
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private let white = TextInk(red: 1, green: 1, blue: 1, alpha: 1)

    private func width(font: URL) -> (String, Double) throws -> Double {
        let style = AuthoredTextLayout.Style(fontAssetID: "font", color: white)
        return { text, size in try AuthoredTextLayout.lineWidth(text, style: style, fontURL: font, size: size) }
    }

    private func font(_ item: Case) -> URL {
        repo.appendingPathComponent("src/apps/api/assets/fonts/\(item.font_file)")
    }

    private func pieces(_ item: Case) throws -> [CaptionLineFit.Piece] {
        try CaptionLineFit.pieces(words: item.text.split(whereSeparator: \.isWhitespace).map(String.init),
                                  size: item.size_px, limit: item.limit_px, width: width(font: font(item)))
    }

    /// What is wrong with `pieces` as the one-row display of `item` (empty: nothing).
    private func defects(_ item: Case, _ pieces: [(text: String, size: Double)]) throws -> [String] {
        let width = width(font: font(item))
        var found: [String] = []
        if pieces.map(\.text).joined(separator: " ").split(separator: " ") != item.text.split(separator: " ")
            && pieces.map(\.text).joined().filter({ !$0.isWhitespace }) != item.text.filter({ !$0.isWhitespace }) {
            found.append("words changed")
        }
        for piece in pieces {
            if try width(piece.text, piece.size) > item.limit_px + 0.01 { found.append("wider than the box: \(piece.text)") }
            let aloneTooWide = try !piece.text.contains(" ") && width(piece.text, item.size_px) > item.limit_px
            if !aloneTooWide && piece.size != item.size_px { found.append("drawn below the chosen size: \(piece.text)") }
            if piece.size < min(item.size_px, CaptionLineFit.minimumSize) { found.append("below 24 px: \(piece.text)") }
        }
        return found
    }

    func testThePreviewSplitsEveryLineAsTheSavedVideoDoes() throws {
        let fixture = try fixture()
        XCTAssertEqual(CaptionLineFit.minimumSize, fixture.minimum_size_px)
        XCTAssertGreaterThanOrEqual(fixture.pieces.count, 10)
        for item in fixture.pieces {
            let mine = try pieces(item).map {
                Piece(text: $0.text, size_px: $0.size, start: [Double($0.start.word), $0.start.share], end: [Double($0.end.word), $0.end.share])
            }
            XCTAssertEqual(mine.map(\.text), item.pieces.map(\.text), item.name)
            XCTAssertEqual(mine.map(\.size_px), item.pieces.map(\.size_px), item.name)
            for (a, b) in zip(mine, item.pieces) {
                XCTAssertEqual(a.start[0], b.start[0], item.name); XCTAssertEqual(a.start[1], b.start[1], accuracy: 1e-9, item.name)
                XCTAssertEqual(a.end[0], b.end[0], item.name); XCTAssertEqual(a.end[1], b.end[1], accuracy: 1e-9, item.name)
            }
            XCTAssertEqual(try defects(item, mine.map { ($0.text, $0.size_px) }), [], item.name)
        }
    }

    /// KRI-1955: the captions of one sentence share a size, so both sides must end sentences at the same lines.
    func testSentencesEndWhereTheSavedVideoEndsThem() throws {
        let url = repo.appendingPathComponent("src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json")
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let ends = try XCTUnwrap(object["sentence_ends"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(ends.count, 13)
        for row in ends {
            let text = try XCTUnwrap(row["text"] as? String)
            XCTAssertEqual(CaptionLineFit.endsSentence(text), row["ends"] as? Bool, text)
        }
        let lines = ["O sezon", "çok var.", "Sonra", "ama", "ne?"]
        XCTAssertEqual(lines.indices.map { CaptionLineFit.sentence(containing: $0, in: lines) }, [0...1, 0...1, 2...4, 2...4, 2...4])
    }

    /// Failure mode 1: every piece the fit measured is laid out on exactly one row, in a box as wide as the fit's
    /// limit plus the outline (what `NativeEditorRenderCompiler.captionParts` gives the layout).
    func testEveryPieceLaysOutOnOneRow() throws {
        for item in try fixture().pieces {
            let canvas = Canvas(width: 1920, height: 1920)
            for piece in try pieces(item) {
                let style = AuthoredTextLayout.Style(fontAssetID: "font", size: piece.size,
                    widthFraction: max(0.2, (item.limit_px + 8) / Double(canvas.width)), color: white, strokeWidth: 4)
                let layer = try AuthoredTextLayout.compile(id: "c", text: piece.text, start: 0, end: 1, style: style,
                                                           fontURL: font(item), canvas: canvas)
                XCTAssertEqual(Set(layer.runs.map(\.baselineY)).count, 1, "\(item.name): \(piece.text)")
                XCTAssertEqual(layer.runs.map(\.text).joined(separator: " "), piece.text, item.name)
            }
        }
    }

    /// Negative control for failure modes 2 and 3: the rule before KRI-1778 grouped at min(size, 44 px) and shrank
    /// the whole cue to fit. On "İstanbul'daki yeni oyuncuyla ilgileniyor." at 120 px in the box beside the Kria
    /// mark it draws an ordinary piece below 120 px, which the check must reject; the new rule must pass it.
    func testTheOldShrinkingRuleIsRejected() throws {
        let item = try XCTUnwrap(try fixture().pieces.first { $0.name == "tr-120-mark" })
        let width = width(font: font(item))
        let words = item.text.split(separator: " ").map(String.init)
        var groups: [[String]] = [], current: [String] = []
        let floor = min(item.size_px, 44)
        if try width(item.text, floor) <= item.limit_px { groups = [words] } else {
            for word in words {
                if !current.isEmpty, try width((current + [word]).joined(separator: " "), floor) > item.limit_px {
                    groups.append(current); current = []
                }
                current.append(word)
            }
            groups.append(current)
        }
        var size = item.size_px
        var widest = try groups.map { try width($0.joined(separator: " "), size) }.max() ?? 0
        while size > 24 && widest > item.limit_px {
            size = max(24, min(size - 1, (size * item.limit_px / widest).rounded(.down)))
            widest = try groups.map { try width($0.joined(separator: " "), size) }.max() ?? 0
        }
        let old = groups.map { ($0.joined(separator: " "), size) }
        XCTAssertLessThan(size, item.size_px)
        XCTAssertTrue(try defects(item, old).contains { $0.hasPrefix("drawn below the chosen size") })
        XCTAssertTrue(try defects(item, [(item.text, item.size_px)]).contains { $0.hasPrefix("wider than the box") })
        XCTAssertEqual(try defects(item, try pieces(item).map { ($0.text, $0.size) }), [])
    }

    /// Failure modes 4 and 5: a split word keeps every grapheme cluster whole and shares that word out by letters.
    func testAnUnbreakableTokenSplitsBetweenClustersAtTheFloor() throws {
        let pieces = try CaptionLineFit.pieces(words: ["a", "👨‍👩‍👧‍👦👨‍👩‍👧‍👦👨‍👩‍👧‍👦👨‍👩‍👧‍👦", "b"], size: 60, limit: 30) { text, size in
            Double(text.count) * size * 0.5
        }
        XCTAssertEqual(pieces.map(\.text), ["a", "👨‍👩‍👧‍👦👨‍👩‍👧‍👦", "👨‍👩‍👧‍👦👨‍👩‍👧‍👦", "b"])
        XCTAssertEqual(pieces.map(\.size), [60, 24, 24, 60])
        XCTAssertEqual(pieces[1].start, .init(word: 1, share: 0))
        XCTAssertEqual(pieces[1].end, .init(word: 1, share: 0.5))
        XCTAssertEqual(pieces[2].end, .init(word: 2, share: 0))
        XCTAssertEqual(zip(pieces, pieces.dropFirst()).filter { $0.0.end != $0.1.start }.count, 0)
    }
}
#endif
