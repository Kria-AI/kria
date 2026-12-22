"""Change a made scene: Edit prompt, Try again, Edit words (KRI-1713).

A made scene is a ``ready`` row of a scene set and a full-screen card in the draft (the row's
``placement_id``). A change makes a new scene (a new operation and a new Visuals row) and swaps
the card's media in the card's own window, as one new draft revision that the creator's Undo,
Save and later turns see as an ordinary edit. The phone names the card by its id, so the chat's
scene card and a card selected in the editor use one route; the server finds the row.

The row stays ``ready`` while a change is made: the earlier scene is in the draft until the new one
replaces it, so the make route and the relaunch resume never place a second card. Changes live on
the row (``row["changes"]``, newest last, at most ``MAX_CHANGES``). Undo takes back the newest
change whose scene the card shows (``scene_set.undoable_change``), so changes come off in the order
they were made, down to the scene first placed; Undo of that is the set's own Undo.

Failure list (written before the code; ``tests/routes/test_scene_change.py`` runs each):

  C1  Edit prompt designs once for the words under the card, and the new scene replaces the old
      one in the same card and window; a Save of the draft plays the new scene there.
  C2  Try again designs again with the scene's own prompt: a line Kria wrote stays a line Kria
      wrote (not a fact source), and the new scene replaces the old one.
  C3  Edit words calls no model, renders the stored document with her words and replaces the
      scene; the new document differs only in those words.
  C4  words that cannot be drawn are refused before anything is recorded or rendered, with the
      key and a reason in the edit's language: a Turkish word too long for its box
      (text_overflow), an empty word, a word over its limit, emoji, an unknown key, nothing
      changed.
  C5  a scene made by an older document version: its words cannot be read (409 scene_outdated,
      with a reason), and Edit prompt and Try again still work.
  C6  a change while another change of the scene is being made, or of a scene taken out, is a
      409 (a scene still being made has no card yet: 404); the same change sent again (a double
      tap, or a relaunch with an empty body) is a poll that designs once; the same id with other
      details is a 409.
  C7  a change of a scene that changed since the phone read it (the operation fence) is a 409.
  C8  the card was moved in the editor: the new scene is designed for the words under its new
      window and keeps that window. The card was taken out, or shows another file (an editor Undo
      of the change): the change fails as scene_gone before anything is designed or placed.
  C9  a chat turn in flight holds the swap (the change stays making); the next poll swaps it.
  C10 a failed render or the daily limit fails the change; the earlier scene stays in the card.
  C11 Undo of a change swaps the earlier scene back (one revision; twice is once); Undo of an
      older change while a newer one shows is a 409; after it, Undo takes the scene out.
  C12 the scene set's own Undo after a change takes the card out.
  C13 the thread changes while a change is designed (another scene's Undo, a chat event): the
      change settles on the thread as it is then, and nothing written meanwhile is lost.
  C14 more changes than the chat's asset pool lists (six): Undo still reaches the first scene
      and a Save pins it.
  C2b Edit prompt sent back with Kria's line unchanged is still Kria's line.
  C15 (KRI-1715) a card after a scene that pauses the take, or on a take a cleanup cut shortened,
      sits elsewhere on the video than its words on the take: Edit prompt and Try again design
      for the words under it on the take's clock, and a Save plays the new scene in its window.
  C16 (KRI-1715) a scene that plays as its own part (a ``segment`` row) is not changed: every kind
      fails as placement_refused before anything is designed, rendered or counted, and the scene
      stays. Changing it would need remove, then add (the pause takes the new scene's length).
  C17 Try again tells the designer the scene the card shows (its background, node and part
      kinds, and its words under ``untrusted``) and asks for a clearly different one, for the
      same prompt, passage, card and window. The designer's own repair turn keeps the ask.
  C18 Edit prompt supplies the previous brief and design as context, separate from Try again.
      A failed edit keeps the existing asset and the requested prompt for another attempt.
  C19 a scene whose stored document cannot be read (an older schema, or an empty one) is tried
      again as before: designed with no earlier scene, never refused for it.
  C20 a second Try again is told about the scene the card shows now (the first Try again's), not
      the scene first placed.
  C21 a Try again whose render fails its frame check is remade (KRI-1732) still told the earlier
      scene, with the failed render as its repair.
  C22 (KRI-1730) a change a chat turn starts (``record_change``) has no lease: the phone's
      resume poll designs it at once (``tests/kria/test_scene_chat_postgres.py``).
  C23 (KRI-1870) the creator cut the start of a scene in the editor, then changed it: Undo
      brings the earlier scene back on the same frames (its start trim, start and end), whether
      or not the change asked for a length; with no trim it stays at the beginning. The new
      scene starts at its own beginning, never at the earlier one's trim. Two changes: each
      Undo brings back the trim its own earlier scene had. An Undo recorded before the trim was
      kept still brings the scene back, from its beginning. A restored trim with its window
      never runs past the end of the earlier scene's file.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.kria import scene_backend
from app.kria.reply_language import reply_language_for, say, say_in, thread_reply_language
from app.kria.scene_backend import SceneChange
from app.kria.scene_set import (
    MAKE_LEASE,
    STATE_KEY,
    SceneSetEvent,
    _clean_prompt,
    _locked,
    _save,
    _view,
    undoable_change,
)
from app.pipeline.scene_doc import SceneIssue

CHANGE_NAMESPACE = uuid.UUID("0d6f2b8e-5a71-5c3e-9f04-8b2e7c1a6d53")
MAX_CHANGES = 8
MAX_WORD_EDITS = 32

Kind = Literal["prompt", "again", "words"]


class WordEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=80)
    text: str = Field(max_length=200)


class SceneChangeBody(BaseModel):
    """The first request of a change names it in full. A repeat (a lost answer, a double tap)
    sends the same body again; a relaunch that only polls sends ``{}``."""

    model_config = ConfigDict(extra="forbid")
    kind: Kind | None = None
    operation_id: uuid.UUID | None = None
    prompt: str | None = None
    words: list[WordEdit] | None = Field(default=None, max_length=MAX_WORD_EDITS)

    @field_validator("prompt")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return _clean_prompt(value) if value is not None else None

    @model_validator(mode="after")
    def _shape(self) -> SceneChangeBody:
        if self.kind is None:
            if self.operation_id or self.prompt is not None or self.words is not None:
                raise ValueError("Name the change")
            return self
        if self.operation_id is None:
            raise ValueError("Name the scene you are changing")
        if (self.kind == "prompt") != bool(self.prompt):
            raise ValueError("Edit prompt needs a prompt, and only Edit prompt takes one")
        if (self.kind == "words") != bool(self.words):
            raise ValueError("Edit words needs words, and only Edit words takes them")
        if self.words and len({w.key for w in self.words}) != len(self.words):
            raise ValueError("A word can be edited once")
        return self

    @property
    def empty(self) -> bool:
        return self.kind is None

    def edits(self) -> dict[str, str]:
        return {w.key: w.text for w in self.words or []}

    def normal_form(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "operation_id": str(self.operation_id),
            "prompt": self.prompt,
            "words": sorted([key, text] for key, text in self.edits().items()),
        }


class SceneWordView(BaseModel):
    key: str
    text: str
    max_chars: int


class SceneWordsView(BaseModel):
    card_id: str
    operation_id: str
    words: list[SceneWordView]


def change_event_id(card_id: str, change_id: uuid.UUID) -> uuid.UUID:
    """The new scene's ``client_event_id``: a repeat of the change finds its operation."""
    return uuid.uuid5(CHANGE_NAMESPACE, f"{card_id}:{change_id}")


