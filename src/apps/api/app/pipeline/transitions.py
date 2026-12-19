"""FFmpeg xfade transition joining for template-mode slot assembly.

Builds a filter_complex chain that applies crossfade/fade/wipe transitions
between pre-rendered slot video files. Outputs video-only (-an) because
template audio is mixed separately via _mix_template_audio().

CRITICAL: Never use shell=True. Always pass args as a list.
"""

import re
import subprocess

import structlog

from app.pipeline.canvas import Canvas

log = structlog.get_logger()

# Transition type → FFmpeg xfade `transition` parameter.
# Public because single_pass._build_xfade_chain consumes it from a sibling
# module. Renamed from _XFADE_MAP in the M3 review pass — the leading
# underscore was misleading once the cross-module consumer landed.
XFADE_MAP: dict[str, str] = {
    "crossfade": "fade",
    "fade_black": "fadeblack",
    "wipe_left": "wipeleft",
    "wipe_right": "wiperight",
    "fade_white": "fadewhite",
}
# Backcompat alias for any downstream consumer that imported the
# underscore name. Safe to delete after one release.
_XFADE_MAP = XFADE_MAP

# Gemini vocabulary → internal transition type.
# Gemini uses video-editor-friendly names; this maps them to _XFADE_MAP keys
# or special values handled by the pipeline (e.g. "curtain-close" → interstitial).
#
# match-cut and speed-ramp render with NO xfade filter at the boundary itself
# — they're semantic transitions, not animated ones. match-cut is a hard cut on
# visual continuity (action match, eye-line match), so the on-screen result is
# identical to "hard-cut"; the distinction lives in the recipe metadata for
# downstream tooling and editorial QA. speed-ramp's mechanic is on the
# *destination slot* (its `speed_factor` is > 1) — the cut between clips is a
# hard cut. Keeping these separate enum values lets the agent and the rubric
# reason about editorial intent without an animated effect.
_GEMINI_TO_INTERNAL: dict[str, str] = {
    "hard-cut": "none",
    "match-cut": "none",  # identical to hard-cut visually; distinction is editorial
    "whip-pan": "wipe_left",
    "zoom-in": "crossfade",
    "dissolve": "crossfade",
    "crossfade": "crossfade",
    "dip-to-black": "fade_black",
    "flash": "fade_white",
    "curtain-close": "none",  # handled as interstitial, not xfade
    "speed-ramp": "none",  # mechanic lives on dest slot's speed_factor, not the cut
    "none": "none",
}

DEFAULT_TRANSITION_DURATION_S = 0.3


def translate_transition(gemini_type: str) -> str:
    """Translate a Gemini transition_in value to an internal transition type.

    Returns a key that exists in _XFADE_MAP or "none".
    """
    return _GEMINI_TO_INTERNAL.get(gemini_type, "none")


# Hard cuts and the semantic cuts that already render as a hard cut. Anything else
# is a plugin transition (including light-leak, which translates to "none" and would
# otherwise slip through). A recorded creator ask keeps the recipe value.
_HARD_CUT_TOKENS = frozenset(
    {
        "",
        "none",
        "cut",
        "hard-cut",
        "hard_cut",
        "match-cut",
        "match_cut",
        "speed-ramp",
        "speed_ramp",
        "curtain-close",
        "curtain_close",
    }
)


# Whole-word transition names. Plurals count ("dissolves"); a longer word does
# not ("swipe" is not "wipe").
_TRANSITION_ASK = re.compile(
    r"\b(?:"
    r"cross[\s-]?fades?|dissolves?|whip[\s-]?pans?|wipes?|flash(?:es)?|"
    r"fade to black|dip to black|light[\s-]?leaks?|zoom[\s-]?ins?"
    r")\b"
)
_HARD_CUT_ASK = re.compile(r"\bhard[\s-]?cuts?\b")
_NEGATION = re.compile(r"\b(?:no|not|never|without|avoid|skip|don't|do not|dont)\b")
_BURST_ASK = re.compile(r"\b(?:build in bursts|fast bursts)\b")
_BURST_CLEAR = re.compile(r"\b(?:no|not|without|don't|do not)\b.{0,24}\bbursts?\b")


def _negated_before(blob: str, start: int) -> bool:
    window = blob[max(0, start - 32) : start]
    return _NEGATION.search(window) is not None


def creator_asked_transition(text: str | None) -> bool:
    """True when the creator named a transition other than a hard cut.

    A negated mention ("no dissolves", "don't use whip-pan", "without
    crossfade") is not an ask. The planner pins this before approval. The
    template renderer reads the pin.
    """
    return transition_ask_in_turn(text) is True


def transition_ask_in_turn(text: str | None) -> bool | None:
    """``True`` for a positive ask, ``False`` for a clear, ``None`` if unmentioned."""
    blob = (text or "").casefold()
    if not blob:
        return None
    verdict: bool | None = None
    for match in _TRANSITION_ASK.finditer(blob):
        verdict = False if _negated_before(blob, match.start()) else True
    if verdict is None and _HARD_CUT_ASK.search(blob):
        return False
    return verdict


