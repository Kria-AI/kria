"""An animation, words or a sticker over a Montage, asked for in chat.

It is an ask of `visual_asks` with the kind ``add_graphic``, so it has the same card and the same
routes. Kria's own scene designer makes it on a transparent background: nothing is bought, so it
starts at once. It plays full frame in the Visuals lane, as its own bar. The rows G1 to G12 are in
docs/pipelines/visual-graphics.md.

``ask["graphic"]`` is the state of the newest try: its number, when it was last sent to the worker
and how often, and why it failed.
"""

from __future__ import annotations

import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents._schemas.visual_block import too_many_visuals
from app.database import sync_session
from app.models import CreationThread, GeneratedMediaOperation, PlanItemAsset
from app.pipeline.scene_doc import MIN_RENDER_S
from app.services import illustrated_intro as intro
from app.services import scene_clips, scene_placement, transitions, visual_asks, visual_stills
from app.services.client_protocol import VISUAL_GRAPHICS_FEATURE, current_client_features
from app.services.scene_placement import BUSY, Editable
from app.services.visual_asks import STATE_KEY, AskRefused
from app.services.visual_pool_capacity import has_room_sync

log = structlog.get_logger(__name__)

KIND = "add_graphic"
ROW = "graphic-"
# Without a length of hers it stays until its clip ends, within these.
_SHORT_S, _LONG_S = 2.0, 6.0
# A clip that became shorter than her second still shows this much of itself with the graphic.
_KEEPS_S = 0.5
_NAMESPACE = uuid.UUID("0c6d1a52-6b0e-5c5f-8a53-3f6f1f2f7a11")
# The instruction for the picture model when a drawing could not be made.
_IN_THE_CLIP = "In Video 1, add this to the scene so that it looks really filmed there: "
_KEEP = (
    " Keep the camera movement, the framing, the timing, the light and the people with their faces "
    "and clothes exactly as they are. One continuous shot, without any text."
)
# A design may take four minutes. After this long without one the message was lost (row G5).
_LOST_AFTER, _SENDS = timedelta(minutes=6), 3
_FACES_LOOKED_AT = 4
# How bright the footage is: this many parts across and down.
_LIGHT_GRID = (3, 4)
_TOLD = {
    "scene_limit_reached": "graphic_limit",
    "visuals_full": "visuals_full",
    "budget_reached": "ask_unavailable",
    "scenes_unavailable": "ask_unavailable",
}


def available(user_id: object, features: frozenset[str] | None = None) -> bool:
    """``features``: of the app the message came from; the calling app's when left out."""
    from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415

    shown = current_client_features() if features is None else features
    return (
        VISUAL_GRAPHICS_FEATURE in shown
        and visual_asks.available(user_id, shown)
        and generated_scenes_available(user_id)
    )


def is_graphic(ask: dict[str, Any]) -> bool:
    return ask.get("kind") == KIND


def is_row(row_id: Any) -> bool:
    return str(row_id).startswith(ROW)


# ── Where it goes ───────────────────────────────────────────────────────────────


def _window(
    edit: Editable, shown: dict[str, Any], ask: dict[str, Any], made_s: float | None = None
) -> tuple[float, float]:
    """From when and how long it plays, as the edit is now (rows G4 and G9)."""
    slots = scene_clips.timeline(edit.job, shown)
    clip = next((slot for slot in slots if slot.slot_id == ask["slot_id"]), None)
    if clip is None or (ask.get("footage") and str(clip.media_id) != ask["footage"][0]):
        raise AskRefused("ask_clip_gone")
    clip_s, ends = clip.end_s - clip.start_s, max(slot.end_s for slot in slots)
    start = clip.start_s + min(float(ask["at_s"]), max(0.0, clip_s - _KEEPS_S))
    length = float(ask["length_s"]) or min(_LONG_S, max(_SHORT_S, clip.end_s - start))
    length = min(length, ends, made_s or length)
    if ends - start < min(length, MIN_RENDER_S):
        start = max(0.0, ends - length)
    return start, min(length, ends - start)


