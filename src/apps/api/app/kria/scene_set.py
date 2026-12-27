"""``scene_set`` thread events: generated scenes proposed, picked and made in chat (KRI-1709).

Same shape as ``overlay_set``: one set is one offer, the thread state holds it
(``state["scene_sets"][set_id]``, server bookkeeping, never in the public thread state) and every
change appends one ``scene_set`` event carrying the whole set, so the newest event of a set is what
the creator last saw and a replay in order is the history. Events are only written for, and only
read by, builds at ``scene_set_min_client_protocol`` that name ``sceneSets`` in
``X-Kria-Client-Features``, for accounts admitted by ``GENERATED_SCENES_*``, with a scene backend
registered.

Phases: ``ideas`` (up to four text-only ideas wait for an answer, nothing is rendered or spent),
``making`` (the creator answered; at least one picked scene is ``making``) and ``done`` (none is).

Differences from ``overlay_set``: the ideas are the first event (a set never exists without them),
the server may open a set itself (``services/scene_set_open.py``), and the answer is one pick:
which ideas, an edited prompt for any of them, and prompts of the creator's own. Only a picked row
is ever made. Every paid step is idempotent: a scene's operation id is derived from (set, scene,
attempt), and only a failed attempt whose reservation was released starts the next one.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.kria import scene_backend
from app.kria.scene_backend import SceneSpec
from app.models import CreationThread
from app.services.client_protocol import (
    SCENE_SETS_FEATURE,
    current_client_features,
    current_client_protocol,
)
from app.services.generated_scenes import generated_scenes_available
from app.services.scene_ideas import SceneIdeas
from app.services.scene_pictures import PICTURE_PRICE_USD

EVENT_TYPE = "scene_set"
STATE_KEY = "scene_sets"
SCHEMA_VERSION = 1
MAX_SETS = 8
MAX_SCENES = 4
MAX_REQUEST_CHARS = 500
MAX_PROMPT_CHARS = 500
ATTEMPT_NAMESPACE = uuid.UUID("5b1e7d3a-92c4-5f60-a8d1-4e0c6b7f3a29")
SERVER_SET_NAMESPACE = uuid.UUID("c3a8f1d6-47be-5d92-b0e5-19a74c2d6e83")
PLANNED_SET_NAMESPACE = uuid.UUID("9d4f2b71-3c8e-5a06-b1f7-62e05a9c4d18")
# Longer than one make request: the scene designer's two paid turns at their 120 s timeout, then
# its pictures (KRI-1714), made side by side at the image transport's 90 s timeout.
MAKE_LEASE = timedelta(seconds=480)

Phase = Literal["ideas", "making", "done"]
Origin = Literal["server", "creator", "chat"]
# KRI-1716: the two sets Kria opens before a thread's first video. ``named`` holds the scenes her
# request asked for (answered when opened, made without a pick); ``ideas`` is the one ask.
Planned = Literal["named", "ideas"]
SceneState = Literal["idea", "passed", "making", "ready", "failed", "undone"]
ChangeState = Literal["making", "ready", "failed", "undone"]
# KRI-1731: the attempt an own prompt's window was booked for (``begin_make``), kept on the row.
BOOKED_KEY = "window_attempt"
# ``(item_id, windows held by the other scenes being made)`` -> the window an own prompt takes,
# a failure code, or None when the backend places it itself (a Montage clip).
ChooseWindow = Callable[
    [uuid.UUID, tuple[tuple[float, float], ...], float | None], tuple[float, float] | str | None
]


class SceneChangeView(BaseModel):
    """The newest change of a made scene (KRI-1713). The row stays ``ready`` while it is made:
    the earlier scene is still in the draft until the new one replaces it."""

    id: str
    kind: Literal["prompt", "again", "words"]
    state: ChangeState
    prompt: str
    error_code: str | None = None


class SceneRow(BaseModel):
    id: str
    title: str
    shows: str
    # What was proposed; ``clip`` once the scene is placed as a clip of a Montage.
    mode: Literal["cover", "segment", "clip"]
    quote: str
    quote_start_s: float | None = None
    quote_end_s: float | None = None
    start_s: float | None = None
    length_s: float | None = None
    own: bool = False
    prompt: str
    state: SceneState
    operation_id: str | None = None
    placement_id: str | None = None
    error_code: str | None = None
    retryable: bool = False
    change: SceneChangeView | None = None
    # The change Undo takes back; None means Undo takes the scene out.
    undo_change_id: str | None = None
    # KRI-1714: generated pictures the scene draws, and why one it asked for is missing
    # (picture_refused, picture_budget, picture_failed, pictures_off).
    pictures_made: int = 0
    pictures_note: str | None = None
    # KRI-1732: what the frame check did to the scene the card shows: ``pass``, ``remade`` (its
    # first render failed and was designed again), ``fallback`` (her own words, after two fails) or
    # ``unchecked`` (nothing looked: budget, ledger, reply); null for no check. ``frames_codes``
    # are the failed looks' codes, or why nothing looked. A failed row keeps the codes too.
    frames: Literal["pass", "remade", "fallback", "unchecked"] | None = None
    frames_codes: list[str] = Field(default_factory=list)
    # KRI-1716: a ``making`` row whose scene is made while the thread has no video yet. Nothing is
    # left to make: the first render takes it, and the render-ready open settles it.
    waits_for_video: bool = False


# Rows written before a field existed lack it; those are read with their default.
_DEFAULTED_ROW_KEYS = (
    "change",
    "undo_change_id",
    "pictures_made",
    "pictures_note",
    "frames",
    "frames_codes",
    "waits_for_video",
)
_STORED_ROW_KEYS = tuple(k for k in SceneRow.model_fields if k not in _DEFAULTED_ROW_KEYS)


class SceneSetEvent(BaseModel):
    """The payload of every ``scene_set`` event and the body of every route's answer."""

    v: int = SCHEMA_VERSION
    set_id: str
    phase: Phase
    origin: Origin
    request: str = ""
    max_scenes: int = MAX_SCENES
    skipped: str | None = None
    # KRI-1714: each scene she picks may make up to this many generated pictures, at this price
    # each, only when her pick agrees (`pictures_agreed`). 0: no pictures are offered.
    max_pictures: int = 0
    picture_price_usd: float = PICTURE_PRICE_USD
    pictures_agreed: bool = False
    scenes: list[SceneRow] = Field(default_factory=list)
    scene_ids: list[str] = Field(default_factory=list)


