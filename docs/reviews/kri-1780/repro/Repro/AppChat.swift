// KRI-1780 follow-up: the two cases the full UI regression of d66e7e56a failed, against a copy of the app's
// ChatConversationScroll as of that commit (lazy history + eager newest rows). `-scenario` picks the case:
//   reader  CreationUITests.testIncomingResponseDoesNotPullReaderFromScrolledHistory: long history, the video type
//           row leads the transcript; the reader scrolls up, then the reply arrives and the video type row goes away.
//   editor  SceneChatUITests Turkish largest-text case after "Not now": idea 1's edit turns the tall ideas card into
//           the short prompt editor, which focuses its field; Save must be in view above the composer.
// `-mode` picks where the scroll-target layout sits:
//   main     one LazyVStack for every row, the target layout on it (main before KRI-1780)
//   outer    the PR at d66e7e56a: one target layout around the video type row, the lazy history (one target) and
//            each newest row
//   outerid  outer, with an id on the lazy history so a scroll position can name it
//   history  the target layout on the lazy history only; the video type row and the newest rows are not targets
//   historylead  the video type row first inside the lazy history, the target layout on the lazy history only
//   both     historylead, plus a second target layout on the newest rows (the PR at 3a9db196c)
//   nested   outer, plus a target layout of its own on the lazy history
//   outerlead  outer, with the video type row first inside the lazy history
//   block    main's single LazyVStack, with the newest rows drawn as one lazy child (an eager VStack inside it)
//   blocktarget  block, with a scroll-target layout of its own on the newest rows (so scrollTo(id:) finds them)
// `-scenario reader` also has the composer's jump back to a question (`ChatQuestionJump`): New goes to a newest row,
// Old to an older one. `-jumpvia` picks how: position (scrollPosition.scrollTo(id:), the app before), proxy (a
// ScrollViewReader), proxy2 (through the newest rows' block, then to the row), app (the fix: a newest row through
// the block, an older one by the scroll position, then a ScrollViewReader pass once the row is drawn).
// The editor's sizes match the app's at Accessibility XXXL with the keyboard up, but its Save stays in view in every
// mode: the app's longer prompt field is what the keyboard's focus scroll brings in (see the write-up).

import SwiftUI

enum TargetMode: String { case main, outer, outerid, history, historylead, both, nested, outerlead, block, blocktarget }

struct AppRoot: View {
    let mode = TargetMode(rawValue: UserDefaults.standard.string(forKey: "mode") ?? "outer") ?? .outer
    let scenario = UserDefaults.standard.string(forKey: "scenario") ?? "reader"

    var body: some View {
        if scenario == "editor" { EditorScenario(mode: mode) } else { ReaderScenario(mode: mode) }
    }
}

struct ChatRow: Identifiable, Equatable {
    let id: String
    let text: String
}

/// The app's `ChatConversationScroll` (d66e7e56a) with `mode` for the target layout. Kria styling and `Perf` left out.
struct AppScroll<Leading: View, Content: View, Latest: View>: View {
    let mode: TargetMode
    let updateToken: String
    let scrollRequest: Int
    var dismissKeyboard: () -> Void = {}
    let hasOlderRows: Bool
    var jumpID: String? = nil
    @ViewBuilder let leading: () -> Leading
    @ViewBuilder let content: () -> Content
    @ViewBuilder let latest: () -> Latest

    init(mode: TargetMode, updateToken: String, scrollRequest: Int, dismissKeyboard: @escaping () -> Void = {},
         hasOlderRows: Bool, jumpID: String? = nil, @ViewBuilder leading: @escaping () -> Leading, @ViewBuilder content: @escaping () -> Content,
         @ViewBuilder latest: @escaping () -> Latest) {
        self.mode = mode
        self.updateToken = updateToken
        self.scrollRequest = scrollRequest
        self.dismissKeyboard = dismissKeyboard
        self.hasOlderRows = hasOlderRows
        self.jumpID = jumpID
        self.leading = leading
        self.content = content
        self.latest = latest
    }

