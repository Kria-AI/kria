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

struct ChatTimelineStageAnchor {
    let id: String
    let afterSequence: Int
}

struct ChatPendingUpload: Identifiable {
    let id: UUID
    let afterSequence: Int
    let localOrder: Int
}

/// A montage photo the chat shows from the moment it is chosen. `orderKeys` are the names the picked order may know it by.
struct ChatPhotoEntry: Identifiable {
    let assetID: String
    let rowID: String
    let afterSequence: Int
    let localOrder: Int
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
        case thoughts([KriaThoughtSummary])
        case overlaySet(OverlaySetEntry)
        case sceneSet(SceneSetEntry)
        case stage
    }
    let id: String
    let sequence: Int
    let position: Int
    let content: Content
    /// The names the creator's picked order may know this file by (photos only; a receipt reads them off its media).
    var orderKeys: [String] = []
}

enum ChatTimeline {
    static func build(
        events: [ThreadEvent],
        pending: [ChatPendingMessage],
        stage: ChatTimelineStageAnchor?,
        suppressedMessageIDs: Set<String> = [],
        uploads: [ChatPendingUpload] = [],
        photos: [ChatPhotoEntry] = [],
        thoughtSummaries: [String: [KriaThoughtSummary]] = [:],
        showsOverlaySets: Bool = false,
        showsSceneSets: Bool = false
    ) -> [ChatTimelineEntry] {
        let removals = removalSequences(events)
        let hiddenNeutralDrafts = neutralDraftsReplacedByReview(events)
        var entries = ChatTranscriptHistory.merge([], with: events).compactMap { event -> ChatTimelineEntry? in
            if event.eventType == "media_added" {
                // A file the creator took out again is not part of the project any more, so its receipt goes too.
                guard let event = event.droppingRemovedMedia(removals) else { return nil }
                let id = uploadRecordID(event).map { "upload-\($0.uuidString)" } ?? event.id
                return ChatTimelineEntry(id: id, sequence: event.sequence, position: 0, content: .media(event))
            }
            guard !suppressedMessageIDs.contains(event.id), !hiddenNeutralDrafts.contains(event.id), let message = ChatTranscriptMessage.from(event: event) else { return nil }
            return ChatTimelineEntry(id: message.id, sequence: event.sequence, position: 0, content: .message(message))
        }
        for event in events where event.role == "user" && event.eventType == "user_message" && !suppressedMessageIDs.contains(event.id) {
            guard let requestID = event.clientEventID, let summaries = thoughtSummaries[requestID], !summaries.isEmpty else { continue }
            entries.append(ChatTimelineEntry(id: "thought-\(requestID)", sequence: event.sequence, position: 1, content: .thoughts(summaries)))
        }
        if showsOverlaySets {
            for set in OverlaySetThread.fold(events) {
                entries.append(ChatTimelineEntry(id: set.id, sequence: set.sequence, position: 0, content: .overlaySet(set)))
            }
        }
        if showsSceneSets {
            for set in SceneSetThread.fold(events) {
                entries.append(ChatTimelineEntry(id: set.id, sequence: set.sequence, position: 0, content: .sceneSet(set)))
            }
        }
        if let stage {
            entries.append(ChatTimelineEntry(id: stage.id, sequence: stage.afterSequence, position: 1, content: .stage))
        }
        for message in pending {
            entries.append(ChatTimelineEntry(
                id: message.transcriptMessage.id, sequence: message.afterSequence,
                position: 2 + message.localOrder, content: .message(message.transcriptMessage)
            ))
        }
        let attachedRecordIDs = Set(events.compactMap(uploadRecordID))
        // A photo takes over its upload's row: the same id, so the strip never rebuilds it.
        let photoRowIDs = Set(photos.map(\.rowID))
        for upload in uploads where !attachedRecordIDs.contains(upload.id) && !photoRowIDs.contains("upload-\(upload.id.uuidString)") {
            entries.append(ChatTimelineEntry(id: "upload-\(upload.id.uuidString)", sequence: upload.afterSequence,
                position: 2 + upload.localOrder, content: .pendingUpload(upload.id), orderKeys: [upload.id.uuidString]))
        }
        for photo in photos {
            entries.append(ChatTimelineEntry(id: photo.rowID, sequence: photo.afterSequence,
                position: 2 + photo.localOrder, content: .photo(photo.assetID), orderKeys: photo.orderKeys))
        }
        return entries.sorted {
            if $0.sequence != $1.sequence { return $0.sequence < $1.sequence }
            if $0.position != $1.position { return $0.position < $1.position }
            return $0.id < $1.id
        }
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

    private static func neutralDraftsReplacedByReview(_ events: [ThreadEvent]) -> Set<String> {
        let reviews = events.filter { $0.eventType == "assistant_review" }
        return Set(events.compactMap { draft in
            guard draft.eventType == "draft_applied", draftHasNoDistinctState(draft),
                  let turnID = draft.payload?["turn_id"]?.stringValue,
                  let content = draft.content?.trimmingCharacters(in: .whitespacesAndNewlines), !content.isEmpty,
                  let receipts = neutralReceiptIDs(draft.payload), !receipts.isEmpty else { return nil }
            let review = reviews.first { review in
                guard review.sequence > draft.sequence,
                      review.payload?["turn_id"]?.stringValue == turnID,
                      let reviewContent = review.content,
                      let reviewReceipts = receiptIDs(review.payload) else { return false }
                return receipts.isSubset(of: reviewReceipts) && reviewContainsDraftLines(content, in: reviewContent)
            }
            return review == nil ? nil : draft.id
        })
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
