"""The picture of a change on the creator's own shot, before a clip of it is made.

A creator's app asks for the preview of an idea (`visual_ideas.py`) or an ask (`visual_asks.py`),
which share their id. The first call starts it, a worker draws it with `draw`, and later calls read
it. What it was drawn from, and why there is none, stays in ``thread.state["visual_previews"]``.
`visual_asks.make` sends it along with the footage when the creator saw it.

It is paid from the budget of the ideas. The failure list is rows W1 to W12 of
docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import io
import tempfile
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from PIL import Image
from sqlalchemy.orm import Session

from app.agents._runtime import (
    CostControlUnavailableError,
    ProviderOutcomeUnknownError,
    RunContext,
)
from app.agents.model_registry import IMAGE_MODEL
from app.config import settings
from app.database import sync_session
from app.models import CreationThread, User
from app.services import transitions, visual_stills
from app.services.ai_cost_control import (
    PaidCallRequest,
    mark_paid_call_started,
    mark_paid_call_unknown,
    release_paid_call,
    reserve_paid_call,
    settle_paid_call_cost,
)
from app.services.frame_inputs import FrameInput, load_frame, store_frame
from app.services.generated_asset_contracts import ImageRequest
from app.services.generated_media_consent import (
    has_accepted_current_notice,
    require_generated_media_consent,
)
from app.services.generated_media_transport import (
    GENERATED_PRICE_VERSION,
    OpenAIGeneratedTransport,
    ProviderRejected,
    generated_usage_cost,
)

if TYPE_CHECKING:
    from app.services.scene_placement import Editable
    from app.services.visual_asks import Seat

log = structlog.get_logger(__name__)

STATE_KEY = "visual_previews"
MAX_FOR_A_VIDEO, MAX_KEPT = 60, 400
_MAX_FOR_LOOKS = 300  # a look has one for every shot, counted apart (row W9)
_AT_A_TIME = 4  # of one look, so that none waits in the queue until its message expires
_FEATURE = "transition_ideas"  # the ledger's name for the budget of the ideas
_RESERVED_USD = 0.10  # one came to $0.023 on 2026-12-31
_LOST_AFTER, _TRIES = timedelta(minutes=3), 2
# The model has no 9:16 and no 16:9, so the picture stands on margins that are cut off again.
_SHEET = {"portrait": (1024, 1536), "landscape": (1536, 1024)}
_PICTURE = {"portrait": (864, 1536), "landscape": (1536, 864)}
_MARGIN = (128, 128, 128)
_WORDS = (
    "Edit this photo. It is one frame of a video, which the request calls Video 1.\n"
    "Request: {change}\n"
    "Show the finished change in this one moment. Outside the change it stays the same photo: the "
    "framing, the camera position, every person and every face. The plain grey margins are not "
    "part of the photo, leave them as they are."
)
# A second picture, for the shots of one look (`visual_looks.py`).
_LIKE_A_SHOT = (
    "\nThe photo to edit is Image 1. Image 2 shows another shot of the same film in the finished "
    "look. Match its palette, light and texture exactly, and take nothing of its content."
)
_LIKE_A_PHOTO = (
    "\nThe photo to edit is Image 1. Image 2 is a photo that has the look. Give Image 1 its "
    "palette, light and texture, and take nothing of its content."
)


def enabled() -> bool:
    return settings.visual_previews_enabled and settings.ai_openai_transition_ideas_budget_usd > 0


# ── What is kept ────────────────────────────────────────────────────────────────


def _kept(thread: CreationThread) -> dict[str, Any]:
    kept = (thread.state or {}).get(STATE_KEY)
    return kept if isinstance(kept, dict) else {}


def _keep(thread: CreationThread, wanted_id: str, row: dict[str, Any]) -> None:
    """The thread is locked. The database keeps an object's keys in no order of ours."""
    rows = sorted({**_kept(thread), wanted_id: row}.items(), key=lambda pair: pair[1]["at"])
    thread.state = {**(thread.state or {}), STATE_KEY: dict(rows[-MAX_KEPT:])}


def _locked(db: Session, thread_id: uuid.UUID) -> CreationThread:
    return db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)


