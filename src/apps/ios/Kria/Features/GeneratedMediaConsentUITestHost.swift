#if DEBUG
import SwiftUI

/// `-ui-testing-account -ui-testing-generated-consent`: stands in for KRI-1822's generate button. The real
/// gate runs against `GeneratedMediaConsentFixture`; never enters release navigation.
struct GeneratedMediaConsentUITestHost: View {
    @EnvironmentObject private var auth: AuthStore
    @State private var result = "idle"
    @State private var showsNested = false
    /// Changes on every answer so the counts line is read again even when the answer repeats.
    @State private var answers = 0

    var body: some View {
        VStack(spacing: 16) {
            Text(verbatim: result).accessibilityIdentifier("consent-fixture-result")
            Text(verbatim: answers >= 0 ? GeneratedMediaConsentFixture.shared.counts : "").accessibilityIdentifier("consent-fixture-counts")
            Text(verbatim: auth.isSignedIn ? "signed in" : "signed out").accessibilityIdentifier("consent-fixture-session")
            Button(String("Make a clip")) { Task { await make() } }
                .accessibilityIdentifier("consent-fixture-make")
            Button(String("Make twice")) {
                Task {
                    async let first = auth.requireGeneratedMediaConsent()
                    async let second = auth.requireGeneratedMediaConsent()
                    let both = await (first, second)
                    result = both.0 && both.1 ? "granted twice" : "blocked"
                    answers += 1
                }
            }.accessibilityIdentifier("consent-fixture-twice")
            Button(String("Open sheet")) { showsNested = true }.accessibilityIdentifier("consent-fixture-nested")
        }
        .padding(24)
        .sheet(isPresented: $showsNested) {
            VStack(spacing: 16) {
                Button(String("Make a clip here")) { Task { await make() } }
                    .accessibilityIdentifier("consent-fixture-nested-make")
                Button(String("Make a clip, then close this")) {
                    Task {
                        async let answered: Void = make()
                        try? await Task.sleep(for: .seconds(6))
                        // SwiftUI cannot close a sheet that has a UIKit sheet on top; UIKit can, and takes both down.
                        var chain = [UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow?.rootViewController }.first].compactMap { $0 }
                        while let next = chain.last?.presentedViewController { chain.append(next) }
                        if chain.count >= 3 { chain[chain.count - 2].presentingViewController?.dismiss(animated: true) }
                        await answered
                        showsNested = false
                    }
                }.accessibilityIdentifier("consent-fixture-nested-make-close")
            }
        }
    }

    private func make() async {
        result = await auth.requireGeneratedMediaConsent() ? "granted" : "blocked"
        answers += 1
    }
}
#endif
