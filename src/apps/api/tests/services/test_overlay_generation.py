"""Offline grounding controls for reviewed native overlay plans."""

import pytest

from app.agents.overlay_generation import OverlayPlanOutput
from app.services.overlay_generation import materialize_overlays, speech_evidence

pytestmark = pytest.mark.journey("native-generated-overlay-review")


def proposal(**changes):
    row = dict(
        kind="image",
        depicts="generic_subject",
        title="Coffee",
        prompt="A cup of coffee",
        start_s=1.0,
        end_s=3.0,
        reason="The speaker mentions coffee",
        evidence=[dict(kind="speech", reference_id="speech-0", quote="kahve")],
    )
    return OverlayPlanOutput(overlays=[{**row, **changes}])


def evidence():
    return [dict(kind="speech", reference_id="speech-0", quote="kahve", start_s=1.25, end_s=1.7)]


def test_exact_turkish_trigger_uses_word_clock_not_model_guess():
    rows = materialize_overlays(proposal(), evidence(), [], duration_s=8, prompt="kahve dediğimde")
    assert rows[0].start_s == 1.25
    assert rows[0].end_s == 3


@pytest.mark.parametrize(
    "change",
    [
        {"evidence": [dict(kind="speech", reference_id="made-up", quote="kahve")]},
        {"evidence": [dict(kind="speech", reference_id="speech-0", quote="tea")]},
        {"kind": "library_asset", "asset_id": "foreign"},
        {"end_s": 20},
    ],
)
def test_wrong_content_control_refuses_invented_or_unowned_evidence(change):
    with pytest.raises(ValueError):
        materialize_overlays(proposal(**change), evidence(), [], duration_s=8, prompt="coffee")


def _two_rows(first, second):
    rows = proposal().overlays
    base = rows[0].model_dump()
    return OverlayPlanOutput(
        overlays=[
            {**base, **first, "start_s": 1.0, "end_s": 2.0},
            {**base, **second, "start_s": 3.0, "end_s": 4.0},
        ]
    )


BRAND_NOTICE = (
    "Generated logos are approximations. Review the image, or add the real logo "
    "to your visual library for an exact match."
)


def _coffee_second_row(raw):
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=3.25, end_s=3.7)
    ]
    raw.overlays[1].evidence[0].reference_id = "speech-1"
    return facts


# Wording is irrelevant: the model's typed declaration decides, in any language, and a
# phrasing with no "logo" word at all is treated just the same (no synonym list to outgrow).
@pytest.mark.parametrize(
    "prompt",
    [
        "minimal circular coffee-brand icon, brand identity",
        "markanın işareti kahve fincanının yanında",
        "Markenzeichen auf der Tasse",
        "Acme logo",
    ],
)
def test_brand_marks_are_kept_for_review_with_a_caution(prompt):
    notices = []
    raw = _two_rows(
        {"prompt": prompt, "title": "Brand", "depicts": "brand_or_logo"},
        {"prompt": "A cup of coffee"},
    )
    rows = materialize_overlays(
        raw, _coffee_second_row(raw), [], duration_s=8, prompt="", notices=notices
    )
    assert [row.prompt for row in rows] == [prompt, "A cup of coffee"]
    assert notices == [BRAND_NOTICE]


@pytest.mark.parametrize(
    "prompt",
    [
        "a hoodie with no logos",
        "logout button icon",
        "a monogrammed towel",
        "emblematic landmark skyline",
        "analogous colors palette",
    ],
)
def test_generic_pictures_are_never_refused_for_their_wording(prompt):
    notices = []
    rows = materialize_overlays(
        proposal(prompt=prompt), evidence(), [], duration_s=8, prompt="", notices=notices
    )
    assert len(rows) == 1 and notices == []


def test_a_named_brand_row_is_kept_and_the_creator_is_told_it_is_an_approximation():
    notices = []
    rows = materialize_overlays(
        proposal(depicts="brand_or_logo", prompt="Starbucks cup"),
        evidence(),
        [],
        duration_s=8,
        prompt="Show Starbucks when I say coffee",
        notices=notices,
    )
    assert [row.prompt for row in rows] == ["Starbucks cup"]
    assert notices == [BRAND_NOTICE]


def test_a_row_with_no_declaration_is_kept_without_claiming_it_is_a_logo():
    notices = []
    rows = materialize_overlays(
        proposal(depicts=None), evidence(), [], duration_s=8, prompt="", notices=notices
    )
    assert len(rows) == 1 and notices == []


def test_a_missing_declaration_never_fails_the_plan():
    import json

    from app.agents.overlay_generation import OverlayGenerationAgent, OverlayPlanInput

    wire = json.loads(proposal().model_dump_json(exclude={"overlays": {"__all__": {"depicts"}}}))
    wire["overlays"].append({**wire["overlays"][0], "kind": "text", "text": "10", "prompt": ""})
    wire["overlays"][1]["start_s"], wire["overlays"][1]["end_s"] = 3.0, 4.0
    wire["overlays"][1]["evidence"] = [dict(kind="speech", reference_id="speech-1", quote="kahve")]
    agent = OverlayGenerationAgent.__new__(OverlayGenerationAgent)
    raw = agent.parse(
        json.dumps(wire),
        OverlayPlanInput(
            language="en",
            mode="automatic",
            prompt="",
            taste_notes="",
            duration_s=8,
            evidence=[],
            assets=[],
        ),
    )
    assert [row.depicts for row in raw.overlays] == [None, None]
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=3.25, end_s=3.7)
    ]
    notices = []
    rows = materialize_overlays(raw, facts, [], duration_s=8, prompt="", notices=notices)
    assert [row.kind for row in rows] == ["image", "text"]
    assert notices == []


@pytest.mark.parametrize("declared", ["generic", "Generic_Subject", "other", ""])
def test_an_unrecognised_declaration_is_kept_without_a_paid_retry(declared):
    import json

    from app.agents.overlay_generation import OverlayGenerationAgent, OverlayPlanInput

    wire = json.loads(proposal().model_dump_json())
    wire["overlays"][0]["depicts"] = declared
    agent = OverlayGenerationAgent.__new__(OverlayGenerationAgent)
    raw = agent.parse(
        json.dumps(wire),
        OverlayPlanInput(
            language="en",
            mode="automatic",
            prompt="",
            taste_notes="",
            duration_s=8,
            evidence=[],
            assets=[],
        ),
    )
    notices = []
    rows = materialize_overlays(raw, evidence(), [], duration_s=8, prompt="", notices=notices)
    assert len(rows) == 1 and notices == []


ODD_DECLARATIONS = [
    "x" * 41,
    "This picture shows a generic cup of coffee with no brand at all, so it is fine to use.",
    " generic_subject",
    "GENERIC_SUBJECT",
    5,
    True,
    [],
    {},
    None,
]


@pytest.mark.parametrize("declared", ODD_DECLARATIONS, ids=repr)
def test_odd_declaration_never_fails_the_plan_and_neighbours_are_kept(declared):
    """Length and type never fail the plan: parse() accepts the row and it is kept."""
    import json

    from app.agents.overlay_generation import OverlayGenerationAgent, OverlayPlanInput

    wire = json.loads(proposal().model_dump_json())
    odd = {**wire["overlays"][0], "depicts": declared, "start_s": 1.0, "end_s": 2.0}
    valid = {
        **wire["overlays"][0],
        "prompt": "A cup of coffee",
        "start_s": 3.0,
        "end_s": 4.0,
        "evidence": [dict(kind="speech", reference_id="speech-1", quote="kahve")],
    }
    text = {
        **valid,
        "kind": "text",
        "text": "10",
        "prompt": "",
        "depicts": None,
        "start_s": 5.0,
        "end_s": 6.0,
        "evidence": [dict(kind="speech", reference_id="speech-2", quote="kahve")],
    }
    wire["overlays"] = [odd, valid, text]
    agent = OverlayGenerationAgent.__new__(OverlayGenerationAgent)
    raw = agent.parse(
        json.dumps(wire),
        OverlayPlanInput(
            language="en",
            mode="automatic",
            prompt="",
            taste_notes="",
            duration_s=8,
            evidence=[],
            assets=[],
        ),
    )
    assert raw.overlays[0].depicts != "generic_subject"
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=3.25, end_s=3.7),
        dict(kind="speech", reference_id="speech-2", quote="kahve", start_s=5.25, end_s=5.7),
    ]
    notices = []
    rows = materialize_overlays(raw, facts, [], duration_s=8, prompt="", notices=notices)
    assert [(row.kind, row.prompt or row.text) for row in rows] == [
        ("image", "A cup of coffee"),
        ("image", "A cup of coffee"),
        ("text", "10"),
    ]
    assert notices == []


def test_declaration_never_reaches_the_client():
    row = materialize_overlays(proposal(), evidence(), [], duration_s=8, prompt="")[0]
    assert "depicts" not in row.model_dump_json()


def test_a_kept_brand_row_reserves_its_window_like_any_other_overlay():
    raw = _two_rows(
        {"prompt": "Acme logo", "depicts": "brand_or_logo"},
        {"prompt": "A cup of coffee", "start_s": 1.0, "end_s": 2.0},
    )
    notices = []
    rows = materialize_overlays(raw, evidence(), [], duration_s=8, prompt="", notices=notices)
    assert [row.prompt for row in rows] == ["Acme logo"]
    assert BRAND_NOTICE in notices


