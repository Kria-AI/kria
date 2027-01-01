"""A new version of the video keeps the scenes Kria made, over the same words (KRI-1864).

A re-plan ("redo") makes the whole video again. The scenes a creator placed in the edit they have
now come along: the same file, the same card (id, trim, mode, position), no new scene and no
charge. A scene is tied to the WORDS under it, never to a second of the old video:

* **Talking**: the clip the creator speaks in and the seconds of that clip where the words are
  said. The same second of the same clip is the same spoken word, however the new version cuts
  the take, and however often the phrase is repeated.
* **Voiceover**: the words themselves and which of their occurrences it was. A cleanup rewrites
  the recording's clock, so its seconds say nothing across versions.

``in_edit`` reads the scenes when the new version is planned, from the edit as the creator left
it, so a scene taken out is never seen again. They travel with the approved draft to the job
(``FIELD`` on its candidates). ``on_take`` and ``on_voiceover`` turn it into cards while the video
is made, and never move, shorten or replace a scene that does not fit: it is left out with a
``Reason``. ``settle`` reads the finished video itself, so whatever dropped a scene, it is named
to the creator, and the asset stays in their Visuals.

Not carried: a scene that pauses the take (KRI-1715) and a Montage's scene clip (KRI-1717). Both
move everything after them, so the plan says they stay behind.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

import structlog
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import Job

log = structlog.get_logger()

FIELD = "carried_scenes"
MAX_SCENES = 24
_EPS = 1e-3
# Two windows this close touch: a scene is put at its words, whose times are rounded.
_TOUCH_S = 0.01
# One frame of the render: a scene may end this far past the video's last frame.
_FRAME_S = 1 / 30
# The compiler never shows a shorter full-screen card (`phone_subtitled_plan._MIN_FULLSCREEN_S`).
_MIN_SHOWN_S = 0.3

Reason = Literal[
    # Known when the version is planned.
    "paused",  # it pauses the take
    "montage",  # it is a clip of a Montage
    "format",  # the new version does not play the words it is tied to
    "no_words",  # nothing is said under it, so there is nothing to tie it to
    # Known when the video is made.
    "clip_gone",  # the clip the words are said in does not carry the new version
    "words_gone",  # the words are not said in it
    "words_unclear",  # they are said more or fewer times, and nothing tells which one it was
    "overlaps_card",  # another picture is there now
    "past_end",  # the video ends before the scene does
    "asset_gone",  # it was deleted from their Visuals meanwhile
    "not_shown",  # the render dropped it
]


class SaidWord(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = Field(max_length=200)
    # Talking: seconds of the original clip. Voiceover: seconds of the video it was read from.
    start_s: float
    end_s: float
    # Where the word starts in the scene, in seconds after the scene does (negative: before it).
    at_s: float


class CarriedScene(BaseModel):
    """One placed scene, as the approved draft pins it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    card_id: str = Field(min_length=1, max_length=80)
    asset_id: str
    gcs_path: str
    generation: str
    title: str = Field(max_length=200)
    # Why it stays behind, when that is known before the video is made.
    stays: Reason | None = None
    host: Literal["talking", "voiceover", "montage"]
    media_id: str | None = None
    words: tuple[SaidWord, ...] = Field(default=(), max_length=200)
    # Voiceover: which occurrence of the words it lay over, and how many there were.
    occurrence: int = 0
    occurrences: int = 1
    length_s: float = 0.0
    trim_start_s: float = 0.0
    display_mode: Literal["pip", "fullscreen"] = "fullscreen"
    # The editor row's own look fields (position, size, order, crop, tilt), untouched.
    look: dict[str, Any] = Field(default_factory=dict)


_LOOK_FIELDS = ("x_frac", "y_frac", "scale", "z", "source_crop", "editor_style")

# What becomes of a live ask for scenes. Of the ones made for it that the creator's edit still
# showed: all are in the new version, some, or none. "out": the edit showed none of them any more
# (the creator took them out). "not_made": none was made yet.
AskState = Literal["kept", "some", "stays", "out", "not_made"]


