"""Repeat failures, flagged automatically and grouped by stage + stable code (KRI-1809).

A timer-driven refresh reads the records Kria already keeps (chat turns, render Jobs and the
retried-failure logs on both) and stores one row per failure occurrence in `creator_incidents`.
Groups are computed when they are read. The table holds ids, kinds, stages, codes and times only:
never chat text, error messages, file names or payloads.

Four kinds are stored: `refusal`, `terminal_failure`, `stalled` and (PR 2) `contradiction`. Four
states are deliberately not incidents and are only counted, so the reader sees they were looked at
and set aside: a draft waiting for approval (or expired undecided), a cancellation (including the
phone's Stop, a pause), work still running, and missing evidence (a phone that went quiet: the
server cannot tell whether it failed). No row is ever made from an absence.

Occurrence keys (unique per source row) make a refresh idempotent, including across a retry that
moves a failure from the row's current state into its retried-failure log:

- a turn's failure is `failed@<completed_at>`: `record_cleared_turn_failure` stamps the log entry
  with that same time, so the current copy and the logged copy are one key;
- a Job's failure is `failure#<n>`, its place in line: `record_cleared_failure` stamps the RETRY
  time, not the failure time, so no time can match the two copies. The current failure is the
  next entry the log will get (`len(log) + 1`). A stall on a running Job takes the same slot, so
  the stall and the failure the reaper later writes are one incident. Past the log's 20-entry cap
  the numbering slides and later failures of that one Job collide with earlier keys: an
  undercount, never a double count;
- a refusal is `refusal`: a turn's outcome is stamped once and never replaced.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import cast, delete, func, literal, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SYNTHETIC_USER_ID
from app.config import settings
from app.kria.turn_outcome import (
    ABANDONED_DRAFT_CODES,
    EDITOR_COPILOT_PREFIX,
    EDITOR_TARGET_PREFIX,
)
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreativeBriefVersion,
    CreatorAgentExecution,
    CreatorAgentTurn,
    CreatorIncident,
    CreatorIncidentCursor,
    InternalAccountGrant,
    Job,
)
from app.services.cleared_failures import CLEARED_FAILURES_FIELD, UNKNOWN_TURN_FAILURE

# One definition of "failed" for the report, the creator list (KRI-1807) and these flags.
from app.services.creation_health import (
    NOT_AN_ATTEMPT_OUTCOMES,
    RENDER_DEVICE_STATUS,
    RENDER_FAILED,
    RENDER_NOT_AN_ATTEMPT,
    RENDER_SUCCESS,
    TURN_DELIVERED,
    TURN_FAILED,
    TURN_IN_PROGRESS,
    TURN_NOT_AN_ATTEMPT,
)
from app.services.creator_attempts import FULL_EVIDENCE_DAYS, code_only, parse_at
from app.services.device_render import DEVICE_RENDER_FIELD, PAUSED_FIELD
from app.services.job_status import JOB_REAPER_NON_TERMINAL_STATUSES, JobStatus

KINDS = ("refusal", "terminal_failure", "stalled", "contradiction")
SET_ASIDE = ("waiting_for_approval", "cancelled", "active", "missing_evidence")
REFUSAL_KINDS = ("refused", "blocked", "recovery")

# A running render with no worker heartbeat for this long has stalled (D8).
HEARTBEAT_STALL = timedelta(minutes=30)
# A phone render with no reason and no update for this long: the server cannot tell (D7).
PHONE_QUIET = timedelta(minutes=30)
# A refusal is a pattern when one creator hits it twice in this window, or two creators do (D5).
REPEAT_WINDOW = timedelta(days=7)

TURN_STALL_CODES = frozenset({"runtime_turn_claims_exhausted"})
JOB_STALL_CODES = frozenset({"device_render_stale", "no_heartbeat"})
NO_HEARTBEAT = "no_heartbeat"
DISPATCH_CODE_PREFIX = "render_dispatch"


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class Occurrence:
    kind: str
    stage: str
    code: str
    occurrence_key: str
    occurred_at: datetime


@dataclass(frozen=True)
class Detection:
    occurrences: list[Occurrence] = field(default_factory=list)
    set_aside: str | None = None


# ── turns ───────────────────────────────────────────────────────────────────


def _turn_failure(error_code: str, reason: str, at: datetime) -> Occurrence:
    stage = "dispatch" if error_code.startswith(DISPATCH_CODE_PREFIX) else "chat"
    kind = "stalled" if error_code in TURN_STALL_CODES else "terminal_failure"
    return Occurrence(kind, stage, reason or error_code, f"failed@{_stamp(at)}", at)


def detect_turn(row: Mapping[str, Any]) -> Detection:
    """One runtime-v2 chat turn (plain columns, see `refresh`) → its incidents or a set-aside."""
    occurrences: list[Occurrence] = []
    for entry in row.get("cleared") or []:
        at = parse_at(entry.get("at")) if isinstance(entry, Mapping) else None
        if at is None:
            continue
        code = code_only(entry.get("reason")) or UNKNOWN_TURN_FAILURE
        detail = code_only(entry.get("detail")) if code.startswith(DISPATCH_CODE_PREFIX) else ""
        occurrences.append(_turn_failure(code, detail or "", at))

    status = row["status"]
    set_aside: str | None = None
    error_code = code_only(row.get("error_code")) or UNKNOWN_TURN_FAILURE
    if status in TURN_NOT_AN_ATTEMPT:
        set_aside = "cancelled" if status == "cancelled" else None
    elif row.get("outcome_kind") in NOT_AN_ATTEMPT_OUTCOMES:
        pass
    elif status in TURN_IN_PROGRESS:
        set_aside = "active"
    elif status == TURN_FAILED and error_code in ABANDONED_DRAFT_CODES:
        set_aside = "waiting_for_approval"
    elif status == TURN_FAILED:
        at = row.get("completed_at") or row.get("updated_at") or row["created_at"]
        reason = ""
        if error_code.startswith(DISPATCH_CODE_PREFIX):
            reason = code_only(row.get("error_reason")) or code_only(row.get("error_outcome"))
        occurrences.append(_turn_failure(error_code, reason, at))
    elif status in TURN_DELIVERED and row.get("outcome_code"):
        if row.get("outcome_kind") in REFUSAL_KINDS or not row.get("outcome_kind"):
            at = row.get("completed_at") or row.get("updated_at") or row["created_at"]
            occurrences.append(
                Occurrence("refusal", "chat", code_only(row["outcome_code"]), "refusal", at)
            )
    elif status == "awaiting_approval":
        set_aside = "waiting_for_approval"
    return Detection(_unique(occurrences), set_aside)


# ── render Jobs ─────────────────────────────────────────────────────────────


def _job_failure(code: str, n: int, at: datetime, on_phone: bool) -> Occurrence:
    kind = "stalled" if code in JOB_STALL_CODES else "terminal_failure"
    stage = "phone_render" if on_phone else "render"
    return Occurrence(kind, stage, code, f"failure#{n}", at)


def detect_job(row: Mapping[str, Any], now: datetime) -> Detection:
    """One render Job → its incidents (retried ones first) or a set-aside label."""
    on_phone = bool(row.get("on_phone")) or row["status"] == RENDER_DEVICE_STATUS
    log = [e for e in row.get("cleared") or [] if isinstance(e, Mapping)]
    occurrences: list[Occurrence] = []
    unreadable = False
    for n, entry in enumerate(log, start=1):
        at = parse_at(entry.get("at"))
        if at is None:
            unreadable = True
            continue
        code = code_only(entry.get("reason")) or "no_reason"
        occurrences.append(_job_failure(code, n, at, on_phone))

    status = row["status"]
    reason = code_only(row.get("failure_reason"))
    nxt = len(log) + 1
    settled = row.get("finished_at") or row.get("updated_at") or row["created_at"]
    set_aside: str | None = None
    if status == JobStatus.CANCELLED.value:
        set_aside = "cancelled"
    elif status in RENDER_NOT_AN_ATTEMPT or status in RENDER_SUCCESS:
        pass
    elif status in RENDER_FAILED:
        occurrences.append(_job_failure(reason or f"no_reason_{status}", nxt, settled, on_phone))
    elif status == RENDER_DEVICE_STATUS and reason:
        occurrences.append(_job_failure(reason, nxt, row.get("updated_at") or settled, True))
    elif status == RENDER_DEVICE_STATUS:
        if row.get("paused"):
            set_aside = "cancelled"
        elif now - (row.get("updated_at") or row["created_at"]) > PHONE_QUIET:
            set_aside = "missing_evidence"
        else:
            set_aside = "active"
    elif status in JOB_REAPER_NON_TERMINAL_STATUSES:
        beat = row.get("worker_heartbeat_at") or row.get("started_at") or row["created_at"]
        if now - beat > HEARTBEAT_STALL:
            occurrences.append(_job_failure(NO_HEARTBEAT, nxt, beat, on_phone))
        else:
            set_aside = "active"
    else:
        set_aside = "active"
    if set_aside is None and unreadable and not occurrences:
        set_aside = "missing_evidence"
    return Detection(_unique(occurrences), set_aside)


def job_success_at(row: Mapping[str, Any]) -> datetime | None:
    """When a Job delivered its video, for the recovery pass; None if it did not."""
    if row["status"] not in RENDER_SUCCESS:
        return None
    return row.get("finished_at") or row.get("updated_at") or row["created_at"]


def _unique(occurrences: Iterable[Occurrence]) -> list[Occurrence]:
    seen: dict[str, Occurrence] = {}
    for occ in occurrences:
        seen.setdefault(occ.occurrence_key, occ)
    return list(seen.values())


# ── grouping (read time) ────────────────────────────────────────────────────


def group_code(code: str) -> str:
    """The group a code falls under: the editor families' slugs come from model labels."""
    if code.startswith(EDITOR_TARGET_PREFIX):
        return f"{EDITOR_TARGET_PREFIX}*"
    if code.startswith(EDITOR_COPILOT_PREFIX):
        return f"{EDITOR_COPILOT_PREFIX}*"
    return code


