import SwiftUI

struct VisualPreparationSummaryView: View {
    let summary: VisualPreparationSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(summary.title).font(KriaFont.body(14).weight(.semibold)).lineLimit(2)
                Spacer(minLength: 8)
                Text(summary.count).font(KriaFont.body(13)).foregroundStyle(KriaColor.zinc).monospacedDigit()
            }
            KriaProgressTrack(progress: summary.fraction)
            Text(summary.detail).font(KriaFont.body(12)).foregroundStyle(KriaColor.zinc)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(KriaColor.softZinc, in: RoundedRectangle(cornerRadius: 12))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(summary.accessibilityLabel)
        .accessibilityIdentifier("visual-preparation-summary")
    }
}

/// A Visual's status line, with a spinner while it is still preparing so a
/// row that hasn't changed text in a while still reads as in progress.
struct VisualStatusLine: View {
    let text: String
    let preparing: Bool
    var color: Color = KriaColor.zinc

    var body: some View {
        HStack(spacing: 5) {
            if preparing { KriaActivity(size: 12).accessibilityHidden(true) }
            Text(text).foregroundStyle(color)
        }
    }
}
