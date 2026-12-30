import UIKit
import Photos
import Vision
import Accelerate
import CoreML

struct RecapLocalFace {
    let feature: [Float]?
    let smile: Bool, open: Bool
    let bounds:CGRect, reaction:Double
}

final class RecapPeopleLens: @unchecked Sendable {
    private let network: MLModel?
    var available: Bool { network != nil }
    init() {
        let config = MLModelConfiguration()
        config.computeUnits = .all
        network = Bundle.main.url(forResource:"Recurrence",withExtension:"mlmodelc").flatMap { try? MLModel(contentsOf:$0,configuration:config) }
    }

    func inspect(_ image:CGImage) -> [RecapLocalFace] {
        let request = VNDetectFaceLandmarksRequest()
        try? VNImageRequestHandler(cgImage:image).perform([request])
        let faces = (request.results ?? []).sorted { $0.boundingBox.width > $1.boundingBox.width }
        return faces.prefix(5).compactMap { observation in
            guard let marks = observation.landmarks else { return nil }
            let size = CGSize(width:image.width,height:image.height)
            func points(_ region:VNFaceLandmarkRegion2D?) -> [CGPoint] {
                (region?.pointsInImage(imageSize:size) ?? []).map { CGPoint(x:$0.x,y:size.height-$0.y) }
            }
            func center(_ a:[CGPoint]) -> CGPoint? {
                guard !a.isEmpty else { return nil }
                return CGPoint(x:a.map(\.x).reduce(0,+)/CGFloat(a.count),y:a.map(\.y).reduce(0,+)/CGFloat(a.count))
            }
            guard let a = center(points(marks.leftEye)),let b = center(points(marks.rightEye)) else { return nil }
            let left = a.x < b.x ? a : b, right = a.x < b.x ? b : a
            let dx = right.x-left.x, dy = right.y-left.y, distance = hypot(dx,dy)
            guard distance > 7 else { return nil }
            let angle = atan2(dy,dx)
            let mid = CGPoint(x:(a.x+b.x)/2,y:(a.y+b.y)/2)
            let transform = CGAffineTransform(translationX:55.91,y:51.60)
                .scaledBy(x:35.24/distance,y:35.24/distance).rotated(by:-angle)
                .translatedBy(x:-mid.x,y:-mid.y)
            let outer = points(marks.outerLips).map { $0.applying(transform) }
            let inner = points(marks.innerLips).map { $0.applying(transform) }
            guard let l = outer.min(by:{$0.x < $1.x}), let r = outer.max(by:{$0.x < $1.x}),
                  let lip = center(outer), (77...110).contains(lip.y) else { return nil }
            let width = r.x-l.x
            let rise = lip.y-(l.y+r.y)/2
            let opening = (inner.map(\.y).max() ?? 0)-(inner.map(\.y).min() ?? 0)
            let smile = width > 29 && rise > 1.45
            let open = opening > 6.8 && width > 19
            var feature:[Float]?
            if distance >= 12, abs(lip.x-56) < 12, abs(observation.yaw?.doubleValue ?? 0) < 0.62 {
                let fmt = UIGraphicsImageRendererFormat()
                fmt.opaque = true; fmt.scale = 1; fmt.preferredRange = .standard
                let aligned = UIGraphicsImageRenderer(size:CGSize(width:112,height:112),format:fmt).image { ctx in
                    ctx.cgContext.concatenate(transform)
                    UIImage(cgImage:image).draw(in:CGRect(origin:.zero,size:size))
                }
                if let cg = aligned.cgImage { feature = embedding(cg) }
            }
            let energy = max(0,min(1,Double(opening)/15 + max(0,Double(rise))/9))
            return RecapLocalFace(feature:feature,smile:smile,open:open,bounds:observation.boundingBox,reaction:energy)
        }
    }

    private func embedding(_ cg:CGImage) -> [Float]? {
        guard let network,let constraint = network.modelDescription.inputDescriptionsByName["pixels"]?.imageConstraint,
              let value = try? MLFeatureValue(cgImage:cg,constraint:constraint,options:nil),
              let input = try? MLDictionaryFeatureProvider(dictionary:["pixels":value]),
              let result = try? network.prediction(from:input),
              let array = result.featureValue(for:"embedding")?.multiArrayValue, array.count == 128 else { return nil }
        let vector = (0..<128).map { array[$0].floatValue }
        let norm = sqrt(vDSP.dot(vector,vector))
        return norm > 0.0001 ? vDSP.divide(vector,norm) : nil
    }

}

