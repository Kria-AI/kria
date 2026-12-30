import Foundation
import MapKit

// Opt-in public search. Only rounded areas go to Maps, only public venue, date and category to Kria.
final class FetchMetrics: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let lock=NSLock()
    private var direct=false
    var fetched:Bool { lock.withLock { direct } }
    func urlSession(_ session:URLSession, task:URLSessionTask, didFinishCollecting metrics:URLSessionTaskMetrics) {
        lock.withLock { direct=metrics.transactionMetrics.last?.resourceFetchType == .networkLoad }
    }
    func urlSession(_ session:URLSession,task:URLSessionTask,willPerformHTTPRedirection response:HTTPURLResponse,
                    newRequest request:URLRequest,completionHandler:@escaping (URLRequest?)->Void) {
        completionHandler(request.url?.scheme=="https" && request.url?.host==task.originalRequest?.url?.host ? request:nil)
    }
}
enum LiveCalendar {
    typealias Row=[String:Any]
    struct Hit:Hashable { let title:String, link:String; var start: Date? }
    struct Page { let rows:Int, hits:Set<Hit> }
    static func endpoint(_ q:PublicQuery)->URL? {
        guard q.date.range(of:#"^\d{4}-\d{2}-\d{2}$"#,options:.regularExpression) != nil else {return nil}
        switch q.kind {
        case "stadium", "football":
            return URL(string:"https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard?dates=\(q.date.replacingOccurrences(of:"-",with:""))&limit=500")
        case "baseball":
            return URL(string:"https://statsapi.mlb.com/api/v1/schedule?sportId=1&date=\(q.date)")
        case "road race":
            return URL(string:"https://www.worldathletics.org/en/competitions/world-athletics-label-road-races/calendar-results?startDate=\(q.date)&endDate=\(q.date)")
        default: return nil
        }
    }
    static func normalized(_ s:String)->String {
        s.folding(options:[.caseInsensitive,.diacriticInsensitive],locale:Locale(identifier:"en_US")).lowercased()
    }
    static func parse(_ data:Data,query q:PublicQuery)throws->Page {
        if q.kind=="road race" { return try races(data,query:q) }
        guard let zone = TimeZone(identifier:q.zone),
              let ground=q.place.components(separatedBy:", ").first,
              let response=try JSONSerialization.jsonObject(with:data) as? Row else {return Page(rows:0,hits:[])}
        var hits=Set<Hit>()
        if q.kind=="baseball" {
            let games=(response["dates"] as? [Row] ?? []).flatMap { $0["games"] as? [Row] ?? [] }
            for game in games {
                guard game["officialDate"] as? String==q.date,
                      (game["venue"] as? Row)?["name"] as? String==ground,
                      (game["status"] as? Row)?["detailedState"] as? String=="Final",
                      let id=game["gamePk"] as? Int, let teams=game["teams"] as? Row else {continue}
                func side(_ key:String)->String? {
                    ((teams[key] as? Row)?["team"] as? Row)?["name"] as? String
                }
                if let a=side("home"),let b=side("away"),a != b {
                    hits.insert(Hit(title:a+"–"+b,link:"https://www.mlb.com/gameday/\(id)/final", start:(game["gameDate"] as? String).flatMap { ISO8601DateFormatter().date(from:$0) }))
                }
            }
            return Page(rows:games.count,hits:hits)
        }
        let games=response["events"] as? [Row] ?? []
        guard games.count<500 else {return Page(rows:games.count,hits:[])}
        let time=DateFormatter()
        time.locale=Locale(identifier:"en_US_POSIX")
        time.dateFormat="yyyy-MM-dd'T'HH:mmXXXXX"
        let local=DateFormatter()
        local.locale=Locale(identifier:"en_US_POSIX")
        local.timeZone=zone
        local.dateFormat="yyyy-MM-dd"
        for game in games {
            guard let match=(game["competitions"] as? [Row])?.first,
                  let field=match["venue"] as? Row, let site=field["fullName"] as? String,
                  normalized(site)==normalized(ground),
                  let city=(field["address"] as? Row)?["city"] as? String,
                  normalized(q.place).hasSuffix(", "+normalized(city)),
                  let stamp=game["date"] as? String,let date=time.date(from:stamp) ?? ISO8601DateFormatter().date(from:stamp),
                  local.string(from:date)==q.date,
                  let status=(game["status"] as? Row)?["type"] as? Row,
                  status["completed"] as? Bool==true, status["state"] as? String=="post",
                  ["STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_AET","STATUS_FINAL_PEN"].contains(status["name"] as? String ?? ""),
                  let id=game["id"] as? String, !id.isEmpty,id.allSatisfy({$0.isNumber}),
                  let teams=match["competitors"] as? [Row], teams.count==2,
                  let href=(game["links"] as? [Row])?.compactMap({$0["href"] as? String}).first(where:{
                      $0.hasPrefix("https://www.espn.com/soccer/match/_/gameId/"+id+"/")
                  }) else {continue}
            func side(_ key:String)->String? {
                guard let t=teams.first(where:{$0["homeAway"] as? String==key})?["team"] as? Row,
                      let name=t["shortDisplayName"] as? String, !name.isEmpty else {return nil}
                return name
            }
            if let a=side("home"),let b=side("away"),a != b { hits.insert(Hit(title:a+"–"+b,link:href, start:date)) }
        }
        return Page(rows:games.count,hits:hits)
    }
    static func races(_ data:Data,query q:PublicQuery)throws->Page {
        let html=String(decoding:data,as:UTF8.self).replacingOccurrences(of:#"\""#,with:"\"")
        let re=try NSRegularExpression(pattern:#"\{"id":\d+,"hasResults":(?:true|false),"name":.{1,6000}?"resultsPageUrl":(?:"[^"]*"|null)\}"#)
        let rows=re.matches(in:html,range:NSRange(html.startIndex...,in:html))
        var hits=Set<Hit>()
        let location=q.place.components(separatedBy:", ")
        let city=normalized(location[0])
        for row in rows {
            guard let range=Range(row.range,in:html) else {continue}
            let raw=String(html[range])
            guard raw.contains(q.date),let event=try? JSONSerialization.jsonObject(with:Data(raw.utf8)) as? Row,
                  event["hasResults"] as? Bool==true,event["ISOStartDate"] as? String==q.date,
                  event["ISOEndDate"] as? String==q.date,let venue=event["venue"] as? Row,
                  let name=venue["name"] as? String,let country=venue["countryCode"] as? String,
                  let title=event["name"] as? String,let link=event["resultsPageUrl"] as? String,
                  let id=event["id"] as? Int,link.hasPrefix("https://www.worldathletics.org/"),
                  link.hasSuffix("/\(id)/result"),location.count==2 else { continue }
            guard normalized(name)==city, country==location[1] else { continue }
            hits.insert(Hit(title:title,link:link))
        }
        return Page(rows:rows.count,hits:hits)
    }
}


import CoreLocation
struct PublicQuery:Codable,Equatable {
    let group:Int, date:String, place:String, kind:String, zone:String
}
// Only public listing metadata is retained. Discard track listings and page contents.
struct RecapListing:Hashable {
    let type:String, name:String, venue:String, link:String
    var latitude:Double? = nil, longitude:Double? = nil
    var multiSite = false
}
enum CultureListings {
    static func music(_ city:String,_ date:String)->String? {
        guard date.range(of:#"^\d{4}-\d{2}-\d{2}$"#,options:.regularExpression) != nil else {return nil}
        return "https://musicbrainz.org/ws/2/event?query=begin%3A"+date+"&fmt=json&limit=100"
    }
    static func parse(_ bytes:Data,_ q:PublicQuery,_ endpoint:String)->[RecapListing] {
        guard endpoint==music(q.place,q.date),
              let data=try? JSONSerialization.jsonObject(with:bytes) as? [String:Any],
              let events=data["events"] as? [[String:Any]] else {return []}
        var found=Set<RecapListing>()
        for event in events {
            guard let span=event["life-span"] as? [String:Any],span["begin"] as? String==q.date,
                  let type=event["type"] as? String,["Concert","Festival"].contains(type),
                  let id=event["id"] as? String,UUID(uuidString:id) != nil,
                  let name=event["name"] as? String,!name.lowercased().contains("cancel"),
                  !name.lowercased().contains("postponed"), event["cancelled"] as? Bool != true,
                  let rel=event["relations"] as? [[String:Any]],
                  let site=rel.first(where:{$0["type"] as? String=="held at"})?["place"] as? [String:Any],
                  let venue=site["name"] as? String,!venue.isEmpty else {continue}
            let acts=rel.filter{$0["type"] as? String=="main performer"}.compactMap{($0["artist"] as? [String:Any])?["name"] as? String}
            let title=type=="Concert" && acts.count==1 ? acts[0]:name
            guard title.count>=2,title.count<=60,!title.contains(where:{$0.isNewline}) else {continue}
            found.insert(RecapListing(type:type,name:title,venue:venue,link:"https://musicbrainz.org/event/"+id))
        }
        return Array(found)
    }
}

/// Site distances and the mapping to camera-roll items stay on the phone.
enum RecapCalendar {
    typealias Moment = RecapBuilder.Moment
    static let cultural: Set<String> = ["Concert","Street festival","Market"]
    struct Lookup: Sendable {
        let query: PublicQuery
        let url: URL?
        let keys: Set<String>
        let venue: String?
        var focus: CLLocation? = nil
    }
    struct Evidence: Sendable {
        let request: Lookup
        var network = false
        var http = 0
        var title: String?
        var link: String?
        var listing: RecapListing?
        var start: Date?
        var agent = false
    }


    // Eligibility belongs to a scene. A crowd shot may have no location while
    // adjacent shots of the same stand have excellent location accuracy.
    struct Candidate: Sendable {
        let moments: [Moment]
        let kind: String
        let strength: Int
        let focus: CLLocation
    }

    static func isGround(_ name: String) -> Bool {
        let words = Set(LiveCalendar.normalized(name).split(whereSeparator: { !$0.isLetter }).map(String.init))
        return !words.isDisjoint(with:["stadium","stade","stadion","stadio","estadio","stadyumu",
                                       "arena","ballpark","park","field","ground"])
    }

    static func candidate(_ scene: RecapBuilder.Scene) -> Candidate? {
        guard !scene.quick, !scene.privateOccasion, scene.title == nil else { return nil }
        let group = scene.context
        func count(_ tags: Set<String>) -> Int {
            group.filter { !$0.signals.kinds.isDisjoint(with: tags) }.count
        }
        let pitch = group.filter { $0.signals.matchView || !$0.signals.kinds.isDisjoint(with:RecapStory.arena) }.count
        let music = count(["concert","stage","festival","live music","singer","musical instrument"])
        let race = count(["race","running","runner","marathon","racing"])
        // Long outdoor crowd sequences with road barriers and movement
        // can be running events even when a tiny thumbnail hides the bibs.
        let fixes = group.compactMap { $0.asset.location }.filter { (0...150).contains($0.horizontalAccuracy) }
        guard fixes.count >= 2, let start = fixes.first else { return nil }
        let route = group.count >= 12 && group.filter(\.video).count >= 5 &&
            count(["outdoor"]) >= 3 && count(["crowd","spectator"]) >= 1 &&
            count(["street","road"]) >= 1 && count(["fence","barrier"]) > 0 &&
            fixes.contains { (900...45000).contains(start.distance(from:$0)) }
        let kind: String
        if let category = RecapStory.culture(group) {
            kind = category
        } else if RecapStory.gameEvidence(group) {
            // A grandstand or a grass field does not identify a sport.
            kind = count(["baseball"]) >= 2 ? "baseball" : "stadium"

        } else if route || (race >= 2 && count(["crowd","athlete","participant"]) > 0) {
            kind = "road race"
        } else { return nil }
        // Limit medoid work even for a very long burst.
        let centers = stride(from: 0, to: fixes.count, by: max(1, fixes.count / 24))
        let scored = centers.map { i in (fixes[i], fixes.filter { $0.distance(from: fixes[i]) < 300 }.count) }
        guard let best = scored.max(by: { $0.1 < $1.1 }), best.1 >= 2 else { return nil }
        let lights = kind == "Concert" ? group.filter { $0.signals.stageLight }.count : 0
        return Candidate(moments:group, kind:kind, strength:max(pitch,music,race) + min(10,best.1) + lights*3 + (kind == "road race" ? 10 : 0), focus:best.0)
    }

    // MKLocalSearch cancellation can suppress the callback. Resolve the
    // continuation exactly once, even if a late reply races the deadline.
    @MainActor private final class VenueSearch {
        typealias Response = MKLocalSearch.Response
        private var pending: CheckedContinuation<Void, Never>?
        private var reply: Response?
        private func finish(_ response: Response?) {
            guard let pending else { return }
            reply = response
            pending.resume()
            self.pending = nil
        }
        func run(_ request: MKLocalSearch.Request) async -> Response? {
            let search = MKLocalSearch(request: request)
            let timer = Task { @MainActor in
                try await Task.sleep(for: .milliseconds(1700))
                finish(nil)
                search.cancel()
            }
            defer { timer.cancel() }
            await withCheckedContinuation { callback in
                pending = callback
                search.start { [self] result, _ in finish(result) }
            }
            return reply
        }
    }

    @MainActor static func resolve(_ c: Candidate, index: Int) async -> Lookup? {
        let center = c.focus.coordinate
        let coarse = CLLocationCoordinate2D(latitude:(center.latitude*20).rounded()/20,
                                            longitude:(center.longitude*20).rounded()/20)
        if cultural.contains(c.kind) || c.kind == "road race" {
            guard let city = RecapDestinations.near(c.focus, metropolitan: c.kind == "Concert" || c.kind == "road race"), city.population >= 15000 else { return nil }
            let located = c.moments.filter { m in
                guard let point = m.asset.location, (0...150).contains(point.horizontalAccuracy) else { return false }
                return point.distance(from:c.focus) < (c.kind == "road race" ? 18000 : 1000)
            }
            guard located.count >= 3 else { return nil }
            // A provisional local day is checked again in the venue's timezone
            // after Maps verifies the publicly cited site.
            let time = DateFormatter()
            time.locale = Locale(identifier:"en_US_POSIX")
            time.timeZone = TimeZone(secondsFromGMT: Int((city.point.coordinate.longitude/15).rounded())*3600)
            time.dateFormat = "yyyy-MM-dd"
            var date = located[located.count/2].date
            if c.kind == "Concert", let zone = time.timeZone {
                var cal = Calendar(identifier:.gregorian)
                cal.timeZone = zone
                // Performances often run past midnight.
                if cal.component(.hour,from:date) < 3 { date = date.addingTimeInterval(-10800) }
            }
            let day = time.string(from:date)
            let query = PublicQuery(group:index,date:day,place:city.label,kind:c.kind,zone:"UTC")
            return Lookup(query:query,url:LiveCalendar.endpoint(query),keys:Set(located.map(\.key)),venue:nil,focus:c.focus)
        }
        let sports = ["stadium","football","baseball"].contains(c.kind)
        let request = MKLocalSearch.Request()
        request.region = MKCoordinateRegion(center:coarse,latitudinalMeters:10000,longitudinalMeters:10000)
        request.resultTypes = .pointOfInterest
        if sports {
            request.naturalLanguageQuery = c.kind == "baseball" ? "baseball stadium" : "stadium"
            request.pointOfInterestFilter = MKPointOfInterestFilter(including: [.stadium])
        } else {
            request.naturalLanguageQuery = c.kind == "Live music" ? "concert venue" : "park"
        }
        guard !Task.isCancelled else { return nil }
        guard let response = await VenueSearch().run(request) else { return nil }
        var sites = [String: (MKMapItem, Set<String>)]()
        for item in response.mapItems {
            guard let point = item.placemark.location, let name = item.name, !name.isEmpty,
                  point.distance(from:c.focus) < 350 else { continue }
            if sports && item.pointOfInterestCategory != .stadium { continue }
            if !sports && ![.theater,.stadium,.park,.musicVenue].contains(item.pointOfInterestCategory) { continue }
            let nearby = c.moments.filter { m in
                guard let fix = m.asset.location, (0...150).contains(fix.horizontalAccuracy) else { return false }
                return fix.distance(from:point) < 350
            }
            guard nearby.count >= (sports ? 3 : 2) else { continue }
            sites[LiveCalendar.normalized(name)] = (item, Set(nearby.map(\.key)))
        }
        // Some results are points inside a stadium. Prefer a single
        // explicitly named ground, never choose between two grounds.
        let grounds = sites.filter { isGround($0.key) }
        let unique = sports && grounds.count == 1 ? grounds : sites
        guard unique.count == 1, let (site,keys) = unique.values.first,
              let name = site.name, let city = site.placemark.locality, let zone = site.timeZone,
              let first = c.moments.first(where:{keys.contains($0.key)}) else { return nil }
        let format = DateFormatter()
        format.locale = Locale(identifier:"en_US_POSIX")
        format.timeZone = zone
        format.dateFormat = "yyyy-MM-dd"
        let day = format.string(from:first.date)
        let local = c.moments.filter { keys.contains($0.key) && format.string(from:$0.date) == day }
        guard local.count >= (sports ? 3 : 2) else { return nil }
        var members = Set(local.map(\.key))
        // Only bridge an untagged shot bracketed by geotagged shots taken
        // at this same site. Never override a conflicting location.
        for m in c.moments where m.asset.location == nil {
            let offsets = local.map { $0.date.timeIntervalSince(m.date) }
            if offsets.contains(where:{ (-600...0).contains($0) }) && offsets.contains(where:{ (0...600).contains($0) }) {
                members.insert(m.key)
            }
        }
        let place = name + ", " + city
        let q = PublicQuery(group:index,date:day,place:place,kind:c.kind,zone:zone.identifier)
        let url = c.kind == "Live music" ? CultureListings.music(name,day).flatMap { URL(string:$0) } : LiveCalendar.endpoint(q)
        guard let url else { return nil }
        return Lookup(query:q,url:url,keys:members,venue:LiveCalendar.normalized(name))
    }

    @MainActor static func verifySite(_ site: String, query q: PublicQuery, title:String, link:String) async -> (RecapListing,TimeZone)? {
        let request = MKLocalSearch.Request()
        request.naturalLanguageQuery = site + ", " + q.place
        let name = LiveCalendar.normalized(site)
        guard let response = await VenueSearch().run(request) else { return nil }
        let matches = response.mapItems.filter { item in
            guard let label = item.name, let country = item.placemark.isoCountryCode,
                  q.place.hasSuffix(", " + country) else { return false }
            let result = LiveCalendar.normalized(label)
            return result == name || (name.count >= 6 && result.contains(name))
        }
        guard let point = matches.first?.placemark.location, let zone = matches.first?.timeZone,
              matches.allSatisfy({ ($0.placemark.location?.distance(from:point) ?? .infinity) < 90 }) else { return nil }
        return (RecapListing(type:q.kind,name:title,venue:site,link:link,
                             latitude:point.coordinate.latitude,longitude:point.coordinate.longitude),zone)
    }

    // Only sites from the agent's cited programme are eligible. Compare
    // distances locally and keep the nearest supported site for this scene.
    static func program(_ sites: String, request: Lookup, title:String, link:String) async -> (RecapListing,TimeZone)? {
        guard let focus = request.focus else { return nil }
        return await withTaskGroup(of:(RecapListing,TimeZone)?.self) { tasks in
            for site in sites.split(separator:"~").prefix(5) {
                let name = site.trimmingCharacters(in:.whitespacesAndNewlines)
                tasks.addTask { await verifySite(name,query:request.query,title:title,link:link) }
            }
            var nearest: (RecapListing,TimeZone)?
            var sites = [CLLocation]()
            var best = Double.infinity
            for await item in tasks {
                guard let item, let x = item.0.latitude, let y = item.0.longitude else { continue }
                let point = CLLocation(latitude:x,longitude:y)
                if sites.allSatisfy({ $0.distance(from:point) > 100 }) { sites.append(point) }
                let distance = focus.distance(from:point)
                if distance < best { best = distance; nearest = item }
            }
            nearest?.0.multiSite = sites.count >= 2
            return nearest
        }
    }

    static func resolveAll(_ candidates: [Candidate]) async -> [Lookup] {
        await withTaskGroup(of: Lookup?.self) { tasks in
            let culture = candidates.filter { cultural.contains($0.kind) }.sorted {
                if $0.kind == $1.kind { return $0.strength > $1.strength }
                return $0.kind == "Street festival" || ($0.kind == "Market" && $1.kind == "Concert")
            }.prefix(2)
            let others = candidates.filter { !cultural.contains($0.kind) }.prefix(9)
            for (index,c) in (Array(culture) + others).enumerated() {
                tasks.addTask { await resolve(c,index:index) }
            }
            var results = [Lookup]()
            for await value in tasks { if let value { results.append(value) } }
            var unique = [Lookup]()
            for item in results.sorted(by: { $0.query.group < $1.query.group }) {
                if let i = unique.firstIndex(where: { $0.query.date == item.query.date &&
                    $0.query.place == item.query.place && $0.query.kind == item.query.kind }) {
                    let prior = unique[i]
                    unique[i] = Lookup(query:prior.query,url:prior.url,keys:prior.keys.union(item.keys),venue:prior.venue,focus:prior.focus)
                } else { unique.append(item) }
            }
            return unique
        }
    }

    static func research(_ candidates: [Candidate], api: (any KriaAPIClient)?) async -> [Evidence] {
        guard !candidates.isEmpty else { return [] }
        let requests = await resolveAll(candidates)
        return await discover(requests,api:api)
    }

    static func discover(_ requests: [Lookup], api: (any KriaAPIClient)?) async -> [Evidence] {
        guard let api, !requests.isEmpty else { return await lookup(requests) }
        async let schedules = lookup(requests)
        let findings = await withTaskGroup(of: Evidence?.self) { tasks in
            // Cover different venues before sending a second visit to any
            // one ground. Local schedule checks still cover every candidate.
            var first = [Lookup](), repeats = [Lookup]()
            var venues = Set<String>()
            for request in requests {
                if venues.insert(request.query.place).inserted { first.append(request) }
                else { repeats.append(request) }
            }
            for request in (first + repeats).prefix(6) {
                tasks.addTask {
                    let q = request.query
                    let input = RecapEventQuery(place:q.place, day:q.date, kind:q.kind)
                    guard !Task.isCancelled, let result = try? await api.recapEvent(input),
                          result.day == q.date, result.place == q.place, result.kind == q.kind,
                          let link = result.link, URL(string:link)?.scheme == "https",
                          let title = result.title, (2...64).contains(title.count),
                          !title.contains(where: { $0.isNewline }) else { return nil }
                    var listing: RecapListing?
                    var zone = TimeZone(identifier:q.zone)
                    if cultural.contains(q.kind) {
                        guard let site = result.site,
                              let actual = await program(site,request:request,title:title,link:link) else { return nil }
                        listing = actual.0
                        zone = actual.1
                    }
                    let format = DateFormatter()
                    format.locale = Locale(identifier:"en_US_POSIX")
                    format.timeZone = zone
                    format.dateFormat = "yyyy-MM-dd HH:mm"
                    let start = result.time.flatMap { format.date(from:q.date + " " + $0) }
                    guard !["stadium","football","baseball"].contains(q.kind) || start != nil else { return nil }
                    let local = PublicQuery(group:q.group,date:q.date,place:q.place,kind:q.kind,zone:zone?.identifier ?? q.zone)
                    let resolved = Lookup(query:local,url:request.url,keys:request.keys,venue:request.venue)
                    return Evidence(request:resolved,network:true,http:200,title:title,link:link,listing:listing,start:start,agent:true)
                }
            }
            var found = [Int:Evidence]()
            for await value in tasks { if let value { found[value.request.query.group] = value } }
            return found
        }
        return await schedules.map { listing in
            guard let agent = findings[listing.request.query.group] else { return listing }
            if let official = listing.start, let kickoff = agent.start,
               abs(official.timeIntervalSince(kickoff)) > 1800 { return listing }
            return listing.title == nil ? agent : listing
        }
    }


    static func lookup(_ requests: [Lookup]) async -> [Evidence] {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.timeoutIntervalForRequest = 4
        config.timeoutIntervalForResource = 6
        config.httpMaximumConnectionsPerHost = 3
        config.httpAdditionalHeaders = ["Cache-Control":"no-cache"]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        return await withTaskGroup(of: [Evidence].self) { tasks in
            var delay = 0
            for (url, batch) in Dictionary(grouping:requests, by: \.url) {
                guard let url else {
                    tasks.addTask { batch.map { Evidence(request:$0) } }
                    continue
                }
                let wait = url.host == "musicbrainz.org" ? delay : 0
                if url.host == "musicbrainz.org" { delay += 1100 }
                tasks.addTask {
                    let metrics = FetchMetrics()
                    do {
                        if wait > 0 { try await Task.sleep(for:.milliseconds(wait)) }
                        var query = URLRequest(url:url, cachePolicy:.reloadIgnoringLocalCacheData)
                        if url.host == "musicbrainz.org" {
                            query.setValue("KriaRecap/1.0 ( https://www.usekria.com/ )", forHTTPHeaderField:"User-Agent")
                            query.setValue("application/json", forHTTPHeaderField:"Accept")
                        }
                        let (data, response) = try await session.data(for:query, delegate:metrics)
                        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                        return batch.map { request in
                            var proof = Evidence(request:request, network:metrics.fetched, http:code)
                            let q = request.query
                            guard code == 200, metrics.fetched, response.url?.host == url.host,
                                  data.count <= 6_000_000 else { return proof }
                            if LiveCalendar.endpoint(q) != nil {
                                if let page = try? LiveCalendar.parse(data, query:q), page.hits.count == 1,
                                   let hit = page.hits.first {
                                    proof.title = hit.title
                                    proof.link = hit.link
                                    proof.start = hit.start
                                }
                            } else {
                                let rows = CultureListings.parse(data, q, url.absoluteString).filter {
                                    request.venue == nil || request.venue == LiveCalendar.normalized($0.venue)
                                }
                                if rows.count == 1, let item = rows.first {
                                    proof.title = item.name
                                    proof.link = item.link
                                    proof.listing = item
                                }
                            }
                            return proof
                        }
                    } catch { return batch.map { Evidence(request:$0) } }
                }
            }
            var result = [Evidence]()
            for await batch in tasks { result += batch }
            return result.sorted { $0.request.query.group < $1.request.query.group }
        }
    }
}


struct RecapEventQuery: Codable, Sendable {
    let place: String
    let day: String
    let kind: String
}

struct RecapEventMatch: Decodable, Sendable {
    let site: String?
    let place: String
    let day: String
    let kind: String
    let title: String?
    let time: String?
    let link: String?
}
