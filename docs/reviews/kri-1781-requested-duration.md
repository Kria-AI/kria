# Let a scene last as long as requested

A 12-second overlay should play for 12 seconds, even over silence. Check the
design frame count, encoded video and placed card, plus montage, edits and Undo.
Failures include cutting a scene to 3 or 8 seconds, dropping a long quote,
mistaking quoted copy for timing or overlapping another card. Refuse an
impossible request before payment and keep existing media. Preserve ordinary
cutaway rules and the total timeline budget.

## Local verification

- The 12-second English, Turkish and German prompts each reached the designer
  as 360 frames. The encoded video and timeline card both lasted 12 seconds.
  A chat replay kept the creator's 10 seconds when the model omitted that detail.
- The native alpha composition test used a transparent 12-second scene with
  motion at second 9. Preview, export and seeking back passed.
- The local renderer encoded a synthetic transparent animation at 1080 × 1920
  and 30 fps. The output had 7,200 frames and lasted 240 seconds. The alpha
  track showed the expected motion at 0, 12, 60, 120, 180 and 239.96 seconds.
- The scene suite passed 460 of 461 tests on the first run. The short replay
  exposed a timing regression. After the fix, all 20 focused checks passed,
  including that replay. Offline evaluations passed 4,886 checks with 62 skips
  and two expected failures. The mobile and Kria contracts matched.

AI responses came from local replays. The renderer and native composition ran
on real media. This run did not call a paid model or deploy the change.
