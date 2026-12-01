import XCTest
@testable import KriaMediaEngine

/// KRI-1702: Pop In is retired for text and captions. An old recipe or saved edit that still says pop
/// must draw exactly as Fade In, in the preview and the export, which share this sampling.
///
/// Failure modes, written before the code: a retired value keeps its own curve (overshoot, min scale) in
/// one of the sampling paths; the legacy path is fixed but the authored-motion path is not; the settle
/// duration of a retired effect still follows the old 0.25 s pop; the media-overlay pop is dragged along.
final class RetiredPopTextTests: XCTestCase {
    private let times = [0.0, 0.03, 0.12, 0.2, 0.4, 0.9, 1.9]
    private let motion: TextMotionParameters = {
        let json = #"{"speed":1,"intensity":1,"easing":"ease-out-cubic","staggerMs":0,"order":"forward","direction":"none","travelPx":0,"overshoot":0.15,"blurPx":0,"cursorStyle":"none","cursorBlinkMs":500,"holdS":0,"exitS":0,"revealRampMs":120}"#
        return try! JSONDecoder().decode(TextMotionParameters.self, from: Data(json.utf8))
    }()

    func testEveryRetiredEffectSamplesAsFadeIn() throws {
        for duration in [2.0, 0.3] {
            for time in times where time < duration {
                for params in [nil, motion] {
                    let fade = try TextTransformTiming.sample(effect: .fadeIn, text: "hi", localTime: time, duration: duration, motion: params)
                    for retired in [PortableTextEffect.popIn, .captionPop] {
                        let sample = try TextTransformTiming.sample(effect: retired, text: "hi", localTime: time, duration: duration, motion: params)
                        XCTAssertEqual(sample, fade, "\(retired) at \(time)s of \(duration)s, motion \(params == nil ? "off" : "on")")
                        XCTAssertEqual(sample.scale, 1, "no scale overshoot or settle remains")
                    }
                }
            }
        }
    }

    func testARetiredEffectCanonicalizesAndOthersDoNot() {
        XCTAssertEqual(PortableTextEffect.popIn.canonical, .fadeIn)
        XCTAssertEqual(PortableTextEffect.captionPop.canonical, .fadeIn)
        for effect in PortableTextEffect.allCases where effect != .popIn && effect != .captionPop {
            XCTAssertEqual(effect.canonical, effect)
        }
    }

    func testARetiredEffectSettlesLikeFadeIn() throws {
        for retired in [PortableTextEffect.popIn, .captionPop] {
            XCTAssertEqual(try TextMotionTiming.settleDuration(effect: retired, text: "hi", motion: motion),
                           try TextMotionTiming.settleDuration(effect: .fadeIn, text: "hi", motion: motion))
            XCTAssertEqual(try TextMotionTiming.authoredTime(effect: retired, text: "hi", localTime: 0.2, motion: motion),
                           try TextMotionTiming.authoredTime(effect: .fadeIn, text: "hi", localTime: 0.2, motion: motion))
        }
    }

    func testAPopEdgeSamplesAsFadeOnEntranceExitAndWithALoop() throws {
        for speed in [0.5, 1, 2.5] {
            for loop in [TextAnimationPhases.Loop.none, .pulse, .bounce] {
                let pop = TextAnimationPhases(entrance: .pop, exit: .pop, loop: loop, speed: speed)
                let fade = TextAnimationPhases(entrance: .fade, exit: .fade, loop: loop, speed: speed)
                for duration in [2.0, 0.3] {
                    for time in stride(from: 0.0, to: duration, by: duration / 13) {
                        XCTAssertEqual(try pop.sample(time: time, duration: duration), try fade.sample(time: time, duration: duration),
                                       "speed \(speed) loop \(loop) at \(time)s of \(duration)s")
                    }
                }
            }
        }
    }

    func testPopStillDecodesSoOldRecipesAndSavesOpen() throws {
        let phases = try JSONDecoder().decode(TextAnimationPhases.self, from: Data(#"{"entrance":"pop","exit":"pop"}"#.utf8))
        XCTAssertEqual(phases.entrance, .pop)
        XCTAssertEqual(TextAnimationPhases.Edge.pop.canonical, .fade)
        XCTAssertEqual(TextAnimationPhases.Edge.fade.canonical, .fade)
        XCTAssertFalse(TextAnimationPhases.Edge.offered.contains(.pop))
        XCTAssertEqual(Set(TextAnimationPhases.Edge.offered), Set(TextAnimationPhases.Edge.allCases).subtracting([.pop]))
    }

    func testMediaOverlayPopStillScales() throws {
        let style = VisualEditorStyle(animation: .init(entrance: .pop))
        XCTAssertEqual(try style.sample(time: 0, duration: 2).scale, 0.7, accuracy: 1e-9)
    }
}
