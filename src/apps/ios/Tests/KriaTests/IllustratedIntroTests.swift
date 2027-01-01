import AVFoundation
import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1828: making, placing and switching the illustrated intro. The P numbers are those of "On the iPhone" in
/// docs/pipelines/illustrated-intro.md. `illustrated_intro.json` is what the real routes answered to these requests;
/// `test_illustrated_intro_iphone.py` checks that they still do.
@MainActor
final class IllustratedIntroTests: XCTestCase {
    private var defaults: UserDefaults!
    private let suite = "illustrated-intro-tests"

    override func setUp() {
        super.setUp()
        UserDefaults().removePersistentDomain(forName: suite)
        defaults = UserDefaults(suiteName: suite)
    }

    override func tearDown() {
        NativeEditorURLProtocol.handler = nil
        UserDefaults().removePersistentDomain(forName: suite)
        super.tearDown()
    }

    private let idea = IllustratedIntroIdea(id: "idea", name: "Gelato into street", line: "The gelato melts into ink.", title: "Lisboa",
                                            subtitle: "THE GELATO RUN", start: .init(mediaID: "clip-1", sourceS: 2), seconds: 3, estimateUSD: "0.30")
    private let words: [String: IllustratedIntroWords] = [
        "en": .init(title: "Lisboa", subtitle: "THE GELATO RUN"), "tr": .init(title: "Lizbon", subtitle: "DONDURMA PEŞİNDE"),
    ]

