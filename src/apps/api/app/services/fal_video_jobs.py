"""Paid fal video jobs: one approved take is sent to fal once and its result is kept (KRI-1818).

A take is one ``GeneratedMediaOperation`` (capability ``video``) named by the creator's
``take_key``. ``TRANSITIONS`` lists its moves. Every failure mode and the outcome each must have
are listed in docs/pipelines/generated-media-fal.md.

Money: the ledger reserves the approved estimate before fal is called. Only proof that fal charged
nothing releases it; anything unclear stays counted at the estimate. A charge commits with the row
it paid for. Nothing here sends a paid submit twice. A failed or unknown take needs a new
``take_key`` and a new approval. The row is what remembers a key, so a caller must never mint one
twice: after the post is deleted, a repeated key would pay again.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import structlog
from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import CostControlUnavailableError, RunContext, TerminalError
from app.config import settings
from app.database import sync_session
from app.models import FalRequestDeletion, GeneratedMediaOperation, User
from app.pipeline.generated_clip import UnusableClip, check_provider_clip, make_phone_copy
from app.services import fal_transport
from app.services.ai_cost_control import (
    PaidCallRequest,
    close_paid_call,
    hold_paid_call,
    mark_paid_call_started,
    reserve_paid_call,
)
from app.services.fal_transport import (
    FalOutputTooLarge,
    FalSubmission,
    FalTransportError,
    UntrustedUrl,
)
from app.services.generated_media import get_generated_operation, owned_item
from app.services.generated_media_consent import (
    ConsentedCreator,
    has_accepted_current_notice,
    require_generated_media_consent,
)
from app.services.generated_scenes import (
    add_scene_visual,
    enqueue_poster,
    inspect_full_screen_video,
    scene_video_path,
    store_verified_video,
)
from app.services.visual_pool_capacity import (
    VISUALS_FULL,
    VisualsFull,
    has_room_sync,
    require_room_sync,
)

log = structlog.get_logger()

HAPPY_WAN_PRIME_T2V = "alibaba/happy-wan/prime/text-to-video"

# List price in USD per output second, by resolution, from
# https://fal.ai/models/alibaba/happy-wan/prime/text-to-video on 2026-12-18. An old version stays
# here so a job approved under it settles at the price its creator approved.
USD_PER_SECOND: dict[tuple[str, str], dict[str, Decimal]] = {
    (HAPPY_WAN_PRIME_T2V, "fal-list-2026-12-18.v1"): {"720p": Decimal("0.14")},
}
CURRENT_PRICE_VERSION = {HAPPY_WAN_PRIME_T2V: "fal-list-2026-12-18.v1"}
# Every request states all of these, so no price depends on a default fal may change.
PAYLOAD_FIELDS = frozenset({"prompt", "duration", "resolution", "aspect_ratio", "audio"})

TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"submitting", "failed"}),
    "submitting": frozenset({"queued", "failed", "unknown"}),
    "queued": frozenset({"provider_complete", "failed", "cancelled", "unknown"}),
    "unknown": frozenset({"queued", "provider_complete", "failed", "cancelled"}),
    "provider_complete": frozenset({"ready", "failed"}),
    "ready": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}

# fal does not charge when its own runner or server failed. Every other error may be billed:
# https://fal.ai/docs/documentation/model-apis/faq and .../errors, read 2026-12-18.
UNBILLED_ERROR_TYPES = frozenset(
    {
        "internal_error",
        "request_timeout",
        "runner_connection_error",
        "runner_connection_refused",
        "runner_connection_timeout",
        "runner_disconnected",
        "runner_incomplete_response",
        "runner_scheduling_failure",
        "runner_server_error",
        "startup_timeout",
    }
)

MAX_PROVIDER_VIDEO_BYTES = 20 * 1024 * 1024  # ck_generated_media_bytes
# What an answer about the job itself means, by what was asked. Any other error (a bad key, a rate
# limit, an outage) says nothing about the job, so it is asked again.
_FINAL_ANSWERS = {
    "status": {404: "provider_request_missing"},
    "result": {
        200: "malformed_output",  # not an object
        400: "provider_failed",
        422: "provider_failed",
        404: "result_expired",
        410: "result_expired",
    },
    "file": {
        **dict.fromkeys((301, 302, 303, 307, 308), "malformed_output"),
        403: "result_expired",
        404: "result_expired",
        410: "result_expired",
    },
}
# A finished clip must be `ready` within 15 s. Looking costs up to one delay of it, so these stay
# short for the 12 minutes a healthy job can take. After that reconcile asks every 5 minutes.
POLL_DELAY_S = 4
_POLL_DELAY_AFTER_ERROR_S = 8
MAX_POLL_ATTEMPTS = 180
# fal deletes output after an hour, so a result nobody could read for a day is gone.
_GIVE_UP_AFTER = timedelta(hours=24)
# A row that has not moved for this long may have lost its worker. Asking again is harmless.
_IDLE = timedelta(minutes=3)
_SUBMIT_LOST = timedelta(minutes=5)
_WRITE_PAUSES_S = (0.2, 1, 3)
_CANCEL_LOCK_WAIT = "2s"
# How long kept bytes wait, from their arrival or the creator's last retry.
_KEEP_BYTES = timedelta(hours=24)
MAX_ADMISSION_TRIES = 3  # then only the creator's retry wakes the render worker
# Past the admission task's hard time limit, the claim belongs to a worker that died.
ADMISSION_LEASE = timedelta(seconds=300)
_DELETION_BACKOFF = timedelta(minutes=5)
_DELETION_BACKOFF_MAX = timedelta(hours=6)


class VideoJobRefused(ValueError):
    """``code`` is stable for callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class IllegalTransition(Exception):
    pass


