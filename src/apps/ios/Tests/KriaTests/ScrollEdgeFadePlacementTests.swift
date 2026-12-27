import SwiftUI
import XCTest
@testable import Kria

/// KRI-1846: where the chat's edge fade is drawn, read from its pixels. With the keyboard up the paper cover behind the
/// composer was drawn 160 to 222 pt too high, over the rows, and left them at 14% of their strength. The numbers
/// (`ScrollEdgeFadeTests`) were right all along; the layout was not, so only a drawn view shows it.
///
/// Failure modes, written before the fix: docs/reviews/kri-1846-cover-over-the-rows.md.
@MainActor
final class ScrollEdgeFadePlacementTests: XCTestCase {
    private var window: UIWindow?
    /// What the modifier told the chat's watch about the cover, newest last.
    private var reported: [CGFloat] = []

    override func tearDown() async throws {
        window?.isHidden = true
        window = nil
        reported = []
        unsetenv("UI_TEST_REDUCE_TRANSPARENCY")
    }

    /// iPhone 14 with the Chat/Editor switch, the waiting bar and the keyboard, as in the TestFlight 2273 recording.
    func testTheCoverStaysBelowTheRowsWithTheKeyboardUp() async throws {
        let screen = Screen(size: CGSize(width: 390, height: 844), header: 149, composer: 424)
        let ink = try await rowStrength(on: screen)
        assertRowsKeepTheirStrength(ink, on: screen)
    }

    func testTheCoverStaysBelowTheRowsInASmallRoom() async throws {
        // Largest text: the composer and a long note leave less room than the header is tall.
        let screen = Screen(size: CGSize(width: 390, height: 844), header: 149, composer: 595)
        let ink = try await rowStrength(on: screen)
        assertRowsKeepTheirStrength(ink, on: screen)
    }

    func testTheCoverStillFillsTheComposerToTheScreenEdge() async throws {
        for composer: CGFloat in [98, 424] {
            let screen = Screen(size: CGSize(width: 390, height: 844), header: 149, composer: composer)
            let ink = try await rowStrength(on: screen)
            for y in stride(from: screen.composerTop + 4, to: screen.size.height - 4, by: 8) {
                guard abs(ink(y) - 0.14) > 0.03 else { continue }
                XCTFail("composer \(composer): behind it, at \(y) pt, the rows are at \(ink(y)), not covered to 0.14")
                break
            }
        }
    }

    func testTheCoverFollowsTheLayoutWhenTheComposerGrowsAndShrinks() async throws {
        let model = ComposerHeight(393)
        let before = Screen(size: CGSize(width: 390, height: 844), header: 149, composer: 393)
        let first = try await rowStrength(on: before, model: model)
        assertRowsKeepTheirStrength(first, on: before)
        // The waiting bar arrives: 31 pt more, before the chat is pinned to its end again.
        model.value = 424
        let after = Screen(size: before.size, header: 149, composer: 424)
        assertRowsKeepTheirStrength(try await redrawnStrength(), on: after)
        // The keyboard goes: paper still sized for it would lie over the rows until the next layout. Every height it
        // was laid out at on the way is in `reported`, also those no picture shows.
        model.value = 98
        let resting = Screen(size: before.size, header: 149, composer: 98)
        assertRowsKeepTheirStrength(try await redrawnStrength(), on: resting)
    }

    func testTheReducedMaskKeepsTheRowsWithTheKeyboardUp() async throws {
        setenv("UI_TEST_REDUCE_TRANSPARENCY", "1", 1)
        let screen = Screen(size: CGSize(width: 390, height: 844), header: 149, composer: 424)
        let ink = try await rowStrength(on: screen)
        assertRowsKeepTheirStrength(ink, on: screen)
        // The top fade runs over the header's whole height, from nothing at the screen's edge to full strength under it.
        XCTAssertLessThan(ink(8), 0.15, "the top fade starts at the screen's top edge")
        XCTAssertEqual(ink(screen.header / 2), 0.5, accuracy: 0.08, "the top fade is centred on the header")
    }

    // MARK: - Drawing it

    private struct Screen {
        let size: CGSize
        let header: CGFloat
        let composer: CGFloat
        var composerTop: CGFloat { size.height - composer }
        /// The rows a creator reads: under the header, down to the 24 pt gradient above the composer.
        var rows: ClosedRange<CGFloat> { (header + 2)...(composerTop - ScrollEdgeFadeMetrics.ChatPaperScrim.height - 2) }
    }

