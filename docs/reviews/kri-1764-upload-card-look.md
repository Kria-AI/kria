# KRI-1764: Talking upload card keeps the recorded background

Acceptance and failure modes, written before the code. Tests: `Tests/KriaTests/TalkingTakeLookTests.swift` (the picture) and the KRI-1764 section of `Tests/KriaTests/BackgroundUploadRetryTests.swift` (the upload queue).

Acceptance (what the creator sees): after Use take on a Talk to Camera take filmed in front of a photo or video
background, every upload card for that take (chat pending row, Footage card, Add media sheet) shows the speaker over
that background, or a neutral placeholder with progress until that picture exists. It never shows a frame of the raw
camera file while the upload is in flight. The file uploaded is unchanged (raw take). A take with no background
keeps the raw-frame thumbnail it has today.

Ways it can go wrong:
1. The upload queue writes its own raw-frame thumbnail (from the take or its staged copy) before, after, or instead
   of the composite, so the card flashes raw footage. (Clips: from the staged copy; visuals: from the file.)
2. A relaunch mid-preparation resumes the upload and regenerates the raw-frame thumbnail because the drawn picture
   is not remembered across the relaunch.
3. The composite cannot be made (background file gone, unreadable photo, video with no frame, take unreadable,
   Vision error): it must leave no thumbnail (placeholder), never fall back to the raw frame, and never block or
   fail the upload.
4. Drawing the composite delays Use take or the upload (awaited in the enqueue path).
5. The composite is wrong: mask inverted (background drawn over the speaker), mirrored relative to the saved video,
   upside down / sideways (track transform ignored), background stretched instead of cover-fit, mask misaligned with
   the frame.
6. A video background is drawn from the wrong moment or a black first frame; a paused take uses the picked video
   instead of the take-length movie it was filmed with.
7. The upload is cancelled / fails / is un-chosen while the composite is being drawn: a late write leaves an orphan
   thumbnail (or resurrects one that was discarded).
8. The upload attaches before the composite is ready: attach generates the poster from the raw file and the late
   composite is written to a record nobody reads.
9. No-background take (negative control): the card must still get the raw-frame thumbnail as before.
10. The background feature is off (take.speakerBackground == nil): unchanged.
