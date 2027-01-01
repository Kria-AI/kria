"""The generated-media notice gate against a real Postgres user row (KRI-1837)."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import AsyncSessionLocal, sync_engine, sync_session
from app.main import app
from app.models import User
from app.services.generated_media_consent import (
    FOOTAGE_CONSENT_VERSION,
    GENERATED_MEDIA_CONSENT_VERSION,
    LONG_FOOTAGE_CONSENT_VERSION,
    ConsentedCreator,
    longest_footage_s,
    require_footage_consent,
    require_generated_media_consent,
)

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT generated_media_consent_version FROM users LIMIT 0"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"migrated test Postgres not reachable: {exc!r}", allow_module_level=True)

URL = "/me/generated-media-consent"


@pytest.fixture
def creator_id():
    user_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, email) VALUES (:id, :email)"),
            {"id": user_id, "email": f"consent-{user_id}@test.local"},
        )
    yield user_id
    with sync_engine.begin() as conn:
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})


def _headers(user_id: uuid.UUID) -> dict[str, str]:
    return {"X-User-Id": str(user_id), "Authorization": f"Bearer {settings.internal_api_key}"}


async def _call(
    method: str, user_id: uuid.UUID, body: dict | None = None, features: str | None = None
):
    headers = _headers(user_id)
    if features:
        headers["X-Kria-Client-Features"] = features
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, URL, headers=headers, json=body)


def _stored(user_id: uuid.UUID):
    with sync_engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT generated_media_consent_version, generated_media_consent_at "
                "FROM users WHERE id = :id"
            ),
            {"id": user_id},
        ).one()


async def _gate(user_id: uuid.UUID) -> ConsentedCreator:
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
        return require_generated_media_consent(user)


async def test_new_creator_is_not_accepted_and_the_gate_refuses(creator_id) -> None:
    response = await _call("GET", creator_id)
    assert response.status_code == 200
    assert response.json() == {
        "accepted": False,
        "version": GENERATED_MEDIA_CONSENT_VERSION,
        "accepted_version": None,
        "accepted_at": None,
    }
    with pytest.raises(HTTPException) as refused:
        await _gate(creator_id)
    assert refused.value.status_code == 403
    assert refused.value.detail == {"code": "generated_media_consent_required"}


async def test_accepting_the_current_notice_opens_the_gate(creator_id) -> None:
    response = await _call("POST", creator_id, {"version": GENERATED_MEDIA_CONSENT_VERSION})
    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] is True
    assert body["accepted_version"] == GENERATED_MEDIA_CONSENT_VERSION
    assert body["accepted_at"]
    assert (await _call("GET", creator_id)).json() == body
    consented = await _gate(creator_id)
    assert consented.user_id == creator_id


async def test_wrong_version_is_rejected_and_stores_nothing(creator_id) -> None:
    response = await _call("POST", creator_id, {"version": "2020-01-01"})
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "generated_media_consent_version_mismatch"}
    assert tuple(_stored(creator_id)) == (None, None)


async def test_second_accept_keeps_the_first_timestamp(creator_id) -> None:
    first = (await _call("POST", creator_id, {"version": GENERATED_MEDIA_CONSENT_VERSION})).json()
    second = (await _call("POST", creator_id, {"version": GENERATED_MEDIA_CONSENT_VERSION})).json()
    assert second == first


async def test_an_older_accepted_version_counts_as_not_accepted(creator_id) -> None:
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE users SET generated_media_consent_version = '2025-01-01', "
                "generated_media_consent_at = now() WHERE id = :id"
            ),
            {"id": creator_id},
        )
    body = (await _call("GET", creator_id)).json()
    assert body["accepted"] is False
    assert body["accepted_version"] == "2025-01-01"
    with pytest.raises(HTTPException) as refused:
        await _gate(creator_id)
    assert refused.value.detail == {"code": "generated_media_consent_required"}

    renewed = (await _call("POST", creator_id, {"version": GENERATED_MEDIA_CONSENT_VERSION})).json()
    assert renewed["accepted"] is True
    assert renewed["accepted_version"] == GENERATED_MEDIA_CONSENT_VERSION


async def test_fm45_an_app_with_the_footage_notice_accepts_it_and_an_older_app_goes_on(creator_id):
    old = {"version": GENERATED_MEDIA_CONSENT_VERSION}
    await _call("POST", creator_id, old)
    shown = (await _call("GET", creator_id, features="clipEdits")).json()
    assert (shown["accepted"], shown["version"]) == (False, FOOTAGE_CONSENT_VERSION)
    await _call("POST", creator_id, {"version": FOOTAGE_CONSENT_VERSION}, "clipEdits")
    assert _stored(creator_id)[0] == FOOTAGE_CONSENT_VERSION

    # The older app compares the accepted version with its own, and may accept once more.
    for method, body in (("GET", None), ("POST", old), ("GET", None)):
        seen = (await _call(method, creator_id, body)).json()
        assert (seen["accepted"], seen["version"], seen["accepted_version"]) == (
            True,
            GENERATED_MEDIA_CONSENT_VERSION,
            GENERATED_MEDIA_CONSENT_VERSION,
        )
    assert _stored(creator_id)[0] == FOOTAGE_CONSENT_VERSION
    await _gate(creator_id)


async def test_unauthenticated_callers_get_no_consent_state() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(URL)).status_code == 401


async def test_n2_a_yes_to_five_seconds_is_no_yes_to_the_whole_clip(creator_id) -> None:
    newest = "clipEdits,longClipEdits"
    await _call("POST", creator_id, {"version": FOOTAGE_CONSENT_VERSION}, "clipEdits")
    shown = (await _call("GET", creator_id, features=newest)).json()
    assert (shown["accepted"], shown["version"]) == (False, LONG_FOOTAGE_CONSENT_VERSION)
    with sync_session() as db:
        user = db.get(User, creator_id)
        assert require_footage_consent(user, 5) and longest_footage_s(user) == 5
        with pytest.raises(HTTPException):
            require_footage_consent(user, 6)
    await _call("POST", creator_id, {"version": LONG_FOOTAGE_CONSENT_VERSION}, newest)
    # An older build on another phone goes on, and its yes does not take the newer one back.
    await _call("POST", creator_id, {"version": FOOTAGE_CONSENT_VERSION}, "clipEdits")
    with sync_session() as db:
        user = db.get(User, creator_id)
        assert require_footage_consent(user, 60) and longest_footage_s(user) is None
