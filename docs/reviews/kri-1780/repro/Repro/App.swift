// KRI-1780 standalone repro: a copy of ChatConversationScroll (main as of 58249dab1) with 14 short rows, a scene-ideas
// style card several screens tall at Accessibility XXXL, and a row below that loads late. `-variant` picks the layout:
//   main        the shipped LazyVStack + scrollTargetLayout + ScrollPosition(edge: .bottom)
//   fixed       main without .scrollTargetLayout()
//   ids         ScrollPosition(idType: String.self, edge: .bottom)
//   anchor      main + defaultScrollAnchor(.bottom, for: .sizeChanges)
//   noposition  no ScrollPosition binding; ScrollViewReader to the last row
//   split       the card drawn as one lazy row per part (KRI-1351 pattern)
//   comp        one onGeometryChange on a Group of all rows (turns out to build every row)
//   comp2       per-row geometry probes that correct the scroll offset when the reading row moves
//   vstack      an eager VStack for everything
//   hybrid      lazy history + eager newest rows (the fix)
//   block       one LazyVStack: lazy history rows, then the newest rows as one lazy child (an eager VStack inside it)
// `-rows N` sets the number of short rows; the Documents/scroll.log lists offsets, content heights, card moves and
// which short rows were built. Run: xcodegen && xcodebuild -project ScrollRepro.xcodeproj -scheme ScrollRepro
//   -destination 'platform=iOS Simulator,name=iPhone 17' test   (see ReproUITests for the steps)

import SwiftUI

@main
struct ReproApp: App {
    var body: some Scene {
        WindowGroup {
            if UserDefaults.standard.string(forKey: "scenario") != nil { AppRoot() } else { RootView() }
        }
    }
}

enum Variant: String { case main, fixed, ids, anchor, vstack, split, noposition, comp, comp2, hybrid, block }

enum ScrollLog {
    static let url = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("scroll.log")
    static let start = Date()
    static func write(_ line: String) {
        let text = String(format: "%7.3f ", Date().timeIntervalSince(start)) + line + "\n"
        if let handle = try? FileHandle(forWritingTo: url) { handle.seekToEndOfFile(); handle.write(Data(text.utf8)); try? handle.close() }
        else { try? Data(text.utf8).write(to: url) }
    }
}

let rowCount = Int(UserDefaults.standard.string(forKey: "rows") ?? "14") ?? 14

struct ShortRow: View {
    let i: Int
    var body: some View {
        let _ = ScrollLog.write("built m\(i)")
        Text(["sample.mov uploaded", "You: Suggest an edit.", "Kria: Your draft is ready.", "Shaping your video",
              "Direction locked.", "Your video is finishing", "Time depends on footage", "You can leave."][i % 8])
    }
}

struct RootView: View {
    let variant = Variant(rawValue: UserDefaults.standard.string(forKey: "variant") ?? "main") ?? .main
    @State private var picked: Set<Int> = []
    @State private var sent = false
    @State private var offset: CGFloat = 0
    @State private var size: CGFloat = 0
    @State private var log: [String] = []

    init() { try? FileManager.default.removeItem(at: ScrollLog.url) }

    var body: some View {
        ChatScroll(variant: variant, offset: $offset, size: $size, head: {
            ForEach(0..<rowCount, id: \.self) { i in ShortRow(i: i).id("m\(i)") }
            if sent { turn }
        }, tail: {
            if sent { newMessage } else { turn }
        }) {
            ForEach(0..<rowCount, id: \.self) { i in ShortRow(i: i).id("m\(i)").modifier(ReadingRow()) }
            if variant == .split {
                ForEach(cardParts.indices, id: \.self) { i in cardParts[i].id("part\(i)").padding(.top, i == 0 ? 0 : -12) }
            } else {
                turn
            }
            if sent { newMessage }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            VStack(spacing: 2) {
                Text("\(variant.rawValue) y=\(Int(offset)) h=\(Int(size))").font(.system(size: 14, weight: .bold).monospacedDigit())
                    .accessibilityIdentifier("debug-offset")
                Text("Header").font(.system(size: 14))
            }
            .dynamicTypeSize(.large)
            .frame(maxWidth: .infinity, minHeight: 113).background(.yellow.opacity(0.9))
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            HStack { Text("Composer"); Button("Send") { sent = true }.accessibilityIdentifier("send") }
                .dynamicTypeSize(.large).frame(maxWidth: .infinity, minHeight: 90).background(.gray.opacity(0.3))
        }
    }

