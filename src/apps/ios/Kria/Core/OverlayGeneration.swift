import CryptoKit
import Foundation

enum OverlayGenerationMode: String, Codable, CaseIterable, Identifiable {
    case prompt, automatic
    var id: String { rawValue }
    var title: String { self == .prompt ? String(localized: "Follow my prompt") : String(localized: "Auto-generate overlays") }
}

struct OverlayPlanRequest: Encodable, Sendable {
    let jobID: String
    let variantID: String
    let baseGeneration: String
    let documentFingerprint: String
    let mode: OverlayGenerationMode
    let prompt: String
    let tasteNotes: String
    let editorSnapshot: [String: JSONValue]
    var selectedAssetIDs: [String]? = nil
    var spokenAnchors: [String: String]? = nil
    enum CodingKeys: String, CodingKey {
        case selectedAssetIDs = "selected_asset_ids", spokenAnchors = "spoken_anchors"
        case mode, prompt
        case jobID = "job_id", variantID = "variant_id", baseGeneration = "base_generation"
        case documentFingerprint = "document_fingerprint", tasteNotes = "taste_notes", editorSnapshot = "editor_snapshot"
    }
}

/// The named real person or place a picture row is about (KRI-1763). Such a row offers real photos.
struct PhotoSubject: Codable, Equatable, Sendable {
    enum Kind: String, Codable, Sendable { case person, place }
    let name: String
    let kind: Kind
}

struct OverlayProposal: Codable, Identifiable, Sendable {
    enum Kind: String, Codable, Sendable { case image, text; case libraryAsset = "library_asset" }
    let id: String
    let kind: Kind
    var title: String
    var prompt: String
    var text: String = ""
    var assetID: String? = nil
    var startS: Double
    var endS: Double
    var xFrac: Double
    var yFrac: Double
    var scale: Double
    let reason: String
    var photoSubject: PhotoSubject? = nil

    struct Evidence: Codable, Sendable {
        let kind: String
        let quote: String
    }
    var evidence: [Evidence]? = nil
    var spokenQuote: String? { evidence?.first { $0.kind == "speech" && !$0.quote.isEmpty }?.quote }

    var offersPhotos: Bool { kind == .image && photoSubject != nil }

    func sourceRegistrationID(assetID: String) -> UUID {
        Self.stableID("kria.overlay-source/" + id + "/" + assetID)
    }

    /// The id of this row's further picture `key`: the same on every retry of the same pick.
    func partID(_ key: String) -> UUID {
        Self.stableID("kria.overlay-part/" + id + "/" + key)
    }

    private static func stableID(_ identity: String) -> UUID {
        var bytes = Array(SHA256.hash(data: Data(identity.utf8)).prefix(16))
        bytes[6] = (bytes[6] & 0x0f) | 0x80
        bytes[8] = (bytes[8] & 0x3f) | 0x80
        return UUID(uuid: (bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
                           bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]))
    }

    /// This row's placement over part of its window, under `id`.
    func part(id: String, startS: Double, endS: Double) -> OverlayProposal {
        OverlayProposal(id: id, kind: kind, title: title, prompt: prompt, text: text, assetID: assetID, startS: startS, endS: endS,
                        xFrac: xFrac, yFrac: yFrac, scale: scale, reason: reason, photoSubject: photoSubject)
    }

    func isValid(duration: Double) -> Bool {
        UUID(uuidString: id) != nil && [startS, endS, xFrac, yFrac, scale, duration].allSatisfy(\.isFinite)
            && startS >= 0 && endS - startS >= 0.1 && endS <= duration + 0.001
            && (0.05...0.95).contains(xFrac) && (0.05...0.95).contains(yFrac)
            && (0.1...0.5).contains(scale)
            && (kind != .text || (!text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && text.count <= 200))
            && (kind != .image || (!prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && prompt.count <= 1500))
            && (kind != .libraryAsset || assetID != nil)
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, title, prompt, text, scale, reason, evidence
        case assetID = "asset_id", startS = "start_s", endS = "end_s", xFrac = "x_frac", yFrac = "y_frac"
        case photoSubject = "photo_subject"
    }
}

extension OverlayProposal {
    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(id: try c.decode(String.self, forKey: .id), kind: try c.decode(Kind.self, forKey: .kind),
                  title: try c.decode(String.self, forKey: .title), prompt: try c.decode(String.self, forKey: .prompt),
                  text: try c.decode(String.self, forKey: .text), assetID: try c.decodeIfPresent(String.self, forKey: .assetID),
                  startS: try c.decode(Double.self, forKey: .startS), endS: try c.decode(Double.self, forKey: .endS),
                  xFrac: try c.decode(Double.self, forKey: .xFrac), yFrac: try c.decode(Double.self, forKey: .yFrac),
                  scale: try c.decode(Double.self, forKey: .scale), reason: try c.decode(String.self, forKey: .reason),
                  // A subject this build cannot read leaves an ordinary AI picture row, never a failed plan.
                  photoSubject: (try? c.decodeIfPresent(PhotoSubject.self, forKey: .photoSubject)) ?? nil,
                  evidence: try c.decodeIfPresent([Evidence].self, forKey: .evidence))
    }
}

struct OverlayPlan: Codable, Sendable {
    /// The server plans at most this many for protocol `DENSE_OVERLAY_PLAN_PROTOCOL` and later.
    static let maxOverlays = 20
    var documentFingerprint: String
    let baseGeneration: String
    var overlays: [OverlayProposal]
    let message: String
    var unplaced: [String: String]? = nil
    enum CodingKeys: String, CodingKey {
        case overlays, message, unplaced
        case documentFingerprint = "document_fingerprint", baseGeneration = "base_generation"
    }
}

enum OverlayPlanFingerprint {
    static func make(_ snapshot: [String: JSONValue]) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return SHA256.hash(data: try encoder.encode(snapshot)).map { String(format: "%02x", $0) }.joined()
    }
}


// A remembered time is displayable only for the exact edit. The quote can be
// checked against later cuts without asking for the picture again.
struct VisualSpeechHint: Codable {
    let fingerprint: String
    let quote: String
    let start: Double

    static func key(account: String, scope: String, asset: String) -> String {
        "visual-speech.\(account).\(scope).\(asset)"
    }
    static func read(account: String, scope: String, asset: String) -> Self? {
        UserDefaults.standard.data(forKey: key(account: account, scope: scope, asset: asset))
            .flatMap { try? JSONDecoder().decode(Self.self, from: $0) }
    }
    static func remember(_ row: OverlayProposal, asset: String, plan: OverlayPlan, account: String, scope: String) {
        guard let quote = row.spokenQuote else { return }
        let value = Self(fingerprint: plan.documentFingerprint, quote: quote, start: row.startS)
        if let data = try? JSONEncoder().encode(value) {
            UserDefaults.standard.set(data, forKey: key(account: account, scope: scope, asset: asset))
        }
    }
}
