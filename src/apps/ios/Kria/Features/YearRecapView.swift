@preconcurrency import Photos
import SwiftUI

struct YearRecapView: View {
    private struct OpenRecap: Identifiable {
        let draft: RecapDraft
        let session: NativeEditorSession
        var id: UUID { draft.id }
    }

    @EnvironmentObject private var model: AppModel
    @EnvironmentObject private var auth: AuthStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    private static var now: Int { Calendar(identifier: .gregorian).component(.year, from: Date()) }
    @State private var year = Self.now
    @State private var searchEvents = false
    @State private var drafts = [RecapDraft]()
    @State private var opened: OpenRecap?
    var attach: ((LocalRecapTarget) async throws -> Void)?
    var proposal: RecapRequest?
    var chatSelection: Set<String>?
    @State private var selection: Set<String>?
    @State private var choosing = false
    var onSaved: ((RecapDraft) -> Void)?
    @State private var attaching = false
    @State private var applied = false
    @State private var deleting: RecapDraft?
    @State private var scan: Task<Void, Never>?
    @State private var progress = 0.0
    @State private var error: String?
    @State private var status = PHPhotoLibrary.authorizationStatus(for: .readWrite)

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    Text("Year recap").kriaType(.title)
                    if let proposal {
                        Text(verbatim:String(proposal.context.year)).kriaType(.heading)
                        ForEach(proposal.changes.indices, id:\.self) { index in
                            let step = proposal.changes[index]
                            let month = step.month.map { DateFormatter().monthSymbols[$0-1] }
                            Label {
                                VStack(alignment:.leading) {
                                    Text(step.remove ? "Remove" : "Include more").kriaType(.caption)
                                    Text(verbatim: [step.target,month].compactMap { $0 }.joined(separator:" · ")).kriaType(.body)
                                }
                            } icon: { Image(systemName:step.remove ? "minus.circle" : "plus.circle") }
                        }
                        if proposal.middle { Text("Place the video between two photos.").kriaType(.body) }
                        if proposal.context.draft != nil {
                            Text("This makes a new cut from your saved shots and titles. Manual timing and styling stay in the original.").kriaType(.caption)
                        }
                    } else {
                    Text("Kria picks highlights by month. You can change every shot and title in the editor.")
                        .kriaType(.body)
                    Picker("Year", selection: $year) {
                        ForEach((1900...Self.now).reversed(), id: \.self) { value in
                            Text(verbatim: String(value)).tag(value)
                        }
                    }
                    .pickerStyle(.menu).disabled(scan != nil || attaching || selection != nil)
                    .accessibilityIdentifier("recap-year")
                    .frame(maxWidth: .infinity, minHeight: 52).background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 14))
                    }
                    if proposal == nil || chatSelection != nil {
                        sourceOptions.disabled(scan != nil || attaching)
                    }
                    if proposal == nil && attach != nil {
                        Button("Ask Kria in a new chat") { startChat(.init(context: .init(year: year), selection: selection)) }
                            .accessibilityIdentifier("recap-chat")
                            .disabled(scan != nil || attaching)
                        Text("Chat receives your message, year and a draft reference. Photos stay on this iPhone.").kriaType(.caption)
                    }
                    Toggle("Look up places and public events", isOn:$searchEvents).disabled(scan != nil)
                    if searchEvents {
                        Text("Apple Maps receives approximate areas or place names. Kria searches the web using public venues or cities, dates and event types. Photos stay on this iPhone.")
                            .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    }
                    if scan != nil {
                        ProgressView(value: progress).tint(KriaColor.ink)
                        HStack {
                            Text(progress < 0.65 ? "Finding highlights…" : "Preparing clips…").kriaType(.label)
                            Spacer()
                            Button("Cancel") { scan?.cancel() }.frame(minHeight: 44)
                        }
                    } else if applied {
                        Text("Saved to Year recap.").kriaType(.body)
                    } else {
                        Button { create() } label: {
                            Text(proposal?.context.draft != nil ? "Create a copy" : "Create recap").frame(maxWidth: .infinity)
                        }.buttonStyle(KriaPrimaryButtonStyle()).accessibilityIdentifier("year-recap-create")
                    }
                    if let error { Text(error).kriaType(.body).foregroundStyle(KriaColor.failureText) }
                    Text("Uses photos and videos available on this iPhone. Drafts stay on this device.")
                        .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    if status == .limited {
                        Text("Only the photos and videos you’ve allowed are included.").kriaType(.caption)
                    }
                    if status == .denied || status == .limited {
                        Button("Open Settings") {
                            if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
                        }
                    }
                    if proposal == nil && !drafts.isEmpty {
                        Divider()
                        Text("Saved recaps").kriaType(.heading)
                        ForEach(drafts) { draft in
                            HStack {
                                Button {
                                    Task { await open(draft) }
                                } label: {
                                    HStack(spacing: 16) {
                                        Image(systemName: "film.stack")
                                        VStack(alignment:.leading) {
                                            Text(verbatim: String(draft.year)).kriaType(.button)
                                            if draft.isRevision == true { Text("Revised copy").kriaType(.caption) }
                                        }
                                        Spacer()
                                        Text(draft.updated.formatted(date: .abbreviated, time: .shortened))
                                            .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                                    }.frame(minHeight: 48).contentShape(Rectangle())
                                }
                                if draft.chapters != nil && attach != nil {
                                    Button {
                                        startChat(.init(context: .init(draft: draft), selection: draft.selection))
                                    } label: {
                                        Image(systemName:"text.bubble").frame(width:44,height:44)
                                    }.accessibilityLabel("Request changes")
                                }
                                Button(role: .destructive) { deleting = draft } label: {
                                    Image(systemName: "trash").frame(width: 44, height: 44)
                                }.accessibilityLabel("Delete recap")
                            }.disabled(scan != nil)
                        }
                    }
                }.padding(24).foregroundStyle(KriaColor.ink)
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { scan?.cancel(); dismiss() }
                }
            }
        }.tint(KriaColor.ink)
        .task {
            refresh()
        }
        .onChange(of: phase) { _, new in if new == .active { status = PHPhotoLibrary.authorizationStatus(for: .readWrite) } }
        .onChange(of: auth.localStorageIdentity) { _, _ in scan?.cancel(); opened = nil; dismiss() }
        .sheet(isPresented: $choosing, onDismiss: {
            status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        }) {
            RecapMediaPicker(year: year, selected: selection ?? []) { picks in
                selection = picks
                error = nil
            }
        }
        .fullScreenCover(item: $opened, onDismiss: refresh) { item in
            NativeEditorView(project: item.draft.project, sharedSession: item.session) { opened = nil }
        }
        .confirmationDialog("Delete this recap from this iPhone?", isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }), presenting: deleting) { draft in
            Button("Delete recap", role: .destructive) {
                do { try store().remove(draft.id); refresh() } catch { self.error = error.localizedDescription }
            }
            Button("Cancel", role: .cancel) {}
        }
    }

    private var sourceOptions: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let picks = proposal == nil ? selection : chatSelection {
                Text("Selected items: \(picks.count)").kriaType(.label)
                if picks.count > 12 {
                    Text("Kria will pick highlights only from your selection.").kriaType(.caption)
                }
            } else {
                Text("Your whole year").kriaType(.label)
            }
            if proposal == nil {
                Button { choosing = true } label: {
                    Label(selection == nil ? String(localized: "Choose photos and videos") : String(localized: "Edit selection"), systemImage: "photo.on.rectangle")
                        .kriaType(.button).frame(minHeight: 44)
                }.accessibilityIdentifier("recap-choose")
                if selection != nil {
                    Button("Use the whole year") { selection = nil; error = nil }
                        .accessibilityIdentifier("recap-use-year")
                }
            }
        }
    }

    private func store() throws -> RecapStore {
        guard let owner = auth.localStorageIdentity else { throw RecapFailure.save }
        return try RecapStore(owner: owner)
    }

    private func refresh() {
        do { drafts = try store().list() } catch { self.error = error.localizedDescription }
    }

    private func open(_ draft: RecapDraft) async {
        do {
            let session = try await store().open(draft.id)
            if !Task.isCancelled { opened = OpenRecap(draft: draft, session: session) }
        } catch { self.error = error.localizedDescription }
    }

    private func startChat(_ target: LocalRecapTarget) {
        guard let attach, !attaching, scan == nil else { return }
        attaching = true
        Task {
            defer { attaching = false }
            do { try await attach(target); dismiss() }
            catch { self.error = error.localizedDescription }
        }
    }

    private func create() {
        guard scan == nil else { return }
        error = nil
        progress = 0
        scan = Task {
            defer { scan = nil; status = PHPhotoLibrary.authorizationStatus(for: .readWrite) }
            do {
                let owner = try store()
                let revision = try proposal.flatMap { plan in
                    try plan.parent(in:owner).map { try RecapRevision(draft:$0,request:plan) }
                }
                let draft = try await RecapBuilder.make(year: proposal?.context.year ?? year, store: owner, search: searchEvents, eventAPI: model.api,
                                                        selection: proposal == nil ? selection : chatSelection,
                                                        revision:revision, middle:proposal?.middle == true) { value in
                    Task { @MainActor in progress = value }
                }
                try Task.checkCancellation()
                applied = proposal != nil
                onSaved?(draft)
                refresh()
                await open(draft)
            } catch is CancellationError {
            } catch { self.error = error.localizedDescription }
        }
    }
}

