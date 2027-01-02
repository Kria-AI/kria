# KRI-1972: answer a question about the video

## What the creator saw

"Bu videoda kaç klip var?" ("How many clips are in this video?") was answered with a question: do
you want to know the number of clips, or change something about them?

## Why

The edit copilot is given the clip list with `position=k/N`, and its instruction already said that
describe-only questions need no edit. It did not say that a question about the video is such a
question, so the model treated it as unclear.

## Fix

One rule in `prompts/edit_copilot.txt` (version `2027-01-01-v160`): a question about the video as it
is now is answered from the draft, with numbers in digits, and is never met with "know it or change
it?". When the draft does not hold the answer, the reply says so.

## Checks

Live on gemini-3.1-pro-preview, 2027-01-01, $0.90 in total:

| Case | Result |
|---|---|
| clip count (TR, the ticket's words), clip count (EN), photo count (EN), length (DE) | 12 of 12 (3 runs each) |
| `describe_current`, `kria_v2_timeline_longer_no_number` | passed (1 run each) |
| `kria_v2_timeline_shorter_no_number` | failed 4 of 4, and 3 of 3 with main's instruction: it asks for the length of each clip, the case expects the whole video. Not caused by this change |

The four new cases are replay fixtures with the recorded answers. The 17 older fixtures pinned to
the prompt are edit requests this rule does not touch, so they were re-stamped and not re-recorded.

Not covered: main's instruction was not run on the four new cases, so the live runs show the new
answer, not a before and after. The ticket's own project was not replayed (the draft is made up), which model answered
it is not recorded in the ticket, and the other 200+ copilot cases were only replayed, not run live.
No phone.
