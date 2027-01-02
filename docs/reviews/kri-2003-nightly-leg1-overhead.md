# KRI-2003: the nightly's first leg is planned with its measured unit phase

The nightly (`ios.yml`, seven legs of 120 min, max-parallel 3) gives leg 1 the build and every unit test.
`ui_tests.shard_tests` withholds `UNIT_OVERHEAD_SECONDS` of recorded UI from it to make room. That was 44 min,
measured on 2026-12-17..12-31. Leg 1 then ended past its 120-minute job on 5 of the 7 nights to 2027-01-02.
This change sets it to 56 min, the same measurement taken on the latest nights. Nothing else changes: still seven
jobs, max-parallel 3, the 120-minute limit, and every test in exactly one leg.

## What happened on 2027-01-02 (run 53219007393)

Leg 1 (job 164805891273) started at 23:58:50. Its build and unit step took 73.2 min: 4,574 tests, 57 skipped, 0
failures. Its UI step ran all 75 planned UI tests (31.1 recorded min, all passing, one on its 3rd attempt) and ended
at 01:58:41, 9 s before the job's deadline. "Upload iOS test diagnostics" ran until 01:59:44, so the job ended at
121.1 min and was marked `cancelled`, and with it the whole run. No test went unrun; the leg had no margin.

## Measurements

Minutes from job start to the UI step, cold builds included: checkout, cache restore, the build and, on leg 1,
the unit phase. The window is the last three nights whose leg-1 unit step passed.

| Run | Date | Leg 1 | Other legs |
| --- | --- | ---: | --- |
| 52429437334 | 2026-12-29 | 61.0 | 15.1, 17.0 |
| 53057207070 | 2026-12-31 | 67.8 | 17.1, 7.2, 21.1, 5.7 |
| 53219007393 | 2027-01-02 | 79.7 | 15.5, 7.7, 7.6, 17.3, 8.7, 5.5 |

- Leg 1's median is 67.8; the others' median is 11.9 (12 legs). The difference is 55.9, rounded to 56 min.
- The tails: leg 1's slowest was 79.7; the others' 90th percentile was 17.1 (17.3 on 2027-01-02, a cold build).
- Earlier nights were lower (47.6 on 12-25, 57.1 on 12-26). The leg-1 unit phase is growing with the unit suite,
  which is why the 12-17..12-31 median no longer fits.

UI step minutes per planned recorded minute on 2027-01-02, at the same commit (`f6bbf3098`): leg 1 1.29, legs 2–7
0.94, 1.05, 1.20, 1.14, 1.17, 1.07. Job end minus UI-step end was at most 1.2 min: leg 1's (upload diagnostics
01:58:41→01:59:44, then the post steps to 01:59:55); the others 0.5–1.1. Projected with leg 1's own measured
numbers (79.7 + 1.29 × 31.1 + 1.2), the 44-min plan gives 121.0 min; the run took 121.1.

## Partition and projected headroom

The full expected-ID partition at this branch's head is in
[`kri-2003-nightly-partition.json`](kri-2003-nightly-partition.json): 791 tests, each in exactly one leg (checked
when the file was generated, and by `test_the_nightlys_seven_parts_each_fit_their_job_at_the_measured_tail`).
`python3 scripts/ios/ui_tests.py args full` with `KRIA_IOS_UI_SHARD=<i>/7` prints the same lists.

| Leg | Tests | Recorded UI min at 44 | at 56 | Median plan | Tail (the test's model) | Slowest seen | Headroom at slowest |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1/7 | 58 | 31.1 | 20.9 | 88.7 | 106.6 | 107.8 | 12.2 |
| 2/7 | 122 | 75.1 | 76.8 | 88.7 | 112.8 | 110.7 | 9.3 |
| 3/7 | 122 | 75.1 | 76.8 | 88.7 | 112.8 | 110.7 | 9.3 |
| 4/7 | 123 | 75.2 | 76.9 | 88.8 | 112.9 | 110.8 | 9.2 |
| 5/7 | 122 | 75.1 | 76.8 | 88.7 | 112.8 | 110.7 | 9.3 |
| 6/7 | 122 | 75.1 | 76.8 | 88.7 | 112.8 | 110.7 | 9.3 |
| 7/7 | 122 | 75.2 | 76.8 | 88.7 | 112.8 | 110.7 | 9.3 |

- *Median plan* is the median time before the UI step plus the recorded UI time. The planner balances it across the
  seven legs, which is what `test_the_nightlys_first_shard_is_planned_with_its_unit_suite` asserts.
- *Tail* is what that test's sibling stacks on one leg: the tail before the UI step, the 75-leg review's
  90th-percentile pace (1.23) and 1.2 min after the UI step. It must stay within 115: the 120-minute limit less
  a 5-minute cleanup margin (`NIGHTLY_CLEANUP_MARGIN`), so cleanup and artifact upload end inside the job. At 44
  min leg 1's tail is 119.1, so that test fails too.
- *Slowest seen* takes the worst numbers measured on 2027-01-02: for leg 1, 79.7 before the UI step and pace 1.29;
  for the other legs, 17.3 and 1.20, each with 1.2 min after the UI step. Both are stacked on every leg, and each
  leg keeps at least 9.2 min.
- Every leg keeps at least 5 min after its tail (7.1 min on leg 4/7, the least; 13.4 on leg 1).

## Wall time against the scheduled CI

On 2027-01-02 the legs started in three waves: 23:58–00:48, 03:26–03:44 and 06:26. The gaps between waves (about an
hour each) were waits for a free hosted Mac while PR and main runs held them, not leg time. This change moves about
10 recorded min from leg 1 to the six others: leg 1 is projected about 13 min shorter, and each other leg about 2 min
longer. On that night's timeline, the last leg (7/7, started 06:26) would end about 2 min later, and the total Mac
time would stay about the same (−13 for leg 1, about +12 across the others). So the run's end moves by minutes.
What changes is that leg 1 ends inside its limit, and the run ends red or green on its tests instead of `cancelled`.

## Limits of this fix

- The number is a median over three nights while the unit suite keeps growing. Re-measure it when leg 1's headroom
  at the slowest seen drops under 5 min.
- `shard_tests` applies the reservation only while the full suite's recorded UI exceeds `count × overhead` (481.8
  min against 7 × 56 = 392). Past about 69 min the reservation would vanish and leg 1 would get a full share. The
  constant's comment says so.
- Proof that it works on hosted Macs is the first scheduled nightly after the merge: leg 1 should end inside 120 min.
  A manual seven-leg dispatch before the merge would cost about 680 Mac-min, so it is not part of this change.
