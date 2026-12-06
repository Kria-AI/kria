import Foundation

/// What the creator has tapped in the pick step. Nothing is in it until they do.
struct OverlaySelection: Equatable {
    /// Rows picked as they are: a text, a library picture, a made AI picture, or a photo row's "AI picture" tile.
    var rows: Set<String> = []
    /// Row id to its picked real photos, in the order they were tapped.
    var photos: [String: [OverlayPhoto]] = [:]

    var hasPhotos: Bool { photos.values.contains { !$0.isEmpty } }

    func contains(_ photo: OverlayPhoto, row: String) -> Bool { photos[row]?.contains { $0.id == photo.id } == true }

    mutating func toggle(row: String) {
        if rows.remove(row) == nil { rows.insert(row) }
    }

    mutating func toggle(_ photo: OverlayPhoto, row: String) {
        var picked = photos[row] ?? []
        if let index = picked.firstIndex(where: { $0.id == photo.id }) { picked.remove(at: index) } else { picked.append(photo) }
        photos[row] = picked.isEmpty ? nil : picked
    }
}

/// What the pick step offers for one plan, read from the plan, the edit, the pictures made so far and the pick.
/// Text and library pictures need no making; a planned picture is a choice once it is made. A row about a named
/// person or place offers real photos at once, and its AI picture is made only when its tile is picked.
@MainActor struct OverlayChoices {
    /// A row's pictures follow each other inside its window, each at least this long.
    static let minimumPartS = 0.101

    /// Planned pictures still to make. Only those the edit has room for: a picture with no room is never paid for.
    let toMake: [OverlayProposal]
    /// Rows that can be picked now, in plan order. Photo rows are not among them.
    let ready: [OverlayProposal]
    /// Rows that offer real photos, in plan order.
    let photoRows: [OverlayProposal]
    /// Visuals the edit can still hold.
    let room: Int
    /// Pictures past that room.
    let noRoom: Int
    private let made: [String: String]

    /// `made` is row id to the asset id of its picture (`OverlayBatch.madePictures`).
    init(plan: OverlayPlan, session: NativeEditorSession, made: [String: String], selection: OverlaySelection = .init()) {
        let duration = session.overlayBaseDuration
        let open = plan.overlays.filter { !session.containsOverlayProposal($0.id) && $0.isValid(duration: duration) }
        let pictures = open.filter { $0.kind != .text }
        let room = OverlayBatch.room(in: session)
        self.room = room
        self.made = made
        noRoom = max(0, pictures.count - room)
        toMake = pictures.filter { !$0.offersPhotos || selection.rows.contains($0.id) }.prefix(room)
            .filter { $0.kind == .image && made[$0.id] == nil }
        photoRows = open.filter(\.offersPhotos)
        ready = open.filter {
            switch $0.kind {
            case .text: session.canEdit(.text)
            case .image: !$0.offersPhotos && made[$0.id] != nil
            case .libraryAsset: true
            }
        }
    }

    func picked(_ ids: Set<String>) -> [OverlayProposal] { ready.filter { ids.contains($0.id) } }

    /// Visuals the pick would add to the edit.
    func pictureCount(_ selection: OverlaySelection) -> Int {
        picked(selection.rows).filter { $0.kind != .text }.count
            + photoRows.reduce(0) { $0 + pictureCount($1, selection) }
    }

    private func pictureCount(_ row: OverlayProposal, _ selection: OverlaySelection) -> Int {
        (selection.photos[row.id]?.count ?? 0) + (selection.rows.contains(row.id) ? 1 : 0)
    }

    /// Things "Place" would put in the edit.
    func count(_ selection: OverlaySelection) -> Int {
        pictureCount(selection) + picked(selection.rows).filter { $0.kind == .text }.count
    }

    /// A picked AI picture of a photo row that is still to be made. Nothing is placed until it is.
    func awaitsMaking(_ selection: OverlaySelection) -> Bool {
        photoRows.contains { selection.rows.contains($0.id) && made[$0.id] == nil }
    }

    /// Text takes no room; a picture can be added to the pick only while the edit can still hold it.
    func canPick(_ row: OverlayProposal, in selection: OverlaySelection) -> Bool {
        if selection.rows.contains(row.id) || row.kind == .text { return true }
        if row.offersPhotos { return hasSpace(for: row, selection) }
        return pictureCount(selection) < room
    }

    func canPick(_ photo: OverlayPhoto, of row: OverlayProposal, in selection: OverlaySelection) -> Bool {
        selection.contains(photo, row: row.id) || hasSpace(for: row, selection)
    }

    private func hasSpace(for row: OverlayProposal, _ selection: OverlaySelection) -> Bool {
        pictureCount(selection) < room && pictureCount(row, selection) < max(1, Int((row.endS - row.startS) / Self.minimumPartS))
    }

    /// "Select all": every text, and pictures in plan order up to the room left. Never a real photo, nor anything
    /// else of a named person's or place's row: those are picked one tap at a time.
    func allPick(beside selection: OverlaySelection = .init()) -> Set<String> {
        var kept = OverlaySelection(rows: selection.rows.intersection(photoRows.map(\.id)), photos: selection.photos)
        return ready.reduce(into: []) { ids, row in
            if canPick(row, in: kept) { ids.insert(row.id); kept.rows.insert(row.id) }
        }
    }

