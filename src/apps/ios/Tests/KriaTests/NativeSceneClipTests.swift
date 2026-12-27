import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1741: a generated scene that is a clip of a Montage plays whole, muted and between hard cuts in the editor. The
/// rows are the ones the server writes (`scene_clips.add_scene_clip`): no `media_kind`, `slot_id` `scene-<asset uuid>`.
@MainActor
final class NativeSceneClipTests: XCTestCase {
    private static let opening = "scene-0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c01"
    private static let between = "scene-0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c02"

    private static func scene(_ id: String, clipIndex: Int, length: Double) -> EditorTimelineSlot {
        EditorTimelineSlot(id: id, clipIndex: clipIndex, inS: 0, durationS: length, lookPreset: "none",
                           raw: ["slot_id": .string(id), "clip_index": .number(Double(clipIndex)), "in_s": .number(0),
                                 "duration_s": .number(length), "muted": .bool(true), "layout": .string("fullscreen")])
    }

    private static func cut(_ name: String, clipIndex: Int, transition: String = "cut") -> EditorTimelineSlot {
        EditorTimelineSlot(id: name, clipIndex: clipIndex, inS: 0, durationS: 2, transitionAfter: transition,
                           transitionDurationS: transition == "cut" ? nil : 0.3, raw: ["source_duration_s": .number(8)])
    }

    /// scene, a, scene, b, c
    private func session(_ clips: [EditorTimelineSlot]? = nil) -> NativeEditorSession {
        let open = EditorCapability(editable: true)
        let document = EditorDocument(clips: clips ?? [
            Self.scene(Self.opening, clipIndex: 3, length: 3.2), Self.cut("a", clipIndex: 0),
            Self.scene(Self.between, clipIndex: 4, length: 2.6), Self.cut("b", clipIndex: 1), Self.cut("c", clipIndex: 2),
        ], capabilities: ["timeline": open, "clips.transitions": open, "clips.source_crop": open, "clips.tilt": open, "clips.dim": open,
                          "clips.playback_rate": open, "clips.audio": open, "original_audio": open, "split_screen": open])
        let session = NativeEditorSession()
        session.replaceDocumentForTesting(document)
        return session
    }

    @discardableResult
    private func select(_ slotID: String, in session: NativeEditorSession) throws -> (clip: EditorClip, selection: EditorSelection) {
        let clip = try XCTUnwrap(session.timelineClips.first { $0.slotID == slotID })
        let selection = EditorSelection(kind: .clip, id: clip.id.uuidString)
        session.select(selection)
        return (clip, selection)
    }

    private func ids(_ session: NativeEditorSession) -> [String] { session.document.clips.compactMap(\.id) }
    private func transitions(_ session: NativeEditorSession) -> [String] { session.document.clips.map(\.transitionAfter) }

    func testOnlyAServerSceneIDReadsAsAScene() {
        XCTAssertTrue(Self.scene(Self.opening, clipIndex: 0, length: 3).isSceneClip)
        for id in ["scene-1", "scene-", "scene-segment-0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c01", "cut-0", "0b6f6b0e-3f0a-4c43-9d57-6a1f3b1f2c01"] {
            XCTAssertFalse(EditorTimelineSlot(id: id, clipIndex: 0, inS: 0).isSceneClip, id)
        }
    }

    /// The timeline shows each scene for its own length, never the 3 s a photo gets.
    func testASceneTakesItsOwnLengthOnTheTimeline() throws {
        let session = session()
        XCTAssertEqual(try select(Self.opening, in: session).clip.end, 3.2, accuracy: 1e-6)
        let between = try select(Self.between, in: session).clip
        XCTAssertEqual(between.start, 5.2, accuracy: 1e-6)
        XCTAssertEqual(between.end, 7.8, accuracy: 1e-6)
        XCTAssertFalse(session.isClipAudioOn(clipID: between.id.uuidString))
    }

