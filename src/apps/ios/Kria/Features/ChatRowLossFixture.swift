#if DEBUG
import Foundation
import SwiftUI

/// KRI-1846: takes the chat's rows away on purpose, for the tests of the safety net. The white chat of TestFlight 2277
/// was never reproduced, so this stands in for its result (a chat with rows and a content height that paints nothing),
/// not for its cause.
///
/// | Variable | Effect |
/// |---|---|
/// | `KRIA_CHAT_LOSE_ROWS=gone`    | on the test's Darwin notification the lazy list paints no row, and none counts as on screen |
/// | `KRIA_CHAT_LOSE_ROWS=counted` | the same, but a row still counts as on screen |
/// | `KRIA_CHAT_LOSE_ROWS=uncounted` | the other way round: a row is painted, and none counts as on screen |
/// | `KRIA_CHAT_LOSE_ROWS=always`  | like `gone`, and the list built again paints nothing either |
/// | `KRIA_CHAT_REBUILT=1`         | every chat starts with the list the safety net builds |
@MainActor @Observable final class ChatRowLossFixture {
    enum Mode: String { case gone, counted, uncounted, always }

    static let notification = "com.kria.app.test.lose-chat-rows"
    static let startsRebuilt = ProcessInfo.processInfo.environment["KRIA_CHAT_REBUILT"] == "1"
    static let shared = ChatRowLossFixture()

    /// The rows are gone now.
    var mode: Mode?

    private init() {
        guard let wanted = ProcessInfo.processInfo.environment["KRIA_CHAT_LOSE_ROWS"], Mode(rawValue: wanted) != nil else { return }
        CFNotificationCenterAddObserver(CFNotificationCenterGetDarwinNotifyCenter(), nil, { _, _, _, _, _ in
            Task { @MainActor in
                PerfCounters.shared.increment("chat.rowsLost")
                ChatRowLossFixture.shared.mode = ProcessInfo.processInfo.environment["KRIA_CHAT_LOSE_ROWS"].flatMap(Mode.init)
            }
        }, Self.notification as CFString, nil, .deliverImmediately)
    }

    func losesRows(isRebuilt: Bool) -> Bool { mode == .always || (mode != nil && !isRebuilt) }
}

/// What a chat without its rows leaves: room, and nothing in it.
struct ChatLostRows: View {
    let height: CGFloat
    let mode: ChatRowLossFixture.Mode?

    var body: some View {
        switch mode {
        case .counted: Color.clear.frame(height: height).chatTranscriptRow()
        case .uncounted: Text(verbatim: "Painted, not counted").frame(height: height, alignment: .bottom)
        default: Color.clear.frame(height: height)
        }
    }
}
#endif
