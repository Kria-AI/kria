# Asking for any picture change in chat

A creator writes what she wants to see, in her own words, in the chat of a Montage. Kria's chat
model picks the clip and one of the kinds below and writes the instruction. She gets a card with the
price. One tap buys it, and the result plays over that clip. Undo takes it out again.

| Kind | What it does | fal model |
| --- | --- | --- |
| `change_clip` | Changes the footage of one clip: add snow, make it look painted, change the light | `alibaba/happy-wan/edit-video` |
| `new_clip` | A new silent picture over one clip | `alibaba/happy-wan/prime/text-to-video` |

Code: `services/visual_asks.py` (price, buying, placing), `kria/visual_chat.py` (the chat turn),
`agents/editor_ops_v2/cutaway_chat.py` (`request_visual`), `routes/visual_asks.py`. The paid job is
`services/fal_video_jobs.py`; what can go wrong with money and files is in
[generated-media-fal.md](generated-media-fal.md), rows 40 to 48.

Gate: `VISUAL_ASKS_ENABLED`, `_USER_IDS`, the account's generated clips (`cutaways.closed_reason`),
clips in a Montage (`scene_clips_available`) and an app that names `clipEdits`.

## Wire

`visual_offer` event: `{v, item_id, ask_id}`. Under `/plan-items/{item_id}/visual-asks`:

- `GET /{ask_id}` reads the ask and, the first time its clip is finished, places it.
- `POST /{ask_id}/make {estimate_usd}` buys. `POST /{ask_id}/place` puts it back in. `DELETE
  /{ask_id}` takes it out.

Each answers `{ask_id, kind, request, start_s, covers_s, seconds, estimate_usd, state, code,
message}`. `state` is `offered`, `making`, `ready`, `placed`, `removed` or `failed`.

## What can go wrong (written before the code)

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| 1 | Asking in chat buys something | A turn writes an ask and a card. Only `make` reaches fal | `test_1_*` |
| 2 | Kria changes another clip than she meant, because clips moved after the turn | The ask keeps the clip's id and its footage. A clip that is gone, or that shows other footage now, is refused (`ask_clip_gone`) and nothing is bought | `test_2_*` |
| 3 | Two taps buy twice | One take per ask until it fails | `test_3_*` |
| 4 | She pays more than the card said | `ask_changed`, nothing bought | `test_4_*` |
| 5 | The change does not line up with the shot, so people or the camera jump | The piece starts on the clip's own second and crop, and plays from there | `test_5_*` |
| 6 | The result plays longer than its clip and hides the next one | It covers the clip at most. A clip over 5 s is covered for its first 5 s, and the reply says so | `test_6_*` |
| 7 | The original footage is lost | It stays under the result. Undo, `DELETE` and Save without it give the first video back | `test_7_*` |
| 8 | She takes it out and the next read puts it back | It is placed by itself once only | `test_8_*` |
| 9 | A second change of the same clip is refused, both play, or an older one that finishes late replaces it | The one ordered last stays. Placement refuses an ask older than the `visual-` block already over that clip (`ask_no_room`). A refused automatic placement still counts as that one try, so taking the newer change out does not put the older one back | `test_9_*`, `test_7_9_*` |
| 10 | It hides a picture she placed there herself | Refused before buying (`ask_no_room`) | `test_10_*` |
| 11 | A photo, a sped-up clip, a tilted clip or a generated clip is asked about | Refused in the reply with the reason, no card | `test_11_*` |
| 12 | An older app gets a card it cannot draw, or the switch is off | The chat model is not told about asks, and its prompt is byte-identical | `test_12_*` |
| 13 | A task that runs twice posts two cards | One card per ask | `test_13_*` |
| 14 | A failed clip can never be tried again | The next `make` is a new take | `test_14_*` |
| 15 | Chat says "done" when nothing was changed yet | The reply says what the card will do | `test_1_*` |

### On the iPhone

`Core/VisualAsk.swift` (routes, chat events, coordinator) and `Features/VisualAskCard.swift`. The
server's answer is the only state.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| P1 | An event of another video, a later version or without an id draws a card; one ask draws two | Only a whole event of this video is drawn, once | `testP1*` |
| P2 | Two quick taps, or a tap without an answer, buy twice | One request at a time. After no answer the app reads the ask, and never buys by itself | `testP2*` |
| P3 | She taps one price and pays another | `make` sends the price on her button. A refusal shows the reason and the new price, and waits for a new tap | `testP3*` |
| P4 | Footage is sent without her yes to the notice that names it | The notice comes first. "Not now" sends nothing and shows no error | `testP4*` |
| P5 | The app is closed while the clip is made | The card reads the ask when the chat opens and goes on | `testP5*` |
| P6 | The card spins forever | A refused check, or about a minute without a connection, ends the spinner and offers "Check again" | `testP6*` |
| P7 | The open editor still shows the old picture | Every answer that changed the video makes the editor read the draft | `testP7*` |
| P8 | A state this app does not know | The server's sentence is shown, without a spinner or a price | `testP8*` |
| P9 | A finished clip waits for a chat turn (`busy`) | The app keeps asking until it is placed | `testP9*` |
| P10 | German or Turkish at the largest text cuts off a button | Every action stays on the card | `testP10*` (screen test) |
