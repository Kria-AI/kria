#if DEBUG
import SwiftUI

/// Deterministic component states for screenshot review; never enters release navigation.
struct BrandPreviewHost: View {
    @EnvironmentObject private var model: AppModel
    @FocusState private var composerFocused: Bool
    @State private var text = ""
    private var state: String { ProcessInfo.processInfo.environment["KRIA_BRAND_STATE"] ?? "format" }
    private var project: ProjectSummary { PreviewFixtures.projects[0] }
    private var approval: ApprovalSnapshot {
        ApprovalSnapshot(approvalID: "preview", turnID: "preview", draftID: nil, draftRevision: 1, status: "pending", consequenceSummary: "A slow summer postcard", costSummary: nil, expiresAt: .distantFuture, approvalFingerprint: "preview")
    }
    var body: some View {
        Group {
            switch state {
            case "signin": SignInView()
            case "signin-error": SignInView(initialMessage: "Google sign-in was cancelled.")
            // KRI-609: the copy an Apple sign-in on a Google-made account now gets.
            case "signin-existing-account":
                SignInView(initialMessage: SignInFailureCopy.message(for: APIError.conflict(detail: ConflictDetail(
                    "This email already has a Kria account. Sign in with Google to open it.",
                    code: "provider_link_required"
                ))))
            case "consent": AIConsentView(accept: {}, decline: {})
            case "generated-consent": GeneratedMediaConsentView(agree: {}, notNow: {})
            case "generated-consent-offline": GeneratedMediaConsentView(notice: .couldNotSave, agree: {}, notNow: {})
            case "account": NavigationStack { AccountView() }
            case "loading": KriaDesignGallery(page: .loading)
            case "ai-chips": KriaDesignGallery(page: .aiChips)
            case "gallery": NavigationStack { GalleryView() }
            case "gallery-posters":
                // Drive the real poster component without network timing, so
                // every AsyncImage state is repeatable in native UI checks.
                VStack(spacing: 12) {
                    ProjectPosterContent(phase: nil, title: "Missing poster")
                    ProjectPosterContent(phase: .empty, title: "Loading poster")
                    ProjectPosterContent(phase: .failure(URLError(.cannotDecodeContentData)), title: "Failed poster")
                    ProjectPosterContent(phase: .success(Image(systemName: "checkmark")), title: "Loaded poster")
                }
                .frame(width: 174)
                .padding(20)
            case "projects": ProjectsDrawer(close: {}, openGallery: {})
            case "reply": ChatTasteScreen(kind: .reply)
            case "answered": ChatTasteScreen(kind: .answered)
            case "composer": ChatTasteScreen(kind: .composer)
            case "five-item": ChatFiveItemPreview()
            case "fade": TranscriptFadePreview()
            case "editor": NativeEditorView(project: PreviewFixtures.editorProject, initialDraft: PreviewFixtures.editorDraft, initialPlaybackURL: Bundle.main.url(forResource: "montage", withExtension: "mp4"), onBack: {})
            case let value where value.hasPrefix("generate-"): GenerateImagePreviewHost(state: value)
            default:
                VStack(spacing: 0) {
                    WorkspaceHeader(project: project, showsEditorSwitch: state == "ready", openProjects: {}, openEditor: {}, openAccount: {})
                    ScrollView {
                        VStack(alignment: .leading, spacing: 20) {
                            switch state {
                            case "footage": FootageStage(format: .montage, mediaCount: 2, maximumClipCount: 10, uploads: [], progress: UploadProgressStore(), addFootage: {})
                            case "direction": DirectionStage(approval: approval, isBusy: false, decide: { _, _, _ in }, retrySpeechCheck: { _ in })
                            case "rendering": RenderingStage()
                            case "phone-rendering": DeviceRenderStatusCard(presentation: DeviceRenderPresentation(phase: .rendering), retry: {}, stop: {})
                            case "phone-sync": DeviceRenderStatusCard(presentation: DeviceRenderPresentation(phase: .localReady,
                                localFile: Bundle.main.url(forResource: "montage", withExtension: "mp4"), message: "Syncing didn’t finish. Your video is saved on this iPhone."), retry: {}, stop: {})
                            case "ready": ReadyStage(project: PreviewFixtures.projects[1], openEditor: {}, suggest: { _ in })
                            case "recovery": FailedStage(retry: {})
                            default: FormatStage(formats: [.montage, .narrated, .talkingToCamera, .slides], isBusy: false, select: { _ in })
                            }
                        }.padding(20).frame(maxWidth: 620, alignment: .leading).frame(maxWidth: .infinity)
                    }
                    ChatComposer(text: $text, isSending: false, canAttach: state != "format",
                                 placeholder: state == "format" ? String(localized: "Describe your video") : String(localized: "Add instructions (optional)"),
                                 isFocused: $composerFocused, attach: {}, send: {})
                }
            }
        }
        .environment(\.dynamicTypeSize, dynamicTypeOverride)
        .background(KriaColor.paper)
        .task { model.projects = PreviewFixtures.projects; model.selectedProject = project; model.libraryProjects = [PreviewFixtures.projects[1]] }
    }

