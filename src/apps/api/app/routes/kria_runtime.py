"""Thin, rollout-gated HTTP adapter for Kria runtime-v2."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.config import settings
from app.database import get_db
from app.kria.api_schemas import (
    ApprovalDecisionBody,
    ApprovalDecisionOut,
    ApprovalSnapshotOut,
    DeltaCarriedStateOut,
    DraftSnapshotOut,
    DraftUndoBody,
    DraftWriteBody,
    KriaProblemOut,
    PlanHideUndoOut,
    RenderRetryBody,
    RenderRetryOut,
    SubmitTurnBody,
    ThreadDeltaOut,
    TurnAccepted,
    TurnCancelBody,
    TurnCancelled,
)
from app.kria.contracts import CreativeBriefOut
from app.kria.drafts import read_or_bootstrap_draft, undo_draft, write_draft
from app.kria.http import KriaRuntimeRoute, problem_response
from app.kria.plan_contract import PlanSectionUndoBody, PlanSectionUndoOut, PlanSnapshotOut
from app.kria.plan_review import undo_all_with_render, undo_section
from app.kria.plan_snapshot import read_plan_snapshot
from app.kria.runtime import (
    RuntimeFailure,
    cancel_render,
    cancel_turn,
    decide_approval,
    read_approval,
    read_creative_brief,
    read_delta,
    submit_turn,
    undo_plan_hide,
)
from app.limiter import limiter
from app.services.ios_device_admission import creation_mutation_admission

router = APIRouter(
    route_class=KriaRuntimeRoute,
    responses={
        401: {"model": KriaProblemOut},
        403: {"model": KriaProblemOut},
        404: {"model": KriaProblemOut},
        409: {"model": KriaProblemOut},
        410: {"model": KriaProblemOut},
        422: {"model": KriaProblemOut},
        426: {"model": KriaProblemOut},
        428: {"model": KriaProblemOut},
        429: {"model": KriaProblemOut},
        500: {"model": KriaProblemOut},
        503: {"model": KriaProblemOut},
    },
)
log = structlog.get_logger()


def _runtime_enabled(user: CurrentUser) -> None:
    _ = user
    if not settings.kria_runtime_v2_enabled:
        raise RuntimeFailure(404, "kria_runtime_unavailable", "Creation chat unavailable")


def _problem(request: Request, failure: RuntimeFailure) -> JSONResponse:
    return problem_response(
        request,
        status_code=failure.status_code,
        code=failure.code,
        phase=failure.phase,
        message=failure.message,
        retryable=failure.retryable,
        recovery=failure.recovery,
        current_revision=failure.current_revision,
    )


def _uuid(value: str, *, code: str, message: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise RuntimeFailure(404, code, message) from exc


def _publish_turn(turn_id: str) -> None:
    """Publish only after the accepting transaction committed."""

    from app.tasks.kria_runtime import run_kria_turn  # noqa: PLC0415

    run_kria_turn.apply_async(args=[turn_id], task_id=turn_id, queue="agent-control")


def _publish_approval(approval_id: str) -> None:
    """Resume one committed approval through the control-plane worker."""

    from app.tasks.kria_runtime import execute_kria_approval  # noqa: PLC0415

    execute_kria_approval.apply_async(
        args=[approval_id],
        task_id=f"kria-approval:{approval_id}",
        queue="agent-control",
    )


@router.post(
    "/{thread_id}/turns",
    response_model=TurnAccepted,
    status_code=202,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("12/minute")
async def create_turn(
    request: Request,
    thread_id: str,
    body: SubmitTurnBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TurnAccepted | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        response, should_publish = await submit_turn(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            body=body,
            # KRI-520: the reply-language fallback when the message doesn't say.
            locale=request.headers.get("accept-language"),
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)
    from app.services.creation_thread_titles import start_title_generation  # noqa: PLC0415

    if isinstance(db, AsyncSession):
        start_title_generation(uuid.UUID(thread_id))
    if should_publish:
        try:
            _publish_turn(response.turn_id)
        except Exception as exc:  # noqa: BLE001 - pending row is the recovery ledger
            log.error(
                "kria_turn_publish_failed",
                turn_id=response.turn_id,
                error_class=type(exc).__name__,
            )
    return response


@router.post("/{thread_id}/render-retries", response_model=RenderRetryOut, status_code=202)
@limiter.limit("12/minute")
async def retry_runtime_render(
    request: Request,
    thread_id: str,
    body: RenderRetryBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> RenderRetryOut | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    from app.kria.render_retry import prepare_render_retry  # noqa: PLC0415

    try:
        _runtime_enabled(user)
        return await prepare_render_retry(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            body=body,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.get(
    "/{thread_id}/delta",
    response_model=ThreadDeltaOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
async def get_thread_delta(
    request: Request,
    thread_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    response: Response,
    after_sequence: int = Query(default=-1, ge=-1),
    before_sequence: int | None = Query(default=None, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    carry: str | None = Query(default=None, max_length=64),
    known_revision: int | None = Query(default=None, ge=0),
) -> ThreadDeltaOut | JSONResponse:
    try:
        _runtime_enabled(user)
        delta = await read_delta(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            after_sequence=after_sequence,
            before_sequence=before_sequence,
            limit=limit,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)
    asked = frozenset(filter(None, (carry or "").split(",")))
    forward = before_sequence is None and after_sequence >= 0
    if asked and forward and settings.delta_carries_state_for(user.id):
        # The carried projection holds re-signed variant URLs, as the full read does (KRI-91).
        response.headers["Cache-Control"] = "no-store"
        return await _carry_state(db, delta, user=user, asked=asked, known_revision=known_revision)
    return delta


_CARRY_LOCK_TIMEOUT_MS = 200


async def _carry_state(
    db: AsyncSession,
    delta: ThreadDeltaOut,
    *,
    user: CurrentUser,
    asked: frozenset[str],
    known_revision: int | None,
) -> ThreadDeltaOut:
    """KRI-1682: the reads the phone makes after a delta, done here by the same code.

    Each part reads in its own transaction (never the thread lock and the item lock at once)
    and is left out when it fails for any reason, so the phone falls back to the separate read
    and the events still land. Nothing is
    read for an idle poll: the approval and draft need events, the projection events or a
    revision the phone has not projected (`known_revision`; omitted = always, as while a
    render runs). The projection goes first: it needs `user`, which a rollback expires.
    """

    creator_id = user.id
    thread_id = uuid.UUID(delta.thread_id)
    carried: dict[str, object] = {}

    async def bound_lock_wait() -> None:
        # The events must never wait behind a lock a running turn holds: past this the part
        # fails, is left out, and the phone makes that read as before.
        await db.execute(text(f"SET LOCAL lock_timeout = '{_CARRY_LOCK_TIMEOUT_MS}ms'"))

    if "projection" in asked and (
        delta.events or known_revision is None or delta.thread_revision > known_revision
    ):
        from app.routes.creation_threads import read_full_projection  # noqa: PLC0415

        try:
            await bound_lock_wait()
            projection = await read_full_projection(db, delta.thread_id, user)
            carried["projection"] = projection.model_dump(mode="json", by_alias=True)
            await db.commit()
        except Exception:  # noqa: BLE001 - the delta never fails for a carried part
            log.warning("kria_delta_carry_failed", part="projection", exc_info=True)
            await db.rollback()
    requested = [event for event in delta.events if event.event_type == "approval_requested"]
    approval_id = (requested[-1].payload or {}).get("approval_id") if requested else None
    if "approval" in asked and isinstance(approval_id, str):
        try:
            await bound_lock_wait()
            carried["approval"] = await read_approval(
                db,
                thread_id=thread_id,
                approval_id=uuid.UUID(approval_id),
                creator_id=creator_id,
            )
        except Exception:  # noqa: BLE001 - the delta never fails for a carried part
            log.warning("kria_delta_carry_failed", part="approval", exc_info=True)
            await db.rollback()
    if "draft" in asked and delta.events:
        try:
            await bound_lock_wait()
            carried["draft"] = await read_or_bootstrap_draft(
                db, thread_id=thread_id, creator_id=creator_id
            )
        except Exception:  # noqa: BLE001 - the delta never fails for a carried part
            log.warning("kria_delta_carry_failed", part="draft", exc_info=True)
            await db.rollback()
    if not carried:
        return delta
    return delta.model_copy(update={"carried": DeltaCarriedStateOut(**carried)})


@router.post(
    "/{thread_id}/turns/{turn_id}/cancel",
    response_model=TurnCancelled,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def cancel_runtime_turn(
    request: Request,
    thread_id: str,
    turn_id: str,
    body: TurnCancelBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TurnCancelled | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        response, successor_turn_id = await cancel_turn(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            turn_id=_uuid(turn_id, code="turn_not_found", message="Kria turn not found"),
            creator_id=user.id,
            expected_thread_revision=body.expected_thread_revision,
            # Steer now: only a steer passes the option, so a plain cancel is called as before.
            **({"steer": True} if body.steer else {}),
            **({"only_if_queued": True} if body.only_if_queued else {}),
        )
        if successor_turn_id is not None:
            try:
                _publish_turn(successor_turn_id)
            except Exception as exc:  # noqa: BLE001 - durable pending turn remains retryable
                log.error(
                    "kria_successor_publish_failed",
                    turn_id=successor_turn_id,
                    error_class=type(exc).__name__,
                )
        return response
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.post(
    "/{thread_id}/turns/{turn_id}/cancel-render",
    response_model=TurnCancelled,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def cancel_runtime_render(
    request: Request,
    thread_id: str,
    turn_id: str,
    body: TurnCancelBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TurnCancelled | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        return await cancel_render(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            turn_id=_uuid(turn_id, code="turn_not_found", message="Kria turn not found"),
            creator_id=user.id,
            expected_thread_revision=body.expected_thread_revision,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.post(
    "/{thread_id}/hidden-plans/{approval_id}/undo",
    response_model=PlanHideUndoOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def undo_runtime_plan_hide(
    request: Request,
    thread_id: str,
    approval_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> PlanHideUndoOut | JSONResponse:
    """KRI-1862: Undo "I don't want this plan". No model call, no worker."""
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        return await undo_plan_hide(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            approval_id=_uuid(approval_id, code="approval_not_found", message="Approval not found"),
            creator_id=user.id,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.post(
    "/{thread_id}/approvals/{approval_id}/{decision}",
    response_model=ApprovalDecisionOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def decide_runtime_approval(
    request: Request,
    thread_id: str,
    approval_id: str,
    decision: Literal["approve", "deny"],
    body: ApprovalDecisionBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> ApprovalDecisionOut | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        response, successor_turn_id = await decide_approval(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            approval_id=_uuid(approval_id, code="approval_not_found", message="Approval not found"),
            creator_id=user.id,
            decision=decision,
            body=body,
        )
        if decision == "approve":
            try:
                _publish_approval(response.approval_id)
            except Exception as exc:  # noqa: BLE001 - approved row is the recovery ledger
                log.error(
                    "kria_approval_publish_failed",
                    approval_id=response.approval_id,
                    error_class=type(exc).__name__,
                )
        if successor_turn_id is not None:
            try:
                _publish_turn(successor_turn_id)
            except Exception as exc:  # noqa: BLE001 - reconciler republishes pending row
                log.error(
                    "kria_successor_publish_failed",
                    turn_id=successor_turn_id,
                    error_class=type(exc).__name__,
                )
        return response
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.get(
    "/{thread_id}/approvals/{approval_id}",
    response_model=ApprovalSnapshotOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
async def get_runtime_approval(
    request: Request,
    thread_id: str,
    approval_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApprovalSnapshotOut | JSONResponse:
    try:
        _runtime_enabled(user)
        return await read_approval(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            approval_id=_uuid(approval_id, code="approval_not_found", message="Approval not found"),
            creator_id=user.id,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.get(
    "/{thread_id}/brief",
    response_model=CreativeBriefOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
async def get_creative_brief(
    request: Request,
    thread_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CreativeBriefOut | JSONResponse:
    """KRI-188: the creator's current requirements and how each was handled."""
    try:
        _runtime_enabled(user)
        return await read_creative_brief(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.get(
    "/{thread_id}/draft",
    response_model=DraftSnapshotOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
async def get_runtime_draft(
    request: Request,
    thread_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DraftSnapshotOut | JSONResponse:
    try:
        _runtime_enabled(user)
        return await read_or_bootstrap_draft(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.get(
    "/{thread_id}/plan",
    response_model=PlanSnapshotOut,
    responses={404: {"model": KriaProblemOut}},
)
async def get_creation_plan(
    request: Request,
    thread_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanSnapshotOut | JSONResponse:
    """Live plan & review (KRI-439): the reduced `plan_block` state for the latest job.

    Read-only: no rate limit, no admission check, no locks, never bootstraps a draft.
    """
    try:
        _runtime_enabled(user)
        return await read_plan_snapshot(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.put(
    "/{thread_id}/draft",
    response_model=DraftSnapshotOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def put_runtime_draft(
    request: Request,
    thread_id: str,
    body: DraftWriteBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> DraftSnapshotOut | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        if if_match is None:
            raise RuntimeFailure(
                428,
                "draft_precondition_required",
                "Refresh the draft before saving.",
                phase="tool",
                recovery="refresh_replan",
            )
        return await write_draft(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            expected_revision=body.expected_draft_revision,
            expected_etag=if_match,
            snapshot=body.snapshot,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.post(
    "/{thread_id}/draft/undo",
    response_model=DraftSnapshotOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def undo_runtime_draft(
    request: Request,
    thread_id: str,
    body: DraftUndoBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> DraftSnapshotOut | JSONResponse:
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        if body.render:
            # KRI-442 "Undo all": restore + re-render. No queued successor to promote:
            # the render turn it mints waits for the client's auto-approval.
            return await undo_all_with_render(
                db,
                thread_id=_uuid(
                    thread_id, code="thread_not_found", message="Creation thread not found"
                ),
                creator_id=user.id,
                expected_revision=body.expected_draft_revision,
            )
        draft, successor_turn_id = await undo_draft(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            expected_revision=body.expected_draft_revision,
        )
        if successor_turn_id is not None:
            try:
                _publish_turn(successor_turn_id)
            except Exception as exc:  # noqa: BLE001 - pending successor is recoverable
                log.error(
                    "kria_successor_publish_failed",
                    turn_id=successor_turn_id,
                    error_class=type(exc).__name__,
                )
        return draft
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)


@router.post(
    "/{thread_id}/plan/sections/{section_id}/undo",
    response_model=PlanSectionUndoOut,
    responses={404: {"model": KriaProblemOut}, 409: {"model": KriaProblemOut}},
)
@limiter.limit("30/minute")
async def undo_creation_plan_section(
    request: Request,
    thread_id: str,
    section_id: str,
    body: PlanSectionUndoBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> PlanSectionUndoOut | JSONResponse:
    """KRI-442: put ONE plan section back to its pre-update value and re-render."""
    if rejected := creation_mutation_admission(
        request, native_client=native_client, client_protocol=client_protocol
    ):
        return rejected
    try:
        _runtime_enabled(user)
        return await undo_section(
            db,
            thread_id=_uuid(
                thread_id, code="thread_not_found", message="Creation thread not found"
            ),
            creator_id=user.id,
            section_id=section_id,
            body=body,
        )
    except RuntimeFailure as failure:
        await db.rollback()
        return _problem(request, failure)
