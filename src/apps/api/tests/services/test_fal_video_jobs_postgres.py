"""Paid fal video jobs on real Postgres with a fake fal server (KRI-1818).

The failure list this file covers is docs/pipelines/generated-media-fal.md, "Video jobs: failure
modes". Each `# Row N` heading is a row of that table. Real HTTP transport raises, so no test here
can reach fal or any paid provider. The `world` fixture proves at teardown at most one provider
submit per take.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from celery.app.task import Task
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import Text, cast, event, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import (
    AiCostControlPolicyError,
    ProviderOutcomeUnknownError,
    RunContext,
)
from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import Settings, settings
from app.database import engine, sync_engine, sync_session
from app.models import (
    ContentPlan,
    CreationThread,
    CreatorEditorialTasteExample,
    FalRequestDeletion,
    GeneratedMediaOperation,
    Job,
    JobStorageDeletion,
    Persona,
    PlanItem,
    PlanItemAsset,
    User,
)
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.ai_cost_control import (
    PaidCallRequest,
    close_paid_call,
    mark_paid_call_started,
    reservation_for_key,
    reserve_paid_call,
)
from app.services.generated_media import (
    get_generated_operation,
    operation_response,
    reconcile_generated_media,
    retry_generated_storage,
)
from app.services.generated_media_admission import admit_generated_asset, persist_generated_asset
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from app.services.generated_scenes import scenes_started_today
from app.services.job_storage_paths import project_media_reference_lock_key
from app.services.phone_sources import PHONE_VISUALS_FIELD
from app.services.visual_pool_capacity import VisualsFull
from app.tasks.account_lifecycle import purge_job_storage
from app.tasks.fal_video_jobs import poll_fal_video_job
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal, fake_clip, truncated_clip
from tests.services.test_generated_media_admission import png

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
        self.user_id = user.id  # outlives the row
        self.fake, self.queue, self.objects, self.ctx = fake, queue, objects, ctx
        self.takes: set[str] = set()
        self.countdowns: list[int] = []
        self.undeletable = "nothing"  # part of a path whose delete fails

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

    def drain(self, limit=400, *, polls_only=False):
        ran = []
        while self.queue and len(ran) < limit:
            if polls_only and self.queue[0][0] != "poll":
                break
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

    def cancel(self, operation, *, once_written=None):
        with Session(sync_engine, expire_on_commit=False) as db:
            if once_written:
                event.listen(db, "after_commit", lambda _db: once_written(), once=True)
            return jobs.cancel_video_job(
                db,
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
                "created_at = created_at - make_interval(mins => :minutes), "
                "updated_at = updated_at - make_interval(mins => :minutes), "
                "expires_at = expires_at - make_interval(mins => :minutes) WHERE user_id = :id"
            ),
            {"minutes": minutes, "id": self.user.id},
        )
        self.db.expire_all()
        mine = GeneratedMediaOperation.user_id == self.user.id
        for operation in self.db.scalars(select(GeneratedMediaOperation).where(mine)):
            since = {
                asked: (datetime.fromisoformat(then) - timedelta(minutes=minutes)).isoformat()
                for asked, then in operation.request_metadata.get("gone_since", {}).items()
            }
            if since:
                # Not through the row, which would look as if it had just moved.
                self.db.execute(
                    text(
                        "UPDATE generated_media_operations SET request_metadata = "
                        "jsonb_set(request_metadata, '{gone_since}', CAST(:since AS jsonb)) "
                        "WHERE id = :id"
                    ),
                    {"since": json.dumps(since), "id": operation.id},
                )
        self.db.commit()

    def reconcile(self, *, minutes=10) -> list[str]:
        """What the sweep dispatched for this creator. It also finds rows other tests left."""
        self.age(minutes)
        reconcile_generated_media(self.db)
        mine = set(
            self.db.scalars(
                select(GeneratedMediaOperation.id).where(
                    GeneratedMediaOperation.user_id == self.user.id
                )
            )
        )
        self.queue[:] = [entry for entry in self.queue if entry[1] in mine]
        return [kind for kind, *_ in self.queue]

    def delete_row(self, table, row_id):
        """As another request does it: in its own transaction."""
        with sync_engine.begin() as connection:
            connection.execute(text(f"DELETE FROM {table} WHERE id = :id"), {"id": row_id})

    def ledger(self) -> list[tuple[str, float | None]]:
        with sync_engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT status, settled_cost_usd::float FROM ai_cost_reservations "
                    "WHERE test_run_id = :run ORDER BY created_at"
                ),
                {"run": self.ctx.test_run_id},
            )
            return [tuple(row) for row in rows]

    def set_consent(self, version):
        self.db.execute(
            text("UPDATE users SET generated_media_consent_version = :version WHERE id = :id"),
            {"version": version, "id": self.user.id},
        )
        self.db.commit()

    def only_operation(self) -> GeneratedMediaOperation | None:
        self.db.rollback()
        self.db.expire_all()
        return self.db.scalar(
            select(GeneratedMediaOperation).where(GeneratedMediaOperation.user_id == self.user_id)
        )


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def refuse(self, request):  # noqa: ANN001
        raise AssertionError(f"a test tried the real network: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(settings, "fal_key", SecretStr(FAKE_FAL_KEY))


@pytest.fixture(scope="module")
def clip() -> bytes:
    """With sound, so a silent copy proves that we removed it."""
    return fake_clip(duration_s=3, audio=True)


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

    def enqueue_poll(op, *, attempt, countdown):
        queue.append(("poll", op, attempt))
        world.countdowns.append(countdown)

    monkeypatch.setattr(jobs, "enqueue_poll", enqueue_poll)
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

    def delete(path, **_generation):
        """Like GCS: an object that is already gone counts as deleted."""
        if world.undeletable in path:
            return False
        objects.pop(path, None)
        return True

    def delete_prefix(prefix, *, exclude_paths=None, **_options):
        """Like GCS: protected keys stay and do not count against an empty folder."""
        kept = [
            path
            for path in list(objects)
            if path.startswith(prefix) and path not in (exclude_paths or ()) and not delete(path)
        ]
        status = "partial" if kept else "verified_empty"
        return storage.PrefixDeletionResult(status, remaining=len(kept))

    monkeypatch.setattr(storage, "delete_prefix_verified", delete_prefix)
    monkeypatch.setattr(storage, "delete_object_best_effort", delete)
    monkeypatch.setattr(storage, "delete_object_generation_best_effort", delete)
    monkeypatch.setattr(storage, "upload_local_file_immutable", upload)
    monkeypatch.setattr(storage, "download_generation_to_file", download)
    monkeypatch.setattr(
        storage,
        "signed_get_url_for_generation",
        lambda path, *, generation: f"https://signed.test/{path}?g={generation}",
    )
    with Session(sync_engine, expire_on_commit=False) as db:
        user, persona, plan, item = _creator(db)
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
        reached_fal = db.execute(
            text(
                "SELECT count(*) FROM ai_cost_reservations "
                "WHERE test_run_id = :run AND provider_started_at IS NOT NULL"
            ),
            {"run": ctx.test_run_id},
        ).scalar_one()
        ended = db.execute(
            text(
                "SELECT o.state, o.actual_usd, r.status, r.settled_cost_usd "
                "FROM generated_media_operations o "
                "JOIN ai_cost_reservations r ON r.id = o.reservation_id WHERE o.user_id = :id "
                "AND o.state IN ('provider_complete', 'ready', 'failed', 'cancelled')"
            ),
            {"id": user_id},
        ).all()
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
        # The storage deletions this creator's takes queued as their rows went.
        db.execute(
            text("DELETE FROM job_storage_deletions WHERE object_prefixes::text LIKE :mine"),
            {"mine": f'%"users/{user_id}/%'},
        )
        db.commit()
    # Checked last: what a failed run leaves behind uses up the next one's budget.
    # Every submit fal saw belongs to its own reservation, and each take has one at most.
    assert len(world.fake.submits) <= reached_fal <= len(world.takes)
    for state, charged, status, booked in ended:
        assert (status, booked) == ("settled" if charged else "released", charged), state


def _creator(db):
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
    return user, persona, plan, item


def _over_http(world, method, path, **kwargs):
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.main import app

    user = User(id=world.user.id, email="creator@example.test")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    try:
        return TestClient(app).request(method, path, **kwargs)
    finally:
        app.dependency_overrides.clear()
        # Each call runs on its own event loop; a pooled connection is bound to the one before.
        engine.sync_engine.dispose(close=False)


def _account_deletion(world, monkeypatch):
    """The call that erases the account, and the mock that would erase its files."""
    from app.routes import me
    from app.tasks import account_lifecycle

    key = Fernet.generate_key()
    dispatch = AsyncMock()
    monkeypatch.setattr(settings, "token_encryption_key", key.decode())
    monkeypatch.setattr(me, "_delete_job_storage_after_commit", dispatch)
    monkeypatch.setattr(account_lifecycle.purge_user_storage, "delay", lambda *_args: None)
    body = {"token": Fernet(key).encrypt(str(world.user.id).encode()).decode()}
    return lambda: _over_http(world, "POST", "/me/account/delete-confirm", json=body), dispatch


def _wait_until_blocked(wanted=1, *, or_ended=None):
    """Until that many connections wait for a row another one holds, or until the thread
    ``or_ended`` is done. Tests that wait for their turn (``own_database``) wait for an advisory
    lock and do not count."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock' AND wait_event <> 'advisory'"
    )
    with sync_engine.connect() as connection:
        for _ in range(1000):
            ended = or_ended is not None and not or_ended.is_alive()
            if ended or connection.execute(query).scalar_one() >= wanted:
                return
            connection.rollback()
            time.sleep(0.01)
    raise AssertionError("nothing waits for a lock")


