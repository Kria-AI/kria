# Scene ideas (KRI-1708, Generated scenes step 4)

`services/scene_ideas.propose_scene_ideas(...)` reads a Talking take (word times), the clip
records and the creative brief, and proposes up to four scenes (and every one her request asks for) the creator could add. Text only:
nothing is rendered or spent beyond one small model call. Each idea carries a title, the creator's
own quoted words with the time they were said, one line on what the scene shows, `cover` (the
voice keeps running) or `segment` (the take pauses), and a length.

## Contract

```python
from app.services.scene_ideas import SceneClip, propose_scene_ideas

ideas = propose_scene_ideas(
    words,                  # the take's words: dicts or objects with text, start_s, end_s
    take_s=94.6,            # the take's length, seconds on the SAME clock as words
    language="tr",          # the creator's language (en, tr, or ""); title and shows are written in it
    brief=brief,            # CreativeBrief | None, rendered with render_brief_request
    request="",             # the creator's latest message
    clips=[SceneClip(media_id, analysis_dict, kind="video")],  # read through clip_record
    include_facts=False,    # clip facts in the clip view (settings.clip_facts_for(...))
    occupied=[(12.0, 15.5)],  # existing full-screen card windows, (start_s, end_s) on the words' clock
    segments=True,          # False on a Voiceover edit (KRI-1717): no pause offered, a segment answer is a cover
    run_agent=None,         # SceneRunner for replay; None runs nova.plan.scene_proposer
    ctx=None,               # RunContext for the real run
)
```

Called by the scene set's backend (`app/services/scene_set_backend.py`, KRI-1723), which also
uses `scene_window` and `free_window` to place a picked idea or an own prompt by the same rules,
and `pause_point` (KRI-1715) for where a `segment` idea pauses the take.

**Asked scenes (KRI-1716).** The model marks an idea `asked` when the creator's request asks for
that scene (its own reading of her words, any language; no word list). Asked ideas are checked
first, so the cap of four never drops one, and the prompt exempts them from its taste rules (not
from the timing rules). The planned open before the first video and a chat ask (KRI-1730) act on
the flag (`scene-sets.md`); a dropped asked idea is logged (`scene_set_planned_asked_dropped`,
`scene_chat_asked_dropped`).

Returns `SceneIdeas(ideas, dropped, skipped)`. `ideas` is best first, at most `MAX_IDEAS` (4), each
a `SceneIdea(title, shows, mode, quote, quote_start_s, quote_end_s, start_s, length_s, sentence)`.

- **Clock.** Every time is seconds on the clock of `words`. The scene set gives the video's speech
  clock (`scene_placement.Clock`, KRI-1773): the words the video plays after its cleanup cut, with
  each pause folded to its point; before the first video, the clip's own seconds. `occupied` must
  be on that clock too.
- **`cover`**: the scene plays over `start_s`..`start_s + length_s` and the voice keeps running.
  `start_s` is the first quoted word.
