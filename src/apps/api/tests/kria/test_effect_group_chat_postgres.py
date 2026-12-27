"""One part of a generated moment is changed from chat (KRI-1819), on real Postgres through the real
turn: message, planner, copilot parser, compile, draft. The copilot's answers are HAND-WRITTEN and
no provider is called. The numbers are the ones of docs/pipelines/video-groups.md.
"""

# ruff: noqa: F811 - the fixtures come from the suite of the moments themselves
from __future__ import annotations

import asyncio
import copy
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete

from app.config import settings
from app.database import sync_session
from app.models import Job, MusicTrack
from app.services.client_protocol import CLIP_GRADE_PROTOCOL
from tests.kria import cutaway_chat_chain as chain
from tests.kria import effect_group_chain as phone
from tests.kria.test_effect_group_edits_postgres import (  # noqa: F401 - fixtures
    another_take,
    changed,
    decide,
    drawn,
    everything,
    listing,
    ok,
    part,
    patch,
    undo_group,
    values,
)
from tests.kria.test_effect_groups_postgres import (  # noqa: F401 - fixtures
    clip,
    groups,
    moments,
    spent,
    world,
)
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

ZOOM = {"framing": {"portrait": {"zoom": 2.5}}}


@pytest.fixture
def chat(moments, monkeypatch):  # noqa: ANN001, ANN201
    rig = chain.install(moments, monkeypatch)

    def say(message: str, *ops: dict, language: str = "en", protocol: int = 99) -> dict:
        answer = {"intent": "edit", "confidence": 0.95, "reply": "Done.", "ops": list(ops)}
        answer["claimed_ops"] = [op["op"] for op in ops]
        spec = {"copilot": answer, "message": message, "language": language}
        return asyncio.run(chain.chat(moments, rig, spec, protocol=protocol))

    say.rig = rig
    return say


def op(name: str, change: dict) -> dict:
    group, child = name.split("/")
    return {"op": "patch_group_child", "group_id": group, "child_id": child, "patch": change}


def rendered(world) -> None:  # noqa: ANN001
    """The phone made the video it saved, so chat may edit it again."""
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        plan["variants"][0]["render_status"] = "ready"
        job.assembly_plan = plan
        db.commit()


def exported(world):  # noqa: ANN001, ANN201
    """What the phone is told to render for the saved video."""
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    return device_status(load_job(world.edit), phone.VARIANT).request.recipe


def shorter(world) -> dict:  # noqa: ANN001
    """The background of the opening ends a little sooner than now."""
    return {"end_s": round(values(listing(world), "opening/picture")["end_s"] - 0.3, 3)}


UNDO = {"op": "undo_last_edit"}


@pytest.fixture
def song(monkeypatch):
    """A published library song a talking video may play. Only its file is not read."""
    from app.kria.render_assets import LibraryRenderAsset, RenderFingerprint

    key = f"kri-1819-{uuid.uuid4().hex[:12]}"
    asset = LibraryRenderAsset(
        id=f"music-{key}",
        catalog="music",
        catalog_id=key,
        generation="5",
        fingerprint=RenderFingerprint(sha256="e" * 64, byte_count=4000),
    )
    monkeypatch.setattr("app.services.render_library.inspect_music_track", lambda *_: asset)
    monkeypatch.setattr(settings, "talking_music_enabled", True)
    monkeypatch.setattr(settings, "talking_library_music_enabled", True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "audioMix", "musicBed", "speechDuck"],
    )
    with sync_session() as db:
        db.add(
            MusicTrack(
                id=key,
                source_url=f"https://example.test/{key}",
                title="Calm",
                artist="Someone",
                audio_gcs_path=f"music/{key}/audio.m4a",
                duration_s=60.0,
                analysis_status="ready",
                published_at=datetime.now(UTC),
            )
        )
        db.commit()
    yield {"track_id": key, "start_s": 10.0, "end_s": 18.0, "gain_db": -18}
    with sync_session() as db:
        db.execute(delete(MusicTrack).where(MusicTrack.id == key))
        db.commit()


def saved(world, **lanes):  # noqa: ANN001, ANN003, ANN201
    lanes["effect_groups"] = phone.sections(world)["effect_groups"]
    answer = phone.save_edit(world, **lanes)
    assert answer.status_code == 200, answer.text
    video = exported(world)
    rendered(world)
    return video