/// Private settings only. Do not carry a previous shortlist or face features across scans.
/// A prior edit supplies positive signals and preferred video instants only.
/// Re-resolve every identifier against the current permitted library.
struct RecapReference: Codable, Sendable {
    struct Group: Codable, Sendable {
        let keys: [String]
        let layout: String
    }
    var groups: [Group]?
    let featured: [String:Double]
    let opening: [String]
    let accents: [String:Double]
}

struct RecapProfile: Codable, Sendable {
    var reference: RecapReference?
    var examples = Set<String>()
    var names = [String:String]()
    var blocked = Set<String>()
    var setting = 0
    var expression = 0
    var club = ""
}

struct RecapPortrait: Sendable {
    var occasion: RecapStory.Occasion?
    var occasionStrength = 0.0
    var occasionTime: Double?
    var matchView = false
    var analyzed = false
    var distraction = false
    var recurrence = 0.0
    var kinds = Set<String>()
    var hints = Set<String>()
    var stageLight = false
    var faces = 0
    var upperFace = false
    var lowerFace = false
    var smile = false
    var vectors = [[Float]]()
    var personal = 0.0
    var affinity = false
}

extension RecapBuilder {
    static func learn(_ moments: inout [Moment], profile: RecapProfile, calendar: Calendar) -> [String:Double] {
        let examples = moments.filter { profile.examples.contains($0.key) }
        let referenceDays = Set(examples.map { calendar.startOfDay(for: $0.date) })
        let generic: Set<String> = ["person","people","adult","human","face","clothing","apparel","outdoor",
            "indoor","sky","nature","building","structure","architecture","hair","head","skin","portrait",
            "daytime","text","screen","electronics","document","screenshot","man","woman","facial hair"]
        let themes = Set(examples.flatMap { $0.signals.kinds }).subtracting(generic)
        var sceneMatches = 0, personMatches = 0
        let vectors = examples.flatMap { $0.signals.vectors }
        var similarity = [Int:Double]()
        for vector in vectors {
            var matches = [Int:Float]()
            for (i,m) in moments.enumerated() where !referenceDays.contains(calendar.startOfDay(for:m.date)) {
                let dot = m.signals.vectors.map { vDSP.dot(vector,$0) }.max() ?? 0
                if dot >= 0.53 { matches[i] = dot }
            }
            let seenOften = Set(matches.keys.map { calendar.startOfDay(for:moments[$0].date) }).count >= 12
            for (i,score) in matches {
                similarity[i] = max(similarity[i] ?? 0, seenOften ? 0.035 : min(0.24, 0.13 + Double(score-0.53)*0.52))
            }
        }
        let preferGroups = examples.filter { (2...5).contains($0.signals.faces) }.count >= 2
        for i in moments.indices {
            let info = moments[i].signals
            let shared = info.kinds.intersection(themes).count
            var boost = similarity[i] ?? 0
            if boost > 0.1 { personMatches += 1 }
            if shared > 0 { sceneMatches += 1; boost += min(0.18, Double(shared) * 0.08) }
            if preferGroups && (2...5).contains(info.faces) { boost += 0.10 }
            if profile.expression > 0 && info.smile { boost += 0.14 }
            if profile.setting > 0 && info.faces == 0 &&
                !info.kinds.isDisjoint(with:["stadium","arena","architecture","landscape","mountain","stage","crowd","marathon"]) {
                boost += 0.09
            }
            if profile.examples.contains(moments[i].key) { boost = 0.36 }
            moments[i].signals.affinity = (similarity[i] ?? 0) >= 0.13
            moments[i].signals.personal = min(0.38, boost)
            moments[i].signals.vectors = []
        }
        return ["references":Double(examples.count), "referenceFaces":Double(vectors.count),
                "matchedPeopleShots":Double(personMatches), "similarScenes":Double(sceneMatches),
                "boosted":Double(moments.filter { $0.signals.personal > 0 }.count)]
    }
}
