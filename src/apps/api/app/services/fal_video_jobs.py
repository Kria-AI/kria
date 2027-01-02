"""Paid fal video jobs: one approved take is sent to fal once and its result is kept (KRI-1818).

A take is one ``GeneratedMediaOperation`` (capability ``video``) named by the creator's
``take_key``. ``TRANSITIONS`` lists its moves. Every failure mode and the outcome each must have
are listed in docs/pipelines/generated-media-fal.md.

Money: the ledger reserves the approved estimate before fal is called. Only proof that fal charged
nothing releases it; anything unclear stays counted at the estimate. A charge commits with the row
it paid for. Nothing here sends a paid submit twice. A failed or unknown take needs a new
``take_key`` and a new approval. The row is what remembers a key, so a caller must never mint one
twice: after the post is deleted, a repeated key would pay again.

Image-to-video starts and ends on two stored frames (`frame_inputs`). The approval names their
pixels. fal gets private uploads of the bytes that were checked, made before the submit.

A change of the creator's own footage starts from one stored piece of it (`clip_inputs`), under the
notice that says so.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_UP, Decimal
from pathlib import Path
from typing import Any, NamedTuple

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
from app.models import (
    FalRequestDeletion,
    GeneratedMediaOperation,
    PlanItem,
    PlanItemAsset,
    User,
)
from app.pipeline.canvas import LANDSCAPE, PORTRAIT
from app.pipeline.generated_clip import UnusableClip, check_provider_clip, make_phone_copy
from app.pipeline.scene_doc import SCENE_FPS
from app.services import fal_transport, shot_pieces, transition_checks, visual_checks
from app.services.ai_cost_control import (
    PaidCallRequest,
    close_paid_call,
    hold_paid_call,
    mark_paid_call_started,
    reserve_paid_call,
)
from app.services.clip_inputs import ClipInput, ClipRefused, load_clip
from app.services.effect_routing import HAPPY_WAN_EDIT, HAPPY_WAN_I2V, HAPPY_WAN_PRIME_T2V
from app.services.fal_transport import (
    FalOutputTooLarge,
    FalSubmission,
    FalTransportError,
    UntrustedUrl,
)
from app.services.frame_inputs import FrameInput, FrameInputs, FrameRefused, load_frame
from app.services.generated_media import get_generated_operation, owned_item
from app.services.generated_media_consent import (
    ConsentedCreator,
    has_accepted_current_notice,
    require_footage_consent,
    require_generated_media_consent,
)
from app.services.generated_scenes import (
    add_scene_visual,
    enqueue_poster,
    inspect_full_screen_video,
    scene_video_path,
    store_verified_video,
)
from app.services.job_storage_paths import project_media_reference_lock_key
from app.services.visual_pool_capacity import (
    VISUALS_FULL,
    VisualsFull,
    has_room_sync,
    require_room_sync,
)

log = structlog.get_logger()

# List price in USD per second asked for, by resolution, from
# https://fal.ai/models/alibaba/happy-wan/prime/text-to-video on 2026-12-18. Until 2027-01-14 fal
# charges half of it, and we book all of it. A row settles at its own estimate, so a new price only
# needs a new version. Image-to-video is $0.10 on its own page, read 2026-12-25. That page names the
# same half-price offer without saying whether $0.10 is before it, so read it again once it ends.
USD_PER_SECOND = {
    HAPPY_WAN_PRIME_T2V: {"720p": Decimal("0.14")},
    HAPPY_WAN_I2V: {"720p": Decimal("0.10")},
    # $0.10 for each second of the source and each second of the output, read 2026-12-29.
    HAPPY_WAN_EDIT: {"720p": Decimal("0.20")},
}
CURRENT_PRICE_VERSION = {
    HAPPY_WAN_PRIME_T2V: "fal-list-2026-12-18.v1",
    HAPPY_WAN_I2V: "fal-list-2026-12-25.v1",
    HAPPY_WAN_EDIT: "fal-list-2026-12-29.v1",
}
# The phone's copy, by the shape asked for.
_CANVASES = {"9:16": PORTRAIT, "16:9": LANDSCAPE}
_ASPECT_RATIOS = {  # any other model: 9:16 only
    HAPPY_WAN_PRIME_T2V: ("9:16", "16:9"),
    HAPPY_WAN_I2V: ("9:16", "16:9"),
    HAPPY_WAN_EDIT: ("9:16", "16:9"),
}
# The lengths the tested two-frame prompts use. Text-to-video is limited by its price alone.
_TWO_FRAME_SECONDS = (2, 3)
FRAME_ASPECT_TOLERANCE = 0.08
# Every request states all of these, so no price depends on a default fal may change.
PAYLOAD_FIELDS = frozenset({"prompt", "duration", "resolution", "aspect_ratio", "audio"})
# Approved and kept, never sent: this model takes both from the clip it changes.
_NOT_SENT = {HAPPY_WAN_EDIT: frozenset({"duration", "aspect_ratio"})}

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
# limit, an outage) says nothing about the job, so it is asked again. So is a `_GONE` answer until
# fal has given it for long enough (`_is_gone`).
_FINAL_ANSWERS = {
    "status": {404: "provider_request_missing"},
    "result": {
        200: "malformed_output",  # not an object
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
# A finished clip must be `ready` within 15 s. Looking costs up to one delay of it, so these stay
# short for the 12 minutes a healthy job can take. After that reconcile asks every 5 minutes.
POLL_DELAY_S = 4
_POLL_DELAY_AFTER_ERROR_S = 8
# The small worker asks fal, and behind a dozen previews its turn came up to 2.5 minutes late.
_POLL_IS_LATE = timedelta(seconds=12)
_LATE_AT_A_TIME = 2
MAX_POLL_ATTEMPTS = 180
# fal deletes output after an hour, so a result nobody could read for a day is gone.
_GIVE_UP_AFTER = timedelta(hours=24)
# A row that has not moved for this long may have lost its worker. Asking again is harmless.
_IDLE = timedelta(minutes=3)
_SUBMIT_LOST = timedelta(minutes=5)
# Two uploads (or one piece of footage) and their links together stay far below `_SUBMIT_LOST`.
_FRAME_UPLOAD_S = 45.0
_UPLOADS_AT_ONCE = 4
_WRITE_PAUSES_S = (0.2, 1, 3)
# Longer than `fal_transport.ANSWER_DEADLINE_S` and the retries that write the answer down.
CANCEL_LEASE = timedelta(seconds=30)
# How long kept bytes wait, from their arrival or the creator's last retry.
_KEEP_BYTES = timedelta(hours=24)
MAX_ADMISSION_TRIES = 3  # then only the creator's retry wakes the render worker
# Past the admission task's hard time limit, the claim belongs to a worker that died.
ADMISSION_LEASE = timedelta(seconds=300)
_STORAGE_TIMEOUT_S = 5
_LOCK_WAIT_S = 10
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
    # What fal is asked for, without its price: the same inputs name the same clip.
    input_digest: str


def quote_video_job(
    model: str,
    payload: dict[str, Any],
    frames: FrameInputs | None = None,
    source: ClipInput | None = None,
    reference: FrameInput | tuple[FrameInput, ...] | None = None,
) -> VideoQuote:
    """The price and the digest a creator's tap approves. Refuses what has no known price.

    Image-to-video needs ``frames``, a change of footage its ``source``. ``reference``: a picture
    the changed footage has to look like, or several in the order the prompt numbers them. They cost
    nothing. ``payload`` holds no link.
    """
    rate = USD_PER_SECOND.get(model, {}).get(str(payload.get("resolution")))
    seconds, prompt = payload.get("duration"), payload.get("prompt")
    if (
        rate is None
        or set(payload) != PAYLOAD_FIELDS
        or type(seconds) not in ((int, float) if source is not None else (int,))
        or seconds <= 0
        or payload["audio"] is not False
        or payload["aspect_ratio"] not in _ASPECT_RATIOS.get(model, ("9:16",))
        or not isinstance(prompt, str)
        or not prompt.strip()
        or (frames is not None) != (model == HAPPY_WAN_I2V)
        or (frames is not None and seconds not in _TWO_FRAME_SECONDS)
        or (source is not None) != (model == HAPPY_WAN_EDIT)
        or (source is not None and (not _sellable(seconds) or seconds != source.seconds))
        or (reference is not None and source is None)
    ):
        raise VideoJobRefused("unpriced", "This is not a request we have a price for")
    asked = {"model": model, "payload": payload}
    if frames is not None:
        canvas = _CANVASES[payload["aspect_ratio"]]
        for frame in (frames.start, frames.end):
            if (
                abs(frame.width / frame.height / (canvas.width / canvas.height) - 1)
                > FRAME_ASPECT_TOLERANCE
            ):
                raise VideoJobRefused("frame_aspect", "A frame does not have the clip's shape")
        asked["frames"] = frames.identity()
    if source is not None:
        asked["source"] = source.identity()
    if reference is not None:
        several = isinstance(reference, tuple)
        asked["reference"] = (
            [one.identity() for one in reference] if several else reference.identity()
        )
    price_version = CURRENT_PRICE_VERSION[model]
    estimate = usd(rate, seconds)
    if estimate > Decimal(str(settings.ai_fal_max_request_usd)):
        raise VideoJobRefused("over_request_ceiling", "This request costs more than one job may")
    approved = {**asked, "price_version": price_version, "estimate_usd": str(estimate)}
    return VideoQuote(price_version, estimate, _digest(approved), _digest(asked))


def _sellable(seconds: float) -> bool:
    """A change of footage is sold by the frame, from two seconds on."""
    frames = seconds * shot_pieces.SENT_FPS
    whole = abs(frames - round(frames)) < 1e-6
    return whole and shot_pieces.SHORTEST_S <= seconds <= shot_pieces.LONGEST_S


def usd(rate: Decimal, seconds: float) -> Decimal:
    """Whole seconds as they always were, and part of one rounded up to a hundredth of a cent."""
    if seconds == int(seconds):
        return rate * int(seconds)
    return (rate * Decimal(str(seconds))).quantize(Decimal("0.0001"), ROUND_UP)


def _digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def find_take(db: Session, *, owner_id: uuid.UUID, take_key: str) -> GeneratedMediaOperation | None:
    return db.scalar(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.take_key == take_key,
        )
    )


def find_admitted_take(
    db: Session, *, owner_id: uuid.UUID, item_id: uuid.UUID, input_digest: str
) -> GeneratedMediaOperation | None:
    """The newest finished clip of this post made from exactly these inputs
    (`VideoQuote.input_digest`), so that using it again costs nothing. Its Visual still exists."""
    return db.scalar(
        select(GeneratedMediaOperation)
        .join(PlanItemAsset, PlanItemAsset.id == GeneratedMediaOperation.asset_id)
        .where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.capability == "video",
            GeneratedMediaOperation.state == "ready",
            GeneratedMediaOperation.request_metadata["input_digest"].astext == input_digest,
            PlanItemAsset.status == "ready",
        )
        .order_by(GeneratedMediaOperation.created_at.desc())
        .limit(1)
    )


class Charge(NamedTuple):
    usd: Decimal | None  # None: nothing
    is_estimate: bool = False


FREE = Charge(None)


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
    metadata: dict[str, Any] | None = None,
    frames: FrameInputs | None = None,
    source: ClipInput | None = None,
    reference: FrameInput | tuple[FrameInput, ...] | None = None,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    """Send one approved take to fal, or return the take this key already names. ``metadata`` is
    the caller's own note on the row. With ``frames`` or a ``source`` it can take over a minute:
    they are uploaded first.

    Never repeat a ``take_key``, not even after its post was deleted. A request refused before the
    ledger raises and adds no row. After that the outcome is on the row, unless the edit was
    deleted meanwhile (``operation_removed``).
    """
    needs_files, files = frames is not None or source is not None, None
    if needs_files and find_take(db, owner_id=owner_id, take_key=take_key) is None:
        _check_approval(quote_video_job(model, payload, frames, source, reference), approved_digest)
        db.commit()  # reading storage holds no connection
        files = _load_files(owner_id, item_id, frames, source, reference)
    # `app.db_locks`: the user before the post. ``key_share`` lets foreign-key checks through.
    user = db.get(User, owner_id, with_for_update={"key_share": True}, populate_existing=True)
    if db.get(PlanItem, item_id, with_for_update={"key_share": True}) is None:
        raise ValueError("Plan item not found")
    owned_item(db, owner_id, item_id)
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fal-take:{owner_id}:{take_key}"},
    )
    existing = find_take(db, owner_id=owner_id, take_key=take_key)
    if existing is not None:
        db.commit()
        if (existing.plan_item_id, existing.approved_digest) != (item_id, approved_digest):
            raise VideoJobRefused("take_conflict", "This take was approved for another request")
        return existing
    quote = quote_video_job(model, payload, frames, source, reference)
    _check_approval(quote, approved_digest)
    if needs_files and files is None:  # deleted since we looked
        raise VideoJobRefused("operation_removed", "The edit this take was for is gone")
    # Row 45: only the newer notices say that a piece of footage is sent, and how long it may be.
    creator = (
        require_generated_media_consent(user)
        if source is None
        else require_footage_consent(user, source.seconds)
    )
    if not has_room_sync(db, item_id):
        raise VisualsFull()
    operation = GeneratedMediaOperation(
        user_id=owner_id,
        plan_item_id=item_id,
        client_event_id=f"take:{take_key}",
        request_digest=approved_digest,
        request_metadata={
            **(metadata or {}),
            "payload": payload,
            "input_digest": quote.input_digest,
            **({"frames": frames.as_json()} if frames is not None else {}),
            **({"source": source.as_json()} if source is not None else {}),
            # Of several, each shot keeps its own (`visual_shared.py`).
            **({"reference": asdict(reference)} if isinstance(reference, FrameInput) else {}),
        },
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
    links: dict[str, Any] = {}
    if files is not None:
        db.commit()  # `operation.id` opened a transaction, and an upload is slow
        try:
            links = _upload_files(creator, files, client)
        except Exception as exc:  # noqa: BLE001 - whatever failed, nothing was submitted
            log.warning(
                "fal_video_upload_failed",
                operation_id=str(operation_id),
                error_class=type(exc).__name__,
                status_code=getattr(exc, "status_code", None),
            )
            return _end_unsent(db, operation_id, failure_code="upload_failed")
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

    unsent = _NOT_SENT.get(model, frozenset())
    request = {key: value for key, value in payload.items() if key not in unsent} | links
    submission, refused = None, False
    try:
        submission = fal_transport.submit(creator, model, request, client=client)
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
    _keep_answer(
        operation_id,
        lambda db: _write_submit_answer(db, operation_id, submission, refused=refused),
    )
    operation = db.get(GeneratedMediaOperation, operation_id, populate_existing=True)
    if submission is not None and operation is not None:
        enqueue_poll(operation_id, attempt=0, countdown=POLL_DELAY_S)
    return _still_there(operation)


def _check_approval(quote: VideoQuote, approved_digest: str) -> None:
    if quote.approved_digest != approved_digest:
        raise VideoJobRefused("digest_mismatch", "The approval does not match this request")


_REFERENCES = "reference_image_urls"


class _File(NamedTuple):
    name: str
    mime: str
    content: bytes


def _load_files(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    frames: FrameInputs | None,
    source: ClipInput | None,
    reference: FrameInput | tuple[FrameInput, ...] | None,
) -> dict[str, _File]:
    """The checked bytes by the field of the request that gets their link, pictures numbered."""
    files: dict[str, _File] = {}
    pictures = (reference,) if isinstance(reference, FrameInput) else reference or ()
    try:
        if frames is not None:
            for field, frame in (
                ("start_image_url", frames.start),
                ("end_image_url", frames.end),
            ):
                files[field] = _File("frame.png", "image/png", load_frame(owner_id, item_id, frame))
        if source is not None:
            files["video_url"] = _File(
                "clip.mp4", "video/mp4", load_clip(owner_id, item_id, source)
            )
        for n, picture in enumerate(pictures):
            content = load_frame(owner_id, item_id, picture)
            files[f"{_REFERENCES}:{n}"] = _File("reference.png", "image/png", content)
    except (FrameRefused, ClipRefused) as exc:
        raise VideoJobRefused(exc.code, str(exc)) from exc
    return files


def _upload_files(
    creator: ConsentedCreator, files: dict[str, _File], client: httpx.Client | None
) -> dict[str, Any]:
    """Private uploads, each named by a signed link that the model's own servers can open."""

    def upload(file: _File) -> str:
        return fal_transport.upload_input(
            creator, *file, deadline_s=_FRAME_UPLOAD_S, client=client
        ).file_url

    with ThreadPoolExecutor(max_workers=_UPLOADS_AT_ONCE) as pool:
        uploaded = dict(zip(files, pool.map(upload, files.values()), strict=True))
    pictures = [link for field, link in uploaded.items() if field.startswith(_REFERENCES)]
    links: dict[str, Any] = {
        field: link for field, link in uploaded.items() if not field.startswith(_REFERENCES)
    }
    return links | ({_REFERENCES: pictures} if pictures else {})