class Carried(BaseModel):
    """What the approved draft pins (`of_draft`)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    scenes: tuple[CarriedScene, ...] = Field(default=(), max_length=MAX_SCENES)
    # The live asks the Main Creator read as asks for a scene: requirement id -> the Visuals ids
    # of the scenes made for it. The ask itself stays in the request (`kria.scene_remake`).
    asks: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # The generation of the video ``scenes`` were read from: a Save since then makes a new one.
    generation: str = ""
    # Scenes picked before the first video, while there is none yet: Visuals id -> file. The
    # first video places them itself (`planned_scenes`), so they are neither kept nor gone.
    first: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def load(cls, raw: object) -> Carried:
        """A stored value; empty for a draft or a job that has none."""
        return cls.model_validate(raw) if isinstance(raw, dict) else cls()

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)

    def states(self, settled: Settled | None = None) -> dict[str, AskState]:
        """Each linked ask as the plan has it, or (``settled``) as the finished video does."""
        in_edit = {scene.asset_id for scene in self.scenes} | self.first.keys()
        there = {
            scene.asset_id
            for scene in (self.scenes if settled is None else settled.kept)
            if scene.stays is None
        } | (self.first.keys() if settled is None else set(settled.first))

        def state(assets: tuple[str, ...]) -> AskState:
            if not assets:
                return "not_made"
            shown = [asset in there for asset in assets if asset in in_edit]
            if not shown:
                return "out"
            return "kept" if all(shown) else "some" if any(shown) else "stays"

        return {ask: state(assets) for ask, assets in self.asks.items()}


def of_draft(document: Any) -> Carried:
    """What a draft (its document or its stored snapshot) pins. It lives in the draft's server
    record, ``brief_coverage``, which a client can read and never write."""
    coverage = (
        document.get("brief_coverage") if isinstance(document, dict) else document.brief_coverage
    )
    return Carried.load((coverage or {}).get(FIELD))


# -- what is in the edit now -----------------------------------------------------------------------


def _real(words: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """``words`` without the "um"s: one version has them and the next one cut them."""
    from app.pipeline.silence_cut import is_filler_token  # noqa: PLC0415

    return [word for word in words if not is_filler_token(str(word["text"]))]


@dataclass(frozen=True)
class _Said:
    """The real words an edit plays: on their own clock, and (``speech_s``) on its speech clock."""

    media_id: str | None
    words: tuple[Mapping[str, Any], ...]
    video_s: float


def _talking_words(ed: Any, edit: dict[str, Any], on_speech: Any) -> _Said:
    from app.pipeline.phone_subtitled_plan import speaker_binding_from_recipe  # noqa: PLC0415
    from app.services.phone_sources import (  # noqa: PLC0415
        PHONE_SOURCES_FIELD,
        PhoneSourceBinding,
    )
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415
    from app.services.transcript_source import validated_words  # noqa: PLC0415

    plan = ed.job.assembly_plan or {}
    recipe = _pinned_recipe(plan, ed.variant_key)
    if recipe is None:
        return _Said(None, (), 0.0)
    bindings = tuple(
        PhoneSourceBinding.model_validate(row) for row in plan.get(PHONE_SOURCES_FIELD) or []
    )
    try:
        media_id = speaker_binding_from_recipe(recipe, bindings).media_id
    except ValueError:
        media_id = None
    words = tuple(
        {
            "text": word["word"],
            "start_s": float(word["start_s"]),
            "end_s": float(word["end_s"]),
            "speech_s": on_speech.speech(float(word["start_s"])),
            "speech_end_s": on_speech.speech(float(word["end_s"])),
        }
        for word in validated_words(edit.get("overlay_transcript"), key="text") or []
        if on_speech.plays(float(word["start_s"]), float(word["end_s"]))
    )
    return _Said(media_id, tuple(_real(words)), float(recipe.duration))


def _voice_words(ed: Any) -> _Said:
    from app.services.scene_host import voiceover_take  # noqa: PLC0415

    spoken, video_s = voiceover_take(ed.job.assembly_plan or {}, ed.variant)
    words = tuple(
        {**w, "speech_s": w["start_s"], "speech_end_s": w["end_s"]} for w in _real(spoken)
    )
    return _Said(None, words, video_s)


@dataclass(frozen=True)
class MadeScene:
    """A scene Kria made for this video, in it now or not."""

    asset_id: str
    title: str
    prompt: str
    in_edit: bool
    # What the creator says where it was made for, and where it lies now, when known.
    said: tuple[str, ...] = ()
    # The takes whose words it lies over now.
    takes: tuple[str, ...] = ()


@dataclass(frozen=True)
class InEdit:
    scenes: tuple[CarriedScene, ...]
    # Every scene made for the video, those in the edit first.
    made: tuple[MadeScene, ...]
    # `Carried.generation` and `Carried.first`.
    generation: str = ""
    first: dict[str, str] = field(default_factory=dict)


def in_edit(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, editor_state: Any = None
) -> InEdit | None:
    """The scenes the creator's edit shows now, in the order they play, and every scene made for
    it. None when Kria made none, or scenes are switched off.

    ``editor_state`` is what the phone held when they sent the message (their unsaved edits)."""
    from app.kria.editor_head import variant_baseline  # noqa: PLC0415
    from app.models import PlanItem  # noqa: PLC0415
    from app.services import planned_scenes, scene_placement  # noqa: PLC0415
    from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415

    if not generated_scenes_available(owner_id):
        return None
    assets = _made_for(db, owner_id, item_id)
    if not assets:
        return None
    generation, first = "", {}
    try:
        ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    except scene_placement.PlacementRefused:
        # No edit to read: a new version that failed before it made a video still says which
        # scenes it was to show.
        item = db.get(PlanItem, item_id)
        job = db.get(Job, item.current_job_id) if item and item.current_job_id else None
        stored = Carried.load((job.all_candidates or {}).get(FIELD)) if job else Carried()
        scenes = _again(db, owner_id, item_id, stored)
        if job is not None:
            waiting = planned_scenes.ready_for_job(lambda: nullcontext(db), job_id=str(job.id))
            first = {scene.asset_id: scene.gcs_path for scene in waiting}
    else:
        scenes = _scenes_of(db, ed, assets, editor_state)
        generation = variant_baseline(ed.variant)
    shown = {scene.asset_id for scene in scenes} | first.keys()
    over: dict[str, list[str]] = {}
    takes: dict[str, list[str]] = {}
    for scene in scenes:
        over.setdefault(scene.asset_id, []).append(" ".join(word.text for word in scene.words))
        if scene.media_id:
            takes.setdefault(scene.asset_id, []).append(scene.media_id)
    made = [
        MadeScene(
            str(asset.id),
            title,
            prompt,
            str(asset.id) in shown,
            tuple(filter(None, (made_for, *over.get(str(asset.id), ())))),
            tuple(takes.get(str(asset.id), ())),
        )
        for asset, title, prompt, made_for in assets
    ]
    made.sort(key=lambda scene: not scene.in_edit)
    return InEdit(tuple(scenes), tuple(made), generation, first)


def at_approval(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, pinned: Carried
) -> list[CarriedScene]:
    """``pinned.scenes`` when the creator approves: they may have saved their edit, or taken a
    scene out, while the plan waited."""
    from app.services import scene_placement  # noqa: PLC0415

    try:
        ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    except scene_placement.PlacementRefused:
        return _again(db, owner_id, item_id, pinned)
    return _scenes_of(db, ed, _made_for(db, owner_id, item_id), None)


def _again(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, carried: Carried
) -> list[CarriedScene]:
    """The scenes an earlier plan pinned, for another one, without the ones the creator took out
    in the chat since. A scene that stayed behind only for that plan's format is judged again."""
    out = _taken_out(db, owner_id, item_id) if carried.scenes else set()
    return [
        scene.model_copy(update={"stays": None}) if scene.stays == "format" else scene
        for scene in carried.scenes
        if scene.card_id not in out
    ]


