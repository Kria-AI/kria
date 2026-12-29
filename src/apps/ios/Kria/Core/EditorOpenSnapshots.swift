import Foundation

/// What one successful editor open read from the server, enough to open the same edit again with no request first:
/// the edit's identity, the variant, its source pool, its published device recipe and the capabilities the open saw. Variant and pool are one
/// generation; the server's newer answer replaces them through the editor's revalidation (KRI-1680).
struct EditorOpenSnapshot: Codable, Sendable {
    let jobID: UUID
    let threadID: UUID?
    let planItemID: String
    let variantID: String
    let runtimeVersion: Int
    let variant: [String: JSONValue]
    let sourcePool: NativeEditorSourcePool
    let capabilities: CreationCapabilities?
    /// The published device recipe a phone-rendered preview reads its narration and song from; nil for cloud edits.
    let deviceRender: DeviceRenderStatusResponse?
}

/// Open snapshots, one JSON file per job in an `editor-open` folder inside the account's `AccountSnapshots` folder,
/// where `owner` is `AccountSnapshots.owner(subject:)`, so one account never reads another's and sign-out
/// (`AccountSnapshots.removeAccount`) deletes them with the rest. Excluded from backup. A file that no longer decodes
/// is dropped.
actor EditorOpenSnapshots {
    static let shared = EditorOpenSnapshots()

    private let root: URL
    private let fileManager = FileManager.default
    /// When the newest filing or removal of each job's file was asked for. A filing waits for other reads first, so an
    /// older one can come through after a newer one; it then changes nothing.
    private var newestAsked: [URL: ContinuousClock.Instant] = [:]

    init(root: URL = EditorOpenSnapshots.defaultRoot) {
        self.root = root
    }

    nonisolated static let defaultRoot = AccountSnapshots.defaultRoot

    func load(owner: String, jobID: UUID) -> EditorOpenSnapshot? {
        let url = fileURL(owner: owner, name: jobID.uuidString)
        guard let data = try? Data(contentsOf: url) else { return nil }
        guard let snapshot = try? JSONDecoder().decode(EditorOpenSnapshot.self, from: data), snapshot.jobID == jobID else {
            try? fileManager.removeItem(at: url)
            return nil
        }
        return snapshot
    }

    /// `asked`: when the caller took what it files, before anything it waited for.
    func save(_ snapshot: EditorOpenSnapshot, owner: String, asked: ContinuousClock.Instant = .now) {
        guard isNewest(asked, fileURL(owner: owner, name: snapshot.jobID.uuidString)),
              let data = try? JSONEncoder().encode(snapshot) else { return }
        write(data, owner: owner, name: snapshot.jobID.uuidString)
    }

    func remove(owner: String, jobID: UUID, asked: ContinuousClock.Instant = .now) {
        let url = fileURL(owner: owner, name: jobID.uuidString)
        guard isNewest(asked, url) else { return }
        try? fileManager.removeItem(at: url)
    }

    private func isNewest(_ asked: ContinuousClock.Instant, _ url: URL) -> Bool {
        if let newest = newestAsked[url], asked < newest { return false }
        newestAsked[url] = asked
        return true
    }

    /// The flag is off for this account: its open snapshots go. Its other account snapshots stay.
    func removeAccount(owner: String) {
        try? fileManager.removeItem(at: directory(owner: owner))
    }

    private func write(_ data: Data, owner: String, name: String) {
        do {
            try fileManager.createDirectory(at: directory(owner: owner), withIntermediateDirectories: true)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            var mutableRoot = root
            try mutableRoot.setResourceValues(values)
            try data.write(to: fileURL(owner: owner, name: name), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            return
        }
    }

    private func directory(owner: String) -> URL {
        root.appending(path: owner, directoryHint: .isDirectory).appending(path: "editor-open", directoryHint: .isDirectory)
    }
    private func fileURL(owner: String, name: String) -> URL { directory(owner: owner).appending(path: name + ".json") }
}
