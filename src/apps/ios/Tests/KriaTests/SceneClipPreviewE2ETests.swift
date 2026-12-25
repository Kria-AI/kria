import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1741: the iPhone editor's live preview of a Montage with an opening scene and a scene between two clips, exported
/// with the engine that exports the saved recipe, so `scripts/ios/generated-scene-render-e2e.py check --video
/// preview-draft.mp4` (and `preview-saved.mp4`) holds the preview to the export's checks and negative controls. Input
/// from `prepare --mode montage`: `editor-preview.json` has the rows the editor reads before and after the Save.
/// Skips without `KRIA_E2E_DIR`.
final class SceneClipPreviewE2ETests: XCTestCase {
    @MainActor
    func testTheEditorPreviewOfAMontageWithScenesExportsLikeTheSavedRecipe() async throws {
        guard let path = ProcessInfo.processInfo.environment["KRIA_E2E_DIR"] else { throw XCTSkip("Set KRIA_E2E_DIR to run") }
        let input = URL(fileURLWithPath: path, isDirectory: true)
        func read(_ name: String) throws -> [String: JSONValue] {
            try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: input.appendingPathComponent(name)))
        }
        let plan = try read("plan.json")
        guard plan["mode"] == .string("montage") else { throw XCTSkip("prepare --mode montage writes this input") }
        let editor = try read("editor-preview.json")
        let exportDuration = try XCTUnwrap(plan["recipe_duration_s"]?.numberValue)
        // The song's bed comes from the server's pinned recipe, as the editor reads it.
        let status = try JSONDecoder().decode(DeviceRenderStatusResponse.self, from: Data(contentsOf: input.appendingPathComponent("montage-status.json")))
        let recipe = try XCTUnwrap(status.request).recipe
        let songBed = try XCTUnwrap(NativeEditorSongBed(recipe: recipe))
        let song = try await Self.source(input.appendingPathComponent(XCTUnwrap(editor["song_file"]?.stringValue)), id: songBed.assetID, clipIndex: -1)
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let frames = input.appendingPathComponent("frames", isDirectory: true)
        try FileManager.default.createDirectory(at: frames, withIntermediateDirectories: true)

        for state in ["draft", "saved"] {
            let rows = try XCTUnwrap(editor["slots"]?.objectValue?[state]?.arrayValue)
            let files = try XCTUnwrap(editor["clip_files"]?.objectValue?[state]?.objectValue)
            let session = NativeEditorSession()
            session.replaceDocumentForTesting(EditorDocument(snapshot: ["editor_payload": .object(["sections": .object(["timeline_slots": .array(rows)])])]))
            let scenes = session.document.clips.filter(\.isSceneClip)
            XCTAssertEqual(session.document.clips.map(\.isSceneClip), [true, false, true, false, false], state)
            XCTAssertEqual(scenes.map(\.durationS), [3.2, 3.2], "\(state): whole beats of the song, not the 3 s a photo gets")
            var sources: [Int: ResolvedEditorSource] = [:]
            for (key, file) in files {
                let index = try XCTUnwrap(Int(key))
                sources[index] = try await Self.source(input.appendingPathComponent(XCTUnwrap(file.stringValue)), id: "clip-file-\(key)", clipIndex: index)
            }
            let program = try compiler.compile(document: session.document, clips: session.timelineClips, items: session.timelineItems, sources: sources,
                                               audioSources: [NativeEditorRenderCompiler.songSourceKey: song], sourceAudioPreserved: false,
                                               songBed: songBed, deviceCaptions: true, guidedStory: true)
            XCTAssertNoThrow(try program.recipe.validate())
            XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), exportDuration, accuracy: 1.0 / 30, "\(state): as long as the export")
            let movie = frames.appendingPathComponent("preview-\(state).mp4")
            try? FileManager.default.removeItem(at: movie)
            let store = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            defer { try? FileManager.default.removeItem(at: store) }
            let checkpoint = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: store), branding: .none)
                .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: movie)
            XCTAssertEqual(checkpoint.status, .completed, state)
            let written = try await AVURLAsset(url: movie).load(.duration).seconds
            XCTAssertEqual(written, exportDuration, accuracy: 0.1, state)
        }
    }

    private static func source(_ url: URL, id: String, clipIndex: Int) async throws -> ResolvedEditorSource {
        let asset = AVURLAsset(url: url)
        let duration = try await asset.load(.duration).seconds
        var size: MediaSize?
        if let track = try await asset.loadTracks(withMediaType: .video).first {
            let (natural, transform) = try await track.load(.naturalSize, .preferredTransform)
            let shown = natural.applying(transform)
            size = MediaSize(width: Double(abs(shown.width)), height: Double(abs(shown.height)))
        }
        return ResolvedEditorSource(preserveAlpha: false, clipIndex: clipIndex, mediaID: id,
            asset: MediaAsset(id: id, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
                              duration: duration, naturalSize: size), url: url)
    }
}
