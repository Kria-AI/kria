import Foundation

/// "Make and place all": every planned picture is made at once, a few requests in flight (`RequestGate`), and
/// the whole plan lands in the edit as ONE undoable change. A row that cannot be made is left out; the rest are
/// placed, and a second run finds the made ones again instead of paying twice.
@MainActor enum OverlayBatch {
    static let concurrentImages = 6

    struct Outcome {
        let placed: [OverlayProposal]
        /// Rows that could not be made, admitted or placed.
        let failed: Int
        /// Pictures left out because the edit holds 20 visuals.
        let noRoom: Int
    }

    typealias MakeImage = @MainActor @Sendable (OverlayProposal) async throws -> String
    typealias Prepare = @MainActor @Sendable (OverlayProposal, String) async throws -> NativeEditorSession.PreparedOverlayPicture

    /// The rows of `plan` still to place: text as written, a library picture as chosen, a generated picture made by
    /// `makeImage` (its asset id). Pictures are made only while the edit has room for them.
    static func makeAndPlace(plan: OverlayPlan, session: NativeEditorSession, makeImage: @escaping MakeImage,
                             prepare: Prepare? = nil) async throws -> Outcome {
        let prepare = prepare ?? { row, assetID in try await session.prepareOverlayPicture(row, assetID: assetID, plan: plan) }
        let duration = session.overlayBaseDuration
        let open = plan.overlays.filter { !session.containsOverlayProposal($0.id) && $0.isValid(duration: duration) }
        let texts = open.filter { $0.kind == .text }
        let wanted = open.filter { $0.kind != .text }
        let room = max(0, 20 - session.document.visualBlocks.count)
        let pictures = Array(wanted.prefix(room))
        let gate = RequestGate(limit: concurrentImages)
        var made: [Int: NativeEditorSession.PreparedOverlayPicture] = [:]
        await withTaskGroup(of: (Int, NativeEditorSession.PreparedOverlayPicture?).self) { group in
            for (index, row) in pictures.enumerated() {
                group.addTask {
                    await gate.enter()
                    let picture = await make(row, makeImage: makeImage, prepare: prepare)
                    await gate.leave()
                    return (index, picture)
                }
            }
            for await (index, picture) in group { made[index] = picture }
        }
        try Task.checkCancellation()
        let ready = pictures.indices.compactMap { made[$0] }
        try session.placeOverlayProposals(texts: texts, pictures: ready, plan: plan)
        let placed = open.filter { session.containsOverlayProposal($0.id) }
        return Outcome(placed: placed, failed: texts.count + pictures.count - placed.count, noRoom: wanted.count - pictures.count)
    }

    private static func make(_ row: OverlayProposal, makeImage: MakeImage, prepare: Prepare) async -> NativeEditorSession.PreparedOverlayPicture? {
        do {
            let assetID = row.kind == .image ? try await makeImage(row) : row.assetID
            guard let assetID else { return nil }
            return try await prepare(row, assetID)
        } catch { return nil }
    }

    /// Makes one planned picture with a transparent background and accepts it into the item's Visuals. Uses the
    /// same per-row request identity as the single "Review image" sheet, so a picture already asked for there (or
    /// by an interrupted run) is found again, not paid for again.
    static func makeImage(_ row: OverlayProposal, api: any KriaAPIClient, itemID: String, accountID: String) async throws -> String {
        let draft = GeneratedMediaDraft(capability: .image)
        draft.transparentBackground = true
        draft.prompt = row.prompt
        draft.title = row.title
        draft.configureRecovery(accountID: accountID, itemID: itemID, placementID: row.id)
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
            return assetID
        } catch {
            if GeneratedMediaRequestFailure.isDefiniteRejection(error) { draft.clearRecovery() }
            throw error
        }
    }

    /// Forgets each placed row's request, as the single sheet does once its picture is used.
    static func forgetRequests(of rows: [OverlayProposal], itemID: String, accountID: String) {
        for row in rows where row.kind == .image {
            let draft = GeneratedMediaDraft(capability: .image)
            draft.configureRecovery(accountID: accountID, itemID: itemID, placementID: row.id)
            draft.clearRecovery()
        }
    }
}
