# Asking for any picture change in chat

A creator writes what she wants to see, in her own words, in the chat of a Montage. Kria's chat
model picks the clip and one of the kinds below and writes the instruction. She gets a card with the
price. One tap buys it, and the result plays over that clip. Undo takes it out again.

| Kind | What it does | fal model |
| --- | --- | --- |
| `change_clip` | Changes one clip or photo: add snow, make it look painted, change the light | `alibaba/happy-wan/edit-video` |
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
| 6 | The result plays longer than its clip and hides the next one | It covers the clip at most, whatever its length (rows N1 to N9). When the notice she accepted names five seconds, only those are sent and covered, and the reply says so | `test_6_*` |
| 7 | The original footage is lost | It stays under the result. Undo, `DELETE` and Save without it give the first video back | `test_7_*` |
| 8 | She takes it out and the next read puts it back | It is placed by itself once only | `test_8_*` |
| 9 | A second change of the same clip is refused, both play, or an older one that finishes late replaces it | The one ordered last stays. Placement refuses an ask older than the `visual-` block already over that clip (`ask_no_room`). A refused automatic placement still counts as that one try, so taking the newer change out does not put the older one back | `test_9_*`, `test_7_9_*` |
| 10 | It hides a picture she placed there herself | Refused before buying (`ask_no_room`) | `test_10_*` |
| 11 | A tilted clip or a card is asked about | Refused in the reply with the reason, no card. A clip that plays faster or slower, freezes or was made by Kria can be changed (rows T1 to T3) | `test_11_*` |
| 12 | An older app gets a card it cannot draw, or the switch is off | The chat model is not told about asks, and its prompt is byte-identical | `test_12_*` |
| 13 | A task that runs twice posts two cards | One card per ask | `test_13_*` |
| 14 | A failed clip can never be tried again | The next `make` is a new take | `test_14_*` |
| 15 | Chat says "done" when nothing was changed yet | The reply says what the card will do | `test_1_*` |
| 16 | A photo is refused, is sent sideways or in another crop than the video shows, or an iPhone's HEIC cannot be read | It is sent as a still shot, upright, in the video's crop. A file that does not open is `ask_clip_unusable`, and nothing is bought | `test_16_*` |
| 17 | A clip that is neither 9:16 nor 16:9 is sent with the black bars of the phone's copy | Only the clip is sent | `test_17_*` |
| 18 | The file of a quick shot is shorter than the 2 s fal makes at least | Its last picture stands still for the rest, which the video never shows. A file that ends inside the shot is still refused | `test_18_*` |

## Kria's own suggestions

`POST /plan-items/{item_id}/visual-ideas {wish?, another?}` answers `{code, message, ideas}`. Kria looks
at up to 12 shots of the video in one paid look and writes up to six finished ideas, each for one shot.
An idea is `{id, kind, title, line, why, slot_id, start_s, covers_s, asked}` and carries no price and no
prompt. `POST /visual-ideas/{idea_id}/ask` turns it into an ask with the same id, so the routes above
make it, place it and take it out. The taste is in `prompts/visual_ideas.txt`.

Code: `services/visual_ideas.py` and `agents/visual_ideas.py`. A look is paid from
`AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD` (at 0 only a typed wish gives an idea) and happens at most 15 times
for a video. Same gate as the asks.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| I1 | The creator has to write something first, or an idea buys a clip by itself | An empty body gives ideas. Only `make` reaches fal | `test_i1_*` |
| I2 | An idea lands on another shot than the one the model saw | Every tile has its number, and it shows the middle of that shot in the video's crop | `test_i2_*` |
| I3 | Opening the page again pays again | The same video is looked at once, also when nothing was worth an idea | `test_i3_*` |
| I4 | An idea is offered for a clip that is gone, changed or has another picture over it | It is not shown, and asking for it is refused | `test_i4_*` |
| I5 | One file that does not open takes every idea with it | That shot is left out | `test_i5_*` |
| I10 | Preparing the pictures uses up the live server's one shared processor, and the app gives up | Photos are read from their small stored preview and clips by seeking. The original is opened only without a preview, and a preview that was written again since still counts | `test_i10_*` |
| I11 | A text scene or a clip Kria made gets an idea | Left out | `test_i11_*` |
| I6 | A bad reply reaches the creator: an unknown shot, a change Kria cannot make there, lettering, two ideas for a shot | The row is dropped. A reply with nothing left is no answer | `test_i6_*` |
| I7 | A typed wish is refused or rewritten, or needs the model | It comes first. Without the model her own words are the request | `test_i7_*` |
| I8 | A closed switch or another creator reads ideas, or the chat's public state shows the prompts | Refused, and hidden | `test_i8_*` |
| I9 | Asking for the same idea twice makes two asks | One ask, with the idea's id | `test_i9_*` |