def _streams(media: bytes) -> list[dict]:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as file:
        file.write(media)
        file.flush()
        found = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", file.name],
            check=True,
            capture_output=True,
        ).stdout
    return json.loads(found)["streams"]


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
    (picture,) = _streams(world.objects[op.output_path])  # one stream: no sound
    assert (picture["width"], picture["height"]) == (1080, 1920)
    assert (picture["codec_name"], picture["avg_frame_rate"]) == ("h264", "30/1")
    assert world.objects[op.original_path] == world.fake.media
    assert {stream["codec_type"] for stream in _streams(world.fake.media)} == {"video", "audio"}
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
    assert world.reconcile() == ["poll"]
    world.drain()
    _assert_ready(world, op)
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize(
    "crash_in, state, left",
    [
        ("reserve_paid_call", "pending", []),
        ("transition", "pending", [("released", None)]),
        ("mark_paid_call_started", "submitting", [("released", None)]),
    ],
)
def test_a_crash_before_the_submit_never_reached_fal(world, monkeypatch, crash_in, state, left):

    def crash(*args, **kwargs):
        raise WorkerCrash

    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, crash_in, crash)
        world.submit()
    op = world.only_operation()
    assert op.state == state
    world.reconcile()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert world.fake.submits == [] and world.ledger() == left


@pytest.mark.parametrize("stalls_in", ["reserve_paid_call", "mark_paid_call_started"])
def test_a_submitter_that_wakes_up_after_reconcile_never_reaches_fal(world, monkeypatch, stalls_in):
    real = getattr(jobs, stalls_in)

    def slowly(argument):
        world.reconcile()
        return real(argument)

    monkeypatch.setattr(jobs, stalls_in, slowly)
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert world.fake.requests == [] and world.ledger() == [("released", None)]


def test_a_post_deleted_before_the_submit_spends_nothing(world, monkeypatch):
    def deleted_meanwhile(request):
        world.delete_row("plan_items", world.item.id)
        return reserve_paid_call(request)

    monkeypatch.setattr(jobs, "reserve_paid_call", deleted_meanwhile)
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    assert refused.value.code == "operation_removed"
    assert world.fake.requests == [] and world.ledger() == [("released", None)]


def test_reconcile_never_releases_a_call_that_is_just_starting(world, monkeypatch):
    """The stalled submitter asks to start between reconcile's look and its commit."""

    def crash(*args):
        raise WorkerCrash

    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "mark_paid_call_started", crash)
        world.submit()
    receipt, _ = reservation_for_key(jobs._ledger_key(world.only_operation().id))
    move, started = jobs.transition, []

    def start():
        try:
            mark_paid_call_started(receipt)
            started.append(True)
        except ProviderOutcomeUnknownError:
            started.append(False)

    submitter = threading.Thread(target=start)

    def slowly(operation, to, **kwargs):
        submitter.start()
        time.sleep(0.4)
        move(operation, to, **kwargs)

    monkeypatch.setattr(jobs, "transition", slowly)
    world.reconcile()
    submitter.join()
    assert started == [False] and world.ledger() == [("released", None)]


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


def _die(*_args):
    raise WorkerCrash


def _fails_once(monkeypatch, failing_move):
    move, broken = jobs.transition, []

    def fails_once(operation, to, **kwargs):
        if to == failing_move and not broken:
            broken.append(to)
            raise OperationalError("UPDATE", {}, Exception("connection lost"))
        move(operation, to, **kwargs)

    monkeypatch.setattr(jobs, "transition", fails_once)
    return broken


def test_a_database_error_after_fal_accepts_keeps_the_request_id(world, monkeypatch):
    broken = _fails_once(monkeypatch, "queued")
    op = world.submit()
    assert broken and (op.state, op.provider_request_id) == ("queued", world.fake.request_ids[0])
    world.drain()
    _assert_ready(world, op)


def test_a_submit_never_deadlocks_with_an_account_deletion(world, monkeypatch):
    """The deletion holds the post and is about to delete the user. The new row needs both."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    answers, deleting = [], threading.Event()

    def before_the_user_goes(_connection, _cursor, statement, *_rest):
        if statement.startswith("DELETE FROM users"):
            deleting.set()
            _wait_until_blocked()

    event.listen(engine.sync_engine, "before_cursor_execute", before_the_user_goes)
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))
    try:
        deletion.start()
        assert deleting.wait(timeout=20)
        with pytest.raises(ValueError, match="Plan item not found"):
            world.submit()
        world.db.rollback()
        deletion.join()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_the_user_goes)
    assert answers == [204]
    assert world.fake.submits == [] and world.ledger() == []


def test_a_submit_never_deadlocks_with_a_writer_that_holds_the_creator(world):
    """Saving a taste profile locks the creator and then adds rows that name the post."""
    holding, saved = threading.Event(), []

    def save_taste():
        with sync_session() as db:
            db.get_one(User, world.user_id, with_for_update=True)
            holding.set()
            _wait_until_blocked()
            db.add(
                CreatorEditorialTasteExample(
                    user_id=world.user_id,
                    plan_item_id=item_id,
                    source_sha256="0" * 64,
                    content={},
                )
            )
            db.commit()
            saved.append(True)

    item_id = world.item.id
    world.db.commit()
    writer = threading.Thread(target=save_taste)
    writer.start()
    assert holding.wait(timeout=20)
    try:
        op = world.submit()
    finally:
        writer.join()
    assert (op.state, saved, len(world.fake.submits)) == ("queued", [True], 1)


@contextmanager
def _route_that_stops_halfway(world, route, meanwhile):
    """Another request of hers, stopped with its first locks taken. Yields its status code, which
    comes once the request may go on."""
    item = world.db.get_one(PlanItem, world.item.id)
    thread = CreationThread(
        creator_id=world.user_id,
        content_plan_id=item.content_plan_id,
        active_plan_item_id=item.id,
        title="Boot",
    )
    world.db.add(thread)
    world.db.flush()
    message = {
        "message": "status?",
        "client_event_id": str(uuid.uuid4()),
        "expected_revision": 0,
    }
    method, path, body = {
        "message": ("POST", f"/creation-threads/{thread.id}/messages", message),
        "editor": ("POST", "/creation-threads/for-editor", {"item_id": str(item.id)}),
        "deletion": ("DELETE", f"/plan-items/{item.id}", None),
    }[route]
    stop_at = {
        "message": r"FROM creation_threads .* FOR UPDATE",
        "editor": r"FROM plan_items .* FOR NO KEY UPDATE",
        "deletion": r"DELETE FROM plan_items",
    }[route]
    world.db.commit()
    holding, answers = threading.Event(), []

    def stop(_connection, _cursor, statement, *_rest):
        if not holding.is_set() and re.search(stop_at, statement, re.DOTALL):
            holding.set()
            meanwhile()

    other = threading.Thread(
        target=lambda: answers.append(_over_http(world, method, path, json=body).status_code)
    )
    event.listen(engine.sync_engine, "before_cursor_execute", stop)
    try:
        other.start()
        assert holding.wait(timeout=20)
        yield answers
    finally:
        other.join()
        event.remove(engine.sync_engine, "before_cursor_execute", stop)


@pytest.mark.parametrize("route, answer", [("message", 200), ("editor", 404)])
def test_a_submit_never_deadlocks_with_a_chat_route(world, route, answer):
    """Both routes lock the creator and then the post. The editor finds no video in it."""
    with _route_that_stops_halfway(world, route, _wait_until_blocked) as answers:
        op = world.submit()
    assert (answers, op.state, len(world.fake.submits)) == ([answer], "queued", 1)


def test_a_submit_slower_than_reconcile_is_still_free_when_fal_failed(world):
    world.fake.on_answer["submit"] = world.reconcile
    op = world.submit()
    assert op.state == "queued"
    world.fake.fail_with = "runner_server_error"
    world.drain()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == ("failed", "released")


# Row 4


@pytest.mark.parametrize(
    "behaviour",
    [
        *("drop_response", "garbled", "foreign_url"),
        *("http_307", "http_408", "http_409", "http_499", "http_503"),
    ],
)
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


@pytest.mark.parametrize(
    "behaviour",
    ["http_400", "http_401", "http_403", "http_404", "http_422", "http_429", "unreachable"],
)
def test_a_refused_submit_releases_the_reservation(world, behaviour):
    world.fake.submit_behaviour = behaviour
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "provider_rejected")
    assert world.reservation(op)["status"] == "released"


@pytest.mark.parametrize(
    "behaviour, state, ledger",
    [("http_422", "failed", "released"), ("http_503", "unknown", "unknown")],
)
def test_an_answer_after_reconcile_gave_up_still_counts(world, behaviour, state, ledger):
    world.fake.submit_behaviour = behaviour
    world.fake.on_answer["submit"] = world.reconcile
    op = world.submit()
    assert (op.state, world.reservation(op)["status"]) == (state, ledger)


def test_full_visuals_refuse_a_take_before_it_is_paid(world):
    _fill_visuals(world)
    with pytest.raises(VisualsFull):
        world.submit()
    assert world.only_operation() is None
    assert world.fake.requests == [] and world.ledger() == []


# Row 6


CANCEL_ANSWERS = [200, 202, 400, 404, 429, 503, "lost", "crash"]


def _tap_cancel(world, op, answer):
    """After "lost" and "crash" fal has removed the job and nobody read that it did."""

    def crash():
        raise WorkerCrash

    world.fake.cancel_answers = ["lost" if answer == "crash" else answer]
    lease = jobs.CANCEL_LEASE
    if answer == "crash":
        world.fake.on_answer["cancel"] = crash
        lease = timedelta(0)  # what comes next comes after it ran out
    with patch.object(jobs, "CANCEL_LEASE", lease):
        try:
            world.cancel(op)
        except (jobs.VideoJobRefused, WorkerCrash):
            pass
    world.fake.on_answer.pop("cancel", None)


def _assert_cancels_ended_as_fal_did(world, op, answers):
    op = world.op(op.id)
    removed_by = next((a for a in answers if a in (200, "lost", "crash")), None)
    if removed_by is None:  # fal kept the job, so its result is this take
        assert (op.state, op.failure_code) == ("provider_complete", None)
        assert world.ledger() == [("settled", 0.42)]
    elif removed_by == 200:
        assert (op.state, op.actual_usd) == ("cancelled", None)
        assert world.ledger() == [("released", None)]
    else:  # nobody read that it was free
        assert (op.state, op.actual_usd) == ("cancelled", Decimal("0.42"))
        assert op.request_metadata["actual_is_estimate"] is True
        assert world.ledger() == [("settled", 0.42)]


@pytest.mark.parametrize("poll_between", [False, True])
@pytest.mark.parametrize("second", CANCEL_ANSWERS)
@pytest.mark.parametrize("first", CANCEL_ANSWERS)
def test_two_cancels_end_as_fal_did(world, first, second, poll_between):
    op = world.submit()
    _tap_cancel(world, op, first)
    if poll_between:
        world.poll(op)
    _tap_cancel(world, op, second)
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [first, second])


@pytest.mark.parametrize("answer", [200, 202, 400, 404, 503, "lost"])
def test_while_fal_is_asked_to_cancel_nothing_else_decides(world, answer):
    """No second ask, and no poll closes the job: fal may be about to say that it was free."""
    op = world.submit()
    meanwhile = []

    def others_try():
        world.fake.on_answer.clear()
        with pytest.raises(jobs.VideoJobRefused) as refused:
            world.cancel(op)
        meanwhile.extend([refused.value.code, world.poll(op), world.ledger()])

    world.fake.on_answer["cancel"] = others_try
    _tap_cancel(world, op, answer)
    assert meanwhile == ["cancel_pending", "waiting", [("provider_started", None)]]
    assert world.fake.seen("cancel") == 1
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [answer])


def test_a_result_that_arrives_during_a_cancel_is_kept(world):
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.fake.on_answer["cancel"] = lambda: world.poll(op)
    _tap_cancel(world, op, 400)
    world.drain()
    _assert_ready(world, op)


def test_a_dead_cancel_holds_the_job_only_for_its_lease(world, monkeypatch):
    monkeypatch.setattr(jobs, "CANCEL_LEASE", timedelta(seconds=1), raising=False)
    op = world.submit()

    def crash():
        raise WorkerCrash

    world.fake.on_answer["cancel"] = crash
    with pytest.raises(WorkerCrash):
        world.cancel(op)
    world.fake.on_answer.clear()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "cancel_pending"
    assert (world.poll(op), world.ledger()) == ("waiting", [("provider_started", None)])
    time.sleep(1)
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, ["crash"])


@pytest.mark.parametrize(
    "poll_finds, state, charge, estimated",
    [
        ({"status_code": 404}, "cancelled", "0.42", True),
        ({"fail_with": "client_cancelled"}, "cancelled", "0.42", True),
        ({"fail_with": "runner_server_error"}, "cancelled", None, False),
        ({}, "provider_complete", "0.42", False),
        ({"file_url": "https://evil.example/output.mp4"}, "failed", "0.42", False),
        ("a newer notice", "failed", "0.42", True),
        ("a day without an answer", "failed", "0.42", True),
    ],
)
def test_removed_changes_nothing_once_the_job_is_closed(
    world, monkeypatch, poll_finds, state, charge, estimated
):
    """The lease ran out, and a poll closed the job before fal's answer was written."""
    monkeypatch.setattr(jobs, "CANCEL_LEASE", timedelta(0))
    op, closed = world.submit(), []

    def a_poll_closes_the_job():
        world.fake.removed.clear()  # the poll asked just before fal removed it
        if poll_finds == "a newer notice":
            world.set_consent("older")
        elif poll_finds == "a day without an answer":
            world.age(25 * 60)
        else:
            world.fake.polls_before_complete = 0
            for name, value in poll_finds.items():
                setattr(world.fake, name, value)
        world.poll(op)
        closed.append((world.op(op.id).state, world.ledger()))

    world.fake.on_answer["cancel"] = a_poll_closes_the_job
    world.cancel(op)
    op = world.op(op.id)
    assert closed == [(op.state, world.ledger())] and op.state == state
    assert op.actual_usd == (charge and Decimal(charge))
    assert op.request_metadata["actual_is_estimate"] is estimated


