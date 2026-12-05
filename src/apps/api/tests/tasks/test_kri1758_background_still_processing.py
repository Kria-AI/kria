"""KRI-1758: a background still processing when the phone Talking render starts is waited for.

The approved strategy names a Visuals-pool photo or video behind the speaker. The worker binds only
`ready` pool rows, so a pick still uploading or being analysed used to become a `not_in_ready_pool`
lane drop: the video rendered without it and, for a camera pick, nothing said so. Driven through the
real phone Talking worker (Cafe T2 harness, `_run_generative_job`): only the pool reads and the
Celery delivery number are faked. Failure modes and the rows each test pins:
`docs/reviews/kri-1758-background-still-processing-failure-modes.md`.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

import app.services.phone_overlay_grounding as ogm
import app.services.pipeline_trace as pt
from app.services.job_failure_reasons import JOB_FAILURE_COPY, JOB_FAILURE_COPY_NO_RETRY
from app.tasks import generative_build as gb
from app.tasks.content_plan_build import job_failure_message
from tests.tasks.test_kri841_talking_ending_clip import (
    _POOL,
    COTOPAXI,
    OBLEA,
    _offline,  # noqa: F401 - autouse fixture the harness needs
    _pool_rows,
    _recipe,
)
from tests.tasks.test_speaker_background_strategy_worker import _job, _windows_job


def _processing(*ids: str, status: str = "analyzing") -> list[dict]:
    return [{"id": media_id, "kind": _POOL[media_id]["kind"], "status": status} for media_id in ids]


def _pool(monkeypatch, *, ready: list[str], processing: list[dict]) -> None:
    """The item's pool as the render sees it: the `ready` rows and the rows still on the way."""
    monkeypatch.setattr(ogm, "_load_ready_pool_assets", lambda *a, **k: _pool_rows(ready))
    monkeypatch.setattr(ogm, "_load_processing_pool_assets", lambda *a, **k: list(processing))


@contextmanager
def _delivery(retries: int | None):
    """The Celery delivery number `orchestrate_generative_job` binds (None: a direct call)."""
    token = gb._TASK_RETRIES.set(retries)
    try:
        yield
    finally:
        gb._TASK_RETRIES.reset(token)


def _ingest_spy(monkeypatch) -> list[str]:
    calls: list[str] = []
    real = gb._ingest_clips

    def _spy(*args, **kwargs):
        calls.append("ingest")
        return real(*args, **kwargs)

    monkeypatch.setattr(gb, "_ingest_clips", _spy)
    return calls


def _events(monkeypatch) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        pt,
        "record_pipeline_event",
        lambda _stage, name, payload=None, **_k: seen.append((name, dict(payload or {}))),
    )
    return seen


