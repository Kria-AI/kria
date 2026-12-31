"""Ideas for a generated transition or loop, written after looking at the shots (KRI-1830).

`transitions.py` and `loops.py` say where an effect may sit, price it and buy it. This module sends
the frames beside the cuts to a vision model, keeps what it wrote on the project
(``thread.state["transition_ideas"]``), and turns the idea the creator taps into one approved order.
What a creator types is one text, the wish. It becomes an idea like any other, and when Kria cannot
look, their own words are the request.

Money: looking is paid from its own budget (`AI_OPENAI_TRANSITION_IDEAS_BUDGET_USD`, 0 by default)
and never orders a clip. The same pictures are looked at once: asking again reads what is kept, and
only `another` or a wish looks again, `MAX_PAID_LOOKS` times a project at most. A clip is bought
only by `make_idea`, for no more than the price the creator was shown.

The failure list is in ``tests/kria/test_transition_ideas_postgres.py``.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import tempfile
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any, ClassVar, Literal

import structlog
from PIL import Image
from sqlalchemy.orm import Session

from app.agents._openai_vision import MAX_IMAGE_BYTES
from app.agents._runtime import RunContext
from app.agents.transition_ideas import (
    LETTERING,
    MAX_LINE_CHARS,
    MAX_OUTPUT_TOKENS,
    MAX_PAIRS,
    MAX_WISH_CHARS,
    PROMPT_VERSION,
    InvalidReply,
    PairRef,
    TransitionIdeasInput,
    TransitionIdeasOutput,
    clean,
    paid_prompt,
    parse_reply,
    render_ideas_prompt,
    response_schema,
)
from app.config import settings
from app.kria.recipes_v2 import EditRecipeV2
from app.models import CreationThread
from app.pipeline import transition_frames
from app.pipeline.phone_cut_effects import FPS, CutBlocked, ResolvedCut
from app.services import cut_effects, effect_groups, loops, transitions
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review
from app.services.cut_effects import Compiled, CutEffectRefused, _Edit
from app.services.effect_routing import HAPPY_WAN_I2V
from app.services.fal_video_jobs import USD_PER_SECOND, find_take
from app.services.transition_words import ClipUnavailable, TransitionRefused, words

log = structlog.get_logger(__name__)

STATE_KEY = "transition_ideas"
FEATURE = "transition_ideas"
# Six pictures and a long answer are a few cents. Anything above this is refused unsent.
MAX_CALL_USD = 0.40
TIMEOUT_S = 45.0
MAX_KEPT_LOOKS = 24
MAX_PAID_LOOKS = 30
# Two seconds around the cut is what the tested requests used. Shorter only where it must be: the
# shots of a fast recap last 0.4 to 1.3 seconds, and there the move plays as a whip.
_PLACES = ((2.0, 0.5), (1.5, 0.5), (1.0, 0.5), (2.0, 0.25), (2.0, 0.75), (0.7, 0.5))
_MOST_RANKED = 12
_HALF_SHORT_SIDE = 432
_GUTTER = 24
# A request sent twice while the first is still looking meets its own reservation, and one that
# died does not lock the pictures for longer than this.
_SAME_LOOK_S = 300

MAX_SHOWN = 6

Kind = Literal["cut", "loop"]
Where = tuple[str, str] | Literal["loop"] | None
"""The two clips of a cut, the end of the video, or None for the whole video."""


@dataclass(frozen=True)
class SuggestedIdea:
    """A `transitions.Request` with the model's own prompt, which the server kept."""

    text: str
    version: ClassVar[str] = "seen/1"

    def prompt(self) -> str:
        return self.text

    def checked(self, _language: str | None) -> SuggestedIdea:
        return self


@dataclass(frozen=True)
class _Shot:
    """One place the model may look at: a cut, or the end and the beginning of the video."""

    kind: Kind
    placement: dict[str, Any]
    cut: ResolvedCut

    @property
    def footage(self) -> list[str]:
        """The two files. An idea outlives a trim, but not another clip in the same slot."""
        return [json.loads(anchor.look)["file"] for anchor in (self.cut.before, self.cut.after)]

    def same_place(self, look: dict[str, Any]) -> bool:
        sides = ("left_slot_id", "right_slot_id")
        return look["kind"] == self.kind and all(
            look["placement"][side] == self.placement[side] for side in sides
        )


