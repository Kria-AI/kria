# fenerbahce-lask-part-fit

Prod thread b165db1a, capped live run `kri-1859-part-research-2026-12-20` ($0.358, switch on in a
development ledger only). Every fact was real and approved, and 3 of the 6 lines sat over the
wrong footage: the market's name as the hook over her arrival and again as the next heading, "We
started in the Old Town at Domplatz." (her route, which no fact states), and "Lit by 400,000
LEDs." over a night street of red flares. The Konditorei Fürst photo sat under the market's line.

    make kria-replay FIXTURE=fenerbahce-lask-part-fit

The scorecard is `scripts/kria/score_fenerbahce_lask_part_fit.py`, and
`tests/kria/test_fenerbahce_lask_part_fit_replay.py` runs it in CI (KRI-1901). It reuses the
part-research scorecard's plan and `prepare`: the real worker plan of
`fenerbahce-lask-mixed-capture` through the real `research_preview.prepare` and
`researched_text`. No model call, no network.

## What the fixture holds

| Key | What | Provenance |
| --- | --- | --- |
| `topic_facts`, `part_searches` | The three searches' cited facts (exact text and sources) and queries. | Recorded (live report). |
| `writer_answer` | The writer's answer: hook, captions, window ids, cited facts, where each was placed. | Recorded, except each `visual_quote`: the report keeps placed texts, not the raw answer, so each quote is a phrase of its window's own clip records that places the recorded span on main. |
| `placed` | The live placements. | Recorded. |
| `labels` | What each clip shows, what each part fact is about, and the clips a line from it may sit over. | Hand-labelled from the clip records and fact texts, independent of `researched_text`'s setting table. |
| `expected` | Each part's query on main and now, words that must never reach a search, the Konditorei photo's span. | Answer key. |
| `late_reject` | Live run `kri-1901-part-fit-2026-12-23` ($0.3843): its deadline (130 s), when the writer answered (91.7 s), each search's and the writer's latency, the part receipts and the failed result (a colon hook, no time for a correction, no text at all). | Recorded (report and agent_run log lines), except the review latency (the slowest prod review of the thread; this run never reached one) and the hook's words (stubs: the report kept no answer). |

Failure modes 13-25 replay `late_reject`: a writer answer refused with less of the deadline left
than a correction needs (`_CORRECTION_MIN_S`). `--red-control late` reproduces the failed result
on main.

A part's search answers with that part's recorded facts whatever words it asks, so the new Linz
query ("flares in Linz") gets the facts the old one found: a counterfactual, labelled as such.

## What it does not prove

The writers are stubs: the recorded answer, the recorded lines where their footage is offered
again, and one that follows what it is offered. The replay proves where the server lets a part's
fact go and what it refuses. It does not prove the live writer picks a fitting fact, or what the
new Linz query finds: a capped live run does that. The Konditorei photo (1.2 s) is too short for a
line of its own, so its facts stay unused (`NOT_MET`).
