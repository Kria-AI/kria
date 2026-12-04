import Foundation

/// What the pick step offers for one plan, read from the plan, the edit and the pictures made so far. Text and
/// library pictures need no making; a planned picture is a choice once it is made.
@MainActor struct OverlayChoices {
    /// Planned pictures still to make. Only those the edit has room for: a picture with no room is never paid for.
    let toMake: [OverlayProposal]
    /// Rows that can be picked now, in plan order.
    let ready: [OverlayProposal]
    /// Visuals the edit can still hold.
    let room: Int
    /// Pictures past that room.
    let noRoom: Int

    /// `made` is row id to the asset id of its picture (`OverlayBatch.madePictures`).
    init(plan: OverlayPlan, session: NativeEditorSession, made: [String: String]) {
        let duration = session.overlayBaseDuration
        let open = plan.overlays.filter { !session.containsOverlayProposal($0.id) && $0.isValid(duration: duration) }
        let pictures = open.filter { $0.kind != .text }
        room = OverlayBatch.room(in: session)
        noRoom = max(0, pictures.count - room)
        toMake = pictures.prefix(room).filter { $0.kind == .image && made[$0.id] == nil }
        ready = open.filter {
            switch $0.kind {
            case .text: session.canEdit(.text)
            case .image: made[$0.id] != nil
            case .libraryAsset: true
            }
        }
    }

    func picked(_ ids: Set<String>) -> [OverlayProposal] { ready.filter { ids.contains($0.id) } }

    /// Text takes no room; a picture can be added to the pick only while the edit can still hold it.
    func canPick(_ row: OverlayProposal, picked ids: Set<String>) -> Bool {
        ids.contains(row.id) || row.kind == .text || picked(ids).filter { $0.kind != .text }.count < room
    }

    /// "Select all": every text, and pictures in plan order up to the room left.
    var allPick: Set<String> {
        ready.reduce(into: []) { ids, row in
            if canPick(row, picked: ids) { ids.insert(row.id) }
        }
    }
}

/// A plan's pictures are made first (a few requests in flight, `RequestGate`) and nothing is placed. The creator
/// then picks, and the picked rows land in the edit as ONE undoable change. A made picture is remembered with its
/// request, so a retry, a reopened panel or a second pick never pays for it again.
@MainActor enum OverlayBatch {
    static let concurrentImages = 6

    typealias MakeImage = @MainActor @Sendable (OverlayProposal) async throws -> String
    typealias Prepare = @MainActor @Sendable (OverlayProposal, String) async throws -> NativeEditorSession.PreparedOverlayPicture

    enum PlaceError: LocalizedError, Equatable {
        case notAdded(Int)

        var errorDescription: String? {
            switch self {
            case .notAdded(let count): String(localized: "\(count) couldn’t be added. Try again.")
            }
        }
    }

    static func room(in session: NativeEditorSession) -> Int { max(0, 20 - session.document.visualBlocks.count) }

    /// Makes the picture of each of `rows` and reports each as it arrives. Changes nothing in the edit.
    /// Returns how many could not be made.
    static func make(_ rows: [OverlayProposal], makeImage: @escaping MakeImage,
                     onMade: (OverlayProposal, String) -> Void) async throws -> Int {
        let gate = RequestGate(limit: concurrentImages)
        var failed = 0
        await withTaskGroup(of: (OverlayProposal, String?).self) { group in
            for row in rows {
                group.addTask {
                    await gate.enter()
                    let assetID = try? await makeImage(row)
                    await gate.leave()
                    return (row, assetID)
                }
            }
            for await (row, assetID) in group {
                if let assetID { onMade(row, assetID) } else { failed += 1 }
            }
        }
        try Task.checkCancellation()
        return failed
    }