def transition(
    operation: GeneratedMediaOperation, to: str, *, failure_code: str | None = None
) -> None:
    """Every move of a video operation, except expiry (`cleanup_expired_generated_media`)."""
    if to not in TRANSITIONS[operation.state]:
        raise IllegalTransition(f"{operation.state} -> {to}")
    operation.state = to
    operation.failure_code = failure_code


@dataclass(frozen=True)
class VideoQuote:
    price_version: str
    estimate_usd: Decimal
    approved_digest: str


def quote_video_job(model: str, payload: dict[str, Any]) -> VideoQuote:
    """The price and the digest a creator's tap approves. Refuses what has no known price."""
    price_version = CURRENT_PRICE_VERSION.get(model, "")
    rates = USD_PER_SECOND.get((model, price_version), {})
    rate = rates.get(str(payload.get("resolution")))
    seconds = payload.get("duration")
    if (
        rate is None
        or set(payload) != PAYLOAD_FIELDS
        or type(seconds) is not int
        or seconds <= 0
        or payload["audio"] is not False
    ):
        raise VideoJobRefused("unpriced", "This request has no known price")
    estimate = rate * seconds
    if estimate > Decimal(str(settings.ai_fal_max_request_usd)):
        raise VideoJobRefused("over_request_ceiling", "This request costs more than one job may")
    approved = {
        "model": model,
        "payload": payload,
        "price_version": price_version,
        "estimate_usd": str(estimate),
    }
    digest = hashlib.sha256(json.dumps(approved, sort_keys=True).encode()).hexdigest()
    return VideoQuote(price_version, estimate, digest)


def _charge(operation: GeneratedMediaOperation, output_seconds: object) -> Decimal:
    """The approved rate times the seconds fal reports. The estimate when it reports none, or more
    than twice what was asked."""
    payload = operation.request_metadata["payload"]
    rate = USD_PER_SECOND[(operation.model, operation.price_version)][payload["resolution"]]
    if type(output_seconds) in (int, float) and 0 < output_seconds <= 2 * payload["duration"]:
        return rate * Decimal(str(output_seconds))
    return operation.estimate_usd


