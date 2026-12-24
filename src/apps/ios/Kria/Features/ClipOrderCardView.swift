import SwiftUI

/// What the chat hands the strip for the newest clip-order card in the thread. `interactive` is false once a video
/// exists (the timeline owns the order). `confirm` sends the whole order the creator sees. `previous` is the card
/// before this one, the base for each moved clip's "was N".
struct ClipOrderStripInput {
    let card: ClipOrderCard
    let previous: ClipOrderCard?
    let coordinator: ClipOrderCoordinator
    let interactive: Bool
    /// The pictures this card's clips show: the thread's media plus the pool photos and videos it names
    /// (`asset-<uuid>`), which only the plan item's Visuals know (`ClipPoolPreviews`).
    let media: [CreationAttachedMedia]
    let pool: ClipPoolPreviews
    /// KRI-1862: a decision on the create card is in flight; "Use this order" and "Edit order" wait for it.
    var busy = false
    let confirm: (_ order: [String], _ moved: Set<String>) -> Void
}

extension ClipOrderCard {
    /// Whether the card names a pool photo or video, which the iPhone has to look up (`ClipPoolPreviews`).
    var namesPoolMedia: Bool { items.contains { $0.mediaID.hasPrefix("asset-") } }

    func attached(_ id: String, in media: [CreationAttachedMedia]) -> CreationAttachedMedia {
        media.first { $0.id == id }
            ?? CreationAttachedMedia(id: id, filename: "", kind: item(id)?.isPhoto == true ? "image" : "video", previewURL: nil)
    }
}

/// KRI-1591: the decided clip order under the draft message: a scroller of numbered clips (tap one to see it large),
/// then "Use this order" and "Edit order".
struct ClipOrderStripCard: View {
    let card: ClipOrderCard
    let previous: ClipOrderCard?
    @ObservedObject var coordinator: ClipOrderCoordinator
    let interactive: Bool
    let media: [CreationAttachedMedia]
    @ObservedObject var pool: ClipPoolPreviews
    let projectID: UUID?
    let busy: Bool
    let confirm: (_ order: [String], _ moved: Set<String>) -> Void

    init(_ input: ClipOrderStripInput, projectID: UUID?) {
        card = input.card
        previous = input.previous
        coordinator = input.coordinator
        interactive = input.interactive
        media = input.media
        pool = input.pool
        self.projectID = projectID
        busy = input.busy
        confirm = input.confirm
    }

    @ScaledMetric(relativeTo: .caption) private var tileWidth: CGFloat = 72
    @ScaledMetric(relativeTo: .caption) private var captionSlot: CGFloat = 20
    /// The least room a part name gets when its part is only a clip or two long.
    @ScaledMetric(relativeTo: .caption) private var partCaptionMinWidth: CGFloat = 136
    private let tileSpacing: CGFloat = 6

