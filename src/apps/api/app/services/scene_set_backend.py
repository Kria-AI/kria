"""The real scene backend behind the chat's scene set (KRI-1723).

``propose_ideas`` reads the take and asks the idea proposer (KRI-1708). ``make_scene`` designs one
scene (KRI-1707), makes it into a video in Visuals (KRI-1706) and places it in the draft as a
full-screen card (``scene_placement``). ``undo_scene`` takes the card out again.

**One clock** (KRI-1773). Every second here is on the speech clock (``scene_placement.Clock``):
the video's own seconds, with each pause folded to its point. The words are the take's own
transcript (``overlay_transcript``, on the original take), moved onto it once in ``load_take``
without the words the edit's cleanup cut removed (a removed pause, a repeat's first try); the card
windows and the placement come from the edit a chat turn would see now (the saved Talking variant
with the fresh draft head over it) and cross the pauses only. So a scene's passage is what the
video plays under its card and its length is the card's. The caption cues are never read. A scene
designed before the first video (KRI-1716) is on the clip's own seconds: placed after the video,
its start crosses the cut once (`_onto_speech`). A scene made after it records ``clock: speech``
on its ask; one in flight across the KRI-1773 deploy has none, and its take-clock window crosses
the cut at both ends.

**Spend.** Nothing is paid before the creator picks: proposing is the only call an open makes. A
make polls before it pays: an operation already recorded for the attempt's ``event_id`` is
followed, never designed again. The account switch and the daily limit are checked before the
design, so a scene that could not be made never costs a design. Every paid call carries the job,
item and creator, so the cost ledger can attribute it.

**Pictures** (KRI-1714, ``scene_pictures``). When she agreed to pictures, the designer may ask for
up to two; they are made after the design through the generated-image path and drawn by their
Visuals ids. A picture that cannot be made leaves the scene, which is still made, and the row says
why. A retry, Try again or Edit prompt that asks for the same picture reuses it.

**Frames** (KRI-1732, ``services/scene_frame_check.py``). Every scene the set makes carries a frame
check: the render task looks at three of its frames before the scene becomes a Visual. A scene
whose look fails is never admitted; the next poll follows it (`_follow`) with one remake (the
designer again, the findings as its repair issues), then the model-free fallback of her own words,
each its own operation under an event id derived from the attempt's. A fallback whose pixels fail
too fails the make as ``scene_frames_failed`` (retryable). At most two paid looks and two designs
per attempt; a remake design takes a lease on the failed operation, so a poll that arrives while
it runs waits instead of paying for a second one. Remakes and fallbacks do not count against the
daily limit: they are part of the scene she started. The row reports what the check did
(``frames``: ``pass``, ``remade``, ``fallback``, ``unchecked``; ``frames_codes``: why).

**Look and room** (KRI-1731). Every design is asked in the edit's own look (`scene_look`, read
with the take: her captions' face, ink and lit-word accent); a remake and the fallback keep the
first design's. An own prompt's window is booked by the set under its thread lock before the
design (``choose_window``: the first free sentence clear of every card and of what the thread's
other scenes being made hold), so two made at once never choose the same one. Failure list and
tests:
``tests/routes/test_scene_make_kri1731.py``.

``change_scene`` (KRI-1713) makes a new scene for a placed card and swaps the card's media in its
own window (``scene_placement.replace``): Edit prompt and Try again design again for the words
under the card as the draft holds it now; Edit words renders the stored document with her words
and calls no model. ``undo_change`` swaps the earlier scene back.

Outcomes (``SceneMade``): ``making`` while the operation renders or while a chat turn holds the
draft, and before the thread's first video once the scene is made (``waits_for_video``, with
what its frame check did); ``ready`` once the card is in the draft; ``failed`` (the creator may
try again, a new attempt that designs again) for a refusal, a lost design, a failed render or a
card the editor refused. Failure codes: ``scenes_unavailable``, ``scene_limit_reached``,
``visuals_full`` (her Visuals hold 100, KRI-1727), ``not_editable``, ``passage_gone`` (the
video changed and no longer says the idea's words), ``no_room``, ``budget_reached``,
``design_failed``, ``scene_not_designed``, the ``SceneRefused`` codes of ``request_scene``, the
render's own failure codes, ``scene_frames_failed`` and ``placement_refused``.

Failure list for the frames (KRI-1732, written before the code; ``tests/routes/
test_scene_frames_make.py``):

  K1  a render whose pixels fail the first look is never admitted; the scene is designed once more
      with the findings as repair issues, rendered, looked at again, and placed: ``remade``.
  K2  the remake fails too: the fallback of her own words is rendered, read by the pixels only and
      placed: ``fallback``. Two designs, two looks, never a third.
  K3  the fallback's pixels fail too: the make fails ``scene_frames_failed`` (retryable), nothing
      reaches Visuals or the draft.
  K4  the budget is 0 (the default): the pixels pass, the ledger is not asked, the scene is placed
      ``unchecked`` (``budget_off``), never remade.
  K5  the ledger is down or the reply cannot be judged: ``unchecked``, never a fail, never a remake.
  K6  the model says the scene misses the idea while the pixels pass: a fail like any other, one
      remake.
  K7  a render task delivered twice: the second delivery reuses the kept look of the same frames;
      one reservation per look.
  K8  polls while the remake is designed: one remake design (the lease), the rest wait.
  K9  a scene started at the daily limit minus one is still remade and falls back; remakes and
      fallbacks do not count against the limit.
  K10 a change (Edit prompt, Try again) follows the same chain and the card keeps the earlier scene
      until the new one is ready; an Edit words render that fails its pixels fails the change
      (no designer to remake it), and the earlier scene stays.
  K11 a 2 s scene (60 frames): three distinct frames, the chain works at the shortest length.
  K12 a Turkish scene: the look is asked in the edit's language; the fallback keeps her words.
  K13 a fallback identical to a design already refused (the designer itself fell back): refused
      without a third render. A remake identical to the render that failed is not rendered: the
      make goes straight to the fallback.
  K14 a scene requested before this change (no frame check on its request) renders and is placed
      as before, with no ``frames``.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

import structlog
from sqlalchemy import func, or_, select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend
from app.kria.scene_backend import (
    ChangeRefused,
    SceneChange,
    SceneMade,
    ScenesNotOffered,
    SceneSpec,
)
from app.models import GeneratedMediaOperation, PlanItemAsset
from app.pipeline.scene_doc import MIN_RENDER_S
from app.services import scene_placement
from app.services.scene_duration import requested_seconds
from app.services.scene_frame_check import FRAMES_FAILED, after_fail
from app.services.scene_host import SceneHost, speaks
from app.services.scene_ideas import SceneIdeas
from app.services.scene_placement import BUSY, PlacementRefused, SegmentNotPossible
from app.services.visual_pool_capacity import VISUALS_FULL, has_room_sync

if TYPE_CHECKING:
    from app.agents.scene_designer import EarlierScene, SceneEdit

log = structlog.get_logger()

# An own prompt names no passage; it covers the first free sentence for this long at most.
OWN_SCENE_S = 3.0
# A remake design holds this lease on the failed operation: as long as the scene set's
# MAKE_LEASE, which covers the designer's two turns and its pictures.
REMAKE_LEASE = timedelta(seconds=480)
_PASSAGE_WORD_CHARS = 48


@dataclass(frozen=True)
class SceneTake:
    """The take as the scene set sees it. ``words`` are ``{text, start_s, end_s}`` the video plays,
    on the speech clock (``clock``), with ``said_at_s``, the word's second on the recording (a
    Talking edit only), ``occupied`` the windows of every card on that clock (a
    full-screen scene may overlap none, on top of the video or full screen). ``job_id`` is None
    before the thread's first video (KRI-1716): the words are then the clip's own understanding,
    on its own seconds, with nothing to place onto (and no ``clock``)."""

    thread_id: uuid.UUID
    job_id: uuid.UUID | None
    # What the scene's words are written in: the video's language (`video_language`), never the
    # chat's when someone speaks. Copy she reads in the chat takes the chat's language instead.
    language: str
    words: tuple[dict[str, Any], ...]
    take_s: float
    occupied: tuple[tuple[float, float], ...]
    # A Voiceover edit (KRI-1717) is never paused: its ideas are covers only.
    host: SceneHost = "talking"
    # A Montage (KRI-1717): where the next scene clip would start on the video, its length and
    # whether that length snapped to her song's beats; else why no clip can be added
    # (``no_room``, ``placement_refused``).
    clip: tuple[float, float, bool] | str | None = None
    # The edit's own look (KRI-1731, `scene_look`): her captions' face, ink and accent. None
    # (the default look) before the first video and on a Montage, which has no captions.
    look: Any = None
    # KRI-1773: the edit's `scene_placement.Clock` after the first video (not on a Montage).
    clock: Any = None
    # The edit these were read from, after the first video (not on a Montage).
    edit: dict[str, Any] | None = field(default=None, repr=False)


def _in_flight(db, item_id: uuid.UUID) -> int:  # noqa: ANN001
    """Scenes of the item still rendering: each takes a room before a new one may be designed.
    A remake or fallback is part of a scene already counted."""
    from app.services.generated_scenes import FOLLOW_UP_STAGES  # noqa: PLC0415

    stage = GeneratedMediaOperation.request_metadata["frame_check"]["stage"].astext
    return int(
        db.scalar(
            select(func.count())
            .select_from(GeneratedMediaOperation)
            .where(
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.capability == "scene",
                GeneratedMediaOperation.state.in_(("pending", "rendering")),
                or_(stage.is_(None), stage.not_in(FOLLOW_UP_STAGES)),
            )
        )
        or 0
    )


def _scene_language(thread: Any, spoken: Iterable[str]) -> str:
    """`video_language` as a code the designer takes; the chat's language when it has none."""
    from app.kria.reply_language import thread_reply_language  # noqa: PLC0415
    from app.services.video_language import language_code, video_language  # noqa: PLC0415

    chat = thread_reply_language(thread) or ""
    return language_code(video_language(spoken=spoken, chat=chat)) or chat


