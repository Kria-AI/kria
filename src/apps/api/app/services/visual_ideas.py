"""Kria's own ideas for changing the pictures of a Montage, written after looking at its shots.

This module sends one frame of up to `MAX_SHOTS` shots to a vision model, keeps what it wrote on the
project (``thread.state["visual_ideas"]``) and turns the idea the creator picks into an ask
(`visual_asks.py`), which is made, placed and taken out like one from chat. What a creator types is
one text, the wish. When Kria cannot look, their own words are the request.

Looking is paid from the budget of `transition_ideas.py` (`AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD`,
0 by default) and never orders a clip. The failure list is rows I1 to I11 and V1 to V12 of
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
from sqlalchemy import func, select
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
    MAX_FOR_ONE,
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
from app.models import CreationThread, CreationThreadEvent
from app.services import scene_clips, transitions, visual_asks, visual_previews, visual_stills
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review
from app.services.client_protocol import SPOKEN_CLIP_EDITS_FEATURE, current_client_features
from app.services.intro_ideas import _about
from app.services.scene_placement import Editable
from app.services.transition_ideas import _SAME_LOOK_S, FEATURE, MAX_CALL_USD, _shortened
from app.services.transition_words import ClipUnavailable, words
from app.services.visual_asks import AskRefused, Seat

log = structlog.get_logger(__name__)

STATE_KEY = "visual_ideas"
MAX_KEPT, MAX_PAID_LOOKS, MAX_SHOWN = 24, 15, 6
_VIDEOS, _FROM_OTHERS = 20, 6  # her newest other videos, and how much of their "Not for me"
OFFER_EVENT = "visual_offer"
TIMEOUT_S = 40.0
# A change nobody has the time to see is not worth an idea.
_SHORTEST_S = 0.7
_TILES = 2  # in one picture
_STRIP, _GUTTER = 44, 16


@dataclass(frozen=True)
class _Shot:
    """One clip an idea could be for, as the video shows it now."""

    seat: Seat
    can: tuple[Kind, ...]
    file: transitions._File | None
    number: int  # its place in the video, from 1
    covered: bool  # a clip Kria made already plays over it

    def fits(self, idea: dict[str, Any]) -> bool:
        return idea["kind"] in self.can and idea["footage"] == self.seat.footage


@dataclass(frozen=True)
class _Video:
    edit: Editable
    shots: list[_Shot]
    asked: set[str]
    language: str
    places: dict[str, tuple[int, str]]  # each clip's number and file, also of clips not in `shots`

    def open_to(self, slot_id: str | None) -> list[_Shot]:
        """The shots to have ideas for: the one she picked, or all without a made clip."""
        if slot_id is not None:
            return [shot for shot in self.shots if slot_id in shot.seat.names]
        return [shot for shot in self.shots if not shot.covered]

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

    def seen_as(self, slot_id: str | None = None) -> str:
        """Names what the model could be shown, in the language it would answer in."""
        shots = [[shot.seat.footage, shot.can] for shot in self.open_to(slot_id)]
        named = [str(self.edit.item.id), shots, self.language, PROMPT_VERSION]
        named += [slot_id] if slot_id else []
        return hashlib.sha256(json.dumps(named, sort_keys=True).encode()).hexdigest()


def _video(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Video:
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    if edit.host != "montage" and SPOKEN_CLIP_EDITS_FEATURE not in current_client_features():
        raise AskRefused("ask_not_found")  # this app could not show the clip (row T11)
    base = visual_asks._opened(db, edit)
    plan = edit.job.assembly_plan or {}
    made = scene_clips.scene_sources(base.projected)  # scenes and clips Kria made
    shots, places = [], {}
    for number, (slot_id, media_id) in enumerate(visual_asks.shown_clips(edit, base.projected), 1):
        can, place, covered = [], None, False
        places[slot_id] = (number, media_id)
        if media_id in made:
            continue
        for kind in ("change_clip", "new_clip"):
            try:
                found = visual_asks.find(edit, base.projected, slot_id, kind)
                covered = visual_asks.is_covered(edit, base, found) or covered
            except AskRefused:
                continue
            place = found
            can.append(kind)
        if place is None or visual_asks.covers(place) < _SHORTEST_S:
            continue
        file = transitions._file(db, edit.item, plan, place.media_id)
        shots.append(_Shot(place, tuple(can), file, number, covered))
    asked = {ask["ask_id"] for ask in visual_asks.kept_asks(edit.thread.state)}
    return _Video(edit, shots, asked, thread_reply_language(edit.thread) or "en", places)


# ── What is kept ────────────────────────────────────────────────────────────────


def _kept(thread: CreationThread) -> dict[str, Any]:
    kept = (thread.state or {}).get(STATE_KEY)
    return kept if isinstance(kept, dict) else {"ideas": [], "paid": 0, "looked": []}


def _keep(
    db: Session,
    thread_id: uuid.UUID,
    ideas: list[dict[str, Any]],
    *,
    looked: str | None,
    unopened: dict[str, bool],
) -> dict[str, Any]:
    """``unopened``: of each file that was tried just now, whether it did not open."""
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    kept = _kept(thread)
    thread.state = {
        **(thread.state or {}),
        STATE_KEY: {
            "ideas": [*ideas, *kept["ideas"]][:MAX_KEPT],
            "paid": kept["paid"] + (looked is not None),
            "looked": [*kept["looked"], *([looked] if looked else [])][-MAX_KEPT:],
            "unopened": _unopened(kept, unopened),
        },
    }
    db.commit()
    return _kept(thread)


def _unopened(kept: dict[str, Any], tried: dict[str, bool]) -> list[str]:
    before = [name for name in kept.get("unopened") or [] if name not in tried]
    return [*before, *(name for name, failed in tried.items() if failed)][-MAX_KEPT:]


def _unwanted_elsewhere(db: Session, owner_id: uuid.UUID, thread_id: uuid.UUID) -> list[str]:
    """What she did not want in her other videos, the newest first (row V12)."""
    ideas = CreationThread.state[STATE_KEY]["ideas"]
    rows = db.scalars(
        select(ideas)
        .where(
            CreationThread.creator_id == owner_id,
            CreationThread.id != thread_id,
            ideas.contains([{"unwanted": True}]),
        )
        .order_by(CreationThread.updated_at.desc())
        .limit(_VIDEOS)
    )
    told = [_told(idea) for kept in rows for idea in kept if idea.get("unwanted")]
    return told[:_FROM_OTHERS]


def _new(
    video: _Video, shot: _Shot, kind: Kind, prompt: str, still: str | None, **said: str
) -> dict[str, Any]:
    return {
        **{"id": str(uuid.uuid4()), "item_id": str(video.edit.item.id), "kind": kind},
        **{"slot_id": shot.seat.slot_id, "footage": shot.seat.footage},
        **{"language": video.language, "prompt_version": PROMPT_VERSION},
        **{"prompt": paid_prompt(kind, prompt), "still": still, **said},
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


def _seen(video: _Video, shots: list[_Shot]) -> tuple[list[_Shot], list[Image.Image]]:
    """The shots whose file opens, and their pictures (row I5)."""
    files = {shot.seat.media_id: shot.file for shot in shots}
    opened, drawn = [], []
    with tempfile.TemporaryDirectory(prefix="visual-ideas-") as folder:
        studio = transitions._Studio(files, Path(folder), video.language, looking=True)
        studio.fetch(files)
        for shot in shots:
            try:
                drawn.append(visual_stills.drawn(studio, shot.seat))
            except ClipUnavailable:
                continue
            opened.append(shot)
    return opened, drawn


def _ask(
    video: _Video,
    shots: list[_Shot],
    drawn: list[Image.Image],
    *,
    wish: str,
    earlier: list[str],
    unwanted: list[str],
    attempt: int,
    one_shot: bool,
) -> VisualIdeasOutput | None:
    """One paid look. None: no answer that can be used, for whatever reason. Never tried again."""
    numbered = list(enumerate(drawn, start=1))
    pictures = [_sheet(numbered[at : at + _TILES]) for at in range(0, len(numbered), _TILES)]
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
        unwanted=unwanted[:12],
        one_shot=one_shot,
    )
    prompt = render_visual_prompt(asked)
    item_id = str(video.edit.item.id)
    named = [item_id, prompt, attempt, int(time.time() // _SAME_LOOK_S), video.seen_as()]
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
    return reply


# ── What the creator sees ───────────────────────────────────────────────────────


def _view(video: _Video, idea: dict[str, Any]) -> dict[str, Any]:
    shot = video.shot_of(idea)
    place = shot.seat
    return {
        **{key: idea[key] for key in ("id", "kind", "title", "line", "why", "slot_id")},
        "slot_ids": list(place.names),
        **{"start_s": place.start_s, "covers_s": visual_asks.covers(place)},
        **{"asked": idea["id"] in video.asked, "shot": shot.number},
        "still_url": visual_stills.url(idea.get("still")),
        "preview_url": visual_previews.url(video.edit.thread, idea["id"]),
    }


def ideas(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    wish: str = "",
    another: bool = False,
    slot_id: str | None = None,
) -> dict[str, Any]:
    """Ready ideas for this video, the newest and best first. ``wish`` is what the creator typed:
    the first idea is then theirs. ``slot_id``: only for that shot."""
    video = _video(db, owner_id, item_id)
    wish = clean(wish, MAX_WISH_CHARS)
    kept = _kept(video.edit.thread)
    shots = video.open_to(slot_id)
    here = {shot.seat.slot_id for shot in shots}
    known = [idea for idea in kept["ideas"] if video.shows(idea) and idea["slot_id"] in here]
    found = [idea for idea in known if not idea.get("unwanted")]
    if not shots:
        return _answer(video, "visual_no_shots", [], kept)
    failed, seen_as = None, video.seen_as(slot_id)
    # For a shot she picked she wants a choice, also when the whole video had one idea for it.
    enough = bool(known) if slot_id is None else len(found) >= MAX_FOR_ONE
    if wish or another or (not enough and seen_as not in kept["looked"]):
        thread_id = video.edit.thread.id
        elsewhere = _unwanted_elsewhere(db, owner_id, thread_id)
        written: list[dict[str, Any]] = []
        looked, unopened = None, {}
        if settings.ai_openai_transition_ideas_budget_usd <= 0:
            failed = "ideas_unavailable"
        elif kept["paid"] >= MAX_PAID_LOOKS:
            failed = "ideas_limit"
        else:
            # Read before the transaction ends: the pictures and the model are slow.
            db.expunge_all()
            db.rollback()
            chosen = _chosen(shots, kept["paid"])
            opened, drawn = _seen(video, chosen)
            unopened = {shot.seat.media_id: shot not in opened for shot in chosen}
            told = [_told(idea) for idea in kept["ideas"] if idea.get("unwanted")]
            reply = opened and _ask(
                video,
                opened,
                drawn,
                wish=wish,
                earlier=[] if wish else [_told(idea) for idea in found],
                unwanted=[*told, *elsewhere],
                attempt=kept["paid"],
                one_shot=slot_id is not None,
            )
            if not reply:
                failed = "ideas_unavailable"
            else:
                looked = seen_as
                written = _written(video, owner_id, opened, drawn, reply)
        if wish and not written:
            if LETTERING.search(wish):
                raise AskRefused("ask_no_words")
            db.rollback()
            written, failed = [_from_creator(video, owner_id, shots, wish)], None
        if written or looked or unopened:
            kept = _keep(db, thread_id, written, looked=looked, unopened=unopened)
        found = [*written, *found]
    code = "ideas_limit" if failed == "ideas_limit" else "visual_ideas"
    return _answer(video, code if found else failed or "visual_no_ideas", found, kept)


def kept(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any]:
    """The ideas there are. Looks at nothing."""
    video = _video(db, owner_id, item_id)
    all_kept = _kept(video.edit.thread)
    open_shots = {shot.seat.slot_id for shot in video.open_to(None)}
    found = [
        idea
        for idea in all_kept["ideas"]
        if video.shows(idea) and idea["slot_id"] in open_shots and not idea.get("unwanted")
    ]
    return _answer(video, "visual_ideas" if found else "visual_no_ideas", found, all_kept)


def _told(idea: dict[str, Any]) -> str:
    return f"{idea['title']}: {idea['line']}"


def _written(
    video: _Video,
    owner_id: uuid.UUID,
    shots: list[_Shot],
    drawn: list[Image.Image],
    reply: VisualIdeasOutput,
) -> list[dict[str, Any]]:
    """The model's ideas as they are kept, each with the picture of its shot."""
    stills: dict[int, str | None] = {}
    for idea in reply.ideas:
        at = int(idea.shot_id) - 1
        if at not in stills:
            item_id = video.edit.item.id
            stills[at] = visual_stills.keep(owner_id, item_id, shots[at].seat, drawn[at])
    return [
        _new(
            video,
            shots[int(idea.shot_id) - 1],
            idea.kind,
            idea.prompt,
            stills[int(idea.shot_id) - 1],
            **{"title": idea.title, "line": idea.line, "why": idea.why},
        )
        for idea in reply.ideas
    ]


