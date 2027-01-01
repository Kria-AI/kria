"""Paid fal music jobs: one approved instrumental is sent once and kept (KRI-1825).

A take is one ``GeneratedMediaOperation`` (capability ``music``) named by ``take_key``. The
lifecycle matches video jobs in ``fal_video_jobs``: quote, reserve, submit once, poll, keep the
provider bytes, then measure the owned file. A missing price is refused. A failed take never
rewrites the creator's original audio. Replace and undo reuse the retained file.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import structlog
from sqlalchemy import or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import CostControlUnavailableError, RunContext, TerminalError
from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation, PlanItem, User
from app.pipeline.instrumental_audio import UnusableInstrumental, check_instrumental_bytes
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
from app.services.fal_video_jobs import (
    POLL_DELAY_S,
    TRANSITIONS,
    UNBILLED_ERROR_TYPES,
    Charge,
    IllegalTransition,
)
from app.services.generated_media import owned_item
from app.services.generated_media_consent import (
    ConsentedCreator,
    has_accepted_current_notice,
    require_generated_media_consent,
)

log = structlog.get_logger()

ELEVENLABS_MUSIC_V25 = "elevenlabs/music/v2.5"
# fal list price read from https://fal.ai/models/elevenlabs/music/v2.5 on 2026-12-20:
# $0.60 per output audio minute, rounded up to the closest minute.
USD_PER_MINUTE = {ELEVENLABS_MUSIC_V25: Decimal("0.60")}
CURRENT_PRICE_VERSION = {ELEVENLABS_MUSIC_V25: "fal-list-2026-12-20.v1"}
PAYLOAD_FIELDS = frozenset({"prompt", "music_length_ms", "force_instrumental", "output_format"})
REQUIRED_OUTPUT_FORMAT = "mp3_44100_192"
MIN_LENGTH_MS = 3_000
MAX_LENGTH_MS = 600_000
MAX_PROVIDER_AUDIO_BYTES = 20 * 1024 * 1024
MAX_POLL_ATTEMPTS = 180
_POLL_DELAY_AFTER_ERROR_S = 8
_GIVE_UP_AFTER = timedelta(hours=24)
_IDLE = timedelta(minutes=3)
_SUBMIT_LOST = timedelta(minutes=5)
_WRITE_PAUSES_S = (0.2, 1, 3)
_KEEP_BYTES = timedelta(hours=24)
MAX_ADMISSION_TRIES = 3
ADMISSION_LEASE = timedelta(seconds=300)
FREE = Charge(None)
_FINAL_ANSWERS = {
    "status": {404: "provider_request_missing"},
    "result": {
        200: "malformed_output",
        400: "provider_failed",
        422: "provider_failed",
        403: "result_expired",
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
_GONE = frozenset({"provider_request_missing", "result_expired"})


class MusicJobRefused(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def transition(
    operation: GeneratedMediaOperation, to: str, *, failure_code: str | None = None
) -> None:
    if to not in TRANSITIONS[operation.state]:
        raise IllegalTransition(f"{operation.state} -> {to}")
    operation.state = to
    operation.failure_code = failure_code


class MusicQuote:
    def __init__(self, price_version: str, estimate_usd: Decimal, approved_digest: str) -> None:
        self.price_version = price_version
        self.estimate_usd = estimate_usd
        self.approved_digest = approved_digest


def billed_minutes(music_length_ms: int) -> int:
    return max(1, math.ceil(music_length_ms / 60_000))


def quote_music_job(model: str, payload: dict[str, Any]) -> MusicQuote:
    """Price and digest a creator tap approves. A request with no known price is refused."""
    rate = USD_PER_MINUTE.get(model)
    length = payload.get("music_length_ms")
    prompt = payload.get("prompt")
    if (
        rate is None
        or set(payload) != PAYLOAD_FIELDS
        or type(length) is not int
        or not MIN_LENGTH_MS <= length <= MAX_LENGTH_MS
        or payload.get("force_instrumental") is not True
        or payload.get("output_format") != REQUIRED_OUTPUT_FORMAT
        or not isinstance(prompt, str)
        or not prompt.strip()
    ):
        raise MusicJobRefused("unpriced", "This is not a request we have a price for")
    estimate = rate * billed_minutes(length)
    if estimate <= 0:
        raise MusicJobRefused("unpriced", "A missing price is never treated as free")
    if estimate > Decimal(str(settings.ai_fal_max_request_usd)):
        raise MusicJobRefused("over_request_ceiling", "This request costs more than one job may")
    price_version = CURRENT_PRICE_VERSION[model]
    approved = {
        "model": model,
        "payload": payload,
        "price_version": price_version,
        "estimate_usd": str(estimate),
    }
    digest = hashlib.sha256(json.dumps(approved, sort_keys=True).encode()).hexdigest()
    return MusicQuote(price_version, estimate, digest)


def quote_payload_for_picture(*, picture_duration_s: float, prompt: str) -> dict[str, Any]:
    """Build the London Away request after picture timing is known."""
    if picture_duration_s <= 0:
        raise MusicJobRefused("timing_unknown", "Generate only after picture timing is known")
    length_ms = int(round(picture_duration_s * 1000))
    return {
        "prompt": prompt,
        "music_length_ms": length_ms,
        "force_instrumental": True,
        "output_format": REQUIRED_OUTPUT_FORMAT,
    }


def submit_music_job(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    take_key: str,
    model: str,
    payload: dict[str, Any],
    approved_digest: str,
    ctx: RunContext,
    metadata: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    user = db.get(User, owner_id, with_for_update={"key_share": True}, populate_existing=True)
    if db.get(PlanItem, item_id, with_for_update={"key_share": True}) is None:
        raise ValueError("Plan item not found")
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
            raise MusicJobRefused("take_conflict", "This take was approved for another request")
        return existing
    quote = quote_music_job(model, payload)
    if quote.approved_digest != approved_digest:
        raise MusicJobRefused("digest_mismatch", "The approval does not match this request")
    creator = require_generated_media_consent(user)
    operation = GeneratedMediaOperation(
        user_id=owner_id,
        plan_item_id=item_id,
        client_event_id=f"take:{take_key}",
        request_digest=approved_digest,
        request_metadata={**(metadata or {}), "payload": payload},
        capability="music",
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
                feature="generated_music",
                model=model,
                estimated_cost_usd=float(quote.estimate_usd),
                ctx=ctx,
                provider="fal",
                capability="music",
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
    except Exception as exc:  # noqa: BLE001
        refused = isinstance(exc, FalTransportError) and not exc.request_may_have_been_accepted
        log.warning(
            "fal_music_submit_failed",
            operation_id=str(operation_id),
            refused=refused,
            error_class=type(exc).__name__,
        )
    _keep_answer(
        operation_id,
        lambda db: _write_submit_answer(db, operation_id, submission, refused=refused),
    )
    operation = db.get(GeneratedMediaOperation, operation_id, populate_existing=True)
    if submission is not None and operation is not None:
        enqueue_poll(operation_id, attempt=0, countdown=POLL_DELAY_S)
    return _still_there(operation)


def poll_music_job(
    operation_id: uuid.UUID, *, attempt: int = 0, client: httpx.Client | None = None
) -> str:
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, operation_id)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        creator = _consented(db, operation)
    asking, charge = "status", Charge(operation.estimate_usd, is_estimate=True)
    if creator is None:
        return _close(operation, "consent_required", charge, attempt)
    try:
        status = fal_transport.status(creator, operation.fal_status_url, client=client)
        if status.state != "COMPLETED":
            return _ask_again(operation, attempt, charge)
        if status.error or status.error_type:
            free = status.error_type in UNBILLED_ERROR_TYPES
            return _close(operation, "provider_failed", FREE if free else charge, attempt)
        asking = "result"
        result = fal_transport.result(creator, operation.fal_response_url, client=client)
        charge = Charge(operation.estimate_usd)
        asking = "file"
        content = _download(creator, result, client)
    except (FalOutputTooLarge, UnusableInstrumental, UntrustedUrl) as exc:
        log.warning("fal_music_malformed", operation_id=str(operation_id), reason=str(exc))
        return _close(operation, "malformed_output", charge, attempt)
    except FalTransportError as exc:
        failure_code = _FINAL_ANSWERS[asking].get(exc.status_code)
        if asking == "file" and exc.timed_out:
            failure_code = "result_expired"
        gone = failure_code in _GONE
        if failure_code and (not gone or _is_gone(operation, asking)):
            return _close(operation, failure_code, charge, attempt)
        return _ask_again(operation, attempt, charge, countdown=_POLL_DELAY_AFTER_ERROR_S)
    with sync_session() as db:
        operation = _settle(db, operation, charge)
        if operation is None:
            return "skipped"
        operation.pending_content = content
        operation.original_sha256 = hashlib.sha256(content).hexdigest()
        operation.mime_type = "audio/mpeg"
        operation.expires_at = datetime.now(UTC) + _KEEP_BYTES
        transition(operation, "provider_complete")
        db.commit()
    enqueue_admission(operation_id)
    return "complete"


def admit_music_job(operation_id: uuid.UUID) -> str:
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
        db.commit()
        pending = operation.pending_content
        asked_ms = int(operation.request_metadata["payload"]["music_length_ms"])
        sha256 = operation.original_sha256
        owner_id, item_id = operation.user_id, operation.plan_item_id
    failure = None
    measured_payload: dict[str, Any] | None = None
    stored_path = None
    generation = None
    duration_s = None
    try:
        with tempfile.TemporaryDirectory(prefix="fal-music-") as directory:
            original = Path(directory) / "original.mp3"
            original.write_bytes(pending or b"")
            measured = check_instrumental_bytes(original, asked_duration_s=asked_ms / 1000)
            stored_path = f"generated/{owner_id}/{item_id}/{operation_id}/instrumental-{sha256}.mp3"
            metadata = storage.upload_local_file_immutable(str(original), stored_path, "audio/mpeg")
            generation = str(metadata.generation)
            measured_payload = {
                "duration_s": measured.duration_s,
                "sample_rate": measured.sample_rate,
                "channels": measured.channels,
                "tempo_bpm": measured.tempo_bpm,
                "beat_times_s": list(measured.beat_times_s),
                "peak": measured.peak,
            }
            duration_s = measured.duration_s
    except UnusableInstrumental as exc:
        failure = "malformed_output"
        log.warning("fal_music_malformed", operation_id=str(operation_id), reason=str(exc))
    except Exception as exc:  # noqa: BLE001
        failure = "storage_failed"
        log.warning(
            "fal_music_admission_failed",
            operation_id=str(operation_id),
            error_class=type(exc).__name__,
        )
    with sync_session() as db:
        operation = _locked(db, operation_id, missing_ok=True)
        if (
            operation is None
            or operation.state != "provider_complete"
            or _admission(operation).get("started_at") != claim
        ):
            return "superseded"
        if failure:
            if failure == "malformed_output":
                operation.pending_content = None
                transition(operation, "failed", failure_code=failure)
            else:
                operation.failure_code = failure
            db.commit()
            return failure
        instrumental = dict(operation.request_metadata.get("instrumental") or {})
        instrumental["measured"] = measured_payload
        operation.request_metadata = {**operation.request_metadata, "instrumental": instrumental}
        operation.original_path = stored_path
        operation.output_path = stored_path
        operation.output_generation = generation
        operation.duration_s = duration_s
        operation.content_sha256 = sha256
        operation.pending_content = None
        transition(operation, "ready")
        db.commit()
    return "ready"


def reconcile_music_jobs(db: Session, *, now: datetime) -> dict[str, int]:
    admission_tries = GeneratedMediaOperation.request_metadata["admission"]["tries"].as_integer()
    rows = db.execute(
        select(
            GeneratedMediaOperation.id,
            GeneratedMediaOperation.state,
            GeneratedMediaOperation.updated_at,
            admission_tries,
        )
        .where(
            GeneratedMediaOperation.capability == "music",
            GeneratedMediaOperation.updated_at < now - _IDLE,
            or_(
                GeneratedMediaOperation.state.in_(("pending", "submitting", "queued")),
                (GeneratedMediaOperation.state == "unknown")
                & GeneratedMediaOperation.provider_request_id.is_not(None),
                (GeneratedMediaOperation.state == "provider_complete")
                & (
                    (admission_tries.is_(None))
                    | (admission_tries < MAX_ADMISSION_TRIES)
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
            operation = _locked(db, operation_id, missing_ok=True)
            if operation is not None and _awaits_fal(operation):
                _send_next_poll(db, operation, countdown=0)
                counts["polled"] += 1
            db.commit()
        elif state == "provider_complete" and (tries or 0) < MAX_ADMISSION_TRIES:
            enqueue_admission(operation_id)
            counts["admitted"] += 1
        elif updated_at < now - _SUBMIT_LOST:
            counts[_give_up_submit(db, operation_id)] += 1
    return counts


def retry_music_admission(db: Session, operation: GeneratedMediaOperation) -> None:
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


def enqueue_poll(operation_id: uuid.UUID, *, attempt: int, countdown: int) -> None:
    from app.tasks.fal_music_jobs import poll_fal_music_job  # noqa: PLC0415

    _publish(poll_fal_music_job, [str(operation_id), attempt], countdown=countdown)


def enqueue_admission(operation_id: uuid.UUID) -> None:
    from app.tasks.fal_music_jobs import admit_fal_music_job  # noqa: PLC0415

    _publish(admit_fal_music_job, [str(operation_id)])


def _publish(task, args: list, **options) -> None:  # noqa: ANN001
    try:
        task.apply_async(args=args, **options)
    except Exception:  # noqa: BLE001
        log.warning("fal_music_dispatch_failed", task=task.name, operation_id=args[0])


def _ledger_key(operation_id: uuid.UUID) -> str:
    return f"fal-music:{operation_id}"


def _awaits_fal(operation: GeneratedMediaOperation) -> bool:
    return bool(
        operation.capability == "music"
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
        raise MusicJobRefused("operation_removed", "The edit this take was for is gone")
    return operation


def _still_there(operation: GeneratedMediaOperation | None) -> GeneratedMediaOperation:
    if operation is None:
        raise MusicJobRefused("operation_removed", "The edit this take was for is gone")
    return operation


def _book(
    db: Session, operation_id: uuid.UUID, charge: Decimal | None, *, request_id: str | None = None
) -> Decimal | None:
    return close_paid_call(
        db, _ledger_key(operation_id), cost_usd=charge, provider_request_id=request_id
    )


def _keep_answer(operation_id: uuid.UUID, write: Callable[[Session], None]) -> None:
    pauses = list(_WRITE_PAUSES_S)
    while True:
        try:
            with sync_session() as db:
                write(db)
                db.commit()
                return
        except SQLAlchemyError:
            if not pauses:
                raise
            time.sleep(pauses.pop(0))


def _write_submit_answer(
    db: Session, operation_id: uuid.UUID, submission: FalSubmission | None, *, refused: bool
) -> None:
    operation = _locked(db, operation_id, missing_ok=True)
    if submission is not None:
        if operation is None:
            from app.services.fal_video_jobs import queue_payload_deletion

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


def _download(
    creator: ConsentedCreator, result: dict[str, Any], client: httpx.Client | None
) -> bytes:
    audio = result.get("audio")
    if not isinstance(audio, dict) or not isinstance(audio.get("url"), str):
        raise UnusableInstrumental("the result names no audio")
    size = audio.get("file_size")
    if isinstance(size, int) and size > MAX_PROVIDER_AUDIO_BYTES:
        raise FalOutputTooLarge(f"fal reports {size} bytes")
    content = fal_transport.read_private_output(
        creator, audio["url"], client=client, max_bytes=MAX_PROVIDER_AUDIO_BYTES
    )
    # fal adds provenance data (C2PA) to the file and does not count it, so only less is a fault.
    if not content or (isinstance(size, int) and size > len(content)):
        raise UnusableInstrumental(f"fal reports {size} bytes and sent {len(content)}")
    return content


def _newest_poll(operation: GeneratedMediaOperation) -> int:
    return operation.request_metadata.get("newest_poll", 0)


def _send_next_poll(db: Session, operation: GeneratedMediaOperation, countdown: int) -> None:
    attempt = _newest_poll(operation) + 1
    operation.request_metadata = {**operation.request_metadata, "newest_poll": attempt}
    db.commit()
    enqueue_poll(operation.id, attempt=attempt, countdown=countdown)


def _ask_again(
    polled: GeneratedMediaOperation,
    attempt: int,
    charge: Charge,
    *,
    countdown: int | None = POLL_DELAY_S,
) -> str:
    if polled.created_at < datetime.now(UTC) - _GIVE_UP_AFTER:
        return _close(polled, "provider_outcome_unknown", charge, attempt)
    with sync_session() as db:
        operation = _locked(db, polled.id, missing_ok=True)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        return _wait(db, operation, attempt, countdown)


def _wait(
    db: Session, operation: GeneratedMediaOperation, attempt: int, countdown: int | None
) -> str:
    if attempt != operation.request_metadata.get("newest_poll", 0):
        db.commit()
        return "superseded"
    if operation.state == "unknown" or countdown is None:
        operation.updated_at = datetime.now(UTC)
        db.commit()
        return "waiting"
    if attempt + 1 >= MAX_POLL_ATTEMPTS:
        transition(operation, "unknown", failure_code="provider_outcome_unknown")
        db.commit()
        return "unknown"
    next_attempt = operation.request_metadata.get("newest_poll", 0) + 1
    operation.request_metadata = {**operation.request_metadata, "newest_poll": next_attempt}
    db.commit()
    enqueue_poll(operation.id, attempt=next_attempt, countdown=countdown)
    return "waiting"


def _settle(
    db: Session, polled: GeneratedMediaOperation, charge: Charge
) -> GeneratedMediaOperation | None:
    operation = _locked(db, polled.id, missing_ok=True)
    if operation is not None and not _awaits_fal(operation):
        return None
    booked = _book(db, polled.id, charge.usd, request_id=polled.provider_request_id)
    if operation is None:
        db.commit()
        return None
    operation.actual_usd = booked
    operation.request_metadata = {
        **operation.request_metadata,
        "actual_is_estimate": charge.is_estimate,
    }
    return operation


def _close(polled: GeneratedMediaOperation, failure_code: str, charge: Charge, attempt: int) -> str:
    with sync_session() as db:
        operation = _settle(db, polled, charge)
        if operation is None:
            return "skipped"
        transition(operation, "failed", failure_code=failure_code)
        db.commit()
        return operation.state


def _gone_since(operation: GeneratedMediaOperation) -> dict[str, str]:
    return operation.request_metadata.get("gone_since", {})


def _is_gone(operation: GeneratedMediaOperation, asking: str) -> bool:
    kept_for = timedelta(seconds=settings.fal_output_expiry_seconds)
    since = _gone_since(operation).get(asking)
    return bool(since and datetime.fromisoformat(since) < datetime.now(UTC) - kept_for)


def _admission(operation: GeneratedMediaOperation) -> dict[str, Any]:
    return operation.request_metadata.get("admission") or {}


def _try_running(operation: GeneratedMediaOperation) -> bool:
    started = _admission(operation).get("started_at")
    return bool(started) and datetime.fromisoformat(started) > datetime.now(UTC) - ADMISSION_LEASE


def _give_up_submit(db: Session, operation_id: uuid.UUID) -> str:
    operation = _locked(db, operation_id, missing_ok=True)
    if operation is None or operation.state not in {"pending", "submitting"}:
        db.commit()
        return "skipped"
    if hold_paid_call(db, _ledger_key(operation_id)) == "unknown":
        transition(operation, "unknown", failure_code="provider_outcome_unknown")
        outcome = "lost"
    else:
        _book(db, operation_id, None)
        transition(operation, "failed", failure_code="submit_abandoned")
        outcome = "abandoned"
    db.commit()
    return outcome
