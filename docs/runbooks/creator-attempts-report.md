# Creator attempts report (KRI-1800) and admin creator list (KRI-1807)

`scripts/kria/creator-attempts-report.py` lists every signed-up creator and each creation attempt
from stored records, read-only. It finds people whose video failed, was refused or never got
made, including those who never reported it, so each person can be matched to a blocker and
the proof needed before they are invited back (project "Win back blocked creators").
The same counts are also served live by `GET /admin/creators` (KRI-1807, below); KRI-1809
(automatic flags, [below](#repeat-failures-grouped-kri-1809)) builds on both. The script stays
for the matching run, which needs `key.csv`, and for a one-off export of every row.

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

## Repeat failures, grouped (KRI-1809)

The report above is a one-off export. `creator_incidents` keeps the same signals up to date and
groups them, so a failure that hits several creators shows up once, by stage and code.

```
 creator_agent_turns ─┐                                 creator_incidents (ids, kind, stage,
 jobs (+ retry logs) ─┼─ refresh every 10 min ────────▶  code, project, times, evidence)
 agent executions ────┘  maintenance queue, 240 s cap         │
                         advisory lock, cursor                ▼  grouped when read
                                                  GET /admin/creators/incidents
                                                  GET /admin/creators/incidents/{stage}/{code}
```

- **Flag:** `CREATOR_INCIDENTS_REFRESH_ENABLED` (default `false`). Off, the task returns at once
  and the table stays as it was; the routes still read it. Apply: fly secret + restart api and
  worker. Kill switch is the same flag set to `false`.
- **What it stores:** one row per failure occurrence. Kinds: `refusal`, `terminal_failure`,
  `stalled` and `contradiction`. Stage is `chat`, `dispatch` or `render`; the code is the
  stored system code, scrubbed like the report's (`other` when not code-shaped). Never chat text,
  error messages, file names or payloads. A test plants a marker in every free-text field and
  fails if it reaches the table, the cursor's summary or a response.
- **Not stored, only counted** (`set_aside`): drafts waiting for approval, cancellations
  (including the phone's Stop and pause), work still running, and a phone render that went quiet
  (`missing_evidence`: the server cannot tell whether it failed). No row is made from an absence.
- **One failure, one row.** Each source row has a stable occurrence key, so re-runs and retries
  never count a failure twice: a turn's failure keys on its `completed_at` (its retry log entry
  carries the same time); a Job's failure keys on its place in the retry log (the log is stamped
  with the retry time, not the failure time); a refusal keys once per turn. When a chat turn
  fails because its render failed, the pair is counted once: exact link through the agent
  execution's target Job first, else by project and code (`weak_pairs` counts those).
- **Contradictions:** the stored `draft_applied` reply of each chat turn the refresh reads is
  checked with `reply_consistency.contradictions` (against the brief version its receipts were
  bound to): `draft_self:<capability>`, `wrong_capability:<capability>`. One more shape,
  `couldnt_over_change` (KRI-1783): every ask "couldn't", the lead is the server's own
  "I couldn't do that." (any reply language), and the same draft listed other changes. Only the
  code is stored; the reply, reasons and heads-up text are read and dropped.
- **Recovered:** a finished video later in the same project marks the project's open incidents
  recovered (`recovered_by = job:<id>`). They stay in the table and in `recovered` counts.
- **Unresolved** (the default list) needs an incident that has not recovered. A refusal group is
  listed only when it repeats; otherwise it appears under `seen_once`. Two ways to repeat:
  - **one creator twice within 7 days:** the 7 days apply only here, to one creator's own
    attempts;
  - **two or more creators:** anywhere in the report window (`days`, 30 by default and at
    most), with no 7-day limit between them.
- **Repeated or one-off:** every group carries `repeated` (the same rule). One-off groups stay
  visible but apart: a one-off failure is listed in `groups` after every repeated group, a
  one-off refusal under `seen_once`. One attempt read twice (a second run, the overlap, a
  rewound cursor) is still one attempt, so it never turns a one-off into a repeat.
- **Staff** (an active internal grant) are left out unless `include_staff=true`; the synthetic
  account is never read.
- **Retention:** 30 days, like the other purged records: a failure older than that is forgotten
  even if it was never fixed. `days` is capped at 30. Account erasure deletes the account's rows
  (foreign key cascade).
- **Evidence:** `partial` on incidents older than 30 days at the time they were read (tool
  receipts and approvals are purged by then).

### Read it

```bash
python scripts/admin.py --prod GET "creators/incidents?days=30"
python scripts/admin.py --prod GET "creators/incidents/render/render_oom?kind=terminal_failure"
```

Read `freshness` first, before any number: a refresh that keeps failing pages no one and leaves
an old list that looks current. `enabled: false`, a `last_run_at` older than 30 minutes or
`caught_up: false` means the table is behind: say so before quoting any number. `truncated`
means the window had more than 50,000 incidents; narrow `days` or `kind`. `related_ticket` comes
from `app/services/creator_incident_tickets.py`: whoever fixes a blocker adds its code there in
the same PR. `unmapped_groups` counts groups with no ticket yet. The detail route lists creators
by support code (the same `Kria support` code the app shows), never name or email; to reach a
person, go through the support code in the app.

### First run

The first run starts 30 days back. Each run reads up to 500 turns and 500 Jobs, oldest change
first, and the next run picks up where it stopped, so a backlog takes several runs (`caught_up`
turns true when a run reads less than a full batch). Before turning it on in
production: the dry run below, then check the first groups against the KRI-1800 report's
codes. Turning the switch on is a separate go-ahead.

### Dry run before the switch (T6)

`scripts/kria/creator-incidents-dry-run.py` is a rollback-only simulation, not a read-only
operation: it runs the real refresh, batch after batch until caught up, inside one transaction,
reads the groups the list would show, prints them as JSON and rolls everything back, on success
and on any error. No incident row and no cursor is saved. It opens one database connection
(`application_name` `kria-creator-incidents-dry-run`) and talks to nothing else: no Celery task,
no Redis, no storage, no HTTP. The switch is forced on inside the script's own process for the
run only and put back afterwards. `tests/integration/test_creator_incidents_dry_run_cli.py`
proves each of these on a local Postgres (D1–D17), with a deliberately broken script for each.

It refuses (exit 2, nothing written) when the real refresh could run or already has: the switch
on in its own environment, the refresh's advisory lock held elsewhere, a cursor row (the real
task has run once), or any incident row. It holds that same lock for the whole run, so a real
task switched on meanwhile skips its turn. In its transaction, the statement and idle timeouts
are 1 minute and the lock timeout is 5 seconds: a slow statement or a lock wait ends the run
(rolled back) instead of holding the database.