def test_a_title_moved_by_hand_stays_when_chat_changes_only_the_background(moments, chat, song):
    """The acceptance of KRI-1819: by hand, by chat, then Save, reopen and what is exported."""
    world, paid = moments, spent(moments)
    untouched = saved(world, background_music=song)
    [music] = [track for track in untouched.tracks if track.role == "music"]
    assert music.clips[0].source_start == 10.0
    ok(patch(world, "opening/title", {"x_frac": 0.31, "y_frac": 0.22}))
    ok(patch(world, "opening/title", {"font_family": "Playfair Display", "size_px": 96}))
    before = everything(world)

    sooner = shorter(world)
    answer = chat("end the background of the opening sooner", op("opening/picture", sooner))
    assert answer["status"] == "completed", answer
    assert "Updated your edit" in answer["reply"]
    card = part(listing(world), "opening/picture")["row_id"]
    assert changed(before, everything(world)) == {("media_overlays", card), ("record", "opening")}

    video = saved(world)
    reopened = values(listing(world), "opening/title")
    kept = {"x_frac": 0.31, "y_frac": 0.22, "size_px": 96, "font_family": "Playfair Display"}
    assert reopened.items() >= {**kept, "start_s": 0.4, "end_s": 2.9}.items()
    assert values(listing(world), "opening/picture")["end_s"] == sooner["end_s"]

    title, *others = video.text_layers
    assert title.runs[0].text == "Lizbon" and title.runs[0].font_size == 96
    assert (title.anchor_x, title.anchor_y) == pytest.approx((0.31 * 1080, 0.22 * 1920))
    assert (title.start, title.end) == (0.4, 2.9)
    assert others == untouched.text_layers[1:]
    # Only the picture's own clip is another one, and only its end.
    assert video.audio == untouched.audio
    clips, were = (
        [(track.role, clip) for track in made.tracks for clip in track.clips]
        for made in (video, untouched)
    )
    [((_, now), (_, was))] = [pair for pair in zip(clips, were, strict=True) if pair[0] != pair[1]]
    kept = {"source_duration", "visual_placement"}
    assert now.model_dump(exclude=kept) == was.model_dump(exclude=kept)
    assert now.source_duration == pytest.approx(was.source_duration - 0.3)
    assert spent(world) == paid


def test_16_a_line_with_no_place_of_its_own_moves_sideways_only(moments):
    """It is drawn at its named height, whatever fractions its row still holds."""
    world = moments
    lines = phone.sections(world)["text_elements"]
    for line in lines:
        line.pop("position", None)
    phone.write(world, text_elements=lines)
    drawn = saved(world).text_layers[1]
    ok(patch(world, "opening/subtitle", {"x_frac": 0.4}))
    moved = saved(world).text_layers[1]
    assert moved.anchor_y == drawn.anchor_y
    assert (drawn.anchor_x, moved.anchor_x) == (0.5 * 1080, 0.4 * 1080)


@pytest.mark.parametrize(
    ("language", "message", "says"),
    [
        ("en", "make the background of the opening a night scene", "New version"),
        ("tr", "açılışın arka planını gece yap", "Yeni sürüm"),
        ("de", "mach den Hintergrund am Anfang zur Nacht", "Neue Version"),
    ],
)
def test_18_other_pixels_are_answered_with_where_to_start_them(
    moments, chat, monkeypatch, language, message, says
):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    world, before, paid = moments, everything(moments), spent(moments)
    answer = chat(message, op("opening/picture", {"image": "night"}), language=language)
    assert says in answer["reply"]
    assert "Done" not in answer["reply"] and "redo" not in answer["reply"]
    assert everything(world) == before and spent(world) == paid


@pytest.mark.parametrize(
    ("language", "message", "part_name", "change", "says"),
    [
        ("en", "zoom in on the opening's background", "picture", ZOOM, "can't change the framing"),
        (
            "tr",
            "açılışı daha sıcak renklerle yap",
            "grade",
            {"warmth": 0.4},
            "henüz değiştiremiyor",
        ),
        ("de", "zoom am Anfang näher ran", "picture", ZOOM, "noch nicht ändern"),
    ],
)
def test_31_what_no_lane_draws_is_said_and_nothing_is_changed(
    moments, chat, monkeypatch, language, message, part_name, change, says
):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    world, before, paid = moments, everything(moments), spent(moments)
    answer = chat(message, op(f"opening/{part_name}", change), language=language)
    assert says in answer["reply"]
    assert "Done" not in answer["reply"] and "redo" not in answer["reply"]
    assert everything(world) == before and spent(world) == paid


@pytest.mark.parametrize("build", [CLIP_GRADE_PROTOCOL - 1, CLIP_GRADE_PROTOCOL])
def test_31_a_color_is_changed_only_for_a_build_that_draws_it(moments, chat, monkeypatch, build):
    verified = sorted({*settings.phone_render_verified_features, "clipGrade"})
    monkeypatch.setattr(settings, "phone_render_verified_features", verified)
    before, paid = everything(moments), spent(moments)
    answer = chat("warm up the opening", op("opening/grade", {"warmth": 0.4}), protocol=build)
    after = everything(moments)
    assert spent(moments) == paid
    if build < CLIP_GRADE_PROTOCOL:
        assert after == before and "can't change" in answer["reply"]
    else:
        assert answer["status"] == "completed", answer
        assert changed(before, after) == {("record", "opening/grade")}, answer["reply"]


