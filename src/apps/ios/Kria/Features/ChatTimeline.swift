import Foundation

/// Local rows retain their insertion position while a send and a poll overlap.
struct ChatPendingMessage: Identifiable {
    let id: UUID
    let content: String
    let clientEventID: String
    let afterSequence: Int
    let localOrder: Int
    /// KRI-374: the order this message confirms, so its card reads as answered while the send is in flight.
    let songOrder: SongOrderSubmission?
    /// KRI-588: the song part this message answers, so its card reads as answered while the send is in flight.
    let songRange: SongRangeAnswer?
    /// KRI-901: the mark this message carries, so its card reads as answered while the send is in flight.
    let protectedRegion: ProtectedRegionAnswer?
    /// KRI-723: the moments this message carries, so its card reads as answered while the send is in flight.
    let momentOrder: MomentOrderAnswer?

    init(content: String, clientEventID: String, afterSequence: Int, localOrder: Int = 0, id: UUID = UUID(), songOrder: SongOrderSubmission? = nil, songRange: SongRangeAnswer? = nil, protectedRegion: ProtectedRegionAnswer? = nil, momentOrder: MomentOrderAnswer? = nil) {
        self.songOrder = songOrder
        self.songRange = songRange
        self.protectedRegion = protectedRegion
        self.momentOrder = momentOrder
        self.id = id
        self.content = content
        self.clientEventID = clientEventID
        self.afterSequence = afterSequence
        self.localOrder = localOrder
    }

    var transcriptMessage: ChatTranscriptMessage {
        ChatTranscriptMessage(id: "pending-\(id.uuidString)", role: .user, content: content, isPending: true, songOrderAnswer: songOrder, songRangeAnswer: songRange, protectedRegionAnswer: protectedRegion, momentOrderAnswer: momentOrder)
    }
}

enum ChatPendingReconciliation {
    static func acknowledged(_ pending: [ChatPendingMessage], events: [ThreadEvent]) -> Set<UUID> {
        var available = events.filter { $0.role == "user" && $0.eventType == "user_message" }
            .sorted { $0.sequence < $1.sequence }
        var result: Set<UUID> = []
        for message in pending.sorted(by: { $0.localOrder < $1.localOrder }) {
            let index = available.firstIndex { $0.clientEventID == message.clientEventID }
                ?? available.firstIndex {
                    $0.clientEventID == nil && $0.sequence > message.afterSequence
                        && normalized($0.content ?? "") == normalized(message.content)
                }
            if let index {
                result.insert(message.id)
                available.remove(at: index)
            }
        }
        return result
    }

    private static func normalized(_ value: String) -> String {
        value.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }
}

/// Where the live stage card sits: on the event that first showed it. A turn's card sits on that turn's anchor
/// (`ChatTimeline.turnAnchor`) for its whole life, so the approval, render and ready cards of one turn are one row.
struct ChatTimelineStageAnchor {
    /// Nil only before the thread has an event for the card; it then sits after `afterSequence`.
    let eventID: String?
    let afterSequence: Int
    /// The card stands for its anchor's message (the format picker for the format question, the approval card for the
    /// proposal), so that message is not drawn above it.
    var standsIn = false

