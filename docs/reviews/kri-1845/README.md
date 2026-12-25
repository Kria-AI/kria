# KRI-1845, part D: the reply's last line is cut off by the live plan; the mark beside a caption

Parts A, B and C are merged (#2856, #2830, #2852). This is the iPhone part: two things a creator saw on
TestFlight 2236 in a Turkish chat on 2026-12-16, and one old view to check.

## 1. "Ayrıntılar · N" is drawn half cut off

### Cause

`PlanBlockFeed` painted its wash 40 pt above itself (`.padding(.vertical, -40)`, KRI-450, #1520). The chat's rows are
20 pt apart (`ChatConversationSpacing.row`), later rows are drawn over earlier ones, and the wash is opaque. So the
wash covered the last 20 pt of whatever row stood above the plan. KRI-1835 put a 44 pt "Ayrıntılar · N" row there: its
words are at 17-29 pt, the wash starts at 24 pt.

It shows only once the plan is on screen. Until then the approval card stands in for the draft's reply, so the reply
is not drawn at all.

#2815 (KRI-1846) changed scroll pinning only and is not the fix: the fault is on `main` at `7e441d6bd`, which has it.

### Ways the fix could fail (written before it)

| # | Way | Covered by |
|---|---|---|
| FM1 | The bottom of the line above the plan is still painted over, normal text size | `PlanFeedReplyUITests/testTheLastLineOfTheReplyStaysWholeAboveThePlan` |
| FM2 | The same at a large text size, where the words sit lower | `…AtALargeTextSize` (Accessibility L) |
| FM3 | The same with Reduce Transparency, where the wash is a plain solid one | `…WithReduceTransparency` |
| FM4 | The line is whole but tinted by the wash's blurred glow, which is not clipped | dark pixels compared in all three tests, within 15 % |
| FM5 | The line opens, and the last detail is what the wash covers now | last-detail check in all three tests |
| FM6 | The wash ends in a hard edge in the gap | looked at in the screenshots, before and after |
| FM7 | The gap between rows changes and the wash reaches the row again | the wash uses `ChatConversationSpacing.row`, not a number of its own |
| FM8 | The Review sheet and the design gallery, which use the same wash, change | `KriaButterWash` itself is not touched |

### Measured

iPhone 17e simulator, iOS 26.5, app in Turkish. The test compares the line with itself: closed it stands right above
the plan; opened, its details stand between it and the plan. Points from the top of the row.

| Run | "Ayrıntılar · 2", closed | The same line, opened | Last detail above the plan |
|---|---|---|---|
| Normal, before | 17.0-**24.0** pt, 1121 dark pixels | 17.0-29.3 pt, 1743 | **not drawn at all** |
| Normal, after | 17.0-29.3 pt, 1734 | 17.0-29.3 pt, 1744 | drawn to 15.7 of 16.3 pt |
| Accessibility L, before | 13.0-**24.0** pt, 3322 | 13.0-35.7 pt, 6299 | to **38.7** of 58.7 pt |
| Accessibility L, after | 13.0-35.7 pt, 6249 | 13.0-35.7 pt, 6299 | to 53.3 of 58.7 pt |
| Reduce Transparency, before | 17.0-**24.0** pt, 1136 | 17.0-29.3 pt, 1744 | **not drawn at all** |
| Reduce Transparency, after | 17.0-29.3 pt, 1744 | 17.0-29.3 pt, 1744 | drawn to 15.7 of 16.3 pt |

All three tests fail before and pass after. "Before" is the app of `7e441d6bd` with only the test's fixture added; the
one difference "after" is the wash's top padding. The last detail was a second loss nobody had reported: a creator who
opened the line did not see its last sentence.

![Before and after, normal and large text](plan-feed-before-after.png)

Run it:

```bash
cd src/apps/ios && xcodebuild test -project Kria.xcodeproj -scheme Kria -destination "platform=iOS Simulator,name=<simulator>" -only-testing:KriaUITests/PlanFeedReplyUITests
```

The fixture (`KRIA_CHAT_DRAFT_DETAILS=1`, `CollapsedDraftFixture`) sends the draft as a collapsed reply and keeps the
plan on its first step, so nothing moves while the line is measured. Its chat is a Montage one; the plan panel and the
reply are the same views in every format.

## 2. The faint "kria" mark beside the first caption word

Job `0c2152b3` is a Talking video, exported from the server's recipe without an editor save. Both suspects from the
ticket were checked in code on that path; no production data was read and the tester's video was not opened.

- **A path without the mark's keep-out:** not this one. `compile_phone_subtitled_plan` compiles the captions with
  `compile_caption_layers(single_line=True)`, and both its line fitting and `_make_room_for_watermark` keep out of the
  mark.
- **`y ± size` misses a second line:** not this one. Talking captions are one row.

The boxes, on the 1080×1920 canvas, for the job's look (y 0.753 and width 0.68, noted earlier for this job; size 78 px and
outline 4 px are the defaults):

| | x | y |
|---|---|---|
| Mark, opaque pixels | 60-193 | 1416-1475 |
| Widest caption the fitting lets through | from 214-215 | centred on 1446 |

So the two do not overlap: about 21 px stay free. A sweep of 167 looks at the mark's height (both rule versions, whole
sentences and word by word, sizes 64-160, outlines 0-12, y 0.74-0.80) had no overlap either; the smallest gap was
12.3 px, the clearance the code asks for. `test_talking_captions_clear_the_device_watermark` already guards this.

What the creator saw is that gap: 21 px is about one space at this size, and the mark's height and the caption's are
the same, so the mark reads as the caption's first word. **No code change here.** Two things stay open:

- whether captions should keep further away from the mark. That makes long captions narrower or smaller, so it is a
  design choice;
- a look at the real frame (0.5 s and 4.5 s). It needs the owner's OK to open the tester's video.

## 3. The old `ApprovalCard` in `Views.swift`

It shows the draft's text without stripping "Render this draft:", but nothing can open it: it is used only by
`CreationThreadView`, which only `ProjectDetailView` creates, which only `ProjectsView` creates, which only
`MainShellView` creates, and `MainShellView` is created nowhere in the app or the tests. Left as it is.
