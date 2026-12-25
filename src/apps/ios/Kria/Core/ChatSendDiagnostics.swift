import Foundation
import os

/// Why the composer's Send is off, term by term, for the release log (KRI-1841). The workspace's part of
/// `blocksSubmission`; the composer adds its own terms (text, sending, dictation).
struct ChatSendBlockTerms: Equatable {
    var thinking = false
    /// The phase of the chat's one outgoing message, when there is one: any receipt disables Send.
    var receiptPhase: ChatSendReceipt.Phase? = nil
    var footage = false
    /// `isSending` and `isActing`, which the composer only sees together.
    var sending = false
    var acting = false

    var blocks: Bool { thinking || receiptPhase != nil || footage }
}

/// The send state of every chat on this phone, for the diagnostics file and the release log (KRI-1841). A creator
/// reported that no chat could send after one offline failure, and only the phone's stored state can say which
/// term holds each chat. Ids, phases, numbers and flags only: never the message, the draft or anything typed.
enum ChatSendDiagnostics {
    static let receiptKeyPrefix = "kria.chat-submission."
    static let heldIndexKey = "kria.chat-held-sends"
    private static let log = Logger(subsystem: "com.kria.app", category: "creation-action")

    /// One row per stored receipt, one for the held-send index, and one per chat with an upload in progress or
    /// failed. `projectID` limits the rows to that chat (a chat being opened).
    @MainActor static func snapshot(defaults: UserDefaults, uploads: HeldSendUploads,
                                    projectID: UUID? = nil) -> [[String: String]] {
        var rows: [[String: String]] = []
        var threads = Set<UUID>()
        for key in defaults.dictionaryRepresentation().keys.sorted() where key.hasPrefix(receiptKeyPrefix) {
            guard let thread = UUID(uuidString: String(key.dropFirst(receiptKeyPrefix.count))),
                  projectID == nil || projectID == thread else { continue }
            threads.insert(thread)
            var row = ["kind": "receipt", "thread": thread.uuidString]
            guard let data = defaults.data(forKey: key),
                  let receipt = try? JSONDecoder().decode(ChatSendReceipt.self, from: data) else {
                row["phase"] = "unreadable"
                rows.append(row)
                continue
            }
            row["phase"] = receipt.phase.rawValue
            row["event"] = receipt.clientEventID
            row["revision"] = String(receipt.expectedRevision)
            row["after"] = String(receipt.afterSequence)
            row["runtime"] = String(receipt.runtimeVersion)
            row["body"] = receipt.requestBody == nil ? "0" : "1"
            row["turn"] = receipt.turnID == nil ? "0" : "1"
            row["awaited"] = receipt.awaitedUploadIDs.map { String($0.count) } ?? "none"
            row["context"] = receipt.responseContext.map(contextKind) ?? "none"
            rows.append(row)
        }
        let held = (defaults.stringArray(forKey: heldIndexKey) ?? []).compactMap(UUID.init(uuidString:))
            .filter { projectID == nil || $0 == projectID }
        rows.append(["kind": "held-index", "count": String(held.count),
                     "threads": held.map(\.uuidString).sorted().joined(separator: ",")])
        var uploadChats = uploads.uploadProjectIDs.union(threads).union(held)
        if let projectID { uploadChats = uploadChats.intersection([projectID]) }
        for thread in uploadChats.sorted(by: { $0.uuidString < $1.uuidString }) {
            let inProgress = uploads.pendingUploadIDs(projectID: thread).count
            let failed = uploads.failedUploadIDs(projectID: thread).count
            guard inProgress > 0 || failed > 0 || projectID != nil else { continue }
            rows.append(["kind": "uploads", "thread": thread.uuidString,
                         "inProgress": String(inProgress), "failed": String(failed)])
        }
        return rows
    }

    /// Writes `snapshot` to the release log, one line per row, and to the diagnostics file the rows that hold
    /// something: the file is a 150-event ring, and empty rows from every chat open would push failures out of it.
    @MainActor static func record(reason: String, defaults: UserDefaults, uploads: HeldSendUploads, projectID: UUID? = nil) {
        for row in snapshot(defaults: defaults, uploads: uploads, projectID: projectID) {
            var fields = row
            fields["reason"] = reason
            if holdsState(row) { NativePreviewDiagnostics.record("chat-send-state", fields: fields) }
            log.notice("chat-send-state \(line(fields), privacy: .public)")
        }
    }

    private static func holdsState(_ row: [String: String]) -> Bool {
        switch row["kind"] {
        case "receipt": true
        case "held-index": row["count"] != "0"
        case "uploads": row["inProgress"] != "0" || row["failed"] != "0"
        default: false
        }
    }

    /// The composer's terms when Send is off while the box has text, nil otherwise. The line names every term.
    static func composerLine(hasText: Bool, canSendWithoutText: Bool, isSending: Bool, blocksSubmission: Bool,
                             block: ChatSendBlockTerms?, bareCorrectionStub: Bool, dictationBusy: Bool) -> String? {
        let canSend = (hasText || canSendWithoutText) && !isSending && !blocksSubmission && !bareCorrectionStub && !dictationBusy
        guard hasText, !canSend else { return nil }
        func flag(_ value: Bool) -> String { value ? "1" : "0" }
        var fields = ["text": "1", "sending": flag(isSending), "blocks": flag(blocksSubmission),
                      "stub": flag(bareCorrectionStub), "dictation": flag(dictationBusy)]
        if let block {
            fields["thinking"] = flag(block.thinking)
            fields["receipt"] = block.receiptPhase?.rawValue ?? "none"
            fields["footage"] = flag(block.footage)
            fields["isSending"] = flag(block.sending)
            fields["acting"] = flag(block.acting)
        }
        return line(fields)
    }

    static func logComposer(_ line: String) {
        log.notice("composer-send-disabled \(line, privacy: .public)")
    }

    private static func line(_ fields: [String: String]) -> String {
        fields.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
    }

    private static func contextKind(_ context: ChatSendResponseContext) -> String {
        switch context {
        case .songRange: "songRange"
        case .momentOrder: "momentOrder"
        case .protectedRegion: "protectedRegion"
        }
    }
}
