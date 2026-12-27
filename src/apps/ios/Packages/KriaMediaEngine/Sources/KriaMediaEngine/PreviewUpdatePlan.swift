#if canImport(AVFoundation)
import AVFoundation

/// What a live preview is built from: the recipe, its local files and the branding drawn over it.
public struct PreviewSource: Equatable {
    public var recipe: EditRecipe
    public var assetURLs: [String: URL]
    public var branding: KriaBranding.Options

    public init(recipe: EditRecipe, assetURLs: [String: URL], branding: KriaBranding.Options = .none) {
        self.recipe = recipe
        self.assetURLs = assetURLs
        self.branding = branding
    }
}

/// The parts of a built composition an in-place update reuses.
public struct BuiltPreview {
    let composition: AVVideoComposition?
    let observesPlaybackFrames: Bool
}

/// Why an edit cannot patch the live composition and takes the full rebuild. `feature` is the id the editor logs
/// as `live-update-refused`.
public enum PreviewRebuildReason: Error {
    case brandingChanged
    case sourcesChanged
    case lookMoved
    case stillTilted
    case speakerBackgroundChanged
    case audioOrTimingChanged
    case pulsesUnderBlurFill
    case notAVisualChange
    case compositionUnreadable
    case mediaBackdropChanged
    case splitRelayoutUnderSpeaker
    case splitRelayoutUnderCard
    case splitRelayoutWindowsMoved
    case blurFillChanged
    case playbackReceiptUnavailable
    /// The recipe failed validation, a font could not be read, or a layer could not be painted.
    case failed(any Error)

    public var feature: String {
        switch self {
        case .brandingChanged: "LivePreviewComposition-branding-changed"
        case .sourcesChanged: "LivePreviewComposition-59"
        case .lookMoved: "LivePreviewComposition-77"
        case .stillTilted: "LivePreviewComposition-still-tilt"
        case .speakerBackgroundChanged: "LivePreviewComposition-speaker-background"
        case .audioOrTimingChanged: "LivePreviewComposition-79"
        case .pulsesUnderBlurFill: "LivePreviewComposition-81"
        case .notAVisualChange: "LivePreviewComposition-97"
        case .compositionUnreadable: "LivePreviewComposition-101"
        case .mediaBackdropChanged: "LivePreviewComposition-media-backdrop"
        case .splitRelayoutUnderSpeaker: "LivePreviewComposition-split-relayout-speaker"
        case .splitRelayoutUnderCard: "LivePreviewComposition-split-relayout-card"
        case .splitRelayoutWindowsMoved: "LivePreviewComposition-split-relayout-windows"
        case .blurFillChanged: "LivePreviewComposition-158"
        case .playbackReceiptUnavailable: "LivePreviewComposition-playback-receipt-unavailable"
        case .failed(let error): (error as? NativePreviewFeatureError)?.feature ?? String(describing: type(of: error))
        }
    }

    /// What `LivePreviewComposition.updateText` throws for this reason.
    public var error: any Error {
        if case .failed(let error) = self { return error }
        return NativePreviewFeatureError(feature)
    }
}

/// Everything the planner worked out that the instruction swap reuses.
public struct PreviewInstructionPatch {
    let composition: AVVideoComposition
    let instructions: [RecipeVideoInstruction]
    /// One layer per source clip window of the built composition, without the old canvas fills.
    let sourceLayers: [RecipeVideoLayer]
    let movesSpeakerFrame: Bool
    /// KRI-1767: the background's photo bars or its full-screen / layout rows moved; `sourceLayers` carries the new bars.
    let retimesSpeakerBackground: Bool
    /// The new panel windows per clip id when only split dividers moved.
    let relaidViewports: [String: [PanelPlacement]]?
}

/// The one owner of the in-place versus rebuild decision for the live preview.
public enum PreviewUpdatePlan {
    case instructions(PreviewInstructionPatch)
    case rebuild(PreviewRebuildReason)