    var body: some View {
        let shown = coordinator.display(for: card)
        let canEdit = interactive && card.allowsEditing
        let phase = ClipOrderCoordinator.phase(
            status: coordinator.status, confirmed: card.confirmed && shown.order == card.orderedMediaIDs, rebased: card.rebased,
            order: shown.order, failure: String(localized: "Kria couldn’t save this order. Try again."))
        let base = coordinator.showsPending(for: card) ? card.orderedMediaIDs : previous?.orderedMediaIDs
        let was = ClipOrderWas.positions(base: base, order: shown.order, moved: shown.moved)
        let headings = ClipOrderParts.headings(order: shown.order, card: card)
        let hasParts = headings.contains { $0 != nil }
        KriaQuestionCard {
            header(count: shown.order.count, moved: shown.moved.count)
            ScrollView(.horizontal, showsIndicators: false) {
                LazyHStack(alignment: .top, spacing: tileSpacing) {
                    ForEach(Array(shown.order.enumerated()), id: \.element) { index, id in
                        tile(id, number: index + 1, total: shown.order.count, moved: shown.moved.contains(id), was: was[id],
                             part: partLayout(index: index, headings: headings), showsPartSlot: hasParts)
                    }
                }
                .frame(height: tileWidth * 1.5 + (was.isEmpty ? 0 : captionSlot) + (hasParts ? captionSlot : 0))
            }
            .contentMargins(.horizontal, 16, for: .scrollContent)
            .padding(.horizontal, -16)
            .excludesDrawerGesture()
            .accessibilityIdentifier("clip-order-tiles")
            if card.namesPoolMedia, pool.status == .failed {
                ClipPreviewsFailedNotice(identifier: "clip-order-previews-failed", retry: pool.retry)
            }
            if canEdit {
                actions(shown: shown, phase: phase)
            } else {
                Text("The order that plays")
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("clip-order-readonly")
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityValue(shown.order.joined(separator: ","))
        .accessibilityIdentifier("clip-order-strip")
    }

    private func header(count: Int, moved: Int) -> some View {
        let clips = String(localized: "\(count) clips")
        return VStack(alignment: .leading, spacing: 2) {
            Text("Clip order")
                .kriaType(.heading).foregroundStyle(KriaColor.ink)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier("clip-order-header")
            Text(moved > 0 ? clips + " · " + String(localized: "\(moved) moved") : clips)
                .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                .accessibilityIdentifier("clip-order-count")
        }
    }

    /// What a tile draws for its story part: the name when it starts one, how wide that name may run (its part's
    /// tiles, at least `partCaptionMinWidth`), and the gaps that set a part off from its neighbours.
    private struct PartLayout {
        var title: String?
        var captionWidth: CGFloat = 0
        var leadingGap: CGFloat = 0
        var trailingRoom: CGFloat = 0
    }

    private func partLayout(index: Int, headings: [String?]) -> PartLayout {
        var start = index
        while start > 0, headings[start] == nil { start -= 1 }
        var end = index
        while end + 1 < headings.count, headings[end + 1] == nil { end += 1 }
        let span = CGFloat(end - start + 1) * tileWidth + CGFloat(end - start) * tileSpacing
        let named = headings[start] != nil
        return PartLayout(
            title: headings[index], captionWidth: max(span, partCaptionMinWidth),
            leadingGap: index == start && index > 0 ? 10 : 0,
            trailingRoom: named && index == end ? max(0, partCaptionMinWidth - span) : 0)
    }

    private func tile(_ id: String, number: Int, total: Int, moved: Bool, was: Int?, part: PartLayout, showsPartSlot: Bool) -> some View {
        let item = card.item(id)
        let label = item.map { ClipOrderLabel.text($0, number: number) } ?? String(localized: "Clip \(number)")
        let words = label == String(localized: "Clip \(number)") ? nil : label
        let isPhoto = item?.isPhoto == true
        return VStack(spacing: 4) {
            if showsPartSlot {
                Group {
                    if let title = part.title {
                        Text(title)
                            .kriaType(.caption).fontWeight(.semibold).foregroundStyle(KriaColor.ink)
                            .lineLimit(1)
                            .frame(width: part.captionWidth, alignment: .leading)
                            .accessibilityAddTraits(.isHeader)
                            .accessibilityIdentifier("clip-order-part-\(id)")
                    } else {
                        Color.clear.accessibilityHidden(true)
                    }
                }
                .frame(width: tileWidth, height: captionSlot - 4, alignment: .leading)
            }
            Button {
                guard let item else { return }
                var instant = Transaction(); instant.disablesAnimations = true
                withTransaction(instant) {
                    coordinator.preview = ClipOrderPreviewSeed(item: item, number: number, total: total, was: was)
                }
            } label: {
                ClipThumbnailView(media: card.attached(id, in: media), position: number, projectID: projectID, name: label,
                                  variant: .thumb, onImageFailed: pool.imageFailed(mediaID:))
                    .frame(width: tileWidth, height: tileWidth * 1.5)
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(alignment: .topLeading) { NumberBadge(number: number, moved: moved).padding(6) }
                    .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            .buttonStyle(.plain)
            .accessibilityLabel(isPhoto ? String(localized: "Clip \(number), photo, open preview") : String(localized: "Clip \(number), open preview"))
            .accessibilityValue(words ?? "")
            .accessibilityIdentifier("clip-order-tile-\(id)")
            if let was {
                Text(ClipOrderWas.text(was))
                    .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    .lineLimit(1).minimumScaleFactor(0.8)
                    .accessibilityIdentifier("clip-order-moved-\(id)")
            }
        }
        .frame(width: tileWidth)
        .padding(.leading, part.leadingGap).padding(.trailing, part.trailingRoom)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("clip-order-card-\(id)")
    }

    @ViewBuilder private func actions(shown: (order: [String], moved: Set<String>), phase: AskPhase<[String]>) -> some View {
        VStack(spacing: 8) {
            switch phase {
            case .failed(let text):
                KriaInlineFailure(text: text).accessibilityIdentifier("clip-order-failed")
            case .stale:
                KriaInlineNotice(text: String(localized: "The order changed while you were editing. Your move was applied on top."))
                    .accessibilityIdentifier("clip-order-notice")
            default:
                EmptyView()
            }
            primary(shown: shown, phase: phase)
                .disabled(busy)
            Button("Edit order") {
                coordinator.sheet = ClipOrderSheetSeed(card: card, order: shown.order)
            }
            .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium, fullWidth: true))
            .disabled(busy)
            .accessibilityIdentifier("clip-order-change")
        }
    }

    @ViewBuilder private func primary(shown: (order: [String], moved: Set<String>), phase: AskPhase<[String]>) -> some View {
        switch phase {
        case .answered:
            KriaAnsweredReceipt(text: String(localized: "Order confirmed"))
                .accessibilityIdentifier("clip-order-receipt")
        case .submitting:
            Button("Sending order") {}
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: true))
                .accessibilityIdentifier("clip-order-use")
        case .failed:
            Button("Try again") { confirm(shown.order, shown.moved) }
                .buttonStyle(KriaButtonStyle(role: .ink, fullWidth: true))
                .accessibilityIdentifier("clip-order-use")
        case .open, .stale:
            Button("Use this order") { confirm(shown.order, shown.moved) }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                .accessibilityIdentifier("clip-order-use")
        }
    }
}

