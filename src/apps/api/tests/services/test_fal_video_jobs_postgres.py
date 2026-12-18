"""Paid fal video jobs on real Postgres with a fake fal server (KRI-1818).

The failure list this file covers is docs/pipelines/generated-media-fal.md, "Video jobs: failure
modes". Each `# Row N` heading is a row of that table. Real HTTP transport raises, so no test here
can reach fal or any paid provider. The `world` fixture proves at teardown at most one provider
submit per take.
"""

from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import AiCostControlPolicyError, RunContext
from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import Settings, settings
from app.database import AsyncSessionLocal, sync_engine, sync_session
from app.models import (
    ContentPlan,
    FalRequestDeletion,
    GeneratedMediaOperation,
    Persona,
    PlanItem,
    PlanItemAsset,
    User,
)
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.ai_cost_control import PaidCallRequest, close_paid_call, reserve_paid_call
from app.services.generated_media import (
    operation_response,
    reconcile_generated_media,
    retry_generated_storage,
)
from app.services.generated_media_consent import (
    GENERATED_MEDIA_CONSENT_VERSION,
    require_generated_media_consent,
)
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal, fake_clip, truncated_clip

if not (make_url(settings.database_url).database or "").endswith("_test"):
    pytest.skip("requires a *_test database", allow_module_level=True)
try:
    with sync_session() as _probe:
        _probe.execute(text("select 1 from fal_request_deletions limit 1"))
except Exception as _exc:  # noqa: BLE001 - unreachable or unmigrated => skip, never fail
    pytest.skip(f"test Postgres not ready: {type(_exc).__name__}", allow_module_level=True)

MODEL = jobs.HAPPY_WAN_PRIME_T2V
BOOT = {
    "prompt": "High-end football boot commercial. One shot. Anonymous athlete, no faces.",
    "duration": 3,
    "resolution": "720p",
    "aspect_ratio": "9:16",
    "audio": False,
}


class WorkerCrash(BaseException):
    """Stands in for a killed process: no `except Exception` catches it."""


class World:
    def __init__(self, db, user, item, fake, queue, objects, ctx):
        self.db, self.user, self.item = db, user, item
        self.fake, self.queue, self.objects, self.ctx = fake, queue, objects, ctx
        self.takes: set[str] = set()

    def quote(self, payload=None, model=MODEL):
        return jobs.quote_video_job(model, payload or BOOT)

    def submit(self, take="take-1", payload=None, model=MODEL, db=None, owner_id=None):
        self.takes.add(take)
        quote = self.quote(payload, model)
        return jobs.submit_video_job(
            db or self.db,
            owner_id=owner_id or self.user.id,
            item_id=self.item.id,
            take_key=take,
            model=model,
            payload=payload or BOOT,
            approved_digest=quote.approved_digest,
            ctx=self.ctx,
            client=self.fake.client(),
        )

    def drain(self, limit=60):
        ran = []
        while self.queue and len(ran) < limit:
            kind, operation_id, attempt = self.queue.pop(0)
            if kind == "poll":
                outcome = jobs.poll_video_job(
                    operation_id, attempt=attempt, client=self.fake.client()
                )
            else:
                outcome = jobs.admit_video_job(operation_id)
            ran.append((kind, outcome))
        return ran

    def op(self, operation_id) -> GeneratedMediaOperation:
        self.db.expire_all()
        return self.db.get(GeneratedMediaOperation, operation_id)

    def reservation(self, operation):
        return (
            self.db.execute(
                text("SELECT * FROM ai_cost_reservations WHERE id = :id"),
                {"id": operation.reservation_id},
            )
            .mappings()
            .one()
        )

    def poll(self, operation, attempt=0):
        return jobs.poll_video_job(operation.id, attempt=attempt, client=self.fake.client())

    def cancel(self, operation):
        return jobs.cancel_video_job(
            self.db,
            operation.id,
            owner_id=self.user.id,
            item_id=self.item.id,
            client=self.fake.client(),
        )

    def retry_storage(self, operation):
        retry_generated_storage(self.db, operation.id, owner_id=self.user.id, item_id=self.item.id)

    def age(self, minutes):
        """Only this creator's rows: the sweeps act on every row, so the clock never moves."""
        self.db.execute(
            text(
                "UPDATE generated_media_operations SET "
                "updated_at = updated_at - make_interval(mins => :minutes), "
                "expires_at = expires_at - make_interval(mins => :minutes) WHERE user_id = :id"
            ),
            {"minutes": minutes, "id": self.user.id},
        )
        self.db.commit()

    def reconcile(self, *, minutes=10):
        self.age(minutes)
        return reconcile_generated_media(self.db)

    def set_consent(self, version):
        self.db.execute(
            text("UPDATE users SET generated_media_consent_version = :version WHERE id = :id"),
            {"version": version, "id": self.user.id},
        )
        self.db.commit()

    def only_operation(self) -> GeneratedMediaOperation | None:
        self.db.rollback()
        return self.db.scalar(
            select(GeneratedMediaOperation).where(GeneratedMediaOperation.user_id == self.user.id)
        )


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def refuse(self, request):  # noqa: ANN001
        raise AssertionError(f"a test tried the real network: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(settings, "fal_key", SecretStr(FAKE_FAL_KEY))


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=3)


