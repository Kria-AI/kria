"""Generated transitions between two real shots of a Montage (KRI-1830).

`cut_effects.py` owns the place on the cut and `effect_group_takes.py` the version in use. This
module draws the two pictures a version is made from, says which place on the cut connects best,
asks fal once per approved price and reads the versions back. docs/pipelines/transitions.md has the
failure list.

Money: `quote_transition` buys and stores nothing. `approve_transition` buys the one version its
digest names, and the digest is also the take key, so a repeated tap finds that version. Nothing
here orders a version that nobody approved, so a bad one is never tried again by itself.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import subprocess
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Protocol

import structlog
from google.api_core.exceptions import NotFound
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.agents.transition_ideas import LETTERING
from app.kria.recipes_v2 import EditRecipeV2
from app.models import EffectJoin, GeneratedMediaOperation, PlanItem, PlanItemAsset
from app.pipeline import boundary_pictures, transition_frames
from app.pipeline.boundary_pictures import PictureUnsupported
from app.pipeline.phone_cut_effects import FPS, Anchor, CutBlocked, ResolvedCut
from app.pipeline.phone_loops import resolve
from app.services import cut_effects, effect_group_takes, effect_groups
from app.services.cut_effects import Compiled, CutEffectState, _Edit
from app.services.cutaways import _has_failed, _is_making, _lock
from app.services.effect_groups import Group
from app.services.effect_joins import JoinRecord, dependency_digest
from app.services.effect_routing import EFFECTS, HAPPY_WAN_I2V, budget_reason, listed
from app.services.fal_video_jobs import (
    VideoJobRefused,
    find_admitted_take,
    find_take,
    quote_video_job,
)
from app.services.frame_inputs import FrameInput, FrameInputs, FrameRefused, frame_identity
from app.services.generated_media import owned_item
from app.services.phone_sources import (
    PHONE_SOURCES_FIELD,
    PHONE_VISUALS_FIELD,
    PhoneSourceBinding,
    PhoneVisualBinding,
)
from app.services.reference_frames import (
    ColorConversion,
    ExtractedReferenceFrame,
    ReferenceFrameError,
)
from app.services.saved_joins import JoinRefused, SavedJoin, load_join, save_join, submit_join_take
from app.services.scene_placement import BUSY
from app.services.transition_checks import FIELD, INSPECTION, failed_check
from app.services.transition_words import ClipUnavailable, TransitionRefused, words
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull, has_room_sync

log = structlog.get_logger(__name__)

# The tested requests of this family. GENERATED_EFFECTS_ENABLED_IDS without them stops new orders.
EFFECT_IDS = ("05", "06", "07", "03", "02")
_NAMESPACE = uuid.UUID("5b0a4f0e-6b43-4d3a-9d15-9d0f0b6f1830")
SHORTEST_PAID_S, LONGEST_PAID_S = 2, 3
_DURATIONS = (2.0, 1.5, 1.0, 3.0)
_BALANCES = (0.5, 0.25, 0.75)
_SHOWN_OPTIONS = 5
_RANKED_SHORT_SIDE = 180
_DOWNLOADS = 6
_NEIGHBOUR_S = 0.1


def buying_closed(effect_ids: tuple[str, ...] = EFFECT_IDS) -> bool:
    return listed(effect_ids) is not None


# ── What is asked for ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Idea:
    """The creator's idea: what of the first shot to move through, what fills the frame, and what
    the second shot shows."""

    detail: str
    opening: str
    reveal: str
    version: ClassVar[str] = "transition/1"

    def prompt(self) -> str:
        return (
            f"Move through {self.detail}. Let {self.opening} fill the frame. Reveal "
            f"{self.reveal} with consistent motion and settle into the supplied final composition. "
            "One continuous shot. No added titles, graphics or cuts."
        )

    def checked(self, language: str | None) -> Idea:
        return Idea(*plain_parts((self.detail, self.opening, self.reveal), language))


def plain_parts(parts: Iterable[str], language: str | None) -> list[str]:
    parts = [" ".join(part.split()).rstrip(" .") for part in parts]
    if any(LETTERING.search(part) for part in parts):
        raise TransitionRefused("idea_asks_for_words", language)
    return parts


class Request(Protocol):
    """What a version is asked for: `Idea`, `loops.LoopIdea` or `TestedRequest`."""

    version: ClassVar[str]

    def prompt(self) -> str: ...

    def checked(self, language: str | None) -> Request: ...


@dataclass(frozen=True)
class TestedRequest:
    """One of the ticket's own requests, word for word. No route takes one."""

    effect_id: str
    version: ClassVar[str] = "tested/1"

    def prompt(self) -> str:
        return EFFECTS[self.effect_id].prompt

    def checked(self, _language: str | None) -> TestedRequest:
        return self