    @ViewBuilder private var turn: some View {
        Text("You: make it punchy").id("user1")
        Text("Your video is ready.").id("ready")
        card.id("card")
            .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { old, new in
                ScrollLog.write(String(format: "card %.0f -> %.0f  d=%.0f", old, new, new - old))
            }
        LateRow().id("late")
    }

    private var newMessage: some View {
        Text("You: and add a title").id("user2").accessibilityIdentifier("user2")
    }

    /// The same card drawn as one lazy row per part (KRI-1351 pattern).
    private var cardParts: [AnyView] {
        var parts: [AnyView] = [AnyView(Text("Add scenes").font(.headline))]
        for i in 0..<3 { parts.append(AnyView(idea(i))) }
        parts.append(AnyView(Text("Each scene may make up to 2 generated pictures, about $0.04 each.")))
        parts.append(AnyView(Button("Make scenes") {}.buttonStyle(.borderedProminent).accessibilityIdentifier("make")))
        parts.append(AnyView(Button("Not now") {}.accessibilityIdentifier("not-now")))
        return parts.map { AnyView($0.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 16).padding(.vertical, 4).background(Color(white: 0.93))) }
    }

    private func idea(_ i: Int) -> some View {
        Button { if picked.contains(i) { picked.remove(i) } else { picked.insert(i) } } label: {
            VStack(alignment: .leading, spacing: 4) {
                Text((picked.contains(i) ? "☑︎ " : "☐ ") + "Idea \(i): the whole story of moving from a back four to a back three in the second half")
                Text("“we dropped the back four in the second half” · 0:12").foregroundStyle(.secondary)
                Text("A green pitch, eleven dots slide from 4-4-2 to 4-3-3 and a big title appears in the middle.")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12).background(.white, in: RoundedRectangle(cornerRadius: 16))
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("idea-\(i)")
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Add scenes").font(.headline)
            ForEach(0..<3) { i in
                Button { if picked.contains(i) { picked.remove(i) } else { picked.insert(i) } } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        Text((picked.contains(i) ? "☑︎ " : "☐ ") + "Idea \(i): the whole story of moving from a back four to a back three in the second half")
                        Text("“we dropped the back four in the second half” · 0:12").foregroundStyle(.secondary)
                        Text("A green pitch, eleven dots slide from 4-4-2 to 4-3-3 and a big title appears in the middle.")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12).background(.white, in: RoundedRectangle(cornerRadius: 16))
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("idea-\(i)")
            }
            Text("Each scene may make up to 2 generated pictures, about $0.04 each.")
            Button("Make scenes") {}.buttonStyle(.borderedProminent).accessibilityIdentifier("make")
            Button("Not now") {}.accessibilityIdentifier("not-now")
        }
        .padding(16)
        .background(Color(white: 0.93), in: RoundedRectangle(cornerRadius: 20))
    }
}

/// Mimics a row below the card that loads after it appears (FinishedEditSuggestionsView's .task).
struct LateRow: View {
    @State private var loaded = false
    var body: some View {
        VStack(alignment: .leading) {
            if loaded {
                ForEach(0..<3) { i in Text("Suggestion \(i)") }
            }
        }
        .task { try? await Task.sleep(for: .milliseconds(400)); loaded = true }
        .onDisappear { loaded = false }
    }
}

