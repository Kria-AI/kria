import SwiftUI

// KRI-207: what Kria understood, what it did, and what it guessed.
//
// The server judges every requirement in the creator's brief (met / partial / couldn't) and lists
// the names it guessed for clips (a landmark, a place). This file is the native side of that:
// one static row per requirement under the reply that carries the receipts, and a "Guessed names" row
// whose tap starts a one-line correction in the composer.
//
// Decoded by hand (not the generated client) so an additive server field can never fail a whole
// chat refresh: anything unrecognised is skipped, never thrown.

enum RequirementOutcome: String, Equatable, Sendable {
    case met
    case partial
    case notPossible = "not_possible"

    /// Plain words for VoiceOver and for a chip whose requirement text hasn't loaded yet.
    var word: String {
        switch self {
        case .met: String(localized: "Done")
        case .partial: String(localized: "Partly done")
        case .notPossible: String(localized: "Couldn’t do")
        }
    }

    /// Shown when the tapped chip has no reason of its own.
    var defaultReason: String {
        switch self {
        case .met: String(localized: "Done as you asked.")
        case .partial: String(localized: "Only part of this was possible.")
        case .notPossible: String(localized: "This wasn’t possible with the footage you gave me.")
        }
    }
}

/// One name the server guessed for one clip. `clipIndex` is zero-based (server order); the creator
/// sees "clip 4" for index 3.
struct InferredLabel: Equatable, Sendable, Identifiable {
    let text: String
    let mediaID: String?
    let clipIndex: Int?

    var id: String { "\(mediaID ?? "-")|\(clipIndex.map(String.init) ?? "-")|\(text)" }
    var clipNumber: Int? { clipIndex.map { $0 + 1 } }

    /// "I guessed Harbor Point for clip 4"; without a clip number, just the guess.
    var guessSentence: String {
        clipNumber.map { String(localized: "I guessed \(text) for clip \($0)") } ?? String(localized: "I guessed \(text)")
    }

    /// The short form on a chip: "Clip 2: Maya".
    var chipLabel: String { clipNumber.map { String(localized: "Clip \($0): \(text)") } ?? text }

    /// The opening of the correction, left for the creator to finish with the right name.
    var correctionPrompt: String {
        clipNumber.map { "Clip \($0) isn't \(text), it's " } ?? "That isn't \(text), it's "
    }
}

struct RequirementReceiptItem: Equatable, Sendable {
    let requirementID: String
    let outcome: RequirementOutcome
    let reason: String?
    let inferredLabels: [InferredLabel]
    /// KRI-529: the server could not check this requirement against the output. That is "not
    /// checked yet", not "partly done": it must never read as a half-finished result.
    let isUnchecked: Bool

    /// `nil` for anything that isn't a receipt this build understands (a future status, a missing id).
    init?(json: JSONValue) {
        guard case .object(let object) = json,
              let id = object["requirement_id"]?.stringValue, !id.isEmpty,
              let outcome = object["status"]?.stringValue.flatMap(RequirementOutcome.init(rawValue:)) else { return nil }
        requirementID = id
        self.outcome = outcome
        // A receipt that was refused as impossible stays a failure even if nothing was checked.
        isUnchecked = object["verification"]?.stringValue == "unchecked" && outcome != .notPossible
        reason = object["reason"]?.stringValue.flatMap { $0.isEmpty ? nil : $0 }
        let labels: [InferredLabel] = (object["inferred_labels"]?.arrayValue ?? []).compactMap { raw in
            guard case .object(let label) = raw, let text = label["text"]?.stringValue, !text.isEmpty else { return nil }
            return InferredLabel(
                text: text,
                mediaID: label["media_id"]?.stringValue,
                // A fractional, negative or out-of-range number is no clip: drop the number, keep the name.
                clipIndex: label["clip_index"]?.numberValue.flatMap { Int(exactly: $0) }.flatMap { $0 >= 0 ? $0 : nil }
            )
        }
        // A server without `inferred_labels` still sends the plain names: show them without a clip number.
        inferredLabels = labels.isEmpty
            ? (object["inferred"]?.arrayValue ?? []).compactMap { $0.stringValue }.filter { !$0.isEmpty }
                .map { InferredLabel(text: $0, mediaID: nil, clipIndex: nil) }
            : labels
    }

    static func parse(payload: [String: JSONValue]?) -> [Self] {
        (payload?["requirement_receipts"]?.arrayValue ?? []).compactMap(Self.init(json:))
    }
}

