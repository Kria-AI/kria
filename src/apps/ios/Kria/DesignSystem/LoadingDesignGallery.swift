#if DEBUG
import SwiftUI

/// The sample and scenario launch options also let screenshot runs select an exact, repeatable state.
private enum LoadingSample: String, CaseIterable {
    case gallery, save, preview, chat, uploads, creation

    var title: String {
        switch self {
        case .gallery: String(localized: "Content skeleton")
        case .save: String(localized: "Save")
        case .preview: String(localized: "Preview reveal")
        case .chat: String(localized: "Thinking")
        case .uploads: String(localized: "Working progress")
        case .creation: String(localized: "Live creation")
        }
    }
}

private enum LoadingScenario: String, CaseIterable {
    case partial, unknown, slow, fast, cached, interrupted, failed, completed

    var title: String {
        switch self {
        case .partial: String(localized: "Partial results")
        case .unknown: String(localized: "Unknown progress")
        case .slow: String(localized: "Slow")
        case .fast: String(localized: "Fast")
        case .cached: String(localized: "Cached")
        case .interrupted: String(localized: "Interrupted")
        case .failed: String(localized: "Failed")
        case .completed: String(localized: "Completed")
        }
    }
}

/// Each event is a snapshot of fixture data. A clock controls replay only. Views never calculate progress from time.
private enum LoadingEvent: Equatable {
    case requested, preparing, firstResult, partial, interrupted(Int), failed, ready

    var finished: Bool { self == .ready }
    var stopped: Bool {
        if case .interrupted = self { return true }
        return self == .failed
    }
    var busy: Bool { !finished && !stopped && self != .requested }
    var readyItems: Int {
        switch self {
        case .requested, .preparing: 0
        case .firstResult: 1
        case .partial, .failed: 2
        case .interrupted(let count): count
        case .ready: 3
        }
    }
}

struct LoadingDesignGallery: View {
    private static let environment = ProcessInfo.processInfo.environment
    @State private var sample = LoadingSample(rawValue: environment["KRIA_LOADING_SAMPLE"] ?? "") ?? .gallery
    @State private var scenario = LoadingScenario(rawValue: environment["KRIA_LOADING_SCENARIO"] ?? "") ?? .partial
    @State private var hasPreview = environment["KRIA_LOADING_HAS_PREVIEW"] == "1"
    @State private var proposed = environment["KRIA_LOADING_CURRENT"] != "1"
    @State private var event: LoadingEvent = ["cached", "completed"].contains(environment["KRIA_LOADING_SCENARIO"] ?? "") ? .ready : .requested
    @State private var replayID = 0
    @State private var preservedCount: Int?
    @State private var prompt = ""
    @State private var message = String(localized: "Start with the ferry and keep the original sound.")
    @FocusState private var focused: Bool
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var phase

