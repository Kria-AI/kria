import Combine
import Foundation
import os
import UIKit

/// What can happen to a chat's one outgoing message (`ChatSendReceipt`).
enum ChatSendEvent: CaseIterable, Sendable {
    /// Composer Send while picked clips are still exporting, uploading or attaching.
    case holdForFootage
    /// Any send with nothing to wait for.
    case send
    /// Every awaited clip attached (or was taken out).
    case footageIn
    case footageFailed
    case retryUpload
    case sendWithoutFailed
    case edit
    /// The request left the phone.
    case posted
    case accepted
    /// The server refused it, or it never left: the text goes back to the composer.
    case refused
    /// The transcript shows the message.
    case acknowledged
    case relaunched
}

enum ChatSendStep: Equatable, Sendable { case to(ChatSendReceipt.Phase), cleared }

enum ChatSendMachine {
    /// The phase after `event`, `.cleared` when the receipt goes away, nil when the event is illegal there.
    static func step(from phase: ChatSendReceipt.Phase?, on event: ChatSendEvent) -> ChatSendStep? {
        switch (phase, event) {
        case (nil, .holdForFootage): .to(.held)
        case (nil, .send): .to(.preparing)
        case (.held, .footageIn): .to(.preparing)
        case (.held, .footageFailed), (.blocked, .footageFailed): .to(.blocked)
        case (.blocked, .retryUpload), (.blocked, .sendWithoutFailed): .to(.held)
        case (.blocked, .edit): .cleared
        case (.preparing, .posted), (.unconfirmed, .posted): .to(.unconfirmed)
        case (.preparing, .refused), (.unconfirmed, .refused): .cleared
        case (.unconfirmed, .accepted): .to(.accepted)
        case (.unconfirmed, .acknowledged), (.accepted, .acknowledged): .cleared
        // Nothing reached the server from `preparing`, so a relaunch gives the text back (`restoreSubmission`).
        case (.preparing, .relaunched): .cleared
        case (.some(let phase), .relaunched): .to(phase)
        default: nil
        }
    }
}

extension ChatSendReceipt.Phase {
    var waitsForFootage: Bool { self == .held || self == .blocked }
}

/// The composer's Send rule while footage is on its way. With `holdsForFootage` off it is the rule from before held
/// send: nothing goes until every clip is in (a clip that failed never blocks, KRI-211).
struct ChatSendGate: Equatable {
    let holdsForFootage: Bool
    let awaitedUploads: Int
    let readyMedia: Int

    var blocksForFootage: Bool { awaitedUploads > 0 && !holdsForFootage }
    var holds: Bool { awaitedUploads > 0 && holdsForFootage }
    var canSendWithoutText: Bool { readyMedia > 0 || holds }

    func message(text: String) -> String? {
        guard !blocksForFootage else { return nil }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        return canSendWithoutText ? ChatSubmission.mediaOnlyMessage : nil
    }
}

/// When the phone can reach the server again, for re-sending an unconfirmed message (KRI-1841).
struct ChatSendConnectivity {
    var isOnline: @MainActor () -> Bool
    var onlineChanges: AnyPublisher<Bool, Never>
    var foreground: AnyPublisher<Void, Never>

    @MainActor static var live: ChatSendConnectivity {
        ChatSendConnectivity(
            isOnline: { NetworkReachability.shared.isOnline },
            onlineChanges: NetworkReachability.shared.$isOnline.removeDuplicates().dropFirst().eraseToAnyPublisher(),
            foreground: NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)
                .map { _ in }.eraseToAnyPublisher())
    }
}

/// The clock re-sends back off on; tests move it by hand.
struct ChatSendClock {
    var now: @MainActor () -> Date
    var wait: @MainActor (TimeInterval) async -> Void

    static var live: ChatSendClock { ChatSendClock(now: { Date() }, wait: { try? await Task.sleep(for: .seconds($0)) }) }
}