def test_17_a_field_the_part_does_not_have_is_said_and_not_dropped(moments, chat):
    before = everything(moments)
    answer = chat("make the bell red", op("opening/cue", {"color": "#FF0000"}))
    assert "cannot be changed that way" in answer["reply"]
    assert everything(moments) == before


@pytest.mark.parametrize(
    ("name", "change", "touched"),
    [
        ("opening/title", {"color": "#FF0000"}, {("text_elements", "title-1")}),
        ("opening/cue", {"gain": 0.05}, {("sound_effects", "cue-1")}),
        (
            "opening/picture",
            {"framing": {"portrait": {"zoom": 2.5}}},
            {("record", "opening/picture")},
        ),
        ("opening/title", {"texts": {"en": {"text": "LISBON"}}}, {("record", "opening/title")}),
        (
            "opening/picture",
            {"visible": False},
            {("media_overlays", None), ("record", "opening/picture")},
        ),
        (
            "opening/title",
            {"visible": False},
            {("text_elements", "title-1"), ("record", "opening/title")},
        ),
    ],
)
def test_27_undo_that_puts_back_the_row_and_the_record(moments, drawn, chat, name, change, touched):
    world, before = moments, everything(moments)
    card = part(listing(world), "opening/picture")["row_id"]
    touched = {(lane, row_id or card) for lane, row_id in touched}
    answer = chat("change it", op(name, change))
    assert answer["status"] == "completed", answer
    after = everything(world)
    assert changed(before, after) == touched, answer["reply"]

    undone = chat("undo that", UNDO)
    assert undone["status"] == "completed", undone
    assert "I undid" in undone["reply"], undone["reply"]
    assert everything(world) == before


def test_27_undo_that_is_gone_once_the_moment_was_changed_by_hand(moments, drawn, chat):
    chat("warmer", op("opening/grade", {"warmth": 0.6}))
    ok(patch(moments, "opening/grade", {"warmth": 0.9}))
    before = everything(moments)
    chat("undo that", UNDO)
    assert everything(moments) == before


def test_24_a_moments_own_undo_takes_back_what_chat_did_to_it_only(moments, chat):
    world, before = moments, everything(moments)
    chat("red title", op("opening/title", {"color": "#FF0000"}))
    ok(patch(world, "goals/picture", {"end_s": 10.4}))
    ok(undo_group(world, "opening"))
    left = {key[1] for key in changed(before, everything(world))}
    assert left == {"goals", part(listing(world), "goals/picture")["row_id"]}


def test_hidden_from_chat_and_shown_again_after_a_save(moments, chat):
    world, before = moments, everything(moments)
    chat("hide the background", op("opening/picture", {"visible": False}))
    saved = phone.save_edit(world, effect_groups=phone.sections(world)["effect_groups"])
    assert saved.status_code == 200, saved.text
    rendered(world)
    answer = chat("show it again", op("opening/picture", {"visible": True}))
    assert answer["status"] == "completed", answer
    assert values(listing(world), "opening/picture")["visible"] is True, answer["reply"]
    card = part(listing(world), "opening/picture")["row_id"]
    now = everything(world)["media_overlays", card]
    was = before["media_overlays", card]
    keys = ("start_s", "end_s", "display_mode", "src_gcs_path")
    assert [now[0].get(key) for key in keys] == [was[0].get(key) for key in keys]


def test_19_a_take_accepted_on_the_phone_is_what_chat_edits_next(moments, chat):
    world = moments
    second = another_take(world, world.opening["id"])
    ok(decide(world, "opening", second, "accept"))
    before = everything(world)
    chat("end it sooner", op("opening/picture", shorter(world)))
    assert changed(before, everything(world))
    assert groups(world)["opening"]["active_take_id"] == second


@pytest.mark.parametrize("closed", ["switch", "account", "build", "no moment"])
def test_28_the_prompt_is_todays_without_the_switch_the_token_or_a_moment(
    moments, chat, monkeypatch, closed
):
    from app.services.client_protocol import set_client_features

    world = moments
    if closed == "switch":
        monkeypatch.setattr(settings, "effect_groups_enabled", False)
    elif closed == "account":
        monkeypatch.setattr(settings, "effect_groups_user_ids", ["someone-else"])
    elif closed == "build":
        set_client_features(phone.OLD_BUILD)
    else:
        phone.write(world, effect_groups=[])
    before = everything(world)
    chat("red title", op("opening/title", {"color": "#FF0000"}))
    asked = "".join(chat.rig.copilot.prompts)
    assert asked
    assert "GENERATED MOMENTS" not in asked and "patch_group_child:" not in asked
    assert everything(world) == before


def test_two_parts_in_one_message_and_a_refused_one_is_told(moments, chat):
    world, before = moments, everything(moments)
    answer = chat(
        "red title, and make the bell bigger",
        op("opening/title", {"color": "#FF0000"}),
        op("opening/cue", {"size_px": 90}),
    )
    assert changed(before, everything(world)) == {("text_elements", "title-1")}
    assert "cannot be changed that way" in answer["reply"]