    @State private var followsLatest = true
    @State private var userIsScrolling = false
    @State private var nearBottom = true
    @State private var scrollPosition = ScrollPosition(edge: .bottom)
    @State private var heightFollows = AppHeightFollowBudget()

    /// `-jumpvia proxy`: the question jump goes through a ScrollViewReader instead of the scroll position.
    private let jumpVia = UserDefaults.standard.string(forKey: "jumpvia") ?? "position"

    var body: some View {
        ScrollViewReader { proxy in scroll(proxy) }
    }

    private func scroll(_ proxy: ScrollViewProxy) -> some View {
        ScrollView(showsIndicators: false) {
            transcript
                .frame(maxWidth: 620, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.top, 20)
                .padding(.bottom, 28)
                .frame(maxWidth: .infinity)
        }
        .scrollPosition($scrollPosition)
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .task {
            heightFollows.refill()
            scrollToEnd()
        }
        .scrollDismissesKeyboard(.interactively)
        .simultaneousGesture(TapGesture().onEnded(dismissKeyboard))
        .onScrollGeometryChange(for: Bool.self) { geometry in
            geometry.contentSize.height + geometry.contentInsets.bottom - geometry.visibleRect.maxY < 80
        } action: { _, value in
            nearBottom = value
            if userIsScrolling {
                followsLatest = value
            } else if value {
                followsLatest = true
            }
        }
        .onScrollPhaseChange { _, phase in
            userIsScrolling = phase == .tracking || phase == .interacting || phase == .decelerating
            if phase == .idle {
                followsLatest = nearBottom
                heightFollows.refill()
            }
        }
        .onScrollGeometryChange(for: AppBottomLayout.self) { geometry in
            AppBottomLayout(height: geometry.contentSize.height, inset: geometry.contentInsets.bottom,
                            viewport: geometry.containerSize.height)
        } action: { old, new in
            guard followsLatest, !userIsScrolling else { return }
            let viewportChanged = old.inset != new.inset || old.viewport != new.viewport
            guard viewportChanged || (old.height != new.height && heightFollows.take()) else { return }
            scrollToEnd()
        }
        .onChange(of: AppConversationUpdate(token: updateToken, request: scrollRequest)) { old, new in
            heightFollows.refill()
            if old.request != new.request {
                followsLatest = true
                scrollToEnd()
            } else if followsLatest && !userIsScrolling {
                scrollToEnd()
            }
        }
        .onChange(of: jumpID) { _, id in
            guard let id else { return }
            followsLatest = false
            let target = id.components(separatedBy: "#")[0]
            switch jumpVia {
            case "proxy": proxy.scrollTo(target, anchor: .top)
            case "app":
                // The app (ChatConversationScroll): a row among the newest is reached through their block.
                // A lazy stack places a row it has not drawn by its guess of the rows above; a second pass, once the
                // first has drawn the rows around the target, lands on it.
                if Int(target.dropFirst()).map({ $0 >= 32 }) == true {
                    proxy.scrollTo("chat-newest", anchor: .top)
                } else {
                    scrollPosition.scrollTo(id: target, anchor: .top)
                }
                Task { @MainActor in proxy.scrollTo(target, anchor: .top) }
            case "proxy2":
                // The newest rows are one lazy child: bring it in first so its rows exist, then go to the row.
                proxy.scrollTo("chat-newest", anchor: .top)
                Task { @MainActor in proxy.scrollTo(target, anchor: .top) }
            default: scrollPosition.scrollTo(id: target, anchor: .top)
            }
        }
        .overlay(alignment: .bottomTrailing) {
            if !followsLatest {
                Button("Latest") {
                    followsLatest = true
                    scrollToEnd()
                }
                .padding(.horizontal, 16).frame(minHeight: 44).background(.blue.opacity(0.2), in: Capsule())
                .accessibilityIdentifier("chat-jump-to-latest")
                .padding(16)
            }
        }
    }