/// What starts a re-send of an unconfirmed message. A tap or Reconnect goes at once; the rest respect the back-off.
enum ChatSendResendTrigger: String {
    case launch, online, poll, foreground, backoff, retryTap, reconnect
    var isManual: Bool { self == .retryTap || self == .reconnect }
}

enum ChatSendResendOutcome: Equatable {
    case accepted, refused, acknowledged, gaveUp
    /// The POST failed without an answer; it is tried again later.
    case willRetry
    case waitingForConnection, backingOff, alreadySending, nothingToSend

    /// What a Retry tap says when it cannot settle the message now (D5). Nil when the tap did its job.
    var retryNote: String? {
        switch self {
        case .alreadySending: String(localized: "Kria is already retrying your message.")
        case .willRetry, .waitingForConnection, .backingOff:
            String(localized: "Still no answer. Kria will keep retrying when you’re online.")
        default: nil
        }
    }

    /// A tap while the chat is finishing another step.
    static let retryNoteWhileBusy = String(localized: "Kria is finishing another step. Retry again in a moment.")
}

/// What a held message reads from the uploads, keyed by the record id a pick keeps from selection to attach.
@MainActor protocol HeldSendUploads: AnyObject {
    var heldSendChanges: AnyPublisher<Void, Never> { get }
    func pendingUploadIDs(projectID: UUID) -> Set<UUID>
    /// Also true for a preparation saved on disk that this launch has not resumed yet.
    func containsIntake(recordID: UUID) -> Bool
    func failedUploadIDs(projectID: UUID) -> Set<UUID>
    func latestAttachedRevision(projectID: UUID) -> Int?
    func retryUpload(recordID: UUID) async
    func dropFailedUpload(recordID: UUID) async
    func turnAccepted(projectID: UUID)
    /// Every chat with an upload record, one being prepared, a photo selection or a failure (diagnostics only).
    var uploadProjectIDs: Set<UUID> { get }
}

extension BackgroundUploadCoordinator: HeldSendUploads {
    var heldSendChanges: AnyPublisher<Void, Never> {
        Publishers.Merge4($records.map { _ in }, $inFlight.map { _ in }, $photoSelections.map { _ in }, $failures.map { _ in })
            .eraseToAnyPublisher()
    }

    func pendingUploadIDs(projectID: UUID) -> Set<UUID> {
        var ids = Set(Self.inProgressRecords(records).filter { $0.projectID == projectID }.map(\.id))
        ids.formUnion(inFlight.filter { $0.value.projectID == projectID }.keys)
        if let selection = photoSelections[projectID.uuidString] {
            ids.formUnion(selection.entries.values.filter { $0.mediaID == nil }.map(\.recordID))
        }
        return ids
    }

    func failedUploadIDs(projectID: UUID) -> Set<UUID> {
        Set(records.filter { $0.projectID == projectID && $0.uploadFailed == true }.map(\.id))
            .union(failures.filter { $0.projectID == projectID }.map(\.id))
    }

    func latestAttachedRevision(projectID: UUID) -> Int? { attachedThreads[projectID]?.revision }

    func dropFailedUpload(recordID: UUID) async {
        await cancel(recordID: recordID)
        dismissFailure(id: recordID)
    }

    func turnAccepted(projectID: UUID) { clearUnreadableFailures(projectID: projectID) }

    var uploadProjectIDs: Set<UUID> {
        var ids = Set(records.map(\.projectID))
        ids.formUnion(inFlight.values.map(\.projectID))
        ids.formUnion(photoSelections.keys.compactMap(UUID.init(uuidString:)))
        ids.formUnion(failures.map(\.projectID))
        return ids
    }
}

/// The one owner of when a composer message is posted (KRI-1676). A message sent while its footage is still on the way
/// is saved as `held`, posted exactly once when every clip it waits for is in, and `blocked` when one of them fails.
/// It lives on the app model, so a held message posts with its chat off screen and after a relaunch.
@MainActor final class ChatSendDispatcher: ObservableObject {
    /// What the open chat knows better than the dispatcher: its newest revision and the editor state a turn carries.
    struct Context {
        let threadRevision: @MainActor () -> Int
        /// Readies the open editor for the turn as Send does: the editor state the turn can carry, or else the
        /// creator's unsaved changes saved. Throws `HeldSendError.editorUnsaved` when they could not be saved.
        let prepareEditor: @MainActor () async throws -> EditorStateRequest?
        let outcomeContext: @MainActor () -> RequestOutcomeContext?
    }

