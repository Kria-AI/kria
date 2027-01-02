"""The short shots of one look in one request to fal, and back into a take for each of them.

The model takes no less than two seconds, so a look over many short shots paid mostly for seconds
nobody sees. The rows J1 to J8 of docs/pipelines/visual-asks.md say what may not go wrong.
"""

from __future__ import annotations

import hashlib
import math
import subprocess
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import structlog
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.agents._runtime import RunContext
from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation, User
from app.pipeline import generated_clip
from app.services import (
    clip_inputs,
    fal_video_jobs,
    scene_placement,
    transitions,
    visual_asks,
    visual_checks,
    visual_previews,
)
from app.services.effect_group_takes import GroupRefused
from app.services.effect_routing import HAPPY_WAN_EDIT
from app.services.frame_inputs import FrameInput
from app.services.generated_media_consent import longest_footage_s
from app.services.generated_scenes import (
    add_scene_visual,
    enqueue_poster,
    inspect_full_screen_video,
    scene_video_path,
    store_verified_video,
)
from app.services.shot_pieces import FPS, SENT_FPS, SHORTEST_S
from app.services.visual_asks import AskRefused
from app.services.visual_pool_capacity import require_room_sync

if TYPE_CHECKING:
    from app.services.scene_placement import Editable

log = structlog.get_logger(__name__)

# What was tried with the real model on 2 January 2027.
MOST_SHOTS, MOST_S = 6, 8
# One more frame of each shot, so that one lost at a cut is not missed.
_SPARE = 1
# The model moved a cut by one frame. A real jump is this much larger than the others near it.
_NEAR, _CLEAR = 3, 2.0
_CHECKS_AT_ONCE = 3
_TIMEOUT_S = 90
_KIND = "change_clip"


def _frames(covers_s: float) -> int:
    return math.ceil(covers_s * SENT_FPS - 1e-6) + _SPARE


def _filled(frames: int) -> int:
    """Up to the 4n + 1 the model answers in full, and its shortest."""
    least = max(SHORTEST_S * SENT_FPS + 1, frames)
    return least + (1 - least) % 4


def groups(db: Session, edit: Editable, missing: list[dict[str, Any]]) -> list[list[str]]:
    """Which shots of a look are made together, in the order they play. Only those that are shorter
    than what the model takes. ``missing``: as their cards show them."""
    user = db.get(User, edit.thread.creator_id)
    rate = fal_video_jobs.USD_PER_SECOND[HAPPY_WAN_EDIT]["720p"]
    allowed_s = longest_footage_s(user) or MOST_S  # row J8
    most_s = min(MOST_S, allowed_s, settings.ai_fal_max_request_usd / float(rate))
    base = visual_asks._opened(db, edit)
    kept = (edit.thread.state or {}).get(visual_asks.STATE_KEY) or {}
    found: list[list[str]] = [[]]
    used = 0
    for row in sorted(missing, key=lambda row: row["start_s"]):
        ask = kept[row["ask_id"]]
        if row["state"] != "offered" or row["covers_s"] >= SHORTEST_S or ask.get("pieces"):
            continue
        place = visual_asks.still(edit, base.projected, ask)
        plan = edit.job.assembly_plan or {}
        file = transitions._file(db, edit.item, plan, place.media_id)
        if file is None or file.photo:  # a short photo is not sent at all (row L16)
            continue
        frames = _frames(row["covers_s"])
        if len(found[-1]) == MOST_SHOTS or _filled(used + frames) > most_s * SENT_FPS:
            found.append([])
            used = 0
        found[-1].append(row["ask_id"])
        used += frames
    return [group for group in found if len(group) > 1]


# ── Sending them ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Shot:
    """One of them, ready to be sent. Its piece is long enough to make it again alone (row J4)."""

    ask_id: str
    prompt: str
    payload: dict[str, Any]
    facts: dict[str, Any]
    piece: clip_inputs.ClipInput
    preview: FrameInput

    @property
    def first(self) -> int:
        return round(self.facts["trim_s"] * SENT_FPS)

    @property
    def frames(self) -> int:
        return min(
            _frames(self.facts["covers_s"]), round(self.piece.seconds * SENT_FPS) - self.first
        )


