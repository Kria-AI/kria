"""A picture change a creator asked for in her own words, over one clip of her video.

An ask lives in its chat's state (`STATE_KEY`): the kind, her words, the instruction for the model
and the clip it is about. `make` is the only thing that buys. The finished clip plays as a muted
picture over that clip, whose own footage stays as it is. In a Talking or Voiceover edit it is bound
to seconds of her footage instead (`footage_changes.py`). docs/pipelines/visual-asks.md has the wire
contract and what can go wrong; the numbers here are its rows.
"""

from __future__ import annotations

import copy
import hashlib
import math
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_UP, Decimal
from pathlib import Path
from typing import Any, Literal

import structlog
from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, object_session

from app import storage
from app.agents._runtime import RunContext
from app.agents.model_registry import IMAGE_MODEL
from app.config import settings
from app.database import sync_session
from app.kria.reply_language import say
from app.models import CreationThread, GeneratedMediaOperation, PlanItemAsset, User
from app.pipeline import boundary_pictures, generated_clip
from app.services import (
    clip_inputs,
    cutaways,
    effect_groups,
    fal_video_jobs,
    footage_changes,
    reference_frames,
    scene_clips,
    scene_placement,
    shot_pieces,
    shot_versions,
    transitions,
    visual_checks,
    visual_previews,
    visual_stills,
)
from app.services import effect_group_takes as takes
from app.services import illustrated_intro as intro
from app.services.client_protocol import CLIP_EDITS_FEATURE, current_client_features
from app.services.effect_group_takes import GroupRefused
from app.services.effect_routing import HAPPY_WAN_EDIT, HAPPY_WAN_PRIME_T2V
from app.services.fal_video_jobs import (
    USD_PER_SECOND,
    VideoJobRefused,
    quote_video_job,
    submit_video_job,
    usd,
)
from app.services.frame_inputs import FrameInput, FrameRefused, load_frame
from app.services.generated_media_consent import longest_footage_s, require_footage_consent
from app.services.generated_scenes import (
    add_scene_visual,
    enqueue_poster,
    inspect_full_screen_video,
    scene_clips_available,
    scene_video_path,
    store_verified_video,
)
from app.services.reference_frames import Framing, ReferenceFrameError
from app.services.scene_placement import BUSY, Editable
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull, require_room_sync

log = structlog.get_logger(__name__)

STATE_KEY = "visual_asks"
MAX_KEPT = 400  # a look has one for every shot
MAX_REQUEST_CHARS = 400
MAX_PROMPT_CHARS = 1200
Kind = Literal["change_clip", "new_clip", "add_graphic"]
_NAMESPACE = uuid.UUID("5d0b0f43-7f0b-5a86-9b2f-1c3a5e6d2f10")
_FACTS = visual_checks.FACTS
_BLOCK = "visual-"
SHARED = "shared"  # on a request for several shots at once (`visual_shared.py`)
_SHORTEST_S = {"change_clip": 2, "new_clip": 3}
# Up to this much is cut and ordered while her tap waits. More goes to the render worker.
_AT_ONCE_S = 5
# A photo shown for longer than this is made into a moving clip, also for a look.
_SHORT_PHOTO_S = 2.0
_CUTTING = threading.Lock()  # one encode at a time in a worker: the small machine has 1 GB
# A part whose message was lost is ordered again this long after the video's last paid clip.
_LOST_AFTER, _SENDS = timedelta(minutes=4), 3
_MAX_JOINED_BYTES = 480 * 1024 * 1024  # a phone takes 512 MB (`phone_visuals`)
_MODEL = {"change_clip": HAPPY_WAN_EDIT, "new_clip": HAPPY_WAN_PRIME_T2V}
_RATIO = {"portrait": "9:16", "landscape": "16:9"}
_FRAME_S = intro.FRAME_S


class AskRefused(ValueError):
    """``code`` is stable for callers."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def message(code: str) -> str:
    told = {
        "ask_not_found": lambda: say(
            en="This request is no longer here. Ask again in the chat.",
            tr="Bu istek artık yok. Sohbette yeniden iste.",
        ),
        "ask_unavailable": lambda: say(
            en="Kria can't make this right now. Try again later.",
            tr="Kria bunu şu anda yapamıyor. Daha sonra yeniden dene.",
        ),
        "unsupported_client": lambda: say(
            en="Update Kria to continue.", tr="Devam etmek için Kria'yı güncelle."
        ),
        "ask_clip_gone": lambda: say(
            en="That clip is no longer in your video, or it shows something else now. Ask again.",
            tr="O klip artık videonda değil ya da başka bir şey gösteriyor. Yeniden iste.",
        ),
        "look_photo_gone": lambda: say(
            en="I can't find that photo in this video's Visuals. Add it again and tell me.",
            tr="O fotoğrafı bu videonun Görsellerinde bulamıyorum. Yeniden ekleyip söyle.",
        ),
        "ask_changed": lambda: say(
            en="The clip has changed. Check it and tap again.",
            tr="Klip değişti. Kontrol edip yeniden dokun.",
        ),
        "ask_no_room": lambda: say(
            en="Another picture already plays over that clip. Move it or take it out first.",
            tr="O klibin üzerinde zaten başka bir görsel var. Önce onu taşı ya da çıkar.",
        ),
        "ask_clip_unusable": lambda: say(
            en="Kria can't change this clip. Tilted clips, cards, split screen and a replaced "
            "background don't work with this yet.",
            tr="Kria bu klibi değiştiremiyor. Eğilmiş, bölünmüş ekranda ya da kart olan ve arka "
            "planı değişmiş kliplerle bu henüz çalışmıyor.",
        ),
        "ask_no_words": lambda: say(
            en="Describe only the picture. Add titles and captions in the editor.",
            tr="Yalnızca görüntüyü anlat. Başlık ve altyazıları düzenleyicide ekle.",
        ),
        "idea_gone": lambda: say(
            en="This shot changed since the idea was written. Ask for new ideas.",
            tr="Bu fikir yazıldığından beri çekim değişti. Yeni fikirler iste.",
        ),
        "graphic_failed": lambda: say(
            en="This animation could not be made. You can try again.",
            tr="Bu animasyon yapılamadı. Yeniden deneyebilirsin.",
        ),
        "graphic_limit": lambda: say(
            en="You've reached today's limit for new animations. Try again tomorrow.",
            tr="Bugünkü yeni animasyon sınırına ulaştın. Yarın yeniden dene.",
        ),
        "graphics_full": lambda: say(
            en="There are too many pictures and animations in this video. Take one out first.",
            tr="Bu videoda çok fazla görsel ve animasyon var. Önce birini çıkar.",
        ),
        "ask_failed": lambda: say(
            en="This clip could not be made. You can try again.",
            tr="Bu klip yapılamadı. Yeniden deneyebilirsin.",
        ),
        "ask_not_good": lambda: say(
            en="This clip didn't come out well. You can still use it, or ask for it again in the "
            "chat.",
            tr="Bu klip iyi çıkmadı. Yine de kullanabilir ya da sohbette yeniden isteyebilirsin.",
        ),
        "visuals_full": lambda: say(
            en="Your Visuals are full. Delete some, then try again.",
            tr="Görsellerin dolu. Birkaçını sil, sonra yeniden dene.",
        ),
        "busy": lambda: say(
            en="Kria is still working on this video. Try again in a moment.",
            tr="Kria hâlâ bu video üzerinde çalışıyor. Birazdan yeniden dene.",
        ),
    }
    return told.get(code, told["ask_unavailable"])()


# ── Who may ─────────────────────────────────────────────────────────────────────


def enabled_for(user_id: object) -> bool:
    return settings.visual_asks_for(user_id) and cutaways.closed_reason(user_id) is None


def available(user_id: object, features: frozenset[str] | None = None) -> bool:
    """``features``: of the app the message came from; the calling app's when left out."""
    shown = current_client_features() if features is None else features
    return bool(
        enabled_for(user_id) and CLIP_EDITS_FEATURE in shown and scene_clips_available(user_id)
    )


