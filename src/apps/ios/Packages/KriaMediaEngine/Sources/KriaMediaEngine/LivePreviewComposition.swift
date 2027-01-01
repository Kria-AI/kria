#if canImport(AVFoundation)
import AVFoundation
import CoreImage

public struct LivePreviewExportSnapshot: Sendable {
    public let recipe: EditRecipe
    public let assetURLs: [String: URL]

    public init(recipe: EditRecipe, assetURLs: [String: URL]) {
        self.recipe = recipe
        self.assetURLs = assetURLs
    }
}

/// Owns a source composition across editor changes. Text-only updates replace
/// immutable compositor instructions without reloading or seeking source tracks.
@MainActor public final class LivePreviewComposition {
    private let textStoreOwner = UUID()

    public private(set) var recipe: EditRecipe
    public let preview: PreviewComposition
    private let branding: KriaBranding.Options
    private var assetURLs: [String: URL]
    private var playbackRevision: UUID?

    public init(recipe: EditRecipe, assetURLs: [String: URL], branding: KriaBranding.Options = .none) async throws {
        self.branding = branding
        self.recipe = recipe
        self.assetURLs = assetURLs
        self.preview = try await AVPlayerPreviewComposer(branding: branding).makePreview(recipe: recipe, assetURLs: assetURLs)
    }

    /// How this composition draws its Talk-to-camera background (nil without one). The matte is kept across
    /// in-place updates, so the trace covers the whole life of the composition.
    public var speakerTrace: SpeakerBackgroundTrace? { preview.speakerTrace }

    /// The trace, but only for a failure of this composition's own player item: a failure of any other item (or of
    /// a build that never produced a composition) has nothing to say about how this one drew its background.
    public func speakerTrace(forFailedItem item: AVPlayerItem?) -> SpeakerBackgroundTrace? {
        guard let item, item === preview.playerItem else { return nil }
        return preview.speakerTrace
    }

    /// Freeze the inputs that own the visible composition before an async export.
    /// Later editor mutations update this object but cannot change the snapshot.
    public func exportSnapshot() -> LivePreviewExportSnapshot {
        LivePreviewExportSnapshot(recipe: recipe, assetURLs: assetURLs)
    }

    public func mediaSelectionBounds(id: String, time: Double) -> TextSelectionBounds? {
        guard let instructions = preview.playerItem.videoComposition?.instructions as? [RecipeVideoInstruction],
              let instruction = instructions.first(where: { CMTimeRangeContainsTime($0.timeRange, time: CMTime(seconds: time, preferredTimescale: 60_000)) }),
              let layer = instruction.layers.first(where: { $0.clipID == id }), let naturalSize = layer.naturalSize else { return nil }
        var unrotated = layer
        let rotation = (layer.visualPlacement?.editorStyle?.rotationDegrees ?? 0) + layer.placementTilt
        unrotated.visualPlacement?.editorStyle?.rotationDegrees = 0
        unrotated.placementTilt = 0
        // Use the same source crop and cover fit as the compositor so selection
        // handles stay on the visible pixels after asymmetric source crops.
        var rectangle = RecipeVideoCompositor.positionedSource(
            CIImage(color: .white).cropped(to: CGRect(origin: .zero, size: naturalSize)),
            layer: unrotated, canvas: layer.panelViewport.map { CGRect(origin: .zero, size: $0.size) } ?? instruction.canvas, time: time).extent
        if let viewport = layer.panelViewport {
            rectangle = rectangle.intersection(CGRect(origin: .zero, size: viewport.size))
                .offsetBy(dx: viewport.minX, dy: viewport.minY)
        }
        if layer.visualPlacement != nil { rectangle = rectangle.intersection(instruction.canvas) }
        if layer.overlayPopIn {
            let scale = 0.82 + 0.18 * min(1, max(0, (time - layer.start) / 0.18))
            rectangle = CGRect(x: layer.overlayCenter.x + (rectangle.minX - layer.overlayCenter.x) * scale,
                y: layer.overlayCenter.y + (rectangle.minY - layer.overlayCenter.y) * scale,
                width: rectangle.width * scale, height: rectangle.height * scale)
        }
        return TextSelectionBounds(centerX: rectangle.midX / instruction.canvas.width,
            centerY: 1 - rectangle.midY / instruction.canvas.height,
            width: rectangle.width / instruction.canvas.width, height: rectangle.height / instruction.canvas.height, rotationDegrees: rotation)
    }

