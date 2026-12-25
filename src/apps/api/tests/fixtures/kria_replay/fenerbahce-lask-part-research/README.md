# fenerbahce-lask-part-research

Prod thread b165db1a (2026-12-19). The creator asked for a vlog of Fenerbahçe's away match at
LASK with "details from the match", over photos of her Salzburg arrival, the Christmas market,
the Konditorei, the Linz streets and the stadium. The match facts landed; the trip before it
stayed bare ("not giving any details about the pregame visits doesn't follow my instructions").

    make kria-replay FIXTURE=fenerbahce-lask-part-research

The scorecard is `scripts/kria/score_fenerbahce_lask_part_research.py`, and
`tests/kria/test_fenerbahce_lask_part_research_replay.py` runs it in CI (KRI-1859). It runs the
real worker plan of `fenerbahce-lask-mixed-capture` through the real `research_preview.prepare`
and `researched_text`, with the topic search's recorded answer and latency from
`fenerbahce-lask-research` (execution 3f215137#1). No model call, no network.

## What the fixture holds

| Key | What |
| --- | --- |
| `research` | The research ask as b165db1a's brief worded it. |
| `part_searches` | Hand-written stand-ins for a part's own search, reused from `fenerbahce-lask-trip`, keyed by the exact query the replay must send. Any other query finds nothing. Not a recorded search: no part search has run in prod. |
| `expected` | The answer key: each footage part's items, each part's query, and words that must never reach a search (neighbourhoods, a shop's name). |

## What it does not prove

The writer and the reviewer are stubs that write one line per window offered, from that
window's own facts. The replay proves what is searched, when, how long it may wait and where the
facts may go. It does not prove the live writer picks a fitting fact, or that the queries find
good pages: a capped live run does that.
