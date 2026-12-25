"""The scene tasks' retry budget (KRI-1743).

Every scene task derives its ids from the thread or the turn and finds what an earlier run wrote,
so a database error is retried (``tests/kria/test_scene_chat_postgres.py`` S19, S20, S25,
``test_scene_planned_postgres.py`` P22 and ``test_scene_set_render_ready_postgres.py`` O5 run that
on Postgres). A retry keeps the message's expiry and each run is bounded by the broker's
``visibility_timeout`` (the 2026-06-01 incident in ``test_task_time_limits.py``), so the runs and
their backoff must end inside both.
"""

from __future__ import annotations

import pytest

from app.tasks import scene_sets
from app.worker import celery_app

RETRYING = (
    "tasks.open_server_scene_set",
    "tasks.open_planned_scene_set",
    "tasks.run_chat_scene_actions",
    "tasks.run_chat_cutaway_actions",
)


@pytest.mark.parametrize("name", RETRYING)
def test_the_retry_budget_ends_inside_the_message_and_the_visibility_timeout(name):  # noqa: ANN001
    task = celery_app.tasks[name]
    budget = (task.max_retries + 1) * task.time_limit + task.max_retries * task.retry_backoff_max
    visibility = celery_app.conf.broker_transport_options["visibility_timeout"]
    assert task.max_retries >= 1
    assert budget < scene_sets.ENQUEUE_EXPIRES_S < visibility


def test_the_sweep_runs_on_the_maintenance_queue_inside_the_visibility_timeout():
    task = celery_app.tasks["tasks.redrive_chat_scene_actions"]
    route = celery_app.amqp.router.route({}, task.name, args=(), kwargs={})["queue"].name
    entry = next(e for e in celery_app.conf.beat_schedule.values() if e["task"] == task.name)
    assert route == "maintenance"
    assert task.time_limit < entry["schedule"]


def test_the_cutaway_sweep_runs_on_the_maintenance_queue_inside_the_visibility_timeout():
    task = celery_app.tasks["tasks.redrive_chat_cutaway_actions"]
    route = celery_app.amqp.router.route({}, task.name, args=(), kwargs={})["queue"].name
    entry = next(e for e in celery_app.conf.beat_schedule.values() if e["task"] == task.name)
    assert route == "maintenance"
    assert task.time_limit < entry["schedule"]