    /// `proposal`: the event the approval card stands for. `dispatchTurnID`: a turn approved here whose render the
    /// events do not show yet; the job status runs ahead of them, and the card must not move to an older turn's event.
    static func resolve(_ stage: WorkspaceStage, events: [ThreadEvent], proposal: ThreadEvent?, dispatchTurnID: String?,
                        afterSequence: Int) -> Self {
        func newest(_ types: Set<String>) -> ThreadEvent? { events.last { types.contains($0.eventType) } }
        func onTurn(of event: ThreadEvent?, turnID: String? = nil, standingFor stood: ThreadEvent? = nil) -> Self {
            let anchor = (turnID ?? event?.turnID).flatMap { ChatTimeline.turnAnchor($0, in: events) } ?? event
            return Self(eventID: anchor?.id, afterSequence: afterSequence, standsIn: stood != nil && anchor?.id == stood?.id)
        }
        let decided: Set<String> = ChatTimeline.renderTypes.union(["approval_approved"])
        switch stage {
        case .format:
            let prompt = newest(["format_prompt"])
            return Self(eventID: prompt?.id, afterSequence: afterSequence, standsIn: prompt != nil)
        case .footage:
            return Self(eventID: newest(["action_select_format", "media_prompt", "upload_prompt"])?.id, afterSequence: afterSequence)
        case .direction:
            return onTurn(of: proposal ?? newest(["approval_requested"]), standingFor: proposal)
        case .rendering:
            return onTurn(of: newest(decided), turnID: dispatchTurnID)
        case .ready:
            return onTurn(of: newest(decided.union(ChatTimeline.readyTypes)))
        case .failed:
            return onTurn(of: newest(decided.union(ChatTimeline.failedTypes)))
        }
    }
}

/// Where an upload that is not attached yet sits in the chat: after the newest event known when it was chosen.
struct ChatPendingUpload: Identifiable, Codable {
    let id: UUID
    let afterSequence: Int
    let localOrder: Int
    /// The client event id of the message that was waiting to be sent when it was chosen. The server lists that message
    /// after everything added in the meantime, so the upload goes along with it (KRI-1973).
    var afterMessage: String? = nil
}

/// A montage photo the chat shows from the moment it is chosen. `orderKeys` are the names the picked order may know it by.
struct ChatPhotoEntry: Identifiable {
    let assetID: String
    let rowID: String
    let afterSequence: Int
    let localOrder: Int
    var afterMessage: String? = nil
    let orderKeys: [String]
    var id: String { rowID }
}

struct ChatTimelineEntry: Identifiable {
    enum Content {
        case message(ChatTranscriptMessage)
        case media(ThreadEvent)
        case pendingUpload(UUID)
        /// A montage photo in the project's visual pool (its asset id); drawn from the pool the workspace loaded.
        case photo(String)
        case overlaySet(OverlaySetEntry)
        case sceneSet(SceneSetEntry)
        case cutaway(CutawayOffer)
        case visualAsk(VisualOffer)
        case visualLook(VisualLookOffer)
        /// The live stage card, under its anchor's message (nil when the card stands for that message or the anchor
        /// has none).
        case stage(ChatTranscriptMessage?)
        /// A turn's finished video, kept on that turn's anchor once a newer card is live.
        case pastVideo(ChatTranscriptMessage?, jobID: String?)
    }
    let id: String
    /// The server's sequence for the row's event (a pending row's anchor). The ask fold reads rows in this order;
    /// the chat draws them in the order `ChatTimeline.build` returns, which is where each first showed.
    let sequence: Int
    let position: Int
    let content: Content
    /// The names the creator's picked order may know this file by (photos only; a receipt reads them off its media).
    var orderKeys: [String] = []
    /// A request's completed thoughts, drawn under it. Part of the request's row, so a summary that loads after the
    /// chat is drawn adds no row above the reply.
    var thoughts: [KriaThoughtSummary] = []

    /// The id the ask fold knows this row by.
    var askID: String? {
        switch content {
        case .message(let message): message.id
        case .stage(let message), .pastVideo(let message, _): message?.id
        case .overlaySet(let set): set.id
        case .sceneSet(let set): set.id
        default: nil
        }
    }

    var message: ChatTranscriptMessage? {
        switch content {
        case .message(let message): message
        case .stage(let message), .pastVideo(let message, _): message
        default: nil
        }
    }
}