def _card_row(sets: dict[str, Any], card_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """The set row whose scene shows in the card. A ready row wins over an undone one that once
    had the same card."""
    found = [
        (set_id, rec, row)
        for set_id, rec in sets.items()
        for row in rec["scenes"]
        if row.get("placement_id") == card_id and row["state"] in ("ready", "undone")
    ]
    found.sort(key=lambda hit: hit[2]["state"] != "ready")
    if not found:
        raise HTTPException(404, "Scene not found")
    return found[0]


async def reused_scene_rows(db, owner_id, item_id, cards):
    """Editable copies are non-segment video uses backed by a ready scene of THIS project."""
    from sqlalchemy import select

    from app.kria.scene_set import SceneRow
    from app.models import GeneratedMediaOperation as Op
    from app.models import PlanItemAsset as Asset
    from app.pipeline.phone_scene_segments import is_segment_row

    uses = {
        c["id"]: c
        for c in cards
        if c.get("id")
        and c.get("kind") == "video"
        and (c.get("display_mode") or "pip") in ("fullscreen", "pip")
        and c.get("src_gcs_path")
        and not is_segment_row(c)
    }
    if not uses:
        return {}
    media = (
        await db.execute(
            select(
                Op.output_path,
                Op.id,
                Op.editable_title,
                Op.request_metadata["prompt"].astext,
            )
            .join(Asset, Asset.id == Op.asset_id)
            .where(
                Op.output_path.in_({c["src_gcs_path"] for c in uses.values()}),
                Op.plan_item_id == item_id,
                Op.user_id == owner_id,
                Op.capability == "scene",
                Op.state == "ready",
                Asset.plan_item_id == item_id,
                Asset.user_id == owner_id,
                Asset.status == "ready",
                Asset.gcs_path == Op.output_path,
            )
        )
    ).all()
    by_path = {
        path: (operation, title, prompt) for path, operation, title, prompt in media if prompt
    }
    result = {}
    for card_id, card in uses.items():
        if source := by_path.get(card["src_gcs_path"]):
            operation, title, prompt = source
            row = SceneRow(
                id=str(uuid.uuid5(CHANGE_NAMESPACE, f"row:{item_id}:{card_id}")),
                title=title or prompt,
                shows=prompt,
                mode="cover",
                quote="",
                prompt=prompt,
                start_s=card["start_s"],
                length_s=card["end_s"] - card["start_s"],
                state="ready",
                operation_id=str(operation),
                placement_id=card_id,
            )
            result[card_id] = row.model_dump()
    return result


async def _shows_a_take(db, owner_id, item_id, card) -> bool:
    """A cutaway's video has no scene document to change (`services.cutaways`)."""
    from sqlalchemy import select

    from app.models import GeneratedMediaOperation as Op

    return bool(
        await db.scalar(
            select(Op.id)
            .where(
                Op.user_id == owner_id,
                Op.plan_item_id == item_id,
                Op.capability == "video",
                Op.output_path == card.get("src_gcs_path"),
            )
            .limit(1)
        )
    )


async def editable_card_record(db, thread, sets, card_id):
    try:
        return _card_row(sets, card_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
    from app.services import scene_placement

    def read_card(sync):
        ed = scene_placement.editable(
            sync, thread.creator_id, thread.active_plan_item_id, lock=False
        )
        if ed.thread.id != thread.id or ed.host == "montage":
            return []
        return [
            c
            for c in scene_placement.projected(sync, ed).projected.get("media_overlays") or []
            if c.get("id") == card_id
        ]

    try:
        cards = await db.run_sync(read_card)
    except scene_placement.PlacementRefused:
        cards = []
    item_id = thread.active_plan_item_id
    row = (await reused_scene_rows(db, thread.creator_id, item_id, cards)).get(card_id)
    if not row:
        if cards and await _shows_a_take(db, thread.creator_id, item_id, cards[0]):
            raise _refusal(
                409,
                "not_a_scene",
                say_in(
                    thread_reply_language(thread),
                    en="This is a generated clip. Make another version of it instead.",
                    tr="Bu, oluşturulmuş bir klip. Bunun yerine klibin yeni bir sürümünü yap.",
                ),
            )
        raise HTTPException(404, "Scene not found")
    key = str(uuid.uuid5(CHANGE_NAMESPACE, f"use:{item_id}:{card_id}"))
    # A copy has independent change history and no permission to spend on extra pictures.
    rec = dict(
        opened_at=datetime.now(UTC).isoformat(),
        n=0,
        origin="creator",
        request="",
        skipped=None,
        answer={},
        scenes=[row],
    )
    sets[key] = rec
    return key, rec, row


async def read_card_record(db, thread_id, owner_id, card_id):
    thread, sets = await _locked(db, thread_id, owner_id)
    key, rec, _ = await editable_card_record(db, thread, sets, card_id)
    view = _view(key, rec)
    await db.rollback()
    return view


def _spec(row: dict[str, Any], change: dict[str, Any], rec: dict[str, Any]) -> SceneChange:
    return SceneChange(
        kind=change["kind"],
        card_id=row["placement_id"],
        from_operation_id=uuid.UUID(change["from_operation_id"]),
        prompt=change["prompt"],
        prompt_by_creator=change["prompt_by_creator"],
        previous_prompt=change["from_prompt"],
        alpha_supported=change.get("alpha_supported", False),
        title=row["title"],
        words=tuple((key, text) for key, text in change["words"] or []),
        # A changed scene may make the pictures she agreed to when she picked it (KRI-1714).
        pictures=rec.get("pictures", 0),
    )


def _refusal(status: int, code: str, message: str, key: str = "") -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, "key": key})


