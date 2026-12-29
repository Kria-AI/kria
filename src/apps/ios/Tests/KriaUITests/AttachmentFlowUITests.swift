import XCTest

@MainActor
final class AttachmentFlowUITests: XCTestCase {
    func testMontageMediaSheetScreens() {
        let app = openMontageMediaSheets()
        let attach = app.buttons["chat-attach"]
        let back = app.buttons["attachment-back"]
        XCTAssertEqual(back.label, "Back")
        XCTAssertGreaterThanOrEqual(back.frame.height, 44)
        XCTAssertTrue(back.isHittable); back.tap()
        XCTAssertTrue(app.staticTexts["Add footage"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["Photos play as clips in your montage."].exists)
        XCTAssertTrue(app.staticTexts["Photos and videos"].exists)
        XCTAssertFalse(app.buttons["source-record"].exists)
        capture(app, "01-add-footage")
        app.buttons["attachment-next"].tap()
        XCTAssertTrue(app.staticTexts["Your song"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["You’ve added 1 clip, the most for this edit."].exists)
        capture(app, "02-songs")
        app.buttons["song-continue"].tap()
        XCTAssertTrue(app.staticTexts["Add overlays"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["generate-image"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["Optional photos and supporting clips can add context to your video."].exists)
        capture(app, "03-overlays")
        XCTAssertTrue(back.isHittable); back.tap()
        XCTAssertTrue(app.staticTexts["Your song"].waitForExistence(timeout: 10))
        app.buttons["attachment-close"].tap()
        XCTAssertTrue(attach.waitForExistence(timeout: 10))
    }

    func testMontageSavedUploadsEmptyStateOffersPhotosWithoutReuseCopy() {
        let app = openMontageSavedUploads()
        XCTAssertTrue(app.staticTexts["No saved uploads yet"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Choose photos or videos from Photos or Files."].exists)
        XCTAssertFalse(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "will appear here for reuse")).firstMatch.exists)
        let photos = app.buttons["Choose from Photos"]
        XCTAssertTrue(photos.exists)
        capture(app, "06-montage-saved-uploads-empty")
        app.buttons["saved-uploads-cancel"].tap()
        XCTAssertTrue(app.buttons["montage-footage-upload"].waitForExistence(timeout: 10))
    }

    func testMontageSavedPhotoRelinkNamesTheOriginalPhotoOrVideo() {
        let app = openMontageSavedUploads(brokenSavedPhoto: true)
        let photo = app.buttons["saved-upload-tile-AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"]
        XCTAssertTrue(photo.waitForExistence(timeout: 10)); photo.tap()
        let error = app.staticTexts["saved-uploads-error"]
        XCTAssertTrue(error.waitForExistence(timeout: 10))
        XCTAssertTrue(error.label.hasPrefix("Choose the matching original photo or video from Files."))
        XCTAssertFalse(error.label.contains("match the original video"))
        XCTAssertTrue((photo.value as? String)?.hasPrefix("Not selected") == true)
    }

    func testMontageKeepsTheNoticeForAnUnreadableFileWithoutAnUploadRow() {
        let app = openMontageMediaSheets(unreadableFile: true)
        app.buttons["attachment-back"].tap()
        let footage = app.scrollViews["attachment-step-footage"]
        let notice = footage.staticTexts["Selected item: This file couldn’t be read. Try Files or choose it again."]
        XCTAssertTrue(notice.waitForExistence(timeout: 10))
        XCTAssertFalse(footage.buttons["Retry"].exists)
        footage.buttons["Dismiss"].tap()
        XCTAssertTrue(notice.waitForNonExistence(timeout: 5))
    }

    private func openMontageSavedUploads(brokenSavedPhoto: Bool = false) -> XCUIApplication {
        let app = openMontageMediaSheets(brokenSavedPhoto: brokenSavedPhoto)
        app.buttons["attachment-back"].tap()
        app.buttons["montage-footage-upload"].tap()
        let saved = app.buttons["saved-uploads-open"]
        XCTAssertTrue(saved.waitForExistence(timeout: 10)); saved.tap()
        return app
    }

    func testMixedMontageFootageConfirmsOnceAndKeepsSuccessfulPicksInOrder() {
        // The unit tests can leave iOS's Photos question open on the simulator this test gets. XCTest answers an open
        // question with "Don't Allow", and every retry then gets Apple's picker instead of Kria's gallery. So ask
        // afresh, and allow it.
        XCUIApplication().resetAuthorizationStatus(for: .photos)
        addUIInterruptionMonitor(withDescription: "Photos access") { alert in
            guard alert.buttons.count == 3 else { return false }
            alert.buttons.element(boundBy: 1).tap()
            return true
        }
        let app = openMontageMediaSheets(mixedImport: true)
        app.buttons["attachment-back"].tap()
        let upload = app.buttons["montage-footage-upload"]
        let photos = app.buttons["upload-source-photos"]
        let confirm = app.buttons["photos-picker-done"]
        let cancel = app.buttons["gallery-cancel"]
        func openPhotos() {
            XCTAssertTrue(upload.waitForExistence(timeout: 10)); upload.tap()
            XCTAssertTrue(photos.waitForExistence(timeout: 10)); photos.tap()
            let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
            let end = Date().addingTimeInterval(30)
            while !confirm.exists, Date() < end {
                if prompt.exists, prompt.buttons.count == 3 { prompt.buttons.element(boundBy: 1).tap() }
                RunLoop.current.run(until: Date().addingTimeInterval(0.2))
            }
            XCTAssertTrue(confirm.exists)
        }
        func tiles(_ label: String) -> XCUIElementQuery {
            app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND label BEGINSWITH %@", "gallery-tile-", label))
        }
        openPhotos()
        XCTAssertFalse(app.buttons["gallery-record"].exists)
        let photo = tiles("Photo").firstMatch
        XCTAssertTrue(photo.waitForExistence(timeout: 10)); photo.tap()
        cancel.tap()
        XCTAssertTrue(upload.waitForExistence(timeout: 10))
        XCTAssertFalse(app.staticTexts["audit-good.png"].exists)
        openPhotos()
        let video = tiles("Video,").firstMatch
        XCTAssertTrue(video.exists)
        XCTAssertEqual(photo.value as? String, "Not selected")
        photo.tap(); video.tap(); tiles("Photo").element(boundBy: 1).tap(); tiles("Video,").element(boundBy: 1).tap()
        XCTAssertEqual(photo.value as? String, "Selected, 1")
        XCTAssertEqual(video.value as? String, "Selected, 2")
        XCTAssertEqual(confirm.label, "Add 4 items")
        capture(app, "04-mixed-gallery-confirmation")
        confirm.tap()
        XCTAssertTrue(app.staticTexts["footage-selection-message"].waitForExistence(timeout: 10))
        let photoRow = app.buttons["Remove audit-good.png"]
        XCTAssertTrue(photoRow.waitForExistence(timeout: 35))
        let addedVideo = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@ AND NOT label IN %@", "Remove ", ["Remove sample.mov", "Remove audit-good.png"]))
        XCTAssertTrue(addedVideo.firstMatch.waitForExistence(timeout: 25))
        XCTAssertEqual(addedVideo.count, 1)
        XCTAssertLessThan(photoRow.frame.minY, addedVideo.firstMatch.frame.minY)
        let footage = app.scrollViews["attachment-step-footage"]
        let failed = footage.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "Upload failed")).firstMatch
        XCTAssertTrue(failed.waitForExistence(timeout: 20))
        XCTAssertFalse(footage.staticTexts.containing(NSPredicate(format: "label BEGINSWITH %@", "audit-fail.png:")).firstMatch.exists)
        XCTAssertFalse(footage.buttons["Retry attach"].exists)
        capture(app, "05-mixed-footage-after-add")
        XCTAssertEqual(footage.buttons.matching(identifier: "Retry").count, 1)
        footage.buttons["Retry"].tap()
        XCTAssertTrue(app.buttons["Remove audit-fail.png"].waitForExistence(timeout: 15))
        XCTAssertFalse(failed.exists)
        XCTAssertFalse(app.staticTexts["Kria couldn’t complete that request."].exists)
        app.buttons["attachment-next"].tap()
        XCTAssertTrue(app.staticTexts["Your song"].waitForExistence(timeout: 10))
        app.buttons["attachment-back"].tap()
        XCTAssertTrue(photoRow.waitForExistence(timeout: 10))
        // The picked photos also show in the chat, in the order they were picked among the videos. The strip there names
        // no files (#2798), but a photo's tile carries the server's id, which its row here carries too.
        func photoID(_ name: String) -> String? {
            let prefix = "visual-row-"
            let rows = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@", prefix))
                .containing(NSPredicate(format: "label == %@", "Remove \(name)")).allElementsBoundByIndex
            return ([app.buttons["Remove \(name)"]] + rows).map(\.identifier).first { $0.hasPrefix(prefix) }.map { String($0.dropFirst(prefix.count)) }
        }
        guard let goodID = photoID("audit-good.png"), let retriedID = photoID("audit-fail.png") else {
            return XCTFail("each photo's Add media row carries its id\n\(app.debugDescription)")
        }
        XCTAssertNotEqual(goodID, retriedID)
        app.buttons["attachment-close"].tap()
        let chatPhoto = app.descendants(matching: .any)["chat-photo-\(goodID)"].firstMatch
        XCTAssertTrue(chatPhoto.waitForExistence(timeout: 20), "picked photos appear in the chat")
        let retriedPhoto = app.descendants(matching: .any)["chat-photo-\(retriedID)"].firstMatch
        XCTAssertTrue(retriedPhoto.exists, "so does the photo that needed Retry")
        XCTAssertEqual([chatPhoto.label, retriedPhoto.label], ["Photo", "Photo"], "both are ready, neither failed nor still preparing")
        let addedVideos = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@ AND NOT identifier CONTAINS %@", "chat-media-", "fixture-"))
        XCTAssertEqual(Set(addedVideos.allElementsBoundByIndex.map(\.identifier)).count, 1, "the one video that was added, next to the fixture's own media")
        let chatVideo = addedVideos.firstMatch
        XCTAssertLessThan(chatPhoto.frame.minX, chatVideo.frame.minX)
        XCTAssertLessThan(chatVideo.frame.minX, retriedPhoto.frame.minX)
        XCTAssertEqual(chatPhoto.frame.midY, chatVideo.frame.midY, accuracy: 1, "one strip, read left to right")
        XCTAssertEqual(chatVideo.frame.midY, retriedPhoto.frame.midY, accuracy: 1)
        capture(app, "07-mixed-photos-in-chat")
    }

    /// KRI-1924 for a montage photo. Two picks: one photo is added, the other is turned down and waits for Retry.
    /// Failure modes: the failed photo moves above the first message when Kria is opened again, without a connection or
    /// with one; the added photo leaves its place.
    func testFailedPhotoKeepsItsPlaceWhenKriaIsClosedAndReopened() {
        continueAfterFailure = false
        XCUIApplication().resetAuthorizationStatus(for: .photos)
        let app = openMontageMediaSheets(mixedImport: true, keptAcrossLaunches: UUID().uuidString)
        app.buttons["attachment-back"].tap()
        XCTAssertTrue(app.buttons["montage-footage-upload"].waitForExistence(timeout: 10)); app.buttons["montage-footage-upload"].tap()
        XCTAssertTrue(app.buttons["upload-source-photos"].waitForExistence(timeout: 10)); app.buttons["upload-source-photos"].tap()
        let confirm = app.buttons["photos-picker-done"]
        let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        let end = Date().addingTimeInterval(40)
        while !confirm.exists, Date() < end {
            if prompt.exists, prompt.buttons.count == 3 { prompt.buttons.element(boundBy: 1).tap() }
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
        }
        let photos = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND label BEGINSWITH %@", "gallery-tile-", "Photo"))
        XCTAssertTrue(photos.firstMatch.waitForExistence(timeout: 10))
        photos.element(boundBy: 0).tap(); photos.element(boundBy: 1).tap()
        XCTAssertEqual(confirm.label, "Add 2 items")
        confirm.tap()
        let footage = app.scrollViews["attachment-step-footage"]
        XCTAssertTrue(footage.buttons["Retry"].waitForExistence(timeout: 35), app.debugDescription)
        XCTAssertTrue(app.buttons["Remove audit-good.png"].waitForExistence(timeout: 20))
        app.buttons["attachment-close"].tap()
        XCTAssertTrue(footage.waitForNonExistence(timeout: 10))

        let failed = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "media-strip-retry-"))
        XCTAssertTrue(failed.firstMatch.waitForExistence(timeout: 20), app.debugDescription)
        let before = app.settledChatOrder(), tile = failed.firstMatch.identifier
        capture(app, "photo-before-closing")
        XCTAssertEqual(before, ["Kria: What are we making?", "You: Let’s make a montage", "2 clips · 1 video, 1 photo"])

        continueAfterFailure = true
        for offline in [true, false] {
            app.reopen(offline: offline)
            XCTAssertTrue(failed.firstMatch.waitForExistence(timeout: 30), app.debugDescription)
            let after = app.settledChatOrder()
            capture(app, "photo-reopened-\(offline ? "offline" : "online")")
            // Without a connection the chat does not know the edit's photos, so the added one is not counted (as today).
            XCTAssertEqual(after, before.dropLast() + [offline ? "1 clip · 1 video" : "2 clips · 1 video, 1 photo"], "offline: \(offline)")
            XCTAssertEqual(failed.allElementsBoundByIndex.map(\.identifier), [tile], "offline: \(offline)")
        }
    }

