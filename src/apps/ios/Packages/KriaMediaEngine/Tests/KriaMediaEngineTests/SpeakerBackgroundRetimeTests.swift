#if canImport(AVFoundation)
import Foundation
import XCTest
@preconcurrency import AVFoundation
import CoreImage
@testable import KriaMediaEngine

/// KRI-1767: a trim or move of a Talk-to-camera background bar patches the live composition instead of rebuilding it.
///
/// Failure modes, written before the change, each checked against a fresh build of the same recipe (the frames the
/// rebuild showed, and what export renders):
///  R1. a retimed photo bar still shows its old span, or the picture before or after it is stale;
///  R2. the span a bar gave up keeps the picture instead of her own take (the `own` row is not read), or a gap refills;
///  R3. a fill piece turned into bars (the first touch of `fill-0`) draws differently from the rebuilt fill;
///  R4. a bar whose photo or aim this composition never drew is drawn from another bar's pixels;
///  R5. a video bar that moves keeps its old samples (its track holds them only inside its span), or one taken away
///      keeps a track no instruction reads: both must still rebuild;
///  R6. a video bar next to a retimed photo bar loses its frames or plays the wrong part of its source;
///  R7. a second and third edit in a row read the bars of the first patch wrongly (index-named clip ids shift);
///  R8. a colour background's gap moves (only its layout rows change) and the gap shows the wrong picture;
///  R9. the export of the edited recipe disagrees with the patched preview in a gap or a bar.
final class SpeakerBackgroundRetimeTests: XCTestCase {
    private let canvas = Canvas(width: 120, height: 200)
    private let red = CGColor(red: 1, green: 0, blue: 0, alpha: 1)
    private let orange = CGColor(red: 1, green: 0.5, blue: 0, alpha: 1)
    private let times = [0.2, 0.5, 0.9, 1.2, 1.7, 2.3, 2.7, 3.1, 3.4, 3.8]
    private let corner = (0.06, 0.06)

    private struct Scene {
        var recipe: EditRecipe
        var urls: [String: URL]
    }

    /// 4 s of her take over a blue photo fill, a red photo bar (1.0 to 2.0 s) and an orange video bar (3.0 to 3.5 s), with a
    /// yellow pool photo pinned that no bar shows yet.
    @MainActor private func scene(_ directory: URL) async throws -> Scene {
        let speaker = try await writeSpeakerClip(directory: directory, size: (canvas.width, canvas.height), seconds: 4)
        let video = try await writeSpeakerTestVideo(directory: directory, name: "bar-video", size: (64, 64), seconds: 1) { [orange] context, _ in
            context.setFillColor(orange)
            context.fill(CGRect(x: 0, y: 0, width: 64, height: 64))
        }
        let built = try speakerRecipe(canvas: canvas, speaker: speaker, duration: 4,
                                      background: SpeakerTestBackground(url: try solidSpeakerTestImage(directory: directory)),
                                      visuals: ["visual-yellow": (try solidSpeakerTestImage(directory: directory, name: "yellow", color: CGColor(red: 1, green: 1, blue: 0, alpha: 1)), .image)],
                                      windows: [SpeakerTestWindow(url: try solidSpeakerTestImage(directory: directory, name: "red", color: red), start: 1, end: 2),
                                                SpeakerTestWindow(url: video, kind: .video, start: 3, end: 3.5)])
        return Scene(recipe: built.recipe, urls: built.urls)
    }

    private func photo(_ assetID: String, _ start: Double, _ end: Double, focus: SpeakerBackgroundFocus? = nil) -> SpeakerBackgroundWindow {
        SpeakerBackgroundWindow(assetID: assetID, mediaKind: .image, start: start, end: end, focus: focus)
    }

    private let videoBar = SpeakerBackgroundWindow(assetID: "visual-window-1", mediaKind: .video, start: 3, end: 3.5)

    /// `recipe` with the background's bars and rows replaced; the fill, the frame and the subject are kept.
    private func bars(_ recipe: EditRecipe, _ windows: [SpeakerBackgroundWindow]?, own: [(Double, Double)] = [],
                      fullScreen: [SpeakerFullScreenWindow]? = nil) throws -> EditRecipe {
        let layer = try XCTUnwrap(recipe.speakerBackground)
        var next = recipe
        next.speakerBackground = SpeakerBackgroundLayer(
            assetID: layer.assetID, mediaKind: layer.mediaKind, sourceStart: layer.sourceStart, loop: layer.loop,
            subjectTrackID: layer.subjectTrackID, windows: windows, speakerFrame: layer.speakerFrame, color: layer.color,
            fullScreenWindows: fullScreen, focus: layer.focus, subjectClipIDs: layer.subjectClipIDs,
            layoutWindows: own.isEmpty ? nil : own.map { SpeakerLayoutWindow(start: $0.0, end: $0.1, layout: .own) })
        try next.validate()
        return next
    }

