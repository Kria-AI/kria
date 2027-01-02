import Foundation

extension CameraPulse {
    // `camera_hold_ramps` in app/pipeline/camera_effects.py; tests/kria/test_phone_camera_pulses.py compares the values.
    static let holdRampIn = 0.5
    static let holdRampOut = 0.4
    static let holdRampInRatio = 0.35
    static let holdRampOutRatio = 0.25

    private static func eased(_ progress: Double) -> Double {
        let wave = sin(.pi / 2 * min(1, max(0, progress)))
        return wave * wave
    }

    public static func scale(pulses: [CameraPulse], time: Double, dimension: Int) -> Double {
        let amount = min(0.12, pulses.reduce(0.0) { value, pulse in
            guard time >= pulse.start && time < pulse.end else { return value }
            let elapsed = time - pulse.start, duration = pulse.end - pulse.start
            if pulse.easing == .easeInHold {
                let rise = eased(elapsed / max(1e-3, min(holdRampIn, duration * holdRampInRatio)))
                let fall = eased((duration - elapsed) / max(1e-3, min(holdRampOut, duration * holdRampOutRatio)))
                return value + pulse.intensity * min(rise, fall)
            }
            let wave = sin(.pi * elapsed / duration)
            return value + pulse.intensity * wave * wave
        })
        // FFmpeg rounds each scaled dimension down to an even pixel count.
        return floor(Double(dimension) * (1 + amount) / 2) * 2 / Double(dimension)
    }
}
