"""A visual joke for a figurative phrase, from idea to approval (KRI-1826).

An idea is one nonliteral object and one action. The creator approves or edits it before anything is
priced, and the prompt that is bought is built from the approved fields alone. Ideas are kept on the
project (``thread.state["cutaway_ideas"]``); the clip an idea becomes is an ordinary cutaway.
"""

from __future__ import annotations

import uuid
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from app.agents.punchline_idea import MAX_FIELD_CHARS, allowed, joke_prompt, write_idea
from app.models import CreationThread, SoundEffect
from app.services import cutaways, punchline, scene_placement
from app.services.cutaways import CutawayRefused, idea_records
from app.services.generated_media import owned_item
from app.services.scene_placement import BUSY, PlacementRefused

MAX_IDEAS = 20
_AROUND = 25  # words each side of the phrase the writer reads


def list_ideas(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict[str, Any]]:
    owned_item(db, owner_id, item_id)
    try:
        scene = cutaways._scene(db, owner_id, item_id)
    except CutawayRefused:
        return []
    return [_view(scene, i) for i in scene.ideas.values() if i["item_id"] == str(item_id)]


def _view(scene: Any, idea: dict[str, Any]) -> dict[str, Any]:
    where = scene.room(idea)
    allowed_here = where.reason is None
    return {
        **{
            key: idea[key]
            for key in ("idea_id", "quote", "object", "action", "status", "by", "basis")
        },
        "cutaway_id": idea["cutaway_id"],
        "said_at_s": idea["said_at_s"],
        "starts_at_s": where.earliest_s if allowed_here else None,
        "reaction_at_s": where.latest_s if allowed_here else None,
        "reason": where.reason,
    }


class Place(NamedTuple):
    """Where a joke for the quoted words would go. ``said`` is their first and last word."""

    scene: Any
    words: list[dict[str, Any]]
    said: tuple[int, int]
    said_at_s: float
    reaction_s: float
    basis: str


def joke_place(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, quote: str, said_at_s: float | None
) -> Place:
    """The words and the reaction after them, or the reason no joke fits. Asks no model."""
    scene = cutaways._scene(db, owner_id, item_id)
    if scene.take.host != "talking":
        raise CutawayRefused("needs_speaker")
    passage = cutaways._find(scene.take, quote, said_at_s)
    if passage is None:
        raise cutaways._not_found(scene.take)
    # `_scene` reads the recording only when there are ideas already.
    ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    words = punchline.transcript(scene.take.edit.get("overlay_transcript"))
    cut = scene_placement.recording(ed, scene.take.edit)
    said = punchline.phrase(words, quote, passage.said_at_s, cut)
    if said is None:
        raise CutawayRefused("quote_not_found")
    reaction_s, basis = punchline.reaction(words, said[1])
    anchor = {"quote": quote, "said_at_s": passage.said_at_s, "reaction_s": reaction_s}
    if (reason := punchline.room(anchor, words, cut).reason) is not None:
        raise CutawayRefused(cutaways._NO_JOKE_ROOM[reason])
    return Place(scene, words, said, passage.said_at_s, reaction_s, basis)


