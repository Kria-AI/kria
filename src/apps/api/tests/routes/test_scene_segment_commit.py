"""KRI-1715: a made scene plays as its own part of a phone Talking video.

The whole path with nothing stubbed but the model's JSON: chat base -> snapshot -> parser ->
compile (the draft the scene set or chat writes) -> the real editor Save -> the recompiled phone
recipe -> the editor's next read. Rows follow the failure list in
docs/pipelines/generated-scenes.md ("A scene as its own segment").
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.agents.edit_copilot import _parse_op, _ParseState
from app.config import settings
from app.kria.device_render import make_device_request
from app.kria.recipes import Canvas
from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes, SubtitledSoundEffect
from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
from app.pipeline.phone_subtitled_title import talking_title_element
from app.routes import generative_jobs as gj
from app.services.client_protocol import (
    SCENE_SEGMENTS_FEATURE,
    clear_request_context,
    set_client_features,
    set_client_protocol,
)
from app.services.device_render import device_status, pin_device_request
from app.services.generated_overlay_pool import PoolAsset
from app.services.kria_editor_ops import (
    KriaEditorOpError,
    build_editor_snapshot,
    compile_editor_ops,
    project_editor_draft,
)
from app.services.phone_sources import (
    PHONE_SOURCES_FIELD,
    PHONE_VISUALS_FIELD,
    PhoneVisualBinding,
)
from app.services.phone_subtitled_editor import project_phone_subtitled_editor_sections
from tests.pipeline.test_phone_subtitled_plan import (
    _binding,
    _overlay_card,
    _photo_visual,
    _resolved_sfx,
)
from tests.routes.test_phone_subtitled_editor_commit import _enable_subtitled_editor

TAKE_S = 10.0
SCENE_S = 3.0
OPENING, BETWEEN = "scene-opening", "scene-between"


def _words(text: str, start: float, step: float = 0.4) -> list[dict]:
    return [
        {
            "text": w,
            "start_s": round(start + i * step, 3),
            "end_s": round(start + i * step + 0.3, 3),
        }
        for i, w in enumerate(text.split())
    ]


def _cue(text: str, start: float) -> dict:
    words = _words(text, start)
    return {
        "id": f"cue-{start}",
        "text": text,
        "start_s": words[0]["start_s"],
        "end_s": words[-1]["end_s"],
        "words": words,
    }


CUES = [
    _cue("we lined up in a four three three", 0.5),
    _cue("watch the left winger cut inside", 4.0),
    _cue("that run broke the game open", 7.0),
]
# Between the first and second sentence: the first ends at 3.6, the second starts at 4.0.
GAP_S = 3.8


@pytest.fixture(autouse=True)
def _phone_build():
    """The make and Save requests come from a build that shows a paused take."""
    clear_request_context()
    set_client_protocol(settings.scene_segments_min_client_protocol)
    set_client_features(SCENE_SEGMENTS_FEATURE)
    yield
    clear_request_context()


def _scene(media_id: str) -> PhoneVisualBinding:
    return PhoneVisualBinding(
        media_id=media_id,
        gcs_path=f"users/owner/plan/item/pool/{media_id}/abc.mp4",
        generation="5",
        sha256=("c" if media_id == OPENING else "d") * 64,
        byte_count=4096,
        kind="video",
        duration_s=SCENE_S,
        width=1080,
        height=1920,
    )


def _text_rows() -> list[dict]:
    """Her hook title at the start, and a line said across the gap between two sentences."""
    title = talking_title_element(
        "Our 4-3-3",
        duration_s=2.0,
        first_word_end_s=None,
        timeline_duration_s=TAKE_S,
        canvas=Canvas(width=1080, height=1920),
    )
    return [title, {**title, "id": "note", "text": "the winger", "start_s": 3.0, "end_s": 5.0}]


def segment_job(monkeypatch, *, card=None, text: bool = False, closing: bool = False):
    _enable_subtitled_editor(monkeypatch)
    for flag in ("phone_sfx_speech_duck_enabled",):
        monkeypatch.setattr(settings, flag, False)
    for flag in (
        "generated_scenes_enabled",
        "phone_subtitled_fullscreen_overlays_enabled",
        "phone_subtitled_video_overlays_enabled",
        "phone_subtitled_title_enabled",
        "phone_talking_closing_card_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    speaker = _binding(duration_s=TAKE_S)
    photo = _photo_visual()
    scenes = (_scene(OPENING), _scene(BETWEEN))
    lanes = PhoneSubtitledLanes(
        overlays=[card or _overlay_card(start_s=3.0, end_s=5.0)],
        # One sound before the pause, one that starts just before it and plays across it.
        sound_effects=[
            _resolved_sfx(),
            _resolved_sfx(request=SubtitledSoundEffect(id="sfx-2", catalog_id="pop", at_s=3.5)),
        ],
    )
    rows = _text_rows() if text else []
    recipe = compile_phone_subtitled_plan(
        (speaker,),
        caption_cues=CUES,
        visuals=(photo, *scenes),
        lanes=lanes,
        text_elements=rows,
        text_elements_user_edited=bool(rows),
        **({"closing_card": {"duration_s": 1.5, "background_color": "#101010"}} if closing else {}),
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [speaker.model_dump(mode="json")],
            PHONE_VISUALS_FIELD: [v.model_dump(mode="json") for v in (photo, *scenes)],
            "variants": [
                {
                    "variant_id": "subtitled",
                    "resolved_archetype": "subtitled",
                    "render_destination": "device",
                    "render_status": "awaiting_device",
                    "render_generation_id": "first",
                    "duration_s": recipe.duration,
                    "caption_cues": CUES,
                    "voiceover_caption_style": "sentence",
                    "output_url": "https://storage.example/out.mp4",
                    **({"text_elements": rows, "text_elements_user_edited": True} if rows else {}),
                }
            ],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=recipe),
        base_generation="first",
    )
    return job


def _pool() -> dict[str, PoolAsset]:
    return {
        media_id: PoolAsset(f"users/owner/plan/item/pool/{media_id}/abc.mp4", "scene", SCENE_S)
        for media_id in (OPENING, BETWEEN)
    }


def _chat(job, raw_ops: list[dict]):
    variant = job.assembly_plan["variants"][0]
    base = project_editor_draft(variant, {}, job)
    snapshot = build_editor_snapshot(
        job,
        base,
        clip_context={
            "generated_overlay_pool": [
                {"id": key, "kind": "scene", "subject": key, "duration_s": SCENE_S}
                for key in (OPENING, BETWEEN)
            ]
        },
    )
    ops = [_parse_op(raw, snapshot, _ParseState(0.9)) for raw in raw_ops]
    return base, snapshot, ops


def _draft_and_save(job, raw_ops: list[dict]):
    base, snapshot, ops = _chat(job, raw_ops)
    assert None not in ops, f"the parser dropped {raw_ops}"
    compiled = compile_editor_ops(job, base, ops, pool_assets=_pool())
    variant = job.assembly_plan["variants"][0]
    payload = compiled.payload.model_copy(
        update={"base_generation": gj.variant_render_baseline(variant)}
    )
    gj.prepare_editor_commit(job, "subtitled", payload, user_id="owner", plan_item_id="item")
    return compiled


def _recipe(job):
    return device_status(job, "subtitled").request.recipe


def _main(job) -> list[tuple[str, str, float, float, float, float]]:
    track = next(t for t in _recipe(job).tracks if t.id == "subtitled")
    return [
        (
            c.id,
            c.source_asset_id,
            round(c.timeline_start, 3),
            round(c.source_start, 3),
            round(c.source_duration, 3),
            c.volume,
        )
        for c in sorted(track.clips, key=lambda c: c.timeline_start)
    ]


def _caption_starts(job) -> list[float]:
    return sorted(
        round(layer.start, 3) for layer in _recipe(job).text_layers if "caption" in layer.id
    )


def _segments(job) -> list[dict]:
    rows = job.assembly_plan["variants"][0].get("media_overlays") or []
    return [r for r in rows if r.get("display_mode") == "segment"]


def test_an_opening_scene_plays_first_and_her_take_starts_at_its_first_second(monkeypatch):
    job = segment_job(monkeypatch)
    before = _caption_starts(job)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": OPENING, "at_s": 0}])

    assert _main(job) == [
        ("insert-0", f"visual-{OPENING}", 0.0, 0.0, SCENE_S, 0),
        ("clip-0", "clip-0", SCENE_S, 0.0, TAKE_S, 1),
    ]
    assert _recipe(job).duration == pytest.approx(TAKE_S + SCENE_S)
    assert _caption_starts(job) == [round(t + SCENE_S, 3) for t in before]
    sfx = next(t for t in _recipe(job).tracks if t.id == "sfx")
    assert sfx.clips[0].timeline_start == pytest.approx(1.0 + SCENE_S)
    receipt = job.assembly_plan["variants"][0]["phone_insert_clips"]
    assert receipt["placed"][0]["media_id"] == OPENING and receipt["placed"][0]["scene"] is True
    # The editor's next read shows the scene as its own part, where the recipe plays it.
    (row,) = _segments(job)
    assert (row["start_s"], row["end_s"]) == (0.0, SCENE_S)


def test_a_scene_between_two_sentences_loses_no_word_and_splits_the_card_across_it(monkeypatch):
    job = segment_job(monkeypatch)
    before = _caption_starts(job)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])

    assert _main(job) == [
        ("clip-0", "clip-0", 0.0, 0.0, GAP_S, 1),
        ("insert-0", f"visual-{BETWEEN}", GAP_S, 0.0, SCENE_S, 0),
        ("clip-1", "clip-0", GAP_S + SCENE_S, GAP_S, TAKE_S - GAP_S, 1),
    ]
    # Both sounds start before the pause: the one already playing plays on over the scene.
    sfx = next(t for t in _recipe(job).tracks if t.id == "sfx")
    assert sorted(round(c.timeline_start, 3) for c in sfx.clips) == [1.0, 3.5]
    # Every word: before the pause where it was, after it later by the scene.
    starts = _caption_starts(job)
    assert starts == [round(t + (SCENE_S if t >= GAP_S else 0), 3) for t in before]
    cards = [
        r
        for r in job.assembly_plan["variants"][0]["media_overlays"]
        if r["id"] != f"scene-segment-{BETWEEN}"
    ]
    assert [(c["id"], c["start_s"], c["end_s"]) for c in cards] == [
        ("card-1", 3.0, GAP_S),
        ("card-1-b", GAP_S + SCENE_S, 5.0 + SCENE_S),
    ]


def test_a_point_inside_a_word_moves_to_the_end_of_that_word(monkeypatch):
    job = segment_job(monkeypatch)
    # "winger" is said 5.2-5.5.
    compiled = _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": 5.3}])
    (row,) = [r for r in compiled.payload.media_overlays if r["display_mode"] == "segment"]
    assert row["start_s"] == pytest.approx(5.5)
    # The caption the pause cut in two: one id before it, `-b` after, each word once.
    split = [c for c in compiled.payload.caption_cues if c["id"].startswith("cue-4.0")]
    assert [c["id"] for c in split] == ["cue-4.0", "cue-4.0-b"]
    assert [w["text"] for c in split for w in c["words"]] == CUES[1]["text"].split()
    # The row the Save writes back is the draft's: Undo finds it by that id.
    assert [r["id"] for r in _segments(job)] == [row["id"]]


def test_two_scenes_at_one_point_play_in_order_and_a_second_save_keeps_them(monkeypatch):
    job = segment_job(monkeypatch)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])
    _draft_and_save(
        job, [{"op": "add_scene_segment", "asset_id": OPENING, "at_s": GAP_S + SCENE_S}]
    )
    first = _main(job)
    assert [c[1] for c in first if c[0].startswith("insert-")] == [
        f"visual-{BETWEEN}",
        f"visual-{OPENING}",
    ]
    assert _recipe(job).duration == pytest.approx(TAKE_S + 2 * SCENE_S)
    # A caption-only Save keeps both scenes, in order, and shifts nothing twice.
    variant = job.assembly_plan["variants"][0]
    gj.prepare_editor_commit(
        job,
        "subtitled",
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            caption_cues=variant["caption_cues"],
        ),
        user_id="owner",
        plan_item_id="item",
    )
    assert _main(job) == first


def test_a_point_inside_another_pause_is_refused_in_words(monkeypatch):
    job = segment_job(monkeypatch)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])
    base, _snapshot, ops = _chat(
        job, [{"op": "add_scene_segment", "asset_id": OPENING, "at_s": GAP_S + 1.0}]
    )
    with pytest.raises(KriaEditorOpError, match="paused there"):
        compile_editor_ops(job, base, ops, pool_assets=_pool())


def test_taking_the_scene_out_closes_the_gap(monkeypatch):
    job = segment_job(monkeypatch)
    plain = _main(job)
    starts = _caption_starts(job)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])
    index = next(
        i
        for i, row in enumerate(job.assembly_plan["variants"][0]["media_overlays"])
        if row["display_mode"] == "segment"
    )
    _draft_and_save(job, [{"op": "remove_overlay", "overlay_index": index}])

    assert _recipe(job).duration == pytest.approx(TAKE_S)
    assert _caption_starts(job) == starts
    # The take plays in two parts that meet at the pause: the same seconds, back to back.
    assert sum(c[4] for c in _main(job)) == pytest.approx(sum(c[4] for c in plain))
    assert not _segments(job)
    assert not job.assembly_plan["variants"][0].get("phone_insert_clips")


def test_a_scene_row_whose_length_was_edited_is_refused_at_save(monkeypatch):
    job = segment_job(monkeypatch)
    compiled = _draft_and_save(
        job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}]
    )
    rows = [
        {**r, "end_s": r["end_s"] - 1.0} if r["display_mode"] == "segment" else r
        for r in compiled.payload.media_overlays
    ]
    variant = job.assembly_plan["variants"][0]
    with pytest.raises(HTTPException) as error:
        gj.prepare_editor_commit(
            job,
            "subtitled",
            gj.EditorCommitRequest(
                base_generation=gj.variant_render_baseline(variant), media_overlays=rows
            ),
            user_id="owner",
            plan_item_id="item",
        )
    assert error.value.status_code == 422


def test_an_older_build_is_not_offered_the_pause(monkeypatch):
    job = segment_job(monkeypatch)
    clear_request_context()
    set_client_protocol(settings.scene_segments_min_client_protocol)
    _base, snapshot, ops = _chat(
        job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}]
    )
    assert "scene_segment" not in snapshot["allowed_op_families"]
    assert ops == [None]


def test_the_editor_reads_a_saved_scene_row_and_its_file_like_any_card(monkeypatch):
    """KRI-1737: the iPhone previews a pinned scene from the editor read: the row in its cards
    and the row's file in the source pool, under the row's id."""
    job = segment_job(monkeypatch)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])
    (row,) = _segments(job)
    [variant] = gj._variants_for_response(job)
    assert [r["id"] for r in variant["media_overlays"] if r.get("display_mode") == "segment"] == [
        row["id"]
    ]
    assets = gj._native_editor_assets(
        job, "subtitled", sign_url=lambda path, _ttl: f"https://x/{path}"
    )
    (pooled,) = [a for a in assets if a["id"] == row["id"]]
    assert pooled["kind"] == "media_overlay"
    assert pooled["source_url"] == f"https://x/{row['src_gcs_path']}"


def test_an_older_build_keeps_a_scene_it_leaves_alone_and_must_update_to_change_one(monkeypatch):
    """KRI-1737: the editor read sends the segment row to every build. One below the floor (or
    without `sceneSegments`) cannot lock it, so it may drag or delete it like a card; the pause
    and the lanes after it would not move with it. Its Save keeps an untouched row and refuses
    a changed one instead of desyncing every caption after the scene."""
    job = segment_job(monkeypatch)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S}])
    pinned = _main(job)
    rows = project_phone_subtitled_editor_sections(
        job.assembly_plan, job.assembly_plan["variants"][0]
    )["media_overlays"]
    assert [r["id"] for r in rows if r["display_mode"] == "segment"] == [f"scene-segment-{BETWEEN}"]

    def save(media_overlays):
        variant = job.assembly_plan["variants"][0]
        gj.prepare_editor_commit(
            job,
            "subtitled",
            gj.EditorCommitRequest(
                base_generation=gj.variant_render_baseline(variant), media_overlays=media_overlays
            ),
            user_id="owner",
            plan_item_id="item",
        )

    moved = [
        {**r, "start_s": r["start_s"] + 1.0, "end_s": r["end_s"] + 1.0}
        if r["display_mode"] == "segment"
        else r
        for r in rows
    ]
    deleted = [r for r in rows if r["display_mode"] != "segment"]
    for protocol, features in (
        (settings.scene_segments_min_client_protocol - 1, SCENE_SEGMENTS_FEATURE),
        (settings.scene_segments_min_client_protocol, ""),
    ):
        clear_request_context()
        set_client_protocol(protocol)
        set_client_features(features)
        save(rows)
        assert _main(job) == pinned, "left alone, the scene stays where the recipe plays it"
        for changed in (moved, deleted):
            with pytest.raises(HTTPException) as refused:
                save(changed)
            assert refused.value.status_code == 426
            assert refused.value.detail == {
                "code": "client_update_required",
                "feature": "scene_segments",
                "minimum_client_protocol": settings.scene_segments_min_client_protocol,
            }
            assert _main(job) == pinned


def test_a_lane_the_pause_cannot_move_refuses_it(monkeypatch):
    job = segment_job(monkeypatch)
    job.assembly_plan["variants"][0]["color_moments"] = {
        "moments": [{"id": "m1", "start_s": 1.0, "end_s": 2.0, "look": "black_and_white"}]
    }
    _base, snapshot, _ops = _chat(job, [])
    assert "scene_segment" not in snapshot["allowed_op_families"]


def test_a_save_keeps_a_pinned_scene_after_scenes_are_switched_off(monkeypatch):
    job = segment_job(monkeypatch)
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": OPENING, "at_s": 0}])
    pinned = _main(job)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    variant = job.assembly_plan["variants"][0]
    sections = project_phone_subtitled_editor_sections(job.assembly_plan, variant)
    gj.prepare_editor_commit(
        job,
        "subtitled",
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            media_overlays=sections["media_overlays"],
        ),
        user_id="owner",
        plan_item_id="item",
    )
    assert _main(job) == pinned


def test_one_bundle_with_an_opening_and_a_between_scene_reads_both_seconds_on_her_clock(
    monkeypatch,
):
    job = segment_job(monkeypatch)
    before = _caption_starts(job)
    _draft_and_save(
        job,
        [
            {"op": "add_scene_segment", "asset_id": OPENING, "at_s": 0},
            {"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S},
        ],
    )
    assert _main(job) == [
        ("insert-0", f"visual-{OPENING}", 0.0, 0.0, SCENE_S, 0),
        ("clip-0", "clip-0", SCENE_S, 0.0, GAP_S, 1),
        ("insert-1", f"visual-{BETWEEN}", GAP_S + SCENE_S, 0.0, SCENE_S, 0),
        ("clip-1", "clip-0", GAP_S + 2 * SCENE_S, GAP_S, TAKE_S - GAP_S, 1),
    ]
    assert _caption_starts(job) == [
        round(t + SCENE_S + (SCENE_S if t >= GAP_S else 0), 3) for t in before
    ]


def test_text_rows_move_with_the_scenes_and_keep_their_order(monkeypatch):
    job = segment_job(monkeypatch, text=True)
    _draft_and_save(
        job,
        [
            {"op": "add_scene_segment", "asset_id": OPENING, "at_s": 0},
            {"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": GAP_S},
        ],
    )
    rows = job.assembly_plan["variants"][0]["text_elements"]
    assert [(r["id"], r["start_s"], r["end_s"]) for r in rows] == [
        (rows[0]["id"], SCENE_S, 2.0 + SCENE_S),
        ("note", 3.0 + SCENE_S, GAP_S + SCENE_S),
        ("note-b", GAP_S + 2 * SCENE_S, 5.0 + 2 * SCENE_S),
    ]
    starts = sorted(
        round(layer.start, 3) for layer in _recipe(job).text_layers if layer.id.startswith("text-")
    )
    assert starts == [SCENE_S, 3.0 + SCENE_S, GAP_S + 2 * SCENE_S]


def test_a_scene_after_her_last_word_plays_before_the_closing_card(monkeypatch):
    from app.services.phone_rollout import CLOSING_CARD_ENGINE_FEATURES

    job = segment_job(monkeypatch, closing=True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, *CLOSING_CARD_ENGINE_FEATURES}),
    )
    _draft_and_save(job, [{"op": "add_scene_segment", "asset_id": BETWEEN, "at_s": TAKE_S}])
    recipe = _recipe(job)
    assert _main(job)[-1][:3] == ("insert-0", f"visual-{BETWEEN}", TAKE_S)
    (fill,) = recipe.visual_fills
    assert (fill.start, fill.end) == pytest.approx((TAKE_S + SCENE_S, TAKE_S + SCENE_S + 1.5))
