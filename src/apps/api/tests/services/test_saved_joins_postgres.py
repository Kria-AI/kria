"""Saved joins keep the rules of `EffectJoinStore` across processes (KRI-1817).

Rows 35-37 and 39 of docs/pipelines/generated-media-fal.md. `Both` drives the in-memory store that
`test_effect_joins.py` pins and saves each of its states, so the two must reach the same decision.
"""

from __future__ import annotations

import json
import shutil
import threading
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import sync_engine
from app.models import EffectJoin, JobStorageDeletion, PlanItem
from app.services import fal_video_jobs as jobs
from app.services import saved_joins as saved
from app.services.effect_joins import EffectJoinStore
from app.services.reference_frames import Framing
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    clip,
    no_real_network,
    own_database,
    world,
)
from tests.services.test_effect_joins import _clip, _split_clip
from tests.services.test_fal_image_video_postgres import stage  # noqa: F401

fal.require_postgres()

ASK = {"prompt": "Travel from the gelato into the street.", "seconds": 3}


class Both:
    def __init__(self, stage, tmp_path):  # noqa: F811
        self.stage, self.tmp_path = stage, tmp_path
        self.id = uuid.uuid4()
        self.store = EffectJoinStore(out_dir=tmp_path / "joins")
        for name, path in (
            ("a", _clip(tmp_path / "a.mp4", "red", size="320x180")),
            ("b", _split_clip(tmp_path / "b.mp4")),
        ):
            self.store.add_source(
                name, path=path, revision="r1", source_start_s=0.0, source_end_s=1.2
            )
        self.store.create_join(
            str(self.id),
            start_source_id="a",
            end_source_id="b",
            start_pts_s=1.0,
            end_pts_s=0.2,
            entry="08",
            target_aspect=16 / 9,
        )
        self.now = None
        self.save()

    @property
    def where(self):
        return {"owner_id": self.stage.user.id, "item_id": self.stage.item.id}

    @property
    def at(self):
        return {**self.where, "join_id": self.id}

    def save(self):
        self.now = saved.save_join(
            self.stage.db,
            **self.where,
            join=self.store.get_join(str(self.id)),
            expected_version=self.now and self.now.version,
        )
        return self.now

    def load(self):
        with Session(sync_engine) as db:  # another process
            return saved.load_join(db, **self.at)

    def undo(self):
        self.store.undo(str(self.id))
        self.now = saved.restore_join(
            self.stage.db,
            **self.at,
            version=self.now.earlier_versions[-1],
            expected_version=self.now.version,
        )

    def decide(self, decision):
        self.now = saved.decide_join(
            self.stage.db, **self.at, decision=decision, expected_version=self.now.version
        )

    def submit(self, take="take-1", version=None):
        self.stage.takes.add(take)
        return saved.submit_join_take(
            self.stage.db,
            **self.at,
            version=version or self.now.version,
            take_key=take,
            approved_digest=saved.quote_join_take(self.now, **ASK).approved_digest,
            ctx=self.stage.ctx,
            client=self.stage.fake.client(),
            **ASK,
        )

    def accept(self, op, *, chosen=False):
        decision = saved.accept_join_take(
            self.stage.db, **self.at, operation_id=op.id, chosen=chosen
        )
        self.now = self.load()
        return decision


@pytest.fixture
def both(stage, tmp_path):  # noqa: F811
    return Both(stage, tmp_path)


