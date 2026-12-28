import SwiftUI
import UIKit

/// KRI-1846: asks UIKit whether anything is painted in the part of the chat a creator can see.
///
/// `ChatVisibleRows` is what SwiftUI believes is on screen. In the white chat of TestFlight 2277 the rows did not exist
/// although their block was scrolled to, so SwiftUI's word alone neither proves a white chat nor rules one out.
@MainActor final class ChatPaintProbe {
    /// The probe has recognised painted rows in this run of the app. Until then its "nothing" may only mean that it does
    /// not know how this iOS draws, and is not believed on its own.
    static var hasSeenPaint = false
    /// A smaller room than this (pt) can lie between two rows.
    private static let smallestRoom: CGFloat = 120
    /// A row that only reaches this far (pt) into the room is not one a creator can read.
    private static let sliver: CGFloat = 8

    fileprivate weak var anchor: UIView?

    /// Whether any layer of the scrolled content shows something in the visible room. nil when it cannot tell or nobody
    /// can see the chat: not in a window, in the background, behind a sheet, hardly any room.
    func paintsSomething() -> Bool? {
        guard let anchor, let scene = anchor.window?.windowScene,
              scene.activationState == .foregroundActive || scene.activationState == .foregroundInactive,
              !isBehindASheet(anchor), let scroll = Self.scrollView(around: anchor) else { return nil }
        let room = scroll.bounds.inset(by: scroll.adjustedContentInset).insetBy(dx: 0, dy: Self.sliver)
        guard room.width > 0, room.height >= Self.smallestRoom else { return nil }
        let paints = scroll.subviews.contains { anchor.isDescendant(of: $0) && Self.paints($0.layer, in: room, of: scroll.layer) }
        if paints { Self.hasSeenPaint = true }
        return paints
    }

    /// The answer for the log. `unproven`: nothing found, by a probe that has never found anything.
    var word: String {
        switch paintsSomething() {
        case true?: "1"
        case false?: Self.hasSeenPaint ? "0" : "unproven"
        case nil: "unknown"
        }
    }

    /// Stops at the first layer that shows something, so a drawn chat costs a few layers and only a white one all of them.
    private static func paints(_ layer: CALayer, in room: CGRect, of scroll: CALayer) -> Bool {
        guard !layer.isHidden, layer.opacity > 0.01 else { return false }
        let isInRoom = layer.convert(layer.bounds, to: scroll).intersects(room)
        if isInRoom, layer.contents != nil || (layer.backgroundColor?.alpha ?? 0) > 0.01 || (layer as? CAShapeLayer)?.path != nil
            || (layer.borderWidth > 0 && (layer.borderColor?.alpha ?? 0) > 0.01) { return true }
        if layer.masksToBounds, !isInRoom { return false }
        return layer.sublayers?.contains { paints($0, in: room, of: scroll) } ?? false
    }

    private static func scrollView(around view: UIView) -> UIScrollView? {
        var ancestor = view.superview
        while let view = ancestor {
            if let scroll = view as? UIScrollView { return scroll }
            ancestor = view.superview
        }
        return nil
    }

    /// Something is presented over the screen the chat is on (a sheet, the editor, an alert). A chat inside a sheet of its
    /// own is on that sheet's screen.
    private func isBehindASheet(_ view: UIView) -> Bool {
        var responder: UIResponder? = view
        while let current = responder {
            if let controller = current as? UIViewController { return controller.presentedViewController != nil }
            responder = current.next
        }
        return false
    }
}

/// An empty view the size of the scrolled content, through which `ChatPaintProbe` finds the scroll view.
struct ChatPaintProbeAnchor: UIViewRepresentable {
    let probe: ChatPaintProbe

    func makeUIView(context: Context) -> Anchor { Anchor(probe: probe) }
    func updateUIView(_ view: Anchor, context: Context) {}

    final class Anchor: UIView {
        private weak var probe: ChatPaintProbe?

        fileprivate init(probe: ChatPaintProbe) {
            self.probe = probe
            super.init(frame: .zero)
            isUserInteractionEnabled = false
        }

        @available(*, unavailable) required init?(coder: NSCoder) { fatalError("not in a nib") }

        /// The one that came on screen last counts. When the scroll view is made anew SwiftUI still updates the old one's
        /// anchor after it has made the new one.
        override func didMoveToWindow() {
            super.didMoveToWindow()
            if window != nil { probe?.anchor = self }
        }
    }
}
