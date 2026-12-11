import CoreImage
import CryptoKit
import Foundation
import ImageIO
import SwiftUI
import UIKit
import UniformTypeIdentifiers
import Vision

/// One real photo of a named person or place, as `GET plan-items/{id}/photo-options` offers it (KRI-1763).
struct OverlayPhoto: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let thumbURL: URL
    let photoURL: URL
    let width: Int
    let height: Int
    var year: Int? = nil
    /// What tells namesakes apart.
    let entity: String

    enum CodingKeys: String, CodingKey {
        case id, width, height, year, entity
        case thumbURL = "thumb_url", photoURL = "photo_url"
    }
}

struct OverlayPhotoOptions: Decodable, Sendable {
    static let limit = 8
    let options: [OverlayPhoto]

    enum CodingKeys: String, CodingKey { case options }

    init(options: [OverlayPhoto]) {
        self.options = Array(options.filter { WikimediaPhotos.allows($0.thumbURL) && WikimediaPhotos.allows($0.photoURL) }.prefix(Self.limit))
    }

    init(from decoder: any Decoder) throws {
        self.init(options: try decoder.container(keyedBy: CodingKeys.self).decode([OverlayPhoto].self, forKey: .options))
    }
}

/// The only way a real photo reaches the app: https on upload.wikimedia.org, without any Kria account header.
enum WikimediaPhotos {
    static let maxBytes = 20 * 1024 * 1024

    static func allows(_ url: URL) -> Bool {
        url.scheme == "https" && url.host() == "upload.wikimedia.org" && url.port == nil && url.user() == nil
    }

    static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 20
        configuration.timeoutIntervalForResource = 60
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-overlays") {
            configuration.protocolClasses = [OverlayPhotoFixtureProtocol.self]
        }
        #endif
        return URLSession(configuration: configuration)
    }()

    static func request(_ url: URL) throws -> URLRequest {
        guard allows(url) else { throw APIError.invalidResponse }
        var request = URLRequest(url: url)
        request.setValue("Kria/1.0 (https://usekria.com)", forHTTPHeaderField: "User-Agent")
        return request
    }

    static func data(from url: URL, session: URLSession = session) async throws -> Data {
        let (data, response) = try await session.data(for: request(url), delegate: Redirects())
        guard let response = response as? HTTPURLResponse, let final = response.url, allows(final) else { throw APIError.invalidResponse }
        guard response.statusCode == 200 else { throw APIError.requestFailed(status: response.statusCode) }
        guard !data.isEmpty, data.count <= maxBytes else { throw APIError.invalidResponse }
        return data
    }

    /// A redirect off Wikimedia's upload host is refused before it is followed.
    private final class Redirects: NSObject, URLSessionTaskDelegate, Sendable {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(request.url.flatMap { try? WikimediaPhotos.request($0) })
        }
    }
}

enum OverlayPhotoStyle: Sendable { case cutOut, card }

/// Lifts the subject out of a photo. A seam: the simulator may not carry Vision's model.
protocol SubjectLifting: Sendable {
    /// A transparent PNG cropped to what was found, or nil when no subject was found (or none can be looked for).
    func cutOut(_ data: Data) async -> Data?
}

struct VisionSubjectLifter: SubjectLifting {
    func cutOut(_ data: Data) async -> Data? {
        await Task.detached(priority: .userInitiated) { Self.lift(data) }.value
    }

    private static func lift(_ data: Data) -> Data? {
        // Drawn upright first, so the mask and the PNG agree whatever the file's orientation tag says.
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                        kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceThumbnailMaxPixelSize: 2048]
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        let handler = VNImageRequestHandler(cgImage: image)
        let request = VNGenerateForegroundInstanceMaskRequest()
        guard (try? handler.perform([request])) != nil, let found = request.results?.first, !found.allInstances.isEmpty,
              let masked = try? found.generateMaskedImage(ofInstances: found.allInstances, from: handler, croppedToInstancesExtent: true),
              let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        return CIContext().pngRepresentation(of: CIImage(cvPixelBuffer: masked), format: .RGBA8, colorSpace: space)
    }
}

enum OverlayPhotoLifting {
    static var current: any SubjectLifting {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-overlays") { return OverlayFixtureSubjectLifter() }
        #endif
        return VisionSubjectLifter()
    }
}

/// A downloaded Wikimedia thumbnail, shown whole. `AsyncImage` cannot name this app to the host.
struct WikimediaThumbnail: View {
    let url: URL
    @State private var image: UIImage?
    private static let cache = NSCache<NSURL, UIImage>()

