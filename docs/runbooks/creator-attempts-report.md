# Creator attempts report (KRI-1800) and admin creator list (KRI-1807)

`scripts/kria/creator-attempts-report.py` lists every signed-up creator and each creation attempt
from stored records, read-only. It finds people whose video failed, was refused or never got
made, including those who never reported it, so each person can be matched to a blocker and
the proof needed before they are invited back (project "Win back blocked creators").
The same counts are also served live by `GET /admin/creators` (KRI-1807, below); KRI-1809
(automatic flags) builds on both. The script stays for the matching run, which needs
`key.csv`, and for a one-off export of every row.

The rules (attempts, buckets, same-event pairing, code scrubbing) live in one place,
`app/services/creator_attempts.py`; the script and the route both import them, so they agree.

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
   creators.csv   attempts.csv   summary.json   [key.csv, only with --with-key]   (mode 600)
```

## What it never reads

Chat text and payloads, thread titles, prompts, plan ideas, error messages and details,
feedback notes, model inputs or outputs, storage paths and media. Only statuses, codes,
counts and times. `key.csv` is the only file with account ids, emails and names; it is written
only when the run asks for it with `--with-key`, and it never goes to Linear, Slack or git. A test (`tests/integration/test_creator_attempts_report_cli.py`)
plants a marker sentence in the free-text fields (chat events, titles, ideas, error messages
and details, feedback notes, file names, model reply text on the turn) and fails if it reaches
any output.

Reasons are system codes, but two of them deserve a look before a row is pasted anywhere:
- A reason that is not code-shaped (letters, digits, `_ : . -`, at most 80) is written as `other`.
- A refused or blocked turn's reason can be a slug of a model-written label (for example
  `clip_question:<stage>` or an ask's reason code). It holds no creator text, but it can
  paraphrase the request. It appears only in `attempts.csv`, never in `creators.csv`.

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

The key is opt-in. Run without `--with-key` first: the rows, codes and summary are enough to
count and sort creators. Add `--with-key` only for the run that matches rows to people, in the
same `--out-dir` (same `.salt`, so the codes are the same), and delete `key.csv` once the
matching is done. A run without the flag never writes or changes `key.csv`; if one is still in
the folder from an earlier run, it says so on stderr.

Guards: a database that is not `localhost:5432` is refused without `--allow-prod` (the prod
proxy is localhost on another port, and a host or port given in the URL's query string counts
as non-local); a folder inside a git checkout is refused; an unreachable database or a settings
error writes nothing and prints only the error's class name, never the connection string;
totals that do not add up (accounts = synthetic + staff + creators) write nothing and exit 3.

If the run stops after about ten minutes with `TimeoutError`, the Fly login has expired: the
proxy still accepts connections and then drops them. Run `fly auth login` and start again.

Keep the `.salt` file in the output folder. Codes (`K-…`, `P-…`) are a salted hash of the
account or project id, so a re-run with the same salt gives the same codes and rows already
in Linear keep pointing at the same person. Losing the salt changes every code; `key.csv`
still maps codes to accounts (if one was written), so old rows can be re-coded by hand.

## Buckets (first match wins)

| Bucket | Meaning | Affected |
|---|---|---|
| `failed_unrecovered` | a failed render or chat turn with no finished video after it in that project | yes |
| `failed_recovered` | every failure was followed by a finished video in the same project | yes |
| `refused_or_blocked` | a turn ended refused, blocked or recovery, and no finished video after it | yes |
| `finished_thumbs_down` | has a finished video and gave a thumbs down | yes |
| `finished` | has a finished video, nothing above | no |
| `project_no_video` | a project with an attempt (media, message, chat turn, or only a cancelled or draft Job), no finished video and nothing still running | yes |
| `only_in_progress` | every project without a video still has something running, e.g. a render waiting on the phone | unknown |
| `deleted_projects_only` | only deleted-project markers remain | unknown |
| `signed_in_no_attempt` | signed in on the phone or opened an empty project, nothing else | unknown |
| `no_activity` | account exists, nothing else | no |

Attempt rules are the creation-health report's (`app/services/creation_health.py`, imported,
not copied): a failure a retry cleared is its own failed attempt; cancelled and draft Jobs are
not attempts; an iPhone render waiting on the phone is in progress and a failed one carries
`Job.failure_reason`; an abandoned draft (`approval_expired`, `source_replaced`) is not a
failure; superseded, cancelled and inert turns are not attempts. The seeded test checks that
the two reports agree on render counts.

`attempts.csv` has a trailing `detail` column: for a failed chat turn, the code-shaped reason
from `turn.error.reason` (why a render was refused before any Job existed, KRI-1692), else
empty.

One event, one count. When an approved render fails, the Job fails and its chat turn fails
with the Job's code; a retry logs the failure on both. `attempts.csv` lists both records and
marks the turn `same_event_as_render = yes`; `failed`, `failure_codes`, `attempts`, "problem
attempts" and "creators with 2+ failures" skip those rows. The pairing is by project and
reason, so a turn that failed with a different code than its Job still counts as a second
failure. Staff are accounts with an active internal grant that has already started; own
accounts without a grant (personal test accounts, the App Store reviewer) are listed as
creators and must be marked by hand from `key.csv` (a `--with-key` run).

`no_video_projects` counts projects that have an attempt, no finished video and nothing
running, including projects whose render failed. `last_seen_day` is the latest record change
(sign-in, project or Job update), which background work can also move.

## What it cannot see

- Errors shown only on the phone, failed uploads, save to Photos and posting outside Kria.
  These come from what the creator said; `unknown` buckets need that.
- After 30 days, tool receipts and approvals are purged (rows say `partial_older_than_30d`);
  Jobs, turns and chat events remain.
- A Job keeps its last 20 retried failures only.
- Deleted accounts leave nothing; deleted projects leave a dated marker.

## Admin list: `GET /admin/creators` (KRI-1807)

The same rows, read live and a page at a time, behind the admin token. Use `scripts/admin.py`
so the token stays in `.env`:

```bash
python scripts/admin.py GET creators                                  # local, first 50
python scripts/admin.py GET 'creators?limit=200&bucket=failed_unrecovered'
python scripts/admin.py GET 'creators?cursor=<next_cursor>'           # next page
python scripts/admin.py GET creators/<user_id>                        # one account
python scripts/admin.py --prod GET creators                           # production
```

Production reads need Yasin's go-ahead, as for the script.

The list:
- One row per account, newest signup first. `next_cursor` continues after the last account
  read; it is empty at the end. `limit` is 1 to 200 (default 50).
- `bucket=` filters within each page, so a page can hold fewer rows than `limit`;
  `accounts_read` says how many accounts the page covered. Keep following `next_cursor`.
- Staff (an internal grant in force now) and the synthetic admin test user are left out unless
  `include_staff=true`. `totals` counts every account that still exists:
  accounts = synthetic + staff + creators.
- Rows carry ids, the support code, counts, codes and times only: no email, no name and no
  creator text. `top_codes` gives the three most frequent failure codes, and for a chat turn
  refused before any Job existed, its code-shaped reason (`turn.error.reason`).
- `definitions` in every response says what each field means.

The detail (`creators/<user_id>`) adds the account's email, name and sign-in provider, its row
from the list, the saved-library upload counts by kind, and every project (thread, legacy plan
item, a Job with no thread, or a deleted-project marker) with its stage, upload counts by kind,
message count and each attempt (status, outcome, code, reason, times, retried, recovered,
same-event). Use it for the one account in question and copy nothing personal out.

Both routes read in one `REPEATABLE READ, READ ONLY` transaction with a 15 s statement
timeout (`504 creator_list_timed_out` / `creator_detail_timed_out`). Each read is scoped to the
page's accounts and walks an index (query plans on 5,000 seeded accounts are in the KRI-1807
PR). Errors: `422 invalid_cursor`, `422 unknown_bucket`, `404 account_not_found`.

What the route cannot see is the list under "What it cannot see" above. In particular an erased
account leaves no row and is not in `totals`, and anything the creator saw only on the phone
needs what they said.

## Matching people to rows

Matching needs `key.csv`, so this is the one step that runs with `--with-key`. Match each
person from the WhatsApp groups by sign-up email, then by name plus sign-up day,
else mark them "not found". Confirm the blocker type (failed generation, AI misunderstanding,
hidden feature, would not post) from what they said; the bucket only suggests it. To read one
unclear project, open just that one, using the row's `thread_ref` from `attempts.csv` (blank
for a project that never had a chat):
`python scripts/admin.py --prod GET creation-threads/<thread_ref>/turns`. That route returns the
creator's own messages, so read it for the one project in question and copy nothing out. For a
`render` row, `ref` is the Job id (`python scripts/admin.py --prod GET jobs/<ref>/debug`). Rows by code go in the Linear document
on KRI-1800; the code to person key stays in the private sheet shared with Emir.
