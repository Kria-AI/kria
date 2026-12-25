#if DEBUG
import Foundation

/// KRI-1890 (`KRIA_GALLERY_CLIP=1` with `-ui-testing-chat` and `KRIA_CHAT_CUTAWAY=1`): one finished video in the Gallery
/// whose edit holds a generated clip, answered at the server's routes so the app's own Gallery open path runs: the
/// library row, the playback link, `open-in-editor`, the job status with the clip's card, the source pool with the
/// card's file, and the plan item's clips (`CutawayUITestFixture`, the rules of `routes/cutaways.py`). The clip has two
/// versions, the first one shown.
enum GalleryClipUITestFixture {
    static let jobID = "6A11E7A0-C11B-4000-8000-000000000001"
    static let itemID = "6a11e7a0-c11b-4000-8000-0000000000a1"
    static let title = "Match day"
    /// The card `CutawayUITestFixture` names in its answers.
    static var cardID: String { ProcessInfo.processInfo.environment["KRIA_EDITOR_CUTAWAY_CARD"] ?? "card-1" }

    static var isEnabled: Bool {
        ProcessInfo.processInfo.arguments.contains("-ui-testing-chat") && ProcessInfo.processInfo.environment["KRIA_GALLERY_CLIP"] == "1"
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var clip = CutawayUITestFixture.start(
        takes: [CutawayUITestFixture.take(0, "ready"), CutawayUITestFixture.take(1, "ready")], active: 0)

    private static func json(_ object: Any, status: Int = 200) -> PerfFixture.Response {
        PerfFixture.Response(status: status, data: (try? JSONSerialization.data(withJSONObject: object)) ?? Data())
    }

    private static var variant: [String: Any] {
        let slots: [[String: Any]] = [(4.6, 0), (6.0, 1), (4.6, 2)].map { duration, index in
            ["slot_id": "s\(index)", "clip_index": index, "in_s": 0, "duration_s": 2, "source_duration_s": duration, "removed": false]
        }
        let card: [String: Any] = ["id": cardID, "kind": "video", "display_mode": "fullscreen", "position": "custom",
                                   "src_gcs_path": "users/fixture/plan/\(itemID)/cutaways/take-0.mp4", "start_s": 2, "end_s": 4,
                                   "clip_trim_start_s": 0, "x_frac": 0.5, "y_frac": 0.4, "scale": 1, "z": 1,
                                   "entrance_token": "none", "exit_token": "none"]
        return ["variant_id": "montage", "render_generation_id": "gen-1", "render_status": "ready", "duration_s": 6.0,
                "output_url": PerfFixture.editorRenderURL, "resolved_archetype": "montage",
                "editor_capabilities": ["timeline": true, "text_elements": true, "mix": false, "media_overlays": ["editable": true]],
                "user_timeline": ["slots": slots], "media_overlays": [card]]
    }

    private static var timeline: [String: Any] {
        let clips: [[String: Any]] = PerfFixture.editorSourceFiles.indices.map { index in
            ["clip_index": index, "native_source": ["media_id": "clip-\(index)", "source_url": "https://\(PerfSourceURLProtocol.host)/clip\(index).mp4",
                                                    "original": NSNull(), "local_required": false] as [String: Any]]
        }
        let asset: [String: Any] = ["id": cardID, "kind": "media_overlay", "media_id": "gallery-clip-take-0",
                                    "source_url": "https://\(PerfSourceURLProtocol.host)/clip1.mp4"]
        return ["base_generation": "gen-1", "clips": clips, "slots": [], "native_assets": [asset]]
    }

    private static func body(of request: URLRequest) -> [String: Any] {
        var data = request.httpBody ?? Data()
        if data.isEmpty, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                data.append(buffer, count: count)
            }
        }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
    }

    static func respond(_ request: URLRequest) -> PerfFixture.Response? {
        guard isEnabled, let path = request.url?.path else { return nil }
        let parts = path.split(separator: "/").map(String.init)
        let method = request.httpMethod ?? "GET"
        let job = parts.count >= 2 && parts[1].caseInsensitiveCompare(jobID) == .orderedSame
        switch (method, parts.count, parts.first, parts.last) {
        case ("GET", 2, "me", "jobs"):
            return json(["jobs": [["id": jobID, "title": title, "status": "ready", "output_variant_id": "montage",
                                   "poster_url": "https://\(PerfPosterURLProtocol.host)/\(jobID).jpg", "poster_status": "ready",
                                   "output_url": PerfFixture.editorRenderURL, "content_plan_item_id": itemID,
                                   "created_at": "2026-12-20T10:00:00Z"]], "next_cursor": NSNull()])
        case ("GET", 4, "me", "playback-url") where parts[2].caseInsensitiveCompare(jobID) == .orderedSame:
            return json(["video_url": PerfFixture.editorRenderURL])
        case ("POST", 4, "me", "open-in-editor") where parts[2].caseInsensitiveCompare(jobID) == .orderedSame:
            return json(["plan_item_id": itemID, "variant_id": "montage", "creation_thread_id": NSNull()])
        case ("GET", 3, "generative-jobs", "status") where job:
            return json(["variants": [variant]])
        case ("GET", 5, "generative-jobs", "timeline") where job:
            return json(timeline)
        default:
            break
        }
        guard parts.count >= 3, parts[0] == "plan-items", parts[1] == itemID, parts[2] == "cutaways" else { return nil }
        let sent = body(of: request)
        return lock.withLock {
            let reply = CutawayUITestFixture.respond(method: method, path: Array(parts.dropFirst(3)), body: sent,
                                                     features: request.value(forHTTPHeaderField: KriaClientProtocolContract.featuresHeader), clip: &clip)
            return json(reply.1, status: reply.0)
        }
    }
}
#endif
