# KRI-1768: Reels and TikTok safe-zone measurements (2026-12-08)

Kria's preview guide (`NativePreviewDangerZones`, iOS only) was top 10%, bottom 25%, left 5%, right 15%
(KRI-670 approximate margins). Emir found it too restrictive. This records what the apps covered on real
phones and how the new guide was set.

## Capture

- Post: the 1080x1920 grid from the KRI-1768 measuring kit (Linear comment, 2026-12-05), posted privately.
- Instagram Reels, iPhone 14, full-screen Reels player, one-line description, sound label. Also the home feed.
- TikTok, iPhone 15, Turkish UI, "Only me" post opened from search, one-line description.
- Instagram share preview ("Pré-visualizar", before posting), Emir's iPhone 13 Pro, Portuguese UI, sound and
  caption labels.
- Emir marked the box he wants on the TikTok screenshot (green).
- Screenshots stay with the team (Linear), not in git: they show a personal account.

## Method

In each screenshot the grid's own boxes are drawn at known fractions: the cyan box (old guide) at
x 0.05/0.85, y 0.10/0.75, and the pink box (Meta Reels ads) at x 0.06/0.94, y 0.14/0.65. Their lines were
found by colour and fitted to a linear screen-to-video map (residual under 2 px of a 923 px wide image).
Each app's UI and Emir's green strokes were then mapped back to video fractions.

Both apps fill the screen's height and crop the sides: the 9:16 video is 1,010 px wide on a 923 px screen
image, so 4.3% is cut off each side on these 19.5:9 iPhones. Instagram's share preview leaves a button bar
under the video, so it crops less (3.0% each side). Only the cyan box is sharp enough to fit in that capture
(x 0.05/0.85, y 0.75); its height scale comes from the 9:16 width and matches the grid labels.

## What the apps covered (video fractions)

| Edge | Instagram Reels (iPhone 14) | Instagram preview (iPhone 13 Pro) | TikTok (iPhone 15) | Emir's box | New guide |
| --- | --- | --- | --- | --- | --- |
| Top | header ends at 0.108 | back button ends at 0.122 | search bar ends at 0.127 | 0.14-0.16 | 0.15 |
| Bottom | avatar and name start at 0.888 (11.2% up) | avatar starts at 0.891 (10.9% up) | name starts at 0.931 (6.9% up) | 0.906-0.916 (about 9-10% up) | 0.88 (12% up) |
| Left | crop 0.043 | crop 0.030 | crop 0.043 | 0.095-0.115 | 0.10 |
| Right, upper | crop 0.957 | crop 0.970 | crop 0.957 | 0.888-0.905 | 0.90 |
| Button column | from 0.632 down, from x 0.857 | from 0.623 down, from x 0.862 | from 0.517 down (avatar), from x 0.835 | step at 0.483-0.493, then x 0.776-0.80 | from 0.48 down, x 0.80 |

The new guide is Emir's box rounded to the grid, with one change: the bottom is 12% instead of his 10%,
because the Instagram avatar and name line start 10.9-11.2% up on both phones. Every value clears all three
captures.

Against the old guide: the bottom gains 13% of the height and the upper right gains 5% of the width; the
top loses 5% and the left 5%, because both apps cover more there than the old guide allowed for. From 48% down
the right edge moves in from 0.85 to 0.80, clear of both apps' like/comment/share buttons.

## Not measured

- Long descriptions (collapsed or expanded), location or link labels: they push the name line higher.
- Other screen shapes (16:9 iPhone SE: no side crop), iPads, right-to-left layouts.
- Organic TikTok playback on one phone only. All three phones are 6.1-inch 19.5:9 screens.

The guide stays labelled approximate.
