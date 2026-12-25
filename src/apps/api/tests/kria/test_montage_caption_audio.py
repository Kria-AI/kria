import pytest

from app.agents._schemas.creator_agent import CreativeStrategy
from app.schemas.edit_proposal import MontageAudioPlan


@pytest.mark.parametrize("mode", ["excerpts", None])
@pytest.mark.parametrize("sound", ["original_audio", "licensed_music"])
def test_transcription_does_not_authorize_a_voice_track(mode, sound, prod_profile):
    from app.kria.brief import BriefRequirement, CreativeBrief
    from app.kria.draft_sound_carry import montage_caption_audio
    from app.kria.route_capabilities import RouteId, _montage_family_route

    chosen = ["clip-1", "clip-2"]
    strategy = CreativeStrategy(
        edit_format="montage",
        direction="fast_montage",
        audio_strategy=sound,
        render_program="guided",
        selected_media_ids=chosen,
        voice_mode=mode,
        montage_audio=MontageAudioPlan(preserve_source_audio=True, source_media_ids=chosen),
    )
    captions = BriefRequirement(
        id="r1",
        kind="style",
        scope="global",
        description="Write a few meaningful lines on screen",
        facts={"captions": "on"},
    )
    redundant = BriefRequirement(
        id="r2",
        kind="audio",
        scope="global",
        facts={"captions": "on"},
        description=(
            "Select meaningful spoken sentences for the requested transcription, if possible."
        ),
    )
    for requests in ([captions], [captions, redundant]):
        corrected = montage_caption_audio(strategy, CreativeBrief(requirements=requests))
        route = _montage_family_route(corrected.model_dump(mode="json"))
        assert route is RouteId.UNIFIED_MONTAGE
        assert corrected.montage_audio.source_media_ids == chosen
    for ask in ("Play the speech over the other clips", "Konuşmamı diğer görüntülerin üzerine koy"):
        voice = BriefRequirement(id="r3", kind="audio", scope="global", description=ask)
        assert (
            montage_caption_audio(strategy, CreativeBrief(requirements=[captions, voice]))
            == strategy
        )
    unclassified = redundant.model_copy(update={"facts": {}})
    for requests in ([unclassified], [captions, unclassified]):
        assert montage_caption_audio(strategy, CreativeBrief(requirements=requests)) == strategy
    for explicit in (
        strategy.model_copy(update={"voice_mode": "continuous"}),
        strategy.model_copy(update={"audio_strategy": "user_song"}),
        strategy.model_copy(update={"audio_strategy": "voiceover"}),
    ):
        assert montage_caption_audio(explicit, CreativeBrief(requirements=[captions])) == explicit


