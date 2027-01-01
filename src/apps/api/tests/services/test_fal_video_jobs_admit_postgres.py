"""Paid fal video jobs: admission, storage, deletion and privacy.

KRI-1818 rows 11-12, 15, 17, 19 and 21-23.

Shared fixtures and helpers live in `_fal_video_jobs_harness.py`.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import (
    UTC,
    datetime,
    timedelta,
)
from decimal import Decimal

import httpx
import pytest
from celery.app.task import Task
from fastapi.testclient import TestClient
from pydantic import (
    SecretStr,
    ValidationError,
)
from sqlalchemy import (
    text,
    update,
)

from app import storage
from app.config import (
    Settings,
    settings,
)
from app.database import sync_engine
from app.models import (
    FalRequestDeletion,
    GeneratedMediaOperation,
    Job,
    JobStorageDeletion,
    PlanItem,
    PlanItemAsset,
)
from app.services import fal_video_jobs as jobs
from app.services.generated_media import (
    get_generated_operation,
    operation_response,
    retry_generated_storage,
)
from app.services.generated_media_admission import (
    admit_generated_asset,
    persist_generated_asset,
)
from app.services.generated_scenes import scenes_started_today
from app.services.visual_pool_capacity import VisualsFull
from app.tasks.account_lifecycle import purge_job_storage
from tests.fixtures.fake_fal import (
    FAKE_FAL_KEY,
    FakeFal,
)
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    BOOT,
    MALFORMED,
    PLAYABLE_AS_A_COPY,
    WorkerCrash,
    _a_card,
    _a_clip,
    _a_pending_suggestion,
    _a_pinned_picture,
    _account_deletion,
    _an_edit,
    _assert_ended,
    _assert_ready,
    _creator,
    _die,
    _encoded,
    _fill_visuals,
    _folder_of,
    _left_without_a_visual,
    _over_http,
    _streams,
    _sweep_after_the_wait,
    _take_cleanups,
)
from tests.services.test_generated_media_admission import png

clip, no_real_network, own_database, world = (
    fal.clip,
    fal.no_real_network,
    fal.own_database,
    fal.world,
)

# Row 11


@pytest.mark.parametrize("wrong", ["the post's owner", "the operation's owner", "the post"])
def test_an_operation_is_found_only_by_its_creator_under_its_own_post(world, wrong):
    """Each case breaks one of the three checks and no other."""
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    own = {"owner_id": world.user.id, "item_id": world.item.id}
    assert get_generated_operation(world.db, op.id, **own).id == op.id
    world.db.execute(  # so that a retry or a cancel would change something
        text("UPDATE generated_media_operations SET state = 'provider_complete' WHERE id = :id"),
        {"id": op.id},
    )
    world.db.commit()
    other, other_persona, other_plan, _ = _creator(world.db)
    caller, item = world.user, world.item
    if wrong == "the post":
        item = PlanItem(content_plan_id=item.content_plan_id, position=1, idea="another")
        world.db.add(item)
    else:
        world.op(op.id).user_id = other.id
        caller = other if wrong == "the post's owner" else caller
    world.db.commit()
    world.user = caller
    asked, before = len(world.fake.requests), world.op(op.id).request_metadata
    try:
        for read in (get_generated_operation, retry_generated_storage):
            with pytest.raises(ValueError, match="not found"):
                read(world.db, op.id, owner_id=caller.id, item_id=item.id)
            world.db.rollback()
        for state in ("provider_complete", "queued"):
            world.op(op.id).state = state
            world.db.commit()
            with pytest.raises(ValueError) as refused:  # no route cancels yet
                jobs.cancel_video_job(
                    world.db,
                    op.id,
                    owner_id=caller.id,
                    item_id=item.id,
                    client=world.fake.client(),
                )
            assert not isinstance(refused.value, jobs.VideoJobRefused)
        assert world.op(op.id).request_metadata == before and world.queue == []
        assert len(world.fake.requests) == asked
    finally:
        world.db.rollback()
        world.op(op.id).user_id = world.user_id
        world.db.commit()
        for table, row in (
            ("content_plans", other_plan),
            ("personas", other_persona),
            ("users", other),
        ):
            world.delete_row(table, row.id)


def test_the_admin_view_shows_costs_and_checksums_without_media_links(world, monkeypatch):
    from app.main import app

    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    monkeypatch.setattr(settings, "admin_api_key", "admin-test")
    client = TestClient(app)
    path = f"/admin/generated-media/{op.id}"
    assert client.get(path).status_code in {401, 403, 422}
    response = client.get(path, headers={"X-Admin-Token": "admin-test"})
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "ready"
    assert (body["estimate_usd"], body["actual_usd"]) == (0.42, 0.42)
    assert body["actual_is_estimate"] is False
    assert body["price_version"] == op.price_version
    assert body["ledger_status"] == "settled"
    assert (body["content_sha256"], body["original_sha256"]) == (
        op.content_sha256,
        op.original_sha256,
    )
    for secret in ("http", "signed.test", op.output_path, op.original_path):
        assert secret not in response.text


@pytest.mark.parametrize(
    "fal, state, charged",
    [
        ({"cancel_answers": ["lost"]}, "cancelled", (0.42, True)),
        ({"fail_with": "bad_request"}, "failed", (0.42, True)),
        ({"fail_with": "runner_server_error"}, "failed", (None, False)),
        ({}, "ready", (0.42, False)),
    ],
)
def test_an_estimate_is_never_shown_as_a_charge_fal_stated(world, monkeypatch, fal, state, charged):
    from app.main import app

    for name, value in fal.items():
        setattr(world.fake, name, value)
    op = world.submit()
    if "cancel_answers" in fal:
        with pytest.raises(jobs.VideoJobRefused):
            world.cancel(op)
    world.drain()
    monkeypatch.setattr(settings, "admin_api_key", "admin-test")
    headers = {"X-Admin-Token": "admin-test"}
    body = TestClient(app).get(f"/admin/generated-media/{op.id}", headers=headers).json()
    assert (body["state"], body["actual_usd"], body["actual_is_estimate"]) == (state, *charged)


# Row 12


@pytest.mark.parametrize("case", PLAYABLE_AS_A_COPY)
def test_a_paid_clip_is_kept_when_our_copy_can_be_made_from_it(world, case):
    world.fake.media = _encoded(*PLAYABLE_AS_A_COPY[case])
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    assert _streams(world.objects[op.output_path])[0]["pix_fmt"] == "yuv420p"


@pytest.mark.parametrize("case", MALFORMED)
def test_malformed_media_is_never_stored_and_settles_at_the_charge(world, clip, case):
    world.fake.media, world.fake.reported_size = MALFORMED[case](clip)
    op = world.submit()
    world.drain()
    _assert_ended(world, op, "malformed_output", estimated=False)
    assert world.fake.seen("download") == (0 if case == "says_over_the_cap" else 1)


def test_a_clip_larger_than_fal_reports_is_kept(world, clip):
    """Since 2027-01-01 fal adds a C2PA box to the file and reports the size without it. Three paid
    clips were refused for their 13,602 extra bytes."""
    box = (13602).to_bytes(4, "big") + b"uuid" + bytes.fromhex("d8fec3d61b0e483c92975828877ec481")
    world.fake.media = clip + box.ljust(13602, b"\0")
    world.fake.reported_size = len(clip)
    op = world.submit()
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("seconds, state", [(2.6, "failed"), (2.85, "ready")])
def test_a_clip_may_be_a_little_shorter_than_asked(world, seconds, state):
    """The two real clips of 3 s had 73 frames, 3.04 s."""
    world.fake.media = _encoded("-t", str(seconds), "-preset", "ultrafast")
    op = world.submit()
    world.drain()
    assert world.op(op.id).state == state and world.ledger() == [("settled", 0.42)]


def test_the_fake_makes_the_seconds_it_is_asked_for(world):
    """The dev stack runs on it, with any length, and polls in another process than it submits."""
    world.fake = FakeFal()
    op = world.submit(payload={**BOOT, "duration": 5})
    world.fake = FakeFal()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.duration_s) == ("ready", pytest.approx(5, abs=0.1))


@pytest.mark.parametrize("reported", [3.041667, 2.5, None, 3000, "3.0"])
def test_the_charge_is_for_the_seconds_we_asked_for(world, reported):
    """fal billed 3 s for a 3 s request whose clip it reported as 3.041667 s."""
    world.fake.reported_duration_s = reported
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    assert op.request_metadata["actual_is_estimate"] is False


# Row 15


def test_storage_retries_use_the_kept_bytes_without_fal(world, monkeypatch):
    working = storage.upload_local_file_immutable

    def broken(*args, **kwargs):
        raise OSError("storage offline")

    monkeypatch.setattr(storage, "upload_local_file_immutable", broken)
    op = world.submit()
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("provider_complete", "storage_failed")
    assert op.pending_content == world.fake.media
    tries = 1
    with monkeypatch.context() as no_encode:
        no_encode.setattr(jobs, "make_phone_copy", broken)
        while world.reconcile():
            world.drain()
            tries += 1
    assert tries == jobs.MAX_ADMISSION_TRIES
    monkeypatch.setattr(storage, "upload_local_file_immutable", working)
    world.retry_storage(op)
    world.drain()
    _assert_ready(world, op)
    assert world.fake.seen("download") == 1


def test_a_worker_killed_on_every_try_still_leaves_the_creator_a_retry(world, monkeypatch):
    def killed(*args):
        raise WorkerCrash

    op = world.submit()
    world.drain(limit=1 + world.fake.polls_before_complete)
    with monkeypatch.context() as dying:
        dying.setattr(jobs, "make_phone_copy", killed)
        dying.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
        for _ in range(jobs.MAX_ADMISSION_TRIES):
            with pytest.raises(WorkerCrash):
                jobs.admit_video_job(op.id)
    world.queue.clear()
    monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
    assert world.reconcile() == []
    assert operation_response(world.op(op.id))["retryable"]
    world.retry_storage(world.op(op.id))
    world.drain()
    _assert_ready(world, op)


def test_a_retry_during_the_last_try_is_not_offered_and_not_lost(world, monkeypatch):
    encode, during = jobs.make_phone_copy, []

    def offline(source, target, *canvas):
        raise OSError("storage offline")

    def retried_meanwhile(source, target, *canvas):
        during.append(operation_response(world.op(op.id))["retryable"])
        world.reconcile(minutes=4)
        during.append(operation_response(world.op(op.id))["retryable"])
        world.retry_storage(world.op(op.id))
        raise OSError("storage offline")

    op = world.submit()
    monkeypatch.setattr(jobs, "make_phone_copy", offline)
    world.drain()
    for _ in range(jobs.MAX_ADMISSION_TRIES - 2):
        world.reconcile()
        world.drain()
    monkeypatch.setattr(jobs, "make_phone_copy", retried_meanwhile)
    world.queue.clear()
    assert jobs.admit_video_job(op.id) == "storage_failed"
    assert during == [False, False]
    assert operation_response(world.op(op.id))["retryable"]
    monkeypatch.setattr(jobs, "make_phone_copy", encode)
    world.queue.clear()
    assert world.reconcile() == ["admit"]  # her retry asked for more tries
    world.drain()
    _assert_ready(world, op)


def test_the_paid_bytes_are_kept_before_a_render_worker_is_needed(world):
    op = world.submit()
    assert world.drain(limit=3)[-1] == ("poll", "complete")
    op = world.op(op.id)
    assert (op.state, op.pending_content) == ("provider_complete", world.fake.media)
    assert op.actual_usd == Decimal("0.42")
    world.fake.download_status = 404
    world.drain()
    _assert_ready(world, op)


@pytest.mark.parametrize("the_dead_one_then", ["finishes", "fails"])
def test_two_admissions_store_one_clip(world, monkeypatch, the_dead_one_then):
    encode, seen = jobs.make_phone_copy, []

    def slowly(source, target, *canvas):
        encode(source, target, *canvas)
        if not seen:
            seen.append(jobs.admit_video_job(op.id))
            monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))  # the first one is dead
            seen.append(jobs.admit_video_job(op.id))
            if the_dead_one_then == "fails":
                raise OSError("storage offline")

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    assert world.drain()[-1] == ("admit", "superseded")
    assert seen == ["busy", "ready"]
    _assert_ready(world, op)
    assert len(world.objects) == 2
    assets = text("SELECT count(*) FROM plan_item_assets WHERE plan_item_id = :id")
    assert world.db.scalar(assets, {"id": world.item.id}) == 1


def test_a_dead_try_never_undoes_the_one_that_took_over(world, monkeypatch):
    encode, seen = jobs.make_phone_copy, []

    def slowly(source, target, *canvas):
        encode(source, target, *canvas)
        if not seen:
            seen.append("first")
            monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
            with pytest.raises(WorkerCrash):
                jobs.admit_video_job(op.id)
            raise OSError("storage offline")
        raise WorkerCrash

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    assert world.drain()[-1] == ("admit", "superseded")
    op = world.op(op.id)
    assert op.failure_code is None and op.request_metadata["admission"]["tries"] == 2


@pytest.mark.parametrize(
    "meanwhile", ["visuals_fill", "bytes_expire", "post_deleted", "second_upload_fails"]
)
def test_a_try_that_ends_without_a_visual_leaves_no_files(world, monkeypatch, meanwhile):
    encode, upload = jobs.make_phone_copy, storage.upload_local_file_immutable

    def second_fails(local, path, mime):
        if world.objects:
            raise OSError("storage offline")
        return upload(local, path, mime)

    def slowly(source, target, *canvas):
        encode(source, target, *canvas)
        if meanwhile == "visuals_fill":
            _fill_visuals(world)
        elif meanwhile == "bytes_expire":
            world.reconcile(minutes=25 * 60)
        elif meanwhile == "post_deleted":
            world.delete_row("plan_items", world.item.id)
        else:
            monkeypatch.setattr(storage, "upload_local_file_immutable", second_fails)

    monkeypatch.setattr(jobs, "make_phone_copy", slowly)
    op = world.submit()
    world.drain()
    assert world.objects == {}
    op = world.only_operation()
    assert op is None or op.original_path is None and op.asset_id is None
    if meanwhile == "bytes_expire":
        assert (op.state, op.failure_code) == ("failed", "result_expired")
    if meanwhile == "visuals_fill":
        assert (op.state, op.failure_code) == ("provider_complete", "visuals_full")
        assert op.pending_content == world.fake.media


@pytest.mark.parametrize("lost", ["the worker", "the deletion"])
def test_files_a_dead_end_left_are_gone_once_the_take_has_failed(world, monkeypatch, lost):
    """Both files are stored, then no row names them: the try never got to write its Visual."""

    def stop(db, item_id):
        raise WorkerCrash if lost == "the worker" else VisualsFull()

    op = world.submit()
    world.drain(polls_only=True)
    with monkeypatch.context() as ending:
        ending.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
        ending.setattr(jobs, "require_room_sync", stop)
        world.undeletable = "/pool/"
        if lost == "the worker":
            with pytest.raises(WorkerCrash):
                world.drain()
        else:
            assert world.drain()[-1] == ("admit", "visuals_full")
        assert len(world.objects) == 2
        world.reconcile(minutes=25 * 60)
        world.queue.clear()
        world.reconcile()
        assert world.op(op.id).state == "failed" and len(world.objects) == 2
        world.undeletable = "nothing"
        world.reconcile()
    assert world.objects == {}
    op = world.op(op.id)
    assert (op.state, op.failure_code, op.pending_content) == ("failed", "result_expired", None)
    with monkeypatch.context() as done:
        done.setattr(storage, "delete_prefix_verified", None)
        world.reconcile()


@pytest.mark.parametrize("beside_a_failed_take", [False, True])
def test_the_file_sweep_leaves_a_ready_take_alone(world, monkeypatch, beside_a_failed_take):
    ready = world.submit()
    world.drain()
    ready = _assert_ready(world, ready)
    kept = dict(world.objects)
    assert set(kept) == {ready.original_path, ready.output_path}
    monkeypatch.setattr(jobs, "ADMISSION_LEASE", timedelta(0))
    if beside_a_failed_take:
        failed = world.submit("take-2")
        world.drain(polls_only=True)
        with monkeypatch.context() as dying:
            dying.setattr(jobs, "require_room_sync", _die)
            with pytest.raises(WorkerCrash):
                world.drain()
        assert len(world.objects) == 4
        world.reconcile(minutes=25 * 60)
        world.queue.clear()
        world.reconcile()
        assert world.op(failed.id).state == "failed"
    world.reconcile()
    assert world.objects == kept
    _assert_ready(world, ready)


def test_a_failure_after_the_visual_is_saved_keeps_its_files(world, monkeypatch):
    def broken(asset_id):
        raise OSError("no broker")

    monkeypatch.setattr(jobs, "enqueue_poster", broken)
    op = world.submit()
    world.drain()
    _assert_ready(world, op)


def test_full_visuals_keep_the_paid_bytes_until_there_is_room(world):
    op = world.submit()
    _fill_visuals(world)
    world.drain()
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("provider_complete", "visuals_full")
    assert op.pending_content == world.fake.media and world.objects == {}
    assert world.reconcile(minutes=23 * 60) == []  # only the creator can make room
    world.db.execute(
        text("DELETE FROM plan_item_assets WHERE plan_item_id = :id AND gcs_path = 'fill/1'"),
        {"id": world.item.id},
    )
    world.db.commit()
    world.retry_storage(op)
    world.reconcile(minutes=2 * 60)  # a retry keeps the bytes for another day
    world.drain()
    _assert_ready(world, op)


def test_bytes_nobody_made_room_for_are_dropped_after_a_day(world):
    op = world.submit()
    _fill_visuals(world)
    world.age(23 * 60)  # fal was slow: the day starts when the bytes arrive
    world.drain()
    world.reconcile(minutes=23 * 60)
    assert world.op(op.id).pending_content == world.fake.media
    world.reconcile(minutes=2 * 60)
    op = world.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "result_expired")
    assert op.pending_content is None and world.objects == {} and world.queue == []
    assert world.reservation(op)["status"] == "settled"
    world.retry_storage(op)
    assert world.queue == [] and len(world.fake.submits) == 1


# Row 17


def test_account_erasure_deletes_the_payload_fal_keeps(world, monkeypatch):
    op = world.submit()
    operation_id, request_id, owner_id = op.id, op.provider_request_id, world.user.id
    delete_account, dispatch = _account_deletion(world, monkeypatch)
    assert delete_account().status_code == 204
    outboxes = [call.args[0] for call in dispatch.await_args_list]
    world.db.expire_all()
    assert world.db.get(GeneratedMediaOperation, operation_id) is None
    assert world.db.get(FalRequestDeletion, request_id) is not None
    world.fake.delete_statuses = [400, 200]

    def sweep():
        """Ours is the one due longest, so the sweep takes it and no row of another test."""
        row = world.db.get(FalRequestDeletion, request_id)
        row.next_attempt_at = datetime(2000, 1, 1, tzinfo=UTC)
        world.db.commit()
        jobs.sweep_fal_request_deletions(client=world.fake.client(), limit=1)
        world.db.expire_all()

    sweep()
    row = world.db.get(FalRequestDeletion, request_id)
    assert row.attempts == 1 and row.next_attempt_at > datetime.now(UTC)
    sweep()
    world.db.expire_all()
    assert world.db.get(FalRequestDeletion, request_id) is None
    world.drain()  # a poll that was already queued finds the row gone and stops
    for outbox_id in outboxes:
        world.db.execute(
            text("DELETE FROM job_storage_deletions WHERE id = :id"), {"id": outbox_id}
        )
    world.db.execute(
        text("DELETE FROM job_storage_deletions WHERE object_prefixes @> CAST(:p AS jsonb)"),
        {"p": f'["users/{owner_id}/"]'},
    )
    world.db.commit()


def test_one_bad_request_id_does_not_stop_the_erasures(world):
    bad, good = "../../admin", "good-request-id"
    for year, request_id in ((2000, bad), (2001, good)):
        due = datetime(year, 1, 1, tzinfo=UTC)
        world.db.add(FalRequestDeletion(request_id=request_id, next_attempt_at=due))
    world.db.commit()
    try:
        jobs.sweep_fal_request_deletions(client=world.fake.client(), limit=2)
        world.db.expire_all()
        kept = world.db.get(FalRequestDeletion, bad)
        assert kept.attempts == 1 and kept.next_attempt_at > datetime.now(UTC)
        assert world.db.get(FalRequestDeletion, good) is None
    finally:
        world.db.rollback()
        world.db.execute(
            text("DELETE FROM fal_request_deletions WHERE request_id = ANY(:ids)"),
            {"ids": [bad, good]},
        )
        world.db.commit()


@pytest.mark.parametrize(
    "method, path, status", [("DELETE", "/plan-items/{}", 204), ("POST", "/personas/reset", 200)]
)
def test_a_deletion_queues_the_payload_fal_keeps(world, method, path, status):
    request_id = world.submit().provider_request_id
    response = _over_http(world, method, path.format(world.item.id))
    assert response.status_code == status, response.text
    assert world.only_operation() is None
    assert world.db.get(FalRequestDeletion, request_id) is not None


@pytest.mark.parametrize(
    "behaviour, ledger",
    [
        ("http_422", "released"),
        ("http_503", "unknown"),
        ("accept", "provider_started"),  # the job runs on and nobody will read its charge
    ],
)
def test_a_deletion_during_the_submit_closes_what_is_certain(world, behaviour, ledger):
    world.fake.submit_behaviour = behaviour
    world.fake.on_answer["submit"] = lambda: world.delete_row("plan_items", world.item.id)
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    assert refused.value.code == "operation_removed"
    assert world.ledger() == [(ledger, None)]


@pytest.mark.parametrize(
    "during, fail_with, ledger",
    [
        ("status", "runner_server_error", ("released", None)),
        ("status", "bad_request", ("settled", 0.42)),
        ("download", None, ("settled", 0.42)),
    ],
)
def test_a_deletion_during_the_poll_still_closes_the_reservation(world, during, fail_with, ledger):
    world.fake.polls_before_complete = 0
    world.fake.fail_with = fail_with
    world.fake.on_answer[during] = lambda: world.delete_row("plan_items", world.item.id)
    world.submit()
    world.drain()
    assert world.ledger() == [ledger] and world.objects == {}


def test_an_erasure_during_the_submit_still_deletes_the_payload(world):
    """fal answers while the erasure has deleted the rows and not committed yet."""
    erasure = sync_engine.connect()

    def finish():
        time.sleep(0.5)
        erasure.commit()
        erasure.close()

    finisher = threading.Thread(target=finish)

    def erase():
        erasure.execute(
            text("DELETE FROM generated_media_operations WHERE user_id = :id"),
            {"id": world.user.id},
        )
        finisher.start()

    world.fake.on_answer["submit"] = erase
    with pytest.raises(jobs.VideoJobRefused) as refused:
        world.submit()
    finisher.join()
    assert refused.value.code == "operation_removed"
    assert world.db.get(FalRequestDeletion, world.fake.request_ids[0]) is not None
    assert world.queue == []


# Row 17: the stored files follow the row (KRI-1866). What can go wrong, written before the code:


@pytest.mark.parametrize(
    "method, path, status", [("DELETE", "/plan-items/{}", 204), ("POST", "/personas/reset", 200)]
)
def test_deleting_the_post_empties_every_take_folder(world, method, path, status):
    """The take that never became a Visual goes too: its paths were never written on the row."""
    ready = world.submit()
    world.drain()
    ready = _assert_ready(world, ready)
    left = _left_without_a_visual(world, "take-2")
    folders = {jobs._folder(ready), jobs._folder(left)}
    assert len(world.objects) == 4 and {_folder_of(key) for key in world.objects} == folders
    response = _over_http(world, method, path.format(world.item.id))
    assert response.status_code == status, response.text
    assert world.only_operation() is None
    cleanups = _take_cleanups(world)
    assert sorted(prefix for cleanup in cleanups for prefix in cleanup.object_prefixes) == sorted(
        folders
    )
    _sweep_after_the_wait(world, cleanups)
    assert world.objects == {}


def test_the_folder_is_emptied_only_after_a_late_upload_has_landed(world):
    op = world.submit()
    world.drain()
    folder = jobs._folder(_assert_ready(world, op))
    deleted_at = datetime.now(UTC)
    assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
    (cleanup,) = _take_cleanups(world)
    wait = cleanup.next_attempt_at - deleted_at
    assert timedelta(minutes=14) < wait < timedelta(minutes=16), wait
    world.objects[f"{folder}late.mp4"] = b"a worker that outlived the delete"
    stored = dict(world.objects)
    assert purge_job_storage.run(str(cleanup.id))["status"] == "skipped"
    assert world.objects == stored
    _sweep_after_the_wait(world, [cleanup])
    assert world.objects == {}


@pytest.mark.parametrize("lets_go", ["the edit is deleted", "the edit stops showing it"])
@pytest.mark.parametrize(
    "use, its_post",
    [(_a_clip, True), (_a_card, True), (_a_pinned_picture, True), (_a_card, False)],
    ids=[
        "a clip of the post's kept video",
        "a card in the post's kept video",
        "a pinned picture in the post's kept video",
        "a card in another edit",
    ],
)
def test_a_file_an_edit_shows_goes_once_the_last_edit_lets_go(
    world, monkeypatch, use, its_post, lets_go
):
    """Only the shown file outlives the post, and only while an edit still shows it."""
    monkeypatch.setattr(purge_job_storage, "apply_async", lambda *_args, **_options: None)
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    shown = op.output_path
    assert set(world.objects) == {op.original_path, shown}
    with _an_edit(world, use, shown, its_post=its_post) as video:
        assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
        (cleanup,) = _take_cleanups(world)
        for _ in range(2):
            swept_at = datetime.now(UTC)
            _sweep_after_the_wait(world, [cleanup], ends="pending")
            assert set(world.objects) == {shown}
            world.db.expire_all()
            waiting = world.db.get(JobStorageDeletion, cleanup.id)
            assert waiting.last_error is None
            assert timedelta(hours=23) < waiting.next_attempt_at - swept_at < timedelta(hours=25)
        assert world.db.get(Job, video.id).content_plan_item_id is None
        if lets_go == "the edit is deleted":
            assert _over_http(world, "DELETE", f"/me/jobs/{video.id}").status_code == 204
        else:
            world.db.execute(
                update(Job).where(Job.id == video.id).values(assembly_plan={}, all_candidates={})
            )
            world.db.commit()
        _sweep_after_the_wait(world, [cleanup])
        assert world.objects == {}


def test_a_card_nobody_accepted_holds_nothing(world):
    """A pending suggestion is not shown, so the post's folder goes whole and its cleanup ends."""
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    with _an_edit(world, _a_pending_suggestion, op.output_path, its_post=True):
        assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
        _sweep_after_the_wait(world, _take_cleanups(world))
        assert world.objects == {}


