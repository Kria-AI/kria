#if DEBUG
import AVFoundation
import CryptoKit
import Foundation
import KriaMediaEngine
import SwiftData
import SwiftUI

/// Knobs that make the offline fixtures behave like a slow, large, real account, so launch, screen-open and
/// scroll work can be measured without a backend. Only `KriaPerfUITests` and `scripts/ios/bench.sh` set them.
///
/// | Environment variable             | Effect                                                                         |
/// |----------------------------------|--------------------------------------------------------------------------------|
/// | `KRIA_FIXTURE_LATENCY_MS`        | every fixture response arrives this late; requests overlap like on a network    |
/// | `KRIA_FIXTURE_FULL_PROJECTION_MS`| extra delay on `GET /creation-threads/<id>?projection=full` (server lock/repair)|
/// | `KRIA_CHAT_SEED_THREADS`         | the account already has this many chats (newest first, paged by `limit/cursor`) |
/// | `KRIA_CHAT_LONG_HISTORY`         | `1` = 24 messages (legacy), any other integer = that many, in every chat        |
/// | `KRIA_CHAT_MIXED_HISTORY`        | a new chat is a Montage chat of mixed row heights: `100` = about 100 events, `first` = clips, no message; `ask` = a short Talking chat ending on an open question (KRI-1846) |
/// | `KRIA_CHAT_MIXED_EARLY_ASK`      | `1` = that long chat holds an open question twelve replies above its end (KRI-1894) |
/// | `KRIA_CHAT_MIXED_THOUGHTS`       | `1` = under each request of that long chat, "Thought for 3s" (KRI-1846)         |
/// | `KRIA_CHAT_MIXED_PLAIN_ASK`      | `1` = the question `ask` ends on is the older kind, with plain options under its text (KRI-1846) |
/// | `KRIA_CHAT_READS_STALL`          | reads of a reopened chat (KRI-1846): `reopened` = never answered, `after-first` = only its first full read is, `first-drops` = all but that one are |
/// | `KRIA_CHAT_SAVED_COPY`           | the transcript saved on the phone (KRI-1846): `none` = there is none, `late` = it is read only after the server answered |
/// | `KRIA_FIXTURE_EXPIRED_TOKEN`     | the stored session is expired: first request 401s until `auth/mobile/refresh`   |
/// | `KRIA_GALLERY_ITEMS`             | the library holds this many finished videos, paged 60 at a time                  |
/// | `KRIA_FIXTURE_UPLOAD_TICKS`      | `1` = an upload reports progress ten times a second                             |
/// | `KRIA_PERF_DISK_STORE`           | `1` = SwiftData/transcript cache live on disk so a second launch starts warm    |
/// | `KRIA_PERF_COUNTERS`             | `1` = show the invisible `perf-counters` element (request/rebuild/fetch counts)  |
/// | `KRIA_EDITOR_FIXTURE`            | `1` = seeded chats have a finished render the editor can open: job status, timeline, three source clips |
/// | `KRIA_EDITOR_TIMELINE_DELAY_MS`  | delay only editor source-pool responses while real preparation is pending |
/// | `KRIA_EDITOR_CHANGED_HANDOFF`    | `1` = a completing followup changes the same target's title/generation; encoded render stays pending |
/// | `KRIA_FIXTURE_CAPABILITIES_DELAY_MS` | every `GET /creation-threads/capabilities`, the first included, answers this much later |
/// | `KRIA_FIXTURE_OFFLINE`           | `1` = no request gets a response (`notConnectedToInternet`), as with no connection |
/// | `KRIA_FIXTURE_GALLERY_LIST_DELAY_MS` | every `GET /me/jobs` answers this much later |
/// | `KRIA_CHAT_SEED_MEDIA`           | every seeded chat has this many attached clips whose thumbnails load from the network, re-signed on every read |
/// | `KRIA_EDITOR_SAVE_FIXTURE`       | `1` = the editor fixture has one text element and accepts Save (`editor-commit`): each Save is a new generation |
/// | `KRIA_EDITOR_KEEP_PREVIEW_ON_SAVE` | `0` = the server does not announce `editor_keep_preview_on_save`: every Save rebuilds the preview |
/// | `KRIA_EDITOR_DISK_FIRST_OPEN`    | `0` = the server does not announce `editor_disk_first_open`: every open reads the server first |
/// | `KRIA_EDITOR_LOCAL_SOURCES`      | `1` = the editor's source clips are originals on this phone (`local_required`), bound in the project's source store |
/// | `KRIA_FIXTURE_UPLOAD_BENCH`      | `1` = the upload bench: `perf-pick-five` picks five clips through the app's own pipeline (see `PerfUploadBench`) |
/// | `KRIA_FIXTURE_UPLINK_KBPS`       | the storage PUT takes its bytes at this rate, one upload's bytes at a time; unset = no pacing |
/// | `KRIA_FIXTURE_PUT_HOLD_MS`       | every storage PUT is held this long first (storage that accepts nothing yet) |
/// | `KRIA_FIXTURE_RESERVE_DELAY_MS`  | the first `POST .../upload-urls` answers this much later (see `PerfUploadBench.reserveHold`) |
/// | `KRIA_FIXTURE_EXPORT_HOLD_MS`    | every Photos export stand-in takes this much longer (an asset still in iCloud) |
/// | `KRIA_FIXTURE_UNTICK_AFTER_MS`   | the bench un-chooses its first clip this long after the pick |
///
/// `-perf-reset` wipes the disk store on launch.
enum PerfFixture {
    private static let env = ProcessInfo.processInfo.environment