def submit_video_job(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    take_key: str,
    model: str,
    payload: dict[str, Any],
    approved_digest: str,
    ctx: RunContext,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    """Send one approved take to fal, or return the take this key already names.

    Never repeat a ``take_key``, not even after its post was deleted. A request refused before the
    ledger raises and adds no row. After that the outcome is on the row, unless the edit was
    deleted meanwhile (``operation_removed``).
    """
    owned_item(db, owner_id, item_id)
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fal-take:{owner_id}:{take_key}"},
    )
    existing = db.scalar(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.take_key == take_key,
        )
    )
    if existing is not None:
        db.commit()
        if (existing.plan_item_id, existing.approved_digest) != (item_id, approved_digest):
            raise VideoJobRefused("take_conflict", "This take was approved for another request")
        return existing
    quote = quote_video_job(model, payload)
    if quote.approved_digest != approved_digest:
        raise VideoJobRefused("digest_mismatch", "The approval does not match this request")
    creator = require_generated_media_consent(db.get_one(User, owner_id, populate_existing=True))
    if not has_room_sync(db, item_id):
        raise VisualsFull()
    operation = GeneratedMediaOperation(
        user_id=owner_id,
        plan_item_id=item_id,
        client_event_id=f"take:{take_key}",
        request_digest=approved_digest,
        request_metadata={"payload": payload},
        capability="video",
        state="pending",
        model=model,
        take_key=take_key,
        approved_digest=approved_digest,
        price_version=quote.price_version,
        estimate_usd=quote.estimate_usd,
    )
    db.add(operation)
    db.commit()
    operation_id = operation.id

    try:
        receipt = reserve_paid_call(
            PaidCallRequest(
                idempotency_key=_ledger_key(operation_id),
                feature="generated_video",
                model=model,
                estimated_cost_usd=float(quote.estimate_usd),
                ctx=ctx,
                provider="fal",
                capability="video",
                price_version=quote.price_version,
            )
        )
        if receipt is None:
            raise CostControlUnavailableError("a fal job needs an enforced ledger")
    except TerminalError as exc:
        return _end_unsent(db, operation_id, exc)
    operation = _locked(db, operation_id, missing_ok=True)
    if operation is None or operation.state != "pending":
        return _end_unsent(db, operation_id)
    transition(operation, "submitting")
    operation.reservation_id = receipt.id
    db.commit()
    try:
        mark_paid_call_started(receipt)
    except TerminalError as exc:
        return _end_unsent(db, operation_id, exc)

    submission, refused = None, False
    try:
        submission = fal_transport.submit(creator, model, payload, client=client)
    except Exception as exc:  # noqa: BLE001 - whatever failed, fal may hold a paid job
        refused = isinstance(exc, FalTransportError) and not exc.request_may_have_been_accepted
        log.warning(
            "fal_video_submit_failed",
            operation_id=str(operation_id),
            refused=refused,
            error_class=type(exc).__name__,
            status_code=getattr(exc, "status_code", None),
        )
    else:
        log.info(
            "fal_video_submitted", operation_id=str(operation_id), request_id=submission.request_id
        )
    _keep_submit_answer(operation_id, submission, refused=refused)
    operation = db.get(GeneratedMediaOperation, operation_id, populate_existing=True)
    if submission is not None and operation is not None:
        enqueue_poll(operation_id, attempt=0, countdown=POLL_DELAY_S)
    return _still_there(operation)


def _keep_submit_answer(
    operation_id: uuid.UUID, submission: FalSubmission | None, *, refused: bool
) -> None:
    """Only this process knows what fal answered, so one database error must not lose it."""
    pauses = list(_WRITE_PAUSES_S)
    while True:
        try:
            with sync_session() as db:
                _write_submit_answer(db, operation_id, submission, refused=refused)
                db.commit()
                return
        except SQLAlchemyError:
            if not pauses:
                raise
            log.warning("fal_video_submit_write_retried", operation_id=str(operation_id))
            time.sleep(pauses.pop(0))


def _write_submit_answer(
    db: Session, operation_id: uuid.UUID, submission: FalSubmission | None, *, refused: bool
) -> None:
    """The row may be gone with its post, or already `unknown` because reconcile gave up on us."""
    operation = _locked(db, operation_id, missing_ok=True)
    if submission is not None:
        if operation is None:
            queue_payload_deletion(db, submission.request_id)
        elif operation.provider_request_id is None:
            operation.provider_request_id = submission.request_id
            operation.fal_status_url = submission.status_url
            operation.fal_response_url = submission.response_url
            operation.fal_cancel_url = submission.cancel_url
            transition(operation, "queued")
    elif refused:
        _book(db, operation_id, None)
        if operation is not None and operation.state in {"submitting", "unknown"}:
            transition(operation, "failed", failure_code="provider_rejected")
    else:
        hold_paid_call(db, _ledger_key(operation_id))
        if operation is not None and operation.state == "submitting":
            transition(operation, "unknown", failure_code="provider_outcome_unknown")


