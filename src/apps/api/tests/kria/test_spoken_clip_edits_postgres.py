"""A clip of a Talking or Voiceover edit changed with AI, through the routes the phone calls and the
chat turn that offers it. The numbers are rows T1 to T13 of docs/pipelines/visual-asks.md, written
before the code. fal and the copilot's answers are fake; the rest is real.
"""

# ruff: noqa: F811 - the fixtures come from the suites of the intro and the asks
from __future__ import annotations

import asyncio
import copy
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import (
    CreationThread,
    CreatorAgentSession,
    GeneratedMediaOperation,
    Job,
    User,
)
from app.pipeline import phone_footage_changes as laid
from app.services import effect_groups, generated_scenes, shot_pieces
from app.services.generated_media_consent import (
    FOOTAGE_CONSENT_VERSION,
    LONG_FOOTAGE_CONSENT_VERSION,
)
from tests.kria import cutaway_chain
from tests.kria import cutaway_chat_chain as chain
from tests.kria import effect_group_chain as phone
from tests.kria import test_visual_any_length_postgres as long
from tests.kria.test_illustrated_intro_postgres import footage, ok, refused  # noqa: F401
from tests.kria.test_visual_asks_postgres import asked, call, cards, consent, finish, rendered, tap
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

BUILD = f"{phone.NEW_BUILD},sceneClips,clipEdits,visualLooks,spokenClipEdits"
SNOW = {
    "op": "request_visual",
    "kind": "change_clip",
    "slot_index": 0,
    "request": "Make it snow",
    "prompt": "In Video 1, make it snow. Keep the camera movement and the people as they are.",
}
FOG = {**SNOW, "request": "Make it foggy", "prompt": "In Video 1, add soft fog."}
LOOK = {
    "op": "request_look",
    "title": "Oil on canvas",
    "request": "The whole video as an oil painting",
    "prompt": "The whole picture becomes an oil painting. Keep everything in place.",
}


def _world(monkeypatch: Any, footage: bytes, host: str) -> Any:
    built = cutaway_chain.start(monkeypatch)
    variant = "subtitled"
    if host == "voiceover":
        cutaway_chain.make_it_a_voiceover(built, monkeypatch)
        variant = "narrated"
    monkeypatch.setattr(phone, "VARIANT", variant)
    for name in ("phone_rendering_enabled", "phone_editor_media_enabled", "visual_asks_enabled"):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(settings, "visual_asks_user_ids", ["*"])
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 5)
    monkeypatch.setattr(settings, "ai_manual_qa_max_cost_usd", 9.0)
    monkeypatch.setattr(settings, "scene_clips_min_client_protocol", built.protocol)
    monkeypatch.setattr(settings, "scene_clips_user_ids", ["*"])
    phone.allow_editing(monkeypatch)
    phone.switch_on(built, monkeypatch)
    built.features, built.host, built.proxy = BUILD, host, footage
    built.store = phone.bucket(monkeypatch)
    phone.stock_photo(built)
    consent(built, FOOTAGE_CONSENT_VERSION)
    with sync_session() as db:
        sources = db.get(Job, built.edit.job_id).assembly_plan["_phone_sources_v1"]
    proxies = {row["proxy_path"] for row in sources}
    download = storage.download_generation_to_file

    def fetch(path: str, local: str, *, generation: str, **options: Any) -> None:
        if path in proxies:
            Path(local).write_bytes(built.proxy)
        else:
            download(path, local, generation=generation, **options)

    monkeypatch.setattr(storage, "download_generation_to_file", fetch)
    return built


@pytest.fixture(params=["talking", "voiceover"])
def world(monkeypatch, footage, request):  # noqa: ANN001, ANN201
    built = _world(monkeypatch, footage, request.param)
    yield built
    cutaway_chain.finish(built)


@pytest.fixture
def talking(monkeypatch, footage):  # noqa: ANN001, ANN201
    built = _world(monkeypatch, footage, "talking")
    yield built
    cutaway_chain.finish(built)