    static var latencyMS: Int { Int(env["KRIA_FIXTURE_LATENCY_MS"] ?? "") ?? 0 }
    static var fullProjectionMS: Int { Int(env["KRIA_FIXTURE_FULL_PROJECTION_MS"] ?? "") ?? 0 }
    static var editorTimelineMS: Int { Int(env["KRIA_EDITOR_TIMELINE_DELAY_MS"] ?? "") ?? 0 }
    static var capabilitiesDelayMS: Int { Int(env["KRIA_FIXTURE_CAPABILITIES_DELAY_MS"] ?? "") ?? 0 }
    static var offline: Bool { env["KRIA_FIXTURE_OFFLINE"] == "1" }
    static var galleryListDelayMS: Int { Int(env["KRIA_FIXTURE_GALLERY_LIST_DELAY_MS"] ?? "") ?? 0 }
    static var seedMediaCount: Int { Int(env["KRIA_CHAT_SEED_MEDIA"] ?? "") ?? 0 }
    static var editorSaveFixture: Bool { editorFixture && env["KRIA_EDITOR_SAVE_FIXTURE"] == "1" }
    static var editorLocalSources: Bool { editorFixture && env["KRIA_EDITOR_LOCAL_SOURCES"] == "1" }
    static var uploadBench: Bool { env["KRIA_FIXTURE_UPLOAD_BENCH"] == "1" }
    static var uplinkKbps: Int { Int(env["KRIA_FIXTURE_UPLINK_KBPS"] ?? "") ?? 0 }
    static var putHoldMS: Int { Int(env["KRIA_FIXTURE_PUT_HOLD_MS"] ?? "") ?? 0 }
    static var reserveDelayMS: Int { Int(env["KRIA_FIXTURE_RESERVE_DELAY_MS"] ?? "") ?? 0 }
    static var exportHoldMS: Int { Int(env["KRIA_FIXTURE_EXPORT_HOLD_MS"] ?? "") ?? 0 }
    static var untickAfterMS: Int? { Int(env["KRIA_FIXTURE_UNTICK_AFTER_MS"] ?? "") }
    static var seedThreadCount: Int { Int(env["KRIA_CHAT_SEED_THREADS"] ?? "") ?? 0 }
    static var galleryItemCount: Int { Int(env["KRIA_GALLERY_ITEMS"] ?? "") ?? 0 }
    static var expiredToken: Bool { env["KRIA_FIXTURE_EXPIRED_TOKEN"] == "1" }
    static var uploadTicks: Bool { env["KRIA_FIXTURE_UPLOAD_TICKS"] == "1" }
    static var diskStore: Bool { env["KRIA_PERF_DISK_STORE"] == "1" }
    /// `KRIA_PERF_COUNTERS=1` mounts the invisible `perf-counters` readout over the chat fixture.
    static var countersProbe: Bool { env["KRIA_PERF_COUNTERS"] == "1" }
    /// `KRIA_EDITOR_FIXTURE=1`: seeded chats are ready, and the editor's own requests are answered (see `editorResponse`).
    static var editorFixture: Bool { env["KRIA_EDITOR_FIXTURE"] == "1" }
    static var resetRequested: Bool { ProcessInfo.processInfo.arguments.contains("-perf-reset") }

    /// `KRIA_CHAT_LONG_HISTORY`: `1` keeps the 24 messages drawer tests rely on; any other integer is a message count.
    static var longHistoryCount: Int? {
        guard let raw = env["KRIA_CHAT_LONG_HISTORY"], let value = Int(raw), value > 0 else { return nil }
        return value == 1 ? 24 : value
    }

    /// `KRIA_CHAT_MIXED_HISTORY` (KRI-1846): a new chat opens as a Montage chat of mixed row heights (see
    /// `ChatUITestTransport.mixedHistory`). An integer is about that many events; `first` is a new chat with clips
    /// added and no message yet; `ask` is a short Talking chat that ends on an open question.
    enum MixedHistory: Equatable {
        case long(Int)
        case firstMessage
        case openQuestion
    }

    static var mixedHistory: MixedHistory? {
        guard let raw = env["KRIA_CHAT_MIXED_HISTORY"] else { return nil }
        if raw == "first" { return .firstMessage }
        if raw == "ask" { return .openQuestion }
        return Int(raw).flatMap { $0 > 0 ? .long($0) : nil }
    }

    /// `KRIA_CHAT_MIXED_EARLY_ASK=1` (KRI-1894): the long mixed chat ends on a question still open, twelve replies back.
    static var mixedHistoryAsksEarly: Bool { env["KRIA_CHAT_MIXED_EARLY_ASK"] == "1" }

    /// `KRIA_CHAT_MIXED_THOUGHTS=1` (KRI-1846): each request of the long mixed chat has finished thoughts under it.
    static var mixedHistoryThinks: Bool { env["KRIA_CHAT_MIXED_THOUGHTS"] == "1" }

    // MARK: Latency

    /// How long a fixture response is held back: the base latency, plus the full-projection cost on that one route.
    static func delay(for request: URLRequest) -> TimeInterval {
        var milliseconds = latencyMS
        if fullProjectionMS > 0, isFullProjectionRead(request) { milliseconds += fullProjectionMS }
        if capabilitiesDelayMS > 0, request.url?.path == "/creation-threads/capabilities" { milliseconds += capabilitiesDelayMS }
        if galleryListDelayMS > 0, request.url?.path == "/me/jobs" { milliseconds += galleryListDelayMS }
        if editorFixture, editorTimelineMS > 0, (request.httpMethod ?? "GET") == "GET", let url = request.url {
            let parts = url.path.split(separator: "/")
            if parts.count == 5, parts[0] == "generative-jobs", parts[2] == "variants", parts[4] == "timeline" {
                milliseconds += editorTimelineMS
            }
        }
        if editorChangedHandoff, request.httpMethod == "GET", let url = request.url {
            let parts = url.path.split(separator: "/").map(String.init)
            if parts.count == 5, parts[0] == "generative-jobs", parts[4] == "timeline",
               PerfEditorHandoffState.shared.hasChanged(parts[1]) {
                // Delay the actual updated source-pool response, never session readiness.
                milliseconds += 12_000
            }
        }
        return TimeInterval(milliseconds) / 1000
    }

    /// The hold a slow-route knob actually put on a request, written when the response is scheduled (a build that no
    /// longer waits for the answer may end the run before it arrives): `capabilities.delayMs`, `gallery.listDelayMs`.
    static func recordScheduledDelay(_ request: URLRequest, seconds: TimeInterval) {
        guard countersProbe else { return }
        let key = switch request.url?.path ?? "" {
        case "/creation-threads/capabilities" where capabilitiesDelayMS > 0: "capabilities.delayMs"
        case "/me/jobs" where galleryListDelayMS > 0: "gallery.listDelayMs"
        default: ""
        }
        if !key.isEmpty { PerfCounters.shared.setOnce(key, Int(seconds * 1000)) }
    }