/// Load only metadata for the chosen year, then request local thumbnails for visible rows.
private struct RecapMediaPicker: View {
    let year: Int
    @State var selected: Set<String>
    let commit: (Set<String>) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var items: PHFetchResult<PHAsset>?
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            Group {
                if let items {
                    ScrollView {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 102), spacing: 3)], spacing: 3) {
                            ForEach(0..<items.count, id: \.self) { index in
                                let asset = items.object(at: index)
                                let key = asset.localIdentifier
                                let picked = selected.contains(key)
                                Button {
                                    if picked { selected.remove(key) } else { selected.insert(key) }
                                } label: {
                                    RecapThumbnail(asset: asset, picked: picked)
                                }
                                .buttonStyle(.plain)
                                .accessibilityIdentifier("recap-item-\(index)")
                                .accessibilityLabel(asset.mediaType == .video ? String(localized: "Video") : String(localized: "Photo"))
                                .accessibilityValue(asset.creationDate?.formatted() ?? "")
                                .accessibilityAddTraits(picked ? .isSelected : [])
                            }
                        }
                        .padding(.horizontal, 3)
                    }
                    .safeAreaInset(edge: .bottom) {
                        VStack {
                            Text("Selected items: \(selected.count)").kriaType(.label)
                            if selected.count < 2 {
                                Text("Choose at least two photos or videos.").kriaType(.caption)
                            } else if selected.count > 12 {
                                Text("Kria will pick highlights only from your selection.").kriaType(.caption)
                            }
                        }.frame(maxWidth: .infinity).padding(.vertical, 12).background(.regularMaterial)
                    }
                } else if let failure {
                    Text(failure).kriaType(.body).padding()
                } else {
                    ProgressView()
                }
            }
            .navigationTitle(String(year))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.accessibilityIdentifier("recap-cancel")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { commit(selected); dismiss() }
                        .disabled(items == nil || selected.count < 2)
                        .accessibilityIdentifier("recap-confirm")
                }
            }
        }
        .tint(KriaColor.ink)
        .task {
            do {
                let inventory = try await RecapBuilder.inventory(year: year)
                try Task.checkCancellation()
                if !selected.isEmpty {
                    let allowed = PHAsset.fetchAssets(withLocalIdentifiers: Array(selected), options: nil)
                    selected = Set((0..<allowed.count).map { allowed.object(at: $0).localIdentifier })
                }
                items = inventory
            } catch { failure = error.localizedDescription }
        }
    }
}