class SceneSetOpen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set_id: uuid.UUID
    request: str = Field(default="", max_length=MAX_REQUEST_CHARS)

    @field_validator("request")
    @classmethod
    def _clean(cls, value: str) -> str:
        return " ".join(value.split())


def _clean_prompt(value: str) -> str:
    cleaned = " ".join(value.split())
    if len(cleaned) > MAX_PROMPT_CHARS:
        raise ValueError(f"A scene prompt is at most {MAX_PROMPT_CHARS} characters")
    return cleaned


class ScenePick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene_id: uuid.UUID
    prompt: str | None = None

    @field_validator("prompt")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return (_clean_prompt(value) or None) if value is not None else None


class ScenePickBody(BaseModel):
    """The creator's one answer. ``picks`` and ``own`` both empty means "not now". ``pictures`` is
    her yes to the set's ``max_pictures``: only a build that shows that notice sends it."""

    model_config = ConfigDict(extra="forbid")
    picks: list[ScenePick] = Field(default_factory=list)
    own: list[str] = Field(default_factory=list)
    pictures: bool = False

    @field_validator("own")
    @classmethod
    def _clean_own(cls, rows: list[str]) -> list[str]:
        cleaned = [_clean_prompt(row) for row in rows]
        if not all(cleaned):
            raise ValueError("Describe the scene you want")
        return cleaned

    @model_validator(mode="after")
    def _within_cap(self) -> ScenePickBody:
        if len({pick.scene_id for pick in self.picks}) != len(self.picks):
            raise ValueError("A scene can be picked once")
        if len(self.picks) + len(self.own) > MAX_SCENES:
            raise ValueError(f"Pick at most {MAX_SCENES} scenes")
        return self

    def normal_form(self) -> dict[str, Any]:
        """The answer as stored, so the same pick sent again (in any order) compares equal."""
        form: dict[str, Any] = {
            "picks": sorted([str(p.scene_id), p.prompt] for p in self.picks),
            "own": list(self.own),
        }
        # Only when true, so a pick stored before pictures existed still compares equal.
        if self.pictures:
            form["pictures"] = True
        return form


