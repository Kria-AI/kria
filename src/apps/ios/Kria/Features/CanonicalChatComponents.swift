import SwiftUI
import UIKit

struct CanonicalPrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    var fill = KriaColor.butter
    var foreground = KriaColor.ink

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(KriaFont.body(14).weight(.semibold))
            .foregroundStyle(foreground)
            .frame(maxWidth: .infinity, minHeight: 48)
            .padding(.horizontal, 16)
            .background(fill)
            .clipShape(Capsule())
            .opacity(isEnabled ? (configuration.isPressed ? 0.72 : 1) : 0.45)
    }
}

struct CanonicalSecondaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(KriaFont.body(14).weight(.semibold))
            .foregroundStyle(KriaColor.ink)
            .frame(maxWidth: .infinity, minHeight: 48)
            .padding(.horizontal, 16)
            .background(configuration.isPressed ? KriaColor.fillPressed : KriaColor.fill)
            .clipShape(Capsule())
            .opacity(isEnabled ? 1 : 0.45)
    }
}

extension EnvironmentValues {
    @Entry var projectsDrawerOpen = false
    @Entry var projectsDrawerProgress: CGFloat = 0
}

struct WorkspaceSurface: View {
    @Environment(\.projectsDrawerProgress) private var progress

    var body: some View {
        KriaColor.paper.overlay { KriaColor.menu.opacity(Double(progress)) }
            .ignoresSafeArea(.container)
    }
}

struct WorkspaceHeader: View {
    @Environment(\.projectsDrawerOpen) private var projectsDrawerOpen
    let project: ProjectSummary
    let showsEditorSwitch: Bool
    var format: CreationFormat? = nil
    var changeFormat: (() -> Void)? = nil
    let openProjects: () -> Void
    let openEditor: () -> Void
    let openAccount: () -> Void
    @EnvironmentObject private var model: AppModel

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Button(action: openProjects) { KriaIcon(.menu).frame(width: 44, height: 44).kriaFloatingSurface(Circle()) }
                    .accessibilityLabel(projectsDrawerOpen ? String(localized: "Close projects") : String(localized: "Open projects"))
                    .accessibilityIdentifier("workspace-menu-toggle")
                VStack(spacing: 0) {
                    let title = project.hasNamedWorkspaceTitle ? project.workspaceTitle : ""
                    if title.isEmpty && format == nil {
                        Color.clear.frame(height: 44).accessibilityHidden(true)
                    } else {
                        if !title.isEmpty {
                            Text(title)
                                .kriaType(.button)
                                .foregroundStyle(KriaColor.ink)
                                .lineLimit(1)
                                .accessibilityIdentifier("workspace-project-title")
                                .accessibilityHidden(projectsDrawerOpen)
                        }
                        if let format, let changeFormat {
                            FormatHeaderPill(format: format, change: changeFormat)
                                .accessibilityHidden(projectsDrawerOpen)
                                .allowsHitTesting(!projectsDrawerOpen)
                                .background(alignment: .center) {
                                    Color.clear.accessibilityIdentifier("format-header-pill")
                                }
                        }
                    }
                }
                .frame(maxWidth: .infinity)
                ProjectActionsMenu(project: project, floating: true)
                    .accessibilityHidden(projectsDrawerOpen)
                    .allowsHitTesting(!projectsDrawerOpen)
            }
            .padding(.horizontal, 16)
            .frame(minHeight: 44)
            if showsEditorSwitch {
                WorkspaceModeSwitch(selected: .chat, onEditor: openEditor)
                    .accessibilityHidden(projectsDrawerOpen)
                    .allowsHitTesting(!projectsDrawerOpen)
            }
        }
        .foregroundStyle(KriaColor.ink)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("workspace-header")
    }
}

struct ProjectsDrawer: View {
    let close: () -> Void
    let openGallery: () -> Void
    var openRecaps: (() -> Void)? = nil
    var openAccount: () -> Void = {}
    var openCollections: (() -> Void)? = nil
    @EnvironmentObject private var model: AppModel
    @AccessibilityFocusState private var menuFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 24) {
            HStack {
                KriaWordmark().accessibilityFocused($menuFocused)
                Spacer()
            }.padding(.horizontal, 12)
            Button(action: openGallery) {
                HStack(spacing: 12) {
                    KriaIcon(.gallery)
                    Text("Gallery").kriaType(.body)
                    Spacer()
                    Text(String(localized: "\(model.libraryProjects.count)\(model.libraryNextCursor == nil ? "" : "+") videos")).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                }.frame(minHeight: 48).padding(.horizontal, 8).contentShape(Rectangle())
            }
            .buttonStyle(DrawerRowPressStyle())
            if let openRecaps {
                Button(action: openRecaps) {
                    HStack(spacing: 12) {
                        Image(systemName: "calendar").font(.system(size: 18)).frame(width: 22, height: 22)
                        Text("Year recap").kriaType(.body)
                        Spacer()
                    }.frame(minHeight: 48).padding(.horizontal, 8).contentShape(Rectangle())
                }
                .buttonStyle(DrawerRowPressStyle()).accessibilityIdentifier("year-recap-open")
            }
            if let openCollections {
                Button(action: openCollections) {
                    HStack(spacing: 12) {
                        Image(systemName: "photo.stack").font(.system(size: 18, weight: .regular)).frame(width: 22, height: 22)
                        Text("Camera roll").kriaType(.body)
                        Spacer()
                    }
                    .frame(minHeight: 48).padding(.horizontal, 8).contentShape(Rectangle())
                    .background(model.showsCameraRoll ? KriaColor.selectionSoft : .clear, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                }
                .buttonStyle(DrawerRowPressStyle()).accessibilityIdentifier("camera-roll-collection-open")
                .accessibilityAddTraits(model.showsCameraRoll ? .isSelected : [])
            }
            VStack(alignment: .leading, spacing: 10) {
                Text("Recent chats").kriaType(.button).foregroundStyle(KriaColor.ink).padding(.horizontal, 8)
                    .onAppear { Perf.end("drawer.open") }
                ScrollView(showsIndicators: false) {
                    LazyVStack(spacing: 3) {
                        if model.projects.isEmpty {
                            switch model.projectsState {
                            case .idle, .loading:
                                KriaContentSkeleton(layout: .rows, label: "Loading your projects…").padding(12)
                            default:
                                Text("No projects yet").kriaType(.body).padding(12)
                            }
                            if case .failed = model.projectsState {
                                Button("Try again") { Task { await model.loadProjects() } }.buttonStyle(KriaSecondaryButtonStyle())
                            }
                        }
                        ForEach(model.projects) { project in
                            HStack(spacing: 0) {
                                Button { model.selectProject(project); close() } label: {
                                    ProjectDrawerRow(project: model.recapSummary(project), isSelected: !model.showsCameraRoll && project.id == model.selectedProject?.id)
                                }.buttonStyle(DrawerRowPressStyle())
                                ProjectActionsMenu(project: project)
                            }.background(!model.showsCameraRoll && project.id == model.selectedProject?.id ? KriaColor.selectionSoft : .clear, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }
                        if model.projectsNextCursor != nil {
                            // Reaching the end of the loaded chats fetches the next older page.
                            KriaActivity(size: 20).padding(12).frame(maxWidth: .infinity)
                                .accessibilityIdentifier("drawer-loading-older-chats")
                                .onAppear { Task { await model.loadMoreProjects() } }
                        }
                    }
                }
            }
            Spacer(minLength: 0)
            HStack {
                NewChatButton(afterCreate: close)
                Spacer()
                Button(action: openAccount) { KriaIcon(.settings).frame(width: 44, height: 44) }
                    .accessibilityLabel("Open account")
            }
        }
        .padding(.horizontal, 14).padding(.top, 8).padding(.bottom, 20)
        .frame(maxWidth: .infinity, maxHeight: .infinity).background(KriaColor.paper)
        .accessibilityAction(.escape, close)
        .foregroundStyle(KriaColor.ink)
        .task { menuFocused = true }
    }
}

/// Pressed fill for a drawer row. The row stays put; only the fill answers the finger.
private struct DrawerRowPressStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .background(
                configuration.isPressed ? KriaColor.fill : Color.clear,
                in: RoundedRectangle(cornerRadius: 14, style: .continuous)
            )
            .animation(KriaMotion.press, value: configuration.isPressed)
    }
}

struct ProjectDrawerRow: View {
    let project: ProjectSummary
    let isSelected: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(project.workspaceTitle).kriaType(.body).lineLimit(1)
            Text(project.workspaceStatusLabel).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
        }
        .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading).padding(.horizontal, 8)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

struct ChatMessageRow: View {
    let message: ChatTranscriptMessage
    var onSelectOption: ((String) -> Void)? = nil
    /// False while the chat is still what this phone kept (KRI-1846): the options are drawn, but not tappable.
    var optionsAreOpen = true
    var responseStartedAt: Date? = nil
    /// KRI-207: names for the receipt chips, keyed by requirement id (the brief, once loaded).
    var requirements: [String: CreativeBriefRequirement] = [:]
    /// The brief has loaded, or its fetch definitively failed; until then the chips wait.
    var briefSettled = false
    /// Starts a correction for a guessed name; nil hides the "Guessed names" row.
    var onCorrectGuess: ((InferredLabel) -> Void)? = nil
    /// KRI-282: how to present `message.clipQuestion`. nil (old server, flag off, not a question) = text question only.
    var clipSelectionMode: ClipSelectionCardMode? = nil
    var clipSelectionMedia: [CreationAttachedMedia] = []
    /// KRI-694: the chat's reply language, which the clip answer is posted in.
    var clipSelectionLanguage: ClipAnswerLanguage = .english
    /// KRI-374: how to present `message.songOrderQuestion`. nil (old server, flag off, not the open ask) = text only.
    var songOrder: AskCardState<String, (SongOrderSubmission, String) -> Void>? = nil
    var songOrderMedia: [CreationAttachedMedia] = []
    /// KRI-561: set when the server advertises `song_order_placements`; the order question is then the song timeline.
    var songTimeline: SongTimelineConfiguration? = nil
    var songDurationS: Double? = nil
    var projectID: UUID? = nil
    /// KRI-282: how to present `message.choiceQuestion`. nil (old server, flag off, not the open ask) = text question only.
    var choiceAsk: AskCardState<String, (ChoiceSelectionSubmission, String) -> Void>? = nil
    /// KRI-802: set when this reply asks the choice card and the clip picker together; their answers wait here and
    /// go out on one turn. The cards then follow the reply's own order: the choice first, then the clips.
    var questionBatch: QuestionBatch? = nil
    /// KRI-588: how to present `message.songRangeQuestion`. nil (old server, flag off, not a question) = text only.
    var songRangeMode: SongRangeCardMode? = nil
    /// KRI-901: how to present `message.protectedRegionQuestion`. nil (old server, not a question) = text only.
    var objectMarkMode: ObjectMarkCardMode? = nil
    /// KRI-723: how to present `message.momentOrderQuestion`. nil (old server, not the open ask) = text only.
    var momentOrder: AskCardState<String, (MomentOrderAnswer) -> Void>? = nil
    /// KRI-1591: the clip-order strip under this message (it carries its own thumbnails). nil = nothing.
    var clipOrder: ClipOrderStripInput? = nil
    /// Tappable answers for a plain `assistant_response` question. nil = not the newest unanswered question
    /// (or no options): no chips are drawn, so history never keeps stale tappable answers.
    var replyOptionsMode: ReplyOptionsMode? = nil
    /// KRI-815: how to present `message.voiceoverScript`. nil (old server, flag off, no script) = the reply text,
    /// which holds the script too.
    var voiceoverScriptMode: VoiceoverScriptCardMode? = nil
    /// "Type my own" on a choice card: hands the creator the composer for this question; nil hides the row.
    var answerOwn: (() -> Void)? = nil
    /// KRI-1560: the pencil beside a title Kria wrote from the creator's words: hands those words to the composer.
    var editOption: ((String) -> Void)? = nil
    /// The creator is typing their own answer, so every answer block is disabled.
    var isAnsweringOwn = false
    /// KRI-802: undoes the held choice of a reply that also asks for clips.
    var changeHeldChoice: (() -> Void)? = nil