def check(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> tuple[visual_asks.Seat, str | None, float]:
    """The clip it starts on, that clip's picture and how long it will be, or why it cannot be
    made now (row G11)."""
    from app.services.generated_scenes import scenes_left_today  # noqa: PLC0415

    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    shown = visual_asks._opened(db, edit).projected
    place = visual_asks.seat(edit, shown, ask["slot_id"], "new_clip")
    if not scenes_left_today(db, owner_id):
        raise AskRefused("graphic_limit")
    if not has_room_sync(db, item_id):
        raise AskRefused("visuals_full")
    _, length_s = _window(edit, shown, ask)
    file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
    db.rollback()  # reading footage holds no connection
    return place, visual_stills.of_shot(owner_id, item_id, place, file), length_s


def record(ask: dict[str, Any], *, at_s: float, length_s: float) -> dict[str, Any]:
    """``ask`` of `visual_asks.record`, ordered already."""
    return {**ask, "at_s": at_s, "length_s": round(length_s, 3), "graphic": _try(1)}


def _try(number: int) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {"try": number, "step": "first", "sends": 1, "at": now, "claimed": None}


# ── Making ──────────────────────────────────────────────────────────────────────


def _event(ask: dict[str, Any]) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"{ask['ask_id']}:{ask['graphic']['try']}")


def _renders(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> list[GeneratedMediaOperation]:
    """The renders of the newest try: the first, then the one made again after Kria looked at it."""
    event = _event(ask)
    names = [str(event), str(uuid.uuid5(event, "remake"))]
    rows = db.scalars(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.client_event_id.in_(names),
        )
    )
    return sorted(rows, key=lambda row: names.index(row.client_event_id))


def _state(ask: dict[str, Any], renders: list[GeneratedMediaOperation]) -> tuple[str, bool]:
    """``making``, ``ready`` or ``failed``, and whether the worker has something to do for it."""
    from app.services.scene_frame_check import FRAMES_FAILED  # noqa: PLC0415

    if renders and renders[-1].state == "ready" and renders[-1].asset_id:
        return "ready", False
    if ask["graphic"].get("failed"):
        return "failed", False
    if not renders:
        return "making", True
    if renders[-1].state != "failed":
        return "making", False
    if len(renders) == 1 and renders[0].failure_code == FRAMES_FAILED:
        return "making", True
    return "failed", False


def enqueue(owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]) -> None:
    from app.tasks.scene_render import make_visual_graphic  # noqa: PLC0415

    try:
        make_visual_graphic.apply_async(
            args=[str(owner_id), str(item_id), ask["ask_id"], ask["graphic"]["try"]]
        )
    except Exception:  # noqa: BLE001 - reading the card sends it again (row G5)
        log.warning("visual_graphics.dispatch_failed", ask_id=ask["ask_id"])


def _mark(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any], **values: Any
) -> dict[str, Any] | None:
    """Writes the state of the try, unless another writer was first. Commits."""
    thread_id = visual_asks._open(db, owner_id, item_id, lock=False).thread.id
    db.rollback()
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    asks = (thread.state or {}).get(STATE_KEY) or {}
    now = asks.get(ask["ask_id"])
    if now is None or now.get("graphic") != ask["graphic"]:
        db.rollback()
        return None
    written = {**now, "graphic": {**now["graphic"], **values}}
    thread.state = {**thread.state, STATE_KEY: {**asks, ask["ask_id"]: written}}
    db.commit()
    return written


def _old(graphic: dict[str, Any], key: str) -> bool:
    """Whether a worker that began, or a message that was sent, at ``key`` can no longer be busy."""
    at = graphic.get(key)
    return at is None or datetime.now(UTC) - datetime.fromisoformat(at) >= _LOST_AFTER


