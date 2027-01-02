import Accelerate
import CoreLocation
import Photos

/// All evidence here belongs to one scan. No account or network inputs.
enum RecapStory {
    typealias Moment = RecapBuilder.Moment
    typealias Scene = RecapBuilder.Scene

    static func sessions(_ items: [Moment], calendar: Calendar) -> [[Moment]] {
        var groups = [[Moment]]()
        for item in items {
            if let last = groups.last?.last {
                let gap = item.date.timeIntervalSince(last.date)
                let distance = last.asset.location.flatMap { a in item.asset.location.map { a.distance(from: $0) } }
                if gap < 9000, calendar.isDate(item.date, inSameDayAs: last.date),
                   (distance ?? 0) < 6500 || gap < 600 {
                    groups[groups.count - 1].append(item)
                    continue
                }
            }
            groups.append([item])
        }
        return groups
    }

    // Mix stills with motion, and separate samples in time. A long burst of
    // contrasty video thumbnails must not spend the entire day's Vision budget.
    static func sample(_ items: [Moment], calendar: Calendar) -> Set<String> {
        var picks = [(Double, String)]()
        for group in sessions(items, calendar: calendar) {
            let size = Double(group.count)
            let quota = min(13, 2 + Int(size.squareRoot() * 1.5))
            var pool = group, chosen = [Moment]()
            for slot in 0..<min(group.count, quota) {
                func value(_ m: Moment) -> Double {
                    let gap = chosen.map { abs($0.date.timeIntervalSince(m.date)) }.min() ?? 600
                    let mix = m.video == (slot % 3 == 1) ? 0.24 : 0
                    let repeatFrame = chosen.contains { ($0.hash ^ m.hash).nonzeroBitCount < 12 }
                    return m.score + mix + min(0.23, gap / 1200) - (repeatFrame ? 0.6 : 0)
                }
                guard let best = pool.max(by: { value($0) < value($1) }) else { break }
                chosen.append(best)
                pool.removeAll { $0.key == best.key }
                let weight = (slot == 0 ? 0.65 : 0) + min(8, size.squareRoot()) / Double(slot + 1)
                picks.append((weight, best.key))
            }
        }
        // Reserve a small share for each month before large sessions compete
        // for the rest. Keep the original Vision budget.
        let byKey = Dictionary(uniqueKeysWithValues:items.map { ($0.key, calendar.component(.month,from:$0.date)) })
        let ordered = picks.sorted { $0.0 > $1.0 }
        var counts = [Int:Int]()
        var result = Set<String>()
        for (_,key) in ordered {
            guard let month = byKey[key], counts[month,default:0] < 16 else { continue }
            counts[month,default:0] += 1
            result.insert(key)
        }
        for (_,key) in ordered where result.count < 814 { result.insert(key) }
        return result
    }

    /// A burst is one observation. Count different days, discount the ubiquitous
    /// selfie subject, and discard embeddings before building the draft.
    static func recurrence(_ items: inout [Moment], calendar: Calendar) -> [String:Double] {
        let days = items.map { calendar.startOfDay(for: $0.date) }
        let indices = items.indices.filter { !items[$0].signals.vectors.isEmpty }
        var matches = 0, faces = 0
        for i in indices {
            for vector in items[i].signals.vectors {
                faces += 1
                var otherDays = Set<Date>()
                for j in indices where days[i] != days[j] && !otherDays.contains(days[j]) {
                    if items[j].signals.vectors.contains(where: { vDSP.dot(vector, $0) >= 0.54 }) {
                        otherDays.insert(days[j])
                    }
                }
                guard !otherDays.isEmpty else { continue }
                matches += 1
                let strength = otherDays.count >= 12 ? 0.25 : min(1, 0.45 + 0.18 * Double(otherDays.count))
                items[i].signals.recurrence = min(1.6, items[i].signals.recurrence + strength)
            }
        }
        for i in items.indices { items[i].signals.vectors.removeAll() }
        return ["faceSamples": Double(faces), "crossDayFaces": Double(matches),
                "recurringShots": Double(items.filter { $0.signals.recurrence > 0 }.count),
                "expressiveShots": Double(items.filter { $0.signals.smile }.count)]
    }

    private static let ceremony: Set<String> = ["bride","groom","wedding","wedding dress","wedding gown",
        "graduation","graduation cap","mortarboard","veil","tuxedo","wedding ceremony","bridesmaid","ceremony"]
    private static let special: Set<String> = ["suit","formal wear","dress","gown","necktie","tie","bouquet",
        "balloon","party","celebration","dance","dancing","cake","birthday cake","banquet","hug","kiss","champagne"]
    private static let action: Set<String> = ["running","runner","marathon","race","racing","volleyball",
        "surfing","skiing","swimming","tennis","cycling","hiking","dancing","concert","festival","stage"]
    static let arena: Set<String> = ["stadium","arena","soccer","soccer field","baseball","football","bleachers"]
    private static let scenery: Set<String> = ["landscape","mountain","beach","sea","sunset sunrise","market",
        "architecture","monument","castle","bridge","church","skyline","lake","concert","crowd","stage"]
    private static let clutter: Set<String> = ["screenshot","document","receipt","text","computer screen",
        "monitor","laptop","mobile phone","bottle","menu","paper","display","screen","electronics"]

    private static func has(_ m: Moment, _ tags: Set<String>) -> Bool {
        !m.signals.kinds.isDisjoint(with: tags)
    }

    // Prioritize groups with people across different views, including those
    // missed by the first cut. Sample all months without an event calendar.
    static func gatherings(_ items: [Moment], calendar: Calendar) -> [[Moment]] {
        var candidates = [(score: Double, group: [Moment])]()
        for group in sessions(items,calendar:calendar) {
            let clean = group.filter { !$0.signals.distraction && !has($0,clutter) }
            guard clean.count >= 4 else { continue }
            let groups = clean.filter { $0.signals.faces >= 2 }.count
            let formal = clean.filter { has($0,ceremony) || has($0,special) }.count
            let venue = clean.contains { has($0,arena) }
            guard groups > 0 || formal > 0 || venue else { continue }
            let mixed = clean.contains(where: \.video) && clean.contains(where: { !$0.video })
            let score = Double(min(groups,3)) + Double(min(formal,2)) +
                (mixed ? 0.8 : 0) + min(1.5,Double(clean.count)/12)
            candidates.append((score + (venue ? 1.5 : 0),clean))
        }
        return candidates.sorted { $0.score > $1.score }.prefix(36).map(\.group)
    }

