#if canImport(AVFoundation)
import XCTest
@preconcurrency import AVFoundation
import CoreImage
@testable import KriaMediaEngine

/// KRI-1679: every way an edit can leave the live composition in place or send it to the full rebuild, as one table.
/// Each row is an edit (old recipe -> new recipe) and the outcome the editor sees: `in place` or
/// `rebuild:<feature>`, where the feature is the id the editor logs as `live-update-refused`. The table runs through
/// `updateText` (the path the editor takes) and must give the same answer the planner gives.
///
/// Not in the table: `split-relayout-speaker` (`SplitScreenLiveRelayoutTests.testAMattedSpeakerPanelResizeRebuilds`),
/// `playback-receipt-unavailable` (`testAFrameReceiptNeedsTheRecipeCompositor`, planner only: a built item always
/// has the recipe compositor), `split-relayout-windows` (no fixture moves a panel window without changing its clip),
/// and paint failures inside the swap, which keep the error's type name as their feature.
final class PreviewUpdatePlanTests: XCTestCase {
    private struct Row {
        let name: String
        let scene: Scene
        var observesNextFrame = true
        let expected: String
        let change: @MainActor (inout PreviewSource, LivePreviewComposition) throws -> Void
    }

    private enum Scene { case plain, card, split, splitCard, speaker }

    private var directory: URL!

    override func setUpWithError() throws {
        useSpeakerSegmenter(self, GreenPersonSegmenter())
    }

    private func png(_ name: String, _ color: CIColor, width: Int = 96, height: Int = 160) throws -> URL {
        let url = directory.appendingPathComponent("\(name).png")
        try CIContext().writePNGRepresentation(of: CIImage(color: color).cropped(to: CGRect(x: 0, y: 0, width: width, height: height)),
            to: url, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)
        return url
    }

    private func recipe(_ urls: [String: URL], tracks: [TimelineTrack], visuals: Set<String> = []) throws -> EditRecipe {
        let assets = try urls.keys.sorted().map { MediaAsset(id: $0, relativePath: $0, fingerprint: try SHA256Fingerprinter().fingerprint(file: urls[$0]!)) }
        return EditRecipe(schemaVersion: 2, rendererVersion: "kria-ios-2", canvas: Canvas(width: 96, height: 160), assets: assets,
            tracks: tracks, audio: .init(originalVolume: 0.4), assetManifest: try RenderAssetManifest(assets: assets.map {
                RenderAssetReference(id: $0.id, fingerprint: try RenderFingerprint($0.fingerprint!), source: visuals.contains($0.id) ? .visual(visualID: String($0.id.trimmingPrefix("visual-")), generation: "1", mediaKind: .image) : .original(mediaID: $0.id))
            }))
    }

    private func add(_ edit: inout PreviewSource, _ asset: MediaAsset, _ reference: RenderAssetReference) throws {
        edit.recipe.assets.append(asset)
        edit.recipe.assetManifest = try RenderAssetManifest(assets: (edit.recipe.assetManifest?.assets ?? []) + [reference])
    }

