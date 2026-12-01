# Scene ideas (KRI-1708, Generated scenes step 4, not wired to anything yet)

`services/scene_ideas.propose_scene_ideas(...)` reads a Talking take (word times), the clip
records and the creative brief, and proposes up to four scenes the creator could add. Text only:
nothing is rendered or spent beyond one small model call. Each idea carries a title, the creator's
own quoted words with the time they were said, one line on what the scene shows, `cover` (the
voice keeps running) or `segment` (the take pauses), and a length.

## Failure list (written before the code)

Each row is a way this can go wrong for a creator, and the guard that must hold. The replay eval
(`tests/evals/scene_ideas_replay.py`) runs a bad model answer for every row against a real
transcript and expects the idea to be dropped (or, for the Turkish rows, kept).

| # | Failure | What the creator would see | Guard |
| --- | --- | --- | --- |
| F1 | Hallucinated quote: the model quotes words nobody said | An idea that "rests on" a sentence the creator never spoke | Quote must match a contiguous run of the transcript's own words, exactly, after one fold. No fuzzy match. Dropped as `not_said`. |
| F2 | Wrong timestamp: real words, but in another passage than the one the model named | A scene that appears at a moment that does not mention it | The model never writes seconds. It names a sentence id and quotes inside it. Real words found only in another sentence are dropped as `wrong_sentence`; times come from the matched words. |
| F3 | Turkish dotted/dotless i: `Işık`/`ışık`/`IŞIK`/`İNKA'lardan`/`inkalardan` | A true quote refused, or a different word accepted | One fold for both sides: `app.text_fold.word_key`. `overlay_generation._tokens` is not used because `_tokens("Işık") != _tokens("ışık")`. |
| F4 | Overlap with an existing full-screen card | Two full-screen moments at once | `occupied` windows (take clock) block a cover window and a pause point. A cover that would run into a later card is shortened, and dropped when under 1.5 s. Dropped as `overlaps_card`. |
| F5 | Empty transcript, no speech | An invented idea for silence | No model call. `skipped="no_speech"`, zero ideas. |
| F6 | Very short transcript or take | A scene crammed into the protected seconds | No model call under 8 spoken words or a take shorter than `HOOK_FREE_S + MIN + TAIL_FREE_S`. `skipped="too_short"`. |
| F7 | Quote spans two sentences | A "passage" that is really two | The quote must sit inside the one sentence the model named. A run that straddles a boundary is dropped as `quote_spans_sentences`. |
| F8 | First 2.5 s or last 1 s taken from the speaker | The creator is not on screen for their hook or sign-off | A cover starts no earlier than `HOOK_FREE_S` and ends by `take_s - TAIL_FREE_S`; a segment pauses inside the same range. Dropped as `in_hook` / `in_tail`. |
| F9 | Two ideas on one passage, or two ideas that overlap in time | A repeated or stacked scene | One idea per sentence (`sentence_taken`); cover windows and pause points must not overlap each other (`overlaps_idea`). |
| F10 | A transcript with nothing to show | Filler scenes the creator has to dismiss | The prompt names an empty answer as correct. Code never invents one: zero valid ideas is a valid result. |
| F11 | More than four ideas | A wall of options | The model may overshoot (six) so a dropped idea does not shrink the set; the service keeps the first four that pass. `over_limit` otherwise. |
| F12 | A sentence is in the model's text but not the transcript's (model reworded a word) | The idea quotes words the creator did not say | The idea's `quote` returned to the caller is the transcript's own words for the matched span, never the model's string. |

Evidence level: offline replay. The model answers in the eval are hand-authored over real
transcripts, so they prove the checks around the model, not what the live model would answer.