def _spoken(ed: Any, words: tuple[dict[str, Any], ...]) -> list[str]:
    """What she speaks on a Talking or Voiceover edit. On a Voiceover edit that is the
    voiceover, never the chatter in the clips under it."""
    from app.services.phone_sources import PHONE_SOURCES_FIELD  # noqa: PLC0415
    from app.services.scene_host import NARRATION_LANGUAGE_FIELD  # noqa: PLC0415
    from app.services.video_language import spoken_in_clips, spoken_in_words  # noqa: PLC0415

    if ed.host == "voiceover":
        kept = [str(ed.variant.get(NARRATION_LANGUAGE_FIELD) or "")]
    else:
        bindings = (ed.job.assembly_plan or {}).get(PHONE_SOURCES_FIELD) or []
        takes = {str(b.get("media_id")) for b in bindings if isinstance(b, dict)}
        kept = spoken_in_clips(ed.item.clip_assignments, takes)
    return kept if any(kept) else [spoken_in_words(str(w["text"]) for w in words)]


def _montage_take(db, ed: Any, edit: dict[str, Any], requested_s: float | None = None) -> SceneTake:  # noqa: ANN001
    """A Montage as the scene set sees it: no words and no cards to keep clear of; ``clip`` is
    where the next scene clip would start, its length ``L`` and whether ``L`` is whole beats of
    her song (`scene_clips`). ``no_room`` when every room is taken (by placed scenes and by the
    ones still rendering), ``placement_refused`` when the edit carries a lane an inserted clip
    would leave behind: both refused before anything is designed."""
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415
    from app.services import scene_clips as clips  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415
    from app.services.video_language import spoken_in_clips  # noqa: PLC0415

    try:
        slots = clips.timeline(ed.job, edit)
    except KriaEditorOpError:
        slots = []
    scenes = clips.scene_sources(edit)
    flags = [slot.media_id in scenes for slot in slots]
    at = clips.next_index(flags)
    reserved = _in_flight(db, ed.item.id)
    clip: tuple[float, float, bool] | str = "no_room"
    if clips.blocked_lanes(ed.job, edit):
        clip = "placement_refused"
    elif at is not None and clips.next_index(flags, reserved) is not None:
        at_s = 0.0 if at == 0 else slots[at - 1].end_s
        revision = _guided_v2_revision(ed.job, edit) or {}
        plan = clips.effective_plan(ed.job.assembly_plan or {}, ed.variant) or {}
        length, on_beats = clips.scene_length(at_s, clips.video_beats(ed.item, plan, revision))
        if requested_s is not None:
            length, on_beats = requested_s, on_beats and abs(length - requested_s) < 1e-6
        added = reserved + 1
        fits = clips.fits(
            slots=len(slots) + added,
            sources=len(revision.get("sources") or []) + added,
            total_s=max((slot.end_s for slot in slots), default=0.0) + added * length,
        )
        clip = (round(at_s, 3), length, on_beats) if fits else "placement_refused"
    return SceneTake(
        thread_id=ed.thread.id,
        job_id=ed.job.id,
        language=_scene_language(
            ed.thread,
            spoken_in_clips(ed.item.clip_assignments, {str(slot.media_id) for slot in slots}),
        ),
        words=(),
        take_s=max((slot.end_s for slot in slots), default=0.0),
        occupied=(),
        host="montage",
        clip=clip,
    )


def _take_s(job: Any, words: tuple[dict[str, Any], ...]) -> float:
    """The take's own length: the one speaker clip's, else up to its last word."""
    from app.services.phone_sources import PHONE_SOURCES_FIELD  # noqa: PLC0415

    last = max((w["end_s"] for w in words), default=0.0)
    bindings = (job.assembly_plan or {}).get(PHONE_SOURCES_FIELD) or []
    if len(bindings) == 1:
        duration = ((bindings[0] or {}).get("original") or {}).get("duration_s")
        if isinstance(duration, (int, float)) and duration >= last:
            return float(duration)
    return last


