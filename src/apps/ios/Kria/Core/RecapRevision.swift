import Foundation
import CoreLocation
import Photos
import MapKit

/// Source links are private to this editable draft. A remake never mutates the parent.
struct RecapChapter: Codable, Sendable {
    let month: Int
    let keys: [String]
    let indices: [Int]
    let quick: Bool
    let intro: Bool
    var title: String?
    var titleID: String?
    let sport: Bool
    let layout: String?

    static func capture(_ scenes: [RecapBuilder.Scene], _ document: EditorDocument) -> [Self] {
        let used = Set(document.clips.map(\.clipIndex))
        let titles = document.textElements.filter { $0.raw["recap_role"] == .string("event") }
        var index = 0, seen = Set<String>()
        return scenes.compactMap { scene in
            defer { index += scene.items.count }
            let indices = scene.items.indices.map { index+$0 }.filter(used.contains)
            guard !indices.isEmpty else { return nil }
            let title = titles.first { RecapRequest.key($0.text) == RecapRequest.key(scene.title ?? "") && !seen.contains($0.id) }
            if let title { seen.insert(title.id) }
            return Self(month:scene.month,keys:indices.map { scene.items[$0-index].key },indices:indices,
                        quick:scene.quick,intro:scene.intro,title:scene.title,titleID:title?.id,
                        sport:scene.sport,layout:scene.layout)
        }
    }
}

/// This container stays in protected storage. Only its context travels over the wire.
struct LocalRecapTarget: Codable, Sendable {
    let context: RecapChatContext
    var selection: Set<String>?
}

struct RecapChatContext: Codable, Sendable, Equatable {
    let year: Int
    var draft: UUID?
    var revision: Int64?
    var timeline: RecapTimeline?
    init(year: Int, draft: UUID? = nil, revision: Int64? = nil) {
        self.year = year
        self.draft = draft
        self.revision = revision
    }
    init(draft: RecapDraft) {
        self.init(year:draft.year, draft:draft.id, revision:Int64((draft.updated.timeIntervalSince1970 * 1000).rounded()))
    }
}

struct RecapRequest: Codable, Sendable {
    struct Change: Codable, Sendable {
        let target: String
        let month: Int?
        let remove: Bool
        let place: String
        let kind: String
        var key: String { RecapRequest.key(target) }
    }
    let context: RecapChatContext
    let changes: [Change]
    var middle = false
    var edit: RecapEdit?
    static func key(_ text: String) -> String {
        text.replacingOccurrences(of:#"(?i)^(my|our|the)\s+"#,with:"",options:.regularExpression)
            .folding(options:[.diacriticInsensitive,.caseInsensitive],locale:Locale(identifier:"en_US_POSIX"))
            .replacingOccurrences(of:"ı",with:"i").filter { $0.isLetter || $0.isNumber }
    }
    enum Problem: LocalizedError {
        case unclear(String), unavailable, stale, chat
        var errorDescription: String? {
            switch self {
            case .unclear(let phrase): String(localized:"Couldn’t match “\(phrase)”. Try a saved title, a city or a month and place.")
            case .chat: String(localized:"Recap chat isn’t available right now. Try again in a new chat.")
            case .stale: String(localized:"This recap changed or is unavailable. Open the latest saved copy and ask again.")
            case .unavailable: String(localized:"This version needs the original photos. Try a newer recap or check Photos access.")
            }
        }
    }
    var valid: Bool {
        let now = Calendar(identifier:.gregorian).component(.year, from:Date())
        if let edit {
            return context.draft != nil && context.revision != nil && context.timeline == nil &&
                changes.isEmpty && !middle && (edit.titles != nil || edit.clips != nil)
        }
        guard (1900...now).contains(context.year), (context.draft == nil) == (context.revision == nil),
              context.draft == nil ? changes.isEmpty : (middle || !changes.isEmpty),
              changes.count <= 12 else { return false }
        return changes.allSatisfy { c in
            !c.key.isEmpty && c.target.count <= 120 && c.place.count <= 100 &&
            ["place","event","match","trip"].contains(c.kind) && (c.month.map { (1...12).contains($0) } ?? true)
        }
    }
    func parent(in store: RecapStore) throws -> RecapDraft? {
        guard valid else { throw Problem.unavailable }
        guard let id = context.draft else { return nil }
        guard let draft = try? store.read(id), RecapChatContext(draft:draft) == context else {
            throw Problem.stale
        }
        return draft
    }
    static func latest(in events: [ThreadEvent]) -> RecapRequest? {
        guard let event = events.last(where: { $0.role == "assistant" || $0.role == "user" }),
              event.role == "assistant", event.eventType == "assistant_response",
              let value = event.payload?["recap_plan"], let data = try? JSONEncoder().encode(value),
              let plan = try? JSONDecoder().decode(Self.self,from:data), plan.valid else { return nil }
        return plan
    }
}

struct RecapRevision: Sendable {
    typealias Moment = RecapBuilder.Moment
    typealias Scene = RecapBuilder.Scene
    let draft: RecapDraft
    let request: RecapRequest
    let chapters: [RecapChapter]
    let previous: [String:Int]
    init(draft: RecapDraft, request: RecapRequest) throws {
        guard request.valid, request.context == RecapChatContext(draft:draft),
              var saved = draft.chapters else { throw RecapRequest.Problem.unavailable }
        self.draft = draft
        self.request = request
        let doc = EditorDocument(snapshot:draft.snapshot)
        var map = [String:Int]()
        for i in saved.indices {
            let chapter = saved[i]
            if let id = chapter.titleID { saved[i].title = doc.textElements.first { $0.id == id }?.text }
            for (key,index) in zip(chapter.keys,chapter.indices) where !key.isEmpty {
                if doc.clips.contains(where: { $0.clipIndex == index }) { map[key] = index }
            }
        }
        // Deleted clips stay deleted. Unlinked manual insertions need a fresh base.
        let used = Set(doc.clips.filter { !$0.isBlank }.map(\.clipIndex))
        guard used == Set(map.values) else { throw RecapRequest.Problem.unavailable }
        chapters = saved.filter { !$0.keys.allSatisfy { map[$0] == nil } }
        previous = map
    }

