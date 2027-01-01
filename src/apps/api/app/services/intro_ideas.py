"""Ideas for the illustrated opening, written after looking at the creator's footage (KRI-1828).

`illustrated_intro.py` cuts the two frames, prices the clip, buys it and places it. This module
sends frames of the footage to a vision model, keeps what it wrote on the project
(``thread.state["intro_ideas"]``), and turns the idea the creator taps into one approved order.
What a creator types is one text, the wish. When Kria cannot look, their own words are the request.

Looking is paid from the budget of `transition_ideas.py` (`AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD`,
0 by default) and never orders a clip. The failure list is in
``tests/kria/test_intro_ideas_postgres.py``.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import structlog
from PIL import Image
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.agents.intro_ideas import (
    MAX_OUTPUT_TOKENS,
    MAX_PICTURES,
    MAX_WORDS_CHARS,
    PROMPT_VERSION,
    IntroIdeasInput,
    IntroIdeasOutput,
    parse_reply,
    render_intro_prompt,
    response_schema,
)
from app.agents.transition_ideas import LETTERING, MAX_WISH_CHARS, InvalidReply, clean, paid_prompt
from app.config import settings
from app.kria.reply_language import thread_reply_language
from app.models import CreationThread
from app.services import illustrated_intro as intro
from app.services import scene_clips
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review
from app.services.effect_group_takes import GroupRefused
from app.services.effect_routing import HAPPY_WAN_I2V
from app.services.fal_video_jobs import USD_PER_SECOND
from app.services.scene_placement import Editable
from app.services.transition_ideas import (
    _SAME_LOOK_S,
    FEATURE,
    MAX_CALL_USD,
    MAX_SHOWN,
    TIMEOUT_S,
    SuggestedIdea,
    _shortened,
    _shown,
    _side_by_side,
)
from app.services.transition_words import words

log = structlog.get_logger(__name__)

STATE_KEY = "intro_ideas"
MAX_KEPT, MAX_PAID_LOOKS = 24, 15
_PICTURE_HEIGHT = 768


@dataclass(frozen=True)
class _Scene:
    """What the model may look at: moments of the video's own clips, and the frame it opens on."""

    edit: Editable
    canvas: str
    opening: intro._Anchor
    placement: intro.Placement
    moments: list[tuple[str, float]]
    files: dict[str, Any]
    language: str

    def holds(self, idea: dict[str, Any]) -> bool:
        """Written for the shot the video still opens on, from a clip that is still there."""
        return (
            idea["item_id"] == str(self.edit.item.id)
            and idea["opening"] == self.opening.media_id
            and idea["start"]["media_id"] in self.files
        )

    def shows(self, idea: dict[str, Any]) -> bool:
        return (
            self.holds(idea)
            and idea["language"] == self.language
            and idea["prompt_version"] == PROMPT_VERSION
        )