    @ViewBuilder private var transcript: some View {
        switch mode {
        case .main:
            LazyVStack(alignment: .leading, spacing: 20) {
                leading()
                content()
                latest()
            }
            .scrollTargetLayout()
        case .outer:
            VStack(alignment: .leading, spacing: 20) {
                leading()
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) { content() }
                }
                latest()
            }
            .scrollTargetLayout()
        case .outerid:
            VStack(alignment: .leading, spacing: 20) {
                leading()
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) { content() }.id("history")
                }
                latest()
            }
            .scrollTargetLayout()
        case .history:
            VStack(alignment: .leading, spacing: 20) {
                leading()
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) { content() }.scrollTargetLayout()
                }
                latest()
            }
        case .historylead:
            VStack(alignment: .leading, spacing: 20) {
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        leading()
                        content()
                    }
                    .scrollTargetLayout()
                } else {
                    leading()
                }
                latest()
            }
        case .both:
            VStack(alignment: .leading, spacing: 20) {
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        leading()
                        content()
                    }
                    .scrollTargetLayout()
                } else {
                    leading()
                }
                VStack(alignment: .leading, spacing: 20) { latest() }.scrollTargetLayout()
            }
        case .nested:
            VStack(alignment: .leading, spacing: 20) {
                leading()
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) { content() }.scrollTargetLayout()
                }
                latest()
            }
            .scrollTargetLayout()
        case .block:
            LazyVStack(alignment: .leading, spacing: 20) {
                leading()
                content()
                VStack(alignment: .leading, spacing: 20) { latest() }.id("chat-newest")
            }
            .scrollTargetLayout()
        case .blocktarget:
            LazyVStack(alignment: .leading, spacing: 20) {
                leading()
                content()
                VStack(alignment: .leading, spacing: 20) { latest() }.scrollTargetLayout()
            }
            .scrollTargetLayout()
        case .outerlead:
            VStack(alignment: .leading, spacing: 20) {
                if hasOlderRows {
                    LazyVStack(alignment: .leading, spacing: 20) {
                        leading()
                        content()
                    }
                } else {
                    leading()
                }
                latest()
            }
            .scrollTargetLayout()
        }
    }

    private func scrollToEnd() {
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction) { scrollPosition.scrollTo(edge: .bottom) }
    }
}

private struct AppBottomLayout: Equatable {
    let height: CGFloat
    let inset: CGFloat
    let viewport: CGFloat
}

private struct AppConversationUpdate: Equatable {
    let token: String
    let request: Int
}

final class AppHeightFollowBudget {
    private var remaining = 10
    func take() -> Bool {
        guard remaining > 0 else { return false }
        remaining -= 1
        return true
    }
    func refill() { remaining = 10 }
}

private func split(_ rows: [ChatRow]) -> (history: ArraySlice<ChatRow>, latest: ArraySlice<ChatRow>) {
    let start = max(0, rows.count - 8)
    return (rows[..<start], rows[start...])
}

private struct Bubble: View {
    let row: ChatRow
    var body: some View {
        Text(row.text)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(white: 0.95), in: RoundedRectangle(cornerRadius: 16))
            .accessibilityIdentifier(row.id)
    }
}

private struct Header: View {
    let status: String
    var body: some View {
        Text(status).font(.system(size: 14, weight: .bold)).dynamicTypeSize(.large)
            .accessibilityIdentifier("status")
            .frame(maxWidth: .infinity, minHeight: 113).background(.yellow.opacity(0.9))
    }
}

/// Long history; Send starts a slow reply. When it arrives the video type row above the history goes away.
struct ReaderScenario: View {
    let mode: TargetMode
    @State private var rows: [ChatRow] = (0..<40).map { ChatRow(id: "m\($0)", text: "Long conversation message number \($0)") }
    @State private var footage = true
    @State private var request = 0
    @State private var status = "waiting"
    @State private var jump: String?

