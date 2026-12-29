import XCTest
@testable import Kria

/// Deliberately not `@MainActor`: its async tests run on a background thread, where a lone `EditorSaveErrorTests`
/// run crashed while making its first client. The two tests are one case, in the order XCTest runs them (by name):
/// the client the first leaves behind is refused in the second, also when this class is the only one that runs.
final class NativeEditorTestRunTests: XCTestCase {
    nonisolated(unsafe) private static var leftover: KriaAPI?
    nonisolated(unsafe) private static var numberOfFirstTest: String?

    override class func tearDown() { (leftover, numberOfFirstTest) = (nil, nil); super.tearDown() }
    override func tearDown() { NativeEditorURLProtocol.handler = nil; super.tearDown() }

    func test1ClientMadeOffTheMainThread() async throws {
        XCTAssertEqual(pthread_main_np(), 0, "This class must reach the helper from a background thread")
        // In the whole suite an earlier test may have made the observer already, which hides a lost principal class.
        XCTAssertTrue(Bundle(for: Self.self).principalClass === NativeEditorTestRunStart.self)
        XCTAssertNotEqual(NativeEditorTestRun.shared.current, "0", "The observer missed the start of this test")
        Self.numberOfFirstTest = NativeEditorTestRun.shared.current
        let signedIn = MobileSession(accessToken: "fixture.e30.sig", refreshToken: "leftover", expiresIn: 3600)
        Self.leftover = NativeEditorTestSupport.api(tokenStore: NativeEditorMemoryTokenStore(signedIn))
    }

    func test2ClientLeftByTheTestBeforeIsRefused() async throws {
        let leftover = try XCTUnwrap(Self.leftover, "Run the whole class: this test needs the one before it")
        XCTAssertNotEqual(NativeEditorTestRun.shared.current, Self.numberOfFirstTest, "The observer missed the start of this test")
        NativeEditorURLProtocol.handler = { _ in XCTFail("The leftover client reached this test"); return (500, Data()) }
        let refusedBefore = NativeEditorTestRun.shared.lateRequests
        _ = try? await leftover.currentUser()
        XCTAssertGreaterThan(NativeEditorTestRun.shared.lateRequests, refusedBefore, "The leftover client did send a request")
    }
}