def test_a_cancel_keeps_no_connection_while_fal_is_asked(world):
    op = world.submit()
    world.db.commit()
    before, during = sync_engine.pool.checkedout(), []
    world.fake.on_answer["cancel"] = lambda: during.append(sync_engine.pool.checkedout())
    assert world.cancel(op).state == "cancelled"
    assert during == [before]


def test_a_cancel_answer_that_never_ends_is_given_up(world, monkeypatch):
    """httpx limits each read, so an answer sent a byte at a time has no limit of its own."""
    monkeypatch.setattr(fal_transport, "ANSWER_DEADLINE_S", 0.3, raising=False)
    op = world.submit()
    gave_up = threading.Event()
    world.fake.on_answer["cancel"] = lambda: gave_up.wait(timeout=5)
    started = time.monotonic()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    took = time.monotonic() - started
    gave_up.set()
    assert refused.value.code == "cancel_unavailable" and took < 3


def test_an_answer_can_be_written_before_the_lease_runs_out():
    retries = sum(jobs._WRITE_PAUSES_S)
    assert fal_transport.ANSWER_DEADLINE_S + 2 * retries < jobs.CANCEL_LEASE.total_seconds()


def test_one_poll_ends_before_its_task_is_stopped():
    """A stopped task sends no next poll. One poll asks for the status, the result, a token and the
    file, and `test_an_answer_that_never_ends_is_cut_off` proves the limit of each."""
    calls = 3 * fal_transport.ANSWER_DEADLINE_S + fal_transport.DOWNLOAD_DEADLINE_S
    assert calls < poll_fal_video_job.soft_time_limit


def test_a_database_error_after_fal_removes_the_job_keeps_the_answer(world, monkeypatch):
    broken = _fails_once(monkeypatch, "cancelled")
    op = world.submit()
    assert world.cancel(op).state == "cancelled"
    assert broken and world.ledger() == [("released", None)]


def test_a_refused_tap_leaves_no_ask(world):
    """Two taps at one moment. fal answers the one it heard that the job had already finished."""
    world.fake.cancel_status = 400
    world.fake.fail_with = "bad_request"
    op = world.submit()
    outcomes, asked, answer = [], threading.Event(), threading.Event()

    def hold_the_answer():
        asked.set()
        answer.wait(timeout=20)

    def tap(**options):
        try:
            outcomes.append(world.cancel(op, **options).state)
        except jobs.VideoJobRefused as refused:
            outcomes.append(refused.code)
            answer.set()

    other = threading.Thread(target=tap)

    def other_tap_runs():
        other.start()
        while other.is_alive() and not asked.is_set():
            time.sleep(0.01)

    world.fake.on_answer["cancel"] = hold_the_answer
    tap(once_written=other_tap_runs)
    other.join()
    assert sorted(outcomes) == ["cancel_pending", "queued"] and world.fake.seen("cancel") == 1
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")


def test_a_poll_already_under_way_never_charges_a_job_fal_removed(world):
    """The poll read the row before the cancel was written down, and answers before fal does."""
    op = world.submit()
    answered = threading.Event()
    cancel = threading.Thread(target=world.cancel, args=(op,))

    def cancel_starts():
        world.fake.on_answer = {"cancel": lambda: answered.wait(timeout=20)}
        cancel.start()
        while not world.fake.seen("cancel"):
            time.sleep(0.01)

    world.fake.status_code = 404
    world.fake.on_answer["status"] = cancel_starts
    assert world.poll(op) == "waiting"
    answered.set()
    cancel.join()
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [200])


@pytest.mark.parametrize("deleted", ["post", "account"])
@pytest.mark.parametrize("answer, ledger", [(200, "released"), (202, "provider_started")])
def test_a_deletion_never_waits_for_a_cancel(world, monkeypatch, deleted, answer, ledger):
    op = world.submit()
    delete_account, _ = _account_deletion(world, monkeypatch)
    path = f"/plan-items/{world.item.id}"
    done = []

    def delete_meanwhile():
        world.fake.on_answer.clear()
        response = delete_account() if deleted == "account" else _over_http(world, "DELETE", path)
        done.append((response.status_code, world.only_operation()))

    world.fake.on_answer["cancel"] = delete_meanwhile
    world.fake.cancel_answers = [answer]
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "operation_removed"
    assert done == [(204, None)] and world.ledger() == [(ledger, None)]


def test_a_poll_never_charges_for_a_deleted_job_a_cancel_is_removing(world):
    """The poll read the row just before it was deleted, and fal no longer knows the job."""
    op = world.submit()

    def poll_meanwhile():
        world.fake.status_code = 404
        world.fake.on_answer = {"status": lambda: world.delete_row("plan_items", world.item.id)}
        assert world.poll(op) == "skipped"

    world.fake.on_answer["cancel"] = poll_meanwhile
    with pytest.raises(jobs.VideoJobRefused):
        world.cancel(op)
    assert world.only_operation() is None and world.ledger() == [("released", None)]


@pytest.mark.parametrize("writer", ["cancel", "poll"])
def test_an_account_deletion_never_deadlocks_with_an_answer_being_written(
    world, monkeypatch, writer
):
    """The writer holds its take and wants the take's cost. The users cascade wants the reverse."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    op = world.submit()
    world.fake.polls_before_complete = 0
    world.fake.fail_with = "runner_server_error"
    book, answers = jobs._book, []
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))

    def she_deletes_first(*args, **kwargs):
        if deletion.ident is None:
            deletion.start()
            _wait_until_blocked()
        return book(*args, **kwargs)

    monkeypatch.setattr(jobs, "_book", she_deletes_first)
    if writer == "poll":
        assert world.poll(op) == "failed"
    else:
        _tap_cancel(world, op, 200)
    deletion.join()
    assert answers == [204] and world.ledger() == [("released", None)]


def test_an_account_deletion_never_deadlocks_with_a_clip_being_stored(world, monkeypatch):
    """A new Visual needs the creator's media lock, which the deletion takes before the post."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    op = world.submit()
    world.drain(polls_only=True)
    add_visual, answers = jobs.add_scene_visual, []
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))

    def she_deletes_first(*args, **kwargs):
        deletion.start()
        deletion.join(timeout=1)  # it waits for the post or for the media lock
        assert deletion.is_alive()
        return add_visual(*args, **kwargs)

    monkeypatch.setattr(jobs, "add_scene_visual", she_deletes_first)
    assert jobs.admit_video_job(op.id) == "ready"
    deletion.join()
    assert answers == [204]


