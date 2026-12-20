# Prod flag snapshot: 109 switches recorded as on (KRI-1879, 2026-12-19)

`src/apps/api/tests/prod_flags.snapshot.json` is what every "runs as production does" test
(`tests/_prod_profile.py`), the Kria scorecards and `replay_job.py` read. Its last broad
evidence was the Fly digest comparison of 2026-10-08, so switches turned on since then still
read `false` with `source: default`, and those tests ran with them off.

PR #2803 (`KRIA_APPROVAL_READINESS_ENABLED`) was merged into this branch while both were open,
then landed on `main` (2026-12-20), and `main` was merged in here. The snapshot now differs from
`main` in exactly the 109 settings below. Each snapshot merge conflict was resolved with the
script (`set` for readiness, `refresh` for settings `main` added), never by hand.

## Failure modes of `refresh --fly-digests` (written before the code)

The new command repeats the digest comparison so the snapshot cannot fall behind again. Ways
it could go wrong, each ruled out by the code and checked by
`tests/test_prod_flags_snapshot.py`:

1. It reads or prints a secret value. It may only run `fly secrets list --json`, keep the
   name, status and digest of each secret, and never print or store a digest.
2. Its "true" reference is not true, so every flag it reads as on is wrong. The reference must
   be `PHONE_RENDERING_ENABLED`, read as `true` from production in the same run (13).
3. Its "false" reference is not false. `CLOUD_RENDER_EXECUTION_ENABLED` must be read as
   `false` from production in the same run (13); a digest comparison cannot vouch for it.
4. Both references share a digest, so nothing can be told apart. It must stop.
5. A secret holds another spelling (`1`, `True`, `yes`): its digest matches neither reference.
   It must not guess; the entry stays and the name is reported.
6. A secret is staged but not deployed: production does not run it yet. Left, reported.
7. It overwrites stronger evidence: `EDIT_PROPOSAL_SEMANTIC_ENABLED` has the "true" digest but
   2026-11-14 job data shows the route never runs it. Entries recorded from job data, a live
   read, a decision record or a runbook are kept; a disagreement is reported for a person.
8. A setting declared in capitals in `Settings` (`RENDER_AUTOSTOP_ENABLED`) is never matched,
   so it is neither compared nor recordable with `set` (which lower-cased every name).
9. A secret was removed: production now runs the code default, but an old digest record still
   says on. The entry must go back to the code default.
10. Non-boolean settings (allowlists, model names, protocol minimums) are touched. Only
    boolean settings are compared.
11. Entries that already agree are rewritten (source churn with no new information). Only a
    disagreement changes an entry.
12. `fly` is missing, logged out or prints something other than JSON: it must stop before
    writing anything.

Added after review on #2822 (written before the change):

13. A reference changed in production after it was recorded. The snapshot still says `true` /
    `false` from a trusted source, so a check of the recorded entry passes and every flag that
    shares the reference's digest is silently relabelled. Both references must come from the
    running production API in the same run (`GET /admin/kria/phone-render-config`, which now
    also reports `cloud_render_execution_enabled`), never from the snapshot.
14. The production API does not report a reference (a deploy from before that field existed) or
    reports it with the other value: stop. Never fall back to the recorded entry.
15. The live read fails (not logged in, network): stop before writing anything.
16. `refresh --live` alone breaks against a production API that does not report
    `cloud_render_execution_enabled` yet. It must record what the API does report and leave that
    entry as recorded.

Accepted: the live read and `fly secrets list` run seconds apart, so a secret changed between the
two is not caught by this run; the next refresh sees it.

## Failure modes of the test updates (written before each update)

Recording the switches as on made the prod-profile tests run with them on for the first time.
Every test that then failed was traced to one switch (a delta-debugging pass over the 110
changed entries, then a probe). Ways a test update could hide a real problem:

T1. A test is "fixed" by turning a production switch off, so it stops testing production. A
    hold is allowed only where the test is about something else, the hold names the switch and
    why, and the production path is tested elsewhere or filed as a bug.
T2. A pinned digest is re-pinned over a real change. A re-pin is allowed only when holding the
    newly recorded switches at their old value reproduces the old digest exactly, so the only
    difference is the sections those switches add.
T3. A fake is given a field or shape real objects do not have. A fake gains only what every
    real object carries, in the shape the code writes it (copied from a fake that already
    mirrors it), and every test that uses the fake must still pass.
