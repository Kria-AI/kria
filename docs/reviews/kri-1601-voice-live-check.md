# KRI-1601: live check of the Main Creator VOICE rules (2026-11-29)

What the paid run showed for the VOICE block added to `prompts/main_creator.txt`. Live model
`gemini-3.1-pro-preview`, development ledger, fixtures from `tests/fixtures/agent_evals/main_creator/`.
Total settled cost **$2.61** over 34 calls (approved by Yasin: about $2 to $3).

| Run id | Prompt | Calls | Structural result | Settled |
| --- | --- | --- | --- | --- |
| `kri1601-voice-20261129` | VOICE v1 | 20 | 15 pass, 5 fail | $1.48 |
| `kri1601-voice-baseline-20261129` | `origin/main` (no VOICE) | 3 | 0 pass, 3 fail | $0.34 |
| `kri1601-voice2-20261129` | VOICE v2 | 8 (+2 stopped by the $1 cap) | 8 pass | $0.60 |
| `kri1601-voice3b-20261129` | VOICE v3 (merged text) | 3 | 3 pass | $0.19 |

## The five v1 failures are not caused by the rules

- `kri1151_insert_between_speech_en`, `kri1151_talking_cutaways_tr`, `kri806_don_julio_kept_lines`
  fail the same assertions on `origin/main` (baseline run). The two `kri1151` fixtures are
  hand-authored goldens; the model does not answer in that shape today.
- `kri506_initial_generation` and `kri586_delegated_hook_first_turn` compare a generated hook
  title with the recorded one word for word ("A quick look" vs "One day, one city"), which a
  live model cannot repeat.

## What changed in the replies

| Rule | Result |
| --- | --- |
| "a song from the library", not "licensed music" | Followed (`kri470_gate_a`: "set to an upbeat song from the library"; `kri506` TR: "kütüphaneden bir müzik"). |
| Informal "sen" in Turkish | v1 (no rule): 2 of 5 Turkish replies. v2 and v3 (rule): 4 of 6. `kri598_tigre_title_ok` stayed formal in both runs. |
| Future tense for a proposal | v2 had one past-tense summary (`kri506_creator_supplied_multilingual`: "Videonu hazırladım ..."); with the v3 reminder the same case answered in future tense ("hazırlayacak ... yapacağım"). One sample each. |
| No sales words | Not reliably followed: "fun, fast-paced montage" and "energetic" still appear. |
| No "the server" / "the system" | No occurrence in v2 or v3 summaries; v1 had "The server will handle ..." in a rationale. |

Samples with the merged text:

- `montage_strategy`: "I'll cut this as a day vlog, in the order you shot it. Your photo will
  transition very fast and the videos will play a bit longer, all matched to a warm travel beat."
- `kri598_tigre_voiceover_cues` (Turkish, v2): "Videon nehir klibiyle başlayacak. Seslendirmende
  'kırkayak' dediğinde küvet fotoğrafı tam ekran belirecek ..."
- `kri470_gate_e`: "I'll create a 20-second montage using 6 of your best clips, ordered
  chronologically as a day vlog. The video will flow from the daytime sights to the night
  lights, set to a warm acoustic track."

## Limits

- Small samples: one call per case; 3 cases on the merged text and 8 on the version before its
  future-tense bullet. This shows direction, not a rate.
- Recorded fixtures were not replaced. All 123 `main_creator` fixtures are unpinned, so replay
  does not read the prompt and stays green; the captures of this run are not in the repository.
- An earlier draft told the model to "start with the video, not with yourself". It was dropped:
  the prompt's own examples open with "I'm cutting this as a day vlog ..." and the model followed
  those.