def _taken_out(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> set[str]:
    """The cards of the scenes the creator took out in the chat (`scene_set.finish_undo`)."""
    from app.kria.scene_set import STATE_KEY  # noqa: PLC0415
    from app.models import CreationThread  # noqa: PLC0415

    states = db.scalars(
        select(CreationThread.state[STATE_KEY]).where(
            CreationThread.creator_id == owner_id,
            CreationThread.active_plan_item_id == item_id,
        )
    )
    return {
        row["placement_id"]
        for sets in states
        for rec in (sets or {}).values()
        for row in rec["scenes"]
        if row["state"] == "undone" and row.get("placement_id")
    }


class _Made(NamedTuple):
    asset: Any
    title: str
    prompt: str
    # What was said where it was made for; "" when it was made for no words.
    made_for: str


def _passage(prompt: str, request: Mapping[str, Any]) -> str:
    """The words the scene was designed over. A Montage has none, and its design holds the
    creator's prompt in their place (`scene_clips.prompt_passage`)."""
    design = (request.get("frame_check") or {}).get("design") or {}
    words = " ".join(str(word.get("text") or "") for word in design.get("passage") or ())
    return "" if " ".join(prompt.split()).startswith(words) else words


def _made_for(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[_Made]:
    """Every ready scene of the item, the newest first."""
    from app.models import GeneratedMediaOperation, PlanItemAsset  # noqa: PLC0415
    from app.services.generated_scenes import GENERATED_SCENE_SOURCE  # noqa: PLC0415

    rows = db.execute(
        select(
            PlanItemAsset,
            GeneratedMediaOperation.editable_title,
            GeneratedMediaOperation.request_metadata,
        )
        .outerjoin(GeneratedMediaOperation, GeneratedMediaOperation.asset_id == PlanItemAsset.id)
        .where(
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.status == "ready",
            PlanItemAsset.gcs_generation.is_not(None),
            PlanItemAsset.analysis["source"].astext == GENERATED_SCENE_SOURCE,
        )
        .order_by(PlanItemAsset.created_at.desc(), PlanItemAsset.id)
    )
    return [
        _Made(
            asset,
            str(title or (asset.analysis or {}).get("description") or "").strip()[:200],
            prompt := str((request or {}).get("prompt") or "").strip(),
            _passage(prompt, request or {}),
        )
        for asset, title, request in rows
    ]


def _scenes_of(
    db: Session, ed: Any, assets: Sequence[_Made], editor_state: Any
) -> list[CarriedScene]:
    from app.kria.editor_head import current_bases  # noqa: PLC0415
    from app.services import scene_placement  # noqa: PLC0415
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        EditorStateStaleError,
        EditorStateUnsavedEditsError,
        client_state_payload,
        load_seen_draft,
    )

    head = scene_placement._head(db, ed, lock=False)
    if head is not None and head.base_job_id != ed.job.id:
        head = None
    held = (head.snapshot_json or {}) if head is not None else {}
    # The phone names the cards it holds only when they are not the saved video's.
    held_cards = editor_state is not None and "media_overlays" in client_state_payload(editor_state)
    pinned = of_draft(held)
    if (
        held.get("kind") == "strategy"
        and pinned.generation in current_bases(ed.job, ed.variant)
        and not held_cards
    ):
        # A plan for a new version is waiting, or was turned down. It took the place of the
        # creator's own unsaved draft, which only this list still remembers, until they Save.
        return _again(db, ed.thread.creator_id, ed.item.id, pinned)

    def edit(**client: Any) -> dict[str, Any]:
        base = scene_placement.edit_base(ed.job, ed.variant, head, ed.host, **client)
        return base.projected

    try:
        shown = (
            edit(client_state=editor_state, seen_draft=load_seen_draft(db, head, editor_state))
            if editor_state is not None
            else edit()
        )
    except (EditorStateStaleError, EditorStateUnsavedEditsError):
        # The phone's edits are to a video, or a draft, that is no longer the current one.
        shown = edit()
    return _capture(ed, shown, assets)


def _capture(ed: Any, edit: dict[str, Any], assets: Sequence[_Made]) -> list[CarriedScene]:
    """The scenes in ``edit``. Only a card that shows a scene made for this video counts, so one
    the creator took out is simply not here."""
    from app.pipeline.phone_scene_segments import is_segment_row  # noqa: PLC0415
    from app.services import scene_placement  # noqa: PLC0415

    shown = _shown(ed, edit, assets)
    if not shown:
        return []
    on_speech = scene_placement.clock(ed, edit)
    said = (
        _talking_words(ed, edit, on_speech)
        if ed.host == "talking"
        else _voice_words(ed)
        if ed.host == "voiceover"
        else _Said(None, (), 0.0)
    )
    scenes: list[CarriedScene] = []
    for card_id, row, asset, title in shown:
        base: dict[str, Any] = {
            "card_id": card_id,
            "asset_id": str(asset.id),
            "gcs_path": asset.gcs_path,
            "generation": str(asset.gcs_generation),
            "title": title,
            "host": ed.host,
        }
        if ed.host == "montage" or is_segment_row(row):
            stays = "montage" if ed.host == "montage" else "paused"
            scenes.append(CarriedScene(**base, stays=stays))
            continue
        try:
            scenes.append(CarriedScene(**base, **_over(row, asset, ed.host, said, on_speech)))
        except Exception:  # noqa: BLE001 - one card never costs the answer, or the others
            # It stays behind by itself, and the plan says so.
            log.warning("carried_scene_unread", card_id=card_id, exc_info=True)
            scenes.append(CarriedScene(**base, stays="not_shown"))
    return scenes


def _over(
    row: Mapping[str, Any], asset: Any, host: str, said: _Said, on_speech: Any
) -> dict[str, Any]:
    """What a placed card says about its scene: the words it lies over, and how it looks."""
    start_s = float(row["start_s"])
    trim_s = float(row.get("clip_trim_start_s") or 0.0)
    # What the video really shows of it: never past the video or the scene's last frame.
    length_s = min(float(row["end_s"]), said.video_s) - start_s
    if isinstance(duration := (asset.analysis or {}).get("duration_s"), (int, float)):
        length_s = min(length_s, float(duration) - trim_s)
    on = on_speech.to_speech(start_s)
    under = [
        word
        for word in said.words
        if on - _EPS <= (word["speech_s"] + word["speech_end_s"]) / 2 < on + length_s
    ]
    nowhere = not _keys(under) or (host == "talking" and said.media_id is None)
    occurrence, occurrences = (
        _which(under, said.words) if host == "voiceover" and not nowhere else (0, 1)
    )
    return {
        "stays": "no_words" if nowhere else None,
        "media_id": said.media_id,
        "words": tuple(
            SaidWord(
                text=word["text"][:200],
                start_s=round(word["start_s"], 3),
                end_s=round(word["end_s"], 3),
                at_s=round(word["speech_s"] - on, 3),
            )
            for word in under[:200]
        ),
        "occurrence": occurrence,
        "occurrences": occurrences,
        "length_s": round(length_s, 3),
        "trim_start_s": trim_s,
        "display_mode": "fullscreen" if row.get("display_mode") == "fullscreen" else "pip",
        "look": {key: row[key] for key in _LOOK_FIELDS if row.get(key) is not None},
    }


def _shown(
    ed: Any, edit: dict[str, Any], assets: Sequence[_Made]
) -> list[tuple[str, dict[str, Any], Any, str]]:
    """``(card id, row, asset, title)`` of every scene ``edit`` shows, in play order. A Montage
    has no card: its scene is a clip, known by its Visuals id."""
    from app.services.scene_clips import scene_sources  # noqa: PLC0415

    if ed.host == "montage":
        clips = scene_sources(edit)
        return [
            (f"scene-{asset.id}", {}, asset, title)
            for asset, title, *_ in assets
            if str(asset.id) in clips
        ][:MAX_SCENES]
    by_path = {asset.gcs_path: (asset, title) for asset, title, *_ in assets}
    rows = [
        row
        for row in edit.get("media_overlays") or []
        if isinstance(row, dict) and row.get("id") and row.get("src_gcs_path") in by_path
    ]
    return [
        (str(row["id"]), row, *by_path[row["src_gcs_path"]])
        for row in sorted(rows, key=lambda row: float(row.get("start_s") or 0.0))
    ][:MAX_SCENES]


def _asset_ids(media_ids: Iterable[str]) -> list[uuid.UUID]:
    ids = []
    for media_id in media_ids:
        try:
            ids.append(uuid.UUID(str(media_id)))
        except ValueError:
            continue
    return ids


# -- where the same words are now ------------------------------------------------------------------


def _keys(words: Iterable[Mapping[str, Any]]) -> list[tuple[int, str]]:
    """Each word's index and its bare form; a word that is only punctuation has none."""
    from app.text_fold import word_key  # noqa: PLC0415

    return [(i, key) for i, word in enumerate(words) if (key := word_key(str(word["text"])))]


def _runs(said: Sequence[Mapping[str, Any]], words: Sequence[Mapping[str, Any]]) -> list[int]:
    """Where ``said`` starts in ``words``, each time it is said word for word."""
    wanted, heard = [key for _, key in _keys(said)], _keys(words)
    flat = [key for _, key in heard]
    return [
        heard[at][0]
        for at in range(len(flat) - len(wanted) + 1)
        if wanted and flat[at : at + len(wanted)] == wanted
    ]


def _which(
    under: Sequence[Mapping[str, Any]], words: Sequence[Mapping[str, Any]]
) -> tuple[int, int]:
    """Which of its occurrences in ``words`` the passage ``under`` is, and how many there are."""
    first = under[_keys(under)[0][0]]
    runs = _runs(under, words)
    return [words[run] is first for run in runs].index(True), len(runs)


@dataclass
class _Room:
    """The windows of the finished video that are taken, and what became of each scene."""

    video_s: float
    taken: list[tuple[float, float]]
    placed: list[dict[str, Any]]
    left_out: list[dict[str, str]]

    def leave(self, scene: CarriedScene, reason: Reason) -> None:
        self.left_out.append({"card_id": scene.card_id, "reason": reason})

    def window(self, scene: CarriedScene, start_s: float) -> tuple[float, float] | Reason:
        """The scene's whole window from ``start_s``: it is never shortened or moved to fit."""
        # A scene that began a moment before its first word begins with the video when the
        # silence before that word is gone.
        start_s = max(start_s, 0.0)
        end_s = start_s + scene.length_s
        if scene.length_s < _MIN_SHOWN_S or end_s > self.video_s + _FRAME_S:
            return "past_end"
        end_s = min(end_s, self.video_s)
        # Two that touch meet at one second: for the least overlap the compiler refuses every
        # picture of the video.
        for a, b in self.taken:
            if 0 < b - start_s <= _TOUCH_S:
                start_s = b
            if 0 < end_s - a <= _TOUCH_S:
                end_s = a
        if any(a < end_s and start_s < b for a, b in self.taken):
            return "overlaps_card"
        return start_s, end_s

    def take(self, scene: CarriedScene, start_s: float, end_s: float) -> None:
        self.taken.append((start_s, end_s))
        self.placed.append(
            {"card_id": scene.card_id, "start_s": round(start_s, 3), "end_s": round(end_s, 3)}
        )

    @property
    def receipt(self) -> dict[str, Any]:
        return {"placed": self.placed, "left_out": self.left_out}


def _card(scene: CarriedScene, start_s: float, end_s: float) -> Any:
    from app.pipeline.phone_subtitled_lanes import SubtitledOverlayCard  # noqa: PLC0415
    from app.services.phone_subtitled_editor import _card_style  # noqa: PLC0415

    return SubtitledOverlayCard(
        id=scene.card_id,
        media_id=scene.asset_id,
        gcs_path=scene.gcs_path,
        generation=scene.generation,
        start_s=start_s,
        end_s=end_s,
        kind="video",
        source_start_s=scene.trim_start_s,
        display_mode=scene.display_mode,
        **{key: value for key, value in scene.look.items() if key != "editor_style"},
        **_card_style(scene.look, scene.display_mode),
    )


def on_take(
    scenes: Sequence[CarriedScene],
    *,
    media_id: str,
    keep: Sequence[tuple[float, float]],
    taken: Sequence[tuple[float, float]] = (),
) -> tuple[list[Any], dict[str, Any]]:
    """The scenes as cards of a Talking video, and what became of each.

    ``media_id`` is the clip the creator speaks in, ``keep`` the seconds of it the video plays,
    and ``taken`` the cards already there, on the clip's own seconds like the cards returned (the
    lanes are moved onto the cut afterwards, `remap_lanes_for_cut`). The words must still be
    said: a cut inside the passage leaves the scene out, unless it only took an "um" or a
    silence."""
    from app.pipeline.phone_scene_segments import cut_time, original_time  # noqa: PLC0415
    from app.services.scene_placement import Clock  # noqa: PLC0415

    keep = [(float(a), float(b)) for a, b in keep]
    clock = Clock(keep=tuple(keep), pauses=())
    room = _Room(
        video_s=sum(b - a for a, b in keep),
        taken=[(cut_time(a, keep), cut_time(b, keep)) for a, b in taken],
        placed=[],
        left_out=[],
    )

    def start_of(scene: CarriedScene) -> float | Reason:
        if scene.host != "talking":
            return "format"
        if scene.media_id != media_id:
            return "clip_gone"
        if not all(clock.plays(word.start_s, word.end_s) for word in scene.words):
            return "words_gone"
        first = scene.words[0]
        return cut_time(first.start_s, keep) - first.at_s

    def card_of(scene: CarriedScene, start_s: float, end_s: float) -> Any:
        return _card(scene, original_time(start_s, keep), original_time(end_s, keep))

    return _laid(scenes, room, start_of, card_of), room.receipt


def on_voiceover(
    scenes: Sequence[CarriedScene],
    *,
    words: Sequence[Mapping[str, Any]],
    video_s: float,
    taken: Sequence[tuple[float, float]] = (),
) -> tuple[list[Any], dict[str, Any]]:
    """The scenes as cards of a Voiceover video, and what became of each. ``words`` are what the
    voice says now, on the video's clock."""
    room = _Room(
        video_s=float(video_s),
        taken=[(float(a), float(b)) for a, b in taken],
        placed=[],
        left_out=[],
    )
    words = _real(words)

    def start_of(scene: CarriedScene) -> float | Reason:
        if scene.host != "voiceover":
            return "format"
        said = [word.model_dump() for word in scene.words]
        runs = _runs(said, words)
        if not runs:
            return "words_gone"
        if len(runs) != scene.occurrences:
            return "words_unclear"
        first = said[_keys(said)[0][0]]
        return float(words[runs[scene.occurrence]]["start_s"]) - first["at_s"]

    return _laid(scenes, room, start_of, _card), room.receipt


def _laid(
    scenes: Sequence[CarriedScene],
    room: _Room,
    start_of: Callable[[CarriedScene], float | Reason],
    card_of: Callable[[CarriedScene, float, float], Any],
) -> list[Any]:
    """The card of every scene whose words are there (``start_of``: when, or why not) and whose
    window is free, in ``room``. One that fails is left out by itself."""
    cards = []
    for scene in scenes:
        try:
            at = scene.stays or start_of(scene)
            window = at if isinstance(at, str) else room.window(scene, at)
            if isinstance(window, str):
                room.leave(scene, window)
                continue
            cards.append(card_of(scene, *window))
        except Exception:  # noqa: BLE001 - one scene never costs the others
            log.warning("carried_scene_failed", card_id=scene.card_id, exc_info=True)
            room.leave(scene, "not_shown")
            continue
        room.take(scene, *window)
    return cards


def place(
    open_session: Callable[[], AbstractContextManager[Session]],
    stored: object,
    placer: Callable[[Sequence[CarriedScene]], tuple[list[Any], dict[str, Any]]],
) -> tuple[list[Any], dict[str, Any] | None]:
    """The cards of a job's stored scenes, by ``on_take`` or ``on_voiceover``, and what became of
    each; ``([], None)`` for a job that has none. Never fails the video."""
    if not stored:
        return [], None
    try:
        with open_session() as db:
            here, gone = _without_deleted(db, Carried.load(stored).scenes)
        cards, receipt = placer(here)
    except OperationalError:
        raise  # transient DB -> Celery autoretry, never a lost scene
    except Exception as exc:  # noqa: BLE001 - a scene never costs the creator their video
        log.warning("carried_scenes_failed", exc_info=True)
        return [], {"placed": [], "left_out": [], "error": str(exc)[:200]}
    return cards, {**receipt, "left_out": receipt["left_out"] + gone}


def _without_deleted(
    db: Session, scenes: Sequence[CarriedScene]
) -> tuple[list[CarriedScene], list[dict[str, str]]]:
    """The scenes whose file is still in the creator's Visuals, and the receipt rows of the
    others: a card with no file behind it would take every other card down with it."""
    from app.models import PlanItemAsset  # noqa: PLC0415

    now = {
        str(row.id): (row.gcs_path, str(row.gcs_generation))
        for row in db.scalars(
            select(PlanItemAsset).where(
                PlanItemAsset.id.in_(_asset_ids(scene.asset_id for scene in scenes)),
                PlanItemAsset.status == "ready",
            )
        )
    }
    here = [s for s in scenes if now.get(s.asset_id) == (s.gcs_path, s.generation)]
    gone = [{"card_id": s.card_id, "reason": "asset_gone"} for s in scenes if s not in here]
    return here, gone


# -- what the finished video shows -----------------------------------------------------------------


@dataclass(frozen=True)
class Settled:
    kept: tuple[CarriedScene, ...] = ()
    left_out: tuple[tuple[CarriedScene, Reason], ...] = ()
    # The Visuals ids of the scenes picked before the first video that it shows.
    first: tuple[str, ...] = ()


def finished_states(job: Any, variant: Mapping[str, Any]) -> dict[str, AskState]:
    """What the finished video does with each ask for a scene; {} when the plan linked none."""
    stored = Carried.load((getattr(job, "all_candidates", None) or {}).get(FIELD))
    if not stored.asks:
        return {}
    return stored.states(settle(job, variant) or Settled())


def settle(job: Any, variant: Mapping[str, Any]) -> Settled | None:
    """Which carried scenes the finished video shows, read from its own pinned recipe and never
    from what the writer meant to do; None when it carried none. A scene known to stay behind
    was said on the plan, so it is not reported here again."""
    from app.services.phone_subtitled_editor import (  # noqa: PLC0415
        project_phone_subtitled_editor_sections,
    )

    stored = Carried.load((getattr(job, "all_candidates", None) or {}).get(FIELD))
    scenes = [scene for scene in stored.scenes if scene.stays is None]
    if not scenes and not stored.first:
        return None
    sections = project_phone_subtitled_editor_sections(job.assembly_plan or {}, dict(variant)) or {}
    shown = {
        (row.get("id"), row.get("src_gcs_path"))
        for row in sections.get("media_overlays") or []
        if isinstance(row, dict)
    }
    files = {path for _, path in shown}
    receipt = variant.get(FIELD)
    # No receipt: this video was made by a writer that lays no picture over the speech.
    unsaid: Reason = "format" if receipt is None else "not_shown"
    why = {row["card_id"]: row["reason"] for row in (receipt or {}).get("left_out") or []}
    return Settled(
        kept=tuple(s for s in scenes if (s.card_id, s.gcs_path) in shown),
        left_out=tuple(
            (s, why.get(s.card_id, unsaid)) for s in scenes if (s.card_id, s.gcs_path) not in shown
        ),
        first=tuple(asset for asset, path in stored.first.items() if path in files),
    )