    /// The instruction drawing `time` when it shows a framed Talk-to-camera speaker (SF2), with that frame.
    private func framedSpeakerInstruction(at time: Double, clipID: String? = nil, timescale: Int32 = 60_000) -> (composition: AVVideoComposition, instructions: [RecipeVideoInstruction], instruction: RecipeVideoInstruction, frame: SpeakerFrame)? {
        guard let composition = preview.playerItem.videoComposition,
              let instructions = composition.instructions as? [RecipeVideoInstruction],
              let instruction = instructions.first(where: { CMTimeRangeContainsTime($0.timeRange, time: CMTime(seconds: time, preferredTimescale: timescale)) }),
              instruction.showsFramedSpeaker(at: time),
              let layer = instruction.layers.first(where: { $0.speakerRole == .speaker && $0.start <= time && time < $0.end
                  && (clipID == nil || $0.clipID == clipID) && $0.effectiveSpeakerFrame(instruction.speakerFrame(at: time)) != nil }),
              let frame = layer.effectiveSpeakerFrame(instruction.speakerFrame(at: time)) else { return nil }
        return (composition, instructions, instruction, frame)
    }

    /// Where the framed speaker is on screen at `time`, clipped to the canvas so its handles stay reachable (SF10).
    /// Nil without a frame, or where no speaker clip is drawn (the ending clip; SF2). The box is the whole scaled
    /// speaker picture, the same box `RecipeVideoCompositor.framed` draws into.
    public func activeSpeakerClipIDs(time: Double) -> [String] {
        guard let found = framedSpeakerInstruction(at: time) else { return [] }
        return found.instruction.layers.filter { $0.speakerRole == .speaker && $0.start <= time && time < $0.end && $0.effectiveSpeakerFrame(found.instruction.speakerFrame(at: time)) != nil }.compactMap(\.clipID)
    }

    public func speakerViewport(time: Double, clipID: String? = nil) -> CGRect? {
        guard let found = framedSpeakerInstruction(at: time, clipID: clipID),
              let layer = found.instruction.layers.first(where: {
                  $0.speakerRole == .speaker && $0.start <= time && time < $0.end && (clipID == nil || $0.clipID == clipID)
                      && $0.effectiveSpeakerFrame(found.instruction.speakerFrame(at: time)) != nil
              }) else { return nil }
        guard let viewport = layer.panelViewport else { return CGRect(x: 0, y: 0, width: 1, height: 1) }
        let canvas = found.instruction.canvas
        return CGRect(x: viewport.minX / canvas.width, y: 1 - viewport.maxY / canvas.height,
            width: viewport.width / canvas.width, height: viewport.height / canvas.height)
    }

    public func speakerSelectionBounds(time: Double, clipID: String? = nil) -> TextSelectionBounds? {
        guard let found = framedSpeakerInstruction(at: time, clipID: clipID), let viewport = speakerViewport(time: time, clipID: clipID) else { return nil }
        let local = found.frame.canvasRect.intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
        let rect = CGRect(x: viewport.minX + local.minX * viewport.width, y: viewport.minY + local.minY * viewport.height,
            width: local.width * viewport.width, height: local.height * viewport.height)
        guard !rect.isNull, rect.width > 0, rect.height > 0 else { return nil }
        return TextSelectionBounds(centerX: rect.midX, centerY: rect.midY, width: rect.width, height: rect.height, rotationDegrees: 0)
    }

