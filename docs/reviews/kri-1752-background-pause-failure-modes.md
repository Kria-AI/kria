# KRI-1752 background pause: failure modes (server half)

Written before the code, except row 18b and the editor and chat limit, which review added. The feature: the phone bakes the creator's taps into a take-length
background movie (time 0 of the movie is time 0 of the take), states it with `take_synced`, and
the server keeps it in step with the speech when the take is cut.

"Today" below means the fill loops on output time and a cut does not move it.

## Timing against cuts

| # | How it fails | Required behaviour |
|---|---|---|
| 1 | A speech cut removes time and the movie keeps playing on output time, so every freeze lands late. | The fill is laid as one video window per kept stretch: `start_s`/`end_s` in cut time, `source_start_s` the stretch's start in take time. |
| 2 | Head trim: output 0 is not take 0, even with one kept stretch. | Same rule. One window with `source_start_s` equal to the trim. |
| 3 | Tail trim only: nothing before it moves. | Windows are still correct. No special case. |
| 4 | Nothing is cut. | No windows. The fill from 0 is already in step. |
| 5 | A kept stretch is under 0.5 s, which the window model refuses and which would drop the whole background. | It merges into a touching neighbour and takes the neighbour's alignment. With no neighbour it is left to the fill. |
| 6 | More than 40 windows. | The pair with the smallest jump in take time merges first. The largest drift is traced. |
| 7 | Float noise: windows overlap by 1e-15, or a 0.5 s window measures 0.4999. | Neighbouring windows share the same float (one running cursor, the compiler's own arithmetic). The length test runs on the output floats. |
| 8 | Windows disagree with where the compiler puts the kept stretches. | Both walk `keep_segments` with the same cumulative sum. |
| 9 | A window restarts the movie (speaker sections or a sequence that names the fill again, each from `source_start_s=0`). | On a take-synced lane, windows of the fill's own media are dropped. The fill is already there. |
| 10 | Windows the creator or chat authored (other photos or videos) are overwritten. | They win. Take-synced windows only fill the time between them, within the 40 total. |
| 11 | 40 authored windows leave no budget. | No take-sync. Traced. Authored windows are unchanged. |

## The baked file

| # | How it fails | Required behaviour |
|---|---|---|
| 12 | The movie is a few frames shorter than the take. The engine loops a window back to its own start. | `source_start_s` is pulled back so each window ends inside the file. |
| 13 | The file is much shorter than the take (wrong file, truncated bake). A start past the end drops the whole background. | Over 1 s short: no windows, the fill loops as today. Traced. |
| 14 | The file's duration is unknown. | No windows. Traced. |
| 15 | The pick is a photo, a colour, or a different fill than the one marked (named fill missing, first sequence entry fills). | `take_synced` is not set. The route refuses a photo. |
| 16 | The movie never arrived, is still uploading, or failed analysis at render time. | Today's handling: the background is dropped with `not_in_ready_pool` or `pick_not_found`. The render never fails. The app must wait for the upload. |

## Which file the plan renders

| # | How it fails | Required behaviour |
|---|---|---|
| 17 | Retake: an earlier strategy still names the old file, and a named `background_media` beats the pick. The new take renders over another take's pauses. | Server remembers the ids a take-synced re-statement replaced and treats a strategy naming one as having named nothing. |
| 18 | An unpaused take after a baked one: the baked file stays the pick. | The app states the original again (`take_synced` false). The baked id is then replaced as in 17. |
| 18b | A clear between takes forgets what was replaced, so an earlier strategy brings a baked file back. | The replaced files are stored beside the pick and survive a clear. With no pick, only take-synced files are refused. |
| 19 | The model writes `take_synced` itself, or keeps it from an earlier turn. | Server-owned. The repair sets it only when the kept media is the camera pick and the pick is take-synced. Hidden from the model's schema. |
| 20 | The creator names a different photo or video in chat. | It wins, as today, with no `take_synced`. |
| 21 | The same event id is sent again, or reused with a different `take_synced`. | Same body is a no-op. A different one is 409. |
| 22 | A reused strategy loses or corrupts the field in repair or in the worker's request. | It is carried end to end and covered by one test through the real worker and compiler. |

## Gate and compatibility

| # | How it fails | Required behaviour |
|---|---|---|
| 23 | Flag off changes a hash, digest, state row, event payload, manifest, schema, or capability response. | Every new key is omitted while false or empty. Guard test. |
| 24 | The app offers the tap but the final video cannot honour it. | The capability needs the flag AND the windows gate (token, protocol 32). |
| 25 | The flag is turned off after picks were stored. | `take_synced` is dropped at repair and in the worker. The edit renders as today. |
| 26 | `take_synced` is sent while the gate is closed. | Refused with its own code. Nothing stored. |
| 27 | A closed windows gate strips windows but leaves the mark. | The mark is removed by the same strip. |

## Downstream readers

| # | How it fails | Required behaviour |
|---|---|---|
| 28 | The finished-video reply and review count the stretches as several backgrounds changing. | A lane whose only windows are its own fill reads as a plain background. |
| 29 | A sequence entry naming the fill is reported "never shown" after rule 9. | The fill counts as shown on a take-synced lane. |
| 30 | Editor Save refuses the windows it was given. | They pass the same checks as authored windows. |

## Known limits, not handled here

- A later cut made in the editor does not re-lay the windows. They are ordinary windows by then.
- An ending clip or closing card after the talk shows the looping fill.
- A variant with these windows needs protocol 32 or newer to Save, like any windowed background.
- In the editor and chat the pieces are ordinary windows (one bar each). Replace and remove clear them,
  and since KRI-1757 so does a solid colour asked for in chat (the creator's own windows stay). The
  iPhone editor's colour control still keeps them.
- Replaced files stay in the Visuals pool and are not reserved from cards.
- Naming a replaced file in chat is ignored in favour of the current pick.
- Device cost of up to 40 composition tracks of one movie is not measured.
- Multi-speaker Talking has no background at all, so no pauses either.

---

# KRI-1752 background pause: failure modes (iPhone half)

Written before the code. The phone records the pauses, bakes them into a take-length movie and states which file the
render should use. "Original" is the video the creator picked. "Baked" is the take-length movie with the pauses in it.

## While recording

| # | How it fails | Required behaviour |
|---|---|---|
| I1 | The next camera frame resumes a background the creator paused (today's auto-resume). | One value decides "should it play": session live AND not held by the creator. Frames only set "live". |
| I2 | A pause lands between "restart at record start" and the end of its seek, and the seek's completion presses play. | The completion plays only while playing is still wanted. |
| I3 | A tap before the movie starts, during the countdown, or after stop changes the background or the log. | Taps count only while a take is being logged (movie started, not stopped). |
| I4 | A hold survives into the retake, so the next take starts frozen. | Stop and restart clear the hold. |
| I5 | The session stops and comes back while held; the background plays again. | The hold outlives the session. |
| I6 | The session ends as part of stopping and logs a trailing "pause" on a take the creator never paused. | Only a take with a creator pause keeps a log. |
| I7 | The pause is offered with no capability, on a photo, or with no preview showing. | No tap target in any of those. |
| I8 | A tap on the script, a close button or the capture button also toggles. | The tap target sits under them. |
| I9 | Feedback is audible in the take. | No haptic, no sound. A "Background paused" pill only. |
| I10 | Pause times are measured from the tap on Record, so every freeze is late by the camera start-up. | Take time 0 is the moment the movie output reports it started. |
| I11 | The background position is derived from the wall clock and drifts with seek and play latency. | The position is read from the player at each change. |
| I12 | The app is killed mid-recording and the recovered take loses its pauses. | The log is saved on the take at each pause or resume. |
| I13 | An older manifest no longer decodes. | The pause key is optional and omitted when unused. |

## Turning the log into a movie

| # | How it fails | Required behaviour |
|---|---|---|
| I14 | The original is shorter than the take and playback runs past its end. | Playing wraps at the same loop length the preview uses. |
| I15 | Latency makes the player advance less than the time that passed; the freeze jumps backward. | A play stretch ends on the position read at the pause. The missing time is held before it starts. |
| I16 | A pause on the loop point reads a position at or past the end, so the held frame is empty or black. | The held position is clamped inside the file. |
| I17 | A stretched hold changes frame, or play after a hold starts somewhere else. | Held spans are one identical frame; play continues from it. Checked on the written file by time. |
| I18 | The movie is shorter or longer than the take. | Its duration equals the take movie's. |
| I19 | The server or phone refuses the file (container, codec, 10-bit, rotation). | MP4, H.264 8-bit 4:2:0 BT.709, upright, video only. HDR is tone-mapped. |
| I20 | A 10 minute take writes a file over the 512 MB pool limit. | Bitrate comes from the duration. A file still over the cap is a failed bake. |
| I21 | The baked file is preview-sized and the final video is soft. | Sized from the original, capped at 1080x1920. |

## Bake lifecycle

| # | How it fails | Required behaviour |
|---|---|---|
| I22 | Kill or backgrounding leaves a half-written file that is then uploaded. | Write to a temporary file, move into place at the end. State goes back to pending. |
| I23 | The bake fails (disk, decode, missing original). | State "kept original", the original is used, the creator is told plainly. |
| I24 | Use take hands over an unfinished bake. | Use take waits, as it does for Cinematic. |
| I25 | The Cinematic bake and this one run together, or one replaces the take movie while the other reads it. | One bake at a time, Cinematic first. |
| I26 | Retake or discard leaves the bake running or brings the manifest back. | Removing the take cancels the bake and deletes its output. A late result is ignored. |
| I27 | Pruning deletes a baked file that has not been uploaded. | Files named by a held take or an unfinished statement are kept. |

## Telling the server

| # | How it fails | Required behaviour |
|---|---|---|
| I28 | An unpaused take after a baked one says nothing; the old pauses render over the new take. | Once a baked take was used, every used take states its own file again. |
| I29 | The re-statement reuses the first event id; the server treats it as a replay and does nothing. | The event id names the file and the take. |
| I30 | The fallback after a refusal reuses an id with a different body (409). | The plain statement has its own id. |
| I31 | 404 `speaker_background_pause_unavailable`: nothing stored, nothing said. | State the original without `take_synced`, uploading it first if needed. |
| I32 | The original was never uploaded because the first used take was baked. | Upload it before naming it. |
| I33 | The app is closed before the upload or statement finishes; accepted takes are not reloaded. | What is owed is saved per project and finished at the next opening. |
| I34 | The creator clears the background after only baked takes were used; the server keeps it. | A clear is sent whenever anything was stated. |
| I35 | The capability is gone at Use take. | The original is used; `take_synced` is never sent without the capability. |
| I36 | A project that never paused changes its requests or ids. | Same requests and ids as before. |
| I37 | The render starts while the take-length file is still being analysed, so the background is dropped. | The upload stays "in progress" until the pool row is ready, failed, or a time limit passes, which holds Create. |
| I38 | The app is killed while Use take hands the take over; the next opening finishes the intake and states the original, or nothing, for a take that has its own file. | Whichever path finishes the intake records which file that take wants, once. A later call never changes it back after a fallback. |

## Known limits (iPhone)

- If the baked file cannot be uploaded at all, the server keeps its previous pick until a retry succeeds.
- A pick that is still being analysed after the time limit, or after the creator removes the upload, can still be dropped.
- Offering the pause needs the capability at the time the camera opens.