def _keep_answer(operation_id: uuid.UUID, write: Callable[[Session], None]) -> None:
    """Only this process knows what fal answered, so one database error must not lose it."""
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
            log.warning("fal_video_write_retried", operation_id=str(operation_id))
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
    db: Session,
    operation_id: uuid.UUID,
    refusal: TerminalError | None = None,
    *,
    failure_code: str = "budget_unavailable",
) -> GeneratedMediaOperation:
    """No job was submitted: free the reservation, and end the take if nobody has yet."""
    operation = _locked(db, operation_id, missing_ok=True)
    _book(db, operation_id, None)
    if operation is not None and operation.state in {"pending", "submitting"}:
        if failure_code == "budget_unavailable":
            operation.request_metadata = {
                **operation.request_metadata,
                "ledger_refusal": {
                    "scope": getattr(refusal, "scope", None),
                    "reason": getattr(refusal, "reason", type(refusal).__name__),
                },
            }
        transition(operation, "failed", failure_code=failure_code)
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
    """Ask fal to drop a job it still has. Unless fal removed it, the job goes on waiting and a poll
    settles it.

    The row says that fal is being asked, and until when. Until then a second cancel is refused,
    and a poll does not close the job without a result, because fal may be about to say it was
    free. No lock or connection is held meanwhile. If this process dies, the time runs out and the
    ask without an answer says that fal may have acted.
    """
    get_generated_operation(db, operation_id, owner_id=owner_id, item_id=item_id)
    creator = require_generated_media_consent(db.get_one(User, owner_id, populate_existing=True))
    operation = _locked(db, operation_id)
    if not _awaits_fal(operation):
        db.commit()
        raise VideoJobRefused("not_cancellable", "fal is not working on this clip")
    if _cancel_running(operation):
        db.commit()
        raise VideoJobRefused("cancel_pending", "This clip is already being cancelled")
    ask, until = uuid.uuid4().hex, datetime.now(UTC) + CANCEL_LEASE
    _note_cancel(operation, ask, {"until": until.isoformat()})
    cancel_url, request_id = operation.fal_cancel_url, operation.provider_request_id
    db.commit()
    try:
        answer = fal_transport.cancel(creator, cancel_url, client=client)
    except FalTransportError:
        answer = "unavailable"
    _keep_answer(
        operation_id,
        lambda db: _write_cancel_answer(db, operation_id, request_id, ask, answer),
    )
    if answer == "unavailable":
        raise VideoJobRefused("cancel_unavailable", "The clip could not be cancelled")
    return _still_there(db.get(GeneratedMediaOperation, operation_id, populate_existing=True))


