"""KRI-1660: the intro looks offered in chat before a Talking video is made.

The chat asks which intro look she wants before generation (`choice_questions._intro_look`), so
the first render already draws her pick. Nothing of her footage is read: there is no face band
before the render, so each look is the editor's own fit ("Try intro styles",
`intro_styles.fit_looks`) placed on the typical speaker, top-band zones only (KRI-1633 F7). The
worker fits the picked look again on her real face (`intro_scene_pick.fit_intro_scene`) and keeps
today's title when it fits nowhere.

Data shape: `fitted_intro_looks(title, seed, language, excluded_fonts)` gives up to `MAX_LOOKS`
`IntroLook`s, memoized because the collector runs several times per turn. A tapped look rides
the server-owned answer as scalars (`IntroLook.detail`, within `ChoiceAnswer.detail`'s limits);
dispatch turns it back into the job's `intro_scene_ask` with `creator_stamp`, so no compile runs
there. The seed (`look_seed`) is the thread, the creator and her title, so every turn offers the
same looks and her tap stays valid until the title changes.

Skia is imported lazily (no Skia at import).
"""

from __future__ import annotations

import functools
import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

import structlog

from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick

log = structlog.get_logger(__name__)

MAX_LOOKS = 3
PLAIN = "plain"
# Long enough that only the title's own hold bounds it, as on a take of usual length.
_TIMELINE_S = 60.0


def look_seed(thread_id: object, user_id: object, title: str) -> str:
    return hashlib.sha256(f"{thread_id}|{user_id}|{title}".encode()).hexdigest()[:16]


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
) -> tuple[IntroLook, ...]:
    """Up to `MAX_LOOKS` looks for ``title`` with distinct font pairs, each compiled and placed
    clean on the typical speaker. Empty on any failure. The rows are shared by every caller:
    copy before changing them."""
    return _fitted(title, seed, language, frozenset(excluded_fonts))


@functools.lru_cache(maxsize=64)
def _fitted(
    title: str, seed: str, language: str | None, excluded: frozenset[str]
) -> tuple[IntroLook, ...]:
    from app.pipeline import intro_styles as styles  # noqa: PLC0415
    from app.pipeline.canvas import PORTRAIT  # noqa: PLC0415
    from app.pipeline.phone_title_look import _HOLD_S  # noqa: PLC0415

    try:
        evidence = styles.Evidence(
            face=scene_mod.__getattr__("TYPICAL_FACE"),
            face_source="typical",
            zones=styles._TOP_BAND_ZONES,
        )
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
            route="talking",
            evidence=evidence,
            canvas=PORTRAIT,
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
    kept = [look for look in looks if not pick.pair_uses_font(look.key, excluded)][:MAX_LOOKS]
    return tuple(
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
        for look in kept
    )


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
    }
