"""Tests for GET /health/beat.

External uptime monitors typically alert on a non-2xx status alone without
parsing the body — the status code is the actionable signal, so it's
asserted explicitly alongside the JSON body in every case.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app


def _client() -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _no_publish_stamp():
    """Keep the 200/503 cases below hermetic: they pin the regression contract
    (status code + `age_seconds`) and must not read a real Redis."""
    with patch("app.services.beat_heartbeat.beat_publish_age_seconds", return_value=None):
        yield


def test_healthy_returns_200():
    with patch("app.services.beat_heartbeat.beat_heartbeat_status", return_value=(True, 45.0)):
        resp = _client().get("/health/beat")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["age_seconds"] == 45.0


def test_unhealthy_returns_503():
    with patch("app.services.beat_heartbeat.beat_heartbeat_status", return_value=(False, 1200.0)):
        resp = _client().get("/health/beat")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["age_seconds"] == 1200.0


def test_never_recorded_returns_503_with_null_age():
    with patch("app.services.beat_heartbeat.beat_heartbeat_status", return_value=(False, None)):
        resp = _client().get("/health/beat")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["age_seconds"] is None


# ── FM2 (KRI-1650): the route says which side stopped ───────────────────────
# Both external watches (beat-health.yml, the hourly routine) keep reading only
# the status code and `age_seconds`; the new fields are additive.


def _get(healthy, success_age, publish_age):
    with (
        patch(
            "app.services.beat_heartbeat.beat_heartbeat_status",
            return_value=(healthy, success_age),
        ),
        patch(
            "app.services.beat_heartbeat.beat_publish_age_seconds",
            return_value=publish_age,
        ),
    ):
        return _client().get("/health/beat")


def test_fm2_healthy_reports_both_ages_and_no_stalled_side():
    resp = _get(True, 45.0, 20.0)

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "age_seconds": 45.0,
        "success_age_seconds": 45.0,
        "publish_age_seconds": 20.0,
        "stalled_side": None,
    }


def test_fm2_beat_silent_is_the_beat_side():
    """H1/H2: Beat stopped sending, so nothing finishes either."""
    resp = _get(False, 1200.0, 1210.0)

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["age_seconds"] == 1200.0
    assert body["publish_age_seconds"] == 1210.0
    assert body["stalled_side"] == "beat"


def test_fm2_beat_sending_but_nothing_finishing_is_the_workers_side():
    """H3/H4: Beat still sends, the light pool does not finish Beat tasks."""
    resp = _get(False, 1200.0, 25.0)

    assert resp.status_code == 503
    body = resp.json()
    assert body["success_age_seconds"] == 1200.0
    assert body["publish_age_seconds"] == 25.0
    assert body["stalled_side"] == "workers"


def test_fm2_no_publish_reading_is_unknown_not_a_guess():
    resp = _get(False, 1200.0, None)

    assert resp.status_code == 503
    assert resp.json()["stalled_side"] == "unknown"