@pytest.fixture
def own_database():
    """Recovery sweeps act on every video row, so on a shared database (a laptop's ``pytest -n``,
    or the verify CLI) these tests take turns."""
    with sync_engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": DATABASE_LOCK})
        yield
        connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": DATABASE_LOCK})


@pytest.fixture
def world(monkeypatch, clip, own_database):
    for key, value in {
        "ai_cost_control_enabled": False,  # video is metered whatever the rollout flag says
        "ai_fal_monthly_budget_usd": 100,
        "ai_fal_video_budget_usd": 100,
        "ai_fal_max_request_usd": 1.0,
        "ai_development_monthly_budget_usd": 1000,
    }.items():
        monkeypatch.setattr(settings, key, value)
    queue: list[tuple[str, uuid.UUID, int]] = []
    monkeypatch.setattr(
        jobs, "enqueue_poll", lambda op, *, attempt, countdown: queue.append(("poll", op, attempt))
    )
    monkeypatch.setattr(jobs, "enqueue_admission", lambda op: queue.append(("admit", op, 0)))
    monkeypatch.setattr(jobs, "enqueue_poster", lambda asset_id: None)
    objects: dict[str, bytes] = {}

    def upload(local, path, mime):
        data = Path(local).read_bytes()
        if path in objects and objects[path] != data:
            raise ValueError("immutable object changed")
        objects[path] = data
        return storage.ObjectMetadata(path, "77", None, len(data), mime)

    def download(path, local, *, generation):
        assert generation == "77"
        Path(local).write_bytes(objects[path])

    monkeypatch.setattr(storage, "upload_local_file_immutable", upload)
    monkeypatch.setattr(storage, "download_generation_to_file", download)
    monkeypatch.setattr(
        storage,
        "signed_get_url_for_generation",
        lambda path, *, generation: f"https://signed.test/{path}?g={generation}",
    )
    with Session(sync_engine, expire_on_commit=False) as db:
        user = User(
            email=f"fal-{uuid.uuid4()}@example.test",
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
        item = PlanItem(content_plan_id=plan.id, position=0, idea="dribble")
        db.add(item)
        db.commit()
        ctx = RunContext(
            creator_id=str(user.id),
            usage_purpose="live_eval",
            test_run_id=f"fal:{uuid.uuid4()}",
            estimated_max_cost_usd=10,
            reservation_approved=True,
        )
        user_id, persona_id, plan_id = user.id, persona.id, plan.id
        world = World(db, user, item, FakeFal(media=clip), queue, objects, ctx)
        yield world
        db.rollback()
        # Every submit fal saw belongs to its own reservation, and each take has one at most.
        reached_fal = db.execute(
            text(
                "SELECT count(*) FROM ai_cost_reservations "
                "WHERE test_run_id = :run AND provider_started_at IS NOT NULL"
            ),
            {"run": ctx.test_run_id},
        ).scalar_one()
        assert len(world.fake.submits) <= reached_fal <= len(world.takes)
        db.execute(
            text("DELETE FROM ai_cost_reservations WHERE test_run_id = :run"),
            {"run": ctx.test_run_id},
        )
        db.execute(text("DELETE FROM content_plans WHERE id = :id"), {"id": plan_id})
        db.execute(text("DELETE FROM personas WHERE id = :id"), {"id": persona_id})
        db.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        db.execute(
            text("DELETE FROM fal_request_deletions WHERE request_id = ANY(:ids)"),
            {"ids": world.fake.request_ids},
        )
        db.commit()


def _assert_ready(world, operation):
    op = world.op(operation.id)
    assert (op.state, op.failure_code) == ("ready", None)
    assert op.actual_usd == Decimal("0.42") == op.estimate_usd
    assert op.price_version == jobs.CURRENT_PRICE_VERSION[MODEL]
    assert world.reservation(op)["status"] == "settled"
    assert float(world.reservation(op)["settled_cost_usd"]) == pytest.approx(0.42)
    asset = world.db.get(PlanItemAsset, op.asset_id)
    assert (asset.kind, asset.status, asset.duration_s) == (
        "video",
        "ready",
        pytest.approx(3, abs=0.1),
    )
    assert asset.analysis["source"] == "generated_scene"
    assert (asset.analysis["width"], asset.analysis["height"]) == (1080, 1920)
    assert asset.analysis["has_audio"] is False
    assert world.objects[op.original_path] == world.fake.media
    assert op.output_path == asset.gcs_path and op.output_path != op.original_path
    assert op.original_sha256 != op.content_sha256
    return op


# Row 1


def test_one_take_submits_once_and_a_second_tap_finds_it(world):
    first = world.submit()
    assert first.state == "queued" and first.provider_request_id == world.fake.request_ids[0]
    again = world.submit()
    assert again.id == first.id
    world.drain()
    op = _assert_ready(world, first)
    assert world.submit().id == op.id
    assert len(world.fake.submits) == 1
    assert world.fake.submits[0] == {"model": MODEL, "payload": BOOT}


def test_two_taps_at_the_same_time_submit_once(world, monkeypatch):
    results, errors = [], []
    has_room = jobs.has_room_sync

    def slowly(db, item_id):
        time.sleep(0.4)  # between the lookup and the insert, where unlocked taps would race
        return has_room(db, item_id)

    monkeypatch.setattr(jobs, "has_room_sync", slowly)

    def tap():
        try:
            with Session(sync_engine, expire_on_commit=False) as db:
                results.append(world.submit(db=db).id)
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=tap) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(set(results)) == 1
    assert len(world.fake.submits) == 1