    private struct Area {
        let name: String
        let center: CLLocation
        let radius: Double
        func contains(_ m: Moment) -> Bool { (m.asset.location?.distance(from:center) ?? .infinity) <= radius }
    }

    /// Resolve only places that have actual library evidence. Multiple plausible
    /// cities with the same name are ambiguous, even if one is much larger.
    private static func area(_ phrase: String, among items: [Moment]) -> Area? {
        let key = RecapRequest.key(phrase)
        guard let url = Bundle.main.url(forResource:"RecapPlaces",withExtension:"tsv"),
              let file = try? String(contentsOf:url,encoding:.utf8) else { return nil }
        let stops = items.compactMap { $0.asset.location }
        let places = file.split(separator:"\n").compactMap { row -> Area? in
            let f = row.split(separator:"\t")
            guard f.count >= 5, let x = Double(f[2]), let y = Double(f[3]), let population = Double(f[4]) else { return nil }
            let name = String(f[0])
            // Discard unrelated names before doing full Unicode normalization.
            guard let first = key.first,
                  name.prefix(1).folding(options:[.caseInsensitive,.diacriticInsensitive],locale:Locale(identifier:"en_US_POSIX")).first == first else { return nil }
            let exact = RecapRequest.key(name) == key
            let short = population > 1_000_000 && name.split(separator:" ").first.map { RecapRequest.key(String($0)) == key } == true
            guard exact || short else { return nil }
            let center = CLLocation(latitude:x,longitude:y)
            let radius = population > 1_000_000 ? 28000.0 : 11500.0
            guard stops.contains(where:{ $0.distance(from:center) < radius }) else { return nil }
            return Area(name:name,center:center,radius:radius)
        }
        return places.count == 1 ? places[0] : nil
    }

