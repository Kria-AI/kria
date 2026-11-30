"""KRI-1660: the intro-look question's previews, drawn on the creator's iPhone.

Each look's tile is that look's own placed rows (`intro_look_fit`), compiled for the phone the
way the render draws them (`intro_styles.preview_layers`, the editor's "Try intro styles" tiles
use the same), over a frame early in her speaker take on Talking, else early in her first clip.
"Just the title" shows today's plain title from the route's own builder. The wire shape is the
text design picker's (`text_design_ask`): ``choice_question`` version 2 with a ``preview`` on
every option, for a build that draws them. Previews are all or nothing, and past
``MAX_PREVIEWS_BYTES`` the question goes out as text-only cards.

The known gap: there is no face band before the render, so the tiles sit on the typical speaker
(Talking) or on no face (the other routes), and her real footage can move the look to another
zone at render, or keep the plain title.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from typing import Any

import structlog

log = structlog.get_logger()


def unfitted_look_note(plan: Mapping[str, Any], variant: Mapping[str, Any]) -> str | None:
    """The finished render's line when the look she picked fit no spot on her real face and the
    worker kept today's title: the job carries her stamp (``source: creator``) and the title's
    placement receipt has no ``intro_scene``. ``None`` otherwise, or when no title was drawn."""
    from app.kria.reply_language import say  # noqa: PLC0415
    from app.pipeline.intro_scene_pick import (  # noqa: PLC0415
        INTRO_LOOK_FIT_FIELD,
        pinned_intro_scene,
    )

    ask = pinned_intro_scene(plan)
    # Talking's placement receipt, else the one the other routes write (`draw_creator_look`).
    receipt = variant.get("opening_title_placement") or variant.get(INTRO_LOOK_FIT_FIELD)
    if ask is None or ask.get("source") != "creator" or not isinstance(receipt, Mapping):
        return None
    if receipt.get("intro_scene"):
        return None
    return say(
        en="Your intro look didn't fit this take, so I kept a plain title.",
        tr="Seçtiğin giriş görünümü bu çekime sığmadı, bu yüzden başlığı sade bıraktım.",
    )


def _speaker_frame(
    media_snapshot: Mapping[str, Any] | None, time_s: float, family: str
) -> dict | None:
    """On Talking her speaker take (the first clip whose understanding has her talking to
    camera), else her first clip, at the second the still shows: the title opens the video."""
    from app.kria.text_design_ask import _frame  # noqa: PLC0415
    from app.services.choice_questions import _row_duration_s  # noqa: PLC0415
    from app.services.clip_understanding import clip_record  # noqa: PLC0415

    speakers = (media_snapshot or {}).get("clip_assignments") if family == "talking" else None
    for row in speakers or []:
        if not isinstance(row, Mapping) or not row.get("media_id"):
            continue
        if str(row.get("kind") or "video") == "image":
            continue
        record = clip_record(row.get("analysis"), kind="video")
        if record.speech.to_camera or record.people.speaks_to_camera:
            duration = _row_duration_s(row)
            at_s = min(time_s, duration / 2) if duration else time_s
            return {"media_id": str(row["media_id"]), "media_kind": "video", "at_s": round(at_s, 3)}
    frame = _frame(media_snapshot)
    if frame is None or frame["media_kind"] == "image":
        return frame
    return {**frame, "at_s": round(time_s, 3)}


def _plain_rows(offer: Any, strategy: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Today's plain title for her words: on Talking the editor's plain-title builder, placed on
    the same typical speaker as the looks; elsewhere the route's own title row through the
    route's own style pass under the draft's text policy, as the render styles it with nothing
    measured on her footage."""
    from app.pipeline import intro_styles as styles  # noqa: PLC0415
    from app.pipeline.intro_look_fit import ask_evidence  # noqa: PLC0415
    from app.pipeline.phone_title_look import _HOLD_S  # noqa: PLC0415
    from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD  # noqa: PLC0415

    if offer.family != "talking":
        return [_route_plain_row(offer, strategy)]
    title = styles.Title(
        rows=(),
        words=offer.title,
        start_s=0.0,
        end_s=float(_HOLD_S),
        language=offer.language,
        is_intro_stack=False,
        intro_key=None,
    )
    return styles.plain_title_rows(
        title,
        route=offer.family,
        variant={},
        assembly={PHONE_TEXT_STYLE_FIELD: offer.policy or {}},
        evidence=ask_evidence(offer.family),
        canvas=offer.canvas,
        timeline_duration_s=float(_HOLD_S),
    )