# ── The clip it is about ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Seat:
    """One clip as the video shows it now."""

    slot_id: str
    media_id: str
    in_s: float
    crop: tuple[float, float, float, float] | None
    canvas: str
    start_s: float
    length_s: float
    rate: float = 1.0  # how fast the video plays her footage
    hold_s: float = 0.0  # how long its last picture stands still at the end
    most_s: int | None = None  # no more than this can be changed

    @property
    def names(self) -> tuple[str, ...]:
        """What the recipe and the editor call it, piece by piece."""
        return (self.slot_id,)

    @property
    def footage(self) -> list[Any]:
        """What must be the same when the tap comes. The clip may have moved."""
        played = [round(self.rate, 4)] if self.rate != 1 else []
        return [self.media_id, round(self.in_s, 3), list(self.crop or ()), self.canvas, *played]

    def source_s(self, at_s: float) -> float:
        """The second of her file that the clip shows ``at_s`` after its start."""
        return self.in_s + min(at_s, self.length_s - self.hold_s) * self.rate


def seat(edit: Editable, shown: dict[str, Any], slot_id: str, kind: Kind) -> Seat:
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    row = next(
        (
            row
            for row in _variant_slots(shown, edit.job)
            if str(row.get("slot_id")) == slot_id and not row.get("removed")
        ),
        None,
    )
    at = next((s for s in scene_clips.timeline(edit.job, shown) if s.slot_id == slot_id), None)
    if row is None or at is None:
        raise AskRefused("ask_clip_gone")
    length_s, most_s = at.end_s - at.start_s, shot_pieces.LONGEST_S
    if kind == "change_clip":
        if (
            row.get("media_kind") not in (None, "video", "image")
            or row.get("tilt")
            or row.get("layout") == "supporting_card"
        ):
            raise AskRefused("ask_clip_unusable")
        most_s = _most_s(edit)
    crop, rate = row.get("source_crop"), float(row.get("playback_rate") or 1.0)
    return Seat(
        slot_id=slot_id,
        media_id=str(row["media_id"]),
        in_s=float(row.get("in_s") or 0.0),
        crop=tuple(round(crop[k], 6) for k in ("x", "y", "width", "height")) if crop else None,
        canvas=intro._canvas(edit),
        start_s=at.start_s,
        length_s=length_s,
        rate=rate if abs(rate - 1) > 1e-6 else 1.0,
        hold_s=min(length_s, float(row.get("freeze_hold_s") or 0)),
        most_s=most_s,
    )


@dataclass(frozen=True)
class FootageSeat(Seat):
    """Seconds of her footage in a Talking or Voiceover edit. ``start_s`` is where the video first
    plays them and ``length_s`` counts in her footage, pauses cut out of it too."""

    clips: tuple[str, ...] = ()
    pauses: tuple[float, ...] = ()  # seconds after its start where nobody speaks

    @property
    def names(self) -> tuple[str, ...]:
        return self.clips

    @property
    def footage(self) -> list[Any]:
        return [*super().footage, round(self.in_s + self.length_s, 3)]


def find(
    edit: Editable,
    shown: dict[str, Any],
    slot_id: str,
    kind: Kind,
    part: tuple[float, float] | None = None,
) -> Seat:
    """The clip ``slot_id`` of any video a change can be asked for. ``part``: only these seconds of
    the video, in a Talking or Voiceover edit, where one clip can be the whole video."""
    if edit.host == "montage":
        return seat(edit, shown, slot_id, kind)
    shot = next((s for s in footage_changes.shots(edit, shown) if slot_id in s.clips), None)
    if shot is None:
        raise AskRefused("ask_clip_gone")
    if kind != "change_clip" or shot.canvas is None:
        raise AskRefused("ask_clip_unusable")
    if part is not None:
        shot = footage_changes.part_of(edit, shown, slot_id, *part) or shot
    return _on_footage(edit, shown, shot)


def _on_footage(
    edit: Editable, shown: dict[str, Any], shot: footage_changes.Stretch
) -> FootageSeat:
    return FootageSeat(
        slot_id=shot.slot_id,
        media_id=shot.media_id,
        in_s=round(shot.in_s, 3),
        crop=shot.crop,
        canvas=shot.canvas,
        start_s=shot.start_s,
        length_s=shot.out_s - shot.in_s,
        most_s=_most_s(edit),
        clips=shot.clips,
        pauses=footage_changes.pauses(edit, shown, shot),
    )


def _most_s(edit: Editable) -> int | None:
    """How much of one clip may leave for fal."""
    return longest_footage_s(object_session(edit.thread).get_one(User, edit.thread.creator_id))


def still(edit: Editable, shown: dict[str, Any], asked: dict[str, Any]) -> Seat:
    """The clip of a kept ask or idea as the video shows it now. Refuses one that is gone or shows
    something else."""
    if edit.host == "montage":
        now = seat(edit, shown, asked["slot_id"], asked["kind"])
        if now.footage != asked["footage"]:
            raise AskRefused("ask_clip_gone")
        return now
    in_s, out_s = asked["footage"][1], asked["footage"][-1]
    changed = (in_s, in_s + _whole_frames(out_s - in_s, _most_s(edit)))
    shot = footage_changes.still_plays(edit, shown, asked["footage"], changed)
    if shot is None:
        raise AskRefused("ask_clip_gone")
    return _on_footage(edit, shown, shot)


def covers(place: Seat) -> float:
    """Whole frames, so the result never shows over the next clip (row 6)."""
    return _whole_frames(place.length_s, place.most_s)


def _whole_frames(length_s: float, most_s: int | None) -> float:
    lasts_s = length_s if most_s is None else min(length_s, most_s)
    return math.floor(lasts_s / _FRAME_S + 1e-6) * _FRAME_S


def _pieces(place: Seat, kind: Kind) -> list[shot_pieces.Piece]:
    """What is bought for the clip, in order: mostly one piece."""
    afford = int(
        Decimal(str(settings.ai_fal_max_request_usd)) / USD_PER_SECOND[_MODEL[kind]]["720p"]
    )
    shortest_s = _SHORTEST_S[kind]
    longest_s = max(shortest_s + 1, min(shot_pieces.LONGEST_S, afford))
    quiet = place.pauses if isinstance(place, FootageSeat) else ()
    half_s = shot_pieces.FADE_FRAMES / shot_pieces.FPS / 2  # the middle of the fade is in the pause
    cuts = [at_s - half_s for at_s in quiet]
    return shot_pieces.pieces(
        covers(place),
        cuts,
        longest_s=longest_s,
        shortest_s=shortest_s,
        exact=kind == "change_clip",
    )


def _seconds(place: Seat, kind: Kind) -> int:
    """For the card, which shows whole ones."""
    return round(sum(piece.seconds for piece in _pieces(place, kind)))