    private static func value(_ m: Moment) -> Double {
        let info = m.signals
        var v = m.rank + 0.28 * info.recurrence + (info.smile ? 0.25 : 0)
        if has(m, ceremony) { v += 0.65 }
        if info.occasion != nil { v += 1.7 + min(1,info.occasionStrength / 5) }
        if has(m, special) && info.faces > 0 { v += 0.23 }
        if has(m, action) { v += 0.27 }
        if !info.analyzed { v -= 0.37 }
        if m.asset.location != nil { v += 0.14 }
        if m.video { v += 0.12 }
        if info.faces == 0 && has(m, clutter) { v -= 1.0 }
        if m.video && m.asset.duration < 1.6 { v -= 0.25 }
        return v
    }

    private struct Event {
        let month: Int
        let items: [Moment]
        let merit: Double
        let venue: String?
        let stadium: Bool
        let milestone: Bool
        let kind: String
        var date: Date { items[0].date }
    }

    // A field or crowd alone isn't a fixture. Use the same corroboration
    // for shortlist, venue resolution, and matching the finished scene.
    static func gameEvidence(_ items: [Moment]) -> Bool {
        let views = items.filter { !$0.signals.distraction }
        guard !views.contains(where: { $0.signals.occasion != nil || has($0,ceremony) }) else { return false }
        let strong = views.filter { has($0,arena) || $0.signals.matchView }
        guard let first = strong.first else { return false }
        if strong.dropFirst().contains(where: { !duplicate(first,$0) }) { return true }
        let field = has(first,["soccer","baseball","stadium","football","bleachers"]) &&
            has(first,["grass","field","recreation","soccer","baseball"])
        return (field || first.signals.matchView) && views.contains { m in
            !duplicate(first,m) && (m.signals.faces >= 2 || has(m,["crowd","spectator","ballgames"]) ||
                !m.signals.hints.isDisjoint(with:arena))
        }
    }

    static func publicCandidates(_ items: [Moment], calendar: Calendar) -> [RecapCalendar.Candidate] {
        let groups = sessions(items,calendar:calendar).compactMap { group -> Scene? in
            let clean = group.filter { !$0.signals.distraction && !has($0,clutter) }
            guard clean.count >= 4, !clean.contains(where: {
                has($0,ceremony.union(["gown","birthday","birthday cake","bouquet","graduation","tuxedo","wedding"]))
            }) else { return nil }
            let observed = clean.filter { $0.signals.analyzed }
            let field = observed.contains { has($0,arena) && has($0,["grass","field","soccer","baseball","football"]) }
            let street = observed.contains { has($0,["crowd","audience","spectator"]) } &&
                observed.contains { has($0,["street","road","flag","parade","festival","market","stall","booth"]) }
            // Stage lighting alone can also be a private reception.
            let show = observed.contains { has($0,["concert","stage","festival","singer","microphone"]) }
            guard field || street || show else { return nil }
            return Scene(month:0,quick:false,items:observed,context:clean)
        }
        let albums = occasionAlbums(groups)
        return groups.compactMap { scene in
            guard !scene.context.contains(where: { albums[$0.key] != nil }),
                  occasion(scene,albums:albums) == nil else { return nil }
            return RecapCalendar.candidate(scene)
        }.sorted {
            if $0.strength != $1.strength { return $0.strength > $1.strength }
            return $0.moments[0].date < $1.moments[0].date
        }
    }

