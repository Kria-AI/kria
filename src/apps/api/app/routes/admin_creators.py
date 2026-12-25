"""Admin list of every signed-up account and what each one tried to make (KRI-1807).

``GET /admin/creators`` is one row per account, newest signup first, a page at a time;
``GET /admin/creators/{user_id}`` is one account's projects and attempts. Both classify with
``app.services.creator_attempts``, the same rules as the KRI-1800 report script, so the two
never disagree on who is blocked.

Privacy: list rows carry ids, codes, counts and times only. The detail adds the account's
email and name (an admin must be able to tell who to invite back), and nothing else that a
creator wrote: no chat text, title, prompt, error message, file name or storage path is ever
selected, and every reason goes through ``code_only``.

Safety: every request reads in one ``REPEATABLE READ, READ ONLY`` transaction with a 15 s
statement timeout, and each read is scoped to the page's account ids, so a request costs a
page of accounts, never a scan of the tables.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, select, text, tuple_
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SYNTHETIC_USER_ID
from app.database import get_db
from app.models import User
from app.routes.admin import _require_admin
from app.services.creator_attempts import (
    BUCKETS,
    FULL_EVIDENCE_DAYS,
    LIMITS,
    UPLOAD_KINDS,
    Attempt,
    Creator,
    classify,
    evidence,
    is_staff,
    read_raw,
    read_uploads,
    summarize,
    support_code,
)

router = APIRouter(dependencies=[Depends(_require_admin)])

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
TOP_CODES = 3
STATEMENT_TIMEOUT = "15s"
QUERY_CANCELED = "57014"

AccountType = Literal["creator", "staff", "synthetic"]

DEFINITIONS: dict[str, str] = {
    "accounts": (
        "Every account that still exists: accounts = synthetic + staff + creators. The "
        "synthetic admin test user and staff (an internal grant in force now) are left out of "
        "the list unless include_staff=true. An erased account leaves no row and is not "
        "counted anywhere."
    ),
    "order": (
        "Newest signup first, ties broken by account id. next_cursor continues after the last "
        "account read; a signup that lands while you page appears at the head of a new walk."
    ),
    "bucket": (
        "One per account, first match wins: "
        + ", ".join(name for name, _ in BUCKETS)
        + ". The same rules as the KRI-1800 report (app/services/creator_attempts.py)."
    ),
    "bucket_filter": (
        "bucket= filters within each page: a page can hold fewer rows than limit, and "
        "accounts_read says how many accounts the page covered. Keep following next_cursor."
    ),
    "affected": "yes, no or unknown: whether the records show this person hit a problem.",
    "attempts": (
        "Counted chat turns and render Jobs. A failed chat turn that mirrors a failed render "
        "of the same project and reason is listed on the detail but counted once. Cancelled "
        "and draft Jobs, superseded, cancelled and inert turns are not attempts."
    ),
    "failed": (
        "Failed attempts, including failures a retry later cleared (read from the retry "
        "logs). recovered: those followed by a finished video in the same project."
    ),
    "retries": "Failed attempts known only from a retry log (the row was retried in place).",
    "top_codes": (
        f"The {TOP_CODES} most frequent failure codes; reason is the code-shaped detail of a "
        "failed chat turn (why a render was refused before any Job existed), else empty. "
        "Anything that is not a short code is shown as other."
    ),
    "last_activity": (
        "Latest of: phone session use, phone identity seen, project updated, chat turn, Job "
        "created or finished. A Job's updated_at is not used (worker heartbeats move it)."
    ),
    "last_confirmed_result": "When the latest render that finished with a video settled.",
    "evidence": (
        f"full: every counted attempt is younger than {FULL_EVIDENCE_DAYS} days; "
        "partial_older_than_30d: some are older, and their tool receipts and approvals are "
        "purged; tombstone_only: only deleted projects remain; none: no attempts."
    ),
    "stage": (
        "How far a project got: opened, uploaded, chat, render (a render was attempted), "
        "video (one finished), or deleted."
    ),
    "limits": " ".join(LIMITS),
}


class TopCode(BaseModel):
    code: str
    reason: str
    count: int


class CreatorRow(BaseModel):
    user_id: str
    support_code: str
    account_type: AccountType
    signed_up_at: datetime | None
    last_activity_at: datetime | None
    bucket: str
    affected: str
    projects: int
    deleted_projects: int
    formats: list[str]
    attempts: dict[str, int]
    failed: int
    recovered: int
    refused_or_blocked: int
    no_video_projects: int
    in_progress: int
    finished_videos: int
    retries: int
    chat_errors_shown: int
    top_codes: list[TopCode]
    first_attempt_at: datetime | None
    last_attempt_at: datetime | None
    last_confirmed_result_at: datetime | None
    evidence: str


class Totals(BaseModel):
    accounts: int
    synthetic: int
    staff: int
    creators: int


class CreatorListOut(BaseModel):
    items: list[CreatorRow]
    next_cursor: str | None
    accounts_read: int
    totals: Totals
    definitions: dict[str, str]


class AttemptOut(BaseModel):
    kind: str
    status: str
    outcome: str
    code: str
    reason: str
    at: datetime | None
    settled_at: datetime | None
    retried: bool
    recovered: bool
    same_event: bool
    evidence: str
    ref: str


class ProjectOut(BaseModel):
    id: str
    source: Literal["thread", "plan_item", "job", "deleted_thread"]
    thread_id: str | None
    format: str
    created_at: datetime | None
    stage: str
    uploads: dict[str, int]
    messages: int
    last_confirmed_result_at: datetime | None
    attempts: list[AttemptOut]


class AccountOut(BaseModel):
    user_id: str
    email: str
    name: str
    auth_provider: str
    support_code: str
    account_type: AccountType
    signed_up_at: datetime | None


class CreatorDetailOut(BaseModel):
    account: AccountOut
    summary: CreatorRow
    library_uploads: dict[str, int]
    projects: list[ProjectOut]
    definitions: dict[str, str]


# ── cursor ──────────────────────────────────────────────────────────────────


def encode_cursor(created_at: datetime, user_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{user_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created_raw, id_raw = base64.urlsafe_b64decode(padded.encode()).decode().split("|", 1)
        created_at = datetime.fromisoformat(created_raw)
        if created_at.tzinfo is None:
            raise ValueError("naive cursor")
        return created_at, uuid.UUID(id_raw)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail="invalid_cursor") from exc


# ── reading ─────────────────────────────────────────────────────────────────


async def _begin_read_only(db: AsyncSession) -> None:
    # One consistent snapshot, Postgres itself refuses any write, and no read can hold the
    # database for long. Must be the transaction's first statement.
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    await db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))


def _timed_out(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "pgcode", None) == QUERY_CANCELED


def _account_type(user_id: uuid.UUID, staff: bool) -> AccountType:
    if user_id == SYNTHETIC_USER_ID:
        return "synthetic"
    return "staff" if staff else "creator"


async def _classified(
    db: AsyncSession, creators: dict[str, Creator]
) -> tuple[dict[str, Creator], dict]:
    raw = await read_raw(db, [uuid.UUID(uid) for uid in creators])
    classify(creators, raw)
    return creators, raw


def _row(c: Creator, account_type: AccountType, now: datetime) -> CreatorRow:
    s = summarize(c, now)
    codes = Counter((a.reason, a.detail) for a in s.failed)
    return CreatorRow(
        user_id=c.id,
        support_code=support_code(c.id),
        account_type=account_type,
        signed_up_at=c.signup,
        last_activity_at=s.last_seen,
        bucket=s.bucket,
        affected=s.affected,
        projects=s.projects,
        deleted_projects=s.deleted_projects,
        formats=s.formats,
        attempts={
            "chat": sum(a.kind == "chat_turn" for a in s.live),
            "render": sum(a.kind == "render" for a in s.live),
        },
        failed=len(s.failed),
        recovered=sum(a.recovered_later for a in s.failed),
        refused_or_blocked=s.refused_blocked,
        no_video_projects=s.no_video_projects,
        in_progress=s.in_progress,
        finished_videos=s.finished_videos,
        retries=s.retries,
        chat_errors_shown=c.chat_errors,
        top_codes=[
            TopCode(code=code, reason=reason, count=n)
            for (code, reason), n in sorted(codes.items(), key=lambda x: (-x[1], x[0]))[:TOP_CODES]
        ],
        first_attempt_at=s.first_attempt,
        last_attempt_at=s.last_attempt,
        last_confirmed_result_at=s.last_confirmed_result,
        evidence=s.evidence,
    )


@router.get("", response_model=CreatorListOut)
async def list_creators(
    db: Annotated[AsyncSession, Depends(get_db)],
    cursor: str | None = Query(default=None, max_length=256),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    bucket: str | None = Query(default=None, max_length=64),
    include_staff: bool = Query(default=False),
) -> CreatorListOut:
    """One row per account, newest signup first; see ``definitions`` in the response."""
    if bucket is not None and bucket not in dict(BUCKETS):
        raise HTTPException(status_code=422, detail="unknown_bucket")
    cursor_key = _decode_cursor(cursor) if cursor else None
    now = datetime.now(UTC)
    staff = is_staff(User.id)
    try:
        await _begin_read_only(db)
        totals = (
            await db.execute(
                select(
                    func.count(),
                    func.count().filter(User.id == SYNTHETIC_USER_ID),
                    func.count().filter(and_(User.id != SYNTHETIC_USER_ID, staff)),
                    func.count().filter(and_(User.id != SYNTHETIC_USER_ID, ~staff)),
                ).select_from(User)
            )
        ).one()
        page_query = select(User.id, User.created_at, User.auth_provider, staff.label("staff"))
        if not include_staff:
            page_query = page_query.where(User.id != SYNTHETIC_USER_ID, ~staff)
        if cursor_key is not None:
            page_query = page_query.where(tuple_(User.created_at, User.id) < cursor_key)
        fetched = (
            await db.execute(
                page_query.order_by(User.created_at.desc(), User.id.desc()).limit(limit + 1)
            )
        ).all()
        page = fetched[:limit]
        types = {str(r.id): _account_type(r.id, r.staff) for r in page}
        creators, _ = await _classified(
            db, {str(r.id): Creator(str(r.id), "", "", r.auth_provider, r.created_at) for r in page}
        )
    except DBAPIError as exc:
        if _timed_out(exc):
            raise HTTPException(status_code=504, detail="creator_list_timed_out") from exc
        raise
    finally:
        await db.rollback()

    rows = [_row(creators[str(r.id)], types[str(r.id)], now) for r in page]
    return CreatorListOut(
        items=[row for row in rows if bucket is None or row.bucket == bucket],
        next_cursor=(
            encode_cursor(page[-1].created_at, page[-1].id)
            if len(fetched) > limit and page
            else None
        ),
        accounts_read=len(page),
        totals=Totals(accounts=totals[0], synthetic=totals[1], staff=totals[2], creators=totals[3]),
        definitions=DEFINITIONS,
    )


# ── one account ─────────────────────────────────────────────────────────────


def _source(key: str) -> tuple[str, str | None]:
    if key.startswith("deleted:"):
        return "deleted_thread", key.removeprefix("deleted:")
    if key.startswith("item:"):
        return "plan_item", None
    if key.startswith("job:"):
        return "job", None
    return "thread", key


def _stage(source: str, attempts: list[Attempt], uploads: Counter, messages: int) -> str:
    if source == "deleted_thread":
        return "deleted"
    if any(a.kind == "render" and a.outcome == "success" for a in attempts):
        return "video"
    if any(a.kind == "render" for a in attempts):
        return "render"
    if any(a.kind == "chat_turn" for a in attempts) or messages:
        return "chat"
    if sum(uploads.values()):
        return "uploaded"
    return "opened"


def _attempt_out(a: Attempt, now: datetime) -> AttemptOut:
    return AttemptOut(
        kind=a.kind,
        status=a.status,
        outcome=a.outcome,
        code=a.reason,
        reason=a.detail,
        at=a.at,
        settled_at=a.settled,
        retried=a.from_retry_log,
        recovered=a.recovered_later,
        same_event=a.same_event,
        evidence="tombstone_only" if a.kind == "deleted_project" else evidence(a.at, now),
        ref=a.ref,
    )


def _projects(
    c: Creator, raw: dict, uploads: dict[str, Counter], now: datetime
) -> list[ProjectOut]:
    created: dict[str, datetime | None] = {str(r[0]): r[4] for r in raw["threads"]}
    created.update({f"item:{r[0]}": r[3] for r in raw["legacy_items"]})
    created.update({f"deleted:{r[0]}": r[2] for r in raw["deletions"]})
    messages = Counter()
    for tid, event_type, n in raw["events"]:
        if event_type == "user_message":
            messages[str(tid)] += n
    by_project: dict[str, list[Attempt]] = {key: [] for key in c.projects}
    for a in c.attempts:
        by_project.setdefault(a.project, []).append(a)

    out = []
    for key, attempts in by_project.items():
        attempts.sort(key=lambda a: (a.at or now, a.kind, a.ref))
        source, thread_id = _source(key)
        counts = uploads.get(key, Counter())
        out.append(
            ProjectOut(
                id=key,
                source=source,
                thread_id=thread_id,
                format=c.projects.get(key, "unknown"),
                created_at=created.get(key) or (attempts[0].at if attempts else None),
                stage=_stage(source, attempts, counts, messages[key]),
                uploads={kind: counts[kind] for kind in (*UPLOAD_KINDS, "song")},
                messages=messages[key],
                last_confirmed_result_at=max(
                    (
                        a.settled
                        for a in attempts
                        if a.kind == "render" and a.outcome == "success" and a.settled
                    ),
                    default=None,
                ),
                attempts=[_attempt_out(a, now) for a in attempts],
            )
        )
    out.sort(key=lambda p: (p.created_at is None, p.created_at or now, p.id))
    return out


@router.get("/{user_id}", response_model=CreatorDetailOut)
async def creator_detail(
    user_id: uuid.UUID, db: Annotated[AsyncSession, Depends(get_db)]
) -> CreatorDetailOut:
    """One account: who it is, its row from the list, and every project and attempt."""
    now = datetime.now(UTC)
    try:
        await _begin_read_only(db)
        user = (
            await db.execute(
                select(
                    User.id,
                    User.email,
                    User.name,
                    User.auth_provider,
                    User.created_at,
                    is_staff(User.id).label("staff"),
                ).where(User.id == user_id)
            )
        ).one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail="account_not_found")
        uid = str(user.id)
        creators, raw = await _classified(
            db,
            {uid: Creator(uid, user.email, user.name or "", user.auth_provider, user.created_at)},
        )
        uploads, library = await read_uploads(db, [user.id])
    except DBAPIError as exc:
        if _timed_out(exc):
            raise HTTPException(status_code=504, detail="creator_detail_timed_out") from exc
        raise
    finally:
        await db.rollback()

    c = creators[uid]
    account_type = _account_type(user.id, user.staff)
    return CreatorDetailOut(
        account=AccountOut(
            user_id=uid,
            email=c.email,
            name=c.name,
            auth_provider=c.auth_provider,
            support_code=support_code(uid),
            account_type=account_type,
            signed_up_at=c.signup,
        ),
        summary=_row(c, account_type, now),
        library_uploads={kind: library[uid][kind] for kind in UPLOAD_KINDS},
        projects=_projects(c, raw, uploads, now),
        definitions=DEFINITIONS,
    )