    func testEveryEditButAMoveLeavesASceneAsItWas() throws {
        let session = session()
        let before = session.document
        let (clip, selection) = try select(Self.between, in: session)
        let id = clip.id.uuidString
        session.seek(to: 6.5)

        XCTAssertFalse(session.beginTrim(clipID: clip.id, edge: .leading))
        XCTAssertFalse(session.beginTrim(clipID: clip.id, edge: .trailing))
        XCTAssertFalse(session.canSplitSelectedClip)
        XCTAssertFalse(session.canDuplicateSelectedClip)
        XCTAssertFalse(session.canCreateSplitScreen, "the playhead is on the scene")
        XCTAssertNotNil(session.wholeVideoUnavailableReason)
        XCTAssertFalse(session.splitScreenSourceChoices.contains { [3, 4].contains($0.clipIndex) })
        for reason in [session.sourceWindowBlockedReason(for: selection), session.speedBlockedReason(for: selection),
                       session.cropBlockedReason(for: selection), session.tiltBlockedReason(for: selection),
                       session.dimBlockedReason(for: selection)] {
            XCTAssertEqual(reason, NativeEditorSession.sceneClipLockedReason)
        }
        session.slideSourceWindow(by: 0.5)
        session.splitSelectedClip()
        session.duplicateSelectedClip()
        session.setClipTiming(clipID: id, inS: 0.4, durationS: 1)
        session.setFootagePlaybackRate(selection, rate: 2)
        session.setClipDim(ClipDim(strength: 0.5), for: selection)
        session.toggleClipAudio(clipID: id)
        session.setClipVolume(clipID: id, volume: 1)
        session.setClipTransition(clipID: id, transition: "crossfade", durationS: 0.3)
        session.replaceSelectedClipSource(clipIndex: 0)
        XCTAssertFalse(session.deleteSelection(selection))
        XCTAssertEqual(session.document, before)
        XCTAssertFalse(session.canUndo, "a refused edit leaves no undo step")
    }

    /// Turning a scene's sound on would have silenced every other clip.
    func testASceneNeverSolosItself() throws {
        let session = session()
        session.transactDocument(section: .mix) { $0.mix["original_level"] = .number(0) }
        let id = try select(Self.opening, in: session).clip.id.uuidString
        session.toggleClipAudio(clipID: id)
        session.setClipVolume(clipID: id, volume: 1)
        XCTAssertEqual(session.document.clips.map { $0.raw["muted"] }, [.bool(true), nil, .bool(true), nil, nil])
    }

    func testAWholeMoveIsOneUndoStepAndKeepsTheRow() throws {
        let session = session()
        let before = session.document
        let clip = try select(Self.opening, in: session).clip
        session.moveClip(id: clip.id, toIndex: 4)
        XCTAssertEqual(ids(session), ["a", Self.between, "b", "c", Self.opening])
        XCTAssertEqual(session.document.clips.last, before.clips.first)
        session.undo()
        XCTAssertEqual(session.document, before)
    }

    /// Cuts stay at their position when a clip moves, so a scene dropped on a crossfade must turn it into a cut.
    func testAMoveOntoACrossfadeKeepsHardCuts() throws {
        let session = session([Self.scene(Self.opening, clipIndex: 3, length: 3.2), Self.cut("a", clipIndex: 0, transition: "crossfade"),
                               Self.cut("b", clipIndex: 1, transition: "crossfade"), Self.cut("c", clipIndex: 2)])
        session.moveClip(id: try select(Self.opening, in: session).clip.id, toIndex: 1)
        XCTAssertEqual(ids(session), ["a", Self.opening, "b", "c"])
        XCTAssertEqual(transitions(session), ["cut", "cut", "crossfade", "cut"])
    }

    func testTransitionsSkipBothEdgesOfAScene() throws {
        let session = session()
        session.setTransitionAcrossVideo(transition: "crossfade", durationS: 0.2)
        XCTAssertEqual(transitions(session), ["cut", "cut", "cut", "crossfade", "cut"], "only b to c touches no scene")
        session.setClipTransition(clipID: "a", transition: "flash", durationS: 0.2)
        XCTAssertEqual(transitions(session), ["cut", "cut", "cut", "crossfade", "cut"])
        XCTAssertNotNil(session.transitionBlockedReason(for: try select("a", in: session).selection))
        XCTAssertNil(session.transitionBlockedReason(for: try select("b", in: session).selection))
    }

    func testWholeVideoDimSkipsScenes() throws {
        let session = session()
        session.applyClipDimToAllClips(ClipDim(strength: 0.5))
        XCTAssertEqual(session.document.clips.map { $0.raw["dim"] != nil }, [false, true, false, true, true])
    }

    /// The other clips keep every tool.
    func testANeighbourStillTrimsSplitsAndGoes() throws {
        let session = session()
        let (clip, selection) = try select("b", in: session)
        XCTAssertTrue(session.beginTrim(clipID: clip.id, edge: .trailing))
        session.updateTrim(by: -0.5)
        session.endTrim()
        XCTAssertEqual(session.document.clips[3].durationS ?? 0, 1.5, accuracy: 1e-6)
        session.seek(to: 8.5)
        XCTAssertTrue(session.canSplitSelectedClip)
        XCTAssertTrue(session.deleteSelection(selection))
        XCTAssertEqual(ids(session), [Self.opening, "a", Self.between, "c"])
    }

