"""KRI-1783 journey: the chat line, the draft it points at and the retry all agree.

Real submit -> worker -> planner -> editor compiler -> receipts -> draft commit on Postgres. Only
the two model calls are replaced: the brief extractor's requirement and the copilot's ops (parsed
by the real ``EditCopilotAgent`` against the snapshot the planner built). The draft is the one
prod thread a92e8dff restyled (a chat-written opening text, so not classified as a title), with
synthetic words.

Failure modes, written before the test:

1. The turn applies the restyle but its ``draft_applied`` line says "Couldn't ... Nothing changed
   for this" with the lead "I couldn't do that." (the incident).
2. The line is right but points at another draft: its ``turn_id`` is not the submitted request,
   or its ``draft_id`` / ``draft_revision`` is not the head the phone loads for the preview.
3. The head draft does not hold the change the line names (timeline and preview disagree).
4. A redelivered worker run, or the phone resending the same message (a delayed or failed
   refresh), commits a second draft or a second line for one request.
5. Red control: an ask about one thing whose turn changed another ("make the captions bigger"
   on the opening text's font) must still read "Couldn't", over the draft it did write.
6. A copilot that declined everything writes no draft, and its line names what did not change.

Mixed turn (one message, two asks: one applies, the copilot declines the other), written before
``test_a_mixed_turn_names_each_outcome_and_a_retry_applies_nothing_twice``:

7. The declined ask's line borrows the applied change ("Have a look" / "Partly" over the restyle),
   or the applied ask's line borrows the decline ("Couldn't" over the restyle): each line must
   name its own ask and its own outcome.
8. The restyle is named twice (on its ask's line and again under "Also changed"), or under the
   wrong ask.
9. The lead says everything worked ("Here's what changed.") or nothing did ("I couldn't do
   those.") over a turn where one ask landed and one did not.
10. Nothing is written for the declined ask: no row, or a row with no reason.
11. A retry (worker redelivery, or the phone resending the same message after a failed refresh)
    applies the restyle again: a second draft, a new draft revision, a second line, or receipts
    that change between the first answer and the retry.
"""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.agents._model_client import ModelClient
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.config import settings
from app.database import sync_session
from app.kria import planner
from app.kria.api_schemas import SubmitTurnBody
from app.kria.brief import BriefUpdate
from app.kria.runtime import submit_turn
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentSession,
    CreatorEditDraft,
    Job,
    PlanItem,
)
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_creative_brief import _MANIFEST
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

# The KRI-1365 ready edit (its draft, clips and paths), read here so a change to that test's
# helpers never silently changes this journey's draft.
FIXTURE = json.loads(
    (Path(__file__).parents[1] / "fixtures/kria_replay/kri1365_edit_route/fixture.json").read_text()
)
session_factory = async_sessionmaker(
    create_async_engine(settings.asyncpg_database_url, poolclass=NullPool), expire_on_commit=False
)


def _job(user_id, item_id, *, status, variants):  # noqa: ANN001, ANN202
    job_id = uuid.uuid4()
    variant_rows = copy.deepcopy(variants)
    for variant in variant_rows:
        for slot in variant["ai_timeline"]["slots"]:
            slot["source_gcs_path"] = slot["source_gcs_path"].replace(
                FIXTURE["ids"]["ready_job_id"], str(job_id)
            )
    return Job(
        id=job_id,
        user_id=user_id,
        status=status,
        mode="generative",
        raw_storage_path="",
        selected_platforms=["tiktok"],
        content_plan_item_id=item_id,
        content_plan_ownership_epoch=0,
        all_candidates={"clip_paths": [clip["gcs_path"] for clip in FIXTURE["clips"]]},
        assembly_plan={"variants": variant_rows},
    )


def _head(thread_id):  # noqa: ANN001, ANN202
    with sync_session() as db:
        return db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == thread_id, CreatorEditDraft.is_head.is_(True)
            )
        )


