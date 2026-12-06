"""KRI-1693: a phone export whose bytes landed but whose phone never sent `complete`.

Failure modes written before the code: docs/reviews/kri-1693-export-resume-failure-modes.md
(A1–A10). Real PostgreSQL, real (local) object storage and the real byte/format
verifier: the sweep is driven exactly as Beat and the render worker would run it.
The phone reproduction it stands in for: job 4567e756 on 2026-12-05 sat `syncing`
from 15:09:19 (screen locked, Kria suspended) until the creator reopened Kria at 15:15:25.
"""

# ruff: noqa: F811 -- shared fixture registration
from __future__ import annotations

import copy
import hashlib
import os
import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.auth import get_current_user
from app.config import settings
from app.database import sync_session
from app.main import app
from app.models import Job, TemporaryMediaUpload
from app.services.device_render import PAUSED_FIELD, device_record, save_device_record
from app.storage import local_object_path
from app.tasks import device_export_finalizer as finalizer
from app.tasks import export_verification
from tests.kria.test_render_retry_postgres import client, seed_failed  # noqa: F401

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_provider", "local")
    monkeypatch.setattr(settings, "e2e_fixtures", True)
    monkeypatch.setattr(settings, "local_storage_root", str(tmp_path / "bucket"))
    monkeypatch.setattr(settings, "local_storage_base_url", "http://storage.test")
    (tmp_path / "bucket").mkdir()
    return tmp_path


@pytest.fixture
def dispatched(monkeypatch):
    """Capture the two broker hops; the test runs each task body itself."""
    calls = SimpleNamespace(finalize=[], verify=[])
    monkeypatch.setattr(finalizer, "enqueue", lambda *args: calls.finalize.append(args))
    monkeypatch.setattr(export_verification, "enqueue", lambda *args: calls.verify.append(args))
    return calls


def _phone_export(directory: Path, recipe) -> Path:
    """The MP4 a phone would upload for the pinned recipe: h264/yuv420p/aac at its canvas."""
    output = directory / f"export-{uuid.uuid4()}.mp4"
    size = f"{recipe.canvas.width}x{recipe.canvas.height}"
    duration = f"{recipe.duration:.3f}"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=gray:s={size}:r={recipe.frame_rate}:d={duration}",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", duration, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(output),
        ],
        check=True,
    )  # fmt: skip
    return output


