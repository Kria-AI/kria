import Foundation

/// What the Intro styles panel shows.
enum IntroStylesState: Equatable {
    case idle
    case loading
    case ready(IntroStylesOffer)
    /// The route says there is nothing to offer (`reason` is its closed code), or this build cannot use the answer.
    case unavailable(reason: String?)
    /// The request failed; tapping the line tries again.
    case failed
}

// KRI-1633 intro styles on tap. Contract: docs/pipelines/intro-scene.md ("Intro styles on tap").
//
// The route computes and stores nothing. A tap on a look swaps the title rows in ONE undoable document change and
// the normal Save sends them, so the pick goes through every check an edit does (owner, baseline compare, 426 gates,
// the render-contract rebind). Her own edits after a pick are ordinary row edits and win over it.
extension NativeEditorSession {
    // MARK: Availability

    /// The title stack the editor holds right now: the rows of ONE title family (a row is a title line when its id is
    /// the family id or `<family>-line-N`), base line first. Read-only rows (the server's kill-switch shape), captions
    /// and removed rows never count.
    var introStyleTitleRows: [EditorTextElement] {
        let candidates = document.textElements.filter {
            !$0.isCaption && !$0.isReadOnly && $0.raw["removed"] != .bool(true) && IntroStyleFamily.family(of: $0.id) != nil
        }
        guard let family = IntroStyleFamily.ids.first(where: { family in candidates.contains { IntroStyleFamily.family(of: $0.id) == family } })
        else { return [] }
        return candidates.filter { IntroStyleFamily.family(of: $0.id) == family }
            .sorted { IntroStyleFamily.line(of: $0.id) < IntroStyleFamily.line(of: $1.id) }
    }

    /// The entry shows only when the server opened the capability for this build and variant (the key is present only
    /// when on), the Text lane is editable, and there is a title to restyle.
    var canOfferIntroStyles: Bool {
        guard !introStylesHidden, document.capabilities["intro_styles"]?.editable == true,
              cloudEditorUnavailableMessage == nil, canEdit(.text) else { return false }
        let rows = introStyleTitleRows
        guard !rows.isEmpty, rows.count <= IntroStyleFamily.maxRows else { return false }
        return rows.reduce(0) { $0 + $1.text.count } <= IntroStyleFamily.maxCharacters
    }

    /// True when `id` is a row the Style tab may offer intro styles for.
    func isIntroStyleTitleRow(_ id: String) -> Bool {
        canOfferIntroStyles && IntroStyleFamily.family(of: id) != nil
    }

    // MARK: Offer

    /// Identifies the title the offer was built for: the baseline and her words and window. An offer for anything
    /// else is dropped, never shown.
    func introStylesContext() -> String {
        let rows = introStyleTitleRows.map { "\($0.id)\u{1}\($0.text)\u{1}\($0.startS)\u{1}\($0.endS)" }.joined(separator: "\u{2}")
        return document.revision.baseGeneration + "\u{3}" + rows
    }

    /// KRI-1787: the `IntroStylesStore` key for a title of this account's item and variant; nil without a target.
    func introStylesStoreKey(_ context: String) -> String? {
        introStylesScope.map { $0 + "\u{5}" + context }
    }

    /// The answer the phone already has for the title on screen (a prefetch, or an earlier open).
    func storedIntroStyles(context: String? = nil) -> IntroStylesOffer.Parsed? {
        introStylesStoreKey(context ?? introStylesContext()).flatMap { IntroStylesStore.shared.answer(for: $0) }
    }

    /// What the panel shows when there is no offer for the title on screen: a stored "nothing to offer" at once,
    /// else the request's own state.
    var introStylesPanelState: IntroStylesState {
        if case .unavailable(let reason)? = storedIntroStyles() { return .unavailable(reason: reason) }
        return introStylesState
    }

