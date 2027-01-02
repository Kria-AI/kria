import SwiftUI

struct NativeOverlayGenerationPanel: View {
    @ObservedObject var session: NativeEditorSession
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var auth: AuthStore
    let onBack: () -> Void
    let onClose: () -> Void
    var onPicturesReady: ((Set<String>) -> Void)? = nil
    let onReference: () -> Void
    let onAdded: (OverlayProposal) -> Void
    var lifter: any SubjectLifting = OverlayPhotoLifting.current
    @FocusState private var editingPrompt: Bool
    @State private var revisingPlan = false
    @State private var showsTastePreferences = false
    @State private var mode: OverlayGenerationMode = .prompt
    @State private var prompt = ""
    @State private var tasteNotes = ""
    @State private var plan: OverlayPlan?
    @State private var previousPlans: [OverlayPlan] = []
    @State private var busy = false
    @State private var error: String?
    private enum Availability { case checking, available, unavailable, failed }
    @State private var availability: Availability = .checking
    @State private var generatedDraft: GeneratedMediaDraft?
    @State private var generationRowID: String?
    @State private var work: Task<Void, Never>?
    @State private var availabilityTask: Task<Void, Never>?
    private enum Batch: Equatable { case idle, making(Int), placing }
    @State private var batch: Batch = .idle
    @State private var batchNotice: String?
    /// Place is pressed far down the list, so what it reports rides the pinned bar.
    @State private var noticeFromPlace = false
    /// Row id to the asset id of its made picture. The record on disk is the truth (`OverlayBatch.madePictures`).
    @State private var made: [String: String] = [:]
    @State private var library: [String: CreationVisual] = [:]
    @State private var selection = OverlaySelection()
    /// Row id to the real photos found for it. No entry yet: still looking.
    @State private var photoOptions: [String: [OverlayPhoto]] = [:]
    @State private var askingStyle = false

    private var generationAvailable: Bool { availability == .available }

    private struct SavedDraft: Codable {
        let mode: OverlayGenerationMode
        let prompt: String
        let tasteNotes: String
        let plan: OverlayPlan?
        var previousPlans: [OverlayPlan]? = nil
    }

    private var recoveryKey: String? {
        guard let accountID = recoveryAccountID, let scope = session.overlayPlanScope else { return nil }
        return "overlay-plan." + accountID + "." + scope
    }
    private var stale: Bool {
        guard let plan else { return false }
        return plan.baseGeneration != session.document.revision.baseGeneration
            || plan.documentFingerprint != (try? session.overlayDocumentFingerprint())
    }

