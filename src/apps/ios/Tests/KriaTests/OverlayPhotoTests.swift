import AVFoundation
import KriaMediaEngine
import UIKit
import XCTest
@testable import Kria

/// KRI-1763, real photos for a named person or place. Ways it could fail, each covered below:
/// a new plan key breaks a saved draft or an older server's plan; a photo comes from somewhere other than Wikimedia,
/// or is asked for without naming the app; an AI picture is paid for, or a face is picked, without a tap; several
/// photos of one row collide in id or time; one failed photo leaves half a pick; the file name loses the person's
/// name; a cut-out loses its transparency on the way up, on screen or through Save; a retry uploads twice.
final class OverlayPhotoTests: XCTestCase {
    private static let host = "https://upload.wikimedia.org/fixture/"

    private static func photo(_ number: Int, width: Int = 600, height: Int = 900) -> OverlayPhoto {
        OverlayPhoto(id: "File:Shape \(number).jpg", thumbURL: URL(string: host + "thumb/\(number)-\(width)x\(height).jpg")!,
                     photoURL: URL(string: host + "\(number)-\(width)x\(height).jpg")!, width: width, height: height, year: 1840, entity: "Fixture")
    }

    private static func row(_ title: String, start: Double = 0.2, end: Double = 2.2, subject: Bool = true) -> OverlayProposal {
        OverlayProposal(id: UUID().uuidString, kind: .image, title: title, prompt: "A picture of " + title, startS: start, endS: end,
                        xFrac: 0.4, yFrac: 0.3, scale: 0.4, reason: "Fixture",
                        photoSubject: subject ? PhotoSubject(name: title, kind: .person) : nil)
    }

    @MainActor private static func plan(_ rows: [OverlayProposal], for session: NativeEditorSession) throws -> OverlayPlan {
        OverlayPlan(documentFingerprint: try session.overlayDocumentFingerprint(),
                    baseGeneration: session.document.revision.baseGeneration, overlays: rows, message: "")
    }