def _claim(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> dict[str, Any] | None:
    """One worker for one design, before anything is paid for (row G13). None for every other
    delivery, until a worker that began has run out of time. It waits on the thread's lock, and
    `_mark` writes only over the state that was read."""
    if not _old(ask["graphic"], "claimed"):
        return None
    return _mark(db, owner_id, item_id, ask, claimed=datetime.now(UTC).isoformat())


def _nudge(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]) -> None:
    """Sends what was lost, and a graphic that Kria looked at and turned down, once more."""
    told = ask["graphic"]
    again = bool(_renders(db, owner_id, item_id, ask)) and told["step"] == "first"
    if not again and not (_old(told, "at") and _old(told, "claimed")):
        return
    if not again and told["sends"] >= _SENDS:
        _mark(db, owner_id, item_id, ask, failed="graphic_failed")
        return
    step = {"step": "again", "sends": 1} if again else {"sends": told["sends"] + 1}
    step |= {"at": datetime.now(UTC).isoformat(), "claimed": None}
    written = _mark(db, owner_id, item_id, ask, **step)
    if written is not None:
        enqueue(owner_id, item_id, written)


def again(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]) -> None:
    """Another tap after it failed. While one is made, or once one is there, a tap does nothing."""
    if _state(ask, _renders(db, owner_id, item_id, ask))[0] != "failed":
        return
    written = _mark(db, owner_id, item_id, ask, **_try(ask["graphic"]["try"] + 1), failed=None)
    if written is not None:
        enqueue(owner_id, item_id, written)


def make(owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID, number: int) -> str:
    """The worker's part: the design and its render. A message that comes twice finds the render
    of the first (row G5), or its claim while that one is being designed (row G13)."""
    from app.kria import scene_backend  # noqa: PLC0415

    backend = scene_backend.backend()
    with sync_session() as db:
        try:
            edit = visual_asks._open(db, owner_id, item_id, lock=False)
            ask = visual_asks._ask(edit, item_id, ask_id)
        except AskRefused as exc:
            return exc.code
        if ask["graphic"]["try"] != number:
            return "old"
        if not _state(ask, _renders(db, owner_id, item_id, ask))[1]:
            return "nothing_to_do"
        if (ask := _claim(db, owner_id, item_id, ask)) is None:
            return "being_made"
        code = None
        try:
            edit = visual_asks._open(db, owner_id, item_id, lock=False)
            shown = visual_asks._opened(db, edit).projected
            start, length = _window(edit, shown, ask)
            shape = visual_asks.seat(edit, shown, ask["slot_id"], "new_clip").canvas
            looks = _looks(db, edit, start, length)
        except AskRefused as exc:
            code = exc.code
    made = None
    if code is None and backend is None:
        code = "ask_unavailable"
    if code is None:
        faces, light = _seen(looks)
        made = backend.preview_scene(
            owner_id=owner_id,
            item_id=item_id,
            prompt=ask["prompt"],
            event_id=_event(ask),
            length_s=length,
            faces=faces,
            light=light,
            graphic=True,
            shape=shape,
        )
        if made.state != "failed":
            return made.state
        code = _TOLD.get(made.failure_code or "", "graphic_failed")
        log.info("visual_graphics.failed", ask_id=str(ask_id), why=made.failure_code)
    bad = {"bad": True} if made is not None and made.failure_code == "scene_not_designed" else {}
    with sync_session() as db:
        _mark(db, owner_id, item_id, ask, failed=code, **bad)
    return code


# ── What a drawing cannot do ────────────────────────────────────────────────────