def word_refusal(issue: SceneIssue, edits: dict[str, str], language: str | None) -> HTTPException:
    """Why these words cannot go on the scene, in the edit's language. The checker's own
    messages are written for the designer model, so they are never shown."""
    text = edits.get(issue.path, "")
    if not text and issue.code in ("text_overflow", "word_too_long"):
        issue = SceneIssue("not_drawable", issue.path, issue.message)
    with reply_language_for(language):
        message = {
            "text_overflow": lambda: say(
                en="“{text}” doesn't fit in its place. Use shorter words.",
                tr="“{text}” yerine sığmıyor. Daha kısa kelimeler kullan.",
                text=text,
            ),
            "word_too_long": lambda: say(
                en="“{text}” is too long here. Use at most {limit} characters.",
                tr="“{text}” burada çok uzun. En fazla {limit} karakter kullan.",
                text=text,
                limit=issue.message,
            ),
            "empty_words": lambda: say(
                en="A word on the scene can't be empty.", tr="Sahnedeki bir yazı boş olamaz."
            ),
            "emoji_not_offered": lambda: say(
                en="Scenes can't show emoji yet.", tr="Sahneler henüz emoji gösteremiyor."
            ),
            "glyphs_missing": lambda: say(
                en="Scenes can't show some of these letters yet.",
                tr="Sahneler bu harflerin bazılarını henüz gösteremiyor.",
            ),
            "words_unchanged": lambda: say(
                en="The words are the same as before.", tr="Yazılar öncekiyle aynı."
            ),
            "scene_outdated": lambda: say(
                en="This scene was made by an older version of Kria, so its words can't be "
                "edited. Edit its prompt or try again instead.",
                tr="Bu sahne Kria'nın eski bir sürümüyle yapıldı, bu yüzden yazıları "
                "düzenlenemiyor. Bunun yerine istemini düzenle ya da yeniden dene.",
            ),
        }.get(
            issue.code,
            lambda: say(
                en="These words can't go on this scene.",
                tr="Bu yazılar bu sahneye konamıyor.",
            ),
        )()
    status = 409 if issue.code == "scene_outdated" else 422
    return _refusal(status, issue.code, message, issue.path)