    /// KRI-1787: fetches the looks before she taps "Try intro styles", and draws their stills, quietly: nothing on screen
    /// changes, and a failure is forgotten (the panel asks again, and says so, when it opens). Asks the route at most
    /// once per title and at most every `introStylesPrefetchInterval` seconds; never while a request is out.
    /// Returns the work it started (drawing stills, or the request then the stills), nil when there was nothing to do.
    @discardableResult
    func prepareIntroStyles(projectID: UUID?) -> Task<Void, Never>? {
        guard canOfferIntroStyles, let scope = introStylesScope else { return nil }
        let context = introStylesContext()
        if let offer = introStylesCurrentOffer {
            return Task { await IntroStylePreviewStore.shared.prepare(offer, scope: scope, projectID: projectID) }
        }
        guard storedIntroStyles(context: context) == nil, introStylesLoadContext == nil else { return nil }
        if let last = introStylesLastPrefetch, Date().timeIntervalSince(last) < Self.introStylesPrefetchInterval { return nil }
        introStylesLastPrefetch = Date()
        return Task {
            await requestIntroStyles(context: context, shown: false)
            if case .offer(let offer)? = storedIntroStyles(context: context) {
                await IntroStylePreviewStore.shared.prepare(offer, scope: scope, projectID: projectID)
            }
        }
    }

    /// The route allows 10 requests a minute per address and 60 an hour per account; a prefetch takes at most one of
    /// them every this many seconds, so her own taps keep their room.
    static let introStylesPrefetchInterval: TimeInterval = 10

    /// The panel's ask (its `.task`, and the retry line with `force`): the stored answer at once; the request already out
    /// for this title, now shown as loading; or a new request. Nothing is stored on the server; an answer for a title
    /// that changed meanwhile is kept for that title and not shown.
    func loadIntroStyles(force: Bool = false) async {
        guard canOfferIntroStyles else { introStylesState = .idle; return }
        let context = introStylesContext()
        if !force {
            if case .ready = introStylesState, introStylesOfferContext == context { return }
            if let stored = storedIntroStyles(context: context) {
                show(stored, for: context)
                return
            }
            if introStylesLoadContext == context {
                introStylesLoadShown = true
                if introStylesState != .loading { introStylesState = .loading }
                return
            }
        }
        // Its own task: closing the panel mid-request no longer throws the answer away; it is stored for the next open.
        await Task { await self.requestIntroStyles(context: context, shown: true) }.value
    }

    private func show(_ answer: IntroStylesOffer.Parsed, for context: String) {
        switch answer {
        case .offer(let offer):
            introStylesOfferContext = context
            introStylesState = .ready(offer)
        case .unavailable(let reason):
            introStylesOfferContext = nil
            introStylesState = .unavailable(reason: reason)
        }
    }

    /// Asks the route for the looks of `context`'s title. `shown` is false for a prefetch: its answer is stored, and
    /// shown only if the panel opened on it meanwhile; its failure is shown only then too.
    private func requestIntroStyles(context: String, shown: Bool) async {
        guard let transport = introStylesAPI else {
            if shown { introStylesState = .failed }
            return
        }
        let key = introStylesStoreKey(context)
        let rows = introStyleTitleRows.map { document.textRowJSON($0) }
        let request = IntroStylesRequest(baseGeneration: document.revision.baseGeneration, titleRows: rows)
        introStylesLoadID += 1
        let id = introStylesLoadID
        introStylesLoadContext = context
        introStylesLoadShown = shown
        if shown { introStylesState = .loading }
        do {
            let response = try await Perf.measureAsync("introStyles.fetch") { try await transport(request) }
            let answer = IntroStylesOffer.parse(response.json)
            // Kept for the title it was built for, whatever is on screen now.
            if let key { IntroStylesStore.shared.store(answer, for: key) }
            guard introStylesLoadID == id else { return }
            introStylesLoadContext = nil
            guard introStylesLoadShown, introStylesContext() == context else { return }
            show(answer, for: context)
        } catch {
            guard introStylesLoadID == id else { return }
            introStylesLoadContext = nil
            // Nobody saw this wait (a prefetch), or the panel went away mid-request: nothing to show.
            guard introStylesLoadShown, !Task.isCancelled, !(error is CancellationError) else {
                if case .loading = introStylesState { introStylesState = .idle }
                if case .hidden = IntroStylesFailure.from(error) { introStylesHidden = true }
                return
            }
            introStylesOfferContext = nil
            switch IntroStylesFailure.from(error) {
            case .hidden:
                introStylesHidden = true
                introStylesState = .idle
            case .unavailable:
                introStylesState = .unavailable(reason: nil)
            case .newerVersion:
                // A newer version was saved elsewhere: load it (her unsaved edits stay on top); the panel offers a retry.
                introStylesState = .failed
                _ = reloadLatestAfterPreviewConflict(error)
            case .retry:
                introStylesState = .failed
            }
        }
    }

