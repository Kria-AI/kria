"""Paid fal video jobs: cancellation and lock order around cancel.

KRI-1818 row 6.

Shared fixtures and helpers live in `_fal_video_jobs_harness.py`.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import (
    func,
    select,
    text,
)

from app.database import (
    sync_engine,
    sync_session,
)
from app.models import (
    GeneratedMediaOperation,
    PlanItem,
    User,
)
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.generated_media import (
    reconcile_generated_media,
)
from app.services.job_storage_paths import project_media_reference_lock_key
from app.tasks.fal_video_jobs import poll_fal_video_job
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    CANCEL_ANSWERS,
    SWEPT,
    WorkerCrash,
    _account_deletion,
    _add_swept_row,
    _assert_cancels_ended_as_fal_did,
    _assert_ready,
    _fails_once,
    _over_http,
    _route_that_stops_halfway,
    _tap_cancel,
    _wait_until_blocked,
)

clip, no_real_network, own_database, world = (
    fal.clip,
    fal.no_real_network,
    fal.own_database,
    fal.world,
)

# Row 6


@pytest.mark.parametrize("poll_between", [False, True])
@pytest.mark.parametrize("second", CANCEL_ANSWERS)
@pytest.mark.parametrize("first", CANCEL_ANSWERS)
def test_two_cancels_end_as_fal_did(world, first, second, poll_between):
    op = world.submit()
    _tap_cancel(world, op, first)
    if poll_between:
        world.poll(op)
    _tap_cancel(world, op, second)
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [first, second])


@pytest.mark.parametrize("answer", [200, 202, 400, 404, 503, "lost"])
def test_while_fal_is_asked_to_cancel_nothing_else_decides(world, answer):
    """No second ask, and no poll closes the job: fal may be about to say that it was free."""
    op = world.submit()
    meanwhile = []

    def others_try():
        world.fake.on_answer.clear()
        with pytest.raises(jobs.VideoJobRefused) as refused:
            world.cancel(op)
        meanwhile.extend([refused.value.code, world.poll(op), world.ledger()])

    world.fake.on_answer["cancel"] = others_try
    _tap_cancel(world, op, answer)
    assert meanwhile == ["cancel_pending", "waiting", [("provider_started", None)]]
    assert world.fake.seen("cancel") == 1
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [answer])


def test_a_result_that_arrives_during_a_cancel_is_kept(world):
    world.fake.polls_before_complete = 0
    op = world.submit()
    world.fake.on_answer["cancel"] = lambda: world.poll(op)
    _tap_cancel(world, op, 400)
    world.drain()
    _assert_ready(world, op)


def test_a_dead_cancel_holds_the_job_only_for_its_lease(world, monkeypatch):
    monkeypatch.setattr(jobs, "CANCEL_LEASE", timedelta(seconds=1), raising=False)
    op = world.submit()

    def crash():
        raise WorkerCrash

    world.fake.on_answer["cancel"] = crash
    with pytest.raises(WorkerCrash):
        world.cancel(op)
    world.fake.on_answer.clear()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "cancel_pending"
    assert (world.poll(op), world.ledger()) == ("waiting", [("provider_started", None)])
    time.sleep(1)
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, ["crash"])


@pytest.mark.parametrize(
    "poll_finds, state, charge, estimated",
    [
        ({"status_code": 404}, "cancelled", "0.42", True),
        ({"fail_with": "client_cancelled"}, "cancelled", "0.42", True),
        ({"fail_with": "runner_server_error"}, "cancelled", None, False),
        ({}, "provider_complete", "0.42", False),
        ({"file_url": "https://evil.example/output.mp4"}, "failed", "0.42", False),
        ("a newer notice", "failed", "0.42", True),
        ("a day without an answer", "failed", "0.42", True),
    ],
)
def test_removed_changes_nothing_once_the_job_is_closed(
    world, monkeypatch, poll_finds, state, charge, estimated
):
    """The lease ran out, and a poll closed the job before fal's answer was written."""
    monkeypatch.setattr(jobs, "CANCEL_LEASE", timedelta(0))
    op, closed = world.submit(), []

    def a_poll_closes_the_job():
        world.fake.removed.clear()  # the poll asked just before fal removed it
        if poll_finds == "a newer notice":
            world.set_consent("older")
        elif poll_finds == "a day without an answer":
            world.age(25 * 60)
        else:
            world.fake.polls_before_complete = 0
            for name, value in poll_finds.items():
                setattr(world.fake, name, value)
        world.poll(op)
        closed.append((world.op(op.id).state, world.ledger()))

    world.fake.on_answer["cancel"] = a_poll_closes_the_job
    world.cancel(op)
    op = world.op(op.id)
    assert closed == [(op.state, world.ledger())] and op.state == state
    assert op.actual_usd == (charge and Decimal(charge))
    assert op.request_metadata["actual_is_estimate"] is estimated