def _write_cancel_answer(
    db: Session, operation_id: uuid.UUID, request_id: str, ask: str, answer: str
) -> None:
    """A poll that closed the job once the lease ran out has booked it, and that stays."""
    operation = _locked(db, operation_id, missing_ok=True)
    if operation is not None:
        if not _awaits_fal(operation):
            return
        _note_cancel(operation, ask, {"answer": answer})
    if answer == "removed":
        _book(db, operation_id, None, request_id=request_id)
        if operation is not None:
            transition(operation, "cancelled")


def _note_cancel(operation: GeneratedMediaOperation, ask: str, note: dict[str, str]) -> None:
    """Each ask keeps its own answer, so none can replace another."""
    cancels = {**operation.request_metadata.get("cancels", {}), ask: note}
    operation.request_metadata = {**operation.request_metadata, "cancels": cancels}


def _cancel_running(operation: GeneratedMediaOperation) -> bool:
    now = datetime.now(UTC)
    notes = operation.request_metadata.get("cancels", {}).values()
    return any("until" in note and datetime.fromisoformat(note["until"]) > now for note in notes)


def _may_be_stopped(operation: GeneratedMediaOperation) -> bool:
    """An ask nobody read an answer to counts."""
    notes = operation.request_metadata.get("cancels", {}).values()
    return any(note.get("answer") not in {"already_completed", "not_found"} for note in notes)


