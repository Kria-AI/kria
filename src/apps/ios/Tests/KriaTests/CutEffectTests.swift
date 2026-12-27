import XCTest
@testable import Kria

/// KRI-1830, KRI-1831: generated transitions and the loop in the editor. The T numbers are those of
/// docs/pipelines/cut-effects-iphone.md.
@MainActor
final class CutEffectTests: XCTestCase {
    override func tearDown() { NativeEditorURLProtocol.handler = nil; super.tearDown() }

    private static let cut = CutEffectPlace.cut(left: "a", right: "b")
    private static let idea = CutEffectIdea(parts: ["detail": "the tiles", "opening": "a blue tile", "reveal": "the harbour"])

    private func decode<T: Decodable>(_ json: String, as type: T.Type = T.self) throws -> T {
        try JSONDecoder().decode(T.self, from: Data(json.utf8))
    }

    private func effect(takes: String = "", active: String? = nil, pending: Bool = false, duration: Double = 2, sound: String? = nil) throws -> CutEffect {
        let loop = sound != nil
        return try decode("""
        {"group_id": "\(loop ? "loop" : "cut")", "state": "placeholder", "code": null, "message": "The normal cut plays.", "needs_review": false,
         "left_slot_id": "\(loop ? "c" : "a")", "right_slot_id": "\(loop ? "a" : "b")", "duration_s": \(duration), "balance": \(loop ? 1 : 0.5), "bypassed": false,
         "active_take_id": \(active.map { "\"\($0)\"" } ?? "null"), "pending": \(pending), "takes": [\(takes)],
         "take_starts_at_s": 0.0333, "note": "The camera movement is in it.", "sound": \(sound.map { "\"\($0)\"" } ?? "null")}
        """)
    }

    private func take(_ id: String, _ state: String = "ready", canChoose: Bool = true) -> String {
        """
        {"take_id": "\(id)", "state": "\(state)", "code": null, "message": null, "reason": null, "can_choose": \(canChoose),
         "asset_id": "asset-\(id)", "created_at": "2026-12-26T10:00:00Z"}
        """
    }

    // MARK: The wire

