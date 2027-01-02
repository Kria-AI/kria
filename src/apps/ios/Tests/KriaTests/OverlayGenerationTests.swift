import XCTest
import AVFoundation
import UIKit
import KriaMediaEngine
@testable import Kria

final class OverlayGenerationTests: XCTestCase {
    @MainActor func testGeneratedImageUsesOrdinaryVisualCustomizationAndSnapshotPersistence() throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let asset = CreationVisual(id: "generated-fixture", kind: "image", status: "ready", sourceFilename: "icon.png", displayURL: nil, previewURL: nil, retryable: nil, gcsPath: "fixture/icon.png", sourceURL: nil, durationS: nil, mediaStatus: nil)
        let row = OverlayProposal(id: UUID().uuidString, kind: .image, title: "Icon", prompt: "A clean icon", startS: 0.5, endS: 1.5, xFrac: 0.2, yFrac: 0.3, scale: 0.2, reason: "Synthetic fixture")
        let block = try XCTUnwrap(NativeVisualAuthoring.plannedOverlay(asset: asset, proposal: row, z: 2))
        XCTAssertEqual(block.kind, "media")
        XCTAssertEqual(block.raw["media_kind"], .string("image"))
        XCTAssertEqual(block.raw["origin"], .string("user"))
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(block) }
        session.undo()
        XCTAssertEqual(session.document, before)
        session.redo()
        let selected = EditorSelection(kind: .visualBlock, id: row.id)
        session.setVisualBlockOverlayLayout(id: row.id, x: 0.82, y: 0.4, scale: 0.65)
        session.setVisualBlockTiming(id: row.id, startS: 1, endS: 3)
        session.setVisualBlockTransform(id: row.id, fitMode: "cover", zoom: 2)
        session.setVisualEditorStyle(selected, key: "rotation_deg", value: .number(20))
        session.moveVisualLayer(selected, by: -1)
        let reopened = EditorDocument(snapshot: session.document.encodeSnapshot())
        let saved = try XCTUnwrap(reopened.visualBlocks.first { $0.id == row.id })
        XCTAssertEqual(saved.startS, 1)
        XCTAssertEqual(saved.endS, 3)
        XCTAssertEqual(saved.raw["x_frac"], .number(0.82))
        XCTAssertEqual(saved.raw["y_frac"], .number(0.4))
        XCTAssertEqual(saved.raw["scale"], .number(0.65))
        XCTAssertEqual(saved.raw["transform"]?.objectValue?["zoom"], .number(2))
        XCTAssertEqual(saved.raw["editor_style"]?.objectValue?["rotation_deg"], .number(20))
        XCTAssertEqual(reopened.visualBlocks.count, before.visualBlocks.count + 1)
    }

    @MainActor func testTransparentFixtureOverlayExportsAtItsPlannedWindow() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.sourceText)
        let imageURL = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".png")
        defer { try? FileManager.default.removeItem(at: imageURL) }
        let format = UIGraphicsImageRendererFormat()
        format.opaque = false
        let graphic = UIGraphicsImageRenderer(size: CGSize(width: 240, height: 240), format: format).image { _ in
            UIColor.magenta.setFill()
            UIBezierPath(ovalIn: CGRect(x: 20, y: 20, width: 200, height: 200)).fill()
        }
        try XCTUnwrap(graphic.pngData()).write(to: imageURL)
        let row = OverlayProposal(id: UUID().uuidString, kind: .image, title: "Synthetic cutout", prompt: "Fixture circle", startS: 0.5, endS: 1.5, xFrac: 0.8, yFrac: 0.2, scale: 0.2, reason: "Offline compositor fixture")
        let asset = CreationVisual(id: "synthetic-overlay", kind: "image", status: "ready", sourceFilename: "fixture.png", displayURL: nil, previewURL: nil, retryable: nil, gcsPath: "fixture.png", sourceURL: nil, durationS: nil, mediaStatus: nil)
        let block = try XCTUnwrap(NativeVisualAuthoring.plannedOverlay(asset: asset, proposal: row, z: 10))
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(block) }
        let fingerprint = try SHA256Fingerprinter().fingerprint(file: imageURL)
        let source = ResolvedEditorSource(clipIndex: -1, mediaID: asset.id,
            asset: MediaAsset(id: asset.id, relativePath: imageURL.lastPathComponent, fingerprint: fingerprint,
                naturalSize: MediaSize(width: 240, height: 240)), url: imageURL)
        let video = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        await session.prepareFixtureSourcePreview(url: video, mediaSources: ["visual:" + row.id + ":" + row.id: source])
        XCTAssertEqual(session.sourcePreviewState, .ready)
        let exported = try await session.exportDisplayedSourcePreview()
        defer { try? FileManager.default.removeItem(at: exported.cleanupURL) }
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: exported.fileURL))
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        let before = try await generator.image(at: CMTime(seconds: 0.2, preferredTimescale: 600)).image
        let during = try await generator.image(at: CMTime(seconds: 0.8, preferredTimescale: 600)).image
        let after = try await generator.image(at: CMTime(seconds: 1.8, preferredTimescale: 600)).image
        XCTAssertGreaterThan(magentaPixels(during), magentaPixels(before) + 500)
        XCTAssertLessThan(magentaPixels(after), 100)
        let attachment = XCTAttachment(contentsOfFile: exported.fileURL)
        attachment.name = "native-overlay-synthetic-export"
        attachment.lifetime = .keepAlways
        add(attachment)
        let frame = XCTAttachment(image: UIImage(cgImage: during))
        frame.name = "native-overlay-synthetic-frame"
        frame.lifetime = .keepAlways
        add(frame)
    }

    private func magentaPixels(_ image: CGImage) -> Int {
        var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
        guard let context = CGContext(data: &bytes, width: image.width, height: image.height, bitsPerComponent: 8,
            bytesPerRow: image.width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return 0 }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        return stride(from: 0, to: bytes.count, by: 4).reduce(0) { count, index in
            count + (bytes[index] > 210 && bytes[index + 1] < 50 && bytes[index + 2] > 210 ? 1 : 0)
        }
    }

    @MainActor func testAppliedNumberKeepsAuthoredTimeSurvivesReopenAndUndoesOnce() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let row = OverlayProposal(id: UUID().uuidString, kind: .text, title: "Number", prompt: "", text: "10", startS: 0.5, endS: 1.5, xFrac: 0.2, yFrac: 0.3, scale: 0.2, reason: "Spoken number")
        let plan = OverlayPlan(documentFingerprint: try session.overlayDocumentFingerprint(), baseGeneration: before.revision.baseGeneration, overlays: [row], message: "")
        session.seek(to: 3)
        try await session.applyOverlayProposal(row, assetID: nil, plan: plan)
        try await session.applyOverlayProposal(row, assetID: nil, plan: plan)
        let added = try XCTUnwrap(session.document.textElements.first { $0.id == row.id })
        XCTAssertEqual(added.startS, 0.5)
        XCTAssertEqual(added.endS, 1.5)
        XCTAssertEqual(session.document.textElements.filter { $0.id == row.id }.count, 1)
        XCTAssertEqual(session.document.clips, before.clips)
        let reopened = EditorDocument(snapshot: session.document.encodeSnapshot())
        XCTAssertEqual(reopened.textElements.first { $0.id == row.id }?.text, "10")
        XCTAssertEqual(reopened.textElements.first { $0.id == row.id }?.startS, 0.5)
        session.undo()
        XCTAssertEqual(session.document, before)
        session.redo()
        XCTAssertTrue(session.containsOverlayProposal(row.id))
    }

    @MainActor func testUnsavedChangeRejectsAPlanWithoutAddingAnything() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let row = OverlayProposal(id: UUID().uuidString, kind: .text, title: "Number", prompt: "", text: "10", startS: 0.5, endS: 1.5, xFrac: 0.2, yFrac: 0.3, scale: 0.2, reason: "Spoken number")
        let plan = OverlayPlan(documentFingerprint: try session.overlayDocumentFingerprint(), baseGeneration: session.document.revision.baseGeneration, overlays: [row], message: "")
        _ = session.addTextCard(text: "An unsaved change", bold: false)
        let changed = session.document
        do {
            try await session.applyOverlayProposal(row, assetID: nil, plan: plan)
            XCTFail("A stale plan changed the edit")
        } catch { }
        XCTAssertEqual(session.document, changed)
    }

    func testTimingRejectsInvalidAndOutOfBoundsProposals() {
        var row = OverlayProposal(id: UUID().uuidString, kind: .text, title: "Number", prompt: "", text: "10", startS: 2, endS: 4, xFrac: 0.2, yFrac: 0.3, scale: 0.2, reason: "Spoken number")
        XCTAssertTrue(row.isValid(duration: 8))
        row.startS = .nan
        XCTAssertFalse(row.isValid(duration: 8))
        row.startS = 2
        row.endS = 9
        XCTAssertFalse(row.isValid(duration: 8))
        row.endS = 2
        XCTAssertFalse(row.isValid(duration: 8))
    }

    func testFingerprintChangesForUnsavedCaptionAndTimelineEdits() throws {
        var value: [String: JSONValue] = ["timeline": .array([.object(["in_s": .number(0)])])]
        let original = try OverlayPlanFingerprint.make(value)
        XCTAssertEqual(original, try OverlayPlanFingerprint.make(value))
        value["caption"] = .string("ten")
        XCTAssertNotEqual(original, try OverlayPlanFingerprint.make(value))
        value["timeline"] = .array([.object(["in_s": .number(1)])])
        XCTAssertNotEqual(original, try OverlayPlanFingerprint.make(value))
    }

    func testPlanPersistsStableProposalIdentityAndManualReviewChanges() throws {
        let row = OverlayProposal(id: UUID().uuidString, kind: .text, title: "Number", prompt: "", text: "10", startS: 2.1, endS: 4.2, xFrac: 0.2, yFrac: 0.3, scale: 0.2, reason: "Spoken number")
        let plan = OverlayPlan(documentFingerprint: "fingerprint", baseGeneration: "base", overlays: [row], message: "")
        let restored = try JSONDecoder().decode(OverlayPlan.self, from: JSONEncoder().encode(plan))
        XCTAssertEqual(restored.overlays.first?.id, row.id)
        XCTAssertEqual(restored.overlays.first?.startS, 2.1)
        XCTAssertEqual(restored.overlays.first?.text, "10")
    }
}