    static func isFullProjectionRead(_ request: URLRequest) -> Bool {
        guard (request.httpMethod ?? "GET") == "GET", let url = request.url else { return false }
        let parts = url.path.split(separator: "/")
        guard parts.count == 2, parts[0] == "creation-threads", UUID(uuidString: String(parts[1])) != nil else { return false }
        return URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?
            .contains { $0.name == "projection" && $0.value == "full" } ?? false
    }

    // MARK: Responses owned by the perf fixture

    struct Response {
        let status: Int
        let data: Data
        var headers: [String: String] = [:]
    }

    /// The perf fixture answers these routes itself; everything else falls through to `CreationChatFixture`.
    static func respond(_ request: URLRequest) -> Response? {
        guard let url = request.url else { return nil }
        let path = url.path
        let method = request.httpMethod ?? "GET"
        let query = Dictionary(
            (URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []).map { ($0.name, $0.value ?? "") },
            uniquingKeysWith: { first, _ in first }
        )

        if expiredToken {
            if path == "/auth/mobile/refresh", method == "POST" { return PerfTokenState.shared.rotate() }
            if path == "/auth/mobile/me" {
                guard PerfTokenState.shared.accepts(request) else { return unauthorized }
                return json([
                    "id": "perf-user", "email": "perf@kria.test", "name": "Perf creator",
                    "onboarding_status": "complete", "linked_providers": ["google"],
                ])
            }
            if !PerfTokenState.shared.accepts(request) { return unauthorized }
        }
        if editorSaveFixture, method == "POST", let response = PerfEditorSaveState.shared.commit(request) { return response }
        if editorFixture, method == "GET", let response = editorResponse(path: path) { return response }
        if method == "GET", path == "/creation-threads", seedThreadCount > 0 {
            return seededThreadList(query: query)
        }
        if method == "GET", path == "/me/jobs", galleryItemCount > 0 {
            Perf.mark("fixture.jobs.sent")
            return galleryPage(query: query)
        }
        return nil
    }

    // MARK: Editor

    /// The finished render the editor plays first: a bundled clip, as a `file://` URL (AVPlayer's network stack is not
    /// interceptable, so an https URL would fail and trigger retries that are not what is being measured).
    static var editorRenderURL: String {
        Bundle.main.url(forResource: "montage", withExtension: "mp4")?.absoluteString ?? "file:///missing.mp4"
    }
    /// Three source clips per project: the bundled montage, the bundled Istanbul clip, and the montage again.
    static let editorSourceFiles = ["montage", "istanbul", "montage"]
    /// As on the server with `EDITOR_SOURCE_IDENTITY_CACHE_ENABLED`: each source URL is pinned to an object version
    /// and says which. The bundled clips never change, so every version is "1".
    static var sourceIdentityCache: Bool { editorFixture && env["KRIA_EDITOR_SOURCE_IDENTITY_CACHE"] != "0" }
    static var editorChangedHandoff: Bool { editorFixture && env["KRIA_EDITOR_CHANGED_HANDOFF"] == "1" }

    /// One opt-in, same-target authoritative edit. No encoded output is fabricated for the new title.
    static func completeEditorHandoff(threadID: String) {
        guard editorChangedHandoff, seededIndex(of: threadID) != nil else { return }
        PerfEditorHandoffState.shared.complete(threadID)
    }

    static func handoffVariant(threadID: String) -> [String: Any] {
        let changed = PerfEditorHandoffState.shared.hasChanged(threadID)
        var variant: [String: Any] = [
            "variant_id": "montage", "render_generation_id": changed ? "gen-2" : "gen-1",
            "render_status": changed ? "rendering" : "ready", "duration_s": 6.0, "resolved_archetype": "montage",
            "editor_capabilities": ["timeline": true, "text_elements": true, "mix": false],
            "user_timeline": ["slots": editorSourceFiles.indices.map { index in
                ["slot_id": "s\(index)", "clip_index": index, "in_s": 0, "duration_s": 2,
                 "source_duration_s": index == 1 ? 6.0 : 4.6, "removed": false] as [String: Any]
            }],
            "text_elements": [["id": "00000000-0000-4000-8000-000000000100",
                "text": changed ? "NEW LISBON TITLE" : "OLD LISBON TITLE",
                "start_s": 0, "end_s": 6, "x_frac": 0.5, "y_frac": 0.4,
                "font_family": "Inter", "size_px": 72, "z": 1] as [String: Any]],
        ]
        if !changed { variant["output_url"] = editorRenderURL }
        return variant
    }

    /// The routes the editor's load path calls beyond the chat's own: job status (the variant and its timeline),
    /// the source pool, and no saved draft.
    private static func editorResponse(path: String) -> Response? {
        let parts = path.split(separator: "/").map(String.init)
        if editorChangedHandoff, parts.count >= 2, seededIndex(of: parts[1]) != nil {
            let changed = PerfEditorHandoffState.shared.hasChanged(parts[1])
            if parts.count == 3, parts[0] == "generative-jobs", parts[2] == "status" {
                return json(["variants": [handoffVariant(threadID: parts[1])]])
            }
            if parts.count == 3, parts[0] == "creation-threads", parts[2] == "draft" {
                return json(["draft_id": "handoff-\(parts[1])", "item_id": parts[1], "variant_key": "montage",
                    "draft_revision": changed ? 1 : 0, "snapshot_hash": changed ? "handoff-2" : "handoff-1",
                    "etag": changed ? "handoff-2" : "handoff-1", "base_job_id": parts[1],
                    "base_generation_id": changed ? "gen-2" : "gen-1", "snapshot": [:] as [String: Any],
                    "can_undo": false, "created_at": "2026-09-10T10:00:00Z"])
            }
        }
        if parts.count == 3, parts[0] == "generative-jobs", parts[2] == "status" {
            let slots: [[String: Any]] = [(4.6, 0), (6.0, 1), (4.6, 2)].map { duration, index in
                ["slot_id": "s\(index)", "clip_index": index, "in_s": 0, "duration_s": 2, "source_duration_s": duration, "removed": false]
            }
            var variant: [String: Any] = [
                "variant_id": "montage", "render_generation_id": "gen-1", "render_status": "ready", "duration_s": 6.0,
                "output_url": editorRenderURL, "resolved_archetype": "montage",
                "editor_capabilities": ["timeline": true, "text_elements": true, "mix": false],
                "user_timeline": ["slots": slots],
            ]
            if env["KRIA_CHAT_EDITOR_OVERLAY_PLAN"] == "1" {
                variant["editor_capabilities"] = ["timeline": true, "text_elements": true, "mix": false, "visual_blocks": ["editable": true]] as [String: Any]
            }
            if editorSaveFixture {
                variant["render_generation_id"] = PerfEditorSaveState.shared.generation(parts[1])
                variant["text_elements"] = PerfEditorSaveState.shared.textElements(parts[1])
            }
            return json(["variants": [variant]])
        }
        if parts.count == 5, parts[0] == "generative-jobs", parts[2] == "variants", parts[4] == "timeline" {
            let clips: [[String: Any]] = editorSourceFiles.indices.map { index in
                let source: [String: Any] = editorLocalSources
                    ? PerfLocalOriginals.shared.nativeSource(threadID: parts[1], index: index)
                    : ["media_id": "clip-\(index)", "source_url": "https://\(PerfSourceURLProtocol.host)/clip\(index).mp4",
                       "original": NSNull(), "local_required": false]
                        .merging(sourceIdentityCache ? ["object_generation": "1"] : [:]) { $1 }
                return ["clip_index": index, "native_source": source]
            }
            let changed = editorChangedHandoff && PerfEditorHandoffState.shared.hasChanged(parts[1])
            let generation = editorSaveFixture ? PerfEditorSaveState.shared.generation(parts[1]) : changed ? "gen-2" : "gen-1"
            return json(["base_generation": generation, "clips": clips, "slots": [], "native_assets": []])
        }
        if parts.count == 3, parts[0] == "creation-threads", parts[2] == "draft" {
            return json(["detail": "No draft"], status: 404)
        }
        return nil
    }

