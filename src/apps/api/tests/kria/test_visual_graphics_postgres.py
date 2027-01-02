"""Animations, texts and stickers over a Montage, asked for in chat (docs/pipelines/
visual-graphics.md). Each number is a row of its "What can go wrong". The answers of the chat model
and of the scene designer are HAND-WRITTEN; the turn, the routes, the design checks, the draft and
the Save are real, and a stand-in draws the frames."""

# ruff: noqa: F811 - the fixtures come from the suites of the intro and the asks
from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend
from app.models import CreationThread, Job, PlanItemAsset
from app.services import visual_asks, visual_graphics, visual_pool_capacity
from app.services.client_protocol import SCENE_ALPHA_PROTOCOL
from app.services.generated_media_consent import LONG_FOOTAGE_CONSENT_VERSION
from app.services.phone_sources import (
    PHONE_VISUALS_FIELD,
    SCENE_ALPHA_SUFFIX,
    PhoneVisualBinding,
)
from app.services.scene_set_backend import SceneSetBackend
from app.tasks import scene_render
from tests.kria import cutaway_chat_chain as chat_chain
from tests.kria import effect_group_chain as phone
from tests.kria import scene_chat_chain as sc
from tests.kria import scene_set_chain as scenes
from tests.kria.test_illustrated_intro_postgres import _world as shaped_world
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    clips,
    footage,
    hers,
    ok,
    pin,
    refused,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    SNOW,
    asked,
    call,
    cards,
    chat,
    consent,
    made,
    world,
)
from tests.services.scene_harness import enable_scenes, ink_renderer, require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

SUN = {
    **{"op": "request_visual", "kind": "add_graphic", "slot_index": 1},
    **{"request": "A sun in the corner", "at_s": 1.0, "length_s": 2.0},
    "prompt": "A small hand drawn sun in the top right corner, one fine white line.",
}


def answer(*lines: str) -> dict[str, Any]:
    drawn = scenes.scene_answer(*(lines or ("Sunrise",)))
    drawn["scene"]["background"] = {"type": "transparent"}
    return drawn


@pytest.fixture
def rig(world, chat, monkeypatch):  # noqa: ANN001, ANN201
    """The chat of `test_visual_asks_postgres`, sent by an app that plays graphics."""
    world.features = f"{world.features},visualGraphics,sceneAlpha"
    world.protocol = max(world.protocol, SCENE_ALPHA_PROTOCOL)
    from app.services.client_protocol import set_client_features

    set_client_features(world.features)
    enable_scenes(monkeypatch, world.edit.user_id)
    import app.main  # noqa: F401, PLC0415 - it registers the live designer, so it comes first

    scene_backend.register_backend(SceneSetBackend(client=world.edit.replay))
    sent: list[list[Any]] = []
    monkeypatch.setattr(
        scene_render.make_visual_graphic, "apply_async", lambda args: sent.append(args)
    )
    world.edit.replay.designs[SUN["prompt"]] = answer()
    chat.sent = sent
    return chat


def work(rig: Any) -> list[str]:
    """Every message the worker has."""
    messages, rig.sent[:] = list(rig.sent), []
    return [scene_render.make_visual_graphic.run(*args) for args in messages]


def render(world: Any, draw: Any = None) -> None:
    scenes.render_pending(world.edit, render=draw or ink_renderer())
    phone.posters(world)


def finish(world: Any, rig: Any, ask_id: str) -> dict[str, Any]:
    work(rig)
    render(world)
    return ok(call(world, ask_id))


def add(world: Any, rig: Any, ask: dict = SUN) -> str:
    [ask_id] = asked(world, rig, ask)
    assert ok(call(world, ask_id))["state"] == "making"
    assert finish(world, rig, ask_id)["state"] == "placed"
    return ask_id


def graphics(recipe: Any) -> list[Any]:
    return [
        clip
        for clip in clips(recipe)
        if clip.visual_placement is not None and clip.visual_placement.scene_alpha
    ]


