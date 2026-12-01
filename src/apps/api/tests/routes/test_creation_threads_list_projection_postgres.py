"""PostgreSQL: the phone's chat list reads only what its response carries.

``GET /creation-threads`` serializes a fixed set of thread and job fields. Job rows
also hold the pipeline trace, phase log, transcript and probe data, which the list
never shows. The golden file pins the response bytes, so a narrower projection
cannot change what the phone decodes.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import AsyncSessionLocal, sync_engine
from app.database import engine as async_engine
from app.main import app
from app.models import (
    ContentPlan,
    CreationThread,
    CreatorAgentSession,
    Job,
    Persona,
    PlanItem,
    User,
)
from app.services.device_render import DEVICE_RENDER_FIELD

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(
        f"refusing to write creation-thread integration fixtures to {_database_name!r}",
        allow_module_level=True,
    )
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

GOLDEN = Path(__file__).parent / "fixtures" / "creation_threads_list.golden.json"
_EPOCH = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
_UNSHOWN_JOB_COLUMNS = {
    "probe_metadata",
    "transcript",
    "scene_cuts",
    "all_candidates",
    "phase_log",
    "pipeline_trace",
}
_TRACE_BYTES = 200_000


@pytest.fixture()
async def seeded(request: pytest.FixtureRequest):
    await async_engine.dispose()
    request.addfinalizer(lambda: async_engine.sync_engine.dispose(close=False))
    user_id = uuid.uuid4()
    labels: dict[str, str] = {str(user_id): "USER"}

    def label(name: str) -> uuid.UUID:
        identifier = uuid.uuid4()
        labels[str(identifier)] = name
        return identifier

    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"list-projection-{user_id}@example.test"))
        await db.flush()
        persona = Persona(
            user_id=user_id, persona_status="ready", persona={"summary": "t"}, questionnaire={}
        )
        db.add(persona)
        await db.flush()
        plan = ContentPlan(
            id=label("PLAN"), user_id=user_id, persona_id=persona.id, plan_status="ready"
        )
        db.add(plan)
        await db.flush()
        items = []
        for position in range(1, 7):
            item = PlanItem(
                id=label(f"ITEM{position}"),
                content_plan_id=plan.id,
                position=position,
                idea="list projection",
                item_status="awaiting_clips",
                clip_gcs_paths=[],
            )
            db.add(item)
            items.append(item)
        await db.flush()
        session = CreatorAgentSession(
            id=label("SESSION"), creator_id=user_id, plan_item_id=items[0].id
        )
        job_ids = [label("JOB_DEVICE"), label("JOB_CLOUD")]
        db.add(session)
        db.add_all(
            [
                Job(
                    id=job_ids[0],
                    user_id=user_id,
                    raw_storage_path="",
                    status="done",
                    current_phase="delivered",
                    assembly_plan={
                        "variants": [
                            {
                                "variant_id": "original_text",
                                "render_status": "ready",
                                "render_generation_id": "gen-2",
                                "output_url": "https://storage.test/never-listed.mp4",
                            },
                            {"variant_id": "song_text", "render_status": "rendering"},
                            "not-a-variant",
                        ],
                        DEVICE_RENDER_FIELD: {
                            "original_text": {
                                "base_generation": "gen-2",
                                "status": {"phase": "published"},
                            }
                        },
                    },
                    pipeline_trace={"events": ["x" * _TRACE_BYTES]},
                    phase_log=[{"phase": "render", "detail": "y" * 1000}],
                    transcript={"words": ["w"] * 500},
                    probe_metadata={"duration_s": 12.5},
                ),
                Job(
                    id=job_ids[1],
                    user_id=user_id,
                    raw_storage_path="",
                    status="processing_failed",
                    failure_reason="render_timeout",
                    current_phase="render",
                    assembly_plan=None,
                    pipeline_trace={"events": ["z" * _TRACE_BYTES]},
                ),
            ]
        )
        await db.flush()
        threads = [
            CreationThread(
                id=label("THREAD_DEVICE_JOB"),
                creator_id=user_id,
                title="Coast trip",
                revision=7,
                state={
                    "media": [{"media_id": "clip-1.mp4", "kind": "video"}],
                    "media_count": 1,
                    "suggestion_sets": [{"chips": ["never listed"]}],
                    "suggestion_suppressed": True,
                    "format": "montage",
                },
                creator_direction_snapshot={"brief": "d" * 5000},
                content_plan_id=plan.id,
                active_plan_item_id=items[0].id,
                active_creator_agent_session_id=session.id,
                active_job_id=job_ids[0],
            ),
            CreationThread(
                id=label("THREAD_FAILED_JOB"),
                creator_id=user_id,
                runtime_version=2,
                state={"format": "talking"},
                active_plan_item_id=items[1].id,
                active_job_id=job_ids[1],
            ),
            CreationThread(
                id=label("THREAD_UNTITLED"),
                creator_id=user_id,
                state={},
                active_plan_item_id=items[2].id,
            ),
            CreationThread(
                id=label("THREAD_ARCHIVED"),
                creator_id=user_id,
                status="archived",
                title="Old",
                state={"media_count": 0},
                active_plan_item_id=items[3].id,
            ),
            CreationThread(id=label("THREAD_BARE"), creator_id=user_id, state={}),
        ]
        for offset, thread in enumerate(threads):
            thread.created_at = _EPOCH + timedelta(minutes=offset)
            thread.updated_at = _EPOCH + timedelta(hours=1, minutes=offset)
        db.add_all(threads)
        await db.commit()
    try:
        yield user_id, labels
    finally:
        try:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(CreationThread).where(CreationThread.creator_id == user_id))
                await db.execute(
                    delete(CreatorAgentSession).where(CreatorAgentSession.creator_id == user_id)
                )
                await db.execute(delete(Job).where(Job.user_id == user_id))
                await db.execute(delete(ContentPlan).where(ContentPlan.user_id == user_id))
                await db.execute(delete(Persona).where(Persona.user_id == user_id))
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        finally:
            await async_engine.dispose()


async def _list(user_id: uuid.UUID, query: str) -> tuple[bytes, dict, list[str], float]:
    statements: list[str] = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(async_engine.sync_engine, "before_cursor_execute", record)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            started = time.perf_counter()
            response = await client.get(
                f"/creation-threads{query}",
                headers={
                    "X-User-Id": str(user_id),
                    "Authorization": f"Bearer {settings.internal_api_key}",
                },
            )
            elapsed = time.perf_counter() - started
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    return response.content, dict(response.headers), statements, elapsed


def _normalized(body: bytes, labels: dict[str, str]) -> bytes:
    for identifier, name in labels.items():
        body = body.replace(identifier.encode(), name.encode())
    return body


async def test_list_bytes_match_the_golden_response(seeded) -> None:
    user_id, labels = seeded
    pages = []
    for query in ("?include_archived=true", "", "?limit=2"):
        body, headers, _statements, _elapsed = await _list(user_id, query)
        pages.append(_normalized(body, labels))
        if query == "?limit=2":
            assert "x-next-cursor" in headers
    actual = b"\n".join(pages) + b"\n"
    # An intended change to CreationThreadOut changes these bytes: regenerate with
    # UPDATE_LIST_GOLDEN=1 and review the diff. A projection change must never need it.
    if os.environ.get("UPDATE_LIST_GOLDEN") == "1":
        GOLDEN.write_bytes(actual)
    assert actual == GOLDEN.read_bytes(), (
        "chat list bytes changed; if CreationThreadOut changed on purpose, rerun with "
        "UPDATE_LIST_GOLDEN=1 and review the golden diff"
    )


async def test_list_reads_no_job_or_thread_column_it_does_not_return(seeded) -> None:
    user_id, _labels = seeded
    await _list(user_id, "?include_archived=true")
    _body, _headers, statements, elapsed = await _list(user_id, "?include_archived=true")
    selects = [statement for statement in statements if statement.lstrip().startswith("SELECT")]
    loaded = {
        f"{table}.{column}"
        for statement in selects
        for table in ("jobs", "creation_threads")
        for column in _UNSHOWN_JOB_COLUMNS | {"creator_direction_snapshot"}
        if f"{table}.{column}" in statement.split(" FROM ", 1)[0]
    }
    print(
        f"\nlist_projection: selects={len(selects)} unshown_columns_loaded={sorted(loaded)}"
        f" wall_s={elapsed:.4f} (seeded pipeline_trace {_TRACE_BYTES} B on each of 2 jobs)"
    )
    assert loaded == set()
