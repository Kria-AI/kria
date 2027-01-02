"""Research before approval: show the sourced wording, then pin it to the approval (KRI-881).

T06 ("The Historical Journey ... Include sources for the historical facts") reached the
approval card with nothing about research on it. The search ran only after approval, in
the render's text lane (`creation_text_composition` -> `run_researched_revision`), so the
creator approved wording they had never seen and a research failure arrived as a failed
render.

Now, for a draft that renders through the unified phone montage and whose brief carries a
typed research requirement (a ``text`` requirement with ``facts.research = {topic,
request_quote}``):

1. The planning step builds the worker's own montage plan for the draft
   (`phone_montage_preflight.preflight_montage_plan`), the model view the render's text
   lane reads (`creation_text_composition.creation_model_snapshot`), and runs the existing
   research step on it unchanged (`researched_text.run_researched_revision`: grounded
   search, footage-bound copy, claim review).
2. ``ready``: the reply lists every sourced explanation, its clip window and its sources
   before the approval card, and the result rides the approved brief binding (its digest
   covers it). The render replays it (`researched_text.pinned_research_operations`) with no
   new search and no rewrite.
3. ``failed`` (no cited source, review rejected, an explicit ask left unmet): the
   requirement gets a checked ``not_possible`` receipt with the precise reason, so the
   existing KRI-775 hold-back asks "a different approach, or this simpler version?" and no
   approval card goes out.

Sourced text is on-screen text only: ``add_text`` rows with ``research`` provenance, never
caption cues, narration or recorded speech.

Budget: research runs outside every lock, under the turn's lease heartbeat. With enough
of the turn left it runs inline; otherwise it runs in its own task
(`tasks.prepare_kria_research`) and the turn re-runs (KRI-709 continuation). The deferring
run anchors its drafted strategy to the turn, so the re-run drafts exactly what is being
researched (a re-plan's wording never matches) and waits for the task instead of paying
for the same research twice. Results are cached by everything they were researched for
(the ask, the full creator request, the live requirements, the reply language, the draft,
its media, the ready Visuals and the slot windows the clip analysis planned). Only finished
results are cached, first one wins: a timeout is never cached, so the next run researches
again. A turn runs research at most twice, each under a deadline, and sends it to the
background at most once; after that, or on the turn's last run, the draft goes ahead without
the sourced text and says why (prod thread b165db1a ran it 3 times in 8 minutes and held
every draft).

Kill switch: ``KRIA_RESEARCH_PREVIEW_ENABLED=false`` + restart (api + worker). Off, nothing
here runs and the render researches after approval exactly as before.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

import structlog

from app.config import settings
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.reply_language import say
from app.kria.request_budget import request_text
from app.schemas.research import (
    MAX_DROPPED_LINES,
    DroppedLine,
    PreparedResearch,
    ResearchFailure,
)
from app.services.researched_text import ResearchRequest, approval_text_designs

log = structlog.get_logger()

RESEARCH_FACT = "research"
# Inline research needs room for search (55 s) + copy (60 s) + review (45 s) at their
# provider timeouts, less what they usually take; below this the task runs it instead.
INLINE_MIN_S = 100.0
# Kept for the draft commit after research returns.
_COMPLETION_RESERVE_S = 20.0
_CACHE_TTL_S = 3600
# v4: failed results carry a typed failure; a v3 one may hold the false "no usable cited facts".
_CACHE_PREFIX = "kria:research-preview:v4:"
# The background task's own hard limit plus slack: an in-flight marker never outlives it.
_INFLIGHT_TTL_S = 210
# A continued turn runs within minutes of the run that deferred it.
_ANCHOR_TTL_S = 1800
_WAIT_POLL_S = 2.0
# The background task's own deadline, under its 170 s soft limit: a call it cannot finish ends
# as a timeout instead of being killed mid-call by Celery.
_TASK_BUDGET_S = 150.0
# Research executions one turn starts: inline, then one background retry.
_MAX_EXECUTIONS = 2
_ATTEMPTS_TTL_S = 3600
# Less than this left of the deadline when a call failed: it failed for lack of time.
_OUT_OF_TIME_S = 5.0


class ResearchNotFinished(Exception):
    """Research could not finish in this turn's budget (timeout, provider outcome unknown)."""

    def __init__(self, message: str, failure: ResearchFailure = ResearchFailure.TIMED_OUT) -> None:
        super().__init__(message)
        self.failure = failure


def research_requirement(
    brief: CreativeBrief | None,
) -> tuple[BriefRequirement, ResearchRequest] | None:
    """The brief's live typed research requirement, validated, or ``None``.

    Only the typed fact counts, never words in a description. A topic that carries a URL
    or a private path fails ``ResearchRequest`` and is dropped (logged).
    """
    if brief is None:
        return None
    for req in brief.live():
        raw = req.facts.get(RESEARCH_FACT) if req.kind == "text" else None
        if not isinstance(raw, Mapping):
            continue
        try:
            return req, ResearchRequest(
                topic=str(raw.get("topic") or ""), request_quote=str(raw.get("request_quote") or "")
            )
        except ValueError:
            log.info("kria_research_requirement_dropped", requirement_id=req.id)
    return None


def _requirement_terms(brief: CreativeBrief | None) -> list[dict[str, Any]]:
    """The live requirements' content (the research copy writer reads every one)."""
    if brief is None:
        return []
    return [
        req.model_dump(mode="json", include={"kind", "scope", "literal", "description", "facts"})
        for req in brief.live()
    ]


def basis_digest(
    request: ResearchRequest,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any],
    *,
    creator_request: str,
    brief: CreativeBrief | None,
    language: str | None,
    analysis: Mapping[str, Any] | None = None,
    asked_on: str | None = None,
) -> str:
    """What a prepared result was researched for.

    The ask, the full creator request (the copy writer's instruction), every live
    requirement (a later "keep it under 6 words" changes the wording), the reply language,
    the draft, its media, and ``analysis`` (`analysis_basis`): the ready Visuals the plan
    places and the slot windows the clip analysis planned, which change without the draft
    or its media changing. ``asked_on`` is the day the creator asked (the search reads "last
    week" from it). Anything else changing means researching again.
    """
    from app.kria.brief_binding import media_identity  # noqa: PLC0415

    payload = {
        "request": request.model_dump(mode="json"),
        "creator_request": creator_request,
        "requirements": _requirement_terms(brief),
        "language": language,
        "strategy": dict(strategy or {}),
        "media": media_identity(dict(media_snapshot)),
        "length_plan": dict(media_snapshot).get("length_plan"),
        "analysis": dict(analysis) if analysis is not None else None,
    }
    if approval_text_designs():
        # KRI-1580: research for a design is written in another shape, so a flip re-researches.
        payload["informative_text_designs"] = True
    if asked_on:
        payload["asked_on"] = asked_on
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def _visual_identity(visual: Any) -> str:
    """One ready Visual as the plan reads it (id, generation, length, analysis, context)."""
    if dataclasses.is_dataclass(visual) and not isinstance(visual, type):
        raw: Any = dataclasses.asdict(visual)
    else:
        raw = getattr(visual, "__dict__", visual)
    return hashlib.sha256(
        json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def analysis_basis(
    *,
    creator_id: object,
    edit_format: object,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any],
    visuals: Any,
    client_protocol: int | None = None,
    creator_request: str = "",
) -> dict[str, Any]:
    """The research inputs the request and the draft do not name.

    The ready Visuals the plan places and the slot windows the worker's own montage plan
    (`phone_montage_preflight.preflight_montage_plan`) cuts from the clip analysis: the
    windows research binds each explanation to. A Visual added or re-analysed, or clip
    analysis that moves a window, changes this, so a cached result researched for the
    old windows is never pinned (the render would refuse it after approval). ``slots`` is
    ``None`` when the draft does not render through the unified phone montage.
    ``part_topics`` (KRI-1857, only when a story part can be searched on its own) is what each
    part would be searched for (``researched_text.part_search_query``, KRI-1859): what its
    footage shows, its city and month, and her words for it when ``creator_request`` has them.
    """
    from app.pipeline.guided_story import compile_proposal_execution_plan  # noqa: PLC0415
    from app.pipeline.phone_guided_plan import UnsupportedPhonePlan  # noqa: PLC0415
    from app.services.creation_text_composition import _lanes  # noqa: PLC0415
    from app.services.phone_montage_preflight import (  # noqa: PLC0415
        MontagePreflightSkip,
        preflight_montage_plan,
    )

    rows = list(visuals() if callable(visuals) else visuals or [])
    try:
        planned = preflight_montage_plan(
            creator_id=creator_id,
            edit_format=edit_format,
            brief=brief,
            strategy=strategy,
            media_snapshot=media_snapshot,
            visuals=rows,
            client_protocol=client_protocol,
        )
    except UnsupportedPhonePlan:
        planned = None
    slots = None
    part_topics: list[str | None] = []
    if planned is not None and planned is not MontagePreflightSkip.OTHER_WRITER:
        snapshot = planned[0].snapshot
        execution = compile_proposal_execution_plan(snapshot)
        _texts, slots = _lanes(execution)
        part_topics = _part_topics(planned[0], execution, creator_request)
        if len(slots) == 1:
            from app.services.creation_text_composition import _footage_context

            # One upload can have several different caption windows without a cut moving.
            context = _footage_context(snapshot, slots)[0]["analysis_only_not_copy"]
            if context.get("overlapping_moments"):
                slots[0]["moment_digest"] = hashlib.sha256(
                    json.dumps(context["overlapping_moments"], sort_keys=True).encode()
                ).hexdigest()
    basis: dict[str, Any] = {"visuals": [_visual_identity(row) for row in rows], "slots": slots}
    if part_topics:
        basis["part_topics"] = part_topics
    return basis