def _end_unsent(
    db: Session, operation_id: uuid.UUID, refusal: TerminalError | None = None
) -> GeneratedMediaOperation:
    """fal was never called: free the reservation, and end the take if nobody has yet."""
    operation = _locked(db, operation_id, missing_ok=True)
    _book(db, operation_id, None)
    if operation is not None and operation.state in {"pending", "submitting"}:
        operation.request_metadata = {
            **operation.request_metadata,
            "ledger_refusal": {
                "scope": getattr(refusal, "scope", None),
                "reason": getattr(refusal, "reason", type(refusal).__name__),
            },
        }
        transition(operation, "failed", failure_code="budget_unavailable")
    db.commit()
    return _still_there(operation)


def cancel_video_job(
    db: Session,
    operation_id: uuid.UUID,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    """Take a queued job out of fal's queue. Unless fal removed it, the job stays ``queued`` and a
    poll settles it.

    The row stays locked while fal is asked. A poll or a deletion then waits for the answer instead
    of settling a job fal is about to remove for free, and a second cancel is refused. If this
    process dies, the database frees the lock and the ask already written down says that fal may
    have acted.
    """
    get_generated_operation(db, operation_id, owner_id=owner_id, item_id=item_id)
    creator = require_generated_media_consent(db.get_one(User, owner_id, populate_existing=True))
    ask = uuid.uuid4().hex
    _note_cancel(_locked_for_cancel(db, operation_id), ask, None)
    db.commit()
    operation = _locked_for_cancel(db, operation_id)
    try:
        answer = fal_transport.cancel(creator, operation.fal_cancel_url, client=client)
    except FalTransportError:
        answer = "unavailable"
    _note_cancel(operation, ask, answer)
    if answer == "removed":
        _book(db, operation_id, None, request_id=operation.provider_request_id)
        transition(operation, "cancelled")
    db.commit()
    if answer == "unavailable":
        raise VideoJobRefused("cancel_unavailable", "The clip could not be cancelled")
    return operation


def _locked_for_cancel(db: Session, operation_id: uuid.UUID) -> GeneratedMediaOperation:
    # Repeated taps must not each hold a connection for as long as fal takes.
    db.execute(text(f"SET LOCAL lock_timeout = '{_CANCEL_LOCK_WAIT}'"))
    try:
        operation = _locked(db, operation_id)
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "pgcode", None) != "55P03":  # lock_not_available
            raise
        raise VideoJobRefused("cancel_pending", "This clip is already being cancelled") from exc
    db.execute(text("SET LOCAL lock_timeout TO DEFAULT"))
    if operation.capability != "video" or operation.state != "queued":
        db.commit()
        raise VideoJobRefused("not_cancellable", "Only a queued clip can be cancelled")
    return operation


def _note_cancel(operation: GeneratedMediaOperation, ask: str, answer: str | None) -> None:
    """Each ask keeps its own answer, so none can replace another. None: nobody read it."""
    cancels = {**operation.request_metadata.get("cancels", {}), ask: answer}
    operation.request_metadata = {**operation.request_metadata, "cancels": cancels}


def _may_be_stopped(operation: GeneratedMediaOperation) -> bool:
    answers = operation.request_metadata.get("cancels", {}).values()
    return any(answer not in {"already_completed", "not_found"} for answer in answers)