def load_take(
    db, owner_id: uuid.UUID, item_id: uuid.UUID, *, requested_s: float | None = None
) -> SceneTake:  # noqa: ANN001
    """The words are the take's own transcript (``overlay_transcript``, on the original take),
    never the caption cues, moved onto the speech clock without the words the cleanup cut removed
    (KRI-1773). The Talking worker keeps each word under ``text``; `words_from_variant` reads the
    matcher's ``word`` records and finds none there (KRI-1713).
    Before the thread's first video they are the one take's understanding (`take_before_video`).
    On a Voiceover edit they are her voiceover's words on the video's clock (`scene_host`)."""
    from app.services.scene_host import voiceover_take  # noqa: PLC0415
    from app.services.scene_look import edit_look  # noqa: PLC0415
    from app.services.transcript_source import validated_words  # noqa: PLC0415

    try:
        ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    except PlacementRefused:
        planned = take_before_video(db, owner_id, item_id)
        if planned is None:
            raise
        return planned
    base = scene_placement.projected(db, ed)
    edit = base.projected
    if ed.host == "montage":
        return _montage_take(db, ed, edit, requested_s)
    on_speech = scene_placement.clock(ed, edit)
    if ed.host == "voiceover":
        words, take_s = voiceover_take(ed.job.assembly_plan or {}, ed.variant)
    else:
        on_take = tuple(
            {
                "text": w["word"],
                "start_s": float(w["start_s"]),
                "end_s": float(w["end_s"]),
                "said_at_s": float(w["start_s"]),
            }
            for w in validated_words(edit.get("overlay_transcript"), key="text") or []
        )
        words = on_speech.words(on_take)
        take_s = on_speech.speech(_take_s(ed.job, on_take))
    return SceneTake(
        thread_id=ed.thread.id,
        job_id=ed.job.id,
        language=_scene_language(ed.thread, _spoken(ed, words)),
        words=words,
        take_s=take_s,
        occupied=tuple(on_speech.taken(scene_placement.card_windows(edit))),
        host=ed.host,
        look=edit_look(edit, (base.prior_payload or {}).get("caption_meta")),
        clock=on_speech,
        edit=edit,
    )


def take_before_video(db, owner_id: uuid.UUID, item_id: uuid.UUID) -> SceneTake | None:  # noqa: ANN001
    """The take before the thread's first video, or None once there is one (or no one-take
    speech to read). Before approval a clip carries sentence times only, so each word is timed by
    its share of its sentence (`opening_cut_ask.segment_words`); the worker re-finds every quote in
    the real words, so these seconds only choose the passage."""
    from app.kria.opening_cut_ask import single_take_speech  # noqa: PLC0415
    from app.models import CreationThread, PlanItem  # noqa: PLC0415
    from app.services.scene_set_open import newest_video  # noqa: PLC0415
    from app.services.video_language import spoken_in_clips, spoken_in_words  # noqa: PLC0415

    thread = db.scalar(
        select(CreationThread)
        .where(
            CreationThread.creator_id == owner_id,
            CreationThread.active_plan_item_id == item_id,
            CreationThread.runtime_version == 2,
            CreationThread.status == "active",
        )
        .order_by(CreationThread.updated_at.desc())
        .limit(1)
    )
    item = db.get(PlanItem, item_id)
    if thread is None or item is None or newest_video(db, thread.id) is not None:
        return None
    take = single_take_speech({"clip_assignments": list(item.clip_assignments or [])})
    if take is None:
        return None
    return SceneTake(
        thread_id=thread.id,
        job_id=None,
        language=_scene_language(
            thread,
            spoken_in_clips(item.clip_assignments, {take.media_id})
            or [spoken_in_words(str(w["text"]) for w in take.words)],
        ),
        words=tuple(
            {"text": w["text"], "start_s": float(w["start_s"]), "end_s": float(w["end_s"])}
            for w in take.words
        ),
        take_s=float(take.duration_s),
        occupied=(),
    )