def _part_topics(plan: Any, execution: Any, creator_request: str) -> list[str | None]:
    """What each of ``plan``'s parts would be searched for, read as ``prepare`` reads them."""
    from app.services.creation_text_composition import (  # noqa: PLC0415
        _lanes,
        creation_model_snapshot,
        snapshot_copy_constraints,
    )
    from app.services.researched_text import part_search_queries  # noqa: PLC0415

    parts = getattr(plan, "text_parts", ())
    if len(parts) < 2 or not settings.story_part_research_enabled:
        return []
    texts, slots = _lanes(execution)
    model_snapshot = creation_model_snapshot(
        plan.snapshot,
        texts=texts,
        slots=slots,
        constraints=snapshot_copy_constraints(plan.snapshot, execution),
        text_requirements=None,
    )
    return part_search_queries(model_snapshot, parts, creator_request)


@dataclass(frozen=True)
class ResearchInputs:
    """Everything one research preview reads, serializable for the background task."""

    creator_id: str
    thread_id: str
    item_id: str
    edit_format: str | None
    brief: CreativeBrief
    strategy: dict
    media_snapshot: dict
    creator_request: str
    language: str | None = None
    # KRI-898: the app build that sent the message (the plan holds a freeze only for it).
    client_protocol: int | None = None
    # `analysis_basis` for the Visuals this research reads; part of the basis.
    analysis: dict | None = None
    # The UTC day of the creator message this turn answers (ISO): the day "last week" is read
    # from. A persisted timestamp, not the clock, so every recomputed basis agrees.
    asked_on: str | None = None
    # KRI-1860: ``creator_request`` as the messages it joins, each with the UTC day (ISO) it was
    # sent, so each message's time words are read on its own day. None (a payload queued before
    # them) reads the whole request on ``asked_on``. Not part of the basis: persisted messages
    # never change their day, so the request and ``asked_on`` already fix them.
    dated_messages: tuple[tuple[str, str], ...] | None = None

    def __post_init__(self) -> None:
        if (
            self.dated_messages is not None
            and request_text(self.dated_messages) != self.creator_request
        ):
            raise ValueError("Message days must be for the messages of the creator request")

    @property
    def message_days(self) -> tuple[tuple[str, date], ...] | None:
        """``dated_messages`` with their days as dates, for the search (`dated`)."""
        if self.dated_messages is None:
            return None
        return tuple((text, date.fromisoformat(day)) for text, day in self.dated_messages)

    @property
    def found(self) -> tuple[BriefRequirement, ResearchRequest]:
        found = research_requirement(self.brief)
        if found is None:
            raise ValueError("The brief has no research requirement")
        return found

    @property
    def basis(self) -> str:
        return basis_digest(
            self.found[1],
            self.strategy,
            self.media_snapshot,
            creator_request=self.creator_request,
            brief=self.brief,
            language=self.language,
            analysis=self.analysis,
            asked_on=self.asked_on,
        )

    def with_visuals(self, visuals: Any) -> ResearchInputs:
        """These inputs with ``analysis`` read from ``visuals`` (the ones research reads)."""
        return replace(
            self,
            analysis=analysis_basis(
                creator_id=self.creator_id,
                edit_format=self.edit_format,
                brief=self.brief,
                strategy=self.strategy,
                media_snapshot=self.media_snapshot,
                visuals=visuals,
                client_protocol=self.client_protocol,
                creator_request=self.creator_request,
            ),
        )

    @property
    def terms(self) -> dict[str, Any]:
        """The basis inputs the draft turn cannot re-derive from what it persists."""
        return {
            "creator_request": self.creator_request,
            "language": self.language,
            "asked_on": self.asked_on,
        }

    def payload(self) -> dict[str, Any]:
        dated = (
            {"dated_messages": [list(row) for row in self.dated_messages]}
            if self.dated_messages is not None
            else {}
        )
        return {
            "creator_id": self.creator_id,
            "thread_id": self.thread_id,
            "item_id": self.item_id,
            "edit_format": self.edit_format,
            "brief": self.brief.model_dump(mode="json"),
            "strategy": self.strategy,
            "media_snapshot": self.media_snapshot,
            "creator_request": self.creator_request,
            "language": self.language,
            "client_protocol": self.client_protocol,
            "analysis": self.analysis,
            "asked_on": self.asked_on,
        } | dated

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> ResearchInputs:
        dated = raw.get("dated_messages")
        return cls(
            creator_id=str(raw["creator_id"]),
            thread_id=str(raw["thread_id"]),
            item_id=str(raw["item_id"]),
            edit_format=raw.get("edit_format"),
            brief=CreativeBrief.model_validate(raw["brief"]),
            strategy=dict(raw.get("strategy") or {}),
            media_snapshot=dict(raw.get("media_snapshot") or {}),
            creator_request=str(raw.get("creator_request") or ""),
            language=raw.get("language"),
            client_protocol=raw.get("client_protocol"),
            analysis=raw.get("analysis"),
            asked_on=raw.get("asked_on"),
            dated_messages=(
                tuple((str(text), str(day)) for text, day in dated) if dated is not None else None
            ),
        )


def _failed(
    request: ResearchRequest,
    requirement_id: str,
    basis: str,
    reason: str,
    failure: ResearchFailure,
) -> PreparedResearch:
    return PreparedResearch(
        status="failed",
        requirement_id=requirement_id,
        topic=request.topic,
        request_quote=request.request_quote,
        basis_digest=basis,
        reason=reason.strip()[:500] or "The sources could not be checked.",
        failure=failure,
    )