def stored(world: Any, ask_id: str, **graphic: Any) -> dict[str, Any]:
    """The ask as it is kept, after writing ``graphic`` on it."""
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id, with_for_update=True)
        asks = thread.state[visual_asks.STATE_KEY]
        ask = {**asks[ask_id], "graphic": {**asks[ask_id]["graphic"], **graphic}}
        thread.state = {**thread.state, visual_asks.STATE_KEY: {**asks, ask_id: ask}}
        db.commit()
        return ask


def test_g1_it_plays_over_her_clips_with_its_mask(world, rig):
    before = save(world)
    pin(world)
    turn = rig(SUN)
    assert "making it now" in turn["reply"] and "On it" not in turn["reply"]
    asyncio.run(chat_chain.run_enqueued(rig.rig))
    [card] = cards(world)
    assert card["kind"] == "add_graphic"
    shown = ok(call(world, card["ask_id"]))
    assert (shown["state"], shown["kind"], shown["estimate_usd"]) == ("making", "add_graphic", None)
    shown = finish(world, rig, card["ask_id"])
    assert (shown["state"], shown["start_s"], shown["covers_s"]) == ("placed", 5.0, 2.0)
    result = save(world)
    [graphic] = graphics(result)
    assert graphic.timeline_start == 5.0
    assert graphic.source_duration == pytest.approx(2.0)
    assert hers(result) == hers(before)
    assert world.fake.submits == [] and world.ledger() == []
    [block] = [row for row in visual_rows(world) if row["id"].startswith("graphic-")]
    assert block["src_gcs_path"].endswith(SCENE_ALPHA_SUFFIX)


def visual_rows(world: Any) -> list[dict[str, Any]]:
    with sync_session() as db:
        edit = visual_asks._open(db, world.edit.user_id, world.edit.item_id, lock=False)
        return visual_asks._pictures(edit, visual_asks._opened(db, edit))


def test_g2_an_app_that_cannot_play_it_is_not_offered_it_and_cannot_open_the_edit(world, rig):
    ask_id = add(world, rig)
    full = world.features
    world.features = full.replace(",visualGraphics", "").replace(",sceneAlpha", "")
    from app.services.client_protocol import set_client_features

    set_client_features(world.features)
    with pytest.raises(AssertionError, match="Update Kria to play animations"):
        save(world)
    rig()
    assert "ANIMATIONS, WORDS" not in sc.copilot_saw(rig.rig)
    assert ask_id


def test_g3_a_graphic_and_an_ai_version_live_over_the_same_clip(world, rig):
    add(world, rig)
    version = made(world, rig, SNOW)  # refused before: another picture was in the way
    assert ok(call(world, version))["state"] == "placed"
    later = {**SUN, "request": "A moon", "prompt": "A thin moon, one fine white line."}
    world.edit.replay.designs[later["prompt"]] = answer()
    add(world, rig, later)
    rows = visual_rows(world)
    assert [row["id"].partition("-")[0] for row in sorted(rows, key=lambda r: r.get("z") or 0)] == [
        *("visual", "graphic", "graphic")
    ]
    assert len(graphics(save(world))) == 2


@pytest.mark.parametrize(
    "ask, start_s, length_s",
    [
        ({"at_s": 0, "length_s": 3}, 4.0, 3.0),
        ({"at_s": None, "length_s": None}, 4.0, 4.0),  # until its clip ends
        ({"at_s": 3, "length_s": 4}, 7.0, 4.0),  # over the cut
        ({"slot_index": 2, "at_s": 2, "length_s": 9}, 10.0, 2.0),  # not past the end
        ({"slot_index": 2, "at_s": 30, "length_s": 2}, 10.0, 2.0),
    ],
)
def test_g4_it_comes_at_her_second_and_ends_with_the_video(world, rig, ask, start_s, length_s):
    ask_id = add(world, rig, {**SUN, **ask})
    shown = ok(call(world, ask_id))
    assert shown["start_s"] == pytest.approx(start_s, abs=0.04)
    assert shown["start_s"] + shown["covers_s"] <= 12.0 + 1e-6
    assert shown["covers_s"] == pytest.approx(length_s, abs=0.04)