    /// With the script card shown, the reply text drops the script it ends with (the card holds it).
    private var shownContent: String {
        var content = message.displayedContent
        if choiceAsk != nil, message.choiceQuestion?.usesStyleCarousel == true {
            // The carousel carries the one-line "Pick a text look" prompt.
            return ""
        }
        if choiceAsk != nil, let question = message.choiceQuestion {
            let footer = question.options.map(\.label).joined(separator: " · ")
            // KRI-1816: a row card shows its rows itself.
            let onCard = Set([footer] + question.rows.map(\.line))
            content = content.components(separatedBy: "\n").filter { !onCard.contains($0.trimmingCharacters(in: .whitespaces)) }
                .joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if voiceoverScriptMode != nil, let script = message.voiceoverScript {
            content = script.reply(from: content)
        }
        return content
    }

    private static let userBubbleShape = RoundedRectangle(cornerRadius: 20, style: .continuous)

    var body: some View {
        if message.role == .user {
            HStack {
                Spacer(minLength: 64)
                Text(message.content)
                    .kriaType(.body)
                    .multilineTextAlignment(.leading)
                    .foregroundStyle(KriaColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background { Self.userBubbleShape.fill(KriaColor.selectionSoft) }
                    .opacity(message.isPending ? 0.68 : 1)
                    .copyableMessage(message.content, previewShape: Self.userBubbleShape)
                    .accessibilityLabel(String(localized: "You: \(message.content)"))
                    .accessibilityIdentifier("chat-message-\(message.id)")
                    .onAppear {
                        if message.isPending { Perf.endOpenOnNextFrame("chat.send.toBubble") }
                        Perf.endOpenOnNextFrame("launch.toPixels", "chat.toPixels")
                    }
            }
            .frame(maxWidth: .infinity)
        } else {
            VStack(alignment: .leading, spacing: 7) {
                // Only the reply text is long-pressable, so the option chips
                // below keep their plain taps.
                if message.isProposal {
                    Text("Proposed direction").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
                // With receipts and a server `reply_lead`, the lead replaces the long prose: the receipt rows
                // below carry each fact once. No lead (old server) = today's text, unchanged.
                if !shownContent.isEmpty {
                    ChatResponseText(content: shownContent, startedAt: responseStartedAt)
                        .kriaType(.body)
                        .foregroundStyle(KriaColor.ink)
                        .copyableMessage(shownContent, previewShape: RoundedRectangle(cornerRadius: 8, style: .continuous))
                        // On the text, not the stack: a stack's label is applied to
                        // every child, which read each option chip as the question.
                        .accessibilityLabel(String(localized: "Kria: \(shownContent)"))
                }
                if let clipOrder {
                    ClipOrderStripCard(clipOrder, projectID: projectID)
                }
                if !message.options.isEmpty, let onSelectOption {
                    QuestionOptionsRow(
                        options: message.options,
                        recommendedOption: message.recommendedOption,
                        select: onSelectOption
                    )
                    .disabled(!optionsAreOpen)
                }
                if !message.replyOptions.isEmpty, let replyOptionsMode {
                    ReplyOptionRows(options: message.replyOptions, mode: replyOptionsMode)
                }
                if questionBatch != nil { choiceCard }
                if let question = message.clipQuestion, let clipSelectionMode {
                    ClipSelectionCard(question: question, media: clipSelectionMedia, projectID: projectID, mode: clipSelectionMode,
                                      language: clipSelectionLanguage, note: questionBatch?.clipsNote)
                        .id(question.questionID)
                }
                if let question = message.songOrderQuestion, let songOrder, let projectID {
                    if let songTimeline {
                        SongTimelineCard(question: question, media: songOrderMedia, projectID: projectID, phase: songOrder.phase,
                                         isBusy: songOrder.isBusy, submit: songOrder.submit,
                                         configuration: songTimeline, songDurationS: songDurationS)
                            .id(question.questionID)
                    } else {
                        SongOrderCard(question: question, media: songOrderMedia, projectID: projectID, phase: songOrder.phase,
                                      isBusy: songOrder.isBusy, submit: songOrder.submit)
                            .id(question.questionID)
                    }
                }
                if let question = message.songRangeQuestion, let songRangeMode {
                    SongRangeQuestionCard(question: question, fallbackDurationS: songDurationS, mode: songRangeMode)
                        .id(question.questionID)
                }
                if let question = message.protectedRegionQuestion, let objectMarkMode {
                    ObjectMarkCard(question: question, projectID: projectID, mode: objectMarkMode)
                        .id(question.questionID)
                }
                if let question = message.momentOrderQuestion, let momentOrder {
                    MomentOrderCard(question: question, projectID: projectID, language: clipSelectionLanguage,
                                    phase: momentOrder.phase, isBusy: momentOrder.isBusy, submit: momentOrder.submit)
                        .id(question.questionID)
                }
                if questionBatch == nil { choiceCard }
                if let script = message.voiceoverScript, let voiceoverScriptMode {
                    VoiceoverScriptCard(script: script, mode: voiceoverScriptMode)
                        .id("\(script.scriptID)-\(script.revision)")
                }
                if message.collapsesReplyDetails {
                    collapsedReceipts
                } else if !message.receipts.isEmpty {
                    let review = message.isAuthoritativeReview && !message.usesReplyLead
                    let receipts = review
                        ? ReviewReceiptPresentation.rowsNotAlreadyExplained(message.receipts, requirements: requirements, prose: shownContent)
                        : message.receipts
                    let guesses = message.receipts.flatMap(\.inferredLabels)
                    if !receipts.isEmpty || !guesses.isEmpty {
                        RequirementChipsView(
                            receipts: receipts, requirements: requirements, titlesReady: briefSettled,
                            alsoChanged: message.usesReplyLead ? message.alsoChanged : [],
                            showsReasons: message.usesReplyLead || review, alwaysShowTitles: review,
                            hideNeutralUncheckedReason: review, correct: onCorrectGuess, inferredLabels: guesses
                        )
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// A long reply told as its lead: misses and partial results stay visible, everything else is one tap away.
    @ViewBuilder private var collapsedReceipts: some View {
        let presentation = ReplyDetailsPresentation(receipts: message.receipts, sections: message.replyDetails ?? [], rowIDs: message.replyRowIDs)
        let guesses = message.receipts.flatMap(\.inferredLabels)
        VStack(alignment: .leading, spacing: 12) {
            if !presentation.visibleReceipts.isEmpty || !guesses.isEmpty || !message.alsoChanged.isEmpty {
                RequirementChipsView(
                    receipts: presentation.visibleReceipts, requirements: requirements, titlesReady: briefSettled,
                    alsoChanged: message.alsoChanged, alwaysShowTitles: true, hideNeutralUncheckedReason: true,
                    correct: onCorrectGuess, inferredLabels: guesses
                )
            }
            ForEach(Array(presentation.visibleSections.enumerated()), id: \.offset) { _, section in
                ReplyDetailSectionView(section: section)
            }
            if presentation.count > 0 {
                ReplyDetailsDisclosure(count: presentation.count, identifier: "reply-details-toggle-\(message.id)") {
                    if !presentation.hiddenReceipts.isEmpty {
                        RequirementChipsView(
                            receipts: presentation.hiddenReceipts, requirements: requirements, titlesReady: briefSettled,
                            alwaysShowTitles: true, hideNeutralUncheckedReason: true, correct: nil
                        )
                    }
                    ForEach(Array(presentation.hiddenSections.enumerated()), id: \.offset) { _, section in
                        ReplyDetailSectionView(section: section)
                    }
                }
            }
        }
        .padding(.top, 2)
    }

    @ViewBuilder private var choiceCard: some View {
        if let question = message.choiceQuestion, let choiceAsk {
            ChoiceQuestionCard(question: question, phase: choiceAsk.phase, isBusy: choiceAsk.isBusy, submit: choiceAsk.submit,
                               heldKey: questionBatch?.choice?.optionKey, note: questionBatch?.choiceNote,
                               changeHeld: questionBatch?.choice != nil ? changeHeldChoice : nil,
                               typeMyOwn: answerOwn, edit: editOption, isTyping: isAnsweringOwn,
                               allowsDecide: questionBatch == nil, projectID: projectID)
                .id(question.questionID)
        }
    }
}

extension View {
    /// Long-press Copy for chat text, which plain SwiftUI `Text` can't select.
    /// (`.textSelection(.enabled)` would also copy only the whole message on
    /// iOS.) VoiceOver gets the same Copy as an action, since the menu alone
    /// exposes none.
    func copyableMessage(_ text: String, previewShape: some Shape) -> some View {
        modifier(CopyableMessage(text: text, previewShape: previewShape))
    }
}

private struct CopyableMessage<PreviewShape: Shape>: ViewModifier {
    let text: String
    let previewShape: PreviewShape

    func body(content: Content) -> some View {
        content
            .contentShape(.contextMenuPreview, previewShape)
            .contextMenu {
                Button("Copy", systemImage: "doc.on.doc", action: copy)
            }
            .accessibilityAction(named: "Copy", copy)
    }

    private func copy() {
        UIPasteboard.general.string = text
    }
}

private struct AssistantHeading: View {
    let title: String
    let bodyText: String?
    var isFormatHeading = false

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .kriaType(isFormatHeading ? .title : .heading)
                .foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
            if let bodyText {
                Text(bodyText)
                    .kriaType(.body)
                    .foregroundStyle(KriaColor.mutedInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Custom drag surfaces (not scroll views) that keep their own drags while the drawer is closed. Sideways scroll views and
/// text-selection handles are found by `DrawerGestureTracking.startsOnOwnDrag`.
struct DrawerGestureExclusionPreference: PreferenceKey {
    static var defaultValue: [CGRect] { [] }
    static func reduce(value: inout [CGRect], nextValue: () -> [CGRect]) { value += nextValue() }
}

struct FormatStage: View {
    let formats: [CreationFormat]
    let isBusy: Bool
    let select: (CreationFormat) -> Void
    var openRecaps: (() -> Void)?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.scenePhase) private var scenePhase
    // Recaps create local editor drafts, so there's no server upload format to submit.
    private enum Choice: Hashable {
        case format(CreationFormat), recap
    }
    private var choices: [Choice] {
        var options = formats.map(Choice.format)
        if openRecaps != nil { options.insert(.recap, at: min(2, options.count)) }
        return options
    }
    @State private var leadingFormat: Choice?
    @State private var visible = true
    @State private var rowWidth: CGFloat = 361

    private var autoplay: Bool {
        visible && scenePhase == .active && !reduceMotion && !isBusy &&
        ProcessInfo.processInfo.environment["UI_TEST_REDUCE_MOTION"] != "1" && UIAccessibility.isVideoAutoplayEnabled
    }

    /// Accessibility sizes go back to one card at a time. Every other size fits three across.
    private var usesLegacyScroller: Bool { dynamicTypeSize.isAccessibilitySize }

    private var tileImage: CGSize {
        usesLegacyScroller ? FormatTileMetrics.image : FormatTileMetrics.fitted(in: max(rowWidth, 1))
    }

    /// Room under the card for a label that wraps, and never truncates at accessibility sizes.
    private var labelSlot: CGFloat {
        if dynamicTypeSize.isAccessibilitySize { return 160 }
        if dynamicTypeSize >= .xxLarge { return 84 }
        return 56
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            AssistantHeading(
                title: String(localized: "What are we making?"),
                bodyText: nil,
                isFormatHeading: true
            )
            carousel
        }
        .padding(.top, 8)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { rowWidth = $0 }
        .onAppear { if leadingFormat == nil { leadingFormat = choices.first } }
        .onChange(of: choices) { _, values in
            if let leadingFormat, !values.contains(leadingFormat) { self.leadingFormat = values.first }
        }
    }

    private var carousel: some View {
        let image = tileImage
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: FormatTileMetrics.gap) {
                ForEach(choices, id: \.self) { choice in
                    Group {
                        switch choice {
                        case .recap:
                            RecapFormatCard(image: image, wrapsFreely: usesLegacyScroller, select: { openRecaps?() })
                        case .format(let format) where format == .slides:
                            SlidePostFormatCard(image: image, wrapsFreely: usesLegacyScroller, isBusy: isBusy,
                                                active: leadingFormat == choice && autoplay) { select(format) }
                        case .format(let format):
                            FormatVideoCard(format: format, image: image, wrapsFreely: usesLegacyScroller, isBusy: isBusy,
                                            active: leadingFormat == choice, allowed: autoplay) { select(format) }
                        }
                    }
                    .id(choice)
                }
            }
            .scrollTargetLayout()
        }
        .modifier(FormatCarouselSnap(trailingInset: max(0, rowWidth - image.width)))
        .scrollPosition(id: $leadingFormat, anchor: .leading)
        .accessibilityIdentifier("format-carousel")
        .frame(height: image.height + 8 + labelSlot)
        .onScrollVisibilityChange(threshold: 0.5) { visible = $0 }
    }
}

/// Snaps to a card so the leading format is the one that plays. The trailing margin lets the last
/// card reach the leading edge. At the default text size three cards still fit in the row.
private struct FormatCarouselSnap: ViewModifier {
    let trailingInset: CGFloat

    func body(content: Content) -> some View {
        content
            .contentMargins(.trailing, trailingInset, for: .scrollContent)
            .scrollTargetBehavior(.viewAligned)
    }
}

private struct RecapFormatCard: View {
    let image: CGSize
    let wrapsFreely: Bool
    let select: () -> Void

    var body: some View {
        Button(action: select) {
            VStack(alignment: .leading, spacing: 8) {
                VStack(spacing: 2) {
                    ForEach(["featured-lisbon", "trulli-street", "featured-sunset"], id: \.self) { name in
                        BundledPosterImage(name: name).scaledToFill()
                            .frame(width: image.width, height: (image.height - 4) / 3).clipped()
                    }
                }
                .background(.white)
                .overlay {
                    Text(verbatim: String(Calendar(identifier: .gregorian).component(.year, from: Date())))
                        .font(.system(size: image.width * 0.36, weight: .medium, design: .serif).italic())
                        .foregroundStyle(.white).shadow(color: .black.opacity(0.55), radius: 5, y: 1)
                }
                .clipShape(RoundedRectangle(cornerRadius: FormatTileMetrics.radius, style: .continuous))
                FormatTileLabel(String(localized: "Year recap"), wrapsFreely: wrapsFreely)
            }.frame(width: image.width, alignment: .leading)
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityLabel("Year recap")
        .accessibilityIdentifier("format-year-recap")
    }
}

private struct FormatVideoCard: View {
    let format: CreationFormat
    let image: CGSize
    var wrapsFreely = false
    let isBusy: Bool
    let active: Bool
    let allowed: Bool
    let select: () -> Void
    @State private var paused = false
    @State private var playing = false

    private var edit: FeaturedEdit? { format.previewEdit }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ZStack(alignment: .bottomTrailing) {
                Button(action: select) {
                    Group {
                        if let edit {
                            FeaturedEditPreview(edit: edit, active: active, allowed: allowed && !paused,
                                                loops: true, playingChanged: { playing = $0 })
                        } else {
                            BundledPosterImage(name: format.imageName).scaledToFill()
                        }
                    }
                    .frame(width: image.width, height: image.height)
                    .clipped()
                    .clipShape(RoundedRectangle(cornerRadius: FormatTileMetrics.radius, style: .continuous))
                    .contentShape(Rectangle())
                }
                .buttonStyle(KriaControlPressStyle())
                .disabled(isBusy)
                .accessibilityLabel(format.title)
                .accessibilityValue(edit == nil ? String(localized: "Image preview") : playing ? String(localized: "Playing preview") : String(localized: "Paused preview"))
                .accessibilityIdentifier("format-\(format.serverValue)")
                .accessibilityHint(String(localized: "Choose \(format.title) as this creation format"))
                if edit != nil, active {
                    FormatPreviewPause(paused: paused, toggle: { paused.toggle() },
                                       identifier: "format-preview-playback-\(format.serverValue)")
                }
            }
            FormatTileLabel(format.title, wrapsFreely: wrapsFreely)
        }
        .frame(width: image.width, alignment: .leading)
    }
}

private struct SlidePostFormatCard: View {
    let image: CGSize
    var wrapsFreely = false
    let isBusy: Bool
    let active: Bool
    let select: () -> Void
    @State private var paused = false
    @State private var slideIndex = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ZStack(alignment: .bottomTrailing) {
                Button(action: select) {
                    SlidePostFormatCover(index: $slideIndex, paused: $paused, active: active)
                        .frame(width: image.width, height: image.height)
                        .clipShape(RoundedRectangle(cornerRadius: FormatTileMetrics.radius, style: .continuous))
                        .contentShape(Rectangle())
                }
                .buttonStyle(KriaControlPressStyle())
                .disabled(isBusy)
                .accessibilityIdentifier("format-slides")
                .accessibilityLabel(String(localized: "Slider", comment: "Name of the slideshow-post format"))
                .accessibilityValue(String(localized: "Slide \(slideIndex % SlidePostFormatCover.frames.count + 1) of \(SlidePostFormatCover.frames.count)"))
                .accessibilityHint(String(localized: "Choose Slider as this creation format"))
                // The swipe strip must not expand the selection button's accessibility frame.
                .accessibilityElement(children: .ignore)

                // This is a sibling of the format-selection button. Nesting a
                // Button inside a Button sends the pause tap to the card too.
                if active {
                    FormatPreviewPause(paused: paused, toggle: { paused.toggle() }, identifier: "slide-format-cover-playback")
                }
            }
            FormatTileLabel(String(localized: "Slider", comment: "Name of the slideshow-post format"), wrapsFreely: wrapsFreely)
        }
        .frame(width: image.width, alignment: .leading)
    }
}

/// A format name under its card. Two lines at ordinary sizes; at accessibility sizes it wraps in full.
private struct FormatTileLabel: View {
    let title: String
    var wrapsFreely = false
    init(_ title: String, wrapsFreely: Bool = false) {
        self.title = title
        self.wrapsFreely = wrapsFreely
    }

    var body: some View {
        Text(title)
            .kriaType(.button)
            .foregroundStyle(KriaColor.ink)
            .lineLimit(wrapsFreely ? nil : 2)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// 28pt ink disc inside a 44pt hit target, sitting in the card's bottom-right corner.
private struct FormatPreviewPause: View {
    let paused: Bool
    let toggle: () -> Void
    let identifier: String

    var body: some View {
        Button(action: toggle) {
            Image(systemName: paused ? "play.fill" : "pause.fill")
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(KriaColor.paper)
                .frame(width: 28, height: 28)
                .background(KriaColor.ink.opacity(0.38), in: Circle())
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityLabel(paused ? String(localized: "Play format preview") : String(localized: "Pause format preview"))
        .accessibilityIdentifier(identifier)
    }
}

/// Footage-step wording that depends on the server's clip cap.
enum FootageStageCopy {
    /// "1 clip", "10 clips".
    static func count(_ value: Int, _ noun: String) -> String {
        switch noun {
        case "item": String(localized: "\(value) items")
        case "clip": String(localized: "\(value) clips")
        case "file": String(localized: "\(value) files")
        default: "\(value) \(noun)\(value == 1 ? "" : "s")"
        }
    }

    /// Talking to camera: one take, or (KRI-719) the take plus clips shown
    /// while the creator talks when the server allows more than one.
    static func talkingBody(maximumClipCount: Int) -> String {
        maximumClipCount > 1
            ? String(localized: "Record yourself talking, or upload that video. Add clips to show while you talk.")
            : String(localized: "Record one clear take, or upload one you already have. I’ll keep your voice at the center.")
    }

    /// The Add media sheet's footage subtitle.
    static func attachmentSubtitle(talking: Bool, maximumClipCount: Int) -> String {
        guard talking else { return String(localized: "Choose the clips you want Kria to work with.") }
        return maximumClipCount > 1
            ? String(localized: "Record yourself, or upload a video you already have. Add clips to show while you talk.")
            : String(localized: "Record yourself, or upload a video you already have.")
    }
}

/// Per-upload progress, read by the views that draw it rather than held as `@State` by the whole workspace: a
/// progress tick used to re-evaluate the entire chat screen (every row, the composer, the timeline), several times
/// a second for as long as anything uploaded. Observation re-runs only the bodies that read `values`.
@Observable final class UploadProgressStore {
    var values: [UUID: Double] = [:]
}

struct FootageStage: View {
    let format: CreationFormat
    let mediaCount: Int
    let maximumClipCount: Int
    let uploads: [UploadRecoveryRecord]
    /// Clips still being prepared or chosen. They are not in `uploads` yet, but Continue must wait
    /// for them or it would proceed with fewer clips than the user picked.
    var preparingCount = 0
    /// `BackgroundUploadCoordinator.previewVersion`, so thumbnails re-read from disk as they appear.
    var previewVersion = 0
    let progress: UploadProgressStore
    /// Upload: opens the library picker (Photos, Saved uploads, Files).
    let addFootage: () -> Void
    /// Adds the recent-strip picks with the same Photos loader the gallery uses. Nil keeps See all as the only add path.
    var addRecentClips: (([String]) -> Void)? = nil
    /// Record: opens the camera. Nil on a surface that cannot film.
    var recordFootage: (() -> Void)?
    @State private var recentSelection: [String] = []
    /// Opens Add media on its clip list, where clips can be removed. Offered once the edit holds its most clips.
    var manageFootage: (() -> Void)?
    var isBusy = false
    /// Clips that failed to add. They are otherwise only shown inside the picker sheet, so a clip that
    /// fails after the sheet was closed would silently leave Continue enabled with fewer clips than
    /// the user chose.
    var failures: [UploadFailure] = []
    var dismissFailure: (UUID) -> Void = { _ in }
    /// Retries the upload behind a failure that can be retried (`cause.isRetryable`).
    var retryFailure: (UUID) -> Void = { _ in }
    /// Failure IDs whose tile is the Retry for a clip that never reached the server. The banner drops its button only when every failed clip is in this set.
    var tileRetryIDs: Set<UUID> = []
    /// Ready photos and videos in the PlanItemAsset Visuals pool.
    var visualCount = 0

    private var readiness: FootageReadiness {
        FootageReadiness(attachedCount: mediaCount, pendingCount: uploads.count + preparingCount)
    }

    private var visualsReadiness: FootageReadiness {
        FootageReadiness(attachedCount: format.usesVisualPool ? visualCount : 0, pendingCount: uploads.count + preparingCount)
    }

    private var talkingLeads: Bool { format == .talkingToCamera && readiness.attachedCount == 0 && readiness.pendingCount == 0 }
    private var hasMedia: Bool { readiness.attachedCount > 0 || readiness.pendingCount > 0 }
    private var limitText: String {
        format.usesVisualPool ? String(localized: "Up to \(FootageStageCopy.count(maximumClipCount, "item"))") : String(localized: "Up to \(FootageStageCopy.count(maximumClipCount, "clip"))")
    }
    private var reachedLimit: Bool { !format.usesVisualPool && mediaCount + readiness.pendingCount >= maximumClipCount }

    private var sourceOptions: [KriaSourceOption] {
        let canAdd = !reachedLimit && !isBusy
        return [
            format.usesVisualPool ? nil : recordFootage.map { KriaSourceOption.record(caption: String(localized: "Film now"), identifier: "record-footage", isEnabled: canAdd, action: $0) },
            KriaSourceOption.upload(caption: format.usesVisualPool ? String(localized: "Use existing media") : String(localized: "Use existing video"), identifier: format.usesVisualPool ? "choose-photos-videos" : "choose-videos", isEnabled: canAdd, action: addFootage)
        ].compactMap { $0 }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if hasMedia, readiness.pendingCount == 0 {
                // The chat strip carries the exact count; this stage no longer repeats a "N clips ready" heading.
                EmptyView()
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    Text(format.usesVisualPool ? String(localized: "Add photos & videos") : String(localized: "Add your footage")).kriaType(.heading).foregroundStyle(KriaColor.ink)
                        .accessibilityAddTraits(.isHeader)
                    if !hasMedia {
                        Text(format.usesVisualPool
                             ? String(localized: "Choose the photos and videos for your post. You can mix both.")
                             : format == .talkingToCamera
                             ? FootageStageCopy.talkingBody(maximumClipCount: maximumClipCount)
                             : String(localized: "Choose the clips you want Kria to work with."))
                            .kriaType(.body).foregroundStyle(KriaColor.mutedInk)
                    }
                }
                .accessibilityElement(children: .combine)
            }

            if hasMedia, readiness.pendingCount > 0 {
                Text(String(localized: "Uploading \(FootageStageCopy.count(readiness.pendingCount, "file"))…"))
                    .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    .accessibilityIdentifier("footage-upload-progress")
            }
            if hasMedia, !uploads.isEmpty {
                VStack(spacing: 8) {
                    ForEach(uploads) { record in
                        KriaMediaRow(name: BackgroundUploadCoordinator.displayFilename(record.filename),
                                     status: .uploading(progress.values[record.id] ?? 0), onFill: true) {
                            CreationRecordThumbnail(recordID: record.id, version: previewVersion)
                        }
                    }
                }
                .accessibilityIdentifier("footage-uploading-clips")
            }

            if hasMedia, reachedLimit {
                // At the most clips there is nothing to add: say so, and offer the place where a clip can be removed.
                VStack(alignment: .leading, spacing: 8) {
                    Text(String(localized: "You’ve added \(FootageStageCopy.count(maximumClipCount, "clip")), the most for this format. Remove one to add another."))
                        .kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    if let manageFootage {
                        Button("Manage clips", action: manageFootage)
                            .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium))
                            .disabled(isBusy).accessibilityIdentifier("manage-footage")
                    }
                }
            } else if !hasMedia {
                VStack(alignment: .leading, spacing: 8) {
                    if recordFootage == nil {
                        // Upload-only formats: recent clips replace the Upload card. See all opens the picker.
                        RecentLibraryStrip(takesPhotos: format.usesVisualPool, maximumClipCount: maximumClipCount,
                                           selected: $recentSelection, openLibrary: addFootage)
                        Text(limitText).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                        if !recentSelection.isEmpty, let addRecentClips {
                            Button(String(localized: "Add \(recentSelection.count) clips")) {
                                addRecentClips(recentSelection)
                                recentSelection = []
                            }
                            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true))
                            .disabled(isBusy)
                            .accessibilityIdentifier("recent-library-add")
                        }
                    } else {
                        // A failure notice never sits under the butter lead tile.
                        KriaSourceRow(options: sourceOptions, leadsWithFirst: talkingLeads && recordFootage != nil && failures.isEmpty)
                        Text(limitText).kriaType(.caption).foregroundStyle(KriaColor.mutedInk)
                    }
                }
            }
            if !failures.isEmpty {
                // One notice, not one per file (KRI-211): a file that couldn't be sent never holds up the rest.
                // Strip tiles retry a failed upload record. Intake failures with no record still need this Retry.
                if failures.allSatisfy({ $0.cause == .outOfSpace }) {
                    storageFullNotice
                } else {
                    // Hide the banner Retry only when every failed clip lost the connection before upload and its tile can retry it.
                    // A batch whose uploads already started keeps this Retry, and one tap resends every failed clip.
                    let retryable = failures.filter(\.cause.isRetryable)
                    let everyTileRetries = !retryable.isEmpty && retryable.allSatisfy { tileRetryIDs.contains($0.id) }
                    KriaNoticeCard(
                        tone: .failure, title: UploadFailureBanner.message(for: failures), message: UploadFailureBanner.detail(for: failures),
                        action: retryable.isEmpty || everyTileRetries
                            ? nil
                            : KriaNoticeAction(title: String(localized: "Retry")) { for failure in retryable { retryFailure(failure.id) } },
                        link: KriaNoticeAction(title: String(localized: "Dismiss")) { failures.forEach { dismissFailure($0.id) } })
                    .accessibilityElement(children: .contain)
                    .accessibilityIdentifier("footage-upload-failures")
                }
            }

            if visualsReadiness.attachedCount > 0 {
                Text(String(localized: "\(visualsReadiness.attachedCount) visuals ready"))
                    .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            }
        }
    }

    /// Chat-level Retry for a phone that had no room. Slate, not the red failure card, and Retry is outlined
    /// so "Let Kria cut…" stays the only Butter primary.
    private var storageFullNotice: some View {
        let retryable = failures.filter(\.cause.isRetryable)
        let everyTileRetries = !retryable.isEmpty && retryable.allSatisfy { tileRetryIDs.contains($0.id) }
        return VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(UploadFailureBanner.message(for: failures)).kriaType(.button).foregroundStyle(KriaColor.ink)
                if let detail = UploadFailureBanner.detail(for: failures) {
                    Text(detail).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }
            }
            .accessibilityElement(children: .combine)
            HStack(spacing: 8) {
                if !retryable.isEmpty && !everyTileRetries {
                    Button(String(localized: "Retry")) {
                        for failure in retryable { retryFailure(failure.id) }
                    }
                    .buttonStyle(.plain)
                    .kriaType(.button)
                    .foregroundStyle(KriaColor.ink)
                    .padding(.horizontal, 16)
                    .frame(minHeight: 44)
                    .background(Color.white, in: Capsule())
                    .overlay(Capsule().stroke(KriaColor.ink.opacity(0.12), lineWidth: 1))
                    .accessibilityIdentifier("footage-storage-retry")
                }
                Button(String(localized: "Dismiss")) { failures.forEach { dismissFailure($0.id) } }
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.warningSoft, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("footage-upload-failures")
    }
}

struct FootageReadiness: Equatable, Sendable {
    let attachedCount: Int
    let pendingCount: Int