STARTERS: tuple[tuple[str, Idea], ...] = (
    ("smoke", Idea("the smoke", "thick drifting smoke", "the next place as the smoke thins")),
    ("number", Idea("the number on the shirt", "its woven fabric", "the next place through it")),
    ("light", Idea("the round light", "its warm glow", "the next shot out of that glow")),
    ("gate", Idea("the opening gate", "the bright gap", "the next place beyond it")),
    ("water", Idea("the splashing water", "rising bubbles", "the next place above the surface")),
)


# ── The creator's own pictures ──────────────────────────────────────────────────


@dataclass(frozen=True)
class _File:
    path: str
    generation: str | None
    sha256: str
    photo: bool
    proxy_of: tuple[int, int] | None = None
    """The upright size of the clip on her phone, when this is only its small analysis copy."""
    preview: str | None = None
    """The path of a photo's small upright JPEG. Good for looking, not for a paid frame."""


def _files(db: Session, edit: _Edit, anchors: Iterable[Anchor]) -> dict[str, _File]:
    plan = edit.open.job.assembly_plan or {}
    found: dict[str, _File] = {}
    for anchor in anchors:
        if anchor.media_id in found:
            continue
        file = _file(db, edit.open.item, plan, anchor.media_id)
        if file is None or file.sha256 != json.loads(anchor.look)["file"]:
            raise TransitionRefused("source_missing", edit.language)
        found[anchor.media_id] = file
    return found


def _file(db: Session, item: PlanItem, plan: Mapping[str, Any], media_id: str) -> _File | None:
    try:
        for row in plan.get(PHONE_SOURCES_FIELD) or []:
            if row.get("media_id") == media_id:
                return _footage(PhoneSourceBinding.model_validate(row))
        for row in item.clip_assignments or []:
            proxy = ((row or {}).get("upload_contract") or {}).get("proxy")
            if row.get("media_id") == media_id and proxy:
                return _footage(
                    PhoneSourceBinding(
                        media_id=media_id,
                        proxy_path=row["gcs_path"],
                        generation=row.get("storage_generation"),
                        original=proxy["original"],
                        pool_source=row.get("pool_source"),
                    )
                )
        for row in plan.get(PHONE_VISUALS_FIELD) or []:
            if row.get("media_id") == media_id:
                visual = PhoneVisualBinding.model_validate(row)
                photo = visual.kind == "image"
                asset = db.get(PlanItemAsset, uuid.UUID(media_id)) if photo else None
                small = _preview(asset, visual.gcs_path, visual.generation)
                return _File(
                    visual.gcs_path, visual.generation, visual.sha256, photo, preview=small
                )
        asset = db.get(PlanItemAsset, uuid.UUID(media_id))
    except (ValueError, ValidationError, KeyError):
        return None
    if asset is None or asset.plan_item_id != item.id or not asset.content_hash:
        return None
    generation = str(asset.gcs_generation) if asset.gcs_generation else None
    photo = asset.kind == "image"
    small = _preview(asset, asset.gcs_path, generation) if photo else None
    return _File(asset.gcs_path, generation, asset.content_hash, photo, preview=small)


def _preview(asset: PlanItemAsset | None, path: str, generation: str | None) -> str | None:
    """What `pool_asset_preview` made of these very bytes. The preview's own generation is not
    asked for: preparing a photo again writes the same picture anew, and the row can keep the
    number of the first one."""
    if asset is None or (asset.gcs_path, str(asset.gcs_generation)) != (path, generation):
        return None
    return asset.preview_gcs_path or None