def test_brand_notice_survives_a_later_grounding_error(monkeypatch):
    import uuid
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.services import generated_media
    from app.services import overlay_generation as service

    body = service.OverlayPlanRequest(
        job_id=uuid.uuid4(),
        variant_id="v",
        base_generation="g",
        document_fingerprint="f",
        mode="automatic",
        editor_snapshot={},
    )
    owner = uuid.uuid4()
    raw_holder = []
    monkeypatch.setattr(
        generated_media, "owned_item", lambda *a: SimpleNamespace(current_job_id=body.job_id)
    )
    monkeypatch.setattr(
        service,
        "plan_context",
        lambda *a, **k: SimpleNamespace(
            evidence=_coffee_second_row(raw_holder[0]),
            duration_s=8,
            existing_overlays=[],
            insertion_base=None,
        ),
    )
    db = Mock()
    db.get.return_value = SimpleNamespace(
        user_id=owner,
        status="ready",
        assembly_plan={"variants": [{"variant_id": "v", "render_generation_id": "g"}]},
    )
    db.scalars.return_value.all.return_value = []
    raw = _two_rows(
        {"prompt": "Acme logo", "depicts": "brand_or_logo"},
        {"kind": "library_asset", "asset_id": "foreign", "prompt": ""},
    )
    raw_holder.append(raw)
    agent = Mock()
    agent.run.return_value = raw
    reply = service.generate_overlay_plan(
        db, owner_id=owner, item_id=uuid.uuid4(), body=body, ctx=None, agent=agent
    )
    assert len(reply.overlays) == 1
    assert BRAND_NOTICE in reply.message and "available visual" in reply.message


def test_silent_visual_window_cannot_escape_the_source_slot():
    facts = [
        dict(kind="visual", reference_id="slot-1", quote="A red bridge", start_s=2.0, end_s=4.0)
    ]
    raw = proposal(
        start_s=1.0, evidence=[dict(kind="visual", reference_id="slot-1", quote="A red bridge")]
    )
    with pytest.raises(ValueError):
        materialize_overlays(raw, facts, [], duration_s=8, prompt="")


def test_caption_correction_cannot_invent_spoken_words():
    original = [
        {"id": "a", "text": "coffee", "words": [{"word": "coffee", "start_s": 1, "end_s": 2}]}
    ]
    edited = [{"id": "a", "text": "tea", "words": [{"word": "tea", "start_s": 1, "end_s": 2}]}]
    assert speech_evidence(original, edited) == []


def test_sentence_without_word_timings_does_not_invent_exact_word_time():
    cue = [{"id": "a", "text": "a long sentence", "start_s": 1, "end_s": 5}]
    assert speech_evidence(cue, cue) == []


def test_repeated_trigger_requires_specific_evidence_occurrence():
    fact = dict(
        kind="speech",
        reference_id="speech-0",
        quote="coffee coffee",
        start_s=1,
        end_s=4,
        words=[dict(quote="coffee", start_s=1, end_s=2), dict(quote="coffee", start_s=3, end_s=4)],
    )
    raw = proposal(evidence=[dict(kind="speech", reference_id="speech-0", quote="coffee")])
    with pytest.raises(ValueError, match="ambiguous"):
        materialize_overlays(raw, [fact], [], duration_s=8, prompt="coffee")


def test_snapshot_context_uses_native_caption_words():
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest, plan_context

    cue = dict(
        id="cue",
        text="coffee",
        start_s=1.0,
        end_s=2.0,
        words=[dict(word="coffee", start_s=1.0, end_s=2.0)],
    )
    variant = dict(
        variant_id="original_text",
        render_generation_id="g1",
        duration_s=5,
        caption_cues=[cue],
        resolved_archetype="subtitled",
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="generative",
        assembly_plan={"variants": [variant]},
        all_candidates={},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="original_text",
        base_generation="g1",
        document_fingerprint="fingerprint",
        mode="prompt",
        prompt="when I say coffee",
        editor_snapshot={
            "editor_payload": {"base_generation": "g1", "sections": {"caption_cues": [cue]}}
        },
    )
    context = plan_context(job, variant, SimpleNamespace(clip_assignments=[]), body, [])
    assert context.evidence[0]["words"][0]["start_s"] == 1
    assert context.duration_s == 5


def test_client_cannot_move_original_spoken_word_timestamp():
    original = [
        {"id": "a", "text": "coffee", "words": [{"word": "coffee", "start_s": 1, "end_s": 2}]}
    ]
    edited = [
        {"id": "a", "text": "coffee", "words": [{"word": "coffee", "start_s": 5, "end_s": 6}]}
    ]
    assert speech_evidence(original, edited) == []


def test_shot_description_does_not_establish_gesture_timestamp():
    facts = [dict(kind="visual", reference_id="slot-1", quote="A person waves", start_s=0, end_s=8)]
    raw = proposal(evidence=[dict(kind="visual", reference_id="slot-1", quote="A person waves")])
    with pytest.raises(ValueError, match="cannot time that action"):
        materialize_overlays(raw, facts, [], duration_s=8, prompt="Show a star when I wave")


def test_explicit_start_time_is_not_confused_with_hold_duration():
    from app.services.overlay_generation import explicit_time_evidence

    assert explicit_time_evidence("show it for 3 seconds", 8) == []
    assert explicit_time_evidence("3 saniye göster", 8) == []
    assert explicit_time_evidence("at 3 seconds for 2 seconds", 8)[0]["start_s"] == 3
    assert explicit_time_evidence("3. saniyede yıldız göster", 8)[0]["start_s"] == 3
    assert explicit_time_evidence("show it at 00:03", 8)[0]["start_s"] == 3


def test_stale_job_refuses_before_calling_model(monkeypatch):
    import uuid
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.services import generated_media
    from app.services.overlay_generation import OverlayPlanRequest, generate_overlay_plan

    body = OverlayPlanRequest(
        job_id=uuid.uuid4(),
        variant_id="v",
        base_generation="g",
        document_fingerprint="f",
        mode="automatic",
        editor_snapshot={},
    )
    monkeypatch.setattr(
        generated_media, "owned_item", lambda *args: SimpleNamespace(current_job_id=uuid.uuid4())
    )
    agent = Mock()
    with pytest.raises(ValueError, match="current edit changed"):
        generate_overlay_plan(
            Mock(), owner_id=uuid.uuid4(), item_id=uuid.uuid4(), body=body, ctx=None, agent=agent
        )
    agent.run.assert_not_called()


def test_new_overlays_cannot_overlap_each_other_or_existing_visuals():
    raw = proposal()
    duplicate = OverlayPlanOutput(overlays=[raw.overlays[0], raw.overlays[0]])
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(duplicate, evidence(), [], duration_s=8, prompt="")
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(
            raw,
            evidence(),
            [],
            duration_s=8,
            prompt="",
            existing_overlays=[dict(start_s=2, end_s=4)],
        )
    assert materialize_overlays(
        raw, evidence(), [], duration_s=8, prompt="", existing_overlays=[dict(start_s=3, end_s=4)]
    )


