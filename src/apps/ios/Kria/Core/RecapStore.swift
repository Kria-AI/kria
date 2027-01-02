import ImageIO
import AVFoundation
import Foundation
import KriaMediaEngine
import CryptoKit

/// On-device, aggregate first-cut diagnostics. Index zero is January.
struct RecapMonthCounts: Codable, Sendable {
    var found = 0
    var ranked = 0
    var selected = 0
    var unavailable = 0
    var recovered = 0
    var used = 0
}

/// A recap is an account-local editor document. Media paths are relative to
/// its UUID directory so an app update can move the container safely.
struct RecapDraft: Codable, Identifiable, Sendable {
    let id: UUID
    let year: Int
    var updated = Date()
    var snapshot: [String: JSONValue]
    var media: [Int: MediaAsset]
    var chapters: [RecapChapter]?
    var isRevision: Bool?
    /// nil means automatic year selection. An empty set must never broaden access.
    var selection: Set<String>?
    var coverage: [RecapMonthCounts]?

    var project: ProjectSummary {
        ProjectSummary(id: id, title: String(year), status: .ready, updatedAt: updated, posterURL: nil, editFormat: "montage")
    }

    func sources(in folder: URL) throws -> [Int: ResolvedEditorSource] {
        var result = [Int: ResolvedEditorSource]()
        let needed = Set(EditorDocument(snapshot: snapshot).clips.filter { !$0.isBlank }.map(\.clipIndex))
        for index in needed {
            guard let asset = media[index], asset.relativePath == URL(fileURLWithPath: asset.relativePath).lastPathComponent,
                  ![".", ".."].contains(asset.relativePath) else { throw RecapFailure.unavailable }
            let url = folder.appending(path: asset.relativePath)
            guard FileManager.default.isReadableFile(atPath: url.path) else { throw RecapFailure.unavailable }
            result[index] = ResolvedEditorSource(clipIndex: index, mediaID: asset.id, asset: asset, url: url)
        }
        return result
    }
}

enum RecapFailure: LocalizedError {
    case permission, unavailable, empty, save, gapUnavailable
    var errorDescription: String? {
        switch self {
        case .permission: String(localized: "Allow access to photos and videos in Settings to make a recap.")
        case .unavailable: String(localized: "Some originals are unavailable. Download them in Photos and try again.")
        case .empty: String(localized: "Choose another year or allow access to more photos and videos.")
        case .gapUnavailable: String(localized: "That gap is no longer available. Choose another gap in the timeline.")
        case .save: String(localized: "Your recap couldn’t be saved. Check the available space on this iPhone.")
        }
    }
}