def _footage(bound: PhoneSourceBinding) -> _File:
    original = bound.original
    if bound.pool_source is not None:
        source = bound.pool_source
        return _File(source.gcs_path, source.generation, original.sha256, photo=False)
    size = (original.width or 0, original.height or 0)
    if original.orientation_degrees in (90, 270):
        size = size[::-1]
    return _File(bound.proxy_path, bound.generation, original.sha256, False, proxy_of=size)


class _Studio:
    """Draws frames of the edit. It holds no database connection: a download can be slow.

    ``looking``: only a model sees the pictures, so small copies and quick reads do. The live
    server has one shared processor, which is slowed down after a few seconds of full work."""

    def __init__(
        self,
        files: dict[str, _File],
        folder: Path,
        language: str | None,
        *,
        looking: bool = False,
    ) -> None:
        self.files, self.folder, self.language = files, folder, language
        self.looking = looking
        self._local: dict[str, Path | Exception] = {}

    def fetch(self, media_ids: Iterable[str]) -> None:
        """Downloads side by side what is not here yet. A file that fails is told by `read`."""
        missing = [name for name in dict.fromkeys(media_ids) if name not in self._local]
        targets = [self.folder / f"source-{len(self._local) + n}" for n in range(len(missing))]

        def one(media_id: str, local: Path) -> Path | Exception:
            file = self.files[media_id]
            if self.looking and file.preview:
                try:
                    storage.download_to_file(file.preview, str(local))
                    boundary_pictures.read_photo(local)
                    return local
                except Exception as exc:  # noqa: BLE001 - the photo itself still does
                    # One short line: a traceback for each photo took seconds of the processor.
                    log.warning(
                        "transition.preview_unavailable",
                        media_id=media_id,
                        error=type(exc).__name__,
                    )
            try:
                storage.download_generation_to_file(
                    file.path, str(local), generation=file.generation
                )
            except Exception as exc:  # noqa: BLE001 - `read` raises it for this file alone
                return exc
            return local

        with ThreadPoolExecutor(max_workers=_DOWNLOADS) as pool:
            self._local.update(zip(missing, pool.map(one, missing, targets), strict=True))

    def draw(self, wanted: list[tuple[Anchor, float]], short_side: int) -> list[Any]:
        """The canvas at each anchor, ``shift`` seconds of footage away from it."""
        by_media: dict[str, list[int]] = {}
        for index, (anchor, _) in enumerate(wanted):
            boundary_pictures_supported(anchor, self.language)
            by_media.setdefault(anchor.media_id, []).append(index)
        self.fetch(by_media)
        drawn: list[Any] = [None] * len(wanted)
        for media_id, indexes in by_media.items():
            seconds = [max(0.0, wanted[i][0].source_s + wanted[i][1]) for i in indexes]
            for index, frame in zip(indexes, self.read(media_id, seconds), strict=True):
                look = json.loads(wanted[index][0].look)
                size = boundary_pictures.size_for(look["canvas"], short_side)
                drawn[index] = boundary_pictures.draw(frame, look, size)
        return drawn

    def read(self, media_id: str, seconds: list[float]) -> list[Any]:
        """The upright frames of a clip, or a photo once for each of ``seconds``."""
        self.fetch([media_id])
        file, local = self.files[media_id], self._local[media_id]
        try:
            if isinstance(local, Exception):
                raise local
            if file.photo:
                return [boundary_pictures.read_photo(local)] * len(seconds)
            take = boundary_pictures.glance if self.looking else boundary_pictures.read_frames
            frames = take(local, seconds)
        except (FileNotFoundError, NotFound) as exc:
            raise self._unavailable("source_missing", media_id, exc) from None
        except (
            ReferenceFrameError,
            OSError,
            Image.DecompressionBombError,
            subprocess.TimeoutExpired,
        ) as exc:
            raise self._unavailable("source_unreadable", media_id, exc) from None
        if file.proxy_of and all(file.proxy_of):
            frames = [
                boundary_pictures.without_proxy_bars(frame, file.proxy_of) for frame in frames
            ]
        return frames

    def _unavailable(self, code: str, media_id: str, exc: Exception) -> ClipUnavailable:
        photo = self.files[media_id].photo
        log.warning(
            "transition.clip_unavailable",
            code=code,
            media_id=media_id,
            photo=photo,
            error=type(exc).__name__,
        )
        return ClipUnavailable(code, self.language, media_id)