/// The position badge on a clip's top-left corner: ink when the creator moved the clip, white otherwise.
private struct NumberBadge: View {
    let number: Int
    let moved: Bool
    var body: some View {
        Text(verbatim: "\(number)")
            .kriaType(.caption).fontWeight(.semibold).foregroundStyle(moved ? Color.white : KriaColor.ink)
            .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
            .frame(minWidth: 22, minHeight: 22).padding(.horizontal, 2)
            .background(moved ? KriaColor.ink : Color.white, in: Capsule())
            .accessibilityHidden(true)
    }
}

/// The badge that says where a clip's place came from.
private struct OriginBadge: View {
    let origin: ClipOrderCard.Origin
    var body: some View {
        let yours = origin == .yours
        Text(title)
            .kriaType(.caption).foregroundStyle(yours ? KriaColor.ink : KriaColor.mutedInk)
            .padding(.horizontal, 8).padding(.vertical, 2)
            .background(yours ? KriaColor.sky : KriaColor.fill, in: Capsule())
    }

    private var title: String {
        switch origin {
        case .yours: String(localized: "Your order")
        case .upload: String(localized: "Upload order")
        case .ai: String(localized: "AI order")
        }
    }
}

/// "Reorder clips": every clip in play order. Drag to reorder (or use the Move up / Move down actions), tap a
/// thumbnail to see that clip larger, "Use this order" sends the whole order once. Closing sends nothing.
struct ClipOrderSheet: View {
    let seed: ClipOrderSheetSeed
    let media: [CreationAttachedMedia]
    @ObservedObject var pool: ClipPoolPreviews
    let projectID: UUID?
    let confirm: (_ order: [String], _ moved: Set<String>) -> Void
    let close: () -> Void
    @State private var draft: ClipOrderDraft
    @State private var previewID: String?
    @ScaledMetric(relativeTo: .body) private var thumbWidth: CGFloat = 44

