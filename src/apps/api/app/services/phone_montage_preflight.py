"""Run the phone montage plan before the approval card (KRI-775).

Merope café M2 (2026-10-21): the approval card went out for a draft that the phone
montage worker (``generative_build._run_phone_unified_montage_job``) then refused ten
seconds after approval: "This draft is about 4.7s; you asked for 14s." That refusal is
decided by a deterministic plan over the brief, strategy and media snapshot approval pins,
so the runtime can know it first. ``phone_montage_blockers`` runs that same plan (the
worker's own ``_unified_montage_clips`` + ``_plan_phone_unified_montage``) and returns
the receipts the worker would refuse on. The runtime folds them into the draft's receipts,
so the existing hold-back says why and asks "a different approach, or this simpler
version?" before any approval card.

What it judges, and why only that:

- ``order`` and ``timing`` requirements: the deterministic plan alone decides them.
- a clip-speed ask (KRI-689, `speed_ask.asks_clip_speed`): the plan grounds it to its cuts
  (or says why it cannot), so its receipt is returned whatever its status and the draft reads
  "Done: ... (clips 1 and 3 play at 2x)" or an honest "Couldn't" before the card.
- never ``text`` placement or wording: the worker's two model steps (landmark names for
  per-clip labels, the creation-text lane) only write text and are skipped here, so a text
  verdict would be a guess. The render's own receipts still judge text. One exception
  (KRI-1024): a creator literal no phone font can draw, which the worker's typography
  step refuses whatever the model steps write. The plan runs under the same phone text
  policy the worker does, and that refusal comes back as a "Couldn't" naming the text and
  the characters. Color emoji are the phone's own and never refused.

Cheap and safe: no model call, no storage call, no write. Blockers return ``None`` (nothing
to say) wherever the worker would not run this planner, and fail open: any error is logged
and the draft goes on exactly as before, with the worker's check as the last word.
Kill switch: ``KRIA_PHONE_MONTAGE_PREFLIGHT_ENABLED=false`` + restart (api + worker).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import structlog

from app.config import settings

if TYPE_CHECKING:
    from app.kria.brief import BriefRequirement, CreativeBrief
    from app.kria.contracts import RequirementReceipt

log = structlog.get_logger()

# The requirement kinds the deterministic phone plan settles on its own (see above).
PREFLIGHT_KINDS = frozenset({"order", "timing"})
_GENERATION = "approval-preflight"


class MontagePreflightSkip(Enum):
    OTHER_WRITER = "other_writer"


def phone_montage_blockers(
    db: Any,
    *,
    creator_id: object,
    item: Any,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any] | None,
    client_protocol: int | None = None,
) -> list[RequirementReceipt]:
    """The receipts the phone montage worker would refuse this draft on ([] = none known).

    ``media_snapshot`` is the one approval will pin (``planned.media_snapshot``, with its
    length plan). ``db`` is only read, for the item's ready Visuals, and only when the
    draft renders through the unified phone montage. ``client_protocol`` is the app build
    that sent the message (KRI-898): the plan holds a freeze only for a build that plays it.
    """
    if not settings.kria_phone_montage_preflight_enabled:
        return []
    from app.pipeline.phone_guided_plan import UnsupportedPhonePlan  # noqa: PLC0415

    started = time.monotonic()
    item_id = str(getattr(item, "id", "") or "")
    try:
        blockers = montage_blockers(
            creator_id=creator_id,
            edit_format=getattr(item, "edit_format", None),
            brief=brief,
            strategy=strategy,
            media_snapshot=media_snapshot,
            visuals=lambda: _ready_visuals(
                db, item=item, user_id=creator_id, strategy=strategy, brief=brief
            ),
            client_protocol=client_protocol,
        )
    except UnsupportedPhonePlan as exc:
        # The planner itself declined; the worker would too. Recorded, not (yet) surfaced.
        log.info(
            "kria_phone_montage_preflight_planner_declined", plan_item_id=item_id, reason=str(exc)
        )
        return []
    except Exception:  # noqa: BLE001 - a broken check must never block a draft
        log.exception("kria_phone_montage_preflight_failed", plan_item_id=item_id)
        return []
    if blockers is None:
        return []
    log.info(
        "kria_phone_montage_preflight",
        plan_item_id=item_id,
        blocked_requirement_ids=[receipt.requirement_id for receipt in blockers],
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return blockers


def readiness_plan_blockers(
    db: Any,
    *,
    creator_id: object,
    item: Any,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any] | None,
    client_protocol: int | None = None,
) -> list[RequirementReceipt]:
    """Speed/keep-whole asks the phone montage plan falls short on, for readiness.

    Leverkusen M2 run 3 (prod 355a33dae, thread d1ac7437): the creator's account has approval
    readiness on, and the runtime ran the KRI-775 plan only without it, so readiness rated
    "Put Taha's scream at the end of clip 2 in slow motion" as "I'll point it out after", the
    card said "have a look", and only the finished video said "Couldn't". The same plan,
    run here, says it before the card. Only checked, unmet, creator-fixable receipts of
    clip-speed and keep-whole asks come back (KRI-1295: any recorded kind, including style).
    A renderer limit stays the after-render note it was; order and
    length keep readiness's own checks. Fails open like ``phone_montage_blockers``.

    KRI-1592: with ``KRIA_UNSTATED_ORDER_DEFAULT_ENABLED`` readiness approves an order ask nothing
    pins (a montage showing Visuals) as "can't promise", while this plan's worker, after approval,
    renders a plan whose order receipt misses and only says so in a note (KRI-129). So order asks
    come back too: a plan that misses the order holds the draft before approval instead of
    rendering in the wrong order.
    """
    from app.kria.brief_checks import _wants_whole_take, needs_creator_choice  # noqa: PLC0415
    from app.kria.photo_placement import is_photo_placement_requirement  # noqa: PLC0415
    from app.kria.speed_ask import asks_clip_speed  # noqa: PLC0415
    from app.services.order_mode import unstated_order_default_on  # noqa: PLC0415

    if brief is None:
        return []
    orders = unstated_order_default_on()
    planned_ids = {
        req.id
        for req in brief.live()
        if (
            asks_clip_speed(req)
            or _wants_whole_take(req)
            or is_photo_placement_requirement(req)
            or (orders and req.kind == "order")
        )
    }
    if not planned_ids:
        return []
    return [
        receipt
        for receipt in phone_montage_blockers(
            db,
            creator_id=creator_id,
            item=item,
            brief=brief,
            strategy=strategy,
            media_snapshot=media_snapshot,
            client_protocol=client_protocol,
        )
        if receipt.requirement_id in planned_ids and needs_creator_choice(receipt)
    ]


def montage_blockers(
    *,
    creator_id: object,
    edit_format: object,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any] | None,
    visuals: Sequence[Any] | Callable[[], Sequence[Any]],
    client_protocol: int | None = None,
) -> list[RequirementReceipt] | None:
    """``None`` when this draft does not render through the unified phone montage, or
    nothing here can be judged; otherwise the checked ``order`` / ``timing`` receipts the
    worker would refuse on, in brief order, in the current reply language.
    """
    from app.kria.brief_checks import (  # noqa: PLC0415
        FINAL_SOURCE_CUTS,
        _wants_whole_take,
        build_receipts,
        montage_final_source_cuts,
        needs_creator_choice,
        plan_facts_from_unified_montage,
        undrawable_phone_text,
    )
    from app.kria.duplicate_uploads import montage_record_fields  # noqa: PLC0415
    from app.services.creator_render_contract import CreatorRenderContractError  # noqa: PLC0415

    # The worker only refuses a draft whose brief was bound at approval.
    if brief is None or not settings.brief_binding_for(creator_id):
        return None
    from app.kria.photo_placement import is_photo_placement_requirement  # noqa: PLC0415
    from app.kria.speed_ask import asks_clip_speed  # noqa: PLC0415
    from app.kria.text_shape_ask import CURVED, text_shape  # noqa: PLC0415

    judged: dict[str, BriefRequirement] = {
        req.id: req
        for req in brief.live()
        if req.kind in PREFLIGHT_KINDS
        or _wants_whole_take(req)
        or is_photo_placement_requirement(req)
    }
    # KRI-689: a clip-speed ask is settled by the same plan (which cuts, which rate, or why
    # not). Its receipt is returned whatever its status, so the draft says "Done: ... (clips 1
    # and 3 play at 2x)" or the honest "Couldn't" before the approval card.
    # KRI-1029: so is a curved-text ask ("Done", or "it stays straight" for a build or a
    # title entrance that can't bend), never the model's "your curved title".
    speed_asks = {
        req.id for req in brief.live() if asks_clip_speed(req) or text_shape(req) == CURVED
    }
    # KRI-1024: creator literals no phone font draws; the plan below says whether the
    # worker's typography step would refuse them.
    refused = [
        receipt for req in brief.live() if (receipt := undrawable_phone_text(req)) is not None
    ]
    if not judged and not speed_asks and not refused:
        return None
    try:
        planned = preflight_montage_plan(
            creator_id=creator_id,
            edit_format=edit_format,
            brief=brief,
            strategy=strategy,
            media_snapshot=media_snapshot,
            visuals=visuals,
            client_protocol=client_protocol,
        )
    except CreatorRenderContractError as exc:
        # KRI-1024: the worker's typography step refuses text no phone font draws.
        if exc.field_path != "phone_text_style" or not refused:
            raise
        return refused
    if planned is None or planned is MontagePreflightSkip.OTHER_WRITER:
        return None
    plan, aliases = planned
    record = plan.record()
    if plan.photo_placement == "overlay":
        if problem := _photo_overlay_preflight_problem(plan, strategy or {}, media_snapshot, brief):
            record["photo_placement_unavailable"] = problem
    # Review of #2129: the plan's FINAL cuts (after freezes, speeds and slides), so keep-whole
    # is judged on what plays.
    record[FINAL_SOURCE_CUTS] = montage_final_source_cuts(plan)
    record.update(montage_record_fields(aliases))
    receipts = build_receipts(
        brief.live(), plan_facts_from_unified_montage(record), include_unchecked=True
    )
    return [
        receipt
        for receipt in receipts
        if (receipt.requirement_id in judged and needs_creator_choice(receipt))
        or (receipt.requirement_id in speed_asks and receipt.verification == "checked")
    ]


def _photo_overlay_preflight_problem(
    plan: Any,
    strategy: Mapping[str, Any],
    media_snapshot: Mapping[str, Any] | None,
    brief: CreativeBrief | None,
) -> str | None:
    from app.agents._schemas.reaction_beats import TimedCard  # noqa: PLC0415
    from app.kria.photo_placement import schedule_photo_windows  # noqa: PLC0415
    from app.kria.turn_visuals import PHOTO_KIND, turn_visuals  # noqa: PLC0415
    from app.services.editor_limits import FRAME_S  # noqa: PLC0415
    from app.services.phone_rollout import phone_timed_cards_supported  # noqa: PLC0415

    if not phone_timed_cards_supported():
        return "lane_unavailable"
    expected = set(
        turn_visuals(
            (
                (str(row["media_id"]), PHOTO_KIND)
                for row in (media_snapshot or {}).get("visuals") or []
                if isinstance(row, Mapping)
                and row.get("kind") == PHOTO_KIND
                and row.get("media_id")
            ),
            strategy=strategy,
            brief=brief,
        )
    )
    from app.kria.photo_placement import overlay_photo_ids, resolve_photo_uses  # noqa: PLC0415

    # Only the photos the creator placed on top are cards; the rest play as full-screen cuts.
    expected = set(overlay_photo_ids(resolve_photo_uses(brief, sorted(expected))))
    planned = set(plan.photo_overlay_ids)
    if expected and planned != expected:
        return "photo_not_ready"
    if not planned:
        return "photo_not_ready"

    media = {row.media_id: row.kind for row in plan.snapshot.media}
    windows: list[tuple[float, float]] = []
    clip_starts: dict[str, float] = {}
    cursor = 0.0
    for cut in plan.snapshot.fast_cuts or ():
        end = cursor + cut.output_duration_s
        if media.get(cut.media_id) == "video":
            windows.append((cursor, end))
            clip_starts.setdefault(cut.media_id, cursor)
        cursor = end
    occupied: list[tuple[float, float]] = []
    already_placed: dict[str, float] = {}
    for raw in strategy.get("timed_cards") or []:
        try:
            card = TimedCard.model_validate(raw)
        except ValueError:
            continue
        start = card.at_s
        if start is None:
            start = clip_starts.get(str(card.clip_id))
            if start is not None:
                start += card.offset_s
        if start is None or start >= cursor:
            if card.visual_id in planned:
                return "photo_timing_unavailable"
            continue
        end = min(cursor, start + card.hold_s)
        occupied.append((start, end))
        already_placed[card.visual_id] = end - start
    pending = []
    for pin in plan.photo_overlay_pins:
        requested = float(pin["hold_s"]) if "hold_s" in pin else None
        if pin["manifest_id"] in already_placed:
            if (
                requested is not None
                and abs(already_placed[pin["manifest_id"]] - requested) >= FRAME_S
            ):
                return "photo_timing_unavailable"
        else:
            pending.append((pin["media_id"], requested))
    try:
        schedule_photo_windows(pending, video_windows=windows, occupied=occupied)
    except ValueError:
        return "not_enough_base_video"
    return None


def preflight_montage_plan(
    *,
    creator_id: object,
    edit_format: object,
    brief: CreativeBrief | None,
    strategy: Mapping[str, Any] | None,
    media_snapshot: Mapping[str, Any] | None,
    visuals: Sequence[Any] | Callable[[], Sequence[Any]],
    client_protocol: int | None = None,
) -> tuple[Any, dict] | MontagePreflightSkip | None:
    """The worker's phone montage plan, a selected other writer, or unresolved inputs.

    Returns ``(UnifiedMontagePlan, duplicate aliases)``. Shared by the KRI-775 blockers and
    the KRI-881 research preview, so both judge the one plan the worker will build.

    Mirrors the dispatch + worker inputs: the clips dispatch hands the worker (an explicit
    selection, byte-identical uploads collapsed), their phone source receipts, the route the
    job would be stamped with, and the approved length plan. ``client_protocol`` is the app
    build that sent the message (KRI-898): the plan holds a freeze only for a build that
    plays it.
    """
    from app.kria.brief_checks import defers_to_unified_montage  # noqa: PLC0415
    from app.kria.duplicate_uploads import collapse_strategy  # noqa: PLC0415
    from app.pipeline.unified_montage import brief_view  # noqa: PLC0415
    from app.services.creator_render_contract import (  # noqa: PLC0415
        PLAN_AUTHORITY_FIELD,
        build_render_contract,
    )
    from app.services.length_planning import supported_length_plan_version  # noqa: PLC0415
    from app.services.length_policy import creator_duration_s  # noqa: PLC0415
    from app.services.phone_destination import phone_drawable_visual_kinds  # noqa: PLC0415
    from app.services.phone_sources import bind_phone_sources  # noqa: PLC0415
    from app.services.phone_text_styling import (  # noqa: PLC0415
        approval_text_policy,
        phone_text_policy_scope,
    )
    from app.services.render_route import (  # noqa: PLC0415
        Route,
        resolve_route,
        route_capabilities_from_settings,
        route_inputs_from_job,
    )
    from app.tasks.content_plan_build import (  # noqa: PLC0415
        _collapse_duplicate_uploads,
        _creator_intent_clip_order,
        _creator_selected_clip_paths,
        _ledger_ordered_paths,
    )
    from app.tasks.generative_build import (  # noqa: PLC0415
        _plan_phone_unified_montage,
        _unified_montage_clips,
    )

    if brief is None or not isinstance(media_snapshot, Mapping):
        return None
    strategy = dict(strategy or {})
    media = dict(media_snapshot)
    edit_format = strategy.get("edit_format") or edit_format
    clip_paths = [str(path) for path in media.get("clip_paths") or []]
    if not clip_paths:
        return None
    if media.get("song_path") or media.get("voiceover_path"):
        return MontagePreflightSkip.OTHER_WRITER
    if not defers_to_unified_montage(
        creator_id=creator_id,
        edit_format=edit_format,
        audio_strategy=strategy.get("audio_strategy"),
        clip_paths=clip_paths,
    ):
        return None
    envelope = media.get("length_plan")
    if envelope is not None and (
        not isinstance(envelope, Mapping)
        or not supported_length_plan_version(envelope)
        or envelope.get("conflicts")
    ):
        # An open length choice is the gate's own question (KRI-476), never a second one.
        return None

    # The clips dispatch hands the worker (`content_plan_build.dispatch_item_render_for`).
    rows = [dict(row) for row in media.get("clip_assignments") or [] if isinstance(row, Mapping)]
    owner = SimpleNamespace(id=None, clip_assignments=rows)
    paths = _creator_selected_clip_paths(owner, clip_paths, strategy, without_proposal=True)
    paths, aliases = _collapse_duplicate_uploads(
        owner, paths, strategy, brief_binding={"brief": brief.model_dump(mode="json")}
    )
    planned_strategy = collapse_strategy(strategy, aliases) if aliases else strategy
    from app.services.clip_order_ledger import snapshot_order, snapshot_shown  # noqa: PLC0415

    ledger_order = snapshot_order(media)
    if ledger_order:
        # The order the creator has the clips in now (dispatch starts from the same one).
        paths = _ledger_ordered_paths(owner, paths, ledger_order)
    paths, _placed = _creator_intent_clip_order(owner, paths, planned_strategy)
    if not paths:
        return None
    try:
        sources = bind_phone_sources(rows, paths)
    except ValueError:
        return None  # dispatch refuses unverified or mixed sources itself

    # The route the job would be stamped with (`render_route.stamp_route`).
    contract = build_render_contract(
        strategy, generation_id=_GENERATION, brief=brief, media_snapshot=media
    )
    if contract is None:
        return None
    candidates: dict[str, Any] = {
        "clip_paths": paths,
        "edit_format": edit_format,
        "creator_strategy": strategy,
        PLAN_AUTHORITY_FIELD: 1,
        # KRI-898: the stamp dispatch writes for the approving build; here, the drafting one.
        **({"creator_client_protocol": client_protocol} if client_protocol is not None else {}),
    }
    inputs = route_inputs_from_job(
        {"creator_brief_binding": {"media_snapshot": media}},
        candidates,
        platform="phone",
        capabilities=route_capabilities_from_settings(),
        contract=contract,
    )
    resolution = resolve_route(inputs) if inputs is not None else None
    if resolution is None:
        return None
    if resolution.route is not Route.UNIFIED_MONTAGE:
        return MontagePreflightSkip.OTHER_WRITER

    placed_visuals = list(visuals() if callable(visuals) else visuals)
    drawable = phone_drawable_visual_kinds()
    if any(visual.kind not in drawable for visual in placed_visuals):
        return None  # the dispatch gate refuses this shape with its own words
    by_path = {str(row.get("gcs_path")): row for row in rows}
    clips = _unified_montage_clips(
        paths,
        [dict(by_path.get(path) or {}) for path in paths],
        {source.proxy_path: source for source in sources},
        facts_on=settings.clip_facts_for(creator_id),
        recap_capture=isinstance(planned_strategy, dict)
        and planned_strategy.get("montage_mode") == "recap_2026",
    )
    # KRI-1024: the worker plans under the job's phone text policy. Without it this plan
    # took a typography branch the worker never takes and passed text the worker refused.
    with phone_text_policy_scope(approval_text_policy(strategy)):
        plan = _plan_phone_unified_montage(
            clips,
            brief_view(brief),
            strategy=planned_strategy,
            visuals=placed_visuals,
            all_candidates=candidates,
            creator_duration_proven=creator_duration_s(brief=brief) is not None,
            approved_length_plan=envelope,
            contract=contract,
            assignments=rows,
            carried_order=ledger_order,
            shown_order=snapshot_shown(media),
        )
    return plan, aliases


def with_blocked_requirements(
    checked: Sequence[BriefRequirement],
    brief: CreativeBrief | None,
    blockers: Sequence[RequirementReceipt],
) -> list[BriefRequirement]:
    """``checked`` plus the requirements ``blockers`` judged, in brief order."""
    if not blockers or brief is None:
        return list(checked)
    wanted = {receipt.requirement_id for receipt in blockers} | {req.id for req in checked}
    return [req for req in brief.live() if req.id in wanted]


def with_blocker_receipts(
    receipts: Sequence[RequirementReceipt], blockers: Sequence[RequirementReceipt]
) -> list[RequirementReceipt]:
    """The draft's receipts with each blocked requirement judged by the phone plan."""
    if not blockers:
        return list(receipts)
    by_id = {receipt.requirement_id: receipt for receipt in blockers}
    merged = [by_id.pop(receipt.requirement_id, receipt) for receipt in receipts]
    return [*merged, *by_id.values()]


def _ready_visuals(
    db: Any,
    *,
    item: Any,
    user_id: object,
    strategy: Mapping[str, Any] | None,
    brief: CreativeBrief | None,
) -> list:
    """The ready Visuals approval would place: the worker's own rows, read-only."""
    from app.tasks.generative_build import edit_visual_rows, unified_visual  # noqa: PLC0415

    rows = edit_visual_rows(
        db, plan_item_id=item.id, user_id=user_id, strategy=dict(strategy or {}), brief=brief
    )
    return [unified_visual(row) for row in rows]