def boundary_pictures_supported(anchor: Anchor, language: str | None) -> None:
    try:
        boundary_pictures.check_supported(json.loads(anchor.look))
    except PictureUnsupported:
        raise TransitionRefused("picture_unsupported", language) from None


def _still(recipe: EditRecipeV2, cut: ResolvedCut, language: str | None) -> None:
    """A camera pulse moves the clips and not a clip laid over them."""
    for frame in (cut.before.frame, cut.after.frame):
        if any(p.start - 1e-6 <= frame / FPS < p.end for p in recipe.camera_pulses):
            raise TransitionRefused("picture_moving", language)


# ── Which place on the cut ──────────────────────────────────────────────────────


def _cut_of(
    edit: _Edit, plain: EditRecipeV2, placement: Mapping[str, Any], taken: Iterable[ResolvedCut]
) -> ResolvedCut:
    rows = {"text_elements": edit.base.projected.get("text_elements")}
    dialogue = cut_effects._captioned_lines(rows, plain)
    return resolve(plain, placement, taken=taken, dialogue=dialogue)


def transition_options(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    left_slot_id: str,
    right_slot_id: str,
    supported: bool,
) -> dict[str, Any]:
    """Where a transition could sit on this cut, the best connected first. Costs nothing and
    changes nothing. ``recommended`` is ``plain_cut`` when no place connects."""
    edit = _open(db, owner_id, item_id, supported=supported)
    pair = {"left_slot_id": left_slot_id, "right_slot_id": right_slot_id}
    placements = [
        {"type": "cut", **pair, "duration_s": duration_s, "balance": balance}
        for duration_s in _DURATIONS
        for balance in _BALANCES
    ]
    found = ranked_places(db, edit, edit.dry_save(edit.groups), placements)
    return {
        **found,
        "recommended": "transition" if found["connects"] else "plain_cut",
        "starters": [{"id": name, **asdict(idea)} for name, idea in STARTERS],
    }


def ranked_places(
    db: Session,
    edit: _Edit,
    compiled: Compiled,
    placements: list[dict[str, Any]],
) -> dict[str, Any]:
    """``placements`` for one effect, best connected first. Ends the transaction."""
    named = ("type", "left_slot_id", "right_slot_id")
    own = {
        group["id"]
        for group in cut_effects.cut_groups(edit.groups)
        if [group["placement"][key] for key in named] == [placements[0][key] for key in named]
    }
    taken = [state.cut for state in compiled.states if state.cut and state.group_id not in own]
    places, blocked = [], None
    for placement in placements:
        try:
            cut = _cut_of(edit, compiled.plain, placement, taken)
        except CutBlocked as exc:
            blocked = blocked or exc.code
            continue
        places.append((placement["duration_s"], placement.get("balance", 1.0), cut))
    if not places:
        raise TransitionRefused(blocked, edit.language)
    still = []
    moving: TransitionRefused | None = None
    for place in places:
        try:
            _still(compiled.plain, place[2], edit.language)
        except TransitionRefused as exc:
            moving = exc
        else:
            still.append(place)
    if not still:
        raise moving
    files = _files(db, edit, [a for *_, cut in still for a in (cut.before, cut.after)])
    db.rollback()
    with tempfile.TemporaryDirectory(prefix="transition-") as folder:
        studio = _Studio(files, Path(folder), edit.language)
        wanted = []
        for *_, cut in still:
            wanted += [(cut.before, 0.0), (cut.after, 0.0)]
            wanted += [(cut.before, -_NEIGHBOUR_S), (cut.after, _NEIGHBOUR_S)]
        frames = studio.draw(wanted, _RANKED_SHORT_SIDE)
    ranked = []
    for index, (duration_s, balance, cut) in enumerate(still):
        connection = transition_frames.connection(*frames[index * 4 : index * 4 + 4])
        ranked.append((connection, duration_s, balance, cut))
    ranked.sort(key=lambda place: (place[0].connects, place[0].score), reverse=True)
    connects = ranked[0][0].connects
    code = "connection" if connects else "no_connection"
    return {
        "connects": connects,
        "code": code,
        "message": words(code, edit.language),
        "options": [
            {
                "duration_s": duration_s,
                "balance": balance,
                **_window(cut),
                "first_frame": _frame_view(cut.before),
                "last_frame": _frame_view(cut.after),
                "connection": connection.view(),
            }
            for connection, duration_s, balance, cut in ranked[:_SHOWN_OPTIONS]
        ],
        "note": words("baked_motion", edit.language),
    }