- **`segment`**: the take pauses at `start_s` (the end of the quoted sentence) for `length_s`.
- **The window holds the whole quote.** The designer is given the words under the window (a
  segment's too: the make designs it from the window over its quote), so the window opens on the
  quote's first word and runs at least to its last. `length_s` is the model's length (for a
  scene the creator asked for with a length, that length, which must fit exactly or the idea is
  `no_room`), raised to the time the quote takes to say, at least 1.5 s (`MIN_SLOT_S` of
  `phone_talking_cutaways`) and at most `scene_doc.MAX_SCENE_S` (the editor timeline, 240 s), and
  shortened to stop before the next card or `take_s - TAIL_FREE_S`. Scenes used to share the 4 s
  cap of ordinary cutaways (`MAX_WINDOW_S`), which left a longer fact with no scene at all
  (KRI-1781); ordinary cutaways keep it. #2716 raised the scene ceiling to 8 s and #2722 removed
  it. A quote that takes longer than `MAX_SCENE_S` to say is
  `quote_too_long`; one that starts inside the first 2.5 s is `in_hook`; one whose window would
  end before its last word (a card or the last second comes first) is `overlaps_card` or
  `in_tail`. None is ever shortened into a window that cuts it. `scene_window` places a picked
  idea by the same rule at make time, so a row offered before the rule gets a window over its
  whole quote, or fails `no_room` before any design when it no longer fits. A scene already designed
  (`scene_window(designed=True)`, the first render's planned scenes) keeps its length where the
  real words say its quote.
- **`quote`** is the transcript's own text for the matched words (punctuation and case as
  transcribed), never the model's string.
- **`skipped`** (`no_speech`, `too_short`, `too_long`, `no_room`) means no model call was made.
  `SceneIdeas()` with `skipped=None` means the model looked and found nothing worth showing.
- The model's own failures (`TerminalError` and subclasses) propagate unchanged, so a caller can tell
  a refusal from a timeout. Nothing is persisted or sent to a client.

## Model call

`agents/scene_proposer.py` (`nova.plan.scene_proposer`, prompt `prompts/scene_proposer.txt`) is shown
every sentence of the take (the existing `split_sentences`: terminal punctuation, a 0.8 s pause, a
40-word cap), each with an integer id, its seconds, and whether a cover or a pause could start
there (computed from the timing rules, so no idea is spent on a protected second). The flag is per
sentence: the model has no word times, so it judges from the sentence's seconds whether its quote
starts after 2.5 s, and the checks drop it when not. It quotes the whole fact however long it
takes to say. It also gets the
clip records (`clip_record(...).prompt_view`, speech transcript left out) and the rendered brief.
It answers up to six ideas, so a dropped idea does not shrink the set. It writes `sentence`,
`quote`, `title`, `shows`, `mode` and `length_s`, never seconds. What is worth showing is the
model's judgement (numbers, lists, places, comparisons, formations, steps); there is no word list or
regex, per the language policy in `agents/DECISIONS.md`. `sensitive_io=True`: the transcript and
request never reach traces.

## Failure list (written before the code)

Each row is a way this can go wrong for a creator, and the guard that must hold. The replay eval
(`tests/evals/scene_ideas_replay.py`) runs a bad model answer for every row against a real
transcript and expects the idea to be dropped (or, for the Turkish rows, kept).

| # | Failure | What the creator would see | Guard |
| --- | --- | --- | --- |
| F1 | Hallucinated quote: the model quotes words nobody said | An idea that "rests on" a sentence the creator never spoke | Quote must match a contiguous run of the transcript's own words, exactly, after one fold. No fuzzy match. Dropped as `not_said`. |
| F2 | Wrong timestamp: real words, but in another passage than the one the model named | A scene that appears at a moment that does not mention it | The model never writes seconds. It names a sentence id and quotes inside it. Real words found only in another sentence are dropped as `wrong_sentence`; times come from the matched words. |
| F3 | Turkish dotted/dotless i: `Işık`/`ışık`/`IŞIK`/`İNKA'lardan`/`inkalardan` | A true quote refused, or a different word accepted | One fold for both sides: `app.text_fold.word_key`. `overlay_generation._tokens` is not used because `_tokens("Işık") != _tokens("ışık")`. |
| F4 | Overlap with an existing full-screen card | Two full-screen moments at once | `occupied` windows (the words' clock) block a cover window and a pause point. A cover that would run into a later card stops where the card starts, after its quote (F16 otherwise). Dropped as `overlaps_card`. |
| F5 | Empty transcript, no speech | An invented idea for silence | No model call. `skipped="no_speech"`, zero ideas. |
| F6 | Very short transcript or take | A scene crammed into the protected seconds | No model call under 8 spoken words or a take shorter than `HOOK_FREE_S + MIN + TAIL_FREE_S`. `skipped="too_short"`. |
| F7 | Quote spans two sentences | A "passage" that is really two | The quote must sit inside the one sentence the model named. A run that straddles a boundary is dropped as `quote_spans_sentences`. |
| F8 | First 2.5 s or last 1 s taken from the speaker | The creator is not on screen for their hook or sign-off | A cover starts no earlier than `HOOK_FREE_S` and ends by `take_s - TAIL_FREE_S`; a segment pauses inside the same range. A quote that starts inside the hook is refused, because its window would lose its first words. Dropped as `in_hook` / `in_tail`. |
| F9 | Two ideas on one passage, or two ideas that overlap in time | A repeated or stacked scene | One idea per sentence (`sentence_taken`); cover windows and pause points must not overlap each other (`overlaps_idea`). |
| F10 | A transcript with nothing to show | Filler scenes the creator has to dismiss | The prompt names an empty answer as correct. Code never invents one: zero valid ideas is a valid result. |
| F11 | More than four ideas | A wall of options | The model may overshoot (six) so a dropped idea does not shrink the set; the service keeps the first four that pass. `over_limit` otherwise. |
| F13 | A row with no quote, no sentence id, or no title or line (a truncated or sloppy answer) | The whole answer lost, or an idea with nothing under it | Dropped row by row: `no_quote`, `unknown_sentence`, `incomplete`. A punctuation-only quote is `no_quote`. The parse keeps the empty field so the good ideas beside it stand and no paid retry is spent. |
| F12 | A sentence is in the model's text but not the transcript's (model reworded a word) | The idea quotes words the creator did not say | The idea's `quote` returned to the caller is the transcript's own words for the matched span, never the model's string. |
| F14 | A quote said over longer than the length the model chose (2026-12-04: a 5.18 s quote with a 3 s window lost "gol katkısı olan ikinci oyuncu") | A scene that stops before the fact its idea promised; the frame check refuses it as `off_idea` | The window runs to the quote's last word, for a cover and a segment. |
| F15 | A quote said over more than a fixed scene cap (4 s until KRI-1781, which dropped every longer fact, 22% of Turkish sentences; 8 s after #2716) | No scene for a long fact, or one cut before it | Kept whole, for a cover and a segment: the EN 8.92 s list and the TR 9.14 s and 9.34 s (segment) quotes play to their last word, as do the TR 4.38 s and 4.02 s quotes. Only the editor timeline (`MAX_SCENE_S`) still refuses a quote as `quote_too_long`. |
| F16 | A window that would end mid-quote because the next card or the last second comes first | The same, cut by the card or the tail | Refused, never shortened: `overlaps_card` / `in_tail`. |

## Evidence

`pytest tests/evals/test_scene_proposer_evals.py` (replay, no network, no spend) runs:

- **Ten real Talking transcripts, 5 English and 5 Turkish** (`tests/fixtures/scene_idea_talks.json`).
  Each entry names an existing fixture and the path to its word list, so the words are the repo's
  recorded whisper output and are not copied. They are real takes from prod jobs and team test kits,
  and several use made-up brand names (Curvan, Lumo, Vila); the two "nothing to show" answers are
  the author's judgement. Two are "nothing to show" talks (an English waiter
  exchange, a Turkish chat about asking for likes); the expected answer is no ideas and no drops.
- **Hand-authored model answers** for each. They go through the real agent (prompt render, JSON
  parse) and the real service. Nothing here is a recorded model reply.
- **One bad answer per failure row (37 controls)** replayed on the same real words, each with the
  exact drop reason it must get. Mutating the service (use `overlay_generation._tokens`, ignore the
  sentence id, drop the hook rule) turns the matching controls red.
- `tests/routes/test_scene_quote_window.py` replays the 2026-12-04 incident (F14, F15) on a Turkish
  take timed as before the first video, follows its row into the make, and runs an idea shorter
  than its quote through the real routes on Postgres to the designer's passage.
- One run with the real clip records (KRI-1028) and the real brief and request (KRI-1176): both reach
  the prompt, a clip's own transcript does not, and the trace projection holds none of them.
- An independent re-check of every kept idea from the raw words: the quote is what was said between
  its two times, inside its own sentence; the scene keeps the speaker on screen and clear of cards
  and of the other ideas.

`docs/reviews/kri-1708/report.json` is the artifact: per talk the ideas (quote, time, mode, start,
length) and drops, and per control the result.

Sources of the ten transcripts and their take lengths are in the fixture. Three real-data findings
shaped the code: a sentence can begin the instant the previous one ends (so words are handed to
sentences in order, not by time); whisper writes a zero-length last word, so a take length equal to
the last word's start loses that word; and `overlay_generation._tokens` treats `Işık` and `ışık` as
different words, which is why this module folds with `app.text_fold.word_key`.

### Not proven

- Live, judge and shadow eval modes cannot run this agent yet: it has no `eval_runner` branch, no
  structural check and no stamped fixtures, because nothing records a live answer. Add them with the
  first approved paid run.
- What the live model answers. The answers are hand-authored, so "a transcript with nothing to show
  returns no ideas" is proven for the checks around the model (an empty answer yields no ideas and
  nothing invented), not for the model's own restraint. A paid live eval needs approval.
- That the ideas are good. Taste is the model's and the prompt's; only the quote, the time and the
  placement are checked.
- Anything on a device. Nothing is rendered or routed.
