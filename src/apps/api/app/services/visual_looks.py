"""One look over every shot of a video, asked for in chat.

A look is a group of ordinary asks (`visual_asks.py`), one for each shot it can change, that share
its id and are drawn to match each other (`visual_previews.py`). It lives in the chat's state
(`STATE_KEY`): her words, its asks in the order they are drawn and, after a tap, which shots could
not be made. The numbers here are rows L1 to L13 of docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import structlog
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import sync_session
from app.models import CreationThread, PlanItemAsset, User
from app.services import (
    scene_clips,
    scene_placement,
    transitions,
    visual_asks,
    visual_previews,
    visual_shared,
    visual_stills,
)
from app.services.client_protocol import VISUAL_LOOKS_FEATURE, current_client_features
from app.services.effect_group_takes import GroupRefused
from app.services.generated_media_consent import require_footage_consent
from app.services.generated_scenes import not_a_scene
from app.services.visual_asks import AskRefused

if TYPE_CHECKING:
    from app.services.scene_placement import Editable

log = structlog.get_logger(__name__)

STATE_KEY = "visual_looks"
MAX_KEPT, MAX_PHOTOS, SHOWN = 6, 8, 3
_KIND = "change_clip"
# A shot waits this often, this long, for its picture once it is being drawn. A message is lost when
# nothing of the look moved for a while, and is sent again this often.
_WAIT_S, _WAITS = 10, 18
_TOGETHER = 4  # the worker's pool has five connections
_LOST_AFTER, _SENDS = timedelta(minutes=4), 3


def available(user_id: object, features: frozenset[str] | None = None) -> bool:
    """``features``: of the app the message came from; the calling app's when left out."""
    shown = current_client_features() if features is None else features
    return (
        VISUAL_LOOKS_FEATURE in shown
        and visual_previews.enabled()
        and visual_asks.available(user_id, shown)
    )


# ── From chat ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Draft:
    look: dict[str, Any]
    asks: list[dict[str, Any]]
    of: int  # shots in the video
    partly: int  # shots that are longer than her notice lets us send


def photos(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict[str, Any]]:
    """Her photos in this video's Visuals, the newest first."""
    rows = db.scalars(
        select(PlanItemAsset)
        .where(
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.kind == "image",
            # One she has just sent is there before Kria has looked at it.
            PlanItemAsset.status.in_(("queued", "analyzing", "ready")),
            not_a_scene(),
        )
        .order_by(PlanItemAsset.created_at.desc())
        .limit(MAX_PHOTOS)
    )
    return [
        {"id": str(row.id), "subject": str((row.analysis or {}).get("subject") or "")}
        for row in rows
    ]


def draft(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    *,
    title: str,
    request: str,
    prompt: str,
    photo_id: str | None,
) -> Draft:
    """The look and its asks, not stored yet. Buys nothing."""
    with sync_session() as db:
        edit = visual_asks._open(db, owner_id, item_id, lock=False)
        if photo_id and photo_id not in [row["id"] for row in photos(db, owner_id, item_id)]:
            raise AskRefused("look_photo_gone")
        base = visual_asks._opened(db, edit)
        slots = visual_asks.shown_clips(edit, base.projected)
        texts = _text_scenes(db, scene_clips.scene_sources(base.projected))
        seats = []
        for slot_id, _ in slots:
            try:
                place = visual_asks.find(edit, base.projected, slot_id, _KIND)
                if place.media_id in texts:  # a model would garble its words
                    continue
                visual_asks._in_the_way(edit, base, place)
            except AskRefused:
                continue
            plan = edit.job.assembly_plan or {}
            file = transitions._file(db, edit.item, plan, place.media_id)
            if file is not None and visual_asks.covers(place) > 0:
                seats.append((place, file))
        if not seats:
            raise AskRefused("ask_clip_unusable")
        db.expunge_all()
        db.rollback()  # reading footage holds no connection
    # The ones on the card come from the whole video and are drawn first.
    last, count = len(seats) - 1, min(SHOWN, len(seats))
    shown = sorted({round(n * last / max(1, count - 1)) for n in range(count)})
    order = [*shown, *(n for n in range(len(seats)) if n not in shown)]
    asks = []
    for at in order:
        place, file = seats[at]
        still = visual_stills.of_shot(owner_id, item_id, place, file) if at in shown else None
        ask_id = uuid.uuid5(look_id, place.slot_id)
        ask = visual_asks.record(ask_id, item_id, _KIND, request, prompt, place, still=still)
        asks.append({**ask, "look_id": str(look_id)})
    look = {
        **{"look_id": str(look_id), "item_id": str(item_id), "title": title, "request": request},
        **{"photo_id": photo_id, "asks": [ask["ask_id"] for ask in asks], "tap": 0},
        "created_at": datetime.now(UTC).isoformat(),
    }
    partly = sum(place.length_s - visual_asks.covers(place) > 0.1 for place, _ in seats)
    return Draft(look, asks, len(slots), partly)


