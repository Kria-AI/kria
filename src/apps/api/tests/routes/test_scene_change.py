"""KRI-1713: change a made scene (Edit prompt, Try again, Edit words), through the real routes on
real Postgres. The failure list is the docstring of ``app/kria/scene_change.py`` (C1 to C21); each
test names the rows it runs. C21 runs in ``tests/routes/test_scene_frames_make.py``, which replays
remakes. Driver: ``tests/kria/scene_change_chain.py``.
"""

from __future__ import annotations

import asyncio
import copy
import shutil
import threading
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentTurn,
    CreatorEditDraft,
    GeneratedMediaOperation,
    Job,
)
from app.services import generated_overlay_pool
from app.services.client_protocol import clear_request_context
from app.services.scene_set_open import open_server_set
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


async def test_c1_c3_c4_c11_the_chain(world):
    report = await cc.run_done_when(world)
    failed = [c for c in report["checks"] if not c["ok"]]
    assert not failed, failed


def _words(text: str, key: str = "nodes.0.text") -> dict:
    return {"kind": "words", "words": [{"key": key, "text": text}]}


def _changes(world, card_id):  # noqa: ANN001, ANN202
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id)
        for rec in thread.state[scene_set.STATE_KEY].values():
            for row in rec["scenes"]:
                if row.get("placement_id") == card_id:
                    return row.get("changes") or []
    return []


def _edit_card(world, card_id, **values):  # noqa: ANN001, ANN003, ANN202
    """The creator's own editor change to the card, as the draft head holds it."""
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft)
            .where(CreatorEditDraft.item_id == world.item_id, CreatorEditDraft.is_head.is_(True))
            .with_for_update()
        )
        snapshot = copy.deepcopy(draft.snapshot_json)
        cards = snapshot["editor_payload"]["media_overlays"]
        if values.get("removed"):
            cards[:] = [c for c in cards if c["id"] != card_id]
        else:
            next(c for c in cards if c["id"] == card_id).update(values)
        draft.snapshot_json = snapshot
        db.commit()


# ── C2 ─────────────────────────────────────────────────────────────────────────────


async def test_c2_c17_try_again_keeps_kria_s_line_and_its_repair_is_told_the_earlier_scene(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(2, None)])
    assert "40 shots" not in cc.shown(scene.operation_id)
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    again = cc.by_card(view, scene.placement_id)
    assert again.change.state == "ready" and again.operation_id != scene.operation_id
    # Refused for the invented figure, repaired once, then her own words: never "40 shots".
    assert len(world.replay.designer_payloads) == before + 2
    assert world.replay.designer_models == ["claude-opus-5-5"] * (before + 2)
    assert "40 shots" not in cc.shown(again.operation_id)
    assert _changes(world, scene.placement_id)[-1]["prompt_by_creator"] is False
    first, repair = world.replay.designer_payloads[before:]
    assert "repair" in repair and repair["try_again"] == first["try_again"]
    assert repair["untrusted"]["earlier_words"] == cc.shown(scene.operation_id)


# ── C17 to C20 ─────────────────────────────────────────────────────────────────────


def _told(payload: dict) -> tuple[dict | None, list[str] | None]:
    """What a designer request says of the earlier scene: its description, and its words."""
    earlier = (payload.get("try_again") or {}).get("earlier")
    return earlier, payload["untrusted"].get("earlier_words")


