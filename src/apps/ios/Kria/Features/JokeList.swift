import SwiftUI

/// The "Joke clips" page in Visuals (KRI-1826): asks for a joke without the chat, and shows every idea of the edit on the
/// card the chat draws.
struct JokeList: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var clips: CutawayCoordinator
    let open: (_ card: String) -> Void

    private var ideas: [JokeIdea] { clips.jokeIdeas ?? [] }
    private var refused: [JokeIdea] { ideas.filter { $0.status == .rejected } }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Kria shows something funny while you say the words, then cuts back to you.")
                .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                .fixedSize(horizontal: false, vertical: true)
            JokeForm(session: session, clips: clips)
            ForEach(ideas.filter { $0.status != .rejected }, content: row)
            if !refused.isEmpty {
                Text("Not used").kriaType(.button).foregroundStyle(KriaColor.ink).accessibilityAddTraits(.isHeader)
                ForEach(refused, content: row)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func row(_ idea: JokeIdea) -> some View {
        CutawayRow(offer: clips.offer(for: idea), clips: clips, settle: { await JokeEdit.settle(session) }, open: open)
    }
}

/// The words she says, and her own idea when she has one. It asks for an idea and pays nothing.
private struct JokeForm: View {
    @ObservedObject var session: NativeEditorSession
    @ObservedObject var clips: CutawayCoordinator

    @State private var words = ""
    @State private var isOwn = false
    @State private var object = ""
    @State private var action = ""

    private var isAsking: Bool { clips.step(CutawayCoordinator.jokeForm) != nil }
    private var sentences: [String] {
        session.document.captionUnits.map { Self.clean($0.text) }.filter { !$0.isEmpty }
    }
    private var canAsk: Bool {
        Self.fits(words, JokeRequest.longestQuote)
            && (!isOwn || Self.fits(object, JokeIdeaSection.longest) && Self.fits(action, JokeIdeaSection.longest))
    }

    /// One line, as the server keeps it.
    private static func clean(_ text: String) -> String { text.split(whereSeparator: \.isWhitespace).joined(separator: " ") }
    private static func fits(_ text: String, _ longest: Int) -> Bool { (1...longest).contains(clean(text).count) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            KriaField(label: String(localized: "Words you say"), text: $words, maxCount: JokeRequest.longestQuote)
                .accessibilityIdentifier("joke-words")
            if !sentences.isEmpty {
                Menu {
                    ForEach(Array(sentences.enumerated()), id: \.offset) { _, sentence in
                        Button(sentence) { words = String(sentence.prefix(JokeRequest.longestQuote)) }
                    }
                } label: {
                    HStack(spacing: 6) {
                        Text("Pick a sentence").kriaType(.button)
                        Image(systemName: "chevron.up.chevron.down").font(.footnote.weight(.semibold)).accessibilityHidden(true)
                    }
                    .foregroundStyle(KriaColor.ink).frame(minHeight: 44).contentShape(Rectangle())
                }
                .accessibilityIdentifier("joke-pick")
            }
            if isOwn {
                KriaField(label: String(localized: "What we see"), text: $object, maxCount: JokeIdeaSection.longest)
                    .accessibilityIdentifier("joke-own-object")
                KriaField(label: String(localized: "What it does"), text: $action, maxCount: JokeIdeaSection.longest)
                    .accessibilityIdentifier("joke-own-action")
            }
            Button(isOwn ? String(localized: "Add my idea") : String(localized: "Get an idea"), action: ask)
                .buttonStyle(KriaButtonStyle(role: .primary, fullWidth: true, isLoading: isAsking))
                .disabled(!canAsk || isAsking)
                .accessibilityIdentifier("joke-ask")
            Button(isOwn ? String(localized: "Let Kria think of one") : String(localized: "Write my own idea")) { isOwn.toggle() }
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                .disabled(isAsking)
                .accessibilityIdentifier("joke-own")
            if let problem = clips.problem(CutawayCoordinator.jokeForm) {
                KriaInlineFailure(text: problem).accessibilityIdentifier("joke-ask-problem")
            }
        }
        .disabled(session.isSaving && !isAsking)
        .onChange(of: [words, object, action]) { clips.forgetJokeProblem() }
    }

    private func ask() {
        let own = isOwn ? JokeRequest.Own(object: Self.clean(object), action: Self.clean(action)) : nil
        clips.askForJoke(JokeRequest(quote: Self.clean(words), own: own), settle: { await JokeEdit.settle(session) }) {
            (words, object, action, isOwn) = ("", "", "", false)
        }
    }
}
