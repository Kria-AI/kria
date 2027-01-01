"""Versioned visual-design glossary.

Fail closed in CI (``validate_glossary`` raises). Fail open at runtime: a missing
or invalid file logs ``glossary_load_failed`` and leaves agents without a
glossary skill. Planners keep the Phase 1 defaults compiled into code. A
glossary problem never fails a render.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger()

GLOSSARY_PATH = Path(__file__).resolve().parents[2] / "assets" / "glossary" / "glossary.json"

SCHEMA_VERSION = 1
EXPECTED_VERSION = "glossary-2026-12-18-p1"
STATUSES = ("avoid", "core", "trend")
FORMATS = ("montage", "lipsync", "voiceover", "talk_to_camera", "slider")
CATEGORIES = frozenset(
    {
        "pacing_rhythm",
        "motion_loops",
        "transitions",
        "type_hooks",
        "color_texture",
        "framing_sound",
        "avoid",
    }
)
CAPABILITIES = frozenset({"live", "planned"})
TERM_IDS = (
    "hourglass_pacing",
    "clustered_burst",
    "phrase_synced_cut",
    "conceptual_pacing",
    "boil_over_smooth",
    "anticipation_snap_settle",
    "a_b_a_alternating_loop",
    "seam_mask",
    "stillness_to_motion_loop",
    "in_camera_foreground_wipe",
    "diegetic_split_wipe",
    "directional_motion_continuity",
    "location_bridge_whip_pan",
    "word_by_word_hard_cut_title",
    "scene_tracked_occluded_title",
    "single_emphasis_move",
    "drop_aligned_scenic_hook",
    "restrained_world_single_accent",
    "analog_film_texture_halation",
    "scale_via_negative_space",
    "foreground_depth_layer",
    "natural_riser",
    "diegetic_open_room_tone_fade",
    "texture_sync",
    "uncut_single_take",
    "default_drop_shadow_serif",
    "plugin_transitions_synthetic_whooshes",
    "bass_locked_shake_flash_glitch",
    "passive_set_dressing",
    "tone_breaking_interlude",
    "decorated_talking_head",
)
SKILL_BY_FORMAT = {
    "montage": "design-glossary-montage",
    "lipsync": "design-glossary-lipsync",
    "voiceover": "design-glossary-voiceover",
    "talk_to_camera": "design-glossary-talk-to-camera",
    "slider": "design-glossary-slider",
}
SKILL_FORMAT = {name: fmt for fmt, name in SKILL_BY_FORMAT.items()}
FORMAT_LABEL = {
    "montage": "Montage",
    "lipsync": "Lip-sync",
    "voiceover": "Voiceover",
    "talk_to_camera": "Talk to camera",
    "slider": "Slider",
}
BODY_TARGET = 2500
BODY_HARD_MAX = 3000
_NARRATED = frozenset({"narrated", "narrated_planned", "narrated_ready"})
_TALK = frozenset({"subtitled", "talking_head"})
_SLIDE_SURFACE = "slide_post"


def glossary_hash() -> str:
    """sha256 of the glossary file, CRLF normalized to LF, first 12 hex."""
    if not GLOSSARY_PATH.is_file():
        return "0" * 12
    raw = GLOSSARY_PATH.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()[:12]


def validate_glossary(data: Any) -> None:
    """Raise ValueError when ``data`` is not the Phase 1 glossary. CI calls this."""
    if not isinstance(data, dict):
        raise ValueError("glossary root must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
    if data.get("version") != EXPECTED_VERSION:
        raise ValueError(f"version must be {EXPECTED_VERSION}")
    if data.get("precedence") != list(STATUSES):
        raise ValueError("precedence must be avoid, core, trend")
    if data.get("formats") != list(FORMATS):
        raise ValueError("formats must be the five product formats")
    references = data.get("references")
    if not isinstance(references, dict) or not references:
        raise ValueError("references must be a non-empty object")
    for key, url in references.items():
        if not isinstance(key, str) or not isinstance(url, str) or not url.startswith("http"):
            raise ValueError(f"bad reference {key!r}")
    terms = data.get("terms")
    if not isinstance(terms, list):
        raise ValueError("terms must be a list")
    ids = [term.get("id") if isinstance(term, dict) else None for term in terms]
    if tuple(ids) != tuple(sorted(TERM_IDS)) and set(ids) != set(TERM_IDS):
        missing = [term_id for term_id in TERM_IDS if term_id not in ids]
        extra = [term_id for term_id in ids if term_id not in TERM_IDS]
        raise ValueError(f"term ids mismatch missing={missing} extra={extra}")
    if len(ids) != len(set(ids)) or len(ids) != 31:
        raise ValueError("glossary must contain exactly 31 unique terms")
    for term in terms:
        _validate_term(term, references)


def _validate_term(term: Any, references: dict) -> None:
    if not isinstance(term, dict):
        raise ValueError("term must be an object")
    term_id = term.get("id")
    if not isinstance(term_id, str) or term_id not in TERM_IDS:
        raise ValueError(f"unknown term id {term_id!r}")
    if term.get("category") not in CATEGORIES:
        raise ValueError(f"{term_id} category")
    if term.get("status") not in STATUSES:
        raise ValueError(f"{term_id} status")
    if term.get("status") == "avoid" and term.get("category") != "avoid":
        raise ValueError(f"{term_id} avoid terms use category avoid")
    formats = term.get("formats")
    if not isinstance(formats, list) or not formats or any(fmt not in FORMATS for fmt in formats):
        raise ValueError(f"{term_id} formats")
    if term.get("capability") not in CAPABILITIES:
        raise ValueError(f"{term_id} capability")
    rule = term.get("agent_rule")
    if not isinstance(rule, str) or not rule.strip() or len(rule) > 240:
        raise ValueError(f"{term_id} agent_rule")
    if not isinstance(term.get("params"), dict):
        raise ValueError(f"{term_id} params")
    sources = term.get("sources")
    if not isinstance(sources, list) or any(src not in references for src in sources):
        raise ValueError(f"{term_id} sources")
    trend = term.get("trend_sources")
    if not isinstance(trend, list) or any(not isinstance(url, str) for url in trend):
        raise ValueError(f"{term_id} trend_sources")
    if not isinstance(term.get("name"), str) or not term["name"].strip():
        raise ValueError(f"{term_id} name")


def _load_checked() -> dict | None:
    try:
        data = json.loads(GLOSSARY_PATH.read_text(encoding="utf-8"))
        validate_glossary(data)
    except Exception as exc:  # noqa: BLE001 — fail open at runtime
        log.warning("glossary_load_failed", error=str(exc))
        return None
    return data


@lru_cache(maxsize=1)
def loaded_glossary() -> dict | None:
    return _load_checked()


def glossary_available() -> bool:
    return loaded_glossary() is not None


def _version() -> str:
    data = loaded_glossary()
    if not data:
        return "glossary-unavailable"
    return str(data["version"])


GLOSSARY_VERSION = _version()


def glossary_stamp(pacing_curve: str | None = None) -> dict[str, Any]:
    return {
        "version": GLOSSARY_VERSION,
        "hash": glossary_hash(),
        "pacing_curve": pacing_curve,
    }


def term_params(term_id: str) -> dict[str, Any]:
    data = loaded_glossary()
    if not data:
        return {}
    for term in data["terms"]:
        if term["id"] == term_id:
            params = term.get("params")
            return dict(params) if isinstance(params, dict) else {}
    return {}


def resolve_glossary_format(
    *,
    edit_format: str | None = None,
    chosen_format: str | None = None,
    song_sync: str | None = None,
    surface: str | None = None,
) -> str:
    """Section 2 mapping. Lip-sync wins, then edit_format, else Montage.

    Editor snapshots do not carry ``edit_format``. Slides are ``surface ==
    "slide_post"``. A Kria runtime snapshot uses ``edit_format``.
    """
    if chosen_format == "lipsync" or song_sync == "lipsync":
        return "lipsync"
    if edit_format in _NARRATED:
        return "voiceover"
    if edit_format in _TALK:
        return "talk_to_camera"
    if edit_format == "slides" or surface == _SLIDE_SURFACE:
        return "slider"
    return "montage"


def _attr(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def skill_for_context(
    snapshot: dict | None = None,
    manifest: Any = None,
) -> str:
    snap = snapshot or {}
    strategy = snap.get("strategy") if isinstance(snap.get("strategy"), dict) else {}
    song_sync = _attr(manifest, "song_sync") or snap.get("song_sync") or strategy.get("song_sync")
    chosen = _attr(manifest, "chosen_format") or snap.get("chosen_format")
    edit_format = snap.get("edit_format") or _attr(manifest, "edit_format")
    fmt = resolve_glossary_format(
        edit_format=edit_format if isinstance(edit_format, str) else None,
        chosen_format=chosen if isinstance(chosen, str) else None,
        song_sync=song_sync if isinstance(song_sync, str) else None,
        surface=snap.get("surface") if isinstance(snap.get("surface"), str) else None,
    )
    return SKILL_BY_FORMAT[fmt]


def render_skill(fmt: str, data: dict | None = None) -> str:
    """Deterministic SKILL.md for one product format. Raises if the body is too long."""
    if fmt not in SKILL_BY_FORMAT:
        raise ValueError(f"unknown glossary format {fmt}")
    glossary = data if data is not None else loaded_glossary()
    if glossary is None:
        raise ValueError("glossary is unavailable")
    validate_glossary(glossary)
    name = SKILL_BY_FORMAT[fmt]
    version = glossary["version"]
    digest = glossary_hash()
    terms = [term for term in glossary["terms"] if fmt in term["formats"]]
    terms.sort(key=lambda term: (STATUSES.index(term["status"]), term["id"]))
    avoid = [term for term in terms if term["status"] == "avoid" and term["capability"] == "live"]
    core = [term for term in terms if term["status"] == "core" and term["capability"] == "live"]
    trend = [term for term in terms if term["status"] == "trend" and term["capability"] == "live"]
    planned = [term["name"] for term in terms if term["capability"] == "planned"]
    planned.sort()
    lines = [
        f"KRIA DESIGN GLOSSARY ({FORMAT_LABEL[fmt].lower()}) · {version}",
        "Creator's explicit request always wins. Otherwise:",
        "NEVER BY DEFAULT",
    ]
    lines.extend(f"- {term['agent_rule']}" for term in avoid)
    lines.append("DO")
    lines.extend(f"- {term['agent_rule']}" for term in core)
    lines.extend(f"- {term['agent_rule']}" for term in trend)
    lines.append("NOT YET AVAILABLE (never promise these)")
    lines.append("- " + ", ".join(planned))
    body = "\n".join(lines) + "\n"
    if len(body) > BODY_HARD_MAX:
        raise ValueError(f"{name} body is {len(body)} chars (hard max {BODY_HARD_MAX})")
    front = (
        "---\n"
        f"name: {name}\n"
        f"description: Kria design glossary rules for {FORMAT_LABEL[fmt]} edits.\n"
        f"glossary_version: {version}\n"
        f"glossary_hash: {digest}\n"
        "---\n"
    )
    return front + body


def skill_body(source: str) -> str:
    """The body ``load_skill`` measures (after the closing frontmatter marker)."""
    _head, _mid, body = source.split("---\n", 2)
    return body


def compiled_skill_paths() -> dict[str, Path]:
    root = Path(__file__).resolve().parents[1] / "agents" / "skills"
    return {SKILL_BY_FORMAT[fmt]: root / SKILL_BY_FORMAT[fmt] / "SKILL.md" for fmt in FORMATS}