def make(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    ask_ids: list[uuid.UUID],
    tap: int,
    waited: int,
) -> tuple[list[str], list[uuid.UUID]]:
    """Buys one clip for the shots when they are a group. What it did, and the shots that are left
    to be made one by one."""
    from app.services import visual_looks  # noqa: PLC0415

    names = [str(ask_id) for ask_id in ask_ids]
    with sync_session() as db:
        try:
            edit, look = visual_looks._opened(db, owner_id, item_id, look_id)
        except AskRefused:
            return [], ask_ids
        found = look.get("groups") or []
        if look["tap"] != tap or names not in found:
            return [], ask_ids
        number, thread_id = found.index(names), edit.thread.id
        key = uuid.uuid5(visual_asks._NAMESPACE, f"{look_id}:{tap}:{number}").hex
        if fal_video_jobs.find_take(db, owner_id=owner_id, take_key=key) is not None:
            # A message that came twice. Any shot that was left out is looked at again.
            together = (look.get("chosen") or {}).get(str(number)) or []
            return ["skipped"], [one for one in ask_ids if str(one) not in together]
        db.rollback()
        if waited < visual_looks._WAITS and _still_drawing(db, owner_id, item_id, ask_ids):
            visual_looks.enqueue(owner_id, item_id, look_id, ask_ids, tap, waited + 1)
            return ["waits"], []
        shots = [
            shot
            for ask_id in ask_ids
            if (shot := _prepared(db, owner_id, item_id, ask_id)) is not None
        ]
        ready = [shot.ask_id for shot in shots]
        ready = ready if len(ready) > 1 else []
        together = visual_looks.choose(db, thread_id, look_id, tap, number, ready)
        if together is None:
            return ["skipped"], []
        alone = [one for one in ask_ids if str(one) not in together]
        if not together:
            return [], alone
        shots = [shot for shot in shots if shot.ask_id in together]
        try:
            if len(shots) != len(together):
                raise AskRefused("ask_changed")
            _buy(db, owner_id, item_id, str(edit.job.id), look_id, key, shots)
            return ["made"], alone
        except (AskRefused, GroupRefused, scene_placement.PlacementRefused, HTTPException) as exc:
            code = getattr(exc, "code", None) or "ask_unavailable"
        db.rollback()
        log.warning("visual_shared.not_made", look_id=str(look_id), code=code, shots=len(shots))
        visual_looks._change(db, thread_id, look_id, tap, refused=dict.fromkeys(together, code))
        return ["refused"], alone


def _still_drawing(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask_ids: list[uuid.UUID]
) -> bool:
    """Orders the pictures that are missing."""
    drawing = False
    for ask_id in ask_ids:
        try:
            drawn = visual_previews.want(db, owner_id, item_id, ask_id)
            drawing = drawing or drawn["state"] == "drawing"
        except (AskRefused, HTTPException):  # made alone, it says why
            pass
        db.rollback()
    return drawing


def _prepared(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID
) -> _Shot | None:
    """None: this one goes its own way, where a refusal is told (row J6)."""
    try:
        if not visual_asks.enabled_for(owner_id):
            return None
        edit = visual_asks._open(db, owner_id, item_id, lock=False)
        ask = visual_asks._ask(edit, item_id, ask_id)
        preview = visual_previews.frame(edit.thread, str(ask_id))
        if preview is None or visual_asks._takes(db, owner_id, item_id, ask_id):
            return None
        base = visual_asks._opened(db, edit)
        place = visual_asks.still(edit, base.projected, ask)
        over = {row["id"] for row in visual_asks._in_the_way(edit, base, place)}
        file = transitions._file(db, edit.item, edit.job.assembly_plan or {}, place.media_id)
        too_long = visual_asks.covers(place) >= SHORTEST_S
        if file is None or too_long or visual_asks._newer_over(edit, over, ask):
            return None
        db.rollback()  # reading footage holds no lock and no connection
        [whole] = visual_asks._pieces(place, _KIND)
        piece, trim_s = visual_asks._piece(owner_id, item_id, file, place, whole)
    except (AskRefused, GroupRefused, scene_placement.PlacementRefused, HTTPException):
        db.rollback()
        return None
    payload = visual_asks._payload(ask, place, whole, preview)
    facts = visual_asks._facts(ask, asdict(place), whole, trim_s)
    return _Shot(str(ask_id), ask["prompt"], payload, facts, piece, preview)