    init(attachedCount: Int, pendingCount: Int) {
        self.attachedCount = max(0, attachedCount)
        self.pendingCount = max(0, pendingCount)
    }

    var canContinue: Bool { attachedCount > 0 && pendingCount == 0 }

}

private struct FootageThumbnail: View {
    let index: Int

    var body: some View {
        BundledPosterImage(name: index.isMultiple(of: 2) ? "montage" : "voiceover")
            .scaledToFill()
            .frame(width: 64, height: 76)
            .clipped()
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .overlay(alignment: .bottomTrailing) {
                Image(systemName: "checkmark")
                    .font(.system(size: 8, weight: .bold))
                    .foregroundStyle(Color.white)
                    .frame(width: 17, height: 17)
                    .background(KriaColor.ink)
                    .clipShape(Circle())
                    .padding(5)
            }
    }
}

struct DirectionStage: View {
    /// Where a silent video sends the creator: back to the camera, or to a different file.
    var recordAgain: (() -> Void)? = nil
    var chooseAnother: (() -> Void)? = nil
    let approval: ApprovalSnapshot
    /// The v2 thread's `speech_cleanup` projection (`CreationThread.speechCleanup`).
    /// Nil for a thread that predates the field or hasn't loaded it yet, which
    /// resolves to the same plain "Create this video" flow as `applicable: false`.
    var speechCleanup: [String: JSONValue]? = nil
    /// The speech check has been running past `SpeechCheckWatch.giveUpAfter`: stop the spinner and
    /// lead with "Create without cleanup". Retry stays off; the server only retries a failed check.
    var speechCheckTimedOut = false
    /// KRI-306: the video shapes on offer and the creator's current pick. Nil
    /// (older server, nothing choosable) hides the picker; the parent reads the pick
    /// when it sends the approval, so `decide` needs no extra argument.
    var renderShape: (offer: RenderShapeOffer, choice: Binding<RenderShapeChoice>)? = nil
    /// KRI-881: the draft's sourced wording and sources (`draft_applied.research_preview`). Nil (no research, an
    /// older server, or an unreadable payload) leaves the card exactly as it was.
    var researchPreview: ResearchPreview? = nil
    /// CA-6: the pick of sourced facts above this card is not answered yet, so no approve action is offered.
    var awaitsResearchChoice = false
    var replyLanguage: ClipAnswerLanguage = .english
    let isBusy: Bool
    /// KRI-1862: "Use this order" is on its way. The confirm may bring this card back, so a deny sent now would race it:
    /// The deny button ("I don’t want this plan") waits until the order is saved ("Create this video" stays: the
    /// server takes the order into it).
    var holdsChangeDirection = false
    /// Approve waits for every clip: attaching during a render is refused by the server. Said here, not after a tap.
    var waitsForFootage = false
    var responseStartedAt: Date? = nil
    /// `decision` is "approve" or "deny". `cleanupChoice` is only meaningful on
    /// "approve" -- "clean" / "keep_original" / "create_without_cleanup" -- and
    /// nil otherwise. `analysisID`, when known, always rides along so the
    /// server can match the decision to the analysis it answered about.
    let decide: (_ decision: String, _ cleanupChoice: String?, _ analysisID: String?) -> Void
    /// Posts the v1-style `retry_speech_cleanup` thread action (shared endpoint,
    /// not the approval decision) when the analysis itself failed.
    let retrySpeechCheck: (_ analysisID: String?) -> Void