    /// Splits the scene around the framed speaker at `time` (SF4): everything under the speaker (opaque), the framed
    /// cut-out alone and everything above it (both on a clear canvas), each a slice of the instruction that draws
    /// `time`, so the three stills composited back are the frame the player shows. `rect` is the whole scaled speaker
    /// picture in canvas fractions (top-left origin), NOT clipped: the editor scales the speaker still about its centre.
    public func speakerInteractionLayers(time: Double, clipID: String? = nil) throws -> (below: AVVideoComposition, above: AVVideoComposition, speaker: AVVideoComposition, rect: CGRect) {
        guard let found = framedSpeakerInstruction(at: time, clipID: clipID, timescale: 600), let viewport = speakerViewport(time: time, clipID: clipID) else { throw MediaEngineError.exportFailed }
        let selectedID = clipID ?? activeSpeakerClipIDs(time: time).first
        if let selected = found.instruction.layers.first(where: { $0.clipID == selectedID }),
           clipID != nil || found.instruction.layers.contains(where: { $0.speakerFrameOverride != nil && $0.speakerFrameOverride?.mode != .inherit }) {
            let overlapping = found.instruction.layers.filter {
                $0.speakerRole == .speaker && $0.start <= time && time < $0.end && $0.panelViewport == selected.panelViewport
            }
            // A gesture's single cutout cannot retain both sides of a same-panel
            // transition. Keep the live composition instead of reordering its subjects.
            guard overlapping.count <= 1 else { throw NativePreviewFeatureError("speaker-interaction-overlap") }
        }
        func slice(_ part: SpeakerSlice) -> AVVideoComposition {
            let copy = found.composition.mutableCopy() as! AVMutableVideoComposition
            copy.instructions = found.instructions.map { original in
                original.timeRange == found.instruction.timeRange ? original.slicedAroundSpeaker(part, clipID: selectedID) : original
            }
            return copy
        }
        let local = found.frame.canvasRect
        let rect = CGRect(x: viewport.minX + local.minX * viewport.width, y: viewport.minY + local.minY * viewport.height,
            width: local.width * viewport.width, height: local.height * viewport.height)
        return (slice(.belowSpeaker), slice(.aboveSpeaker), slice(.speakerOnly), rect)
    }

    public func textSelectionBounds(id: String, time: Double) -> TextSelectionBounds? {
        guard let instructions = preview.playerItem.videoComposition?.instructions as? [RecipeVideoInstruction],
              let instruction = instructions.first(where: { CMTimeRangeContainsTime($0.timeRange, time: CMTime(seconds: time, preferredTimescale: 60_000)) }) else { return nil }
        return instruction.textStore?.selectionBounds(id: id, at: time)
    }