    enum HeldSendError: Error { case editorUnsaved }

    /// A held post the server refused or never confirmed, for the chat to explain.
    @Published private(set) var problems: [UUID: String] = [:]

    /// A card answer (song range, moments, mark) the server refused on a re-send: the card says why, as Send does.
    struct RefusedAnswer: Equatable {
        let context: ChatSendResponseContext
        let error: APIError

        /// What the answer's card shows for this refusal; nil when the refusal is not the card's to explain.
        enum CardLine: Equatable {
            /// The range was asked about an edit that has moved on (409 stale): the question closes.
            case closeSongRange(String)
            case songRangeProblem(String)
            case momentOrder(String)
            case protectedRegion(String)
        }

        var cardLine: CardLine? {
            if let questionID = context.songRangeQuestionID {
                if error == .conflict, error.conflictCode == SongRangeAnswer.staleConflictCode { return .closeSongRange(questionID) }
                return SongRangeProblem.isInvalid(error) ? .songRangeProblem(questionID) : nil
            }
            if let questionID = context.momentOrderQuestionID {
                return MomentOrderProblem.isAnswerProblem(error) ? .momentOrder(questionID) : nil
            }
            if context.isProtectedRegion, ProtectedRegionProblem.isMarkProblem(error), let questionID = context.protectedRegionQuestionID {
                return .protectedRegion(questionID)
            }
            return nil
        }
    }
    /// KRI-1841 follow-up: before this, Retry on a refused song-range answer reset the card with no reason.
    @Published private(set) var refusedAnswers: [UUID: RefusedAnswer] = [:]

    private let drafts: ChatDraftStore
    private let uploads: HeldSendUploads
    private let api: KriaAPIClient
    private let defaults: UserDefaults
    private static let indexKey = "kria.chat-held-sends"
    private var contexts: [UUID: Context] = [:]
    private var posting: Set<UUID> = []
    private var work: [Task<Void, Never>] = []
    private var subscription: AnyCancellable?
    private var resendSubscriptions: Set<AnyCancellable> = []

    private let connectivity: ChatSendConnectivity
    private let clock: ChatSendClock

    init(drafts: ChatDraftStore, uploads: HeldSendUploads, api: KriaAPIClient, defaults: UserDefaults = .standard,
         connectivity: ChatSendConnectivity? = nil, clock: ChatSendClock = .live) {
        self.drafts = drafts
        self.uploads = uploads
        self.api = api
        self.defaults = defaults
        self.connectivity = connectivity ?? .live
        self.clock = clock
        // `@Published` fires before the value changes; the next main-queue turn reads the new state.
        subscription = uploads.heldSendChanges.receive(on: DispatchQueue.main).sink { [weak self] in self?.reconcile() }
        reconcile()
        observeResendTriggers()
        sweep(.launch)
    }

    func attach(_ context: Context, projectID: UUID) {
        contexts[projectID] = context
        recordSendState(reason: "chat-open", projectID: projectID)
        reconcile()
    }

    /// KRI-1841: the stored send state (all chats, or one) to the diagnostics file and the release log.
    func recordSendState(reason: String, projectID: UUID? = nil) {
        ChatSendDiagnostics.record(reason: reason, defaults: defaults, uploads: uploads, projectID: projectID)
    }

    func detach(projectID: UUID) { contexts[projectID] = nil }

    /// Re-sends every unconfirmed message (or `projectID`'s) that `trigger` may start now (KRI-1841).
    func sweep(_ trigger: ChatSendResendTrigger, projectID: UUID? = nil) {
        for id in projectID.map({ [$0] }) ?? drafts.submissionThreadIDs() where resendRefusal(id, trigger: trigger) == nil {
            work.append(Task { _ = await self.resend(projectID: id, trigger: trigger) })
        }
    }

