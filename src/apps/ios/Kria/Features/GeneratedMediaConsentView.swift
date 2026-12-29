import SwiftUI
import UIKit

/// The notice a creator accepts before their first generated clip or music bed (KRI-1837). It takes closures
/// only, so the same view is hosted by the production presenter and by screenshot fixtures.
struct GeneratedMediaConsentView: View {
    var isSaving = false
    var notice: GeneratedMediaConsentGate.Notice?
    let agree: () -> Void
    let notNow: () -> Void
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var consent = false

    private var pinsActions: Bool { !dynamicTypeSize.isAccessibilitySize }
    private var canAgree: Bool { consent && !isSaving && notice != .outOfDate }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text("Generated clips and music")
                    .font(KriaFont.headline(28))
                    .tracking(-0.56)
                    .foregroundStyle(KriaColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                Text("Kria sends part of your request to these providers.")
                    .font(KriaFont.body(15))
                    .lineSpacing(4)
                    .foregroundStyle(KriaColor.ink)
                    .fixedSize(horizontal: false, vertical: true)
                VStack(alignment: .leading, spacing: 16) {
                    provider("fal (US)",
                             "Receives the text prompt and up to two still frames you approve for a clip, or a music prompt. If you ask Kria to change a clip, it receives up to five seconds of that clip without sound. It does not receive your whole project or your voice.")
                    provider("Alibaba (Happy Wan video model)",
                             "Receives the same prompt, frames and clip, forwarded by fal.")
                    provider(verbatim: "ElevenLabs",
                             "Receives the music prompt only.")
                }
                Text("fal keeps no request history and deletes files within an hour. Alibaba and ElevenLabs apply their own retention, which Kria does not control.")
                    .font(KriaFont.body(14))
                    .lineSpacing(3)
                    .foregroundStyle(KriaColor.mutedInk)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Generated clips are labelled as AI-made. You approve each one before it is made.")
                    .font(KriaFont.body(14))
                    .lineSpacing(3)
                    .foregroundStyle(KriaColor.mutedInk)
                    .fixedSize(horizontal: false, vertical: true)
                Link("Read the Privacy Policy", destination: KriaLegal.privacyURL)
                    .font(KriaFont.body(15))
                    .buttonStyle(LegalLinkStyle())
                if !pinsActions { actions }
            }
            .padding(.horizontal, 24)
            .padding(.top, 24)
            .padding(.bottom, 24)
            .frame(maxWidth: 560, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .background(KriaColor.paper)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if pinsActions {
                actions
                    .padding(.horizontal, 24)
                    .padding(.top, 12)
                    .padding(.bottom, 12)
                    .frame(maxWidth: 560)
                    .frame(maxWidth: .infinity)
                    .background(KriaColor.paper)
            }
        }
    }

    private var actions: some View {
        VStack(alignment: .leading, spacing: 10) {
            Toggle("I agree to share this with these providers", isOn: $consent)
                .font(KriaFont.body(15))
                .tint(KriaColor.sky)
                .padding(.vertical, 8)
                .padding(.horizontal, 16)
                .background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .contentShape(Rectangle())
                .onTapGesture { consent.toggle() }
                .accessibilityIdentifier("generated-media-consent-toggle")
            if let notice {
                Text(notice == .outOfDate
                     ? "This version of Kria can’t record your choice. Update Kria to continue."
                     : "Your choice wasn’t saved. Check your connection and try again.")
                    .font(KriaFont.body(14))
                    .foregroundStyle(KriaColor.failureText)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("generated-media-consent-notice")
            }
            Button("Agree and continue", action: agree)
                .buttonStyle(KriaButtonStyle(role: .primary, size: .medium, fullWidth: true, isLoading: isSaving))
                .disabled(!canAgree)
                .accessibilityIdentifier("generated-media-consent-continue")
            Button("Not now", action: notNow)
                .buttonStyle(KriaButtonStyle(role: .secondary, size: .medium, fullWidth: true))
                .accessibilityIdentifier("generated-media-consent-decline")
        }
    }

    private func provider(verbatim name: String, _ detail: LocalizedStringKey) -> some View {
        provider(Text(verbatim: name), detail)
    }

    private func provider(_ name: LocalizedStringKey, _ detail: LocalizedStringKey) -> some View {
        provider(Text(name), detail)
    }

    private func provider(_ name: Text, _ detail: LocalizedStringKey) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            name
                .font(KriaFont.body(15).weight(.semibold))
                .foregroundStyle(KriaColor.ink)
            Text(detail)
                .font(KriaFont.body(15))
                .lineSpacing(3)
                .foregroundStyle(KriaColor.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Binds the sheet to the gate that is waiting on the creator.
struct GeneratedMediaConsentHost: View {
    @ObservedObject var gate: GeneratedMediaConsentGate

    var body: some View {
        GeneratedMediaConsentView(
            isSaving: gate.isSaving, notice: gate.notice,
            agree: { Task { await gate.agree() } },
            notNow: { gate.notNow() })
    }
}

/// Presents the notice from the top-most view controller. A SwiftUI `.sheet` on the root would never appear
/// while the creator is inside another sheet, which is where a generate action sits.
@MainActor final class GeneratedMediaConsentSheetPresenter: NSObject, GeneratedMediaConsentPresenting, UIAdaptivePresentationControllerDelegate {
    private weak var controller: UIViewController?
    private weak var gate: GeneratedMediaConsentGate?
    private var attempt: Task<Void, Never>?

    func present(_ gate: GeneratedMediaConsentGate) {
        attempt?.cancel()
        attempt = Task { [weak self, weak gate] in
            // The caller may have just closed or opened another sheet; UIKit refuses to present mid-transition.
            for _ in 0..<30 {
                guard !Task.isCancelled, let self, let gate else { return }
                if let top = Self.settledTopController() {
                    let hosting = ConsentHostingController(rootView: GeneratedMediaConsentHost(gate: gate))
                    hosting.onGone = { [weak gate] in gate?.notNow() }
                    hosting.modalPresentationStyle = .pageSheet
                    hosting.overrideUserInterfaceStyle = .light
                    hosting.presentationController?.delegate = self
                    self.gate = gate
                    top.present(hosting, animated: true)
                    self.controller = hosting
                    return
                }
                try? await Task.sleep(for: .milliseconds(100))
            }
            if !Task.isCancelled { gate?.notNow() }
        }
    }

    func dismiss() {
        attempt?.cancel()
        attempt = nil
        (controller as? ConsentHostingController)?.onGone = nil
        controller?.dismiss(animated: true)
        controller = nil
    }

    /// Only an interactive swipe-down reaches here; closing through `dismiss()` does not.
    func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
        controller = nil
        gate?.notNow()
    }

    private static func settledTopController() -> UIViewController? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let window = scenes.filter { $0.activationState == .foregroundActive }.flatMap(\.windows).first(where: \.isKeyWindow)
        var top = window?.rootViewController
        while let next = top?.presentedViewController { top = next }
        guard let top, !top.isBeingPresented, !top.isBeingDismissed else { return nil }
        return top
    }
}

/// UIKit also takes this sheet down when the sheet or screen under it closes, and then reports nothing to the
/// presentation delegate. Without this the waiting caller would never be answered.
private final class ConsentHostingController: UIHostingController<GeneratedMediaConsentHost> {
    var onGone: (() -> Void)?

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        DispatchQueue.main.async { [weak self] in
            guard let self, self.view.window == nil else { return }
            self.onGone?()
        }
    }
}