## Kria looks before she does

The worker looks at every finished clip (`services/visual_checks.py`, `agents/visual_check.py`): three
moments, her footage beside the clip, judged against what was asked. A clip with a fault is made once
more with better words, and until then the ask is still `making`. Of two finished ones she gets the one
with fewer faults. One that still has a fault is `ready` with `ask_not_good`: Kria does not place it, she
can. The second one is ordered without a tap (Emir, 30 December), inside the same budgets. A look costs
about two cents and is paid like the ideas. `VISUAL_CHECKS_ENABLED=false` shows every clip as fal made it.

The first try stays in her Visuals, like every generated clip.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| C1 | A bad clip is in the video before anybody looked | The note is written in the commit that makes the clip ready. A bad one is made again and never placed by itself | `test_c1_*` |
| C2 | Nobody can look: no budget, no answer, a broken reply, the switch is off | The clip is placed as before, and nothing is bought | `test_c2_*` |
| C3 | It goes on buying | One more, never a third | `test_c3_*` |
| C4 | The second one cannot be ordered, or fails | She gets the first one, with the reason | `test_c4_*` |
| C5 | The message for the second one is lost, and the card waits for ever | Reading the ask sends it again after 2 minutes. After 10 she gets the first one | `test_c5_*` |
| C6 | The message comes twice | One second clip | `test_c6_*` |
| C7 | Kria judges other seconds or another crop than the video shows, or by its own taste | It sees the seconds the clip covers, beside the piece that was sent, and her words | `test_c7_*` |
| C8 | She changed or replaced the clip meanwhile | Nothing is bought | `test_c8_*` |
| C9 | The better words ask for writing, or are cut short | The first words are used again | `test_c9_*` |
| C10 | A reply that is off its form counts as an answer | Refused, as C2 | `test_visual_check_evals.py` |
| C11 | The better words lose "no added text or logos" (a real reply did, 30 December) | The code adds them when they are missing | `test_visual_check_evals.py`, `test_c1_*` |

## Pictures, versions and "Not for me"

The cards of the new design (Figma, "Kria AI visuals redesign") show the shot, the finished clip and
every version. No answer or sentence names a price any more. `estimate_usd` stays in the answer, because
`make` still sends back what the app was told and an older app shows it.

- An ask also answers `slot_id`, `shot` (its number in the video), `line`, `still_url` (the shot),
  `clip_url` and `poster_url` (the finished clip) and `trim_s`. An idea answers `shot` and `still_url`.
- `GET /visual-asks` answers `{asks}`, oldest first: the versions of every shot.
- `POST /visual-asks/{id}/place {replace: true}` puts an older version back over a newer one.
- `POST /visual-ideas {slot_id}` writes up to three ideas for that one shot. The answer has `skipped`: the
  shots whose file did not open.
- `POST /visual-ideas/{id}/dismiss {dismissed}` is "Not for me", and its Undo.
- Picking an idea posts the `visual_offer` card into the chat, like an ask from chat.
- `creation-capabilities` answers `visual_ideas`: the app may show and ask for ideas.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| V1 | An older app stops working, or Kria's sentence names a price nobody sees | Fields are only added, and `make` works as before. No sentence names a price | `test_v1_*` |
| V2 | Reading the versions buys, places or posts something | It only reads. The card's own read still places a finished clip | `test_v2_*` |
| V3 | An older version she taps is refused because a newer one plays | `replace` swaps them. Nothing else does, and the newer one does not come back by itself | `test_v3_*` |
| V4 | A version is put over a picture she placed herself | Still refused (`ask_no_room`) | `test_v4_*` |
| V5 | The card shows another moment or crop than the video, or a missing picture stops the idea | The middle of the change in the video's crop. Without one the card has no picture and everything else works | `test_v5_*` |
| V6 | An idea she did not want is back the next time, or comes again in other words | It is hidden, and the model is told it was not wanted. Undo shows it again | `test_v6_*` |
| V7 | Ideas for one shot are for another, or a shot that already has a version gets none | Only that shot, up to three, also over an earlier version | `test_v7_*` |
| V8 | The card of an idea she picked is gone when the app opens again, or is there twice | One `visual_offer` event for it | `test_v8_*` |
| V9 | A photo that does not open is left out and nobody says so | It is named in `skipped`, until it opens or leaves the video | `test_v9_*` |
| V10 | The app asks for ideas for an account that is closed | `visual_ideas` is false, and nothing is asked | `test_v10_*` |
| V11 | Another creator reads the versions or dismisses an idea | Refused | `test_v11_*` |
| V12 | What she did not want in one video is suggested in the next, or another creator's taste counts | The model is told the newest six from her other videos, after those of this one. Undo counts there too, and they are never shown or hidden here | `test_v12_*` |

