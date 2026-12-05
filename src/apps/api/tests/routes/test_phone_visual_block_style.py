"""KRI-1771: zoom and animation on a photo or video the creator added to a phone edit.

Editor -> Visuals -> an added photo -> Animation said "Advanced visual editing isn't available
for this edit yet": every phone Save refused a media Visual block's ``editor_style``, and the
editor map never offered it. The app's preview already drew it (`NativeEditorRenderCompiler`
hands the saved style to `VisualMediaPlacement.editorStyle`), so the gap was Save + capability.

Ways this could fail, written down before the change, each pinned below:

1. The app offers Animation but Save refuses it (the reported dead end): every phone Save that
   keeps ``visual_blocks`` open (Voiceover, Voiceover montage, Talking) compiles a styled block.
2. Save accepts the style but the compile drops it: the pinned clip carries it on
   ``visual_placement.editor_style``, on top and full screen, with its window untouched.
3. Preview and export draw it differently: the clip mirrors the preview compiler field for field;
   ``tests/fixtures/visual-block-style-parity/v1.json`` pins it here and `VisualBlockStyleTests`
   renders the same clips through the device compositor.
4. An app build that can't decode a style is sent the recipe: it is told to update (426
   ``card_style``) instead of failing the job.
5. A closed gate (``cardStyle`` token off, a build below protocol 44) still offers the control,
   or a stale client saves a new style past it: the capability is absent and Save refuses a NEW
   or CHANGED style, while a stored one survives and clearing one always works.
6. A plain or reset style changes an untouched block's bytes or forces an app update: it
   compiles to no style.
7. The capability leaks onto cloud edits or a closed Visuals lane: present only on a device edit
   whose Visuals lane is open.
8. Opening the style opens the angle too, past the tilt kill switch (``media_tilt_enabled``,
   default off): a tilted block is still refused on a phone edit, exactly as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.routes.generative_jobs as gj
from app.pipeline.phone_editor_visuals import compile_editor_media_track, restyled_block_ids
from app.pipeline.phone_narrated_plan import EDITOR_MEDIA_TRACK_ID
from app.routes import device_render
from app.services.client_protocol import (
    CARD_STYLE_PROTOCOL,
    clear_request_context,
    set_client_protocol,
)
from app.services.device_render import device_status
from app.services.phone_rollout import recipe_has_styled_card
from tests.routes import test_phone_subtitled_editor_media as talking
from tests.routes import test_phone_voiceover_editor_media as voiceover
from tests.services import test_phone_visuals as pool

_PARITY_PATH = Path(__file__).parents[5] / "tests/fixtures/visual-block-style-parity/v1.json"


@pytest.fixture(autouse=True)
def _request_context():
    clear_request_context()
    yield
    clear_request_context()


def _animation(entrance="none", exit="none", loop="none", speed=1) -> dict:
    return {"version": 1, "entrance": entrance, "exit": exit, "loop": loop, "speed": speed}


def _style(fit_mode="contain", zoom=1, **animation) -> dict:
    """What the app's editor writes (`NativeVisualAuthoring.style`): the fit mirrors the block's
    transform, contain unless it was set."""
    return {
        "version": 1,
        "rotation_deg": 0,
        "fit_mode": fit_mode,
        "zoom": zoom,
        "animation": _animation(**animation),
    }


_FADE_IN_SLIDE_OUT = _style(entrance="fade", exit="slide")


def _open_style(monkeypatch, *, protocol=CARD_STYLE_PROTOCOL, verified=True):
    tokens = [t for t in gj.settings.phone_render_verified_features if t != "cardStyle"]
    if verified:
        tokens.append("cardStyle")
    monkeypatch.setattr(gj.settings, "phone_render_verified_features", tokens)
    set_client_protocol(protocol)


def _voiceover_job(monkeypatch, archetype="narrated", **style_gate):
    voiceover._enable(monkeypatch, protocol=CARD_STYLE_PROTOCOL)
    _open_style(monkeypatch, **style_gate)
    return voiceover._media_job(archetype)


def _media_clips(job, vid):
    recipe = device_status(job, vid).request.recipe
    track = next((t for t in recipe.tracks if t.id == EDITOR_MEDIA_TRACK_ID), None)
    return recipe, {clip.id: clip for clip in (track.clips if track else [])}


# --- capability ---------------------------------------------------------------------------


@pytest.mark.parametrize("archetype", ["narrated", "voiceover"])
def test_a_voiceover_edit_offers_animation_on_an_added_photo_or_video(monkeypatch, archetype):
    job, _vid = _voiceover_job(monkeypatch, archetype)
    variant = job.assembly_plan["variants"][0]

    caps = gj._editor_capabilities(job, variant)

    assert caps["visual_block_style"] is True
    assert caps["visual_blocks"] is True
    assert caps["visual_editor_style"] is False, "the fit and the rest of the style stay closed"


def test_a_talking_edit_offers_it_on_an_added_picture_too(monkeypatch):
    job, variant = talking._talking_job(monkeypatch)
    _open_style(monkeypatch)

    assert gj._editor_capabilities(job, variant)["visual_block_style"] is True


@pytest.mark.parametrize(
    "gate",
    [
        {"verified": False},
        {"protocol": CARD_STYLE_PROTOCOL - 1},
    ],
    ids=["cardStyle-token-off", "build-below-44"],
)
def test_a_closed_style_gate_leaves_the_map_exactly_as_before(monkeypatch, gate):
    job, _vid = _voiceover_job(monkeypatch)
    variant = job.assembly_plan["variants"][0]
    opened = gj._editor_capabilities(job, variant)

    _open_style(monkeypatch, **gate)
    closed = gj._editor_capabilities(job, variant)

    assert "visual_block_style" not in closed
    assert {k: v for k, v in opened.items() if k != "visual_block_style"} == closed


def test_the_capability_needs_a_device_edit_with_the_visuals_lane_open(monkeypatch):
    _open_style(monkeypatch)
    device = {"render_destination": "device"}

    assert gj._visual_block_style_capability(device, {"visual_blocks": True}) is True
    assert gj._visual_block_style_capability(device, {"visual_blocks": False}) is False
    assert gj._visual_block_style_capability(device, {}) is False
    cloud = {"render_destination": "cloud"}
    assert gj._visual_block_style_capability(cloud, {"visual_blocks": True}) is False


# --- Save -> pinned recipe ----------------------------------------------------------------


def test_a_fade_in_and_slide_out_reach_the_recipe_on_top_and_full_screen(monkeypatch):
    job, vid = _voiceover_job(monkeypatch)
    fullscreen_style = _style(zoom=2, entrance="fade", exit="fade", speed=2)

    voiceover.save(
        job,
        vid,
        visual_blocks=[
            voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT),
            voiceover._video_block(
                editor_style=fullscreen_style,
                transform={"fit_mode": "contain", "zoom": 2},
            ),
        ],
    )

    recipe, clips = _media_clips(job, vid)
    photo = clips["editor-media-photo-layer"].visual_placement
    assert photo.editor_style.animation.entrance == "fade"
    assert photo.editor_style.animation.exit == "slide"
    assert photo.width_fraction == pytest.approx(0.4), "on top, its size is untouched"
    assert (photo.window_start, photo.window_end) == (1.0, 3.0), "its timing is untouched"
    assert (photo.fade_in, photo.fade_out) == (False, False)
    video = clips["editor-media-video-layer"].visual_placement
    assert video.width_fraction is None, "full screen"
    assert video.editor_style.animation.entrance == "fade"
    assert video.editor_style.animation.speed == 2
    assert video.zoom == 2, "a full-screen block's zoom is the transform's, as in the preview"
    assert (video.window_start, video.window_end) == (4.0, 7.0)
    assert recipe_has_styled_card(recipe)
    saved = {b["id"]: b for b in job.assembly_plan["variants"][0]["visual_blocks"]}
    assert saved["photo-layer"]["editor_style"] == _FADE_IN_SLIDE_OUT
    assert saved["video-layer"]["editor_style"] == fullscreen_style


def test_a_voiceover_montage_save_compiles_the_style(monkeypatch):
    job, vid = _voiceover_job(monkeypatch, "voiceover")

    voiceover.save(
        job, vid, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]
    )

    _, clips = _media_clips(job, vid)
    style = clips["editor-media-photo-layer"].visual_placement.editor_style
    assert (style.animation.entrance, style.animation.exit) == ("fade", "slide")


def test_a_talking_save_compiles_the_style(monkeypatch):
    job, _variant = talking._talking_job(monkeypatch)
    _open_style(monkeypatch)

    talking.save(job, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)])

    clip = talking._media(talking._recipe(job)).clips[0]
    assert clip.visual_placement.editor_style.animation.entrance == "fade"


def test_the_style_survives_a_later_sound_save_and_a_display_mode_switch(monkeypatch):
    job, vid = _voiceover_job(monkeypatch)
    voiceover._fake_inspect(monkeypatch)
    voiceover.save(
        job, vid, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]
    )
    _, before = _media_clips(job, vid)

    voiceover.save(job, vid, sound_effects=[voiceover._sfx_payload()])
    _, after_sound = _media_clips(job, vid)
    assert after_sound == before

    voiceover.save(
        job,
        vid,
        visual_blocks=[
            voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT, display_mode="fullscreen")
        ],
    )
    _, switched = _media_clips(job, vid)
    placement = switched["editor-media-photo-layer"].visual_placement
    assert placement.width_fraction is None
    assert placement.editor_style.animation.exit == "slide"


def test_a_plain_style_compiles_exactly_like_no_style(monkeypatch):
    job, vid = _voiceover_job(monkeypatch)
    voiceover.save(job, vid, visual_blocks=[voiceover._photo_block()])
    recipe, untouched = _media_clips(job, vid)
    assert not recipe_has_styled_card(recipe)

    voiceover.save(job, vid, visual_blocks=[voiceover._photo_block(editor_style=_style())])

    recipe, reset = _media_clips(job, vid)
    assert reset == untouched
    assert not recipe_has_styled_card(recipe), "no app update needed for a block left plain"


def test_a_tilted_block_is_still_refused_with_the_style_open(monkeypatch):
    job, vid = _voiceover_job(monkeypatch)
    voiceover.save(job, vid, visual_blocks=[voiceover._photo_block()])
    before = json.dumps(job.assembly_plan, sort_keys=True, default=str)
    tilted = {**_style(entrance="fade"), "rotation_deg": 30}

    with pytest.raises(HTTPException):
        voiceover.save(job, vid, visual_blocks=[voiceover._photo_block(editor_style=tilted)])

    assert json.dumps(job.assembly_plan, sort_keys=True, default=str) == before


@pytest.mark.parametrize(("protocol", "refused"), [(CARD_STYLE_PROTOCOL - 1, True), (44, False)])
def test_a_build_below_the_style_protocol_is_told_to_update(monkeypatch, protocol, refused):
    job, vid = _voiceover_job(monkeypatch)
    voiceover.save(
        job, vid, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]
    )
    recipe, _ = _media_clips(job, vid)

    set_client_protocol(protocol)
    status = SimpleNamespace(request=SimpleNamespace(recipe=recipe))
    detail = device_render._client_update_detail(SimpleNamespace(assembly_plan={}), {}, status)

    assert detail == (
        {"code": "client_update_required", "feature": "card_style", "minimum_client_protocol": 44}
        if refused
        else None
    )


@pytest.mark.parametrize(
    "gate", [{"verified": False}, {"protocol": CARD_STYLE_PROTOCOL - 1}], ids=["token", "build"]
)
def test_a_new_style_is_refused_while_the_gate_is_closed(monkeypatch, gate):
    job, vid = _voiceover_job(monkeypatch, **gate)

    with pytest.raises(HTTPException) as error:
        voiceover.save(
            job, vid, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]
        )

    assert error.value.status_code == 422
    assert "animating an added photo or video isn't available" in str(error.value.detail)


def test_a_stored_style_survives_a_closed_gate_and_can_still_be_cleared(monkeypatch):
    job, vid = _voiceover_job(monkeypatch)
    voiceover.save(
        job, vid, visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]
    )

    _open_style(monkeypatch, verified=False)
    voiceover.save(
        job,
        vid,
        visual_blocks=[voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT, x_frac=0.7)],
    )
    _, kept = _media_clips(job, vid)
    placement = kept["editor-media-photo-layer"].visual_placement
    assert placement.editor_style.animation.exit == "slide"
    assert placement.x_fraction == 0.7

    with pytest.raises(HTTPException):
        voiceover.save(
            job, vid, visual_blocks=[voiceover._photo_block(editor_style=_style(entrance="pop"))]
        )
    voiceover.save(job, vid, visual_blocks=[voiceover._photo_block(editor_style=_style())])
    _, cleared = _media_clips(job, vid)
    assert cleared["editor-media-photo-layer"].visual_placement.editor_style is None


def test_only_a_new_or_changed_style_counts_as_restyled():
    held = [voiceover._photo_block(editor_style=_FADE_IN_SLIDE_OUT)]

    assert restyled_block_ids(held, held) == []
    assert restyled_block_ids([voiceover._photo_block(editor_style=_style())], held) == []
    assert restyled_block_ids([voiceover._photo_block()], held) == []
    assert restyled_block_ids([voiceover._photo_block(editor_style=_style(exit="fade"))], held) == [
        "photo-layer"
    ]
    assert restyled_block_ids(held, None) == ["photo-layer"]
    assert restyled_block_ids([{"kind": "montage", "id": "m"}, "junk"], held) == []


# --- parity with the device ---------------------------------------------------------------


def _parity_clip(block: dict) -> dict:
    assets: dict = {}
    manifest: dict = {}
    track = compile_editor_media_track(
        [block],
        visuals=(pool.photo_visual(),),
        timeline_duration_s=4.0,
        assets=assets,
        manifest=manifest,
    )
    return track.clips[0].model_dump(mode="json")


@pytest.mark.parametrize(
    "case", json.loads(_PARITY_PATH.read_text())["cases"], ids=lambda case: case["name"]
)
def test_the_block_clip_the_compile_writes_is_the_one_the_device_parity_fixture_pins(case):
    """`VisualBlockStyleTests` decodes these same clips with the app's recipe codec and draws them
    through the device compositor; the app's preview compiler reads the same ``block``."""
    assert _parity_clip(case["block"]) == case["clip"]
