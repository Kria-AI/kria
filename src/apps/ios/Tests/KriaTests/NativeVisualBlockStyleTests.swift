import XCTest
@testable import Kria
import KriaMediaEngine

#if DEBUG
/// KRI-1771: Editor -> Visuals -> an added photo -> Animation opens while `editor_capabilities.visual_block_style` holds
/// (the server offers it where a phone Save compiles the block's style). Save sends `visual_blocks[i].editor_style`;
/// `tests/fixtures/visual-block-style-parity/v1.json` holds the clip the server pins for the same block, and the preview
/// must place it identically (`tests/routes/test_phone_visual_block_style.py`, `VisualBlockStyleTests`).
///
/// Ways this can fail, each pinned below:
/// 1. The control stays closed on a supported edit, or opens on an edit whose Save would refuse it.
/// 2. Opening it also opens the fit or the angle, which no phone Save carries.
/// 3. The editor writes a different style than the server compiled (preview and export drift apart).
/// 4. Undo/redo or reopening loses the animation; switching on top <-> full screen drops it.
/// 5. A full-screen Talking card says nothing useful about why it can't animate.
@MainActor
final class NativeVisualBlockStyleTests: XCTestCase {
    private let block = EditorSelection(kind: .visualBlock, id: "layer")

    private func animation(_ entrance: String = "none", _ exit: String = "none") -> JSONValue {
        .object(["version": .number(1), "entrance": .string(entrance), "exit": .string(exit),
                 "loop": .string("none"), "speed": .number(1)])
    }

    private func parityCase(_ name: String) throws -> (block: [String: JSONValue], clip: TimelineClip) {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { url.deleteLastPathComponent() }
        let data = try Data(contentsOf: url.appendingPathComponent("tests/fixtures/visual-block-style-parity/v1.json"))
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let item = try XCTUnwrap((root["cases"] as? [[String: Any]])?.first { $0["name"] as? String == name })
        let block = try JSONDecoder().decode([String: JSONValue].self,
                                             from: JSONSerialization.data(withJSONObject: try XCTUnwrap(item["block"])))
        let clip = try RecipeJSON.decoder().decode(TimelineClip.self,
                                                   from: JSONSerialization.data(withJSONObject: try XCTUnwrap(item["clip"])))
        return (block, clip)
    }

    /// A phone edit holding the parity fixture's plain block (`overlay_plain` or `fullscreen_plain`).
    private func session(style: Bool, plain: String = "overlay_plain", card: Bool = false) throws -> NativeEditorSession {
        var draft = NativeEditorUITestFixtures.captionVisuals
        var document = EditorDocument(snapshot: draft.serverSnapshot)
        let raw = try parityCase(plain).block
        document.visualBlocks = [EditorVisualBlock(id: "layer", kind: "media", startS: 1, endS: 3, raw: raw)]
        if card {
            document.mediaOverlays = [.init(id: "card", startS: 0, endS: 2, kind: "image",
                raw: ["kind": .string("image"), "display_mode": .string("fullscreen"),
                      "entrance_token": .string("none"), "exit_token": .string("none")])]
        }
        draft.serverSnapshot = document.encodeSnapshot()
        var capabilities: [String: JSONValue] = ["visual_blocks": .bool(true), "overlays": .bool(true), "media_overlays": .bool(true)]
        if style { capabilities["visual_block_style"] = .bool(true) }
        if card { capabilities["media_overlay_style"] = .bool(true) }
        draft.serverSnapshot["editor_capabilities"] = .object(capabilities)
        return NativeEditorSession(draft: draft)
    }

    private func savedStyle(_ session: NativeEditorSession) -> [String: JSONValue]? {
        session.document.visualBlocks.first { $0.id == "layer" }?.raw["editor_style"]?.objectValue
    }

    func testAnimationOpensOnAnAddedPhotoOnlyWhereTheServerOffersIt() throws {
        let closed = try session(style: false)
        XCTAssertFalse(closed.canStyleVisual(block))
        let before = closed.document
        closed.setVisualEditorStyle(block, key: "animation", value: .object(["entrance": .string("fade")]), animationPhase: "entrance")
        closed.setVisualEditorStyle(block, key: "zoom", value: .number(2))
        XCTAssertEqual(closed.document, before, "an older server or a closed gate: nothing changes")

        for plain in ["overlay_plain", "fullscreen_plain"] {
            let open = try session(style: true, plain: plain)
            XCTAssertTrue(open.canStyleVisual(block), plain)
            XCTAssertFalse(open.canEdit("visual_editor_style"), "\(plain): the fit stays closed")
            XCTAssertFalse(open.canRotateVisual(block), "\(plain): so does the angle")
            let loaded = open.document
            open.setVisualEditorStyle(block, key: "fit_mode", value: .string("cover"))
            open.setVisualEditorStyle(block, key: "rotation_deg", value: .number(30))
            XCTAssertEqual(open.document, loaded, "\(plain): only zoom and animation are written")
        }
    }