    /// Counts every file the media engine hashes, wherever it does it (the editor hashes whole video files, and how
    /// many bytes is what the benchmark reports; the bundled clips are far too small to show it in time).
    static func installHashObserver() {
        SHA256Fingerprinter.observer = { byteCount in
            PerfCounters.shared.increment("sha256.files")
            PerfCounters.shared.increment("sha256.bytes", by: Int(byteCount))
            if uploadBench, PerfUploadBench.clipsBySize[byteCount] != nil {
                PerfCounters.shared.increment("sha256.pickFiles")
                PerfCounters.shared.increment("sha256.pickBytes", by: Int(byteCount))
            }
        }
    }

    private static var unauthorized: Response {
        Response(status: 401, data: Data(#"{"detail":"Not authenticated"}"#.utf8))
    }

    fileprivate static func json(_ object: Any, status: Int = 200, headers: [String: String] = [:]) -> Response {
        Response(status: status, data: (try? JSONSerialization.data(withJSONObject: object)) ?? Data(), headers: headers)
    }

    // MARK: Seeded chats

    static func seededThreadID(_ index: Int) -> String {
        String(format: "5EED0000-0000-4000-8000-%012d", index)
    }

    private static func timestamp(hoursAgo: Int) -> String {
        let base = Date(timeIntervalSince1970: 1_791_000_000) // 2026-10-03; fixed so lists are stable across runs
        return ISO8601DateFormatter().string(from: base.addingTimeInterval(-Double(hoursAgo) * 3600))
    }

    /// Chat `index` of the seeded account (0 is the newest). Every chat carries the long-history transcript.
    static func seededThread(_ index: Int, runtime: Int, includeEvents: Bool = true) -> [String: Any] {
        let id = seededThreadID(index)
        let count = longHistoryCount ?? 12
        var events: [[String: Any]] = !includeEvents ? [] : (0..<count).map { sequence in
            let isUser = sequence.isMultiple(of: 2)
            return [
                "id": UUID().uuidString, "sequence": sequence, "revision": sequence + 1,
                "role": isUser ? "user" : "assistant",
                "event_type": isUser ? "user_message" : "assistant_response",
                "content": isUser
                    ? "Chat \(index + 1), message \(sequence + 1): keep the laughter at the table and open on the arrival."
                    : "Got it. For chat \(index + 1) I'll open on the arrival, keep the candid reactions, and end on the wide shot. **Anything else?**",
                "payload": [String: Any](), "created_at": timestamp(hoursAgo: index),
            ]
        }
        var state: [String: Any] = ["format": "montage", "edit_format": "montage"]
        var revision = count
        if seedMediaCount > 0 {
            let media: [[String: Any]] = (0..<seedMediaCount).map { item in
                ["media_id": "seed-\(index)-\(item).mp4", "kind": "video", "filename": "Clip \(item + 1).mp4", "duration_s": 5.0,
                 "content_type": "video/mp4",
                 "poster_url": "https://\(PerfPosterURLProtocol.host)/chat-\(index)-\(item).jpg?sig=\(UUID().uuidString)"]
            }
            state["media"] = media
            if includeEvents {
                revision += 1
                events.append([
                    "id": UUID().uuidString, "sequence": count, "revision": revision, "role": "user", "event_type": "media_added",
                    "content": "", "payload": ["media": media, "media_count": media.count], "created_at": timestamp(hoursAgo: index),
                ])
            }
        }
        if includeEvents, let scene = PlacedSceneFixture.event(sequence: events.count, createdAt: timestamp(hoursAgo: index)) {
            events.append(scene)
            revision += 1
        }
        var thread: [String: Any] = [
            "id": id, "title": "Chat \(index + 1)", "status": "active", "revision": revision, "runtime_version": runtime,
            "state": state, "events": events,
            "active_plan_item_id": id, "updated_at": timestamp(hoursAgo: index),
        ]
        if editorFixture {
            // A finished render, so the chat offers "Open editor". The job id is the thread id.
            thread["active_job_id"] = id
            thread["job"] = ["id": id, "status": "ready", "variants": [
                ["variant_id": "montage", "render_status": "ready", "output_url": editorRenderURL],
            ]]
        }
        return thread
    }

    /// The seeded chat a thread id names, if any. Chats are built when first asked for, not up front: building 60 chats
    /// of 200 events on the first request would put hundreds of milliseconds of fixture CPU in front of every
    /// response, and the benchmark would measure the fixture instead of the app.
    static func seededIndex(of id: String) -> Int? {
        guard seedThreadCount > 0, id.uppercased().hasPrefix("5EED0000-0000-4000-8000-"),
              let index = Int(id.suffix(12)), index < seedThreadCount else { return nil }
        return index
    }

    /// `GET /creation-threads`: newest first, `limit` (default 20, max 50) and an opaque `cursor`. The next page's
    /// cursor goes in `X-Next-Cursor`; today's client sends neither, which is exactly how older chats get cut off.
    private static func seededThreadList(query: [String: String]) -> Response {
        let limit = min(max(Int(query["limit"] ?? "") ?? 20, 1), 50)
        let offset = query["cursor"].flatMap { Int($0.dropFirst()) } ?? 0
        let runtime = env["KRIA_CHAT_CREATION_FLOW"] == "v2" ? 2 : 1
        let end = min(offset + limit, seedThreadCount)
        let rows: [[String: Any]] = (offset..<max(offset, end)).map { index in
            seededThread(index, runtime: runtime, includeEvents: false) // list rows carry state, not the transcript
        }
        var headers: [String: String] = [:]
        if end < seedThreadCount { headers["X-Next-Cursor"] = "o\(end)" }
        return json(rows, headers: headers)
    }

    // MARK: Gallery

    static func galleryJobID(_ index: Int) -> String {
        String(format: "6A11E000-0000-4000-8000-%012d", index)
    }

    /// `GET /me/jobs`: `limit` (max 60) and a keyset-style `cursor`. Every response signs poster URLs afresh, so a
    /// poster seen on one fetch has a different URL (same object) on the next, like the real server's V4 signatures.
    private static func galleryPage(query: [String: String]) -> Response {
        let limit = min(max(Int(query["limit"] ?? "") ?? 60, 1), 60)
        let offset = query["cursor"].flatMap { Int($0.dropFirst()) } ?? 0
        let end = min(offset + limit, galleryItemCount)
        let jobs: [[String: Any]] = (offset..<max(offset, end)).map { index in
            let id = galleryJobID(index)
            return [
                "id": id, "title": "Cut \(index + 1)", "status": "ready", "output_variant_id": "montage",
                "poster_url": "https://\(PerfPosterURLProtocol.host)/\(id).jpg?sig=\(UUID().uuidString)",
                "poster_identity": "\(id)-v1", "poster_status": "ready",
                "output_url": "https://\(PerfPosterURLProtocol.host)/\(id).mp4?sig=\(UUID().uuidString)",
                "content_plan_item_id": id, "created_at": timestamp(hoursAgo: index),
            ]
        }
        let nextCursor: Any = end < galleryItemCount ? "o\(end)" : NSNull()
        return json(["jobs": jobs, "next_cursor": nextCursor])
    }
}

/// Holds the expired session `ChatUITestTokenStore` hands out under `KRIA_FIXTURE_EXPIRED_TOKEN`, and issues the
/// fresh one when the client refreshes. Requests carrying the stale token are refused with 401.
final class PerfTokenState: @unchecked Sendable {
    static let shared = PerfTokenState()
    private let lock = NSLock()
    private var session: MobileSession?
    private var rotated = false

    private init() {
        session = MobileSession(accessToken: Self.jwt(expiresIn: -3600, tag: "stale"), refreshToken: "perf-refresh-1", expiresIn: 3600)
    }

    var current: MobileSession? {
        lock.lock(); defer { lock.unlock() }
        return session
    }

    func store(_ new: MobileSession) {
        lock.lock(); defer { lock.unlock() }
        session = new
    }

    func updateSession(_ replacement: MobileSession?, ifCurrent expected: MobileSession) -> SessionStoreUpdate {
        lock.withLock {
            guard session == expected else { return SessionStoreUpdate(applied: false, current: session) }
            session = replacement
            return SessionStoreUpdate(applied: true, current: session)
        }
    }

    func accepts(_ request: URLRequest) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard let header = request.value(forHTTPHeaderField: "Authorization") else { return true } // unauthenticated route
        return rotated && header == "Bearer \(session?.accessToken ?? "")"
    }

    func rotate() -> PerfFixture.Response {
        lock.lock(); defer { lock.unlock() }
        rotated = true
        let session = MobileSession(accessToken: Self.jwt(expiresIn: 3600, tag: "fresh"), refreshToken: "perf-refresh-2", expiresIn: 3600)
        self.session = session
        PerfCounters.shared.increment("auth refresh")
        let body: [String: Any] = ["access_token": session.accessToken, "refresh_token": session.refreshToken, "expires_in": 3600]
        return PerfFixture.Response(status: 200, data: (try? JSONSerialization.data(withJSONObject: body)) ?? Data())
    }

    private static func jwt(expiresIn: Int, tag: String) -> String {
        func encode(_ object: [String: Any]) -> String {
            ((try? JSONSerialization.data(withJSONObject: object)) ?? Data()).base64EncodedString()
                .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
                .replacingOccurrences(of: "=", with: "")
        }
        let exp = Int(Date().timeIntervalSince1970) + expiresIn
        return [encode(["alg": "none", "typ": "JWT"]), encode(["sub": "perf-user", "exp": exp, "tag": tag]), "fixture"].joined(separator: ".")
    }
}

/// Serves the gallery's poster and video URLs (`https://fixture-posters.invalid/<id>.jpg?sig=...`) from a bundled
/// image, with the fixture latency, and counts every one that reaches "the network". Registered process-wide for
/// `URLSession.shared`, and added to every session configuration made after launch, because `AsyncImage` loads
/// through its own session, which never consults the process-wide list (its chat thumbnails were never counted).
final class PerfPosterURLProtocol: URLProtocol, @unchecked Sendable {
    static let host = "fixture-posters.invalid"
    private static let posters = ["montage", "voiceover", "broll", "talking", "trulli-street", "lisbon"]
    private var pending: DispatchWorkItem?

