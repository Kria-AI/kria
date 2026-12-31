import AVFoundation
import SwiftUI

/// The pieces every AI visuals screen shares (Figma, "Kria AI visuals redesign"): the picture of a shot, a finished clip,
/// the small labels on them, and the line that says Kria is at work.
struct VisualStill: View {
    let link: String?
    /// Nothing in place of a picture that is not there: another one is behind it.
    var isQuiet = false
    var shown: () -> Void = {}

    var body: some View {
        // The picture fills whatever frame it is given and never asks for more.
        Color.clear.overlay {
            if let link, let url = URL(string: link) {
                CachedPosterImage(url: url, key: "visual-still-\(url.path)") { phase in
                    if let image = phase.image { image.resizable().scaledToFill().onAppear(perform: shown) } else { missing }
                }
            } else { missing }
        }
        .clipped()
        .accessibilityHidden(true)
    }

    @ViewBuilder private var missing: some View {
        // Clear and not nothing: SwiftUI never starts the loading of a picture whose view is empty.
        if isQuiet { Color.clear } else { KriaColor.warningSoft.overlay { Image(systemName: "sparkle").font(.system(size: 20)).foregroundStyle(KriaColor.zinc) } }
    }
}

/// A finished clip, silent and over and over, from the second the change starts. Her own shot shows while she holds it.
struct VisualClip: View {
    let link: String?
    let poster: String?
    let original: String?
    /// The part of the file that goes into the video: a clip can begin a little before the change.
    var start: Double? = nil
    var length: Double? = nil
    var plays = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var player: LoopingPlayer?
    @State private var showsOriginal = false

    var body: some View {
        ZStack {
            VisualStill(link: poster ?? original)
            if plays, let player {
                SongOrderPlayerSurface(player: player.player, gravity: .resizeAspectFill)
                    .onAppear { player.player.play() }
                    .onDisappear { player.player.pause() }
            }
            if showsOriginal { VisualStill(link: original) }
        }
        .clipped()
        .task(id: plays) {
            guard plays, player == nil, !KriaMotion.isReduced(reduceMotion), let link, let url = URL(string: link) else { return }
            let range = await part(of: url)
            guard !Task.isCancelled else { return }
            player = LoopingPlayer(url: url, range: range)
        }
        .overlay(alignment: .bottom) {
            if original != nil {
                VisualTag(text: showsOriginal ? String(localized: "Original") : String(localized: "Hold to see original")).padding(12)
            }
        }
        .contentShape(Rectangle())
        .onLongPressGesture(minimumDuration: 60, maximumDistance: 40, perform: {}, onPressingChanged: { if original != nil { showsOriginal = $0 } })
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(showsOriginal ? String(localized: "Original") : String(localized: "Your new clip"))
        .accessibilityAction(named: Text(showsOriginal ? String(localized: "Show new clip") : String(localized: "Show original"))) {
            if original != nil { showsOriginal.toggle() }
        }
    }

    /// Only what the file really holds. The whole file when it says nothing usable.
    private func part(of url: URL) async -> CMTimeRange {
        let begin = start ?? 0
        guard begin > 0 || length != nil, let whole = try? await AVURLAsset(url: url).load(.duration).seconds, whole.isFinite else { return .invalid }
        let end = min(whole, length.map { begin + $0 } ?? whole)
        guard end - begin > 0.1 else { return .invalid }
        return CMTimeRange(start: CMTime(seconds: begin, preferredTimescale: 600), end: CMTime(seconds: end, preferredTimescale: 600))
    }
}

/// A small white label on a picture.
struct VisualTag: View {
    let text: String
    var symbol: String? = nil
    var color = KriaColor.ink

    var body: some View {
        HStack(spacing: 6) {
            if let symbol { Image(systemName: symbol).font(.system(size: 11, weight: .bold)).accessibilityHidden(true) }
            Text(text).kriaType(.label)
        }
        .foregroundStyle(color)
        .padding(.horizontal, 10).padding(.vertical, 6)
        .background(KriaColor.paper, in: Capsule())
        .accessibilityElement(children: .combine)
    }
}

/// "Looking through your shots for ideas…", "Making your clip…".
struct VisualWorkLine: View {
    let text: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "sparkle").font(.system(size: 13, weight: .semibold))
                .symbolEffect(.pulse, isActive: !KriaMotion.isReduced(reduceMotion))
                .accessibilityHidden(true)
            Text(text).kriaType(.label).fixedSize(horizontal: false, vertical: true)
        }
        .foregroundStyle(KriaColor.mutedInk)
        .accessibilityElement(children: .combine)
    }
}

enum VisualText {
    /// "Shot 3 · 0:04"
    static func place(_ idea: VisualIdea) -> String { String(localized: "Shot \(idea.shot) · \(SceneCardText.clock(idea.start))") }

    /// "Shot 3 · 0:04 to 0:07"
    static func place(_ ask: VisualAsk) -> String? {
        guard let start = ask.start, let length = ask.length else { return nil }
        let time = CutawayText.time(start, start + length)
        return ask.shot.map { String(localized: "Shot \($0) · \(time)") } ?? time
    }
}

extension View {
    /// The grey card of the AI visuals.
    func visualCard() -> some View {
        padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
    }

    func visualPicture(radius: CGFloat = 18) -> some View { clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous)) }
}