def poll_video_job(
    operation_id: uuid.UUID, *, attempt: int = 0, client: httpx.Client | None = None
) -> str:
    """One poll. Keeps and books a finished job. Returns what it did."""
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, operation_id)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        creator = _consented(db, operation)
    estimate = operation.estimate_usd
    if creator is None:
        # The creator no longer accepts the current notice: touch fal only to erase.
        return _close(operation, "consent_required", charge=estimate, erase_at_provider=True)

    asking, charge = "status", estimate
    try:
        status = fal_transport.status(creator, operation.fal_status_url, client=client)
        if status.state != "COMPLETED":
            return _ask_again(operation, attempt, charge)
        if status.error or status.error_type:
            free = status.error_type in UNBILLED_ERROR_TYPES
            log.warning(
                "fal_video_job_failed",
                operation_id=str(operation_id),
                error_type=status.error_type,
                billed_as_estimate=not free,
            )
            return _close(operation, "provider_failed", charge=None if free else estimate)
        asking = "result"
        result = fal_transport.result(creator, operation.fal_response_url, client=client)
        facts = _result_facts(result)
        charge = _charge(operation, facts["duration"])
        asking = "file"
        content = _download(creator, result, client)
    except (FalOutputTooLarge, UnusableClip, UntrustedUrl) as exc:
        log.warning("fal_video_malformed", operation_id=str(operation_id), reason=str(exc))
        return _close(operation, "malformed_output", charge=charge)
    except FalTransportError as exc:
        failure_code = _FINAL_ANSWERS[asking].get(exc.status_code)
        if failure_code is None:
            return _ask_again(operation, attempt, charge, after_error=True)
        return _close(operation, failure_code, charge=charge)
    with sync_session() as db:
        operation = _settle(db, operation, charge)
        if operation is None:
            return "skipped"
        operation.request_metadata = {**operation.request_metadata, "provider_result": facts}
        operation.pending_content = content
        operation.original_sha256 = hashlib.sha256(content).hexdigest()
        operation.expires_at = datetime.now(UTC) + _KEEP_BYTES
        transition(operation, "provider_complete")
        db.commit()
    enqueue_admission(operation_id)
    return "complete"


def _result_facts(result: dict[str, Any]) -> dict[str, Any]:
    """What fal says it made, without its link."""
    video = result.get("video") if isinstance(result.get("video"), dict) else {}
    facts = {key: video.get(key) for key in ("width", "height", "fps", "file_size", "duration")}
    facts["duration"] = result.get("duration") or facts["duration"]
    # JSON from fal can hold NaN or text Postgres refuses, and that error would come back forever.
    return {
        key: value if type(value) in (int, float) and abs(value) < 1e12 else None
        for key, value in facts.items()
    }


def _download(
    creator: ConsentedCreator, result: dict[str, Any], client: httpx.Client | None
) -> bytes:
    video = result.get("video")
    if not isinstance(video, dict) or not isinstance(video.get("url"), str):
        raise UnusableClip("the result names no video")
    size = video.get("file_size")
    if isinstance(size, int) and size > MAX_PROVIDER_VIDEO_BYTES:
        raise FalOutputTooLarge(f"fal reports {size} bytes")
    content = fal_transport.read_private_output(
        creator, video["url"], client=client, max_bytes=MAX_PROVIDER_VIDEO_BYTES
    )
    if not content or (isinstance(size, int) and size != len(content)):
        raise UnusableClip(f"fal reports {size} bytes and sent {len(content)}")
    return content


def _ask_again(
    polled: GeneratedMediaOperation, attempt: int, charge: Decimal, *, after_error: bool = False
) -> str:
    if polled.created_at < datetime.now(UTC) - _GIVE_UP_AFTER:
        return _close(polled, "provider_outcome_unknown", charge=charge)
    with sync_session() as db:
        operation = _locked(db, polled.id, missing_ok=True)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        operation.updated_at = func.now()
        if operation.state == "unknown":
            db.commit()
            return "waiting"  # reconcile asks again
        if attempt + 1 >= MAX_POLL_ATTEMPTS:
            transition(operation, "unknown", failure_code="provider_outcome_unknown")
            db.commit()
            return "unknown"
        db.commit()
    enqueue_poll(
        polled.id,
        attempt=attempt + 1,
        countdown=_POLL_DELAY_AFTER_ERROR_S if after_error else POLL_DELAY_S,
    )
    return "waiting"


