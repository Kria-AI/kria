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

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.kria.turn_outcome import (
    ABANDONED_DRAFT_CODES,
    EDITOR_COPILOT_PREFIX,
    EDITOR_TARGET_PREFIX,
)
from app.services.cleared_failures import UNKNOWN_TURN_FAILURE

# KRI-1807 lifts these into `app.services.creator_attempts` with public names; switch to that
# module when it lands so the report, the creator list and these flags share one definition.
from app.services.creation_health import (  # noqa: PLC2701
    _RENDER_DEVICE_STATUS,
    _RENDER_FAILED,
    _RENDER_NOT_AN_ATTEMPT,
    _RENDER_SUCCESS,
    NOT_AN_ATTEMPT_OUTCOMES,
    TURN_DELIVERED,
    TURN_FAILED,
    TURN_IN_PROGRESS,
    TURN_NOT_AN_ATTEMPT,
)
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

# KRI-1807 moves this into `app.services.creator_attempts.code_only`; replace then.
_CODE_SHAPED = re.compile(r"[A-Za-z0-9_:.\-]{1,80}")


def code_only(reason: object) -> str:
    """The value if it is code-shaped (letters, digits, `_ : . -`, at most 80), else `other`."""
    text = str(reason or "")
    return text if not text or _CODE_SHAPED.fullmatch(text) else "other"


def parse_at(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at.astimezone(UTC) if at.tzinfo else None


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
        occurrences.append(_turn_failure(code, "", at))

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
    on_phone = bool(row.get("on_phone")) or row["status"] == _RENDER_DEVICE_STATUS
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
    elif status in _RENDER_NOT_AN_ATTEMPT or status in _RENDER_SUCCESS:
        pass
    elif status in _RENDER_FAILED:
        occurrences.append(_job_failure(reason or f"no_reason_{status}", nxt, settled, on_phone))
    elif status == _RENDER_DEVICE_STATUS and reason:
        occurrences.append(_job_failure(reason, nxt, row.get("updated_at") or settled, True))
    elif status == _RENDER_DEVICE_STATUS:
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
    if row["status"] not in _RENDER_SUCCESS:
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


def _pair_same_events(rows: list[Mapping[str, Any]]) -> tuple[set[Any], int]:
    """Turn incidents that are their render's failure: linked ones, then project + code."""
    paired = {r["id"] for r in rows if r.get("same_event_of")}
    renders = Counter(
        (r["project_key"], r["code"])
        for r in rows
        if r["source_kind"] == "job" and r["kind"] == "terminal_failure"
    )
    weak = 0
    turns = sorted(
        (
            r
            for r in rows
            if r["source_kind"] == "turn"
            and r["kind"] == "terminal_failure"
            and r["id"] not in paired
        ),
        key=lambda r: r["occurred_at"],
    )
    for r in turns:
        key = (r["project_key"], r["code"])
        if renders[key] > 0:
            renders[key] -= 1
            paired.add(r["id"])
            weak += 1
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
    repeat (D5), otherwise it is listed under `seen_once`. `all` keeps every group.
    """
    from app.services.creator_incident_tickets import related_ticket  # noqa: PLC0415

    rows = list(rows)
    paired, weak = _pair_same_events(rows)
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
        }
        if status == "all":
            groups.append(group)
        elif not open_rows:
            continue
        elif kind == "refusal" and not _repeated(members):
            seen_once.append(group)
        else:
            groups.append(group)
    order = lambda g: (-g["creators"], -g["attempts"], g["kind"], g["stage"], g["code"])  # noqa: E731
    return {
        "groups": sorted(groups, key=order),
        "seen_once": sorted(seen_once, key=order),
        "weak_pairs": weak,
    }