def _hand_over(
    db: Session, edit: Editable, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> bool:
    """A drawing that came out wrong twice becomes an AI change of its clip, offered on the same
    card: nothing is paid until she taps it (row G18). Not with words on screen, which the picture
    model cannot write. True: the ask is one now."""
    if '"' in ask["prompt"] or "\u201c" in ask["prompt"]:
        return False
    slot_id = ask["slot_id"]
    try:
        place, still = visual_asks.check(db, owner_id, item_id, slot_id, "change_clip")
    except AskRefused:
        return False
    change = {
        **visual_asks.record(
            uuid.UUID(ask["ask_id"]),
            item_id,
            "change_clip",
            ask["request"],
            f"{_IN_THE_CLIP}{ask['prompt'].replace('No words.', '').strip()}{_KEEP}",
            place,
            still=still or ask.get("still"),
        ),
        "drawn": True,
    }
    thread = db.get(CreationThread, edit.thread.id, with_for_update=True, populate_existing=True)
    asks = (thread.state or {}).get(STATE_KEY) or {}
    if asks.get(ask["ask_id"]) != ask:
        db.rollback()
        return False
    asks = {**asks, ask["ask_id"]: {**change, "order": ask.get("order")}}
    thread.state = {**thread.state, STATE_KEY: asks}
    db.commit()
    return True


# ── What is under it ────────────────────────────────────────────────────────────


def _looks(
    db: Session, edit: Editable, start: float, length: float
) -> list[tuple[Any, Any, float]]:
    """The pictures it plays over: the middle of its part of every clip, and its first."""
    shown = visual_asks._opened(db, edit).projected
    found = []
    for slot in scene_clips.timeline(edit.job, shown):
        begins, ends = max(slot.start_s, start), min(slot.end_s, start + length)
        if ends - begins < visual_asks._FRAME_S:
            continue
        place = visual_asks.seat(edit, shown, slot.slot_id, "new_clip")
        file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
        if file is None:
            continue
        seconds = [(begins + ends) / 2] if found else [begins, (begins + ends) / 2]
        found += [(place, file, at - slot.start_s) for at in seconds]
    return found[:_FACES_LOOKED_AT]


def _seen(
    looks: list[tuple[Any, Any, float]],
) -> tuple[list[list[float]], list[list[list[int]]]]:
    """Where faces are on the screen while it plays: left, top, right, bottom, from 0 to 1. And how
    bright each part of the picture is, as [darkest, brightest] of those moments (row G16). None
    found and a file that does not open read the same: the graphic is made either way (row G8)."""
    from app.pipeline.face_sampler_worker import faces_in  # noqa: PLC0415

    found: list[list[float]] = []
    lights: list[list[int]] = []
    for place, file, at_s in looks:
        try:
            with tempfile.TemporaryDirectory(prefix="visual-graphic-") as folder:
                studio = transitions._Studio(
                    {place.media_id: file}, Path(folder), None, looking=True
                )
                picture = visual_stills.drawn(studio, place, at_s=at_s)
                small = picture.convert("L").resize(_LIGHT_GRID, Image.Resampling.BOX)
                lights.append([round(value / 2.55) for value in small.tobytes()])
                found += faces_in(picture)
        except Exception as exc:  # noqa: BLE001 - a graphic without this knowledge still works
            log.warning("visual_graphics.not_looked_at", error=type(exc).__name__)
    faces = [[round(edge, 3) for edge in face] for face in found][:_FACES_LOOKED_AT]
    parts = [[min(part), max(part)] for part in zip(*lights, strict=True)]
    across = _LIGHT_GRID[0]
    return faces, [parts[at : at + across] for at in range(0, len(parts), across)]


# ── In the video ────────────────────────────────────────────────────────────────


def _placed(edit: Editable, base: Any, ask_id: Any) -> bool:
    return any(
        str(row.get("id")).startswith(f"{ROW}{ask_id}") for row in visual_asks._pictures(edit, base)
    )


def read(
    db: Session, edit: Editable, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> dict[str, Any]:
    """The ask as its card shows it. The first read after it is made places it (row G6)."""
    from app.services.scene_frame_check import FRAMES_FAILED  # noqa: PLC0415

    ask_id = uuid.UUID(ask["ask_id"])
    renders, code = _renders(db, owner_id, item_id, ask), None
    state, work = _state(ask, renders)
    if work:
        _nudge(db, owner_id, item_id, ask)
    if state == "ready" and not renders[-1].request_metadata.get("placed"):
        try:
            place(db, owner_id, item_id, ask_id)
        except AskRefused as exc:
            code = exc.code
        db.rollback()
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    ask, base = visual_asks._ask(edit, item_id, ask_id), visual_asks._opened(db, edit)
    renders = _renders(db, owner_id, item_id, ask)
    state, _ = _state(ask, renders)
    asset = db.get(PlanItemAsset, renders[-1].asset_id) if state == "ready" else None
    try:
        start, length = _window(edit, base.projected, ask)
    except AskRefused as exc:
        start = length = None
        code = code or exc.code
    if state == "ready" and _placed(edit, base, ask_id):
        state, code = "placed", None
    elif state == "ready" and renders[-1].request_metadata.get("placed"):
        state = "removed"
    elif state == "failed":
        code = ask["graphic"].get("failed") or "graphic_failed"
        # Not when the service was away: then the same drawing can work on another try.
        drawn_badly = ask["graphic"].get("bad") or (
            renders and renders[-1].failure_code == FRAMES_FAILED
        )
        if code == "graphic_failed" and drawn_badly and start is not None:
            if _hand_over(db, edit, owner_id, item_id, ask):
                return visual_asks.read(db, owner_id, item_id, ask_id)
    return {
        **{"ask_id": str(ask_id), "kind": KIND, "request": ask["request"]},
        **{"start_s": start, "covers_s": length, "seconds": None, "estimate_usd": None},
        **{"state": state, "code": code, "slot_id": ask["slot_id"]},
        "shot": visual_asks.shot_number(edit, base.projected, ask["slot_id"]),
        **{"line": "", "still_url": visual_stills.url(ask.get("still")), "preview_url": None},
        # Its file holds the colours and the mask side by side: no player but the editor's.
        **{"clip_url": None, "trim_s": None},
        "poster_url": visual_stills.url(asset.preview_gcs_path) if asset else None,
    }


def place(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID) -> None:
    """Over her clips, on top of every other picture, in one revision that Undo takes back."""
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    ask = visual_asks._ask(edit, item_id, ask_id)
    renders = _renders(db, owner_id, item_id, ask)
    if _state(ask, renders)[0] != "ready":
        raise AskRefused("ask_unavailable")
    made_id, asset_id, binding = renders[-1].id, renders[-1].asset_id, None
    if str(asset_id) not in scene_clips.scene_sources(edit.variant):
        binding = scene_placement._scene_binding(db, edit, asset_id)
    db.rollback()

    edit = visual_asks._open(db, owner_id, item_id, lock=True)
    ask = visual_asks._ask(edit, item_id, ask_id)
    head = scene_placement._head(db, edit, lock=True)
    base = intro._drafted(edit, head)
    made = db.get(GeneratedMediaOperation, made_id, populate_existing=True)
    if made is None or made.asset_id != asset_id:
        raise AskRefused("ask_unavailable")
    if _placed(edit, base, ask_id):
        db.rollback()
        return
    if intro._busy(db, edit):
        raise AskRefused(BUSY)
    start, length = _window(edit, base.projected, ask, float(made.duration_s))
    if binding is not None:
        played = scene_clips.length_receipt(edit, base.projected, start, binding)
        edit = scene_placement._admitted(edit, binding, played)
        base = intro._over(edit, base.prior_payload)
    rows = visual_asks._pictures(edit, base)
    block = {
        **intro._block(db, f"{ROW}{ask_id}", made),
        **{"start_s": start, "end_s": start + length},
        "z": max((int(row.get("z") or 0) for row in rows), default=0) + 1,
    }
    if too_many_visuals([*rows, block]):
        raise AskRefused("graphics_full")
    payload = intro._with_lanes(edit, base, visual_blocks=[*rows, block])
    made.request_metadata = {**made.request_metadata, "placed": True}
    visual_asks._write(db, edit, head, payload, en="Added an animation", tr="Bir animasyon eklendi")
