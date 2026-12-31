"""Provider replay for a creator who has never used the prototype."""

import json
import uuid

import pytest
from pydantic import ValidationError

from app.kria.api_schemas import SubmitTurnBody
from app.kria.recap_chat import RecapInstructions, checked_plan
from app.kria.runtime import request_digest

pytestmark = pytest.mark.journey("kri-1952-year-recap")

BASE = dict(message="Add Kyoto.", client_event_id="r1", expected_thread_revision=1)
REF = dict(year=2024, draft=str(uuid.uuid4()), revision=1777777777777)


def clause(text, target="", action="add", month=0, place="", kind="event"):
    return dict(quote=text, target=target, action=action, month=month, place=place, kind=kind)


def test_scope_is_frozen_and_cannot_mix_or_upload_private_fields():
    old = SubmitTurnBody(**BASE)
    tagged = SubmitTurnBody(**BASE, recap=REF)
    assert request_digest(old) != request_digest(tagged)
    assert request_digest(tagged) != request_digest(
        SubmitTurnBody(**BASE, recap={**REF, "revision": 1})
    )
    for bad in [
        dict(recap={**REF, "photos": ["secret"]}),
        dict(recap={"year": 2021, "draft": REF["draft"]}),
        dict(recap=REF, scope=["intro"]),
    ]:
        with pytest.raises(ValidationError):
            SubmitTurnBody(**BASE, **bad)


@pytest.mark.parametrize(
    "clauses",
    [
        [
            clause("More from Kyoto in May,", "Kyoto", month=5, place="Kyoto", kind="place"),
            clause("drop Porto.", "Porto", "remove"),
            clause("Put the video between photos.", action="middle"),
        ],
        [
            clause(
                "Haziran ayında Ankara gezisini ekle.",
                "Ankara",
                month=6,
                place="Ankara",
                kind="place",
            ),
            clause("Bursa bölümünü kaldır.", "Bursa", "remove"),
        ],
        [clause("Mehr vom Konzert.", "Konzert"), clause("Entferne Hamburg.", "Hamburg", "remove")],
    ],
)
def test_plan_replays_literal_scopes(clauses):
    message = " ".join(c["quote"] for c in clauses)
    result = checked_plan(message, REF, RecapInstructions(steps=clauses))
    assert result["context"] == REF
    assert [v["target"] for v in result["changes"]] == [c["target"] for c in clauses if c["target"]]
    assert result["middle"] == (len(clauses) == 3)
    assert "quote" not in json.dumps(result)


@pytest.mark.parametrize(
    "steps",
    [
        [clause("Add Lima.", "Lima")],
        [clause("Add Lima. Remove the concert.", "Tokyo")],
        [clause("Add Lima. Remove the concert.", "Lima", place="Tokyo")],
        [clause("Add Lima.", "Lima"), clause("Remove the concert.", action="unsupported")],
        [],
        [clause("Add Lima. Remove the concert.", action="create")],
    ],
)
def test_no_partial_or_invented_targets(steps):
    with pytest.raises(ValueError):
        checked_plan("Add Lima. Remove the concert.", REF, RecapInstructions(steps=steps))


def test_new_year_only():
    ctx = {"year": 2023}
    assert (
        checked_plan(
            "Mein Jahresrückblick",
            ctx,
            RecapInstructions(steps=[clause("Mein Jahresrückblick", action="create")]),
        )["context"]
        == ctx
    )
    with pytest.raises(ValueError):
        checked_plan("Add Lima.", ctx, RecapInstructions(steps=[clause("Add Lima.", "Lima")]))