def pair_same_events(rows: list[Mapping[str, Any]]) -> tuple[set[Any], int]:
    """Failed turn incidents that are their render's failure: by link first, then by reason.

    A turn whose execution named a Job pairs with one of that Job's failures (exact). Others
    pair like the report does, by project + code (weak: tool runs are purged after 30 days, so
    older turns have no link). Each render failure pairs with at most one turn.
    """
    renders = [
        r
        for r in rows
        if r["source_kind"] == "job" and r["kind"] in ("terminal_failure", "stalled")
    ]
    by_job: dict[Any, list[Mapping[str, Any]]] = defaultdict(list)
    by_reason: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in renders:
        by_job[r["source_id"]].append(r)
        by_reason[(r["project_key"], r["code"])].append(r)
    turns = sorted(
        (r for r in rows if r["source_kind"] == "turn" and r["kind"] == "terminal_failure"),
        key=lambda r: r["occurred_at"],
    )
    used: set[Any] = set()
    paired: set[Any] = set()

    def take(candidates: list[Mapping[str, Any]], turn: Mapping[str, Any]) -> bool:
        match = next((c for c in candidates if c["id"] not in used), None)
        if match is None:
            return False
        used.add(match["id"])
        paired.add(turn["id"])
        return True

    for r in turns:
        if r.get("linked_job_id"):
            take(by_job.get(r["linked_job_id"], []), r)
    weak = sum(
        take(by_reason.get((r["project_key"], r["code"]), []), r)
        for r in turns
        if r["id"] not in paired
    )
    return paired, weak