/// The chat only grows at the bottom. A row is placed where it first became visible, `(sequence, position)` of the
/// event that showed it, and keeps that place: its content may change, its position never does. The server's
/// sequence is that place for most rows; the exceptions are rows that were hidden and then shown (a message that
/// waited behind a running turn, an ask held behind another) and rows the app drew before the server had them (a
/// sent message's bubble, a clip that was sent again).
enum ChatTimeline {
    /// `sent`: messages the server acknowledged after their bubble was drawn; each keeps the bubble's row and place.
    /// `hidesWaitingMessages`: Steer now, where a message waiting behind a running turn lives in the bar.
    /// `sentAgain`: clips that were sent again. Once added, each keeps the place its unfinished tile had (KRI-1941).
    static func build(
        events: [ThreadEvent],
        pending: [ChatPendingMessage],
        sent: [ChatPendingMessage] = [],
        stage: ChatTimelineStageAnchor?,
        hidesWaitingMessages: Bool = false,
        uploads: [ChatPendingUpload] = [],
        sentAgain: [UUID: ChatPendingUpload] = [:],
        photos: [ChatPhotoEntry] = [],
        thoughtSummaries: [String: [KriaThoughtSummary]] = [:],
        showsOverlaySets: Bool = false,
        showsSceneSets: Bool = false,
        /// The edit whose clip offers are drawn; nil draws none.
        cutawayItemID: String? = nil,
        /// The edit whose picture changes are drawn. The server sends them only to a build that names `clipEdits`.
        visualItemID: String? = nil
    ) -> [ChatTimelineEntry] {
        let events = ChatTranscriptHistory.merge([], with: events)
        let removals = removalSequences(events)
        let filledIn = draftsFilledInByReview(events)
        let fillingReviews = Set(filledIn.values.map(\.id))
        let waiting = hidesWaitingMessages ? SteerNowPolicy.hiddenMessageEventIDs(in: events) : []
        let joined = hidesWaitingMessages ? SteerNowPolicy.joinSequences(in: events) : [:]
        let sentByClientID = Dictionary(sent.map { ($0.clientEventID, $0) }, uniquingKeysWith: { first, _ in first })
        var videos = pastVideos(events)
        if let live = stage?.eventID { videos[live] = nil }

        typealias Place = (at: Int, slot: Int)
        // Each row with the place it first showed at. `own`: a file drawn along with a message sorts right under it, by the
        // place it was chosen at.
        var placed: [(entry: ChatTimelineEntry, at: Int, slot: Int, own: Place?)] = []
        func place(_ entry: ChatTimelineEntry) { placed.append((entry, entry.sequence, entry.position, nil)) }
        /// Where each of the creator's messages is drawn.
        var messagePlaces: [String: Place] = [:]
        /// Draws a file at its place, or right under the message it was chosen after when that is drawn further down.
        func placeFile(_ entry: ChatTimelineEntry, _ sequence: Int, _ order: Int, after message: String?) {
            let own: Place = (sequence, 2 + order)
            if let message = message.flatMap({ messagePlaces[$0] }), message > own {
                placed.append((entry, message.at, message.slot, own))
            } else {
                placed.append((entry, own.at, own.slot, nil))
            }
        }

        for event in events where event.role == "user" && event.eventType == "user_message" {
            guard let clientID = event.clientEventID else { continue }
            if let join = joined[event.id] { messagePlaces[clientID] = (join, -1) }
            else if let bubble = sentByClientID[clientID] { messagePlaces[clientID] = (bubble.afterSequence, 2 + bubble.localOrder) }
            else { messagePlaces[clientID] = (event.sequence, 0) }
        }
        for event in events {
            if event.eventType == "media_added" {
                // A file the creator took out again is not part of the project any more, so its receipt goes too.
                guard let event = event.droppingRemovedMedia(removals) else { continue }
                let uploadID = uploadRecordID(event), kept = uploadID.flatMap { sentAgain[$0] }
                let entry = ChatTimelineEntry(id: uploadID.map { "upload-\($0.uuidString)" } ?? event.id,
                                              sequence: event.sequence, position: 0, content: .media(event))
                if let kept { placeFile(entry, kept.afterSequence, kept.localOrder, after: kept.afterMessage) } else { place(entry) }
                continue
            }
            guard !waiting.contains(event.id), !fillingReviews.contains(event.id) else { continue }
            let message = ChatTranscriptMessage.from(event: filledIn[event.id] ?? event)
            let content: ChatTimelineEntry.Content
            if event.id == stage?.eventID {
                content = .stage(stage?.standsIn == true ? nil : message)
            } else if let jobID = videos[event.id] {
                content = .pastVideo(message, jobID: jobID)
            } else if let message {
                content = .message(message)
            } else {
                continue
            }
            var id = message == nil ? "stage-\(event.id)" : event.id
            var at = event.sequence
            var slot = 0
            let isRequest = event.role == "user" && event.eventType == "user_message"
            if isRequest, let clientID = event.clientEventID, let bubble = sentByClientID[clientID] {
                id = bubble.transcriptMessage.id
                (at, slot) = (bubble.afterSequence, 2 + bubble.localOrder)
            }
            if let join = joined[event.id] { (at, slot) = (join, -1) }
            var entry = ChatTimelineEntry(id: id, sequence: event.sequence, position: 0, content: content)
            if isRequest, let requestID = event.clientEventID { entry.thoughts = thoughtSummaries[requestID] ?? [] }
            placed.append((entry, at, slot, nil))
        }
        if showsOverlaySets {
            for set in OverlaySetThread.fold(events) {
                place(ChatTimelineEntry(id: set.id, sequence: set.sequence, position: 0, content: .overlaySet(set)))
            }
        }
        if showsSceneSets {
            for set in SceneSetThread.fold(events) {
                place(ChatTimelineEntry(id: set.id, sequence: set.sequence, position: 0, content: .sceneSet(set)))
            }
        }
        for offer in CutawayOffer.offers(in: events, itemID: cutawayItemID) {
            place(ChatTimelineEntry(id: offer.id, sequence: offer.sequence, position: 0, content: .cutaway(offer)))
        }
        for offer in VisualOffer.offers(in: events, itemID: visualItemID) {
            place(ChatTimelineEntry(id: offer.id, sequence: offer.sequence, position: 0, content: .visualAsk(offer)))
        }
        for offer in VisualLookOffer.offers(in: events, itemID: visualItemID) {
            place(ChatTimelineEntry(id: offer.id, sequence: offer.sequence, position: 0, content: .visualLook(offer)))
        }
        if let stage, stage.eventID.map({ id in !events.contains { $0.id == id } }) ?? true {
            place(ChatTimelineEntry(id: "stage", sequence: stage.afterSequence, position: 1, content: .stage(nil)))
        }
        let shownIDs = Set(placed.map(\.entry.id))
        for message in pending where !shownIDs.contains(message.transcriptMessage.id) {
            place(ChatTimelineEntry(id: message.transcriptMessage.id, sequence: message.afterSequence,
                                    position: 2 + message.localOrder, content: .message(message.transcriptMessage)))
        }
        let attachedRecordIDs = Set(events.compactMap(uploadRecordID))
        // A photo takes over its upload's row: the same id, so the strip never rebuilds it.
        let photoRowIDs = Set(photos.map(\.rowID))
        for upload in uploads where !attachedRecordIDs.contains(upload.id) && !photoRowIDs.contains("upload-\(upload.id.uuidString)") {
            placeFile(ChatTimelineEntry(id: "upload-\(upload.id.uuidString)", sequence: upload.afterSequence,
                position: 2 + upload.localOrder, content: .pendingUpload(upload.id), orderKeys: [upload.id.uuidString]),
                upload.afterSequence, upload.localOrder, after: upload.afterMessage)
        }
        for photo in photos {
            placeFile(ChatTimelineEntry(id: photo.rowID, sequence: photo.afterSequence,
                position: 2 + photo.localOrder, content: .photo(photo.assetID), orderKeys: photo.orderKeys),
                photo.afterSequence, photo.localOrder, after: photo.afterMessage)
        }
        return placed.sorted {
            if $0.at != $1.at { return $0.at < $1.at }
            if $0.slot != $1.slot { return $0.slot < $1.slot }
            let first: Place = $0.own ?? (Int.min, 0), second: Place = $1.own ?? (Int.min, 0)
            if first != second { return first < second }
            return $0.entry.id < $1.entry.id
        }.map(\.entry)
    }

