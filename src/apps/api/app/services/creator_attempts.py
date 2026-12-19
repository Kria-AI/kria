"""What happened to each creator's attempts: one definition for every reader.

Shared by `scripts/kria/creator-attempts-report.py` (KRI-1800, the one-off export) and the
admin creator list (KRI-1807), so the two never disagree on who is blocked. KRI-1809's
repeat-failure flags build on the same rules.

Attempt and outcome rules are the creation-health report's (app/services/creation_health.py):
a failure a retry cleared is its own failed attempt; cancelled and draft Jobs are not attempts;
an iPhone render waiting on the phone is in progress, a failed one carries Job.failure_reason;
an abandoned draft is not a failure; superseded, cancelled and inert turns are not attempts.

Reasons are system codes, but the columns that hold them are free text, so every reason goes
through `code_only`: anything that is not code-shaped (a sentence, a file name) is "other".
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.kria.turn_outcome import ABANDONED_DRAFT_CODES
from app.services.cleared_failures import UNKNOWN_TURN_FAILURE

# The health report's own buckets, so the two never disagree on what a failure is.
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

CODE_SHAPED = re.compile(r"[A-Za-z0-9_:.\-]{1,80}")
FULL_EVIDENCE_DAYS = 30  # agent runs, tool receipts and approvals are purged after this
CHAT_ERROR_EVENTS = ("assistant_error", "assistant_render_failed", "system_render_failed")
PROBLEM_OUTCOMES = ("failed", "refused", "blocked", "recovery", "no_video")

# First match wins, top to bottom. `affected` is yes / no / unknown.
BUCKETS = (
    ("failed_unrecovered", "yes"),
    ("failed_recovered", "yes"),
    ("refused_or_blocked", "yes"),
    ("finished_thumbs_down", "yes"),
    ("finished", "no"),
    ("project_no_video", "yes"),
    ("only_in_progress", "unknown"),
    ("deleted_projects_only", "unknown"),
    ("signed_in_no_attempt", "unknown"),
    ("no_activity", "no"),
)
AFFECTED = dict(BUCKETS)


def code_only(reason: object) -> str:
    text = str(reason or "")
    return text if not text or CODE_SHAPED.fullmatch(text) else "other"


def parse_at(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at.astimezone(UTC) if at.tzinfo else None


def evidence(at: datetime | None, now: datetime) -> str:
    if at is None:
        return "undated"
    if at >= now - timedelta(days=FULL_EVIDENCE_DAYS):
        return "full"
    return "partial_older_than_30d"


@dataclass
class Attempt:
    owner: str
    project: str
    kind: str  # chat_turn | render | project | deleted_project
    fmt: str
    outcome: str  # success | failed | refused | blocked | recovery | abandoned | in_progress | ...
    reason: str
    at: datetime | None
    ref: str
    from_retry_log: bool = False
    recovered_later: bool = False
    # A failed chat turn that mirrors a failed render of the same project and reason: the
    # approved render failing fails its turn with the Job's code, and a retry logs the
    # failure on both. Listed, never counted twice.
    same_event: bool = False


@dataclass
class Creator:
    id: str
    email: str
    name: str
    auth_provider: str
    signup: datetime | None
    seen: list[datetime] = field(default_factory=list)
    projects: dict[str, str] = field(default_factory=dict)  # project key -> format
    empty_projects: int = 0
    attempts: list[Attempt] = field(default_factory=list)
    thumbs: Counter = field(default_factory=Counter)
    chat_errors: int = 0


def classify(creators: dict[str, Creator], raw: dict[str, list]) -> None:
    thread_owner: dict[str, str] = {}
    thread_by_item: dict[str, str] = {}
    thread_by_job: dict[str, str] = {}
    thread_info: dict[str, tuple] = {}
    for tid, owner, item, active_job, created, updated, fmt, media, item_fmt in raw["threads"]:
        tid, owner = str(tid), str(owner)
        thread_owner[tid] = owner
        if item:
            thread_by_item[str(item)] = tid
        if active_job:
            thread_by_job[str(active_job)] = tid
        thread_info[tid] = (created, int(media or 0), fmt or item_fmt or "unknown")
        if owner in creators:
            creators[owner].projects[tid] = fmt or item_fmt or "unknown"
            creators[owner].seen.append(updated)

    messages: Counter = Counter()
    for tid, event_type, n in raw["events"]:
        owner = thread_owner.get(str(tid))
        if event_type == "user_message":
            messages[str(tid)] += n
        elif owner in creators:
            creators[owner].chat_errors += n

    turned: set[str] = set()
    for turn_id, tid, status, created, error_code, kind, code, cleared in raw["turns"]:
        tid = str(tid)
        owner = thread_owner.get(tid)
        if owner not in creators:
            continue
        c = creators[owner]
        fmt = c.projects.get(tid, "unknown")
        for entry in cleared if isinstance(cleared, list) else []:
            if isinstance(entry, dict):
                c.attempts.append(
                    Attempt(
                        owner, tid, "chat_turn", fmt, "failed",
                        code_only(entry.get("reason") or UNKNOWN_TURN_FAILURE),
                        parse_at(entry.get("at")), str(turn_id), from_retry_log=True,
                    )
                )  # fmt: skip
                turned.add(tid)
        if status in TURN_NOT_AN_ATTEMPT or kind in NOT_AN_ATTEMPT_OUTCOMES:
            continue
        if status in TURN_IN_PROGRESS:
            outcome, reason = "in_progress", ""
        elif status == TURN_FAILED and error_code in ABANDONED_DRAFT_CODES:
            outcome, reason = "abandoned", error_code
        elif status == TURN_FAILED:
            outcome, reason = "failed", error_code or UNKNOWN_TURN_FAILURE
        elif status in TURN_DELIVERED and code:
            outcome, reason = kind or "refused", code
        else:
            outcome, reason = "success", ""
        c.attempts.append(
            Attempt(owner, tid, "chat_turn", fmt, outcome, code_only(reason), created, str(turn_id))
        )
        turned.add(tid)

    has_job: set[str] = set()
    success_at: dict[str, list[datetime]] = defaultdict(list)
    for job_id, owner, status, created, settled, reason, item, cleared, item_fmt in raw["jobs"]:
        owner, job_id = str(owner), str(job_id)
        if owner not in creators:
            continue
        c = creators[owner]
        project = (
            thread_by_item.get(str(item))
            or thread_by_job.get(job_id)
            or (f"item:{item}" if item else f"job:{job_id}")
        )
        fmt = c.projects.get(project, item_fmt or "unknown")
        c.seen.append(settled)
        for entry in cleared if isinstance(cleared, list) else []:
            if isinstance(entry, dict):
                c.attempts.append(
                    Attempt(
                        owner, project, "render", fmt, "failed",
                        code_only(entry.get("reason") or "no_reason"), parse_at(entry.get("at")),
                        job_id, from_retry_log=True,
                    )
                )  # fmt: skip
                has_job.add(project)
                c.projects.setdefault(project, fmt)
        # A cancelled or draft Job is not an attempt, so it must not make its project look
        # rendered: the project still gets its "no video" row below.
        if status in RENDER_NOT_AN_ATTEMPT:
            continue
        has_job.add(project)
        c.projects.setdefault(project, fmt)
        if status in RENDER_SUCCESS:
            outcome, code = "success", ""
            success_at[project].append(settled)
        elif status in RENDER_FAILED or (status == RENDER_DEVICE_STATUS and reason):
            outcome, code = "failed", code_only(reason) or f"no_reason_{status}"
        else:
            outcome, code = "in_progress", ""
        c.attempts.append(Attempt(owner, project, "render", fmt, outcome, code, created, job_id))

    # A project with media or a message but no counted chat turn and no counted render: the
    # attempt stopped before anything was planned or rendered.
    for tid, owner in thread_owner.items():
        if owner not in creators or tid in turned or tid in has_job:
            continue
        created, media, fmt = thread_info[tid]
        if media > 0 or messages[tid] > 0:
            creators[owner].attempts.append(
                Attempt(owner, tid, "project", fmt, "no_video", "", created, tid)
            )
        else:
            creators[owner].empty_projects += 1
    for item, owner, fmt, created in raw["legacy_items"]:
        owner = str(owner)
        key = f"item:{item}"
        if owner in creators and key not in has_job:
            creators[owner].projects[key] = fmt or "unknown"
            creators[owner].attempts.append(
                Attempt(owner, key, "project", fmt or "unknown", "no_video", "", created, str(item))
            )

    for owner, signal, n in raw["feedback"]:
        if str(owner) in creators:
            creators[str(owner)].thumbs[signal] += n
    for tid, owner, created in raw["deletions"]:
        owner = str(owner)
        if owner in creators:
            creators[owner].attempts.append(
                Attempt(
                    owner,
                    f"deleted:{tid}",
                    "deleted_project",
                    "unknown",
                    "deleted",
                    "",
                    created,
                    str(tid),
                )
            )

    # Recovered: a finished video in the same project after the problem started.
    for c in creators.values():
        for a in c.attempts:
            if a.outcome in PROBLEM_OUTCOMES or a.outcome == "abandoned":
                a.recovered_later = any(
                    a.at is not None and done is not None and done > a.at
                    for done in success_at.get(a.project, [])
                )
        pair_same_events(c)


def pair_same_events(c: Creator) -> None:
    """Pair each failed chat turn with a failed render of the same project and reason."""
    renders = Counter(
        (a.project, a.reason) for a in c.attempts if a.kind == "render" and a.outcome == "failed"
    )
    turns = [a for a in c.attempts if a.kind == "chat_turn" and a.outcome == "failed"]
    for a in sorted(turns, key=lambda a: (a.at is None, a.at.timestamp() if a.at else 0)):
        if renders[(a.project, a.reason)] > 0:
            renders[(a.project, a.reason)] -= 1
            a.same_event = True


def project_states(c: Creator) -> Counter:
    """How each project with a counted attempt stands: finished, pending or no_video."""
    by_project: dict[str, list[Attempt]] = defaultdict(list)
    for a in c.attempts:
        if a.kind != "deleted_project":
            by_project[a.project].append(a)
    states: Counter = Counter()
    for rows in by_project.values():
        if any(a.kind == "render" and a.outcome == "success" for a in rows):
            states["finished"] += 1
        elif any(a.outcome == "in_progress" for a in rows):
            states["pending"] += 1
        else:
            states["no_video"] += 1
    return states


def bucket(c: Creator) -> str:
    states = project_states(c)
    failed = [a for a in c.attempts if a.outcome == "failed"]
    if any(not a.recovered_later for a in failed):
        return "failed_unrecovered"
    if failed:
        return "failed_recovered"
    if any(
        a.outcome in ("refused", "blocked", "recovery") and not a.recovered_later
        for a in c.attempts
    ):
        return "refused_or_blocked"
    if states["finished"]:
        return "finished_thumbs_down" if c.thumbs["down"] else "finished"
    if states["no_video"]:
        return "project_no_video"
    if states["pending"]:
        return "only_in_progress"
    if any(a.kind == "deleted_project" for a in c.attempts):
        return "deleted_projects_only"
    if c.seen or c.empty_projects:
        return "signed_in_no_attempt"
    return "no_activity"