OPENING = {
    "id": "kria-opening",
    "text": "Synthetic transfer news",
    "start_s": 0.0,
    "end_s": 3.0,
    "font_family": "Inter",
    "size_px": 118.8,
    "color": "#FFFFFF",
    "effect": "static",
    "position": "custom",
    "alignment": "center",
    "x_frac": 0.5,
    "y_frac": 0.3,
}
RESTYLE = {
    "op": "patch_text",
    "selector": {"ids": ["kria-opening"]},
    "target_ids": ["kria-opening"],
    "expected_count": 1,
    "patch": {
        "font_family": "Anton",
        "size_px": 110.0,
        "animation_phases": {"entrance": "wordRelay", "exit": "fade", "loop": "none", "speed": 1},
    },
}
FONT_ONLY = {**RESTYLE, "patch": {"font_family": "Anton"}}
CAPTIONS_BIGGER = BriefUpdate(kind="style", scope="global", description="make the captions bigger")
# A timing ask stays on the editor path on this draft (it has no music, so an audio ask would be
# rebuilt by the planner instead).
SHORTER = BriefUpdate(
    kind="timing",
    scope="global",
    description="make the video shorter",
    facts={"editor_timing_only": True},
)


def _seed():  # noqa: ANN202
    user_id, thread_id, session_id = _seed_runtime_project()
    variant = copy.deepcopy(FIXTURE["variant"])
    variant["text_elements"] = [dict(OPENING)]
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        session = db.get(CreatorAgentSession, session_id)
        item = db.get(PlanItem, thread.active_plan_item_id)
        ready = _job(user_id, item.id, status="variants_ready", variants=[variant])
        db.add(ready)
        db.flush()
        item.current_job_id = ready.id
        session.target_job_id = ready.id
        session.target_variant_id = variant["variant_id"]
        session.target_generation_id = variant["render_generation_id"]
        session.manifest_hash = "a" * 64
        session.last_good = {
            "job_id": str(ready.id),
            "variant_id": variant["variant_id"],
            "render_generation_id": variant["render_generation_id"],
            "draft_id": None,
        }
        db.commit()
    return SimpleNamespace(user_id=user_id, thread_id=thread_id, item_id=item.id)


def _agents(monkeypatch, case, update: BriefUpdate | list[BriefUpdate], ops, unmet=()):  # noqa: ANN001, ANN202
    updates = update if isinstance(update, list) else [update]
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr("app.tasks.kria_runtime.nudge_kria_observer", lambda *args: None)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr(settings, "kria_creative_brief_enabled", True)
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
    monkeypatch.setattr(settings, "kria_clip_understanding_enabled", False)
    monkeypatch.setattr(settings, "clip_intents_enabled", False)
    monkeypatch.setattr(planner, "default_client", lambda: object())
    monkeypatch.setattr(
        planner,
        "resolve_item_creator_context",
        AsyncMock(return_value=(_MANIFEST.model_copy(update={"item_id": str(case.item_id)}), [])),
    )
    monkeypatch.setattr(planner, "creator_context", lambda *a: ("creator", "item"))
    monkeypatch.setattr(planner, "load_latest_brief", AsyncMock(return_value=None))
    monkeypatch.setattr(planner, "_copilot_clip_context", AsyncMock(return_value=None))
    monkeypatch.setattr(
        planner, "MainCreatorAgent", Mock(side_effect=AssertionError("an edit must not re-plan"))
    )

    async def extractor(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return SimpleNamespace(brief_updates=updates, request_scope="edit", clarification=None)

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)

    async def copilot(body, **_kwargs):  # noqa: ANN001, ANN202
        parsed = EditCopilotAgent(ModelClient()).parse(
            json.dumps(
                {
                    "intent": "edit",
                    "ops": ops,
                    "confidence": 0.9,
                    "reply": "Done." if ops else "I couldn't change that.",
                    "suggestions": [],
                    "needs_clarification": False,
                    "unmet_requests": list(unmet),
                }
            ),
            EditCopilotInput(
                utterance=body.message, prior_turns=[], variant_snapshot=body.snapshot
            ),
        )
        return SimpleNamespace(
            ops=parsed.ops,
            outcome=parsed.outcome or ("proposed" if parsed.ops else "unsupported"),
            reply=parsed.reply,
            intent="edit",
            rejection_reasons=parsed.rejection_reasons,
            unmet_requests=parsed.unmet_requests,
            reply_notes=None,
        )

    monkeypatch.setattr(planner, "run_copilot_turn", copilot)

    async def planned(_snapshot, message, **_kwargs):  # noqa: ANN001, ANN202
        async with session_factory() as db:
            return await planner.plan_live_turn(
                db,
                thread_id=case.thread_id,
                item_id=case.item_id,
                creator_id=case.user_id,
                user_message=message,
            )

    monkeypatch.setattr("app.tasks.kria_runtime._plan_with_live_agent", planned)


