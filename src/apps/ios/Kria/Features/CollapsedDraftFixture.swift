#if DEBUG
import Foundation

/// `KRIA_CHAT_DRAFT_DETAILS=1` (KRI-1845): the draft reply is a collapsed one, a lead with "Details · N" as its last
/// line, the way a Turkish Talking draft arrived on TestFlight 2236. The card and then the live plan land right under
/// that line, which is where it was drawn half cut off.
enum CollapsedDraftFixture {
    static let isEnabled = ProcessInfo.processInfo.environment["KRIA_CHAT_DRAFT_DETAILS"] == "1"

    /// The plan stays on its first step, every section still waiting, so nothing moves while a test measures the line above it.
    static func holdsPlan(at stage: Int) -> Bool { isEnabled && stage >= 1 }

    static let text = "Videoda yapılacak:\n- Altyazılar Türkçe olsun."

    /// Added to the `draft_applied` payload. One Done row and one note line: "Ayrıntılar · 2".
    static var payload: [String: Any] { [
        "reply_lead": "Planın hazır, altyazılar Türkçe olacak.",
        "reply_rows": ["req-captions"],
        "requirement_receipts": [
            ["requirement_id": "req-captions", "status": "met", "verification": "checked", "reason": "Altyazılar Türkçe"],
        ],
        "reply_details": [
            ["kind": "note", "lines": ["Konuşmandaki uzun duraklamaları kısalttım."]],
        ],
    ] }
}
#endif