def failure_of(exc: BaseException, ctx: Any = None) -> ResearchFailure:
    """Why research that raised ``exc`` failed, by the rules a prepared result is filed with.

    The editor chat's research (KRI-1847) answers from this, so one classification serves both
    paths. ``ctx`` (its ``deadline_monotonic``) tells a call that ran out of time from a failing
    service."""
    from app.agents._runtime import AgentError  # noqa: PLC0415
    from app.services.researched_text import ResearchUnavailable  # noqa: PLC0415

    if isinstance(exc, ResearchUnavailable):
        return _unavailable_failure(exc)
    if isinstance(exc, AgentError):
        return _agent_failure(exc) or _not_finished(exc, ctx).failure
    return ResearchFailure.SERVICE_ERROR


def _unavailable_failure(exc: BaseException) -> ResearchFailure:
    """The failure a ``ResearchUnavailable`` (or one an agent error wraps) names."""
    from app.services.researched_text import (  # noqa: PLC0415
        NoClipMatch,
        NoPause,
        NoRoom,
        NoUsableSources,
        ReviewRejected,
        UnsourcedNumber,
    )

    if isinstance(exc, NoPause):
        return ResearchFailure.NO_PAUSE
    if isinstance(exc, NoRoom):
        return ResearchFailure.NO_ROOM
    if isinstance(exc, NoClipMatch):
        return ResearchFailure.NO_MATCH
    if isinstance(exc, NoUsableSources):
        return ResearchFailure.NO_SOURCES
    if isinstance(exc, ReviewRejected):
        return ResearchFailure.REVIEW_REJECTED
    if isinstance(exc, UnsourcedNumber):
        return ResearchFailure.UNSOURCED_NUMBER
    return ResearchFailure.CHECK_FAILED


def _agent_failure(exc: BaseException) -> ResearchFailure | None:
    """A final failure behind an agent error, or None when retrying may still finish.

    A malformed answer is the search's or the writer's, never "no usable cited facts" when the
    search answered (prod b165db1a 05:31:18: 9 facts, then a writer quote under 4 characters).
    """
    from app.services.researched_text import (  # noqa: PLC0415
        GroundedResearchAgent,
        ResearchUnavailable,
    )

    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ResearchUnavailable):
            return _unavailable_failure(seen)
        seen = seen.__cause__
    if _schema_failure(exc) is None:
        return None
    if str(exc).startswith(GroundedResearchAgent.spec.name):
        return ResearchFailure.SEARCH_FAILED
    return ResearchFailure.WRITER_FAILED


def _not_finished(exc: BaseException, ctx: Any) -> ResearchNotFinished:
    """A call that did not answer in time (a timeout, an unknown outcome, the deadline spent),
    or a service failure (refused, or failing on every retry while time was left)."""
    from app.agents._runtime import ProviderOutcomeUnknownError  # noqa: PLC0415

    deadline = getattr(ctx, "deadline_monotonic", None)
    out_of_time = deadline is not None and deadline - time.monotonic() < _OUT_OF_TIME_S
    seen: BaseException | None = exc
    while seen is not None and not out_of_time:
        out_of_time = isinstance(seen, ProviderOutcomeUnknownError)
        seen = seen.__cause__
    failure = ResearchFailure.TIMED_OUT if out_of_time else ResearchFailure.SERVICE_ERROR
    return ResearchNotFinished(str(exc), failure)


def _schema_failure(exc: BaseException) -> BaseException | None:
    """The malformed-answer failure behind ``exc``, else None.

    A truncated answer is not one: the model spent its output budget, which says nothing
    about the sources, so it is transient (never filed, or cached, as a source limit)."""
    from app.agents._runtime import SchemaError, _OutputTruncatedError  # noqa: PLC0415

    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, _OutputTruncatedError):
            return None
        if isinstance(seen, SchemaError):
            return seen
        seen = seen.__cause__
    return None


def _handled_elsewhere(brief: CreativeBrief | None) -> tuple[str, ...]:
    """The live asks another step applies to the researched text (not research itself)."""
    from app.kria.animation_ask import animation_targets, requested_text_position  # noqa: PLC0415

    live = brief.live() if brief is not None else []
    handled = []
    if animation_targets(live):
        handled.append("animation")
    if requested_text_position(live) is not None:
        handled.append("text position")
    return tuple(handled)