def _repeated(rows: list[Mapping[str, Any]]) -> bool:
    if len({r["creator_id"] for r in rows}) >= 2:
        return True
    times = sorted(r["occurred_at"] for r in rows)
    return any(b - a <= REPEAT_WINDOW for a, b in zip(times, times[1:], strict=False))


def group_incidents(
    rows: Iterable[Mapping[str, Any]], *, status: str = "unresolved"
) -> dict[str, Any]:
    """Group incident rows by (kind, stage, group code).

    `unresolved` keeps groups with at least one open incident; a refusal group also needs to be a
    repeat (D5), otherwise it is listed under `seen_once`. `all` keeps every group. Every group
    says whether it repeated, and one-offs come after every repeat, so a single failure stays
    visible without being mixed in with the patterns.
    """
    from app.services.creator_incident_tickets import related_ticket  # noqa: PLC0415

    rows = list(rows)
    paired, weak = pair_same_events(rows)
    by_group: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["id"] not in paired:
            by_group[(r["kind"], r["stage"], group_code(r["code"]))].append(r)
    groups: list[dict[str, Any]] = []
    seen_once: list[dict[str, Any]] = []
    for (kind, stage, code), members in by_group.items():
        open_rows = [r for r in members if r["recovered_at"] is None]
        group = {
            "kind": kind,
            "stage": stage,
            "code": code,
            "creators": len({r["creator_id"] for r in members}),
            "attempts": len(members),
            "open": len(open_rows),
            "recovered": len(members) - len(open_rows),
            "first_seen": min(r["occurred_at"] for r in members),
            "last_seen": max(r["occurred_at"] for r in members),
            "evidence": sorted({r["evidence"] for r in members}),
            "related_ticket": related_ticket(code),
            "repeated": _repeated(members),
        }
        if status == "all":
            groups.append(group)
        elif not open_rows:
            continue
        elif kind == "refusal" and not group["repeated"]:
            seen_once.append(group)
        else:
            groups.append(group)
    order = lambda g: (  # noqa: E731
        not g["repeated"],
        -g["creators"],
        -g["attempts"],
        g["kind"],
        g["stage"],
        g["code"],
    )
    return {
        "groups": sorted(groups, key=order),
        "seen_once": sorted(seen_once, key=order),
        "weak_pairs": weak,
    }


# ── replies that contradict their own draft (PR 2) ──────────────────────────

# The lead said "I couldn't do that." while the same draft changed something (KRI-1783).
COULDNT_OVER_CHANGE = "couldnt_over_change"


def couldnt_leads() -> frozenset[str]:
    """Every "I couldn't do that/those." lead the server writes, in each reply language. The
    lead is the server's own copy (`outcome_lead`), never the creator's words (KRI-667)."""
    from app.kria.editor_receipts import outcome_lead  # noqa: PLC0415
    from app.kria.reply_language import reply_language_for  # noqa: PLC0415

    leads = set()
    for language in (None, "tr", "de"):
        with reply_language_for(language):
            for total in (1, 2):
                leads.add(
                    outcome_lead(
                        total=total, failed=total, completed=0, partial=False, unchecked=False
                    )
                )
    return frozenset(leads)