@pytest.mark.parametrize(
    "capability, queued",
    [("video", True), ("scene", True), ("image", True), ("image_edit", True), ("narration", False)],
)
def test_each_kind_of_take_queues_the_folder_it_is_stored_in(world, capability, queued):
    """Videos and scenes are stored by `scene_video_path`, which `_folder` reads. Narration is
    stored outside the post (`voiceover-uploads/direct/`), so its files are not covered yet."""
    own = {"video": {"take_key": "kri-1866"}, "scene": {"scene_doc": {}}}.get(capability, {})
    op = GeneratedMediaOperation(
        user_id=world.user_id,
        plan_item_id=world.item.id,
        client_event_id=f"kri-1866-{capability}",
        request_digest="0" * 64,
        capability=capability,
        **own,
    )
    world.db.add(op)
    world.db.commit()
    folder = jobs._folder(op)
    world.delete_row("plan_items", world.item.id)
    queued_prefixes = [
        prefix for cleanup in _take_cleanups(world) for prefix in cleanup.object_prefixes
    ]
    assert queued_prefixes == ([folder] if queued else [])


def test_a_generated_picture_goes_with_its_post(world):
    """A picture's path is written in `admit_generated_asset`, not by `scene_video_path`."""
    op = GeneratedMediaOperation(
        user_id=world.user_id,
        plan_item_id=world.item.id,
        client_event_id="kri-1866-picture",
        request_digest="0" * 64,
        capability="image",
        state="submitting",
    )
    world.db.add(op)
    world.db.flush()
    owner = {"owner_id": world.user_id, "plan_item_id": world.item.id}
    persist_generated_asset(world.db, op, png(), **owner)
    admit_generated_asset(world.db, op, **owner)
    world.db.commit()
    assert list(world.objects) == [op.output_path]
    assert _over_http(world, "DELETE", f"/plan-items/{world.item.id}").status_code == 204
    _sweep_after_the_wait(world, _take_cleanups(world))
    assert world.objects == {}


