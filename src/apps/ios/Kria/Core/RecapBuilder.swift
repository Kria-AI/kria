@preconcurrency import Photos
@preconcurrency import AVFoundation
import Vision
import CoreML
import SoundAnalysis
import UIKit
import KriaMediaEngine

// Use the same export bridge as the editor and proxy writer. On Xcode 26.3
// the back-deployed export(to:as:) helper can link an unchecked completion
// into checked AVFoundation calls, crashing even unrelated video writers.
private func exportRecapMedia(_ session: AVAssetExportSession, to url: URL, as type: AVFileType) async throws {
    session.outputURL = url
    session.outputFileType = type
    // Only cancellation crosses the task boundary. The caller owns this
    // session and keeps its temporary file until AVFoundation has finished.
    nonisolated(unsafe) let cancellable = session
    try await withTaskCancellationHandler {
        try Task.checkCancellation()
        await session.export()
    } onCancel: {
        cancellable.cancelExport()
    }
    try Task.checkCancellation()
    guard session.status == .completed else { throw session.error ?? MediaEngineError.exportFailed }
}

/// The full library is only read during a user-initiated scan. Scoring and
/// rendering use local representations and never request a network download.
enum RecapBuilder {
    // PhotoKit gives the completion handler a read-only asset. Transfer it once
    // to the sequential video extraction loop, without sharing an export session.
    private struct VideoSource: @unchecked Sendable { let asset: AVAsset? }

    struct Moment: Sendable {
        let asset: PHAsset
        let date: Date
        let score: Double
        let hash: UInt64
        var signals = RecapPortrait()
        var key: String { asset.localIdentifier }
        var rank: Double { score + signals.personal }
        var aspect: Double { Double(max(1,asset.pixelWidth)) / Double(max(1,asset.pixelHeight)) }
        var wide: Bool { aspect > 1 }
        var video: Bool { asset.mediaType == .video }
    }

    static func inventory(year: Int, selection: Set<String>? = nil) async throws -> PHFetchResult<PHAsset> {
        let before = RecapDiagnostics.photos()
        let status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        RecapDiagnostics.record("photos year=\(year) before=\(before) after=\(RecapDiagnostics.name(status))")
        guard status == .authorized || status == .limited else { throw RecapFailure.permission }
        let calendar = Calendar(identifier: .gregorian)
        guard let start = calendar.date(from: DateComponents(year: year, month: 1, day: 1)),
              let end = calendar.date(byAdding: .year, value: 1, to: start) else { throw RecapFailure.empty }
        let options = PHFetchOptions()
        options.includeHiddenAssets = false
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
        options.predicate = NSPredicate(format: "creationDate >= %@ AND creationDate < %@ AND (mediaType == %d OR mediaType == %d)",
            start as NSDate, end as NSDate, PHAssetMediaType.image.rawValue, PHAssetMediaType.video.rawValue)
        if let selection {
            guard selection.count >= 2 else { throw RecapFailure.unavailable }
            let assets = PHAsset.fetchAssets(withLocalIdentifiers: Array(selection), options: options)
            RecapDiagnostics.inventory(year: year, selection: selection.count, assets: assets)
            guard assets.count == selection.count else { throw RecapFailure.unavailable }
            return assets
        }
        let assets = PHAsset.fetchAssets(with: options)
        RecapDiagnostics.inventory(year: year, selection: nil, assets: assets)
        guard assets.count > 0 else { throw RecapFailure.empty }
        return assets
    }