def test_one_take_key_never_covers_two_requests(world):
    world.submit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit(payload={**BOOT, "prompt": "A different shot."})
    assert refused.value.code == "take_conflict"
    assert len(world.fake.submits) == 1


# Rows 2 and 3


def test_a_worker_lost_after_submit_is_finished_by_reconcile(world, monkeypatch):
    published = jobs.enqueue_poll
    monkeypatch.setattr(jobs, "enqueue_poll", lambda *a, **k: None)
    op = world.submit()
    monkeypatch.setattr(jobs, "enqueue_poll", published)
    assert world.queue == []
    world.reconcile()
    assert [kind for kind, *_ in world.queue] == ["poll"]
    world.drain()
    _assert_ready(world, op)
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize(
    "crash_in, left", [("reserve_paid_call", []), ("transition", ["released"])]
)
def test_a_crash_before_the_submit_never_reached_fal(world, monkeypatch, crash_in, left):
    """Just before the reservation, and just after it."""

    def crash(*args, **kwargs):
        raise WorkerCrash

    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, crash_in, crash)
        world.submit()
    op = world.only_operation()
    assert op.state == "pending"
    world.reconcile()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert world.fake.submits == []
    reservations = world.db.scalars(
        text("SELECT status FROM ai_cost_reservations WHERE test_run_id = :run"),
        {"run": world.ctx.test_run_id},
    ).all()
    assert reservations == left


def test_a_crash_while_fal_holds_the_request_is_unknown_and_never_resent(world):
    def crash():
        raise WorkerCrash

    world.fake.on_answer["submit"] = crash
    with pytest.raises(WorkerCrash):
        world.submit()
    op = world.only_operation()
    assert op.state == "submitting"
    world.reconcile()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert world.reservation(op)["status"] == "unknown"
    world.reconcile(minutes=60)
    assert world.submit().id == op.id and world.op(op.id).state == "unknown"
    assert len(world.fake.submits) == 1


def test_a_database_error_after_fal_accepts_keeps_the_request_id(world, monkeypatch):
    move, broken = jobs.transition, []

    def fails_once(operation, to, **kwargs):
        if to == "queued" and not broken:
            broken.append(to)
            raise OperationalError("UPDATE", {}, Exception("connection lost"))
        move(operation, to, **kwargs)

    monkeypatch.setattr(jobs, "transition", fails_once)
    op = world.submit()
    assert broken and (op.state, op.provider_request_id) == ("queued", world.fake.request_ids[0])
    world.drain()
    _assert_ready(world, op)


def test_a_submit_slower_than_reconcile_is_still_free_when_fal_failed(world):
    world.fake.on_answer["submit"] = world.reconcile
    op = world.submit()
    assert op.state == "queued"
    world.fake.fail_with = "runner_server_error"
    world.drain()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == ("failed", "released")


# Row 4


@pytest.mark.parametrize("behaviour", ["drop_response", "http_503", "garbled", "foreign_url"])
def test_a_lost_submit_response_is_unknown_and_never_resent(world, behaviour):
    world.fake.submit_behaviour = behaviour
    op = world.submit()
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert world.reservation(op)["status"] == "unknown"
    assert world.submit().id == op.id
    world.reconcile(minutes=60)
    world.drain()
    assert world.op(op.id).state == "unknown"
    assert len(world.fake.submits) == 1


# Row 5


@pytest.mark.parametrize("behaviour", ["http_422", "unreachable"])
def test_a_refused_submit_releases_the_reservation(world, behaviour):
    world.fake.submit_behaviour = behaviour
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "provider_rejected")
    assert world.reservation(op)["status"] == "released"


# Row 6


def test_cancel_while_queued_releases_the_charge(world):
    op = world.submit()
    cancelled = world.cancel(op)
    assert cancelled.state == "cancelled"
    assert world.reservation(cancelled)["status"] == "released"
    world.drain()
    assert world.op(op.id).state == "cancelled"
    assert world.fake.seen("status") == 0
    with pytest.raises(jobs.VideoJobRefused):
        world.cancel(op)


@pytest.mark.parametrize("answer", [202, 400, 404])
def test_a_cancel_fal_could_not_honour_keeps_the_paid_take(world, answer):
    world.fake.cancel_status = answer
    op = world.submit()
    assert world.cancel(op).state == "queued"
    world.drain()
    _assert_ready(world, op)


def test_a_poll_during_the_cancel_never_charges_a_job_fal_removed(world):
    op = world.submit()
    world.fake.status_code = 404
    world.fake.on_answer["cancel"] = lambda: world.poll(op)
    assert world.cancel(op).state == "cancelled"
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("cancelled", None)
    assert world.reservation(op)["status"] == "released"