def _words(shots: list[_Shot]) -> str:
    """As it was tried with the real model. The shots of a look share their words."""
    pairs = ", ".join(f"shot {n} like Image {n}" for n in range(1, len(shots) + 1))
    return (
        f"Video 1 is {len(shots)} shots one after another, with hard cuts between them. "
        f"Change each shot so that it looks like the picture with its number: {pairs}. "
        f"Keep every cut exactly where it is. {shots[0].prompt}"
    )


def _buy(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    job_id: str,
    look_id: uuid.UUID,
    key: str,
    shots: list[_Shot],
) -> None:
    sent = _filled(sum(shot.frames for shot in shots))
    source = _joined(owner_id, item_id, shots, sent)
    parts, at = [], 0
    for shot in shots:
        kept = {"payload": shot.payload, "source": shot.piece.as_json()}
        kept |= {"reference": asdict(shot.preview), "facts": shot.facts}
        parts.append({"at": at, "frames": shot.frames, **kept})
        at += shot.frames
    shared = {"look_id": str(look_id), "asks": [shot.ask_id for shot in shots], "parts": parts}
    payload = {**shots[0].payload, "prompt": _words(shots), "duration": source.seconds}
    pictures = tuple(shot.preview for shot in shots)
    try:
        quoted = fal_video_jobs.quote_video_job(
            HAPPY_WAN_EDIT, payload, source=source, reference=pictures
        )
        fal_video_jobs.submit_video_job(
            db,
            **{"owner_id": owner_id, "item_id": item_id, "take_key": key},
            **{"model": HAPPY_WAN_EDIT, "payload": payload, "source": source},
            approved_digest=quoted.approved_digest,
            ctx=RunContext(creator_id=str(owner_id), plan_item_id=str(item_id), job_id=job_id),
            reference=pictures,
            metadata={visual_asks.SHARED: shared},
        )
    except fal_video_jobs.VisualsFull:
        raise AskRefused("visuals_full") from None
    except fal_video_jobs.VideoJobRefused as exc:
        if exc.code == "take_conflict":  # the other of two messages has bought it
            return
        raise AskRefused("ask_unavailable") from None


def _joined(
    owner_id: uuid.UUID, item_id: uuid.UUID, shots: list[_Shot], frames: int
) -> clip_inputs.ClipInput:
    folder = f"users/{owner_id}/plan/{item_id}/pool/pieces/"
    with tempfile.TemporaryDirectory(prefix="visual-shared-") as directory:
        parts = []
        try:
            for n, shot in enumerate(shots):
                local = Path(directory) / f"{n}.mp4"
                local.write_bytes(clip_inputs.load_clip(owner_id, item_id, shot.piece))
                parts.append((local, shot.first, shot.frames))
            with visual_asks._CUTTING:
                whole = clip_inputs.join_pieces(parts, Path(directory) / "whole.mp4", frames=frames)
            return clip_inputs.store_clip(folder, whole, seconds=frames / SENT_FPS)
        except clip_inputs.ClipRefused:
            raise AskRefused("ask_clip_unusable") from None


# ── What comes back ─────────────────────────────────────────────────────────────