def prepare(inputs: ResearchInputs, *, visuals: Any, ctx: Any = None) -> PreparedResearch | None:
    """Research the draft ``inputs`` describe, exactly as the render would.

    A selected different writer returns a precise failed result. An unresolved preflight
    returns ``None``. Raises ``ResearchNotFinished`` when the turn ran out of time.
    """
    from app.agents._runtime import AgentError  # noqa: PLC0415
    from app.pipeline.guided_story import compile_proposal_execution_plan  # noqa: PLC0415
    from app.pipeline.phone_guided_plan import UnsupportedPhonePlan  # noqa: PLC0415
    from app.services.creation_text_composition import (  # noqa: PLC0415
        _lanes,
        creation_model_snapshot,
        research_needs_text_layers,
        snapshot_copy_constraints,
        uncovered_layer_asks,
    )
    from app.services.phone_montage_preflight import (  # noqa: PLC0415
        MontagePreflightSkip,
        preflight_montage_plan,
    )
    from app.services.researched_text import (  # noqa: PLC0415
        ResearchUnavailable,
        prepared_evidence_facts,
        prepared_layers,
        prepared_research_texts,
        research_text_design,
        run_researched_revision,
        with_story_parts,
        write_research_layers,
    )

    requirement, request = inputs.found
    basis = inputs.basis
    try:
        planned = preflight_montage_plan(
            creator_id=inputs.creator_id,
            edit_format=inputs.edit_format,
            brief=inputs.brief,
            strategy=inputs.strategy,
            media_snapshot=inputs.media_snapshot,
            visuals=visuals,
            client_protocol=inputs.client_protocol,
        )
    except UnsupportedPhonePlan:
        return None  # the planner declines; the KRI-775 check and the worker say why
    if planned is None:
        return None
    if planned is MontagePreflightSkip.OTHER_WRITER:
        return _failed(
            request,
            requirement.id,
            basis,
            say(
                en=(
                    "Before approval, this edit format cannot prepare sourced research text. "
                    "I can show you sourced facts in a standard montage instead, or keep "
                    "this format without the facts if you choose."
                ),
                tr=(
                    "Bu kurgu türü onaydan önce kaynaklı araştırma metni hazırlayamıyor. "
                    "İstersen kaynaklı bilgileri standart bir montajda gösterebilirim ya da "
                    "bu türü bilgiler olmadan koruyabilirim."
                ),
            ),
            ResearchFailure.FORMAT,
        )
    plan, _aliases = planned
    snapshot = plan.snapshot
    execution = compile_proposal_execution_plan(snapshot)
    texts, slots = _lanes(execution)
    model_snapshot = creation_model_snapshot(
        snapshot,
        texts=texts,
        slots=slots,
        constraints=snapshot_copy_constraints(snapshot, execution),
        text_requirements=inputs.brief.live(),
        beat_windows=execution["beat_windows"],
    )
    # KRI-1816: facts go only over the story parts the topic is about (KRI-1859: the footage's
    # parts under her own order too, with part research on; KRI-1874: also with creator words on).
    # The other parts may show her answer for them.
    model_snapshot = with_story_parts(
        model_snapshot, plan.text_parts, request.topic, inputs.creator_request
    )
    # The search reads "last week" from the day each message was sent (KRI-1860; the day she
    # asked for a payload without them) and narrows it by when she filmed.
    asked_on = date.fromisoformat(inputs.asked_on) if inputs.asked_on else None
    filmed = [
        moment
        for part in plan.story_parts
        for moment in (part.start_at, part.end_at)
        if moment is not None
    ]
    # KRI-1580: read when the research is written; the approved result keeps its shape after.
    text_design = (
        research_text_design(
            snapshot.text_design, f"{request.request_quote}\n{inputs.creator_request}"
        )
        if approval_text_designs()
        else None
    )
    if research_needs_text_layers(inputs.brief.live()):
        # Words shown a piece at a time or a translated layer: footage explanations cannot be
        # either, so the creator approves the reviewed text layers the render will shape.
        try:
            written, evidence = write_research_layers(
                request,
                utterance=inputs.creator_request,
                snapshot=model_snapshot,
                ctx=ctx,
                text_design=text_design,
                asked_on=asked_on,
                filmed=filmed,
                dated_messages=inputs.message_days,
            )
        except ResearchUnavailable as exc:
            return _failed(request, requirement.id, basis, str(exc), _unavailable_failure(exc))
        except AgentError as exc:
            failure = _agent_failure(exc)
            if failure is not None:
                return _failed(request, requirement.id, basis, str(exc), failure)
            raise _not_finished(exc, ctx) from exc
        uncovered = uncovered_layer_asks(written.layers, inputs.brief.live())
        if written.unmet_requests or uncovered:
            return _failed(
                request,
                requirement.id,
                basis,
                "; ".join(
                    [*written.unmet_requests, *(f"No sourced text for {u}" for u in uncovered)]
                ),
                ResearchFailure.UNMET,
            )
        return PreparedResearch(
            status="ready",
            requirement_id=requirement.id,
            topic=request.topic,
            request_quote=request.request_quote,
            basis_digest=basis,
            layers=prepared_layers(written.layers, evidence, slots),
            retrieved_at=evidence.retrieved_at,
            search_entry_html=evidence.search_entry_html,
            evidence_facts=evidence.facts if text_design is not None else [],
        )
    part_searches: list = []
    dropped: list = []
    try:
        output = run_researched_revision(
            request,
            utterance=inputs.creator_request,
            snapshot=model_snapshot,
            ctx=ctx,
            handled_elsewhere=_handled_elsewhere(inputs.brief),
            text_design=text_design,
            asked_on=asked_on,
            filmed=filmed,
            part_searches=part_searches,
            dated_messages=inputs.message_days,
            dropped=dropped,
        )
    except ResearchUnavailable as exc:
        return _failed(request, requirement.id, basis, str(exc), _unavailable_failure(exc))
    except AgentError as exc:
        failure = _agent_failure(exc)
        if failure is not None:
            return _failed(request, requirement.id, basis, str(exc), failure)
        raise _not_finished(exc, ctx) from exc
    unmet = [str(row.get("reason") or "") for row in output.unmet_requests if row.get("reason")]
    texts_out = prepared_research_texts(output.ops)
    if unmet and not (texts_out and settings.research_unmet_is_note_enabled):
        return _failed(request, requirement.id, basis, "; ".join(unmet), ResearchFailure.UNMET)
    if not texts_out:
        return _failed(
            request,
            requirement.id,
            basis,
            "No sourced explanation could be matched to the footage.",
            ResearchFailure.NO_MATCH,
        )
    first = next(op["research"] for op in output.ops if isinstance(op.get("research"), dict))
    # `run_researched_revision` prefixes its own note; only the copy writer's limits remain.
    limitations = output.reply_notes.removeprefix("Sources are attached to the explanations.")
    if unmet:
        # Sourced wording exists: the part the writer could not source is shown to the creator
        # next to it before they approve, instead of holding the whole draft back.
        limitations = f"{limitations.strip()} " + say(
            en="Not covered: {asks}", tr="Ekleyemediklerim: {asks}", asks="; ".join(unmet)
        )
    return PreparedResearch(
        status="ready",
        requirement_id=requirement.id,
        topic=request.topic,
        request_quote=request.request_quote,
        basis_digest=basis,
        texts=texts_out,
        retrieved_at=str(first.get("retrieved_at") or ""),
        search_entry_html=str(first.get("search_entry_html") or ""),
        limitations=limitations.strip()[:1000],
        evidence_facts=prepared_evidence_facts(output.ops),
        part_searches=part_searches,
        dropped_lines=[
            DroppedLine(
                level=line.level,
                part_id=line.part_id,
                heading=line.heading[:40],
                text=line.text[:180],
                failure=_unavailable_failure(line.error),
                reason=str(line.error)[:500],
            )
            for line in dropped[:MAX_DROPPED_LINES]
        ],
    )


# -- cache (best effort: a miss only means researching again) ------------------------------


def _cache_key(thread_id: str, basis: str) -> str:
    return f"{_CACHE_PREFIX}{thread_id}:{basis}"


def _redis():  # noqa: ANN202
    import redis  # noqa: PLC0415

    return redis.from_url(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)


def cache_get(thread_id: str, basis: str) -> PreparedResearch | None:
    try:
        raw = _redis().get(_cache_key(thread_id, basis))
    except Exception:  # noqa: BLE001 - the cache is an optimization, never a dependency
        log.warning("kria_research_cache_read_failed", exc_info=True)
        return None
    if not raw:
        return None
    try:
        prepared = PreparedResearch.model_validate_json(raw)
    except ValueError:
        return None
    return prepared if prepared.basis_digest == basis else None


def cache_put(thread_id: str, prepared: PreparedResearch) -> None:
    """Keep a finished result. The first one wins: a late duplicate never replaces it.

    Only finished research reaches here (ready, or a deterministic limit); a timeout is
    never cached, so the next run researches again.
    """
    try:
        _redis().set(
            _cache_key(thread_id, prepared.basis_digest),
            prepared.model_dump_json(),
            ex=_CACHE_TTL_S,
            nx=True,
        )
    except Exception:  # noqa: BLE001
        log.warning("kria_research_cache_write_failed", exc_info=True)


def _inflight_key(thread_id: str, basis: str) -> str:
    return f"{_CACHE_PREFIX}inflight:{thread_id}:{basis}"


def claim_inflight(thread_id: str, basis: str) -> bool:
    """Mark the background task for this basis as running; False when one already is."""
    try:
        return bool(_redis().set(_inflight_key(thread_id, basis), "1", ex=_INFLIGHT_TTL_S, nx=True))
    except Exception:  # noqa: BLE001 - without Redis, enqueue (the task id still names it)
        log.warning("kria_research_inflight_claim_failed", exc_info=True)
        return True


def is_inflight(thread_id: str, basis: str) -> bool:
    try:
        return bool(_redis().exists(_inflight_key(thread_id, basis)))
    except Exception:  # noqa: BLE001
        return False


def release_inflight(thread_id: str, basis: str) -> None:
    try:
        _redis().delete(_inflight_key(thread_id, basis))
    except Exception:  # noqa: BLE001
        log.warning("kria_research_inflight_release_failed", exc_info=True)


def _anchor_key(turn_id: uuid.UUID) -> str:
    return f"{_CACHE_PREFIX}anchor:{turn_id}"


def anchor_get(turn_id: uuid.UUID) -> dict[str, Any] | None:
    """The strategy draft a deferring run of this turn sent to research, if any."""
    try:
        raw = _redis().get(_anchor_key(turn_id))
    except Exception:  # noqa: BLE001
        log.warning("kria_research_anchor_read_failed", exc_info=True)
        return None
    if not raw:
        return None
    try:
        anchor = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(anchor, dict) or not isinstance(anchor.get("arguments"), dict):
        return None
    return anchor