def test_a_cancel_keeps_no_connection_while_fal_is_asked(world):
    op = world.submit()
    world.db.commit()
    before, during = sync_engine.pool.checkedout(), []
    world.fake.on_answer["cancel"] = lambda: during.append(sync_engine.pool.checkedout())
    assert world.cancel(op).state == "cancelled"
    assert during == [before]


def test_a_cancel_answer_that_never_ends_is_given_up(world, monkeypatch):
    """httpx limits each read, so an answer sent a byte at a time has no limit of its own."""
    monkeypatch.setattr(fal_transport, "ANSWER_DEADLINE_S", 0.3, raising=False)
    op = world.submit()
    gave_up = threading.Event()
    world.fake.on_answer["cancel"] = lambda: gave_up.wait(timeout=5)
    started = time.monotonic()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    took = time.monotonic() - started
    gave_up.set()
    assert refused.value.code == "cancel_unavailable" and took < 3


def test_an_answer_can_be_written_before_the_lease_runs_out():
    retries = sum(jobs._WRITE_PAUSES_S)
    assert fal_transport.ANSWER_DEADLINE_S + 2 * retries < jobs.CANCEL_LEASE.total_seconds()


def test_one_poll_ends_before_its_task_is_stopped():
    """A stopped task sends no next poll. One poll asks for the status, the result, a token and the
    file, and `test_an_answer_that_never_ends_is_cut_off` proves the limit of each."""
    calls = 3 * fal_transport.ANSWER_DEADLINE_S + fal_transport.DOWNLOAD_DEADLINE_S
    assert calls < poll_fal_video_job.soft_time_limit


def test_a_database_error_after_fal_removes_the_job_keeps_the_answer(world, monkeypatch):
    broken = _fails_once(monkeypatch, "cancelled")
    op = world.submit()
    assert world.cancel(op).state == "cancelled"
    assert broken and world.ledger() == [("released", None)]


def test_a_refused_tap_leaves_no_ask(world):
    """Two taps at one moment. fal answers the one it heard that the job had already finished."""
    world.fake.cancel_status = 400
    world.fake.fail_with = "bad_request"
    op = world.submit()
    outcomes, asked, answer = [], threading.Event(), threading.Event()

    def hold_the_answer():
        asked.set()
        answer.wait(timeout=20)

    def tap(**options):
        try:
            outcomes.append(world.cancel(op, **options).state)
        except jobs.VideoJobRefused as refused:
            outcomes.append(refused.code)
            answer.set()

    other = threading.Thread(target=tap)

    def other_tap_runs():
        other.start()
        while other.is_alive() and not asked.is_set():
            time.sleep(0.01)

    world.fake.on_answer["cancel"] = hold_the_answer
    tap(once_written=other_tap_runs)
    other.join()
    assert sorted(outcomes) == ["cancel_pending", "queued"] and world.fake.seen("cancel") == 1
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")


def test_a_poll_already_under_way_never_charges_a_job_fal_removed(world):
    """The poll read the row before the cancel was written down, and answers before fal does."""
    op = world.submit()
    answered = threading.Event()
    cancel = threading.Thread(target=world.cancel, args=(op,))

    def cancel_starts():
        world.fake.on_answer = {"cancel": lambda: answered.wait(timeout=20)}
        cancel.start()
        while not world.fake.seen("cancel"):
            time.sleep(0.01)

    world.fake.status_code = 404
    world.fake.on_answer["status"] = cancel_starts
    assert world.poll(op) == "waiting"
    answered.set()
    cancel.join()
    world.drain(polls_only=True)
    _assert_cancels_ended_as_fal_did(world, op, [200])


