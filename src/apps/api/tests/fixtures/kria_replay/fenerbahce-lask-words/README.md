# fenerbahce-lask-words

Prod thread b165db1a, plan item c91f28ce (2026-12-19). This is the b44103a6 away-match trip
(Salzburg Christmas market, the Linz streets, the stadium) plus an airport photo and five undated
photos from the stands. Her first message told the story: "...I first landed in Salzburg and took
some of these pictures before going to Linz for the game". Twice after the draft she asked to
"Update the information on the video to match the content".

    make kria-replay FIXTURE=fenerbahce-lask-words

The scorecard is `scripts/kria/score_fenerbahce_lask_words.py`, and
`tests/kria/test_fenerbahce_lask_words_replay.py` runs it in CI. The failure modes, the answer key
and the 21 checks are in the scorecard's docstring. There is no model call and no network.

## What went wrong

| 0:00 to 0:03 | "Champions League in Linz" over three Salzburg photos |
| --- | --- |
| After the hook | Goal lines over Salzburg, the airport and the Linz streets |
| Proof | Two lines quoted a misread sign as what the photo shows ("işlrımıelırvıeş", "LANDFRASSLER") |
| Note | "Not covered: Include details about landing and taking pictures in Salzburg" |

Her message wrote a clip-order ledger entry ("first|salzburg pictures"). The plan therefore
carried an order and named no story parts, and research never saw where each item was filmed.

## What the fixture holds

The fixture was scrubbed from the read-only admin GETs of the draft (the user id, storage
prefixes, library ids, coordinates and file names were removed).

It keeps:
- her typed message;
- the request with its tap lines;
- the strategy and brief;
- the ledger entry, with its `before_ids` and `after_ids`;
- each item's description and on-screen text, as the writer saw them;
- the writer's input and answer, the 8 sourced facts, the review, the preview and the card (`recorded`).

**Stand-ins:**
- The GETs hold no capture times or places. The nine photos and four videos reused from b44103a6
  carry that fixture's capture time and place, because they are the same originals.
- The six items with no capture time carry none. KRI-1871 seats them inside the part they look
  like (or last); with the words switch on they are still judged by what they show.
- With that stand-in, the day's parts still form. The recorded `before_ids` are the incident's
  card order; current main's card follows KRI-1871. Check 1 asks that the carried order still
  hides those parts from the plan when the words switch is off.

**Cut lengths:** prod's clip analysis (its chosen moments) is not in the GETs. The photos land on
prod's exact times (0.0 to 14.4 s), but each video plays 1.2 s in the replay against prod's 1.5 s,
so the replay runs 22.8 s against prod's 24.0 s. The red controls therefore compare structure:
- which items each writer window covers;
- whether any window or the hook carries a part;
- the items under the hook;
- the caption budget.

Prod's writer answer is replayed on prod's own writer slots (`recorded.writer_snapshot.slots`),
which carry the exact times.

**The writer is a stub.** When it is offered the hook, it writes prod's hook. It then writes prod's
lines, in order, over the windows it is offered.

## What changes (`CREATOR_WORDS_TEXT_ENABLED`, default off until every process runs this schema)

- **Parts under her order.** The footage's parts reach research even when her order carried:
  Salzburg, the Linz streets, and the stadium. Undated items are judged one by one, even when
  KRI-1871 seats them inside a part.
- **No match text over Salzburg.** The opening plays over Salzburg, a part the facts are not
  about, so the writer is asked no hook there. Her thread as recorded opens bare; Salzburg and the
  Linz streets stay bare too.
- **Her story answer.** Where she answers the story question (KRI-1816) for a part the facts are
  not about, her answer is shown there word for word, marked `origin: creator`: "I first landed in
  Salzburg" as the hook over Salzburg, "Going to Linz for the game" over the Linz streets (the
  answered checks replay such an answer). Before she approves they are listed in the draft reply
  as "From your message", not on the sources card. Her typed message is never parsed for them
  (the language policy, `test_kri667_no_new_intent_regexes`), and in this thread the question was
  not asked, because her message already named the parts.
- **The facts** sit only over the stadium and the fans in the stands. The four undated fan photos
  are described as Fenerbahçe supporters with flags in a stadium on a snowy night, so they count
  as match footage. The airport photo and the Linz streets do not. The photo of the stadium
  through its fence names neither team, so it is judged off the topic and stays bare.
- **Misread signs.** A sign the camera misread is refused as proof of what the photo shows.

With the switch off, the replay is the draft prod showed her (checks 1 to 3).