    private static func event(_ items: [Moment], calendar: Calendar) -> Event {
        let observed = items.filter { $0.signals.analyzed }
        let groups = observed.filter { $0.signals.faces >= 2 }.count
        let reactions = observed.filter { $0.signals.smile }.count
        let formal = observed.filter { has($0, special) }.count
        let rituals = observed.filter { $0.signals.occasion != nil || has($0, ceremony) }.count
        let active = observed.filter { has($0, action) }.count
        let location = items.compactMap { $0.asset.location?.coordinate }.first.map {
            "\(Int(($0.latitude * 100).rounded()))/\(Int(($0.longitude * 100).rounded()))"
        }
        let crowd = observed.filter { has($0, ["crowd","festival","audience","arena","stadium"]) }.count
        let pitch = observed.filter { has($0, arena) }.count
        // A camera pointed at a stadium can also be recording a graduation.
        // Prefer ceremony evidence. A single venue view needs corroboration.
        let matches = observed.filter { $0.signals.matchView }.count
        let attendance = matches >= 2 || (pitch > 0 && groups > 0 &&
            observed.contains { has($0,["stadium","soccer field","football","baseball"]) } &&
            observed.contains { has($0,["grass","field","bleachers"]) } &&
            observed.contains { m in m.signals.faces >= 2 && !has(m,arena) })
        let stadium = (pitch >= 2 || attendance || gameEvidence(observed)) && rituals == 0
        let milestone = rituals > 0 || (formal >= 2 && groups > 0)
        let mix = items.contains(where: \.video) && items.contains { !$0.video }
        let spans = Set(items.map { Int($0.date.timeIntervalSince1970 / 300) }).count
        let best = items.map(value).sorted(by: >).prefix(3)
        let locationCount = items.filter { $0.asset.location != nil }.count
        var merit = 0.64 * best.reduce(0,+) / Double(best.count)
        // Independent views over time carry more evidence than imported bursts.
        merit += min(1.2, Double(spans) * 0.14)
        merit += min(1.0, Double(locationCount) * 0.10)
        if observed.contains(where: { $0.signals.occasion != nil }) { merit += 2 }
        if items.count >= 8 && groups > 0 { merit += 0.4 }
        merit += min(0.95, log2(Double(items.count)) * 0.20) + min(0.42, Double(spans - 1) * 0.075)
        merit += min(0.50, Double(groups) * 0.15) + min(0.4, Double(reactions) * 0.12)
        merit += min(0.5, observed.map { $0.signals.recurrence }.reduce(0,+) * 0.15)
        if mix { merit += 0.30 }
        // Prefer corroborated group activities over pictures of tables, hotel
        // rooms and miscellaneous imports. A venue without action is weak.
        if rituals >= 2 && crowd > 0 && locationCount >= 5 { merit += 1.65 }
        if pitch >= 2 && location != nil { merit += 0.85 }
        if stadium && attendance && spans >= 2 { merit += 1.25 }
        if crowd > 0 && mix && spans >= 4 { merit += 0.5 }
        if items.count >= 30 && mix && locationCount >= 10 { merit += 0.6 }
        if groups == 0 && active == 0 && crowd == 0 && rituals == 0 { merit -= 0.95 }
        if observed.filter({ has($0, ["plate","utensil","tableware","bowl","food"]) }).count * 2 >= max(1,observed.count) { merit -= 1.35 }
        if !stadium {
            merit += min(1.8, Double(rituals) * 0.95 + Double(formal) * 0.32)
            merit += min(0.95, Double(active) * 0.42)
        }
        if items.contains(where: { $0.asset.location != nil }) { merit += 0.28 }
        if items.count < 3 { merit -= 0.65 }
        if items.count > 2 && spans == 1 { merit -= 1.25 }
        if locationCount >= 15 && pitch >= 2 && groups == 0 { merit += 1.3 }
        if locationCount >= 15 && groups > 0 && pitch >= 1 { merit += 0.45 }
        // Give a distinctive public scene a chance against repeated viewpoints.
        let culture = Self.culture(items)
        if culture != nil && locationCount >= 3 && spans > 1 { merit += culture == "Concert" ? 0.8 : 2.8 }
        let kind = culture ?? (stadium ? "stadium" : milestone ? "ceremony" : active > 0 ? "activity" : groups > 0 ? "gathering" : "place")
        return Event(month: calendar.component(.month, from: items[0].date), items: items, merit: merit,
                     venue: location, stadium: stadium, milestone: milestone, kind: kind)
    }

    static func reserveScore(_ m: Moment) -> Double? {
        guard m.signals.analyzed, !m.signals.distraction, !has(m,clutter),
              !m.video || m.asset.duration >= 1.6 else { return nil }
        let subject = m.signals.faces > 0 || m.signals.occasion != nil || has(m,scenery) ||
            has(m,action) || has(m,ceremony) || has(m,arena)
        guard subject || m.rank > 0.15 else { return nil }
        return value(m) + (subject ? 1 : 0)
    }

    static func duplicate(_ a: Moment, _ b: Moment) -> Bool {
        let gap = abs(a.date.timeIntervalSince(b.date))
        return gap < 3 || (a.hash ^ b.hash).nonzeroBitCount <= (gap < 9000 ? 15 : 9) ||
            (gap < 35 && a.signals.faces > 0 && a.signals.faces == b.signals.faces && a.wide == b.wide && a.video == b.video)
    }

    private static func sequence(_ event: Event) -> [Moment] {
        var selected = [Moment]()
        let outdoor = event.items.filter { has($0, ["outdoor","crowd","field","arena","sky","stadium"]) }.count
        let supported = event.items.filter { m in
            guard m.signals.analyzed else { return false }
            if m.signals.distraction || has(m, clutter) { return false }
            if event.milestone && m.signals.occasion != nil { return true }
            if event.stadium && m.signals.matchView { return true }
            if outdoor >= 3 && m.signals.faces < 2 && !has(m, scenery.union(arena).union(action)) &&
               !has(m, ["outdoor","crowd","sky","field"]) { return false }
            if outdoor >= 3 && has(m, ["tableware","meal","utensil","plate","bowl","kitchen","furniture"]) { return false }
            if event.stadium && !has(m,arena) && !m.signals.matchView && m.signals.faces < 2 && !has(m,["crowd","field","spectator"]) { return false }
            return true
        }
        // A scene earns its extra panels by showing another angle, an
        // action or a reaction. No names or account-specific rules here.
        enum Beat: Hashable { case setting, action, reaction, people }
        func beats(_ m: Moment) -> Set<Beat> {
            var beats = Set<Beat>()
            if has(m, scenery) || has(m, arena) { beats.insert(.setting) }
            if has(m, action) || has(m, ceremony) || has(m, ["hug","kiss","dance"]) { beats.insert(.action) }
            if m.signals.smile { beats.insert(.reaction) }
            if m.signals.faces > 0 { beats.insert(.people) }
            return beats
        }
        let pool = supported
        var covered = Set<Beat>()
        for _ in 0..<3 {
            let remaining = pool.filter { m in !selected.contains { duplicate(m, $0) } }
            func quality(_ m: Moment) -> Double {
                var q = value(m)
                let contributions = beats(m)
                if event.stadium && !selected.contains(where: { has($0,arena) || $0.signals.matchView }) {
                    if has(m,arena) { q += 1.05 }
                    else if m.signals.matchView { q += 0.55 }
                }
                if !selected.isEmpty {
                    let fresh = contributions.subtracting(covered)
                    if fresh.isEmpty { q -= 0.58 }
                    else { q += min(1, Double(fresh.count) * 0.56) }
                    if fresh.contains(.reaction) { q += 0.28 }
                }
                if m.video && m.asset.duration >= 1.6 && !contributions.isEmpty {
                    q += contributions.contains(.action) ? 0.65 : 0.36
                }
                if contributions.isEmpty && !m.video && !has(m, special) { q -= 0.42 }
                if m.signals.faces == 1 && !m.signals.smile && !m.video { q -= 0.28 }
                if m.wide { q += 0.17 }
                if m.signals.faces >= 2 { q += 0.20 }
                if has(m, ["tableware","furniture","meal","utensil","plate","bowl","kitchen"]) && !event.milestone { q -= 0.48 }
                if outdoor >= 3 && has(m, ["crowd","field","arena","outdoor","stadium"]) { q += 0.31 }
                if event.milestone && has(m, special) { q += 0.40 }
                if m.signals.faces > 0 && !selected.contains(where: { $0.signals.faces > 0 }) { q += 0.38 }
                if m.video && !selected.contains(where: \.video) { q += 0.83 }
                if m.video && has(m, ["crowd","outdoor","stadium","field","party","dance"]) { q += 0.32 }
                if m.signals.faces == 0 && !m.video && !has(m, scenery) && !has(m, arena) && !has(m, ceremony) { q -= 0.30 }
                if m.signals.faces == 0 && !m.signals.analyzed { q -= 0.30 }
                if has(m, ceremony) || has(m, action) { q += 0.44 }
                if !selected.isEmpty {
                    if has(m, scenery) || has(m, arena) { q += 0.38 }
                    if m.signals.faces == 0 && selected.allSatisfy({ $0.signals.faces > 0 }) {
                        q += has(m, scenery) || has(m, arena) || has(m, action) ? 0.45 : -0.40
                    }
                    if selected.allSatisfy({ $0.signals.faces > 0 }) && m.signals.faces == 0 &&
                       !has(m, scenery) && !has(m, ceremony) && !has(m, action) && !has(m, arena) { q -= 0.65 }
                    if outdoor >= 3 && has(m, ["crowd","outdoor"]) && m.video { q += 0.30 }
                    if m.wide && selected.allSatisfy(\.wide) { q += 0.41 }
                    if !m.wide && selected.count == 2 && selected.allSatisfy(\.wide) { q -= 0.28 }
                    if m.signals.faces == 1 && selected.contains(where: { $0.signals.faces == 1 }) { q -= 0.55 }
                    if selected.allSatisfy({ abs(m.date.timeIntervalSince($0.date)) > 300 }) { q += 0.25 }
                }
                return q
            }
            guard let next = remaining.max(by: { quality($0) < quality($1) }),
                  selected.isEmpty || quality(next) > 0.30 else { break }
            selected.append(next)
            covered.formUnion(beats(next))
        }
        return selected.sorted { $0.date < $1.date }
    }

