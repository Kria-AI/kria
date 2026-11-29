from app.kria.brief import BriefUpdate, apply_updates
from app.kria.photo_placement import photo_placement_of


def _style(description: str, facts: dict | None = None) -> BriefUpdate:
    return BriefUpdate(kind="style", scope="global", description=description, facts=facts or {})


def test_photo_placement_is_only_authorized_by_the_model_fact():
    request = "Put the photos on top of the videos, never between them."
    untyped = apply_updates(None, [_style(request)], source_turn_id="1", creator_text=request)
    assert photo_placement_of(untyped) is None
    brief = apply_updates(
        None,
        [_style("Layer placement", {"photo_placement": "overlay"})],
        source_turn_id="1",
        creator_text=request,
    )
    assert photo_placement_of(brief) == "overlay"
    assert len([req for req in brief.live() if req.facts.get("photo_placement")]) == 1

    brief = apply_updates(
        brief,
        [_style("Use white typography")],
        source_turn_id="2",
        creator_text="Use white typography",
    )
    assert photo_placement_of(brief) == "overlay"


def test_deliberate_sequential_photos_replace_overlay_requirement():
    first = _style("Overlay the photos on the videos.", {"photo_placement": "overlay"})
    brief = apply_updates(None, [first], source_turn_id="1", creator_text=first.description)
    correction = "Actually, put the photos between the videos instead."
    corrected = apply_updates(
        brief,
        [_style(correction, {"photo_placement": "sequence"})],
        source_turn_id="2",
        creator_text=correction,
    )
    assert photo_placement_of(corrected) == "sequence"
    assert sum("photo_placement" in req.facts for req in corrected.live()) == 1


def test_turkish_overlay_request_and_negative_control():
    request = "Fotoğrafları videoların üstüne koy, aralarına koyma."
    assert (
        photo_placement_of(
            apply_updates(
                None,
                [_style(request, {"photo_placement": "overlay"})],
                source_turn_id="1",
                creator_text=request,
            )
        )
        == "overlay"
    )
    unrelated = "Put text on top of the videos, use all photos."
    assert (
        photo_placement_of(
            apply_updates(None, [_style(unrelated)], source_turn_id="2", creator_text=unrelated)
        )
        is None
    )


def test_named_photo_and_untimed_photo_selection_are_not_global_placement():
    for request in (
        "Put the menu photo in the corner at 3 seconds",
        "Use every photo and video.",
        "Put the photo between clip 2 and clip 3.",
    ):
        assert (
            photo_placement_of(
                apply_updates(None, [_style(request)], source_turn_id="1", creator_text=request)
            )
            is None
        )


def test_render_receipt_rejects_sequential_photo_with_matching_identity():
    from app.kria.brief_checks import check_requirement, plan_facts_from_rendered_montage

    request = "Put the photos on top of the videos, never between them."
    requirement = apply_updates(
        None,
        [_style(request, {"photo_placement": "overlay"})],
        source_turn_id="1",
        creator_text=request,
    ).live()[0]
    record = {
        "clip_ids": ["video"],
        "photo_placement": "overlay",
        "photo_placement_photo_ids": ["asset-photo"],
        "photo_overlay_ids": ["asset-photo"],
    }
    base = {
        "media_id": "video",
        "lane": "clip",
        "kind": "video",
        "output_start_s": 0.0,
        "output_end_s": 4.0,
        "source_start_s": 0.0,
        "source_end_s": 4.0,
    }
    card = {
        "media_id": "photo",
        "kind": "image",
        "start_s": 1.0,
        "end_s": 2.0,
        "display_mode": "pip",
        "scale": 0.38,
    }
    valid = {"story_timeline": [base], "phone_timed_cards": [card]}
    assert (
        check_requirement(requirement, plan_facts_from_rendered_montage(valid, record)).status
        == "met"
    )

    wrong = {
        "story_timeline": [
            base,
            {
                "media_id": "photo",
                "lane": "asset",
                "kind": "image",
                "output_start_s": 4.0,
                "output_end_s": 5.0,
            },
        ],
        "phone_timed_cards": [],
    }
    assert (
        check_requirement(requirement, plan_facts_from_rendered_montage(wrong, record)).status
        != "met"
    )
    for bad in (
        {**card, "media_id": "other-photo"},
        {**card, "start_s": 4.0, "end_s": 5.0},
        {**card, "display_mode": "fullscreen", "scale": 1.0},
    ):
        facts = plan_facts_from_rendered_montage({**valid, "phone_timed_cards": [bad]}, record)
        assert check_requirement(requirement, facts).status != "met"