def test_g5_a_message_that_comes_twice_and_ten_reads_make_it_once(world, rig):
    [ask_id] = asked(world, rig, SUN)
    rig.sent *= 2
    assert work(rig) == ["making", "nothing_to_do"]
    for _ in range(3):
        ok(call(world, ask_id))
    assert rig.sent == []
    render(world)
    ok(call(world, ask_id)), ok(call(world, ask_id))
    ok(call(world, ask_id, "/make", "POST", estimate_usd="0"))
    assert rig.sent == [] and len(scenes.operations(world.edit)) == 1
    assert world.edit.replay.designed_prompts() == [SUN["prompt"]]


def test_g5_a_lost_message_is_sent_again_and_gives_up_after_three(world, rig):
    [ask_id] = asked(world, rig, SUN)
    long_ago = (datetime.now(UTC) - timedelta(minutes=7)).isoformat()
    for sends in (2, 3):
        rig.sent.clear()
        stored(world, ask_id, at=long_ago)
        ok(call(world, ask_id))
        assert len(rig.sent) == 1
        assert stored(world, ask_id)["graphic"]["sends"] == sends
    rig.sent.clear()
    stored(world, ask_id, at=long_ago)
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["code"], rig.sent) == ("failed", "graphic_failed", [])


def _deliveries(message: list[Any]) -> list[str]:
    """The same message on two workers at once: both read the ask before either goes on."""
    both, read = threading.Barrier(2, timeout=30), visual_graphics._state

    def state(ask: Any, renders: Any) -> Any:
        found = read(ask, renders)
        both.wait()
        return found

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(visual_graphics, "_state", state)
        runs = [pool.submit(scene_render.make_visual_graphic.run, *message) for _ in range(2)]
        return sorted(run.result(60) for run in runs)


def test_g13_two_workers_with_one_message_pay_for_one_design(world, rig):
    [ask_id] = asked(world, rig, SUN)
    [message] = rig.sent
    rig.sent.clear()
    assert _deliveries(message) == ["being_made", "making"]
    assert len(world.edit.replay.designer_payloads) == 1
    assert len(scenes.operations(world.edit)) == 1
    render(world)
    assert ok(call(world, ask_id))["state"] == "placed"


def test_g13_a_message_that_comes_while_the_model_draws_pays_nothing(world, rig):
    asked(world, rig, SUN)
    [message] = rig.sent
    late = []
    world.edit.replay.on_design = lambda _payload: late.append(
        scene_render.make_visual_graphic.run(*message)
    )
    assert work(rig) == ["making"]
    assert late == ["being_made"]
    assert len(world.edit.replay.designer_payloads) == len(scenes.operations(world.edit)) == 1


def test_g13_the_design_made_again_is_paid_for_once_too(world, rig):
    world.edit.replay.remakes[SUN["prompt"]] = answer("Another sunrise")
    [ask_id] = asked(world, rig, SUN)
    work(rig)
    render(world, ink_renderer("blank", "ok"))
    ok(call(world, ask_id))
    [message] = rig.sent
    assert _deliveries(message) == ["being_made", "making"]
    assert len(world.edit.replay.designer_payloads) == 2  # the first and the one made again
    assert len(scenes.operations(world.edit)) == 2


def test_g13_a_worker_that_died_while_drawing_is_followed_by_one_other(world, rig):
    class Died(BaseException):
        """What no code of the worker can catch."""

    def dies(_payload: Any) -> None:
        raise Died

    [ask_id] = asked(world, rig, SUN)
    [message] = rig.sent
    world.edit.replay.on_design = dies
    with pytest.raises(Died):
        work(rig)
    world.edit.replay.on_design = None
    # The broker brings the message back at once: the first may still be drawing.
    assert scene_render.make_visual_graphic.run(*message) == "being_made"
    long_ago = (datetime.now(UTC) - timedelta(minutes=7)).isoformat()
    # The message was sent long ago, but its worker began only now: it is not lost yet.
    stored(world, ask_id, at=long_ago)
    assert ok(call(world, ask_id))["state"] == "making" and rig.sent == []
    stored(world, ask_id, claimed=long_ago)
    ok(call(world, ask_id)), ok(call(world, ask_id))
    [again] = rig.sent
    rig.sent.clear()
    assert _deliveries(again) == ["being_made", "making"]
    render(world)
    assert ok(call(world, ask_id))["state"] == "placed"
    assert len(world.edit.replay.designer_payloads) == 2
    assert len(scenes.operations(world.edit)) == 1