def chatting(world: Any, monkeypatch: Any) -> Any:
    rig = chain.install(world, monkeypatch)
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        session.target_variant_id = phone.VARIANT
        db.commit()

    def say(*ops: dict, message: str = "make it snow", language: str = "en") -> dict[str, Any]:
        rendered(world)
        answer = {"intent": "edit", "confidence": 0.95, "reply": "On it.", "ops": list(ops)}
        answer["claimed_ops"] = [op["op"] for op in ops]
        spec = {"copilot": answer, "message": message, "language": language}
        return asyncio.run(chain.chat(world, rig, spec))

    say.rig = rig
    return say


@pytest.fixture
def chat(request, monkeypatch):  # noqa: ANN001, ANN201
    name = "talking" if "talking" in request.fixturenames else "world"
    return chatting(request.getfixturevalue(name), monkeypatch)


def made(world: Any, chat: Any, ask: dict = SNOW) -> str:
    [ask_id] = asked(world, chat, ask)
    bought = tap(world, ask_id)
    assert ok(bought)["state"] == "making"
    assert finish(world, ask_id)["state"] == "placed"
    return ask_id


def recipe(world: Any) -> Any:
    from app.services.device_render import device_status

    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), phone.VARIANT).request.recipe


def save(world: Any, *, cards: bool = False, **lanes: Any) -> Any:
    """The phone saves, and the recipe it renders. ``cards``: with its cards, so the video is made
    again whatever else is new."""
    before = recipe(world)
    rendered(world)
    shown = phone.sections(world)
    groups = shown.get(effect_groups.KEY)
    lanes = {**({effect_groups.KEY: groups} if groups is not None else {}), **lanes}
    if cards or not lanes.get(effect_groups.KEY):
        lanes.setdefault("media_overlays", shown.get("media_overlays") or [])
    answer = phone.save(world, editor_state_version=2, **lanes)
    assert answer.status_code == 200, answer.text
    after = recipe(world)
    assert after is not before
    return after


def groups(world: Any) -> list[dict[str, Any]]:
    return phone.sections(world).get(effect_groups.KEY) or []


def changes(made_recipe: Any) -> list[Any]:
    return [
        clip
        for track in made_recipe.tracks
        if track.id.startswith(laid.TRACK)
        for clip in track.clips
    ]


def plain(made_recipe: Any) -> dict[str, Any]:
    """Everything of a recipe but the changes laid over it."""
    shown = laid.without_changes(made_recipe).model_dump(mode="json")
    shown["required_capabilities"] = []
    return shown


def in_step(made_recipe: Any) -> None:
    """Every frame of a change shows the second of her footage that plays under it."""
    [group] = {clip.source_asset_id for clip in changes(made_recipe)}
    for clip in changes(made_recipe):
        [under] = [
            own
            for track in made_recipe.tracks
            if track.kind == "video"
            for own in track.clips
            if own.timeline_start - 1e-6 <= clip.timeline_start < laid.ends(own) - 1e-6
        ]
        assert clip.rate == under.rate and group
        own_s = under.source_start + (clip.timeline_start - under.timeline_start) * under.rate
        assert clip.source_start - own_s == pytest.approx(_shift(made_recipe), abs=1e-3)
        assert laid.ends(clip) <= laid.ends(under) + 1e-6


def _shift(made_recipe: Any) -> float:
    first = changes(made_recipe)[0]
    under = next(
        own
        for track in made_recipe.tracks
        if track.kind == "video"
        for own in track.clips
        if own.timeline_start - 1e-6 <= first.timeline_start < laid.ends(own) - 1e-6
    )
    return first.source_start - under.source_start - (first.timeline_start - under.timeline_start)


def recut(world: Any, keep: list[tuple[float, float]]) -> None:
    """What another cleanup cut leaves, with the groups of the Save."""
    kept = phone.variant(world)
    cutaway_chain.chain.pin_cut(world.edit, keep)
    world.set_variant(
        **{key: kept[key] for key in (effect_groups.KEY, "_cut_effects_v1") if key in kept}
    )