    var body: some View {
        let parts = split(rows)
        AppScroll(mode: mode, updateToken: rows.map(\.id).joined(separator: "|") + "|\(footage)", scrollRequest: request,
                  hasOlderRows: !parts.history.isEmpty, jumpID: jump) {
            if footage {
                Text("Video type: Montage").frame(maxWidth: .infinity, minHeight: 60, alignment: .leading)
                    .background(Color(white: 0.9), in: RoundedRectangle(cornerRadius: 12))
                    .accessibilityIdentifier("video-type-row")
            }
        } content: {
            ForEach(parts.history) { Bubble(row: $0).id($0.id) }
        } latest: {
            ForEach(parts.latest) { Bubble(row: $0).id($0.id) }
        }
        .safeAreaInset(edge: .top, spacing: 0) { Header(status: status) }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            HStack {
                Button("Send clips") { send() }
                    .frame(maxWidth: .infinity, minHeight: 90).background(.gray.opacity(0.3))
                    .accessibilityIdentifier("send-clips")
                Button("New") { jump = "m36#\(UUID())" }.frame(minHeight: 90).accessibilityIdentifier("jump-latest")
                Button("Old") { jump = "m10#\(UUID())" }.frame(minHeight: 90).accessibilityIdentifier("jump-history")
            }
        }
    }

    private func send() {
        rows.append(ChatRow(id: "sent", text: "You: here are my clips"))
        request += 1
        Task {
            try? await Task.sleep(for: .seconds(15))
            footage = false
            rows.append(ChatRow(id: "reply", text: "Kria: Open on the laugh and keep the pacing quick."))
            status = "arrived"
        }
    }
}

/// The scene ideas card at the end of a short chat; an idea's edit turns it into the prompt editor (no animation:
/// the UI test reduces motion).
struct EditorScenario: View {
    let mode: TargetMode
    @State private var editing: Int?
    @State private var picked: Set<Int> = []
    @State private var request = 0
    @State private var prompt = ""
    @State private var composer = ""
    @FocusState private var composerFocused: Bool
    private let rows: [ChatRow] = [
        ChatRow(id: "u1", text: "You: Bir montaj yap"), ChatRow(id: "r1", text: "clip-1.mov"), ChatRow(id: "r2", text: "clip-2.mov"),
        ChatRow(id: "r3", text: "clip-3.mov"), ChatRow(id: "k1", text: "Kria: Videon hazır."),
    ]