async def test_c17_try_again_tells_the_designer_the_scene_it_replaces(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    window = [cc.card(world, scene.placement_id)[k] for k in ("start_s", "end_s")]
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    (payload,) = world.replay.designer_payloads[before:]
    # The placed scene is one line of her words on a solid background.
    assert _told(payload) == ({"background": "solid", "kinds": ["text"]}, ["3 wins in a row"])
    assert payload["try_again"]["ask"]
    assert payload["untrusted"]["prompt"] == scene.prompt
    assert payload["untrusted"]["passage"]["text"].startswith("We won 3 games in a row")
    again = cc.by_card(view, scene.placement_id)
    assert again.change.state == "ready" and again.operation_id != scene.operation_id
    card = cc.card(world, scene.placement_id)
    assert [card["start_s"], card["end_s"]] == window
    assert card["src_gcs_path"] == cc.operation(again.operation_id).output_path


WON_3 = chain.cite("3", "passage", "We won 3 games in a row")


async def test_c18_only_edit_prompt_receives_the_previous_design_as_context(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    made = list(world.replay.designer_payloads)
    world.replay.designs["Three ticks"] = chain.scene_answer("3 wins", facts=[WON_3])
    view = await cc.changed(
        world,
        scene.placement_id,
        uuid.uuid4(),
        kind="prompt",
        operation_id=scene.operation_id,
        prompt="Three ticks",
    )
    assert cc.by_card(view, scene.placement_id).change.state == "ready"
    edited = world.replay.designer_payloads[len(made) :]
    assert [p["untrusted"]["prompt"] for p in edited] == ["Three ticks"]
    assert all("previous_scene" not in p["untrusted"] for p in made)
    assert edited[0]["untrusted"]["previous_prompt"] == scene.prompt
    assert (
        edited[0]["untrusted"]["previous_scene"]["nodes"][0]["text"]
        == cc.shown(scene.operation_id)[0]
    )
    for payload in made + edited:
        assert "try_again" not in payload and "earlier_words" not in payload["untrusted"]
    designs = [op.request_metadata["frame_check"]["design"] for op in chain.operations(world)]
    assert len(designs) == 2 and all("earlier" not in design for design in designs)


@pytest.mark.parametrize("unreadable", [{"version": 0}, "empty"])
async def test_c19_a_scene_whose_document_cannot_be_read_is_tried_again_as_before(
    world, unreadable
):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    with sync_session() as db:
        op = db.get(GeneratedMediaOperation, uuid.UUID(scene.operation_id))
        op.scene_doc = {} if unreadable == "empty" else {**op.scene_doc, **unreadable}
        db.commit()
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    (payload,) = world.replay.designer_payloads[before:]
    assert _told(payload) == (None, None) and "try_again" not in payload
    assert cc.by_card(view, scene.placement_id).change.state == "ready"


async def test_c20_a_second_try_again_is_told_the_scene_the_card_shows_now(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    world.replay.designs[scene.prompt] = chain.scene_answer("3 wins", "in a row", facts=[WON_3])
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    middle = cc.by_card(view, scene.placement_id)
    assert cc.shown(middle.operation_id) == ["3 wins", "in a row"]
    before = len(world.replay.designer_payloads)
    await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=middle.operation_id
    )
    (payload,) = world.replay.designer_payloads[before:]
    assert _told(payload) == (
        {"background": "solid", "kinds": ["text", "text"]},
        ["3 wins", "in a row"],
    )


async def test_change_on_top_preserves_position_and_the_remaining_list_row(world):
    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    with sync_session() as db:
        op = db.get(GeneratedMediaOperation, uuid.UUID(scene.operation_id))
        node = {
            "type": "list",
            "id": "rows",
            "items": ["First", "Second", "Third"],
            "x": 540,
            "y": 750,
            "width": 800,
            "numbered": False,
        }
        op.scene_doc = {**op.scene_doc, "nodes": [node]}
        db.commit()
    layout = dict(display_mode="pip", x_frac=0.3, y_frac=0.4, scale=0.45, position="custom")
    _edit_card(world, scene.placement_id, **layout)
    view = await cc.changed(
        world,
        scene.placement_id,
        uuid.uuid4(),
        kind="words",
        operation_id=scene.operation_id,
        words=[{"key": f"nodes.0.items.{i}", "text": ""} for i in (0, 2)],
    )
    changed = cc.by_card(view, scene.placement_id)
    assert changed.change.state == "ready", changed.change
    operation = cc.operation(changed.operation_id)
    assert [word.text for word in (await cc.words(world, scene.placement_id)).words] == ["Second"]
    cards = chain.head(world).snapshot_json["editor_payload"]["media_overlays"]
    card = next(c for c in cards if c["id"] == scene.placement_id)
    assert card["src_gcs_path"] == operation.output_path
    assert {k: card[k] for k in layout} == layout


async def test_cleared_lines_disappear_and_other_edits_keep_their_original_keys(world):
    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    with sync_session() as db:
        op = db.get(GeneratedMediaOperation, uuid.UUID(scene.operation_id))
        nodes = chain.scene_answer("First", "Second", "Third")["scene"]["nodes"]
        op.scene_doc = {**op.scene_doc, "nodes": nodes}
        db.commit()
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world,
        scene.placement_id,
        uuid.uuid4(),
        kind="words",
        operation_id=scene.operation_id,
        words=[
            {"key": "nodes.0.text", "text": "  "},
            {"key": "nodes.1.text", "text": "New first"},
        ],
    )
    changed = cc.by_card(view, scene.placement_id)
    assert changed.change.state == "ready"
    assert cc.shown(changed.operation_id) == ["New first", "Third"]
    assert cc.shown(scene.operation_id) == ["First", "Second", "Third"]
    assert len(world.replay.designer_payloads) == before


# ── C4 ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (_words("   "), "empty_words"),
        (_words("x" * 121), "word_too_long"),
        (_words("3 wins 🔥"), "emoji_not_offered"),
        (_words("שלום"), "glyphs_missing"),
        (_words("3 wins in a row"), "words_unchanged"),
        (_words("hello", key="nodes.7.text"), "unknown_word"),
        (_words("Pneumonoultramicroscopicsilicovolcanoconiosisrecords"), "text_overflow"),
    ],
)
async def test_c4_words_that_cannot_be_drawn_are_refused_before_anything_is_made(world, body, code):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    assert cc.shown(scene.operation_id) == ["3 wins in a row"]
    operations, revisions = len(chain.operations(world)), chain.drafts(world)
    refusal = await cc.refused(world, scene.placement_id, operation_id=scene.operation_id, **body)
    assert refusal.status_code == 422 and refusal.detail["code"] == code, refusal.detail
    assert refusal.detail["message"]
    if code != "words_unchanged":
        assert refusal.detail["key"] == body["words"][0]["key"]
    assert len(chain.operations(world)) == operations and chain.drafts(world) == revisions
    assert _changes(world, scene.placement_id) == []


