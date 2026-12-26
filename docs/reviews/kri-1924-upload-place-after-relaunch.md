# KRI-1924: failed uploads move above the first message when Kria is opened again

## Report

Found on 2026-12-26 on a physical iPhone, TestFlight 2273, while checking KRI-1916. A Talk to camera chat with eight
picked clips: four attached, four stopped by airplane mode and a force-quit. After Kria is opened again the four failed
clips are in a strip of their own at the very top of the chat, above Kria's first message, and it says "0 clips". The
attached clips are lower down, "4 clips · 4 videos". The top strip is still there after the phone is back online. A clip
that is sent again counts in the top strip and jumps to the lower one once it is attached.

## Acceptance

- After Kria is closed and opened again, with or without a connection, each upload that is not attached is where it was,
  in the same strip as the clips attached next to it.
- Nothing is drawn above Kria's first message.
- Uploads started while the chat is open keep the place they have today.
- What KRI-1916 settled does not change: the count, Retry on one tile, Dismiss, no Retry for a clip that cannot be resumed.
- Still wrong: "0 clips" above the first message; the failed clips at the end of the chat, under messages that came later.

## Root cause

An upload that is not attached yet is drawn after the newest message the chat knew when the upload was first seen
(`ChatWorkspaceView.rememberUploadAnchors`). That place was only kept in the view. After a relaunch the saved uploads
are there before the transcript, saved or fetched, so the newest message was still "none yet" (`-1`). `-1` sorts before
every event, and a place was never looked at again. The same happens without a relaunch when another chat is opened and
this one is opened again, because the view starts over.

A montage photo has the same fault. Its place is saved, but it is copied from the upload's place, so a photo that was
still being prepared when Kria was closed could get `-1` saved for good.

## Failure modes (written before the fix)

| # | Way it goes wrong |
| --- | --- |
| 1 | Failed clips are above the first message after a relaunch without a connection (saved transcript) |
| 2 | The same with a connection |
| 3 | The first relaunch saves a wrong place, so the next one shows it |
| 4 | The failed clips are below messages that came after them |
| 5 | A clip sent again after the relaunch leaves the strip while it uploads or once it is attached |
| 6 | The place is lost when another chat was open in between |
| 7 | An upload the chat sees before its transcript stays at the top, or that place is saved |
| 8 | An upload saved by an older version, without a place, stays at the top or is not drawn |
| 9 | A montage photo that is not registered yet moves to the top; a `-1` saved by an older version keeps it there |
| 10 | The place of an upload started while the chat is open changes |
| 11 | Two picks made in one batch, or before and after the relaunch, change order |
| 12 | Saved places of uploads that are gone pile up |