    static func registerIfNeeded() {
        guard PerfFixture.galleryItemCount > 0 || PerfFixture.seedMediaCount > 0 else { return }
        URLProtocol.registerClass(PerfPosterURLProtocol.self)
        for name in ["defaultSessionConfiguration", "ephemeralSessionConfiguration"] { addToNewConfigurations(name) }
        PerfCounters.shared.increment("poster.protocolRegistered")
    }

    private static func addToNewConfigurations(_ name: String) {
        let selector = NSSelectorFromString(name)
        guard let method = class_getClassMethod(URLSessionConfiguration.self, selector) else { return }
        typealias Make = @convention(c) (AnyClass, Selector) -> URLSessionConfiguration
        let original = unsafeBitCast(method_getImplementation(method), to: Make.self)
        let replacement: @convention(block) (AnyClass) -> URLSessionConfiguration = { type in
            let configuration = original(type, selector)
            configuration.protocolClasses = [PerfPosterURLProtocol.self] + (configuration.protocolClasses ?? [])
            return configuration
        }
        method_setImplementation(method, imp_implementationWithBlock(replacement))
    }

    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == host }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        PerfCounters.shared.increment("poster.network")
        let work = DispatchWorkItem { [weak self] in self?.respond() }
        pending = work
        DispatchQueue.global().asyncAfter(deadline: .now() + PerfFixture.delay(for: request), execute: work)
    }

    private func respond() {
        guard let url = request.url else { return }
        let name = Self.posters[abs(url.lastPathComponent.hashValue) % Self.posters.count]
        guard let file = Bundle.main.url(forResource: name, withExtension: "jpg"), let data = try? Data(contentsOf: file),
              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "image/jpeg"]) else {
            client?.urlProtocol(self, didFailWithError: URLError(.fileDoesNotExist))
            return
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .allowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() { pending?.cancel() }
}

