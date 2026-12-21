"""KRI-1810: the 30-day sweep of phone stage events runs daily, on `light`, and always ends.

A Beat task missing from MAINTENANCE_TASK_NAMES lands on the render worker's queue (a stopped
machine), and one without a time limit can hold the two-slot `light` machine.
"""

from __future__ import annotations

from tests.tasks.test_task_time_limits import (
    _extract_celery_task_decorator,
    _extract_limit_kwarg,
    _extract_visibility_timeout,
    _read_source,
)

TASK = "tasks.prune_client_stage_events"


def test_the_sweep_is_bounded_and_ends_before_the_broker_redelivers_it() -> None:
    decorator = _extract_celery_task_decorator(
        _read_source("app/tasks/client_stage_events.py"), TASK
    )
    soft = _extract_limit_kwarg(decorator, "soft_time_limit")
    hard = _extract_limit_kwarg(decorator, "time_limit")

    assert (soft, hard) == (240, 300)
    assert soft < hard < _extract_visibility_timeout(_read_source("app/worker.py"))


def test_the_sweep_runs_daily_on_the_maintenance_queue() -> None:
    from celery.schedules import crontab

    from app.worker import MAINTENANCE_TASK_NAMES, celery_app

    assert TASK in MAINTENANCE_TASK_NAMES
    [entry] = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == TASK]
    assert isinstance(entry["schedule"], crontab)
    route = celery_app.amqp.router.route(entry.get("options") or {}, TASK)
    assert route["queue"].name == "maintenance"