### The preview before a clip is made

A card shows a picture of the change on her own shot, so nobody waits minutes for a clip she does not
want. `services/visual_previews.py` draws it with OpenAI's picture model from the same frame as the still,
in 15 to 25 seconds and for about two cents, from the budget of the ideas. Only `change_clip` has one: a
`new_clip` could not be held to it. Test of 31 December, two models: OpenAI changed less around the idea
than `nano-banana-2` and cost less.

`POST /plan-items/{item_id}/visual-previews/{id}`, with the id of an idea or an ask (they are the same),
answers `{state, preview_url}`. The first call starts it, later ones read it: `drawing`, `ready` or `none`.
Ideas and asks answer `preview_url` too. `make {estimate_usd, with_preview}` sends the picture along as
`reference_image_urls` when she saw it. Capability: `visual_previews`. Switch: `VISUAL_PREVIEWS_ENABLED`.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| W1 | The preview holds up the clip, or a card without one is broken | `make` works at any time, and the card shows her shot | `test_w1_*` |
| W2 | Two calls, two phones, a message that comes twice, or a second try while the first is still at the model pay twice | One paid call for an idea, whatever the try: its key in the ledger has no number. The picture of a late first try is kept, and its failure never ends a newer try | `test_w2_*` |
| W3 | The clip is not the one she saw, or an older app gets a picture it never showed | The picture is sent only with `with_preview`, also when the clip is made once more | `test_w3_*` |
| W4 | It shows another moment, another crop, or the margins that were sent | The still's own frame in the video's crop, without the margins, in both shapes | `test_w4_*` |
| W5 | The model refuses, the money is used up or the switch is off, and the card waits or asks again | `none`. Nothing is asked twice | `test_w5_*` |
| W6 | The message is lost before the model was asked, and the card waits for ever | After 3 minutes it is sent once more, then `none` | `test_w6_*` |
| W7 | The shot changed or is gone since | Nothing is drawn or paid | `test_w7_*` |
| W8 | Picking the idea draws it again | The ask has the idea's picture | `test_w8_*` |
| W9 | One video uses up the month | No count for a video (Emir, 2 January 2027: no limits). The month's budget is the bound | the budget's own tests |
| W10 | Another creator asks, or the chat's public state shows the files | Refused, and hidden | `test_w10_*` |
| W11 | The look at the finished clip judges words about a picture it does not see | It reads her words without them | `test_w11_*` |
| W12 | Her photo goes to the model without her yes, or after she took it back | Asked for when it is ordered and again right before the model. Nothing is sent, and it can be ordered once she agrees | `test_w12_*` |

### One look for the whole video

"Make my whole video look like an oil painting", or a photo with "make my video feel like this". The copilot
answers with `request_look {title, request, prompt, photo_id?}` and the chat gets one card
(`visual_look_offer`). A look (`services/visual_looks.py`) is a group of ordinary `change_clip` asks, one
for each shot, that share its id. What they have in common is a picture: the first finished preview is sent
along when the others are drawn. Test of 1 January 2027 on three shots: with it they shared 69% of their
colours, from the words alone 57%.

- `GET /plan-items/{item_id}/visual-looks/{id}` answers the look with its asks. Like an ask's card, reading it
  puts finished clips in the video.
- `POST .../make {estimate_usd}` makes every shot. `POST .../place` puts them back in, `DELETE` takes them all
  out in one step that Undo takes back.
