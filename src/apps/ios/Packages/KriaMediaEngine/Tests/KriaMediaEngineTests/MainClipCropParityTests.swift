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
}
#endif
