# Talking source limit and speaker clock

## Acceptance

The creator wants to remove non-speaking portions of several camera recordings and join the spoken portions in order. Emir also requested that Talk to Camera accept each source recording up to ten minutes. A 7:01 recording and a recording exactly 10:00 must register and support an edit; an original over 10:00 must be refused with the limit named. Do not raise the finished-video limit, the legacy cloud caption-task limit, the montage speaker limit, or the Voiceover analysis limit.

The reported failure occurred before native rendering. Four clips were classified as speaking takes, cleanup was approved, and the compiler refused a kept interval outside the original's duration. Reproduce with synthetic sources only. No production data, live model calls, or production changes are needed.

## Mechanism

The preflight and cleanup passes measure the analysis proxy, while the compiler and AVFoundation play the reserved device original. Registration permits a small measured duration difference between these clocks. Passing the proxy's terminal endpoint directly to the additional-speaker compiler violates its native source bounds. Convert the proxy-clock plan to the original clock before deriving captions, offsets, receipts or compiler inputs. Preserve internal cut points and fail closed if the measured source clocks do not agree within the existing registration tolerance.

Talking uses the same source cap for pickup, registration and the full embedded-speech analysis. Other narration formats keep the existing 300-second analysis window. Native compilation continues to enforce its separate finished-video budget.

## Offline evidence

The four-take regression reproduced the exact compiler error before the change:

```
segments = [(0.0, 0.88), (1.42, 2.5), (4.4, 6.5)], duration_s = 6.46
UnsupportedPhonePlan: a speaker's kept segment runs outside its clip
```

The worker reached its actual compiler and device-plan pinning path after the change. With both -0.04 and +0.04 second native duration drift, every kept range stays within its respective original and every next clip starts at the previous clip's end. The four final-word captions remain. A 0.5-second mismatch fails as a speech cleanup snapshot mismatch and pins no device request.

The initial focused worker regression run passed all nine selected cases, including full-window 431-second (7:11) and 600-second snapshots whose final words remain in the compiled captions. The ASGI registration test uses real FFmpeg-generated MP4s and a dedicated migrated Postgres scratch database. The committed fixtures passed attachment at 431 seconds (7:11) and 600 seconds (10:00), and refusal at 11:00, with the 11-minute montage control still accepted. A separate targeted local replay over the same ASGI test used an in-memory 421-second fixture override. ffprobe measured 421.0 seconds (exactly 7:01); upload reservation and attachment passed (1 passed). This did not change the committed fixture or rerun CI. The fixture uses an in-process object store instead of production storage.

Reproduce:

```bash
bash scripts/dev/test-db.sh
bash scripts/check-api.sh test tests/kria/test_source_length_registration_e2e.py -q
bash scripts/check-api.sh test tests/tasks/test_phone_subtitled_narrated_dispatch.py -k 'long_talking_recipe or four_takes or several_takes' -q
bash scripts/check-api.sh test tests/test_source_length_policy.py tests/services/test_active_narration_source.py -q
```

The native export fixture can be independently generated with `scripts/ios/talking-source-clock-e2e.py prepare OUT`, then rendered with the production AVFoundation exporter through `AudioParityFixtureTests` as documented in the [phone export proof](../runbooks/ios-development.md#phone-export-proof-kri-139-kri-470-pr-g). Run the script's `compare OUT` to measure eight distinct tones and the finished duration. The longest synthetic source carries an independently distinguishable tone at 430 seconds.

## Native output

On a disposable iPhone 17 Pro simulator (iOS 26.5), the production AVFoundation exporter completed the four-source recipe. The 7.96-second MP4 is H.264/AAC at 1080×1920. Its eight audio windows measured 300, 380, 460, 540, 620, 700, 780 and 860 Hz, in that order. Every measurement matches its independently specified source interval. The 700 Hz window is from 430–431 seconds of the 431-second (7:11) source. See [measured native export](talking-source-clock-native-report.json). The checked-in fixture generator reproduced the same recipe (the unordered capability list can have a different order). No creator footage is included in the repository.

No production retry or deployment was attempted. Paid/model-based transcription is not verified; fixture transcripts and independently generated media are the evidence. The native picker UI and actual original creator request remain pending.

## Hosted journey contract correction

The hosted API shard 3 on `8cbe439159` reported one failure, 8,760 passed and 32 skipped. The failure was `test_ci_journey_carries_the_manifest_union`: the gate ledger had been extended but its generated CI journey entry was stale. The same assertion failed locally before regeneration.

After syncing the branch with main at `41caaefa1c` (including #2576, #2561 and #2566), `python3 scripts/reliability-gates.py journey` supplied the exact union. The `kri-577-reliability-gates` entry grew from 53 to 56 paths and 77 to 82 targets; no existing path, test, or other journey changed. The complete manifest suite passed 161 cases. Targeted source policy, analysis, compilation and registration tests passed 245 cases, and selected Talking worker regressions passed 10 cases. The test registries and copy catalog checks passed. The duration and speech-cut runtime files are unchanged from the previously tested PR head. Hosted CI for the repaired head is a separate run.