async def _submit(case, message: str, client_event_id: str, expected: int | None = None):  # noqa: ANN001, ANN202
    async with session_factory() as db:
        if expected is None:
            expected = (await db.get(CreationThread, case.thread_id)).revision
        accepted, _ = await submit_turn(
            db,
            thread_id=case.thread_id,
            creator_id=case.user_id,
            body=SubmitTurnBody(
                message=message,
                client_event_id=client_event_id,
                expected_thread_revision=expected,
            ),
        )
    return accepted


async def _run(case, message: str):  # noqa: ANN001, ANN202
    accepted = await _submit(case, message, str(uuid.uuid4()))
    return accepted, await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)


def _lines(thread_id, turn_id: str) -> list[CreationThreadEvent]:  # noqa: ANN001
    """The assistant lines the turn wrote (the chat shows each one)."""
    with sync_session() as db:
        rows = db.scalars(
            select(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == thread_id,
                CreationThreadEvent.role == "assistant",
            )
            .order_by(CreationThreadEvent.sequence)
        ).all()
    return [row for row in rows if (row.payload or {}).get("turn_id") == turn_id]


def _draft_count(thread_id) -> int:  # noqa: ANN001
    with sync_session() as db:
        return db.scalar(
            select(func.count())
            .select_from(CreatorEditDraft)
            .where(CreatorEditDraft.thread_id == thread_id)
        )


def _opening(head: CreatorEditDraft) -> dict:
    rows = head.snapshot_json["editor_payload"]["text_elements"]
    return next(row for row in rows if row["id"] == "kria-opening")


@pytest.mark.asyncio
async def test_an_applied_restyle_is_said_once_on_the_draft_the_preview_loads(monkeypatch):
    case = _seed()
    update = BriefUpdate(
        kind="style", scope="global", description="Turn the title into an intro style"
    )
    _agents(monkeypatch, case, update, [RESTYLE])
    message = "Turn the title into an intro style"
    client_event_id = str(uuid.uuid4())
    with sync_session() as db:
        sent_at_revision = db.get(CreationThread, case.thread_id).revision

    accepted = await _submit(case, message, client_event_id, sent_at_revision)
    result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)

    assert result["status"] == "completed", result
    head = _head(case.thread_id)
    assert head is not None
    assert _opening(head)["font_family"] == "Anton"  # the draft holds what the line names
    (line,) = _lines(case.thread_id, accepted.turn_id)
    assert line.event_type == "draft_applied"
    assert line.payload["draft_id"] == str(head.id)
    assert line.payload["draft_revision"] == head.draft_revision
    assert "Couldn't" not in line.content and "Nothing changed" not in line.content, line.content
    assert "Have a look: Turn the title into an intro style" in line.content, line.content
    assert "Font → Anton" in line.content, line.content
    assert line.payload["reply_lead"] == "Here’s what changed."
    assert "also_changed" not in line.payload
    (receipt,) = line.payload["requirement_receipts"]
    assert receipt["status"] != "not_possible", receipt

    # A redelivered worker run and the phone resending the same message (a delayed or failed
    # refresh) are the same request: no second draft, no second line.
    drafts = _draft_count(case.thread_id)
    await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    again = await _submit(case, message, client_event_id, sent_at_revision)
    assert again.turn_id == accepted.turn_id
    await asyncio.to_thread(run_kria_turn.run, again.turn_id)
    assert _draft_count(case.thread_id) == drafts
    assert _head(case.thread_id).id == head.id
    assert len(_lines(case.thread_id, accepted.turn_id)) == 1


@pytest.mark.asyncio
async def test_a_change_to_another_thing_still_reads_couldnt_over_its_draft(monkeypatch):
    case = _seed()
    _agents(monkeypatch, case, CAPTIONS_BIGGER, [FONT_ONLY])

    accepted, result = await _run(case, "make the captions bigger")

    assert result["status"] == "completed", result
    head = _head(case.thread_id)
    assert head is not None and _opening(head)["font_family"] == "Anton"
    (line,) = _lines(case.thread_id, accepted.turn_id)
    assert line.event_type == "draft_applied"
    assert line.payload["draft_revision"] == head.draft_revision
    assert "Couldn't: make the captions bigger" in line.content, line.content
    assert "Also changed: " in line.content, line.content
    # The draft changed, so the lead says so instead of "I couldn't do that."
    assert line.payload["reply_lead"] == "Here’s what changed and what I couldn’t do."
    (receipt,) = line.payload["requirement_receipts"]
    assert receipt["status"] == "not_possible", receipt