    /// The rows in the server's order, which is the order the ask fold reads.
    static func serverOrder(_ entries: [ChatTimelineEntry]) -> [ChatTimelineEntry] {
        entries.sorted {
            if $0.sequence != $1.sequence { return $0.sequence < $1.sequence }
            if $0.position != $1.position { return $0.position < $1.position }
            return $0.id < $1.id
        }
    }

    /// The chat as drawn: an ask held behind an open one is left out, and once released it joins right after the
    /// row that released it (the creator's answer), never above it.
    static func placingAsks(_ entries: [ChatTimelineEntry], fold: AskFold) -> [ChatTimelineEntry] {
        let present = Set(entries.compactMap(\.askID))
        var following: [String: [ChatTimelineEntry]] = [:]
        var kept: [ChatTimelineEntry] = []
        for entry in entries {
            guard let id = entry.askID else { kept.append(entry); continue }
            if fold.holdsRow(id) { continue }
            if let releaser = fold.releasedBy(id), releaser != id, present.contains(releaser) {
                following[releaser, default: []].append(entry)
            } else {
                kept.append(entry)
            }
        }
        guard !following.isEmpty else { return kept }
        var result: [ChatTimelineEntry] = []
        func append(_ entry: ChatTimelineEntry) {
            result.append(entry)
            guard let id = entry.askID else { return }
            for next in following.removeValue(forKey: id) ?? [] { append(next) }
        }
        kept.forEach(append)
        return result
    }