    // Spend the last analysis budget on alternate angles inside shortlisted
    // events. Keep the intro and transitions disjoint from the new highlights.
    static func detailKeys(_ plan: [Scene]) -> Set<String> {
        var ids = Set<String>()
        for scene in plan where !scene.quick {
            let pool = scene.context.filter { !$0.signals.analyzed }
            let count = min(pool.count, min(12, 2 + Int(Double(pool.count).squareRoot())))
            for n in 0..<count {
                ids.insert(pool[(2*n+1)*pool.count/(2*count)].key)
            }
        }
        return ids
    }

    static func recut(_ plan: [Scene], details: [String:Moment], sampled: Set<String>, calendar: Calendar) -> [Scene] {
        let reserved = plan.filter(\.quick).flatMap(\.items)
        var extraBudget = 60
        return plan.compactMap { scene -> Scene? in
            guard !scene.quick else { return scene }
            let context = scene.context.compactMap { sampled.contains($0.key) ? details[$0.key] : $0 }
            let pool = context.filter { m in !reserved.contains(where: { duplicate(m, $0) }) }
            guard !pool.isEmpty else { return nil }
            let candidate = event(pool,calendar:calendar)
            var shots = sequence(candidate)
            // Spend deeper coverage only on a coherent event. Keep the
            // strongest three as the fallback when distinct takes run out.
            if extraBudget >= 3, shots.count >= 2, shots.filter(\.video).count <= 2,
               candidate.milestone || candidate.stadium || candidate.merit >= 3.7 {
                var angles = [Moment]()
                let available = pool.filter { m in
                    m.signals.analyzed && !m.signals.distraction && !has(m,clutter) &&
                    (m.signals.faces >= 2 || m.signals.smile || has(m,arena) || has(m,scenery) ||
                        has(m,ceremony) || has(m,action) || m.signals.occasion != nil || m.signals.matchView)
                }
                var moving = shots.filter(\.video).count
                for m in available.sorted(by:{ value($0) > value($1) }) {
                    if m.video && (moving >= 2 || m.asset.duration < 1.6) { continue }
                    guard !shots.contains(where:{ duplicate(m,$0) }),
                          !angles.contains(where:{ duplicate(m,$0) }) else { continue }
                    if m.video { moving += 1 }
                    angles.append(m)
                    if angles.count == min(extraBudget,9) { break }
                }
                if angles.count + shots.count >= 5 {
                    extraBudget -= angles.count
                    shots = (shots + angles).sorted { $0.date < $1.date }
                }
            }
            guard !shots.isEmpty else { return nil }
            // A cluster of unrelated solo close-ups has no shared visual scene.
            if plan.filter({ !$0.quick && $0.month == scene.month }).count > 1 && !candidate.milestone && !candidate.stadium &&
               shots.allSatisfy({ $0.signals.faces <= 1 && !has($0, action) && !has($0, scenery) &&
                   !has($0, ["outdoor","crowd","festival","audience","stage"]) }) &&
               !context.contains(where: { has($0, ["concert","stage","crowd","audience","party","outdoor"]) }) {
                return nil
            }
            return Scene(month: scene.month, quick:false, items:shots, sport:scene.sport, context:context)
        }
    }