# ── C5 ─────────────────────────────────────────────────────────────────────────────


async def test_c5_an_older_document_cannot_be_reworded_but_can_be_made_again(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    with sync_session() as db:
        op = db.get(GeneratedMediaOperation, uuid.UUID(scene.operation_id))
        op.scene_doc = {**op.scene_doc, "version": 0}
        db.commit()
    for attempt in (
        cc.words(world, scene.placement_id),
        cc.change(
            world,
            scene.placement_id,
            uuid.uuid4(),
            operation_id=scene.operation_id,
            **_words("3 wins"),
        ),
    ):
        with pytest.raises(HTTPException) as refused:
            await attempt
        assert refused.value.status_code == 409
        assert refused.value.detail["code"] == "scene_outdated"
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    assert cc.by_card(view, scene.placement_id).change.state == "ready"


# ── C6 / C7 ────────────────────────────────────────────────────────────────────────


async def test_c6_a_repeat_while_the_design_runs_waits_and_designs_once(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    before = len(world.replay.designer_payloads)
    entered, release = threading.Event(), threading.Event()

    def hold(_payload):  # noqa: ANN001, ANN202
        entered.set()
        assert release.wait(10), "the test never released the design"

    world.replay.on_design = hold
    change_id = uuid.uuid4()
    body = {"kind": "again", "operation_id": scene.operation_id}
    first = asyncio.create_task(cc.change(world, scene.placement_id, change_id, **body))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    tapped = cc.by_card(
        await cc.change(world, scene.placement_id, change_id, **body), scene.placement_id
    )
    assert tapped.change.state == "making" and tapped.state == "ready"
    with pytest.raises(HTTPException) as other:
        await cc.change(world, scene.placement_id, uuid.uuid4(), **body)
    assert other.value.status_code == 409
    release.set()
    await first
    world.replay.on_design = None
    with pytest.raises(HTTPException) as different:
        await cc.change(
            world,
            scene.placement_id,
            change_id,
            kind="prompt",
            operation_id=scene.operation_id,
            prompt="Something else",
        )
    assert different.value.status_code == 409
    chain.render_pending(world)
    relaunch = await cc.change(world, scene.placement_id, change_id)
    assert cc.by_card(relaunch, scene.placement_id).change.state == "ready"
    assert len(world.replay.designer_payloads) == before + 1


async def test_c6_c7_a_scene_still_being_made_or_changed_since_is_not_changed(world):
    set_id, view = await _picked(world)
    (making,) = (s for s in view.scenes if s.state == "making")
    await chain.make(world, set_id, making.id)
    with pytest.raises(HTTPException) as unplaced:
        await cc.change(world, "no-card-yet", uuid.uuid4(), kind="again", operation_id=uuid.uuid4())
    assert unplaced.value.status_code == 404
    chain.render_pending(world)
    scene = cc.row(await chain.make(world, set_id, making.id), making.id)
    await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    with pytest.raises(HTTPException) as stale:
        await cc.change(
            world,
            scene.placement_id,
            uuid.uuid4(),
            operation_id=scene.operation_id,
            **_words("3 wins"),
        )
    assert stale.value.status_code == 409


async def _picked(world):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    return set_id, await chain.pick(world, set_id, picks=[(uuid.UUID(ideas[0].id), None)])


# ── C8 ─────────────────────────────────────────────────────────────────────────────


async def test_c8_a_moved_card_gets_a_scene_for_its_new_words_and_keeps_its_window(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    _edit_card(world, scene.placement_id, start_s=13.4, end_s=16.0)
    view = await cc.changed(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    passage = world.replay.designer_payloads[-1]["untrusted"]["passage"]["text"]
    assert passage.startswith("We train on Monday"), passage
    card = cc.card(world, scene.placement_id)
    assert (card["start_s"], card["end_s"]) == (13.4, 16.0)
    assert (
        card["src_gcs_path"]
        == cc.operation(cc.by_card(view, scene.placement_id).operation_id).output_path
    )


async def test_c8_a_card_taken_out_fails_the_change_and_places_nothing(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    _edit_card(world, scene.placement_id, removed=True)
    before = len(world.replay.designer_payloads)
    view = await cc.change(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    failed = cc.by_card(view, scene.placement_id).change
    assert (failed.state, failed.error_code) == ("failed", "scene_gone")
    assert (
        len(world.replay.designer_payloads) == before and cc.card(world, scene.placement_id) is None
    )


# ── C9 / C10 ───────────────────────────────────────────────────────────────────────


async def test_c9_a_turn_in_flight_holds_the_swap_until_it_ends(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    change_id = uuid.uuid4()
    await cc.change(
        world, scene.placement_id, change_id, kind="again", operation_id=scene.operation_id
    )
    chain.render_pending(world)
    with sync_session() as db:
        source = db.scalar(
            select(CreationThreadEvent.id).where(
                CreationThreadEvent.thread_id == world.thread_id,
                CreationThreadEvent.event_type == "user_message",
            )
        )
        turn = CreatorAgentTurn(
            thread_id=world.thread_id,
            source_event_id=source,
            client_event_id="turn",
            request_digest="d",
            status="planning",
        )
        db.add(turn)
        db.commit()
        turn_id = turn.id
    revisions = chain.drafts(world)
    held = cc.by_card(await cc.change(world, scene.placement_id, change_id), scene.placement_id)
    assert held.change.state == "making" and chain.drafts(world) == revisions
    with sync_session() as db:
        db.get(CreatorAgentTurn, turn_id).status = "completed"
        db.commit()
    done = cc.by_card(await cc.change(world, scene.placement_id, change_id), scene.placement_id)
    assert done.change.state == "ready" and chain.drafts(world) == revisions + 1


async def test_c10_a_failed_render_or_the_daily_limit_keeps_the_earlier_scene(world, monkeypatch):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    path = cc.card(world, scene.placement_id)["src_gcs_path"]
    change_id = uuid.uuid4()
    await cc.change(
        world, scene.placement_id, change_id, kind="again", operation_id=scene.operation_id
    )

    def broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
        raise RuntimeError("renderer crashed")

    chain.render_pending(world, render=broken)
    view = await cc.change(world, scene.placement_id, change_id)
    failed = cc.by_card(view, scene.placement_id)
    assert (failed.change.state, failed.change.error_code) == ("failed", "scene_render_failed")
    assert failed.operation_id == scene.operation_id and failed.undo_change_id is None
    assert cc.card(world, scene.placement_id)["src_gcs_path"] == path
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 0)
    view = await cc.change(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    assert cc.by_card(view, scene.placement_id).change.error_code == "scene_limit_reached"


# ── C11 / C12 ──────────────────────────────────────────────────────────────────────


async def test_c11_c12_undo_comes_off_newest_first_then_the_set_undo_takes_it_out(world):
    set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    first, second = uuid.uuid4(), uuid.uuid4()
    view = await cc.changed(
        world, scene.placement_id, first, kind="again", operation_id=scene.operation_id
    )
    middle = cc.by_card(view, scene.placement_id)
    view = await cc.changed(
        world, scene.placement_id, second, operation_id=middle.operation_id, **_words("3 wins")
    )
    assert cc.by_card(view, scene.placement_id).undo_change_id == str(second)
    with pytest.raises(HTTPException) as older:
        await cc.undo_change(world, scene.placement_id, first)
    assert older.value.status_code == 409
    back = cc.by_card(await cc.undo_change(world, scene.placement_id, second), scene.placement_id)
    assert back.operation_id == middle.operation_id and back.undo_change_id == str(first)
    view = await chain.undo(world, set_id, scene.id)
    assert cc.row(view, scene.id).state == "undone" and cc.card(world, scene.placement_id) is None


@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        ("Make the background transparent", "scene_update_required"),
        ("Add a detailed diagram", "scene_not_designed"),
    ],
)
async def test_failed_prompt_preserves_the_card_and_retry_text(world, prompt, reason):
    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    before = cc.card(world, scene.placement_id)
    calls = len(world.replay.designer_payloads)
    world.replay.designs[prompt] = world.replay.designs[scene.prompt]
    view = await cc.changed(
        world,
        scene.placement_id,
        uuid.uuid4(),
        kind="prompt",
        operation_id=scene.operation_id,
        prompt=prompt,
    )
    current = cc.by_card(view, scene.placement_id)
    assert current.change.state == "failed"
    assert current.change.error_code == reason
    assert current.change.prompt == prompt
    assert current.operation_id == scene.operation_id
    assert cc.card(world, scene.placement_id) == before
    assert len(world.replay.designer_payloads) - calls == (
        0 if reason == "scene_update_required" else 2
    )


@pytest.mark.parametrize("covered", [False, True])
async def test_transparent_prompt_only_replaces_the_scene_when_footage_can_show(world, covered):
    from app.pipeline.scene_render import render_scene
    from app.services.client_protocol import (
        SCENE_ALPHA_PROTOCOL,
        set_client_features,
        set_client_protocol,
    )

    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    set_client_protocol(SCENE_ALPHA_PROTOCOL)
    set_client_features("sceneSets,sceneAlpha")
    prompt = "Show three wins and make the background transparent"
    answer = chain.scene_answer("3 wins", facts=[WON_3])
    answer["scene"]["background"] = {"type": "transparent"}
    if covered:
        answer["scene"]["nodes"].insert(
            0,
            {
                "type": "rect",
                "id": "cover",
                "fill": "#223344",
                "x": 540,
                "y": 960,
                "width": 1080,
                "height": 1920,
            },
        )
    world.replay.designs[prompt] = answer
    change_id = uuid.uuid4()
    await cc.change(
        world,
        scene.placement_id,
        change_id,
        kind="prompt",
        operation_id=scene.operation_id,
        prompt=prompt,
    )
    assert world.replay.designer_models == ["claude-opus-5-5", "claude-opus-5-5"]
    # The API runner lacks CanvasKit. Both paths encode real colour and mask tracks.
    render = render_scene if shutil.which("deno") else ink_renderer()
    outcome = chain.render_pending(world, render=render)
    if covered:
        assert outcome == ["failed"]
        assert chain.operations(world)[-1].request_metadata["frames"]["codes"] == [
            "opaque_background"
        ]
        assert (
            cc.by_card(
                await cc.change(world, scene.placement_id, change_id), scene.placement_id
            ).operation_id
            == scene.operation_id
        )
        return
    assert outcome == ["ready"]
    view = await cc.change(world, scene.placement_id, change_id)
    updated = cc.by_card(view, scene.placement_id)
    assert updated.change.state == "ready"
    assert updated.operation_id != scene.operation_id
    assert cc.shown(updated.operation_id) == ["3 wins"]
    assert cc.card(world, scene.placement_id)["src_gcs_path"].endswith(".scene-alpha.mp4")


async def test_c2b_edit_prompt_with_kria_s_line_unchanged_is_still_kria_s_line(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(2, None)])
    view = await cc.changed(
        world,
        scene.placement_id,
        uuid.uuid4(),
        kind="prompt",
        operation_id=scene.operation_id,
        prompt=scene.shows,
    )
    assert cc.by_card(view, scene.placement_id).change.state == "ready"
    assert _changes(world, scene.placement_id)[-1]["prompt_by_creator"] is False
    assert "40 shots" not in cc.shown(cc.by_card(view, scene.placement_id).operation_id)


async def test_c6_a_scene_taken_out_is_not_changed(world):
    set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    await chain.undo(world, set_id, scene.id)
    with pytest.raises(HTTPException) as gone:
        await cc.change(
            world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
        )
    assert gone.value.status_code == 409


async def test_c8_a_card_showing_another_file_fails_before_anything_is_paid(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    _edit_card(world, scene.placement_id, src_gcs_path="users/x/plan/y/pool/other.mp4")
    before, operations = len(world.replay.designer_payloads), len(chain.operations(world))
    view = await cc.change(
        world, scene.placement_id, uuid.uuid4(), kind="again", operation_id=scene.operation_id
    )
    assert cc.by_card(view, scene.placement_id).change.error_code == "scene_gone"
    assert len(world.replay.designer_payloads) == before
    assert len(chain.operations(world)) == operations


async def test_c13_a_thread_write_during_the_design_is_kept(world):
    set_id, (first, second) = await cc.placed(world)

    def meanwhile(_payload):  # noqa: ANN001, ANN202
        chain.creator_says(world, "make it punchier")
        with sync_session() as db:
            thread = db.get(CreationThread, world.thread_id, with_for_update=True)
            thread.state = {**thread.state, "probe": "kept"}
            db.commit()

    world.replay.on_design = meanwhile
    view = await cc.changed(
        world, first.placement_id, uuid.uuid4(), kind="again", operation_id=first.operation_id
    )
    assert cc.by_card(view, first.placement_id).change.state == "ready"
    with sync_session() as db:
        state = db.get(CreationThread, world.thread_id).state
    assert state["probe"] == "kept"
    assert cc.row(view, second.id).state == "ready"


async def test_c14_undo_reaches_the_first_scene_past_the_pool_and_a_save_pins_it(world):
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    current, change_ids = scene.operation_id, []
    for _ in range(generated_overlay_pool.MAX_POOL_ROWS):
        change_id = uuid.uuid4()
        view = await cc.changed(
            world, scene.placement_id, change_id, kind="again", operation_id=current
        )
        current = cc.by_card(view, scene.placement_id).operation_id
        change_ids.append(change_id)
    for change_id in reversed(change_ids):
        view = await cc.undo_change(world, scene.placement_id, change_id)
    back = cc.by_card(view, scene.placement_id)
    first_path = cc.operation(scene.operation_id).output_path
    assert back.operation_id == scene.operation_id and back.undo_change_id is None
    assert cc.card(world, scene.placement_id)["src_gcs_path"] == first_path
    assert first_path in cc.save_paths(world).values()


# ── C15, C16 (KRI-1715) ───────────────────────────────────────────────────────────


def _paused_take(world) -> None:  # noqa: ANN001
    """Idea 1 ("Our coach moved us to a 4-3-3 formation.", 6.2-9.6) pauses the take, for a build
    that shows a paused take, on an edit whose captions are on the take's own seconds."""
    from app.services.client_protocol import (  # noqa: PLC0415
        SCENE_SEGMENTS_FEATURE,
        SCENE_SETS_FEATURE,
        set_client_features,
        set_client_protocol,
    )

    ideas = [dict(idea) for idea in chain.IDEAS["ideas"]]
    ideas[1]["mode"] = "segment"
    world.replay.ideas = {"ideas": ideas}
    set_client_protocol(settings.scene_segments_min_client_protocol)
    set_client_features([SCENE_SETS_FEATURE, SCENE_SEGMENTS_FEATURE])
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], "caption_cues": chain.cues()}]
        job.assembly_plan = plan
        db.commit()


def _segment_row(world, card_id):  # noqa: ANN001, ANN202
    draft = chain.head(world)
    rows = (draft.snapshot_json or {}).get("editor_payload", {}).get("media_overlays") or []
    return next((r for r in rows if r.get("id") == card_id), None)


async def test_c15_a_cover_after_a_paused_take_is_designed_for_its_own_words(world):
    _paused_take(world)
    _set_id, (segment, cover) = await cc.placed(world, picks=[(1, None), (2, None)])
    assert _segment_row(world, segment.placement_id)["display_mode"] == "segment"
    # "I scored 12 goals across the season." is 9.8-13.2 on the take; the scene before it
    # moved its card later on the video.
    assert cc.card(world, cover.placement_id)["start_s"] > 9.8 + 1.0
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, cover.placement_id, uuid.uuid4(), kind="again", operation_id=cover.operation_id
    )
    passage = world.replay.designer_payloads[before]["untrusted"]["passage"]["text"]
    assert passage.startswith("I scored 12 goals"), passage
    assert cc.by_card(view, cover.placement_id).change.state == "ready"


async def test_c15_a_cover_on_a_cleaned_up_take_is_designed_for_its_own_words(world):
    # A cleanup cut took 6.1-7.1 out of "Our coach moved us to a 4-3-3 formation." (6.2-9.6), so
    # "I scored 12 goals across the season." (9.8-13.2 on the take) plays a second earlier.
    chain.pin_cut(world, [(0.0, 6.1), (7.1, chain.TAKE_S)])
    # KRI-1773: the video no longer says "Our coach", so the 4-3-3 idea is not offered and
    # "12 goals" is the second idea.
    _set_id, (cover,) = await cc.placed(world, picks=[(1, None)])
    assert cover.title == "12 goals"
    assert cc.card(world, cover.placement_id)["start_s"] == pytest.approx(8.8)
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, cover.placement_id, uuid.uuid4(), kind="again", operation_id=cover.operation_id
    )
    passage = world.replay.designer_payloads[before]["untrusted"]["passage"]["text"]
    assert passage.startswith("I scored 12 goals"), passage
    again = cc.by_card(view, cover.placement_id)
    assert again.change.state == "ready"
    assert cc.save_paths(world)[8.8] == cc.operation(again.operation_id).output_path


