# KRI-1925: the Editor's caption preview splits a Talking video's lines like the finished video

Found in the KRI-1844 phone test (iPhone 14, TestFlight 2273, 2026-12-26). Thread
`275f9d57-68f0-4142-8302-03acdb41d943`, job `ba21023b-6205-4bdd-8e15-1c1f39a59bea`.

## What the creator saw

After "Altyazıları biraz yukarı taşı", the Editor drew "Ne önemli, ne önemli?" on one row, about 850 px wide on the
1080 canvas. After the Save it still did. The finished video of that Save shows "Ne önemli, ne", then "önemli?".

## The document (read-only production check)

| Field | Value |
| --- | --- |
| `resolved_archetype` / `render_destination` | `subtitled` / `device` |
| `edit_format` | not on the variant |
| `caption_editor_style` | center, `#000000` outline, `max_width_frac` 0.68, x 0.5, y 0.81 after the Save (0.86 before) |
| size, outline, font, style | 78 px, 6, TikTok Sans Bold, sentence |
| the cue | "Ne önemli, ne önemli?" with word times, 7.6–9.4 s |
| the chat's draft | `caption_meta: {"appearance": {"position_y_frac": 0.81}}` and nothing else |

## Causes

1. **The Editor did not know the video is a Talking one.** The variant names itself only by `resolved_archetype`. The
   document's `edit_format` was missing and fell back to `montage` (`EditorDraft`, `EditorDocument`), and
   `NativeEditorRenderCompiler.captionLayers` splits long captions into one-row pieces only for `subtitled`. The server
   splits them for a `subtitled` render on the phone (`phone_captions`, KRI-1778). The task's lead was right.
2. **Staging the chat's edit replaced the whole caption look.** The server lays `caption_meta.appearance` over the saved
   `caption_editor_style` key by key when it saves (`generative_jobs.py`). The phone took the draft's `appearance` as the
   whole look, so a new height alone dropped the saved width, outline colour, side position and alignment. With the
   default width the cue fits on one row, so fixing only cause 1 still shows one row while the chat's edit is staged.

## Fix

`DraftSnapshot.editorDraft` names a phone Talking document `subtitled`. `chatLanes` lays the chat's `caption_meta` over
the saved one key by key, and its `appearance` too, as the Save does. Both are in `Kria/Core/Services.swift`. A cloud
render keeps its own caption layout: only `render_destination: device` is named.

The same name also turns on two rules the server already follows for a phone Talking video with the creator's song: the
song plays under the voice in the preview (KRI-1578), and the song row says so.

## Checks

Failure modes, written before the code:

- the Editor opens the video and shows whole cues -> the saved pieces | `OneLineCaptionParityTests.testAnEditOpenedFromItsRenderShowsTheSavedVideosOneRowPieces`
- the split differs from the server's in words, size, row count or times -> the same | the same test, for eight documents the server's own planner wrote (`test_caption_single_line_fit.py`), the incident's among them
- the chat's height change drops the saved width and colours -> only the height changes | `NativeEditorSessionTests.testAPhoneTalkingPreviewShowsTheSavedVideosCaptionPiecesThroughAChatEditAndASave`
- the pieces are right on open but not with the chat's edit staged, or after the Save -> right in all three | the same test

Results on an iPhone 17 simulator (iOS 26.5), 2026-12-26:

| | Without the fix | With the fix |
| --- | --- | --- |
| `testAnEditOpenedFromItsRenderShowsTheSavedVideosOneRowPieces` | fails for every document: whole cues instead of the server's pieces | passes |
| `testAPhoneTalkingPreviewShowsTheSavedVideosCaptionPiecesThroughAChatEditAndASave` | fails: `["Ne önemli, ne önemli?"]` instead of `["Ne önemli, ne", "önemli?"]` on open, with the chat's edit staged and after the Save; the staged look is only `{position_y_frac: 0.81}` | passes |
| `testThePreviewShowsTheSavedVideosOneRowPieces` (existing: the document already named `subtitled`) | passes | passes |

Not tried on a real iPhone.

## Follow-up: a lane-wide height from the chat stayed hidden

Found by reviewing #2932 after it was pushed; it merged before the fix. The incident's own request does not go this way.
TestFlight 2277 (2026-12-27, from `69ff33810`) contains #2932 and so has this bug.

The chat has two ways to move every caption. "A little higher" stages `appearance.position_y_frac`, which #2932 handles.
`set_caption_meta` stages only the lane-wide `y_frac`. The Editor reads the height inside the saved look first
(`EditorDocument.normalizedCaptionMeta`), so when that look already holds a height:

- a guided video (look in `caption_meta.appearance`): #2932 started to keep the saved look, height included, so the
  captions did not move, and Save kept the old height. Before #2932 the staged look was dropped and the height did show.
- a Talking video (look in `caption_editor_style`): the same, already before #2932.

On today's app the chat sends the lane-wide height for a Montage with the creator's own song whose lyrics are captions: those
are text rows, so `patch_caption_line` is not offered (`_allowed_families`). On a Talk to Camera video it has
`patch_caption_line` and uses that. A phone check of this follow-up needs the first kind of video.

`mergedCaptionMeta` now writes that `y_frac` into the look's height too, as `caption_y_fields` does on the server
(KRI-1008). A height the chat put in `appearance` itself still wins.

One file ties the iPhone and the server together: `src/apps/ios/Tests/Fixtures/KRI1925CaptionHeights.json`. For a guided and a
Talking video it holds the saved captions (height 0.8), what the chat stages, what Save sends and what the server answers on
reopen. Two chat drafts: the lane-wide height alone (0.6), and the same with an explicit `appearance` height (0.5), which must
win.

- `ChatDraftStagingTests.testAChatLaneHeightOverASavedHeightShowsSavesAndReopens`: the open Editor moves the captions, Save
  sends exactly the file's `sent`, and the Editor reopened on the file's `reopened` shows the same height and look. Without
  the fix the lane-wide draft fails for both kinds of video: the captions stay at 0.8.
- `test_caption_height_round_trip.py`, on the real server code:
  - `test_a_chat_height_over_a_saved_one_survives_save_and_reopen`: the chat's ops compile to the file's `chat`; `sent` through
    `prepare_editor_commit` is answered as `reopened`; the captions are drawn at 0.6 and 0.5, for a guided video in the
    render's text rows and for a Talking video in the phone recipe.
  - `test_an_explicit_look_height_beats_the_lane_wide_one`: a Save whose two heights differ (0.6 lane-wide, 0.5 explicit) is
    drawn at 0.5. The iPhone never sends this: it puts the look's height in `y_frac` too before it saves.

The server tests were tried against broken code, each time restored after:

| Broken on purpose | Fails |
| --- | --- |
| Save lets the lane-wide height beat an explicit `appearance` height | explicit height, guided and Talking |
| A guided render draws the lane-wide height first | explicit height, guided |
| `sent` as the app sent it before the fix (look height left at 0.8) | round trip, guided, lane-wide draft |

In the last row a Talking video passes, because there the server moves the look's height itself (`caption_y_fields`).

Not tried on a real iPhone. The check: save the captions at a height that is not the default, then ask the chat for an absolute
place ("put the captions in the middle") with the Editor open; they move, Save keeps them, and a reopen shows the same height.