def poll_video_job(
    operation_id: uuid.UUID, *, attempt: int = 0, client: httpx.Client | None = None
) -> str:
    """One poll. Keeps and books a finished job. Returns what it did."""
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, operation_id)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        creator = _consented(db, operation)
    asking, charge = "status", Charge(operation.estimate_usd, is_estimate=True)
    if creator is None:
        # The creator no longer accepts the current notice: touch fal only to erase.
        return _close(operation, "consent_required", charge, attempt, erase_at_provider=True)
    try:
        status = fal_transport.status(creator, operation.fal_status_url, client=client)
        if status.state != "COMPLETED":
            return _ask_again(operation, attempt, charge, gone_since={})
        if status.error or status.error_type:
            free = status.error_type in UNBILLED_ERROR_TYPES
            log.warning(
                "fal_video_job_failed",
                operation_id=str(operation_id),
                error_type=status.error_type,
                billed_as_estimate=not free,
            )
            return _close(operation, "provider_failed", FREE if free else charge, attempt)
        asking = "result"
        result = fal_transport.result(creator, operation.fal_response_url, client=client)
        facts = _result_facts(result)
        # fal bills the seconds we asked for, whatever length it reports.
        charge = Charge(operation.estimate_usd)
        asking = "file"
        content = _download(creator, result, client)
    except (FalOutputTooLarge, UnusableClip, UntrustedUrl) as exc:
        log.warning("fal_video_malformed", operation_id=str(operation_id), reason=str(exc))
        return _close(operation, "malformed_output", charge, attempt)
    except FalTransportError as exc:
        failure_code = _FINAL_ANSWERS[asking].get(exc.status_code)
        # A file that does not arrive in time ends like one that is gone. Each try holds a slot for
        # most of a minute, so the next is left to reconcile, which comes every 5 minutes.
        slow_file = asking == "file" and exc.timed_out
        if slow_file:
            failure_code = "result_expired"
        if failure_code == "provider_failed" and exc.unbilled:
            charge = FREE
        gone = failure_code in _GONE
        if failure_code and (not gone or _is_gone(operation, asking)):
            return _close(operation, failure_code, charge, attempt)
        since = {asking: datetime.now(UTC).isoformat(), **_gone_since(operation)}
        return _ask_again(
            operation,
            attempt,
            charge,
            countdown=None if slow_file else _POLL_DELAY_AFTER_ERROR_S,
            gone_since=since if gone else None,
        )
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