async def test_c16_a_scene_playing_as_its_own_part_is_refused_before_anything_is_made(world):
    _paused_take(world)
    _set_id, (segment,) = await cc.placed(world, picks=[(1, None)])
    row = _segment_row(world, segment.placement_id)
    assert row["display_mode"] == "segment"
    key = (await cc.words(world, segment.placement_id)).words[0].key
    designed, operations = len(world.replay.designer_payloads), len(chain.operations(world))
    revisions = chain.drafts(world)
    for body in (
        {"kind": "again"},
        {"kind": "prompt", "prompt": "A pitch with the 4-3-3"},
        {"kind": "words", "words": [{"key": key, "text": "Our 4-3-3"}]},
    ):
        view = await cc.change(
            world, segment.placement_id, uuid.uuid4(), operation_id=segment.operation_id, **body
        )
        assert cc.by_card(view, segment.placement_id).change.error_code == "placement_refused"
    assert len(world.replay.designer_payloads) == designed
    assert len(chain.operations(world)) == operations
    assert chain.drafts(world) == revisions
    assert _segment_row(world, segment.placement_id) == row


async def test_explicit_duration_resizes_the_card_and_undo_restores_it(world):
    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    before = cc.card(world, scene.placement_id)
    prompt = "Make the overlay 12 seconds long"
    world.replay.designs[prompt] = chain.scene_answer("3 wins", facts=[WON_3])
    change_id = uuid.uuid4()
    view = await cc.changed(
        world,
        scene.placement_id,
        change_id,
        kind="prompt",
        operation_id=scene.operation_id,
        prompt=prompt,
    )
    assert cc.by_card(view, scene.placement_id).length_s == 12
    card = cc.card(world, scene.placement_id)
    assert card["end_s"] == pytest.approx(before["start_s"] + 12)
    assert world.replay.designer_payloads[-1]["scene"]["duration_frames"] == 360
    await cc.undo_change(world, scene.placement_id, change_id)
    assert cc.card(world, scene.placement_id)["end_s"] == before["end_s"]