def burst_ask_in_turn(text: str | None) -> bool | None:
    """``True`` for a burst ask, ``False`` for a withdrawal, ``None`` if unmentioned."""
    blob = (text or "").casefold()
    if not blob:
        return None
    if _BURST_CLEAR.search(blob):
        return False
    if _BURST_ASK.search(blob):
        return True
    return None


def glossary_pins_from_turns(turns: list[str]) -> tuple[bool | None, bool | None]:
    """Latest transition ask and burst ask across creator turns, in order.

    A later turn overrides an earlier one. A turn that mentions neither leaves
    the previous verdict in place.
    """
    asked: bool | None = None
    burst: bool | None = None
    for turn in turns:
        transition = transition_ask_in_turn(turn)
        if transition is not None:
            asked = transition
        burst_turn = burst_ask_in_turn(turn)
        if burst_turn is not None:
            burst = burst_turn
    return asked, burst


def creator_turn_text(event: object) -> str | None:
    """Creator text from a thread event, including tagged ``_content``."""
    role = getattr(event, "role", None)
    payload = getattr(event, "payload", None)
    content = getattr(event, "content", None)
    if role is None and isinstance(event, tuple) and len(event) >= 2:
        role, payload = event[0], event[1]
        if len(event) >= 4:
            content = event[3]
    if role != "user":
        return None
    if isinstance(payload, dict):
        for key in ("_content", "content", "text", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value
    if isinstance(content, str) and content.strip():
        return content
    return None


def stamp_template_job_pins(
    candidates: dict,
    *,
    strategy: dict | None = None,
    inherited: dict | None = None,
) -> dict:
    """Put the creator's transition ask on the job ``template_orchestrate`` renders.

    Template jobs are created with clips and inputs. The pin is copied from the
    approved strategy, a rerolled job, or creator text already on the job.
    """
    stamped = dict(candidates)
    source = inherited if isinstance(inherited, dict) else {}
    prior_strategy = source.get("creator_strategy")
    incoming = strategy if isinstance(strategy, dict) else None
    if incoming is None and isinstance(prior_strategy, dict):
        incoming = prior_strategy
    texts: list[str] = []
    inputs = stamped.get("inputs")
    if isinstance(inputs, dict):
        texts.extend(value for value in inputs.values() if isinstance(value, str))
    request = stamped.get("creator_request") or source.get("creator_request")
    if isinstance(request, str) and request.strip():
        texts.append(request)
    asked, burst = glossary_pins_from_turns(texts)
    if incoming and incoming.get("transition_creator_asked") is True and asked is not False:
        asked = True
    if source.get("transition_creator_asked") is True and asked is not False:
        asked = True
    if incoming and incoming.get("pacing_curve") == "clustered_burst" and burst is not False:
        burst = True
    if asked is True:
        stamped["transition_creator_asked"] = True
    if burst is True:
        stamped["pacing_curve"] = "clustered_burst"
    if incoming:
        pinned_strategy = dict(incoming)
        if asked is True:
            pinned_strategy["transition_creator_asked"] = True
        if burst is True:
            pinned_strategy["pacing_curve"] = "clustered_burst"
        stamped["creator_strategy"] = pinned_strategy
    return stamped


def coerce_recipe_transition(raw: str, *, creator_asked: bool = False) -> str:
    """Hard-cut a recipe transition the creator did not ask for.

    Logs ``transition_coerced_to_hard_cut`` when a non-hard-cut is replaced.
    """
    token = (raw or "").strip()
    folded = token.lower().replace("_", "-")
    if creator_asked or folded in _HARD_CUT_TOKENS or token.lower() in _HARD_CUT_TOKENS:
        return token or "none"
    log.info("transition_coerced_to_hard_cut", transition=token)
    return "hard-cut"


class TransitionError(Exception):
    pass


def join_with_transitions(
    slot_paths: list[str],
    transitions: list[str],
    slot_durations: list[float],
    output_path: str,
    transition_duration_s: float | None = None,
    transition_durations_s: list[float | None] | None = None,
    canvas: Canvas | None = None,
) -> None:
    """Join slot video files with xfade transitions. Video-only output (-an).

    Only handles real visual transitions. "none" must be filtered out by the
    caller — chaining many xfade=fade:duration=0.001 filters caused FFmpeg
    to drop frames and truncate long outputs to ~3-4s (verified against the
    17-slot Dimples Passport recipe). The orchestrator now groups runs of
    "none" transitions via the concat demuxer and only invokes this function
    for visual boundaries.

    Args:
        slot_paths: Paths to rendered slot .mp4 files.
        transitions: Transition type per boundary (len = len(slot_paths) - 1).
                     Must be one of: "crossfade", "fade_black", "wipe_left", "wipe_right".
                     "none" is rejected.
        slot_durations: Visual output duration per slot in seconds (post speed-ramp).
        output_path: Where to write the joined output.
        canvas: Output dimensions. Omit to preserve the legacy portrait default.

    Raises:
        TransitionError: If FFmpeg fails.
        ValueError: If inputs are invalid or any transition is "none".
    """
    if len(slot_paths) < 2:
        raise ValueError("Need at least 2 slots for transitions")
    if len(transitions) != len(slot_paths) - 1:
        raise ValueError(f"Expected {len(slot_paths) - 1} transitions, got {len(transitions)}")
    if len(slot_durations) != len(slot_paths):
        raise ValueError(f"Expected {len(slot_paths)} durations, got {len(slot_durations)}")
    if transition_durations_s is not None and len(transition_durations_s) != len(transitions):
        raise ValueError(
            f"Expected {len(transitions)} transition durations, got {len(transition_durations_s)}"
        )
    if any(t == "none" for t in transitions):
        raise ValueError(
            "join_with_transitions does not handle 'none' — caller must "
            "group consecutive same-clip slots with concat and only pass "
            "visual transitions here. See _join_or_concat for the grouping."
        )

    # Record the picked transition sequence so the admin debug view can
    # show "which xfade ran at each slot boundary?" without parsing logs.
    # No-op when no job context is bound.
    from app.services.pipeline_trace import record_pipeline_event  # noqa: PLC0415

    record_pipeline_event(
        stage="transition",
        event="xfade_chain_picked",
        data={
            "slot_count": len(slot_paths),
            "transitions": list(transitions),
            "slot_durations_s": [round(d, 3) for d in slot_durations],
        },
    )

    cmd = ["ffmpeg"]
    for path in slot_paths:
        cmd.extend(["-i", path])

    filter_complex = _build_xfade_filter(
        transitions,
        slot_durations,
        transition_duration_s,
        transition_durations_s,
    )

    # The xfade chain's final output label is [v{N-1}] where N = len(slot_paths).
    # Stamp bt709 onto that frame via setparams: combining two inputs in a
    # filtergraph resets the output's color metadata to unspecified, so the
    # encoder-side -color_* flags only reliably write the matrix. setparams
    # forces full VUI (primaries + transfer + matrix) so a no-overlay job that
    # ships this output directly is correctly tagged, not just matrix-tagged.
    xfade_out = f"[v{len(slot_paths) - 1}]"
    filter_complex += (
        f";{xfade_out}setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709[vout]"
    )
    final_label = "[vout]"

    # Route through the shared _encoding_args so this xfade-blend generation
    # gets the same quality budget as every other final-class encode: capped CRF
    # at settings.output_video_bitrate (16M), bt709 color tags, and closed-GOP.
    # Previously these were hardcoded with NO maxrate ceiling and NO color tags,
    # so on dark gradients this generation could starve and the SDR output went
    # untagged. include_audio=False keeps the -an video-only contract (template
    # audio is mixed separately downstream).
    from app.pipeline.reframe import _encoding_args  # noqa: PLC0415

    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            final_label,
            "-an",  # video-only — template audio mixed separately
            *_encoding_args(
                output_path,
                preset="fast",
                include_audio=False,
                canvas=canvas,
            ),
        ]
    )

    log.info(
        "transition_join_start",
        slots=len(slot_paths),
        active_transitions=[t for t in transitions if t != "none"],
    )

    result = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace")[:500]
        raise TransitionError(f"xfade join failed (rc={result.returncode}): {stderr}")

    log.info("transition_join_done", output=output_path)