def _price(place: Seat, kind: Kind) -> Decimal:
    rate = USD_PER_SECOND[_MODEL[kind]]["720p"]
    whole = sum((usd(rate, piece.seconds) for piece in _pieces(place, kind)), Decimal(0))
    return whole.quantize(Decimal("0.01"), ROUND_UP)


def _opened(db: Session, edit: Editable) -> Any:
    return takes.as_opened(edit, scene_placement._head(db, edit, lock=False))


def _pictures(edit: Editable, base: Any) -> list[dict[str, Any]]:
    """The pictures over the clips. The open draft's own when it has any: the revision under it is
    the last Save's."""
    drafted = (base.prior_payload or {}).get("visual_blocks")
    if drafted is not None:
        return copy.deepcopy(drafted)
    return intro._lane(edit, base.projected, "visual_blocks")


def _groups(base: Any) -> list[dict[str, Any]]:
    return copy.deepcopy(base.projected.get(effect_groups.KEY) or [])


def _in_the_way(edit: Editable, base: Any, place: Seat) -> list[dict[str, Any]]:
    """The pictures over the seconds it needs, without the AI version of a clip it shares a
    transition with (row S8). Only an earlier ask's may be replaced (row 9). Over footage nothing
    is: every card stays on top of it (row T3)."""
    from app.services import visual_graphics  # noqa: PLC0415

    if edit.host != "montage":
        return []
    end = place.start_s + covers(place)
    shown = scene_clips.timeline(edit.job, base.projected)
    over = [
        row
        for row in _pictures(edit, base)
        if float(row["start_s"]) < end - 1e-6
        and float(row["end_s"]) > place.start_s + 1e-6
        and not visual_graphics.is_row(row.get("id"))  # it plays on top (row G3)
        and not shot_versions.of_another(row, shown, place.slot_id)
    ]
    if any(not str(row.get("id")).startswith(_BLOCK) for row in over):
        raise AskRefused("ask_no_room")
    return over


def _open(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, lock: bool) -> Editable:
    try:
        intro.owned_item(db, owner_id, item_id)
        return scene_placement.editable(db, owner_id, item_id, lock=lock)
    except (ValueError, scene_placement.PlacementRefused):
        raise AskRefused("ask_not_found") from None


def check(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    slot_id: str,
    kind: Kind,
    part: tuple[float, float] | None = None,
) -> tuple[Seat, str | None]:
    """The clip an ask from chat is about and its picture, or why it cannot be changed. Buys
    nothing."""
    edit = _open(db, owner_id, item_id, lock=False)
    base = _opened(db, edit)
    place = find(edit, base.projected, slot_id, kind, part)
    _in_the_way(edit, base, place)
    file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
    db.rollback()  # reading footage holds no connection
    return place, visual_stills.of_shot(owner_id, item_id, place, file)


# ── What is kept ────────────────────────────────────────────────────────────────


def record(
    ask_id: uuid.UUID,
    item_id: uuid.UUID,
    kind: Kind,
    request: str,
    prompt: str,
    place: Seat,
    *,
    line: str = "",
    still: str | None = None,
) -> dict[str, Any]:
    return {
        **{"ask_id": str(ask_id), "item_id": str(item_id), "kind": kind},
        **{"request": request, "prompt": prompt, "slot_id": place.slot_id},
        **{"footage": place.footage, "line": line, "still": still},
    }


def with_record(state: dict[str, Any] | None, ask: dict[str, Any]) -> dict[str, Any]:
    previous = (state or {}).get(STATE_KEY) or {}
    kept_ask = previous.get(ask["ask_id"])
    if isinstance(kept_ask, dict) and kept_ask.get("order"):
        stored = {**ask, "order": kept_ask["order"]}
    else:
        nxt = (
            max(
                (int(row.get("order") or 0) for row in previous.values() if isinstance(row, dict)),
                default=0,
            )
            + 1
        )
        stored = {**ask, "order": nxt}
    kept = {**previous, ask["ask_id"]: stored}
    # The database keeps an object's keys in no order of ours, so the order is on each ask.
    newest = sorted(kept.items(), key=lambda row: _order(row[1]))[-MAX_KEPT:]
    return {**(state or {}), STATE_KEY: dict(newest)}


