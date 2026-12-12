import KriaMediaEngine
import XCTest
@testable import Kria

/// KRI-1658: chat edits a background lane made of bars with a server port of `EditorSpeakerBackground+Bars.swift`
/// (`src/apps/api/app/agents/editor_ops_v2/background.py`). Both sides answer the cases in
/// `src/apps/api/tests/fixtures/background_bars.json`, which the server generates
/// (`tests/agents/test_background_bars_parity.py`). This test runs the editor's own helpers on each case and fails when
/// the phone's lane differs from the shared answer: what counts as a lane made of bars, her own take over a span, `own`
/// taken off a span, the repair after an edit, removing a bar and moving one.
final class BackgroundBarsParityTests: XCTestCase {
    private static let tolerance = 1e-6

    private static func fixture() throws -> [JSONValue] {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("src/apps/api/tests/fixtures/background_bars.json"))
        let file = try JSONDecoder().decode([String: JSONValue].self, from: data)
        return try XCTUnwrap(file["cases"]?.arrayValue)
    }

    private func spans(_ value: JSONValue?) -> [EditorBackgroundSpan] {
        (value?.arrayValue ?? []).compactMap { row in
            guard let pair = row.arrayValue, pair.count == 2, let start = pair[0].numberValue, let end = pair[1].numberValue else { return nil }
            return EditorBackgroundSpan(start, end)
        }
    }

    /// Nil when the two trees are the same (numbers within a microsecond), else where they first differ.
    private func difference(_ lhs: JSONValue, _ rhs: JSONValue, at path: String = "lane") -> String? {
        switch (lhs, rhs) {
        case (.number(let a), .number(let b)):
            return abs(a - b) <= Self.tolerance ? nil : "\(path): \(a) != \(b)"
        case (.object(let a), .object(let b)):
            guard Set(a.keys) == Set(b.keys) else { return "\(path): keys \(a.keys.sorted()) != \(b.keys.sorted())" }
            for key in a.keys.sorted() {
                if let found = difference(a[key]!, b[key]!, at: "\(path).\(key)") { return found }
            }
            return nil
        case (.array(let a), .array(let b)):
            guard a.count == b.count else { return "\(path): \(a.count) rows != \(b.count) rows" }
            for (index, pair) in zip(a, b).enumerated() {
                if let found = difference(pair.0, pair.1, at: "\(path)[\(index)]") { return found }
            }
            return nil
        default:
            return lhs == rhs ? nil : "\(path): \(lhs) != \(rhs)"
        }
    }

    /// What the session does after an edit in bars mode (`commitBackgroundBars`): the repair, then no background at all
    /// when no bar is left to show.
    private func committed(_ lane: EditorSpeakerBackground, duration: Double) -> EditorSpeakerBackground? {
        var value = lane
        value.normalizeBars(duration: duration)
        XCTAssertTrue(value.isWireValid(duration: duration), "the lane is on the wire's rules")
        if value.windows.isEmpty, value.fillSpans(duration: duration).allSatisfy({ $0.length < EditorSpeakerBackground.barMinSeconds }) { return nil }
        return value
    }

    func testTheEditorHelpersGiveTheSharedAnswer() throws {
        let cases = try Self.fixture()
        XCTAssertGreaterThanOrEqual(cases.count, 40, "the shared file lost cases")
        var seen = Set<String>()
        for entry in cases {
            let test = try XCTUnwrap(entry.objectValue)
            let name = try XCTUnwrap(test["name"]?.stringValue)
            let op = try XCTUnwrap(test["op"]?.stringValue)
            seen.insert(op)
            let duration = try XCTUnwrap(test["duration"]?.numberValue)
            var lane = try XCTUnwrap(EditorSpeakerBackground(json: try XCTUnwrap(test["lane"])), "\(name): the editor cannot read the lane")
            let expect = try XCTUnwrap(test["expect"]?.objectValue)
            var answer: EditorSpeakerBackground? = lane

            switch op {
            case "shape":
                XCTAssertEqual(lane.isBarsShaped(duration: duration), expect["bars_shaped"]?.boolValue, name)
                let fill = lane.fillSpans(duration: duration)
                let shared = spans(expect["fill_spans"])
                XCTAssertEqual(fill.count, shared.count, name)
                for (mine, theirs) in zip(fill, shared) {
                    XCTAssertEqual(mine.start, theirs.start, accuracy: Self.tolerance, name)
                    XCTAssertEqual(mine.end, theirs.end, accuracy: Self.tolerance, name)
                }
                continue
            case "cover_with_own":
                lane.coverWithOwn(spans(test["spans"]), duration: duration)
                answer = lane
            case "uncover_own":
                lane.uncoverOwn(spans(test["spans"]))
                answer = lane
            case "normalize_bars":
                lane.normalizeBars(duration: duration)
                answer = lane
            case "remove_bar":
                let index = Int(try XCTUnwrap(test["index"]?.numberValue))
                XCTAssertTrue(lane.removeBar(id: lane.windows[index].localID, duration: duration, bars: true), name)
                answer = committed(lane, duration: duration)
            case "retime_bar":
                // What a drag of a window does in bars mode (`NativeEditorSession.updateTimedEdit`).
                let index = Int(try XCTUnwrap(test["index"]?.numberValue))
                let old = EditorBackgroundSpan(lane.windows[index].startS, lane.windows[index].endS)
                let new = EditorBackgroundSpan(try XCTUnwrap(test["start"]?.numberValue), try XCTUnwrap(test["end"]?.numberValue))
                lane.windows[index].startS = new.start
                lane.windows[index].endS = new.end
                lane.coverWithOwn(EditorSpeakerBackground.subtracting([new], from: [old]), duration: duration)
                answer = committed(lane, duration: duration)
            default:
                XCTFail("\(name): the shared file has an op this test does not run: \(op)")
                continue
            }

            let shared = try XCTUnwrap(expect["lane"], name)
            switch (answer, shared) {
            case (nil, .null):
                break
            case (let lane?, .object):
                if let found = difference(lane.json, shared) { XCTFail("\(name): \(found)") }
            default:
                XCTFail("\(name): one side removed the background and the other kept it")
            }
        }
        XCTAssertEqual(seen, ["shape", "cover_with_own", "uncover_own", "normalize_bars", "remove_bar", "retime_bar"])
    }
}
