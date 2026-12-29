import Foundation

/// KRI-1778: the pieces an automatic caption cue is shown in, one after another, each on one row.
///
/// The same rule as the server's `phone_captions.single_line_pieces` (which compiles the saved video), step for
/// step, so the editor preview and the saved video group a cue the same way:
///   - words are grouped greedily while the group measures at most `limit` px at the creator's `size`; every such
///     group is drawn at `size`, never smaller;
///   - a word wider than `limit` on its own at `size` is shown alone at the largest size that fits, found by the
///     same shrink steps as every other one-row fit, never below `minimumSize` (or `size` when that is smaller);
///     its neighbours keep `size` (KRI-1955: the caller passes a `size` every word of the sentence fits at,
///     `sharedSize`, so in a Talking caption no word is drawn smaller than its neighbours);
///   - a word still too wide at that floor is split between grapheme clusters into pieces that fit at the floor
///     (the server's `text_fit.break_wide_run`), so nothing runs off the frame or is lost.
public enum CaptionLineFit {
    /// The smallest an unusually long word is drawn before it is split between letters.
    public static let minimumSize = AuthoredTextFit.minimumSize

    /// A place in the cue's words: the word index, and the share of that word's letters before the place.
    public struct Place: Equatable, Sendable {
        public let word: Int
        public let share: Double
        public init(word: Int, share: Double) { self.word = word; self.share = share }
    }

    public struct Piece: Equatable, Sendable {
        public let text: String
        public let size: Double
        /// A piece of whole words runs from `(i, 0)` to `(j, 0)`; a piece of one split word stays inside that word.
        public let start: Place
        public let end: Place
        public init(text: String, size: Double, start: Place, end: Place) {
            self.text = text; self.size = size; self.start = start; self.end = end
        }
        public var isWholeWords: Bool { start.share == 0 && end.share == 0 }
    }

    /// `width(text, size)` measures one row of `text` in the caption's font and letter spacing.
    public static func pieces(words: [String], size: Double, limit: Double,
                              width: (String, Double) throws -> Double) rethrows -> [Piece] {
        var pieces: [Piece] = []
        var current: [Int] = []
        func flush() {
            guard let first = current.first, let last = current.last else { return }
            pieces.append(Piece(text: current.map { words[$0] }.joined(separator: " "), size: size,
                                start: Place(word: first, share: 0), end: Place(word: last + 1, share: 0)))
            current.removeAll()
        }
        let smallest = min(size, minimumSize)
        for (index, word) in words.enumerated() {
            if try width(word, size) > limit {
                flush()
                if let fitted = try fittedSize(word, size: size, limit: limit, width: width) {
                    pieces.append(Piece(text: word, size: fitted, start: Place(word: index, share: 0),
                                        end: Place(word: index + 1, share: 0)))
                    continue
                }
                let total = word.count
                var before = 0
                for fragment in try breakWideRun(word, limit: limit, width: { try width($0, smallest) }) {
                    let count = fragment.count
                    let end = before + count >= total ? Place(word: index + 1, share: 0)
                        : Place(word: index, share: Double(before + count) / Double(total))
                    pieces.append(Piece(text: fragment, size: smallest,
                                        start: Place(word: index, share: Double(before) / Double(total)), end: end))
                    before += count
                }
                continue
            }
            if !current.isEmpty, try width((current.map { words[$0] } + [word]).joined(separator: " "), size) > limit {
                flush()
            }
            current.append(index)
        }
        flush()
        return pieces
    }

    /// The size `word` is drawn at alone on one row: `size` when it fits, else the largest the shrink steps reach, never
    /// below `min(size, minimumSize)`. Nil: still too wide there. The server's `fitted_word_size`.
    static func fittedSize(_ word: String, size: Double, limit: Double, width: (String, Double) throws -> Double) rethrows -> Double? {
        let smallest = min(size, minimumSize)
        var fitted = size
        var measured = try width(word, fitted)
        while fitted > smallest && measured > limit {
            fitted = max(smallest, min(fitted - 1, (fitted * limit / measured).rounded(.down)))
            measured = try width(word, fitted)
        }
        return measured <= limit ? fitted : nil
    }

    /// KRI-1955: the largest size, up to `size`, at which every word fits alone on one row. A word too wide even at the
    /// floor is split there (`pieces`) and does not pull the others down.
    public static func sharedSize(words: [String], size: Double, limit: Double,
                                  width: (String, Double) throws -> Double) rethrows -> Double {
        try words.reduce(size) { min($0, try fittedSize($1, size: size, limit: limit, width: width) ?? size) }
    }

    /// KRI-1955: for each caption line, the consecutive lines of the sentence it belongs to; a sentence runs until a line ends
    /// it. All of them are drawn at one size, set by the longest word. The server's `phone_captions.sentence_sizes`.
    public static func sentences(in lines: [String]) -> [ClosedRange<Int>] {
        var ranges: [ClosedRange<Int>] = []
        for index in lines.indices where index == lines.count - 1 || endsSentence(lines[index]) {
            let range = ranges.count...index
            ranges += Array(repeating: range, count: range.count)
        }
        return ranges
    }

    /// The server's `captions.text_ends_sentence`: `.`, `!`, `?` or the Arabic and Greek question marks, then any closing
    /// quotes or brackets. A plain `;` ends a sentence only on a word with a Greek letter.
    static func endsSentence(_ text: String) -> Bool {
        guard let word = text.split(whereSeparator: \.isWhitespace).last else { return false }
        var scalars = Substring(word).unicodeScalars
        while let last = scalars.last, "\"'\u{2019}\u{201D})]".unicodeScalars.contains(last) { scalars.removeLast() }
        guard let mark = scalars.last else { return false }
        if ".!?\u{61F}\u{37E}".unicodeScalars.contains(mark) { return true }
        return mark == ";" && scalars.contains { $0.properties.isAlphabetic && ($0.properties.name ?? "").hasPrefix("GREEK") }
    }

    /// Greedy rows of `run` no wider than `limit`, broken between grapheme clusters: the server's
    /// `text_fit.break_wide_run`. A cluster wider than `limit` on its own stays whole on its own row.
    static func breakWideRun(_ run: String, limit: Double, width: (String) throws -> Double) rethrows -> [String] {
        var rows: [String] = []
        var current = ""
        for cluster in run {
            if !current.isEmpty, try width(current + String(cluster)) > limit {
                rows.append(current)
                current = String(cluster)
            } else {
                current.append(cluster)
            }
        }
        if !current.isEmpty { rows.append(current) }
        return rows.isEmpty ? [run] : rows
    }
}