def kept_asks(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every ask we still have, oldest first."""
    return sorted(((state or {}).get(STATE_KEY) or {}).values(), key=_order)


def _order(ask: dict[str, Any]) -> int:
    try:
        return int(ask.get("order") or 0)
    except (TypeError, ValueError):
        return 0


def _newer_over(edit: Editable, replaced: set[str], ask: dict[str, Any]) -> bool:
    """True when a ``visual-`` block over the clip belongs to a later ask, which an older one must
    not replace (row 9). An ask we no longer have is older than all we do have."""
    mine = _order(ask)
    kept = (edit.thread.state or {}).get(STATE_KEY) or {}
    for row_id in replaced:
        other = kept.get(shot_versions.ask_of(row_id))
        if isinstance(other, dict) and _order(other) > mine:
            return True
    return False


def _ask(edit: Editable, item_id: uuid.UUID, ask_id: uuid.UUID) -> dict[str, Any]:
    ask = ((edit.thread.state or {}).get(STATE_KEY) or {}).get(str(ask_id))
    if not isinstance(ask, dict) or ask.get("item_id") != str(item_id):
        raise AskRefused("ask_not_found")
    return ask


def _takes(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID
) -> list[GeneratedMediaOperation]:
    """Every take of this ask, the newest last. One it shares with others counts until it is split
    into a take for each of them (row J3)."""
    noted = GeneratedMediaOperation.request_metadata
    return list(
        db.scalars(
            select(GeneratedMediaOperation)
            .where(
                GeneratedMediaOperation.user_id == owner_id,
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.capability == "video",
                or_(
                    noted[_FACTS]["ask_id"].astext == str(ask_id),
                    noted[SHARED]["asks"].contains([str(ask_id)])
                    & (GeneratedMediaOperation.state != "ready"),
                ),
            )
            .order_by(GeneratedMediaOperation.created_at)
        )
    )


def _placed(edit: Editable, base: Any, ask_id: uuid.UUID) -> bool:
    if edit.host != "montage":
        return any(
            group["id"] == f"{_BLOCK}{ask_id}" and not group["placement"]["bypassed"]
            for group in footage_changes.footage_groups(_groups(base))
        )
    return any(row.get("id") == f"{_BLOCK}{ask_id}" for row in _pictures(edit, base))


# ── Buying ──────────────────────────────────────────────────────────────────────


def make(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    *,
    estimate_usd: Decimal,
    with_preview: bool = False,
) -> None:
    """Buy the clip she saw the price of. A tap while one is made, or once one is finished, buys
    nothing (row 3). ``with_preview``: she saw the preview, so the clip follows it (row W3). A long
    clip is ordered here and made in the worker (rows N1 to N9)."""
    from app.services import visual_graphics  # noqa: PLC0415

    edit = _open(db, owner_id, item_id, lock=False)
    ask = _ask(edit, item_id, ask_id)
    kind: Kind = ask["kind"]
    if visual_graphics.is_graphic(ask):
        visual_graphics.again(db, owner_id, item_id, ask)
        return
    tried = _takes(db, owner_id, item_id, ask_id)
    if _shown(ask, tried)[1] not in ("offered", "failed"):
        return
    base = _opened(db, edit)
    place = still(edit, base.projected, ask)
    over = {row["id"] for row in _in_the_way(edit, base, place)}
    if _newer_over(edit, over, ask):
        raise AskRefused("ask_no_room")
    if _price(place, kind) > estimate_usd:
        raise AskRefused("ask_changed")
    plan = _pieces(place, kind)
    file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
    if kind == "change_clip" and file is None:
        raise AskRefused("ask_clip_unusable")
    if kind == "change_clip" and covers(place) > _AT_ONCE_S:
        require_footage_consent(db.get_one(User, owner_id, populate_existing=True), covers(place))
        _order_pieces(db, edit, ask, plan, with_preview=with_preview)
        return
    if ask.get("pieces"):  # it was longer then
        edit, ask = _marked(db, edit, ask, pieces=None)
    [whole] = plan
    preview = visual_previews.frame(edit.thread, str(ask_id)) if with_preview else None
    ctx = RunContext(creator_id=str(owner_id), plan_item_id=str(item_id), job_id=str(edit.job.id))
    db.rollback()  # reading footage holds no lock and no connection
    if _needs_no_clip(ask, place, file, preview):
        _still(owner_id, item_id, ask, place, whole, preview)
        return
    source, trim_s = None, 0.0
    if kind == "change_clip":
        source, trim_s = _piece(owner_id, item_id, file, place, whole)
    payload = _payload(ask, place, whole, preview)
    facts = _facts(ask, asdict(place), whole, trim_s)
    nth = sum(shot_pieces.piece_of(take) is None for take in tried)
    _buy(db, ctx, kind, payload, source, facts, nth=nth, preview=preview)


def _needs_no_clip(ask: dict[str, Any], place: Seat, file: Any, preview: Any) -> bool:
    """A photo stands still, so for a look the picture she saw is all there is to show. On a longer
    one the grain or the brush of the look should move, and an ask of its own may be to move it."""
    look = ask.get("look_id") and preview is not None and file is not None and file.photo
    return bool(look and covers(place) <= _SHORT_PHOTO_S)


def _still(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    ask: dict[str, Any],
    place: Seat,
    whole: shot_pieces.Piece,
    preview: FrameInput,
) -> None:
    """The take of a short photo, made here of its picture (row L16)."""
    key = uuid.uuid5(_NAMESPACE, f"{ask['ask_id']}:still:{whole.frames}:{preview.pixel_hash}")
    ratio = _RATIO[place.canvas]
    canvas = fal_video_jobs._CANVASES[ratio]
    with tempfile.TemporaryDirectory(prefix="visual-still-") as directory:
        picture, clip = Path(directory) / "picture.png", Path(directory) / "still.mp4"
        try:
            picture.write_bytes(load_frame(owner_id, item_id, preview))
        except FrameRefused:
            raise AskRefused("ask_unavailable") from None
        with _CUTTING:
            generated_clip.still_copy(picture, clip, canvas, frames=whole.frames)
        video = inspect_full_screen_video(clip, canvas)
        path = scene_video_path(owner_id, item_id, key, video.sha256)
        stored = store_verified_video(clip, path, sha256=video.sha256)
    with sync_session() as db:
        fal_video_jobs._lock_for_a_visual(db, owner_id, item_id)
        if db.get(GeneratedMediaOperation, key) is not None:  # two messages at once (row L4)
            return
        facts, payload = _facts(ask, asdict(place), whole, 0.0), {"aspect_ratio": ratio}
        operation = _free_take(
            key, owner_id, item_id, IMAGE_MODEL, preview.pixel_hash, facts, payload=payload
        )
        db.add(operation)
        add_scene_visual(db, operation, video, stored, prompt="", title="", cutaway=True)
        asset_id = operation.asset_id
        db.commit()
    enqueue_poster(asset_id)


def _payload(
    ask: dict[str, Any], place: Seat, piece: shot_pieces.Piece, preview: FrameInput | None
) -> dict[str, Any]:
    return {
        **{"prompt": _words(ask["prompt"], preview), "duration": piece.seconds},
        **{"resolution": "720p", "aspect_ratio": _RATIO[place.canvas], "audio": False},
    }


def _facts(
    ask: dict[str, Any], seat: dict[str, Any], piece: shot_pieces.Piece, trim_s: float
) -> dict[str, Any]:
    return {
        **{"ask_id": ask["ask_id"], "request": ask["request"], "trim_s": trim_s},
        **{"covers_s": piece.covers_s, "seat": seat},
    }


def _words(prompt: str, preview: FrameInput | None) -> str:
    return f"{visual_checks.FOLLOWS}{prompt}" if preview else prompt


def _buy(
    db: Session,
    ctx: RunContext,
    kind: Kind,
    payload: dict[str, Any],
    source: clip_inputs.ClipInput | None,
    facts: dict[str, Any],
    *,
    nth: int,
    preview: FrameInput | None = None,
) -> None:
    """``nth``: how many takes there were, so two taps, or a message that comes twice, are one."""
    part = f":{facts['piece'][0]}-{facts['piece'][1]}" if "piece" in facts else ""
    try:
        quoted = quote_video_job(_MODEL[kind], payload, source=source, reference=preview)
        submit_video_job(
            db,
            owner_id=uuid.UUID(ctx.creator_id),
            item_id=uuid.UUID(ctx.plan_item_id),
            take_key=uuid.uuid5(_NAMESPACE, f"{facts['ask_id']}{part}:{nth}").hex,
            model=_MODEL[kind],
            payload=payload,
            approved_digest=quoted.approved_digest,
            ctx=ctx,
            source=source,
            reference=preview,
            metadata={_FACTS: facts},
        )
    except VisualsFull:
        raise AskRefused("visuals_full") from None
    except VideoJobRefused as exc:
        changed = exc.code in ("take_conflict", "digest_mismatch")
        raise AskRefused("ask_changed" if changed else "ask_unavailable") from None


def remake(operation_id: uuid.UUID) -> str:
    """Make a clip that did not come out well once more, by itself (rows C3 to C6). When that is not
    possible, she gets to see the first one."""
    with sync_session() as db:
        take = db.get(GeneratedMediaOperation, operation_id)
        if take is None or not visual_checks.remake_is_due(take):
            return "skipped"
        owner_id, item_id = take.user_id, take.plan_item_id
        facts, metadata = take.request_metadata[_FACTS], dict(take.request_metadata)
        ask_id = uuid.UUID(facts["ask_id"])
        part = shot_pieces.piece_of(take)
        every = _takes(db, owner_id, item_id, ask_id)
        tried, nth = _of(every, part), sum(shot_pieces.piece_of(row) == part for row in every)
        if not tried or tried[-1].id != take.id:
            return "skipped"
        payload = {**metadata["payload"]}
        kept, followed = metadata.get("source"), metadata.get("reference")
        preview = FrameInput(**followed) if followed else None
        if better := visual_checks.again(take):
            payload["prompt"] = _words(better, preview)
        try:
            if not enabled_for(owner_id):
                raise AskRefused("ask_unavailable")
            edit = _open(db, owner_id, item_id, lock=False)
            ask, base = _ask(edit, item_id, ask_id), _opened(db, edit)
            place = still(edit, base.projected, ask)
            if _newer_over(edit, {row["id"] for row in _in_the_way(edit, base, place)}, ask):
                raise AskRefused("ask_no_room")
            ids = {"creator_id": str(owner_id), "plan_item_id": str(item_id)}
            ctx = RunContext(**ids, job_id=str(edit.job.id))
            db.rollback()  # sending footage holds no lock
            source = clip_inputs.ClipInput(**kept) if kept else None
            facts = {**facts, "remake_of": str(operation_id)}
            if moved := facts.pop(visual_checks.SENT_TRIM, 0.0):  # of a shared one (row J7)
                facts["trim_s"] += moved
            _buy(db, ctx, ask["kind"], payload, source, facts, nth=nth, preview=preview)
        except (AskRefused, GroupRefused, scene_placement.PlacementRefused, HTTPException) as exc:
            db.rollback()
            log.warning(
                "visual_asks.not_made_again",
                operation_id=str(operation_id),
                reason=getattr(exc, "code", type(exc).__name__),
            )
            take = db.get(
                GeneratedMediaOperation, operation_id, with_for_update=True, populate_existing=True
            )
            if take is not None:
                visual_checks.give_up(take)
                db.commit()
                if part is not None:
                    shot_pieces.settled(take)
            return "refused"
    return "made"


def _piece(
    owner_id: uuid.UUID, item_id: uuid.UUID, file: Any, place: Seat, part: shot_pieces.Piece
) -> tuple[clip_inputs.ClipInput, float]:
    """The footage under one part of the clip, and how far into it the part starts. One near the end
    of its file starts a little earlier, so that it has its whole seconds. A photo stands still for
    the whole piece."""
    folder = f"users/{owner_id}/plan/{item_id}/pool/pieces/"
    ratio, seconds = _RATIO[place.canvas], part.seconds
    with tempfile.TemporaryDirectory(prefix="visual-ask-") as directory:
        local, target = Path(directory) / "footage", Path(directory) / "piece.mp4"
        try:
            storage.download_generation_to_file(file.path, str(local), generation=file.generation)
            if file.photo:
                size = boundary_pictures.photo_size(local)
                crop = intro._within(place.crop, size, place.canvas)
                with _CUTTING:
                    still = clip_inputs.still_clip(
                        local, target, seconds=seconds, canvas=ratio, crop=crop
                    )
                return clip_inputs.store_clip(folder, still, seconds=seconds), 0.0
            probed = reference_frames._probe(local)
            size = reference_frames._upright_size(
                probed["width"], probed["height"], probed["rotation"]
            )
            wanted_s, until_s = place.source_s(part.start_s), None
            if place.hold_s:  # what comes after the freeze is never shown
                until_s = max(0.0, place.length_s - place.hold_s - part.start_s)
                start_s = max(0.0, min(wanted_s, place.source_s(place.length_s) - _FRAME_S))
            else:
                file_s = probed["pts"][-1] - probed["pts"][0] + _FRAME_S
                start_s = min(wanted_s, max(0.0, file_s - seconds * place.rate))
            trim_s = (wanted_s - start_s) / place.rate if until_s is None else 0.0
            with _CUTTING:
                piece = clip_inputs.cut_clip(
                    local,
                    target,
                    start_s=start_s,
                    seconds=seconds,
                    canvas=ratio,
                    crop=_shown_part(place, size, file.proxy_of),
                    needed_s=trim_s + part.covers_s,
                    rate=place.rate,
                    until_s=until_s,
                )
            kept = clip_inputs.store_clip(folder, piece, seconds=seconds)
        except (clip_inputs.ClipRefused, ReferenceFrameError, OSError, NotFound):
            raise AskRefused("ask_clip_unusable") from None
    return kept, round(trim_s, 6)


def _shown_part(place: Seat, size: tuple[int, int], original: tuple[int, int] | None) -> Framing:
    """What the video shows of the file. A phone's copy has black bars around a clip that is
    neither 16:9 nor 9:16, and her crop is of the clip without them."""
    left, top, width, height = (0, 0, *size)
    if original and all(original):
        left, top, width, height = boundary_pictures.inside_proxy(size, original)
    inner = intro._within(place.crop, (width, height), place.canvas)
    return Framing(
        x=(left + inner.x * width) / size[0],
        y=(top + inner.y * height) / size[1],
        width=inner.width * width / size[0],
        height=inner.height * height / size[1],
    )


def _state(take: GeneratedMediaOperation) -> Literal["making", "ready", "failed"]:
    if take.state == "ready" and (take.asset_id or shot_pieces.piece_of(take)):
        return "ready"
    return "making" if take.state in intro._MAKING else "failed"


def _seen(
    tried: list[GeneratedMediaOperation],
) -> tuple[GeneratedMediaOperation, Literal["making", "ready", "failed"]]:
    """The take she gets, and its state. While a bad one is made again it is still being made. Of
    two finished ones it is the one with fewer faults, then the newer (rows C1, C3 and C4)."""
    last = tried[-1]
    if _state(last) == "making" or (_state(last) == "ready" and visual_checks.remake_is_due(last)):
        return last, "making"
    ready = [take for take in reversed(tried) if _state(take) == "ready"]
    if not ready:
        return last, "failed"
    return min(ready, key=visual_checks.faults), "ready"


# ── A clip longer than one request ──────────────────────────────────────────────
#
# ``ask["pieces"]`` is the order of the last tap: which parts, and which of them to send again.


def _order_pieces(
    db: Session,
    edit: Editable,
    ask: dict[str, Any],
    plan: list[shot_pieces.Piece],
    *,
    with_preview: bool,
) -> None:
    """Parts that are finished from an earlier tap are not bought again (row N4)."""
    tap = (ask.get("pieces") or {}).get("tap", 0) + 1
    order = {
        **{"tap": tap, "plan": [piece.as_json() for piece in plan], "sends": 1},
        **{"with_preview": with_preview, "at": datetime.now(UTC).isoformat()},
    }
    try:
        edit, ask = _marked(db, edit, ask, pieces=order)
    except AskRefused as exc:
        if exc.code == BUSY:  # two taps at once are one
            return
        raise
    _send(db, edit, ask)


def _marked(
    db: Session, edit: Editable, ask: dict[str, Any], *, pieces: dict[str, Any] | None
) -> tuple[Editable, dict[str, Any]]:
    """Writes the order on the ask unless another one came since ``ask`` was read. Commits."""
    owner_id, item_id = edit.thread.creator_id, edit.item.id
    thread = db.get(CreationThread, edit.thread.id, with_for_update=True, populate_existing=True)
    asks = (thread.state or {}).get(STATE_KEY) or {}
    now = asks.get(ask["ask_id"])
    if now is None or now.get("pieces") != ask.get("pieces"):
        db.rollback()
        raise AskRefused("ask_not_found" if now is None else BUSY)
    written = {**now, "pieces": pieces}
    thread.state = {**thread.state, STATE_KEY: {**asks, ask["ask_id"]: written}}
    db.commit()
    return _open(db, owner_id, item_id, lock=False), written


def _of(tried: list[GeneratedMediaOperation], part: list[int] | None) -> Any:
    """The takes of one part, or those of the whole clip. A part that was joined is used up."""
    return [
        take
        for take in tried
        if shot_pieces.piece_of(take) == part and not take.request_metadata.get("joined_into")
    ]


@dataclass(frozen=True)
class _Order:
    """Where the parts of a tap are."""

    missing: list[int]  # not ordered at fal yet
    making: bool
    failed: bool
    chosen: list[GeneratedMediaOperation]  # every part, once all are finished


def _look_up(order: dict[str, Any], tried: list[GeneratedMediaOperation]) -> _Order:
    missing, chosen, making, failed = [], [], False, False
    for number, part in enumerate(order["plan"]):
        takes = _of(tried, part[:2])
        take, state = _seen(takes) if takes else (None, "missing")
        if state == "failed" and take.request_metadata[_FACTS]["tap"] != order["tap"]:
            state = "missing"  # this tap is a new try
        if state == "missing":
            missing.append(number)
        elif state == "ready":
            chosen.append(take)
        making, failed = making or state == "making", failed or state == "failed"
    return _Order(missing, making, failed, chosen if len(chosen) == len(order["plan"]) else [])


def _send(db: Session, edit: Editable, ask: dict[str, Any]) -> None:
    """Orders what is left to do: the missing parts, or joining them."""
    owner_id, item_id, ask_id = edit.thread.creator_id, edit.item.id, uuid.UUID(ask["ask_id"])
    order = ask["pieces"]
    found = _look_up(order, _takes(db, owner_id, item_id, ask_id))
    db.rollback()
    for number in found.missing:
        shot_pieces.enqueue_piece(owner_id, item_id, ask_id, order["tap"], number)
    if found.chosen:
        shot_pieces.enqueue_join(owner_id, item_id, ask_id, order["tap"])


def _last_order(db: Session, item_id: uuid.UUID) -> datetime | None:
    """When the last clip of this video was ordered: the worker is busy, and nothing is lost."""
    return db.scalar(
        select(func.max(GeneratedMediaOperation.created_at)).where(
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.capability == "video",
        )
    )


def nudge(
    db: Session, edit: Editable, ask: dict[str, Any], tried: list[GeneratedMediaOperation]
) -> None:
    """Sends again what was lost of an ask that is being made (rows C5 and N5), and asks fal when
    the worker is late. Commits."""
    fal_video_jobs.poll_late_ones(db, tried)
    for take in tried:
        if (
            visual_checks.message_was_lost(take)
            and _of(tried, shot_pieces.piece_of(take))[-1] is take
        ):
            visual_checks.enqueue_remake(take)
    order = ask.get("pieces")
    if not order or order.get("refused"):
        return
    found = _look_up(order, tried)
    if not found.missing and not found.chosen:
        return
    now = datetime.now(UTC)
    last = max(
        datetime.fromisoformat(order["at"]), _last_order(db, edit.item.id) or now - _LOST_AFTER
    )
    if now - last < _LOST_AFTER:
        return
    spent = order["sends"] >= _SENDS
    again = {"refused": "ask_unavailable"} if spent else {"sends": order["sends"] + 1}
    try:
        edit, ask = _marked(db, edit, ask, pieces={**order, **again, "at": now.isoformat()})
    except AskRefused:  # another read was first
        return
    if not spent:
        _send(db, edit, ask)


def _refuse(db: Session, edit: Editable, ask: dict[str, Any], code: str) -> None:
    """The tap ends here. What was made stays and is used by the next one."""
    db.rollback()
    for _ in range(3):  # two parts can be refused at once
        fresh = (edit.thread.state.get(STATE_KEY) or {}).get(ask["ask_id"]) or {}
        order = fresh.get("pieces") or {}
        if order.get("tap") != ask["pieces"]["tap"] or order.get("refused"):
            return
        try:
            _marked(db, edit, fresh, pieces={**order, "refused": code})
            return
        except AskRefused:
            db.expire_all()


def make_piece(
    owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID, tap: int, number: int
) -> str:
    """Buys one part of a long clip, once for each tap (row N3)."""
    with sync_session() as db:
        try:
            edit = _open(db, owner_id, item_id, lock=False)
            ask = _ask(edit, item_id, ask_id)
        except AskRefused:
            return "gone"
        order = ask.get("pieces") or {}
        if order.get("tap") != tap or order.get("refused"):
            return "skipped"
        tried = _takes(db, owner_id, item_id, ask_id)
        if number not in _look_up(order, tried).missing:
            return "skipped"
        part = shot_pieces.Piece(*order["plan"][number])
        siblings = _of(tried, order["plan"][number][:2])
        nth = sum(shot_pieces.piece_of(take) == order["plan"][number][:2] for take in tried)
        try:
            if not enabled_for(owner_id):
                raise AskRefused("ask_unavailable")
            base = _opened(db, edit)
            place = still(edit, base.projected, ask)
            file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
            if file is None:
                raise AskRefused("ask_clip_unusable")
            require_footage_consent(
                db.get_one(User, owner_id, populate_existing=True), part.start_s + part.covers_s
            )
            seen = order["with_preview"]
            preview = visual_previews.frame(edit.thread, str(ask_id)) if seen else None
            ids = {"creator_id": str(owner_id), "plan_item_id": str(item_id)}
            ctx = RunContext(**ids, job_id=str(edit.job.id))
            db.rollback()  # reading footage holds no lock and no connection
            source, trim_s = _piece(owner_id, item_id, file, place, part)
            facts = _facts(ask, asdict(place), part, trim_s)
            facts |= {"piece": order["plan"][number][:2], "tap": tap}
            payload = _payload(ask, place, part, preview)
            _buy(db, ctx, ask["kind"], payload, source, facts, nth=nth, preview=preview)
        except (AskRefused, GroupRefused, scene_placement.PlacementRefused, HTTPException) as exc:
            code = getattr(exc, "code", None) or "ask_unavailable"
            log.warning(
                "visual_asks.part_not_made", ask_id=str(ask_id), code=code, tries=len(siblings)
            )
            _refuse(db, edit, ask, code)
            return "refused"
    return "made"


def join(owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID, tap: int) -> str:
    """Makes one clip of the finished parts, which costs nothing. From then on it is the take of
    this ask, and the parts are deleted (rows N6 to N8)."""
    with sync_session() as db:
        try:
            edit = _open(db, owner_id, item_id, lock=False)
            ask = _ask(edit, item_id, ask_id)
        except AskRefused:
            return "gone"
        order = ask.get("pieces") or {}
        if order.get("tap") != tap or order.get("refused"):
            return "skipped"
        takes = _look_up(order, _takes(db, owner_id, item_id, ask_id)).chosen
        if not takes:
            return "waits"
        facts = [take.request_metadata[_FACTS] for take in takes]
        canvas = fal_video_jobs._CANVASES[takes[0].request_metadata["payload"]["aspect_ratio"]]
        key = uuid.uuid5(_NAMESPACE, f"{ask_id}:{tap}:joined")
        db.expunge_all()  # not a rollback first: it would empty the rows read here
    with tempfile.TemporaryDirectory(prefix="visual-join-") as directory:
        parts = []
        for number, (take, fact) in enumerate(zip(takes, facts, strict=True)):
            local = Path(directory) / f"{number}.mp4"
            storage.download_generation_to_file(
                take.output_path, str(local), generation=take.output_generation
            )
            parts.append((local, round(fact["trim_s"] * shot_pieces.FPS), fact["piece"][1]))
        whole = Path(directory) / "whole.mp4"
        generated_clip.join_clips(parts, whole, canvas, fade=shot_pieces.FADE_FRAMES)
        video = inspect_full_screen_video(whole, canvas, max_bytes=_MAX_JOINED_BYTES)
        path = scene_video_path(owner_id, item_id, key, video.sha256)
        stored = store_verified_video(whole, path, sha256=video.sha256)
    with sync_session() as db:
        fal_video_jobs._lock_for_a_visual(db, owner_id, item_id)
        try:
            require_room_sync(db, item_id)
        except VisualsFull:
            _refuse(db, _open(db, owner_id, item_id, lock=False), ask, VISUALS_FULL)
            return VISUALS_FULL
        if db.get(GeneratedMediaOperation, key) is not None:
            return "skipped"
        operation = _joined(key, owner_id, item_id, ask, takes)
        db.add(operation)
        add_scene_visual(db, operation, video, stored, prompt="", title="", cutaway=True)
        for take in takes:
            row = db.get(GeneratedMediaOperation, take.id, with_for_update=True)
            row.request_metadata = {**row.request_metadata, "joined_into": str(key)}
        asset_id = operation.asset_id
        db.commit()
    enqueue_poster(asset_id)
    for take in takes:
        fal_video_jobs._delete_files(take)
    return "joined"


def _joined(
    key: uuid.UUID,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    ask: dict[str, Any],
    takes: list[GeneratedMediaOperation],
) -> GeneratedMediaOperation:
    first, last = (takes[n].request_metadata[_FACTS] for n in (0, -1))
    covered = last["piece"][0] + last["piece"][1]
    whole = shot_pieces.Piece(0, covered, math.ceil(covered / shot_pieces.FPS))
    facts = _facts(ask, first["seat"], whole, 0.0) | {"tap": ask["pieces"]["tap"]}
    digest = hashlib.sha256(":".join(str(take.id) for take in takes).encode()).hexdigest()
    more = {
        **{"payload": {**takes[0].request_metadata["payload"]}},
        **{"parts": [str(take.id) for take in takes]},
        **visual_checks.of_parts(takes),
    }
    return _free_take(key, owner_id, item_id, takes[0].model, digest, facts, **more)


def _free_take(
    key: uuid.UUID,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    model: str,
    digest: str,
    facts: dict[str, Any],
    **more: Any,
) -> GeneratedMediaOperation:
    """A finished take that was made here and not at fal."""
    return GeneratedMediaOperation(
        id=key,
        **{"user_id": owner_id, "plan_item_id": item_id, "capability": "video", "state": "ready"},
        **{"client_event_id": f"take:{key.hex}", "take_key": key.hex, "model": model},
        **{"request_digest": digest, "approved_digest": digest},
        **{"estimate_usd": Decimal(0), "actual_usd": Decimal(0)},
        request_metadata={_FACTS: facts, **more},
    )


# ── In the video ────────────────────────────────────────────────────────────────


def read(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID) -> dict[str, Any]:
    """The ask as her card shows it. The first read after its clip is finished places it (row 8)."""
    from app.services import visual_graphics  # noqa: PLC0415

    edit = _open(db, owner_id, item_id, lock=False)
    ask = _ask(edit, item_id, ask_id)
    if visual_graphics.is_graphic(ask):
        return visual_graphics.read(db, edit, owner_id, item_id, ask)
    tried = _takes(db, owner_id, item_id, ask_id)
    take, state = _shown(ask, tried)
    code = None
    if state == "making":
        nudge(db, edit, ask, tried)
    if (
        state == "ready"
        and not visual_checks.faults(take)
        and not take.request_metadata.get("placed")
    ):
        try:
            place(db, owner_id, item_id, ask_id, by_itself=True)
        except AskRefused as exc:
            db.rollback()
            code = exc.code
        edit = _open(db, owner_id, item_id, lock=False)
        take = db.get(GeneratedMediaOperation, take.id, populate_existing=True)
    return _view(db, edit, _opened(db, edit), ask, take, state, code)


def versions(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every version of a clip of this video, oldest first. Only reads: nothing is placed here
    (row V2). A graphic is no version of a clip (row G10)."""
    from app.services import visual_graphics  # noqa: PLC0415

    edit = _open(db, owner_id, item_id, lock=False)
    asks = [
        ask
        for ask in kept_asks(edit.thread.state)
        if ask.get("item_id") == str(item_id) and not visual_graphics.is_graphic(ask)
    ]
    if not asks:
        return []
    base, answers = _opened(db, edit), []
    for ask in asks:
        take, state = _shown(ask, _takes(db, owner_id, item_id, uuid.UUID(ask["ask_id"])))
        answers.append(_view(db, edit, base, ask, take, state, None))
    return answers


def _shown(
    ask: dict[str, Any], tried: list[GeneratedMediaOperation]
) -> tuple[GeneratedMediaOperation | None, str]:
    """The take she gets and the state of the ask, also while its parts are made."""
    whole, order = _of(tried, None), ask.get("pieces")
    if order and not any(
        (take.request_metadata.get(_FACTS) or {}).get("tap") == order["tap"] for take in whole
    ):
        found = _look_up(order, tried)
        if found.making or not (found.failed or order.get("refused")):
            return None, "making"
        if not whole or _seen(whole)[1] != "ready":
            return None, "failed"
    return _seen(whole) if whole else (None, "offered")


def _view(
    db: Session,
    edit: Editable,
    base: Any,
    ask: dict[str, Any],
    take: GeneratedMediaOperation | None,
    state: str,
    code: str | None,
) -> dict[str, Any]:
    ask_id = uuid.UUID(ask["ask_id"])
    not_good = state == "ready" and visual_checks.faults(take) > 0
    asset = db.get(PlanItemAsset, take.asset_id) if state == "ready" and take.asset_id else None
    try:
        now = still(edit, base.projected, ask)
    except AskRefused as exc:
        now, code = None, code or exc.code
    if state == "ready" and _placed(edit, base, ask_id):
        state, code = "placed", None
    elif state == "ready" and take.request_metadata.get("placed"):
        state = "removed"
    elif state == "failed":
        code = code or (ask.get("pieces") or {}).get("refused") or "ask_failed"
    elif not_good:
        code = code or "ask_not_good"
    return {
        **{"ask_id": str(ask_id), "kind": ask["kind"], "request": ask["request"]},
        "start_s": now.start_s if now else None,
        "covers_s": covers(now) if now else None,
        "seconds": _seconds(now, ask["kind"]) if now else None,
        "estimate_usd": str(_price(now, ask["kind"])) if now else None,
        **{"state": state, "code": code},
        **{"slot_id": now.slot_id if now else ask["slot_id"]},
        "slot_ids": list(now.names) if now else [ask["slot_id"]],
        "shot": shot_number(edit, base.projected, now.slot_id if now else ask["slot_id"]),
        **{"line": _line(ask), "still_url": visual_stills.url(ask.get("still"))},
        "preview_url": visual_previews.url(edit.thread, str(ask_id)),
        "clip_url": visual_stills.url(asset.gcs_path) if asset else None,
        "poster_url": visual_stills.url(asset.preview_gcs_path) if asset else None,
        "trim_s": float(take.request_metadata[_FACTS]["trim_s"]) if asset else None,
    }


def _line(ask: dict[str, Any]) -> str:
    """What the card says under her words."""
    if ask.get("drawn"):  # `visual_graphics._hand_over`
        return say(
            en="Kria couldn't draw this one. AI can put it into your clip.",
            tr="Kria bunu çizemedi. Yapay zekâ bunu klibine ekleyebilir.",
        )
    return ask.get("line") or ""


def shown_clips(edit: Editable, shown: dict[str, Any]) -> list[tuple[str, str]]:
    """Every clip in play order, by its name and its file."""
    found = (
        scene_clips.timeline(edit.job, shown)
        if edit.host == "montage"
        else footage_changes.shots(edit, shown)
    )
    return [(clip.slot_id, clip.media_id) for clip in found]


def is_covered(edit: Editable, base: Any, place: Seat) -> bool:
    """A change Kria made already plays over it."""
    if edit.host == "montage":
        return bool(_in_the_way(edit, base, place))
    return any(
        placement["media_id"] == place.media_id
        and not placement["bypassed"]
        and placement["start_s"] < place.in_s + covers(place)
        and placement["end_s"] > place.in_s
        for placement in (g["placement"] for g in footage_changes.footage_groups(_groups(base)))
    )


def shot_number(edit: Editable, shown: dict[str, Any], slot_id: str) -> int | None:
    """The clip's number in the video, from 1."""
    if edit.host != "montage":
        numbered = enumerate(footage_changes.shots(edit, shown), start=1)
        return next((number for number, shot in numbered if slot_id in shot.clips), None)
    order = [name for name, _ in shown_clips(edit, shown)]
    return order.index(slot_id) + 1 if slot_id in order else None


def place(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    *,
    by_itself: bool = False,
    replace: bool = False,
) -> None:
    """The finished clip over its clip, in one draft revision that Undo takes back. An ask older
    than the ``visual-`` block already over that clip is refused (row 9). ``by_itself``: nobody
    tapped, so a refusal for that reason still finishes automatic placement (rows 7 and 8).
    ``replace``: she picked this version, so it may also replace a newer one (row V3)."""
    from app.services import visual_graphics  # noqa: PLC0415

    edit = _open(db, owner_id, item_id, lock=False)
    if visual_graphics.is_graphic(_ask(edit, item_id, ask_id)):
        visual_graphics.place(db, owner_id, item_id, ask_id)
        return
    tried = _takes(db, owner_id, item_id, ask_id)
    chosen, state = _shown(_ask(edit, item_id, ask_id), tried)
    if state != "ready":
        raise AskRefused("ask_unavailable")
    take_id, asset_id = chosen.id, chosen.asset_id
    binding = None
    if edit.host == "montage" and str(asset_id) not in scene_clips.scene_sources(edit.variant):
        binding = scene_placement._scene_binding(db, edit, asset_id)
    db.rollback()

    edit = _open(db, owner_id, item_id, lock=True)
    ask = _ask(edit, item_id, ask_id)
    head = scene_placement._head(db, edit, lock=True)
    base = intro._drafted(edit, head)
    take = db.get(GeneratedMediaOperation, take_id, populate_existing=True)
    if take is None or take.asset_id != asset_id:
        raise AskRefused("ask_unavailable")
    if _placed(edit, base, ask_id):
        db.rollback()
        return
    if intro._busy(db, edit):
        raise AskRefused(BUSY)
    now = still(edit, base.projected, ask)
    facts = take.request_metadata[_FACTS]
    if edit.host != "montage":
        groups = _with_change(edit, base, ask, now, take, on_top=replace)
        if groups is None and not by_itself:
            raise AskRefused("ask_no_room")
        take.request_metadata = {**take.request_metadata, "placed": True}
        if groups is None:
            db.commit()
            return
        payload = effect_groups.with_groups(base.prior_payload, groups, edit.variant)
        _write(
            db, edit, head, payload, en="Changed a clip with AI", tr="Bir klip YZ ile değiştirildi"
        )
        return
    replaced = {row["id"] for row in _in_the_way(edit, base, now)}
    if not replace and _newer_over(edit, replaced, ask):
        if by_itself:
            take.request_metadata = {**take.request_metadata, "placed": True}
            db.commit()
            return
        raise AskRefused("ask_no_room")
    if binding is not None:
        played = scene_clips.length_receipt(edit, base.projected, now.start_s, binding)
        edit = scene_placement._admitted(edit, binding, played)
        base = intro._over(edit, base.prior_payload)
    block = {
        **intro._block(db, f"{_BLOCK}{ask_id}", take),
        "start_s": now.start_s,
        # The clip may have been made longer since; the take only has what was bought.
        "end_s": now.start_s + min(covers(now), facts["covers_s"]),
        "trim_start_s": facts["trim_s"],
    }
    rows = _pictures(edit, base)
    lanes = {"visual_blocks": [*(r for r in rows if r["id"] not in replaced), block]}
    payload = intro._with_lanes(edit, base, **lanes)
    take.request_metadata = {**take.request_metadata, "placed": True}
    _write(db, edit, head, payload, en="Changed a clip with AI", tr="Bir klip YZ ile değiştirildi")


def _with_change(
    edit: Editable,
    base: Any,
    ask: dict[str, Any],
    now: Seat,
    take: GeneratedMediaOperation,
    *,
    on_top: bool,
) -> list[dict[str, Any]] | None:
    """The groups of the edit with this change in it, under those of later asks unless she picked
    it (row T12). None: a later ask has all of its seconds."""
    facts = take.request_metadata[_FACTS]
    end_s = now.in_s + min(covers(now), facts["covers_s"])
    group = footage_changes.new_group(
        f"{_BLOCK}{ask['ask_id']}",
        {
            **{"media_id": now.media_id, "start_s": now.in_s, "end_s": round(end_s, 6)},
            **{"trim_s": facts["trim_s"], "canvas": now.canvas},
        },
        takes.take_receipt(take),
    )
    groups = _groups(base)
    newer = [
        other
        for other in footage_changes.footage_groups(groups)
        if not on_top and other["id"] != group["id"] and _newer_over(edit, {other["id"]}, ask)
    ]
    found = footage_changes.added([g for g in groups if g not in newer], group)
    for other in newer:
        found = footage_changes.added(found, other)
    return found if group in found else None


def remove(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *ask_ids: uuid.UUID) -> None:
    """The video as it was, in one revision. The clips stay in her Visuals."""
    from app.services import visual_graphics  # noqa: PLC0415

    edit = _open(db, owner_id, item_id, lock=True)
    for ask_id in ask_ids:
        _ask(edit, item_id, ask_id)
    head = scene_placement._head(db, edit, lock=True)
    base = intro._drafted(edit, head)
    gone = {str(ask_id) for ask_id in ask_ids}
    rows = _pictures(edit, base) if edit.host == "montage" else _groups(base)
    kept = [
        row
        for row in rows
        if shot_versions.ask_of(row["id"]) not in gone
        and not str(row["id"]).startswith(tuple(f"{visual_graphics.ROW}{name}" for name in gone))
    ]
    if len(kept) == len(rows):
        db.rollback()
        return
    if intro._busy(db, edit):
        raise AskRefused(BUSY)
    if edit.host == "montage":
        payload = intro._with_lanes(edit, base, visual_blocks=kept)
    else:
        payload = effect_groups.with_groups(base.prior_payload, kept, edit.variant)
    _write(db, edit, head, payload, en="Took the AI clip out", tr="YZ klibi çıkarıldı")


def _write(
    db: Session, edit: Editable, head: Any, payload: dict[str, Any], *, en: str, tr: str
) -> None:
    from app.kria.runtime import _thread_say  # noqa: PLC0415

    scene_placement._write(db, edit, head, payload, _thread_say(edit.thread, en=en, tr=tr))
    db.commit()
