import Foundation

/// KRI-1752: the creator taps while recording to freeze a video background and taps again to resume. This file is the
/// data of that: whether the background plays, what happened during the take, how that maps onto the original video,
/// and which file the server still has to be told about. docs/pipelines/speaker-background.md.

/// The one answer to "should the background play now".
struct BackgroundPlaybackGate: Equatable, Sendable {
    /// Camera frames are flowing.
    private(set) var sessionLive = true
    private(set) var heldByCreator = false

    var shouldPlay: Bool { sessionLive && !heldByCreator }

    mutating func sessionStopped() { sessionLive = false }
    mutating func sessionRunning() { sessionLive = true }
    mutating func toggleHold() { heldByCreator.toggle() }
    mutating func clearHold() { heldByCreator = false }
}

/// The background started playing or froze, in seconds of the take, at this position of the original video.
struct BackgroundPlaybackEvent: Codable, Equatable, Sendable {
    enum State: String, Codable, Sendable { case playing, held }
    var takeS: Double
    var sourceS: Double
    var state: State

    enum CodingKeys: String, CodingKey { case takeS = "take_s", sourceS = "source_s", state }
}

/// The log of the take being recorded. Take time 0 is the moment the movie output reported it started.
struct BackgroundTakeLog: Sendable {
    let startedAt: TimeInterval
    private(set) var events = [BackgroundPlaybackEvent(takeS: 0, sourceS: 0, state: .playing)]
    private(set) var creatorPaused = false
    private(set) var running = true

    mutating func creatorHeld() { creatorPaused = true }
    mutating func stop() { running = false }

    mutating func record(playing: Bool, at now: TimeInterval, source: Double?) {
        guard running else { return }
        events.append(BackgroundPlaybackEvent(takeS: max(0, now - startedAt),
                                              sourceS: source ?? events.last?.sourceS ?? 0,
                                              state: playing ? .playing : .held))
    }
}

/// One stretch of the take-length movie: either the original playing from `sourceStart`, or its frame there held.
struct BackgroundSpan: Equatable, Sendable {
    var sourceStart: Double
    var duration: Double
    var holds: Bool
}

enum BackgroundPauseTimeline {
    /// The log laid over a take of `takeDuration`, wrapping play stretches at the original's loop length.
    static func spans(events: [BackgroundPlaybackEvent], takeDuration: Double, assetDuration: Double) -> [BackgroundSpan] {
        guard takeDuration > 0, assetDuration > 0 else { return [] }
        var spans: [BackgroundSpan] = []
        let lastPosition = max(0, assetDuration - 0.001)
        func wrapped(_ value: Double) -> Double {
            let remainder = value.truncatingRemainder(dividingBy: assetDuration)
            return remainder < 0 ? remainder + assetDuration : remainder
        }
        func hold(at source: Double, for duration: Double) {
            guard duration > 1e-9 else { return }
            spans.append(BackgroundSpan(sourceStart: min(max(0, source), lastPosition), duration: duration, holds: true))
        }
        func play(from source: Double, for duration: Double) {
            var start = wrapped(source), left = duration
            while left > 1e-9 {
                let piece = min(left, assetDuration - start)
                if piece > 1e-9 { spans.append(BackgroundSpan(sourceStart: start, duration: piece, holds: false)) }
                left -= max(0, piece)
                start = 0
            }
        }
        for (index, event) in events.enumerated() {
            let from = min(max(0, event.takeS), takeDuration)
            let next = index + 1 < events.count ? events[index + 1] : nil
            let to = next.map { min(max(from, $0.takeS), takeDuration) } ?? takeDuration
            let length = to - from
            guard event.state == .playing else { hold(at: event.sourceS, for: length); continue }
            var played = length
            if let next, next.state == .held, next.takeS <= takeDuration {
                // The player starts a little after it is asked to, so it may have advanced less than the time that
                // passed. End on the frame that was frozen, never past it: the missing time is held before it moves.
                let delta = wrapped(next.sourceS - event.sourceS)
                let advance = delta + assetDuration * ((length - delta) / assetDuration).rounded()
                played = min(length, max(0, advance))
            }
            hold(at: event.sourceS, for: length - played)
            play(from: event.sourceS, for: played)
        }
        return spans
    }
}