@pytest.mark.parametrize("deleted", ["post", "account"])
@pytest.mark.parametrize("answer, ledger", [(200, "released"), (202, "provider_started")])
def test_a_deletion_never_waits_for_a_cancel(world, monkeypatch, deleted, answer, ledger):
    op = world.submit()
    delete_account, _ = _account_deletion(world, monkeypatch)
    path = f"/plan-items/{world.item.id}"
    done = []

    def delete_meanwhile():
        world.fake.on_answer.clear()
        response = delete_account() if deleted == "account" else _over_http(world, "DELETE", path)
        done.append((response.status_code, world.only_operation()))

    world.fake.on_answer["cancel"] = delete_meanwhile
    world.fake.cancel_answers = [answer]
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "operation_removed"
    assert done == [(204, None)] and world.ledger() == [(ledger, None)]


def test_a_poll_never_charges_for_a_deleted_job_a_cancel_is_removing(world):
    """The poll read the row just before it was deleted, and fal no longer knows the job."""
    op = world.submit()

    def poll_meanwhile():
        world.fake.status_code = 404
        world.fake.on_answer = {"status": lambda: world.delete_row("plan_items", world.item.id)}
        assert world.poll(op) == "skipped"

    world.fake.on_answer["cancel"] = poll_meanwhile
    with pytest.raises(jobs.VideoJobRefused):
        world.cancel(op)
    assert world.only_operation() is None and world.ledger() == [("released", None)]


@pytest.mark.parametrize("writer", ["cancel", "poll"])
def test_an_account_deletion_never_deadlocks_with_an_answer_being_written(
    world, monkeypatch, writer
):
    """The writer holds its take and wants the take's cost. The users cascade wants the reverse."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    op = world.submit()
    world.fake.polls_before_complete = 0
    world.fake.fail_with = "runner_server_error"
    book, answers = jobs._book, []
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))

    def she_deletes_first(*args, **kwargs):
        if deletion.ident is None:
            deletion.start()
            _wait_until_blocked()
        return book(*args, **kwargs)

    monkeypatch.setattr(jobs, "_book", she_deletes_first)
    if writer == "poll":
        assert world.poll(op) == "failed"
    else:
        _tap_cancel(world, op, 200)
    deletion.join()
    assert answers == [204] and world.ledger() == [("released", None)]


def test_an_account_deletion_never_deadlocks_with_a_clip_being_stored(world, monkeypatch):
    """A new Visual needs the creator's media lock, which the deletion takes before the post."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    op = world.submit()
    world.drain(polls_only=True)
    add_visual, answers = jobs.add_scene_visual, []
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))

    def she_deletes_first(*args, **kwargs):
        deletion.start()
        deletion.join(timeout=1)  # it waits for the post or for the media lock
        assert deletion.is_alive()
        return add_visual(*args, **kwargs)

    monkeypatch.setattr(jobs, "add_scene_visual", she_deletes_first)
    assert jobs.admit_video_job(op.id) == "ready"
    deletion.join()
    assert answers == [204]


@pytest.mark.parametrize(
    "route, answer, stored",
    [("message", 200, "ready"), ("editor", 404, "ready"), ("deletion", 204, "superseded")],
)
def test_storing_a_clip_never_deadlocks_with_another_request(
    world, monkeypatch, route, answer, stored
):
    """They take the creator, her media lock and the post in three different orders."""
    op = world.submit()
    world.drain(polls_only=True)
    world.db.commit()
    lock, store_locks = jobs._lock_for_a_visual, threading.Event()

    def lock_for_a_visual(*args):
        store_locks.set()
        return lock(*args)

    def until_the_store_has_tried():  # it encodes the clip first, for seconds on a slow runner
        assert store_locks.wait(timeout=20)
        time.sleep(1.5)

    monkeypatch.setattr(jobs, "_lock_for_a_visual", lock_for_a_visual)

    with _route_that_stops_halfway(world, route, until_the_store_has_tried) as answers:
        assert jobs.admit_video_job(op.id) == stored
    assert answers == [answer]


@pytest.mark.parametrize("taken", ["the creator", "the post", "her media lock"])
def test_a_clip_waits_for_none_of_its_locks(world, monkeypatch, taken):
    monkeypatch.setattr(jobs, "_LOCK_WAIT_S", 0.3)
    op = world.submit()
    world.drain(polls_only=True)
    lock = {
        "the creator": select(User.id).where(User.id == world.user_id).with_for_update(),
        "the post": select(PlanItem.id).where(PlanItem.id == op.plan_item_id).with_for_update(),
        "her media lock": select(
            func.pg_advisory_xact_lock(project_media_reference_lock_key(world.user_id))
        ),
    }[taken]
    world.db.commit()
    with sync_engine.connect() as another_request:
        another_request.execute(lock)
        # Only a store that waits lives to see this. It is long because the encode comes first.
        ends = threading.Timer(20, another_request.rollback)
        ends.start()
        assert jobs.admit_video_job(op.id) == "storage_failed"
        ends.cancel()
    assert world.objects == {}
    assert jobs.admit_video_job(op.id) == "ready"