# ── What is kept ────────────────────────────────────────────────────────────────


def _kept(thread: CreationThread) -> dict[str, Any]:
    kept = (thread.state or {}).get(STATE_KEY)
    return kept if isinstance(kept, dict) else {"looks": [], "paid": 0}


def _write(db: Session, thread_id: uuid.UUID, change: Any) -> None:
    """``change`` gets the kept record as it is now and returns the next one."""
    thread = db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)
    thread.state = {**(thread.state or {}), STATE_KEY: change(_kept(thread))}
    db.commit()


def _find(edit: _Edit, item_id: uuid.UUID, idea_id: str) -> tuple[dict, dict] | None:
    for look in _kept(edit.open.thread)["looks"]:
        for idea in look["ideas"] if look["item_id"] == str(item_id) else ():
            if idea["id"] == idea_id:
                return look, idea
    return None


def _looks(edit: _Edit, item_id: uuid.UUID, shot: _Shot) -> list[dict[str, Any]]:
    """The looks at exactly these pictures, in the language she reads now, the newest first."""
    return [
        look
        for look in reversed(_kept(edit.open.thread)["looks"])
        if look["item_id"] == str(item_id)
        and shot.same_place(look)
        and look["language"] == (edit.language or "en")
        and look["prompt_version"] == PROMPT_VERSION
        and shot.cut.made_for({"input_sha256": [look["cut"]]})
    ]


# ── Where the model may look ────────────────────────────────────────────────────


def _shot(
    db: Session,
    edit: _Edit,
    compiled: Compiled,
    kind: Kind,
    left_slot_id: str,
    right_slot_id: str,
) -> _Shot:
    """The pictures beside this cut: where its effect sits, or where a new one would. Raises what
    says why it can hold none."""
    sides = {"left_slot_id": left_slot_id, "right_slot_id": right_slot_id}
    own = _effect_on(edit, kind, left_slot_id, right_slot_id)
    taken = [
        state.cut
        for state in compiled.states
        if state.cut and (own is None or state.group_id != own["id"])
    ]
    places = (
        [(own["placement"]["duration_s"], own["placement"].get("balance", 1.0))]
        if own
        else (_PLACES if kind == "cut" else [place for place in _PLACES if place[1] == 0.5])
    )
    blocked: Exception | None = None
    for duration_s, balance in places:
        placement = {"type": kind, **sides, "duration_s": duration_s}
        if kind == "cut":
            placement["balance"] = balance
        try:
            cut = transitions._cut_of(edit, compiled.plain, placement, taken)
            transitions._still(compiled.plain, cut, edit.language)
        except (CutBlocked, TransitionRefused) as exc:
            blocked = blocked or exc
            continue
        for anchor in (cut.before, cut.after):
            transitions.boundary_pictures_supported(anchor, edit.language)
        return _Shot(kind, placement, cut)
    if isinstance(blocked, CutBlocked):
        raise TransitionRefused(blocked.code, edit.language)
    raise blocked


def _effect_on(edit: _Edit, kind: Kind, left_id: str, right_id: str) -> dict[str, Any] | None:
    if kind == "loop":
        return loops.the_loop(edit.groups)
    for group in cut_effects.cut_groups(edit.groups):
        placement = group["placement"]
        if effect_groups.placed(group) == "cut" and (
            placement["left_slot_id"],
            placement["right_slot_id"],
        ) == (left_id, right_id):
            return group
    return None


def _free_cuts(db: Session, edit: _Edit, compiled: Compiled) -> list[_Shot]:
    """Every cut of the video that could hold a transition and has none, in order."""
    found: list[_Shot] = []
    for left_id, right_id in _neighbours(compiled.plain):
        if _effect_on(edit, "cut", left_id, right_id) is not None:
            continue
        try:
            shot = _shot(db, edit, compiled, "cut", left_id, right_id)
            transitions._files(db, edit, (shot.cut.before, shot.cut.after))
        except TransitionRefused:
            continue
        found.append(shot)
    return found[:_MOST_RANKED]


