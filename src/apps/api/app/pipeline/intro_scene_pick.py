"""KRI-1611: server-issued options and a seeded pick for a Talking edit's intro scene. No model.

`intro_scene` holds the closed `IntroScene` shape and its compiler to today's title rows. This
module picks one for a job and wires it in, flagged (``INTRO_SCENE_ENABLED`` +
``INTRO_SCENE_USER_IDS``, default off) and stamped at dispatch like `phone_title_look`'s
`TitleLookAsk`, so a re-render draws the same scene.

* Dispatch (`stamp_intro_scene`, next to `stamp_title_look`): admits the job, then pins a seed,
  an ordered list of footage-free candidates (accent split of HER words, font pair that can draw
  them, entrance) and per-candidate zone / ink orders. The job's earlier looks are excluded from
  the first picks. It reads the pinned phone text policy and title-look ask, never her prose, and
  needs no footage, Skia or trace event (dispatch holds the item lock).
* Worker (`fit_intro_scene`, called from `_phone_talking_title_rows`): the footage half. Each
  candidate x zone is compiled (`compile_intro_scene`, its typical-speaker preflight) and placed
  with the real `place_title_look`; the first whose REAL receipt is clean
  (`intro_scene.placement_is_clean`) wins. Nothing fits: today's title rows, byte-identical.
* The ink is the first of the pinned order that reads on the sampled take frames
  (`intro_ink_pass`, run where the title legibility pass has those frames).

Ways this could go wrong, and the guard for each (tests/pipeline/test_intro_scene_pick.py and
the `make verify-intro-scenes` picks section):

* P1: flag off, an unadmitted account, or a job without a stamp changes a row. Nothing is stamped
  and the worker reads the stamp only.
* P2: the scene overrides the creator. It yields to her typed " / " stack, a pinned title-look
  ask, any pinned text rule, a logo above the title, and a job without the informative-text stamp
  (protocol 55 approving build), so her edits and chat ops keep the tier above it.
* P3: a re-render picks differently. The candidate list is pinned; the worker never re-seeds.
* P4: the same look every video. Her last `RECENT_LIMIT` pinned looks are tried last.
* P5: a scene that does not fit this footage ships. Every candidate must compile AND get a clean
  real receipt, else the next one, else today's rows.
* P6: the split drops or reorders her words. Voices are one per word of her title, and the
  compiler re-checks it (`check_scene`).
* P7: the Turkish title lacks glyphs or caps wrong. `issue_menu` filters faces by coverage and
  the row carries ``text_language`` ("trendi" -> "TRENDİ").
* P8: more than one ink, or ink invisible on the footage. One ink per scene, chosen on the
  sampled frames; her own colour is never overwritten. With nothing measured (no frames, no
  reading) the first LIGHT ink of the pinned order stands, never a dark one.
* P9: the approval check refuses a stack of her title (`phone_title_look.stacked_title_matches`).
  The caps pairs draw her lowercase words in capitals, so the check compares without case
  (`_case_blind`, Turkish-safe). Guard: tests/tasks/test_intro_scene_worker.py (real worker).
* P10: her whole-title edit leaves old scene lines or repeats the new title per line. A rewrite
  that hits every line of a stack makes line 1 the one plain title and drops the rest
  (`phone_title_look.collapse_title_look`); one line edited stays one line.
* P11 (KRI-1848): a run too wide for the frame wraps on screen, so rows and wrapped lines mix
  into an uneven stack ("Kutsal Vadi: sokaklardan teraslara" drew four lines). A split is offered
  with a pair only when every run fits one line at that pair's size (`split_fits`); a pair with
  no such split is not offered, and a title with none keeps today's rows.
"""

from __future__ import annotations

import functools
import hashlib
import random
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

import structlog

from app.pipeline import intro_scene as scene_mod

log = structlog.get_logger(__name__)

INTRO_SCENE_ASK_FIELD = "intro_scene_ask"
# KRI-1660: on a route without Talking's `opening_title_placement`, the variant's record of how
# her chat-picked look was fitted (`draw_creator_look`); the finished render's note reads it.
INTRO_LOOK_FIT_FIELD = "intro_look_fit"
INTRO_SCENE_VERSION = 1
MAX_CANDIDATES = 6
MAX_ATTEMPTS = 9  # compiles + real placements per render, across candidates and zones
RECENT_LIMIT = 4
_MAX_ACCENT_WORDS = 3
_MIN_INK_CONTRAST = 4.5
_LIGHT_INK_LUMINANCE = 0.5  # the ink to trust when the take was not measured
INTRO_INKS_PARAM = "intro_inks"
# The title-look flag the legibility pass reads (`phone_title_legibility._creator_styled`): this
# line is in the colour she asked for.
COLOUR_ASKED_PARAM = "colour_asked"
# KRI-1612: the model arm. Dispatch stamps ``model_ask`` (its own kill switch, read once); the
# worker asks the agent once per generation and pins the answer as ``model_pick`` on the job.
MODEL_ASK_FIELD = "model_ask"
MODEL_PICK_FIELD = "model_pick"
MODEL_VERSION = 1
# Explicit text asks that put the creator above a generated look (`requested` roles and
# `preferences` roles of the pinned phone text policy).
_ASK_ROLES = ("all_text", "title")


