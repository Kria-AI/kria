# Saved intro draft preview recovery (KRI-1660)

## Incident and limits

The coordinating session reported that the Greenwood creator selected a title style, saw text on the timeline, but the editor preview still showed the old video. The server's read-only trace showed the style tap at 07:22:15 UTC on December 1, 2026 completed its editor-ops turn, saved draft revision 2 on the same job at 07:22:20, and emitted `draft_applied`. No backend error or render request was recorded for that tap.

The exact on-device failure reason remains unknown. The client can report a post-submit refresh error even after a successful mutation, but this replay does not establish which message the creator saw. No production data was used for the local replay.

## Reproduced failure

A recoverable initial source-pool read fails before loading the source compiler. Staging the next chat draft changes the native document, but `scheduleSourcePreviewUpdate` exits because the source input or compiler is missing. The same-generation rebase also exits, because the previous attempt already recorded the generation. The creator sees the earlier finished video and the newer title in the timeline until they retry.

A newly staged editor draft now forces the source-pool rebase in that state. It does not re-export the video, retry a duplicate draft, or treat missing originals or a permanent compiler failure as a recoverable read. If the source is still unavailable, the previous video remains labelled as the version before the AI edit, and export of that version as the current edit stays blocked.

## Synthetic request-to-preview replay

The fixture `src/apps/ios/Tests/Fixtures/KRI1660SavedIntroEditor.json` records the authoritative variant and the complete relevant editor payloads from the existing PostgreSQL regression `test_existing_portrait_talking_chat_picks_stage_exact_preview_rows_twice[new-title]`. The capture strips the surrounding brief, user, job and thread metadata. The title is synthetic: "the biggest design trend right now". The three drafts are a plain title, Bold + marker (`grotesk_pen`), and Bold + handwritten (`grotesk_hand`). No image or video from a creator is included.

The backend test submits the title choice and both structured style taps through the real runtime. Its assertions cover the same job, no render approval, exact words, and equality between persisted rows compiled by the API and the offered preview. To capture a fresh example from this test (the options are seeded by its synthetic job ID):

```bash
bash scripts/dev/test-db.sh
KRI1660_SAVED_INTRO_FIXTURE_OUT="$PWD/.dev/saved-intro-wire.json" \
  bash scripts/check-api.sh test \
  'tests/kria/test_kri1660_intro_look_e2e_postgres.py::test_existing_portrait_talking_chat_picks_stage_exact_preview_rows_twice[new-title]' -q
```

The native regression creates a solid blue 10-second H.264 original on an iPhone simulator. It uses the real editor load, draft reconciliation, preview compiler and AVFoundation player composition. The fake API supplies the recorded draft and authorized local source reads. It does not fabricate the preview. The test samples the active player's composition at 1.5 seconds, compares its paused still, checks the preview ticket advances, and checks that the caption, timeline, and mix lanes are unchanged. The original no-title frame is the missing-content control; the prior style is the wrong-look control. Both differ from the newly selected style.

| Case | Local result |
| --- | --- |
| Healthy open, plain title, two style picks, last pick while playing | Pass |
| Reopen after style pick, then cold open | Pass |
| Build 2156 source (`353341e3a700b9f147c880022309100624637453`), same healthy sequence and reopens | Pass; [release record](https://github.com/Kria-AI/kria/actions/runs/46438492049) |
| Current main without the patch, earlier source read failed and a later successful style draft arrives | Fails: timeline updated, preview remains failed |
| With patch, source is still offline | One retry on fresh head, labelled old video, duplicate head does not retry, no export of old video |
| With patch, next style draft arrives after source becomes available | Pass; the recovered player frame matches the healthy Bold + handwritten frame |

Run the native regression on an isolated iPhone simulator:

```bash
bash scripts/ios/generate-project.sh
xcodebuild -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination 'platform=iOS Simulator,id=<SIMULATOR_ID>' \
  -parallel-testing-enabled NO -skipPackagePluginValidation \
  -derivedDataPath .dev/native/build -resultBundlePath .dev/native/final.xcresult \
  -only-testing:KriaTests/SavedIntroPreviewTests \
  -only-testing:KriaTests/ChatDraftStagingTests \
  -only-testing:KriaTests/NativeEditorPreviewWorkSessionTests \
  CODE_SIGNING_ALLOWED=NO test
```

Local result on iOS 26.5 simulator: **135 native tests passed**, 110 API tests passed in three intro-look test files. The original main red control recorded one failure, exactly the failed-preview recovery assertion. The healthy build-2156 control ran the same persisted title payload and normal open/reopen paths without the induced source failure.

The native result bundle retained nine inspected frame attachments. These are untracked synthetic output files. The final test bundle is `.dev/native/final.xcresult` in the isolated worktree. Export them with:

```bash
xcrun xcresulttool export attachments --path .dev/native/final.xcresult \
  --output-path .dev/native/final-images
```

The recovered and healthy Bold + handwritten PNGs had identical SHA-256:
`eb532e3d9abccecb9d29e66cf983b0317bdf8ff0d143350a58f22749139f0c8b`.
The original no-title frame was
`abfec55085564353c630c9878796de54d681af879fa4c49813006c81b6e1f248`.
The images show that title words appear on the blue background and the selected fonts differ. This is native preview evidence, not an inspected export or proof of the creator's production-device state.

The fix requires a new iOS build. No server behavior changes, production mutation, merge or deployment are part of this work.