final class OverlayBatchTests: XCTestCase {
    private static func row(_ kind: OverlayProposal.Kind, title: String, start: Double) -> OverlayProposal {
        OverlayProposal(id: UUID().uuidString, kind: kind, title: title, prompt: kind == .image ? "A clean icon of " + title : "",
                        text: kind == .text ? title : "", startS: start, endS: start + 0.4, xFrac: 0.3, yFrac: 0.3, scale: 0.2, reason: "Fixture")
    }

    /// A made picture as `prepareOverlayPicture` hands it over, without a server: a local PNG as its source.
    private static func picture(_ row: OverlayProposal, assetID: String) throws -> NativeEditorSession.PreparedOverlayPicture {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(assetID + ".png")
        let format = UIGraphicsImageRendererFormat()
        format.opaque = false
        let image = UIGraphicsImageRenderer(size: CGSize(width: 24, height: 24), format: format).image { _ in
            UIColor.magenta.setFill()
            UIBezierPath(ovalIn: CGRect(x: 2, y: 2, width: 20, height: 20)).fill()
        }
        try XCTUnwrap(image.pngData()).write(to: url)
        let asset = CreationVisual(id: assetID, kind: "image", status: "ready", sourceFilename: assetID + ".png", displayURL: nil, previewURL: nil,
                                   retryable: nil, gcsPath: "fixture/" + assetID + ".png", sourceURL: nil, durationS: nil, mediaStatus: nil)
        let block = try XCTUnwrap(NativeVisualAuthoring.plannedOverlay(asset: asset, proposal: row, z: 0))
        let source = ResolvedEditorSource(clipIndex: -1, mediaID: assetID,
            asset: MediaAsset(id: assetID, relativePath: url.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
                              naturalSize: MediaSize(width: 24, height: 24)), url: url)
        return .init(proposal: row, block: block, source: source)
    }