    // Only creator-supplied place strings leave this device. Reject ambiguous matches.
    private static func search(_ name: String, trip: Bool, among pool: [Moment]) async throws -> Area? {
        guard !name.isEmpty else { return nil }
        let query = MKLocalSearch.Request()
        query.naturalLanguageQuery = name
        query.resultTypes = [.address,.pointOfInterest]
        let response = try await MKLocalSearch(request:query).start()
        let hits = response.mapItems.compactMap { item -> Area? in
            guard let center = item.placemark.location, let title = item.name else { return nil }
            let radius: Double
            if trip {
                guard response.mapItems.count == 1 else { return nil }
                let span = response.boundingRegion.span
                radius = min(2400000, max(span.latitudeDelta,span.longitudeDelta) * 65000)
                guard radius >= 50000 else { return nil }
            } else {
                radius = item.pointOfInterestCategory != nil || item.placemark.thoroughfare != nil ? 350 : 10000
            }
            let area = Area(name:title,center:center,radius:radius)
            return pool.contains(where:area.contains) ? area : nil
        }
        return hits.count == 1 ? hits.first : nil
    }

    private static func trip(_ change: RecapRequest.Change, pool: [Moment], region: Area?) -> (String,[Moment])? {
        guard change.kind == "trip", change.month != nil, let region else { return nil }
        let possible = pool.filter(region.contains).sorted { $0.date < $1.date }
        var spans = [[Moment]]()
        for shot in possible {
            if let prior = spans.last?.last, shot.date.timeIntervalSince(prior.date) < 3*86400 {
                spans[spans.count-1].append(shot)
            } else { spans.append([shot]) }
        }
        guard spans.count == 1, let coast = spans.first else { return nil }
        let days = Set(coast.map { Calendar.current.startOfDay(for:$0.date) })
        guard days.count >= 2, let start = coast.first?.asset.location,
              coast.contains(where:{ ($0.asset.location?.distance(from:start) ?? 0) > 100000 }) else { return nil }
        return (region.name,coast)
    }