@pytest.mark.parametrize(
    "route, answer, stored",
    [("message", 200, "ready"), ("editor", 404, "ready"), ("deletion", 204, "superseded")],
)
def test_storing_a_clip_never_deadlocks_with_another_request(
    world, monkeypatch, route, answer, stored
):
    """They take the creator, her media lock and the post in three different orders."""
    op = world.submit()
    world.drain(polls_only=True)
    world.db.commit()
    lock, store_locks = jobs._lock_for_a_visual, threading.Event()

    def lock_for_a_visual(*args):
        store_locks.set()
        return lock(*args)

    def until_the_store_has_tried():  # it encodes the clip first, for seconds on a slow runner
        assert store_locks.wait(timeout=20)
        time.sleep(1.5)

    monkeypatch.setattr(jobs, "_lock_for_a_visual", lock_for_a_visual)

    with _route_that_stops_halfway(world, route, until_the_store_has_tried) as answers:
        assert jobs.admit_video_job(op.id) == stored
    assert answers == [answer]


@pytest.mark.parametrize("taken", ["the creator", "the post", "her media lock"])
def test_a_clip_waits_for_none_of_its_locks(world, monkeypatch, taken):
    monkeypatch.setattr(jobs, "_LOCK_WAIT_S", 0.3)
    op = world.submit()
    world.drain(polls_only=True)
    lock = {
        "the creator": select(User.id).where(User.id == world.user_id).with_for_update(),
        "the post": select(PlanItem.id).where(PlanItem.id == op.plan_item_id).with_for_update(),
        "her media lock": select(
            func.pg_advisory_xact_lock(project_media_reference_lock_key(world.user_id))
        ),
    }[taken]
    world.db.commit()
    with sync_engine.connect() as another_request:
        another_request.execute(lock)
        # Only a store that waits lives to see this. It is long because the encode comes first.
        ends = threading.Timer(20, another_request.rollback)
        ends.start()
        assert jobs.admit_video_job(op.id) == "storage_failed"
        ends.cancel()
    assert world.objects == {}
    assert jobs.admit_video_job(op.id) == "ready"


SWEPT = {
    "an expired result": ("image", "provider_complete", "failed"),
    "a lost image": ("image", "submitting", "unknown"),
    "a lost scene": ("scene", "rendering", "failed"),
}


def _add_swept_row(world, kind, operation_id=None):
    capability, state, _ = SWEPT[kind]
    row = GeneratedMediaOperation(
        id=operation_id or uuid.uuid4(),
        user_id=world.user.id,
        plan_item_id=world.item.id,
        client_event_id=str(uuid.uuid4()),
        request_digest="0" * 64,
        request_metadata={},
        capability=capability,
        state=state,
        pending_content=b"png" if state == "provider_complete" else None,
        expires_at=datetime.now(UTC) - timedelta(hours=1),
        updated_at=datetime.now(UTC) - timedelta(days=1),
        **({"scene_doc": {}} if capability == "scene" else {}),
    )
    world.db.add(row)
    world.db.commit()
    return row.id


