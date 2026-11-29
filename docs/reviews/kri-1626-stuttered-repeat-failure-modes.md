# KRI-1626 Cusco DJI T1: a stuttered word ("son … son kısımlarındayız") stays in and its caption splits

Run: prod job `d988bb99`, chat "Good Take with Tight Pauses and Turkish Captions", build 2016,
server `80c96b04c`, 2026-11-17 (parent KRI-1522). Phone Talking, two takes, "Clean up speech"
approved. In take 2 (kit clip `T1_02.mp4`) the creator says "…artık son", hesitates and says
"son kısımlarındayız". The finished video still says "son son" and shows it as two caption
lines: `Evet arkadaşlar, Coricancha'nın artık son` / `son kısımlarındayız şimdi, son`.

## Root cause (from the job's own data and the kit clip)

All times are source seconds of take 2, from `tests/fixtures/kri1626_cusco_t1/stutter.json`.

| What | Times |
| --- | --- |
| Voice band (300–3400 Hz, 50 ms RMS, speech = 10 dB over the floor) | "son" 3.80–4.05, non-speech 4.05–4.75, "son" 4.75–4.95, then "kısımlarındayız" |
| Voiced runs (KRI-1017 detector) | 3.825–4.045 and 4.785–4.965 |
| The analysis's ambient silence span | 4.130–4.792 |
| whisper-1 "son," | 3.76–4.18 |
| whisper-1 "son" | 4.18–4.98 (its head stretched back over the pause) |

The word is said twice. Local whisper.cpp hears "artık son" on 3.2–4.15 s and "Son
kısımlarındayız şimdi." on 4.6–5.9 s; Gemini's clip transcript and whisper-1 both have "son
son". (whisper.cpp on the whole take writes one "son": a language model smooths a stutter away,
which is why three transcripts had to be checked against the sound.)

1. **The audio.** Cleanup has four cut rules: lexicon fillers, soundful gaps, silent pauses and
   abandoned takes the retake agent flags. A real word said twice is none of them, and the retake
   agent (a sentence-level restart detector) returned no span for this take. With both word fixes
   off, the analysis on the job's words and the clip's silence spans reproduces prod's three cuts
   for this take exactly (8.025–9.37, 12.865–16.07, 19.7–19.9): the stutter is untouched, and in
   prod the 0.66 s hesitation stayed too, hidden under the second stamp. On today's main
   (`mixed-gap-v12-stretched-pairs`) the stretched-pair trim exposes the hesitation and rule 3
   cuts it to 0.25 s, so the video would now say "son son" back to back.
2. **The captions.** `captions._split_sentence_by_budget` picks the cheapest place to break a
   sentence that is too long for one caption. A clause end costs nothing and a spoken pause
   lowers the cost. whisper-1 writes a stutter as "son, son": a comma and a pause, exactly
   between the two copies, so the break lands there. Caption correction then proposed dropping
   one "son" and the word guard put it back (right: the audio still has it).

## The change

1. `app/pipeline/speech_repeat.py`: a deterministic rule finds a word said twice in a row with a
   silent hesitation between the copies, mid-sentence, and hands the FIRST copy to the cut
   planner as a one-word retake span (the same snapping, voice-guard exemption, receipts and
   consent fence as an abandoned take). The cut runs from the first copy to just before the second
   one, so the hesitation goes with it. Switch `SPEECH_CLEANUP_REPEAT_CUT_ENABLED` (default
   **off**, like the slate cut: it removes a spoken word); it also needs both retake switches and
   the filler check (for the re-listen). `DETECTOR_VERSION` `mixed-gap-v13-repeats`.
2. `captions._split_sentence_by_budget` and `phone_captions._split_cue_in_time` never break
   between two copies of the same word while another split exists. No switch: it only changes
   where a line breaks when a sentence holds a doubled word.

## Failure modes (written before the code; each is pinned)

