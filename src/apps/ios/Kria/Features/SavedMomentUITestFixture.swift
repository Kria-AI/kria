#if DEBUG
import Foundation

/// The offline server's moment (`KRIA_EDITOR_MOMENT=1`, over `-ui-testing-editor-scene-trim`): the card `scene-cover`, a
/// title and a sound, with the answers and rules of `routes/effect_groups.py`. The recorded answers of the real routes are
/// in `saved_moments.json`; this one only has to move the screens.
///
/// `KRIA_EDITOR_MOMENT_CANDIDATE=1`: a finished version waits. `_STALE=1`: the title changes elsewhere before the first change.
enum SavedMomentUITestFixture {
    private static func flag(_ name: String) -> Bool { ProcessInfo.processInfo.environment["KRIA_EDITOR_MOMENT" + name] == "1" }

    static var isEnabled: Bool { flag("") }
    static let server = Server()

    /// The moment's own rows, beside the fixture's cards.
    static var lanes: [String: JSONValue] {
        guard isEnabled else { return [:] }
        return ["text_elements": .array(server.titleRows),
                "effect_groups": .array([.object(["id": .string("opening"), "version": .number(1), "kind": .string("illustrated_title")])])]
    }

    final class Server: SavedMomentClient, @unchecked Sendable {
        private typealias Title = [String: JSONValue]
        private let lock = NSLock()
        private var revision = 4
        private var title: Title = ["text": .string("Lizbon"), "x_frac": .number(0.5), "y_frac": .number(0.3), "size_px": .number(110),
                                    "color": .string("#FFFFFF"), "font_family": .null, "start_s": .number(1), "end_s": .number(2)]
        private var before: (title: Title, hidden: Bool)?
        private var hidden = false
        private var states = ["take-0": "earlier", "take-1": "active"]
        private var changedElsewhere = false

        init() { if flag("_CANDIDATE") { states["take-2"] = "candidate" } }

        var titleRows: [JSONValue] {
            lock.withLock {
                hidden ? [] : [.object(title.merging(["id": .string("title-1"), "role": .string("generative_intro"), "position": .string("custom"),
                                                      "effect": .string("static"), "alignment": .string("center")]) { $1 })]
            }
        }

        func savedMoments(itemID: String) async throws -> SavedMoments { try lock.withLock { try listing() } }

        func changeMoment(itemID: String, moment: String, _ change: MomentChange, seen: SavedMoments) async throws -> SavedMoments {
            try lock.withLock {
                if flag("_STALE"), !changedElsewhere {
                    changedElsewhere = true
                    title["text"] = .string("Porto")
                    revision += 1
                }
                if case .patch = change, seen.draftRevision != revision {
                    throw CutawayProblem.refused(code: "effect_group_child_changed", message: "This part of the moment changed since you opened it. Check it, then try again.")
                }
                switch change {
                case .patch(_, let patch):
                    before = (title, hidden)
                    if let visible = patch["visible"]?.boolValue { hidden = !visible }
                    title.merge(patch.filter { $0.key != "visible" }) { $1 }
                case .accept(let take):
                    states = states.mapValues { $0 == "active" ? "earlier" : $0 }
                    states[take] = "active"
                case .reject(let take): states[take] = "rejected"
                case .undo:
                    guard let last = before else {
                        throw CutawayProblem.refused(code: "effect_group_nothing_to_undo", message: "This moment has no earlier change to go back to.")
                    }
                    before = (title, hidden)
                    (title, hidden) = last
                }
                revision += 1
                return try listing()
            }
        }

        private func listing() throws -> SavedMoments {
            func field(_ edit: String, _ value: JSONValue = .null, _ reason: String? = nil) -> JSONValue {
                .object(["edit": .string(edit), "value": value, "reason": reason.map { .string($0) } ?? .null])
            }
            func part(_ id: String, lane: String?, row: String?, hidden: Bool = false, _ fields: [String: JSONValue]) -> JSONValue {
                .object(["child_id": .string(id), "role": .string(id), "lane": lane.map { .string($0) } ?? .null, "row_id": row.map { .string($0) } ?? .null,
                         "hidden": .bool(hidden), "fields": .object(["warmth": field("unavailable", .null, "not_this_layer")].merging(fields) { $1 })])
            }
            let shown = title.mapValues { hidden ? field("unavailable", $0, "hidden") : field("local", $0) }
            let files = ["take-0": "fixture-take-0", "take-1": "fixture-scene", "take-2": "fixture-upload"]
            let group: JSONValue = .object([
                "group_id": .string("opening"), "kind": .string("illustrated_title"), "locale": .string("tr"),
                "children": .array([
                    part("picture", lane: "media_overlays", row: "scene-cover",
                         ["image": field("new_take"), "start_s": field("local", .number(1)), "end_s": field("local", .number(2)),
                          "x_frac": field("unavailable", .null, "full_screen"), "y_frac": field("unavailable", .null, "full_screen"),
                          "scale": field("unavailable", .null, "full_screen"), "framing": field("unavailable", .null, "not_drawn")]),
                    part("title", lane: "text_elements", row: hidden ? nil : "title-1", hidden: hidden,
                         shown.merging(["visible": field("local", .bool(!hidden)),
                                        "texts": field("local", .object(["tr": .object(["text": title["text"] ?? .null]), "en": .object(["text": .string("Lisbon")])]))]) { $1 }),
                    part("cue", lane: "sound_effects", row: nil, ["gain": field("local", .number(0.8))]),
                ]),
                "takes": .array(states.keys.sorted().map { id in
                    .object(["take_id": .string(id), "asset_id": .string(files[id] ?? id), "state": .string(states[id] ?? ""), "available": .bool(true)])
                }),
                "new_take": .object(["cutaway_id": .string(CutawayUITestFixture.cutawayID)]),
            ])
            let answer: JSONValue = .object(["draft_revision": .number(Double(revision)), "base_generation": .string("g1"), "groups": .array([group])])
            return try JSONDecoder().decode(SavedMoments.self, from: JSONEncoder().encode(answer))
        }
    }
}
#endif