/// Where the take-length movie of a paused take is, persisted on the take manifest. Like `CinematicBakeState`: the two
/// final states ignore every later event, and `interrupted` turns a run nobody owns back into a debt.
enum BackgroundPauseBakeState: String, Codable, Sendable {
    case pending, baking, baked
    /// The movie could not be written: the original video is used.
    case keptOriginal = "kept_original"

    enum Event: Equatable, Sendable { case started, baked, keptOriginal, interrupted }

    var isSettled: Bool { self == .baked || self == .keptOriginal }

    func applying(_ event: Event) -> BackgroundPauseBakeState {
        guard !isSettled else { return self }
        switch event {
        case .started: return .baking
        case .baked: return .baked
        case .keptOriginal: return .keptOriginal
        case .interrupted: return .pending
        }
    }

    var creatorMessage: String? {
        switch self {
        case .pending, .baking: String(localized: "Adding your pauses to the background.")
        case .baked: nil
        case .keptOriginal: String(localized: "Your pauses couldn’t be saved, so the background plays without them.")
        }
    }
}

/// A take the creator paused the background in. Manifest key `backgroundPause`, absent for every other take.
struct TakeBackgroundPause: Codable, Equatable, Sendable {
    var events: [BackgroundPlaybackEvent]
    /// Where the take-length movie is written, in the store's `backgrounds/` folder.
    var output: SpeakerBackgroundReference
    var bake: BackgroundPauseBakeState = .pending
}

extension TeleprompterTakeManifest {
    enum OwedBake { case cinematic, backgroundPause }

    /// What still has to be written before this take can be used. Cinematic first: it replaces the movie.
    var owedBake: OwedBake? {
        if let cinematic, !cinematic.isSettled { return .cinematic }
        if let backgroundPause, !backgroundPause.bake.isSettled { return .backgroundPause }
        return nil
    }
}

/// Which file the last used take wants rendered, and how far telling the server got. Written only once a take-length
/// movie has been used in the project; from then on every used take states its own file again, because the server
/// keeps whatever was said last. A project that never paused has no such file and keeps the choice's one-shot flags.
struct TeleprompterBackgroundStatement: Codable, Equatable, Sendable {
    var takeID: UUID
    var file: SpeakerBackgroundReference
    /// The video the creator picked, to fall back to when the server refuses the take-length one.
    var original: SpeakerBackgroundReference
    var uploaded = false
    var stated = false

    var takeSynced: Bool { file.takeSynced == true }

    /// One id per file and take, so saying the original again is never mistaken for a replay of an earlier statement.
    var eventID: String {
        takeSynced ? "speaker-bg-set-\(file.id.uuidString)" : "speaker-bg-set-\(file.id.uuidString)-\(takeID.uuidString)"
    }

    var intent: SpeakerBackgroundIntent {
        .set(clientUploadID: "ios-\(file.id.uuidString)", eventID: eventID, takeSynced: takeSynced)
    }
}

extension TeleprompterStore {
    var backgroundStatementURL: URL { directory.appendingPathComponent("background-statement.json", isDirectory: false) }

    func loadBackgroundStatement() -> TeleprompterBackgroundStatement? {
        guard let data = try? Data(contentsOf: backgroundStatementURL) else { return nil }
        return try? JSONDecoder().decode(TeleprompterBackgroundStatement.self, from: data)
    }

    func save(backgroundStatement: TeleprompterBackgroundStatement) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
        try encoder.encode(backgroundStatement).write(to: backgroundStatementURL, options: .atomic)
    }

    func removeBackgroundStatement() { try? FileManager.default.removeItem(at: backgroundStatementURL) }
}