    static func make(year: Int, store: RecapStore, search: Bool = false, eventAPI: (any KriaAPIClient)? = nil, selection: Set<String>? = nil,
                     revision: RecapRevision? = nil, middle: Bool = false, firstUseAuditID: UUID? = nil,
                     audit: (@Sendable (String, [String: Double]) async -> Void)? = nil,
                     progress: @escaping @Sendable (Double) -> Void) async throws -> RecapDraft {
        let scanStart = ProcessInfo.processInfo.systemUptime
        RecapDiagnostics.building(true)
        defer { RecapDiagnostics.building(false) }
        let scope = revision == nil ? selection : revision?.draft.selection
        let assets = try await inventory(year: year, selection: scope)
        let calendar = Calendar(identifier: .gregorian)
        let explicit = scope != nil && assets.count <= 12
        let handpicked = explicit && revision == nil
        if let audit {
            var videos = 0
            for i in 0..<assets.count where assets.object(at: i).mediaType == .video { videos += 1 }
            await audit("inventory", ["total": Double(assets.count), "photosFound": Double(assets.count - videos),
                                      "videosFound": Double(videos)])
        }
        // In the hardware control, even opening a saved profile would invalidate
        // the experiment. The existing store remains the destination for edits.
        #if DEBUG
        let firstUse = firstUseAuditID != nil
        #else
        let firstUse = false
        #endif
        let profile = firstUse ? RecapProfile() : try store.profile(for:revision)
        let discovery = !handpicked && revision == nil && profile.reference == nil && profile.examples.isEmpty && profile.names.isEmpty &&
            profile.club.isEmpty && profile.setting == 0 && profile.expression == 0
        // Model specialization on a new phone can take several seconds.
        // Compile independently of the scan. No media enters this task.
        async let detector = loadOccasionModel(enabled:discovery)
        async let peopleModel = loadPeopleModel(enabled:discovery)
        // Generated movies can re-enter the library via Save to Photos. Identify
        // the export format from metadata before requesting any thumbnails.
        var renders = Set<String>()
        for i in 0..<assets.count {
            let asset = assets.object(at: i)
            guard asset.mediaType == .video, asset.pixelWidth == 1080, asset.pixelHeight == 1920,
                  asset.location == nil, PHAssetResource.assetResources(for: asset).contains(where: {
                      let url = URL(fileURLWithPath: $0.originalFilename)
                      return url.pathExtension.lowercased() == "mp4" && UUID(uuidString: url.deletingPathExtension().lastPathComponent) != nil
                  }) else { continue }
            renders.insert(asset.localIdentifier)
        }
        let excluded = renders
        await audit?("inputs", ["firstUse": firstUse ? 1 : 0, "renderExclusions": Double(excluded.count),
                                 "priorEdit": profile.reference == nil ? 0 : 1,
                                 "savedNames": Double(profile.names.count), "savedBlocks": Double(profile.blocked.count),
                                 "examples": Double(profile.examples.count), "club": profile.club.isEmpty ? 0 : 1,
                                 "setting": Double(profile.setting), "expression": Double(profile.expression)])
        let moments = try await withThrowingTaskGroup(of: [Moment].self) { tasks in
            for lane in 0..<4 {
                tasks.addTask {
                    var result = [Moment]()
                    for i in stride(from: lane, to: assets.count, by: 4) {
                        try Task.checkCancellation()
                        let item = assets.object(at: i)
                        guard !excluded.contains(item.localIdentifier) else { continue }
                        if let candidate = autoreleasepool(invoking: { score(item, explicit: explicit) }) { result.append(candidate) }
                        if lane == 0, i % 24 == 0 { progress(0.40 * Double(i) / Double(assets.count)) }
                    }
                    return result
                }
            }
            var found = [Moment]()
            for try await result in tasks { found += result }
            return found.sorted { $0.date == $1.date ? $0.key < $1.key : $0.date < $1.date }
        }
        await audit?("thumbnails", ["ranked": Double(moments.count),
                                     "videoThumbs": Double(moments.filter(\.video).count)])
        // A previous rejection applies to its capture session, including other
        // copies imported later. Resolve identifiers before discarding utility shots.
        let rejectedDates = (0..<assets.count).compactMap { i -> Date? in
            let item = assets.object(at:i)
            return profile.blocked.contains(item.localIdentifier) ? item.creationDate : nil
        }
        let eligible = moments.filter { candidate in
            explicit || profile.names[candidate.key] != nil || profile.examples.contains(candidate.key) ||
                !rejectedDates.contains { abs($0.timeIntervalSince(candidate.date)) < 5400 }
        }
        // Resolve only the final scenes, after Vision has supplied their tags.
        let sample = discovery ? RecapStory.sample(eligible, calendar: calendar) : Set<String>()
        let days = Dictionary(grouping: eligible) { calendar.startOfDay(for: $0.date) }
        let orderedDays = days.keys.sorted()
        let allowance = max(1, 480 / max(1, days.count))
        // Each worker owns its Vision requests and face model. Retain the
        // same sample budget and restore chronological order before scoring.
        let analysisLanes = discovery ? min(4, max(2, ProcessInfo.processInfo.activeProcessorCount - 1)) : 2
        var ranked = revision != nil ? eligible : try await withThrowingTaskGroup(of: [Moment].self) { tasks in
            for lane in 0..<analysisLanes {
                tasks.addTask {
                    let lens = !discovery && !profile.examples.isEmpty ? RecapPeopleLens() : nil
                    var batch = [Moment]()
                    for offset in stride(from:lane, to:orderedDays.count, by:analysisLanes) {
                        try Task.checkCancellation()
                        let daily = (days[orderedDays[offset]] ?? []).sorted { $0.score > $1.score }
                        for (index, candidate) in daily.enumerated() {
                            let saved = handpicked || profile.examples.contains(candidate.key) || profile.names[candidate.key] != nil ||
                                profile.reference?.featured[candidate.key] != nil || profile.reference?.accents[candidate.key] != nil ||
                                profile.reference?.opening.contains(candidate.key) == true
                            if discovery ? sample.contains(candidate.key) : (index < allowance || saved) {
                                let scored = autoreleasepool { refine(candidate, lens:lens, saved:saved, screening:discovery) }
                                if let scored { batch.append(scored) }
                            } else {
                                batch.append(candidate)
                            }
                        }
                        if lane == 0 { progress(0.40 + 0.25 * Double(offset + 1) / Double(days.count)) }
                    }
                    return batch
                }
            }
            var combined = [Moment]()
            for try await batch in tasks { combined += batch }
            return combined
        }
        ranked.sort { $0.date == $1.date ? $0.key < $1.key : $0.date < $1.date }
        await audit?("classified", ["sampleCount":Double(sample.count)])
        // Overlap the public calendar with the private second pass. Only
        // unambiguous public settings qualify early. Never send an album,
        // an asset or a location trace. Final matching uses visible sources.
        let publicEvents = discovery && search ? RecapStory.publicCandidates(ranked,calendar:calendar) : []
        async let publicCalendar = RecapCalendar.research(publicEvents,api:eventAPI)
        let attendees = ranked.filter { $0.signals.faces > 0 && !$0.signals.distraction }
        let lens = await peopleModel
        async let people = inspectPeople(attendees, lens:lens)
        let ready = await detector
        if let ready {
            var pass = try await reviewOccasions(&ranked, calendar:calendar, model:ready.model,
                                                 deadline:max(scanStart + 18, ProcessInfo.processInfo.systemUptime + 4.8), auditID:firstUseAuditID)
            pass["occasionLoad"] = ready.elapsed
            await audit?("secondPass",pass)
        }
        let reactions = await people
        for i in ranked.indices {
            guard let face = reactions[ranked[i].key] else { continue }
            ranked[i].signals.vectors = face.vectors
            ranked[i].signals.smile = face.smile
            ranked[i].signals.faces = max(ranked[i].signals.faces,face.faces)
        }
        let recurring = discovery ? RecapStory.recurrence(&ranked, calendar: calendar) : [:]
        var stats = learn(&ranked, profile:profile, calendar:calendar)
        stats.merge(recurring) { _, new in new }
        stats["visionSamples"] = Double(ranked.filter { $0.signals.analyzed }.count)
        stats["omitted"] = Double(moments.count - eligible.count)
        // A small, explicit selection is a shot list. Don't let ranking or
        // duplicate detection silently remove a creator's chosen moment.
        let personalized = revision == nil && search && !discovery && !handpicked
        let groups = personalized ? RecapStory.sessions(ranked,calendar:calendar) : []
        let publicScenes = groups.map { Scene(month:0,quick:false,items:$0,context:$0) }
        // Returning users can search before ranking. Exclude private occasions
        // here too, while the full group is still available for classification.
        let earlyAlbums = RecapStory.occasionAlbums(publicScenes)
        let before = publicScenes.filter { RecapStory.occasion($0, albums:earlyAlbums) == nil }
            .compactMap(RecapCalendar.candidate).sorted { $0.strength > $1.strength }
        let early = await RecapCalendar.resolveAll(before)
        let results = await RecapCalendar.discover(early,api:eventAPI)
        let shortlist: [Scene]
        if handpicked {
            guard ranked.count == assets.count else { throw RecapFailure.unavailable }
            shortlist = selectedScenes(ranked, calendar: calendar)
        } else {
            shortlist = try await revision?.revise(eligible,calendar:calendar,search:search,profile:profile) ?? (discovery ? RecapStory.choose(ranked, calendar: calendar, auditID: firstUseAuditID) :
            chapters(ranked, calendar:calendar, profile:profile, results:results))
        }
        // Additional venues surfaced by the second pass can still use the
        // independent public schedules without a second paid search batch.
        let preliminary = search && discovery ? shortlist.filter { !$0.quick } : []
        let protectedAlbums = RecapStory.occasionAlbums(preliminary)
        let submitted = Set(publicEvents.flatMap { $0.moments.map(\.key) })
        let prospects = preliminary.filter { scene in
            !scene.context.contains { submitted.contains($0.key) } &&
            !scene.context.contains { $0.signals.occasion != nil || protectedAlbums[$0.key] != nil } &&
                RecapStory.occasion(scene,albums:protectedAlbums) == nil
        }.compactMap(RecapCalendar.candidate).sorted { $0.strength > $1.strength }
        async let researched = RecapCalendar.research(prospects,api:nil)
        let detailKeys = discovery ? RecapStory.detailKeys(shortlist) : []
        let detailPool = ranked.filter { detailKeys.contains($0.key) }
        let details = try await withThrowingTaskGroup(of: [Moment].self) { tasks in
            for lane in 0..<analysisLanes {
                tasks.addTask {
                    var analyzed = [Moment]()
                    for i in stride(from:lane, to:detailPool.count, by:analysisLanes) {
                        try Task.checkCancellation()
                        if let shot = autoreleasepool(invoking: { refine(detailPool[i], lens:nil, saved:false, screening:true) }) {
                            analyzed.append(shot)
                        }
                    }
                    return analyzed
                }
            }
            var merged = [String:Moment]()
            for try await group in tasks { for item in group { merged[item.key] = item } }
            return merged
        }
        stats["detailSamples"] = Double(details.count)
        let automatic = revision == nil && !handpicked
        var cut = discovery ? RecapStory.recut(shortlist, details:details, sampled:detailKeys, calendar:calendar) : shortlist
        // Complete thin months before final screening. Extra shots are an
        // untitled month montage, never evidence for an unrelated event.
        let reserves = automatic ? reservePools(ranked,details:details,sampled:detailKeys,
            excluding:otherMatches(results,profile:profile),calendar:calendar) : [:]
        if automatic { supplementMonths(&cut, reserves:reserves) }
        let mainShots = discovery ? cut.flatMap(\.items).filter { $0.signals.faces < 2 || !$0.signals.analyzed } : []
        let vetoes = try await withThrowingTaskGroup(of: Set<String>.self) { tasks in
            for lane in 0..<analysisLanes {
                tasks.addTask {
                    var rejected = Set<String>()
                    for i in stride(from:lane, to:mainShots.count, by:analysisLanes) {
                        try Task.checkCancellation()
                        let item = mainShots[i]
                        if autoreleasepool(invoking: {
                            guard let frame = image(item.asset,edge:580)?.cgImage else { return false }
                            return distraction(frame)
                        }) { rejected.insert(item.key) }
                    }
                    return rejected
                }
            }
            var merged = Set<String>()
            for try await keys in tasks { merged.formUnion(keys) }
            return merged
        }
        let approved = cut.compactMap { scene -> Scene? in
            guard discovery else { return scene }
            let shots = scene.items.filter { !vetoes.contains($0.key) }
            guard !shots.isEmpty else { return nil }
            return Scene(month:scene.month, quick:scene.quick, items:shots, sport:scene.sport, intro:scene.intro, context:scene.context)
        }
        let distinct = discovery ? try distinctScenes(approved, stats:&stats) : approved
        let plan = discovery ? restoreOpening(distinct) : distinct
        let rejected = Set(cut.flatMap(\.items).map(\.key)).subtracting(distinct.flatMap(\.items).map(\.key))
        stats["screenOrDarkVetoes"] = Double(vetoes.count)
        if revision == nil && audit != nil && !discovery {
            var neutral = ranked
            for i in neutral.indices { neutral[i].signals.personal = 0 }
            let control = chapters(neutral, calendar:calendar, profile:profile, results:results)
            let base = Set(control.flatMap { $0.items.map(\.key) })
            stats["tasteChanges"] = Double(plan.flatMap { $0.items }.filter { !base.contains($0.key) }.count)
        } else { stats["tasteChanges"] = 0 }
        stats["corrections"] = Double(ranked.filter { profile.names[$0.key] != nil }.count)
        stats["featuredScenes"] = Double(plan.filter { !$0.quick }.count)
        stats["stadiumScenes"] = Double(plan.filter(\.sport).count)
        await audit?("rankedEvents", stats)
        let albums = revision == nil ? RecapStory.occasionAlbums(plan) : [:]
        var local = plan
        var privateCount = 0
        var usedOccasions = Set<String>()
        for index in local.indices where revision == nil && local[index].title == nil {
            guard let occasion = RecapStory.occasion(local[index], albums:albums) else { continue }
            local[index].privateOccasion = true
            let key = String(local[index].month) + occasion.rawValue
            if usedOccasions.insert(key).inserted {
                local[index].title = occasion.title
                privateCount += 1
            }
        }
        let candidates = search && revision == nil && !personalized && !discovery ? local.compactMap(RecapCalendar.candidate).sorted { $0.strength > $1.strength } : []
        let namingRequests = await RecapCalendar.resolveAll(candidates)
        async let listings = RecapCalendar.discover(namingRequests, api:eventAPI)
        let quickKeys = Set(plan.filter(\.quick).flatMap { $0.items.map(\.key) })
        let musicKeys = Set(local.filter { !$0.quick && !$0.privateOccasion && RecapStory.culture($0.context) == "Concert" }
            .flatMap { $0.items.filter(\.video).prefix(2).map(\.key) })
        var music = Set<String>()
        var audience = Set<String>()
        var classifiedSounds = 0
        let picks = plan.flatMap { $0.items }
        guard !picks.isEmpty else { throw moments.isEmpty ? RecapFailure.unavailable : RecapFailure.empty }
        await audit?("selected", ["picks": Double(picks.count), "proposedVideos": Double(picks.filter(\.video).count)])
        let id = UUID(), folder = store.folder(id)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                               attributes: [.protectionKey: FileProtectionType.complete])
        var saved = false
        defer { if !saved { try? store.remove(id) } }
        var media = [Int: MediaAsset]()
        var peaks = [Int: Double]()
        let previous = revision.map { EditorDocument(snapshot:$0.draft.snapshot).clips } ?? []
        struct Prepared: Sendable {
            let asset: MediaAsset
            var peak: Double?
            var classified = false
            var music = false
            var audience = false
        }
        // Leave room for the exported movie and the Photos library copy.
        // On low storage, retain shorter editing handles around the same peak.
        let capacity = try? folder.resourceValues(forKeys:[.volumeAvailableCapacityForImportantUsageKey])
        let compactHandles = discovery && (capacity?.volumeAvailableCapacityForImportantUsage ?? .max) < 3_500_000_000
        @Sendable func prepare(_ pick: Moment, retry: Bool = false) async throws -> Prepared? {
            try Task.checkCancellation()
            let began = ProcessInfo.processInfo.systemUptime
            let tag = retry ? "retry" : picks.firstIndex(where: { $0.key == pick.key }).map { String($0) } ?? "?"
            RecapDiagnostics.record("prepare \(tag) \(pick.video ? "video" : "photo") quick=\(quickKeys.contains(pick.key)) sound=\(musicKeys.contains(pick.key)) start")
            #if DEBUG
            if importFailure?(pick.key, retry ? 1 : 0) == true { return nil }
            #endif
            if let revision, let prior = revision.previous[pick.key], let asset = revision.draft.media[prior],
               let clip = previous.first(where:{ $0.clipIndex == prior }) {
                let file = store.folder(revision.draft.id).appending(path:asset.relativePath)
                let copy = folder.appending(path:asset.relativePath)
                try FileManager.default.copyItem(at:file,to:copy)
                return Prepared(asset:asset, peak:clip.inS + (clip.durationS ?? 0)/2)
            }
            if pick.video {
                let opts = PHVideoRequestOptions()
                opts.isNetworkAccessAllowed = false
                let source: VideoSource = await withCheckedContinuation { continuation in
                    PHImageManager.default().requestAVAsset(forVideo: pick.asset, options: opts) { asset, _, _ in
                        continuation.resume(returning: VideoSource(asset: asset))
                    }
                }
                RecapDiagnostics.record("prepare \(tag) asset=\(source.asset != nil) +\(RecapDiagnostics.since(began))ms")
                guard let original = source.asset else { return nil }
                let quick = quickKeys.contains(pick.key)
                let previous = profile.reference?.featured[pick.key] ?? profile.reference?.accents[pick.key] ?? 0
                let peak: Double
                if previous > 0 && previous < pick.asset.duration { peak = previous }
                else if let interior = pick.signals.occasionTime, !quick { peak = interior }
                else if quick { peak = pick.asset.duration / 2 }
                else { peak = await bestTime(original, duration:pick.asset.duration) }
                RecapDiagnostics.record("prepare \(tag) peak=\(String(format: "%.2f", peak)) of \(String(format: "%.2f", pick.asset.duration))s +\(RecapDiagnostics.since(began))ms")
                let url = folder.appending(path: UUID().uuidString + ".mov")
                defer { try? FileManager.default.removeItem(at: url) }
                guard let export = AVAssetExportSession(asset: original, presetName: AVAssetExportPresetPassthrough) else { return nil }
                // Keep handles for trimming without copying a long recording into the project.
                let handles = compactHandles ? (quick ? 2.2 : 4.0) : (quick ? 3 : 8)
                let window = min(handles, pick.asset.duration)
                let from = max(0, min(peak - window / 2, pick.asset.duration - window))
                export.timeRange = CMTimeRange(start: CMTime(seconds: from, preferredTimescale: 600),
                    duration: CMTime(seconds: window, preferredTimescale: 600))
                do { try await exportRecapMedia(export, to: url, as: .mov) }
                catch {
                    RecapDiagnostics.record("prepare \(tag) export failed +\(RecapDiagnostics.since(began))ms: \(error)")
                    try Task.checkCancellation(); return nil
                }
                RecapDiagnostics.record("prepare \(tag) exported +\(RecapDiagnostics.since(began))ms")
                let asset: MediaAsset
                do { asset = try await RecapStore.importFile(url, into: folder) }
                catch RecapFailure.unavailable {
                    RecapDiagnostics.record("prepare \(tag) import unavailable +\(RecapDiagnostics.since(began))ms")
                    return nil
                }
                catch let error as NSError where error.domain == AVFoundationErrorDomain {
                    RecapDiagnostics.record("prepare \(tag) import failed +\(RecapDiagnostics.since(began))ms: \(error)")
                    try Task.checkCancellation()
                    return nil
                }
                RecapDiagnostics.record("prepare \(tag) imported +\(RecapDiagnostics.since(began))ms")
                var result = Prepared(asset:asset, peak:peak - from)
                if musicKeys.contains(pick.key) {
                    let sound = await RecapSoundEvidence.read(url)
                    result.classified = sound.classified
                    result.music = sound.music
                    result.audience = sound.audience
                    RecapDiagnostics.record("prepare \(tag) sound classified=\(sound.classified) music=\(sound.music) audience=\(sound.audience) +\(RecapDiagnostics.since(began))ms")
                }
                return result
            } else {
                let decoded = autoreleasepool(invoking: { image(pick.asset, edge: quickKeys.contains(pick.key) ? 1080 : 1440)?.jpegData(compressionQuality: 0.94) })
                RecapDiagnostics.record("prepare \(tag) photo bytes=\(decoded?.count ?? 0) +\(RecapDiagnostics.since(began))ms")
                guard let bytes = decoded else { return nil }
                let name = UUID().uuidString
                let url = folder.appending(path: name + ".jpg")
                try bytes.write(to: url, options: [.atomic, .completeFileProtection])
                return Prepared(asset: MediaAsset(id: name, relativePath: url.lastPathComponent,
                    fingerprint: try SHA256Fingerprinter().fingerprint(file: url)))
            }
        }
        // Decode photos while the video readers seek. Up to three concurrent short video exports, and only two large images resident per preparation batch.
        // Slot indices come from the plan, never from completion order.
        let movies = picks.indices.filter { picks[$0].video }
        let photos = picks.indices.filter { !picks[$0].video }
        let preparing = ProcessInfo.processInfo.systemUptime
        try await withThrowingTaskGroup(of: (Int, Prepared?).self) { tasks in
            var remaining = [movies.makeIterator(), photos.makeIterator()]
            for kind in remaining.indices {
                for _ in 0..<(discovery && kind == 0 ? 3 : 2) {
                    if let i = remaining[kind].next() { tasks.addTask { (i, try await prepare(picks[i])) } }
                }
            }
            var attempted = 0
            while let (i, item) = try await tasks.next() {
                try Task.checkCancellation()
                let kind = picks[i].video ? 0 : 1
                if let next = remaining[kind].next() { tasks.addTask { (next, try await prepare(picks[next])) } }
                if let item {
                    media[i] = item.asset
                    peaks[i] = item.peak
                    if item.classified { classifiedSounds += 1 }
                    if item.music { music.insert(picks[i].key) }
                    if item.audience { audience.insert(picks[i].key) }
                }
                attempted += 1
                RecapDiagnostics.record("prepared \(i) \(picks[i].video ? "video" : "photo") loaded=\(item != nil) attempted=\(attempted)/\(picks.count) total=\(media.count) +\(RecapDiagnostics.since(preparing))ms")
                if attempted % 12 == 0 { await audit?("preparing", ["attempted":Double(attempted), "loaded":Double(media.count)]) }
                progress(0.65 + 0.35 * Double(attempted) / Double(picks.count))
            }
        }
        try Task.checkCancellation()
        RecapDiagnostics.record("prepare done loaded=\(media.count) of \(picks.count); lookups public=\(publicEvents.count) prospects=\(prospects.count) naming=\(namingRequests.count)")
        let discovered = await publicCalendar + researched
        RecapDiagnostics.record("lookups calendar=\(discovered.count)")
        let evidence = await listings + results + discovered
        RecapDiagnostics.record("lookups evidence=\(evidence.count)")
        try Task.checkCancellation()
        var scenes = local.map { scene in
            guard scene.title == nil, !scene.privateOccasion, revision == nil, discovery || handpicked else { return scene }
            let concert = RecapStory.culture(scene.context) == "Concert"
            let heard = scene.items.filter { music.contains($0.key) }.count
            let live = scene.items.contains { audience.contains($0.key) } ||
                scene.context.contains { !$0.signals.hints.isDisjoint(with:["crowd","stage","audience","concert","performer","singer"]) }
            var named = RecapStory.named(scene, results:evidence)
            let performances = scene.context.filter { $0.video && $0.signals.stageLight }
            let audienceSeen = scene.context.contains { !$0.signals.kinds.isDisjoint(with:["crowd","audience","spectator"]) }
            let concertViews = performances.count >= 2 && audienceSeen &&
                scene.items.contains { $0.signals.stageLight }
            if concert && named.title == nil && ((heard > 0 && live) || concertViews) {
                named.title = String(localized:"Live music")
            }
            return named
        }
        var tripCount = 0
        if revision == nil && selection == nil {
            let travel = RecapDestinations(eligible)
            var seen = Set(scenes.compactMap(\.title))
            for i in scenes.indices where scenes[i].title == nil && !scenes[i].privateOccasion {
                guard let city = travel.destination(scenes[i]), seen.insert(city).inserted else { continue }
                scenes[i].title = city
                tripCount += 1
            }
        }
        let unchanged = scenes.flatMap { $0.items.map(\.key) } == picks.map(\.key)
        guard unchanged else { throw RecapFailure.save }
        var coverage = Array(repeating:RecapMonthCounts(),count:12)
        func bucket(_ date: Date) -> Int { calendar.component(.month,from:date) - 1 }
        for i in 0..<assets.count {
            if let date = assets.object(at:i).creationDate { coverage[bucket(date)].found += 1 }
        }
        for item in ranked { coverage[bucket(item.date)].ranked += 1 }
        for (i,item) in picks.enumerated() {
            coverage[bucket(item.date)].selected += 1
            if media[i] == nil { coverage[bucket(item.date)].unavailable += 1 }
        }
        if automatic {
            // Only fill missing slots with distinct material from that month.
            // A different outing never inherits the unavailable event's title.
            var taken = picks.enumerated().compactMap { media[$0.offset] == nil ? nil : $0.element }
            let attempted = Set(picks.map(\.key)).union(rejected)
            var recovered = [Int:[Moment]]()
            var inserted = [String:Prepared]()
            let end = ProcessInfo.processInfo.systemUptime + 2.5
            var queues = reserves
            let affected = (1...12).filter { coverage[$0-1].unavailable > 0 }
            for _ in 0..<12 {
                var pending = false
                for month in affected where coverage[month-1].recovered < coverage[month-1].unavailable {
                    try Task.checkCancellation()
                    guard ProcessInfo.processInfo.systemUptime < end else { break }
                    while let shot = queues[month]?.popLast() {
                        guard !attempted.contains(shot.key), isDistinct(shot,from:taken) else { continue }
                        pending = true
                        if shot.signals.faces < 2, autoreleasepool(invoking: {
                            guard let frame = image(shot.asset,edge:580)?.cgImage else { return true }
                            return distraction(frame)
                        }) { break }
                        if let replacement = try await prepare(shot,retry:true) {
                            recovered[month,default:[]].append(shot)
                            inserted[shot.key] = replacement
                            taken.append(shot)
                            coverage[month-1].recovered += 1
                        }
                        break
                    }
                }
                if !pending { break }
            }
            if !inserted.isEmpty {
                let original = Dictionary(uniqueKeysWithValues:picks.enumerated().map { ($0.element.key,$0.offset) })
                for month in recovered.keys.sorted() {
                    let alternatives = recovered[month, default:[]].sorted { $0.date < $1.date }
                    let position = scenes.firstIndex { $0.month >= month } ?? scenes.endIndex
                    scenes.insert(Scene(month:month,quick:true,items:alternatives),at:position)
                }
                var updated = [Int:MediaAsset](), times = [Int:Double]()
                for (i,item) in scenes.flatMap(\.items).enumerated() {
                    if let new = inserted[item.key] {
                        updated[i] = new.asset
                        times[i] = new.peak
                    } else if let j = original[item.key] {
                        updated[i] = media[j]
                        times[i] = peaks[j]
                    }
                }
                media = updated
                peaks = times
            }
        }
        guard media.count >= 2 else { throw RecapFailure.unavailable }
        let lookups = evidence
        let verifiedCulture = lookups.filter { item in
            RecapCalendar.cultural.contains(item.request.query.kind) && item.link != nil &&
                scenes.contains(where: { $0.link == item.link })
        }
        await audit?("researched", [
            "soundClassified": Double(classifiedSounds), "musicExamined": Double(musicKeys.count), "musicHeard": Double(music.count),
            "audienceHeard": Double(audience.count),
            "tripTitles": Double(tripCount), "occasionTitles": Double(privateCount),
            "cultureQueries": Double(lookups.filter { RecapCalendar.cultural.contains($0.request.query.kind) }.count),
            "cultureTitles": Double(verifiedCulture.count),
            "orderPreserved": 1, "beforeRankingQueries": Double(early.count),
            "eventCandidates": Double(candidates.count + before.count + prospects.count + publicEvents.count),
            "webAgentHits": Double(lookups.filter { $0.agent }.count),
            "publicQueries": Double(namingRequests.count + early.count + discovered.count),
            "liveResponses": Double(lookups.filter { $0.network && $0.http == 200 }.count),
            "scheduleHits": Double(lookups.filter { $0.title != nil }.count),
            "webChapters": Double(scenes.filter { $0.link != nil }.count),
            "namedChapters": Double(scenes.filter { $0.title != nil }.count)
        ])
        #if DEBUG
        if audit != nil {
            let labels = scenes.filter { !$0.quick }.map { scene in
                ["month":String(scene.month), "title":scene.title ?? "", "private":String(scene.privateOccasion),
                 "proposal":RecapStory.culture(scene.context) ?? "", "web":String(scene.link != nil),
                 "lit":String(scene.context.filter { $0.signals.stageLight }.count),
                 "music":String(scene.items.filter { music.contains($0.key) }.count)]
            }
            try? JSONEncoder().encode(labels).write(to:URL.documentsDirectory.appending(path:"recap-labels.json"),
                                                  options:[.atomic,.completeFileProtection])
            let lookupAudit = lookups.map { proof in ["place":proof.request.query.place,"day":proof.request.query.date,
                "kind":proof.request.query.kind, "site":proof.listing?.venue ?? "", "link":proof.link ?? "", "agent": String(proof.agent), "http":String(proof.http),"hit":proof.title ?? "", "used":scenes.first { $0.link != nil && $0.link == proof.link }?.title ?? ""] }
            try? JSONEncoder().encode(lookupAudit).write(to:URL.documentsDirectory.appending(path:"recap-lookups.json"),
                                                      options:[.atomic,.completeFileProtection])
        }
        #endif
        if (revision != nil || handpicked) && media.count != picks.count { throw RecapRequest.Problem.unavailable }
        if !handpicked {
            // Removing a chapter can also leave fewer than four opening shots.
            // Rescue them without regrouping the creator's other scenes.
            scenes = batchStills(scenes,media:&media,peaks:&peaks,foldSingles:automatic)
        }
        let arranged = scenes.flatMap(\.items)
        let document = timeline(year: year, scenes: scenes, media: media, peaks: peaks, middle:middle || revision?.request.middle == true)
        guard document.clips.count >= 2 else { throw RecapFailure.unavailable }
        let used = Set(document.clips.map(\.clipIndex))
        for i in used { coverage[bucket(arranged[i].date)].used += 1 }
        if let audit {
            let keys = Set(used.map { arranged[$0].key })
            #if DEBUG
            if let firstUseAuditID {
                // Output only. Compare on the host after the movie is finished.
                let rows = scenes.map { scene in
                    ["role": scene.intro ? "opening" : scene.quick ? "accent" : "featured",
                     "month": String(scene.month), "title": scene.title ?? "",
                     "ids": scene.items.map(\.key).filter(keys.contains).joined(separator: ",")]
                }
                let url = URL.documentsDirectory.appending(path: firstUseAuditID.uuidString + "-sources.json")
                try JSONEncoder().encode(rows).write(to: url, options: [.atomic, .completeFileProtection])
            }
            #endif
            let prior = profile.reference
            let wideClips = document.clips.filter { arranged[$0.clipIndex].wide && $0.raw["recap_role"] != .string("opening") }
            let unsafe = wideClips.filter { clip in
                clip.splitSectionID == nil || clip.raw["source_crop"] != nil || clip.raw["media_transform"] == nil
            }
            await audit("composed", [
                "landscapes": Double(wideClips.count), "unfittedLandscapes": Double(unsafe.count),
                "priorHighlights":Double(keys.filter { prior?.featured[$0] != nil }.count),
                "priorQuick":Double(keys.filter { prior?.accents[$0] != nil }.count),
                "opening":Double(scenes.first?.intro == true ? scenes[0].items.count : 0),
                "uniqueSources":Double(keys.count),
                "paired":Double(document.splitScreenSections.filter { $0.presentation != nil }.count),
                "rejectedSources":Double(keys.intersection(profile.blocked).count)
            ])
        }
        for (index, asset) in media where !used.contains(index) {
            try? FileManager.default.removeItem(at: folder.appending(path: asset.relativePath))
        }
        let draft = RecapDraft(id: id, year: year, snapshot: document.encodeSnapshot(),
                               media: media.filter { used.contains($0.key) },
                               chapters:RecapChapter.capture(scenes,document),isRevision:revision != nil, selection:scope, coverage:automatic ? coverage : nil)
        try Task.checkCancellation()
        if let revision { _ = try revision.request.parent(in:store) }
        try store.write(draft)
        saved = true
        progress(1)
        return draft
    }

    #if DEBUG
    @TaskLocal static var importFailure: (@Sendable (String, Int) -> Bool)?
    #endif

    private static func isDistinct(_ shot: Moment, from others: [Moment]) -> Bool {
        let burst = shot.asset.burstIdentifier
        return !others.contains { other in
            shot.key == other.key || RecapStory.duplicate(shot,other) ||
                (burst != nil && burst == other.asset.burstIdentifier)
        }
    }

    private static func reservePools(_ ranked: [Moment], details: [String:Moment], sampled: Set<String>,
                                     excluding: Set<String>, calendar: Calendar) -> [Int:[Moment]] {
        var pools = [Int:[Moment]]()
        let groups = Dictionary(grouping:ranked) { calendar.component(.month,from:$0.date) }
        for (month,items) in groups {
            var scores = [(Double,Moment)]()
            var remaining = [Moment]()
            for original in items where !excluding.contains(original.key) {
                if sampled.contains(original.key) && details[original.key] == nil { continue }
                let item = details[original.key] ?? original
                if let score = RecapStory.reserveScore(item) { scores.append((score,item)) }
                else if !item.signals.analyzed { remaining.append(item) }
            }
            // Six shots can already be in the cut. Keep a few more options
            // for an unavailable original without rescanning the whole month.
            if scores.count < 10 {
                for item in remaining.sorted(by:{ $0.rank > $1.rank }).prefix(6) {
                    guard let checked = autoreleasepool(invoking:{ refine(item,lens:nil,saved:false,screening:true) }),
                          let score = RecapStory.reserveScore(checked) else { continue }
                    scores.append((score,checked))
                    if scores.count == 10 { break }
                }
            }
            pools[month] = scores.sorted { $0.0 < $1.0 }.map(\.1)
        }
        return pools
    }

    private static func supplementMonths(_ plan: inout [Scene], reserves: [Int:[Moment]]) {
        var occupied = plan.flatMap(\.items)
        for month in reserves.keys.sorted() {
            let existing = plan.filter { $0.month == month }.flatMap(\.items)
            guard existing.count < 6 else { continue }
            var shots = [Moment]()
            for candidate in reserves[month,default:[]].reversed() {
                guard isDistinct(candidate,from:occupied) else { continue }
                shots.append(candidate)
                occupied.append(candidate)
                if existing.count + shots.count == 6 { break }
            }
            guard !shots.isEmpty else { continue }
            let position = plan.firstIndex { $0.month >= month } ?? plan.endIndex
            plan.insert(Scene(month:month,quick:true,items:shots.sorted { $0.date < $1.date }),at:position)
        }
    }

    private static func selectedScenes(_ moments: [Moment], calendar: Calendar) -> [Scene] {
        var scenes = [Scene]()
        var group = [Moment]()
        func flush() {
            guard let first = group.first else { return }
            scenes.append(Scene(month: calendar.component(.month, from: first.date), quick: false,
                                items: group, context: group))
            group.removeAll()
        }
        for shot in moments {
            if let last = group.last, group.count == 12 || !calendar.isDate(last.date, inSameDayAs: shot.date) ||
                (shot.video && group.filter(\.video).count >= 2 && group.count >= 3) {
                flush()
            }
            group.append(shot)
        }
        flush()
        return scenes
    }

    private static func image(_ asset: PHAsset, edge: CGFloat) -> UIImage? {
        let options = PHImageRequestOptions()
        options.isSynchronous = true
        options.deliveryMode = edge > 300 ? .highQualityFormat : .fastFormat
        options.resizeMode = .fast
        options.isNetworkAccessAllowed = false
        var image: UIImage?
        let size = CGSize(width: edge, height: edge)
        func fetch() {
            PHImageManager.default().requestImage(for: asset, targetSize: size,
                contentMode: .aspectFit, options: options) { value, _ in image = value }
        }
        fetch()
        // Recently imported originals may have no fast thumbnail yet (Photos 3303).
        // Ask the local decoder for a scaled frame, still with networking disabled.
        if image == nil {
            options.deliveryMode = .highQualityFormat
            options.resizeMode = .exact
            fetch()
        }
        return image
    }

    private static func score(_ asset: PHAsset, explicit: Bool) -> Moment? {
        guard let date = asset.creationDate, explicit || !asset.mediaSubtypes.contains(.photoScreenshot),
              explicit || !asset.mediaSubtypes.contains(.videoScreenRecording), asset.mediaType != .video || asset.duration >= 0.5,
              let cg = image(asset, edge: 192)?.cgImage else { return nil }
        var pixels = [UInt8](repeating: 0, count: 72)
        pixels.withUnsafeMutableBytes { data in
            let ctx = CGContext(data: data.baseAddress, width: 9, height: 8, bitsPerComponent: 8,
                                bytesPerRow: 9, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: 0)
            ctx?.draw(cg, in: CGRect(x: 0, y: 0, width: 9, height: 8))
        }
        var hash: UInt64 = 0
        for bit in 0..<64 {
            let k = bit + bit / 8
            hash = (hash << 1) | (pixels[k] > pixels[k + 1] ? 1 : 0)
        }
        let mean = pixels.reduce(0.0) { $0 + Double($1) } / Double(pixels.count)
        let contrast = pixels.reduce(0.0) { $0 + abs(Double($1) - mean) } / Double(pixels.count)
        let exposure = 1 - abs(mean - 128) / 128
        let base = min(0.32, contrast / 160) + exposure * 0.12 + (asset.mediaType == .video ? 0.16 : 0)
        return Moment(asset: asset, date: date, score: base, hash: hash)
    }

    private static func loadPeopleModel(enabled: Bool) async -> RecapPeopleLens? {
        enabled ? RecapPeopleLens() : nil
    }

    // Run a single face model alongside ceremony recognition. Spread the
    // allowance over the year even if one day has hundreds of portraits.
    private static func inspectPeople(_ shots: [Moment], lens: RecapPeopleLens?) async -> [String:RecapPortrait] {
        guard let lens else { return [:] }
        var results = [String:RecapPortrait]()
        let count = min(135,shots.count)
        for n in 0..<count {
            if Task.isCancelled { break }
            let shot = shots[(2*n+1)*shots.count/(2*count)]
            autoreleasepool {
                guard let picture = image(shot.asset,edge:384)?.cgImage else { return }
                let faces = lens.inspect(picture)
                var signals = shot.signals
                signals.vectors = faces.compactMap(\.feature)
                signals.smile = faces.contains { $0.smile || $0.open }
                signals.faces = max(faces.count, signals.faces)
                results[shot.key] = signals
            }
        }
        return results
    }

    static func refine(_ candidate: Moment, lens: RecapPeopleLens?, saved: Bool, screening: Bool = false) -> Moment? {
        guard let cg = image(candidate.asset, edge: 224)?.cgImage else { return candidate }
        let rating = VNCalculateImageAestheticsScoresRequest()
        let faces = VNDetectFaceRectanglesRequest()
        let tags = VNClassifyImageRequest()
        let handler = VNImageRequestHandler(cgImage:cg)
        try? handler.perform([rating, faces, tags])
        guard saved || rating.results?.first?.isUtility != true else { return nil }
        let count = faces.results?.count ?? 0
        var result = Moment(asset:candidate.asset,date:candidate.date,
            score: candidate.score + Double(rating.results?.first?.overallScore ?? 0) + Double(min(3,count)) * 0.15,
            hash:candidate.hash)
        result.signals.analyzed = true
        result.signals.stageLight = candidate.video && stageLighting(cg)
        result.signals.faces = count
        // Vision's origin is the lower left. Keep only two placement hints.
        let bounds = (faces.results ?? []).map(\.boundingBox)
        result.signals.upperFace = bounds.contains { $0.maxY > 0.74 && $0.minY < 0.95 }
        result.signals.lowerFace = bounds.contains { $0.maxY > 0.10 && $0.minY < 0.30 }
        let devices: Set<String> = ["computer","monitor","television","laptop","screen","document","poster",
                                    "receipt","signboard","keyboard","display","screenshot","menu"]
        result.signals.distraction = (tags.results ?? []).contains {
            devices.contains($0.identifier) && $0.confidence > 0.13
        }
        if !screening && count < 2 && !result.signals.distraction {
            let text = VNDetectTextRectanglesRequest()
            try? handler.perform([text])
            let boxes = text.results ?? []
            let area = boxes.reduce(0.0) { $0 + Double($1.boundingBox.width * $1.boundingBox.height) }
            result.signals.distraction = boxes.count >= 9 || area > 0.23
        }
        result.signals.kinds = Set((tags.results ?? []).filter { $0.confidence >= 0.38 }
            .prefix(14).map { $0.identifier.replacingOccurrences(of:"_",with:" ") })
        // Weaker classifications can propose a lookup across multiple shots.
        // They cannot independently supply a title or change a shot's score.
        result.signals.hints = Set((tags.results ?? []).filter { $0.confidence >= 0.10 }
            .prefix(40).map { $0.identifier.replacingOccurrences(of:"_",with:" ") })
        if let lens, saved || count > 0, let photo = image(candidate.asset, edge: 520) {
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            format.opaque = true
            let scale = min(1, 660 / max(photo.size.width, photo.size.height))
            let size = CGSize(width:photo.size.width*scale, height:photo.size.height*scale)
            if let upright = UIGraphicsImageRenderer(size:size, format:format).image(actions: { _ in
                photo.draw(in:CGRect(origin:.zero,size:size))
            }).cgImage {
                let people = lens.inspect(upright)
                result.signals.vectors = people.compactMap(\.feature)
                result.signals.smile = people.contains { $0.smile || $0.open }
                result.signals.faces = max(people.count, count)
            }
        }
        return result
    }

    // Review the actual finalists at a larger size. A face on another screen
    // and a poster can pass the tiny thumbnail's people and contrast checks.
    private static func brightSamples(_ image: CGImage) -> Int {
        var pixels = [UInt8](repeating: 0, count: 16*16*4)
        pixels.withUnsafeMutableBytes { bytes in
            let ctx = CGContext(data:bytes.baseAddress,width:16,height:16,bitsPerComponent:8,bytesPerRow:64,
                                space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)
            ctx?.draw(image,in:CGRect(x:0,y:0,width:16,height:16))
        }
        let bright = stride(from:0,to:pixels.count,by:4).filter { i in
            max(pixels[i],pixels[i+1],pixels[i+2]) > 95
        }.count
        return bright
    }

    // Compare the final edit, including the opening and month changes. Hashes
    // alone miss reframed copies and the next pose in a burst. A video poster
    // is not reliable evidence about the motion in the selected interval.
    private static func distinctScenes(_ plan: [Scene], stats: inout [String:Double]) throws -> [Scene] {
        let start = ProcessInfo.processInfo.systemUptime
        let ordered = plan.sorted { ($0.quick ? 1 : 0) < ($1.quick ? 1 : 0) }
        var kept = [(Moment,VNFeaturePrintObservation)]()
        var excluded = Set<String>()
        var bursts = Set<String>()
        for scene in ordered {
            let photos = scene.items.filter { !$0.video }.sorted { a,b in
                func priority(_ item: Moment) -> Double {
                    item.rank + (item.signals.occasion != nil ? 4 : 0) +
                        (item.signals.matchView ? 0.35 : 0) + (item.signals.smile ? 0.2 : 0)
                }
                return priority(a) > priority(b)
            }
            for item in photos {
                try Task.checkCancellation()
                if let burst = item.asset.burstIdentifier, bursts.contains(burst) {
                    excluded.insert(item.key)
                    continue
                }
                guard ProcessInfo.processInfo.systemUptime - start < 2.5 else { break }
                let fingerprint: VNFeaturePrintObservation? = autoreleasepool {
                    guard let frame = image(item.asset,edge:288)?.cgImage else { return nil }
                    let request = VNGenerateImageFeaturePrintRequest()
                    request.revision = VNGenerateImageFeaturePrintRequestRevision2
                    request.imageCropAndScaleOption = .scaleFit
                    try? VNImageRequestHandler(cgImage:frame).perform([request])
                    return request.results?.first as? VNFeaturePrintObservation
                }
                guard let fingerprint else { continue }
                let repeatPhoto = kept.contains { prior, observation in
                    let gap = abs(item.date.timeIntervalSince(prior.date))
                    // Require a much closer likeness across unrelated events.
                    // Keep similar venues on different days if the views differ.
                    let sameScene = scene.items.contains { $0.key == prior.key }
                    let limit: Float = sameScene && gap < 900 ? 0.70 : gap < 9000 ? 0.60 : 0.46
                    var distance = Float.infinity
                    do { try fingerprint.computeDistance(&distance,to:observation) } catch { return false }
                    return distance < limit
                }
                if repeatPhoto { excluded.insert(item.key) }
                else {
                    if let burst = item.asset.burstIdentifier { bursts.insert(burst) }
                    kept.append((item,fingerprint))
                }
            }
        }
        stats["visualChecks"] = Double(kept.count + excluded.count)
        stats["nearDuplicates"] = Double(excluded.count)
        stats["visualSeconds"] = ProcessInfo.processInfo.systemUptime - start
        return plan.compactMap { scene in
            let shots = scene.items.filter { !excluded.contains($0.key) }
            guard !shots.isEmpty else { return nil }
            return Scene(month:scene.month,quick:scene.quick,items:shots,sport:scene.sport,
                         intro:scene.intro,context:scene.context)
        }
    }

    // Reassign, never duplicate, surviving transition photos if the last
    // visual check removed too many opening frames. Keep a transition in
    // every contributing month. Do not take shots from titled events.
    private static func restoreOpening(_ scenes: [Scene]) -> [Scene] {
        guard scenes.first?.intro != true else { return scenes }
        var result = scenes
        var opening = [Moment]()
        for i in result.indices where result[i].quick && result[i].items.count >= 4 {
            let scene = result[i]
            var shots = scene.items
            guard let index = shots.lastIndex(where: { !$0.video }) else { continue }
            opening.append(shots.remove(at:index))
            result[i] = Scene(month:scene.month,quick:true,items:shots)
            if opening.count == 9 { break }
        }
        guard opening.count >= 4 else { return scenes }
        result.insert(Scene(month:0,quick:true,items:opening,intro:true),at:0)
        return result
    }

    private static func distraction(_ image: CGImage) -> Bool {
        let bright = brightSamples(image)
        if bright < 21 { return true }
        let text = VNRecognizeTextRequest()
        text.recognitionLevel = .fast
        text.usesLanguageCorrection = false
        text.minimumTextHeight = 0.018
        let boxes = VNDetectRectanglesRequest()
        boxes.minimumSize = 0.22
        boxes.minimumAspectRatio = 0.33
        boxes.maximumAspectRatio = 0.72
        boxes.maximumObservations = 4
        try? VNImageRequestHandler(cgImage:image).perform([text,boxes])
        let words = (text.results ?? []).filter { ($0.topCandidates(1).first?.string.count ?? 0) >= 3 }
        let area = words.reduce(0.0) { $0 + Double($1.boundingBox.width * $1.boundingBox.height) }
        if words.count >= 7 || area > 0.18 { return true }
        return (boxes.results ?? []).contains { box in
            let rect = box.boundingBox
            let coverage = rect.width * rect.height
            guard coverage > 0.055 && coverage < 0.78 else { return false }
            let inside = words.filter { rect.contains(CGPoint(x:$0.boundingBox.midX,y:$0.boundingBox.midY)) }
            return inside.count >= 2 || (inside.count == 1 && bright < 90)
        }
    }

    private static func bestTime(_ video: AVAsset, duration: Double) async -> Double {
        let generator = AVAssetImageGenerator(asset: video)
        generator.maximumSize = CGSize(width: 240, height: 240)
        generator.appliesPreferredTrackTransform = true
        generator.requestedTimeToleranceBefore = CMTime(seconds: 0.25, preferredTimescale: 600)
        generator.requestedTimeToleranceAfter = generator.requestedTimeToleranceBefore
        var winner = duration / 2, high = -Double.infinity
        for fraction in [0.5, 0.22, 0.78] where !Task.isCancelled {
            let time = CMTime(seconds: fraction * duration, preferredTimescale: 600)
            guard let (frame, actual) = try? await generator.image(at: time),
                  let score = await judgeFrame(frame) else { continue }
            if score > high { high = score; winner = actual.seconds }
        }
        return winner
    }

    /// Vision's synchronous `perform` blocks its thread until work it hands on finishes. Called straight from the
    /// preparing tasks, three videos judged at once held every cooperative thread of a three-core simulator and the
    /// whole-year build stopped there for good, at 0% CPU (KRI-1991, run 53218792101: three threads parked in
    /// `perform` for 70 s and more). The frames are judged on this queue instead, one at a time, while the preparing
    /// task waits suspended, so no number of videos can occupy the cooperative pool.
    private static let frameJudge = DispatchQueue(label: "kria.recap.best-frame", qos: .userInitiated)
    private struct Frame: @unchecked Sendable { let image: CGImage }

    /// A frame's score as the cut's centre, or nil when Vision rates it a utility shot or cannot rate it.
    private static func judgeFrame(_ image: CGImage) async -> Double? {
        let frame = Frame(image: image)
        return await withCheckedContinuation { continuation in
            frameJudge.async {
                continuation.resume(returning: autoreleasepool { frameScore(frame.image) })
            }
        }
    }

    private static func frameScore(_ frame: CGImage) -> Double? {
        let rating = VNCalculateImageAestheticsScoresRequest()
        guard (try? VNImageRequestHandler(cgImage: frame).perform([rating])) != nil,
              let hit = rating.results?.first, !hit.isUtility else { return nil }
        let request = VNDetectFaceRectanglesRequest()
        let text = VNDetectTextRectanglesRequest()
        try? VNImageRequestHandler(cgImage:frame).perform([request,text])
        let faces = Double(min(3, request.results?.count ?? 0))
        let words = Double(text.results?.count ?? 0)
        // A good library poster can still open onto a dark frame or a
        // screen. Judge the exact samples that compete for the cut.
        let visibility = brightSamples(frame) < 21 ? -2.0 : 0.0
        let area = (text.results ?? []).reduce(0.0) { $0 + Double($1.boundingBox.width * $1.boundingBox.height) }
        return Double(hit.overallScore) + 0.12 * faces + visibility - min(1.5, words * 0.05 + area * 3)
    }

    struct Scene: Sendable {
        let month: Int
        let quick: Bool
        let items: [Moment]
        var title: String?
        var link: String?
        var sport = false
        var intro = false
        var layout: String?
        var context: [Moment] = []
        var privateOccasion = false
    }

    private struct Highlight {
        let members: [Moment]
        let priority: Double
        var name: String?
        var link: String?
        var sport = false
    }

    private static func otherMatches(_ results: [RecapCalendar.Evidence], profile: RecapProfile) -> Set<String> {
        Set(results.filter { evidence in
            guard let title = evidence.title, ["stadium","football"].contains(evidence.request.query.kind),
                  !profile.club.isEmpty else { return false }
            return !LiveCalendar.normalized(title).contains(LiveCalendar.normalized(profile.club))
        }.flatMap { $0.request.keys })
    }

    private static func chapters(_ all: [Moment], calendar: Calendar, profile: RecapProfile,
                                 results: [RecapCalendar.Evidence]) -> [Scene] {
        let reference = profile.reference
        let archive = reference?.featured ?? [:]
        let accents = reference?.accents ?? [:]
        let reserved = Set(reference?.opening ?? [])
        let available = all.filter { !reserved.contains($0.key) }
        let months = Dictionary(grouping:available) { calendar.component(.month,from:$0.date) }
        var result = [Scene]()
        var used = Set<String>()
        let otherClubVisits = otherMatches(results,profile:profile)
        for month in months.keys.sorted() {
            let members = months[month] ?? []
            var events = [[Moment]]()
            for item in members {
                let prior = events.last?.last
                let gap = prior.map { item.date.timeIntervalSince($0.date) } ?? .infinity
                let distance = prior?.asset.location.flatMap { a in item.asset.location.map { a.distance(from:$0) } } ?? 0
                if gap > 5400 || (gap > 600 && distance > 5000) { events.append([]) }
                events[events.count - 1].append(item)
            }
            var choices = [Highlight]()
            var seenNames = Set<String>()
            var transitionPool = [Moment]()
            for group in events {
                let previous = group.filter { archive[$0.key] != nil }
                let identified = !previous.isEmpty || group.contains { $0.asset.location != nil || profile.names[$0.key] != nil ||
                    profile.examples.contains($0.key) }
                let names = Set(group.compactMap { profile.names[$0.key] })
                // Venue and date alone can put a different team's fixture on a
                // downloaded stadium selfie. Skip that visit unless explicitly named.
                if !profile.club.isEmpty && names.isEmpty {
                    if group.contains(where: { otherClubVisits.contains($0.key) }) { continue }
                }
                transitionPool += group.filter { !$0.signals.distraction }
                guard names.count <= 1 else { continue }
                let correction = names.first
                let merit = (previous.isEmpty ? 0.0 : 3.0) + (group.map(\.rank).max() ?? 0) + min(0.55, Double(group.count - 1) * 0.15) + (identified ? 0.52 : 0)
                var pick = Highlight(members:group, priority:merit)
                if let name = correction, !name.isEmpty {
                    let sport = name.contains("–") || name.localizedCaseInsensitiveContains("olympics") ||
                        name.localizedCaseInsensitiveContains("marathon")
                    pick = Highlight(members:group, priority:20+merit, name:name, sport:sport)
                }
                let supported = results.compactMap { proof -> Highlight? in
                    guard let event = proof.title, let link = proof.link, correction != "" else { return nil }
                    let query = proof.request.query
                    var near = group.filter { proof.request.keys.contains($0.key) }
                    if let lat = proof.listing?.latitude, let lon = proof.listing?.longitude {
                        let center = CLLocation(latitude:lat,longitude:lon)
                        let radius = query.kind == "Campus ceremony" ? 280.0 : query.kind == "Market" ? 125.0 : 160.0
                        near = near.filter { ($0.asset.location?.distance(from:center) ?? .infinity) < radius }
                    }
                    guard near.count >= 2 else { return nil }
                    func count(_ tags: Set<String>) -> Int {
                        near.filter { !tags.isDisjoint(with:$0.signals.kinds) }.count
                    }
                    let favorite = !profile.club.isEmpty && LiveCalendar.normalized(event).contains(LiveCalendar.normalized(profile.club))
                    var title = event
                    var sport = false
                    var weight = 10.0
                    switch query.kind {
                    case "stadium", "football", "baseball":
                        guard near.count >= 3, let start = proof.start,
                              near.contains(where: { (-5400...12600).contains($0.date.timeIntervalSince(start)) }),
                              count(RecapStory.arena) >= 1 || correction != nil else { return nil }
                        sport = true
                        weight = favorite ? 16 : 5
                        if let correction {
                            title = correction
                        }
                    case "road race":
                        guard let correction, LiveCalendar.normalized(event).contains(LiveCalendar.normalized(correction)) else { return nil }
                        title = correction
                        sport = true
                    case "Campus ceremony":
                        guard near.count >= 3, count(["stadium","arena","graduation","crowd","graduation cap"]) >= 2 else { return nil }
                        if profile.names.values.contains(where: { $0.localizedCaseInsensitiveContains("graduation") }) { return nil }
                    case "Concert", "Market", "Street festival":
                        let candidate = Scene(month:month,quick:false,items:near,context:near)
                        guard RecapStory.named(candidate,results:[proof]).link != nil else { return nil }
                    case "Live music":
                        guard near.count >= 3 && count(["concert","stage","festival","singer","crowd","musical instrument","audience","party"]) >= 2 else { return nil }
                    default: return nil
                    }
                    if let correction, correction != title { return nil }
                    return Highlight(members:near,priority:(correction == nil ? weight : 21) + merit,
                                     name:title,link:link,sport:sport)
                }
                if supported.count == 1 { pick = supported[0] }
                choices.append(pick)
            }
            var selected = [Moment]()
            func repeats(_ a: Moment, _ b: Moment) -> Bool {
                let seconds = abs(a.date.timeIntervalSince(b.date))
                let distance = (a.hash ^ b.hash).nonzeroBitCount
                if seconds < 6 || distance <= (seconds < 5400 ? 15 : 10) { return true }
                let people = a.signals.faces
                return seconds < 90 && people > 0 && people == b.signals.faces && a.wide == b.wide
            }
            func take(_ pool: [Moment], limit: Int, highlight: Bool) -> [Moment] {
                var batch = [Moment]()
                var remaining = pool
                if highlight {
                    let wide = pool.filter { $0.wide && (!$0.video || $0.asset.duration >= 2.6) }
                    let threshold = (pool.map(\.rank).max() ?? 0) - 0.48
                    var distinct = [Moment]()
                    for shot in wide.sorted(by:{ $0.rank > $1.rank }) where shot.rank >= threshold {
                        guard !distinct.contains(where:{ repeats($0,shot) }) else { continue }
                        distinct.append(shot)
                    }
                    if distinct.count >= 3 || (distinct.count == 2 && pool.count <= 5) {
                        remaining = distinct
                    }
                }
                while !remaining.isEmpty && batch.count < limit {
                    func value(_ m:Moment) -> Double {
                        var v = m.rank
                        if profile.names[m.key]?.isEmpty == false { v += 0.12 }
                        if highlight && !batch.isEmpty {
                            if m.video && !batch.contains(where: \.video) { v += 0.17 }
                            if m.signals.faces == 0 && batch.allSatisfy({ $0.signals.faces > 0 }) && profile.setting > 0 { v += 0.19 }
                            if m.signals.faces > 0 && batch.allSatisfy({ $0.signals.faces == 0 }) { v += 0.25 }
                            if m.wide && batch.allSatisfy(\.wide) { v += 0.12 }
                        }
                        if !highlight {
                            if m.video { v -= 0.25 }
                            if m.signals.faces > 0 { v += 0.13 }
                            if batch.contains(where: { abs($0.date.timeIntervalSince(m.date)) < 5400 }) { v -= 0.42 }
                        }
                        return v
                    }
                    guard let best = remaining.max(by:{value($0)<value($1)}) else { break }
                    batch.append(best)
                    selected.append(best)
                    remaining.removeAll { repeats($0, best) }
                }
                return batch.sorted { $0.date < $1.date }
            }
            let sorted = choices.sorted { $0.priority > $1.priority }
            let featured = sorted.filter { pick in
                guard let title = pick.name, !used.contains(title),
                      pick.priority > 9 || profile.club.isEmpty else { return false }
                return seenNames.insert(title).inserted
            }
            let maxScenes = month == months.keys.max() ? 3 : 4
            var leads = featured.isEmpty ? Array(sorted.prefix(months.count <= 5 && month != months.keys.max() ? 2 : 1)) : Array(featured.prefix(maxScenes))
            // Keep a second distinct scene when it was part of the reference.
            // Never append a stray short shot behind the final event.
            if month != months.keys.max(), !featured.isEmpty, leads.count < maxScenes,
               let continuation = sorted.first(where: { pick in
                   pick.name == nil && pick.members.filter { archive[$0.key] != nil }.count >= 2
               }) {
                leads.append(continuation)
            }
            var highlights = [Scene]()
            let byKey = Dictionary(uniqueKeysWithValues:members.map { ($0.key,$0) })
            var scheduled = Set<String>()
            for lead in leads {
                let favorites = lead.members.filter { archive[$0.key] != nil }
                let newPool = lead.members.filter { accents[$0.key] == nil }
                var layout: String?
                let shots: [Moment]
                if !favorites.isEmpty {
                    let favoritesIDs = Set(favorites.map(\.key))
                    guard scheduled.isDisjoint(with:favoritesIDs) else { continue }
                    let prior = reference?.groups?.first { !favoritesIDs.isDisjoint(with:$0.keys) }
                    let resolved = prior?.keys.compactMap { byKey[$0] } ?? []
                    if let prior, resolved.count == prior.keys.count, Set(prior.keys).count == resolved.count,
                       resolved.count <= 4, scheduled.isDisjoint(with:prior.keys) {
                        shots = resolved
                        layout = prior.layout
                    } else { shots = Array(favorites.prefix(4)) }
                    selected += shots
                } else {
                    shots = take(newPool.isEmpty ? lead.members : newPool,limit:3,highlight:true)
                }
                guard !shots.isEmpty else { continue }
                scheduled.formUnion(shots.map(\.key))
                if let name = lead.name { used.insert(name) }
                highlights.append(Scene(month:month,quick:false,items:shots,title:lead.name,link:lead.link,sport:lead.sport,layout:layout,context:lead.members))
            }
            // Do not pad a month with unrelated camera-roll items. Keep other
            // takes from featured events, or visually supported establishing shots.
            let eventKeys = Set(leads.flatMap { $0.members.map(\.key) })
            let scenes: Set<String> = ["stadium","arena","stage","concert","crowd","mountain",
                                       "landscape","beach","sunset sunrise","sea","wedding","graduation"]
            let previousRoll = members.filter { item in
                accents[item.key] != nil && !selected.contains(where: { $0.key == item.key })
            }
            let fromReference = selected.contains { archive[$0.key] != nil }
            let extra = !previousRoll.isEmpty ? Array(previousRoll.suffix(5)) : fromReference ? [] : take(transitionPool.filter { item in
                guard !selected.contains(where: { repeats($0, item) }) else { return false }
                if eventKeys.contains(item.key) || profile.examples.contains(item.key) ||
                    profile.names[item.key]?.isEmpty == false { return true }
                return item.signals.faces >= 2 || !item.signals.kinds.isDisjoint(with:scenes)
            },limit:12,highlight:false)
            if !extra.isEmpty { result.append(Scene(month:month,quick:true,items:extra)) }
            result += highlights.sorted { $0.items[0].date < $1.items[0].date }
        }
        let usedKeys = Set(result.flatMap { $0.items.map(\.key) })
        let pool = all.filter { !usedKeys.contains($0.key) && !$0.video }
        let byKey = Dictionary(uniqueKeysWithValues:pool.map { ($0.key,$0) })
        var opening = (reference?.opening ?? []).compactMap { byKey[$0] }
        if opening.count < 6, all.count >= 60 {
            let available = pool.filter { $0.signals.faces > 0 || $0.signals.personal > 0.05 }
            var days = Set<Date>()
            opening = Array(available.sorted { $0.rank > $1.rank }.filter {
                days.insert(calendar.startOfDay(for:$0.date)).inserted
            }.prefix(12)).sorted { $0.date < $1.date }
        }
        if opening.count >= 6 {
            result.insert(Scene(month:0, quick:true, items:Array(opening.prefix(12)), intro:true), at:0)
        }
        return result
    }

    // Estimate quiet space once per hero, rather than tracking a moving caption.
    // The same anchor holds across the cuts that make up one event.
    private struct Light {
        var top = 0.0, bottom = 0.0, topNoise = 0.0, bottomNoise = 0.0
    }
    // The layout pass needs geometry and occasional small previews. Keep
    // PhotoKit lookup lazy and separate from arranging panels and titles.
    struct LayoutShot {
        let aspect: Double
        let video: Bool
        let signals: RecapPortrait
        let thumbnail: (CGFloat) -> UIImage?
        var wide: Bool { aspect > 1 }
    }

    struct LayoutScene {
        let month: Int
        let quick: Bool
        let items: [LayoutShot]
        var title: String?
        var sport = false
        var intro = false
        var layout: String?
    }

    private static func light(_ item: LayoutShot) -> Light {
        guard let frame = item.thumbnail(224) else { return Light() }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let rect = CGRect(x:0,y:0,width:32,height:48)
        let factor = max(rect.width / frame.size.width,rect.height / frame.size.height)
        let w = frame.size.width * factor, h = frame.size.height * factor
        guard let cg = UIGraphicsImageRenderer(size:rect.size,format:format).image(actions: { _ in
            frame.draw(in:CGRect(x:(32-w)/2,y:(48-h)/2,width:w,height:h))
        }).cgImage else { return Light() }
        var pixels = [UInt8](repeating:0,count:32*48)
        pixels.withUnsafeMutableBytes { bytes in
            let ctx = CGContext(data:bytes.baseAddress,width:32,height:48,bitsPerComponent:8,bytesPerRow:32,
                                space:CGColorSpaceCreateDeviceGray(),bitmapInfo:0)
            ctx?.draw(cg,in:rect)
        }
        func measure(_ range: Range<Int>) -> (Double,Double) {
            let a = pixels[range.lowerBound*32..<range.upperBound*32].map { Double($0)/255 }
            let mean = a.reduce(0,+) / Double(a.count)
            return (mean,a.reduce(0) { $0 + abs($1-mean) } / Double(a.count))
        }
        let top = measure(4..<11), bottom = measure(36..<43)
        return Light(top:top.0,bottom:bottom.0,topNoise:top.1,bottomNoise:bottom.1)
    }

    /// Use a fixed crop. Framing is chosen once and never animates on a still.
    private static func crop(_ item: LayoutShot, ratio: Double) -> JSONValue {
        let aspect = item.aspect
        let width = min(1,ratio/aspect), height = min(1,aspect/ratio)
        var x = (1-width)/2, y = (1-height)*0.37
        if (width < 0.96 || height < 0.96), let original = item.thumbnail(288) {
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            let scale = min(1, 320/max(original.size.width,original.size.height))
            let size = CGSize(width:original.size.width*scale,height:original.size.height*scale)
            let frame = UIGraphicsImageRenderer(size:size,format:format).image { _ in
                original.draw(in:CGRect(origin:.zero,size:size))
            }
            if let cg = frame.cgImage {
                let faces = VNDetectFaceRectanglesRequest()
                try? VNImageRequestHandler(cgImage:cg).perform([faces])
                let boxes = (faces.results ?? []).map(\.boundingBox)
                let largest = boxes.map(\.width).max() ?? 0
                let area = boxes.filter { $0.width > max(0.035,largest*0.48) }.reduce(CGRect.null) { $0.union($1) }
                if !area.isNull {
                    x = min(1-width,max(0,area.midX-width/2))
                    let forehead = 1-area.maxY
                    y = min(1-height,max(0,forehead-max(height*0.09,area.height*0.36)))
                }
            }
        }
        return .object(["x":.number(x),"y":.number(y),"width":.number(width),"height":.number(height)])
    }

    // Run after import: a multi-shot event can shrink to a single still
    // when an original is offline. Keep that memory in the month montage,
    // never under another event's title. Reindex the media and trim peaks
    // together so the editor and future chat edits resolve the same sources.
    static func batchStills(_ input: [Scene], media: inout [Int:MediaAsset],
                            peaks: inout [Int:Double], foldSingles: Bool = true) -> [Scene] {
        var source = [String:Int]()
        var index = 0
        var scenes = input.compactMap { scene -> Scene? in
            let visible = scene.items.filter { item in
                defer { index += 1 }
                guard media[index] != nil else { return false }
                source[item.key] = index
                return true
            }
            guard !visible.isEmpty else { return nil }
            return Scene(month:scene.month,quick:scene.quick,items:visible,title:scene.title,link:scene.link,
                         sport:scene.sport,intro:scene.intro,layout:scene.layout,context:scene.context,
                         privateOccasion:scene.privateOccasion)
        }
        guard source.count == media.count else { return input }
        let calendar = Calendar(identifier:.gregorian)
        // An incomplete reel cannot play. Return its frames to their months,
        // including a month whose only remaining shot is in the opener.
        if let reel = scenes.first, reel.intro {
            let covered = Set(scenes.dropFirst().map(\.month))
            var kept = reel.items.filter { covered.contains(calendar.component(.month,from:$0.date)) }
            if kept.count < 4 { kept = [] }
            let keys = Set(kept.map(\.key))
            scenes.removeFirst()
            if !kept.isEmpty { scenes.insert(Scene(month:0,quick:true,items:kept,intro:true),at:0) }
            for shot in reel.items where !keys.contains(shot.key) {
                let month = calendar.component(.month,from:shot.date)
                let at = scenes.firstIndex { $0.month >= month } ?? scenes.endIndex
                scenes.insert(Scene(month:month,quick:true,items:[shot]),at:at)
            }
        }
        var folded = Set<Int>()
        for month in Set(scenes.filter { !$0.intro }.map(\.month)) {
            let group = scenes.indices.filter { !scenes[$0].intro && scenes[$0].month == month }
            let montages = group.filter { scenes[$0].quick && scenes[$0].title == nil && scenes[$0].layout == nil }
            guard let first = montages.first else { continue }
            let hasFeature = group.contains { !scenes[$0].quick }
            guard !hasFeature || montages.count > 1 else { continue }
            let items = montages.flatMap { scenes[$0].items }.sorted { $0.date < $1.date }
            scenes[first] = Scene(month:month,quick:hasFeature,items:items,context:items)
            folded.formUnion(montages.dropFirst())
        }
        let monthsToFold = foldSingles ? Set(scenes.filter { !$0.intro }.map(\.month)) : []
        for month in monthsToFold {
            let group = scenes.indices.filter { !folded.contains($0) && !scenes[$0].intro && scenes[$0].month == month }
            let plain = group.filter { i in
                let scene = scenes[i]
                return scene.title == nil && !scene.privateOccasion && scene.layout == nil &&
                    scene.items.allSatisfy { !$0.video }
            }
            let singles = plain.filter { scenes[$0].items.count == 1 }
            guard let first = singles.first else { continue }
            let transition = group.first { scenes[$0].quick && scenes[$0].title == nil }
            // A month opener with just one image is itself a solo hold.
            // Use a small untitled group if there is no montage to join.
            let needsGroup = transition.map { singles.contains($0) } ?? true
            let companion = needsGroup ? plain.first {
                !scenes[$0].quick && (2...5).contains(scenes[$0].items.count)
            } : nil
            let anchor = companion ?? transition ?? first
            let additions = singles.filter { $0 != anchor }
            guard !additions.isEmpty else { continue }
            let photos = scenes[anchor].items + additions.flatMap { scenes[$0].items }
            let hasFeature = group.contains { !scenes[$0].quick && !singles.contains($0) }
            scenes[anchor] = Scene(month:month,quick:anchor == transition && hasFeature,
                items:photos.sorted { $0.date < $1.date },context:photos)
            folded.formUnion(additions)
        }
        let result = scenes.indices.filter { !folded.contains($0) }.map { scenes[$0] }
        var assets = [Int:MediaAsset](), times = [Int:Double]()
        for (new,item) in result.flatMap(\.items).enumerated() {
            guard let old = source[item.key], let asset = media[old] else { return input }
            assets[new] = asset
            times[new] = peaks[old]
        }
        media = assets
        peaks = times
        return result
    }

    static func timeline(year: Int, scenes: [Scene], media: [Int: MediaAsset], peaks: [Int: Double], middle: Bool = false) -> EditorDocument {
        let layout = scenes.map { scene in
            let shots = scene.items.map { item in
                LayoutShot(aspect: item.aspect, video: item.video, signals: item.signals) { [asset = item.asset] edge in
                    image(asset, edge: edge)
                }
            }
            return LayoutScene(month: scene.month, quick: scene.quick, items: shots, title: scene.title,
                               sport: scene.sport, intro: scene.intro, layout: scene.layout)
        }
        return layoutTimeline(year: year, scenes: layout, media: media, peaks: peaks, middle: middle)
    }

    static func layoutTimeline(year: Int, scenes: [LayoutScene], media: [Int: MediaAsset],
                               peaks: [Int: Double], middle: Bool = false) -> EditorDocument {
        var doc = EditorDocument()
        var cursor = 0.0, index = 0
        var seen = Set<Int>()
        var calendar = Calendar(identifier:.gregorian)
        calendar.locale = .current
        let count = scenes.filter { !$0.quick }.count
        let active = scenes.map { scene in
            defer { index += scene.items.count }
            return scene.items.indices.map { index + $0 }.filter { media[$0] != nil }
        }
        index = 0
        let fullMonths = Set(zip(scenes, active).compactMap { scene, ids in
            !scene.quick && !ids.isEmpty ? scene.month : nil
        })
        let hasIntro = scenes.first?.intro == true && (active.first?.count ?? 0) >= 4
        func transitionFrames(_ n: Int) -> Int {
            n < 6 ? max(28, n * 6 + 2) : 4 * (n - 1) + 13
        }
        let transitions = zip(scenes,active).reduce(0) { frames, pair in
            let (scene, ids) = pair
            return frames + (scene.quick && !scene.intro && !ids.isEmpty && fullMonths.contains(scene.month)
                ? transitionFrames(ids.count) : 0)
        }
        let available = (count >= 18 && scenes.contains(where: { $0.items.count >= 5 }) ? 49 : 57) * 30 - transitions - (hasIntro ? 75 : 0)
        let budget = min(105, max(18, available / max(1,count)))
        func type(_ copy: String, _ start: Double, _ end: Double, role: String, x: Double = 0.5, y: Double,
                  size: Double, sans: Bool, paper: Bool, left: Bool = false, dark: Bool = false,
                  entrance: String = "silkReveal", width: Double = 0.86) {
            guard end - start >= 0.24 else { return }
            let yearMark = role == "year"
            let ink = paper || dark ? "#191A17" : "#FFFCF5"
            let speed = yearMark ? 1.05 : (role == "month" ? 1.55 : 1.14)
            var style: [String:JSONValue] = [
                "x_frac":.number(x), "y_frac":.number(y), "size_px":.number(size),
                "position":.string("custom"), "font_family":.string(sans ? "Geist" : "Instrument Serif Italic"),
                "letter_spacing":.number(sans ? -0.033 : -0.009), "line_spacing":.number(0.94),
                "max_width_frac":.number(width), "alignment":.string(left ? "left" : "center"),
                "wrap_lines":.bool(false), "color":.string(ink), "shadow_enabled":.bool(!paper),
                "animation_phases":.object(["entrance":.string(entrance),"exit":.string(yearMark ? "none" : "fade"),
                    "loop":.string("none"),"speed":.number(speed)]), "recap_role":.string(role)
            ]
            if !paper {
                style["shadow_color"] = .string(dark ? "#FFFFFF" : "#080807")
                style["shadow_opacity"] = .number(dark ? 0.25 : 0.48)
                style["shadow_blur"] = .number(7)
                style["shadow_offset_y"] = .number(1.5)
            }
            let id = (yearMark ? "year-half-" : "") + UUID().uuidString
            doc.textElements.append(EditorTextElement(id:id,text:copy,startS:start,endS:end,raw:style))
        }
        func slot(_ i: Int, _ length: Double) -> EditorTimelineSlot {
            makeSlot(asset:media[i]!,index:i,length:length,peak:peaks[i] ?? 0)
        }
        // The compositor starts from cover. Scale back to contain, using the
        // actual panel geometry, for both movie frames and still images.
        func fit(_ cut: inout EditorTimelineSlot, item: LayoutShot, ratio: Double, scale: Double = 1) {
            let contain = min(item.aspect / ratio, ratio / item.aspect)
            cut.raw["media_transform"] = .object(["scale":.number(scale * contain)])
        }
        func solo(_ i: Int, duration: Double, item: LayoutShot) -> EditorTimelineSlot {
            var cut = slot(i,duration)
            if !item.video {
                let id = UUID().uuidString
                doc.splitScreenSections.append(EditorSplitScreenSection(id:id,durationS:cut.durationS ?? duration,
                    panelCount:3,backgroundColor:"#FFFFFF",presentation:.singlePrint))
                cut.raw["media_transform"] = .object(["scale":.number(1)])
                cut.setSplitMembership(sectionID:id,panelIndex:1,offset:0)
            } else if item.wide {
                let id = UUID().uuidString
                let middle = 1080 / (1920 * item.aspect)
                let margin = (1-middle)/2
                doc.splitScreenSections.append(EditorSplitScreenSection(id:id,durationS:cut.durationS ?? duration,
                    panelCount:3,panelWeights:[margin,middle,margin],backgroundColor:"#FFFFFF"))
                fit(&cut,item:item,ratio:item.aspect)
                cut.setSplitMembership(sectionID:id,panelIndex:1,offset:0)
            }
            return cut
        }
        // Every scene keeps one time budget and title, even when several
        // exposures share the screen or the material needs individual cuts.
        struct Beat {
            let scene: LayoutScene
            let ids: [Int]
            let base: Int
            let frames: Int
            var prints: SplitScreenPresentation? = nil
        }
        func beats(_ scene: LayoutScene, ids: [Int], base: Int) -> [Beat] {
            let whole = Beat(scene:scene, ids:ids, base:base, frames:budget)
            guard !scene.quick, ids.count <= 4 else { return [whole] }
            guard ids.count > 1 else { return [whole] }
            // Decide before splitting portrait movies into separate beats.
            // Leave requested layouts and edits with a centered video intact.
            if ids.count == 4 && !middle && scene.layout == nil &&
                ids.filter({ media[$0]?.duration != nil }).count <= 2 {
                var group = whole
                group.prints = .photoCascade
                return [group]
            }
            func portraitVideo(_ i: Int) -> Bool {
                media[i]?.duration != nil && scene.items[i-base].aspect < 1
            }
            // Keep a wide frame and its two upright companions in a single
            // split. All-upright groups use the borderless grid. Mixed rows
            // must never flatten a portrait movie into a horizontal strip.
            let wide = ids.filter { scene.items[$0-base].wide }
            if !middle, scene.layout == nil, (2...3).contains(ids.count) {
                if wide.isEmpty || (ids.count == 3 && wide.count == 1 && ids.contains(where:portraitVideo)) {
                    var group = whole
                    group.prints = .photoGrid
                    return [group]
                }
                if ids.count == 3 && wide.count == 1 { return [whole] }
            }
            guard ids.contains(where:portraitVideo),
                  scene.layout != nil || ids.contains(where:{ scene.items[$0-base].wide }) else { return [whole] }
            var order = ids
            if middle, ids.count == 3, let movie = ids.first(where:portraitVideo),
               ids.filter({ media[$0]?.duration != nil }).count == 1 {
                order.removeAll { $0 == movie }
                order.insert(movie,at:1)
            }
            // Keep adjacent wide shots together. Never move a shot across a
            // video unless the creator explicitly requested the middle cut.
            var rows = [[Int]]()
            for i in order {
                if let last = rows.last?.last, !portraitVideo(i), !portraitVideo(last) {
                    rows[rows.count-1].append(i)
                } else {
                    rows.append([i])
                }
            }
            let weights = rows.map { row in
                row.count > 1 || media[row[0]]?.duration != nil ? 2 : 1
            }
            let total = weights.reduce(0,+)
            var elapsed = 0
            var frames = [Int]()
            for weight in weights {
                let start = budget * elapsed / total
                elapsed += weight
                frames.append(budget * elapsed / total - start)
            }
            // Prefer a beat after the opening month, with enough time to read.
            let titleIndex = rows.indices.max { a,b in
                func space(_ i: Int) -> Double {
                    let duration = min(Double(frames[i])/30, rows[i].count == 1 ? media[rows[i][0]]?.duration ?? .infinity : .infinity)
                    return duration - (i == 0 && !seen.contains(scene.month) ? 0.84 : 0)
                }
                return space(a) < space(b)
            }
            return rows.indices.map { i in
                var part = scene
                part.layout = nil
                if i != titleIndex { part.title = nil }
                return Beat(scene:part,ids:rows[i],base:base,frames:frames[i])
            }
        }
        // One short edit slot per arrival. Stills persist in the compositor,
        // with two independent movie lanes available beneath the next print.
        func cascade(_ ids: [Int], frames: Int, section: String) {
            let duration = Double(frames)/30
            doc.splitScreenSections.append(EditorSplitScreenSection(id:section,durationS:duration,
                panelCount:3,backgroundColor:"#FAF8F3",presentation:.photoCascade))
            let interval = min(5,max(3,(frames-10)/max(1,ids.count-1)))
            var lanes = [0,2]
            for (n,i) in ids.enumerated() {
                let offset = Double(n * interval)/30
                let movie = media[i]?.duration != nil
                let lane = movie && !lanes.isEmpty ? lanes.removeFirst() : 1
                // Subtract on the frame clock. A three-frame cut must never
                // round below the editor's 0.1 second minimum.
                let length = lane == 1 && n+1 < ids.count ? interval : frames - n * interval
                var cut = slot(i,Double(length)/30)
                cut.raw["media_transform"] = .object(["scale":.number(1)])
                cut.setSplitMembership(sectionID:section,panelIndex:lane,offset:offset)
                doc.clips.append(cut)
            }
            cursor += duration
        }
        func append(_ beat: Beat) {
            let (scene, ids, index) = (beat.scene, beat.ids, beat.base)
            let begin = cursor
            let section = UUID().uuidString
            if scene.quick {
                guard scene.intro ? hasIntro : fullMonths.contains(scene.month) else { return }
                if scene.intro {
                    // Each photo is a real timeline slot. The two edge views
                    // are derived from neighbours, so edits stay in sync.
                    let duration = 75.0/30
                    let ticks = [0,8,12,16,20,24,28,32,36,40,45,51]
                    let starts = ids.indices.map { ticks[$0 * (ticks.count-1) / max(1,ids.count-1)] } + [75]
                    doc.splitScreenSections.append(EditorSplitScreenSection(id:section,durationS:duration,panelCount:3,
                        panelWeights:[0.45,0.1,0.45],backgroundColor:"#FFFFFF",presentation:.yearReel))
                    for (n,i) in ids.enumerated() {
                        var cut = slot(i,Double(starts[n+1]-starts[n])/30)
                        cut.raw["recap_role"] = .string("opening")
                        cut.setSplitMembership(sectionID:section,panelIndex:1,offset:Double(starts[n])/30)
                        doc.clips.append(cut)
                    }
                    cursor = begin + duration
                    let reveal = begin + 46.0/30
                    type(String(year).prefix(2).description,reveal,cursor,role:"year",x:0.195,y:0.50,
                         size:218,sans:true,paper:true,entrance:"none",width:0.275)
                    type(String(year).suffix(2).description,reveal,cursor,role:"year",x:0.805,y:0.50,
                         size:218,sans:true,paper:true,entrance:"none",width:0.275)
                    return
                }
                seen.insert(scene.month)
                let total = transitionFrames(ids.count)
                if ids.count >= 6 {
                    cascade(ids,frames:total,section:section)
                    type(calendar.standaloneMonthSymbols[scene.month-1],begin,cursor,role:"month",y:0.902,
                         size:100,sans:false,paper:true)
                    return
                }
                let step = total / ids.count
                let middle = 0.46, top = 0.47 - middle / 2
                let duration = Double(total)/30
                doc.splitScreenSections.append(EditorSplitScreenSection(id:section,durationS:duration,panelCount:3,
                    panelWeights:[top,middle,1-top-middle],backgroundColor:"#FFFFFF"))
                for (n,i) in ids.enumerated() {
                    let frames = n == ids.count-1 ? total-step*n : step
                    var cut = slot(i,Double(frames)/30)
                    let item = scene.items[i-index]
                    if item.wide {
                        fit(&cut,item:item,ratio:1080/(middle*1920),scale:0.775)
                    } else {
                        cut.raw["source_crop"] = autoreleasepool { crop(item,ratio:0.94) }
                        cut.raw["media_transform"] = .object(["scale":.number(0.775)])
                    }
                    cut.setSplitMembership(sectionID:section,panelIndex:1,offset:Double(step*n)/30)
                    doc.clips.append(cut)
                }
                cursor = begin + duration
                type(calendar.standaloneMonthSymbols[scene.month-1],begin,cursor,role:"month",y:0.768,
                     size:109,sans:false,paper:true)
                return
            }
            let first = seen.insert(scene.month).inserted
            if ids.count > 4 || beat.prints == .photoCascade {
                cascade(ids,frames:max(beat.frames,3 * (ids.count-1)+10),section:section)
                let start = first && scene.title != nil ? min(begin+0.64,begin+(cursor-begin)*0.40) : begin
                if first {
                    type(calendar.standaloneMonthSymbols[scene.month-1],begin,scene.title == nil ? cursor : start,
                         role:"month",y:0.902,size:90,sans:false,paper:true)
                }
                if let title = scene.title {
                    let line = title.replacingOccurrences(of:"\n",with:" ")
                    let size = min(scene.sport ? 66.0 : 80.0, 1510 / Double(max(1,line.count)))
                    type(line,start,cursor,role:"event",y:0.902,size:size,sans:scene.sport,paper:true)
                }
                return
            }
            var row = ids
            let span = Double(beat.frames)/30
            if row.count == 4 {
                let i = row.removeFirst()
                let lead = solo(i,duration:0.4,item:scene.items[i-index])
                doc.clips.append(lead)
                cursor += lead.durationS ?? 0.4
            }
            let videos = row.filter { media[$0]?.duration != nil }
            let centerVideo = middle && row.count == 3 && videos.count == 1
            if centerVideo {
                row.removeAll { $0 == videos[0] }
                row.insert(videos[0],at:1)
            }
            let panelStart = cursor
            var room = span - (cursor-begin)
            let wides = row.filter { scene.items[$0-index].wide }
            let upright = row.filter { !scene.items[$0-index].wide }
            var presentation: SplitScreenPresentation?
            let referenceLayout = scene.items.count == ids.count ? scene.layout : nil
            let prints = beat.prints != nil
            if let style = beat.prints {
                presentation = style
            } else if centerVideo {
                presentation = nil
            } else if row.count == 3, let layout = referenceLayout, wides.count == 1, layout.hasPrefix("pair") {
                presentation = SplitScreenPresentation(rawValue:layout)
            } else if row.count == 3 && upright.count == 2 {
                presentation = row.first == wides.first ? .pairBelow : .pairAbove
                row = presentation == .pairBelow ? wides + upright : upright + wides
            }
            let stack = row.count > 1 && (prints || !wides.isEmpty || referenceLayout == "stack")
            if stack {
                // Keep every panel playing until the cut. A short source enters
                // later. If all are short, shorten the section instead of zooming.
                let longest = row.map { media[$0]?.duration ?? room }.max() ?? room
                room = min(room,longest)
            }
            let seam = stack && !prints && row.count == 2 && scene.title != nil
            let pairBand = stack && !prints && presentation != nil && scene.title != nil
            let tripleBand = stack && presentation == nil && row.count == 3 && scene.title != nil
            let gutter = seam ? 0.0 : (pairBand ? 0.085 : (tripleBand ? 0.064 : 0.004))
            var titleY: Double?
            var monthY: Double?
            if prints {
                // Use one clock for the entire group. New cards appear over
                // live footage. The next event never inherits a frozen tail.
                let ratios = row.map { scene.items[$0-index].aspect }
                let offsets = Array(repeating:SplitScreenPanelOffset(x:0,y:0),count:row.count)
                doc.splitScreenSections.append(EditorSplitScreenSection(id:section,durationS:room,
                    panelCount:row.count,panelWeights:ratios,backgroundColor:"#FFFFFF",
                    presentation:beat.prints,panelOffsets:offsets))
                let lead = row.firstIndex { (media[$0]?.duration ?? room) >= room } ?? 0
                for (n,i) in row.enumerated() {
                    let step = n == lead ? 0 : n < lead ? n+1 : n
                    let deal = min(room * (row.count == 2 ? 0.39 : 0.30), 0.68) * Double(step)
                    let offset = max(deal,room - (media[i]?.duration ?? room))
                    var cut = slot(i,room-offset)
                    fit(&cut,item:scene.items[i-index],ratio:min(2.4,max(0.42,ratios[n])))
                    cut.setSplitMembership(sectionID:section,panelIndex:n,offset:offset)
                    doc.clips.append(cut)
                }
                cursor = panelStart + room
                titleY = beat.prints == .photoGrid && row.count == 2 ? 0.17 : 0.065
            } else if stack {
                let sizes = row.map { i in
                    let item = scene.items[i-index]
                    // Allocate the height required at a common width. Independent
                    // contain scales would otherwise leave a ragged outside edge.
                    return 1.0 / item.aspect
                }
                let sum = sizes.reduce(0,+)
                let weights = seam ? [sizes[0]/sum*0.90,0.10,sizes[1]/sum*0.90] : sizes
                if seam {
                    titleY = weights[0] + 0.05
                } else if pairBand {
                    let top = presentation == .pairAbove ? 0.535 : 0.465
                    titleY = top * (1-gutter) + gutter/2
                } else if tripleBand {
                    let gaps = NativeSplitPanelLayout.dividerYs(weights:weights,gutter:gutter)
                    monthY = gaps.first
                    titleY = gaps.last
                }
                doc.splitScreenSections.append(EditorSplitScreenSection(id:section,durationS:room,
                    panelCount:weights.count,panelWeights:weights,gutter:gutter,
                    backgroundColor:"#FFFFFF",presentation:presentation))
                let firstLong = row.firstIndex { (media[$0]?.duration ?? room) >= room } ?? 0
                for (n,i) in row.enumerated() {
                    let stagger = n == firstLong ? 0 : min(Double(n+1)*0.26,room*0.36)
                    let offset = max(stagger,room-(media[i]?.duration ?? room))
                    var cut = slot(i,room-offset)
                    let item = scene.items[i-index]
                    let ratio: Double
                    if let presentation {
                        let pair = presentation == .pairAbove ? n != 2 : n != 0
                        let available = 1920.0 * (1-gutter)
                        ratio = pair ? ((1080 - min(1920*gutter,7.68))/2)/(available*0.535) : 1080/(available*0.465)
                    } else {
                        let usable = 1 - gutter * Double(weights.count-1)
                        let fraction = usable * weights[seam ? n*2 : n] / weights.reduce(0,+)
                        ratio = 1080.0/(1920*fraction)
                    }
                    if presentation == nil || item.wide || media[i]?.duration != nil {
                        fit(&cut,item:item,ratio:ratio)
                    } else if media[i]?.duration == nil {
                        cut.raw["source_crop"] = autoreleasepool { crop(item,ratio:ratio) }
                    }
                    cut.setSplitMembership(sectionID:section,panelIndex:seam ? n*2 : n,offset:offset)
                    doc.clips.append(cut)
                }
                cursor = panelStart + room
            } else {
                let weights = row.map { i in media[i]?.duration == nil ? 0.8 : 1.35 }
                let total = weights.reduce(0,+)
                for (n,i) in row.enumerated() {
                    let seconds = min(row.count == 1 ? 2.4 : 1.6, room*weights[n]/total)
                    let cut = solo(i,duration:seconds,item:scene.items[i-index])
                    doc.clips.append(cut)
                    cursor += cut.durationS ?? seconds
                }
            }
            let singleWide = row.count == 1 && !wides.isEmpty
            if !stack && row.allSatisfy({ media[$0]?.duration == nil }) {
                titleY = 0.874
                monthY = 0.067
            }
            let light = row.prefix(stack ? 1 : 3).map { i in autoreleasepool { self.light(scene.items[i-index]) } }
            let topNoise = light.reduce(0.0) { $0 + $1.topNoise }
            let bottomNoise = light.reduce(0.0) { $0 + $1.bottomNoise }
            let hints = row.map { scene.items[$0-index].signals }
            let topCost = topNoise + (hints.contains(where: \.upperFace) ? 1 : 0)
            let bottomCost = bottomNoise + (hints.contains(where: \.lowerFace) ? 1 : 0)
            let sky = topCost <= bottomCost + 0.044*Double(light.count)
            let darkInk = light.allSatisfy { sky ? $0.top > 0.64 : $0.bottom > 0.64 }
            if first {
                let name = calendar.standaloneMonthSymbols[scene.month-1]
                let month = !hasIntro && seen.count == 1 ? name+" "+String(year) : name
                let band = monthY ?? titleY
                let until = monthY != nil || scene.title == nil ? 1.58 : 0.84
                type(month,begin,min(cursor,begin+until),role:"month",
                     x:band == nil ? 0.075 : 0.5,y:band ?? (sky ? 0.158 : 0.81),
                     size:band == nil ? 92 : 76,sans:false,paper:singleWide || band != nil,
                     left:band == nil,dark:darkInk)
            }
            if let copy = scene.title {
                let title = titleY == nil ? copy : copy.replacingOccurrences(of:"\n",with:" ")
                let onPaper = titleY != nil || singleWide
                let atTop = sky && !onPaper
                let start = max(first && monthY == nil ? begin+0.72 : begin,panelStart+(stack ? 0.22 : 0.035))
                let preferred = scene.sport ? 68.0 : (title.count > 28 || tripleBand ? 72.0 : 86.0)
                // A divider has room for one line. Measure the actual lettering,
                // leaving room for shaping and the editor’s horizontal insets.
                let font = UIFont(name: scene.sport ? "Geist-SemiBold" : "InstrumentSerif-Italic", size: preferred)
                    ?? UIFont.systemFont(ofSize: preferred, weight: .semibold)
                let measured = (title as NSString).size(withAttributes: [.font: font]).width
                let size = onPaper ? min(preferred, floor(preferred * 880 / max(1, measured))) : preferred
                let left = atTop && (scene.sport || title.count < 17)
                let anchor = titleY ?? (atTop ? 0.15 : 0.812)
                type(title,start,cursor-0.045,role:"event",x:left ? 0.075 : 0.5,y:anchor,
                     size:size,sans:scene.sport,paper:onPaper,left:left,dark:darkInk,
                     entrance:scene.sport && !onPaper ? "slide" : "silkReveal",width:0.88)
            }
        }
        for (scene, ids) in zip(scenes,active) {
            defer { index += scene.items.count }
            guard !ids.isEmpty else { continue }
            for beat in beats(scene,ids:ids,base:index) { append(beat) }
        }
        return doc
    }

    static func makeSlot(asset: MediaAsset, index: Int, length: Double, peak: Double) -> EditorTimelineSlot {
        let duration = min(length, asset.duration ?? length)
        var raw: [String: JSONValue] = ["media_id": .string(asset.id), "muted": .bool(true),
                                         "source_kind": .string(asset.duration == nil ? "image" : "video")]
        if let available = asset.duration { raw["source_duration_s"] = .number(available) }
        let start = max(0, min(peak - duration / 2, (asset.duration ?? length) - duration))
        return EditorTimelineSlot(id: UUID().uuidString, clipIndex: index, inS: start, durationS: duration, raw: raw)
    }
}


