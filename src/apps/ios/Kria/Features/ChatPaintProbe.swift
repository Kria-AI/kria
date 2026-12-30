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

    /// The chat's offset as UIKit has it now. SwiftUI says it a frame later.
    var offset: CGFloat? { anchor.flatMap(Self.scrollView)?.contentOffset.y }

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

    fileprivate static func scrollView(around view: UIView) -> UIScrollView? {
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

/// Where the drawn rows of the chat are, on screen or not, read from UIKit when the safety net asks.
///
/// Not kept up to date by SwiftUI's geometry callbacks: with one on each row the chat was laid out more often within a
/// frame, and there iOS drops reports of `onScrollVisibilityChange` ("tried to update multiple times per frame"). A chat
/// full of rows then counted none.
@MainActor final class ChatRowPlaces {
    struct Place: Equatable {
        /// What `scrollTo` knows the row by.
        let id: String
        /// Which of the row's views: a message and the thoughts under it are two, and the list draws each for itself.
        let part: String
        /// Where that view begins (pt from the top of the room).
        let top: CGFloat
    }

    private let anchors = NSHashTable<ChatRowAnchor.Anchor>.weakObjects()

    /// The first row on screen, by the part of it that is. Below the last one (a card that is no row) the last one.
    var first: Place? {
        let rows = drawn
        let row = rows.filter { $0.bottom > 0 }.min { $0.top < $1.top } ?? rows.max { $0.top < $1.top }
        return row.map { Place(id: $0.id, part: $0.part, top: top(of: $0.id, $0.part) ?? $0.top) }
    }

    /// Where the same part of the same row is now; nil when it is not drawn.
    func top(of place: Place) -> CGFloat? { top(of: place.id, place.part) }

    /// Where the drawn parts of a row end.
    func bottom(of id: String) -> CGFloat? { drawn.lazy.filter { $0.id == id }.map(\.bottom).max() }

    /// A finished video with more than one version is several views under the stage's one mark: the upper one counts.
    private func top(of id: String, _ part: String) -> CGFloat? {
        drawn.lazy.filter { $0.id == id && $0.part == part }.map(\.top).min()
    }

    /// The list is made anew: the old one's rows are nowhere.
    func forgetAll() { anchors.removeAllObjects() }

    fileprivate func add(_ anchor: ChatRowAnchor.Anchor) { anchors.add(anchor) }

    private var drawn: [(id: String, part: String, top: CGFloat, bottom: CGFloat)] {
        anchors.allObjects.compactMap { anchor in
            guard anchor.window != nil, let scroll = ChatPaintProbe.scrollView(around: anchor) else { return nil }
            let frame = anchor.convert(anchor.bounds, to: scroll)
            let room = scroll.bounds.minY + scroll.adjustedContentInset.top
            return (anchor.row, anchor.part, frame.minY - room, frame.maxY - room)
        }
    }
}

extension EnvironmentValues {
    @Entry var chatRowPlaces: ChatRowPlaces?
}

extension View {
    /// Lets the safety net find this row of the transcript again. `id` is the row's id in its `ForEach`. Goes on one view: a
    /// row of several marks each of them, with a `part` of its own. A view without a mark is passed over for the next one.
    /// nil outside a chat.
    func chatRowPlace(_ id: String?, part: String = "") -> some View { modifier(ChatRowPlaceMark(id: id, part: part)) }
}

private struct ChatRowPlaceMark: ViewModifier {
    let id: String?
    let part: String
    @Environment(\.chatRowPlaces) private var places

    func body(content: Content) -> some View {
        content.background { if let id, let places { ChatRowAnchor(row: id, part: part, places: places).accessibilityHidden(true) } }
    }
}

/// An empty view the size of its part of the row.
private struct ChatRowAnchor: UIViewRepresentable {
    let row: String
    let part: String
    let places: ChatRowPlaces

    func makeUIView(context: Context) -> Anchor { Anchor(row: row, part: part, places: places) }
    func updateUIView(_ view: Anchor, context: Context) { (view.row, view.part) = (row, part) }

    final class Anchor: UIView {
        fileprivate(set) var row: String
        fileprivate(set) var part: String
        private weak var places: ChatRowPlaces?

        fileprivate init(row: String, part: String, places: ChatRowPlaces) {
            self.row = row
            self.part = part
            self.places = places
            super.init(frame: .zero)
            isUserInteractionEnabled = false
        }

        @available(*, unavailable) required init?(coder: NSCoder) { fatalError("not in a nib") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            if window != nil { places?.add(self) }
        }
    }
}
