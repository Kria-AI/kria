"""Paid fal video jobs: poll, gone results, ledger crashes and poll cadence.

KRI-1818 rows 7, 10, 14, 16, 18 and 24.

Shared fixtures and helpers live in `_fal_video_jobs_harness.py`.
"""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.models import (
    PlanItemAsset,
)
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.ai_cost_control import (
    close_paid_call,
)
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    BOOT,
    GONE,
    WorkerCrash,
    _assert_ended,
    _assert_ready,
    _slow_file,
)

clip, no_real_network, own_database, world = (
    fal.clip,
    fal.no_real_network,
    fal.own_database,
    fal.world,
)

# Row 7


def test_late_and_duplicate_deliveries_change_nothing(world):
    op = world.submit()
    world.drain()
    _assert_ready(world, op)
    before = (world.fake.seen("status"), world.fake.seen("download"), len(world.objects))
    for attempt in (0, 3):
        jobs.poll_video_job(op.id, attempt=attempt, client=world.fake.client())
        jobs.admit_video_job(op.id)
    world.drain()
    assert (world.fake.seen("status"), world.fake.seen("download"), len(world.objects)) == before
    assets = world.db.scalars(
        select(PlanItemAsset).where(PlanItemAsset.plan_item_id == world.item.id)
    ).all()
    assert len(assets) == 1


def test_a_late_take_never_replaces_another_take(world):
    first = world.submit("take-1")
    second = world.submit("take-2", payload={**BOOT, "prompt": "Another angle."})
    world.queue.reverse()
    world.drain()
    one, two = _assert_ready(world, first), _assert_ready(world, second)
    assert one.asset_id != two.asset_id
    assert one.provider_request_id != two.provider_request_id
    assert len(world.fake.submits) == 2


# Row 10


@pytest.mark.parametrize("minutes", [1, 61, 10 * 60])
@pytest.mark.parametrize("link, answer, failure_code, estimated", GONE)
def test_one_gone_answer_never_ends_a_take(world, link, answer, failure_code, estimated, minutes):
    """However late the job finishes, fal may be wrong once."""
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.age(minutes)
    setattr(world.fake, link, answer)
    world.drain(limit=1)
    assert (world.op(op.id).state, world.ledger()) == ("queued", [("provider_started", None)])
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("link, answer, failure_code, estimated", GONE)
def test_gone_is_final_once_fal_has_said_so_for_as_long_as_it_keeps_a_file(
    world, link, answer, failure_code, estimated
):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain(limit=8)
    world.age(settings.fal_output_expiry_seconds // 60 - 1)
    world.drain(limit=1)
    assert world.op(op.id).state == "queued"
    world.age(2)
    world.drain(limit=1)
    _assert_ended(world, op, failure_code, estimated=estimated)


def test_what_a_late_poll_hears_counts_too(world):
    """In a slow queue every poll is a late one."""
    world.fake.download_status = 404
    world.fake.polls_before_complete = 0
    op = world.submit()
    assert world.poll(op, attempt=7) == "superseded"
    world.age(settings.fal_output_expiry_seconds // 60 + 1)
    assert world.poll(op, attempt=7) == "failed"
    _assert_ended(world, op, "result_expired", estimated=False)


def test_gone_answers_far_apart_do_not_add_up(world):
    """fal forgot the job for a moment, went on with it, forgot it again an hour later, and then
    its finished clip could not be read once."""
    world.fake.polls_before_complete = 2
    op = world.submit()
    for link, answer in (
        ("status_code", 404),
        ("status_code", 200),
        ("status_code", 404),
        ("status_code", 200),
        ("result_status", 404),
        ("download_status", 404),
    ):
        world.fake.result_status = 200
        setattr(world.fake, link, answer)
        world.drain(limit=1)
        assert world.op(op.id).state == "queued", link
        world.age(61)
    world.fake.download_status = 200
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("answer", [400, 422])
def test_a_finished_job_whose_result_is_an_error_has_failed(world, answer):
    """fal answers the same each time it is asked, and never says whether the try was billed."""
    world.fake.result_status = answer
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "provider_failed", estimated=True)
    assert world.fake.seen("result") == 1


@pytest.mark.parametrize(
    "fal, estimated",
    [
        ({"file_url": "https://evil.example/output.mp4"}, False),
        ({"file_url": "http://v3.fal.media/output.mp4"}, False),
        ({"file_url": "https://[v3.fal.media/output.mp4"}, False),
        ({"file_url": "https://v3.fal.media:port/output.mp4"}, False),
        ({"download_status": 307}, False),
        ({"result_body": b"<html>not found</html>"}, True),
        ({"result_body": b"[]"}, True),
    ],
)
def test_a_result_we_can_never_open_ends_the_take(world, fal, estimated):
    for name, value in fal.items():
        setattr(world.fake, name, value)
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "malformed_output", estimated=estimated)
    assert {request.url.host for request in world.fake.requests} <= {
        "queue.fal.run",
        "rest.fal.ai",
        "v3.fal.media",
    }