def _records(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def detect_reply(
    payload: Mapping[str, Any], requirements: list[Any] | None, *, leads: frozenset[str]
) -> list[str]:
    """The contradiction codes of one stored `draft_applied` payload, code-shaped only.

    `reply_consistency.contradictions` (needs the brief the receipts were bound to) gives
    `<kind>:<capability>`; a "couldn't" lead over a draft that listed other changes gives
    `couldnt_over_change`. Reads the reply's structure, stores none of its text.
    """
    from app.kria.reply_consistency import contradictions  # noqa: PLC0415

    receipts = [r for r in _records(payload.get("requirement_receipts")) if r.get("requirement_id")]
    codes: set[str] = set()
    if receipts and requirements:
        try:
            found = contradictions(
                requirements, receipts, disclosures=_records(payload.get("not_applied"))
            )
        except Exception:  # noqa: BLE001 - an odd old payload is not a contradiction
            found = []
        codes.update(code_only(f"{c.kind}:{c.capability}") for c in found)
    lead = payload.get("reply_lead")
    also = payload.get("also_changed")
    if (
        receipts
        and isinstance(lead, str)
        and isinstance(also, list)
        and also
        and all(r.get("status") == "not_possible" for r in receipts)
        and any(lead.startswith(known) for known in leads)
    ):
        codes.add(COULDNT_OVER_CHANGE)
    return sorted(c for c in codes if c)


def _bound_version(payload: Mapping[str, Any]) -> int | None:
    versions = [
        r.get("brief_version")
        for r in _records(payload.get("requirement_receipts"))
        if isinstance(r.get("brief_version"), int)
    ]
    return max(versions) if versions else None


def _requirements(rows, payload, at) -> list[Any] | None:
    """The live requirements of the brief the receipts were bound to (else the newest one
    written before the reply); None when there is none or it does not validate."""
    from app.kria.brief import CreativeBrief  # noqa: PLC0415

    wanted = _bound_version(payload)
    if wanted is not None:
        row = next((r for r in rows if r.version == wanted), None)
    else:
        row = max(
            (r for r in rows if r.created_at is None or at is None or r.created_at <= at),
            key=lambda r: r.version,
            default=None,
        )
    if row is None:
        return None
    try:
        return CreativeBrief.model_validate(
            {"version": int(row.version), "requirements": row.requirements or []}
        ).live()
    except Exception:  # noqa: BLE001 - a corrupt brief row: check the lead only
        return None


async def _reply_events(db: AsyncSession, turns) -> list[Any]:
    """The `draft_applied` events of the turns read in this batch (no cursor of their own)."""
    if not turns:
        return []
    payload = CreationThreadEvent.payload
    pairs = {(t.thread_id, str(t.id)) for t in turns}
    rows = list(
        await db.execute(
            select(
                CreationThreadEvent.id,
                CreationThreadEvent.thread_id,
                CreationThreadEvent.created_at,
                payload["turn_id"].astext.label("turn_id"),
                payload["requirement_receipts"].label("requirement_receipts"),
                payload["not_applied"].label("not_applied"),
                payload["also_changed"].label("also_changed"),
                payload["reply_lead"].label("reply_lead"),
            ).where(
                CreationThreadEvent.event_type == "draft_applied",
                CreationThreadEvent.thread_id.in_({t.thread_id for t in turns}),
                payload["turn_id"].astext.in_([str(t.id) for t in turns]),
            )
        )
    )
    # Both filters hold separately; keep only an event whose turn is in its own thread.
    return [r for r in rows if (r.thread_id, r.turn_id) in pairs]


async def _briefs(db: AsyncSession, thread_ids) -> dict[uuid.UUID, list[Any]]:
    if not thread_ids:
        return {}
    out: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for row in await db.execute(
        select(
            CreativeBriefVersion.thread_id,
            CreativeBriefVersion.version,
            CreativeBriefVersion.requirements,
            CreativeBriefVersion.created_at,
        ).where(CreativeBriefVersion.thread_id.in_(thread_ids))
    ):
        out[row.thread_id].append(row)
    return out


# ── refresh (the timer-driven writer) ───────────────────────────────────────

LOCK_ID = 202612191809
BATCH_SIZE = 500
# Rows whose transaction stamped updated_at before our read but committed after it are read on
# the next run: the cursor steps back this far once caught up. The unique key absorbs re-reads.
OVERLAP = timedelta(minutes=5)
# Kept 30 days, like the other purged records (U2, decided by Emir 2026-12-19): a failure older
# than that is forgotten even if it was never fixed.
RETENTION_DAYS = 30
RETENTION_BATCH = 5000
STALL_SCAN_LIMIT = 200
_ZERO = uuid.UUID(int=0)


def _turn_columns():
    diagnostics = CreatorAgentTurn.plan_json["diagnostics"]
    return select(
        CreatorAgentTurn.id,
        CreatorAgentTurn.thread_id,
        CreationThread.creator_id,
        CreationThread.active_plan_item_id,
        CreationThread.active_job_id,
        CreatorAgentTurn.status,
        CreatorAgentTurn.created_at,
        CreatorAgentTurn.completed_at,
        CreatorAgentTurn.updated_at,
        CreatorAgentTurn.error["code"].astext.label("error_code"),
        CreatorAgentTurn.error["reason"].astext.label("error_reason"),
        CreatorAgentTurn.error["outcome"].astext.label("error_outcome"),
        diagnostics["outcome"]["kind"].astext.label("outcome_kind"),
        diagnostics["outcome"]["code"].astext.label("outcome_code"),
        diagnostics[CLEARED_FAILURES_FIELD].label("cleared"),
    ).join(
        CreationThread,
        (CreationThread.id == CreatorAgentTurn.thread_id)
        & (CreationThread.creator_id != SYNTHETIC_USER_ID),
    )


def _turn_query(after: tuple[datetime | None, uuid.UUID | None]):
    query = _turn_columns()
    if after[0] is not None:
        query = query.where(
            tuple_(CreatorAgentTurn.updated_at, CreatorAgentTurn.id)
            > tuple_(after[0], after[1] or _ZERO)
        )
    return query.order_by(CreatorAgentTurn.updated_at, CreatorAgentTurn.id).limit(BATCH_SIZE)


def _job_columns():
    return select(
        Job.id,
        Job.user_id,
        Job.status,
        Job.failure_reason,
        Job.content_plan_item_id,
        Job.created_at,
        Job.started_at,
        Job.finished_at,
        Job.updated_at,
        Job.worker_heartbeat_at,
        Job.assembly_plan[CLEARED_FAILURES_FIELD].label("cleared"),
        Job.assembly_plan.has_key(DEVICE_RENDER_FIELD).label("on_phone"),
        func.coalesce(
            Job.assembly_plan.bool_op("@?")(
                cast(literal(f'$."{DEVICE_RENDER_FIELD}".*."{PAUSED_FIELD}"'), JSONPATH)
            ),
            False,
        ).label("paused"),
    ).where(Job.user_id != SYNTHETIC_USER_ID)


def _job_query(after: tuple[datetime | None, uuid.UUID | None]):
    query = _job_columns()
    if after[0] is not None:
        query = query.where(tuple_(Job.updated_at, Job.id) > tuple_(after[0], after[1] or _ZERO))
    return query.order_by(Job.updated_at, Job.id).limit(BATCH_SIZE)


def _stalled_job_query(now: datetime):
    """Running Jobs with no heartbeat: the cursor never sees them again once they go quiet."""
    beat = func.coalesce(Job.worker_heartbeat_at, Job.started_at, Job.created_at)
    return (
        _job_columns()
        .where(Job.status.in_(JOB_REAPER_NON_TERMINAL_STATUSES), beat < now - HEARTBEAT_STALL)
        .order_by(beat)
        .limit(STALL_SCAN_LIMIT)
    )


def _advance(rows, after, *, full: bool):
    """Next cursor: the last row while catching up; once caught up, step back by OVERLAP.

    An exact cursor (a full batch's last row, id set) that then reads nothing steps back once:
    otherwise a row stamped just before it and committed after its read is never read."""
    if not rows:
        if after[0] is not None and after[1] not in (None, _ZERO):
            return after[0] - OVERLAP, _ZERO
        return after
    last = rows[-1]
    if full:
        return last.updated_at, last.id
    return last.updated_at - OVERLAP, _ZERO


async def _job_projects(db: AsyncSession, jobs) -> dict[uuid.UUID, tuple[str, uuid.UUID | None]]:
    """Job id → (project key, thread id), the way the report maps a Job to its project."""
    items = {j.content_plan_item_id for j in jobs if j.content_plan_item_id}
    ids = {j.id for j in jobs}
    by_item: dict[uuid.UUID, uuid.UUID] = {}
    by_job: dict[uuid.UUID, uuid.UUID] = {}
    if jobs:
        for thread_id, item, active in await db.execute(
            select(
                CreationThread.id,
                CreationThread.active_plan_item_id,
                CreationThread.active_job_id,
            ).where(
                or_(
                    CreationThread.active_plan_item_id.in_(items),
                    CreationThread.active_job_id.in_(ids),
                )
            )
        ):
            if item in items:
                by_item[item] = thread_id
            if active in ids:
                by_job[active] = thread_id
    out = {}
    for j in jobs:
        thread = by_item.get(j.content_plan_item_id) or by_job.get(j.id)
        if thread is not None:
            out[j.id] = (str(thread), thread)
        elif j.content_plan_item_id:
            out[j.id] = (f"item:{j.content_plan_item_id}", None)
        else:
            out[j.id] = (f"job:{j.id}", None)
    return out


async def _turn_links(db: AsyncSession, turn_ids) -> dict[uuid.UUID, uuid.UUID]:
    """Turn id → the Job its execution targeted (executions are purged after 30 days)."""
    if not turn_ids:
        return {}
    rows = await db.execute(
        select(CreatorAgentExecution.turn_id, CreatorAgentExecution.target_job_id)
        .where(
            CreatorAgentExecution.turn_id.in_(turn_ids),
            CreatorAgentExecution.target_job_id.is_not(None),
        )
        .order_by(CreatorAgentExecution.created_at)
    )
    return {turn_id: job_id for turn_id, job_id in rows}


async def _latest_successes(
    db: AsyncSession, links: dict[str, tuple[set, set]]
) -> dict[str, tuple[datetime, uuid.UUID]]:
    """Project key → its latest delivered video (time, Job id)."""
    items = {i for item_ids, _ in links.values() for i in item_ids}
    ids = {j for _, job_ids in links.values() for j in job_ids}
    if not items and not ids:
        return {}
    settled = func.coalesce(Job.finished_at, Job.updated_at, Job.created_at)
    rows = await db.execute(
        select(Job.id, Job.content_plan_item_id, settled).where(
            Job.status.in_(RENDER_SUCCESS),
            or_(Job.content_plan_item_id.in_(items), Job.id.in_(ids)),
        )
    )
    best: dict[str, tuple[datetime, uuid.UUID]] = {}
    found = list(rows)
    for project, (item_ids, job_ids) in links.items():
        for job_id, item, at in found:
            if (item in item_ids or job_id in job_ids) and (
                project not in best or at > best[project][0]
            ):
                best[project] = (at, job_id)
    return best


async def _insert(db: AsyncSession, values: dict[str, Any]) -> bool:
    statement = (
        pg_insert(CreatorIncident)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_creator_incidents_occurrence")
        .returning(CreatorIncident.id)
    )
    return (await db.execute(statement)).scalar_one_or_none() is not None


async def refresh(db: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    """One bounded refresh run: read changed turns and Jobs, store new incidents, mark recovery.

    A single writer (advisory lock). Each source row is stored inside its own savepoint, so one
    row that cannot be stored is counted in `errors` and the rest of the run is kept.
    """
    if not settings.creator_incidents_refresh_enabled:
        return {"status": "disabled"}
    if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_ID}):
        await db.rollback()
        return {"status": "busy"}
    now = now or await db.scalar(select(func.now()))
    cursor = await db.get(CreatorIncidentCursor, 1)
    if cursor is None:
        # The first run starts at the retention window: older rows would only be deleted again.
        start = now - timedelta(days=RETENTION_DAYS)
        cursor = CreatorIncidentCursor(
            id=1, started_at=now, turns_after_updated_at=start, jobs_after_updated_at=start
        )
        db.add(cursor)
        await db.flush()
    turn_after = (cursor.turns_after_updated_at, cursor.turns_after_id)
    job_after = (cursor.jobs_after_updated_at, cursor.jobs_after_id)
    turns = (await db.execute(_turn_query(turn_after))).all()
    jobs = (await db.execute(_job_query(job_after))).all()
    seen = {j.id for j in jobs}
    stalled = [j for j in (await db.execute(_stalled_job_query(now))).all() if j.id not in seen]
    projects = await _job_projects(db, [*jobs, *stalled])
    links = await _turn_links(db, [t.id for t in turns if t.status == TURN_FAILED or t.cleared])
    events = await _reply_events(db, turns)
    briefs = await _briefs(db, {e.thread_id for e in events})

    inserted: Counter = Counter()
    set_aside: Counter = Counter()
    errors = 0
    # Project key → (plan item ids, Job ids) whose delivered videos count as its recovery.
    touched: dict[str, tuple[set, set]] = defaultdict(lambda: (set(), set()))
    full_since = now - timedelta(days=FULL_EVIDENCE_DAYS)

    async def store(source_kind, row, detection, base) -> None:
        nonlocal errors
        if detection.set_aside:
            set_aside[detection.set_aside] += 1
        if not detection.occurrences:
            return
        try:
            async with db.begin_nested():
                for occ in detection.occurrences:
                    values = {
                        **base,
                        "kind": occ.kind,
                        "stage": occ.stage,
                        "code": occ.code,
                        "source_kind": source_kind,
                        "source_id": row.id,
                        "occurrence_key": occ.occurrence_key,
                        "occurred_at": occ.occurred_at,
                        "evidence": "full" if occ.occurred_at >= full_since else "partial",
                    }
                    if await _insert(db, values):
                        inserted[occ.kind] += 1
        except Exception:  # noqa: BLE001 - one bad row is counted, never logged with content
            errors += 1

    for t in turns:
        project = str(t.thread_id)
        detection = detect_turn(t._mapping)
        await store(
            "turn",
            t,
            detection,
            {
                "creator_id": t.creator_id,
                "thread_id": t.thread_id,
                "project_key": project,
                "linked_job_id": links.get(t.id),
            },
        )
        if detection.occurrences:
            item_ids, job_ids = touched[project]
            item_ids.update(i for i in (t.active_plan_item_id,) if i)
            job_ids.update(j for j in (t.active_job_id,) if j)
    creators = {t.thread_id: t.creator_id for t in turns}
    leads = couldnt_leads()
    for e in events:
        payload = e._mapping
        codes = detect_reply(
            payload, _requirements(briefs.get(e.thread_id, []), payload, e.created_at), leads=leads
        )
        occurrences = [
            Occurrence("contradiction", "chat", code, code, e.created_at) for code in codes
        ]
        await store(
            "event",
            e,
            Detection(occurrences),
            {
                "creator_id": creators[e.thread_id],
                "thread_id": e.thread_id,
                "project_key": str(e.thread_id),
            },
        )
    for j in [*jobs, *stalled]:
        project, thread_id = projects[j.id]
        detection = detect_job(j._mapping, now)
        await store(
            "job",
            j,
            detection,
            {"creator_id": j.user_id, "thread_id": thread_id, "project_key": project},
        )
        if detection.occurrences or job_success_at(j._mapping):
            item_ids, job_ids = touched[project]
            item_ids.update(i for i in (j.content_plan_item_id,) if i)
            job_ids.add(j.id)

    recovered = 0
    for project, (at, job_id) in (await _latest_successes(db, touched)).items():
        result = await db.execute(
            update(CreatorIncident)
            .where(
                CreatorIncident.project_key == project,
                CreatorIncident.recovered_at.is_(None),
                CreatorIncident.occurred_at < at,
            )
            .values(recovered_at=at, recovered_by=f"job:{job_id}")
        )
        recovered += result.rowcount or 0

    expired = (
        select(CreatorIncident.id)
        .where(CreatorIncident.occurred_at < now - timedelta(days=RETENTION_DAYS))
        .limit(RETENTION_BATCH)
    )
    retention = (
        await db.execute(delete(CreatorIncident).where(CreatorIncident.id.in_(expired)))
    ).rowcount or 0

    caught_up = len(turns) < BATCH_SIZE and len(jobs) < BATCH_SIZE
    cursor.turns_after_updated_at, cursor.turns_after_id = _advance(
        turns, turn_after, full=len(turns) == BATCH_SIZE
    )
    cursor.jobs_after_updated_at, cursor.jobs_after_id = _advance(
        jobs, job_after, full=len(jobs) == BATCH_SIZE
    )
    behind = [t for t in (cursor.turns_after_updated_at, cursor.jobs_after_updated_at) if t]
    summary = {
        "status": "complete",
        "caught_up": caught_up,
        "lag_seconds": 0 if caught_up or not behind else int((now - min(behind)).total_seconds()),
        "turns_read": len(turns),
        "replies_read": len(events),
        "jobs_read": len(jobs) + len(stalled),
        "inserted": dict(inserted),
        "recovered": recovered,
        "retention_deleted": retention,
        "set_aside": dict(set_aside),
        "errors": errors,
    }
    cursor.last_run_at = now
    cursor.summary = summary
    await db.commit()
    return summary