def _scene(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Scene:
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    intro._may_buy(owner_id)
    edit = intro._montage(db, owner_id, item_id, lock=False)
    shown = intro._projected(db, edit)
    # Before the first clip it hides nothing. Over it when something could not move along.
    placement: intro.Placement = "cover" if scene_clips.blocked_lanes(edit.job, shown) else "insert"
    opening = intro._ends_on(edit.job, shown, placement)
    made = scene_clips.scene_sources(shown)
    rows = [
        row
        for row in _variant_slots(shown, edit.job)
        if not row.get("removed")
        and row.get("media_kind") in (None, "video")
        and str(row.get("media_id")) not in made
    ]
    moments = _moments(rows)
    files = intro._proxies(edit, {opening.media_id, *(media_id for media_id, _ in moments)})
    language = thread_reply_language(edit.thread) or "en"
    return _Scene(edit, intro._canvas(edit), opening, placement, moments, files, language)


def _moments(rows: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Up to six moments the video shows, spread over it. Each is the middle of a shot, and with
    few shots also an early and a late one."""
    found: list[tuple[str, float]] = []
    for part in (0.5, 0.2, 0.8):
        for row in rows:
            played = float(row["duration_s"]) * float(row.get("playback_rate") or 1.0)
            found.append((str(row["media_id"]), round(float(row["in_s"]) + part * played, 3)))
        if len(found) >= MAX_PICTURES:
            break
    if len(rows) <= MAX_PICTURES:
        return found[:MAX_PICTURES]
    step = (len(rows) - 1) / (MAX_PICTURES - 1)
    return [found[round(n * step)] for n in range(MAX_PICTURES)]


# ── What is kept ────────────────────────────────────────────────────────────────


def _kept(thread: CreationThread) -> dict[str, Any]:
    kept = (thread.state or {}).get(STATE_KEY)
    return kept if isinstance(kept, dict) else {"ideas": [], "paid": 0, "looked": []}


def _write(db: Session, thread_id: uuid.UUID, change: Any) -> None:
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    thread.state = {**(thread.state or {}), STATE_KEY: change(_kept(thread))}
    db.commit()


def _keep(
    db: Session, thread_id: uuid.UUID, ideas: list[dict[str, Any]], *, looked: str | None
) -> None:
    def change(kept: dict[str, Any]) -> dict[str, Any]:
        return {
            "ideas": [*ideas, *kept["ideas"]][:MAX_KEPT],
            "paid": kept["paid"] + (looked is not None),
            "looked": [*kept["looked"], *([looked] if looked else [])][-MAX_KEPT:],
        }

    _write(db, thread_id, change)


def _new(scene: _Scene, shot: intro.Shot, **said: Any) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "item_id": str(scene.edit.item.id),
        "opening": scene.opening.media_id,
        "language": scene.language,
        "prompt_version": PROMPT_VERSION,
        "start": asdict(shot),
        **said,
    }


# ── Looking ─────────────────────────────────────────────────────────────────────


def _frame(path: Path, at_s: float) -> Image.Image:
    """One upright picture of a stored clip."""
    command = ["ffmpeg", "-v", "error", "-ss", f"{at_s:.3f}", "-i", str(path), "-frames:v", "1"]
    command += ["-f", "image2pipe", "-c:v", "png", "-"]
    try:
        made = subprocess.run(command, capture_output=True, timeout=30, check=True).stdout
        return Image.open(io.BytesIO(made)).convert("RGB")
    except (subprocess.SubprocessError, OSError) as exc:
        raise GroupRefused("intro_frame_unusable") from exc


def _tall(picture: Image.Image) -> Image.Image:
    width = max(1, round(picture.width * _PICTURE_HEIGHT / picture.height))
    return picture.resize((width, _PICTURE_HEIGHT))


def _pictures(scene: _Scene) -> list[tuple[bytes, tuple[int, int]]]:
    """Each moment whole on the left, and on the right the frame the video opens on, as it shows."""
    with tempfile.TemporaryDirectory(prefix="intro-ideas-") as folder:
        local = {}
        for index, (media_id, binding) in enumerate(sorted(scene.files.items())):
            local[media_id] = path = Path(folder) / f"{index}.mp4"
            storage.download_generation_to_file(
                binding.proxy_path, str(path), generation=binding.generation
            )
        end = _frame(local[scene.opening.media_id], scene.opening.source_s)
        window = intro._within(scene.opening.crop, end.size, scene.canvas)
        left, top = window.x * end.width, window.y * end.height
        right, bottom = left + window.width * end.width, top + window.height * end.height
        shown = end.crop((round(left), round(top), round(right), round(bottom)))
        opens = np.asarray(_tall(shown))
        return [
            _side_by_side(np.asarray(_tall(_frame(local[media_id], at))), opens)
            for media_id, at in scene.moments
        ]


_UNNAMED = "Untitled video"  # the name every new video gets


def _about(scene: Any) -> list[str]:
    item = scene.edit.item
    known = (scene.edit.thread.title, item.theme, item.idea)
    said = dict.fromkeys(clean(str(text), 300) for text in known if text)
    return [text for text in said if text and text != _UNNAMED]


def _own_title(scene: Any) -> str | None:
    title = scene.edit.thread.title
    return None if title == _UNNAMED else title


def _ask(scene: _Scene, *, wish: str, earlier: list[str], attempt: int) -> IntroIdeasOutput | None:
    """One paid look. None: no answer that can be used, for whatever reason. Never tried again."""
    asked = IntroIdeasInput(
        language=scene.language,
        pictures=[f"p{n}" for n in range(len(scene.moments))],
        about=_about(scene),
        wish=wish,
        earlier=earlier[:12],
    )
    pictures = _pictures(scene)
    prompt = render_intro_prompt(asked)
    item_id = str(scene.edit.item.id)
    named = [item_id, prompt, attempt, int(time.time() // _SAME_LOOK_S), _seen_as(scene)]
    result = invoke_bounded_media_review(
        MediaReviewRequest(
            prompt=prompt,
            frames=tuple(jpeg for jpeg, _ in pictures),
            frame_dims=tuple(size for _, size in pictures),
            response_schema=response_schema(asked),
            idempotency_key=f"intro_ideas:{hashlib.sha256(json.dumps(named).encode()).hexdigest()}",
            run_context=RunContext(
                creator_id=str(scene.edit.job.user_id),
                plan_item_id=item_id,
                job_id=str(scene.edit.job.id),
            ),
            max_usd=MAX_CALL_USD,
            prompt_version=PROMPT_VERSION,
            timeout_s=TIMEOUT_S,
            feature=FEATURE,
            capability=FEATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    )
    if result.status != "ok" or result.raw_text is None:
        log.warning("intro_ideas.not_looked", status=result.status, detail=result.detail)
        return None
    try:
        reply = parse_reply(result.raw_text, asked)
    except InvalidReply as exc:
        log.warning("intro_ideas.reply_refused", reason=str(exc))
        return None
    log.info("intro_ideas.looked", ideas=len(reply.ideas), usd=result.provenance.settled_usd)
    return reply


def _seen_as(scene: _Scene) -> str:
    """Names what the model would be shown, in the language it would answer in."""
    named = [scene.moments, asdict(scene.opening), scene.canvas, scene.language, PROMPT_VERSION]
    return hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()


# ── What the creator sees ───────────────────────────────────────────────────────


def _price() -> Decimal:
    return USD_PER_SECOND[HAPPY_WAN_I2V]["720p"] * intro.SECONDS


def _view(idea: dict[str, Any]) -> dict[str, Any]:
    said = idea["words"][idea["language"]]
    return {
        **{key: idea[key] for key in ("id", "name", "line", "start")},
        "title": said["title"],
        "subtitle": said.get("subtitle", ""),
        "seconds": intro.SECONDS,
        "estimate_usd": str(_price()),
    }


def ideas(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    wish: str = "",
    another: bool = False,
) -> dict[str, Any]:
    """Ready ideas for the opening, the newest and best first. ``wish`` is what the creator typed:
    the first idea is then theirs."""
    scene = _scene(db, owner_id, item_id)
    wish = clean(wish, MAX_WISH_CHARS)
    kept = _kept(scene.edit.thread)
    found = [idea for idea in kept["ideas"] if scene.shows(idea)]
    failed = None
    if wish or another or (not found and _seen_as(scene) not in kept["looked"]):
        thread_id = scene.edit.thread.id
        written: list[dict[str, Any]] = []
        looked = None
        if settings.ai_openai_transition_ideas_budget_usd <= 0:
            failed = "ideas_unavailable"
        elif kept["paid"] >= MAX_PAID_LOOKS:
            failed = "ideas_limit"
        else:
            told = [] if wish else [f"{idea['name']}: {idea['line']}" for idea in found]
            # Read before the transaction ends: the pictures and the model are slow.
            db.expunge_all()
            db.rollback()
            reply = _ask(scene, wish=wish, earlier=told, attempt=kept["paid"])
            if reply is None:
                failed = "ideas_unavailable"
            else:
                looked = _seen_as(scene)
                written = [_from_model(scene, idea) for idea in reply.ideas]
        if wish and not written:
            if LETTERING.search(wish):
                raise GroupRefused("intro_idea_asks_for_words")
            written, failed = [_from_creator(scene, wish)], None
        if written or looked:
            _keep(db, thread_id, written, looked=looked)
        found = [*written, *found]
    if found:
        code = "ideas_limit" if failed == "ideas_limit" else "intro_ideas"
    else:
        code = failed or "intro_no_ideas"
    return {
        "code": code,
        "message": words(code, scene.language),
        "ideas": [_view(idea) for idea in found[:MAX_SHOWN]],
    }


def _from_model(scene: _Scene, idea: Any) -> dict[str, Any]:
    media_id, at_s = scene.moments[int(idea.picture_id[1:])]
    said = {"title": idea.title, **({"subtitle": idea.subtitle} if idea.subtitle else {})}
    return _new(
        scene,
        intro.Shot(media_id, at_s, idea.zoom, idea.center_x, idea.center_y),
        name=idea.name,
        line=idea.line,
        prompt=paid_prompt(idea.prompt),
        words={scene.language: said},
    )


def _from_creator(scene: _Scene, wish: str) -> dict[str, Any]:
    """Nobody looked, so it starts on a shot from the middle of the video, whole."""
    media_id, at_s = scene.moments[len(scene.moments) // 2]
    title = _own_title(scene) or words("intro_title", scene.language)
    return _new(
        scene,
        intro.Shot(media_id, at_s),
        name=words("own_idea", scene.language),
        line=_shortened(wish),
        prompt=paid_prompt(wish),
        words={scene.language: {"title": clean(title, MAX_WORDS_CHARS)}},
    )


# ── Using one ───────────────────────────────────────────────────────────────────


def make_idea(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    idea_id: str,
    *,
    tap: str,
    estimate_usd: str,
) -> dict[str, Any]:
    """One tap on an idea and its price orders its clip. The video does not change: `place` adds
    the finished clip with the words this returns. ``tap`` names the tap, so sending it again finds
    what it ordered, and another tap finds a clip that is still being made."""
    scene = _scene(db, owner_id, item_id)
    kept = _kept(scene.edit.thread)["ideas"]
    idea = next((idea for idea in kept if idea["id"] == idea_id), None)
    if idea is None or not scene.holds(idea):
        raise GroupRefused("intro_idea_gone")
    thread_id, placement = scene.edit.thread.id, scene.placement
    ordered = idea.get("ordered") or {}
    if ordered.get("take_id"):
        take_id = uuid.UUID(ordered["take_id"])
        state = intro.take_state(db, owner_id, item_id, take_id)
        if ordered["tap"] == tap or state == "making":
            return _made(idea, take_id, state, ordered["placement"])
    if _price() > _shown(estimate_usd):
        raise GroupRefused("intro_quote_changed")
    asked = {
        "placement": placement,
        "start": intro.Shot(**idea["start"]),
        "look": SuggestedIdea(idea["prompt"]),
    }
    offer = intro.quote(db, owner_id, item_id, **asked)
    if offer.take_id is not None:
        return _made(idea, offer.take_id, "ready", placement)
    if Decimal(str(offer.estimate_usd)) > _shown(estimate_usd):
        raise GroupRefused("intro_quote_changed")
    same = ordered.get("tap") == tap and ordered.get("digest") == offer.approved_digest
    note = {
        "tap": tap,
        "digest": offer.approved_digest,
        "attempt": ordered["attempt"] if same else offer.attempt,
        "placement": placement,
    }
    _note(db, thread_id, idea_id, note)
    take_id = intro.order(
        db,
        owner_id,
        item_id,
        **asked,
        version=offer.version,
        attempt=note["attempt"],
        approved_digest=offer.approved_digest,
    )
    _note(db, thread_id, idea_id, {**note, "take_id": str(take_id)})
    state = intro.take_state(db, owner_id, item_id, take_id)
    return _made(idea, take_id, state, placement)


def _made(
    idea: dict[str, Any], take_id: uuid.UUID, state: str, placement: intro.Placement
) -> dict[str, Any]:
    return {
        **{"take_id": take_id, "state": state, "placement": placement},
        **{"locale": idea["language"], "words": idea["words"]},
    }


def _note(db: Session, thread_id: uuid.UUID, idea_id: str, order: dict[str, Any]) -> None:
    def change(kept: dict[str, Any]) -> dict[str, Any]:
        ideas = [
            {**idea, "ordered": order} if idea["id"] == idea_id else idea for idea in kept["ideas"]
        ]
        return {**kept, "ideas": ideas}

    _write(db, thread_id, change)