    @Observable final class ComposerHeight {
        var value: CGFloat
        init(_ value: CGFloat) { self.value = value }
    }

    /// Black content, taller than the screen and resting in its middle, so content is hidden past both ends.
    private struct Probe: View {
        let header: CGFloat
        let composer: ComposerHeight
        let onCover: (CGFloat) -> Void

        var body: some View {
            ScrollView {
                Color.black.frame(height: 3_000)
            }
            .kriaScrollEdgeFade(length: ScrollEdgeFadeMetrics.ChatPaperScrim.height, paperBottomScrim: true,
                                onCoverOverRows: onCover)
            .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: header) }
            .safeAreaInset(edge: .bottom, spacing: 0) { Color.clear.frame(height: composer.value) }
            .defaultScrollAnchor(.center, for: .initialOffset)
            .background(Color.white)
        }
    }

    private func rowStrength(on screen: Screen, model: ComposerHeight? = nil) async throws -> (CGFloat) -> Double {
        let host = UIHostingController(rootView: Probe(header: screen.header, composer: model ?? ComposerHeight(screen.composer)) { [weak self] in
            self?.reported.append($0)
        })
        host.safeAreaRegions = []
        // Only a window in the running app's scene is drawn; without one the picture stays empty.
        let scene = try await onScreenScene()
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(origin: .zero, size: screen.size)
        window.windowLevel = .alert
        window.overrideUserInterfaceStyle = .light
        window.rootViewController = host
        window.isHidden = false
        self.window?.isHidden = true
        self.window = window
        return try await redrawnStrength()
    }

    /// The first test of a run can start before the app's scene is on screen. Inactive is enough, and drawn just the same:
    /// on a fresh simulator an earlier test (`BackgroundUploadRetryTests`) brings up the Photos permission prompt, nobody
    /// answers it, and the app stays inactive for the rest of the run.
    private func onScreenScene() async throws -> UIWindowScene {
        var states: [Int] = []
        for _ in 0..<50 {
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            if let shown = scenes.first(where: { [.foregroundActive, .foregroundInactive].contains($0.activationState) }) { return shown }
            states = scenes.map(\.activationState.rawValue)
            try await Task.sleep(for: .milliseconds(100))
        }
        return try XCTUnwrap(nil, "the test host's scene never came on screen, so nothing can be drawn; scene states: \(states)")
    }

    /// How dark the drawn content is at a height: 1 is full strength, 0 is paper.
    private func redrawnStrength() async throws -> (CGFloat) -> Double {
        let window = try XCTUnwrap(window)
        // The scroll view reports its geometry after a layout, and the fade follows on the next one.
        for _ in 0..<10 {
            window.layoutIfNeeded()
            try await Task.sleep(for: .milliseconds(30))
        }
        let size = window.bounds.size
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.preferredRange = .standard
        // White first: a picture nothing was drawn into reads as paper, never as rows at full strength.
        let image = UIGraphicsImageRenderer(size: size, format: format).image { context in
            UIColor.white.setFill()
            context.fill(CGRect(origin: .zero, size: size))
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let cgImage = try XCTUnwrap(image.cgImage)
        let width = Int(size.width), height = Int(size.height)
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        let context = try XCTUnwrap(CGContext(data: &bytes, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(cgImage, in: CGRect(origin: .zero, size: size))
        let attachment = XCTAttachment(image: image)
        attachment.lifetime = .keepAlways
        add(attachment)
        let column = bytes
        return { y in
            let row = min(max(Int(y), 0), height - 1)
            return 1 - Double(column[(row * width + width / 2) * 4]) / 255
        }
    }

    private func assertRowsKeepTheirStrength(_ ink: (CGFloat) -> Double, on screen: Screen, file: StaticString = #filePath, line: UInt = #line) {
        let faint = stride(from: screen.rows.lowerBound, through: screen.rows.upperBound, by: 2).filter { ink($0) < 0.97 }
        XCTAssertNil(faint.first.map { "\($0) pt, strength \(ink($0))" },
                     "\(faint.count * 2) of the rows' \(Int(screen.rows.upperBound - screen.rows.lowerBound)) pt are pale", file: file, line: line)
        XCTAssertEqual(Set(reported), [0], "the cover is measured, and never over the rows", file: file, line: line)
    }
}
