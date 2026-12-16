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
            Button(String("Make a clip here")) { Task { await make() } }
                .accessibilityIdentifier("consent-fixture-nested-make")
        }
    }

    private func make() async {
        result = await auth.requireGeneratedMediaConsent() ? "granted" : "blocked"
        answers += 1
    }
}
#endif