def _route_plain_row(offer: Any, strategy: Mapping[str, Any]) -> dict[str, Any]:
    from app.pipeline import guided_story  # noqa: PLC0415
    from app.pipeline.intro_look_fit import _TIMELINE_S  # noqa: PLC0415
    from app.pipeline.intro_styles import _guided_plain_title  # noqa: PLC0415
    from app.pipeline.phone_narrated_plan import narrated_title_element  # noqa: PLC0415
    from app.pipeline.phone_title_look import _HOLD_S  # noqa: PLC0415
    from app.services.length_policy import route_direction  # noqa: PLC0415
    from app.services.phone_text_styling import (  # noqa: PLC0415
        generation_style_rows,
        phone_text_policy_scope,
    )

    # Nothing sampled and no font model at ask time: the deterministic half of the render's pass.
    policy = {
        **(offer.policy or {}),
        "selection_calls": 2,
        "_environment_sampled": True,
        "_face_boxes": [],
        "_background_frames": [],
    }
    with phone_text_policy_scope(policy):
        if offer.family == "narrated":
            element = narrated_title_element(
                offer.title,
                end_s=float(_HOLD_S),
                timeline_duration_s=_TIMELINE_S,
                canvas=offer.canvas,
            )
            if element is None:
                raise ValueError("no plain title")
            row = element.model_dump(mode="json", exclude_none=True)
        else:
            # The lip-sync planner prints no clip labels; a fast montage's title sits beside them.
            px = (
                guided_story.TITLE_PX_FAST
                if offer.route == "lipsync_song"
                else guided_story.TITLE_PX_LABELLED
                if route_direction(strategy) == "fast_montage"
                else guided_story.TITLE_PX_STORY
            )
            plain = {
                **_guided_plain_title(offer.title, float(_HOLD_S), offer.canvas),
                "size_px": px,
            }
            [row] = generation_style_rows([plain], canvas=offer.canvas)
    if offer.language:
        row["text_language"] = offer.language
    return row


def _preview(
    rows: Sequence[Mapping[str, Any]], media_snapshot: Any, family: str, canvas: Any
) -> dict[str, Any]:
    from app.pipeline.intro_styles import preview_layers  # noqa: PLC0415

    if canvas.width > canvas.height:
        from app.pipeline.caption_legibility import readable_ink  # noqa: PLC0415
        from app.pipeline.phone_title_legibility import title_stroke_px  # noqa: PLC0415

        # The chooser has no sampled crop. Keep both light and dark footage legible;
        # the first-render legibility pass measures the actual opening frames.
        rows = [
            {
                **row,
                "stroke_color": readable_ink(str(row["color"])),
                "stroke_width": title_stroke_px(float(row["size_px"])),
            }
            for row in rows
        ]
    time_s, layers, fonts = preview_layers(rows, canvas=canvas)
    frame = _speaker_frame(media_snapshot, time_s, family)
    if frame is None:
        raise ValueError("no clip to draw over")
    return {
        **frame,
        "time_s": time_s,
        "text_layers": layers,
        "fonts": fonts,
        **({"output_orientation": "landscape"} if canvas.width > canvas.height else {}),
    }


def with_intro_previews(
    question: Mapping[str, Any],
    *,
    strategy: Mapping[str, Any],
    media_snapshot: Mapping[str, Any] | None,
    capability: Any,
    brief: Any = None,
) -> dict[str, Any]:
    """``question`` as version 2 with a preview on every option, "Just the title" included.
    ``strategy``, ``capability`` and ``brief`` are what the question was asked from, so the looks
    are the ones the collector offered. Anything that cannot be previewed leaves the text-only
    question, which every build answers the same way."""
    from app.kria.text_design_ask import MAX_PREVIEWS_BYTES, PREVIEW_VERSION  # noqa: PLC0415
    from app.pipeline.intro_look_fit import PLAIN  # noqa: PLC0415
    from app.services.choice_questions import intro_look_offer  # noqa: PLC0415
    from app.services.client_protocol import (  # noqa: PLC0415
        INTRO_STYLES_PROTOCOL,
        LANDSCAPE_INTRO_PREVIEW_PROTOCOL,
    )

    plain = dict(question)
    protocol = getattr(capability, "client_protocol", None)
    if protocol is None or protocol < INTRO_STYLES_PROTOCOL:  # the first build with these fonts
        return plain
    try:
        offer = intro_look_offer(strategy, media_snapshot, capability, brief)
        if offer is None:
            return plain
        if offer.canvas.width > offer.canvas.height and protocol < LANDSCAPE_INTRO_PREVIEW_PROTOCOL:
            return plain
        rows = {look.key: look.rows for look in offer.looks}
        upgraded = copy.deepcopy(plain)
        for option in upgraded.get("options") or []:
            key = str(option["key"])
            option["preview"] = _preview(
                _plain_rows(offer, strategy) if key == PLAIN else rows[key],
                media_snapshot,
                offer.family,
                offer.canvas,
            )
    except Exception:  # noqa: BLE001
        log.exception("kria_intro_look_preview_failed")
        return plain
    size = len(json.dumps(upgraded["options"], separators=(",", ":")).encode("utf-8"))
    if size > MAX_PREVIEWS_BYTES:
        log.warning("kria_intro_look_preview_too_large", bytes=size)
        return plain
    upgraded["version"] = PREVIEW_VERSION
    return upgraded