    private var dynamicTypeOverride: DynamicTypeSize {
        if ProcessInfo.processInfo.environment["UI_TEST_DYNAMIC_TYPE_SIZE"] == "accessibility5" { return .accessibility5 }
        if ProcessInfo.processInfo.environment["KRIA_BRAND_LARGE_TEXT"] == "1" { return .accessibility3 }
        return .large
    }
}

/// The three chat screens in the taste proposal, built from the real components.
private struct ChatTasteScreen: View {
    enum Kind { case reply, answered, composer }
    let kind: Kind

    private var project: ProjectSummary {
        kind == .composer ? PreviewFixtures.projects[0] : PreviewFixtures.projects[1]
    }

    var body: some View {
        VStack(spacing: 0) {
            if kind != .composer {
                WorkspaceHeader(project: project, showsEditorSwitch: false, openProjects: {}, openEditor: {}, openAccount: {})
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    switch kind {
                    case .reply: reply
                    case .answered: answered
                    case .composer: composers
                    }
                }
                .padding(.horizontal, kind == .composer ? 0 : 16)
                .padding(.vertical, 20)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            if kind == .reply {
                TasteComposer(placeholder: String(localized: "Add instructions (optional)"))
            } else if kind == .answered {
                TasteComposer(placeholder: String(localized: "Add instructions (optional)"))
            }
        }
        .background(KriaColor.paper)
    }

    private var reply: some View {
        VStack(alignment: .leading, spacing: 20) {
            ChatMessageRow(message: ChatTranscriptMessage(id: "you", role: .user, content: "Let's make a montage"))
            FootageStage(format: .montage, mediaCount: 3, maximumClipCount: 10, uploads: [], progress: UploadProgressStore(), addFootage: {})
            VStack(spacing: 8) {
                clip("ferry.mov")
                clip("galata.mov")
                clip("tram.mov")
            }
            SuggestionChipRow(chips: [
                SuggestionChip(id: "cut", kind: "default_edit", label: "Let Kria cut the first version", message: "Cut the first version", rank: 1, isDefaultEdit: true),
                SuggestionChip(id: "hook", kind: "idea", label: "Add a hook to the opening", message: "Add a hook", rank: 2, why: "The first shot is a quiet one"),
                SuggestionChip(id: "captions", kind: "idea", label: "Add captions", message: "Add captions", rank: 3),
                SuggestionChip(id: "sfx", kind: "idea", label: "Add sound effects", message: "Add sound effects", rank: 4),
            ], send: { _ in })
        }
    }

    private var answered: some View {
        VStack(alignment: .leading, spacing: 20) {
            ChatMessageRow(message: ChatTranscriptMessage(id: "you", role: .user, content: "Suggest an edit."))
            ChatMessageRow(message: ChatTranscriptMessage(id: "ask", role: .assistant, content: "Which do you prefer?"))
            HStack {
                Spacer(minLength: 64)
                KriaYouChose(text: "Keep it strictly chronological")
            }
            ChatMessageRow(message: ChatTranscriptMessage(id: "got", role: .assistant, content: "Got it. I'll keep every clip in the order you filmed it."))
        }
    }

    private var composers: some View {
        VStack(alignment: .leading, spacing: 16) {
            composerRow("Empty new chat", TasteComposer(placeholder: String(localized: "Describe your video"), canAttach: false))
            composerRow("Empty", TasteComposer())
            composerRow("Ready to send", TasteComposer(text: "Make the opening faster"))
            composerRow("Multi-line", TasteComposer(text: "Make the opening faster, cut the tram clip in half and put the captions low in white"))
            composerRow("Sending", TasteComposer(text: "Make the opening faster", isSending: true))
            composerRow("Answering a question", TasteComposer(text: "", placeholder: String(localized: "Type your answer"), answering: "question"))
        }
    }

    private func composerRow(_ title: String, _ composer: TasteComposer) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(verbatim: title).kriaType(.caption).foregroundStyle(KriaColor.mutedInk).padding(.horizontal, 16)
            composer
        }
    }

    private func clip(_ name: String) -> some View {
        KriaMediaRow(name: name, status: .ready("Video · Ready"), trailing: .check, onFill: true) {
            RoundedRectangle(cornerRadius: 6, style: .continuous).fill(KriaColor.selectionSoft)
        }
    }
}

private struct TasteComposer: View {
    var text = ""
    var isSending = false
    var placeholder = String(localized: "Add instructions (optional)")
    var answering: String? = nil
    var canAttach = true
    @FocusState private var focused: Bool
    @State private var draft = ""

    var body: some View {
        ChatComposer(
            text: $draft, isSending: isSending, canAttach: canAttach, placeholder: placeholder,
            answering: answering, isFocused: $focused, attach: {}, send: {}
        )
        .onAppear { draft = text }
    }
}

