"""KRI-1919 rolling deploy: an approval written by this code, read by the previous render worker.

``PreparedResearch.dropped_lines`` is the receipt of a line refused with no time left to correct
it. The previous release's ``PreparedResearch`` forbids extra fields, so a pin that carried the
receipt would fail ``model_validate`` in ``generative_build._approved_research`` on every approved
job whose research dropped a line, for a worker of the old release during the rolling deploy and
for a rollback (the hazard ``test_kri1847_real_approval_old_reader.py`` guards for new failures).
The receipt therefore lives on the cached result and in the log, and ``_attached`` leaves it out
of the pin (``research_preview._NOT_PINNED``).

Journey: the T06 chat through the real runtime turn (``run_kria_turn`` over scratch Postgres, the
harness of ``test_kri881_research_before_approval``) with the real ``prepare``. The writer's
answer is the recorded one; one line comes back refused late, the way ``run_researched_revision``
reports it. The binding is read from the stored draft row as JSON and handed to the previous
release's model.

Failure modes written before the test:
D1  The approval's pin carries ``dropped_lines``: the previous worker cannot parse it, so the
    render of an approved job fails during the rolling deploy or after a rollback.
D2  The receipt is dropped on the way instead of only from the pin: the cached result (and so
    the log and support) no longer says which line went and why.
D3  The old reader parses the pin but reads different research than this code (R3 of KRI-1847).
D4  The test is vacuous: no line was dropped, or the previous model would also have accepted the
    field. Both are asserted.
D5  A result with nothing dropped pins differently from before (digest drift for every approval).
D6  Switch off or no part facts: nothing is dropped, so D5 covers it; no separate flag exists.
D7  The test leaves its creator behind in the shared database (the harness removes it).
D8  The guard passes whatever ``_attached`` does (no red control). A second test puts the
    previous behaviour back (nothing left out of the pin) and requires the previous release's
    model to reject the stored binding.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ConfigDict, ValidationError, create_model

from app.database import sync_session
from app.kria import research_preview
from app.kria.brief_binding import BriefBinding
from app.models import CreatorEditDraft
from app.schemas.research import PreparedResearch
from app.services import researched_text
from tests.evals.request_following.test_kri881_research_before_approval import (
    INSTITUTIONAL,
    _approved_binding,
    _dispose_async_engine,  # noqa: F401 - autouse
    _flags,  # noqa: F401 - autouse: prod flags and an in-memory research cache
    _forget_seeded_creators,  # noqa: F401 - autouse: removes the creator _turn seeds
    _record,
    _turn,
)

_COLON = "The hook title joins a label and a claim with a colon; write one spoken line instead"

# The previous release's model: this one without the late-refusal field, extra fields forbidden.
_PreviousPreparedResearch = create_model(
    "PreviousPreparedResearch",
    __config__=ConfigDict(extra="forbid"),
    **{
        name: (field.annotation, field)
        for name, field in PreparedResearch.model_fields.items()
        if name != "dropped_lines"
    },
)


def _stored_binding(draft_id) -> dict:  # noqa: ANN001
    """The approval's binding exactly as Postgres stores it, through a JSON round trip."""
    with sync_session() as db:
        row = db.get(CreatorEditDraft, draft_id)
        return json.loads(json.dumps(row.snapshot_json["brief_binding"]))


