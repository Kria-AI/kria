import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// Her footage changed with AI in a Talking or Voiceover video. The T numbers are those of docs/pipelines/visual-asks.md,
/// which was written first. She talks for 9 s with 1 s of pause cut out: seconds 0 to 4 of her file, then 5 to 10.
@MainActor
final class NativeFootageChangesTests: XCTestCase {
    private static let first = "7b0b3f8a-2c5e-4f0e-9a51-0d6c1b2a3f4e", second = "1c0b3f8a-2c5e-4f0e-9a51-0d6c1b2a3f4e"
    private typealias Render = ClipDimRenderTests

    private func group(_ ask: String, from start: Double, to end: Double, canvas: String = "portrait", bypassed: Bool = false) -> JSONValue {
        .object([
            "id": .string("visual-" + ask), "version": .number(3), "kind": .string("footage_change"), "active_take_id": .string("take-" + ask),
            "placement": .object(["type": .string("footage"), "media_id": .string("her"), "start_s": .number(start), "end_s": .number(end),
                                  "trim_s": .number(0), "canvas": .string(canvas), "bypassed": .bool(bypassed)]),
            "children": .array([.object(["id": .string("picture"), "role": .string("picture")])]),
            "takes": .array([.object(["id": .string("take-" + ask), "asset_id": .string("asset-" + ask), "duration_s": .number(end - start)])]),
        ])
    }

    private func document(_ groups: [JSONValue], raw: [String: JSONValue] = [:]) -> EditorDocument {
        let base: [String: JSONValue] = ["native_composite_source": .bool(true), "source_duration_s": .number(10)].merging(raw) { $1 }
        var document = EditorDocument(editFormat: "subtitled", clips: [
            EditorTimelineSlot(id: "native-phone-talking-source", clipIndex: 0, inS: 0, durationS: 4, raw: base),
            EditorTimelineSlot(id: "native-phone-talking-source-1", clipIndex: 0, inS: 5, durationS: 5, raw: base),
        ])
        document.effectGroups = groups
        return document
    }

    private func session(_ groups: [JSONValue]) -> NativeEditorSession {
        let session = NativeEditorSession()
        session.configureClipAudioForTesting(variant: ["resolved_archetype": .string("subtitled"), "render_destination": .string("device")],
                                             pinnedNarrationPresent: nil, resolvedNarration: nil)
        session.setSourcePoolForTesting(NativeEditorSourcePool(clips: [.init(clipIndex: 0, nativeSource: NativeTimelineSource(
            mediaID: "her", sourceURL: nil, original: nil, localRequired: true))], baseGeneration: nil))
        session.replaceDocumentForTesting(document(groups))
        return session
    }

    /// Each card: when it plays and which second of the version plays first.
    private func cards(_ session: NativeEditorSession, hidden: [ClosedRange<Double>] = []) -> [[Double]] {
        FootageChangeCard.cards(session.document.footageChanges, over: session.playedFootage, hidden: hidden) { $0 + ".mp4" }
            .map { [$0.card.startS, $0.card.endS, $0.card.raw["clip_trim_start_s"]?.numberValue ?? -1] }
    }

    func testT1AChangeFollowsHerFootageAcrossAPauseThatWasCutOut() {
        XCTAssertEqual(cards(session([group(Self.first, from: 3, to: 7)])), [[3, 4, 0], [4, 6, 2]])
    }

    func testT3TheWordsBehindHerKeepHerOwnPicture() {
        XCTAssertEqual(cards(session([group(Self.first, from: 0, to: 4)]), hidden: [1...2]), [[0, 1, 0], [2, 4, 2]])
    }

    func testT12TheNewestPlaysOverItsSecondsAndTheOtherAroundIt() {
        let session = session([group(Self.first, from: 0, to: 4), group(Self.second, from: 1, to: 2)])
        XCTAssertEqual(cards(session), [[1, 2, 0], [0, 1, 0], [2, 4, 2]])
        XCTAssertEqual(session.shotVersionAskID(slotID: "native-phone-talking-source"), Self.second)
    }

    func testT5HerOwnClipAndTheVersionSwapAtOnceAndUndo() throws {
        let session = session([group(Self.first, from: 3, to: 7)]), slot = "native-phone-talking-source-1"
        let clip = EditorSelection(kind: .clip, id: try XCTUnwrap(session.timelineClips.last).id.uuidString)
        XCTAssertTrue(session.showsShotVersion(slotID: slot))
        XCTAssertFalse(session.canUseShotVersionAgain(clip))
        let before = session.document
        XCTAssertTrue(session.useOriginalShot(slotID: slot))
        XCTAssertEqual(cards(session), [])
        XCTAssertFalse(session.showsShotVersion(slotID: slot))
        XCTAssertTrue(session.canUseShotVersionAgain(clip))
        XCTAssertEqual(session.document.clips, before.clips, "her footage and its sound stay as they are")
        XCTAssertFalse(session.useShotVersionAgain(slotID: slot, ask: Self.second), "another version is the server's to place")
        XCTAssertTrue(session.useShotVersionAgain(slotID: slot))
        XCTAssertEqual(session.document, before)
        session.undo()
        XCTAssertFalse(session.showsShotVersion(slotID: slot), "each tap is one step")
        session.undo()
        XCTAssertEqual(session.document.effectGroups, before.effectGroups)
    }

