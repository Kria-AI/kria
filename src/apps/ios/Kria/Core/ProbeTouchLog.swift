#if DEBUG
import OSLog
import UIKit

/// KRI-1886 probe only (a throwaway branch, never merged). Where each touch landed, measured against where the
/// "Open editor" button was at that moment, so a missed tap shows whether the button moved under it or something else
/// took it. Debug builds with `KRIA_PERF_COUNTERS=1` only. Written to the `perf-counters` element as `probe.*` keys
/// (window points, uptime ms on the main-thread stall probe's clock) and to the `probe-touch` log category.
@MainActor enum ProbeTouchLog {
    private static let log = Logger(subsystem: "com.kria.app", category: "probe-touch")
    private static var installed = false
    private static var button = CGRect.null
    private static var previousButton = CGRect.null
    private static var buttonMovedAt = 0
    private static var buttonMoves = 0
    private static var touches = 0

    private static var nowMs: Int { Int(DispatchTime.now().uptimeNanoseconds / 1_000_000) }

    static func install() {
        guard !installed, PerfFixture.countersProbe,
              let original = class_getInstanceMethod(UIApplication.self, #selector(UIApplication.sendEvent(_:))),
              let probe = class_getInstanceMethod(UIApplication.self, #selector(UIApplication.kriaProbeSendEvent(_:)))
        else { return }
        installed = true
        method_exchangeImplementations(original, probe)
    }

    /// The Open editor button's frame in window points, each time its geometry changes.
    static func buttonFrame(_ frame: CGRect) {
        guard frame != button else { return }
        previousButton = button
        button = frame
        buttonMovedAt = nowMs
        buttonMoves += 1
        PerfCounters.shared.set("probe.button.moves", buttonMoves)
        PerfCounters.shared.set("probe.button.lastMoveAt", buttonMovedAt)
        log.log("button \(describe(frame), privacy: .public) move \(buttonMoves) at \(buttonMovedAt)")
    }

    static func record(_ event: UIEvent) {
        guard event.type == .touches, let all = event.allTouches else { return }
        for touch in all {
            let phase: String
            switch touch.phase {
            case .began: touches += 1; phase = "down"
            case .ended: phase = "up"
            case .cancelled: phase = "cancel"
            default: continue
            }
            write(touch, key: "probe.t\(touches).\(phase)")
        }
    }

    private static func write(_ touch: UITouch, key: String) {
        let point = touch.location(in: nil)
        let now = nowMs
        let counters = PerfCounters.shared
        counters.set("\(key).at", now)
        counters.set("\(key).x", Int(point.x.rounded()))
        counters.set("\(key).y", Int(point.y.rounded()))
        counters.set("\(key).inside", button.contains(point) ? 1 : 0)
        if !button.isNull {
            counters.set("\(key).button.minX", Int(button.minX.rounded()))
            counters.set("\(key).button.minY", Int(button.minY.rounded()))
            counters.set("\(key).button.maxX", Int(button.maxX.rounded()))
            counters.set("\(key).button.maxY", Int(button.maxY.rounded()))
            counters.set("\(key).button.movedMsAgo", now - buttonMovedAt)
            counters.set("\(key).button.moves", buttonMoves)
        }
        if !previousButton.isNull { counters.set("\(key).prevButton.minY", Int(previousButton.minY.rounded())) }
        let view = touch.view
        let viewName = view.map { String(String(describing: type(of: $0)).prefix(60)) } ?? "none"
        counters.set("\(key).view \(viewName.replacingOccurrences(of: "=", with: "_"))", 1)
        let scroll = view.flatMap { sequence(first: $0, next: { $0.superview }).first { $0 is UIScrollView } } as? UIScrollView
        if let scroll {
            counters.set("\(key).scroll.offsetY", Int(scroll.contentOffset.y.rounded()))
            counters.set("\(key).scroll.moving", (scroll.isDecelerating || scroll.isDragging) ? 1 : 0)
        }
        log.log("""
            \(key, privacy: .public) at \(now) point \(Int(point.x)),\(Int(point.y)) inside \(button.contains(point)) \
            button \(describe(button), privacy: .public) moved \(now - buttonMovedAt) ms ago \
            view \(viewName, privacy: .public) scrollY \(scroll.map { Int($0.contentOffset.y) } ?? -1)
            """)
    }

    private static func describe(_ rect: CGRect) -> String {
        rect.isNull ? "none" : "\(Int(rect.minX)),\(Int(rect.minY)) \(Int(rect.width))x\(Int(rect.height))"
    }
}

extension UIApplication {
    /// Swapped with `sendEvent(_:)` by `ProbeTouchLog.install()`: this name then runs the original.
    @objc func kriaProbeSendEvent(_ event: UIEvent) {
        ProbeTouchLog.record(event)
        kriaProbeSendEvent(event)
    }
}
#endif
