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

    private let asked = IllustratedIntroRequest(
        placement: .insert,
        start: .init(mediaID: "clip-1", sourceS: 2, zoom: 1.91, centerX: 0.55, centerY: 0.52),
        look: .init(sourceObject: "the gelato cup", texture: "melting swirl", medium: "loose blue ink lines", destination: "a steep Lisbon street"))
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
        var made: String?
        var orders: [Result<IllustratedIntroTake, Error>] = []
        var states: [IllustratedIntroTake.State] = [.ready]
        var ordered: [(IllustratedIntroRequest, IllustratedIntroQuote)] = []
        var placed: [IllustratedIntroOrder] = []
        var switched: [String] = []
        var quotes = 0, removals = 0

        func intro(itemID: String) async throws -> IllustratedIntroAnswer { listing }

        func quoteIntro(itemID: String, _ request: IllustratedIntroRequest) async throws -> IllustratedIntroQuote {
            quotes += 1
            return .init(version: 1, attempt: 0, seconds: 3, estimateUSD: 0.3, approvedDigest: "digest-\(quotes)", takeID: made)
        }

        func orderIntro(itemID: String, _ request: IllustratedIntroRequest, quote: IllustratedIntroQuote) async throws -> IllustratedIntroTake {
            ordered.append((request, quote))
            return try orders.isEmpty ? .init(id: "take", state: .making) : orders.removeFirst().get()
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
        let quote: IllustratedIntroQuote = try answer("quoted"), take: IllustratedIntroTake = try answer("ordered")
        XCTAssertEqual(quote, .init(version: 1, attempt: 0, seconds: 3, estimateUSD: 0.3, approvedDigest: "@digest@", takeID: nil))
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
        let order = IllustratedIntroOrder(takeID: take.id, placement: .insert, locale: "en", words: words)
        try await sends("none") { try await api.intro(itemID: "item") }
        try await sends("quoted") { try await api.quoteIntro(itemID: "item", self.asked) }
        try await sends("ordered") { try await api.orderIntro(itemID: "item", self.asked, quote: quote) }
        try await sends("making") { try await api.introTake(itemID: "item", takeID: take.id) }
        try await sends("ready") { try await api.introTake(itemID: "item", takeID: take.id) }
        try await sends("placed") { try await api.placeIntro(itemID: "item", order) }
        try await sends("switched") { try await api.switchIntro(itemID: "item", locale: "tr") }
        try await sends("moved") { try await api.placeIntro(itemID: "item", .init(takeID: take.id, placement: .cover, locale: "tr", words: [:])) }
        try await sends("removed") { try await api.removeIntro(itemID: "item") }
        let moved: IllustratedIntroAnswer = try answer("moved")
        XCTAssertEqual(moved.intro?.endsOnOpening, false)
        XCTAssertNil(IllustratedIntroWords(title: "  ", subtitle: "alone").body, "a language without a title is not sent")
    }

    // MARK: Paying

    /// P2: no order without a price on screen, and none at the price of another request.
    func testP2NothingIsOrderedWithoutThePriceOfThisRequest() async {
        let server = Server(), intro = await coordinator(server)
        await intro.approve(words: words, locale: "en")
        XCTAssertTrue(server.ordered.isEmpty)
        await intro.ask(asked)
        XCTAssertNotNil(intro.quote)
        intro.edited(asked)
        XCTAssertNotNil(intro.quote, "the same request keeps its price")
        var other = asked
        other.look.destination = "a tram"
        intro.edited(other)
        XCTAssertNil(intro.quote)
        await intro.approve(words: words, locale: "en")
        XCTAssertTrue(server.ordered.isEmpty, "a changed request has no price to approve")
        await intro.ask(other)
        await intro.approve(words: words, locale: "en")
        XCTAssertEqual(server.ordered.map { $0.0 }, [other])
        XCTAssertEqual(server.ordered.map { $0.1.approvedDigest }, ["digest-2"])
    }

    /// P3: without her yes to sending the picture nothing is ordered, and the price stays for another try.
    func testP3ARefusedConsentOrdersNothing() async {
        for consent in [GeneratedMediaConsentAnswer.declined, .outOfDate, .unavailable] {
            let server = Server(), intro = await coordinator(server, consent: consent)
            await intro.ask(asked)
            await intro.approve(words: words, locale: "en")
            XCTAssertTrue(server.ordered.isEmpty, "\(consent)")
            XCTAssertNil(intro.order, "\(consent)")
            XCTAssertNotNil(intro.quote, "\(consent)")
            XCTAssertEqual(intro.problem == nil, consent == .declined, "\(consent)")
        }
    }

    /// P4: a clip she already has is used. Nothing is ordered and no consent is asked.
    func testP4AClipSheHasIsUsedForFree() async {
        let server = Server()
        server.made = "earlier"
        let intro = await coordinator(server, consent: .declined)
        await intro.ask(asked)
        await intro.approve(words: words, locale: "tr")
        XCTAssertTrue(server.ordered.isEmpty)
        XCTAssertEqual(intro.order?.takeID, "earlier")
        XCTAssertEqual(intro.orderState, .ready)
    }

    /// P5: an order without an answer goes out again with the same approval; a refused one takes its price away.
    func testP5AnUnansweredOrderIsRepeatedAndARefusedPriceIsGone() async {
        let server = Server(), intro = await coordinator(server)
        server.orders = [.failure(APIError.offline), .success(.init(id: "take", state: .making))]
        await intro.ask(asked)
        await intro.approve(words: words, locale: "en")
        XCTAssertNotNil(intro.problem)
        XCTAssertNotNil(intro.quote)
        await intro.approve(words: words, locale: "en")
        XCTAssertEqual(server.ordered.map { $0.1.approvedDigest }, ["digest-1", "digest-1"])
        XCTAssertEqual(intro.order?.takeID, "take")
        XCTAssertNil(intro.problem)

        let refusing = Server(), refused = await coordinator(refusing)
        refused.dropOrder()
        refusing.orders = [.failure(CutawayProblem.refused(code: "quote_changed", message: "The price changed."))]
        await refused.ask(asked)
        await refused.approve(words: words, locale: "en")
        XCTAssertEqual(refused.problem, "The price changed.")
        XCTAssertNil(refused.quote)
    }

    // MARK: Waiting and placing

    /// P6, P7: the clip and her words survive a closed editor, and the clip waits until she adds it.
    func testP6P7TheClipAndTheWordsWaitForHer() async {
        let server = Server()
        server.states = [.making]
        let first = await coordinator(server)
        await first.ask(asked)
        await first.approve(words: words, locale: "tr")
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
        let server = Server()
        server.states = [.failed]
        let intro = await coordinator(server)
        await intro.ask(asked)
        await intro.approve(words: words, locale: "en")
        await intro.waitForIdle()
        XCTAssertEqual(intro.orderState, .failed)
        await intro.place()
        XCTAssertTrue(server.placed.isEmpty)
        intro.dropOrder()
        XCTAssertNil(intro.order)
    }

    /// P8: what the phone could not store stops the change, and nothing is sent.
    func testP8AnEditThatCannotBeStoredStopsTheChange() async throws {
        let server = Server()
        server.listing = try answer("placed")
        var reads = 0
        let intro = await coordinator(server, settles: false) { reads += 1 }
        await intro.ask(asked)
        await intro.show(locale: "tr")
        await intro.move(to: .cover)
        await intro.remove()
        XCTAssertEqual(server.quotes, 0)
        XCTAssertTrue(server.switched.isEmpty && server.placed.isEmpty && server.removals == 0)
        XCTAssertNotNil(intro.problem)
        XCTAssertNil(intro.step)
        XCTAssertEqual(reads, 0)
    }

    /// P10: another language and the other place cost nothing: no price is asked and nothing is ordered.
    func testP10LanguageAndPlaceAskForNoPrice() async throws {
        let server = Server()
        server.listing = try answer("placed")
        let intro = await coordinator(server)
        await intro.show(locale: "en")
        XCTAssertTrue(server.switched.isEmpty, "the language in the video is not sent again")
        await intro.show(locale: "tr")
        await intro.move(to: .cover)
        XCTAssertEqual(server.switched, ["tr"])
        XCTAssertEqual(server.placed, [.init(takeID: "@take@", placement: .cover, locale: "tr", words: [:])], "her words in the video stay")
        XCTAssertEqual(server.quotes, 0)
        XCTAssertTrue(server.ordered.isEmpty)
    }

    /// P12: nothing is offered where none can be made, and an intro that is there can still be taken out.
    func testP12NothingIsOfferedWhereNoneCanBeMade() async throws {
        let server = Server()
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
