import SwiftUI
import UIKit

/// Wraps its children onto new lines (the change chips).
private struct SlidePostWrap: Layout {
    var spacing: CGFloat = 8
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(proposal.width ?? 320, subviews).size
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(bounds.width, subviews)
        for (index, origin) in result.origins.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y), proposal: .unspecified)
        }
    }
    private func arrange(_ width: CGFloat, _ subviews: Subviews) -> (size: CGSize, origins: [CGPoint]) {
        var origins: [CGPoint] = [], x: CGFloat = 0, y: CGFloat = 0, rowHeight: CGFloat = 0, maxX: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width { x = 0; y += rowHeight + spacing; rowHeight = 0 }
            origins.append(CGPoint(x: x, y: y)); x += size.width + spacing; rowHeight = max(rowHeight, size.height); maxX = max(maxX, x - spacing)
        }
        return (CGSize(width: maxX, height: y + rowHeight), origins)
    }
}

private struct SlideResearchSourcesView: View {
    let rows: [SlideResearchSource]
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                ForEach(rows) { row in
                    Section {
                        Text(row.text).font(.headline)
                        if !row.matches {
                            Label("Text or footage changed. Recheck these sources.", systemImage: "info.circle")
                                .font(.subheadline).foregroundStyle(.secondary)
                            Text("Original: \(row.citation.originalText)").font(.subheadline)
                        }
                        ForEach(row.citation.sources) { source in
                            Link(destination: source.url) { Label(source.title, systemImage: "arrow.up.right") }
                        }
                    }
                }
                ForEach(Array(Set(rows.map { $0.citation.searchEntryHTML }.filter { !$0.isEmpty })).sorted(), id: \.self) { html in
                    Section("Search suggestions") {
                        ResearchSearchAttribution(html: html).frame(height: 220)
                    }
                }
            }
            .navigationTitle("Sources")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
    }
}

/// The ONLY place the slide editor talks to Kria. The page keeps a single AI button (the editor's
/// sparkles entry) that opens this sheet, and the sheet IS the video editor's Kria sheet: the same
/// `ChatConversationScroll` + `ChatMessageRow` + `ThinkingRow` + `ChatComposer`, fed by the slide
/// post's own thread. With `slide_post_chat_edit` on, each message stages an edited draft on the page
/// behind the sheet (unsaved, undoable); with it off (or not loaded) a message asks Kria to propose an
/// arrangement, shown inline with Apply and Undo.
struct SlidePostAISheet: View {
    static let voices: [(name: String, request: String)] = [
        (String(localized: "Direct"),
         String(localized: "Keep it short and direct, like I’m texting a friend.")),
        (String(localized: "Dry humour"),
         String(localized: "Use dry humour. Let the little details carry the joke.")),
        (String(localized: "Minimal"),
         String(localized: "Use just a few words per photo. Leave out the obvious.")),
        (String(localized: "Personal note"),
         String(localized: "Write it like a note to myself. Stick to what I’ve shared.")),
        (String(localized: "Playful"),
         String(localized: "Make it playful, like a running joke in the group chat."))
    ]

    static func choosingVoice(_ request: String, in prompt: String) -> String {
        let lines = prompt.components(separatedBy: "\n").filter { line in
            !voices.contains { $0.request == line }
        }
        let text = lines.joined(separator: "\n")
        return text.isEmpty ? request : text + "\n" + request
    }

    static let quickFonts = [
        "Anton", "Instrument Serif Italic", "Permanent Marker",
        "Shrikhand", "Space Grotesk", "Bungee"
    ]

    @Environment(\.dismiss) private var dismiss
    @ObservedObject var session: SlidePostSession
    let api: any KriaAPIClient
    let itemID: String?
    let chatEnabled: Bool
    var layoutsEnabled = false
    let canRequestProposal: Bool
    let uploadGuidance: String?
    /// KRI-742: the server advertises `voice_dictation`.
    var dictationEnabled = false
    var reviewPicture: ((UUID, SlidePostPictureDirection, SlidePostPictureDirection.Target) -> Void)?
    @State private var dictation: DictationController?
    @State private var showingSources = false
    @State private var prompt = ""
    @FocusState private var composerFocused: Bool

    var body: some View {
        ChatConversationScroll(isLoaded: true, updateToken: updateToken, scrollRequest: 0, dismissKeyboard: { composerFocused = false }) {
            conversation
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            ChatComposer(
                text: $prompt, isSending: session.isBusy || session.isChatting, canAttach: false,
                blocksSubmission: !chatEnabled && !canRequestProposal,
                placeholder: chatEnabled ? String(localized: "Ask Kria to edit your slides…") : String(localized: "Describe the post…"),
                isFocused: $composerFocused, dictation: dictationEnabled ? dictation : nil, attach: {}, send: { Task { await send() } }
            )
        }
        .background(KriaColor.paper)
        .task(id: dictationEnabled) {
            if dictationEnabled, dictation == nil { dictation = DictationController.make(api: api) }
        }
        .onAppear { prompt = session.instruction }
        .onChange(of: prompt) { _, value in session.instruction = value }
    }

