# KRI-1943: room for the iPhone editor's UI tests in a PR

A proposal, asked for in the review of #2934's follow-ups. It changes how long a PR's iPhone UI tests are planned to
take. It adds no Mac, drops no test and skips no check.

## What is wrong

`test_pr_editor_selection_fits_its_legs` plans the `smoke,editor` selection as five parts of at most 35 min of recorded
time. On main `254d56765` the fullest part has 2,085 of 2,100 s. Two more editor UI tests make it 2,101 s, and
`ios-contracts` fails on that PR, whatever the PR does.

Two assumptions behind that check do not hold:

1. **The recorded times are too low.** A test without a recorded time counts as 30 s. That was 148 of the 314 tests. The 138
   of them that have a time now take 41 s on average.
2. **A PR does not get five Macs.** `PR_MAX_SHARDS` stops at three, so each Mac carries far more than the target. Nothing
   compared what three Macs carry with the job's 150-minute timeout.

## What can go wrong

| # | Failure | What stops it |
| --- | --- | --- |
| 1 | A UI leg runs into the job's timeout and reports nothing | new: `test_pr_ui_legs_finish_inside_their_job` |
| 2 | A test falls out of the selection, or runs on two legs | the same test, and `ShardOverheadTests`, `test_ui_tests.py`'s partition tests (unchanged) |
| 3 | A PR takes more Macs than before | `PR_MAX_SHARDS` is unchanged, pinned to 3 in `test_select_tests.py` |
| 4 | A selection of 35 to 45 min stays on the unit leg's Mac, behind the build and the unit tests, and runs out of time | `UNIT_LEG_SECONDS`: it moves to two UI Macs above 35 min, as on main. New: `test_pr_selection_leaves_the_unit_leg_before_it_gets_long`. None is that long today: the shortest split selection is 196 min, the longest unsplit one 14 min |
| 5 | The unit leg's own work is left out of the check | both guards use what that leg measured: build, unit tests, render proofs, journey checks |
| 6 | A test without a recorded time is slower than the plan thinks | the guards give it 76 s, the time of the slowest twentieth, where the plan takes the median |
| 7 | Times recorded on slow Macs, or from retries, distort the plan | medians of passed attempts, as before (`refresh-ui-durations.py`) |

## The change

- `ui-test-measured-durations.json`: refreshed from CI logs with `scripts/ios/refresh-ui-durations.py`'s own rules.
  They come from the native legs of 155 finished `iOS` and `CI` runs between 2026-12-20 and 12-27: 119 legs, 108 with a
  log GitHub still served, 11 without one. That left 40 tests without a time. 29 of them passed in legs the script does
  not read (earlier attempts of a run) or in runs up to 12-28, and got their median from there. 739 of the 750 UI tests
  now have a time (297 before). The other 11 have no passing run in those logs; the plan counts them at the median, 29 s.
- `PR_SHARD_TARGET_SECONDS`: 35 to 45 min. The planning guard keeps its shape and its five parts.
- `UNIT_LEG_SECONDS`, new: a selection above 35 min leaves the unit leg's Mac. That is what main does today; the higher
  target alone would have kept selections of 35 to 45 min there.
- A guard for the legs a PR really gets: every selected test exactly once, and the slowest hosted leg seen, carrying the
  fullest part of today's plan, must fit `timeout-minutes` of `ci.yml`'s `journey-native` job. Legs with a Mac of their
  own and the unit leg's Mac have their own measured numbers.

## Before and after

Counted on main `bb5d65c6f`. Every merge that adds a UI test moves these numbers a little.

### Selected tests and Macs

| Selection | Tests | Hash of the test IDs, before / after | No recorded time, before / after | Recorded time, before / after | PR UI Macs, before / after |
|---|---|---|---|---|---|
| `smoke` | 5 | `2480ba9165b5` / the same | 0 / 0 | 2 / 2 min | 0, runs on the unit leg / 0, runs on the unit leg |
| `smoke,creation` | 474 | `f2f0f63cd5cb` / the same | 343 / 11 | 250 / 275 min | 3 / 3 |
| `smoke,projects` | 33 | `d855a6e17576` / the same | 13 / 0 | 15 / 14 min | 0, runs on the unit leg / 0, runs on the unit leg |
| `smoke,editor` | 314 | `cca8e4a90290` / the same | 148 / 1 | 174 / 196 min | 3 / 3 |

