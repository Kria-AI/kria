#if DEBUG
import Foundation
import KriaMediaEngine

/// KRI-1713 end to end on the iPhone (`KRIA_SCENE_CHANGE_DIR=<dir>` with `-ui-testing-chat`, written by
/// `scripts/ios/generated-scene-render-e2e.py prepare --mode change`). The offline server's routes for a phone Talking
/// edit whose made scene is changed from the chat, each answer read from `scene-change.json`: the status variant, the
/// source pool and the pinned recipe at every step, the draft head the server code wrote for each change, and the files
/// themselves (`https://fixture-sources.invalid/scene-change/<file>`, served by `PerfSourceURLProtocol`).
///
/// The edit moves one step at a time, only on the request that moves it on the server: the made scene, Edit words with
/// the prepared words, the editor Save of that draft, this iPhone's render of the saved recipe reaching the server, then
/// the same for Edit prompt. A change or a Save that sends anything else is refused, so the video the export hands over
/// shows what the creator typed. The render is the app's own (`AVFoundationLocalExporter`); only its sources (the files
/// of the folder) and its upload stand in: `publish` keeps the rendered file as the server's copy
/// (`published-<n>.mp4`), which the published variant's `output_url` then serves.
enum SceneChangeExportFixture {
    /// `editor` names the step's entry in `scene-change.json`'s `editor`, `draft` its draft head (none after a Save).
    private enum Stage: Int {
        case made, words, wordsSaved, wordsPublished, prompt, promptSaved, promptPublished

        var editor: String {
            switch self {
            case .made, .words: "made"
            case .wordsSaved: "words_saved"
            case .wordsPublished, .prompt: "words_published"
            case .promptSaved: "prompt_saved"
            case .promptPublished: "prompt_published"
            }
        }

        var draft: String? {
            switch self {
            case .made: "made"
            case .words: "words"
            case .prompt: "prompt"
            case .wordsSaved, .wordsPublished, .promptSaved, .promptPublished: nil
            }
        }
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var stage = Stage.made
    /// This iPhone's upload attempts, in order: the server names each published generation after its attempt.
    nonisolated(unsafe) private static var attempts: [String] = []
    /// The phone's renders as the server keeps them, by sha256 of their bytes.
    nonisolated(unsafe) private static var uploads: [String: String] = [:]
    /// The video the editor downloads from the server is served by the same fixture host as the sources.
    private static let servesDownloads: Void = { URLProtocol.registerClass(PerfSourceURLProtocol.self) }()

    static var directory: URL? {
        guard ProcessInfo.processInfo.arguments.contains("-ui-testing-chat"),
              let path = ProcessInfo.processInfo.environment["KRIA_SCENE_CHANGE_DIR"], !path.isEmpty else { return nil }
        return URL(fileURLWithPath: path, isDirectory: true)
    }

    static var isEnabled: Bool { directory != nil }

    nonisolated(unsafe) private static let fixture: [String: Any] = {
        guard let directory, let data = FileManager.default.contents(atPath: directory.appendingPathComponent("scene-change.json").path),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            preconditionFailure("KRIA_SCENE_CHANGE_DIR needs scene-change.json (generated-scene-render-e2e.py prepare --mode change)")
        }
        return object
    }()

    /// The made scene's card in the draft: the scene set's `placement_id`.
    static var cardID: String? { isEnabled ? fixture["card_id"] as? String : nil }

    /// The one idea the set offers: the scene first placed, over the words in the card's window.
    static var idea: (title: String, shows: String, quote: String, start: Double, length: Double, mode: String)? {
        guard isEnabled, let idea = fixture["idea"] as? [String: Any] else { return nil }
        return (idea["title"] as? String ?? "", idea["shows"] as? String ?? "", idea["quote"] as? String ?? "",
                idea["start_s"] as? Double ?? 0, idea["length_s"] as? Double ?? 0, "cover")
    }

    /// `GET .../scene-cards/{card}/words`: the stored document's words (`scene_words`).
    static var words: [[String: Any]]? { isEnabled ? fixture["words"] as? [[String: Any]] : nil }