def _dimmed(**more: Any) -> dict[str, Any]:
    drawn = answer()
    dim = {"type": "rect", "width": 1080, "height": 1920, "fill": "#000000", "opacity": 0.35}
    drawn["scene"]["nodes"].insert(0, {"id": "dim", "x": 540, "y": 960, **dim})
    return drawn | more


def _designed(world: Any) -> dict[str, Any]:
    [operation] = scenes.operations(world.edit)
    return operation.scene_doc


def test_g14_a_graphic_does_not_darken_her_footage(world, rig):
    """2 Jan 2027: "slow days" came with a dim over the whole shot, which nobody asked for."""
    world.edit.replay.designs[SUN["prompt"]] = _dimmed()
    world.edit.replay.remakes[SUN["prompt"]] = answer()
    asked(world, rig, SUN)
    assert work(rig) == ["making"]
    first, second = world.edit.replay.designer_payloads
    assert "repair" not in first
    assert [issue["code"] for issue in second["repair"]["issues"]] == ["footage_covered"]
    assert "dim" not in [node["id"] for node in _designed(world)["nodes"]]


def test_g14_a_darker_picture_she_asks_for_is_made(world, rig):
    words = "Darken the video"
    ask = {**SUN, "prompt": f"{words} and draw a sun in the corner."}
    world.edit.replay.designs[ask["prompt"]] = _dimmed(background_request=words)
    asked(world, rig, ask)
    assert work(rig) == ["making"]
    assert len(world.edit.replay.designer_payloads) == 1
    assert "dim" in [node["id"] for node in _designed(world)["nodes"]]


def test_g15_handwriting_and_light_titles_have_their_faces(world, rig):
    """2 Jan 2027: a light serif became a heavy sans, and handwriting was traced with lines."""
    drawn = answer("Sunrise", "hello")
    texts = [node for node in drawn["scene"]["nodes"] if node["type"] == "text"]
    faces = ["Instrument Serif", "Nothing You Could Do"]
    for node, face in zip(texts, faces, strict=True):
        node["font"] = face
    world.edit.replay.designs[SUN["prompt"]] = drawn
    asked(world, rig, SUN)
    assert work(rig) == ["making"]
    [payload] = world.edit.replay.designer_payloads
    assert set(faces) <= set(payload["look"]["fonts"])
    assert not {"styles", "examples"} & payload.keys(), "nothing tells it to design a full screen"
    shown = [node["font"] for node in _designed(world)["nodes"] if node["type"] == "text"]
    assert shown == faces


def test_g16_the_designer_is_told_how_bright_her_footage_is(world, rig, monkeypatch):
    """2 Jan 2027: warm white words nearly disappeared on sand, and no check could see it."""
    from PIL import Image

    from app.services import visual_stills

    def beach(studio, place, *, at_s):
        picture = Image.new("RGB", (432, 768), (40, 60, 90))
        picture.paste((230, 215, 190) if at_s > 1.5 else (20, 20, 20), (0, 576, 432, 768))
        return picture

    monkeypatch.setattr(visual_stills, "drawn", beach)
    add(world, rig)
    [payload] = world.edit.replay.designer_payloads
    light = payload["light"]
    assert [len(row) for row in light] == [3] * 4
    assert all(high < 35 for row in light[:3] for _, high in row)
    assert all(low < 10 and high > 80 for low, high in light[3])


def test_g16_footage_that_does_not_open_still_gets_its_graphic(world, rig, monkeypatch):
    from app.services import visual_stills

    def broken(*_args, **_kwargs):
        raise OSError("gone")

    monkeypatch.setattr(visual_stills, "drawn", broken)
    add(world, rig)
    [payload] = world.edit.replay.designer_payloads
    assert not {"light", "faces"} & payload.keys()


