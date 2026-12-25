# KRI-1843 A: a creator's Stop is not shown as a failed video

Filed 2026-12-17 from the KRI-1802 phone check (TestFlight build 2236, Talk to Camera, Turkish UI).
After the creator tapped Stop on a render, the chat showed the failure card "Videon oluşturulamadı"
("Your video wasn't made") with an English line under it. Parts B, C and D of the ticket have their
own causes (`docs/reviews/kri-1843-edit-after-stop.md`, PR #2782); this note is part A only.

## Cause (reproduced in the simulator)

- `cancel_render` (`app/kria/runtime.py`) cancels the job with `failure_reason = "cancelled_by_user"`
  (production job `c01f0724…`: `status = cancelled`, `variants = []`). The turn and execution become
  `cancelled`, so the observer writes no `assistant_render_failed` event.
- iOS maps job status `cancelled` to the failed stage (`CreationThread.projectStatus`), so the chat
  shows `FailedStage` with its default title "Your video wasn't made" (Turkish: "Videon
  oluşturulamadı").
- The body is `job.failure_message`, built by `job_failure_message` from `JOB_FAILURE_COPY`
  (`app/services/job_failure_reasons.py`). That table had `cancelled_by_admin` but no
  `cancelled_by_user`, so a Stop got the default "Something went wrong and this video didn't finish…".
  The thread projection builds that field in English only, hence English under a Turkish title.
- With no failure event there is no retry receipt and no typed code, so the card offered no button.
- The drawer and library row read "Needs attention" for the same reason.

Reproduction: the UI-test fixture's `cancel-render` now returns the production projection (status,
reason and the server's default line). `CreationUITests/testLivePlanFeedStopIsNotShownAsAFailure`
on `main` code: the card read "Your video wasn't made" + "Something went wrong…", no buttons
(5 assertions failed).

Not shown to the creator, then or now: the session's `last_good` names the earlier finished video on
the item, but the thread projection only carries the stopped job (`variants = []`), so the phone has
no player for it. PR #2782 makes chat edits land on that video.

## Ways this could fail (written before the code)

1. A Stop still reads as a failure: title, body, or the drawer label.
2. A real failure, or an admin cancel (`cancelled_by_admin`), loses its failure card.
3. The stopped card shows the server's line again (English on a Turkish phone).
4. The card has no way forward, or a button that cannot work (the receipt retry route only accepts a
   `failed` execution; a stopped execution is `cancelled`).
5. The card offers a remake that silently drops the creator's chat edits (review, 2026-12-18: a remake
   does not yet keep them, and the card cannot warn what would be lost).
6. A preparation failure or a device delivery failure on the same project is hidden behind the
   stopped card (both outrank the job's status in `projectStatus`).
7. Older app builds keep showing the default "Something went wrong" line.

## Change

- iOS: `CreationJob.isStoppedByCreator` (`cancelled` + `cancelled_by_user`) and
  `CreationThread.isStoppedByCreator` (also requires no preparation failure and no delivery
  failure). The failed stage shows `StoppedStage`: "You stopped this video", "Your edit and footage
  are saved. Tell me what to change." and one button, "Reply to Kria", which focuses the composer
  (`focusComposer()`, so it reaches the editor chat sheet's composer when that is shown). The
  drawer/library label reads "Stopped". All new text is EN/DE/TR in the String Catalog.
- No remake button and no remake wording (case 5). The first version had "Make it again"; review
  asked to drop it until a remake keeps the chat edits or warns what can be lost.
- Server: `JOB_FAILURE_COPY["cancelled_by_user"]` (EN/TR, German in `app/kria/copy/de.json`) so
  older app builds, and the chat copy if the observer settles a stopped job first, get a truthful
  line instead of "Something went wrong".

## Checks

| Run | Result |
| --- | --- |
| `testLivePlanFeedStopIsNotShownAsAFailure`, main app code + new fixture | failed (title, body, no buttons) |
| same test with the fix | see the PR body |
| `pytest tests/tasks/test_content_plan_build.py -k "creator_stop or humanize"` before the server change | 1 failed (default line) |
| same, after | 2 passed |
| `pytest tests/kria/test_copy_catalog.py tests/kria/test_copy_routing.py tests/kria/test_copy_completeness.py` | 100 passed |

Not covered: no phone has run this; the TestFlight check (tap Stop on a render, expect "You stopped
this video" in Turkish with a "Reply to Kria" button) is owed after merge. Admin cancels and real failures keep
the old card by construction (the check needs `cancelled_by_user`); no UI test pins them.