    var body: some View {
        let parts = split(rows + [ChatRow(id: "card", text: "")])
        AppScroll(mode: mode, updateToken: rows.map(\.id).joined(separator: "|"), scrollRequest: request,
                  dismissKeyboard: { composerFocused = false }, hasOlderRows: !parts.history.isEmpty) {
            EmptyView()
        } content: {
            ForEach(parts.history) { row($0) }
        } latest: {
            ForEach(parts.latest) { row($0) }
            LateRow()
        }
        .onChange(of: editing) { _, value in if value != nil { request += 1 } }
        // The app's sizes at Accessibility XXXL on an iPhone 17 Pro (CI recording of d66e7e56a): the header ends at
        // ~217 pt, the composer with its "see the question" bar is ~134 pt tall.
        .safeAreaInset(edge: .top, spacing: 0) { Header(status: editing == nil ? "picking" : "editing").frame(minHeight: 155) }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 8) {
                Text("↑ Soruyu gör").frame(maxWidth: .infinity, minHeight: 40, alignment: .leading).dynamicTypeSize(.xxxLarge)
                HStack {
                    TextField("Yanıtını yaz", text: $composer).focused($composerFocused)
                    Button("Send") {}
                }
                .dynamicTypeSize(.xxxLarge)
                .frame(minHeight: 50)
            }
            // 174 pt over the simulator's 233 pt keyboard leaves the 192 pt window the app had over its taller one.
            .padding(.horizontal, 16).padding(.vertical, 12).frame(maxWidth: .infinity, minHeight: 174, alignment: .top)
            .background(.gray.opacity(0.3))
        }
    }

    @ViewBuilder private func row(_ row: ChatRow) -> some View {
        if row.id == "card" {
            Group { if let editing { editor(editing) } else { ideas } }.id(row.id)
        } else {
            Bubble(row: row).id(row.id)
        }
    }

    private let titles = [
        "Geri dörtlüden üçlü savunmaya geçişin bütün hikâyesi, ikinci yarıda",
        "Topa sahip olmanın %68'i ve «الاستحواذ» kelimesinin hikâyesi",
        "4-3-3 değişikliği: kenar oyuncuları içeri kayıyor ve orta saha büyüyor",
    ]

    private let prompts = [
        "Yeşil bir saha, on bir nokta 4-4-2'den 4-3-3'e kayıyor; kenar oyuncuları içeri giriyor, orta saha büyüyor ve üstte bir başlık",
        "Topa sahip olma yüzdesi büyük harflerle ekranda, altında «الاستحواذ» kelimesi ve kısa bir açıklama",
        "Kenar oyuncularının içeri kaydığı ve orta sahanın büyüdüğü bir taktik tahtası",
    ]

    private var ideas: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Sahne ekle").font(.headline)
            ForEach(0..<3) { i in
                HStack(alignment: .top) {
                    Button { if picked.contains(i) { picked.remove(i) } else { picked.insert(i) } } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            Text((picked.contains(i) ? "☑︎ " : "☐ ") + titles[i])
                            Text("“ikinci yarıda geri dörtlüyü bıraktık” · 0:12").foregroundStyle(.secondary)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("idea-\(i)")
                    Button { prompt = prompts[i]; editing = i } label: { Image(systemName: "pencil").frame(minWidth: 44, minHeight: 44) }
                        .accessibilityLabel("Düzenle")
                        .accessibilityIdentifier("idea-\(i)-edit")
                }
                .padding(12).background(.white, in: RoundedRectangle(cornerRadius: 16))
            }
            Text("Kria her sahne için en fazla 2 görsel yapabilir, tanesi yaklaşık 0,04 $.")
            Button("Sahne yap") {}.buttonStyle(.borderedProminent).frame(maxWidth: .infinity).accessibilityIdentifier("make")
            Button("Şimdi değil") {}.frame(maxWidth: .infinity, minHeight: 44).accessibilityIdentifier("not-now")
        }
        .padding(16)
        .background(Color(white: 0.93), in: RoundedRectangle(cornerRadius: 20))
    }

    private func editor(_ index: Int) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(titles[index]).font(.headline)
            Text("“ikinci yarıda geri dörtlüyü bıraktık” · 0:12").foregroundStyle(.secondary)
            PromptField(text: $prompt)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { cancel; save }
                VStack(spacing: 8) { save; cancel }
            }
        }
        .padding(16)
        .background(Color(white: 0.93), in: RoundedRectangle(cornerRadius: 20))
    }

    private var save: some View {
        Button("Kaydet") { editing = nil }.buttonStyle(.borderedProminent).frame(maxWidth: .infinity)
            .accessibilityIdentifier("editor-save")
    }

    private var cancel: some View {
        Button("Vazgeç") { editing = nil }.frame(minHeight: 44).accessibilityIdentifier("editor-cancel")
    }
}

/// `ScenePromptField`: a vertical field that takes focus when it appears.
private struct PromptField: View {
    @Binding var text: String
    @FocusState private var focused: Bool
    var body: some View {
        TextField("Sahne ne göstermeli?", text: $text, axis: .vertical)
            .lineLimit(3...8)
            .focused($focused)
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.white, in: RoundedRectangle(cornerRadius: 16))
            .accessibilityIdentifier("editor-field")
            .onAppear { focused = true }
    }
}