def build_ok(protocol: int | None, features: frozenset[str]) -> bool:
    floor = settings.scene_set_min_client_protocol
    return bool(
        floor < 999
        and protocol is not None
        and protocol >= floor
        and SCENE_SETS_FEATURE in features
    )


def capability(user_id: Any, native_client: bool, protocol: int | None) -> bool:
    """Does the app draw scenes for this account (the chat card and the editor's scene changes)?
    The same gate as every scene route (`admit`), so a card the app draws is never answered 404."""
    return bool(
        native_client
        and generated_scenes_available(user_id)
        and scene_backend.backend() is not None
        and build_ok(protocol, current_client_features())
    )


def visible_events(rows: list[Any]) -> list[Any]:
    """The events the calling build may decode: an older build gets none of this type."""
    if settings.generated_scenes_enabled and build_ok(
        current_client_protocol(), current_client_features()
    ):
        return rows
    return [row for row in rows if row.event_type != EVENT_TYPE]


def admit(user_id: Any, native_client: bool, protocol: int | None) -> scene_backend.SceneBackend:
    backend = scene_backend.backend()
    # `generated_scenes_available`, not the account switch alone: with the full-screen video card
    # gate closed nothing could be placed, and the open route answered 502 (KRI-1731).
    if not (
        native_client
        and generated_scenes_available(user_id)
        and settings.scene_set_min_client_protocol < 999
        and backend is not None
    ):
        raise HTTPException(404, "Scenes are unavailable")
    if not build_ok(protocol, current_client_features()):
        raise HTTPException(426, "Update Kria to continue")
    return backend


def _phase(rec: dict[str, Any]) -> Phase:
    if rec["answer"] is None:
        return "ideas"
    return "making" if any(row["state"] == "making" for row in rec["scenes"]) else "done"


def undoable_change(row: dict[str, Any]) -> dict[str, Any] | None:
    """The newest change whose scene the card shows now, while no other change is being made."""
    changes = row.get("changes") or []
    if any(change["state"] == "making" for change in changes):
        return None
    return next(
        (
            change
            for change in reversed(changes)
            if change["state"] == "ready" and change["operation_id"] == row["operation_id"]
        ),
        None,
    )


def _row_view(row: dict[str, Any]) -> SceneRow:
    changes = row.get("changes") or []
    undo = undoable_change(row)
    return SceneRow(
        **{k: row[k] for k in _STORED_ROW_KEYS},
        change=SceneChangeView(**{k: changes[-1][k] for k in SceneChangeView.model_fields})
        if changes
        else None,
        undo_change_id=undo["id"] if undo else None,
        pictures_made=row.get("pictures_made", 0),
        pictures_note=row.get("pictures_note"),
        frames=row.get("frames"),
        frames_codes=row.get("frames_codes") or [],
        waits_for_video=row.get("waits_for_video", False),
    )