def _build_xfade_filter(
    transitions: list[str],
    slot_durations: list[float],
    transition_duration_s: float | None = None,
    transition_durations_s: list[float | None] | None = None,
) -> str:
    """Build the filter_complex string for chained xfade transitions.

    Caller guarantees every transition is a real visual effect (no "none"),
    so every boundary uses a proper duration. xfade offset for boundary i:
      offset_i = (sum of slot durations 0..i+1) - (sum of transition durations 0..i) - trans_dur_i

    ``transition_duration_s`` overrides the default 0.3s base (the recipe-level
    "fit to time" / faster-transitions knob); it is still clamped to 30% of the
    shorter adjacent slot so a too-large value can never eat the footage.
    """
    parts: list[str] = []
    cumulative_dur = slot_durations[0]
    cumulative_trans = 0.0

    for i, trans_type in enumerate(transitions):
        requested_dur = (
            transition_durations_s[i]
            if transition_durations_s is not None and transition_durations_s[i] is not None
            else transition_duration_s
        )
        base_dur = requested_dur if requested_dur else DEFAULT_TRANSITION_DURATION_S
        # Clamp transition duration to 30% of the shorter adjacent slot.
        max_dur = min(slot_durations[i], slot_durations[i + 1]) * 0.3
        trans_dur = min(base_dur, max_dur)

        offset = max(0.0, cumulative_dur - cumulative_trans - trans_dur)

        in_label = "[0:v]" if i == 0 else f"[v{i}]"
        next_input = f"[{i + 1}:v]"
        out_label = f"[v{i + 1}]"

        xfade_type = _XFADE_MAP.get(trans_type, "fade")
        parts.append(
            f"{in_label}{next_input}xfade=transition={xfade_type}"
            f":duration={trans_dur:.3f}:offset={offset:.3f}{out_label}"
        )

        cumulative_dur += slot_durations[i + 1]
        cumulative_trans += trans_dur

    return ";".join(parts)
