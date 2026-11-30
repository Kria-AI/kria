"""KRI-1677: editor sources name the storage generation their URL is pinned to (flagged)."""

from types import SimpleNamespace

import pytest

from app import storage
from app.routes import generative_jobs as routes

PATH = "users/7/uploads/clip.mp4"
JOB = SimpleNamespace(assembly_plan={}, user_id=7)


def unpinned(path, ttl):
    return f"https://signed/{path}"


@pytest.fixture
def pinned_calls(monkeypatch):
    calls = []

    def sign(path, *, generation, expiration_minutes=15):
        calls.append((path, generation))
        return f"https://signed/{path}?generation={generation}"

    monkeypatch.setattr(storage, "signed_get_url_for_generation", sign)
    return calls


def test_flag_off_leaves_the_source_unchanged(monkeypatch, pinned_calls):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_enabled", False)
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation="42")
    url = f"https://signed/{PATH}"
    assert source == {"media_id": "m1", "source_url": url, "local_required": False}
    assert pinned_calls == []


@pytest.fixture(autouse=True)
def admit_everyone(monkeypatch):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_user_ids", ["*"])


def test_an_account_off_the_allowlist_gets_the_unchanged_source(monkeypatch, pinned_calls):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_enabled", True)
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_user_ids", ["8"])
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation="42")
    assert "object_generation" not in source
    assert pinned_calls == []
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_user_ids", ["7"])
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation="42")
    assert source["object_generation"] == "42"


def test_flag_on_pins_the_url_to_the_recorded_generation(monkeypatch, pinned_calls):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_enabled", True)
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation="42")
    assert source["object_generation"] == "42"
    assert source["source_url"] == f"https://signed/{PATH}?generation=42"
    assert pinned_calls == [(PATH, "42")]


def test_flag_on_without_a_generation_keeps_the_unpinned_url(monkeypatch, pinned_calls):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_enabled", True)
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation=None)
    assert "object_generation" not in source
    assert source["source_url"] == f"https://signed/{PATH}"


def test_a_failed_pinned_signature_reports_the_source_unavailable(monkeypatch):
    monkeypatch.setattr(routes.settings, "editor_source_identity_cache_enabled", True)

    def refuse(path, *, generation, expiration_minutes=15):
        raise RuntimeError("generation gone")

    monkeypatch.setattr(storage, "signed_get_url_for_generation", refuse)
    source = routes._native_timeline_source(JOB, PATH, "m1", sign_url=unpinned, generation="42")
    assert source is None


def test_the_unset_field_stays_off_the_wire():
    out = routes.NativeTimelineSourceOut(media_id="m1", source_url="u").model_dump()
    assert "object_generation" not in out