def _rng(seed: str, *parts: object) -> random.Random:
    digest = hashlib.sha256("|".join([seed, *map(str, parts)]).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


# --- the footage-free pick ------------------------------------------------------------------


def accent_splits(title: str) -> list[tuple[str, ...]]:
    """Every way to set one run of 1-3 of HER words as the accent voice, the rest solid, that the
    compiler can read as 2-5 stacked lines. Voices are one per word, in her order."""
    words = scene_mod.title_words(title)
    count = len(words)
    found: list[tuple[str, ...]] = []
    for length in range(1, min(_MAX_ACCENT_WORDS, count - 1) + 1):
        for start in range(count - length + 1):
            voices = tuple(
                "accent" if start <= index < start + length else "solid" for index in range(count)
            )
            runs = scene_mod._runs(words, voices)
            if 2 <= len(runs) <= scene_mod._MAX_RUNS and all(
                scene_mod._run_reads_as_a_line(run.text) for run in runs
            ):
                found.append(voices)
    return found


def split_fits(title: str, voices: Sequence[str], font_pair: str) -> bool:
    """True when every run of ``voices`` is one line at ``font_pair``'s size: its width in the
    run's face (advance widths, cased as drawn) fits the title row. Kerning only narrows Latin
    text, so a run that fits here is not wrapped by the burn."""
    from app.agents._schemas.text_element import apply_text_case  # noqa: PLC0415
    from app.pipeline.canvas import PORTRAIT  # noqa: PLC0415
    from app.pipeline.phone_title_look import _MAX_WIDTH_FRAC  # noqa: PLC0415
    from app.pipeline.scene_design_rules import _advances, _word_em  # noqa: PLC0415

    # The title row's width on the portrait frame, the narrowest a title is drawn on.
    room = PORTRAIT.width * _MAX_WIDTH_FRAC
    pair = scene_mod.FONT_PAIRS[font_pair]
    for run in scene_mod._runs(scene_mod.title_words(title), tuple(voices)):
        face = pair.accent if run.voice == "accent" else pair.solid
        widths, space = _advances(face.family)
        words = apply_text_case(run.text, face.text_case, None).split()
        em = sum(_word_em(word, widths) for word in words) + space * (len(words) - 1)
        if em * face.size_px > room:
            return False
    return True


def pair_uses_font(font_pair: str, families: Collection[str]) -> bool:
    """True when either voice of ``font_pair`` is set in a family she excluded."""
    pair = scene_mod.FONT_PAIRS[font_pair]
    return bool(families) and any(
        face.family.casefold() in families for face in (pair.solid, pair.accent)
    )


def pick_candidates(
    title: str,
    *,
    seed: str,
    recent: Sequence[str] = (),
    excluded_fonts: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Up to ``MAX_CANDIDATES`` scenes for ``title`` in the order to try them. Footage-free: each
    names an accent split, a font pair that can draw the title, an entrance and a zone order. A
    pair she has used lately is tried last; with no other pair it is still offered. A pair set
    in a font she excluded (``excluded_fonts``, casefolded families) is never picked."""
    splits = accent_splits(title)
    menu = scene_mod.issue_menu(title)
    allowed = [pair for pair in menu.font_pairs if not pair_uses_font(pair, excluded_fonts)]
    fitting = {pair: [v for v in splits if split_fits(title, v, pair)] for pair in allowed}
    allowed = [pair for pair in allowed if fitting[pair]]
    if not splits or not allowed:
        return []
    rng = _rng(seed, "candidates", title)
    # KRI-1618: the moves draw from their own stream, so every other choice for a seed is the
    # one it was before they existed.
    moves = _rng(seed, "moves", title)
    pairs = allowed
    rng.shuffle(pairs)
    pairs.sort(key=lambda pair: pair in recent)  # stable: only moves recent looks back
    out: list[dict[str, Any]] = []
    for round_index in range(2):
        for pair in pairs:
            if len(out) >= MAX_CANDIDATES:
                break
            voices = fitting[pair][rng.randrange(len(fitting[pair]))]
            entrance = rng.choice(menu.entrances_for(pair))
            zones = list(menu.zones)
            rng.shuffle(zones)
            if rng.random() < 0.6 and "above_head" in zones:  # the references' usual spot
                zones.remove("above_head")
                zones.insert(0, "above_head")
            candidate = {
                "voices": list(voices),
                "font_pair": pair,
                "entrance": entrance,
                "zones": zones,
                **_moves(moves, title, voices, pair, menu),
            }
            if round_index == 0 or candidate not in out:
                out.append(candidate)
    return out


_LATE_ACCENT_SHARE = 0.4  # ref 1's look, not every look
_TUCK_SHARE = 0.5


def _moves(
    rng: random.Random,
    title: str,
    voices: Sequence[str],
    pair: str,
    menu: scene_mod.IntroMenu,
) -> dict[str, str]:
    """The stagger and stack for one candidate, only where they apply (`check_scene`); today's
    look adds no key."""
    wanted = {
        "stagger": "accent_after" if rng.random() < _LATE_ACCENT_SHARE else None,
        "stack": "script_over_serif" if rng.random() < _TUCK_SHARE else None,
    }
    out: dict[str, str] = {}
    for key, value in wanted.items():
        if value is None:
            continue
        trial = scene_mod.IntroScene(
            decision="compose",
            voices=tuple(voices),
            font_pair=pair,
            ink=menu.inks[0],
            zone=menu.zones[0],
            entrance=menu.entrances_for(pair)[0],
            sound="none",
            **{key: value},
        )
        if scene_mod.check_scene(trial, title, menu) is None:
            out[key] = value
    return out


def ink_order(seed: str) -> list[str]:
    inks = list(scene_mod.INKS)
    _rng(seed, "inks").shuffle(inks)
    return inks


# --- dispatch -------------------------------------------------------------------------------


# KRI-1633: the look asks that put her above a generated intro. They are her own words for THIS
# title (`policy["requested"]["title"]`, from `explicit_text_rule(creator_request)`). Saved
# preferences, `all_text` (it mixes the strategy writer's own font/colour knobs, KRI-1024) and a
# title position or font-list say nothing about whether she asked for a look.
TITLE_LOOK_ASK_KEYS = ("font_family", "color", "stroke_width", "shadow_enabled")


def has_text_ask(policy: Mapping[str, Any] | None) -> bool:
    """Did she ask for a look for THIS title (font, colour, stroke, shadow)? Only her own request
    for the title counts: never saved preferences, `all_text`, a position or her font lists."""
    return _title_ask(policy, TITLE_LOOK_ASK_KEYS)


def has_look_ask(policy: Mapping[str, Any] | None) -> bool:
    """KRI-1864 (Emir: "A"): `has_text_ask` without her colour. A look she picked outlives her
    colour ask for the title (it is drawn in her colour, `asked_title_color`); a font, outline or
    shadow ask still keeps the plain title."""
    return _title_ask(policy, tuple(key for key in TITLE_LOOK_ASK_KEYS if key != "color"))


def asked_title_color(policy: Mapping[str, Any] | None) -> str | None:
    """The colour she asked for THIS title (``requested.title.color``, a hex), else ``None``."""
    requested = policy.get("requested") if isinstance(policy, Mapping) else None
    rule = requested.get("title") if isinstance(requested, Mapping) else None
    color = rule.get("color") if isinstance(rule, Mapping) else None
    return color if isinstance(color, str) and color else None


def _title_ask(policy: Mapping[str, Any] | None, keys: Sequence[str]) -> bool:
    requested = policy.get("requested") if isinstance(policy, Mapping) else None
    rule = requested.get("title") if isinstance(requested, Mapping) else None
    return isinstance(rule, Mapping) and any(
        rule.get(key) not in (None, "", [], {}) for key in keys
    )


def title_logo_asked(strategy: Mapping[str, Any] | None) -> bool:
    """She asked for a logo above the opening title: a reaction beat anchored to it."""
    beats = strategy.get("reaction_beats") if isinstance(strategy, Mapping) else None
    return isinstance(beats, list) and any(
        isinstance(beat, dict) and beat.get("anchor") == "title" for beat in beats
    )


def intro_look_applies(
    *,
    route: str,
    user_id: object,
    title: object,
    policy: Mapping[str, Any] | None,
    strategy: Mapping[str, Any] | None,
    client_protocol: int | None,
    picked: bool = False,
    plain: bool = False,
) -> bool:
    """KRI-1660: may the creator's own intro look be drawn on this edit's opening title?
    ``route`` is the title family that draws it (`intro_look_fit.LookTarget.family`). The one
    gate the chat ask (with the draft's `asked_text_policy`) and the dispatch stamp (with the
    pinned policy) both read; each route's worker checks a subset (`_intro_scene_title_rows`,
    `draw_creator_look`), so a look she is asked for is a look the worker draws. ``title`` must
    be one plain line: a stack she typed keeps her own lines. Off Talking, a title entrance or a
    typed hold in the plan is the route's own look for the title, which hers would replace.

    ``picked`` (KRI-1864, Emir: "A"): the stamp asks for a look she picked in the chat. Her
    colour ask for the title does not take that look away (`has_look_ask`); the worker draws it
    in her colour. The chat ask and an automatic look keep the KRI-1660 rule: the ask's tiles are
    drawn in the look's own inks, and a look she never chose gives way to her colour.

    ``plain`` (KRI-1912): what she picked is "Just the title". It has one face, so every later
    style ask is written onto it (`intro_look_fit.pinned_plain_row`) and none takes it away."""
    from app.pipeline import informative_text  # noqa: PLC0415
    from app.pipeline.intro_look_fit import ROUTE_FAMILIES  # noqa: PLC0415
    from app.pipeline.phone_title_look import split_title_lines  # noqa: PLC0415

    plan = strategy if isinstance(strategy, Mapping) else {}
    return bool(
        route in ROUTE_FAMILIES.values()
        and (
            route == "talking"
            or (not plan.get("title_animation") and plan.get("opening_title_duration_s") is None)
        )
        and intro_look_open(user_id, client_protocol)
        and isinstance(title, str)
        and title.strip()
        and split_title_lines(title) is None
        and informative_text.shapes_enabled(policy)
        and (plain or not (has_look_ask(policy) if picked else has_text_ask(policy)))
        and not title_logo_asked(strategy)
    )


def intro_look_open(user_id: object, client_protocol: int | None) -> bool:
    """The switches of `intro_look_applies` alone: the account, the title look and the build. Read
    first so a closed feature never resolves a route or a title."""
    from app.config import settings  # noqa: PLC0415

    return bool(
        settings.intro_scene_for(user_id)
        and settings.title_look_enabled
        and client_protocol is not None
        and client_protocol >= settings.intro_look_ask_min_client_protocol
    )


def excluded_font_families(policy: Mapping[str, Any] | None) -> frozenset[str]:
    """Every font family she excluded (saved preferences or this request, `all_text` or
    `title`). They never block an intro; they only remove the font pairs that use them."""
    found: set[str] = set()
    if not isinstance(policy, Mapping):
        return frozenset()
    for source in (policy.get("requested"), policy.get("preferences")):
        if not isinstance(source, Mapping):
            continue
        for role in _ASK_ROLES:
            rule = source.get(role)
            if not isinstance(rule, Mapping):
                continue
            values = rule.get("excluded_fonts")  # font family names (phone_text_styling)
            if isinstance(values, str):
                values = [values]
            if isinstance(values, list | tuple | set):
                found.update(str(value).strip().casefold() for value in values if value)
    return frozenset(found)


def language_of(title: str, spoken: object = None) -> str | None:
    """``"tr"`` for a Turkish title (its own letters, else a Turkish spoken language), so a caps
    face sets İ and ı right; ``None`` otherwise."""
    if scene_mod._TURKISH_LETTERS & set(title):
        return "tr"
    return "tr" if str(spoken or "").lower().startswith("tr") else None


def recent_intro_looks(session: Any, user_id: Any) -> tuple[str, ...]:
    """The font pairs of the creator's last pinned scenes, newest first. Never raises."""
    try:
        from sqlalchemy import func, select  # noqa: PLC0415

        from app.models import Job  # noqa: PLC0415

        rows = session.execute(
            select(func.jsonb_extract_path_text(Job.assembly_plan, INTRO_SCENE_ASK_FIELD, "look"))
            .where(Job.user_id == user_id)
            .order_by(Job.created_at.desc())
            .limit(RECENT_LIMIT)
        ).scalars()
        return tuple(look for look in rows if look)
    except Exception as exc:  # noqa: BLE001 - no history only means no exclusion
        log.warning("intro_scene.recent_failed", error=str(exc)[:200])
        return ()


def stamp_intro_scene(job: Any, *, session: Any = None) -> None:
    """KRI-1633: the automatic pick is retired. Dispatch stamps a scene only for the MODEL arm
    (`INTRO_SCENE_MODEL_ENABLED`, off): with the switch off no job gets a scene applied unless the
    creator picks one from "Try intro styles" (`pipeline/intro_styles`). A job stamped under the
    old rule is still drawn by the worker; anything True under the new `has_text_ask` was True
    under the old one, so those re-render byte-identically.

    KRI-1660: the look she picked in the chat comes first (`stamp_creator_intro_look`); once she
    has answered, "Just the title" included, the model arm never picks for her."""
    from app.config import settings  # noqa: PLC0415

    if stamp_creator_intro_look(job):
        return
    if settings.intro_scene_model_enabled:
        stamp_seeded_intro_scene(job, session=session)


def stamp_creator_intro_look(job: Any) -> bool:
    """KRI-1660: pin the intro look she tapped in the chat, read from the approved answers
    (``creator_strategy.choice_answers``, put back from the binding at dispatch). The stamp is
    that one look (`intro_look_fit.creator_stamp`), written only when the gate still holds for
    the pinned text policy and the approving build, and the job is a
    fresh generation. "Just the title" is pinned as its tile drew it (`intro_look_fit.plain_stamp`),
    and with no tile keeps the route's plain title. Only an admitted editorial
    account gets a fitted automatic pick when no decision matches this title."""
    from app.pipeline import intro_look_fit as fit  # noqa: PLC0415
    from app.pipeline.phone_title_look import TITLE_LOOK_ASK_FIELD  # noqa: PLC0415
    from app.services.choice_questions import (  # noqa: PLC0415
        CONFLICT_INTRO_LOOK,
        intro_look_answer,
    )
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415
    from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD  # noqa: PLC0415

    current = dict(job.assembly_plan or {})
    candidates = getattr(job, "all_candidates", None) or {}
    strategy = candidates.get("creator_strategy")
    binding = current.get("creator_brief_binding")
    thread_id = binding.get("thread_id") if isinstance(binding, Mapping) else None
    answers = strategy.get("choice_answers") if isinstance(strategy, Mapping) else None
    from app.config import settings

    user_id = getattr(job, "user_id", None)
    protocol = stamped_client_protocol(candidates.get("creator_client_protocol"))
    automatic = settings.editorial_layouts_for(user_id, protocol)
    if not thread_id or not isinstance(strategy, Mapping):
        return False
    if not automatic and not any(
        isinstance(row, Mapping) and row.get("kind") == CONFLICT_INTRO_LOOK
        for row in (answers if isinstance(answers, list) else ())
    ):
        return False
    if not intro_look_open(user_id, protocol):
        return not automatic
    try:
        target = fit.look_target(
            creator_id=user_id,
            strategy=strategy,
            brief=_bound_brief(binding),
            media=binding.get("media_snapshot"),
        )
    except Exception as exc:  # noqa: BLE001 - an intro look never fails a dispatch
        log.warning("intro_look.target_failed", error=str(exc)[:200])
        return True
    if target is None:
        return False
    seed = fit.look_seed(thread_id, user_id, target.title)
    answer = intro_look_answer(strategy, title=target.title, seed=seed)
    picked = answer is not None
    if answer is None and automatic:
        from app.kria.editorial_looks import ordered_intros

        looks = fit.fitted_intro_looks(
            target.title,
            seed,
            language_of(target.title, None),
            excluded_font_families(current.get(PHONE_TEXT_STYLE_FIELD)),
            target.family,
            target.canvas,
        )
        if looks:
            preferred = ordered_intros(looks, target.family)[0]
            answer = (preferred.key, preferred.detail())
    if answer is None:
        return False
    option, detail = answer
    if (
        INTRO_SCENE_ASK_FIELD in current
        or TITLE_LOOK_ASK_FIELD in current
        or current.get("variants")
        or current.get("_device_render_v1")
        or not intro_look_applies(
            route=target.family,
            user_id=user_id,
            title=target.title,
            policy=current.get(PHONE_TEXT_STYLE_FIELD),
            strategy=strategy,
            client_protocol=protocol,
            picked=picked,
            plain=option == fit.PLAIN,
        )
    ):
        return True
    if option == fit.PLAIN:
        stamp = fit.plain_stamp(seed, detail)
        if stamp is None:
            return True
    else:
        stamp = fit.creator_stamp(target.title, seed, option, detail)
    if stamp is None:
        log.warning("intro_look.answer_unreadable", option=option)
        return True
    current[INTRO_SCENE_ASK_FIELD] = stamp
    job.assembly_plan = current
    return True


def _bound_brief(binding: Mapping[str, Any]) -> Any:
    """The brief approval froze (what the question read its title from), else ``None``."""
    from app.kria.brief_binding import BriefBinding  # noqa: PLC0415

    try:
        return BriefBinding.model_validate(binding).resolve()
    except Exception:  # noqa: BLE001 - an unreadable binding only means no brief literals
        return None


def stamp_seeded_intro_scene(job: Any, *, session: Any = None) -> None:
    """Initial dispatch pins the fitted scene's candidates on the job, after
    `stamp_phone_text_style` and `stamp_title_look` (it reads their pins). Nothing is stamped
    with the flag off or the account not admitted, on a legacy saved generation, for a title she
    typed as a stack or styled, on a job without the informative-text stamp, or when no scene can
    be built for her words. Workers read the stamp, never the flag."""
    from app.config import settings  # noqa: PLC0415
    from app.pipeline import informative_text  # noqa: PLC0415
    from app.pipeline.phone_title_look import (  # noqa: PLC0415
        TITLE_LOOK_ASK_FIELD,
        split_title_lines,
    )
    from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD  # noqa: PLC0415

    current = dict(job.assembly_plan or {})
    if INTRO_SCENE_ASK_FIELD in current or TITLE_LOOK_ASK_FIELD in current:
        return
    user_id = getattr(job, "user_id", None)
    if not (settings.intro_scene_for(user_id) and settings.title_look_enabled):
        return
    if current.get("variants") or current.get("_device_render_v1"):
        return
    policy = current.get(PHONE_TEXT_STYLE_FIELD)
    if not informative_text.shapes_enabled(policy) or has_text_ask(policy):
        return
    candidates = job.all_candidates or {}
    strategy = candidates.get("creator_strategy")
    title = strategy.get("opening_title") if isinstance(strategy, dict) else None
    if not isinstance(title, str) or not title.strip() or split_title_lines(title) is not None:
        return
    try:
        seed = hashlib.sha256(
            f"{current.get('creator_generation_id') or ''}|{user_id}|{title}".encode()
        ).hexdigest()[:16]
        recent = recent_intro_looks(session, user_id) if session is not None else ()
        picked = pick_candidates(
            title, seed=seed, recent=recent, excluded_fonts=excluded_font_families(policy)
        )
    except Exception as exc:  # noqa: BLE001 - a styled intro never blocks a dispatch
        log.warning("intro_scene.stamp_failed", error=str(exc)[:200])
        return
    if not picked:
        return
    stamp: dict[str, Any] = {
        "version": INTRO_SCENE_VERSION,
        "seed": seed,
        "look": picked[0]["font_pair"],
        "inks": ink_order(seed),
        "candidates": picked,
        "excluded": list(recent),
    }
    if settings.intro_scene_model_enabled:
        # KRI-1612: the model picks instead of the seed. Only the decision is pinned here
        # (dispatch holds the item lock, so no model call): the worker asks once and pins the
        # answer. Off, the stamp is exactly KRI-1611's.
        stamp[MODEL_ASK_FIELD] = {"version": MODEL_VERSION}
    current[INTRO_SCENE_ASK_FIELD] = stamp
    job.assembly_plan = current


def pinned_intro_scene(plan: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The job's stamped scene ask, or ``None`` (unstamped, or a shape this build cannot read)."""
    raw = (plan or {}).get(INTRO_SCENE_ASK_FIELD)
    if not isinstance(raw, Mapping) or raw.get("version") != INTRO_SCENE_VERSION:
        return None
    inks = raw.get("inks")
    candidates = raw.get("candidates")
    if not (isinstance(inks, list) and inks and isinstance(candidates, list) and candidates):
        return None
    return dict(raw)


# --- the worker: footage half -----------------------------------------------------------------

Place = Callable[
    [list[dict[str, Any]], "str | None"], "tuple[list[dict[str, Any]], dict[str, Any]]"
]


def fit_intro_scene(
    ask: Mapping[str, Any],
    title: str,
    *,
    canvas: Any,
    timeline_duration_s: float,
    duration_s: float | None,
    language: str | None,
    place: Place,
    sound: bool = False,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None, dict[str, Any]]:
    """The first stamped candidate x zone that compiles and gets a clean REAL placement, as
    ``(placed rows, receipt, info)``; ``(None, None, info)`` means "use today's title". ``place``
    is the real `place_title_look` call of this render. ``sound`` (KRI-1613): the candidate's
    own sound may play on this render; otherwise the scene is compiled silent. Never raises."""
    info: dict[str, Any] = {"version": INTRO_SCENE_VERSION, "seed": ask.get("seed"), "tried": []}
    inks = [ink for ink in ask.get("inks") or [] if ink in scene_mod.INKS]
    if not inks:
        info["reason"] = "no_inks"
        return None, None, info
    attempts = 0
    try:
        for index, candidate in enumerate(ask.get("candidates") or []):
            for zone in candidate.get("zones") or []:
                if attempts >= MAX_ATTEMPTS:
                    info["reason"] = "attempts_exhausted"
                    return None, None, info
                attempts += 1
                step = {"candidate": index, "font_pair": candidate.get("font_pair"), "zone": zone}
                cue = candidate.get("sound_cue", scene_mod.SILENT)
                if cue != scene_mod.SILENT and not sound:
                    info["sound"] = "gate_closed"
                try:
                    scene = scene_mod.IntroScene(
                        decision="compose",
                        voices=tuple(candidate["voices"]),
                        font_pair=candidate["font_pair"],
                        ink=inks[0],
                        zone=zone,
                        entrance=candidate["entrance"],
                        sound=candidate.get("sound", scene_mod.SILENT)
                        if sound
                        else scene_mod.SILENT,
                        sound_cue=cue if sound else scene_mod.SILENT,
                        stagger=candidate.get("stagger", scene_mod.TOGETHER),
                        stack=candidate.get("stack", scene_mod.GAP),
                    )
                except Exception:  # noqa: BLE001 - a stamp this build cannot read
                    info["tried"].append({**step, "reason": "invalid_scene"})
                    continue
                out = scene_mod.compile_intro_scene(
                    scene,
                    title,
                    canvas=canvas,
                    timeline_duration_s=timeline_duration_s,
                    language=language,
                    duration_s=duration_s,
                )
                if out.rows is None:
                    info["tried"].append({**step, "reason": out.reason})
                    continue
                placed, receipt = place(out.rows, out.position)
                if not scene_mod.placement_is_clean(receipt):
                    info["tried"].append({**step, "reason": "placement_unclean"})
                    continue
                source = {"source": ask["source"]} if ask.get("source") else {}
                info.update(chosen={**step, "ink": inks[0], **source}, reason="ok")
                return _tag_rows(placed, inks), receipt, info
        info["reason"] = "no_candidate_fits"
    except Exception as exc:  # noqa: BLE001 - a styled intro never blocks a render
        log.warning("intro_scene.fit_failed", error=str(exc)[:200])
        info["reason"] = "fit_error"
    return None, None, info


def asks_text_kept_clear(plan: Mapping[str, Any] | None) -> bool:
    """Did she ask for no text on a face or an object?"""
    from app.pipeline.phone_protected_text import binding_ask  # noqa: PLC0415

    return binding_ask((plan or {}).get("creator_brief_binding")) is not None


def draw_creator_look(
    plan: Mapping[str, Any] | None,
    title_rows: Sequence[Mapping[str, Any]],
    *,
    route: str,
    user_id: object,
    canvas: Any,
    timeline_duration_s: float,
    language: str | None = None,
    faces: Sequence[Any] = (),
    avoid: Sequence[Any] = (),
    frames: Sequence[Any] = (),
    policy: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """KRI-1660: the look she picked in the chat as ``route``'s title rows (`intro_styles`
    family), in place of ``title_rows``, the route's own plain title as its style and placement
    passes left it. Fitted like Talking's (`fit_intro_scene`), on top-band zones only, clear of
    the render's sampled ``faces`` (canvas-space `ProtectedRegion`s) and the ``avoid`` boxes,
    then inked and outlined on ``frames``. Returns ``(rows, receipt)``, the receipt is what
    `INTRO_LOOK_FIT_FIELD` keeps for the finished render's note. ``(None, None)``: the job has no
    creator stamp, or its stamp is not for this plain title (the route keeps its rows as they
    are). ``(None, receipt)``: the look fit nowhere. Never raises.

    KRI-1912: a stamp picked from a tile is drawn as that tile on the canvas shape it was drawn
    for, wherever her faces are; on another shape it is fitted here, size and spot only. "Just the
    title" comes back as its own pinned row, with no receipt: nothing was fitted. Two things still
    move it, size and spot only: a montage label printed where it stands, and her ask to keep
    text off a face or an object."""
    from app.config import settings  # noqa: PLC0415
    from app.pipeline import intro_look_fit as fit  # noqa: PLC0415
    from app.pipeline import intro_styles as styles  # noqa: PLC0415
    from app.pipeline.phone_title_legibility import title_legibility_pass  # noqa: PLC0415
    from app.pipeline.phone_title_look import title_clashes  # noqa: PLC0415
    from app.services.phone_text_styling import register_title_legibility  # noqa: PLC0415

    plain = fit.pinned_plain_title(plan)
    ask = plain or pinned_intro_scene(plan)
    if ask is None or ask.get("source") != "creator":
        return None, None
    live = [row for row in title_rows if not row.get("removed")]
    # KRI-1864: the stamp is only written past her colour ask for a look she picked.
    if (
        not settings.title_look_enabled
        or (plain is None and has_look_ask(policy))
        or len(live) != 1
    ):
        return None, None
    row = live[0]
    title = " ".join(str(row.get("text") or "").split())
    binding = (plan or {}).get("creator_brief_binding")
    thread_id = binding.get("thread_id") if isinstance(binding, Mapping) else None
    if (
        row.get("animation_phases")
        or row.get("bend")
        or not thread_id
        or fit.look_seed(thread_id, user_id, title) != ask.get("seed")
    ):
        return None, None
    pin = ask.get(fit.TREATMENT_PINNED)

    def on_labels(rows: Sequence[dict[str, Any]]) -> bool:
        # The narrated captions are placed after a pinned title and give way to it; the montage
        # labels already stand where she asked for them.
        return route == "montage" and title_clashes(rows, avoid, canvas)

    if plain is not None:
        spot = fit.drawn_for(pin, canvas) and not asks_text_kept_clear(plan)
        pinned = fit.pinned_plain_row(row, pin, keep_spot=spot, policy=policy)
        if pinned is not None and spot and on_labels([pinned]):
            pinned = fit.pinned_plain_row(row, pin, keep_spot=False, policy=policy)
        if pinned is None:
            return None, None
        # In place of the receipt the route's own style pass left for the row this replaces.
        rows, legibility = title_legibility_pass([pinned], frames, canvas=canvas)
        register_title_legibility(legibility)
        return rows, None
    try:
        top_band = {
            **ask,
            "candidates": [
                {**c, "zones": [z for z in c.get("zones") or [] if z in styles._TOP_BAND_ZONES]}
                for c in ask.get("candidates") or []
            ],
        }
        start, end = float(row["start_s"]), float(row["end_s"])
        evidence = styles.Evidence(
            face_source="none",
            avoid=list(avoid),
            zones=styles._TOP_BAND_ZONES,
            regions=tuple(faces),
        )
        place = styles.place_with(evidence, canvas)
        if pin is not None:
            kept_clear = asks_text_kept_clear(plan)
            draw = functools.partial(
                fit.pinned_look,
                top_band,
                title,
                family=route,
                canvas=canvas,
                window=(start, end),
                strict=kept_clear,
            )
            rows, info = draw(refit=place if kept_clear or not fit.drawn_for(pin, canvas) else None)
            if rows and on_labels(rows):
                rows, info = draw(refit=place)
        else:
            rows, _receipt, info = fit_intro_scene(
                top_band,
                title,
                canvas=canvas,
                timeline_duration_s=timeline_duration_s,
                duration_s=end - start,
                language=language_of(title, language),
                place=place,
            )
        _record_intro_scene({**info, "route": route})
        if rows is None:
            return None, {"intro_scene": None, "reason": info.get("reason")}
        rows = styles.remap_to_route(rows, route)
        if start:
            from app.pipeline.title_family import retime_title_rows  # noqa: PLC0415

            rows = retime_title_rows(rows, start, end)
        rows = intro_ink_pass(rows, frames, canvas=canvas, color=asked_title_color(policy))
        rows, legibility = title_legibility_pass(rows, frames, canvas=canvas)
        register_title_legibility(legibility)
        return rows, {"intro_scene": info.get("chosen"), "reason": "ok"}
    except Exception as exc:  # noqa: BLE001 - a styled intro never blocks a render
        log.warning("intro_scene.creator_look_failed", route=route, error=str(exc)[:200])
        return None, None


def _record_intro_scene(info: Mapping[str, Any]) -> None:
    try:
        from app.services.pipeline_trace import record_pipeline_event  # noqa: PLC0415

        record_pipeline_event("phone", "intro_scene", dict(info))
    except Exception:  # noqa: BLE001 - observability only
        pass


def _tag_rows(rows: list[dict[str, Any]], inks: Sequence[str]) -> list[dict[str, Any]]:
    """Carry the ink order on each row so the legibility step can choose the ink on the take."""
    from app.pipeline.phone_title_look import TITLE_LOOK_PARAM  # noqa: PLC0415

    tagged = []
    for row in rows:
        params = dict(row.get("source_params") or {})
        look = dict(params.get(TITLE_LOOK_PARAM) or {})
        look[INTRO_INKS_PARAM] = list(inks)
        params[TITLE_LOOK_PARAM] = look
        tagged.append({**row, "source_params": params})
    return tagged


def intro_ink_pass(
    rows: list[dict[str, Any]], frames: Sequence[Any], *, canvas: Any, color: str | None = None
) -> list[dict[str, Any]]:
    """One ink for the whole scene: the first of the pinned order that reads (4.5:1) under every
    row on the sampled take frames, else the best reading. Rows she coloured stay as they are.
    With nothing measured (no frames, or no reading) the first LIGHT ink of the order stands, as
    today's white title does, never a pinned dark ink that may sit on a dark take. Never
    raises.

    ``color`` (KRI-1864): the colour she asked for the title (`asked_title_color`). Every scene
    line takes it instead of an ink, marked as hers (``colour_asked``, as her typed stack's lines
    are), so this pass on a later compile and the legibility pass leave it. A line she recoloured
    in the editor keeps her edit. A look picked from its tile keeps the tile's ink (KRI-1912)."""
    from app.pipeline import caption_legibility as legibility  # noqa: PLC0415
    from app.pipeline import intro_look_fit as fit  # noqa: PLC0415
    from app.pipeline import phone_subtitled_title as title_mod  # noqa: PLC0415
    from app.pipeline.phone_title_look import TITLE_LOOK_PARAM  # noqa: PLC0415

    def inks_of(row: Mapping[str, Any]) -> list[str]:
        look = (row.get("source_params") or {}).get(TITLE_LOOK_PARAM) or {}
        found = look.get(INTRO_INKS_PARAM)
        return [i for i in found if i in scene_mod.INKS] if isinstance(found, list) else []

    def edited(row: Mapping[str, Any]) -> bool:
        return "color" in ((row.get("source_params") or {}).get("creator_style_fields") or [])

    def asked(row: Mapping[str, Any]) -> bool:
        look = (row.get("source_params") or {}).get(TITLE_LOOK_PARAM) or {}
        return bool(look.get(COLOUR_ASKED_PARAM))

    scene_rows = [row for row in rows if inks_of(row)]
    if not scene_rows:
        return rows
    if color:
        out = []
        for row in rows:
            if inks_of(row) and not edited(row):
                params = dict(row.get("source_params") or {})
                params[TITLE_LOOK_PARAM] = {**params[TITLE_LOOK_PARAM], COLOUR_ASKED_PARAM: True}
                row = {**row, "color": color, "source_params": params}
            out.append(row)
        return out
    try:
        order = inks_of(scene_rows[0])
        scored: list[tuple[str, float]] = []
        if frames:
            boxes = []
            for row in scene_rows:
                box = title_mod._measure_title_box(row, canvas=canvas)
                under = [
                    f
                    for f in frames
                    if f.start_s < float(row["end_s"]) and float(row["start_s"]) < f.end_s
                ]
                boxes.append(((box.left, box.top, box.right, box.bottom), under))
            for name in order:
                fill = scene_mod.INKS[name]
                readings = [legibility.worst_contrast(fill, box, under) for box, under in boxes]
                known = [r for r in readings if r is not None]
                scored.append((name, min(known) if known else 0.0))
        if any(score for _, score in scored):
            chosen = next(
                (name for name, score in scored if score >= _MIN_INK_CONTRAST),
                max(scored, key=lambda item: item[1])[0],
            )
        else:
            chosen = next(
                (
                    name
                    for name in order
                    if legibility.relative_luminance(scene_mod.INKS[name]) >= _LIGHT_INK_LUMINANCE
                ),
                "white",
            )
        fill = scene_mod.INKS[chosen]
        out = []
        for row in rows:
            if inks_of(row) and not (edited(row) or asked(row) or fit.is_pinned_row(row)):
                row = {**row, "color": fill}
            out.append(row)
        return out
    except Exception as exc:  # noqa: BLE001 - an ink nicety never blocks a render
        log.warning("intro_scene.ink_failed", error=str(exc)[:200])
        return rows


# --- the model arm (KRI-1612) ---------------------------------------------------------------
#
# Ways this could go wrong, and the guard for each (tests/pipeline/test_intro_scene_model.py,
# tests/evals/test_intro_scene_agent_evals.py and the model section of `make verify-intro-scenes`):
#
# A1: the kill switch is off but the model runs, or flips mid-flight. `model_ask` is stamped at
#     dispatch only when INTRO_SCENE_MODEL_ENABLED is on; a worker reads the stamp, never the flag.
# A2: the model writes text or numbers that reach the screen. Its answer is an `IntroScene`
#     (ids and voices only), re-checked against the issued menu; nothing else is read.
# A3: a decline, a failed call or a void answer draws a scene anyway. All of them are today's
#     title rows (the project's rule), recorded in the pin; the seeded candidates are NOT used.
# A4: a re-render asks again or picks differently. The first answer is pinned on the job
#     (`pin_model_pick`) and never overwritten; the call happens before the title is placed, once.
# A5: the model's pick cannot sit clear on this footage. The engine tries its zone, then the other
#     zones, with the REAL placement; nothing fits: today's title rows.
# A6: the model's ink is unreadable on the take. It leads the ink order and `intro_ink_pass` still
#     takes the first ink that reads.
# A7: a sound plays where it should not. Emir's ruling (2026-11-27): a scene's own sound is
#     automatic, for intro scenes only. It plays only with every gate open (`intro_scene` M13)
#     and her brief not saying "no sound effects"; otherwise the scene is compiled silent.
# A8: the model is asked for a scene that would not apply (a logo above the title, a pinned text
#     rule). The caller passes ``applies`` and no call is made.


def model_requested(ask: Mapping[str, Any]) -> bool:
    """Did dispatch stamp the model arm (its own kill switch was on)?"""
    marker = ask.get(MODEL_ASK_FIELD)
    return isinstance(marker, Mapping) and marker.get("version") == MODEL_VERSION


def pinned_model_pick(ask: Mapping[str, Any]) -> dict[str, Any] | None:
    """The job's pinned model answer, or ``None`` (not asked yet, or a shape this build cannot
    read)."""
    raw = ask.get(MODEL_PICK_FIELD)
    if not isinstance(raw, Mapping) or raw.get("version") != MODEL_VERSION:
        return None
    return dict(raw)


def take_brightness(frames: Sequence[Any]) -> str:
    """``light`` / ``mid`` / ``dark`` from the upper half of the sampled take frames (where the
    title sits), or ``unknown`` with none. A measured category: the model never sees pixels."""
    total = count = 0
    for frame in frames:
        try:
            rows = max(1, int(frame.height * 0.5))
            band = frame.pixels[: rows * frame.width]
            total += sum(band)
            count += len(band)
        except Exception:  # noqa: BLE001 - a frame we cannot read only means "unknown"
            continue
    if not count:
        return "unknown"
    mean = total / count / 255.0
    return "light" if mean >= 0.6 else "dark" if mean <= 0.35 else "mid"


def resolve_model_scene(
    title: str,
    *,
    language: str | None,
    footage_notes: str,
    brightness: str,
    job_id: str | None,
    client: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """Ask the agent once and return the answer as a pin: ``outcome`` is ``compose`` (with a
    ``scene``), ``decline``, ``failed`` or ``nothing_to_ask``. Never raises."""
    pin: dict[str, Any] = {"version": MODEL_VERSION}
    try:
        from app.agents._model_client import default_client  # noqa: PLC0415
        from app.agents._runtime import RunContext  # noqa: PLC0415
        from app.agents.intro_scene_designer import (  # noqa: PLC0415
            INTRO_SCENE_PROMPT_VERSION,
            IntroSceneDesignerAgent,
            build_input,
        )

        pin["prompt_version"] = INTRO_SCENE_PROMPT_VERSION
        request = build_input(
            title, language=language, footage_notes=footage_notes, brightness=brightness
        )
        if request is None:
            return {**pin, "outcome": "nothing_to_ask"}
        scene = IntroSceneDesignerAgent(client or default_client()).run(
            request, ctx=ctx or RunContext(job_id=job_id)
        )
    except Exception as exc:  # noqa: BLE001 - a styled intro never blocks a render
        log.warning("intro_scene.model_failed", error_type=type(exc).__name__)
        return {**pin, "outcome": "failed", "error": type(exc).__name__}
    if scene.decision == "decline":
        return {**pin, "outcome": "decline", "decline_reason": scene.decline_reason}
    return {
        **pin,
        "outcome": "compose",
        "scene": {
            "voices": list(scene.voices),
            "font_pair": scene.font_pair,
            "ink": scene.ink,
            "zone": scene.zone,
            "entrance": scene.entrance,
            **scene.moves(),
        },
    }


def resolve_for_render(
    plan: Mapping[str, Any] | None,
    title: str,
    *,
    applies: bool,
    language: str | None,
    footage_notes: str,
    frames: Sequence[Any],
    job_id: str | None,
    client: Any = None,
) -> tuple[Mapping[str, Any] | None, dict[str, Any] | None]:
    """``(plan to place the title with, pin to persist)`` for one render. The plan carries the
    model's answer in the ask (pinned from an earlier run, or asked now). ``pin`` is the NEW
    answer to write to the job (``None`` when there is nothing new). Asks at most once and not
    at all when the model arm was not stamped, a pin exists, or the scene would not apply."""
    ask = pinned_intro_scene(plan)
    if ask is None or not model_requested(ask) or pinned_model_pick(ask) is not None:
        return plan, None
    if not applies:
        return plan, None
    pin = resolve_model_scene(
        title,
        language=language,
        footage_notes=footage_notes,
        brightness=take_brightness(frames),
        job_id=job_id,
        client=client,
    )
    merged = {**(plan or {}), INTRO_SCENE_ASK_FIELD: {**ask, MODEL_PICK_FIELD: pin}}
    return merged, pin


def pin_model_pick(current: dict[str, Any], pin: Mapping[str, Any] | None) -> dict[str, Any]:
    """``current`` (the job's assembly plan) with the model's answer pinned inside the stamped
    ask. A pin already there is never overwritten, and an unstamped job is left as it is."""
    ask = current.get(INTRO_SCENE_ASK_FIELD)
    if pin is None or not isinstance(ask, Mapping) or MODEL_PICK_FIELD in ask:
        return current
    return {**current, INTRO_SCENE_ASK_FIELD: {**ask, MODEL_PICK_FIELD: dict(pin)}}


def ask_for_fit(ask: Mapping[str, Any]) -> tuple[Mapping[str, Any] | None, dict[str, Any]]:
    """The ask `fit_intro_scene` should try, with trace info. The seeded arm is the stamp as it
    is. The model arm is its one pinned scene, led by its ink; a decline, a failed or missing
    answer, or a scene this build cannot read is ``None``: today's title rows."""
    if not model_requested(ask):
        return ask, {}
    pick = pinned_model_pick(ask)
    info: dict[str, Any] = {"arm": "model", "model_outcome": (pick or {}).get("outcome", "missing")}
    if pick is None or pick.get("outcome") != "compose":
        return None, info
    try:
        scene = scene_mod.IntroScene.model_validate(
            {"decision": "compose", "sound": scene_mod.SILENT, **pick["scene"]}
        )
    except Exception:  # noqa: BLE001 - a pin this build cannot read
        info["model_outcome"] = "unreadable"
        return None, info
    assert scene.font_pair and scene.ink and scene.zone and scene.entrance
    inks = [ink for ink in ask.get("inks") or [] if ink in scene_mod.INKS and ink != scene.ink]
    zones = [scene.zone, *(zone for zone in scene_mod.ZONES if zone != scene.zone)]
    return (
        {
            **ask,
            "source": "model",
            "inks": [scene.ink, *inks],
            "candidates": [
                {
                    "voices": list(scene.voices),
                    "font_pair": scene.font_pair,
                    "entrance": scene.entrance,
                    "zones": zones,
                    **scene.moves(),
                }
            ],
        },
        info,
    )
