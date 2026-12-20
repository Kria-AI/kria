# fenerbahce-lask-mixed-capture

Prod thread b165db1a (2026-12-19, TestFlight 2241, protocol 77). The Salzburg/Linz away trip
reused from the library: 4 videos and 15 photos. 13 items carry the phone's capture reading, 6
photos carry none. The card (confirmed by the creator) played the arrival photo eighth, two
stadium photos among the Salzburg market photos' neighbours and before the Linz street videos.

    make kria-replay FIXTURE=fenerbahce-lask-mixed-capture

The scorecard is `scripts/kria/score_fenerbahce_lask_mixed_capture.py`;
`tests/kria/test_fenerbahce_lask_mixed_capture_replay.py` runs it in CI. No model call, no
network, no database.

## What the fixture holds

Built from the read-only admin GETs of the thread (events, turns, plan-item debug, agent trace).

- `creator_request`: her first message, verbatim.
- `clip_assignments` / `visuals`: each item's media id, kind, clip-record subject/description
  (clips: setting) as the clip-request resolver read them, and its file name in the prod shape
  `<phone asset id>-<original name>` with a synthetic asset id; a name that was itself a uuid
  stays a uuid, so it carries no camera number.
- `capture`: the 13 dated items carry the phone readings of the same files from thread b44103a6
  (`fenerbahce-lask-trip`), matched by proxy file and photo subject. The 6 undated photos carry
  none. The capture itself is not exposed by any read-only route; this split is exact because
  the recorded ledger base (`recorded.base`) is reproduced only with exactly these six undated.
- `creator_strategy`: the draft's strategy (turn 3f215137, rationale and hook dropped) with the
  resolved order row the clip-request resolver produced for the clip-intent planner's
  `order first "Salzburg pictures"` (8 members, run 05:22:48); its label row orders nothing and is
  left out.
- `brief`: the draft's rows that bear on order and photos: two style rows ("create a vlog",
  "Fast switch between images") and one full-screen photo row per photo (r5-r19). The brief text
  is not in any read-only response; the approval receipts (events 13 and 26) name r1-r20, and
  none is an order row (an order row is settled before approval and reads executable; r1, r2, r4
  and r20 read "can't check before the video is made", r3 is the researched match text).
- `recorded`: the ledger base and the seated entry of event 11, and the confirmed card of event 22.

## Why the six photos are undated

IMG_7349, IMG_7350 and the `5289c63b` jpg are the three library orphans of thread 88edb12f
(same library asset ids): their first post was deleted, so no reading survives to copy
(`media_library_capture`). IMG_7332, IMG_7357 and the `2102e122` jpg never sat in a post that held
a reading; why the phone sent none for them is not visible from the server.
