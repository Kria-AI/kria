import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1819: a title moved by hand stays where it is in the exported video when only the picture of a moment changes, and
/// after Save and reopen. The rows are the ones the real server wrote (`saved_moments.json`: moved by hand, another
/// version used, saved, reopened). The production exporter renders them and the frames are compared.
@MainActor
final class SavedMomentRenderTests: XCTestCase {
    private typealias Render = ClipDimRenderTests

    private func recorded() throws -> [String: JSONValue] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "saved_moments", withExtension: "json"))
        return try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: url))
    }

    private func source(_ url: URL, id: String, clipIndex: Int) async throws -> ResolvedEditorSource {
        ResolvedEditorSource(clipIndex: clipIndex, mediaID: id,
            asset: MediaAsset(id: id, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
                duration: try await AVURLAsset(url: url).load(.duration).seconds, naturalSize: MediaSize(width: Double(Render.width), height: Double(Render.height))), url: url)
    }

    func testAnotherPictureLeavesTheMovedTitleInPlaceThroughSaveReopenAndExport() async throws {
        let recorded = try recorded()
        let steps = try XCTUnwrap(recorded["steps"]?.objectValue)
        func draft(_ step: String) throws -> [String: JSONValue] { try XCTUnwrap(steps[step]?.objectValue?["draft"]?.objectValue) }
        let states: [(name: String, lanes: [String: JSONValue])] = [
            ("opened", try XCTUnwrap(recorded["opened"]?.objectValue)), ("before", try draft("rejected")),
            ("after", try draft("chosen")), ("reopened", try XCTUnwrap(recorded["reopened"]?.objectValue)),
        ]
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let base = folder.appendingPathComponent("base.mp4")
        try await Render.writeVideo(base, seconds: 19, red: 0.2, green: 0.2, blue: 0.2)
        let footage = try await source(base, id: "base", clipIndex: 0)
        // Every file the cards name gets a colour of its own.
        var files: [String: ResolvedEditorSource] = [:]
        let colours: [(CGFloat, CGFloat, CGFloat)] = [(0.9, 0.1, 0.1), (0.1, 0.8, 0.1), (0.1, 0.1, 0.9), (0.8, 0.8, 0.1)]
        for path in Set(states.flatMap { ($0.lanes["media_overlays"]?.arrayValue ?? []).compactMap { $0.objectValue?["src_gcs_path"]?.stringValue } }).sorted() {
            let colour = colours[files.count], url = folder.appendingPathComponent("card-\(files.count).mp4")
            try await Render.writeVideo(url, seconds: 2, red: colour.0, green: colour.1, blue: colour.2)
            files[path] = try await source(url, id: "card-\(files.count)", clipIndex: -1)
        }
        XCTAssertEqual(files.count, 4, "the photo, the opening's clip and both versions of the other one")
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        var title: [String: Render.Frame] = [:], picture: [String: Render.Frame] = [:], sounds: [String: [EditorTimedEffect]] = [:]
        for (name, lanes) in states {
            var sections = lanes
            // The photo cards play here as clips of one colour. The sound is compared as a row.
            sections["media_overlays"] = .array((lanes["media_overlays"]?.arrayValue ?? []).map { row in
                .object((row.objectValue ?? [:]).merging(["kind": .string("video")]) { $1 })
            })
            sections["sound_effects"] = .array([])
            sections["timeline_slots"] = .array([.object(["slot_id": .string("slot"), "clip_index": .number(0), "in_s": .number(0),
                                                           "duration_s": .number(18.9), "source_duration_s": .number(footage.asset.duration ?? 19)])])
            let saved = DraftSnapshot(draftID: "fixture", itemID: "fixture", variantKey: "guided_story", draftRevision: 0, snapshotHash: "", etag: "",
                baseJobID: nil, baseGenerationID: nil, snapshot: ["editor_payload": .object(["sections": .object(sections)])], canUndo: false, createdAt: .now)
            let session = NativeEditorSession(draft: saved.editorDraft(projectID: UUID()))
            var media: [String: ResolvedEditorSource] = [:]
            for card in session.document.mediaOverlays { media["overlay:\(card.id)"] = files[card.raw["src_gcs_path"]?.stringValue ?? ""] }
            let program = try compiler.compile(document: session.document, clips: session.timelineClips, items: session.timelineItems,
                                               sources: [0: footage], mediaSources: media, deviceCaptions: true)
            let output = folder.appendingPathComponent("\(name).mp4")
            _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: folder.appendingPathComponent("state-\(name)")), branding: .none)
                .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
            title[name] = try await Render.frame(of: output, at: 2.4)
            picture[name] = try await Render.frame(of: output, at: 9.8)
            sounds[name] = EditorDocument(snapshot: ["editor_payload": .object(["sections": .object(["sound_effects": lanes["sound_effects"] ?? .array([])])])]).soundEffects
        }
        let before = try XCTUnwrap(title["before"]), after = try XCTUnwrap(title["after"])
        XCTAssertGreaterThan(difference(try XCTUnwrap(title["opened"]), before), 1, "the control: the hand's move is in the frame")
        XCTAssertLessThan(difference(before, after), 0.2, "the title is drawn as before the picture changed")
        XCTAssertLessThan(difference(after, try XCTUnwrap(title["reopened"])), 0.2, "and after Save and reopen")
        let old = try XCTUnwrap(picture["before"]), new = try XCTUnwrap(picture["after"])
        XCTAssertGreaterThan(difference(old, new), 30, "the control: the other version is another picture")
        XCTAssertLessThan(difference(new, try XCTUnwrap(picture["reopened"])), 0.2, "the version she used is the saved one")
        XCTAssertEqual(sounds["before"], sounds["after"])
        XCTAssertEqual(sounds["after"], sounds["reopened"])
        XCTAssertFalse(sounds["after"]?.isEmpty ?? true)
    }

    /// The mean difference of the two frames, 0...255.
    private func difference(_ a: Render.Frame, _ b: Render.Frame) -> Double {
        guard a.bytes.count == b.bytes.count else { return 255 }
        return zip(a.bytes, b.bytes).reduce(0.0) { $0 + abs(Double($1.0) - Double($1.1)) } / Double(a.bytes.count)
    }
}
