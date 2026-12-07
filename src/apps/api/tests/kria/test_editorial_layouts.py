"""Exercise rollout, optional picks, creator precedence, missing media and panel order."""

import uuid
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from app.config import settings
from app.schemas.slide_post import SlidePostDraft
from app.services.choice_questions import (
    ChoiceCapability,
    build_choice_question,
    collect_conflicts,
    open_conflicts,
)
from app.services.client_protocol import EDITORIAL_LAYOUTS_PROTOCOL
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD, stamp_phone_text_style


def test_choice_to_phone_style(monkeypatch):
    from app.kria.editorial_looks import with_look_previews

    uid = uuid.uuid4()
    for key in ("phone_text_styling_enabled", "editorial_layouts_enabled", "ios_device_only_mode"):
        monkeypatch.setattr(settings, key, True)
    monkeypatch.setattr(settings, "editorial_layouts_user_ids", [str(uid)])
    snapshot = {"clip_assignments": [{"kind": "video", "media_id": "clip", "duration_s": 8}]}
    strategy = {"edit_format": "subtitled", "caption_style": "auto"}
    cap = ChoiceCapability(
        creator_id=uid, thread_id="thread", client_protocol=EDITORIAL_LAYOUTS_PROTOCOL
    )
    assert not settings.editorial_layouts_for(uid, EDITORIAL_LAYOUTS_PROTOCOL - 1)
    assert not settings.editorial_layouts_for("other", EDITORIAL_LAYOUTS_PROTOCOL)
    pick = next(
        c for c in collect_conflicts(strategy, None, snapshot, cap) if c.kind == "caption_look"
    )
    assert pick not in open_conflicts(strategy, None, snapshot, cap)
    question = with_look_previews(build_choice_question(pick.candidate()), snapshot, strategy)
    assert all(o["preview"]["text_layers"] for o in question["options"])
    strategy["choice_answers"] = [
        {
            "kind": pick.kind,
            "conflict": pick.kind,
            "option": "ink",
            "input_digest": pick.input_digest,
        }
    ]
    job = SimpleNamespace(
        user_id=uid,
        assembly_plan={},
        all_candidates={
            "creator_strategy": strategy,
            "creator_client_protocol": EDITORIAL_LAYOUTS_PROTOCOL,
        },
    )
    stamp_phone_text_style(job)
    assert (
        job.assembly_plan[PHONE_TEXT_STYLE_FIELD]["requested"]["caption"]["font_family"]
        == "TikTok Sans Bold"
    )
    assert job.assembly_plan[PHONE_TEXT_STYLE_FIELD]["requested"]["caption"]["stroke_width"] > 0


@pytest.mark.parametrize(("kind", "count"), [("pair", 2), ("triptych", 3), ("feature", 1)])
def test_panel_export(tmp_path, kind, count):
    from app.pipeline.slide_post.build import compose_panels

    ids = [str(uuid.uuid4()) for _ in range(count)]
    panels = [{"asset_id": x} for x in ids]
    slides = [{"id": x, "kind": "image", "asset_id": x} for x in ids]
    slides[0]["edits"] = {"layout": {"kind": kind, "panels": panels}}
    draft = SlidePostDraft(platform_profile="tiktok_photo", slides=slides)
    layout = SlidePostDraft.model_validate_json(draft.model_dump_json()).slides[0].edits.layout
    paths = []
    for j, color in enumerate(["red", "green", "blue"][:count]):
        path = str(tmp_path / f"{j}.png")
        Image.new("RGB", (72, 108), color).save(path)
        paths.append(path)
    dest = str(tmp_path / "composite.png")
    compose_panels(paths, layout, (108, 191), dest)
    with Image.open(dest) as image:
        assert image.size == (108, 191)
        for j in range(count):
            rgb = image.convert("RGB").getpixel((50, int((j + 0.5) * 191 / max(count, 2))))
            assert rgb.index(max(rgb)) == j
        if kind == "feature":
            assert min(image.convert("RGB").getpixel((50, 156))) > 225
    panels[0]["asset_id"] = str(uuid.uuid4())
    with pytest.raises(ValidationError):
        SlidePostDraft(platform_profile="tiktok_photo", slides=slides)