def test_numbers_no_database_can_hold_do_not_lose_the_clip(world):
    world.fake.result_body = (
        b'{"video": {"url": "https://v3.fal.media/files/x/output.mp4", "width": NaN, '
        b'"fps": "\\u0000"}, "duration": Infinity}'
    )
    op = world.submit()
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize(
    "link, answer, estimated",
    [
        ("polls_before_complete", 10**6, True),
        ("status_code", 401, True),
        ("result_status", 401, True),
        ("token_status", 401, False),
        ("download_status", 401, False),
    ],
)
def test_an_answer_that_never_comes_ends_the_take_after_a_day(world, link, answer, estimated):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain()
    world.reconcile(minutes=23 * 60)
    world.drain()
    assert world.op(op.id).state == "unknown" and world.ledger() == [("provider_started", None)]
    world.reconcile(minutes=2 * 60)
    world.drain()
    _assert_ended(world, op, "provider_outcome_unknown", estimated=estimated)
    assert world.reconcile() == []


@pytest.mark.parametrize("link", ["result_status", "token_status", "download_status"])
@pytest.mark.parametrize("answer", [401, 429, 500])
def test_an_answer_that_says_nothing_about_the_job_is_asked_again(world, link, answer):
    setattr(world.fake, link, answer)
    op = world.submit()
    world.drain(limit=6)
    assert world.op(op.id).state == "queued"
    assert world.reservation(world.op(op.id))["status"] == "provider_started"
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


def test_a_file_that_takes_too_long_is_left_to_the_next_sweep(world, monkeypatch):
    """Its poll held one of the two slots that also answer chat."""
    _slow_file(world, monkeypatch)
    op = world.submit()
    world.drain()
    assert world.fake.seen("download") == 1
    assert (world.op(op.id).state, world.ledger()) == ("queued", [("provider_started", None)])
    world.fake.on_answer.clear()
    monkeypatch.setattr(fal_transport, "DOWNLOAD_DEADLINE_S", 45.0)
    assert world.reconcile() == ["poll"]
    world.drain()
    _assert_ready(world, op)


def test_a_file_that_always_takes_too_long_is_given_up_after_a_few_tries(world, monkeypatch):
    _slow_file(world, monkeypatch)
    op = world.submit()
    world.drain(limit=30)
    for _ in range(30):  # the sweep runs every 5 minutes
        world.reconcile(minutes=5)
        world.drain(limit=30)
    _assert_ended(world, op, "result_expired", estimated=False)
    assert world.fake.seen("download") < 15


# Row 14


@pytest.mark.parametrize(
    "error_type, ledger, actual",
    [
        ("runner_server_error", "released", None),
        ("runner_disconnected", "released", None),
        ("bad_request", "settled", Decimal("0.42")),
        ("a_type_fal_adds_later", "settled", Decimal("0.42")),
    ],
)
def test_a_failed_job_is_free_only_when_fal_says_so(world, error_type, ledger, actual):
    world.fake.fail_with = error_type
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")
    assert (world.reservation(op)["status"], op.actual_usd) == (ledger, actual)
    assert world.fake.seen("download") == 0


# Row 16


@pytest.mark.parametrize(
    "fail_with, state, ledger",
    [(None, "ready", "settled"), ("runner_server_error", "failed", "released")],
)
def test_the_charge_and_the_row_commit_together(world, monkeypatch, fail_with, state, ledger):
    """A crash between them leaves neither, and the next poll writes both."""

    def crash(*args, **kwargs):
        raise WorkerCrash

    world.fake.fail_with = fail_with
    op = world.submit()
    world.drain(limit=2)
    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "transition", crash)
        world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == ("queued", None)
    assert world.reservation(op)["status"] == "provider_started"
    world.reconcile()
    world.drain()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == (state, ledger)


@pytest.mark.parametrize("cost", [Decimal("1"), None])
def test_a_closed_call_keeps_its_first_booking(world, cost):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    key = world.reservation(op)["idempotency_key"]
    assert close_paid_call(world.db, key, cost_usd=cost) == op.actual_usd
    assert world.reservation(op)["status"] == "settled"


