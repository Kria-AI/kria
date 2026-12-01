import AVFoundation
import KriaMediaEngine
import UIKit
import XCTest
@testable import Kria

@MainActor
final class SavedIntroPreviewTests: XCTestCase {
    private struct WireFixture: Decodable {
        let variant: [String: JSONValue]
        let drafts: [Draft]
        struct Draft: Decodable {
            let snapshot: [String: JSONValue]
            let style: String
        }
    }

    // Real persisted snapshots from the synthetic API replay
    // test_existing_portrait_talking_chat_picks_stage_exact_preview_rows_twice[new-title].
    func testSavedChatIntroDraftChangesTheActualPausedAndPlayingPreview() async throws {
        let fixtureURL = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "KRI1660SavedIntroEditor", withExtension: "json"))
        let fixture = try JSONDecoder().decode(WireFixture.self, from: Data(contentsOf: fixtureURL))
        let threadID = UUID(), jobID = UUID()
        let directory = BackgroundUploadCoordinator.projectDirectory(threadID)
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).mp4")
        defer { try? FileManager.default.removeItem(at: file) }
        try await makeVideo(file)
        let original = try await AssetImportCoordinator(project: directory).importAsset(from: file)
        try SourceAssetStore(project: directory).bind(mediaID: "source", original: original)
        let fingerprint = try XCTUnwrap(original.fingerprint)
        let source = NativeEditorSourcePool.Clip(clipIndex: 0, nativeSource: .init(mediaID: "source", sourceURL: nil,
            original: OriginalMediaDescriptor(sha256: fingerprint.hex, byteCount: fingerprint.byteCount,
                durationS: 10, width: 360, height: 640, orientationDegrees: 0, hasAudio: false), localRequired: true))
        var variant = fixture.variant
        variant["output_url"] = .string(file.absoluteString)
        variant["editor_capabilities"] = .object(["timeline": .bool(false), "text_elements": .bool(true), "overlays": .bool(true), "sfx": .bool(true)])
        let generation = try XCTUnwrap(variant["render_generation_id"]?.stringValue)
        let variantID = try XCTUnwrap(variant["variant_id"]?.stringValue)
        func head(_ revision: Int, _ snapshot: [String: JSONValue]) -> DraftSnapshot {
            DraftSnapshot(draftID: "draft-\(revision)", itemID: "item", variantKey: variantID,
                draftRevision: revision, snapshotHash: "hash-\(revision)", etag: "etag-\(revision)",
                baseJobID: jobID.uuidString, baseGenerationID: generation, snapshot: snapshot,
                canUndo: revision > 0, createdAt: .now)
        }
        let fake = EditorCommitSpy(draftSnapshot: head(0, [:]), authoritativeVariant: variant)
        fake.sourcePoolResult = NativeEditorSourcePool(clips: [source], baseGeneration: generation)
        fake.deviceRenderResponse = DeviceRenderStatusResponse(phase: "published",
            request: DeviceRenderRequest(identity: DeviceRenderIdentity(jobID: jobID, variantID: variantID,
                recipeRevision: 1, recipeDigest: String(repeating: "a", count: 64)),
                recipe: KriaMediaEngine.EditRecipe(assets: [MediaAsset(id: "source", relativePath: "source")],
                    tracks: [TimelineTrack(id: "video", kind: .video,
                        clips: [TimelineClip(id: "clip", sourceAssetID: "source", sourceDuration: 10)])])),
            publishedGeneration: generation)
        let session = NativeEditorSession()
        await session.load(api: fake, threadID: threadID)
        session.beginPreviewPresentation()
        defer { session.endPreviewPresentation(); session.setObserversVisible(false) }
        XCTAssertEqual(session.sourcePreviewState, .ready)
        XCTAssertTrue(session.document.textElements.isEmpty)
        let baselineClips = session.document.clips
        let baselineCaptions = session.document.captionCues
        let baselineMix = session.document.mix
        let sampleTime = 1.5
        session.seek(to: sampleTime)
        await session.finishScrubFramesForTesting()
        var previous = try await frame(session, at: sampleTime)
        var styleFrames: [String: CGImage] = [:]
        let baseline = previous
        attach(baseline, name: "Before the title")
        try await admitCurrent(session)

        for (index, change) in fixture.drafts.enumerated() {
            if index == 2 {
                session.togglePlayback()
                XCTAssertTrue(session.isPlaying)
            }
            let previousTicket = session.admissiblePreviewDisplayTicket
            fake.draftSnapshot = head(index + 1, change.snapshot)
            let expectedIDs = try titleIDs(change)
            await session.synchronizePromptRevision()
            XCTAssertEqual(session.document.textElements.map(\.id), expectedIDs, change.style)
            XCTAssertEqual(session.document.textElements.map(\.text).joined(separator: " "), "the biggest design trend right now")
            XCTAssertTrue(session.canEditText)
            XCTAssertTrue(session.document.textElements.allSatisfy { !$0.isReadOnly })
            XCTAssertEqual(session.document.clips, baselineClips)
            XCTAssertEqual(session.document.captionCues, baselineCaptions)
            XCTAssertEqual(session.document.mix, baselineMix)
            let settled = await until {
                session.admissiblePreviewDisplayTicket != nil && session.admissiblePreviewDisplayTicket != previousTicket
                    && session.displayedSourcePreviewRecipe?.textLayers.filter { $0.id.hasPrefix("opening-title") }.map(\.id) == expectedIDs
            }
            XCTAssertTrue(settled, "The timeline shows \(change.style), but the playing composition is \(session.sourcePreviewState)")
            guard settled else { return }
            try await admitCurrent(session)
            let composed = try await frame(session, at: sampleTime)
            attach(composed, name: "Player composition: \(change.style)")
            XCTAssertGreaterThan(difference(previous, composed), 0.003, "The selected style must change the visible opening pixels")
            XCTAssertGreaterThan(difference(baseline, composed), 0.003, "The opening title must actually be visible")
            if index < 2 {
                await session.finishScrubFramesForTesting()
                let paused = try XCTUnwrap(session.scrubPreviewFrame?.cgImage, "Paused preview should show the new composition")
                attach(paused, name: "Paused preview: \(change.style)")
                XCTAssertGreaterThan(difference(baseline, paused), 0.003)
                XCTAssertLessThan(difference(composed, paused), difference(previous, paused),
                    "The paused still must match the new composition, not the preceding title")
            }
            if index == 2 { XCTAssertTrue(session.isPlaying, "The update keeps playback running") }
            styleFrames[change.style] = composed
            previous = composed
        }

        // The creator is back in chat when a different look lands. Opening the
        // already-loaded editor must show the latest draft, not its last frame.
        session.pausePlayback()
        session.endPreviewPresentation()
        let reselected = fixture.drafts[1]
        let expected = try XCTUnwrap(styleFrames[reselected.style])
        fake.draftSnapshot = head(4, reselected.snapshot)
        let project = ProjectSummary(id: threadID, title: "Synthetic title", status: .ready,
            updatedAt: .now, posterURL: nil, outputVariantID: variantID, runtimeVersion: 2,
            serverRevision: 7, activeJobID: jobID, activePlanItemID: "item")
        let handled = await session.reconcileOnOpen(project: project, api: fake)
        XCTAssertTrue(handled, "Reopening the same video uses the staged draft path")
        session.beginPreviewPresentation()
        let reselectedIDs = try titleIDs(reselected)
        let ready = await until {
            session.displayedSourcePreviewRecipe?.textLayers.filter { $0.id.hasPrefix("opening-title") }.map(\.id) == reselectedIDs
        }
        XCTAssertTrue(ready)
        try await admitCurrent(session)
        session.seek(to: sampleTime)
        await session.finishScrubFramesForTesting()
        let reopened = try XCTUnwrap(session.scrubPreviewFrame?.cgImage)
        attach(reopened, name: "Reopened editor: \(reselected.style)")
        XCTAssertLessThan(difference(expected, reopened), difference(previous, reopened))

        // A cold open also reads the same persisted draft before painting.
        let cold = NativeEditorSession()
        await cold.load(api: fake, threadID: threadID)
        defer { cold.setObserversVisible(false) }
        cold.beginPreviewPresentation()
        defer { cold.endPreviewPresentation() }
        XCTAssertEqual(cold.sourcePreviewState, .ready)
        let coldFrame = try await frame(cold, at: sampleTime)
        attach(coldFrame, name: "Cold editor: \(reselected.style)")
        XCTAssertLessThan(difference(expected, coldFrame), 0.003)

        // A finished video is still watchable when its original source read
        // failed earlier. A fresh chat draft must retry the now-available
        // sources rather than permanently showing the finished video.
        fake.draftSnapshot = head(0, [:])
        fake.sourcePoolError = .offline
        let recovering = NativeEditorSession()
        await recovering.load(api: fake, threadID: threadID)
        defer { recovering.setObserversVisible(false) }
        recovering.beginPreviewPresentation()
        defer { recovering.endPreviewPresentation() }
        XCTAssertTrue(recovering.sourcePreviewState.isFailure)
        XCTAssertTrue(recovering.isShowingRenderedFallback)
        let readsBefore = fake.sourcePoolCallCount
        fake.draftSnapshot = head(5, reselected.snapshot)
        await recovering.synchronizePromptRevision()
        XCTAssertEqual(recovering.document.textElements.map(\.id), reselectedIDs, "The latest chat draft applied")
        let retriedButOffline = await until { fake.sourcePoolCallCount > readsBefore && recovering.sourcePreviewState.isFailure }
        XCTAssertTrue(retriedButOffline)
        XCTAssertTrue(recovering.isShowingVersionBeforeStagedEdit, "An old frame must never be represented as the selected style")
        XCTAssertFalse(recovering.canDownloadCurrentVideo)
        let readsAfter = fake.sourcePoolCallCount
        await recovering.synchronizePromptRevision()
        XCTAssertEqual(fake.sourcePoolCallCount, readsAfter, "A duplicate head does not retry again")

        fake.sourcePoolError = nil
        let final = try XCTUnwrap(fixture.drafts.last)
        fake.draftSnapshot = head(6, final.snapshot)
        let finalIDs = try titleIDs(final)
        await recovering.synchronizePromptRevision()
        XCTAssertEqual(recovering.document.textElements.map(\.id), finalIDs)
        let recovered = await until {
            recovering.displayedSourcePreviewRecipe?.textLayers.filter { $0.id.hasPrefix("opening-title") }.map(\.id) == finalIDs
        }
        XCTAssertTrue(recovered,
            "A successful chat edit after a failed source read must paint its title, not keep the old video: \(recovering.sourcePreviewState)")
        guard recovered else { return }
        try await admitCurrent(recovering)
        let recoveredFrame = try await frame(recovering, at: sampleTime)
        attach(recoveredFrame, name: "Recovered editor: \(final.style)")
        XCTAssertLessThan(difference(previous, recoveredFrame), 0.003)
        XCTAssertEqual(fake.commitCount, 0, "Staging chat edits does not save or queue a render")
    }

    private func titleIDs(_ change: WireFixture.Draft) throws -> [String] {
        let rows = try XCTUnwrap(change.snapshot["editor_payload"]?.objectValue?["text_elements"]?.arrayValue)
        return rows.compactMap { $0.objectValue?["id"]?.stringValue }
    }

    private func until(_ condition: @escaping @MainActor () -> Bool) async -> Bool {
        for _ in 0..<250 {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return condition()
    }

    private func admitCurrent(_ session: NativeEditorSession) async throws {
        let ready = await until { session.player?.currentItem?.status == .readyToPlay && session.admissiblePreviewDisplayTicket != nil }
        XCTAssertTrue(ready)
        let ticket = try XCTUnwrap(session.admissiblePreviewDisplayTicket)
        let player = try XCTUnwrap(session.player)
        _ = session.previewFrameWasShown(player: player, ticket: ticket)
        let retired = await until { !session.isShowingPreviousPreview }
        XCTAssertTrue(retired, "A ready new frame must retire the previous preview")
    }

    private func frame(_ session: NativeEditorSession, at time: Double) async throws -> CGImage {
        let item = try XCTUnwrap(session.player?.currentItem)
        let generator = AVAssetImageGenerator(asset: item.asset)
        generator.videoComposition = try XCTUnwrap(item.videoComposition)
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = CGSize(width: 360, height: 640)
        return try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
    }

    private func attach(_ image: CGImage, name: String) {
        let evidence = XCTAttachment(image: UIImage(cgImage: image))
        evidence.name = name
        evidence.lifetime = .keepAlways
        add(evidence)
    }

    private func difference(_ a: CGImage, _ b: CGImage) -> Double {
        func sample(_ image: CGImage) -> [UInt8] {
            var data = [UInt8](repeating: 0, count: 180 * 320 * 4)
            data.withUnsafeMutableBytes { bytes in
                let context = CGContext(data: bytes.baseAddress, width: 180, height: 320, bitsPerComponent: 8,
                    bytesPerRow: 180 * 4, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
                context.draw(image, in: CGRect(x: 0, y: 0, width: 180, height: 320))
            }
            return data
        }
        let x = sample(a), y = sample(b)
        var changed = 0
        for i in stride(from: 0, to: x.count, by: 4) {
            if (0..<3).contains(where: { abs(Int(x[i + $0]) - Int(y[i + $0])) > 25 }) { changed += 1 }
        }
        return Double(changed) / (180 * 320)
    }

    private func makeVideo(_ url: URL) async throws {
        let width = 360, height = 640, fps: Int32 = 30
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input,
            sourcePixelBufferAttributes: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
                kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height])
        writer.add(input)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: .zero)
        for index in 0..<300 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixel = try XCTUnwrap(buffer)
            CVPixelBufferLockBaseAddress(pixel, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixel), width: width,
                height: height, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pixel),
                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor(UIColor(red: 0.20, green: 0.33, blue: 0.55, alpha: 1).cgColor)
            context.fill(CGRect(x: 0, y: 0, width: width, height: height))
            CVPixelBufferUnlockBaseAddress(pixel, [])
            XCTAssertTrue(adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(index), timescale: fps)))
        }
        writer.endSession(atSourceTime: CMTime(value: 300, timescale: fps))
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed)
    }
}