@pytest.mark.parametrize("kind", SWEPT)
def test_a_sweep_never_deadlocks_with_an_account_deletion(world, monkeypatch, kind):
    """The deletion locks the creator's operations by id, and these are stored the other way."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    ids = sorted((uuid.uuid4() for _ in range(2)), reverse=True)
    for operation_id in ids:
        _add_swept_row(world, kind, operation_id)
    answers, swept = [], []
    world.db.commit()

    def sweep():
        with sync_session() as db:
            reconcile_generated_media(db)
            swept.append(True)

    sweeping = threading.Thread(target=sweep)
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))
    with sync_session() as holder:
        holder.get_one(GeneratedMediaOperation, ids[0], with_for_update=True)
        sweeping.start()
        _wait_until_blocked(or_ended=sweeping)
        deletion.start()
        _wait_until_blocked(1 + sweeping.is_alive())
    sweeping.join()
    deletion.join()
    assert (answers, swept) == ([204], [True])


@pytest.mark.parametrize("kind", SWEPT)
def test_a_sweep_takes_a_locked_row_the_next_time(world, kind):
    row_id = _add_swept_row(world, kind)
    _, waiting, ended = SWEPT[kind]
    world.db.commit()
    states = []
    with sync_session() as holder:
        holder.get_one(GeneratedMediaOperation, row_id, with_for_update=True)
        for _ in range(2):
            with sync_session() as db:
                db.execute(text("SET LOCAL lock_timeout = '2s'"))
                reconcile_generated_media(db)
            states.append(world.op(row_id).state)
            holder.rollback()
    assert states == [waiting, ended]


def test_a_slow_job_can_still_be_cancelled(world):
    world.fake.polls_before_complete = 10_000
    op = world.submit()
    world.drain()
    assert world.op(op.id).state == "unknown"
    assert world.cancel(op).state == "cancelled" and world.ledger() == [("released", None)]


def test_a_job_whose_request_id_was_lost_cannot_be_cancelled(world):
    world.fake.submit_behaviour = "drop_response"
    op = world.submit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert (refused.value.code, world.fake.seen("cancel")) == ("not_cancellable", 0)


@pytest.mark.parametrize("state", sorted(set(jobs.TRANSITIONS) - {"queued", "unknown"}))
def test_cancel_is_refused_in_every_other_state(world, state):
    op = world.submit()
    world.db.execute(
        text("UPDATE generated_media_operations SET state = :state WHERE id = :id"),
        {"state": state, "id": op.id},
    )
    world.db.commit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "not_cancellable"
    assert world.fake.seen("cancel") == 0
    assert world.op(op.id).state == state and world.ledger() == [("provider_started", None)]
    world.op(op.id).state = "queued"
    world.db.commit()


@pytest.mark.parametrize(
    "answers, state",
    [
        ([202, 400], "cancelled"),
        ([503, 404], "cancelled"),
        ([404, 400], "failed"),
    ],
)
def test_a_later_answer_never_hides_that_a_cancel_may_have_worked(world, answers, state):
    op = world.submit()
    for answer in answers:
        _tap_cancel(world, op, answer)
    world.fake.fail_with = "client_cancelled"
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == (state, Decimal("0.42"))


@pytest.mark.parametrize("link", ["result_status", "download_status"])
def test_a_clip_made_despite_a_cancel_is_not_lost_to_an_early_404(world, link):
    """The cancel explains why fal forgot a job, not why a finished clip cannot be read yet."""
    op = world.submit()
    _tap_cancel(world, op, 202)
    setattr(world.fake, link, 404)
    world.drain(limit=8)
    assert world.op(op.id).state == "queued"
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


def test_a_job_that_failed_before_the_cancel_is_not_called_cancelled(world):
    world.fake.cancel_status = 400
    world.fake.fail_with = "bad_request"
    op = world.submit()
    world.cancel(op)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")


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


# Per-account daily count (KRI-1834): docs/pipelines/generated-media-fal.md, "Per-effect access and
# reasons", rows FM6, FM7, FM9 and FM10.


def _other_angle(n: int) -> dict:
    return {**BOOT, "prompt": f"Another angle, number {n}."}


def test_fm10_the_daily_count_refuses_the_next_take_before_fal(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    assert world.submit("take-1").state == "queued"
    op = world.submit("take-2", payload=_other_angle(2))
    assert (op.state, op.failure_code) == ("failed", "budget_unavailable")
    assert op.request_metadata["ledger_refusal"]["scope"] == "fal:user_day"
    assert len(world.fake.submits) == 1


def test_fm10_no_daily_count_until_one_is_set(world):
    assert Settings.model_fields["ai_fal_daily_takes_per_user"].default is None
    assert [world.submit(f"take-{n}", payload=_other_angle(n)).state for n in range(3)] == [
        "queued"
    ] * 3


def test_fm6_a_take_fal_refused_does_not_count(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    world.fake.submit_behaviour = "http_422"
    refused = world.submit("take-1")
    assert world.reservation(refused)["status"] == "released"
    world.fake.submit_behaviour = "accept"
    assert world.submit("take-2", payload=_other_angle(2)).state == "queued"


def test_fm7_two_taps_at_once_pass_the_daily_count_once(world, monkeypatch):
    import app.services.ai_cost_control as cost

    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    counted, both = cost._fal_takes_today, threading.Barrier(2)

    def counted_then_waited(*args, **kwargs):
        used = counted(*args, **kwargs)
        try:  # if reservations were not serialized, both taps would count 0 here and both insert
            both.wait(timeout=1.5)
        except threading.BrokenBarrierError:
            pass
        return used

    monkeypatch.setattr(cost, "_fal_takes_today", counted_then_waited)
    ended, errors = [], []

    def tap(n):
        try:
            with Session(sync_engine, expire_on_commit=False) as db:
                op = world.submit(f"take-{n}", payload=_other_angle(n), db=db)
                ended.append((op.state, op.failure_code))
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    taps = [threading.Thread(target=tap, args=(n,)) for n in range(2)]
    for thread in taps:
        thread.start()
    for thread in taps:
        thread.join()
    assert errors == []
    assert sorted(ended) == [("failed", "budget_unavailable"), ("queued", None)]
    assert len(world.fake.submits) == 1


def test_fm9_the_daily_count_is_per_account_and_for_fal_alone(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    monkeypatch.setattr(settings, "ai_cost_control_enabled", True)

    def reserve(creator_id, provider="fal", capability="music"):
        ctx = RunContext(
            creator_id=str(creator_id),
            usage_purpose="live_eval",
            test_run_id=world.ctx.test_run_id,
            estimated_max_cost_usd=10,
            reservation_approved=True,
        )
        return reserve_paid_call(
            PaidCallRequest(
                idempotency_key=f"kri1834:{uuid.uuid4()}",
                feature="generated_music" if provider == "fal" else "kri1834_probe",
                model=jobs.HAPPY_WAN_PRIME_T2V if provider == "fal" else "gemini-2.5-flash",
                estimated_cost_usd=0.36,
                ctx=ctx,
                provider=provider,
                capability=capability if provider == "fal" else None,
                price_version="kri1834-test",
            )
        )

    other = User(email=f"fal-other-{uuid.uuid4()}@example.test")
    world.db.add(other)
    world.db.commit()
    try:
        assert reserve(world.user_id) is not None  # a music take uses today's one
        assert reserve(world.user_id, provider="google") is not None  # not fal: not counted
        assert reserve(other.id) is not None  # another account has its own
        op = world.submit()  # so the video take is refused
        assert op.request_metadata["ledger_refusal"]["scope"] == "fal:user_day"
        assert world.fake.submits == []
    finally:
        world.db.rollback()
        world.db.execute(
            text("DELETE FROM ai_cost_reservations WHERE creator_id = :id"), {"id": other.id}
        )
        world.db.execute(text("DELETE FROM users WHERE id = :id"), {"id": other.id})
        world.db.commit()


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
        (MODEL, {"aspect_ratio": "16:9"}, "unpriced"),
        (MODEL, {"aspect_ratio": None}, "unpriced"),
        (MODEL, {"prompt": ""}, "unpriced"),
        (MODEL, {"prompt": " \n"}, "unpriced"),
        (MODEL, {"prompt": ["a boot"]}, "unpriced"),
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


# A 403, 404 or 410 may say that fal's copy is gone. The charge is an estimate until fal has
# answered with a result.
GONE = [
    ("status_code", 404, "provider_request_missing", True),
    ("result_status", 403, "result_expired", True),
    ("result_status", 404, "result_expired", True),
    ("result_status", 410, "result_expired", True),
    ("download_status", 403, "result_expired", False),
    ("download_status", 404, "result_expired", False),
    ("download_status", 410, "result_expired", False),
]


@pytest.mark.parametrize("minutes", [1, 61, 10 * 60])
@pytest.mark.parametrize("link, answer, failure_code, estimated", GONE)
def test_one_gone_answer_never_ends_a_take(world, link, answer, failure_code, estimated, minutes):
    """However late the job finishes, fal may be wrong once."""
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.age(minutes)
    setattr(world.fake, link, answer)
    world.drain(limit=1)
    assert (world.op(op.id).state, world.ledger()) == ("queued", [("provider_started", None)])
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("link, answer, failure_code, estimated", GONE)
def test_gone_is_final_once_fal_has_said_so_for_as_long_as_it_keeps_a_file(
    world, link, answer, failure_code, estimated
):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain(limit=8)
    world.age(settings.fal_output_expiry_seconds // 60 - 1)
    world.drain(limit=1)
    assert world.op(op.id).state == "queued"
    world.age(2)
    world.drain(limit=1)
    _assert_ended(world, op, failure_code, estimated=estimated)


def test_what_a_late_poll_hears_counts_too(world):
    """In a slow queue every poll is a late one."""
    world.fake.download_status = 404
    world.fake.polls_before_complete = 0
    op = world.submit()
    assert world.poll(op, attempt=7) == "superseded"
    world.age(settings.fal_output_expiry_seconds // 60 + 1)
    assert world.poll(op, attempt=7) == "failed"
    _assert_ended(world, op, "result_expired", estimated=False)


def test_gone_answers_far_apart_do_not_add_up(world):
    """fal forgot the job for a moment, went on with it, forgot it again an hour later, and then
    its finished clip could not be read once."""
    world.fake.polls_before_complete = 2
    op = world.submit()
    for link, answer in (
        ("status_code", 404),
        ("status_code", 200),
        ("status_code", 404),
        ("status_code", 200),
        ("result_status", 404),
        ("download_status", 404),
    ):
        world.fake.result_status = 200
        setattr(world.fake, link, answer)
        world.drain(limit=1)
        assert world.op(op.id).state == "queued", link
        world.age(61)
    world.fake.download_status = 200
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("answer", [400, 422])
def test_a_finished_job_whose_result_is_an_error_has_failed(world, answer):
    """fal answers the same each time it is asked, and never says whether the try was billed."""
    world.fake.result_status = answer
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "provider_failed", estimated=True)
    assert world.fake.seen("result") == 1


def _assert_ended(world, op, failure_code, *, estimated):
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", failure_code)
    assert (op.actual_usd, op.request_metadata["actual_is_estimate"]) == (
        Decimal("0.42"),
        estimated,
    )
    assert world.ledger() == [("settled", 0.42)]
    assert world.objects == {} and op.asset_id is None and op.pending_content is None


@pytest.mark.parametrize(
    "fal, estimated",
    [
        ({"file_url": "https://evil.example/output.mp4"}, False),
        ({"file_url": "http://v3.fal.media/output.mp4"}, False),
        ({"file_url": "https://[v3.fal.media/output.mp4"}, False),
        ({"file_url": "https://v3.fal.media:port/output.mp4"}, False),
        ({"download_status": 307}, False),
        ({"result_body": b"<html>not found</html>"}, True),
        ({"result_body": b"[]"}, True),
    ],
)
def test_a_result_we_can_never_open_ends_the_take(world, fal, estimated):
    for name, value in fal.items():
        setattr(world.fake, name, value)
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "malformed_output", estimated=estimated)
    assert {request.url.host for request in world.fake.requests} <= {
        "queue.fal.run",
        "rest.fal.ai",
        "v3.fal.media",
    }


def test_numbers_no_database_can_hold_do_not_lose_the_clip(world):
    world.fake.result_body = (
        b'{"video": {"url": "https://v3.fal.media/files/x/output.mp4", "width": NaN, '
        b'"fps": "\\u0000"}, "duration": Infinity}'
    )
    op = world.submit()
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize(
    "link, answer, estimated",
    [
        ("polls_before_complete", 10**6, True),
        ("status_code", 401, True),
        ("result_status", 401, True),
        ("token_status", 401, False),
        ("download_status", 401, False),
    ],
)
def test_an_answer_that_never_comes_ends_the_take_after_a_day(world, link, answer, estimated):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain()
    world.reconcile(minutes=23 * 60)
    world.drain()
    assert world.op(op.id).state == "unknown" and world.ledger() == [("provider_started", None)]
    world.reconcile(minutes=2 * 60)
    world.drain()
    _assert_ended(world, op, "provider_outcome_unknown", estimated=estimated)
    assert world.reconcile() == []


@pytest.mark.parametrize("link", ["result_status", "token_status", "download_status"])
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


def _slow_file(world, monkeypatch):
    monkeypatch.setattr(fal_transport, "DOWNLOAD_DEADLINE_S", 0.1)
    world.fake.on_answer["download"] = lambda: time.sleep(0.2)


def test_a_file_that_takes_too_long_is_left_to_the_next_sweep(world, monkeypatch):
    """Its poll held one of the two slots that also answer chat."""
    _slow_file(world, monkeypatch)
    op = world.submit()
    world.drain()
    assert world.fake.seen("download") == 1
    assert (world.op(op.id).state, world.ledger()) == ("queued", [("provider_started", None)])
    world.fake.on_answer.clear()
    monkeypatch.setattr(fal_transport, "DOWNLOAD_DEADLINE_S", 45.0)
    assert world.reconcile() == ["poll"]
    world.drain()
    _assert_ready(world, op)


def test_a_file_that_always_takes_too_long_is_given_up_after_a_few_tries(world, monkeypatch):
    _slow_file(world, monkeypatch)
    op = world.submit()
    world.drain(limit=30)
    for _ in range(30):  # the sweep runs every 5 minutes
        world.reconcile(minutes=5)
        world.drain(limit=30)
    _assert_ended(world, op, "result_expired", estimated=False)
    assert world.fake.seen("download") < 15


# Row 11


@pytest.mark.parametrize("wrong", ["the post's owner", "the operation's owner", "the post"])
def test_an_operation_is_found_only_by_its_creator_under_its_own_post(world, wrong):
    """Each case breaks one of the three checks and no other."""
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    own = {"owner_id": world.user.id, "item_id": world.item.id}
    assert get_generated_operation(world.db, op.id, **own).id == op.id
    world.db.execute(  # so that a retry or a cancel would change something
        text("UPDATE generated_media_operations SET state = 'provider_complete' WHERE id = :id"),
        {"id": op.id},
    )
    world.db.commit()
    other, other_persona, other_plan, _ = _creator(world.db)
    caller, item = world.user, world.item
    if wrong == "the post":
        item = PlanItem(content_plan_id=item.content_plan_id, position=1, idea="another")
        world.db.add(item)
    else:
        world.op(op.id).user_id = other.id
        caller = other if wrong == "the post's owner" else caller
    world.db.commit()
    world.user = caller
    asked, before = len(world.fake.requests), world.op(op.id).request_metadata
    try:
        for read in (get_generated_operation, retry_generated_storage):
            with pytest.raises(ValueError, match="not found"):
                read(world.db, op.id, owner_id=caller.id, item_id=item.id)
            world.db.rollback()
        for state in ("provider_complete", "queued"):
            world.op(op.id).state = state
            world.db.commit()
            with pytest.raises(ValueError) as refused:  # no route cancels yet
                jobs.cancel_video_job(
                    world.db,
                    op.id,
                    owner_id=caller.id,
                    item_id=item.id,
                    client=world.fake.client(),
                )
            assert not isinstance(refused.value, jobs.VideoJobRefused)
        assert world.op(op.id).request_metadata == before and world.queue == []
        assert len(world.fake.requests) == asked
    finally:
        world.db.rollback()
        world.op(op.id).user_id = world.user_id
        world.db.commit()
        for table, row in (
            ("content_plans", other_plan),
            ("personas", other_persona),
            ("users", other),
        ):
            world.delete_row(table, row.id)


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
    assert body["actual_is_estimate"] is False
    assert body["price_version"] == op.price_version
    assert body["ledger_status"] == "settled"
    assert (body["content_sha256"], body["original_sha256"]) == (
        op.content_sha256,
        op.original_sha256,
    )
    for secret in ("http", "signed.test", op.output_path, op.original_path):
        assert secret not in response.text


@pytest.mark.parametrize(
    "fal, state, charged",
    [
        ({"cancel_answers": ["lost"]}, "cancelled", (0.42, True)),
        ({"fail_with": "bad_request"}, "failed", (0.42, True)),
        ({"fail_with": "runner_server_error"}, "failed", (None, False)),
        ({}, "ready", (0.42, False)),
    ],
)
def test_an_estimate_is_never_shown_as_a_charge_fal_stated(world, monkeypatch, fal, state, charged):
    from app.main import app

    for name, value in fal.items():
        setattr(world.fake, name, value)
    op = world.submit()
    if "cancel_answers" in fal:
        with pytest.raises(jobs.VideoJobRefused):
            world.cancel(op)
    world.drain()
    monkeypatch.setattr(settings, "admin_api_key", "admin-test")
    headers = {"X-Admin-Token": "admin-test"}
    body = TestClient(app).get(f"/admin/generated-media/{op.id}", headers=headers).json()
    assert (body["state"], body["actual_usd"], body["actual_is_estimate"]) == (state, *charged)


# Row 12


def _encoded(*options: str) -> bytes:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "clip.mp4"
        source = (
            *("-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=24:duration=3"),
            *("-f", "lavfi", "-i", "sine=duration=3"),
        )
        subprocess.run(["ffmpeg", "-v", "error", *source, *options, str(path)], check=True)
        return path.read_bytes()


TEN_BIT = ("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le")
# What the phone cannot play but our copy can be made from.
PLAYABLE_AS_A_COPY = {
    "ten_bit": TEN_BIT,
    "vp9": ("-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8"),
    "fragmented": (
        *("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "24"),
        *("-movflags", "frag_keyframe+empty_moov"),
    ),
}


def _hdr(transfer: str) -> bytes:
    tags = f"setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc"
    return _encoded("-vf", tags, *TEN_BIT)


@pytest.mark.parametrize("case", PLAYABLE_AS_A_COPY)
def test_a_paid_clip_is_kept_when_our_copy_can_be_made_from_it(world, case):
    world.fake.media = _encoded(*PLAYABLE_AS_A_COPY[case])
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    assert _streams(world.objects[op.output_path])[0]["pix_fmt"] == "yuv420p"


def _cut_between_fragments(clip: bytes) -> bytes:
    """The first of three seconds, whole in itself. fal's size is the size of what it sends."""
    second_fragment = clip.index(b"moof", clip.index(b"moof") + 4) - 4
    return clip[:second_fragment]