def anchor_put(turn_id: uuid.UUID, *, arguments: Mapping[str, Any], basis: str) -> None:
    try:
        _redis().set(
            _anchor_key(turn_id),
            json.dumps({"arguments": dict(arguments), "basis": basis}, default=str),
            ex=_ANCHOR_TTL_S,
        )
    except Exception:  # noqa: BLE001
        log.warning("kria_research_anchor_write_failed", exc_info=True)


def anchor_clear(turn_id: uuid.UUID) -> None:
    try:
        _redis().delete(_anchor_key(turn_id))
    except Exception:  # noqa: BLE001
        log.warning("kria_research_anchor_clear_failed", exc_info=True)


# -- creator-facing copy ---------------------------------------------------------------------


def _clock(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def _domain(url: str) -> str:
    host = (urlsplit(url).hostname or url).lower()
    return host.removeprefix("www.")


def _source_label(source: Any) -> str:
    # Grounding redirect links carry the source's domain in the provider-owned title.
    host = _domain(source.url)
    if host == "vertexaisearch.cloud.google.com":
        return source.title
    return host


@dataclass(frozen=True)
class _Shown:
    lines: list[str]
    row: Any
    members: tuple[int, ...]


def _shown_texts(prepared: PreparedResearch) -> list[_Shown]:
    """Each explanation as the creator reads it on screen: a design's heading and its detail
    are one fact in one window (KRI-1582), listed once with both lines; anything else is one
    row. ``row`` is the first row with the pair's sources merged; ``members`` index
    ``prepared.texts``."""
    shown: list[_Shown] = []
    pairs: dict[int, int] = {}
    for index, row in enumerate(prepared.texts):
        if row.origin is not None:
            continue  # her own words: no fact to keep or drop (``_hers``)
        tag = row.design
        if tag is not None and tag.level in ("heading", "detail") and tag.pair is not None:
            at = pairs.get(tag.pair)
            if at is not None:
                first = shown[at]
                merged = list({s.url: s for s in [*first.row.sources, *row.sources]}.values())
                detail = tag.level == "detail"
                shown[at] = _Shown(
                    lines=[*first.lines, row.text] if detail else [row.text, *first.lines],
                    row=first.row.model_copy(update={"sources": merged}),
                    members=(*first.members, index) if detail else (index, *first.members),
                )
                continue
            pairs[tag.pair] = len(shown)
        shown.append(_Shown(lines=[row.text], row=row, members=(index,)))
    return shown


def _hers(prepared: PreparedResearch) -> list[int]:
    """The rows that are her own words over a part the facts are not about."""
    return [index for index, row in enumerate(prepared.texts) if row.origin is not None]


def _fact_id(prepared: PreparedResearch, fact: _Shown) -> str:
    # From the rows themselves, so a kept fact keeps its id in the narrowed draft.
    rows = [prepared.texts[index].model_dump(mode="json") for index in fact.members]
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


def selectable(prepared: PreparedResearch) -> bool:
    """Facts the creator can keep or drop: footage explanations, never text layers (a layer
    answers an ask of its own, and a translation names its source layer by index)."""
    return prepared.status == "ready" and bool(prepared.texts) and not prepared.layers


def fact_ids(prepared: PreparedResearch) -> list[str]:
    return [_fact_id(prepared, fact) for fact in _shown_texts(prepared)]


def selection_id(prepared: PreparedResearch) -> str:
    """The card a selection is made on: the research and the facts it shows. A narrowed draft
    shows fewer facts, so its card has a new id and a late selection from an older card is
    told apart from one made on the card the creator now sees."""
    return hashlib.sha256(
        json.dumps([prepared.basis_digest, fact_ids(prepared)]).encode()
    ).hexdigest()


def keep(prepared: PreparedResearch, kept_ids: Sequence[str]) -> PreparedResearch:
    """``prepared`` with only the shown facts named in ``kept_ids``; an id it does not show is
    ignored. None kept is the creator's waiver (``waived``)."""
    wanted = set(kept_ids)
    members = sorted(
        index
        for fact in _shown_texts(prepared)
        if _fact_id(prepared, fact) in wanted
        for index in fact.members
    )
    # Her own words ride with the facts she keeps; with none kept, the research is waived.
    texts = [prepared.texts[index] for index in sorted([*members, *_hers(prepared)])]
    return prepared.model_copy(update={"texts": texts if members else [], "waived": not members})


def preview_lines(prepared: PreparedResearch) -> str:
    """The sourced wording and its sources, for the reply before the approval card."""
    lines = [
        say(
            en="Sourced on-screen explanations (shown only if you approve this draft):",
            tr="Kaynaklı ekran açıklamaları (yalnızca bu taslağı onaylarsan eklenir):",
        )
    ]
    for fact in _shown_texts(prepared):
        row = fact.row
        sources = ", ".join(dict.fromkeys(_source_label(source) for source in row.sources))
        quoted = " / ".join(f"“{text}”" for text in fact.lines)
        lines.append(
            f"- {_clock(row.start_s)}–{_clock(row.end_s)} · {quoted} · "
            + say(en="Source", tr="Kaynak")
            + f": {sources}"
        )
    for index in _hers(prepared):
        row = prepared.texts[index]
        lines.append(
            f"- {_clock(row.start_s)}–{_clock(row.end_s)} · “{row.text}” · "
            + say(en="From your message", tr="Mesajından")
        )
    for layer in prepared.layers:
        sources = ", ".join(dict.fromkeys(_source_label(source) for source in layer.sources))
        lines.append(
            f"- {_clock(layer.start_s)}–{_clock(layer.end_s)} · {layer.position} · "
            f"{layer.language} · “{layer.text}” · " + say(en="Source", tr="Kaynak") + f": {sources}"
        )
    if prepared.limitations:
        lines.append(say(en="Note: ", tr="Not: ") + prepared.limitations)
    return "\n".join(lines)


def preview_payload(prepared: PreparedResearch, *, with_ids: bool = False) -> dict[str, Any]:
    """Structured preview for clients that draw a sources card. ``with_ids`` (CA-5) names each
    fact and the card showing them, for a client that sends ``research_selection``. Her own
    words are not on it: a row without a source would switch the iPhone's fact pick off
    (``ResearchSelection.swift``); they are listed in the reply (``preview_lines``)."""
    return {
        "version": 1,
        "retrieved_at": prepared.retrieved_at,
        **({"selection_id": selection_id(prepared)} if with_ids else {}),
        "explanations": [
            *(
                {
                    **({"fact_id": _fact_id(prepared, fact)} if with_ids else {}),
                    "text": "\n".join(fact.lines),
                    "start_s": fact.row.start_s,
                    "end_s": fact.row.end_s,
                    "sources": [source.model_dump(mode="json") for source in fact.row.sources],
                }
                for fact in _shown_texts(prepared)
            ),
            *(
                {
                    "text": layer.text,
                    "start_s": layer.start_s,
                    "end_s": layer.end_s,
                    "sources": [source.model_dump(mode="json") for source in layer.sources],
                }
                for layer in prepared.layers
            ),
        ],
    }


def blocker_receipt(prepared: PreparedResearch, requirement: BriefRequirement) -> Any:
    """A checked ``not_possible`` receipt naming the research limit (KRI-775 hold-back)."""
    from app.kria.contracts import RequirementReceipt  # noqa: PLC0415
    from app.kria.research_failure import failure_line  # noqa: PLC0415

    return RequirementReceipt(
        requirement_id=requirement.id,
        status="not_possible",
        verification="checked",
        # The research step ran and its own checks decided (no deterministic checker owns
        # a free-text ask), so the reply lists the reason (`brief_checks.is_judged`).
        stage="applied",
        reason=say(
            en="Sources could not be confirmed before approval: {prepared_reason}",
            tr="Kaynaklar onaydan önce doğrulanamadı: {prepared_reason}",
            prepared_reason=failure_line(prepared),
        )[:500],
    )


def pending_reply() -> str:
    return say(
        en=(
            "I'm checking sources for the facts you asked me to source, so you can see the "
            "exact sourced wording before you approve. If this takes too long, send your "
            "message again, or ask for a version without sources."
        ),
        tr=(
            "Onaylamadan önce kaynaklı metni görebilmen için kaynak istediğin bilgileri "
            "kontrol ediyorum. Uzun sürerse mesajını tekrar gönder ya da kaynaksız bir sürüm iste."
        ),
    )


# -- the planning step -----------------------------------------------------------------------


@dataclass(frozen=True)
class DraftResearch:
    """What the draft turn does with a prepared result."""

    prepared: PreparedResearch
    requirement: BriefRequirement

    @property
    def ready(self) -> bool:
        return self.prepared.status == "ready"


def for_draft(
    prepared: Mapping[str, Any] | None,
    *,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any],
    terms: Mapping[str, Any] | None,
    creator_id: object,
    edit_format: object,
    visuals: Any,
    client_protocol: int | None = None,
) -> DraftResearch | None:
    """The planning step's result for the brief the draft turn actually persisted.

    A result researched for anything else (the brief, the draft, its ready Visuals or the
    slot windows the clip analysis plans changed in between) is reported as a precise
    limit, never pinned to the wrong clips. ``terms`` carries the basis inputs the
    planning step read and the persisted draft does not hold (the full creator request,
    the reply language). ``visuals`` are the item's ready Visuals now, read the way the
    planning step read them, so the basis is recomputed from this commit's own inputs.
    """
    if prepared is None:
        return None
    found = research_requirement(brief)
    if found is None:
        return None
    requirement, request = found
    result = PreparedResearch.model_validate(prepared)
    expected = basis_digest(
        request,
        strategy,
        media_snapshot,
        creator_request=str((terms or {}).get("creator_request") or ""),
        brief=brief,
        language=(terms or {}).get("language"),
        asked_on=(terms or {}).get("asked_on"),
        analysis=analysis_basis(
            creator_id=creator_id,
            edit_format=edit_format,
            brief=brief,
            strategy=strategy,
            media_snapshot=media_snapshot,
            visuals=visuals,
            client_protocol=client_protocol,
            creator_request=str((terms or {}).get("creator_request") or ""),
        ),
    )
    if result.basis_digest != expected:
        result = _failed(
            request,
            requirement.id,
            expected,
            "The draft changed while its sources were checked.",
            ResearchFailure.STALE,
        )
    return DraftResearch(
        prepared=result.model_copy(update={"requirement_id": requirement.id}),
        requirement=requirement,
    )


