import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1737: the iPhone editor's live preview of a Talking edit whose take pauses for two scenes, exported with the same
/// engine that exports the saved recipe (`DeviceMontageRenderE2ETests/testTalkingHeadCutawayRendersOnTheIPhone`), so
/// `scripts/ios/generated-scene-render-e2e.py check --video preview.mp4` holds the preview to the export's checks.
/// Input from `prepare --mode segment`: `editor-preview.json` is what the editor reads after the Save (its sections and
/// the variant's receipt). Skips without `KRIA_E2E_DIR`.
final class SceneSegmentPreviewE2ETests: XCTestCase {
    @MainActor
    func testTheEditorPreviewOfAPausedTakeExportsLikeTheSavedRecipe() async throws {
        guard let path = ProcessInfo.processInfo.environment["KRIA_E2E_DIR"] else { throw XCTSkip("Set KRIA_E2E_DIR to run") }
        let input = URL(fileURLWithPath: path, isDirectory: true)
        let editorFile = input.appendingPathComponent("editor-preview.json")
        guard FileManager.default.fileExists(atPath: editorFile.path) else { throw XCTSkip("prepare --mode segment writes editor-preview.json") }
        let editor = try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: editorFile))
        let sections = try XCTUnwrap(editor["sections"]?.objectValue)
        let variant = try XCTUnwrap(editor["variant"]?.objectValue)
        let take = try XCTUnwrap(editor["take"]?.objectValue)
        let sceneFiles = try XCTUnwrap(editor["scene_files"]?.objectValue)

        let takeURL = input.appendingPathComponent(try XCTUnwrap(take["file"]?.stringValue))
        let takeSource = try await Self.source(takeURL, id: "take", clipIndex: 0)
        let pool = NativeEditorSourcePool(clips: [.init(clipIndex: 0, nativeSource: .init(mediaID: "take", sourceURL: takeURL,
            original: nil, localRequired: false))], baseGeneration: "e2e")
        XCTAssertEqual(NativePhoneTalkingSource.inserts(variant: variant, pool: pool, speakerIndices: [0]), [],
                       "the receipt's scene rows are not clips of the pool: the document's rows pause the take")

        var document = EditorDocument(snapshot: ["edit_format": .string("subtitled"),
                                                 "editor_payload": .object(["sections": .object(sections)])])
        document.capabilities["timeline"] = EditorCapability(editable: false)
        let scenes = NativePhoneTalkingSource.scenes(in: document)
        XCTAssertEqual(scenes.count, 2, "an opening scene and one between her first two sentences")
        document = try NativePhoneTalkingSource.hydrate(document, speakers: [.init(clipIndex: 0, duration: try XCTUnwrap(takeSource.asset.duration))],
                                                        removed: NativePhoneTalkingSource.removedSpans(variant: variant))
        let session = NativeEditorSession()
        session.replaceDocumentForTesting(document)

        var media: [String: ResolvedEditorSource] = [:]
        for scene in scenes {
            let file = try XCTUnwrap(sceneFiles[scene.id]?.stringValue)
            media["overlay:" + scene.id] = try await Self.source(input.appendingPathComponent(file), id: scene.id, clipIndex: -1)
        }
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let program = try compiler.compile(document: session.document, clips: session.timelineClips, items: session.timelineItems,
                                           sources: [0: takeSource], mediaSources: media, sourceAudioPreserved: true, deviceCaptions: true)
        XCTAssertNoThrow(try program.recipe.validate())
        let plan = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: input.appendingPathComponent("plan.json"))) as? [String: Any])
        let exportDuration = try XCTUnwrap(plan["recipe_duration_s"] as? Double)
        XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), exportDuration, accuracy: 1.0 / 30, "the preview is as long as the export")

        let frames = input.appendingPathComponent("frames", isDirectory: true)
        try FileManager.default.createDirectory(at: frames, withIntermediateDirectories: true)
        let movie = frames.appendingPathComponent("preview.mp4")
        try? FileManager.default.removeItem(at: movie)
        let state = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: state) }
        let checkpoint = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: state), branding: .none)
            .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: movie)
        XCTAssertEqual(checkpoint.status, .completed)
        let written = try await AVURLAsset(url: movie).load(.duration).seconds
        XCTAssertEqual(written, exportDuration, accuracy: 0.1)
    }

    private static func source(_ url: URL, id: String, clipIndex: Int) async throws -> ResolvedEditorSource {
        let asset = AVURLAsset(url: url)
        let duration = try await asset.load(.duration).seconds
        let tracks = try await asset.loadTracks(withMediaType: .video)
        let track = try XCTUnwrap(tracks.first)
        let (size, transform) = try await track.load(.naturalSize, .preferredTransform)
        let shown = size.applying(transform)
        return ResolvedEditorSource(preserveAlpha: false, clipIndex: clipIndex, mediaID: id,
            asset: MediaAsset(id: id, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
                              duration: duration, naturalSize: MediaSize(width: Double(abs(shown.width)), height: Double(abs(shown.height)))),
            url: url)
    }
}