    private var directionTitle: String {
        approval.consequenceSummary
            .replacingOccurrences(of: "Render this draft:", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var cleanupResolution: (offer: SpeechCleanupOffer, analysisID: String?) {
        SpeechCleanupOffer.resolve(speechCleanup)
    }

    var body: some View {
        // KRI-1403: the card must fit one screen. The chat draws it as one lazy row, and a row taller than the
        // visible chat blanked the whole chat (ylab, build 1977: 14 lines at 22 pt under stock filler). So the draft's
        // summary is chat-sized text, and nothing here repeats it or says what this draft doesn't decide.
        VStack(alignment: .leading, spacing: 12) {
            AssistantHeading(
                title: approval.retryOfExecutionID == nil ? String(localized: "Here’s the direction I’ll use") : String(localized: "Retry your approved edit"),
                bodyText: approval.retryOfExecutionID == nil ? nil : String(localized: "This reruns the saved edit with the same clips, text, timing and audio.")
            )

            ChatResponseText(content: directionTitle.isEmpty ? String(localized: "A considered first cut") : directionTitle, startedAt: responseStartedAt)
                .font(KriaFont.body(15))
                .lineSpacing(2)
                .foregroundStyle(KriaColor.ink)
                .copyableMessage(directionTitle, previewShape: RoundedRectangle(cornerRadius: 8))
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(14)
                .background(KriaColor.sage)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

            if let researchPreview {
                ResearchPreviewCard(preview: researchPreview, strings: ResearchPreviewStrings(language: replyLanguage))
            }

            if let renderShape {
                VideoShapeCard(offer: renderShape.offer, choice: renderShape.choice, isEnabled: !isBusy)
            }

            if !awaitsResearchChoice { cleanupActions }

            if waitsForFootage {
                Text("Wait for your footage to finish uploading.")
                    .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
                    .accessibilityIdentifier("direction-waits-for-footage")
            }

            Button(approval.retryOfExecutionID == nil ? String(localized: "I don’t want this plan") : String(localized: "Cancel retry")) { decide("deny", nil, nil) }
                .buttonStyle(CanonicalSecondaryButtonStyle())
                .disabled(isBusy || holdsChangeDirection)
        }
        .accessibilityIdentifier("direction-stage")
    }

    @ViewBuilder private var cleanupActions: some View {
        let resolution = cleanupResolution
        switch resolution.offer {
        case .plain:
            Button(approval.retryOfExecutionID == nil ? String(localized: "Create this video") : String(localized: "Retry approved edit")) { decide("approve", nil, resolution.analysisID) }
                .buttonStyle(CanonicalPrimaryButtonStyle())
                .disabled(isBusy)
        case .checking where speechCheckTimedOut:
            Text("This is taking longer than usual.")
                .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
                .accessibilityIdentifier("speech-cleanup-timed-out")
            Button("Create without cleanup") { decide("approve", "create_without_cleanup", resolution.analysisID) }
                .buttonStyle(CanonicalPrimaryButtonStyle())
                .disabled(isBusy)
        case .checking:
            KriaWorkStatus(title: String(localized: "Checking speech…"), thinking: true)
                .accessibilityIdentifier("speech-cleanup-checking")
            Button("Create without cleanup") { decide("approve", "create_without_cleanup", resolution.analysisID) }
                .buttonStyle(CanonicalSecondaryButtonStyle())
                .disabled(isBusy)
        case .noSpeech:
            NoSpeechRecoveryCard(recordAgain: recordAgain, chooseAnother: chooseAnother)
        case .failed:
            Text("The speech check couldn’t finish.")
                .font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc)
            Button("Retry speech check") { retrySpeechCheck(resolution.analysisID) }
                .disabled(isBusy)
            Button("Create without cleanup") { decide("approve", "create_without_cleanup", resolution.analysisID) }
                .buttonStyle(CanonicalPrimaryButtonStyle())
                .disabled(isBusy)
        case let .choice(stats):
            if stats.requestedInChat {
                SpeechCleanupPreselectedChoice(
                    stats: stats,
                    isDisabled: isBusy,
                    draftKey: "\(approval.id)/\(resolution.analysisID ?? "")",
                    create: { clean in decide("approve", clean ? "clean" : "keep_original", resolution.analysisID) }
                )
            } else {
                SpeechCleanupChoiceButtons(
                    stats: stats,
                    isDisabled: isBusy,
                    clean: { decide("approve", "clean", resolution.analysisID) },
                    keepOriginal: { decide("approve", "keep_original", resolution.analysisID) }
                )
            }
        }
    }
}

struct RenderingStage: View {
    var isPreparing = false
    var preparationMessage: String? = nil
    var preparationCompleted: Int = 0
    var preparationTotal: Int = 0
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            AssistantHeading(
                title: String(localized: "I’m shaping your video"),
                bodyText: String(localized: "Your direction is locked. I’m assembling the story, sound, and final details now.")
            )