def test_a_poll_already_under_way_never_charges_a_job_fal_removed(world):
    """The poll read the row before the cancel was written down, and answers before fal does."""
    op = world.submit()
    poll_done = threading.Event()
    cancel = threading.Thread(target=world.cancel, args=(op,))

    def cancel_starts():
        world.fake.on_answer = {"cancel": lambda: poll_done.wait(timeout=20)}
        cancel.start()
        while not world.fake.seen("cancel"):
            time.sleep(0.01)

    world.fake.status_code = 404
    world.fake.on_answer["status"] = cancel_starts
    outcome = world.poll(op)
    poll_done.set()
    cancel.join()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("cancelled", None)
    assert world.reservation(op)["status"] == "released"
    assert outcome == "waiting"


def test_a_crash_during_the_cancel_is_settled_by_the_next_poll(world, monkeypatch):
    """Nobody read whether fal removed the job for free, so its estimate counts."""

    def crash():
        raise WorkerCrash

    op = world.submit()
    world.fake.on_answer["cancel"] = crash
    with pytest.raises(WorkerCrash):
        world.cancel(op)
    world.db.rollback()
    world.fake.status_code = 404
    assert world.poll(op) == "waiting"
    monkeypatch.setattr(jobs, "CANCEL_ANSWER_WAIT", timedelta(0))
    world.poll(op)
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("cancelled", Decimal("0.42"))


def test_a_job_that_failed_before_the_cancel_is_not_called_cancelled(world):
    world.fake.cancel_status = 400
    world.fake.fail_with = "bad_request"
    op = world.submit()
    world.cancel(op)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")


def test_a_job_fal_stopped_is_cancelled_and_counts_the_estimate(world):
    world.fake.cancel_status = 202
    op = world.submit()
    world.cancel(op)
    world.fake.fail_with = "client_cancelled"
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("cancelled", Decimal("0.42"))
    assert world.reservation(op)["status"] == "settled"


# Row 7


def test_late_and_duplicate_deliveries_change_nothing(world):
    op = world.submit()
    world.drain()
    _assert_ready(world, op)
    before = (world.fake.seen("status"), world.fake.seen("download"), len(world.objects))
    for attempt in (0, 3):
        jobs.poll_video_job(op.id, attempt=attempt, client=world.fake.client())
        jobs.admit_video_job(op.id)
    world.drain()
    assert (world.fake.seen("status"), world.fake.seen("download"), len(world.objects)) == before
    assets = world.db.scalars(
        select(PlanItemAsset).where(PlanItemAsset.plan_item_id == world.item.id)
    ).all()
    assert len(assets) == 1


def test_a_late_take_never_replaces_another_take(world):
    first = world.submit("take-1")
    second = world.submit("take-2", payload={**BOOT, "prompt": "Another angle."})
    world.queue.reverse()
    world.drain()
    one, two = _assert_ready(world, first), _assert_ready(world, second)
    assert one.asset_id != two.asset_id
    assert one.provider_request_id != two.provider_request_id
    assert len(world.fake.submits) == 2


# Row 8


@pytest.mark.parametrize("budget", ["ai_fal_monthly_budget_usd", "ai_fal_video_budget_usd"])
def test_an_exhausted_budget_refuses_before_fal(world, monkeypatch, budget):
    monkeypatch.setattr(settings, budget, 0.01)
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "budget_unavailable")
    assert op.request_metadata["ledger_refusal"]["scope"].startswith("provider:fal")
    assert world.fake.requests == []


# Row 9


@pytest.mark.parametrize(
    "model, change, code",
    [
        ("alibaba/happy-wan/image-to-video", {}, "unpriced"),
        (MODEL, {"resolution": "1080p"}, "unpriced"),
        (MODEL, {"resolution": None}, "unpriced"),
        (MODEL, {"duration": "3"}, "unpriced"),
        (MODEL, {"duration": None}, "unpriced"),
        (MODEL, {"duration": 0}, "unpriced"),
        (MODEL, {"audio": True}, "unpriced"),
        (MODEL, {"hdr": True}, "unpriced"),
        (MODEL, {"duration": 8}, "over_request_ceiling"),
    ],
)
def test_an_unpriced_request_is_refused_before_anything(world, model, change, code):
    payload = {key: value for key, value in {**BOOT, **change}.items() if value is not None}
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.quote_video_job(model, payload)
    assert refused.value.code == code
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.submit_video_job(
            world.db,
            owner_id=world.user.id,
            item_id=world.item.id,
            take_key="take-1",
            model=model,
            payload=payload,
            approved_digest="0" * 64,
            ctx=world.ctx,
            client=world.fake.client(),
        )
    assert refused.value.code == code
    assert world.fake.requests == []
    assert (
        world.db.scalar(
            select(GeneratedMediaOperation.id).where(
                GeneratedMediaOperation.user_id == world.user.id
            )
        )
        is None
    )


