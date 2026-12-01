import pytest

from app.agents._schemas.text_element import TextElement
from app.kria.brief_binding import BriefBinding
from app.pipeline.intro_look_fit import creator_stamp, look_seed
from app.pipeline.intro_scene_pick import INTRO_SCENE_ASK_FIELD
from app.services.creator_render_contract import (
    CONTRACT_FIELD,
    CreatorRenderContract,
    CreatorRenderContractError,
    TextRequirement,
    verify_phone_recipe,
)
from app.services.device_render import device_status
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.tasks import generative_build as gb
from tests.pipeline.test_phone_guided_plan import fixture
from tests.tasks.test_phone_guided_dispatch import setup


def test_first_montage_pins_styled_opening_and_later_card_with_a_shared_word(monkeypatch):
    job, _, db, planner, cloud = setup(monkeypatch)
    db.get.return_value = job
    title = "a wonderful spot for live music in Paris today"
    thread = "synthetic-montage"
    job.all_candidates["creator_strategy"] = {"opening_title": title}
    monkeypatch.setattr(gb.settings, "title_look_enabled", True)
    monkeypatch.setattr(
        gb.settings,
        "phone_render_verified_features",
        [
            "landscape",
            "basicComposition",
            "local1080Export",
            "audioMix",
            "positionedText",
            "animatedText",
        ],
    )
    monkeypatch.setattr(
        "app.pipeline.phone_guided_text_placement.build_phone_face_sampler",
        lambda *args, **kwargs: lambda *args: ([], {}),
    )
    monkeypatch.setattr(
        "app.services.phone_text_styling.select_fonts",
        lambda *args, **kwargs: {"title": "Unbounded"},
    )
    plan, _ = fixture()
    plan.output_orientation = "landscape"
    plan.approved_duration_s = plan.resolved_duration_s = 6.2
    (clip,) = plan.story_timeline
    clip.source_end_s = 8.2
    clip.output_end_s = clip.duration_s = 6.2
    beat = plan.beat_windows[0]
    beat.end_s = beat.approved_duration_s = beat.resolved_duration_s = 6.2
    look = dict(
        role="generative_intro",
        position="custom",
        x_frac=0.5,
        size_px=104,
        font_family="Permanent Marker",
        max_width_frac=0.8,
        alignment="center",
        effect="fade-in",
    )
    plan.text_elements = [
        TextElement(id="guided-title", text=title, start_s=0.0, end_s=3.2, y_frac=0.16, **look),
        TextElement(
            id="guided-closing-title", text="Paris", start_s=3.2, end_s=6.2, y_frac=0.5, **look
        ),
    ]
    planner.return_value = (plan.model_dump(mode="json"), None)
    stamp = creator_stamp(
        title,
        look_seed(thread, job.user_id, title),
        "grotesk_pen",
        {
            "ink": "cream",
            "zone": "above_head",
            "voices": "accent accent accent solid solid solid solid solid solid",
            "entrance": "ink",
        },
    )
    assert stamp
    contract = CreatorRenderContract(generation_id="generation").rebind(
        exact_texts=(
            TextRequirement(role="opening", text=title),
            TextRequirement(role="closing", text="Paris"),
            TextRequirement(role="any", text=title),
        )
    )
    job.assembly_plan.update(
        {
            PHONE_TEXT_STYLE_FIELD: {
                "version": 1,
                "preferences": {
                    "title": {"position": "top"},
                    "all_text": {
                        "automatic_font": True,
                        "shadow_enabled": False,
                        "stroke_width": 0,
                    },
                },
                "informative_text_shapes": True,
                "informative_text_designs": True,
            },
            INTRO_SCENE_ASK_FIELD: stamp,
            "creator_brief_binding": BriefBinding.create(thread, None).model_dump(mode="json"),
            CONTRACT_FIELD: contract.model_dump(mode="json"),
        }
    )

    gb._run_phone_guided_job(str(job.id), job.assembly_plan, ownership_epoch=3)

    result = device_status(job, "guided_story")
    assert result.phase == "awaiting_device"
    first, second, closing = result.request.recipe.text_layers
    assert first.start == second.start == 0.0
    assert first.end == second.end == closing.start == 3.2
    assert first.anchor_y < closing.anchor_y < second.anchor_y
    visual_hook = " ".join(run.text for layer in (first, second) for run in layer.runs)
    assert visual_hook.casefold() == title.casefold()
    assert "".join(run.text for run in closing.runs) == "Paris"
    assert closing.end == result.request.recipe.duration
    rows = job.assembly_plan["variants"][0]["text_elements"]
    assert " ".join(row["text"] for row in rows[:2]) == title
    cloud.assert_not_called()

    wrong_words = result.request.recipe.model_copy(deep=True)
    wrong_words.text_layers[0].runs[0].text = "a different spot"
    with pytest.raises(CreatorRenderContractError) as exc:
        verify_phone_recipe(contract, wrong_words)
    assert exc.value.field_path == "opening_title"
    assert exc.value.missing_text == title