            VStack(alignment: .leading, spacing: 0) {
                RenderStep(
                    icon: nil,
                    isActive: true,
                    title: isPreparing ? String(localized: "Preparing your footage and edit") : String(localized: "Finishing your video"),
                    detail: preparationDetail
                )
            }
            .padding(16)
            .background(KriaColor.fill)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "sparkles")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(KriaColor.ink)
                Text("You can leave this screen. I’ll keep working and your cut will appear here when it’s ready.")
                    .font(KriaFont.body(12))
                    .foregroundStyle(KriaColor.ink)
                    .lineSpacing(3)
            }
            .padding(13)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(KriaColor.sage)
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
        }
    }

    private var preparationDetail: String {
        if isPreparing, preparationTotal > 0 {
            return String(localized: "\(preparationMessage ?? String(localized: "Preparing your clips…")) · \(preparationCompleted) of \(preparationTotal) ready")
        }
        return preparationMessage ?? String(localized: "Timing varies with footage length")
    }
}

private struct RenderStep: View {
    let icon: String?
    let isActive: Bool
    let title: String
    let detail: String

    var body: some View {
        HStack(spacing: 11) {
            Group {
                if let icon {
                    Image(systemName: icon)
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(KriaColor.ink)
                } else {
                    Circle().fill(KriaColor.ink).frame(width: 8, height: 8)
                }
            }
            .frame(width: 20, height: 20)
            .background(icon == nil ? KriaColor.softZinc : KriaColor.sage)
            .clipShape(Circle())

            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(KriaFont.body(13).weight(isActive ? .semibold : .medium))
                Text(detail)
                    .font(KriaFont.body(11))
                    .foregroundStyle(KriaColor.zinc)
            }
            Spacer()
            if isActive {
                KriaActivity(size: 16)
            }
        }
        .padding(.vertical, 7)
    }
}