T4. A helper that rebuilds production text uses different gates than production, so the
    test checks text the model never sees. The test must also assert the text is in the real
    prompt.
T5. An expected answer is changed to whatever the code now says. The new expectation must be
    what production intends, shown by the switch's own ticket or tests, not by the output.
T6. A real bug is written into a test as expected. A product failure goes to its own issue;
    the test keeps the old setting for its own subject and names the issue.

## What failed with the switches on, and what was done

First run of the prod-profile files (145 files plus the snapshot guard) on a private scratch
database: 264 failed, all of which pass on the old snapshot. Each failure was traced to the
switch that causes it (delta debugging over the changed entries, then a probe).
A test that failed for more than one switch is counted in each of its rows, so the rows add
up to more than 264.

| Tests | Switch | Cause | Done (rule) |
| --- | --- | --- | --- |
| 218 across the suite | `AI_COST_CONTROL_ENABLED` | The paid-call ledger refuses every stub model call in the `development` usage environment (`paid_test_attribution_required`); no provider is ever reached. | `PAID_CALL_LEDGER` in `_prod_profile.py`: the profile applies every recorded value except the ledger, like model choices. `replay_job.py` keeps its own capped envelope. (T1: the ledger's own tests turn it on.) |
| 26 choice-gate tests (KRI-1025/1067/1068) | `INFORMATIVE_TEXT_DESIGNS_ENABLED` | The gate's fake thread reader did not cover `_load_raw_creator_request`, which this switch reads. | The fake now answers it from the same thread rows (T3). |
| 12 music-request tests | `PHONE_SUBTITLED_EDITOR_MEDIA_ENABLED` | The `phone_job()` fake had no `all_candidates`; every real Job has it. | Added, in the shape `_talking_job` already uses; all 902 tests that use the fake pass (T3). |
| 4 lane fingerprints (`test_insert_and_cutaway_lanes.py`) | six prompt switches | The closed-lane Talking prompt gained the sections six recorded switches add. | Re-pinned; restoring exactly those six entries reproduces the old four digests (T2). |
| 2 cutaway prompt tests (KRI-1151) | `PHONE_TALKING_INSERT_CLIPS_ENABLED` | The test rebuilt the section without the insert lane's gate. | The helper uses the planner's own gate and the test still asserts the text is in the real prompt (T4); the byte test holds the insert lane closed, the pairing is pinned by L1-L4/M4. |
| 4 release-profile rows | `TALKING_MULTI_CLIP_ENABLED` | "Wrong clip count" used 2 clips; production takes 1 to 10. | The row uses `TALKING_MULTI_CLIP_MAX_CLIPS + 1` (T5). |
| 1 pin fallback | `PHONE_TALKING_CORNER_TEXT_ENABLED` | Talking now has a corner lane, so a too-long line is asked about ("can you shorten it?"). | Both cases tested: no lane (KRI-1302) and production (T5). |
| 3 KRI-1009 journeys | `PHONE_TALKING_CORNER_TEXT_ENABLED` + `KRIA_HONEST_REPLY_LINES_ENABLED` | In production the creator's top title stays a corner pin and is dropped when a face is at the top, with no word to the creator. | **Product bug, filed as KRI-1880.** The file holds both switches off (they went on in the same release, 2026-11-11) and names the issue (T1, T6). |
| 1 KRI-1394 closed gate | `SPEAKER_BACKGROUND_ENABLED` + `SPEAKER_FULL_OPENING_ENABLED` | The "closed gate" case relied on the real gate being closed. | The gate is closed explicitly; the open path is `test_o3` (T1). |
| 1 KRI-1237 replay | `SPOKEN_LIST_LABELS_ENABLED` | The recorded run has the word-triggered wording, so the switch was off for it (the new wording shipped behind it on 2026-11-06). | The replay holds it off (T1). |
| 1 KRI-598 historical manifest | four later switches | The recorded 2026-10-11 manifest predates timed cards, several Talking clips and two Voiceover lanes. | Held off with their dates, like the full-screen lane already was (T1). |
| 3 order tests (Leverkusen M1, KRI-1112) | `KRIA_UNSTATED_ORDER_DEFAULT_ENABLED` | Production no longer asks about an unsaid inner order; it plays the added order and says so. | These pin the switch-off path and hold it off, naming the tests of the switch-on path (T1, T5). |
| 12 KRI-945 journeys (claims, global text) | `PHONE_TIMED_CARDS_ENABLED`, then `INFORMATIVE_TEXT_DESIGNS_ENABLED` + `PHONE_TEXT_STYLING_ENABLED` | First the photo card (as below). Past it, the research writer gets the designed-text prompt, which the journeys' recorded model answers do not cover. | Photo card seeded as below. `INFORMATIVE_TEXT_DESIGNS_ENABLED` held off with the reason: re-recording is a paid run; designed research copy is tested in `test_kri1580_kyoto_research_copy.py` (T1). |
| 3 pending-visual journeys | `PHONE_TIMED_CARDS_ENABLED` | Production first asks "Which photos go on top of a video?" in a montage with photos. | The chat is seeded with that card already shown (`tests/kria/_photo_card_asked.py`, the real card shape); the card has its own tests (T1). |

### Outside the prod-profile file list

The file list (`grep -rlE "_prod_profile|prod_profile|talking_thread"`) misses tests that borrow
a helper from such a file. The `make verify-kria` set found 8 more failures in 4 files, all
passing on `main`'s snapshot:

| Tests | Switch | Cause | Done (rule) |
| --- | --- | --- | --- |
| 2 insert-clip prompt tests (KRI-1151) | `PHONE_CLIP_SOUND_WINDOWS_ENABLED` + `PHONE_TALKING_CUTAWAY_SOUND_ENABLED`; `BRIEF_LONG_REQUEST_ENABLED` | The tests rebuilt the insert section with the full-screen clip lane closed and the brief section by hand; production opens that lane on this manifest and adds the long-request cap. | Both rebuilt with the planner's own gates and builder, and still asserted to be in the real prompt (T4). The "closed is open minus the section" byte check runs with the full-screen lane closed, because while it is open its own section changes with the insert lane (pinned by L2-L4/M4) (T1). |
| 1 background-focus capability test (Qendresa 18) | `SPEAKER_FULL_OPENING_ENABLED` | "Focus off at build 41" was compared with no build at all; the full opening is also gated at build 41. | Compared with the same build, focus off (T5). |
| 1 route-lines golden (KRI-1097) | `KRIA_HONEST_REPLY_LINES_ENABLED` | With it on, the unified montage card drops "I can't add sound effects on this video yet": that route's writer plays licensed effects (KRI-1561, `sfx_unless`). | Re-recorded with `score_route.py --write-golden-lines`, the file's own path; the diff is that one line in English and Turkish, and the "every not-applied line says not" guard passes (T5). |
| 4 Tahini Voiceover hold tests | `KRIA_UNSTATED_ORDER_DEFAULT_ENABLED` | The run was 2026-11-17; the switch went on 2026-11-22. With it, the unordered opening group plays in added order, so r4 is promised instead of asked. | Held off only in the tests that compare with the run's rows or are about the unordered group, with the reason (T1). |

After these updates, the same 146 files on the same private database (`-n 6`, macOS):
**4274 passed, 39 skipped, 0 failed**. 39 skips is also the count on `main`'s snapshot (the first run here, and PR #2803's).