def test_the_row_and_the_ledger_turn_unknown_together(world, monkeypatch):
    """The ledger write fails in the submitter and again in reconcile."""

    def broken(*args, **kwargs):
        raise OperationalError("UPDATE", {}, Exception("connection lost"))

    monkeypatch.setattr(jobs, "_WRITE_PAUSES_S", (0, 0), raising=False)
    world.fake.submit_behaviour = "http_503"
    with monkeypatch.context() as offline:
        offline.setattr(jobs, "hold_paid_call", broken, raising=False)
        with pytest.raises(OperationalError):
            world.submit()
        op = world.only_operation()
        assert (op.state, world.ledger()) == ("submitting", [("provider_started", None)])
        with pytest.raises(OperationalError):
            world.reconcile()
        world.db.rollback()
        op = world.op(op.id)
        assert (op.state, world.ledger()) == ("submitting", [("provider_started", None)])
    world.reconcile()
    assert (world.op(op.id).state, world.ledger()) == ("unknown", [("unknown", None)])
    assert len(world.fake.submits) == 1


def test_a_crash_after_fal_removed_the_job_leaves_row_and_ledger_agreeing(world, monkeypatch):
    def crash(*args, **kwargs):
        raise WorkerCrash

    op = world.submit()
    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "transition", crash)
        world.cancel(op)
    world.db.rollback()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == ("queued", "provider_started")


def test_two_polls_at_once_settle_and_keep_one_result(world):
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.queue.clear()
    together = threading.Barrier(2)
    world.fake.on_answer["download"] = lambda: together.wait(timeout=20)
    outcomes = []
    polls = [threading.Thread(target=lambda: outcomes.append(world.poll(op))) for _ in range(2)]
    for poll in polls:
        poll.start()
    for poll in polls:
        poll.join()
    assert sorted(outcomes) == ["complete", "skipped"]
    assert [kind for kind, *_ in world.queue] == ["admit"]
    world.drain()
    _assert_ready(world, op)


def test_a_late_poll_never_fails_a_take_whose_bytes_are_kept(world):
    world.fake.polls_before_complete = 0
    op = world.submit()

    def another_poll_finishes():
        world.fake.on_answer.clear()
        world.fake.result_status = 200
        assert world.poll(op) == "complete"

    world.fake.result_status = 422
    world.fake.on_answer["result"] = another_poll_finishes
    assert world.poll(op) == "skipped"
    world.drain()
    _assert_ready(world, op)


# Row 18


def test_a_slow_job_goes_unknown_and_reconcile_still_finishes_it(world):
    world.fake.polls_before_complete = 10_000
    op = world.submit()
    world.drain(limit=200)
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert op.provider_request_id and world.reservation(op)["status"] == "provider_started"
    world.fake.polls_before_complete = 0
    world.reconcile()
    world.drain()
    _assert_ready(world, op)


# Row 24


def test_a_healthy_job_is_asked_about_often_enough(world):
    """15 s from fal finishing to `ready`: at most 5 s until we look, 10 s for our own work."""
    world.fake.polls_before_complete = 10**6
    world.submit()
    world.drain()
    assert sum(world.countdowns) >= 12 * 60 and max(world.countdowns) <= 5


@pytest.mark.parametrize("link", ["status_code", "result_status", "download_status"])
def test_an_error_does_not_slow_the_next_ask_past_the_limit(world, link):
    setattr(world.fake, link, 503)
    world.submit()
    world.drain(limit=40)
    assert 5 < max(world.countdowns) <= 8


def test_late_poll_messages_leave_one_chain(world):
    """The sweep takes a message that waited too long for a lost one, and sends another."""
    world.fake.polls_before_complete = 10**6
    op = world.submit()
    for _ in range(3):
        world.reconcile()
    assert len(world.queue) == 4
    world.drain(limit=20)
    assert len(world.queue) == 1
    world.fake.polls_before_complete = 0
    world.drain()
    _assert_ready(world, op)


def test_a_poll_that_always_comes_late_still_finishes_the_job(world):
    """Each message arrives after the sweep has sent the next one."""
    op = world.submit()
    for _ in range(world.fake.polls_before_complete + 1):
        world.reconcile()
        world.queue.sort(key=lambda entry: entry[2])
        world.drain(limit=1)
    assert world.op(op.id).state == "provider_complete"


def test_a_message_delivered_twice_stays_one_chain(world):
    world.fake.polls_before_complete = 10**6
    world.submit()
    world.queue.append(world.queue[0])
    world.drain(limit=10)
    assert len(world.queue) == 1