def _capture_prepared(monkeypatch) -> list[PreparedResearch]:  # noqa: ANN001
    seen: list[PreparedResearch] = []
    real = research_preview.prepare

    def prepare(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        prepared = real(*args, **kwargs)
        seen.append(prepared)
        return prepared

    monkeypatch.setattr(research_preview, "prepare", prepare)
    return seen


def _refuse_a_line_late(monkeypatch) -> None:  # noqa: ANN001
    real = researched_text.run_researched_revision

    def late(*args, dropped=None, **kwargs):  # noqa: ANN002, ANN003, ANN202
        output = real(*args, dropped=dropped, **kwargs)
        dropped.append(
            researched_text.RefusedLine(
                level="hook",
                part_id="p1",
                heading="",
                text="Troy: Settled from the Bronze Age",
                error=researched_text.ResearchUnavailable(_COLON),
            )
        )
        return output

    monkeypatch.setattr(researched_text, "run_researched_revision", late)


@pytest.mark.asyncio
async def test_the_previous_render_worker_reads_an_approval_whose_research_dropped_a_line(
    monkeypatch,
) -> None:
    from app.tasks.generative_build import _approved_research

    _record(monkeypatch, INSTITUTIONAL)
    _refuse_a_line_late(monkeypatch)
    seen = _capture_prepared(monkeypatch)
    result, accepted, thread_id = await _turn(monkeypatch)

    # D4: research really ran, dropped a line, and the draft went ahead to an approval.
    assert result["status"] == "awaiting_approval", result
    assert len(seen) == 1 and seen[0].status == "ready"
    receipt = [line.model_dump(mode="json") for line in seen[0].dropped_lines]
    assert [(r["level"], r["part_id"], r["reason"]) for r in receipt] == [("hook", "p1", _COLON)]
    with pytest.raises(ValidationError, match="dropped_lines"):
        _PreviousPreparedResearch.model_validate(seen[0].model_dump(mode="json"))

    approvals, binding = _approved_binding(accepted.turn_id)
    assert len(approvals) == 1 and binding is not None
    stored = _stored_binding(approvals[0].draft_id)
    pinned = stored["prepared_research"]

    # D1: the pin leaves the receipt out, and the previous release parses what the approval stored.
    assert pinned["status"] == "ready" and "dropped_lines" not in pinned, pinned
    old = _PreviousPreparedResearch.model_validate(pinned)
    current = _approved_research({"creator_brief_binding": stored})
    assert BriefBinding.model_validate(stored).digest == binding.digest
    # D3: the old read is the research the creator approved, unchanged.
    assert old.model_dump(mode="json") == current.model_dump(mode="json")
    assert current.model_dump(mode="json") == seen[0].model_copy(
        update={"dropped_lines": []}
    ).model_dump(mode="json")

    # D2: the result the cache keeps (and the log line) still says which line went and why.
    cached = research_preview.cache_get(thread_id, seen[0].basis_digest)
    assert cached is not None
    assert [line.model_dump(mode="json") for line in cached.dropped_lines] == receipt


@pytest.mark.asyncio
async def test_a_result_with_nothing_dropped_pins_exactly_what_it_did_before(monkeypatch) -> None:
    _record(monkeypatch, INSTITUTIONAL)
    seen = _capture_prepared(monkeypatch)
    result, accepted, _thread_id = await _turn(monkeypatch)

    assert result["status"] == "awaiting_approval", result
    assert len(seen) == 1 and seen[0].dropped_lines == []
    approvals, _binding = _approved_binding(accepted.turn_id)
    pinned = _stored_binding(approvals[0].draft_id)["prepared_research"]
    # D5: the whole result is pinned, as before the field existed.
    assert pinned == seen[0].model_dump(mode="json")
    assert "dropped_lines" not in pinned
    _PreviousPreparedResearch.model_validate(pinned)


@pytest.mark.asyncio
async def test_red_control_a_pin_that_carries_the_receipt_is_unreadable_by_the_previous_release(
    monkeypatch,
) -> None:
    _record(monkeypatch, INSTITUTIONAL)
    _refuse_a_line_late(monkeypatch)
    monkeypatch.setattr(research_preview, "_NOT_PINNED", frozenset())
    result, accepted, _thread_id = await _turn(monkeypatch)

    assert result["status"] == "awaiting_approval", result
    approvals, _binding = _approved_binding(accepted.turn_id)
    pinned = _stored_binding(approvals[0].draft_id)["prepared_research"]
    # D8: with the receipt pinned (what the first draft of KRI-1919 did) the guard goes red.
    assert [line["level"] for line in pinned["dropped_lines"]] == ["hook"]
    with pytest.raises(ValidationError, match="dropped_lines"):
        _PreviousPreparedResearch.model_validate(pinned)
