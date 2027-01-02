"""Paid fal video jobs: submit, crash recovery, budget, pricing and consent.

KRI-1818 rows 1-5, 8-9 and 13.

Shared fixtures and helpers live in `_fal_video_jobs_harness.py`.
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import (
    event,
    select,
    text,
)
from sqlalchemy.orm import Session

from app.agents._runtime import (
    AiCostControlPolicyError,
    ProviderOutcomeUnknownError,
    RunContext,
)
from app.config import (
    Settings,
    settings,
)
from app.database import (
    engine,
    sync_engine,
    sync_session,
)
from app.models import (
    CreatorEditorialTasteExample,
    FalRequestDeletion,
    GeneratedMediaOperation,
    User,
)
from app.services import fal_video_jobs as jobs
from app.services.ai_cost_control import (
    PaidCallRequest,
    mark_paid_call_started,
    reservation_for_key,
    reserve_paid_call,
)
from app.services.visual_pool_capacity import VisualsFull
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    BOOT,
    MODEL,
    WorkerCrash,
    _account_deletion,
    _assert_ready,
    _fails_once,
    _fill_visuals,
    _other_angle,
    _route_that_stops_halfway,
    _wait_until_blocked,
)

clip, no_real_network, own_database, world = (
    fal.clip,
    fal.no_real_network,
    fal.own_database,
    fal.world,
)

# Row 1


def test_one_take_submits_once_and_a_second_tap_finds_it(world):
    first = world.submit()
    assert first.state == "queued" and first.provider_request_id == world.fake.request_ids[0]
    again = world.submit()
    assert again.id == first.id
    world.drain()
    op = _assert_ready(world, first)
    assert world.submit().id == op.id
    assert len(world.fake.submits) == 1
    assert world.fake.submits[0] == {"model": MODEL, "payload": BOOT}


def test_two_taps_at_the_same_time_submit_once(world, monkeypatch):
    results, errors = [], []
    has_room = jobs.has_room_sync

    def slowly(db, item_id):
        time.sleep(0.4)  # between the lookup and the insert, where unlocked taps would race
        return has_room(db, item_id)

    monkeypatch.setattr(jobs, "has_room_sync", slowly)

    def tap():
        try:
            with Session(sync_engine, expire_on_commit=False) as db:
                results.append(world.submit(db=db).id)
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=tap) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(set(results)) == 1
    assert len(world.fake.submits) == 1


def test_one_take_key_never_covers_two_requests(world):
    world.submit()
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit(payload={**BOOT, "prompt": "A different shot."})
    assert refused.value.code == "take_conflict"
    assert len(world.fake.submits) == 1


# Rows 2 and 3


def test_a_worker_lost_after_submit_is_finished_by_reconcile(world, monkeypatch):
    published = jobs.enqueue_poll
    monkeypatch.setattr(jobs, "enqueue_poll", lambda *a, **k: None)
    op = world.submit()
    monkeypatch.setattr(jobs, "enqueue_poll", published)
    assert world.queue == []
    assert world.reconcile() == ["poll"]
    world.drain()
    _assert_ready(world, op)
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize(
    "crash_in, state, left",
    [
        ("reserve_paid_call", "pending", []),
        ("transition", "pending", [("released", None)]),
        ("mark_paid_call_started", "submitting", [("released", None)]),
    ],
)
def test_a_crash_before_the_submit_never_reached_fal(world, monkeypatch, crash_in, state, left):

    def crash(*args, **kwargs):
        raise WorkerCrash

    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, crash_in, crash)
        world.submit()
    op = world.only_operation()
    assert op.state == state
    world.reconcile()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert world.fake.submits == [] and world.ledger() == left


@pytest.mark.parametrize("stalls_in", ["reserve_paid_call", "mark_paid_call_started"])
def test_a_submitter_that_wakes_up_after_reconcile_never_reaches_fal(world, monkeypatch, stalls_in):
    real = getattr(jobs, stalls_in)

    def slowly(argument):
        world.reconcile()
        return real(argument)

    monkeypatch.setattr(jobs, stalls_in, slowly)
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert world.fake.requests == [] and world.ledger() == [("released", None)]


def test_a_post_deleted_before_the_submit_spends_nothing(world, monkeypatch):
    def deleted_meanwhile(request):
        world.delete_row("plan_items", world.item.id)
        return reserve_paid_call(request)

    monkeypatch.setattr(jobs, "reserve_paid_call", deleted_meanwhile)
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    assert refused.value.code == "operation_removed"
    assert world.fake.requests == [] and world.ledger() == [("released", None)]


def test_reconcile_never_releases_a_call_that_is_just_starting(world, monkeypatch):
    """The stalled submitter asks to start between reconcile's look and its commit."""

    def crash(*args):
        raise WorkerCrash

    with monkeypatch.context() as broken, pytest.raises(WorkerCrash):
        broken.setattr(jobs, "mark_paid_call_started", crash)
        world.submit()
    receipt, _ = reservation_for_key(jobs._ledger_key(world.only_operation().id))
    move, started = jobs.transition, []

    def start():
        try:
            mark_paid_call_started(receipt)
            started.append(True)
        except ProviderOutcomeUnknownError:
            started.append(False)

    submitter = threading.Thread(target=start)

    def slowly(operation, to, **kwargs):
        submitter.start()
        time.sleep(0.4)
        move(operation, to, **kwargs)

    monkeypatch.setattr(jobs, "transition", slowly)
    world.reconcile()
    submitter.join()
    assert started == [False] and world.ledger() == [("released", None)]


