"""Chat and the Save hold a scene to one rule, and a closed gate offers no scene (KRI-1731).

A scene is a full-screen card. The Save (`overlay_apply.validate_fullscreen_constraints`) refuses a
full-screen card whose window overlaps any other card; the chat compiler checked full-screen cards
only against each other, so chat wrote drafts the Save then refused. The thread capability read
only the account switch, so with the full-screen video card gate closed the app still drew the
scene card and the open route answered 502.

Everything here runs the real paths: a real scene render and admission (only the encoder stands
in), the chat's own parser and compiler, the real Save (`prepare_editor_commit`), the scene set
routes with the provider replayed. No model is called.

Failure list (written before the code; each row is a test below):

  R1  chat `add_overlay` of a scene over a card on top of the video: the compile wrote the draft
      and the Save refused it (422 "That would overlap a full-screen moment"). Chat must refuse it
      in the Save's own words and write nothing.
  R2  one rule: over a sweep of windows before, over, touching and after the card on top, every
      window chat accepts the Save accepts, and every window chat refuses the Save refuses.
  R3  a scene that starts where the card ends (or ends where it starts) is legal on both sides.
  R4  chat moves the card on top into a placed scene's window (`patch_overlay`): refused like R1.
  R5  an edit that already carries a pair the Save refuses (a draft written before this fix) is
      not frozen: chat may still move the card away, and the Save then accepts the draft.
  R6  the scene set's own placement (`scene_placement.place`) refuses the same window by the same
      rule: `placement_refused`, no draft revision written.
  G1  the full-screen card gate or the video card gate closed (account switch on): the capability
      says no scenes (the app then draws no scene card and no scene change in the editor), every
      scene route answers 404 rather than 502, the server queues and opens no set, and chat is
      offered no scene.
  G2  both gates open: the capability says scenes, as before.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend
from app.models import CreatorEditDraft
from app.routes import creation_threads as threads_routes
from app.services import generated_overlay_pool, scene_placement
from app.services.client_protocol import (
    SCENE_SETS_FEATURE,
    clear_request_context,
    set_client_features,
)
from app.services.kria_editor_ops import KriaEditorOpError, compile_editor_ops
from app.services.scene_set_open import open_server_set
from app.tasks import scene_sets as scene_set_tasks
from tests.e2e_suggestions.test_r9_place_generated_image import (
    commit,
    load_job,
    parse,
    pool_rows,
    projected_variant,
    snapshot_with,
)
from tests.e2e_suggestions.test_scene_place_fullscreen import (
    add_scene,
    make_scene,
    scene_card,
    talking,  # noqa: F401 - the fixture
)
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

SAVE_REFUSAL = "overlap a full-screen moment"
# The test edit (`phone_job`): a 10 s take with one photo on top of the video at 1-3 s.
ON_TOP = (1.0, 3.0)


def chat(seeded, ops, base=None):  # noqa: ANN001, ANN201
    """The cards after chat's own parser and compiler ran ``ops`` on the edit (or on ``base``)."""
    job = load_job(seeded)
    rows = pool_rows(seeded)
    snapshot = snapshot_with(job, rows)
    parsed = [parse(op, snapshot) for op in ops]
    assert all(p is not None for p in parsed), parsed
    compiled = compile_editor_ops(
        job,
        base if base is not None else projected_variant(job),
        parsed,
        pool_assets=generated_overlay_pool.pool_by_asset_id(rows),
    )
    return compiled.payload.media_overlays


def save_accepts(seeded, cards) -> bool:  # noqa: ANN001
    """The real Save's verdict on a draft that posts ``cards``."""
    try:
        commit(load_job(seeded), seeded, media_overlays=[dict(c) for c in cards])
    except HTTPException as refused:
        assert refused.status_code == 422, refused.detail
        assert SAVE_REFUSAL in str(refused.detail), refused.detail
        return False
    return True


def on_top_card(seeded):  # noqa: ANN001, ANN201
    (card,) = projected_variant(load_job(seeded))["media_overlays"]
    assert (card["display_mode"], card["start_s"], card["end_s"]) == ("pip", *ON_TOP)
    return card


def scene_alone(seeded, scene, start, end):  # noqa: ANN001, ANN201
    """The card chat makes for ``scene`` at ``start``..``end``, made on the edit without the card
    on top (so nothing can refuse it): what a draft would post next to that card."""
    base = projected_variant(load_job(seeded))
    base["media_overlays"] = []
    return scene_card(chat(seeded, [add_scene(scene, start, end)], base=base), scene)


# ── R1 ─────────────────────────────────────────────────────────────────────────────


def test_r1_chat_refuses_a_scene_over_a_card_on_top_in_the_saves_words(talking):  # noqa: ANN001, F811
    scene = make_scene(talking)
    card = on_top_card(talking)
    assert not save_accepts(talking, [card, scene_alone(talking, scene, 2.0, 5.0)]), (
        "the Save refuses a scene over the card on top"
    )
    with pytest.raises(KriaEditorOpError, match=SAVE_REFUSAL):
        chat(talking, [add_scene(scene, 2.0, 5.0)])


# ── R2 / R3 ────────────────────────────────────────────────────────────────────────