// Analyze only the short local handles already prepared for the editor.
// A protected temporary audio track stays on the phone and is removed on return.
private final class RecapSoundEvidence: NSObject, SNResultsObserving {
    private let lock = NSLock()
    private var classified = false
    private var musicWindows = 0
    private var crowd = false

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let classification = result as? SNClassificationResult else { return }
        let terms = Set(classification.classifications.prefix(5).filter { $0.confidence >= 0.20 }.map(\.identifier))
        lock.withLock {
            classified = true
            if !terms.isDisjoint(with:["music","singing","musical_instrument","rock_music","electronic_music","dance_music","pop_music"]) {
                musicWindows += 1
            }
            if !terms.isDisjoint(with:["crowd","cheering","applause","clapping"]) { crowd = true }
        }
    }

    static func read(_ movie: URL) async -> (music: Bool, audience: Bool, classified: Bool) {
        do {
            let observer = RecapSoundEvidence()
            let audio = movie.deletingPathExtension().appendingPathExtension("m4a")
            guard let export = AVAssetExportSession(asset: AVURLAsset(url:movie), presetName: AVAssetExportPresetAppleM4A)
            else { return (false,false,false) }
            defer { try? FileManager.default.removeItem(at:audio) }
            try await exportRecapMedia(export, to: audio, as: .m4a)
            let analyzer = try SNAudioFileAnalyzer(url:audio)
            try analyzer.add(SNClassifySoundRequest(classifierIdentifier:.version1),withObserver:observer)
            _ = await analyzer.analyze()
            return observer.lock.withLock { (observer.musicWindows >= 2, observer.crowd, observer.classified) }
        } catch { return (false,false,false) }
    }
}

