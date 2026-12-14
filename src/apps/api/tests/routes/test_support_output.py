"""Exercise the support route with real jobs, ownership and admin auth on Postgres.
Deny a wrong case, failed render, missing object and stale/foreign path.
Only the object store is replaced. Never return job debug details.
"""

import hashlib
import uuid
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import storage
from app.config import settings
from app.database import sync_session
from app.main import app
from app.models import Job, User


def test_output_access(monkeypatch):
    owner, job_id = uuid.uuid4(), uuid.uuid4()
    case = hashlib.sha256(f"Kria support {owner}".encode()).hexdigest()[:6].upper()
    path = f"generative-jobs/{job_id}/final.mp4"
    url = f"/admin/jobs/{job_id}/support-output/{case}"
    monkeypatch.setattr(settings, "admin_api_key", "support-test")
    with sync_session() as db:
        db.add(User(id=owner, email=f"{owner}@test.local"))
        db.flush()
        db.add(
            Job(
                id=job_id,
                user_id=owner,
                status="variants_ready",
                raw_storage_path="secret",
                assembly_plan={
                    "variants": [
                        {"variant_id": "original", "render_status": "ready", "video_path": path}
                    ]
                },
            )
        )
        db.commit()

    def sign(key, *, generation, expiration_minutes):
        assert (key, generation, expiration_minutes) == (path, "42", 2)
        return "https://storage.googleapis.com/bucket/test"

    monkeypatch.setattr(storage, "signed_get_url_for_generation", sign)
    monkeypatch.setattr(
        storage,
        "object_metadata_once",
        lambda *a, **kw: SimpleNamespace(size=100, generation="42", content_type="video/mp4"),
    )
    with TestClient(app) as client:
        assert client.post(url).status_code in (401, 422)
        client.headers.update({"x-admin-token": "support-test", "x-support-reviewer": "a" * 64})
        assert client.post(url[:-6] + "ZZZZZZ").status_code in (404, 422)
        assert (
            client.post(url[:-6] + ("111111" if case != "111111" else "222222")).status_code == 404
        )
        response = client.post(url)
        assert response.status_code == 200
        assert response.json() == {"url": "https://storage.googleapis.com/bucket/test"}
        assert "no-store" in response.headers["cache-control"]

        def missing(*a, **kw):
            raise FileNotFoundError()

        monkeypatch.setattr(storage, "object_metadata_once", missing)
        assert client.post(url).status_code == 404
        monkeypatch.setattr(
            storage,
            "object_metadata_once",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError()),
        )
        with sync_session() as db:
            job = db.get(Job, job_id)
            job.assembly_plan = {
                "variants": [
                    {
                        "variant_id": "original",
                        "render_status": "ready",
                        "video_path": f"jobs/{uuid.uuid4()}/x.mp4",
                    }
                ]
            }
            db.commit()
        assert client.post(url).status_code == 404
        with sync_session() as db:
            db.get(Job, job_id).status = "processing_failed"
            db.commit()
        assert client.post(url).status_code == 404