def test_an_approval_for_another_request_is_refused(world):
    approved = world.quote({**BOOT, "prompt": "What the creator saw."}).approved_digest
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.submit_video_job(
            world.db,
            owner_id=world.user.id,
            item_id=world.item.id,
            take_key="take-1",
            model=MODEL,
            payload=BOOT,
            approved_digest=approved,
            ctx=world.ctx,
            client=world.fake.client(),
        )
    assert refused.value.code == "digest_mismatch"
    assert world.fake.requests == []


@pytest.mark.parametrize("estimate", [0, -0.1, float("nan")])
def test_the_ledger_refuses_a_fal_call_without_a_price(world, estimate):
    with pytest.raises(AiCostControlPolicyError):
        reserve_paid_call(
            PaidCallRequest(
                idempotency_key=f"fal-test:{uuid.uuid4()}",
                feature="generated_video",
                model=MODEL,
                estimated_cost_usd=estimate,
                ctx=world.ctx,
                provider="fal",
                capability="video",
                price_version="test",
            )
        )


# Row 10


@pytest.mark.parametrize(
    "link, answer",
    [
        ("result_status", 404),
        ("result_status", 410),
        ("download_status", 403),
        ("download_status", 404),
        ("download_status", 410),
    ],
)
def test_an_expired_provider_link_stores_nothing_and_settles(world, link, answer):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "result_expired")
    assert op.actual_usd == Decimal("0.42")
    assert world.reservation(op)["status"] == "settled"
    assert world.objects == {} and op.asset_id is None and op.pending_content is None


@pytest.mark.parametrize("link", ["result_status", "download_status"])
@pytest.mark.parametrize("answer", [401, 429, 500])
def test_an_answer_that_says_nothing_about_the_job_is_asked_again(world, link, answer):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain(limit=6)
    assert world.op(op.id).state == "queued"
    assert world.reservation(world.op(op.id))["status"] == "provider_started"
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


# Row 11


def test_another_creators_operation_reads_as_not_found(world):
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.main import app

    op = world.submit()
    world.drain()
    _assert_ready(world, op)
    other = User(id=uuid.uuid4(), email="other@example.test")
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    try:
        client = TestClient(app)
        path = f"/plan-items/{world.item.id}/generated-media/{op.id}"
        app.dependency_overrides[get_current_user] = lambda: other
        foreign = client.get(path)
        app.dependency_overrides[get_current_user] = lambda: world.user
        own = client.get(path)
    finally:
        app.dependency_overrides.clear()
    assert foreign.status_code == 404
    assert "signed.test" not in foreign.text and "http" not in foreign.text
    assert own.status_code == 200 and own.json()["preview_url"].startswith("https://signed.test/")


def test_the_admin_view_shows_costs_and_checksums_without_media_links(world, monkeypatch):
    from app.main import app

    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    monkeypatch.setattr(settings, "admin_api_key", "admin-test")
    client = TestClient(app)
    path = f"/admin/generated-media/{op.id}"
    assert client.get(path).status_code in {401, 403, 422}
    response = client.get(path, headers={"X-Admin-Token": "admin-test"})
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "ready"
    assert (body["estimate_usd"], body["actual_usd"]) == (0.42, 0.42)
    assert body["price_version"] == op.price_version
    assert body["ledger_status"] == "settled"
    assert (body["content_sha256"], body["original_sha256"]) == (
        op.content_sha256,
        op.original_sha256,
    )
    for secret in ("http", "signed.test", op.output_path, op.original_path):
        assert secret not in response.text


# Row 12


def _encoded(*options: str) -> bytes:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "clip.mp4"
        source = ("-f", "lavfi", "-i", "testsrc2=size=180x320:rate=24:duration=1")
        subprocess.run(["ffmpeg", "-v", "error", *source, *options, str(path)], check=True)
        return path.read_bytes()


def _damaged_in_the_middle(clip: bytes) -> bytes:
    """Every frame is still listed and still comes out of the decoder, some of them broken."""
    middle = len(clip) // 2
    return clip[:middle] + bytes(400) + clip[middle + 400 :]


MALFORMED = {
    "truncated": lambda clip: (truncated_clip(clip), None),
    "damaged": lambda clip: (_damaged_in_the_middle(clip), None),
    "not_an_mp4": lambda clip: (b"<html>expired</html>" * 50, None),
    "wrong_codec": lambda clip: (_encoded("-c:v", "mpeg4"), None),
    "wrong_pixels": lambda clip: (_encoded("-c:v", "libx264", "-pix_fmt", "yuv444p"), None),
    "size_differs": lambda clip: (clip, len(clip) + 1),
    "over_the_cap": lambda clip: (clip, jobs.MAX_PROVIDER_VIDEO_BYTES + 1),
}


@pytest.mark.parametrize("case", MALFORMED)
def test_malformed_media_is_never_stored_and_settles_at_the_charge(world, clip, case):
    world.fake.media, world.fake.reported_size = MALFORMED[case](clip)
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "malformed_output")
    assert world.objects == {} and op.asset_id is None and op.pending_content is None
    assert op.actual_usd == Decimal("0.42")
    reservation = world.reservation(op)
    assert (reservation["status"], float(reservation["settled_cost_usd"])) == (
        "settled",
        pytest.approx(0.42),
    )
    if case == "over_the_cap":
        assert world.fake.seen("download") == 0