    /// Freeze the surrounding scene once; the editor transforms the selected
    /// text image without decoding video or reshaping fonts on finger samples.
    public func textInteractionLayers(id: String, time: Double) throws -> (below: AVVideoComposition, above: AVVideoComposition, text: CGImage, rect: CGRect) {
        guard let composition = preview.playerItem.videoComposition,
              let instruction = (composition.instructions as? [RecipeVideoInstruction])?.first(where: {
                  CMTimeRangeContainsTime($0.timeRange, time: CMTime(seconds: time, preferredTimescale: 600))
              }) else { throw MediaEngineError.exportFailed }
        let active = try instruction.activeText(at: time)
        guard let index = active.firstIndex(where: { $0.portable?.id == id }) else { throw MediaEngineError.exportFailed }
        var selected = active[index]
        if let layer = selected.portable, !layer.runs.isEmpty,
           selected.giantTitle == nil, selected.discreteReveal == nil, selected.handwriting == nil,
           selected.smoothReveal == nil, selected.staggered == nil, selected.karaoke == nil,
           layer.effect == .none || layer.effect == .static {
            // Keep offscreen glyphs: shrinking must reveal the original text,
            // rather than enlarge the crop of what happened to be visible.
            let painter = try PortableTextVectorPainter(layer: layer, assetURLs: assetURLs,
                canvas: composition.renderSize, preserveOffscreenInk: true)
            selected = RecipeTextLayer(image: try painter.image(maxBitmapBytes: 64 * 1024 * 1024),
                frame: painter.bounds, start: layer.start, end: layer.end, animation: .none,
                selectionBounds: painter.selectionBounds, portable: layer, portableAnchor: painter.anchor)
        }
        let image = try RecipeVideoCompositor.paintText([selected], over: CIImage.empty(), canvas: instruction.canvas, time: time)
        let extent = image.extent.integral
        guard !extent.isEmpty, !extent.isInfinite, extent.width * extent.height <= 16_777_216,
              let cg = CIContext(options: [.cacheIntermediates: false]).createCGImage(image, from: extent) else {
            throw MediaEngineError.exportFailed
        }
        func slice(above: Bool) -> AVVideoComposition {
            let copy = composition.mutableCopy() as! AVMutableVideoComposition
            copy.instructions = (composition.instructions as! [RecipeVideoInstruction]).map { original in
                RecipeVideoInstruction(timeRange: original.timeRange,
                    layers: original.layers.filter { $0.overlayAboveText == above },
                    text: above ? Array(active.suffix(from: index + 1)) : Array(active.prefix(index)),
                    canvas: composition.renderSize, cameraPulses: original.cameraPulses,
                    motionScenes: above ? nil : original.motionScenes,
                    drawings: above ? original.drawings : nil, transparentBackground: above,
                    // The dragged text itself paints plain while the finger is down (F8); the scene below keeps its occlusion.
                    subjectMatte: above ? nil : original.subjectMatte, speakerMatte: above ? nil : original.speakerMatte,
                    speakerFrame: above ? nil : original.speakerFrame,
                    fullScreenWindows: above ? [] : original.fullScreenWindows,
                    layoutWindows: above ? [] : original.layoutWindows,
                    colorMoments: above ? nil : original.colorMoments)
            }
            return copy
        }
        let canvas = instruction.canvas
        return (slice(above: false), slice(above: true), cg,
            CGRect(x: extent.minX / canvas.width, y: 1 - extent.maxY / canvas.height,
                   width: extent.width / canvas.width, height: extent.height / canvas.height))
    }

    /// Splits an interactive media layer from the composed scene. The selected
    /// pixels, its background, and its foreground are each rendered once so a
    /// direct manipulation can move the real compositor output on every touch
    /// sample without rebuilding the AV composition.
    public func mediaInteractionLayers(id: String, time: Double) throws -> (below: AVVideoComposition, above: AVVideoComposition, media: AVVideoComposition, rect: CGRect) {
        guard let composition = preview.playerItem.videoComposition,
              let instruction = (composition.instructions as? [RecipeVideoInstruction])?.first(where: {
                  CMTimeRangeContainsTime($0.timeRange, time: CMTime(seconds: time, preferredTimescale: 600))
              }),
              let index = instruction.layers.firstIndex(where: { $0.clipID == id }),
              let bounds = mediaSelectionBounds(id: id, time: time) else { throw MediaEngineError.exportFailed }
        let selected = instruction.layers[index]
        let textBelowSelected = selected.overlayAboveText == true
        let activeText = try instruction.activeText(at: time)
        func slice(layers: [RecipeVideoLayer], text: [RecipeTextLayer], transparent: Bool, drawings paintsDrawings: Bool = false) -> AVVideoComposition {
            let copy = composition.mutableCopy() as! AVMutableVideoComposition
            copy.instructions = (composition.instructions as! [RecipeVideoInstruction]).map { original in
                guard original.timeRange == instruction.timeRange else { return original }
                return RecipeVideoInstruction(timeRange: original.timeRange, layers: layers, text: text,
                    canvas: composition.renderSize, cameraPulses: original.cameraPulses,
                    motionScenes: transparent ? nil : original.motionScenes,
                    drawings: paintsDrawings ? original.drawings : nil, transparentBackground: transparent,
                    subjectMatte: transparent ? nil : original.subjectMatte, speakerMatte: transparent ? nil : original.speakerMatte,
                    speakerFrame: transparent ? nil : original.speakerFrame,
                    fullScreenWindows: transparent ? [] : original.fullScreenWindows,
                    layoutWindows: transparent ? [] : original.layoutWindows,
                    colorMoments: transparent ? nil : original.colorMoments)
            }
            return copy
        }
        let below = slice(layers: Array(instruction.layers.prefix(index)),
                          text: textBelowSelected ? activeText : [], transparent: false)
        // Drawings sit above everything, so only the foreground slice paints them; the moving media slice must not.
        let above = slice(layers: Array(instruction.layers.suffix(from: index + 1)),
                          text: textBelowSelected ? [] : activeText, transparent: true, drawings: true)
        let media = slice(layers: [selected], text: [], transparent: true)
        return (below, above, media, CGRect(x: bounds.centerX - bounds.width / 2,
            y: bounds.centerY - bounds.height / 2, width: bounds.width, height: bounds.height))
    }

