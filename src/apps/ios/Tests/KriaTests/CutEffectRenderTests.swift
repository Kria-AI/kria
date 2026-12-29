import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1830, KRI-1831: a version as the live preview compiles it, exported by the production exporter and read back. The
/// clips are red, green and red, and the version is blue, so each frame says which picture it is.
@MainActor
final class CutEffectRenderTests: XCTestCase {
    private typealias Render = ClipDimRenderTests
    private enum Picture: String { case red, green, blue, mixed }

    private func picture(_ frame: Render.Frame) -> Picture {
        let middle = (frame.height / 2 * frame.width + frame.width / 2) * 4
        let blue = Int(frame.bytes[middle]), green = Int(frame.bytes[middle + 1]), red = Int(frame.bytes[middle + 2])
        if red > green + 60, red > blue + 60 { return .red }
        if green > red + 60, green > blue + 60 { return .green }
        if blue > red + 60, blue > green + 60 { return .blue }
        return .mixed
    }

    private func source(_ url: URL, _ id: String, _ index: Int) async throws -> ResolvedEditorSource {
        ResolvedEditorSource(clipIndex: index, mediaID: id, asset: MediaAsset(
            id: id, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
            duration: try await AVURLAsset(url: url).load(.duration).seconds,
            naturalSize: MediaSize(width: Double(Render.width), height: Double(Render.height))), url: url)
    }

    /// T9: exactly the frames of the effect are the version's, the ones beside them are the clips', and the length stays.
    func testOnlyTheFramesOfTheEffectAreReplaced() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        var sources: [Int: ResolvedEditorSource] = [:]
        for (index, colour) in [(0.9, 0.1, 0.1), (0.1, 0.8, 0.1), (0.9, 0.1, 0.1)].enumerated() {
            let url = folder.appendingPathComponent("clip-\(index).mp4")
            try await Render.writeVideo(url, seconds: 3, red: colour.0, green: colour.1, blue: colour.2)
            sources[index] = try await source(url, "clip-\(index)", index)
        }
        let version = folder.appendingPathComponent("version.mp4")
        try await Render.writeVideo(version, seconds: 2, red: 0.1, green: 0.1, blue: 0.9)
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let clips = (0..<3).map { index in
            EditorTimelineSlot(id: "slot-\(index)", clipIndex: index, inS: 0, durationS: 2, raw: ["source_duration_s": .number(3)])
        }
        let session = NativeEditorSession()
        session.replaceDocumentForTesting(EditorDocument(clips: clips))
        let media = try await source(version, "version", -1)

        func export(_ name: String, _ group: [String: JSONValue]?) async throws -> URL {
            var document = session.document
            var items = session.timelineItems
            if let group {
                let placed = try XCTUnwrap(PlacedCutEffect(.object(["id": .string(name), "placement": .object(group)])))
                let card = CutEffectCard(take: "take", file: "version.mp4", frames: try XCTUnwrap(placed.frames(in: document)))
                document.mediaOverlays.append(card.card)
                items.append(card.item)
            }
            let program = try compiler.compile(document: document, clips: session.timelineClips, items: items, sources: sources,
                                               mediaSources: ["overlay:cut-effect-take": media], deviceCaptions: true)
            let output = folder.appendingPathComponent(name + ".mp4")
            _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: folder.appendingPathComponent("state-" + name)), branding: .none)
                .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
            return output
        }
        func pictures(_ video: URL, _ frames: [Int]) async throws -> [Picture] {
            var found: [Picture] = []
            for frame in frames { found.append(picture(try await Render.frame(of: video, at: (Double(frame) + 0.25) / 30))) }
            return found
        }
        let side: [String: JSONValue] = ["duration_s": .number(1), "bypassed": .bool(false)]
        let plain = try await export("plain", nil)
        let cut = try await export("cut", side.merging(["type": .string("cut"), "balance": .number(0.5), "left_slot_id": .string("slot-0"), "right_slot_id": .string("slot-1")]) { $1 })
        let loop = try await export("loop", side.merging(["type": .string("loop"), "left_slot_id": .string("slot-2"), "right_slot_id": .string("slot-0")]) { $1 })

        let around = [44, 45, 59, 61, 74, 75]
        let plainCut = try await pictures(plain, around)
        XCTAssertEqual(plainCut, [.red, .red, .red, .green, .green, .green], "the control: the normal cut")
        let withCut = try await pictures(cut, around)
        XCTAssertEqual(withCut, [.red, .blue, .blue, .blue, .blue, .green])
        let end = [0, 100, 149, 150, 179]
        let withLoop = try await pictures(loop, end)
        XCTAssertEqual(withLoop, [.red, .green, .red, .blue, .blue], "the end is the version's and the start stays the clip's")
        var lengths: [Double] = []
        for video in [plain, cut, loop] { lengths.append(try await AVURLAsset(url: video).load(.duration).seconds) }
        XCTAssertEqual(lengths[1], lengths[0], accuracy: 0.001)
        XCTAssertEqual(lengths[2], lengths[0], accuracy: 0.001)
    }
}