    func testFadeInAndSlideOutAreSavedReopenAndUndoAsOneStepEach() throws {
        let session = try session(style: true)
        let loaded = session.document
        session.setVisualEditorStyle(block, key: "animation", value: animation("fade"), animationPhase: "entrance")
        let entered = session.document
        session.setVisualEditorStyle(block, key: "animation", value: animation("fade", "slide"), animationPhase: "exit")
        let finished = session.document

        let saved = try XCTUnwrap(savedStyle(session))
        XCTAssertEqual(saved["animation"]?.objectValue?["entrance"], .string("fade"))
        XCTAssertEqual(saved["animation"]?.objectValue?["exit"], .string("slide"))
        let raw = try XCTUnwrap(session.document.visualBlocks.first?.raw)
        XCTAssertEqual(raw["transition_in"], .string("cut"), "the animation replaces the old fade token, which Save refuses")
        XCTAssertEqual(raw["transition_out"], .string("cut"))
        XCTAssertEqual(session.document.visualBlocks.first?.startS, 1, "timing is untouched")
        XCTAssertEqual(session.document.visualBlocks.first?.endS, 3)

        let reopened = EditorDocument(snapshot: session.document.encodeSnapshot())
        XCTAssertEqual(reopened.visualBlocks.first?.raw["editor_style"], .object(saved), "reopen shows the same animation")

        session.undo()
        XCTAssertEqual(session.document, entered)
        session.undo()
        XCTAssertEqual(session.document, loaded)
        session.redo(); session.redo()
        XCTAssertEqual(session.document, finished)

        session.setVisualBlockDisplayMode(id: "layer", mode: "fullscreen")
        XCTAssertEqual(savedStyle(session), saved, "going full screen keeps the animation")
    }

    /// The editor writes exactly the style the server compiled from, and the preview places the block exactly where the
    /// server's clip puts it, on top and full screen.
    func testThePreviewPlacesTheAnimatedBlockExactlyLikeTheServer() throws {
        for (plain, animated, exit) in [("overlay_plain", "overlay_fade_in_slide_out", "slide"),
                                         ("fullscreen_plain", "fullscreen_fade_in_fade_out", "fade")] {
            let session = try session(style: true, plain: plain)
            session.setVisualEditorStyle(block, key: "animation", value: animation("fade"), animationPhase: "entrance")
            session.setVisualEditorStyle(block, key: "animation", value: animation("fade", exit), animationPhase: "exit")
            let server = try parityCase(animated)
            XCTAssertEqual(savedStyle(session).map(JSONValue.object), server.block["editor_style"], animated)

            let fingerprint = AssetFingerprint(hex: String(repeating: "a", count: 64), byteCount: 100)
            let video = ResolvedEditorSource(clipIndex: 0, mediaID: "original",
                asset: MediaAsset(id: "local", relativePath: "original.mp4", fingerprint: fingerprint, duration: 4),
                url: URL(fileURLWithPath: "/fixture/original.mp4"))
            let photo = ResolvedEditorSource(clipIndex: -1, mediaID: "photo",
                asset: MediaAsset(id: "photo", relativePath: "photo.png", fingerprint: fingerprint),
                url: URL(fileURLWithPath: "/fixture/photo.png"))
            let clip = EditorClip(id: UUID(), assetID: UUID(), sourceClipIndex: 0, start: 0, end: 4,
                trimIn: 0, trimOut: 4, sourceDuration: 4, slotID: "slot")
            let document = EditorDocument(clips: [.init(id: "slot", clipIndex: 0, inS: 0, durationS: 4)],
                visualBlocks: session.document.visualBlocks)
            let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
            let recipe = try compiler.compile(document: document, clips: [clip], items: [], sources: [0: video],
                mediaSources: ["visual:layer:layer": photo]).recipe
            let placed = try XCTUnwrap(recipe.tracks.first(where: { $0.kind == .overlay })?.clips.first, animated)
            XCTAssertEqual(placed.visualPlacement, server.clip.visualPlacement, animated)
            XCTAssertEqual(placed.timelineStart, server.clip.timelineStart, animated)
            XCTAssertEqual(placed.sourceDuration, server.clip.sourceDuration, animated)
            XCTAssertEqual(placed.volume, server.clip.volume, animated)
        }
    }

    func testAFullScreenTalkingCardSaysToPutItOnTopAndTheBlockGateOpensNoCard() throws {
        let session = try session(style: true, card: true)
        let card = EditorSelection(kind: .mediaOverlay, id: "card")
        XCTAssertFalse(session.canStyleVisual(card), "the block capability does not open a Talking card")
        XCTAssertTrue(session.visualStyleNeedsOnTop(card))
        XCTAssertFalse(session.visualStyleNeedsOnTop(block), "a full-screen added photo animates; nothing to explain")
        session.setMediaOverlayDisplayMode(id: "card", mode: "pip")
        XCTAssertTrue(session.canStyleVisual(card))
        XCTAssertFalse(session.visualStyleNeedsOnTop(card))
    }
}
#endif