    /// Swaps only the freehand drawings (KRI-589): the cheap path for a move / scale / rotate gesture on a
    /// drawing, which changes no other layer.
    public func updateDrawings(_ layers: [PortableDrawingLayer]) throws {
        var next = recipe
        next.drawingLayers = layers
        try updateText(recipe: next)
    }

    public func cancelPendingPlaybackFrame() {
        playbackCompositor?.playbackFrameReceipt.cancel()
    }

    /// Reports the next frame this composition's own player draws as it is now. Before the first in-place update its
    /// frames carry no revision, which is just as exact: the compositor belongs to this player item alone.
    public func observeNextPlaybackFrame(_ callback: @escaping @Sendable (Double) -> Void) throws {
        guard let compositor = playbackCompositor else {
            throw NativePreviewFeatureError("LivePreviewComposition-playback-receipt-unavailable")
        }
        compositor.playbackFrameReceipt.arm(revision: playbackRevision, callback: callback)
    }

    /// False when it can say neither what it draws nor what it has drawn.
    public var reportsPlaybackFrames: Bool { playbackCompositor != nil }
    /// The second of the last frame this composition's own player drew as it is now. Nil: not one yet, there is only black.
    public var lastDrawnSecond: Double? {
        playbackCompositor?.playbackFrameReceipt.lastSecond(of: playbackRevision)
    }
    /// Its player is sent to `second`. Until it has drawn a frame from there, `stoodBackFrom` is the later second it stood at:
    /// that is what it still shows.
    public func playbackSeeks(to second: Double) { playbackCompositor?.playbackFrameReceipt.seeks(to: second) }
    public var stoodBackFrom: Double? { playbackCompositor?.playbackFrameReceipt.stoodAt }
    /// What draws for this composition's own player. Kept once it is known: should the item stop naming it, the player's clock
    /// would be all there is, and that runs ahead of frames that take long to draw (KRI-1939).
    private var playbackCompositor: RecipeVideoCompositor? {
        if let named = preview.playerItem.customVideoCompositor as? RecipeVideoCompositor { knownCompositor = named }
        return knownCompositor
    }
    private var knownCompositor: RecipeVideoCompositor?

    /// What this composition is built from, and the parts of it an in-place update reuses (`PreviewUpdatePlan`).
    var source: PreviewSource { PreviewSource(recipe: recipe, assetURLs: assetURLs, branding: branding) }
    var built: BuiltPreview {
        BuiltPreview(composition: preview.playerItem.videoComposition,
                     observesPlaybackFrames: reportsPlaybackFrames)
    }

    /// Carries out the plan for `next`: a swap of the compositor instructions, or no change at all when it takes the
    /// full rebuild. A plan whose layers fail to paint comes back as `.rebuild(.failed)`.
    public func update(recipe next: EditRecipe, assetURLs nextURLs: [String: URL]? = nil,
                       branding nextBranding: KriaBranding.Options? = nil,
                       prepared: PreparedTextUpdate? = nil,
                       onPlaybackFrame: (@Sendable (Double) -> Void)? = nil) -> PreviewUpdatePlan {
        let plan = PreviewUpdatePlan.make(old: source, new: PreviewSource(recipe: next, assetURLs: nextURLs ?? assetURLs,
                                                                          branding: nextBranding ?? branding),
                                          built: built, observesNextFrame: onPlaybackFrame != nil)
        guard case .instructions(let patch) = plan else { return plan }
        do { try apply(patch, recipe: next, assetURLs: nextURLs ?? assetURLs, prepared: prepared, onPlaybackFrame: onPlaybackFrame) }
        catch { return .rebuild(.failed(error)) }
        return plan
    }