    /// Each move goes to the route and with the body that docs/pipelines/transitions.md and loops.md name.
    func testEachMoveSendsItsOwnRequest() async throws {
        let api = NativeEditorTestSupport.api()
        let loopIdea = CutEffectIdea(parts: ["detail": "the sea", "motif": "the sun"])
        let moves: [(CutEffectMove, String, String, String?)] = [
            (.add(Self.cut, duration: 2, balance: 0.5), "POST", "/transitions", #"{"left_slot_id": "a", "right_slot_id": "b", "duration_s": 2, "balance": 0.5}"#),
            (.change(Self.cut, id: "cut", ["bypassed": .bool(true)]), "POST", "/transitions/cut", #"{"bypassed": true}"#),
            (.remove(Self.cut, id: "cut"), "DELETE", "/transitions/cut", nil),
            (.make(Self.cut, id: "cut", Self.idea, digest: "d1"), "POST", "/transitions/cut/takes",
             #"{"idea": {"detail": "the tiles", "opening": "a blue tile", "reveal": "the harbour"}, "digest": "d1"}"#),
            (.choose(Self.cut, id: "cut", take: "t1"), "POST", "/transitions/cut/takes/t1/choose", nil),
            (.add(.loop, duration: 2, balance: 1), "POST", "/loop", #"{"duration_s": 2}"#),
            (.change(.loop, id: "loop", ["sound": .string("fade")]), "POST", "/loop/change", #"{"sound": "fade"}"#),
            (.remove(.loop, id: "loop"), "DELETE", "/loop", nil),
            (.make(.loop, id: "loop", loopIdea, digest: "d2"), "POST", "/loop/takes", #"{"idea": {"detail": "the sea", "motif": "the sun"}, "digest": "d2"}"#),
            (.choose(.loop, id: "loop", take: "t1"), "POST", "/loop/takes/t1/choose", nil),
        ]
        let cutAnswer = #"{"group_id": "cut", "left_slot_id": "a", "right_slot_id": "b", "duration_s": 2, "balance": 0.5, "bypassed": false, "pending": false, "takes": [], "note": ""}"#
        let loopAnswer = #"{"loop": null, "opening_closes": false, "has_music": true, "preview": {"passes": 2}}"#
        for (move, method, path, body) in moves {
            var asked: (method: String?, path: String?, body: Data)?
            NativeEditorURLProtocol.handler = { request in
                asked = (request.httpMethod, request.url?.path, NativeEditorTestSupport.bodyData(request))
                if move == .remove(Self.cut, id: "cut") { return (204, Data()) }
                return (200, Data((move.place == .loop ? loopAnswer : cutAnswer).utf8))
            }
            _ = try await api.moveCutEffect(itemID: "item", move)
            XCTAssertEqual(asked?.method, method, path)
            XCTAssertEqual(asked?.path, "/plan-items/item" + path)
            let sent = try? JSONDecoder().decode(JSONValue.self, from: asked?.body ?? Data())
            XCTAssertEqual(sent, try body.map { try decode($0, as: JSONValue.self) }, path)
        }
    }

    /// T2: a state from a newer server lists the version and offers nothing, and the list still opens.
    func testT2AnUnknownStateIsListedAndCannotBeUsed() throws {
        let read = try effect(takes: take("t1", "polishing", canChoose: false) + "," + take("t2"))
        XCTAssertEqual(read.takes.map(\.state), [.unrecognized, .ready])
        XCTAssertNil(read.usable("t1"))
        XCTAssertNotNil(read.usable("t2"))
    }

    // MARK: The order of things

    private final class Server: CutEffectClient, @unchecked Sendable {
        var listed: [CutEffect] = []
        var loop = VideoLoop(loop: nil, openingCloses: false, hasMusic: false)
        var off = false
        var quote = CutEffectQuote(digest: "d1", estimateUSD: "0.42", seconds: 3, reuseTakeID: nil)
        var quotes = 0, reads = 0
        var moves: [CutEffectMove] = []
        var outcomes: [Result<CutEffectAnswer, Error>] = []
        var onRead: (@MainActor () async -> Void)?

        func transitions(itemID: String) async throws -> [CutEffect] {
            reads += 1
            let answer = listed
            await onRead?()
            if off { throw APIError.unsupported }
            return answer
        }
        func videoLoop(itemID: String) async throws -> VideoLoop {
            if off { throw APIError.unsupported }
            return loop
        }
        func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions { throw APIError.unsupported }
        func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote {
            quotes += 1
            return quote
        }
        func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer {
            moves.append(move)
            return try outcomes.removeFirst().get()
        }
    }

    private func coordinator(_ server: Server, consent: GeneratedMediaConsentAnswer = .granted, settles: Bool = true,
                             changed: @escaping () -> Void = {}) async -> CutEffectCoordinator {
        let made = CutEffectCoordinator(retryDelay: .milliseconds(1))
        made.configure(.init(client: server, itemID: "item", consent: { consent }, settle: { settles }, draftChanged: { changed() }))
        await made.load()
        return made
    }

    /// T1: a server without the feature offers nothing and says nothing.
    func testT1SwitchedOffOffersNothing() async {
        let server = Server()
        server.off = true
        let effects = await coordinator(server)
        XCTAssertFalse(effects.isOffered(Self.cut))
        XCTAssertFalse(effects.isOffered(.loop))
        XCTAssertNil(effects.problem(at: Self.cut))
    }

    /// T3, T5: a price buys nothing, and an approval is only ever for the words it was shown for.
    func testT3T5OnlyThePriceOnTheScreenIsApproved() async throws {
        let server = Server()
        server.listed = [try effect()]
        let effects = await coordinator(server)
        await effects.make(Self.cut, Self.idea)
        XCTAssertTrue(server.moves.isEmpty, "no price was shown")
        await effects.price(Self.cut, CutEffectIdea(parts: ["detail": "the tiles", "opening": " ", "reveal": "x"]))
        XCTAssertEqual(server.quotes, 0, "an idea with an empty part is not sent")
        await effects.price(Self.cut, Self.idea)
        XCTAssertTrue(server.moves.isEmpty)
        XCTAssertEqual(effects.offer(for: Self.cut, Self.idea)?.estimateUSD, "0.42")
        var other = Self.idea
        other.parts["detail"] = "the door"
        XCTAssertNil(effects.offer(for: Self.cut, other))
        await effects.make(Self.cut, other)
        XCTAssertTrue(server.moves.isEmpty)
        server.outcomes = [.failure(CutawayProblem.refused(code: "quote_changed", message: "Check the price again."))]
        await effects.make(Self.cut, Self.idea)
        XCTAssertEqual(server.moves.count, 1, "a refused approval is not sent again")
        XCTAssertEqual(effects.problem(at: Self.cut), "Check the price again.")
        XCTAssertNil(effects.offer(for: Self.cut, Self.idea), "the refused price is gone")
    }

    /// T4: a lost answer repeats the same approval, within a tap and at the next one. Two taps are one approval.
    func testT4ALostAnswerSendsTheSameDigest() async throws {
        let server = Server()
        server.listed = [try effect()]
        let effects = await coordinator(server)
        await effects.price(Self.cut, Self.idea)
        let lost = Result<CutEffectAnswer, Error>.failure(URLError(.timedOut))
        server.outcomes = [lost, lost, lost]
        async let first: Void = effects.make(Self.cut, Self.idea)
        async let second: Void = effects.make(Self.cut, Self.idea)
        _ = await (first, second)
        XCTAssertEqual(server.moves.count, 3)
        XCTAssertNotNil(effects.offer(for: Self.cut, Self.idea), "an approval without an answer is kept")
        let making = try effect(takes: take("t1", "making", canChoose: false), pending: true)
        server.outcomes = [.success(.effect(making))]
        // The read after an approval finds the version too.
        server.listed = [making]
        await effects.make(Self.cut, Self.idea)
        XCTAssertEqual(Set(server.moves.map { move -> String in if case .make(_, _, _, let digest) = move { digest } else { "" } }), ["d1"])
        XCTAssertTrue(effects.isMaking)
    }

    /// Without her yes to the provider nothing is sent.
    func testWithoutConsentNothingIsBought() async throws {
        let server = Server()
        server.listed = [try effect()]
        let effects = await coordinator(server, consent: .declined)
        await effects.price(Self.cut, Self.idea)
        await effects.make(Self.cut, Self.idea)
        XCTAssertTrue(server.moves.isEmpty)
        XCTAssertNil(effects.problem(at: Self.cut), "not now is not an error")
    }

    /// T6, T7: a finished or refused version only shows up. It is not used and no other is ordered.
    func testT6T7AFinishedVersionWaits() async throws {
        for state in ["ready", "rejected", "failed"] {
            let server = Server()
            server.listed = [try effect(takes: take("t1", "making", canChoose: false), pending: true)]
            let effects = await coordinator(server)
            server.listed = [try effect(takes: take("t1", state, canChoose: state == "ready"))]
            await effects.poll()
            XCTAssertFalse(effects.isMaking, state)
            XCTAssertNil(effects.effect(at: Self.cut)?.activeTakeID, state)
            XCTAssertTrue(server.moves.isEmpty, state)
        }
    }

    /// T8: an edit that could not be stored sends nothing.
    func testT8NothingIsSentOverAnEditThatIsNotStored() async throws {
        let server = Server()
        server.listed = [try effect(takes: take("t1"))]
        let effects = await coordinator(server, settles: false)
        await effects.choose(Self.cut, take: "t1")
        await effects.price(Self.cut, Self.idea)
        XCTAssertTrue(server.moves.isEmpty)
        XCTAssertEqual(server.quotes, 0)
        XCTAssertNotNil(effects.problem(at: Self.cut))
    }

    /// T12: the checks end, say so, and asking again orders nothing.
    func testT12ChecksWithoutAnAnswerStop() async throws {
        let server = Server()
        server.listed = [try effect(takes: take("t1", "making", canChoose: false), pending: true)]
        let effects = await coordinator(server)
        final class Offline: CutEffectClient, @unchecked Sendable {
            func transitions(itemID: String) async throws -> [CutEffect] { throw URLError(.notConnectedToInternet) }
            func videoLoop(itemID: String) async throws -> VideoLoop { throw URLError(.notConnectedToInternet) }
            func cutEffectOptions(itemID: String, _ place: CutEffectPlace) async throws -> CutEffectOptions { throw APIError.unsupported }
            func quoteCutEffect(itemID: String, _ place: CutEffectPlace, id: String, _ idea: CutEffectIdea) async throws -> CutEffectQuote { throw APIError.unsupported }
            func moveCutEffect(itemID: String, _ move: CutEffectMove) async throws -> CutEffectAnswer { throw APIError.unsupported }
        }
        effects.configure(.init(client: Offline(), itemID: "item", consent: { .granted }, settle: { true }, draftChanged: {}))
        await effects.poll()
        XCTAssertTrue(effects.isUnchecked)
        XCTAssertTrue(effects.isMaking, "what is known is kept")
        effects.configure(.init(client: server, itemID: "item", consent: { .granted }, settle: { true }, draftChanged: {}))
        await effects.checkAgain(Self.cut)
        XCTAssertFalse(effects.isUnchecked)
        XCTAssertTrue(server.moves.isEmpty)
    }

    /// T13: an answer that arrives after another video was opened is dropped.
    func testT13ALateAnswerIsDropped() async throws {
        let server = Server()
        server.listed = [try effect(takes: take("t1"))]
        let effects = CutEffectCoordinator(retryDelay: .milliseconds(1))
        effects.configure(.init(client: server, itemID: "old", consent: { .granted }, settle: { true }, draftChanged: {}))
        let other = Server()
        server.onRead = {
            effects.configure(.init(client: other, itemID: "new", consent: { .granted }, settle: { true }, draftChanged: {}))
        }
        await effects.load()
        XCTAssertNil(effects.transitions)
    }

    // MARK: What the preview draws

    private func group(_ id: String = "cut", loop: Bool = false, left: String = "a", right: String = "b", duration: Double = 2, balance: Double = 0.5,
                       bypassed: Bool = false, active: String? = "t1") -> JSONValue {
        var place: [String: JSONValue] = ["type": .string(loop ? "loop" : "cut"), "left_slot_id": .string(left), "right_slot_id": .string(right),
                                          "duration_s": .number(duration), "bypassed": .bool(bypassed)]
        if !loop { place["balance"] = .number(balance) }
        return .object(["id": .string(id), "version": .number(loop ? 2 : 1), "kind": .string(loop ? "loop" : "cut_effect"),
                        "placement": .object(place), "active_take_id": active.map { .string($0) } ?? .null])
    }

    private func document(_ groups: [JSONValue], lengths: [Double] = [10, 5, 5]) -> EditorDocument {
        var value = EditorDocument(clips: zip(["a", "b", "c"], lengths).enumerated().map { index, clip in
            EditorTimelineSlot(id: clip.0, clipIndex: index, inS: 0, durationS: clip.1, raw: ["source_duration_s": .number(30)])
        })
        value.effectGroups = groups
        return value
    }

    private let library = ["t1", "t2"].map {
        CreationVisual(id: "asset-" + $0, kind: "video", status: "ready", sourceFilename: nil, displayURL: nil, previewURL: nil, retryable: nil, gcsPath: $0 + ".mp4", durationS: 4)
    }

    /// T9: a 2 s effect on a cut at 10 s is [9, 11), at either balance on whole frames, and the loop is the last frames.
    func testT9TheFramesAreTheServersFrames() throws {
        func frames(_ group: JSONValue, _ lengths: [Double] = [10, 5, 5]) throws -> Range<Int>? {
            try XCTUnwrap(PlacedCutEffect(group)).frames(in: document([], lengths: lengths))
        }
        XCTAssertEqual(try frames(group()), 270..<330)
        XCTAssertEqual(try frames(group(balance: 0)), 300..<360)
        XCTAssertEqual(try frames(group(balance: 1)), 240..<300)
        XCTAssertEqual(try frames(group(duration: 0.5, balance: 0.5)), 292..<307, "7.5 frames before the cut are 8")
        XCTAssertEqual(try frames(group(loop: true, left: "c", right: "a")), 540..<600)
        XCTAssertNil(try frames(group(), [10, 1, 5]), "one frame of each clip stays visible")
        XCTAssertNil(try frames(group(right: "c")), "the two are not neighbours")
        XCTAssertNil(try frames(group(loop: true, left: "b", right: "a")), "another clip is last")
    }

    /// T7, T10, T11: only a version the server lets play is drawn, over the clips it was about, and never kept in the edit.
    func testT10T11OnlyAFittingVersionIsDrawnAndNothingIsKept() throws {
        let read = document([group()])
        var reading = CutEffectReading(effects: [try effect(takes: take("t1") + "," + take("t2"), active: "t1")], clips: read.clips)
        func files(_ document: EditorDocument, trial: (effect: String, take: String?)? = nil) -> [String] {
            reading.cards(in: document, library: library, trial: trial).compactMap { $0.card.raw["src_gcs_path"]?.stringValue }
        }
        let before = read
        XCTAssertEqual(files(read), ["t1.mp4"])
        XCTAssertEqual(files(read, trial: ("cut", "t2")), ["t2.mp4"], "a trial shows the other version")
        XCTAssertEqual(files(read, trial: ("cut", nil)), [], "and the normal cut")
        XCTAssertEqual(read, before)
        XCTAssertTrue(read.mediaOverlays.isEmpty)
        XCTAssertEqual(files(document([group(active: nil)])), [])
        XCTAssertEqual(files(document([group(bypassed: true)])), [])
        XCTAssertEqual(files(document([group(duration: 1)])), [], "the server spoke of another length")
        XCTAssertEqual(files(document([group()], lengths: [9, 5, 5])), [], "a trim at the cut")
        XCTAssertEqual(files(document([group()], lengths: [10, 5, 3])), ["t1.mp4"], "a trim somewhere else")
        reading.effects = [try effect(takes: take("t1", "alternative", canChoose: false), active: "t1")]
        XCTAssertEqual(files(read), [])
    }

    /// T9: the loop is looked at across the join: the end, then the start.
    func testTheLoopIsPreviewedAcrossItsJoin() {
        XCTAssertEqual(CutEffectPreview.windows(540..<600, isLoop: true, total: 20), [16.5...20, 0...1.5])
        XCTAssertEqual(CutEffectPreview.windows(270..<330, isLoop: false, total: 20), [7.5...12.5])
        XCTAssertEqual(CutEffectPreview.windows(15..<45, isLoop: false, total: 2), [0...2])
    }

    /// The last clip's tab is the loop's; the clips before it have the cut after them.
    func testAClipOffersItsOwnCutAndTheLastOneTheLoop() throws {
        let session = NativeEditorSession()
        session.replaceDocumentForTesting(document([]))
        session.configureClipAudioForTesting(variant: ["render_destination": .string("device")], pinnedNarrationPresent: false, resolvedNarration: nil)
        func place(_ slot: String) throws -> CutEffectPlace? {
            let clip = try XCTUnwrap(session.timelineClips.first { $0.slotID == slot })
            return session.cutEffectPlace(for: EditorSelection(kind: .clip, id: clip.id.uuidString))
        }
        XCTAssertEqual(try place("a"), Self.cut)
        XCTAssertEqual(try place("c"), .loop)
    }
}