struct ReadyStage: View {
    let project: ProjectSummary
    let openEditor: () -> Void
    let suggest: (String) -> Void
    /// KRI-756. Nil or empty = no server chips to show (capability off, still loading, failed, unavailable, or
    /// everything is already in the edit), so the fixed chips below stay exactly as they were. Non-empty = the
    /// server owns this row: its chips are sent on tap, and the fixed ones are gone.
    var serverSuggestions: [SuggestionChip]? = nil
    var sendSuggestion: (SuggestionChip) -> Void = { _ in }
    /// AI suggestion blocks. Non-nil = the server's set carries v2 suggestions: the cards own this row, whatever
    /// the chips say, and stay quiet (no label, no chips) once the creator has handled them all.
    var suggestionCards: SuggestionCardsPresentation? = nil
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    /// Re-record: drawn only when the server offers it (`.unavailable` draws nothing, so an old server changes nothing here).
    var rerecord: RerecordPhase = .unavailable
    var rerecordActions = RerecordActions()

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            let cardLayout = dynamicTypeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 13))
                : AnyLayout(HStackLayout(spacing: 13))
            cardLayout {
                Group {
                    if let posterURL = project.posterURL, let key = project.posterCacheKey {
                        CachedPosterImage(url: posterURL, key: key) { phase in
                            if let image = phase.image {
                                image.resizable().scaledToFill()
                            } else if phase.error == nil {
                                KriaActivity(size: 20)
                            } else {
                                ProjectPosterPlaceholder()
                            }
                        }
                    } else {
                        ProjectPosterPlaceholder()
                    }
                }
                .frame(width: 76, height: 98)
                .clipped()
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))

                VStack(alignment: .leading, spacing: 7) {
                    Text("Ready")
                        .kriaType(.label)
                        .foregroundStyle(KriaColor.ink)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(KriaColor.sage)
                        .clipShape(Capsule())
                    Text(project.workspaceTitle)
                        .font(KriaFont.body(14).weight(.semibold))
                        .fixedSize(horizontal: false, vertical: true)
                    Text("First cut")
                        .font(KriaFont.body(11))
                        .foregroundStyle(KriaColor.zinc)

                    Button("Open editor", action: openEditor)
                        .buttonStyle(CanonicalPrimaryButtonStyle())
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(12)
            .background(KriaColor.fill)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

            RerecordCard(phase: rerecord, actions: rerecordActions)

            if let suggestionCards {
                if !suggestionCards.isEmpty {
                    Text("Ways to improve it")
                        .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    SuggestionCardChips(presentation: suggestionCards, idPrefix: "suggestion-card")
                }
            } else {
                // KRI-769: no chips to offer (capability on, set empty or still loading) = no dangling question either.
                if serverSuggestions.map({ !$0.isEmpty }) ?? true {
                    Text("What would you like to change?")
                        .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                }

                if let serverSuggestions {
                    // Capability on: the server's chips or nothing. The fixed chips are generic and the server's own
                    // stoplist rejects them, so they must not flash while the set loads or fill in when it is empty.
                    if !serverSuggestions.isEmpty {
                        SuggestionChipRow(chips: serverSuggestions, send: sendSuggestion)
                            .accessibilityIdentifier("ready-suggestions")
                    }
                } else {
                    PlanChipFlow(spacing: 8) {
                        PromptChip(text: "Try a stronger opening", label: String(localized: "Try a stronger opening"), action: suggest)
                        PromptChip(text: "Make it warmer", label: String(localized: "Make it warmer"), action: suggest)
                    }
                }
            }
        }
    }
}

/// A turn's finished video, kept where its card showed once a later turn's card is live. A turn's events carry no
/// poster of their own, so only the video the project currently shows draws its poster.
struct PastVideoCard: View {
    let project: ProjectSummary
    let isCurrent: Bool

    var body: some View {
        HStack(spacing: 12) {
            Group {
                if isCurrent, let posterURL = project.posterURL, let key = project.posterCacheKey {
                    CachedPosterImage(url: posterURL, key: key) { phase in
                        if let image = phase.image { image.resizable().scaledToFill() } else { ProjectPosterPlaceholder() }
                    }
                } else {
                    ProjectPosterPlaceholder()
                }
            }
            .frame(width: 44, height: 56)
            .clipped()
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
            Text(isCurrent ? String(localized: "Ready") : String(localized: "Earlier version"))
                .kriaType(.label)
                .foregroundStyle(KriaColor.mutedInk)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("past-video-card")
    }
}

private struct ProjectPosterPlaceholder: View {
    var body: some View {
        ZStack {
            KriaColor.ink
            Image(systemName: "film.stack")
                .font(.system(size: 20, weight: .medium))
                .foregroundStyle(KriaColor.sky)
        }
        .accessibilityLabel("Video thumbnail loading")
    }
}

private struct PromptChip: View {
    let text: String
    /// What the creator reads; `text` is what gets sent.
    var label: String? = nil
    let action: (String) -> Void
    var body: some View {
        KriaAnswerChip(title: label ?? text, isSuggestion: true) { action(text) }
            .accessibilityLabel(String(localized: "Use suggestion: \(label ?? text)"))
    }
}

/// Tappable, exact-string reply choices for a clarifying question (e.g. the all-media capacity preflight).
/// Each choice is a full-width answer block, one under the other, so a full sentence wraps and the block grows.
struct QuestionOptionsRow: View {
    let options: [String]
    let recommendedOption: String?
    let select: (String) -> Void

    var body: some View {
        KriaAnswerStack(
            options: options.map { KriaAnswerOption(id: $0, title: $0, isRecommended: $0 == recommendedOption) },
            select: { select($0.id) }
        )
        .padding(.top, 2)
    }
}

/// Newest-unanswered-question state for `ReplyOptionRows`. History rows get no mode, so they draw no answers.
struct ReplyOptionsMode {
    /// Sends the tapped label as a normal user message (plain text, no structured answer).
    let select: (String) -> Void
    /// "Type my own": puts the creator in the composer; nothing is sent.
    let other: () -> Void
    /// The tapped answer is on its way (its message is pending); the card stays open until the send lands.
    var isSending = false
    /// The answer whose message is pending, when it is one of the offered labels.
    var pendingOption: String?
    /// The creator is typing their own answer, so the blocks are disabled.
    var isTyping = false
}

/// A filled capsule for a SUGGESTION, never for a question's answer (those are `KriaAnswerStack` blocks).
/// A thin wrapper over `KriaAnswerChip` that keeps the call shape the suggestion rows use.
struct KriaFilledChip: View {
    let text: String
    /// KRI-756: one muted line under the label (footage evidence). Hidden when nil.
    var caption: String? = nil
    /// KRI-756: the lead chip of a set (the stock "let Kria cut it" move) is announced as recommended to VoiceOver only.
    var isPrimary = false
    var state: KriaAnswerState = .idle
    let action: () -> Void

    var body: some View {
        KriaAnswerChip(title: text, caption: caption, state: state, isSuggestion: true, isLead: isPrimary, action: action)
            .accessibilityLabel(caption.map { String(localized: "\(text), \($0)") } ?? text)
            .accessibilityValue(isPrimary ? String(localized: "Recommended") : "")
    }
}

/// KRI-756: the server's suggestion chips, in rank order (the set arrives sorted; this view never reorders). Tapping one
/// SENDS its `message`; the label is only what the creator reads. Draws nothing for an empty list. The lead
/// `default_edit` chip is the primary one.
struct SuggestionChipRow: View {
    let chips: [SuggestionChip]
    /// The chip whose message is on its way: it shows a spinner while the others dim.
    var sendingID: String? = nil
    let send: (SuggestionChip) -> Void
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var primary: (offset: Int, element: SuggestionChip)? {
        chips.enumerated().first { $0.element.isDefaultEdit }.map { (offset: $0.offset, element: $0.element) }
    }

    private var extras: [(offset: Int, element: SuggestionChip)] {
        chips.enumerated().filter { !$0.element.isDefaultEdit }.map { (offset: $0.offset, element: $0.element) }
    }

    var body: some View {
        if !chips.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                if let primary {
                    Button(primary.element.label) { send(primary.element) }
                        .buttonStyle(KriaButtonStyle(role: .primary, size: .large, fullWidth: true, isLoading: sendingID == primary.element.id))
                        .disabled(sendingID != nil)
                        .opacity(sendingID != nil && sendingID != primary.element.id ? 0.4 : 1)
                        .accessibilityLabel(spoken(primary.element))
                        .accessibilityValue(String(localized: "Recommended"))
                        .accessibilityIdentifier("suggestion-chip-\(primary.offset)")
                        .accessibilityHint(String(localized: "Sends this to Kria"))
                }
                if !extras.isEmpty {
                    if primary != nil {
                        KriaSectionLabel(title: String(localized: "More ideas"))
                            .padding(.top, 20)
                    }
                    PlanChipFlow(spacing: 8) {
                        ForEach(extras, id: \.element.id) { chip in
                            KriaFilledChip(text: chip.element.label, caption: chip.element.why,
                                           state: sendingID == chip.element.id ? .sending : .idle) { send(chip.element) }
                                .opacity(sendingID != nil && sendingID != chip.element.id ? 0.4 : 1)
                                .disabled(sendingID != nil)
                                .accessibilityIdentifier("suggestion-chip-\(chip.offset)")
                                .accessibilityHint(String(localized: "Sends this to Kria"))
                        }
                    }
                    .padding(.top, primary == nil ? 0 : 8)
                }
            }
            .transition(.opacity)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: chips.map(\.id))
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("suggestion-chips")
        }
    }

    private func spoken(_ chip: SuggestionChip) -> String {
        chip.why.map { String(localized: "\(chip.label), \($0)") } ?? chip.label
    }
}

/// The offered answers of a clarifying question as stacked answer blocks, plus "Type my own".
struct ReplyOptionRows: View {
    let options: [String]
    let mode: ReplyOptionsMode

    var body: some View {
        KriaAnswerStack(
            options: options.enumerated().map { KriaAnswerOption(id: $0.element, title: $0.element, identifier: "reply-option-\($0.offset)") },
            isSending: mode.isSending, pendingID: mode.pendingOption, isLocked: mode.isTyping,
            typeMyOwn: mode.other,
            select: { mode.select($0.id) }
        )
        .padding(.top, 2)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("reply-options")
    }
}

struct FailedStage: View {
    var title = String(localized: "Your video wasn't made")
    var bodyText = String(localized: "Your direction and footage are safe. Refresh the project or tell me what you want to change.")
    var retryLabel = String(localized: "Refresh project")
    var retry: (() -> Void)?
    /// Structural failures need a correction in the saved conversation.
    /// Retrying the same request cannot resolve them.
    var nonRetryableReasonCode: String? = nil
    /// The typed creator decline behind a non-retryable failure (`decline_reason`).
    var declineReason: String? = nil
    /// Hands the creator the composer so a correction keeps the saved conversation.
    var replyInChat: (() -> Void)? = nil

