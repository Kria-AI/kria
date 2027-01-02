# Generated moments as saved groups (KRI-1817)

A generated moment is more than one picture. A title card is a picture, two lines of text, a sound
and a colour grade. The group is the saved record that says which layers belong together and which
paid take fills the picture, so the moment can be opened again and changed one layer at a time,
long after the provider's link has expired.

Off by default: `EFFECT_GROUPS_ENABLED` plus `EFFECT_GROUPS_USER_IDS`. The server makes one kind, the
illustrated opening ([`illustrated-intro.md`](illustrated-intro.md), KRI-1828), and the phone asks for
it there. The phone keeps the groups it reads ("On the iPhone"). Editing them is KRI-1819, the effect
on a cut is KRI-1827.

## The shape, and the two that lost

Every layer already has a home. A card is a `media_overlays` row, a title a `text_elements` row, a
cue a `sound_effects` row. Old builds, chat, Save, Undo and the renderers all read and write those.

| | A. The record points at the rows (**chosen**) | B. The group owns its layers | C. A view over `effect_group_id` |
| --- | --- | --- | --- |
| One patch for phone and chat (KRI-1819) | Group and child name a row; the patch is the row's own edit op | Needs a second set of ops, and the rows are written from the group | Rows can be patched, but there is no child to name and no take to accept |
| An effect on a cut (KRI-1827) | The record is its only home: `placement.type = "cut"` with a picture that has no row | Works | Impossible: there is no row to carry the tag |
| EN and TR on one take (KRI-1828) | `texts` on the child, one `active_take_id` | Works | Impossible: `text_elements` rows have no tag, and a tag cannot hold a second language |
| A project from before | No key is written | Rows would have to be turned into groups | Nothing changes |
| An old build that Saves | It edits the rows it knows and the server keeps the record | It edits a row, the group still holds the old value, and one of them has to be undone | The row schemas drop a tag they do not know |
| Phone and chat edit at once | The row is the one value, merged as today | Two values for one layer | Merged as today |

B fails on the thing that matters most here: a value in two places, and builds in the field that can
only write one of them. C has nowhere to put a take, an approval or a cut.

So **the row wins and the record follows**. What the record repeats from a row (when the picture
plays, which take it shows, the wording in the language on screen) is read back from the row every
time a draft or a Save is stored (`effect_groups.settled`). A client that changes only the record's
copy changes nothing.