### What each of the three Macs carries, on the refreshed times

| Selection | Leg | Tests | Recorded time | Typical end to end | Worst case, of 150 min |
|---|---|---|---|---|---|
| `smoke,creation` | ui-1 | 158 | 92 min | 115 min | 141 min |
| `smoke,creation` | ui-2 | 158 | 92 min | 115 min | 140 min |
| `smoke,creation` | ui-3 | 158 | 92 min | 115 min | 141 min |
| `smoke,editor` | ui-1 | 104 | 65 min | 86 min | 104 min |
| `smoke,editor` | ui-2 | 105 | 65 min | 86 min | 105 min |
| `smoke,editor` | ui-3 | 105 | 65 min | 86 min | 106 min |

Typical: 16.5 min outside the tests and 1.07 times their recorded time. Worst case: the slowest leg seen, and 76 s for each test without a recorded time.

### Selections that stay on the unit leg's Mac

| Selection | Recorded time | Where its UI tests run | Typical end to end | Worst case, of 150 min |
|---|---|---|---|---|
| `smoke` | 2 min | unit leg | 54 min | 91 min |
| `smoke,projects` | 14 min | unit leg | 67 min | 106 min |
| made up, 35 min | 35 min | unit leg | 89 min | 134 min |
| made up, 40 min | 40 min | 2 UI Macs, as on main | 38 min | 52 min |
| made up, 45 min | 45 min | 2 UI Macs, as on main | 41 min | 55 min |

Left on the unit leg, the 45 min selection would need 146 of 150 min in the worst case. That is why it moves.

### The planning guard (`smoke,editor` in five parts)

| Times | Target | Fullest part | Guard |
|---|---|---|---|
| main today | 35 min | 34.8 min | passes, 15 s left |
| refreshed | 35 min | 39.2 min | **fails** by 252 s |
| refreshed | 45 min | 39.2 min | passes, 348 s left |

The new guard turns red once a leg carries more than 102 min of recorded time: about 22 min more in all for `smoke,creation`, 109 min more for `smoke,editor`.

## Observed on hosted Macs

**UI legs.** All 55 that ran to an end from 2026-12-21 to 12-28 (31 passed, 24 failed). 46 of them, from 12-23 on, still had
a readable log for the last two rows:

| | Median | Slowest |
| --- | --- | --- |
| Whole job | 91 min | 117 min |
| Job outside its UI tests | 16.5 min | 29.2 min |
| Running time per second of the plan's time | 1.07 | 1.25 |

The longest job left 33 of its 150 minutes. No leg hit the timeout. The slowest setup and the slowest pace were on
different legs, so the check uses two pairs that no leg exceeded: 22.5 min with 1.25, and 29.5 min with 1.15. Put together
as if one leg had both, 29.5 min with 1.25, creation needs 148 of 150 min.

**The unit leg's Mac.** 80 legs from 12-21 to 12-28 built, ran the unit tests and then their UI tests (all of them only the
smoke group). The split comes from the 78 whose log GitHub still served:

| | Median | Slowest |
| --- | --- | --- |
| Whole job | 54 min | 90 min |
| Job outside its UI tests | 51.4 min | 87.5 min |
| Build, render proofs skipped | 5 min | 17 min |
| Build, render proofs run | 12 min | 27 min |
| Unit tests without the render proofs (38 legs) | 27 min | 38 min |
| Unit tests with the render proofs (40 legs) | 43 min | 59 min |
| Portable journeys: wait, download, checks (102 unit legs) | 0.2 min | 0.5 min |

The check uses 88 min and a pace of 1.3. The pace is the smoke group's, 2 min long; no longer selection has run there. The
simulator renders of the journeys do not run on a PR's Macs (`PR_NATIVE_LEGS`), so they are not in these numbers.

## Does the new check fail when it should

The two guards, run against deliberately broken plans:

| Change | Result |
| --- | --- |
| None | both pass |
| The job's timeout is 100 instead of 150 min | fails: creation needs 8,458 s of 6,000, projects 6,382, editor 6,331 |
| Every test takes 1.4 times as long | fails: creation needs 11,301 s of 9,000 |
| One leg leaves out one of its tests | fails for all four groups |
| One test runs on two legs | fails for creation (475 instead of 474) and editor (315 instead of 314) |
| The unit leg takes selections up to 45 min | fails: 40 and 45 min stay on that Mac |
| The unit leg's other work takes 20 min longer | fails: a 35 min selection needs 9,210 s of 9,000 |

