# KRI-1787: Intro Styles opens on its looks

Emir's report (2026-12-08): tapping "Try intro styles" on iPhone opened an empty picker, and the looks took a
while to show. Acceptance: the first frame is never blank; with the looks prepared, real selectable styles show
within 100 ms p95 of the tap; a cold miss shows stable placeholders at once that the looks fill in place; loading,
"nothing fits" and a failure with retry stay distinct; no stale look for another title, edit or account; no model
call on open; opening the editor is not slower; a pick still applies the right look.

## What the time was spent on (before)

Measured on the iOS Simulator with an optimized build (`-O`, whole module), the KRI-1633 Talking fixture, and the
route answering 600 ms after the request (the assumed phone round trip plus the offer's server work). The server
part alone is small: `build_offer` measured ~80–100 ms median on a Mac (473 ms on the first call of a process).

- The panel's first frame came at ~50 ms, but it was three faint skeleton tiles (ink at 8 % opacity, no name rows),
  which reads as an empty picker.
- The request only started when the panel appeared, so the first look she could pick came after the whole round
  trip: p50 733 ms, p95 782 ms on the simulator. On a phone this is the network time plus the server time.
- Every tile then drew its still from her footage on each open; closing and reopening the panel drew them all again
  (all previews ready on reopen: p50 717 ms, p95 847 ms) because the tile state was lost with the panel.

So the wait was not the server's work: it was the request starting late and the stills being redrawn every time.

## What changed

- The editor asks the route ahead of the tap (1.5 s after it finishes opening, 0.25 s after the Text tool shows the
  entry), at most once per title and at most once every 10 s, and draws the looks' stills, quietly. The answer and
  the stills are kept on the phone (`IntroStylesStore`, `IntroStylePreviewStore`), keyed by account, item, variant,
  saved edit (`base_generation`) and the title rows (ids, words, window), ten minutes at most, emptied on sign-out.
- The panel opens on the kept looks, stills included, from its first frame. Without them it shows four placeholder
  tiles the size of a look and its name, and the looks fill them in place.
- "Nothing fits" and the retry line stay distinct; a prefetch never shows its own failure (the panel asks again
  and shows that one), and a 409 from a prefetch never reloads the editor. The request times out after 20 s.
- After the PR's self-review: only offers are kept ("nothing fits" can change with a photo she adds to her cards, so
  every open asks again); a prefetch's 404 takes the entry away at once; the prefetch follows the editor's document
  change counter instead of reading her text rows on every redraw, and asks once per title whatever the answer.
- The route is the same deterministic offer builder; no model call was added.

## Numbers (iOS Simulator, iPhone 17e, iOS 26.5, `-O` builds, 8 runs each, interleaved)

`scripts/ios/bench.sh --label kri1787-fix --vs kri1787-base --skip-build --only
testIntroStylesOpenCold,testIntroStylesOpenAtOnce,testIntroStylesReopen --iterations 8 --rounds 2`
(base = `e0a5f14ce`, the timing signposts without the fix; fix = this branch). Tap to:

| case | first frame (p50 / p95) | first look she can pick (p50 / p95) | every still drawn (p50 / p95) |
|---|---|---|---|
| First open, 2 s after the editor opens: before | 50 / 66 ms | 733 / 782 ms | not recorded (see below) |
| First open, 2 s after the editor opens: after | 49 / 67 ms | 49 / 67 ms | 49 / 67 ms |
| Open as soon as the editor shows: before | 49 / 50 ms | 750 / 783 ms | not recorded (see below) |
| Open as soon as the editor shows: after | 49 / 66 ms | 49 / 66 ms | 49 / 66 ms |
| Reopen in the same editor: before | 33 / 49 ms | 33 / 49 ms | 717 / 847 ms |
| Reopen in the same editor: after | 33 / 33 ms | 33 / 33 ms | 33 / 33 ms |