A row may be missing. The child keeps its reference, so whatever brings the row back (the phone's
undo, chat's "undo that", an earlier draft) also brings the layer back into its group. A Save drops a
group only when none of its rows is left and nothing is set aside to restore. An effect on a cut has no
row: a Save drops it when both clips of its cut are gone. How it plays is in
[cut-effects.md](cut-effects.md). A loop is a record of version 2 with
`placement.type = "loop"`: [loops.md](loops.md). Her footage changed with AI in a Talking or Voiceover
edit is a record of version 3 (`footage_change`) that names seconds of her file and has no row either:
[visual-asks.md](visual-asks.md), "Talking and Voiceover". It is not a generated moment, so chat and the
inspector leave it out (`effect_groups.moments`).

## The record

`effect_groups` is a list beside the other lanes: on the variant, and in a draft's
`editor_payload.sections` (or flat in a payload that has no `sections`; a flat list beside `sections`
is ignored). The schema is [`effect_group.py`](../../src/apps/api/app/schemas/effect_group.py).

A draft chat wrote can hold a row's lane twice, flat and in `sections`. The record follows the flat
one, because chat's projection and the phone both do.

```json
{
  "id": "opening",
  "version": 1,
  "kind": "illustrated_title",
  "placement": {"type": "cover", "start_s": 0.0, "end_s": 3.0},
  "locale": "tr",
  "children": [
    {"id": "picture", "role": "picture",
     "ref": {"lane": "media_overlays", "row_id": "card-1"},
     "framing": {"portrait": {"zoom": 1.91, "center_x": 0.55, "center_y": 0.52},
                 "landscape": {"zoom": 1.0, "center_x": 0.5, "center_y": 0.5}}},
    {"id": "title", "role": "title",
     "ref": {"lane": "text_elements", "row_id": "title-1"},
     "texts": {"en": {"text": "Lisboa"}, "tr": {"text": "Lizbon"}}},
    {"id": "cue", "role": "cue", "ref": {"lane": "sound_effects", "row_id": "cue-1"}},
    {"id": "grade", "role": "grade",
     "grade": {"brightness": 0.0, "contrast": 0.1, "saturation": 0.0, "warmth": 0.2}}
  ],
  "sources": [
    {"role": "start_frame", "media_id": "take-1", "start_s": 12.9, "end_s": 12.9,
     "sha256": "…", "framing": {"zoom": 1.91, "center_x": 0.55, "center_y": 0.52}}
  ],
  "active_take_id": "5f0c…",
  "takes": [
    {"id": "5f0c…", "state": "accepted", "asset_id": "91aa…", "sha256": "…", "duration_s": 3.0,
     "original": {"sha256": "…", "duration_s": 3.042, "fps": 24.0, "width": 1280, "height": 720},
     "provider": "fal", "model": "alibaba/happy-wan/image-to-video", "prompt_version": "…",
     "input_sha256": ["…"], "approved_digest": "…", "parent_revision": 7}
  ]
}
```

- `id` shares its namespace with `effect_group_id` on cards and sounds. A row may carry the tag, and
  the existing delete-together rule still works. Membership is the record's `ref`, not the tag.
- `placement` is one of three. `cover` plays over the video and `segment` is a part of its own:
  both take their times from the picture's row. `cut` names the clips on each side of a cut, how long
  the effect lasts, its `balance` (the share before the cut) and `bypassed`. It holds no seconds,
  because the cut says when, so a reorder or a trim never leaves a stale time behind.
- A `cut` with no take is the native placeholder. Its picture child has no `ref`: the active take is
  the picture.
- Order in `children` is the order of the layers. Captions are named by their time range, since a
  caption has no id that survives every edit. The creator's own sound and music are not children:
  no group touches them.
- `takes` are receipts the server writes from the paid operation (`take_receipt`). There is never a
  URL or a storage path. `asset_id` is the Visual, `sha256` the 1080x1920 copy that plays and
  `original` the provider's own file, the one a landscape edit needs.
- `parent_revision` is the draft revision the take was ordered from. Draft revisions only go up, even
  through Undo, so a group needs no counter of its own.
- `held` on the picture or a line of text is its row, set aside when it is hidden or taken out, so it
  can go back exactly.
- A record whose `version` this server does not know is kept as it is and never edited.

## Takes

A finished take changes no draft. It is a `GeneratedMediaOperation`, as a cutaway's take already is,
and it is a candidate until the creator accepts it. So a job that lands late cannot replace a newer
manual edit. The lane that orders a take for a group passes
`metadata={"effect_group": {"id", "parent_revision", "prompt_version", "input_sha256"}}` to
`submit_video_job`.

[`effect_group_takes.py`](../../src/apps/api/app/services/effect_group_takes.py) has the moves:
`accept_take` (also how an earlier or removed take comes back), `reject_take` and `remove_take`. Each
writes one draft revision, so Undo takes it back, and none of them can reach the provider. A card
longer than the take it gets is shortened to it.

Not covered: a scene that plays as its own part of the video (`placement.type = "segment"`). The
record is saved and follows its row, but `accept_take` and `remove_take` refuse it
(`picture_unsupported`), since its place in the timeline is not a card's. Its own operations and Undo
still work. For an intro those are the routes of [`illustrated-intro.md`](illustrated-intro.md).

## Who may write

| Writer | What happens to the groups |
| --- | --- |
| A build that sends `effectGroups` in `X-Kria-Client-Features`, switch on | A list replaces them, `null` or `[]` clears them, leaving the key out keeps them |
| Any other build, or the switch is off | The server's own groups stay, whatever the request says. The rows it sent are saved as always |
| Chat, a server placement, an approved draft | The groups of the draft they build on |

A list from a client is checked first (`admitted_groups`). A take must be a finished take of this
creator and this post with the same Visual and checksum. A source must be footage of this edit or a
Visual of this post. Facts on a take already stored cannot be changed, and a stored take cannot be
dropped. One the server no longer holds, because it left a full list or its Visual was deleted, is left
out and the Save goes on. Two groups cannot name the same row, because they could not be changed or undone apart.

A group holds 40 takes. The next one pushes out the oldest rejected take, and is refused
(`too_many_takes`) when none was rejected.

**Rolling back.** Code from before groups refuses nothing, but a draft it opens and Saves comes back
without them, and the next Save removes them from the video. So the api and every worker must run this
code before the switch goes on, and a rollback past it loses the groups of any edit saved meanwhile.
The rows, and so the video, stay as they were. An old build's own local undo has the same limit: a card
it deletes in one Save and puts back in the next returns without its group.

## Changing one part

One operation changes one child of one group: `patch_group_child {group_id, child_id, patch}`. The
phone's inspector sends it over HTTP and chat sends it as an editor operation. Both compile through
[`effect_group_edits.patch_child`](../../src/apps/api/app/services/effect_group_edits.py), so they
cannot come to mean different things.

- The change goes on the layer's own row, never its neighbours'. The record is written only for what
  no row can hold: the grade, the picture's framing, the wording in the other languages, and a hidden
  row (`held`).
- `fields` is the one table of what each layer allows. Every field is `local`, `new_take` or
  `unavailable` with a reason (`not_this_layer`, `hidden`, `layer_missing`, `plays_whole`,
  `full_screen`, `own_tool`, `not_drawn`). A patch with any field that is not `local` is refused
  whole, with the
  field's name.
- Nothing recomputes a layer from its neighbours, and a finished take stays a candidate. So a change
  made by hand is never overwritten later, and no override marker is stored.
- **Not drawn.** A moment's framing and grade are saved and undone with it, but not every render lane
  reads them. `NOT_DRAWN` in `effect_group_edits.py` lists them, and `_drawn` says where one is drawn
  after all: the framing of a clip of its own (`timeline_slots`, `visual_blocks`), as an intro has
  ([`illustrated-intro.md`](illustrated-intro.md)), and the grade once `clipGrade` is verified and
  the app draws it ([`clip-grade.md`](clip-grade.md)). Elsewhere they are `unavailable` with the reason
  `not_drawn` and the stored value, a patch is refused with `effect_group_not_drawn`, and chat says
  so. A card's own `source_crop` is drawn, but it is measured on the 1080x1920 copy that plays, and
  `framing` on the provider's `original`. Copying one onto the other would zoom twice, so nothing
  does.
- `new_take` (what the picture shows) names the cutaway whose quote and approval make another
  version. No patch, decision or undo can reach the provider.
- A sound is silenced with `gain: 0`. It has no `visible`. Captions, drawings and visual blocks keep
  their own tools.
- **Per language.** `texts` holds each language's `text`, `size_px` and `max_width_frac`. The language
  on screen is the row: its text always follows, and a size patched here is also stored as that
  language's own. Position is the row's and is shared by every language. A place per language would
  need new optional fields on `TextVariant`, which version 1 refuses today.

### Routes

All are behind the switch and the `effectGroups` token, under `/plan-items/{item_id}/effect-groups`.

| Request | Body |
| --- | --- |
| `GET` | none |
| `PATCH /{group_id}/children/{child_id}` | `{draft_revision, base_generation, patch}` |
| `POST /{group_id}/takes/{take_id}/accept` or `/reject` | `{draft_revision, base_generation}` |
| `POST /{group_id}/undo` | `{draft_revision, base_generation}` |

Every one answers with the whole inspector: `draft_revision`, `base_generation`, `groups` (children
with their fields, takes with a state of `active`, `earlier`, `candidate` or `rejected`, and
`new_take.cutaway_id`) and `locks`. A refusal is `{code, message, fields}`. Preview needs no route:
each take names its Visual (`asset_id`), which the phone can already play.

### A change made on an older revision

A write names the draft it was made on.

- The part already is what was asked: nothing is written, so a tap can be sent again.
- Another part changed since: the change goes on top of the newest draft.
- The same part changed since: `effect_group_child_changed`, and nothing is written. The same rule
  covers accepting a take, so a late take never replaces a newer change by hand.
- The video was saved since, or the revision is gone: `effect_group_video_changed` or
  `effect_group_revision_unknown`.

### Undo of one group

The draft's own Undo restores the whole edit. The group's undo looks back through the drafts of the
current video for the newest one in which this group was different. It writes that version of the
group's rows and record into the newest draft, as one new revision. So:

- other groups, music and later edits stay, and the draft's own Undo takes a group's undo back;
- a second group undo puts the change back, as the whole draft's Undo does. It is one step deep;
- a clip accepted since stays in the takes;
- it is refused when the cuts have moved since (`effect_group_video_retimed`), and when the group was
  not there yet or has no earlier change (`effect_group_nothing_to_undo`). A group that was removed
  comes back only through the draft's own Undo.

### What plays whole

`locks` lists the clips and scenes that may be moved but not trimmed, split or retimed: a Montage
scene clip and a scene that pauses the take. The Save and chat already refused another length
(`length_changed`, KRI-1741 and KRI-1715). A patch offers no timing on them, and a group's undo
stops when the cuts moved.

### Chat

The copilot is told of moments only when the switch is on for the account, the message came from a
build with the token, and the edit has a moment (`effect_group_chat.view`). Every other prompt and
tool list is unchanged. A request for other pixels is answered with where to start a new version.
"Undo that" stores the group records with the turn, so what only the record holds goes back too.

## Files

A file only a draft names is still in use (`draft_media_refs.py`). The storage sweep keeps it while a
kept draft names it, and so for the files of an accepted take in a group, in a draft or in the saved
video. Rejected takes and candidates hold nothing, so they go with their operation. Deleting a Visual
that the open draft shows is refused. Deleting one that only Undo or a group can bring back is
refused only while the switch is on. A
clip that a lane keeps marked `removed` is not shown. With the switch on, a draft from an older render
also counts as history, so it holds its Visuals until a new draft is written.

## What can go wrong

Written before the code. `test_effect_groups_postgres.py` has the case for each number.

1. An old build Saves, or writes the draft, and the group is gone or an old copy replaces it.
2. A chat edit starts from the phone's unsaved lanes and the group is lost.
3. Undo leaves a group that was just added, or does not bring back one that was removed.
4. A project without groups is stored differently from before.
5. An old build or chat moves, replaces or deletes a layer and the record says something else.
6. The provider's link has expired and the moment cannot be rebuilt.
7. A record names media of another creator, another post, or with another checksum.
8. Bringing a take back pays for it again.
9. A client changes what a take cost, was made from or was approved as, or drops one.
10. The switch is off and a new group is stored, or a stored one is lost.
11. A newer server wrote the record and this one edits it.
12. A new cut of the speech or a new render drops the group or leaves its old time.
13. A link or a storage path gets into the record.
14. One group's change or undo touches the other.
15. The files of an accepted take are swept, or those of a rejected one never are.

Editing one part (KRI-1819). `test_effect_group_edits_postgres.py`, `test_effect_group_chat_postgres.py`
and `test_effect_group_locks_postgres.py` have the cases.

16. A patch moves, restyles or retimes a layer it did not name: another line of the same title, the
    other group, the music.
17. A field a layer does not have is dropped in silence and the answer says done.
18. A patch, a take that comes back, or an undo pays for a clip.
19. A finished take takes the place of a picture the creator has since moved, hidden or replaced.
20. Accepting a take throws away the place, framing or wording set by hand.
21. Two phones, or a phone and chat, change the same layer from the same revision and one is lost.
22. They change different layers and the second is refused, or puts the first one back.
23. A tap that is sent again after a lost answer writes twice, or undoes the undo.
24. Undoing one group takes back the other group, or an unrelated edit made since.
25. Undoing a group puts old seconds on a video whose cuts have moved since.
26. A clip that must play whole is trimmed through a patch, a group's undo, a Save or chat.
27. Chat says "undo that" after changing a grade or a framing, and only half of it comes back.
28. The copilot's prompt changes for an account or a build without groups.
29. A layer that was hidden cannot be shown again after a Save.
30. The switch is off, or the build is old, and the routes still write.
31. A framing or a colour is offered, or said to be changed, while the video cannot show it.

## On the iPhone

The editor carries `effect_groups` as the raw JSON it read (`EditorDocument.effectGroups`), so a field
or a version it does not know goes back unchanged. nil means the server said nothing about groups,
and then no request names them.

- **Reading.** The clean document has the saved video's groups. A chat draft's come from `sections`
  first, and only from a head that is current for the video. A groups lane that differs is staged like
  any other lane, in the same Undo step as its rows.
- **Save.** Once groups were read, every Save sends the list next to the rows, so a group and its rows
  always come from the same edit. The phone does not copy the rules of `settled`: the server settles
  the record on the rows of the same Save, and drops a group whose rows are all gone.
- **Chat.** A turn takes the groups of the draft head and ignores the phone's. When the phone's differ,
  it writes them into the head (`PUT draft`) before the message goes. If that is refused, the edit is
  saved first, as for every state a turn cannot carry.
- **A newer version.** Groups merge one record at a time: a record the phone changed stays the
  phone's, and any other is the newer version's. It is never a conflict, because the row decides.
- **Refused.** On `effect_group_invalid`, `effect_group_version` or `effect_group_foreign_media` the
  phone takes the server's groups, keeps every other edit unsaved, and says so. It never answers a
  refusal by sending an empty list.

What can go wrong, written before the code. `EffectGroupKeepingTests.swift` has the phone's side, and
`test_effect_groups_iphone.py` sends the bodies that test pins to the real Save route.

| # | What goes wrong | What must happen |
| --- | --- | --- |
| P1 | A Save sends rows without their groups, or Undo brings back a layer without its group | The list goes with the rows. Only the group whose rows are all gone is dropped |
| P2 | A project that never had groups sends `null` or `[]` | The body, the chat state and the snapshot are byte for byte those of before |
| P3 | A field or a version this build does not know is dropped or rounded | It goes back as it came |
| P4 | A head from an older render replaces the saved groups | Its groups are not read |
| P5 | A draft holds an old flat copy beside `sections` | `sections` wins |
| P6 | The row is undone and its record is not, or the other way round | One Undo step holds both |
| P7 | A message goes out while the phone's groups differ from the draft's, and the turn loses them | The draft is written first, or the edit is saved first |
| P8 | A version swap on a card that belongs to a group reads as two competing edits | The swap lands with the group's new take, on the creator's own trim |
| P9 | A newer version replaces the creator's edits only because a record was settled | The creator's rows stay and no notice claims otherwise |
| P10 | The server refuses the groups and the creator can never save again | The server's groups are taken, the other edits stay, and the next Save goes through |

### The inspector (KRI-1819)

Tapping any row of a moment opens its panel (`MomentPanel.swift`). `SavedMomentCoordinator` asks the
routes of "Changing one part" for the moments. It draws every field as the server lists it: a `local`
field gets a control, an `unavailable` one its reason, and `new_take` the clip's own price and
approval. The phone has no copy of the rules. An edit without moments sends no request.

The routes write the draft, so what the phone has not stored goes into the draft first
(`storeMomentLanes`), and the editor reads the draft again afterwards.

`SavedMomentTests.swift` holds the unit tests and `SavedMomentUITests.swift` the screens. Pull requests
do not run the screens: the nightly and a manual CI run do (journey `kri-1819-moment-inspector`).
`test_effect_group_inspector_iphone.py` records what the real routes answer to the same steps.

| # | What goes wrong | What must happen |
| --- | --- | --- |
| I1 | The switch is off, or the edit has no moment | No request, no new control. A tap opens the layer's own tool, as before |
| I2 | A newer server adds a field, a reason, a layer or a state | It is shown closed or left out. The list still opens |
| I3 | A field the server closes is offered, or closes without a word | No control, and the reason in the creator's language |
| I4 | A change is sent while an edit made by hand is not in the draft | The edit is stored first and stays. If that fails, nothing is sent |
| I5 | The part changed elsewhere since the creator saw it | Nothing is written over it. The panel shows the newer value and says so |
| I6 | An answer is lost and the tap is sent again | The change lands once |
| I7 | A finished version is not noticed, or replaces the picture by itself | A card in the editor leads to it. Nothing changes until the creator uses it |
| I8 | Using, refusing or bringing back a version costs money | Only the clip's own quote and approval can reach the provider |
| I9 | Undo of one moment changes another one, the music or a later edit | The server's undo of that moment is what the editor shows |
| I10 | An old answer arrives after a newer one, or after another video was opened | It is dropped |
| I11 | The largest text, German or VoiceOver hides an action | Every control has a name and is reachable |
