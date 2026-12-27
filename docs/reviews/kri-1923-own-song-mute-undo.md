# KRI-1923: Undo of a saved clip mute is lost on a Montage with the creator's own song

## Request and expected result

On a guided Montage that plays the creator's own song: mute a clip, Save, Undo, Save
again. The clip's own sound should be back in the phone's recipe. On `main` it stays
silent.

## What the phone sends (read from `src/apps/ios`, not changed)

- Every clip row the phone opens comes from the server (`_guided_v2_slot_rows`), which
  writes `muted: true` on a muted clip and leaves the key out on a heard one.
- The phone keeps each row as `raw` and sends it back (`NativeEditorDocument.encodeSlot`
  merges `raw`), so a muted clip is always sent with `muted: true`. Split copies the row,
  so both halves keep it (`splitSelectedClip`).
- The clip sound button writes `muted` true or false (`writeClipSound`). Undo restores the
  document as it was, so the row goes back to having no `muted` key.
- The phone sends `timeline_slots` only when the timeline changed. A text-only Save sends
  no clip rows at all.

So a clip row in a phone Save always says the whole mute state: `true` is muted, a missing
key is heard. The server read a missing key as "keep the saved mute", which is right for
the server's own callers (chat edits, craft edits) that build rows without the key, and
wrong for the phone.

## Fix

In the phone's Save route (`POST /plan-items/{id}/variants/{v}/editor-commit`), on a
guided edit, a clip row that leaves `muted` out while its saved clip (or, for a new half,
the clip it was split from) is muted is sent on as `muted: false`. Rows of heard clips are
left as they are, so nothing else in the stored revision changes. Server callers of the
shared Save code are not touched and keep "missing keeps".

The iPhone is not changed: the server can tell the cases apart by who is calling.

## Ways this could go wrong

1. The undone Save still plays the clip silent (the bug).
2. A Save that leaves the clips alone (text only) unmutes a muted clip.
3. A clip Save of something else (trim, reorder) that sends the muted row with
   `muted: true` loses the mute.
4. A split of a muted clip sends a new half the server never knew; it must stay muted
   when the phone sent `muted: true` on it.
5. Chat or craft edits, which build rows without `muted`, start unmuting clips.
6. An explicit `muted: true` or `false` from the phone stops working.
7. Raising one clip's volume while the video's original sound is off mutes the other
   clips (explicit `muted: true`) and sets the original level to 1. Undo of that must
   bring those clips' sound back.
8. Rows of heard clips change shape in the stored revision (hash churn on every Save).
9. An older phone build that drops the `muted` key from rows would unmute a clip a chat
   edit muted. Every build that can show a muted clip keeps the key (rows are sent from
   `raw`), so this is accepted.

## Tests

`src/apps/api/tests/kria/test_guided_own_song_mute_undo_postgres.py`, through the real
Save route on Postgres. Covers 1, 2, 3, 4, 6, 7, 8. Red on `main` for 1, 7, 8 and the
reopened draft; green with the fix. Case 5 is covered by the existing
`tests/routes/test_phone_song_editor_commit.py` (calls the shared Save code directly, so a
mute still survives an unrelated Save there) and the chat/timeline tests, which stay green.

## Not fixed here

Undo of the volume raise in 7 also needs the video's original level to go back. The phone
sends a `mix` with no `original_level` after that Undo, and the server reads that as "keep
the saved level", so after the fix all clips are heard at level 1 instead of the song
playing alone. That is a different rule (the mix lane, shared with other edit types) and is
left as an open decision; `test_7b_…` is `xfail(strict=True)` and shows the level stays 1.0.