def test_g17_as_many_as_she_wants_in_one_message_and_at_one_moment(world, rig):
    """2 Jan 2027, Emir: "we don't want any limit, whatsoever." There were 3, 20 and 20."""
    asks = [{**SUN, "request": f"Sun {number}"} for number in range(24)]
    with sync_session() as db:
        places = visual_pool_capacity.occupied_sync(db, world.edit.item_id)
    ids = asked(world, rig, *asks)
    assert len(ids) == 24
    assert {finish(world, rig, ask_id)["state"] for ask_id in ids} == {"placed"}
    assert len(graphics(save(world))) == 24
    with sync_session() as db:
        assert visual_pool_capacity.occupied_sync(db, world.edit.item_id) == places


@pytest.fixture
def wide(monkeypatch, footage):  # noqa: ANN001, ANN201
    yield from shaped_world(monkeypatch, footage, "landscape")


def test_g21_a_horizontal_video_gets_a_drawing_of_its_own_shape(wide, monkeypatch):
    for name, value in (("visual_asks_enabled", True), ("visual_asks_user_ids", ["*"])):
        monkeypatch.setattr(settings, name, value)
    wide.features += ",clipEdits,longClipEdits"
    consent(wide, LONG_FOOTAGE_CONSENT_VERSION)
    talk = rig.__wrapped__(wide, chat.__wrapped__(wide, monkeypatch), monkeypatch)
    design = answer()
    design["scene"]["shape"] = "portrait"  # the model has no say in it
    design["scene"]["nodes"][0] |= {"x": 1500, "width": 700}  # right of an upright frame
    wide.edit.replay.designs[SUN["prompt"]] = design
    add(wide, talk)
    [payload] = wide.edit.replay.designer_payloads
    assert payload["limits"]["canvas"] == [1920, 1080]
    assert payload["limits"]["captions_start_at_y"] < 1080
    [operation] = scenes.operations(wide.edit)
    assert operation.scene_doc["shape"] == "landscape"
    with sync_session() as db:
        kept = db.get(PlanItemAsset, operation.asset_id).analysis
        assert (kept["width"], kept["height"]) == (1920, 1080)
    assert len(graphics(save(wide))) == 1


def test_g20_an_edit_with_more_than_a_hundred_pictures_is_saved_for_the_phone(world):
    """2 Jan 2027, Emir: "keep fal limit only". There were 20 pictures, 100 files and, in the
    recipe the phone draws from, 100 sources."""
    folder = f"users/{world.edit.user_id}/plan/{world.edit.item_id}/pool"
    photos = [
        PhoneVisualBinding(
            media_id=str(asset_id := uuid.uuid4()),
            gcs_path=f"{folder}/{asset_id}.jpg",
            **{"generation": "77", "sha256": f"{number:064x}", "byte_count": 1000},
            **{"kind": "image", "width": 900, "height": 900},
        )
        for number in range(130)
    ]
    with sync_session() as db:
        for photo in photos:
            db.add(
                PlanItemAsset(
                    id=uuid.UUID(photo.media_id),
                    user_id=world.edit.user_id,
                    plan_item_id=world.edit.item_id,
                    gcs_path=photo.gcs_path,
                    gcs_generation=photo.generation,
                    **{"kind": "image", "status": "ready", "media_status": "ready"},
                )
            )
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        known = (job.assembly_plan or {}).get(PHONE_VISUALS_FIELD) or []
        bound = [*known, *(photo.model_dump(mode="json") for photo in photos)]
        job.assembly_plan = {**job.assembly_plan, PHONE_VISUALS_FIELD: bound}
        db.commit()
        assert visual_pool_capacity.has_room_sync(db, world.edit.item_id)
    rows = [
        {
            **{"id": f"own-{number}", "kind": "media", "media_kind": "image"},
            **{"asset_id": photo.media_id, "src_gcs_path": photo.gcs_path},
            **{"start_s": 0.2 + number % 5, "end_s": 1.0 + number % 5},
            **{"display_mode": "overlay", "z": number},
        }
        for number, photo in enumerate(photos)
    ]
    recipe = save(world, visual_blocks=rows)
    shown = [c for t in recipe.tracks if t.kind == "overlay" for c in t.clips]
    assert len(shown) == 130 and len(recipe.assets) > 130


