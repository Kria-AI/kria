import AVFoundation
import XCTest
@testable import Kria

/// KRI-1910: the canvas used to hand every rebuilt preview to one `AVPlayerLayer`, whose `isReadyForDisplay` was then
/// still true for the video before it.
///
/// Ways a new video's layer can fail, written before the fix:
/// 1. Its first ready report is the old video's.
/// 2. The old picture goes before the new video has drawn one: a black flash.
/// 3. The old layer stays under the new video for good, or its video does.
/// 4. The same video on a new ticket (an edit taken in place) gets a new layer, or loses its report.
/// 5. KRI-1927: the old picture is still the one to show, and the new video covers it, a second swap drops it, the
///    1.5 s bound takes it away, or it stays once it is no longer the one to show.
@MainActor final class NativeEditorPlayerLayerTests: XCTestCase {
    private let owner = NativeEditorPreviewOwner(projectID: UUID(), lifetime: 1)

    func testEveryVideoReportsFromALayerThatNeverShowedAnotherOne() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let (window, surface) = canvas()
        defer { window.isHidden = true }
        let old = AVPlayer(url: file), new = AVPlayer(url: file)
        for player in [old, new] { player.isMuted = true }
        defer { old.pause(); new.pause() }

        var reports: [Bool] = []
        surface.configure(player: old, ticket: ticket(1)) { reports.append($0); return true }
        old.play()
        let oldShown = await until { !reports.isEmpty }
        XCTAssertTrue(oldShown, "the first video shows")
        XCTAssertEqual(reports, [true])
        let oldLayer = surface.playerLayer
        XCTAssertTrue(oldLayer.isReadyForDisplay)

        // 4: the same video, edited in place.
        surface.configure(player: old, ticket: ticket(2)) { reports.append($0); return true }
        XCTAssertTrue(surface.playerLayer === oldLayer)
        let reportedAgain = await until { reports.count == 2 }
        XCTAssertTrue(reportedAgain)
        XCTAssertEqual(reports, [true, true])

        // 1 and 2: another video takes over.
        reports = []
        surface.configure(player: new, ticket: ticket(3)) { reports.append($0); return true }
        XCTAssertFalse(surface.playerLayer === oldLayer)
        XCTAssertFalse(surface.playerLayer.isReadyForDisplay, "it never showed anything")
        XCTAssertNotNil(oldLayer.superlayer, "the old picture stays under it until then")
        new.play()
        let newShown = await until { !reports.isEmpty }
        XCTAssertTrue(newShown)
        XCTAssertEqual(reports, [true])
        XCTAssertTrue(surface.playerLayer.isReadyForDisplay)

        // 3
        let oldGone = await until { oldLayer.superlayer == nil && oldLayer.player == nil }
        XCTAssertTrue(oldGone)
        XCTAssertEqual(surface.subviews.count, 1)
    }

    func testTheVideoBeforeStaysOnTopThroughASecondSwapUntilItIsNoLongerThePicture() async throws {
        let file = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let (window, surface) = canvas()
        defer { window.isHidden = true }
        let old = AVPlayer(url: file), second = AVPlayer(url: file), third = AVPlayer(url: file)
        var reports: [Bool] = []
        surface.configure(player: old, ticket: ticket(1)) { reports.append($0); return true }
        let oldShown = await until { !reports.isEmpty }
        XCTAssertTrue(oldShown)
        let oldView = try XCTUnwrap(surface.subviews.last)

        surface.configure(player: second, playerBefore: old, ticket: ticket(2)) { reports.append($0); return true }
        let secondLayer = surface.playerLayer
        XCTAssertTrue(surface.subviews.last === oldView, "over the video that has no picture yet")
        let secondReady = await until { reports.count == 2 }
        XCTAssertTrue(secondReady, "the video under it still reports")
        try await Task.sleep(for: .milliseconds(1700))
        XCTAssertTrue(surface.subviews.last === oldView, "neither that report nor the bound takes it away")

        surface.configure(player: third, playerBefore: old, ticket: ticket(3)) { reports.append($0); return true }
        XCTAssertTrue(surface.subviews.last === oldView)
        XCTAssertNil(secondLayer.superlayer, "the one in between never was the picture")
        XCTAssertNil(secondLayer.player)
        XCTAssertEqual(surface.subviews.count, 2)

        surface.configure(player: third, playerBefore: nil, ticket: ticket(3)) { reports.append($0); return true }
        XCTAssertNil(oldView.superview, "at once: its item goes in the same moment")
        XCTAssertTrue(surface.playerLayer.player === third)
        XCTAssertEqual(surface.subviews.count, 1)
    }

    private func canvas() -> (UIWindow, NativeEditorPlayerLayerView) {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 90, height: 160))
        let surface = NativeEditorPlayerLayerView(frame: window.bounds)
        window.rootViewController = UIViewController()
        window.rootViewController?.view.addSubview(surface)
        window.makeKeyAndVisible()
        return (window, surface)
    }

    private func ticket(_ sequence: Int) -> NativeEditorPreviewWork {
        NativeEditorPreviewWork(owner: owner, generation: "layer-test", sequence: sequence)
    }

    private func until(_ condition: @MainActor () -> Bool) async -> Bool {
        for _ in 0..<500 {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(20))
        }
        return condition()
    }
}