    func testTheSaveSendsTheSwitchAndKeepsWhatItDoesNotKnow() throws {
        let session = session([group(Self.first, from: 0, to: 4)])
        session.useOriginalShot(slotID: "native-phone-talking-source")
        let sent = try XCTUnwrap(session.document.effectGroups?.first?.objectValue)
        XCTAssertEqual(sent["placement"]?.objectValue?["bypassed"], .bool(true))
        XCTAssertEqual(sent["takes"], group(Self.first, from: 0, to: 4).objectValue?["takes"])
    }

    /// T2 and T10 on the picture: the version is blue, her footage red and a card green. The card stays on top, her own
    /// picture is back where the change ends, and the video keeps its length.
    func testTheVersionPlaysOverHerFootageAndUnderACard() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        func source(_ name: String, _ index: Int, seconds: Int, _ red: CGFloat, _ green: CGFloat, _ blue: CGFloat) async throws -> ResolvedEditorSource {
            let url = folder.appendingPathComponent(name + ".mp4")
            try await Render.writeVideo(url, seconds: seconds, red: red, green: green, blue: blue)
            return ResolvedEditorSource(clipIndex: index, mediaID: name, asset: MediaAsset(
                id: name, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url), duration: Double(seconds),
                naturalSize: MediaSize(width: Double(Render.width), height: Double(Render.height))), url: url)
        }
        let her = try await source("her", 0, seconds: 10, 0.9, 0.1, 0.1)
        let version = try await source("version", -1, seconds: 5, 0.1, 0.1, 0.9), card = try await source("card", -1, seconds: 2, 0.1, 0.8, 0.1)
        let session = session([group(Self.first, from: 1, to: 5.5)])
        var edit = session.document
        edit.mediaOverlays.append(EditorTimedEffect(id: "card", startS: 2, endS: 3, kind: "video", raw: [
            "id": .string("card"), "kind": .string("video"), "display_mode": .string("fullscreen"), "src_gcs_path": .string("card.mp4"),
            "start_s": .number(2), "end_s": .number(3)]))
        session.replaceDocumentForTesting(edit)
        var media = ["overlay:card": card]
        var items = session.timelineItems
        for change in FootageChangeCard.cards(edit.footageChanges, over: session.playedFootage, hidden: [], file: { $0 }) {
            edit.mediaOverlays.append(change.card)
            items.append(change.item)
            media["overlay:" + change.card.id] = version
        }
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let program = try compiler.compile(document: edit, clips: session.timelineClips, items: items, sources: [0: her], mediaSources: media, deviceCaptions: true)
        let output = folder.appendingPathComponent("out.mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: folder.appendingPathComponent("state")), branding: .none)
            .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        var seen: [String] = []
        for second in [0.5, 1.5, 2.5, 3.5, 4.3, 6.0] {
            let frame = try await Render.frame(of: output, at: second)
            let middle = (frame.height / 2 * frame.width + frame.width / 2) * 4
            let colours = ["version": frame.bytes[middle], "card": frame.bytes[middle + 1], "her": frame.bytes[middle + 2]]
            seen.append(colours.max { $0.value < $1.value }?.key ?? "")
        }
        XCTAssertEqual(seen, ["her", "version", "card", "version", "version", "her"])
        let length = try await AVURLAsset(url: output).load(.duration).seconds
        XCTAssertEqual(length, 9, accuracy: 0.05)
    }

    /// T10: a wide clip between black bars gets its wide version between the same bars, and never one cut for the full frame.
    func testT10AWideVersionKeepsTheBarsAndATallOneIsLeftOut() throws {
        for (canvas, count) in [("landscape", 1), ("portrait", 0)] {
            let session = session([group(Self.first, from: 0, to: 4, canvas: canvas)])
            var edit = session.document
            edit.landscapeFit = "fit"
            edit.capabilities["landscape_fit"] = EditorCapability(editable: true)
            func wide(_ name: String, _ index: Int, _ seconds: Double) -> ResolvedEditorSource {
                let url = URL(fileURLWithPath: "/tmp/\(name).mp4")
                return ResolvedEditorSource(clipIndex: index, mediaID: name, asset: MediaAsset(id: name, relativePath: name, fingerprint: AssetFingerprint(
                    hex: String(repeating: "a", count: 64), byteCount: 1), duration: seconds, naturalSize: MediaSize(width: 1920, height: 1080)), url: url)
            }
            var media: [String: ResolvedEditorSource] = [:]
            var items = session.timelineItems
            for change in FootageChangeCard.cards(edit.footageChanges, over: session.playedFootage, hidden: [], file: { $0 }) {
                edit.mediaOverlays.append(change.card)
                items.append(change.item)
                media["overlay:" + change.card.id] = wide("version", -1, 4)
            }
            let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
            let program = try compiler.compile(document: edit, clips: session.timelineClips, items: items, sources: [0: wide("her", 0, 10)],
                                               mediaSources: media, deviceCaptions: true)
            let laid = program.recipe.tracks.flatMap(\.clips).filter { $0.id.hasPrefix("overlay:footage-change") }
            XCTAssertEqual(laid.count, count, canvas)
            XCTAssertTrue(laid.allSatisfy { $0.visualPlacement?.contain == true })
        }
    }
}