def _window(cut: ResolvedCut) -> dict[str, float]:
    return {"start_s": cut.start / FPS, "cut_s": cut.cut / FPS, "end_s": cut.end / FPS}


def _frame_view(anchor: Anchor) -> dict[str, Any]:
    return {"media_id": anchor.media_id, "source_s": anchor.source_s}


def _open(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool) -> _Edit:
    owned_item(db, owner_id, item_id)
    return _Edit(db, owner_id, item_id, supported=supported, lock=False)


# ── Price and approval ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Offer:
    group_id: str
    digest: str
    estimate_usd: Decimal
    seconds: int
    window: dict[str, float]
    prompt: str
    prompt_version: str
    language: str | None
    reuse_take_id: uuid.UUID | None
    """A finished version made from exactly this. Using it costs nothing."""
    approved_digest: str
    cut: ResolvedCut
    pictures: tuple[bytes, bytes]
    job_id: uuid.UUID
    revision: int | None

    def view(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "digest": self.digest,
            "estimate_usd": "0.00" if self.reuse_take_id else str(self.estimate_usd),
            "seconds": self.seconds,
            **self.window,
            "reuse_take_id": str(self.reuse_take_id) if self.reuse_take_id else None,
            "note": words("baked_motion", self.language),
        }


def quote_transition(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    idea: Request,
    supported: bool,
) -> Offer:
    """What one tap would buy for this cut and ``idea``. Draws the two pictures, stores nothing."""
    edit = _open(db, owner_id, item_id, supported=supported)
    idea = idea.checked(edit.language)
    group = edit.group(group_id)
    on = {**group, "placement": {**group["placement"], "bypassed": False}}
    others = [other for other in edit.groups if other["id"] != group_id]
    compiled = edit.dry_save([*others, on])
    state = next(state for state in compiled.states if state.group_id == group_id)
    if state.cut is None:
        raise TransitionRefused(state.code, edit.language)
    cut = state.cut
    _still(compiled.plain, cut, edit.language)
    seconds = max(SHORTEST_PAID_S, math.ceil(cut.frames / FPS))
    if seconds > LONGEST_PAID_S:
        raise TransitionRefused("too_long", edit.language)
    takes = _takes(db, owner_id, item_id, group_id)
    if any(map(_is_making, takes)):
        raise TransitionRefused("take_in_progress", edit.language)
    if not has_room_sync(db, item_id):
        raise TransitionRefused(VISUALS_FULL, edit.language)
    files = _files(db, edit, (cut.before, cut.after))
    job_id, language = edit.open.job.id, edit.language
    revision = edit.head.draft_revision if edit.head is not None else None
    after = str(takes[-1].id) if takes else None
    db.rollback()
    with tempfile.TemporaryDirectory(prefix="transition-") as folder:
        studio = _Studio(files, Path(folder), language)
        pair = studio.draw(
            [(cut.before, 0.0), (cut.after, 0.0)], short_side=boundary_pictures.SHORT_SIDE
        )
    pictures = tuple(_png(picture) for picture in pair)
    canvas = json.loads(cut.before.look)["canvas"]
    frames = FrameInputs(*(FrameInput("", "", **frame_identity(png)) for png in pictures))
    payload = {
        "prompt": idea.prompt(),
        "duration": seconds,
        "resolution": "720p",
        "aspect_ratio": "16:9" if canvas[0] > canvas[1] else "9:16",
        "audio": False,
    }
    try:
        quoted = quote_video_job(HAPPY_WAN_I2V, payload, frames)
    except (VideoJobRefused, FrameRefused):
        raise TransitionRefused("budget_unavailable", language) from None
    made = find_admitted_take(
        db, owner_id=owner_id, item_id=item_id, input_digest=quoted.input_digest
    )
    reuse = made is not None and failed_check(made) is None and _fits(made, cut)
    names = {
        "item": str(item_id),
        "group": group_id,
        "after": after,
        "cut": cut.digest,
        "request": quoted.approved_digest,
    }
    return Offer(
        group_id=group_id,
        digest=hashlib.sha256(json.dumps(names, sort_keys=True).encode()).hexdigest(),
        estimate_usd=quoted.estimate_usd,
        seconds=seconds,
        window=_window(cut),
        prompt=payload["prompt"],
        prompt_version=idea.version,
        language=language,
        reuse_take_id=made.id if reuse else None,
        approved_digest=quoted.approved_digest,
        cut=cut,
        pictures=pictures,
        job_id=job_id,
        revision=revision,
    )


