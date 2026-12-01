import Foundation

/// What a cached media file is, independent of which document, job or clip slot asked for it. Equal identities name
/// equal bytes, so a cache keyed by identity never needs the document generation and can never serve stale content.
public enum ResourceIdentity: Hashable, Sendable {
    /// A creator's original on this phone, named by the digest the server approved.
    case deviceOriginal(sha256: String, byteCount: Int64)
    /// A stored object at one immutable version. `path` is the object's location without any signature.
    case remoteObject(path: String, objectVersion: String)

    /// A remote object signed for `objectVersion`; nil when either part is missing, so an object with no trustworthy
    /// version is never treated as known content.
    public static func remote(signedURL: URL, objectVersion: String?) -> ResourceIdentity? {
        guard let objectVersion, !objectVersion.isEmpty,
              var parts = URLComponents(url: signedURL, resolvingAgainstBaseURL: false) else { return nil }
        parts.query = nil
        parts.fragment = nil
        guard let path = parts.string, !path.isEmpty else { return nil }
        return .remoteObject(path: path, objectVersion: objectVersion)
    }

    public var key: String {
        switch self {
        case .deviceOriginal(let sha256, let byteCount): "device-original:\(sha256):\(byteCount)"
        case .remoteObject(let path, let objectVersion): "remote-object:\(objectVersion):\(path)"
        }
    }
}
