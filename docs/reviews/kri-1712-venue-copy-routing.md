# KRI-1712: Venue copy after the opening

The creator supplied the opening line and asked for the named venue and city to
appear after it. Chat first asked what a caption should say. After the creator
repeated the venue name, chat asked for approval to use the city by itself as an
outro. These were two different misroutes, before the separate first-render failure.

The brief already recorded the exact opening and the venue details after the
opening. The clip inventory read the follow-on display request as a footage
caption. Clip matching found the right kind of clip with confidence 0.90, but
vision could not write the requested copy from the footage. The next Main Creator
reply classified the city as `closing_title`, although neither the brief nor the
existing wording state requested an outro.

| Case | Baseline | With change |
| --- | --- | --- |
| Exact opening plus venue and city after it | Asks for footage caption wording after a vision retry | Keeps both brief rows and does not look for a footage caption |
| Repeat a venue name after the old caption question | Asks to approve city alone as an outro | Runs one correction; takes a different valid answer without surfacing the city approval |
| Corrective reply repeats city-only outro | Same wrong offer | No wording card or silent draft; reports the planning failure |
| Genuine caption on a named clip | Keeps the requested caption | Still keeps exact clip copy and resolves it against that clip |
| Genuine authored wording and research asks | Follow their existing paths | Existing tests stay green |

The two venue failures reproduce with synthetic names and recordings through real
submit, worker, brief storage, inventory, resolver and chat event code using scratch
Postgres. The model transport uses scripted answers; no paid provider, original
media, production change, or native export was used. The installed app is unchanged.
This patch preserves what the creator asked for. It does not prove the actual
venue and city appear after the title in a rendered edit; the first-render work
still owns that result.

Run from `src/apps/api` with a migrated database ending in `_test`:

```sh
pytest -q tests/kria/test_kri945_global_text_journey.py \
  tests/services/test_kri945_whole_video_captions.py \
  tests/kria/test_kri802_question_batch.py \
  tests/kria/test_planner_knows_talking_cutaways.py \
  tests/kria/test_creative_copy_boundaries.py \
  tests/kria/test_creative_copy_planner.py \
  tests/kria/test_copy_catalog.py tests/test_raw_chat_text_readers.py
```
