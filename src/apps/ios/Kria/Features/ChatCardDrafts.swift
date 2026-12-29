import SwiftUI

/// KRI-1846: what was picked or typed inside the chat's cards and not sent yet, kept above the list, because the chat's
/// safety net can throw the list away (`ChatConversationScroll.rebuildList`) and with it everything its cards hold.
///
/// Only a list that was built again takes anything from here: in a healthy chat every card keeps its own state, as before.
/// Failure modes: FM41 to FM46 in docs/reviews/kri-1846-chat-safety-net.md.
@MainActor final class ChatCardDrafts {
    private var kept: [String: Any] = [:]
    /// What the cards of the new list have not taken back yet. A card far up is only drawn when it is scrolled to.
    private var returning: [String: Any] = [:]

    func keep<Value>(_ value: Value, as key: String) { kept[key] = value }

    func listIsBuiltAgain() { returning = kept }

    /// Once: a card that is drawn again later must not undo a newer pick.
    func take<Value>(_ key: String, as type: Value.Type) -> Value? {
        // Not one line: a missing draft cast to an Optional `Value` succeeds, and would empty that card.
        guard let draft = returning.removeValue(forKey: key) else { return nil }
        return draft as? Value
    }
}

extension EnvironmentValues {
    /// nil outside a chat, where nothing is thrown away.
    @Entry var chatCardDrafts: ChatCardDrafts?
}

extension View {
    /// For every `@State` of a chat card that holds an answer before it is sent. `key` names the question and the state:
    /// a card of another question must not take it. `isKept` leaves out a value that would not be true in a new card,
    /// such as "being sent".
    func keepsChatDraft<Value: Equatable>(_ value: Binding<Value>, _ key: String,
                                          when isKept: @escaping (Value) -> Bool = { _ in true }) -> some View {
        modifier(KeepsChatDraft(value: value, key: key, isKept: isKept))
    }
}

private struct KeepsChatDraft<Value: Equatable>: ViewModifier {
    @Binding var value: Value
    let key: String
    let isKept: (Value) -> Bool
    @Environment(\.chatCardDrafts) private var drafts

    func body(content: Content) -> some View {
        // Kept as it is drawn, not in `onChange`: that skips changes that come faster than the frames. A wheel turned
        // to 1:20 was kept as 1:23.
        if isKept(value) { drafts?.keep(value, as: key) }
        return content
            .onAppear {
                if let draft = drafts?.take(key, as: Value.self), draft != value { value = draft }
            }
    }
}