def url(thread: CreationThread, wanted_id: str) -> str | None:
    return visual_stills.url((_kept(thread).get(wanted_id) or {}).get("path"))


def frame(thread: CreationThread, wanted_id: str) -> FrameInput | None:
    """The picture as it is sent to the video model."""
    found = (_kept(thread).get(wanted_id) or {}).get("frame")
    return FrameInput(**found) if found else None


def _view(thread: CreationThread, wanted_id: str) -> dict[str, Any]:
    row = _kept(thread).get(wanted_id) or {}
    link = url(thread, wanted_id)
    state = "ready" if link else "drawing" if row.get("state") == "drawing" else "none"
    return {"state": state, "preview_url": link}


def _wanted(edit: Editable, item_id: uuid.UUID, wanted_id: str) -> dict[str, Any]:
    """The ask, or the idea it may become. Both have a kind, a shot and the words."""
    from app.services import visual_asks, visual_ideas  # noqa: PLC0415

    state = edit.thread.state or {}
    ask = (state.get(visual_asks.STATE_KEY) or {}).get(wanted_id)
    ideas = (state.get(visual_ideas.STATE_KEY) or {}).get("ideas") or []
    idea = next((idea for idea in ideas if idea["id"] == wanted_id), None)
    found = ask if isinstance(ask, dict) else idea
    if found is None or found.get("item_id") != str(item_id):
        raise visual_asks.AskRefused("ask_not_found")
    return found


def _place(db: Session, edit: Editable, wanted: dict[str, Any]) -> Seat | None:
    """Its shot as the video shows it now, None once it is gone or shows something else (W7)."""
    from app.services import visual_asks  # noqa: PLC0415

    try:
        base = visual_asks._opened(db, edit)
        place = visual_asks.seat(edit, base.projected, wanted["slot_id"], wanted["kind"])
    except visual_asks.AskRefused:
        return None
    return place if place.footage == wanted["footage"] else None


# ── Asking ──────────────────────────────────────────────────────────────────────


def want(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, wanted_id: uuid.UUID
) -> dict[str, Any]:
    """The preview as it is now. The first call orders it."""
    from app.services import visual_asks  # noqa: PLC0415

    name = str(wanted_id)
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    wanted = _wanted(edit, item_id, name)
    row = _kept(edit.thread).get(name)
    if not _due(row) or wanted["kind"] != "change_clip" or not enabled():
        return _view(edit.thread, name)
    if _place(db, edit, wanted) is None or visual_asks._takes(db, owner_id, item_id, wanted_id):
        return _view(edit.thread, name)
    require_generated_media_consent(db.get_one(User, owner_id, populate_existing=True))
    thread = _locked(db, edit.thread.id)
    rows, row = _kept(thread), _kept(thread).get(name)
    look_id = wanted.get("look_id")
    if look_id and _leader(thread, look_id)[1] not in (name, None):
        db.rollback()  # the one that leads the look comes first (row L2)
        return {"state": "drawing", "preview_url": None, "queued": True}
    here = sum(
        other.get("item_id") == str(item_id) and bool(other.get("look_id")) == bool(look_id)
        for other in rows.values()
    )
    most = _MAX_FOR_LOOKS if look_id else MAX_FOR_A_VIDEO
    drawing = sum(
        other.get("look_id") == look_id and other["state"] == "drawing" and not _due(other)
        for other in rows.values()
    )
    if look_id and row is None and here < most and drawing >= _AT_A_TIME:
        db.rollback()
        return {"state": "drawing", "preview_url": None, "queued": True}
    if not _due(row) or (row is None and here >= most):  # another call was first (W2)
        db.rollback()
        return _view(thread, name)
    attempt = (row or {}).get("attempt", 0) + 1
    now = datetime.now(UTC).isoformat()
    if attempt > _TRIES:  # both messages were lost
        _keep(thread, name, {**row, "state": "failed", "at": now})
    else:
        order = {"item_id": str(item_id), "state": "drawing", "attempt": attempt, "at": now}
        order |= {"look_id": look_id} if look_id else {}
        _keep(thread, name, order)
    db.commit()
    if attempt <= _TRIES:
        enqueue(owner_id, item_id, wanted_id, attempt)
    return _view(thread, name)