def test_a_crash_while_fal_holds_the_request_is_unknown_and_never_resent(world):
    def crash():
        raise WorkerCrash

    world.fake.on_answer["submit"] = crash
    with pytest.raises(WorkerCrash):
        world.submit()
    op = world.only_operation()
    assert op.state == "submitting"
    world.reconcile()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert world.reservation(op)["status"] == "unknown"
    world.reconcile(minutes=60)
    assert world.submit().id == op.id and world.op(op.id).state == "unknown"
    assert len(world.fake.submits) == 1


def test_a_database_error_after_fal_accepts_keeps_the_request_id(world, monkeypatch):
    broken = _fails_once(monkeypatch, "queued")
    op = world.submit()
    assert broken and (op.state, op.provider_request_id) == ("queued", world.fake.request_ids[0])
    world.drain()
    _assert_ready(world, op)


def test_a_submit_never_deadlocks_with_an_account_deletion(world, monkeypatch):
    """The deletion holds the post and is about to delete the user. The new row needs both."""
    delete_account, _ = _account_deletion(world, monkeypatch)
    answers, deleting = [], threading.Event()

    def before_the_user_goes(_connection, _cursor, statement, *_rest):
        if statement.startswith("DELETE FROM users"):
            deleting.set()
            _wait_until_blocked()

    event.listen(engine.sync_engine, "before_cursor_execute", before_the_user_goes)
    deletion = threading.Thread(target=lambda: answers.append(delete_account().status_code))
    try:
        deletion.start()
        assert deleting.wait(timeout=20)
        with pytest.raises(ValueError, match="Plan item not found"):
            world.submit()
        world.db.rollback()
        deletion.join()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_the_user_goes)
    assert answers == [204]
    assert world.fake.submits == [] and world.ledger() == []


def test_a_submit_never_deadlocks_with_a_writer_that_holds_the_creator(world):
    """Saving a taste profile locks the creator and then adds rows that name the post."""
    holding, saved = threading.Event(), []

    def save_taste():
        with sync_session() as db:
            db.get_one(User, world.user_id, with_for_update=True)
            holding.set()
            _wait_until_blocked()
            db.add(
                CreatorEditorialTasteExample(
                    user_id=world.user_id,
                    plan_item_id=item_id,
                    source_sha256="0" * 64,
                    content={},
                )
            )
            db.commit()
            saved.append(True)

    item_id = world.item.id
    world.db.commit()
    writer = threading.Thread(target=save_taste)
    writer.start()
    assert holding.wait(timeout=20)
    try:
        op = world.submit()
    finally:
        writer.join()
    assert (op.state, saved, len(world.fake.submits)) == ("queued", [True], 1)


@pytest.mark.parametrize("route, answer", [("message", 200), ("editor", 404)])
def test_a_submit_never_deadlocks_with_a_chat_route(world, route, answer):
    """Both routes lock the creator and then the post. The editor finds no video in it."""
    with _route_that_stops_halfway(world, route, _wait_until_blocked) as answers:
        op = world.submit()
    assert (answers, op.state, len(world.fake.submits)) == ([answer], "queued", 1)


def test_a_submit_slower_than_reconcile_is_still_free_when_fal_failed(world):
    world.fake.on_answer["submit"] = world.reconcile
    op = world.submit()
    assert op.state == "queued"
    world.fake.fail_with = "runner_server_error"
    world.drain()
    op = world.op(op.id)
    assert (op.state, world.reservation(op)["status"]) == ("failed", "released")


# Row 4


@pytest.mark.parametrize(
    "behaviour",
    [
        *("drop_response", "garbled", "foreign_url"),
        *("http_307", "http_408", "http_409", "http_499", "http_503"),
    ],
)
def test_a_lost_submit_response_is_unknown_and_never_resent(world, behaviour):
    world.fake.submit_behaviour = behaviour
    op = world.submit()
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert world.reservation(op)["status"] == "unknown"
    assert world.submit().id == op.id
    world.reconcile(minutes=60)
    world.drain()
    assert world.op(op.id).state == "unknown"
    assert len(world.fake.submits) == 1


