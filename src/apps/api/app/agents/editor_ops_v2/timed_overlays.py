"""Where each photo plays, from chat: full screen between the videos, or a card on top of one.

``set_photo_placement {placement, media_ids?}`` moves the named photos (every photo that is not
already there when ``media_ids`` is left out) in either direction. A photo goes on top by turning
its still cut into a timed card over a video window; it comes back by restoring that cut. A card
the plan drew with no cut behind it has nothing to restore, so naming one for full screen is
refused instead of guessed at.
"""

from __future__ import annotations

from typing import Any

from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say

OP = "set_photo_placement"
PLACEMENTS = ("overlay", "full_screen")
MAX_PHOTOS = 100
# The name this lane shipped under (convert_sequential_photos_to_overlays, #2587). A proposal
# stored before the rename can still be applied, so the compile handler keeps answering to it.
LEGACY_OP = "convert_sequential_photos_to_overlays"


def _unavailable() -> str:
    return say(
        en="These photos cannot be safely moved in this edit.",
        tr="Bu düzenlemede fotoğraflar güvenle taşınamıyor.",
    )


def _coerce(_name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    offered = snapshot.get("timed_overlay_repair") if isinstance(snapshot, dict) else None
    photos = offered.get("photos") if isinstance(offered, dict) else None
    if not isinstance(photos, list):
        state.reject(op=OP, reason="capability_unavailable", detail=_unavailable())
        return None
    placement = payload.get("placement")
    placement = "full_screen" if placement == "sequence" else placement
    named = payload.get("media_ids")
    if placement not in PLACEMENTS or (
        named is not None
        and (
            not isinstance(named, list)
            or not 1 <= len(named) <= MAX_PHOTOS
            or any(not isinstance(value, str) or not value for value in named)
            or len(set(named)) != len(named)
        )
    ):
        state.invalid_value()
        return None
    now = {
        row["media_id"]: row.get("placement")
        for row in photos
        if isinstance(row, dict) and isinstance(row.get("media_id"), str)
    }
    if named is not None and any(media_id not in now for media_id in named):
        state.reject(
            op=OP,
            reason="stale_target",
            detail=say(
                en="One of those photos is not in this edit any more.",
                tr="Bu fotoğraflardan biri artık bu düzenlemede yok.",
            ),
        )
        return None
    want = "overlay" if placement == "overlay" else "full_screen"
    wanted = list(named) if named is not None else list(now)
    stuck = [media_id for media_id in wanted if now[media_id] == "fixed_overlay"]
    moving = [media_id for media_id in wanted if now[media_id] not in (want, "fixed_overlay")]
    stuck_note = say(
        en=(
            "A photo the plan placed on top of a video has no full-screen cut to bring back "
            "here, so it stays on top."
        ),
        tr=(
            "Planın bir videonun üzerine koyduğu fotoğrafın burada geri getirilecek tam ekran "
            "bir kesiti yok; üstte kalıyor."
        ),
    )
    if want == "full_screen" and stuck and (named is not None or not moving):
        state.reject(op=OP, reason="capability_unavailable", detail=stuck_note)
        return None
    if not moving:
        state.reject(
            op=OP,
            reason="capability_unavailable",
            detail=say(en="Those photos are already there.", tr="Bu fotoğraflar zaten orada."),
        )
        return None
    if want == "full_screen" and stuck:
        state.reply_notes.append(stuck_note)
    return {"placement": want, "media_ids": moving}


SPECS = [
    OpSpec(
        name=OP,
        required=frozenset({"placement"}),
        fields=frozenset({"media_ids"}),
        family=frozenset({"timed_overlay"}),
        coerce=_coerce,
    )
]


def _op_set_placement(state: Any, op: dict) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        convert_sequential_photos_to_timed_cards,
        move_timed_cards_to_full_screen,
        timed_overlay_photos,
    )

    # The parser always names the photos; an op stored without them means every photo that can move.
    named = op.get("media_ids")
    media_ids = set(named) if named is not None else None
    # The card lane as the bundle's earlier ops left it, so two ops in one bundle compose.
    cards = (
        state.phone_timed_cards
        if state.phone_timed_cards is not None
        else [c for c in state.variant.get("phone_timed_cards") or [] if isinstance(c, dict)]
    )
    if op["placement"] == "overlay":
        state.slots, state.phone_timed_cards = convert_sequential_photos_to_timed_cards(
            state.job, state.variant, state.slots, media_ids, cards
        )
        state.summary = "Put the photos on top of the video"
    else:
        if media_ids is None:
            media_ids = {
                row["media_id"]
                for row in timed_overlay_photos(
                    state.job, {**state.variant, "phone_timed_cards": cards}, state.slots
                )
                if row["placement"] == "overlay"
            }
        state.slots, state.phone_timed_cards = move_timed_cards_to_full_screen(
            state.job, state.variant, state.slots, cards, media_ids
        )
        state.summary = "Put the photos full screen"
    state.changed.update({"timeline", "phone_timed_cards"})


def _op_legacy_convert(state: Any, _op: dict) -> None:
    _op_set_placement(state, {"placement": "overlay"})


def register_handlers() -> None:
    from app.services import kria_editor_ops

    kria_editor_ops.register_handler(OP, _op_set_placement)
    kria_editor_ops.register_handler(LEGACY_OP, _op_legacy_convert)