    /// The event a turn's card sits on for the turn's whole life: the proposal the approval card stands for, or else
    /// the turn's first event that carries a stage. Nil while the turn has none.
    static func turnAnchor(_ turnID: String, in events: [ThreadEvent]) -> ThreadEvent? {
        let own = events.filter { $0.turnID?.caseInsensitiveCompare(turnID) == .orderedSame }
        if let approval = own.first(where: { $0.eventType == "approval_requested" }),
           let proposal = own.last(where: { proposalTypes.contains($0.eventType) && $0.sequence < approval.sequence }) {
            return proposal
        }
        return own.first { stageTypes.contains($0.eventType) }
    }

    static let proposalTypes: Set<String> = ["draft_applied", "assistant_strategy", "agent_assistant_strategy"]
    static let renderTypes: Set<String> = ["action_generate", "action_retry", "agent_assistant_execution", "render_started", "generation_started", "render_queued"]
    static let readyTypes: Set<String> = ["agent_assistant_review", "assistant_review", "generation_ready"]
    static let failedTypes: Set<String> = ["agent_assistant_error", "assistant_error", "agent_assistant_render_failed", "assistant_render_failed", "generation_failed"]
    private static let stageTypes: Set<String> = renderTypes.union(readyTypes).union(failedTypes)
        .union(["approval_requested", "assistant_strategy", "agent_assistant_strategy"])

    /// Each finished turn's anchor event id with the job its video came from.
    private static func pastVideos(_ events: [ThreadEvent]) -> [String: String?] {
        var videos: [String: String?] = [:]
        var seen = Set<String>()
        for event in events where readyTypes.contains(event.eventType) {
            guard event.eventType == "generation_ready" || event.payload?["job_id"] != nil,
                  let turn = event.turnID, seen.insert(turn.lowercased()).inserted,
                  let anchor = turnAnchor(turn, in: events) else { continue }
            videos[anchor.id] = .some(event.payload?["job_id"]?.stringValue)
        }
        return videos
    }

    /// For each media id, the sequence of its latest `action_remove_media`. The log is append-only, so a removal is
    /// only ever visible as a later event, never as a change to the `media_added` event it undoes.
    static func removalSequences(_ events: [ThreadEvent]) -> [String: Int] {
        var latest: [String: Int] = [:]
        for event in events where event.eventType == "action_remove_media" {
            guard let id = event.payload?["media_id"]?.stringValue, !id.isEmpty else { continue }
            latest[id] = max(latest[id] ?? Int.min, event.sequence)
        }
        return latest
    }