def selection_basis_sync(
    db: Any,
    *,
    document: Any,
    item: Any,
    creator_id: object,
    source_event: Any,
    language: str | None,
) -> str | None:
    """The basis ``for_draft`` gives the saved draft's pinned research now, from what the draft
    and its turn persist (CA-5), or ``None`` when that research cannot be selected.

    The draft commit offers a selection only when this reproduces the pinned basis, and a
    selection is applied only while it still does, so a moved Visual or slot window is stale.
    """
    from app.services.phone_montage_preflight import _ready_visuals  # noqa: PLC0415
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415
    from app.tasks.kria_runtime import _full_creator_request_sync  # noqa: PLC0415

    binding = document.brief_binding
    if binding is None or binding.prepared_research is None or source_event is None:
        return None
    pinned = PreparedResearch.model_validate(binding.prepared_research)
    if not selectable(pinned):
        return None
    strategy = document.strategy or {}
    payload = source_event.payload if isinstance(source_event.payload, dict) else {}
    request = _full_creator_request_sync(
        db, thread_id=uuid.UUID(binding.thread_id), through_sequence=int(source_event.sequence)
    )
    draft = for_draft(
        binding.prepared_research,
        brief=binding.resolve(),
        strategy=document.strategy,
        media_snapshot=binding.media_snapshot,
        terms={
            "creator_request": request or "",
            "language": language,
            "asked_on": asked_on_day(source_event),
        },
        creator_id=creator_id,
        edit_format=strategy.get("edit_format") or item.edit_format,
        visuals=lambda: _ready_visuals(
            db,
            item=item,
            user_id=_uuid(creator_id),
            strategy=document.strategy,
            brief=binding.resolve(),
        ),
        client_protocol=stamped_client_protocol(payload.get("client_protocol")),
    )
    return draft.prepared.basis_digest if draft is not None and draft.ready else None


def load_inputs_sync(planned: Any, snapshot: Mapping[str, Any], *, turn_id: uuid.UUID):  # noqa: ANN201
    """Read (no lock, no write) what research needs for this planned strategy draft.

    Returns ``(ResearchInputs, visuals)`` or ``None`` when the draft carries no research
    requirement or the writer is not brief-bound (research rides the approved binding).
    """
    from app.database import sync_session  # noqa: PLC0415
    from app.kria.brief import (  # noqa: PLC0415
        _creator_turn_text_sync,
        apply_updates,
        load_latest_brief_sync,
    )
    from app.kria.brief_binding import snapshot_media  # noqa: PLC0415
    from app.kria.registry import KRIA_TOOLS  # noqa: PLC0415
    from app.kria.reply_language import current_reply_language  # noqa: PLC0415
    from app.models import CreationThreadEvent, CreatorAgentTurn, PlanItem  # noqa: PLC0415
    from app.services.choice_questions import answered_brief  # noqa: PLC0415
    from app.services.phone_montage_preflight import _ready_visuals  # noqa: PLC0415
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415
    from app.tasks.kria_runtime import _dated_creator_request_sync  # noqa: PLC0415

    creator_id = snapshot.get("creator_id")
    if not settings.brief_binding_for(creator_id) or planned.brief_route is None:
        return None
    intent = planned.plan.intents[0]
    arguments = KRIA_TOOLS.get(intent.tool_name, intent.tool_version).arguments_model
    # Exactly the strategy the draft turn stores (`_complete_draft_turn`).
    strategy = arguments.model_validate(intent.arguments).strategy.model_dump(
        mode="json", exclude_none=True
    )
    thread_id = uuid.UUID(str(snapshot["thread_id"]))
    with sync_session() as db:
        brief = apply_updates(
            load_latest_brief_sync(db, thread_id),
            planned.brief_updates,
            source_turn_id=str(turn_id),
            creator_text=_creator_turn_text_sync(db, thread_id, turn_id),
        )
        if settings.kria_choice_questions_enabled:
            brief = answered_brief(brief, strategy)
        if research_requirement(brief) is None:
            return None
        item = db.get(PlanItem, uuid.UUID(str(snapshot["item_id"])))
        turn = db.get(CreatorAgentTurn, turn_id)
        source = db.get(CreationThreadEvent, turn.source_event_id) if turn is not None else None
        if item is None or source is None:
            return None
        request, messages = _dated_creator_request_sync(
            db, thread_id=thread_id, through_sequence=int(source.sequence)
        )
        media = (
            dict(planned.media_snapshot)
            if planned.media_snapshot is not None
            else snapshot_media(item)
        )
        visuals = _ready_visuals(
            db, item=item, user_id=_uuid(creator_id), strategy=strategy, brief=brief
        )
        inputs = ResearchInputs(
            creator_id=str(creator_id),
            thread_id=str(thread_id),
            item_id=str(item.id),
            edit_format=strategy.get("edit_format") or item.edit_format,
            brief=brief,
            strategy=strategy,
            media_snapshot=media,
            creator_request=request or "",
            language=current_reply_language(),
            client_protocol=stamped_client_protocol(snapshot.get("client_protocol")),
            asked_on=asked_on_day(source),
            dated_messages=tuple((text, day.isoformat()) for text, day in messages),
        ).with_visuals(visuals)
    return inputs, visuals