def _gone_since(operation: GeneratedMediaOperation) -> dict[str, str]:
    """When fal first called the job (`status`), its result or its file gone, since it was last
    known to work on the job."""
    return operation.request_metadata.get("gone_since", {})


def _is_gone(operation: GeneratedMediaOperation, asking: str) -> bool:
    """One such answer can be wrong, however late the job finishes. But fal keeps an output for the
    expiry we asked for, and it was made before the first one. A cancel also explains a job that fal
    does not know."""
    kept_for = timedelta(seconds=settings.fal_output_expiry_seconds)
    since = _gone_since(operation).get(asking)
    expired = since and datetime.fromisoformat(since) < datetime.now(UTC) - kept_for
    return bool(expired) or (asking == "status" and _may_be_stopped(operation))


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
    # fal adds provenance data (C2PA) to the file and does not count it, so only less is a fault.
    if not content or (isinstance(size, int) and size > len(content)):
        raise UnusableClip(f"fal reports {size} bytes and sent {len(content)}")
    return content


def _ask_again(
    polled: GeneratedMediaOperation,
    attempt: int,
    charge: Charge,
    *,
    countdown: int | None = POLL_DELAY_S,
    gone_since: dict[str, str] | None = None,
) -> str:
    if polled.created_at < datetime.now(UTC) - _GIVE_UP_AFTER:
        return _close(polled, "provider_outcome_unknown", charge, attempt)
    with sync_session() as db:
        operation = _locked(db, polled.id, missing_ok=True)
        if operation is None or not _awaits_fal(operation):
            return "skipped"
        if gone_since is not None and gone_since != _gone_since(operation):
            operation.request_metadata = {**operation.request_metadata, "gone_since": gone_since}
        return _wait(db, operation, attempt, countdown)