def test_safe_zone_is_finite_normalized_source_metadata():
    from app.services.overlay_generation import safe_zone

    assert safe_zone({"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.2}) == {
        "x": 0.1,
        "y": 0.1,
        "w": 0.5,
        "h": 0.2,
    }
    assert safe_zone({"x": 0.9, "y": 0.1, "w": 0.5, "h": 0.2}) is None
    assert safe_zone({"x": float("nan"), "y": 0.1, "w": 0.5, "h": 0.2}) is None


def test_existing_native_lanes_reserve_windows_but_not_spoken_caption_text():
    from app.services.overlay_generation import occupied_intervals

    row = dict(id="existing", start_s=1, end_s=3)
    value = dict(
        visual_blocks=[row],
        media_overlays=[row],
        text_elements=[row, {**row, "id": "narration-caption-1"}],
        motion_scenes=[dict(id="motion", start_frame=120, end_frame_exclusive=180)],
    )
    result = occupied_intervals(value)
    assert len(result) == 4
    assert result[-1]["start_s"] == 4
    assert result[-1]["end_s"] == 6


def test_source_marked_clock_matches_native_frame_boundaries():
    from app.services.overlay_generation import overlay_clock

    slots = [
        dict(
            slot_id="a",
            clip_index=0,
            in_s=0,
            source_end_s=3,
            playback_rate=4,
            duration_s=22 / 30,
            transition_after="crossfade",
            transition_duration_s=0.15,
        ),
        dict(slot_id="b", clip_index=1, in_s=0, duration_s=1.3, transition_after="cut"),
    ]
    clock = overlay_clock(slots, None)
    assert clock.windows[1]["output_start_s"] == pytest.approx(0.6)
    assert clock.base_duration == pytest.approx(1.9)


def test_carousel_output_time_maps_to_base_without_rejecting_whole_video():
    from app.services.overlay_generation import overlay_clock

    slots = [
        dict(slot_id="a", clip_index=0, in_s=0, duration_s=4, transition_after="cut"),
        dict(slot_id="b", clip_index=1, in_s=0, duration_s=4, transition_after="cut"),
    ]
    clock = overlay_clock(slots, dict(position="intro", duration_s=3))
    assert clock.output_duration == 11
    assert clock.to_base(7) == 4
    with pytest.raises(ValueError, match="Carousel"):
        clock.to_base(2)
    middle = overlay_clock(slots, dict(position="middle", duration_s=3))
    assert middle.to_base(2) == 2
    assert middle.to_base(8) == 5
    outro = overlay_clock(slots, dict(position="outro", duration_s=3))
    assert outro.to_base(2) == 2
    with pytest.raises(ValueError, match="Carousel"):
        outro.to_base(9)


def test_snapshot_carousel_explicit_time_evidence_is_on_editor_base_clock():
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest, plan_context

    slots = [
        dict(slot_id="a", clip_index=0, in_s=0, duration_s=4, transition_after="cut"),
        dict(slot_id="b", clip_index=1, in_s=0, duration_s=4, transition_after="cut"),
    ]
    variant = dict(
        variant_id="original_text",
        render_generation_id="g1",
        duration_s=8,
        user_timeline={"slots": slots},
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="generative",
        assembly_plan={"variants": [variant]},
        all_candidates={},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="original_text",
        base_generation="g1",
        document_fingerprint="fingerprint",
        mode="prompt",
        prompt="at 7 seconds add a star",
        editor_snapshot={
            "editor_payload": {
                "base_generation": "g1",
                "sections": {
                    "timeline_slots": slots,
                    "carousel_moment": {"position": "intro", "duration_s": 3},
                },
            }
        },
    )
    context = plan_context(job, variant, SimpleNamespace(clip_assignments=[]), body, [])
    assert context.duration_s == 8
    assert context.evidence[0]["start_s"] == 4
    assert context.evidence[0]["output_time_s"] == 7


def test_carousel_boundary_crossfades_match_native_splice():
    from app.services.overlay_generation import overlay_clock

    slots = [
        dict(
            slot_id="a",
            clip_index=0,
            in_s=0,
            duration_s=4,
            transition_after="crossfade",
            transition_duration_s=0.3,
        ),
        dict(slot_id="b", clip_index=1, in_s=0, duration_s=4, transition_after="cut"),
    ]
    clock = overlay_clock(
        slots,
        dict(
            position="middle",
            duration_s=3,
            transition_in="crossfade",
            transition_in_duration_s=0.2,
            transition_out="crossfade",
            transition_out_duration_s=0.4,
        ),
    )
    assert clock.insertion_base == pytest.approx(3.7)
    assert clock.insertion_start == pytest.approx(3.8)
    assert clock.shift == pytest.approx(2.7)
    assert clock.output_duration == pytest.approx(10.4)
    assert clock.to_base(8) == pytest.approx(5.3)


def test_proposal_cannot_stretch_across_a_middle_carousel():
    facts = [dict(kind="explicit_time", reference_id="time-0", quote="00:03", start_s=3, end_s=8)]
    raw = proposal(
        start_s=3,
        end_s=5,
        evidence=[dict(kind="explicit_time", reference_id="time-0", quote="00:03")],
    )
    with pytest.raises(ValueError, match="Carousel"):
        materialize_overlays(
            raw,
            facts,
            [],
            duration_s=8,
            prompt="At 00:03 show a star for 2 seconds",
            insertion_base=4,
        )


@pytest.mark.parametrize("kind", ["explicit_time", "visual", "speech"])
@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_references_cannot_move_an_overlay_outside_another_anchor(kind, reverse):
    speech = dict(kind="speech", reference_id="speech-0", quote="kahve")
    other = dict(kind=kind, reference_id="other", quote="other")
    refs = [other, speech] if not reverse else [speech, other]
    facts = evidence() + [dict(kind=kind, reference_id="other", quote="other", start_s=3, end_s=5)]
    raw = proposal(start_s=3, end_s=4, evidence=refs)
    with pytest.raises(ValueError):
        materialize_overlays(raw, facts, [], duration_s=8, prompt="show coffee at 3 seconds")


@pytest.mark.parametrize("reverse", [False, True])
def test_matching_references_validate_the_final_speech_start(reverse):
    refs = [
        dict(kind="explicit_time", reference_id="time", quote="1.25"),
        dict(kind="visual", reference_id="shot", quote="A cup"),
        dict(kind="speech", reference_id="speech-0", quote="kahve"),
    ]
    facts = evidence() + [
        dict(kind="explicit_time", reference_id="time", start_s=1.25, end_s=8),
        dict(kind="visual", reference_id="shot", quote="A cup", start_s=1, end_s=4),
    ]
    rows = materialize_overlays(
        proposal(start_s=0, evidence=list(reversed(refs)) if reverse else refs),
        facts,
        [],
        duration_s=8,
        prompt="",
    )
    assert rows[0].start_s == 1.25


def _voiceover_montage(**changes):
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest

    slots = [
        dict(slot_id="a", clip_index=0, in_s=0, duration_s=5, transition_after="cut"),
        dict(slot_id="b", clip_index=1, in_s=0, duration_s=5, transition_after="cut"),
    ]
    variant = dict(
        variant_id="voiceover_only",
        render_generation_id="g1",
        duration_s=10,
        resolved_archetype="voiceover",
        user_timeline={"slots": slots},
        text_elements=[
            dict(id="voiceover-intro-1", role="generative_intro", start_s=3.0, end_s=9.5),
        ],
        **changes,
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="generative",
        assembly_plan={"variants": [variant]},
        all_candidates={},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="voiceover_only",
        base_generation="g1",
        document_fingerprint="fingerprint",
        mode="automatic",
        prompt="",
        editor_snapshot={
            "editor_payload": {"base_generation": "g1", "sections": {"timeline_slots": slots}}
        },
    )
    item = SimpleNamespace(clip_assignments=[], voiceover_gcs_path="voiceovers/me.m4a")
    return job, variant, item, body


def test_recorded_voiceover_montage_plans_from_the_spoken_narration(monkeypatch):
    from app.pipeline.transcribe import Word
    from app.services import overlay_generation
    from app.services.overlay_generation import plan_context

    words = [
        Word(text="Fresh", start_s=1.0, end_s=1.4, confidence=0.9),
        Word(text="coffee", start_s=1.4, end_s=2.0, confidence=0.9),
        Word(text="wakes", start_s=2.1, end_s=2.5, confidence=0.9),
        Word(text="me", start_s=2.5, end_s=2.7, confidence=0.9),
        Word(text="up.", start_s=2.7, end_s=3.1, confidence=0.9),
    ]
    monkeypatch.setattr(overlay_generation, "voiceover_words", lambda path: words)
    job, variant, item, body = _voiceover_montage()
    context = plan_context(job, variant, item, body, [])
    speech = [row for row in context.evidence if row["kind"] == "speech"]
    assert speech and speech[0]["words"][1] == dict(quote="coffee", start_s=1.4, end_s=2.0)


def test_unreadable_voiceover_degrades_to_no_speech_not_an_error(monkeypatch):
    from app.services import overlay_generation
    from app.services.overlay_generation import plan_context

    def boom(path):
        raise OSError("gone")

    monkeypatch.setattr(overlay_generation, "voiceover_words", boom)
    job, variant, item, body = _voiceover_montage()
    assert not [
        r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"
    ]


def test_whole_video_title_does_not_reserve_every_moment():
    from app.services.overlay_generation import occupied_intervals

    persistent = dict(id="voiceover-intro-1", role="generative_intro", start_s=3.0, end_s=9.5)
    short_card = dict(id="card", start_s=5.0, end_s=6.0)
    result = occupied_intervals(dict(text_elements=[persistent, short_card]), duration_s=10)
    assert [(r["start_s"], r["end_s"]) for r in result] == [(5.0, 6.0)]


def test_overlay_route_passes_paid_call_attribution_to_the_agent(monkeypatch):
    import uuid

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.models import User
    from app.routes import overlay_generation

    app = FastAPI()
    app.include_router(overlay_generation.router, prefix="/plan-items")
    app.dependency_overrides[get_current_user] = lambda: User(id=uuid.uuid4(), email="a@b.test")
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    monkeypatch.setattr(
        overlay_generation, "generated_capabilities", lambda *a: {"generated_images": True}
    )
    seen = {}

    def planned(db, **kwargs):
        seen["ctx"] = kwargs["ctx"]
        return overlay_generation.OverlayPlanResponse(
            document_fingerprint="f", base_generation="g1", message="ok"
        )

    monkeypatch.setattr(overlay_generation, "generate_overlay_plan", planned)
    monkeypatch.setattr(
        overlay_generation, "sync_session", lambda: __import__("contextlib").nullcontext()
    )
    from app.config import settings

    monkeypatch.setattr(settings, "ai_usage_environment", "development")
    body = dict(
        job_id=str(uuid.uuid4()),
        variant_id="v",
        mode="automatic",
        prompt="",
        base_generation="g1",
        document_fingerprint="f",
        editor_snapshot={},
    )
    headers = {
        "x-nova-usage-purpose": "live_eval",
        "x-nova-test-run-id": "run-1",
        "x-nova-estimated-max-cost-usd": "0.5",
        "x-nova-reservation-approved": "true",
    }
    TestClient(app).post(f"/plan-items/{uuid.uuid4()}/overlay-plan", json=body, headers=headers)
    assert seen["ctx"].usage_purpose == "live_eval"
    assert seen["ctx"].test_run_id == "run-1"


def _narrated_edit(client_slots, *, saved_slots=None):
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest

    cue = dict(
        id="c0",
        text="fresh coffee",
        start_s=1.0,
        end_s=2.0,
        words=[
            dict(text="fresh", start_s=1.0, end_s=1.4),
            dict(text="coffee", start_s=1.4, end_s=2.0),
        ],
    )
    variant = dict(
        variant_id="narrated",
        render_generation_id="g1",
        duration_s=10,
        resolved_archetype="narrated",
        caption_cues=[cue],
    )
    if saved_slots:
        variant["user_timeline"] = {"slots": saved_slots}
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="content_plan",
        assembly_plan={"variants": [variant]},
        all_candidates={},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="narrated",
        base_generation="g1",
        document_fingerprint="f",
        mode="automatic",
        prompt="",
        editor_snapshot={
            "editor_payload": {
                "base_generation": "g1",
                "sections": {"timeline_slots": client_slots, "caption_cues": [cue]},
            }
        },
    )
    return job, variant, SimpleNamespace(clip_assignments=[], voiceover_gcs_path=None), body