    static func choose(_ items: [Moment], calendar: Calendar, auditID: UUID?) -> [Scene] {
        let events = sessions(items, calendar: calendar).compactMap { group -> Event? in
            let clean = group.filter {
                !$0.signals.distraction && (!has($0, clutter) || has($0, arena) || has($0, action))
            }
            guard !clean.isEmpty else { return nil }
            return event(clean, calendar: calendar)
        }
        let months = Set(events.map(\.month)).sorted()
        #if DEBUG
        if let auditID {
            var rows = [[String:String]]()
            for e in events where e.items.count >= 4 {
                let details = e.items.filter { $0.signals.analyzed }
                let words = details.flatMap { $0.signals.kinds }
                let tags = Set(words).sorted().joined(separator: ",")
                let counts = [e.items.count,details.count,e.items.filter { $0.asset.location != nil }.count,
                              e.items.filter(\.video).count,details.filter { $0.signals.faces > 1 }.count,
                              details.filter { $0.signals.smile }.count]
                rows.append(["day": String(calendar.ordinality(of: .day, in: .year, for: e.date) ?? 0),
                             "kind": e.kind, "counts": counts.map(String.init).joined(separator: ","),
                             "score":String(format:"%.2f", e.merit), "tags":tags])
            }
            let url = URL.documentsDirectory.appending(path:auditID.uuidString + "-signals.json")
            try? JSONEncoder().encode(rows).write(to:url,options:[.atomic,.completeFileProtection])
        }
        #endif
        // A multi-day visit can be less photogenic than four routine
        // outings near home. Reserve space for independently supported trips.
        let destinations = RecapDestinations(items)
        var trips = [String:String]()
        for event in events where !event.stadium && !event.milestone && event.items.count >= 6 {
            let views = event.items.filter { $0.signals.analyzed && (has($0,scenery) || $0.signals.faces > 0 || has($0,action)) }
            guard views.count >= 2 else { continue }
            let scene = Scene(month:event.month,quick:false,items:views,context:event.items)
            trips[event.items[0].key] = destinations.destination(scene)
        }
        var picked = [Event]()
        func priority(_ e: Event) -> Double {
            let sameMonth = picked.filter { $0.month == e.month }
            if sameMonth.count >= 4 || sameMonth.contains(where: { abs($0.date.timeIntervalSince(e.date)) < 10800 || ($0.kind == e.kind && calendar.isDate($0.date, inSameDayAs:e.date)) }) { return -.infinity }
            var v = e.merit - Double(sameMonth.count) * 0.65
            if let trip = trips[e.items[0].key], !picked.contains(where:{trips[$0.items[0].key] == trip}) {
                v += 2.2
            }
            if e.items.contains(where:{ $0.signals.occasion == .graduation }) { v += 1.25 }
            if sameMonth.contains(where: { $0.kind == e.kind && abs($0.date.timeIntervalSince(e.date)) < 129600 }) {
                v -= 1.25
            }
            if sameMonth.contains(where: { $0.kind == "ceremony" && e.kind == "ceremony" &&
                    abs($0.date.timeIntervalSince(e.date)) < 129600 }) { return -.infinity }
            if e.stadium {
                // Two visits to the same ground need not be the same game.
                if sameMonth.contains(where: { $0.stadium && calendar.isDate($0.date,inSameDayAs:e.date) }) {
                    return -.infinity
                }
                let visits = picked.filter(\.stadium)
                v -= min(0.75, 0.15 * Double(visits.count))
                if e.venue != nil && visits.contains(where: { $0.venue == e.venue }) { v -= 0.35 }
            }
            if !e.milestone && !e.stadium && sameMonth.contains(where: { $0.kind == e.kind }) { v -= 0.7 }
            return v
        }
        // Let each month compete once, then allocate the remaining space across
        // the whole year. No requirement that an event be publicly identifiable.
        for month in months {
            if let lead = events.filter({ $0.month == month }).max(by: { priority($0) < priority($1) }) {
                picked.append(lead)
            }
        }
        // Spend additional time on complete, distinct groups. After the
        // first nineteen scenes, skip marginal or single-shot extensions.
        while picked.count < 26 {
            let extending = picked.count >= 19
            let ranked = events.map { ($0, priority($0)) }.filter { $0.1 >= (extending ? 2.5 : 1.75) }
            guard let extra = ranked.sorted(by: { $0.1 > $1.1 }).first(where: { entry in
                !extending || (entry.0.items.count >= 3 && sequence(entry.0).count >= 2)
            })?.0 else { break }
            picked.append(extra)
        }
        // One extra slot for a well-supported return visit that just missed
        // the annual cutoff. Never displace an existing milestone for it.
        if picked.filter(\.stadium).count >= 2,
           let visit = events.filter({ $0.stadium && $0.items.contains { $0.signals.faces >= 2 } })
                .max(by: { priority($0) < priority($1) }), priority(visit) >= 3.25 {
            picked.append(visit)
        }
        var scenes = [Scene]()
        var used = [Moment]()
        for month in months {
            var highlights = [Scene]()
            for e in picked.filter({ $0.month == month }).sorted(by: { $0.date < $1.date }) {
                let shots = sequence(e)
                // A first thumbnail can be a sign or a dark frame. Give the
                // detail pass a chance to recover a stronger angle before dropping it.
                used += shots
                highlights.append(Scene(month: month, quick: false, items: shots, sport: e.stadium, context: e.items))
            }
            var extras = [Moment]()
            let local = events.filter { $0.month == month }.flatMap(\.items)
            let clean = local.filter {
                $0.signals.analyzed && !$0.signals.distraction && !has($0, clutter)
            }
            // Small collections of art, abstract footage or trips may have
            // no recognized people or activities. Keep distinct non-utility
            // images as quick cuts, never assign them a guessed event.
            let labeled = clean.filter { $0.signals.faces >= 2 || has($0, scenery) || has($0, action) || has($0, ceremony) }
            let unclassified = labeled.isEmpty && local.count <= 12
            let candidates = unclassified ? clean : labeled.filter { $0.signals.occasion == nil }
            for m in candidates.sorted(by: { value($0) > value($1) }) {
                guard !used.contains(where: { duplicate($0,m) }),
                      !extras.contains(where: { !unclassified && abs($0.date.timeIntervalSince(m.date)) < 150 }) else { continue }
                if m.video && (extras.filter(\.video).count >= 2 || m.asset.duration < 1.6) { continue }
                extras.append(m)
                used.append(m)
                if extras.count == 12 { break }
            }
            if extras.count < 9 {
                // Pick another expressive moment from the same outing only
                // after giving other sessions their chance.
                for m in clean.sorted(by: { value($0) > value($1) }) {
                    guard !m.video, m.signals.occasion == nil, m.signals.smile || m.signals.faces >= 2 ||
                          has(m,arena) || has(m,scenery) || has(m,action),
                          !used.contains(where:{ duplicate(m,$0) }) else { continue }
                    extras.append(m)
                    used.append(m)
                    if extras.count == 9 { break }
                }
            }
            if !extras.isEmpty { scenes.append(Scene(month: month, quick: true, items: extras.sorted { $0.date < $1.date })) }
            scenes += highlights
        }
        var days = Set<Date>()
        var opening = [Moment]()
        for m in items.filter({ !$0.video && ($0.signals.faces >= 2 || $0.signals.smile || has($0, scenery)) &&
            !$0.signals.distraction && !has($0, clutter) }).sorted(by: { value($0) > value($1) }) {
            guard !used.contains(where: { duplicate($0,m) }), days.insert(calendar.startOfDay(for:m.date)).inserted else { continue }
            opening.append(m)
            used.append(m)
            if opening.count == 12 { break }
        }
        let originalScenes = scenes
        if opening.count < 12 {
            for index in scenes.indices.reversed() where scenes[index].quick && scenes[index].items.count > 6 {
                guard let pick = scenes[index].items.lastIndex(where: { !$0.video && !days.contains(calendar.startOfDay(for:$0.date)) }) else { continue }
                var remaining = scenes[index].items
                let shot = remaining.remove(at:pick)
                scenes[index] = Scene(month:scenes[index].month,quick:true,items:remaining)
                opening.append(shot)
                days.insert(calendar.startOfDay(for:shot.date))
                if opening.count == 12 { break }
            }
        }
        if opening.count < 4 { return originalScenes }
        if opening.count >= 4 {
            scenes.insert(Scene(month: 0, quick: true, items: opening.sorted { $0.date < $1.date }, intro: true), at: 0)
        }
        return scenes
    }
}

