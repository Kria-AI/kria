import SwiftUI

struct NativeOverlayGenerationPanel: View {
    @ObservedObject var session: NativeEditorSession
    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var auth: AuthStore
    let onBack: () -> Void
    let onReference: () -> Void
    let onAdded: (OverlayProposal) -> Void
    @FocusState private var editingPrompt: Bool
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
    /// Row id to the asset id of its made picture. The record on disk is the truth (`OverlayBatch.madePictures`).
    @State private var made: [String: String] = [:]
    @State private var library: [String: CreationVisual] = [:]
    @State private var picked: Set<String> = []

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
                    .accessibilityLabel("Back to media").accessibilityIdentifier("overlay-generation-back")
                Text(generatedDraft == nil ? String(localized: "Generate media") : String(localized: "Preview")).font(KriaFont.body(16).weight(.semibold))
                Spacer()
                if generatedDraft == nil || !previousPlans.isEmpty {
                    Menu {
                        if generatedDraft == nil {
                            Button("Style preferences") { showsTastePreferences.toggle() }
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
            }
            if let draft = generatedDraft, let itemID = session.visualItemID,
               let row = plan?.overlays.first(where: { $0.id == generationRowID }) {
                HStack {
                    Text(row.title).font(KriaFont.body(16).weight(.semibold))
                    Spacer()
                    Button("Edit prompt") { generatedDraft = nil }.disabled(busy)
                }
                Text(timing(row)).font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                GeneratedMediaSheet(itemID: itemID, draft: draft, accepted: {
                    try? recordApplied()
                    onAdded(row)
                }, useImage: { operation in
                    guard let plan, let assetID = operation.assetID else { throw APIError.invalidResponse }
                    try await session.applyOverlayProposal(row, assetID: assetID, plan: plan)
                }, allowsNewGeneration: !stale && generationAvailable, allowsUse: !stale,
                    embedded: true,
                    apiOverride: session.overlayGenerationAPI)
                Text("Then edit it like any other image.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
            } else {
                // KRI-1755: the editor's own segments, not the system segmented Picker. On iOS 27.2 the
                // system control often ignored a tap made right after this panel opened.
                NativeEditorPanelTabs(
                    tabs: [OverlayGenerationMode.prompt, .automatic], selection: $mode,
                    accessibilityPrefix: "overlay-generation-mode",
                    identifier: { "overlay-generation-mode-" + $0.rawValue },
                    isEnabled: { _ in !busy },
                    title: { $0 == .prompt ? String(localized: "Follow my prompt") : String(localized: "Let Kria choose") }
                )
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel("Generation mode")
                    .accessibilityIdentifier("overlay-generation-mode")
                if mode == .prompt {
                    TextField("Show a football icon when I mention the match", text: $prompt, axis: .vertical)
                        .lineLimit(2...4).padding(14)
                        .background(KriaColor.line.opacity(0.25), in: RoundedRectangle(cornerRadius: 14))
                        .focused($editingPrompt).disabled(busy).accessibilityIdentifier("overlay-generation-prompt")
                } else {
                    Text("Kria picks moments from what you say and makes a picture or text for each.")
                        .font(KriaFont.body(13)).foregroundStyle(KriaColor.mutedInk)
                }
                Button(action: onReference) { Label("Add reference", systemImage: "plus") }
                    .frame(minHeight: 44).font(KriaFont.body(12))
                if showsTastePreferences {
                    TextField("Simple icons, warm colors, fewer overlays", text: $tasteNotes, axis: .vertical)
                        .lineLimit(2...4).disabled(busy).font(KriaFont.body(12))
                }
                Button { createPlan() } label: { Text("Generate preview").frame(maxWidth: .infinity) }
                    .buttonStyle(KriaPrimaryButtonStyle())
                    .disabled(busy || !generationAvailable || (mode == .prompt && prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) || prompt.count > 1500 || tasteNotes.count > 800)
                    .accessibilityIdentifier("overlay-generation-plan")
                if busy {
                    ProgressView(progressLabel)
                    Button("Stop waiting") { work?.cancel(); persist() }
                }
                if let plan {
                    if !plan.message.isEmpty { Text(plan.message).font(KriaFont.body(13)).accessibilityIdentifier("overlay-generation-message") }
                    if mode == .automatic {
                        pickStep(plan)
                    } else {
                        ForEach(plan.overlays) { row in
                            proposalView(row)
                        }
                    }
                }
                availabilityFooter
            }
            if stale {
                Text("Your edit changed. Generate a new preview before adding. Earlier previews are preserved.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                    .accessibilityIdentifier("overlay-generation-stale")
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
            picked = []
            batchNotice = nil
            reloadPictures()
        }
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
            Text("Checking availability…").font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
        case .failed:
            HStack {
                Text("Couldn’t check availability. Try again when connected.")
                    .font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                Button("Try again") { availabilityTask?.cancel(); availabilityTask = Task { await checkAvailability() } }
                    .frame(minHeight: 44).font(KriaFont.body(12))
                    .accessibilityIdentifier("overlay-generation-availability-retry")
            }
        case .available:
            Text("Planning and image generation use your account’s allowance. Your footage stays as it is.")
                .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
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
        let choices = OverlayChoices(plan: plan, session: session, made: made)
        // Picking starts once there is a picture to look at, or several texts and nothing to make. One text needs no pick.
        let choosing = choices.ready.contains { $0.kind != .text } || (choices.toMake.isEmpty && choices.ready.count > 1)
        if !choices.toMake.isEmpty {
            let button = Button { makeAll(choices.toMake) } label: { Text("Make all pictures").frame(maxWidth: .infinity) }
                .disabled(busy || stale || !generationAvailable)
                .accessibilityIdentifier("overlay-generation-make-all")
            if choosing { button.buttonStyle(KriaSecondaryButtonStyle()) } else { button.buttonStyle(KriaPrimaryButtonStyle()) }
        }
        if let batchNotice {
            Text(batchNotice).font(KriaFont.body(12)).foregroundStyle(KriaColor.failureText)
                .accessibilityIdentifier("overlay-generation-batch-notice")
        }
        if choices.noRoom > 0 {
            Text("This edit holds 20 visuals, so \(choices.noRoom) can’t be added.")
                .font(KriaFont.body(12)).foregroundStyle(KriaColor.mutedInk)
                .accessibilityIdentifier("overlay-generation-no-room")
        }
        if choosing { pickGrid(choices) }
        // Rows with nothing to pick: not made yet, or already in the edit.
        ForEach(plan.overlays.filter { row in !choosing || !choices.ready.contains { $0.id == row.id } }) { row in
            proposalView(row, prominent: !choosing && choices.toMake.isEmpty)
        }
    }

    private func pickGrid(_ choices: OverlayChoices) -> some View {
        // The bar is pinned so the pick can be placed from anywhere in a long set.
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8, alignment: .top), count: 3),
                  spacing: 8, pinnedViews: [.sectionHeaders]) {
            Section {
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
            } header: {
                pickBar(choices)
            }
        }
    }