@pytest.mark.asyncio
async def test_local_cut_uses_edit_copilot_and_real_compiler(monkeypatch):
    from app.kria import planner, recap_chat
    from app.routes import _copilot

    timeline = dict(
        clips=[dict(start=0, length=3, offset=0, source=5, kind="video")],
        titles=[dict(text="July", start=0, end=2, size=64)],
    )
    for invalid in [dict(path="private"), dict(location="private"), dict(media_id="secret")]:
        with pytest.raises(ValidationError):
            SubmitTurnBody(**BASE, recap={**REF, "timeline": {**timeline, **invalid}})
    body = SubmitTurnBody(**BASE, recap={**REF, "timeline": timeline})
    context = body.recap.model_dump(mode="json", exclude_none=True)
    calls = []
    clock = []

    async def edit(request, **kw):
        calls.append(request)
        clock.append((kw.get("timeout_override_s"), kw.get("deadline_monotonic")))
        assert kw["job_id"] is None
        assert request.snapshot["text_bars"][0]["text"] == "July"
        assert request.snapshot["slots"][0]["duration_s"] == 3
        ops = [
            {"op": "edit_text", "bar_index": 0, "text": "Summer"},
            {"op": "set_clip_duration", "slot_index": 0, "duration_s": 2},
        ]
        assert kw["compile_check"](ops)[0] == ops
        return _copilot.CopilotTurnResponse(intent="edit", ops=ops, confidence=1, reply="OK")

    monkeypatch.setattr(recap_chat.settings, "kria_recap_chat_enabled", True)
    monkeypatch.setattr(_copilot, "run_copilot_turn", edit)
    # A full-year timeline can take longer than the stateless HTTP timeout.
    # Keep the same deadline and finalization time as ordinary durable chat.
    token = planner.turn_deadline.set(200.0)
    try:
        result = await recap_chat.plan_recap(
            dict(recap=context, thread_id=str(uuid.uuid4()), creator_id=1),
            "Change July to Summer and shorten the first clip to two seconds.",
            turn_id=str(uuid.uuid4()),
        )
    finally:
        planner.turn_deadline.reset(token)
    assert len(calls) == 1
    assert clock == [(120.0, 180.0)]
    plan = result.plan.recap_plan
    assert plan["context"] == REF
    assert plan["edit"]["titles"][0]["text"] == "Summer"
    assert plan["edit"]["clips"][0]["duration_s"] == 2
    assert "source_gcs_path" not in json.dumps(plan)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", ["transition", "scene", "clarify"])
async def test_combined_recap_request_is_all_or_nothing(monkeypatch, extra):
    from app.kria import recap_chat
    from app.routes import _copilot

    timeline = dict(
        clips=[dict(start=i * 3, length=3, offset=0, kind="image") for i in range(2)],
        titles=[dict(text="Spring", start=0, end=1.5, size=64)],
    )
    question = "Which title should I change?"
    ops = [{"op": "edit_text", "bar_index": 0, "text": "May"}]
    if extra == "transition":
        ops.append(
            dict(op="set_transition", boundary_index=0, transition="crossfade", duration_s=0.2)
        )

    async def edit(request, **kw):
        return _copilot.CopilotTurnResponse(
            intent="edit",
            ops=[] if extra == "clarify" else ops,
            confidence=1,
            needs_clarification=extra == "clarify",
            reply=question if extra == "clarify" else "OK",
            scene_actions=[{"op": "request_scenes"}] if extra == "scene" else [],
        )

    monkeypatch.setattr(recap_chat.settings, "kria_recap_chat_enabled", True)
    monkeypatch.setattr(_copilot, "run_copilot_turn", edit)
    result = await recap_chat.plan_recap(
        dict(recap={**REF, "timeline": timeline}, thread_id=str(uuid.uuid4()), creator_id=1),
        "Rename the first title to May and crossfade into the second clip.",
        turn_id=str(uuid.uuid4()),
    )
    plan = result.plan
    if extra == "transition":
        assert plan.recap_plan["edit"]["titles"][0]["text"] == "May"
        clip = plan.recap_plan["edit"]["clips"][0]
        assert (clip["transition_after"], clip["transition_duration_s"]) == ("crossfade", 0.2)
    else:
        assert plan.recap_plan is None
        if extra == "clarify":
            assert plan.response == question
