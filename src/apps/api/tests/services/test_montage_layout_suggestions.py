"""Regression coverage for conservative, non-mutating montage layout advice.

Failure modes: a card can target a short, duplicate, or wrongly anchored source;
it can interrupt speech-led storytelling; or it can claim visual suitability from
timeline count alone. Every case must decline rather than approximate a layout.
"""

from types import SimpleNamespace

import app.routes.generative_jobs as generative_jobs
from app.services.montage_layout_suggestions import (
    MontageLayoutContext,
    TimelineOccurrence,
    recommend_montage_layout,
)


def _occurrence(
    occurrence_id: str,
    *,
    kind: str = "video",
    duration_s: float = 2.0,
    visual_grounded: bool = True,
    output_start_s: float = 0.0,
) -> TimelineOccurrence:
    return TimelineOccurrence(
        occurrence_id=occurrence_id,
        media_kind=kind,
        story_topic="fixture beat",
        duration_s=duration_s,
        visual_grounded=visual_grounded,
        output_start_s=output_start_s,
    )


def test_recommends_a_three_way_burst_from_ordered_visual_video_occurrences() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[_occurrence("first"), _occurrence("second"), _occurrence("third")],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.layout == "three_way_split"
    assert recommendation.duration_s == 1.5
    assert recommendation.anchor_slot_id == "first"
    assert recommendation.source_slot_ids == ("first", "second", "third")
    assert recommendation.start_s == 0.0
    assert recommendation.is_advisory is True


def test_keeps_the_anchor_at_its_exact_output_start() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("first", output_start_s=4.25),
                _occurrence("second", output_start_s=6.25),
                _occurrence("third", output_start_s=8.25),
            ],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.anchor_slot_id == "first"
    assert recommendation.start_s == 4.25


def test_recommends_postcards_for_a_photo_led_visual_montage() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("first", kind="image"),
                _occurrence("second", kind="image"),
                _occurrence("third", kind="video"),
            ],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.layout == "postcards"
    assert recommendation.source_slot_ids == ("first", "second", "third")


def test_recommends_contact_sheet_for_mixed_visual_occurrences() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("first", kind="image"),
                _occurrence("second"),
                _occurrence("third"),
            ],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.layout == "contact_sheet_reveal"


def test_declines_audio_led_or_spoken_edits() -> None:
    occurrences = [_occurrence("first"), _occurrence("second"), _occurrence("third")]

    assert (
        recommend_montage_layout(
            MontageLayoutContext(occurrences=occurrences, audio_led=True, story_grounded=True)
        )
        is None
    )
    assert (
        recommend_montage_layout(
            MontageLayoutContext(occurrences=occurrences, has_voiceover=True, story_grounded=True)
        )
        is None
    )
    assert (
        recommend_montage_layout(
            MontageLayoutContext(occurrences=occurrences, spoken_edit=True, story_grounded=True)
        )
        is None
    )


def test_declines_sparse_or_ungrounded_context_without_mutating_input() -> None:
    occurrences = [
        _occurrence("first", duration_s=1.49),
        _occurrence("second", duration_s=1.49),
        _occurrence("third", duration_s=1.49),
    ]
    context = MontageLayoutContext(occurrences=occurrences, story_grounded=False)

    assert recommend_montage_layout(context) is None
    assert context.occurrences == occurrences
    assert recommend_montage_layout(MontageLayoutContext(occurrences=occurrences)) is None
    assert (
        recommend_montage_layout(
            MontageLayoutContext(
                occurrences=[
                    _occurrence("first"),
                    _occurrence("second"),
                    _occurrence("third", visual_grounded=False),
                ],
                story_grounded=True,
            )
        )
        is None
    )


def test_skips_short_occurrences_but_preserves_timeline_order_for_the_three_selected() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("too-short", duration_s=1.49),
                _occurrence("first"),
                _occurrence("second"),
                _occurrence("third"),
            ],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.source_slot_ids == ("first", "second", "third")