@pytest.mark.asyncio
async def test_a_declined_edit_writes_no_draft_and_names_what_did_not_change(monkeypatch):
    case = _seed()
    unmet = [{"request": "make the video shorter", "reason": "It is already as short as it gets."}]
    _agents(monkeypatch, case, SHORTER, [], unmet)

    accepted, result = await _run(case, "make the video shorter")

    assert result["status"] == "completed", result
    assert _draft_count(case.thread_id) == 0
    lines = _lines(case.thread_id, accepted.turn_id)
    (line,) = lines
    assert line.event_type != "draft_applied", line.event_type
    assert "already as short as it gets" in line.content, line.content
    # The row under the line names the ask that did not change, with the copilot's reason.
    (receipt,) = line.payload["requirement_receipts"]
    assert receipt["status"] == "not_possible", receipt
    assert "already as short as it gets" in receipt["reason"], receipt


@pytest.mark.asyncio
async def test_a_mixed_turn_names_each_outcome_and_a_retry_applies_nothing_twice(monkeypatch):
    # Tadic's #2736 ask: one message, two asks. The title restyle applies; the copilot declines
    # the other ask. Each line names its own ask and outcome, and a retry applies nothing twice.
    case = _seed()
    restyle = BriefUpdate(
        kind="style", scope="global", description="Turn the title into an intro style"
    )
    unmet = [{"request": "make the captions bigger", "reason": "This edit has no captions."}]
    _agents(monkeypatch, case, [restyle, CAPTIONS_BIGGER], [RESTYLE], unmet)
    message = "Turn the title into an intro style and make the captions bigger"
    client_event_id = str(uuid.uuid4())
    with sync_session() as db:
        sent_at_revision = db.get(CreationThread, case.thread_id).revision

    accepted = await _submit(case, message, client_event_id, sent_at_revision)
    result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)

    assert result["status"] == "completed", result
    head = _head(case.thread_id)
    assert head is not None
    assert _opening(head)["font_family"] == "Anton"  # the applied ask is in the draft
    (line,) = _lines(case.thread_id, accepted.turn_id)
    assert line.event_type == "draft_applied"
    assert line.payload["draft_id"] == str(head.id)
    assert line.payload["draft_revision"] == head.draft_revision
    rows = [row for row in line.content.splitlines() if row.startswith("- ")]
    assert len(rows) == 2, line.content
    restyled, captions = rows
    assert restyled.startswith("- Have a look: Turn the title into an intro style"), line.content
    assert "Font → Anton" in restyled, line.content
    assert "Couldn't" not in restyled and "captions" not in restyled, line.content
    assert captions.startswith("- Couldn't: make the captions bigger"), line.content
    assert "no captions" in captions, line.content
    assert "Anton" not in captions and "Have a look" not in captions, line.content
    assert "Also changed" not in line.content, line.content
    assert line.payload["reply_lead"] == "Here’s what changed and what I couldn’t do."
    # One row per ask, in the order asked, each with its own outcome and reason.
    receipts = line.payload["requirement_receipts"]
    applied, declined = receipts
    assert applied["requirement_id"] != declined["requirement_id"], receipts
    assert applied["status"] == "partial", receipts
    assert "Font → Anton" in applied["reason"], receipts
    assert declined["status"] == "not_possible", receipts
    assert declined["reason"] == "This edit has no captions.", receipts

    # Retry: a redelivered worker run, then the phone resending the same message (same
    # client_event_id, as its Retry does after a failed send or refresh). Same request: the
    # restyle is not applied again, no new draft or revision, one line, same receipts.
    drafts = _draft_count(case.thread_id)
    await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    again = await _submit(case, message, client_event_id, sent_at_revision)
    assert again.turn_id == accepted.turn_id
    await asyncio.to_thread(run_kria_turn.run, again.turn_id)
    assert _draft_count(case.thread_id) == drafts
    after = _head(case.thread_id)
    assert (after.id, after.draft_revision) == (head.id, head.draft_revision)
    assert _opening(after) == _opening(head)
    (same,) = _lines(case.thread_id, accepted.turn_id)
    assert same.id == line.id and same.content == line.content
    assert same.payload["requirement_receipts"] == receipts
