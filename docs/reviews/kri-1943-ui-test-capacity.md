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
| 4 | A selection of 35 to 45 min now stays on the unit leg's Mac | none exists today: the shortest split selection is 192 min, the longest unsplit one 14 min |
| 5 | Times recorded on slow Macs, or from retries, distort the plan | medians of passed attempts, as before (`refresh-ui-durations.py`) |

## The change

- `ui-test-measured-durations.json`: refreshed from CI logs with `scripts/ios/refresh-ui-durations.py`'s own rules.
  They come from the native legs of 155 finished `iOS` and `CI` runs between 2026-12-20 and 12-27: 119 legs, 108 with a
  log GitHub still served, 11 without one. 710 of the 750 UI tests now have a time (297 before). The other 40
  have no passing run in those logs and still count as 30 s.
- `PR_SHARD_TARGET_SECONDS`: 35 to 45 min. The planning guard keeps its shape and its five parts.
- A second guard for the legs a PR really gets: three at most, slowest setup seen (24 min) plus the fullest leg's tests at
  the highest overhead seen (1.25 times their own time) must fit `timeout-minutes` of `ci.yml`'s `journey-native` job.

## Before and after

Counted on main `bb5d65c6f`. Every merge that adds a UI test moves these numbers a little.

### Selected tests and Macs

| Selection | Tests | Hash of the test IDs, before / after | No recorded time, before / after | Recorded time, before / after | PR UI Macs, before / after |
|---|---|---|---|---|---|
| `smoke` | 5 | `2480ba9165b5` / the same | 0 / 0 | 2 / 2 min | 0, runs on the unit leg / 0, runs on the unit leg |
| `smoke,creation` | 474 | `f2f0f63cd5cb` / the same | 343 / 39 | 250 / 267 min | 3 / 3 |
| `smoke,projects` | 33 | `d855a6e17576` / the same | 13 / 0 | 15 / 14 min | 0, runs on the unit leg / 0, runs on the unit leg |
| `smoke,editor` | 314 | `cca8e4a90290` / the same | 148 / 10 | 174 / 192 min | 3 / 3 |

### What each of the three Macs carries, on the refreshed times

| Selection | Leg | Tests | Recorded time | Typical end to end | Worst case, of 150 min |
|---|---|---|---|---|---|
| `smoke,creation` | ui-1 | 158 | 89 min | 110 min | 135 min |
| `smoke,creation` | ui-2 | 158 | 89 min | 110 min | 135 min |
| `smoke,creation` | ui-3 | 158 | 89 min | 110 min | 135 min |
| `smoke,editor` | ui-1 | 105 | 64 min | 83 min | 104 min |
| `smoke,editor` | ui-2 | 105 | 64 min | 83 min | 104 min |
| `smoke,editor` | ui-3 | 104 | 64 min | 83 min | 104 min |

Typical: 13 min of setup and 1.09 times the recorded time. Worst case: 24 min and 1.25 times.

### The planning guard (`smoke,editor` in five parts)

| Times | Target | Fullest part | Guard |
|---|---|---|---|
| main today | 35 min | 34.8 min | passes, 15 s left |
| refreshed | 35 min | 38.4 min | **fails** by 206 s |
| refreshed | 45 min | 38.4 min | passes, 394 s left |

The new guard turns red once a leg carries more than 101 min of recorded time: about 36 min more in all for `smoke,creation`, 110 min more for `smoke,editor`.

## Observed on hosted Macs

All 46 PR UI legs that ran to an end from 2026-12-21 to 12-27 (16 runs; 26 passed, 20 failed):

| | Median | Longest |
| --- | --- | --- |
| Whole job | 91 min | 117 min |
| Before the first UI test | 13 min | 24 min |
| Running time per second of passed tests (25 legs with readable logs) | 1.09 | 1.25 |

The longest job left 33 of its 150 minutes. No leg hit the timeout. Of the 35 cancelled ones, 30 never got a Mac and five
were stopped early.

## Does the new check fail when it should

`test_pr_ui_legs_finish_inside_their_job`, run against deliberately broken plans:

| Change | Result |
| --- | --- |
| None | passes |
| The job's timeout is 100 instead of 150 min | fails: creation needs 8,112 s of 6,000, editor 6,243 |
| Every test takes 1.4 times as long | fails: creation needs 10,781 s of 9,000 |
| One leg leaves out one of its tests | fails for creation, projects and editor |
| One test runs on two legs | fails for creation (475 instead of 474) and editor (315 instead of 314) |

The planning guard with the refreshed times and the old 35 min fails too: 2,306 s of 2,100.

## Limits

- The numbers are from one week. Slower Macs or a colder build cache than any seen there are not covered.
- The nightly's own legs (`ios.yml`, five shards, 120 min) keep their target and their timeout. The refreshed times spread
  their tests more evenly: 80 to 88 min per part before, 79 to 86 after.
- **Found on the way, not fixed here:** the nightly's first part runs out of its 120 minutes. It carries the build and the
  unit tests too, planned at 7 min (`UNIT_OVERHEAD_SECONDS`), and those took 49 and 52 min in the last two full runs where
  it got a Mac (52081736839 on 12-27: "exceeded the maximum execution time of 2h0m0s"; 52015369104 on 12-26: cancelled
  after 122 min). Its UI tests then report nothing.