/// Serves the editor's source clips (`https://fixture-sources.invalid/clipN.mp4`) from bundled videos, after the
/// fixture latency. Attached to the source resolver's private download session in Debug builds, because that session
/// is created by the resolver and can never see a process-wide protocol.
final class PerfSourceURLProtocol: URLProtocol, @unchecked Sendable {
    static let host = "fixture-sources.invalid"
    private var pending: DispatchWorkItem?

    override class func canInit(with request: URLRequest) -> Bool { request.url?.host == host }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        PerfCounters.shared.increment("source.download")
        let work = DispatchWorkItem { [weak self] in self?.respond() }
        pending = work
        DispatchQueue.global().asyncAfter(deadline: .now() + PerfFixture.delay(for: request), execute: work)
    }

    /// `/scene-change/<file>`: a file of the KRI-1713 scene-change folder (`SceneChangeExportFixture`); `/clipN.mp4`: a bundled clip.
    private func respond() {
        guard let url = request.url,
              let file = url.pathComponents.count == 3 && url.pathComponents[1] == "scene-change"
                ? SceneChangeExportFixture.file(named: url.lastPathComponent) : Self.bundledClip(url),
              let data = try? Data(contentsOf: file),
              let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: [
                  "Content-Type": "video/mp4", "Content-Length": String(data.count),
              ]) else {
            client?.urlProtocol(self, didFailWithError: URLError(.fileDoesNotExist))
            return
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    private static func bundledClip(_ url: URL) -> URL? {
        guard let index = Int(url.lastPathComponent.dropFirst("clip".count).prefix { $0.isNumber }),
              PerfFixture.editorSourceFiles.indices.contains(index) else { return nil }
        return Bundle.main.url(forResource: PerfFixture.editorSourceFiles[index], withExtension: "mp4")
    }

    override func stopLoading() { pending?.cancel() }
}

extension PerfFixture {
    /// The picture for a gallery poster URL (`https://fixture-posters.invalid/<id>.jpg?sig=...`), or nil for any other
    /// URL. Served to the poster cache directly, so it works on a physical phone too, where `AsyncImage` bypasses the
    /// fixture's URL protocol. Waits the fixture latency and counts as one "network" fetch.
    static func posterData(for url: URL) async throws -> Data? {
        guard url.host == PerfPosterURLProtocol.host else { return nil }
        PerfCounters.shared.increment("poster.network")
        try await Task.sleep(for: .milliseconds(max(latencyMS, 0)))
        let names = ["montage", "voiceover", "broll", "talking", "trulli-street", "lisbon"]
        let name = names[abs(url.lastPathComponent.hashValue) % names.count]
        guard let file = Bundle.main.url(forResource: name, withExtension: "jpg") else { throw URLError(.fileDoesNotExist) }
        return try Data(contentsOf: file)
    }

    /// SwiftData container for `-ui-testing-chat`. In memory by default; `KRIA_PERF_DISK_STORE=1` keeps it on disk so
    /// a second launch finds the chats the first one cached.
    @MainActor static func container() -> ModelContainer {
        let models: [any PersistentModel.Type] = [CachedProject.self, CachedAsset.self, CachedUploadJob.self, CachedReceipt.self]
        let schema = Schema(models)
        let directory = URL.applicationSupportDirectory.appending(path: "perf", directoryHint: .isDirectory)
        if uploadBench { PerfUploadBench.wipeDisk() }
        if resetRequested {
            // An image a suggestion card was making, and the overlays handed to the review: both survive a closed app.
            for key in UserDefaults.standard.dictionaryRepresentation().keys
            where key.hasPrefix("generated-card.") || key.hasPrefix("generated-overlays.") {
                UserDefaults.standard.removeObject(forKey: key)
            }
            // The chat the last run had open: the app reopens it, so this launch would start in that run's chat instead
            // of the account's newest one (KRI-1841: a test that ends in Chat 2 then failed every run after its first).
            UserDefaults.standard.removeObject(forKey: AppModel.lastProjectDefaultsKey)
            // A turn the last run left waiting would keep this launch "thinking" (cards and Add media stay shut) until
            // a reply with its id arrives, which a fresh fixture server never sends. Opt in: other tests relaunch on it.
            if ProcessInfo.processInfo.arguments.contains("-reset-chat-drafts") {
                UserDefaults.standard.removeObject(forKey: "kria.chat-drafts")
            }
            try? FileManager.default.removeItem(at: directory)
            // An edit's open snapshot (KRI-1680) would make a reset launch's first open a warm one.
            let accounts = (try? FileManager.default.contentsOfDirectory(at: EditorOpenSnapshots.defaultRoot, includingPropertiesForKeys: nil)) ?? []
            for account in accounts { try? FileManager.default.removeItem(at: account.appending(path: "editor-open", directoryHint: .isDirectory)) }
            // Synchronous before AppModel creation, including in-memory fixture launches.
            let transcripts = URL.applicationSupportDirectory
                .appending(path: "Transcripts", directoryHint: .isDirectory)
                .appending(path: "teleprompter-ui-fixture", directoryHint: .isDirectory)
            try? FileManager.default.removeItem(at: transcripts)
            let threadIDs = (0..<max(seedThreadCount, 0)).compactMap { UUID(uuidString: seededThreadID($0)) }
            ChatDraftStore.resetFixtureThreads(threadIDs)
        }
        // Saved server answers live as long as the chats do: wiped with a reset, and with the in-memory store.
        if resetRequested || !diskStore { try? FileManager.default.removeItem(at: AccountSnapshots.defaultRoot) }
        guard diskStore else {
            return try! ModelContainer(for: schema, configurations: ModelConfiguration(isStoredInMemoryOnly: true))
        }
        if resetRequested {
            // Preserve the disk benchmark's existing cold media/poster cache reset.
            try? FileManager.default.removeItem(at: URL.cachesDirectory.appending(path: "native-editor-preview", directoryHint: .isDirectory))
            try? FileManager.default.removeItem(at: URL.cachesDirectory.appending(path: "LibraryPosters", directoryHint: .isDirectory))
        }
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        return try! ModelContainer(for: schema, configurations: ModelConfiguration(schema: schema, url: directory.appending(path: "Kria.store")))
    }
}