struct CreativeBriefRequirement: Equatable, Sendable, Identifiable {
    let id: String
    let kind: String?
    let scope: String?
    let literal: String?
    let description: String?

    init(id: String, kind: String? = nil, scope: String? = nil, literal: String? = nil, description: String? = nil) {
        self.id = id; self.kind = kind; self.scope = scope; self.literal = literal; self.description = description
    }

    /// `nil` without an id; every other field is optional so one odd requirement never costs the rest.
    init?(json: JSONValue) {
        guard case .object(let object) = json, let id = object["id"]?.stringValue, !id.isEmpty else { return nil }
        self.init(id: id, kind: object["kind"]?.stringValue, scope: object["scope"]?.stringValue,
                  literal: object["literal"]?.stringValue, description: object["description"]?.stringValue)
    }

    /// The creator-facing words for one chip: what they asked for, shortest form first. Nil when the
    /// brief carries no words for it (the chip then falls back to a neutral title).
    var chipTitle: String? {
        let words = { (text: String?) in text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "" }
        let lead = words(description)
        let exact = words(literal)
        // KRI-1289: one clause ("show each one as big text") becomes one requirement per list item, all with
        // the same description. The item's own text is what tells the rows apart, so it follows the lead.
        if !lead.isEmpty, !exact.isEmpty, !lead.localizedCaseInsensitiveContains(exact) {
            return String(localized: "\(lead) (\"\(exact)\")")
        }
        return [lead, exact, words(scope)].first { !$0.isEmpty }
    }
}

/// `GET creation-threads/{id}/brief`. Receipts arrive on chat events too, so only the requirements
/// are needed to name the chips; the receipts are decoded for completeness and for a thread whose
/// events were trimmed.
struct CreativeBrief: Decodable, Equatable, Sendable {
    let threadID: String
    let version: Int
    let requirements: [CreativeBriefRequirement]
    let receipts: [RequirementReceiptItem]

    private enum CodingKeys: String, CodingKey {
        case threadID = "thread_id", version, requirements, receipts = "requirement_receipts"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        threadID = (try? container.decodeIfPresent(String.self, forKey: .threadID)) ?? ""
        version = (try? container.decodeIfPresent(Int.self, forKey: .version)) ?? 0
        // Element by element: a requirement or receipt this build can't read is skipped, never fatal.
        requirements = ((try? container.decodeIfPresent([JSONValue].self, forKey: .requirements)) ?? [])
            .compactMap(CreativeBriefRequirement.init(json:))
        receipts = ((try? container.decodeIfPresent([JSONValue].self, forKey: .receipts)) ?? [])
            .compactMap(RequirementReceiptItem.init(json:))
    }

    init(threadID: String = "", version: Int = 0, requirements: [CreativeBriefRequirement] = [], receipts: [RequirementReceiptItem] = []) {
        self.threadID = threadID; self.version = version; self.requirements = requirements; self.receipts = receipts
    }

    var requirementsByID: [String: CreativeBriefRequirement] {
        Dictionary(requirements.map { ($0.id, $0) }, uniquingKeysWith: { _, last in last })
    }
}

/// The optional "say it once" keys an assistant event can carry next to its receipts or question.
/// Hand-decoded and tolerant like the receipts: a missing or oddly typed key is nil / empty, never a failure.
struct ReplyExtras: Equatable, Sendable {
    /// Short lead that replaces the long prose. Only honoured together with receipts.
    let lead: String?
    /// Extra deliberate changes no request claimed.
    let alsoChanged: [String]
    /// Chip labels for an `assistant_response` question (2-4 short strings).
    let options: [String]
    /// The rest of a collapsed reply (`reply_details`), behind "Details". Nil when the server did not send
    /// the key: the reply then keeps today's layout. Only honoured together with a lead and receipts.
    var details: [ReplyDetailSection]? = nil
    /// The asks whose receipt rows the reply lists (`reply_rows`, one per sentence the creator wrote). A receipt
    /// outside it was folded into another row or listed under "Have a look", so it is not drawn a second time.
    var rowIDs: Set<String>? = nil