# ── C23 (KRI-1870) ─────────────────────────────────────────────────────────────────────────────


async def _trimmed(world, trim_s: float):  # noqa: ANN001, ANN202
    """A placed scene whose start the creator cut in the editor: the left-edge drag starts the
    card ``trim_s`` later on the video and plays its file from ``trim_s`` in."""
    _, (scene,) = await cc.placed(world, picks=[(0, None)])
    before = cc.card(world, scene.placement_id)
    trimmed = {
        "start_s": round(before["start_s"] + trim_s, 3),
        "end_s": before["end_s"],
        "clip_trim_start_s": trim_s,
    }
    _edit_card(world, scene.placement_id, **trimmed)
    return scene, trimmed


def _frames(card: dict) -> dict:
    return {key: card[key] for key in ("start_s", "end_s", "clip_trim_start_s")}


def _within_its_file(card: dict, operation_id: str) -> bool:
    duration = cc.operation(operation_id).duration_s
    return card["clip_trim_start_s"] + card["end_s"] - card["start_s"] <= duration + 1e-6


def _forget_trim(world, card_id: str) -> None:  # noqa: ANN001
    """The change as an Undo record written before KRI-1870 holds it: no ``from_trim_s``."""
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        state = copy.deepcopy(thread.state)
        for rec in state[scene_set.STATE_KEY].values():
            for row in rec["scenes"]:
                if row.get("placement_id") == card_id:
                    for change in row.get("changes") or []:
                        change.pop("from_trim_s", None)
        thread.state = state
        db.commit()