    /// The one way forward the failed card offers.
    enum Affordance: Equatable {
        /// Nothing to tap: the copy says to wait, and the composer stays.
        case none
        /// Focus the composer: the next step is a reply in this chat.
        case reply
        case newChat
        case retry
    }

    static func affordance(code: String?, declineReason: String?, canReply: Bool, canRetry: Bool) -> Affordance {
        // A Retry or Refresh would answer the same, and New chat would drop the conversation.
        if isNotRetryableNowFailureCode(code) { return .none }
        if isNonRetryableFailureCode(code) {
            return canReply ? .reply : .newChat
        }
        return canRetry ? .retry : .none
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            AssistantHeading(
                title: title,
                bodyText: bodyText
            )
            switch Self.affordance(code: nonRetryableReasonCode, declineReason: declineReason,
                                   canReply: replyInChat != nil, canRetry: retry != nil) {
            case .none:
                EmptyView()
            case .reply:
                if let replyInChat {
                    Button("Reply to Kria", action: replyInChat)
                        .buttonStyle(CanonicalPrimaryButtonStyle())
                        .accessibilityIdentifier("failed-stage-reply")
                }
            case .newChat:
                NewChatButton()
                    .accessibilityIdentifier("failed-stage-start-new-edit")
            case .retry:
                if let retry {
                    Button(retryLabel, action: retry)
                        .buttonStyle(CanonicalPrimaryButtonStyle())
                }
            }
        }
    }
}

/// The creator stopped the render herself (KRI-1843): her choice, so no failure title and none of the server's
/// failure lines. Her approved edit is saved; she can ask for a change. No remake button: a remake does not yet keep
/// her chat edits, and the card cannot warn what would be lost.
struct StoppedStage: View {
    let replyInChat: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            AssistantHeading(
                title: String(localized: "You stopped this video"),
                bodyText: String(localized: "Your edit and footage are saved. Tell me what to change.")
            )
            Button("Reply to Kria", action: replyInChat)
                .buttonStyle(CanonicalPrimaryButtonStyle())
                .accessibilityIdentifier("stopped-stage-reply")
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("stopped-stage")
    }
}

struct ThinkingRow: View {
    var body: some View {
        KriaShimmerText(String(localized: "Thinking"), font: KriaFont.body(12), color: KriaColor.zinc)
            .frame(minHeight: 30)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Kria is thinking")
            .accessibilityIdentifier("chat-thinking")
    }
}

/// A problem shown in the chat's recovery card. Its cause picks the card's title
/// and button, so only a failure to reach Kria asks the user to reconnect.
struct ChatFailure: Equatable {
    let message: String
    let cause: RequestFailureCause

    init(_ message: String, cause: RequestFailureCause = .other) {
        self.message = message
        self.cause = cause
    }

    /// `summary` says what didn't happen; the rest explains `error`, pointing at
    /// the connection only when the request never got a response.
    init(_ summary: String, error: Error) {
        let cause = RequestFailureCause(error)
        let reason = cause == .connection ? String(localized: "Check your connection and try again.") : error.localizedDescription
        self.init("\(summary) \(reason)", cause: cause)
    }

    var title: String { cause == .connection ? String(localized: "Connection interrupted") : String(localized: "Something went wrong") }
    /// The card's button reloads the chat; it doesn't resend the failed request.
    var retryLabel: String { cause == .connection ? String(localized: "Reconnect") : String(localized: "Refresh") }
}

struct RecoveryCard: View {
    let failure: ChatFailure
    let retry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(failure.title)
                .font(KriaFont.body(13).weight(.semibold))
            Text(failure.message)
                .font(KriaFont.body(12))
                .foregroundStyle(KriaColor.zinc)
                .lineSpacing(3)
            Button(failure.retryLabel, action: retry)
                .font(KriaFont.body(12).weight(.semibold))
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.softZinc)
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

/// Copy for the "some files weren't sent" banner (KRI-211). Says what actually happened: never
/// "couldn't be read" for a network failure, and only "won't be sent" where that is true.
/// KRI-1840: nor for a full iPhone, or for a file that was read and then refused for a reason of its own.
enum UploadFailureBanner {
    static func message(for failures: [UploadFailure]) -> String {
        func all(_ cause: UploadFailure.Cause) -> Bool { failures.allSatisfy { $0.cause == cause } }
        if all(.outOfSpace) { return String(localized: "This iPhone is low on storage") }
        if all(.unreadable), failures.allSatisfy({ $0.message == UploadIntakeFailure.unreadableMessage }) {
            return String(localized: "\(failures.count) files couldn’t be read and won’t be sent")
        }
        if all(.uploadFailed) { return String(localized: "\(failures.count) files couldn’t upload") }
        if all(.cannotResume) { return String(localized: "\(failures.count) files couldn’t be resumed and won’t be sent") }
        return String(localized: "\(failures.count) files won’t be sent")
    }

    /// The line under the title: what to do about a full phone, or the one reason every file that was left out shares.
    /// Nil when the files failed for different reasons, or the title has already said it (couldn't be read, couldn't
    /// upload, couldn't be resumed).
    static func detail(for failures: [UploadFailure]) -> String? {
        if failures.allSatisfy({ $0.cause == .outOfSpace }) { return String(localized: "Free up space, then try again.") }
        guard failures.allSatisfy({ $0.cause == .unreadable }), let reason = failures.first?.message,
              failures.allSatisfy({ $0.message == reason }), reason != UploadIntakeFailure.unreadableMessage else { return nil }
        return reason
    }

    /// An upload that failed on the way still has its record, and a file the phone had no room for can be added
    /// again; nothing else can be retried.
    static func canRetry(_ failures: [UploadFailure]) -> Bool {
        failures.contains { $0.cause.isRetryable }
    }
}

