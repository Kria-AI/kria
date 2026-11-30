import AVFoundation
import UIKit
import XCTest
import KriaMediaEngine
@testable import Kria

@MainActor final class RenderedOriginalClockTests: XCTestCase {
    func testRenderedPhotoWindowBuildsAndExportsAfterHydration() async throws {
        try await verifyWindow(video: false)
    }

    func testRenderedVideoWindowBuildsAndExportsAfterHydration() async throws {
        try await verifyWindow(video: true)
    }

    func testMixedMontagePhotoQuickCutReordersReopensAndExportsSixFrames() async throws {
        let fixture = try await makeFixture(video: true, duration: 1.9)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        fixture.session.setClipTiming(clipID: "first", durationS: 0.2)
        let opening = fixture.session.clipOrderItems.map(\.id)
        XCTAssertEqual(opening.count, 2)
        guard opening.count == 2 else { return }
        XCTAssertTrue(fixture.session.applyClipOrder(Array(opening.reversed()), opening: opening))
        let snapshot = DraftSnapshot(draftID: "quick-cut", itemID: "fixture", variantKey: "guided_story",
            draftRevision: 1, snapshotHash: "", etag: "", baseJobID: nil, baseGenerationID: nil,
            snapshot: fixture.session.document.encodeSnapshot(), canUndo: false, createdAt: .now)
        let reopened = NativeEditorSession(draft: snapshot.editorDraft(projectID: UUID()))
        let saved = Fixture(directory: fixture.directory, session: reopened, sources: fixture.sources)
        XCTAssertEqual(reopened.document.clips.map(\.id), ["second", "first"])
        XCTAssertEqual(try XCTUnwrap(reopened.document.clips[0].durationS), 1.9, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(reopened.document.clips[1].durationS), 0.2, accuracy: 1e-9)
        let program = try compile(saved)
        let cuts = try XCTUnwrap(program.recipe.tracks.first?.clips)
        XCTAssertEqual(cuts.map(\.sourceAssetID), ["source-1", "source-0"])
        XCTAssertEqual(cuts.last?.duration ?? 0, 0.2, accuracy: 1e-9)
        XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), 2.1, accuracy: 1e-9)
        let output = fixture.directory.appendingPathComponent("quick-cut.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: fixture.directory.appendingPathComponent("export-state")), branding: .none
        ).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let asset = AVURLAsset(url: output)
        let duration = try await asset.load(.duration).seconds
        XCTAssertEqual(duration, 2.1, accuracy: 1e-3)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = CGSize(width: 32, height: 32)
        for frame in 56...62 {
            let result = try await generator.image(at: CMTime(value: Int64(frame), timescale: 30))
            let color = try pixel(result.image)
            if frame == 56 { XCTAssertGreaterThan(Int(color[2]), Int(color[0]) + 100, "video immediately before photo") }
            else { XCTAssertGreaterThan(Int(color[0]), Int(color[2]) + 100, "photo frame \(frame - 56) of six") }
        }
        let preview = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
        let previewGenerator = AVAssetImageGenerator(asset: preview.preview.playerItem.asset)
        previewGenerator.videoComposition = preview.preview.playerItem.videoComposition
        previewGenerator.requestedTimeToleranceBefore = .zero
        previewGenerator.requestedTimeToleranceAfter = .zero
        let photo = try await previewGenerator.image(at: CMTime(value: 60, timescale: 30))
        let color = try pixel(photo.image)
        XCTAssertGreaterThan(Int(color[0]), Int(color[2]) + 100)
        let attachment = XCTAttachment(contentsOfFile: output)
        attachment.name = "mixed-montage-six-frame-photo.mp4"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testTitleOnlyMixedMontageReopensAndExportsTheSameFootageAudioAndLabel() async throws {
        let fixture = try await makeFixture(video: true, duration: 1.9, withAudio: true)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        let words = "A midnight plate worth crossing town for"
        let label: JSONValue = .object([
            "id": .string("clip-label-existing"), "text": .string("Existing location label"),
            "role": .string("label"), "start_s": .number(4), "end_s": .number(6),
            "font_family": .string("Inter"), "size_px": .number(48), "color": .string("#FFFFFF"),
            "effect": .string("static"), "alignment": .string("center"), "position": .string("bottom")
        ])
        let title: JSONValue = .object([
            "id": .string("kria-title"), "text": .string(words), "role": .string("title"),
            "start_s": .number(0), "end_s": .number(3), "font_family": .string("Playfair Display"),
            "size_px": .number(72), "color": .string("#FFFFFF"), "alignment": .string("center"),
            "position": .string("middle"), "effect": .string("static")
        ])
        var base = fixture.session.document.encodeSnapshot()
        var payload = try XCTUnwrap(base["editor_payload"]?.objectValue)
        var sections = try XCTUnwrap(payload["sections"]?.objectValue)
        sections["text_elements"] = .array([label])
        sections["mix"] = .object(["original_level": .number(0.5)])
        payload["sections"] = .object(sections)
        payload["base_generation"] = .string("g1")
        base["kind"] = .string("editor")
        base["editor_payload"] = .object(payload)
        let slots = try XCTUnwrap(sections["timeline_slots"])
        let variant: [String: JSONValue] = [
            "render_generation_id": .string("g1"), "text_elements": .array([label]),
            "resolved_archetype": .string("montage"), "audio_mix": .object(["original_level": .number(0.5)]),
            "user_timeline": .object(["slots": slots])
        ]
        let head = DraftSnapshot(draftID: "title-only", itemID: "fixture", variantKey: "montage",
            draftRevision: 1, snapshotHash: "h", etag: "e", baseJobID: nil, baseGenerationID: "g1",
            snapshot: ["kind": .string("editor"), "editor_payload": .object([
                "base_generation": .string("g1"), "text_elements": .array([label, title])
            ])], canUndo: true, createdAt: .now)
        let staged = try XCTUnwrap(head.stagedChatEdit(over: base, variant: variant, appliedRevision: nil))
        XCTAssertEqual(staged.sections, [.text])
        func session(_ wire: [String: JSONValue]) -> NativeEditorSession {
            NativeEditorSession(draft: DraftSnapshot(draftID: "fixture", itemID: "fixture", variantKey: "montage",
                draftRevision: 1, snapshotHash: "h", etag: "e", baseJobID: nil, baseGenerationID: "g1",
                snapshot: wire, canUndo: false, createdAt: .now).editorDraft(projectID: UUID()))
        }
        let beforeSession = session(base)
        let stagedSession = session(staged.snapshot)
        let reopened = session(stagedSession.document.encodeSnapshot())
        XCTAssertEqual(reopened.document.clips, beforeSession.document.clips)
        XCTAssertEqual(reopened.document.mix, beforeSession.document.mix)
        XCTAssertEqual(reopened.document.textElements.map(\.text), ["Existing location label", words])
        let before = try compile(Fixture(directory: fixture.directory, session: beforeSession, sources: fixture.sources))
        let after = try compile(Fixture(directory: fixture.directory, session: reopened, sources: fixture.sources))
        XCTAssertEqual(after.recipe.tracks, before.recipe.tracks)
        XCTAssertEqual(after.recipe.audio, before.recipe.audio)
        XCTAssertEqual(after.recipe.tracks.first { $0.kind == .video }?.clips.map(\.sourceAssetID), ["source-0", "source-1"])
        XCTAssertEqual(TimelineMath.totalDuration(of: after.recipe), 6.9, accuracy: 0.001)
        let renderedTitle = try XCTUnwrap(after.recipe.textLayers.first { $0.id == "kria-title" })
        XCTAssertEqual(renderedTitle.start, 0, accuracy: 0.001)
        XCTAssertEqual(renderedTitle.end, 3, accuracy: 0.001)
        XCTAssertEqual(renderedTitle.runs.map(\.text).joined(separator: " ").split(separator: " ").joined(separator: " "), words)
        XCTAssertEqual(after.recipe.textLayers.filter { $0.id == "clip-label-existing" }, before.recipe.textLayers)
        let output = fixture.directory.appendingPathComponent("title-only-mixed.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: fixture.directory.appendingPathComponent("title-export-state")), branding: .none
        ).export(recipe: after.recipe, assetURLs: after.assetURLs, outputURL: output)
        let asset = AVURLAsset(url: output)
        let exportedDuration = try await asset.load(.duration).seconds
        let exportedAudio = try await asset.loadTracks(withMediaType: .audio)
        XCTAssertEqual(exportedDuration, 6.9, accuracy: 0.04)
        XCTAssertFalse(exportedAudio.isEmpty)
        let preview = try await LivePreviewComposition(recipe: after.recipe, assetURLs: after.assetURLs)
        let generator = AVAssetImageGenerator(asset: preview.preview.playerItem.asset)
        generator.videoComposition = preview.preview.playerItem.videoComposition
        let frame = try await generator.image(at: CMTime(seconds: 1, preferredTimescale: 600)).image
        let previewAttachment = XCTAttachment(image: UIImage(cgImage: frame))
        previewAttachment.name = "title-only-native-preview"; previewAttachment.lifetime = .keepAlways; add(previewAttachment)
        let attachment = XCTAttachment(contentsOfFile: output)
        attachment.name = "title-only-mixed-montage.mp4"; attachment.lifetime = .keepAlways; add(attachment)
    }

    func testExtendedPhotoHoldReopensAndExportsEveryFrameBeforeVideo() async throws {
        let fixture = try await makeFixture(video: true, duration: 1.9)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        fixture.session.setResolvedSourcesForTesting(fixture.sources)
        fixture.session.setClipTiming(clipID: "first", durationS: 0.2)
        let photo = try XCTUnwrap(fixture.session.timelineClips.first)
        XCTAssertTrue(fixture.session.beginTrim(clipID: photo.id, edge: .trailing))
        fixture.session.updateTrim(by: 1)
        fixture.session.endTrim()
        let snapshot = DraftSnapshot(draftID: "extended-hold", itemID: "fixture", variantKey: "guided_story",
            draftRevision: 1, snapshotHash: "", etag: "", baseJobID: nil, baseGenerationID: nil,
            snapshot: fixture.session.document.encodeSnapshot(), canUndo: false, createdAt: .now)
        let reopened = NativeEditorSession(draft: snapshot.editorDraft(projectID: UUID()))
        let saved = Fixture(directory: fixture.directory, session: reopened, sources: fixture.sources)
        XCTAssertEqual(try XCTUnwrap(reopened.document.clips[0].durationS), 1.2, accuracy: 1e-9)
        XCTAssertEqual(reopened.document.clips[0].inS, 0)
        XCTAssertEqual(try XCTUnwrap(reopened.document.clips[1].durationS), 1.9, accuracy: 1e-9)
        let program = try compile(saved)
        XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), 3.1, accuracy: 1e-9)

        let output = fixture.directory.appendingPathComponent("extended-hold.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: fixture.directory.appendingPathComponent("export-state")), branding: .none
        ).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let asset = AVURLAsset(url: output)
        let duration = try await asset.load(.duration).seconds
        XCTAssertEqual(duration, 3.1, accuracy: 1e-3)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.requestedTimeToleranceBefore = .zero
        generator.requestedTimeToleranceAfter = .zero
        generator.maximumSize = CGSize(width: 32, height: 32)
        // Read each still frame, particularly those past its original six-frame hold,
        // then the first video frame. No blank or repeated boundary frame is accepted.
        for frame in 0...36 {
            let result = try await generator.image(at: CMTime(value: Int64(frame), timescale: 30))
            let color = try pixel(result.image)
            if frame == 36 { XCTAssertGreaterThan(Int(color[2]), Int(color[0]) + 100, "video starts on frame 36") }
            else { XCTAssertGreaterThan(Int(color[0]), Int(color[2]) + 100, "photo frame \(frame)") }
        }
        let preview = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
        let previewGenerator = AVAssetImageGenerator(asset: preview.preview.playerItem.asset)
        previewGenerator.videoComposition = preview.preview.playerItem.videoComposition
        previewGenerator.requestedTimeToleranceBefore = .zero
        previewGenerator.requestedTimeToleranceAfter = .zero
        let still = try await previewGenerator.image(at: CMTime(value: 35, timescale: 30))
        let color = try pixel(still.image)
        XCTAssertGreaterThan(Int(color[0]), Int(color[2]) + 100)
        let attachment = XCTAttachment(contentsOfFile: output)
        attachment.name = "mixed-montage-extended-photo-hold.mp4"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testTimedPhotoCardKeepsBaseVisibleInPreviewAndExport() async throws {
        let fixture = try await makeFixture(video: true)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        var document = fixture.session.document
        document.clips.removeAll { $0.clipIndex == 0 }
        let raw: [String: JSONValue] = [
            "id": .string("timed-photo"), "media_id": .string("photo"),
            "gcs_path": .string("synthetic/red.png"), "generation": .string("1"),
            "start_s": .number(0.3), "end_s": .number(1.2), "scale": .number(0.35),
            "x_frac": .number(0.25), "y_frac": .number(0.4), "kind": .string("image"),
        ]
        document.phoneTimedCards = [.init(id: "timed-photo", startS: 0.3, endS: 1.2, raw: raw)]
        let draft = DraftSnapshot(draftID: "timed-photo", itemID: "fixture", variantKey: "guided_story",
            draftRevision: 1, snapshotHash: "", etag: "", baseJobID: nil, baseGenerationID: nil,
            snapshot: document.encodeSnapshot(), canUndo: false, createdAt: .now)
        let reopened = NativeEditorSession(draft: draft.editorDraft(projectID: UUID()))
        XCTAssertEqual(reopened.document.clips.count, 1)
        XCTAssertEqual(reopened.document.phoneTimedCards.first?.raw["media_id"], .string("photo"))
        let photoURL = try XCTUnwrap(fixture.sources[0]?.url)
        let photo = ResolvedEditorSource(clipIndex: -1, mediaID: "photo",
            asset: MediaAsset(id: "photo", relativePath: photoURL.lastPathComponent,
                fingerprint: try SHA256Fingerprinter().fingerprint(file: photoURL),
                naturalSize: MediaSize(width: 64, height: 64)), url: photoURL)
        let songURL = fixture.directory.appendingPathComponent("tone.caf")
        let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 44100, channels: 1))
        let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 88200))
        buffer.frameLength = buffer.frameCapacity
        let samples = try XCTUnwrap(buffer.floatChannelData?[0])
        for frame in 0..<Int(buffer.frameLength) {
            samples[frame] = Float(sin(Double(frame) * 2 * .pi * 440 / 44100) * 0.2)
        }
        try AVAudioFile(forWriting: songURL, settings: format.settings).write(from: buffer)
        let song = ResolvedEditorSource(clipIndex: -1, mediaID: "song",
            asset: MediaAsset(id: "song", relativePath: songURL.lastPathComponent,
                fingerprint: try SHA256Fingerprinter().fingerprint(file: songURL), duration: 2), url: songURL)
        let compiler = try NativeEditorRenderCompiler(fontDirectory:
            XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        let program = try compiler.compile(document: reopened.document, clips: reopened.timelineClips,
            items: reopened.timelineItems, sources: fixture.sources,
            audioSources: [NativeEditorRenderCompiler.songSourceKey: song],
            mediaSources: ["overlay:timed-photo": photo],
            songBed: NativeEditorSongBed(assetID: "song", sourceDuration: 2))
        XCTAssertEqual(program.recipe.tracks.first { $0.kind == .video }?.clips.count, 1)
        XCTAssertEqual(program.recipe.tracks.first { $0.kind == .overlay }?.clips.count, 1)
        XCTAssertNotNil(program.recipe.tracks.first { $0.kind == .audio })
        let output = fixture.directory.appendingPathComponent("photo-overlay.mp4")
        _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(
            directory: fixture.directory.appendingPathComponent("export-state")), branding: .none
        ).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let exported = AVURLAsset(url: output)
        let audio = try await exported.loadTracks(withMediaType: .audio)
        XCTAssertFalse(audio.isEmpty)
        let preview = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
        let previewGenerator = AVAssetImageGenerator(asset: preview.preview.playerItem.asset)
        previewGenerator.videoComposition = preview.preview.playerItem.videoComposition
        for generator in [AVAssetImageGenerator(asset: exported), previewGenerator] {
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            let outside = try await generator.image(at: CMTime(seconds: 0.1, preferredTimescale: 30))
            let active = try await generator.image(at: CMTime(seconds: 0.7, preferredTimescale: 30))
            let base = try pixel(outside.image)
            XCTAssertGreaterThan(Int(base[2]), Int(base[0]) + 100)
            let left = try pixel(XCTUnwrap(active.image.cropping(to: CGRect(
                x: CGFloat(active.image.width) * 0.25, y: CGFloat(active.image.height) * 0.4, width: 1, height: 1))))
            let right = try pixel(XCTUnwrap(active.image.cropping(to: CGRect(
                x: CGFloat(active.image.width) * 0.75, y: CGFloat(active.image.height) * 0.4, width: 1, height: 1))))
            XCTAssertGreaterThan(Int(left[0]), Int(left[2]) + 100)
            XCTAssertGreaterThan(Int(right[2]), Int(right[0]) + 100)
        }
        let attachment = XCTAttachment(contentsOfFile: output)
        attachment.name = "timed-photo-over-base.mp4"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func pixel(_ image: CGImage) throws -> [UInt8] {
        var rgba = [UInt8](repeating: 0, count: 4)
        try rgba.withUnsafeMutableBytes { bytes in
            let context = try XCTUnwrap(CGContext(data: bytes.baseAddress, width: 1, height: 1,
                bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
            context.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        }
        return rgba
    }

    func testProxyRoundedVideoUsesOnlyBoundedFinalFrameHold() async throws {
        let duration = 1.933333
        let fixture = try await makeFixture(video: true, duration: duration)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        let before = fixture.session.document
        let program = try compile(fixture)
        let clip = try XCTUnwrap(program.recipe.tracks.first?.clips.last)
        XCTAssertEqual(clip.sourceStart, 0, accuracy: 1e-9)
        XCTAssertEqual(clip.sourceDuration, 1.92, accuracy: 1e-9)
        XCTAssertEqual(clip.rate, 1, accuracy: 1e-9)
        XCTAssertEqual(clip.duration, duration, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(clip.holdDuration), duration - 1.92, accuracy: 1e-9)
        XCTAssertLessThanOrEqual(try XCTUnwrap(clip.holdDuration), 1.0 / 60.0 + 1e-6)
        XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), 5 + duration, accuracy: 1e-9)
        XCTAssertEqual(fixture.session.document, before)
    }

    func testGenuineVideoOverrunIsStillRejected() async throws {
        let fixture = try await makeFixture(video: true, duration: 59.0 / 30.0)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        XCTAssertThrowsError(try compile(fixture)) { error in
            guard case RecipeError.invalidTimeline = error else {
                return XCTFail("Unexpected refusal: \(error)")
            }
        }
    }

    private func verifyWindow(video: Bool) async throws {
        let fixture = try await makeFixture(video: video)
        defer { try? FileManager.default.removeItem(at: fixture.directory) }
        let loadedDuration = try XCTUnwrap(fixture.session.document.clips.last?.durationS)
        XCTAssertEqual(loadedDuration, 1.92, accuracy: 1e-9)
        let program = try compile(fixture)
        let clip = try XCTUnwrap(program.recipe.tracks.first?.clips.last)
        XCTAssertEqual(clip.sourceStart, 0, accuracy: 1e-9)
        XCTAssertEqual(clip.duration, 1.92, accuracy: 1e-9)
        XCTAssertEqual(clip.rate, 1, accuracy: 1e-9)
        XCTAssertEqual(TimelineMath.totalDuration(of: program.recipe), 6.92, accuracy: 1e-9)
        let output = fixture.directory.appendingPathComponent("reopened.mp4")
        _ = try await AVFoundationLocalExporter(
            stateStore: FileExportStateStore(directory: fixture.directory.appendingPathComponent("export-state")),
            branding: .none
        ).export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
        let exportedDuration = try await AVURLAsset(url: output).load(.duration).seconds
        XCTAssertEqual(exportedDuration, 6.92, accuracy: 1.0 / 30.0)
        let preview = try await LivePreviewComposition(recipe: program.recipe, assetURLs: program.assetURLs)
        let generator = AVAssetImageGenerator(asset: preview.preview.playerItem.asset)
        generator.videoComposition = preview.preview.playerItem.videoComposition
        let frame = try await generator.image(at: CMTime(seconds: 5.6, preferredTimescale: 600))
        var pixel = [UInt8](repeating: 0, count: 4)
        try pixel.withUnsafeMutableBytes { bytes in
            let context = try XCTUnwrap(CGContext(data: bytes.baseAddress, width: 1, height: 1,
                bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
            context.draw(frame.image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        }
        XCTAssertGreaterThan(Int(pixel[2]), Int(pixel[0]) + 100)
        let image = XCTAttachment(image: UIImage(cgImage: frame.image))
        image.name = video ? "saved-video-preview" : "saved-photo-preview"
        image.lifetime = .keepAlways; add(image)
    }

    private struct Fixture {
        let directory: URL
        let session: NativeEditorSession
        let sources: [Int: ResolvedEditorSource]
    }

    private func compile(_ fixture: Fixture) throws -> NativeEditorRenderProgram {
        let compiler = try NativeEditorRenderCompiler(fontDirectory:
            XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        return try compiler.compile(document: fixture.session.document,
            clips: fixture.session.timelineClips, items: fixture.session.timelineItems,
            sources: fixture.sources)
    }

    private func makeFixture(video: Bool, duration: Double = 1.92, withAudio: Bool = false) async throws -> Fixture {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let first = directory.appendingPathComponent("red.png")
        try image(.red).write(to: first)
        let second = directory.appendingPathComponent(video ? "blue.mp4" : "blue.png")
        if video && withAudio {
            let silent = directory.appendingPathComponent("blue-silent.mp4")
            try await writeVideo(silent)
            try await muxTone(video: silent, output: second)
        } else if video { try await writeVideo(second) } else { try image(.blue).write(to: second) }
        let assetDuration = video ? try await AVURLAsset(url: second).load(.duration).seconds : nil
        if let assetDuration { XCTAssertEqual(assetDuration, 1.92, accuracy: withAudio ? 0.04 : 1e-9) }
        let slots: [JSONValue] = [
            .object(["slot_id": .string("first"), "clip_index": .number(0), "in_s": .number(0), "duration_s": .number(5)]),
            .object(["slot_id": .string("second"), "clip_index": .number(1), "in_s": .number(0),
                "duration_s": .number(duration), "timing_mode": .string("rendered"), "source_duration_s": assetDuration.map(JSONValue.number) ?? .null])
        ]
        let saved = DraftSnapshot(draftID: "fixture", itemID: "fixture", variantKey: "guided_story",
            draftRevision: 0, snapshotHash: "", etag: "", baseJobID: nil, baseGenerationID: nil,
            snapshot: ["editor_payload": .object(["sections": .object(["timeline_slots": .array(slots)])])],
            canUndo: false, createdAt: .now)
        let session = NativeEditorSession(draft: saved.editorDraft(projectID: UUID()))
        var sources: [Int: ResolvedEditorSource] = [:]
        for (index, url) in [first, second].enumerated() {
            sources[index] = ResolvedEditorSource(clipIndex: index, mediaID: "source-\(index)",
                asset: MediaAsset(id: "source-\(index)", relativePath: url.lastPathComponent,
                    fingerprint: try SHA256Fingerprinter().fingerprint(file: url),
                    duration: index == 1 ? assetDuration : nil), url: url)
        }
        return Fixture(directory: directory, session: session, sources: sources)
    }

    private func image(_ color: UIColor) throws -> Data {
        try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 64, height: 64)).image { context in
            color.setFill(); context.fill(CGRect(x: 0, y: 0, width: 64, height: 64))
        }.pngData())
    }

    private func muxTone(video: URL, output: URL) async throws {
        let source = AVURLAsset(url: video)
        let duration = try await source.load(.duration)
        let toneURL = output.deletingLastPathComponent().appendingPathComponent("tone.caf")
        let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 1))
        let frames = AVAudioFrameCount((duration.seconds * 44_100).rounded(.up))
        let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames))
        buffer.frameLength = frames
        let samples = try XCTUnwrap(buffer.floatChannelData?[0])
        for i in 0..<Int(frames) { samples[i] = 0.25 * Float(sin(2 * Double.pi * 440 * Double(i) / 44_100)) }
        do {
            let file = try AVAudioFile(forWriting: toneURL, settings: format.settings)
            try file.write(from: buffer)
        }
        let tone = AVURLAsset(url: toneURL)
        let composition = AVMutableComposition()
        let videoTrack = try XCTUnwrap(composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid))
        let audioTrack = try XCTUnwrap(composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid))
        let sourceVideoTracks = try await source.loadTracks(withMediaType: .video)
        let sourceAudioTracks = try await tone.loadTracks(withMediaType: .audio)
        let sourceVideo = try XCTUnwrap(sourceVideoTracks.first)
        let sourceAudio = try XCTUnwrap(sourceAudioTracks.first)
        try videoTrack.insertTimeRange(CMTimeRange(start: .zero, duration: duration), of: sourceVideo, at: .zero)
        try audioTrack.insertTimeRange(CMTimeRange(start: .zero, duration: duration), of: sourceAudio, at: .zero)
        let exporter = try XCTUnwrap(AVAssetExportSession(asset: composition, presetName: AVAssetExportPresetHighestQuality))
        try await exporter.export(to: output, as: .mp4)
    }

    private func writeVideo(_ url: URL) async throws {
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 64, AVVideoHeightKey: 64])
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input,
            sourcePixelBufferAttributes: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB,
                kCVPixelBufferWidthKey as String: 64, kCVPixelBufferHeightKey as String: 64])
        writer.add(input); XCTAssertTrue(writer.startWriting()); writer.startSession(atSourceTime: .zero)
        for index in 0..<48 {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(2)) }
            var buffer: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
            let pixel = try XCTUnwrap(buffer); CVPixelBufferLockBaseAddress(pixel, [])
            let context = try XCTUnwrap(CGContext(data: CVPixelBufferGetBaseAddress(pixel), width: 64,
                height: 64, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pixel),
                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue))
            context.setFillColor(UIColor.blue.cgColor); context.fill(CGRect(x: 0, y: 0, width: 64, height: 64))
            CVPixelBufferUnlockBaseAddress(pixel, [])
            XCTAssertTrue(adaptor.append(pixel, withPresentationTime: CMTime(value: Int64(index), timescale: 25)))
        }
        writer.endSession(atSourceTime: CMTime(value: 48, timescale: 25))
        input.markAsFinished(); await writer.finishWriting(); XCTAssertEqual(writer.status, .completed)
    }
}