def test_t2_a_change_is_silent_and_everything_else_stays(world, chat):
    before = save(world)
    ask_id = made(world, chat)
    [sent] = world.fake.submits
    assert sent["model"] == "alibaba/happy-wan/edit-video"
    assert sent["payload"]["audio"] is False
    after = save(world)
    assert changes(after) and all(clip.volume == 0 for clip in changes(after))
    assert plain(after) == plain(before)
    assert after.duration == before.duration
    in_step(after)
    assert ok(call(world, ask_id))["state"] == "placed"


def test_t3_it_lies_under_the_cards_and_only_over_her_footage(talking, chat):
    made(talking, chat)
    after = save(talking)
    names = [track.id for track in after.tracks]
    at = names.index(f"{laid.TRACK}-subtitled")
    assert names[at - 1] == "subtitled"
    others = [
        clip.visual_placement.order
        for track in after.tracks
        if track.kind == "overlay" and not track.id.startswith(laid.TRACK)
        for clip in track.clips
        if clip.visual_placement
    ]
    assert others and min(others) > max(c.visual_placement.order for c in changes(after))


def test_t1_t7_another_cut_keeps_the_mouth_on_the_sound(talking, chat):
    ask_id = made(talking, chat)
    first = save(talking)
    [whole] = changes(first)
    assert (whole.timeline_start, whole.source_duration) == (0.0, 5.0)
    recut(talking, [(0.5, 2.0), (3.0, 20.0)])
    after = save(talking, cards=True)
    spans = [(c.timeline_start, round(laid.ends(c), 3)) for c in changes(after)]
    assert spans == [(0.0, 1.5), (1.5, 3.5)]
    in_step(after)
    shown = ok(call(talking, ask_id))
    assert (shown["state"], shown["start_s"], shown["shot"]) == ("placed", 0.0, 1)
    recut(talking, [(10.0, 20.0)])
    assert changes(save(talking, cards=True)) == []
    assert ok(call(talking, ask_id))["start_s"] is None
    assert groups(talking)  # it comes back with its footage


def test_t4_a_clip_that_cannot_play_never_costs_the_save(talking, chat, monkeypatch):
    made(talking, chat)
    before = plain(save(talking))

    def refuse(*_a: Any, **_k: Any) -> None:
        raise ValueError("not on this phone")

    monkeypatch.setattr(laid, "_with", refuse)
    after = save(talking, cards=True)
    assert changes(after) == [] and plain(after) == before
    monkeypatch.undo()


def test_t4_a_deleted_visual_shows_her_own_footage(talking, chat):
    made(talking, chat)
    save(talking)
    [group] = groups(talking)
    talking.forget_visual(group["takes"][0])
    assert changes(save(talking, cards=True)) == []


def test_t5_use_original_and_take_it_out_are_one_step_each(world, chat):
    ask_id = made(world, chat)
    save(world)
    [group] = groups(world)
    off = {**group, "placement": {**group["placement"], "bypassed": True}}
    assert changes(save(world, effect_groups=[off])) == []
    assert ok(call(world, ask_id))["state"] == "removed"
    assert ok(call(world, ask_id, "/place", "POST", replace=True))["state"] == "placed"
    assert changes(save(world))
    assert ok(call(world, ask_id, method="DELETE"))["state"] == "removed"
    assert groups(world) == []
    assert ok(phone.undo(world)) and groups(world)
    assert ok(call(world, ask_id))["state"] == "placed"


def test_t6_every_later_save_keeps_it(talking, chat):
    made(talking, chat)
    first = save(talking)
    text = phone.sections(talking).get("media_overlays") or []
    later = save(talking, media_overlays=text[:1])
    assert [c.model_dump() for c in changes(later)] == [c.model_dump() for c in changes(first)]


def test_t8_one_look_over_a_cut_recording_is_one_shot(talking, chat, monkeypatch):
    from app.services import visual_looks

    recut(talking, [(0.0, 1.0), (1.4, 2.4), (2.9, 4.0), (4.2, 20.0)])
    found = visual_looks.draft(
        talking.edit.user_id,
        talking.edit.item_id,
        uuid.uuid4(),
        **{key: LOOK[key] for key in ("title", "request", "prompt")},
        photo_id=None,
    )
    assert (found.of, len(found.asks)) == (1, 1)
    chat(LOOK, message="like an oil painting")
    assert len(chain.events(talking, "visual_look_offer")) == 0  # queued, not lost
    asyncio.run(chain.run_enqueued(chat.rig))
    assert len(chain.events(talking, "visual_look_offer")) == 1