# Row 5


@pytest.mark.parametrize(
    "behaviour",
    ["http_400", "http_401", "http_403", "http_404", "http_422", "http_429", "unreachable"],
)
def test_a_refused_submit_releases_the_reservation(world, behaviour):
    world.fake.submit_behaviour = behaviour
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "provider_rejected")
    assert world.reservation(op)["status"] == "released"


@pytest.mark.parametrize(
    "behaviour, state, ledger",
    [("http_422", "failed", "released"), ("http_503", "unknown", "unknown")],
)
def test_an_answer_after_reconcile_gave_up_still_counts(world, behaviour, state, ledger):
    world.fake.submit_behaviour = behaviour
    world.fake.on_answer["submit"] = world.reconcile
    op = world.submit()
    assert (op.state, world.reservation(op)["status"]) == (state, ledger)


def test_full_visuals_refuse_a_take_before_it_is_paid(world):
    _fill_visuals(world)
    with pytest.raises(VisualsFull):
        world.submit()
    assert world.only_operation() is None
    assert world.fake.requests == [] and world.ledger() == []


# Row 8


@pytest.mark.parametrize("budget", ["ai_fal_monthly_budget_usd", "ai_fal_video_budget_usd"])
def test_an_exhausted_budget_refuses_before_fal(world, monkeypatch, budget):
    monkeypatch.setattr(settings, budget, 0.01)
    op = world.submit()
    assert (op.state, op.failure_code) == ("failed", "budget_unavailable")
    assert op.request_metadata["ledger_refusal"]["scope"].startswith("provider:fal")
    assert world.fake.requests == []