**Its switch check is not the deployed switch.** It reads `CREATOR_INCIDENTS_REFRESH_ENABLED`
only from the environment of the shell it runs in. The deployed switch is a Fly secret on the
`light` machines (they run the `maintenance` queue and Beat); the script cannot see it. Before a
production run, check it there (step 1 below). In the database, a cursor row is the sign the
real task has already run, and the script refuses then.

`--max-seconds` (default 600, at most 1800) is a hard deadline for the whole run, held inside a
batch as well as between batches. Past it no further statement runs; before each statement the
statement and idle timeouts are lowered to the time left, so Postgres itself cuts a statement or
a pause that would outlast it (at most half a second late). The run is then rolled back, the
connection closed and the refresh lock released: exit 1 and no report. A batch that could not
store every row (`errors`, such as a timeout the refresh caught inside its per-row savepoint) or
did not complete also ends the run with exit 1 and no report: never a caught-up report built on
missing rows. `--max-runs` (default 100, at most 1000) stops after that many batches with
`stopped: "max_runs"` and `caught_up: false`, meaning the groups cover only part of the window.
A limit out of range (zero, negative, not a number) is refused before connecting.

The output is aggregate only: kinds, stages, codes, counts, UTC days, per-batch runtimes and the
weak-pair share. Never a creator id or support code, chat text, a file name, a failure message
or a payload; a stored reason that is not a code shows as `other`.

**Production needs its own clearance after review** (Tadic, 2026-12-23): running it against
production, wiring it to CI or a schedule, exporting live data and changing the switch are each
separate approvals. Once cleared:

1. Check the deployed switch is off on every machine that could run the refresh:
   `fly secrets list -a nova-video` shows whether `CREATOR_INCIDENTS_REFRESH_ENABLED` is set at
   all (not set means off). If it is set, list the `light` machines (they run the `maintenance`
   queue and Beat) with `fly machines list -a nova-video`, and read it on each one, not just
   one:
   `fly ssh console -a nova-video --machine <light-machine-id> -C 'printenv CREATOR_INCIDENTS_REFRESH_ENABLED'`.
   On anywhere, or unclear: stop here.
2. Check no deploy is running (`fly status --app nova-video`): the run is one transaction and
   holds read locks on turns and Jobs until it ends, which would make a migration wait. Until
   the run ends, start no deploy and change no secret or switch.
3. `fly proxy 15432:5432 -a nova-db` in its own terminal.
4. From the repo root, with `DATABASE_URL` pointing at `localhost:15432`:
   `src/apps/api/.venv/bin/python scripts/kria/creator-incidents-dry-run.py --allow-prod`.
   Without `--allow-prod` it refuses a non-local database or the proxy port.

Read: `runs[].seconds` and `slowest_run_seconds` against the task's 240 s soft limit (one batch
is one real run); `pairs.weak_share`, the share of chat-turn and render failures matched only
by project and code (high means softer counts); `groups` and `seen_once` against the KRI-1800
report's codes; `unmapped_groups` for codes with no ticket yet.

### What it cannot see

The same gaps as the report: errors shown only on the phone, failed uploads and anything a
creator never sent. A Job keeps its last 20 retried failures; past that, later failures of that
one Job are undercounted, never double counted. So a low count on a very noisy Job does not mean
it was fixed: open the Job's retry log before closing anything.