    /// Posts `projectID`'s unconfirmed message again: the frozen request, same id, so the server answers with the
    /// turn it already has or takes it once. 202 accepts it; a refusal gives the text back; no answer backs off and,
    /// after five failures while online or ten minutes online, gives up (the server is checked first).
    func resend(projectID: UUID, trigger: ChatSendResendTrigger) async -> ChatSendResendOutcome {
        let outcome = await attemptResend(projectID: projectID, trigger: trigger)
        if trigger.isManual || ![.waitingForConnection, .backingOff, .alreadySending, .nothingToSend].contains(outcome) {
            Self.log.notice("chat-resend \(trigger.rawValue, privacy: .public) \(String(describing: outcome), privacy: .public) thread=\(projectID.uuidString, privacy: .public)")
        }
        return outcome
    }

    func takeProblem(projectID: UUID) -> String? { problems.removeValue(forKey: projectID) }

    func takeRefusedAnswer(projectID: UUID) -> RefusedAnswer? { refusedAnswers.removeValue(forKey: projectID) }

    /// Saves `receipt` as held on the uploads now pending for `projectID`. Nothing is posted until they are in.
    @discardableResult
    func hold(_ receipt: ChatSendReceipt, projectID: UUID) throws -> ChatSendReceipt {
        guard case .to(let phase)? = ChatSendMachine.step(from: drafts.submission(for: projectID)?.phase, on: .holdForFootage) else {
            throw ChatSubmissionStorageError.alreadyPending
        }
        var held = receipt
        held.phase = phase
        // A clip that already failed is left out, as Send always did (KRI-211).
        let failedAtSend = uploads.failedUploadIDs(projectID: projectID)
        held.awaitedUploadIDs = uploads.pendingUploadIDs(projectID: projectID)
            .subtracting(failedAtSend).sorted { $0.uuidString < $1.uuidString }
        held.leftOutUploadIDs = failedAtSend.isEmpty ? nil : failedAtSend.sorted { $0.uuidString < $1.uuidString }
        try drafts.setSubmission(held, for: projectID)
        index.insert(projectID)
        reconcile()
        return held
    }