async def current_scene(
    db: AsyncSession, thread_id: str, owner_id: uuid.UUID, card_id: str
) -> tuple[uuid.UUID, uuid.UUID, str | None]:
    """``(item id, the card's scene operation, the edit's language)`` for a ready scene."""
    thread, sets = await _locked(db, thread_id, owner_id)
    _set_id, _rec, row = await editable_card_record(db, thread, sets, card_id)
    item_id, language = thread.active_plan_item_id, thread_reply_language(thread)
    await db.rollback()
    if row["state"] != "ready" or row["operation_id"] is None:
        raise HTTPException(409, "Only a finished scene can be changed")
    return item_id, uuid.UUID(row["operation_id"]), language


async def begin_change(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    card_id: str,
    change_id: uuid.UUID,
    body: SceneChangeBody,
) -> tuple[SceneSetEvent | None, SceneChange | None, uuid.UUID]:
    """``(receipt, change, item id)``: a change that needs no work returns its set.

    A new change is recorded (``making``) before the backend runs. A repeat of one still being
    made runs it again, which polls its operation; until the first request records the
    operation, a repeat waits on the lease instead of paying for a second design.
    """
    thread, sets = await _locked(db, thread_id, owner_id)
    set_id, rec, row = await editable_card_record(db, thread, sets, card_id)
    item_id = thread.active_plan_item_id
    changes: list[dict[str, Any]] = row.setdefault("changes", [])
    change = next((c for c in changes if c["id"] == str(change_id)), None)
    now = datetime.now(UTC)
    if change is not None:
        if not body.empty and body.normal_form() != change["body"]:
            raise HTTPException(409, "This change was already sent with other details")
        if change["state"] != "making" or (
            change["operation_id"] is None and datetime.fromisoformat(change["lease_until"]) > now
        ):
            view = _view(set_id, rec)
            await db.rollback()
            return view, None, item_id
        if change["operation_id"] is None:
            change["lease_until"] = (now + MAKE_LEASE).isoformat()
            thread.state = {**(thread.state or {}), STATE_KEY: sets}
            await db.commit()
        else:
            await db.rollback()
        return None, _spec(row, change, rec), item_id
    if body.empty:
        raise HTTPException(404, "Change not found")
    change = _add_change(row, change_id, body, lease_until=now + MAKE_LEASE)
    await _save(db, thread, sets, set_id)
    return None, _spec(row, change, rec), item_id