- Only for an app that names `visualLooks`, while previews are on.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| L1 | An app that cannot draw the card is offered a look, or its chat shows an unknown event | The operation is not offered and the event is hidden | `test_l1_*` |
| L2 | The shots do not match | The others are drawn with the first finished preview as a second picture, and wait for it. When the model refuses the first, the next one leads | `test_l2_*` |
| L3 | A photo of another video or creator is used, or its content comes into the shots | Only photos of this video are offered and accepted. It goes to the first picture only, with words that ask for its palette, light and texture. A photo she has just sent counts before Kria has looked at it. When it is gone nothing is drawn or bought | `test_l3_*` |
| L4 | Two taps, two phones or a message that comes twice buy twice | One clip for each shot | `test_l4_*` |
| L5 | She taps before the previews are there | They are drawn first. A shot without one after about 3 minutes is made from the words | `test_l5_*` |
| L6 | One shot fails or changed meanwhile, and the whole look stops | The others go on. The answer says how many are in, and another tap makes only the missing ones | `test_l6_*` |
| L7 | A message is lost and the card waits for ever | Reading sends it again after 4 minutes in which nothing of the video moved, twice at most, then the shot counts as not made | `test_l7_*` |
| L15 | A long video has more shots than the worker draws in time, and the last ones lose their picture | Four are drawn at a time, and waiting for a turn is no failure | `test_l15_*` |
| L8 | Shots Kria cannot change (tilt, cards, text scenes, her own picture over them) break the look, or are promised | They are left out, and the answer has both numbers | `test_l8_*` |
| L9 | Taking the look out needs a tap for each shot, or takes out a picture she placed | One step for all of its clips, nothing else | `test_l9_*` |
| L10 | The price grew since she saw the card | Nothing is bought | `test_l10_*` |
| L11 | Another creator reads or makes it, or the chat's public state shows the words | Refused, and hidden | `test_l11_*` |
| L12 | Something is drawn or bought without her yes to the notice | Refused before anything is ordered | `test_l12_*` |
| L13 | Night becomes day (it did in the test) | The words for the model ask to keep each shot's time of day and weather | prompt, not tested |
| L14 | "Like a film camera took it" becomes a plain faded tone, or a painting, scratches and borders | The words for the model make it a look (Emir, 1 January) that stays a real recording: film colours, glow, moving grain | prompt, not tested with the real models |
| L16 | A photo shown for a second is sent to fal as a clip and paid as two seconds of video | A photo shown for 2 seconds or less takes the picture she saw, held still. Nothing is sent or paid. A longer one, and a photo with an ask of its own, still gets a moving clip | `test_l16_*` |
| L17 | A clip is finished at fal, and she waits because the worker that asks fal is busy with previews | Her app reads every few seconds, and a read asks fal itself once the worker is 12 seconds late, about two clips at a time | `test_l17_*` |
| L18 | The clips of a look wait for each other before they are sent | One message has four shots, which are uploaded and ordered together. Only the cutting stays one at a time, for the small machine's memory | `test_l18_*` |

### Shots and videos of any length

Emir, 1 January 2027: "Don't add such limiting rules, we should be able to use it for all length and types
of videos." There is no limit on the length of a shot or the number of shots. What is left: the month's
budget, and the notice. A creator whose notice says "up to five seconds" (`2026-12-29`) is changed
for five seconds; the one that says the whole clip (`2027-01-01`, apps that name `longClipEdits`) has no such
limit.

