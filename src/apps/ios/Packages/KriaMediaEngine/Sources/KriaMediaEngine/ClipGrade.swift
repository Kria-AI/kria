import Foundation
#if canImport(CoreImage)
import CoreImage
#endif

/// The colours of one clip, each -1...1 with 0 as they are (KRI-1828). `docs/pipelines/clip-grade.md` has the arithmetic,
/// and `tests/fixtures/clip-grade/v1.json` in the API holds colours in and out. A grade that changes nothing is nil on the clip.
public struct ClipGrade: Codable, Equatable, Sendable {
    public var brightness: Double, contrast: Double, saturation: Double, warmth: Double

    public init(brightness: Double = 0, contrast: Double = 0, saturation: Double = 0, warmth: Double = 0) {
        self.brightness = brightness; self.contrast = contrast; self.saturation = saturation; self.warmth = warmth
    }

    var isValid: Bool {
        let values = [brightness, contrast, saturation, warmth]
        return values.allSatisfy { $0.isFinite && (-1...1).contains($0) } && values.contains { $0 != 0 }
    }

    #if canImport(CoreImage)
    /// `source` is in the compositor's linear working space. The arithmetic runs on encoded channels, as a dim's does.
    func image(_ source: CIImage) -> CIImage {
        let gains = [1 + 0.25 * warmth, 1, 1 - 0.25 * warmth], scale = 1 + 0.5 * contrast, keep = 1 + saturation
        let luma = [0.2126, 0.7152, 0.0722]
        func row(_ output: Int) -> CIVector {
            let weights = (0..<3).map { input in
                CGFloat(((input == output ? keep : 0) + (1 - keep) * luma[input]) * scale * gains[input])
            }
            return CIVector(x: weights[0], y: weights[1], z: weights[2], w: 0)
        }
        // The luma weights add up to 1, so saturation leaves an equal offset of the three channels alone.
        let offset = CGFloat(0.5 - 0.5 * scale + 0.25 * brightness)
        return source.applyingFilter("CILinearToSRGBToneCurve")
            .applyingFilter("CIColorMatrix", parameters: [
                "inputRVector": row(0), "inputGVector": row(1), "inputBVector": row(2),
                "inputBiasVector": CIVector(x: offset, y: offset, z: offset, w: 0),
            ])
            .applyingFilter("CIColorClamp")
            .applyingFilter("CISRGBToneCurveToLinear")
    }
    #endif
}