    /// The edit each scene starts from.
    @MainActor private func source(_ scene: Scene) async throws -> PreviewSource {
        directory = try speakerTestDirectory(self)
        switch scene {
        case .plain:
            let video = try await SolidVideoFixture.make(directory: directory, name: "video", color: CGColor(red: 0, green: 0, blue: 1, alpha: 1), seconds: 2)
            // The pool image is in the manifest but no clip draws it yet, so a backdrop can name it without a new source.
            let pool = try png("pool", .yellow)
            var value = try recipe(["video": video, "visual-pool": pool], tracks: [TimelineTrack(id: "v", kind: .video, clips: [
                TimelineClip(id: "clip", sourceAssetID: "video", sourceDuration: 2)])], visuals: ["visual-pool"])
            value.visualFills = [VisualCanvasFill(id: "fill", start: 0.5, end: 1, order: 1, kind: .solid, color: TextInk(red: 1, green: 0, blue: 0, alpha: 1))]
            return PreviewSource(recipe: value, assetURLs: ["video": video, "visual-pool": pool])
        case .card:
            let photo = try png("photo", .green)
            let value = try recipe(["photo": photo], tracks: [TimelineTrack(id: "v", kind: .video, clips: [
                TimelineClip(id: "card", sourceAssetID: "photo", sourceDuration: 1, stillLayout: .supportingCard)])], visuals: ["photo"])
            return PreviewSource(recipe: value, assetURLs: ["photo": photo])
        case .split, .splitCard:
            let top: URL = scene == .split
                ? try await SolidVideoFixture.make(directory: directory, name: "top", color: CGColor(red: 1, green: 0, blue: 0, alpha: 1), seconds: 2)
                : try png("top", .red, width: 64, height: 128)
            let bottom = try await SolidVideoFixture.make(directory: directory, name: "bottom", color: CGColor(red: 0, green: 1, blue: 0, alpha: 1), seconds: 2)
            var value = try recipe(["top": top, "bottom": bottom], tracks: [
                TimelineTrack(id: "panel-0", kind: .video, clips: [TimelineClip(id: "top", sourceAssetID: "top", sourceDuration: 2,
                    stillLayout: scene == .splitCard ? .supportingCard : nil, splitScreen: .init(sectionID: "s", panelIndex: 0))]),
                TimelineTrack(id: "panel-1", kind: .video, clips: [TimelineClip(id: "bottom", sourceAssetID: "bottom", sourceDuration: 2,
                    splitScreen: .init(sectionID: "s", panelIndex: 1))])])
            value.splitScreenSections = [.init(id: "s", start: 0, end: 2, panelWeights: [1, 1], backgroundColor: "#FFFFFF")]
            return PreviewSource(recipe: value, assetURLs: ["top": top, "bottom": bottom])
        case .speaker:
            let speaker = try await writeSpeakerClip(directory: directory, size: (120, 180), seconds: 2)
            let scene = try speakerRecipe(canvas: Canvas(width: 120, height: 180), speaker: speaker, duration: 2,
                                          background: SpeakerTestBackground(url: try solidSpeakerTestImage(directory: directory)),
                                          speakerFrame: SpeakerFrame(widthFraction: 0.42, xFraction: 0.76, yFraction: 0.80))
            return PreviewSource(recipe: scene.recipe, assetURLs: scene.urls)
        }
    }