    /// An in-place edit may only move or restyle pixels. Audio stays as built: on iPhone, re-assigning the live
    /// item's audioMix, even an identical one, silenced the voice until the next full rebuild (KRI-241), so a change
    /// to `audio` or to any clip field other than the visual ones cleared in `withoutVisuals` takes the full rebuild.
    /// `visualPlacement` and `overlayPreserveAlpha` also decide at build time whether a clip gets an audio track; the
    /// editor compiles those clips at volume 0, so flipping them here never changes a sound.
    @MainActor public static func make(old: PreviewSource, new: PreviewSource, built: BuiltPreview, observesNextFrame: Bool = false,
                            fingerprint: (URL) throws -> AssetFingerprint = { try SHA256Fingerprinter().fingerprint(file: $0) }) -> PreviewUpdatePlan {
        let recipe = old.recipe, next = new.recipe, urls = new.assetURLs
        guard new.branding == old.branding else { return .rebuild(.brandingChanged) }
        do { try next.validate() } catch { return .rebuild(.failed(error)) }
        func nonFontReferences(_ value: EditRecipe) -> [RenderAssetReference] {
            (value.assetManifest?.assets ?? []).filter {
                if case .library(catalog: .font, catalogID: _, generation: _) = $0.source { return false }
                return true
            }
        }
        let mediaIDs = Set(nonFontReferences(recipe).map(\.id))
        guard nonFontReferences(recipe) == nonFontReferences(next),
              recipe.assets.filter({ mediaIDs.contains($0.id) }) == next.assets.filter({ mediaIDs.contains($0.id) }),
              mediaIDs.allSatisfy({ urls[$0] == old.assetURLs[$0] }) else {
            return .rebuild(.sourcesChanged)
        }
        // Font membership can change while the AV source tracks stay intact.
        for asset in next.assets where !mediaIDs.contains(asset.id) {
            if recipe.assets.contains(asset), urls[asset.id] == old.assetURLs[asset.id] { continue }
            do {
                guard let url = urls[asset.id], try fingerprint(url) == asset.fingerprint else {
                    return .rebuild(.failed(MediaEngineError.missingAsset(asset.id)))
                }
            } catch { return .rebuild(.failed(error)) }
        }
        let oldClips = recipe.tracks.flatMap(\.clips)
        for clip in next.tracks.flatMap(\.clips) where clip.look != nil {
            guard oldClips.first(where: { $0.id == clip.id })?.transform == clip.transform else { return .rebuild(.lookMoved) }
        }
        // A supporting card's tilt is baked into its bitmap.
        for clip in next.tracks.flatMap(\.clips) where clip.stillLayout != nil {
            guard oldClips.first(where: { $0.id == clip.id })?.transform.rotationDegrees == clip.transform.rotationDegrees else {
                return .rebuild(.stillTilted)
            }
        }
        // Any speaker-background change (asset, source start, loop, subject track, added or removed) re-inserts
        // the background track. Checked before the tracks: the editor names its speaker track after the background,
        // so a changed background also changes a track id, and the refusal should name the background. Moving or
        // resizing an existing speaker frame stays in place (SF5): the frame is read per instruction, and the
        // background track and its matte are untouched. KRI-1767: so does a trim, move or removal of a photo bar, or a
        // change to the full-screen / layout rows (a gap that now shows her own take): the photo is already drawn for
        // the canvas and those rows are read per frame. A video bar holds samples only inside its span (S31), so any
        // change to one still re-inserts its track.
        let movesSpeakerFrame: Bool
        var retimesSpeakerBackground = false
        switch (recipe.speakerBackground, next.speakerBackground) {
        case (nil, nil): movesSpeakerFrame = false
        case let (current?, updated?) where current == updated: movesSpeakerFrame = false
        case let (current?, updated?) where current.onlyMovesTheSpeakerFrame(to: updated): movesSpeakerFrame = true
        case let (current?, updated?) where current.onlyRetimesPhotoBars(to: updated):
            movesSpeakerFrame = false
            retimesSpeakerBackground = true
        default: return .rebuild(.speakerBackgroundChanged)
        }
        func withoutVisuals(_ tracks: [TimelineTrack]) -> [TimelineTrack] {
            tracks.map { track in
                var copy = track
                copy.clips = track.clips.map { clip in var value = clip; value.transform = .identity; value.overlayAboveText = nil; value.overlayPopIn = nil; value.overlayPreserveAlpha = nil; value.visualPlacement = nil; value.overlayDissolveSeed = nil; value.overlayFadeIn = nil; value.overlayFadeOut = nil; value.backdrop = nil; value.dim = nil; value.grade = nil; return value }
                return copy
            }
        }
        guard next.audio == recipe.audio, withoutVisuals(recipe.tracks) == withoutVisuals(next.tracks) else { return .rebuild(.audioOrTimingChanged) }
        if next.visualFills.contains(where: { $0.kind == .blurPrevious }), recipe.cameraPulses != next.cameraPulses {
            return .rebuild(.pulsesUnderBlurFill)
        }
        var expected = recipe
        expected.tracks = next.tracks
        expected.assets = next.assets
        expected.assetManifest = next.assetManifest
        expected.cameraPulses = next.cameraPulses
        expected.motionScenes = next.motionScenes
        expected.visualFills = next.visualFills
        expected.textLayers = next.textLayers
        expected.drawingLayers = next.drawingLayers
        expected.requiredCapabilities = next.requiredCapabilities
        if movesSpeakerFrame || retimesSpeakerBackground { expected.speakerBackground = next.speakerBackground }
        // Dragging a split divider changes only a section's weights or gutter, so it stays in place: each member
        // layer's panel viewport is recomputed. Any other section change is a layout built into the layers.
        let relayout = movesOnlySplitDividers(from: recipe.splitScreenSections, to: next.splitScreenSections)
        if relayout { expected.splitScreenSections = next.splitScreenSections }
        guard expected == next, let composition = built.composition else { return .rebuild(.notAVisualChange) }
        let instructions = composition.instructions.compactMap { $0 as? RecipeVideoInstruction }
        guard instructions.count == composition.instructions.count, !instructions.isEmpty else {
            return .rebuild(.compositionUnreadable)
        }
        let builtLayers = instructions.flatMap(\.layers)
        // A media backdrop is drawn from a layer built with the composition; one the build never made (or no longer
        // needed) takes the full rebuild instead of silently drawing nothing.
        guard Set(AVPlayerPreviewComposer.mediaBackdrops(in: next).map(\.poolID)) == Set(builtLayers.compactMap(\.backdropAssetID)) else {
            return .rebuild(.mediaBackdropChanged)
        }
        let oldFillIDs = Set(recipe.visualFills.map(\.id))
        var seen = Set<String>()
        var sourceLayers = builtLayers.filter { layer in
            if let id = layer.clipID, oldFillIDs.contains(id) { return false }
            return seen.insert("\(layer.trackID ?? -1):\(layer.clipID ?? "clock"):\(layer.start)").inserted
        }
        if retimesSpeakerBackground {
            // A split screen keeps each photo at source size with its span in the placement, so it is drawn per span.
            guard recipe.splitScreenSections.isEmpty, next.splitScreenSections.isEmpty,
                  let current = recipe.speakerBackground, let updated = next.speakerBackground,
                  let retimed = AVPlayerPreviewComposer.retimedSpeakerBackgroundLayers(
                      sourceLayers, from: current, to: updated, canvas: composition.renderSize, duration: TimelineMath.totalDuration(of: next))
            else { return .rebuild(.speakerBackgroundChanged) }
            sourceLayers = retimed
        }
        var relaidViewports: [String: [PanelPlacement]]?
        if relayout {
            // A card is drawn for its panel's size, and a matted speaker's layers were built for it.
            guard next.speakerBackground == nil else { return .rebuild(.splitRelayoutUnderSpeaker) }
            guard !next.tracks.flatMap(\.clips).contains(where: { $0.splitScreen != nil && $0.stillLayout != nil }) else {
                return .rebuild(.splitRelayoutUnderCard)
            }
            // The same placements a fresh build and the export compute, so every layer finds its own window.
            let canvas = CGRect(origin: .zero, size: composition.renderSize)
            var viewports: [String: [PanelPlacement]] = [:]
            for clip in next.tracks.flatMap(\.clips) where clip.splitScreen != nil {
                let own = sourceLayers.filter { $0.clipID == clip.id }.sorted { $0.start < $1.start }
                guard let start = own.first?.start, let end = own.map(\.end).max() else { continue }
                let placements = next.panelPlacements(of: clip, start: start, end: end, canvas: canvas)
                guard placements.map({ [$0.start, $0.end] }) == own.map({ [$0.start, $0.end] }) else {
                    return .rebuild(.splitRelayoutWindowsMoved)
                }
                viewports[clip.id] = placements
            }
            relaidViewports = viewports
        }
        // A blur snapshot depends on the source frame at its start, which only the asynchronous builder prepares,
        // so a blur fill is reused from the built composition or not at all.
        for fill in next.visualFills where fill.kind == .blurPrevious {
            guard recipe.visualFills.first(where: { $0.id == fill.id }) == fill,
                  builtLayers.first(where: { $0.clipID == fill.id })?.image != nil else { return .rebuild(.blurFillChanged) }
        }
        if observesNextFrame, !built.observesPlaybackFrames { return .rebuild(.playbackReceiptUnavailable) }
        return .instructions(PreviewInstructionPatch(composition: composition, instructions: instructions, sourceLayers: sourceLayers,
                                                     movesSpeakerFrame: movesSpeakerFrame, retimesSpeakerBackground: retimesSpeakerBackground,
                                                     relaidViewports: relaidViewports))
    }

    /// True when the sections differ, and only in the weights or gutter of sections that keep their ids, spans,
    /// background, collapse flag and panel count.
    static func movesOnlySplitDividers(from old: [SplitScreenSection], to new: [SplitScreenSection]) -> Bool {
        guard old != new, old.count == new.count else { return false }
        return zip(old, new).allSatisfy { before, after in
            var moved = before
            moved.panelWeights = after.panelWeights
            moved.gutter = after.gutter
            return moved == after && before.panelWeights.count == after.panelWeights.count
        }
    }
}
#endif