def test_fm10_the_daily_count_refuses_the_next_take_before_fal(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    assert world.submit("take-1").state == "queued"
    op = world.submit("take-2", payload=_other_angle(2))
    assert (op.state, op.failure_code) == ("failed", "budget_unavailable")
    assert op.request_metadata["ledger_refusal"]["scope"] == "fal:user_day"
    assert len(world.fake.submits) == 1


def test_fm10_no_daily_count_until_one_is_set(world):
    assert Settings.model_fields["ai_fal_daily_takes_per_user"].default is None
    assert [world.submit(f"take-{n}", payload=_other_angle(n)).state for n in range(3)] == [
        "queued"
    ] * 3


def test_fm6_a_take_fal_refused_does_not_count(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    world.fake.submit_behaviour = "http_422"
    refused = world.submit("take-1")
    assert world.reservation(refused)["status"] == "released"
    world.fake.submit_behaviour = "accept"
    assert world.submit("take-2", payload=_other_angle(2)).state == "queued"


def test_fm7_two_taps_at_once_pass_the_daily_count_once(world, monkeypatch):
    import app.services.ai_cost_control as cost

    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    counted, both = cost._fal_takes_today, threading.Barrier(2)

    def counted_then_waited(*args, **kwargs):
        used = counted(*args, **kwargs)
        try:  # if reservations were not serialized, both taps would count 0 here and both insert
            both.wait(timeout=1.5)
        except threading.BrokenBarrierError:
            pass
        return used

    monkeypatch.setattr(cost, "_fal_takes_today", counted_then_waited)
    ended, errors = [], []

    def tap(n):
        try:
            with Session(sync_engine, expire_on_commit=False) as db:
                op = world.submit(f"take-{n}", payload=_other_angle(n), db=db)
                ended.append((op.state, op.failure_code))
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    taps = [threading.Thread(target=tap, args=(n,)) for n in range(2)]
    for thread in taps:
        thread.start()
    for thread in taps:
        thread.join()
    assert errors == []
    assert sorted(ended) == [("failed", "budget_unavailable"), ("queued", None)]
    assert len(world.fake.submits) == 1


def test_fm9_the_daily_count_is_per_account_and_for_fal_alone(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_daily_takes_per_user", 1)
    monkeypatch.setattr(settings, "ai_cost_control_enabled", True)

    def reserve(creator_id, provider="fal", capability="music"):
        ctx = RunContext(
            creator_id=str(creator_id),
            usage_purpose="live_eval",
            test_run_id=world.ctx.test_run_id,
            estimated_max_cost_usd=10,
            reservation_approved=True,
        )
        return reserve_paid_call(
            PaidCallRequest(
                idempotency_key=f"kri1834:{uuid.uuid4()}",
                feature="generated_music" if provider == "fal" else "kri1834_probe",
                model=jobs.HAPPY_WAN_PRIME_T2V if provider == "fal" else "gemini-2.5-flash",
                estimated_cost_usd=0.36,
                ctx=ctx,
                provider=provider,
                capability=capability if provider == "fal" else None,
                price_version="kri1834-test",
            )
        )

    other = User(email=f"fal-other-{uuid.uuid4()}@example.test")
    world.db.add(other)
    world.db.commit()
    try:
        assert reserve(world.user_id) is not None  # a music take uses today's one
        assert reserve(world.user_id, provider="google") is not None  # not fal: not counted
        assert reserve(other.id) is not None  # another account has its own
        op = world.submit()  # so the video take is refused
        assert op.request_metadata["ledger_refusal"]["scope"] == "fal:user_day"
        assert world.fake.submits == []
    finally:
        world.db.rollback()
        world.db.execute(
            text("DELETE FROM ai_cost_reservations WHERE creator_id = :id"), {"id": other.id}
        )
        world.db.execute(text("DELETE FROM users WHERE id = :id"), {"id": other.id})
        world.db.commit()


# Row 9


@pytest.mark.parametrize(
    "model, change, code",
    [
        ("alibaba/happy-wan/image-to-video", {}, "unpriced"),  # it has a price, but no frames
        ("alibaba/happy-wan/reference-to-video", {}, "unpriced"),
        (MODEL, {"resolution": "1080p"}, "unpriced"),
        (MODEL, {"resolution": None}, "unpriced"),
        (MODEL, {"duration": "3"}, "unpriced"),
        (MODEL, {"duration": None}, "unpriced"),
        (MODEL, {"duration": 0}, "unpriced"),
        (MODEL, {"audio": True}, "unpriced"),
        (MODEL, {"hdr": True}, "unpriced"),
        (MODEL, {"aspect_ratio": "1:1"}, "unpriced"),  # 16:9 is made for a horizontal video (T3)
        (MODEL, {"aspect_ratio": None}, "unpriced"),
        (MODEL, {"prompt": ""}, "unpriced"),
        (MODEL, {"prompt": " \n"}, "unpriced"),
        (MODEL, {"prompt": ["a boot"]}, "unpriced"),
        (MODEL, {"duration": 8}, "over_request_ceiling"),
    ],
)
def test_an_unpriced_request_is_refused_before_anything(world, model, change, code):
    payload = {key: value for key, value in {**BOOT, **change}.items() if value is not None}
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.quote_video_job(model, payload)
    assert refused.value.code == code
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.submit_video_job(
            world.db,
            owner_id=world.user.id,
            item_id=world.item.id,
            take_key="take-1",
            model=model,
            payload=payload,
            approved_digest="0" * 64,
            ctx=world.ctx,
            client=world.fake.client(),
        )
    assert refused.value.code == code
    assert world.fake.requests == []
    assert (
        world.db.scalar(
            select(GeneratedMediaOperation.id).where(
                GeneratedMediaOperation.user_id == world.user.id
            )
        )
        is None
    )


def test_an_approval_for_another_request_is_refused(world):
    approved = world.quote({**BOOT, "prompt": "What the creator saw."}).approved_digest
    with pytest.raises(jobs.VideoJobRefused) as refused:
        jobs.submit_video_job(
            world.db,
            owner_id=world.user.id,
            item_id=world.item.id,
            take_key="take-1",
            model=MODEL,
            payload=BOOT,
            approved_digest=approved,
            ctx=world.ctx,
            client=world.fake.client(),
        )
    assert refused.value.code == "digest_mismatch"
    assert world.fake.requests == []


@pytest.mark.parametrize("estimate", [0, -0.1, float("nan")])
def test_the_ledger_refuses_a_fal_call_without_a_price(world, estimate):
    with pytest.raises(AiCostControlPolicyError):
        reserve_paid_call(
            PaidCallRequest(
                idempotency_key=f"fal-test:{uuid.uuid4()}",
                feature="generated_video",
                model=MODEL,
                estimated_cost_usd=estimate,
                ctx=world.ctx,
                provider="fal",
                capability="video",
                price_version="test",
            )
        )


# Row 13


def test_no_consent_means_no_row_and_no_fal_call(world):
    world.set_consent(None)
    with pytest.raises(HTTPException) as refused:
        world.submit()
    assert refused.value.status_code == 403
    assert world.fake.requests == []
    assert world.only_operation() is None


@pytest.mark.parametrize("polls_first", [0, 2])
def test_a_notice_bumped_after_submit_stops_before_the_fetch(world, polls_first):
    op = world.submit()
    world.drain(limit=polls_first)
    world.set_consent("older")
    asked = len(world.fake.requests)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "consent_required")
    assert len(world.fake.requests) == asked and world.fake.seen("download") == 0
    assert world.reservation(op)["status"] == "settled"
    assert float(world.reservation(op)["settled_cost_usd"]) == pytest.approx(0.42)
    assert world.db.get(FalRequestDeletion, op.provider_request_id) is not None