def _leader(thread: CreationThread, look_id: str) -> tuple[str | None, str | None]:
    """The finished preview the others of this look are matched to, or else the ask whose turn it is
    to be drawn first: the first one the model has not refused (row L2)."""
    from app.services import visual_looks  # noqa: PLC0415

    rows = _kept(thread)
    order = visual_looks.in_order(thread, look_id)
    ready = next((name for name in order if (rows.get(name) or {}).get("state") == "ready"), None)
    if ready:
        return ready, None
    return None, next(
        (name for name in order if (rows.get(name) or {}).get("state") != "failed"), None
    )


def last_drawn(thread: CreationThread, look_id: str) -> datetime | None:
    """When the last picture of this look was ordered."""
    rows = [row for row in _kept(thread).values() if row.get("look_id") == look_id]
    return max((datetime.fromisoformat(row["at"]) for row in rows), default=None)


def _due(row: dict[str, Any] | None) -> bool:
    if row is None:
        return True
    waited = datetime.now(UTC) - datetime.fromisoformat(row["at"])
    return row["state"] == "drawing" and waited > _LOST_AFTER


def enqueue(owner_id: uuid.UUID, item_id: uuid.UUID, wanted_id: uuid.UUID, attempt: int) -> None:
    from app.tasks.fal_video_jobs import draw_visual_preview  # noqa: PLC0415

    try:
        draw_visual_preview.apply_async(
            args=[str(owner_id), str(item_id), str(wanted_id), attempt], expires=120
        )
    except Exception:  # noqa: BLE001 - reading it sends it again (row W6)
        log.warning("visual_preview.dispatch_failed", wanted_id=str(wanted_id))


# ── Drawing ─────────────────────────────────────────────────────────────────────


def draw(owner_id: uuid.UUID, item_id: uuid.UUID, wanted_id: uuid.UUID, attempt: int) -> str:
    """Draws and keeps the ordered picture. A second message or a second try finds the call in the
    ledger and pays nothing, and the picture of the one that paid is kept (row W2)."""
    from app.services import visual_asks, visual_looks  # noqa: PLC0415

    name = str(wanted_id)
    with sync_session() as db:
        try:
            edit = visual_asks._open(db, owner_id, item_id, lock=False)
            wanted = _wanted(edit, item_id, name)
        except visual_asks.AskRefused:
            return "gone"
        row = _kept(edit.thread).get(name) or {}
        if (row.get("state"), row.get("attempt")) != ("drawing", attempt):
            return "skipped"
        thread_id, job_id = edit.thread.id, edit.job.id
        place, file = _place(db, edit, wanted), None
        if place is not None:
            plan = edit.job.assembly_plan or {}
            file = transitions._file(db, edit.item, plan, place.media_id)
        like, like_photo, lost = None, None, False
        if look_id := wanted.get("look_id"):
            leads = _leader(edit.thread, look_id)[0]
            like = frame(edit.thread, leads) if leads else None
            if like is None:
                like_photo = visual_looks.photo(db, edit, look_id)
                # Her photo is gone, and the words alone do not say what it looked like.
                lost = like_photo is None and visual_looks.wants_photo(edit.thread, look_id)
        db.rollback()  # reading footage and the model hold no connection
    found: dict[str, Any] | None = None
    agreed = True
    if file is not None and not lost and enabled() and visual_asks.enabled_for(owner_id):
        ctx = RunContext(creator_id=str(owner_id), plan_item_id=str(item_id), job_id=str(job_id))
        try:
            still = visual_stills.original(place, file, min(_PICTURE[place.canvas]))
            agreed = _agreed(owner_id)  # right before it is sent: reading footage takes seconds
            if agreed:
                words, more = wanted["prompt"], ()
                if like is not None:
                    words, more = words + _LIKE_A_SHOT, (load_frame(owner_id, item_id, like),)
                elif like_photo is not None:
                    words, more = words + _LIKE_A_PHOTO, (visual_stills.photo(like_photo),)
                answer = _paid(still, place.canvas, words, name, ctx, more)
                found = _stored(owner_id, item_id, name, answer, place.canvas)
        except ProviderOutcomeUnknownError:
            return "skipped"  # another message or try has paid: its picture is on the way
        except Exception as exc:  # noqa: BLE001 - a card without a preview still works
            log.warning("visual_preview.not_drawn", wanted_id=name, error=type(exc).__name__)
    with sync_session() as db:
        thread = _locked(db, thread_id)
        row = _kept(thread).get(name) if thread is not None else None
        if row is None or row["state"] == "ready":
            db.rollback()
            return "gone" if row is None else "skipped"
        if found:  # the only one there will be, also when the card has stopped waiting for it
            _keep(thread, name, {**row, "state": "ready", **found})
        elif (row["state"], row["attempt"]) != ("drawing", attempt):  # a newer try goes on
            db.rollback()
        elif agreed:
            _keep(thread, name, {**row, "state": "failed"})
        else:  # it can be ordered once she agrees (row W12)
            rows = {key: kept for key, kept in _kept(thread).items() if key != name}
            thread.state = {**thread.state, STATE_KEY: rows}
        db.commit()
    return "ready" if found else "none"


