"""Creative montage layouts preserve legacy split bytes and fail closed for old apps."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import settings
from app.kria.split_screen import RecipeSplitScreenSection, SplitScreenSection
from app.routes import generative_jobs as gj
from app.routes.generative_jobs import TimelineSlotEdit
from app.services.client_protocol import (
    MONTAGE_LAYOUTS_FEATURE,
    MONTAGE_LAYOUTS_PROTOCOL,
    clear_request_context,
    set_client_features,
    set_client_protocol,
)
from app.services.device_render import device_status
from app.services.split_screen_editor import require_split_screen_commit
from tests.routes._editor_capability_job import capability_job, section, slot


def test_legacy_three_panel_section_omits_creative_fields() -> None:
    section = SplitScreenSection.model_validate({"id": "legacy", "duration_s": 3, "panel_count": 3})
    assert section.model_dump(mode="json") == {
        "id": "legacy",
        "panel_weights": [1, 1, 1],
        "gutter": 0,
        "background_color": "#000000",
        "duration_s": 3.0,
        "panel_count": 3,
    }
    recipe = RecipeSplitScreenSection.model_validate(
        {"id": "legacy", "panel_weights": [1, 1, 1], "start": 0, "end": 3}
    )
    assert recipe.model_dump(mode="json") == {
        "id": "legacy",
        "panel_weights": [1, 1, 1],
        "gutter": 0,
        "background_color": "#000000",
        "start": 0.0,
        "end": 3.0,
    }


@pytest.mark.parametrize(
    "section",
    [
        {"id": "two", "duration_s": 3, "panel_count": 2, "presentation": "postcards"},
        {
            "id": "collapse",
            "duration_s": 3,
            "panel_count": 3,
            "presentation": "postcards",
            "collapse_empty_panels": True,
            "panel_offsets": [{"x": 0, "y": 0}] * 3,
        },
        {
            "id": "missing",
            "duration_s": 3,
            "panel_count": 3,
            "presentation": "contact_sheet_reveal",
        },
        {
            "id": "overflow",
            "duration_s": 3,
            "panel_count": 3,
            "presentation": "postcards",
            "panel_offsets": [{"x": 0.26, "y": 0}] * 3,
        },
    ],
)
def test_creative_section_rejects_invalid_shapes(section: dict) -> None:
    with pytest.raises(ValidationError):
        SplitScreenSection.model_validate(section)


def test_creative_commit_requires_protocol_and_explicit_feature_header(monkeypatch) -> None:
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "splitScreen", "montageLayouts"],
    )
    proposed = [
        SplitScreenSection.model_validate(
            {
                "id": "cards",
                "duration_s": 3,
                "panel_count": 3,
                "presentation": "postcards",
                "panel_offsets": [{"x": 0, "y": 0}] * 3,
            }
        )
    ]

    class Payload:
        timeline_slots = [
            TimelineSlotEdit.model_validate(
                {
                    "slot_id": "first",
                    "clip_index": 0,
                    "in_s": 0,
                    "duration_s": 3,
                    "split_section_id": "cards",
                    "split_panel_index": 0,
                    "split_offset_s": 0,
                }
            ),
            TimelineSlotEdit.model_validate(
                {
                    "slot_id": "second",
                    "clip_index": 1,
                    "in_s": 0,
                    "duration_s": 3,
                    "split_section_id": "cards",
                    "split_panel_index": 1,
                    "split_offset_s": 0,
                }
            ),
            TimelineSlotEdit.model_validate(
                {
                    "slot_id": "third",
                    "clip_index": 2,
                    "in_s": 0,
                    "duration_s": 3,
                    "split_section_id": "cards",
                    "split_panel_index": 2,
                    "split_offset_s": 0,
                }
            ),
        ]
        split_screen_sections = proposed

    variant = {"render_destination": "device", "user_timeline": {"split_screen_sections": []}}
    try:
        for protocol, features in (
            (MONTAGE_LAYOUTS_PROTOCOL - 1, MONTAGE_LAYOUTS_FEATURE),
            (MONTAGE_LAYOUTS_PROTOCOL, ""),
        ):
            set_client_protocol(protocol)
            set_client_features(features)
            with pytest.raises(HTTPException) as refused:
                require_split_screen_commit(variant, Payload())
            assert refused.value.status_code == 426
            assert refused.value.detail["feature"] == "montage_layouts"

        set_client_protocol(MONTAGE_LAYOUTS_PROTOCOL)
        set_client_features(MONTAGE_LAYOUTS_FEATURE)
        require_split_screen_commit(variant, Payload())
    finally:
        clear_request_context()


def test_postcards_save_reopen_and_resave_preserves_recipe(monkeypatch) -> None:
    """The real editor commit stores creative metadata and pins its recipe capability."""
    job = capability_job(monkeypatch)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "montageLayouts"],
    )
    variant = job.assembly_plan["variants"][0]
    sections = [
        section(
            4,
            3,
            presentation="postcards",
            panel_offsets=[{"x": 0.1, "y": -0.1}, {"x": 0, "y": 0}, {"x": -0.1, "y": 0.1}],
        )
    ]
    slots = [slot(0, panel=0), slot(2, panel=1), slot(3, panel=2)]
    body = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "timeline_slots": slots,
            "split_screen_sections": sections,
        }
    )
    gj.prepare_editor_commit(job, "original_text", body)

    reopened = gj.dispatch_get_timeline(job, "original_text", sign_url=lambda *_: "https://m")
    assert reopened["split_screen_sections"][0]["presentation"] == "postcards"
    assert reopened["split_screen_sections"][0]["panel_offsets"][0] == {"x": 0.1, "y": -0.1}
    try:
        set_client_protocol(MONTAGE_LAYOUTS_PROTOCOL)
        set_client_features("")
        with pytest.raises(HTTPException) as refused:
            gj.dispatch_get_timeline(job, "original_text", sign_url=lambda *_: "https://m")
        assert refused.value.status_code == 426
        assert refused.value.detail["feature"] == "montage_layouts"
        set_client_features(MONTAGE_LAYOUTS_FEATURE)
        assert (
            gj.dispatch_get_timeline(job, "original_text", sign_url=lambda *_: "https://m")[
                "split_screen_sections"
            ]
            == reopened["split_screen_sections"]
        )
    finally:
        clear_request_context()
    recipe = device_status(job, "original_text").request.recipe
    assert "montageLayouts" in recipe.required_capabilities

    gj.prepare_editor_commit(
        job,
        "original_text",
        gj.EditorCommitRequest.model_validate(
            {
                "base_generation": gj.variant_render_baseline(job.assembly_plan["variants"][0]),
                "editor_state_version": 2,
                "timeline_slots": reopened["slots"],
                "split_screen_sections": reopened["split_screen_sections"],
            }
        ),
    )
    assert (
        "montageLayouts" in device_status(job, "original_text").request.recipe.required_capabilities
    )


def test_contact_sheet_reveal_refuses_a_panel_without_final_third_coverage(monkeypatch) -> None:
    job = capability_job(monkeypatch)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "montageLayouts"],
    )
    variant = job.assembly_plan["variants"][0]
    body = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "timeline_slots": [
                slot(0, panel=0),
                slot(2, panel=1, duration_s=2),
                slot(3, panel=2),
            ],
            "split_screen_sections": [
                section(
                    4,
                    3,
                    presentation="contact_sheet_reveal",
                    reveal_panel=1,
                )
            ],
        }
    )
    with pytest.raises(HTTPException, match="invalid_split_screen"):
        gj.prepare_editor_commit(job, "original_text", body)


def test_creative_recipe_requires_header_on_device_read(monkeypatch) -> None:
    """The montage protocol alone cannot receive a creative recipe."""
    from app.routes.device_render import _client_update_detail

    recipe = SimpleNamespace(required_capabilities={"montageLayouts"})
    status = SimpleNamespace(request=SimpleNamespace(recipe=recipe))
    try:
        set_client_protocol(MONTAGE_LAYOUTS_PROTOCOL)
        set_client_features("")
        assert _client_update_detail(SimpleNamespace(assembly_plan={}), {}, status) == {
            "code": "client_update_required",
            "feature": "montage_layouts",
            "minimum_client_protocol": MONTAGE_LAYOUTS_PROTOCOL,
        }

        set_client_features(MONTAGE_LAYOUTS_FEATURE)
        assert _client_update_detail(SimpleNamespace(assembly_plan={}), {}, status) is None
    finally:
        clear_request_context()
