"""A file only a draft names is not deleted (KRI-1817), on real Postgres through the real routes.

What can go wrong, written before the code. Today every check reads the saved video only.

D1  The creator placed a clip and has not saved: deleting the Visual takes the file out from
    under the card the editor shows.
D2  A take was replaced and only the revision before names it: the storage sweep empties its
    folder and Undo brings back a card with no file.
D3  The same for a revision an approval still holds.
D4  A delete that stopped halfway is finished by the maintenance sweep, after the creator placed
    the file again.
D5  A file nobody can reach any more is never deleted (a leak): once no kept draft names it, the
    same queued cleanup must empty the folder.
D6  Another creator's draft holds this creator's file.
D7  A draft on an older render, which no reader shows, blocks the creator's own delete.
D8  The creator removed the card and then deletes the file: refusing because Undo still names it
    is new behaviour, so it waits for the switch.
D9  A clip taken out of the timeline stays in its lane marked ``removed``. That row shows nothing,
    so it must not hold the Visual.
D10 The sweep holds the creator's media lock while it reads drafts. Reading each body once per file
    makes a large project delete hold it for half a minute.
D11 With the switch off, only the open draft can refuse a delete, so no other body is loaded.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import event, select, update

from app.config import settings
from app.database import sync_engine, sync_session
from app.models import CreatorAgentApproval, CreatorEditDraft, PlanItemAsset
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.services.scene_harness import require_test_database

require_test_database()


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=3)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch)
    phone.allow_editing(monkeypatch)
    phone.stock_photo(built)
    built.store = phone.bucket(monkeypatch)
    yield built
    cutaway_chain.finish(built)


def _forget_history(world, *, keep_head: bool) -> None:  # noqa: ANN001
    """What `prune_kria_drafts` does to bodies past their retention."""
    with sync_session() as db:
        db.execute(
            update(CreatorEditDraft)
            .where(
                CreatorEditDraft.item_id == world.edit.item_id,
                CreatorEditDraft.is_head.is_(False) if keep_head else True,
            )
            .values(snapshot_json=None)
        )
        db.commit()


def test_d1_a_visual_the_unsaved_draft_shows_is_not_deleted(world):
    world.make()
    (operation,) = world.operations()
    refused = phone.delete_visual(world, operation.asset_id)
    assert refused.status_code == 409, refused.text
    assert operation.output_path in world.store.objects
    assert [v.status for v in world.visuals() if v.id == operation.asset_id] == ["ready"]


def test_d2_d5_a_take_only_undo_can_reach_outlives_its_row_until_undo_lets_go(world):
    first = world.make()
    world.another(first["cutaway_id"])
    before, after = world.operations()
    assert [c["src_gcs_path"] for c in world.cards()] == [after.output_path]

    assert phone.sweep_take_folder(before.id) == "pending"
    assert before.output_path in world.store.objects
    assert before.original_path not in world.store.objects  # no draft names fal's own file

    _forget_history(world, keep_head=True)
    assert phone.sweep_again(before.id) == "completed"
    assert before.output_path not in world.store.objects
    assert after.output_path in world.store.objects


def test_d4_a_half_finished_delete_leaves_a_file_the_draft_shows_again(world, monkeypatch):
    from celery.app.task import Task

    from app.tasks.maintenance import reconcile_stale_pool_assets

    monkeypatch.setattr(Task, "apply_async", lambda *_args, **_options: None)
    world.make()
    (operation,) = world.operations()
    with sync_session() as db:
        asset = db.get(PlanItemAsset, operation.asset_id)
        asset.analysis = {**(asset.analysis or {}), "_pool_cleanup_previous_status": "ready"}
        asset.status = "cleanup_pending"
        db.commit()
    reconcile_stale_pool_assets()
    assert operation.output_path in world.store.objects
    assert [v.status for v in world.visuals() if v.id == operation.asset_id] == ["ready"]


def test_d6_only_the_owners_drafts_hold_a_file(world):
    from app.tasks.account_lifecycle import _guard_project_storage_targets

    world.make()
    (operation,) = world.operations()
    with _guard_project_storage_targets([operation.output_path], []) as (paths, _, held):
        assert paths == [] and operation.output_path in held
    foreign = operation.output_path.replace(str(world.edit.user_id), str(uuid.uuid4()))
    with _guard_project_storage_targets([foreign], []) as (paths, _, held):
        assert paths == [foreign] and foreign not in held


def test_d7_a_draft_no_reader_shows_does_not_block_a_delete(world):
    world.make()
    (operation,) = world.operations()
    world.set_variant(render_generation_id="a-later-render")
    assert phone.delete_visual(world, operation.asset_id).status_code == 200
    assert operation.output_path not in world.store.objects


@pytest.mark.parametrize("held", [False, True])
def test_d8_a_visual_only_undo_names_is_held_behind_the_switch(world, monkeypatch, held):
    monkeypatch.setattr(settings, "effect_groups_enabled", held)
    monkeypatch.setattr(settings, "effect_groups_user_ids", [str(world.edit.user_id)])
    card = world.make()
    world.undo(card)
    assert world.cards() == []
    (operation,) = world.operations()
    answer = phone.delete_visual(world, operation.asset_id)
    assert answer.status_code == (409 if held else 200), answer.text
    assert (operation.output_path in world.store.objects) is held


def test_d3_a_revision_an_approval_holds_keeps_its_files(world):
    from app.tasks.kria_runtime import prune_kria_drafts

    first = world.make()
    world.another(first["cutaway_id"])
    before, _ = world.operations()
    with sync_session() as db:
        shown = db.scalars(
            select(CreatorEditDraft)
            .where(CreatorEditDraft.item_id == world.edit.item_id)
            .order_by(CreatorEditDraft.draft_revision)
        ).all()
        held = next(row for row in shown if before.output_path in str(row.snapshot_json))
        phone.approve(db, world, held)
        db.execute(
            update(CreatorEditDraft)
            .where(CreatorEditDraft.item_id == world.edit.item_id)
            .values(created_at=held.created_at.replace(year=held.created_at.year - 1))
        )
        db.commit()
    prune_kria_drafts.run()
    assert phone.sweep_take_folder(before.id) == "pending"
    assert before.output_path in world.store.objects
    with sync_session() as db:
        db.query(CreatorAgentApproval).filter_by(thread_id=world.edit.thread_id).delete()
        db.commit()
    prune_kria_drafts.run()
    assert phone.sweep_again(before.id) == "completed"
    assert before.output_path not in world.store.objects


@pytest.mark.parametrize("held", [False, True])
def test_d9_a_clip_marked_removed_does_not_show_its_visual(world, monkeypatch, held):
    monkeypatch.setattr(settings, "effect_groups_enabled", held)
    monkeypatch.setattr(settings, "effect_groups_user_ids", [str(world.edit.user_id)])
    world.undo(world.make())
    (operation,) = world.operations()
    with sync_session() as db:
        head = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.edit.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        row = {
            "slot_id": "gone",
            "asset_id": str(operation.asset_id),
            "source_gcs_path": operation.output_path,
            "removed": True,
        }
        body = dict(head.snapshot_json)
        body["editor_payload"] = {**body["editor_payload"], "timeline_slots": [row]}
        head.snapshot_json = body
        db.commit()
    answer = phone.delete_visual(world, operation.asset_id)
    assert answer.status_code == (409 if held else 200), answer.text


def _statements(run) -> list[tuple[str, object]]:  # noqa: ANN001
    seen: list[tuple[str, object]] = []

    def note(_conn, _cursor, statement, parameters, *_rest) -> None:  # noqa: ANN001, ANN002
        seen.append((statement, parameters))

    event.listen(sync_engine, "before_cursor_execute", note)
    try:
        run()
    finally:
        event.remove(sync_engine, "before_cursor_execute", note)
    return seen


def test_d10_the_sweep_reads_each_draft_once_however_many_files(world):
    from app.tasks.account_lifecycle import _guard_project_storage_targets

    world.make()
    (operation,) = world.operations()
    folder = operation.output_path.rsplit("/", 1)[0]
    targets = [operation.output_path, *(f"{folder}/{uuid.uuid4()}.mp4" for _ in range(20))]

    def sweep() -> None:
        with _guard_project_storage_targets(targets, []) as (_, _, held):
            assert operation.output_path in held

    reads = [read for read in _statements(sweep) if "creator_edit_drafts" in read[0]]
    assert len(reads) == 1
    # What Postgres runs, not what was sent: without the fence it converts the body per file.
    with sync_engine.connect() as connection:
        plan = connection.exec_driver_sql(f"EXPLAIN (VERBOSE) {reads[0][0]}", reads[0][1])
        steps = "\n".join(row[0] for row in plan)
    assert steps.count("snapshot_json)::text") == 1, steps


@pytest.mark.parametrize("on", [False, True])
def test_d11_only_the_open_draft_is_read_with_the_switch_off(world, monkeypatch, on):
    from app.services.draft_media_refs import item_drafts_mentioning

    monkeypatch.setattr(settings, "effect_groups_enabled", on)
    monkeypatch.setattr(settings, "effect_groups_user_ids", [str(world.edit.user_id)])
    world.make()
    world.make("3 games in a row")
    operation = world.operations()[0]
    visual = {"asset_id": str(operation.asset_id), "gcs_path": operation.output_path}
    with sync_session() as db:
        found = db.scalars(
            item_drafts_mentioning(world.edit.item_id, world.edit.user_id, **visual)
        ).all()
        assert found[0].is_head
        assert (len(found) > 1) is on