    /// Places exactly `rows` as ONE undoable change, or nothing, while the edit is still the one `plan` was made for.
    static func place(_ rows: [OverlayProposal], plan: OverlayPlan, session: NativeEditorSession, made: [String: String],
                      prepare: Prepare? = nil) async throws {
        let prepare = prepare ?? { row, assetID in try await session.prepareOverlayPicture(row, assetID: assetID, plan: plan) }
        let texts = rows.filter { $0.kind == .text }
        let pictures = rows.filter { $0.kind != .text }
        let gate = RequestGate(limit: concurrentImages)
        var prepared: [Int: NativeEditorSession.PreparedOverlayPicture] = [:]
        await withTaskGroup(of: (Int, NativeEditorSession.PreparedOverlayPicture?).self) { group in
            for (index, row) in pictures.enumerated() {
                let assetID = row.kind == .image ? made[row.id] : row.assetID
                group.addTask {
                    guard let assetID else { return (index, nil) }
                    await gate.enter()
                    let picture = try? await prepare(row, assetID)
                    await gate.leave()
                    return (index, picture)
                }
            }
            for await (index, picture) in group { prepared[index] = picture }
        }
        try Task.checkCancellation()
        guard prepared.count == pictures.count else { throw PlaceError.notAdded(pictures.count - prepared.count) }
        // `placeOverlayProposals` leaves out what it cannot hold; a pick is placed whole or not at all.
        guard rows.allSatisfy({ $0.isValid(duration: session.overlayBaseDuration) && !session.containsOverlayProposal($0.id) }),
              texts.isEmpty || session.canEdit(.text),
              pictures.isEmpty || (session.canAuthorVisuals && pictures.count <= room(in: session)) else { throw APIError.unsupported }
        try session.placeOverlayProposals(texts: texts, pictures: pictures.indices.compactMap { prepared[$0] }, plan: plan)
    }

    /// The pictures already made for `plan`: row id to asset id.
    static func madePictures(of plan: OverlayPlan, itemID: String, accountID: String) -> [String: String] {
        plan.overlays.reduce(into: [:]) { made, row in
            if row.kind == .image { made[row.id] = request(row.id, itemID: itemID, accountID: accountID).recovery?.assetID }
        }
    }

    /// Forgets pictures the item's Visuals no longer hold, so they can be made again. `made` must have been read
    /// before `library` was asked for, or a picture finished in between would be dropped.
    static func forgetMissing(_ made: [String: String], library: [CreationVisual], itemID: String, accountID: String) {
        let held = Set(library.map(\.id))
        for (rowID, assetID) in made where !held.contains(assetID) {
            request(rowID, itemID: itemID, accountID: accountID).clearRecovery()
        }
    }

    private static func request(_ rowID: String, itemID: String, accountID: String) -> GeneratedMediaDraft {
        let draft = GeneratedMediaDraft(capability: .image)
        draft.configureRecovery(accountID: accountID, itemID: itemID, placementID: rowID)
        return draft
    }

    /// Makes one planned picture with a transparent background and accepts it into the item's Visuals. Uses the
    /// same per-row request identity as the single "Review image" sheet, so a picture already asked for there (or
    /// by an interrupted run) is found again, not paid for again.
    static func makeImage(_ row: OverlayProposal, api: any KriaAPIClient, itemID: String, accountID: String) async throws -> String {
        // A request recorded for a picture still waiting its turn would look sent when it never was.
        try Task.checkCancellation()
        let draft = request(row.id, itemID: itemID, accountID: accountID)
        if let assetID = draft.recovery?.assetID { return assetID }
        do {
            var operation: GeneratedMediaOperation
            if let recovery = draft.recovery, let operationID = recovery.operationID {
                operation = try await api.generatedMedia(itemID: itemID, operationID: operationID)
            } else if let recovery = draft.recovery {
                operation = try await api.generatedMediaByEvent(itemID: itemID, clientEventID: recovery.clientEventID)
            } else {
                draft.rememberRequest()
                guard let recovery = draft.recovery else { throw APIError.invalidResponse }
                operation = try await api.generateMedia(itemID: itemID, body: GeneratedMediaRequest(
                    clientEventID: recovery.clientEventID, capability: .image, prompt: row.prompt,
                    transparentBackground: true, editableTitle: row.title))
            }
            draft.rememberOperation(operation)
            for _ in 0..<GeneratedOverlaySet.pollRounds where operation.shouldPoll {
                try await Task.sleep(for: GeneratedOverlaySet.pollInterval)
                operation = try await api.generatedMedia(itemID: itemID, operationID: operation.id)
                draft.rememberOperation(operation)
            }
            if operation.state == .failed { draft.clearRecovery() }
            guard operation.canAccept, let assetID = operation.assetID else { throw APIError.invalidResponse }
            _ = try await api.acceptGeneratedMedia(itemID: itemID, operationID: operation.id, body: GeneratedMediaAcceptance())
            draft.rememberAsset(assetID)
            return assetID
        } catch {
            if GeneratedMediaRequestFailure.isDefiniteRejection(error) { draft.clearRecovery() }
            throw error
        }
    }

    /// Forgets each placed row's request, as the single sheet does once its picture is used.
    static func forgetRequests(of rows: [OverlayProposal], itemID: String, accountID: String) {
        for row in rows where row.kind == .image {
            request(row.id, itemID: itemID, accountID: accountID).clearRecovery()
        }
    }
}