# Row 19


@pytest.mark.parametrize(
    "key, environment, loads",
    [
        (FAKE_FAL_KEY, "development", True),
        ("0f7b6c1e-5c1d-4d0e-9c44-aaaaaaaaaaaa:0123456789abcdef0123456789abcdef", "lab", False),
        ("", "development", False),
        (FAKE_FAL_KEY, "production", False),
    ],
)
def test_the_fake_transport_never_starts_with_a_real_key(key, environment, loads):
    def load():
        return Settings(
            fal_fake_transport=True, fal_key=SecretStr(key), ai_usage_environment=environment
        )

    if loads:
        assert load().fal_fake_transport is True
    else:
        with pytest.raises(ValidationError):
            load()


# Row 21


def test_fal_is_told_not_to_rerun_a_paid_job(world):
    world.submit()
    (submit,) = [r for r in world.fake.requests if r.method == "POST"]
    assert submit.headers["X-Fal-No-Retry"] == "1"


def test_the_lifecycle_rejects_edges_the_table_lacks(world):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    for to in ("queued", "submitting", "failed"):
        with pytest.raises(jobs.IllegalTransition):
            jobs.transition(op, to)
    assert op.state == "ready"


# Row 22


@pytest.mark.parametrize("stuck", ["the copy", "fal's file", "the preview"])
def test_a_visual_delete_that_fails_halfway_is_finished_by_the_sweep(world, monkeypatch, stuck):
    from app.tasks.maintenance import reconcile_stale_pool_assets

    # The sweep orders a preview for every Visual without one, also what the verify CLI left.
    monkeypatch.setattr(Task, "apply_async", lambda *_args, **_options: None)
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    asset_id = op.asset_id
    preview = f"{op.output_path}.preview.jpg"
    world.objects[preview] = b"jpg"
    world.db.get(PlanItemAsset, op.asset_id).preview_gcs_path = preview
    world.db.commit()
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    path = f"/plan-items/{world.item.id}/assets/{op.asset_id}"
    world.undeletable = {
        "the copy": op.content_sha256,
        "fal's file": "/original-",
        "the preview": ".preview.jpg",
    }[stuck]
    assert _over_http(world, "DELETE", path).status_code == 503
    reconcile_stale_pool_assets()
    assert world.objects != {} and world.db.get(PlanItemAsset, op.asset_id) is not None
    world.undeletable = "nothing"
    reconcile_stale_pool_assets()
    world.db.expire_all()
    assert world.objects == {} and world.db.get(PlanItemAsset, asset_id) is None