    /// The pick as placements: plain rows as they are, and each photo row's pictures one after another across its
    /// window, in the order the photos were tapped, then the AI picture. The first keeps the row's id.
    func placements(_ selection: OverlaySelection, isTaken: (String) -> Bool) -> [OverlayPlacement] {
        var placements = picked(selection.rows).map { OverlayPlacement(proposal: $0, source: .own) }
        for row in photoRows {
            var sources = (selection.photos[row.id] ?? []).map(OverlayPlacement.Source.photo)
            if selection.rows.contains(row.id), let assetID = made[row.id] { sources.append(.made(assetID)) }
            let length = (row.endS - row.startS) / Double(max(1, sources.count))
            for (index, source) in sources.enumerated() {
                var id = row.id
                if index > 0 {
                    let stable = row.partID(source.key).uuidString
                    id = isTaken(stable) ? UUID().uuidString : stable
                }
                placements.append(.init(proposal: row.part(
                    id: id, startS: row.startS + Double(index) * length,
                    endS: index == sources.count - 1 ? row.endS : row.startS + Double(index + 1) * length), source: source))
            }
        }
        return placements.sorted { $0.proposal.startS < $1.proposal.startS }
    }
}

/// One thing the pick puts in the edit, and where its picture comes from.
struct OverlayPlacement {
    enum Source: Equatable {
        /// The row's own text, library asset or made picture.
        case own
        case photo(OverlayPhoto)
        /// A photo row's AI picture.
        case made(String)

        var key: String {
            switch self {
            case .own: "own"
            case .photo(let photo): "photo/" + photo.id
            case .made: "ai"
            }
        }
    }

    let proposal: OverlayProposal
    let source: Source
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

    static let concurrentPhotos = 3

    /// A picked photo brought into the item's Visuals.
    struct ImportedPhoto: Sendable {
        let assetID: String
        let fellBackToCard: Bool
    }

    typealias ImportPhoto = @MainActor @Sendable (OverlayProposal, OverlayPhoto) async throws -> ImportedPhoto

    /// Brings the picked photos into the item's Visuals, then places the whole pick as ONE undoable change, or
    /// nothing. Returns how many cut-outs became cards. A photo already uploaded is found again on a retry.
    static func place(_ placements: [OverlayPlacement], plan: OverlayPlan, session: NativeEditorSession, made: [String: String],
                      importPhoto: @escaping ImportPhoto, prepare: Prepare? = nil) async throws -> Int {
        // Checked before anything is downloaded or uploaded.
        guard plan.baseGeneration == session.document.revision.baseGeneration,
              try session.overlayDocumentFingerprint() == plan.documentFingerprint,
              placements.filter({ $0.proposal.kind != .text }).count <= room(in: session) else { throw APIError.unsupported }
        var made = made
        for placement in placements {
            if case .made(let assetID) = placement.source { made[placement.proposal.id] = assetID }
        }
        let photos = placements.compactMap { placement -> (OverlayProposal, OverlayPhoto)? in
            if case .photo(let photo) = placement.source { (placement.proposal, photo) } else { nil }
        }
        let gate = RequestGate(limit: concurrentPhotos)
        var imported = 0, fellBack = 0
        await withTaskGroup(of: (String, ImportedPhoto?).self) { group in
            for (row, photo) in photos {
                group.addTask {
                    await gate.enter()
                    let result = try? await importPhoto(row, photo)
                    await gate.leave()
                    return (row.id, result)
                }
            }
            for await (id, result) in group {
                guard let result else { continue }
                made[id] = result.assetID
                imported += 1
                if result.fellBackToCard { fellBack += 1 }
            }
        }
        try Task.checkCancellation()
        guard imported == photos.count else { throw PlaceError.notAdded(photos.count - imported) }
        try await place(placements.map(\.proposal), plan: plan, session: session, made: made, prepare: prepare)
        return fellBack
    }

    /// Downloads one photo, cuts it out when asked, and uploads it into the item's Visuals.
    static func importPhoto(_ row: OverlayProposal, _ photo: OverlayPhoto, style: OverlayPhotoStyle, lifter: any SubjectLifting,
                            session: NativeEditorSession, api: any KriaAPIClient) async throws -> ImportedPhoto {
        guard let target = session.overlayPhotoUploadTarget, let subject = row.photoSubject else { throw APIError.unsupported }
        let data = try await Perf.measureAsync("overlay.photo.download") { try await WikimediaPhotos.data(from: photo.photoURL) }
        let file = try await Perf.measureAsync("overlay.photo.prepare") {
            try await OverlayPhotoFile.make(data, subject: subject.name, style: style, lifter: lifter)
        }
        let assetID = try await OverlayPhotoUpload.upload(file, uploads: target.uploads, api: api,
                                                          projectID: target.projectID, itemID: target.itemID)
        return .init(assetID: assetID, fellBackToCard: file.fellBackToCard)
    }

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
                    spokenAnchor: row.spokenQuote, transparentBackground: true, editableTitle: row.title))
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