    static func parse(payload: [String: JSONValue]?, eventType: String, hasReceipts: Bool) -> Self {
        func strings(_ key: String) -> [String] {
            (payload?[key]?.arrayValue ?? []).compactMap { $0.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
        }
        let lead = hasReceipts
            ? payload?["reply_lead"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty : nil
        // Legacy `assistant_question` events keep their own exact-string `options` path (QuestionOptionsRow).
        let isReplyQuestion = eventType == "assistant_response" && payload?["turn_value"]?.stringValue == "question"
        let details = lead == nil ? nil : payload?["reply_details"]?.arrayValue?.compactMap(ReplyDetailSection.init(json:))
        let rowIDs = details == nil ? nil : payload?["reply_rows"]?.arrayValue.map { Set($0.compactMap(\.stringValue)) }
        return Self(lead: lead, alsoChanged: hasReceipts ? strings("also_changed") : [],
                    options: isReplyQuestion ? strings("options") : [], details: details, rowIDs: rowIDs)
    }
}

/// One block of a collapsed reply: the "Have a look" asks, the sourced lines, a heads-up, a note. The server
/// words each (and its heading) in the reply language, so the phone shows them as sent.
struct ReplyDetailSection: Equatable, Sendable {
    let kind: String
    let title: String?
    let lines: [String]
    /// The server marks what the creator was told is missing or not done (left out, a heads-up): never behind a tap.
    let staysVisible: Bool

    /// Nil for a block with no lines; a kind this build does not know is still shown, never dropped.
    init?(json: JSONValue) {
        guard case .object(let object) = json else { return nil }
        let lines = (object["lines"]?.arrayValue ?? []).compactMap { $0.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !lines.isEmpty else { return nil }
        kind = object["kind"]?.stringValue ?? "note"
        title = object["title"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        staysVisible = object["visible"]?.boolValue ?? false
        self.lines = lines
    }
}

/// What a collapsed reply shows under its lead and what waits behind "Details · N".
struct ReplyDetailsPresentation: Equatable {
    /// Judged misses and partial results: shown without a tap.
    let visibleReceipts: [RequirementReceiptItem]
    let hiddenReceipts: [RequirementReceiptItem]
    let visibleSections: [ReplyDetailSection]
    let hiddenSections: [ReplyDetailSection]

    /// Done rows and asks nobody could check yet go behind the tap. The server's own "look" block lists
    /// those asks once per sentence the creator wrote, so their receipt rows are not a second list.
    init(receipts: [RequirementReceiptItem], sections: [ReplyDetailSection], rowIDs: Set<String>? = nil) {
        var seen = Set<String>()
        let unique = receipts.filter { seen.insert($0.requirementID).inserted && (rowIDs?.contains($0.requirementID) ?? true) }
        let hasLookBlock = sections.contains { $0.kind == "look" }
        visibleReceipts = unique.filter { $0.outcome != .met && !$0.isUnchecked }
        hiddenReceipts = unique.filter { $0.outcome == .met || ($0.isUnchecked && !hasLookBlock) }
        visibleSections = sections.filter(\.staysVisible)
        hiddenSections = sections.filter { !$0.staysVisible }
    }

    /// The number on the toggle: rows and lines inside it.
    var count: Int { hiddenReceipts.count + hiddenSections.reduce(0) { $0 + $1.lines.count } }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}

/// Decides which receipt rows still add information below an authoritative review paragraph.
/// A review can carry the same checked outcome in both its prose and its structured rows. Keep a
/// row unless the prose names its request and either its outcome or its evidence, so a truncated
/// or differently-worded review cannot hide a distinct result.
enum ReviewReceiptPresentation {
    static func rowsNotAlreadyExplained(
        _ receipts: [RequirementReceiptItem],
        requirements: [String: CreativeBriefRequirement],
        prose: String
    ) -> [RequirementReceiptItem] {
        let lines = prose.split(whereSeparator: { $0.isNewline }).map { normalized(String($0)) }
        return receipts.filter { receipt in
            guard let rawTitle = requirements[receipt.requirementID]?.chipTitle, !rawTitle.isEmpty else { return true }
            let title = normalized(rawTitle)
            let reason = receipt.reason.map { normalized($0).trimmingCharacters(in: CharacterSet(charactersIn: ".")) }
            if receipt.isUnchecked {
                let expected: String? = receipt.hasNeutralUncheckedReason ? title : reason.map { "\(title) (\($0))" }
                guard let expected else { return true }
                // An unchecked ask is listed as a bare "- request" line (a checked one always has its
                // outcome label before the request), so no heading has to be recognised.
                return !lines.contains { $0 == "- " + expected }
            }
            let prefixes = outcomeLabels(receipt.outcome).map { normalized($0) + ": " + title }
            return !lines.contains { line in
                let row = line.hasPrefix("- ") ? String(line.dropFirst(2)) : line
                return prefixes.contains { prefix in
                    if let reason, !reason.isEmpty {
                        return row == "\(prefix) (\(reason))" || row == "\(prefix). \(reason)."
                    }
                    return row == prefix
                }
            }
        }
    }

    // Exact server-rendered outcome labels, not new app copy. A project's reply language can
    // differ from the phone's preferred language.
    private static func outcomeLabels(_ outcome: RequirementOutcome) -> [String] {
        switch outcome {
        case .met: ["Done", "Yapıldı", "Erledigt"]
        case .partial: ["Partly", "Kısmen", "Teilweise"]
        case .notPossible: ["Couldn't", "Yapamadım", "Ging nicht"]
        }
    }

    private static func normalized(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: .current)
            .split(whereSeparator: { $0.isWhitespace })
            .joined(separator: " ")
    }
}

/// Under an assistant reply that carries receipts: one static row per requirement (outcome icon + the
/// reason, always visible), an optional muted "Also:" line, then the guessed names.
/// Type is Inter (`KriaFont.body`) throughout — never the display serif on new UI.
struct RequirementChipsView: View {
    let receipts: [RequirementReceiptItem]
    let requirements: [String: CreativeBriefRequirement]
    /// False until the brief has loaded (or its fetch has definitively failed). Titles wait for it so
    /// they never flash a placeholder and then relabel themselves. A single receipt shows no title at
    /// all (the creator's own message is right above), so it never has to wait.
    let titlesReady: Bool
    /// Extra deliberate changes no request claimed, shown as one muted last line.
    var alsoChanged: [String] = []
    /// True when the message shows a short `reply_lead` instead of the long prose, so the rows carry
    /// each reason. False (old server, or a review turn whose prose still lists them): the rows are just
    /// outcome + request title, never a second copy of the reasons the prose already gives.
    var showsReasons: Bool = true
    /// A review fallback names a lone unmatched request, even when its row is otherwise singular.
    var alwaysShowTitles = false
    /// A neutral unchecked fallback has no evidence beyond the prose's existing "Have a look" prompt.
    var hideNeutralUncheckedReason = false
    /// Nil where correcting isn't possible (no composer): the guessed-names row is then omitted.
    let correct: ((InferredLabel) -> Void)?
    /// Original receipt labels when a review's prose already explains all of its outcome rows.
    /// Corrections remain available even when those repeated rows are omitted.
    var inferredLabels: [InferredLabel]? = nil

    /// One row per requirement id, first receipt wins (a duplicate id would collide in the list).
    private var uniqueReceipts: [RequirementReceiptItem] {
        var seen = Set<String>()
        return receipts.filter { seen.insert($0.requirementID).inserted }
    }

    private var guessedNames: [InferredLabel] {
        var seen = Set<String>()
        return (inferredLabels ?? receipts.flatMap(\.inferredLabels))
            .filter { seen.insert($0.id).inserted }
            .sorted { ($0.clipIndex ?? .max) < ($1.clipIndex ?? .max) }
    }

    var body: some View {
        let rows = uniqueReceipts
        // A lone receipt under a lead needs no title, so it never waits for the brief.
        let showsTitles = alwaysShowTitles || !showsReasons || rows.count > 1
        let hasCorrection = correct != nil && !guessedNames.isEmpty
        if !rows.isEmpty || !alsoChanged.isEmpty || hasCorrection, titlesReady || !showsTitles {
            VStack(alignment: .leading, spacing: 12) {
                ForEach(Array(rows.enumerated()), id: \.element.requirementID) { offset, receipt in
                    RequirementReceiptRow(
                        receipt: receipt,
                        title: showsTitles ? (requirements[receipt.requirementID]?.chipTitle ?? String(localized: "Request \(offset + 1)")) : nil,
                        showsReason: showsReasons && !(hideNeutralUncheckedReason && receipt.hasNeutralUncheckedReason)
                    )
                }
                if !alsoChanged.isEmpty {
                    Text(String(localized: "Also: \(alsoChanged.joined(separator: "; "))"))
                        .kriaType(.label)
                        .foregroundStyle(KriaColor.mutedInk)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("requirement-also-changed")
                }
                if let correct, !guessedNames.isEmpty {
                    GuessedNamesRow(labels: guessedNames, correct: correct)
                }
            }
            .padding(.top, 2)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("requirement-chips")
        }
    }
}

/// One fact, once: an outcome icon and the reason, always visible (no tap, no disclosure). With 2+ asks the
/// short request title leads in medium weight and the reason sits beneath it.
private struct RequirementReceiptRow: View {
    let receipt: RequirementReceiptItem
    /// Nil for a lone receipt: the creator's own message is right above it.
    let title: String?
    /// False when the prose above already states the reason (no `reply_lead`).
    var showsReason: Bool = true

    private var meaning: String { receipt.isUnchecked ? String(localized: "Have a look") : receipt.outcome.word }

    private var reason: String {
        receipt.reason ?? (receipt.isUnchecked ? String(localized: "Have a look at this one in the video.") : receipt.outcome.defaultReason)
    }

    private var spokenLabel: String {
        switch (title, showsReason) {
        case let (title?, true): String(localized: "\(meaning): \(title). \(reason)")
        case let (title?, false): String(localized: "\(meaning): \(title)")
        case (nil, _): String(localized: "\(meaning): \(reason)")
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            RequirementDisc(outcome: receipt.outcome, isUnchecked: receipt.isUnchecked)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text(meaning).kriaType(.button).foregroundStyle(KriaColor.ink)
                if let title {
                    Text(title)
                        .kriaType(.label).foregroundStyle(KriaColor.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if showsReason {
                    Text(reason)
                        .kriaType(.label).foregroundStyle(KriaColor.mutedInk)
                        // Never truncated: the "Couldn't" / "Partly" explanation is what the creator needs.
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(spokenLabel)
        .accessibilityIdentifier("requirement-chip-\(receipt.requirementID)")
    }
}

extension RequirementReceiptItem {
    var hasNeutralUncheckedReason: Bool {
        guard isUnchecked else { return false }
        let reason = self.reason?.trimmingCharacters(in: .whitespacesAndNewlines)
        return reason == nil || [
            "I can't verify this one automatically yet.",
            "Bunu henüz otomatik olarak doğrulayamıyorum.",
            "Das kann ich noch nicht automatisch prüfen.",
        ].contains(reason ?? "")
    }
}

/// The 20pt outcome disc every receipt shares (Paper S2.14): green check, half circle on butterPale, red cross,
/// and for a requirement nobody checked yet an eye on a neutral fill (never a check).
private struct RequirementDisc: View {
    let outcome: RequirementOutcome
    let isUnchecked: Bool

    var body: some View {
        Group {
            if isUnchecked {
                glyph("eye", tint: KriaColor.ink, fill: KriaColor.fill)
            } else {
                switch outcome {
                case .met: KriaCheckDisc(size: 20)
                case .partial: glyph("circle.lefthalf.filled", tint: KriaColor.ink, fill: KriaColor.butterPale)
                case .notPossible: glyph("xmark", tint: KriaColor.failureText, fill: KriaColor.failureSoft)
                }
            }
        }
        .frame(width: 20, height: 20)
        .accessibilityHidden(true)
    }

    private func glyph(_ symbol: String, tint: Color, fill: Color) -> some View {
        Circle().fill(fill)
            .overlay(Image(systemName: symbol).font(.system(size: 10, weight: .bold)).foregroundStyle(tint))
    }
}

private struct GuessedNamesRow: View {
    let labels: [InferredLabel]
    let correct: (InferredLabel) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Guessed names").kriaType(.label).foregroundStyle(KriaColor.mutedInk)
            PlanChipFlow(spacing: 8) {
                ForEach(Array(labels.enumerated()), id: \.offset) { offset, label in
                    Button { correct(label) } label: {
                        HStack(spacing: 8) {
                            Text(label.chipLabel).kriaType(.button).foregroundStyle(KriaColor.ink)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                            Image(systemName: "pencil").font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(KriaColor.mutedInk)
                        }
                        .padding(.horizontal, 18).padding(.vertical, 8)
                        .frame(minHeight: 44)
                        .background(KriaColor.fill, in: Capsule())
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(label.guessSentence)
                    .accessibilityHint("Starts a correction in the message box")
                    .accessibilityIdentifier("guessed-name-\(offset)")
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("guessed-names")
    }
}

extension ChatSubmission {
    /// True while the message is only the opening of a guessed-name correction ("Clip 4 isn't X, it's ")
    /// with nothing after it: the creator is mid-sentence, so that is not yet something to send.
    static func isBareCorrectionStub(_ text: String) -> Bool {
        let last = text.split(whereSeparator: \.isNewline).last.map { $0.trimmingCharacters(in: .whitespaces) } ?? ""
        return last.range(of: #"^(Clip [0-9]+|That) isn't .+, it's$"#, options: .regularExpression) != nil
    }
}

extension InferredLabel {
    /// Adds the correction opening to what the creator already typed instead of replacing it.
    func correctionDraft(appendingTo draft: String) -> String {
        let trimmed = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? correctionPrompt : draft.trimmingCharacters(in: .newlines) + "\n" + correctionPrompt
    }
}
