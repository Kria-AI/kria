import SwiftUI
import UIKit
import XCTest
@testable import Kria

/// Acceptance checks for the five-item chat upgrade: count copy, strip and carousel layout,
/// header pill hit area, selectionSoft bubbles, and zero "Have a look" rows.
@MainActor
final class ChatFiveItemUpgradeTests: XCTestCase {
    func testClipCountCaptionUsesTheExactTotalAndBreakdown() {
        XCTAssertEqual(ChatMediaCountCopy.caption(videoCount: 4, photoCount: 15), "19 clips · 4 videos, 15 photos")
        XCTAssertEqual(ChatMediaCountCopy.caption(videoCount: 1, photoCount: 0), "1 clip · 1 video")
        XCTAssertEqual(ChatMediaCountCopy.caption(videoCount: 0, photoCount: 1), "1 clip · 1 photo")
        XCTAssertEqual(ChatMediaCountCopy.caption(videoCount: 3, photoCount: 0), "3 clips · 3 videos")
        XCTAssertEqual(ChatMediaCountCopy.videoBadge(durationS: nil), "Video")
        let mixed = [
            ChatMediaStripItem(id: "v1", kind: .video, durationS: 8, accessibilityID: "chat-media-v1", thumbnail: AnyView(Color.clear)),
            ChatMediaStripItem(id: "p1", kind: .photo, durationS: nil, accessibilityID: "chat-photo-p1", thumbnail: AnyView(Color.clear)),
            ChatMediaStripItem(id: "p2", kind: .photo, durationS: nil, accessibilityID: "chat-photo-p2", thumbnail: AnyView(Color.clear), phase: .failed("Failed")),
        ]
        XCTAssertEqual(ChatMediaCountCopy.caption(for: mixed), "2 clips · 1 video, 1 photo")
        XCTAssertEqual(ChatMediaCountCopy.videoBadge(durationS: 12), "0:12")
        XCTAssertEqual(ChatMediaCountCopy.videoBadge(durationS: 75), "1:15")
    }

    /// KRI-1916: with 5 of 8 uploads failed the strip read "8 clips", because a failed upload was drawn as one still on
    /// its way. Failure modes: a failed upload counts as a clip; it stays failed once Retry put it back in progress; a
    /// clip that is not reserved yet (no record) reads as failed.
    func testAFailedUploadIsNotCountedUntilRetryPutsItBackInProgress() {
        func record(failed: Bool?) -> UploadRecoveryRecord {
            UploadRecoveryRecord(
                id: UUID(), projectID: UUID(), localFilePath: "/tmp/kri-1916.mov", filename: "clip.mov", source: .photos,
                purpose: .cloudRenderSource, taskIdentifier: -1, retryCount: 0, uploadFailed: failed
            )
        }
        func video(_ id: String, _ phase: ChatMediaStripItem.Phase) -> ChatMediaStripItem {
            ChatMediaStripItem(id: id, kind: .video, durationS: nil, accessibilityID: id, thumbnail: AnyView(Color.clear), phase: phase)
        }
        XCTAssertEqual(ChatMediaStripItem.Phase.upload(record(failed: true), progress: 0.4), .failed("Upload failed"))
        XCTAssertEqual(ChatMediaStripItem.Phase.upload(record(failed: nil), progress: 0.4), .uploading(0.4))
        XCTAssertEqual(ChatMediaStripItem.Phase.upload(nil, progress: nil), .preparing)

        let ready = (0..<3).map { video("ready-\($0)", .ready) }
        let failed = (0..<5).map { video("failed-\($0)", .upload(record(failed: true), progress: nil)) }
        XCTAssertEqual(ChatMediaCountCopy.caption(for: ready + failed), "3 clips · 3 videos")
        let retried = (0..<5).map { video("retried-\($0)", .upload(record(failed: nil), progress: nil)) }
        XCTAssertEqual(ChatMediaCountCopy.caption(for: ready + retried), "8 clips · 8 videos")
    }

    func testMediaStripLayoutMatchesTheUnboxedThumbnailSpec() {
        XCTAssertEqual(ChatMediaStripLayout.thumbWidth, 44)
        XCTAssertEqual(ChatMediaStripLayout.thumbHeight, 58)
        XCTAssertEqual(ChatMediaStripLayout.cornerRadius, 8)
        XCTAssertEqual(ChatMediaStripLayout.gap, 6)
        XCTAssertGreaterThanOrEqual(ChatMediaStripLayout.plusHit, 44)
    }

