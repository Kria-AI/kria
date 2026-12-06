# Scene release checks, 6 December 2026

## Prompt and timing

The route replay initially recorded Gemini for both creation and edits. It now records
Claude Opus 5.5, including the repair turn. The new timing checks first reproduced six
failures under the old four-second rule. The Turkish incident now plays from 29.063 to
34.240 seconds. A 6.5-second quote and an eight-second quote fit. An 8.1-second quote
fails without truncation. A 5.5-second beat span is accepted. Ordinary cutaways retain
their four-second limit.

The PostgreSQL run passed 151 tests across scene quote windows, montages, prompt changes,
segment commits, proposer replay and provider billing. The negative control draws a
full-frame opaque rectangle over a transparent canvas. Frame inspection rejects it with
`opaque_background` and the earlier operation stays placed. The designer replay rejects
unchanged edits and checks a corrected second response.

## Visual evidence

A development comparison used one five-second sunset take and identical prompts for
Gemini 3.1 Pro Preview, Sonnet 5.5 and Opus 5.5. Seven calls including one Gemini repair
settled at $0.373836 in total. Opus drew the complete ferry, both gulls above the sun,
and the reflections underneath. The other two misplaced parts. This single comparison
predated the default change. Replaying the two recorded Opus replies through the default
dispatcher reproduced both decoded colour and mask streams byte for byte.

Run `src/apps/api/.venv/bin/python scripts/ios/verify-scene-alpha.py` on macOS. The
eight-second scene passed both AVPlayer preview and AVFoundation export. The test
sampled the marker on both sides of the four-second boundary and through 8.3 seconds
of the nine-second timeline, including a backward seek. Both letter openings revealed
the footage even when a backing was supplied. The iPhone simulator edit journey also
exported both word and prompt edits in the earlier verification run.

The Docker rebuild exhausted local Docker disk space. Running the verification CLI
with this checkout mounted in the cached production image passed 266 overlay fixtures
with no warnings or skipped rows. The report and montage were inspected locally.

Production rollout and TestFlight distribution are separate from these local results.
No private footage, signed URLs or provider responses are committed.