    @MainActor private var rows: [Row] {
        [
            // In place.
            Row(name: "same edit, no frame asked for", scene: .plain, observesNextFrame: false, expected: "in place") { _, _ in },
            Row(name: "same edit, frame asked for", scene: .plain, expected: "in place") { _, _ in },
            Row(name: "fill recoloured", scene: .plain, expected: "in place") { edit, _ in
                edit.recipe.visualFills[0].color = TextInk(red: 0, green: 1, blue: 0, alpha: 1)
            },
            Row(name: "clip moved and scaled", scene: .plain, expected: "in place") { edit, _ in
                edit.recipe.tracks[0].clips[0].transform = MediaTransform(scale: 0.5, positionX: 10)
            },
            Row(name: "solid fill moved", scene: .plain, expected: "in place") { edit, _ in edit.recipe.visualFills[0].start = 0.25 },
            Row(name: "drawing added", scene: .plain, expected: "in place") { edit, _ in
                let stroke = DrawingStroke(color: "#FF0000", opacity: 1, widthFrac: 0.03, texture: .pen, seed: 1, points: [[0.1, 0.1], [0.5, 0.5]])
                edit.recipe.drawingLayers = [PortableDrawingLayer(id: "d", start: 0, end: 1, canvasAspect: 96.0 / 160.0,
                                                                  entrance: .draw, drawDuration: 0.5, exit: .none, strokes: [stroke])]
            },
            Row(name: "divider dragged", scene: .split, expected: "in place") { edit, _ in
                edit.recipe.splitScreenSections[0].panelWeights = [3, 1]
            },
            Row(name: "speaker frame moved", scene: .speaker, expected: "in place") { edit, _ in
                edit.recipe.speakerBackground = edit.recipe.speakerBackground?.replacingSpeakerFrame(SpeakerFrame(widthFraction: 0.5, xFraction: 0.35, yFraction: 0.55))
            },
            // Refused, in the order the rules are checked.
            Row(name: "branding changed", scene: .plain, expected: "rebuild:LivePreviewComposition-branding-changed") { edit, _ in
                edit.branding = .standard
            },
            Row(name: "invalid recipe", scene: .plain, expected: "rebuild:RecipeError") { edit, _ in
                edit.recipe.visualFills[0].end = -1
            },
            Row(name: "source file moved", scene: .plain, expected: "rebuild:LivePreviewComposition-59") { edit, _ in
                let moved = self.directory.appendingPathComponent("moved.mov")
                try FileManager.default.copyItem(at: edit.assetURLs["video"]!, to: moved)
                edit.assetURLs["video"] = moved
            },
            Row(name: "source asset added", scene: .plain, expected: "rebuild:LivePreviewComposition-59") { edit, _ in
                let extra = try self.png("extra", .white)
                let fingerprint = try SHA256Fingerprinter().fingerprint(file: extra)
                try self.add(&edit, MediaAsset(id: "extra", relativePath: "extra", fingerprint: fingerprint),
                             RenderAssetReference(id: "extra", fingerprint: try RenderFingerprint(fingerprint), source: .original(mediaID: "extra")))
                edit.assetURLs["extra"] = extra
            },
            Row(name: "font file does not match its fingerprint", scene: .plain, expected: "rebuild:MediaEngineError") { edit, _ in
                let font = try self.png("font", .white)
                let other = try SHA256Fingerprinter().fingerprint(file: try self.png("other", .black))
                try self.add(&edit, MediaAsset(id: "font", relativePath: "font", fingerprint: other),
                             RenderAssetReference(id: "font", fingerprint: try RenderFingerprint(other), source: .library(catalog: .font, catalogID: "font", generation: other.hex)))
                edit.assetURLs["font"] = font
            },
            Row(name: "graded clip moved", scene: .plain, expected: "rebuild:LivePreviewComposition-77") { edit, _ in
                edit.recipe.tracks[0].clips[0].look = .goldenHour
                edit.recipe.tracks[0].clips[0].transform = MediaTransform(scale: 0.5)
            },
            Row(name: "card turned", scene: .card, expected: "rebuild:LivePreviewComposition-still-tilt") { edit, _ in
                edit.recipe.tracks[0].clips[0].transform.rotationDegrees = 10
            },
            Row(name: "speaker background removed", scene: .speaker, expected: "rebuild:LivePreviewComposition-speaker-background") { edit, _ in
                edit.recipe.speakerBackground = nil
            },
            Row(name: "speaker background removed and clip trimmed", scene: .speaker, expected: "rebuild:LivePreviewComposition-speaker-background") { edit, _ in
                edit.recipe.speakerBackground = nil
                edit.recipe.tracks[0].clips[0].sourceDuration = 1.5
            },
            Row(name: "clip trimmed", scene: .plain, expected: "rebuild:LivePreviewComposition-79") { edit, _ in
                edit.recipe.tracks[0].clips[0].sourceDuration = 1.5
            },
            Row(name: "clips reordered", scene: .split, expected: "rebuild:LivePreviewComposition-79") { edit, _ in
                edit.recipe.tracks.reverse()
            },
            Row(name: "clip volume", scene: .plain, expected: "rebuild:LivePreviewComposition-79") { edit, _ in
                edit.recipe.tracks[0].clips[0].volume = 0.2
            },
            Row(name: "original audio level", scene: .plain, expected: "rebuild:LivePreviewComposition-79") { edit, _ in
                edit.recipe.audio.originalVolume = 0.9
            },
            Row(name: "camera pulse under a blur fill", scene: .plain, expected: "rebuild:LivePreviewComposition-81") { edit, _ in
                edit.recipe.visualFills[0].kind = .blurPrevious
                edit.recipe.cameraPulses = [CameraPulse(id: "pulse", start: 0.2, end: 0.6, intensity: 0.04)]
            },
            Row(name: "split background colour", scene: .split, expected: "rebuild:LivePreviewComposition-97") { edit, _ in
                edit.recipe.splitScreenSections[0].backgroundColor = "#000000"
            },
            Row(name: "frame rate", scene: .plain, expected: "rebuild:LivePreviewComposition-97") { edit, _ in
                edit.recipe.frameRate = 24
            },
            Row(name: "built item lost its composition", scene: .plain, expected: "rebuild:LivePreviewComposition-97") { _, live in
                live.preview.playerItem.videoComposition = nil
            },
            Row(name: "built composition is not a recipe composition", scene: .plain, expected: "rebuild:LivePreviewComposition-101") { _, live in
                let plain = AVMutableVideoComposition()
                plain.renderSize = CGSize(width: 96, height: 160)
                plain.frameDuration = CMTime(value: 1, timescale: 30)
                let instruction = AVMutableVideoCompositionInstruction()
                instruction.timeRange = CMTimeRange(start: .zero, duration: CMTime(seconds: 2, preferredTimescale: 600))
                plain.instructions = [instruction]
                live.preview.playerItem.videoComposition = plain
            },
            // A backdrop whose image is a new source is refused as a source change first.
            Row(name: "media backdrop and its new source added", scene: .card, expected: "rebuild:LivePreviewComposition-59") { edit, _ in
                let photo = try self.png("backdrop", .yellow)
                let fingerprint = try SHA256Fingerprinter().fingerprint(file: photo)
                try self.add(&edit, MediaAsset(id: "visual-backdrop", relativePath: "visual-backdrop", fingerprint: fingerprint),
                             RenderAssetReference(id: "visual-backdrop", fingerprint: try RenderFingerprint(fingerprint),
                                                  source: .visual(visualID: "backdrop", generation: "1", mediaKind: .image)))
                edit.assetURLs["visual-backdrop"] = photo
            },
            Row(name: "media backdrop added from a source already built", scene: .plain, expected: "rebuild:LivePreviewComposition-media-backdrop") { edit, _ in
                edit.recipe.tracks[0].clips[0].backdrop = .media("pool")
                edit.recipe.tracks[0].clips[0].transform = MediaTransform(scale: 0.6)
            },
            Row(name: "divider dragged over a card", scene: .splitCard, expected: "rebuild:LivePreviewComposition-split-relayout-card") { edit, _ in
                edit.recipe.splitScreenSections[0].panelWeights = [3, 1]
            },
            Row(name: "blur fill added", scene: .plain, expected: "rebuild:LivePreviewComposition-158") { edit, _ in
                edit.recipe.visualFills.append(VisualCanvasFill(id: "blur", start: 1, end: 1.5, order: 2, kind: .blurPrevious, color: TextInk(red: 0, green: 0, blue: 0, alpha: 1)))
            },
        ]
    }

