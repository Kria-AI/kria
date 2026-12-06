"""The choice must survive a recompile, never jump mid-phrase or displace a fixed line."""

import pytest

from app.config import settings
from app.kria.editorial_looks import apply_looks, digest
from app.pipeline.phone_captions import caption_look_from_variant, compile_caption_layers
from app.pipeline.phone_text_background import HEIGHT, WIDTH
from app.services.phone_text_styling import (
    generation_caption_cues,
    generation_style_fields,
    phone_text_policy_scope,
)


@pytest.mark.parametrize("mode", ["space", "quiet", "fixed", "no_frames", "blocked"])
def test_caption_positions_survive_rebuild(monkeypatch, mode):
    monkeypatch.setattr(settings, "caption_legibility_enabled", True)
    strategy = {"edit_format": "subtitled", "caption_style": "auto"}
    strategy["choice_answers"] = [
        {
            "kind": "caption_look",
            "option": "quiet" if mode == "quiet" else "space",
            "input_digest": digest("caption", strategy),
        }
    ]
    policy = {"version": 1, "preferences": {}, "requested": {}, "_environment_sampled": True}
    if mode == "fixed":
        policy["preferences"] = {"caption": {"position": "bottom"}}
    apply_looks(policy, strategy)
    if mode != "no_frames":
        policy["_background_frames"] = [
            {"pixels": bytes(WIDTH * HEIGHT), "start_s": 0, "end_s": 10}
        ]
    policy["_face_boxes"] = [
        {
            "box": (0, 0, 1, 1) if mode == "blocked" else (0.25, 0.35, 0.75, 0.60),
            "start_s": 0,
            "end_s": 10,
        }
    ]
    with phone_text_policy_scope(policy):
        cues = generation_caption_cues(
            [
                {"text": "One little", "start_s": 0, "end_s": 1.2},
                {"text": "detail.", "start_s": 1.2, "end_s": 2.6},
                {"text": "Another thought.", "start_s": 3.8, "end_s": 6.0},
            ]
        )
        kwargs = dict(canvas_width=1080, canvas_height=1920)
        layers = compile_caption_layers(cues, **kwargs)
        fields = generation_style_fields()
    assert len(layers) == 3
    overrides = fields["caption_editor_style"].get("line_overrides", {})
    if mode != "space":
        assert not overrides
        return
    assert overrides[cues[0]["id"]] == overrides[cues[1]["id"]]
    assert overrides[cues[0]["id"]]["position_y_frac"] < 0.32
    assert layers[2].runs[0].baseline_y > 1200
    again = compile_caption_layers(cues, look=caption_look_from_variant(fields), **kwargs)
    assert [[(r.text, r.x, r.baseline_y) for r in layer.runs] for layer in layers] == [
        [(r.text, r.x, r.baseline_y) for r in layer.runs] for layer in again
    ]
