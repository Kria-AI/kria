import XCTest
@testable import Kria

@MainActor final class IntakeWakeTests: XCTestCase {
    private func elapsed(_ block: () async -> Void) async -> Duration {
        let start = ContinuousClock.now
        await block()
        return start.duration(to: .now)
    }

    func testASignalSentBeforeWaitingMakesTheNextWaitReturnAtOnce() async {
        let wake = IntakeWake()
        wake.signal()
        let took = await elapsed { await wake.wait(timeout: .seconds(5)) }
        XCTAssertLessThan(took, .milliseconds(200))
        let second = await elapsed { await wake.wait(timeout: .milliseconds(80)) }
        XCTAssertGreaterThanOrEqual(second, .milliseconds(70), "one signal wakes one wait, it is not remembered twice")
    }

    func testASignalWhileWaitingWakesBeforeTheTimeout() async {
        let wake = IntakeWake()
        // This actor can run the signal task only after the current wait yields.
        Task { @MainActor in wake.signal() }
        let took = await elapsed { await wake.wait(timeout: .seconds(5)) }
        XCTAssertLessThan(took, .seconds(1))
    }

    func testWithNoSignalTheTimeoutIsTheSafetyNet() async {
        let wake = IntakeWake()
        let took = await elapsed { await wake.wait(timeout: .milliseconds(60)) }
        XCTAssertGreaterThanOrEqual(took, .milliseconds(50))
        XCTAssertLessThan(took, .seconds(2))
    }

    func testCancellingTheWaitingTaskEndsTheWait() async {
        let wake = IntakeWake()
        // Hand off on the same actor. The test resumes once the waiter has suspended,
        // so cancellation cannot pass by taking the already-cancelled entry path.
        let (started, ready) = AsyncStream<Void>.makeStream()
        let waiting = Task { @MainActor in
            ready.yield(())
            ready.finish()
            await wake.wait(timeout: .seconds(30))
        }
        for await _ in started { break }
        waiting.cancel()
        let took = await elapsed { await waiting.value }
        XCTAssertLessThan(took, .seconds(2))
    }
}
