"""GET /admin/creators and GET /admin/creators/{user_id} (KRI-1807), against real Postgres rows.

The list decides who is invited back, so a creator it drops, repeats or mixes up with someone
else is a person asked into the same broken path, or never asked at all.

Failure modes, written before the route (numbers are the plan's):
FM1  paging skips or repeats an account: the cursor compares on created_at alone (two signups
     in the same instant), or it pages by offset;
FM2  the totals block does not add up to the accounts table (a filter drops accounts silently);
FM3  either route answers without the admin token, with a wrong one, or with no key configured;
FM4  a malformed cursor, a page size out of range or an unknown bucket is accepted;
FM5  a signup that lands between two page reads makes the walk skip or repeat someone;
FM6  a render refused before any Job exists loses its reason (turn.error.reason, else
     error.outcome; KRI-1692), so the blocker reads as a generic dispatch failure;
FM7  one creator's projects, turns or jobs appear under another (a read not scoped to the
     page's ids, or a map keyed wrong), with two accounts whose records look alike;
FM8  an account with no activity at all has no row (an inner join drops quiet accounts);
FM9  render history is read through the thread's active_job_id pointer, so a failed Job the
     pointer has moved past disappears;
FM10 several projects, a retried failure and a later recovery are not each visible on the
     detail route;
FM11 a deleted project vanishes, or shows anything beyond the fact that it was deleted;
FM12 an unknown or malformed account id answers anything but 404 / 422;
FM13 a worker heartbeat (jobs.updated_at) makes an idle creator look active;
FM14 creator text (chat, titles, file names, error messages, feedback notes, free-text
     reasons) reaches a response; the list also never carries an email or a name.

Signups are dated inside a far-past window unique to each test, and each test reads only the
accounts it seeded, so rows other tests leave on the shared database never enter an assertion.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.auth import SYNTHETIC_USER_ID
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.main import app
from app.models import (
    ContentPlan,
    CreationThread,
    CreationThreadDeletion,
    CreationThreadEvent,
    CreatorAgentTurn,
    InternalAccountGrant,
    Job,
    MediaAsset,
    MobileSession,
    Persona,
    PlanItem,
    User,
    VideoFeedback,
)

TOKEN = "kri-1807-test-admin-token"
SECRET = "SECRETCHATWORDXYZ"
# The name gets its own marker: the report script's leak test scans every account's name for
# SECRET, so a run that dies before cleanup must not leave SECRET in a name.
NAME = "PRIVATENAMEMARKERXYZ"
NOW = datetime.now(UTC).replace(microsecond=0)
RECENT = NOW - timedelta(days=3)
MAX_ID = uuid.UUID(int=(1 << 128) - 1)


# ── seeding ──────────────────────────────────────────────────────────────────


def window() -> datetime:
    """A signup instant far in the past and unique to the calling test."""
    return datetime(1300, 1, 1, tzinfo=UTC) + timedelta(days=uuid.uuid4().int % 150_000)


def account(signed_up: datetime, *, name: str | None = None, user_id=None) -> uuid.UUID:
    user_id = user_id or uuid.uuid4()
    with sync_session() as db:
        db.add(
            User(
                id=user_id,
                email=f"kri1807-{user_id.hex[:12]}@creators.test",
                name=name,
                created_at=signed_up,
            )
        )
        db.commit()
    return user_id


def make_staff(owner: uuid.UUID) -> None:
    with sync_session() as db:
        db.add(
            InternalAccountGrant(
                creator_id=owner, status="active", granted_by="test", idempotency_key=owner.hex
            )
        )
        db.commit()


def phone_session(owner: uuid.UUID, *, at: datetime) -> None:
    with sync_session() as db:
        db.add(
            MobileSession(
                user_id=owner,
                token_hash=uuid.uuid4().hex,
                family_id=uuid.uuid4(),
                provider="apple",
                expires_at=NOW + timedelta(days=30),
                created_at=at,
                last_used_at=at,
            )
        )
        db.commit()


def project(
    owner: uuid.UUID,
    *,
    media: tuple[str, ...] = ("video",),
    messages: int = 0,
    fmt: str = "montage",
    at: datetime = RECENT,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A chat project: thread + its plan item, with `messages` creator messages."""
    thread_id, item_id = uuid.uuid4(), uuid.uuid4()
    with sync_session() as db:
        persona = db.scalar(select(Persona.id).where(Persona.user_id == owner))
        if persona is None:
            persona = uuid.uuid4()
            db.add(Persona(id=persona, user_id=owner, persona_status="ready", persona={}))
            db.flush()
        plan_id = uuid.uuid4()
        db.add(ContentPlan(id=plan_id, user_id=owner, persona_id=persona))
        db.flush()
        db.add(
            PlanItem(
                id=item_id,
                content_plan_id=plan_id,
                position=1,
                idea=SECRET,
                edit_format=fmt,
                item_status="awaiting_clips",
            )
        )
        db.flush()
        entries = [
            {
                "media_id": f"m{i}",
                "kind": "audio" if kind == "song" else kind,
                **({"role": "song"} if kind == "song" else {}),
                "filename": f"{SECRET}.mov",
                "content_type": "video/quicktime",
                "_path": f"raw/{SECRET}",
            }
            for i, kind in enumerate(media)
        ]
        db.add(
            CreationThread(
                id=thread_id,
                creator_id=owner,
                runtime_version=2,
                content_plan_id=plan_id,
                active_plan_item_id=item_id,
                title=SECRET,
                state={
                    "media": entries,
                    "media_count": len(entries),
                    "edit_format": fmt,
                    "note": SECRET,
                },
                created_at=at,
                updated_at=at,
            )
        )
        db.commit()
    for _ in range(messages):
        event(thread_id, "user_message", at=at)
    return thread_id, item_id


