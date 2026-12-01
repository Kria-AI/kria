import SwiftUI

/// KRI-1676: the line under a message the phone holds until its footage is in, and the creator's three choices when a
/// clip it waits for failed.
struct HeldSendNote: View {
    let isBlocked: Bool
    let retryUpload: () -> Void
    let sendWithout: () -> Void
    let edit: () -> Void

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            Text(isBlocked ? String(localized: "A clip didn’t upload.") : String(localized: "Sends when your footage is in"))
                .font(KriaFont.body(12))
                .foregroundStyle(KriaColor.zinc)
                .accessibilityIdentifier(isBlocked ? "held-send-blocked" : "held-send-waiting")
            if isBlocked {
                HStack(spacing: 14) {
                    action(String(localized: "Retry upload"), id: "held-send-retry", retryUpload)
                    action(String(localized: "Send without it"), id: "held-send-without", sendWithout)
                    action(String(localized: "Edit"), id: "held-send-edit", edit)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("held-send-note")
    }

    private func action(_ title: String, id: String, _ perform: @escaping () -> Void) -> some View {
        Button(title, action: perform)
            .font(KriaFont.body(13).weight(.semibold))
            .foregroundStyle(KriaColor.ink)
            .buttonStyle(.plain)
            .accessibilityIdentifier(id)
    }
}