def propose_idea(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    quote: str,
    said_at_s: float | None = None,
    own: tuple[str, str] | None = None,
    another: bool = False,
    wish: str = "",
    idea_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """An idea to approve: the one already open for these words, the creator's own object and action
    (``own``), or a new one from the writer, who reads what she asked to see (``wish``). The writer
    runs with no transaction open. A caller that may run twice names ``idea_id``: the idea it stored
    the first time is the answer."""
    owned_item(db, owner_id, item_id)
    quote = " ".join(quote.split())
    kept = _kept(cutaways._scene(db, owner_id, item_id), idea_id) if idea_id else None
    if kept is not None:
        return kept
    scene, words, said, at_s, reaction_s, basis = joke_place(
        db, owner_id, item_id, quote, said_at_s
    )

    def same_words(idea: dict[str, Any]) -> bool:
        return (
            idea["item_id"] == str(item_id)
            and abs(idea["said_at_s"] - at_s) < 0.01
            and len(punchline.spoken_runs(quote, idea["quote"].split())) == 1
            and len(quote.split()) == len(idea["quote"].split())
        )

    earlier = [i for i in scene.ideas.values() if same_words(i)]
    opened = next((i for i in reversed(earlier) if i["status"] != "rejected"), None)
    if opened is not None and own is None and not another:
        return _view(scene, opened)
    thread_id, language = scene.take.thread_id, scene.take.language
    if own is not None:
        thing, action = _own(quote, *own)
        fields = {"object": thing, "action": action, "prompt": joke_prompt(thing, action)}
    else:
        context = " ".join(
            w["text"] for w in words[max(0, said[0] - _AROUND) : said[1] + 1 + _AROUND]
        )
        db.rollback()
        written = write_idea(
            quote=quote,
            context=context,
            earlier=[f"{i['object']}: {i['action']}" for i in earlier],
            wish=wish,
            language=language,
            creator_id=str(owner_id),
        )
        if written is None:
            raise CutawayRefused("idea_unavailable")
        fields = {
            "object": written.object,
            "action": written.action,
            "prompt": joke_prompt(written.object_en, written.action_en),
        }
    idea_id = idea_id or uuid.uuid4()
    idea = {
        "idea_id": str(idea_id),
        "item_id": str(item_id),
        "cutaway_id": str(uuid.uuid5(cutaways._NAMESPACE, f"{item_id}:idea:{idea_id}")),
        "quote": quote,
        "said_at_s": at_s,
        "reaction_s": reaction_s,
        "basis": basis,
        "by": "creator" if own is not None else "kria",
        "status": "proposed",
        **fields,
    }
    thread = _thread(db, thread_id)
    rows = idea_records(thread)
    if any(i["idea_id"] == str(idea_id) for i in rows):  # the other run stored it first
        db.rollback()
        return _kept(cutaways._scene(db, owner_id, item_id), idea_id)
    bought = {cutaways._facts(t).get("idea_id") for t in cutaways._takes(db, owner_id, item_id)}
    while len(rows) >= MAX_IDEAS:
        spare = next((i for i in rows if i["idea_id"] not in bought), None)
        if spare is None:
            raise CutawayRefused("too_many_ideas")
        rows.remove(spare)
    _keep(thread, [*rows, idea])
    db.commit()
    return _view(cutaways._scene(db, owner_id, item_id), idea)


def _kept(scene: Any, idea_id: uuid.UUID) -> dict[str, Any] | None:
    idea = scene.ideas.get(str(idea_id))
    return _view(scene, idea) if idea is not None else None


def _own(quote: str, thing: str, action: str) -> tuple[str, str]:
    thing, action = (" ".join(v.split()).strip(" .")[:MAX_FIELD_CHARS] for v in (thing, action))
    if not thing or not action or not allowed(quote, thing, action):
        raise CutawayRefused("idea_not_allowed")
    return thing, action


def _thread(db: Session, thread_id: uuid.UUID) -> CreationThread:
    return db.get(CreationThread, thread_id, with_for_update=True, populate_existing=True)


def _keep(thread: CreationThread, rows: list[dict[str, Any]]) -> None:
    thread.state = {**(thread.state or {}), cutaways.IDEAS_STATE_KEY: rows}


def change_idea(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    idea_id: uuid.UUID,
    *,
    thing: str | None = None,
    action: str | None = None,
    reaction_at_s: float | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """The creator's own words, second or answer. New words go back to be approved, and an earlier
    price no longer holds. ``reaction_at_s`` is a second of the video."""
    owned_item(db, owner_id, item_id)
    cutaways._lock_video(db, owner_id, item_id)
    scene = cutaways._scene(db, owner_id, item_id)
    old = scene.ideas.get(str(idea_id))
    if old is None or old["item_id"] != str(item_id):
        raise CutawayRefused("idea_not_found")
    idea = dict(old)
    if thing is not None or action is not None:
        said = _own(idea["quote"], thing or idea["object"], action or idea["action"])
        if said != (idea["object"], idea["action"]):
            idea |= {
                "object": said[0],
                "action": said[1],
                "prompt": joke_prompt(*said),
                "by": "creator",
                "status": "proposed",
            }
    if reaction_at_s is not None:
        idea |= {"reaction_s": _reaction(scene, idea, reaction_at_s), "basis": "creator"}
    if status is not None:
        idea["status"] = status

    def keep(_card: dict[str, Any] | None = None) -> None:
        if status == "rejected":
            cutaways._settle(db, takes)
        if _anchored(db, item_id, idea):
            cutaways.write_anchor(db, item_id, idea, takes)
        thread = _thread(db, scene.take.thread_id)  # last (`app.db_locks`)
        same = idea["idea_id"]
        _keep(thread, [idea if i["idea_id"] == same else i for i in idea_records(thread)])

    takes = cutaways._takes(db, owner_id, item_id, uuid.UUID(idea["cutaway_id"]))
    shown = scene.card_of(takes) if status == "rejected" else None
    if shown is not None:
        group = punchline.group_of(idea["cutaway_id"])
        gone = cutaways._placement(
            scene_placement.remove,
            db,
            owner_id,
            item_id,
            card_id=str(shown[1]["id"]),
            clip=True,
            group=group,
            on_write=keep,
        )
        if gone == BUSY:
            raise CutawayRefused("busy")
    else:
        keep()
    db.commit()
    scene = cutaways._scene(db, owner_id, item_id)
    return _view(scene, scene.ideas[str(idea_id)])


def _anchored(db: Session, item_id: uuid.UUID, idea: dict[str, Any]) -> bool:
    from app.models import Job, PlanItem  # noqa: PLC0415

    item = db.get(PlanItem, item_id)
    job = db.get(Job, item.current_job_id) if item and item.current_job_id else None
    anchors = (job.assembly_plan or {}).get(punchline.FIELD) if job else None
    return punchline.group_of(idea["cutaway_id"]) in (anchors or {})


def _reaction(scene: Any, idea: dict[str, Any], at_s: float) -> float:
    """The creator's second of the video, on the recording. It leaves the clip its shortest length
    after the words begin, and is not so late that it is about something else."""
    said = punchline.phrase(scene.said, idea["quote"], idea["said_at_s"], scene.cut)
    if said is None:
        raise CutawayRefused("quote_not_found")
    piece = next(
        (p for p in reversed(scene.cut) if p.video_s < at_s <= p.video_s + p.end_s - p.start_s),
        None,
    )
    second = piece.start_s + at_s - piece.video_s if piece else None
    first, last = scene.said[said[0]]["start_s"], scene.said[said[1]]["end_s"]
    if second is None or not first < second <= last + punchline.LATEST_REACTION_S:
        raise CutawayRefused("reaction_out_of_range")
    changed = {**idea, "reaction_s": round(second, 3), "status": "proposed"}
    if scene.room(changed).reason is not None:
        raise CutawayRefused("reaction_out_of_range")
    return round(second, 3)


def set_cue(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    sound_effect_id: str | None,
) -> dict[str, Any]:
    """The joke's cue sound, from the sound catalog, or none. The clip is never touched."""
    from app.services.sfx_capability import subtitled_sfx_limit  # noqa: PLC0415

    owned_item(db, owner_id, item_id)
    facts = cutaways._facts(cutaways._known_takes(db, owner_id, item_id, cutaway_id)[0])
    if not facts.get("idea_id"):
        raise CutawayRefused("cue_needs_clip")
    if sound_effect_id is not None:
        if subtitled_sfx_limit() is not None:
            raise CutawayRefused("sound_unavailable")
        sound = db.get(SoundEffect, sound_effect_id)
        if (
            sound is None
            or sound.status != "ready"
            or sound.published_at is None
            or sound.archived_at is not None
            or not sound.audio_gcs_path
        ):
            raise CutawayRefused("sound_unavailable")
    try:
        done = scene_placement.set_cue(
            db,
            owner_id,
            item_id,
            group=punchline.group_of(cutaway_id),
            sound_effect_id=sound_effect_id,
        )
    except PlacementRefused as exc:
        if exc.code == "not_editable":
            raise CutawayRefused(cutaways._why_no_edit(db, owner_id, item_id)) from None
        gone = exc.code == "scene_gone"
        raise CutawayRefused("cue_needs_clip" if gone else "placement_refused") from None
    if done == BUSY:
        raise CutawayRefused("busy")
    return cutaways.read_cutaway(db, owner_id, item_id, cutaway_id)