def _answer(
    video: _Video, code: str, found: list[dict[str, Any]], kept: dict[str, Any]
) -> dict[str, Any]:
    unopened = kept.get("unopened") or []
    return {
        "code": code,
        "message": words(code, video.language),
        "ideas": [_view(video, idea) for idea in found[:MAX_SHOWN]],
        "skipped": [
            {"slot_id": slot_id, "shot": number}
            for slot_id, (number, media_id) in video.places.items()
            if media_id in unopened
        ],
    }


def _from_creator(
    video: _Video, owner_id: uuid.UUID, shots: list[_Shot], wish: str
) -> dict[str, Any]:
    """Nobody looked, so it is for the shot that is seen longest, her own when it can change."""
    shot = max(shots, key=lambda s: ("change_clip" in s.can, visual_asks.covers(s.seat)))
    title = words("own_idea", video.language)
    still = visual_stills.of_shot(owner_id, video.edit.item.id, shot.seat, shot.file)
    said = {"title": title, "line": _shortened(wish), "why": ""}
    return _new(video, shot, shot.can[0], wish, still, **said)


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
    record = visual_asks.record(
        idea_id,
        item_id,
        idea["kind"],
        request,
        idea["prompt"],
        shot.seat,
        line="" if own else idea["line"],
        still=idea.get("still"),
    )
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    if str(idea_id) in ((thread.state or {}).get(visual_asks.STATE_KEY) or {}):
        db.rollback()  # another tap was first
        return
    thread.state = visual_asks.with_record(thread.state, record)
    _post_card(db, thread, item_id, idea_id)
    db.commit()


