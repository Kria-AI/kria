import Foundation
import XCTest
@testable import KriaMediaEngine
#if canImport(AVFoundation)
@preconcurrency import AVFoundation
import CoreImage

/// Here and not in the package, because pull requests run only the app's tests.
/// The colours of one clip through the real compositor, preview and export (KRI-1828). The numbers in the names are those of
/// the failure list in `docs/pipelines/clip-grade.md`. The colours in and out are the API's own fixture.
final class ClipGradeCompositionTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Color: Decodable { let `in`: [Int]; let out: [Int] }
        struct Case: Decodable { let name: String; let grade: ClipGrade; let colors: [Color] }
        let cases: [Case]
    }

    private let hers = [40, 90, 160], generated = [200, 120, 40]

    private func fixture() throws -> [Fixture.Case] {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../../api/tests/fixtures/clip_grade_v1.json").standardizedFileURL
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url)).cases
    }

    private func picture(_ rgb: [Int], in directory: URL) throws -> URL {
        let url = directory.appendingPathComponent(rgb.map(String.init).joined(separator: "-") + ".png")
        let color = CIColor(red: CGFloat(rgb[0]) / 255, green: CGFloat(rgb[1]) / 255, blue: CGFloat(rgb[2]) / 255,
                            colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)!
        try CIContext().writePNGRepresentation(of: CIImage(color: color).cropped(to: CGRect(x: 0, y: 0, width: 90, height: 160)),
                                               to: url, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
        return url
    }

    /// Her clip for two seconds. In the first one the generated picture covers it, as an intro over the first clip does.
    private func covered(directory: URL, main: ClipGrade? = nil, cover: ClipGrade? = nil) throws -> (recipe: EditRecipe, urls: [String: URL]) {
        let urls = ["hers": try picture(hers, in: directory), "generated": try picture(generated, in: directory)]
        let assets = try urls.sorted { $0.key < $1.key }.map {
            MediaAsset(id: $0.key, relativePath: $0.key, fingerprint: try SHA256Fingerprinter().fingerprint(file: $0.value))
        }
        let references = try assets.map {
            RenderAssetReference(id: $0.id, fingerprint: try RenderFingerprint($0.fingerprint!), source: .original(mediaID: $0.id))
        }
        let recipe = EditRecipe(
            schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: Canvas(width: 90, height: 160), assets: assets,
            tracks: [
                TimelineTrack(id: "story", kind: .video, clips: [TimelineClip(id: "hers", sourceAssetID: "hers", sourceDuration: 2, grade: main)]),
                TimelineTrack(id: "editor-media", kind: .overlay, clips: [
                    TimelineClip(id: "cover", sourceAssetID: "generated", sourceDuration: 1, volume: 0,
                                 visualPlacement: VisualMediaPlacement(order: 1, windowStart: 0, windowEnd: 1), grade: cover),
                ]),
            ],
            assetManifest: RenderAssetManifest(assets: references))
        try recipe.validate()
        return (recipe, urls)
    }

    private func assertClose(_ actual: [Int], _ expected: [Int], within tolerance: Int = 3, _ message: String, line: UInt = #line) {
        XCTAssertLessThanOrEqual(zip(actual, expected).map { abs($0 - $1) }.max() ?? 0, tolerance, "\(message): \(actual) vs \(expected)", line: line)
    }

    /// The middle pixel as the compositor wrote it, or as `asset` holds it. An `AVAssetImageGenerator` would first turn the
    /// video's tone curve into sRGB, which moves the middle tones of every clip by about 11.
    @MainActor private func middle(of asset: AVAsset, composition: AVVideoComposition? = nil, at seconds: Double) async throws -> [Int] {
        let tracks = try await asset.loadTracks(withMediaType: .video), reader = try AVAssetReader(asset: asset)
        let settings: [String: any Sendable] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
        let output: AVAssetReaderOutput
        if let composition {
            let composed = AVAssetReaderVideoCompositionOutput(videoTracks: tracks, videoSettings: settings)
            composed.videoComposition = composition
            output = composed
        } else {
            output = AVAssetReaderTrackOutput(track: try XCTUnwrap(tracks.first), outputSettings: settings)
        }
        reader.add(output)
        reader.timeRange = CMTimeRange(start: CMTime(seconds: seconds, preferredTimescale: 600), duration: CMTime(seconds: 0.2, preferredTimescale: 600))
        XCTAssertTrue(reader.startReading(), "\(String(describing: reader.error))")
        let sample = try XCTUnwrap(output.copyNextSampleBuffer()), buffer = try XCTUnwrap(CMSampleBufferGetImageBuffer(sample))
        CVPixelBufferLockBaseAddress(buffer, .readOnly); defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        let base = try XCTUnwrap(CVPixelBufferGetBaseAddress(buffer)).assumingMemoryBound(to: UInt8.self)
        let pixel = CVPixelBufferGetHeight(buffer) / 2 * CVPixelBufferGetBytesPerRow(buffer) + CVPixelBufferGetWidth(buffer) / 2 * 4
        return [2, 1, 0].map { Int(base[pixel + $0]) }
    }

    @MainActor private func shown(_ recipe: EditRecipe, urls: [String: URL], at seconds: Double) async throws -> [Int] {
        let item = try await AVPlayerPreviewComposer().makePreview(recipe: recipe, assetURLs: urls).playerItem
        return try await middle(of: item.asset, composition: item.videoComposition, at: seconds)
    }

    @MainActor func test3And4EveryGradeDrawsTheFixtureColours() async throws {
        let directory = try speakerTestDirectory(self)
        for item in try fixture() {
            for color in item.colors {
                let url = try picture(color.in, in: directory)
                let recipe = EditRecipe(canvas: Canvas(width: 90, height: 160), assets: [MediaAsset(id: "a", relativePath: "a")], tracks: [
                    TimelineTrack(id: "story", kind: .video, clips: [TimelineClip(id: "clip", sourceAssetID: "a", sourceDuration: 1, grade: item.grade)]),
                ])
                let drawn = try await shown(recipe, urls: ["a": url], at: 0.5)
                assertClose(drawn, color.out, "\(item.name) of \(color.in)")
            }
        }
    }

    @MainActor func test2And3OnlyTheGradedClipChangesInThePreviewAndInTheExport() async throws {
        let directory = try speakerTestDirectory(self)
        let item = try XCTUnwrap(fixture().first { $0.name == "cool" })
        func out(_ rgb: [Int]) throws -> [Int] { try XCTUnwrap(item.colors.first { $0.in == rgb }).out }

        let cover = try covered(directory: directory, cover: item.grade)
        let over = try await shown(cover.recipe, urls: cover.urls, at: 0.5), after = try await shown(cover.recipe, urls: cover.urls, at: 1.5)
        assertClose(over, try out(generated), "the generated picture is graded")
        assertClose(after, hers, "her clip is as she filmed it")

        let main = try covered(directory: directory, main: item.grade)
        let untouched = try await shown(main.recipe, urls: main.urls, at: 0.5), graded = try await shown(main.recipe, urls: main.urls, at: 1.5)
        assertClose(untouched, generated, "the picture over it is not graded")
        assertClose(graded, try out(hers), "a clip of the main track is graded")

        let file = try await exportSpeakerRecipe(cover.recipe, urls: cover.urls, directory: directory)
        let exported = try await middle(of: AVURLAsset(url: file), at: 0.5), exportedAfter = try await middle(of: AVURLAsset(url: file), at: 1.5)
        assertClose(exported, try out(generated), within: 10, "the export is graded the same")
        assertClose(exportedAfter, hers, within: 10, "the export leaves her clip")
    }

    @MainActor func test1AnUngradedClipRendersAndEncodesAsBefore() async throws {
        let directory = try speakerTestDirectory(self)
        let plain = try covered(directory: directory), graded = try covered(directory: directory, cover: ClipGrade(warmth: 0.5))
        XCTAssertFalse(String(decoding: try RecipeJSON.encoder().encode(plain.recipe), as: UTF8.self).contains("grade"))
        XCTAssertFalse(plain.recipe.effectiveCapabilities.contains(.clipGrade))
        XCTAssertTrue(graded.recipe.effectiveCapabilities.contains(.clipGrade))
        let decoded = try RecipeJSON.decoder().decode(EditRecipe.self, from: RecipeJSON.encoder().encode(graded.recipe))
        XCTAssertEqual(decoded, graded.recipe)
        let drawn = try await shown(plain.recipe, urls: plain.urls, at: 0.5)
        assertClose(drawn, generated, "ungraded")
    }

    /// `GreenPersonSegmenter` only sees a person brighter than green 150, which this grade takes below it.
    @MainActor func test5AGradedSpeakerKeepsTheirCutOut() async throws {
        useSpeakerSegmenter(self, GreenPersonSegmenter())
        let canvas = Canvas(width: 120, height: 200), directory = try speakerTestDirectory(self)
        let speaker = try await writeSpeakerClip(directory: directory, size: (canvas.width, canvas.height), seconds: 2)
        var scene = try speakerRecipe(canvas: canvas, speaker: speaker, duration: 2,
                                      background: SpeakerTestBackground(url: try solidSpeakerTestImage(directory: directory)))
        scene.recipe.tracks[0].clips[0].grade = ClipGrade(brightness: -1, contrast: -1)
        try scene.recipe.validate()
        let frame = try await previewFrame(scene.recipe, urls: scene.urls, at: 1)
        XCTAssertFalse(isColor(frame.rgb(fx: 0.5, fy: 0.6), SpeakerColor.background), "the speaker is still in front of the background")
        XCTAssertTrue(isColor(frame.rgb(fx: 0.04, fy: 0.04), SpeakerColor.background), "the background keeps its colours")
    }

    @MainActor func test6ALivePreviewTakesAGradeWithoutARebuild() async throws {
        let directory = try speakerTestDirectory(self), grade = ClipGrade(brightness: 0.3, saturation: -0.6)
        let plain = try covered(directory: directory), graded = try covered(directory: directory, cover: grade)
        let preview = try await LivePreviewComposition(recipe: plain.recipe, assetURLs: plain.urls)
        func live() async throws -> [Int] {
            try await middle(of: preview.preview.playerItem.asset, composition: preview.preview.playerItem.videoComposition, at: 0.5)
        }
        try preview.updateText(recipe: graded.recipe)
        let updated = try await live(), rebuilt = try await shown(graded.recipe, urls: graded.urls, at: 0.5)
        XCTAssertEqual(updated, rebuilt)
        XCTAssertNotEqual(updated, generated)
        try preview.updateText(recipe: plain.recipe)
        let undone = try await live()
        assertClose(undone, generated, "taking the grade away")
    }

    func testAGradeOutOfRangeOrThatChangesNothingIsRefused() throws {
        let directory = try speakerTestDirectory(self)
        XCTAssertNoThrow(try covered(directory: directory, cover: ClipGrade(contrast: -1)))
        for bad in [ClipGrade(), ClipGrade(brightness: 1.01), ClipGrade(contrast: -2), ClipGrade(warmth: .nan)] {
            XCTAssertThrowsError(try covered(directory: directory, cover: bad), "\(bad)")
        }
    }
}
#endif