    /// A prepared picture as `prepareOverlayPicture` hands it over, from a local file.
    @MainActor private static func prepared(_ row: OverlayProposal, assetID: String, file: URL,
                                            size: MediaSize = MediaSize(width: 600, height: 900)) throws -> NativeEditorSession.PreparedOverlayPicture {
        let asset = CreationVisual(id: assetID, kind: "image", status: "ready", sourceFilename: file.lastPathComponent, displayURL: nil,
                                   previewURL: nil, retryable: nil, gcsPath: "fixture/" + assetID, sourceURL: nil, durationS: nil, mediaStatus: nil)
        let block = try XCTUnwrap(NativeVisualAuthoring.plannedOverlay(asset: asset, proposal: row, z: 0))
        let source = ResolvedEditorSource(clipIndex: -1, mediaID: assetID,
            asset: MediaAsset(id: assetID, relativePath: file.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: file),
                              naturalSize: size), url: file)
        return .init(proposal: row, block: block, source: source)
    }

    private static func shapeFile() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".jpg")
        try XCTUnwrap(OverlayPhotoFixtureProtocol.shape("1-60x90")).write(to: url)
        return url
    }

    private static func alpha(_ data: Data, x: Double, y: Double) throws -> UInt8 {
        let image = try XCTUnwrap(UIImage(data: data)?.cgImage)
        var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
        let context = try XCTUnwrap(CGContext(data: &bytes, width: image.width, height: image.height, bitsPerComponent: 8,
            bytesPerRow: image.width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        let column = min(image.width - 1, Int(Double(image.width) * x)), line = min(image.height - 1, Int(Double(image.height) * y))
        return bytes[(line * image.width + column) * 4 + 3]
    }

    // MARK: Plan and options

    func testPhotoSubjectIsOptionalSurvivesASavedDraftAndNeverFailsAPlan() throws {
        func decode(_ extra: String) throws -> OverlayProposal {
            let json = """
            {"id":"\(UUID().uuidString)","kind":"image","title":"Ada Lovelace","prompt":"p","text":"","start_s":0,"end_s":1,
             "x_frac":0.5,"y_frac":0.5,"scale":0.3,"reason":"r"\(extra)}
            """
            return try JSONDecoder().decode(OverlayProposal.self, from: Data(json.utf8))
        }
        XCTAssertNil(try decode("").photoSubject, "a draft saved before this build still restores")
        XCTAssertFalse(try decode("").offersPhotos)
        let named = try decode(#","photo_subject":{"name":"Ada Lovelace","kind":"person"}"#)
        XCTAssertEqual(named.photoSubject, PhotoSubject(name: "Ada Lovelace", kind: .person))
        XCTAssertTrue(named.offersPhotos)
        XCTAssertEqual(try JSONDecoder().decode(OverlayProposal.self, from: JSONEncoder().encode(named)).photoSubject, named.photoSubject)
        XCTAssertNil(try decode(#","photo_subject":{"name":"X","kind":"starship"}"#).photoSubject)
        XCTAssertNil(try decode(#","photo_subject":null"#).photoSubject)
    }

    func testOnlyWikimediaUploadAddressesAreOffered() throws {
        func option(_ id: String, _ url: String) -> String {
            #"{"id":"\#(id)","thumb_url":"\#(url)","photo_url":"\#(url)","width":1,"height":1,"year":null,"entity":"e"}"#
        }
        let bad = ["http://upload.wikimedia.org/a.jpg", "https://upload.wikimedia.org.example.invalid/a.jpg",
                   "https://commons.wikimedia.org/a.jpg", "https://upload.wikimedia.org:8443/a.jpg",
                   "https://user@upload.wikimedia.org/a.jpg", "file:///etc/hosts"]
        let rows = bad.enumerated().map { option("bad\($0.offset)", $0.element) }
            + (0..<10).map { option("good\($0)", "https://upload.wikimedia.org/\($0).jpg") }
        let json = #"{"name":"n","options":[\#(rows.joined(separator: ","))]}"#
        let options = try JSONDecoder().decode(OverlayPhotoOptions.self, from: Data(json.utf8)).options
        XCTAssertEqual(options.map(\.id), (0..<8).map { "good\($0)" })
    }

    func testADownloadNamesTheAppAndNeverLeavesWikimedia() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [WikimediaServer.self]
        let session = URLSession(configuration: configuration)
        WikimediaServer.reset()

        let data = try await WikimediaPhotos.data(from: URL(string: "https://upload.wikimedia.org/ok.jpg")!, session: session)
        XCTAssertEqual(data, Data("picture".utf8))
        XCTAssertEqual(WikimediaServer.seen.map(\.agent), ["Kria/1.0 (https://usekria.com)"])
        XCTAssertEqual(WikimediaServer.seen.map(\.authorization), [nil])

        for address in ["http://upload.wikimedia.org/ok.jpg", "https://elsewhere.invalid/ok.jpg",
                        "https://upload.wikimedia.org/redirect.jpg", "https://upload.wikimedia.org/missing.jpg"] {
            do {
                _ = try await WikimediaPhotos.data(from: URL(string: address)!, session: session)
                XCTFail(address)
            } catch { }
        }
        XCTAssertFalse(WikimediaServer.seen.contains { $0.host != "upload.wikimedia.org" }, "nothing was asked elsewhere")
    }

    // MARK: Picking

    @MainActor func testNothingIsPickedOrMadeForANamedRowWithoutATap() throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let named = Self.row("Ada Lovelace"), idea = Self.row("Idea", start: 2.4, end: 3.0, subject: false)
        let plan = try Self.plan([named, idea], for: session)

        let untouched = OverlayChoices(plan: plan, session: session, made: [:])
        XCTAssertEqual(untouched.toMake.map(\.id), [idea.id], "Make all pictures leaves the named row alone")
        XCTAssertEqual(untouched.photoRows.map(\.id), [named.id])
        XCTAssertEqual(untouched.count(.init()), 0)

        let ai = OverlaySelection(rows: [named.id])
        let asked = OverlayChoices(plan: plan, session: session, made: [:], selection: ai)
        XCTAssertEqual(asked.toMake.map(\.id), [named.id, idea.id], "its AI tile asks for it")
        XCTAssertTrue(asked.awaitsMaking(ai))

        let made = OverlayChoices(plan: plan, session: session, made: [named.id: "ai", idea.id: "idea"])
        XCTAssertEqual(made.ready.map(\.id), [idea.id], "a named row's picture is not a grid tile")
        XCTAssertEqual(made.allPick(), [idea.id], "Select all never picks a named person or place")
        XCTAssertFalse(made.awaitsMaking(ai))
        XCTAssertTrue(made.placements(.init(), isTaken: { _ in false }).isEmpty)
    }

    @MainActor func testPhotosAreCountedAgainstTheRoomAndTheRowsWindow() throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let short = Self.row("Short", start: 0.5, end: 0.75)
        let plan = try Self.plan([short], for: session)
        var selection = OverlaySelection()
        selection.toggle(Self.photo(1), row: short.id)
        selection.toggle(Self.photo(2), row: short.id)
        let choices = OverlayChoices(plan: plan, session: session, made: [:], selection: selection)
        XCTAssertFalse(choices.canPick(Self.photo(3), of: short, in: selection), "a quarter second holds two pictures")
        XCTAssertFalse(choices.canPick(short, in: selection))
        XCTAssertTrue(choices.canPick(Self.photo(1), of: short, in: selection), "a picked photo can always be unpicked")
        XCTAssertEqual(choices.pictureCount(selection), 2)
        XCTAssertTrue(choices.placements(selection, isTaken: { _ in false }).allSatisfy { $0.proposal.isValid(duration: 4) })

        let filler = (session.document.visualBlocks.count..<(NativeShotVersions.mostVisuals - 1)).map { _ in
            EditorVisualBlock(id: UUID().uuidString, kind: "media", startS: 0, endS: 1, raw: [:])
        }
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(contentsOf: filler) }
        let long = Self.row("Long")
        let full = try Self.plan([long], for: session)
        var one = OverlaySelection()
        one.toggle(Self.photo(1), row: long.id)
        let nearly = OverlayChoices(plan: full, session: session, made: [:], selection: one)
        XCTAssertEqual(nearly.room, 1)
        XCTAssertFalse(nearly.canPick(Self.photo(2), of: long, in: one))
        XCTAssertFalse(nearly.canPick(long, in: one))
    }

    @MainActor func testSeveralPhotosFollowEachOtherInTheRowsWindow() throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let named = Self.row("Ada Lovelace", start: 0.2, end: 2.0)
        let plan = try Self.plan([named], for: session)
        var selection = OverlaySelection(rows: [named.id])
        selection.toggle(Self.photo(2), row: named.id)
        selection.toggle(Self.photo(1), row: named.id)
        let choices = OverlayChoices(plan: plan, session: session, made: [named.id: "ai-asset"], selection: selection)

        let placements = choices.placements(selection, isTaken: { _ in false })
        XCTAssertEqual(placements.map(\.source), [.photo(Self.photo(2)), .photo(Self.photo(1)), .made("ai-asset")], "tap order, then AI")
        XCTAssertEqual(placements[0].proposal.id, named.id, "the first keeps the row's id")
        XCTAssertEqual(Set(placements.map(\.proposal.id)).count, 3)
        XCTAssertTrue(placements.allSatisfy { UUID(uuidString: $0.proposal.id) != nil })
        for (index, expected) in [(0.2, 0.8), (0.8, 1.4), (1.4, 2.0)].enumerated() {
            XCTAssertEqual(placements[index].proposal.startS, expected.0, accuracy: 0.000_001)
            XCTAssertEqual(placements[index].proposal.endS, expected.1, accuracy: 0.000_001)
        }
        XCTAssertEqual(placements[2].proposal.endS, named.endS)
        XCTAssertEqual(choices.placements(selection, isTaken: { _ in false }).map(\.proposal.id), placements.map(\.proposal.id),
                       "a retry asks for the same ids")
        let taken = placements[1].proposal.id
        XCTAssertNotEqual(choices.placements(selection, isTaken: { $0 == taken })[1].proposal.id, taken)
    }

    @MainActor func testAPickIsPlacedWholeAsOneUndoOrNotAtAll() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let named = Self.row("Ada Lovelace")
        let plan = try Self.plan([named], for: session)
        var selection = OverlaySelection()
        selection.toggle(Self.photo(1), row: named.id)
        selection.toggle(Self.photo(2), row: named.id)
        let placements = OverlayChoices(plan: plan, session: session, made: [:], selection: selection)
            .placements(selection, isTaken: session.containsOverlayProposal)
        let file = try Self.shapeFile()

        do {
            _ = try await OverlayBatch.place(placements, plan: plan, session: session, made: [:], importPhoto: { _, photo in
                guard photo.id == Self.photo(1).id else { throw APIError.invalidResponse }
                return .init(assetID: "one", fellBackToCard: false)
            }, prepare: { try Self.prepared($0, assetID: $1, file: file) })
            XCTFail("half a pick was placed")
        } catch {
            XCTAssertEqual(error as? OverlayBatch.PlaceError, .notAdded(1))
        }
        XCTAssertEqual(session.document, before)

        let fellBack = try await OverlayBatch.place(placements, plan: plan, session: session, made: [:], importPhoto: { _, photo in
            .init(assetID: photo.id == Self.photo(1).id ? "one" : "two", fellBackToCard: photo.id == Self.photo(2).id)
        }, prepare: { try Self.prepared($0, assetID: $1, file: file) })
        XCTAssertEqual(fellBack, 1)
        let added = session.document.visualBlocks.filter { block in placements.contains { $0.proposal.id == block.id } }
        XCTAssertEqual(added.sorted { $0.startS < $1.startS }.map { $0.raw["asset_id"]?.stringValue }, ["one", "two"])
        XCTAssertTrue(added.allSatisfy { $0.raw["transform"]?.objectValue?["fit_mode"] == .string("contain") }, "its own aspect, not a square crop")
        session.undo()
        XCTAssertEqual(session.document, before, "one undo takes both back")
    }

    // MARK: The file and the upload

    func testTheFileCarriesTheNameAndKeepsItsKind() async throws {
        let photo = try XCTUnwrap(OverlayPhotoFixtureProtocol.shape("1-600x900"))
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let lifter = OverlayFixtureSubjectLifter()

        let card = try await OverlayPhotoFile.make(photo, subject: "Ada Lovelace", style: .card, lifter: lifter, directory: directory)
        XCTAssertEqual(card.url.lastPathComponent, "Ada Lovelace " + card.marker)
        XCTAssertEqual(card.url.pathExtension, "jpg")
        XCTAssertEqual(try Data(contentsOf: card.url), photo, "a card is the photo's own bytes")
        XCTAssertFalse(card.fellBackToCard)

        let cut = try await OverlayPhotoFile.make(photo, subject: "Ada Lovelace", style: .cutOut, lifter: lifter, directory: directory)
        XCTAssertEqual(cut.url.pathExtension, "png")
        XCTAssertEqual(try Self.alpha(Data(contentsOf: cut.url), x: 0.01, y: 0.01), 0)
        XCTAssertEqual(try Self.alpha(Data(contentsOf: cut.url), x: 0.5, y: 0.5), 255)
        XCTAssertNotEqual(cut.marker, card.marker)

        let landscape = try XCTUnwrap(OverlayPhotoFixtureProtocol.shape("2-900x600"))
        let fallback = try await OverlayPhotoFile.make(landscape, subject: "Ada Lovelace", style: .cutOut, lifter: lifter, directory: directory)
        XCTAssertTrue(fallback.fellBackToCard)
        XCTAssertEqual(try Data(contentsOf: fallback.url), landscape)

        let awkward = OverlayPhotoFile.fileName(subject: "../AC/DC:\n" + String(repeating: "ğ", count: 300), data: photo, ext: "png")
        XCTAssertFalse(awkward.name.contains("/"))
        XCTAssertFalse(awkward.name.hasPrefix("."))
        XCTAssertLessThanOrEqual(awkward.name.utf8.count, 255)
        XCTAssertTrue(awkward.name.hasSuffix(awkward.marker))

        do {
            _ = try await OverlayPhotoFile.make(Data("<svg/>".utf8), subject: "x", style: .card, lifter: lifter, directory: directory)
            XCTFail("only a JPEG or PNG is uploaded")
        } catch { }
    }

    /// The real uploader against a recording server: what is sent keeps its transparency and the person's name,
    /// the wait lasts until the pool says ready, and a retry sends nothing.
    @MainActor func testACutOutUploadsThroughTheVisualPoolWithItsTransparencyAndName() async throws {
        PhotoPoolServer.reset()
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PhotoPoolServer.self]
        let api = KriaAPI(baseURL: URL(string: "https://photo-pool.invalid")!, tokenStore: PhotoPoolServer.Tokens(),
                          session: URLSession(configuration: configuration))
        let key = "overlay-photo-tests-" + UUID().uuidString
        let uploads = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)
        defer { UserDefaults.standard.removeObject(forKey: key) }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let photo = try XCTUnwrap(OverlayPhotoFixtureProtocol.shape("1-600x900"))
        let file = try await OverlayPhotoFile.make(photo, subject: "Ada Lovelace", style: .cutOut,
                                                   lifter: OverlayFixtureSubjectLifter(), directory: directory)

        let id = try await OverlayPhotoUpload.upload(file, uploads: uploads, api: api, projectID: UUID(), itemID: "item",
                                                     pollInterval: .milliseconds(20))
        XCTAssertEqual(id, "pool-asset")
        XCTAssertEqual(PhotoPoolServer.filename, "Ada Lovelace " + file.marker)
        XCTAssertEqual(PhotoPoolServer.contentType, "image/png")
        let sent = try XCTUnwrap(PhotoPoolServer.sent)
        XCTAssertEqual(sent, try Data(contentsOf: file.url), "the bytes arrive as written")
        XCTAssertEqual(try Self.alpha(sent, x: 0.01, y: 0.01), 0)
        XCTAssertGreaterThanOrEqual(PhotoPoolServer.reads, 3, "it waited past 'queued'")

        let again = try await OverlayPhotoUpload.upload(file, uploads: uploads, api: api, projectID: UUID(), itemID: "item",
                                                        pollInterval: .milliseconds(20))
        XCTAssertEqual(again, id)
        XCTAssertEqual(PhotoPoolServer.transfers, 1)
    }

    /// The pool keeps answering the same bytes with the failed row, so a second try has to ask for the analysis again.
    @MainActor func testAPhotoWhoseAnalysisFailedIsAnalysedAgainAndNotUploadedAgain() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PhotoPoolServer.self]
        let api = KriaAPI(baseURL: URL(string: "https://photo-pool.invalid")!, tokenStore: PhotoPoolServer.Tokens(),
                          session: URLSession(configuration: configuration))
        let key = "overlay-photo-tests-" + UUID().uuidString
        let uploads = BackgroundUploadCoordinator(api: api, defaultsKey: key, sessionConfiguration: configuration)
        defer { UserDefaults.standard.removeObject(forKey: key) }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let photo = try XCTUnwrap(OverlayPhotoFixtureProtocol.shape("1-600x900"))
        let file = try await OverlayPhotoFile.make(photo, subject: "Ada Lovelace", style: .card,
                                                   lifter: OverlayFixtureSubjectLifter(), directory: directory)
        func upload() async throws -> String {
            try await OverlayPhotoUpload.upload(file, uploads: uploads, api: api, projectID: UUID(), itemID: "item",
                                                pollInterval: .milliseconds(20))
        }

        PhotoPoolServer.reset()
        PhotoPoolServer.filename = "Ada Lovelace " + file.marker
        PhotoPoolServer.analysisFailed = true
        let id = try await upload()
        XCTAssertEqual(id, "pool-asset")
        XCTAssertEqual(PhotoPoolServer.reanalyses, 1)
        XCTAssertEqual(PhotoPoolServer.transfers, 0)

        PhotoPoolServer.reset()
        PhotoPoolServer.filename = "Ada Lovelace " + file.marker
        PhotoPoolServer.analysisFailed = true
        PhotoPoolServer.failsAgain = true
        do {
            _ = try await upload()
            XCTFail("a second failure is an error")
        } catch { }
        XCTAssertEqual(PhotoPoolServer.reanalyses, 1)
        XCTAssertLessThan(PhotoPoolServer.reads, 5, "it does not wait out the whole poll")
    }

    /// The cut-out as the editor draws and saves it: the video shows through where the photo was cut away.
    @MainActor func testACutOutStaysTransparentOnTheVideoAndThroughSaveAndReopen() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.sourceText)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        // A magenta field around a green disc: cut out, the magenta must be gone.
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let photo = try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 240, height: 240), format: format).image { context in
            UIColor.magenta.setFill(); context.fill(CGRect(x: 0, y: 0, width: 240, height: 240))
            UIColor.green.setFill(); UIBezierPath(ovalIn: CGRect(x: 0, y: 0, width: 240, height: 240).insetBy(dx: 40, dy: 40)).fill()
        }.pngData())
        let file = try await OverlayPhotoFile.make(photo, subject: "Shape", style: .cutOut, lifter: DiscLifter(), directory: directory)
        let row = OverlayProposal(id: UUID().uuidString, kind: .image, title: "Shape", prompt: "p", startS: 0.5, endS: 1.5,
                                  xFrac: 0.5, yFrac: 0.4, scale: 0.5, reason: "Fixture")
        let picture = try Self.prepared(row, assetID: "cut-out", file: file.url, size: MediaSize(width: 240, height: 240))
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(picture.block) }

        let reopened = EditorDocument(snapshot: session.document.encodeSnapshot())
        let saved = try XCTUnwrap(reopened.visualBlocks.first { $0.id == row.id })
        XCTAssertEqual([saved.startS, saved.endS], [0.5, 1.5])
        for key in ["asset_id", "src_gcs_path", "media_kind", "scale", "x_frac", "y_frac", "transform"] {
            XCTAssertEqual(saved.raw[key], picture.block.raw[key], key)
        }

        let video = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        await session.prepareFixtureSourcePreview(url: video, mediaSources: ["visual:" + row.id + ":" + row.id: picture.source])
        XCTAssertEqual(session.sourcePreviewState, .ready)
        let exported = try await session.exportDisplayedSourcePreview()
        defer { try? FileManager.default.removeItem(at: exported.cleanupURL) }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: exported.fileURL))
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let frame = try await generator.image(at: CMTime(seconds: 1.0, preferredTimescale: 600)).image
        XCTAssertGreaterThan(pixels(frame) { $0 < 80 && $1 > 200 && $2 < 80 }, 500, "the disc is on the video")
        XCTAssertLessThan(pixels(frame) { $0 > 200 && $1 < 60 && $2 > 200 }, 50, "the cut-away field is not")
        let shot = XCTAttachment(image: UIImage(cgImage: frame))
        shot.name = "cut-out-export-frame"
        shot.lifetime = .keepAlways
        add(shot)
    }

    private func pixels(_ image: CGImage, _ matches: (UInt8, UInt8, UInt8) -> Bool) -> Int {
        var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
        guard let context = CGContext(data: &bytes, width: image.width, height: image.height, bitsPerComponent: 8,
            bytesPerRow: image.width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return 0 }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        return stride(from: 0, to: bytes.count, by: 4).reduce(0) { $0 + (matches(bytes[$1], bytes[$1 + 1], bytes[$1 + 2]) ? 1 : 0) }
    }
}