def test_ai_picks_hold_only_the_named_video_and_compile_to_its_own_caption(prod_profile):
    from app.kria.brief import BriefRequirement, CreativeBrief
    from app.kria.draft_sound_carry import montage_caption_audio
    from app.kria.planner import _enrich_best_parts_snapshot
    from app.pipeline.guided_story import compile_proposal_execution_plan
    from app.pipeline.unified_montage import brief_view, plan_unified_montage
    from app.schemas.edit_proposal import recognize_mixed_media_timing
    from app.services.montage_captions import sentence_evidence
    from tests.pipeline.test_unified_montage import clip, visual
    from tests.pipeline.test_unified_montage_spoken_order import _speaks

    clips = [clip(i) for i in range(1, 7)] + [
        _speaks(7, ("One happy day.", 1, 2)),
        _speaks(8, ("I love you both.", 2.5, 7.45), duration=9),
        _speaks(9, ("Thank you.", 3, 3.92), ("Another sentence.", 4.18, 4.8)),
    ]
    rows = [
        dict(
            media_id=c.media_id,
            kind="video",
            generation=c.generation,
            gcs_path=c.proxy_path,
            duration_s=c.duration_s,
            analysis=c.analysis,
        )
        for c in clips
    ]
    context = [
        dict(
            media_id=c.media_id,
            kind="video",
            analysis_only_not_copy={
                "speech": {
                    "segments": [
                        {"s": round(x["start_s"], 1), "e": round(x["end_s"], 1), "text": x["text"]}
                        for x in c.analysis["understanding"]["speech"]["segments"]
                    ]
                }
            },
        )
        for c in clips[-3:]
    ]
    ids = [
        r["analysis_only_not_copy"]["speech"]["segments"][0]["sentence_id"]
        for r in sentence_evidence(context)
    ]
    strategy = CreativeStrategy(
        edit_format="montage",
        voice_mode="per_clip",
        audio_strategy="original_audio",
        pacing="fast",
        on_camera_captions=[*ids, "unknown"],
        mixed_media_timing=recognize_mixed_media_timing(
            "Cut through the photos very fast, but stay longer in some footage."
        ),
    )
    brief = CreativeBrief(
        requirements=[
            BriefRequirement(id=f"r{i}", kind="style", scope=f"clip:c{i}", facts={"captions": "on"})
            for i in (8, 9)
        ]
    )
    selected = montage_caption_audio(strategy, brief, context)
    assert selected.montage_audio.source_media_ids == ["c8", "c9"]
    assert selected.on_camera_captions == ids[1:]
    assert not montage_caption_audio(strategy, None, context).on_camera_captions
    assert not montage_caption_audio(strategy, brief, []).on_camera_captions
    st = selected.model_dump(mode="json")
    visuals = [visual(i) for i in range(8)]
    photo_ids = [v.manifest_id for v in visuals]
    snapshot = _enrich_best_parts_snapshot(
        st,
        dict(clip_assignments=rows),
        brief,
        visual_photo_ids=photo_ids,
        attached_visual_ids=photo_ids,
    )
    plan = plan_unified_montage(
        clips,
        brief_view(brief),
        strategy=st,
        visuals=visuals,
        approved_length_plan=snapshot["length_plan"],
    )
    execution = compile_proposal_execution_plan(plan.snapshot)
    moments = execution["story_timeline"]
    texts = execution["text_elements"]
    assert [t["text"] for t in texts] == ["I love you both.", "Thank you."]
    assert plan.record()["captions"]["lines"] == 2
    for text, media_id, start in zip(texts, ["c8", "c9"], [2.5, 3], strict=True):
        shot = next(m for m in moments if m["media_id"] == media_id)
        assert shot["output_start_s"] <= text["start_s"] < text["end_s"] <= shot["output_end_s"]
        assert text["start_s"] == pytest.approx(
            shot["output_start_s"] + start - shot["source_start_s"]
        )
        if media_id == "c9":
            assert shot["source_end_s"] < 4.18
    photos = [m for m in moments if m["kind"] == "image"]
    assert len(photos) == 8
    assert all(0.3 <= m["duration_s"] < 0.4 and not m["image_motion"] for m in photos)
    assert "iiii" in "".join(m["kind"][0] for m in moments)

    from app.kria.media_sources import OriginalMediaDescriptor
    from app.pipeline.guided_story import GuidedStoryExecutionPlan
    from app.pipeline.phone_guided_plan import compile_phone_guided_plan
    from app.services.phone_clip_sound_toggle import plan_toggle_lane
    from app.services.phone_sources import PhoneSourceBinding, PhoneVisualBinding

    bindings = tuple(
        PhoneSourceBinding(
            media_id=c.media_id,
            proxy_path=c.proxy_path,
            generation=c.generation,
            original=OriginalMediaDescriptor(
                sha256="a" * 64,
                byte_count=1000,
                duration_s=c.duration_s,
                width=1080,
                height=1920,
                has_audio=True,
            ),
        )
        for c in clips
    )
    stills = tuple(
        PhoneVisualBinding(
            media_id=v.media_id,
            gcs_path=v.proxy_path,
            generation=v.generation,
            sha256="b" * 64,
            byte_count=1000,
            width=900,
            height=1200,
        )
        for v in visuals
    )
    typed = GuidedStoryExecutionPlan.model_validate(execution)
    lane = plan_toggle_lane(
        {},
        raw_plan=execution,
        plan=typed,
        recipe=compile_phone_guided_plan(typed, bindings, stills),
        bindings=bindings,
        strategy=st,
        windows_supported=True,
    )
    recipe = compile_phone_guided_plan(
        GuidedStoryExecutionPlan.model_validate(lane.candidates[0].raw_plan), bindings, stills
    )
    assert len(recipe.text_layers) == 2
    picture = recipe.tracks[0].clips
    assert {
        c.source_asset_id for c in picture if c.volume and c.source_asset_id.startswith("c")
    } == {"c8", "c9"}
    assert all(c.transform.scale < 1 for c in picture if c.source_asset_id.startswith("visual-"))