def _cut_between_frames(clip: bytes) -> bytes:
    """Half the frames are gone. In a silent clip the decoder has nothing to complain about."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "clip.mp4"
        path.write_bytes(clip)
        command = ["ffprobe", "-v", "error", "-select_streams", "v:0"]
        command += ["-show_entries", "packet=pos,size", "-of", "json", str(path)]
        packets = json.loads(subprocess.check_output(command))["packets"]
    ends = sorted(int(packet["pos"]) + int(packet["size"]) for packet in packets)
    return clip[: ends[len(ends) // 2]]


def _damaged_in_the_middle(clip: bytes) -> bytes:
    """Every frame is still listed and still comes out of the decoder, some of them broken."""
    middle = len(clip) // 2
    return clip[:middle] + bytes(400) + clip[middle + 400 :]


MALFORMED = {
    "truncated": lambda clip: (truncated_clip(clip), None),
    "cut_between_frames": lambda clip: (_cut_between_frames(fake_clip()), None),
    "cut_between_fragments": lambda clip: (
        _cut_between_fragments(_encoded(*PLAYABLE_AS_A_COPY["fragmented"])),
        None,
    ),
    "frames_without_a_time": lambda clip: (
        _encoded("-an", "-c:v", "libx264", "-preset", "ultrafast", "-f", "h264"),
        None,
    ),
    "damaged": lambda clip: (_damaged_in_the_middle(clip), None),
    "not_an_mp4": lambda clip: (b"<html>expired</html>" * 50, None),
    "sound_only": lambda clip: (_encoded("-map", "1:a", "-c:a", "aac"), None),
    "hdr_pq": lambda clip: (_hdr("smpte2084"), None),
    "hdr_hlg": lambda clip: (_hdr("arib-std-b67"), None),
    "size_differs": lambda clip: (clip, len(clip) + 1),
    "says_over_the_cap": lambda clip: (clip, jobs.MAX_PROVIDER_VIDEO_BYTES + 1),
    # fal gives no size, so only the download itself can notice.
    "over_the_cap": lambda clip: (clip + bytes(jobs.MAX_PROVIDER_VIDEO_BYTES), "unknown"),
}


@pytest.mark.parametrize("case", MALFORMED)
def test_malformed_media_is_never_stored_and_settles_at_the_charge(world, clip, case):
    world.fake.media, world.fake.reported_size = MALFORMED[case](clip)
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "malformed_output", estimated=False)
    assert world.fake.seen("download") == (0 if case == "says_over_the_cap" else 1)


@pytest.mark.parametrize("seconds, state", [(2.6, "failed"), (2.85, "ready")])
def test_a_clip_may_be_a_little_shorter_than_asked(world, seconds, state):
    """The two real clips of 3 s had 73 frames, 3.04 s."""
    world.fake.media = _encoded("-t", str(seconds), "-preset", "ultrafast")
    op = world.submit()
    world.drain()
    assert world.op(op.id).state == state and world.ledger() == [("settled", 0.42)]


def test_the_fake_makes_the_seconds_it_is_asked_for(world):
    """The dev stack runs on it, with any length, and polls in another process than it submits."""
    world.fake = FakeFal()
    op = world.submit(payload={**BOOT, "duration": 5})
    world.fake = FakeFal()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.duration_s) == ("ready", pytest.approx(5, abs=0.1))


@pytest.mark.parametrize("reported", [3.041667, 2.5, None, 3000, "3.0"])
def test_the_charge_is_for_the_seconds_we_asked_for(world, reported):
    """fal billed 3 s for a 3 s request whose clip it reported as 3.041667 s."""
    world.fake.reported_duration_s = reported
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    assert op.request_metadata["actual_is_estimate"] is False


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
        while world.reconcile():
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
    monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
    assert world.reconcile() == []
    assert operation_response(world.op(op.id))["retryable"]
    world.retry_storage(world.op(op.id))
    world.drain()
    _assert_ready(world, op)


def test_a_retry_during_the_last_try_is_not_offered_and_not_lost(world, monkeypatch):
    encode, during = jobs.make_phone_copy, []

    def offline(source, target):
        raise OSError("storage offline")

    def retried_meanwhile(source, target):
        during.append(operation_response(world.op(op.id))["retryable"])
        world.reconcile(minutes=4)
        during.append(operation_response(world.op(op.id))["retryable"])
        world.retry_storage(world.op(op.id))
        raise OSError("storage offline")

    op = world.submit()
    monkeypatch.setattr(jobs, "make_phone_copy", offline)
    world.drain()
    for _ in range(jobs.MAX_ADMISSION_TRIES - 2):
        world.reconcile()
        world.drain()
    monkeypatch.setattr(jobs, "make_phone_copy", retried_meanwhile)
    world.queue.clear()
    assert jobs.admit_video_job(op.id) == "storage_failed"
    assert during == [False, False]
    assert operation_response(world.op(op.id))["retryable"]
    monkeypatch.setattr(jobs, "make_phone_copy", encode)
    world.queue.clear()
    assert world.reconcile() == ["admit"]  # her retry asked for more tries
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


@pytest.mark.parametrize("the_dead_one_then", ["finishes", "fails"])
def test_two_admissions_store_one_clip(world, monkeypatch, the_dead_one_then):
    encode, seen = jobs.make_phone_copy, []

    def slowly(source, target):
        encode(source, target)
        if not seen:
            seen.append(jobs.admit_video_job(op.id))
            monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))  # the first one is dead
            seen.append(jobs.admit_video_job(op.id))
            if the_dead_one_then == "fails":
                raise OSError("storage offline")

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    assert world.drain()[-1] == ("admit", "superseded")
    assert seen == ["busy", "ready"]
    _assert_ready(world, op)
    assert len(world.objects) == 2
    assets = text("SELECT count(*) FROM plan_item_assets WHERE plan_item_id = :id")
    assert world.db.scalar(assets, {"id": world.item.id}) == 1


def test_a_dead_try_never_undoes_the_one_that_took_over(world, monkeypatch):
    encode, seen = jobs.make_phone_copy, []

    def slowly(source, target):
        encode(source, target)
        if not seen:
            seen.append("first")
            monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
            with pytest.raises(WorkerCrash):
                jobs.admit_video_job(op.id)
            raise OSError("storage offline")
        raise WorkerCrash

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    assert world.drain()[-1] == ("admit", "superseded")
    op = world.op(op.id)
    assert op.failure_code is None and op.request_metadata["admission"]["tries"] == 2


@pytest.mark.parametrize(
    "meanwhile", ["visuals_fill", "bytes_expire", "post_deleted", "second_upload_fails"]
)
def test_a_try_that_ends_without_a_visual_leaves_no_files(world, monkeypatch, meanwhile):
    encode, upload = jobs.make_phone_copy, storage.upload_local_file_immutable

    def second_fails(local, path, mime):
        if world.objects:
            raise OSError("storage offline")
        return upload(local, path, mime)

    def slowly(source, target):
        encode(source, target)
        if meanwhile == "visuals_fill":
            _fill_visuals(world)
        elif meanwhile == "bytes_expire":
            world.reconcile(minutes=25 * 60)
        elif meanwhile == "post_deleted":
            world.delete_row("plan_items", world.item.id)
        else:
            monkeypatch.setattr(storage, "upload_local_file_immutable", second_fails)

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    world.drain()
    assert world.objects == {}
    op = world.only_operation()
    assert op is None or op.original_path is None and op.asset_id is None
    if meanwhile == "bytes_expire":
        assert (op.state, op.failure_code) == ("failed", "result_expired")
    if meanwhile == "visuals_fill":
        assert (op.state, op.failure_code) == ("provider_complete", "visuals_full")
        assert op.pending_content == world.fake.media


@pytest.mark.parametrize("lost", ["the worker", "the deletion"])
def test_files_a_dead_end_left_are_gone_once_the_take_has_failed(world, monkeypatch, lost):
    """Both files are stored, then no row names them: the try never got to write its Visual."""

    def stop(db, item_id):
        raise WorkerCrash if lost == "the worker" else VisualsFull()

    op = world.submit()
    world.drain(polls_only=True)
    with monkeypatch.context() as ending:
        ending.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
        ending.setattr(jobs, "require_room_sync", stop)
        world.undeletable = "/pool/"
        if lost == "the worker":
            with pytest.raises(WorkerCrash):
                world.drain()
        else:
            assert world.drain()[-1] == ("admit", "visuals_full")
        assert len(world.objects) == 2
        world.reconcile(minutes=25 * 60)
        world.queue.clear()
        world.reconcile()
        assert world.op(op.id).state == "failed" and len(world.objects) == 2
        world.undeletable = "nothing"
        world.reconcile()
    assert world.objects == {}
    op = world.op(op.id)
    assert (op.state, op.failure_code, op.pending_content) == ("failed", "result_expired", None)
    with monkeypatch.context() as done:
        done.setattr(storage, "delete_prefix_verified", None)
        world.reconcile()


@pytest.mark.parametrize("beside_a_failed_take", [False, True])
def test_the_file_sweep_leaves_a_ready_take_alone(world, monkeypatch, beside_a_failed_take):
    ready = world.submit()
    world.drain()
    ready = _assert_ready(world, ready)
    kept = dict(world.objects)
    assert set(kept) == {ready.original_path, ready.output_path}
    monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
    if beside_a_failed_take:
        failed = world.submit("take-2")
        world.drain(polls_only=True)
        with monkeypatch.context() as dying:
            dying.setattr(jobs, "require_room_sync", _die)
            with pytest.raises(WorkerCrash):
                world.drain()
        assert len(world.objects) == 4
        world.reconcile(minutes=25 * 60)
        world.queue.clear()
        world.reconcile()
        assert world.op(failed.id).state == "failed"
    world.reconcile()
    assert world.objects == kept
    _assert_ready(world, ready)


def test_a_failure_after_the_visual_is_saved_keeps_its_files(world, monkeypatch):
    def broken(asset_id):
        raise OSError("no broker")

    monkeypatch.setattr(jobs, "enqueue_poster", broken)
    op = world.submit()
    world.drain()
    _assert_ready(world, op)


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
    assert world.reconcile(minutes=23 * 60) == []  # only the creator can make room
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
    assert close_paid_call(world.db, key, cost_usd=cost) == op.actual_usd
    assert world.reservation(op)["status"] == "settled"


def test_the_row_and_the_ledger_turn_unknown_together(world, monkeypatch):
    """The ledger write fails in the submitter and again in reconcile."""

    def broken(*args, **kwargs):
        raise OperationalError("UPDATE", {}, Exception("connection lost"))

    monkeypatch.setattr(jobs, "_WRITE_PAUSES_S", (0, 0), raising=False)
    world.fake.submit_behaviour = "http_503"
    with monkeypatch.context() as offline:
        offline.setattr(jobs, "hold_paid_call", broken, raising=False)
        with pytest.raises(OperationalError):
            world.submit()
        op = world.only_operation()
        assert (op.state, world.ledger()) == ("submitting", [("provider_started", None)])
        with pytest.raises(OperationalError):
            world.reconcile()
        world.db.rollback()
        op = world.op(op.id)
        assert (op.state, world.ledger()) == ("submitting", [("provider_started", None)])
    world.reconcile()
    assert (world.op(op.id).state, world.ledger()) == ("unknown", [("unknown", None)])
    assert len(world.fake.submits) == 1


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


def test_account_erasure_deletes_the_payload_fal_keeps(world, monkeypatch):
    op = world.submit()
    operation_id, request_id, owner_id = op.id, op.provider_request_id, world.user.id
    delete_account, dispatch = _account_deletion(world, monkeypatch)
    assert delete_account().status_code == 204
    outboxes = [call.args[0] for call in dispatch.await_args_list]
    world.db.expire_all()
    assert world.db.get(GeneratedMediaOperation, operation_id) is None
    assert world.db.get(FalRequestDeletion, request_id) is not None
    world.fake.delete_statuses = [400, 200]

    def sweep():
        """Ours is the one due longest, so the sweep takes it and no row of another test."""
        row = world.db.get(FalRequestDeletion, request_id)
        row.next_attempt_at = datetime(2000, 1, 1, tzinfo=UTC)
        world.db.commit()
        jobs.sweep_fal_request_deletions(client=world.fake.client(), limit=1)
        world.db.expire_all()

    sweep()
    row = world.db.get(FalRequestDeletion, request_id)
    assert row.attempts == 1 and row.next_attempt_at > datetime.now(UTC)
    sweep()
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


def test_one_bad_request_id_does_not_stop_the_erasures(world):
    bad, good = "../../admin", "good-request-id"
    for year, request_id in ((2000, bad), (2001, good)):
        due = datetime(year, 1, 1, tzinfo=UTC)
        world.db.add(FalRequestDeletion(request_id=request_id, next_attempt_at=due))
    world.db.commit()
    try:
        jobs.sweep_fal_request_deletions(client=world.fake.client(), limit=2)
        world.db.expire_all()
        kept = world.db.get(FalRequestDeletion, bad)
        assert kept.attempts == 1 and kept.next_attempt_at > datetime.now(UTC)
        assert world.db.get(FalRequestDeletion, good) is None
    finally:
        world.db.rollback()
        world.db.execute(
            text("DELETE FROM fal_request_deletions WHERE request_id = ANY(:ids)"),
            {"ids": [bad, good]},
        )
        world.db.commit()


@pytest.mark.parametrize(
    "method, path, status", [("DELETE", "/plan-items/{}", 204), ("POST", "/personas/reset", 200)]
)
def test_a_deletion_queues_the_payload_fal_keeps(world, method, path, status):
    request_id = world.submit().provider_request_id
    response = _over_http(world, method, path.format(world.item.id))
    assert response.status_code == status, response.text
    assert world.only_operation() is None
    assert world.db.get(FalRequestDeletion, request_id) is not None


@pytest.mark.parametrize(
    "behaviour, ledger",
    [
        ("http_422", "released"),
        ("http_503", "unknown"),
        ("accept", "provider_started"),  # the job runs on and nobody will read its charge
    ],
)
def test_a_deletion_during_the_submit_closes_what_is_certain(world, behaviour, ledger):
    world.fake.submit_behaviour = behaviour
    world.fake.on_answer["submit"] = lambda: world.delete_row("plan_items", world.item.id)
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    assert refused.value.code == "operation_removed"
    assert world.ledger() == [(ledger, None)]


@pytest.mark.parametrize(
    "during, fail_with, ledger",
    [
        ("status", "runner_server_error", ("released", None)),
        ("status", "bad_request", ("settled", 0.42)),
        ("download", None, ("settled", 0.42)),
    ],
)
def test_a_deletion_during_the_poll_still_closes_the_reservation(world, during, fail_with, ledger):
    world.fake.polls_before_complete = 0
    world.fake.fail_with = fail_with
    world.fake.on_answer[during] = lambda: world.delete_row("plan_items", world.item.id)
    world.submit()
    world.drain()
    assert world.ledger() == [ledger] and world.objects == {}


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


# Row 17: the stored files follow the row (KRI-1866). What can go wrong, written before the code:
# the bucket is down during the sweep (the outbox retries, as for every project deletion); a late
# upload lands after the delete commits (the folder is emptied only 15 minutes later); a kept
# finished video still uses the clip (the reference guard keeps that file); new code deletes
# operation rows but keeps their Visuals (tests/test_generated_media_row_deletion.py); the path
# layout changes in Python only (each kind of take is checked against the folder it is stored in);
# narration is stored outside the post (not covered, the docs say so).
# Added for the review hold: another edit still shows the clip as an overlay card (`src_gcs_path`)
# or a pinned phone picture (`gcs_path`), in the post's own kept video or in an unrelated one, and
# the sweep deletes it; keeping that one file keeps the whole folder; a card the creator never
# accepted (a pending suggestion) keeps the clip forever.
# Added for the last reference (review follow-up): the folder's cleanup ends while an edit still
# shows a file, so the file stays after that edit is deleted or stops showing it; a recheck deletes
# the file while an edit still shows it; the recheck counts as a failure (an error on the row, a
# warning a day) or runs every few minutes; other deletions (a chat, one video) start waiting too.


def _take_cleanups(world) -> list[JobStorageDeletion]:
    """The storage deletions queued for this creator's take folders, oldest first."""
    world.db.expire_all()
    mine = cast(JobStorageDeletion.object_prefixes, Text).like(f'%"users/{world.user_id}/plan/%')
    return list(
        world.db.scalars(
            select(JobStorageDeletion).where(mine).order_by(JobStorageDeletion.created_at)
        )
    )


