"""What happened to each creator's attempts: one definition for every reader.

Shared by `scripts/kria/creator-attempts-report.py` (KRI-1800, the one-off export) and the
admin creator list (KRI-1807, `routes/admin_creators.py`), so the two never disagree on who is
blocked. KRI-1809's repeat-failure flags build on the same rules.

Attempt and outcome rules are the creation-health report's (app/services/creation_health.py):
a failure a retry cleared is its own failed attempt; cancelled and draft Jobs are not attempts;
an iPhone render waiting on the phone is in progress, a failed one carries Job.failure_reason;
an abandoned draft is not a failure; superseded, cancelled and inert turns are not attempts.

Reasons are system codes, but the columns that hold them are free text, so every reason goes
through `code_only`: anything that is not code-shaped (a sentence, a file name) is "other".
The reads select statuses, codes, counts and times only: never chat text, titles, prompts,
error messages or details, feedback notes, file names or storage paths.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import Integer, any_, bindparam, cast, exists, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SYNTHETIC_USER_ID
from app.kria.turn_outcome import ABANDONED_DRAFT_CODES
from app.models import (
    ContentPlan,
    CreationThread,
    CreationThreadDeletion,
    CreationThreadEvent,
    CreatorAgentTurn,
    InternalAccountGrant,
    Job,
    MediaAsset,
    MobileIdentity,
    MobileSession,
    PlanItem,
    VideoFeedback,
)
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
UPLOAD_KINDS = ("video", "image", "audio")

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

LIMITS = (
    "Errors shown only on the phone, failed uploads and save to Photos are not stored.",
    f"Older than {FULL_EVIDENCE_DAYS} days: tool receipts and approvals are purged; "
    "jobs, turns and chat events remain.",
    "A Job keeps at most its last 20 retried failures.",
    "A failed chat turn and a failed render are one event only when project and reason "
    "match; other pairs count as two.",
    "Deleted projects and deleted accounts leave little or nothing.",
)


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


def support_code(user_id: object) -> str:
    """The six-character code the app shows a creator for support (KRI-1808)."""
    return hashlib.sha256(f"Kria support {user_id}".encode()).hexdigest()[:6].upper()


def active_grant_conditions() -> tuple:
    """An internal (staff) grant that is in force now; a future-dated one does not count."""
    return (
        InternalAccountGrant.status == "active",
        InternalAccountGrant.revoked_at.is_(None),
        InternalAccountGrant.effective_at <= func.now(),
    )


def is_staff(user_id_column):
    return exists().where(
        InternalAccountGrant.creator_id == user_id_column, *active_grant_conditions()
    )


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
    # Why a failed chat turn failed when its code is generic: the phone gate's reason, else
    # the dispatch outcome (`render_dispatch_failed` + `speech_cleanup_unavailable_on_phone`,
    # a render refused before any Job existed, KRI-1692). Empty for every other attempt.
    detail: str = ""
    status: str = ""  # the row's own status code; empty for a failure read from a retry log
    settled: datetime | None = None  # a render's finish time; None for everything else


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


# ── reading ─────────────────────────────────────────────────────────────────


def _id_array(name: str, values: Sequence[uuid.UUID]):
    return bindparam(name, list(values), type_=ARRAY(PG_UUID(as_uuid=True)))


def _item_format(item_id_column):
    """The plan item's format, looked up per row by primary key (a join scanned plan_items)."""
    return select(PlanItem.edit_format).where(PlanItem.id == item_id_column).scalar_subquery()