def _uuid(value: object) -> object:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return value


def asked_on_day(source_event: Any) -> str | None:
    """The UTC day the turn's creator message arrived (ISO), the anchor for "last week"."""
    created = getattr(source_event, "created_at", None)
    return created.astimezone(UTC).date().isoformat() if isinstance(created, datetime) else None


def visuals_for_task(inputs: ResearchInputs) -> list:
    from app.database import sync_session  # noqa: PLC0415
    from app.models import PlanItem  # noqa: PLC0415
    from app.services.phone_montage_preflight import _ready_visuals  # noqa: PLC0415

    with sync_session() as db:
        item = db.get(PlanItem, uuid.UUID(inputs.item_id))
        if item is None:
            return []
        return _ready_visuals(
            db,
            item=item,
            user_id=_uuid(inputs.creator_id),
            strategy=inputs.strategy,
            brief=inputs.brief,
        )


def _search_request_id(basis: str, where: str, execution: str) -> str:
    """The ledger identity of one research execution.

    The paid-call key is built from this id. The turn's inline run and the background task
    research the same basis, so a key that names only the basis made the task's search a
    duplicate of the inline one the ledger had already settled: refused in milliseconds,
    reported as "not finished", never cached. Each inline run and each task enqueue is its
    own execution; a redelivery of one task keeps its id and stays fenced."""
    return f"research-preview:{basis[:24]}:{where}:{execution}"


def _celery_task_id() -> str:
    from celery import current_task  # noqa: PLC0415

    return str(getattr(getattr(current_task, "request", None), "id", None) or uuid.uuid4().hex)


def run_task_body(payload: Mapping[str, Any]) -> str:
    """`tasks.prepare_kria_research`: research one draft with a full budget and cache it."""
    from app.agents._runtime import RunContext  # noqa: PLC0415
    from app.kria.reply_language import reply_language_for  # noqa: PLC0415

    queued = ResearchInputs.from_payload(payload)
    try:
        # Research the Visuals as they are now, and cache under the basis they make: a
        # Visual that changed since the turn queued this is a new basis, which the turn's
        # next run computes the same way.
        visuals = visuals_for_task(queued)
        inputs = queued.with_visuals(visuals)
        basis = inputs.basis
        if cache_get(inputs.thread_id, basis) is not None:
            return "cached"
        ctx = RunContext(
            creator_id=inputs.creator_id,
            plan_item_id=inputs.item_id,
            request_id=_search_request_id(basis, "task", _celery_task_id()),
            usage_purpose="kria_research_preview",
            deadline_monotonic=time.monotonic() + _TASK_BUDGET_S,
        )
        try:
            with reply_language_for(inputs.language):
                prepared = prepare(inputs, visuals=visuals, ctx=ctx)
        except ResearchNotFinished as exc:
            # Transient (provider slow or outcome unknown): never cached, so the creator's
            # resend researches again. The waiting turn reads why it did not finish.
            log.info("kria_research_preview_timed_out", basis=basis[:12], reason=str(exc)[:200])
            _note_unfinished(inputs.thread_id, basis, exc.failure)
            return "timed_out"
        if prepared is None:
            return "not_applicable"
        cache_put(inputs.thread_id, prepared)
        log.info("kria_research_preview_prepared", status=prepared.status, basis=basis[:12])
        return prepared.status
    finally:
        release_inflight(queued.thread_id, queued.basis)


def enqueue(inputs: ResearchInputs) -> None:
    """Start the background research for this basis unless one is already running."""
    from app.tasks.kria_runtime import prepare_kria_research  # noqa: PLC0415

    basis = inputs.basis
    if not claim_inflight(inputs.thread_id, basis):
        log.info("kria_research_preview_already_running", basis=basis[:12])
        return
    try:
        prepare_kria_research.apply_async(
            args=[inputs.payload()],
            task_id=f"kria-research-{basis[:40]}-{uuid.uuid4().hex[:8]}",
            queue="agent-control",
        )
    except Exception:  # noqa: BLE001 - the next turn run enqueues again
        release_inflight(inputs.thread_id, basis)
        log.warning("kria_research_enqueue_failed", exc_info=True)


def _with_arguments(planned: Any, arguments: Mapping[str, Any]) -> Any:
    """``planned`` drafting the anchored strategy (and its summary) instead of its own."""
    intents = planned.plan.intents
    plan = planned.plan.model_copy(
        update={
            "intents": [
                intents[0].model_copy(update={"arguments": dict(arguments)}),
                *intents[1:],
            ]
        }
    )
    return replace(planned, plan=plan)


def _wait_for_task(thread_id: str, basis: str, *, until: float) -> PreparedResearch | None:
    """Wait (the turn's lease heartbeat keeps running) for the background task's result."""
    while True:
        prepared = cache_get(thread_id, basis)
        if prepared is not None or not is_inflight(thread_id, basis):
            return prepared
        if time.monotonic() + _WAIT_POLL_S > until:
            return None
        time.sleep(_WAIT_POLL_S)