    init(seed: ClipOrderSheetSeed, media: [CreationAttachedMedia], pool: ClipPoolPreviews, projectID: UUID?,
         confirm: @escaping (_ order: [String], _ moved: Set<String>) -> Void, close: @escaping () -> Void) {
        self.seed = seed
        self.media = media
        self.pool = pool
        self.projectID = projectID
        self.confirm = confirm
        self.close = close
        _draft = State(initialValue: ClipOrderDraft(order: seed.order))
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            if seed.card.namesPoolMedia, pool.status == .failed {
                ClipPreviewsFailedNotice(identifier: "clip-order-sheet-previews-failed", retry: pool.retry)
                    .padding(.horizontal, 24).padding(.bottom, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            list
        }
        .background(KriaColor.paper)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Button("Use this order") { confirm(draft.order, draft.moved) }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                .accessibilityIdentifier("clip-order-sheet-use")
                .padding(.horizontal, 24).padding(.top, 12).padding(.bottom, 16)
                .frame(maxWidth: .infinity)
                .background(KriaColor.paper)
        }
        .accessibilityHidden(previewID != nil)
        .overlay {
            if let previewID, let item = seed.card.item(previewID) {
                ClipOrderLargePreview(
                    media: attached(previewID), item: item, number: draft.position(of: previewID) ?? item.position,
                    total: draft.order.count, was: draft.was(previewID), projectID: projectID, close: { self.previewID = nil })
                    .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.18), value: previewID)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("clip-order-sheet")
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Reorder clips").kriaType(.title).foregroundStyle(KriaColor.ink)
                    .accessibilityAddTraits(.isHeader)
                Text("\(draft.order.count) clips").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("clip-order-sheet-count")
            }
            Spacer(minLength: 0)
            Button(action: close) { Image(systemName: "xmark").font(.system(size: 17, weight: .semibold)) }
                .buttonStyle(.kriaIcon)
                .accessibilityLabel("Close")
                .accessibilityIdentifier("clip-order-sheet-close")
        }
        .padding(.horizontal, 24).padding(.top, 16).padding(.bottom, 8)
    }

    // A List gives real drag-to-reorder (`onMove`) and scrolls itself, so 19 or 40 clips just work.
    private var list: some View {
        let headings = Dictionary(uniqueKeysWithValues: zip(draft.order, ClipOrderParts.headings(order: draft.order, card: seed.card)))
        return List {
            ForEach(draft.order, id: \.self) { id in
                row(id, heading: headings[id] ?? nil)
                    .listRowInsets(EdgeInsets(top: 6, leading: 24, bottom: 6, trailing: 12))
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }
            .onMove { source, destination in
                guard let first = source.min(), draft.order.indices.contains(first) else { return }
                reorder(draft.order[first]) { $0.move(from: source, to: destination) }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .environment(\.editMode, .constant(.active))
        .accessibilityValue(draft.order.joined(separator: ","))
        .accessibilityIdentifier("clip-order-sheet-list")
    }

    private func attached(_ id: String) -> CreationAttachedMedia { seed.card.attached(id, in: media) }

    /// Applies a reorder and tells VoiceOver where the clip ended up (the row moves, so focus alone says little).
    private func reorder(_ id: String, _ change: (inout ClipOrderDraft) -> Void) {
        change(&draft)
        let number = seed.card.item(id)?.position ?? 0
        let position = draft.position(of: id) ?? 0
        UIAccessibility.post(notification: .announcement,
                             argument: String(localized: "Clip \(number) moved to position \(position) of \(draft.order.count)"))
    }

    private func row(_ id: String, heading: String?) -> some View {
        let item = seed.card.item(id)
        let position = draft.position(of: id) ?? 0
        let label = item.map { ClipOrderLabel.text($0, number: position) } ?? String(localized: "Clip \(position)")
        let was = draft.was(id)
        let origin = was == nil ? item?.source.origin : nil
        return VStack(alignment: .leading, spacing: 6) {
            if let heading {
                Text(heading)
                    .kriaType(.label).fontWeight(.semibold).foregroundStyle(KriaColor.ink)
                    .lineLimit(2).multilineTextAlignment(.leading)
                    .padding(.top, position > 1 ? 8 : 0)
                    .accessibilityAddTraits(.isHeader)
                    .accessibilityIdentifier("clip-order-sheet-part-\(id)")
            }
            HStack(spacing: 12) {
                Button { previewID = id } label: {
                    ClipThumbnailView(media: attached(id), position: position, projectID: projectID, name: label,
                                      variant: .thumb, onImageFailed: pool.imageFailed(mediaID:))
                        .frame(width: thumbWidth, height: thumbWidth * 58 / 44)
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(String(localized: "Preview \(label)"))
                .accessibilityHint(String(localized: "Shows this clip larger"))
                .accessibilityIdentifier("clip-order-thumb-\(id)")
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: "\(position)  \(label)")
                        .kriaType(.button).foregroundStyle(KriaColor.ink)
                        .lineLimit(2).multilineTextAlignment(.leading)
                    if let was {
                        Text(ClipOrderWas.text(was)).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                            .accessibilityIdentifier("clip-order-sheet-was-\(id)")
                    } else if let origin {
                        OriginBadge(origin: origin)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
                .accessibilityLabel(rowLabel(label: label, position: position, origin: origin, was: was, isPhoto: item?.isPhoto == true, part: item?.part))
                // The actions sit on this element, which is a real accessibility element (a container's are never exposed).
                .accessibilityAction(named: "Move up") { if draft.canMoveUp(id) { reorder(id) { $0.moveUp(id) } } }
                .accessibilityAction(named: "Move down") { if draft.canMoveDown(id) { reorder(id) { $0.moveDown(id) } } }
                .accessibilityIdentifier("clip-order-row-\(id)")
            }
        }
    }

    private func rowLabel(label: String, position: Int, origin: ClipOrderCard.Origin?, was: Int?, isPhoto: Bool, part: String?) -> String {
        var text = String(localized: "\(label), position \(position) of \(draft.order.count)")
        if isPhoto { text += ", " + String(localized: "Photo") }
        if let part { text += ", " + part }
        if let was { return text + ", " + ClipOrderWas.text(was) }
        switch origin {
        case .yours: return text + ", " + String(localized: "Your order")
        case .upload: return text + ", " + String(localized: "Upload order")
        case .ai: return text + ", " + String(localized: "AI order")
        case nil: return text
        }
    }
}

/// The honest line under a strip or a list when the pictures could not be read: what failed, and a way to try again.
struct ClipPreviewsFailedNotice: View {
    /// The line carries this identifier and its button `<identifier>-retry`.
    let identifier: String
    let retry: () -> Void

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) { text; button }
            VStack(alignment: .leading, spacing: 6) { text; button }
        }
    }

    private var text: some View {
        Text("Some previews didn’t load.").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            .accessibilityIdentifier(identifier)
    }

    private var button: some View {
        Button("Try again", action: retry)
            .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
            .accessibilityIdentifier(identifier + "-retry")
    }
}