def _slots(*durations):
    return [
        dict(slot_id=f"s{i}", clip_index=i, in_s=0, duration_s=d, transition_after="cut")
        for i, d in enumerate(durations)
    ]


def test_narration_timing_survives_clips_the_phone_rebuilt_locally():
    from app.services.overlay_generation import plan_context

    job, variant, item, body = _narrated_edit(_slots(5, 5))
    speech = [
        r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"
    ]
    assert speech and speech[0]["start_s"] == 1.0


def test_narration_timing_is_dropped_when_the_edit_changes_length():
    from app.services.overlay_generation import plan_context

    job, variant, item, body = _narrated_edit(_slots(5, 3))
    assert not [
        r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"
    ]


def test_a_cut_edit_still_drops_speech_for_spoken_to_camera_footage():
    from app.services.overlay_generation import plan_context

    job, variant, item, body = _narrated_edit(_slots(4, 6), saved_slots=_slots(5, 5))
    variant["resolved_archetype"] = "subtitled"
    assert not [
        r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"
    ]


def test_narration_timing_ignores_the_brand_tail_the_phone_does_not_send():
    from app.services.overlay_generation import plan_context

    job, variant, item, body = _narrated_edit(_slots(5, 5))
    variant["duration_s"] = 11.6
    variant["edit_duration_s"] = 10
    speech = [
        r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"
    ]
    assert speech


def test_one_overlapping_row_does_not_discard_the_rest_of_the_plan():
    from app.services.overlay_generation import OVERLAP_NOTICE

    base = proposal().overlays[0].model_dump()
    clash = {**base, "start_s": 1.0, "end_s": 3.0}
    clear = {**base, "start_s": 5.0, "end_s": 6.0}
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=5.25, end_s=5.7)
    ]
    clear["evidence"] = [dict(kind="speech", reference_id="speech-1", quote="kahve")]
    clash["evidence"] = [dict(kind="speech", reference_id="speech-0", quote="kahve")]
    notices: list[str] = []
    rows = materialize_overlays(
        OverlayPlanOutput(overlays=[clash, clear]),
        facts,
        [],
        duration_s=8,
        prompt="",
        existing_overlays=[dict(start_s=0.0, end_s=2.0)],
        notices=notices,
    )
    assert [r.start_s for r in rows] == [5.25]
    assert notices == [OVERLAP_NOTICE]


def test_plan_where_every_row_overlaps_explains_why_instead_of_failing():
    from app.services.overlay_generation import OVERLAP_NOTICE

    notices: list[str] = []
    rows = materialize_overlays(
        proposal(),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        existing_overlays=[dict(start_s=0.0, end_s=4.0)],
        notices=notices,
    )
    assert rows == [] and notices == [OVERLAP_NOTICE]


def _plan_with_agent(monkeypatch, agent):
    import uuid
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.services import generated_media
    from app.services import overlay_generation as service

    body = service.OverlayPlanRequest(
        job_id=uuid.uuid4(),
        variant_id="v",
        base_generation="g",
        document_fingerprint="f",
        mode="automatic",
        editor_snapshot={},
    )
    owner = uuid.uuid4()
    monkeypatch.setattr(
        generated_media, "owned_item", lambda *a: SimpleNamespace(current_job_id=body.job_id)
    )
    monkeypatch.setattr(
        service,
        "plan_context",
        lambda *a, **k: SimpleNamespace(
            evidence=evidence(), duration_s=8, existing_overlays=[], insertion_base=None
        ),
    )
    db = Mock()
    db.get.return_value = SimpleNamespace(
        user_id=owner,
        status="ready",
        assembly_plan={"variants": [{"variant_id": "v", "render_generation_id": "g"}]},
    )
    db.scalars.return_value.all.return_value = []
    return service.generate_overlay_plan(
        db, owner_id=owner, item_id=uuid.uuid4(), body=body, ctx=None, agent=agent
    )


def test_model_answer_without_a_message_is_accepted():
    from app.agents.overlay_generation import OverlayGenerationAgent

    assert OverlayGenerationAgent.required_fields(None) == ["overlays"]


def test_model_refusal_becomes_a_retryable_message_not_a_server_error(monkeypatch):
    from unittest.mock import Mock

    from app.agents._runtime import TerminalError

    agent = Mock()
    agent.run.side_effect = TerminalError("refusal")
    reply = _plan_with_agent(monkeypatch, agent)
    assert reply.overlays == [] and "Try again" in reply.message


def test_provider_quota_exhaustion_is_not_hidden_as_a_retry_message(monkeypatch):
    from unittest.mock import Mock

    from app.agents._runtime import ProviderQuotaExceededError

    agent = Mock()
    agent.run.side_effect = ProviderQuotaExceededError()
    with pytest.raises(ProviderQuotaExceededError):
        _plan_with_agent(monkeypatch, agent)


@pytest.mark.parametrize("stray", ["N/A", "none", "foreign-asset-id"])
def test_stray_asset_id_on_a_generated_row_is_dropped_not_fatal(stray):
    rows = materialize_overlays(
        proposal(asset_id=stray), evidence(), [], duration_s=8, prompt="kahve dediğimde"
    )
    assert len(rows) == 1 and rows[0].asset_id is None


def test_library_row_still_cannot_use_an_unowned_asset():
    with pytest.raises(ValueError, match="library"):
        materialize_overlays(
            proposal(kind="library_asset", asset_id="foreign", prompt=""),
            evidence(),
            [],
            duration_s=8,
            prompt="",
        )


def test_one_ungrounded_row_does_not_discard_the_grounded_rows():
    base = proposal().overlays[0].model_dump()
    bad = {**base, "evidence": [dict(kind="speech", reference_id="made-up", quote="kahve")]}
    good = {**base, "start_s": 1.0, "end_s": 3.0}
    notices: list[str] = []
    rows = materialize_overlays(
        OverlayPlanOutput(overlays=[bad, good]),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        notices=notices,
    )
    assert [r.start_s for r in rows] == [1.25]
    assert notices and "no source evidence" in notices[0]


def test_spoken_start_a_hair_inside_a_title_card_moves_to_just_after_it():
    rows = materialize_overlays(
        proposal(start_s=1.0, end_s=3.0),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        existing_overlays=[dict(start_s=0.0, end_s=1.3)],
    )
    assert [(r.start_s, r.end_s) for r in rows] == [(1.3, 3.0)]


def test_a_real_overlap_is_not_nudged_away():
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(
            proposal(start_s=1.0, end_s=3.0),
            evidence(),
            [],
            duration_s=8,
            prompt="",
            existing_overlays=[dict(start_s=0.0, end_s=2.0)],
        )


def test_nudge_keeps_a_usable_duration():
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(
            proposal(kind="text", text="10", prompt="", start_s=1.0, end_s=1.4),
            evidence(),
            [],
            duration_s=8,
            prompt="",
            existing_overlays=[dict(start_s=0.0, end_s=1.3)],
        )


def _versus(first, second):
    base = proposal().overlays[0].model_dump()
    one = {**base, "start_s": 1.0, "end_s": 3.0, **first}
    two = {
        **base,
        "start_s": 1.0,
        "end_s": 3.0,
        "evidence": [dict(kind="speech", reference_id="speech-1", quote="kahve")],
        **second,
    }
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=1.5, end_s=1.9)
    ]
    notices: list[str] = []
    rows = materialize_overlays(
        OverlayPlanOutput(overlays=[one, two]), facts, [], duration_s=8, prompt="", notices=notices
    )
    return rows, notices


def test_two_pictures_side_by_side_can_share_a_moment():
    rows, notices = _versus(dict(x_frac=0.25), dict(x_frac=0.75))
    assert len(rows) == 2 and notices == []


def test_two_pictures_in_the_same_place_still_cannot_share_a_moment():
    from app.services.overlay_generation import OVERLAP_NOTICE

    rows, notices = _versus(dict(x_frac=0.5), dict(x_frac=0.55))
    assert len(rows) == 1 and notices == [OVERLAP_NOTICE]


def test_pictures_that_nearly_touch_are_treated_as_overlapping():
    rows, _ = _versus(dict(x_frac=0.3), dict(x_frac=0.66))
    assert len(rows) == 1


def test_a_picture_never_shares_a_moment_with_text_whose_size_is_unknown():
    rows, notices = _versus(dict(x_frac=0.25), dict(x_frac=0.75, kind="text", text="10", prompt=""))
    assert len(rows) == 1 and notices


