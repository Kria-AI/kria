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