One request makes at most 15 s (`shot_pieces.LONGEST_S`), and no more than `AI_FAL_MAX_REQUEST_USD`
pays for. The model itself takes 45 s. 15 s costs $3 at list price when a result is lost, its file fits the
20 MB a row may hold, and parts are made side by side. `shot_pieces.pieces(length_s, cuts)` cuts a longer shot into parts that
share 0.4 s; ``cuts`` are welcome seams, such as pauses in speech. Each part is a paid row with
`visual_ask.piece`. The last tap's order is on the ask (`pieces`). The worker makes each part, and `join`
dissolves the finished parts into one clip, which is a free row of its own and the ask's only take.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| N1 | The parts do not line up with the shot, or a seam jumps | Every part starts on its own second of her footage. The joined clip has exactly the shot's frames, and 0.4 s turn one part into the next | `test_n1_*`, `test_shot_pieces.py` |
| N2 | More than five seconds go to fal under the notice that says five | Five are sent. The long notice is asked for again right before each part | `test_n2_*`, `test_6_*` |
| N3 | Two taps, or a message that comes twice, buy a part twice | One row for each part and tap | `test_n3_*` |
| N4 | One part fails and the whole shot is paid again | The others are kept, and another tap buys only the failed part | `test_n4_*` |
| N5 | A message is lost and the card waits for ever | After 4 minutes without a new clip it is sent again, twice at most, then the ask has failed and can be tapped again | `test_n5_*` |
| N6 | A part shows up in Visuals, or in the video before the others are there | Only the joined clip is a Visual and can be placed | `test_n1_*` |
| N7 | A bad part is joined before it was made again | Joining waits until no part is made or due to be made again | `test_n7_*` |
| N8 | Parts stay in storage after they are joined, or are used again after she deleted the clip | They are deleted and marked `joined_into` | `test_n1_*` |
| N9 | She is stopped at a twentieth picture | No count (Emir, 2 January 2027: "keep fal limit only"). One saved edit holds 200 visuals of every kind, which keeps it small enough to load | `test_n9_*`, `testN9*` |
| N10 | She waits and we pay for seconds the video never shows | A change of footage is sent and paid by the frame: what is shown at 24 a second, filled up to 4n + 1, which the model answers in full (2 January 2027: 61 and 177 frames came back whole, 72 came back as 69). At least 49 frames, because the model refuses less than 2 s. Orders from before, in whole seconds, are finished as they were | `test_n10_*`, `test_n1_*` |
| N11 | The frames that are filled up break the notice with "up to five seconds" | A piece of just under five seconds is sent as 120 frames, never 121, and its last three stand still | `test_n11_*`, `test_6_*` |
| T1 | A clip that plays faster or slower is out of step with its AI version | The footage is sent as the video plays it. Another speed is another shot (`ask_clip_gone`) | `test_t1_*` |
| T2 | A frozen clip shows footage after its freeze | The last picture stands still in the piece too | `test_t2_*` |
| T3 | A new clip in a horizontal video has black bars | It is made in 16:9 | `test_t3_*` |

### Short shots of a look in one request

The model refuses less than 2 s, so a shot of 0.8 s is paid as two. The shots of a look that are
shorter than that are sent as one video with hard cuts, up to six shots and 8 s, each with its own
preview as a numbered picture (`visual_shared.py`). Tested once with the real model on 2 January 2027:
six shots cost 37% less and took 5 minutes, against 19 minutes of waiting one after another. What comes
back is split at its cuts, and from then on each shot has a take of its own: undo, moving, retrimming
and making one again work as for any other.

| Row | What could go wrong | What happens | Test |
|---|---|---|---|
| J1 | The model cuts a frame early or late, and a shot starts with a picture of its neighbour | It is split where the picture really jumps, at most three frames from where the cut was sent. Without a clear jump it is split where it was sent | `test_j1_*` |
| J2 | Two taps, or a message that comes twice, buy the shots together and alone as well | Which shots go together is written down once, under the chat's lock, and they have one paid row | `test_j2_*` |
| J3 | While they are made, one of them still looks as if it can be tapped, and is bought again | The shared row counts as a take of each of its shots until it is split | `test_j2_*` |
| J4 | One shot comes out badly, and all are paid again | Every shot is checked. A bad one is made again alone, from its own two seconds of footage | `test_j4_*` |
| J5 | The shared request fails | Each of its shots has failed. The next tap makes them one by one | `test_j5_*` |
| J6 | One shot has left the video, or has no picture | The others are still made together | `test_j6_*` |
| J7 | A shot at the end of its file starts later in its piece, and is checked against other seconds | The take says where the shot starts in its piece, for the check and for another try | `test_j7_*` |
| J8 | More than five seconds go out under the notice that says five | Together they last five seconds at most for an account with that notice | `test_j8_*` |

### A changed clip in the timeline

Emir, 1 January 2027: the change "should replace the video in the timeline, but if the user clicks on the clip they
should be able to revert and use the original instantly". It is stored as before, a picture (`visual-<ask>`) over her
untouched clip. What changed is what she sees: the clip itself shows the change, with a small sparkle, and the picture has no bar
of its own. Selecting the clip offers "Use original", then "Use AI version". Both only change the open edit, as one undo
step, and reach the server with the next Save. A picture belongs to the clip it starts in and does not play past; without one
it is an ordinary visual.