@pytest.mark.parametrize("trim_s", [0.3, 0.0])
async def test_c23_undo_brings_the_earlier_scene_back_on_the_same_frames(world, trim_s):
    scene, trimmed = await _trimmed(world, trim_s)
    change_id = uuid.uuid4()
    await cc.changed(
        world, scene.placement_id, change_id, kind="again", operation_id=scene.operation_id
    )
    swapped = cc.card(world, scene.placement_id)
    assert swapped["clip_trim_start_s"] == 0.0, "the new scene starts at its own beginning"
    assert (swapped["start_s"], swapped["end_s"]) == (trimmed["start_s"], trimmed["end_s"])
    await cc.undo_change(world, scene.placement_id, change_id)
    back = cc.card(world, scene.placement_id)
    assert back["src_gcs_path"] == cc.operation(scene.operation_id).output_path
    assert _frames(back) == pytest.approx(trimmed)
    assert _within_its_file(back, scene.operation_id)


async def test_c23_a_change_that_asks_for_a_length_and_its_undo_keep_the_earlier_trim(world):
    scene, trimmed = await _trimmed(world, 0.3)
    prompt = "Make the overlay 8 seconds long"
    world.replay.designs[prompt] = chain.scene_answer("3 wins", facts=[WON_3])
    change_id = uuid.uuid4()
    view = await cc.changed(
        world,
        scene.placement_id,
        change_id,
        kind="prompt",
        operation_id=scene.operation_id,
        prompt=prompt,
    )
    assert cc.by_card(view, scene.placement_id).length_s == 8
    swapped = cc.card(world, scene.placement_id)
    assert swapped["clip_trim_start_s"] == 0.0, "the new scene starts at its own beginning"
    assert swapped["end_s"] == pytest.approx(trimmed["start_s"] + 8)
    await cc.undo_change(world, scene.placement_id, change_id)
    back = cc.card(world, scene.placement_id)
    assert _frames(back) == pytest.approx(trimmed)
    assert _within_its_file(back, scene.operation_id)


