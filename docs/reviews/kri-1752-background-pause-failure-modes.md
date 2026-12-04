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
- In the editor and chat the pieces are ordinary windows (one bar each). A solid colour asked for in
  chat keeps windows, so it does not hide the movie. Replace and remove clear them.
- Replaced files stay in the Visuals pool and are not reserved from cards.
- Naming a replaced file in chat is ignored in favour of the current pick.
- Device cost of up to 40 composition tracks of one movie is not measured.
- Multi-speaker Talking has no background at all, so no pauses either.
