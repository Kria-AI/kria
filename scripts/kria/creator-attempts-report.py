#!/usr/bin/env python3
"""Read-only list of every signed-up creator and each creation attempt (KRI-1800).

Finds the creators whose video failed, was refused or never got made, including the ones who
never reported it, so each person can be matched to a blocker and a proof before anyone is
invited back. Model cost: zero. Writes nothing to the database.

    src/apps/api/.venv/bin/python scripts/kria/creator-attempts-report.py --out-dir ~/kria-private/r
    # production, through `fly proxy 15432:5432 -a nova-db`
    # (steps: docs/runbooks/creator-attempts-report.md):
    DATABASE_URL=... src/apps/api/.venv/bin/python scripts/kria/creator-attempts-report.py \
        --out-dir ~/kria-private/kri-1800 --allow-prod

Output, all mode 600 in a folder outside any git checkout:
  creators.csv  one row per creator: salted code, bucket, counts, UTC days. No names or emails.
  attempts.csv  one row per record: code, project code, kind, format, outcome, reason code, day,
                recovered later, evidence, internal reference (job / turn / thread id), the
                project's thread id, and whether a failed chat turn is the same event as a
                failed render (those are shown but counted once).
  summary.json  totals; also printed. accounts = excluded + one bucket per creator, or exit 3.
  key.csv       only with --with-key. PRIVATE: code -> account id, email, name, sign-in,
                KRI-1808 support code. A run without the flag never writes or changes it.

Never read: chat text and payloads, thread titles, prompts, error messages and details, feedback
notes, model inputs or outputs, storage paths, media. Only statuses, codes, counts and times.

Attempt and outcome rules live in app/services/creator_attempts.py, shared with the admin
creator list (KRI-1807) and taken from the creation-health report.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import os
import secrets
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/apps/api"))

if TYPE_CHECKING:
    from app.services.creator_attempts import Creator

# The prod proxy (`fly proxy 15432:5432 -a nova-db`) is localhost too, so the port counts.
LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
LOCAL_PORTS = {None, 5432}
# The driver also takes these from the query string, where urlparse does not look.
URL_QUERY_TARGETS = {"host", "hostaddr", "port", "service"}
STATEMENT_TIMEOUT = "60s"

CREATOR_FIELDS = [
    "code", "bucket", "affected", "signup_day", "last_seen_day", "projects", "deleted_projects",
    "formats", "attempts", "failed", "failed_recovered", "refused_blocked", "no_video_projects",
    "finished_videos", "in_progress", "thumbs_down", "thumbs_up", "failure_codes",
    "chat_errors_shown", "first_attempt_day", "last_attempt_day", "evidence",
]  # fmt: skip
ATTEMPT_FIELDS = [
    "code", "project", "kind", "format", "outcome", "reason", "day", "recovered_later",
    "from_retry_log", "same_event_as_render", "evidence", "ref", "thread_ref",
]  # fmt: skip
KEY_FIELDS = [
    "code", "account_id", "email", "name", "signup_day", "auth_provider", "support_code",
]  # fmt: skip


def is_local(database_url: str) -> bool:
    parsed = urlparse(database_url)
    if URL_QUERY_TARGETS & set(parse_qs(parsed.query)):
        return False
    return (parsed.hostname or "") in LOCAL_HOSTS and parsed.port in LOCAL_PORTS


def inside_git(path: Path) -> bool:
    return any((p / ".git").exists() for p in (path, *path.parents))


def day(moment: datetime | None) -> str:
    return moment.astimezone(UTC).date().isoformat() if moment else ""


# ── reading ─────────────────────────────────────────────────────────────────


async def read_all(now: datetime) -> tuple[dict, dict[str, Creator], dict[str, list]]:
    from sqlalchemy import Integer, cast, exists, func, select, text

    from app.auth import SYNTHETIC_USER_ID
    from app.database import AsyncSessionLocal
    from app.models import (
        ContentPlan,
        CreationThread,
        CreationThreadDeletion,
        CreationThreadEvent,
        CreatorAgentTurn,
        InternalAccountGrant,
        Job,
        MobileIdentity,
        MobileSession,
        PlanItem,
        User,
        VideoFeedback,
    )
    from app.services.creation_health import RENDER_NOT_AN_ATTEMPT
    from app.services.creator_attempts import CHAT_ERROR_EVENTS, Creator

    async with AsyncSessionLocal() as db:
        # One consistent snapshot, and Postgres itself refuses any write.
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))

        total = int(await db.scalar(select(func.count()).select_from(User)))
        internal = {
            str(r)
            for r in await db.scalars(
                select(InternalAccountGrant.creator_id).where(
                    InternalAccountGrant.status == "active",
                    InternalAccountGrant.revoked_at.is_(None),
                    InternalAccountGrant.effective_at <= func.now(),
                )
            )
        }
        creators: dict[str, Creator] = {}
        excluded = {"synthetic": 0, "internal": 0}
        for r in await db.execute(
            select(User.id, User.email, User.name, User.auth_provider, User.created_at)
        ):
            uid = str(r.id)
            if r.id == SYNTHETIC_USER_ID:
                excluded["synthetic"] += 1
            elif uid in internal:
                excluded["internal"] += 1
            else:
                creators[uid] = Creator(uid, r.email, r.name or "", r.auth_provider, r.created_at)

        def seen(uid, *moments):
            if uid in creators:
                creators[uid].seen.extend(m for m in moments if m)

        for r in await db.execute(
            select(
                MobileSession.user_id,
                func.max(func.coalesce(MobileSession.last_used_at, MobileSession.created_at)),
            ).group_by(MobileSession.user_id)
        ):
            seen(str(r[0]), r[1])
        for r in await db.execute(
            select(MobileIdentity.user_id, func.max(MobileIdentity.last_seen_at)).group_by(
                MobileIdentity.user_id
            )
        ):
            seen(str(r[0]), r[1])

        threads = (
            await db.execute(
                select(
                    CreationThread.id,
                    CreationThread.creator_id,
                    CreationThread.active_plan_item_id,
                    CreationThread.active_job_id,
                    CreationThread.created_at,
                    CreationThread.updated_at,
                    CreationThread.state["edit_format"].astext,
                    cast(CreationThread.state["media_count"].astext, Integer),
                    PlanItem.edit_format,
                ).outerjoin(PlanItem, PlanItem.id == CreationThread.active_plan_item_id)
            )
        ).all()
        events = (
            await db.execute(
                select(CreationThreadEvent.thread_id, CreationThreadEvent.event_type, func.count())
                .where(CreationThreadEvent.event_type.in_(("user_message", *CHAT_ERROR_EVENTS)))
                .group_by(CreationThreadEvent.thread_id, CreationThreadEvent.event_type)
            )
        ).all()
        diagnostics = CreatorAgentTurn.plan_json["diagnostics"]
        turns = (
            await db.execute(
                select(
                    CreatorAgentTurn.id,
                    CreatorAgentTurn.thread_id,
                    CreatorAgentTurn.status,
                    CreatorAgentTurn.created_at,
                    CreatorAgentTurn.error["code"].astext,
                    diagnostics["outcome"]["kind"].astext,
                    diagnostics["outcome"]["code"].astext,
                    diagnostics["cleared_failures"],
                )
            )
        ).all()
        jobs = (
            await db.execute(
                select(
                    Job.id,
                    Job.user_id,
                    Job.status,
                    Job.created_at,
                    func.coalesce(Job.finished_at, Job.updated_at, Job.created_at),
                    Job.failure_reason,
                    Job.content_plan_item_id,
                    Job.assembly_plan["cleared_failures"],
                    PlanItem.edit_format,
                )
                .outerjoin(PlanItem, PlanItem.id == Job.content_plan_item_id)
                .where(Job.user_id != SYNTHETIC_USER_ID)
            )
        ).all()
        legacy_items = (
            await db.execute(
                select(
                    PlanItem.id, ContentPlan.user_id, PlanItem.edit_format, ContentPlan.created_at
                )
                .join(ContentPlan, ContentPlan.id == PlanItem.content_plan_id)
                .where(
                    func.jsonb_array_length(PlanItem.clip_gcs_paths) > 0,
                    # A cancelled or draft Job is not an attempt, so it does not hide the item.
                    ~exists().where(
                        Job.content_plan_item_id == PlanItem.id,
                        Job.status.notin_(RENDER_NOT_AN_ATTEMPT),
                    ),
                    ~exists().where(CreationThread.active_plan_item_id == PlanItem.id),
                )
            )
        ).all()
        feedback = (
            await db.execute(
                select(VideoFeedback.user_id, VideoFeedback.signal, func.count())
                .where(VideoFeedback.signal.in_(("up", "down")))
                .group_by(VideoFeedback.user_id, VideoFeedback.signal)
            )
        ).all()
        deletions = (
            await db.execute(
                select(
                    CreationThreadDeletion.thread_id,
                    CreationThreadDeletion.creator_id,
                    CreationThreadDeletion.created_at,
                )
            )
        ).all()
        await db.rollback()

    raw = {
        "threads": threads,
        "events": events,
        "turns": turns,
        "jobs": jobs,
        "legacy_items": legacy_items,
        "feedback": feedback,
        "deletions": deletions,
    }
    accounts = {
        "total": total,
        "excluded_synthetic": excluded["synthetic"],
        "excluded_internal": excluded["internal"],
        "creators": len(creators),
    }
    return accounts, creators, raw


# ── writing ─────────────────────────────────────────────────────────────────


def codes_for(ids: list[str], salt: str, prefix: str) -> dict[str, str]:
    for length in (6, 8, 12, 64):
        codes = {
            i: f"{prefix}-{hashlib.sha256(f'{salt}:{prefix}:{i}'.encode()).hexdigest()[:length]}"
            for i in ids
        }
        if len(set(codes.values())) == len(codes):
            return codes
    raise RuntimeError("code collision")


def build(accounts, creators, now, salt):
    from app.services.creator_attempts import (
        AFFECTED,
        BUCKETS,
        FULL_EVIDENCE_DAYS,
        PROBLEM_OUTCOMES,
        bucket,
        evidence,
        project_states,
    )

    codes = codes_for(sorted(creators), salt, "K")
    projects = codes_for(
        sorted({a.project for c in creators.values() for a in c.attempts}), salt, "P"
    )
    creator_rows, attempt_rows, key_rows = [], [], []
    buckets: Counter = Counter()
    by_kind: dict[str, Counter] = defaultdict(Counter)
    problem_attempts = 0
    repeaters = 0
    for uid in sorted(creators, key=lambda u: codes[u]):
        c = creators[uid]
        b = bucket(c)
        buckets[b] += 1
        code = codes[uid]
        records = [a for a in c.attempts if a.kind != "deleted_project"]
        # Counts never add a failed turn to the failed render it mirrors.
        live = [a for a in records if not a.same_event]
        dated = sorted(a.at for a in live if a.at)
        ev = [evidence(a.at, now) for a in live]
        failed = [a for a in live if a.outcome == "failed"]
        reasons = Counter(a.reason for a in failed)
        problem_attempts += sum(a.outcome in PROBLEM_OUTCOMES for a in live)
        repeaters += len(failed) >= 2
        creator_rows.append(
            {
                "code": code,
                "bucket": b,
                "affected": AFFECTED[b],
                "signup_day": day(c.signup),
                "last_seen_day": day(max([*c.seen, *dated], default=None)),
                "projects": len([p for p in c.projects if not p.startswith("deleted:")]),
                "deleted_projects": len(c.attempts) - len(records),
                "formats": "|".join(sorted(set(c.projects.values()) - {"unknown"})),
                "attempts": len(live),
                "failed": len(failed),
                "failed_recovered": sum(a.recovered_later for a in failed),
                "refused_blocked": sum(
                    a.outcome in ("refused", "blocked", "recovery") for a in live
                ),
                "no_video_projects": project_states(c)["no_video"],
                "finished_videos": sum(a.kind == "render" and a.outcome == "success" for a in live),
                "in_progress": sum(a.outcome == "in_progress" for a in live),
                "thumbs_down": c.thumbs["down"],
                "thumbs_up": c.thumbs["up"],
                "failure_codes": "|".join(
                    f"{r}:{n}" for r, n in sorted(reasons.items(), key=lambda x: (-x[1], x[0]))
                ),
                "chat_errors_shown": c.chat_errors,
                "first_attempt_day": day(dated[0]) if dated else "",
                "last_attempt_day": day(dated[-1]) if dated else "",
                "evidence": (
                    "partial_older_than_30d"
                    if "partial_older_than_30d" in ev
                    else "full"
                    if live
                    else "tombstone_only"
                    if c.attempts
                    else "none"
                ),
            }
        )
        for a in sorted(c.attempts, key=lambda a: (a.at or now, a.kind, a.ref)):
            by_kind[a.kind][a.outcome] += 1
            attempt_rows.append(
                {
                    "code": code,
                    "project": projects[a.project],
                    "kind": a.kind,
                    "format": a.fmt,
                    "outcome": a.outcome,
                    "reason": a.reason,
                    "day": day(a.at),
                    "recovered_later": "yes" if a.recovered_later else "no",
                    "from_retry_log": "yes" if a.from_retry_log else "no",
                    "same_event_as_render": "yes" if a.same_event else "no",
                    "evidence": "tombstone_only"
                    if a.kind == "deleted_project"
                    else evidence(a.at, now),
                    "ref": a.ref,
                    # The thread id when the project is a chat project; item-only and
                    # job-only projects have none.
                    "thread_ref": "" if ":" in a.project else a.project,
                }
            )
        key_rows.append(
            {
                "code": code,
                "account_id": uid,
                "email": c.email,
                "name": c.name,
                "signup_day": day(c.signup),
                "auth_provider": c.auth_provider,
                "support_code": hashlib.sha256(f"Kria support {uid}".encode())
                .hexdigest()[:6]
                .upper(),
            }
        )
    summary = {
        "generated_at": now.isoformat(),
        "read_only": True,
        "accounts": accounts,
        "buckets": {name: buckets[name] for name, _ in BUCKETS},
        "affected": {
            "creators": sum(n for name, n in buckets.items() if AFFECTED[name] == "yes"),
            "unknown_creators": sum(
                n for name, n in buckets.items() if AFFECTED[name] == "unknown"
            ),
            "attempts": problem_attempts,
            "creators_with_two_or_more_failures": repeaters,
        },
        "attempts": {kind: dict(sorted(c.items())) for kind, c in sorted(by_kind.items())},
        "limits": [
            "Errors shown only on the phone, failed uploads and save to Photos are not stored.",
            f"Older than {FULL_EVIDENCE_DAYS} days: tool receipts and approvals are purged; "
            "jobs, turns and chat events remain.",
            "A Job keeps at most its last 20 retried failures.",
            "A failed chat turn and a failed render are one event only when project and reason "
            "match; other pairs count as two.",
            "Deleted projects and deleted accounts leave little or nothing.",
        ],
    }
    return creator_rows, attempt_rows, key_rows, summary


def write_private(out: Path, files: dict[str, str]) -> None:
    """Write every file to a temp name, then rename them all: never a half-written list."""
    temps = []
    for name, body in files.items():
        tmp = out / f".{name}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", newline="") as f:
            f.write(body)
        os.chmod(tmp, 0o600)
        temps.append((tmp, out / name))
    for tmp, final in temps:
        os.replace(tmp, final)


def to_csv(fields: list[str], rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def salt_for(out: Path) -> str:
    path = out / ".salt"
    if path.exists():
        return path.read_text().strip()
    value = secrets.token_hex(16)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    return value


def render(summary: dict) -> str:
    from app.services.creator_attempts import AFFECTED

    a = summary["accounts"]
    lines = [
        "Creator attempts (read-only)",
        f"accounts {a['total']} = {a['excluded_synthetic']} synthetic + "
        f"{a['excluded_internal']} staff + {a['creators']} creators",
        "",
        "creators by bucket (affected?)",
    ]
    lines += [f"  {n:>5}  {name} ({AFFECTED[name]})" for name, n in summary["buckets"].items()]
    f = summary["affected"]
    lines += [
        "",
        f"affected creators {f['creators']}, unknown {f['unknown_creators']}, "
        f"problem attempts {f['attempts']}, creators with 2+ failures "
        f"{f['creators_with_two_or_more_failures']}",
        f"attempts by kind and outcome: {json.dumps(summary['attempts'])}",
        "",
        "limits:",
        *(f"  - {line}" for line in summary["limits"]),
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir", required=True, type=Path, help="private folder outside any git checkout"
    )
    parser.add_argument(
        "--allow-prod", action="store_true", help="allow a non-local database (read-only)"
    )
    parser.add_argument(
        "--with-key",
        action="store_true",
        help="also write key.csv (account id, email, name per code); off by default",
    )
    args = parser.parse_args()
    try:
        from app.config import settings
    except Exception as exc:  # noqa: BLE001 - a settings error can quote the database URL
        print(f"Could not load settings ({type(exc).__name__}). Nothing written.", file=sys.stderr)
        return 1
    if not is_local(settings.database_url) and not args.allow_prod:
        print(
            "Refusing a non-local database (or the prod proxy port). "
            "Re-run with --allow-prod (read-only).",
            file=sys.stderr,
        )
        return 2
    out = args.out_dir.expanduser().resolve()
    if inside_git(out):
        print(
            "Refusing to write inside a git checkout: the files hold creator records. "
            "Pick a private folder.",
            file=sys.stderr,
        )
        return 2

    now = datetime.now(UTC)
    try:
        accounts, creators, raw = asyncio.run(read_all(now))
    except Exception as exc:  # noqa: BLE001 - never echo a connection string
        print(
            f"Could not read the database ({type(exc).__name__}). Nothing written.", file=sys.stderr
        )
        return 1
    from app.services.creator_attempts import classify

    classify(creators, raw)
    # A guard for later edits (a join that drops accounts): checked before anything is created.
    if (
        accounts["total"]
        != (accounts["excluded_synthetic"] + accounts["excluded_internal"] + accounts["creators"])
        or len(creators) != accounts["creators"]
    ):
        print("Totals do not add up; nothing written.", file=sys.stderr)
        return 3

    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    creator_rows, attempt_rows, key_rows, summary = build(accounts, creators, now, salt_for(out))
    files = {
        "creators.csv": to_csv(CREATOR_FIELDS, creator_rows),
        "attempts.csv": to_csv(ATTEMPT_FIELDS, attempt_rows),
        "summary.json": json.dumps(summary, indent=2),
    }
    if args.with_key:
        files["key.csv"] = to_csv(KEY_FIELDS, key_rows)
    write_private(out, files)
    print(render(summary))
    if args.with_key:
        print(f"\nWrote creators.csv, attempts.csv, key.csv (private), summary.json to {out}")
    else:
        print(f"\nWrote creators.csv, attempts.csv, summary.json to {out}")
        print("No key.csv written; add --with-key only when rows must be matched to people.")
        if (out / "key.csv").exists():
            print(
                f"Note: an earlier run's key.csv is still in {out}. "
                "Delete it when it is no longer needed.",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