/// The tapped clip, larger: the editor's fullscreen presentation (a scrim, a box 90% of the screen, tap or swipe to
/// leave) around the clip preview the clip picker already uses, which plays the local original muted and falls
/// back to the poster with a note when the original is not on this iPhone. Under it: "Clip 3 of 7 · was 1st".
struct ClipOrderLargePreview: View {
    let media: CreationAttachedMedia
    let item: ClipOrderCard.Item
    let number: Int
    let total: Int
    let was: Int?
    let projectID: UUID?
    let close: () -> Void

    private var caption: String {
        var text = String(localized: "Clip \(number) of \(total)")
        if let part = item.part { text += " · " + part }
        if let was { text += " · " + ClipOrderWas.text(was) }
        return text
    }

    var body: some View {
        GeometryReader { proxy in
            let size = NativeEditorLayoutMetrics.fullscreenSize(
                screen: CGSize(width: proxy.size.width, height: proxy.size.height - 48), aspect: 9.0 / 16.0)
            ZStack(alignment: .topTrailing) {
                KriaColor.ink.opacity(0.72).ignoresSafeArea()
                VStack(spacing: 14) {
                    ClipPreviewPage(media: media, position: number, projectID: projectID, isCurrent: true,
                                    name: ClipOrderLabel.text(item, number: number),
                                    missingNote: String(localized: "This clip isn’t on this iPhone"))
                        .frame(width: size.width, height: size.height)
                        .background(KriaColor.fill)
                        .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
                    Text(caption)
                        .kriaType(.button).foregroundStyle(Color.white)
                        .multilineTextAlignment(.center).padding(.horizontal, 24)
                        .accessibilityIdentifier("clip-order-preview-caption")
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                Button(action: close) {
                    Image(systemName: "xmark").font(.system(size: 15, weight: .semibold))
                }
                .buttonStyle(KriaButtonStyle(role: .iconGlass, size: .medium))
                .padding(12)
                .accessibilityLabel("Close preview")
                .accessibilityIdentifier("clip-order-preview-close")
            }
            .contentShape(Rectangle())
            .onTapGesture(perform: close)
            .gesture(DragGesture(minimumDistance: 24).onEnded { value in
                if abs(value.translation.height) > 60 { close() }
            })
            .accessibilityElement(children: .contain)
            .accessibilityAddTraits(.isModal)
            .accessibilityAction(.escape, close)
            .accessibilityIdentifier("clip-order-preview")
        }
    }
}

struct NativeEditorClipOrderSheet: View {
    @ObservedObject var session: NativeEditorSession
    @Environment(\.dismiss) private var dismiss
    @State private var draft: ClipOrderDraft
    @State private var stale = false
    private let items: [NativeEditorSession.ClipOrderItem]