extension RecapStory {
    // Naming can only modify the text and its presentation. Check the selected
    // frames as well as the surrounding group before attaching a public event.
    static func named(_ scene: Scene, results: [RecapCalendar.Evidence]) -> Scene {
        guard !scene.quick else { return scene }
        var copy = scene
        var matches = [RecapCalendar.Evidence]()
        for proof in results where proof.title != nil && proof.link != nil {
            let q = proof.request.query
            var near = scene.context.filter { proof.request.keys.contains($0.key) }
            if let lat = proof.listing?.latitude, let lon = proof.listing?.longitude {
                let point = CLLocation(latitude: lat, longitude: lon)
                // A city-wide programme can cover several blocks between verified sites.
                // Require independent decorations and crowd evidence in this same scene.
                let distributed = q.kind == "Street festival" && proof.listing?.multiSite == true &&
                    near.filter { has($0,["flag","decoration","garland","banner","costume","festival"]) }.count >= 2 &&
                    near.contains { has($0,["crowd","audience","spectator"]) }
                let blocks = distributed ? 1250.0 : 310.0
                let radius = q.kind == "Campus ceremony" ? 280.0 : (q.kind == "Street festival" ? blocks : 155.0)
                let day = DateFormatter()
                day.locale = Locale(identifier:"en_US_POSIX")
                day.timeZone = TimeZone(identifier:q.zone)
                day.dateFormat = "yyyy-MM-dd"
                near = near.filter { shot in
                    if q.kind == "Concert", let start = proof.start {
                        return (-3600...14400).contains(shot.date.timeIntervalSince(start))
                    }
                    return day.string(from:shot.date) == q.date
                }
                near = near.filter {
                    guard let location = $0.asset.location, location.distance(from:point) < radius else { return false }
                    return !distributed || RecapDestinations.near(location)?.label == q.place
                }
            }
            let keys = Set(near.map(\.key))
            guard near.count >= 2, scene.items.filter({ keys.contains($0.key) }).count >= (scene.items.count+1)/2 else { continue }
            func count(_ tags: Set<String>) -> Int { near.filter { has($0, tags) }.count }
            switch q.kind {
            case "stadium", "football", "baseball":
                guard near.count >= 3, gameEvidence(near),
                      let start = proof.start, near.contains(where: { (-5400...12600).contains($0.date.timeIntervalSince(start)) })
                else { continue }
            case "Campus ceremony":
                guard count(ceremony.union(["arena","stadium","crowd"])) >= 2 else { continue }
            case "Market":
                guard count(["market","stall","booth","decoration","crowd","arch","shop","christmas","christmas tree","wood processed"]) >= 2 else { continue }
            case "Concert":
                guard let start = proof.start, near.contains(where:{ (-3600...14400).contains($0.date.timeIntervalSince(start)) }),
                      culture(near) == "Concert" else { continue }
            case "Street festival":
                guard culture(scene.context) == "Street festival",
                      count(["flag","decoration","banner","garland","costume","parade","festival","crowd"]) >= 2 else { continue }
            case "Live music":
                guard count(["concert","stage","festival","singer","crowd","musical instrument","audience","party"]) >= 2 else { continue }
            case "road race":
                let movingCrowd = near.filter { $0.video }.count >= 5 && near.count >= 10 &&
                    count(["crowd","spectator"]) >= 1 && count(["outdoor"]) >= 3 &&
                    count(["street","road","fence","barrier"]) >= 2
                let athletes = count(["running","runner","marathon","racing","race"]) > 0 &&
                    count(["crowd","participant","running","runner","marathon","racing","race","athlete","sport"]) >= 2
                guard movingCrowd || athletes else { continue }
            default: continue
            }
            matches.append(proof)
        }
        if matches.count == 1, let proof = matches.first, let name = proof.title {
            let q = proof.request.query
            copy.title = q.kind == "Campus ceremony" ? String(localized:"Graduation") : name
            copy.sport = ["stadium","football","baseball","road race"].contains(q.kind)
            if q.kind == "road race", let city = q.place.components(separatedBy: ", ").first,
               name.localizedCaseInsensitiveContains("marathon"), !name.localizedCaseInsensitiveContains("half") {
                copy.title = String(localized: "\(city) Marathon")
            }
            copy.link = proof.link
        // Clothing and decor can be identical at an engagement and a
        // wedding. Keep the private celebration without asserting which it was.
        } else if matches.isEmpty {
            let activities: [(Set<String>,String)] = [
                (["graduation","graduation cap","mortarboard"], String(localized:"Graduation")),
                (["skiing"], String(localized:"Skiing")),
                (["surfing"], String(localized:"Surfing")),
                (["volleyball"], String(localized:"Volleyball")),
                (["tennis"], String(localized:"Tennis")),
                (["cycling"], String(localized:"Cycling")),
                (["concert","live music"], String(localized:"Live music"))
            ]
            let supported = activities.filter { tags, _ in
                guard scene.items.contains(where: { has($0,tags) }) else { return false }
                let evidence = scene.context.filter { has($0,tags) && !$0.signals.distraction }
                guard let first = evidence.first else { return false }
                return evidence.contains { !duplicate(first,$0) }
            }
            if supported.count == 1 {
                copy.title = supported[0].1
            } else if supported.isEmpty {
                // A confirmed ground is useful even without an attributable game.
                // Resolve only from photos inside this very scene, never another visit.
                let grounds = results.filter { proof in
                    let request = proof.request
                    guard ["stadium","football","baseball"].contains(request.query.kind),
                          request.venue != nil else { return false }
                    let near = scene.context.filter { request.keys.contains($0.key) }
                    return near.count >= 3 && gameEvidence(near) &&
                        scene.items.allSatisfy { request.keys.contains($0.key) }
                }
                if grounds.count == 1, let place = grounds.first?.request.query.place,
                   let ground = place.components(separatedBy:", ").first, (4...32).contains(ground.count),
                   RecapCalendar.isGround(ground) {
                    copy.title = ground
                    copy.sport = true
                }
            }
        }
        return copy
    }
}