/// `KRIA_EDITOR_SAVE_FIXTURE`: what the server keeps of an editor Save, per chat. A Save stores the text it was sent
/// and moves the edit to the next generation, which the status and the source pool then report, as the real commit
/// does. The source clips and their URLs do not change with the generation.
final class PerfEditorSaveState: @unchecked Sendable {
    static let shared = PerfEditorSaveState()
    private let lock = NSLock()
    private var generations: [String: Int] = [:]
    private var texts: [String: [Any]] = [:]

    private static var initialText: [Any] {
        [[
            "id": "00000000-0000-4000-8000-000000000100", "text": "LISBON IN A DAY",
            "start_s": 0, "end_s": 6, "x_frac": 0.5, "y_frac": 0.4, "font_family": "Inter", "size_px": 72, "z": 1,
        ] as [String: Any]]
    }

    func generation(_ threadID: String) -> String {
        lock.lock(); defer { lock.unlock() }
        return "gen-\(generations[threadID.lowercased(), default: 1])"
    }

    func textElements(_ threadID: String) -> [Any] {
        lock.lock(); defer { lock.unlock() }
        return texts[threadID.lowercased()] ?? Self.initialText
    }

    /// `POST /plan-items/<id>/variants/<variant>/editor-commit`; nil for any other request.
    func commit(_ request: URLRequest) -> PerfFixture.Response? {
        let parts = (request.url?.path ?? "").split(separator: "/").map(String.init)
        guard parts.count == 5, parts[0] == "plan-items", parts[4] == "editor-commit" else { return nil }
        let body = (try? JSONSerialization.jsonObject(with: Self.bodyData(request))) as? [String: Any] ?? [:]
        lock.lock(); defer { lock.unlock() }
        let id = parts[1].lowercased()
        let current = generations[id, default: 1]
        guard body["base_generation"] as? String == "gen-\(current)" else {
            return PerfFixture.json(["detail": "baseline_conflict"], status: 409)
        }
        if let posted = body["text_elements"] as? [Any] { texts[id] = posted }
        generations[id] = current + 1
        PerfCounters.shared.increment("editor.commits")
        return PerfFixture.json(["ok": true, "generation": "gen-\(current + 1)", "sections": ["text_elements": true],
                                 "revision_number": current + 1, "revision_hash": "perf-save-\(current + 1)",
                                 "expected_duration_s": 6.0])
    }
}

extension PerfEditorSaveState {
    static func bodyData(_ request: URLRequest) -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open(); defer { stream.close() }
        var data = Data(), buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count <= 0 { break }
            data.append(buffer, count: count)
        }
        return data
    }
}

/// `KRIA_EDITOR_LOCAL_SOURCES`: the editor's three source clips as originals already on this phone, the way a clip the
/// creator uploaded from it is: a file in the project's `originals`, bound to its media id in the source store, which
/// the server reports as `local_required` with the original's digest. Hashed here with CryptoKit, not through
/// `SHA256Fingerprinter`, so the fixture's own preparation never shows in `sha256.files`.
final class PerfLocalOriginals: @unchecked Sendable {
    static let shared = PerfLocalOriginals()
    private let lock = NSLock()
    private var prepared: [String: [String: Any]] = [:]

    /// The `native_source` for clip `index` of the chat `threadID`, preparing its original on first use.
    func nativeSource(threadID: String, index: Int) -> [String: Any] {
        let mediaID = "local-clip-\(index)"
        let key = "\(threadID.lowercased())/\(index)"
        lock.lock(); defer { lock.unlock() }
        if let ready = prepared[key] { return ready }
        let source: [String: Any]
        do {
            source = ["media_id": mediaID, "source_url": NSNull(), "local_required": true,
                      "original": try Self.prepare(threadID: threadID, index: index, mediaID: mediaID)]
        } catch {
            PerfCounters.shared.increment("fixture.localOriginal.failed")
            return ["media_id": mediaID, "source_url": NSNull(), "local_required": true, "original": NSNull()]
        }
        prepared[key] = source
        return source
    }

    private static func prepare(threadID: String, index: Int, mediaID: String) throws -> [String: Any] {
        guard let bundled = Bundle.main.url(forResource: PerfFixture.editorSourceFiles[index], withExtension: "mp4") else {
            throw URLError(.fileDoesNotExist)
        }
        return try bind(bundled, as: "perf-local-\(index)", mediaID: mediaID, threadID: threadID)
    }

    /// Copies `source` into the chat's originals and binds it to `mediaID`, as a clip picked on this phone is; returns
    /// its `original` descriptor.
    static func bind(_ source: URL, as name: String, mediaID: String, threadID: String) throws -> [String: Any] {
        guard let projectID = UUID(uuidString: threadID) else { throw URLError(.fileDoesNotExist) }
        let project = BackgroundUploadCoordinator.projectDirectory(projectID)
        try project.createIfNeeded()
        let file = project.originals.appendingPathComponent(name + ".mp4")
        if !FileManager.default.fileExists(atPath: file.path) { try FileManager.default.copyItem(at: source, to: file) }
        let data = try Data(contentsOf: file)
        let hex = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let probe = try probe(file)
        try SourceAssetStore(project: project).bind(mediaID: mediaID, original: MediaAsset(
            id: name, relativePath: "originals/\(name).mp4",
            fingerprint: AssetFingerprint(hex: hex, byteCount: Int64(data.count)), duration: probe.duration,
            naturalSize: MediaSize(width: probe.size.width, height: probe.size.height), frameRate: probe.frameRate))
        return ["kind": "video", "sha256": hex, "byte_count": data.count, "duration_s": probe.duration,
                "width": Int(probe.size.width), "height": Int(probe.size.height), "orientation_degrees": 0, "has_audio": probe.hasAudio]
    }