    @MainActor private static func plan(_ rows: [OverlayProposal], for session: NativeEditorSession) throws -> OverlayPlan {
        OverlayPlan(documentFingerprint: try session.overlayDocumentFingerprint(),
                    baseGeneration: session.document.revision.baseGeneration, overlays: rows, message: "")
    }

    @MainActor private static func fill(_ session: NativeEditorSession, to count: Int) throws {
        let filler = try (session.document.visualBlocks.count..<count).map { index in
            try picture(row(.image, title: "Filler \(index)", start: 0.1), assetID: "filler-\(index)").block
        }
        session.transactDocument(section: .visualBlocks) { $0.visualBlocks.append(contentsOf: filler) }
    }

    @MainActor func testMakingMakesEveryPictureAndPlacesNothing() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let ball = Self.row(.image, title: "Ball", start: 0.5)
        let trophy = Self.row(.image, title: "Trophy", start: 1.0)
        let number = Self.row(.text, title: "10", start: 1.5)
        let plan = try Self.plan([ball, trophy, number], for: session)
        XCTAssertEqual(OverlayChoices(plan: plan, session: session, made: [:]).toMake.map(\.id), [ball.id, trophy.id])

        var made: [String: String] = [:]
        let failed = try await OverlayBatch.make([ball, trophy], makeImage: { row in
            guard row.id == ball.id else { throw APIError.invalidResponse }
            return "asset-ball"
        }, onMade: { made[$0.id] = $1 })