def test_a_part_of_one_long_take(talking, chat):
    [ask_id] = asked(talking, chat, {**SNOW, "from_s": 2.0, "to_s": 5.0})
    shown = ok(call(talking, ask_id))
    assert (shown["start_s"], shown["covers_s"]) == (2.0, 3.0)
    ok(tap(talking, ask_id))
    assert finish(talking, ask_id)["state"] == "placed"
    after = save(talking)
    spans = [(c.timeline_start, round(laid.ends(c), 3)) for c in changes(after)]
    assert spans == [(2.0, 5.0)]
    in_step(after)


@pytest.mark.parametrize("why", [{"split_screen": True}, {"rotation": 8.0}, {"background": True}])
def test_t9_footage_it_cannot_lie_over_is_refused_before_it_is_bought(why):
    clip = SimpleNamespace(
        split_screen=object() if why.get("split_screen") else None,
        speaker_frame_override=None,
        still_layout=None,
        hold_duration=None,
        transform=SimpleNamespace(
            scale=1, rotation_degrees=why.get("rotation", 0), position_x=0, position_y=0
        ),
    )
    made_recipe = SimpleNamespace(speaker_background=object() if why.get("background") else None)
    assert laid.view_of(made_recipe, clip) is None


def test_t9_a_refused_clip_says_why_and_buys_nothing(talking, chat, monkeypatch):
    from app.services import footage_changes

    monkeypatch.setattr(footage_changes, "view_of", lambda *_a: None)
    turn = chat(SNOW)
    assert "can't change this clip" in turn["reply"]
    asyncio.run(chain.run_enqueued(chat.rig))
    assert cards(talking) == [] and talking.fake.submits == []


def test_t10_a_wide_clip_shown_whole_is_made_wide(talking, chat):
    _make_wide(talking)
    made(talking, chat)
    [sent] = talking.fake.submits
    assert sent["payload"].get("aspect_ratio", "16:9") == "16:9"
    [group] = groups(talking)
    assert group["placement"]["canvas"] == "landscape"
    after = save(talking)
    assert all(clip.visual_placement.contain for clip in changes(after))


def _make_wide(world: Any) -> None:
    """The recording is 16:9 and the video shows all of it between bars."""
    from app.kria.recipes import MediaSize
    from app.pipeline.phone_recipe_shared import fit_transform
    from app.services.device_render import make_device_request, pin_device_request

    shown = recipe(world)
    [own] = [track for track in shown.tracks if track.id == "subtitled"]
    source = own.clips[0].source_asset_id
    whole = fit_transform(1920, 1080, shown.canvas, "fit")
    clips = [clip.model_copy(update={"transform": whole}) for clip in own.clips]
    wide = shown.model_copy(
        update={
            "assets": [
                asset.model_copy(update={"natural_size": MediaSize(width=1920, height=1080)})
                if asset.id == source
                else asset
                for asset in shown.assets
            ],
            "tracks": [
                track.model_copy(update={"clips": clips}) if track is own else track
                for track in shown.tracks
            ],
        }
    )
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        plan["_phone_sources_v1"][0]["original"].update(width=1920, height=1080)
        plan["variants"][0]["landscape_fit"] = "fit"
        job.assembly_plan = plan
        request = make_device_request(
            job_id=job.id, variant_id=phone.VARIANT, revision=2, recipe=wide
        )
        pin_device_request(job, request, base_generation=chain.sc.chain.GENERATION)
        db.commit()


def test_t11_an_older_app_is_not_offered_it_and_keeps_it(talking, chat):
    made(talking, chat)
    first = save(talking)
    talking.features = f"{phone.OLD_BUILD},clipEdits"
    from app.services.client_protocol import set_client_features

    set_client_features(talking.features)
    before = len(cards(talking))
    chat(FOG)
    asyncio.run(chain.run_enqueued(chat.rig))
    assert len(cards(talking)) == before
    rendered(talking)
    shown = phone.sections(talking).get("media_overlays") or []
    answer = phone.save(talking, editor_state_version=2, media_overlays=shown[:1])
    assert answer.status_code == 200, answer.text
    assert len(changes(recipe(talking))) == len(changes(first))