def test_g18_a_drawing_that_fails_is_offered_as_an_ai_change(world, rig):
    bird = {**SUN, "request": "A real bird", "prompt": "A seagull flies past. No words."}
    world.edit.replay.designs[bird["prompt"]] = {"scene": {"nodes": "none"}}
    [ask_id] = asked(world, rig, bird)
    assert work(rig) == ["graphic_failed"]
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["kind"], shown["request"]) == (
        *("offered", "change_clip"),
        "A real bird",
    )
    assert shown["estimate_usd"] and "couldn't draw" in shown["line"]
    assert world.fake.submits == [], "nothing is paid until she taps"
    assert ok(call(world, ask_id)) == shown, "a second read changes nothing"
    bought = call(world, ask_id, "/make", "POST", estimate_usd=shown["estimate_usd"])
    assert ok(bought)["state"] == "making"
    [sent] = world.fake.submits
    assert "A seagull flies past." in str(sent) and "No words" not in str(sent)


def test_g18_words_are_never_given_to_the_picture_model(world, rig):
    title = {**SUN, "prompt": 'The words "slow days" appear.'}
    world.edit.replay.designs[title["prompt"]] = {"scene": {"nodes": "none"}}
    [ask_id] = asked(world, rig, title)
    work(rig)
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["kind"]) == ("failed", "add_graphic")


def test_g19_a_long_instruction_is_not_lost(world, rig):
    long = {**SUN, "prompt": "A hand drawn map. " + "A thin line joins the next town. " * 30}
    world.edit.replay.designs[long["prompt"].strip()] = answer()
    [ask_id] = asked(world, rig, long)
    assert finish(world, rig, ask_id)["state"] == "placed"


def test_g6_she_takes_it_out_and_it_stays_out(world, rig):
    before = save(world)
    pin(world)
    ask_id = add(world, rig)
    assert ok(call(world, ask_id, method="DELETE"))["state"] == "removed"
    assert ok(call(world, ask_id))["state"] == "removed"
    assert ok(call(world, ask_id, "/place", "POST"))["state"] == "placed"
    assert phone.undo(world).status_code == 200
    assert ok(call(world, ask_id))["state"] == "removed"
    assert clips(save(world)) == clips(before)


def test_g7_a_design_that_would_print_her_instruction_fails_instead(world, rig):
    words = {**SUN, "prompt": 'The word "hello" in the top right corner.'}
    world.edit.replay.designs[words["prompt"]] = {"scene": {"nodes": "none"}}
    [ask_id] = asked(world, rig, words)
    assert work(rig) == ["graphic_failed"]
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["code"]) == ("failed", "graphic_failed")
    assert scenes.operations(world.edit) == [] and visual_rows(world) == []


def test_g8_the_designer_is_told_where_faces_are(world, rig, monkeypatch):
    from app.pipeline import face_sampler_worker

    seen = []

    def faces_in(picture: Any) -> list[list[float]]:
        seen.append(picture.size)
        return [[0.25, 0.1, 0.5, 0.3]]

    monkeypatch.setattr(face_sampler_worker, "faces_in", faces_in)
    add(world, rig)
    [payload] = world.edit.replay.designer_payloads
    assert payload["faces"]["boxes"][0] == [270, 192, 540, 576]
    assert seen and all(width < height for width, height in seen)
    assert payload["scene"]["duration_frames"] == 60


def test_g8_no_face_says_nothing(world, rig):
    add(world, rig)
    [payload] = world.edit.replay.designer_payloads
    assert "faces" not in payload


def test_g8_a_face_is_found_in_a_picture():
    from PIL import Image, ImageDraw

    from app.pipeline.face_sampler_worker import faces_in

    assert faces_in(Image.new("RGB", (432, 768), "gray")) == []
    plain = Image.new("RGB", (432, 768), "gray")
    ImageDraw.Draw(plain).rectangle((0, 0, 100, 100), fill="white")
    assert faces_in(plain) == []