    /// The outcome `updateText` gives, in the table's words.
    @MainActor private func applied(_ row: Row) async throws -> (outcome: String, plan: String) {
        let base = try await source(row.scene)
        let live = try await LivePreviewComposition(recipe: base.recipe, assetURLs: base.assetURLs, branding: base.branding)
        var edit = base
        try row.change(&edit, live)
        let plan = PreviewUpdatePlan.make(old: live.source, new: edit, built: live.built, observesNextFrame: row.observesNextFrame).summary
        let ignore: @Sendable (Double) -> Void = { _ in }
        let receipt = row.observesNextFrame ? ignore : nil
        do {
            try live.updateText(recipe: edit.recipe, assetURLs: edit.assetURLs, branding: edit.branding, onPlaybackFrame: receipt)
            return ("in place", plan)
        } catch {
            return ("rebuild:" + ((error as? NativePreviewFeatureError)?.feature ?? String(describing: type(of: error))), plan)
        }
    }

    @MainActor func testEveryEditTakesThePlannedPath() async throws {
        for row in rows {
            let (outcome, plan) = try await applied(row)
            XCTAssertEqual(outcome, row.expected, "updateText: \(row.name)")
            XCTAssertEqual(plan, row.expected, "planner: \(row.name)")
        }
    }

    /// A composition whose compositor cannot report its next frame is refused when the editor waits for that frame.
    @MainActor func testAFrameReceiptNeedsTheRecipeCompositor() async throws {
        let base = try await source(.plain)
        let live = try await LivePreviewComposition(recipe: base.recipe, assetURLs: base.assetURLs)
        var edit = base
        edit.recipe.visualFills[0].start = 0.25
        let blind = BuiltPreview(composition: live.preview.playerItem.videoComposition, observesPlaybackFrames: false)
        XCTAssertEqual(PreviewUpdatePlan.make(old: live.source, new: edit, built: blind, observesNextFrame: true).summary,
                       "rebuild:LivePreviewComposition-playback-receipt-unavailable")
        XCTAssertEqual(PreviewUpdatePlan.make(old: live.source, new: edit, built: blind, observesNextFrame: false).summary, "in place")
    }
}

extension PreviewUpdatePlan {
    var summary: String {
        switch self {
        case .instructions: "in place"
        case .rebuild(let reason): "rebuild:" + reason.feature
        }
    }
}
#endif