    /// The looks, only while they are for the title on screen: the offer shown, else the one the phone already has.
    var introStylesCurrentOffer: IntroStylesOffer? {
        let context = introStylesContext()
        if case .ready(let offer) = introStylesState, introStylesOfferContext == context { return offer }
        if case .offer(let offer)? = storedIntroStyles(context: context) { return offer }
        return nil
    }

    /// The option whose rows are the title right now (a pick, or the title as it was when no pick has happened), and
    /// whose cards are the intro cards on screen: her edit to any line, or a card she moved or deleted, leaves nothing
    /// selected.
    func introStyleSelectedKey(in offer: IntroStylesOffer) -> String? {
        let now = introStyleTitleRows
        let cards = document.mediaOverlays.filter { IntroStyleCard.isCardID($0.id) }
        return offer.options.first { option in
            EditorDocument.textElements(fromRows: option.rows) == now && cards.count == option.cards.count
                && option.cards.allSatisfy { card in cards.contains { card.isPlaced(as: $0) } }
        }?.key
    }

    // MARK: Apply

    /// Puts `option.rows` in the title's place and `option.cards` in place of every intro card as ONE undoable change,
    /// raw: no `source_params` key is dropped on the way. Removes every row of the offer's title family that is in the
    /// document now (the stack on screen, whether it is the title as loaded or an earlier pick, even one made before the
    /// panel was closed and opened again), never a protected row, and clears any pending deletion of an id the look puts
    /// back (Save would drop that line or card). Her own cards keep their place, before the look's. Returns false,
    /// changing nothing, when the offer no longer fits the document or the cards would land in a locked lane.
    @discardableResult
    func applyIntroStyle(_ option: IntroStylesOffer.Option) -> Bool {
        guard canOfferIntroStyles, let offer = introStylesCurrentOffer, offer.options.contains(option) else { return false }
        let incoming = EditorDocument.textElements(fromRows: option.rows)
        guard incoming.count == option.rows.count, !incoming.isEmpty,
              incoming.allSatisfy({ IntroStyleFamily.family(of: $0.id) == offer.titleFamily }) else { return false }
        let incomingIDs = Set(incoming.map(\.id))
        let onScreen = introStyleTitleRows.map(\.id)
        let removable = Set(offer.replaceIDs).union(onScreen).union(incomingIDs)
            .filter { IntroStyleFamily.family(of: $0) == offer.titleFamily }
        // A protected title row cannot be replaced: refuse the whole change rather than half apply it.
        if document.textElements.contains(where: { removable.contains($0.id) && $0.isReadOnly }) { return false }
        let cards = option.cards.map(\.overlay)
        let cardIDs = Set(cards.map(\.id))
        let touchesCards = !cards.isEmpty || document.mediaOverlays.contains { IntroStyleCard.isCardID($0.id) }
        if touchesCards, !canEdit(.mediaOverlays) { return false }
        let applied = transactDocument(sections: [.text, .mediaOverlays]) { doc in
            let first = doc.textElements.firstIndex { removable.contains($0.id) }
            let position = first.map { doc.textElements[..<$0].filter { !removable.contains($0.id) }.count } ?? doc.textElements.count
            doc.textElements.removeAll { removable.contains($0.id) }
            doc.textElements.insert(contentsOf: incoming, at: min(position, doc.textElements.count))
            doc.mediaOverlays.removeAll { IntroStyleCard.isCardID($0.id) }
            doc.mediaOverlays.append(contentsOf: cards)
            doc.deletions.removeAll {
                ($0.kind == "text" && incomingIDs.contains($0.id)) || ($0.kind == "media_overlay" && cardIDs.contains($0.id))
            }
        }
        guard applied else { return false }
        // The offer may be the stored one (a prefetch): it is the shown one from here, for the title it just set.
        introStylesState = .ready(offer)
        introStylesOfferContext = introStylesContext()
        replayIntroStyle(titleID: incoming[0].id)
        return true
    }

    /// The tapped look plays from the title's start, so she sees it in the editor's own player.
    private func replayIntroStyle(titleID: String) {
        guard let start = introStyleStartTime(titleID: titleID) else { return }
        seek(to: start)
        if !isPlaying { togglePlayback() }
    }
}
