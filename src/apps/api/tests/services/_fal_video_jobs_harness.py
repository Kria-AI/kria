"""Shared harness for the paid fal video-job Postgres tests (KRI-1818).

The failure list these files cover is docs/pipelines/generated-media-fal.md, "Video jobs: failure
modes". Each `# Row N` heading is a row of that table. Real HTTP transport raises, so no test here
can reach fal or any paid provider. The `world` fixture proves at teardown at most one provider
submit per take.

The suite is split across `test_fal_video_jobs_*_postgres.py` so CI's `--dist loadfile` can run
the files on different xdist workers, and so shard packing can weigh each file.
"""

from __future__ import annotations

import json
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
from functools import lru_cache
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Text, cast, event, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import (
    RunContext,
)
from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import settings
from app.database import engine, sync_engine, sync_session
from app.models import (
    ContentPlan,
    CreationThread,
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
from app.services.generated_media import (
    reconcile_generated_media,
    retry_generated_storage,
)
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from app.services.phone_sources import PHONE_VISUALS_FIELD
from app.tasks.account_lifecycle import purge_job_storage
from tests.fixtures.fake_fal import FAKE_FAL_KEY, FakeFal, fake_clip, truncated_clip


def require_postgres() -> None:
    """Skip the importing test module when the scratch Postgres is missing."""
    if not (make_url(settings.database_url).database or "").endswith("_test"):
        pytest.skip("requires a *_test database", allow_module_level=True)
    try:
        with sync_session() as _probe:
            _probe.execute(text("select 1 from fal_request_deletions limit 1"))
    except Exception as _exc:  # noqa: BLE001 - unreachable or unmigrated => skip, never fail
        pytest.skip(f"test Postgres not ready: {type(_exc).__name__}", allow_module_level=True)


require_postgres()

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


@lru_cache(maxsize=64)
def _probed_streams(media: bytes) -> tuple[dict, ...]:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as file:
        file.write(media)
        file.flush()
        found = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", file.name],
            check=True,
            capture_output=True,
        ).stdout
    return tuple(json.loads(found)["streams"])


def _streams(media: bytes) -> list[dict]:
    return [dict(stream) for stream in _probed_streams(media)]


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


# Per-account daily count (KRI-1834): docs/pipelines/generated-media-fal.md, "Per-effect access and
# reasons", rows FM6, FM7, FM9 and FM10.


def _other_angle(n: int) -> dict:
    return {**BOOT, "prompt": f"Another angle, number {n}."}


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


def _assert_ended(world, op, failure_code, *, estimated):
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", failure_code)
    assert (op.actual_usd, op.request_metadata["actual_is_estimate"]) == (
        Decimal("0.42"),
        estimated,
    )
    assert world.ledger() == [("settled", 0.42)]
    assert world.objects == {} and op.asset_id is None and op.pending_content is None


def _slow_file(world, monkeypatch):
    monkeypatch.setattr(fal_transport, "DOWNLOAD_DEADLINE_S", 0.1)
    world.fake.on_answer["download"] = lambda: time.sleep(0.2)


# Row 12


@lru_cache(maxsize=32)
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


@lru_cache(maxsize=8)
def _hdr(transfer: str) -> bytes:
    tags = f"setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc"
    return _encoded("-vf", tags, *TEN_BIT)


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


def _fill_visuals(world):
    world.db.execute(
        text(
            "INSERT INTO plan_item_assets (id, user_id, plan_item_id, kind, status, gcs_path) "
            "SELECT gen_random_uuid(), :user, :item, 'image', 'ready', 'fill/' || n "
            "FROM generate_series(1, 1000) n"
        ),
        {"user": world.user.id, "item": world.item.id},
    )
    world.db.commit()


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
