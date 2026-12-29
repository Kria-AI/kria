"""The illustrated opening of a Montage (KRI-1828): a clean picture of an object turns into a
drawing that becomes the shot the video opens on. docs/pipelines/illustrated-intro.md has the wire
contract and what can go wrong.

`quote` picks the two frames and names the price, `order` buys, `place` puts the finished take in
the draft as one effect group, and `switch_locale` and `remove` change that group. Only `order` can
reach the provider. The words are never a part of what is bought, so every language shows one file.
"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.config import settings
from app.kria.reply_language import say
from app.models import CreatorEditDraft, GeneratedMediaOperation, PlanItemAsset, SoundEffect
from app.pipeline.scene_doc import SCENE_FPS
from app.schemas.effect_group import EffectGroup
from app.services import effect_group_takes as takes
from app.services import effect_groups, reference_frames, scene_clips, scene_placement
from app.services.client_protocol import EFFECT_GROUPS_FEATURE, current_client_features
from app.services.effect_group_takes import GroupRefused
from app.services.effect_groups import Group
from app.services.effect_joins import EffectJoinStore
from app.services.effect_routing import family_unavailable, listed
from app.services.fal_video_jobs import VideoJobRefused, find_admitted_take
from app.services.generated_media import owned_item
from app.services.generated_scenes import scene_clips_available
from app.services.reference_frames import Framing, ReferenceFrameError
from app.services.saved_joins import (
    JoinRefused,
    SavedJoin,
    load_join,
    quote_join_take,
    save_join,
    submit_join_take,
)
from app.services.scene_placement import BUSY, Editable
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull

FRAMES = 90
SECONDS = FRAMES // SCENE_FPS
FRAME_S = 1 / SCENE_FPS
EFFECT = "08"
PROMPT_VERSION = "illustrated-intro.v1"
PROMPT = (
    "Move into {source_object}. Its {texture} becomes {medium}. The lines build the perspective of "
    "{destination}. Travel into the illustration and settle into the supplied real frame. One "
    "continuous move. No titles or added lettering."
)
_NAMESPACE = uuid.UUID("0b1c6f5e-2f1d-5a53-8a0f-6f0c1828a001")
_CANVAS = {"portrait": (1080, 1920), "landscape": (1920, 1080)}
_MAKING = frozenset({"pending", "submitting", "queued", "unknown", "provider_complete"})

Placement = Literal["insert", "cover"]
# What each choice is in the saved record, and the lane its picture plays in.
_PLAYS = {"insert": ("segment", "timeline_slots"), "cover": ("cover", "visual_blocks")}

# Where the parts start out. Every value is an ordinary one of the row, hers to change.
_STYLE: dict[str, dict[str, Any]] = {
    "title": {
        **{"y_frac": 0.44, "size_px": 150.0, "color": "#FFFFFF", "effect": "fade-in"},
        "font_family": "PlayfairDisplay-Bold",
    },
    "subtitle": {
        **{"y_frac": 0.56, "size_px": 58.0, "color": "#FFFFFF", "effect": "slide-up"},
        "font_family": "Inter-Bold",
    },
    "stars": {
        **{"y_frac": 0.33, "size_px": 64.0, "color": "#F5C542", "effect": "pop-in"},
        "font_family": "Inter-Bold",
    },
}
_ROLES = {"title": "title", "subtitle": "subtitle", "stars": "decoration"}
STARS = "★ ★ ★"


@dataclass(frozen=True)
class Look:
    """What the clip shows, never what the title says."""

    source_object: str
    texture: str
    medium: str
    destination: str

    def prompt(self) -> str:
        return PROMPT.format(**{key: " ".join(value.split()) for key, value in vars(self).items()})


@dataclass(frozen=True)
class Shot:
    """One picture of her own footage: a second of the clip, and how close."""

    media_id: str
    source_s: float
    zoom: float = 1.0
    center_x: float = 0.5
    center_y: float = 0.5


@dataclass(frozen=True)
class IntroQuote:
    version: int
    attempt: int
    seconds: int
    estimate_usd: float
    approved_digest: str
    # A finished take of exactly these pictures and words of the prompt. Using it costs nothing.
    take_id: uuid.UUID | None


class SuggestedIdea(Protocol):
    """A whole prompt that `intro_ideas` kept, in place of the four parts."""

    version: str

    def prompt(self) -> str: ...


# ── Who may, and on what ────────────────────────────────────────────────────────


def refusal(code: str) -> str | None:
    """What she reads, for the codes only this module has."""
    told = {
        "unsupported_client": lambda: say(
            en="Update Kria to add an illustrated intro.",
            tr="Çizimli giriş eklemek için Kria'yı güncelle.",
        ),
        "intro_unavailable": lambda: say(
            en="Kria cannot make an intro right now. Try again later.",
            tr="Kria şu anda giriş hazırlayamıyor. Daha sonra yeniden dene.",
        ),
        "intro_not_a_montage": lambda: say(
            en="An illustrated intro only works on a Montage.",
            tr="Çizimli giriş yalnızca Montaj videolarında çalışır.",
        ),
        "intro_opening_unusable": lambda: say(
            en="The video has to open on one of your own video clips. Move one to the start, then "
            "try again.",
            tr="Video kendi video kliplerinden biriyle açılmalı. Birini başa taşı, sonra yeniden "
            "dene.",
        ),
        "intro_clip_too_short": lambda: say(
            en="The first clip is too short to cover. Put the intro before it instead.",
            tr="İlk klip üzerini kapatmak için çok kısa. Girişi onun önüne koy.",
        ),
        "intro_frame_unusable": lambda: say(
            en="Kria cannot use this picture. Pick another moment of the clip.",
            tr="Kria bu görüntüyü kullanamıyor. Klipten başka bir an seç.",
        ),
        "intro_words_missing": lambda: say(
            en="The intro has no words in this language yet.",
            tr="Girişin bu dilde henüz yazısı yok.",
        ),
        "intro_sound_missing": lambda: say(
            en="This sound is gone. Pick another one.",
            tr="Bu ses artık yok. Başka bir ses seç.",
        ),
        "intro_wrong_shape": lambda: say(
            en="This version was made for another video shape. Make a new one.",
            tr="Bu sürüm başka bir video biçimi için yapıldı. Yenisini yap.",
        ),
        "intro_lanes_blocked": lambda: say(
            en="Drawings, timed cards and color moments cannot move with an intro. Cover the first "
            "clip instead.",
            tr="Çizimler, zamanlı kartlar ve renk anları girişle birlikte kayamıyor. Bunun yerine "
            "ilk klibin üzerini kapat.",
        ),
        "intro_no_room": lambda: say(
            en="Another picture already plays at the start. Move it or take it out first.",
            tr="Başlangıçta zaten başka bir görsel var. Önce onu taşı ya da çıkar.",
        ),
        "intro_idea_gone": lambda: say(
            en="The video changed since this idea was written. Ask for new ideas.",
            tr="Bu fikir yazıldığından beri video değişti. Yeni fikirler iste.",
        ),
        "intro_idea_asks_for_words": lambda: say(
            en="Kria draws the picture without words and can't sort your words out right now. "
            "Describe only what you want to see. You can change the title afterwards.",
            tr="Kria resmi yazısız çizer ve şu anda yazılarını ayıramıyor. Yalnızca görmek "
            "istediğini anlat. Başlığı sonra değiştirebilirsin.",
        ),
        "intro_quote_changed": lambda: say(
            en="The video or the price has changed. Check the price again.",
            tr="Video ya da fiyat değişti. Fiyatı yeniden kontrol et.",
        ),
    }.get(code)
    return told() if told else None


def _open(user_id: uuid.UUID) -> None:
    """Both choices play a video as a part of the picture, so both wait for the app that shows a
    generated clip in a Montage (KRI-1741). Any other app is refused with nothing written."""
    if not settings.effect_groups_for(user_id):
        raise GroupRefused("effect_groups_disabled")
    if EFFECT_GROUPS_FEATURE not in current_client_features() or not scene_clips_available(user_id):
        raise GroupRefused("unsupported_client")


def _may_buy(user_id: uuid.UUID) -> None:
    _open(user_id)
    if family_unavailable(user_id, "two_anchor") or listed((EFFECT,)):
        raise GroupRefused("intro_unavailable")


def can_make(user_id: uuid.UUID) -> bool:
    """Whether this app may offer her a new intro. Reading and removing one never need it."""
    try:
        _may_buy(user_id)
    except GroupRefused:
        return False
    return True


def _montage(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, lock: bool) -> Editable:
    try:
        owned_item(db, owner_id, item_id)
    except ValueError:
        raise GroupRefused("not_found") from None
    edit = scene_placement.editable(db, owner_id, item_id, lock=lock)
    if edit.host != "montage":
        raise GroupRefused("intro_not_a_montage")
    return edit


def _canvas(edit: Editable) -> str:
    from app.services.phone_editor import _resolved_output_orientation  # noqa: PLC0415
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    recipe = _pinned_recipe(edit.job.assembly_plan or {}, edit.variant_key)
    return _resolved_output_orientation(edit.variant, recipe)


def intro_of(edit: dict[str, Any]) -> Group | None:
    lanes = {lane for _, lane in _PLAYS.values()}
    return next(
        (
            group
            for group in edit.get(effect_groups.KEY) or []
            if effect_groups.known(group)
            and group["kind"] == "illustrated_title"
            and (effect_groups.picture(group).get("ref") or {}).get("lane") in lanes
        ),
        None,
    )


def _choice(group: Group) -> Placement:
    return "insert" if group["placement"]["type"] == "segment" else "cover"


# ── The frame it ends on ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Anchor:
    media_id: str
    source_s: float
    crop: tuple[float, float, float, float] | None

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def _ends_on(job: Any, edit: dict[str, Any], placement: Placement) -> _Anchor:
    """The picture the video goes on from. Inserted before the opening clip that is the clip's first
    picture; over the clip it is the last one covered, so the next picture is a new one."""
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    made = scene_clips.scene_sources(edit)
    group = intro_of(edit)
    own = effect_groups.picture(group)["ref"]["row_id"] if group else None
    row = next(
        (
            row
            for row in _variant_slots(edit, job)
            if not row.get("removed") and row.get("slot_id") != own
        ),
        None,
    )
    if (
        row is None
        or str(row.get("media_id")) in made
        or row.get("media_kind") not in (None, "video")
        or row.get("freeze_hold_s")
        or row.get("tilt")
        or row.get("layout") == "supporting_card"
    ):
        raise GroupRefused("intro_opening_unusable")
    if placement == "cover" and float(row["duration_s"]) < SECONDS + FRAME_S - 1e-6:
        raise GroupRefused("intro_clip_too_short")
    into = (FRAMES - 1) * FRAME_S * float(row.get("playback_rate") or 1.0)
    at = float(row["in_s"]) + (into if placement == "cover" else 0.0)
    crop = row.get("source_crop")
    window = tuple(round(crop[key], 6) for key in ("x", "y", "width", "height")) if crop else None
    return _Anchor(str(row["media_id"]), round(at, 6), window)


def ends_on_opening(job: Any, edit: dict[str, Any], group: Group) -> bool:
    """Whether the active take still ends on the picture the video goes on from."""
    end = next((s for s in group["sources"] if s["role"] == "end_frame"), None)
    try:
        anchor = _ends_on(job, edit, _choice(group))
    except GroupRefused:
        return False
    return end is not None and end.get("sha256") == anchor.digest


# ── Buying ──────────────────────────────────────────────────────────────────────


def _window(size: tuple[int, int], canvas: str, shot: Shot) -> Framing:
    """The part of an upright picture a zoom about a center shows on the canvas, moved inside."""
    wide, high = _CANVAS[canvas]
    shape = (wide / high) / (size[0] / size[1])
    width, height = min(1.0, shape) / shot.zoom, min(1.0, 1 / shape) / shot.zoom
    return Framing(
        x=min(max(shot.center_x - width / 2, 0.0), 1 - width),
        y=min(max(shot.center_y - height / 2, 0.0), 1 - height),
        width=width,
        height=height,
    )


def _within(outer: tuple[float, ...] | None, size: tuple[int, int], canvas: str) -> Framing:
    """What the phone shows of a clip that fills the canvas: her crop of it, then the middle."""
    x, y, width, height = outer or (0.0, 0.0, 1.0, 1.0)
    inner = _window((round(size[0] * width), round(size[1] * height)), canvas, Shot("", 0))
    return Framing(
        x=x + inner.x * width,
        y=y + inner.y * height,
        width=inner.width * width,
        height=inner.height * height,
    )


def _proxies(edit: Editable, media_ids: set[str]) -> dict[str, Any]:
    from app.services.phone_sources import (  # noqa: PLC0415
        PHONE_SOURCES_FIELD,
        PhoneSourceBinding,
    )

    rows = (edit.job.assembly_plan or {}).get(PHONE_SOURCES_FIELD) or []
    found = {
        binding.media_id: binding
        for binding in map(PhoneSourceBinding.model_validate, rows)
        if binding.media_id in media_ids
    }
    if media_ids - found.keys():
        raise GroupRefused("intro_frame_unusable")
    return found


@dataclass(frozen=True)
class _Pair:
    """The two pictures of one take. The same two are always the same saved join."""

    edit: Editable
    canvas: str
    start: Shot
    end: _Anchor
    files: dict[str, Any]
    join_id: uuid.UUID


def _pair(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, placement: Placement, start: Shot
) -> _Pair:
    edit = _montage(db, owner_id, item_id, lock=False)
    canvas = _canvas(edit)
    end = _ends_on(edit.job, _projected(db, edit), placement)
    files = _proxies(edit, {start.media_id, end.media_id})
    named = {
        "canvas": canvas,
        "start": [asdict(start), files[start.media_id].generation],
        "end": [asdict(end), files[end.media_id].generation],
    }
    join_id = uuid.uuid5(_NAMESPACE, f"{item_id}:{json.dumps(named, sort_keys=True)}")
    return _Pair(edit, canvas, start, end, files, join_id)


def quote(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    placement: Placement,
    start: Shot,
    look: Look | SuggestedIdea,
) -> IntroQuote:
    """The two pictures, kept with the post, and what a take between them costs. Asking again with
    nothing changed is the same pair and the same price."""
    _may_buy(owner_id)
    pair = _pair(db, owner_id, item_id, placement, start)
    db.rollback()  # reading footage holds no lock and no connection
    try:
        try:
            saved = load_join(db, owner_id=owner_id, item_id=item_id, join_id=pair.join_id)
        except JoinRefused:
            saved = _take_frames(db, owner_id, item_id, pair)
        offer = quote_join_take(saved, prompt=look.prompt(), seconds=SECONDS)
    except (JoinRefused, ReferenceFrameError):
        raise GroupRefused("intro_frame_unusable") from None
    except VideoJobRefused as exc:
        raise _not_bought(exc) from None
    made = find_admitted_take(
        db, owner_id=owner_id, item_id=item_id, input_digest=offer.input_digest
    )
    return IntroQuote(
        version=saved.version,
        attempt=_bought(db, owner_id, item_id, offer.approved_digest),
        seconds=SECONDS,
        estimate_usd=float(offer.estimate_usd),
        approved_digest=offer.approved_digest,
        take_id=made.id if made is not None and _fills_the_slot(made) else None,
    )


def _take_frames(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    pair: _Pair,
) -> SavedJoin:
    start, end, canvas, files = pair.start, pair.end, pair.canvas, pair.files
    with tempfile.TemporaryDirectory(prefix="illustrated-intro-") as directory:
        local = {}
        for index, (media_id, binding) in enumerate(sorted(files.items())):
            local[media_id] = path = Path(directory) / f"{index}.mp4"
            storage.download_generation_to_file(
                binding.proxy_path, str(path), generation=binding.generation
            )
        store = EffectJoinStore(out_dir=Path(directory) / "frames")
        for side, media_id, at in (
            ("start", start.media_id, start.source_s),
            ("end", end.media_id, end.source_s),
        ):
            probed = reference_frames._probe(local[media_id])
            size = reference_frames._upright_size(
                probed["width"], probed["height"], probed["rotation"]
            )
            if not 0 <= at <= probed["pts"][-1] + FRAME_S:
                raise ReferenceFrameError("the clip has no picture at that second")
            store.add_source(
                side,
                path=local[media_id],
                revision=files[media_id].generation,
                source_start_s=0.0,
                source_end_s=probed["pts"][-1],
                framing=_window(size, canvas, start)
                if side == "start"
                else _within(end.crop, size, canvas),
            )
        wide, high = _CANVAS[canvas]
        join = store.create_join(
            str(pair.join_id),
            start_source_id="start",
            end_source_id="end",
            start_pts_s=start.source_s,
            end_pts_s=end.source_s,
            entry=EFFECT,
            target_aspect=wide / high,
        )
        return save_join(db, owner_id=owner_id, item_id=item_id, join=join, expected_version=None)


def _bought(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, approved_digest: str) -> int:
    """How many takes she already asked for at exactly this quote. It makes one more a new take, and
    a repeated tap the same one."""
    return int(
        db.scalar(
            select(func.count()).where(
                GeneratedMediaOperation.user_id == owner_id,
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.capability == "video",
                GeneratedMediaOperation.approved_digest == approved_digest,
            )
        )
        or 0
    )


def order(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    placement: Placement,
    start: Shot,
    look: Look | SuggestedIdea,
    version: int,
    attempt: int,
    approved_digest: str,
) -> uuid.UUID:
    """Buy the take she saw the price of, once however often she taps. The pictures are found again
    from the edit, so an opening that changed since the quote is asked about first."""
    _may_buy(owner_id)
    pair = _pair(db, owner_id, item_id, placement, start)
    if attempt > _bought(db, owner_id, item_id, approved_digest):
        raise GroupRefused("intro_quote_changed")
    head = scene_placement._head(db, pair.edit, lock=False)
    parent = head.draft_revision if head is not None else None
    ctx = RunContext(
        creator_id=str(owner_id), plan_item_id=str(item_id), job_id=str(pair.edit.job.id)
    )
    try:
        saved = load_join(db, owner_id=owner_id, item_id=item_id, join_id=pair.join_id)
        operation = submit_join_take(
            db,
            owner_id=owner_id,
            item_id=item_id,
            join_id=pair.join_id,
            version=version,
            take_key=uuid.uuid5(_NAMESPACE, f"{pair.join_id}:{approved_digest}:{attempt}").hex,
            prompt=look.prompt(),
            seconds=SECONDS,
            approved_digest=approved_digest,
            ctx=ctx,
            metadata={
                "effect_group": {
                    "effect": EFFECT,
                    "frames": FRAMES,
                    "prompt_version": getattr(look, "version", PROMPT_VERSION),
                    "input_sha256": [saved.join.start.pixel_hash, saved.join.end.pixel_hash],
                    "parent_revision": parent,
                    "start": asdict(start),
                    "ends_on": pair.end.digest,
                }
            },
        )
    except JoinRefused:
        raise GroupRefused("intro_quote_changed") from None
    except VisualsFull:
        raise GroupRefused(VISUALS_FULL) from None
    except VideoJobRefused as exc:
        raise _not_bought(exc) from None
    return operation.id


def _not_bought(exc: VideoJobRefused) -> GroupRefused:
    known = {
        "digest_mismatch": "intro_quote_changed",
        "take_conflict": "intro_quote_changed",
        "operation_removed": "not_found",
        "frame_aspect": "intro_frame_unusable",
    }
    return GroupRefused(known.get(exc.code, "budget_unavailable"))


def _fills_the_slot(operation: GeneratedMediaOperation) -> bool:
    ordered = (operation.request_metadata or {}).get("effect_group") or {}
    return (
        ordered.get("frames") == FRAMES
        and ordered.get("effect") == EFFECT
        and round(float(operation.duration_s or 0) * SCENE_FPS) == FRAMES
    )


# ── In the draft ────────────────────────────────────────────────────────────────


def _projected(db: Session, edit: Editable) -> dict[str, Any]:
    head = scene_placement._head(db, edit, lock=False)
    return takes.as_opened(edit, head).projected


def _over(edit: Editable, payload: dict[str, Any]) -> Any:
    """The edit with ``payload`` as its draft, before that draft is written."""
    draft = SimpleNamespace(
        base_job_id=edit.job.id,
        draft_revision=0,
        snapshot_json={"kind": "editor", "editor_payload": payload},
    )
    return takes.as_opened(edit, draft)


def _drafted(edit: Editable, head: CreatorEditDraft | None) -> Any:
    """The open edit. Without a draft it starts as the one the editor would open, whole."""
    from app.kria.drafts import bootstrap_editor_payload  # noqa: PLC0415
    from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415

    base = takes.as_opened(edit, head)
    if base.prior_payload:
        return base
    return _over(
        edit,
        bootstrap_editor_payload(edit.job, edit.variant_key, variant_render_baseline(edit.variant)),
    )


def _with_lanes(edit: Editable, base: Any, **lanes: Any) -> dict[str, Any]:
    from app.routes.generative_jobs import (  # noqa: PLC0415
        EditorCommitRequest,
        variant_render_baseline,
    )
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        editor_payload_dump,
        merge_editor_draft,
    )

    request = EditorCommitRequest.model_validate(
        {"base_generation": variant_render_baseline(edit.variant), **lanes}
    )
    return merge_editor_draft(base.prior_payload, editor_payload_dump(request))


def _lane(edit: Editable, shown: dict[str, Any], lane: str) -> list[dict[str, Any]]:
    from app.services.kria_editor_ops import _visual_media_rows  # noqa: PLC0415

    if lane == "visual_blocks":
        return _visual_media_rows(edit.job, shown)
    return copy.deepcopy(shown.get(lane) or [])


def _own_rows(group: Group, lane: str) -> set[str]:
    refs = [child.get("ref") or {} for child in group["children"]]
    return {ref["row_id"] for ref in refs if ref.get("lane") == lane}


_LAYERS = ("text_elements", "sound_effects")


def _lift(edit: Editable, base: Any, group: Group) -> tuple[Any, dict[str, list[dict[str, Any]]]]:
    """The edit without the intro, and its layers as they were. Layers go first and come back last:
    a cut that moves takes every line of text along with the footage under it."""
    held, left = {}, {}
    for lane in (*_LAYERS, "visual_blocks"):
        own, rows = _own_rows(group, lane), _lane(edit, base.projected, lane)
        held[lane] = [row for row in rows if row.get("id") in own]
        if held[lane]:
            left[lane] = [row for row in rows if row.get("id") not in own]
    base = _over(edit, _with_lanes(edit, base, **left)) if left else base
    for slot_id in _own_rows(group, "timeline_slots"):
        index = _slot_index(edit, base.projected, slot_id)
        if index is not None:
            op = {"op": "remove_clip", "slot_index": index}
            base = _over(edit, scene_placement._compile(edit, base, [op]))
    return base, held


def _slot_index(edit: Editable, shown: dict[str, Any], slot_id: str) -> int | None:
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    return next(
        (
            index
            for index, row in enumerate(_variant_slots(shown, edit.job))
            if row.get("slot_id") == slot_id and not row.get("removed")
        ),
        None,
    )


def place(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    take_id: uuid.UUID,
    placement: Placement,
    words: dict[str, dict[str, str]] | None = None,
    locale: str | None = None,
    sound_effect_id: str | None = None,
) -> str | Literal["busy"]:
    """The id of the intro that plays ``take_id``, in one draft revision. An edit that has one keeps
    its layers as they are, and only the picture and where it plays change. Costs nothing."""
    _open(owner_id)
    edit = _montage(db, owner_id, item_id, lock=False)
    operation = _finished_take(db, owner_id, item_id, take_id)
    binding = None
    if str(operation.asset_id) not in scene_clips.scene_sources(edit.variant):
        binding = scene_placement._scene_binding(db, edit, operation.asset_id)
    db.rollback()

    edit = _montage(db, owner_id, item_id, lock=True)
    operation = _finished_take(db, owner_id, item_id, take_id)
    head = scene_placement._head(db, edit, lock=True)
    base = _drafted(edit, head)
    group = copy.deepcopy(intro_of(base.projected))
    if group and group.get("active_take_id") == str(take_id) and _choice(group) == placement:
        db.rollback()
        return group["id"]
    if group is None and (not words or locale not in words):
        raise GroupRefused("intro_words_missing")
    if _busy(db, edit):
        return BUSY
    _same_shape(operation, _canvas(edit))
    others = [
        other
        for other in base.projected.get(effect_groups.KEY) or []
        if group is None or other["id"] != group["id"]
    ]
    if group is None:
        group, held = _new_group(db, words, locale, sound_effect_id)
    else:
        base, held = _lift(edit, base, group)
    anchor = _ends_on(edit.job, base.projected, placement)

    receipt = takes.take_receipt(operation)
    group["takes"] = [t for t in group["takes"] if t["id"] != receipt["id"]] + [receipt]
    group["active_take_id"] = receipt["id"]
    kind, lane = _PLAYS[placement]
    group["placement"] = {"type": kind, "start_s": 0.0, "end_s": float(SECONDS)}
    picture = effect_groups.picture(group)
    group["sources"] = _sources(anchor, operation, placement)

    asset_id = str(operation.asset_id)
    if binding is not None:
        # Every file the phone fetches has a receipt. This one also says that it plays whole.
        played = scene_clips.length_receipt(edit, base.projected, 0.0, binding)
        edit = scene_placement._admitted(edit, binding, played)
        base = _over(edit, base.prior_payload)
    if placement == "insert":
        picture["ref"] = {"lane": lane, "row_id": scene_clips.slot_id(asset_id)}
        base = _insert(db, edit, base, asset_id)
    else:
        picture["ref"] = {"lane": lane, "row_id": f"{group['id']}-picture"}
    lanes = _laid(edit, base, held)
    if placement == "cover":
        blocks = [
            r for r in _lane(edit, base.projected, lane) if r["id"] != picture["ref"]["row_id"]
        ]
        if any(float(row["start_s"]) < SECONDS - 1e-6 for row in blocks):
            raise GroupRefused("intro_no_room")
        lanes[lane] = [*blocks, _block(db, picture["ref"]["row_id"], operation)]
    payload = _with_lanes(edit, base, **lanes) if lanes else copy.deepcopy(base.prior_payload)
    _draw_framing(group, payload)
    group = EffectGroup.model_validate(group).model_dump(mode="json", exclude_none=True)
    _store(db, edit, head, payload, [*others, group], en="Added an intro", tr="Giriş eklendi")
    return group["id"]


def _insert(db: Session, edit: Editable, base: Any, asset_id: str) -> Any:
    """The take as the video's first clip, whole and silent (`scene_clips`)."""
    from app.services import generated_overlay_pool  # noqa: PLC0415

    if scene_clips.blocked_lanes(edit.job, base.projected):
        raise GroupRefused("intro_lanes_blocked")
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(
            db, edit.item.id, edit.job.user_id, ids=(uuid.UUID(asset_id),)
        )
    )
    op = {"op": "add_scene_clip", "asset_id": asset_id, "at_index": 0}
    return _over(edit, scene_placement._compile(edit, base, [op], pool))


