"""Paid fal music jobs and the instrumental edit contract on real Postgres (KRI-1825).

fal is the fake server. Storage is a folder in memory. No paid call is made. The `test_fm*` rows are
docs/pipelines/generated-media-fal.md, "Per-effect access and reasons" (KRI-1834).
"""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import settings
from app.database import sync_engine, sync_session
from app.models import ContentPlan, GeneratedMediaOperation, Persona, PlanItem, User
from app.pipeline.instrumental_audio import window_rms
from app.services import fal_music_jobs as jobs
from app.services import instrumentals
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from app.services.instrumentals import LONDON_AWAY_PROMPT, InstrumentalRefused
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal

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

    monkeypatch.setattr(storage, "upload_local_file_immutable", upload)
    monkeypatch.setattr(storage, "download_generation_to_file", download)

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
            "item": item,
            "plan": plan,
            "persona": persona,
            "ctx": ctx,
            "fake": fake,
            "queue": queue,
            "objects": objects,
            "tmp": tmp_path,
        }
        yield state
        db.rollback()
        db.execute(
            text("DELETE FROM ai_cost_reservations WHERE test_run_id = :run"),
            {"run": ctx.test_run_id},
        )
        db.execute(text("DELETE FROM content_plans WHERE id = :id"), {"id": plan.id})
        db.execute(text("DELETE FROM personas WHERE id = :id"), {"id": persona.id})
        db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
        db.execute(
            text("DELETE FROM fal_request_deletions WHERE request_id = ANY(:ids)"),
            {"ids": fake.request_ids},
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