    func revise(_ items: [Moment], calendar: Calendar, search: Bool, profile: RecapProfile = .init()) async throws -> [Scene] {
        let byKey = Dictionary(uniqueKeysWithValues:items.map { ($0.key,$0) })
        let removed = request.changes.filter(\.remove)
        // Exact, unique Photos albums can identify a private event even when location is absent.
        var albumKeys = [String:Set<String>]()
        let albumTargets = Set(request.changes.filter { $0.kind == "event" || $0.kind == "match" }.map(\.key))
        if !albumTargets.isEmpty {
            let albums = PHAssetCollection.fetchAssetCollections(with:.album,subtype:.any,options:nil)
            var named = [String:[PHAssetCollection]]()
            for i in 0..<albums.count {
                let album = albums.object(at:i)
                let key = RecapRequest.key(album.localizedTitle ?? "")
                if albumTargets.contains(key) { named[key,default:[]].append(album) }
            }
            for (key, matches) in named where matches.count == 1 {
                let hits = PHAsset.fetchAssets(in:matches[0],options:nil)
                albumKeys[key] = Set((0..<hits.count).map { hits.object(at:$0).localIdentifier })
            }
        }
        var regions = [String:Area]()
        func scopeKey(_ c: RecapRequest.Change) -> String { "\(c.month ?? 0)-\(c.key)" }
        for c in request.changes {
            try Task.checkCancellation()
            let pool = items.filter { m in c.month == nil || calendar.component(.month,from:m.date) == c.month }
            guard c.kind == "place" || c.kind == "trip" || (c.kind == "match" && !c.place.isEmpty) else { continue }
            let place = c.place.isEmpty ? c.target : c.place
            if c.kind != "trip", let local = Self.area(place,among:pool) {
                regions[scopeKey(c)] = local
            } else if search && !c.place.isEmpty {
                regions[scopeKey(c)] = try await Self.search(place,trip:c.kind == "trip",among:pool)
            }
        }
        func excluded(_ m: Moment) -> Bool {
            removed.contains { c in
                (c.month == nil || calendar.component(.month,from:m.date) == c.month) &&
                (albumKeys[c.key]?.contains(m.key) == true ||
                 (c.kind != "match" && regions[scopeKey(c)]?.contains(m) == true))
            }
        }
        func matches(_ chapter: RecapChapter,_ change: RecapRequest.Change) -> Bool {
            guard let title = chapter.title, change.month == nil || change.month == chapter.month else { return false }
            let key = RecapRequest.key(title)
            return key == change.key
        }
        for change in removed where !chapters.contains(where: { matches($0,change) }) {
            let region = regions[scopeKey(change)]
            guard items.contains(where:{ m in
                previous[m.key] != nil && (change.month == nil || calendar.component(.month,from:m.date) == change.month)
                && (albumKeys[change.key]?.contains(m.key) == true || (change.kind != "match" && region?.contains(m) == true))
            }) else {
                throw RecapRequest.Problem.unclear(change.target)
            }
        }
        var scenes = [Scene]()
        var taken = Set<String>()
        for chapter in chapters where !removed.contains(where: { matches(chapter,$0) }) {
            let expected = chapter.keys.filter { previous[$0] != nil }
            let original = expected.compactMap { byKey[$0] }
            guard original.count == expected.count, !original.isEmpty else { throw RecapRequest.Problem.unavailable }
            let kept = original.filter { m in !excluded(m) }
            guard !kept.isEmpty else { continue }
            taken.formUnion(kept.map(\.key))
            scenes.append(Scene(month:chapter.month,quick:chapter.quick,items:kept,title:chapter.title,
                                sport:chapter.sport,intro:chapter.intro,layout:chapter.layout))
        }
        let originals = scenes
        for change in request.changes where !change.remove {
            try Task.checkCancellation()
            let scope = items.filter { m in
                (change.month == nil || calendar.component(.month,from:m.date) == change.month)
                    && !excluded(m)
            }
            let existing = originals.filter { scene in
                guard let title = scene.title else { return false }
                return (change.month == nil || scene.month == change.month) && RecapRequest.key(title) == change.key
            }
            // Only restore a named group when explicitly requested. Resolve all
            // its sources against this draft's current permitted selection.
            if existing.isEmpty, change.kind == "event", let groups = profile.reference?.groups {
                let candidates = groups.filter { group in
                    let titles = Set(group.keys.compactMap { profile.names[$0] }.map(RecapRequest.key).filter { !$0.isEmpty })
                    return titles == [change.key] && group.keys.contains { key in
                        guard let item = byKey[key] else { return false }
                        return change.month == nil || calendar.component(.month,from:item.date) == change.month
                    }
                }
                guard candidates.count <= 1 else { throw RecapRequest.Problem.unclear(change.target) }
                if let group = candidates.first {
                    let allowed = Set(scope.map(\.key)).subtracting(profile.blocked)
                    let shots = group.keys.compactMap { byKey[$0] }
                    guard (1...4).contains(shots.count), shots.count == group.keys.count,
                          Set(group.keys).count == shots.count, Set(group.keys).isSubset(of:allowed),
                          taken.isDisjoint(with:group.keys), let first = shots.first else {
                        throw RecapRequest.Problem.unavailable
                    }
                    taken.formUnion(group.keys)
                    let title = group.keys.compactMap { profile.names[$0] }.first { !$0.isEmpty }
                    scenes.append(Scene(month:calendar.component(.month,from:first.date),quick:false,
                                        items:shots,title:title,layout:group.layout,context:shots,privateOccasion:true))
                    continue
                }
            }
            var pool = [Moment](), pinned = [Moment]()
            var label: String? = change.target
            var sport = false, count = 3
            let teams = change.target.components(separatedBy:CharacterSet(charactersIn:"-–—"))
            guard existing.count <= 1 else { throw RecapRequest.Problem.unclear(change.target) }
            if let album = albumKeys[change.key], scope.contains(where: { album.contains($0.key) }) {
                pool = scope.filter { album.contains($0.key) }
                if !existing.isEmpty { label = nil }
                sport = change.kind == "match"
            } else if let anchor = existing.first {
                let seeds = existing.flatMap(\.items)
                let nearby = seeds.compactMap { $0.asset.location }
                let city = change.kind == "place" ? regions[scopeKey(change)] : nil
                pool = scope.filter { m in
                    if let city,city.contains(m) {
                        return seeds.contains { abs(m.date.timeIntervalSince($0.date)) < 4*86400 }
                    }
                    guard seeds.contains(where: { abs(m.date.timeIntervalSince($0.date)) < 3*3600 }) else { return false }
                    guard let place = m.asset.location, !nearby.isEmpty else {
                        return seeds.contains { abs(m.date.timeIntervalSince($0.date)) < 2700 }
                    }
                    return nearby.contains { $0.distance(from:place) < 1400 }
                }
                sport = anchor.sport
                label = nil
            } else if let (title,group) = Self.trip(change,pool:scope,region:regions[scopeKey(change)]) {
                pool = group
                label = title
                count = 6
            } else if change.kind == "place", let city = regions[scopeKey(change)] {
                pool = scope.filter(city.contains)
                label = city.name
                if city.radius > 10000 && pool.count >= 12 { count = 6 }
            } else if change.kind == "match", teams.count == 2, change.month != nil, let city = regions[scopeKey(change)] ?? Self.area(teams[0],among:scope) {
                let atVenue = scope.filter(city.contains)
                let days = Set(atVenue.map { calendar.startOfDay(for:$0.date) })
                guard days.count == 1 else { throw RecapRequest.Problem.unclear(change.target) }
                pool = atVenue
                sport = true
                label = change.target
                // Promote the existing same-day shot alongside new match footage.
                if let i = scenes.firstIndex(where:{ !$0.quick && $0.title == nil && $0.month == change.month &&
                    $0.items.allSatisfy { days.contains(calendar.startOfDay(for:$0.date)) } }) {
                    let prior = scenes.remove(at:i)
                    // Keep the shot the user already picked. Old footage may
                    // lack GPS or contain scoreboard text that a fresh ranking rejects.
                    pinned = prior.items
                }
            }
            var candidates = pool.filter { !taken.contains($0.key) }
            let hasUnused = candidates.contains { previous[$0.key] == nil }
            guard hasUnused else { throw RecapRequest.Problem.unclear(change.target) }
            guard !candidates.isEmpty else { throw RecapRequest.Problem.unclear(change.target) }
            // Sample the whole interval so a single burst cannot fill a trip.
            candidates.sort { $0.date < $1.date }
            let n = min(36,candidates.count)
            var rated = [Moment]()
            for i in 0..<n {
                try Task.checkCancellation()
                let item = candidates[(2*i+1)*candidates.count/(2*n)]
                if let shot = autoreleasepool(invoking: { RecapBuilder.refine(item,lens:nil,saved:false) }),
                   !shot.signals.distraction { rated.append(shot) }
            }
            if sport && existing.isEmpty && albumKeys[change.key] == nil {
                let stadiumTags: Set<String> = ["soccer","baseball","stadium","football","arena","bleachers"]
                let evidence = (rated + pinned).filter { shot in
                    let tags = shot.signals.kinds.isEmpty ? RecapBuilder.refine(shot,lens:nil,saved:true)?.signals.kinds ?? [] : shot.signals.kinds
                    return !tags.isDisjoint(with:stadiumTags)
                }
                guard !evidence.isEmpty else { throw RecapRequest.Problem.unclear(change.target) }
                rated = rated.filter { m in evidence.contains { abs(m.date.timeIntervalSince($0.date)) < 3*3600 } }
            }
            var chosen = [Moment]()
            let known = originals.filter { !$0.quick }.flatMap(\.items)
            for _ in 0..<count {
                let remaining = rated.filter { m in
                    !(known + chosen).contains { old in
                        old.key != m.key && (old.hash ^ m.hash).nonzeroBitCount < 9
                    } && !chosen.contains { old in
                        let gap = abs(old.date.timeIntervalSince(m.date))
                        if gap < 6 { return true }
                        if gap < 90 && old.video == m.video && old.signals.faces == m.signals.faces { return true }
                        if gap < 90 && !old.video && !m.video, let a = old.asset.location, let b = m.asset.location {
                            return a.distance(from:b) < 30
                        }
                        return false
                    }
                }
                func merit(_ m: Moment) -> Double {
                    let firstDay = !chosen.contains { calendar.isDate($0.date,inSameDayAs:m.date) }
                    let firstView = !chosen.contains { $0.signals.faces > 0 }
                    let motion = m.video && m.asset.duration >= 1.5
                    var score = m.rank + (motion ? 0.54 : 0)
                    if m.signals.faces >= 2 { score += firstView ? 0.85 : 0.32 }
                    if firstDay && count > 3 { score += 1.6 }
                    if chosen.allSatisfy({ abs(m.date.timeIntervalSince($0.date)) > 180 }) { score += 0.4 }
                    if sport && motion && !chosen.contains(where: \.video) { score += 1.4 }
                    if sport && m.signals.faces == 0 && chosen.contains(where:{ $0.signals.faces > 0 }) { score += 0.6 }
                    if sport && !m.signals.kinds.isDisjoint(with:["stadium","crowd","grass","sports field","arena"]) { score += 0.6 }
                    if !m.signals.kinds.isDisjoint(with:["document","phone","monitor","screen","food","plate","tableware"]) { score -= 2 }
                    return score
                }
                guard let next = remaining.max(by:{ merit($0) < merit($1) }) else { break }
                chosen.append(next)
            }
            guard chosen.contains(where: { previous[$0.key] == nil }) else { throw RecapRequest.Problem.unclear(change.target) }
            taken.formUnion(chosen.map(\.key))
            chosen += pinned
            chosen.sort { $0.date < $1.date }
            // Keep a title with its original lead when the continuation comes first.
            if let anchor = existing.first,let first = chosen.first,first.date < anchor.items[0].date,
               let index = scenes.firstIndex(where: { $0.items.first?.key == anchor.items.first?.key }) {
                label = scenes[index].title
                scenes[index].title = nil
            }
            for offset in stride(from:0,to:chosen.count,by:3) {
                let batch = Array(chosen.dropFirst(offset).prefix(3))
                scenes.append(Scene(month:calendar.component(.month,from:batch[0].date),quick:false,
                                    items:batch,title:offset == 0 ? label : nil,sport:sport))
            }
        }
        guard scenes.contains(where: { !$0.quick }) else { throw RecapFailure.empty }
        return scenes.sorted { a,b in
            if a.month != b.month { return a.month < b.month }
            if a.quick != b.quick { return a.quick }
            return a.items[0].date < b.items[0].date
        }
    }
}

/// Only the fields needed by EditCopilot. Never encode an editor snapshot, a
/// media identifier, a chapter, the selected Photos set or an asset URL.
struct RecapTimeline: Codable, Sendable, Equatable {
    struct Clip: Codable, Sendable, Equatable {
        let start, length, offset: Double
        let source: Double?
        let kind: String
        let rate: Double
        let transition: String?
        let overlap: Double?
        let look: String?
    }