def _shots(db: Session, edit: _Edit, compiled: Compiled, where: Where) -> list[_Shot]:
    if where is None:
        cuts = _free_cuts(db, edit, compiled)
        try:
            return [
                *cuts,
                *([] if loops.the_loop(edit.groups) else _shots(db, edit, compiled, "loop")),
            ]
        except (TransitionRefused, CutEffectRefused):
            return cuts
    if where == "loop":
        shot = _shot(db, edit, compiled, "loop", **loops._sides(edit, compiled.plain))
    else:
        shot = _shot(db, edit, compiled, "cut", *where)
    transitions._files(db, edit, (shot.cut.before, shot.cut.after))
    return [shot]


def _neighbours(plain: EditRecipeV2) -> Iterable[tuple[str, str]]:
    for track in plain.tracks:
        if track.kind == "video":
            clips = sorted(track.clips, key=lambda clip: clip.timeline_start)
            yield from ((left.id, right.id) for left, right in pairwise(clips))


# ── Looking ─────────────────────────────────────────────────────────────────────


def _side_by_side(before: Any, after: Any) -> tuple[bytes, tuple[int, int]]:
    """What the model sees of one cut: the last frame on the left, the first one on the right."""
    left, right = Image.fromarray(before), Image.fromarray(after)
    both = Image.new("RGB", (left.width + _GUTTER + right.width, left.height), "white")
    both.paste(left, (0, 0))
    both.paste(right, (left.width + _GUTTER, 0))
    for quality in (82, 70, 58, 46, 30):
        out = io.BytesIO()
        both.save(out, format="JPEG", quality=quality)
        if out.tell() <= MAX_IMAGE_BYTES:
            break
    return out.getvalue(), both.size