    var body: some View {
        Group {
            if let image = image ?? Self.cache.object(forKey: url as NSURL) {
                Image(uiImage: image).resizable().scaledToFit()
            } else {
                Image(systemName: "photo").foregroundStyle(KriaColor.mutedInk)
            }
        }
        .task(id: url) {
            if let cached = Self.cache.object(forKey: url as NSURL) { image = cached; return }
            guard let data = try? await WikimediaPhotos.data(from: url), let loaded = UIImage(data: data) else { return }
            Self.cache.setObject(loaded, forKey: url as NSURL)
            image = loaded
        }
    }
}

/// The file a picked photo is uploaded as.
struct OverlayPhotoFile: Sendable {
    let url: URL
    /// The end of the file name, from the bytes alone: it finds this upload in the item's Visuals again, also when
    /// the pool already held the same picture under another subject's name.
    let marker: String
    /// A cut-out was asked for and no subject was found, so this is the plain photo.
    let fellBackToCard: Bool

    /// "Ada Lovelace 3fa29c1b04d2.png". The planner reads the file name as the picture's title.
    static func fileName(subject: String, data: Data, ext: String) -> (name: String, marker: String) {
        let unsafe = CharacterSet.controlCharacters.union(.newlines).union(CharacterSet(charactersIn: "/\\:"))
        let cleaned = subject.components(separatedBy: unsafe).joined(separator: " ")
            .trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: ".")))
        var title = String(cleaned.prefix(80))
        // File names are limited in bytes, not letters.
        while title.utf8.count > 160 { title.removeLast() }
        let digest = SHA256.hash(data: data).prefix(6).map { String(format: "%02x", $0) }.joined()
        let marker = digest + "." + ext
        return ((title.isEmpty ? "" : title + " ") + marker, marker)
    }

    /// Writes `data` (a downloaded photo) as it will be uploaded: its own bytes for a card, a transparent PNG for a cut-out.
    static func make(_ data: Data, subject: String, style: OverlayPhotoStyle, lifter: any SubjectLifting,
                     directory: URL = FileManager.default.temporaryDirectory.appendingPathComponent("overlay-photos", isDirectory: true)) async throws -> OverlayPhotoFile {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let type = CGImageSourceGetType(source).flatMap({ UTType($0 as String) }),
              type == .jpeg || type == .png else { throw APIError.invalidResponse }
        var bytes = data
        var ext = type == .png ? "png" : "jpg"
        var fellBack = false
        if style == .cutOut {
            if let lifted = await lifter.cutOut(data) { bytes = lifted; ext = "png" } else { fellBack = true }
        }
        let (name, marker) = fileName(subject: subject, data: bytes, ext: ext)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(name, isDirectory: false)
        try bytes.write(to: url, options: .atomic)
        return OverlayPhotoFile(url: url, marker: marker, fellBackToCard: fellBack)
    }
}

/// Puts a photo file into the item's Visuals through the same background uploader a pasted picture takes, and waits
/// until the server calls it ready. Ready, not merely received: Save refuses a card whose asset is not ready.
@MainActor enum OverlayPhotoUpload {
    static let pollRounds = 120

    static func upload(_ file: OverlayPhotoFile, uploads: BackgroundUploadCoordinator, api: any KriaAPIClient,
                       projectID: UUID, itemID: String, pollInterval: Duration = .seconds(1)) async throws -> String {
        func matches() async throws -> [CreationVisual] {
            try await api.visuals(itemID: itemID).assets.filter { $0.kind == "image" && $0.sourceFilename?.hasSuffix(file.marker) == true }
        }
        let before = try await matches()
        // Already there from an earlier try: not uploaded twice.
        if let ready = before.first(where: { $0.status == "ready" }) { return ready.id }
        let recordID = UUID()
        if let failed = before.first(where: { $0.status == "failed" }) {
            // The pool answers the same bytes with this row for good, so its analysis is asked for again.
            _ = try await api.retryVisual(itemID: itemID, assetID: failed.id)
        } else {
            let accepted = await Perf.measureAsync("overlay.photo.upload") {
                await uploads.enqueue(fileURL: file.url, projectID: projectID, source: .files, consentGiven: true,
                                      purpose: .cloudRenderSource, role: .visual, itemID: itemID, recordID: recordID)
            }
            guard accepted else { throw APIError.invalidResponse }
        }
        return try await Perf.measureAsync("overlay.photo.ready") {
            for _ in 0..<pollRounds {
                try Task.checkCancellation()
                let found = (try? await matches()) ?? []
                if let ready = found.first(where: { $0.status == "ready" }) { return ready.id }
                if found.contains(where: { $0.status == "failed" }) { break }
                // The transfer or the registration gave up before the pool had the picture.
                if found.isEmpty, uploads.failures.contains(where: { $0.id == recordID }) { break }
                try await Task.sleep(for: pollInterval)
            }
            throw APIError.invalidResponse
        }
    }
}