def _sweep_after_the_wait(world, cleanups, ends: str = "completed") -> None:
    """As the sweep does once a deletion is due: every one runs, and ends as `ends`."""
    world.db.execute(
        update(JobStorageDeletion)
        .where(JobStorageDeletion.id.in_([cleanup.id for cleanup in cleanups]))
        .values(next_attempt_at=func.now() - timedelta(seconds=1))
    )
    world.db.commit()
    for cleanup in cleanups:
        assert purge_job_storage.run(str(cleanup.id))["status"] == ends


def _left_without_a_visual(world, take):
    """Both files stored, then the worker dies: `provider_complete`, and no row names them."""
    op = world.submit(take)
    world.drain(polls_only=True)
    with patch.object(jobs, "require_room_sync", _die), pytest.raises(WorkerCrash):
        world.drain()
    op = world.op(op.id)
    assert (op.state, op.original_path, op.output_path) == ("provider_complete", None, None)
    return op


def _folder_of(path: str) -> str:
    return f"{path.rpartition('/')[0]}/"


@pytest.mark.parametrize(
    "method, path, status", [("DELETE", "/plan-items/{}", 204), ("POST", "/personas/reset", 200)]
)
def test_deleting_the_post_empties_every_take_folder(world, method, path, status):
    """The take that never became a Visual goes too: its paths were never written on the row."""
    ready = world.submit()
    world.drain()
    ready = _assert_ready(world, ready)
    left = _left_without_a_visual(world, "take-2")
    folders = {jobs._folder(ready), jobs._folder(left)}
    assert len(world.objects) == 4 and {_folder_of(key) for key in world.objects} == folders
    response = _over_http(world, method, path.format(world.item.id))
    assert response.status_code == status, response.text
    assert world.only_operation() is None
    cleanups = _take_cleanups(world)
    assert sorted(prefix for cleanup in cleanups for prefix in cleanup.object_prefixes) == sorted(
        folders
    )
    _sweep_after_the_wait(world, cleanups)
    assert world.objects == {}


