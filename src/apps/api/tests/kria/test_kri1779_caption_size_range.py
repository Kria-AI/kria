"""KRI-1779: a phone caption may be sized up to `CAPTION_SIZE_MAX_PX`, end to end.

The editor's size control stopped at 160 px. The new top is one limit
(`app.services.editor_limits`), read by the Save, the phone recipe compile, the cloud reburn,
chat and (generated into `EditorLimits`) the iPhone editor. Ways this breaks, each checked below:

1. a server bound still stops at the earlier top: the Save refuses 161 to the top
   (`test_save_accepts_every_size_up_to_the_top`), or the phone compile or the cloud reburn
   draws a larger pick at 160 (`test_the_phone_compile_and_cloud_reburn_keep_a_large_size`);
2. an existing size changes (`test_sizes_inside_the_earlier_range_are_kept_exactly`);
3. chat cannot reach the top for a build whose editor shows it
   (`test_chat_reaches_the_top_on_a_build_that_shows_it`);
4. chat goes past the earlier top for an older or unknown build, whose slider and pinch stop
   there (`test_chat_keeps_older_builds_at_the_earlier_top`);
5. the chat prompt changes for an older or unknown build, so its recorded answers go stale
   (`test_older_builds_read_the_same_caption_line_prompt`), or a newer build is still told 160
   (`test_a_build_that_shows_the_top_is_told_it`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pydantic import ValidationError

from app.agents import editor_ops_v2
from app.pipeline.captions import CaptionStyleOverrides
from app.pipeline.phone_captions import caption_look_from_variant
from app.routes.generative_jobs import (
    CaptionCue,
    EditorCaptionLinePlacement,
    EditorCommitCaptionMeta,
)
from app.services import kria_editor_ops as editor
from app.services.client_protocol import (
    LARGE_CAPTION_SIZE_PROTOCOL,
    bind_sending_build,
    unbind_sending_build,
)
from app.services.editor_limits import (
    CAPTION_SIZE_EARLIER_MAX_PX,
    CAPTION_SIZE_MAX_PX,
    CAPTION_SIZE_MIN_PX,
)
from tests.evals.request_following.author_action_fixtures import (
    CAPTION_SCOPE_CAPS,
    Scenario,
    _cues,
    build,
)

# The build before the one that shows the larger sizes, and a request that declares no build.
OLDER_BUILDS = [LARGE_CAPTION_SIZE_PROTOCOL - 1, None]


@contextmanager
def _sent_by(protocol: int | None) -> Iterator[None]:
    token = bind_sending_build(protocol)
    try:
        yield
    finally:
        unbind_sending_build(token)


def _saved_caption_meta(op: dict[str, Any], protocol: int | None) -> dict[str, Any]:
    with _sent_by(protocol):
        result = build(Scenario("test", "", [], [op], variant=_cues, caps=CAPTION_SCOPE_CAPS))
    probe = result["probe"]
    assert probe["parsed_ops"] and probe.get("compiles") is True, probe
    return editor.editor_payload_dump(result["compiled"].payload)["caption_meta"]


def test_the_top_is_a_meaningful_step_past_the_earlier_one() -> None:
    assert CAPTION_SIZE_MIN_PX == 36
    assert CAPTION_SIZE_EARLIER_MAX_PX == 160
    assert CAPTION_SIZE_MAX_PX >= 1.5 * CAPTION_SIZE_EARLIER_MAX_PX


@pytest.mark.parametrize("size", [CAPTION_SIZE_EARLIER_MAX_PX + 1, CAPTION_SIZE_MAX_PX])
def test_save_accepts_every_size_up_to_the_top(size: int) -> None:
    assert EditorCaptionLinePlacement(size_px=size).size_px == size
    assert EditorCommitCaptionMeta(size_px=size).size_px == size
    assert CaptionCue(start_s=0, end_s=1, text="hi", size_px=size).size_px == size
    for model, kwargs in (
        (EditorCaptionLinePlacement, {}),
        (EditorCommitCaptionMeta, {}),
        (CaptionCue, {"start_s": 0, "end_s": 1, "text": "hi"}),
    ):
        with pytest.raises(ValidationError):
            model(size_px=CAPTION_SIZE_MAX_PX + 1, **kwargs)
        with pytest.raises(ValidationError):
            model(size_px=CAPTION_SIZE_MIN_PX - 1, **kwargs)


def test_the_phone_compile_and_cloud_reburn_keep_a_large_size() -> None:
    look = caption_look_from_variant({"caption_size_px": CAPTION_SIZE_MAX_PX})
    assert look.text_size_px == CAPTION_SIZE_MAX_PX
    assert caption_look_from_variant({"caption_size_px": 999}).text_size_px == CAPTION_SIZE_MAX_PX
    overrides = CaptionStyleOverrides.from_value({"font_size_px": CAPTION_SIZE_MAX_PX})
    assert overrides is not None and overrides.font_size_px == CAPTION_SIZE_MAX_PX
    too_big = CaptionStyleOverrides.from_value({"font_size_px": 999})
    assert too_big is not None and too_big.font_size_px == CAPTION_SIZE_MAX_PX


@pytest.mark.parametrize("size", [CAPTION_SIZE_MIN_PX, 78, 121, CAPTION_SIZE_EARLIER_MAX_PX])
def test_sizes_inside_the_earlier_range_are_kept_exactly(size: int) -> None:
    assert caption_look_from_variant({"caption_size_px": size}).text_size_px == size
    overrides = CaptionStyleOverrides.from_value({"font_size_px": size})
    assert overrides is not None and overrides.font_size_px == size


def test_chat_reaches_the_top_on_a_build_that_shows_it() -> None:
    one_line = _saved_caption_meta(
        {"op": "patch_caption_line", "cue_id": "cue-2", "size_px": 400},
        LARGE_CAPTION_SIZE_PROTOCOL,
    )
    assert one_line["appearance"]["line_overrides"]["cue-2"]["size_px"] == CAPTION_SIZE_MAX_PX
    every_line = _saved_caption_meta(
        {"op": "patch_caption_line", "all": True, "size_px": 200}, LARGE_CAPTION_SIZE_PROTOCOL
    )
    assert every_line["size_px"] == 200
    meta = _saved_caption_meta(
        {"op": "set_caption_meta", "patch": {"size_px": 400}}, LARGE_CAPTION_SIZE_PROTOCOL
    )
    assert meta["size_px"] == CAPTION_SIZE_MAX_PX


@pytest.mark.parametrize("protocol", OLDER_BUILDS)
def test_chat_keeps_older_builds_at_the_earlier_top(protocol: int | None) -> None:
    one_line = _saved_caption_meta(
        {"op": "patch_caption_line", "cue_id": "cue-2", "size_px": 200}, protocol
    )
    assert one_line["appearance"]["line_overrides"]["cue-2"]["size_px"] == 160
    meta = _saved_caption_meta({"op": "set_caption_meta", "patch": {"size_px": 200}}, protocol)
    assert meta["size_px"] == 160


def _caption_line_prompt(protocol: int | None) -> str:
    snapshot = {"allowed_op_families": ["caption", "caption_lines"]}
    with _sent_by(protocol):
        prompt = editor_ops_v2.family_fragments(snapshot)
    assert "CAPTION LINE SIZE AND PLACE" in prompt
    assert "{{" not in prompt
    return prompt


@pytest.mark.parametrize("protocol", OLDER_BUILDS)
def test_older_builds_read_the_same_caption_line_prompt(protocol: int | None) -> None:
    prompt = _caption_line_prompt(protocol)
    assert '"size_px" 36-160,' in prompt
    assert str(CAPTION_SIZE_MAX_PX) not in prompt


def test_a_build_that_shows_the_top_is_told_it() -> None:
    prompt = _caption_line_prompt(LARGE_CAPTION_SIZE_PROTOCOL)
    assert f'"size_px" 36-{CAPTION_SIZE_MAX_PX},' in prompt
    assert prompt.replace(f"36-{CAPTION_SIZE_MAX_PX}", "36-160") == _caption_line_prompt(None)