def store(operation: GeneratedMediaOperation, claim: str, original: Path) -> bool:
    """A take and a Visual for every shot, all or none. False when the shared one moved on."""
    owner_id, item_id = operation.user_id, operation.plan_item_id
    parts = operation.request_metadata[visual_asks.SHARED]["parts"]
    canvas = fal_video_jobs._CANVASES[operation.request_metadata["payload"]["aspect_ratio"]]
    takes, stored, done = [], [], False
    try:
        for n, (begin, end) in enumerate(_split(original, parts)):
            folder = original.parent / str(n)
            folder.mkdir()
            shot, copy = folder / "shot.mp4", folder / "copy.mp4"
            _cut(original, shot, begin, end)
            lasts = math.ceil(parts[n]["frames"] * FPS / SENT_FPS - 1e-6)
            generated_clip.make_phone_copy(shot, copy, canvas, frames=lasts)
            takes.append(
                (_take(operation, parts[n]), copy, inspect_full_screen_video(copy, canvas))
            )
        with ThreadPoolExecutor(max_workers=_CHECKS_AT_ONCE) as pool:  # row J4
            notes = list(pool.map(lambda made: visual_checks.look(made[0], made[1]), takes))
        for take, copy, video in takes:
            path = scene_video_path(owner_id, item_id, take.id, video.sha256)
            stored.append(store_verified_video(copy, path, sha256=video.sha256))
        with sync_session() as db:
            fal_video_jobs._lock_for_a_visual(db, owner_id, item_id)
            shared = fal_video_jobs._locked(db, operation.id, missing_ok=True)
            if (
                shared is None
                or shared.state != "provider_complete"
                or fal_video_jobs._admission(shared).get("started_at") != claim
            ):
                return False
            for (take, _, video), note, kept in zip(takes, notes, stored, strict=True):
                require_room_sync(db, item_id)
                take.request_metadata = {**take.request_metadata, **note}
                db.add(take)
                add_scene_visual(db, take, video, kept, prompt="", title="", cutaway=True)
            shared.pending_content = None
            fal_video_jobs.transition(shared, "ready")
            assets = [take.asset_id for take, _, _ in takes]
            db.commit()
            done = True
            for take, _, _ in takes:
                if visual_checks.remake_is_due(take):
                    visual_checks.enqueue_remake(take)
    finally:
        if not done:
            _delete_unused([take for take, _, _ in takes[: len(stored)]])
    for asset_id in assets:
        enqueue_poster(asset_id)
    return True


def _take(operation: GeneratedMediaOperation, part: dict[str, Any]) -> GeneratedMediaOperation:
    """The shot's own take. It starts with the shot; its piece of footage may start earlier."""
    facts = {**part["facts"], "trim_s": 0.0, visual_checks.SENT_TRIM: part["facts"]["trim_s"]}
    return visual_asks._free_take(
        uuid.uuid5(visual_asks._NAMESPACE, f"{operation.id}:{facts['ask_id']}"),
        operation.user_id,
        operation.plan_item_id,
        operation.model,
        hashlib.sha256(f"{operation.id}:{facts['ask_id']}".encode()).hexdigest(),
        facts,
        **{"payload": part["payload"], "source": part["source"], "reference": part["reference"]},
        made_with=str(operation.id),
    )


def _delete_unused(takes: list[GeneratedMediaOperation]) -> None:
    """A newer try that was faster has the same files."""
    for take in takes:
        with sync_session() as db:
            used = db.get(GeneratedMediaOperation, take.id) is not None
        if not used:
            fal_video_jobs._delete_files(take)


def _split(original: Path, parts: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Each shot's first frame and the one after its last, at the cuts that are really there."""
    pictures = _small(original)
    jumps = np.abs(np.diff(pictures, axis=0)).mean(axis=(1, 2))  # [n]: from frame n to n + 1
    starts = [0]
    for part in parts[1:]:
        sent = part["at"]
        near = range(max(starts[-1] + 2, sent - _NEAR), min(len(pictures) - 2, sent + _NEAR) + 1)
        at = max(near, key=lambda frame: jumps[frame - 1], default=sent)
        others = [jumps[frame - 1] for frame in near if frame != at]
        clear = others and jumps[at - 1] > _CLEAR * max(float(np.median(others)), 1.0)
        starts.append(at if clear else sent)
    end = min(len(pictures), parts[-1]["at"] + parts[-1]["frames"])
    return list(zip(starts, [*starts[1:], end], strict=True))


def _small(video: Path) -> np.ndarray:
    size = (90, 160)
    command = [
        *("ffmpeg", "-v", "error", "-i", str(video), "-an"),
        *("-vf", f"scale={size[0]}:{size[1]}", "-f", "rawvideo", "-pix_fmt", "gray", "-"),
    ]
    raw = subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, size[1], size[0]).astype(np.int16)


def _cut(original: Path, target: Path, begin: int, end: int) -> None:
    command = [
        *("ffmpeg", "-y", "-v", "error", "-i", str(original), "-map", "0:v:0", "-an"),
        *("-vf", f"trim=start_frame={begin}:end_frame={end},setpts=PTS-STARTPTS"),
        # Only for the copy that is made of it next.
        *("-c:v", "libx264", "-preset", "ultrafast", "-crf", "6", str(target)),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