### The whole API suite

Because of that gap, the whole `tests/` tree was also run once on this branch (`-n 8`, macOS):
56523 passed and 1457 failed or errored, almost all from the run itself (the disk filled up,
"too many clients" on Postgres, FFmpeg/Tesseract and Linux-only gates). The 90 files with any
failure were run again with `-n 3` on this branch and on `main` (same commit, `main`'s
snapshot). Three failed only on this branch; run alone, two pass and the third
(`test_creator_attempts_report_cli.py`) fails the same way on `main`. Nothing else differs.

## Scorecards, old vs new snapshot

Every fixture under `tests/fixtures/kria_replay/` was scored on `main`'s snapshot and on this
one. The route fixtures (`lipsync_song`, `narrated`, `slide_post`, `speech_excerpt`,
`talking_head`, `talking_keep_whole`, `voiceover_montage`) give identical reports, cards and
checks. The 15 fixtures `score_route.py` cannot read (no `strategy`/`route` key) crash the same
way on both and are graded by their own `score_*.py` scripts, which were run instead:
`score_29_ekim`, `score_kri1365_edit_route`, `score_kri_tadic_length`,
`score_fenerbahce_lask_undated` and `score_kri1445_lyrics_montage` are identical;
`score_fenerbahce_lask_trip` has the same 35 VERIFIED rows in a different list order.