def _png(picture: Any) -> bytes:
    out = io.BytesIO()
    Image.fromarray(picture).save(out, format="PNG")
    return out.getvalue()


def approve_transition(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    idea: Request,
    digest: str,
    supported: bool,
) -> dict[str, Any]:
    """Buy the version ``digest`` names, once."""
    owned_item(db, owner_id, item_id)
    bought = find_take(db, owner_id=owner_id, take_key=digest)
    if bought is not None and _belongs(bought, item_id, group_id):
        return read_transition(db, owner_id, item_id, group_id=group_id, supported=supported)
    offer = quote_transition(
        db, owner_id, item_id, group_id=group_id, idea=idea, supported=supported
    )
    if offer.digest != digest:
        raise TransitionRefused("quote_changed", offer.language)
    if offer.reuse_take_id is not None:
        return read_transition(db, owner_id, item_id, group_id=group_id, supported=supported)
    join = _keep_pictures(db, owner_id, item_id, offer)
    _lock(db, owner_id, item_id)
    if find_take(db, owner_id=owner_id, take_key=digest) is None and any(
        map(_is_making, _takes(db, owner_id, item_id, group_id))
    ):
        raise TransitionRefused("take_in_progress", offer.language)
    db.commit()
    try:
        submit_join_take(
            db,
            owner_id=owner_id,
            item_id=item_id,
            join_id=uuid.UUID(join.join.join_id),
            version=join.version,
            take_key=digest,
            prompt=offer.prompt,
            seconds=offer.seconds,
            approved_digest=offer.approved_digest,
            ctx=RunContext(
                creator_id=str(owner_id),
                plan_item_id=str(item_id),
                job_id=str(offer.job_id),
                request_id=digest[:32],
            ),
            metadata={
                "effect_group": {
                    "id": group_id,
                    "input_sha256": [offer.cut.digest],
                    "frames": offer.cut.take_frames,
                    "prompt_version": offer.prompt_version,
                    "parent_revision": offer.revision,
                },
                FIELD: {"version": 1},
            },
        )
    except VisualsFull:
        raise TransitionRefused(VISUALS_FULL, offer.language) from None
    except JoinRefused:
        raise TransitionRefused("quote_changed", offer.language) from None
    except VideoJobRefused as exc:
        gone = exc.code == "operation_removed"
        raise TransitionRefused(
            "not_found" if gone else "budget_unavailable", offer.language
        ) from None
    return read_transition(db, owner_id, item_id, group_id=group_id, supported=supported)


def _keep_pictures(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, offer: Offer) -> SavedJoin:
    """The two pictures, in the saved join of this cut. Its row is what deletes them with the
    post (migration 0151)."""
    join_id = uuid.uuid5(_NAMESPACE, f"{item_id}:{offer.group_id}")
    version = None
    if db.get(EffectJoin, join_id, populate_existing=True) is not None:
        kept = load_join(db, owner_id=owner_id, item_id=item_id, join_id=join_id)
        version = kept.version
    with tempfile.TemporaryDirectory(prefix="transition-") as folder:
        record = _join_record(join_id, offer, Path(folder))
        if version is not None and _pixels(kept.join) == _pixels(record):
            return kept
        try:
            return save_join(
                db, owner_id=owner_id, item_id=item_id, join=record, expected_version=version
            )
        except JoinRefused as exc:
            # The same tap, twice at once: the other one kept the same pictures.
            db.rollback()
            if exc.code == "join_changed":
                now = load_join(db, owner_id=owner_id, item_id=item_id, join_id=join_id)
                if _pixels(now.join) == _pixels(record):
                    return now
            raise TransitionRefused("quote_changed", offer.language) from None