    static func uploadRecordID(_ event: ThreadEvent) -> UUID? {
        guard event.eventType == "media_added", let clientID = event.clientEventID,
              clientID.hasPrefix("ios-attach-") else { return nil }
        return UUID(uuidString: String(clientID.dropFirst("ios-attach-".count)))
    }

    /// A neutral draft placeholder and the same turn's review that repeats it: the review is drawn in the draft's row,
    /// so its lines show once and the row the creator already saw is filled in rather than taken away (KRI-1560).
    private static func draftsFilledInByReview(_ events: [ThreadEvent]) -> [String: ThreadEvent] {
        let reviews = events.filter { $0.eventType == "assistant_review" }
        var filled: [String: ThreadEvent] = [:]
        for draft in events {
            guard draft.eventType == "draft_applied", draftHasNoDistinctState(draft),
                  let turnID = draft.payload?["turn_id"]?.stringValue,
                  let content = draft.content?.trimmingCharacters(in: .whitespacesAndNewlines), !content.isEmpty,
                  let receipts = neutralReceiptIDs(draft.payload), !receipts.isEmpty else { continue }
            let review = reviews.first { review in
                guard review.sequence > draft.sequence,
                      review.payload?["turn_id"]?.stringValue == turnID,
                      let reviewContent = review.content,
                      let reviewReceipts = receiptIDs(review.payload) else { return false }
                return receipts.isSubset(of: reviewReceipts) && reviewContainsDraftLines(content, in: reviewContent)
            }
            if let review, !filled.values.contains(where: { $0.id == review.id }) { filled[draft.id] = review }
        }
        return filled
    }

    private static func draftHasNoDistinctState(_ draft: ThreadEvent) -> Bool {
        let payload = draft.payload ?? [:]
        let blocked = ["choice_question", "clip_question", "song_order_question", "song_range_question", "protected_region_question", "moment_order_question", "clip_order_card", "research_preview", "voiceover_script", "creative_copy_resolution", "also_changed"]
        guard !blocked.contains(where: { payload[$0] != nil }) else { return false }
        return !(payload["requirement_receipts"]?.arrayValue ?? []).contains { row in
            guard let receipt = RequirementReceiptItem(json: row) else { return true }
            return !receipt.inferredLabels.isEmpty
        }
    }

    private static func neutralReceiptIDs(_ payload: [String: JSONValue]?) -> Set<String>? {
        let receipts = RequirementReceiptItem.parse(payload: payload)
        guard !receipts.isEmpty, receipts.allSatisfy(\.hasNeutralUncheckedReason) else { return nil }
        return Set(receipts.map(\.requirementID))
    }

    private static func receiptIDs(_ payload: [String: JSONValue]?) -> Set<String>? {
        let ids = (payload?["requirement_receipts"]?.arrayValue ?? []).compactMap { row -> String? in
            guard case .object(let object) = row else { return nil }
            return object["requirement_id"]?.stringValue
        }
        return ids.isEmpty ? nil : Set(ids)
    }

    private static func reviewContainsDraftLines(_ draft: String, in review: String) -> Bool {
        let reviewLines = Set(review.split(whereSeparator: { $0.isNewline }).map { normalized(String($0)) })
        return draft.split(whereSeparator: { $0.isNewline }).map { normalized(String($0)) }.allSatisfy(reviewLines.contains)
    }

    private static func normalized(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }
}

/// One row of the transcript's lazy stack. A media receipt is one row per file, never one row for a whole run of
/// files: fifteen clips in a single row are far taller than the chat that is visible with the keyboard up, and
/// after Send the lazy stack lost its place and drew nothing until the reader dragged it (KRI-1351).
struct ChatTimelineRow: Identifiable {
    let id: String
    let entry: ChatTimelineEntry
    /// Which file of a media receipt this row draws; nil for every other kind of entry.
    let mediaIndex: Int?
    /// Directly under another file's row, so the two read as one strip. Their server identities stay separate;
    /// this is not an upload or submission batch.
    let joinsMediaAbove: Bool