    func testStyleCarouselShowsThreeAndAHalfCardsOnA393PointPhone() {
        XCTAssertEqual(ChatStyleCarouselLayout.cardWidth, 96)
        XCTAssertEqual(ChatStyleCarouselLayout.cardHeight, 128)
        XCTAssertEqual(ChatStyleCarouselLayout.cornerRadius, 12)
        XCTAssertEqual(ChatStyleCarouselLayout.gap, 8)
        let visible = ChatStyleCarouselLayout.visibleCardCount(viewportWidth: 393)
        XCTAssertEqual(visible, 3.5, accuracy: 0.15)
    }

    func testTextDesignQuestionsUseTheStyleCarousel() throws {
        let question = try XCTUnwrap(ChoiceQuestion.parse(payload: [
            "choice_question": .object([
                "version": .number(1),
                "question_id": .string("design-q"),
                "kind": .string("text_design"),
                "options": .array([
                    .object(["key": .string("A1"), "label": .string("Editorial serif"), "recommended": .bool(true)]),
                    .object(["key": .string("A2"), "label": .string("Bold labels")]),
                    .object(["key": .string("A3"), "label": .string("Centred display serif")]),
                    .object(["key": .string("B1"), "label": .string("Word pop")]),
                ]),
            ]),
        ]))
        XCTAssertTrue(question.usesStyleCarousel)
        XCTAssertFalse(question.tileAnswers)
        XCTAssertEqual(ChatStyleCarouselLayout.fallbackSample(label: "Editorial serif"), "Editorial serif")
        XCTAssertEqual(ChatStyleCarouselLayout.fallbackSample(label: "  "), "Your title")
    }

    func testStyleCarouselHasNoConfirmOrTypeMyOwnButtons() throws {
        let restore = try enableAccessibilityAutomation()
        defer { restore() }

        let question = try XCTUnwrap(ChoiceQuestion.parse(payload: [
            "choice_question": .object([
                "version": .number(1),
                "question_id": .string("design-q"),
                "kind": .string("text_design"),
                "allow_free_text": .bool(true),
                "options": .array([
                    .object(["key": .string("A1"), "label": .string("Editorial serif"), "recommended": .bool(true)]),
                    .object(["key": .string("A2"), "label": .string("Bold labels")]),
                ]),
            ]),
        ]))
        let labels = accessibilityLabels(rendering: ChatStyleCarousel(
            question: question, projectID: nil, isSending: false, submit: { _, _ in }
        ))
        XCTAssertFalse(labels.contains { $0.localizedCaseInsensitiveContains("Use ") }, labels.joined(separator: " | "))
        XCTAssertFalse(labels.contains { $0.localizedCaseInsensitiveContains("Type my own") }, labels.joined(separator: " | "))
        XCTAssertFalse(labels.contains { $0.localizedCaseInsensitiveContains("Away days") }, labels.joined(separator: " | "))
        XCTAssertTrue(labels.contains { $0.localizedCaseInsensitiveContains("Editorial serif") }, labels.joined(separator: " | "))
    }