def _agreed(owner_id: uuid.UUID) -> bool:
    with sync_session() as db:
        user = db.get(User, owner_id)
        return user is not None and has_accepted_current_notice(user)


def _paid(
    still: Image.Image,
    canvas: str,
    change: str,
    name: str,
    ctx: RunContext,
    more: tuple[bytes, ...] = (),
) -> bytes:
    """One paid picture, as PNG. ``name`` is the idea's and says nothing of the try, so the ledger
    lets one call through for it."""
    width, height = _SHEET[canvas]
    sheet = Image.new("RGB", (width, height), _MARGIN)
    shown = still.resize(_PICTURE[canvas], Image.LANCZOS)
    sheet.paste(shown, ((width - shown.width) // 2, (height - shown.height) // 2))
    out = io.BytesIO()
    sheet.save(out, format="PNG")
    request = ImageRequest(
        prompt=_WORDS.format(change=change), size=f"{width}x{height}", quality="medium"
    )
    receipt = reserve_paid_call(
        PaidCallRequest(
            idempotency_key=f"visual_preview:{name}",
            feature=_FEATURE,
            model=IMAGE_MODEL,
            estimated_cost_usd=_RESERVED_USD,
            ctx=ctx,
            provider="openai",
            capability=_FEATURE,
            price_version=GENERATED_PRICE_VERSION,
        )
    )
    if receipt is None:
        raise CostControlUnavailableError("a preview needs an enforced ledger")
    mark_paid_call_started(receipt)
    try:
        asset = OpenAIGeneratedTransport().edit(request, out.getvalue(), *more)
    except ProviderRejected:
        release_paid_call(receipt)
        raise
    except Exception as exc:
        mark_paid_call_unknown(receipt)
        raise _Unanswered from exc
    settle_paid_call_cost(
        receipt,
        cost_usd=generated_usage_cost(asset.usage, "image_edit"),
        resolved_model=IMAGE_MODEL,
        provider_request_id=asset.provider_request_id,
        usage_json=asset.usage,
    )
    return asset.content


class _Unanswered(RuntimeError):
    """The model gave no usable answer to a call that may be charged."""


def _stored(
    owner_id: uuid.UUID, item_id: uuid.UUID, name: str, answer: bytes, canvas: str
) -> dict[str, Any]:
    """The picture without its margins: whole for the video model, and small for the card."""
    folder = f"users/{owner_id}/plan/{item_id}/pool/stills/"
    width, height = _PICTURE[canvas]
    with Image.open(io.BytesIO(answer)) as drawn:
        left, top = (drawn.width - width) // 2, (drawn.height - height) // 2
        picture = drawn.convert("RGB").crop((left, top, left + width, top + height))
    with tempfile.TemporaryDirectory(prefix="visual-preview-") as directory:
        local = Path(directory) / "preview.png"
        picture.save(local, format="PNG")
        kept = store_frame(folder, local)
    path = visual_stills.save(f"{folder}{name}-preview.jpg", picture)
    if path is None:
        raise OSError("the preview was not stored")
    return {"frame": asdict(kept), "path": path}