    /// `order` is the creator's picked order of a montage's photos and videos. Files that sit next to each other in the
    /// transcript are shown in that order; a file the order does not name (a song, a voiceover) keeps its own place.
    static func rows(_ entries: [ChatTimelineEntry], order: [String] = []) -> [Self] {
        var rows: [Self] = []
        for entry in entries {
            switch entry.content {
            case .media(let event):
                for index in 0..<CreationAttachedMedia.parse(event.payload ?? [:]).count {
                    rows.append(Self(id: index == 0 ? entry.id : "\(entry.id)#\(index)", entry: entry, mediaIndex: index,
                                     joinsMediaAbove: rows.last?.isFile == true))
                }
            case .photo, .pendingUpload:
                rows.append(Self(id: entry.id, entry: entry, mediaIndex: nil, joinsMediaAbove: rows.last?.isFile == true))
            default:
                rows.append(Self(id: entry.id, entry: entry, mediaIndex: nil, joinsMediaAbove: false))
            }
        }
        return order.isEmpty ? rows : sortedRuns(rows, order: order)
    }

    /// A row that is one file of the strip: a received file or a montage photo.
    var isFile: Bool {
        if mediaIndex != nil { return true }
        switch entry.content {
        case .photo, .pendingUpload: return true
        default: return false
        }
    }

    private var orderKeys: [String] {
        switch entry.content {
        case .photo, .pendingUpload: return entry.orderKeys
        case .media(let event):
            guard let index = mediaIndex else { return [] }
            let media = CreationAttachedMedia.parse(event.payload ?? [:])
            guard media.indices.contains(index) else { return [] }
            return [media[index].id] + (media[index].libraryAssetID.map { ["saved-\($0.uuidString)"] } ?? [])
        default: return []
        }
    }

    private static func sortedRuns(_ rows: [Self], order: [String]) -> [Self] {
        var result = rows
        var start = 0
        while start < result.count {
            guard result[start].isFile else { start += 1; continue }
            var end = start
            while end + 1 < result.count, result[end + 1].isFile { end += 1 }
            let run = Array(result[start...end])
            let named = run.indices.filter { MontageFootageOrder.rank(of: run[$0].orderKeys, in: order) != nil }
            let sorted = MontageFootageOrder.sorted(named.map { run[$0] }, order: order, keys: \.orderKeys)
            var slots = run
            for (slot, row) in zip(named, sorted) { slots[slot] = row }
            result.replaceSubrange(start...end, with: slots)
            start = end + 1
        }
        // `joinsMediaAbove` follows the new neighbours, not the old ones.
        return result.enumerated().map { index, row in
            Self(id: row.id, entry: row.entry, mediaIndex: row.mediaIndex, joinsMediaAbove: row.isFile && index > 0 && result[index - 1].isFile)
        }
    }
}

enum ChatSubmission {
    static let mediaOnlyMessage = "Suggest an edit."
}

extension ThreadEvent {
    var turnID: String? {
        guard let turn = payload?["turn_id"]?.stringValue, !turn.isEmpty else { return nil }
        return turn
    }

    /// This `media_added` event without the files removed after it was logged; nil when none are left. A removal
    /// only hides a file added before it, so the same id attached again later shows again.
    func droppingRemovedMedia(_ removals: [String: Int]) -> ThreadEvent? {
        guard !removals.isEmpty, case .array(let media)? = payload?["media"] else { return self }
        let kept = media.filter { entry in
            guard case .object(let fields) = entry, let id = fields["media_id"]?.stringValue,
                  let removedAt = removals[id] else { return true }
            return removedAt < sequence
        }
        if kept.count == media.count { return self }
        if kept.isEmpty { return nil }
        var changed = payload ?? [:]
        changed["media"] = .array(kept)
        return ThreadEvent(id: id, sequence: sequence, revision: revision, role: role, eventType: eventType,
                           content: content, payload: changed, createdAt: createdAt, clientEventID: clientEventID)
    }
}