    private func pickBar(_ choices: OverlayChoices) -> some View {
        let rows = choices.picked(picked)
        let all = choices.allPick
        return HStack {
            Button(!all.isEmpty && picked.isSuperset(of: all) ? String(localized: "Clear") : String(localized: "Select all")) {
                picked = picked.isSuperset(of: all) ? [] : all
            }
            .buttonStyle(KriaSecondaryButtonStyle(minHeight: 44))
            .disabled(busy || all.isEmpty)
            .accessibilityIdentifier("overlay-generation-select-all")
            Spacer()
            Button(rows.isEmpty ? String(localized: "Place") : String(localized: "Place \(rows.count)")) { place(rows) }
                .buttonStyle(KriaPrimaryButtonStyle(minHeight: 44))
                .disabled(busy || stale || rows.isEmpty)
                .accessibilityIdentifier("overlay-generation-place-selected")
        }
        .padding(6)
        .background(.regularMaterial, in: Capsule())
    }

    private func pickTile(_ row: OverlayProposal, choices: OverlayChoices) -> some View {
        let selected = picked.contains(row.id)
        return Button {
            if selected { picked.remove(row.id) } else { picked.insert(row.id) }
        } label: {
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
        .disabled(busy || !choices.canPick(row, picked: picked))
        .accessibilityLabel(row.title)
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("overlay-generation-pick-" + row.id)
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
                batchNotice = nil
                persist()
                if mode == .prompt, let first = value.overlays.first, first.kind == .image, generationAvailable { busy = false; use(first) }
            } catch is CancellationError { }
            catch { self.error = String(localized: "Couldn’t plan overlays. \(error.localizedDescription)") }
        }
    }

    private func use(_ row: OverlayProposal) {
        if session.containsOverlayProposal(row.id) { onAdded(row); return }
        guard let plan, !busy, !stale || hasRecoverablePreview(row) else { return }
        if row.kind == .image {
            guard let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
            let draft = GeneratedMediaDraft(capability: .image)
            draft.transparentBackground = true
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
        batch = .making(rows.count)
        work = Task { @MainActor in
            defer { busy = false; batch = .idle; reloadPictures() }
            do {
                let failed = try await OverlayBatch.make(rows, makeImage: { row in
                    try await OverlayBatch.makeImage(row, api: api, itemID: itemID, accountID: accountID)
                }, onMade: { made[$0.id] = $1 })
                if failed > 0 { batchNotice = String(localized: "\(failed) couldn’t be made.") }
            } catch is CancellationError { }
            catch { self.error = error.localizedDescription }
        }
    }

    private func place(_ rows: [OverlayProposal]) {
        guard let plan, !busy, !stale, let accountID = recoveryAccountID, let itemID = session.visualItemID else { return }
        busy = true
        error = nil
        batchNotice = nil
        batch = .placing
        work = Task { @MainActor in
            defer { busy = false; batch = .idle }
            do {
                try await OverlayBatch.place(rows, plan: plan, session: session, made: made)
                OverlayBatch.forgetRequests(of: rows, itemID: itemID, accountID: accountID)
                try? recordApplied()
                picked = []
                await session.prepareSourcePreview()
                if let first = rows.min(by: { $0.startS < $1.startS }) { onAdded(first) }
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
