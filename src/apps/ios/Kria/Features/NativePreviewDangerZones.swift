import SwiftUI

/// Product guidance, not platform guarantees: controls vary with device, app version and post.
/// Fractions belong to the video canvas, never the surrounding editor viewport.
///
/// KRI-1768: Emir's box, drawn over TikTok playback of a 9:16 grid post (iPhone 15, 2026-12-08), checked against
/// Instagram Reels playback of the same post (iPhone 14, same day). Both apps fill the screen's height and crop
/// 4.3% off each side.
/// - Top 15%: TikTok's search bar ends 12.7% down, the Reels header 10.8%.
/// - Bottom 12%: Emir drew 10%, but the Reels name line starts 11.2% up (TikTok's 6.9%).
/// - Left and right 10%: the side crop plus a margin.
/// - From 48% down the right edge steps in to 20%: TikTok's buttons start 51.7% down and 16.5% in from the
///   right, the Reels buttons 63.2% down and 14.3% in.
/// Not measured: long or expanded descriptions, other screen shapes, right-to-left layouts.
enum NativePreviewDangerZones {
    enum Edge: String, CaseIterable { case top, bottom, left, right }
    static let top: CGFloat = 0.15
    static let bottom: CGFloat = 0.12
    static let left: CGFloat = 0.10
    static let right: CGFloat = 0.10
    /// Where the apps' like/comment/share column starts, and how far in from the right it reaches.
    static let buttonColumnTop: CGFloat = 0.48
    static let buttonColumnRight: CGFloat = 0.20

    /// The safe area's bounds. Its lower right corner, `buttonColumn`, is not safe.
    static func safeRect(in canvas: CGSize) -> CGRect {
        let origin = CGPoint(x: canvas.width * left, y: canvas.height * top)
        return CGRect(x: origin.x, y: origin.y,
                      width: canvas.width * (1 - right) - origin.x,
                      height: canvas.height * (1 - bottom) - origin.y)
    }

    /// The part of `safeRect` under the apps' button column.
    static func buttonColumn(in canvas: CGSize) -> CGRect {
        let safe = safeRect(in: canvas)
        let corner = CGPoint(x: canvas.width * (1 - buttonColumnRight), y: canvas.height * buttonColumnTop)
        return CGRect(x: corner.x, y: corner.y, width: safe.maxX - corner.x, height: safe.maxY - corner.y)
    }

    /// The safe area's right edge beside something whose lowest point is `maxY`. Resting on the column is clear.
    static func safeMaxX(reachingDownTo maxY: CGFloat, in canvas: CGSize) -> CGFloat {
        let column = buttonColumn(in: canvas)
        return maxY > column.minY ? column.minX : safeRect(in: canvas).maxX
    }

    /// Where the guide's message goes: inside the safe lines, on the half away from the dragged object, so it hides
    /// neither (KRI-1953). The upper half ends where the button column starts; the lower half stays beside it.
    static func messageArea(awayFrom objectMidY: CGFloat, in canvas: CGSize) -> (rect: CGRect, isTop: Bool) {
        let safe = safeRect(in: canvas).insetBy(dx: messageMargin, dy: messageMargin)
        let column = buttonColumn(in: canvas)
        if objectMidY > safe.midY {
            return (CGRect(x: safe.minX, y: safe.minY, width: safe.width, height: column.minY - messageMargin - safe.minY), true)
        }
        return (CGRect(x: safe.minX, y: column.minY + messageMargin, width: column.minX - messageMargin - safe.minX,
                       height: safe.maxY - column.minY - messageMargin), false)
    }
    private static let messageMargin: CGFloat = 6

    static func overlaps(frame: CGRect, rotation: Double, canvas: CGSize) -> Set<Edge> {
        guard canvas.width > 0, canvas.height > 0 else { return [] }
        let angle = rotation * .pi / 180
        let cosine = CGFloat(abs(cos(angle)))
        let sine = CGFloat(abs(sin(angle)))
        let halfWidth = (cosine * frame.width + sine * frame.height) / 2
        let halfHeight = (sine * frame.width + cosine * frame.height) / 2
        let safe = safeRect(in: canvas)
        var edges = Set<Edge>()
        if frame.midX - halfWidth < safe.minX { edges.insert(.left) }
        if frame.midX + halfWidth > safeMaxX(reachingDownTo: frame.midY + halfHeight, in: canvas) { edges.insert(.right) }
        if frame.midY - halfHeight < safe.minY { edges.insert(.top) }
        if frame.midY + halfHeight > safe.maxY { edges.insert(.bottom) }
        return edges
    }
}

