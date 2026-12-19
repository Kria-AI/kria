import Foundation

/// The order a creator picked a montage's photos and videos in. The store lives on `BackgroundUploadCoordinator`
/// (`montageFootageOrder`); the Add media sheet and the chat's media strip both sort through this one function.
enum MontageFootageOrder {
    /// `rows` in picked order. A row names itself by every key it has had (its upload id while it uploads, its media id
    /// once attached, a saved-library id); the first order entry any key matches decides its place. Rows the order does
    /// not name keep their relative order and lead, as they always did, so nothing is hidden by a lost entry.
    /// The place the first of `keys` that the order names holds, or nil when it names none.
    static func rank(of keys: [String], in order: [String]) -> Int? {
        keys.compactMap { order.firstIndex(of: $0) }.min()
    }

    static func sorted<Row>(_ rows: [Row], order: [String], keys: (Row) -> [String]) -> [Row] {
        guard !order.isEmpty else { return rows }
        let place = Dictionary(order.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        return rows.enumerated().map { offset, row -> (rank: Int, offset: Int, row: Row) in
            (keys(row).compactMap { place[$0] }.min() ?? -1, offset, row)
        }
        .sorted { ($0.rank, $0.offset) < ($1.rank, $1.offset) }
        .map(\.row)
    }
}
