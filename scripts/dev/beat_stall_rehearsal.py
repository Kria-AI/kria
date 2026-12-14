"""Seed and read the phone exports for scripts/dev/rehearse-beat-stall.sh (KRI-1801).

Local rehearsal only: refuses any database whose name does not end in `_test` and
any storage other than the local fixture adapter. The seeded case is the KRI-1693
integration tests' own: a phone reserved and uploaded its export, then went quiet
(screen locked) before calling `complete`.

Usage (from src/apps/api, with the rehearsal environment exported):
    python ../../../scripts/dev/beat_stall_rehearsal.py seed <label> <cases.json>
    python ../../../scripts/dev/beat_stall_rehearsal.py state <label> <cases.json>
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.engine import make_url

from app.config import settings

if not (make_url(settings.database_url).database or "").endswith("_test"):
    sys.exit("refusing: the rehearsal database name must end in _test")
if settings.storage_provider != "local" or not settings.e2e_fixtures:
    sys.exit("refusing: the rehearsal needs STORAGE_PROVIDER=local and E2E_FIXTURES=true")

from app.database import sync_session  # noqa: E402
from app.models import Job  # noqa: E402
from app.services.device_render import device_record  # noqa: E402
from tests.integration.test_device_export_server_finalize_postgres import (  # noqa: E402
    _publication_count,
    _seed_uploaded,
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def seed(label: str, cases_path: Path) -> None:
    # Uploaded two minutes ago: past the finalizer's 60 s settle window.
    seeded = _seed_uploaded(Path(settings.local_storage_root), age_s=120)
    cases = json.loads(cases_path.read_text()) if cases_path.exists() else {}
    cases[label] = {
        "job_id": str(seeded.case.job_id),
        "user_id": str(seeded.case.user_id),
        "attempt": seeded.attempt,
        "seeded_at": _now(),
    }
    cases_path.write_text(json.dumps(cases, indent=2))
    print(json.dumps({"label": label, **cases[label]}))


def state(label: str, cases_path: Path) -> None:
    case = json.loads(cases_path.read_text())[label]
    ids = SimpleNamespace(job_id=uuid.UUID(case["job_id"]), user_id=uuid.UUID(case["user_id"]))
    with sync_session() as db:
        job = db.get(Job, ids.job_id)
        record = device_record(job, "first")
        claim = record["attempts"][case["attempt"]].get("server_finalize") or {}
    counts = _publication_count(ids)
    print(
        json.dumps(
            {
                "at": _now(),
                "label": label,
                "phase": record["status"]["phase"],
                "job_status": counts["status"],
                "published_attempt_is_the_upload": counts["published_attempt"] == case["attempt"],
                "video_ready_activities": counts["video_ready_activities"],
                "attached_uploads": counts["attached_uploads"],
                "server_finalize_runs": claim.get("runs", 0),
            }
        )
    )


if __name__ == "__main__":
    command, label, cases_file = sys.argv[1:4]
    {"seed": seed, "state": state}[command](label, Path(cases_file))
