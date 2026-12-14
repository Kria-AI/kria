# Creator attempts report (KRI-1800)

`scripts/kria/creator-attempts-report.py` lists every signed-up creator and each creation attempt
from stored records, read-only. It finds people whose video failed, was refused or never got
made, including those who never reported it, so each person can be matched to a blocker and
the proof needed before they are invited back (project "Win back blocked creators").
KRI-1807 (admin list) and KRI-1809 (automatic flags) will replace it.

```
 users ─┬─ mobile sessions / identities ........ last seen
        ├─ creation_threads ─┬─ events (types and counts only) ... messages, errors shown
        │                    └─ creator_agent_turns (status, codes, retry log)
        ├─ jobs (status, failure_reason, retry log) ── grouped into projects by plan item
        ├─ legacy plan items with clips and no Job
        ├─ video_feedback (up / down counts)
        └─ creation_thread_deletions
                 │  one REPEATABLE READ, READ ONLY transaction, 60 s statement timeout
                 v
   creators.csv   attempts.csv   key.csv (private)   summary.json      (mode 600)
```

## What it never reads

Chat text and payloads, thread titles, prompts, plan ideas, error messages and details,
feedback notes, model inputs or outputs, storage paths and media. Only statuses, codes,
counts and times. `key.csv` is the only file with account ids, emails and names; it never
goes to Linear, Slack or git. A test (`tests/integration/test_creator_attempts_report_cli.py`)
plants a marker sentence in every free-text field and fails if it reaches any output.

## Run it

Local (any developer database):

```bash
src/apps/api/.venv/bin/python scripts/kria/creator-attempts-report.py --out-dir ~/kria-private/kri-1800
```

Production needs an explicit go-ahead from Yasin for each run:

1. `fly proxy 15432:5432 -a nova-db` in its own terminal (see
   [export-template-text-snapshots.md](export-template-text-snapshots.md) for the URL).
2. From the repo root, with `DATABASE_URL` pointing at `localhost:15432`:
   `src/apps/api/.venv/bin/python scripts/kria/creator-attempts-report.py --out-dir ~/kria-private/kri-1800 --allow-prod`

Guards: a database that is not `localhost:5432` is refused without `--allow-prod` (the prod
proxy is localhost on another port); a folder inside a git checkout is refused; an unreachable
database writes nothing and does not echo the connection string; totals that do not add up
(accounts = synthetic + staff + one bucket per creator) write nothing and exit 3.

Keep the `.salt` file in the output folder. Codes (`K-…`, `P-…`) are a salted hash of the
account or project id, so a re-run with the same salt gives the same codes and rows already
in Linear keep pointing at the same person. Losing the salt changes every code; `key.csv`
still maps codes to accounts, so old rows can be re-coded by hand.

## Buckets (first match wins)

| Bucket | Meaning | Affected |
|---|---|---|
| `failed_unrecovered` | a failed render or chat turn with no finished video after it in that project | yes |
| `failed_recovered` | every failure was followed by a finished video in the same project | yes |
| `refused_or_blocked` | a turn ended refused, blocked or recovery, and no finished video after it | yes |
| `finished_thumbs_down` | has a finished video and gave a thumbs down | yes |
| `finished` | has a finished video, nothing above | no |
| `project_no_video` | attempted (media, message or chat turn) but never got a video | yes |
| `only_in_progress` | only attempts still running, e.g. a render waiting on the phone | unknown |
| `deleted_projects_only` | only deleted-project markers remain | unknown |
| `signed_in_no_attempt` | signed in on the phone or opened an empty project, nothing else | unknown |
| `no_activity` | account exists, nothing else | no |

Attempt rules are the creation-health report's (`app/services/creation_health.py`, imported,
not copied): a failure a retry cleared is its own failed attempt; cancelled and draft Jobs are
not attempts; an iPhone render waiting on the phone is in progress and a failed one carries
`Job.failure_reason`; an abandoned draft (`approval_expired`, `source_replaced`) is not a
failure; superseded, cancelled and inert turns are not attempts. The seeded test checks that
the two reports agree on render counts.

## What it cannot see

- Errors shown only on the phone, failed uploads, save to Photos and posting outside Kria.
  These come from what the creator said; `unknown` buckets need that.
- After 30 days, tool receipts and approvals are purged (rows say `partial_older_than_30d`);
  Jobs, turns and chat events remain.
- A Job keeps its last 20 retried failures only.
- Deleted accounts leave nothing; deleted projects leave a dated marker.

## Matching people to rows

Match each person from the WhatsApp groups by sign-up email, then by name plus sign-up day,
else mark them "not found". Confirm the blocker type (failed generation, AI misunderstanding,
hidden feature, would not post) from what they said; the bucket only suggests it. To read one
unclear project, open just that one: `python scripts/admin.py --prod GET creation-threads/<ref>/turns`
(`ref` is in `attempts.csv`). Rows by code go in the Linear document on KRI-1800; the code to
person key stays in the private sheet shared with Emir.