    init(session: NativeEditorSession) {
        self.session = session
        let rows = session.clipOrderItems
        items = rows
        _draft = State(initialValue: ClipOrderDraft(order: rows.map(\.id)))
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text("Reorder clips").kriaType(.title).foregroundStyle(KriaColor.ink)
                    .accessibilityAddTraits(.isHeader)
                Spacer(minLength: 0)
                Button { dismiss() } label: { Image(systemName: "xmark").font(.system(size: 17, weight: .semibold)) }
                    .buttonStyle(.kriaIcon)
                    .accessibilityLabel("Close")
            }
            .padding(.horizontal, 24).padding(.top, 16).padding(.bottom, 8)
            List {
                ForEach(draft.order, id: \.self) { id in
                    if let item = items.first(where: { $0.id == id }) {
                        row(item)
                            .listRowInsets(EdgeInsets(top: 6, leading: 24, bottom: 6, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                }
                .onMove { source, destination in draft.move(from: source, to: destination) }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .environment(\.editMode, .constant(.active))
            .accessibilityValue(draft.order.joined(separator: ","))
            .accessibilityIdentifier("native-editor-reorder-list")
        }
        .background(KriaColor.paper)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 8) {
                if stale { KriaInlineFailure(text: String(localized: "Kria couldn’t save this order. Try again.")) }
                Button("Use this order") {
                    if session.applyClipOrder(draft.order, opening: draft.opening) { dismiss() }
                    else { stale = true }
                }
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                .accessibilityIdentifier("native-editor-reorder-use")
                .disabled(stale)
            }
            .padding(.horizontal, 24).padding(.top, 12).padding(.bottom, 16)
            .background(KriaColor.paper)
        }
    }

    private func row(_ item: NativeEditorSession.ClipOrderItem) -> some View {
        let label = item.split ? String(localized: "Split screen") : item.isPhoto ? String(localized: "Photo") : String(localized: "Video")
        return HStack(spacing: 12) {
            NativeEditorOrderThumbnail(session: session, item: item)
            Text(label).kriaType(.button).foregroundStyle(KriaColor.ink)
            Spacer(minLength: 0)
            Button { draft.moveUp(item.id) } label: { Image(systemName: "chevron.up").frame(width: 36, height: 44) }
                .buttonStyle(.borderless).disabled(!draft.canMoveUp(item.id))
                .accessibilityLabel("Move up")
            Button { draft.moveDown(item.id) } label: { Image(systemName: "chevron.down").frame(width: 36, height: 44) }
                .buttonStyle(.borderless).disabled(!draft.canMoveDown(item.id))
                .accessibilityLabel("Move down")
                .accessibilityIdentifier("native-editor-reorder-down-\(item.id)")
        }
    }
}

private struct NativeEditorOrderThumbnail: View {
    let session: NativeEditorSession
    let item: NativeEditorSession.ClipOrderItem
    @State private var image: UIImage?

    var body: some View {
        ZStack {
            KriaColor.fill
            if let image { Image(uiImage: image).resizable().scaledToFill() }
            else { Image(systemName: item.isPhoto ? "photo" : "film").foregroundStyle(KriaColor.zinc) }
        }
        .frame(width: 44, height: 58)
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .task(id: item.id) { image = await session.clipOrderThumbnail(id: item.id) }
        .accessibilityHidden(true)
    }
}