/// Pin the media footprint before the first mutation. Asynchronous preview
/// rebuilds must not make the advisory lag a finger or apply a transform twice.
struct NativePreviewFootprint {
    var rect: CGRect
    var rotation: Double

    init(frame: CGRect, rotation: Double, canvas: CGSize) {
        rect = CGRect(x: frame.minX / max(1, canvas.width), y: frame.minY / max(1, canvas.height),
                      width: frame.width / max(1, canvas.width), height: frame.height / max(1, canvas.height))
        self.rotation = rotation
    }

    func frame(in canvas: CGSize) -> CGRect {
        CGRect(x: rect.minX * canvas.width, y: rect.minY * canvas.height,
               width: rect.width * canvas.width, height: rect.height * canvas.height)
    }

    func transformed(scale: CGFloat, rotation delta: Double, translation: CGPoint) -> Self {
        var result = self
        result.rect = CGRect(x: rect.midX + translation.x - rect.width * scale / 2,
                             y: rect.midY + translation.y - rect.height * scale / 2,
                             width: rect.width * scale, height: rect.height * scale)
        result.rotation += delta
        return result
    }
}

struct NativePreviewDangerGuide: View {
    let canvas: CGSize
    let edges: Set<NativePreviewDangerZones.Edge>
    /// The dragged object's centre, in canvas points: the message keeps to the other half.
    let objectMidY: CGFloat
    /// The edges were tested against the speaker's face, not the whole box (speaker frame, SF9).
    var followsFace = false

    private var message: String {
        if edges.isEmpty { return String(localized: "Reels & TikTok guide · approximate") }
        return followsFace ? String(localized: "Your face may be covered on Reels or TikTok") : String(localized: "May be covered on Reels or TikTok")
    }

    var body: some View {
        let safe = NativePreviewDangerZones.safeRect(in: canvas)
        let column = NativePreviewDangerZones.buttonColumn(in: canvas)
        let area = NativePreviewDangerZones.messageArea(awayFrom: objectMidY, in: canvas)
        ZStack(alignment: .topLeading) {
            band(.top, rect: CGRect(x: 0, y: 0, width: canvas.width, height: safe.minY))
            band(.bottom, rect: CGRect(x: 0, y: safe.maxY, width: canvas.width, height: canvas.height - safe.maxY))
            band(.left, rect: CGRect(x: 0, y: safe.minY, width: safe.minX, height: safe.height))
            band(.right, rect: CGRect(x: safe.maxX, y: safe.minY, width: canvas.width - safe.maxX, height: safe.height))
            band(.right, rect: column)
            Path { path in
                path.addLines([CGPoint(x: safe.minX, y: safe.minY), CGPoint(x: safe.maxX, y: safe.minY),
                               CGPoint(x: safe.maxX, y: column.minY), CGPoint(x: column.minX, y: column.minY),
                               CGPoint(x: column.minX, y: safe.maxY), CGPoint(x: safe.minX, y: safe.maxY)])
                path.closeSubpath()
            }
            .stroke(.white.opacity(0.65), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
            .frame(width: canvas.width, height: canvas.height)
        }
        .frame(width: canvas.width, height: canvas.height, alignment: .topLeading)
        .overlay(alignment: .topLeading) {
            // The icon runs with the text and the text may shrink: with a panel open the preview is only about 130 pt wide.
            // Joined, not interpolated: "\(icon) \(message)" would be a string of its own to translate.
            (Text(Image(systemName: edges.isEmpty ? "info.circle" : "exclamationmark.triangle.fill")) + Text(verbatim: " " + message))
                .font(KriaFont.body(11).weight(.medium))
                .foregroundStyle(.white)
                .multilineTextAlignment(.center)
                .lineLimit(3)
                .minimumScaleFactor(0.6)
                .padding(5)
                .background(.black.opacity(0.78), in: RoundedRectangle(cornerRadius: 6))
                .frame(width: area.rect.width, height: area.rect.height, alignment: area.isTop ? .top : .bottom)
                .offset(x: area.rect.minX, y: area.rect.minY)
        }
        .allowsHitTesting(false)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(message)
        .accessibilityIdentifier("native-editor-danger-guide")
    }

    private func band(_ edge: NativePreviewDangerZones.Edge, rect: CGRect) -> some View {
        Rectangle()
            .fill(edges.contains(edge) ? Color.orange.opacity(0.32) : Color.white.opacity(0.10))
            .frame(width: rect.width, height: rect.height)
            .offset(x: rect.minX, y: rect.minY)
    }
}