The planning guard with the refreshed times and the old 35 min fails too: 2,352 s of 2,100.

## Limits

- The numbers are from one week. Slower Macs or a colder build cache than any seen there are not covered.
- **Creation is the group to watch.** Its worst case is 141 of 150 min. It has room for about 22 min more recorded time in
  all, some 35 tests of average length, before the guard turns red. Then it needs a decision: a fourth Mac, or tests that take less time.
- The measured numbers do not follow along. The unit suite grows, and with it the unit leg's 88 min. A 35 min selection
  would still fit with 16 min more of that work; the longest one there today, projects, with 43 min more.
- The nightly's own legs (`ios.yml`, five shards, 120 min) keep their target and their timeout. The refreshed times spread
  their tests more evenly: 79 to 91 min per part before, 81 to 88 after.
- **Found on the way, fixed separately (`codex/nightly-ui-after-unit`):** the nightly's first part ran out of its 120
  minutes. It carries the build and the unit tests too, planned at 7 min (`UNIT_OVERHEAD_SECONDS`), and those took 49 and
  52 min in the last two full runs where it got a Mac (52081736839 on 12-27: "exceeded the maximum execution time of
  2h0m0s"; 52015369104 on 12-26: cancelled after 122 min). Its UI tests then reported nothing. The plan now gives it
  44 min, a red unit step no longer skips its UI tests, and the nightly alert names every test a red shard did not finish.
  That does not make the five parts fit. (An earlier re-timing here put all five finishing on about 45% of nights; it
  used a lighter pace than the UI step's own minutes. [The nightly's capacity](#the-nightlys-capacity-six-parts-seven-or-a-unit-only-part)
  re-times it: five parts need about 124 min a job at the median.) The
  476 recorded min of UI plus 44 min of unit work is 104 min a part before a slow Mac or a retry. The 12-31 nightly
  (53057207070) is a night it does not help: parts 1 and 2 hit the 2-hour limit (part 1 reached its UI step after 67.8
  min of build and unit work, part 2 ran its UI tests at 1.21 times their recorded time, retries included), and with the
  new plan parts 1, 2, 4 and 5 would all have passed 120 min. More parts are the open decision (next section); #3030 adds
  none.

## The nightly's capacity: six parts, seven, or a unit-only part

Asked in the review of #3030: model a sixth part and a unit-only part against the 120-minute limit, from tail
durations, with `max-parallel` still 3. Nothing here changes `ios.yml`; the added Mac time needs Emir's decision.

**What was measured.** 75 nightly and manual regression legs from 2026-12-15 to 12-31 (18 scheduled nights), job and
step times from GitHub's API, UI pace from each leg's log. A re-run attempt lists the jobs it did not re-run again
under new ids; those copies count once. No nightly has run on a commit with #3028 or #3030 yet (the first is the
18:23 UTC run on 01-01). #3028 changed only the PR workflow's isolated XCTest path (`ci.yml`, `verify.sh isolated`),
which `ios.yml` does not call. The one Mac job on a #3028 commit, main push 53121010229, reached its build step after
1.1 min and built and ran the unit tests in 57.9 min, inside the earlier range of 46 main pushes (median 52.9, 90th
percentile 64.6, slowest 71.2 min). #3030 changes the plan, not the startup.

| | Median | 90th percentile | Slowest |
| --- | --- | --- | --- |
| Part 1: start to its UI step (setup, build, unit tests), 12 legs | 53.1 min | 60.7 min | 67.8 min |
| Other parts: start to the UI step (setup, build), 59 legs | 7.8 min | 17.0 min | 25.1 min |
| After the UI step | 0.8 min | 1.1 min | 1.3 min |
| UI step minutes per recorded minute, 69 legs, retries and cut legs included | 1.11 | 1.23 | 1.35 |
| The same, from 12-22 on (41 legs) | 1.11 | 1.19 | 1.25 |

The pace is the UI step's minutes over the recorded time (today's files) of the tests that finished in it. On 12-31,
part 4 finished tests recorded at 95.5 min in 106.9 min (1.12). The 478.2 recorded min of today's suite at 1.11, plus
the startups, is 124 min a job over five jobs, whatever the split.