    var body: some View {
        VStack(spacing: 0) {
            samplePicker
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    switch sample {
                    case .gallery: gallery
                    case .save: save
                    case .preview: preview
                    case .chat: chat
                    case .uploads: uploads
                    case .creation: creation
                    }
                    if event.stopped { recovery }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 20).padding(.vertical, 16)
            }
            .defaultScrollAnchor(sample == .chat ? .bottom : .top, for: .initialOffset)
            .defaultScrollAnchor(sample == .chat ? .bottom : .top, for: .sizeChanges)
            .scrollDismissesKeyboard(.interactively)
            if sample == .chat {
                ChatComposer(text: $prompt, isSending: false, canAttach: false, isFocused: $focused,
                             attach: {}, send: {
                    message = prompt
                    prompt = ""
                    start(.slow)
                })
            }
            if !focused { controls }
        }
        .kriaPage()
        .background(KriaColor.paper)
        .onChange(of: sample) { _, _ in
            focused = false
            hasPreview = sample == .preview && (scenario == .cached || scenario == .completed)
            start(scenario)
        }
        .onChange(of: event, initial: true) { _, value in
            if sample == .preview && value.finished { hasPreview = true }
        }
        .task(id: replayID) { await play() }
        .onChange(of: announcement) { _, title in
            if let title, phase == .active, UIAccessibility.isVoiceOverRunning {
                KriaAnnouncements.post(title, highPriority: event == .failed, repeatsAfter: 0)
            }
        }
    }

    private var samplePicker: some View {
        HStack {
            Button { step(-1) } label: { Image(systemName: "chevron.left") }
                .buttonStyle(.kriaIcon).accessibilityLabel("Previous example")
            Spacer(minLength: 4)
            Menu {
                Picker("Example", selection: $sample) {
                    ForEach(LoadingSample.allCases, id: \.self) { item in Text(item.title).tag(item) }
                }
            } label: {
                HStack(spacing: 6) {
                    Text(sample.title).kriaType(.button)
                    Image(systemName: "chevron.down").font(.caption)
                }
                .frame(minHeight: 44)
            }
            .accessibilityIdentifier("loading-sample")
            Spacer(minLength: 4)
            Button { step(1) } label: { Image(systemName: "chevron.right") }
                .buttonStyle(.kriaIcon).accessibilityLabel("Next example")
                .accessibilityIdentifier("loading-next")
        }
        .padding(.horizontal, 16).padding(.vertical, 4)
        .dynamicTypeSize(...DynamicTypeSize.xxLarge)
    }

    private var controls: some View {
        VStack(spacing: 6) {
            KriaSegmentedControl(options: [(String(localized: "Current"), false), (String(localized: "Proposed"), true)],
                                 selection: $proposed, fillsWidth: true)
                .dynamicTypeSize(...DynamicTypeSize.xLarge)
            HStack {
                Menu {
                    ForEach(LoadingScenario.allCases, id: \.self) { choice in
                        Button { start(choice) } label: {
                            if choice == scenario { Label(choice.title, systemImage: "checkmark") }
                            else { Text(choice.title) }
                        }
                        .accessibilityIdentifier("loading-case-" + choice.rawValue)
                    }
                } label: {
                    Label(scenario.title, systemImage: "slider.horizontal.3").frame(minHeight: 44)
                }
                .accessibilityIdentifier("loading-scenario")
                Spacer()
                Button { start(scenario == .partial || scenario == .unknown ? .slow : scenario) } label: {
                    Label("Replay", systemImage: "arrow.clockwise").frame(minHeight: 44)
                }
                .accessibilityIdentifier("loading-replay")
            }
            .padding(.horizontal, 8).kriaType(.button)
            .dynamicTypeSize(...DynamicTypeSize.xLarge)
        }
        .padding(.horizontal, 16).padding(.top, 10)
        .background(KriaColor.paper)
        .overlay(alignment: .top) { Divider() }
    }

    private func step(_ offset: Int) {
        let items = LoadingSample.allCases
        guard let index = items.firstIndex(of: sample) else { return }
        sample = items[(index + offset + items.count) % items.count]
    }

    private func start(_ choice: LoadingScenario, keeping count: Int? = nil) {
        preservedCount = count
        scenario = choice
        replayID += 1
    }

    private func play() async {
        switch scenario {
        case .partial: event = .partial
        case .unknown: event = .preparing
        case .cached, .completed: event = .ready
        case .interrupted: event = .interrupted(preservedCount ?? 2)
        case .fast, .slow, .failed:
            do {
                if preservedCount == nil {
                    event = .requested
                    if scenario == .fast {
                        try await Task.sleep(for: .milliseconds(90))
                        event = .ready
                        return
                    }
                    try await Task.sleep(for: .milliseconds(200))
                }
                if (preservedCount ?? 0) == 0 {
                    event = .preparing
                    try await Task.sleep(for: .seconds(1))
                }
                if (preservedCount ?? 0) < 2 {
                    event = .firstResult
                    try await Task.sleep(for: .seconds(1))
                }
                event = .partial
                try await Task.sleep(for: .seconds(3))
                event = scenario == .failed ? .failed : .ready
            } catch { return }
        }
    }

    private var announcement: String? {
        switch event {
        case .requested: return nil
        case .failed: return String(localized: "Couldn’t finish")
        case .interrupted: return String(localized: "Paused")
        case .ready: return sample == .save ? String(localized: "Saved") : String(localized: "Ready")
        case .preparing, .firstResult, .partial:
            switch sample {
            case .gallery: return String(localized: "Loading your cuts…")
            case .save: return String(localized: "Saving…")
            case .preview: return previewStatus
            case .chat: return proposed ? thought : String(localized: "Thinking")
            case .uploads: return uploadStatus
            case .creation: return decisions[event.readyItems]
            }
        }
    }

    private var recovery: some View {
        KriaNoticeCard(tone: event == .failed ? .failure : .info,
                       title: event == .failed ? String(localized: "Couldn’t finish") : String(localized: "Paused"),
                       message: String(localized: "Your work is still here."),
                       action: KriaNoticeAction(title: event == .failed ? String(localized: "Try again") : String(localized: "Resume")) {
                           start(.slow, keeping: event.readyItems)
                       }, announces: false)
            .accessibilityIdentifier("loading-recovery")
    }
}

private extension LoadingDesignGallery {
    var clips: [String] { ["lisbon", "slider-lisbon-taberna-1", "slider-lisbon-taberna-4"] }

    func poster(_ name: String, aspect: CGFloat) -> some View {
        Color.clear.aspectRatio(aspect, contentMode: .fit)
            .overlay { BundledPosterImage(name: name).scaledToFill() }
            .clipped()
            .accessibilityHidden(true)
    }