# ── read side (admin list) ──────────────────────────────────────────────────

MAX_WINDOW_ROWS = 50_000
SET_ASIDE_SCAN_LIMIT = 20_000
READ_TIMEOUT = "15s"

DEFINITIONS: dict[str, str] = {
    "refusal": (
        "Kria answered without a draft or video: a refused, blocked or recovery reply (the turn's "
        "outcome code). Listed as unresolved only when it repeats: one creator twice within 7 "
        "days, or two creators; a single one shows under seen_once."
    ),
    "terminal_failure": (
        "A chat turn or a render that ended failed, including a render refused before its Job "
        "existed (stage dispatch) and failures a retry cleared (kept in the row's log)."
    ),
    "stalled": (
        "Work that stopped without an answer: a chat turn out of claims, a phone render the reaper "
        "gave up on, a cloud render with no worker heartbeat for 30 minutes."
    ),
    "contradiction": (
        "A reply whose lines disagree with each other or with its own draft: a Done beside a "
        "heads-up that the same thing won't be applied (draft_self), a can't that names another "
        'capability than the ask (wrong_capability), or "I couldn\'t do that." over a draft '
        "that changed something (couldnt_over_change, KRI-1783). Read from the reply's structure "
        "and the server's own lead; no reply text is stored."
    ),
    "repeated": (
        "The group's failure came back: one creator twice within 7 days, or two creators. A "
        "one-off group (repeated false) stays listed after every repeat: a failure in groups, a "
        "single refusal under seen_once. An attempt read twice is still one attempt."
    ),
    "recovered": (
        "A video was delivered later in the same project. The incident is kept and counted under "
        "recovered; unresolved groups need at least one incident that has not recovered."
    ),
    "set_aside": (
        "Looked at and not incidents: waiting_for_approval (a draft not yet decided, or expired "
        "undecided), cancelled (including the phone's Stop), active (still running), "
        "missing_evidence (a phone render that went quiet: the server cannot tell whether it "
        "failed). Counted over turns and renders updated in the window."
    ),
    "attempts": (
        "Incidents in the group, with a failed chat turn and the failed render it started "
        "counted once (by its execution's target Job; otherwise by project and code, which is "
        "weak_pairs)."
    ),
    "evidence": (
        "full; partial when the incident is older than 30 days at storage time (tool runs and "
        "approvals are purged after 30 days, so the turn-to-render link can be missing)."
    ),
    "limits": (
        "Only what the server stored: failures only the phone knows (an upload or a screen "
        "error) are not here, and a quiet account or a delivered video is never taken as proof "
        "of a broken screen. A row keeps its last 20 retried failures. Editor reply codes from "
        "model labels are grouped by family (editor_target_*, editor_*). Incidents are kept "
        "30 days, so a failure older than that is forgotten even if it was never fixed; an "
        "erased account takes its incidents with it."
    ),
}


