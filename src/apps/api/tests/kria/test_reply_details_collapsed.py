"""A long reply told as one lead line, the rest behind "Details" (`kria.reply_details`).

Prod thread b44103a6 (2026-12-15): the finished-render review was one block of "Have a look at
these in the video" lines with no `reply_lead`, and the draft reply repeated every brief item
plus every sourced line. The review tests drive the real
``kria_runtime._approved_generation_reply`` with the recorded Cusco montage
(`tests/fixtures/kri1515_cusco_t5_review.json`), whose reply has Done and Have-a-look lines.

Ways this can go wrong:

1. An older build gets a lead. It would show the lead INSTEAD of the prose and lose the notes and
   left-out lines, so below the gate (or with no stamped build) the payload has no new key and
   `content` is byte-identical.
2. The lead disagrees with the rows (a miss said as "Done.") or hides the model's own summary.
3. A "Have a look" line is cut or repeated: the section holds each whole, once.
4. Left-out lines or notes vanish: they are sections, and `content` still has them.
5. A reply that carries lines in no receipt (the plan's group outcomes) gets a lead over rows
   that do not hold them.
6. A draft reply rewritten after its receipt reply (readiness hold, simpler version) keeps a lead
   that no longer matches it.
7. Turkish chat gets an English lead or heading.
8. The kill switch (`REPLY_DETAILS_MIN_CLIENT_PROTOCOL=999`) leaves the new keys on.
9. Empty receipts: nothing to collapse, no lead.
"""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.kria.brief import CreativeBrief
from app.kria.brief_binding import BriefBinding
from app.kria.brief_checks import ReplyParts, reply_parts_from_receipts
from app.kria.reply_details import (
    HEADS_UP,
    LEFT_OUT,
    NOTE,
    SOURCED,
    ReplyTail,
    collapsed_reply_fields,
    section,
)
from app.kria.reply_language import reply_language_for
from app.services.client_protocol import APPROVAL_CLIENT_PROTOCOL_FIELD, REPLY_DETAILS_PROTOCOL
from app.services.device_render import DEVICE_RENDER_FIELD
from app.tasks import kria_runtime

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "kri1515_cusco_t5_review.json"
_THREAD = uuid.UUID("6b52ecd6-657e-4cd7-bec3-1af22b996161")
_SENTENCE = "Make a montage from these clips."


def _reply(
    *,
    protocol: int | None,
    snapshot: bool = True,
    language: str | None = None,
    summary: str = "The edit is ready.",
    stamp_on_job: bool = False,
    monkeypatch: pytest.MonkeyPatch,
):
    data = json.loads(_FIXTURE.read_text())
    brief = CreativeBrief.model_validate(data["brief"])
    variant = copy.deepcopy(data["variant"])
    record = copy.deepcopy(data["unified_montage"])
    job = SimpleNamespace(
        id=uuid.UUID("2207172d-78ca-4ee2-9a87-efb88da63db7"),
        assembly_plan={
            "unified_montage": record,
            "variants": [variant],
            DEVICE_RENDER_FIELD: {
                variant["variant_id"]: {
                    "published_attempt": variant["render_generation_id"],
                    "requirement_generation": str(record["generation_id"]),
                }
            },
        },
        all_candidates={
            "creator_strategy": copy.deepcopy(data["creator_strategy"]),
            **({"creator_client_protocol": protocol} if stamp_on_job and protocol else {}),
        },
    )
    binding = BriefBinding.create(
        _THREAD,
        brief,
        media_snapshot={"clip_paths": list(data["clip_paths"])} if snapshot else None,
    )
    stamped = protocol is not None and not stamp_on_job
    execution = SimpleNamespace(
        result={
            "brief_binding": binding.model_dump(mode="json"),
            **({APPROVAL_CLIENT_PROTOCOL_FIELD: protocol} if stamped else {}),
        },
        target_draft_id=None,
    )
    monkeypatch.setattr(kria_runtime, "_source_fingerprints", lambda _job: {})
    monkeypatch.setattr(kria_runtime, "_with_clip_sound_toggles", lambda _j, _v, facts, **_: facts)
    with reply_language_for(language):
        reply = kria_runtime._approved_generation_reply(
            None, SimpleNamespace(id=_THREAD), job, variant, execution, summary
        )
        return reply, reply.details_fields(job, execution), job, execution