def test_does_not_reuse_a_timeline_occurrence_to_fill_the_three_source_shape() -> None:
    recommendation = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("same"),
                _occurrence("same"),
                _occurrence("third"),
                _occurrence("fourth"),
            ],
            story_grounded=True,
        )
    )

    assert recommendation is not None
    assert recommendation.source_slot_ids == ("same", "third", "fourth")


def test_timeline_route_adapter_requires_trusted_observations(monkeypatch) -> None:
    job = SimpleNamespace()
    variant = {"render_destination": "device", "resolved_archetype": "guided_story"}
    timeline = {
        "slots": [
            {
                "slot_id": f"slot-{index}",
                "clip_index": index,
                "duration_s": 2.0,
                "output_start_s": float(index * 2),
                "moment_description": "arrival at the stadium",
            }
            for index in range(3)
        ],
        "clips": [
            {"clip_index": index, "media_id": f"media-{index}", "kind": "video"}
            for index in range(3)
        ],
    }
    monkeypatch.setattr(
        generative_jobs, "_editor_capabilities", lambda *_args: {"montage_layouts": True}
    )
    monkeypatch.setattr(
        "app.services.kria_editor_ops.clip_facts_by_media_id",
        lambda *_args: {
            "media-0": [{"kind": "place"}],
            "media-1": [{"kind": "place"}],
            "media-2": [{"kind": "place"}],
        },
    )
    monkeypatch.setattr("app.services.kria_editor_ops.clip_seen_by_media_id", lambda *_args: {})

    suggestion = generative_jobs._montage_layout_suggestion(
        job, variant, timeline, clip_assignments=[]
    )

    assert suggestion == {
        "layout": "three_way_split",
        "anchor_slot_id": "slot-0",
        "source_slot_ids": ["slot-0", "slot-1", "slot-2"],
        "start_s": 0.0,
        "duration_s": 1.5,
        "is_advisory": True,
    }

    # Same length, clock, media identities, and evidence, but a different story beat.
    timeline["slots"][2]["moment_description"] = "a walk home"
    assert (
        generative_jobs._montage_layout_suggestion(job, variant, timeline, clip_assignments=[])
        is None
    )
    timeline["slots"][2]["moment_description"] = "arrival at the stadium"
    monkeypatch.setattr(
        "app.services.kria_editor_ops.clip_facts_by_media_id",
        lambda *_args: {f"media-{i}": [{"kind": "capture_time"}] for i in range(3)},
    )
    assert (
        generative_jobs._montage_layout_suggestion(job, variant, timeline, clip_assignments=[])
        is None
    )


def test_timeline_route_adapter_does_not_turn_planned_moments_into_evidence(monkeypatch) -> None:
    job = SimpleNamespace()
    variant = {"render_destination": "device", "resolved_archetype": "guided_story"}
    timeline = {
        "slots": [
            {
                "slot_id": f"slot-{index}",
                "clip_index": index,
                "duration_s": 2.0,
                "output_start_s": float(index * 2),
                "moment_description": "arrival at the stadium",
            }
            for index in range(3)
        ],
        "clips": [
            {"clip_index": index, "media_id": f"media-{index}", "kind": "video"}
            for index in range(3)
        ],
    }
    monkeypatch.setattr(
        generative_jobs, "_editor_capabilities", lambda *_args: {"montage_layouts": True}
    )
    monkeypatch.setattr("app.services.kria_editor_ops.clip_facts_by_media_id", lambda *_args: {})
    monkeypatch.setattr("app.services.kria_editor_ops.clip_seen_by_media_id", lambda *_args: {})

    assert (
        generative_jobs._montage_layout_suggestion(job, variant, timeline, clip_assignments=[])
        is None
    )


