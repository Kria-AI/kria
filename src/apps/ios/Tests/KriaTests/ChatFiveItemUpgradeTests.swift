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
        XCTAssertEqual(ChatMediaCountCopy.videoBadge(durationS: 12), "0:12")
        XCTAssertEqual(ChatMediaCountCopy.videoBadge(durationS: 75), "1:15")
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