def _placed_card(**changes):
    return {
        **dict(
            id="placed",
            kind="image",
            display_mode="pip",
            position="custom",
            x_frac=0.25,
            y_frac=0.5,
            scale=0.35,
            start_s=1.0,
            end_s=3.0,
        ),
        **changes,
    }


def test_a_placed_floating_picture_exposes_its_canvas_box():
    from app.services.overlay_generation import occupied_intervals

    [interval] = occupied_intervals(dict(media_overlays=[_placed_card()]))
    assert interval["rect"][0] < 0.25 < interval["rect"][2]


def test_a_fullscreen_or_unreadable_placed_card_stays_time_exclusive():
    from app.services.overlay_generation import occupied_intervals

    rows = occupied_intervals(
        dict(
            media_overlays=[
                _placed_card(display_mode="fullscreen"),
                _placed_card(x_frac="left"),
            ]
        )
    )
    assert rows and all("rect" not in row for row in rows)


def _plan_next_to_placed(placed, x_frac):
    from app.services.overlay_generation import occupied_intervals

    existing = occupied_intervals(dict(media_overlays=[placed]))
    notices: list[str] = []
    rows = materialize_overlays(
        proposal(x_frac=x_frac, start_s=1.0, end_s=3.0),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        existing_overlays=existing,
        notices=notices,
    )
    return rows, notices


def test_a_new_picture_can_go_beside_one_already_placed():
    rows, notices = _plan_next_to_placed(_placed_card(), x_frac=0.75)
    assert len(rows) == 1 and notices == []


def test_a_new_picture_on_top_of_one_already_placed_is_skipped():
    rows, notices = _plan_next_to_placed(_placed_card(), x_frac=0.3)
    assert rows == [] and notices


def test_a_fullscreen_placed_card_still_blocks_the_moment():
    rows, notices = _plan_next_to_placed(_placed_card(display_mode="fullscreen"), x_frac=0.75)
    assert rows == [] and notices


def test_a_picture_held_for_one_word_gets_a_readable_hold():
    rows = materialize_overlays(
        proposal(start_s=1.0, end_s=1.4), evidence(), [], duration_s=8, prompt=""
    )
    assert [(r.start_s, r.end_s) for r in rows] == [(1.25, 3.75)]


def test_text_keeps_the_length_the_model_gave_it():
    rows = materialize_overlays(
        proposal(kind="text", text="10", prompt="", start_s=1.0, end_s=1.4),
        evidence(),
        [],
        duration_s=8,
        prompt="",
    )
    assert [(r.start_s, r.end_s) for r in rows] == [(1.25, 1.4)]


def test_the_hold_never_runs_past_the_video_or_into_a_blocking_overlay():
    rows = materialize_overlays(
        proposal(start_s=1.0, end_s=1.4),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        existing_overlays=[dict(start_s=2.0, end_s=4.0)],
    )
    assert [(r.start_s, r.end_s) for r in rows] == [(1.25, 1.4)]


def test_a_picture_placed_by_the_phone_leaves_room_beside_it():
    from app.services.overlay_generation import occupied_intervals

    placed = dict(
        id="p",
        kind="media",
        start_s=1.0,
        end_s=3.0,
        x_frac=0.25,
        y_frac=0.5,
        scale=0.35,
    )
    existing = occupied_intervals(dict(visual_blocks=[placed]))
    assert existing[0]["rect"][0] < 0.25 < existing[0]["rect"][2]
    beside = materialize_overlays(
        proposal(x_frac=0.75, start_s=1.0, end_s=3.0),
        evidence(),
        [],
        duration_s=8,
        prompt="",
        existing_overlays=existing,
    )
    assert len(beside) == 1
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(
            proposal(x_frac=0.3, start_s=1.0, end_s=3.0),
            evidence(),
            [],
            duration_s=8,
            prompt="",
            existing_overlays=existing,
        )


def test_a_full_frame_visual_block_still_blocks_the_moment():
    from app.services.overlay_generation import occupied_intervals

    block = dict(id="b", kind="montage", start_s=1.0, end_s=3.0)
    existing = occupied_intervals(dict(visual_blocks=[block]))
    assert "rect" not in existing[0]
    with pytest.raises(ValueError, match="overlap"):
        materialize_overlays(
            proposal(x_frac=0.75, start_s=1.0, end_s=3.0),
            evidence(),
            [],
            duration_s=8,
            prompt="",
            existing_overlays=existing,
        )


def _plain_edit(slots, *, variant_changes=None, candidates=None, saved_slots=None):
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest

    variant = {
        **dict(variant_id="talking", render_generation_id="g1", duration_s=10),
        **(variant_changes or {}),
    }
    if saved_slots:
        variant["user_timeline"] = {"slots": saved_slots}
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="content_plan",
        assembly_plan={"variants": [variant]},
        all_candidates=candidates or {},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id=variant["variant_id"],
        base_generation="g1",
        document_fingerprint="f",
        mode="automatic",
        prompt="",
        editor_snapshot={
            "editor_payload": {"base_generation": "g1", "sections": {"timeline_slots": slots}}
        },
    )
    item = SimpleNamespace(clip_assignments=[], voiceover_gcs_path="items/live-recording.m4a")
    return job, variant, item, body


TRANSCRIPT = [
    dict(word="fresh", start_s=1.0, end_s=1.4),
    dict(word="coffee", start_s=1.4, end_s=2.0),
    dict(word="today.", start_s=2.0, end_s=2.5),
]


def _speech(job, variant, item, body):
    from app.services.overlay_generation import plan_context

    return [r for r in plan_context(job, variant, item, body, []).evidence if r["kind"] == "speech"]


def test_a_stored_transcript_gives_speech_to_an_edit_with_no_word_timed_captions():
    job, variant, item, body = _plain_edit(
        _slots(5, 5), variant_changes=dict(overlay_transcript=TRANSCRIPT), saved_slots=_slots(5, 5)
    )
    speech = _speech(job, variant, item, body)
    assert speech and speech[0]["words"][1] == dict(quote="coffee", start_s=1.4, end_s=2.0)


def test_a_stored_transcript_is_not_trusted_once_the_clips_were_re_cut():
    job, variant, item, body = _plain_edit(
        _slots(4, 6), variant_changes=dict(overlay_transcript=TRANSCRIPT), saved_slots=_slots(5, 5)
    )
    assert _speech(job, variant, item, body) == []


def test_a_malformed_stored_transcript_means_no_speech_not_an_error():
    job, variant, item, body = _plain_edit(
        _slots(5, 5),
        variant_changes=dict(overlay_transcript=[dict(word="x")]),
        saved_slots=_slots(5, 5),
    )
    assert _speech(job, variant, item, body) == []


def test_cloud_voiceover_montage_uses_the_pinned_narration_not_the_live_recording(monkeypatch):
    from app.pipeline.transcribe import Word
    from app.services import overlay_generation

    asked = []

    def fake_words(path):
        asked.append(path)
        return [Word(text="coffee", start_s=1.0, end_s=1.6, confidence=0.9)]

    monkeypatch.setattr(overlay_generation, "voiceover_words", fake_words)
    job, variant, item, body = _plain_edit(
        _slots(5, 5),
        variant_changes=dict(variant_id="voiceover_only", mix=1.0),
        candidates=dict(voiceover_gcs_path="jobs/pinned-narration.m4a"),
    )
    assert _speech(job, variant, item, body)
    assert asked == ["jobs/pinned-narration.m4a"]


TALKING_SPAN_S = 30.0


def _talking_cue(index, start):
    words = [
        dict(text=f"kelime{index}a", start_s=start, end_s=start + 0.4),
        dict(text=f"kelime{index}b", start_s=start + 0.4, end_s=start + 0.9),
    ]
    return dict(
        id=f"native-caption-{index}",
        text=" ".join(w["text"] for w in words),
        start_s=start,
        end_s=start + 0.9,
        words=words,
    )


def _phone_talking_edit(removed, *, trim_last_s=0.0, cue_count=6):
    """A never-Saved phone Talking edit and the timeline the phone builds from its take.

    The phone splits the take at each removed silence and sends one
    `native-phone-talking-source[-n]` slot per kept span, `end - start` long."""
    import uuid
    from types import SimpleNamespace

    from app.kria.device_render import make_device_request
    from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
    from app.services.device_render import pin_device_request
    from app.services.overlay_generation import OverlayPlanRequest
    from app.services.phone_sources import PHONE_SOURCES_FIELD
    from tests.pipeline.test_phone_subtitled_plan import _binding

    take = _binding("take-0", duration_s=TALKING_SPAN_S)
    kept, cursor = [], 0.0
    for start, end in removed + [(TALKING_SPAN_S, TALKING_SPAN_S)]:
        if start > cursor:
            kept.append((cursor, start))
        cursor = end
    cues = [_talking_cue(i, 1.0 + 2.4 * i) for i in range(cue_count)]
    job = SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4(), mode="content_plan")
    job.assembly_plan = {PHONE_SOURCES_FIELD: [take.model_dump(mode="json")]}
    recipe = compile_phone_subtitled_plan((take,), caption_cues=cues, keep_segments=kept)
    request = make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=recipe)
    pin_device_request(job, request, base_generation="g1")
    variant = dict(
        variant_id="subtitled",
        render_generation_id="g1",
        render_destination="device",
        resolved_archetype="subtitled",
        render_status="ready",
        caption_language="tr",
        caption_cues=cues,
        silence_cut=dict(removed=[dict(start_s=s, end_s=e) for s, e in removed]),
        duration_s=sum(e - s for s, e in kept),
    )
    job.assembly_plan["variants"] = [variant]
    job.all_candidates = {"clip_paths": [take.proxy_path]}
    phone_slots = [
        dict(
            slot_id="native-phone-talking-source" + (f"-{i}" if i else ""),
            clip_index=0,
            in_s=start,
            duration_s=end - start - (trim_last_s if i == len(kept) - 1 else 0.0),
            removed=False,
            transition_after="cut",
            transition_duration_s=None,
            native_composite_source=True,
            source_duration_s=TALKING_SPAN_S,
        )
        for i, (start, end) in enumerate(kept)
    ]
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="subtitled",
        base_generation="g1",
        document_fingerprint="f",
        mode="automatic",
        prompt="",
        editor_snapshot={
            "editor_payload": {
                "base_generation": "g1",
                "sections": {"timeline_slots": phone_slots, "caption_cues": cues},
            }
        },
    )
    item = SimpleNamespace(clip_assignments=[], voiceover_gcs_path=None)
    return job, variant, item, body, cues