The picture goes with the seconds it was made from, for edits by hand (`Core/NativeShotVersions.swift`) and from chat
(`services/shot_versions.py`). When a clip is cut, the second piece of the picture is `visual-<ask>~2`.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| S1 | A clip is moved, or an earlier one gets shorter, and the change shows over another clip | It goes with its clip | `test_s_*`, `testS1*` |
| S2 | A trim at the start or the end puts the change out of step with the sound, or over the next clip | Trimmed with the clip, and in step with her footage | `test_s_*`, `testS2*` |
| S3 | A clip that is cut or duplicated loses the change in one part, or "Take it out" leaves a part | Both parts have it, and it goes out as one | `test_s3_*`, `testS3*` |
| S4 | The clip is deleted, or gets other footage, and the change stays | It goes too, and Undo brings both back | `test_s_*`, `testS4*` |
| S5 | "Use original" waits for the server, loses her trims, or cannot be taken back | At once, one undo step. "Use AI version" puts the change over the clip as it is now | `testS5*` |
| S6 | The change is still a bar under Visuals, or a visual she placed herself disappears from there | Only a change that fits its clip is shown as the clip | `testS6*` |
| S7 | The versions panel and the timeline disagree before a Save | Both read the open edit | `testS7*` (screen test) |
| S8 | Two clips that fade into each other share those seconds, so changing the second one takes the change of the first one out | Only the clip's own change is replaced. Where both play, the later clip's is on top | `test_s8_*` |

### Talking and Voiceover

There the video has no clips a visual could be tied to: one recording is cut into many pieces, and every Save cuts
it again. So the change is saved as a group of its own (`footage_change`, version 3, docs/pipelines/video-groups.md) that
names the footage and its seconds, not a place in the video. Every compile lays the silent clip over those seconds
wherever the video plays them (`app/pipeline/phone_footage_changes.py`), under every card, picture and caption. Her own
footage and its sound stay underneath. "Use original" sets `bypassed`. `app/services/footage_changes.py` finds what can be
changed; the ask, the price, the check and the card are those above. Only an app that names `spokenClipEdits` is offered
it. New clips are not offered here: these videos have cutaways for that.

The mouth was measured on 1 January 2027 on 6 seconds of a webcam recording: the model squeezes the clip into 141 of
144 frames, so unstretched lips run up to 112 ms ahead; stretched to the seconds bought (row 51 of
[generated-media-fal.md](generated-media-fal.md)) they stay within 40 ms. Sending her voice changed nothing, so only
silent footage is sent. Phone footage, fast speech and side views have not been measured.

On the iPhone `Features/NativeFootageChanges.swift` draws the same silent pictures in the live preview
(`NativeFootageChangesTests`, by the same T numbers).

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| T1 | A word cut, a pause, a new range or a moved clip puts the mouth out of step with the sound | The change is bound to the seconds of her footage and is cut with them | `test_t1_*` |
| T2 | The change brings a sound, or changes the length or the volume of hers | The recipe is the same but for silent pictures | `test_t2_*` |
| T3 | The change covers a card, a cutaway, a caption or the next clip | It lies directly over her footage, and nowhere else | `test_t3_*` |
| T4 | The clip is gone, or the phone's checks refuse it, and the Save fails | Her own footage plays and the Save goes through | `test_t4_*` |
| T5 | "Use original" or "Take it out" loses the bought clip, or Undo does not bring it back | One step each, and the clip stays in Visuals | `test_t5_*` |
| T6 | A Save with no other change does not make the video again, or a later one loses the change | It does, and each later Save keeps it | `test_t6_*` |
| T7 | After a Save the pieces have new names and the ask says its clip is gone | It is found by its footage. It is gone only when none of it plays | `test_t7_*` |
| T8 | One look over a recording with forty removed pauses is forty asks | Pieces of one recording next to each other are one shot and one price | `test_t8_*` |
| T9 | Money goes into footage the change cannot be drawn over (replaced background, split screen, tilt, a frozen or generated clip) | Refused with the reason before anything is bought | `test_t9_*` |
| T10 | A wide clip shown whole gets its change cropped or stretched | The change is made wide and has the same bars | `test_t10_*` |
| T11 | An app that cannot show it is offered one, or its Save drops one that is there | Not offered; the Save keeps it | `test_t11_*` |
| T12 | A later change of the same seconds and an earlier one both play, or a small one takes a whole look out | The newest plays over its seconds, the look over the others | `test_t12_*` |
| T13 | Chat or the inspector takes the change for a generated moment | It is neither listed nor edited there | `test_t13_*` |
| T14 | In a long recording two parts meet in the middle of a word and the lips jump | They meet where something was cut out or in a silence between two words, when there is one | `test_t14_*` |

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