`score_assos` check 13 could not run on the new snapshot: its planner stub did not answer the
whole-request read `INFORMATIVE_TEXT_DESIGNS_ENABLED` adds (the same gap as the choice-gate
fake). The stub now answers it with the creator's message; the summary is identical to `main`'s
afterwards.

## Before and after, with no network (PR #2803's head vs this branch)

"Before" is PR #2803's head (`dddb86bc2`: `main` plus readiness on); "after" is this branch with
#2803 merged in. Both ran on macOS on private test databases with no provider key a run could
spend: the Claude keys were removed from the environment, OpenAI/Gemini/fal got fake values,
and a scratch `sitecustomize`/pytest plugin refused every connection that was not to
localhost or a Unix socket and logged the test that tried.

| Set | Before (#2803's head) | After (this branch) |
| --- | --- | --- |
| 146 prod-profile files | 4269 passed, 39 skipped, 0 failed | 4274 passed, 39 skipped, 0 failed |
| `make verify-kria` set | 15857 passed, 8 failed | 15858 passed, 14 skipped, 8 failed |
| 23 `score_route.py` fixtures + 17 `score_*.py` scripts | exit codes | same exit codes |

The extra passes are the tests this PR adds. The 8 failures are the Linux-only render-review
admission tests in both columns.

Outside connections the guard refused:
- Google's metadata address (`169.254.169.254`), the storage client looking for default
  credentials. Free, and about the same count before and after.
- Gemini, from the opening-title writer (`nova.compose.opening_title`): 8 attempts in the
  prod-profile files (the KRI-945 claims and global-text journeys) and 11 in the verify-kria set
  (the same plus `test_plan_snapshot_postgres.py`). The same tests try it on #2803's head, so no
  switch recorded here causes it; it is filed as KRI-1882. The tests pass because the call fails.
- No scorecard made any outside connection.

Scorecard differences, before vs after (grades and exit codes are the same):
- `score_29_ekim` check 3 (failing on both): the one-word title op now carries a per-word
  `weight`, so its shortest piece is 0.043 s instead of 0.081 s (floor 0.25 s).
- `score_route.py --fixture narrated`: 166 route-code calls instead of 170.
- The rest differ only in random ids, database names and line numbers.

### After merging `main` (`0dd811da0`)

Same guard, same code with this branch's snapshot: the 148 prod-profile files gave 4302 passed,
39 skipped, 0 failed. The `make verify-kria` set gave 15999 passed and 11 failed: the 8
Linux-only tests, `test_kri824_photo_hold_e2e.py` (2) with `SimpleNamespace has no attribute
proposal_version`, and one 30 s timeout in `test_stale_and_expired_approvals.py`. An earlier run
on `92a86645b` had a different set of 11 with the same `SimpleNamespace` error. Which tests hit it
changes from run to run, and with `main`'s snapshot on the same code the `kri824` pair failed the
same way, so it is not caused by any switch recorded here. Filed as KRI-1892.

## Left as they are

- Tests that set `KRIA_APPROVAL_READINESS_ENABLED` on by hand after `apply_prod_profile` (26
  places in 16 files) now repeat the profile. They still pass and some may be deliberate, so
  they are not removed here.
- `EDIT_PROPOSAL_SEMANTIC_ENABLED` has the "true" digest but stays `false`: 2026-11-14 job data
  shows the route never runs it. `refresh --fly-digests` reports it every time.
- The KRI-945 journeys run with `INFORMATIVE_TEXT_DESIGNS_ENABLED` held off until someone
  approves a paid re-recording of their model answers with it on.
- No release-profile row covers a supported two-clip Talking edit end to end through the
  worker (`test_ios_device_release_profile.py` now checks only that 11 clips are refused).
- No test pins the Voiceover r4 promise ("I'll put the clips you named first or last as you
  asked") for an opening group played in added order under `KRIA_UNSTATED_ORDER_DEFAULT_ENABLED`;
  `test_unstated_order_default.py` covers the default on montage drafts.
- `make verify-kria` after the updates: contracts check passes; 15858 passed, 14 skipped, 8
  failed. The 8 are the render-review admission tests that need Linux
  (`_resource_limits_supported()`), as on `main`.