def with_research(
    planned: Any,
    snapshot: Mapping[str, Any],
    *,
    turn_id: uuid.UUID,
    deadline: float,
    last_run: bool = False,
):  # noqa: ANN201
    """Attach research to a planned strategy draft, or turn it into "checking sources".

    ``last_run``: the turn cannot be continued again, so research that cannot finish now is a
    failed result (the draft goes ahead without it), never another "checking sources".
    Background research is not started here: ``research_enqueue`` names it, and the caller
    starts it only once the turn is really continued (a turn steered away meanwhile starts
    nothing; prod b165db1a approved copy for a cancelled turn at 05:37:57).

    Fails open on an unexpected error (logged): the draft goes on and the render keeps
    today's research path.
    """
    if not settings.kria_research_preview_enabled or planned.plan.mode != "act":
        return planned
    intents = planned.plan.intents
    if len(intents) != 2 or intents[0].tool_name != "draft.apply_strategy":
        return planned
    from app.agents._runtime import RunContext  # noqa: PLC0415
    from app.kria.contracts import KriaTurnPlan  # noqa: PLC0415

    try:
        # Only a draft with a research requirement reaches Redis (or reads anything more).
        loaded = load_inputs_sync(planned, snapshot, turn_id=turn_id)
        anchor = anchor_get(turn_id) if loaded is not None else None
        if anchor is not None:
            # A previous run of this turn sent its draft to research. Re-planning never
            # writes the same wording, so draft exactly what is being researched, as long
            # as everything else it was researched for still holds.
            anchored = _with_arguments(planned, anchor["arguments"])
            reloaded = load_inputs_sync(anchored, snapshot, turn_id=turn_id)
            if reloaded is not None and reloaded[0].basis == anchor.get("basis"):
                planned, loaded = anchored, reloaded
            else:
                log.info("kria_research_preview_anchor_stale", turn_id=str(turn_id))
        left_out = loaded is not None and _creator_left_out(snapshot, loaded[0].found[0].id)
    except Exception:  # noqa: BLE001
        log.exception("kria_research_preview_inputs_failed", turn_id=str(turn_id))
        return planned
    if loaded is None:
        return planned
    inputs, visuals = loaded
    basis = inputs.basis
    requirement, request = inputs.found
    if left_out:
        # "Make it without these" named the sourced facts: never searched again, and the draft
        # leaves them out as she agreed.
        return _attached(
            planned,
            inputs,
            _failed(
                request,
                requirement.id,
                basis,
                "The creator chose the version without the sourced facts.",
                ResearchFailure.LEFT_OUT,
            ),
            turn_id,
        )
    prepared = cache_get(inputs.thread_id, basis)
    if prepared is None and is_inflight(inputs.thread_id, basis):
        # The background task is researching this exact draft: wait for it rather than
        # paying for the same search, copy and review again.
        prepared = _wait_for_task(inputs.thread_id, basis, until=deadline - _COMPLETION_RESERVE_S)
    if prepared is not None:
        return _attached(planned, inputs, prepared, turn_id)
    running = is_inflight(inputs.thread_id, basis)
    try:
        if running:
            raise ResearchNotFinished("the background research is still running")
        if _executions(turn_id) >= _MAX_EXECUTIONS:
            raise ResearchNotFinished("research already ran twice for this turn")
        if deadline - time.monotonic() < INLINE_MIN_S:
            raise ResearchNotFinished("not enough of the turn left")
        _count_execution(turn_id)
        prepared = prepare(
            inputs,
            visuals=visuals,
            ctx=RunContext(
                creator_id=inputs.creator_id,
                plan_item_id=inputs.item_id,
                request_id=_search_request_id(basis, "turn", uuid.uuid4().hex),
                usage_purpose="kria_research_preview",
                deadline_monotonic=deadline - _COMPLETION_RESERVE_S,
            ),
        )
    except ResearchNotFinished as exc:
        running = is_inflight(inputs.thread_id, basis)
        may_start = _executions(turn_id) < _MAX_EXECUTIONS and not _deferred_before(turn_id)
        if last_run or not (running or may_start):
            # Out of runs (or of retries): the draft goes ahead without the sourced text and
            # says why. Not cached, so her next message researches again.
            log.info("kria_research_preview_gave_up", turn_id=str(turn_id), reason=str(exc))
            failure = _unfinished(inputs.thread_id, basis) or exc.failure
            failed = _failed(request, requirement.id, basis, str(exc), failure)
            return _attached(planned, inputs, failed, turn_id, cache=False)
        log.info("kria_research_preview_deferred", turn_id=str(turn_id), reason=str(exc))
        anchor_put(turn_id, arguments=planned.plan.intents[0].arguments, basis=basis)
        if not running:
            _count_execution(turn_id, background=True)
        return replace(
            planned,
            plan=KriaTurnPlan(mode="respond", turn_value="recovery", response=pending_reply()),
            continuable=True,
            continue_reason="research_pending",
            research_enqueue=None if running else inputs,
        )
    except Exception:  # noqa: BLE001
        log.exception("kria_research_preview_failed", turn_id=str(turn_id))
        return planned
    if prepared is None:
        return planned
    return _attached(planned, inputs, prepared, turn_id, cache=True)


# Fields of the result the approval never pins. ``PreparedResearch`` forbids extra fields, so a
# pinned field the previous release lacks makes its worker fail ``model_validate`` on an approved
# job during a rolling deploy or a rollback (KRI-1919). They stay on the cached result and in the
# log line above, where support reads them.
_NOT_PINNED = frozenset({"dropped_lines"})


def _attached(
    planned: Any,
    inputs: ResearchInputs,
    prepared: PreparedResearch,
    turn_id: uuid.UUID,
    *,
    cache: bool = False,
):  # noqa: ANN202
    if cache:
        cache_put(inputs.thread_id, prepared)
    anchor_clear(turn_id)
    log.info(
        "kria_research_preview",
        turn_id=str(turn_id),
        status=prepared.status,
        failure=prepared.failure,
        explanations=len(prepared.texts),
        layers=len(prepared.layers),
        dropped_lines=[
            {
                "level": line.level,
                "part_id": line.part_id,
                "failure": line.failure.value,
                "reason": line.reason,
            }
            for line in prepared.dropped_lines
        ],
    )
    return replace(
        planned,
        prepared_research=prepared.model_dump(mode="json", exclude=_NOT_PINNED),
        prepared_research_terms=inputs.terms,
    )


def _executions_key(turn_id: uuid.UUID, kind: str = "executions") -> str:
    return f"{_CACHE_PREFIX}{kind}:{turn_id}"


def _executions(turn_id: uuid.UUID) -> int:
    """Research executions this turn started (inline runs and background tasks)."""
    try:
        return int(_redis().get(_executions_key(turn_id)) or 0)
    except Exception:  # noqa: BLE001 - unknown counts as none: the turn's run limit still holds
        log.warning("kria_research_executions_read_failed", exc_info=True)
        return 0


def _deferred_before(turn_id: uuid.UUID) -> bool:
    """This turn already sent research to the background once. A second background task would
    need a third run to read it (prod b165db1a waited 8 minutes over three)."""
    try:
        return bool(_redis().exists(_executions_key(turn_id, "background")))
    except Exception:  # noqa: BLE001
        log.warning("kria_research_executions_read_failed", exc_info=True)
        return False


def _count_execution(turn_id: uuid.UUID, *, background: bool = False) -> None:
    try:
        client = _redis()
        client.incr(_executions_key(turn_id))
        client.expire(_executions_key(turn_id), _ATTEMPTS_TTL_S)
        if background:
            client.set(_executions_key(turn_id, "background"), "1", ex=_ATTEMPTS_TTL_S)
    except Exception:  # noqa: BLE001
        log.warning("kria_research_executions_write_failed", exc_info=True)


def _unfinished_key(thread_id: uuid.UUID, basis: str) -> str:
    return f"{_CACHE_PREFIX}unfinished:{thread_id}:{basis}"


def _note_unfinished(thread_id: uuid.UUID, basis: str, failure: ResearchFailure) -> None:
    try:
        _redis().set(_unfinished_key(thread_id, basis), failure.value, ex=_ANCHOR_TTL_S)
    except Exception:  # noqa: BLE001
        log.warning("kria_research_unfinished_write_failed", exc_info=True)


def _unfinished(thread_id: uuid.UUID, basis: str) -> ResearchFailure | None:
    """Why the background research for this basis last failed to finish, if it did."""
    try:
        raw = _redis().get(_unfinished_key(thread_id, basis))
    except Exception:  # noqa: BLE001
        log.warning("kria_research_unfinished_read_failed", exc_info=True)
        return None
    try:
        return ResearchFailure(raw.decode() if isinstance(raw, bytes) else raw)
    except ValueError:
        return None


def _creator_left_out(snapshot: Mapping[str, Any], requirement_id: str) -> bool:
    """This turn answers a "Make it without these" card that named the research ask."""
    from sqlalchemy import select  # noqa: PLC0415

    from app.database import sync_session  # noqa: PLC0415
    from app.models import CreationThreadEvent  # noqa: PLC0415
    from app.services.choice_questions import (  # noqa: PLC0415
        SIMPLER_OMITTED_IDS_KEY,
        simpler_version_answer,
        tag_event,
    )

    try:
        thread_id = uuid.UUID(str(snapshot.get("thread_id")))
    except ValueError:
        return False
    through = snapshot.get("source_sequence")
    query = select(
        CreationThreadEvent.role,
        CreationThreadEvent.payload,
        CreationThreadEvent.event_type,
        CreationThreadEvent.content,
    ).where(CreationThreadEvent.thread_id == thread_id)
    if isinstance(through, int):
        query = query.where(CreationThreadEvent.sequence <= through)
    with sync_session() as db:
        events = [
            tag_event(*row) for row in db.execute(query.order_by(CreationThreadEvent.sequence))
        ]
    question = simpler_version_answer(events)
    return question is not None and requirement_id in (question.get(SIMPLER_OMITTED_IDS_KEY) or ())