private struct RecapThumbnail: View {
    let asset: PHAsset
    let picked: Bool
    @State private var image: UIImage?
    @State private var request: PHImageRequestID?

    var body: some View {
        Rectangle().fill(KriaColor.softZinc).aspectRatio(1, contentMode: .fit)
            .overlay {
                if let image { Image(uiImage: image).resizable().scaledToFill() }
            }
            .clipped()
            .overlay(alignment: .bottomLeading) {
                if asset.mediaType == .video {
                    Image(systemName: "video.fill").foregroundStyle(.white).shadow(radius: 2).padding(7)
                }
            }
            .overlay(alignment: .topTrailing) {
                Image(systemName: picked ? "checkmark.circle.fill" : "circle")
                    .font(.title2).symbolRenderingMode(.palette)
                    .foregroundStyle(.white, KriaColor.ink).shadow(radius: 2).padding(6)
            }
            .contentShape(Rectangle())
            .onAppear {
                let options = PHImageRequestOptions()
                options.isNetworkAccessAllowed = false
                options.resizeMode = .fast
                request = PHImageManager.default().requestImage(for: asset, targetSize: CGSize(width: 360, height: 360),
                    contentMode: .aspectFill, options: options) { value, _ in
                    if let value { Task { @MainActor in image = value } }
                }
            }
            .onDisappear {
                if let request { PHImageManager.default().cancelImageRequest(request) }
                request = nil
                image = nil
            }
    }
}