    private var recoveryAccountID: String? {
        if let owner = auth.localStorageIdentity { return owner }
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-ui-testing-editor-overlays") { return "overlay-ui-fixture" }
        #endif
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Button { session.wantsKriaOverlayChoice = false; persist(); onBack() } label: { Image(systemName: "chevron.left").frame(width: 44, height: 44) }
                    .accessibilityLabel("Back to Visuals").accessibilityIdentifier("overlay-generation-back")
                Text(generatedDraft == nil ? String(localized: "Generate pictures") : String(localized: "Preview")).font(KriaFont.body(16).weight(.semibold))
                Spacer()
                if generatedDraft == nil || !previousPlans.isEmpty {
                    Menu {
                        if generatedDraft == nil {
                            if plan != nil { Button("Edit prompt") { revisingPlan = true } }
                            Button("Add reference", action: onReference)
                            Button("Style preferences") { revisingPlan = true; showsTastePreferences.toggle() }
                            if !made.isEmpty { Button("Choose from saved visuals") { onPicturesReady?([]) } }
                        }
                        if !previousPlans.isEmpty {
                            Menu("Earlier previews") {
                                ForEach(previousPlans.indices, id: \.self) { index in
                                    Button(previousPlans[index].overlays.first?.title ?? String(localized: "Earlier plan")) {
                                        generatedDraft = nil
                                        let earlier = previousPlans.remove(at: index)
                                        if let plan { previousPlans.append(plan) }
                                        plan = earlier
                                        persist()
                                    }
                                }
                            }
                        }
                    } label: { Image(systemName: "ellipsis").frame(width: 44, height: 44) }
                        .accessibilityLabel("More generation options").disabled(busy)
                }
                Button("Done", action: onClose).frame(minWidth: 44, minHeight: 44)
                    .accessibilityIdentifier("native-editor-visuals-done")
            }
            if let draft = generatedDraft, let itemID = session.visualItemID,
               let row = plan?.overlays.first(where: { $0.id == generationRowID }) {
                HStack {
                    Text(row.title).font(KriaFont.body(16).weight(.semibold))
                    Spacer()
                    Button("Edit prompt") { generatedDraft = nil; revisingPlan = true }.disabled(busy)
                }
                Text(timing(row)).font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                GeneratedMediaSheet(itemID: itemID, draft: draft, accepted: {
                    if let id = draft.recovery?.assetID { onPicturesReady?([id]) }
                }, useImage: { operation in
                    guard let plan, let assetID = operation.assetID else { throw APIError.invalidResponse }
                    if let scope = session.overlayPlanScope, let account = recoveryAccountID {
                        VisualSpeechHint.remember(row, asset: assetID, plan: plan, account: account, scope: scope)
                    }
                    draft.rememberAsset(assetID)
                }, allowsNewGeneration: !stale && generationAvailable,
                    embedded: true,
                    apiOverride: session.overlayGenerationAPI)
            } else {
                if plan == nil || revisingPlan {
                    NativeEditorPanelTabs(tabs: OverlayGenerationMode.allCases, selection: $mode, accessibilityPrefix: "overlay-generation-mode",
                        identifier: { "overlay-generation-mode-" + $0.rawValue }, isEnabled: { _ in !busy },
                        title: { $0 == .prompt ? String(localized: "Follow my prompt") : String(localized: "Let Kria choose") })
                        .accessibilityElement(children: .contain)
                        .accessibilityLabel("Generation mode")
                        .accessibilityIdentifier("overlay-generation-mode")
                    if mode == .prompt {
                        TextField("Show a football icon when I mention the match", text: $prompt, axis: .vertical)
                            .lineLimit(2...4).padding(14)
                            .background(KriaColor.line.opacity(0.25), in: RoundedRectangle(cornerRadius: 14))
                            .focused($editingPrompt).disabled(busy).accessibilityIdentifier("overlay-generation-prompt")
                    }
                    if showsTastePreferences {
                        TextField("Simple icons, warm colors, fewer overlays", text: $tasteNotes, axis: .vertical)
                            .lineLimit(2...4).disabled(busy).font(KriaFont.body(12))
                    }
                    Button { createPlan() } label: { Text("Generate preview").frame(maxWidth: .infinity) }
                        .buttonStyle(KriaPrimaryButtonStyle())
                        .disabled(busy || !generationAvailable || (mode == .prompt && prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) || prompt.count > 1500 || tasteNotes.count > 800)
                        .accessibilityIdentifier("overlay-generation-plan")
                    availabilityFooter
                }
                if busy {
                    KriaWorkStatus(title: progressLabel, thinking: true)
                    Button("Stop waiting") { work?.cancel(); persist() }
                }
                if let plan, !revisingPlan {
                    if !plan.message.isEmpty { Text(plan.message).font(KriaFont.body(13)).accessibilityIdentifier("overlay-generation-message") }
                    if mode == .automatic || plan.overlays.contains(where: \.offersPhotos) {
                        pickStep(plan)
                    } else {
                        ForEach(plan.overlays) { row in
                            proposalView(row)
                        }
                    }
                }
            }
            if stale {
                Text("Your edit changed. Place saved pictures from Visuals to match the new timing.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                    .accessibilityIdentifier("overlay-generation-stale")
                Button("Choose from saved visuals") { onPicturesReady?([]) }
            }
            if let error { Text(error).font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText).accessibilityIdentifier("overlay-generation-error") }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("native-editor-overlay-generator")
        .onDisappear { work?.cancel(); availabilityTask?.cancel(); persist() }
        .onChange(of: prompt) { _, _ in persist() }
        .onChange(of: tasteNotes) { _, _ in persist() }
        .onChange(of: mode) { _, _ in persist() }
        .onChange(of: plan?.overlays.map(\.id)) { _, _ in
            selection = .init()
            batchNotice = nil
            reloadPictures()
            loadPhotos()
        }
        .onChange(of: selection) { _, _ in askingStyle = false }
        .onChange(of: generatedDraft?.id) { _, draft in if draft == nil { reloadPictures() } }
        .onChange(of: session.wantsKriaOverlayChoice) { _, _ in answerKriaOverlayChoice() }
        .task {
            restore()
            await checkAvailability()
            answerKriaOverlayChoice()
        }
    }

    @ViewBuilder private var availabilityFooter: some View {
        switch availability {
        case .checking:
            KriaShimmerText(String(localized: "Checking availability…"), font: KriaFont.body(12), color: KriaColor.mutedInk)
        case .failed:
            HStack {
                Text("Couldn’t check availability. Try again when connected.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                Button("Try again") { availabilityTask?.cancel(); availabilityTask = Task { await checkAvailability() } }
                    .frame(minHeight: 44).font(KriaFont.body(12))
                    .accessibilityIdentifier("overlay-generation-availability-retry")
            }
        case .available:
            EmptyView()
        case .unavailable:
            Text("Generate media is unavailable for this account.")
                .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
        }
    }

    private func checkAvailability() async {
        availability = .checking
        do {
            let capabilities = try await (session.overlayGenerationAPI ?? model.api).creationCapabilities()
            guard !Task.isCancelled else { return }
            availability = capabilities.generatedImages == true ? .available : .unavailable
        } catch is CancellationError {
        } catch let error as URLError where error.code == .cancelled {
        } catch {
            guard !Task.isCancelled else { return }
            availability = .failed
        }
    }

    private func timing(_ row: OverlayProposal) -> String {
        let start = session.overlayOutputTime(row.startS).formatted(.number.precision(.fractionLength(1)))
        let end = session.overlayOutputTime(row.endS).formatted(.number.precision(.fractionLength(1)))
        return String(localized: "Appears at \(start)s to \(end)s")
    }

    private func proposalView(_ row: OverlayProposal, prominent: Bool = true) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            if row.kind == .text {
                Text(row.text).font(KriaFont.body(32).weight(.bold))
                    .frame(maxWidth: .infinity, minHeight: 76)
                    .background(KriaColor.line.opacity(0.2), in: RoundedRectangle(cornerRadius: 14))
            }
            Text(row.title).font(KriaFont.body(14).weight(.semibold))
            Text(timing(row)).font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            if prominent {
                useButton(row).buttonStyle(KriaPrimaryButtonStyle())
            } else {
                useButton(row).buttonStyle(KriaSecondaryButtonStyle())
            }
        }.padding(.vertical, 8)
    }

    private func useButton(_ row: OverlayProposal) -> some View {
        Button(session.containsOverlayProposal(row.id) ? String(localized: "Edit in timeline") : row.kind == .image ? String(localized: "Review image") : String(localized: "Add to timeline")) { use(row) }
            .disabled(busy || (!session.containsOverlayProposal(row.id) && (stale || !row.isValid(duration: session.overlayBaseDuration) || (row.kind == .image && !generationAvailable)) && !hasRecoverablePreview(row)))
            .accessibilityIdentifier("overlay-generation-use-" + row.id)
    }

    // MARK: Make, pick, place

    private var progressLabel: String {
        switch batch {
        case .making(let count) where count > 1: String(localized: "Making \(count) pictures…")
        case .making: String(localized: "Making the picture…")
        case .placing: String(localized: "Placing…")
        case .idle: String(localized: "Finding the right moment…")
        }
    }

    @ViewBuilder private func pickStep(_ plan: OverlayPlan) -> some View {
        let choices = OverlayChoices(plan: plan, session: session, made: made, selection: selection)
        // Picking starts once there is a picture to look at, or several texts and nothing to make. One text needs no pick.
        let choosing = !choices.photoRows.isEmpty || choices.ready.contains { $0.kind != .text }
            || (choices.toMake.isEmpty && choices.ready.count > 1)
        if !choices.toMake.isEmpty {
            let button = Button { makeAll(choices.toMake) } label: { Text("Make all pictures").frame(maxWidth: .infinity) }
                .disabled(busy || stale || !generationAvailable)
                .accessibilityIdentifier("overlay-generation-make-all")
            if choosing { button.buttonStyle(KriaSecondaryButtonStyle()) } else { button.buttonStyle(KriaPrimaryButtonStyle()) }
        }
        if !(choosing && noticeFromPlace) { batchNoticeLine }
        if choices.noRoom > 0 {
            Text("This edit holds 200 visuals, so \(choices.noRoom) can’t be added.")
                .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                .accessibilityIdentifier("overlay-generation-no-room")
        }
        if choosing {
            // The bar is pinned so the pick can be placed from anywhere in a long set.
            LazyVStack(alignment: .leading, spacing: 8, pinnedViews: [.sectionHeaders]) {
                Section {
                    ForEach(choices.photoRows) { photoRow($0, choices: choices) }
                    if !choices.ready.isEmpty { pickGrid(choices) }
                } header: {
                    VStack(alignment: .leading, spacing: 4) {
                        pickBar(choices)
                        if noticeFromPlace, batchNotice != nil {
                            batchNoticeLine.padding(8).frame(maxWidth: .infinity, alignment: .leading)
                                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
                        }
                    }
                }
            }
        }
        // Rows with nothing to pick: not made yet, or already in the edit.
        ForEach(plan.overlays.filter { row in !choosing || !(choices.ready + choices.photoRows).contains { $0.id == row.id } }) { row in
            proposalView(row, prominent: !choosing && choices.toMake.isEmpty)
        }
    }

    @ViewBuilder private var batchNoticeLine: some View {
        if let batchNotice {
            Text(batchNotice).font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                .accessibilityIdentifier("overlay-generation-batch-notice")
        }
    }

    private func pickGrid(_ choices: OverlayChoices) -> some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8, alignment: .top), count: 3), spacing: 8) {
            ForEach(choices.ready) { row in
                VStack(spacing: 4) {
                    pickTile(row, choices: choices)
                    Text(row.title).font(KriaFont.body(11).weight(.semibold)).lineLimit(1)
                    Text(timing(row)).font(KriaFont.body(11)).foregroundStyle(KriaColor.mutedInk)
                        .multilineTextAlignment(.center).lineLimit(2, reservesSpace: true)
                    useButton(row).buttonStyle(.plain).font(KriaFont.body(12).weight(.semibold))
                        .multilineTextAlignment(.center).frame(minHeight: 44)
                }
            }
        }
    }

    @ViewBuilder private func pickBar(_ choices: OverlayChoices) -> some View {
        if askingStyle {
            VStack(spacing: 8) {
                Text("Cut-out or card?").font(KriaFont.body(14).weight(.semibold))
                    .accessibilityIdentifier("overlay-generation-style-question")
                HStack(spacing: 8) {
                    Button { askingStyle = false } label: { Image(systemName: "xmark").frame(width: 44, height: 44) }
                        .accessibilityLabel("Cancel").accessibilityIdentifier("overlay-generation-style-cancel")
                    Button { place(choices, style: .cutOut) } label: { Text("Cut-out").frame(maxWidth: .infinity) }
                        .buttonStyle(KriaSecondaryButtonStyle(minHeight: 44))
                        .accessibilityIdentifier("overlay-generation-style-cutout")
                    Button { place(choices, style: .card) } label: { Text("Card").frame(maxWidth: .infinity) }
                        .buttonStyle(KriaSecondaryButtonStyle(minHeight: 44))
                        .accessibilityIdentifier("overlay-generation-style-card")
                }
            }
            .disabled(busy)
            .padding(8)
            .frame(maxWidth: .infinity)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 24))
        } else {
            let all = choices.allPick(beside: selection)
            let count = choices.count(selection)
            HStack {
                if !choices.ready.isEmpty {
                    Button(!all.isEmpty && selection.rows.isSuperset(of: all) ? String(localized: "Clear") : String(localized: "Select all")) {
                        if selection.rows.isSuperset(of: all) { selection = .init() } else { selection.rows.formUnion(all) }
                    }
                    .buttonStyle(KriaSecondaryButtonStyle(minHeight: 44))
                    .disabled(busy || all.isEmpty)
                    .accessibilityIdentifier("overlay-generation-select-all")
                }
                Spacer()
                Button(count == 0 ? String(localized: "Place") : String(localized: "Place \(count)")) {
                    if selection.hasPhotos { askingStyle = true } else { place(choices, style: nil) }
                }
                .buttonStyle(KriaPrimaryButtonStyle(minHeight: 44))
                .disabled(busy || stale || count == 0 || choices.awaitsMaking(selection))
                .accessibilityIdentifier("overlay-generation-place-selected")
            }
            .padding(6)
            .background(.regularMaterial, in: Capsule())
        }
    }

    // MARK: Real photos

    private func photoRow(_ row: OverlayProposal, choices: OverlayChoices) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(row.title).font(KriaFont.body(14).weight(.semibold))
            Text(timing(row)).font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: 8) {
                    if let options = photoOptions[row.id] {
                        ForEach(Array(options.enumerated()), id: \.element.id) { index, photo in
                            photoTile(photo, index: index, of: row, choices: choices)
                        }
                    } else {
                        KriaColor.fill.frame(width: Self.photoSide, height: Self.photoSide)
                    }
                    aiTile(row, choices: choices)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 4)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("overlay-generation-photos-" + row.id)
    }

    private static let photoSide: CGFloat = 84

    private func photoTile(_ photo: OverlayPhoto, index: Int, of row: OverlayProposal, choices: OverlayChoices) -> some View {
        let selected = selection.contains(photo, row: row.id)
        let year = photo.year.map { String($0) }
        return Button { selection.toggle(photo, row: row.id) } label: {
            VStack(alignment: .leading, spacing: 4) {
                tile(selected: selected) { WikimediaThumbnail(url: photo.thumbURL) }
                if let year { Text(verbatim: year).font(KriaFont.body(11).weight(.semibold)).foregroundStyle(KriaColor.ink) }
                Text(verbatim: photo.entity).font(KriaFont.body(11)).foregroundStyle(KriaColor.mutedInk)
                    .multilineTextAlignment(.leading).lineLimit(3)
            }
            .frame(width: Self.photoSide)
        }
        .buttonStyle(.plain)
        .disabled(busy || !choices.canPick(photo, of: row, in: selection))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel([row.photoSubject?.name, year, photo.entity].compactMap { $0 }.joined(separator: ", "))
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .accessibilityIdentifier("overlay-generation-photo-" + row.id + "-" + String(index))
    }

    private func aiTile(_ row: OverlayProposal, choices: OverlayChoices) -> some View {
        let selected = selection.rows.contains(row.id)
        let isMade = made[row.id] != nil
        return Button { selection.toggle(row: row.id) } label: {
            VStack(alignment: .leading, spacing: 4) {
                tile(selected: selected) {
                    if isMade {
                        picture(row)
                    } else {
                        Image(systemName: "sparkles").font(.system(size: 24)).foregroundStyle(KriaColor.ink)
                    }
                }
                Text("AI picture").font(KriaFont.body(11).weight(.semibold)).foregroundStyle(KriaColor.ink)
            }
            .frame(width: Self.photoSide)
        }
        .buttonStyle(.plain)
        .disabled(busy || !choices.canPick(row, in: selection) || (!isMade && !generationAvailable))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("AI picture")
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .accessibilityIdentifier("overlay-generation-pick-" + row.id)
    }

    private func tile(selected: Bool, @ViewBuilder content: () -> some View) -> some View {
        let picture = content()
        return KriaColor.softZinc
            .aspectRatio(1, contentMode: .fit)
            .overlay { picture }
            .clipShape(RoundedRectangle(cornerRadius: 12))
            .padding(4)
            .background(selected ? KriaColor.selectionSoft : Color.clear, in: RoundedRectangle(cornerRadius: 15))
            .overlay(alignment: .topTrailing) {
                Image(systemName: selected ? "checkmark.circle.fill" : "circle.fill")
                    .font(.system(size: 20))
                    .foregroundStyle(selected ? KriaColor.ink : KriaColor.paper.opacity(0.85))
                    .padding(8)
            }
    }

    private func pickTile(_ row: OverlayProposal, choices: OverlayChoices) -> some View {
        let selected = selection.rows.contains(row.id)
        return Button { selection.toggle(row: row.id) } label: {
            KriaColor.softZinc
                .aspectRatio(1, contentMode: .fit)
                .overlay {
                    if row.kind == .text {
                        Text(row.text).font(KriaFont.body(24).weight(.bold)).foregroundStyle(KriaColor.ink)
                            .multilineTextAlignment(.center).minimumScaleFactor(0.4).padding(8)
                    } else {
                        picture(row)
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 12))
                .padding(5)
                .background(selected ? KriaColor.selectionSoft : Color.clear, in: RoundedRectangle(cornerRadius: 16))
                .overlay(alignment: .topTrailing) {
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle.fill")
                        .font(.system(size: 22))
                        .foregroundStyle(selected ? KriaColor.ink : KriaColor.paper.opacity(0.85))
                        .padding(9)
                }
        }
        .buttonStyle(.plain)
        .disabled(busy || !choices.canPick(row, in: selection))
        .accessibilityLabel(row.title)
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("overlay-generation-pick-" + row.id)
    }

    /// Looks up the photos of every row that has none yet. A failed look is the same as none found.
    private func loadPhotos() {
        guard let plan, let itemID = session.visualItemID else { return }
        let api = session.overlayGenerationAPI ?? model.api
        let wanted = plan.overlays.filter { $0.offersPhotos && photoOptions[$0.id] == nil }
        guard !wanted.isEmpty else { return }
        // One name at a time, each asked once: a lookup is several Wikimedia requests, and a burst is refused.
        Task { @MainActor in
            var asked: [String: [OverlayPhoto]] = [:]
            for row in wanted {
                guard let subject = row.photoSubject else { continue }
                let key = subject.kind.rawValue + "/" + subject.name
                if asked[key] == nil {
                    asked[key] = (try? await api.photoOptions(itemID: itemID, name: subject.name, kind: subject.kind))?.options ?? []
                }
                photoOptions[row.id] = asked[key]
            }
        }
    }

    @ViewBuilder private func picture(_ row: OverlayProposal) -> some View {
        let assetID = row.kind == .image ? made[row.id] : row.assetID
        let placeholder = Image(systemName: "photo").foregroundStyle(KriaColor.mutedInk)
        if let assetID, let still = library[assetID].flatMap(NativeVisualThumbnail.still(for:)) {
            CachedPosterImage(url: still.url, key: still.key) { phase in
                if let image = phase.image { image.resizable().scaledToFit() } else { placeholder }
            }
        } else {
            placeholder
        }
    }

    private func refreshMade() {
        guard let plan, let accountID = recoveryAccountID, let itemID = session.visualItemID else { made = [:]; return }
        made = OverlayBatch.madePictures(of: plan, itemID: itemID, accountID: accountID)
    }

    /// Re-reads the made pictures, then asks the item's Visuals for them. Reads only: nothing is generated here.
    private func reloadPictures() {
        refreshMade()
        guard let plan, plan.overlays.contains(where: { $0.kind != .text }),
              let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
        let api = session.overlayGenerationAPI ?? model.api
        let known = made
        Task { @MainActor in
            guard let assets = try? await api.visuals(itemID: itemID).assets else { return }
            library = Dictionary(assets.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
            OverlayBatch.forgetMissing(known, library: assets, itemID: itemID, accountID: accountID)
            refreshMade()
        }
    }

    /// KRI-1759: chat's "Let Kria decide" lands here. It asks for the text plan only; pictures still need Make all pictures.
    private func answerKriaOverlayChoice() {
        guard session.wantsKriaOverlayChoice, availability != .checking else { return }
        session.wantsKriaOverlayChoice = false
        generatedDraft = nil
        // A plan that still fits this edit is shown again, not paid for twice.
        let hasPlan = mode == .automatic && !stale && plan?.overlays.contains {
            !session.containsOverlayProposal($0.id) && $0.isValid(duration: session.overlayBaseDuration)
        } == true
        mode = .automatic
        if availability == .available, !hasPlan { createPlan() }
    }

    private func createPlan() {
        guard !busy else { return }
        editingPrompt = false
        busy = true
        error = nil
        work = Task { @MainActor in
            defer { busy = false }
            do {
                let value = try await session.requestOverlayPlan(mode: mode, prompt: mode == .prompt ? prompt : "", tasteNotes: tasteNotes)
                try Task.checkCancellation()
                if let plan { previousPlans.append(plan) }
                plan = value
                revisingPlan = false
                batchNotice = nil
                persist()
                // A named person or place is picked from real photos first; no AI sheet opens on its own.
                if mode == .prompt, let first = value.overlays.first, first.kind == .image, !first.offersPhotos, generationAvailable { busy = false; use(first) }
            } catch is CancellationError { }
            catch { self.error = String(localized: "Couldn’t plan overlays. \(error.localizedDescription)") }
        }
    }

    private func use(_ row: OverlayProposal) {
        if session.containsOverlayProposal(row.id) { onAdded(row); return }
        if let id = made[row.id] { onPicturesReady?([id]); return }
        guard let plan, !busy, !stale || hasRecoverablePreview(row) else { return }
        if row.kind == .image {
            guard let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
            let draft = GeneratedMediaDraft(capability: .image)
            draft.transparentBackground = true
            draft.spokenAnchor = row.spokenQuote
            draft.prompt = row.prompt
            draft.title = row.title
            draft.configureRecovery(accountID: accountID, itemID: itemID, placementID: row.id)
            generationRowID = row.id
            generatedDraft = draft
            return
        }
        busy = true
        work = Task { @MainActor in
            defer { busy = false }
            do {
                try await session.applyOverlayProposal(row, assetID: row.assetID, plan: plan)
                try recordApplied()
                onAdded(row)
            } catch is CancellationError { }
            catch { self.error = String(localized: "Couldn’t add this overlay. Your preview is preserved. \(error.localizedDescription)") }
        }
    }

    private func makeAll(_ rows: [OverlayProposal]) {
        guard !busy, !stale, let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
        let api = session.overlayGenerationAPI ?? model.api
        busy = true
        error = nil
        batchNotice = nil
        noticeFromPlace = false
        batch = .making(rows.count)
        work = Task { @MainActor in
            defer { busy = false; batch = .idle; reloadPictures() }
            do {
                let failed = try await OverlayBatch.make(rows, makeImage: { row in
                    try await OverlayBatch.makeImage(row, api: api, itemID: itemID, accountID: accountID)
                }, onMade: { row, assetID in
                    made[row.id] = assetID
                    if let scope = session.overlayPlanScope, let plan {
                        VisualSpeechHint.remember(row, asset: assetID, plan: plan, account: accountID, scope: scope)
                    }
                })
                if failed == 0, let plan, plan.overlays.allSatisfy({ $0.kind == .image && !$0.offersPhotos }) {
                    onPicturesReady?([])
                }
                if failed > 0 { batchNotice = String(localized: "\(failed) couldn’t be made.") }
            } catch is CancellationError { }
            catch { self.error = error.localizedDescription }
        }
    }

    private func place(_ choices: OverlayChoices, style: OverlayPhotoStyle?) {
        guard let plan, !busy, !stale, let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
        let placements = choices.placements(selection, isTaken: session.containsOverlayProposal)
        guard !placements.isEmpty else { return }
        let rows = plan.overlays.filter { row in placements.contains { $0.proposal.id == row.id } }
        let api = session.overlayGenerationAPI ?? model.api
        let lifter = lifter
        busy = true
        error = nil
        batchNotice = nil
        askingStyle = false
        noticeFromPlace = true
        batch = .placing
        work = Task { @MainActor in
            defer { busy = false; batch = .idle }
            do {
                let scope = session.overlayPlanScope
                let fellBack = try await OverlayBatch.place(placements, plan: plan, session: session, made: made, importPhoto: { [session] row, photo in
                    let imported = try await OverlayBatch.importPhoto(row, photo, style: style ?? .card, lifter: lifter, session: session, api: api)
                    if let scope {
                        VisualSpeechHint.remember(row, asset: imported.assetID, plan: plan, account: accountID, scope: scope)
                    }
                    return imported
                })
                OverlayBatch.forgetRequests(of: rows, itemID: itemID, accountID: accountID)
                try? recordApplied()
                selection = .init()
                await session.prepareSourcePreview()
                // Stays on the panel when a cut-out became a card, so the creator reads why.
                if fellBack > 0 {
                    batchNotice = String(localized: "No cut-out for \(fellBack). Placed as card.")
                } else if let first = rows.min(by: { $0.startS < $1.startS }) {
                    onAdded(first)
                }
            } catch is CancellationError { }
            catch let failure as OverlayBatch.PlaceError { batchNotice = failure.localizedDescription }
            catch { self.error = String(localized: "Couldn’t place these overlays. \(error.localizedDescription)") }
        }
    }

    private func recordApplied() throws {
        plan?.documentFingerprint = try session.overlayDocumentFingerprint()
        persist()
    }

    private func hasRecoverablePreview(_ row: OverlayProposal) -> Bool {
        guard row.kind == .image, let accountID = recoveryAccountID, let itemID = session.visualItemID else { return false }
        let draft = GeneratedMediaDraft(capability: .image)
        draft.configureRecovery(accountID: accountID, itemID: itemID, placementID: row.id)
        return draft.recovery != nil
    }

    private func persist() {
        guard let recoveryKey, let data = try? JSONEncoder().encode(SavedDraft(mode: mode, prompt: prompt, tasteNotes: tasteNotes, plan: plan, previousPlans: previousPlans)) else { return }
        UserDefaults.standard.set(data, forKey: recoveryKey)
    }

    private func restore() {
        guard let recoveryKey, let data = UserDefaults.standard.data(forKey: recoveryKey),
              let saved = try? JSONDecoder().decode(SavedDraft.self, from: data) else { return }
        mode = saved.mode
        prompt = saved.prompt
        tasteNotes = saved.tasteNotes
        plan = saved.plan
        previousPlans = saved.previousPlans ?? []
    }
}