def test_r2_r3_chat_and_the_save_agree_on_every_window(talking):  # noqa: ANN001, F811
    scene = make_scene(talking)
    card = on_top_card(talking)
    windows = [
        (0.0, 0.5),  # before
        (0.0, 1.0),  # ends where the card starts (R3)
        (0.5, 1.5),  # into its start
        (0.5, 4.5),  # around it
        (1.0, 3.0),  # exactly on it
        (1.5, 2.5),  # inside it
        (2.9, 3.4),  # over its end
        (3.0, 7.0),  # starts where it ends (R3)
        (4.0, 8.0),  # after
        (6.0, 9.5),  # well after
    ]
    verdicts = {}
    for start, end in windows:
        try:
            chat(talking, [add_scene(scene, start, end)])
            chat_ok = True
        except KriaEditorOpError as refused:
            assert SAVE_REFUSAL in str(refused), refused
            chat_ok = False
        save_ok = save_accepts(talking, [card, scene_alone(talking, scene, start, end)])
        verdicts[(start, end)] = (chat_ok, save_ok)
    assert {w: v for w, v in verdicts.items() if v[0] != v[1]} == {}, (
        "chat (first) and the Save (second) disagree on these windows"
    )
    assert verdicts[(0.0, 1.0)] == verdicts[(3.0, 7.0)] == (True, True), "touching is legal"
    assert verdicts[(1.5, 2.5)] == (False, False)


# ── R4 ─────────────────────────────────────────────────────────────────────────────


def test_r4_chat_refuses_moving_the_card_on_top_under_a_scene(talking):  # noqa: ANN001, F811
    scene = make_scene(talking)
    placed = chat(talking, [add_scene(scene, 5.0, 9.0)])
    assert save_accepts(talking, placed), "a scene clear of the card is fine"
    move = {"op": "patch_overlay", "overlay_index": 0, "patch": {"start_s": 6.0, "end_s": 7.0}}
    with pytest.raises(KriaEditorOpError, match=SAVE_REFUSAL):
        chat(talking, [add_scene(scene, 5.0, 9.0), move])


# ── R5 ─────────────────────────────────────────────────────────────────────────────


def test_r5_a_draft_that_already_breaks_the_rule_can_still_be_fixed(talking):  # noqa: ANN001, F811
    scene = make_scene(talking)
    card = on_top_card(talking)
    stale = {**scene_alone(talking, scene, 5.0, 9.0), "start_s": 2.0, "end_s": 6.0}
    base = projected_variant(load_job(talking))
    base["media_overlays"] = [card, stale]
    assert not save_accepts(talking, base["media_overlays"]), "a draft written before the fix"
    move = {"op": "patch_overlay", "overlay_index": 0, "patch": {"start_s": 7.0, "end_s": 8.0}}
    fixed = chat(talking, [move], base=base)
    assert save_accepts(talking, fixed)


# ── R6 ─────────────────────────────────────────────────────────────────────────────


def test_r6_the_scene_sets_placement_refuses_the_same_window(talking):  # noqa: ANN001, F811
    scene = make_scene(talking)

    def revisions() -> int:
        with sync_session() as db:
            return db.scalar(
                select(func.count()).where(CreatorEditDraft.item_id == talking.item_id)
            )

    before = revisions()
    with sync_session() as db, pytest.raises(scene_placement.PlacementRefused) as refused:
        scene_placement.place(
            db, talking.user_id, talking.item_id, asset_id=scene, start_s=2.0, end_s=5.0
        )
    assert refused.value.code == "placement_refused"
    assert SAVE_REFUSAL in str(refused.value)
    assert revisions() == before, "nothing is written"
    with sync_session() as db:
        card_id = scene_placement.place(
            db, talking.user_id, talking.item_id, asset_id=scene, start_s=5.0, end_s=9.0
        )
    assert isinstance(card_id, str) and revisions() == before + 1


# ── G1 / G2 ────────────────────────────────────────────────────────────────────────


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


async def offered(world) -> bool:  # noqa: ANN001
    set_client_features(SCENE_SETS_FEATURE)
    caps = await threads_routes.capabilities(
        SimpleNamespace(id=world.user_id), native_client=True, client_protocol=chain.PROTOCOL
    )
    return caps["scene_sets"]


CLOSED_GATES = {
    "full-screen cards": "phone_subtitled_fullscreen_overlays_enabled",
    "video cards": "phone_subtitled_video_overlays_enabled",
}


@pytest.mark.parametrize("gate", CLOSED_GATES.values(), ids=list(CLOSED_GATES))
async def test_g1_a_closed_card_gate_offers_no_scene_anywhere(world, monkeypatch, gate):  # noqa: ANN001
    assert settings.generated_scenes_for(world.user_id), "the account switch stays on"
    monkeypatch.setattr(settings, gate, False)

    assert await offered(world) is False, "the app draws no scene card"
    set_id = uuid.uuid4()
    with pytest.raises(HTTPException) as refused:
        await chain.open_set(world, set_id)
    assert refused.value.status_code == 404, "unavailable, not a server error"
    for route in (chain.pick(world, set_id), chain.make(world, set_id, uuid.uuid4())):
        with pytest.raises(HTTPException) as closed:
            await route
        assert closed.value.status_code == 404

    queued = []
    monkeypatch.setattr(
        scene_set_tasks.open_server_scene_set, "apply_async", lambda **kw: queued.append(kw)
    )
    monkeypatch.setattr(
        scene_set_tasks.open_planned_scene_set, "apply_async", lambda **kw: queued.append(kw)
    )
    assert not scene_set_tasks.enqueue_server_scene_set(world.thread_id, creator_id=world.user_id)
    assert not scene_set_tasks.enqueue_planned_scene_set(world.thread_id, creator_id=world.user_id)
    assert queued == []
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "off"
    assert world.replay.proposer_prompts == [], "no model is asked"

    with sync_session() as db:
        assert generated_overlay_pool.load_pool_sync(db, world.item_id, world.user_id) == []


async def test_g2_open_gates_offer_scenes(world):  # noqa: ANN001
    assert await offered(world) is True
