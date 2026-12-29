#if DEBUG
import Foundation

/// The offline server's picture change (`KRIA_CHAT_VISUAL_ASK=1`), with the answers and rules of `routes/visual_asks.py`:
/// the price must be the one shown, one clip per ask, placed by the first read after it is finished.
/// `KRIA_CHAT_VISUAL_ASK_PRICE=1`: the price changes once, as she taps. `KRIA_CHAT_VISUAL_ASK_REQUEST`: her words.
enum VisualAskUITestFixture {
    private static var environment: [String: String] { ProcessInfo.processInfo.environment }
    static var isEnabled: Bool { environment["KRIA_CHAT_VISUAL_ASK"] == "1" }
    static let askID = "5b0f6f0e-7c1a-4d43-9b2e-8f2f6f1a7c11"

    static func offerIfVideoReady(thread: inout [String: Any], itemID: String) -> [String: Any]? {
        guard isEnabled, thread["visual_ask_fixture"] == nil, (thread["job"] as? [String: Any])?["status"] as? String == "ready" else { return nil }
        thread["visual_ask_fixture"] = ["state": "offered", "price": "0.60", "polls": 0]
        return ["v": 1, "item_id": itemID, "ask_id": askID]
    }

    static func respond(method: String, path: [String], body sent: [String: Any], features: String?, ask: inout [String: Any]) -> (Int, Any) {
        func refuse(_ code: String, _ message: String) -> (Int, Any) { (409, ["detail": ["code": code, "message": message]]) }
        guard (features ?? "").split(separator: ",").contains("clipEdits") else { return (426, ["detail": "Update Kria to continue"]) }
        guard path.first == askID else { return (404, ["detail": ["code": "ask_not_found", "message": "This request is no longer here."]]) }
        let state = ask["state"] as? String ?? "offered"
        switch (method, path.dropFirst().first) {
        case ("POST", "make"?):
            if environment["KRIA_CHAT_VISUAL_ASK_PRICE"] == "1", ask["price"] as? String == "0.60" { ask["price"] = "0.80" }
            guard sent["estimate_usd"] as? String == ask["price"] as? String else {
                return refuse("ask_changed", "The clip or the price has changed. Check it and tap again.")
            }
            if state == "offered" { ask["state"] = "making" }
        case ("POST", "place"?): if state == "removed" { ask["state"] = "placed" }
        case ("DELETE", nil): if state == "placed" { ask["state"] = "removed" }
        case ("GET", nil):
            if state == "making" {
                let polls = (ask["polls"] as? Int ?? 0) + 1
                ask["polls"] = polls
                if polls >= 2 { ask["state"] = "placed" }
            }
        default: return (404, ["detail": "Not Found"])
        }
        return (200, ["ask_id": askID, "kind": "change_clip", "request": environment["KRIA_CHAT_VISUAL_ASK_REQUEST"] ?? "Make it snow in this shot",
                      "start_s": 2.0, "covers_s": 3.0, "seconds": 3, "estimate_usd": ask["price"] ?? "0.60", "state": ask["state"] ?? "offered",
                      "code": NSNull(), "message": NSNull()])
    }
}
#endif