extension RecapBuilder {
    static func stageLighting(_ image: CGImage) -> Bool {
        var buffer = [UInt8](repeating:0,count:16*16*4)
        buffer.withUnsafeMutableBytes { bytes in
            let ctx = CGContext(data:bytes.baseAddress,width:16,height:16,bitsPerComponent:8,bytesPerRow:64,
                                space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)
            ctx?.draw(image,in:CGRect(x:0,y:0,width:16,height:16))
        }
        var color = 0, shadow = 0, bright = 0
        for i in stride(from:0,to:buffer.count,by:4) {
            let red = Int(buffer[i]), green = Int(buffer[i+1]), blue = Int(buffer[i+2])
            let peak = max(red,blue)
            if peak >= 95 && peak > 2 * green && min(red,blue,green) < 65 { color += 1 }
            if red+blue+green < 170 { shadow += 1 }
            if max(peak,green) > 190 { bright += 1 }
        }
        return color >= 38 && shadow >= 42 && bright >= 4
    }
}

extension RecapBuilder {
    // A session gets one vote per original. A poster and a frame decoded
    // from the same movie can improve that vote, never corroborate it.
    private struct OccasionVote: Sendable {
        let kind: RecapStory.Occasion
        let score: Double
        let margin: Double
        let ritual: Double
        let matchView: Bool
        let time: Double?
        var strength: Double { margin + 0.25 * (score - 25) }
    }

