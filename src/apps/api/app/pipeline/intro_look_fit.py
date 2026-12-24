"""KRI-1660: the intro looks offered in chat before a video with a phone opening title is made.

The chat asks which intro look she wants before generation (`choice_questions._intro_look`), so
the first render already draws her pick. Nothing of her footage is read: there is no face band
before the render, so each look is the editor's own fit ("Try intro styles",
`intro_styles.fit_looks`), top-band zones only (KRI-1633 F7): on the typical speaker for Talking,
on no face for the routes without a speaker (`FACELESS`). The worker fits the picked look again on
her real footage and keeps today's title when it fits nowhere.

Data shape: `look_target` names the route that will draw her title and the words it draws
(`LookTarget`), read the same way by the question, its answer and the dispatch stamp.
`fitted_intro_looks(title, seed, language, excluded_fonts, family)` gives up to `MAX_LOOKS`
`IntroLook`s, memoized because the collector runs several times per turn. A tapped look rides
the server-owned answer as scalars (`IntroLook.detail`, within `ChoiceAnswer.detail`'s limits);
dispatch turns it back into the job's `intro_scene_ask` with `creator_stamp`, so no compile runs
there. The seed (`look_seed`) is the thread, the creator and her title, so every turn offers the
same looks and her tap stays valid until the title changes.

KRI-1912: what she saw is what is made. A question that showed tiles records on each option how
its tile was drawn (`treatment_pin`: the canvas, the language, and for "Just the title" the row's
own style). Her answer carries it as ``treatment_pinned`` and dispatch puts it on the stamp. The
render then draws a pinned look with `tile_rows`, the function that drew the tile, and no later
pass recolours, outlines, shrinks or moves it. A stamp without the key (an answer from before the
key, a text-only card, "you choose", an automatic pick) is drawn as it always was.

Skia is imported lazily (no Skia at import).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import Any

import structlog

from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.pipeline.canvas import LANDSCAPE, PORTRAIT, Canvas, canvas_for_orientation

log = structlog.get_logger(__name__)

MAX_LOOKS = 3
PLAIN = "plain"
# KRI-1912: on an answer's ``detail`` (a JSON string), the job's stamp (a dict) and each title row's
# ``title_look`` (``True``): she picked this from a tile, so it is drawn as the tile.
TREATMENT_PINNED = "treatment_pinned"
# What "Just the title"'s tile row says about whose title it is and when it shows, not its style.
_ROW_IDENTITY = frozenset(
    {"id", "text", "start_s", "end_s", "role", "source_params", "removed", "behind_subject"}
)
_ROW_SPOT = frozenset({"size_px", "x_frac", "y_frac", "max_width_frac", "alignment", "position"})
# A later ask for one of these is written onto the pinned plain title.
_ROW_ASKS = ("font_family", "color", "stroke_width", "shadow_enabled")
# Long enough that only the title's own hold bounds it, as on a take of usual length.
_TIMELINE_S = 60.0

# The phone routes (`route_capabilities.RouteId` values) whose opening title her look replaces,
# each with the title family it draws (`intro_styles.ROUTE_FAMILIES`).
ROUTE_FAMILIES: dict[str, str] = {
    "talking_head": "talking",
    "narrated": "narrated",
    "unified_montage": "montage",
    # A lip-sync song montage is planned apart and drawn by the same guided writer.
    "lipsync_song": "montage",
}
# No speaker is known before the render on these: the looks are fitted on no face.
FACELESS = frozenset({"narrated", "montage"})
# Past this a montage planner cuts the title it draws (the guided snapshot's ``title``).
_MONTAGE_TITLE_MAX_CHARS = 100


def look_seed(thread_id: object, user_id: object, title: str) -> str:
    return hashlib.sha256(f"{thread_id}|{user_id}|{title}".encode()).hexdigest()[:16]


@dataclass(frozen=True)
class LookTarget:
    route: str  # a `ROUTE_FAMILIES` key
    family: str  # its value
    title: str
    canvas: Canvas = PORTRAIT


def look_target(
    *,
    creator_id: object,
    strategy: Mapping[str, Any],
    brief: Any,
    media: Mapping[str, Any] | None,
) -> LookTarget | None:
    """The route that will draw this draft's opening title on the phone and the words it draws,
    or ``None`` where no intro look is asked: a route without a phone opening title, no title,
    a title the route animates, bends or holds on its own (her look would replace that).
    ``media`` is the draft's media snapshot
    (`brief_binding.snapshot_media`). Talking keeps the predicate it was asked under since
    KRI-1660; a self-narrated Talking draft (``TALKING_HEAD`` from a narrated format) is not
    asked."""
    from app.kria.brief_checks import defers_caption_words_to_phone_render  # noqa: PLC0415

    clip_paths = (media or {}).get("clip_paths") or ()
    edit_format = strategy.get("edit_format")
    opening = strategy.get("opening_title")
    if edit_format == "subtitled" and defers_caption_words_to_phone_render(
        creator_id=creator_id,
        edit_format="subtitled",
        audio_strategy=strategy.get("audio_strategy"),
        clip_paths=clip_paths,
    ):
        return LookTarget("talking_head", "talking", opening) if isinstance(opening, str) else None
    from app.kria.route_capabilities import resolve_route_id  # noqa: PLC0415

    route_id = resolve_route_id(
        creator_id=creator_id, edit_format=edit_format, strategy=strategy, clip_paths=clip_paths
    )
    route = route_id.value if route_id is not None else None
    if route not in ROUTE_FAMILIES or route == "talking_head":
        return None
    canvas = PORTRAIT
    if ROUTE_FAMILIES[route] == "montage":
        from app.kria.landscape_fit_ask import brief_landscape_fit_ask  # noqa: PLC0415
        from app.services.render_shape import vote_orientation  # noqa: PLC0415

        # Unchosen, a montage takes the shape its clips vote for (`infer_story_output_orientation`).
        if brief_landscape_fit_ask(brief) is None:
            canvas = canvas_for_orientation(vote_orientation((media or {}).get("clip_assignments")))
    title = _route_title(route, strategy, brief)
    if not isinstance(title, str):
        return None
    from app.pipeline.phone_narrated_plan import _TITLE_MAX_CHARS  # noqa: PLC0415

    # The words exactly as the route draws them, never cut: the writer reads her look's seed from
    # them, so a look picked for words it would not draw would never be drawn.
    title = " ".join(title.split())
    limit = _TITLE_MAX_CHARS if route == "narrated" else _MONTAGE_TITLE_MAX_CHARS
    if not title or len(title) > limit:
        return None
    return LookTarget(route, ROUTE_FAMILIES[route], title, canvas)


def _route_title(route: str, strategy: Mapping[str, Any], brief: Any) -> str | None:
    """The opening title ``route`` draws plain (no entrance, bend or hold of its own), read from
    the same inputs its planner reads, else ``None``."""
    requirements = brief.live() if brief is not None and hasattr(brief, "live") else []
    if route == "narrated":
        from app.pipeline.phone_narrated_plan import narrated_title_entrance  # noqa: PLC0415

        if narrated_title_entrance(strategy, requirements) is not None:
            return None
        return strategy.get("opening_title")
    from app.kria.brief_route import fold_text  # noqa: PLC0415
    from app.pipeline.unified_montage import brief_view, montage_title  # noqa: PLC0415

    view = brief_view(brief)
    if view.title_animation or view.text_animation:
        return None
    if route == "lipsync_song":
        from app.pipeline.lipsync_montage import planned_title_entrance  # noqa: PLC0415
        from app.pipeline.unified_montage import _title  # noqa: PLC0415

        if planned_title_entrance(strategy, requirements) is not None:
            return None
        title = _title(strategy, view)[0]  # `plan_lipsync_montage` prints no labels
    else:
        title = montage_title(strategy, brief)
    if title is None or view.curved_title or fold_text(title) in view.curved_texts:
        return None
    return title


@dataclass(frozen=True)
class IntroLook:
    key: str  # its font pair
    zone: str  # where the tile shows it
    ink: str
    voices: tuple[str, ...]
    entrance: str
    moves: tuple[tuple[str, str], ...]  # `IntroScene.moves()`: stagger / stack beyond today's look
    rows: tuple[dict[str, Any], ...]  # placed on the typical speaker; the tile draws these

    def detail(self) -> dict[str, str]:
        """What her answer carries: everything `creator_stamp` needs, as scalars."""
        return {
            "voices": " ".join(self.voices),
            "entrance": self.entrance,
            "zone": self.zone,
            "ink": self.ink,
            **dict(self.moves),
        }


def fitted_intro_looks(
    title: str,
    seed: str,
    language: str | None,
    excluded_fonts: Collection[str] = (),
    family: str = "talking",
    canvas: Canvas = PORTRAIT,
) -> tuple[IntroLook, ...]:
    """Up to `MAX_LOOKS` looks for ``title`` with distinct font pairs, each compiled and placed
    clean in ``family``'s title rows (on the typical speaker for Talking, on no face for a
    `FACELESS` route). Empty on any failure. The rows are shared by every caller: copy before
    changing them."""
    return _fitted(title, seed, language, frozenset(excluded_fonts), family, canvas)


def ask_evidence(family: str) -> Any:
    """What the placement may assume before the render: top-band zones only, the typical speaker
    on Talking, no face where no speaker is known."""
    from app.pipeline import intro_styles as styles  # noqa: PLC0415

    if family in FACELESS:
        return styles.Evidence(face=None, face_source="none", zones=styles._TOP_BAND_ZONES)
    return styles.Evidence(
        face=scene_mod.__getattr__("TYPICAL_FACE"),
        face_source="typical",
        zones=styles._TOP_BAND_ZONES,
    )


def _canvas_name(canvas: Any) -> str:
    return "landscape" if canvas.width > canvas.height else "portrait"


def _asked_title_rule(policy: Mapping[str, Any] | None) -> dict[str, Any]:
    from app.schemas.phone_text_style import effective_text_rule  # noqa: PLC0415

    return effective_text_rule({}, dict((policy or {}).get("requested") or {}), "title")


def treatment_pin(
    canvas: Any,
    language: str | None,
    *,
    plain_row: Mapping[str, Any] | None = None,
    policy: Mapping[str, Any] | None = None,
) -> str:
    """How a tile was drawn, as one string (an answer's ``detail`` holds scalars). ``plain_row``
    is "Just the title"'s own row, styled under ``policy``: unlike a look, nothing else on the
    answer can draw it again."""
    pin: dict[str, Any] = {"canvas": _canvas_name(canvas), "language": language}
    if plain_row is not None:
        pin["row"] = {k: v for k, v in plain_row.items() if k not in _ROW_IDENTITY}
        # The style pass's own marks live here: `phone_text_style_version` is what kerns the text.
        pin["params"] = dict(plain_row.get("source_params") or {})
        asked = _asked_title_rule(policy)
        pin["asked"] = {k: asked[k] for k in (*_ROW_ASKS, "position") if k in asked}
    return json.dumps(pin, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def read_pin(detail: Mapping[str, Any]) -> dict[str, Any] | None:
    """`treatment_pin` back from an answer's ``detail``; ``None`` without one this build reads."""
    try:
        pin = json.loads(detail[TREATMENT_PINNED])
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(pin, dict) or pin.get("canvas") not in ("portrait", "landscape"):
        return None
    return pin


def drawn_for(pin: Mapping[str, Any], canvas: Any) -> bool:
    return pin.get("canvas") == _canvas_name(canvas)


def mark_pinned(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` marked as picked from a tile, for every later pass (`is_pinned_row`)."""
    from app.pipeline.phone_title_look import TITLE_LOOK_PARAM  # noqa: PLC0415

    out = []
    for row in rows:
        params = dict(row.get("source_params") or {})
        params[TITLE_LOOK_PARAM] = {**(params.get(TITLE_LOOK_PARAM) or {}), TREATMENT_PINNED: True}
        out.append({**row, "source_params": params})
    return out


def is_pinned_row(row: Mapping[str, Any]) -> bool:
    from app.pipeline.phone_title_look import TITLE_LOOK_PARAM  # noqa: PLC0415

    look = (row.get("source_params") or {}).get(TITLE_LOOK_PARAM) or {}
    return bool(look.get(TREATMENT_PINNED))


def tile_rows(
    stamp: Mapping[str, Any],
    title: str,
    *,
    family: str,
    canvas: Any,
    language: str | None,
    start_s: float = 0.0,
    end_s: float | None = None,
) -> list[dict[str, Any]] | None:
    """The one drawing of a picked look, for its tile and for the render of a pinned stamp:
    ``stamp``'s first candidate, zone and ink on what the ask assumes of her footage
    (`ask_evidence`), shown over ``[start_s, end_s]``. ``None`` when it does not fit there."""
    from app.pipeline import intro_styles as styles  # noqa: PLC0415
    from app.pipeline.phone_title_look import _HOLD_S  # noqa: PLC0415
    from app.pipeline.title_family import retime_title_rows  # noqa: PLC0415

    [candidate, *_] = stamp["candidates"]
    rows, _receipt, _info = pick.fit_intro_scene(
        {**stamp, "candidates": [{**candidate, "zones": candidate["zones"][:1]}]},
        title,
        canvas=canvas,
        timeline_duration_s=_TIMELINE_S,
        duration_s=float(_HOLD_S),
        language=language,
        place=styles.place_with(ask_evidence(family), canvas),
    )
    if rows is None:
        return None
    end = start_s + float(_HOLD_S) if end_s is None else end_s
    return retime_title_rows(styles.remap_to_route(rows, family), start_s, end)


def pinned_look(
    stamp: Mapping[str, Any],
    title: str,
    *,
    family: str,
    canvas: Any,
    window: tuple[float, float],
    refit: pick.Place | None = None,
    strict: bool = False,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """A look picked from a tile (``stamp`` carries its pin) as the render's title rows, with the
    trace info `intro_scene_pick.fit_intro_scene` gives. Without ``refit`` it is the tile.
    ``refit`` is the render's real placement, for a title that cannot sit where the tile showed
    it: the size and spot are fitted there, and where nothing fits it takes the spot a tile on
    this canvas would (never with ``strict``: she asked for something to be kept clear)."""
    language = stamp[TREATMENT_PINNED].get("language")
    start, end = window
    rows, info = None, {}
    if refit is not None:
        rows, _receipt, info = pick.fit_intro_scene(
            stamp,
            title,
            canvas=canvas,
            timeline_duration_s=max(_TIMELINE_S, end),
            duration_s=end - start,
            language=language,
            place=refit,
        )
    if rows is None and not strict:
        rows = tile_rows(
            stamp,
            title,
            family=family,
            canvas=canvas,
            language=language,
            start_s=start,
            end_s=end,
        )
        [candidate, *_] = stamp["candidates"]
        info = {
            **info,
            "version": pick.INTRO_SCENE_VERSION,
            "seed": stamp.get("seed"),
            "reason": "ok" if rows else "no_candidate_fits",
        }
        if rows:
            info["chosen"] = {
                "candidate": 0,
                "font_pair": candidate["font_pair"],
                "zone": candidate["zones"][0],
                "ink": stamp["inks"][0],
                "source": "creator",
            }
    info = {**info, TREATMENT_PINNED: True}
    return (mark_pinned(rows) if rows else None), info


def pinned_plain_title(plan: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The job's pinned "Just the title" (`plain_stamp`), else ``None``."""
    raw = (plan or {}).get(pick.INTRO_SCENE_ASK_FIELD)
    pin = raw.get(TREATMENT_PINNED) if isinstance(raw, Mapping) else None
    if not isinstance(pin, Mapping) or not isinstance(pin.get("row"), Mapping):
        return None
    return dict(raw)


def pinned_plain_row(
    row: Mapping[str, Any],
    pin: Mapping[str, Any],
    *,
    keep_spot: bool,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """``row``, the route's own plain title, in the style "Just the title"'s tile showed. A style
    she asked for after the tile is drawn over it. Without ``keep_spot`` the size and spot stay
    ``row``'s. ``None`` when she asked for another place, or a font that cannot draw her words:
    the route's own style pass answers those."""
    from app.pipeline.phone_text_style import drawable_family  # noqa: PLC0415
    from app.pipeline.phone_title_look import TITLE_LOOK_PARAM  # noqa: PLC0415

    now, then = _asked_title_rule(policy), pin.get("asked") or {}
    if now.get("position") != then.get("position"):
        return None
    style = {"color": "#FFFFFF", **pin["row"]}
    if not keep_spot:
        style = {k: v for k, v in style.items() if k not in _ROW_SPOT}
        style.update({k: row[k] for k in _ROW_SPOT if k in row})
    later = {k: now[k] for k in _ROW_ASKS if k in now and now[k] != then.get(k)}
    if "font_family" in later:
        family = drawable_family(later["font_family"], [str(row.get("text") or "")])
        if family is None:
            return None
        later["font_family"] = family
    if "stroke_width" in later:
        style.pop("stroke_color", None)
    params = {
        **(pin.get("params") or {}),
        **(row.get("source_params") or {}),
        TITLE_LOOK_PARAM: {
            "line": 1,
            "lines": 1,
            "style": PLAIN,
            TREATMENT_PINNED: True,
            **({pick.COLOUR_ASKED_PARAM: True} if "color" in later else {}),
        },
    }
    identity = {k: v for k, v in row.items() if k in _ROW_IDENTITY}
    return {**identity, **style, **later, "source_params": params}


@functools.lru_cache(maxsize=64)
def _fitted(
    title: str,
    seed: str,
    language: str | None,
    excluded: frozenset[str],
    family: str,
    canvas: Canvas,
) -> tuple[IntroLook, ...]:
    from app.pipeline import intro_styles as styles  # noqa: PLC0415
    from app.pipeline.phone_title_look import _HOLD_S  # noqa: PLC0415

    try:
        evidence = ask_evidence(family)
        words = styles.Title(
            rows=(),
            words=title,
            start_s=0.0,
            end_s=float(_HOLD_S),
            language=language,
            is_intro_stack=False,
            intro_key=None,
        )
        declines: dict[str, int] = {}
        # Exclusions filter afterwards: `pick_candidates` shuffles the pairs it is left with, so
        # an exclusion passed in would change every other pair's look for the same seed.
        looks = styles.fit_looks(
            words,
            route=family,
            evidence=evidence,
            canvas=canvas,
            seed=seed,
            offer=f"ask-{seed}",
            language=language,
            excluded_fonts=(),
            timeline_duration_s=_TIMELINE_S,
            budget=[styles.MAX_COMPILES],
            declines=declines,
        )
    except Exception as exc:  # noqa: BLE001 - no looks only means no question
        log.warning("intro_look.fit_failed", error=str(exc)[:200])
        return ()
    fitted = (
        IntroLook(
            key=look.key,
            zone=look.zone,
            ink=look.ink,
            voices=tuple(look.candidate["voices"]),
            entrance=look.entrance,
            moves=tuple(
                (move, str(look.candidate[move]))
                for move in ("stagger", "stack")
                if look.candidate.get(move)
            ),
            rows=tuple(look.rows),
        )
        for look in looks
        if not pick.pair_uses_font(look.key, excluded)
    )
    candidates = (
        dataclasses.replace(look, rows=tuple(rows))
        for look in fitted
        if (rows := _tile_of(look, title, seed, language, family, canvas)) is not None
    )
    if family == "talking":
        # Approval can still choose landscape. Check the exact previewed stamp, not another style.
        return tuple(
            islice(
                (look for look in candidates if _fits_landscape(title, seed, language, look)),
                MAX_LOOKS,
            )
        )
    return tuple(islice(candidates, MAX_LOOKS))


def _tile_of(
    look: IntroLook, title: str, seed: str, language: str | None, family: str, canvas: Canvas
) -> list[dict[str, Any]] | None:
    stamp = creator_stamp(title, seed, look.key, look.detail())
    if stamp is None:
        return None
    return tile_rows(stamp, title, family=family, canvas=canvas, language=language)


def _fits_landscape(title: str, seed: str, language: str | None, look: IntroLook) -> bool:
    stamp = creator_stamp(title, seed, look.key, look.detail())
    if stamp is None:
        return False
    rows, _, _ = pick.fit_intro_scene(
        stamp,
        title,
        canvas=LANDSCAPE,
        timeline_duration_s=_TIMELINE_S,
        duration_s=None,
        language=language,
        place=lambda rows, position: scene_mod.place_on_typical_face(rows, position, LANDSCAPE),
    )
    return rows is not None


def creator_stamp(
    title: str, seed: str, font_pair: str, detail: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The `intro_scene_ask` stamp for the look she tapped: that one candidate, the zone her tile
    showed tried first and its ink leading the order, so the render draws what she saw wherever
    her real face allows. ``None`` for an answer this build cannot read for ``title``."""
    voices = tuple(str(detail.get("voices") or "").split())
    zone, ink, entrance = detail.get("zone"), detail.get("ink"), detail.get("entrance")
    if entrance == "pen":  # KRI-1624: approval cannot read a pen entrance
        return None
    entrance = scene_mod.RETIRED_ENTRANCES.get(entrance, entrance)
    try:
        scene = scene_mod.IntroScene(
            decision="compose",
            voices=voices,
            font_pair=font_pair,
            ink=ink,
            zone=zone,
            entrance=entrance,
            sound=scene_mod.SILENT,
            stagger=detail.get("stagger", scene_mod.TOGETHER),
            stack=detail.get("stack", scene_mod.GAP),
        )
    except Exception:  # noqa: BLE001 - an answer this build cannot read
        return None
    if scene_mod.check_scene(scene, title, scene_mod.issue_menu(title)) is not None:
        return None
    assert scene.zone and scene.ink
    pin = read_pin(detail)
    order = pick.ink_order(f"{seed}|{font_pair}")  # `intro_styles.first_light_ink`'s order
    return {
        "version": pick.INTRO_SCENE_VERSION,
        "seed": seed,
        "look": font_pair,
        "inks": [scene.ink, *(name for name in order if name != scene.ink)],
        "candidates": [
            {
                "voices": list(scene.voices),
                "font_pair": font_pair,
                "entrance": entrance,
                "zones": [scene.zone, *(z for z in scene_mod.ZONES if z != scene.zone)],
                **scene.moves(),
            }
        ],
        "excluded": [],
        "source": "creator",
        **({TREATMENT_PINNED: pin} if pin is not None else {}),
    }


def plain_stamp(seed: str, detail: Mapping[str, Any]) -> dict[str, Any] | None:
    """The stamp for "Just the title" picked from its tile. It names no candidate, so
    `intro_scene_pick.pinned_intro_scene` (and a worker from before KRI-1912) reads no look in
    it. ``None`` without a tile: the plain title is today's."""
    pin = read_pin(detail)
    if pin is None or not isinstance(pin.get("row"), dict):
        return None
    return {
        "version": pick.INTRO_SCENE_VERSION,
        "seed": seed,
        "source": "creator",
        TREATMENT_PINNED: pin,
    }