    private func recorded() throws -> [String: JSONValue] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "illustrated_intro", withExtension: "json"))
        return try JSONDecoder().decode([String: JSONValue].self, from: Data(contentsOf: url))
    }

    private func step(_ name: String) throws -> [String: JSONValue] { try XCTUnwrap(recorded()[name]?.objectValue, name) }

    private func answer<Answer: Decodable>(_ name: String, as type: Answer.Type = Answer.self) throws -> Answer {
        try JSONDecoder().decode(type, from: JSONEncoder().encode(XCTUnwrap(step(name)["answer"])))
    }

    /// Answers in memory and counts what was asked.
    private final class Server: IllustratedIntroClient, @unchecked Sendable {
        var listing = IllustratedIntroAnswer(intro: nil, canMake: true)
        var orders: [Result<IllustratedIntroTake, Error>] = []
        var looks: [(wish: String, another: Bool)] = []
        var states: [IllustratedIntroTake.State] = [.ready]
        var ordered: [(idea: IllustratedIntroIdea, tap: UUID)] = []
        var placed: [IllustratedIntroOrder] = []
        var switched: [String] = []
        var removals = 0

        func intro(itemID: String) async throws -> IllustratedIntroAnswer { listing }

        let ideas: IllustratedIntroIdeas
        let words: [String: IllustratedIntroWords]

        init(_ idea: IllustratedIntroIdea, _ words: [String: IllustratedIntroWords]) {
            ideas = .init(message: "Kria looked at your video.", ideas: [idea])
            self.words = words
        }

        func introIdeas(itemID: String, wish: String, another: Bool) async throws -> IllustratedIntroIdeas {
            looks.append((wish, another))
            return ideas
        }

        func makeIntro(itemID: String, _ idea: IllustratedIntroIdea, tap: UUID) async throws -> IllustratedIntroMade {
            ordered.append((idea, tap))
            let take = try orders.isEmpty ? .init(id: "take", state: .making) : orders.removeFirst().get()
            return .init(order: .init(takeID: take.id, placement: .insert, locale: "tr", words: words), state: take.state)
        }

        func introTake(itemID: String, takeID: String) async throws -> IllustratedIntroTake {
            .init(id: takeID, state: states.count > 1 ? states.removeFirst() : states[0])
        }

        func placeIntro(itemID: String, _ order: IllustratedIntroOrder) async throws -> IllustratedIntroAnswer {
            placed.append(order)
            listing = .init(intro: .init(groupID: "intro", placement: order.placement, takeID: order.takeID, locale: order.locale,
                                         locales: listing.intro?.locales ?? order.words.keys.sorted(), endsOnOpening: true), canMake: true)
            return listing
        }

        func switchIntro(itemID: String, locale: String) async throws -> IllustratedIntroAnswer {
            switched.append(locale)
            listing = .init(intro: listing.intro.map { .init(groupID: $0.groupID, placement: $0.placement, takeID: $0.takeID, locale: locale,
                                                            locales: $0.locales, endsOnOpening: $0.endsOnOpening) }, canMake: true)
            return listing
        }

        func removeIntro(itemID: String) async throws -> IllustratedIntroAnswer {
            removals += 1
            listing = .init(intro: nil, canMake: true)
            return listing
        }
    }

    private func coordinator(_ server: Server, consent: GeneratedMediaConsentAnswer = .granted, settles: Bool = true,
                             changed: @escaping () -> Void = {}) async -> IllustratedIntroCoordinator {
        let made = IllustratedIntroCoordinator(store: defaults, pollDelay: .milliseconds(1))
        made.configure(.init(client: server, itemID: "item", consent: { consent }, settle: { settles }, draftChanged: { changed() }))
        await made.load()
        return made
    }

    // MARK: The wire

    /// P1: every request goes to its own route with the body the real server took, and its answer is read whole.
    func testP1EachRequestSendsWhatTheServerWasRecordedWith() async throws {
        let api = NativeEditorTestSupport.api()
        let offered: IllustratedIntroIdeas = try answer("ideas"), made: IllustratedIntroMade = try answer("made")
        let first = try XCTUnwrap(offered.ideas.first), tap = try XCTUnwrap(UUID(uuidString: "00000000-0000-4000-8000-000000001828"))
        XCTAssertTrue(first.canMake)
        XCTAssertEqual(first.start, .init(mediaID: "clip-1", sourceS: 3, zoom: 2, centerX: 0.4, centerY: 0.6))
        XCTAssertEqual(made.order.words, ["en": .init(title: "Lisboa", subtitle: "The gelato run")])
        func sends<Answer: Decodable & Equatable>(_ name: String, _ send: () async throws -> Answer) async throws {
            let step = try step(name)
            var asked: (method: String?, path: String?, body: JSONValue) = (nil, nil, .null)
            NativeEditorURLProtocol.handler = { request in
                let sent = try? JSONDecoder().decode(JSONValue.self, from: NativeEditorTestSupport.bodyData(request))
                asked = (request.httpMethod, request.url?.path, sent ?? .null)
                return (Int(step["status"]?.numberValue ?? 0), try JSONEncoder().encode(step["answer"] ?? .null))
            }
            let got = try await send()
            XCTAssertEqual(asked.method, step["method"]?.stringValue, name)
            XCTAssertEqual(asked.path, "/plan-items/item/illustrated-intro" + (step["path"]?.stringValue ?? ""), name)
            XCTAssertEqual(asked.body, step["body"] ?? .null, name)
            XCTAssertEqual(got, try answer(name), name)
        }
        let order = made.order, take = order.takeID
        try await sends("none") { try await api.intro(itemID: "item") }
        try await sends("ideas") { try await api.introIdeas(itemID: "item", wish: "", another: false) }
        try await sends("made") { try await api.makeIntro(itemID: "item", first, tap: tap) }
        try await sends("making") { try await api.introTake(itemID: "item", takeID: take) }
        try await sends("ready") { try await api.introTake(itemID: "item", takeID: take) }
        try await sends("placed") { try await api.placeIntro(itemID: "item", order) }
        try await sends("switched") { try await api.switchIntro(itemID: "item", locale: "en") }
        try await sends("moved") { try await api.placeIntro(itemID: "item", .init(takeID: take, placement: .cover, locale: "en", words: [:])) }
        try await sends("removed") { try await api.removeIntro(itemID: "item") }
        let moved: IllustratedIntroAnswer = try answer("moved")
        XCTAssertEqual(moved.intro?.endsOnOpening, false)
        XCTAssertNil(IllustratedIntroWords(title: "  ", subtitle: "alone").body, "a language without a title is not sent")
    }

    // MARK: Paying

    /// P2: the ideas come by themselves and order nothing. An idea whose estimate cannot be read cannot be made.
    func testP2LookingOrdersNothing() async {
        let server = Server(idea, words), intro = await coordinator(server)
        XCTAssertTrue(intro.wantsIdeas)
        let answered = await intro.think()
        XCTAssertTrue(answered)
        XCTAssertFalse(intro.wantsIdeas, "one look is enough")
        _ = await intro.think(wish: "the tram melts")
        _ = await intro.think(another: true)
        XCTAssertEqual(server.looks.map(\.wish), ["", "the tram melts", ""])
        XCTAssertEqual(server.looks.map(\.another), [false, false, true])
        XCTAssertEqual(intro.ideas?.ideas, [idea])
        XCTAssertTrue(server.ordered.isEmpty)
        let odd = IllustratedIntroIdea(id: "odd", name: "", line: "", title: "", subtitle: "", start: idea.start, seconds: 3, estimateUSD: "soon")
        XCTAssertFalse(odd.canMake)
    }

    /// P3: without a yes to sending the picture nothing is ordered, and the idea stays for another try.
    func testP3ARefusedConsentOrdersNothing() async {
        for consent in [GeneratedMediaConsentAnswer.declined, .outOfDate, .unavailable] {
            let server = Server(idea, words), intro = await coordinator(server, consent: consent)
            _ = await intro.think()
            await intro.make(idea)
            XCTAssertTrue(server.ordered.isEmpty, "\(consent)")
            XCTAssertNil(intro.order, "\(consent)")
            XCTAssertNotNil(intro.ideas, "\(consent)")
            XCTAssertEqual(intro.problem == nil, consent == .declined, "\(consent)")
        }
    }

    /// P4: a clip the creator already has comes back finished, and waits to be added.
    func testP4AClipThatIsThereIsReadyAtOnce() async {
        let server = Server(idea, words)
        server.orders = [.success(.init(id: "earlier", state: .ready))]
        let intro = await coordinator(server)
        await intro.make(idea)
        XCTAssertEqual(intro.order?.takeID, "earlier")
        XCTAssertEqual(intro.orderState, .ready)
        XCTAssertTrue(server.placed.isEmpty)
    }

    /// P5: a tap without an answer is sent again as the same tap; after a refusal the ideas are asked for again.
    func testP5AnUnansweredTapIsRepeatedAndARefusedIdeaIsGone() async {
        let server = Server(idea, words), intro = await coordinator(server)
        server.orders = [.failure(APIError.offline), .success(.init(id: "take", state: .making))]
        _ = await intro.think()
        await intro.make(idea)
        XCTAssertNotNil(intro.problem)
        XCTAssertNotNil(intro.ideas)
        await intro.make(idea)
        XCTAssertEqual(server.ordered.count, 2)
        XCTAssertEqual(Set(server.ordered.map(\.tap)).count, 1)
        XCTAssertEqual(intro.order?.takeID, "take")
        XCTAssertNil(intro.problem)

        let refusing = Server(idea, words), refused = await coordinator(refusing)
        refused.dropOrder()
        refusing.orders = [.failure(CutawayProblem.refused(code: "intro_quote_changed", message: "The price changed."))]
        _ = await refused.think()
        await refused.make(idea)
        XCTAssertEqual(refused.problem, "The price changed.")
        XCTAssertNil(refused.ideas)
    }

    // MARK: Waiting and placing

    /// P15: while the picture of the next opening is read, the one before is gone; an answer that comes too late is dropped.
    func testP15APictureIsNeverShownForAnotherOpening() async {
        @MainActor final class SlowReader {
            var waiting: [FramePoint: CheckedContinuation<UIImage?, Never>] = [:]
            func read(_ point: FramePoint) async -> UIImage? { await withCheckedContinuation { waiting[point] = $0 } }
            func wait(for point: FramePoint) async { while waiting[point] == nil { await Task.yield() } }
            func answer(_ point: FramePoint, _ image: UIImage) { waiting.removeValue(forKey: point)?.resume(returning: image) }
        }
        let file = URL(fileURLWithPath: "/clip.mp4"), a = FramePoint(url: file, time: 1), b = FramePoint(url: file, time: 2)
        let imageA = UIImage(), imageB = UIImage(), picture = FramePicture(), reader = SlowReader()

        let first = Task { await picture.load(a, read: reader.read) }
        await reader.wait(for: a)
        reader.answer(a, imageA)
        await first.value
        XCTAssertTrue(picture.image(of: a) === imageA)

        let second = Task { await picture.load(b, read: reader.read) }
        await reader.wait(for: b)
        XCTAssertNil(picture.image(of: b), "nothing of A under B's title while B is read")
        reader.answer(b, imageB)
        await second.value
        XCTAssertTrue(picture.image(of: b) === imageB)
        XCTAssertNil(picture.image(of: a))

        // She goes to A and back to B before A is read: SwiftUI cancels A's task.
        let late = Task { await picture.load(a, read: reader.read) }
        await reader.wait(for: a)
        late.cancel()
        reader.answer(a, imageA)
        await late.value
        XCTAssertTrue(picture.image(of: b) === imageB, "the late picture of A replaces nothing")
    }

    /// P6, P7: the clip and her words survive a closed editor, and the clip waits until she adds it.
    func testP6P7TheClipAndTheWordsWaitForHer() async {
        let server = Server(idea, words)
        server.states = [.making]
        let first = await coordinator(server)
        await first.make(idea)
        XCTAssertEqual(first.orderState, .making)
        first.clear()

        server.states = [.making, .ready]
        var reads = 0
        let again = await coordinator(server) { reads += 1 }
        await again.waitForIdle()
        XCTAssertEqual(again.order, .init(takeID: "take", placement: .insert, locale: "tr", words: words))
        XCTAssertEqual(again.orderState, .ready)
        XCTAssertTrue(server.placed.isEmpty, "a finished clip never places itself")
        await again.place()
        XCTAssertEqual(server.placed.map(\.words), [words])
        XCTAssertEqual(again.intro?.locale, "tr")
        XCTAssertNil(again.order)
        XCTAssertEqual(reads, 1, "the editor reads the draft the server wrote")

        let later = await coordinator(server)
        XCTAssertNil(later.order, "a placed clip is not offered again")
        XCTAssertEqual(server.ordered.count, 1)
    }

    /// P7: a clip that failed cannot be placed, and she can put it aside.
    func testP7AFailedClipIsNeverPlaced() async {
        let server = Server(idea, words)
        server.states = [.failed]
        let intro = await coordinator(server)
        await intro.make(idea)
        await intro.waitForIdle()
        XCTAssertEqual(intro.orderState, .failed)
        await intro.place()
        XCTAssertTrue(server.placed.isEmpty)
        intro.dropOrder()
        XCTAssertNil(intro.order)
    }

    /// P8: what the phone could not store stops the change, and nothing is sent.
    func testP8AnEditThatCannotBeStoredStopsTheChange() async throws {
        let server = Server(idea, words)
        server.listing = try answer("placed")
        var reads = 0
        let intro = await coordinator(server, settles: false) { reads += 1 }
        _ = await intro.think()
        await intro.make(idea)
        await intro.show(locale: "tr")
        await intro.move(to: .cover)
        await intro.remove()
        XCTAssertTrue(server.looks.isEmpty && server.ordered.isEmpty)
        XCTAssertTrue(server.switched.isEmpty && server.placed.isEmpty && server.removals == 0)
        XCTAssertNotNil(intro.problem)
        XCTAssertNil(intro.step)
        XCTAssertEqual(reads, 0)
    }

    /// P10: another language and the other place cost nothing: Kria does not look again and nothing is ordered.
    func testP10LanguageAndPlaceAskForNoPrice() async throws {
        let server = Server(idea, words)
        server.listing = try answer("placed")
        let intro = await coordinator(server)
        await intro.show(locale: "en")
        XCTAssertTrue(server.switched.isEmpty, "the language in the video is not sent again")
        await intro.show(locale: "tr")
        await intro.move(to: .cover)
        XCTAssertEqual(server.switched, ["tr"])
        XCTAssertEqual(server.placed, [.init(takeID: "@take@", placement: .cover, locale: "tr", words: [:])], "her words in the video stay")
        XCTAssertTrue(server.looks.isEmpty)
        XCTAssertTrue(server.ordered.isEmpty)
    }

    /// P12: nothing is offered where none can be made, and an intro that is there can still be taken out.
    func testP12NothingIsOfferedWhereNoneCanBeMade() async throws {
        let server = Server(idea, words)
        server.listing = .init(intro: nil, canMake: false)
        let none = await coordinator(server)
        XCTAssertFalse(none.isOffered)
        let placed: IllustratedIntroAnswer = try answer("placed")
        server.listing = .init(intro: placed.intro, canMake: false)
        let one = await coordinator(server)
        XCTAssertTrue(one.isOffered)
        XCTAssertFalse(IllustratedIntroCoordinator(store: defaults).isOffered, "before the server answered")
    }

    // MARK: The pictures

    /// The first picture on screen is cut as `illustrated_intro._window` cuts it.
    func testTheFirstPictureIsCutAsTheServerCutsIt() {
        let tall = IllustratedIntroFraming.window(size: .init(width: 1080, height: 1920), canvasAspect: 9.0 / 16, zoom: 2, centerX: 0, centerY: 0.5)
        XCTAssertEqual(tall.minX, 0, accuracy: 1e-9)
        XCTAssertEqual(tall.minY, 0.25, accuracy: 1e-9)
        XCTAssertEqual(tall.width, 0.5, accuracy: 1e-9)
        let wide = IllustratedIntroFraming.window(size: .init(width: 1920, height: 1080), canvasAspect: 9.0 / 16, zoom: 1, centerX: 1, centerY: 0.5)
        XCTAssertEqual(wide.width, 81.0 / 256, accuracy: 1e-9)
        XCTAssertEqual(wide.maxX, 1, accuracy: 1e-9)
        XCTAssertEqual(wide.height, 1, accuracy: 1e-9)
    }

    /// P9: the phone gives the saved colors to the row the server gave them to.
    func testP9TheColorsBelongToTheRowTheServerColored() throws {
        for (name, lane, row) in [("colored_insert", "timeline_slots", "@colored_insert@"), ("colored_cover", "visual_blocks", "@intro@-picture")] {
            let step = try step(name)
            let grade = try JSONDecoder().decode(ClipGrade.self, from: JSONEncoder().encode(XCTUnwrap(step["grade"])))
            XCTAssertEqual(NativeEditorRenderCompiler.clipGrades(step["groups"]?.arrayValue), [.init(lane: lane, row: row): grade], name)
        }
        XCTAssertTrue(NativeEditorRenderCompiler.clipGrades(nil).isEmpty)
        let later: [JSONValue] = [.string("?"), .object(["version": .number(9), "children": .array([])]), .object(["version": .number(1)])]
        XCTAssertTrue(NativeEditorRenderCompiler.clipGrades(later).isEmpty, "a record it does not know colors nothing")
    }

    /// P9: the exported frames. The colored intro is warm, in either place, and her own clip after it stays gray.
    func testP9OnlyTheIntroIsColoredInTheExportedVideo() async throws {
        typealias Render = ClipDimRenderTests
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appendingPathComponent("gray.mp4")
        try await Render.writeVideo(file, seconds: 2, red: 0.5, green: 0.5, blue: 0.5)
        let length = try await AVURLAsset(url: file).load(.duration).seconds
        func source(_ index: Int, _ id: String) throws -> ResolvedEditorSource {
            ResolvedEditorSource(clipIndex: index, mediaID: id,
                asset: MediaAsset(id: id, relativePath: file.lastPathComponent, fingerprint: try SHA256Fingerprinter().fingerprint(file: file),
                    duration: length, naturalSize: MediaSize(width: Double(Render.width), height: Double(Render.height))), url: file)
        }
        func slot(_ id: String, _ index: Int) -> JSONValue {
            .object(["slot_id": .string(id), "clip_index": .number(Double(index)), "in_s": .number(0), "duration_s": .number(1), "source_duration_s": .number(length)])
        }
        let compiler = try NativeEditorRenderCompiler(fontDirectory: XCTUnwrap(Bundle.main.url(forResource: "fonts", withExtension: nil)))
        for name in ["colored_insert", "colored_cover"] {
            let covers = name == "colored_cover", row = "@intro@-picture"
            var sections: [String: JSONValue] = [
                "effect_groups": try XCTUnwrap(step(name)["groups"]),
                "timeline_slots": .array([slot(covers ? "hers-0" : "@colored_insert@", 0), slot("hers", 1)]),
            ]
            if covers {
                sections["visual_blocks"] = .array([.object([
                    "id": .string(row), "kind": .string("media"), "media_kind": .string("video"), "asset_id": .string("clip"), "display_mode": .string("fullscreen"),
                    "start_s": .number(0), "end_s": .number(1), "trim_start_s": .number(0), "z": .number(10),
                    "transform": .object(["fit_mode": .string("cover")]),
                ])])
            }
            let saved = DraftSnapshot(draftID: "fixture", itemID: "fixture", variantKey: "guided_story", draftRevision: 0, snapshotHash: "", etag: "",
                baseJobID: nil, baseGenerationID: nil, snapshot: ["editor_payload": .object(["sections": .object(sections)])], canUndo: false, createdAt: .now)
            let session = NativeEditorSession(draft: saved.editorDraft(projectID: UUID()))
            let program = try compiler.compile(document: session.document, clips: session.timelineClips, items: session.timelineItems,
                sources: [0: source(0, "first"), 1: source(1, "second")],
                mediaSources: covers ? ["visual:\(row):\(row)": source(-1, "clip")] : [:], deviceCaptions: true)
            XCTAssertTrue(program.recipe.effectiveCapabilities.contains(.clipGrade), name)
            let output = folder.appendingPathComponent("\(name).mp4")
            _ = try await AVFoundationLocalExporter(stateStore: FileExportStateStore(directory: folder.appendingPathComponent("state-\(name)")), branding: .none)
                .export(recipe: program.recipe, assetURLs: program.assetURLs, outputURL: output)
            /// How much redder than blue the middle of the frame is.
            func warmth(at seconds: Double) async throws -> Int {
                let frame = try await Render.frame(of: output, at: seconds), i = (frame.height / 2 * frame.width + frame.width / 2) * 4
                return Int(frame.bytes[i + 2]) - Int(frame.bytes[i])
            }
            let intro = try await warmth(at: 0.5), hers = try await warmth(at: 1.5)
            XCTAssertGreaterThan(intro, 15, name)
            XCTAssertLessThan(abs(hers), 6, name)
        }
    }
}