    private static func occasionVote(_ photo: UIImage, model: MLModel, time: Double? = nil) -> OccasionVote? {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        let side: CGFloat = 224
        let size = CGSize(width: side, height: side)
        let scale = min(side / photo.size.width, side / photo.size.height)
        let w = photo.size.width * scale, h = photo.size.height * scale
        let upright = UIGraphicsImageRenderer(size:size, format:format).image { context in
            UIColor(white:0.46,alpha:1).setFill()
            context.fill(CGRect(origin:.zero,size:size))
            photo.draw(in:CGRect(x:(side-w)/2,y:(side-h)/2,width:w,height:h))
        }
        guard let cg = upright.cgImage,
              let input = try? MLFeatureValue(cgImage:cg,pixelsWide:224,pixelsHigh:224,
                    pixelFormatType:kCVPixelFormatType_32BGRA,options:nil),
              let provider = try? MLDictionaryFeatureProvider(dictionary:["image":input]),
              let output = try? model.prediction(from:provider).featureValue(for:"scores")?.multiArrayValue,
              output.count == 25 else { return nil }
        let scores = (0..<25).map { output[$0].doubleValue }
        let best = scores[0] > scores[1] ? 0 : 1
        let other = (0..<20).filter { $0 != best }.map { scores[$0] }.max() ?? 100
        // A portrait of a couple in formal clothing is not enough to distinguish
        // a wedding from an engagement. Compare ceremony or reception activity
        // against staged portraits, ordinary parties and unrelated dancing.
        let ritual = max(scores[20],scores[21]) - max(scores[22],scores[23],scores[24])
        let rival = (0..<20).filter { $0 != 7 }.map { scores[$0] }.max() ?? 100
        let matchView = scores[7] >= 24 && scores[7] > rival + 0.5
        return OccasionVote(kind:best == 0 ? .wedding : .graduation,score:scores[best],
                            margin:scores[best] - other,ritual:ritual,matchView:matchView,time:time)
    }