def support_code(user_id: uuid.UUID) -> str:
    """The six-character code support uses for a creator (routes/support_output.py)."""
    return hashlib.sha256(f"Kria support {user_id}".encode()).hexdigest()[:6].upper()


async def read_only(db: AsyncSession) -> None:
    """An admin read must not write or hold the database (KRI-1807 D10)."""
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    await db.execute(text(f"SET LOCAL statement_timeout = '{READ_TIMEOUT}'"))


async def staff_ids(db: AsyncSession) -> set[uuid.UUID]:
    return set(
        await db.scalars(
            select(InternalAccountGrant.creator_id).where(
                InternalAccountGrant.status == "active",
                InternalAccountGrant.revoked_at.is_(None),
                InternalAccountGrant.effective_at <= func.now(),
            )
        )
    )


async def window_rows(
    db: AsyncSession, since: datetime, *, kind: str | None, include_staff: bool
) -> tuple[list[dict[str, Any]], bool]:
    """Incident rows that occurred since `since`, as dicts; True when capped."""
    query = select(CreatorIncident).where(CreatorIncident.occurred_at >= since)
    if kind:
        query = query.where(CreatorIncident.kind == kind)
    query = query.order_by(CreatorIncident.occurred_at.desc()).limit(MAX_WINDOW_ROWS + 1)
    found = (await db.scalars(query)).all()
    staff = set() if include_staff else await staff_ids(db)
    columns = [c.name for c in CreatorIncident.__table__.columns]
    rows = [
        {name: getattr(r, name) for name in columns}
        for r in found[:MAX_WINDOW_ROWS]
        if r.creator_id not in staff
    ]
    return rows, len(found) > MAX_WINDOW_ROWS


