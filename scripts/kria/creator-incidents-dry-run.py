#!/usr/bin/env python3
"""Rollback-only simulation of the KRI-1809 incident refresh (T6: before the switch goes on).

Runs the real `refresh()` on the database's real rows, batch after batch until caught up, reads
the groups the admin list would show, prints them as JSON, then rolls everything back: no
incident row, no cursor, nothing is saved. It writes inside its one transaction, so it is a
rollback-only simulation, not a read-only operation. Model cost: zero. It opens one database
connection (application_name `kria-creator-incidents-dry-run`) and nothing else: no Celery task,
no Redis, no storage, no HTTP. The switch is forced on inside this process for the run only and
put back afterwards, even when the run fails.

    src/apps/api/.venv/bin/python scripts/kria/creator-incidents-dry-run.py

A production run needs its own clearance after review (Tadic, 2026-12-23), as does wiring it to
CI or a schedule, exporting its output or changing the switch. The steps for that run are in
docs/runbooks/creator-attempts-report.md; without `--allow-prod` a non-local database (or the
prod proxy port) is refused.

It refuses to start when the real refresh could run or already has: the switch on in its own
environment (it cannot see the deployed switch: that is a Fly secret, see the runbook), the
refresh's advisory lock held elsewhere, a cursor row, or any incident row. The whole run is one
transaction under that same lock, with statement, lock and idle timeouts, so the real task (if
switched on meanwhile) finds the lock taken and skips its turn.

`--max-seconds` is a hard deadline for the whole run, enforced inside a batch, not only between
batches: past it no further statement runs, and before each statement the statement and idle
timeouts are lowered to the time left, so Postgres itself cuts a statement or a pause that
would outlast it. Then everything is rolled back and the connection closed; no report. A batch
that could not store every row (`errors`, e.g. a timeout the refresh caught inside its per-row
savepoint) or did not complete also ends the run with no report. Out-of-range limits are refused.

Output: kinds, stages, codes, counts, UTC days, per-batch runtime against the task's 240 s soft
limit, and the weak-pair share. Never chat text, titles, file names, error messages or ids.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/apps/api"))

# The same local-only rule as creator-attempts-report.py: the prod proxy is localhost too.
LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
LOCAL_PORTS = {None, 5432}
URL_QUERY_TARGETS = {"host", "hostaddr", "port", "service"}

APPLICATION_NAME = "kria-creator-incidents-dry-run"
STATEMENT_TIMEOUT = "60s"
LOCK_TIMEOUT = "5s"
IDLE_TIMEOUT = "60s"
SOFT_LIMIT_SECONDS = 240  # the refresh task's soft_time_limit
MAX_RUNS_CAP = 1000  # batches of up to 500 turns and 500 Jobs each
MAX_SECONDS_CAP = 1800  # the transaction holds the refresh lock for at most this long
DEADLINE_MARGIN_MS = 50  # "past the deadline" includes the last 50 ms
DEADLINE_SLACK_MS = 500  # a statement or pause ends at most this long after the deadline
GROUP_FIELDS = (
    "kind", "stage", "code", "creators", "attempts", "open", "recovered", "repeated",
    "related_ticket", "evidence",
)  # fmt: skip


class Refused(Exception):
    """A reason not to run; nothing was written."""


class BatchFailed(Exception):
    """A batch did not finish clean; everything was rolled back and no report is given."""


class DeadlineExceeded(BaseException):
    """The run reached --max-seconds; everything was rolled back and no report is given.

    A BaseException, so refresh()'s per-row `except Exception` cannot swallow it and carry on.
    """


def check_limits(max_runs: object, max_seconds: object) -> None:
    if isinstance(max_runs, bool) or not isinstance(max_runs, int):
        raise Refused(f"--max-runs must be a whole number from 1 to {MAX_RUNS_CAP}")
    if not 1 <= max_runs <= MAX_RUNS_CAP:
        raise Refused(f"--max-runs must be a whole number from 1 to {MAX_RUNS_CAP}")
    if isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)):
        raise Refused(f"--max-seconds must be above 0 and at most {MAX_SECONDS_CAP}")
    if not math.isfinite(max_seconds) or not 0 < max_seconds <= MAX_SECONDS_CAP:
        raise Refused(f"--max-seconds must be above 0 and at most {MAX_SECONDS_CAP}")


class Deadline:
    """One hard end for the whole run, held on the run's own connection.

    Before each statement: past the end, it raises DeadlineExceeded and the statement never
    runs. Otherwise, once the statement/idle timeout in force would reach more than
    DEADLINE_SLACK_MS past the end, both are lowered to the time left (SET LOCAL via
    set_config), so Postgres itself cuts a statement that is already running, or a pause
    between statements, by then. Nothing opens a second connection (cancelling the asyncio task
    would: asyncpg sends its cancel request on a new one).
    """

    def __init__(self, seconds: float) -> None:
        self.ends_at = time.monotonic() + seconds
        self.configured_ms: int | None = None  # lower of the statement/idle timeouts, once read
        self.timeout_ms: int | None = None  # the highest it can be in force right now
        self.armed = False

    def start_lowering(self, configured_ms: int) -> None:
        self.configured_ms = self.timeout_ms = configured_ms

    def left_ms(self) -> int:
        return int((self.ends_at - time.monotonic()) * 1000)

    def passed(self) -> bool:
        return self.left_ms() <= DEADLINE_MARGIN_MS

    def before_statement(self, conn, cursor, statement, parameters, context, executemany):
        if not self.armed:
            return statement, parameters
        left = self.left_ms()
        if left <= DEADLINE_MARGIN_MS:
            raise DeadlineExceeded
        if self.timeout_ms is None:
            return statement, parameters
        if statement.lstrip()[:8].upper() == "ROLLBACK":
            # A savepoint rollback may run in an aborted transaction, where nothing else can,
            # and it undoes a SET LOCAL made inside that savepoint: lower again after it.
            self.timeout_ms = self.configured_ms
        elif self.timeout_ms - left > DEADLINE_SLACK_MS:
            # The driver's own cursor: no SQLAlchemy event, so this hook is not re-entered.
            cursor.execute(
                f"SELECT set_config('statement_timeout', '{left}', true),"
                f" set_config('idle_in_transaction_session_timeout', '{left}', true)"
            )
            self.timeout_ms = left
        return statement, parameters


def is_local(database_url: str) -> bool:
    parsed = urlparse(database_url)
    if URL_QUERY_TARGETS & set(parse_qs(parsed.query)):
        return False
    return (parsed.hostname or "") in LOCAL_HOSTS and parsed.port in LOCAL_PORTS


def shown_group(group: dict[str, Any]) -> dict[str, Any]:
    out = {name: group[name] for name in GROUP_FIELDS}
    out["first_seen_day"] = group["first_seen"].date().isoformat()
    out["last_seen_day"] = group["last_seen"].date().isoformat()
    return out


async def dry_run(*, max_runs: int, max_seconds: float) -> dict[str, Any]:
    check_limits(max_runs, max_seconds)
    deadline = Deadline(max_seconds)

    from sqlalchemy import event, func, select, text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.config import settings
    from app.models import CreatorIncident, CreatorIncidentCursor
    from app.services import creator_incidents as ci

    engine = create_async_engine(
        settings.asyncpg_database_url,
        poolclass=NullPool,
        connect_args={
            "server_settings": {"application_name": APPLICATION_NAME},
            "timeout": max_seconds,  # asyncpg's connect timeout
        },
    )
    switch_was = settings.creator_incidents_refresh_enabled
    try:
        async with engine.connect() as conn:
            event.listen(conn.sync_connection, "before_cursor_execute", deadline.before_statement)
            deadline.armed = True
            outer = await conn.begin()
            try:
                for name, value in (
                    ("statement_timeout", STATEMENT_TIMEOUT),
                    ("lock_timeout", LOCK_TIMEOUT),
                    ("idle_in_transaction_session_timeout", IDLE_TIMEOUT),
                ):
                    await conn.execute(text(f"SET LOCAL {name} = '{value}'"))
                guards = {
                    name: await conn.scalar(text(f"SHOW {name}"))
                    for name in (
                        "statement_timeout",
                        "lock_timeout",
                        "idle_in_transaction_session_timeout",
                    )
                }
                deadline.start_lowering(
                    await conn.scalar(
                        text(
                            "SELECT min(setting::int) FROM pg_settings WHERE name IN"
                            " ('statement_timeout', 'idle_in_transaction_session_timeout')"
                        )
                    )
                )
                # The real task's lock, held until the rollback below.
                if not await conn.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": ci.LOCK_ID}
                ):
                    raise Refused("the refresh's advisory lock is held elsewhere; try later")
                if await conn.scalar(select(func.count()).select_from(CreatorIncidentCursor)):
                    raise Refused("the refresh has already run here (its cursor exists)")
                if await conn.scalar(select(func.count()).select_from(CreatorIncident)):
                    raise Refused("creator_incidents already has rows")

                # Every commit inside the refresh releases a savepoint of this transaction.
                db = AsyncSession(
                    bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
                )
                settings.creator_incidents_refresh_enabled = True
                runs: list[dict[str, Any]] = []
                stopped = None
                while True:
                    begun = time.monotonic()
                    summary = await ci.refresh(db)
                    runs.append({**summary, "seconds": round(time.monotonic() - begun, 3)})
                    if summary.get("status") != "complete":
                        raise BatchFailed(f"batch {len(runs)} did not complete")
                    if summary.get("errors"):
                        raise BatchFailed(
                            f"batch {len(runs)} could not store {int(summary['errors'])} row(s)"
                        )
                    if summary.get("caught_up"):
                        break
                    if len(runs) >= max_runs:
                        stopped = "max_runs"
                        break

                now = await db.scalar(select(func.now()))
                rows, truncated = await ci.window_rows(
                    db, now - timedelta(days=ci.RETENTION_DAYS), kind=None, include_staff=False
                )
                paired, weak = ci.pair_same_events(rows)
                grouped = ci.group_incidents(rows)
                kinds: dict[str, int] = {}
                for r in rows:
                    kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
                groups = [shown_group(g) for g in grouped["groups"]]
                seen_once = [shown_group(g) for g in grouped["seen_once"]]
                await db.close()
            finally:
                deadline.armed = False
                await outer.rollback()
    except Exception:
        # A connect or statement Postgres cut at the deadline, or the connection it dropped at
        # the deadline (then the rollback above fails too: Postgres already rolled back).
        if deadline.passed():
            raise DeadlineExceeded from None
        raise
    finally:
        settings.creator_incidents_refresh_enabled = switch_was
        await engine.dispose()

    return {
        "dry_run": True,
        "saved": False,
        "guards": guards,
        "runs": runs,
        "caught_up": bool(runs and runs[-1].get("caught_up")),
        "stopped": stopped,
        "slowest_run_seconds": max(r["seconds"] for r in runs),
        "soft_limit_seconds": SOFT_LIMIT_SECONDS,
        "incidents": {"total": len(rows), "by_kind": kinds, "truncated": truncated},
        "pairs": {
            "total": len(paired),
            "weak": weak,
            "weak_share": round(weak / len(paired), 3) if paired else None,
        },
        "unmapped_groups": sum(1 for g in [*groups, *seen_once] if g["related_ticket"] is None),
        "groups": groups,
        "seen_once": seen_once,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--allow-prod", action="store_true", help="allow a non-local database (rolled back)"
    )
    parser.add_argument(
        "--max-runs",
        type=int,
        default=100,
        help=f"most batches (default 100, at most {MAX_RUNS_CAP})",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=600,
        help=f"hard deadline for the whole run in seconds (default 600, at most {MAX_SECONDS_CAP})",
    )
    args = parser.parse_args()
    try:
        from app.config import settings
    except Exception as exc:  # noqa: BLE001 - a settings error can quote the database URL
        print(f"Could not load settings ({type(exc).__name__}). Nothing run.", file=sys.stderr)
        return 1
    if not is_local(settings.database_url) and not args.allow_prod:
        print(
            "Refusing a non-local database (or the prod proxy port). "
            "Re-run with --allow-prod (everything is rolled back).",
            file=sys.stderr,
        )
        return 2
    if settings.creator_incidents_refresh_enabled:
        print(
            "Refusing: CREATOR_INCIDENTS_REFRESH_ENABLED is on in this environment, so the real "
            "refresh may run. A dry run only makes sense before the switch. (This checks only "
            "this process's environment, not the deployed Fly secret.)",
            file=sys.stderr,
        )
        return 2
    try:
        report = asyncio.run(dry_run(max_runs=args.max_runs, max_seconds=args.max_seconds))
    except Refused as reason:
        print(f"Refusing: {reason}. Nothing written.", file=sys.stderr)
        return 2
    except DeadlineExceeded:
        print(
            f"Stopped at the {args.max_seconds:g} s deadline. Rolled back; nothing written; "
            "no report.",
            file=sys.stderr,
        )
        return 1
    except BatchFailed as reason:
        print(
            f"Dry run failed: {reason}. Rolled back; nothing written; no report.", file=sys.stderr
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - never echo a connection string
        print(
            f"Dry run failed ({type(exc).__name__}). Rolled back; nothing written.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
