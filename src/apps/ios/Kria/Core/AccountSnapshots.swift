import CryptoKit
import Foundation

/// The last server answers launch shows before the network does: the creation capabilities and the gallery's first
/// page. One JSON file per answer under `Application Support/AccountSnapshots/<owner>/`, where `owner` is the account's
/// local storage identity (the hashed subject `AuthStore.localStorageIdentity` uses), so one account never reads
/// another's and sign-out deletes the folder. Excluded from backup. A file that no longer decodes is dropped.
actor AccountSnapshots {
    static let shared = AccountSnapshots()

    enum Name: String { case capabilities, gallery }

    private let root: URL
    private let fileManager = FileManager.default

    init(root: URL = AccountSnapshots.defaultRoot) {
        self.root = root
    }

    nonisolated static let defaultRoot = URL.applicationSupportDirectory.appending(path: "AccountSnapshots", directoryHint: .isDirectory)

    /// The local storage identity for a token subject. `AuthStore.localStorageIdentity` uses it too, so the folder sign-out deletes is the one launch saved to.
    nonisolated static func owner(subject: String) -> String {
        SHA256.hash(data: Data(subject.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    func load<Value: Decodable>(_ type: Value.Type, owner: String, name: Name) -> Value? {
        let url = fileURL(owner: owner, name: name)
        guard let data = try? Data(contentsOf: url) else { return nil }
        guard let value = try? JSONDecoder().decode(type, from: data) else {
            try? fileManager.removeItem(at: url)
            return nil
        }
        return value
    }

    func save<Value: Encodable>(_ value: Value, owner: String, name: Name) {
        guard let data = try? JSONEncoder().encode(value) else { return }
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

    func removeAccount(owner: String) {
        try? fileManager.removeItem(at: directory(owner: owner))
    }

    private func directory(owner: String) -> URL { root.appending(path: owner, directoryHint: .isDirectory) }
    private func fileURL(owner: String, name: Name) -> URL { directory(owner: owner).appending(path: name.rawValue + ".json") }
}