    private static func interiorFrame(_ item: Moment, at offset: Double) async -> CGImage? {
        let opts = PHVideoRequestOptions()
        opts.isNetworkAccessAllowed = false
        opts.deliveryMode = .fastFormat
        let source: VideoSource = await withCheckedContinuation { continuation in
            PHImageManager.default().requestAVAsset(forVideo:item.asset,options:opts) { asset,_,_ in
                continuation.resume(returning:VideoSource(asset:asset))
            }
        }
        guard let asset = source.asset else { return nil }
        let generator = AVAssetImageGenerator(asset:asset)
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width:384,height:384)
        generator.requestedTimeToleranceBefore = CMTime(seconds:0.5,preferredTimescale:600)
        generator.requestedTimeToleranceAfter = generator.requestedTimeToleranceBefore
        return try? await generator.image(at:CMTime(seconds:offset,preferredTimescale:600)).image
    }

    // A single consumer performs inference serially once the loader finishes.
    private struct LoadedOccasions: @unchecked Sendable {
        let model: MLModel
        let elapsed: Double
    }

    private static func loadOccasionModel(enabled: Bool) async -> LoadedOccasions? {
        guard enabled, let url = Bundle.main.url(forResource:"Occasions",withExtension:"mlmodelc") else { return nil }
        let start = ProcessInfo.processInfo.systemUptime
        let config = MLModelConfiguration()
        // Avoid the first-launch Neural Engine specialization stall for
        // this transformer while Vision is already using the Neural Engine.
        config.computeUnits = .cpuAndGPU
        config.allowLowPrecisionAccumulationOnGPU = true
        guard let model = try? await MLModel.load(contentsOf:url,configuration:config) else { return nil }
        // Core ML can defer first-prediction work until it sees a buffer.
        // Pay that cost alongside the gallery scan, outside the review window.
        if !Task.isCancelled {
            let placeholder = UIGraphicsImageRenderer(size:CGSize(width:8,height:8)).image { ctx in
                UIColor.gray.setFill()
                ctx.fill(CGRect(x:0,y:0,width:8,height:8))
            }
            _ = occasionVote(placeholder,model:model)
        }
        return LoadedOccasions(model:model, elapsed:ProcessInfo.processInfo.systemUptime - start)
    }

    private static func reviewOccasions(_ items: inout [Moment], calendar: Calendar, model: MLModel, deadline: Double,
                                        auditID: UUID?) async throws -> [String:Double] {
        let began = ProcessInfo.processInfo.systemUptime
        var stats = ["secondPassImages":0.0, "secondPassFrames":0.0,
                     "secondPassGroups":0.0, "confirmedGroups":0.0]
        let stop = min(deadline,began + 5.5)
        func now() -> Double { ProcessInfo.processInfo.systemUptime }
        let candidates = RecapStory.gatherings(items, calendar:calendar)
        guard !candidates.isEmpty, now() < stop else { return stats }
        let indices = Dictionary(uniqueKeysWithValues:items.indices.map { (items[$0].key,$0) })
        var votes = [String:OccasionVote]()
        var rituals = [String:Double]()
        var matchViews = Set<String>()
        func register(_ vote: OccasionVote, for key: String) {
            if vote.matchView { matchViews.insert(key) }
            if vote.kind == .wedding && vote.score >= 23 && vote.margin > 0 {
                rituals[key] = max(rituals[key] ?? -100,vote.ritual)
            }
            if vote.strength > (votes[key]?.strength ?? -100) { votes[key] = vote }
        }
        var visited = Set<String>()
        // Round-robin through the groups, spreading a small sample over
        // each timeline before revisiting promising sessions in more depth.
        let pools = candidates.map { group -> [Moment] in
            let n = min(group.count,12)
            return (0..<n).map { group[(2 * $0 + 1) * group.count / (2 * n)] }
        }
        func inspect(_ item: Moment) {
            guard visited.insert(item.key).inserted else { return }
            autoreleasepool {
                guard let photo = image(item.asset,edge:256),
                      let vote = occasionVote(photo,model:model) else { return }
                register(vote,for:item.key)
                stats["secondPassImages",default:0] += 1
            }
        }
        // A ceremony held in a sports venue can look like a match from
        // the first frame. Check several different angles in those groups
        // before giving other sessions their second sample.
        let posterDeadline = began + 0.50 * (stop-began)
        let ambiguous = pools.indices.filter { i in
            let event = candidates[i]
            return event.contains { !$0.signals.kinds.isDisjoint(with:RecapStory.arena) } &&
                event.filter { $0.signals.faces >= 2 }.count >= 2
        }
        for offset in [0,5,2,8,3,10,1,6] {
            for i in ambiguous where offset < pools[i].count && now() < began + 1.45 {
                inspect(pools[i][offset])
            }
        }
        for offset in [0,5,2,8,3,10,1,6,4,9,7,11] {
            try Task.checkCancellation()
            for group in pools where offset < group.count && now() < posterDeadline { inspect(group[offset]) }
        }
        func promising(_ group: [Moment]) -> Double {
            let sorted = group.compactMap { votes[$0.key]?.strength }.sorted(by:>)
            return (sorted.first ?? -100) + 0.5 * (sorted.dropFirst().first ?? -10)
        }
        let ordered = candidates.sorted { promising($0) > promising($1) }
        // Confirm the strongest events before spending time seeking into
        // videos. A slow seek for one party must not starve the next one.
        // A single very strong cap-and-gown view is a reason to inspect
        // the entire group, never a reason to label it on its own. Sample
        // from the far end too so a burst cannot monopolize the review.
        let ceremonies = ordered.filter { group in
            group.contains { item in
                guard let vote = votes[item.key] else { return false }
                return vote.kind == .graduation && vote.margin >= 3 && vote.score >= 26
            }
        }
        for group in ceremonies.prefix(2) {
            for item in group.reversed().prefix(30) where now() < stop - 0.9 { inspect(item) }
        }
        for offset in 0..<14 {
            for group in ordered.prefix(4) where offset < group.count && now() < stop - 0.8 {
                inspect(group[offset])
            }
        }
        for group in ordered.prefix(12) where now() < stop {
            try Task.checkCancellation()
            // Check alternate views of likely milestones before seeking
            // through movies. A single burst cannot establish an occasion.
            for item in group.prefix(32) where now() < stop - 0.8 { inspect(item) }
            for item in group.filter({ $0.video && $0.asset.duration > 1.5 }).prefix(2) where now() < stop {
                let offset = item.asset.duration * 0.52
                guard let frame = await interiorFrame(item,at:offset) else { continue }
                let vote = autoreleasepool { occasionVote(UIImage(cgImage:frame),model:model,time:offset) }
                stats["secondPassFrames",default:0] += 1
                if let vote { register(vote,for:item.key) }
            }
        }
        var auditRows = [[String:String]]()
        for group in candidates {
            try Task.checkCancellation()
            let sampled = group.compactMap { m -> (Moment,OccasionVote)? in
                guard let vote = votes[m.key] else { return nil }
                return (m,vote)
            }.sorted { $0.1.strength > $1.1.strength }
            guard !sampled.isEmpty else { continue }
            stats["secondPassGroups",default:0] += 1
            var accepted = [(Moment,OccasionVote)]()
            for (item,vote) in sampled where vote.margin > 0.3 && vote.score >= 23 {
                guard !accepted.contains(where:{ prior in
                    let gap = abs(prior.0.date.timeIntervalSince(item.date))
                    let distance = (prior.0.hash ^ item.hash).nonzeroBitCount
                    // A burst can provide a second view only if it is clearly
                    // different and independently strong, never a sibling crop.
                    return distance < 9 || (gap < 2 && (distance < 20 || vote.margin < 3 ||
                        prior.1.margin < 3 || item.asset.burstIdentifier != nil))
                }) else { continue }
                accepted.append((item,vote))
            }
            let types = [RecapStory.Occasion.wedding,.graduation].filter { kind in
                let hits = accepted.filter { $0.1.kind == kind }
                return hits.count >= 2 && hits.contains { $0.1.margin >= 1.5 && $0.1.score >= 25 }
            }
            let ritualViews = accepted.filter { $0.1.kind == .wedding && (rituals[$0.0.key] ?? -100) > 0.5 }
            let label: RecapStory.Occasion? = types.count == 1
                ? (types.first == .wedding && (ritualViews.count < 2 || !ritualViews.contains { (rituals[$0.0.key] ?? 0) >= 2 }) ? .celebration : types.first) : nil
            #if DEBUG
            if auditID != nil {
                let top = sampled.prefix(6).map { _,v in v.kind.rawValue + String(format:" %.1f/%+.1f",v.score,v.margin) }
                auditRows.append(["day":String(calendar.ordinality(of:.day,in:.year,for:group[0].date) ?? 0),
                    "sampled":String(sampled.count),"top":top.joined(separator:","),
                    "kind": label?.rawValue ?? "", "ritualViews":String(ritualViews.count),
                    "ritualMargins":accepted.prefix(8).map { String(format:"%.1f", rituals[$0.0.key] ?? -100) }.joined(separator:",")])
            }
            #endif
            if types.isEmpty {
                var independent = [Moment]()
                for (item,_) in sampled where matchViews.contains(item.key) {
                    guard !independent.contains(where: { abs($0.date.timeIntervalSince(item.date)) < 5 ||
                        ($0.hash ^ item.hash).nonzeroBitCount <= 12 }) else { continue }
                    independent.append(item)
                }
                if independent.count >= 2 {
                    for item in independent.prefix(4) {
                        guard let i = indices[item.key] else { continue }
                        if !items[i].signals.analyzed {
                            guard now() < stop, let refined = autoreleasepool(invoking: {
                                refine(item,lens:nil,saved:false)
                            }) else { continue }
                            items[i] = refined
                        }
                        items[i].signals.matchView = true
                    }
                    stats["matchGroups", default:0] += 1
                }
            }
            guard let label, let kind = types.first else { continue }
            var matches = [(Int,Moment)]()
            for (candidate,hit) in accepted where hit.kind == kind {
                guard let i = indices[candidate.key] else { continue }
                var updated = candidate
                if !updated.signals.analyzed {
                    guard let refined = autoreleasepool(invoking:{ refine(candidate,lens:nil,saved:false) }) else { continue }
                    updated = refined
                }
                guard !updated.signals.distraction else { continue }
                updated.signals.occasion = label
                updated.signals.occasionStrength = hit.strength + (label == .wedding && hit.ritual > 0.5 ? 1.0 : 0.0)
                updated.signals.occasionTime = hit.time
                matches.append((i,updated))
            }
            guard matches.count >= 2 else { continue }
            for (i,updated) in matches { items[i] = updated }
            stats["confirmedGroups",default:0] += 1
        }
        #if DEBUG
        if let auditID {
            let url = URL.documentsDirectory.appending(path:auditID.uuidString + "-occasions.json")
            try? JSONEncoder().encode(auditRows).write(to:url,options:[.atomic,.completeFileProtection])
        }
        #endif
        stats["secondPassSeconds"] = now()-began
        return stats
    }
}