def _wait(
    db: Session, operation: GeneratedMediaOperation, attempt: int, countdown: int | None
) -> str:
    """Only the newest poll sends the next one, so a late or repeated message never starts a second
    chain. It may still read a result: in a slow queue every message can be a late one. Without a
    ``countdown`` the next one is left to reconcile."""
    if attempt != _newest_poll(operation):
        db.commit()
        return "superseded"
    if operation.state == "unknown" or countdown is None:
        operation.updated_at = func.now()
        db.commit()
        return "waiting"  # reconcile asks again
    if attempt + 1 >= MAX_POLL_ATTEMPTS:
        transition(operation, "unknown", failure_code="provider_outcome_unknown")
        db.commit()
        return "unknown"
    _send_next_poll(db, operation, countdown)
    return "waiting"


def _newest_poll(operation: GeneratedMediaOperation) -> int:
    return operation.request_metadata.get("newest_poll", 0)


def _send_next_poll(db: Session, operation: GeneratedMediaOperation, countdown: int) -> None:
    attempt = _newest_poll(operation) + 1
    operation.request_metadata = {**operation.request_metadata, "newest_poll": attempt}
    db.commit()
    enqueue_poll(operation.id, attempt=attempt, countdown=countdown)


def poll_late_ones(db: Session, waiting: Iterable[GeneratedMediaOperation]) -> None:
    """Asks fal now, beside the caller, about jobs whose next poll is stuck in the queue. For a
    creator who is watching: her app reads every few seconds. Each call starts a few, and the poll
    in the queue is then an old one. Commits."""
    started = 0
    for take in sorted(waiting, key=lambda row: row.updated_at):
        if started == _LATE_AT_A_TIME or not _is_late(take):
            continue
        operation = _locked(db, take.id, missing_ok=True)
        if operation is None or not _is_late(operation):  # another read was first
            db.rollback()
            continue
        attempt = _newest_poll(operation) + 1
        operation.request_metadata = {**operation.request_metadata, "newest_poll": attempt}
        db.commit()
        beside(take.id, attempt)
        started += 1


