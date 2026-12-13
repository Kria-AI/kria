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

## Review follow-up (Tadic, Dec 6), written before the change

Ask: reproduce a slow upload with a photo and with a video background and confirm the card never flashes raw
footage; check that the thumbnail wait doesn't delay ordinary uploads.

Found while reading the code: the attach step waited for *any* row picture still being made, so an ordinary clip
(no background) whose own frame was slow to decode held its attach until that frame was written. Before KRI-1764
an ordinary attach never waited: it read a frame itself when the early one wasn't there yet.

Ways it can go wrong:
11. An ordinary upload's attach waits for its early frame (slow decode of a large or odd file), so the clip lands in
    Footage late, or never if the decode hangs. Only a drawn picture may be waited for.
12. The fix for 11 also stops waiting for a drawn picture: the clip then gets a poster read from the raw file and the
    late picture lands on a row nobody reads (8 again).
13. During a slow upload (bytes still going up) the card shows the raw frame at some point: when the row first
    appears, when the picture is drawn, when the staged copy is made, or when the clip attaches and its poster is
    handed over. Every state the card is told to re-read must be the composite or the placeholder.
14. A test of 13 that could not see a raw frame proves nothing: the same slow upload with no drawn picture must show
    the raw frame to the same observer (control).
15. A video background is not covered by the slow-upload check, only a photo.

What a simulator test cannot cover: real network speed (the upload request is held open instead), a real person in
front of the camera (a fixed speaker mask stands in for Vision), real iPhone camera files (synthetic H.264 movies),
and the pixels SwiftUI puts on screen (the test reads the file the card reads, each time the card is told to re-read
it). Those stay in the iPhone pass.