    struct Title: Codable, Sendable, Equatable {
        let text: String
        let start, end: Double
        let size: Double?
        let color, font: String?
        let x, y: Double?
    }

    let clips: [Clip]
    let titles: [Title]

    init(draft: RecapDraft) throws {
        let document = EditorDocument(snapshot: draft.snapshot)
        let projection = NativeEditorInteraction.timelineProjection(
            slots: document.clips, carousel: nil, splitSections: document.splitScreenSections)
        var starts = [Int: Double]()
        for window in projection.baseClipWindows { starts[window.sourceIndex] = window.start }
        clips = try document.clips.enumerated().map { index, slot in
            guard let start = starts[index], let duration = slot.durationS, duration > 0 else {
                throw RecapRequest.Problem.unavailable
            }
            let source = draft.media[slot.clipIndex]?.duration
            return Clip(start: max(0, start), length: duration, offset: slot.inS, source: source,
                        kind: slot.isBlank ? "blank" : (source == nil ? "image" : "video"),
                        rate: slot.raw["playback_rate"]?.numberValue ?? 1,
                        transition: slot.transitionAfter == "cut" ? nil : slot.transitionAfter,
                        overlap: slot.transitionDurationS, look: slot.lookPreset)
        }
        titles = document.textElements.map { bar in
            let color = bar.raw["color"]?.stringValue
            return Title(text: bar.text, start: bar.startS, end: bar.endS,
                         size: bar.raw["size_px"]?.numberValue,
                         color: color?.hasPrefix("#") == true ? color : nil,
                         font: bar.raw["font_family"]?.stringValue,
                         x: bar.raw["x_frac"]?.numberValue, y: bar.raw["y_frac"]?.numberValue)
        }
    }
}

/// The compiler returns complete changed lanes using revision-local aliases.
/// All other fields (including split membership and recap animation) stay local.
struct RecapEdit: Codable, Sendable {
    var titles: [[String: JSONValue]]?
    var clips: [[String: JSONValue]]?