    private var updateToken: String {
        let liveThoughtToken = session.liveThoughtSummaries.map { "\($0.id):\($0.status.rawValue):\($0.text.count)" }.joined(separator: "|")
        return "\(session.chat.map { $0.id.uuidString }.joined(separator: "|"))|\(liveThoughtToken)|\(session.proposalThoughtSummaries.map(\.id).joined(separator: "|"))|\(session.isChatting)|\(session.isBusy)|\(session.proposal != nil)|\(session.proposalRequestText ?? "")"
    }

    // MARK: Conversation

    @ViewBuilder private var conversation: some View {
        if session.chat.isEmpty && !session.isChatting && session.proposal == nil {
            ChatMessageRow(message: .init(
                id: "slidepost-ai-intro", role: .assistant,
                content: chatEnabled
                    ? String(localized: "Tell me what to change: reorder the photos, add text, set a look or rewrite the caption.")
                    : String(localized: "Tell me about the post and I'll propose an arrangement, cover and caption.")
            ))
            .accessibilityIdentifier("slidepost-ai-empty")
        }
        if layoutsEnabled, session.selectedSlide?.kind == "image", session.proposal == nil, !session.isChatting {
            SlideLayoutChoices(session: session)
                .disabled(session.isBusy)
        }
        ForEach(session.chat) { message in bubble(message) }
        if chatEnabled, session.proposal == nil, !session.isChatting,
           let slides = session.draft?.slides, !slides.isEmpty, slides.allSatisfy({ $0.kind == "image" }) {
            VStack(alignment: .leading, spacing: 8) {
                Text("How should it sound?").font(KriaFont.body(15).weight(.semibold))
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Self.voices, id: \.request) { voice in
                            let selected = prompt.components(separatedBy: "\n").contains(voice.request)
                            Button {
                                prompt = Self.choosingVoice(voice.request, in: prompt)
                                composerFocused = true
                            } label: {
                                Text(voice.name).font(KriaFont.body(15).weight(.medium))
                                    .foregroundStyle(KriaColor.ink)
                                    .padding(.horizontal, 13).frame(minHeight: 44)
                                    .background(selected ? KriaColor.sage : KriaColor.softZinc, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(selected ? .isSelected : [])
                        }
                    }
                }
                Text("Which font for all slides?").font(KriaFont.body(15).weight(.semibold))
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Self.quickFonts, id: \.self) { family in
                            let selected = session.postFont == family
                            Button { session.choosePostFont(family) } label: {
                                Text(verbatim: family)
                                    .font(NativeFontCatalog.shared.previewFont(family, size: 19))
                                    .foregroundStyle(KriaColor.ink)
                                    .padding(.horizontal, 13).frame(minHeight: 44)
                                    .background(selected ? KriaColor.sage : KriaColor.softZinc, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(selected ? .isSelected : [])
                        }
                    }
                }
                NativeFontPicker(
                    selection: session.postFont, includeDefault: session.postFont == nil,
                    defaultLabel: String(localized: "Choose a font"),
                    accessibilityID: "slidepost-ai-font"
                ) { family in
                    if let family { session.choosePostFont(family) }
                }
                if reviewPicture != nil {
                    let request = String(localized: "Suggest stickers that fit these photos.")
                    Button {
                        prompt = hasText ? prompt + "\n" + request : request
                        composerFocused = true
                    } label: {
                        Label("Suggest stickers", systemImage: "sparkles.rectangle.stack")
                            .font(KriaFont.body(15).weight(.semibold))
                            .frame(minHeight: 44)
                    }
                    .accessibilityIdentifier("slidepost-ai-stickers")
                    .disabled(prompt.contains(request))
                }
            }
            .disabled(session.isBusy)
        }
        if let sources = session.draft?.researchSources, !sources.isEmpty {
            Button { showingSources = true } label: {
                Label("Sources", systemImage: "book")
                    .frame(minHeight: 44)
            }
            .accessibilityIdentifier("slidepost-research-sources")
            .sheet(isPresented: $showingSources) { SlideResearchSourcesView(rows: sources) }
        }
        if (session.isProposing || session.proposal != nil), let request = session.proposalRequestText {
            ChatMessageRow(message: .init(id: "slidepost-proposal-request", role: .user, content: request))
        }
        if session.isChatting {
            ThoughtSummaryDisclosure(summaries: session.liveThoughtSummaries)
                .id("slidepost-thought-summary")
            if session.liveThoughtSummaries.isEmpty { ThinkingRow().id("thinking") }
        } else if session.isProposing {
            ThoughtSummaryDisclosure(summaries: session.liveThoughtSummaries)
                .id("slidepost-proposal-thought-summary")
            if session.liveThoughtSummaries.isEmpty { ThinkingRow().id("thinking") }
        } else if session.isBusy && !chatEnabled { ThinkingRow().id("thinking") }
        if let proposal = session.proposal {
            ThoughtSummaryDisclosure(summaries: session.proposalThoughtSummaries)
            proposalCard(proposal)
        }
        if let uploadGuidance { Text(uploadGuidance).font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc) }
        if let error = session.error { Text(error).font(KriaFont.body(13)).foregroundStyle(KriaColor.failureText) }
    }

    @ViewBuilder private func bubble(_ message: SlidePostChatMessage) -> some View {
        if message.isUser {
            ChatMessageRow(message: .init(id: message.id.uuidString, role: .user, content: message.text))
        } else {
            VStack(alignment: .leading, spacing: 10) {
                ThoughtSummaryDisclosure(summaries: message.thoughts)
                ChatMessageRow(message: .init(id: message.id.uuidString, role: .assistant, content: message.text))
                if !message.changes.isEmpty {
                    SlidePostWrap {
                        ForEach(message.changes, id: \.self) { change in
                            let note = SlidePostChatMessage.isNote(change)
                            Text(change).font(KriaFont.body(12).weight(.semibold))
                                .foregroundStyle(note ? KriaColor.ink : KriaColor.success)
                                .padding(.horizontal, 12).frame(minHeight: 32)
                                .background(note ? KriaColor.butter : KriaColor.successSoft, in: Capsule())
                                .accessibilityIdentifier(note ? "slidepost-ai-note" : "slidepost-ai-change")
                        }
                    }
                }
                if let direction = message.pictureDirection, let reviewPicture, direction.isValid {
                    Text(direction.style).font(KriaFont.body(13)).foregroundStyle(KriaColor.ink)
                    ForEach(direction.slides) { target in
                        if let index = session.draft?.slides.firstIndex(where: {
                            target.matches($0)
                        }) {
                            Button {
                                reviewPicture(message.id, direction, target)
                                dismiss()
                            } label: {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("Review sticker for slide \(index + 1)")
                                    Text(target.subject).font(KriaFont.body(12))
                                }
                            }
                            .buttonStyle(KriaPrimaryButtonStyle(minHeight: 44))
                            .accessibilityIdentifier("slidepost-ai-review-picture")
                        }
                    }
                }
                if message.retryText != nil, session.chat.last?.id == message.id,
                   message.failedOperationID != nil || session.canCheckAIResult {
                    Button(message.failedOperationID == nil ? session.originalAIActionTitle : String(localized: "Try again")) {
                        if let itemID { Task { await session.retryChat(api: api, itemID: itemID, bubble: message) } }
                    }
                        .buttonStyle(KriaPrimaryButtonStyle(fill: KriaColor.softZinc, minHeight: 44)).fixedSize()
                        .accessibilityIdentifier("slidepost-ai-retry")
                }
            }
        }
    }

    private func proposalCard(_ proposal: SlidePostProposal) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ChatMessageRow(message: .init(id: "slidepost-ai-proposal", role: .assistant, content: proposal.summary, isProposal: true))
            if !proposal.draft.caption.isEmpty {
                Text(proposal.draft.caption).font(KriaFont.body(12)).foregroundStyle(KriaColor.zinc)
            }
            Button("Apply proposal") { Task { await apply() } }
                .buttonStyle(KriaPrimaryButtonStyle(minHeight: 44)).fixedSize().disabled(session.isBusy)
                .accessibilityIdentifier("slidepost-apply")
        }
        .id("slidepost-apply")
    }

    // MARK: Actions

    private var hasText: Bool { !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    private func send() async {
        guard hasText, !session.isBusy, !session.isChatting, let itemID else { return }
        let text = prompt
        if chatEnabled {
            guard session.draft != nil, session.canChat(message: text) else { return }
            prompt = ""; session.instruction = ""
            composerFocused = false
            await session.chatEdit(api: api, itemID: itemID, message: text, requestsPictureDirection: reviewPicture != nil)
        } else {
            guard canRequestProposal else { return }
            session.instruction = text
            await session.propose(api: api, itemID: itemID, instruction: text)
        }
    }
    private func apply() async { guard let itemID else { return }; await session.applyProposal(api: api, itemID: itemID); if session.error == nil && session.proposal == nil { dismiss() } }
}
