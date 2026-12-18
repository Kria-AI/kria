"""Paid fal video jobs: one approved take is sent to fal once and its result is kept (KRI-1818).

A take is one ``GeneratedMediaOperation`` (capability ``video``) named by the creator's
``take_key``. ``TRANSITIONS`` lists its moves. Every failure mode and the outcome each must have
are listed in docs/pipelines/generated-media-fal.md.

Money: the ledger reserves the approved estimate before fal is called. Only proof that fal charged
nothing releases it; anything unclear stays counted at the estimate. A charge commits with the row
it paid for. Nothing here sends a paid submit twice. A failed or unknown take needs a new
``take_key`` and a new approval.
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents._runtime import CostControlUnavailableError, RunContext, TerminalError
from app.config import settings
from app.database import sync_session
from app.models import FalRequestDeletion, GeneratedMediaOperation, User
from app.pipeline.generated_clip import UnusableClip, check_provider_clip, make_phone_copy
from app.services import fal_transport
from app.services.ai_cost_control import (
    PaidCallRequest,
    close_paid_call,
    mark_paid_call_started,
    mark_paid_call_unknown,
    reservation_for_key,
    reserve_paid_call,
)
from app.services.fal_transport import FalOutputTooLarge, FalSubmission, FalTransportError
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
        400: "provider_failed",
        422: "provider_failed",
        404: "result_expired",
        410: "result_expired",
    },
    "file": {403: "result_expired", 404: "result_expired", 410: "result_expired"},
}
# 2 minutes of close polls, then 10 of slow ones. After that reconcile asks every 5 minutes.
MAX_POLL_ATTEMPTS = 60
FIRST_POLL_DELAY_S = 4
_CLOSE_POLLS, _SLOW_POLL_DELAY_S = 30, 20
# A row that has not moved for this long may have lost its worker. Asking again is harmless.
_IDLE = timedelta(minutes=3)
_SUBMIT_LOST = timedelta(minutes=5)
# Longer than `fal_transport.cancel` can take. Until then no poll settles the job: fal may be about
# to say it was removed for free.
CANCEL_ANSWER_WAIT = timedelta(seconds=60)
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
    lost = operation.state == "unknown" and not operation.provider_request_id
    if lost or to not in TRANSITIONS[operation.state]:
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

    A request refused before the ledger raises and adds no row. After that the outcome is on the
    row, unless the edit was deleted meanwhile (``operation_removed``).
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
        return _refused_by_ledger(db, operation_id, exc)
    operation = _locked(db, operation_id)
    transition(operation, "submitting")
    operation.reservation_id = receipt.id
    db.commit()
    try:
        mark_paid_call_started(receipt)
    except TerminalError as exc:
        return _refused_by_ledger(db, operation_id, exc)

    try:
        submission = fal_transport.submit(creator, model, payload, client=client)
    except Exception as exc:  # noqa: BLE001 - whatever failed, fal may hold a paid job
        refused = isinstance(exc, FalTransportError) and not exc.request_may_have_been_accepted
        code = "provider_rejected" if refused else "provider_outcome_unknown"
        log.warning(
            "fal_video_submit_failed",
            operation_id=str(operation_id),
            failure_code=code,
            error_class=type(exc).__name__,
            status_code=getattr(exc, "status_code", None),
        )
        if not refused:
            mark_paid_call_unknown(receipt)
        operation = _locked(db, operation_id)
        if refused:
            _book(db, operation, None)
        transition(operation, "failed" if refused else "unknown", failure_code=code)
        db.commit()
        return operation

    _keep_submission(operation_id, submission)
    operation = db.get(GeneratedMediaOperation, operation_id, populate_existing=True)
    if operation is None:
        raise VideoJobRefused("operation_removed", "The edit this take was for is gone")
    enqueue_poll(operation_id, attempt=0, countdown=FIRST_POLL_DELAY_S)
    return operation


def _keep_submission(operation_id: uuid.UUID, submission: FalSubmission) -> None:
    """Write down the paid request on its take, or queue its erasure when the edit is gone.

    Only this process knows the request id, so one database error must not lose it.
    """
    log.info(
        "fal_video_submitted", operation_id=str(operation_id), request_id=submission.request_id
    )
    pauses = [0.2, 1, 3]
    while True:
        try:
            with sync_session() as db:
                operation = _locked(db, operation_id, missing_ok=True)
                if operation is None:
                    queue_payload_deletion(db, submission.request_id)
                elif operation.provider_request_id is None:
                    operation.provider_request_id = submission.request_id
                    operation.fal_status_url = submission.status_url
                    operation.fal_response_url = submission.response_url
                    operation.fal_cancel_url = submission.cancel_url
                    transition(operation, "queued")
                db.commit()
                return
        except SQLAlchemyError:
            if not pauses:
                raise
            log.warning("fal_video_submission_write_retried", operation_id=str(operation_id))
            time.sleep(pauses.pop(0))


def _refused_by_ledger(
    db: Session, operation_id: uuid.UUID, refusal: TerminalError
) -> GeneratedMediaOperation:
    operation = _locked(db, operation_id)
    operation.request_metadata = {
        **operation.request_metadata,
        "ledger_refusal": {
            "scope": getattr(refusal, "scope", None),
            "reason": getattr(refusal, "reason", type(refusal).__name__),
        },
    }
    _book(db, operation, None)
    transition(operation, "failed", failure_code="budget_unavailable")
    db.commit()
    return operation


def cancel_video_job(
    db: Session,
    operation_id: uuid.UUID,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    """Take a queued job out of fal's queue. Unless fal removed it, the job stays ``queued`` and a
    poll settles it."""
    get_generated_operation(db, operation_id, owner_id=owner_id, item_id=item_id)
    creator = require_generated_media_consent(db.get_one(User, owner_id, populate_existing=True))
    operation = _locked(db, operation_id)
    if operation.capability != "video" or operation.state != "queued":
        raise VideoJobRefused("not_cancellable", "Only a queued clip can be cancelled")
    _note_cancel(operation, None)
    cancel_url = operation.fal_cancel_url
    db.commit()
    try:
        answer = fal_transport.cancel(creator, cancel_url, client=client)
    except FalTransportError:
        answer = "unavailable"
    operation = _locked(db, operation_id)
    _note_cancel(operation, answer)
    if answer == "removed" and _awaits_fal(operation):
        operation.actual_usd = _book(db, operation, None)
        transition(operation, "cancelled")
    db.commit()
    if answer == "unavailable":
        raise VideoJobRefused("cancel_unavailable", "The clip could not be cancelled")
    return operation


def _note_cancel(operation: GeneratedMediaOperation, answer: str | None) -> None:
    operation.request_metadata = {
        **operation.request_metadata,
        "cancel": {"answer": answer, "at": datetime.now(UTC).isoformat()},
    }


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
        return _close(
            operation_id, attempt, "consent_required", charge=estimate, erase_at_provider=True
        )

    asking, charge = "status", estimate
    try:
        status = fal_transport.status(creator, operation.fal_status_url, client=client)
        if status.state != "COMPLETED":
            return _ask_again(operation_id, attempt)
        if status.error or status.error_type:
            free = status.error_type in UNBILLED_ERROR_TYPES
            log.warning(
                "fal_video_job_failed",
                operation_id=str(operation_id),
                error_type=status.error_type,
                billed_as_estimate=not free,
            )
            return _close(
                operation_id, attempt, "provider_failed", charge=None if free else estimate
            )
        asking = "result"
        result = fal_transport.result(creator, operation.fal_response_url, client=client)
        facts = _result_facts(result)
        charge = _charge(operation, facts["duration"])
        asking = "file"
        content = _download(creator, result, client)
    except FalTransportError as exc:
        failure_code = _FINAL_ANSWERS[asking].get(exc.status_code)
        if failure_code is None:
            return _ask_again(operation_id, attempt, slowly=True)
        return _close(operation_id, attempt, failure_code, charge=charge)
    except (FalOutputTooLarge, UnusableClip) as exc:
        log.warning("fal_video_malformed", operation_id=str(operation_id), reason=str(exc))
        return _close(operation_id, attempt, "malformed_output", charge=charge)
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        operation.actual_usd = _book(db, operation, charge)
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
    return {**facts, "duration": result.get("duration") or facts["duration"]}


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


def _ask_again(operation_id: uuid.UUID, attempt: int, *, slowly: bool = False) -> str:
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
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
    slowly = slowly or attempt >= _CLOSE_POLLS
    enqueue_poll(
        operation_id,
        attempt=attempt + 1,
        countdown=_SLOW_POLL_DELAY_S if slowly else FIRST_POLL_DELAY_S,
    )
    return "waiting"


def _close(
    operation_id: uuid.UUID,
    attempt: int,
    failure_code: str,
    *,
    charge: Decimal | None,
    erase_at_provider: bool = False,
) -> str:
    """``charge`` None means fal charged nothing."""
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        cancel = operation.request_metadata.get("cancel")
        if cancel and cancel["answer"] is None:
            if datetime.fromisoformat(cancel["at"]) > datetime.now(UTC) - CANCEL_ANSWER_WAIT:
                db.rollback()
                return _ask_again(operation_id, attempt)
        operation.actual_usd = _book(db, operation, charge)
        stopped = cancel and cancel["answer"] not in {"already_completed", "not_found"}
        if stopped and failure_code in {"provider_failed", "provider_request_missing"}:
            transition(operation, "cancelled")
        else:
            transition(operation, "failed", failure_code=failure_code)
        if erase_at_provider:
            queue_payload_deletion(db, operation.provider_request_id)
        db.commit()
        return operation.state


def admit_video_job(operation_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if operation is None or operation.state != "provider_complete":
            return "skipped"
        admission = operation.request_metadata.get("admission") or {}
        started = admission.get("started_at")
        if started and datetime.fromisoformat(started) > now - ADMISSION_LEASE:
            return "busy"
        tries = admission.get("tries", 0) + 1
        operation.request_metadata = {
            **operation.request_metadata,
            "admission": {"started_at": now.isoformat(), "tries": tries},
        }
        # A worker killed on its last try cannot offer the creator a retry afterwards.
        operation.failure_code = "storage_failed" if tries >= MAX_ADMISSION_TRIES else None
        operation.expires_at = max(operation.expires_at, now + ADMISSION_LEASE)
        db.commit()
    try:
        with tempfile.TemporaryDirectory(prefix="fal-video-") as directory:
            original = Path(directory) / "original.mp4"
            original.write_bytes(operation.pending_content)
            check_provider_clip(original)
            return _store(operation, original)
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
    with sync_session() as db:
        operation = _kept(db, operation_id)
        if operation is None:
            return "superseded"
        if failure == "malformed_output":
            operation.pending_content = None
            transition(operation, "failed", failure_code=failure)
        else:
            operation.failure_code = failure
        operation.request_metadata = {**operation.request_metadata, "admission": {"tries": tries}}
        db.commit()
    return failure


def _store(operation: GeneratedMediaOperation, original: Path) -> str:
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
    store_verified_video(original, original_path, sha256=operation.original_sha256)
    metadata = store_verified_video(copy, copy_path, sha256=video.sha256)
    with sync_session() as db:
        require_room_sync(db, item_id)
        operation = _kept(db, operation.id)
        if operation is None:
            return "superseded"
        prompt = operation.request_metadata["payload"]["prompt"]
        add_scene_visual(db, operation, video, metadata, prompt=prompt, title="")
        operation.original_path = original_path
        operation.pending_content = None
        transition(operation, "ready")
        asset_id = operation.asset_id
        db.commit()
    enqueue_poster(asset_id)
    return "ready"


def _kept(db: Session, operation_id: uuid.UUID) -> GeneratedMediaOperation | None:
    operation = _locked(db, operation_id, missing_ok=True)
    if operation is None or operation.state != "provider_complete":
        return None
    return operation


def retry_video_admission(db: Session, operation: GeneratedMediaOperation) -> None:
    """Never fetches or pays again."""
    if operation.state != "provider_complete":
        db.commit()
        return
    admission = operation.request_metadata.get("admission") or {}
    operation.request_metadata = {
        **operation.request_metadata,
        "admission": {**admission, "tries": 0},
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
                & (func.coalesce(admission_tries, 0) < MAX_ADMISSION_TRIES),
            ),
        )
        .order_by(GeneratedMediaOperation.updated_at)
        .limit(200)
    ).all()
    counts = {"abandoned": 0, "lost": 0, "polled": 0, "admitted": 0}
    for operation_id, state, updated_at in rows:
        if state in {"queued", "unknown"}:
            enqueue_poll(operation_id, attempt=0, countdown=0)
            counts["polled"] += 1
        elif state == "provider_complete":
            enqueue_admission(operation_id)
            counts["admitted"] += 1
        elif updated_at < now - _SUBMIT_LOST:
            operation = _locked(db, operation_id, missing_ok=True)
            if operation is not None and operation.state == "pending":
                _book(db, operation, None)
                transition(operation, "failed", failure_code="submit_abandoned")
                counts["abandoned"] += 1
            elif operation is not None and operation.state == "submitting":
                if reservation := reservation_for_key(_ledger_key(operation_id)):
                    mark_paid_call_unknown(reservation[0])
                transition(operation, "unknown", failure_code="provider_outcome_unknown")
                counts["lost"] += 1
            db.commit()
    return counts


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
    if operation is None and not missing_ok:
        raise VideoJobRefused("operation_removed", "The edit this take was for is gone")
    return operation


def _book(
    db: Session, operation: GeneratedMediaOperation, charge: Decimal | None
) -> Decimal | None:
    """``charge`` None means free."""
    return close_paid_call(
        db,
        _ledger_key(operation.id),
        cost_usd=charge,
        resolved_model=operation.model,
        provider_request_id=operation.provider_request_id,
        usage_json={"estimate_usd": str(operation.estimate_usd)},
    )
