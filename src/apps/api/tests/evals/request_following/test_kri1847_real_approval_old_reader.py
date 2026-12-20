"""KRI-1847 rolling deploy: an approval written by this code, read by the previous render worker.

Review on #2836 (#prs, 2026-12-20): the compatibility test built the left-out payload itself
and cleared ``failure`` by hand. This one takes the payload a real approval stores.

Journey: the T06 chat through the real runtime turn (``run_kria_turn`` over scratch Postgres,
the harness of ``test_kri881_research_before_approval``). The research the draft turn runs
fails with each failure reason this PR adds: the research call raises the exception the
placement guard raises (``NoRoom``, ``NoPause``), and everything after it is the real code
(the failure classification, the "simpler version" draft, the binding the approval pins).
The binding is read from the stored draft row as JSON and handed to the render worker's
reader as the previous release runs it (its ``ResearchFailure`` without ``no_room`` and
``no_pause``). Model calls are recorded answers; nothing calls a network.

Failure modes written before the test:
R1  The approval pins the failed result itself, or the left-out pin keeps its ``failure``,
    so the previous render worker cannot parse the binding and the render fails during the
    rolling deploy.
R2  The draft is held back instead of going ahead without the sourced text, so there is no
    approval to check (the test would pass vacuously).
R3  The stored binding differs from what this code's reader returns (the old read drops or
    changes the research the creator approved).
R4  The test leaves its creator behind in the shared database, so a later test in the same
    worker that counts every account (the creator attempts report) counts one creator too many.
"""

from __future__ import annotations

import json
from enum import StrEnum

import pytest
from pydantic import Field
from sqlalchemy import delete, update

from app.database import sync_session
from app.models import CreationThread, CreatorEditDraft, Job, User, VideoFeedback
from app.schemas.research import PreparedResearch, ResearchFailure
from app.services import researched_text
from tests.evals.request_following.test_kri881_research_before_approval import (
    INSTITUTIONAL,
    _approved_binding,
    _dispose_async_engine,  # noqa: F401 - autouse
    _flags,  # noqa: F401 - autouse: prod flags and an in-memory research cache
    _record,
    _reply,
    _turn,
)

_NEW = {
    ResearchFailure.NO_ROOM: researched_text.NoRoom(
        "The explanation overlaps protected text; the edit is unchanged"
    ),
    ResearchFailure.NO_PAUSE: researched_text.NoPause(
        "No pause in the talking is long enough to read the explanation"
    ),
}
_OldFailure = StrEnum(
    "ResearchFailure", {m.name: m.value for m in ResearchFailure if m not in _NEW}
)


class _OldPreparedResearch(PreparedResearch):
    failure: _OldFailure | None = Field(default=None, exclude_if=lambda value: value is None)


@pytest.fixture
def forget_creators():
    """R4: removes each thread's creator after the test, whether it passed or not."""
    threads: list = []
    yield threads
    with sync_session() as db:
        owners = [db.get(CreationThread, thread_id).creator_id for thread_id in threads]
        # Jobs reference users without a cascade; the thread references its job back.
        db.execute(
            update(CreationThread)
            .where(CreationThread.creator_id.in_(owners))
            .values(active_job_id=None)
        )
        db.execute(delete(VideoFeedback).where(VideoFeedback.user_id.in_(owners)))
        db.execute(delete(Job).where(Job.user_id.in_(owners)))
        db.execute(delete(User).where(User.id.in_(owners)))
        db.commit()


def _stored_binding(draft_id) -> dict:  # noqa: ANN001
    """The approval's binding exactly as Postgres stores it, through a JSON round trip."""
    with sync_session() as db:
        row = db.get(CreatorEditDraft, draft_id)
        return json.loads(json.dumps(row.snapshot_json["brief_binding"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", list(_NEW), ids=[f.value for f in _NEW])
async def test_the_previous_render_worker_reads_a_real_approval_after_each_new_failure(
    monkeypatch, failure, forget_creators
) -> None:
    from app.tasks.generative_build import _approved_research

    calls = _record(monkeypatch, INSTITUTIONAL)
    seen: list[str] = []

    def refuse(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(failure.value)
        raise _NEW[failure]

    monkeypatch.setattr(researched_text, "run_researched_revision", refuse)
    result, accepted, thread_id = await _turn(monkeypatch)
    forget_creators.append(thread_id)

    # R2: research really ran and failed, and the draft went ahead to an approval.
    assert seen == [failure.value]
    assert calls["copy"] == calls["review"] == 0
    assert result["status"] == "awaiting_approval", result
    approvals, binding = _approved_binding(accepted.turn_id)
    assert len(approvals) == 1
    assert "Here's the simpler version." in str(_reply(thread_id).content)

    stored = _stored_binding(approvals[0].draft_id)
    pinned = stored["prepared_research"]
    import app.schemas.research as research_schema

    current = _approved_research({"creator_brief_binding": stored})
    monkeypatch.setattr(research_schema, "PreparedResearch", _OldPreparedResearch)
    # R1: the previous render worker parses what the approval stored (it raises on a pinned
    # ``no_room`` or ``no_pause``).
    old = _approved_research({"creator_brief_binding": stored})

    assert isinstance(old, _OldPreparedResearch)
    assert pinned["status"] == "ready" and pinned["waived"] is True, pinned
    assert "failure" not in pinned, pinned
    # R3: the old read is the research the creator approved, unchanged.
    assert old.model_dump(mode="json") == current.model_dump(mode="json")
    assert binding.prepared_research == pinned