@MainActor final class AnchorBox {
    var offsetY: CGFloat = 0; var readingTop: CGFloat = 0; var userIsScrolling = false; var enabled = false
    var scroll: ((CGFloat) -> Void)?
    func rowMoved(old: CGRect, new: CGRect) {
        let delta = new.minY - old.minY
        guard enabled, userIsScrolling, abs(delta) > 0.5 else { return }
        guard old.minY <= readingTop + 20, old.maxY > readingTop else { return }
        ScrollLog.write(String(format: "COMP delta=%.0f offset=%.0f row=%.0f..%.0f top=%.0f", delta, offsetY, old.minY, old.maxY, readingTop))
        scroll?(offsetY + delta)
    }
}
extension EnvironmentValues { @Entry var anchorBox: AnchorBox? = nil }
struct ReadingRow: ViewModifier {
    @Environment(\.anchorBox) private var box
    func body(content: Content) -> some View {
        content.onGeometryChange(for: CGRect.self) { $0.frame(in: .named("chat-content")) } action: { old, new in
            box?.rowMoved(old: old, new: new)
        }
    }
}

/// A copy of ChatConversationScroll (main) with a switch for the candidate fix.
struct ChatScroll<Head: View, Tail: View, Content: View>: View {
    let variant: Variant
    @Binding var offset: CGFloat
    @Binding var size: CGFloat
    @ViewBuilder let head: () -> Head
    @ViewBuilder let tail: () -> Tail
    @ViewBuilder let content: () -> Content

    @State private var followsLatest = true
    @State private var userIsScrolling = false
    @State private var nearBottom = true
    @State private var scrollPosition: ScrollPosition
    init(variant: Variant, offset: Binding<CGFloat>, size: Binding<CGFloat>, @ViewBuilder head: @escaping () -> Head, @ViewBuilder tail: @escaping () -> Tail, @ViewBuilder content: @escaping () -> Content) {
        self.variant = variant; _offset = offset; _size = size; self.head = head; self.tail = tail; self.content = content
        _scrollPosition = State(initialValue: variant == .ids ? ScrollPosition(idType: String.self, edge: .bottom) : ScrollPosition(edge: .bottom))
    }
    @State private var heightFollows = 10
    @State private var box = AnchorBox()

    var body: some View {
        if variant == .noposition { readerBody } else { positionBody }
    }

