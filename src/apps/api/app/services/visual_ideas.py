"""Kria's own ideas for changing the pictures of a Montage, written after looking at its shots.

This module sends one frame of up to `MAX_SHOTS` shots to a vision model, keeps what it wrote on the
project (``thread.state["visual_ideas"]``) and turns the idea the creator picks into an ask
(`visual_asks.py`), which is made, placed and taken out like one from chat. What a creator types is
one text, the wish. When Kria cannot look, their own words are the request.

Looking is paid from the budget of `transition_ideas.py` (`AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD`,
0 by default) and never orders a clip. The failure list is rows I1 to I9 of
docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.orm import Session

from app.agents._openai_vision import MAX_IMAGE_BYTES
from app.agents._runtime import RunContext
from app.agents.transition_ideas import (
    LETTERING,
    MAX_WISH_CHARS,
    InvalidReply,
    clean,
)
from app.agents.visual_ideas import (
    MAX_OUTPUT_TOKENS,
    MAX_SHOTS,
    PROMPT_VERSION,
    Kind,
    ShotRef,
    VisualIdeasInput,
    VisualIdeasOutput,
    paid_prompt,
    parse_reply,
    render_visual_prompt,
    response_schema,
)
from app.config import settings
from app.kria.reply_language import thread_reply_language
from app.kria.text_trim import trim_at_word
from app.models import CreationThread
from app.pipeline import boundary_pictures
from app.services import illustrated_intro as intro
from app.services import scene_clips, transitions, visual_asks
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review
from app.services.intro_ideas import _about
from app.services.scene_placement import Editable
from app.services.transition_ideas import _SAME_LOOK_S, FEATURE, MAX_CALL_USD, _shortened
from app.services.transition_words import ClipUnavailable, words
from app.services.visual_asks import AskRefused, Seat

log = structlog.get_logger(__name__)

STATE_KEY = "visual_ideas"
MAX_KEPT, MAX_PAID_LOOKS, MAX_SHOWN = 24, 15, 6
TIMEOUT_S = 40.0
# A change nobody has the time to see is not worth an idea.
_SHORTEST_S = 0.7
_TILES = 2  # in one picture
_SHORT_SIDE = 432
_STRIP, _GUTTER = 44, 16


@dataclass(frozen=True)
class _Shot:
    """One clip an idea could be for, as the video shows it now."""

    seat: Seat
    can: tuple[Kind, ...]
    file: transitions._File | None

    def fits(self, idea: dict[str, Any]) -> bool:
        return idea["kind"] in self.can and idea["footage"] == self.seat.footage


@dataclass(frozen=True)
class _Video:
    edit: Editable
    shots: list[_Shot]
    asked: set[str]
    language: str

    def shot_of(self, idea: dict[str, Any]) -> _Shot | None:
        """The clip this idea was written for, or None once it is gone or shows another thing."""
        if idea["item_id"] != str(self.edit.item.id):
            return None
        return next(
            (s for s in self.shots if s.seat.slot_id == idea["slot_id"] and s.fits(idea)), None
        )

    def shows(self, idea: dict[str, Any]) -> bool:
        return (
            idea["language"] == self.language
            and idea["prompt_version"] == PROMPT_VERSION
            and self.shot_of(idea) is not None
        )

    @property
    def seen_as(self) -> str:
        """Names what the model could be shown, in the language it would answer in."""
        shots = [[shot.seat.footage, shot.can] for shot in self.shots]
        named = [str(self.edit.item.id), shots, self.language, PROMPT_VERSION]
        return hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()


def _video(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Video:
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    base = visual_asks._opened(db, edit)
    plan = edit.job.assembly_plan or {}
    made = scene_clips.scene_sources(base.projected)  # scenes and clips Kria made
    shots = []
    for row in _variant_slots(base.projected, edit.job):
        if str(row.get("media_id")) in made:
            continue
        slot_id, can, place = str(row.get("slot_id")), [], None
        for kind in ("change_clip", "new_clip"):
            try:
                found = visual_asks.seat(edit, base.projected, slot_id, kind)
                if visual_asks._in_the_way(edit, base, found):
                    continue  # a clip she already had made plays there
            except AskRefused:
                continue
            place = found
            can.append(kind)
        if place is None or visual_asks.covers(place) < _SHORTEST_S:
            continue
        file = transitions._file(db, edit.item, plan, place.media_id)
        shots.append(_Shot(place, tuple(can), file))
    asked = {ask["ask_id"] for ask in visual_asks.kept_asks(edit.thread.state)}
    return _Video(edit, shots, asked, thread_reply_language(edit.thread) or "en")


# ── What is kept ────────────────────────────────────────────────────────────────


def _kept(thread: CreationThread) -> dict[str, Any]:
    kept = (thread.state or {}).get(STATE_KEY)
    return kept if isinstance(kept, dict) else {"ideas": [], "paid": 0, "looked": []}


def _keep(
    db: Session, thread_id: uuid.UUID, ideas: list[dict[str, Any]], *, looked: str | None
) -> None:
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    kept = _kept(thread)
    thread.state = {
        **(thread.state or {}),
        STATE_KEY: {
            "ideas": [*ideas, *kept["ideas"]][:MAX_KEPT],
            "paid": kept["paid"] + (looked is not None),
            "looked": [*kept["looked"], *([looked] if looked else [])][-MAX_KEPT:],
        },
    }
    db.commit()


def _new(video: _Video, shot: _Shot, kind: Kind, prompt: str, **said: str) -> dict[str, Any]:
    return {
        **{"id": str(uuid.uuid4()), "item_id": str(video.edit.item.id), "kind": kind},
        **{"slot_id": shot.seat.slot_id, "footage": shot.seat.footage},
        **{"language": video.language, "prompt_version": PROMPT_VERSION},
        **{"prompt": paid_prompt(kind, prompt), **said},
    }


# ── Looking ─────────────────────────────────────────────────────────────────────


def _chosen(shots: list[_Shot], attempt: int) -> list[_Shot]:
    """The shots of one look, spread over the video. The next look starts one further."""
    known = [shot for shot in shots if shot.file is not None]
    if len(known) <= MAX_SHOTS:
        return known
    step = len(known) / MAX_SHOTS
    first = attempt % max(1, int(step))
    return [known[int(n * step) + first] for n in range(MAX_SHOTS)]


def _drawn(studio: transitions._Studio, shot: _Shot) -> Image.Image:
    """The middle of what the change would cover, in the crop the video shows."""
    place = shot.seat
    middle = place.in_s + visual_asks.covers(place) / 2
    [frame] = studio.read(place.media_id, [middle])
    size = boundary_pictures.size_for(intro._CANVAS[place.canvas], _SHORT_SIDE)
    crop = intro._within(place.crop, (frame.shape[1], frame.shape[0]), place.canvas)
    shown = {
        "canvas": size,
        "source_crop": {key: getattr(crop, key) for key in ("x", "y", "width", "height")},
    }
    return Image.fromarray(boundary_pictures.draw(frame, shown, size))


def _sheet(tiles: list[tuple[int, Image.Image]]) -> tuple[bytes, tuple[int, int]]:
    """Up to `_TILES` shots in one picture, each under its number."""
    width, height = tiles[0][1].size
    beside = height > width
    step = (width + _GUTTER, 0) if beside else (0, height + _STRIP)
    last = len(tiles) - 1
    whole = (width + last * step[0], height + _STRIP + last * step[1])
    sheet = Image.new("RGB", whole, "white")
    draw, font = ImageDraw.Draw(sheet), ImageFont.load_default(size=32)
    for n, (number, picture) in enumerate(tiles):
        left, top = n * step[0], n * step[1]
        draw.text((left + 8, top + 2), str(number), fill="black", font=font)
        sheet.paste(picture, (left, top + _STRIP))
    for quality in (82, 70, 58, 46, 30):
        out = io.BytesIO()
        sheet.save(out, format="JPEG", quality=quality)
        if out.tell() <= MAX_IMAGE_BYTES:
            break
    return out.getvalue(), sheet.size


def _seen(video: _Video, shots: list[_Shot]) -> tuple[list[_Shot], list[Any]]:
    """The shots whose file opens, and their pictures (row I5)."""
    files = {shot.seat.media_id: shot.file for shot in shots}
    opened, drawn = [], []
    with tempfile.TemporaryDirectory(prefix="visual-ideas-") as folder:
        studio = transitions._Studio(files, Path(folder), video.language, looking=True)
        studio.fetch(files)
        for shot in shots:
            try:
                drawn.append(_drawn(studio, shot))
            except ClipUnavailable:
                continue
            opened.append(shot)
    numbered = list(enumerate(drawn, start=1))
    sheets = [_sheet(numbered[at : at + _TILES]) for at in range(0, len(numbered), _TILES)]
    return opened, sheets


def _ask(
    video: _Video, shots: list[_Shot], *, wish: str, earlier: list[str], attempt: int
) -> tuple[list[_Shot], VisualIdeasOutput] | None:
    """One paid look. None: no answer that can be used, for whatever reason. Never tried again."""
    shots, pictures = _seen(video, shots)
    if not shots:
        return None
    asked = VisualIdeasInput(
        language=video.language,
        shots=[
            ShotRef(
                shot_id=str(n),
                seconds=round(visual_asks.covers(shot.seat), 1),
                photo=shot.file.photo,
                can=list(shot.can),
            )
            for n, shot in enumerate(shots, start=1)
        ],
        about=_about(video),
        wish=wish,
        earlier=earlier[:12],
    )
    prompt = render_visual_prompt(asked)
    item_id = str(video.edit.item.id)
    named = [item_id, prompt, attempt, int(time.time() // _SAME_LOOK_S), video.seen_as]
    key = hashlib.sha256(json.dumps(named).encode()).hexdigest()
    result = invoke_bounded_media_review(
        MediaReviewRequest(
            prompt=prompt,
            frames=tuple(jpeg for jpeg, _ in pictures),
            frame_dims=tuple(size for _, size in pictures),
            response_schema=response_schema(asked),
            idempotency_key=f"visual_ideas:{key}",
            run_context=RunContext(
                creator_id=str(video.edit.job.user_id),
                plan_item_id=item_id,
                job_id=str(video.edit.job.id),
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
        log.warning("visual_ideas.not_looked", status=result.status, detail=result.detail)
        return None
    try:
        reply = parse_reply(result.raw_text, asked)
    except InvalidReply as exc:
        log.warning("visual_ideas.reply_refused", reason=str(exc))
        return None
    log.info(
        "visual_ideas.looked",
        shots=len(shots),
        ideas=len(reply.ideas),
        usd=result.provenance.settled_usd,
    )
    return shots, reply


# ── What the creator sees ───────────────────────────────────────────────────────


def _view(video: _Video, idea: dict[str, Any]) -> dict[str, Any]:
    place = video.shot_of(idea).seat
    return {
        **{key: idea[key] for key in ("id", "kind", "title", "line", "why", "slot_id")},
        **{"start_s": place.start_s, "covers_s": visual_asks.covers(place)},
        "asked": idea["id"] in video.asked,
    }


def ideas(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    wish: str = "",
    another: bool = False,
) -> dict[str, Any]:
    """Ready ideas for this video, the newest and best first. ``wish`` is what the creator typed:
    the first idea is then theirs."""
    video = _video(db, owner_id, item_id)
    wish = clean(wish, MAX_WISH_CHARS)
    kept = _kept(video.edit.thread)
    found = [idea for idea in kept["ideas"] if video.shows(idea)]
    if not video.shots:
        return _answer(video, "visual_no_shots", [])
    failed = None
    if wish or another or (not found and video.seen_as not in kept["looked"]):
        thread_id = video.edit.thread.id
        written: list[dict[str, Any]] = []
        looked = None
        if settings.ai_openai_transition_ideas_budget_usd <= 0:
            failed = "ideas_unavailable"
        elif kept["paid"] >= MAX_PAID_LOOKS:
            failed = "ideas_limit"
        else:
            told = [] if wish else [f"{idea['title']}: {idea['line']}" for idea in found]
            # Read before the transaction ends: the pictures and the model are slow.
            db.expunge_all()
            db.rollback()
            seen = _ask(
                video,
                _chosen(video.shots, kept["paid"]),
                wish=wish,
                earlier=told,
                attempt=kept["paid"],
            )
            if seen is None:
                failed = "ideas_unavailable"
            else:
                shots, reply = seen
                looked = video.seen_as
                written = [
                    _new(
                        video,
                        shots[int(idea.shot_id) - 1],
                        idea.kind,
                        idea.prompt,
                        **{"title": idea.title, "line": idea.line, "why": idea.why},
                    )
                    for idea in reply.ideas
                ]
        if wish and not written:
            if LETTERING.search(wish):
                raise AskRefused("ask_no_words")
            written, failed = [_from_creator(video, wish)], None
        if written or looked:
            _keep(db, thread_id, written, looked=looked)
        found = [*written, *found]
    code = "ideas_limit" if failed == "ideas_limit" else "visual_ideas"
    return _answer(video, code if found else failed or "visual_no_ideas", found)


def _answer(video: _Video, code: str, found: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "code": code,
        "message": words(code, video.language),
        "ideas": [_view(video, idea) for idea in found[:MAX_SHOWN]],
    }


def _from_creator(video: _Video, wish: str) -> dict[str, Any]:
    """Nobody looked, so it is for the shot that is seen longest, her own when it can change."""
    shot = max(video.shots, key=lambda s: ("change_clip" in s.can, visual_asks.covers(s.seat)))
    title = words("own_idea", video.language)
    return _new(video, shot, shot.can[0], wish, title=title, line=_shortened(wish), why="")


# ── Using one ───────────────────────────────────────────────────────────────────


def ask(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, idea_id: uuid.UUID) -> None:
    """The idea as an ask with the same id. Picking it again changes nothing (row I9), and nothing
    is bought before `visual_asks.make`."""
    video = _video(db, owner_id, item_id)
    if str(idea_id) in video.asked:
        return
    thread_id = video.edit.thread.id
    kept = _kept(video.edit.thread)["ideas"]
    idea = next((idea for idea in kept if idea["id"] == str(idea_id)), None)
    if idea is None:
        raise AskRefused("idea_gone")
    shot = video.shot_of(idea)
    if shot is None:
        raise AskRefused("idea_gone")
    own = idea["title"] == words("own_idea", idea["language"])
    request = trim_at_word(idea["line"] if own else idea["title"], visual_asks.MAX_REQUEST_CHARS)
    record = visual_asks.record(idea_id, item_id, idea["kind"], request, idea["prompt"], shot.seat)
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    thread.state = visual_asks.with_record(thread.state, record)
    db.commit()
