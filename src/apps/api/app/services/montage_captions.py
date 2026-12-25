"""Source speech is independent of the picture cut, soundtrack and text layers."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from app.schemas.clip_understanding import SpeechSegment
from app.services.clip_understanding import clip_record
from app.services.editor_clip_order import canonical_clip_order
from app.services.phone_voiceover_timeline import _bindings, source_pool_paths


def source_assignments(job: Any, assignments: list[dict]) -> dict[str, dict]:
    """Join owned analyses to originals. Older assignments only have the proxy path."""
    by_path = {}
    for row in assignments:
        if isinstance(row, dict) and row.get("gcs_path") and row.get("kind", "video") == "video":
            path = row["gcs_path"]
            by_path[path] = row if path not in by_path else None
    result = {}
    for binding in _bindings(job.assembly_plan or {}):
        row = by_path.get(binding.proxy_path)
        if not row or row.get("media_id") not in (None, binding.media_id):
            continue
        if str(row.get("storage_generation") or binding.generation) != binding.generation:
            continue
        result[binding.media_id] = row
    return result


def source_sentences(job: Any, assignments: list[dict]) -> dict[str, list[SpeechSegment]]:
    result = {}
    for media_id, row in source_assignments(job, assignments).items():
        segments = clip_record(row.get("analysis")).speech.segments
        valid = [s for s in segments if s.text.strip() and 0 <= s.start_s < s.end_s]
        if valid:
            result[media_id] = sorted(valid, key=lambda s: s.start_s)
    return result


def caption_choices(
    job: Any, variant: dict, slots: list[dict], assignments: list[dict]
) -> dict[str, dict]:
    """One opaque ID per complete sentence per occurrence, on the current output clock."""
    from app.routes.generative_jobs import variant_render_baseline
    from app.services.authored_text_fit import _segments
    from app.services.phone_editor_sources import phone_editor_source_revision

    sources = source_sentences(job, assignments)
    if not sources:
        return {}
    assembly = job.assembly_plan or {}
    bindings = _bindings(assembly)
    by_path = {b.proxy_path: b for b in bindings}
    if variant.get("resolved_archetype") == "guided_story":
        revision = phone_editor_source_revision(job, variant) or {}
        catalog = revision.get("sources") or []
    else:
        catalog = [
            {"gcs_path": path}
            for path in source_pool_paths(assembly, getattr(job, "all_candidates", None))
        ]
    live = [slots[i] for i in canonical_clip_order(slots)]
    if any(s.get("split_section_id") or not s.get("duration_s") for s in live):
        return {}
    # A draft can still carry pre-reorder output_start_s. Lay it out in playback order.
    windows = _segments(live)
    if len(windows) != len(live):
        return {}
    choices = {}
    generation = variant_render_baseline(variant)
    for position, (slot, window) in enumerate(zip(live, windows, strict=True), 1):
        start, end = window["output_start_s"], window["output_end_s"]
        index = slot.get("clip_index")
        if type(index) is not int or not 0 <= index < len(catalog):
            continue
        source = catalog[index]
        binding = by_path.get(source.get("gcs_path"))
        if not binding or any(
            row.get("media_id") not in (None, binding.media_id) for row in (source, slot)
        ):
            continue
        if source.get("generation") is not None and str(source["generation"]) != binding.generation:
            continue
        if (
            slot.get("media_kind") == "image"
            or slot.get("freeze_frame_s") is not None
            or slot.get("freeze_hold_s")
            or not slot.get("slot_id")
        ):
            continue
        rate = float(slot.get("playback_rate") or 1)
        offset = float(slot.get("in_s") or 0)
        if rate <= 0 or not all(map(math.isfinite, (rate, offset, start, end))):
            continue
        for line in sources.get(binding.media_id, []):
            left = start + (line.start_s - offset) / rate
            right = start + (line.end_s - offset) / rate
            if left < start or right > end or right - left < 0.1 or len(line.text) > 500:
                continue
            if slot.get("source_end_s") is not None and line.end_s > slot["source_end_s"]:
                continue
            identity = [
                generation,
                position,
                slot["slot_id"],
                binding.media_id,
                binding.generation,
                offset,
                rate,
                start,
                end,
                line.start_s,
                line.end_s,
                line.text,
            ]
            key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
            choices[key] = {
                "position": position,
                "media_id": binding.media_id,
                "text": line.text,
                "start_s": round(left, 6),
                "end_s": round(right, 6),
            }
    return choices


def sentence_id(media_id: str, start: float, end: float, text: str) -> str:
    identity = [media_id, round(float(start), 1), round(float(end), 1), text]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]


def sentence_evidence(context: list[dict]) -> list[dict]:
    """Give each timed sentence a source-specific handle without changing stored evidence."""
    from copy import deepcopy

    result = deepcopy(context)
    for row in result:
        evidence = row.get("analysis_only_not_copy") or {}
        if not isinstance(evidence, dict) or row.get("kind") != "video":
            continue
        speech = evidence.get("speech") or {}
        for line in speech.get("segments") or ():
            if row.get("media_id") and all(k in line for k in ("s", "e", "text")):
                line["sentence_id"] = sentence_id(
                    row["media_id"], line["s"], line["e"], line["text"]
                )
    return result


def selected_sentence(media_id: str, analysis: object, ids: list[str]) -> SpeechSegment | None:
    """Rebind to the immutable clip analysis. Never take model text or timestamps."""
    if not ids:
        return None
    matches = [
        s
        for s in clip_record(analysis if isinstance(analysis, dict) else None).speech.segments
        if sentence_id(media_id, s.start_s, s.end_s, s.text) in ids
        and s.text.strip()
        and len(s.text) <= 500
        and s.end_s - s.start_s >= 0.1
    ]
    return matches[0] if len(matches) == 1 else None


def on_camera_windows(
    strategy: Mapping[str, Any], rows: Sequence[dict]
) -> dict[str, tuple[float, float]]:
    """A chosen sentence owns a single real-time picture and sound window."""
    ids = strategy.get("on_camera_captions")
    if not ids or strategy.get("voice_mode") != "per_clip":
        return {}
    sources = (strategy.get("montage_audio") or {}).get("source_media_ids") or []
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        media_id = row.get("media_id")
        if (
            media_id not in sources
            or row.get("kind", "video") != "video"
            or row.get("has_audio") is False
        ):
            continue
        line = selected_sentence(media_id, row.get("analysis"), ids)
        duration = row.get("duration_s")
        if not line or not isinstance(duration, (int, float)) or line.end_s > duration:
            continue
        start = max(0, line.start_s - 0.12)
        # Two frames of tail accommodate quantization without opening the next sentence.
        end = min(duration, line.end_s + 2 / 30)
        result[media_id] = (round(start, 3), round(end, 3))
    return result


def caption_element(key: str, text: str, start: float, end: float) -> dict:
    from app.kria.spoken_text_ask import SPOKEN_TEXT_ELEMENT_PREFIX

    row_id = f"{SPOKEN_TEXT_ELEMENT_PREFIX}{key}"
    return {
        "id": row_id,
        "text": text,
        "start_s": start,
        "end_s": end,
        "role": "generative_sequence",
        "position": "custom",
        "x_frac": 0.5,
        "y_frac": 0.76,
        "font_family": "Inter Regular",
        "size_px": 52,
        "color": "#FFFFFF",
        "alignment": "center",
        "wrap_lines": True,
        "effect": "static",
    }