/// Keeps the middle disc of a square picture.
private struct DiscLifter: SubjectLifting {
    func cutOut(_ data: Data) async -> Data? {
        guard let image = UIImage(data: data) else { return nil }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = false
        return UIGraphicsImageRenderer(size: image.size, format: format).pngData { _ in
            UIBezierPath(ovalIn: CGRect(origin: .zero, size: image.size).insetBy(dx: 44, dy: 44)).addClip()
            image.draw(at: .zero)
        }
    }
}

private final class WikimediaServer: URLProtocol, @unchecked Sendable {
    struct Request: Sendable { let host: String?; let agent: String?; let authorization: String? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var requests: [Request] = []
    static var seen: [Request] { lock.withLock { requests } }
    static func reset() { lock.withLock { requests = [] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url!
        Self.lock.withLock {
            Self.requests.append(.init(host: url.host(), agent: request.value(forHTTPHeaderField: "User-Agent"),
                                       authorization: request.value(forHTTPHeaderField: "Authorization")))
        }
        if url.lastPathComponent == "redirect.jpg" {
            let response = HTTPURLResponse(url: url, statusCode: 302, httpVersion: nil, headerFields: ["Location": "https://elsewhere.invalid/x.jpg"])!
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: URL(string: "https://elsewhere.invalid/x.jpg")!), redirectResponse: response)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocolDidFinishLoading(self)
            return
        }
        let status = url.lastPathComponent == "ok.jpg" ? 200 : 404
        client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data("picture".utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

/// The visual pool's four calls, plus the storage PUT, recording what arrives.
private final class PhotoPoolServer: URLProtocol, @unchecked Sendable {
    struct Tokens: TokenStore {
        func read() throws -> MobileSession? { nil }
        func write(_ session: MobileSession) throws {}
        func delete() throws {}
    }

    private static let lock = NSLock()
    nonisolated(unsafe) static var sent: Data?
    nonisolated(unsafe) static var filename: String?
    nonisolated(unsafe) static var contentType: String?
    nonisolated(unsafe) static var transfers = 0
    nonisolated(unsafe) static var reads = 0
    nonisolated(unsafe) static var analysisFailed = false
    nonisolated(unsafe) static var failsAgain = false
    nonisolated(unsafe) static var reanalyses = 0
    static func reset() {
        lock.withLock { sent = nil; filename = nil; contentType = nil; transfers = 0; reads = 0; analysisFailed = false; failsAgain = false; reanalyses = 0 }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    private func body() -> Data {
        var data = request.httpBody ?? Data()
        if data.isEmpty, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable { let count = stream.read(&buffer, maxLength: buffer.count); if count <= 0 { break }; data.append(buffer, count: count) }
        }
        return data
    }

    override func startLoading() {
        let url = request.url!, method = request.httpMethod ?? "GET"
        let fields = (try? JSONSerialization.jsonObject(with: body())) as? [String: Any]
        func asset(_ status: String) -> [String: Any] {
            ["id": "pool-asset", "kind": "image", "status": status, "source_filename": Self.filename ?? "", "gcs_path": "pool/asset.png"]
        }
        var reply: Any = ["detail": "not stubbed"]
        var status = 200
        Self.lock.lock()
        if url.path.hasSuffix("/assets/upload-urls") {
            let file = (fields?["files"] as? [[String: Any]])?.first
            Self.filename = file?["filename"] as? String
            Self.contentType = file?["content_type"] as? String
            reply = ["urls": [["reservation_id": "reservation", "upload_url": "https://photo-pool.invalid/put", "gcs_path": "pool/asset.png", "upload_headers": [:]]]]
        } else if url.path == "/put" {
            Self.sent = body()
            Self.transfers += 1
            reply = [:]
        } else if url.path.hasSuffix("/assets"), method == "POST" {
            reply = asset("queued")
        } else if url.path.hasSuffix("/reanalyze") {
            Self.reanalyses += 1
            Self.analysisFailed = Self.failsAgain
            reply = asset("queued")
        } else if url.path.hasSuffix("/assets") {
            let known = Self.sent != nil || Self.analysisFailed || Self.reanalyses > 0
            if Self.sent != nil || Self.reanalyses > 0 { Self.reads += 1 }
            let state = Self.analysisFailed ? "failed" : Self.reads >= 3 ? "ready" : "analyzing"
            reply = ["max_assets": 20, "assets": known ? [asset(state)] : []]
        } else if url.path.hasPrefix("/creation-threads/") {
            reply = ["id": url.lastPathComponent, "title": "Fixture", "status": "active", "revision": 1, "updated_at": "2026-01-01T00:00:00Z"]
        } else {
            status = 404
        }
        Self.lock.unlock()
        client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: reply))
        client?.urlProtocolDidFinishLoading(self)
    }
}
