"""KRI-1847 PR B: the finished video's review never calls a text missing that is on screen.

Incident: prod thread 205cf2de (2026-12-17, Turkish chat). The review of the first render said
"Moray için sığdıramadığım bir yazı değişikliğini eklemedim" ("I didn't add a text change for
Moray that I couldn't fit"), read as "Moray was not added". T1 (read-only admin GET, job
f4a30bfc): the drop was a `patch_text` op on the Moray row (reason `replay_failed`, compose
stage); the rendered `text_elements` hold "Moray" and its detail at 5.13-8.0 s. The note is
`TextDrop.note()`'s last branch, which reads the same for a dropped change and a dropped text,
and the record the finished-render review reads (`text_drops_record`) keeps no op at all.

Journey: the composer's answer -> the REAL worker task (`_run_generative_job`: unified montage
planner, text pass, degrade, guided compiler) -> the variant's notes and the unified montage
record -> the finished-render review (`_approved_generation_review`) in the chat's language.
Only storage, the DB row and the composer's answer are fixed (`test_creation_text_degrade`'s
harness).

Failure modes written before the fix:
R1  A dropped change to a text that stays on screen is said as if the text were missing.
R2  A dropped added text is said as "one text change for ...", so she is not told it is gone.
R3  The finished-render review, rebuilt from the saved record, loses the difference.
R4  Turkish (or German) falls back to English, or keeps the "not added" reading.
R5  A record saved before this change (no op) is said differently, or breaks the review.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.kria.reply_language import reply_language_for
from app.pipeline.phone_plan_repair import _quoted
from app.services.creation_text_degrade import (
    TextDrop,
    finished_render_notes,
    text_drops_record,
)
from app.tasks import generative_build as gb
from app.tasks import kria_runtime
from tests.tasks.test_creation_text_degrade import (
    GOOD,
    THREAD,
    TITLE,
    Gate,
    _add,
    _after_end,
    _drawn,
    _job,
    _squash,
    _title_id,
)
from tests.tasks.test_unified_montage_dispatch import harness  # noqa: F401


def _past_the_end_timing(snapshot: dict) -> dict:
    """A retime of her title to after the video ends: the op fails, the title stays."""
    total = snapshot["total_duration_s"]
    return {
        "op": "set_texts_timing",
        "selector": {"ids": [_title_id(snapshot)]},
        "start_s": total + 1,
        "end_s": total + 5,
    }


CHANGE_DROPPED = Gate(
    "replay_failed",
    lambda snap: [_add(GOOD), _past_the_end_timing(snap)],
    note=f"{_quoted(TITLE)} is in your video, but I couldn't make one change to it fit",
    kept=TITLE,
)
TEXT_DROPPED = Gate(
    "replay_failed",
    lambda snap: [_add(GOOD), _after_end("Past the end")(snap)],
    note=f"Left out {_quoted('Past the end')} because I couldn't make it fit",
    gone="Past the end",
)


def _review(job, variant: dict, language: str) -> str:
    thread = SimpleNamespace(id=THREAD, creator_id=None)
    execution = SimpleNamespace(result={}, target_draft_id=None)
    with reply_language_for(language):
        text, _receipts = kria_runtime._approved_generation_review(
            None, thread, job, variant, execution, "The confirmed edit is ready."
        )
    return text


def _render(harness, monkeypatch, gate: Gate):  # noqa: F811
    job, _contract = _job(harness, monkeypatch, gate)
    monkeypatch.setattr(gb, "_fail_job", lambda *args, **kwargs: True)
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device"
    return job, job.assembly_plan["variants"][0]


def test_a_dropped_change_to_a_text_on_screen_says_the_text_is_there(harness, monkeypatch):  # noqa: F811
    """R1, R3, R4: the prod Moray shape, through the real worker and the finished review."""
    job, variant = _render(harness, monkeypatch, CHANGE_DROPPED)

    assert _squash(TITLE) in _drawn(job)
    assert CHANGE_DROPPED.note in (variant.get("phone_repair_notes") or [])
    assert CHANGE_DROPPED.note in _review(job, variant, "en")
    turkish = _review(job, variant, "tr")
    assert f"{_quoted(TITLE)} videoda duruyor" in turkish
    assert "eklemedim" not in turkish


def test_a_dropped_text_says_it_was_left_out(harness, monkeypatch):  # noqa: F811
    """R2, R3: a text that never reached the video is named as left out."""
    job, variant = _render(harness, monkeypatch, TEXT_DROPPED)

    assert _squash("Past the end") not in _drawn(job)
    assert TEXT_DROPPED.note in _review(job, variant, "en")
    assert "text change" not in _review(job, variant, "en")
    assert "eklemedim" in _review(job, variant, "tr")


@pytest.mark.parametrize(
    "op,expected",
    [
        ("patch_text", "“Moray” is in your video, but I couldn't make one change to it fit"),
        ("add_text", "Left out “Moray” because I couldn't make it fit"),
        (None, "Left out one text change for “Moray” because I couldn't make it fit"),
    ],
)
def test_the_saved_record_keeps_which_kind_of_drop_it_was(op, expected):
    """R3, R5: the review reads the saved record; a record without an op reads as before."""
    drop = TextDrop(reason="replay_failed", action="dropped", text="Moray", op=op)
    plan = {"unified_montage": {"text_drops": text_drops_record("g1", [drop])}}

    with reply_language_for("en"):
        assert finished_render_notes(plan, {"g1"}) == [expected]


def test_a_record_saved_before_this_change_still_reads():
    """R5: prod records hold no op."""
    plan = {
        "unified_montage": {
            "text_drops": {
                "generation_id": "g1",
                "drops": [
                    {"reason": "replay_failed", "action": "dropped", "asked": True, "text": "Moray"}
                ],
            }
        }
    }

    with reply_language_for("tr"):
        assert finished_render_notes(plan, {"g1"}) == [
            "“Moray” için sığdıramadığım bir yazı değişikliğini eklemedim"
        ]