def _post_card(db: Session, thread: CreationThread, item_id: uuid.UUID, ask_id: uuid.UUID) -> None:
    """Its card in the chat, the one an ask from chat gets (row V8). The thread is locked."""
    last = db.scalar(
        select(func.max(CreationThreadEvent.sequence)).where(
            CreationThreadEvent.thread_id == thread.id
        )
    )
    thread.revision = int(thread.revision) + 1
    db.add(
        CreationThreadEvent(
            thread_id=thread.id,
            sequence=0 if last is None else int(last) + 1,
            revision=thread.revision,
            client_event_id=f"{OFFER_EVENT}:{ask_id}",
            role="assistant",
            event_type=OFFER_EVENT,
            content=None,
            payload={"v": 1, "item_id": str(item_id), "ask_id": str(ask_id)},
        )
    )


def dismiss(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, idea_id: uuid.UUID, *, dismissed: bool
) -> None:
    """ "Not for me", or its Undo (row V6)."""
    edit = visual_asks._open(db, owner_id, item_id, lock=False)
    thread = db.get(CreationThread, edit.thread.id, with_for_update=True, populate_existing=True)
    kept = _kept(thread)
    mine = [
        idea
        for idea in kept["ideas"]
        if idea["id"] == str(idea_id) and idea["item_id"] == str(item_id)
    ]
    if not mine:
        raise AskRefused("idea_gone")
    ideas = [{**idea, "unwanted": dismissed} if idea in mine else idea for idea in kept["ideas"]]
    thread.state = {**(thread.state or {}), STATE_KEY: {**kept, "ideas": ideas}}
    db.commit()