    /// The file a fixture source URL names, from the prepared folder only.
    static func file(named name: String) -> URL? {
        guard let directory, !name.contains("/"), !name.hasPrefix(".") else { return nil }
        let url = directory.appendingPathComponent(name)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    // MARK: Changes

    private static func normal(_ text: String?) -> String {
        (text ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    private static func prepared(_ body: [String: Any]) -> Bool {
        switch body["kind"] as? String {
        case "words":
            let sent = (body["words"] as? [[String: Any]] ?? []).map { "\($0["key"] as? String ?? "")=\(normal($0["text"] as? String))" }
            let wanted = (fixture["edits"] as? [[String: Any]] ?? []).map { "\($0["key"] as? String ?? "")=\(normal($0["text"] as? String))" }
            return Set(sent) == Set(wanted) && sent.count == wanted.count
        case "prompt":
            return normal(body["prompt"] as? String) == normal(fixture["prompt"] as? String)
        default:
            return false
        }
    }

    /// A change this fixture has no prepared scene for: refused like an unknown word, before anything is recorded.
    static func refusal(for body: [String: Any]) -> (Int, Any)? {
        guard isEnabled, !body.isEmpty, !prepared(body) else { return nil }
        return (422, ["detail": ["code": "unknown_word", "message": "This fixture has no scene for that change.", "key": ""]])
    }

    /// A change settled `ready`: the server's swap wrote its draft head.
    static func settled(_ body: [String: Any]) {
        guard isEnabled, prepared(body) else { return }
        lock.withLock {
            switch (body["kind"] as? String, stage) {
            case ("words", .made): stage = .words
            case ("prompt", .wordsPublished): stage = .prompt
            default: break
            }
        }
    }

    // MARK: Routes

    private static func json(_ object: Any, status: Int = 200) -> PerfFixture.Response {
        PerfFixture.Response(status: status, data: (try? JSONSerialization.data(withJSONObject: object)) ?? Data())
    }

    /// A prepared answer with this iPhone's upload attempts written over the placeholders the server code could not know.
    private static func filled(_ value: Any?) -> [String: Any]? {
        guard let value, var text = (try? JSONSerialization.data(withJSONObject: value)).flatMap({ String(data: $0, encoding: .utf8) }) else {
            return nil
        }
        for (index, attempt) in attempts.enumerated() { text = text.replacingOccurrences(of: "__ATTEMPT_\(index + 1)__", with: attempt) }
        return (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: Any]
    }

    private static var editor: [String: Any] { filled((fixture["editor"] as? [String: Any])?[stage.editor]) ?? [:] }

    /// The first video's finished render: the take stands in for it until the editor's own preview is built. Every later
    /// video is this iPhone's render, served from the copy its upload left (`published-<n>.mp4`).
    private static func variant(_ editor: [String: Any]) -> [String: Any] {
        var variant = editor["variant"] as? [String: Any] ?? [:]
        if stage.editor == "made", let take = file(named: "take.mp4") { variant["output_url"] = take.absoluteString }
        if let upload = publishedCopy { variant["output_url"] = "https://\(PerfSourceURLProtocol.host)/scene-change/\(upload)" }
        variant.removeValue(forKey: "download_url")
        return variant
    }

    /// The take is the creator's original on her phone (`local_required`), as for any Talking edit: it is bound in the
    /// chat's originals when the editor asks, and the resolver checks them against the server's descriptor.
    private static func timeline(_ editor: [String: Any], threadID: String) -> [String: Any] {
        let timeline = editor["timeline"] as? [String: Any] ?? [:]
        for clip in timeline["clips"] as? [[String: Any]] ?? [] {
            guard let source = clip["native_source"] as? [String: Any], source["local_required"] as? Bool == true,
                  let mediaID = source["media_id"] as? String, let take = file(named: "take.mp4") else { continue }
            _ = try? PerfLocalOriginals.bind(take, as: "scene-change-take", mediaID: mediaID, threadID: threadID)
        }
        return timeline
    }

    private static func deviceRender(_ editor: [String: Any], jobID: String) -> [String: Any] {
        var status = editor["device_render"] as? [String: Any] ?? [:]
        var request = status["request"] as? [String: Any] ?? [:]
        var identity = request["identity"] as? [String: Any] ?? [:]
        identity["job_id"] = jobID.lowercased()
        request["identity"] = identity
        status["request"] = request
        return status
    }

    private static func draft(threadID: String) -> [String: Any]? {
        guard let name = stage.draft, var head = filled((fixture["drafts"] as? [String: Any])?[name]) else { return nil }
        head["item_id"] = threadID.lowercased()
        head["base_job_id"] = threadID.lowercased()
        return head
    }

    /// The chat fixture's job and plan item share the thread's id.
    static func respond(_ request: URLRequest) -> PerfFixture.Response? {
        guard isEnabled, let path = request.url?.path else { return nil }
        _ = servesDownloads
        let parts = path.split(separator: "/").map(String.init)
        let method = request.httpMethod ?? "GET"
        return lock.withLock { () -> PerfFixture.Response? in
            switch (method, parts.count, parts.first, parts.last) {
            case ("GET", 3, "generative-jobs", "status"):
                return json(["variants": [variant(editor)]])
            case ("GET", 5, "generative-jobs", "timeline"):
                return json(timeline(editor, threadID: parts[1]))
            case ("GET", 4, "me", "device-render"):
                return json(deviceRender(editor, jobID: parts[2]))
            case ("GET", 3, "creation-threads", "draft"):
                return draft(threadID: parts[1]).map { json($0) } ?? json(["detail": "No draft"], status: 404)
            case ("GET", 3, "plan-items", "assets"):
                let assets = fixture["visuals"] as? [[String: Any]] ?? []
                return json(["assets": assets, "max_assets": 20, "occupied_assets": assets.count])
            case ("POST", 5, "plan-items", "editor-commit"):
                return commit(request)
            default:
                return nil
            }
        }
    }

    /// The editor Save of the changed draft: on the generation the editor opened, the card showing the changed scene.
    private static func commit(_ request: URLRequest) -> PerfFixture.Response {
        let next: Stage
        switch stage {
        case .words: next = .wordsSaved
        case .prompt: next = .promptSaved
        default: return json(["detail": ["code": "fixture_unprepared_save", "message": "This fixture has no Save for this step."]], status: 422)
        }
        let body = (try? JSONSerialization.jsonObject(with: bodyData(request))) as? [String: Any] ?? [:]
        let opened = (editor["variant"] as? [String: Any])?["render_generation_id"] as? String
        guard body["base_generation"] as? String == opened else { return json(["detail": "baseline_conflict"], status: 409) }
        let saved = filled((fixture["editor"] as? [String: Any])?[next.editor])?["variant"] as? [String: Any] ?? [:]
        let wanted = (saved["media_overlays"] as? [[String: Any]])?.first { $0["id"] as? String == cardID }?["src_gcs_path"] as? String
        let sent = (body["media_overlays"] as? [[String: Any]])?.first { $0["id"] as? String == cardID }?["src_gcs_path"] as? String
        guard sent != nil, sent == wanted else {
            return json(["detail": ["code": "fixture_unprepared_save", "message": "This fixture has no Save for that card."]], status: 422)
        }
        stage = next
        return json(["ok": true, "generation": saved["render_generation_id"] ?? "", "sections": ["media_overlays": true],
                     "revision_number": next.rawValue, "revision_hash": "scene-change-\(next.rawValue)",
                     "expected_duration_s": saved["duration_s"] ?? 0, "render_started": true])
    }

    private static func bodyData(_ request: URLRequest) -> Data {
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

    // MARK: The iPhone's render of the saved recipe

    /// The app's device render, with the folder's files as its sources and the stub's publish as its upload.
    @MainActor static func coordinator(directory: URL) throws -> DeviceRenderCoordinator? {
        guard isEnabled else { return nil }
        return try DeviceRenderCoordinator(directory: directory,
            exporter: AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: directory), branding: .standard),
            sources: Sources(), publisher: Publisher())
    }

    /// The recipe's assets as the server code named them: her take, a Visuals scene by its id, a bundled font by name.
    private struct Sources: DeviceSourceResolving {
        func resolve(for recipe: KriaMediaEngine.EditRecipe) async throws -> [String: URL] {
            let visuals = SceneChangeExportFixture.fixture["visuals"] as? [[String: Any]] ?? []
            var urls: [String: URL] = [:]
            for asset in recipe.assets {
                let id = asset.id
                let url: URL? = if id.hasPrefix("visual-") {
                    visuals.first { "visual-\($0["id"] as? String ?? "")" == id }
                        .flatMap { ($0["source_url"] as? String).flatMap(URL.init(string:))?.lastPathComponent }
                        .flatMap(SceneChangeExportFixture.file(named:))
                } else if id.hasPrefix("font-") {
                    Bundle.main.url(forResource: "fonts", withExtension: nil)?.appendingPathComponent(String(id.dropFirst("font-".count)))
                } else {
                    SceneChangeExportFixture.file(named: "take.mp4")
                }
                guard let url else { throw MediaEngineError.missingAsset(id) }
                urls[id] = url
            }
            return urls
        }
    }

    private struct Publisher: DeviceRenderPublishing {
        func isCurrent(_ identity: DeviceRenderIdentity) async throws -> Bool { true }
        func publish(file: URL, identity: DeviceRenderIdentity, attemptID: UUID, brandTail: String) async throws -> DevicePublication {
            try SceneChangeExportFixture.published(file: file, attempt: attemptID.uuidString.lowercased())
            return .published
        }
    }

    /// The server's copy of each published render, in the order they were published.
    private static var publishedCopy: String? {
        switch stage {
        case .wordsPublished, .prompt, .promptSaved: "published-1.mp4"
        case .promptPublished: "published-2.mp4"
        default: nil
        }
    }

    private static func published(file: URL, attempt: String) throws {
        try lock.withLock {
            let next: Stage
            switch stage {
            case .wordsSaved: next = .wordsPublished
            case .promptSaved: next = .promptPublished
            default: return
            }
            guard let directory else { return }
            let name = next == .wordsPublished ? "published-1.mp4" : "published-2.mp4"
            let copy = directory.appendingPathComponent(name)
            try? FileManager.default.removeItem(at: copy)
            try FileManager.default.copyItem(at: file, to: copy)
            uploads[try SHA256Fingerprinter().fingerprint(file: copy).hex] = name
            attempts = next == .wordsPublished ? [attempt] : Array(attempts.prefix(1)) + [attempt]
            stage = next
        }
    }

    // MARK: Export evidence

    @MainActor private static var exports = 0

    /// The route an export took, kept beside the copies (`editor-export-route.json`). A phone Talking edit exports this
    /// iPhone's render of the saved recipe, from the phone or from the copy its upload left on the server; any other
    /// file fails the export, so the test cannot pass on a video the tap did not make.
    @MainActor static func admit(_ route: NativeEditorVideoDownloadRoute) throws {
        guard let directory else { return }
        try JSONSerialization.data(withJSONObject: receipt(route)).write(to: directory.appendingPathComponent("editor-export-route.json"))
        guard renderedHere(route) else { throw NativeEditorVideoDownloadError.unavailable }
    }

    /// A finished export, copied as the n-th of this launch (`editor-export-<n>.mp4`) with its route and file
    /// (`editor-export-<n>.json`). Counted only once the copy exists, so a failed attempt takes no number.
    @MainActor static func keep(_ file: URL, route: NativeEditorVideoDownloadRoute) throws {
        guard let directory else { return }
        let number = exports + 1
        let copy = directory.appendingPathComponent("editor-export-\(number).mp4")
        try? FileManager.default.removeItem(at: copy)
        try FileManager.default.copyItem(at: file, to: copy)
        var kept = receipt(route)
        let sha = try SHA256Fingerprinter().fingerprint(file: copy).hex
        kept["sha256"] = sha
        kept["published_copy"] = lock.withLock { uploads[sha] } ?? NSNull()
        try JSONSerialization.data(withJSONObject: kept).write(to: directory.appendingPathComponent("editor-export-\(number).json"))
        exports = number
    }

    private static func renderedHere(_ route: NativeEditorVideoDownloadRoute) -> Bool {
        switch route {
        case .sourcePreview, .savedRecipe: true
        case .localFile(let file): file.path.contains("/device-renders/")
        case .server: lock.withLock { publishedCopy != nil }
        }
    }

    private static func receipt(_ route: NativeEditorVideoDownloadRoute) -> [String: Any] {
        let name: String, file: String
        switch route {
        case .sourcePreview: (name, file) = ("sourcePreview", "")
        case .savedRecipe: (name, file) = ("savedRecipe", "")
        case .localFile(let url): (name, file) = ("localFile", url.path)
        case .server: (name, file) = ("server", "")
        }
        let step = lock.withLock { stage.editor }
        return ["route": name, "file": file, "step": step]
    }
}
#endif
