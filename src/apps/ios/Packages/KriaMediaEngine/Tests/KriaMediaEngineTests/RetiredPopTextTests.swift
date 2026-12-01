#if canImport(AVFoundation)
import CoreImage
#endif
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
        for duration in [2.0, 0.3, 0.24] {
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

    func testAShortCueFadesInOverHalfItsLengthOnBothSamplingPaths() throws {
        for params in [nil, motion] {
            let path = params == nil ? "legacy" : "authored motion"
            for (duration, ramp) in [(0.24, 0.12), (0.5, 0.25), (0.7, 0.35)] {
                let halfway = try TextTransformTiming.sample(effect: .fadeIn, text: "hi", localTime: ramp / 2, duration: duration, motion: params)
                XCTAssertEqual(halfway.alpha, 0.875, accuracy: 1e-9, "\(path) \(duration)s cue at \(ramp / 2)s")
                for time in [ramp, (ramp + duration) / 2, duration - 1.0 / 30] {
                    let sample = try TextTransformTiming.sample(effect: .fadeIn, text: "hi", localTime: time, duration: duration, motion: params)
                    XCTAssertEqual(sample.alpha, 1, accuracy: 1e-9, "\(path) \(duration)s cue is opaque by \(time)s")
                }
            }
        }
    }

    func testACueOfEightTenthsOrMoreKeepsTheFullFadeLength() throws {
        for params in [nil, motion] {
            for duration in [0.8, 2.0, 6.0] {
                let early = try TextTransformTiming.sample(effect: .fadeIn, text: "hi", localTime: 0.2, duration: duration, motion: params)
                XCTAssertEqual(early.alpha, 0.875, accuracy: 1e-12, "\(duration)s cue, motion \(params == nil ? "off" : "on")")
                let late = try TextTransformTiming.sample(effect: .fadeIn, text: "hi", localTime: 0.39, duration: duration, motion: params)
                XCTAssertLessThan(late.alpha, 1, "\(duration)s cue still fades until 0.4 s")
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

#if canImport(AVFoundation)
    /// Preview and export both paint through `RecipeVideoCompositor.paintText`, so one old recipe layer (the way the
    /// server wrote it before KRI-1702) and the Fade In layer the editor now compiles must produce the same pixels.
    func testOldPopLayersPaintTheSameFramesAsFadeInAtCueStartPlusTenthsAndHalf() throws {
        let canvas = Canvas(width: 360, height: 640)
        let size = CGSize(width: 360, height: 640)
        let root = String(#filePath.prefix(upTo: #filePath.range(of: "/src/apps/ios/")!.lowerBound))
        let font = URL(fileURLWithPath: root).appendingPathComponent("src/apps/api/assets/fonts/Inter-Bold.ttf")
        let style = AuthoredTextLayout.Style(fontAssetID: "font", size: 36, color: TextInk(red: 1, green: 1, blue: 1, alpha: 1))
        let start = 1.0
        let background = CIImage(color: .black).cropped(to: CGRect(origin: .zero, size: size))
        func frame(_ layer: PortableTextLayer, at time: Double) throws -> [UInt8] {
            let text = try RecipeTextLayer.make(layer, assetURLs: ["font": font], canvas: size)
            var bytes = [UInt8](repeating: 0, count: 360 * 640 * 4)
            CIContext().render(try RecipeVideoCompositor.paintText([text], over: background, canvas: background.extent, time: time),
                toBitmap: &bytes, rowBytes: 360 * 4, bounds: CGRect(origin: .zero, size: size),
                format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
            return bytes
        }
        func legacy(_ effect: PortableTextLayer.Effect) throws -> PortableTextLayer {
            let layout = try AuthoredTextLayout.compile(id: "caption", text: "One more game", start: start, end: start + 3,
                style: style, fontURL: font, canvas: canvas)
            return PortableTextLayer(id: layout.id, start: layout.start, end: layout.end, anchorX: layout.anchorX,
                anchorY: layout.anchorY, rotationDegrees: 0, runs: layout.runs, effect: effect, background: layout.background)
        }
        func phased(_ edge: String) throws -> PortableTextLayer {
            try AuthoredTextLayout.compile(id: "caption", text: "One more game", start: start, end: start + 3, style: style, fontURL: font,
                canvas: canvas, phases: try JSONDecoder().decode(TextAnimationPhases.self, from: Data(#"{"entrance":"\#(edge)","exit":"\#(edge)"}"#.utf8)))
        }
        for offset in [0.1, 0.5] {
            let time = start + offset
            let fade = try frame(legacy(.fadeIn), at: time)
            XCTAssertGreaterThan(fade.enumerated().filter { $0.offset % 4 == 0 }.reduce(0) { $0 + Int($1.element) }, 0, "the caption is on screen at +\(offset)")
            for retired in [PortableTextLayer.Effect.popIn, .captionPop] {
                XCTAssertTrue(try frame(legacy(retired), at: time) == fade, "\(retired) at cue start +\(offset)s")
            }
            XCTAssertTrue(try frame(phased("pop"), at: time) == frame(phased("fade"), at: time), "pop edges at cue start +\(offset)s")
        }
        XCTAssertTrue(try frame(legacy(.fadeIn), at: start + 0.1) != frame(legacy(.fadeIn), at: start + 0.5), "the fade is still in progress at +0.1 s")
    }
#endif
}
