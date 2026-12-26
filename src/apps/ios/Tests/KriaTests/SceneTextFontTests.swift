import SwiftUI
import UIKit
import XCTest
@testable import Kria

/// KRI-1729 review: the scene prompt field is a UIKit text view, and it drew the prompt bolder than the card's SwiftUI
/// text of the same style. The field must draw what `.kriaType(type)` draws. Failure modes pinned here, written before
/// the fix:
///
/// - a weight the bundle has no face for (Inter ships 400, 500 and 700; `.button` asks for 600) resolving to a heavier
///   face in UIKit than in SwiftUI, so the prompt reads bold next to the Save and Cancel labels;
/// - the same mismatch only at one text size (the default or an accessibility size), because UIKit and SwiftUI scale the
///   face differently;
/// - the words field (`.body`) drifting the same way as the prompt field (`.button`);
/// - a fix that matches the weight but loses the body-style scaling, so the field stops growing with Dynamic Type.
///
/// The check draws one string both ways and compares what is on the pixels: the ink (summed alpha) and the inked width.
@MainActor
final class SceneTextFontTests: XCTestCase {
    private let sample = "Eleven dots move from a 4-4-2 to a 4-3-3."
    /// The text sizes compared: the default and the largest accessibility size the scene UI tests use.
    private let sizes: [(DynamicTypeSize, UIContentSizeCategory)] = [(.large, .large), (.accessibility5, .accessibilityExtraExtraExtraLarge)]

    private struct Ink: CustomStringConvertible {
        let total: Double
        let width: Int
        var description: String { "ink \(Int(total)) width \(width)" }
    }

    private func ink(_ image: CGImage) -> Ink {
        let width = image.width, height = image.height
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        let context = CGContext(data: &pixels, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        var total = 0.0, minX = width, maxX = -1
        for y in 0..<height {
            for x in 0..<width {
                let alpha = pixels[(y * width + x) * 4 + 3]
                total += Double(alpha) / 255
                if alpha > 25 { minX = min(minX, x); maxX = max(maxX, x) }
            }
        }
        return Ink(total: total, width: max(0, maxX - minX + 1))
    }

    private func swiftUI(_ type: KriaType, _ size: DynamicTypeSize) -> Ink {
        let renderer = ImageRenderer(content: Text(sample).kriaType(type).foregroundStyle(Color.black).fixedSize()
            .environment(\.dynamicTypeSize, size).environment(\.colorScheme, .light))
        renderer.scale = 2
        renderer.isOpaque = false
        return ink(renderer.cgImage!)
    }

    private func uiKit(_ font: UIFont) -> Ink {
        let text = NSAttributedString(string: sample, attributes: [.font: font, .foregroundColor: UIColor.black])
        let bounds = text.size()
        let format = UIGraphicsImageRendererFormat()
        format.scale = 2
        format.opaque = false
        let image = UIGraphicsImageRenderer(size: CGSize(width: ceil(bounds.width) + 2, height: ceil(bounds.height) + 2), format: format)
            .image { _ in text.draw(at: CGPoint(x: 1, y: 1)) }
        return ink(image.cgImage!)
    }

    private func field(_ type: KriaType, _ category: UIContentSizeCategory) -> UIFont {
        SceneFieldFont.font(type, compatibleWith: UITraitCollection(preferredContentSizeCategory: category))
    }

    private func assertSameDrawing(_ type: KriaType, file: StaticString = #filePath, line: UInt = #line) {
        for (size, category) in sizes {
            let expected = swiftUI(type, size), actual = uiKit(field(type, category))
            XCTAssertEqual(actual.total / expected.total, 1, accuracy: 0.04,
                           "\(type) at \(size): the field draws \(actual), SwiftUI \(expected)", file: file, line: line)
            XCTAssertEqual(Double(actual.width) / Double(expected.width), 1, accuracy: 0.02,
                           "\(type) at \(size): the field draws \(actual), SwiftUI \(expected)", file: file, line: line)
        }
    }

    func testThePromptFieldDrawsAtTheWeightAndWidthOfItsButtonText() {
        assertSameDrawing(.button)
    }

    func testTheWordsFieldDrawsAtTheWeightAndWidthOfItsBodyText() {
        assertSameDrawing(.body)
    }

    func testTheFieldStillGrowsWithTheTextSize() {
        for type in [KriaType.button, .body] {
            XCTAssertGreaterThan(field(type, .accessibilityExtraExtraExtraLarge).pointSize, field(type, .large).pointSize * 2,
                                 "\(type) scales like body text")
        }
    }
}