How could a repeat cut remove real speech? Unit guards `rN` in
`tests/pipeline/test_speech_repeat.py` (the T1 pair with one condition broken, plus the doubled
words found in the repo's recorded transcripts); end to end in
`tests/tasks/test_kri1626_cusco_t1_stutter_replay.py`.

1. **A doubled word said on purpose, fluently** (Turkish reduplication "yavaş yavaş", "güzel
   güzel", "tek tek"; "very very"; "had had", "that that"; "bye bye"; names like "Bora Bora"):
   no silent pause between the copies. The rule needs a stamped gap of `MIN_PAUSE_S` (0.4 s)
   that the silence spans confirm; a fluent pair has none (`r1`).
2. **An emphatic repeat with a pause** ("çok… çok güzel", "never… never again", "no, no"):
   intensifiers, yes/no words, greetings and interjections are on a keep list in EN/TR/DE and
   are never cut (`r2`). An emphasised content word outside the list ("big… big trouble") is the
   residual risk; the word is still said once.
3. **A second speaker echoes a word, or a one-word answer is repeated** ("…name again, sorry?
   Maximo. Maximo.", "What's your name? Lucas. Lucas, yeah.", "Okay, provolone. Provolone
   grilled cheese", "Tamam. Tamam.": all in the recorded transcripts, one with a 0.66 s gap).
   The first copy must be mid-sentence: the word before it must not end a sentence and must run
   straight into it (gap up to `MAX_FLOW_GAP_S`), and the first copy must not end a sentence
   itself (`r3`).
4. **A repeat that opens a sentence** ("Ve… ve sizi"): refused by the same gate, because an
   answer-and-echo looks the same. Not cut (recall given up for precision) (`r4`).
5. **The second copy is a sentence of its own or ends a clause** ("…the end. End." / "Nice, nice,
   cheers"): the kept copy must carry no closing punctuation and the next word must follow it
   within `MAX_FLOW_GAP_S`: the speaker restarted the word and carried on (`r5`).
6. **Numbers** ("1810, 1810", "20 20"): a token with a digit is never a stutter (`r6`).
7. **Three or more copies** ("work, work, work", "bla bla bla", "Location Location Location"):
   a rhythm, not a stutter. Exactly two copies only (`r7`).
8. **A list where one item ends on the word the next begins with** ("dulce de leche, leche
   condensada": in the recorded transcripts, fluent). Fluent is kept by 1; read with a 0.4 s
   breath between the items it has the same shape as a stutter. Residual risk, and the reason
   the switch ships off (`r8` pins the fluent case).
9. **A filler** ("um um", "ııı ııı"): rule 1 owns fillers; never a repeat (`r9`).
10. **whisper wrote the word twice but it was said once.** Each copy's stamp must hold a voiced
    run and room for its syllables, the pause between them must be voiceless (`r10`), and the cut
    is re-listened: after it, the kept copy and the words on both sides must still be heard, or
    the cut is dropped. A cut that could not be re-listened (no transcriber, over
    `RELISTEN_MAX_CUTS`, ffmpeg fault) is dropped too: fail closed, unlike a filler cut (replay
    controls "the kept copy is not heard", "the word before is not heard", "cannot re-listen").
    The kept copy is always judged, however long its stamp; a refused cut gives back everything
    it had merged in except the voiceless hesitation, and leaves no `diagnostics.repeats` entry.
11. **Quiet speech in the "pause"** (a word whisper missed between the copies): any voiced run
    in the pause refuses the pair (`r11`, replay control "voice in the pause").
12. **A long break between the copies** (the speaker stopped, then started a new thought with
    the same word): gaps over `MAX_PAUSE_S` (3 s) are left to the pause rule (`r12`).
13. **The cut eats the kept copy's head** (its stamp starts after its voice does): the cut ends
    `PAD_S` before the second stamp, so one silence span must cover the gap up to that point; a
    gap whose last stretch silencedetect did not confirm is refused, and a head still stretched
    over the pause leaves no stamped gap at all (`r13`). The replay asserts no cut overlaps the
    second copy's voiced run or the 0.1 s before it.
14. **The cut eats the word before** (the first copy's stamp starts early): the planner never
    crosses the previous word's end + `PAD_S`; the replay asserts "artık" keeps its voiced run and
    the re-listen must hear it.
15. **The retake agent already cut the stretch**: a repeat inside or touching a detected retake
    or slate span is skipped (`r15`).
16. **A zero-length or squeezed stamp** ("form, form" stamped 0 s long in Cusco T2): a copy
    faster than `SQUEEZE_MAX_SYLLABLES_PER_S` is not judged (`r16`).
17. **Switch off / retakes off / filler check off**: byte-identical to before; no repeat is
    looked for (`r17`, replay control "switch off").
18. **Consent**: the cut is a retake-kind cut, so it needs the same reviewed consent as a
    restart and is counted as one; no new reason string reaches the phone.
19. **Captions drop the wrong word**: captions are rebuilt from the words left after the cut
    (`remap_words`); the first copy lies wholly inside the cut, the second wholly outside. The
    replay asserts one "son" before "kısımlarındayız" and every other word unchanged.
20. **Other takes change**: every recorded word list in `tests/` and the kit takes with audio
    were scanned with the rule on (below).

How could the caption rule break captions? Guards `cN` in
`tests/pipeline/test_caption_repeat_break.py`.

1. **No split is possible without the break** (two long identical words that only fit a line
   each): the rule is dropped for that sentence and the old split is used (`c1`).
2. **It forces an extra caption**: allowed, the fewest-captions rule only counts splits that
   keep the pair together (`c2`: the T1 sentence still makes three captions).
3. **Two sentences** ("Bu son. Son hikaye…"): a sentence end between the copies is a real
   boundary and still splits (`c3`).
4. **Punctuation and case** ("son," / "Son"): compared folded, punctuation stripped; "şu" and
   "su" stay different words (`c4`).
5. **A sentence without a doubled word**: byte-identical split (`c5`, and the existing
   `test_phone_caption_cue_budget.py`).
6. **The in-time split** (`_split_cue_in_time`, used when a caption will not fit the frame)
   falls on the pair: it takes the next best cut, or none (`c6`).

## Evidence (offline, no paid calls)

Real-audio replay of the kit clip `T1_02.mp4` (16 kHz mono, real ambient silence detection, real
voicing detector and voice guard, the job's words), with local whisper.cpp (large-v3-turbo) as the
re-listen:

| | Cuts | The stutter | Heard around it |
| --- | --- | --- | --- |
| prod (`v9`, word fixes off) | 8.025–9.37, 12.865–16.07, 19.7–19.9 (prod's own, exactly) | both copies, 0.66 s apart | |
| main (`v12`) | + 4.255–4.667 (silence) | both copies, 0.25 s apart | "Artık son Son kısımlarındayız şimdi" |
| switch on (`v13`) | 3.76–4.671 (retake) instead | one copy, 0.12 s after "artık" | "artık son kısımlarındayız şimdi" |

The cut take (14.2 s) transcribes locally as "Evet arkadaşlar Coricancha'nın artık son
kısımlarındayız şimdi son hikayeyle size burayı bitireceğim. Coricancha sadece bir mimari harika
değil kutsal bir yer ve inkaların dünyaya nasıl baktığını anlatıyor." Captions built from the
words left: `Coricancha'nın artık son` / `kısımlarındayız şimdi, son hikayeyle` / `sizi de buraya
bitireceğim.`; with the repeat kept: `Coricancha'nın artık` / `son, son kısımlarındayız şimdi,
son` / `hikayeyle sizi de buraya bitireceğim.`

| Other take, switch off → on | Cuts | Words |
| --- | --- | --- |
| Cusco T2 (51.9 s, its "form, form" stamped 0 s long) | 13 → 13, identical | identical |
| Cusco T3 (45.1 s) | 13 → 13, identical | identical |

Recorded word lists under `tests/` (222 distinct lists, 4,586 words, 201 doubled-word pairs),
judged on the transcript alone with every stamped gap of 0.1 s or more counted as confirmed
silence and every stamp as voiced (the most permissive acoustics): no pair is taken. The pairs
with a real gap are all refused by a text gate: "…name again, sorry? Maximo. Maximo." (0.66 s),
"Tamam. Tamam. Tutsana." (1.6 s), "What's your name? Lucas. Lucas, yeah" (0.3 s), "Okay,
provolone. Provolone grilled cheese" (0.26 s), "diyebiliriz. Diyebiliriz." (0.26 s).

Every gate was broken in turn (32 mutations across `speech_repeat.py`, the analysis wiring, the
caption splitters and `text_fold`): each one fails a test.

Not done: a phone render. The switch ships off; the runbook lists the two phone checks to run
before it is turned on.

## Seen, not changed

- Row wrapping inside one caption is done by the text layout; when both copies are in one
  caption they are on screen together, on one row or two.
- The cloud 14-word splitter (`_split_sentence_groups`) is untouched (frozen cloud path).
- `split_cues_by_words` (a creator asks for one or two words per caption) chunks by position and
  can still put the copies in two captions: with one word per caption there is no other way.
- The zero-length third "son" (5.96–5.96, before "hikayeyle") is whisper's stamp; not this
  ticket.
