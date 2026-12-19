import SwiftUI

enum ChatStyleCarouselLayout {
    static let cardWidth: CGFloat = 96
    static let cardHeight: CGFloat = 128
    static let cornerRadius: CGFloat = 12
    static let gap: CGFloat = 8
    /// On a 393pt phone with 16pt side padding, 3.5 cards of 96pt and 8pt gaps stay visible.
    static let visibleCardsOn393: CGFloat = 3.5

    static func visibleCardCount(viewportWidth: CGFloat, horizontalInset: CGFloat = 32) -> CGFloat {
        let room = max(0, viewportWidth - horizontalInset)
        return (room + gap) / (cardWidth + gap)
    }
}

extension ChoiceQuestion {
    /// Text look / style asks draw the visual carousel. Intro, caption and label looks keep their own strip.
    var usesStyleCarousel: Bool {
        kind == "text_design"
    }
}

/// Horizontal visual preview of text looks: 96×128 cards, a Rec pill, and a 2pt sky selected border.
struct ChatStyleCarousel: View {
    let question: ChoiceQuestion
    let projectID: UUID?
    let isSending: Bool
    var isLocked = false
    var typeMyOwn: (() -> Void)?
    let submit: (ChoiceQuestion.Option, String) -> Void

    @State private var pick: DesignPick

    init(question: ChoiceQuestion, projectID: UUID?, isSending: Bool, isLocked: Bool = false,
         typeMyOwn: (() -> Void)? = nil, submit: @escaping (ChoiceQuestion.Option, String) -> Void) {
        self.question = question
        self.projectID = projectID
        self.isSending = isSending
        self.isLocked = isLocked
        self.typeMyOwn = typeMyOwn
        self.submit = submit
        _pick = State(initialValue: DesignPick(question))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(String(localized: "Pick a text look"))
                .kriaType(.body)
                .fontWeight(.semibold)
                .foregroundStyle(KriaColor.ink)
                .lineLimit(1)
                .accessibilityAddTraits(.isHeader)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: ChatStyleCarouselLayout.gap) {
                    ForEach(question.options) { option in
                        ChatStyleCard(
                            option: option,
                            projectID: projectID,
                            isSelected: pick.selected == option.key,
                            opacity: isLocked ? 0.4 : pick.opacity(of: option.key)
                        ) {
                            pick.select(option.key)
                        }
                        .disabled(isSending || isLocked || pick.isSubmitting)
                    }
                }
            }
            .accessibilityIdentifier("chat-style-carousel")
            actions
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("design-preview-strip")
        .onChange(of: isSending) { wasSending, nowSending in
            guard wasSending, !nowSending, pick.isSubmitting else { return }
            pick.sendEnded()
            KriaAnnouncements.post(String(localized: "Couldn’t apply that style."), highPriority: true, repeatsAfter: 0)
        }
    }

    @ViewBuilder private var actions: some View {
        VStack(spacing: 8) {
            if pick.failed != nil {
                KriaInlineFailure(text: String(localized: "Couldn’t apply that style."), announces: false)
                    .accessibilityIdentifier("answer-send-failed")
                Button("Try again") { if let key = pick.retry() { send(key) } }
                    .buttonStyle(KriaButtonStyle(role: .ink, fullWidth: true))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("answer-try-again")
            } else {
                Button(pick.primaryTitle(in: question)) { if let key = pick.send() { send(key) } }
                    .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: pick.isSubmitting))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("choice-use-style")
            }
            if let typeMyOwn {
                Button("Type my own", action: typeMyOwn)
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium, fullWidth: true))
                    .disabled(isSending || isLocked)
                    .accessibilityIdentifier("answer-type-my-own")
            }
        }
    }

    private func send(_ key: String) {
        guard let option = question.option(key: key) else { return }
        submit(option, question.message(for: option))
    }
}

private struct ChatStyleCard: View {
    let option: ChoiceQuestion.Option
    let projectID: UUID?
    let isSelected: Bool
    let opacity: Double
    let select: () -> Void

    @State private var rendered: DesignPreviewRenderer.Rendered?
    @State private var finished = false

    var body: some View {
        Button(action: select) {
            VStack(alignment: .leading, spacing: 6) {
                still
                    .frame(width: ChatStyleCarouselLayout.cardWidth, height: ChatStyleCarouselLayout.cardHeight)
                    .clipShape(RoundedRectangle(cornerRadius: ChatStyleCarouselLayout.cornerRadius, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: ChatStyleCarouselLayout.cornerRadius, style: .continuous)
                            .strokeBorder(isSelected ? KriaColor.sky : Color.clear, lineWidth: 2)
                    }
                    .overlay(alignment: .topLeading) {
                        if option.recommended {
                            Text(String(localized: "Rec"))
                                .kriaType(.caption)
                                .fontWeight(.medium)
                                .foregroundStyle(KriaColor.ink)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(KriaColor.paper, in: Capsule())
                                .padding(6)
                        }
                    }
                    .accessibilityHidden(true)
                Text(option.label)
                    .kriaType(.caption)
                    .foregroundStyle(KriaColor.ink)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                    .frame(width: ChatStyleCarouselLayout.cardWidth, alignment: .leading)
            }
            .frame(minWidth: 44, minHeight: 44, alignment: .topLeading)
            .opacity(opacity)
            .contentShape(Rectangle())
        }
        .buttonStyle(KriaControlPressStyle())
        .accessibilityLabel([option.label, option.detail, option.recommended ? String(localized: "recommended") : nil]
            .compactMap { $0 }.joined(separator: ", "))
        .accessibilityValue(previewState)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityIdentifier("choice-option-\(option.key)")
        .task(id: option.key) {
            guard let preview = option.preview else { finished = true; return }
            rendered = await DesignPreviewRenderer.render(preview, projectID: projectID)
            finished = true
        }
    }

    @ViewBuilder private var still: some View {
        if let rendered {
            Image(decorative: rendered.image, scale: 1)
                .resizable()
                .scaledToFill()
        } else {
            ChatStyleFallbackPreview(label: option.label, finished: finished)
        }
    }

    /// "Preview drawn over your clip" (or its poster, or no picture), or that none could be drawn.
    private var previewState: String {
        rendered?.backdrop.spoken ?? (finished ? String(localized: "No preview") : String(localized: "Drawing preview"))
    }
}

/// Typography stand-in when a look has no server still yet, so the card still reads as that style.
private struct ChatStyleFallbackPreview: View {
    let label: String
    let finished: Bool

    var body: some View {
        ZStack(alignment: .bottomLeading) {
            (finished ? KriaColor.ink : KriaColor.fill)
            Text(sample)
                .font(sampleFont)
                .foregroundStyle(finished ? KriaColor.paper : KriaColor.ink)
                .lineLimit(3)
                .padding(8)
        }
    }

    private var sample: String { String(localized: "Away days") }

    private var sampleFont: Font {
        let lowered = label.lowercased()
        if lowered.contains("serif") || lowered.contains("editorial") {
            return .custom("Fraunces-Bold", size: 16)
        }
        if lowered.contains("bold") || lowered.contains("label") {
            return KriaType.label.font.weight(.bold)
        }
        if lowered.contains("word") {
            return KriaType.caption.font.weight(.semibold)
        }
        return KriaType.body.font.weight(.semibold)
    }
}