def test_rendered_sequence_preference_is_checked_independently():
    from app.kria.brief_checks import check_requirement, plan_facts_from_rendered_montage

    request = "Put the photos between the videos."
    requirement = apply_updates(
        None,
        [_style(request, {"photo_placement": "sequence"})],
        source_turn_id="1",
        creator_text=request,
    ).live()[0]
    record = {
        "clip_ids": ["first", "photo", "last"],
        "photo_placement": "sequence",
        "photo_placement_photo_ids": ["asset-photo"],
        "photo_overlay_ids": [],
    }
    rows = [
        {
            "media_id": "first",
            "lane": "clip",
            "kind": "video",
            "output_start_s": 0,
            "output_end_s": 1,
        },
        {
            "media_id": "photo",
            "lane": "asset",
            "kind": "image",
            "output_start_s": 1,
            "output_end_s": 2,
        },
        {
            "media_id": "last",
            "lane": "clip",
            "kind": "video",
            "output_start_s": 2,
            "output_end_s": 3,
        },
    ]
    assert (
        check_requirement(
            requirement, plan_facts_from_rendered_montage({"story_timeline": rows}, record)
        ).status
        == "met"
    )
    assert (
        check_requirement(
            requirement, plan_facts_from_rendered_montage({"story_timeline": rows[::2]}, record)
        ).status
        != "met"
    )


def test_scoped_photo_placement_does_not_route_to_creation_when_edit_lanes_unavailable():
    from app.kria.brief import CurrentPlanShape, route_requirements

    request = "Put the photos on top of the videos."
    updates = apply_updates(
        None,
        [_style(request, {"photo_placement": "overlay"})],
        source_turn_id="1",
        creator_text=request,
    ).live()
    shape = CurrentPlanShape(has_render=True, can_edit_text=False, can_edit_timeline=False)
    assert route_requirements(updates, shape, message=request) == "editor_ops"
    assert route_requirements(updates, shape, message=request, full_replan=True) == "replan"


def test_draft_does_not_promise_overlay_when_native_lane_is_closed(monkeypatch):
    from app.kria.brief_checks import check_requirement, plan_facts_from_strategy
    from tests.services.test_creator_capabilities import (
        _enable_guided,
        _enable_timed_cards,
        _timed_manifest,
    )

    request = "Put the photos on top of the videos."
    requirement = apply_updates(
        None,
        [_style(request, {"photo_placement": "overlay"})],
        source_turn_id="1",
        creator_text=request,
    ).live()[0]
    strategy = {"edit_format": "montage", "audio_strategy": "original_audio"}
    _enable_guided(monkeypatch)
    monkeypatch.setattr("app.config.settings.phone_timed_cards_enabled", False)
    assert (
        check_requirement(
            requirement, plan_facts_from_strategy(strategy, manifest=_timed_manifest(monkeypatch))
        ).status
        == "not_possible"
    )
    _enable_timed_cards(monkeypatch)
    assert (
        check_requirement(
            requirement, plan_facts_from_strategy(strategy, manifest=_timed_manifest(monkeypatch))
        ).status
        == "met"
    )


def test_photo_window_scheduler_respects_existing_cards_and_all_video_windows():
    from app.kria.photo_placement import schedule_photo_windows

    windows = schedule_photo_windows(
        [("p1", None), ("p2", 0.2), ("p3", None)],
        video_windows=[(0, 2), (3, 5)],
        occupied=[(0.8, 1.5), (3.5, 4)],
    )
    assert set(windows) == {"p1", "p2", "p3"}
    assert abs(windows["p2"][1] - windows["p2"][0] - 0.2) < 1e-6
    for start, end in windows.values():
        assert end > start
        assert (0 <= start < end <= 2) or (3 <= start < end <= 5)
        assert end <= 0.8 or start >= 1.5
        assert end <= 3.5 or start >= 4
    assert all(a[1] <= b[0] for a, b in zip(windows.values(), list(windows.values())[1:]))