def _settle(
    db: Session, polled: GeneratedMediaOperation, charge: Decimal | None
) -> GeneratedMediaOperation | None:
    """Book what fal's answer cost, and return the row that waits for it. None when another poll
    was first, or when the post is gone, which does not undo the charge."""
    operation = _locked(db, polled.id, missing_ok=True)
    if operation is not None and not _awaits_fal(operation):
        return None
    booked = _book(db, polled.id, charge, request_id=polled.provider_request_id)
    if operation is None:
        db.commit()
        return None
    operation.actual_usd = booked
    return operation


def _close(
    polled: GeneratedMediaOperation,
    failure_code: str,
    *,
    charge: Decimal | None,
    erase_at_provider: bool = False,
) -> str:
    """``charge`` None means fal charged nothing."""
    with sync_session() as db:
        operation = _settle(db, polled, charge)
        if operation is None:
            return "skipped"
        no_result = failure_code in {"provider_failed", "provider_request_missing"}
        if no_result and _may_be_stopped(operation):
            transition(operation, "cancelled")
        else:
            transition(operation, "failed", failure_code=failure_code)
        if erase_at_provider:
            queue_payload_deletion(db, operation.provider_request_id)
        db.commit()
        return operation.state


def admit_video_job(operation_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    claim = now.isoformat()
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if operation is None or operation.state != "provider_complete":
            return "skipped"
        if _try_running(operation):
            return "busy"
        tries = _admission(operation).get("tries", 0) + 1
        operation.request_metadata = {
            **operation.request_metadata,
            "admission": {"started_at": claim, "tries": tries},
        }
        operation.failure_code = None
        operation.expires_at = max(operation.expires_at, now + ADMISSION_LEASE)
        db.commit()
    failure, paths = None, []
    try:
        with tempfile.TemporaryDirectory(prefix="fal-video-") as directory:
            original = Path(directory) / "original.mp4"
            original.write_bytes(operation.pending_content)
            check_provider_clip(original)
            if _store(operation, claim, original, paths):
                return "ready"
    except UnusableClip as exc:
        failure = "malformed_output"
        log.warning("fal_video_malformed", operation_id=str(operation_id), reason=str(exc))
    except VisualsFull:
        failure = VISUALS_FULL
    except Exception as exc:  # noqa: BLE001 - the paid bytes outlive this attempt
        failure = "storage_failed"
        log.warning(
            "fal_video_admission_failed",
            operation_id=str(operation_id),
            error_class=type(exc).__name__,
            exc_info=True,
        )
    return _end_try(operation_id, claim, failure, paths)


def _store(
    operation: GeneratedMediaOperation, claim: str, original: Path, paths: list[str]
) -> bool:
    """Adds each path to ``paths`` before writing it. False when the take moved on meanwhile."""
    owner_id, item_id = operation.user_id, operation.plan_item_id
    with sync_session() as db:
        if not has_room_sync(db, item_id):
            raise VisualsFull()
    copy = original.with_name("copy.mp4")
    make_phone_copy(original, copy)
    video = inspect_full_screen_video(copy)
    copy_path = scene_video_path(owner_id, item_id, operation.id, video.sha256)
    folder = copy_path.rpartition("/")[0]
    original_path = f"{folder}/original-{operation.original_sha256}.mp4"
    paths.append(original_path)
    store_verified_video(original, original_path, sha256=operation.original_sha256)
    paths.append(copy_path)
    metadata = store_verified_video(copy, copy_path, sha256=video.sha256)
    with sync_session() as db:
        require_room_sync(db, item_id)
        operation = _locked(db, operation.id, missing_ok=True)
        if (
            operation is None
            or operation.state != "provider_complete"
            or _admission(operation).get("started_at") != claim
        ):
            return False
        prompt = operation.request_metadata["payload"]["prompt"]
        add_scene_visual(db, operation, video, metadata, prompt=prompt, title="")
        operation.original_path = original_path
        operation.pending_content = None
        transition(operation, "ready")
        asset_id = operation.asset_id
        db.commit()
    enqueue_poster(asset_id)
    return True


def _end_try(operation_id: uuid.UUID, claim: str, failure: str | None, paths: list[str]) -> str:
    """Delete what a try without a Visual stored, then write down why it ended.

    Files are named by their content, so two tries of one take share them. A `ready` take or a
    newer try keeps them.
    """
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if operation is not None and (
            operation.state == "ready" or _admission(operation).get("started_at") != claim
        ):
            return "superseded"
        for path in paths:
            if not storage.delete_object_best_effort(path):
                log.warning("fal_video_file_kept", operation_id=str(operation_id), gcs_path=path)
        if operation is None or operation.state != "provider_complete":
            return "superseded"
        if failure == "malformed_output":
            operation.pending_content = None
            transition(operation, "failed", failure_code=failure)
        else:
            operation.failure_code = failure
        # The creator's retry may have reset the count while this ran.
        tries = _admission(operation)["tries"]
        operation.request_metadata = {**operation.request_metadata, "admission": {"tries": tries}}
        db.commit()
    return failure


def _admission(operation: GeneratedMediaOperation) -> dict[str, Any]:
    return operation.request_metadata.get("admission") or {}


def _try_running(operation: GeneratedMediaOperation) -> bool:
    started = _admission(operation).get("started_at")
    return bool(started) and datetime.fromisoformat(started) > datetime.now(UTC) - ADMISSION_LEASE


def retry_video_admission(db: Session, operation: GeneratedMediaOperation) -> None:
    """Never fetches or pays again."""
    if operation.state != "provider_complete":
        db.commit()
        return
    operation.request_metadata = {
        **operation.request_metadata,
        "admission": {**_admission(operation), "tries": 0},
    }
    operation.failure_code = None
    operation.expires_at = datetime.now(UTC) + _KEEP_BYTES
    db.commit()
    enqueue_admission(operation.id)


def reconcile_video_jobs(db: Session, *, now: datetime) -> dict[str, int]:
    """Finish what a lost worker or message left. Asks fal only about jobs it accepted."""
    admission_tries = GeneratedMediaOperation.request_metadata["admission"]["tries"].as_integer()
    rows = db.execute(
        select(
            GeneratedMediaOperation.id,
            GeneratedMediaOperation.state,
            GeneratedMediaOperation.updated_at,
            func.coalesce(admission_tries, 0),
        )
        .where(
            GeneratedMediaOperation.capability == "video",
            GeneratedMediaOperation.updated_at < now - _IDLE,
            or_(
                GeneratedMediaOperation.state.in_(("pending", "submitting", "queued")),
                (GeneratedMediaOperation.state == "unknown")
                & GeneratedMediaOperation.provider_request_id.is_not(None),
                # Full Visuals wait for the creator to make room and retry.
                (GeneratedMediaOperation.state == "provider_complete")
                & GeneratedMediaOperation.failure_code.is_distinct_from(VISUALS_FULL)
                & (
                    (func.coalesce(admission_tries, 0) < MAX_ADMISSION_TRIES)
                    | GeneratedMediaOperation.failure_code.is_(None)
                ),
            ),
        )
        .order_by(GeneratedMediaOperation.updated_at)
        .limit(200)
    ).all()
    counts = {"abandoned": 0, "lost": 0, "skipped": 0, "polled": 0, "admitted": 0}
    for operation_id, state, updated_at, tries in rows:
        if state in {"queued", "unknown"}:
            enqueue_poll(operation_id, attempt=0, countdown=0)
            counts["polled"] += 1
        elif state == "provider_complete" and tries < MAX_ADMISSION_TRIES:
            enqueue_admission(operation_id)
            counts["admitted"] += 1
        elif state == "provider_complete":
            _offer_retry_after_a_killed_try(db, operation_id)
        elif updated_at < now - _SUBMIT_LOST:
            counts[_give_up_submit(db, operation_id)] += 1
    return counts


def _offer_retry_after_a_killed_try(db: Session, operation_id: uuid.UUID) -> None:
    operation = _locked(db, operation_id, missing_ok=True)
    if (
        operation is not None
        and operation.state == "provider_complete"
        and operation.failure_code is None
        and not _try_running(operation)
    ):
        operation.failure_code = "storage_failed"
    db.commit()


def _give_up_submit(db: Session, operation_id: uuid.UUID) -> str:
    operation = _locked(db, operation_id, missing_ok=True)
    if operation is None or operation.state not in {"pending", "submitting"}:
        db.commit()
        return "skipped"
    if hold_paid_call(db, _ledger_key(operation_id)) == "unknown":
        transition(operation, "unknown", failure_code="provider_outcome_unknown")
        outcome = "lost"
    else:  # the call never started, so fal never heard of it
        _book(db, operation_id, None)
        transition(operation, "failed", failure_code="submit_abandoned")
        outcome = "abandoned"
    db.commit()
    return outcome


def queue_payload_deletion(db: Session, request_id: str) -> None:
    """For a row that stays, or never held the id. Deleting a row queues its own (0144)."""
    db.execute(insert(FalRequestDeletion).values(request_id=request_id).on_conflict_do_nothing())


def sweep_fal_request_deletions(
    *, client: httpx.Client | None = None, limit: int = 10
) -> dict[str, int]:
    """Each request is pushed back before fal is called, so a crash only delays it."""
    with sync_session() as db:
        due = db.scalars(
            select(FalRequestDeletion)
            .where(FalRequestDeletion.next_attempt_at <= func.now())
            .order_by(FalRequestDeletion.next_attempt_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for row in due:
            backoff = min(_DELETION_BACKOFF * 2 ** min(row.attempts, 10), _DELETION_BACKOFF_MAX)
            row.attempts += 1
            row.next_attempt_at = datetime.now(UTC) + backoff
        db.commit()
        counts = {"deleted": 0, "retry": 0}
        for row in due:
            try:
                fal_transport.delete_fal_request_payloads(row.request_id, client=client)
            except FalTransportError as exc:
                log.warning(
                    "fal_payload_deletion_retry",
                    request_id=row.request_id,
                    attempts=row.attempts,
                    status_code=exc.status_code,
                )
                counts["retry"] += 1
                continue
            db.delete(row)
            db.commit()
            counts["deleted"] += 1
    return counts


def enqueue_poll(operation_id: uuid.UUID, *, attempt: int, countdown: int) -> None:
    from app.tasks.fal_video_jobs import poll_fal_video_job  # noqa: PLC0415

    _publish(poll_fal_video_job, [str(operation_id), attempt], countdown=countdown)


def enqueue_admission(operation_id: uuid.UUID) -> None:
    from app.tasks.fal_video_jobs import admit_fal_video_job  # noqa: PLC0415

    _publish(admit_fal_video_job, [str(operation_id)])


def _publish(task, args: list, **options) -> None:  # noqa: ANN001
    try:
        task.apply_async(args=args, **options)
    except Exception:  # noqa: BLE001 - the row is durable and reconcile dispatches it again
        log.warning("fal_video_dispatch_failed", task=task.name, operation_id=args[0])


def _ledger_key(operation_id: uuid.UUID) -> str:
    return f"fal-video:{operation_id}"


def _awaits_fal(operation: GeneratedMediaOperation) -> bool:
    return bool(
        operation.capability == "video"
        and operation.state in {"queued", "unknown"}
        and operation.provider_request_id
    )


def _consented(db: Session, operation: GeneratedMediaOperation) -> ConsentedCreator | None:
    user = db.get_one(User, operation.user_id)
    return require_generated_media_consent(user) if has_accepted_current_notice(user) else None


def _locked(
    db: Session, operation_id: uuid.UUID, *, missing_ok: bool = False
) -> GeneratedMediaOperation | None:
    operation = db.get(
        GeneratedMediaOperation, operation_id, with_for_update=True, populate_existing=True
    )
    return operation if missing_ok else _still_there(operation)


def _still_there(operation: GeneratedMediaOperation | None) -> GeneratedMediaOperation:
    if operation is None:
        raise VideoJobRefused("operation_removed", "The edit this take was for is gone")
    return operation


def _book(
    db: Session, operation_id: uuid.UUID, charge: Decimal | None, *, request_id: str | None = None
) -> Decimal | None:
    """``charge`` None means free. Works without the row, which may be gone with its post."""
    return close_paid_call(
        db, _ledger_key(operation_id), cost_usd=charge, provider_request_id=request_id
    )