@pytest.mark.parametrize("kind", SWEPT)
def test_a_sweep_never_deadlocks_with_an_account_deletion(world, monkeypatch, kind):
    """The deletion locks the creator's operations by id, and these are stored the other way."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    ids = sorted((uuid.uuid4() for _ in range(2)), reverse=True)
    for operation_id in ids:
        _add_swept_row(world, kind, operation_id)
    answers, swept = [], []
    world.db.commit()

    def sweep():
        with sync_session() as db:
            reconcile_generated_media(db)
            swept.append(True)

    sweeping = threading.Thread(target=sweep)
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))
    with sync_session() as holder:
        holder.get_one(GeneratedMediaOperation, ids[0], with_for_update=True)
        sweeping.start()
        _wait_until_blocked(or_ended=sweeping)
        deletion.start()
        _wait_until_blocked(1 + sweeping.is_alive())
    sweeping.join()
    deletion.join()
    assert (answers, swept) == ([204], [True])


@pytest.mark.parametrize("kind", SWEPT)
def test_a_sweep_takes_a_locked_row_the_next_time(world, kind):
    row_id = _add_swept_row(world, kind)
    _, waiting, ended = SWEPT[kind]
    world.db.commit()
    states = []
    with sync_session() as holder:
        holder.get_one(GeneratedMediaOperation, row_id, with_for_update=True)
        for _ in range(2):
            with sync_session() as db:
                db.execute(text("SET LOCAL lock_timeout = '2s'"))
                reconcile_generated_media(db)
            states.append(world.op(row_id).state)
            holder.rollback()
    assert states == [waiting, ended]


def test_a_slow_job_can_still_be_cancelled(world):
    world.fake.polls_before_complete = 10_000
    op = world.submit()
    world.drain()
    assert world.op(op.id).state == "unknown"
    assert world.cancel(op).state == "cancelled" and world.ledger() == [("released", None)]


def test_a_job_whose_request_id_was_lost_cannot_be_cancelled(world):
    world.fake.submit_behaviour = "drop_response"
    op = world.submit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert (refused.value.code, world.fake.seen("cancel")) == ("not_cancellable", 0)


@pytest.mark.parametrize("state", sorted(set(jobs.TRANSITIONS) - {"queued", "unknown"}))
def test_cancel_is_refused_in_every_other_state(world, state):
    op = world.submit()
    world.db.execute(
        text("UPDATE generated_media_operations SET state = :state WHERE id = :id"),
        {"state": state, "id": op.id},
    )
    world.db.commit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.cancel(op)
    assert refused.value.code == "not_cancellable"
    assert world.fake.seen("cancel") == 0
    assert world.op(op.id).state == state and world.ledger() == [("provider_started", None)]
    world.op(op.id).state = "queued"
    world.db.commit()


@pytest.mark.parametrize(
    "answers, state",
    [
        ([202, 400], "cancelled"),
        ([503, 404], "cancelled"),
        ([404, 400], "failed"),
    ],
)
def test_a_later_answer_never_hides_that_a_cancel_may_have_worked(world, answers, state):
    op = world.submit()
    for answer in answers:
        _tap_cancel(world, op, answer)
    world.fake.fail_with = "client_cancelled"
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.actual_usd) == (state, Decimal("0.42"))


@pytest.mark.parametrize("link", ["result_status", "download_status"])
def test_a_clip_made_despite_a_cancel_is_not_lost_to_an_early_404(world, link):
    """The cancel explains why fal forgot a job, not why a finished clip cannot be read yet."""
    op = world.submit()
    _tap_cancel(world, op, 202)
    setattr(world.fake, link, 404)
    world.drain(limit=8)
    assert world.op(op.id).state == "queued"
    setattr(world.fake, link, 200)
    world.drain()
    _assert_ready(world, op)


def test_a_job_that_failed_before_the_cancel_is_not_called_cancelled(world):
    world.fake.cancel_status = 400
    world.fake.fail_with = "bad_request"
    op = world.submit()
    world.cancel(op)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")
