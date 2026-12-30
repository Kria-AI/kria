import SwiftUI

/// Tappable options for a question whose answer is a decision between the creator's own instructions.
/// The message text above already lists the options, so a build/server without this card reads the same.
struct ChoiceQuestionCard: View {
    let question: ChoiceQuestion
    /// Open to answer, or answered (`answered` carries what the creator chose). A failed send reopens the card with its
    /// own failure line and "Try again".
    let phase: AskPhase<String>
    /// A send is in flight (this card's or anything else's): the options wait.
    var isBusy = false
    /// Receives the structured answer and its readable message.
    var submit: (ChoiceSelectionSubmission, String) -> Void = { _, _ in }
    /// KRI-802: in a reply that also asks for clips, the option tapped but not sent yet (it goes with the clips).
    var heldKey: String? = nil
    /// KRI-802: what happens next while the tapped option waits for the clips.
    var note: String? = nil
    /// KRI-802: undoes the held option so another can be picked.
    var changeHeld: (() -> Void)? = nil
    /// Hands the creator the composer to answer in their own words; nil hides the row.
    var typeMyOwn: (() -> Void)? = nil
    /// KRI-1560: puts an editable option's words in the composer for the creator to change; nil hides the pencils.
    var edit: ((String) -> Void)? = nil
    /// The creator is typing their own answer, so the blocks are disabled.
    var isTyping = false
    /// False for a reply that asks the clips too: Kria's decision then goes with the clips question.
    var allowsDecide = true
    /// KRI-1582: whose clips a version 2 preview is drawn over (the chat's project).
    var projectID: UUID? = nil

    var body: some View {
        if case .answered(let summary) = phase {
            Group {
                if summary.isEmpty {
                    KriaAnsweredReceipt(text: String(localized: "You answered"))
                } else if let option = question.previewedOption(answered: summary) {
                    DesignYouChose(option: option, projectID: projectID)
                } else {
                    KriaYouChose(text: summary)
                }
            }
            .accessibilityIdentifier("choice-card-answered")
        } else if !question.rows.isEmpty && heldKey == nil {
            ChoiceRowsCard(question: question, isBusy: isBusy, isLocked: isTyping, submit: submit)
                .padding(.top, 2)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("choice-card")
        } else if question.usesStyleCarousel && heldKey == nil {
            ChatStyleCarousel(question: question, projectID: projectID, isSending: isBusy, isLocked: isTyping) { option, message in
                submit(question.submission(for: option), message)
            }
            .padding(.top, 2)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("choice-card")
        } else if question.hasPreviews && heldKey == nil {
            DesignPreviewStrip(question: question, projectID: projectID, isSending: isBusy, isLocked: isTyping,
                               typeMyOwn: question.allowFreeText ? typeMyOwn : nil) { option, message in
                submit(question.submission(for: option), message)
            }
            .padding(.top, 2)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("choice-card")
        } else {
            VStack(alignment: .leading, spacing: 8) {
                KriaAnswerStack(
                    options: question.options.map {
                        KriaAnswerOption(id: $0.key, title: $0.label, detail: $0.detail, isRecommended: $0.recommended,
                                         identifier: "choice-option-\($0.key)", isEditable: $0.editable)
                    },
                    heldID: heldKey, isSending: isBusy, isLocked: isTyping,
                    typeMyOwn: question.allowFreeText ? typeMyOwn : nil,
                    edit: question.allowFreeText && heldKey == nil ? edit.map { edit in { edit($0.title) } } : nil,
                    decide: decideOption.map { option in { submit(question.submission(for: option), "Let Kria decide") } },
                    retriesFailedSend: true, draftKey: "\(question.questionID)/option"
                ) { option in
                    if let chosen = question.option(key: option.id) { submit(question.submission(for: chosen), question.message(for: chosen)) }
                }
                if let note {
                    // The note, then "Change" under it on the left (Paper S2.07).
                    VStack(alignment: .leading, spacing: 0) {
                        Text(note).kriaType(.label).foregroundStyle(KriaColor.ink)
                            .fixedSize(horizontal: false, vertical: true)
                            .accessibilityIdentifier("choice-batch-note")
                        if let changeHeld {
                            Button("Change", action: changeHeld)
                                .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium))
                                .padding(.leading, -12)
                                .accessibilityIdentifier("choice-batch-change")
                        }
                    }
                }
            }
            .padding(.top, 2)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("choice-card")
        }
    }

    /// "Let Kria decide" takes the option Kria recommends, so the server still receives a structured answer.
    /// Hidden when nothing is recommended and in a reply that asks the clips too.
    private var decideOption: ChoiceQuestion.Option? {
        allowsDecide && heldKey == nil ? question.options.first(where: \.recommended) : nil
    }
}

/// KRI-1816: a question answered row by row (the story question: what happened in each part of the day). Each row is a
/// field under its line; "Send" goes with what she wrote, "Let Kria decide" with the option Kria recommends.
struct ChoiceRowsCard: View {
    let question: ChoiceQuestion
    var isBusy = false
    var isLocked = false
    let submit: (ChoiceSelectionSubmission, String) -> Void

    /// The server keeps this many characters of a row.
    private static let maxCharacters = 80

    @State private var words: [String: String] = [:]
    @State private var sending = false
    @State private var sendFailed = false
    @FocusState private var focused: String?

    private var failureText: String { String(localized: "Couldn’t send your answer.") }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(question.rows) { row in
                VStack(alignment: .leading, spacing: 6) {
                    Text(verbatim: row.line).kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        .fixedSize(horizontal: false, vertical: true)
                    TextField(row.placeholder, text: binding(row.key), axis: .vertical)
                        .kriaType(.button).foregroundStyle(KriaColor.ink).tint(KriaColor.sky)
                        .focused($focused, equals: row.key)
                        .lineLimit(1...3)
                        .submitLabel(.next)
                        .padding(.horizontal, 14).padding(.vertical, 12)
                        .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
                        .background(KriaColor.fill, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                        .accessibilityLabel(Text(verbatim: row.line))
                        .accessibilityIdentifier("choice-row-\(row.key)")
                }
            }
            if sendFailed {
                KriaInlineFailure(text: failureText, announces: false).accessibilityIdentifier("answer-send-failed")
            }
            Button("Send") {
                guard let (submission, message) = question.rowsAnswer(words) else { return }
                send(submission, message)
            }
            .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: isBusy && sending))
            .disabled(isBusy || isLocked || question.rowsAnswer(words) == nil)
            .accessibilityIdentifier("choice-rows-send")
            if let decide = question.options.first(where: \.recommended) {
                Button("Let Kria decide") { send(question.submission(for: decide), "Let Kria decide") }
                    .buttonStyle(KriaButtonStyle(role: .tertiary, size: .medium, fullWidth: true))
                    .disabled(isBusy || isLocked)
                    .accessibilityIdentifier("answer-let-kria-decide")
            }
        }
        .keepsChatDraft($words, "\(question.questionID)/rows")
        .onChange(of: isBusy) { wasBusy, nowBusy in
            if wasBusy, !nowBusy, sending {
                // Still open after the send ended: it failed. The words stay in the fields for another try.
                sending = false
                sendFailed = true
                KriaAnnouncements.post(failureText, highPriority: true, repeatsAfter: 0)
            }
        }
    }

    private func send(_ submission: ChoiceSelectionSubmission, _ message: String) {
        focused = nil
        sendFailed = false
        sending = true
        submit(submission, message)
    }

    private func binding(_ key: String) -> Binding<String> {
        Binding(get: { words[key] ?? "" },
                set: { words[key] = String($0.prefix(Self.maxCharacters)) })
    }
}
