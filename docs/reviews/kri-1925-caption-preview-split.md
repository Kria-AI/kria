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
