"""The real scene backend behind the chat's scene set (KRI-1723).

``propose_ideas`` reads the take and asks the idea proposer (KRI-1708). ``make_scene`` designs one
scene (KRI-1707), makes it into a video in Visuals (KRI-1706) and places it in the draft as a
full-screen card (``scene_placement``). ``undo_scene`` takes the card out again.

**One clock.** The words are the take's own transcript (``overlay_transcript``, written in the
original take's time), and the card windows and the placement come from the edit a
chat turn would see now (the saved Talking variant with the fresh draft head over it). A phone
Talking edit keeps its cards on the original take's time and moves them into the cut timeline
only when the recipe compiles, so the take clock and the card clock are one clock here. The
caption cues are never read: after a cleanup cut they are on the cut clock.

**Spend.** Nothing is paid before the creator picks: proposing is the only call an open makes. A
make polls before it pays: an operation already recorded for the attempt's ``event_id`` is
followed, never designed again. The account switch and the daily limit are checked before the
design, so a scene that could not be made never costs a design. Every paid call carries the job,
item and creator, so the cost ledger can attribute it.

**Pictures** (KRI-1714, ``scene_pictures``). When she agreed to pictures, the designer may ask for
up to two; they are made after the design through the generated-image path and drawn by their
Visuals ids. A picture that cannot be made leaves the scene, which is still made, and the row says
why. A retry, Try again or Edit prompt that asks for the same picture reuses it.

``change_scene`` (KRI-1713) makes a new scene for a placed card and swaps the card's media in its
own window (``scene_placement.replace``): Edit prompt and Try again design again for the words
under the card as the draft holds it now; Edit words renders the stored document with her words
and calls no model. ``undo_change`` swaps the earlier scene back.

Outcomes (``SceneMade``): ``making`` while the operation renders or while a chat turn holds the
draft; ``ready`` once the card is in the draft; ``failed`` (the creator may try again, a new
attempt that designs again) for a refusal, a lost design, a failed render or a card the editor
refused. Failure codes: ``scenes_unavailable``, ``scene_limit_reached``, ``not_editable``,
``passage_gone`` (the video changed and no longer says the idea's words), ``no_room``,
``budget_reached``, ``design_failed``, ``scene_not_designed``, the ``SceneRefused`` codes of
``request_scene``, the render's own failure codes and ``placement_refused``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import select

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
from app.services import scene_placement
from app.services.scene_ideas import SceneIdeas
from app.services.scene_placement import BUSY, PlacementRefused, SegmentNotPossible

log = structlog.get_logger()

# An own prompt names no passage; it covers the first free sentence for this long at most.
OWN_SCENE_S = 3.0
_PASSAGE_WORD_CHARS = 48


@dataclass(frozen=True)
class SceneTake:
    """The take as the scene set sees it. ``words`` are ``{text, start_s, end_s}`` on the take
    clock, ``occupied`` the windows of every card on that clock (a full-screen scene may overlap
    none, on top of the video or full screen)."""

    thread_id: uuid.UUID
    job_id: uuid.UUID
    language: str
    words: tuple[dict[str, Any], ...]
    take_s: float
    occupied: tuple[tuple[float, float], ...]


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


def load_take(db, owner_id: uuid.UUID, item_id: uuid.UUID) -> SceneTake:  # noqa: ANN001
    """The words are the take's own transcript (``overlay_transcript``, the original take's time
    the cards are on), never the caption cues: after a cleanup cut those are on the cut clock."""
    from app.kria.reply_language import thread_reply_language  # noqa: PLC0415
    from app.services.transcript_source import words_from_variant  # noqa: PLC0415

    ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    edit = scene_placement.projected(db, ed).projected
    words = tuple(
        {"text": w["word"], "start_s": float(w["start_s"]), "end_s": float(w["end_s"])}
        for w in words_from_variant(edit) or []
    )
    return SceneTake(
        thread_id=ed.thread.id,
        job_id=ed.job.id,
        language=thread_reply_language(ed.thread) or "",
        words=words,
        take_s=_take_s(ed.job, words),
        occupied=tuple(
            scene_placement.clock(ed, edit).taken_on_take(scene_placement.card_windows(edit))
        ),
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


def _ctx(owner_id: uuid.UUID, item_id: uuid.UUID, job_id: uuid.UUID, request_id: str) -> Any:
    from app.agents._runtime import RunContext  # noqa: PLC0415

    return RunContext(
        creator_id=str(owner_id),
        plan_item_id=str(item_id),
        job_id=str(job_id),
        request_id=request_id,
    )


def _passage(words: tuple[dict[str, Any], ...], start_s: float, length_s: float) -> list[Any]:
    from app.agents.scene_designer import PassageWord  # noqa: PLC0415

    end_s = start_s + length_s
    return [
        PassageWord(text=w["text"][:_PASSAGE_WORD_CHARS], start_s=w["start_s"], end_s=w["end_s"])
        for w in words
        if w["text"].strip() and w["start_s"] < end_s and w["end_s"] > start_s
    ]


def _window(spec: SceneSpec, take: SceneTake, *, designed: bool) -> tuple[float, float] | str:
    """Where the scene plays. Once designed, the window the set keeps: the scene shows that
    passage. Before, a picked idea follows its quote in the take as it is now (a ``segment`` idea
    too: its pause point is chosen when it is placed, `_pause_at`) and an own prompt takes the
    first free sentence."""
    from app.services.scene_ideas import free_window, scene_window  # noqa: PLC0415

    if designed and spec.start_s is not None and spec.length_s is not None:
        return spec.start_s, spec.length_s
    if spec.own:
        room = free_window(
            take.words, take_s=take.take_s, length_s=OWN_SCENE_S, occupied=take.occupied
        )
        return room if room is not None else "no_room"
    room = scene_window(
        spec.quote,
        take.words,
        take_s=take.take_s,
        length_s=spec.length_s or OWN_SCENE_S,
        occupied=take.occupied,
    )
    if room == "not_said":
        return "passage_gone"
    return room if not isinstance(room, str) else "no_room"


def _pause_at(spec: SceneSpec, take: SceneTake, owner_id: uuid.UUID) -> float | None:
    """Where a ``segment`` idea pauses the take (KRI-1715), on the original take: the end of the
    sentence that says its quote. None (it plays as a cover over its quote, as before) for a
    cover idea, an own prompt, a build that cannot show a paused take, or a take that no longer
    says the quote."""
    from app.services.generated_scenes import scene_segments_available  # noqa: PLC0415
    from app.services.scene_ideas import pause_point  # noqa: PLC0415

    if spec.mode != "segment" or spec.own or not scene_segments_available(owner_id):
        return None
    return pause_point(spec.quote, take.words, take_s=take.take_s)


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
                run_agent=run_agent,
                ctx=ctx,
            )

    # -- make ----------------------------------------------------------------------------------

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
            scenes_left_today,
        )

        with sync_session() as db:
            operation = self._operation(db, owner_id, item_id, event_id)
            if operation is None:
                if not generated_scenes_available(owner_id):
                    return SceneMade("failed", failure_code="scenes_unavailable")
                if not scenes_left_today(db, owner_id):
                    return SceneMade("failed", failure_code="scene_limit_reached")
            take = load_take(db, owner_id, item_id)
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
        return self._settle(owner_id, item_id, operation, window, _pause_at(spec, take, owner_id))

    def _design(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        spec: SceneSpec | SceneChange,
        event_id: uuid.UUID,
        take: SceneTake,
        window: tuple[float, float],
    ) -> GeneratedMediaOperation | SceneMade:
        """The paid step, then the scene's operation. Runs with no row lock held."""
        from app.agents._runtime import (  # noqa: PLC0415
            AiBudgetExceededError,
            AiCostControlPolicyError,
            CostControlUnavailableError,
        )
        from app.agents.scene_designer import SceneDesignInput, design_scene  # noqa: PLC0415
        from app.services import scene_pictures  # noqa: PLC0415
        from app.services.pipeline_trace import pipeline_trace_for  # noqa: PLC0415

        start_s, length_s = window
        pictures, note = scene_pictures.allowed(owner_id, spec.pictures)
        design_input = SceneDesignInput(
            language=take.language or "en",
            prompt=spec.prompt[:600],
            prompt_is_hers=spec.prompt_by_creator,
            passage=_passage(take.words, start_s, length_s),
            pictures=pictures,
        )
        ctx = _ctx(owner_id, item_id, take.job_id, f"scene-design:{event_id}")
        try:
            with pipeline_trace_for(take.job_id):
                design = design_scene(design_input, client=self._client, ctx=ctx)
        except (AiBudgetExceededError, AiCostControlPolicyError, CostControlUnavailableError):
            return SceneMade("failed", failure_code="budget_reached")
        except Exception:  # noqa: BLE001 - a lost design is a failed attempt the creator retries
            log.warning("scene_set_design_failed", item_id=str(item_id), exc_info=True)
            return SceneMade("failed", failure_code="design_failed")
        if design.doc is None:
            return SceneMade("failed", failure_code="scene_not_designed")
        placed = scene_pictures.realize(
            design,
            design_input,
            owner_id=owner_id,
            item_id=item_id,
            job_id=take.job_id,
            note=note,
            transport=self._images,
        )
        if placed.doc is None:
            return SceneMade("failed", failure_code="scene_not_designed")
        return self._request(
            owner_id, item_id, event_id, spec.prompt, spec.title, placed.doc, placed.summary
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
    ) -> GeneratedMediaOperation | SceneMade:
        from app.services.generated_scenes import (  # noqa: PLC0415
            SceneRefused,
            SceneRequest,
            request_scene,
        )

        body = SceneRequest(
            client_event_id=event_id, prompt=prompt, title=title[:200], scene=doc, pictures=pictures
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

    def _settle(
        self,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        operation: GeneratedMediaOperation,
        window: tuple[float, float],
        pause_at: float | None = None,
    ) -> SceneMade:
        from app.services.scene_pictures import row_view  # noqa: PLC0415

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
        with sync_session() as db:
            try:
                placed = None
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
                    placed = scene_placement.place(
                        db,
                        owner_id,
                        item_id,
                        asset_id=operation.asset_id,
                        start_s=start_s,
                        end_s=start_s + length_s,
                    )
            except PlacementRefused as exc:
                db.rollback()
                return SceneMade("failed", failure_code=exc.code, **made)
        if placed == BUSY:
            return SceneMade("making", **made)
        return SceneMade("ready", placement_id=placed, **made)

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
        from app.pipeline.scene_words import reword  # noqa: PLC0415
        from app.services.generated_scenes import (  # noqa: PLC0415
            generated_scenes_available,
            scenes_left_today,
        )

        with sync_session() as db:
            operation = self._operation(db, owner_id, item_id, event_id)
            previous = db.get(GeneratedMediaOperation, change.from_operation_id)
            if previous is None or previous.user_id != owner_id or previous.asset_id is None:
                return SceneMade("failed", failure_code="scene_gone")
            from_asset_id = previous.asset_id
            if operation is None:
                if not generated_scenes_available(owner_id):
                    return SceneMade("failed", failure_code="scenes_unavailable")
                if not scenes_left_today(db, owner_id):
                    return SceneMade("failed", failure_code="scene_limit_reached")
                start_s, end_s, shown = scene_placement.card_window(
                    db, owner_id, item_id, card_id=change.card_id
                )
                # The creator may have undone or swapped the card in the editor since the row
                # was written: refuse before the design or render is paid for.
                if shown != previous.output_path:
                    return SceneMade("failed", failure_code="scene_gone")
                stored = dict(previous.scene_doc or {})
                take = load_take(db, owner_id, item_id) if change.kind != "words" else None
        if operation is None:
            if take is None:
                reworded = reword(stored, dict(change.words))
                if reworded.doc is None:
                    return SceneMade("failed", failure_code=reworded.issues[0].code)
                designed = self._request(
                    owner_id, item_id, event_id, change.prompt, change.title, reworded.doc
                )
            elif not _passage(take.words, start_s, end_s - start_s):
                return SceneMade("failed", failure_code="passage_gone")
            else:
                designed = self._design(
                    owner_id, item_id, change, event_id, take, (start_s, end_s - start_s)
                )
            if isinstance(designed, SceneMade):
                return designed
            operation = designed
        if operation.state == "failed":
            return SceneMade("failed", operation.id, failure_code=operation.failure_code)
        if operation.state != "ready" or operation.asset_id is None:
            return SceneMade("making", operation.id)
        with sync_session() as db:
            try:
                placed = scene_placement.replace(
                    db,
                    owner_id,
                    item_id,
                    card_id=change.card_id,
                    from_asset_id=from_asset_id,
                    to_asset_id=operation.asset_id,
                )
            except PlacementRefused as exc:
                db.rollback()
                return SceneMade("failed", operation.id, failure_code=exc.code)
        if placed == BUSY:
            return SceneMade("making", operation.id)
        return SceneMade("ready", operation.id, placement_id=placed)

    def undo_change(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        card_id: str,
        from_operation_id: uuid.UUID,
        to_operation_id: uuid.UUID,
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


def install() -> None:
    """Register the backend in this process (the API and the worker each run one), only while
    the scene switch is on: with it off every scene route stays a 404."""
    if settings.generated_scenes_enabled:
        scene_backend.register_backend(SceneSetBackend())