def _seed_uploaded(storage_root: Path, *, land: bool = True, age_s: float = 120, tamper=False):
    """A phone that reserved and PUT its export, then went quiet (screen locked)."""
    case = seed_failed()
    attempt = str(uuid.uuid4())
    path = f"{case.user_id}/{case.job_id}/device/{attempt}.mp4"
    with sync_session() as db:
        job = db.get(Job, case.job_id)
        record = device_record(job, "first")
        record["status"].update(phase="syncing", reason_code=None)
        recipe_request = record["status"]["request"]
        from app.kria.device_render import DeviceRenderRequest

        recipe = DeviceRenderRequest.model_validate(recipe_request).recipe
        export = _phone_export(storage_root, recipe)
        reserved_bytes = export.read_bytes()
        record["attempts"] = {
            attempt: {
                "path": path,
                "size": len(reserved_bytes),
                "sha256": hashlib.sha256(reserved_bytes).hexdigest(),
                "brand_tail": "none",
            }
        }
        save_device_record(job, "first", record)
        db.add(
            TemporaryMediaUpload(
                user_id=case.user_id,
                object_path=path,
                purpose="device_export",
                status="reserved",
                retention_expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
        db.commit()
    if land:
        target = local_object_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = bytearray(reserved_bytes)
        if tamper:  # Same length, different bytes: not the file the phone reserved.
            data[-1] ^= 0xFF
        target.write_bytes(bytes(data))
        stamp = time.time() - age_s
        os.utime(target, (stamp, stamp))
    body = {"identity": recipe_request["identity"], "attempt_id": attempt}
    return SimpleNamespace(case=case, attempt=attempt, path=path, body=body)


def _record(case):
    with sync_session() as db:
        job = db.get(Job, case.job_id)
        return job.status, device_record(job, "first"), copy.deepcopy(job.assembly_plan)


def _update_record(case, change):
    with sync_session() as db:
        job = db.get(Job, case.job_id)
        record = device_record(job, "first")
        change(job, record)
        save_device_record(job, "first", record)
        db.commit()


def test_uploaded_export_publishes_without_the_phone_and_the_phone_replay_is_a_no_op(
    client, storage_root, dispatched
):
    seeded = _seed_uploaded(storage_root)
    summary = finalizer.finalize_uploaded_device_exports.run()
    assert summary["dispatched"] == 1
    assert dispatched.finalize == [(str(seeded.case.job_id), str(seeded.case.user_id), seeded.body)]
    _, record, _ = _record(seeded.case)
    assert record["attempts"][seeded.attempt][finalizer.FINALIZE_FIELD]["runs"] == 1

    outcome = finalizer.finalize_device_export.run(*dispatched.finalize[0])

    assert outcome == "published"
    status, record, assembly = _record(seeded.case)
    assert status == "variants_ready"
    assert record["status"]["phase"] == "published"
    assert record["published_attempt"] == seeded.attempt
    variant = assembly["variants"][0]
    assert variant["video_path"] == seeded.path
    assert variant["render_generation_id"] == seeded.attempt
    # The phone comes back later (Kria reopened): its own `complete` for the same
    # attempt is answered from the published record. No second video.
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=seeded.case.user_id)
    replay = client[0].post(
        f"/me/jobs/{seeded.case.job_id}/device-render/complete", json=seeded.body
    )
    assert replay.status_code == 200, replay.text
    assert _record(seeded.case)[1]["published_attempt"] == seeded.attempt
    # A published job is not scanned again.
    dispatched.finalize.clear()
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0
    assert dispatched.finalize == []


@pytest.mark.parametrize(
    ("land", "age_s"),
    [(False, 120), (True, 5)],
    ids=["upload-not-finished", "phone-may-still-complete"],
)
def test_missing_or_unsettled_upload_is_left_to_the_phone(
    client, storage_root, dispatched, land, age_s
):
    seeded = _seed_uploaded(storage_root, land=land, age_s=age_s)
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0
    _, record, _ = _record(seeded.case)
    assert record["status"]["phase"] == "syncing"
    assert finalizer.FINALIZE_FIELD not in record["attempts"][seeded.attempt]


def test_wrong_bytes_never_publish_and_are_not_redownloaded_every_tick(
    client, storage_root, dispatched
):
    """Negative control: same length as the reservation, different content."""
    seeded = _seed_uploaded(storage_root, tamper=True)
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 1
    outcome = finalizer.finalize_device_export.run(*dispatched.finalize[0])
    assert outcome.startswith("refused:")
    status, record, assembly = _record(seeded.case)
    assert record["status"]["phase"] != "published"
    assert record.get("published_attempt") is None
    assert assembly["variants"][0]["video_path"] == "last-good.mp4"
    assert status == "awaiting_device"
    dispatched.finalize.clear()
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0


@pytest.mark.parametrize("fence", ["creator-stop", "newer-edit"])
def test_a_stopped_or_superseded_render_is_never_finished_by_the_server(
    client, storage_root, dispatched, fence
):
    seeded = _seed_uploaded(storage_root)

    def change(job, record):
        if fence == "creator-stop":
            record[PAUSED_FIELD] = {"at": datetime.now(UTC).isoformat()}
        else:
            assembly = copy.deepcopy(job.assembly_plan)
            assembly["variants"][0]["render_generation_id"] = "newer-approved-edit"
            job.assembly_plan = assembly

    _update_record(seeded.case, change)
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0
    assert _record(seeded.case)[1]["status"]["phase"] == "syncing"


def test_policy_export_goes_to_the_same_background_check_the_phone_would_start(
    client, storage_root, dispatched
):
    seeded = _seed_uploaded(storage_root)

    def change(job, record):
        record["actual_export_policy"] = {"version": 1, "source_receipts_digest": "d" * 64}

    _update_record(seeded.case, change)
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 1
    assert finalizer.finalize_device_export.run(*dispatched.finalize[0]) == "checking"
    assert dispatched.verify == [(str(seeded.case.job_id), str(seeded.case.user_id), seeded.body)]
    _, record, _ = _record(seeded.case)
    task = record["attempts"][seeded.attempt]["verification_task"]
    assert task["state"] == "queued"
    # The verification outbox now owns it; the sweep does not dispatch it again.
    dispatched.finalize.clear()
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0


def test_a_fresh_upload_is_found_even_behind_older_waiting_projects(
    client, storage_root, dispatched, monkeypatch
):
    """Review finding: the sweep read only the oldest `awaiting_device` jobs. A project
    that waits for a phone for hours (never reopened) filled that page, and a phone
    suspended right after its upload was never reached until the reaper's 24 h."""
    stale = _seed_uploaded(storage_root, land=False)
    with sync_session() as db:
        db.get(Job, stale.case.job_id).updated_at = datetime.now(UTC) - timedelta(hours=6)
        db.commit()
    fresh = _seed_uploaded(storage_root)
    monkeypatch.setattr(finalizer, "_BATCH_LIMIT", 1)

    summary = finalizer.finalize_uploaded_device_exports.run()

    assert summary["dispatched"] == 1
    assert dispatched.finalize == [(str(fresh.case.job_id), str(fresh.case.user_id), fresh.body)]


def test_an_older_completed_upload_is_reached_behind_newer_waiting_projects(
    client, storage_root, dispatched, monkeypatch
):
    """Review (Tadic, 2026-12-06): a newest-first page can fill with newer phones that
    are still rendering or still uploading, and the older upload that already landed is
    never reached. Page size 1 stands in for a full page of 200."""
    older = _seed_uploaded(storage_root)
    with sync_session() as db:
        db.get(Job, older.case.job_id).updated_at = datetime.now(UTC) - timedelta(hours=2)
        db.commit()
    still_uploading = [_seed_uploaded(storage_root, land=False) for _ in range(2)]
    still_rendering = seed_failed()  # awaiting_device, record not syncing
    monkeypatch.setattr(finalizer, "_BATCH_LIMIT", 1)

    summary = finalizer.finalize_uploaded_device_exports.run()

    assert dispatched.finalize == [(str(older.case.job_id), str(older.case.user_id), older.body)]
    assert summary["dispatched"] == 1
    for waiting in still_uploading:
        _, record, _ = _record(waiting.case)
        assert record["status"]["phase"] == "syncing"
        assert finalizer.FINALIZE_FIELD not in record["attempts"][waiting.attempt]
    with sync_session() as db:
        assert db.get(Job, still_rendering.job_id).status == "awaiting_device"


def _publication_count(case) -> dict:
    """Everything a publish writes once: activity row, attached upload, published attempt."""
    from sqlalchemy import func, select

    from app.models import NativeActivity

    with sync_session() as db:
        job = db.get(Job, case.job_id)
        record = device_record(job, "first")
        return {
            "video_ready_activities": db.scalar(
                select(func.count())
                .select_from(NativeActivity)
                .where(NativeActivity.job_id == case.job_id, NativeActivity.kind == "video_ready")
            ),
            "attached_uploads": db.scalar(
                select(func.count())
                .select_from(TemporaryMediaUpload)
                .where(
                    TemporaryMediaUpload.user_id == case.user_id,
                    TemporaryMediaUpload.status == "attached",
                )
            ),
            "published_attempt": record.get("published_attempt"),
            "finished_at": job.finished_at,
            "status": job.status,
        }


def test_a_lock_during_the_upload_publishes_exactly_once_without_a_reopen(
    client, storage_root, dispatched
):
    """Review (Tadic, 2026-12-06): lock during an active upload; the server publishes
    exactly once without the creator reopening Kria. Walks every path that can complete
    the attempt (failure mode A13) against real PostgreSQL and storage."""
    seeded = _seed_uploaded(storage_root)
    target = local_object_path(seeded.path)
    in_flight = target.with_name(target.name + ".partial")
    target.rename(in_flight)

    # Locked, background upload still running: nothing to finish yet.
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0
    # The background upload lands while locked; the phone could still send `complete`.
    in_flight.rename(target)
    os.utime(target, (time.time() - 5, time.time() - 5))
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0
    # Settled with no `complete`: the server takes it, once.
    os.utime(target, (time.time() - 120, time.time() - 120))
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 1
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0  # next tick
    assert len(dispatched.finalize) == 1

    assert finalizer.finalize_device_export.run(*dispatched.finalize[0]) == "published"
    first = _publication_count(seeded.case)
    assert first["status"] == "variants_ready"
    assert first["published_attempt"] == seeded.attempt
    assert first["video_ready_activities"] == 1
    assert first["attached_uploads"] == 1

    # The broker redelivers the same dispatch (acks_late after a worker restart).
    assert finalizer.finalize_device_export.run(*dispatched.finalize[0]) == "published"
    # iOS wakes Kria for its finished background upload, or the creator reopens it.
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=seeded.case.user_id)
    for _ in range(2):
        replay = client[0].post(
            f"/me/jobs/{seeded.case.job_id}/device-render/complete", json=seeded.body
        )
        assert replay.status_code == 200, replay.text
    # Later ticks never pick it up again.
    dispatched.finalize.clear()
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 0

    assert _publication_count(seeded.case) == first