/// Screen 1 of the five-item chat upgrade, built from the real header, strip, bubbles and look carousel.
private struct ChatFiveItemPreview: View {
    @FocusState private var composerFocused: Bool
    @State private var text = ""

    private var project: ProjectSummary {
        var named = PreviewFixtures.projects[1]
        named.title = "Fenerbahce LASK Away Vlog"
        return named
    }

    private var lookMessage: ChatTranscriptMessage {
        var message = ChatTranscriptMessage(id: "look", role: .assistant, content: "Pick a text look")
        message.choiceQuestion = lookQuestion
        return message
    }

    private var lookQuestion: ChoiceQuestion {
        ChoiceQuestion(
            version: 1,
            questionID: "preview-look",
            options: [
                .init(key: "A1", label: "Editorial serif", detail: nil, recommended: true),
                .init(key: "A2", label: "Bold labels", detail: nil, recommended: false),
                .init(key: "A3", label: "Centred display serif", detail: nil, recommended: false),
                .init(key: "B1", label: "Word pop", detail: nil, recommended: false),
            ],
            allowFreeText: true,
            kind: "text_design"
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            WorkspaceHeader(
                project: project,
                showsEditorSwitch: false,
                format: .montage,
                changeFormat: {},
                openProjects: {},
                openEditor: {},
                openAccount: {}
            )
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    ChatMediaStrip(items: previewItems, showsAdd: true, add: {})
                    ChatMessageRow(message: ChatTranscriptMessage(
                        id: "you",
                        role: .user,
                        content: "Last week I went to fenerbahce away against lask in champions league. Add details from the match and create a vlog. Fast switch between images I first landed in Salzburg and took some of these pictures before going to Linz for the game."
                    ))
                    ChatMessageRow(
                        message: lookMessage,
                        projectID: project.id,
                        choiceAsk: AskCardState(phase: .open, isBusy: false, submit: { _, _ in })
                    )
                    KriaYouChose(text: "Centred display serif")
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 16)
            }
            ChatComposer(
                text: $text, isSending: false, canAttach: true,
                placeholder: String(localized: "Message Kria"),
                isFocused: $composerFocused, attach: {}, send: {}
            )
        }
        .background(KriaColor.paper)
        .accessibilityIdentifier("five-item-preview")
    }

    private var previewItems: [ChatMediaStripItem] {
        let colors: [Color] = [
            Color(red: 0x8A / 255, green: 0xA0 / 255, blue: 0xB8 / 255),
            Color(red: 0xC4 / 255, green: 0x5C / 255, blue: 0x4A / 255),
            Color(red: 0xD9 / 255, green: 0xC2 / 255, blue: 0x7A / 255),
            Color(red: 0x6E / 255, green: 0x8B / 255, blue: 0x74 / 255),
            Color(red: 0x4F / 255, green: 0x62 / 255, blue: 0x78 / 255),
            Color(red: 0xB7 / 255, green: 0xC4 / 255, blue: 0xB0 / 255),
        ]
        return (0..<19).map { index in
            ChatMediaStripItem(
                id: "preview-\(index)",
                kind: index < 4 ? .video : .photo,
                durationS: index < 4 ? Double(8 + index * 3) : nil,
                accessibilityID: "media-strip-preview-\(index)",
                thumbnail: AnyView(colors[index % colors.count])
            )
        }
    }
}

/// A long transcript under the real composer, held away from the end so the bottom fade is live.
private struct TranscriptFadePreview: View {
    private let lines = [
        "The ferry leaves before the light changes.",
        "Galata is still in the shade.",
        "The tram turns onto the avenue.",
        "Keep every clip in the order it was filmed.",
        "The first shot is a quiet one.",
        "Add a hook to the opening.",
        "Captions sit low, in white.",
        "The sound of the water stays under the cut.",
        "Don't rush the second clip.",
        "Leave the last frame on the bridge.",
        "This line should soften as it reaches the composer.",
        "And this one continues underneath it.",
    ]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                ForEach(0..<48, id: \.self) { index in
                    let line = lines[index % lines.count]
                    if index.isMultiple(of: 5) {
                        HStack {
                            Spacer(minLength: 64)
                            Text(verbatim: line)
                                .kriaType(.body)
                                .foregroundStyle(KriaColor.ink)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                                .background(KriaColor.selectionSoft, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                        }
                    } else {
                        Text(verbatim: line)
                            .kriaType(.body)
                            .foregroundStyle(KriaColor.ink)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 20)
        }
        .kriaScrollEdgeFade(length: ScrollEdgeFadeMetrics.ChatPaperScrim.height, aboveBottomInset: true, paperBottomScrim: true)
        .safeAreaInset(edge: .top, spacing: 0) {
            WorkspaceHeader(project: PreviewFixtures.projects[1], showsEditorSwitch: false, openProjects: {}, openEditor: {}, openAccount: {})
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            TasteComposer(placeholder: String(localized: "Add instructions (optional)"))
        }
        .background(KriaColor.paper)
    }
}
#endif
