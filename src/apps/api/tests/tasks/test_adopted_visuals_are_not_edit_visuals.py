"""A Visual adopted as a Talking take is footage, so no edit reader counts it as a Visual.

KRI-1340: the planner's manifest rows drop a Visuals video the server attached as a take
(`without_adopted`). The dispatch gate and the unified worker read the pool again, and used to
list it too: a clip-only lane refused the project over a "Visual" that was the creator's own
take, and the unified montage placed the same bytes twice.

Failure modes written first:

* the dispatch gate (`_v2_visuals_refusal`) refuses a project whose only row is an adopted take;
* the worker's rows (`edit_visual_rows`) carry the adopted take as a Visual;
* the three readers disagree on one pool (planner snapshot rule, gate, worker);
* a Visuals video nobody adopted stops counting (negative control: the gate still refuses it).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.visual_talking_takes import without_adopted
from app.tasks import content_plan_build as cpb
from app.tasks import generative_build as gb

ADOPTED = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
KEPT_VIDEO = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
PHOTO = uuid.UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
TAKES = [{"media_id": "take-1", "pool_source": {"asset_id": str(ADOPTED)}}]


def _row(row_id: uuid.UUID, kind: str) -> SimpleNamespace:
    return SimpleNamespace(id=row_id, kind=kind, status="ready", gcs_path=f"pool/{row_id}")


def _gate_session(rows: list[SimpleNamespace]) -> Mock:
    session = Mock()
    session.execute.return_value.all.return_value = rows
    return session


def _worker_db(item_clips: list, rows: list[SimpleNamespace]) -> Mock:
    db = Mock()
    db.get.return_value = SimpleNamespace(clip_assignments=item_clips)
    return db


def test_the_gate_does_not_refuse_a_project_over_an_adopted_take() -> None:
    item = SimpleNamespace(id=uuid.uuid4(), clip_assignments=TAKES)

    refusal = cpb._v2_visuals_refusal(
        _gate_session([_row(ADOPTED, "video")]), item, None, unified_phone_montage=False
    )

    assert refusal is None


def test_the_gate_still_refuses_a_video_nobody_adopted() -> None:
    item = SimpleNamespace(id=uuid.uuid4(), clip_assignments=TAKES)

    refusal = cpb._v2_visuals_refusal(
        _gate_session([_row(KEPT_VIDEO, "video")]), item, None, unified_phone_montage=False
    )

    assert refusal == "guided_edit_bypass_unsafe"


def test_the_worker_does_not_place_an_adopted_take_as_a_visual(monkeypatch) -> None:
    rows = [_row(ADOPTED, "video"), _row(PHOTO, "image")]
    monkeypatch.setattr(gb, "ready_visual_rows", lambda *_a, **_k: rows)

    placed = gb.edit_visual_rows(
        _worker_db(TAKES, rows),
        plan_item_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        strategy={},
        brief=None,
    )

    assert [row.id for row in placed] == [PHOTO]


@pytest.mark.parametrize("clip_assignments", [TAKES, [], None])
def test_the_planner_the_gate_and_the_worker_agree_on_one_pool(
    monkeypatch, clip_assignments
) -> None:
    rows = [_row(ADOPTED, "video"), _row(KEPT_VIDEO, "video"), _row(PHOTO, "image")]
    monkeypatch.setattr(gb, "ready_visual_rows", lambda *_a, **_k: rows)
    item = SimpleNamespace(id=uuid.uuid4(), clip_assignments=clip_assignments)

    planner = {row.id for row in without_adopted(rows, clip_assignments)}
    gate = {
        row.id
        for row in cpb._edit_asset_rows(_gate_session(rows), item, None, None, statuses=("ready",))
    }
    worker = {
        row.id
        for row in gb.edit_visual_rows(
            _worker_db(clip_assignments, rows),
            plan_item_id=item.id,
            user_id=uuid.uuid4(),
            strategy={},
            brief=None,
        )
    }

    from app.kria.turn_visuals import edit_pool_rows

    assert gate == worker == planner
    assert edit_pool_rows(rows, clip_assignments=clip_assignments, strategy={}, brief=None) == [
        row for row in rows if row.id in planner
    ]
