# fenerbahce-lask-trip

Prod thread b44103a6 (2026-12-15). One away-match day: 10 photos (a Salzburg Christmas market in
the morning, the stadium at night, one more the next evening) and 6 videos (Linz streets before the
match, the stands during it). The creator's request said nothing about the order. The phone montage
played the clips in upload order with the photos spread evenly between them
(`ordering_basis: attachment`), so the morning market ended up between the goals. The clip-order
card listed the 6 videos only.

    make kria-replay FIXTURE=fenerbahce-lask-trip

The scorecard is `scripts/kria/score_fenerbahce_lask_trip.py`; `tests/kria/test_fenerbahce_lask_trip_replay.py`
runs it in CI. It replays the scrubbed job through the real card base (`story_parts.ledger_base`),
`clip_order_card.build_card`, `build_render_contract` and the worker's montage plan
(`_plan_phone_unified_montage`). No model call, no network.

## What the fixture holds

Built from the read-only admin GETs of the failing job. Kept: the creator's request, the approved
strategy and brief, each clip's capture time, geocoded place, phone original shape and clip-record
setting/subject/description, each photo's capture time and place and its proposal-time subject and
description, and the plan prod recorded (`recorded`). Removed: the user id, storage prefixes,
library ids, coordinates and file names.

## What it shows

| Part | Items | When (UTC) |
| --- | --- | --- |
| Altstadt, Salzburgo | 7 photos | 10:39 to 11:24 |
| Innere Stadt, Linz | 3 videos | 16:56 to 17:52 |
| Froschberg, Linz (the stadium) | 2 photos, 3 videos | 19:30 to 19:59 |
| (no place) | 1 photo | next day, 22:14 |

The plan named three parts; the photo taken the next evening is a fourth and plays last. The
draft selected 14 of the 16 items, so the montage plays 14 and the card over that selection lists
the same 14 in the same order; the card over everything lists all 16.

## The researched text (KRI-1816 PR 2)

Prod also wrote 8 sourced rows (design B1) from 10 cited match facts and laid them over the whole
video: goal lines over the Salzburg market photos and the Linz streets before kickoff. The fixture
keeps those facts (public sources) and rows as `recorded.research`. Checks 8 to 14 run the real
pre-approval research step (`research_preview.prepare`) over the worker's plan, with the search
replaying those facts and a stub writer. With the story parts, the writer is offered only the
three windows over the stadium and the next evening's photo; the market and the city walk stay
bare, and the hook over the market names the occasion. The recorded rows fail the same test
(negative control).

## Text for the parts before the match (KRI-1857, `STORY_PART_RESEARCH_ENABLED`, off by default)

With KRI-1816 the market and the city walk stayed bare. Now each of them (at most two parts) is
searched on its own, beside the match: for her words about it when she answered the story
question, else its place and month ("Altstadt, Salzburgo, Áustria, December 2026"). A part's
facts are written only over that part's windows.

`part_searches` holds what those searches return in this replay. They are hand-written stand-ins,
one claim per line from the public page each cites (salzburg.info, oberoesterreich.at,
upperaustria.com, read 2026-12-18), not recorded provider answers: no live search was run for
this fixture. The Linz answer also carries the match result, which the part's search must drop.
Checks 25 to 35 replay them with the switch on; checks 8 to 14 run with it off, as before. The
lines over the parts are the stub writer's, not a model's.