def event(thread_id: uuid.UUID, event_type: str, *, at: datetime) -> uuid.UUID:
    with sync_session() as db:
        last = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == thread_id
            )
        )
        n = 0 if last is None else int(last) + 1
        row = CreationThreadEvent(
            thread_id=thread_id,
            sequence=n,
            revision=n,
            role="user" if event_type == "user_message" else "assistant",
            event_type=event_type,
            content=SECRET,
            payload={"text": SECRET},
            created_at=at,
        )
        db.add(row)
        db.commit()
        return row.id


def turn(
    thread_id: uuid.UUID,
    status: str,
    *,
    at: datetime,
    error: dict | None = None,
    plan: dict | None = None,
) -> uuid.UUID:
    source = event(thread_id, "user_message", at=at)
    turn_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            CreatorAgentTurn(
                id=turn_id,
                thread_id=thread_id,
                source_event_id=source,
                client_event_id=f"t-{uuid.uuid4().hex}",
                request_digest=uuid.uuid4().hex,
                status=status,
                error=error,
                plan_json=plan or {"reply": SECRET},
                created_at=at,
                completed_at=at,
            )
        )
        db.commit()
    return turn_id


def job(
    owner: uuid.UUID,
    status: str,
    *,
    at: datetime,
    item: uuid.UUID | None = None,
    reason: str | None = None,
    cleared: list[dict] | None = None,
    finished: datetime | None = None,
    heartbeat: datetime | None = None,
) -> uuid.UUID:
    job_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            Job(
                id=job_id,
                user_id=owner,
                status=status,
                job_type="default",
                mode="generative",
                raw_storage_path=f"raw/{SECRET}.mp4",
                error_detail=SECRET,
                failure_reason=reason,
                content_plan_item_id=item,
                assembly_plan={"cleared_failures": cleared, "note": SECRET}
                if cleared
                else {"note": SECRET},
                created_at=at,
                finished_at=finished,
                updated_at=heartbeat or finished or at,
            )
        )
        db.commit()
    return job_id


def point_thread_at(thread_id: uuid.UUID, job_id: uuid.UUID) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        thread.active_job_id = job_id
        updated = thread.updated_at
        db.commit()
        # The pointer write bumps updated_at; keep the project's own last-touched time.
        thread = db.get(CreationThread, thread_id)
        thread.updated_at = updated
        db.commit()


def deleted_project(owner: uuid.UUID, *, at: datetime = RECENT) -> uuid.UUID:
    thread_id = uuid.uuid4()
    with sync_session() as db:
        db.add(CreationThreadDeletion(thread_id=thread_id, creator_id=owner, created_at=at))
        db.commit()
    return thread_id


