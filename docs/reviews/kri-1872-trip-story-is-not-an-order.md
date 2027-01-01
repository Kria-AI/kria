# KRI-1872: a trip told in order is not a clip order

## What the creator saw

"Fast switch between images I first landed in Salzburg and took some of these pictures before going
to Linz for the game" tells the trip. The clip-intent model returned `order first "Salzburg
pictures"`, and the draft card credited her with an order she never asked for. When no photo has a
date, that order also moves the photos.

## Why

The instruction already said that a chronology is context, and the model ignored it. It had no way
to say what the quoted words mean, so the parser could not tell a story from a request.

## Fix

- Each `order` carries `order_says`: `edit` (where clips go) or `trip` (what happened). The model
  decides the meaning; the parser drops a `trip` one (`trip_story_dropped`). A missing mark keeps the
  order, and so does `order_by: capture_time`.
- The instruction (`2027-01-01-order-says-edit-or-trip`) gives a trip story as an example, and states
  two things the live model started to lose when the text changed: a title asked for with a group
  stays with it, and a group quotes the words that ask for the grouping.
- A caption whose whole quote is a subtitle ask ("Altyazı ekle") is dropped by the parser, also when
  the model puts it on named clips. It asks for captions of what is said, which another step does.

## Live results

2027-01-01, asked for gemini-2.5-flash, served by gemini-3.5-flash-lite. $1.75 in total across all
wordings. "Main" is the best known rate from the same day.

| Case | This change | Main |
|---|---|---|
| trip story: EN, EN with a wrong hint, DE, TR | 8, 8, 8, 7 of 8 | 11 of 18 over all six cases, 3 runs each |
| a real order beside the story: EN, TR | 8, 8 of 8 | in the row above |
| `kri716_group_and_add_a_title` | 8 of 8 | 6 of 8, 7 of 8 |
| `real_prompt_games_day_montage` | 6 of 8 | 4 of 8, 0 of 8 |
| `montage_altyazi_ekle` | 8 of 8 (the parser dropped the caption in 7) | 8 of 8 |
| `order_by_capture_time`, `narrated_cacio_style_captions_title` | 4 of 4 each | 2 of 3, not run |
| the other 31 cases, once | 27 of 31 | the first three below fail too |

The four: `m2_leverkusen_hide_kids_start`, `kri29ekim_random_order_text_sequence` and
`kri511_cappadocia_old_prompt_parser_guard` also fail on main.
`kri511_cappadocia_skip_and_voiceover_match` failed once, then passed 8 of 8 (main 5 of 5).
No real order was marked `trip`.

All cases but the last two rows and the subtitle one ran before the subtitle parser rule was added, on the same instruction.

Earlier wordings were rejected because they fixed the trip story and broke another case. The model is
sensitive to text far from the rule, so a change to this instruction needs all its cases run live.

## Not covered

The Turkish trip story can still be misread (1 of 8). The ticket's own draft was not replayed. No
phone.
