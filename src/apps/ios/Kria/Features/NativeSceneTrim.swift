import Foundation

/// KRI-1790: one edge drag on a placed generated scene, the way a clip's edge trims its footage.
///
/// A scene placed over the video (full screen or on top, Talking or Voiceover) is a `media_overlays` video card. Its
/// frames are pinned to the video's clock: the leading edge moves the card's start and its `clip_trim_start_s` by the
/// same amount, so dragging it in drops the scene's first frames and dragging it back out brings them back, never
/// past the scene's first frame. The trailing edge moves the end, never past the scene's last frame. Nothing else in
/// the edit moves: the speaker plays under the card, so a trimmed-away second shows her take.
///
/// The bounds are the export's: `phone_subtitled_plan._compile_fullscreen_track` / `_compile_video_overlay_clip`
/// play the scene from `clip_trim_start_s` for the card's window and end it at the scene's last frame, and drop a
/// full-screen card shorter than `minimumLength`. Inside them the preview plays the same frames with no held frame.
/// A scene that pauses the take (`display_mode: segment`) and a Montage scene clip keep their whole length; they
/// never reach this.
struct NativeSceneTrim: Equatable {
    enum Limit: Equatable {
        /// The scene's first frame: the leading edge cannot show anything earlier.
        case sceneStart
        /// The scene's last frame: the trailing edge cannot hold or loop it.
        case sceneEnd
        /// Another card the Save would refuse this one to overlap (`validate_fullscreen_constraints`).
        case card
    }

    var start: Double
    var end: Double
    /// The scene second shown at `start` (`clip_trim_start_s`).
    var sourceStart: Double
    /// Set when the drag asked for more than a limit allows.
    var limit: Limit?

    /// `_MIN_FULLSCREEN_S`, and the shortest window a scene is placed at.
    static let minimumLength = 0.3
    private static let slack = 1e-6

    /// The card after an edge drag of `translation` seconds (on the clock `start` and `end` are on) from its state
    /// when the drag began.
    /// - `length`: the scene's own length. Nil when it is not known yet: the trailing edge can shrink but not grow.
    /// - `floor`, `ceiling`: the room the card may take, the video's ends or the nearest card it may not overlap.
    /// - `floorIsCard`, `ceilingIsCard`: whether that room ends at a card (a limit the creator is told about).
    static func dragged(edge: NativeTrimEdge, by translation: Double, start: Double, end: Double, sourceStart: Double,
                        length: Double?, floor: Double, floorIsCard: Bool, ceiling: Double, ceilingIsCard: Bool) -> NativeSceneTrim {
        let source = max(0, sourceStart)
        switch edge {
        case .leading:
            // Where the scene's first frame would sit if the card started with it.
            let sceneFloor = start - source
            let lower = max(floor, sceneFloor)
            // At least the minimum is left of the scene after its new first frame, so the window never runs past its end.
            let upper = max(lower, min(end - minimumLength, length.map { start + ($0 - source) - minimumLength } ?? .infinity))
            let proposed = start + translation
            let next = min(max(proposed, lower), upper)
            var limit: Limit?
            if proposed < lower - slack { limit = sceneFloor >= floor - slack ? .sceneStart : (floorIsCard ? .card : nil) }
            // Unmoved: the very same numbers, so a drag that lands back where it began changes nothing.
            if abs(next - start) < slack { return NativeSceneTrim(start: start, end: end, sourceStart: sourceStart, limit: limit) }
            return NativeSceneTrim(start: next, end: end, sourceStart: max(0, source + (next - start)), limit: limit)
        case .trailing:
            // Where the scene's last frame ends if the card plays on to it. Unknown length: where the card ends now.
            let sceneCeiling = length.map { start + ($0 - source) } ?? end
            // A card that already runs past its scene (placed before this rule) may shrink, never grow.
            let upper = max(min(ceiling, sceneCeiling), min(end, ceiling), start + minimumLength)
            let lower = start + minimumLength
            let proposed = end + translation
            let next = min(max(proposed, lower), upper)
            var limit: Limit?
            if proposed > upper + slack { limit = sceneCeiling <= ceiling + slack ? .sceneEnd : (ceilingIsCard ? .card : nil) }
            if abs(next - end) < slack { return NativeSceneTrim(start: start, end: end, sourceStart: sourceStart, limit: limit) }
            return NativeSceneTrim(start: start, end: next, sourceStart: sourceStart, limit: limit)
        }
    }

    /// What the timeline says while the finger is held at a limit. `clip` nil: the editor can't yet tell a clip from a
    /// scene (its list of clips is unread), so the first and last frame go unnamed rather than guessed (KRI-1889).
    func hint(clip: Bool?) -> String? {
        switch limit {
        case .sceneStart where clip == true: String(localized: "Start of the clip", comment: "Timeline hint: a generated clip's edge can't be dragged past its first frame")
        case .sceneEnd where clip == true: String(localized: "End of the clip", comment: "Timeline hint: a generated clip's edge can't be dragged past its last frame")
        case .sceneStart where clip == false: String(localized: "Start of the scene", comment: "Timeline hint: a scene's edge can't be dragged past its first frame")
        case .sceneEnd where clip == false: String(localized: "End of the scene", comment: "Timeline hint: a scene's edge can't be dragged past its last frame")
        case .sceneStart, .sceneEnd: nil
        case .card: String(localized: "Another visual is here", comment: "Timeline hint: a scene's edge stopped at another visual it may not overlap")
        case nil: nil
        }
    }
}
