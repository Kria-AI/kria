#if DEBUG
import Foundation

/// KRI-1741 (`KRIA_CHAT_SCENE_MONTAGE=1` with `KRIA_CHAT_SCENE_SETS=1` and `KRIA_EDITOR_FIXTURE=1`): a Montage whose scenes
/// are clips of its sequence, in the shapes the server writes (`app/services/scene_clips.py`): the draft row
/// `scene-<asset uuid>`, muted, hard cuts, as long as the scene's own file. That is the bundled 6 s Istanbul clip, so
/// a clip drawn at a photo's 3 s fails the test. Her own two clips are the bundled montage, 2 s each.
///
/// Like the server, the editor is offered scene clips only by a build that names `sceneClips`, and a Save that changes
/// a scene's row or puts a transition on its edge is a 422. `KRIA_CHAT_SCENE_MONTAGE=ungated` answers as the
/// server does while the gate is closed.
enum SceneClipUITestFixture {
    private static let environment = ProcessInfo.processInfo.environment
    static var isEnabled: Bool { environment["KRIA_CHAT_SCENE_MONTAGE"] != nil && SceneSetUITestFixture.isEnabled }
    private static var offers: Bool { environment["KRIA_CHAT_SCENE_MONTAGE"] == "1" }

    /// The scene's file: bundled clip 1 (`PerfFixture.editorSourceFiles`), listed as the revision's source 3.
    private static let sceneSource = 3
    static let sceneSeconds = 6.0
    private static let lock = NSLock()
    nonisolated(unsafe) private static var slots = [clip("clip-a", source: 0, start: 0), clip("clip-b", source: 2, start: 2)]
    nonisolated(unsafe) private static var savedSlots = slots
    nonisolated(unsafe) private static var revision = 0
    nonisolated(unsafe) private static var saves = 0
    private static var generation: String { "gen-\(saves + 1)" }

    static func offersClips(_ features: String?) -> Bool {
        offers && (features ?? "").split(separator: ",").contains("sceneClips")
    }

    private static func clip(_ id: String, source: Int, start: Double) -> [String: Any] {
        ["slot_id": id, "clip_index": source, "in_s": start, "duration_s": 2.0, "removed": false, "transition_after": "cut",
         "look_preset": "none", "layout": "fullscreen", "muted": false]
    }

    private static func isScene(_ slot: [String: Any]) -> Bool { (slot["slot_id"] as? String)?.hasPrefix("scene-") == true }

    /// `place_clip`: the scene opens the video, as one draft revision. Nil when it already has one (`no_room`).
    static func place() -> (id: String, start: Double, length: Double)? {
        lock.withLock {
            guard !slots.contains(where: isScene) else { return nil }
            let id = "scene-" + UUID().uuidString.lowercased()
            var row = clip(id, source: sceneSource, start: 0)
            row["duration_s"] = sceneSeconds
            row["muted"] = true
            slots.insert(row, at: 0)
            revision += 1
            return (id, 0, sceneSeconds)
        }
    }

    /// The scene set's Undo: exactly that slot goes, as one draft revision.
    static func remove(_ id: String) {
        lock.withLock {
            slots.removeAll { $0["slot_id"] as? String == id }
            revision += 1
        }
    }

    private static func json(_ object: Any, status: Int = 200) -> PerfFixture.Response {
        PerfFixture.Response(status: status, data: (try? JSONSerialization.data(withJSONObject: object)) ?? Data())
    }

    private static func seconds(_ slots: [[String: Any]]) -> Double { slots.reduce(0) { $0 + ($1["duration_s"] as? Double ?? 0) } }