    @ViewBuilder var gallery: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Gallery").kriaType(.title)
            Text("Your videos and posts").kriaType(.body).foregroundStyle(KriaColor.mutedInk)
        }
        if !proposed && event.busy {
            HStack {
                ProgressView()
                Text("Loading your cuts…").kriaType(.label)
            }
            .frame(minHeight: 180)
        } else if event != .requested {
            let columns = Array(repeating: GridItem(.flexible(), spacing: 12), count: typeSize.isAccessibilitySize ? 1 : 2)
            let titles = ["Lisboa", "Taberna", "Alberobello", "Corfu"]
            let photos = [clips[0], clips[2], "trulli-street", "montage"]
            let visible = event.finished ? photos.count : event.readyItems
            let grid = { (mask: Bool) in
                LazyVGrid(columns: columns, alignment: .leading, spacing: 20) {
                    ForEach(photos.indices, id: \.self) { index in
                        let ready = index < visible
                        VStack(alignment: .leading, spacing: 8) {
                            RoundedRectangle(cornerRadius: 10)
                                .fill(KriaColor.fill)
                                .aspectRatio(174 / 246, contentMode: .fit)
                                .overlay {
                                    if !mask {
                                        KriaLoadingReveal(ready: ready) {
                                            poster(photos[index], aspect: 174 / 246)
                                        }
                                    }
                                }
                                .clipShape(RoundedRectangle(cornerRadius: 10))
                            KriaLoadingReveal(ready: ready && !mask) {
                                Text(verbatim: titles[index]).kriaType(.button)
                            }
                            .background(alignment: .leading) {
                                if !ready { Capsule().fill(KriaColor.fill).frame(height: 12) }
                            }
                        }
                        .opacity(mask && ready ? 0 : 1)
                    }
                }
            }
            grid(false).overlay {
                if proposed && event.busy {
                    KriaSkeletonSurface().mask { grid(true) }
                        .accessibilityHidden(true).allowsHitTesting(false)
                }
            }
        }
    }

    @ViewBuilder var save: some View {
        Text(verbatim: "Lisboa").kriaType(.title)
        poster(clips[0], aspect: typeSize.isAccessibilitySize ? 2.55 : 1.14)
            .clipShape(RoundedRectangle(cornerRadius: 20))
        Button { if event.finished { start(.slow) } } label: {
            if proposed {
                ZStack {
                    // Keep the same height for every localized label and accessory.
                    HStack(spacing: 8) {
                        Color.clear.frame(width: 20, height: 12)
                        ZStack {
                            Text("Saving…")
                            Text("Save changes")
                            Text("Saved")
                        }
                    }
                    .hidden()
                    HStack(spacing: 8) {
                        if event.busy { KriaLoadingGradient().frame(width: 20, height: 20) }
                        if event.finished { KriaCheckDisc(size: 20) }
                        Text(event.finished ? String(localized: "Saved") :
                                (event.busy ? String(localized: "Saving…") : String(localized: "Save changes")))
                            .lineLimit(event.busy ? 1 : 2)
                            .minimumScaleFactor(0.8)
                            .contentTransition(.opacity)
                    }
                }
                .animation(KriaMotion.isReduced(reduceMotion) ? nil : .easeOut(duration: 0.2), value: event.finished)
            } else if event.busy {
                ProgressView()
            } else {
                Text(event.finished ? String(localized: "Saved") : String(localized: "Save changes"))
            }
        }
        .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
        .allowsHitTesting(event.finished)
        .accessibilityIdentifier("loading-save")
    }

    var previewStatus: String {
        proposed && hasPreview ? String(localized: "Updating preview…") : String(localized: "Preparing preview")
    }

    @ViewBuilder var preview: some View {
        let displayVideo = event.finished || (proposed && hasPreview)
        let radius: CGFloat = 20
        Text(verbatim: "Lisboa").kriaType(.title)
        Color.black.aspectRatio(4 / 5, contentMode: .fit)
            .overlay {
                if proposed || event.finished {
                    BundledPosterImage(name: clips[0]).scaledToFill()
                    KriaLoadingReveal(ready: displayVideo, duration: 0.2) {
                        FeaturedEditPreview(edit: .lisbon, active: displayVideo,
                                            allowed: phase == .active && !KriaMotion.isReduced(reduceMotion),
                                            loops: true)
                    }
                }
                if !proposed && event.busy {
                    ProgressView("Preparing preview").tint(.white).foregroundStyle(.white)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay {
                if proposed && event.busy {
                    KriaLoadingGradient(treatment: .previewEdge(cornerRadius: radius))
                }
            }
            .frame(maxWidth: typeSize.isAccessibilitySize ? 180 : 270)
            .frame(maxWidth: .infinity)
        if proposed && event.busy {
            Text(previewStatus).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                .frame(maxWidth: .infinity)
                .accessibilityIdentifier("loading-preview-status")
        } else if event.finished {
            Button("Update preview") { start(.slow) }
                .buttonStyle(.kriaSecondary)
                .accessibilityIdentifier("loading-preview-update")
                .frame(maxWidth: .infinity)
        }
    }

    var thought: String {
        event == .partial ? String(localized: "Checking the original sound…") : String(localized: "Looking through your clips…")
    }

    @ViewBuilder var chat: some View {
        Text(verbatim: "Lisboa").kriaType(.title)
        clipStrip
        Text(message).kriaType(.body).foregroundStyle(KriaColor.paper)
            .padding(14).background(KriaColor.ink, in: RoundedRectangle(cornerRadius: 18))
            .padding(.leading, 44).frame(maxWidth: .infinity, alignment: .trailing)
            .accessibilityIdentifier("loading-message")
        if event.busy {
            if proposed { KriaWorkStatus(title: thought, thinking: true) }
            else { ThinkingRow() }
        } else if event.finished {
            KriaAnsweredReceipt(text: String(localized: "Your edit is ready"))
        }
    }

    var clipStrip: some View {
        HStack(spacing: 4) {
            ForEach(clips, id: \.self) { name in
                poster(name, aspect: 0.82).clipShape(RoundedRectangle(cornerRadius: 10))
            }
        }
        .accessibilityElement(children: .ignore).accessibilityLabel("3 clips")
    }

    var uploadStatus: String {
        if event.readyItems == 0 { return String(localized: "Preparing your clips…") }
        return String(localized: "\(event.readyItems) of \(clips.count) ready")
    }

    @ViewBuilder var uploads: some View {
        Text("Your footage").kriaType(.title)
        if event.busy && proposed {
            KriaWorkStatus(title: uploadStatus,
                           progress: event.readyItems == 0 ? nil : Double(event.readyItems) / Double(clips.count))
        }
        ForEach(clips.indices, id: \.self) { index in
            let ready = index < event.readyItems
            let name = ["Ferry.mov", "Taberna.mov", "Dinner.mov"][index]
            if proposed || event.stopped || event == .requested {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 14) {
                        poster(clips[index], aspect: 52 / 64).frame(width: 52)
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                        if !typeSize.isAccessibilitySize {
                            Text(verbatim: name).kriaType(.button).lineLimit(1).truncationMode(.middle)
                        }
                        Spacer(minLength: 4)
                        KriaLoadingReveal(ready: ready, duration: 0.2) { KriaCheckDisc(size: 24) }
                    }
                    if typeSize.isAccessibilitySize {
                        Text(verbatim: name).kriaType(.button).lineLimit(1).truncationMode(.middle)
                    }
                }
                .accessibilityElement(children: .combine)
                .accessibilityValue(ready ? String(localized: "Ready") : String(localized: "Waiting"))
                .padding(10).background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 16))
            } else {
                KriaMediaRow(name: name, status: ready ? .ready(String(localized: "Ready")) : .preparing, onFill: true) {
                    BundledPosterImage(name: clips[index]).scaledToFill()
                }
            }
        }
    }

    var decisions: [String] {
        [String(localized: "Finding your best moments"), String(localized: "Choosing the music"),
         String(localized: "Putting your clips together")]
    }

    @ViewBuilder var creation: some View {
        if !proposed && event.busy {
            DeviceRenderStatusCard(presentation: DeviceRenderPresentation(phase: .rendering),
                                   retry: { start(.slow) }, stop: stop)
        } else {
            Text(event.finished ? String(localized: "Your edit is ready") : String(localized: "Making your video"))
                .kriaType(.title)
            clipStrip
            ForEach(decisions.indices, id: \.self) { index in
                if index < event.readyItems {
                    KriaAnsweredReceipt(text: decisions[index])
                } else if index == event.readyItems && event.busy {
                    let completed = event.readyItems
                    KriaWorkStatus(title: decisions[index], progress: completed > 0 ? Double(completed) / Double(decisions.count) : nil)
                        .accessibilityValue(completed > 0 ? String(localized: "\(completed) of \(decisions.count) ready") : "")
                }
            }
            if event.busy {
                Button("Stop", action: stop).buttonStyle(KriaButtonStyle(role: .secondary))
                    .accessibilityIdentifier("loading-stop")
            }
            if event.finished {
                FeaturedEditPreview(edit: .lisbon, active: true,
                                    allowed: phase == .active && !KriaMotion.isReduced(reduceMotion))
                    .aspectRatio(16 / 9, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                    .frame(maxWidth: .infinity)
            }
        }
    }

    func stop() {
        start(.interrupted, keeping: event.readyItems)
    }
}

#endif
