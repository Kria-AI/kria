import AVFoundation
import Photos
#if targetEnvironment(simulator)
import XCTest
import UIKit
import KriaMediaEngine
@testable import Kria

@MainActor
final class YearRecapJourneyTests: XCTestCase {
    func testFirstCutKeepsTheSameMonthsWhenLocationStartsInJune() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let calendar = Calendar(identifier:.gregorian)
        let older = try await RecapBuilder.inventory(year:2026)
        let newer = try await RecapBuilder.inventory(year:2024)
        let plain = (0..<older.count).map { older.object(at:$0) }.filter { $0.location == nil && $0.mediaType == .image }
        let tagged = (0..<newer.count).map { newer.object(at:$0) }.filter { $0.location != nil }
        XCTAssertGreaterThanOrEqual(plain.count, 15)
        XCTAssertGreaterThanOrEqual(tagged.count, 21)
        var items = [RecapBuilder.Moment]()
        var hash: UInt64 = 85
        for month in 1...12 {
            for i in 0..<3 {
                let date = try XCTUnwrap(calendar.date(from:DateComponents(year:2026,month:month,day:10,hour:11,minute:i*5)))
                let asset = month < 6 ? plain[(month-1)*3+i] : tagged[(month-6)*3+i]
                hash = hash &* 6364136223846793005 &+ 1442695040888963407
                var shot = RecapBuilder.Moment(asset:asset,date:date,score:1,hash:hash)
                shot.signals.analyzed = true
                shot.signals.faces = 2
                shot.signals.kinds = ["beach"]
                items.append(shot)
            }
        }
        let plan = RecapStory.choose(items,calendar:calendar,auditID:nil)
        let cut = RecapStory.recut(plan,details:[:],sampled:[],calendar:calendar)
        XCTAssertEqual(Set(cut.filter { !$0.quick }.map(\.month)),Set(1...12))
        XCTAssertEqual(Set(cut.flatMap(\.items).map(\.key)).count,36)
        // The only feature is offline. Both local alternatives must survive with no inherited label.
        let early = Array(items.prefix(3))
        let scenes: [RecapBuilder.Scene] = [
            .init(month:1,quick:true,items:Array(early.prefix(2))),
            .init(month:1,quick:false,items:[early[2]],title:"Missing show")
        ]
        var media = [0:MediaAsset(id:early[0].key,relativePath:"0"),1:MediaAsset(id:early[1].key,relativePath:"1")]
        var peaks = [Int:Double]()
        let kept = RecapBuilder.batchStills(scenes,media:&media,peaks:&peaks)
        let document = RecapBuilder.timeline(year:2026,scenes:kept,media:media,peaks:peaks)
        XCTAssertEqual(Set(document.clips.map(\.clipIndex)),[0,1])
        XCTAssertFalse(document.textElements.contains { $0.text == "Missing show" })
    }

    func testAutomaticImportReplacesUnavailablePicksAndKeepsPrivateCounts() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let store = try RecapStore(owner:UUID().uuidString)
        defer { try? store.removeAccount() }
        let inventory = try await RecapBuilder.inventory(year:2024)
        let draft = try await RecapBuilder.$importFailure.withValue({ _, attempt in attempt == 0 }) {
            try await RecapBuilder.make(year:2024,store:store) { _ in }
        }
        let saved = try store.read(draft.id)
        let counts = try XCTUnwrap(saved.coverage)
        XCTAssertEqual(counts.count,12)
        XCTAssertEqual(counts.map(\.found).reduce(0,+),inventory.count)
        XCTAssertEqual(counts.map(\.used).reduce(0,+),saved.media.count)
        XCTAssertGreaterThan(counts.map(\.recovered).reduce(0,+),0)
        XCTAssertEqual(Set(saved.chapters?.filter { !$0.quick }.map(\.month) ?? []),[2,4,5,9])
        XCTAssertEqual(Set(saved.chapters?.flatMap(\.keys) ?? []).count,saved.media.count)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with:JSONEncoder().encode(counts)) as? [[String:Int]])
        XCTAssertTrue(json.allSatisfy { Set($0.keys) == ["found","ranked","selected","unavailable","recovered","used"] })
        let reopened = try await store.open(saved.id)
        XCTAssertTrue(reopened.document.splitScreenIsValid)
        XCTAssertEqual(Set(reopened.document.clips.map(\.clipIndex)),Set(saved.media.keys))
    }

    func testServerProposalIsScopedAndNeverForwardsGalleryData() throws {
        let context = RecapChatContext(year: 2022, draft: UUID(), revision: 192)
        let request = SubmitTurnRequest(message:"Mehr vom Konzert.",clientEventID:"a",expectedThreadRevision:3,recap:context)
        let data = try JSONEncoder().encode(request)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with:data) as? [String:Any])
        XCTAssertEqual(Set((json["recap"] as? [String:Any])?.keys.map { $0 } ?? []), ["year","draft","revision"])
        let change = RecapRequest.Change(target:"Konzert",month:5,remove:false,place:"",kind:"event")
        let proposal = RecapRequest(context:context,changes:[change],middle:true)
        XCTAssertTrue(proposal.valid)
        XCTAssertFalse(RecapRequest(context:context,changes:[],middle:false).valid)
        XCTAssertFalse(RecapRequest(context:context,changes:[.init(target:"Konzert",month:14,remove:false,place:"",kind:"event")],middle:false).valid)
        XCTAssertFalse(RecapRequest(context:context,changes:[.init(target:"",month:nil,remove:true,place:"",kind:"event")],middle:false).valid)
        XCTAssertTrue(try JSONDecoder().decode(RecapRequest.self, from: JSONEncoder().encode(proposal)).valid)
    }

    func testSelectedSourcesSurviveChatAndRevisionWithoutWidening() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized else {
            throw XCTSkip("Requires the seeded library")
        }
        let store = try RecapStore(owner: UUID().uuidString)
        defer { try? store.removeAccount() }
        let thread = UUID()
        let assets = try await RecapBuilder.inventory(year: 2024)
        XCTAssertGreaterThan(assets.count, 8)
        let keys = Set([assets.object(at: 0).localIdentifier, assets.object(at: 5).localIdentifier])
        let target = LocalRecapTarget(context: .init(year: 2024), selection: keys)
        try store.bindChat(thread, to: target)
        let saved = try XCTUnwrap(store.chatTarget(thread))
        XCTAssertEqual(saved.selection, keys)
        let message = SubmitTurnRequest(message: "My year", clientEventID: "b", expectedThreadRevision: 1, recap: saved.context)
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(message)) as? [String: Any]
        XCTAssertEqual((json?["recap"] as? [String: Int]), ["year": 2024])
        let base = try await RecapBuilder.make(year: 2024, store: store, selection: saved.selection) { _ in }
        let reopened = try store.read(base.id)
        XCTAssertEqual(reopened.selection, keys)
        XCTAssertEqual(Set(try XCTUnwrap(reopened.chapters).flatMap(\.keys)), keys)
        let plan = RecapRequest(context: .init(draft: reopened), changes: [], middle: true)
        let revision = try RecapRevision(draft: reopened, request: plan)
        let copy = try await RecapBuilder.make(year: 2024, store: store, revision: revision) { _ in }
        XCTAssertEqual(copy.selection, keys)
        XCTAssertEqual(Set(try XCTUnwrap(copy.chapters).flatMap(\.keys)), keys)
        for invalid in [Set<String>(), [UUID().uuidString], keys.union(["missing"])] {
            do {
                _ = try await RecapBuilder.make(year: 2024, store: store, selection: invalid) { _ in }
                XCTFail("A missing selection cannot fall back to the full gallery")
            } catch RecapFailure.unavailable {}
        }
    }

    func testTurkishTravelProposalAgainstIndependentPhotoLocations() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else {
            throw XCTSkip("Needs the isolated Photos fixture")
        }
        // The seed contains two visits to the same city. Only the May visit may grow.
        let store = try RecapStore(owner:UUID().uuidString)
        defer { try? store.removeAccount() }
        let base = try await RecapBuilder.make(year:2024,store:store) { _ in }
        let before = Set(try XCTUnwrap(base.chapters).flatMap(\.keys))
        let plan = RecapRequest(context:.init(draft:base),changes:[
            .init(target:"İzmir",month:5,remove:false,place:"İzmir",kind:"place"),
            .init(target:"Berlin",month:nil,remove:true,place:"Berlin",kind:"place")
        ],middle:true)
        let revision = try RecapRevision(draft:base,request:plan)
        let copy = try await RecapBuilder.make(year:2024,store:store,revision:revision) { _ in }
        let after = Set(try XCTUnwrap(copy.chapters).flatMap(\.keys))
        let added = after.subtracting(before)
        let removed = before.subtracting(after)
        XCTAssertFalse(added.isEmpty)
        XCTAssertFalse(removed.isEmpty)
        let assets = PHAsset.fetchAssets(withLocalIdentifiers:Array(before.union(after)),options:nil)
        XCTAssertEqual(assets.count,before.union(after).count)
        for i in 0..<assets.count {
            let a = assets.object(at:i)
            let location = try XCTUnwrap(a.location)
            let month = Calendar.current.component(.month,from:try XCTUnwrap(a.creationDate))
            if added.contains(a.localIdentifier) {
                XCTAssertEqual(month,5)
                XCTAssertEqual(location.coordinate.latitude,38.42,accuracy:0.005)
            }
            let inBerlin = abs(location.coordinate.latitude-52.52) < 0.005
            XCTAssertEqual(inBerlin,removed.contains(a.localIdentifier))
        }
        let editor = try await store.open(copy.id)
        await editor.prepareRecapPreview()
        let result = try await editor.exportDisplayedSourcePreview()
        defer { try? FileManager.default.removeItem(at:result.cleanupURL) }
        let exported = try await AVURLAsset(url:result.fileURL).load(.duration).seconds
        XCTAssertGreaterThanOrEqual(exported,editor.duration-0.1)
        let attachment = XCTAttachment(contentsOfFile:result.fileURL)
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testPortraitMotionSurvivesMixedSelectionAndReopen() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let library = try await RecapBuilder.inventory(year:2026)
        let assets = (0..<library.count).map { library.object(at:$0) }
        let movie = try XCTUnwrap(assets.first { $0.mediaType == .video && $0.pixelHeight > $0.pixelWidth })
        let photos = assets.filter {
            $0.mediaType == .image && $0.pixelWidth > $0.pixelHeight &&
            Calendar.current.isDate($0.creationDate!, inSameDayAs:movie.creationDate!)
        }
        XCTAssertGreaterThanOrEqual(photos.count, 2)
        let picks = [photos.first!,movie,photos.last!]
        let store = try RecapStore(owner:UUID().uuidString)
        defer { try? store.removeAccount() }
        let draft = try await RecapBuilder.make(year:2026,store:store,
            selection:Set(picks.map(\.localIdentifier)), middle:true) { _ in }
        let editor = try await store.open(draft.id)
        let clips = editor.document.clips
        XCTAssertEqual(clips.count,3)
        let portrait = try XCTUnwrap(clips.first { draft.media[$0.clipIndex]?.duration != nil })
        XCTAssertEqual(clips[1].id,portrait.id)
        XCTAssertNil(portrait.splitSectionID)
        XCTAssertNil(portrait.raw["media_transform"])
        XCTAssertNil(portrait.raw["source_crop"])
        XCTAssertTrue(editor.document.splitScreenIsValid)
        for still in clips where still.id != portrait.id {
            XCTAssertNotNil(still.raw["media_transform"])
            XCTAssertNil(still.raw["source_crop"])
        }
        let moments = [movie,photos.first!,photos.last!].map {
            RecapBuilder.Moment(asset:$0,date:$0.creationDate!,score:1,hash:0)
        }
        let scene = RecapBuilder.Scene(month:3,quick:false,items:moments,title:"Night market",layout:"stack")
        let sources = Dictionary(uniqueKeysWithValues: ([portrait] + clips.filter { $0.id != portrait.id })
            .enumerated().map { ($0.offset,draft.media[$0.element.clipIndex]!) })
        let remade = RecapBuilder.timeline(year:2026, scenes:[scene], media:sources, peaks:[:])
        XCTAssertEqual(remade.clips.map(\.clipIndex), [0,1,2])
        XCTAssertNil(remade.clips[0].splitSectionID)
        XCTAssertNotNil(remade.clips[1].splitSectionID)
        XCTAssertEqual(remade.clips[1].splitSectionID,remade.clips[2].splitSectionID)
        XCTAssertEqual(remade.textElements.filter { $0.text == "Night market" }.count,1)
        await editor.prepareRecapPreview()
        let result = try await editor.exportDisplayedSourcePreview()
        defer { try? FileManager.default.removeItem(at:result.cleanupURL) }
        let attachment = XCTAttachment(contentsOfFile:result.fileURL)
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testYearReelAndRequestedSavedEvent() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else { throw XCTSkip("Needs seeded photos") }
        let library = try await RecapBuilder.inventory(year:2024)
        let photos = (0..<library.count).map { library.object(at:$0) }
        let store = try RecapStore(owner:UUID().uuidString)
        defer { try? store.removeAccount() }
        let source = try await RecapBuilder.make(year:2024,store:store,
            selection:Set(photos.prefix(12).map(\.localIdentifier))) { _ in }
        let opening = Array(photos.prefix(9)).map { RecapBuilder.Moment(asset:$0,date:$0.creationDate!,score:1,hash:0) }
        let hero = photos[9...11].map { RecapBuilder.Moment(asset:$0,date:$0.creationDate!,score:1,hash:0) }
        let scenes = [RecapBuilder.Scene(month:0,quick:true,items:opening,intro:true),
                      .init(month:2,quick:false,items:hero,title:"River walk")]
        let doc = RecapBuilder.timeline(year:2024,scenes:scenes,media:source.media,peaks:[:])
        XCTAssertTrue(doc.splitScreenIsValid)
        let reel = try XCTUnwrap(doc.splitScreenSections.first)
        XCTAssertEqual(reel.presentation?.rawValue,"year_reel")
        XCTAssertEqual(reel.durationS,2.5,accuracy:0.001)
        XCTAssertEqual(doc.clips.count,12)
        XCTAssertFalse(doc.splitScreenSections.contains { $0.presentation == .cardDeck })
        let montage = RecapBuilder.timeline(year:2024, scenes:[
            .init(month:2,quick:true,items:opening),
            .init(month:2,quick:false,items:hero,title:"River walk")],media:source.media,peaks:[:])
        XCTAssertTrue(montage.splitScreenIsValid)
        XCTAssertEqual(montage.splitScreenSections.first?.presentation, .photoCascade)
        XCTAssertFalse(montage.splitScreenSections.contains { $0.presentation == .cardDeck })
        XCTAssertEqual(montage.clips.count,12)
        var base = source
        base.snapshot = doc.encodeSnapshot()
        base.chapters = RecapChapter.capture(scenes,doc)
        base.selection = nil
        try store.write(base)
        let editor = try await store.open(base.id)
        editor.setYearReel(sectionID:reel.id,enabled:false)
        XCTAssertNil(editor.document.splitScreenSections.first?.presentation)
        editor.undo()
        XCTAssertEqual(editor.document.splitScreenSections.first?.presentation?.rawValue,"year_reel")
        let title = "Spring ceremony"
        let recovered = photos[15...17].map(\.localIdentifier)
        let group = RecapReference.Group(keys:recovered,layout:"stack")
        let profile = RecapProfile(reference:.init(groups:[group],featured:[:],opening:[],accents:[:]),
                                   names:Dictionary(uniqueKeysWithValues:recovered.map { ($0,title) }))
        let request = RecapRequest(context:.init(draft:base), changes:[
            .init(target:title,month:nil,remove:false,place:"",kind:"event")])
        let revision = try RecapRevision(draft:base,request:request)
        let items = photos.map { RecapBuilder.Moment(asset:$0,date:$0.creationDate!,score:1,hash:0) }
        let copy = try await revision.revise(items,calendar:.current,search:false,profile:profile)
        XCTAssertEqual(copy.first { $0.title == title }?.items.map(\.key), recovered)
        XCTAssertEqual(Set(copy.flatMap(\.items).map(\.key)).count,15)
        await editor.prepareRecapPreview()
        let export = try await editor.exportDisplayedSourcePreview()
        defer { try? FileManager.default.removeItem(at:export.cleanupURL) }
        let attachment = XCTAttachment(contentsOfFile:export.fileURL)
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testLonePhotoJoinsItsMonthAfterFilteringWithoutChangingEventOrSources() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let library = try await RecapBuilder.inventory(year:2026)
        let assets = (0..<library.count).map { library.object(at:$0) }
        let movie = try XCTUnwrap(assets.first { $0.mediaType == .video })
        let images = Array(assets.filter { $0.mediaType == .image }.prefix(11))
        XCTAssertEqual(images.count,11)
        let shots = (images + [movie]).enumerated().map { i,asset in
            RecapBuilder.Moment(asset:asset,date:Date(timeIntervalSince1970:Double(i)),score:1,hash:UInt64(i))
        }
        let scenes: [RecapBuilder.Scene] = [
            .init(month:4,quick:true,items:Array(shots[0...4])),
            .init(month:4,quick:false,items:[shots[11]],title:"Live music"),
            .init(month:4,quick:false,items:[shots[5],shots[6]]),
            .init(month:5,quick:false,items:Array(shots[7...10]))
        ]
        // One alternate was unavailable at import. A different month, an
        // unrelated performance or one still held on white all fail here.
        var media = Dictionary(uniqueKeysWithValues:scenes.flatMap(\.items).enumerated().compactMap { i,m -> (Int,MediaAsset)? in
            guard i != 7 else { return nil }
            return (i,MediaAsset(id:m.key,relativePath:String(i),duration:m.video ? 4 : nil))
        })
        var peaks = [5:2.5]
        let plan = RecapBuilder.batchStills(scenes,media:&media,peaks:&peaks)
        XCTAssertEqual(plan.map(\.month),[4,4,5])
        XCTAssertEqual(plan.first?.items.map(\.key),shots[0...5].map(\.key))
        XCTAssertEqual(plan.last?.items.map(\.key),shots[7...10].map(\.key))
        XCTAssertEqual(plan.flatMap(\.items).map(\.key),media.keys.sorted().compactMap { media[$0]?.id })
        XCTAssertEqual(peaks,[6:2.5])
        let doc = RecapBuilder.timeline(year:2026,scenes:plan,media:media,peaks:peaks)
        let reopened = EditorDocument(snapshot:doc.encodeSnapshot())
        XCTAssertEqual(reopened.clips.count,11)
        XCTAssertTrue(reopened.splitScreenIsValid)
        XCTAssertFalse(reopened.splitScreenSections.contains { $0.presentation == .singlePrint })
        XCTAssertEqual(reopened.textElements.filter { $0.text == "Live music" }.count,1)
        let chapter = try XCTUnwrap(RecapChapter.capture(plan,reopened).first { $0.title == "Live music" })
        XCTAssertEqual(chapter.keys,[movie.localIdentifier])
        XCTAssertEqual(chapter.indices,[6])
    }

    func testMixedPortraitGridKeepsEachPrintAtTheSameWidth() throws {
        let canvas = CGRect(x:0,y:0,width:1080,height:1920)
        for ratios in [[0.75,0.5625], [0.5625,0.75,0.8], [1.33,1.78,1.5]] {
            let split = SplitScreenSection(id:"grid",start:0,end:2,panelWeights:ratios,
                presentation:.photoGrid,panelOffsets:Array(repeating:.init(x:0,y:0),count:ratios.count))
            try split.validate()
            let frames = try ratios.indices.map { try XCTUnwrap(split.panelRect(index:$0,at:1,canvas:canvas)) }
            for (i, frame) in frames.enumerated() {
                XCTAssertTrue(canvas.contains(frame))
                XCTAssertEqual(frame.width,frames[0].width,accuracy:1)
                XCTAssertEqual(frame.width/frame.height,ratios[i],accuracy:0.001)
                XCTAssertFalse(frames.prefix(i).contains(where: { $0.intersects(frame) }))
            }
        }
    }

    func testTitleBandsUseTheActualPanelGeometry() throws {
        // Exercise both orientations on every simulator, without granting Photos access.
        func still(_ width: Int, _ height: Int) -> RecapBuilder.LayoutShot {
            let size = CGSize(width: width, height: height)
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            let image = UIGraphicsImageRenderer(size: size, format: format).image { context in
                UIColor.systemBlue.setFill()
                context.fill(CGRect(origin: .zero, size: size))
            }
            return .init(aspect: Double(width) / Double(height), video: false, signals: .init()) { _ in image }
        }
        let wide = still(320, 180)
        let portrait = still(180, 320)
        for still in [portrait,wide] {
            let doc = RecapBuilder.layoutTimeline(year:2026, scenes:[.init(month:4, quick:false, items:[still], title:"Matinée")],
                media:[0:MediaAsset(id:"still",relativePath:"test.jpg")], peaks:[:])
            XCTAssertEqual(doc.splitScreenSections.first?.presentation, .singlePrint)
            XCTAssertNil(doc.clips.first?.raw["source_crop"])
        }
        for group in [[wide, portrait, portrait], [portrait, portrait, wide], [wide, wide, wide], [wide,wide]] {
            let scene = RecapBuilder.LayoutScene(month:5,quick:false,items:group,title:"Spring Commencement")
            let media = Dictionary(uniqueKeysWithValues: group.indices.map { ($0, MediaAsset(id:String($0),relativePath:"test.jpg")) })
            let doc = RecapBuilder.layoutTimeline(year:2026, scenes:[scene], media:media, peaks:[:])
            let section = try XCTUnwrap(doc.splitScreenSections.first)
            let title = try XCTUnwrap(doc.textElements.last)
            let y = try XCTUnwrap(title.raw["y_frac"]?.numberValue)
            XCTAssertNil(title.raw["scrim"])
            XCTAssertEqual(title.raw["shadow_enabled"], .bool(false))
            let gap = section.gutter
            if let layout = section.presentation {
                let height = layout == .pairAbove ? 0.535 : 0.465
                XCTAssertEqual(y, height * (1-gap) + gap/2, accuracy:0.001)
            } else if group.count == 3 {
                let seams = NativeSplitPanelLayout.dividerYs(weights:section.panelWeights,gutter:gap)
                XCTAssertTrue(seams.contains { abs($0-y) < 0.001 })
            } else {
                XCTAssertEqual(y, 0.5, accuracy:0.001)
            }
        }
    }

    func testRecapGapKeepsDesignThroughExport() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized else { throw XCTSkip("Needs seeded photos") }
        let library = try await RecapBuilder.inventory(year: 2024)
        let photos = (0..<library.count).map { library.object(at: $0) }.filter { $0.mediaType == .image }
        let store = try RecapStore(owner: UUID().uuidString)
        defer { try? store.removeAccount() }
        var base = try await RecapBuilder.make(year: 2024, store: store,
            selection: Set(photos.prefix(12).map(\.localIdentifier))) { _ in }
        let moments = photos.prefix(12).map { RecapBuilder.Moment(asset: $0, date: $0.creationDate!, score: 1, hash: 0) }
        var doc = RecapBuilder.timeline(year: 2024, scenes: [
            .init(month: 0, quick: true, items: Array(moments.prefix(9)), intro: true),
            .init(month: 2, quick: false, items: Array(moments.suffix(3)), title: "River walk")
        ], media: base.media, peaks: [:])
        let reel = try XCTUnwrap(doc.splitScreenSections.first { $0.presentation == .yearReel })
        let asset = try XCTUnwrap(base.media[0])
        let photo = store.folder(base.id).appending(path: asset.relativePath)
        let movie = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let printID = UUID().uuidString
        doc.splitScreenSections.append(.init(id: printID, durationS: 2, panelCount: 3,
            backgroundColor: "#FFFFFF", presentation: .singlePrint))
        var still = RecapBuilder.makeSlot(asset: asset, index: 0, length: 2, peak: 0)
        still.setSplitMembership(sectionID: printID, panelIndex: 1, offset: 0)
        doc.clips.append(still)
        // Exercise a real retake and a delete/refill in each design. A
        // vacant panel must still be addressable after saving and reopening.
        var designs: [EditorSplitScreenSection] = []
        for style: SplitScreenPresentation? in [.photoGrid, .cardDeck, .pairAbove, .pairBelow, .photoCascade, .postcards, .contactSheetReveal, nil] {
            let prints = style == .photoGrid || style == .cardDeck || style == .postcards
            let section = EditorSplitScreenSection(id: UUID().uuidString, durationS: 1, panelCount: 3,
                panelWeights: [0.65, 0.7, 1.5], gutter: prints ? 0 : 0.02, backgroundColor: "#FFFFFF",
                presentation: style, revealPanel: style == .contactSheetReveal ? 0 : nil,
                panelOffsets: prints ? [.init(x: 0.01, y: 0), .init(x: 0, y: 0.02), .init(x: 0, y: 0)] : nil)
            designs.append(section)
            doc.splitScreenSections.append(section)
            for panel in 0..<3 {
                let start = panel == 1 ? 0.3 : 0.0
                var cut = RecapBuilder.makeSlot(asset: base.media[panel]!, index: panel, length: 1 - start, peak: 0)
                cut.setSplitMembership(sectionID: section.id, panelIndex: panel, offset: start)
                doc.clips.append(cut)
            }
        }
        base.snapshot = doc.encodeSnapshot()
        try store.write(base)
        var editor = try await store.open(base.id)
        let before = editor.document
        let duration = editor.duration
        func rendered(_ session: NativeEditorSession, _ name: String) async throws -> URL {
            await session.prepareRecapPreview()
            XCTAssertTrue(session.hasSourcePreview, "\(session.sourcePreviewState)")
            let export = try await session.exportDisplayedSourcePreview()
            defer { try? FileManager.default.removeItem(at: export.cleanupURL) }
            let url = store.folder(base.id).appending(path: name + ".mp4")
            try FileManager.default.copyItem(at: export.fileURL, to: url)
            let attachment = XCTAttachment(contentsOfFile: url)
            attachment.name = name + ".mp4"
            attachment.lifetime = .keepAlways
            add(attachment)
            return url
        }
        let reference = try await rendered(store.open(base.id), "Original")
        for section in designs {
            let old = try XCTUnwrap(editor.document.clips.first { $0.splitSectionID == section.id && $0.splitPanelIndex == 2 })
            let key = try XCTUnwrap(old.id)
            let label = section.presentation?.rawValue ?? "split"
            await editor.addClip(fileURL: movie, replacingSlotID: key)
            XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == section.id }, section, label)
            XCTAssertNotEqual(editor.document.clips.first { $0.id == key }?.clipIndex, old.clipIndex, label)
        }
        await editor.save()
        let replacements = try await rendered(store.open(base.id), "Replaced")
        for _ in designs { editor.undo() }
        XCTAssertEqual(editor.document, before)
        for section in designs {
            let old = try XCTUnwrap(editor.document.clips.first { $0.splitSectionID == section.id && $0.splitPanelIndex == 1 })
            let key = try XCTUnwrap(old.id)
            let label = section.presentation?.rawValue ?? "split"
            editor.removeClip(clipID: key)
            XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == section.id }, section, label)
            XCTAssertEqual(editor.document.clips.count, before.clips.count - 1, label)
            await editor.save()
            editor = try await store.open(base.id)
            let source = try XCTUnwrap(base.media[old.clipIndex])
            await editor.addSplitPanelClip(sectionID: section.id, panel: 1,
                                           fileURL: store.folder(base.id).appending(path: source.relativePath))
            XCTAssertEqual(editor.document.clips.count, before.clips.count, label)
            XCTAssertEqual(editor.document.clips.first { $0.id == editor.selection?.id }?.splitOffsetS, old.splitOffsetS, label)
            XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == section.id }, section, label)
        }
        for (section, panel, file) in [(reel.id, 0, movie), (reel.id, 2, photo), (printID, 0, movie)] {
            let prior = editor.document
            await editor.addSplitPanelClip(sectionID: section, panel: panel, fileURL: file)
            XCTAssertNil(editor.addClipError)
            XCTAssertEqual(editor.document.clips.count, prior.clips.count + 1)
            XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == section },
                           before.splitScreenSections.first { $0.id == section })
            editor.undo()
            XCTAssertEqual(editor.document, prior)
            editor.redo()
        }
        XCTAssertEqual(editor.duration, duration, accuracy: 0.001)
        XCTAssertEqual(editor.document.textElements, before.textElements)
        await editor.save()
        let reopened = try await store.open(base.id)
        XCTAssertEqual(reopened.document.splitScreenSections, before.splitScreenSections)
        XCTAssertEqual(reopened.document.textElements, before.textElements)
        let result = try await rendered(reopened, "Edited")
        // Decode the actual H.264 movies. The filmstrip must keep moving
        // while the edited edges change. A normal split fails at both ends.
        func pixels(_ url: URL, at time: Double) async throws -> [UInt8] {
            let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
            generator.appliesPreferredTrackTransform = true
            generator.requestedTimeToleranceBefore = .zero
            generator.requestedTimeToleranceAfter = .zero
            let image = try await generator.image(at: CMTime(seconds: time, preferredTimescale: 600)).image
            var data = [UInt8](repeating: 0, count: 90 * 160 * 4)
            try data.withUnsafeMutableBytes { buffer in
                let context = try XCTUnwrap(CGContext(data: buffer.baseAddress, width: 90, height: 160,
                    bitsPerComponent: 8, bytesPerRow: 360, space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
                context.draw(image, in: CGRect(x: 0, y: 0, width: 90, height: 160))
            }
            return data
        }
        func difference(_ a: [UInt8], _ b: [UInt8], x: Range<Int> = 0..<90, y: Range<Int> = 0..<160) -> Double {
            var total = 0
            for row in y { for col in x { for c in 0..<3 {
                let i = 4 * (row * 90 + col) + c
                total += abs(Int(a[i]) - Int(b[i]))
            } } }
            return Double(total) / Double(x.count * y.count * 3)
        }
        for frame in [1, 9, 24, 48, 65, 77, 90] {
            let time = Double(frame) / 30
            let a = try await pixels(reference, at: time)
            let b = try await pixels(result, at: time)
            XCTAssertLessThan(difference(a, b, x: 40..<51, y: 74..<86), 9, "Center at frame \(frame)")
            XCTAssertLessThan(difference(a, b, y: 0..<46), 6, "Opening at frame \(frame)")
            if frame == 24 { XCTAssertGreaterThan(difference(a, b, x: 6..<17, y: 60..<100), 10) }
            if frame >= 65 { XCTAssertLessThan(difference(a, b), 5, "Year reveal at frame \(frame)") }
        }
        for (index, section) in designs.enumerated() {
            for offset in [0.15, 0.65, 0.90] {
                let time = duration - Double(designs.count - index) + offset
                let a = try await pixels(reference, at: time)
                let b = try await pixels(result, at: time)
                let label = "\(section.presentation?.rawValue ?? "split") at \(offset)"
                XCTAssertLessThan(difference(a, b), 6, label)
                if offset == 0.65 {
                    let c = try await pixels(replacements, at: time)
                    XCTAssertGreaterThan(difference(a, c), 1, "Replacement is visible in " + label)
                    XCTAssertLessThan(difference(a, c), 65, "Unrelated panels changed in " + label)
                }
            }
        }
        let printAt = duration - Double(designs.count) - 1
        let a = try await pixels(reference, at: printAt)
        let b = try await pixels(result, at: printAt)
        XCTAssertGreaterThan(difference(a, b), 5, "New movie should be visible")
        XCTAssertLessThan(difference(a, b, x: 0..<5), 4, "Keep the print’s white margins")
    }

    func testReplaceAndDeleteAcrossFullRecapThenSaveAndReopen() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA",
              PHPhotoLibrary.authorizationStatus(for: .readWrite) == .authorized else { throw XCTSkip("Needs seeded photos") }
        let library = try await RecapBuilder.inventory(year: 2024)
        let photos = (0..<library.count).map { library.object(at: $0) }.filter { $0.mediaType == .image }
        let store = try RecapStore(owner: UUID().uuidString)
        defer { try? store.removeAccount() }
        var base = try await RecapBuilder.make(year: 2024, store: store,
            selection: Set(photos.prefix(12).map(\.localIdentifier))) { _ in }
        let moments = photos.prefix(12).map { RecapBuilder.Moment(asset: $0, date: $0.creationDate!, score: 1, hash: 0) }
        var doc = RecapBuilder.timeline(year: 2024, scenes: [
            .init(month: 0, quick: true, items: Array(moments.prefix(9)), intro: true),
            .init(month: 2, quick: false, items: Array(moments.suffix(3)), title: "River walk")
        ], media: base.media, peaks: [:])
        let asset = try XCTUnwrap(base.media[0])
        let url = store.folder(base.id).appending(path: asset.relativePath)
        let id = UUID().uuidString
        doc.splitScreenSections.append(EditorSplitScreenSection(id: id, durationS: 2, panelCount: 3, presentation: .pairAbove))
        for panel in 0..<3 {
            var cut = RecapBuilder.makeSlot(asset: asset, index: 0, length: 2, peak: 0)
            cut.setSplitMembership(sectionID: id, panelIndex: panel, offset: 0)
            doc.clips.append(cut)
        }
        while doc.clips.count < 300 {
            doc.clips.append(RecapBuilder.makeSlot(asset: asset, index: 0, length: 0.5, peak: 0))
        }
        base.snapshot = doc.encodeSnapshot()
        try store.write(base)
        let editor = try await store.open(base.id)
        let original = editor.document
        let intro = try XCTUnwrap(original.clips.first?.id)
        let single = try XCTUnwrap(original.clips.last?.id)
        let middle = try XCTUnwrap(original.clips.first { $0.splitSectionID == id && $0.splitPanelIndex == 1 }?.id)
        // Chat and the trash button must both leave the designed panel refillable.
        let removeMiddle = RecapEdit(clips: original.clips.enumerated().map { i, slot in
            ["slot_id": .string("s" + String(i)), "in_s": .number(slot.inS),
             "duration_s": .number(slot.durationS ?? 0), "removed": .bool(slot.id == middle)]
        })
        try editor.applyRecapEdit(removeMiddle, expected: .init(draft: base))
        XCTAssertFalse(editor.document.clips.contains { $0.id == middle })
        XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == id }?.presentation, .pairAbove)
        XCTAssertTrue(editor.document.splitScreenIsValid)
        editor.undo()
        XCTAssertEqual(editor.document, original)
        for key in [intro, middle, single] {
            let old = try XCTUnwrap(editor.document.clips.first { $0.id == key })
            await editor.addClip(fileURL: url, replacingSlotID: key)
            let updated = try XCTUnwrap(editor.document.clips.first { $0.id == key })
            XCTAssertNil(editor.addClipError)
            XCTAssertNotEqual(old.clipIndex, updated.clipIndex)
            XCTAssertEqual(old.splitPanelIndex, updated.splitPanelIndex)
            XCTAssertEqual(old.durationS, updated.durationS)
            XCTAssertEqual(old.splitOffsetS, updated.splitOffsetS)
        }
        for item in original.clips {
            let key = try XCTUnwrap(item.id)
            let saved = editor.document
            editor.removeClip(clipID: key)
            XCTAssertEqual(editor.document.clips.count, saved.clips.count - 1)
            XCTAssertTrue(editor.document.splitScreenIsValid)
            editor.undo()
            XCTAssertEqual(saved, editor.document)
            if item.id == single || item.splitSectionID == nil { break }
        }
        editor.removeClip(clipID: middle)
        XCTAssertEqual(editor.remainingTimelineClipCapacity, 1)
        let movie = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        let afterRemoval = editor.document
        await editor.addClips(sources: [{ movie }], uploadSource: .photos)
        XCTAssertNil(editor.addClipError)
        XCTAssertEqual(editor.document.clips.count, 300)
        XCTAssertEqual(editor.document.clips.last?.raw["source_kind"], .string("video"))
        XCTAssertEqual(editor.selection?.id, editor.document.clips.last?.id)
        XCTAssertEqual(editor.remainingTimelineClipCapacity, 0)
        editor.undo()
        XCTAssertEqual(editor.document, afterRemoval)
        editor.redo()
        XCTAssertEqual(editor.document.clips.count, 300)
        editor.undo()

        // A video inserted before a staggered shot must end at that shot, not
        // overlap it or cause validation to reject the whole transaction.
        // Panel 1 remains vacant after deletion. The surviving bottom
        // panel keeps its original index and can take an earlier arrival.
        XCTAssertTrue(editor.document.splitPanelMembers(sectionID: id, panel: 1).isEmpty)
        XCTAssertEqual(editor.document.splitScreenSections.first { $0.id == id }?.presentation, .pairAbove)
        let stagger = try XCTUnwrap(editor.document.clips.first { $0.splitSectionID == id && $0.splitPanelIndex == 2 }?.id)
        editor.transactDocument(section: .timeline) { value in
            guard let i = value.clips.firstIndex(where: { $0.id == stagger }) else { return }
            value.clips[i].durationS = 1.5
            value.clips[i].setSplitMembership(sectionID: id, panelIndex: 2, offset: 0.5)
        }
        let gapStart = try XCTUnwrap(editor.timelineClips.first { $0.slotID == stagger }?.start) - 0.5
        editor.seek(to: gapStart + 0.01)
        await editor.addSplitPanelClip(sectionID: id, panel: 2, fileURL: movie)
        XCTAssertNil(editor.addClipError)
        XCTAssertTrue(editor.document.splitScreenIsValid)
        XCTAssertEqual(editor.document.clips.count, 300)
        XCTAssertEqual(editor.document.clips.first { $0.id == editor.selection?.id }?.durationS, 0.5)
        if editor.document.clips.count == 300 { editor.undo() }
        editor.undo()
        XCTAssertEqual(editor.document, afterRemoval)
        let label = try XCTUnwrap(original.textElements.first?.id)
        for item in original.textElements {
            editor.updateTextContent(id: item.id, content: "Revised")
            XCTAssertEqual(editor.textElement(id: item.id)?.text, "Revised")
            XCTAssertTrue(editor.deleteText(id: item.id))
            XCTAssertNil(editor.textElement(id: item.id))
            editor.undo()
        }
        await editor.save()
        let restored = try await store.open(base.id)
        XCTAssertEqual(restored.document.clips.count, 299)
        XCTAssertFalse(restored.document.clips.contains { $0.id == middle })
        XCTAssertEqual(restored.textElement(id: label)?.text, "Revised")
        XCTAssertEqual(restored.document.clips.map(\.clipIndex), editor.document.clips.map(\.clipIndex))
        XCTAssertTrue(restored.document.splitScreenIsValid)
    }

    func testLibraryToEditableProjectAndReopen() async throws {
        guard ProcessInfo.processInfo.environment["SIMULATOR_DEVICE_NAME"] == "Kria Recap QA" else {
            throw XCTSkip("Requires the dedicated seeded recap simulator")
        }
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        try XCTSkipUnless(status == .authorized, "Grant the test app access to the synthetic gallery (status \(status.rawValue))")
        let options = PHFetchOptions()
        options.predicate = NSPredicate(format: "creationDate >= %@ AND creationDate < %@",
            Date(timeIntervalSince1970: 1767225600) as NSDate, Date(timeIntervalSince1970: 1798761600) as NSDate)
        XCTAssertGreaterThanOrEqual(PHAsset.fetchAssets(with: options).count, 24)
        let owner = UUID().uuidString
        let store = try RecapStore(owner: owner)
        let draft = try await RecapBuilder.make(year: 2026, store: store) { _ in }
        defer { try? store.remove(draft.id) }
        let editor = try await store.open(draft.id)
        XCTAssertTrue(editor.isLocalRecap)
        XCTAssertTrue(editor.canEditTimeline && editor.canEditText && editor.canEditSplitScreen)
        XCTAssertGreaterThan(editor.document.clips.count, 6)
        XCTAssertTrue(editor.document.splitScreenIsValid)
        XCTAssertGreaterThanOrEqual(editor.document.textElements.count, 3)
        XCTAssertEqual(Set(editor.document.clips.map(\.clipIndex)).count, editor.document.clips.count)
        XCTAssertThrowsError(try RecapStore(owner: UUID().uuidString).read(draft.id))
        let wire = try RecapTimeline(draft: draft)
        let json = String(decoding: try JSONEncoder().encode(wire), as: UTF8.self)
        for asset in draft.media.values {
            XCTAssertFalse(json.contains(asset.relativePath))
        }
        let original = editor.document
        let edit = RecapEdit(titles: original.textElements.enumerated().map { i, bar in
            ["id": .string("t\(i)"), "text": .string(i == 0 ? "Summer" : bar.text),
             "start_s": .number(bar.startS), "end_s": .number(bar.endS)]
        })
        XCTAssertThrowsError(try editor.applyRecapEdit(edit, expected: .init(year: draft.year)))
        try editor.applyRecapEdit(edit, expected: .init(draft: draft))
        XCTAssertEqual(editor.document.textElements.first?.text, "Summer")
        XCTAssertEqual(editor.document.clips, original.clips)
        XCTAssertEqual(editor.document.splitScreenSections, original.splitScreenSections)
        editor.undo()
        XCTAssertEqual(editor.document, original)
        // A supported compound edit must survive as one transaction. An
        // unknown transition must not leave just the title behind.
        var compound = edit
        compound.titles?[0]["max_width_frac"] = .number(0.72)
        compound.clips = original.clips.enumerated().map { i, slot in
            ["slot_id": .string("s" + String(i)), "duration_s": .number(slot.durationS ?? 0), "in_s": .number(slot.inS)]
        }
        compound.clips?[0]["transition_after"] = .string("unrecognized")
        XCTAssertThrowsError(try editor.applyRecapEdit(compound, expected: .init(draft: draft)))
        XCTAssertEqual(editor.document, original)
        compound.clips?[0]["transition_after"] = .string("crossfade")
        compound.clips?[0]["transition_duration_s"] = .number(0.2)
        try editor.applyRecapEdit(compound, expected: .init(draft: draft))
        XCTAssertEqual(editor.document.textElements.first?.text, "Summer")
        XCTAssertEqual(editor.document.textElements.first?.raw["max_width_frac"], .number(0.72))
        XCTAssertEqual(editor.document.clips.first?.transitionAfter, "crossfade")
        XCTAssertEqual(editor.document.clips.first?.transitionDurationS, 0.2)
        editor.undo()
        XCTAssertEqual(editor.document, original)
        let context = RecapChatContext(draft: draft)
        let plan = RecapRequest(context:context,changes:[],middle:true)
        XCTAssertThrowsError(try plan.parent(in:RecapStore(owner:UUID().uuidString)))
        var changed = draft
        changed.updated = draft.updated.addingTimeInterval(5)
        try store.write(changed)
        XCTAssertThrowsError(try plan.parent(in:store))
        try store.write(draft)
        let parent = try XCTUnwrap(plan.parent(in:store))
        let revision = try RecapRevision(draft:parent,request:plan)
        let remade = try await RecapBuilder.make(year:draft.year,store:store,revision:revision) { _ in }
        defer { try? store.remove(remade.id) }
        XCTAssertNotEqual(remade.id,draft.id)
        XCTAssertEqual(Set(remade.chapters!.flatMap(\.keys)),Set(draft.chapters!.flatMap(\.keys)))
        let replay = try await store.open(remade.id)
        XCTAssertTrue(replay.document.splitScreenIsValid)
        XCTAssertEqual(try store.read(draft.id).updated,draft.updated)
        let final = try XCTUnwrap(editor.document.clips.last)
        XCTAssertGreaterThan(final.durationS ?? 0, 0.3, "The ending should be a highlight, not another quick slide.")
        let quick = try XCTUnwrap(editor.document.clips.first(where: { ($0.durationS ?? 1) < 0.3 }))
        XCTAssertEqual(quick.splitPanelIndex, 1)
        let title = try XCTUnwrap(editor.document.textElements.last)
        XCTAssertFalse(editor.document.textElements.contains { $0.raw["scrim"]?.objectValue != nil })
        let gradient: [String:JSONValue] = ["opacity":.number(0.48), "color":.string("#0C0C0C"),
                                            "top_frac":.number(0), "follow_title":.bool(true)]
        editor.setTextRaw(id: title.id, key: "scrim", value: .object(gradient))
        await editor.save()
        let previous = try await store.open(draft.id)
        XCTAssertEqual(previous.textElement(id:title.id)?.raw["scrim"], .object(gradient))
        editor.setBackgroundFade(id: title.id, opacity: 0, template: gradient)
        XCTAssertNil(editor.textElement(id:title.id)?.raw["scrim"]?.objectValue)
        editor.undo()
        XCTAssertEqual(editor.textElement(id:title.id)?.raw["scrim"], .object(gradient))
        editor.redo()
        for key in ["shadow_enabled","shadow_opacity","animation_phases"] {
            XCTAssertEqual(editor.textElement(id:title.id)?.raw[key], title.raw[key])
        }
        editor.updateTextContent(id: title.id, content: "Our weekend")
        editor.undo()
        XCTAssertEqual(editor.document.textElements.last?.text, title.text)
        editor.redo()
        XCTAssertTrue(editor.hasUnsavedChanges)
        let count = editor.document.clips.count
        let photo = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "jpg"))
        let quickID = try XCTUnwrap(quick.id)
        await editor.addClip(fileURL: photo, replacingSlotID: quickID)
        let replaced = try XCTUnwrap(editor.document.clips.first(where: { $0.id == quickID }))
        XCTAssertNotEqual(replaced.clipIndex, quick.clipIndex)
        XCTAssertEqual(replaced.splitSectionID, quick.splitSectionID)
        XCTAssertEqual(replaced.splitPanelIndex, quick.splitPanelIndex)
        XCTAssertEqual(replaced.durationS, quick.durationS)
        editor.undo()
        XCTAssertEqual(editor.document.clips.first(where: { $0.id == quickID })?.clipIndex, quick.clipIndex)
        editor.redo()
        let added = try XCTUnwrap(Bundle.main.url(forResource: "montage", withExtension: "mp4"))
        await editor.addClip(fileURL: added)
        XCTAssertEqual(editor.document.clips.count, count + 1)
        let newID = try XCTUnwrap(editor.document.clips.last?.id)
        editor.updateClipSourceWindow(clipID: newID, startS: 0.1, durationS: 1.0)
        editor.toggleClipAudio(clipID: newID)
        XCTAssertTrue(editor.isClipAudioOn(clipID: newID))
        await editor.save()
        XCTAssertFalse(editor.hasUnsavedChanges)
        let restored = try await store.open(draft.id)
        XCTAssertEqual(restored.document.textElements.last?.text, "Our weekend")
        XCTAssertNil(restored.textElement(id:title.id)?.raw["scrim"]?.objectValue)
        XCTAssertEqual(restored.document.clips.count, count + 1)
        XCTAssertEqual(restored.document.clips.map(\.id), editor.document.clips.map(\.id))
        await restored.prepareRecapPreview()
        XCTAssertTrue(restored.hasSourcePreview, "\(restored.sourcePreviewState)")
        XCTAssertEqual(restored.document.clips.last?.durationS, 1.0)
        XCTAssertTrue(restored.isClipAudioOn(clipID: newID))
        XCTAssertEqual(try restored.videoDownloadRoute(deviceLocalFile: nil), .sourcePreview)
        let export = try await restored.exportDisplayedSourcePreview()
        let movie = AVURLAsset(url: export.fileURL)
        let duration = try await movie.load(.duration).seconds
        let outro = try XCTUnwrap(KriaBranding.outroURL())
        let tail = try await AVURLAsset(url: outro).load(.duration).seconds
        XCTAssertEqual(duration, restored.duration + tail, accuracy: 0.12)
        let attachment = XCTAttachment(contentsOfFile: export.fileURL)
        attachment.lifetime = .keepAlways
        add(attachment)
        try? FileManager.default.removeItem(at: export.cleanupURL)
    }
}
#endif