def test_deleting_the_visual_deletes_fals_file_too(world, monkeypatch):
    op = world.submit()
    world.drain()
    op = _assert_ready(world, op)
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    response = _over_http(world, "DELETE", f"/plan-items/{world.item.id}/assets/{op.asset_id}")
    assert response.status_code == 200, response.text
    assert world.objects == {}


# Row 23


def test_no_private_link_reaches_the_log(world, caplog):
    """Celery logs at INFO, where httpx writes the whole URL of every request."""
    caplog.set_level(logging.INFO)
    world.submit()
    world.cancel(world.submit("take-2"))
    world.drain(polls_only=True)
    assert (world.fake.seen("cancel"), world.fake.seen("download")) == (1, 1)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as other:
        other.get("https://another.example/kept")
    httpx_lines = [r.getMessage() for r in caplog.records if r.name == "httpx"]
    assert len(httpx_lines) == 1 and "another.example/kept" in httpx_lines[0]
    assert "fal.media" not in caplog.text


# The scene limit next door


def test_a_clip_is_not_one_of_the_days_scenes(world):
    world.submit()
    assert scenes_started_today(world.db, world.user.id) == 0
    world.db.add(
        GeneratedMediaOperation(
            user_id=world.user.id,
            plan_item_id=world.item.id,
            client_event_id=str(uuid.uuid4()),
            request_digest="scene",
            capability="scene",
            state="ready",
            request_metadata={},
            scene_doc={},
        )
    )
    world.db.commit()
    assert scenes_started_today(world.db, world.user.id) == 1