async def record_change(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    card_id: str,
    change_id: uuid.UUID,
    body: SceneChangeBody,
) -> SceneSetEvent:
    """Start a change that the phone makes (C22, a chat turn's change): the rules of a new change,
    with no lease, so the phone's resume poll (``{}``) claims it and designs it at once. The same
    id again changes nothing."""
    thread, sets = await _locked(db, thread_id, owner_id)
    set_id, rec, row = await editable_card_record(db, thread, sets, card_id)
    if any(c["id"] == str(change_id) for c in row.get("changes") or []):
        view = _view(set_id, rec)
        await db.rollback()
        return view
    _add_change(row, change_id, body, lease_until=datetime.now(UTC))
    return await _save(db, thread, sets, set_id)


def _add_change(
    row: dict[str, Any], change_id: uuid.UUID, body: SceneChangeBody, *, lease_until: datetime
) -> dict[str, Any]:
    """Record a new change on ``row``, ``making``, after the checks every new change passes."""
    changes: list[dict[str, Any]] = row.setdefault("changes", [])
    if row["state"] != "ready":
        raise HTTPException(409, "Only a finished scene can be changed")
    if any(c["state"] == "making" for c in changes):
        raise HTTPException(409, "This scene is still changing")
    if str(body.operation_id) != row["operation_id"]:
        raise HTTPException(409, "This scene changed since you opened it")
    from app.services.generated_scenes import scene_alpha_client_supported  # noqa: PLC0415

    prompt = body.prompt if body.kind == "prompt" else row["prompt"]
    change = {
        "id": str(change_id),
        "kind": body.kind,
        "state": "making",
        "prompt": prompt,
        # The same rule as the pick: a line Kria wrote, sent back unchanged or designed again,
        # never grounds the figure it invented.
        "prompt_by_creator": row["own"] or prompt != row["shows"],
        "words": sorted([key, text] for key, text in body.edits().items()) or None,
        "from_operation_id": row["operation_id"],
        "from_prompt": row["prompt"],
        "alpha_supported": scene_alpha_client_supported(),
        "from_frames": [row.get("frames"), row.get("frames_codes") or []],
        "operation_id": None,
        "error_code": None,
        "lease_until": lease_until.isoformat(),
        "body": body.normal_form(),
    }
    changes.append(change)
    del changes[:-MAX_CHANGES]
    return change


