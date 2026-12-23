"""POST /me/client-stage-events against a real Postgres (KRI-1810).

What the phone saw at each stage (send, progress, recovery, save) as codes only. These tests
cover the server half of the failure list in docs/runbooks/client-stage-events.md: a retry
never doubles a row, another creator's chat never accepts one, a deleted chat never gets one
back, the vocabulary is closed, only the iPhone app may write, the switch hides the route, the
limit is per creator, and the rows leave with their chat, their account and after 30 days.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.auth import is_native_client
from app.config import settings
from app.database import sync_engine
from app.main import app
from tests.postgres_required import postgres_required

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT event_id FROM client_stage_events LIMIT 0"))
except (OperationalError, OSError) as exc:
    if postgres_required():
        raise
    pytest.skip(f"migrated test Postgres not reachable: {exc!r}", allow_module_level=True)

URL = "/me/client-stage-events"
PHONE_TIME = "2020-01-01T08:00:00Z"


@pytest.fixture(autouse=True)
def _phone_and_switch(monkeypatch):
    monkeypatch.setattr(settings, "client_stage_events_enabled", True)
    app.dependency_overrides[is_native_client] = lambda: True
    yield
    app.dependency_overrides.pop(is_native_client, None)


def _make_user(label: str) -> uuid.UUID:
    user_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, email) VALUES (:id, :email)"),
            {"id": user_id, "email": f"stage-{label}-{user_id}@test.local"},
        )
    return user_id


def _make_thread(owner: uuid.UUID) -> uuid.UUID:
    thread_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO creation_threads (id, creator_id) VALUES (:id, :owner)"),
            {"id": thread_id, "owner": owner},
        )
    return thread_id


def _make_job(owner: uuid.UUID) -> uuid.UUID:
    job_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (id, user_id, status, job_type, raw_storage_path) "
                "VALUES (:id, :owner, 'done', 'generative', :path)"
            ),
            {"id": job_id, "owner": owner, "path": f"users/{owner}/generative/raw.mp4"},
        )
    return job_id


@pytest.fixture
def world():
    creator = _make_user("creator")
    other = _make_user("other")
    worlds = {
        "creator": creator,
        "other": other,
        "thread": _make_thread(creator),
        "other_thread": _make_thread(other),
        "job": _make_job(creator),
        "other_job": _make_job(other),
    }
    yield worlds
    with sync_engine.begin() as conn:
        for owner in (creator, other):
            conn.execute(text("DELETE FROM jobs WHERE user_id = :id"), {"id": owner})
            conn.execute(text("DELETE FROM creation_threads WHERE creator_id = :id"), {"id": owner})
            conn.execute(
                text("DELETE FROM creation_thread_deletions WHERE creator_id = :id"), {"id": owner}
            )
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner})


def _event(**overrides) -> dict:
    event = {
        "event_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()).upper(),
        "stage": "submit",
        "code": "tapped",
        "client_build": "1912",
        "client_version": "1.4",
        "occurred_at": PHONE_TIME,
        "elapsed_ms": 0,
        "seq": 0,
    }
    event.update(
        {
            key: str(value) if isinstance(value, uuid.UUID) else value
            for key, value in overrides.items()
        }
    )
    return event


def _headers(user_id: uuid.UUID) -> dict[str, str]:
    return {"X-User-Id": str(user_id), "Authorization": f"Bearer {settings.internal_api_key}"}


async def _post(
    user_id: uuid.UUID, events: list[dict] | None = None, *, content: bytes | None = None
):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        if content is not None:
            return await client.post(
                URL,
                headers={**_headers(user_id), "Content-Type": "application/json"},
                content=content,
            )
        return await client.post(URL, headers=_headers(user_id), json={"events": events})


def _rows(owner: uuid.UUID) -> list:
    with sync_engine.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT event_id, attempt_id, stage, code, thread_id, job_id, client_build, "
                    "client_version, occurred_at, received_at, elapsed_ms, seq, http_status "
                    "FROM client_stage_events WHERE owner_id = :owner ORDER BY seq"
                ),
                {"owner": owner},
            )
        )


async def test_a_failed_send_is_stored_once_with_the_servers_time_beside_the_phones(world) -> None:
    creator, thread = world["creator"], world["thread"]
    attempt = str(uuid.uuid4()).upper()
    tapped = _event(attempt_id=attempt, thread_id=thread)
    not_sent = _event(
        attempt_id=attempt, thread_id=thread, code="not_sent_local", elapsed_ms=1200, seq=1
    )

    response = await _post(creator, [tapped, not_sent])

    assert response.status_code == 204
    rows = _rows(creator)
    assert [(r.stage, r.code, r.seq, r.elapsed_ms) for r in rows] == [
        ("submit", "tapped", 0, 0),
        ("submit", "not_sent_local", 1, 1200),
    ]
    # The attempt id keeps the phone's spelling: it joins to the turn's client_event_id text.
    assert {r.attempt_id for r in rows} == {attempt}
    assert {r.thread_id for r in rows} == {thread}
    assert {(r.client_build, r.client_version) for r in rows} == {("1912", "1.4")}
    # The phone's clock is kept as it said; the server's own clock is stored beside it.
    assert {r.occurred_at for r in rows} == {datetime(2020, 1, 1, 8, tzinfo=UTC)}
    assert all(datetime.now(UTC) - r.received_at < timedelta(minutes=5) for r in rows)


async def test_a_batch_sent_twice_stores_each_event_once(world) -> None:
    creator, job = world["creator"], world["job"]
    tapped = _event(stage="save", code="tapped", job_id=job)
    denied = _event(stage="save", code="permission_denied", job_id=job, seq=1)

    assert (await _post(creator, [tapped, denied])).status_code == 204
    # An offline retry re-sends the same batch, and a batch can repeat its own event.
    assert (await _post(creator, [tapped, denied, denied])).status_code == 204

    assert [(r.code, r.job_id) for r in _rows(creator)] == [
        ("tapped", job),
        ("permission_denied", job),
    ]


async def test_another_creators_same_event_id_is_kept_as_their_own(world) -> None:
    shared = _event()

    assert (await _post(world["creator"], [shared])).status_code == 204
    assert (await _post(world["other"], [shared])).status_code == 204

    assert len(_rows(world["creator"])) == 1
    assert len(_rows(world["other"])) == 1


async def test_events_for_another_creators_chat_or_video_are_dropped(world) -> None:
    creator = world["creator"]
    own = _event(thread_id=world["thread"], code="accepted")
    foreign_chat = _event(thread_id=world["other_thread"], seq=1)
    foreign_video = _event(stage="save", code="saved", job_id=world["other_job"], seq=2)

    response = await _post(creator, [own, foreign_chat, foreign_video])

    assert response.status_code == 204
    assert [r.code for r in _rows(creator)] == ["accepted"]
    with sync_engine.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM client_stage_events WHERE thread_id = :t OR job_id = :j"
                ),
                {"t": world["other_thread"], "j": world["other_job"]},
            )
            == 0
        )


async def test_events_for_a_deleted_or_unknown_chat_are_dropped(world) -> None:
    creator, thread = world["creator"], world["thread"]
    with sync_engine.begin() as conn:
        conn.execute(text("DELETE FROM creation_threads WHERE id = :id"), {"id": thread})
        conn.execute(
            text("INSERT INTO creation_thread_deletions (thread_id, creator_id) VALUES (:t, :c)"),
            {"t": thread, "c": creator},
        )

    response = await _post(
        creator,
        [
            _event(thread_id=thread),
            _event(thread_id=uuid.uuid4(), seq=1),
            _event(stage="save", code="saved", job_id=uuid.uuid4(), seq=2),
        ],
    )

    assert response.status_code == 204
    assert _rows(creator) == []


async def test_a_chat_deleted_while_its_batch_is_stored_does_not_come_back(world) -> None:
    """A deletion in flight when the batch arrives: the batch waits for it, then drops the event."""

    creator, thread = world["creator"], world["thread"]
    with sync_engine.connect() as deleter:
        deleting = deleter.begin()
        deleter.execute(text("DELETE FROM creation_threads WHERE id = :id"), {"id": thread})

        request = asyncio.create_task(_post(creator, [_event(thread_id=thread)]))
        await _until_a_query_waits_on_a_lock(request)
        deleting.commit()
        response = await request

    assert response.status_code == 204
    assert _rows(creator) == []


async def _until_a_query_waits_on_a_lock(request: asyncio.Task) -> None:
    for _ in range(200):
        if request.done():
            return
        with sync_engine.connect() as conn:
            waiting = conn.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                    "AND (query ILIKE '%FROM creation_threads%FOR KEY SHARE%' "
                    "OR query ILIKE '%INSERT INTO client_stage_events%')"
                )
            )
        if waiting:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the batch never waited on the deleted chat's row lock")


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"message": "make it pop"}, id="free-text-field"),
        pytest.param({"code": "make_it_pop"}, id="unknown-code"),
        pytest.param({"stage": "save", "code": "not_sent_local"}, id="code-from-another-stage"),
        pytest.param({"occurred_at": "2020-01-01T08:00:00"}, id="phone-time-without-zone"),
    ],
)
async def test_one_event_outside_the_vocabulary_refuses_the_whole_batch(world, bad) -> None:
    creator = world["creator"]

    response = await _post(creator, [_event(), _event(seq=1, **bad)])

    assert response.status_code == 422
    assert _rows(creator) == []


async def test_more_than_twenty_events_or_sixteen_kilobytes_are_refused(world) -> None:
    creator = world["creator"]

    too_many = await _post(creator, [_event(seq=i) for i in range(21)])
    oversized = await _post(creator, content=b'{"events": [' + b" " * 16400 + b"]}")

    assert too_many.status_code == 422
    assert oversized.status_code == 413
    assert _rows(creator) == []


async def test_the_web_app_cannot_write_phone_events(world) -> None:
    app.dependency_overrides[is_native_client] = lambda: False

    response = await _post(world["creator"], [_event()])

    assert response.status_code == 403
    assert _rows(world["creator"]) == []


async def test_the_switch_off_hides_the_route_and_the_capability(world, monkeypatch) -> None:
    creator = world["creator"]

    async def offered() -> bool:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            capabilities = await c.get("/creation-threads/capabilities", headers=_headers(creator))
        assert capabilities.status_code == 200
        return capabilities.json()["client_stage_events"]

    assert await offered() is True
    app.dependency_overrides[is_native_client] = lambda: False
    assert await offered() is False
    app.dependency_overrides[is_native_client] = lambda: True

    monkeypatch.setattr(settings, "client_stage_events_enabled", False)
    assert await offered() is False
    response = await _post(creator, [_event()])
    assert response.status_code == 404
    assert _rows(creator) == []


async def test_the_rate_limit_counts_each_creator_on_their_own(world) -> None:
    """Creators behind one carrier address share an IP; the limit is keyed by account."""

    creator, other = world["creator"], world["other"]
    statuses = [(await _post(creator, [_event(seq=i)])).status_code for i in range(61)]

    assert statuses[:60] == [204] * 60
    assert statuses[60] == 429
    assert (await _post(other, [_event()])).status_code == 204


async def test_events_leave_with_their_chat_their_video_and_their_account(world) -> None:
    creator = world["creator"]
    thread, job = world["thread"], world["job"]
    response = await _post(
        creator,
        [
            _event(thread_id=thread),
            _event(stage="save", code="saved", job_id=job, seq=1),
            _event(stage="recovery", code="reconnect_tapped", seq=2),
        ],
    )
    assert response.status_code == 204
    assert len(_rows(creator)) == 3

    with sync_engine.begin() as conn:
        conn.execute(text("DELETE FROM creation_threads WHERE id = :id"), {"id": thread})
        conn.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})
    assert [r.code for r in _rows(creator)] == ["reconnect_tapped"]

    with sync_engine.begin() as conn:
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": creator})
    assert _rows(creator) == []


def test_the_daily_sweep_removes_rows_received_more_than_thirty_days_ago(world) -> None:
    """Age is the server's receipt time: a phone with a wrong clock cannot keep or expire a row."""

    from app.tasks.client_stage_events import prune_client_stage_events

    creator = world["creator"]
    now = datetime.now(UTC)
    with sync_engine.begin() as conn:
        for seq, (received, occurred) in enumerate(
            [
                (now - timedelta(days=31), now - timedelta(days=31)),
                (now - timedelta(days=29), now - timedelta(days=29)),
                # Phone clock 40 days behind, received today: kept.
                (now, now - timedelta(days=40)),
                # Phone clock a year ahead, received 31 days ago: removed.
                (now - timedelta(days=31), now + timedelta(days=365)),
            ]
        ):
            conn.execute(
                text(
                    "INSERT INTO client_stage_events (id, owner_id, event_id, attempt_id, stage, "
                    "code, client_build, client_version, occurred_at, received_at, elapsed_ms, "
                    "seq) VALUES (:id, :owner, :event, :attempt, 'submit', 'tapped', '1912', "
                    "'1.4', :occurred, :received, 0, :seq)"
                ),
                {
                    "id": uuid.uuid4(),
                    "owner": creator,
                    "event": uuid.uuid4(),
                    "attempt": str(uuid.uuid4()),
                    "occurred": occurred,
                    "received": received,
                    "seq": seq,
                },
            )

    prune_client_stage_events.run()

    assert [r.seq for r in _rows(creator)] == [1, 2]