    @MainActor private func frames(_ item: AVPlayerItem, at times: [Double]) async throws -> [SpeakerTestFrame] {
        let generator = AVAssetImageGenerator(asset: item.asset)
        generator.videoComposition = item.videoComposition
        generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
        var result: [SpeakerTestFrame] = []
        for seconds in times { result.append(try SpeakerTestFrame(try await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 600)).image)) }
        return result
    }

    /// The patched composition draws `recipe` exactly as a fresh build of it does, at every sampled time.
    @MainActor private func assertDrawsLikeAFreshBuild(_ live: LivePreviewComposition, _ recipe: EditRecipe, urls: [String: URL], _ label: String,
                                                       file: StaticString = #filePath, line: UInt = #line) async throws {
        let patched = try await frames(live.preview.playerItem, at: times)
        let fresh = try await frames(try await LivePreviewComposition(recipe: recipe, assetURLs: urls).preview.playerItem, at: times)
        for (index, seconds) in times.enumerated() {
            let difference = patched[index].difference(from: fresh[index], tolerance: 2)
            XCTAssertLessThanOrEqual(difference.maxDelta, 2, "\(label) at \(seconds) s: patched \(patched[index].rgb(fx: corner.0, fy: corner.1)), "
                + "fresh \(fresh[index].rgb(fx: corner.0, fy: corner.1))", file: file, line: line)
        }
    }

    private func outcome(_ plan: PreviewUpdatePlan) -> String {
        switch plan {
        case .instructions: return "instructions"
        case .rebuild(let reason): return "rebuild:\(reason.feature)"
        }
    }

    /// R1, R2, R3, R6, R7, R9: trims, a move, a fill turned into bars and a bar taken away, one after another on one
    /// live composition. Each stays on the same player item and draws what a rebuild of that recipe draws.
    @MainActor func testPhotoBarEditsPatchTheLiveCompositionAndDrawLikeARebuild() async throws {
        useSpeakerSegmenter(self, GreenPersonSegmenter())
        let directory = try speakerTestDirectory(self)
        let base = try await scene(directory)
        let live = try await LivePreviewComposition(recipe: base.recipe, assetURLs: base.urls)
        let item = live.preview.playerItem
        let fill = "visual-background", redPhoto = "visual-window-0"
        let edits: [(String, EditRecipe)] = [
            ("trailing edge out", try bars(base.recipe, [photo(redPhoto, 1, 2.6), videoBar])),
            ("moved earlier", try bars(base.recipe, [photo(redPhoto, 0.4, 2.0), videoBar])),
            // The first touch of the fill: its visible pieces become bars of the fill's photo, and the trimmed span shows her take.
            ("fill turned into bars, gap left", try bars(base.recipe, [photo(fill, 0, 0.5), photo(redPhoto, 0.5, 1.4), photo(fill, 2.0, 3.0), videoBar],
                                                         own: [(1.4, 2.0)])),
            ("red bar taken away", try bars(base.recipe, [photo(fill, 0, 0.5), photo(fill, 2.0, 3.0), videoBar], own: [(0.5, 2.0)])),
            ("full-screen ending", try bars(base.recipe, [photo(fill, 0, 0.5), photo(fill, 2.0, 3.0), videoBar], own: [(0.5, 2.0)],
                                            fullScreen: [SpeakerFullScreenWindow(start: 3.5, end: 4)])),
        ]
        for (label, next) in edits {
            XCTAssertEqual(outcome(live.update(recipe: next)), "instructions", label)
            XCTAssertTrue(live.preview.playerItem === item, "\(label): the same player item")
            try await assertDrawsLikeAFreshBuild(live, next, urls: base.urls, label)
        }
        // What each span shows after the last edit, in the patched preview and in the export of the same recipe.
        let final = try XCTUnwrap(edits.last?.1)
        let exported = try await exportSpeakerRecipe(final, urls: base.urls, directory: directory, name: "retimed")
        let expectations: [(Double, CGColor, String)] = [(0.2, SpeakerColor.background, "fill bar"), (1.2, SpeakerColor.room, "gap: her own take"),
                                                         (2.3, SpeakerColor.background, "fill bar"), (3.2, orange, "video bar"),
                                                         (3.8, SpeakerColor.room, "full-screen ending")]
        let preview = try await frames(item, at: expectations.map(\.0))
        for (index, (seconds, color, name)) in expectations.enumerated() {
            let file = try await fileFrame(exported, at: seconds)
            for (source, frame) in [("preview", preview[index]), ("export", file)] {
                // Her room (magenta) comes through the compositor as about (255, 73, 255) in preview and export alike.
                XCTAssertTrue(isColor(frame.rgb(fx: corner.0, fy: corner.1), color, tolerance: 80), "\(source) at \(seconds) s shows the \(name): \(frame.rgb(fx: corner.0, fy: corner.1))")
                XCTAssertTrue(isColor(frame.rgb(fx: 0.5, fy: 0.6), SpeakerColor.person), "\(source) at \(seconds) s keeps her")
            }
        }
    }

    /// R4, R5: a change the patch cannot draw from what the composition holds takes the full rebuild.
    @MainActor func testChangesThatNeedNewPicturesOrTracksStillRebuild() async throws {
        useSpeakerSegmenter(self, GreenPersonSegmenter())
        let directory = try speakerTestDirectory(self)
        let base = try await scene(directory)
        let live = try await LivePreviewComposition(recipe: base.recipe, assetURLs: base.urls)
        let rebuild = "rebuild:LivePreviewComposition-speaker-background"
        let redPhoto = "visual-window-0"
        let cases: [(String, EditRecipe)] = [
            ("video bar moved", try bars(base.recipe, [photo(redPhoto, 1, 2), SpeakerBackgroundWindow(assetID: "visual-window-1", mediaKind: .video, start: 3.2, end: 3.8)])),
            ("video bar trimmed", try bars(base.recipe, [photo(redPhoto, 1, 2), SpeakerBackgroundWindow(assetID: "visual-window-1", mediaKind: .video, start: 3, end: 3.9)])),
            ("video bar taken away", try bars(base.recipe, [photo(redPhoto, 1, 2)])),
            ("photo bar aimed", try bars(base.recipe, [photo(redPhoto, 1, 2, focus: SpeakerBackgroundFocus(x: 0, y: 0.5, zoom: 2)), videoBar])),
            ("a photo never drawn as a bar", try bars(base.recipe, [photo(redPhoto, 1, 2), photo("visual-yellow", 2.2, 2.8), videoBar])),
        ]
        for (label, next) in cases {
            XCTAssertEqual(outcome(live.update(recipe: next)), rebuild, label)
        }
        // A refused plan leaves the composition as built.
        XCTAssertEqual(live.recipe, base.recipe)
    }

    /// R8: a colour background's gap moved (only its `own` rows change) patches in place and draws like a rebuild.
    @MainActor func testAColourGapMovePatchesInPlace() async throws {
        useSpeakerSegmenter(self, GreenPersonSegmenter())
        let directory = try speakerTestDirectory(self)
        let speaker = try await writeSpeakerClip(directory: directory, size: (canvas.width, canvas.height), seconds: 4)
        let built = try speakerRecipe(canvas: canvas, speaker: speaker, duration: 4, background: nil, colorBackground: "#0000FF")
        let base = try bars(built.recipe, nil, own: [(1, 2)])
        let live = try await LivePreviewComposition(recipe: base, assetURLs: built.urls)
        for (label, own) in [("gap moved", [(1.5, 3.0)]), ("second gap", [(0.0, 0.6), (1.5, 3.0)])] as [(String, [(Double, Double)])] {
            let next = try bars(base, nil, own: own)
            XCTAssertEqual(outcome(live.update(recipe: next)), "instructions", label)
            try await assertDrawsLikeAFreshBuild(live, next, urls: built.urls, label)
        }
    }
}