def test_a_join_survives_the_process_and_the_local_files(both):
    join = both.store.get_join(str(both.id))
    shutil.rmtree(both.tmp_path)
    kept = both.load()
    assert kept.version == 1 and kept.earlier_versions == ()
    assert kept.join.dependency_digest == join.dependency_digest
    nowhere = {"image_path": "", "media_path": ""}
    assert kept.join.start == replace(join.start, **nowhere)
    assert kept.join.end == replace(join.end, **nowhere)
    assert (kept.join.risks, kept.join.stale, kept.join.target_aspect) == (
        join.risks,
        False,
        16 / 9,
    )
    folder = f"users/{both.stage.user.id}/plan/{both.stage.item.id}/pool/{both.id}/"
    for frame, picture in ((join.start, kept.frames.start), (join.end, kept.frames.end)):
        assert picture.path.startswith(folder) and picture.path in both.stage.objects
        assert picture.pixel_hash == frame.pixel_hash
    row = both.stage.db.get(EffectJoin, both.id)
    assert str(both.tmp_path) not in json.dumps(row.record)
    # A loaded join can be saved again without its pictures.
    kept.join.title = "Lizbon"
    again = saved.save_join(both.stage.db, **both.where, join=kept.join, expected_version=1)
    assert (again.join.title, again.join.stale, again.frames) == ("Lizbon", False, kept.frames)


def crop(both):
    both.store.set_framing("b", Framing(x=0.1, y=0.1, width=0.9, height=0.9))


def replace_source(both):
    white = _clip(both.tmp_path / "white.mp4", "white", size="320x180")
    both.store.replace_source("a", path=white, revision="r2")