def _pixels(join: JoinRecord) -> tuple[str, str]:
    return join.start.pixel_hash, join.end.pixel_hash


def _join_record(join_id: uuid.UUID, offer: Offer, folder: Path) -> JoinRecord:
    frames = []
    for side, anchor, png in zip(
        ("start", "end"), (offer.cut.before, offer.cut.after), offer.pictures, strict=True
    ):
        path = folder / f"{side}.png"
        path.write_bytes(png)
        frames.append(
            ExtractedReferenceFrame(
                source_id=anchor.media_id,
                revision=json.loads(anchor.look)["file"],
                requested_pts_s=anchor.source_s,
                presentation_pts_s=anchor.source_s,
                rotation_degrees=0.0,
                framing=None,  # the crop is already in the picture
                color_conversion=ColorConversion("bt709", "none"),
                source_start_s=anchor.source_s,
                source_end_s=anchor.source_s,
                handle_before_s=0.0,
                handle_after_s=0.0,
                motion_delta=0.0,
                title_score=0.0,
                image_path=str(path),
                media_path="",
                **frame_identity(png),
            )
        )
    start, end = frames
    digest = dependency_digest(start, end)
    return JoinRecord(
        join_id=str(join_id),
        start=start,
        end=end,
        start_pts_s=start.presentation_pts_s,
        end_pts_s=end.presentation_pts_s,
        entry=None,
        start_range=(start.source_start_s, start.source_end_s),
        end_range=(end.source_start_s, end.source_end_s),
        dependency_digest=digest,
        baseline_digest=digest,
        target_aspect=start.width / start.height,
    )


# ── What there is ───────────────────────────────────────────────────────────────


def _takes(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, group_id: str | None = None
) -> list[GeneratedMediaOperation]:
    statement = (
        select(GeneratedMediaOperation)
        .where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.capability == "video",
            GeneratedMediaOperation.request_metadata.has_key(FIELD),
        )
        .order_by(GeneratedMediaOperation.created_at, GeneratedMediaOperation.id)
        .execution_options(populate_existing=True)
    )
    if group_id is not None:
        statement = statement.where(
            GeneratedMediaOperation.request_metadata["effect_group"]["id"].astext == group_id
        )
    return list(db.scalars(statement))


def _belongs(take: GeneratedMediaOperation, item_id: uuid.UUID, group_id: str) -> bool:
    return take.plan_item_id == item_id and _ordered(take).get("id") == group_id


def _ordered(take: GeneratedMediaOperation) -> dict[str, Any]:
    return take.request_metadata.get("effect_group") or {}


def _fits(take: GeneratedMediaOperation, cut: ResolvedCut | None) -> bool:
    return (
        cut is not None
        and cut.made_for(_ordered(take))
        and _ordered(take).get("frames") == cut.take_frames
    )


def _take_view(
    take: GeneratedMediaOperation, cut: ResolvedCut | None, language: str | None
) -> dict[str, Any]:
    """``ready`` can be chosen. ``alternative`` was made for the cut as it was before an edit.
    ``rejected`` was looked at and is not offered."""
    state, code, reason = "making", None, None
    if _is_making(take):
        pass
    elif take.state == "ready" and take.asset_id is None:
        state, code = "failed", "take_removed"
    elif take.state == "ready" and (failed := failed_check(take)):
        state, code = "rejected", f"take_{failed}"
    elif take.state == "ready" and not _fits(take, cut):
        state, code = "alternative", "take_stale"
    elif take.state == "ready":
        verdict = (take.request_metadata.get(INSPECTION) or {}).get("verdict")
        state, code = "ready", None if verdict == "passed" else "look_over"
    elif take.state == "unknown" and not _has_failed(take):
        state, code = "unknown", "outcome_unknown"
    elif take.state == "provider_complete":
        state, code = "failed", "storage_failed"
        code = VISUALS_FULL if take.failure_code == VISUALS_FULL else code
    else:
        state, code = "failed", "clip_failed"
        if take.failure_code in ("budget_unavailable", "consent_required"):
            code = take.failure_code
        if code == "budget_unavailable":
            reason = budget_reason(take.request_metadata.get("ledger_refusal"))
    return {
        "take_id": str(take.id),
        "state": state,
        "code": code,
        "message": words(code, language) if code else None,
        "reason": reason,
        "can_choose": state == "ready",
        "asset_id": str(take.asset_id) if take.asset_id else None,
        "created_at": take.created_at,
    }