def test_an_older_build_gets_the_prose_and_no_new_key(monkeypatch):
    reply, fields, *_ = _reply(protocol=REPLY_DETAILS_PROTOCOL - 1, monkeypatch=monkeypatch)
    assert fields == {}
    assert _SENTENCE in reply.text and reply.receipts

    _unstamped, fields, *_ = _reply(protocol=None, monkeypatch=monkeypatch)
    assert fields == {}


def test_content_is_the_same_whatever_the_build(monkeypatch):
    old, *_ = _reply(protocol=REPLY_DETAILS_PROTOCOL - 1, snapshot=False, monkeypatch=monkeypatch)
    new, *_ = _reply(protocol=REPLY_DETAILS_PROTOCOL, snapshot=False, monkeypatch=monkeypatch)
    assert old.text == new.text
    assert old.receipts == new.receipts


def test_a_met_review_is_its_own_summary_with_every_row_behind_details(monkeypatch):
    reply, fields, *_ = _reply(protocol=REPLY_DETAILS_PROTOCOL, monkeypatch=monkeypatch)

    assert {row["status"] for row in reply.receipts} == {"met"}
    assert fields["reply_lead"] == "The edit is ready."
    assert fields["reply_details"] == []
    # r2 says the same sentence as r1: one row.
    assert "r1" in fields["reply_rows"] and "r2" not in fields["reply_rows"]


def test_unchecked_asks_are_one_look_section_with_each_sentence_once(monkeypatch):
    reply, fields, *_ = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, snapshot=False, monkeypatch=monkeypatch
    )

    assert fields["reply_lead"] == "Have a look at these in the video."
    [look] = fields["reply_details"]
    assert look["kind"] == "look"
    assert look["title"] == "Have a look at these in the video:"
    assert look["lines"] == [_SENTENCE]
    # `content` still carries the same line for the web and older builds.
    assert f"- {_SENTENCE}" in reply.text


def test_the_stamp_on_the_job_counts_when_the_execution_has_none(monkeypatch):
    _reply_obj, fields, *_ = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, stamp_on_job=True, monkeypatch=monkeypatch
    )
    assert "reply_lead" in fields


def test_the_kill_switch_removes_the_keys(monkeypatch):
    monkeypatch.setattr(settings, "reply_details_min_client_protocol", 999)
    _reply_obj, fields, *_ = _reply(protocol=REPLY_DETAILS_PROTOCOL, monkeypatch=monkeypatch)
    assert fields == {}


def test_a_summary_too_long_for_one_line_moves_into_details(monkeypatch):
    summary = "Your video is ready. " + "It follows the order you uploaded. " * 8
    _reply_obj, fields, *_ = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, summary=summary, monkeypatch=monkeypatch
    )
    assert fields["reply_lead"] == "Done."
    assert fields["reply_details"] == [{"kind": NOTE, "lines": [summary.strip()]}]


def test_turkish_lead_and_heading(monkeypatch):
    _reply_obj, fields, *_ = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, snapshot=False, language="tr", monkeypatch=monkeypatch
    )
    assert fields["reply_lead"] == "Bunlara videoda bir göz at."
    assert fields["reply_details"][0]["title"] == "Bunlara videoda bir göz at:"


def test_a_note_rides_as_a_section_and_stays_in_content(monkeypatch):
    reply, _fields, job, execution = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, monkeypatch=monkeypatch
    )
    noted = reply.with_note("I used your own song under the clips.")
    fields = noted.details_fields(job, execution)

    assert noted.text.endswith(" I used your own song under the clips.")
    assert fields["reply_details"][-1] == {
        "kind": NOTE,
        "lines": ["I used your own song under the clips."],
    }


