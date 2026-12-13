import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)
@preconcurrency import AVFoundation

/// KRI-1789: a crop on one main-track clip, in the live preview and in the production export.
///
/// Ways it can fail, each asserted for an upright landscape source and a portrait source stored sideways:
/// the preview crops and the export does not (or the reverse); the crop shows a different part of a sideways-stored
/// picture than the creator framed upright; it leaks onto the next clip or onto a later placement of the same source;
/// it moves the cut or changes the length; it changes the clip's sound.
///
/// An extension of `SplitScreenMediaParityTests` for its preview/export pixel and audio helpers.
extension SplitScreenMediaParityTests {
    @MainActor func testMainClipCropShowsOnlyItsRegionInPreviewAndExport() async throws {
        let directory = try artifacts()
        // Landscape stored upright: magenta | red | green bands; the crop frames the green band.
        let landscape = try await SolidVideoFixture.make(directory: directory, name: "landscape", color: color(1, 0, 1), seconds: 3,
            size: (160, 96), audioFrequency: 431, framePaint: { context, _ in
                context.setFillColor(self.color(1, 0, 0)); context.fill(CGRect(x: 53, y: 0, width: 54, height: 96))
                context.setFillColor(self.color(0, 1, 0)); context.fill(CGRect(x: 107, y: 0, width: 53, height: 96))
            })
        // Portrait stored sideways (a phone's portrait clip): red | green halves become the upright top and bottom.
        let sideways = try await SolidVideoFixture.make(directory: directory, name: "sideways", color: color(1, 0, 0), seconds: 3,
            size: (160, 96), audioFrequency: 431, framePaint: { context, _ in
                context.setFillColor(self.color(0, 1, 0)); context.fill(CGRect(x: 80, y: 0, width: 80, height: 96))
            }, preferredTransform: CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 96, ty: 0))
        let storedTracks = try await AVURLAsset(url: sideways).loadTracks(withMediaType: .video)
        let stored = try await XCTUnwrap(storedTracks.first).load(.preferredTransform)
        XCTAssertNotEqual(stored, .identity, "The portrait fixture must be stored turned")
        let neighbour = try await SolidVideoFixture.make(directory: directory, name: "neighbour", color: color(0, 0, 1), seconds: 3,
            audioFrequency: 997)

