import XCTest
@testable import Kria

/// KRI-1768. Ways the guide can go wrong, listed before the guide changed:
/// 1. A number drifts from what the apps covered on real phones, so the guide either hides space that was
///    clear or calls covered space safe.
/// 2. The right-hand button column shows in the drawing but not in the warning, or the reverse.
/// 3. A box wholly above the button column is flagged at the column's edge, or one reaching into it is not.
/// 4. Touching an edge counts as covered.
/// 5. Rotation or scale carries the footprint into the column while its centre stays clear, and is missed.
/// 6. The fractions are read in points, so a smaller preview warns in different places.
final class NativePreviewDangerZoneTests: XCTestCase {
    private let canvas = CGSize(width: 1000, height: 2000)

    /// Measured on 2026-12-08 with the 1080x1920 grid post, in video fractions: organic playback of Instagram
    /// Reels on an iPhone 14 and TikTok on an iPhone 15, one-line description each (both crop 4.3% off each
    /// side), and Instagram's share preview on an iPhone 13 Pro (3.0% off each side).
    private static let coveredOnDecember8: [(String, CGRect)] = [
        ("screen crop, left", CGRect(x: 0, y: 0, width: 0.043, height: 1)),
        ("screen crop, right", CGRect(x: 0.957, y: 0, width: 0.043, height: 1)),
        ("TikTok search bar", CGRect(x: 0, y: 0, width: 1, height: 0.127)),
        ("Reels header", CGRect(x: 0, y: 0, width: 1, height: 0.108)),
        ("TikTok buttons", CGRect(x: 0.835, y: 0.517, width: 0.165, height: 0.483)),
        ("Reels buttons", CGRect(x: 0.857, y: 0.632, width: 0.143, height: 0.368)),
        ("TikTok name and description", CGRect(x: 0, y: 0.931, width: 0.835, height: 0.069)),
        ("Reels name, sound and description", CGRect(x: 0, y: 0.888, width: 0.857, height: 0.112)),
        ("Instagram preview header, iPhone 13 Pro", CGRect(x: 0, y: 0, width: 1, height: 0.122)),
        ("Instagram preview buttons, iPhone 13 Pro", CGRect(x: 0.862, y: 0.623, width: 0.138, height: 0.377)),
        ("Instagram preview name, sound and caption, iPhone 13 Pro", CGRect(x: 0, y: 0.891, width: 0.862, height: 0.109)),
    ]

    func testGuideKeepsClearOfWhatTheAppsCovered() {
        let unit = CGSize(width: 1, height: 1)
        let safe = NativePreviewDangerZones.safeRect(in: unit)
        let column = NativePreviewDangerZones.buttonColumn(in: unit).insetBy(dx: -1e-9, dy: -1e-9)
        for (name, covered) in Self.coveredOnDecember8 {
            let shared = covered.intersection(safe)
            XCTAssertTrue(shared.isNull || shared.isEmpty || column.contains(shared), "\(name) reaches into the guide")
        }
    }

    func testGuideIsEmirsBoxWithInstagramsNameLineCleared() {
        func assertRect(_ rect: CGRect, _ expected: CGRect, _ name: String) {
            for (value, want) in [(rect.minX, expected.minX), (rect.minY, expected.minY), (rect.maxX, expected.maxX), (rect.maxY, expected.maxY)] {
                XCTAssertEqual(value, want, accuracy: 1e-6, name)
            }
        }
        // Top 15%, left and right 10%, bottom 12% (Emir drew 10%; the Reels name line starts 11.2% up).
        assertRect(NativePreviewDangerZones.safeRect(in: canvas), CGRect(x: 100, y: 300, width: 800, height: 1460), "safe area")
        // From 48% down, the right edge steps in to 20% for both apps' like/comment/share buttons.
        assertRect(NativePreviewDangerZones.buttonColumn(in: canvas), CGRect(x: 800, y: 960, width: 100, height: 800), "button column")
    }

    func testEachEdgeUsesTheWholeFootprintAndContactIsSafe() {
        let above = CGRect(x: 100, y: 300, width: 800, height: 660)
        let beside = CGRect(x: 100, y: 960, width: 700, height: 800)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: above, rotation: 0, canvas: canvas), [])
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: beside, rotation: 0, canvas: canvas), [])
        let cases: [(CGRect, NativePreviewDangerZones.Edge)] = [
            (CGRect(x: 400, y: 290, width: 100, height: 100), .top),
            (CGRect(x: 400, y: 1700, width: 100, height: 100), .bottom),
            (CGRect(x: 90, y: 600, width: 100, height: 100), .left),
            (CGRect(x: 810, y: 600, width: 100, height: 100), .right),
            (CGRect(x: 710, y: 1200, width: 100, height: 100), .right),
            (CGRect(x: 710, y: 900, width: 100, height: 100), .right),
        ]
        for (frame, edge) in cases {
            XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: frame, rotation: 0, canvas: canvas), [edge], "\(frame)")
        }
        let restingOnTheColumn = CGRect(x: 710, y: 860, width: 190, height: 100)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: restingOnTheColumn, rotation: 0, canvas: canvas), [])
    }

    func testRotationAndScaleWarnBeforeTheCenterLeavesSafeArea() {
        let frame = CGRect(x: 500, y: 320, width: 200, height: 80)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: frame, rotation: 0, canvas: canvas), [])
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: frame, rotation: 90, canvas: canvas), [.top])
        let footprint = NativePreviewFootprint(frame: frame, rotation: 0, canvas: canvas)
            .transformed(scale: 2, rotation: 0, translation: .zero)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: footprint.frame(in: canvas), rotation: footprint.rotation, canvas: canvas), [.top])

        let besideTheStep = CGRect(x: 720, y: 860, width: 180, height: 60)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: besideTheStep, rotation: 0, canvas: canvas), [])
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: besideTheStep, rotation: 90, canvas: canvas), [.right])
        let grown = NativePreviewFootprint(frame: besideTheStep, rotation: 0, canvas: canvas)
            .transformed(scale: 1.2, rotation: 0, translation: .zero)
        XCTAssertEqual(NativePreviewDangerZones.overlaps(frame: grown.frame(in: canvas), rotation: grown.rotation, canvas: canvas), [.right])
    }

    func testLiveMediaTranslationDoesNotDependOnRebuiltPreviewAndScalesWithCanvas() {
        let baseline = NativePreviewFootprint(frame: CGRect(x: 400, y: 600, width: 200, height: 200), rotation: 0, canvas: canvas)
        let moved = baseline.transformed(scale: 1, rotation: 0, translation: CGPoint(x: 0.4, y: 0))
        let lowered = baseline.transformed(scale: 1, rotation: 0, translation: CGPoint(x: 0.25, y: 0.3))
        let raised = baseline.transformed(scale: 1, rotation: 0, translation: CGPoint(x: 0.29, y: -0.1))
        for size in [canvas, CGSize(width: 250, height: 500), CGSize(width: 190, height: 338)] {
            func edges(_ footprint: NativePreviewFootprint) -> Set<NativePreviewDangerZones.Edge> {
                NativePreviewDangerZones.overlaps(frame: footprint.frame(in: size), rotation: footprint.rotation, canvas: size)
            }
            XCTAssertEqual(edges(moved), [.right], "\(size)")
            XCTAssertEqual(edges(baseline), [], "\(size)")
            XCTAssertEqual(edges(lowered), [.right], "x 0.65-0.85 beside the buttons at \(size)")
            XCTAssertEqual(edges(raised), [], "x 0.69-0.89 above the buttons at \(size)")
        }
    }
}
