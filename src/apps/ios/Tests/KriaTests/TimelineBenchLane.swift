import SwiftUI
import UIKit
import XCTest
@testable import Kria

/// KRI-1788: one footage lane of the editor timeline, hosted in a real window. It mounts clip artwork the way the
/// filmstrip lane does (the playhead stays at the centre and the content moves under it) and renders the production
/// `NativeTimelineArtwork` tiles and the lane's `NativeTimelineTilePrefetch`, so a snapshot shows exactly which visible
/// tiles are still blank.
@MainActor
final class TimelineBenchLaneModel: ObservableObject {
    @Published var time: Double = 0
}

struct TimelineBenchClip: Hashable {
    let start: Double
    let end: Double
    let window: TimelineSourceWindow
}

struct TimelineBenchLane: View {
    static let blank = UIColor(red: 1, green: 0, blue: 1, alpha: 1)

    @ObservedObject var model: TimelineBenchLaneModel
    let clips: [TimelineBenchClip]
    let geometry: TimelineBenchGeometry

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color(uiColor: Self.blank)
            NativeTimelineTilePrefetch(strips: clips.map { clip in
                .init(pictures: [clip.window], start: clip.start, width: CGFloat(clip.end - clip.start) * geometry.pixelsPerSecond,
                      height: geometry.height)
            }, pixelsPerSecond: geometry.pixelsPerSecond, playhead: model.time)
            ForEach(geometry.mountedClips(clips, time: model.time), id: \.self) { index in
                let clip = clips[index]
                let frame = geometry.frame(clip, time: model.time)
                NativeTimelineArtwork(pictures: [clip.window], sounds: [], start: clip.start,
                    pixelsPerSecond: geometry.pixelsPerSecond,
                    visible: CGRect(x: -frame.minX, y: 0, width: geometry.width, height: geometry.height))
                    .frame(width: frame.width, height: frame.height)
                    .position(x: frame.midX, y: frame.midY)
            }
        }
        .frame(width: geometry.width, height: geometry.height)
        .clipped()
    }
}

struct TimelineBenchGeometry {
    var width: CGFloat = 393
    var height: CGFloat = 44
    /// The editor's zoom 1: six seconds across the viewport.
    var pixelsPerSecond: CGFloat { width / 6 }
    var playheadX: CGFloat { width / 2 }

    func frame(_ clip: TimelineBenchClip, time: Double) -> CGRect {
        CGRect(x: playheadX + CGFloat(clip.start - time) * pixelsPerSecond, y: 0,
               width: CGFloat(clip.end - clip.start) * pixelsPerSecond, height: height)
    }

    /// The same rule the footage lane applies before it mounts a clip's artwork.
    func mountedClips(_ clips: [TimelineBenchClip], time: Double) -> [Int] {
        let margin = NativeTimelineArtwork.prefetchMargin(viewportWidth: width)
        return clips.indices.filter { index in
            let frame = frame(clips[index], time: time)
            return frame.maxX >= -margin && frame.minX <= width + margin
        }
    }

    /// Tile rectangles exactly as `NativeTimelineArtwork` lays them out, limited to those whose centre is on screen.
    func visibleTiles(_ clips: [TimelineBenchClip], time: Double) -> [(key: TileKey, center: CGPoint)] {
        var result: [(TileKey, CGPoint)] = []
        for (index, clip) in clips.enumerated() {
            let frame = frame(clip, time: time)
            let count = max(1, Int((frame.width / height).rounded(.up)))
            let tileWidth = frame.width / CGFloat(count)
            for tile in 0..<count {
                let x = frame.minX + (CGFloat(tile) + 0.5) * tileWidth
                if x >= 1, x <= width - 1 { result.append((TileKey(clip: index, tile: tile), CGPoint(x: x, y: height / 2))) }
            }
        }
        return result
    }

    struct TileKey: Hashable { let clip: Int; let tile: Int }

    /// The loader request behind a visible tile, laid out by the production rule.
    func request(_ key: TileKey, clips: [TimelineBenchClip]) -> KriaSourceFilmstripLoader.Sample? {
        let clip = clips[key.clip]
        let size = CGSize(width: CGFloat(clip.end - clip.start) * pixelsPerSecond, height: height)
        return NativeTimelineArtwork.TileRow(clip.window, start: clip.start, pixelsPerSecond: pixelsPerSecond, size: size)
            .map { $0.request(key.tile, of: clip.window, start: clip.start, pixelsPerSecond: pixelsPerSecond) }
    }
}

/// Renders the hosted lane the way the screen will show it after the current update and reports, for every visible
/// tile, whether it still shows the blank lane behind it.
@MainActor
final class TimelineBenchHost {
    let window: UIWindow
    let host: UIHostingController<TimelineBenchLane>

    init(_ lane: TimelineBenchLane) {
        host = UIHostingController(rootView: lane)
        // The lane sits at the window's top edge; without this the status-bar inset pushes it out of the snapshot.
        host.safeAreaRegions = []
        window = UIWindow(frame: CGRect(x: 0, y: 0, width: lane.geometry.width, height: 200))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.frame = CGRect(x: 0, y: 0, width: lane.geometry.width, height: lane.geometry.height)
        host.view.layoutIfNeeded()
    }

    func close() { window.isHidden = true }

    func blankTiles(at points: [CGPoint]) -> [Bool] {
        let bounds = CGRect(x: 0, y: 0, width: host.view.bounds.width, height: host.view.bounds.height)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.preferredRange = .standard
        let image = UIGraphicsImageRenderer(bounds: bounds, format: format).image { _ in
            host.view.drawHierarchy(in: bounds, afterScreenUpdates: true)
        }
        guard let cgImage = image.cgImage else { return points.map { _ in true } }
        let width = Int(bounds.width), height = Int(bounds.height)
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        pixels.withUnsafeMutableBytes { bytes in
            let context = CGContext(data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8,
                bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
            context?.draw(cgImage, in: CGRect(x: 0, y: 0, width: width, height: height))
        }
        return points.map { point in
            let x = min(width - 1, max(0, Int(point.x))), y = min(height - 1, max(0, Int(point.y)))
            let offset = (y * width + x) * 4
            return pixels[offset] > 200 && pixels[offset + 1] < 70 && pixels[offset + 2] > 200
        }
    }
}

/// Percentiles and a printable line for the benchmark logs.
enum TimelineBenchStats {
    static func percentile(_ values: [Double], _ p: Double) -> Double {
        guard !values.isEmpty else { return 0 }
        let sorted = values.sorted()
        let rank = min(sorted.count - 1, max(0, Int((p * Double(sorted.count - 1)).rounded(.up))))
        return sorted[rank]
    }

    static func ms(_ seconds: Double) -> String { String(format: "%.1f", seconds * 1000) }
}