    func testHeaderFormatPillKeepsCompactLayoutAndAFortyFourPointHitArea() {
        XCTAssertEqual(FormatHeaderPillLayout.visualHeight, 26)
        XCTAssertEqual(FormatHeaderPillLayout.hitExtent, 44)

        let measure = UIHostingController(rootView: FormatHeaderPill(format: .montage, change: {}))
        measure.view.bounds = CGRect(x: 0, y: 0, width: 160, height: 60)
        measure.view.layoutIfNeeded()
        let size = measure.sizeThatFits(in: CGSize(width: 160, height: 60))
        XCTAssertGreaterThanOrEqual(size.width, 44)
        XCTAssertEqual(size.height, FormatHeaderPillLayout.visualHeight, accuracy: 1)
        XCTAssertLessThan(size.height, 44, "the pill's layout height stays compact")

        let host = UIHostingController(rootView:
            VStack(spacing: 0) {
                Color.clear.frame(height: FormatHeaderPillLayout.hitOutset)
                FormatHeaderPill(format: .montage, change: {})
                Color.clear.frame(height: FormatHeaderPillLayout.hitOutset)
            }
            .frame(width: 120, height: FormatHeaderPillLayout.hitExtent)
        )
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 120, height: 44))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.frame = window.bounds
        host.view.layoutIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        XCTAssertNotNil(host.view.hitTest(CGPoint(x: 60, y: 2), with: nil), "hit area extends above the 26pt capsule")
        XCTAssertNotNil(host.view.hitTest(CGPoint(x: 60, y: 42), with: nil), "hit area extends below the 26pt capsule")
    }

    func testFailedPhotoShowsRetryAndIsExcludedFromTheReadyCount() throws {
        let restore = try enableAccessibilityAutomation()
        defer { restore() }

        var retries = 0
        let items = [
            ChatMediaStripItem(id: "ready-video", kind: .video, durationS: 8, accessibilityID: "chat-media-ready-video",
                               thumbnail: AnyView(KriaColor.fill)),
            ChatMediaStripItem(id: "failed-photo", kind: .photo, durationS: nil, accessibilityID: "chat-photo-failed-photo",
                               thumbnail: AnyView(KriaColor.fill), phase: .failed("Failed"), retry: { retries += 1 }),
            ChatMediaStripItem(id: "uploading-photo", kind: .photo, durationS: nil, accessibilityID: "chat-upload-uploading-photo",
                               thumbnail: AnyView(KriaColor.fill), phase: .uploading(0.4)),
        ]
        XCTAssertEqual(ChatMediaCountCopy.caption(for: items), "2 clips · 1 video, 1 photo")

        let host = UIHostingController(rootView: ChatMediaStrip(items: items, showsAdd: false))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 393, height: 160))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.4))

        let labels = collectLabels(host.view)
        XCTAssertTrue(labels.contains { $0.localizedCaseInsensitiveContains("Failed") }, labels.joined(separator: " | "))
        XCTAssertTrue(labels.contains { $0.localizedCaseInsensitiveContains("Uploading") || $0.localizedCaseInsensitiveContains("Preparing") },
                      labels.joined(separator: " | "))
        XCTAssertTrue(
            activateAccessibility(identifier: "media-strip-retry-failed-photo", in: host.view)
                || activateAccessibility(label: "Photo, Failed", in: host.view),
            "Retry stays reachable on the failed tile: \(labels.joined(separator: " | "))"
        )
        XCTAssertEqual(retries, 1)
        XCTAssertFalse(labels.contains { $0 == "Remove" }, "this fixture has no remove action")
    }

    func testRenderingStripOmitsTheVoiceOverRemoveAction() throws {
        let restore = try enableAccessibilityAutomation()
        defer { restore() }

        let items = [
            ChatMediaStripItem(id: "clip", kind: .video, durationS: 4, accessibilityID: "chat-media-clip",
                               thumbnail: AnyView(KriaColor.fill), remove: nil),
        ]
        let labels = accessibilityLabels(rendering: ChatMediaStrip(items: items, showsAdd: false))
        XCTAssertFalse(labels.contains { $0 == "Remove" }, labels.joined(separator: " | "))
    }

    func testCreatorAndAnsweredBubblesUseSelectionSoft() {
        var red: CGFloat = 0, green: CGFloat = 0, blue: CGFloat = 0, alpha: CGFloat = 0
        XCTAssertTrue(UIColor(KriaColor.selectionSoft).getRed(&red, green: &green, blue: &blue, alpha: &alpha))
        XCTAssertEqual(red, 0xEB / 255, accuracy: 0.002)
        XCTAssertEqual(green, 0xF3 / 255, accuracy: 0.002)
        XCTAssertEqual(blue, 0xFF / 255, accuracy: 0.002)
        XCTAssertEqual(alpha, 1, accuracy: 0.002)
        var fillRed: CGFloat = 0, fillGreen: CGFloat = 0, fillBlue: CGFloat = 0, fillAlpha: CGFloat = 0
        XCTAssertTrue(UIColor(KriaColor.fill).getRed(&fillRed, green: &fillGreen, blue: &fillBlue, alpha: &fillAlpha))
        XCTAssertFalse(abs(red - fillRed) < 0.002 && abs(green - fillGreen) < 0.002 && abs(blue - fillBlue) < 0.002)
    }

    func testUncheckedHaveALookReceiptsStayOutOfTheChatStream() {
        let unchecked = RequirementReceiptItem(json: .object([
            "requirement_id": .string("look-1"),
            "status": .string("partial"),
            "verification": .string("unchecked"),
            "reason": .string("I can't verify this one automatically yet."),
        ]))!
        let done = RequirementReceiptItem(json: .object([
            "requirement_id": .string("done-1"),
            "status": .string("met"),
            "reason": .string("Checked in the video."),
        ]))!
        let look = ReplyDetailSection(json: .object([
            "kind": .string("look"),
            "title": .string("Have a look"),
            "lines": .array([.string("Photos full screen")]),
        ]))!
        let presentation = ReplyDetailsPresentation(receipts: [unchecked, done], sections: [look])
        XCTAssertFalse(presentation.visibleReceipts.contains(where: \.isUnchecked))
        XCTAssertFalse(presentation.hiddenReceipts.contains(where: \.isUnchecked))
        XCTAssertTrue(presentation.visibleSections.isEmpty)
        XCTAssertTrue(presentation.hiddenSections.isEmpty)
        XCTAssertEqual(presentation.hiddenReceipts.map(\.requirementID), ["done-1"])
    }

    func testHaveALookRowsAreAbsentFromTheRenderedReply() throws {
        let restore = try enableAccessibilityAutomation()
        defer { restore() }

        let unchecked = RequirementReceiptItem(json: .object([
            "requirement_id": .string("vlog"),
            "status": .string("partial"),
            "verification": .string("unchecked"),
        ]))!
        var message = ChatTranscriptMessage(id: "reply", role: .assistant, content: "The first cut is ready.")
        message.receipts = [unchecked]
        let labels = accessibilityLabels(rendering: ChatMessageRow(message: message, briefSettled: true))
        XCTAssertFalse(labels.contains { $0.localizedCaseInsensitiveContains("Have a look") }, labels.joined(separator: " | "))
    }

    private func enableAccessibilityAutomation() throws -> () -> Void {
        let root = ProcessInfo.processInfo.environment["IPHONE_SIMULATOR_ROOT"] ?? ""
        let library = try XCTUnwrap(dlopen(root + "/usr/lib/libAccessibility.dylib", RTLD_NOW), "libAccessibility is unavailable")
        typealias IsEnabled = @convention(c) () -> Int32
        typealias SetEnabled = @convention(c) (Int32) -> Void
        let isEnabled = unsafeBitCast(try XCTUnwrap(dlsym(library, "_AXSAutomationEnabled")), to: IsEnabled.self)
        let setEnabled = unsafeBitCast(try XCTUnwrap(dlsym(library, "_AXSSetAutomationEnabled")), to: SetEnabled.self)
        let previous = isEnabled()
        setEnabled(1)
        return { setEnabled(previous) }
    }

    private func accessibilityLabels(rendering view: some View) -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 393, height: 852))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.4))
        return collectLabels(host.view)
    }

    private func activateAccessibility(label: String? = nil, identifier: String? = nil, in object: NSObject) -> Bool {
        if let view = object as? UIView {
            let labelMatches = label == nil || view.accessibilityLabel == label
            let identifierMatches = identifier == nil || view.accessibilityIdentifier == identifier
            if labelMatches && identifierMatches && (label != nil || identifier != nil) && view.accessibilityActivate() {
                return true
            }
            for subview in view.subviews where activateAccessibility(label: label, identifier: identifier, in: subview) {
                return true
            }
        }
        let count = object.accessibilityElementCount()
        if count != NSNotFound && count > 0 {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject,
                   activateAccessibility(label: label, identifier: identifier, in: child) {
                    return true
                }
            }
        }
        for child in object.accessibilityElements ?? [] {
            if let child = child as? NSObject, activateAccessibility(label: label, identifier: identifier, in: child) {
                return true
            }
        }
        let labelMatches = label == nil || object.accessibilityLabel == label
        let identifierMatches = identifier == nil || (object as? UIView)?.accessibilityIdentifier == identifier
        if labelMatches && identifierMatches && (label != nil || identifier != nil) {
            return object.accessibilityActivate()
        }
        return false
    }

    private func collectLabels(_ object: NSObject) -> [String] {
        var labels: [String] = []
        if let label = object.accessibilityLabel, !label.isEmpty { labels.append(label) }
        let count = object.accessibilityElementCount()
        if count != NSNotFound && count > 0 {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject {
                    labels.append(contentsOf: collectLabels(child))
                }
            }
        }
        for child in object.accessibilityElements ?? [] {
            if let child = child as? NSObject { labels.append(contentsOf: collectLabels(child)) }
        }
        if let view = object as? UIView {
            for subview in view.subviews { labels.append(contentsOf: collectLabels(subview)) }
        }
        return labels
    }
}