def _text_scenes(db: Session, made: Iterable[str]) -> set[str]:
    """Those of the clips Kria ``made`` that are drawn scenes, not generated video."""
    ids = [uuid.UUID(media_id) for media_id in made]
    rows = db.scalars(select(PlanItemAsset).where(PlanItemAsset.id.in_(ids))) if ids else ()
    return {str(row.id) for row in rows if not (row.analysis or {}).get("cutaway")}


def with_look(
    state: dict[str, Any] | None, look: dict[str, Any], asks: list[dict[str, Any]]
) -> dict[str, Any]:
    for ask in asks:
        state = visual_asks.with_record(state, ask)
    kept = {**((state or {}).get(STATE_KEY) or {}), look["look_id"]: look}
    newest = sorted(kept.items(), key=lambda row: row[1]["created_at"])[-MAX_KEPT:]
    return {**(state or {}), STATE_KEY: dict(newest)}


def kept_looks(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    return sorted(((state or {}).get(STATE_KEY) or {}).values(), key=lambda row: row["created_at"])


def _look(thread: CreationThread, look_id: object) -> dict[str, Any] | None:
    return ((thread.state or {}).get(STATE_KEY) or {}).get(str(look_id))


def in_order(thread: CreationThread, look_id: str) -> list[str]:
    """Its asks in the order they are drawn."""
    return list((_look(thread, look_id) or {}).get("asks") or [])


def wants_photo(thread: CreationThread, look_id: str) -> bool:
    return bool((_look(thread, look_id) or {}).get("photo_id"))


def photo(db: Session, edit: Editable, look_id: str) -> transitions._File | None:
    """The photo whose look she wants. None without one, or once it is gone."""
    photo_id = (_look(edit.thread, look_id) or {}).get("photo_id")
    row = db.get(PlanItemAsset, uuid.UUID(photo_id)) if photo_id else None
    if row is None or row.plan_item_id != edit.item.id or row.kind != "image":
        return None
    generation = str(row.gcs_generation) if row.gcs_generation else None
    # An upload has no hash of its own (`routes/plan_items.py`); nothing here compares it.
    return transitions._File(row.gcs_path, generation, row.content_hash or "", photo=True)


# ── Making it ───────────────────────────────────────────────────────────────────


def _opened(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, look_id: uuid.UUID
) -> tuple[Editable, dict[str, Any]]:
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    look = _look(edit.thread, look_id)
    if look is None or look["item_id"] != str(item_id):
        raise AskRefused("ask_not_found")
    return edit, look


def _change(
    db: Session, thread_id: uuid.UUID, look_id: object, seen: int, **fields: Any
) -> dict[str, Any] | None:
    """Writes on the look unless another tap came after the one ``seen``. Commits."""
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    look = _look(thread, look_id)
    if look is None or look["tap"] != seen:
        db.rollback()
        return None
    if "refused" in fields and fields["refused"]:
        fields["refused"] = {**(look.get("refused") or {}), **fields["refused"]}
    look = {**look, **fields}
    looks = {**thread.state[STATE_KEY], str(look_id): look}
    thread.state = {**thread.state, STATE_KEY: looks}
    db.commit()
    return look


def make(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    *,
    estimate_usd: Decimal,
) -> None:
    """Every shot that is not made yet. The clips are bought one by one in the worker, each once
    (row L4)."""
    require_footage_consent(db.get_one(User, owner_id, populate_existing=True))
    view = _view(db, owner_id, item_id, look_id)
    missing = [ask for ask in view["asks"] if _can_be_made(ask)]
    if view["state"] == "making" or not missing:
        return
    if view["estimate_usd"] is None or Decimal(view["estimate_usd"]) > estimate_usd:
        raise AskRefused("ask_changed")
    edit, look = _opened(db, owner_id, item_id, look_id)
    thread_id, tap = edit.thread.id, look["tap"]
    now, ids = datetime.now(UTC).isoformat(), [ask["ask_id"] for ask in missing]
    # Only once: what did not work together is tried alone (row J5).
    groups = [] if tap else visual_shared.groups(db, edit, missing)
    db.rollback()
    more = {"refused": {}, "sends": 1, "sent_at": now, "groups": groups, "chosen": {}}
    look = _change(db, thread_id, look_id, tap, tap=tap + 1, **more)
    if look is not None:
        _enqueue_all(owner_id, item_id, look_id, ids, look["tap"], groups)


def _can_be_made(ask: dict[str, Any]) -> bool:
    return ask["start_s"] is not None and ask["state"] in ("offered", "failed")


def _enqueue_all(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    ask_ids: list[str],
    tap: int,
    groups: list[list[str]],
) -> None:
    """``groups``: shots that are made in one request (`visual_shared.py`)."""
    left = [ask_id for ask_id in ask_ids if not any(ask_id in group for group in groups)]
    orders = [group for group in groups if set(group) & set(ask_ids)]
    orders += [left[at : at + _TOGETHER] for at in range(0, len(left), _TOGETHER)]
    for order in orders:
        enqueue(owner_id, item_id, look_id, [uuid.UUID(ask_id) for ask_id in order], tap)


def enqueue(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    ask_ids: list[uuid.UUID],
    tap: int,
    waited: int = 0,
) -> None:
    from app.tasks.fal_video_jobs import make_visual_look_shot  # noqa: PLC0415

    ids = [str(value) for value in (owner_id, item_id, look_id)]
    try:
        make_visual_look_shot.apply_async(
            args=[*ids, [str(ask_id) for ask_id in ask_ids], tap, waited],
            countdown=_WAIT_S if waited else None,
        )
    except Exception:  # noqa: BLE001 - reading the look sends it again (row L7)
        log.warning("visual_looks.dispatch_failed", look_id=str(look_id), shots=len(ask_ids))


def make_shots(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    ask_ids: list[uuid.UUID],
    tap: int,
    waited: int = 0,
) -> list[str]:
    """Several at once: most of it is waiting for storage and fal (row L18)."""
    if len(ask_ids) > 1:
        told, ask_ids = visual_shared.make(owner_id, item_id, look_id, ask_ids, tap, waited)
    else:
        told = []

    def one(ask_id: uuid.UUID) -> str:
        return make_shot(owner_id, item_id, look_id, ask_id, tap, waited)

    with ThreadPoolExecutor(max_workers=_TOGETHER) as pool:
        return told + list(pool.map(one, ask_ids))


def choose(
    db: Session, thread_id: uuid.UUID, look_id: uuid.UUID, tap: int, group: int, asks: list[str]
) -> list[str] | None:
    """Which shots of the ``group`` are made together: ``asks``, unless a message that came twice
    was first (row J2). None once the tap is an old one. Commits."""
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    look = _look(thread, look_id)
    if look is None or look["tap"] != tap:
        db.rollback()
        return None
    chosen = look.get("chosen") or {}
    if str(group) not in chosen:
        chosen = {**chosen, str(group): asks}
        looks = {**thread.state[STATE_KEY], str(look_id): {**look, "chosen": chosen}}
        thread.state = {**thread.state, STATE_KEY: looks}
    db.commit()
    return list(chosen[str(group)])


def make_shot(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    ask_id: uuid.UUID,
    tap: int,
    waited: int,
) -> str:
    """Buys the clip of one shot, after its picture is drawn (row L5)."""
    with sync_session() as db:
        code, thread_id = None, None
        try:
            edit, look = _opened(db, owner_id, item_id, look_id)
            thread_id = edit.thread.id
            if look["tap"] != tap or str(ask_id) in (look.get("refused") or {}):
                return "skipped"
            if not visual_asks.enabled_for(owner_id):
                raise AskRefused("ask_unavailable")
            db.rollback()
            if waited < _WAITS:
                drawn = visual_previews.want(db, owner_id, item_id, ask_id)
                db.rollback()
                if drawn["state"] == "drawing":
                    # Waiting for its turn does not count: a long video has many pictures.
                    step = 0 if drawn.get("queued") else 1
                    enqueue(owner_id, item_id, look_id, [ask_id], tap, max(1, waited + step))
                    return "waits"
            edit, look = _opened(db, owner_id, item_id, look_id)
            drawn_like_it = visual_previews.frame(edit.thread, str(ask_id)) is not None
            if look.get("photo_id") and not drawn_like_it:
                # The words say "the look of her photo", and only the picture has seen it.
                gone = photo(db, edit, str(look_id)) is None
                raise AskRefused("look_photo_gone" if gone else "ask_unavailable")
            db.rollback()
            row = next(
                row
                for row in _view(db, owner_id, item_id, look_id)["asks"]
                if row["ask_id"] == str(ask_id)
            )
            if row["estimate_usd"] is None:
                raise AskRefused("ask_clip_gone")
            usd = Decimal(row["estimate_usd"])
            db.rollback()
            visual_asks.make(db, owner_id, item_id, ask_id, estimate_usd=usd, with_preview=True)
            return "made"
        except StopIteration:
            return "gone"
        except (AskRefused, GroupRefused, scene_placement.PlacementRefused, HTTPException) as exc:
            code = getattr(exc, "code", None) or "ask_unavailable"
        db.rollback()
        log.warning("visual_looks.shot_not_made", look_id=str(look_id), code=code)
        if thread_id is not None:
            _change(db, thread_id, look_id, tap, refused={str(ask_id): code})
        return "refused"


# ── Reading and placing ─────────────────────────────────────────────────────────


def _view(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    told: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """The look as its card shows it. Only reads. ``told``: why a finished clip is not placed."""
    edit, look = _opened(db, owner_id, item_id, look_id)
    base = visual_asks._opened(db, edit)
    kept = (edit.thread.state or {}).get(visual_asks.STATE_KEY) or {}
    refused, waiting, rows = look.get("refused") or {}, [], []
    for ask_id in look["asks"]:
        if ask_id not in kept:
            continue
        found = visual_asks._takes(db, owner_id, item_id, uuid.UUID(ask_id))
        take, state = visual_asks._shown(kept[ask_id], found)
        row = visual_asks._view(db, edit, base, kept[ask_id], take, state, None)
        # Bought by this tap once there is a take of it that has not failed.
        on_its_way = look["tap"] > 0 and ask_id not in refused
        if row["state"] == "offered" and row["start_s"] is not None and on_its_way:
            waiting.append(ask_id)
            row["state"] = "making"
        elif row["state"] == "offered" and ask_id in refused:
            row["state"], row["code"] = "failed", refused[ask_id]
        elif row["state"] == "ready":
            row["code"] = row["code"] or (told or {}).get(ask_id)
        rows.append(row)
    # A finished clip that only waits for its turn is still on its way.
    states = [
        "making"
        if row["state"] == "ready" and row["code"] in (None, scene_placement.BUSY)
        else row["state"]
        for row in rows
    ]
    here = [row for row in rows if row["start_s"] is not None]
    missing = [row for row in here if _can_be_made(row)]
    return {
        **{"look_id": look["look_id"], "title": look["title"], "request": look["request"]},
        "state": _state(states),
        "shots": len(here),
        "of": len(visual_asks.shown_clips(edit, base.projected)),
        "placed": states.count("placed"),
        "missing": len(missing),
        "estimate_usd": str(sum(Decimal(row["estimate_usd"]) for row in missing))
        if missing
        else None,
        "asks": rows,
        "waiting": waiting,
    }


def _state(states: list[str]) -> str:
    for state in ("making", "placed", "ready", "removed", "offered", "failed"):
        if state in states:
            # A tap that made some leaves the others failed, never offered.
            return "removed" if state == "ready" else state
    return "failed"


def read(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, look_id: uuid.UUID
) -> dict[str, Any]:
    """The look, after its finished clips are placed as an ask's own card would do it."""
    view = _view(db, owner_id, item_id, look_id)
    settled = [row for row in view["asks"] if row["state"] in ("ready", "making")]
    _send_again(db, owner_id, item_id, look_id, view.pop("waiting"))
    told: dict[str, str | None] = {}
    for row in settled:
        if row["state"] == "ready" and not row["code"]:
            answer = visual_asks.read(db, owner_id, item_id, uuid.UUID(row["ask_id"]))
            told[row["ask_id"]] = answer["code"]
        elif row["state"] == "making":
            edit = visual_asks._open(db, owner_id, item_id, lock=False)
            ask_id = uuid.UUID(row["ask_id"])
            tried = visual_asks._takes(db, owner_id, item_id, ask_id)
            visual_asks.nudge(db, edit, visual_asks._ask(edit, item_id, ask_id), tried)
    if told:
        db.rollback()
        view = _view(db, owner_id, item_id, look_id, told)
        view.pop("waiting")
    return view


def _send_again(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, look_id: uuid.UUID, waiting: list[str]
) -> None:
    """Row L7."""
    if not waiting:
        return
    edit, look = _opened(db, owner_id, item_id, look_id)
    now, sends = datetime.now(UTC), look.get("sends") or 1
    moved = [datetime.fromisoformat(look["sent_at"]), visual_asks._last_order(db, item_id)]
    moved.append(visual_previews.last_drawn(edit.thread, str(look_id)))
    if now - max(at for at in moved if at) < _LOST_AFTER:
        return
    thread_id, tap = edit.thread.id, look["tap"]
    db.rollback()
    if sends >= _SENDS:
        _change(db, thread_id, look_id, tap, refused=dict.fromkeys(waiting, "ask_unavailable"))
        return
    if _change(db, thread_id, look_id, tap, sends=sends + 1, sent_at=now.isoformat()):
        _enqueue_all(owner_id, item_id, look_id, waiting, tap, look.get("groups") or [])


def place(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, look_id: uuid.UUID) -> None:
    """Every finished clip of it into the video again, also over newer versions: she picked it."""
    rows = _view(db, owner_id, item_id, look_id)["asks"]
    db.rollback()
    refused: AskRefused | None = None
    done = 0
    for row in rows:
        if row["state"] not in ("ready", "removed") or row["start_s"] is None:
            continue
        try:
            visual_asks.place(db, owner_id, item_id, uuid.UUID(row["ask_id"]), replace=True)
            done += 1
        except AskRefused as exc:
            db.rollback()
            refused = exc
    if refused is not None and not done:
        raise refused


def remove(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, look_id: uuid.UUID) -> None:
    edit, look = _opened(db, owner_id, item_id, look_id)
    kept = (edit.thread.state or {}).get(visual_asks.STATE_KEY) or {}
    ids = [uuid.UUID(ask_id) for ask_id in look["asks"] if ask_id in kept]
    db.rollback()
    visual_asks.remove(db, owner_id, item_id, *ids)