        XCTAssertEqual(failed, 1)
        XCTAssertEqual(made, [ball.id: "asset-ball"])
        XCTAssertEqual(session.document, before, "making places nothing")
        let choices = OverlayChoices(plan: plan, session: session, made: made)
        XCTAssertEqual(choices.toMake.map(\.id), [trophy.id], "only the failed picture is tried again")
        XCTAssertEqual(choices.ready.map(\.id), [ball.id, number.id])
        XCTAssertEqual(choices.picked([]).count, 0)
    }

    @MainActor func testPlacingPlacesExactlyThePickedRowsAsOneEdit() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let ball = Self.row(.image, title: "Ball", start: 0.5)
        let trophy = Self.row(.image, title: "Trophy", start: 1.0)
        let number = Self.row(.text, title: "10", start: 1.5)
        let other = Self.row(.text, title: "11", start: 2.0)
        let plan = try Self.plan([ball, trophy, number, other], for: session)
        let made = [ball.id: "asset-ball", trophy.id: "asset-trophy"]
        let choices = OverlayChoices(plan: plan, session: session, made: made)
        var prepared: [String] = []

        try await OverlayBatch.place(choices.picked([number.id, trophy.id]), plan: plan, session: session, made: made,
                                     prepare: { row, assetID in
            prepared.append(assetID)
            return try Self.picture(row, assetID: assetID)
        })

        XCTAssertEqual(prepared, ["asset-trophy"])
        XCTAssertEqual([ball, trophy, number, other].map { session.containsOverlayProposal($0.id) }, [false, true, true, false])
        XCTAssertEqual(session.document.visualBlocks.count, before.visualBlocks.count + 1)
        XCTAssertEqual(session.document.textElements.count, before.textElements.count + 1)
        session.undo()
        XCTAssertEqual(session.document, before, "one undo takes the picked set back")
    }

    @MainActor func testAPickedPictureThatCannotBeAddedPlacesNothing() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let before = session.document
        let ball = Self.row(.image, title: "Ball", start: 0.5)
        let trophy = Self.row(.image, title: "Trophy", start: 1.0)
        let plan = try Self.plan([ball, trophy], for: session)
        do {
            try await OverlayBatch.place([ball, trophy], plan: plan, session: session,
                                         made: [ball.id: "asset-ball", trophy.id: "asset-trophy"],
                                         prepare: { row, assetID in
                guard row.id == ball.id else { throw APIError.invalidResponse }
                return try Self.picture(row, assetID: assetID)
            })
            XCTFail("Only part of the picked set was placed")
        } catch {
            XCTAssertEqual(error as? OverlayBatch.PlaceError, .notAdded(1))
        }
        XCTAssertEqual(session.document, before)
    }

    @MainActor func testPicturesAreMadeAndPickedOnlyUpToTheRoomTheEditHas() throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        try Self.fill(session, to: NativeShotVersions.mostVisuals - 1)
        let rows = [Self.row(.image, title: "First", start: 0.5), Self.row(.image, title: "Second", start: 1.0),
                    Self.row(.text, title: "10", start: 1.5)]
        let plan = try Self.plan(rows, for: session)

        let unmade = OverlayChoices(plan: plan, session: session, made: [:])
        XCTAssertEqual(unmade.toMake.map(\.id), [rows[0].id], "a picture with no room is never paid for")
        XCTAssertEqual(unmade.noRoom, 1)

        let made = OverlayChoices(plan: plan, session: session, made: [rows[0].id: "a", rows[1].id: "b"])
        XCTAssertEqual(made.allPick(), [rows[0].id, rows[2].id], "Select all stops at the room left; text takes none")
        XCTAssertTrue(made.canPick(rows[1], in: .init()))
        XCTAssertFalse(made.canPick(rows[1], in: .init(rows: [rows[0].id])))
        XCTAssertTrue(made.canPick(rows[0], in: .init(rows: [rows[0].id])), "a picked row can always be unpicked")
        XCTAssertTrue(made.canPick(rows[2], in: .init(rows: [rows[0].id])))
    }

    @MainActor func testAPlanForAnEarlierEditPlacesNothing() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let number = Self.row(.text, title: "10", start: 1.5)
        let plan = try Self.plan([number], for: session)
        _ = session.addTextCard(text: "An unsaved change", bold: false)
        let changed = session.document
        do {
            try await OverlayBatch.place([number], plan: plan, session: session, made: [:])
            XCTFail("A stale plan changed the edit")
        } catch { }
        XCTAssertEqual(session.document, changed)
    }

    /// The real request path against a counting server: each picture is asked for once, whatever happens next.
    @MainActor func testAPictureIsPaidForOnceAcrossRetryPlacingSomeAndMakingAgain() async throws {
        let session = NativeEditorSession(draft: NativeEditorUITestFixtures.captionVisuals)
        let ball = Self.row(.image, title: "Ball", start: 0.5)
        let trophy = Self.row(.image, title: "Trophy", start: 1.0)
        let flaky = Self.row(.image, title: "Flaky", start: 1.5)
        let plan = try Self.plan([ball, trophy, flaky], for: session)
        let account = UUID().uuidString, item = UUID().uuidString
        defer { OverlayBatch.forgetRequests(of: plan.overlays, itemID: item, accountID: account) }
        PictureServer.reset(refusingOnce: flaky.prompt)
        let api = PictureServer.api()
        func make() async throws -> Int {
            let made = OverlayBatch.madePictures(of: plan, itemID: item, accountID: account)
            let rows = OverlayChoices(plan: plan, session: session, made: made).toMake
            return try await OverlayBatch.make(rows, makeImage: {
                try await OverlayBatch.makeImage($0, api: api, itemID: item, accountID: account)
            }, onMade: { _, _ in })
        }

        let firstFailures = try await make()
        XCTAssertEqual(firstFailures, 1)
        XCTAssertEqual(PictureServer.asked.sorted(), [ball.prompt, flaky.prompt, trophy.prompt].sorted())
        let secondFailures = try await make()
        XCTAssertEqual(secondFailures, 0)
        XCTAssertEqual(PictureServer.asked.filter { $0 == flaky.prompt }.count, 2, "only the failed one is asked for again")
        XCTAssertEqual(PictureServer.asked.count, 4)

        // A reopened panel reads the same records and has nothing left to make.
        let made = OverlayBatch.madePictures(of: plan, itemID: item, accountID: account)
        XCTAssertEqual(Set(made.keys), [ball.id, trophy.id, flaky.id])
        try await OverlayBatch.place([ball], plan: plan, session: session, made: made,
                                     prepare: { try Self.picture($0, assetID: $1) })
        OverlayBatch.forgetRequests(of: [ball], itemID: item, accountID: account)
        let remaining = OverlayBatch.madePictures(of: plan, itemID: item, accountID: account)
        XCTAssertEqual(Set(remaining.keys), [trophy.id, flaky.id])
        XCTAssertTrue(OverlayChoices(plan: plan, session: session, made: remaining).toMake.isEmpty)
        let again = try await OverlayBatch.makeImage(trophy, api: api, itemID: item, accountID: account)
        XCTAssertEqual(again, remaining[trophy.id])
        XCTAssertEqual(PictureServer.asked.count, 4)
    }

    @MainActor func testAMadePictureRemovedFromVisualsIsForgotten() async throws {
        let ball = Self.row(.image, title: "Ball", start: 0.5)
        let plan = OverlayPlan(documentFingerprint: "fingerprint", baseGeneration: "base", overlays: [ball], message: "")
        let account = UUID().uuidString, item = UUID().uuidString
        defer { OverlayBatch.forgetRequests(of: [ball], itemID: item, accountID: account) }
        PictureServer.reset()
        _ = try await OverlayBatch.makeImage(ball, api: PictureServer.api(), itemID: item, accountID: account)
        let made = OverlayBatch.madePictures(of: plan, itemID: item, accountID: account)
        XCTAssertEqual(made.count, 1)

        OverlayBatch.forgetMissing(made, library: [], itemID: item, accountID: account)

        XCTAssertTrue(OverlayBatch.madePictures(of: plan, itemID: item, accountID: account).isEmpty)
    }
}