P3 stays true without a price on the screen: `make` sends the price the server gave with the card.

Kria's own ideas are `Core/VisualIdeas.swift`, shown in the chat (`Features/VisualIdeasCard.swift`) and in the editor
(`Features/VisualShotPanel.swift`: a shot's panel and versions, the pill over the preview, the top of Visuals). The
capability `visual_ideas` opens all of it.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| D1 | An account or an older server without the capability sees ideas, or pays for a look | Nothing is shown and nothing is asked | `testD1*` |
| D2 | "Make clip" on an idea whose answer was lost buys twice | Picking again finds the same ask; only `make` buys, under P2 | `testD2*` |
| D3 | An answer for another video, or after the chat closed, shows its ideas here | It is dropped | `testD3*` |
| D4 | A look that failed leaves a message in a chat that asked for nothing | The chat shows nothing. A panel says so and offers "Try again" | `testD4*` |
| D5 | Kria looks at, or changes, a video the open editor has since changed | Unsaved edits are stored first. If they cannot be, nothing is sent | `testD5*` |
| D6 | "Not for me" did not arrive and the idea is gone here only | The card comes back with the reason | `testD6*` |
| D7 | A shot without a picture leaves a hole or the wrong picture | A quiet fill in its place; the words stay | `testD8*` |
| D8 | A server without the new fields breaks the card | The card shows what it has | `testD8*` |
| D9 | German at the largest text cuts off a button | Every action stays on the screen | `testP10*`, `testD9*` (screen tests) |
| D10 | The links ran out after an hour | The words and buttons stay; the next read brings new links | not tested |

The preview is `Core/VisualPreviews.swift` (one for the chat and the editor) and `Features/VisualPreviewPictures.swift`.
A picture is ordered when its idea is on the screen.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| X1 | A server without the capability is asked, or refuses `make` for a key it does not know | Nothing is asked, and `with_preview` is sent only when true | `testX1*` |
| X2 | The clip follows a picture she never saw | Only one that was on the screen when she tapped is sent along | `testX2*` |
| X3 | A picture that never comes keeps the app asking | It ends at `none`, at a refusal, after 5 silent reads, and with the screen | `testX3*` |
| X4 | A picture of another video shows here | Dropped | `testX4*` |
| X5 | "Make clip" waits for the picture, or a picture that does not open leaves a hole | The button always works; her own shot stays behind it | `testP2P7*` |
| X6 | Dragging the handle opens the project list, or VoiceOver cannot compare | The drag stays on the picture, and it can be adjusted by swipe | `testP3*` (screen test) |
| X7 | German at the largest text covers the picture | The words on it stop growing | `testP10*` (screen test) |

One look (`Core/VisualLook.swift`, `Features/VisualLookCard.swift`) is one card with up to three shots: the change above the
shot as it is. The app that draws it names `visualLooks`.

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| K1 | Two taps, a lost answer or another price buys twice, or for more than she saw | One order for the price the app read; after no answer it reads and never buys by itself | `testK1*` |
| K2 | Without a connection the card waits for ever | As for one ask: about a minute of silence, then "Check again" | `testK2*` |
| K3 | Clips go in one by one and the editor shows the old video | The editor reads the video each time their number changes | `testK1*`, `testK3*` |
| K4 | One shot fails | The card says how many shots have the look, and one tap makes the missing ones | `testK1K4K6*` (screen test) |
| K5 | Something is bought without her yes, or unsaved edits are lost | Her yes and a Save come first; "Not now" is no error | `testK5*` |
| K6 | An unknown state or a broken event sells something or leaves a hole | Nothing is for sale, no card is drawn | `testK6*` |
| K7 | German at the largest text pushes the buttons off the card | Every button can be reached; the words on the pictures stop growing | `testK7*` (screen test) |
