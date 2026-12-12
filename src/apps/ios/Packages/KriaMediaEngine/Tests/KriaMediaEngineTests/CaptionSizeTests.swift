import XCTest
@testable import KriaMediaEngine

/// KRI-1779: the caption size slider reaches `EditorLimits.captionSizePx.upperBound`. Ways its track could go wrong,
/// written before `CaptionSize`:
/// 1. wrong ends: the far left is not the smallest size or the far right not the largest;
/// 2. a saved whole-pixel size does not come back from its own track position (78 opens as 77), so a creator who
///    only touches the slider sees a different number;
/// 3. the track runs backwards somewhere or skips a size, so a size cannot be picked;
/// 4. the sizes the slider offered before take less than three quarters of the track, so the usual sizes get hard
///    to pick;
/// 5. a size from a setter, pinch or bad input escapes the range or keeps a fraction.
final class CaptionSizeTests: XCTestCase {
    private let sizes = EditorLimits.captionSizePx
    private let earlierTop = EditorLimits.captionSizeEarlierMaxPx

    func testTheTopIsAMeaningfulStepPastTheEarlierOne() {
        XCTAssertEqual(sizes, 36...240)
        XCTAssertEqual(earlierTop, 160)
        XCTAssertGreaterThanOrEqual(sizes.upperBound, 1.5 * earlierTop)
    }

    func testTheTrackEndsAtTheSmallestAndLargestSizes() {
        XCTAssertEqual(CaptionSize.size(atSliderPosition: 0), sizes.lowerBound)
        XCTAssertEqual(CaptionSize.size(atSliderPosition: 1), sizes.upperBound)
        XCTAssertEqual(CaptionSize.sliderPosition(of: sizes.lowerBound), 0)
        XCTAssertEqual(CaptionSize.sliderPosition(of: sizes.upperBound), 1)
    }

    func testEveryWholeSizeComesBackFromItsOwnPosition() {
        for size in stride(from: sizes.lowerBound, through: sizes.upperBound, by: 1) {
            XCTAssertEqual(CaptionSize.size(atSliderPosition: CaptionSize.sliderPosition(of: size)), size)
        }
    }

    func testTheTrackNeverRunsBackwardsAndReachesEverySize() {
        var reached = Set<Double>()
        var previous = -Double.infinity
        for step in 0...100_000 {
            let size = CaptionSize.size(atSliderPosition: Double(step) / 100_000)
            XCTAssertGreaterThanOrEqual(size, previous)
            previous = size
            reached.insert(size)
        }
        XCTAssertEqual(reached, Set(stride(from: sizes.lowerBound, through: sizes.upperBound, by: 1)))
    }

    func testTheEarlierSizesKeepThreeQuartersOfTheTrack() {
        XCTAssertEqual(CaptionSize.sliderPosition(of: earlierTop), 0.75, accuracy: 1e-12)
        XCTAssertEqual(CaptionSize.size(atSliderPosition: 0.75), earlierTop)
    }

    func testOutOfRangeAndFractionalSizesLandOnAWholeSizeInRange() {
        XCTAssertEqual(CaptionSize.clamped(999), sizes.upperBound)
        XCTAssertEqual(CaptionSize.clamped(200), 200)
        XCTAssertEqual(CaptionSize.clamped(10), sizes.lowerBound)
        XCTAssertEqual(CaptionSize.clamped(77.6), 78)
        XCTAssertEqual(CaptionSize.size(atSliderPosition: -1), sizes.lowerBound)
        XCTAssertEqual(CaptionSize.size(atSliderPosition: 2), sizes.upperBound)
        XCTAssertEqual(CaptionSize.size(atSliderPosition: .nan), sizes.lowerBound)
        XCTAssertEqual(CaptionSize.sliderPosition(of: 999), 1)
        XCTAssertEqual(CaptionSize.sliderPosition(of: .nan), 0)
    }
}