    static func respond(_ request: URLRequest) -> PerfFixture.Response? {
        guard isEnabled, let path = request.url?.path else { return nil }
        let parts = path.split(separator: "/").map(String.init)
        let features = request.value(forHTTPHeaderField: KriaClientProtocolContract.featuresHeader)
        return lock.withLock { () -> PerfFixture.Response? in
            switch (request.httpMethod ?? "GET", parts.count, parts.first, parts.last) {
            case ("GET", 3, "generative-jobs", "status"):
                var capabilities: [String: Any] = ["timeline": true, "text_elements": true, "mix": false]
                if offersClips(features) { capabilities["scene_clips"] = true }
                return json(["variants": [[
                    "variant_id": "original_text", "render_generation_id": generation, "render_status": "ready",
                    "duration_s": seconds(savedSlots), "output_url": PerfFixture.editorRenderURL, "resolved_archetype": "guided_story",
                    "editor_capabilities": capabilities,
                ] as [String: Any]]])
            case ("GET", 3, "creation-threads", "draft"):
                guard revision > 0 else { return json(["detail": "No draft"], status: 404) }
                return json(["draft_id": "scene-clips", "item_id": parts[1], "variant_key": "original_text", "draft_revision": revision,
                             "snapshot_hash": "scene-clips-\(revision)", "etag": "scene-clips-\(revision)", "base_job_id": parts[1],
                             "base_generation_id": generation,
                             "snapshot": ["kind": "editor", "editor_payload": [
                                "editor_state_version": 2, "base_generation": generation, "timeline_slots": slots,
                                "sections": ["timeline_slots": slots],
                             ] as [String: Any]] as [String: Any],
                             "can_undo": false, "created_at": "2026-12-01T10:00:00Z"])
            case ("GET", 5, "generative-jobs", "timeline"):
                // Every source of the revision, a scene that is still only in the draft included.
                let files = [0: 0, 1: 1, 2: 2].merging(slots.contains(where: isScene) ? [sceneSource: 1] : [:]) { $1 }
                let clips = files.sorted { $0.key < $1.key }.map { index, file -> [String: Any] in
                    ["clip_index": index, "native_source": [
                        "media_id": "clip-\(index)", "source_url": "https://\(PerfSourceURLProtocol.host)/clip\(file).mp4",
                        "original": NSNull(), "local_required": false, "object_generation": "1",
                    ] as [String: Any]]
                }
                return json(["base_generation": generation, "clips": clips, "slots": savedSlots, "native_assets": []])
            case ("POST", 5, "plan-items", "editor-commit"):
                return commit(request)
            default:
                return nil
            }
        }
    }

    private static func commit(_ request: URLRequest) -> PerfFixture.Response {
        let body = (try? JSONSerialization.jsonObject(with: PerfEditorSaveState.bodyData(request))) as? [String: Any] ?? [:]
        guard body["base_generation"] as? String == generation else { return json(["detail": "baseline_conflict"], status: 409) }
        let sent = (body["timeline_slots"] as? [[String: Any]] ?? []).filter { $0["removed"] as? Bool != true }
        for scene in slots where isScene(scene) {
            // A Save without it is taken: the editor's Undo took it out (M7).
            guard let at = sent.firstIndex(where: { $0["slot_id"] as? String == scene["slot_id"] as? String }) else { continue }
            guard sent[at]["duration_s"] as? Double == scene["duration_s"] as? Double, sent[at]["in_s"] as? Double == 0 else {
                return json(["detail": ["code": "length_changed", "message": "A generated scene keeps its length."]], status: 422)
            }
            guard sent[at]["muted"] as? Bool == true, (sent[at]["transition_after"] as? String ?? "cut") == "cut",
                  at == 0 || (sent[at - 1]["transition_after"] as? String ?? "cut") == "cut" else {
                return json(["detail": ["code": "scene_hard_cut", "message": "A generated scene keeps its hard cuts."]], status: 422)
            }
        }
        slots = sent
        savedSlots = sent
        saves += 1
        revision = 0
        return json(["ok": true, "generation": generation, "sections": ["timeline": true], "revision_number": saves,
                     "revision_hash": "scene-clips-saved-\(saves)", "expected_duration_s": seconds(sent)])
    }
}
#endif