def _laid(
    edit: Editable, base: Any, held: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    return {
        lane: [*_lane(edit, base.projected, lane), *rows]
        for lane in _LAYERS
        if (rows := held.get(lane))
    }


def _block(db: Session, row_id: str, operation: GeneratedMediaOperation) -> dict[str, Any]:
    return {
        "id": row_id,
        "kind": "media",
        "start_s": 0.0,
        "end_s": float(SECONDS),
        "asset_id": str(operation.asset_id),
        "src_gcs_path": db.get_one(PlanItemAsset, operation.asset_id).gcs_path,
        "media_kind": "video",
        "source_duration_s": float(operation.duration_s),
        "trim_start_s": 0.0,
        "display_mode": "fullscreen",
        "transform": {"fit_mode": "cover"},
    }


def _draw_framing(group: Group, payload: dict[str, Any]) -> None:
    """Her framing of the picture stays when the picture or its place changes."""
    from app.services.effect_group_edits import picture_crop  # noqa: PLC0415

    ref = effect_groups.picture(group)["ref"]
    row = effect_groups.row_of(payload.get(ref["lane"]) or [], ref)
    if row is not None and (crop := picture_crop(group)) is not None:
        row["source_crop"] = crop


def _new_group(
    db: Session,
    words: dict[str, dict[str, str]],
    locale: str,
    sound_effect_id: str | None,
) -> tuple[Group, dict[str, list[dict[str, Any]]]]:
    group_id = f"intro-{uuid.uuid4().hex[:12]}"
    children: list[dict[str, Any]] = [{"id": "picture", "role": "picture"}]
    rows, sounds = [], []
    for name, role in _ROLES.items():
        says = {key: said[name].strip() for key, said in words.items() if said.get(name)}
        if name == "stars":
            text = STARS
        elif locale not in says:
            continue
        else:
            text = says[locale]
        row_id = f"{group_id}-{name}"
        rows.append(
            {
                **{"id": row_id, "text": text, "role": "generative_intro", "position": "custom"},
                **{"start_s": 0.0, "end_s": float(SECONDS), "x_frac": 0.5, "alignment": "center"},
                **_STYLE[name],
            }
        )
        child = {"id": name, "role": role, "ref": {"lane": "text_elements", "row_id": row_id}}
        if name != "stars":
            child["texts"] = {key: {"text": text} for key, text in says.items()}
        children.append(child)
    if sound_effect_id is not None:
        sound = db.get(SoundEffect, sound_effect_id) if settings.sound_effects_enabled else None
        if sound is None or sound.status != "ready" or not sound.audio_gcs_path:
            raise GroupRefused("intro_sound_missing")
        row_id = f"{group_id}-cue"
        sounds.append(
            {
                **{"id": row_id, "sound_effect_id": sound.id, "src_gcs_path": sound.audio_gcs_path},
                **{"at_s": 0.0, "gain": 1.0, "duration_s": sound.duration_s, "label": sound.name},
            }
        )
        children.append(
            {"id": "cue", "role": "cue", "ref": {"lane": "sound_effects", "row_id": row_id}}
        )
    children.append({"id": "grade", "role": "grade", "grade": {}})
    group = {
        **{"id": group_id, "version": 1, "kind": "illustrated_title", "locale": locale},
        **{"children": children, "sources": [], "takes": []},
    }
    return group, {"text_elements": rows, "sound_effects": sounds}


def _sources(
    anchor: _Anchor, operation: GeneratedMediaOperation, placement: Placement
) -> list[dict[str, Any]]:
    """The footage the take stands on. ``sha256`` of the end frame is there only while the take was
    made for the picture the video goes on from (`ends_on_opening`)."""
    ordered = (operation.request_metadata or {}).get("effect_group") or {}
    start = Shot(**ordered["start"])
    end = {
        "role": "end_frame",
        "media_id": anchor.media_id,
        "start_s": anchor.source_s,
        "end_s": anchor.source_s,
    }
    if ordered["ends_on"] == anchor.digest:
        end["sha256"] = anchor.digest
    sources = [
        {
            "role": "start_frame",
            "media_id": start.media_id,
            "start_s": start.source_s,
            "end_s": start.source_s,
            "framing": {"zoom": start.zoom, "center_x": start.center_x, "center_y": start.center_y},
        },
        end,
    ]
    if placement == "cover":
        covered = {
            "role": "replaced",
            "media_id": anchor.media_id,
            "start_s": max(0.0, round(anchor.source_s - (FRAMES - 1) * FRAME_S, 6)),
            "end_s": round(anchor.source_s + FRAME_S, 6),
        }
        sources.append(covered)
    return sources


def _finished_take(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, take_id: uuid.UUID
) -> GeneratedMediaOperation:
    operation = db.scalar(takes._finished(owner_id, item_id, [str(take_id)]))
    if operation is None or not _fills_the_slot(operation):
        raise GroupRefused("take_unavailable")
    return operation


def _same_shape(operation: GeneratedMediaOperation, canvas: str) -> None:
    asked = operation.request_metadata["payload"]["aspect_ratio"]
    if (asked == "16:9") != (canvas == "landscape"):
        raise GroupRefused("intro_wrong_shape")


def _busy(db: Session, edit: Editable) -> bool:
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    if thread_busy(db, edit.thread.id):
        db.rollback()
        return True
    return False


def _store(
    db: Session,
    edit: Editable,
    head: CreatorEditDraft | None,
    payload: dict[str, Any],
    groups: list[Group],
    *,
    en: str,
    tr: str,
) -> None:
    from app.kria.runtime import _thread_say  # noqa: PLC0415

    payload = effect_groups.with_groups(payload, groups, edit.variant)
    scene_placement._write(db, edit, head, payload, _thread_say(edit.thread, en=en, tr=tr))
    db.commit()


def _changed(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID
) -> tuple[Editable, CreatorEditDraft | None, Any, Group, list[Group]] | None:
    """The locked edit with a copy of its intro and the other moments. None when it is busy."""
    if not settings.effect_groups_for(owner_id):
        raise GroupRefused("effect_groups_disabled")
    edit = _montage(db, owner_id, item_id, lock=True)
    head = scene_placement._head(db, edit, lock=True)
    base = _drafted(edit, head)
    group = copy.deepcopy(intro_of(base.projected))
    if group is None:
        raise GroupRefused("effect_group_missing")
    if _busy(db, edit):
        return None
    others = [g for g in base.projected[effect_groups.KEY] if g["id"] != group["id"]]
    return edit, head, base, group, others


def switch_locale(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, locale: str
) -> str | Literal["busy"]:
    """The other language's words on the same rows, so every color, font, place and star stays. The
    file is not touched: the clip has no lettering."""
    if (opened := _changed(db, owner_id, item_id)) is None:
        return BUSY
    edit, head, base, group, others = opened
    if group.get("locale") == locale:
        db.rollback()
        return group["id"]
    worded = [child for child in group["children"] if child["role"] in ("title", "subtitle")]
    if not worded or any(locale not in (child.get("texts") or {}) for child in worded):
        raise GroupRefused("intro_words_missing")
    rows = _lane(edit, base.projected, "text_elements")
    for child in worded:
        wording = child["texts"][locale]
        row = child.get("held") or effect_groups.row_of(rows, child["ref"])
        if row is not None:
            row.update({key: wording[key] for key in ("text", "size_px") if key in wording})
            row.pop("text_language", None)
    group["locale"] = locale
    payload = _with_lanes(edit, base, text_elements=rows)
    _store(
        db, edit, head, payload, [*others, group], en="Changed the language", tr="Dil değiştirildi"
    )
    return group["id"]


def remove(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> None | Literal["busy"]:
    """The video as it was without the intro, in one draft revision that Undo takes back. The take
    stays in her Visuals, and `place` puts it back for nothing."""
    if (opened := _changed(db, owner_id, item_id)) is None:
        return BUSY
    edit, head, base, group, others = opened
    base, _ = _lift(edit, base, group)
    _store(
        db, edit, head, base.prior_payload, others, en="Took the intro out", tr="Giriş çıkarıldı"
    )
    return None


def read(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any] | None:
    """The intro of the open edit. Its parts are in `effect_group_inspector.read`."""
    if not settings.effect_groups_for(owner_id):
        raise GroupRefused("effect_groups_disabled")
    edit = _montage(db, owner_id, item_id, lock=False)
    shown = _projected(db, edit)
    if (group := intro_of(shown)) is None:
        return None
    worded = [set(child["texts"]) for child in group["children"] if child.get("texts")]
    return {
        "group_id": group["id"],
        "placement": _choice(group),
        "take_id": group.get("active_take_id"),
        "locale": group.get("locale"),
        "locales": sorted(set.intersection(*worded)) if worded else [],
        "ends_on_opening": ends_on_opening(edit.job, shown, group),
    }


def take_state(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, take_id: uuid.UUID
) -> Literal["making", "ready", "failed"]:
    operation = db.get(GeneratedMediaOperation, take_id)
    if (
        operation is None
        or (operation.user_id, operation.plan_item_id) != (owner_id, item_id)
        or not (operation.request_metadata or {}).get("effect_group")
    ):
        raise GroupRefused("not_found")
    if operation.state == "ready" and operation.asset_id is not None:
        return "ready"
    return "making" if operation.state in _MAKING else "failed"