**Options.** Parts come from `ui_tests.shard_tests` on main: six and seven parts keep the 44 min unit allowance; the
unit-only leg runs the build and the unit tests, and five UI parts split the suite evenly. "At the tail" stacks the
90th percentiles of the first four rows as if one leg had all of them (stricter than a job's own 90th percentile);
"worst" stacks the slowest values.

| | Jobs | Recorded UI a part | Longest job at the tail (margin) | Worst (margin) | All parts finish | Nightly, start to end | Mac-min a night (added) | Added a month |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Today, five parts | 5 | 60.4 + unit; 104.5 | 146.7 (-26.7) | 168.0 (-48.0) | 0.1% | 250 (293) min | 620 | — |
| (a) six parts | 6 | 43.0 + unit; 87.1 | 125.2 (-5.2) | 144.4 (-24.4) | 56% | 212 (250) min | 629 (+9, +18 at the tail) | +258 (+537) |
| (b) five UI parts + unit-only leg | 6 | unit only; 95.7 | 135.8 (-15.8) | 156.0 (-36.0) | 17% | 230 (272) min | 629 (+9, +18) | +258 (+543) |
| (c) seven parts | 7 | 30.5 + unit; 74.7 | 110.0 (+10.0) | 127.6 (-7.6) | 90% | 271 (319) min | 637 (+17, +36) | +513 (+1,086) |

From 12-22 on, the longest job at the tail is 140.2 (today), 119.5 (a), 129.6 (b) and 104.7 min (c); the worst is
115.5 min for (c); all parts finish on 0.1%, 85%, 37% and about 100% of nights. The unit-only leg itself needs 62-69
min at the tail, so (b) spends a whole Mac on 55 min of work and still leaves 95.7 min of UI a part.

- "All parts finish": each observed leg's own startup, pace and tail applied to a part of the new size, the share
  that ends within 120 min, multiplied over the parts. Part 1 pairs every observed part-1 startup with every pace.
- "Nightly, start to end": the matrix order, three jobs at a time, the 5-min Linux contracts leg last, no wait for a
  Mac; median jobs (jobs at the tail in brackets). Six jobs fill two rounds evenly, so (a) ends sooner than today.
  Today three Macs are busy for about 121 min and two for the rest; (a) keeps three busy for about 212 min; (c) keeps
  three busy for about 180 min, then needs a third round on one Mac for about 90 min.
- Mac minutes: the jobs' minutes, median (at the tail in brackets); a month is 30 nights. A manual full regression
  adds the same per run. Today's plan also loses time to cut jobs: 17 of the 75 legs ran into the limit (2,091
  Mac-min) and their unfinished tests did not report.

**Cost.** The repository is public, so hosted Mac minutes cost nothing (see [Baseline](../runbooks/change-based-ci.md#baseline);
GitHub's Actions billing page lists standard hosted runners in public repositories as free). What the nightly spends
is three of the account's five Macs while it runs. At GitHub's list rate for a private repository, $0.062 a macOS
minute, (a) would add about $16 a month ($33 at the tail) and (c) about $32 ($67).

**Recommendation: seven parts.** It is the only option with room at the tail (10 min, 15 from 12-22), it finishes on
about 90% of nights, and it keeps `max-parallel: 3`. Six parts fit at the median but have no room at the tail (-5.2 min; +0.5 from 12-22), and
the unit-only leg is worse than six parts for the same added Mac.

**Decided (2027-01-01).** Emir approved seven jobs on standard hosted runners, `max-parallel` still 3.
`ui_tests.MAX_SHARDS` is 7 and `ios.yml` has six- and seven-leg matrices, so every count the selector can return has
one; the 120-minute limit and the 44 min unit allowance are unchanged. The seven parts on main, recorded and at the
tail (90th-percentile startup, 1.23 pace, tail):

| Part | 1 (+ unit) | 2 | 3 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Recorded UI | 30.5 | 74.7 | 74.7 | 74.5 | 74.7 | 74.5 | 74.5 |
| Job at the tail | 99.4 | 109.9 | 110.0 | 109.8 | 109.9 | 109.8 | 109.8 |
| Margin to 120 | 20.6 | 10.1 | 10.0 | 10.2 | 10.1 | 10.2 | 10.2 |

`test_the_nightlys_seven_parts_each_fit_their_job_at_the_measured_tail` checks this on every change: about 8 recorded
minutes more a part (some 57 min of UI tests in all) turn it red, which needs the next decision. Re-measure after a
week of seven-part nightlies; the nightly alert names the tests a cut part did not finish.