def test_g9_it_goes_with_its_clip_and_a_clip_that_is_gone_says_so(world, rig):
    [ask_id] = asked(world, rig, SUN)
    kept = slots(world)
    save(world, timeline_slots=[kept[1], kept[0], kept[2]])
    shown = finish(world, rig, ask_id)
    assert (shown["state"], shown["start_s"]) == ("placed", 1.0)

    [other] = asked(world, rig, SUN)  # now the second clip is the first of before
    work(rig), render(world)
    kept = slots(world)
    save(world, timeline_slots=[kept[0], kept[2]])
    shown = ok(call(world, other))
    assert (shown["state"], shown["code"], shown["start_s"]) == ("ready", "ask_clip_gone", None)
    assert refused(call(world, other, "/place", "POST")) == "ask_clip_gone"


def test_g10_it_is_no_version_of_the_clip(world, rig):
    add(world, rig)
    answered = world.http(
        "GET",
        f"/plan-items/{world.edit.item_id}/visual-asks",
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )
    assert ok(answered)["asks"] == []


def test_g11_a_failed_one_can_be_tapped_again(world, rig):
    world.edit.replay.design_error = RuntimeError("down")
    [ask_id] = asked(world, rig, SUN)
    work(rig)
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["code"], bool(shown["message"])) == (
        *("failed", "graphic_failed"),
        True,
    )
    world.edit.replay.design_error = None
    assert ok(call(world, ask_id, "/make", "POST", estimate_usd="0"))["state"] == "making"
    assert finish(world, rig, ask_id)["state"] == "placed"


def test_g11_a_render_that_lost_its_words_is_designed_once_more(world, rig):
    world.edit.replay.remakes[SUN["prompt"]] = answer("Another sunrise")
    [ask_id] = asked(world, rig, SUN)
    work(rig)
    draw = ink_renderer("blank", "ok")
    render(world, draw)
    assert ok(call(world, ask_id))["state"] == "making"
    assert len(rig.sent) == 1
    ok(call(world, ask_id))
    assert len(rig.sent) == 1  # a second read sends nothing more
    work(rig)
    render(world, draw)
    shown = ok(call(world, ask_id))
    assert shown["state"] == "placed"
    assert len(scenes.operations(world.edit)) == 2


def test_g11_the_limit_for_today_is_told_before_anything_starts(world, rig, monkeypatch):
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 0)
    turn = rig(SUN)
    assert "today's limit" in turn["reply"]
    assert cards(world) == [] and rig.sent == []


def test_g11_a_video_full_of_pictures_says_so(world, rig, monkeypatch):
    monkeypatch.setattr(visual_graphics, "too_many_visuals", lambda rows: True)
    [ask_id] = asked(world, rig, SUN)
    shown = finish(world, rig, ask_id)
    assert (shown["state"], shown["code"]) == ("ready", "graphics_full")
    assert visual_rows(world) == []


def test_g12_closed_graphics_leave_the_prompt_as_it_was(world, rig):
    from app.services.client_protocol import set_client_features

    full = world.features
    world.features = full.replace(",visualGraphics", "")
    set_client_features(world.features)
    rig(SUN)
    assert "ANIMATIONS, WORDS" not in rig.rig.copilot.prompts[-2]
    assert cards(world) == []
    world.features = full
    set_client_features(full)
    rig()
    assert "ANIMATIONS, WORDS AND STICKERS ON TOP" in sc.copilot_saw(rig.rig)


def test_g12_an_older_app_never_sees_the_card(world, rig):
    from app.kria import visual_chat
    from app.services.client_protocol import set_client_features

    asked(world, rig, SUN)
    rows = chat_chain.events(world, visual_chat.EVENT_TYPE)
    assert len(visual_chat.visible_events(rows)) == 1
    with contextlib.ExitStack() as stack:
        stack.callback(set_client_features, world.features)
        set_client_features(world.features.replace(",visualGraphics", ""))
        assert visual_chat.visible_events(rows) == []


def test_the_worker_and_the_card_agree_on_how_long_a_message_may_take():
    limit = scene_render.make_visual_graphic.time_limit
    assert limit <= visual_graphics._LOST_AFTER.total_seconds()