// The bundled gazetteer is public data. The travel history and the mapping
// between locations and assets exist only for this invocation.
struct RecapDestinations {
    typealias Moment = RecapBuilder.Moment
    struct City {
        let name: String
        let country: String
        let point: CLLocation
        let population: Double
        var label: String { name + ", " + country }
    }

    private static let index: [Int:[City]] = {
        guard let url = Bundle.main.url(forResource:"RecapPlaces",withExtension:"tsv"),
              let file = try? String(contentsOf:url,encoding:.utf8) else { return [:] }
        var cells = [Int:[City]]()
        for row in file.split(separator:"\n") {
            let fields = row.split(separator:"\t")
            guard fields.count == 5, let x = Double(fields[2]), let y = Double(fields[3]),
                  let population = Double(fields[4]) else { continue }
            let place = City(name:String(fields[0]),country:String(fields[1]),
                             point:CLLocation(latitude:x,longitude:y),population:population)
            cells[Int(floor(x))*400 + Int(floor(y)),default:[]].append(place)
        }
        return cells
    }()

    static func near(_ fix: CLLocation, metropolitan: Bool = false) -> City? {
        let c = fix.coordinate
        let cell = Int(floor(c.latitude))*400 + Int(floor(c.longitude))
        let scale = cos(c.latitude * .pi / 180)
        var best: City?
        var score = Double.infinity
        for x in -1...1 {
            for y in -1...1 {
                for city in index[cell+x*400+y] ?? [] {
                    let p = city.point.coordinate
                    let km = 111 * hypot(p.latitude-c.latitude,(p.longitude-c.longitude)*scale)
                    let radius: Double = city.population >= 500000 ? 16 : (city.population >= 90000 ? 9 : 4)
                    guard km < radius else { continue }
                    let metroBonus = metropolitan && city.population >= 500000 && km < 14 ? 7.0 : 0
                    let rank = km - min(11,max(0,log10(max(1,city.population)/25000)*5)) - metroBonus
                    if rank < score { best = city; score = rank }
                }
            }
        }
        return best
    }

    private let bases: [CLLocation]
    private let fixes: [(Date,CLLocation)]

    init(_ items: [Moment]) {
        fixes = items.compactMap { m in
            guard let loc = m.asset.location, (0...200).contains(loc.horizontalAccuracy) else { return nil }
            return (m.date,loc)
        }
        // Count distinct days in a region. A busy afternoon cannot establish a home base.
        let cal = Calendar(identifier:.gregorian)
        var areas: [(center:CLLocation, days:Set<Date>, months:Set<Int>)] = []
        for (date,point) in fixes {
            let i = areas.firstIndex { $0.center.distance(from:point) < 35000 } ?? areas.count
            if i == areas.count { areas.append((point,[],[])) }
            areas[i].days.insert(cal.startOfDay(for:date))
            areas[i].months.insert(cal.component(.month,from:date))
        }
        bases = areas.filter { $0.days.count >= 8 && $0.months.count >= 3 }.map(\.center)
    }

    func destination(_ scene: RecapBuilder.Scene) -> String? {
        guard !bases.isEmpty, !scene.quick, !scene.sport,
              let first = scene.items.first, scene.context.count >= 4 else { return nil }
        let visible = scene.items.compactMap { $0.asset.location }.filter { (0...200).contains($0.horizontalAccuracy) }
        guard let center = visible.first, visible.count * 2 >= scene.items.count,
              bases.allSatisfy({ $0.distance(from:center) > 80000 }),
              visible.allSatisfy({ $0.distance(from:center) < 14000 }),
              let city = Self.near(center) else { return nil }
        let inTown = fixes.filter { abs($0.0.timeIntervalSince(first.date)) < 259200 && $0.1.distance(from:city.point) < 18000 }
        guard inTown.count >= 6, let start = inTown.first?.0, let end = inTown.last?.0,
              end.timeIntervalSince(start) >= 7200,
              scene.context.filter({ ($0.asset.location?.distance(from:center) ?? .infinity) < 14000 }).count >= 3 else { return nil }
        return city.name
    }
}