    /// No ScrollPosition binding: ScrollViewReader to the last row's id, same single LazyVStack.
    private var readerBody: some View {
        ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                LazyVStack(alignment: .leading, spacing: 20) { content() }
                    .frame(maxWidth: 620, alignment: .leading)
                    .padding(.horizontal, 16).padding(.top, 20).padding(.bottom, 28)
                    .frame(maxWidth: .infinity)
            }
            .defaultScrollAnchor(.bottom, for: .initialOffset)
            .task { proxy.scrollTo("late", anchor: .bottom) }
            .onScrollGeometryChange(for: Bool.self) { geometry in
                geometry.contentSize.height + geometry.contentInsets.bottom - geometry.visibleRect.maxY < 80
            } action: { _, value in
                nearBottom = value
                if userIsScrolling { followsLatest = value } else if value { followsLatest = true }
            }
            .onScrollGeometryChange(for: CGPoint.self) { CGPoint(x: $0.contentOffset.y, y: $0.contentSize.height) } action: { old, new in
                offset = new.x; size = new.y
                ScrollLog.write(String(format: "y %.0f -> %.0f  h %.0f -> %.0f  scrolling=%@", old.x, new.x, old.y, new.y, userIsScrolling ? "1" : "0"))
            }
            .onScrollPhaseChange { _, phase in
                ScrollLog.write("phase \(phase)")
                userIsScrolling = phase == .tracking || phase == .interacting || phase == .decelerating
                if phase == .idle { followsLatest = nearBottom; heightFollows = 10 }
            }
            .onScrollGeometryChange(for: CGFloat.self) { $0.contentSize.height } action: { old, new in
                guard old != new, followsLatest, !userIsScrolling, heightFollows > 0 else { return }
                heightFollows -= 1
                proxy.scrollTo("late", anchor: .bottom)
            }
        }
    }

    private var positionBody: some View {
        ScrollView(showsIndicators: false) {
            stack
                .frame(maxWidth: 620, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.top, 20)
                .padding(.bottom, 28)
                .frame(maxWidth: .infinity)
                .coordinateSpace(.named("chat-content"))
        }
        .onScrollGeometryChange(for: CGPoint.self) { CGPoint(x: $0.contentOffset.y, y: $0.visibleRect.minY + $0.contentInsets.top) } action: { _, new in
            box.offsetY = new.x; box.readingTop = new.y
        }
        .environment(\.anchorBox, box)
        .onAppear {
            box.enabled = variant == .comp2
            let position = $scrollPosition
            box.scroll = { y in position.wrappedValue.scrollTo(y: y) }
        }
        .scrollPosition($scrollPosition)
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .defaultScrollAnchor(variant == .anchor ? .bottom : nil, for: .sizeChanges)
        .task { scrollToEnd() }
        .onScrollGeometryChange(for: Bool.self) { geometry in
            geometry.contentSize.height + geometry.contentInsets.bottom - geometry.visibleRect.maxY < 80
        } action: { _, value in
            nearBottom = value
            if userIsScrolling { followsLatest = value } else if value { followsLatest = true }
        }
        .onScrollGeometryChange(for: CGPoint.self) { CGPoint(x: $0.contentOffset.y, y: $0.contentSize.height) } action: { old, new in
            offset = new.x; size = new.y
            ScrollLog.write(String(format: "y %.0f -> %.0f  h %.0f -> %.0f  scrolling=%@", old.x, new.x, old.y, new.y, userIsScrolling ? "1" : "0"))
        }
        .onScrollPhaseChange { _, phase in
            ScrollLog.write("phase \(phase)")
            userIsScrolling = phase == .tracking || phase == .interacting || phase == .decelerating
            box.userIsScrolling = userIsScrolling
            if phase == .idle { followsLatest = nearBottom; heightFollows = 10 }
        }
        .onScrollGeometryChange(for: CGFloat.self) { $0.contentSize.height } action: { old, new in
            guard old != new, followsLatest, !userIsScrolling, heightFollows > 0 else { return }
            heightFollows -= 1
            scrollToEnd()
        }
        .overlay(alignment: .bottomTrailing) {
            if !followsLatest { Text("Latest").padding(8).background(.blue.opacity(0.2), in: Capsule()).padding(16) }
        }
    }

    @ViewBuilder private var stack: some View {
        switch variant {
        case .main, .split, .noposition, .comp2:
            LazyVStack(alignment: .leading, spacing: 20) { content() }.scrollTargetLayout()
        case .comp:
            LazyVStack(alignment: .leading, spacing: 20) {
                Group { content() }
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("chat-content")) } action: { old, new in
                        keepReadingRow(old: old, new: new)
                    }
            }.scrollTargetLayout()
        case .fixed, .anchor:
            LazyVStack(alignment: .leading, spacing: 20) { content() }
        case .ids:
            LazyVStack(alignment: .leading, spacing: 20) { content() }.scrollTargetLayout()
        case .vstack:
            VStack(alignment: .leading, spacing: 20) { content() }
        case .hybrid:
            VStack(alignment: .leading, spacing: 20) {
                LazyVStack(alignment: .leading, spacing: 20) { head() }.scrollTargetLayout()
                tail()
            }
        case .block:
            LazyVStack(alignment: .leading, spacing: 20) {
                head()
                VStack(alignment: .leading, spacing: 20) { tail() }
            }
            .scrollTargetLayout()
        }
    }

    /// The row at the reading line moved in the content because rows above it were re-measured: move the
    /// scroll by the same amount so it stays where the reader sees it.
    private func keepReadingRow(old: CGRect, new: CGRect) {
        let delta = new.minY - old.minY
        guard userIsScrolling, abs(delta) > 0.5 else { return }
        let top = box.readingTop
        guard old.minY <= top + 20, old.maxY > top else { return }
        ScrollLog.write(String(format: "COMP delta=%.0f offset=%.0f row=%.0f..%.0f top=%.0f", delta, box.offsetY, old.minY, old.maxY, top))
        scrollPosition.scrollTo(y: box.offsetY + delta)
    }

    private func scrollToEnd() {
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) { scrollPosition.scrollTo(edge: .bottom) }
    }
}