CHANGES = {
    "nothing": lambda both: None,
    "title, grade and volume": lambda both: (
        both.store.set_title(str(both.id), "Lisbon"),
        both.store.set_color_grade(str(both.id), "warm"),
        both.store.set_volume(str(both.id), 0.1),
    ),
    "crop": crop,
    "replace": replace_source,
    "trim": lambda both: both.store.trim_source("a", source_start_s=0.0, source_end_s=0.5),
    "reorder": lambda both: both.store.reorder_sources(["b", "a"]),
    "other frame": lambda both: both.store.select_frames(
        str(both.id), start_pts_s=0.4, end_pts_s=0.2
    ),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_late_take_is_judged_as_the_store_judges_it(both, change):
    ticket = both.store.begin_generation(str(both.id))
    op = both.submit()
    CHANGES[change](both)
    both.save()
    join = both.store.get_join(str(both.id))
    assert (both.now.join.stale, both.now.join.options) == (join.stale, join.options)
    both.stage.drain()

    expected = both.store.accept_generation_result(ticket.generation_id, result_token=str(op.id))
    assert both.accept(op) == expected
    assert both.now.take_id == (op.id if expected.accepted else None)
    assert both.accept(op) == expected
    assert len(both.stage.fake.submits) == 1

    if change != "nothing" and not expected.accepted:
        both.undo()
        assert both.now.join.dependency_digest == ticket.dependency_digest
        decision = both.accept(op)
        assert (decision.accepted, both.now.take_id, both.now.join.stale) == (True, op.id, False)
        assert len(both.stage.fake.submits) == 1


# Row 36


@pytest.mark.parametrize("decision", ["clean_cut", "keep_independent"])
def test_a_late_take_does_not_undo_her_decision(both, decision):
    op = both.submit()
    both.decide(decision)
    both.stage.drain()
    late = both.accept(op)
    assert (late.accepted, late.stale, both.now.take_id) == (False, False, None)
    assert both.now.decision == decision
    assert both.accept(op, chosen=True).accepted
    assert both.now.take_id == op.id


def test_a_late_take_does_not_replace_another_take(both):
    first, second = both.submit("take-1"), both.submit("take-2")
    both.stage.drain()
    assert both.accept(second).accepted
    late = both.accept(first)
    assert (late.accepted, late.replaced, both.now.take_id) == (False, False, second.id)
    picked = both.accept(first, chosen=True)
    assert (picked.accepted, picked.replaced, both.now.take_id) == (True, True, first.id)


def test_a_replacement_she_asked_for_takes_the_place_of_the_old_take(both):
    old = both.submit("take-1")
    both.stage.drain()
    both.accept(old)
    crop(both)
    both.save()
    assert both.now.join.stale and both.now.take_id == old.id  # still shown until she decides
    both.decide("quote_replacement")
    assert both.now.join.stale and len(both.stage.fake.submits) == 1
    assert not both.accept(old, chosen=True).accepted  # its pictures are not these
    both.store.set_framing("b", None)
    both.save()
    new = both.submit("take-2")
    both.stage.drain()
    assert both.accept(new).replaced
    assert (both.now.take_id, both.now.decision, both.now.join.stale) == (new.id, None, False)


def test_a_clean_cut_drops_the_take_and_undo_brings_it_back(both):
    op = both.submit()
    both.stage.drain()
    both.accept(op)
    both.decide("clean_cut")
    assert both.now.take_id is None
    both.undo_version = both.now.earlier_versions[-1]
    both.now = saved.restore_join(
        both.stage.db, **both.at, version=both.undo_version, expected_version=both.now.version
    )
    assert both.now.take_id == op.id
    assert len(both.stage.fake.submits) == 1


def test_a_removed_join_keeps_its_ranges_and_takes_no_result(both):
    op = both.submit()
    before = both.now.version
    removed = saved.remove_join(both.stage.db, **both.at, expected_version=before)
    assert (removed.start_range, removed.end_range) == ((0.0, 1.2), (0.0, 1.2))
    assert saved.list_joins(both.stage.db, **both.where) == []
    both.stage.drain()
    assert not both.accept(op).accepted and not both.accept(op, chosen=True).accepted
    with pytest.raises(saved.JoinRefused) as refused:
        both.submit("take-2")
    assert refused.value.code == "join_removed"
    saved.restore_join(both.stage.db, **both.at, version=before, expected_version=both.now.version)
    assert both.accept(op).accepted
    assert [join.take_id for join in saved.list_joins(both.stage.db, **both.where)] == [op.id]


def test_the_same_join_reuses_its_take_without_paying(both):
    op = both.submit()
    both.stage.drain()
    quote = saved.quote_join_take(both.load(), **ASK)
    found = jobs.find_admitted_take(both.stage.db, **both.where, input_digest=quote.input_digest)
    assert found.id == op.id
    loop = Both(both.stage, both.tmp_path)  # another join of the same pictures
    with pytest.raises(saved.JoinRefused) as refused:
        loop.accept(found)
    assert refused.value.code == "take_of_another_join"
    assert loop.accept(found, chosen=True).accepted
    assert len(both.stage.fake.submits) == 1 and len(both.stage.ledger()) == 1


def test_an_unfinished_take_is_not_used(both):
    op = both.submit()
    with pytest.raises(saved.JoinRefused) as refused:
        both.accept(op)
    assert refused.value.code == "take_not_ready"


def test_a_changed_join_is_not_bought_for_an_old_quote(both):
    version = both.now.version
    op = both.submit("take-1")
    crop(both)
    both.save()
    with pytest.raises(saved.JoinRefused) as refused:
        both.submit("take-2", version=version)
    assert refused.value.code == "join_changed"
    assert len(both.stage.fake.submits) == 1
    # A repeated tap still finds its take, once the pictures are the approved ones.
    both.undo()
    assert both.submit("take-1", version=version).id == op.id
    assert len(both.stage.fake.submits) == 1


# Row 37


def test_an_old_version_cannot_overwrite_a_newer_one(both):
    crop(both)
    both.save()
    calls = {
        "save": lambda: saved.save_join(
            both.stage.db, **both.where, join=both.now.join, expected_version=1
        ),
        "a new one": lambda: saved.save_join(
            both.stage.db, **both.where, join=both.now.join, expected_version=None
        ),
        "decide": lambda: saved.decide_join(
            both.stage.db, **both.at, decision="clean_cut", expected_version=1
        ),
        "remove": lambda: saved.remove_join(both.stage.db, **both.at, expected_version=1),
        "restore": lambda: saved.restore_join(
            both.stage.db, **both.at, version=1, expected_version=1
        ),
    }
    for name, call in calls.items():
        with pytest.raises(saved.JoinRefused) as refused:
            call()
        assert refused.value.code == "join_changed", name
    assert both.load() == both.now


@pytest.mark.parametrize("first", [True, False])
def test_two_saves_at_once_keep_one(both, monkeypatch, first):
    """Both read the same state, then both store their pictures, then both write."""
    crop(both)
    join = both.store.get_join(str(both.id))
    if first:
        join = replace(join, join_id=str(uuid.uuid4()))
    ready, store = threading.Barrier(2), saved._store

    def together(folder, frame):
        picture = store(folder, frame)
        if frame is join.end:
            ready.wait(timeout=20)
        return picture

    monkeypatch.setattr(saved, "_store", together)
    outcomes = []

    def save():
        with Session(sync_engine) as db:
            try:
                kept = saved.save_join(
                    db, **both.where, join=join, expected_version=None if first else 1
                )
                outcomes.append(kept.version)
            except saved.JoinRefused as exc:
                outcomes.append(exc.code)

    threads = [threading.Thread(target=save) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes, key=str) == [1 if first else 2, "join_changed"]


def test_a_stranger_reaches_no_join(both):
    other = PlanItem(content_plan_id=both.stage.item.content_plan_id, position=1, idea="other")
    both.stage.db.add(other)
    both.stage.db.commit()
    elsewhere = {**both.at, "item_id": other.id}
    with pytest.raises(saved.JoinRefused) as refused:
        saved.load_join(both.stage.db, **elsewhere)
    assert refused.value.code == "join_not_found"
    with pytest.raises(saved.JoinRefused):
        saved.save_join(
            both.stage.db,
            owner_id=both.stage.user.id,
            item_id=other.id,
            join=both.now.join,
            expected_version=1,
        )
    with pytest.raises(ValueError, match="not found"):
        saved.load_join(both.stage.db, **{**both.at, "owner_id": uuid.uuid4()})


def test_a_picture_that_is_not_the_named_frame_is_not_kept(both):
    join = both.store.get_join(str(both.id))
    lying = replace(join, join_id=str(uuid.uuid4()), start=replace(join.start, pixel_hash="0" * 64))
    with pytest.raises(saved.JoinRefused) as refused:
        saved.save_join(both.stage.db, **both.where, join=lying, expected_version=None)
    assert refused.value.code == "frame_changed"


# Row 39


@pytest.mark.parametrize("deleted", ["plan_items", "content_plans", "users"])
def test_a_deleted_post_queues_the_frames_of_its_joins(both, deleted):
    row_id = {
        "plan_items": both.stage.item.id,
        "content_plans": both.stage.item.content_plan_id,
        "users": both.stage.user.id,
    }[deleted]
    folder = f"users/{both.stage.user.id}/plan/{both.stage.item.id}/pool/{both.id}/"
    both.stage.delete_row(deleted, row_id)
    both.stage.db.expire_all()
    assert both.stage.db.get(EffectJoin, both.id) is None
    queued = both.stage.db.scalar(
        select(JobStorageDeletion).where(JobStorageDeletion.job_id == both.id)
    )
    assert queued.object_prefixes == [folder]


def test_a_post_deleted_while_frames_are_stored_leaves_no_file(both, monkeypatch):
    join = replace(both.store.get_join(str(both.id)), join_id=str(uuid.uuid4()))
    store = saved._store

    def then_delete(folder, frame):
        picture = store(folder, frame)
        if frame is join.end:
            both.stage.delete_row("plan_items", both.stage.item.id)
        return picture

    monkeypatch.setattr(saved, "_store", then_delete)
    with pytest.raises(saved.JoinRefused) as refused:
        saved.save_join(both.stage.db, **both.where, join=join, expected_version=None)
    assert refused.value.code == "join_not_found"
    assert not [path for path in both.stage.objects if join.join_id in path]