def _clips(db, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[Any]:  # noqa: ANN001
    from app.services.generated_scenes import is_generated_scene  # noqa: PLC0415
    from app.services.scene_ideas import SceneClip  # noqa: PLC0415

    rows = db.scalars(
        select(PlanItemAsset)
        .where(
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.status == "ready",
            PlanItemAsset.kind.in_(("video", "image")),
        )
        .order_by(PlanItemAsset.created_at)
    ).all()
    return [
        SceneClip(str(row.id), row.analysis, kind=row.kind)
        for row in rows
        if row.analysis and not is_generated_scene(row.analysis)
    ]


def _ctx(owner_id: uuid.UUID, item_id: uuid.UUID, job_id: uuid.UUID | None, request_id: str) -> Any:
    from app.agents._runtime import RunContext  # noqa: PLC0415

    return RunContext(
        creator_id=str(owner_id),
        plan_item_id=str(item_id),
        job_id=str(job_id) if job_id is not None else None,
        request_id=request_id,
    )


def _passage(words: tuple[dict[str, Any], ...], start_s: float, length_s: float) -> list[Any]:
    """The words under the window, each held inside it: a scene lasts as long as its passage
    (`SceneDesignInput.duration_frames`), so it never runs past its card (KRI-1773)."""
    from app.agents.scene_designer import PassageWord  # noqa: PLC0415

    end_s = start_s + length_s
    return [
        PassageWord(
            text=w["text"][:_PASSAGE_WORD_CHARS],
            start_s=max(w["start_s"], start_s),
            end_s=min(w["end_s"], end_s),
        )
        for w in words
        if w["text"].strip() and w["start_s"] < end_s and w["end_s"] > start_s
    ]


def _window(spec: SceneSpec, take: SceneTake, *, designed: bool) -> tuple[float, float] | str:
    """Where the scene plays. Once designed, the window the set keeps: the scene shows that
    passage. Before, a picked idea follows its quote in the take as it is now (a ``segment`` idea
    too: its pause point is chosen when it is placed, `_pause_at`) and an own prompt takes the
    first free sentence. On a Montage (KRI-1717) it is a clip: where the next one would start
    and its length ``L``."""
    from app.services.scene_ideas import free_window, scene_window  # noqa: PLC0415

    if designed and spec.start_s is not None and spec.length_s is not None:
        return spec.start_s, spec.length_s
    explicit = spec.requested_s
    if take.host == "montage":
        return take.clip[:2] if isinstance(take.clip, tuple) else take.clip or "no_room"
    if spec.own:
        if spec.window_booked and spec.start_s is not None and spec.length_s is not None:
            # KRI-1731: the set booked it for this attempt, clear of every scene being made.
            return spec.start_s, spec.length_s
        room = free_window(
            take.words,
            take_s=take.take_s,
            length_s=explicit if explicit is not None else OWN_SCENE_S,
            occupied=take.occupied,
            exact=explicit is not None,
        )
        return room if room is not None else "no_room"
    room = scene_window(
        spec.quote,
        take.words,
        take_s=take.take_s,
        length_s=explicit if explicit is not None else spec.length_s or OWN_SCENE_S,
        occupied=take.occupied,
    )
    if explicit is not None and not isinstance(room, str) and abs(room[1] - explicit) > 0.001:
        return "no_room"
    if room == "not_said":
        return "passage_gone"
    return room if not isinstance(room, str) else "no_room"


def _pause_at(spec: SceneSpec, take: SceneTake, owner_id: uuid.UUID) -> float | None:
    """Where a ``segment`` idea pauses the take (KRI-1715), on the speech clock: the end of the
    sentence that says its quote. None (it plays as a cover over its quote, as before) for a
    cover idea, an own prompt, a build that cannot show a paused take, or a take that no longer
    says the quote."""
    from app.services.generated_scenes import scene_segments_available  # noqa: PLC0415
    from app.services.scene_ideas import pause_point  # noqa: PLC0415

    if (
        take.host != "talking"
        or spec.mode != "segment"
        or spec.own
        or not scene_segments_available(owner_id)
    ):
        return None
    return pause_point(spec.quote, take.words, take_s=take.take_s)


def _onto_speech(
    window: tuple[float, float], take: SceneTake, first: GeneratedMediaOperation
) -> tuple[float, float] | None:
    """Where a cover whose window is not on the speech clock goes on it, or None for one designed
    on it (its ask says ``clock: speech``). Its row keeps the window as it is until it is placed,
    so a poll never moves it twice.

    Designed before the first video (KRI-1716; its ask records no job), the window is on the
    clip's own seconds: the start crosses the cleanup cut, and it keeps the length it was designed
    at, capped at the next card, as the first render holds a scene's card (KRI-1511). Designed
    after it by a release before KRI-1773 (a job and no clock), the window is on the take's own
    seconds: both ends cross the cut, where that release placed a cover."""
    ask = (first.request_metadata or {}).get("frame_check")
    if take.clock is None or not isinstance(ask, dict) or ask.get("clock") == "speech":
        return None
    if ask.get("job_id") is not None:
        start = take.clock.speech(window[0])
        return start, take.clock.speech(window[0] + window[1]) - start
    start = take.clock.speech(window[0])
    cap = min((a for a, _ in take.occupied if a > start + 1e-6), default=math.inf)
    return start, min(window[1], cap - start)


class SceneSetBackend:
    """``client`` replaces the provider for both paid agents and ``images`` the image provider's
    transport (replay and tests); None is live."""

    def __init__(self, client: Any = None, images: Any = None) -> None:
        self._client = client
        self._images = images

    # -- ideas ---------------------------------------------------------------------------------

    def propose_ideas(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, request: str) -> SceneIdeas:
        from app.agents.scene_proposer import SceneProposerAgent  # noqa: PLC0415
        from app.kria.brief import load_latest_brief_sync  # noqa: PLC0415
        from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415
        from app.services.pipeline_trace import pipeline_trace_for  # noqa: PLC0415
        from app.services.scene_ideas import propose_scene_ideas  # noqa: PLC0415

        if not generated_scenes_available(owner_id):
            raise ScenesNotOffered("scenes_unavailable")
        with sync_session() as db:
            try:
                take = load_take(db, owner_id, item_id)
            except PlacementRefused as refused:
                raise ScenesNotOffered(refused.code) from None
            if take.host == "montage":
                # KRI-1717: no one speaks, so nothing is quoted and no model is asked; she writes
                # her own. No clip record is read either.
                from app.services.generated_scenes import scene_clips_available  # noqa: PLC0415

                if not scene_clips_available(owner_id):
                    raise ScenesNotOffered("not_editable")
                return SceneIdeas(skipped="no_speech")
            clips = _clips(db, owner_id, item_id)
            brief = load_latest_brief_sync(db, take.thread_id)
        ctx = _ctx(owner_id, item_id, take.job_id, f"scene-ideas:{uuid.uuid4()}")
        run_agent: Callable[[Any], Any] | None = None
        if self._client is not None:
            agent = SceneProposerAgent(self._client)
            run_agent = lambda scene_input: agent.run(scene_input, ctx=ctx)  # noqa: E731
        with pipeline_trace_for(take.job_id):
            return propose_scene_ideas(
                list(take.words),
                take_s=take.take_s,
                language=take.language,
                brief=brief,
                request=request,
                clips=clips,
                include_facts=settings.clip_facts_for(owner_id),
                occupied=list(take.occupied),
                segments=take.host == "talking",
                run_agent=run_agent,
                ctx=ctx,
            )

    # -- make ----------------------------------------------------------------------------------

    def choose_window(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        taken: tuple[tuple[float, float], ...],
        requested_s: float | None = None,
    ) -> tuple[float, float] | str | None:
        """An own prompt's window (KRI-1731): the first free sentence clear of every card and of
        ``taken``. Called by the set under its thread lock: it only reads the take (never that
        lock) and calls no model. None on a Montage, whose own scenes are clips (`_window`)."""
        from app.services.scene_ideas import free_window  # noqa: PLC0415

        with sync_session() as db:
            try:
                take = load_take(db, owner_id, item_id)
            except PlacementRefused as exc:
                return exc.code
        if take.host == "montage":
            return None
        room = free_window(
            take.words,
            take_s=take.take_s,
            length_s=requested_s if requested_s is not None else OWN_SCENE_S,
            occupied=(*take.occupied, *taken),
            exact=requested_s is not None,
        )
        return room if room is not None else "no_room"

    def preview_scene(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        prompt: str,
        event_id: uuid.UUID,
        length_s: float | None = None,
        faces: Sequence[Sequence[float]] = (),
        light: Sequence[Sequence[Sequence[int]]] = (),
        graphic: bool = False,
        shape: Literal["portrait", "landscape"] = "portrait",
    ) -> SceneMade:
        """``length_s``: when she did not write it in ``prompt``. ``faces``: where they are on the
        screen while it plays. ``light``: how bright the footage is there. ``graphic``: something
        on top of her footage, not a scene that stands for it (KRI-1830). ``shape``: of the
        video it plays over."""
        from app.agents.scene_designer import SceneDesignInput
        from app.pipeline.scene_doc import MAX_SCENE_S
        from app.services.generated_scenes import scenes_left_today
        from app.services.scene_clips import prompt_passage

        with sync_session() as db:
            operation = self._operation(db, owner_id, item_id, event_id)
            if operation is not None and operation.request_metadata.get("prompt") != prompt:
                return SceneMade("failed", failure_code="idempotency_conflict")
            if operation is None:
                if not scenes_left_today(db, owner_id):
                    return SceneMade("failed", failure_code="scene_limit_reached")
                try:
                    take = load_take(db, owner_id, item_id)
                except PlacementRefused as exc:
                    return SceneMade("failed", failure_code=exc.code)
                if take.job_id is None:
                    return SceneMade("failed", failure_code="scenes_unavailable")
        if operation is None:
            duration = length_s if length_s is not None else requested_seconds(prompt)
            if duration is None:
                duration = min(OWN_SCENE_S, take.take_s)
            if not MIN_RENDER_S <= duration <= min(take.take_s, MAX_SCENE_S):
                return SceneMade("failed", failure_code="invalid_duration")
            design = SceneDesignInput(
                language=take.language or "en",
                prompt=prompt,
                overlay_preview=True,
                graphic=graphic,
                shape=shape,
                faces=[tuple(face) for face in faces],
                light=[[tuple(part) for part in row] for row in light],
                window_start_s=0,
                window_length_s=duration,
                passage=prompt_passage(prompt, duration),
                **({"look": take.look} if take.look is not None else {}),
            )
            operation = self._design_and_request(
                owner_id,
                item_id,
                event_id,
                take.job_id,
                design,
                None,
                prompt,
                prompt[:80],
                stage="first",
                fallback=False,
            )
            if isinstance(operation, SceneMade):
                return operation
        renders = self._follow(owner_id, item_id, event_id, operation, fallback=False)
        if isinstance(renders, SceneMade):
            return renders
        final = renders[-1]
        if final.state == "failed":
            return SceneMade("failed", final.id, failure_code=final.failure_code)
        if final.state == "ready" and final.asset_id is not None:
            return SceneMade("ready", final.id)
        return SceneMade("making", final.id)

    def make_scene(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, spec: SceneSpec, event_id: uuid.UUID
    ) -> SceneMade:
        try:
            return self._make(owner_id, item_id, spec, event_id)
        except PlacementRefused as exc:
            return SceneMade("failed", failure_code=exc.code)

    def _operation(self, db, owner_id, item_id, event_id) -> GeneratedMediaOperation | None:  # noqa: ANN001
        return db.scalar(
            select(GeneratedMediaOperation).where(
                GeneratedMediaOperation.user_id == owner_id,
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.client_event_id == str(event_id),
            )
        )

    def _make(
        self, owner_id: uuid.UUID, item_id: uuid.UUID, spec: SceneSpec, event_id: uuid.UUID
    ) -> SceneMade:
        from app.services.generated_scenes import (  # noqa: PLC0415
            generated_scenes_available,
            scene_clips_available,
            scenes_left_today,
        )

        with sync_session() as db:
            operation = self._operation(db, owner_id, item_id, event_id)
            if operation is None:
                if not generated_scenes_available(owner_id):
                    return SceneMade("failed", failure_code="scenes_unavailable")
                if not scenes_left_today(db, owner_id):
                    return SceneMade("failed", failure_code="scene_limit_reached")
                if not has_room_sync(db, item_id):  # before the design is paid for (KRI-1727)
                    return SceneMade("failed", failure_code=VISUALS_FULL)
            requested_s = spec.requested_s
            if requested_s is not None and requested_s < MIN_RENDER_S and operation is None:
                return SceneMade("failed", failure_code="no_room")
            take = load_take(db, owner_id, item_id, requested_s=requested_s)
        if operation is None and take.host == "montage" and not scene_clips_available(owner_id):
            return SceneMade("failed", failure_code="scenes_unavailable")
        window = _window(spec, take, designed=operation is not None)
        if isinstance(window, str):
            if operation is not None:
                return SceneMade("failed", operation.id, failure_code=window)
            return SceneMade("failed", failure_code=window)
        if operation is None:
            designed = self._design(owner_id, item_id, spec, event_id, take, window)
            if isinstance(designed, SceneMade):
                return designed
            operation = designed
        renders = self._follow(owner_id, item_id, event_id, operation, fallback=speaks(take.host))
        if isinstance(renders, SceneMade):
            return renders
        if take.job_id is None:
            # No video to place onto yet: the first render takes it if it is ready by then, and
            # a poll after the video places what the render did not take.
            return self._settle(owner_id, item_id, renders, window, before_video=True)
        if take.host == "montage":
            return self._settle(owner_id, item_id, renders, window, clip=True)
        return self._settle(
            owner_id,
            item_id,
            renders,
            window,
            _pause_at(spec, take, owner_id),
            at=_onto_speech(window, take, renders[0]),
        )

    def _design(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        spec: SceneSpec | SceneChange,
        event_id: uuid.UUID,
        take: SceneTake,
        window: tuple[float, float],
        earlier: EarlierScene | None = None,
        edit: SceneEdit | None = None,
    ) -> GeneratedMediaOperation | SceneMade:
        """The paid step, then the scene's operation. Runs with no row lock held. On a Montage
        (KRI-1717) the passage is her own prompt spread over the clip's length ``L``, so the scene
        is designed at exactly ``L`` and nothing but her prompt grounds it. ``earlier`` is the
        scene Try again replaces (KRI-1713)."""
        from app.agents.scene_designer import SceneDesignInput  # noqa: PLC0415
        from app.services import scene_pictures  # noqa: PLC0415
        from app.services.scene_clips import prompt_passage  # noqa: PLC0415

        start_s, length_s = window
        pictures, note = scene_pictures.allowed(owner_id, spec.pictures)
        photo = None
        from app.services import scene_photos  # noqa: PLC0415

        # Off since the idea was made: design it without the photo, as before this existed.
        if getattr(spec, "photo", None) is not None and scene_photos.enabled():
            from app.agents.scene_designer import ScenePhotoOffer  # noqa: PLC0415

            name, kind = spec.photo
            found = scene_photos.fetch(owner_id, item_id, name, kind)  # type: ignore[arg-type]
            if found is None:
                # The idea was offered as that photo: without it a retry is the honest answer.
                return SceneMade("failed", failure_code="design_failed")
            photo = ScenePhotoOffer(
                id=scene_photos.PHOTO_ID,
                name=found.name,
                kind=found.kind,
                width=found.width,
                height=found.height,
                asset_id=found.asset_id,
            )
        prompt = spec.prompt[:600]
        montage = take.host == "montage"
        # Preserve speech-based pacing for suggestions with no creator timing.
        timed = montage or isinstance(spec, SceneChange) or spec.requested_s is not None
        design_input = SceneDesignInput(
            language=take.language or "en",
            prompt=prompt,
            prompt_is_hers=spec.prompt_by_creator,
            window_start_s=(0.0 if montage else start_s) if timed else None,
            window_length_s=length_s if timed else None,
            passage=(
                prompt_passage(prompt, length_s)
                if montage
                else _passage(take.words, start_s, length_s)
            ),
            pictures=pictures,
            photo=photo,
            earlier=earlier,
            edit=edit,
            **({"look": take.look} if take.look is not None else {}),
        )
        if montage:
            _trace_clip_length(take)
        return self._design_and_request(
            owner_id,
            item_id,
            event_id,
            take.job_id,
            design_input,
            note,
            spec.prompt,
            spec.title,
            stage="first",
            fallback=speaks(take.host) and edit is None,
        )

    def _design_and_request(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        event_id: uuid.UUID,
        job_id: uuid.UUID | None,
        design_input: Any,
        note: str | None,
        prompt: str,
        title: str,
        *,
        stage: str,
        refused: Sequence[GeneratedMediaOperation] = (),
        instead: Callable[[], GeneratedMediaOperation | SceneMade] | None = None,
        fallback: bool = True,
    ) -> GeneratedMediaOperation | SceneMade:
        """``fallback`` false (a Montage): a designer that fell back to the passage would print
        her instruction on screen, so that outcome fails the make as ``scene_not_designed``."""
        from app.agents._runtime import (  # noqa: PLC0415
            AiBudgetExceededError,
            AiCostControlPolicyError,
            CostControlUnavailableError,
        )
        from app.agents.scene_designer import design_scene  # noqa: PLC0415
        from app.services import scene_pictures  # noqa: PLC0415
        from app.services.generated_scenes import FrameCheckAsk  # noqa: PLC0415
        from app.services.pipeline_trace import pipeline_trace_for  # noqa: PLC0415

        ctx = _ctx(owner_id, item_id, job_id, f"scene-design:{event_id}")
        try:
            with pipeline_trace_for(job_id):
                design = design_scene(design_input, client=self._client, ctx=ctx)
        except (AiBudgetExceededError, AiCostControlPolicyError, CostControlUnavailableError):
            return SceneMade("failed", failure_code="budget_reached")
        except Exception:  # noqa: BLE001 - a lost design is a failed attempt the creator retries
            log.warning("scene_set_design_failed", item_id=str(item_id), exc_info=True)
            return SceneMade("failed", failure_code="design_failed")
        if design.doc is None or (design.outcome == "simplified" and not fallback):
            return SceneMade("failed", failure_code="scene_not_designed")
        placed = scene_pictures.realize(
            design,
            design_input,
            owner_id=owner_id,
            item_id=item_id,
            job_id=job_id,
            note=note,
            transport=self._images,
            photo=(
                (design_input.photo.id, design_input.photo.asset_id)
                if design_input.photo is not None
                else None
            ),
        )
        if design_input.edit is not None and placed.doc is not None:
            from app.pipeline.scene_doc import SceneDoc  # noqa: PLC0415

            if design_input.edit.issues(SceneDoc.model_validate(placed.doc), design_input.prompt):
                return SceneMade("failed", failure_code="scene_not_designed")
        if placed.doc is None:
            return SceneMade("failed", failure_code="scene_not_designed")
        # A document already rendered and refused would fail the same way: skip to ``instead``.
        if instead is not None and _seen(placed.doc, refused):
            return instead()
        # A remake keeps Try again's earlier scene; every other request stores what it did before.
        dropped = {"repair"}
        if not design_input.overlay_preview:
            dropped.add("overlay_preview")
        if not design_input.graphic:
            dropped.add("graphic")
        if not design_input.faces:
            dropped.add("faces")
        if not design_input.light:
            dropped.add("light")
        if design_input.earlier is None:
            dropped.add("earlier")
        if design_input.edit is None:
            dropped.add("edit")
        ask = FrameCheckAsk(
            stage=stage,
            idea=prompt[:600],
            language=design_input.language,
            job_id=job_id,
            design=design_input.model_dump(mode="json", exclude=dropped),
            clock="speech" if job_id is not None else None,
        )
        return self._request(
            owner_id, item_id, event_id, prompt, title, placed.doc, placed.summary, ask
        )

    def _request(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        event_id: uuid.UUID,
        prompt: str,
        title: str,
        doc: dict[str, Any],
        pictures: dict[str, Any] | None = None,
        frame_check: Any = None,
    ) -> GeneratedMediaOperation | SceneMade:
        from app.services.generated_scenes import (  # noqa: PLC0415
            SceneRefused,
            SceneRequest,
            request_scene,
        )

        body = SceneRequest(
            client_event_id=event_id,
            prompt=prompt,
            title=title[:200],
            scene=doc,
            pictures=pictures,
            frame_check=frame_check,
        )
        with sync_session() as db:
            try:
                return request_scene(db, owner_id=owner_id, item_id=item_id, body=body)
            except SceneRefused as exc:
                db.rollback()
                # A racing request of the same attempt designed first: follow its operation.
                existing = self._operation(db, owner_id, item_id, event_id)
                if exc.code == "idempotency_conflict" and existing is not None:
                    return existing
                return SceneMade("failed", failure_code=exc.code)

    # -- frames (KRI-1732) ----------------------------------------------------------------------

    def _follow(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        event_id: uuid.UUID,
        first: GeneratedMediaOperation,
        still_wanted: Callable[[], str | None] | None = None,
        *,
        fallback: bool = True,
    ) -> list[GeneratedMediaOperation] | SceneMade:
        """The attempt's renders in order: the first, then its remake and its fallback, each made
        here when the one before failed its look. ``still_wanted`` returns a failure code when
        nothing more should be paid for (a change whose card moved on). ``fallback`` false (a
        Montage): no scene of her words is made; the make fails as ``scene_frames_failed``."""
        renders = [first]
        while renders[-1].state == "failed" and renders[-1].failure_code == FRAMES_FAILED:
            failed = renders[-1]
            stage = after_fail((failed.request_metadata.get("frame_check") or {}).get("stage"))
            if stage is None:
                return _frames_refused(renders)
            with sync_session() as db:
                follow = self._operation(db, owner_id, item_id, uuid.uuid5(event_id, stage))
                if follow is None and stage == "remake":
                    # A remake identical to the render that failed is skipped for the fallback.
                    fallback_id = uuid.uuid5(event_id, "fallback")
                    follow = self._operation(db, owner_id, item_id, fallback_id)
            if follow is None:
                gone = still_wanted() if still_wanted is not None else None
                if gone is not None:
                    return SceneMade("failed", failed.id, failure_code=gone)
                made = self._redo(owner_id, item_id, event_id, renders, stage, fallback)
                if isinstance(made, SceneMade):
                    return made
                follow = made
            renders.append(follow)
        return renders

    def _redo(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        event_id: uuid.UUID,
        renders: list[GeneratedMediaOperation],
        stage: str,
        fallback: bool = True,
    ) -> GeneratedMediaOperation | SceneMade:
        """The remake (designed again, told what failed) or the fallback (her own words, no
        model), made from what the first render's request kept. ``event_id`` is the attempt's;
        each follow-up's own is derived from it and its stage."""
        from app.agents.scene_designer import (  # noqa: PLC0415
            MAX_ISSUES_SENT,
            Issue,
            RepairAsk,
            SceneDesignInput,
        )
        from app.services import scene_pictures  # noqa: PLC0415
        from app.services.generated_scenes import FrameCheckAsk  # noqa: PLC0415
        from app.services.scene_frame_check import remake_issues  # noqa: PLC0415

        first, failed = renders[0], renders[-1]
        ask = FrameCheckAsk.model_validate(first.request_metadata["frame_check"])
        design_input = SceneDesignInput.model_validate(ask.design)

        def instead() -> GeneratedMediaOperation | SceneMade:
            if not fallback or design_input.edit is not None:
                return _frames_refused(renders)
            return self._fallback(owner_id, item_id, event_id, renders, ask)

        if stage == "fallback":
            return instead()
        if not _lease(failed.id):
            return SceneMade("making", failed.id)
        _trace_follow_up(ask.job_id, stage, renders)
        issues = [
            Issue(code=code[:40], path=path, message=message)
            for code, path, message in remake_issues(failed.request_metadata["frames"])
        ]
        repair = RepairAsk(previous={"scene": failed.scene_doc}, issues=issues[:MAX_ISSUES_SENT])
        _, note = scene_pictures.allowed(owner_id, design_input.pictures)
        return self._design_and_request(
            owner_id,
            item_id,
            uuid.uuid5(event_id, stage),
            ask.job_id,
            design_input.model_copy(update={"repair": repair}),
            note,
            str(first.request_metadata.get("prompt") or ask.idea),
            first.editable_title or "",
            stage=stage,
            refused=renders,
            instead=instead,
            fallback=fallback,
        )

    def _fallback(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        event_id: uuid.UUID,
        renders: list[GeneratedMediaOperation],
        ask: Any,
    ) -> GeneratedMediaOperation | SceneMade:
        from app.agents.scene_designer import SceneDesignInput, fallback_scene  # noqa: PLC0415

        first = renders[0]
        doc, _ = fallback_scene(SceneDesignInput.model_validate(ask.design))
        shown = doc.model_dump(mode="json") if doc is not None else None
        if shown is None or _seen(shown, renders):
            return _frames_refused(renders)
        _trace_follow_up(ask.job_id, "fallback", renders)
        return self._request(
            owner_id,
            item_id,
            uuid.uuid5(event_id, "fallback"),
            str(first.request_metadata.get("prompt") or ask.idea),
            first.editable_title or "",
            shown,
            frame_check=ask.model_copy(update={"stage": "fallback"}),
        )

    def _settle(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        renders: list[GeneratedMediaOperation],
        window: tuple[float, float],
        pause_at: float | None = None,
        *,
        before_video: bool = False,
        clip: bool = False,
        at: tuple[float, float] | None = None,
    ) -> SceneMade:
        """``clip`` (a Montage, KRI-1717): the scene becomes a clip of the sequence at the next
        room, whole length, in one draft revision. ``at``: where a cover goes on the speech clock
        when ``window`` (kept on its row as it is) is not on it (`_onto_speech`)."""
        from app.services.scene_pictures import row_view  # noqa: PLC0415

        operation = renders[-1]
        start_s, length_s = window
        made = {
            "operation_id": operation.id,
            "start_s": start_s,
            "length_s": length_s,
            **row_view(operation),
        }
        if operation.state == "failed":
            return SceneMade("failed", failure_code=operation.failure_code, **made)
        if operation.state != "ready" or operation.asset_id is None:
            return SceneMade("making", **made)
        if before_video:
            return SceneMade("making", waits_for_video=True, **made, **frames_outcome(renders))
        with sync_session() as db:
            try:
                placed = (
                    scene_placement.place_clip(db, owner_id, item_id, asset_id=operation.asset_id)
                    if clip
                    else None
                )
                if pause_at is not None:
                    try:
                        placed = scene_placement.place(
                            db,
                            owner_id,
                            item_id,
                            asset_id=operation.asset_id,
                            start_s=pause_at,
                            end_s=pause_at,
                            segment=True,
                        )
                    except SegmentNotPossible:
                        log.info("scene_segment_placed_as_cover", item_id=str(item_id))
                if placed is None:
                    cover_s, cover_length = at or window
                    placed = scene_placement.place(
                        db,
                        owner_id,
                        item_id,
                        asset_id=operation.asset_id,
                        start_s=cover_s,
                        end_s=cover_s + cover_length,
                    )
            except PlacementRefused as exc:
                db.rollback()
                return SceneMade("failed", failure_code=exc.code, **made)
        if placed == BUSY:
            return SceneMade("making", **made)
        if at is not None:
            # Placed: from now on the row reads as the video plays it. The card itself says where:
            # a card the first render already placed was re-found on the real words, and `at`
            # caps its length at the next card, which is that same card.
            made.update(start_s=at[0], length_s=at[1])
            if isinstance(placed, str):
                try:
                    with sync_session() as db:
                        start, end, _shown, _trim = scene_placement.card_window(
                            db, owner_id, item_id, card_id=placed
                        )
                    made.update(start_s=start, length_s=end - start)
                except PlacementRefused:
                    pass  # a pause or a removed card: the window `at` gave stands
        return SceneMade("ready", placement_id=placed, clip=clip, **made, **frames_outcome(renders))

    # -- change (KRI-1713) ----------------------------------------------------------------------

    def scene_doc(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, operation_id: uuid.UUID
    ) -> dict[str, Any]:
        with sync_session() as db:
            operation = db.get(GeneratedMediaOperation, operation_id)
            if (
                operation is None
                or operation.user_id != owner_id
                or operation.plan_item_id != item_id
                or operation.capability != "scene"
                or operation.state != "ready"
                or operation.scene_doc is None
            ):
                raise LookupError("scene not found")
            return dict(operation.scene_doc)

    def change_scene(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, change: SceneChange, event_id: uuid.UUID
    ) -> SceneMade:
        try:
            return self._change(owner_id, item_id, change, event_id)
        except PlacementRefused as exc:
            return SceneMade("failed", failure_code=exc.code)

    def _change(
        self, owner_id: uuid.UUID, item_id: uuid.UUID, change: SceneChange, event_id: uuid.UUID
    ) -> SceneMade:
        """Poll before pay, as a make does. The words come from the card's window as the draft
        holds it now, so a card the creator moved gets a scene for its new passage."""
        from app.agents.scene_designer import (  # noqa: PLC0415
            SceneEdit,
            earlier_scene,
            requests_transparency,
        )
        from app.pipeline.scene_words import reword  # noqa: PLC0415
        from app.services.generated_scenes import (  # noqa: PLC0415
            generated_scenes_available,
            scenes_left_today,
        )

        requested_s = (
            requested_seconds(change.prompt)
            if change.kind == "prompt" and change.prompt_by_creator
            else None
        )
        with sync_session() as db:
            operation = self._operation(db, owner_id, item_id, event_id)
            previous = db.get(GeneratedMediaOperation, change.from_operation_id)
            if previous is None or previous.user_id != owner_id or previous.asset_id is None:
                return SceneMade("failed", failure_code="scene_gone")
            from_asset_id = previous.asset_id
            from_path = previous.output_path
            if operation is None:
                if not generated_scenes_available(owner_id):
                    return SceneMade("failed", failure_code="scenes_unavailable")
                if not scenes_left_today(db, owner_id):
                    return SceneMade("failed", failure_code="scene_limit_reached")
                if not has_room_sync(db, item_id):  # the new version is a Visual too (KRI-1727)
                    return SceneMade("failed", failure_code=VISUALS_FULL)
                start_s, end_s, shown, _trim = scene_placement.card_window(
                    db, owner_id, item_id, card_id=change.card_id
                )
                # The creator may have undone or swapped the card in the editor since the row
                # was written: refuse before the design or render is paid for.
                if shown != from_path:
                    return SceneMade("failed", failure_code="scene_gone")
                stored = dict(previous.scene_doc or {})
                was_transparent = (stored.get("background") or {}).get("type") == "transparent"
                if not change.alpha_supported and (
                    (change.kind == "prompt" and requests_transparency(change.prompt))
                    or was_transparent
                ):
                    return SceneMade("failed", failure_code="scene_update_required")
                if change.kind != "words":
                    take = load_take(db, owner_id, item_id)
                    if requested_s is not None:
                        from app.services.scene_ideas import TAIL_FREE_S  # noqa: PLC0415

                        proposed_end = start_s + requested_s
                        if (
                            requested_s < MIN_RENDER_S
                            or proposed_end > take.take_s - TAIL_FREE_S + 0.001
                            or any(
                                a < proposed_end - 0.001
                                and b > start_s + 0.001
                                and (a, b) != (start_s, end_s)
                                for a, b in take.occupied
                            )
                        ):
                            return SceneMade("failed", failure_code="no_room")
                        end_s = proposed_end
                else:
                    take, job_id = (
                        None,
                        scene_placement.editable(db, owner_id, item_id, lock=False).job.id,
                    )
        if operation is None:
            if take is None:
                from app.services.generated_scenes import FrameCheckAsk  # noqa: PLC0415

                reworded = reword(stored, dict(change.words))
                if reworded.doc is None:
                    return SceneMade("failed", failure_code=reworded.issues[0].code)
                # Her words are the scene: no designer can remake it, so the pixels alone decide.
                ask = FrameCheckAsk(
                    stage="words",
                    idea=(change.prompt or change.title or "scene")[:600],
                    job_id=job_id,
                )
                designed = self._request(
                    owner_id,
                    item_id,
                    event_id,
                    change.prompt,
                    change.title,
                    reworded.doc,
                    frame_check=ask,
                )
            elif not _passage(take.words, start_s, end_s - start_s):
                return SceneMade("failed", failure_code="passage_gone")
            else:
                designed = self._design(
                    owner_id,
                    item_id,
                    change,
                    event_id,
                    take,
                    (start_s, end_s - start_s),
                    earlier_scene(stored) if change.kind == "again" else None,
                    edit=SceneEdit(
                        previous_prompt=change.previous_prompt,
                        previous_scene=stored,
                        alpha_supported=change.alpha_supported,
                    )
                    if was_transparent
                    or (
                        change.kind == "prompt"
                        and (change.prompt_by_creator or change.prompt != change.previous_prompt)
                    )
                    else None,
                )
            if isinstance(designed, SceneMade):
                return designed
            operation = designed

        def still_wanted() -> str | None:
            with sync_session() as db:
                _, _, shown, _trim = scene_placement.card_window(
                    db, owner_id, item_id, card_id=change.card_id
                )
            return None if shown == from_path else "scene_gone"

        renders = self._follow(owner_id, item_id, event_id, operation, still_wanted)
        if isinstance(renders, SceneMade):
            return renders
        operation = renders[-1]
        if operation.state == "failed":
            return SceneMade("failed", operation.id, failure_code=operation.failure_code)
        if operation.state != "ready" or operation.asset_id is None:
            return SceneMade("making", operation.id)
        with sync_session() as db:
            try:
                # What Undo puts back (KRI-1870): the trim on every change, the length only when
                # this change asks for one (else the card keeps its window).
                before_start, before_end, shown, before_trim = scene_placement.card_window(
                    db, owner_id, item_id, card_id=change.card_id
                )
                previous_length_s = previous_trim_start_s = None
                if shown == from_path:
                    previous_trim_start_s = before_trim
                    if requested_s is not None:
                        previous_length_s = before_end - before_start
                placed = scene_placement.replace(
                    db,
                    owner_id,
                    item_id,
                    card_id=change.card_id,
                    from_asset_id=from_asset_id,
                    to_asset_id=operation.asset_id,
                    length_s=requested_s,
                )
            except PlacementRefused as exc:
                db.rollback()
                return SceneMade("failed", operation.id, failure_code=exc.code)
        if placed == BUSY:
            return SceneMade("making", operation.id)
        return SceneMade(
            "ready",
            operation.id,
            placement_id=placed,
            length_s=requested_s,
            previous_length_s=previous_length_s,
            previous_trim_start_s=previous_trim_start_s,
            **frames_outcome(renders),
        )

    def undo_change(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        card_id: str,
        from_operation_id: uuid.UUID,
        to_operation_id: uuid.UUID,
        restore_length_s: float | None = None,
        restore_trim_start_s: float | None = None,
    ) -> None:
        with sync_session() as db:
            assets = {
                op.id: op.asset_id
                for op in db.scalars(
                    select(GeneratedMediaOperation).where(
                        GeneratedMediaOperation.id.in_((from_operation_id, to_operation_id)),
                        GeneratedMediaOperation.user_id == owner_id,
                    )
                )
            }
            if assets.get(from_operation_id) is None or assets.get(to_operation_id) is None:
                raise ChangeRefused("scene_gone")
            try:
                placed = scene_placement.replace(
                    db,
                    owner_id,
                    item_id,
                    card_id=card_id,
                    from_asset_id=assets[from_operation_id],
                    to_asset_id=assets[to_operation_id],
                    length_s=restore_length_s,
                    trim_start_s=restore_trim_start_s,
                    undo=True,
                )
            except PlacementRefused as exc:
                db.rollback()
                raise ChangeRefused(exc.code) from None
        if placed == BUSY:
            raise RuntimeError("a chat turn holds the draft; try again")

    # -- undo ----------------------------------------------------------------------------------

    def undo_scene(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, placement_id: str) -> None:
        with sync_session() as db:
            if scene_placement.remove(db, owner_id, item_id, card_id=placement_id) == BUSY:
                raise RuntimeError("a chat turn holds the draft; try again")


def _codes(renders: list[GeneratedMediaOperation]) -> list[str]:
    return [
        code
        for render in renders
        for code in ((render.request_metadata or {}).get("frames") or {}).get("codes") or []
    ]


def frames_outcome(renders: list[GeneratedMediaOperation]) -> dict[str, Any]:
    """What the frame check did to the scene that is shown, for its row: ``pass``, ``remade``,
    ``fallback`` or ``unchecked``, and why (the failed looks' codes, or why nothing looked)."""
    record = (renders[-1].request_metadata or {}).get("frames")
    if record is None:
        return {}
    stage = record.get("stage")
    if stage in ("remake", "fallback"):
        return {
            "frames": "remade" if stage == "remake" else "fallback",
            "frames_codes": tuple(_codes(renders[:-1])),
        }
    if record["status"] == "unchecked":
        return {"frames": "unchecked", "frames_codes": (record.get("reason") or "unchecked",)}
    return {"frames": "pass", "frames_codes": ()}


def _trace_clip_length(take: SceneTake) -> None:
    """KRI-1717: the length a Montage scene is designed at, and whether it snapped to beats."""
    from app.services.pipeline_trace import (  # noqa: PLC0415
        pipeline_trace_for,
        record_pipeline_event,
    )

    at_s, length_s, on_beats = take.clip if isinstance(take.clip, tuple) else (None, None, False)
    with pipeline_trace_for(take.job_id):
        record_pipeline_event(
            "scene_clip",
            "length",
            {"at_s": at_s, "length_s": length_s, "on_beats": on_beats},
        )


def _trace_follow_up(job_id: Any, stage: str, renders: list[GeneratedMediaOperation]) -> None:
    from app.services.pipeline_trace import (  # noqa: PLC0415
        pipeline_trace_for,
        record_pipeline_event,
    )

    with pipeline_trace_for(job_id):
        record_pipeline_event(
            "scene_frame_check",
            stage,
            {"operation_id": str(renders[-1].id), "codes": _codes(renders)},
        )


def _seen(doc: dict[str, Any], renders: Sequence[GeneratedMediaOperation]) -> bool:
    """A document already rendered and refused renders the same frames again (the designer may
    itself have fallen back to her words): never render it a second time."""
    from app.pipeline.scene_doc import check_scene_doc  # noqa: PLC0415

    check = check_scene_doc(doc)
    stored = check.doc.model_dump(mode="json") if check.doc is not None else doc
    return any(render.scene_doc == stored for render in renders)


def _frames_refused(renders: list[GeneratedMediaOperation]) -> SceneMade:
    return SceneMade(
        "failed", renders[-1].id, failure_code=FRAMES_FAILED, frames_codes=tuple(_codes(renders))
    )


def _lease(operation_id: uuid.UUID) -> bool:
    """Take the remake of this failed render, or say another request is making it."""
    with sync_session() as db:
        operation = db.get(
            GeneratedMediaOperation, operation_id, with_for_update=True, populate_existing=True
        )
        now = db.scalar(select(func.now()))
        until = (operation.request_metadata or {}).get("remake_lease_until")
        if until and datetime.fromisoformat(until) > now:
            db.rollback()
            return False
        operation.request_metadata = {
            **operation.request_metadata,
            "remake_lease_until": (now + REMAKE_LEASE).isoformat(),
        }
        db.commit()
        return True


def install() -> None:
    """Register the backend in this process (the API and the worker each run one), only while
    the scene switch is on: with it off every scene route stays a 404."""
    if settings.generated_scenes_enabled:
        scene_backend.register_backend(SceneSetBackend())