    func testMontageSongUploadOpensAudioSources() {
        let app = openMontageMediaSheets(attachedSong: false)
        XCTAssertTrue(app.staticTexts["From Files"].exists)
        XCTAssertTrue(app.staticTexts["song-rights-note"].exists)
        capture(app, "02b-songs-upload")
        app.buttons["source-upload"].tap()
        XCTAssertTrue(app.buttons["upload-source-files"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["upload-source-photos"].exists)
    }

    private func openMontageMediaSheets(mixedImport: Bool = false, attachedSong: Bool = true, brokenSavedPhoto: Bool = false, unreadableFile: Bool = false, keptAcrossLaunches server: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"] + (mixedImport ? ["-ui-testing-seed-photo-video", "-ui-testing-seed-photo-videos", "-ui-testing-mixed-montage-photos"] : [])
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v2"
        app.launchEnvironment["KRIA_CHAT_DEVICE_RENDER"] = "ready"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA_DURATION"] = "4"
        if attachedSong { app.launchEnvironment["KRIA_CHAT_SONG_RANGE"] = "1" }
        else { app.launchEnvironment["KRIA_CHAT_SONG_ORDER"] = "list" }
        app.launchEnvironment["KRIA_GENERATED_MEDIA"] = "1"
        app.launchEnvironment["KRIA_CHAT_MONTAGE_MEDIA_AUDIT"] = "1"
        if brokenSavedPhoto { app.launchEnvironment["KRIA_CHAT_MONTAGE_SAVED_RELINK"] = "1" }
        if unreadableFile { app.launchEnvironment["KRIA_CHAT_FIXTURE_UPLOAD_FAILURE"] = "1" }
        if mixedImport {
            app.launchEnvironment["KRIA_CHAT_UPLOADS_LAND"] = "1"
            app.launchEnvironment["KRIA_CHAT_MONTAGE_MAX_CLIPS"] = "2"
            app.launchEnvironment["KRIA_SEED_PHOTO_VIDEO_COUNT"] = "2"
        }
        if let server {
            app.launchArguments.append("-perf-reset")
            app.launchEnvironment["KRIA_PERF_DISK_STORE"] = "1"
            app.launchEnvironment["KRIA_GENERATED_MEDIA_PERSIST"] = server
            app.launchEnvironment["KRIA_CHAT_FORMAT_PROMPT"] = "1"
        }
        app.launch()
        let projects = app.buttons["Open projects"]
        XCTAssertTrue(projects.waitForExistence(timeout: 20)); projects.tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 10))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 20), .completed)
        newChat.tap()
        XCTAssertTrue(app.staticTexts["What are we making?"].waitForExistence(timeout: 15))
        app.chooseFormat("montage")
        let attach = app.buttons["chat-attach"]
        XCTAssertTrue(attach.waitForExistence(timeout: 10)); attach.tap()
        XCTAssertFalse(app.buttons["attach-record"].exists)
        let song = app.buttons["attach-song"]
        XCTAssertTrue(song.waitForExistence(timeout: 10)); song.tap()
        XCTAssertTrue(app.buttons[attachedSong ? "song-continue" : "song-skip"].waitForExistence(timeout: 10))
        return app
    }

    func testNarratedAttachmentsSwipeAndRequireExplicitAudioChoice() {
        let app = launchAttachments()
        XCTAssertTrue(app.staticTexts["Add footage"].waitForExistence(timeout: 5))
        app.scrollViews["attachment-step-footage"].swipeLeft()
        XCTAssertTrue(app.buttons["voiceover-record"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["voiceover-upload"].exists)
        XCTAssertFalse(app.buttons["attachment-next"].exists, "Voiceover needs a deliberate choice")
        capture(app, "Voiceover start")
        app.scrollViews["attachment-step-voiceover"].swipeRight()
        XCTAssertTrue(app.buttons["source-upload"].waitForExistence(timeout: 5))
        app.buttons["attachment-next"].tap()
        XCTAssertTrue(app.buttons["voiceover-skip"].waitForExistence(timeout: 5))
        app.buttons["voiceover-skip"].tap()
        XCTAssertTrue(app.staticTexts["Add overlays"].waitForExistence(timeout: 5))
        capture(app, "Overlays after footage audio choice")
        app.buttons["attachment-done"].tap()
        XCTAssertTrue(app.buttons["Attach footage"].waitForExistence(timeout: 5))
    }

    func testImportedVoiceoverReviewsTimingAndPlaybackBeforeUpload() {
        let app = launchAttachments(review: "1", duration: "3")
        app.buttons["attachment-next"].tap()
        XCTAssertTrue(app.buttons["voiceover-play"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Review voiceover"].exists)
        let warning = app.descendants(matching: .any)["voiceover-duration-warning"].firstMatch
        XCTAssertTrue(warning.waitForExistence(timeout: 5), "Six-second narration must warn against three-second footage")
        XCTAssertTrue(app.buttons["voiceover-use"].isEnabled, "Long voiceovers remain a creator choice")
        XCTAssertTrue(app.buttons["voiceover-choose-another"].isHittable, "Review controls fit the expanded attachment sheet")
        app.buttons["voiceover-play"].tap()
        XCTAssertTrue(app.buttons["voiceover-play"].label.localizedCaseInsensitiveContains("pause"))
        let progressed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "NOT (label BEGINSWITH %@)", "0:00 /"), object: app.staticTexts["voiceover-playback-time"])
        XCTAssertEqual(XCTWaiter.wait(for: [progressed], timeout: 4), .completed)
        app.buttons["voiceover-play"].tap()
        capture(app, "Imported voiceover longer than footage")
        // Opening and listening must not enqueue the file. The offline transport
        // rejects reservations, so any premature enqueue would show an error.
        XCTAssertFalse(app.staticTexts["voiceover-upload-error"].exists)
        app.buttons["attachment-close"].tap()
        XCTAssertTrue(app.buttons["Discard recording"].waitForExistence(timeout: 3))
        // Compact confirmation popovers omit their cancel button on newer
        // iOS versions; tapping outside is the native keep-recording action.
        if app.buttons["Keep recording"].exists { app.buttons["Keep recording"].tap() }
        else if app.buttons["Cancel"].exists { app.buttons["Cancel"].tap() }
        else {
            app.otherElements["PopoverDismissRegion"]
                .coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.2)).tap()
        }
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.buttons["Discard recording"])
        XCTAssertEqual(XCTWaiter.wait(for: [dismissed], timeout: 3), .completed)
        XCTAssertTrue(app.buttons["voiceover-use"].waitForExistence(timeout: 3))
        app.buttons["voiceover-use"].tap()
        XCTAssertTrue(app.staticTexts["voiceover-upload-error"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["voiceover-play"].exists, "Failed upload preserves the local take")
        XCTAssertTrue(app.buttons["voiceover-use"].isEnabled, "The same take can be retried")
    }

    func testExistingVoiceoverKeepsItsCapacityAndContinueChoice() {
        for state in ["attached", "preparing"] {
            let app = launchAttachments(existingVoiceover: state)
            app.buttons["attachment-next"].tap()
            let record = app.buttons["voiceover-record"]
            XCTAssertTrue(record.waitForExistence(timeout: 5))
            XCTAssertFalse(record.isEnabled, "An attached or preparing voiceover occupies the single audio slot")
            if state == "attached" {
                app.buttons["Remove existing-voiceover.m4a"].tap()
                XCTAssertTrue(app.staticTexts["attachment-removal-error"].waitForExistence(timeout: 5))
                XCTAssertFalse(record.isEnabled, "A failed removal must keep the audio slot occupied")
            }
            XCTAssertFalse(app.buttons["voiceover-skip"].exists, "Do not claim to use footage audio while keeping a voiceover")
            let next = app.buttons["Continue with voiceover"]
            XCTAssertTrue(next.isHittable)
            next.tap()
            XCTAssertTrue(app.staticTexts["Add overlays"].waitForExistence(timeout: 5))
            app.terminate()
        }
    }

    private func launchAttachments(review: String? = nil, duration: String? = nil, existingVoiceover: String? = nil) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-ui-testing-chat"]
        app.launchEnvironment["KRIA_CHAT_CREATION_FLOW"] = "v1"
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA"] = "1"
        if existingVoiceover == "attached" {
            app.launchEnvironment["KRIA_CHAT_FIXTURE_VOICEOVER"] = "1"
            app.launchEnvironment["KRIA_CHAT_REMOVE_MEDIA_FAILURE"] = "1"
        }
        if existingVoiceover == "preparing" { app.launchEnvironment["KRIA_VOICEOVER_PREPARING_FIXTURE"] = "1" }
        app.launchEnvironment["KRIA_VOICEOVER_REVIEW_FIXTURE"] = review
        app.launchEnvironment["KRIA_CHAT_FIXTURE_MEDIA_DURATION"] = duration
        app.launch()
        XCTAssertTrue(app.buttons["Open projects"].waitForExistence(timeout: 20))
        app.buttons["Open projects"].tap()
        let newChat = app.buttons["drawer-new-chat"]
        XCTAssertTrue(newChat.waitForExistence(timeout: 5))
        let enabled = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: newChat)
        XCTAssertEqual(XCTWaiter.wait(for: [enabled], timeout: 20), .completed)
        newChat.tap()
        app.chooseFormat("narrated")
        // With a clip attached the stage has no Upload row; the composer's + is the way in. Add voiceover opens
        // Add media on the voiceover step, and one swipe back is the footage step.
        let attach = app.buttons["chat-attach"]
        XCTAssertTrue(attach.waitForExistence(timeout: 10))
        attach.tap()
        let voiceover = app.buttons["attach-voiceover"]
        XCTAssertTrue(voiceover.waitForExistence(timeout: 5))
        voiceover.tap()
        let voiceoverStep = app.scrollViews["attachment-step-voiceover"]
        XCTAssertTrue(voiceoverStep.waitForExistence(timeout: 10))
        voiceoverStep.swipeRight()
        XCTAssertTrue(app.buttons["attachment-next"].waitForExistence(timeout: 5))
        return app
    }

    private func capture(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
