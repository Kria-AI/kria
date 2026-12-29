import SwiftUI

/// The look shared by every selectable media grid (the Photos gallery, saved uploads, and the recent strip):
/// pick-order number (paper on ink) or empty ring top-trailing, video length bottom-trailing, a sky wash
/// and a 2pt sky inset border once chosen.
struct GalleryTileChrome: ViewModifier {
    /// 1-based pick number; nil when not chosen.
    let number: Int?
    /// Seconds, shown as a length badge for videos.
    let duration: TimeInterval?
    /// A tile that is already part of the destination: a checkmark instead of a number, never framed as a pick.
    var isLocked = false

    func body(content: Content) -> some View {
        content
            // Wash sits under the badges so the selected numeral stays paper on ink, not slate.
            .overlay { if number != nil, !isLocked { Rectangle().fill(KriaColor.sky.opacity(0.24)).allowsHitTesting(false) } }
            .overlay(alignment: .bottomTrailing) {
                if let duration {
                    Text(Self.duration(duration))
                        .font(KriaFont.body(11).weight(.semibold)).foregroundStyle(KriaColor.paper)
                        // Badges ride on a small thumbnail: past this size they would cover it.
                        .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                        .padding(.horizontal, 5).padding(.vertical, 2)
                        .background(KriaColor.ink.opacity(0.82), in: Capsule())
                        .overlay(Capsule().stroke(KriaColor.paper.opacity(0.9), lineWidth: 1))
                        .padding(4)
                }
            }
            .overlay(alignment: .topTrailing) {
                Group {
                    if isLocked {
                        Image(systemName: "checkmark")
                            .font(.system(size: 11, weight: .bold)).foregroundStyle(KriaColor.paper)
                            .frame(width: 22, height: 22)
                            .background(KriaColor.mutedInk, in: Circle())
                    } else if let number {
                        Text("\(number)")
                            .font(KriaFont.body(13).weight(.semibold)).foregroundStyle(KriaColor.paper)
                            .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
                            .frame(minWidth: 24, minHeight: 24).padding(.horizontal, 2)
                            .background(KriaColor.ink, in: Capsule())
                    } else {
                        Circle().fill(Color(red: 28 / 255, green: 30 / 255, blue: 27 / 255).opacity(0.42))
                            .overlay(Circle().stroke(KriaColor.paper, lineWidth: 1.5))
                            .frame(width: 22, height: 22)
                    }
                }
                .padding(5)
            }
            .overlay {
                if number != nil, !isLocked {
                    Rectangle().strokeBorder(KriaColor.sky, lineWidth: 2).allowsHitTesting(false)
                }
            }
            .contentShape(Rectangle())
    }

    static func duration(_ seconds: TimeInterval) -> String {
        let total = Int(seconds.rounded())
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}

/// The count / hint bar under a selectable grid.
struct GalleryFooter: View {
    let text: String
    let identifier: String
    var body: some View {
        HStack {
            Text(text)
                .font(KriaFont.body(13)).foregroundStyle(KriaColor.mutedInk)
                .accessibilityIdentifier(identifier)
            Spacer()
        }
        .padding(.horizontal, 16).frame(minHeight: 44)
        .background(.regularMaterial)
    }
}