    func retryUpload(projectID: UUID) async {
        guard var receipt = drafts.submission(for: projectID), let awaited = receipt.awaitedUploadIDs,
              case .to(let phase)? = ChatSendMachine.step(from: receipt.phase, on: .retryUpload) else { return }
        let failed = Set(awaited).intersection(uploads.failedUploadIDs(projectID: projectID))
        for id in failed { await uploads.retryUpload(recordID: id) }
        // A clip that never reached a reservation retries as a new pick with a new record id.
        receipt.awaitedUploadIDs = Array(Set(awaited).union(uploads.pendingUploadIDs(projectID: projectID)))
            .sorted { $0.uuidString < $1.uuidString }
        receipt.phase = phase
        receipt.blockedUploadIDs = nil
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return }
        try? drafts.setSubmission(receipt, for: projectID)
        reconcile()
    }

    func sendWithoutFailed(projectID: UUID) async {
        guard var receipt = drafts.submission(for: projectID), let awaited = receipt.awaitedUploadIDs,
              case .to(let phase)? = ChatSendMachine.step(from: receipt.phase, on: .sendWithoutFailed) else { return }
        let failed = Set(awaited).intersection(uploads.failedUploadIDs(projectID: projectID))
        for id in failed { await uploads.dropFailedUpload(recordID: id) }
        receipt.awaitedUploadIDs = awaited.filter { !failed.contains($0) }
        receipt.phase = phase
        receipt.blockedUploadIDs = nil
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return }
        try? drafts.setSubmission(receipt, for: projectID)
        reconcile()
    }

    /// Takes a blocked message back into the composer. Returns the restored draft.
    func edit(projectID: UUID) -> String? {
        guard let receipt = drafts.submission(for: projectID),
              ChatSendMachine.step(from: receipt.phase, on: .edit) == .cleared else { return nil }
        index.remove(projectID)
        return drafts.recoverSubmission(clientEventID: receipt.clientEventID, for: projectID)
    }

    /// Waits for every release this dispatcher has started. Tests use it in place of polling.
    func settle() async {
        for _ in 0..<3 { await Task.yield() }
        while !work.isEmpty {
            let running = work
            work.removeAll()
            for task in running { await task.value }
            for _ in 0..<3 { await Task.yield() }
        }
    }

    // MARK: Re-sending an unconfirmed message (KRI-1841)

    static let backoff: [TimeInterval] = [2, 5, 15, 30, 60]
    static let attemptsBeforeGivingUp = 5
    static let onlineWaitBeforeGivingUp: TimeInterval = 600
    private static let log = Logger(subsystem: "com.kria.app", category: "creation-action")

    /// Attempts that failed with no answer while the phone said it was online. Kept for this launch only.
    private struct ResendState {
        var failures = 0
        var failingSince: Date?
        var nextAttempt: Date?
    }
    private var resendStates: [UUID: ResendState] = [:]
    private var resendTimers: [UUID: Task<Void, Never>] = [:]

    private func observeResendTriggers() {
        resendSubscriptions.insert(connectivity.onlineChanges.receive(on: DispatchQueue.main).sink { [weak self] online in
            guard let self else { return }
            if online { sweep(.online) } else {
                // Ten minutes are counted online only.
                for id in resendStates.keys { resendStates[id]?.failingSince = nil }
            }
        })
        resendSubscriptions.insert(connectivity.foreground.receive(on: DispatchQueue.main).sink { [weak self] in
            self?.sweep(.foreground)
        })
    }

    /// Why `trigger` may not start a re-send of `projectID` now; nil when it may.
    private func resendRefusal(_ projectID: UUID, trigger: ChatSendResendTrigger) -> ChatSendResendOutcome? {
        guard drafts.submission(for: projectID)?.phase == .unconfirmed else { return .nothingToSend }
        if posting.contains(projectID) || drafts.isSubmitting(for: projectID) { return .alreadySending }
        if trigger.isManual { return nil }
        guard connectivity.isOnline() else { return .waitingForConnection }
        if trigger != .backoff, let next = resendStates[projectID]?.nextAttempt, clock.now() < next { return .backingOff }
        return nil
    }

    private func attemptResend(projectID: UUID, trigger: ChatSendResendTrigger) async -> ChatSendResendOutcome {
        if let refusal = resendRefusal(projectID, trigger: trigger) { return refusal }
        guard let receipt = drafts.submission(for: projectID),
              // The one claim: the chat's own Send and every other trigger wait while this attempt runs.
              (try? drafts.beginSubmission(receipt, for: projectID)) == true else { return .alreadySending }
        posting.insert(projectID)
        defer {
            posting.remove(projectID)
            drafts.endSubmission(clientEventID: receipt.clientEventID, for: projectID)
        }
        do {
            let turnID = try await repost(receipt, projectID: projectID)
            resendTimers.removeValue(forKey: projectID)?.cancel()
            resendStates[projectID] = nil
            // A poll may have acknowledged it while the POST was returning.
            guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID,
                  case .to(let phase)? = ChatSendMachine.step(from: .unconfirmed, on: .accepted) else { return .acknowledged }
            var accepted = receipt
            accepted.phase = phase
            accepted.turnID = turnID
            try? drafts.setSubmission(accepted, for: projectID)
            uploads.turnAccepted(projectID: projectID)
            return .accepted
        } catch {
            return await resendFailed(receipt, projectID: projectID, error: error)
        }
    }

    private func repost(_ receipt: ChatSendReceipt, projectID: UUID) async throws -> String? {
        if receipt.runtimeVersion != 2 {
            _ = try await api.sendCreationMessage(threadID: projectID, message: receipt.message,
                                                  expectedRevision: receipt.expectedRevision, clientEventID: receipt.clientEventID)
            return nil
        }
        var request = SubmitTurnRequest(message: receipt.message, clientEventID: receipt.clientEventID,
                                        expectedThreadRevision: receipt.expectedRevision)
        request.frozenBody = receipt.requestBody
        return try await api.submitTurn(threadID: projectID, request: request).turnID
    }

    private func resendFailed(_ receipt: ChatSendReceipt, projectID: UUID, error: Error) async -> ChatSendResendOutcome {
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return .acknowledged }
        if error is CancellationError { return .willRetry }
        // Signed out for now (a launch before the session is restored): the next good poll tries again; the text
        // stays sent-looking rather than coming back as refused.
        if (error as? APIError) == .sessionExpired { return .willRetry }
        let conflict = (error as? APIError).map { $0 == .conflict } == true
        if conflict || ChatSendReceipt.isRejected(error) {
            resendTimers.removeValue(forKey: projectID)?.cancel()
            resendStates[projectID] = nil
            if let context = receipt.responseContext, let error = error as? APIError {
                refusedAnswers[projectID] = RefusedAnswer(context: context, error: error)
            }
            if giveBack(receipt, projectID: projectID) {
                problems[projectID] = conflict
                    ? String(localized: "This conversation changed. Your message is still here; review the latest direction and send again.")
                    : String(localized: "Your message was not sent. Your draft is ready to edit.")
            }
            return .refused
        }
        // Offline the failure says nothing about the server: it is not counted, and the connection coming back retries.
        guard connectivity.isOnline() else {
            resendStates[projectID]?.nextAttempt = nil
            return .willRetry
        }
        var state = resendStates[projectID] ?? ResendState()
        let now = clock.now()
        state.failures += 1
        let since = state.failingSince ?? now
        state.failingSince = since
        if state.failures >= Self.attemptsBeforeGivingUp || now.timeIntervalSince(since) >= Self.onlineWaitBeforeGivingUp {
            if let settled = await giveUp(receipt, projectID: projectID) {
                resendTimers.removeValue(forKey: projectID)?.cancel()
                resendStates[projectID] = nil
                return settled
            }
            // The server could not be read either: the message may be there, so it keeps waiting and the next
            // failure checks again.
            state.failures = Self.attemptsBeforeGivingUp - 1
        }
        let delay = Self.backoff[min(state.failures, Self.backoff.count) - 1]
        state.nextAttempt = now.addingTimeInterval(delay)
        resendStates[projectID] = state
        resendTimers[projectID]?.cancel()
        let timer = Task { [weak self, clock] in
            await clock.wait(delay)
            guard !Task.isCancelled, let self else { return }
            resendTimers[projectID] = nil
            _ = await resend(projectID: projectID, trigger: .backoff)
        }
        resendTimers[projectID] = timer
        work.append(timer)
        return .willRetry
    }

    /// D6: a lock with no way out is the bug, so the text goes back to the box. The first POST may still have
    /// arrived with every answer lost: a message the server already holds is acknowledged, never handed back (FM6).
    /// Nil when the server could not be read: giving the text back then could send it twice.
    private func giveUp(_ receipt: ChatSendReceipt, projectID: UUID) async -> ChatSendResendOutcome? {
        guard let thread = try? await api.project(threadID: projectID) else { return nil }
        let pending = ChatPendingMessage(content: receipt.message, clientEventID: receipt.clientEventID,
                                         afterSequence: receipt.afterSequence, localOrder: 0)
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return .acknowledged }
        if !ChatPendingReconciliation.acknowledged([pending], events: thread.events).isEmpty {
            drafts.acknowledgeSubmission(clientEventID: receipt.clientEventID, for: projectID)
            return .acknowledged
        }
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return .acknowledged }
        if giveBack(receipt, projectID: projectID) {
            problems[projectID] = String(localized: "Kria couldn’t send this. Your text is back in the box.")
        }
        return .gaveUp
    }

    /// Clears the receipt. Composer text goes back to the box; a song-range or moments answer is the card's (the chat
    /// shows the newest card when it refreshes), as Send does. True when text went back.
    private func giveBack(_ receipt: ChatSendReceipt, projectID: UUID) -> Bool {
        if receipt.responseContext?.songRangeQuestionID != nil || receipt.responseContext?.momentOrderQuestionID != nil {
            drafts.discardSubmission(clientEventID: receipt.clientEventID, for: projectID)
            return false
        }
        return drafts.recoverSubmission(clientEventID: receipt.clientEventID, for: projectID) != nil
    }

    // MARK: Holding

    private var index: Set<UUID> {
        get { Set((defaults.stringArray(forKey: Self.indexKey) ?? []).compactMap(UUID.init(uuidString:))) }
        set { defaults.set(newValue.map(\.uuidString).sorted(), forKey: Self.indexKey) }
    }

    private func reconcile() {
        for projectID in index {
            guard var receipt = drafts.submission(for: projectID), receipt.phase.waitsForFootage,
                  var awaited = receipt.awaitedUploadIDs.map(Set.init) else {
                if !posting.contains(projectID) { index.remove(projectID) }
                continue
            }
            let failed = uploads.failedUploadIDs(projectID: projectID)
            let pending = uploads.pendingUploadIDs(projectID: projectID)
            // The clips this message is blocked by: each stays listed until it is seen on its way again. One whose
            // failure only went away (the picker clears them, a relaunch forgets a clip that never reached the
            // server) was not sent again, and that message stays for the creator to decide. Once blocked, that is
            // every clip of this message that is failed, also one added after Send: the message does not go by
            // itself while a clip the creator put next to it is failed. A clip that had failed before Send was left
            // out on purpose and never holds it.
            let failedNow = awaited.intersection(failed)
            var blockedBy = receipt.blockedUploadIDs.map(Set.init)
            if blockedBy != nil || !failedNow.isEmpty {
                blockedBy = (blockedBy ?? []).union(failed.subtracting(receipt.leftOutUploadIDs ?? [])).filter {
                    failed.contains($0) || !(pending.contains($0) || uploads.containsIntake(recordID: $0))
                }
            }
            let sorted = blockedBy.map { $0.sorted { $0.uuidString < $1.uuidString } }
            if !failedNow.isEmpty {
                if receipt.phase == .held {
                    guard case .to(let phase)? = ChatSendMachine.step(from: .held, on: .footageFailed) else { continue }
                    receipt.phase = phase
                } else if receipt.blockedUploadIDs == sorted { continue }
                receipt.blockedUploadIDs = sorted
                try? drafts.setSubmission(receipt, for: projectID)
                continue
            }
            if receipt.phase == .blocked {
                // KRI-1974: every clip that failed was sent again from the footage list, so nothing is left for
                // "Retry upload" to do. The message waits again, as that button makes it: also for the clips now on
                // their way. Before, it stayed blocked with every clip ready.
                guard blockedBy?.isEmpty == true, !posting.contains(projectID),
                      case .to(let phase)? = ChatSendMachine.step(from: .blocked, on: .retryUpload) else {
                    if receipt.blockedUploadIDs != sorted {
                        receipt.blockedUploadIDs = sorted
                        try? drafts.setSubmission(receipt, for: projectID)
                    }
                    continue
                }
                awaited.formUnion(pending.subtracting(failed))
                receipt.phase = phase
                receipt.blockedUploadIDs = nil
                receipt.awaitedUploadIDs = awaited.sorted { $0.uuidString < $1.uuidString }
                guard (try? drafts.setSubmission(receipt, for: projectID)) != nil else { continue }
            }
            if receipt.phase == .held, !posting.contains(projectID),
                      awaited.isDisjoint(with: pending),
                      !awaited.contains(where: uploads.containsIntake) {
                posting.insert(projectID)
                work.append(Task { await self.release(projectID) })
            }
        }
    }

    // MARK: Posting

    private func release(_ projectID: UUID) async {
        defer { posting.remove(projectID) }
        guard var receipt = drafts.submission(for: projectID), receipt.phase == .held,
              case .to(let preparing)? = ChatSendMachine.step(from: .held, on: .footageIn) else { return }
        receipt.phase = preparing
        receipt.awaitedUploadIDs = nil
        // The one claim: the store refuses a second attempt for this chat while this one runs.
        guard (try? drafts.beginSubmission(receipt, for: projectID)) == true else { return }
        defer { drafts.endSubmission(clientEventID: receipt.clientEventID, for: projectID) }
        index.remove(projectID)
        do {
            // As Send: the editor is readied first, since saving it can move the thread's revision on.
            let editorState = try await contexts[projectID]?.prepareEditor()
            receipt.expectedRevision = try await revision(for: projectID)
            let turnID = try await post(&receipt, projectID: projectID, editorState: editorState)
            guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID,
                  case .to(let phase)? = ChatSendMachine.step(from: receipt.phase, on: .accepted) else { return }
            receipt.phase = phase
            receipt.turnID = turnID
            try? drafts.setSubmission(receipt, for: projectID)
            uploads.turnAccepted(projectID: projectID)
        } catch {
            fail(receipt, projectID: projectID, error: error)
        }
    }

    /// Posts the turn with the revision stamped now, re-reading it once when the server says it moved on.
    private func post(_ receipt: inout ChatSendReceipt, projectID: UUID, editorState: EditorStateRequest?) async throws -> String? {
        do {
            return try await submit(&receipt, projectID: projectID, editorState: editorState)
        } catch APIError.conflict {
            receipt.expectedRevision = try await api.project(threadID: projectID).revision
            return try await submit(&receipt, projectID: projectID, editorState: editorState)
        }
    }

    private func submit(_ receipt: inout ChatSendReceipt, projectID: UUID, editorState: EditorStateRequest?) async throws -> String? {
        guard case .to(let unconfirmed)? = ChatSendMachine.step(from: receipt.phase, on: .posted) else { return nil }
        if receipt.runtimeVersion != 2 {
            receipt.phase = unconfirmed
            try drafts.setSubmission(receipt, for: projectID)
            _ = try await api.sendCreationMessage(threadID: projectID, message: receipt.message,
                                                  expectedRevision: receipt.expectedRevision, clientEventID: receipt.clientEventID)
            return nil
        }
        var request = SubmitTurnRequest(message: receipt.message, clientEventID: receipt.clientEventID,
                                        expectedThreadRevision: receipt.expectedRevision, editorState: editorState)
        request.outcomeContext = contexts[projectID]?.outcomeContext()
        receipt.requestBody = try JSONEncoder().encode(request)
        receipt.phase = unconfirmed
        try drafts.setSubmission(receipt, for: projectID)
        return try await api.submitTurn(threadID: projectID, request: request).turnID
    }

    private func revision(for projectID: UUID) async throws -> Int {
        let known = [contexts[projectID]?.threadRevision(), uploads.latestAttachedRevision(projectID: projectID)].compactMap { $0 }.max()
        if let known { return known }
        return try await api.project(threadID: projectID).revision
    }

    private func fail(_ receipt: ChatSendReceipt, projectID: UUID, error: Error) {
        guard drafts.submission(for: projectID)?.clientEventID == receipt.clientEventID else { return }
        let conflict = (error as? APIError).map { $0 == .conflict } == true
        if receipt.phase == .preparing || conflict || ChatSendReceipt.isRejected(error),
           ChatSendMachine.step(from: receipt.phase, on: .refused) == .cleared {
            _ = drafts.recoverSubmission(clientEventID: receipt.clientEventID, for: projectID)
            problems[projectID] = if conflict {
                String(localized: "This conversation changed. Your message is still here; review the latest direction and send again.")
            } else if case HeldSendError.editorUnsaved? = error as? HeldSendError {
                String(localized: "Your message is still here. Save or resolve your editor changes before sending it.")
            } else {
                String(localized: "Your message was not sent. Your draft is ready to edit.")
            }
        } else {
            problems[projectID] = String(localized: "Kria couldn’t confirm your message arrived. Tap Retry message to check. It won’t be sent twice.")
        }
    }
}
