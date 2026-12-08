"""Versioned, provider-free admission and execution of immutable AI inputs."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path


class PreparedInput(BaseException):
    # Deliberately bypass legacy exception/fallback/thought-failure handlers.
    def __init__(self, snapshot):
        self.snapshot = snapshot


class PrepareAIExecution:
    def __init__(self, request_id):
        self.request_id = request_id

    async def run(self, snapshot, operation):
        raise PreparedInput(snapshot)


def prepared_context(ctx):
    if ctx is None:
        return {}
    return {
        name: getattr(ctx, name)
        for name in (
            "creator_id",
            "request_id",
            "request_id_authoritative",
            "usage_purpose",
            "test_run_id",
            "release_canary_id",
            "timeout_override_s",
        )
    }


@lru_cache(maxsize=1)
def executor_code_digest():
    """Conservative compatibility pin; changed parser/compiler/schema code rejects pending work.

    Files are immutable within a deployed process. No private state or credentials enter the pin.
    """
    root = Path(__file__).resolve().parents[1]
    paths = set()
    for directory in ("agents", "kria", "schemas"):
        paths.update((root / directory).rglob("*.py"))
    paths.update((root / "services").glob("slide_post_*.py"))
    paths.add(root / "routes" / "_copilot.py")
    paths.add(root / "services" / "researched_text.py")
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def canonical_agent_input(snapshot):
    """The captured agent input with every object's keys sorted; lists keep their order.

    Prepared input lives in JSONB, which returns object keys in PostgreSQL's order rather
    than the order they were written in, and some prompt lines dump settings in key order.
    Pinning and running from this one form keeps the prompt a function of the content.
    """
    return json.loads(json.dumps(snapshot["agent_input"], sort_keys=True))


def executor_manifest(kind, snapshot):
    from app.agents.edit_copilot import EditCopilotInput
    from app.agents.slide_post_composer import SlidePostComposerInput
    from app.config import settings
    from app.schemas.slide_post import SlidePostDraft
    from app.services.slide_post_agents import chat_agent, composer_agent

    input_type = EditCopilotInput if kind == "chat_edit" else SlidePostComposerInput
    value = input_type.model_validate(canonical_agent_input(snapshot))
    agent = (
        chat_agent(None, SlidePostDraft.model_validate(snapshot["baseline"]))
        if kind == "chat_edit"
        else composer_agent(None, value)
    )
    tools = agent.tool_request(value)
    # Rendered bytes include the actual prompt/skill fragments, not merely their version labels.
    return {
        "executor_version": 1,
        "code_digest": executor_code_digest(),
        "prompt_digest": hashlib.sha256(agent.render_prompt(value).encode()).hexdigest(),
        "tools_digest": hashlib.sha256(tools.accounting_text().encode()).hexdigest()
        if tools
        else None,
        "spec": json.loads(json.dumps(asdict(agent.spec), default=str)),
        "flags": {
            "custom_effects_enabled": settings.custom_effects_enabled,
            "copilot_direction_follows_request_enabled": (
                settings.copilot_direction_follows_request_enabled
            ),
        },
    }


def envelope(kind, snapshot=None, result=None):
    if result is not None:
        return {"version": 1, "result": result, "code_digest": executor_code_digest()}
    return {"version": 1, "snapshot": snapshot, "manifest": executor_manifest(kind, snapshot)}


def supported(kind, value):
    try:
        if value.get("version") != 1:
            return False
        if "result" in value:
            return value["code_digest"] == executor_code_digest()
        return value["manifest"] == executor_manifest(kind, value["snapshot"])
    except (KeyError, TypeError, ValueError):
        return False


def failed_chat_result(version, *, retryable):
    from app.services.slide_post_chat_edit import SlidePostChatEditResponse

    reply = (
        "Kria couldn't complete the edit. Your slides are safe. Try again."
        if retryable
        else "Kria couldn't use this instruction. Your slides are safe. Try rephrasing it."
    )
    result = SlidePostChatEditResponse(outcome="failed", reply=reply, base_version=version)
    return {**result.model_dump(mode="json"), "retryable": retryable}


def _confirmed_failure(exc: Exception) -> bool | None:
    """True permits explicit retry, False means final, None keeps the claim unresolved."""
    from app.agents._runtime import (
        AiBudgetExceededError,
        AiCostControlPolicyError,
        ProviderOutcomeUnknownError,
        ProviderQuotaExceededError,
        ProviderRequestRejectedError,
        RefusalError,
        TerminalOutputTruncatedError,
        TerminalSchemaError,
        TransientError,
    )

    if isinstance(exc, ProviderOutcomeUnknownError):
        return None
    if isinstance(exc.__cause__, TransientError) or isinstance(
        exc, (TerminalOutputTruncatedError, TerminalSchemaError)
    ):
        return True
    final = (
        ProviderQuotaExceededError,
        AiBudgetExceededError,
        AiCostControlPolicyError,
        ProviderRequestRejectedError,
        RefusalError,
    )
    if isinstance(exc, final) or isinstance(exc.__cause__, final):
        return False
    return None


async def execute_prepared(kind, value):
    from app.agents._model_client import default_client
    from app.agents._runtime import RunContext, TerminalError
    from app.schemas.slide_post import SlidePostDraft

    if "result" in value:
        return value["result"]
    snapshot = value["snapshot"]
    ctx = RunContext(**snapshot["context"])
    if kind == "chat_edit":
        from app.agents.edit_copilot import EditCopilotInput
        from app.kria.brief_binding import BriefBinding
        from app.services.slide_post_chat_edit import execute_chat_turn, finish_prepared_chat

        # The same canonical input the manifest pinned, so the pin names the prompt that runs.
        draft = SlidePostDraft.model_validate(snapshot["baseline"])
        try:
            output = await asyncio.to_thread(
                execute_chat_turn,
                EditCopilotInput.model_validate(canonical_agent_input(snapshot)),
                draft,
                ctx,
                recoverable=True,
            )
        except TerminalError as exc:
            retryable = _confirmed_failure(exc)
            if retryable is None:
                raise
            return failed_chat_result(snapshot["server_version"], retryable=retryable)
        binding = (
            BriefBinding.model_validate(snapshot["binding"]) if snapshot.get("binding") else None
        )
        return finish_prepared_chat(
            draft,
            binding,
            snapshot["server_version"],
            output,
        ).model_dump(mode="json")
    from app.agents.slide_post_composer import SlidePostComposerInput
    from app.services.slide_post_compose import (
        SlidePostProposalResult,
        composer_agent,
        finish_prepared_composition,
    )

    agent_input = SlidePostComposerInput.model_validate(canonical_agent_input(snapshot))
    fallback = SlidePostDraft.model_validate(snapshot["fallback"])
    try:
        output = await asyncio.to_thread(
            composer_agent(default_client(), agent_input).run,
            agent_input,
            ctx=ctx,
        )
    except TerminalError as exc:
        if _confirmed_failure(exc) is None:
            raise
        result = SlidePostProposalResult(fallback, fallback_used=True)
    else:
        result = finish_prepared_composition(fallback, output)
    return {
        "draft": result.draft.model_dump(mode="json"),
        "base_version": snapshot["previous_version"],
        "fallback_used": result.fallback_used,
        "summary": "Kria could not complete a composition, so this keeps the selected asset order."
        if result.fallback_used
        else "Kria proposed an order, cover, and caption. Review before saving.",
    }
