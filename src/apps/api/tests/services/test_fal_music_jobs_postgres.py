"""Paid fal music jobs and the instrumental edit contract on real Postgres (KRI-1825).

fal is the fake server. Storage is a folder in memory. No paid call is made. The `test_fm*` rows are
docs/pipelines/generated-media-fal.md, "Per-effect access and reasons" (KRI-1834).
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Text, cast, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import settings
from app.database import engine, sync_engine, sync_session
from app.models import (
    ContentPlan,
    GeneratedMediaOperation,
    Job,
    JobStorageDeletion,
    Persona,
    PlanItem,
    User,
)
from app.pipeline.instrumental_audio import window_rms
from app.services import fal_music_jobs as jobs
from app.services import instrumentals
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from app.services.instrumentals import LONDON_AWAY_PROMPT, InstrumentalRefused
from app.tasks.account_lifecycle import purge_job_storage, purge_user_storage
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal
from tests.services._fal_video_jobs_harness import _a_card, _a_clip, _a_pinned_picture

if not (make_url(settings.database_url).database or "").endswith("_test"):
    pytest.skip("requires a *_test database", allow_module_level=True)
try:
    with sync_session() as _probe:
        _probe.execute(text("select 1 from fal_request_deletions limit 1"))
except Exception as _exc:  # noqa: BLE001
    pytest.skip(f"test Postgres not ready: {type(_exc).__name__}", allow_module_level=True)


def _tone(path: Path, *, duration_s: float, sample_rate: int, freq: float, amp: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate={sample_rate}:duration={duration_s}",
            "-af",
            f"volume={amp}",
            str(path),
        ],
        check=True,
        timeout=60,
    )


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def refuse(self, request):  # noqa: ANN001
        raise AssertionError(f"a test tried the real network: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(settings, "fal_key", SecretStr(FAKE_FAL_KEY))


@pytest.fixture
def own_database():
    with sync_engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": DATABASE_LOCK})
        yield
        connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": DATABASE_LOCK})


@pytest.fixture
def world(monkeypatch, own_database, tmp_path):
    for key, value in {
        "ai_cost_control_enabled": False,
        "ai_fal_monthly_budget_usd": 100,
        "ai_fal_music_budget_usd": 100,
        "ai_fal_max_request_usd": 1.0,
        "ai_development_monthly_budget_usd": 1000,
        "generated_instrumentals_enabled": True,
        "generated_instrumentals_user_ids": ["*"],
    }.items():
        monkeypatch.setattr(settings, key, value)
    queue: list[tuple[str, uuid.UUID, int]] = []
    monkeypatch.setattr(
        jobs, "enqueue_poll", lambda op, *, attempt, countdown: queue.append(("poll", op, attempt))
    )
    monkeypatch.setattr(jobs, "enqueue_admission", lambda op: queue.append(("admit", op, 0)))
    objects: dict[str, bytes] = {}

    def upload(local, path, mime):
        data = Path(local).read_bytes()
        objects[path] = data
        return storage.ObjectMetadata(path, "77", None, len(data), mime)

    def download(path, local, *, generation):
        assert generation == "77"
        Path(local).write_bytes(objects[path])

    def delete(path, **_generation):
        """Like GCS: an object that is already gone counts as deleted."""
        objects.pop(path, None)
        return True

    def delete_prefix(prefix, *, exclude_paths=None, **_options):
        """Like GCS: protected keys stay and do not count against an empty folder."""
        for path in [key for key in objects if key.startswith(prefix)]:
            if path not in (exclude_paths or ()):
                delete(path)
        return storage.PrefixDeletionResult("verified_empty", remaining=0)

    def delete_prefix_best_effort(prefix):
        doomed = [key for key in objects if key.startswith(prefix)]
        for path in doomed:
            delete(path)
        return len(doomed)

    monkeypatch.setattr(storage, "upload_local_file_immutable", upload)
    monkeypatch.setattr(storage, "download_generation_to_file", download)
    monkeypatch.setattr(storage, "delete_object_best_effort", delete)
    monkeypatch.setattr(storage, "delete_prefix_verified", delete_prefix)
    monkeypatch.setattr(storage, "delete_prefix_best_effort", delete_prefix_best_effort)

    with Session(sync_engine, expire_on_commit=False) as db:
        user = User(
            email=f"fal-music-{uuid.uuid4()}@example.test",
            generated_media_consent_version=GENERATED_MEDIA_CONSENT_VERSION,
        )
        db.add(user)
        db.flush()
        persona = Persona(user_id=user.id)
        db.add(persona)
        db.flush()
        plan = ContentPlan(user_id=user.id, persona_id=persona.id)
        db.add(plan)
        db.flush()
        item = PlanItem(content_plan_id=plan.id, position=0, idea="london away")
        db.add(item)
        db.commit()
        ctx = RunContext(
            creator_id=str(user.id),
            usage_purpose="live_eval",
            test_run_id=f"fal-music:{uuid.uuid4()}",
            estimated_max_cost_usd=10,
            reservation_approved=True,
        )
        fake = FakeFal(polls_before_complete=0)
        state = {
            "db": db,
            "user": user,
            "user_id": user.id,  # outlives the row
            "item": item,
            "plan": plan,
            "persona": persona,
            "ctx": ctx,
            "fake": fake,
            "queue": queue,
            "objects": objects,
            "tmp": tmp_path,
        }
        user_id, plan_id, persona_id = user.id, plan.id, persona.id  # the account test erases them
        yield state
        db.rollback()
        db.execute(
            text("DELETE FROM ai_cost_reservations WHERE test_run_id = :run"),
            {"run": ctx.test_run_id},
        )
        db.execute(text("DELETE FROM content_plans WHERE id = :id"), {"id": plan_id})
        db.execute(text("DELETE FROM personas WHERE id = :id"), {"id": persona_id})
        db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        db.execute(
            text("DELETE FROM fal_request_deletions WHERE request_id = ANY(:ids)"),
            {"ids": fake.request_ids},
        )
        # The storage deletions this creator's takes and account queued as their rows went.
        db.execute(
            text(
                "DELETE FROM job_storage_deletions WHERE object_prefixes::text LIKE :music "
                "OR object_prefixes::text LIKE :account"
            ),
            {"music": f'%"generated/{user_id}/%', "account": f'%"users/{user_id}/%'},
        )
        db.commit()


def _drain(world) -> None:
    while world["queue"]:
        kind, operation_id, attempt = world["queue"].pop(0)
        if kind == "poll":
            jobs.poll_music_job(operation_id, attempt=attempt, client=world["fake"].client())
        else:
            jobs.admit_music_job(operation_id)


def _approve(world, *, prompt=LONDON_AWAY_PROMPT, locked=None):
    offer = instrumentals.quote_instrumental(
        world["db"],
        world["user"].id,
        world["item"].id,
        picture_duration_s=36.0,
        locked_cuts_s=locked or [0.0, 8.0, 20.0, 35.0],
        prompt=prompt,
    )
    assert offer.price_known is True
    assert float(offer.estimate_usd) > 0
    return instrumentals.approve_instrumental(
        world["db"],
        world["user"].id,
        world["item"].id,
        digest=offer.digest,
        picture_duration_s=36.0,
        locked_cuts_s=locked or [0.0, 8.0, 20.0, 35.0],
        prompt=prompt,
        ctx=world["ctx"],
        client=world["fake"].client(),
    )


def test_ready_take_retains_owned_audio_and_recipe(world) -> None:
    payload = _approve(world)
    _drain(world)
    world["db"].expire_all()
    take = world["db"].get(GeneratedMediaOperation, uuid.UUID(payload["take_id"]))
    read = instrumentals.read_instrumental(world["db"], world["user"].id, world["item"].id, take.id)
    assert take.state == "ready"
    assert take.original_path
    assert take.original_sha256
    assert take.original_path in world["objects"]
    assert read["recipe"]
    assert read["measured"]["duration_s"] >= 35.0
    assert read["measured"]["beat_times_s"]
    assert read["stems"] is None
    assert read["price_known"] is True
    assert float(read["estimate_usd"]) > 0
    assert read["payload"]["force_instrumental"] is True
    assert read["payload"]["output_format"] == "mp3_44100_192"
    assert world["fake"].seen("submit") == 1
    assert world["fake"].submits[0]["model"] == jobs.ELEVENLABS_MUSIC_V25


def test_a_song_larger_than_fal_reports_is_kept(world) -> None:
    """fal stopped counting the provenance data it adds to its videos (2027-01-01)."""
    world["fake"].reported_size = 1000
    payload = _approve(world)
    _drain(world)
    world["db"].expire_all()
    take = world["db"].get(GeneratedMediaOperation, uuid.UUID(payload["take_id"]))
    assert take.state == "ready"


def test_replace_and_undo_make_no_model_call(world) -> None:
    first = _approve(world)
    _drain(world)
    offer = instrumentals.quote_instrumental(
        world["db"],
        world["user"].id,
        world["item"].id,
        picture_duration_s=36.0,
        locked_cuts_s=[0.0, 8.0, 20.0, 35.0],
        prompt=LONDON_AWAY_PROMPT + " Darker brass.",
    )
    second = instrumentals.request_new_composition(
        world["db"],
        world["user"].id,
        world["item"].id,
        digest=offer.digest,
        picture_duration_s=36.0,
        prompt=LONDON_AWAY_PROMPT + " Darker brass.",
        locked_cuts_s=[0.0, 8.0, 20.0, 35.0],
        ctx=world["ctx"],
        client=world["fake"].client(),
    )
    _drain(world)
    submits = world["fake"].seen("submit")
    assert submits == 2
    replaced = instrumentals.replace_take(
        world["db"], world["user"].id, world["item"].id, uuid.UUID(first["take_id"])
    )
    assert replaced["take_id"] == first["take_id"]
    assert replaced["locked_cuts_s"] == [0.0, 8.0, 20.0, 35.0]
    undone = instrumentals.undo_change(world["db"], world["user"].id, world["item"].id)
    assert undone["take_id"] == second["take_id"]
    instrumentals.edit_mix(
        world["db"],
        world["user"].id,
        world["item"].id,
        changes={"mute": True, "volume": 0.2},
    )
    restored = instrumentals.undo_change(world["db"], world["user"].id, world["item"].id)
    assert restored["recipe"]["mute"] is False
    assert world["fake"].seen("submit") == submits


def test_generation_failure_keeps_original_audio(world) -> None:
    world["fake"].fail_with = "internal_error"
    payload = _approve(world)
    _drain(world)
    world["db"].expire_all()
    take = world["db"].get(GeneratedMediaOperation, uuid.UUID(payload["take_id"]))
    assert take.state == "failed"
    voice = world["tmp"] / "voice.wav"
    crowd = world["tmp"] / "crowd.wav"
    mixed = world["tmp"] / "failed-mix.wav"
    _tone(voice, duration_s=36, sample_rate=22050, freq=180, amp=0.3)
    _tone(crowd, duration_s=36, sample_rate=44100, freq=70, amp=0.2)
    result = instrumentals.mix_current(
        world["db"],
        world["user"].id,
        world["item"].id,
        voice_path=voice,
        crowd_path=crowd,
        output_path=mixed,
    )
    assert result["original_preserved"] is True
    assert result["stems"] is None
    assert window_rms(mixed, 1.0, 2.0) > 0.02
    assert result["locked_cuts_s"] == [0.0, 8.0, 20.0, 35.0]


def test_ready_mix_uses_retained_audio(world) -> None:
    _approve(world)
    _drain(world)
    voice = world["tmp"] / "voice.wav"
    crowd = world["tmp"] / "crowd.wav"
    mixed = world["tmp"] / "ready-mix.wav"
    _tone(voice, duration_s=36, sample_rate=16000, freq=190, amp=0.25)
    _tone(crowd, duration_s=36, sample_rate=44100, freq=60, amp=0.2)
    result = instrumentals.mix_current(
        world["db"],
        world["user"].id,
        world["item"].id,
        voice_path=voice,
        crowd_path=crowd,
        output_path=mixed,
    )
    assert result["original_preserved"] is False
    assert abs(result["duration_s"] - 36.0) <= 0.05
    assert result["peak"] <= 0.99
    assert result["measured"]["tempo_bpm"]
    assert result["stems"] is None
    assert world["fake"].seen("submit") == 1


def test_missing_price_is_never_returned_as_free(world, monkeypatch) -> None:
    monkeypatch.setattr(jobs, "USD_PER_MINUTE", {})
    with pytest.raises(InstrumentalRefused) as refused:
        instrumentals.quote_instrumental(
            world["db"],
            world["user"].id,
            world["item"].id,
            picture_duration_s=36.0,
        )
    assert refused.value.code == "unpriced"
    assert world["fake"].seen("submit") == 0


def test_composition_change_needs_a_new_approval(world) -> None:
    _approve(world)
    _drain(world)
    with pytest.raises(InstrumentalRefused) as refused:
        instrumentals.request_new_composition(
            world["db"],
            world["user"].id,
            world["item"].id,
            digest="0" * 64,
            picture_duration_s=36.0,
            prompt=LONDON_AWAY_PROMPT + " Darker brass.",
            ctx=world["ctx"],
            client=world["fake"].client(),
        )
    assert refused.value.code == "quote_changed"
    assert world["fake"].seen("submit") == 1


def _route_calls(world):
    from app.routes import instrumentals as routes

    item_id, user = world["item"].id, world["user"]
    quote = routes.QuoteBody(picture_duration_s=36.0)
    approve = routes.ApproveBody(picture_duration_s=36.0, digest="0" * 64)
    yield routes.read_instrumental(item_id, user, True, 99)
    yield routes.quote_instrumental(item_id, quote, user, True, 99)
    yield routes.make_instrumental(item_id, approve, user, True, 99)
    yield routes.edit_instrumental(item_id, routes.EditBody(volume=0.9), user, True, 99)
    yield routes.undo_instrumental(item_id, user, True, 99)


@pytest.mark.parametrize(
    "switch, value, reason",
    [
        ("generated_instrumentals_enabled", False, "feature_off"),
        ("generated_instrumentals_user_ids", [], "not_invited"),
    ],
)
async def test_fm8_a_switched_off_instrumental_still_plays_as_saved(
    world, monkeypatch, switch, value, reason
):
    _approve(world)
    _drain(world)
    instrumentals.edit_mix(world["db"], world["user"].id, world["item"].id, changes={"volume": 0.5})
    monkeypatch.setattr(settings, switch, value)
    for call in _route_calls(world):
        with pytest.raises(HTTPException) as refused:
            await call
        detail = refused.value.detail
        assert (refused.value.status_code, detail["code"], detail["reason"]) == (
            404,
            "unavailable",
            reason,
        )
        assert detail["message"]
    voice, crowd = world["tmp"] / "voice.wav", world["tmp"] / "crowd.wav"
    _tone(voice, duration_s=36, sample_rate=16000, freq=190, amp=0.25)
    _tone(crowd, duration_s=36, sample_rate=44100, freq=60, amp=0.2)
    result = instrumentals.mix_current(
        world["db"],
        world["user"].id,
        world["item"].id,
        voice_path=voice,
        crowd_path=crowd,
        output_path=world["tmp"] / "off-mix.wav",
    )
    assert result["original_preserved"] is False  # the kept instrumental is in the mix
    assert result["recipe"]["volume"] == 0.5  # as she saved it
    assert world["fake"].seen("submit") == 1


def _never(*_args, **_kwargs):
    raise AssertionError("a switched-off effect reached the paid path")


async def test_fm11_fm12_a_closed_effect_list_keeps_the_saved_take_and_buys_nothing(
    world, monkeypatch
):
    """The effect list stops new spend only (#2869 review): the saved take is read, mixed, swapped
    and undone as before; a quote, a take or a new composition is refused before fal is asked."""
    from app.routes import instrumentals as routes

    first = _approve(world)
    _drain(world)
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["09", "10"])
    monkeypatch.setattr(instrumentals, "quote_music_job", _never)
    monkeypatch.setattr(instrumentals, "submit_music_job", _never)
    item_id, user, take_id = world["item"].id, world["user"], uuid.UUID(first["take_id"])
    assert (await routes.read_instrumental(item_id, user, True, 99))["take_id"] == str(take_id)
    edited = await routes.edit_instrumental(item_id, routes.EditBody(volume=0.4), user, True, 99)
    assert edited["recipe"]["volume"] == 0.4
    body = routes.ReplaceBody(take_id=take_id)
    assert (await routes.replace_instrumental(item_id, body, user, True, 99))["take_id"] == str(
        take_id
    )
    assert (await routes.undo_instrumental(item_id, user, True, 99))["take_id"] == str(take_id)
    quote = routes.QuoteBody(picture_duration_s=36.0)
    approve = routes.ApproveBody(picture_duration_s=36.0, digest="0" * 64)
    compose = routes.CompositionBody(picture_duration_s=36.0, digest="0" * 64, prompt="Brass.")
    for call in (
        routes.quote_instrumental(item_id, quote, user, True, 99),
        routes.make_instrumental(item_id, approve, user, True, 99),
        routes.change_composition(item_id, compose, user, True, 99),
    ):
        with pytest.raises(HTTPException) as refused:
            await call
        detail = refused.value.detail
        assert (refused.value.status_code, detail["code"], detail["reason"]) == (
            404,
            "unavailable",
            "effect_off",
        )
    assert not instrumentals.available(user.id)
    assert world["fake"].seen("submit") == 1


async def test_fm8_the_instrumental_routes_open_with_its_effect_listed(world, monkeypatch):
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["11"])
    payload = _approve(world)
    assert payload["state"] in {"queued", "submitting", "ready"}
    assert world["fake"].seen("submit") == 1


async def test_fm4_a_refused_instrumental_says_why(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 0)
    payload = _approve(world)
    assert (payload["state"], payload["failure_code"], payload["failure_reason"]) == (
        "failed",
        "budget_unavailable",
        "daily_limit",
    )
    assert world["fake"].seen("submit") == 0


# The stored music follows the take (KRI-1866 follow-up). Failure list M1-M14:
# docs/pipelines/generated-media-fal.md, "Stored files after deletion". Real routes, real
# `purge_job_storage` and `purge_user_storage`, a bucket in memory.


class _Crash(BaseException):
    """A killed process: no `except Exception` catches it."""


def _ready_take(world, **approve) -> GeneratedMediaOperation:
    payload = _approve(world, **approve)
    _drain(world)
    world["db"].expire_all()
    take = world["db"].get(GeneratedMediaOperation, uuid.UUID(payload["take_id"]))
    assert take.state == "ready" and take.original_path in world["objects"]
    return take


def _stored_then_died(world, **approve) -> GeneratedMediaOperation:
    """The admission stores the file and dies before the row names it."""
    payload = _approve(world, **approve)
    move = jobs.transition

    def dies_before_ready(operation, to, **kwargs):
        if to == "ready":
            raise _Crash
        return move(operation, to, **kwargs)

    with patch.object(jobs, "transition", dies_before_ready), pytest.raises(_Crash):
        _drain(world)
    world["db"].expire_all()
    take = world["db"].get(GeneratedMediaOperation, uuid.UUID(payload["take_id"]))
    assert (take.state, take.original_path) == ("provider_complete", None)
    return take


def _folder_of(path: str) -> str:
    return f"{path.rpartition('/')[0]}/"


def _over_http(world, method, path, **kwargs):
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.main import app

    user = User(id=world["user_id"], email="creator@example.test")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    try:
        return TestClient(app).request(method, path, **kwargs)
    finally:
        app.dependency_overrides.clear()
        # Each call runs on its own event loop; a pooled connection is bound to the one before.
        engine.sync_engine.dispose(close=False)


def _music_cleanups(world) -> list[JobStorageDeletion]:
    """The storage deletions queued for this creator's music, oldest first."""
    world["db"].expire_all()
    mine = cast(JobStorageDeletion.object_prefixes, Text).like(f'%"generated/{world["user_id"]}/%')
    return list(
        world["db"].scalars(
            select(JobStorageDeletion).where(mine).order_by(JobStorageDeletion.created_at)
        )
    )


def _sweep_after_the_wait(world, cleanups, ends: str = "completed") -> None:
    """As the sweep does once a deletion is due: every one runs, and ends as `ends`."""
    world["db"].execute(
        update(JobStorageDeletion)
        .where(JobStorageDeletion.id.in_([cleanup.id for cleanup in cleanups]))
        .values(next_attempt_at=func.now() - timedelta(seconds=1))
    )
    world["db"].commit()
    for cleanup in cleanups:
        assert purge_job_storage.run(str(cleanup.id))["status"] == ends


@contextmanager
def _a_kept_video(world, use: dict, *, its_post: bool) -> Iterator[Job]:
    """A finished video of this creator, the post's own or another edit, that names a file."""
    video = Job(
        user_id=world["user_id"],
        status="done",
        raw_storage_path=f"users/{world['user_id']}/plan/{uuid.uuid4()}/pool/{uuid.uuid4()}-a.mov",
        content_plan_item_id=world["item"].id if its_post else None,
        **use,
    )
    world["db"].add(video)
    world["db"].flush()
    if its_post:
        world["item"].current_job_id = video.id
    world["db"].commit()
    video_id = video.id  # the test may delete the row
    try:
        yield video
    finally:
        world["db"].rollback()
        world["db"].execute(text("DELETE FROM jobs WHERE id = :id"), {"id": video_id})
        world["db"].execute(
            text("DELETE FROM job_storage_deletions WHERE job_id = :id"), {"id": video_id}
        )
        world["db"].commit()


def _account_deletion(world, monkeypatch):
    """The call that erases the account, and the arguments of the purge it starts."""
    from app.routes import me

    key = Fernet.generate_key()
    monkeypatch.setattr(settings, "token_encryption_key", key.decode())
    monkeypatch.setattr(me, "_delete_job_storage_after_commit", AsyncMock())
    purges: list[tuple] = []
    monkeypatch.setattr(purge_user_storage, "delay", lambda *args: purges.append(args))
    body = {"token": Fernet(key).encrypt(str(world["user_id"]).encode()).decode()}
    return lambda: _over_http(world, "POST", "/me/account/delete-confirm", json=body), purges


@pytest.mark.parametrize(
    "method, path, status", [("DELETE", "/plan-items/{}", 204), ("POST", "/personas/reset", 200)]
)
def test_deleting_the_post_deletes_its_music(world, monkeypatch, method, path, status):
    """M1-M3: every take's folder goes, the one whose file no row names too. M14: with the music
    switch turned off after the takes were made."""
    takes = {
        _ready_take(world).id,
        _stored_then_died(world, prompt=LONDON_AWAY_PROMPT + " Darker brass.").id,
    }
    monkeypatch.setattr(settings, "generated_instrumentals_enabled", False)
    folders = {_folder_of(key) for key in world["objects"]}
    assert len(world["objects"]) == 2 and len(folders) == 2
    assert {str(take) for take in takes} == {folder.split("/")[-2] for folder in folders}
    response = _over_http(world, method, path.format(world["item"].id))
    assert response.status_code == status, response.text
    world["db"].expire_all()
    assert all(world["db"].get(GeneratedMediaOperation, take) is None for take in takes)
    cleanups = _music_cleanups(world)
    assert sorted(prefix for cleanup in cleanups for prefix in cleanup.object_prefixes) == sorted(
        folders
    )
    _sweep_after_the_wait(world, cleanups)
    assert world["objects"] == {}


def test_the_music_folder_is_emptied_only_after_a_late_upload_has_landed(world):
    """M7: an admission still storing when the row went finds it gone and leaves its file."""
    folder = _folder_of(_ready_take(world).original_path)
    deleted_at = datetime.now(UTC)
    assert _over_http(world, "DELETE", f"/plan-items/{world['item'].id}").status_code == 204
    (cleanup,) = _music_cleanups(world)
    wait = cleanup.next_attempt_at - deleted_at
    assert timedelta(minutes=14) < wait < timedelta(minutes=16), wait
    world["objects"][f"{folder}late.mp3"] = b"an admission that outlived the delete"
    stored = dict(world["objects"])
    assert purge_job_storage.run(str(cleanup.id))["status"] == "skipped"
    assert world["objects"] == stored
    _sweep_after_the_wait(world, [cleanup])
    assert world["objects"] == {}


@pytest.mark.parametrize("lets_go", ["the edit is deleted", "the edit stops naming it"])
@pytest.mark.parametrize(
    "use, its_post",
    [(_a_clip, True), (_a_card, True), (_a_pinned_picture, True), (_a_card, False)],
    ids=[
        "a clip of the post's kept video",
        "a card in the post's kept video",
        "a pinned file in the post's kept video",
        "a card in another edit",
    ],
)
def test_music_a_kept_edit_names_goes_once_the_last_edit_lets_go(
    world, monkeypatch, use, its_post, lets_go
):
    """M4-M5: only the named file outlives the post, and only while an edit names it."""
    monkeypatch.setattr(purge_job_storage, "apply_async", lambda *_args, **_options: None)
    named = _ready_take(world).original_path
    world["objects"][f"{_folder_of(named)}late.mp3"] = b"not named by any edit"
    with _a_kept_video(world, use(named), its_post=its_post) as video:
        assert _over_http(world, "DELETE", f"/plan-items/{world['item'].id}").status_code == 204
        (cleanup,) = _music_cleanups(world)
        for _ in range(2):
            swept_at = datetime.now(UTC)
            _sweep_after_the_wait(world, [cleanup], ends="pending")
            assert set(world["objects"]) == {named}
            world["db"].expire_all()
            waiting = world["db"].get(JobStorageDeletion, cleanup.id)
            assert waiting.last_error is None
            assert timedelta(hours=23) < waiting.next_attempt_at - swept_at < timedelta(hours=25)
        if lets_go == "the edit is deleted":
            assert _over_http(world, "DELETE", f"/me/jobs/{video.id}").status_code == 204
        else:
            world["db"].execute(
                update(Job).where(Job.id == video.id).values(assembly_plan={}, all_candidates={})
            )
            world["db"].commit()
        _sweep_after_the_wait(world, [cleanup])
        assert world["objects"] == {}


@pytest.mark.parametrize("by", ["the purge right after", "the delayed sweep"])
def test_account_erasure_deletes_its_music_and_no_one_elses(world, monkeypatch, by):
    """M6, M10, M11. A file no row names stands for a take whose row went before its folder
    was queued (before this migration, say). The other creator's file must stay."""
    owner = world["user_id"]
    _ready_take(world)
    rowless = f"generated/{owner}/{uuid.uuid4()}/{uuid.uuid4()}/instrumental-{'0' * 64}.mp3"
    elses = (
        f"generated/{uuid.uuid4()}/{world['item'].id}/{uuid.uuid4()}/instrumental-{'1' * 64}.mp3"
    )
    world["objects"].update({rowless: b"no row names it", elses: b"another creator's"})
    delete_account, purges = _account_deletion(world, monkeypatch)
    assert delete_account().status_code == 204
    if by == "the purge right after":
        (args,) = purges
        purge_user_storage.run(*args)
    else:
        cleanups = _music_cleanups(world)
        assert len(cleanups) == 2  # the take's folder, and the account's late sweep
        _sweep_after_the_wait(world, cleanups)
    assert set(world["objects"]) == {elses}
