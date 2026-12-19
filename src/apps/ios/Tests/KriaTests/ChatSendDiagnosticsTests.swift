import XCTest
@testable import Kria

/// KRI-1841 FM12. After one offline failure a creator's phone could not send in any chat, and only the phone's
/// stored send state can say which term holds each chat. The export must name every stored message (chat, phase,
/// id, revision, body) and every chat's uploads, and must never carry the message or the draft.
@MainActor final class ChatSendDiagnosticsTests: XCTestCase {
    private var directory: URL!

    override func setUpWithError() throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("send-diagnostics-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        NativePreviewDiagnostics.directoryOverride = directory
    }

    override func tearDownWithError() throws {
        NativePreviewDiagnostics.directoryOverride = nil
        try? FileManager.default.removeItem(at: directory)
    }

    private static let secretMessage = "Meet me at 5 on Elm Street"
    private static let secretDraft = "my private draft words"

    private func storedState() throws -> (UserDefaults, FakeHeldUploads, unconfirmed: UUID, held: UUID, uploading: UUID) {
        let defaults = ChatSendDispatcherTests.defaults()
        let drafts = ChatDraftStore(defaults: defaults)
        let unconfirmed = UUID(), held = UUID(), uploading = UUID()
        var receipt = ChatSendReceipt(message: Self.secretMessage, clientEventID: "event-offline", expectedRevision: 12,
                                      afterSequence: 30, draft: Self.secretDraft, runtimeVersion: 2)
        receipt.phase = .unconfirmed
        receipt.requestBody = Data(#"{"message":"Meet me at 5 on Elm Street"}"#.utf8)
        try drafts.setSubmission(receipt, for: unconfirmed)
        var waiting = ChatSendReceipt(message: Self.secretMessage, clientEventID: "event-held", expectedRevision: 3,
                                      afterSequence: 4, draft: Self.secretDraft, runtimeVersion: 2)
        waiting.phase = .held
        waiting.awaitedUploadIDs = [UUID(), UUID()]
        waiting.responseContext = .songRange("question-1")
        try drafts.setSubmission(waiting, for: held)
        defaults.set([held.uuidString], forKey: ChatSendDiagnostics.heldIndexKey)
        drafts.setDraft(Self.secretDraft, for: uploading)
        let uploads = FakeHeldUploads()
        uploads.uploadProjectIDs = [uploading]
        uploads.pending = [UUID()]
        return (defaults, uploads, unconfirmed, held, uploading)
    }

    func testExportNamesEveryStoredMessageAndUploadWithoutAnyText() throws {
        let (defaults, uploads, unconfirmed, held, uploading) = try storedState()
        let rows = ChatSendDiagnostics.snapshot(defaults: defaults, uploads: uploads)

        let receipts = Dictionary(uniqueKeysWithValues: rows.filter { $0["kind"] == "receipt" }.map { ($0["thread"]!, $0) })
        XCTAssertEqual(Set(receipts.keys), [unconfirmed.uuidString, held.uuidString])
        let offline = try XCTUnwrap(receipts[unconfirmed.uuidString])
        XCTAssertEqual(offline["phase"], "unconfirmed")
        XCTAssertEqual(offline["event"], "event-offline")
        XCTAssertEqual(offline["revision"], "12")
        XCTAssertEqual(offline["runtime"], "2")
        XCTAssertEqual(offline["body"], "1", "whether the frozen request is stored decides what a retry sends")
        XCTAssertEqual(offline["turn"], "0")
        let waiting = try XCTUnwrap(receipts[held.uuidString])
        XCTAssertEqual(waiting["phase"], "held")
        XCTAssertEqual(waiting["awaited"], "2")
        XCTAssertEqual(waiting["context"], "songRange")
        XCTAssertEqual(waiting["body"], "0")

        XCTAssertEqual(rows.first { $0["kind"] == "held-index" }, ["kind": "held-index", "count": "1", "threads": held.uuidString])
        let uploadRows = rows.filter { $0["kind"] == "uploads" }
        XCTAssertTrue(uploadRows.contains(["kind": "uploads", "thread": uploading.uuidString, "inProgress": "1", "failed": "0"]),
                      "\(uploadRows)")

        let everything = rows.flatMap { Array($0.keys) + Array($0.values) }.joined(separator: " ")
        for words in [Self.secretMessage, Self.secretDraft, "Elm", "private"] {
            XCTAssertFalse(everything.contains(words), "the export carries chat text: \(words)")
        }
    }

    func testOpeningOneChatRecordsOnlyThatChatEvenWithNothingUploading() throws {
        let (defaults, uploads, unconfirmed, _, _) = try storedState()
        uploads.pending = []
        let rows = ChatSendDiagnostics.snapshot(defaults: defaults, uploads: uploads, projectID: unconfirmed)
        XCTAssertEqual(rows.filter { $0["kind"] == "receipt" }.map { $0["thread"] }, [unconfirmed.uuidString])
        XCTAssertEqual(rows.first { $0["kind"] == "held-index" }?["count"], "0")
        XCTAssertEqual(rows.filter { $0["kind"] == "uploads" },
                       [["kind": "uploads", "thread": unconfirmed.uuidString, "inProgress": "0", "failed": "0"]],
                       "an open chat says it has no uploads rather than saying nothing")
    }

    func testAnUnreadableReceiptIsStillListed() throws {
        let defaults = ChatSendDispatcherTests.defaults()
        let chat = UUID()
        defaults.set(Data("not json".utf8), forKey: ChatSendDiagnostics.receiptKeyPrefix + chat.uuidString)
        let rows = ChatSendDiagnostics.snapshot(defaults: defaults, uploads: FakeHeldUploads())
        XCTAssertEqual(rows.first { $0["kind"] == "receipt" }, ["kind": "receipt", "thread": chat.uuidString, "phase": "unreadable"],
                       "a receipt the app cannot decode still disables Send, so the export must show it")
    }

    func testRecordWritesTheRowsToTheDiagnosticsFileWithoutText() throws {
        let (defaults, uploads, unconfirmed, _, _) = try storedState()
        ChatSendDiagnostics.record(reason: "launch", defaults: defaults, uploads: uploads)
        let data = try Data(contentsOf: directory.appendingPathComponent("native-preview-diagnostics.json"))
        let events = try JSONDecoder().decode([[String: String]].self, from: data)
        let receipt = try XCTUnwrap(events.first { $0["kind"] == "receipt" && $0["thread"] == unconfirmed.uuidString })
        XCTAssertEqual(receipt["stage"], "chat-send-state")
        XCTAssertEqual(receipt["reason"], "launch")
        XCTAssertEqual(receipt["phase"], "unconfirmed")
        let text = String(decoding: data, as: UTF8.self)
        XCTAssertFalse(text.contains(Self.secretMessage) || text.contains(Self.secretDraft) || text.contains("Elm"))
    }

    func testOpeningAnEmptyChatWritesNothingToTheDiagnosticsRing() throws {
        let defaults = ChatSendDispatcherTests.defaults()
        ChatSendDiagnostics.record(reason: "chat-open", defaults: defaults, uploads: FakeHeldUploads(), projectID: UUID())
        let file = directory.appendingPathComponent("native-preview-diagnostics.json")
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path),
                       "a chat with nothing stored must not push failures out of the 150-event file")
    }

    // MARK: The composer's disabled-Send line

    func testComposerLineNamesEveryTermWhenSendIsOffWithText() throws {
        let block = ChatSendBlockTerms(thinking: false, receiptPhase: .unconfirmed, footage: false, sending: false, acting: false)
        let line = try XCTUnwrap(ChatSendDiagnostics.composerLine(
            hasText: true, canSendWithoutText: false, isSending: false, blocksSubmission: block.blocks, block: block,
            bareCorrectionStub: false, dictationBusy: false))
        XCTAssertEqual(line, "acting=0 blocks=1 dictation=0 footage=0 isSending=0 receipt=unconfirmed sending=0 stub=0 text=1 thinking=0")
    }

    func testComposerLineIsQuietWhenSendWorksOrTheBoxIsEmpty() {
        XCTAssertNil(ChatSendDiagnostics.composerLine(hasText: true, canSendWithoutText: false, isSending: false,
                                                      blocksSubmission: false, block: ChatSendBlockTerms(),
                                                      bareCorrectionStub: false, dictationBusy: false))
        XCTAssertNil(ChatSendDiagnostics.composerLine(hasText: false, canSendWithoutText: false, isSending: true,
                                                      blocksSubmission: true, block: nil,
                                                      bareCorrectionStub: false, dictationBusy: false),
                     "an empty box is off by design and says nothing about a stuck chat")
        let dictating = ChatSendDiagnostics.composerLine(hasText: true, canSendWithoutText: false, isSending: false,
                                                         blocksSubmission: false, block: nil,
                                                         bareCorrectionStub: false, dictationBusy: true)
        XCTAssertEqual(dictating, "blocks=0 dictation=1 sending=0 stub=0 text=1")
    }

    func testBlockTermsMatchTheWorkspaceRule() {
        XCTAssertFalse(ChatSendBlockTerms().blocks)
        XCTAssertTrue(ChatSendBlockTerms(thinking: true).blocks)
        XCTAssertTrue(ChatSendBlockTerms(receiptPhase: .accepted).blocks)
        XCTAssertTrue(ChatSendBlockTerms(footage: true).blocks)
        XCTAssertFalse(ChatSendBlockTerms(sending: true, acting: true).blocks, "sending reaches the composer on its own")
    }
}