async def set_aside_counts(
    db: AsyncSession, since: datetime, now: datetime, *, include_staff: bool
) -> tuple[dict[str, int], bool]:
    """The four set-aside states over turns and renders updated since `since`."""
    staff = set() if include_staff else await staff_ids(db)
    counts: Counter = Counter({label: 0 for label in SET_ASIDE})
    turns = (
        await db.execute(
            _turn_columns()
            .where(CreatorAgentTurn.updated_at >= since)
            .limit(SET_ASIDE_SCAN_LIMIT + 1)
        )
    ).all()
    jobs = (
        await db.execute(
            _job_columns().where(Job.updated_at >= since).limit(SET_ASIDE_SCAN_LIMIT + 1)
        )
    ).all()
    for t in turns[:SET_ASIDE_SCAN_LIMIT]:
        if t.creator_id not in staff and (label := detect_turn(t._mapping).set_aside):
            counts[label] += 1
    for j in jobs[:SET_ASIDE_SCAN_LIMIT]:
        if j.user_id not in staff and (label := detect_job(j._mapping, now).set_aside):
            counts[label] += 1
    capped = len(turns) > SET_ASIDE_SCAN_LIMIT or len(jobs) > SET_ASIDE_SCAN_LIMIT
    return dict(counts), capped


async def freshness(db: AsyncSession, now: datetime) -> dict[str, Any]:
    cursor = await db.get(CreatorIncidentCursor, 1)
    summary = dict(cursor.summary or {}) if cursor else {}
    last = cursor.last_run_at if cursor else None
    return {
        "enabled": settings.creator_incidents_refresh_enabled,
        "last_run_at": last,
        "seconds_since_last_run": int((now - last).total_seconds()) if last else None,
        "first_run_at": cursor.started_at if cursor else None,
        "caught_up": summary.get("caught_up"),
        "lag_seconds": summary.get("lag_seconds"),
        "errors": summary.get("errors"),
        "last_summary": summary,
    }
