"""Generated instrumentals mixed under original voice and crowd audio (KRI-1825).

Generation happens after picture timing is known. The owned MP3 and the mix recipe stay on
the take. Mute, trim, slip, volume, fades, speech ducking, replace and undo reuse that file
and never call the model. A composition change needs a new approval. Failure keeps the
original audio. Instrument stems are never returned.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.models import GeneratedMediaOperation
from app.pipeline.instrumental_audio import (
    MixRecipe,
    mix_instrumental_under_original,
)
from app.services.effect_routing import (
    UnavailableReason,
    budget_reason,
    family_unavailable,
    listed,
)
from app.services.fal_music_jobs import (
    ELEVENLABS_MUSIC_V25,
    MusicJobRefused,
    quote_music_job,
    quote_payload_for_picture,
    submit_music_job,
)
from app.services.generated_media import owned_item

LONDON_AWAY_PROMPT = (
    "36 second instrumental stadium anthem for an away fans match-day short film in London. "
    "EXACTLY 120 BPM in 4/4 steady throughout. Start immediately with a sharp string ostinato, "
    "huge stomping terrace drums and a modern punchy breakbeat with muscular sub bass. At 8 "
    "seconds drop into a swaggering bass riff, at 20 seconds introduce an uplifting grand "
    "orchestral countermelody on strings over drum breaks. Big decisive final hit at second 35, "
    "short decay. Dry, close, gritty, stylish UK sports film, large dynamic contrasts. No vocals "
    "or chanting."
)
PROMPT_VERSION = "instrumental-template.v1"
_FIELD = "instrumental"


class InstrumentalRefused(Exception):
    """``reason`` says which gate refused, when one did (KRI-1834)."""

    def __init__(self, code: str, reason: UnavailableReason | None = None) -> None:
        self.code = code
        self.reason = reason or (
            UnavailableReason.BUDGET_OUT if code == "budget_unavailable" else None
        )
        super().__init__(code)


@dataclass(frozen=True)
class InstrumentalQuote:
    digest: str
    approved_digest: str
    estimate_usd: str
    price_version: str
    price_known: bool
    payload: dict[str, Any]
    picture_duration_s: float
    locked_cuts_s: list[float]


# The registry's instrumental (`effect_routing.EFFECTS`): what these routes make.
INSTRUMENTAL_EFFECTS = ("11",)


def closed_reason(user_id: uuid.UUID) -> UnavailableReason | None:
    """Why this account may not use instrumentals at all, the saved take included, or None."""
    return family_unavailable(user_id, "instrumental")


def unavailable_reason(user_id: uuid.UUID) -> UnavailableReason | None:
    """Why this account may not buy a new instrumental now, or None when it may. The effect list
    closes only this: the saved take is still read, mixed, swapped and undone."""
    return closed_reason(user_id) or listed(INSTRUMENTAL_EFFECTS)


def available(user_id: uuid.UUID) -> bool:
    return unavailable_reason(user_id) is None


def quote_instrumental(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    picture_duration_s: float,
    locked_cuts_s: list[float] | None = None,
    prompt: str | None = None,
) -> InstrumentalQuote:
    owned_item(db, owner_id, item_id)
    if picture_duration_s <= 0:
        raise InstrumentalRefused("timing_unknown")
    payload = quote_payload_for_picture(
        picture_duration_s=picture_duration_s, prompt=prompt or LONDON_AWAY_PROMPT
    )
    try:
        priced = quote_music_job(ELEVENLABS_MUSIC_V25, payload)
    except MusicJobRefused as exc:
        raise InstrumentalRefused(exc.code) from None
    if priced.estimate_usd <= 0:
        raise InstrumentalRefused("unpriced")
    names = {
        "item": str(item_id),
        "request": priced.approved_digest,
        "picture_duration_s": round(picture_duration_s, 3),
        "locked_cuts_s": list(locked_cuts_s or []),
        "prompt_version": PROMPT_VERSION,
    }
    digest = hashlib.sha256(json.dumps(names, sort_keys=True).encode()).hexdigest()
    return InstrumentalQuote(
        digest=digest,
        approved_digest=priced.approved_digest,
        estimate_usd=str(priced.estimate_usd),
        price_version=priced.price_version,
        price_known=True,
        payload=payload,
        picture_duration_s=picture_duration_s,
        locked_cuts_s=list(locked_cuts_s or []),
    )


def approve_instrumental(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    digest: str,
    picture_duration_s: float,
    locked_cuts_s: list[float] | None = None,
    prompt: str | None = None,
    ctx: RunContext,
    client=None,
) -> dict[str, Any]:
    offer = quote_instrumental(
        db,
        owner_id,
        item_id,
        picture_duration_s=picture_duration_s,
        locked_cuts_s=locked_cuts_s,
        prompt=prompt,
    )
    if offer.digest != digest:
        raise InstrumentalRefused("quote_changed")
    take_key = f"instrumental:{item_id}:{digest}"
    try:
        operation = submit_music_job(
            db,
            owner_id=owner_id,
            item_id=item_id,
            take_key=take_key,
            model=ELEVENLABS_MUSIC_V25,
            payload=offer.payload,
            approved_digest=offer.approved_digest,
            ctx=ctx,
            metadata={
                _FIELD: {
                    "picture_duration_s": picture_duration_s,
                    "locked_cuts_s": list(locked_cuts_s or []),
                    "prompt_version": PROMPT_VERSION,
                    "recipe": MixRecipe(
                        picture_duration_s=picture_duration_s,
                        locked_cuts_s=list(locked_cuts_s or []),
                        trim_end_s=picture_duration_s,
                    ).as_dict(),
                    "history": [],
                    "active": True,
                }
            },
            client=client,
        )
    except MusicJobRefused as exc:
        raise InstrumentalRefused(exc.code) from None
    _activate_take(db, owner_id, item_id, operation.id)
    return read_instrumental(db, owner_id, item_id, operation.id)


def request_new_composition(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    digest: str,
    picture_duration_s: float,
    prompt: str,
    locked_cuts_s: list[float] | None = None,
    ctx: RunContext,
    client=None,
) -> dict[str, Any]:
    """A composition change is a new take and needs its own approval digest."""
    current = _active_take(db, owner_id, item_id)
    if current is not None:
        current_prompt = (current.request_metadata.get("payload") or {}).get("prompt")
        if current_prompt == prompt:
            raise InstrumentalRefused("composition_unchanged")
    return approve_instrumental(
        db,
        owner_id,
        item_id,
        digest=digest,
        picture_duration_s=picture_duration_s,
        locked_cuts_s=locked_cuts_s,
        prompt=prompt,
        ctx=ctx,
        client=client,
    )


def edit_mix(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    changes: dict[str, Any],
) -> dict[str, Any]:
    """Mute, trim, slip, volume, fades and ducking. Zero model calls."""
    take = _require_ready(db, owner_id, item_id)
    facts = dict(take.request_metadata.get(_FIELD) or {})
    recipe = MixRecipe.from_dict(facts.get("recipe"))
    previous = recipe.as_dict()
    allowed = {
        "volume",
        "mute",
        "trim_start_s",
        "trim_end_s",
        "slip_s",
        "fade_in_s",
        "fade_out_s",
        "speech_duck_gain",
        "speech_windows",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise InstrumentalRefused("unsupported_edit")
    payload = recipe.as_dict()
    payload.update(changes)
    if "speech_windows" in changes:
        payload["speech_windows"] = [tuple(window) for window in changes["speech_windows"]]
    updated = MixRecipe.from_dict(payload)
    if updated.locked_cuts_s != list(facts.get("locked_cuts_s") or []):
        raise InstrumentalRefused("locked_cuts_moved")
    history = list(facts.get("history") or [])
    history.append({"kind": "edit", "recipe": previous, "take_id": str(take.id)})
    facts["recipe"] = updated.as_dict()
    facts["history"] = history
    take.request_metadata = {**take.request_metadata, _FIELD: facts}
    db.commit()
    return read_instrumental(db, owner_id, item_id, take.id)


def replace_take(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, take_id: uuid.UUID
) -> dict[str, Any]:
    """Swap to a retained take. Locked cuts stay. Zero model calls."""
    owned_item(db, owner_id, item_id)
    chosen = db.get(GeneratedMediaOperation, take_id)
    if (
        chosen is None
        or chosen.user_id != owner_id
        or chosen.plan_item_id != item_id
        or chosen.capability != "music"
        or chosen.state != "ready"
        or not chosen.original_path
    ):
        raise InstrumentalRefused("take_unavailable")
    current = _active_take(db, owner_id, item_id)
    locked = list((chosen.request_metadata.get(_FIELD) or {}).get("locked_cuts_s") or [])
    if current is not None:
        current_facts = dict(current.request_metadata.get(_FIELD) or {})
        locked = list(current_facts.get("locked_cuts_s") or locked)
        history = list(current_facts.get("history") or [])
        history.append(
            {
                "kind": "replace",
                "from_take_id": str(current.id),
                "to_take_id": str(chosen.id),
                "recipe": current_facts.get("recipe"),
            }
        )
        current_facts["active"] = False
        current_facts["history"] = history
        current.request_metadata = {**current.request_metadata, _FIELD: current_facts}
        recipe = current_facts.get("recipe")
    else:
        recipe = (chosen.request_metadata.get(_FIELD) or {}).get("recipe")
    chosen_facts = dict(chosen.request_metadata.get(_FIELD) or {})
    chosen_facts["active"] = True
    chosen_facts["locked_cuts_s"] = locked
    if recipe:
        recipe = {**recipe, "locked_cuts_s": locked}
        chosen_facts["recipe"] = recipe
    chosen_facts["history"] = list(
        (current.request_metadata.get(_FIELD) or {}).get("history") or []
        if current is not None
        else chosen_facts.get("history") or []
    )
    chosen.request_metadata = {**chosen.request_metadata, _FIELD: chosen_facts}
    db.commit()
    return read_instrumental(db, owner_id, item_id, chosen.id)


def undo_change(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any]:
    """Restore the previous recipe or take from retained metadata. Zero model calls."""
    take = _active_take(db, owner_id, item_id)
    if take is None:
        raise InstrumentalRefused("not_found")
    facts = dict(take.request_metadata.get(_FIELD) or {})
    history = list(facts.get("history") or [])
    if not history:
        raise InstrumentalRefused("nothing_to_undo")
    last = history.pop()
    if last["kind"] == "edit":
        facts["recipe"] = last["recipe"]
        facts["history"] = history
        take.request_metadata = {**take.request_metadata, _FIELD: facts}
        db.commit()
        return read_instrumental(db, owner_id, item_id, take.id)
    if last["kind"] == "replace":
        facts["active"] = False
        facts["history"] = history
        take.request_metadata = {**take.request_metadata, _FIELD: facts}
        earlier = db.get(GeneratedMediaOperation, uuid.UUID(last["from_take_id"]))
        if earlier is None:
            raise InstrumentalRefused("take_unavailable")
        earlier_facts = dict(earlier.request_metadata.get(_FIELD) or {})
        earlier_facts["active"] = True
        earlier_facts["recipe"] = last.get("recipe") or earlier_facts.get("recipe")
        earlier_facts["history"] = history
        earlier.request_metadata = {**earlier.request_metadata, _FIELD: earlier_facts}
        db.commit()
        return read_instrumental(db, owner_id, item_id, earlier.id)
    raise InstrumentalRefused("nothing_to_undo")


def mix_current(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    voice_path: str | Path,
    crowd_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    """Mix the active retained instrumental under the original tracks.

    If generation failed or no take is ready, the original voice and crowd are mixed alone.
    """
    owned_item(db, owner_id, item_id)
    take = _active_take(db, owner_id, item_id)
    facts = (take.request_metadata.get(_FIELD) or {}) if take is not None else {}
    recipe = MixRecipe(
        picture_duration_s=_picture_duration(take) if take else 36.0,
        locked_cuts_s=list(facts.get("locked_cuts_s") or []),
    )
    instrumental_file = None
    measured = None
    tmp = tempfile.TemporaryDirectory(prefix="instrumental-mix-")
    try:
        if take is not None and take.state == "ready" and take.original_path:
            recipe = MixRecipe.from_dict(facts.get("recipe"))
            recipe.locked_cuts_s = list(facts.get("locked_cuts_s") or recipe.locked_cuts_s)
            recipe.picture_duration_s = float(
                facts.get("picture_duration_s") or recipe.picture_duration_s
            )
            instrumental_file = Path(tmp.name) / "instrumental.mp3"
            storage.download_generation_to_file(
                take.original_path,
                str(instrumental_file),
                generation=str(take.output_generation),
            )
            measured_payload = facts.get("measured")
            if measured_payload:
                from app.pipeline.instrumental_audio import MeasuredInstrumental

                measured = MeasuredInstrumental(
                    duration_s=measured_payload["duration_s"],
                    sample_rate=measured_payload["sample_rate"],
                    channels=measured_payload["channels"],
                    tempo_bpm=measured_payload.get("tempo_bpm"),
                    beat_times_s=tuple(measured_payload.get("beat_times_s") or []),
                    peak=measured_payload.get("peak") or 0.0,
                )
        result = mix_instrumental_under_original(
            voice_path=voice_path,
            crowd_path=crowd_path,
            instrumental_path=instrumental_file,
            recipe=recipe,
            output_path=output_path,
            measured=measured,
        )
    finally:
        tmp.cleanup()
    return {
        "output_path": result.output_path,
        "duration_s": result.duration_s,
        "sample_rate": result.sample_rate,
        "peak": result.peak,
        "recipe": result.recipe,
        "measured": result.measured,
        "original_preserved": result.original_preserved,
        "locked_cuts_s": list(recipe.locked_cuts_s),
        "stems": None,
    }


def read_instrumental(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, take_id: uuid.UUID | None = None
) -> dict[str, Any]:
    owned_item(db, owner_id, item_id)
    take = (
        db.get(GeneratedMediaOperation, take_id)
        if take_id is not None
        else _active_take(db, owner_id, item_id)
    )
    if take is None or take.user_id != owner_id or take.plan_item_id != item_id:
        raise InstrumentalRefused("not_found")
    facts = take.request_metadata.get(_FIELD) or {}
    estimate = take.estimate_usd
    price_known = estimate is not None and estimate > 0
    return {
        "take_id": str(take.id),
        "state": take.state,
        "failure_code": take.failure_code,
        "failure_reason": (
            budget_reason(take.request_metadata.get("ledger_refusal"))
            if take.failure_code == "budget_unavailable"
            else None
        ),
        "estimate_usd": str(estimate) if price_known else None,
        "price_known": price_known,
        "price_version": take.price_version,
        "original_path": take.original_path,
        "original_sha256": take.original_sha256,
        "duration_s": take.duration_s,
        "measured": facts.get("measured"),
        "recipe": facts.get("recipe"),
        "locked_cuts_s": facts.get("locked_cuts_s") or [],
        "picture_duration_s": facts.get("picture_duration_s"),
        "prompt_version": facts.get("prompt_version"),
        "payload": take.request_metadata.get("payload"),
        "stems": None,
        "model_calls": 0 if take.state == "ready" else None,
    }


def _activate_take(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, take_id: uuid.UUID
) -> None:
    """One active take. Earlier owned audio stays so replace and undo need no model call."""
    for take in _takes(db, owner_id, item_id):
        facts = dict(take.request_metadata.get(_FIELD) or {})
        wanted = take.id == take_id
        if bool(facts.get("active")) == wanted:
            continue
        facts["active"] = wanted
        take.request_metadata = {**take.request_metadata, _FIELD: facts}
    db.commit()


def _takes(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[GeneratedMediaOperation]:
    return list(
        db.scalars(
            select(GeneratedMediaOperation)
            .where(
                GeneratedMediaOperation.user_id == owner_id,
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.capability == "music",
            )
            .order_by(GeneratedMediaOperation.created_at)
        )
    )


def _active_take(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID
) -> GeneratedMediaOperation | None:
    takes = _takes(db, owner_id, item_id)
    for take in reversed(takes):
        if (take.request_metadata.get(_FIELD) or {}).get("active"):
            return take
    return takes[-1] if takes else None


def _require_ready(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> GeneratedMediaOperation:
    take = _active_take(db, owner_id, item_id)
    if take is None or take.state != "ready":
        raise InstrumentalRefused("take_unavailable")
    return take


def _picture_duration(take: GeneratedMediaOperation | None) -> float:
    if take is None:
        return 36.0
    facts = take.request_metadata.get(_FIELD) or {}
    return float(facts.get("picture_duration_s") or take.duration_s or 36.0)