def _fails(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def _fail(_job_id, detail, **kwargs):
        calls.append({"detail": detail, **kwargs})
        return True

    monkeypatch.setattr(gb, "_fail_job", _fail)
    monkeypatch.setattr(gb, "mark_failed_phase", lambda _job_id: None)
    return calls


NOT_READY = [entry for entry in _POOL if entry != COTOPAXI]


def test_a_background_still_processing_holds_the_render_then_reaches_the_recipe(monkeypatch):
    """Rows 1, 3, 8, 12: re-queued with a countdown before any ingest, nothing persisted; the next
    delivery, with the photo ready, renders it behind the speaker."""
    job = _job(monkeypatch, background={"media_id": f"asset-{COTOPAXI}"})
    _pool(monkeypatch, ready=NOT_READY, processing=_processing(COTOPAXI))
    ingested = _ingest_spy(monkeypatch)
    events = _events(monkeypatch)
    plan_before = dict(job.assembly_plan)

    with _delivery(0), pytest.raises(gb._PlanningRetry) as held:
        gb._run_generative_job(str(job.id))

    assert (held.value.failure_reason, held.value.countdown, held.value.max_retries) == (
        "speaker_background_processing",
        30,
        1,
    )
    assert ingested == [], "a held delivery must not ingest, transcribe or call any AI"
    assert job.status == "queued"
    assert job.assembly_plan == plan_before, "nothing is persisted while the render waits"
    assert (
        "speaker_background_wait",
        {
            "media_ids": [COTOPAXI],
            "attempt": 0,
            "outcome": "retry",
            "countdown_s": 30,
        },
    ) in events

    # The analysis finished before the next delivery.
    _pool(monkeypatch, ready=list(_POOL), processing=[])
    with _delivery(1):
        gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    layer = _recipe(job).speaker_background
    assert layer is not None and layer.asset_id == f"visual-{COTOPAXI}"
    receipt = job.assembly_plan["variants"][0]["phone_lane_receipt"]
    assert "background" in receipt["applied"]
    assert receipt["dropped"] == []


def test_red_control_without_the_wait_the_video_renders_without_the_background(monkeypatch):
    """The same delivery with the hold switched off is today's bug: rendered, background gone."""
    job = _job(monkeypatch, background={"media_id": f"asset-{COTOPAXI}"})
    _pool(monkeypatch, ready=NOT_READY, processing=_processing(COTOPAXI))
    monkeypatch.setattr(gb, "_hold_for_processing_background", lambda *a, **k: None)

    with _delivery(0):
        gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    assert _recipe(job).speaker_background is None
    receipt = job.assembly_plan["variants"][0]["phone_lane_receipt"]
    assert {"lane": "background", "reason": "not_in_ready_pool"} in receipt["dropped"]


def test_the_waits_follow_the_schedule_and_each_stays_under_the_heartbeat_window(monkeypatch):
    """Rows 4, 5: one countdown per delivery, none longer than the planning-retry cap."""
    job = _job(monkeypatch, background={"media_id": f"asset-{COTOPAXI}"})
    _pool(monkeypatch, ready=NOT_READY, processing=_processing(COTOPAXI, status="queued"))

    countdowns = []
    for attempt in range(len(gb._BACKGROUND_WAIT_COUNTDOWNS_S)):
        with _delivery(attempt), pytest.raises(gb._PlanningRetry) as held:
            gb._run_generative_job(str(job.id))
        assert held.value.max_retries == attempt + 1
        countdowns.append(held.value.countdown)

    assert countdowns == [30, 60, 90, 120, 120]
    assert max(countdowns) <= gb._PLANNING_RETRY_MAX_S < gb.settings.render_heartbeat_stale_after_s
    # Database autoretries (the task's max_retries=7) keep budget after every wait.
    assert len(countdowns) <= gb.orchestrate_generative_job.max_retries - 2


@pytest.mark.parametrize("retries", [len(gb._BACKGROUND_WAIT_COUNTDOWNS_S), None])
def test_after_the_last_wait_the_render_stops_plainly_instead_of_dropping_it(monkeypatch, retries):
    """Rows 13, 14: the waits ran out (or a direct call cannot wait): a retryable failure with its
    own sentence, and no recipe pinned without the background."""
    job = _job(monkeypatch, background={"media_id": f"asset-{COTOPAXI}"})
    _pool(monkeypatch, ready=NOT_READY, processing=_processing(COTOPAXI))
    failures = _fails(monkeypatch)
    ingested = _ingest_spy(monkeypatch)

    with _delivery(retries):
        gb._run_generative_job(str(job.id))

    assert job.status != "awaiting_device", "nothing may be pinned for the phone to render"
    assert "variants" not in job.assembly_plan
    assert ingested == []
    assert len(failures) == 1
    failure = failures[0]
    assert failure["failure_reason"] == "speaker_background_not_ready"
    assert failure["detail"] == JOB_FAILURE_COPY["speaker_background_not_ready"][0]
    assert "background" in failure["detail"] and "Try again" in failure["detail"]


def test_the_failure_reads_plainly_and_offers_a_retry(monkeypatch):
    """Rows 15, 16: its own sentence in every language; the no-retry card leaves the invitation out;
    the chat offers Retry (not a deterministic decline)."""
    from app.tasks.kria_runtime import _DETERMINISTIC_JOB_FAILURE_CODES

    full = job_failure_message("speaker_background_not_ready")
    short = job_failure_message("speaker_background_not_ready", retry=False)
    assert full == JOB_FAILURE_COPY["speaker_background_not_ready"][0]
    assert short == JOB_FAILURE_COPY_NO_RETRY["speaker_background_not_ready"][0]
    assert "Try again" not in short and "still being prepared" in short
    assert "speaker_background_not_ready" not in _DETERMINISTIC_JOB_FAILURE_CODES
    assert gb._classify_phone_plan_failure(gb.SpeakerBackgroundNotReady("x")) == (
        "speaker_background_not_ready",
        "typed",
    )


def test_a_sequence_entry_still_processing_holds_the_render_too(monkeypatch):
    """Row 2: the fill is ready but one of the photos taking turns behind her is not."""
    job = _windows_job(monkeypatch, [f"asset-{COTOPAXI}", f"asset-{OBLEA}"], cadence_s=6.0)
    _pool(monkeypatch, ready=[COTOPAXI], processing=_processing(OBLEA, status="uploaded"))

    with _delivery(0), pytest.raises(gb._PlanningRetry) as held:
        gb._run_generative_job(str(job.id))

    assert held.value.failure_reason == "speaker_background_processing"


@pytest.mark.parametrize(
    "case",
    [
        "ready",  # row 17: nothing to wait for
        "foreign",  # rows 10, 17: another item's row
        "other_row_processing",  # row 10: a processing row the background does not name
        "closed_gate",  # row 9
        "lane_request_wins",  # row 9
        "query_fails",  # row 11
    ],
)
def test_no_wait_where_the_render_would_not_use_the_row(monkeypatch, case):
    """Rows 9-11, 17: these render exactly as before, in the same delivery."""
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _lane_request
    from tests.tasks.test_speaker_background_worker import _background

    foreign = "asset-00000000-0000-4000-8000-0000000000ff"
    job = _job(
        monkeypatch,
        background={"media_id": foreign if case == "foreign" else f"asset-{COTOPAXI}"},
        enabled=case != "closed_gate",
        **(
            {"lane_request": {**_lane_request(), "background": _background(OBLEA, "image")}}
            if case == "lane_request_wins"
            else {}
        ),
    )
    if case == "ready":
        _pool(monkeypatch, ready=list(_POOL), processing=[])
    elif case == "foreign":
        _pool(monkeypatch, ready=list(_POOL), processing=_processing(OBLEA))
    elif case == "other_row_processing":
        _pool(monkeypatch, ready=list(_POOL), processing=_processing(OBLEA))
    elif case == "query_fails":
        _pool(monkeypatch, ready=NOT_READY, processing=[])

        def _boom(*_a, **_k):
            raise RuntimeError("pool read failed")

        monkeypatch.setattr(ogm, "_load_processing_pool_assets", _boom)
    else:
        _pool(monkeypatch, ready=NOT_READY, processing=_processing(COTOPAXI))

    with _delivery(0):
        gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    layer = _recipe(job).speaker_background
    if case in ("ready", "other_row_processing"):
        assert layer is not None and layer.asset_id == f"visual-{COTOPAXI}"
    elif case == "lane_request_wins":
        assert layer is not None and layer.asset_id == f"visual-{OBLEA}"
    else:
        assert layer is None


def test_a_strategy_without_a_background_never_reads_the_pool_for_it(monkeypatch):
    """Row 18: no query, no event."""
    job = _job(monkeypatch, background=None)
    reads: list[str] = []
    monkeypatch.setattr(
        ogm, "_load_processing_pool_assets", lambda *a, **k: reads.append("read") or []
    )
    events = _events(monkeypatch)

    with _delivery(0):
        gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    assert reads == []
    assert not [name for name, _payload in events if name == "speaker_background_wait"]
