import Foundation

/// A phone caption's size in output pixels, and where it sits on the editor's size slider (KRI-1779).
///
/// Sizes run over `EditorLimits.captionSizePx`. The sizes the slider offered before KRI-1779 (up to
/// `EditorLimits.captionSizeEarlierMaxPx`) take the first `earlierShare` of the track, so the usual sizes stay easy
/// to pick; the larger sizes take the rest. Each part of the track is straight, so it never jumps or runs backwards.
public enum CaptionSize {
    public static let earlierShare = 0.75

    /// `size` rounded to a whole pixel inside `EditorLimits.captionSizePx`: what every caption size writer stores.
    public static func clamped(_ size: Double) -> Double {
        let range = EditorLimits.captionSizePx
        return min(range.upperBound, max(range.lowerBound, size.rounded()))
    }

    /// Where `size` sits on the slider's 0...1 track. A size outside the range sits at the nearer end.
    public static func sliderPosition(of size: Double) -> Double {
        let range = EditorLimits.captionSizePx, knee = EditorLimits.captionSizeEarlierMaxPx
        guard size.isFinite else { return 0 }
        let size = min(range.upperBound, max(range.lowerBound, size))
        if size <= knee { return (size - range.lowerBound) / (knee - range.lowerBound) * earlierShare }
        return earlierShare + (size - knee) / (range.upperBound - knee) * (1 - earlierShare)
    }

    /// The whole-pixel size at `position` on the slider's 0...1 track.
    public static func size(atSliderPosition position: Double) -> Double {
        let range = EditorLimits.captionSizePx, knee = EditorLimits.captionSizeEarlierMaxPx
        let position = position.isFinite ? min(1, max(0, position)) : 0
        let size = position <= earlierShare
            ? range.lowerBound + position / earlierShare * (knee - range.lowerBound)
            : knee + (position - earlierShare) / (1 - earlierShare) * (range.upperBound - knee)
        return clamped(size)
    }
}
