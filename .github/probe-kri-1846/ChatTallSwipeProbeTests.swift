import SwiftUI
import UIKit
import XCTest
@testable import Kria

/// KRI-1846, throwaway: who takes a healthy chat back to its end on iOS 26.2 while someone swipes up past a tall message?
/// The branch's list and main's (OldChatScroll.swift), traced step by step. It asserts nothing.
@MainActor final class ChatTallSwipeProbeTests: XCTestCase {
    private var window: UIWindow?
    private var watching: [NSKeyValueObservation] = []

    func testSwipesPastATallMessage() async throws {
        for old in [false, true] { for tall in [40, 30] { for tallNewest in [false, true] { try await swipe(old: old, tall: tall, tallNewest: tallNewest) } } }
    }

    private func swipe(old: Bool, tall: Int, tallNewest: Bool) async throws {
        let name = "\(old ? "MAIN" : "BRANCH") tall \(tall)\(tallNewest ? " tallNewest" : "")"
        let model = ProbeModel(tall: tall, tallFrom: tallNewest ? 52 : .max)
        let host = UIHostingController(rootView: AnyView(old ? AnyView(OldProbeChat(model: model)) : AnyView(ProbeChat(model: model))))
        host.safeAreaRegions = []
        let scene = try await scene()
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(x: 0, y: 0, width: 390, height: 844)
        window.windowLevel = .alert
        window.rootViewController = host
        window.isHidden = false
        self.window?.isHidden = true
        self.window = window
        try await settle()
        let scroll = try XCTUnwrap(find(window))
        print("PROBE \(name): opened, offset \(Int(scroll.contentOffset.y)) of \(Int(scroll.contentSize.height))")
        var place = "open"
        var stacks = 0
        watching = [
            scroll.observe(\.contentOffset, options: [.old, .new]) { _, change in
                guard let from = change.oldValue?.y, let to = change.newValue?.y, abs(to - from) > 100 else { return }
                stacks += 1
                print("PROBE \(name) \(place): offset \(Int(from)) -> \(Int(to)) of \(Int(scroll.contentSize.height))")
                if stacks <= 4 { print(Thread.callStackSymbols.dropFirst(3).prefix(45).map { "PROBE   " + $0.replacing(/\s+/, with: " ").prefix(170) }.joined(separator: "\n")) }
            },
            scroll.observe(\.contentSize, options: [.old, .new]) { _, change in
                guard let from = change.oldValue?.height, let to = change.newValue?.height, abs(to - from) > 100 else { return }
                print("PROBE \(name) \(place): height \(Int(from)) -> \(Int(to)), offset \(Int(scroll.contentOffset.y))")
            },
        ]
        for swipe in 1...10 {
            model.frames = [:]
            let before = counts(), start = scroll.contentOffset.y
            place = "swipe \(swipe)"
            scroll.delegate?.scrollViewWillBeginDragging?(scroll)
            for step in 1...20 {
                place = "swipe \(swipe) step \(step)"
                scroll.contentOffset.y -= 45
                try await Task.sleep(for: .milliseconds(20))
            }
            place = "swipe \(swipe) lifted"
            scroll.delegate?.scrollViewDidEndDragging?(scroll, willDecelerate: false)
            try await settle()
            let after = counts()
            let called = after.filter { $0.value != before[$0.key, default: 0] }.map { "\($0.key) +\($0.value - before[$0.key, default: 0])" }.sorted()
            let drawn = model.frames.filter { (0...844).contains($0.value) }.sorted { $0.key < $1.key }.map { "\($0.key) at \(Int($0.value))" }
            print("PROBE \(name) swipe \(swipe): offset \(Int(start)) -> \(Int(scroll.contentOffset.y)) of \(Int(scroll.contentSize.height)); \(called); noted \(drawn.prefix(6)) … \(drawn.suffix(2))")
        }
        watching = []
        window.isHidden = true
    }

    private func counts() -> [String: Int] { PerfCounters.shared.snapshot().filter { $0.key.hasPrefix("chat.end") || $0.key.hasPrefix("chat.scroll") || $0.key.contains("Rebuilt") } }

    private func find(_ view: UIView) -> UIScrollView? { (view as? UIScrollView) ?? view.subviews.lazy.compactMap { self.find($0) }.first }

    private func settle() async throws { for _ in 0..<30 { window?.layoutIfNeeded(); try await Task.sleep(for: .milliseconds(30)) } }

    private func scene() async throws -> UIWindowScene {
        for _ in 0..<50 {
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            if let shown = scenes.first(where: { [.foregroundActive, .foregroundInactive].contains($0.activationState) }) { return shown }
            try await Task.sleep(for: .milliseconds(100))
        }
        return try XCTUnwrap(nil, "no scene")
    }
}

@MainActor @Observable private final class ProbeModel {
    let tall: Int, tallFrom: Int
    @ObservationIgnored var frames: [Int: CGFloat] = [:]
    init(tall: Int, tallFrom: Int) { self.tall = tall; self.tallFrom = tallFrom }
}

private struct ProbeRow: View {
    let index: Int, model: ProbeModel
    var body: some View {
        Text("Row \(index). " + String(repeating: "The market opens at nine. ",
                                       count: index == model.tall ? 90 : (1 + index % 5) * (index >= model.tallFrom ? 10 : 1)))
            .font(.system(size: 17)).foregroundStyle(Color.black)
            .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { model.frames[index] = $0 }
    }
}

private struct ProbeChat: View {
    let model: ProbeModel
    var body: some View {
        ChatConversationScroll(isLoaded: true, updateToken: "60|0", scrollRequest: 0, rowCount: 60) { EmptyView() } content: {
            ForEach((0..<52).map(String.init), id: \.self) { ProbeRow(index: Int($0)!, model: model).chatRowPlace($0).chatTranscriptRow() }
        } latest: {
            ForEach((52..<60).map(String.init), id: \.self) { ProbeRow(index: Int($0)!, model: model).chatRowPlace($0) }
        }
        .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 100) }
        .safeAreaInset(edge: .bottom, spacing: 0) { Color.clear.frame(height: 98) }
        .background(Color.white)
    }
}

private struct OldProbeChat: View {
    let model: ProbeModel
    var body: some View {
        OldChatConversationScroll(isLoaded: true, updateToken: "60|0", scrollRequest: 0, rowCount: 60) { EmptyView() } content: {
            ForEach((0..<52).map(String.init), id: \.self) { ProbeRow(index: Int($0)!, model: model).oldChatTranscriptRow() }
        } latest: {
            ForEach((52..<60).map(String.init), id: \.self) { ProbeRow(index: Int($0)!, model: model) }
        }
        .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 100) }
        .safeAreaInset(edge: .bottom, spacing: 0) { Color.clear.frame(height: 98) }
        .background(Color.white)
    }
}