struct ChatComposer: View {
    @Environment(\.projectsDrawerOpen) private var projectsDrawerOpen
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.verticalSizeClass) private var verticalSizeClass
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Binding var text: String
    let isSending: Bool
    let canAttach: Bool
    var canSendWithoutText = false
    var blocksSubmission = false
    /// The workspace's terms behind `blocksSubmission`, named in the release log when Send is off (KRI-1841).
    var sendBlock: ChatSendBlockTerms? = nil
    var placeholder = String(localized: "Describe your video")
    /// The message ID for the open question, not a second copy of its text.
    var answering: String? = nil
    var showAnsweringQuestion: () -> Void = {}
    var cancelAnswering: () -> Void = {}
    var isFocused: FocusState<Bool>.Binding
    /// KRI-742: pass a controller (only when the server advertises `voice_dictation`) to show the mic.
    var dictation: DictationController? = nil
    var dictationTerms: () -> [String] = { [] }
    let attach: () -> Void
    let send: () -> Void
    /// When set, + opens the floating tray (Record, Upload, script, voiceover) instead of calling `attach`.
    var attachMenu: ChatAttachMenu? = nil
    /// When set, a tap on the unfocused field calls this instead of taking the keyboard itself: the host makes
    /// room first and then focuses the field (KRI-1842, the editor's half-height chat sheet).
    var beforeTyping: (() -> Void)? = nil
    @State private var showsTray = false

    private var dictationIsBusy: Bool {
        dictation.map { $0.phase == .finalizing || $0.phase == .requestingPermission } ?? false
    }
    private static let namesSendBlockForUITests = ProcessInfo.processInfo.arguments.contains("-ui-testing-chat")

    private var canSend: Bool {
        (!text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || canSendWithoutText) && !isSending && !blocksSubmission
            && !ChatSubmission.isBareCorrectionStub(text) && !dictationIsBusy
    }

    /// KRI-1841: every term of `canSend` while Send is off with text in the box, nil otherwise. Flags only.
    private var disabledSendLine: String? {
        ChatSendDiagnostics.composerLine(
            hasText: !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, canSendWithoutText: canSendWithoutText,
            isSending: isSending, blocksSubmission: blocksSubmission, block: sendBlock,
            bareCorrectionStub: ChatSubmission.isBareCorrectionStub(text), dictationBusy: dictationIsBusy)
    }

    /// 26pt matches a 52pt capsule, and stays 26pt once the field grows past one line.
    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: 26, style: .continuous) }

    private var sendMotion: Animation? { KriaMotion.isReduced(reduceMotion) ? nil : .easeOut(duration: 0.16) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if answering != nil { answeringCapsule }
            field
        }
        .padding(.horizontal, 16)
        .padding(.top, 4)
        .padding(.bottom, 8)
        .sensoryFeedback(.impact(weight: .light, intensity: 0.6), trigger: dictation?.phase)
        .onDisappear { dictation?.cancel() }
        .onChange(of: canSend, initial: true) { _, enabled in
            #if DEBUG
            PerfCounters.shared.set("composer.canSend", enabled ? 1 : 0)
            #endif
            if enabled { Perf.endOpenOnNextFrame("upload.pick.toSendEnabled") }
        }
        .onChange(of: disabledSendLine, initial: true) { _, line in
            if let line { ChatSendDiagnostics.logComposer(line) }
        }
    }

    private var answeringCapsule: some View {
        HStack(alignment: .center, spacing: 0) {
            Button(action: showAnsweringQuestion) {
                Label("View question", systemImage: "arrow.up")
                    .kriaType(.label).foregroundStyle(KriaColor.ink)
                    .padding(.leading, 16)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("chat-answering-question")
            Button(action: cancelAnswering) {
                Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)).foregroundStyle(KriaColor.ink)
                    .frame(width: 44, height: 44).contentShape(Rectangle())
            }
            .accessibilityLabel("Stop answering this question")
            .accessibilityIdentifier("chat-answering-cancel")
        }
        .frame(minHeight: 44)
        .background(KriaColor.selectionSoft, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("chat-answering")
    }

    private var field: some View {
        VStack(alignment: .leading, spacing: 0) {
            if showsTray, let attachMenu {
                ChatAttachTray(menu: attachMenu) { showsTray = false }
                    .padding(.top, 8)
                    .transition(.opacity)
            }
            composer
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let notice = dictation?.notice {
                Text(notice)
                    .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                    .padding(.horizontal, 14).padding(.top, 8).padding(.bottom, 2)
                    .accessibilityIdentifier("chat-dictation-notice")
            }
            HStack(alignment: .bottom, spacing: 4) {
                Button {
                    guard attachMenu != nil else { attach(); return }
                    // The tray needs the room the keyboard takes, and every row leaves the chat anyway.
                    if !showsTray { isFocused.wrappedValue = false }
                    showsTray.toggle()
                } label: {
                    attachGlyph
                }
                .buttonStyle(KriaControlPressStyle())
                .disabled(attachMenu == nil && !canAttach)
                .accessibilityLabel(showsTray ? String(localized: "Close attach menu") : String(localized: "Attach footage"))
                .accessibilityHint(attachMenu?.disabledReason ?? (canAttach ? "" : String(localized: "Choose a video format first")))
                .accessibilityIdentifier("chat-attach")
                messageField
                if let dictation {
                    Button { toggleDictation(dictation) } label: { DictationMicLabel(dictation: dictation) }
                        .disabled(dictationIsBusy || (isSending && !dictation.isListening))
                        .accessibilityLabel(dictation.isListening ? String(localized: "Stop dictation") : String(localized: "Dictate message"))
                        .accessibilityIdentifier("chat-dictate")
                }
                Button(action: sendTapped) { sendDisc }
                    .buttonStyle(KriaControlPressStyle())
                    .disabled(!canSend)
                    .accessibilityLabel(isSending ? String(localized: "Sending message") : (canSendWithoutText && text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? String(localized: "Send clips") : String(localized: "Send message")))
                    .accessibilityIdentifier("chat-send-message")
                    // UI tests only: which term holds Send off, so a failing run names it (KRI-1841 follow-up).
                    .accessibilityValue(Self.namesSendBlockForUITests ? (disabledSendLine ?? "") : "")
            }
        }
        .padding(4)
        .frame(minHeight: 52)
        .kriaFieldSurface(shape, emphasized: answering != nil)
        .onChange(of: isSending) { _, sending in if sending { showsTray = false } }
    }

    private var attachEnabled: Bool { attachMenu != nil || canAttach }

    private var attachGlyph: some View {
        Group {
            if showsTray {
                KriaIcon(.close)
                    .frame(width: 36, height: 36)
                    .background(KriaColor.fill, in: Circle())
            } else {
                KriaIcon(.plus, color: attachEnabled ? KriaColor.ink : KriaColor.zinc)
            }
        }
        .frame(width: 44, height: 44)
        .contentShape(Rectangle())
    }

    private var sendDisc: some View {
        // Butter only when the composer has text (or a send is in flight). Clips alone keep
        // Send enabled, but the disc stays fill with a zinc arrow so "Let Kria…" is the one primary.
        let hasText = !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let ready = (hasText && canSend) || isSending
        return ZStack {
            Circle()
                .fill(ready ? KriaColor.butter : KriaColor.fill)
                .frame(width: 36, height: 36)
            if isSending {
                KriaActivity(size: 16)
            } else {
                Image(systemName: "arrow.up")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(ready ? KriaColor.ink : KriaColor.zinc)
            }
        }
        .frame(width: 44, height: 44)
        .contentShape(Rectangle())
        .animation(sendMotion, value: canSend)
        .animation(sendMotion, value: isSending)
    }

    private var messageLineLimit: Int {
        dynamicTypeSize.isAccessibilitySize || verticalSizeClass == .compact ? 4 : 6
    }

    @ViewBuilder
    private var messageField: some View {
        if dictation?.isActive == true {
            liveTranscript
        } else {
            TextField("", text: $text, prompt: Text(placeholder).foregroundStyle(KriaColor.mutedInk), axis: .vertical)
                .kriaType(.body)
                .foregroundStyle(KriaColor.ink)
                .lineLimit(1...messageLineLimit)
                .frame(minHeight: 44)
                .accessibilityLabel("Message Kria")
                .focused(isFocused)
                .submitLabel(.send)
                .onSubmit {
                    if canSend {
                        send()
                    } else {
                        isFocused.wrappedValue = false
                    }
                }
                .overlay {
                    if let beforeTyping, !isFocused.wrappedValue {
                        Color.clear
                            .contentShape(Rectangle())
                            .onTapGesture(perform: beforeTyping)
                            .accessibilityHidden(true)
                    }
                }
        }
    }

    private var liveTranscript: some View {
        let emptyText = dictation?.isListening == true ? String(localized: "Listening…") : placeholder
        let value = text.isEmpty ? emptyText : text
        let transcript = Text(verbatim: value).kriaType(.body)

        return transcript
            .lineLimit(messageLineLimit)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .hidden()
            .accessibilityHidden(true)
            .overlay {
                ScrollView {
                    transcript
                        .foregroundStyle(text.isEmpty ? KriaColor.mutedInk : KriaColor.ink)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
                .defaultScrollAnchor(.bottom)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Message Kria")
                .accessibilityValue(Text(verbatim: value))
                .accessibilityIdentifier("chat-live-transcript")
            }
    }

    private func toggleDictation(_ dictation: DictationController) {
        if dictation.isActive {
            Task { await dictation.stop() }
        } else {
            isFocused.wrappedValue = false
            dictation.start(base: text, contextTerms: dictationTerms()) { text = $0 }
        }
    }

    /// Sending while the mic is live finishes the dictation first, so the message carries the final text.
    private func sendTapped() {
        guard let dictation, dictation.isListening else { send(); return }
        Task {
            await dictation.stop()
            if canSend { send() }
        }
    }
}

/// The mic button's face: a mic at rest, a stop square inside a ring that breathes with the voice while
/// listening, a spinner while the server pass runs.
struct DictationMicLabel: View {
    let dictation: DictationController
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            switch dictation.phase {
            case .idle:
                Image(systemName: "mic").font(.system(size: 20, weight: .medium)).foregroundStyle(KriaColor.mutedInk)
            case .requestingPermission, .finalizing:
                KriaActivity(size: 16)
            case .listening:
                Circle().fill(KriaColor.butter.opacity(0.55))
                    .scaleEffect(KriaMotion.isReduced(reduceMotion) ? 1 : 1 + dictation.level * 0.22)
                    .animation(.easeOut(duration: 0.08), value: dictation.level)
                Circle().fill(KriaColor.butter).frame(width: 34, height: 34)
                Image(systemName: "stop.fill").font(.system(size: 13, weight: .bold)).foregroundStyle(KriaColor.ink)
            }
        }
        .frame(width: 44, height: 44)
        .contentShape(Rectangle())
    }
}

struct BundledPosterImage: View {
    let name: String

    var body: some View {
        if let url = Bundle.main.url(forResource: name, withExtension: "jpg"),
           let image = UIImage(contentsOfFile: url.path) {
            Image(uiImage: image).resizable()
        } else {
            KriaColor.softZinc
                .overlay {
                    Image(systemName: "photo")
                        .foregroundStyle(KriaColor.zinc)
                }
        }
    }
}


/// KRI-1862: what stands in the create card's place after "I don’t want this plan".
struct HiddenPlanLine: Equatable {
    let approvalID: UUID
    /// Set when the plan can no longer come back: the line says so and offers no Undo.
    var note: String? = nil
    var isUndoing = false

    static var unavailableNote: String { String(localized: "This plan can’t come back now. Ask Kria for a new one.") }
    static var undoFailed: String { String(localized: "Kria couldn’t bring the plan back. Try again.") }

    private static let cardEvents: Set<String> = ["approval_requested", "approval_approved", "approval_denied", "approval_cancelled", "approval_expired"]

    /// The create card a reopened (or relaunched) chat can still bring back, read from the thread's own events: its
    /// deny is the newest card event, the creator has not asked past it, and it was not a retry card. The server
    /// checks again under its locks (`runtime.undo_plan_hide`) and says so when the plan cannot come back.
    static func reopenable(in events: [ThreadEvent]) -> UUID? {
        guard let denied = events.last(where: { cardEvents.contains($0.eventType) }), denied.eventType == "approval_denied",
              let id = denied.payload?["approval_id"]?.stringValue.flatMap(UUID.init(uuidString:)),
              !events.contains(where: { $0.sequence > denied.sequence && $0.role == "user" }),
              let request = events.last(where: {
                  $0.eventType == "approval_requested" && $0.sequence < denied.sequence
                      && $0.payload?["approval_id"]?.stringValue.flatMap(UUID.init(uuidString:)) == id
              }),
              request.payload?["retry_of_execution_id"] == nil,
              !SteerNowPolicy.messageWaited(behind: request.payload?["turn_id"]?.stringValue, in: events)
        else { return nil }
        return id
    }

    /// The line after a refresh. It goes once the creator has asked past the plan: `isSending` is a message with no
    /// answer yet; one the server has, from this phone or another, came after the deny or waited behind the card. A line
    /// that says why Undo did nothing stays until the next message or card.
    static func refreshed(_ line: HiddenPlanLine?, events: [ThreadEvent], undoEnabled: Bool, isSending: Bool) -> HiddenPlanLine? {
        guard !isSending else { return nil }
        if let line {
            // The line shows as soon as the deny is answered, a moment before the deny reaches the phone.
            guard let denied = events.last(where: {
                $0.eventType == "approval_denied" && $0.payload?["approval_id"]?.stringValue.flatMap(UUID.init(uuidString:)) == line.approvalID
            }) else { return line }
            let newerCard = events.contains { $0.sequence > denied.sequence && cardEvents.contains($0.eventType) }
            if line.note != nil, !newerCard { return line }
        }
        // A line on screen outlives a failed read of the capabilities; only a new one needs them.
        guard undoEnabled || line != nil, let hidden = reopenable(in: events) else { return nil }
        return line?.approvalID == hidden ? line : HiddenPlanLine(approvalID: hidden)
    }
}

/// "Plan hidden" with Undo, one line where the create card was (KRI-1862).
struct HiddenPlanRow: View {
    let line: HiddenPlanLine
    /// A decision is still on its way: Undo waits for it instead of ignoring the tap.
    var isBusy = false
    let undo: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Text(line.note ?? String(localized: "Plan hidden", comment: "After the creator closed Kria's plan card"))
                .kriaType(.label).foregroundStyle(KriaColor.ink)
                .frame(maxWidth: .infinity, alignment: .leading)
            if line.note == nil {
                Button(String(localized: "Undo"), action: undo)
                    .buttonStyle(.plain)
                    .kriaType(.label)
                    .frame(minWidth: 44, minHeight: 44)
                    .contentShape(Rectangle())
                    .disabled(line.isUndoing || isBusy)
                    .accessibilityIdentifier("plan-hidden-undo")
            }
        }
        .padding(.horizontal, 4)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("plan-hidden")
    }
}