def _is_late(operation: GeneratedMediaOperation) -> bool:
    return (
        operation.state == "queued"
        and _awaits_fal(operation)
        and operation.updated_at < datetime.now(UTC) - _POLL_IS_LATE
    )


def beside(operation_id: uuid.UUID, attempt: int) -> None:
    """If this thread is lost, the next read or reconcile asks again."""
    threading.Thread(
        target=poll_video_job, args=(operation_id,), kwargs={"attempt": attempt}, daemon=True
    ).start()


def _settle(
    db: Session, polled: GeneratedMediaOperation, charge: Charge
) -> GeneratedMediaOperation | None:
    """Book what fal's answer cost, and return the row that waits for it. None when another poll
    was first, or when the post is gone, which does not undo the charge."""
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


def _close(
    polled: GeneratedMediaOperation,
    failure_code: str,
    charge: Charge,
    attempt: int,
    *,
    erase_at_provider: bool = False,
) -> str:
    """End a job without a result, unless a cancel may be about to learn that it was free."""
    with sync_session() as db:
        operation = _locked(db, polled.id, missing_ok=True)
        if operation is None and failure_code == "provider_request_missing":
            return "skipped"  # the estimate stays counted unless a cancel removed the job
        if operation is not None and _awaits_fal(operation) and _cancel_running(operation):
            return _wait(db, operation, attempt, POLL_DELAY_S)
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
    failure = None
    try:
        with tempfile.TemporaryDirectory(prefix="fal-video-") as directory:
            original = Path(directory) / "original.mp4"
            original.write_bytes(operation.pending_content)
            check_provider_clip(original, operation.request_metadata["payload"]["duration"])
            if "shared" in operation.request_metadata:
                from app.services import visual_shared  # noqa: PLC0415

                stored = visual_shared.store(operation, claim, original)
            else:
                stored = _store(operation, claim, original)
            if stored:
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
    return _end_try(operation, claim, failure)


def _store(operation: GeneratedMediaOperation, claim: str, original: Path) -> bool:
    """False when the take moved on meanwhile."""
    owner_id, item_id = operation.user_id, operation.plan_item_id
    part = shot_pieces.piece_of(operation)  # of a long shot: only the joined clip is a Visual
    with sync_session() as db:
        if part is None and not has_room_sync(db, item_id):
            raise VisualsFull()
    copy = original.with_name("copy.mp4")
    # KRI-1827: an effect on a cut needs a copy of an exact length (`cut_effects.boundary_frames`).
    frames = (operation.request_metadata.get("effect_group") or {}).get("frames")
    if operation.model == HAPPY_WAN_EDIT:  # it answers up to 3 frames short of what it was sent
        frames = math.ceil(operation.request_metadata["payload"]["duration"] * SCENE_FPS - 1e-6)
    canvas = _CANVASES[operation.request_metadata["payload"]["aspect_ratio"]]
    make_phone_copy(original, copy, canvas, **({"frames": frames} if frames else {}))
    video = inspect_full_screen_video(copy, canvas)
    looked_at = {
        **transition_checks.inspection(operation, original, copy),
        **visual_checks.look(operation, copy),
    }
    copy_path = scene_video_path(owner_id, item_id, operation.id, video.sha256)
    original_path = f"{_folder(operation)}original-{operation.original_sha256}.mp4"
    store_verified_video(original, original_path, sha256=operation.original_sha256)
    metadata = store_verified_video(copy, copy_path, sha256=video.sha256)
    with sync_session() as db:
        _lock_for_a_visual(db, owner_id, item_id)
        if part is None:
            require_room_sync(db, item_id)
        operation = _locked(db, operation.id, missing_ok=True)
        if (
            operation is None
            or operation.state != "provider_complete"
            or _admission(operation).get("started_at") != claim
        ):
            return False
        if part is None:
            quote = (operation.request_metadata.get("cutaway") or {}).get("quote", "")
            add_scene_visual(db, operation, video, metadata, prompt="", title=quote, cutaway=True)
        else:
            operation.output_path = metadata.path
            operation.output_generation = str(metadata.generation)
            operation.content_sha256 = video.sha256
            operation.duration_s = video.duration_s
        operation.original_path = original_path
        operation.pending_content = None
        operation.request_metadata = {**operation.request_metadata, **looked_at}
        transition(operation, "ready")
        asset_id = operation.asset_id
        db.commit()
        if visual_checks.remake_is_due(operation):
            visual_checks.enqueue_remake(operation)
        elif part is not None:
            shot_pieces.settled(operation)
    if asset_id is not None:
        enqueue_poster(asset_id)
    return True