async def test_c23_each_undo_brings_back_the_trim_of_its_own_earlier_scene(world):
    scene, first = await _trimmed(world, 0.3)
    older, newer = uuid.uuid4(), uuid.uuid4()
    view = await cc.changed(
        world, scene.placement_id, older, kind="again", operation_id=scene.operation_id
    )
    middle = cc.by_card(view, scene.placement_id)
    cut = {"start_s": round(first["start_s"] + 0.2, 3), "clip_trim_start_s": 0.2}
    _edit_card(world, scene.placement_id, **cut)
    await cc.changed(
        world, scene.placement_id, newer, operation_id=middle.operation_id, **_words("3 wins")
    )
    assert cc.card(world, scene.placement_id)["clip_trim_start_s"] == 0.0
    await cc.undo_change(world, scene.placement_id, newer)
    back = cc.card(world, scene.placement_id)
    assert back["src_gcs_path"] == cc.operation(middle.operation_id).output_path
    assert _frames(back) == pytest.approx({**first, **cut})
    await cc.undo_change(world, scene.placement_id, older)
    back = cc.card(world, scene.placement_id)
    assert back["src_gcs_path"] == cc.operation(scene.operation_id).output_path
    assert back["clip_trim_start_s"] == pytest.approx(0.3)
    assert _within_its_file(back, scene.operation_id)


async def test_c23_an_undo_recorded_before_the_trim_was_kept_still_brings_the_scene_back(world):
    scene, trimmed = await _trimmed(world, 0.3)
    change_id = uuid.uuid4()
    await cc.changed(
        world, scene.placement_id, change_id, kind="again", operation_id=scene.operation_id
    )
    _forget_trim(world, scene.placement_id)
    view = await cc.undo_change(world, scene.placement_id, change_id)
    assert cc.by_card(view, scene.placement_id).operation_id == scene.operation_id
    back = cc.card(world, scene.placement_id)
    assert back["src_gcs_path"] == cc.operation(scene.operation_id).output_path
    assert _frames(back) == pytest.approx({**trimmed, "clip_trim_start_s": 0.0})