async def finish_change(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    card_id: str,
    change_id: uuid.UUID,
    *,
    made: scene_backend.SceneMade,
) -> SceneSetEvent:
    """Settle one request of a change. Ready: the card shows the new scene, which is now the
    row's. Failed or unknown: the earlier scene stays. Still in flight: no event."""
    thread, sets = await _locked(db, thread_id, owner_id)
    set_id, rec, row = _card_row(sets, card_id)
    change = next((c for c in row.get("changes") or [] if c["id"] == str(change_id)), None)
    if change is None or change["state"] != "making":
        view = _view(set_id, rec)
        await db.rollback()
        return view
    operation = str(made.operation_id) if made.operation_id else None
    if made.state == "making":
        if operation is not None and change["operation_id"] != operation:
            change["operation_id"] = operation
            thread.state = {**(thread.state or {}), STATE_KEY: sets}
            await db.commit()
        else:
            await db.rollback()
        return _view(set_id, rec)
    if made.state == "ready" and row["state"] == "ready":
        change.update(state="ready", operation_id=operation, error_code=None)
        if made.length_s is not None:
            change["from_length_s"] = made.previous_length_s or row["length_s"]
            row["length_s"] = made.length_s
        if made.previous_trim_start_s is not None:
            change["from_trim_s"] = made.previous_trim_start_s
        row.update(
            operation_id=operation,
            prompt=change["prompt"],
            frames=made.frames,
            frames_codes=list(made.frames_codes),
        )
    else:
        code = made.failure_code or "generation_failed"
        change.update(
            state="failed",
            operation_id=operation,
            error_code=code if row["state"] == "ready" else "scene_gone",
        )
    return await _save(db, thread, sets, set_id)


async def begin_undo_change(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    card_id: str,
    change_id: uuid.UUID,
) -> tuple[SceneSetEvent | None, dict[str, str], uuid.UUID, str | None]:
    """``(receipt, change, item id, the edit's language)``: a change already undone returns its
    set."""
    thread, sets = await _locked(db, thread_id, owner_id)
    set_id, rec, row = _card_row(sets, card_id)
    item_id, language = thread.active_plan_item_id, thread_reply_language(thread)
    change = next((c for c in row.get("changes") or [] if c["id"] == str(change_id)), None)
    if change is None:
        raise HTTPException(404, "Change not found")
    if change["state"] == "undone":
        view = _view(set_id, rec)
        await db.rollback()
        return view, change, item_id, language
    undoable = undoable_change(row)
    if row["state"] != "ready" or undoable is None or undoable["id"] != change["id"]:
        raise HTTPException(409, "Only the newest change can be undone")
    await db.rollback()  # the backend call must not run under the thread lock
    return None, change, item_id, language


def undo_refusal(code: str, language: str | None) -> HTTPException:
    with reply_language_for(language):
        message = say(
            en="This scene is no longer in your edit, so the earlier one can't come back.",
            tr="Bu sahne artık videonda değil, bu yüzden önceki sahne geri gelemiyor.",
        )
    return _refusal(409, code, message)


async def finish_undo_change(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    card_id: str,
    change_id: uuid.UUID,
) -> SceneSetEvent:
    thread, sets = await _locked(db, thread_id, owner_id)
    set_id, rec, row = _card_row(sets, card_id)
    change = next((c for c in row.get("changes") or [] if c["id"] == str(change_id)), None)
    if change is None or change["state"] != "ready" or row["state"] != "ready":
        view = _view(set_id, rec)
        await db.rollback()
        return view
    change["state"] = "undone"
    if "from_length_s" in change:
        row["length_s"] = change["from_length_s"]
    frames, codes = change.get("from_frames") or [None, []]
    row.update(
        operation_id=change["from_operation_id"],
        prompt=change["from_prompt"],
        frames=frames,
        frames_codes=codes,
    )
    return await _save(db, thread, sets, set_id)