"First frame" is the frame after the tap (the panel animating in), so "first look" equal to it means the looks are
on that first frame. The prepared case is within the 100 ms p95 target on the simulator. The base build's run
recorded no "every still drawn" interval for the two first-open cases (XCTest reported none, although the test
waited until no tile was drawing); the reopen case shows what redrawing every still costs.

**Opening the editor.** The prefetch's trigger is nil until the editor has finished opening (`isLoadingEditor` false
and `loadState == .loaded`), then waits 1.5 s (0.25 s once the Text tool shows the entry); it publishes nothing.
On the simulator, launching the intro-styles fixture with the fixed build, the signpost log shows the prefetch
request at +2.2 s after process start, after the editor had opened; no signpost on the opening path moved.
`PerfUITests.testEditorOpen` could not give a before/after: it fails the same way on both builds on this Mac ("The
chat offers no Open editor", with the simulator in Turkish and with `-testLanguage en`), so it is not a result of
this change and no editor-open number is claimed here.

**A slower route (3 s).** `testIntroStylesOpenAtOnce` with `KRIA_PERF_INTRO_STYLES_MS=3000`, 8 runs each,
interleaved, `-testLanguage en`: first look before p50 3116 / p95 3299 ms, after p50 49 / p95 49 ms; first frame
49 / 50 ms before and 49 / 49 ms after. XCUITest takes several seconds from the editor showing to the tap on the
entry, so even this "at once" case is a prepared open; the true cold miss (a tap before the answer is in) is
covered by `testAColdOpenShowsPlaceholdersAtOnceAndTheLooksFillThemIn` below, not by a timing.

## Cold miss, loading, nothing-fits and failure

`IntroStylesUITests` (XCUITest, simulator):

- `testAPreparedOpenShowsDrawnLooksOnItsFirstFrameAndAsksTheRouteOnce`: after the prefetch, the panel's
  first frame has the looks, the route was asked once, and a pick saves the right rows.
- `testAColdOpenShowsPlaceholdersAtOnceAndTheLooksFillThemIn`: with the fetch-ahead off
  (`KRIA_EDITOR_INTRO_STYLES_PREFETCH=0`, so the open is cold however slow the simulator is) and a 12 s route, the
  panel shows the placeholders at once, then the looks in their place.
- `testOfflineShowsTheRetryLineAndRetryLoadsTheLooks`: offline, the retry line (not the placeholders, not
  "nothing fits") shows; retry brings the looks.

Unit (`NativeEditorSessionTests`, failure list P1–P5 written before the tests):
`testPreparedIntroStylesAreKeptForTheirTitleEditAndAccountOnly` (a changed title, a newer saved edit or another
account never sees the kept looks), `testAFailedPrefetchIsQuietAndTheOpenAsksAgainShowsItsFailureAndRetries` (a
prefetch failure stays quiet, a 409 never reloads, at most one prefetch every 10 s),
`testAPickFromPreparedLooksAppliesThatLooksRowsAndStaysShown`. From the self-review (P6–P9):
`testAPrefetchThatHearsTheRouteIsOffTakesTheEntryAwayAtOnce`, `testNothingFitsIsNeverKeptSoEveryOpenAsksAgain`,
`testThePrefetchAsksOncePerTitleEvenWhenNothingFits`, `testAnOpenWhileThePrefetchIsOutJoinsItAndAsksOnce`. These ran
only in CI: the Mac's disk was too full for a local build when they were added.

## Not measured

- No real iPhone: the phone was not connected to this Mac (`devicectl` lists it as unavailable), so there are no
  device numbers. A phone's round trip and still drawing are slower than the simulator's; the prefetch hides both
  when she opens the panel more than a second or two after the editor, but a tap faster than the round trip still
  sees the placeholders for the rest of it.
- No production network timing; the 600 ms route delay is an assumption.

Device checks for the creator build: open the panel cold and again; open it with slow network and offline (retry
line, then the looks); change the title words and reopen (new looks, never the old ones); switch videos and
accounts and reopen.