def _views(db: Session, edit: _Edit, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict]:
    groups = cut_effects.cut_groups(edit.groups)
    if not groups:
        return []
    compiled = edit.dry_save(edit.groups)
    states = {state.group_id: state for state in compiled.states}
    takes = _takes(db, owner_id, item_id)
    return [_view(edit, compiled.plain, group, states[group["id"]], takes) for group in groups]


def _view(
    edit: _Edit,
    plain: EditRecipeV2,
    group: Group,
    state: CutEffectState,
    takes: list[GeneratedMediaOperation],
) -> dict[str, Any]:
    cut = state.cut
    if cut is None:  # turned off, or nowhere to play: its versions can still be looked at
        try:
            cut = _cut_of(edit, plain, group["placement"], ())
        except CutBlocked:
            cut = None
    # A version made for the same pictures in an effect she took out is offered here too.
    takes = [
        take
        for take in takes
        if _ordered(take).get("id") == group["id"] or (take.state == "ready" and _fits(take, cut))
    ]
    placement = group["placement"]
    return {
        **state.view(edit.language),
        **(_window(cut) if cut else {}),
        "left_slot_id": placement["left_slot_id"],
        "right_slot_id": placement["right_slot_id"],
        "duration_s": placement["duration_s"],
        "balance": placement.get("balance", 1.0),
        "bypassed": placement["bypassed"],
        "active_take_id": group.get("active_take_id"),
        "pending": any(map(_is_making, takes)),
        "takes": [_take_view(take, cut, edit.language) for take in takes],
        # Where in a version's file the effect starts: its first frame is already on screen.
        "take_starts_at_s": 1 / FPS,
        "note": words("baked_motion", edit.language),
    }


def list_transitions(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool
) -> list[dict[str, Any]]:
    """The effects on a cut. The loop has its own answer (`services/loops.py`)."""
    edit = _open(db, owner_id, item_id, supported=supported)
    cuts = {group["id"] for group in edit.groups if effect_groups.placed(group) == "cut"}
    return [view for view in _views(db, edit, owner_id, item_id) if view["group_id"] in cuts]


def read_transition(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str, supported: bool
) -> dict[str, Any]:
    edit = _open(db, owner_id, item_id, supported=supported)
    for view in _views(db, edit, owner_id, item_id):
        if view["group_id"] == group_id:
            return view
    raise TransitionRefused("not_found", edit.language)


def refuse_loop(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str, supported: bool
) -> None:
    """The loop is priced, bought and moved through `services/loops.py`, under its own switch."""
    edit = _open(db, owner_id, item_id, supported=supported)
    if any(g["id"] == group_id and effect_groups.placed(g) == "loop" for g in edit.groups):
        raise TransitionRefused("not_found", edit.language)


# ── Moves ───────────────────────────────────────────────────────────────────────


def choose_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    take_id: uuid.UUID,
    supported: bool,
) -> dict[str, Any]:
    """Play this version on the cut: a new one or an earlier one."""
    view = read_transition(db, owner_id, item_id, group_id=group_id, supported=supported)
    edit = _open(db, owner_id, item_id, supported=supported)
    take = next((one for one in view["takes"] if one["take_id"] == str(take_id)), None)
    if take is None:
        raise TransitionRefused("not_found", edit.language)
    if not take["can_choose"]:
        raise TransitionRefused(take["code"] or "take_in_progress", edit.language)
    language = edit.language
    db.rollback()
    try:
        moved = effect_group_takes.accept_take(
            db, owner_id, item_id, group_id=group_id, take_id=str(take_id)
        )
    except effect_group_takes.GroupRefused as exc:
        code = "not_found" if exc.code == "effect_group_missing" else "take_unavailable"
        raise TransitionRefused(code, language) from None
    if moved == BUSY:
        raise TransitionRefused("busy", language)
    return read_transition(db, owner_id, item_id, group_id=group_id, supported=supported)