    private static let style: Set<String> = [
        "size_px", "alignment", "color", "font_family", "highlight_color", "effect", "position",
        "stroke_width", "stroke_color", "shadow_enabled", "x_frac", "y_frac", "rotation_deg",
        "animation", "animation_in", "animation_out", "animation_loop", "background_color",
        "background_enabled", "bold", "italic", "underline", "line_spacing", "letter_spacing",
        "max_width_frac", "text_case", "bend"
    ]

    func stage(in document: inout EditorDocument, draft: RecapDraft) throws {
        let invalid = RecapRequest.Problem.stale
        if let rows = titles {
            guard rows.count <= 200 else { throw invalid }
            let current = document.textElements
            var seen = Set<String>()
            document.textElements = try rows.map { row in
                guard let key = row["id"]?.stringValue, seen.insert(key).inserted,
                      let text = row["text"]?.stringValue, text.count <= 2000,
                      let start = row["start_s"]?.numberValue, let end = row["end_s"]?.numberValue,
                      start >= 0, start < end, end <= 86400 else { throw invalid }
                var item: EditorTextElement
                if key.first == "t", let index = Int(key.dropFirst()) {
                    guard current.indices.contains(index) else { throw invalid }
                    item = current[index]
                } else {
                    item = EditorTextElement(id: UUID().uuidString, text: text, startS: start, endS: end, raw: [:])
                }
                item.text = text
                item.startS = start
                item.endS = end
                for (field, value) in row where Self.style.contains(field) { item.raw[field] = value }
                return item
            }
        }
        if let rows = clips {
            let current = document.clips
            var seen = Set<Int>()
            guard current.count == rows.count else { throw invalid }
            var next = [EditorTimelineSlot]()
            var transitions = [(Int, String, Double?)]()
            for row in rows {
                guard let key = row["slot_id"]?.stringValue, key.first == "s",
                      let i = Int(key.dropFirst()), current.indices.contains(i), seen.insert(i).inserted,
                      let offset = row["in_s"]?.numberValue, let length = row["duration_s"]?.numberValue,
                      offset >= 0, length > 0, length <= 86400 else { throw invalid }
                var slot = current[i]
                if row["removed"] == .bool(true) {
                    slot.removed = true
                    document.tombstones.append(slot)
                    continue
                }
                if let duration = draft.media[slot.clipIndex]?.duration,
                   offset + length * (slot.raw["playback_rate"]?.numberValue ?? 1) > duration + 0.033 {
                    throw invalid
                }
                slot.inS = offset
                slot.durationS = length
                if let look = row["look_preset"]?.stringValue {
                    guard NativeEditorWireContract.lookPresets.contains(look) else { throw invalid }
                    slot.lookPreset = look
                    slot.lookAdjustments = nil
                }
                if let transition = row["transition_after"]?.stringValue {
                    guard NativeEditorWireContract.transitions.contains(transition) else { throw invalid }
                    let duration = row["transition_duration_s"]?.numberValue
                    guard duration.map({ (0.1...0.3).contains($0) }) ?? true else { throw invalid }
                    transitions.append((next.count, transition, transition == "cut" ? nil : duration))
                }
                next.append(slot)
            }
            guard next.contains(where: { !$0.isBlank }) else { throw invalid }
            document.clips = next
            for (index, transition, duration) in transitions {
                NativeEditorSession.applyClipTransition(to: &document, index: index, transition: transition, duration: duration)
            }
            // transactDocument validates after reflowing deletions and removing
            // empty sections. A vacant panel is not yet valid at this point.
        }
    }
}

extension NativeEditorSession {
    func applyRecapEdit(_ edit: RecapEdit, expected: RecapChatContext) throws {
        guard let draft = recapDraft, expected == RecapChatContext(draft: draft), !hasUnsavedChanges else {
            throw RecapRequest.Problem.stale
        }
        var next = document
        try edit.stage(in: &next, draft: draft)
        var sections = Set<EditorSection>()
        if next.clips != document.clips { sections.insert(.timeline) }
        if next.textElements != document.textElements { sections.insert(.text) }
        guard !sections.isEmpty, transactDocument(sections: sections, rebasesSerialOrder: true, { $0 = next }) else {
            throw RecapRequest.Problem.unavailable
        }
    }
}