/// A generated-media server that records every prompt it is asked to make (each one is a paid picture).
private final class PictureServer: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var prompts: [String] = []
    nonisolated(unsafe) private static var refusal: String?
    static var asked: [String] { lock.withLock { prompts } }

    static func reset(refusingOnce prompt: String? = nil) {
        lock.withLock { prompts = []; refusal = prompt }
    }

    static func api() -> KriaAPI {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PictureServer.self]
        return KriaAPI(baseURL: URL(string: "https://picture-server.invalid")!, tokenStore: Tokens(), session: URLSession(configuration: configuration))
    }

    private struct Tokens: TokenStore {
        func read() throws -> MobileSession? { nil }
        func write(_ session: MobileSession) throws {}
        func delete() throws {}
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        var data = request.httpBody ?? Data()
        if data.isEmpty, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable { let count = stream.read(&buffer, maxLength: buffer.count); if count <= 0 { break }; data.append(buffer, count: count) }
        }
        let url = request.url!
        var identity = url.pathComponents.first { $0.hasPrefix("operation-") } ?? "operation-unknown"
        var refused = false
        if request.httpMethod == "POST", url.path.hasSuffix("/generated-media"),
           let fields = try? JSONDecoder().decode([String: JSONValue].self, from: data), let prompt = fields["prompt"]?.stringValue {
            Self.lock.withLock {
                Self.prompts.append(prompt)
                identity = "operation-\(Self.prompts.count)"
                if Self.refusal == prompt { refused = true; Self.refusal = nil }
            }
        }
        let body: [String: Any] = refused
            ? ["id": identity, "state": "failed", "capability": "image", "retryable": false]
            : ["id": identity, "state": "ready", "capability": "image", "retryable": false, "asset_id": "asset-" + identity,
               "preview_url": "https://picture-server.invalid/p.png", "source_url": "https://picture-server.invalid/p.png"]
        client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }
}