/// Opt-in benchmark (`KRIA_BG_RETIME_BENCH=1 swift test --filter SpeakerBackgroundRetimeBenchmarkTests`): the time from a
/// released background-bar edit to its first composed frame, through the full rebuild every bar edit took before
/// KRI-1767 and through the in-place patch it takes now, on one Talk-to-camera scene: a 60 s take with 60 captions,
/// a 12 MP photo fill, three 12 MP photo bars, a video bar, a gap that shows her take, and the shipping branding.
/// Vision is the real segmenter. Prints `BENCH` lines with every sample, cold (first edit) apart from warm.
final class SpeakerBackgroundRetimeBenchmarkTests: XCTestCase {
    @MainActor func testBarEditToFirstFrame() async throws {
        guard ProcessInfo.processInfo.environment["KRIA_BG_RETIME_BENCH"] != nil else { throw XCTSkip("opt-in benchmark") }
        let directory = try speakerTestDirectory(self)
        let seconds = 60.0
        let canvas = Canvas(width: 1080, height: 1920)
        let speaker = try await writeSpeakerClip(directory: directory, size: (720, 1280), seconds: seconds)
        let video = try await writeSpeakerTestVideo(directory: directory, name: "bar-video", size: (1080, 1920), seconds: 5) { context, index in
            context.setFillColor(CGColor(red: 1, green: CGFloat(index % 30) / 60, blue: 0, alpha: 1))
            context.fill(CGRect(x: 0, y: 0, width: 1080, height: 1920))
        }
        func photo(_ name: String, _ hue: CGFloat) throws -> URL {
            try writeSpeakerTestImage(directory: directory, name: name, size: (4032, 3024)) { context in
                for row in 0..<24 {
                    context.setFillColor(CGColor(red: hue, green: CGFloat(row) / 24, blue: 1 - hue, alpha: 1))
                    context.fill(CGRect(x: 0, y: row * 126, width: 4032, height: 126))
                }
            }
        }
        let fillPhoto = try photo("fill", 0.1)
        let root = try XCTUnwrap(#filePath.range(of: "/src/apps/ios/"))
        let font = URL(fileURLWithPath: String(#filePath[..<root.lowerBound])).appendingPathComponent("src/apps/api/assets/fonts/Inter-Regular.ttf")
        let built = try speakerRecipe(canvas: canvas, speaker: speaker, duration: seconds,
                                      background: SpeakerTestBackground(url: fillPhoto),
                                      extraAssets: ["font": font],
                                      windows: [SpeakerTestWindow(url: try photo("a", 0.3), start: 6, end: 14),
                                                SpeakerTestWindow(url: try photo("b", 0.6), start: 20, end: 28),
                                                SpeakerTestWindow(url: video, kind: .video, start: 34, end: 39),
                                                SpeakerTestWindow(url: try photo("c", 0.9), start: 44, end: 52)])
        var recipe = built.recipe
        // The captions' font is a catalogue font, as the editor pins it.
        recipe.assetManifest = RenderAssetManifest(assets: try (recipe.assetManifest?.assets ?? []).map { reference in
            guard reference.id == "font", let fingerprint = recipe.assets.first(where: { $0.id == "font" })?.fingerprint else { return reference }
            return RenderAssetReference(id: "font", fingerprint: try RenderFingerprint(fingerprint), source: .library(catalog: .font, catalogID: "Inter-Regular.ttf", generation: fingerprint.hex))
        })
        let white = TextInk(red: 1, green: 1, blue: 1, alpha: 1), black = TextInk(red: 0, green: 0, blue: 0, alpha: 1)
        recipe.textLayers = (0..<60).map { index in
            PortableTextLayer(id: "caption-\(index)", start: Double(index), end: Double(index + 1), anchorX: 540, anchorY: 1500, rotationDegrees: 0,
                runs: [PositionedTextRun(text: "caption line number \(index)", fontAssetID: "font", fontSize: 64, x: 160, baselineY: 1500,
                                         letterSpacing: 0, shaped: true, fill: white, stroke: black, strokeWidth: 4)])
        }
        let layer = try XCTUnwrap(recipe.speakerBackground)
        let windows = try XCTUnwrap(layer.windows)
        // A gap that shows her take (14 to 20 s), as a trimmed bar leaves.
        func with(_ windows: [SpeakerBackgroundWindow], own: [(Double, Double)]) throws -> EditRecipe {
            var next = recipe
            next.speakerBackground = SpeakerBackgroundLayer(assetID: layer.assetID, mediaKind: layer.mediaKind, subjectTrackID: layer.subjectTrackID,
                windows: windows, layoutWindows: own.map { SpeakerLayoutWindow(start: $0.0, end: $0.1, layout: .own) })
            try next.validate()
            return next
        }
        func moved(_ index: Int, start: Double, end: Double) -> [SpeakerBackgroundWindow] {
            windows.enumerated().map { i, w in i == index ? SpeakerBackgroundWindow(assetID: w.assetID, mediaKind: w.mediaKind, start: start, end: end) : w }
        }
        recipe = try with(windows, own: [(14, 20)])
        try recipe.validate()
        // Twenty releases: a bar edge dragged out and back, a bar moved, alternating between the photo bars, each read at
        // the playhead it leaves (the edge it moved).
        var edits: [(recipe: EditRecipe, at: Double)] = []
        for step in 0..<20 {
            let out = step.isMultiple(of: 2)
            switch step % 3 {
            case 0: edits.append((try with(moved(0, start: 6, end: out ? 13.4 : 14), own: [(out ? 13.4 : 14, 20)]), out ? 13.3 : 13.9))
            case 1: edits.append((try with(moved(1, start: out ? 21 : 20, end: out ? 29 : 28), own: [(14, 20)]), out ? 21.1 : 20.1))
            default: edits.append((try with(moved(3, start: out ? 43 : 44, end: out ? 51 : 52), own: [(14, 20)]), out ? 43.1 : 44.1))
            }
        }
        func firstFrame(_ item: AVPlayerItem, at seconds: Double) async throws {
            let generator = AVAssetImageGenerator(asset: item.asset)
            generator.videoComposition = item.videoComposition
            generator.requestedTimeToleranceBefore = .zero; generator.requestedTimeToleranceAfter = .zero
            _ = try await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 600))
        }
        let urls = built.urls.merging(["font": font]) { $1 }
        // "frameOnly" draws the same frames with no edit at all: the floor both paths share (a fresh frame generator
        // decoding from the nearest key frame, the cut-out and the captions).
        for path in ["rebuild", "inPlace", "frameOnly"] {
            let live = try await LivePreviewComposition(recipe: recipe, assetURLs: urls, branding: .standard)
            try await firstFrame(live.preview.playerItem, at: 1)
            var samples: [Double] = []
            for edit in edits {
                let start = ContinuousClock.now
                switch path {
                case "rebuild":
                    let rebuilt = try await LivePreviewComposition(recipe: edit.recipe, assetURLs: urls, branding: .standard)
                    try await firstFrame(rebuilt.preview.playerItem, at: edit.at)
                case "inPlace":
                    guard case .instructions = live.update(recipe: edit.recipe, assetURLs: urls, branding: .standard) else {
                        return XCTFail("a photo bar edit must patch in place")
                    }
                    try await firstFrame(live.preview.playerItem, at: edit.at)
                default:
                    try await firstFrame(live.preview.playerItem, at: edit.at)
                }
                samples.append(start.duration(to: .now).benchMilliseconds)
            }
            let warm = samples.dropFirst().sorted()
            func percentile(_ p: Double) -> Int { Int(warm[min(warm.count - 1, Int((Double(warm.count) * p).rounded(.up)) - 1)]) }
            print("BENCH bar-edit-to-frame path=\(path) cold=\(Int(samples[0])) warmP50=\(percentile(0.5)) warmP95=\(percentile(0.95)) samples=\(samples.map { Int($0) })")
        }
        // The video bar still takes the rebuild; its time is unchanged by KRI-1767.
        let live = try await LivePreviewComposition(recipe: recipe, assetURLs: urls, branding: .standard)
        var videoSamples: [Double] = []
        for step in 0..<6 {
            // Never back to 39 s: `live` keeps the first recipe, so the original span would be no change at all.
            let next = try with(moved(2, start: 34, end: step.isMultiple(of: 2) ? 38.4 : 38.8), own: [(14, 20)])
            let start = ContinuousClock.now
            guard case .rebuild = live.update(recipe: next, assetURLs: urls, branding: .standard) else { return XCTFail("a video bar edit rebuilds") }
            let rebuilt = try await LivePreviewComposition(recipe: next, assetURLs: urls, branding: .standard)
            try await firstFrame(rebuilt.preview.playerItem, at: 38.3)
            videoSamples.append(start.duration(to: .now).benchMilliseconds)
        }
        print("BENCH video-bar-edit-to-frame path=rebuild samples=\(videoSamples.map { Int($0) })")
    }
}

private extension Duration {
    var benchMilliseconds: Double { Double(components.seconds) * 1000 + Double(components.attoseconds) / 1e15 }
}
#endif