@pytest.mark.parametrize(
    "reported, charge",
    [(2.5, "0.35"), (3.5, "0.49"), (None, "0.42"), (3000, "0.42"), ("3.0", "0.42")],
)
def test_the_charge_follows_the_length_fal_reports(world, reported, charge):
    """No length, or one nobody could have asked for, counts the approved estimate."""
    world.fake.reported_duration_s = reported
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd, op.estimate_usd) == ("ready", Decimal(charge), Decimal("0.42"))
    assert float(world.reservation(op)["settled_cost_usd"]) == pytest.approx(float(charge))


# Row 13


def test_no_consent_means_no_row_and_no_fal_call(world):
    world.set_consent(None)
    with pytest.raises(HTTPException) as refused:
        world.submit()
    assert refused.value.status_code == 403
    assert world.fake.requests == []
    assert world.only_operation() is None


@pytest.mark.parametrize("polls_first", [0, 2])
def test_a_notice_bumped_after_submit_stops_before_the_fetch(world, polls_first):
    op = world.submit()
    world.drain(limit=polls_first)
    world.set_consent("older")
    asked = len(world.fake.requests)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "consent_required")
    assert len(world.fake.requests) == asked and world.fake.seen("download") == 0
    assert world.reservation(op)["status"] == "settled"
    assert float(world.reservation(op)["settled_cost_usd"]) == pytest.approx(0.42)
    assert world.db.get(FalRequestDeletion, op.provider_request_id) is not None


# Row 14


@pytest.mark.parametrize(
    "error_type, ledger, actual",
    [
        ("runner_server_error", "released", None),
        ("runner_disconnected", "released", None),
        ("bad_request", "settled", Decimal("0.42")),
        ("a_type_fal_adds_later", "settled", Decimal("0.42")),
    ],
)
def test_a_failed_job_is_free_only_when_fal_says_so(world, error_type, ledger, actual):
    world.fake.fail_with = error_type
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")
    assert (world.reservation(op)["status"], op.actual_usd) == (ledger, actual)
    assert world.fake.seen("download") == 0


# Row 15


def test_storage_retries_use_the_kept_bytes_without_fal(world, monkeypatch):
    working = storage.upload_local_file_immutable

    def broken(*args, **kwargs):
        raise OSError("storage offline")

    monkeypatch.setattr(storage, "upload_local_file_immutable", broken)
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("provider_complete", "storage_failed")
    assert op.pending_content == world.fake.media
    tries = 1
    with monkeypatch.context() as no_encode:
        no_encode.setattr(jobs, "make_phone_copy", broken)
        while world.reconcile()["videos"]["admitted"]:
            world.drain()
            tries += 1
    assert tries == jobs.MAX_ADMISSION_TRIES
    monkeypatch.setattr(storage, "upload_local_file_immutable", working)
    world.retry_storage(op)
    world.drain()
    _assert_ready(world, op)
    assert world.fake.seen("download") == 1


def test_a_worker_killed_on_every_try_still_leaves_the_creator_a_retry(world, monkeypatch):
    def killed(*args):
        raise WorkerCrash

    op = world.submit()
    world.drain(limit=1 + world.fake.polls_before_complete)
    with monkeypatch.context() as dying:
        dying.setattr(jobs, "make_phone_copy", killed)
        dying.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
        for _ in range(jobs.MAX_ADMISSION_TRIES):
            with pytest.raises(WorkerCrash):
                jobs.admit_video_job(op.id)
    world.queue.clear()
    assert world.reconcile()["videos"]["admitted"] == 0
    assert operation_response(world.op(op.id))["retryable"]
    monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
    world.retry_storage(world.op(op.id))
    world.drain()
    _assert_ready(world, op)


def test_the_paid_bytes_are_kept_before_a_render_worker_is_needed(world):
    op = world.submit()
    assert world.drain(limit=3)[-1] == ("poll", "complete")
    op = world.op(op.id)
    assert (op.state, op.pending_content) == ("provider_complete", world.fake.media)
    assert op.actual_usd == Decimal("0.42")
    world.fake.download_status = 404
    world.drain()
    _assert_ready(world, op)


def test_two_admissions_store_one_clip(world, monkeypatch):
    encode, seen = jobs.make_phone_copy, []

    def slowly(source, target):
        encode(source, target)
        if not seen:
            seen.append(jobs.admit_video_job(op.id))
            monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))  # the first one is dead
            seen.append(jobs.admit_video_job(op.id))

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    assert world.drain()[-1] == ("admit", "superseded")
    assert seen == ["busy", "ready"]
    _assert_ready(world, op)
    assets = text("SELECT count(*) FROM plan_item_assets WHERE plan_item_id = :id")
    assert world.db.scalar(assets, {"id": world.item.id}) == 1


def _fill_visuals(world):
    world.db.execute(
        text(
            "INSERT INTO plan_item_assets (id, user_id, plan_item_id, kind, status, gcs_path) "
            "SELECT gen_random_uuid(), :user, :item, 'image', 'ready', 'fill/' || n "
            "FROM generate_series(1, 100) n"
        ),
        {"user": world.user.id, "item": world.item.id},
    )
    world.db.commit()


