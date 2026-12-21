import XCTest
@testable import Kria

/// KRI-1895: while a timeline drag is moving, the preview's renders go before thumbnail decodes. Failure modes written
/// down before the change:
/// - A release that never arrives (a cancelled gesture, a closed editor) holds the decoder for good.
/// - Tiles on screen never load during a long drag.
/// - Tiles off screen (nearby, the prefetch plan) keep decoding during the drag and slow the preview's frames.
/// - A finger resting mid-drag still holds the decoder although the preview has nothing left to render.
/// - A decode let through during the drag is followed at once by the next one, so the decoder runs flat out again.
/// - A new drag inherits the last drag's state and lets its first decodes through at once.
/// The clock is passed in, so every case is decided by the rule and not by how fast the machine runs.
final class TimelineThumbnailDragGateTests: XCTestCase {
    private typealias Gate = TimelineThumbnailDragGate
    private let start = ContinuousClock.now

    private func at(_ milliseconds: Int) -> ContinuousClock.Instant { start + .milliseconds(milliseconds) }

    func testWithoutADragEveryTileDecodes() {
        let gate = Gate()
        for urgency in [KriaSourceFilmstripLoader.Urgency.visible, .nearby, .idle] {
            XCTAssertTrue(gate.mayDecode(urgency, at: at(0)), "\(urgency) without a drag")
        }
        XCTAssertFalse(gate.isHeld(at: at(0)))
    }

    func testAMovingDragHoldsTilesOffScreenAndPacesTilesOnScreen() {
        var gate = Gate()
        var now = 0
        // Finger samples every 16 ms, as a drag sends them.
        func move(until end: Int) { while now <= end { gate.moved(at: at(now)); now += 16 } }
        move(until: 400)
        XCTAssertTrue(gate.isHeld(at: at(now)))
        XCTAssertFalse(gate.mayDecode(.nearby, at: at(now)), "A tile just off screen waits for the drag")
        XCTAssertFalse(gate.mayDecode(.idle, at: at(now)), "The prefetch plan waits for the drag")
        XCTAssertFalse(gate.mayDecode(.visible, at: at(now)), "A tile on screen waits its turn early in a drag")

        let spacing = Int(Gate.visibleSpacing / .milliseconds(1))
        move(until: spacing + 16)
        XCTAssertTrue(gate.mayDecode(.visible, at: at(now)), "A long drag still loads a tile on screen now and then")
        XCTAssertFalse(gate.mayDecode(.nearby, at: at(now)))

        // That decode ends; the next tile on screen waits another spacing from its end.
        gate.finishedDecode(at: at(now))
        let ended = now
        move(until: ended + spacing - 32)
        XCTAssertFalse(gate.mayDecode(.visible, at: at(now)), "Decodes during a drag do not run back to back")
        move(until: ended + spacing + 16)
        XCTAssertTrue(gate.mayDecode(.visible, at: at(now)))
    }

    func testReleaseLetsEveryTileDecodeAtOnce() {
        var gate = Gate()
        gate.moved(at: at(0))
        gate.moved(at: at(16))
        gate.released()
        XCTAssertFalse(gate.isHeld(at: at(17)))
        for urgency in [KriaSourceFilmstripLoader.Urgency.visible, .nearby, .idle] {
            XCTAssertTrue(gate.mayDecode(urgency, at: at(17)), "\(urgency) after release")
        }
    }

    func testAMissedReleaseOrAFingerAtRestStopsHoldingOnItsOwn() {
        var gate = Gate()
        gate.moved(at: at(0))
        let rest = Int(Gate.restGap / .milliseconds(1))
        XCTAssertTrue(gate.isHeld(at: at(rest - 1)))
        XCTAssertFalse(gate.mayDecode(.idle, at: at(rest - 1)))
        XCTAssertFalse(gate.isHeld(at: at(rest)), "No finger sample for the rest gap ends the hold")
        for urgency in [KriaSourceFilmstripLoader.Urgency.visible, .nearby, .idle] {
            XCTAssertTrue(gate.mayDecode(urgency, at: at(rest)), "\(urgency) once the finger rests")
        }
    }

    func testANewDragStartsItsOwnHold() {
        var gate = Gate()
        let spacing = Int(Gate.visibleSpacing / .milliseconds(1))
        // A first drag long enough to let a tile on screen through, then released.
        var now = 0
        while now <= spacing + 16 { gate.moved(at: at(now)); now += 16 }
        XCTAssertTrue(gate.mayDecode(.visible, at: at(now)))
        gate.released()
        // A later drag: its tiles on screen wait a spacing from its own start, not from the first drag's.
        let second = now + 5_000
        gate.moved(at: at(second))
        XCTAssertFalse(gate.mayDecode(.visible, at: at(second + 16)))
        // The same after a hold that lapsed without a release.
        var lapsed = Gate()
        lapsed.moved(at: at(0))
        lapsed.moved(at: at(10_000))
        XCTAssertFalse(lapsed.mayDecode(.visible, at: at(10_016)), "A drag after a rest begins a new hold")
    }
}