struct RecapStore: Sendable {
    private let root: URL
    init(owner: String) throws {
        guard !owner.isEmpty else { throw RecapFailure.unavailable }
        let account = SHA256.hash(data: Data(owner.utf8)).map { String(format: "%02x", $0) }.joined()
        var url = URL.applicationSupportDirectory.appending(path: "Recaps").appending(path: account)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.complete])
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try url.setResourceValues(values)
        root = url
    }

    // Chat survives relaunch, but its editing target never crosses accounts or devices.
    func chatTarget(_ thread: UUID) throws -> LocalRecapTarget? {
        let url = root.appending(path:"chat-\(thread.uuidString).json")
        guard FileManager.default.fileExists(atPath:url.path) else { return nil }
        let data = try Data(contentsOf: url)
        if let previous = try? JSONDecoder().decode(RecapChatContext.self, from: data) {
            return LocalRecapTarget(context: previous)
        }
        return try JSONDecoder().decode(LocalRecapTarget.self, from: data)
    }

    // Only the small per-thread references, never the media or saved analyses.
    func chatIndex() throws -> [UUID: RecapChatContext] {
        var result = [UUID: RecapChatContext]()
        for name in try FileManager.default.contentsOfDirectory(atPath: root.path)
            where name.hasPrefix("chat-") && name.hasSuffix(".json") {
            guard let id = UUID(uuidString: String(name.dropFirst(5).dropLast(5))),
                  let target = try? chatTarget(id) else { continue }
            result[id] = target.context
        }
        return result
    }

    func bindChat(_ thread: UUID, to target: LocalRecapTarget?) throws {
        let url = root.appending(path:"chat-\(thread.uuidString).json")
        if let target {
            try JSONEncoder().encode(target).write(to:url, options:[.atomic,.completeFileProtection])
        } else if FileManager.default.fileExists(atPath:url.path) {
            try FileManager.default.removeItem(at:url)
        }
    }

    // An explicit request can recover a named event from another saved recap
    // belonging to this account. Only use still-present, linked sources and
    // the current editable title. Never mine draft history for a fresh scan.
    func profile(for revision: RecapRevision?) throws -> RecapProfile {
        var value = try profile()
        guard let revision else { return value }
        let requests = revision.request.changes.filter { change in
            !change.remove && change.kind == "event" &&
            !revision.chapters.contains { RecapRequest.key($0.title ?? "") == change.key } &&
            !value.names.values.contains { RecapRequest.key($0) == change.key }
        }
        guard !requests.isEmpty else { return value }
        let saved = try list().filter { $0.year == revision.draft.year && $0.id != revision.draft.id }
        for change in requests {
            var candidates = [(RecapChapter,String)]()
            for draft in saved {
                guard let chapters = draft.chapters else { continue }
                let document = EditorDocument(snapshot:draft.snapshot)
                let linked = Set(document.clips.filter { !$0.removed && !$0.isBlank }.map(\.clipIndex))
                for chapter in chapters where !chapter.quick && !chapter.sport {
                    guard change.month == nil || change.month == chapter.month,
                          let id = chapter.titleID,
                          let title = document.textElements.first(where:{ $0.id == id })?.text,
                          RecapRequest.key(title) == change.key, chapter.keys.count == chapter.indices.count,
                          Set(chapter.indices).isSubset(of:linked),
                          !candidates.contains(where:{ Set($0.0.keys) == Set(chapter.keys) }) else { continue }
                    candidates.append((chapter,title))
                }
            }
            guard candidates.count <= 1 else { throw RecapRequest.Problem.unclear(change.target) }
            guard let (chapter,title) = candidates.first else { continue }
            guard chapter.keys.allSatisfy({ value.names[$0] == nil }) else { throw RecapRequest.Problem.unclear(title) }
            if value.reference == nil { value.reference = .init(groups:[],featured:[:],opening:[],accents:[:]) }
            var groups = value.reference?.groups ?? []
            groups.append(.init(keys:chapter.keys,layout:chapter.layout ?? "cuts"))
            value.reference?.groups = groups
            for key in chapter.keys { value.names[key] = title }
        }
        return value
    }

    func profile() throws -> RecapProfile {
        let url = root.appending(path: "experience.json")
        guard FileManager.default.fileExists(atPath: url.path) else { return RecapProfile() }
        try FileManager.default.setAttributes([.protectionKey: FileProtectionType.complete], ofItemAtPath: url.path)
        var profile = try JSONDecoder().decode(RecapProfile.self, from: Data(contentsOf: url))
        let reference = root.appending(path: "reference.json")
        if FileManager.default.fileExists(atPath:reference.path) {
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.complete], ofItemAtPath: reference.path)
            profile.reference = try JSONDecoder().decode(RecapReference.self, from:Data(contentsOf:reference))
        }
        return profile
    }

    func removeAccount() throws { try FileManager.default.removeItem(at: root) }
    func folder(_ id: UUID) -> URL { root.appending(path: id.uuidString, directoryHint: .isDirectory) }
    func remove(_ id: UUID) throws { try FileManager.default.removeItem(at: folder(id)) }
    func read(_ id: UUID) throws -> RecapDraft {
        let data = try Data(contentsOf: folder(id).appending(path: "edit.json"))
        let draft = try JSONDecoder().decode(RecapDraft.self, from: data)
        guard draft.id == id else { throw RecapFailure.unavailable }
        return draft
    }

    func list() throws -> [RecapDraft] {
        try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
            .compactMap { UUID(uuidString: $0.lastPathComponent) }
            .compactMap { try? read($0) }.sorted { $0.updated > $1.updated }
    }

    func write(_ draft: RecapDraft) throws {
        let value = EditorDocument(snapshot: draft.snapshot)
        guard value.splitScreenIsValid, value.clips.allSatisfy({ $0.isBlank || draft.media[$0.clipIndex] != nil })
        else { throw RecapFailure.save }
        try JSONEncoder().encode(draft).write(to: folder(draft.id).appending(path: "edit.json"),
                                               options: [.atomic, .completeFileProtection])
    }

    @MainActor func open(_ id: UUID) async throws -> NativeEditorSession {
        let draft = try read(id)
        let sources = try draft.sources(in: folder(id))
        return NativeEditorSession(recap: draft, store: self, sources: sources)
    }

    static func importFile(_ url: URL, into folder: URL) async throws -> MediaAsset {
        let name = UUID().uuidString
        let file = folder.appending(path: name).appendingPathExtension(url.pathExtension)
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        try FileManager.default.copyItem(at: url, to: file)
        do {
            let isPhoto = NativeDownloadedMedia.isStillImage(file)
            let video = AVURLAsset(url: file)
            var duration: Double?
            if isPhoto {
                guard CGImageSourceCreateWithURL(file as CFURL, nil) != nil else { throw RecapFailure.unavailable }
            } else {
                guard try await !video.loadTracks(withMediaType: .video).isEmpty else { throw RecapFailure.unavailable }
                let seconds = try await video.load(.duration).seconds
                guard seconds.isFinite, seconds >= 0.1 else { throw RecapFailure.unavailable }
                duration = seconds
            }
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.complete], ofItemAtPath: file.path)
            return MediaAsset(id: name, relativePath: file.lastPathComponent,
                fingerprint: try SHA256Fingerprinter().fingerprint(file: file), duration: duration)
        } catch {
            try? FileManager.default.removeItem(at: file)
            throw error
        }
    }
}