def test_full_visuals_keep_the_paid_bytes_until_there_is_room(world):
    op = world.submit()
    _fill_visuals(world)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("provider_complete", "visuals_full")
    assert op.pending_content == world.fake.media and world.objects == {}
    world.reconcile(minutes=23 * 60)
    assert world.queue == []  # only the creator can make room, so nothing wakes a worker
    world.db.execute(
        text("DELETE FROM plan_item_assets WHERE plan_item_id = :id AND gcs_path = 'fill/1'"),
        {"id": world.item.id},
    )
    world.db.commit()
    world.retry_storage(op)
    world.reconcile(minutes=2 * 60)  # a retry keeps the bytes for another day
    world.drain()
    _assert_ready(world, op)


def test_bytes_nobody_made_room_for_are_dropped_after_a_day(world):
    op = world.submit()
    _fill_visuals(world)
    world.age(23 * 60)  # fal was slow: the day starts when the bytes arrive
    world.drain()
    world.reconcile(minutes=23 * 60)
    assert world.op(op.id).pending_content == world.fake.media
    world.reconcile(minutes=2 * 60)
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "result_expired")
    assert op.pending_content is None and world.objects == {} and world.queue == []
    assert world.reservation(op)["status"] == "settled"
    world.retry_storage(op)
    assert world.queue == [] and len(world.fake.submits) == 1


def test_deleting_the_visual_deletes_fals_file_too(world, monkeypatch):
    from app.auth import get_current_user
    from app.main import app

    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    for name in ("delete_object_best_effort", "delete_object_generation_best_effort"):
        monkeypatch.setattr(
            storage, name, lambda path, **_kw: world.objects.pop(path, None) is not None
        )
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    app.dependency_overrides[get_current_user] = lambda: world.user
    try:
        path = f"/plan-items/{world.item.id}/assets/{op.asset_id}"
        response = TestClient(app).delete(path)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    assert world.objects == {}


def test_bytes_that_expire_during_the_encode_are_not_revived(world, monkeypatch):
    encode = jobs.make_phone_copy

    def slowly(source, target):
        encode(source, target)
        world.reconcile(minutes=25 * 60)

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code, op.asset_id) == ("failed", "result_expired", None)


# Row 16


@pytest.mark.parametrize(
    "fail_with, state, ledger",
    [(None, "ready", "settled"), ("runner_server_error", "failed", "released")],
)
def test_the_charge_and_the_row_commit_together(world, monkeypatch, fail_with, state, ledger):
    """A crash between them leaves neither, and the next poll writes both."""

    def crash(*args, **kwargs):
        raise WorkerCrash

    world.fake.fail_with = fail_with
    op = world.submit()
    world.drain(limit=2)
    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "transition", crash)
        world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("queued", None)
    assert world.reservation(op)["status"] == "provider_started"
    world.reconcile()
    world.drain()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == (state, ledger)


@pytest.mark.parametrize("cost", [Decimal("1"), None])
def test_a_closed_call_keeps_its_first_booking(world, cost):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    key = world.reservation(op)["idempotency_key"]
    assert close_paid_call(world.db, key, cost_usd=cost, resolved_model=MODEL) == op.actual_usd
    assert world.reservation(op)["status"] == "settled"


def test_a_crash_after_fal_removed_the_job_leaves_row_and_ledger_agreeing(world, monkeypatch):
    def crash(*args, **kwargs):
        raise WorkerCrash

    op = world.submit()
    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "transition", crash)
        world.cancel(op)
    world.db.rollback()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == ("queued", "provider_started")


def test_two_polls_at_once_settle_and_keep_one_result(world):
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.queue.clear()
    together = threading.Barrier(2)
    world.fake.on_answer["download"] = lambda: together.wait(timeout=20)
    outcomes = []
    polls = [threading.Thread(target=lambda: outcomes.append(world.poll(op))) for _ in range(2)]
    for poll in polls:
        poll.start()
    for poll in polls:
        poll.join()
    assert sorted(outcomes) == ["complete", "skipped"]
    assert [kind for kind, *_ in world.queue] == ["admit"]
    world.drain()
    _assert_ready(world, op)


def test_a_late_poll_never_fails_a_take_whose_bytes_are_kept(world):
    world.fake.polls_before_complete = 0
    op = world.submit()

    def another_poll_finishes():
        world.fake.on_answer.clear()
        world.fake.result_status = 200
        assert world.poll(op) == "complete"

    world.fake.result_status = 422
    world.fake.on_answer["result"] = another_poll_finishes
    assert world.poll(op) == "skipped"
    world.drain()
    _assert_ready(world, op)


# Row 17


async def _erase(user: User, monkeypatch) -> list[uuid.UUID]:
    from app.routes import me
    from app.tasks import account_lifecycle

    key = Fernet.generate_key().decode()
    monkeypatch.setattr(me.settings, "token_encryption_key", key)
    dispatch = AsyncMock()
    monkeypatch.setattr(me, "_delete_job_storage_after_commit", dispatch)
    monkeypatch.setattr(account_lifecycle.purge_user_storage, "delay", lambda *_a: None)
    token = Fernet(key.encode()).encrypt(str(user.id).encode()).decode()
    async with AsyncSessionLocal() as db:
        response = await me.confirm_account_deletion(me.DeleteConfirmBody(token=token), user, db)
    assert response.status_code == 204
    return [call.args[0] for call in dispatch.await_args_list]