async def read_raw(db: AsyncSession, user_ids: Sequence[uuid.UUID] | None = None) -> dict:
    """The rows `classify` reads: every account's, or only `user_ids`' (one admin page).

    Run inside the caller's read-only transaction. A scoped read touches only the given
    accounts' rows through their owner indexes, so its cost follows the page, not the tables.
    """
    ids = _id_array("creator_ids", user_ids or ())

    def scoped(query, owner_column):
        return query if user_ids is None else query.where(owner_column == any_(ids))

    seen = [
        *(
            await db.execute(
                scoped(
                    select(
                        MobileSession.user_id,
                        func.max(
                            func.coalesce(MobileSession.last_used_at, MobileSession.created_at)
                        ),
                    ),
                    MobileSession.user_id,
                ).group_by(MobileSession.user_id)
            )
        ).all(),
        *(
            await db.execute(
                scoped(
                    select(MobileIdentity.user_id, func.max(MobileIdentity.last_seen_at)),
                    MobileIdentity.user_id,
                ).group_by(MobileIdentity.user_id)
            )
        ).all(),
    ]
    threads = (
        await db.execute(
            scoped(
                select(
                    CreationThread.id,
                    CreationThread.creator_id,
                    CreationThread.active_plan_item_id,
                    CreationThread.active_job_id,
                    CreationThread.created_at,
                    CreationThread.updated_at,
                    CreationThread.state["edit_format"].astext,
                    cast(CreationThread.state["media_count"].astext, Integer),
                    _item_format(CreationThread.active_plan_item_id),
                ),
                CreationThread.creator_id,
            )
        )
    ).all()
    events_query = (
        select(CreationThreadEvent.thread_id, CreationThreadEvent.event_type, func.count())
        .where(CreationThreadEvent.event_type.in_(("user_message", *CHAT_ERROR_EVENTS)))
        .group_by(CreationThreadEvent.thread_id, CreationThreadEvent.event_type)
    )
    # Events and turns are keyed by thread. The page's thread ids go in as a literal list so
    # the planner walks the (thread_id, created_at) indexes; an `IN (subquery)` made it scan
    # both tables whole (EXPLAIN on 5,000 seeded accounts, KRI-1807).
    thread_ids = _id_array("thread_ids", [r[0] for r in threads])
    if user_ids is not None:
        events_query = events_query.where(CreationThreadEvent.thread_id == any_(thread_ids))
    events = (await db.execute(events_query)).all() if threads or user_ids is None else []
    diagnostics = CreatorAgentTurn.plan_json["diagnostics"]
    turns_query = select(
        CreatorAgentTurn.id,
        CreatorAgentTurn.thread_id,
        CreatorAgentTurn.status,
        CreatorAgentTurn.created_at,
        CreatorAgentTurn.error["code"].astext,
        diagnostics["outcome"]["kind"].astext,
        diagnostics["outcome"]["code"].astext,
        diagnostics["cleared_failures"],
        func.coalesce(
            CreatorAgentTurn.error["reason"].astext, CreatorAgentTurn.error["outcome"].astext
        ),
    )
    if user_ids is not None:
        turns_query = turns_query.where(CreatorAgentTurn.thread_id == any_(thread_ids))
    turns = (await db.execute(turns_query)).all() if threads or user_ids is None else []
    jobs = (
        await db.execute(
            scoped(
                select(
                    Job.id,
                    Job.user_id,
                    Job.status,
                    Job.created_at,
                    func.coalesce(Job.finished_at, Job.updated_at, Job.created_at),
                    Job.failure_reason,
                    Job.content_plan_item_id,
                    Job.assembly_plan["cleared_failures"],
                    _item_format(Job.content_plan_item_id),
                    Job.finished_at,
                ).where(Job.user_id != SYNTHETIC_USER_ID),
                Job.user_id,
            )
        )
    ).all()
    legacy_query = (
        select(PlanItem.id, ContentPlan.user_id, PlanItem.edit_format, ContentPlan.created_at)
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
    if user_ids is None:
        legacy_items = (await db.execute(legacy_query)).all()
    else:
        # The page's plan ids as a literal list, for the same reason as the thread ids above:
        # joined through content_plans, the planner scanned plan_items whole.
        plan_ids = (await db.scalars(scoped(select(ContentPlan.id), ContentPlan.user_id))).all()
        legacy_items = (
            (
                await db.execute(
                    legacy_query.where(
                        PlanItem.content_plan_id == any_(_id_array("plan_ids", plan_ids))
                    )
                )
            ).all()
            if plan_ids
            else []
        )
    feedback = (
        await db.execute(
            scoped(
                select(VideoFeedback.user_id, VideoFeedback.signal, func.count()).where(
                    VideoFeedback.signal.in_(("up", "down"))
                ),
                VideoFeedback.user_id,
            ).group_by(VideoFeedback.user_id, VideoFeedback.signal)
        )
    ).all()
    deletions = (
        await db.execute(
            scoped(
                select(
                    CreationThreadDeletion.thread_id,
                    CreationThreadDeletion.creator_id,
                    CreationThreadDeletion.created_at,
                ),
                CreationThreadDeletion.creator_id,
            )
        )
    ).all()
    return {
        "seen": seen,
        "threads": threads,
        "events": events,
        "turns": turns,
        "jobs": jobs,
        "legacy_items": legacy_items,
        "feedback": feedback,
        "deletions": deletions,
    }


async def read_uploads(
    db: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> tuple[dict[str, Counter], dict[str, Counter]]:
    """Upload counts by kind: per project (thread media) and per account (saved library).

    Only each entry's `kind` and `role` are read, never its file name or storage path. A song
    is an audio upload with the song role, so it counts under both `audio` and `song`.
    """
    ids = _id_array("creator_ids", user_ids)
    per_thread: dict[str, Counter] = defaultdict(Counter)
    for thread_id, kind, role, n in await db.execute(
        text(
            "SELECT t.id, e.value ->> 'kind', e.value ->> 'role', count(*) "
            "FROM creation_threads t CROSS JOIN LATERAL jsonb_array_elements("
            "  CASE WHEN jsonb_typeof(t.state -> 'media') = 'array' "
            "  THEN t.state -> 'media' ELSE '[]'::jsonb END) AS e(value) "
            "WHERE t.creator_id = ANY(:creator_ids) "
            "GROUP BY 1, 2, 3"
        ).bindparams(ids)
    ):
        counts = per_thread[str(thread_id)]
        counts[kind if kind in UPLOAD_KINDS else "other"] += n
        if role == "song":
            counts["song"] += n
    library: dict[str, Counter] = defaultdict(Counter)
    for owner, kind, n in await db.execute(
        select(MediaAsset.user_id, MediaAsset.kind, func.count())
        .where(MediaAsset.user_id == any_(ids))
        .group_by(MediaAsset.user_id, MediaAsset.kind)
    ):
        library[str(owner)][kind if kind in UPLOAD_KINDS else "other"] += n
    return per_thread, library


# ── classifying ─────────────────────────────────────────────────────────────


def classify(creators: dict[str, Creator], raw: dict[str, list]) -> None:
    for uid, moment in raw["seen"]:
        if str(uid) in creators and moment:
            creators[str(uid)].seen.append(moment)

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
        fmt = code_only(fmt or item_fmt) or "unknown"
        thread_info[tid] = (created, int(media or 0), fmt)
        if owner in creators:
            creators[owner].projects[tid] = fmt
            creators[owner].seen.append(updated)

    messages: Counter = Counter()
    for tid, event_type, n in raw["events"]:
        owner = thread_owner.get(str(tid))
        if event_type == "user_message":
            messages[str(tid)] += n
        elif owner in creators:
            creators[owner].chat_errors += n

    turned: set[str] = set()
    for turn_id, tid, status, created, error_code, kind, code, cleared, why in raw["turns"]:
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
        detail = ""
        if status in TURN_IN_PROGRESS:
            outcome, reason = "in_progress", ""
        elif status == TURN_FAILED and error_code in ABANDONED_DRAFT_CODES:
            outcome, reason = "abandoned", error_code
        elif status == TURN_FAILED:
            outcome, reason = "failed", error_code or UNKNOWN_TURN_FAILURE
            detail = code_only(why)
        elif status in TURN_DELIVERED and code:
            outcome, reason = kind or "refused", code
        else:
            outcome, reason = "success", ""
        c.attempts.append(
            Attempt(
                owner, tid, "chat_turn", fmt, outcome, code_only(reason), created, str(turn_id),
                detail=detail, status=code_only(status),
            )
        )  # fmt: skip
        turned.add(tid)

    has_job: set[str] = set()
    success_at: dict[str, list[datetime]] = defaultdict(list)
    for (
        job_id, owner, status, created, settled, reason, item, cleared, item_fmt, finished,
    ) in raw["jobs"]:  # fmt: skip
        owner, job_id = str(owner), str(job_id)
        if owner not in creators:
            continue
        c = creators[owner]
        project = (
            thread_by_item.get(str(item))
            or thread_by_job.get(job_id)
            or (f"item:{item}" if item else f"job:{job_id}")
        )
        fmt = c.projects.get(project, code_only(item_fmt) or "unknown")
        # Activity is when the Job was made and when it finished: `updated_at` moves with
        # every worker heartbeat, so it would make an idle creator look active.
        c.seen.extend(m for m in (created, finished) if m)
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
        c.attempts.append(
            Attempt(
                owner, project, "render", fmt, outcome, code, created, job_id,
                status=code_only(status), settled=settled,
            )
        )  # fmt: skip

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
        fmt = code_only(fmt) or "unknown"
        if owner in creators and key not in has_job:
            creators[owner].projects[key] = fmt
            creators[owner].attempts.append(
                Attempt(owner, key, "project", fmt, "no_video", "", created, str(item))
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


@dataclass
class Summary:
    """One creator's counts, shared by the report's row and the admin list's row."""

    bucket: str
    affected: str
    last_seen: datetime | None
    projects: int
    deleted_projects: int
    formats: list[str]
    live: list[Attempt]  # counted attempts: a failed turn that mirrors a failed render is out
    failed: list[Attempt]
    refused_blocked: int
    no_video_projects: int
    finished_videos: int
    in_progress: int
    first_attempt: datetime | None
    last_attempt: datetime | None
    evidence: str
    retries: int
    last_confirmed_result: datetime | None


def summarize(c: Creator, now: datetime) -> Summary:
    b = bucket(c)
    records = [a for a in c.attempts if a.kind != "deleted_project"]
    # Counts never add a failed turn to the failed render it mirrors.
    live = [a for a in records if not a.same_event]
    dated = sorted(a.at for a in live if a.at)
    ev = [evidence(a.at, now) for a in live]
    return Summary(
        bucket=b,
        affected=AFFECTED[b],
        last_seen=max([*c.seen, *dated], default=None),
        projects=len([p for p in c.projects if not p.startswith("deleted:")]),
        deleted_projects=len(c.attempts) - len(records),
        formats=sorted(set(c.projects.values()) - {"unknown"}),
        live=live,
        failed=[a for a in live if a.outcome == "failed"],
        refused_blocked=sum(a.outcome in ("refused", "blocked", "recovery") for a in live),
        no_video_projects=project_states(c)["no_video"],
        finished_videos=sum(a.kind == "render" and a.outcome == "success" for a in live),
        in_progress=sum(a.outcome == "in_progress" for a in live),
        first_attempt=dated[0] if dated else None,
        last_attempt=dated[-1] if dated else None,
        evidence=(
            "partial_older_than_30d"
            if "partial_older_than_30d" in ev
            else "full"
            if live
            else "tombstone_only"
            if c.attempts
            else "none"
        ),
        retries=sum(a.from_retry_log for a in live),
        last_confirmed_result=max(
            (
                a.settled
                for a in live
                if a.kind == "render" and a.outcome == "success" and a.settled
            ),
            default=None,
        ),
    )