async def cleanup(*owners: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        # Jobs reference users without a cascade; plan items reference jobs back.
        await db.execute(
            CreationThread.__table__.update()
            .where(CreationThread.creator_id.in_(owners))
            .values(active_job_id=None)
        )
        await db.execute(delete(VideoFeedback).where(VideoFeedback.user_id.in_(owners)))
        await db.execute(delete(Job).where(Job.user_id.in_(owners)))
        await db.execute(delete(User).where(User.id.in_(owners)))
        await db.commit()


# ── calling ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch):
    monkeypatch.setattr(settings, "admin_api_key", TOKEN)


def get(path: str, *, token: str | None = TOKEN, **params):
    headers = {"X-Admin-Token": token} if token else {}
    try:
        with TestClient(app) as client:
            return client.get(path, headers=headers, params=params)
    finally:
        async_engine.sync_engine.dispose(close=False)


def ok(path: str, **params) -> dict:
    response = get(path, **params)
    assert response.status_code == 200, response.text
    return response.json()


def walk(start: datetime, end: datetime, *, limit: int, between=None, **params) -> list[dict]:
    """Rows signed up in [start, end], newest first, read page by page from just above `end`.

    `between(page_number)` runs after each page is read, before the next one.
    """
    from app.routes.admin_creators import encode_cursor  # noqa: PLC0415

    cursor, rows, pages = encode_cursor(end + timedelta(microseconds=1), MAX_ID), [], 0
    while cursor:
        body = ok("/admin/creators", cursor=cursor, limit=limit, **params)
        assert len(body["items"]) <= limit
        pages += 1
        for row in body["items"]:
            signed_up = datetime.fromisoformat(row["signed_up_at"])
            if signed_up < start:
                return rows
            rows.append(row)
        cursor = body["next_cursor"]
        if between:
            between(pages)
    return rows


def row_of(rows: list[dict], owner: uuid.UUID) -> dict:
    matches = [r for r in rows if r["user_id"] == str(owner)]
    assert len(matches) == 1, (owner, matches)
    return matches[0]


def detail(owner: uuid.UUID) -> dict:
    return ok(f"/admin/creators/{owner}")


def at(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


# ── tests ────────────────────────────────────────────────────────────────────


async def test_fm1_fm5_every_account_once_across_pages_even_with_a_signup_mid_walk(admin):
    base = window()
    tie = base + timedelta(hours=3)
    seeded = [
        account(base),
        account(base + timedelta(hours=1)),
        # Two signups in the same instant: the page boundary falls between them.
        account(tie, user_id=uuid.UUID(int=uuid.uuid4().int & ~(1 << 127))),
        account(tie, user_id=uuid.UUID(int=uuid.uuid4().int | (1 << 127))),
        account(base + timedelta(hours=4)),
    ]
    late: list[uuid.UUID] = []

    def signups_arrive(page: int) -> None:
        if page == 1:
            # One lands above the cursor (newer than everything read), one below it.
            late.append(account(base + timedelta(hours=9)))
            late.append(account(base + timedelta(minutes=30)))

    try:
        rows = walk(base, base + timedelta(hours=5), limit=2, between=signups_arrive)
        ids = [r["user_id"] for r in rows]
        assert len(ids) == len(set(ids)), "an account was repeated"
        expected = sorted(
            [(base + timedelta(hours=h), u) for h, u in ((0, seeded[0]), (1, seeded[1]))]
            + [(tie, seeded[2]), (tie, seeded[3])]
            + [(base + timedelta(hours=4), seeded[4]), (base + timedelta(minutes=30), late[1])],
            reverse=True,
        )
        # Newest signup first, ties broken by id; the one below the cursor is not skipped,
        # the one above it is outside this walk (it would head the next one).
        assert ids == [str(u) for _, u in expected]
        assert str(late[0]) not in ids
    finally:
        await cleanup(*seeded, *late)


async def test_fm2_totals_reconcile_with_the_accounts_table_and_staff_stay_out(admin):
    base = window()
    creator, staff = account(base), account(base + timedelta(hours=1))
    make_staff(staff)
    try:
        body = ok("/admin/creators", limit=1)
        totals = body["totals"]
        with sync_session() as db:
            users = db.scalar(select(func.count()).select_from(User))
            synthetic = db.scalar(
                select(func.count()).select_from(User).where(User.id == SYNTHETIC_USER_ID)
            )
        assert totals["accounts"] == users
        assert totals["accounts"] == totals["synthetic"] + totals["staff"] + totals["creators"]
        assert totals["synthetic"] == synthetic
        assert totals["staff"] >= 1

        rows = walk(base, base + timedelta(hours=1), limit=50)
        assert [r["user_id"] for r in rows] == [str(creator)]
        rows = walk(base, base + timedelta(hours=1), limit=50, include_staff="true")
        assert [(r["user_id"], r["account_type"]) for r in rows] == [
            (str(staff), "staff"),
            (str(creator), "creator"),
        ]
        assert set(body["definitions"]) >= {"accounts", "bucket", "evidence", "limits", "order"}
    finally:
        await cleanup(creator, staff)


def test_fm3_both_routes_need_the_admin_token(admin, monkeypatch):
    some = f"/admin/creators/{uuid.uuid4()}"
    for path in ("/admin/creators", some):
        assert get(path, token=None).status_code == 422
        assert get(path, token="wrong").status_code == 401
    monkeypatch.setattr(settings, "admin_api_key", "")
    for path in ("/admin/creators", some):
        assert get(path).status_code == 503


def test_fm4_bad_cursor_page_size_and_bucket_are_refused(admin):
    for params in (
        {"cursor": "not a cursor!"},
        {"cursor": "bm90LWEtZGF0ZXxub3QtYW4taWQ"},  # base64 of "not-a-date|not-an-id"
        {"limit": 0},
        {"limit": 201},
        {"bucket": "everyone_happy"},
    ):
        assert get("/admin/creators", **params).status_code == 422, params


async def test_fm6_a_render_refused_before_any_job_keeps_its_reason(admin):
    base = window()
    owner = account(base)
    thread, _ = project(owner, messages=1, fmt="talking")
    turn(
        thread,
        "failed",
        at=RECENT,
        error={
            "code": "render_dispatch_failed",
            "outcome": "speech_cleanup_unavailable_on_phone",
            "recovery": "ask_user",
        },
    )
    turn(
        thread,
        "failed",
        at=RECENT + timedelta(minutes=5),
        error={
            "code": "render_dispatch_failed",
            "outcome": "publish_failed",
            "reason": "subtitled_clip_count_unsupported",
        },
    )
    try:
        row = row_of(walk(base, base, limit=10), owner)
        assert row["bucket"] == "failed_unrecovered"
        assert sorted((c["code"], c["reason"], c["count"]) for c in row["top_codes"]) == [
            ("render_dispatch_failed", "speech_cleanup_unavailable_on_phone", 1),
            ("render_dispatch_failed", "subtitled_clip_count_unsupported", 1),
        ]
        attempts = detail(owner)["projects"][0]["attempts"]
        assert [(a["kind"], a["outcome"], a["code"], a["reason"]) for a in attempts] == [
            (
                "chat_turn",
                "failed",
                "render_dispatch_failed",
                "speech_cleanup_unavailable_on_phone",
            ),
            ("chat_turn", "failed", "render_dispatch_failed", "subtitled_clip_count_unsupported"),
        ]
    finally:
        await cleanup(owner)


async def test_fm7_one_creators_records_never_appear_under_another(admin):
    base = window()
    a, b = account(base), account(base + timedelta(hours=1))
    a_ids: set[str] = set()
    b_ids: set[str] = set()
    for owner, ids, projects in ((a, a_ids, 2), (b, b_ids, 1)):
        for _ in range(projects):
            thread, item = project(owner, messages=1)
            ids.add(str(thread))
            ids.add(str(turn(thread, "completed", at=RECENT)))
            ids.add(str(job(owner, "processing_failed", at=RECENT, item=item, reason="render_oom")))
    try:
        both = walk(base, base + timedelta(hours=1), limit=2)
        row_a, row_b = row_of(both, a), row_of(both, b)
        assert (row_a["projects"], row_a["failed"], row_a["attempts"]) == (
            2,
            2,
            {"chat": 2, "render": 2},
        )
        assert (row_b["projects"], row_b["failed"], row_b["attempts"]) == (
            1,
            1,
            {"chat": 1, "render": 1},
        )
        # A page holding only A reads the same row for A.
        alone = walk(base, base, limit=1)
        assert row_of(alone, a) == row_a

        for owner, mine, theirs in ((a, a_ids, b_ids), (b, b_ids, a_ids)):
            body = detail(owner)
            assert body["account"]["user_id"] == str(owner)
            seen = {p["thread_id"] for p in body["projects"]} | {
                x["ref"] for p in body["projects"] for x in p["attempts"]
            }
            assert seen <= mine
            assert not seen & theirs
    finally:
        await cleanup(a, b)


async def test_fm8_an_account_with_no_activity_still_has_a_row(admin):
    base = window()
    quiet = account(base)
    try:
        row = row_of(walk(base, base, limit=10), quiet)
        assert (row["bucket"], row["affected"], row["projects"], row["last_activity_at"]) == (
            "no_activity",
            "no",
            0,
            None,
        )
        assert detail(quiet)["projects"] == []
    finally:
        await cleanup(quiet)


async def test_fm9_render_history_survives_the_current_job_pointer_moving_on(admin):
    base = window()
    owner = account(base)
    thread, item = project(owner, messages=1)
    failed = job(owner, "processing_failed", at=RECENT, item=item, reason="user_clip_unusable")
    newer = job(
        owner,
        "variants_ready",
        at=RECENT + timedelta(hours=1),
        item=item,
        finished=RECENT + timedelta(hours=2),
    )
    point_thread_at(thread, newer)
    try:
        projects = detail(owner)["projects"]
        assert [p["thread_id"] for p in projects] == [str(thread)]
        renders = [
            (x["ref"], x["outcome"], x["code"], x["recovered"])
            for x in projects[0]["attempts"]
            if x["kind"] == "render"
        ]
        assert renders == [
            (str(failed), "failed", "user_clip_unusable", True),
            (str(newer), "success", "", False),
        ]
        assert at(projects[0]["last_confirmed_result_at"]) == RECENT + timedelta(hours=2)
        assert projects[0]["stage"] == "video"
        row = row_of(walk(base, base, limit=10), owner)
        assert (row["bucket"], row["recovered"]) == ("failed_recovered", 1)
    finally:
        await cleanup(owner)


async def test_fm10_projects_retries_and_recovery_each_show_on_the_detail(admin):
    base = window()
    owner = account(base)
    talk, _ = project(owner, messages=1, fmt="talking", media=("video", "video", "song"))
    turn(
        talk,
        "failed",
        at=RECENT,
        error={"code": "plan_ai_timeout"},
        plan={
            "diagnostics": {
                "cleared_failures": [
                    {"reason": "plan_ai_timeout", "at": (RECENT - timedelta(hours=1)).isoformat()}
                ]
            }
        },
    )
    montage, item = project(owner, messages=1, at=RECENT + timedelta(minutes=1))
    job(owner, "processing_failed", at=RECENT, item=item, reason="render_oom")
    job(
        owner,
        "variants_ready",
        at=RECENT + timedelta(hours=1),
        item=item,
        finished=RECENT + timedelta(hours=2),
        cleared=[{"reason": "export_failed", "at": (RECENT + timedelta(minutes=30)).isoformat()}],
    )
    try:
        body = detail(owner)
        by_thread = {p["thread_id"]: p for p in body["projects"]}
        assert set(by_thread) == {str(talk), str(montage)}

        t = by_thread[str(talk)]
        assert (t["format"], t["stage"], t["uploads"]) == (
            "talking",
            "chat",
            {"video": 2, "image": 0, "audio": 1, "song": 1},
        )
        assert [(x["outcome"], x["code"], x["retried"], x["recovered"]) for x in t["attempts"]] == [
            ("failed", "plan_ai_timeout", True, False),
            ("failed", "plan_ai_timeout", False, False),
        ]
        assert t["last_confirmed_result_at"] is None

        m = by_thread[str(montage)]
        assert (m["format"], m["stage"]) == ("montage", "video")
        assert sorted(
            (x["outcome"], x["code"], x["retried"], x["recovered"]) for x in m["attempts"]
        ) == [
            ("failed", "export_failed", True, True),
            ("failed", "render_oom", False, True),
            ("success", "", False, False),
        ]

        row = row_of(walk(base, base, limit=10), owner)
        assert (row["bucket"], row["failed"], row["recovered"], row["retries"]) == (
            "failed_unrecovered",
            4,
            2,
            2,
        )
        assert row["formats"] == ["montage", "talking"]
        assert at(row["last_confirmed_result_at"]) == RECENT + timedelta(hours=2)
        assert body["summary"] == row
    finally:
        await cleanup(owner)


async def test_fm11_a_deleted_project_shows_as_deleted_and_nothing_else(admin):
    base = window()
    owner = account(base)
    gone = deleted_project(owner)
    try:
        row = row_of(walk(base, base, limit=10), owner)
        assert (row["bucket"], row["deleted_projects"], row["projects"]) == (
            "deleted_projects_only",
            1,
            0,
        )
        (only,) = detail(owner)["projects"]
        assert only == {
            "id": f"deleted:{gone}",
            "source": "deleted_thread",
            "thread_id": str(gone),
            "format": "unknown",
            "created_at": only["created_at"],
            "stage": "deleted",
            "uploads": {"video": 0, "image": 0, "audio": 0, "song": 0},
            "messages": 0,
            "last_confirmed_result_at": None,
            "attempts": [
                {
                    "kind": "deleted_project",
                    "status": "",
                    "outcome": "deleted",
                    "code": "",
                    "reason": "",
                    "at": only["attempts"][0]["at"],
                    "settled_at": None,
                    "retried": False,
                    "recovered": False,
                    "same_event": False,
                    "evidence": "tombstone_only",
                    "ref": str(gone),
                }
            ],
        }
    finally:
        await cleanup(owner)


def test_fm12_unknown_or_malformed_account_id(admin):
    assert get(f"/admin/creators/{uuid.uuid4()}").status_code == 404
    assert get("/admin/creators/not-a-uuid").status_code == 422


async def test_fm13_a_worker_heartbeat_does_not_make_an_idle_creator_look_active(admin):
    base = window()
    owner = account(base)
    long_ago = NOW - timedelta(days=20)
    phone_session(owner, at=long_ago - timedelta(days=1))
    job(owner, "processing", at=long_ago, heartbeat=NOW)
    try:
        row = row_of(walk(base, base, limit=10), owner)
        assert at(row["last_activity_at"]) == long_ago
        assert row["bucket"] == "only_in_progress"
    finally:
        await cleanup(owner)


async def test_fm14_no_creator_text_reaches_a_response(admin):
    base = window()
    owner = account(base, name=f"Name {NAME}")
    phone_session(owner, at=RECENT)
    thread, item = project(owner, messages=2, media=("video", "image"))
    event(thread, "assistant_render_failed", at=RECENT)
    turn(
        thread,
        "failed",
        at=RECENT,
        error={"code": f"A {SECRET} sentence", "reason": f"{SECRET} why", "error_message": SECRET},
        plan={
            "reply": SECRET,
            "diagnostics": {"cleared_failures": [{"reason": f"{SECRET} retry", "at": "bad"}]},
        },
    )
    turn(thread, "completed", at=RECENT, plan={"reply": SECRET, "say": [SECRET]})
    failed = job(owner, "processing_failed", at=RECENT, item=item, reason=f"Bad {SECRET}.mp4")
    done = job(
        owner,
        "variants_ready",
        at=RECENT + timedelta(hours=1),
        item=item,
        cleared=[{"reason": f"{SECRET}!", "at": RECENT.isoformat()}],
    )
    deleted_project(owner)
    with sync_session() as db:
        db.add(VideoFeedback(user_id=owner, job_id=done, signal="down", note=SECRET))
        db.add(
            MediaAsset(
                user_id=owner,
                kind="video",
                metadata_json={"filename": SECRET},
                creator_context={"note": SECRET},
            )
        )
        db.commit()
    try:
        listed = get("/admin/creators", cursor=_cursor_above(base), limit=5).text
        assert str(owner) in listed
        assert SECRET not in listed
        assert "@creators.test" not in listed
        assert NAME not in listed

        body = detail(owner)
        assert body["account"]["name"] == f"Name {NAME}"
        assert body["account"]["email"].endswith("@creators.test")
        body["account"]["name"] = body["account"]["email"] = ""
        assert SECRET not in json.dumps(body)
        assert NAME not in json.dumps(body)
        assert "@creators.test" not in json.dumps(body)
        codes = {
            x["code"] for p in body["projects"] for x in p["attempts"] if x["outcome"] == "failed"
        }
        assert "other" in codes
        assert {x["reason"] for p in body["projects"] for x in p["attempts"]} <= {"", "other"}
        assert body["library_uploads"] == {"video": 1, "image": 0, "audio": 0}
        assert str(failed) in {x["ref"] for p in body["projects"] for x in p["attempts"]}
    finally:
        await cleanup(owner)


def _cursor_above(moment: datetime) -> str:
    from app.routes.admin_creators import encode_cursor  # noqa: PLC0415

    return encode_cursor(moment + timedelta(microseconds=1), MAX_ID)