def test_timeline_route_adapter_fails_closed_when_evidence_is_unavailable(monkeypatch) -> None:
    job = SimpleNamespace(id="job")
    variant = {"render_destination": "device", "resolved_archetype": "guided_story"}
    monkeypatch.setattr(
        generative_jobs, "_editor_capabilities", lambda *_args: {"montage_layouts": True}
    )
    monkeypatch.setattr(
        "app.services.kria_editor_ops.clip_facts_by_media_id",
        lambda *_args: (_ for _ in ()).throw(ValueError("unavailable")),
    )

    assert (
        generative_jobs._montage_layout_suggestion(
            job, variant, {"slots": [], "clips": []}, clip_assignments=[]
        )
        is None
    )


def test_suggestion_reads_real_guided_projection_by_occurrence(monkeypatch) -> None:
    revision = {
        "sources": [
            {"media_id": f"media-{i}", "kind": kind, "gcs_path": f"disposable/shot-{i}"}
            for i, kind in enumerate(("video", "image", "video", "video"))
        ],
        "segments": [
            {
                "segment_id": f"cut-{i}",
                "parent_segment_id": f"moment-{i}",
                "media_id": f"media-{i}",
                "source_start_s": 0.0,
                "duration_s": 2.0,
                "output_start_s": 2.0 * i,
                "output_end_s": 2.0 * (i + 1),
            }
            for i in range(4)
        ],
        "state_hash": "disposable",
    }
    variant = {
        "variant_id": "original_text",
        "render_destination": "device",
        "resolved_archetype": "guided_story",
        "story_timeline": [
            {"moment_id": f"moment-{i}", "media_id": f"media-{i}", "topic": "Stadium atmosphere"}
            for i in range(1, 4)
        ],
    }
    job = SimpleNamespace(id="fixture", assembly_plan={}, all_candidates={})
    monkeypatch.setattr(generative_jobs.settings, "guided_story_editor_v2_enabled", True)
    monkeypatch.setattr(generative_jobs, "_guided_v2_revision", lambda *_: revision)
    monkeypatch.setattr(generative_jobs, "_native_timeline_source", lambda *_, **__: None)
    monkeypatch.setattr(
        generative_jobs, "_editor_capabilities", lambda *_: {"montage_layouts": True}
    )
    monkeypatch.setattr("app.services.kria_editor_ops.clip_facts_by_media_id", lambda *_: {})
    monkeypatch.setattr(
        "app.services.kria_editor_ops.clip_seen_by_media_id",
        lambda *_: {f"media-{i}": "Crowd and team entering the stands" for i in range(4)},
    )
    timeline = generative_jobs._guided_v2_timeline_projection(
        job, variant, sign_url=lambda *_: "https://fixture.invalid/media"
    )
    assert "moment_description" not in timeline["slots"][1]
    proposal = generative_jobs._montage_layout_suggestion(
        job, variant, timeline, clip_assignments=[]
    )
    assert proposal is not None
    assert proposal["anchor_slot_id"] == "cut-1"
    assert proposal["source_slot_ids"] == ["cut-1", "cut-2", "cut-3"]
    assert proposal["start_s"] == 2.0
    assert proposal["layout"] == "contact_sheet_reveal"
    assert (
        generative_jobs._montage_layout_suggestion(
            job,
            variant,
            {**timeline, "split_screen_sections": [{"id": "existing"}]},
            clip_assignments=[],
        )
        is None
    )
    timeline["slots"][1]["source_end_s"] = 2.0
    assert (
        generative_jobs._montage_layout_suggestion(job, variant, timeline, clip_assignments=[])
        is None
    )


def test_declines_a_burst_across_distant_story_sections() -> None:
    result = recommend_montage_layout(
        MontageLayoutContext(
            occurrences=[
                _occurrence("opening", output_start_s=0),
                _occurrence("middle", output_start_s=30),
                _occurrence("last", output_start_s=60),
            ],
            story_grounded=True,
        )
    )
    assert result is None