@pytest.mark.parametrize(
    "removed",
    [[(0.0, 0.455)], [(0.0, 0.455), (9.461, 9.877), (20.639, 20.959)]],
    ids=["one-kept-span", "silences-cut-inside-the-take"],
)
def test_an_untouched_phone_talking_edit_plans_from_its_spoken_words(removed):
    job, variant, item, body, cues = _phone_talking_edit(removed)
    speech = _speech(job, variant, item, body)
    assert [row["quote"] for row in speech] == [cue["text"] for cue in cues]


def test_a_trimmed_phone_talking_edit_does_not_reuse_the_saved_word_times():
    job, variant, item, body, _ = _phone_talking_edit([(0.0, 0.455)], trim_last_s=4.0)
    assert _speech(job, variant, item, body) == []


def _plan_through_route(
    monkeypatch, protocol, picture_prompt=None, depicts="generic_subject", mode=None
):
    """POST /overlay-plan for a 12-sentence phone Talking edit. The planner stands in for the
    model: it answers one native text row per spoken sentence and records what it was asked."""
    import contextlib
    import uuid
    from types import SimpleNamespace
    from unittest.mock import Mock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.agents import _model_client
    from app.agents.overlay_generation import OverlayPlanOutput
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.models import User
    from app.routes import overlay_generation as route
    from app.services import generated_media
    from app.services import overlay_generation as service

    job, variant, item, body, _ = _phone_talking_edit([(0.0, 0.455)], cue_count=12)
    job.status = "ready"
    if mode == "prompt":
        body = body.model_copy(update={"mode": "prompt", "prompt": "Show the people I name"})
    asked = []

    class Planner:
        def __init__(self, client):
            pass

        def run(self, planner_input, ctx=None):
            asked.append(planner_input)
            speech = [row for row in planner_input.evidence if row["kind"] == "speech"]
            return OverlayPlanOutput(
                overlays=[
                    dict(
                        **(
                            dict(kind="image", depicts=depicts, prompt=picture_prompt)
                            if picture_prompt
                            else dict(kind="text", text=row["quote"])
                        ),
                        title=row["quote"],
                        start_s=row["start_s"],
                        end_s=row["start_s"] + 1.0,
                        evidence=[
                            dict(
                                kind="speech",
                                reference_id=row["reference_id"],
                                quote=row["words"][0]["quote"],
                            )
                        ],
                    )
                    for row in speech
                ]
            )

    db = Mock()
    db.get.return_value = job
    db.scalars.return_value.all.return_value = []
    monkeypatch.setattr(route, "sync_session", lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(route, "generated_capabilities", lambda *a: {"generated_images": True})
    monkeypatch.setattr(
        generated_media,
        "owned_item",
        lambda *a, **k: SimpleNamespace(
            current_job_id=job.id, clip_assignments=[], voiceover_gcs_path=None
        ),
    )
    monkeypatch.setattr(service, "OverlayGenerationAgent", Planner)
    monkeypatch.setattr(_model_client, "default_client", lambda: None)
    app = FastAPI()
    app.include_router(route.router, prefix="/plan-items")
    app.dependency_overrides[get_current_user] = lambda: User(id=job.user_id, email="a@b.test")
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: protocol
    reply = TestClient(app).post(
        f"/plan-items/{uuid.uuid4()}/overlay-plan", json=body.model_dump(mode="json")
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["overlays"], asked[0]


def test_a_build_that_takes_dense_plans_gets_one_overlay_per_spoken_moment(monkeypatch):
    from app.services.client_protocol import DENSE_OVERLAY_PLAN_PROTOCOL

    overlays, asked = _plan_through_route(monkeypatch, protocol=DENSE_OVERLAY_PLAN_PROTOCOL)
    assert len(overlays) == 12
    assert asked.max_overlays == 20
    assert asked.spoken_language == "tr"


@pytest.mark.parametrize("builds_back", [1, 8])
def test_a_shipped_build_never_receives_more_than_six_overlays(monkeypatch, builds_back):
    from app.services.client_protocol import DENSE_OVERLAY_PLAN_PROTOCOL

    overlays, asked = _plan_through_route(
        monkeypatch, protocol=DENSE_OVERLAY_PLAN_PROTOCOL - builds_back
    )
    assert asked.max_overlays == 6
    assert len(overlays) == 6
    starts = sorted(row["start_s"] for row in overlays)
    assert starts[0] < 5 and starts[-1] > 20, "the six are spread over the video, not its start"


def test_a_picture_asks_for_its_subject_and_the_spoken_words_it_illustrates(monkeypatch):
    from app.services.client_protocol import DENSE_OVERLAY_PLAN_PROTOCOL

    overlays, _ = _plan_through_route(
        monkeypatch, protocol=DENSE_OVERLAY_PLAN_PROTOCOL, picture_prompt="A clean icon"
    )
    assert overlays
    for row in overlays:
        spoken = row["evidence"][0]["quote"]
        assert row["prompt"].startswith("A clean icon")
        assert f"Subject: {row['title']}." in row["prompt"]
        assert f'"{spoken}"' in row["prompt"]


def test_a_long_picture_prompt_still_fits_what_a_shipped_build_accepts(monkeypatch):
    from app.services.client_protocol import DENSE_OVERLAY_PLAN_PROTOCOL

    overlays, _ = _plan_through_route(
        monkeypatch, protocol=DENSE_OVERLAY_PLAN_PROTOCOL - 1, picture_prompt="x" * 1500
    )
    assert overlays
    for row in overlays:
        assert len(row["prompt"]) <= 1500
        assert row["prompt"].endswith(f'"{row["evidence"][0]["quote"]}".')


def _place_coffee(existing, *, prompt="", **changes):
    return materialize_overlays(
        proposal(**changes),
        evidence(),
        [],
        duration_s=8,
        prompt=prompt,
        existing_overlays=existing,
        notices=[],
    )


def test_a_picture_starts_just_after_a_title_that_covers_its_spoken_word():
    rows = _place_coffee([dict(start_s=0.0, end_s=1.8)], end_s=4.0)
    assert [(r.start_s, r.end_s) for r in rows] == [(1.8, 4.0)]


def test_a_picture_ends_early_instead_of_being_dropped_for_the_next_overlay():
    rows = _place_coffee([dict(start_s=3.5, end_s=5.0)], end_s=4.0)
    assert [(r.start_s, r.end_s) for r in rows] == [(1.25, 3.5)]


@pytest.mark.parametrize(
    "existing",
    [
        [dict(start_s=0.0, end_s=2.4)],  # the picture would arrive long after its word
        [dict(start_s=2.0, end_s=5.0)],  # too short a look before the next overlay
    ],
)
def test_a_picture_with_no_readable_gap_is_still_dropped(existing):
    assert _place_coffee(existing, end_s=4.0) == []


def test_a_requested_picture_is_not_moved_off_the_requested_moment():
    assert _place_coffee([dict(start_s=0.0, end_s=1.8)], prompt="coffee", end_s=4.0) == []


# ── KRI-1721: Turkish i-case in spoken-word matching ────────────────────────
#
# Every place the overlay check splits speech into words (the caption-vs-transcript
# identity in `speech_evidence`, the trigger lookup in `_speech_start`, the visual quote
# check) uses the shared Turkish fold, so a quote that differs from what was said only in
# Turkish i-case still grounds the overlay. Ways this could fail:
#   1. capital dotless "I" folds the English way ("Işık" -> "işık") while "ışık" keeps ı;
#   2. capital dotted "İ" and lowercase "i" stop matching;
#   3. Python's lower() of "İ" ("i" + combining dot) splits one word into two;
#   4. decomposed (NFD) letters differ from the composed ones;
#   5. English capitals ("IT", "I'm") stop matching their lowercase;
#   6. a real word change (coffee -> tea, "su" -> "şu") passes as the same word;
#   7. one quote now folding onto two spoken occurrences silently picks one;
#   8. lowercase "ı" and "i" fold together, so a different word passes as the one said:
#      "kıl" (hair) / "kil" (clay), "kır" (countryside) / "kir" (dirt), "ılık" / "ilik",
#      and a dotted capital ("KİL") is read as dotless;
#   9. an all-caps dotless "I", which cannot show which i was meant (Turkish "KIL" is
#      "kıl", English-style caps "KIL" for "kil"), stops matching either one;
#  10. two distinct words in one cue ("kıl ... kil") count as one trigger said twice;
#  11. a chain through the ambiguous capital: said "kıl", saved word record "KIL", shown
#      caption or model trigger "kil". Each step alone differs only in case, so every
#      shown quote and trigger must also match what the transcript itself says.

_DOTTED_I_LOWERED = "i̇stanbul"  # what Python's "İstanbul".lower() returns
_DECOMPOSED_ISTANBUL = "İstanbul"  # NFD "İstanbul"


def _snapshot_with_caption(spoken: str, prompt: str):
    import uuid
    from types import SimpleNamespace

    from app.services.overlay_generation import OverlayPlanRequest, plan_context

    cue = dict(
        id="cue",
        text=f"{spoken} geldi",
        start_s=1.0,
        end_s=2.0,
        words=[
            dict(word=spoken, start_s=1.25, end_s=1.7),
            dict(word="geldi", start_s=1.7, end_s=2.0),
        ],
    )
    variant = dict(
        variant_id="original_text",
        render_generation_id="g1",
        duration_s=8,
        caption_cues=[cue],
        resolved_archetype="subtitled",
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        mode="generative",
        assembly_plan={"variants": [variant]},
        all_candidates={},
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id="original_text",
        base_generation="g1",
        document_fingerprint="fingerprint",
        mode="prompt",
        prompt=prompt,
        editor_snapshot={
            "editor_payload": {"base_generation": "g1", "sections": {"caption_cues": [cue]}}
        },
    )
    return plan_context(job, variant, SimpleNamespace(clip_assignments=[]), body, [])


@pytest.mark.parametrize(
    ("spoken", "quoted"),
    [
        ("Işık", "ışık"),
        ("ışık", "Işık"),
        ("ışık", "IŞIK"),
        ("İstanbul", "istanbul"),
        ("istanbul", "İSTANBUL"),
        (_DOTTED_I_LOWERED, "İstanbul"),
        (_DECOMPOSED_ISTANBUL, "istanbul"),
        ("IT", "it"),
        ("kıl", "KIL"),
        ("kil", "KİL"),
        ("kil", "KIL"),
    ],
    ids=[
        "capital-dotless",
        "lower-dotless-vs-title",
        "lower-dotless-vs-caps",
        "capital-dotted",
        "lower-vs-caps-dotted",
        "python-lowered-dotted",
        "decomposed-dotted",
        "english-caps",
        "turkish-caps-dotless",
        "turkish-caps-dotted",
        "caps-without-dots",
    ],
)
def test_spoken_trigger_matches_across_turkish_i_case(spoken, quoted):
    context = _snapshot_with_caption(spoken, prompt=f"{quoted} dediğimde")
    raw = proposal(evidence=[dict(kind="speech", reference_id="speech-0", quote=quoted)])
    rows = materialize_overlays(
        raw, context.evidence, [], duration_s=context.duration_s, prompt=f"{quoted} dediğimde"
    )
    assert rows[0].start_s == 1.25


def _cue(text: str, *words: tuple[str, float, float]) -> dict:
    return dict(
        id="a",
        text=text,
        words=[dict(word=w, start_s=start, end_s=end) for w, start, end in words],
    )


def test_caption_shown_with_turkish_capitals_is_still_the_spoken_words():
    original = [_cue("ışık geldi", ("ışık", 1, 2), ("geldi", 2, 3))]
    shown = [_cue("IŞIK GELDİ", ("Işık", 1, 2), ("geldi", 2, 3))]
    evidence = speech_evidence(original, shown)
    assert [row["quote"] for row in evidence] == ["IŞIK GELDİ"]


# Turkish words that differ only in a dotless or dotted lowercase i (failure mode 8).
_DOTLESS_DOTTED_PAIRS = [
    ("kıl", "kil"),
    ("kil", "kıl"),
    ("kır", "kir"),
    ("ılık", "ilik"),
    ("Kıl", "kil"),
    ("kıl", "KİL"),
]


@pytest.mark.parametrize(
    ("said", "edited"),
    [("coffee", "tea"), ("su", "şu"), ("kır", "kar"), *_DOTLESS_DOTTED_PAIRS],
    ids=str,
)
def test_a_changed_word_is_still_refused_after_the_turkish_fold(said, edited):
    original = [_cue(said, (said, 1, 2))]
    assert speech_evidence(original, [_cue(edited, (edited, 1, 2))]) == []


@pytest.mark.parametrize(("spoken", "quoted"), _DOTLESS_DOTTED_PAIRS, ids=str)
def test_a_dotless_or_dotted_i_word_is_not_the_word_said(spoken, quoted):
    context = _snapshot_with_caption(spoken, prompt=f"{quoted} dediğimde")
    raw = proposal(evidence=[dict(kind="speech", reference_id="speech-0", quote=quoted)])
    with pytest.raises(ValueError, match="missing or ambiguous"):
        materialize_overlays(
            raw, context.evidence, [], duration_s=context.duration_s, prompt=quoted
        )


def test_a_caption_edited_to_the_other_i_word_is_not_spoken_evidence():
    original = [_cue("kıl çadır", ("kıl", 1, 2), ("çadır", 2, 3))]
    shown = [_cue("kil çadır", ("kıl", 1, 2), ("çadır", 2, 3))]
    assert speech_evidence(original, shown) == []


@pytest.mark.parametrize(("said", "shown"), [("kıl", "kil"), ("kil", "kıl")], ids=str)
def test_a_caption_cannot_chain_to_the_other_i_word_through_a_capital_i(said, shown):
    # Review (Tadic, #2685): transcript "kıl", saved word record "KIL", caption "kil" at
    # the same timings. Record vs transcript and caption vs record each pass on case alone.
    original = [_cue(said, (said, 1, 2))]
    edited = [_cue(shown, ("KIL", 1, 2))]
    assert speech_evidence(original, edited) == []


def test_a_trigger_cannot_chain_to_the_other_i_word_through_a_capital_i():
    original = [_cue("kıl çadır", ("kıl", 1, 2), ("çadır", 2, 3))]
    edited = [_cue("KIL ÇADIR", ("KIL", 1, 2), ("ÇADIR", 2, 3))]
    [fact] = speech_evidence(original, edited)
    assert fact["quote"] == "KIL ÇADIR"
    for quote, start in (("KIL", 1), ("kıl çadır", 1), ("kil", None), ("kil çadır", None)):
        raw = proposal(
            evidence=[dict(kind="speech", reference_id=fact["reference_id"], quote=quote)]
        )
        if start is None:
            with pytest.raises(ValueError, match="missing or ambiguous"):
                materialize_overlays(raw, [fact], [], duration_s=8, prompt=quote)
            continue
        rows = materialize_overlays(raw, [fact], [], duration_s=8, prompt=quote)
        assert rows[0].start_s == start


def test_two_distinct_i_words_in_one_cue_are_two_triggers_not_one_said_twice():
    fact = dict(
        kind="speech",
        reference_id="speech-0",
        quote="kıl değil kil",
        start_s=1,
        end_s=4,
        words=[
            dict(quote="kıl", start_s=1, end_s=2),
            dict(quote="değil", start_s=2, end_s=3),
            dict(quote="kil", start_s=3, end_s=4),
        ],
    )
    for quote, start in (("kil", 3), ("KIl", None), ("kıl", 1)):
        raw = proposal(
            end_s=5.0, evidence=[dict(kind="speech", reference_id="speech-0", quote=quote)]
        )
        if start is None:
            # All-caps "I" cannot say which word was meant: refused, never guessed.
            with pytest.raises(ValueError, match="ambiguous"):
                materialize_overlays(raw, [fact], [], duration_s=8, prompt=quote)
            continue
        rows = materialize_overlays(raw, [fact], [], duration_s=8, prompt=quote)
        assert rows[0].start_s == start


def test_trigger_said_twice_in_different_i_case_is_ambiguous_not_guessed():
    fact = dict(
        kind="speech",
        reference_id="speech-0",
        quote="Işık, ışık",
        start_s=1,
        end_s=4,
        words=[dict(quote="Işık,", start_s=1, end_s=2), dict(quote="ışık", start_s=3, end_s=4)],
    )
    raw = proposal(evidence=[dict(kind="speech", reference_id="speech-0", quote="ışık")])
    with pytest.raises(ValueError, match="ambiguous"):
        materialize_overlays(raw, [fact], [], duration_s=8, prompt="ışık")


def test_visual_quote_matches_the_shot_across_turkish_i_case():
    facts = [dict(kind="visual", reference_id="slot-1", quote="Işıklı köprü", start_s=1, end_s=4)]
    raw = proposal(
        start_s=1.0,
        evidence=[dict(kind="visual", reference_id="slot-1", quote="IŞIKLI KÖPRÜ")],
    )
    rows = materialize_overlays(raw, facts, [], duration_s=8, prompt="")
    assert rows[0].start_s == 1.0


def test_visual_quote_naming_the_other_i_word_is_refused():
    facts = [dict(kind="visual", reference_id="slot-1", quote="Kır kahvesi", start_s=1, end_s=4)]
    raw = proposal(
        start_s=1.0,
        evidence=[dict(kind="visual", reference_id="slot-1", quote="KİR KAHVESİ")],
    )
    with pytest.raises(ValueError, match="not supported by the source"):
        materialize_overlays(raw, facts, [], duration_s=8, prompt="")


# ── Real photos for named people and places (KRI-1763) ───────────────────────
#
# Failure modes, written before the code:
#   1. A build or account without photos gets `photo_subject` (or a null key).
#   2. Automatic mode without photos still shows an invented face.
#   3. A dropped face keeps its time, so the next picture is lost with it.
#   4. A creator's own request for a person is dropped.
#   5. The creator's own library photo is treated as an invented face.
#   6. A named place is dropped, or gets no `photo_subject`.
#   7. The subject name keeps "portrait"/"photo", or loses part of a real name.
#   8. Fields shipped builds rely on (`asset_id: null`) disappear from rows.


def _named_rows(*rows):
    base = proposal().overlays[0].model_dump()
    return OverlayPlanOutput(overlays=[{**base, **row} for row in rows])


def _materialize_named(raw, named, **kwargs):
    notices: list[str] = []
    rows = materialize_overlays(
        raw, evidence(), [], duration_s=8, prompt="", notices=notices, named=named, **kwargs
    )
    return rows, notices


@pytest.mark.parametrize("depicts, kind", [("real_person", "person"), ("real_place", "place")])
def test_a_named_subject_carries_its_name_and_kind_beside_the_ai_prompt(depicts, kind):
    raw = proposal(depicts=depicts, title="Ada Lovelace portrait", prompt="Ada Lovelace")
    [row], notices = _materialize_named(raw, "photos")
    assert row.model_dump(mode="json")["photo_subject"] == {"name": "Ada Lovelace", "kind": kind}
    assert row.prompt == "Ada Lovelace" and row.kind == "image" and notices == []


@pytest.mark.parametrize(
    "title, name",
    [
        ("Marie Curie photo", "Marie Curie"),
        ("Marie Curie's portrait", "Marie Curie"),
        ("Marie Curie - headshot", "Marie Curie"),
        ("Marie Curie (photo)", "Marie Curie"),
        ("Portrait of Marie Curie", "Marie Curie"),
        ("Galata Kulesi fotoğrafı", "Galata Kulesi"),
        ("St. Paul's", "St. Paul's"),
        ("Man Ray", "Man Ray"),
    ],
)
def test_the_subject_name_is_the_title_without_picture_words(title, name):
    [row], _ = _materialize_named(proposal(depicts="real_person", title=title), "photos")
    assert row.photo_subject.name == name


@pytest.mark.parametrize("depicts", ["generic_subject", "brand_or_logo", None])
def test_ideas_objects_and_marks_never_offer_photos(depicts):
    [row], _ = _materialize_named(proposal(depicts=depicts), "photos")
    assert "photo_subject" not in row.model_dump(mode="json")


def test_a_row_without_a_subject_omits_the_key_and_keeps_its_other_nulls():
    [row], _ = _materialize_named(proposal(), "ai")
    dumped = row.model_dump(mode="json")
    assert "photo_subject" not in dumped and dumped["asset_id"] is None


def test_without_photos_an_automatic_face_is_left_out_and_frees_its_moment():
    raw = _named_rows(
        {"depicts": "real_person", "title": "Ada Lovelace"},
        {"title": "Coffee", "start_s": 1.5, "end_s": 3.5},
    )
    rows, notices = _materialize_named(raw, "leave_out_people")
    assert [row.title for row in rows] == ["Coffee"]
    assert notices == ["Pictures of real people were left out."]


def test_without_photos_a_place_stays_an_ordinary_ai_picture():
    rows, notices = _materialize_named(proposal(depicts="real_place"), "leave_out_people")
    assert len(rows) == 1 and rows[0].photo_subject is None and notices == []


def test_the_creators_own_library_photo_is_never_left_out():
    raw = proposal(
        kind="library_asset", asset_id="a1", prompt="", depicts="real_person", title="Ada"
    )
    rows = materialize_overlays(
        raw,
        evidence(),
        [dict(asset_id="a1", kind="image")],
        duration_s=8,
        prompt="",
        named="leave_out_people",
    )
    assert [row.asset_id for row in rows] == ["a1"] and rows[0].photo_subject is None


def _plan_a_person(monkeypatch, *, protocol, enabled, mode="automatic"):
    from app.config import settings

    monkeypatch.setattr(settings, "photo_overlays_enabled", enabled)
    overlays, _ = _plan_through_route(
        monkeypatch,
        protocol=protocol,
        picture_prompt="A person",
        depicts="real_person",
        mode=mode,
    )
    return overlays


def test_a_photo_capable_build_gets_the_subject_when_the_flag_is_on(monkeypatch):
    from app.services.client_protocol import PHOTO_OVERLAYS_PROTOCOL

    overlays = _plan_a_person(monkeypatch, protocol=PHOTO_OVERLAYS_PROTOCOL, enabled=True)
    assert overlays
    assert all(row["photo_subject"]["kind"] == "person" for row in overlays)


@pytest.mark.parametrize("builds_back, enabled", [(1, True), (0, False)])
def test_an_older_build_or_the_flag_off_gets_no_faces_in_automatic_mode(
    monkeypatch, builds_back, enabled
):
    from app.services.client_protocol import PHOTO_OVERLAYS_PROTOCOL

    overlays = _plan_a_person(
        monkeypatch, protocol=PHOTO_OVERLAYS_PROTOCOL - builds_back, enabled=enabled
    )
    assert overlays == []


def test_a_requested_person_is_still_an_ai_picture_without_photos(monkeypatch):
    from app.services.client_protocol import PHOTO_OVERLAYS_PROTOCOL

    overlays = _plan_a_person(
        monkeypatch, protocol=PHOTO_OVERLAYS_PROTOCOL - 1, enabled=True, mode="prompt"
    )
    assert overlays and all("photo_subject" not in row for row in overlays)


# ── A person named while the opening title is on screen ──────────────────────
#
# Failure modes, written before the code:
#   1. The picture is dropped because its word falls under the title.
#   2. Moved, it still covers the title, or the next overlay.
#   3. It arrives so late it no longer belongs to what is being said.
#   4. It takes the moment of a picture that fits where it was spoken.
#   5. A requested moment is moved.
#   6. It is pushed across the Carousel insertion or past the end of the video.


def _title(end_s, start_s=0.0):
    from app.services.overlay_generation import occupied_intervals

    return occupied_intervals(
        dict(text_elements=[dict(id="title", start_s=start_s, end_s=end_s)]), 30
    )


def _under_title(existing, *, prompt="", duration_s=30, insertion_base=None, **changes):
    return materialize_overlays(
        proposal(**{"start_s": 1.25, "end_s": 3.25, **changes}),
        evidence(),
        [],
        duration_s=duration_s,
        prompt=prompt,
        existing_overlays=existing,
        insertion_base=insertion_base,
        notices=[],
    )


def test_a_picture_spoken_under_the_opening_title_waits_for_the_title_to_end():
    rows = _under_title(_title(4.0))
    assert [(r.start_s, r.end_s) for r in rows] == [(4.0, 6.5)]


def test_a_title_that_starts_just_after_the_word_is_waited_out_too():
    rows = _under_title(_title(3.0, start_s=1.6))
    assert [(r.start_s, r.end_s) for r in rows] == [(3.0, 5.5)]


def test_a_picture_is_not_kept_when_the_title_runs_too_long_after_the_word():
    assert _under_title(_title(6.0)) == []


def test_a_waiting_picture_stops_before_the_next_overlay():
    rows = _under_title(_title(4.0) + [dict(start_s=5.8, end_s=7.0)])
    assert [(r.start_s, r.end_s) for r in rows] == [(4.0, 5.8)]


def test_a_waiting_picture_with_no_room_after_the_title_is_dropped():
    assert _under_title(_title(4.0) + [dict(start_s=4.5, end_s=7.0)]) == []


def test_a_waiting_picture_never_takes_the_moment_of_one_spoken_then():
    facts = evidence() + [
        dict(kind="speech", reference_id="speech-1", quote="kahve", start_s=4.5, end_s=5.0)
    ]
    raw = _named_rows(
        {"title": "Under title", "start_s": 1.25, "end_s": 3.25},
        {
            "title": "On time",
            "start_s": 4.5,
            "end_s": 6.5,
            "evidence": [dict(kind="speech", reference_id="speech-1", quote="kahve")],
        },
    )
    rows = materialize_overlays(
        raw, facts, [], duration_s=30, prompt="", existing_overlays=_title(4.0), notices=[]
    )
    assert [(r.title, r.start_s) for r in rows] == [("On time", 4.5)]


def test_a_requested_picture_is_not_moved_past_the_title():
    assert _under_title(_title(4.0), prompt="coffee") == []


def test_a_waiting_picture_does_not_cross_the_carousel_or_the_end():
    assert _under_title(_title(4.0), insertion_base=4.5) == []
    assert _under_title(_title(4.0), duration_s=5) == []


def test_a_picture_does_not_wait_for_another_picture_or_clip():
    from app.services.overlay_generation import occupied_intervals

    block = occupied_intervals(
        dict(visual_blocks=[dict(id="b", kind="montage", start_s=0.0, end_s=4.0)])
    )
    assert _under_title(block) == []