def test_photo_window_scheduler_refuses_when_no_safe_room():
    import pytest

    from app.kria.photo_placement import schedule_photo_windows

    with pytest.raises(ValueError, match="photo"):
        schedule_photo_windows([("p1", 1.5), ("p2", None)], video_windows=[(0, 1)])


def test_photo_placement_teaching_is_only_sent_to_supported_montage_prompts(monkeypatch):
    from app.agents._schemas.brief_extractor import BriefExtractionInput
    from app.agents.brief_extractor import BriefExtractorAgent
    from app.agents.main_creator import MainCreatorAgent, MainCreatorInput
    from tests.services.test_creator_capabilities import (
        _enable_guided,
        _enable_timed_cards,
        _timed_manifest,
    )

    def verify(manifest, *, offered):
        main_input = MainCreatorInput(
            user_message="Make this edit.", capability_manifest=manifest, brief_enabled=True
        )
        prompt = MainCreatorAgent(None).render_prompt(main_input)
        assert ('"photo_placement": "overlay"' in prompt) is offered
        from app.agents.main_creator import photo_placement_taught

        assert photo_placement_taught(manifest) is offered
        narrow = BriefExtractorAgent(None).render_prompt(
            BriefExtractionInput(
                user_message="Change the photos.",
                require_request_scope=True,
                photo_placement_open=photo_placement_taught(manifest),
            )
        )
        for rendered in (prompt, narrow):
            assert ('"photo_placement": "overlay"' in rendered) is offered
            assert ('"photo_placement": "sequence"' in rendered) is offered
        assert ("Converting photos between standalone cuts" in narrow) is offered

    _enable_guided(monkeypatch)
    monkeypatch.setattr("app.config.settings.phone_timed_cards_enabled", False)
    verify(_timed_manifest(monkeypatch), offered=False)
    _enable_timed_cards(monkeypatch)
    verify(_timed_manifest(monkeypatch), offered=True)
    verify(_timed_manifest(monkeypatch, "subtitled"), offered=False)
    verify(_timed_manifest(monkeypatch, has_voiceover=True), offered=False)


def test_timed_photo_card_contract_keeps_omit_distinct_from_clear():
    import pytest
    from pydantic import ValidationError

    from app.kria.api_schemas import EditorStateLanes
    from app.routes.generative_jobs import EditorCommitRequest

    card = {"id": "photo-1", "media_id": "image-1", "start_s": 1.0, "end_s": 2.0}
    for model in (EditorCommitRequest, EditorStateLanes):
        assert model().phone_timed_cards is None
        assert model(phone_timed_cards=[]).phone_timed_cards == []
        assert model(phone_timed_cards=[card]).phone_timed_cards == [card]
        with pytest.raises(ValidationError):
            model(phone_timed_cards=[card] * 101)
        with pytest.raises(ValidationError):
            model(phone_timed_cards=["not a card"])


def test_direct_editor_model_only_sees_the_conversion_operation_when_offered():
    from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput

    snapshot = {
        "editor_ops_version": 2,
        "allowed_op_families": ["timed_overlay"],
        "timed_overlay_repair": {"convertible_images": 3, "existing_cards": 2},
    }
    agent = EditCopilotAgent(None)
    open_prompt = agent.render_prompt(EditCopilotInput(utterance="Edit", variant_snapshot=snapshot))
    assert "convert_sequential_photos_to_overlays" in open_prompt
    assert "convertible_images=3" in open_prompt and "existing_cards=2" in open_prompt

    closed = {**snapshot, "allowed_op_families": []}
    closed_prompt = agent.render_prompt(EditCopilotInput(utterance="Edit", variant_snapshot=closed))
    assert "convert_sequential_photos_to_overlays" not in closed_prompt
    assert "convertible_images=3" not in closed_prompt