def event_payload(set_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    return SceneSetEvent(
        set_id=set_id,
        phase=_phase(rec),
        origin=rec["origin"],
        request=rec["request"],
        skipped=rec["skipped"],
        max_scenes=rec.get("max_scenes", MAX_SCENES),
        max_pictures=rec.get("max_pictures", 0),
        pictures_agreed=rec.get("pictures", 0) > 0,
        scenes=[_row_view(row) for row in rec["scenes"]],
        scene_ids=[row["id"] for row in rec["scenes"] if row["state"] == "ready"],
    ).model_dump(mode="json")


def attempt_event_id(set_id: str, scene_id: str, attempt: int) -> uuid.UUID:
    return uuid.uuid5(ATTEMPT_NAMESPACE, f"{set_id}:{scene_id}:{attempt}")


def server_set_id(thread_id: uuid.UUID, generation_id: str) -> uuid.UUID:
    """One server-opened set per rendered video: the same video always names the same set."""
    return uuid.uuid5(SERVER_SET_NAMESPACE, f"{thread_id}:{generation_id}")


def planned_set_id(thread_id: uuid.UUID, planned: Planned) -> uuid.UUID:
    """One of each planned set per thread: its first video is planned once."""
    return uuid.uuid5(PLANNED_SET_NAMESPACE, f"{thread_id}:{planned}")


def asked_records(
    ideas: SceneIdeas, *, origin: Origin, request: str, max_pictures: int
) -> dict[Planned, dict[str, Any]]:
    """The sets a request opens: the ideas the proposer marks ``asked`` (the scenes her request
    names) as ``named``, already picked so they are made without asking, and the rest as the
    one ask, which may take only what the asked ones left of ``MAX_SCENES`` (the proposer keeps
    at most that many ideas in all, asked ones first). With nothing asked the ask is written even
    with no ideas, so she can describe her own. Before the first video (KRI-1716) and from chat
    (KRI-1730)."""
    asked = tuple(i for i in ideas.ideas if i.asked)
    offered = SceneIdeas(ideas=tuple(i for i in ideas.ideas if not i.asked), skipped=ideas.skipped)
    records: dict[Planned, dict[str, Any]] = {}
    if asked:
        named = new_record(SceneIdeas(ideas=asked), origin=origin, request=request)
        for row in named["scenes"]:
            row["state"] = "making"
        named["answer"] = {"picks": sorted([row["id"], None] for row in named["scenes"]), "own": []}
        records["named"] = named
    if offered.ideas or not asked:
        rec = new_record(offered, origin=origin, request=request, max_pictures=max_pictures)
        records["ideas"] = {**rec, "max_scenes": MAX_SCENES - len(asked)}
    return records


def planned_records(ideas: SceneIdeas, *, max_pictures: int) -> dict[Planned, dict[str, Any]]:
    """The sets for the ideas found before the first video, kept apart as ``planned`` and bound
    to no video yet."""
    records = asked_records(ideas, origin="server", request="", max_pictures=max_pictures)
    return {planned: {**rec, "planned": planned, "video": None} for planned, rec in records.items()}


def new_record(
    ideas: SceneIdeas, *, origin: Origin, request: str, max_pictures: int = 0
) -> dict[str, Any]:
    return {
        "opened_at": datetime.now(UTC).isoformat(),
        "n": 0,
        "origin": origin,
        "request": request,
        "skipped": ideas.skipped,
        "max_pictures": max_pictures,
        "answer": None,
        "scenes": [
            {
                "id": str(uuid.uuid4()),
                "title": idea.title,
                "shows": idea.shows,
                "mode": idea.mode,
                "quote": idea.quote,
                "quote_start_s": idea.quote_start_s,
                "quote_end_s": idea.quote_end_s,
                "start_s": idea.start_s,
                "length_s": idea.length_s,
                **({"requested_s": idea.requested_s} if idea.requested_s is not None else {}),
                **(
                    {"photo": {"name": idea.photo_name, "kind": idea.photo_kind}}
                    if idea.photo_name
                    else {}
                ),
                "own": False,
                "prompt": idea.shows,
                "state": "idea",
                "attempt": 0,
                "operation_id": None,
                "placement_id": None,
                "error_code": None,
                "retryable": False,
            }
            for idea in ideas.ideas
        ],
    }


def trim(sets: dict[str, Any]) -> None:
    while len(sets) > MAX_SETS:
        del sets[min(sets, key=lambda key: sets[key]["opened_at"])]


async def _locked(
    db: AsyncSession, thread_id: str, owner_id: uuid.UUID
) -> tuple[CreationThread, dict[str, Any]]:
    try:
        identifier = uuid.UUID(thread_id)
    except ValueError:
        raise HTTPException(404, "Creation thread not found") from None
    thread = (
        await db.execute(
            select(CreationThread)
            .where(CreationThread.id == identifier, CreationThread.creator_id == owner_id)
            .with_for_update()
            # A request locks twice around its slow backend call and the session keeps objects
            # after a commit (expire_on_commit=False): a thread still referenced from the first
            # lock would otherwise be read back as it was then.
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if thread is None:
        raise HTTPException(404, "Creation thread not found")
    if thread.status != "active" or thread.active_plan_item_id is None:
        raise HTTPException(409, "This video is not open for scenes")
    return thread, copy.deepcopy((thread.state or {}).get(STATE_KEY) or {})


def _rec(sets: dict[str, Any], set_id: uuid.UUID) -> dict[str, Any]:
    rec = sets.get(str(set_id))
    if rec is None:
        raise HTTPException(404, "Scene set not found")
    return rec


def _scene(rec: dict[str, Any], scene_id: uuid.UUID) -> dict[str, Any]:
    row = next((s for s in rec["scenes"] if s["id"] == str(scene_id)), None)
    if row is None:
        raise HTTPException(404, "Scene not found")
    return row


async def _save(
    db: AsyncSession,
    thread: CreationThread,
    sets: dict[str, Any],
    set_id: str,
    *more: str,
    role: Literal["assistant", "user"] = "assistant",
) -> SceneSetEvent:
    """One event per changed set, in order, and one commit; the answer is ``set_id``'s."""
    from app.kria.runtime import _append_event  # noqa: PLC0415

    payloads = []
    for key in (set_id, *more):
        rec = sets[key]
        rec["n"] += 1
        payloads.append(event_payload(key, rec))
        await _append_event(
            db,
            thread,
            role=role,
            event_type=EVENT_TYPE,
            content=None,
            payload=payloads[-1],
            client_event_id=f"{EVENT_TYPE}:{key}:{rec['n']}",
        )
    trim(sets)
    thread.state = {**(thread.state or {}), STATE_KEY: sets}
    await db.commit()
    return SceneSetEvent.model_validate(payloads[0])


def _view(set_id: str, rec: dict[str, Any]) -> SceneSetEvent:
    return SceneSetEvent.model_validate(event_payload(set_id, rec))


async def begin_open(
    db: AsyncSession, thread_id: str, owner_id: uuid.UUID, *set_ids: uuid.UUID
) -> tuple[SceneSetEvent | None, uuid.UUID]:
    """``(existing set, item id)``: when any of ``set_ids`` is already open it is returned and
    nothing is proposed.

    The row lock is released before the caller's model call; a racing duplicate that also
    proposed is settled by ``record_sets``, which keeps the first sets.
    """
    thread, sets = await _locked(db, thread_id, owner_id)
    item_id = thread.active_plan_item_id
    key = next((str(set_id) for set_id in set_ids if str(set_id) in sets), None)
    existing = _view(key, sets[key]) if key is not None else None
    await db.rollback()
    return existing, item_id


async def record_ideas(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    ideas: SceneIdeas,
    *,
    origin: Origin,
    request: str,
) -> SceneSetEvent:
    from app.services import scene_pictures  # noqa: PLC0415

    rec = new_record(
        ideas, origin=origin, request=request, max_pictures=scene_pictures.offer(owner_id)
    )
    return await record_sets(db, thread_id, owner_id, {str(set_id): rec})


async def record_sets(
    db: AsyncSession, thread_id: str, owner_id: uuid.UUID, records: dict[str, dict[str, Any]]
) -> SceneSetEvent:
    """Write new sets together, one event each, in order; the first one's view. When any of them
    is already there (a racing duplicate that also proposed), nothing is written and it is
    returned."""
    thread, sets = await _locked(db, thread_id, owner_id)
    key = next((key for key in records if key in sets), None)
    if key is not None:
        return _view(key, sets[key])
    sets.update(records)
    return await _save(db, thread, sets, *records)


async def answer_pick(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    body: ScenePickBody,
) -> SceneSetEvent:
    thread, sets = await _locked(db, thread_id, owner_id)
    rec = _rec(sets, set_id)
    answer = body.normal_form()
    if rec["answer"] is not None:
        if rec["answer"] != answer:
            raise HTTPException(409, "This set was already answered")
        return _view(str(set_id), rec)
    cap = rec.get("max_scenes", MAX_SCENES)
    if len(body.picks) + len(body.own) > cap:
        raise HTTPException(422, f"Pick at most {cap} scenes")
    picked = {str(p.scene_id): p.prompt for p in body.picks}
    unknown = picked.keys() - {row["id"] for row in rec["scenes"]}
    if unknown:
        raise HTTPException(404, "Scene not found")
    for row in rec["scenes"]:
        if row["id"] in picked:
            row.update(state="making", prompt=picked[row["id"]] or row["shows"])
        else:
            row["state"] = "passed"
    for index, prompt in enumerate(body.own):
        rec["scenes"].append(
            {
                "id": str(uuid.uuid5(ATTEMPT_NAMESPACE, f"{set_id}:own:{index}")),
                "title": prompt[:60],
                "shows": prompt,
                "mode": "cover",
                "quote": "",
                "quote_start_s": None,
                "quote_end_s": None,
                "start_s": None,
                "length_s": None,
                "own": True,
                "prompt": prompt,
                "state": "making",
                "attempt": 0,
                "operation_id": None,
                "placement_id": None,
                "error_code": None,
                "retryable": False,
            }
        )
    rec["answer"] = answer
    # Her yes covers what the card showed, never more: a set opened with none offered stays none.
    rec["pictures"] = rec.get("max_pictures", 0) if body.pictures else 0
    return await _save(db, thread, sets, str(set_id), role="user")


def _photo_subject(value: object) -> tuple[str, str] | None:
    if isinstance(value, dict) and value.get("name") and value.get("kind") in ("person", "place"):
        return str(value["name"]), str(value["kind"])
    return None


def row_spec(row: dict[str, Any], rec: dict[str, Any]) -> SceneSpec:
    from app.services.scene_duration import requested_seconds  # noqa: PLC0415

    creator_prompt = row["own"] or row["prompt"] != row["shows"]
    return SceneSpec(
        title=row["title"],
        prompt=row["prompt"],
        mode=row["mode"],
        quote=row["quote"],
        start_s=row["start_s"],
        length_s=row["length_s"],
        own=row["own"],
        prompt_by_creator=creator_prompt,
        requested_s=requested_seconds(row["prompt"]) if creator_prompt else row.get("requested_s"),
        pictures=rec.get("pictures", 0),
        photo=_photo_subject(row.get("photo")),
        window_booked=bool(row["own"]) and row.get(BOOKED_KEY) == row["attempt"],
    )


def windows_held(
    sets: dict[str, Any], set_id: str, scene_id: str
) -> tuple[tuple[float, float], ...]:
    """The windows the thread's other scenes being made hold now, on the set's clock (KRI-1731):
    an idea its proposed window, an own prompt the window booked for its attempt (or recorded
    with its operation). A ready scene is a card in the draft, which the backend reads itself; a
    failed or undone one holds nothing."""
    held: list[tuple[float, float]] = []
    for key, rec in sets.items():
        for row in rec["scenes"]:
            if row["state"] != "making" or (key == set_id and row["id"] == scene_id):
                continue
            start, length = row.get("start_s"), row.get("length_s")
            current = not row["own"] or row.get(BOOKED_KEY) == row["attempt"] or row["operation_id"]
            if current and start is not None and length:
                held.append((float(start), float(start) + float(length)))
    return tuple(sorted(held))


async def _book(
    row: dict[str, Any],
    sets: dict[str, Any],
    set_id: str,
    item_id: uuid.UUID,
    choose_window: ChooseWindow | None,
) -> str | None:
    """Book an own prompt's window for its attempt, under the thread lock and before anything is
    paid for (KRI-1731). Returns the failure code when no sentence is free."""
    if not row["own"] or choose_window is None or row.get(BOOKED_KEY) == row["attempt"]:
        return None
    from app.services.scene_duration import requested_seconds  # noqa: PLC0415

    taken = windows_held(sets, set_id, row["id"])
    chosen = await run_in_threadpool(
        choose_window, item_id, taken, requested_seconds(row["prompt"])
    )
    if chosen is None:
        return None
    if isinstance(chosen, str):
        return chosen
    row.update(start_s=chosen[0], length_s=chosen[1], **{BOOKED_KEY: row["attempt"]})
    return None


async def begin_make(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
    *,
    choose_window: ChooseWindow | None = None,
) -> tuple[SceneSetEvent | None, SceneSpec, int, uuid.UUID]:
    """``(receipt, spec, attempt, item_id)``: a scene that needs no making returns its set.

    A ``failed`` scene whose attempt released its reservation starts the next attempt and shows
    ``making``. A scene already ``making`` repeats its own attempt, which finds its operation.
    A scene the creator did not pick is refused: nothing is spent before the pick.

    An own prompt names no passage (KRI-1731). Before its attempt pays for a design, its window
    is chosen here (``choose_window``: the backend's quick, model-free read of the take, the
    first free sentence clear of every card and of ``windows_held``) and booked on the row for
    that attempt, under the thread lock. Two own prompts made at once are booked one after the
    other, whatever their order, so the second never takes the first's sentence; a repeat after
    a lost request keeps the window its design was made for. No sentence free: the row fails
    (``no_room``, retryable) and nothing is designed.
    """
    thread, sets = await _locked(db, thread_id, owner_id)
    rec = _rec(sets, set_id)
    row = _scene(rec, scene_id)
    item_id = thread.active_plan_item_id
    if row["state"] in ("idea", "passed"):
        raise HTTPException(409, "Pick this scene first")
    if row["state"] in ("ready", "undone"):
        return _view(str(set_id), rec), row_spec(row, rec), row["attempt"], item_id
    now = datetime.now(UTC)
    refused: str | None = None
    if row["state"] == "failed":
        if not row["retryable"]:
            raise HTTPException(409, "This scene cannot be made again")
        # The new attempt has no operation yet: the lease below must cover its paid design too.
        row.update(
            state="making",
            attempt=row["attempt"] + 1,
            operation_id=None,
            error_code=None,
            retryable=False,
            pictures_made=0,
            pictures_note=None,
            frames=None,
            frames_codes=[],
        )
        row["lease_until"] = (now + MAKE_LEASE).isoformat()
        refused = await _book(row, sets, str(set_id), item_id, choose_window)
        if refused is not None:
            row.update(state="failed", error_code=refused, retryable=True)
        view = await _save(db, thread, sets, str(set_id))
        if refused is not None:
            return view, row_spec(row, rec), row["attempt"], item_id
    elif row["operation_id"] is None:
        # Until the first request records an operation, a repeat (a relaunch while the paid
        # design runs) waits instead of paying for a second design of the same attempt.
        if datetime.fromisoformat(row.get("lease_until") or now.isoformat()) > now:
            view = _view(str(set_id), rec)
            await db.rollback()
            return view, row_spec(row, rec), row["attempt"], item_id
        row["lease_until"] = (now + MAKE_LEASE).isoformat()
        refused = await _book(row, sets, str(set_id), item_id, choose_window)
        if refused is not None:
            row.update(state="failed", error_code=refused, retryable=True)
            view = await _save(db, thread, sets, str(set_id))
            return view, row_spec(row, rec), row["attempt"], item_id
        thread.state = {**(thread.state or {}), STATE_KEY: sets}
        await db.commit()
    spec, attempt = row_spec(row, rec), row["attempt"]
    await db.rollback()  # the backend call must not run under the thread lock
    return None, spec, attempt, item_id


async def finish_make(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
    attempt: int,
    *,
    made: scene_backend.SceneMade,
) -> SceneSetEvent:
    """Settle one attempt. ``failed`` is retryable (the reservation was released), ``unknown`` is
    not (the provider may have been paid), and an operation still in flight stays ``making``."""
    thread, sets = await _locked(db, thread_id, owner_id)
    rec = _rec(sets, set_id)
    row = _scene(rec, scene_id)
    if row["attempt"] != attempt or not settle_row(row, made):
        return _view(str(set_id), rec)
    return await _save(db, thread, sets, str(set_id))


def settle_row(row: dict[str, Any], made: scene_backend.SceneMade) -> bool:
    """Write one attempt's outcome on its ``making`` row; False when the row shows nothing new."""
    if row["state"] != "making":
        return False
    operation = str(made.operation_id) if made.operation_id else None
    window = (
        {"start_s": made.start_s, "length_s": made.length_s} if made.start_s is not None else {}
    )
    pictures = {"pictures_made": made.pictures_made, "pictures_note": made.pictures_note}
    frames = {"frames": made.frames, "frames_codes": list(made.frames_codes)}
    if made.state == "making":
        # A scene made before the video says so, with what its frame check did: the phone stops
        # asking about a row only when an event tells it nothing is left to make.
        seen = {**window, **pictures, **(frames if made.waits_for_video else {})}
        if (
            operation == row["operation_id"]
            and row.get("waits_for_video", False) == made.waits_for_video
            and all(row.get(k) == v for k, v in seen.items())
        ):
            return False
        row.update(operation_id=operation, waits_for_video=made.waits_for_video, **seen)
    elif made.state == "ready":
        row.update(
            **window,
            **pictures,
            **frames,
            waits_for_video=False,
            **({"mode": "clip"} if made.clip else {}),
            state="ready",
            operation_id=operation,
            placement_id=made.placement_id,
            error_code=None,
            retryable=False,
        )
    else:
        row.update(
            **pictures,
            **frames,
            waits_for_video=False,
            state="failed",
            operation_id=operation,
            error_code=made.failure_code or "generation_failed",
            retryable=made.state == "failed",
        )
    return True


async def next_planned(
    db: AsyncSession, thread_id: str, owner_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID] | None:
    """``(set id, scene id)`` of the first planned row still to be made before the thread's first
    video, the named set first as the first render takes them (KRI-1716), or None."""
    _thread, sets = await _locked(db, thread_id, owner_id)
    await db.rollback()
    for key, rec in sorted(sets.items(), key=lambda kv: kv[1].get("planned") != "named"):
        if not rec.get("planned") or rec.get("video") is not None:
            continue
        for row in rec["scenes"]:
            if row["state"] == "making" and not row.get("waits_for_video", False):
                return uuid.UUID(key), uuid.UUID(row["id"])
    return None


async def begin_undo(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
) -> tuple[SceneSetEvent | None, str | None, uuid.UUID]:
    """``(receipt, placement id, item id)``: an already undone scene returns its set."""
    thread, sets = await _locked(db, thread_id, owner_id)
    rec = _rec(sets, set_id)
    row = _scene(rec, scene_id)
    if row["state"] == "undone":
        return _view(str(set_id), rec), None, thread.active_plan_item_id
    if row["state"] != "ready":
        raise HTTPException(409, "Only a finished scene can be undone")
    placement_id, item_id = row["placement_id"], thread.active_plan_item_id
    await db.rollback()  # the backend call must not run under the thread lock
    return None, placement_id, item_id


async def finish_undo(
    db: AsyncSession,
    thread_id: str,
    owner_id: uuid.UUID,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
) -> SceneSetEvent:
    thread, sets = await _locked(db, thread_id, owner_id)
    rec = _rec(sets, set_id)
    row = _scene(rec, scene_id)
    if row["state"] != "ready":
        return _view(str(set_id), rec)
    row.update(state="undone", error_code=None, retryable=False)
    return await _save(db, thread, sets, str(set_id))
