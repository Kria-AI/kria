# KRI-1783: an applied editor edit must not be reported as a failure

## Request

Linear KRI-1783 (Emir, 2026-12-08): the iPhone editor's AI chat says it could not do an edit
that it did apply. The title or Visuals change is in the timeline and the preview, but the chat
line says "Couldn't ... (Nothing changed for this)" and the lead says "I couldn't do that."

## Expected outcome (acceptance)

1. An applied change the creator asked for is acknowledged once, on the line of that ask: "Have
   a look" with what changed, or "Partly" with what changed and what the copilot declined.
   Never "Couldn't" over a change the same draft holds.
2. The `draft_applied` event of the turn names the submitted request (`turn_id`) and the head
   draft the phone loads for its preview (`draft_id`, `draft_revision`); that draft holds the
   change the line names.
3. A redelivered worker run, or the phone resending the same message after a slow or failed
   refresh, is the same request: no second draft and no second line.
4. A real failure still reads as one and names what did not change: an ask about one thing whose
   turn changed another ("make the music louder" on a font, "make the title bigger" on a move)
   stays "Couldn't", with the other change under "Also changed".
5. The lead never says "I couldn't do that." over a draft that changed. With every ask failed and
   something else changed it reads "Here’s what changed and what I couldn’t do."

6. A mixed turn (one message, two asks: one applies, the copilot declines the other) gives each
   ask its own line and outcome ("Have a look"/"Done" vs "Couldn't" with the copilot's reason),
   names the applied change once (never under "Also changed"), leads "Here’s what changed and
   what I couldn’t do." (or "I did 1 of your 2 asks." when the applied ask is checked), and a
   retry of that turn writes no second draft, revision or line. Offline rows `mixed-*` in the
   fixture; Postgres journey
   `test_a_mixed_turn_names_each_outcome_and_a_retry_applies_nothing_twice`. All four fail on
   the code before this fix ("Couldn't: Turn the title into an intro style (Nothing changed for
   this)").

## Root cause (production evidence)

Read-only admin trace of editor `draft_applied` events, 2026-11-24..2026-12-08: in 6 of 25 the
ask's receipt was `not_possible` ("Nothing changed for this", or the copilot's decline) while the
same draft held the change, listed under "Also changed", with `reply_lead` "I couldn't do that."

| Thread / turn | Draft rev | Ask (chip text) | What the draft held | Offline case |
| --- | --- | --- | --- | --- |
| bd3d9b49 / 7f662df9 | 4 | Place overlays | 2 pictures added; 1 declined by the copilot | `place-overlays-en/tr` |
| 216ffc4a / cf685241 | 7 | Place overlays in the right moment | 3 pictures added; 1 declined | `place-generated-overlays-en` |
| a92e8dff / b1d4f608 | 5 | Add an intro style | opening text restyled | `title-intro-style-tr` |
| a92e8dff / af06d635 | 7 | Place them all top left | 1 generated picture moved; uploaded ones declined | `place-them-top-left-en` |
| a92e8dff / 1763e427 | 18 | Turn the title into an intro style | opening text restyled | `title-intro-style-en` |
| e530360b / 1c9504fd | 9 | two asks: a text on the first picture, explanations | 12 texts added; one ask declined | not reproduced (see gaps) |

Cases live in `src/apps/api/tests/fixtures/kria_replay/kri1783_applied_edit_outcome/fixture.json`
(synthetic words and pictures). On the code before the fix 14 of the 17 offline tests fail with
production's own lines; the Postgres journey (`test_kri1783_applied_edit_outcome_postgres.py`)
fails with "Couldn't: Turn the title into an intro style (Nothing changed for this)." and the lead
"I couldn't do that."

The receipt binder (`app/kria/editor_receipts.py`) judged each ask only by what its words named:

- "place" is a position cue, judged on text position only, so pictures placed for "Place
  overlays" were not counted.
- A text chat wrote (`kria-…`) is never classified as a title, so a title ask on a draft with no
  title row read the restyle of its opening text as off target.
- A text ask's default lanes are wording/added/removed, so a restyle never counted for it.
- A copilot decline matched to the ask made the whole ask "Couldn't"; one it could not match by
  words was dropped.
- The lead counted only the receipts, so all-failed read "I couldn't do that." even though the
  turn's draft changed.

The iPhone preview path is not the cause: the phone shows the head draft the event names, and
its "still being applied" / retry states are covered by `SavedIntroPreviewTests` (#2614).

## Fix

- On the ask ledger path (`KRIA_ASK_LEDGER_ENABLED`, on), an ask the diff found nothing for owns
  the leftover changes on its kind's lanes and fields (the brief's `kind`, no new word lists per
  KRI-667); a `text` ask's restyle counts only when it targets a title or label. A cued ask keeps
  that only when its cue was judged on texts by assumption (its words name no text), and when it
  names a place, size or level only on the lanes that carry one (picture cards, the speaker's
  frame, caption place/size). The receipt is `partial`: "Have a look" (unchecked) or "Partly"
  with the decline.
- On a draft with exactly one text, no title row and no title target, a title ask is judged on
  that text.
- On that rescue path, what the copilot declined of a turn's only ask is named on its line; an
  ask the diff met keeps "Done" beside a decline it cannot match by words.
- `outcome_lead(changed=...)`: the editor lead counts the "Also changed" line. This is not behind
  the ledger flag: the runtime passes the extras on both branches.

## Known gaps

- An ask whose kind names another object (pictures asked as a `text` ask) keeps "Couldn't",
  with the pictures under "Also changed"; only its lead changes. So does a style ask typed
  `text` with no title word ("Add an intro style" as `text`; the replay types it `style`, the
  brief rows are not in the trace).
- A rescued ask that names a place or size is not checked for the direction: an overlay moved
  to the bottom for "move it to the top" reads "Have a look", never "Done".
- A cued ask on another object's lane ("same font as the title" read as a reference, 2c93ac38)
  is unchanged.
- With several asks, a decline that shares no words with any of them is still dropped.
- e530360b (two asks, 12 texts) is not reproduced: the brief rows are not in the admin trace,
  and a one-ask reconstruction already reads right (`text-on-first-picture-en`). Its lead no
  longer says "I couldn't do those." over the 12 texts.