def test_t12_the_newest_plays_over_its_seconds_and_the_other_around_it(talking, chat):
    first = made(talking, chat)
    small = made(talking, chat, {**FOG, "from_s": 1.0, "to_s": 3.0})
    after = save(talking)
    clips = sorted(changes(after), key=lambda clip: clip.timeline_start)
    spans = [(c.timeline_start, round(laid.ends(c), 3)) for c in clips]
    assert spans == [(0.0, 1.0), (1.0, 3.0), (3.0, 5.0)]
    assert clips[0].source_asset_id == clips[2].source_asset_id != clips[1].source_asset_id
    assert [ok(call(talking, one))["state"] for one in (first, small)] == ["placed", "placed"]
    again = made(talking, chat, {**FOG, "request": "Fog over all of it"})
    assert [group["id"] for group in groups(talking)] == [f"visual-{again}"]


def test_t13_it_is_no_generated_moment(talking, chat):
    made(talking, chat)
    save(talking)
    listed = ok(talking.http("GET", f"/plan-items/{talking.edit.item_id}/effect-groups"))
    assert listed["groups"] == []
    assert effect_groups.moments(groups(talking)) == []


def test_kria_has_ideas_for_it_only_on_an_app_that_shows_them(talking, monkeypatch):
    from app.services import visual_ideas

    with sync_session() as db:
        from app.services.client_protocol import set_client_features

        set_client_features(talking.features)
        ids = (talking.edit.user_id, talking.edit.item_id)
        video = visual_ideas._video(db, *ids)
        assert [shot.can for shot in video.shots] == [("change_clip",)]
        # The name the editor has for it finds it too.
        assert video.open_to("native-phone-talking-source") == video.shots
        set_client_features(phone.NEW_BUILD)
        with pytest.raises(visual_ideas.AskRefused):
            visual_ideas._video(db, *ids)
    assert generated_scenes is not None


def test_t14_a_long_recording_is_changed_whole_in_parts_that_meet_in_a_pause(
    talking, chat, monkeypatch
):
    with sync_session() as db:
        db.get(
            User, talking.edit.user_id
        ).generated_media_consent_version = LONG_FOOTAGE_CONSENT_VERSION
        db.commit()
    talking.features += ",longClipEdits"
    monkeypatch.setattr(settings, "ai_manual_qa_max_cost_usd", 50.0)
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 3.0)
    talking.fake._media, talking.proxy, talking.orders = None, long.film(), []
    for kind in ("piece", "join"):
        monkeypatch.setattr(
            shot_pieces,
            f"enqueue_{kind}",
            lambda *order, kind=kind: talking.orders.append((kind, order)),
        )
    recut(talking, [(0.0, 9.0), (9.6, 20.0)])
    [ask_id] = asked(talking, chat, SNOW)
    shown = ok(call(talking, ask_id))
    length_s = shown["covers_s"]
    assert length_s > 15
    assert ok(tap(talking, ask_id))["state"] == "making"
    done = long.work(talking)
    assert sorted(set(done)) in (["joined", "made"], ["joined", "made", "waits"])
    with sync_session() as db:
        facts = [
            row.request_metadata["visual_ask"]
            for row in db.scalars(select(GeneratedMediaOperation))
            if "piece" in row.request_metadata.get("visual_ask", {})
        ]
    starts = sorted(fact["piece"][0] / 30 for fact in facts)
    assert len(starts) >= 2
    quiet = facts[0]["seat"]["pauses"]
    assert 9.3 in quiet  # the middle of what was cut out
    for start_s in starts[1:]:
        assert min(abs(start_s + 0.2 - at_s) for at_s in quiet) < 0.04
    assert ok(call(talking, ask_id))["state"] == "placed"
    after = save(talking)
    spans = [(round(c.timeline_start, 2), round(laid.ends(c), 2)) for c in changes(after)]
    assert spans == [(0.0, 9.0), (9.0, round(after.duration, 2))]
    in_step(after)