@pytest.mark.parametrize("first_in", ["server", "phone"])
def test_the_server_and_the_woken_phone_finishing_at_once_publish_once(
    client, storage_root, dispatched, monkeypatch, first_in
):
    """The phone's background-upload wake and the server sweep complete the same
    attempt at the same moment. The first holds the owner lock through its byte checks;
    the second must wait and then answer from the published record."""
    import threading

    from app.routes import device_render as route

    seeded = _seed_uploaded(storage_root)
    assert finalizer.finalize_uploaded_device_exports.run()["dispatched"] == 1
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=seeded.case.user_id)

    verify = route._verify_export
    first_inside = threading.Event()
    timeline: dict[str, float] = {}

    def slow_first_verify(*args, **kwargs):
        if not first_inside.is_set():
            first_inside.set()
            time.sleep(1.5)  # hold the owner lock while the other caller arrives
            timeline["first_verify_done"] = time.monotonic()
        return verify(*args, **kwargs)

    monkeypatch.setattr(route, "_verify_export", slow_first_verify)
    results: dict[str, object] = {}

    def server():
        results["server"] = finalizer.finalize_device_export.run(*dispatched.finalize[0])

    def phone():
        timeline["second_started"] = time.monotonic()
        response = client[0].post(
            f"/me/jobs/{seeded.case.job_id}/device-render/complete", json=seeded.body
        )
        results["phone"] = (response.status_code, response.json())

    runners = {"server": server, "phone": phone}
    leader = threading.Thread(target=runners[first_in])
    leader.start()
    assert first_inside.wait(30)
    if first_in == "phone":
        timeline["second_started"] = time.monotonic()
    follower = threading.Thread(target=runners["phone" if first_in == "server" else "server"])
    follower.start()
    leader.join(60)
    follower.join(60)

    # The two really overlapped: the second caller started inside the first one's checks.
    assert timeline["second_started"] < timeline["first_verify_done"]
    assert results["server"] == "published"
    assert results["phone"][0] == 200, results["phone"]
    counts = _publication_count(seeded.case)
    assert counts["published_attempt"] == seeded.attempt
    assert counts["video_ready_activities"] == 1
    assert counts["attached_uploads"] == 1
    assert counts["status"] == "variants_ready"