@pytest.mark.asyncio
async def test_account_erasure_deletes_the_payload_fal_keeps(world, monkeypatch):
    op = world.submit()
    operation_id, request_id, owner_id = op.id, op.provider_request_id, world.user.id
    outboxes = await _erase(world.user, monkeypatch)
    world.db.expire_all()
    assert world.db.get(GeneratedMediaOperation, operation_id) is None
    assert world.db.get(FalRequestDeletion, request_id) is not None
    world.fake.delete_statuses = [400, 200]
    assert jobs.sweep_fal_request_deletions(client=world.fake.client())["retry"] == 1
    world.db.expire_all()
    row = world.db.get(FalRequestDeletion, request_id)
    assert row.attempts == 1 and row.next_attempt_at > datetime.now(UTC)
    row.next_attempt_at = datetime.now(UTC)
    world.db.commit()
    assert jobs.sweep_fal_request_deletions(client=world.fake.client())["deleted"] == 1
    world.db.expire_all()
    assert world.db.get(FalRequestDeletion, request_id) is None
    world.drain()  # a poll that was already queued finds the row gone and stops
    for outbox_id in outboxes:
        world.db.execute(
            text("DELETE FROM job_storage_deletions WHERE id = :id"), {"id": outbox_id}
        )
    world.db.execute(
        text("DELETE FROM job_storage_deletions WHERE object_prefixes @> CAST(:p AS jsonb)"),
        {"p": f'["users/{owner_id}/"]'},
    )
    world.db.commit()


def test_deleting_the_post_deletes_the_payload_fal_keeps(world):
    op = world.submit()
    request_id = op.provider_request_id
    world.db.execute(text("DELETE FROM plan_items WHERE id = :id"), {"id": world.item.id})
    world.db.commit()
    assert world.db.get(FalRequestDeletion, request_id) is not None


def test_an_erasure_during_the_submit_still_deletes_the_payload(world):
    """fal answers while the erasure has deleted the rows and not committed yet."""
    erasure = sync_engine.connect()

    def finish():
        time.sleep(0.5)
        erasure.commit()
        erasure.close()

    finisher = threading.Thread(target=finish)

    def erase():
        erasure.execute(
            text("DELETE FROM generated_media_operations WHERE user_id = :id"),
            {"id": world.user.id},
        )
        finisher.start()

    world.fake.on_answer["submit"] = erase
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    finisher.join()
    assert refused.value.code == "operation_removed"
    assert world.db.get(FalRequestDeletion, world.fake.request_ids[0]) is not None
    assert world.queue == []


# Row 18


def test_a_slow_job_goes_unknown_and_reconcile_still_finishes_it(world):
    world.fake.polls_before_complete = 10_000
    op = world.submit()
    world.drain(limit=200)
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert op.provider_request_id and world.reservation(op)["status"] == "provider_started"
    world.fake.polls_before_complete = 0
    world.reconcile()
    world.drain()
    _assert_ready(world, op)


def test_a_request_fal_no_longer_knows_settles_at_the_estimate(world):
    world.fake.status_code = 404
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_request_missing")
    assert world.reservation(op)["status"] == "settled"


# Row 19


@pytest.mark.parametrize(
    "key, environment, loads",
    [
        (FAKE_FAL_KEY, "development", True),
        ("0f7b6c1e-5c1d-4d0e-9c44-aaaaaaaaaaaa:0123456789abcdef0123456789abcdef", "lab", False),
        ("", "development", False),
        (FAKE_FAL_KEY, "production", False),
    ],
)
def test_the_fake_transport_never_starts_with_a_real_key(key, environment, loads):
    def load():
        return Settings(
            fal_fake_transport=True, fal_key=SecretStr(key), ai_usage_environment=environment
        )

    if loads:
        assert load().fal_fake_transport is True
    else:
        with pytest.raises(ValidationError):
            load()


# Row 20


def test_a_call_without_the_fake_server_is_refused(world):
    user = world.db.get(User, world.user.id)
    with pytest.raises(AssertionError, match="real network"):
        fal_transport.submit(require_generated_media_consent(user), MODEL, BOOT)


# Row 21


def test_fal_is_told_not_to_rerun_a_paid_job(world):
    world.submit()
    (submit,) = [r for r in world.fake.requests if r.method == "POST"]
    assert submit.headers["X-Fal-No-Retry"] == "1"


def test_the_lifecycle_rejects_edges_the_table_lacks(world):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    for to in ("queued", "submitting", "failed"):
        with pytest.raises(jobs.IllegalTransition):
            jobs.transition(op, to)
    lost = GeneratedMediaOperation(state="unknown", provider_request_id=None)
    with pytest.raises(jobs.IllegalTransition):
        jobs.transition(lost, "failed")
    assert op.state == "ready"
