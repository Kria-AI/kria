"""Versioned video-editing craft rules.

Sibling of the Phase 1 glossary. Fail closed in CI (``validate_craft_rules``
raises). Fail open at runtime: a missing or invalid file logs
``craft_rules_load_failed`` and injects nothing. Validators then report
``skipped: registry_unavailable``. A registry problem never fails a render.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import structlog

from app.pipeline.glossary import FORMATS, GLOSSARY_VERSION, resolve_glossary_format

log = structlog.get_logger()

CRAFT_RULES_PATH = Path(__file__).resolve().parents[2] / "assets" / "glossary" / "craft_rules.json"
CRAFT_BLOCKS_ROOT = Path(__file__).resolve().parents[1] / "agents" / "craft_blocks"

SCHEMA_VERSION = 1
EXPECTED_VERSION = "craft-2026-12-24-v1"
EXPECTED_GLOSSARY_COMPAT = "glossary-2026-12-18-p1"
STATUSES = ("core", "avoid_default", "opt_in")
STAGES = ("cut_pacing", "transition", "audio_sfx", "title_caption", "review")
CAPABILITIES = frozenset({"live", "partial", "guidance"})
REVIEW_STEPS = frozenset({"cut_join", "solo_audio", "legibility", "payoff"})
GROUPS = frozenset({"pacing_rhythm", "cut_join", "motion_focus_layout", "sound"})
RULE_COUNT = 18
PROSE_MAX = 140
BLOCK_HARD_MAX = 900
RULE_IDS = tuple(f"craft_{index:02d}_" for index in range(1, RULE_COUNT + 1))

_UNAVAILABLE_LOGGED = False


def craft_rules_hash() -> str:
    """sha256 of the craft registry, CRLF normalized to LF, first 12 hex."""
    if not CRAFT_RULES_PATH.is_file():
        return "0" * 12
    raw = CRAFT_RULES_PATH.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()[:12]


def validate_craft_rules(data: Any) -> None:
    """Raise ValueError when ``data`` is not the craft-2026-12-24-v1 registry."""
    if not isinstance(data, dict):
        raise ValueError("craft rules root must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
    if data.get("version") != EXPECTED_VERSION:
        raise ValueError(f"version must be {EXPECTED_VERSION}")
    if data.get("glossary_compat") != EXPECTED_GLOSSARY_COMPAT:
        raise ValueError("glossary_compat must match the Phase 1 glossary version")
    if (
        data.get("glossary_compat") != GLOSSARY_VERSION
        and GLOSSARY_VERSION != "glossary-unavailable"
    ):
        raise ValueError("glossary_compat must equal the loaded glossary version")
    if data.get("stages") != list(STAGES):
        raise ValueError("stages must be the five craft stages")
    if data.get("formats") != list(FORMATS):
        raise ValueError("formats must be the five product formats")
    references = data.get("references")
    if not isinstance(references, dict) or not references:
        raise ValueError("references must be a non-empty object")
    rules = data.get("rules")
    if not isinstance(rules, list) or len(rules) != RULE_COUNT:
        raise ValueError("craft rules must contain exactly 18 rules")
    seen_ids: set[str] = set()
    seen_skill: set[int] = set()
    for rule in rules:
        _validate_rule(rule)
        rule_id = rule["id"]
        skill_rule = rule["skill_rule"]
        if rule_id in seen_ids:
            raise ValueError(f"duplicate rule id {rule_id}")
        if skill_rule in seen_skill:
            raise ValueError(f"duplicate skill_rule {skill_rule}")
        seen_ids.add(rule_id)
        seen_skill.add(skill_rule)
    if seen_skill != set(range(1, RULE_COUNT + 1)):
        raise ValueError("skill_rule must be unique 1-18")
    prefixes = tuple(sorted(rule["id"][:9] for rule in rules))
    expected = tuple(f"craft_{index:02d}_" for index in range(1, RULE_COUNT + 1))
    if prefixes != expected:
        raise ValueError("rule ids must be keyed craft_01_ … craft_18_")


def _validate_rule(rule: Any) -> None:
    if not isinstance(rule, dict):
        raise ValueError("rule must be an object")
    rule_id = rule.get("id")
    skill_rule = rule.get("skill_rule")
    if not isinstance(skill_rule, int) or not 1 <= skill_rule <= RULE_COUNT:
        raise ValueError(f"{rule_id} skill_rule")
    if not isinstance(rule_id, str) or not rule_id.startswith(f"craft_{skill_rule:02d}_"):
        raise ValueError(f"rule id {rule_id!r} must match skill_rule {skill_rule}")
    if rule.get("group") not in GROUPS:
        raise ValueError(f"{rule_id} group")
    if rule.get("status") not in STATUSES:
        raise ValueError(f"{rule_id} status")
    formats = rule.get("formats")
    if not isinstance(formats, list) or not formats or any(fmt not in FORMATS for fmt in formats):
        raise ValueError(f"{rule_id} formats")
    stages = rule.get("stages")
    if not isinstance(stages, list) or not stages or any(stage not in STAGES for stage in stages):
        raise ValueError(f"{rule_id} stages")
    if rule.get("capability") not in CAPABILITIES:
        raise ValueError(f"{rule_id} capability")
    primitive = rule.get("primitive")
    if primitive is not None and (not isinstance(primitive, str) or not primitive.strip()):
        raise ValueError(f"{rule_id} primitive")
    for field in ("do", "breaks", "skip"):
        text = rule.get(field)
        if not isinstance(text, str) or not text.strip() or len(text) > PROSE_MAX:
            raise ValueError(f"{rule_id} {field}")
    taste = rule.get("taste_override")
    if taste is not None and (not isinstance(taste, str) or not taste.strip()):
        raise ValueError(f"{rule_id} taste_override")
    if rule.get("review_step") not in REVIEW_STEPS:
        raise ValueError(f"{rule_id} review_step")


def _load_checked() -> dict | None:
    global _UNAVAILABLE_LOGGED
    try:
        data = json.loads(CRAFT_RULES_PATH.read_text(encoding="utf-8"))
        validate_craft_rules(data)
    except Exception as exc:  # noqa: BLE001 — fail open at runtime
        log.warning("craft_rules_load_failed", error=str(exc))
        _UNAVAILABLE_LOGGED = True
        return None
    return data


@lru_cache(maxsize=1)
def loaded_craft_rules() -> dict | None:
    return _load_checked()


def craft_rules_available() -> bool:
    return loaded_craft_rules() is not None


def reset_craft_rules_cache() -> None:
    """Drop the loader cache. Tests use this after swapping the registry path."""
    loaded_craft_rules.cache_clear()
    load_craft_block.cache_clear()


def _version() -> str:
    data = loaded_craft_rules()
    if not data:
        return "craft-unavailable"
    return str(data["version"])


CRAFT_RULES_VERSION = _version()


def craft_mode() -> str:
    try:
        from app.config import settings  # noqa: PLC0415

        mode = str(getattr(settings, "craft_rules_mode", "shadow") or "shadow")
    except Exception:  # noqa: BLE001 — settings must never fail a render
        return "shadow"
    return mode if mode in {"off", "shadow", "enforce"} else "shadow"


def craft_prompt_blocks_enabled() -> bool:
    try:
        from app.config import settings  # noqa: PLC0415

        return bool(getattr(settings, "craft_prompt_blocks_enabled", True))
    except Exception:  # noqa: BLE001
        return True


def craft_active() -> bool:
    return craft_mode() != "off"


def craft_prompts_active() -> bool:
    """May craft rules change any prompt? Only in enforce: shadow observes, so it must send
    the same prompts as off."""
    return craft_mode() == "enforce" and craft_prompt_blocks_enabled()


def craft_blocks_active() -> bool:
    return craft_prompts_active() and craft_rules_available()


def craft_stamp() -> dict[str, Any]:
    return {
        "version": CRAFT_RULES_VERSION if craft_rules_available() else _version(),
        "hash": craft_rules_hash(),
        "mode": craft_mode(),
    }


def craft_format_for_context(
    snapshot: dict | None = None,
    manifest: Any = None,
    *,
    edit_format: str | None = None,
    chosen_format: str | None = None,
    song_sync: str | None = None,
    surface: str | None = None,
) -> str:
    snap = snapshot or {}
    strategy = snap.get("strategy") if isinstance(snap.get("strategy"), dict) else {}

    def _attr(obj: Any, name: str) -> Any:
        if obj is None:
            return None
        if isinstance(obj, dict):
            return obj.get(name)
        return getattr(obj, name, None)

    resolved_edit = edit_format or snap.get("edit_format") or _attr(manifest, "edit_format")
    resolved_chosen = chosen_format or _attr(manifest, "chosen_format") or snap.get("chosen_format")
    resolved_song = (
        song_sync
        or _attr(manifest, "song_sync")
        or snap.get("song_sync")
        or strategy.get("song_sync")
    )
    resolved_surface = surface or snap.get("surface")
    return resolve_glossary_format(
        edit_format=resolved_edit if isinstance(resolved_edit, str) else None,
        chosen_format=resolved_chosen if isinstance(resolved_chosen, str) else None,
        song_sync=resolved_song if isinstance(resolved_song, str) else None,
        surface=resolved_surface if isinstance(resolved_surface, str) else None,
    )


def compiled_block_path(stage: str, fmt: str) -> Path:
    return CRAFT_BLOCKS_ROOT / stage / f"{fmt}.md"


def compiled_block_paths() -> dict[tuple[str, str], Path]:
    paths: dict[tuple[str, str], Path] = {}
    data = loaded_craft_rules()
    if data is None:
        try:
            data = json.loads(CRAFT_RULES_PATH.read_text(encoding="utf-8"))
            validate_craft_rules(data)
        except Exception:  # noqa: BLE001
            return paths
    for stage in STAGES:
        for fmt in FORMATS:
            if _rules_for(data, stage, fmt):
                paths[(stage, fmt)] = compiled_block_path(stage, fmt)
    return paths


def _rules_for(data: dict, stage: str, fmt: str) -> list[dict]:
    rules = [rule for rule in data["rules"] if stage in rule["stages"] and fmt in rule["formats"]]
    rules.sort(key=lambda rule: rule["skill_rule"])
    return rules


def _unavailable_notes(stage: str, rules: list[dict]) -> list[str]:
    notes: list[str] = []
    primitives = {rule.get("primitive") for rule in rules}
    if stage in {"audio_sfx", "review"} and "blunt_silence_cutoff" in primitives:
        notes.append("reverb tail")
    if stage in {"audio_sfx", "review"} and any(rule["skill_rule"] == 15 for rule in rules):
        notes.append("music drop to foley")
    return notes


def render_craft_block(stage: str, fmt: str, data: dict | None = None) -> str:
    """Deterministic stage/format block. Raises if the body exceeds 900 chars."""
    if stage not in STAGES:
        raise ValueError(f"unknown craft stage {stage}")
    if fmt not in FORMATS:
        raise ValueError(f"unknown craft format {fmt}")
    registry = data if data is not None else loaded_craft_rules()
    if registry is None:
        raw = json.loads(CRAFT_RULES_PATH.read_text(encoding="utf-8"))
        validate_craft_rules(raw)
        registry = raw
    else:
        validate_craft_rules(registry)
    rules = _rules_for(registry, stage, fmt)
    if not rules:
        raise ValueError(f"no craft rules for {stage}/{fmt}")
    version = registry["version"]
    lines = [
        f"KRIA EDITING CRAFT · {stage} · {fmt} · {version}",
        "Creator's explicit request always wins.",
    ]
    gated = [rule for rule in rules if rule["status"] in {"avoid_default", "opt_in"}]
    core = [rule for rule in rules if rule["status"] == "core"]
    if stage == "review":
        by_step: dict[str, list[dict]] = {
            step: [] for step in ("cut_join", "solo_audio", "legibility", "payoff")
        }
        for rule in rules:
            by_step[rule["review_step"]].append(rule)
        for step, step_rules in by_step.items():
            if not step_rules:
                continue
            lines.append(step.replace("_", " ").upper())
            for rule in step_rules:
                lines.append(f"- {rule['skill_rule']}: {rule['do']}")
    else:
        if gated:
            lines.append("NEVER BY DEFAULT")
            lines.extend(_rule_line(rule) for rule in gated)
        if core:
            lines.append("DO")
            lines.extend(_rule_line(rule) for rule in core)
    notes = _unavailable_notes(stage, rules)
    if notes:
        lines.append("NOT AVAILABLE YET (don't promise): " + ", ".join(notes) + ".")
    body = "\n".join(lines) + "\n"
    if len(body) > BLOCK_HARD_MAX:
        raise ValueError(f"{stage}/{fmt} block is {len(body)} chars (hard max {BLOCK_HARD_MAX})")
    return body


def _rule_line(rule: dict) -> str:
    return f"- DO: {rule['do']} BREAKS IF: {rule['breaks']} SKIP WHEN: {rule['skip']}"


@lru_cache(maxsize=64)
def load_craft_block(stage: str, fmt: str) -> str:
    """Load a compiled craft block. Missing files inject nothing at runtime."""
    path = compiled_block_path(stage, fmt)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("craft_rules_load_failed", error=str(exc), stage=stage, format=fmt)
        return ""
    body = text.strip()
    if not body or len(text) > BLOCK_HARD_MAX:
        log.warning("craft_rules_load_failed", error="invalid craft block", stage=stage, format=fmt)
        return ""
    return body


_DIRECTOR_TRANSITION_NEW = (
    "Most boundaries should stay cuts. Suggest a transition only when the creator "
    "asked for one or the moment clearly needs it; never suggest flash or speed ramps unasked."
)
_DIRECTOR_TRANSITION_OLD = (
    "Most boundaries should stay cuts. Suggest crossfade for emotional continuity,\n"
    "  dip_to_black for a chapter/end beat, and flash for a sharp reveal."
)
_SFX_RULE3_NEW = (
    "clicks on UI taps and badge moments, pops on appearing elements, comedic "
    "stings ONLY where the words or trusted visual description clearly establish "
    "a funny moment AND such an effect exists in the catalog. Prefer sounds that "
    "belong to the visible action; no synthetic whooshes or risers unless the "
    "creator asked."
)
_SFX_RULE3_OLD = (
    "clicks on UI taps and badge moments, whooshes on motion or transitions, "
    "risers into reveals, pops on appearing elements, comedic stings ONLY where "
    "the words or trusted visual description clearly establish a funny moment "
    "AND such an effect exists in the catalog."
)


def restore_base_prompt(prompt: str, *, kind: str) -> str:
    """Unless craft prompts are on, put the glossary-base director/sfx wording back."""
    if craft_prompts_active():
        return prompt
    if kind == "edit_director":
        return prompt.replace(_DIRECTOR_TRANSITION_NEW, _DIRECTOR_TRANSITION_OLD)
    if kind == "sfx_placement":
        return prompt.replace(_SFX_RULE3_NEW, _SFX_RULE3_OLD)
    return prompt


def craft_prompt_suffix(stages: list[str] | tuple[str, ...], fmt: str) -> str:
    """Blocks for the given stages, or empty when craft prompts are off."""
    if not craft_blocks_active():
        return ""
    # No log line here: prompts are rendered by CLI tools and subprocess workers whose
    # stdout is parsed. Receipts carry the version, hash and mode (`craft_stamp`).
    return "\n\n".join(block for stage in stages if (block := load_craft_block(stage, fmt)))
