"""KRI-1848 part 1: the editor chat counts clips the way the screen shows them.

Ways this could go wrong (written before the code), and the test for each:

* C1 "last" / "first" / "clip 3" picks a removed row: the prompt lists live clips only, in the
  order the screen plays them, with position k/N and `last`
  (`test_the_prompt_lists_live_clips_in_play_order`).
* C2 "last" needs counting: the prompt marks the clip that plays last with last=true, so the
  model reads it instead of counting (`test_the_prompt_lists_live_clips_in_play_order`).
* C4 the reply counts removed rows or storage order, so "clip 6" is not the sixth clip on screen,
  and names nothing she can check (`test_the_reply_numbers_clips_as_the_screen_does`).
* C5 a row's output time is stale (not laid out again since a reorder) and reorders the clips:
  times never decide the order, they are only reported when they disagree
  (`test_stale_output_times_never_reorder_clips`, `test_a_list_out_of_time_order_is_recorded`).
* C6 a row without an output time, or two that start together (FM2), make the report noisy: no
  report without every time, ties keep list order
  (`test_clip_order_without_output_times_is_list_order`).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.kria.reply_language import reply_language_for
from app.services.editor_clip_order import canonical_clip_order, clip_order_diverges


def _slot(index: int, start: float, end: float, **extra: Any) -> dict[str, Any]:
    return {
        "clip_index": index,
        "media_id": f"m{index}",
        "output_start_s": start,
        "output_end_s": end,
        "duration_s": end - start,
        **extra,
    }


# The phone shows street, alpacas, Moray (list order; the iPhone draws `timeline_slots` in list
# order). A clip removed earlier still holds its row (index 2), and the street row still carries
# the output time of an older layout, so sorting by time would make it the last clip.
_REORDERED = [
    _slot(0, 7.0, 10.0, moment="street"),
    _slot(1, 0.0, 3.0, moment="alpacas"),
    _slot(2, 3.0, 3.0, moment="valley road", removed=True),
    _slot(3, 3.0, 7.0, moment="Moray terraces"),
]


def _snapshot(slots: list[dict[str, Any]], *, allowed: list[str] | None = None) -> dict[str, Any]:
    return {
        "has_narrated_captions": False,
        "allowed_op_families": allowed if allowed is not None else ["text", "style", "timeline"],
        "text_bars": [],
        "slots": slots,
        "total_duration_s": 10.0,
    }


def test_stale_output_times_never_reorder_clips():
    assert canonical_clip_order(_REORDERED) == [0, 1, 3]
    assert clip_order_diverges(_REORDERED)


def test_clip_order_without_output_times_is_list_order():
    rows = [_slot(0, 5.0, 8.0), {"clip_index": 1, "duration_s": 2.0}, _slot(2, 0.0, 2.0)]
    assert canonical_clip_order(rows) == [0, 1, 2]
    assert not clip_order_diverges(rows)
    tied = [_slot(0, 0.0, 2.0), _slot(1, 0.0, 2.0), _slot(2, 2.0, 4.0)]
    assert not clip_order_diverges(tied)


def test_the_prompt_lists_live_clips_in_play_order():
    prompt = EditCopilotAgent(None).render_prompt(
        EditCopilotInput(utterance="x", prior_turns=[], variant_snapshot=_snapshot(_REORDERED))
    )
    block = prompt.split("CLIP SLOTS (in play order", 1)[1].split("\n\n", 1)[0]
    lines = [line for line in block.splitlines() if "slot_index=" in line]
    assert [line.split()[0:2] for line in lines[:3]] == [
        ["position=1/3", "slot_index=0"],
        ["position=2/3", "slot_index=1"],
        ["position=3/3", "slot_index=3"],
    ]
    assert "last=true" in lines[2] and "last=true" not in lines[0] + lines[1]
    assert "slot_index=2 " not in "\n".join(lines[:3])  # the removed row is not a clip on screen


def _job() -> Any:
    return SimpleNamespace(all_candidates={"clip_paths": []}, assembly_plan={}, id="job-1")


@pytest.mark.parametrize(
    ("language", "expected"),
    [("en", "Removed clip 3 ('Kutsal Vadi')"), ("tr", "3. klip ('Kutsal Vadi') kaldırıldı")],
)
def test_the_reply_numbers_clips_as_the_screen_does(language: str, expected: str):
    """Four rows, one removed earlier: the last clip on screen is the third, and the reply names
    it by the words her label shows on it."""
    from app.services.kria_editor_ops import compile_editor_ops
    from app.services.kria_editor_ops_diff import describe_diff

    slots = [
        {"slot_id": f"s{i}", "clip_index": i, "media_id": f"m{i}", "in_s": 0.0, "duration_s": 3.0}
        for i in range(4)
    ]
    slots[1]["removed"] = True
    label = {
        "id": "clip-label-media-m3",
        "text": "Kutsal Vadi",
        "start_s": 6.0,
        "end_s": 9.0,
        "segment_id": "s3",
    }
    variant = {"variant_id": "v", "text_elements": [label], "user_timeline": {"slots": slots}}
    compiled = compile_editor_ops(_job(), variant, [{"op": "remove_clip", "slot_index": 3}])
    with reply_language_for(language):
        lines = describe_diff(compiled.diff.entries, live_text_count=1)
    assert expected in lines[0], lines


def test_a_list_out_of_time_order_is_recorded(monkeypatch):
    from app.services import kria_editor_ops, pipeline_trace

    events = []
    monkeypatch.setattr(pipeline_trace, "record_pipeline_event", lambda *args: events.append(args))
    kria_editor_ops._note_clip_order_divergence(_job(), {"variant_id": "v"}, _REORDERED)
    kria_editor_ops._note_clip_order_divergence(_job(), {"variant_id": "v"}, _REORDERED[1:])
    assert events == [
        (
            "editor_chat",
            "clip_order_divergence",
            {"variant_id": "v", "list_order": [0, 1, 3], "time_order": [1, 3, 0]},
        )
    ]
