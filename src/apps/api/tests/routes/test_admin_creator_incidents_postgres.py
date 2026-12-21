"""KRI-1809: seed → refresh → GET /admin/creators/incidents, end to end on real Postgres.

Failure catalogue, written before the route:
 FM14 the grouped list, its counts, the freshness block or the set-aside block is wrong end to
      end (a group counts a creator twice, a recovered incident hides its group's count, a
      single refusal is listed as unresolved, set-aside states are missing or counted as
      incidents, the response does not say when the refresh last ran);
 FM15 a missing token is not 422, a wrong one not 401, an unconfigured admin key not 503;
 FM16 one creator with the same failure in two projects counts as two creators;
 FM17 a creator's words (chat, title, error message, file path, name, email) reach a response;
 FM18 one attempt ingested twice (a second run, the overlap re-read, a rewound cursor) counts
      as two and turns a one-off into a repeat;
 FM19 a one-off failure is hidden, or cannot be told apart from a repeated group;
 and the group detail lists the creators of one group by id and support code only, 404 for a
 group with nothing in it. The app's own router order is used, so a later /admin/creators/{id}
 route cannot swallow /admin/creators/incidents unnoticed.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import CreatorIncidentCursor
from app.services.creator_incidents import support_code
from tests.integration import test_creator_incidents_refresh as seeds
from tests.integration.test_creator_incidents_refresh import (
    NOW,
    SECRET,
    account,
    job,
    mine,
    project,
    run_until_caught_up,
    turn,
)

# The refresh tests' autouse fixture: a cursor that starts at the test, owners cleaned up.
fresh_cursor = seeds.fresh_cursor

TOKEN = "incidents-test-admin"


@pytest.fixture
async def client(monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "admin_api_key", TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Admin-Token": TOKEN},
    ) as c:
        yield c


def _group(body, kind, stage, code):
    found = [
        g
        for g in body["groups"] + body["seen_once"]
        if (g["kind"], g["stage"], g["code"]) == (kind, stage, code)
    ]
    return found[0] if found else None


async def test_seed_refresh_and_read_the_grouped_list(fresh_cursor, client):
    before = (await client.get("/admin/creators/incidents")).json()["set_aside"]
    a, b = mine(fresh_cursor, account(), account())
    code = f"x_{uuid.uuid4().hex[:8]}"
    once = f"q_{uuid.uuid4().hex[:8]}"
    at = NOW - timedelta(hours=2)
    (thread_a1, item_a1), (_, item_a2) = project(a), project(a)
    thread_b, item_b = project(b)
    job(a, "processing_failed", at=at, item=item_a1, reason=code)
    job(a, "processing_failed", at=at, item=item_a2, reason=code)
    job(b, "processing_failed", at=at, item=item_b, reason=code)
    job(a, "variants_ready", at=NOW - timedelta(minutes=5), item=item_a2)  # a2 recovers
    refused = {"diagnostics": {"outcome": {"kind": "refused", "code": once}}}
    turn(thread_a1, "completed", at=at, plan=refused)
    # Set aside, never incidents: waiting, cancelled, still running.
    turn(thread_b, "awaiting_approval", at=at)
    turn(thread_b, "cancelled", at=at)
    turn(thread_a1, "planning", at=at)
    await run_until_caught_up()

    response = await client.get("/admin/creators/incidents")
    assert response.status_code == 200, response.text
    body = response.json()
    assert SECRET not in response.text
    fresh = body["freshness"]
    assert fresh["enabled"] is True and fresh["caught_up"] is True
    assert fresh["last_run_at"] is not None and fresh["seconds_since_last_run"] >= 0

    group = _group(body, "terminal_failure", "render", code)
    assert group in body["groups"]
    # FM16: a's two projects are one creator; the recovered one still counts.
    assert (group["creators"], group["attempts"], group["open"], group["recovered"]) == (
        2,
        3,
        2,
        1,
    )
    assert group["related_ticket"] is None
    # FM7 end to end: one refusal is seen once, not unresolved.
    single = _group(body, "refusal", "chat", once)
    assert single in body["seen_once"] and single not in body["groups"]
    after = body["set_aside"]
    for label in ("waiting_for_approval", "cancelled", "active"):
        assert after[label] - before[label] >= 1, label
    assert set(body["definitions"]) >= {"refusal", "terminal_failure", "stalled", "set_aside"}

    # status=all keeps a fully recovered group; kind filters.
    only_refusals = (await client.get("/admin/creators/incidents?kind=refusal&status=all")).json()
    assert {g["kind"] for g in only_refusals["groups"]} == {"refusal"}

    detail = await client.get(
        f"/admin/creators/incidents/render/{code}", params={"kind": "terminal_failure"}
    )
    assert detail.status_code == 200, detail.text
    assert SECRET not in detail.text
    creators = {c["user_id"]: c for c in detail.json()["creators"]}
    assert set(creators) == {str(a), str(b)}
    assert creators[str(a)]["support_code"] == support_code(a)
    assert (creators[str(a)]["attempts"], creators[str(a)]["projects"]) == (2, 2)
    assert (await client.get("/admin/creators/incidents/render/nothing_here")).status_code == 404


async def test_one_attempt_ingested_twice_stays_one_off(fresh_cursor, client):
    async with AsyncSessionLocal() as db:
        start = await db.scalar(select(func.now()))
    a = mine(fresh_cursor, account())
    thread_id, item_id = project(a)
    refusal = f"q_{uuid.uuid4().hex[:8]}"
    failure = f"x_{uuid.uuid4().hex[:8]}"
    at = NOW - timedelta(minutes=30)
    turn(
        thread_id,
        "completed",
        at=at,
        plan={"diagnostics": {"outcome": {"kind": "refused", "code": refusal}}},
    )
    job(a, "processing_failed", at=at, item=item_id, reason=failure)
    await run_until_caught_up()
    await run_until_caught_up()  # a second run reads them again inside the overlap
    # Rewound past both rows (a restored cursor, two runs racing): every row is read once more.
    async with AsyncSessionLocal() as db:
        cursor = await db.get(CreatorIncidentCursor, 1)
        cursor.turns_after_updated_at = cursor.jobs_after_updated_at = start - timedelta(seconds=1)
        cursor.turns_after_id = cursor.jobs_after_id = uuid.UUID(int=0)
        await db.commit()
    await run_until_caught_up()

    assert sorted(i.code for i in await seeds.incidents(a)) == sorted([refusal, failure])
    body = (await client.get("/admin/creators/incidents")).json()
    once = _group(body, "refusal", "chat", refusal)
    assert once in body["seen_once"] and once not in body["groups"]
    assert (once["attempts"], once["repeated"]) == (1, False)
    single = _group(body, "terminal_failure", "render", failure)
    assert single in body["groups"]
    assert (single["attempts"], single["creators"], single["repeated"]) == (1, 1, False)


async def test_a_repeated_dispatch_refusal_names_its_ticket(fresh_cursor, client):
    a = mine(fresh_cursor, account())
    thread_id, _ = project(a)
    error = {"code": "render_dispatch_failed", "outcome": "speech_cleanup_unavailable_on_phone"}
    turn(thread_id, "failed", at=NOW - timedelta(minutes=9), error=error)
    await run_until_caught_up()
    body = (await client.get("/admin/creators/incidents")).json()
    group = _group(body, "terminal_failure", "dispatch", "speech_cleanup_unavailable_on_phone")
    assert group["related_ticket"] == "KRI-1692"
    assert body["unmapped_groups"] >= 0


async def test_token_rules(client, monkeypatch):
    assert (
        await client.get("/admin/creators/incidents", headers={"X-Admin-Token": "wrong"})
    ).status_code == 401
    async with httpx.AsyncClient(transport=client._transport, base_url="http://test") as anonymous:
        assert (await anonymous.get("/admin/creators/incidents")).status_code == 422
    monkeypatch.setattr(settings, "admin_api_key", "")
    assert (await client.get("/admin/creators/incidents")).status_code == 503
    monkeypatch.setattr(settings, "admin_api_key", TOKEN)
    assert (await client.get("/admin/creators/incidents?days=0")).status_code == 422
    # Incidents are kept 30 days, so a longer window would read as complete when it is not.
    assert (await client.get("/admin/creators/incidents?days=31")).status_code == 422
    assert (await client.get("/admin/creators/incidents?days=30")).status_code == 200
    assert (await client.get("/admin/creators/incidents?kind=nonsense")).status_code == 422