        for (name, subject, crop) in [("landscape", landscape, NormalizedSourceRect(x: 0.7, y: 0.05, width: 0.28, height: 0.9)),
                                      ("portrait", sideways, NormalizedSourceRect(x: 0.05, y: 0.05, width: 0.9, height: 0.4))] {
            let urls = ["subject": subject, "neighbour": neighbour]
            var recipe = try makeRecipe(urls, [[
                TimelineClip(id: "cropped", sourceAssetID: "subject", sourceDuration: 1, sourceCrop: crop),
                TimelineClip(id: "neighbour", sourceAssetID: "neighbour", sourceDuration: 1, timelineStart: 1),
                TimelineClip(id: "again", sourceAssetID: "subject", sourceStart: 1, sourceDuration: 1, timelineStart: 2),
            ]], end: 3)
            recipe.splitScreenSections = []
            try recipe.validate()
            let preview = try await AVPlayerPreviewComposer().makePreview(recipe: recipe, assetURLs: urls)
            let output = try await export(recipe, urls, directory, "main-clip-crop-\(name)")
            let duration = try await AVURLAsset(url: output).load(.duration).seconds
            XCTAssertEqual(duration, 3, accuracy: 0.05, "\(name): a crop never changes the length")

            for (surface, frames) in [("preview", generator(preview)), ("export", AVAssetImageGenerator(asset: AVURLAsset(url: output)))] {
                // The same source uncropped, later: what the crop must pick from.
                let expected: [Int]
                if name == "landscape" {
                    try await assertPixel(frames, time: 2.5, x: 48, y: 80, expected: [255, 0, 0])
                    expected = [0, 255, 0]
                } else {
                    let top = try await pixel(frames, time: 2.5, x: 48, y: 140).prefix(3).map(Int.init)
                    let bottom = try await pixel(frames, time: 2.5, x: 48, y: 20).prefix(3).map(Int.init)
                    XCTAssertGreaterThan(zip(top, bottom).map { abs($0 - $1) }.max() ?? 0, 150, "\(surface): the upright halves differ")
                    expected = top
                }
                for (x, y) in [(4, 4), (91, 4), (4, 155), (91, 155), (48, 80)] {
                    try await assertPixel(frames, time: 0.5, x: x, y: y, expected: expected)
                }
                // The uncropped blue neighbour (H.264 shifts pure blue's red channel by up to ~60).
                let next = try await pixel(frames, time: 1.5, x: 48, y: 80)
                XCTAssertTrue(next[2] > 200 && next[0] < 100 && next[1] < 100, "\(surface): the next clip is uncropped blue, got \(next)")
            }
            let pcm = try await decode(AVURLAsset(url: output), nil)
            let cropped = try amplitude(pcm, 0.4, 431), again = try amplitude(pcm, 2.4, 431)
            XCTAssertGreaterThan(cropped, 0.01, "\(name): the cropped clip keeps its sound")
            XCTAssertEqual(cropped, again, accuracy: 0.012, "\(name): a crop never changes the clip's level")
            XCTAssertGreaterThan(try amplitude(pcm, 1.4, 997), 0.01)
        }
    }

    /// Build 2219 (TestFlight, commit c8fbc7700) exporting after it cropped one main clip: the exact recipe the server
    /// answers its device-render read with, written by `tests/routes/test_kri1789_build_2219_crop_e2e.py` (which fails
    /// if this fixture drifts from what the server sends). Synthetic media stand in for the creator's two videos; the
    /// title's font is the server's own file. Build 2219's engine crop code is this branch's, and this test also runs
    /// against its sources for the rollout evidence.
    ///
    /// Ways it can fail: the engine cannot decode or validate the server's recipe; the preview or the export ignores the
    /// crop, crops a different region, or crops the next clip or the later placement of the same source; the length
    /// changes; the cropped clip loses its sound.
    @MainActor func testBuild2219ServerRecipeCropsOnlyThatClipInPreviewAndExport() async throws {
        let fixture = try XCTUnwrap(Bundle.module.url(forResource: "main-clip-crop-build-2219-recipe", withExtension: "json", subdirectory: "Fixtures"))
        let recipe = try RecipeJSON.decode(Data(contentsOf: fixture))
        try recipe.validate()
        XCTAssertEqual(TimelineMath.totalDuration(of: recipe), 9, accuracy: 0.001)
        let directory = try artifacts()
        // "old", upright portrait: magenta | green | red columns. The saved crop (x 0.3 to 0.8) frames the green.
        let old = try await SolidVideoFixture.make(directory: directory, name: "old", color: color(1, 0, 1), seconds: 12, audioFrequency: 431,
            framePaint: { context, _ in
                context.setFillColor(self.color(0, 1, 0)); context.fill(CGRect(x: 29, y: 0, width: 48, height: 160))
                context.setFillColor(self.color(1, 0, 0)); context.fill(CGRect(x: 77, y: 0, width: 19, height: 160))
            })
        let next = try await SolidVideoFixture.make(directory: directory, name: "v2", color: color(0, 0, 1), seconds: 20, audioFrequency: 997)
        let font = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("api/assets/fonts/PlayfairDisplay-Bold.ttf")
        XCTAssertTrue(FileManager.default.fileExists(atPath: font.path), font.path)
        let urls = ["old": old, "v2": next, "font-PlayfairDisplay-Bold.ttf": font]

        let preview = try await AVPlayerPreviewComposer().makePreview(recipe: recipe, assetURLs: urls)
        let output = try await export(recipe, urls, directory, "build-2219-main-clip-crop")
        let duration = try await AVURLAsset(url: output).load(.duration).seconds
        XCTAssertEqual(duration, 9, accuracy: 0.05, "a crop never changes the length")

        // Rows above and below the title (0-3 s, centred at y 864), at both sides of the 1080 x 1920 canvas.
        let points = [(60, 200), (1020, 200), (60, 1700), (1020, 1700)]
        for (surface, frames) in [("preview", generator(preview)), ("export", AVAssetImageGenerator(asset: AVURLAsset(url: output)))] {
            for (x, y) in points { try await assertPixel(frames, time: 1.5, x: x, y: y, expected: [0, 255, 0]) }
            let neighbour = try await pixel(frames, time: 4.5, x: 540, y: 200)
            XCTAssertTrue(neighbour[2] > 200 && neighbour[0] < 100 && neighbour[1] < 100, "\(surface): the next clip is uncropped blue, got \(neighbour)")
            // The same source later, uncropped: its magenta and red sides are back (H.264 lifts the tiny source's
            // magenta green channel to ~75).
            let left = try await pixel(frames, time: 7.5, x: 60, y: 200)
            XCTAssertTrue(left[0] > 180 && left[2] > 180 && left[1] < 120, "\(surface): the later placement shows its magenta side, got \(left)")
            try await assertPixel(frames, time: 7.5, x: 1020, y: 200, expected: [255, 0, 0])
        }
        let pcm = try await LevelTestMedia.decode(AVURLAsset(url: output), seconds: 9)
        let cropped = try LevelTestMedia.amplitude(pcm, 1.4, 431), again = try LevelTestMedia.amplitude(pcm, 7.4, 431)
        XCTAssertGreaterThan(cropped, 0.01, "the cropped clip keeps its sound")
        XCTAssertEqual(cropped, again, accuracy: 0.012, "a crop never changes the clip's level")
        XCTAssertGreaterThan(try LevelTestMedia.amplitude(pcm, 4.4, 997), 0.01)
    }
}
#endif