def test_plan_outcome_rows_are_in_no_receipt_so_nothing_collapses():
    brief = CreativeBrief(version=1, requirements=[])
    parts = reply_parts_from_receipts(
        brief,
        [],
        summary="Done.",
        outcomes=[{"status": "met", "name": "Group: Day 1", "reason": None}],
    )
    assert parts.has_outcomes
    assert collapsed_reply_fields(parts) == {}


def _parts(text: str) -> ReplyParts:
    return ReplyParts(text=text, lead="Have a look at these in the video.", look=("A", "B"))


def test_a_draft_reply_still_exactly_its_receipt_reply_plus_tail_collapses():
    receipts = [{"requirement_id": "r1"}]
    parts = _parts("- A\nHave a look")
    tail = ReplyTail()
    sourced = (
        "Sourced on-screen explanations (shown only if you approve this draft):\n"
        "- 0:00–0:03 · “x” · Source: a.com"
    )
    heads_up = "Heads-up for this video:\n- I can't use the hook yet"
    tail.add(sourced, section(SOURCED, sourced, titled=True))
    tail.add(heads_up, section(HEADS_UP, heads_up, titled=True))
    reply = f"{parts.text}\n{sourced}\n{heads_up}"

    fields = tail.collapsed(parts, reply, receipts=receipts, client_protocol=REPLY_DETAILS_PROTOCOL)

    assert fields["reply_lead"] == "Have a look at these in the video."
    assert [item["kind"] for item in fields["reply_details"]] == ["look", "sourced", "heads_up"]
    assert fields["reply_details"][1]["title"].startswith("Sourced on-screen")
    assert fields["reply_details"][1]["lines"] == ["0:00–0:03 · “x” · Source: a.com"]


def test_a_rewritten_draft_reply_keeps_no_lead():
    parts = _parts("- A")
    tail = ReplyTail()
    held = "I held this first draft back."
    assert (
        tail.collapsed(
            parts, held, receipts=[{"requirement_id": "r1"}], client_protocol=REPLY_DETAILS_PROTOCOL
        )
        == {}
    )


def test_no_receipts_or_an_older_build_collapses_nothing():
    parts = _parts("- A")
    tail = ReplyTail()
    assert tail.collapsed(parts, "- A", receipts=[], client_protocol=REPLY_DETAILS_PROTOCOL) == {}
    assert (
        tail.collapsed(
            parts,
            "- A",
            receipts=[{"requirement_id": "r1"}],
            client_protocol=REPLY_DETAILS_PROTOCOL - 1,
        )
        == {}
    )
    assert (
        tail.collapsed(None, "- A", receipts=[{"requirement_id": "r1"}], client_protocol=999) == {}
    )


def test_a_sentence_said_once_under_look_is_not_also_a_done_row(monkeypatch):
    """The Cusco sentence is two asks: r1 met, r2 unchecked. The reply lists it once, under
    "Have a look"; the payload names no row for it, so a client cannot draw r1 as a Done row of
    the same sentence (the prod review had 8 met receipts and six look lines)."""
    reply, fields, *_ = _reply(
        protocol=REPLY_DETAILS_PROTOCOL, snapshot=False, monkeypatch=monkeypatch
    )

    assert {row["requirement_id"]: row["status"] for row in reply.receipts}["r1"] == "met"
    assert "r1" not in fields["reply_rows"] and "r2" not in fields["reply_rows"]


def test_a_heads_up_and_left_out_lines_are_sent_visible_and_notes_are_not():
    parts = _parts("- A")
    tail = ReplyTail()
    heads_up = "Heads-up for this video:\n- I can't use the hook yet"
    left_out = "Left out in the simpler version: the drone shot"
    tail.add(heads_up, section(HEADS_UP, heads_up, titled=True))
    tail.add(left_out, section(LEFT_OUT, left_out))
    tail.add("A note", section(NOTE, "A note"))
    reply = f"{parts.text}\n{heads_up}\n{left_out}\nA note"

    fields = tail.collapsed(
        parts, reply, receipts=[{"requirement_id": "r1"}], client_protocol=REPLY_DETAILS_PROTOCOL
    )

    visible = {item["kind"]: item.get("visible", False) for item in fields["reply_details"]}
    assert visible == {"look": False, "heads_up": True, "left_out": True, "note": False}
