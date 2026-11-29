# Existing montage title confirmation

Related: KRI-1560, KRI-506. Follow-up to a reported title confirmation loop on an
existing iPhone montage. The production transcript was reviewed outside this fix.
No production account, project, source clips or signed URLs are used here.

## Acceptance and scope

The creator already has a finished montage. Only a confirmed title should change.
The title must use the exact selected or creator-supplied words. A title-only
answer must not add any text beyond the title, reorder or replace clips, change timing or
audio, propose a new strategy, request a render, or ask the wording question again.
An independent requested caption change still belongs to a compound edit unless
the creator chooses title only. An explicit request for a new version remains a
re-plan.

The test uses synthetic wording and the existing KRI-1365 montage fixture. It runs
`submit_turn` and `run_kria_turn` against isolated Postgres, with scripted model
outputs and no paid or live model requests. It checks the stored editor draft,
tool execution records and unchanged original assembly plan, including an
unrelated existing text label.

| Case | Expected stored result |
| --- | --- |
| Request a title, generate a suggestion, supply different words, confirm Yes | Exactly the creator's words, one editor draft, no extra text |
| Request title and text, generate a suggestion, supply different words, choose Keep the title only | Exactly the creator's words; no separate text edit |
| Request a title, generate a suggestion, select Use this wording | Exactly the offered words, one editor draft |
| Pick from grounded title options | Selected words, one editor draft |
| Title and larger captions, choose or skip the title | The independent caption change still applies once |
| Unapproved generated wording | No draft before explicit selection; a generic Yes is not consent to generated words |

## Local evidence

- Base: `8421023b2427219139d9e04c4775a80f0240abc3`.
- Red control: the three scripted negotiation paths fail on the unmodified base.
  The custom paths retain the older suggested candidate instead of the creator's
  replacement; the offered-wording path invokes the editor model instead of the
  deterministic title edit.
- Green: all three negotiation paths pass, with exactly one execution named
  `draft.apply_editor_ops`, no render or approval events, and no changed assembly
  plan. The title patch has no timeline or mix edits and does not replace the
  existing label.
- The focused backend suite passed 134 tests (title choices, consent, compound
  editor changes, explicit rebuild routing, and the editor operation compiler).
- The four mapped reliability gates passed 484 tests, with zero environment skips
  or errors. Local Redis was unavailable but the tests did not require it.

Commands (from the fix worktree; local scratch DB prepared by
`bash scripts/dev/test-db.sh`):

```sh
bash scripts/check-api.sh test tests/kria/test_kri1560_opening_titles_postgres.py \
  tests/kria/test_creative_copy_planner.py tests/kria/test_choice_title_text.py \
  tests/services/test_creative_copy_decisions.py tests/kria/test_kri1392_rebuild_offer.py \
  tests/services/test_kria_editor_ops.py -q
python3 scripts/reliability-gates.py run --changed --base origin/main
```

## Native acceptance

The first PR candidate (`43b1d39eb7d3571ce0382f6ec0cd369095035451`) stored
the title as an `editor_payload.title` scalar. The iOS editor loaded it as metadata,
but its preview compiler draws only timed `text_elements`. The exact candidate
failed the native simulator test: the text lane contained only the unrelated
existing label. Four strengthened API tests failed on that candidate as well.

The correction writes one timed `role=title` element, or edits an existing
identified title element, using the native editor's text lane. The actual new
draft payload from scratch Postgres carries both the unchanged label and the
new 0–3 second title. No scalar title, timeline or mix patch is present.

On a dedicated iPhone 17 simulator (iOS 26.5, 2026-11-29 UTC), both tests passed:

- `ChatDraftStagingTests/testTitleOnlyChatDraftAppearsInNativeTextLane`: real
  `NativeEditorSession` loads the title as unsaved text, invokes Save, sends only
  the text lane to the fixture API, and reopens on the saved generation with the
  same clip clocks, music, mix and label.
- `RenderedOriginalClockTests/testTitleOnlyMixedMontageReopensAndExportsTheSameFootageAudioAndLabel`:
  stages the same row shape over a synthetic five-second photo and 1.9-second
  video with a 440 Hz source tone. It round-trips the document, compares the
  pre/post video and audio recipe tracks and existing label, then uses the
  native live preview compiler and production AVFoundation exporter.

The exported MP4 is 6.900000 seconds, 1080×1920 H.264, stereo AAC. The opening
preview and export frame at 1s show the exact title. The frame at 5.5s shows the
unchanged bottom-positioned label over the video; at 6.5s, the video has no
extra text. Audio analysis reports silence on the photo (0–4.8s, -91 dB mean)
and audible tone on the video (5.1–6.8s, -21.1 dB mean). The inspected MP4 SHA-256
is `1a5b52ba975bccedbd75b53239738c7936e36a6e9959af6b18fc2500b32f76b5`.

Run on a dedicated simulator with XcodeGen and `xcodebuild test` using
`-only-testing:KriaTests/ChatDraftStagingTests/testTitleOnlyChatDraftAppearsInNativeTextLane`
and
`-only-testing:KriaTests/RenderedOriginalClockTests/testTitleOnlyMixedMontageReopensAndExportsTheSameFootageAudioAndLabel`.
The final result bundle is `.dev/title-native-final-fresh.xcresult` in the local
fix worktree; its MP4 and preview PNG attachments are in
`.dev/title-native-final-attachments/`. An intermediate run loaded a stale
installed test binary; a fresh install on this disposable simulator followed by
`test-without-building` passed both current tests.

This evidence covers a real native simulator preview/export and the editor's
Save/reopen protocol against a fixture transport, not one end-to-end on-screen
tap flow against production or a physical iPhone. Live model qualification and
production replay remain unverified. No production project access, deployment,
hosted Mac run or flag changes were made.