    private struct Probe: Sendable { let duration: Double; let size: CGSize; let frameRate: Double; let hasAudio: Bool }

    /// The fixture answers requests synchronously; the clip's tracks load asynchronously, so wait for them here.
    private static func probe(_ file: URL) throws -> Probe {
        final class Outcome: @unchecked Sendable { var value: Result<Probe, any Error> = .failure(URLError(.timedOut)) }
        let done = DispatchSemaphore(value: 0), outcome = Outcome()
        Task.detached {
            do {
                let asset = AVURLAsset(url: file)
                guard let track = try await asset.loadTracks(withMediaType: .video).first else { throw URLError(.cannotDecodeContentData) }
                let (size, rate) = try await track.load(.naturalSize, .nominalFrameRate)
                outcome.value = .success(Probe(duration: try await asset.load(.duration).seconds, size: size, frameRate: Double(rate),
                                               hasAudio: !(try await asset.loadTracks(withMediaType: .audio)).isEmpty))
            } catch {
                outcome.value = .failure(error)
            }
            done.signal()
        }
        guard done.wait(timeout: .now() + 10) == .success else { throw URLError(.timedOut) }
        return try outcome.value.get()
    }
}

private final class PerfEditorHandoffState: @unchecked Sendable {
    static let shared = PerfEditorHandoffState()
    private let lock = NSLock()
    private var changedThreads: Set<String> = []

    func complete(_ threadID: String) {
        lock.lock(); defer { lock.unlock() }
        changedThreads.insert(threadID.lowercased())
    }

    func hasChanged(_ threadID: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return changedThreads.contains(threadID.lowercased())
    }
}

/// The `perf-counters` readout in its own window above everything, so a test can read it while a full-screen modal (the
/// editor) hides the chat underneath from the accessibility tree.
@MainActor enum PerfCountersWindow {
    private static var window: UIWindow?

    static func installIfNeeded() {
        if PerfFixture.countersProbe { MainThreadStallProbe.shared.start() }
        guard PerfFixture.countersProbe, window == nil,
              let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else { return }
        let overlay = UIWindow(windowScene: scene)
        overlay.windowLevel = .alert + 1
        overlay.isUserInteractionEnabled = false
        let host = UIHostingController(rootView: PerfCountersProbe())
        host.view.backgroundColor = .clear
        overlay.rootViewController = host
        overlay.frame = CGRect(x: 0, y: 0, width: 4, height: 4)
        overlay.isHidden = false
        window = overlay
    }
}

/// KRI-1239: how long the main thread was unable to run anything. A background thread posts a ping to the main
/// queue every 20 ms and measures how late it ran: `main.maxStallMs` is the worst wait, `main.stalls250` how many
/// waits passed 250 ms, `main.stall@<uptime ms>` each wait of 100 ms or more, `main.uptimeMs` the probe's clock.
/// iOS kills an app whose main thread misses a scene update for 10 s, so a UI test can assert the transcript never
/// comes near that (on a fast simulator, a far smaller bound).
final class MainThreadStallProbe: @unchecked Sendable {
    static let shared = MainThreadStallProbe()
    private let lock = NSLock()
    private var started = false

    func start() {
        lock.lock(); defer { lock.unlock() }
        guard !started else { return }
        started = true
        let thread = Thread { Self.run() }
        thread.name = "kria.main-stall-probe"
        thread.qualityOfService = .userInteractive
        thread.start()
    }

    private static let dumpURL = FileManager.default.temporaryDirectory.appendingPathComponent("perf-counters.txt")

    /// A copy of the counters on disk every half second, from its own thread: while the main thread is stuck, the
    /// ping above waits and accessibility queries time out, but the simulator's app container can still be read.
    private static func dump() {
        while true {
            var summary = PerfCounters.shared.summary
            if let waiting = PerfCounters.shared.pingSentAt() {
                summary += "\nmain.blockedNowMs=\(Int((DispatchTime.now().uptimeNanoseconds - waiting) / 1_000_000))"
            }
            try? summary.write(to: dumpURL, atomically: true, encoding: .utf8)
            Thread.sleep(forTimeInterval: 0.5)
        }
    }

    private static func run() {
        let dumper = Thread { dump() }
        dumper.name = "kria.perf-counter-dump"
        dumper.start()
        while true {
            let sent = DispatchTime.now().uptimeNanoseconds
            PerfCounters.shared.markPing(sent)
            let done = DispatchSemaphore(value: 0)
            DispatchQueue.main.async { done.signal() }
            done.wait()
            let now = DispatchTime.now().uptimeNanoseconds
            PerfCounters.shared.markPing(nil)
            let waitedMS = Int((now - sent) / 1_000_000)
            // Each block of 100 ms or more is kept with the uptime (ms) it started at, so a test can look at one stretch.
            if waitedMS >= 100 { PerfCounters.shared.raise("main.stall@\(sent / 1_000_000)", to: waitedMS) }
            if waitedMS >= 250 { PerfCounters.shared.increment("main.stalls250") }
            PerfCounters.shared.raise("main.maxStallMs", to: waitedMS)
            PerfCounters.shared.set("main.uptimeMs", Int(now / 1_000_000))
            Thread.sleep(forTimeInterval: 0.02)
        }
    }
}

/// Test-only readout of `PerfCounters`: an invisible element whose label is `key=count` lines, so a UI test can
/// assert "poster.network=0 after reopening the gallery" or "timeline.build is at most N".
struct PerfCountersProbe: View {
    @State private var summary = PerfCounters.shared.summary

    var body: some View {
        Text(summary)
            .font(.system(size: 1))
            .opacity(0.01)
            .frame(width: 1, height: 1)
            .allowsHitTesting(false)
            .accessibilityIdentifier("perf-counters")
            .accessibilityLabel(summary)
            .task {
                while !Task.isCancelled {
                    summary = PerfCounters.shared.summary
                    try? await Task.sleep(for: .milliseconds(250))
                }
            }
    }
}
#endif