    /// The chat places a scene after the editor read its footage, so the draft names a clip the open pool does not list. It must
    /// also arrive as a scene: the draft merge drops the id of any other clip the saved edit does not have.
    func testASceneStagedByTheChatPlaysWithoutReopeningTheEditor() async throws {
        let threadID = UUID(), jobID = UUID()
        let project = BackgroundUploadCoordinator.projectDirectory(threadID)
        let input = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).mp4")
        try FileManager.default.copyItem(at: XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4")), to: input)
        defer { try? FileManager.default.removeItem(at: input) }
        let asset = try await AssetImportCoordinator(project: project).importAsset(from: input)
        let fingerprint = try XCTUnwrap(asset.fingerprint)
        func poolClip(_ index: Int, _ media: String) throws -> NativeEditorSourcePool.Clip {
            try SourceAssetStore(project: project).bind(mediaID: media, original: asset)
            return .init(clipIndex: index, nativeSource: .init(mediaID: media, sourceURL: nil,
                original: OriginalMediaDescriptor(sha256: fingerprint.hex, byteCount: fingerprint.byteCount, durationS: 1,
                    width: 1080, height: 1920, orientationDegrees: 0, hasAudio: true), localRequired: true))
        }
        let own: JSONValue = .object(["slot_id": .string("cut-0"), "clip_index": .number(0), "in_s": .number(0), "duration_s": .number(0.9),
                                      "source_duration_s": .number(1), "removed": .bool(false)])
        let scene: JSONValue = .object(["slot_id": .string(Self.opening), "clip_index": .number(1), "in_s": .number(0), "duration_s": .number(0.8),
                                        "muted": .bool(true), "layout": .string("fullscreen"), "removed": .bool(false),
                                        "look_preset": .string("none"), "transition_after": .string("cut")])
        func draft(_ revision: Int, _ slots: [JSONValue]?) -> DraftSnapshot {
            DraftSnapshot(draftID: "d\(revision)", itemID: "item", variantKey: "variant", draftRevision: revision, snapshotHash: "h", etag: "e",
                baseJobID: jobID.uuidString, baseGenerationID: "generation-1",
                snapshot: slots.map { ["kind": .string("editor"), "schema_version": .number(2), "edit_format": .string("montage"),
                    "editor_payload": .object(["base_generation": .string("generation-1"), "timeline_slots": .array($0),
                                               "sections": .object(["timeline": .array($0)])])] } ?? [:],
                canUndo: slots != nil, createdAt: .now)
        }
        let fake = EditorCommitSpy(draftSnapshot: draft(1, nil), authoritativeVariant: [
            "variant_id": .string("variant"), "render_generation_id": .string("generation-1"), "render_status": .string("ready"),
            "output_url": .string("file:///tmp/kria-scene-clip.mp4"), "render_destination": .string("device"),
            "resolved_archetype": .string("montage"), "user_timeline": .object(["slots": .array([own])]),
            "editor_capabilities": .object(["timeline": .bool(true), "text_elements": .bool(true)]),
        ])
        fake.sourcePoolResult = NativeEditorSourcePool(clips: [try poolClip(0, "footage")], baseGeneration: "generation-1")
        fake.deviceRenderResponse = DeviceRenderStatusResponse(phase: "published", request: DeviceRenderRequest(
            identity: DeviceRenderIdentity(jobID: jobID, variantID: "variant", recipeRevision: 1, recipeDigest: String(repeating: "a", count: 64)),
            recipe: KriaMediaEngine.EditRecipe(assets: [MediaAsset(id: "footage", relativePath: "footage")],
                tracks: [TimelineTrack(id: "video", kind: .video, clips: [TimelineClip(id: "clip", sourceAssetID: "footage", sourceDuration: 0.9)])])),
            publishedGeneration: "generation-1")
        let session = NativeEditorSession()
        await session.load(api: fake, threadID: threadID)
        XCTAssertEqual(session.sourcePreviewState, .ready)

        fake.sourcePoolResult = NativeEditorSourcePool(clips: [try poolClip(0, "footage"), try poolClip(1, "scene")], baseGeneration: "generation-1")
        fake.draftSnapshot = draft(2, [scene, own])
        await session.synchronizePromptRevision()
        let deadline = ContinuousClock.now + .seconds(10)
        while session.sourcePreviewState != .ready || session.displayedSourcePreviewRecipe?.assets.count != 2, .now < deadline {
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertEqual(ids(session), [Self.opening, "cut-0"])
        XCTAssertEqual(session.sourcePreviewState, .ready)
        let recipe = try XCTUnwrap(session.displayedSourcePreviewRecipe)
        XCTAssertEqual(TimelineMath.totalDuration(of: recipe), 1.7, accuracy: 0.04, "the scene opens the preview for its own length")
        let picture = try XCTUnwrap(recipe.tracks.first { $0.kind == .video }?.clips.first)
        XCTAssertEqual(picture.sourceAssetID, "source-1")
        XCTAssertEqual(picture.volume, 0)

        session.undo()
        XCTAssertEqual(ids(session), ["cut-0"], "the editor's Undo takes the scene out, as its lock says")
    }
}