extension RecapStory {
    enum Occasion: String, CaseIterable {
        case graduation, engagement, wedding, birthday, celebration
        var title: String {
            switch self {
            case .graduation: String(localized:"Graduation")
            case .engagement: String(localized:"Engagement")
            case .wedding: String(localized:"Wedding")
            case .birthday: String(localized:"Birthday")
            case .celebration: String(localized:"Celebration")
            }
        }

        // Read a category only. Never display or transmit an album name or
        // a person's name, and do not use this evidence to select new assets.
        static func category(_ title: String) -> Occasion? {
            let words = Set(title.folding(options:[.diacriticInsensitive,.caseInsensitive],locale:Locale(identifier:"en_US"))
                .split(whereSeparator:{ !$0.isLetter }).map(String.init))
            let keywords: [(Occasion,Set<String>)] = [
                (.graduation,["graduation","commencement","mezuniyet","abschlussfeier","formatura"]),
                (.wedding,["wedding","dugun","hochzeit","casamento"]),
                (.engagement,["engagement","nisanlanma","verlobung","noivado"]),
                (.birthday,["birthday","geburtstag","aniversario"])
            ]
            let hits = keywords.filter { !words.isDisjoint(with:$0.1) }
            return hits.count == 1 ? hits[0].0 : nil
        }
    }

    static func occasionAlbums(_ plan: [Scene]) -> [String:Set<Occasion>] {
        let ids = Set(plan.filter { !$0.quick }.flatMap { $0.context.map(\.key) })
        guard !ids.isEmpty else { return [:] }
        let albums = PHAssetCollection.fetchAssetCollections(with:.album,subtype:.albumRegular,options:nil)
        var evidence = [String:Set<Occasion>]()
        let options = PHFetchOptions()
        options.fetchLimit = 1500
        for index in 0..<min(albums.count,300) {
            let album = albums.object(at:index)
            guard let kind = Occasion.category(album.localizedTitle ?? "") else { continue }
            let assets = PHAsset.fetchAssets(in:album,options:options)
            for i in 0..<assets.count {
                let key = assets.object(at:i).localIdentifier
                if ids.contains(key) { evidence[key,default:[]].insert(kind) }
            }
        }
        return evidence
    }

    static func occasion(_ scene: Scene, albums: [String:Set<Occasion>]) -> Occasion? {
        guard !scene.quick, !scene.sport else { return nil }
        let hits = scene.items.compactMap { albums[$0.key] }
        let labels = Set(hits.flatMap { $0 })
        if hits.count >= 2, hits.count*2 > scene.items.count, labels.count == 1 { return labels.first }
        // Selection can omit the establishing view. Album evidence must
        // still include a visible shot and a majority of the same session.
        let session = scene.context.compactMap { albums[$0.key] }
        if !hits.isEmpty, session.count >= 3, session.count*2 > scene.context.count,
           labels.count == 1, Set(session.flatMap { $0 }) == labels { return labels.first }
        let confirmed = Set(scene.items.compactMap { $0.signals.occasion })
        if confirmed.count == 1, let kind = confirmed.first, labels.isEmpty || labels == confirmed {
            return kind
        }
        let images = scene.context.filter { $0.signals.analyzed && !$0.signals.distraction }
        func count(_ tags: Set<String>) -> Int { images.filter { has($0,tags) }.count }
        if count(["graduation","graduation cap","mortarboard"]) >= 2 { return .graduation }
        let groups = images.filter { $0.signals.faces >= 2 }.count
        guard groups >= 2, scene.items.contains(where: { $0.signals.faces > 0 || has($0,special) || has($0,ceremony) }) else { return nil }
        if count(["birthday cake","birthday"]) >= 2 && count(["candle","balloon"]) > 0 { return .birthday }
        let dressed = count(["suit","necktie","tuxedo","formal wear","gown","wedding gown","bride","groom"])
        let decor = count(["bouquet","flower arrangement","decoration","balloon","chandelier","celebration","cake","ceremony"])
        if dressed >= 2 && decor >= 2 && groups >= 3 { return .celebration }
        return nil
    }

    static func culture(_ items: [Moment]) -> String? {
        let seen = items.filter { $0.signals.analyzed && !$0.signals.distraction }
        func n(_ tags: Set<String>) -> Int { seen.filter { has($0,tags) }.count }
        func hinted(_ tags: Set<String>) -> Int {
            seen.filter { !$0.signals.hints.isDisjoint(with:tags) }.count
        }
        guard n(ceremony) == 0, n(["gown","suit","necktie","birthday cake","bride","groom","tuxedo"]) < 2 else { return nil }
        let crowd = n(["crowd","audience","spectator"])
        let lit = seen.filter { $0.signals.stageLight }.count
        if n(arena) == 0 && lit >= 1 && items.filter(\.video).count >= 2 &&
            (lit >= 2 || hinted(["crowd","performer","stage","spotlight","audience","concert","confetti"]) > 0) {
            return "Concert"
        }
        let live = n(["concert","stage","festival","live music","singer","musical instrument","microphone"])
        if live >= 2 && (crowd > 0 || n(["concert","festival"]) >= 2) { return "Concert" }
        guard n(arena) == 0, crowd > 0 else { return nil }
        if hinted(["stage","concert","musical instrument","microphone","spotlight","singer"]) >= 2 &&
            items.filter(\.video).count >= 2 { return "Concert" }
        if hinted(["christmas","christmas tree","booth","stall","market"]) >= 3 ||
           n(["market","stall","booth","christmas","christmas tree"]) >= 2 ||
           (n(["market","stall","booth","christmas","christmas tree"]) > 0 && n(["decoration","shop","light"]) >= 2) {
            return "Market"
        }
        if n(["festival","parade","carnival"]) > 0 ||
           (n(["flag"]) > 0 && n(["decoration"]) > 0 && items.count >= 5) ||
           (n(["flag","decoration","banner","garland","costume"]) >= 2 && n(["street","road","outdoor","balcony","arch"]) > 0) {
            return "Street festival"
        }
        return nil
    }
}