def _lock_for_a_visual(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> None:
    """Take every lock a new Visual needs, or none of them. Other requests take these in different
    orders, so a wait for one while holding another could deadlock."""
    media_lock = project_media_reference_lock_key(owner_id)
    give_up_at = time.monotonic() + _LOCK_WAIT_S
    while time.monotonic() < give_up_at:
        try:
            db.get(
                User, owner_id, with_for_update={"read": True, "key_share": True, "nowait": True}
            )
            db.get(PlanItem, item_id, with_for_update={"nowait": True})
            if db.scalar(select(func.pg_try_advisory_xact_lock(media_lock))):
                return
        except OperationalError as exc:
            if getattr(exc.orig, "pgcode", None) != "55P03":  # a locked row
                raise
        db.rollback()
        time.sleep(0.1)
    raise TimeoutError("the creator, her post or her media lock stayed taken")


def _end_try(tried: GeneratedMediaOperation, claim: str, failure: str | None) -> str:
    """Delete what the tries without a Visual stored, then write down why this one ended.

    Files are named by their content, so two tries of one take share them. A `ready` take or a
    newer try keeps them.
    """
    with sync_session() as db:
        operation = _locked(db, tried.id, missing_ok=True)
        if operation is not None and (
            operation.state == "ready" or _admission(operation).get("started_at") != claim
        ):
            return "superseded"
        _delete_files(tried)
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


def _folder(operation: GeneratedMediaOperation) -> str:
    """Holds this take's files and nothing else."""
    path = scene_video_path(operation.user_id, operation.plan_item_id, operation.id, sha256="")
    return f"{path.rpartition('/')[0]}/"


def _delete_files(operation: GeneratedMediaOperation) -> bool:
    folder = _folder(operation)
    gone = storage.delete_prefix_verified(folder, timeout_s=_STORAGE_TIMEOUT_S).status
    if gone != "verified_empty":
        log.warning("fal_video_files_kept", operation_id=str(operation.id), status=gone)
    return gone == "verified_empty"


def _delete_files_of_failed_takes(db: Session, *, now: datetime) -> int:
    """`admission` says that a try began, so files may exist. It goes once they are known to be
    gone, which a dead worker or a storage error can put off."""
    rows = db.scalars(
        select(GeneratedMediaOperation)
        .where(
            GeneratedMediaOperation.capability == "video",
            GeneratedMediaOperation.state == "failed",
            GeneratedMediaOperation.request_metadata.has_key("admission"),
            GeneratedMediaOperation.updated_at < now - _IDLE,
        )
        .order_by(GeneratedMediaOperation.updated_at)
        .limit(10)
    ).all()
    db.commit()
    deleted = 0
    for row in rows:
        gone = not _try_running(row) and _delete_files(row)
        operation = _locked(db, row.id, missing_ok=True)
        if operation is not None:
            operation.updated_at = func.now()  # the others get their turn
            if gone:
                metadata = dict(operation.request_metadata)
                metadata.pop("admission", None)
                operation.request_metadata = metadata
        db.commit()
        deleted += gone
    return deleted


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
            operation = _locked(db, operation_id, missing_ok=True)
            if operation is not None and _awaits_fal(operation):
                _send_next_poll(db, operation, countdown=0)
                counts["polled"] += 1
            db.commit()
        elif state == "provider_complete" and tries < MAX_ADMISSION_TRIES:
            enqueue_admission(operation_id)
            counts["admitted"] += 1
        elif state == "provider_complete":
            _offer_retry_after_a_killed_try(db, operation_id)
        elif updated_at < now - _SUBMIT_LOST:
            counts[_give_up_submit(db, operation_id)] += 1
    return {**counts, "files_deleted": _delete_files_of_failed_takes(db, now=now)}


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
    """For a row that stays, or never held the id. Deleting a row queues its own (0145)."""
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
            except (FalTransportError, ValueError) as exc:  # ValueError: not a fal request id
                log.warning(
                    "fal_payload_deletion_retry",
                    request_id=row.request_id,
                    attempts=row.attempts,
                    status_code=getattr(exc, "status_code", None),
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