    public func updateText(recipe next: EditRecipe, assetURLs nextURLs: [String: URL]? = nil,
                           branding nextBranding: KriaBranding.Options? = nil,
                           onPlaybackFrame: (@Sendable (Double) -> Void)? = nil) throws {
        if case .rebuild(let reason) = update(recipe: next, assetURLs: nextURLs, branding: nextBranding, onPlaybackFrame: onPlaybackFrame) {
            throw reason.error
        }
    }

    /// The caption store an in-place update needs, laid out off the main actor (KRI-1735). Laying out every layer
    /// and painting the caption on screen took about 200 ms on the main actor for 65 karaoke cues, and every cue
    /// changes when "Highlight spoken word" flips. Nil when the update will not be in place, when no text layer
    /// changed and no store exists, or when the build fails.
    public func prepareTextUpdate(recipe next: EditRecipe, assetURLs nextURLs: [String: URL]? = nil,
                                  branding nextBranding: KriaBranding.Options? = nil) async throws -> PreparedTextUpdate? {
        let urls = nextURLs ?? assetURLs
        guard case .instructions(let patch) = PreviewUpdatePlan.make(
                  old: source, new: PreviewSource(recipe: next, assetURLs: urls, branding: nextBranding ?? branding), built: built),
              let first = patch.instructions.first else { return nil }
        let inputs = TextStoreInputs(first: first, canvas: patch.composition.renderSize)
        if next.textLayers == recipe.textLayers, urls == assetURLs {
            guard let store = inputs.previous else { return nil }
            return PreparedTextUpdate(owner: textStoreOwner, store: store, assetURLs: urls, inputs: inputs)
        }
        let time = preview.playerItem.currentTime().seconds
        do {
            let store = try await EngineSignpost.measureAsync("editor.edit.textStore") {
                try await NativeTextLayerStore.make(layers: next.textLayers, assetURLs: urls, canvas: inputs.canvas,
                                                    maxBitmapBytes: inputs.maxBitmapBytes, reusing: inputs.previous, primedAt: time)
            }
            return PreparedTextUpdate(owner: textStoreOwner, store: store, assetURLs: urls, inputs: inputs)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            return nil
        }
    }

    fileprivate struct TextStoreInputs: @unchecked Sendable {
        let previous: NativeTextLayerStore?
        let maxBitmapBytes: Int
        let canvas: CGSize

        init(first: RecipeVideoInstruction, canvas: CGSize) {
            previous = first.textStore
            maxBitmapBytes = 64 * 1024 * 1024 - first.text.filter { $0.portable == nil }.reduce(0) { $0 + $1.bitmapBytes }
            self.canvas = canvas
        }

        func matches(_ other: TextStoreInputs) -> Bool {
            maxBitmapBytes == other.maxBitmapBytes && canvas == other.canvas
        }
    }

    /// A caption store built by `prepareTextUpdate`. `update` adopts it only if the composition it was built against
    /// is still the one being updated and it was built for exactly the layers and fonts being applied.
    public struct PreparedTextUpdate: @unchecked Sendable {
        fileprivate let owner: UUID
        fileprivate let store: NativeTextLayerStore
        fileprivate let assetURLs: [String: URL]
        fileprivate let inputs: TextStoreInputs
    }

    private func apply(_ patch: PreviewInstructionPatch, recipe next: EditRecipe, assetURLs urls: [String: URL],
                       prepared: PreparedTextUpdate?, onPlaybackFrame: (@Sendable (Double) -> Void)?) throws {
        let (replacement, playbackRevision) = try composition(patch, recipe: next, urls: urls, prepared: prepared)
        // Publish only after every layer validates successfully. Never touch
        // `audioMix` here (see `PreviewUpdatePlan.make`).
        if let onPlaybackFrame {
            playbackCompositor?.playbackFrameReceipt.arm(revision: playbackRevision, callback: onPlaybackFrame)
        } else {
            playbackCompositor?.playbackFrameReceipt.cancel()
        }
        preview.playerItem.videoComposition = replacement
        self.playbackRevision = playbackRevision
        assetURLs = urls
        recipe = next
    }