def _ask(
    shots: list[_Shot],
    pictures: list[tuple[bytes, tuple[int, int]]],
    *,
    language: str,
    wish: str,
    earlier: list[str],
    attempt: int,
    ctx: RunContext,
) -> TransitionIdeasOutput | None:
    """One paid look. None: no answer that can be used, for whatever reason. Never tried again."""
    asked = TransitionIdeasInput(
        language=language,
        pairs=[PairRef(pair_id=f"p{n}", kind=shot.kind) for n, shot in enumerate(shots)],
        wish=wish,
        earlier=earlier[-12:],
        seconds=max(_seconds(shot.cut) for shot in shots),
    )
    prompt = render_ideas_prompt(asked)
    named = [ctx.plan_item_id, prompt, attempt, int(time.time() // _SAME_LOOK_S)]
    named += [shot.cut.digest for shot in shots]
    result = invoke_bounded_media_review(
        MediaReviewRequest(
            prompt=prompt,
            frames=tuple(jpeg for jpeg, _ in pictures),
            frame_dims=tuple(size for _, size in pictures),
            response_schema=response_schema(asked),
            idempotency_key=f"{FEATURE}:{hashlib.sha256(json.dumps(named).encode()).hexdigest()}",
            run_context=ctx,
            max_usd=MAX_CALL_USD,
            prompt_version=PROMPT_VERSION,
            timeout_s=TIMEOUT_S,
            feature=FEATURE,
            capability=FEATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    )
    if result.status != "ok" or result.raw_text is None:
        log.warning("transition_ideas.not_looked", status=result.status, detail=result.detail)
        return None
    try:
        reply = parse_reply(result.raw_text, asked)
    except InvalidReply as exc:
        log.warning("transition_ideas.reply_refused", reason=str(exc))
        return None
    log.info(
        "transition_ideas.looked",
        cuts=len(shots),
        connected=sum(pair.connects for pair in reply.pairs),
        ideas=len(reply.ideas),
        usd=result.provenance.settled_usd,
    )
    return reply


def _look(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    edit: _Edit,
    shots: list[_Shot],
    *,
    wish: str,
    earlier: list[str],
) -> str | None:
    """Looks at ``shots`` once and keeps the answer. The code when it could not. Ends the
    transaction: the pictures and the model are slow."""
    if settings.ai_openai_transition_ideas_budget_usd <= 0:
        return "ideas_unavailable"
    paid = _kept(edit.open.thread)["paid"]
    if paid >= MAX_PAID_LOOKS:
        return "ideas_limit"
    files = transitions._files(db, edit, [a for s in shots for a in (s.cut.before, s.cut.after)])
    thread_id, language = edit.open.thread.id, edit.language
    ctx = RunContext(
        creator_id=str(owner_id), plan_item_id=str(item_id), job_id=str(edit.open.job.id)
    )
    db.rollback()
    with tempfile.TemporaryDirectory(prefix="transition-") as folder:
        studio = transitions._Studio(files, Path(folder), language, looking=True)
        shots, frames = _worth_a_look(studio, shots)  # raises only when no cut is left
    pictures = [_side_by_side(*pair) for pair in frames]
    reply = _ask(
        shots,
        pictures,
        language=language or "en",
        wish=wish,
        earlier=earlier,
        attempt=paid,
        ctx=ctx,
    )
    if reply is None:
        return "ideas_unavailable"
    judged = {pair.pair_id: pair for pair in reply.pairs}
    looks = [
        _record(
            item_id,
            shot,
            language,
            connects=judged[f"p{n}"].connects,
            why=judged[f"p{n}"].why,
            ideas=[
                _new(rank, written.title, written.line, written.prompt)
                for rank, written in enumerate(reply.ideas)
                if written.pair_id == f"p{n}"
            ],
        )
        for n, shot in enumerate(shots)
    ]
    _keep(db, thread_id, looks, paid=1)
    return None


def _new(rank: int, title: str, line: str, move: str) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "rank": rank,
        "title": title,
        "line": line,
        "prompt": paid_prompt(move),
    }


def _record(item_id: uuid.UUID, shot: _Shot, language: str | None, **found: Any) -> dict[str, Any]:
    return {
        "item_id": str(item_id),
        "kind": shot.kind,
        "placement": shot.placement,
        "cut": shot.cut.digest,
        "footage": shot.footage,
        "language": language or "en",
        "prompt_version": PROMPT_VERSION,
        **found,
    }


def _keep(db: Session, thread_id: uuid.UUID, looks: list[dict], *, paid: int) -> None:
    """One answer: its looks share a number, so its best idea stays first across the cuts."""

    def change(kept: dict[str, Any]) -> dict[str, Any]:
        number = kept.get("number", 0) + 1
        added = [{**look, "number": number} for look in looks]
        return {
            "looks": [*kept["looks"], *added][-MAX_KEPT_LOOKS:],
            "paid": kept["paid"] + paid,
            "number": number,
        }

    _write(db, thread_id, change)


def _worth_a_look(
    studio: transitions._Studio, shots: list[_Shot]
) -> tuple[list[_Shot], list[tuple[Any, Any]]]:
    """`_best_pictures` without the cuts beside a clip that cannot be read."""
    while True:
        try:
            return _best_pictures(studio, shots)
        except ClipUnavailable as exc:
            shots = [
                shot
                for shot in shots
                if exc.media_id not in (shot.cut.before.media_id, shot.cut.after.media_id)
            ]
            if not shots:
                raise


def _best_pictures(
    studio: transitions._Studio, shots: list[_Shot]
) -> tuple[list[_Shot], list[tuple[Any, Any]]]:
    """The cuts sent, in the order of the video. More than fit in one look are sorted by what
    their pixels share. Every file is read once: opening a photo takes most of the time."""
    places = [(anchor, 0.0) for shot in shots for anchor in (shot.cut.before, shot.cut.after)]
    if len(shots) > MAX_PAIRS:
        near = transitions._NEIGHBOUR_S
        beside = [
            (anchor, shift)
            for shot in shots
            for anchor, shift in ((shot.cut.before, -near), (shot.cut.after, near))
        ]
        frames = studio.draw(places + beside, _HALF_SHORT_SIDE)
        drawn, moved = frames[: len(places)], frames[len(places) :]
        scores = [
            transition_frames.connection(*drawn[n * 2 : n * 2 + 2], *moved[n * 2 : n * 2 + 2])
            for n in range(len(shots))
        ]
        best = sorted(
            range(len(shots)), key=lambda n: (scores[n].connects, scores[n].score), reverse=True
        )
        sent = sorted(best[:MAX_PAIRS])
        return [shots[n] for n in sent], [(drawn[n * 2], drawn[n * 2 + 1]) for n in sent]
    drawn = studio.draw(places, _HALF_SHORT_SIDE)
    return shots, list(zip(drawn[::2], drawn[1::2], strict=True))


# ── What the creator sees ───────────────────────────────────────────────────────


def _seconds(cut: ResolvedCut) -> int:
    return max(transitions.SHORTEST_PAID_S, math.ceil(cut.frames / FPS))


def _view(shot: _Shot, idea: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: idea[key] for key in ("id", "title", "line")},
        "kind": shot.kind,
        "left_slot_id": shot.placement["left_slot_id"],
        "right_slot_id": shot.placement["right_slot_id"],
        **transitions._window(shot.cut),
        "seconds": _seconds(shot.cut),
        "estimate_usd": str(_price(shot.cut)),
    }


def _price(cut: ResolvedCut) -> Decimal:
    return USD_PER_SECOND[HAPPY_WAN_I2V]["720p"] * _seconds(cut)


def ideas(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    where: Where = None,
    wish: str = "",
    another: bool = False,
    supported: bool,
) -> dict[str, Any]:
    """Ready ideas for the video or for one cut, the newest and best first. ``wish`` is what the
    creator typed: the first idea is then theirs."""
    edit = transitions._open(db, owner_id, item_id, supported=supported)
    language = edit.language
    wish = clean(wish, MAX_WISH_CHARS)
    if LETTERING.search(wish):
        raise TransitionRefused("idea_asks_for_words", language)
    shots = _shots(db, edit, edit.dry_save(edit.groups), where)
    if not shots:
        return _answer("no_cuts", language, [])
    if transitions.buying_closed():
        return _answer("ideas_unavailable", language, [])
    seen = [_looks(edit, item_id, shot) for shot in shots]
    # Of more cuts than one look holds, the rest were passed over for what their pixels share.
    unseen = [shot for shot, looks in zip(shots, seen, strict=True) if not looks]
    if len(shots) - len(unseen) >= MAX_PAIRS:
        unseen = []
    if where is not None and not any(look["ideas"] or not look["connects"] for look in seen[0]):
        unseen = shots  # a look at the whole video writes ideas for its best cuts only
    failed = None
    if unseen or another or wish:
        thread_id, before = edit.open.thread.id, _kept(edit.open.thread).get("number", 0)
        try:
            failed = _look(
                db,
                owner_id,
                item_id,
                edit,
                shots if another or wish else unseen,
                wish=wish,
                earlier=[] if wish else _told(seen),
            )
        except ClipUnavailable as exc:
            if where is not None or wish:
                raise
            failed = exc.code  # the ideas the other cuts already have still show
        if wish and not _wrote(db, thread_id, before):
            own = _new(0, words("own_idea", language), _shortened(wish), wish)
            best = _record(item_id, shots[0], language, connects=True, why="", ideas=[own])
            _keep(db, thread_id, [best], paid=0)
            failed = None
        edit = transitions._open(db, owner_id, item_id, supported=supported)
        seen = [_looks(edit, item_id, shot) for shot in shots]
    found = [
        (-look["number"], idea["rank"], n, _view(shot, idea))
        for n, (shot, looks) in enumerate(zip(shots, seen, strict=True))
        for look in looks
        for idea in look["ideas"]
    ]
    shown = [view for *_, view in sorted(found, key=lambda row: row[:3])][:MAX_SHOWN]
    if shown:
        return _answer("ideas_limit" if failed == "ideas_limit" else "ideas", language, shown)
    answer = _answer(failed or "no_ideas", language, [])
    if where is not None and not failed and seen[0] and seen[0][0]["why"]:
        answer["message"] = seen[0][0]["why"]
    return answer


def _wrote(db: Session, thread_id: uuid.UUID, before: int) -> bool:
    thread = db.get(CreationThread, thread_id, populate_existing=True)
    return any(look["ideas"] for look in _kept(thread)["looks"] if look["number"] > before)


def _shortened(wish: str) -> str:
    return wish if len(wish) <= MAX_LINE_CHARS else wish[: MAX_LINE_CHARS - 1].rstrip() + "…"


def _answer(code: str, language: str | None, shown: list[dict[str, Any]]) -> dict[str, Any]:
    return {"code": code, "message": words(code, language), "ideas": shown}


def _told(seen: Iterable[list[dict[str, Any]]]) -> list[str]:
    return [
        f"{idea['title']}: {idea['line']}"
        for looks in seen
        for look in looks
        for idea in look["ideas"]
    ]


# ── Using one ───────────────────────────────────────────────────────────────────


def make_idea(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    idea_id: str,
    *,
    tap: str,
    estimate_usd: str,
    supported: bool,
) -> dict[str, Any]:
    """One tap on an idea and its price: puts the effect on the cut and orders one version. The
    normal cut keeps playing. ``tap`` names the tap, so sending it again finds what it ordered."""
    edit = transitions._open(db, owner_id, item_id, supported=supported)
    language = edit.language
    found = _find(edit, item_id, idea_id)
    if found is None:
        raise TransitionRefused("idea_gone", language)
    look, idea = found
    kind = look["kind"]
    if transitions.buying_closed(transitions.EFFECT_IDS if kind == "cut" else loops.EFFECT_IDS):
        raise TransitionRefused("unavailable", language)
    ordered = idea.get("ordered") or {}
    if ordered.get("tap") == tap:
        if find_take(db, owner_id=owner_id, take_key=ordered["digest"]) is not None:
            return {"kind": kind, "group_id": ordered["group_id"]}
    sides = (look["placement"]["left_slot_id"], look["placement"]["right_slot_id"])
    where: Where = "loop" if kind == "loop" else sides
    [shot] = _shots(db, edit, edit.dry_save(edit.groups), where)
    if not shot.same_place(look) or shot.footage != look["footage"]:
        raise TransitionRefused("idea_gone", language)
    if _price(shot.cut) > _shown(estimate_usd):
        raise TransitionRefused("quote_changed", language)  # before anything is placed
    thread_id = edit.open.thread.id
    group = _effect_on(edit, kind, *sides)
    db.rollback()
    if group is None:
        placed = {key: value for key, value in shot.placement.items() if key != "type"}
        if kind == "cut":
            added = cut_effects.add_cut_effect(db, owner_id, item_id, **placed, supported=supported)
        else:
            length = placed["duration_s"]
            added = loops.put_loop(db, owner_id, item_id, duration_s=length, supported=supported)
        if added == "busy":
            raise TransitionRefused("busy", language)
        edit = transitions._open(db, owner_id, item_id, supported=supported)
        group = _effect_on(edit, kind, *sides)
        db.rollback()
    group_id = group["id"]
    request = SuggestedIdea(idea["prompt"])
    offer = transitions.quote_transition(
        db, owner_id, item_id, group_id=group_id, idea=request, supported=supported
    )
    if offer.reuse_take_id is None:
        if offer.estimate_usd > _shown(estimate_usd):
            raise TransitionRefused("quote_changed", language)
        _note(db, thread_id, idea_id, {"tap": tap, "digest": offer.digest, "group_id": group_id})
        transitions.approve_transition(
            db,
            owner_id,
            item_id,
            group_id=group_id,
            idea=request,
            digest=offer.digest,
            supported=supported,
        )
    return {"kind": kind, "group_id": group_id}


def _note(db: Session, thread_id: uuid.UUID, idea_id: str, order: dict[str, str]) -> None:
    def change(kept: dict[str, Any]) -> dict[str, Any]:
        looks = [
            {
                **look,
                "ideas": [
                    {**idea, "ordered": order} if idea["id"] == idea_id else idea
                    for idea in look["ideas"]
                ],
            }
            for look in kept["looks"]
        ]
        return {**kept, "looks": looks}

    _write(db, thread_id, change)


def _shown(estimate_usd: str) -> Decimal:
    try:
        shown = Decimal(estimate_usd)
    except InvalidOperation:
        return Decimal(0)
    return shown if shown.is_finite() else Decimal(0)