def test_the_folder_is_emptied_only_after_a_late_upload_has_landed(world):
    op = world.submit()
    world.drain()
    folder = jobs._folder(_assert_ready(world, op))
    deleted_at = datetime.now(UTC)
    assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
    (cleanup,) = _take_cleanups(world)
    wait = cleanup.next_attempt_at - deleted_at
    assert timedelta(minutes=14) < wait < timedelta(minutes=16), wait
    world.objects[f"{folder}late.mp4"] = b"a worker that outlived the delete"
    stored = dict(world.objects)
    assert purge_job_storage.run(str(cleanup.id))["status"] == "skipped"
    assert world.objects == stored
    _sweep_after_the_wait(world, [cleanup])
    assert world.objects == {}


def _a_clip(path: str) -> dict:
    return {"all_candidates": {"clip_paths": [path]}}


def _a_card(path: str) -> dict:
    overlay = {"kind": "image", "src_gcs_path": path}
    return {"assembly_plan": {"variants": [{"id": "v1", "overlays": [overlay]}]}}


def _a_pinned_picture(path: str) -> dict:
    pinned = {"media_id": "m1", "gcs_path": path, "kind": "video"}
    return {"assembly_plan": {PHONE_VISUALS_FIELD: [pinned]}}


def _a_pending_suggestion(path: str) -> dict:
    return {
        "assembly_plan": {
            "variants": [{"id": "v1", "overlay_suggestions": [{"src_gcs_path": path}]}]
        }
    }


@contextmanager
def _an_edit(world, use, path: str, *, its_post: bool) -> Iterator[Job]:
    """A finished video of this creator that uses `path`, as the post's own or as another edit."""
    video = Job(
        user_id=world.user_id,
        status="done",
        raw_storage_path=f"users/{world.user_id}/plan/{uuid.uuid4()}/pool/{uuid.uuid4()}-a.mov",
        content_plan_item_id=world.item.id if its_post else None,
        **use(path),
    )
    world.db.add(video)
    world.db.flush()
    if its_post:
        world.item.current_job_id = video.id
    world.db.commit()
    try:
        yield video
    finally:
        world.db.rollback()
        world.db.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": video.id})
        world.db.commit()


@pytest.mark.parametrize("lets_go", ["the edit is deleted", "the edit stops showing it"])
@pytest.mark.parametrize(
    "use, its_post",
    [(_a_clip, True), (_a_card, True), (_a_pinned_picture, True), (_a_card, False)],
    ids=[
        "a clip of the post's kept video",
        "a card in the post's kept video",
        "a pinned picture in the post's kept video",
        "a card in another edit",
    ],
)
def test_a_file_an_edit_shows_goes_once_the_last_edit_lets_go(
    world, monkeypatch, use, its_post, lets_go
):
    """Only the shown file outlives the post, and only while an edit still shows it."""
    monkeypatch.setattr(purge_job_storage, "apply_async", lambda *_args, **_options: None)
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    shown = op.output_path
    assert set(world.objects) == {op.original_path, shown}
    with _an_edit(world, use, shown, its_post=its_post) as video:
        assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
        (cleanup,) = _take_cleanups(world)
        for _ in range(2):
            swept_at = datetime.now(UTC)
            _sweep_after_the_wait(world, [cleanup], ends="pending")
            assert set(world.objects) == {shown}
            world.db.expire_all()
            waiting = world.db.get(JobStorageDeletion, cleanup.id)
            assert waiting.last_error is None
            assert timedelta(hours=23) < waiting.next_attempt_at - swept_at < timedelta(hours=25)
        assert world.db.get(Job, video.id).content_plan_item_id is None
        if lets_go == "the edit is deleted":
            assert _over_http(world, "DELETE", f"/me/jobs/{video.id}").status_code == 204
        else:
            world.db.execute(
                update(Job).where(Job.id == video.id).values(assembly_plan={}, all_candidates={})
            )
            world.db.commit()
        _sweep_after_the_wait(world, [cleanup])
        assert world.objects == {}


def test_a_card_nobody_accepted_holds_nothing(world):
    """A pending suggestion is not shown, so the post's folder goes whole and its cleanup ends."""
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    with _an_edit(world, _a_pending_suggestion, op.output_path, its_post=True):
        assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
        _sweep_after_the_wait(world, _take_cleanups(world))
        assert world.objects == {}


@pytest.mark.parametrize(
    "capability, queued",
    [("video", True), ("scene", True), ("image", True), ("image_edit", True), ("narration", False)],
)
def test_each_kind_of_take_queues_the_folder_it_is_stored_in(world, capability, queued):
    """Videos and scenes are stored by `scene_video_path`, which `_folder` reads. Narration is
    stored outside the post (`voiceover-uploads/direct/`), so its files are not covered yet."""
    own = {"video": {"take_key": "kri-1866"}, "scene": {"scene_doc": {}}}.get(capability, {})
    op = GeneratedMediaOperation(
        user_id=world.user_id,
        plan_item_id=world.item.id,
        client_event_id=f"kri-1866-{capability}",
        request_digest="0" * 64,
        capability=capability,
        **own,
    )
    world.db.add(op)
    world.db.commit()
    folder = jobs._folder(op)
    world.delete_row("plan_items", world.item.id)
    queued_prefixes = [
        prefix for cleanup in _take_cleanups(world) for prefix in cleanup.object_prefixes
    ]
    assert queued_prefixes == ([folder] if queued else [])


def test_a_generated_picture_goes_with_its_post(world):
    """A picture's path is written in `admit_generated_asset`, not by `scene_video_path`."""
    op = GeneratedMediaOperation(
        user_id=world.user_id,
        plan_item_id=world.item.id,
        client_event_id="kri-1866-picture",
        request_digest="0" * 64,
        capability="image",
        state="submitting",
    )
    world.db.add(op)
    world.db.flush()
    owner = {"owner_id": world.user_id, "plan_item_id": world.item.id}
    persist_generated_asset(world.db, op, png(), **owner)
    admit_generated_asset(world.db, op, **owner)
    world.db.commit()
    assert list(world.objects) == [op.output_path]
    assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
    _sweep_after_the_wait(world, _take_cleanups(world))
    assert world.objects == {}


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
    assert op.state == "ready"


# Row 22


@pytest.mark.parametrize("stuck", ["the copy", "fal's file", "the preview"])
def test_a_visual_delete_that_fails_halfway_is_finished_by_the_sweep(world, monkeypatch, stuck):
    from app.tasks.maintenance import reconcile_stale_pool_assets

    # The sweep orders a preview for every Visual without one, also what the verify CLI left.
    monkeypatch.setattr(Task, "apply_async", lambda *_args, **_options: None)
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    asset_id = op.asset_id
    preview = f"{op.output_path}.preview.jpg"
    world.objects[preview] = b"jpg"
    world.db.get(PlanItemAsset, op.asset_id).preview_gcs_path = preview
    world.db.commit()
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    path = f"/plan-items/{world.item.id}/assets/{op.asset_id}"
    world.undeletable = {
        "the copy": op.content_sha256,
        "fal's file": "/original-",
        "the preview": ".preview.jpg",
    }[stuck]
    assert _over_http(world, "DELETE", path).status_code == 503
    reconcile_stale_pool_assets()
    assert world.objects != {} and world.db.get(PlanItemAsset, op.asset_id) is not None
    world.undeletable = "nothing"
    reconcile_stale_pool_assets()
    world.db.expire_all()
    assert world.objects == {} and world.db.get(PlanItemAsset, asset_id) is None


def test_deleting_the_visual_deletes_fals_file_too(world, monkeypatch):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    response = _over_http(world, "DELETE", f"/plan-items/{world.item.id}/assets/{op.asset_id}")
    assert response.status_code == 200, response.text
    assert world.objects == {}


# Row 23


def test_no_private_link_reaches_the_log(world, caplog):
    """Celery logs at INFO, where httpx writes the whole URL of every request."""
    caplog.set_level(logging.INFO)
    world.submit()
    world.cancel(world.submit("take-2"))
    world.drain(polls_only=True)
    assert (world.fake.seen("cancel"), world.fake.seen("download")) == (1, 1)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as other:
        other.get("https://another.example/kept")
    httpx_lines = [r.getMessage() for r in caplog.records if r.name == "httpx"]
    assert len(httpx_lines) == 1 and "another.example/kept" in httpx_lines[0]
    assert "fal.media" not in caplog.text


# Row 24


def test_a_healthy_job_is_asked_about_often_enough(world):
    """15 s from fal finishing to `ready`: at most 5 s until we look, 10 s for our own work."""
    world.fake.polls_before_complete = 10**6
    world.submit()
    world.drain()
    assert sum(world.countdowns) >= 12 * 60 and max(world.countdowns) <= 5


@pytest.mark.parametrize("link", ["status_code", "result_status", "download_status"])
def test_an_error_does_not_slow_the_next_ask_past_the_limit(world, link):
    setattr(world.fake, link, 503)
    world.submit()
    world.drain(limit=40)
    assert 5 < max(world.countdowns) <= 8


def test_late_poll_messages_leave_one_chain(world):
    """The sweep takes a message that waited too long for a lost one, and sends another."""
    world.fake.polls_before_complete = 10**6
    op = world.submit()
    for _ in range(3):
        world.reconcile()
    assert len(world.queue) == 4
    world.drain(limit=20)
    assert len(world.queue) == 1
    world.fake.polls_before_complete = 0
    world.drain()
    _assert_ready(world, op)


def test_a_poll_that_always_comes_late_still_finishes_the_job(world):
    """Each message arrives after the sweep has sent the next one."""
    op = world.submit()
    for _ in range(world.fake.polls_before_complete + 1):
        world.reconcile()
        world.queue.sort(key=lambda entry: entry[2])
        world.drain(limit=1)
    assert world.op(op.id).state == "provider_complete"


def test_a_message_delivered_twice_stays_one_chain(world):
    world.fake.polls_before_complete = 10**6
    world.submit()
    world.queue.append(world.queue[0])
    world.drain(limit=10)
    assert len(world.queue) == 1


# The scene limit next door


def test_a_clip_is_not_one_of_the_days_scenes(world):
    world.submit()
    assert scenes_started_today(world.db, world.user.id) == 0
    world.db.add(
        GeneratedMediaOperation(
            user_id=world.user.id,
            plan_item_id=world.item.id,
            client_event_id=str(uuid.uuid4()),
            request_digest="scene",
            capability="scene",
            state="ready",
            request_metadata={},
            scene_doc={},
        )
    )
    world.db.commit()
    assert scenes_started_today(world.db, world.user.id) == 1