    /// A paused frame can be drawn before the rest of a long caption track is ready.
    /// Never install this partial composition on the player or expose it to export.
    public func stillComposition(textLayers: [PortableTextLayer]) throws -> AVVideoComposition {
        var next = recipe
        next.textLayers = textLayers
        guard case .instructions(let patch) = PreviewUpdatePlan.make(old: source,
            new: PreviewSource(recipe: next, assetURLs: assetURLs, branding: branding), built: built) else {
            throw MediaEngineError.exportFailed
        }
        return try composition(patch, recipe: next, urls: assetURLs, prepared: nil).0
    }

    private func composition(_ patch: PreviewInstructionPatch, recipe next: EditRecipe, urls: [String: URL],
                             prepared: PreparedTextUpdate?) throws -> (AVVideoComposition, UUID) {
        let current = patch.composition
        let replacement = current.mutableCopy() as! AVMutableVideoComposition
        let instructions = patch.instructions
        let first = instructions[0]
        let previous = first.text
        var painted = previous.filter { $0.portable == nil }
        let inputs = TextStoreInputs(first: first, canvas: current.renderSize)
        let textStore: NativeTextLayerStore
        if let prepared, prepared.owner == textStoreOwner, prepared.assetURLs == urls, prepared.inputs.matches(inputs), prepared.store.layers == next.textLayers {
            textStore = prepared.store
        } else {
            textStore = try EngineSignpost.measure("editor.edit.textStore") {
                let store = try NativeTextLayerStore(layers: next.textLayers, assetURLs: urls, canvas: inputs.canvas,
                                                     maxBitmapBytes: inputs.maxBitmapBytes, reusing: inputs.previous)
                _ = try store.activeLayers(at: preview.playerItem.currentTime().seconds)
                return store
            }
        }
        let prior = Dictionary(uniqueKeysWithValues: previous.compactMap { layer in
            layer.portable.map { ($0.id, layer) }
        })
        painted += next.textLayers.map { layer in
            if let existing = prior[layer.id], existing.portable == layer { return existing }
            return RecipeTextLayer.deferred(layer)
        }
        let overlayOrders = AVPlayerPreviewComposer.overlayOrders(in: next)
        let nextClips = Dictionary(uniqueKeysWithValues: next.tracks.flatMap(\.clips).map { ($0.id, $0) })
        let motion = recipe.motionScenes == next.motionScenes ? first.motionScenes : try NativeMotionPainter.make(next.motionScenes,
            assets: urls, canvas: current.renderSize, duration: TimelineMath.totalDuration(of: next), frameRate: next.frameRate)
        let drawings = next.drawingLayers.isEmpty ? nil
            : recipe.drawingLayers == next.drawingLayers ? first.drawings
            : NativeDrawingStore(layers: next.drawingLayers, canvas: current.renderSize)
        var layers = try patch.sourceLayers.map { layer in
                guard let id = layer.clipID, let clip = nextClips[id], let size = layer.naturalSize else { return layer }
                var updated = layer
                if let placement = patch.relaidViewports?[id]?.first(where: { $0.start == layer.start && $0.end == layer.end }) {
                    updated.panelViewport = placement.viewport
                }
                updated.transform = AVPlayerPreviewComposer.transform(naturalSize: size, preferred: layer.preferredTransform, canvas: updated.panelViewport?.size ?? current.renderSize, clip: clip)
                if recipe.tracks.flatMap(\.clips).first(where: { $0.id == id })?.overlayDissolveSeed != clip.overlayDissolveSeed {
                    updated.overlayDissolve = try clip.overlayDissolveSeed.map { seed in
                        try NativeDissolveRenderer(width: next.canvas.width, height: next.canvas.height, seed: seed,
                            maxBitmapBytes: 64 * 1024 * 1024, preset: .media)
                    }
                }
                updated.overlayAboveText = clip.overlayAboveText == true
                updated.overlayPopIn = clip.overlayPopIn == true
                updated.overlayPreserveAlpha = clip.overlayPreserveAlpha
                updated.visualPlacement = clip.visualPlacement
                updated.placementTilt = clip.placementTiltDegrees
                updated.sourceCrop = clip.sourceCrop
                updated.backdrop = clip.stillLayout == nil ? clip.backdrop : nil
                updated.dim = clip.dim
                updated.grade = clip.grade
                updated.overlayFade = OverlayFadeWindow(clip: clip, start: layer.start, end: layer.end)
                updated.visualOrder = overlayOrders[clip.id] ?? clip.visualPlacement?.order ?? updated.visualOrder
                updated.overlayCenter = CGPoint(x: current.renderSize.width / 2 + clip.transform.positionX, y: current.renderSize.height / 2 - clip.transform.positionY)
                return updated

        }
        for fill in next.visualFills {
            let image: CIImage
            if let previous = recipe.visualFills.first(where: { $0.id == fill.id }), previous == fill,
               let cached = instructions.flatMap(\.layers).first(where: { $0.clipID == fill.id })?.image {
                image = cached
            } else {
                image = try fill.image(canvas: current.renderSize)
            }
            layers.append(RecipeVideoLayer(trackID: nil, image: image, transform: .identity,
                start: fill.start, end: fill.end, fadeIn: 0, isPrimary: false, clipID: fill.id,
                visualPlacement: VisualMediaPlacement(order: fill.order, windowStart: fill.start, windowEnd: fill.end,
                    fadeIn: fill.fadeIn, fadeOut: fill.fadeOut), visualOrder: fill.order))
        }
        let total = TimelineMath.totalDuration(of: next)
        // Keep the live matte (and its warmed segmenter) across a text-only edit; drop it when no layer asks any more.
        let subjectMatte = next.textLayers.contains(where: { $0.behindSubject == true }) ? (first.subjectMatte ?? NativeSubjectMatte()) : nil
        let playbackRevision = UUID()
        replacement.instructions = RecipeInstructionTiming.tiledRanges(total: total, layers: layers).map { range, active in
            RecipeVideoInstruction(timeRange: range, layers: active, text: painted, canvas: current.renderSize,
                cameraPulses: next.cameraPulses, motionScenes: motion, textStore: textStore, drawings: drawings, subjectMatte: subjectMatte,
                // The background is unchanged apart from a moved frame or retimed photo bars and rows (the plan's rule), so
                // its fill, its video bars and its matte carry over; the bars themselves are in `patch.sourceLayers`.
                speakerMatte: first.speakerMatte, speakerFrame: patch.movesSpeakerFrame ? next.speakerBackground?.speakerFrame : first.speakerFrame,
                fullScreenWindows: patch.retimesSpeakerBackground ? next.speakerBackground?.fullScreenWindows ?? [] : first.fullScreenWindows,
                layoutWindows: patch.retimesSpeakerBackground ? next.speakerBackground?.layoutWindows ?? [] : first.layoutWindows,
                playbackRevision: playbackRevision,
                colorMoments: ColorMomentProgram(recipe: next, total: total))
        }
        return (replacement, playbackRevision)
    }
}

extension RecipeTextLayer {
    var bitmapBytes: Int {
        let pixelCount = image.extent.width * image.extent.height
        if let designed { return designed.bitmapBytes }
        if let dissolve { return dissolve.bitmapBytes + Int(pixelCount * 12) }
        if let giantTitle { return giantTitle.bitmapBytes }
        if let handwriting { return handwriting.bitmapBytes }
        if let karaoke { return karaoke.bitmapBytes }
        if let singleWord { return singleWord.bitmapBytes }
        if let staggered { return staggered.bitmapBytes }
        if let smoothReveal { return smoothReveal.bitmapBytes }
        return Int(pixelCount * 4) * (discreteReveal == nil ? 1 : 2)
    }
}
#endif
