import Foundation

/// Deterministic output-clock sampling shared by native preview and export.
public extension TextAnimationPhases {
    func sample(time: Double, duration: Double) throws -> TextTransformSample {
        try validate()
        guard time.isFinite, duration.isFinite, duration > 0 else { throw RecipeError.invalidTimeline }
        guard time >= 0, time < duration else {
            return TextTransformSample(alpha: 0, scale: 1, xTranslate: 0, yTranslate: 0, revealProgress: 0)
        }
        let edgeDuration = edgeDuration(duration: duration)
        var alpha = 1.0, scale = 1.0, x = 0.0, y = 0.0, reveal = 1.0
        for (effect, progress) in [(entrance, min(1, time / edgeDuration)), (exit, min(1, (duration - time) / edgeDuration))] {
            let eased = 1 - pow(1 - progress, 3)
            switch effect {
            case .none: break
            case .fade, .pop: alpha *= eased
            case .slide: x += 40 * (1 - eased); alpha *= eased
            case .typewriter: reveal = min(reveal, progress)
            case .silkReveal, .elasticCondensed, .focusPull, .wordRelay, .ribbonWipe, .echoStack: break
            }
        }
        let wave = sin(2 * Double.pi * time * speed / 1.2)
        switch loop {
        case .none: break
        case .pulse: scale *= 1 + 0.04 * wave
        case .bounce: y -= 12 * abs(wave)
        case .float: y -= 8 * wave
        }
        return TextTransformSample(alpha: alpha, scale: scale, xTranslate: x, yTranslate: y, revealProgress: reveal)
    }
    /// The same phases with a retired edge replaced, for readers that surface them (picker, saved JSON).
    var canonical: TextAnimationPhases {
        var phases = self
        phases.entrance = entrance.canonical
        phases.exit = exit.canonical
        return phases
    }
    func edgeDuration(duration: Double) -> Double {
        min(Self.edgeSeconds / speed, duration / 2)
    }
    static func visiblePrefix(_ text: String, progress: Double) -> String {
        guard progress.isFinite else { return "" }
        return String(text.prefix(min(text.count, max(0, Int(floor(Double(text.count) * progress + 1e-9))))))
    }
}

public extension TextAnimationPhases.Edge {
    /// Pop In is retired for text and captions (KRI-1702). It still decodes, so old edits and recipes open, and
    /// the generated enum keeps it for the cloud renderers, but a picker never offers it.
    static var offered: [Self] { allCases.filter { $0 != .pop } }
    /// What an edge draws as: Fade for the retired Pop, itself otherwise.
    var canonical: Self { self == .pop ? .fade : self }
    static let designed: [Self] = [.silkReveal, .elasticCondensed, .focusPull, .wordRelay, .ribbonWipe, .echoStack]
    var isDesigned: Bool { Self.designed.contains(self) }
    var title: String {
        switch self {
        case .none: "None"
        case .fade: "Fade"
        case .pop: "Pop"
        case .slide: "Slide"
        case .typewriter: "Typewriter"
        case .silkReveal: "Silk Reveal"
        case .elasticCondensed: "Elastic Condensed"
        case .focusPull: "Focus Pull"
        case .wordRelay: "Word Relay"
        case .ribbonWipe: "Ribbon Wipe"
        case .echoStack: "Echo Stack"
        }
    }
}
