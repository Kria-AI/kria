"""Tie selected library assets to words that are still audible in the editor."""

from __future__ import annotations

import re
import unicodedata
from uuid import NAMESPACE_URL, uuid5

from app.agents._runtime import SUCCESS_OUTCOMES, AgentError
from app.agents._schemas.visual_block import MAX_VISUAL_ROWS
from app.agents.overlay_placement import MAX_PLACEMENT_ASSETS
from app.services.overlay_generation import PlannedOverlay, _speech_start, _tokens
from app.services.passage_placement import PlacementCandidate


def project_speech(facts, original_slots, current_slots):
    """Project saved words through the source windows. Drop missing or ambiguous audio."""
    result = []
    for fact in facts:
        group = []
        previous = None

        def flush():
            if group:
                result.append(
                    dict(
                        kind="speech",
                        reference_id=f"speech-{len(result)}",
                        quote=" ".join(w["quote"] for w in group),
                        words=list(group),
                        start_s=group[0]["start_s"],
                        end_s=group[-1]["end_s"],
                    )
                )
                group.clear()

        for w in fact["words"]:
            start, end = w["start_s"], w["end_s"]
            origins = [
                s
                for s in original_slots
                if s["output_start_s"] <= start and end <= s["output_end_s"]
            ]
            matches = []
            if len(origins) == 1:
                old = origins[0]
                rate = float(old.get("playback_rate") or 1)
                a, b = [
                    float(old.get("in_s") or 0) + (t - old["output_start_s"]) * rate
                    for t in (start, end)
                ]
                for i, new in enumerate(current_slots):
                    if old.get("clip_index") is None or old["clip_index"] != new.get("clip_index"):
                        continue
                    if (
                        old.get("media_id")
                        and new.get("media_id")
                        and old["media_id"] != new["media_id"]
                    ):
                        continue
                    src = float(new.get("in_s") or 0)
                    r = float(new.get("playback_rate") or 1)
                    if r <= 0 or new.get("muted") or new.get("source_audio_volume") == 0:
                        continue
                    x, y = [new["output_start_s"] + (t - src) / r for t in (a, b)]
                    if new["output_start_s"] <= x < y <= new["output_end_s"] + 1e-6:
                        matches.append((i, x, y))
            if len(matches) != 1:
                flush()
                previous = None
                continue
            i, x, y = matches[0]
            if previous != i:
                flush()
            previous = i
            group.append(dict(quote=w["quote"], start_s=round(x, 3), end_s=round(y, 3)))
        flush()
    return sorted(result, key=lambda f: f["start_s"])


def match_visuals(
    ids, assets, speech, *, anchors, duration, occupied, capacity, semantic, insertion=None
):
    by_id = {a["id"]: a for a in assets}
    reasons = dict.fromkeys(ids, "no_match" if speech else "no_speech")
    intervals = list(occupied)
    rows = []

    def add(id, quote, near=None):
        if not quote or not quote.strip():
            return False
        hits = []
        for fact in speech:
            try:
                start = _speech_start(fact, quote)
            except ValueError:
                continue
            if near is None or abs(start - near) <= 1:
                hits.append((start, fact))
        if len(hits) != 1:
            return False
        start, fact = hits[0]
        asset = by_id[id]
        length = (asset.get("duration_s") or 0) if asset["kind"] == "video" else 2.5
        end = min(
            duration,
            start + min(length, 2.5),
            insertion if insertion is not None and insertion > start else duration,
        )
        # An existing title can clear partway through the first spoken word.
        # Keep the original end and never carry the cue into the next word.
        word_end = next((w["end_s"] for w in fact.get("words", []) if w["start_s"] == start), start)
        for a, b in sorted(intervals):
            if a <= start < b:
                if b >= word_end:
                    end = start
                    break
                start = b
            elif start < a < end:
                end = a
        # Two close spoken cues can share the available time. Only shorten a row
        # from this request. A manually placed or previously saved row is immutable.
        shorten = []
        for prior in rows:
            if prior.start_s <= start < prior.end_s:
                if start - prior.start_s < 0.2:
                    end = start
                else:
                    shorten.append(prior)
            elif start < prior.start_s < end:
                end = prior.start_s
        if end - start < 0.2:
            reasons[id] = "occupied"
            return True
        if len(rows) >= capacity:
            reasons[id] = "full"
            return True
        for prior in shorten:
            prior.end_s = start
        rows.append(
            PlannedOverlay(
                id=uuid5(NAMESPACE_URL, "kria/visual-placement/" + id),
                kind="library_asset",
                title=str(asset.get("source_filename") or "Visual")[:100],
                asset_id=id,
                start_s=start,
                end_s=end,
                reason=quote[:300],
                evidence=[
                    dict(kind="speech", reference_id=fact["reference_id"], quote=quote[:500])
                ],
            )
        )
        reasons.pop(id)
        return True

    remaining = []
    for id in ids:
        if id not in by_id:
            reasons[id] = "unavailable"
        elif by_id[id]["kind"] == "video" and (by_id[id].get("duration_s") or 0) < 0.2:
            reasons[id] = "unavailable"
        elif capacity == 0:
            reasons[id] = "full"
        elif not add(id, (by_id[id].get("analysis") or {}).get("spoken_anchor") or anchors.get(id)):
            remaining.append(id)
    unmatched = []
    for id in remaining:
        a = by_id[id]
        candidate = PlacementCandidate.from_pool_row(a)
        phrases = (candidate.user_context, candidate.subject, candidate.description)
        if not any(
            add(id, p)
            for p in phrases
            if 0 < len(p) <= 300
            and (len(_tokens(p)) >= 2 or (p == candidate.subject and len(p.strip()) >= 3))
        ):
            unmatched.append(a)
    if semantic and speech and unmatched and len(rows) < capacity:
        candidates = unmatched[:MAX_PLACEMENT_ASSETS]
        for row in unmatched[MAX_PLACEMENT_ASSETS:]:
            reasons[row["id"]] = "timing_unavailable"
        try:
            matches = semantic(
                candidates, speech, intervals + [(r.start_s, r.start_s + 0.2) for r in rows]
            )
        except AgentError:
            matches = None
        if matches is None:
            for row in candidates:
                reasons[row["id"]] = "timing_unavailable"
        for match in matches or []:
            if (
                match.asset_id in reasons
                and reasons[match.asset_id] == "no_match"
                and match.confidence_tier in {"likely", "confident"}
            ):
                add(match.asset_id, match.transcript_anchor, match.start_s)
    if len(rows) >= capacity:
        reasons = {id: "full" if reason == "no_match" else reason for id, reason in reasons.items()}
    return sorted(rows, key=lambda r: r.start_s), reasons


def recover_photo_anchors(db, item_id, job_id, pool, anchors):
    """Older photo imports kept the suggested name and content hash, but lost the quote."""
    from sqlalchemy import select

    from app.agents.overlay_generation import OverlayGenerationAgent
    from app.models import AgentRun
    from app.services.overlay_generation import PHOTO_KINDS, photo_subject_name

    result = dict(anchors)
    missing = {}
    for asset in pool:
        key = str(asset.id)
        if asset.kind != "image" or key in result or (asset.analysis or {}).get("spoken_anchor"):
            continue
        match = re.fullmatch(
            r"(.{1,80}) [0-9a-f]{12}[.](?:jpg|png)",
            unicodedata.normalize("NFC", asset.source_filename or ""),
        )
        if match and asset.created_at:
            missing[key] = (match[1], asset.created_at)
    if not missing:
        return result

    plans = db.execute(
        select(AgentRun.created_at, AgentRun.output_json)
        .where(
            AgentRun.plan_item_id == item_id,
            AgentRun.job_id == job_id,
            AgentRun.agent_name == OverlayGenerationAgent.spec.name,
            AgentRun.outcome.in_(SUCCESS_OUTCOMES),
            AgentRun.created_at <= max(at for _, at in missing.values()),
        )
        .order_by(AgentRun.created_at.desc())
        .limit(24)
    ).all()
    for key, (name, uploaded) in missing.items():
        plan = next((output for at, output in plans if at <= uploaded), None)
        if not isinstance(plan, dict) or not isinstance(plan.get("overlays"), list):
            continue
        rows = [
            row
            for row in plan["overlays"]
            if isinstance(row, dict)
            and row.get("kind") == "image"
            and isinstance(row.get("depicts"), str)
            and row["depicts"] in PHOTO_KINDS
            and isinstance(row.get("title"), str)
            and unicodedata.normalize("NFC", photo_subject_name(row["title"])) == name
        ]
        if len(rows) != 1 or not isinstance(rows[0].get("evidence"), list):
            continue
        quotes = {
            ref["quote"]
            for ref in rows[0]["evidence"]
            if isinstance(ref, dict)
            and ref.get("kind") == "speech"
            and isinstance(ref.get("quote"), str)
            and ref["quote"].strip()
        }
        if len(quotes) == 1:
            result[key] = quotes.pop()
    return result


def library_plan(db, owner_id, item_id, body, ctx, *, allow_semantic):
    from sqlalchemy import select

    from app.agents._model_client import default_client
    from app.agents.overlay_placement import (
        OverlayPlacementAgent,
        OverlayPlacementInput,
        PlacementAsset,
    )
    from app.models import PlanItemAsset
    from app.services.generated_image_grounding import with_generated_grounding
    from app.services.generated_scenes import is_generated_scene
    from app.services.overlay_generation import owned_edit, plan_context

    job, variant, item = owned_edit(db, owner_id, item_id, body)
    ids = [str(id) for id in body.selected_asset_ids]
    pool = db.scalars(
        select(PlanItemAsset).where(
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.id.in_(body.selected_asset_ids),
            PlanItemAsset.status == "ready",
            PlanItemAsset.kind.in_(("image", "video")),
        )
    ).all()
    assets = [
        dict(
            id=str(a.id),
            kind=a.kind,
            duration_s=a.duration_s,
            source_filename=a.source_filename,
            user_context=a.user_context,
            analysis=with_generated_grounding(a.analysis, a.user_context),
        )
        for a in pool
        if not is_generated_scene(a.analysis)
    ]
    context = plan_context(job, variant, item, body, [], library_placement=True)

    def semantic(candidates, facts, occupied):
        words = [
            dict(word=w["quote"], start_s=w["start_s"], end_s=w["end_s"])
            for f in facts
            for w in f["words"]
        ]
        if len(words) > 1200:
            return None
        choices = []
        for row in candidates:
            c = PlacementCandidate.from_pool_row(row)
            choices.append(
                PlacementAsset(
                    asset_id=c.asset_id,
                    kind=c.kind,
                    origin=c.origin,
                    subject=c.subject,
                    generation_prompt=c.generation_prompt,
                    description=c.description,
                    on_screen_text=c.on_screen_text,
                    brands=list(c.brands),
                    user_context=c.user_context,
                    duration_s=row["duration_s"],
                )
            )
        return (
            OverlayPlacementAgent(default_client())
            .run(
                OverlayPlacementInput(
                    words=words,
                    assets=choices,
                    occupied=[list(v) for v in occupied],
                    duration_s=context.duration_s,
                    spoken_language=context.spoken_language or "",
                    archetype=variant.get("resolved_archetype") or "talking_head",
                ),
                ctx=ctx,
            )
            .placements
        )

    speech = [f for f in context.evidence if f["kind"] == "speech"]
    payload = body.editor_snapshot.get("editor_payload", body.editor_snapshot)
    sections = payload.get("sections", payload)
    blocks = sections.get("visual_blocks", variant.get("visual_blocks")) or []
    cards = sections.get("phone_timed_cards", variant.get("phone_timed_cards")) or []
    overlays = sections.get("media_overlays", variant.get("media_overlays")) or []
    existing = {
        str(row.get("asset_id") or row.get("media_asset_id") or row.get("media_id"))
        for row in [*blocks, *overlays, *cards]
        if not row.get("removed")
    }
    occupied = [(r["start_s"], r["end_s"]) for r in context.existing_overlays]
    for card in cards:
        start, end = card.get("start_s", card.get("at_s")), card.get("end_s")
        if (
            not card.get("removed")
            and isinstance(start, (int, float))
            and isinstance(end, (int, float))
            and 0 <= start < end
        ):
            occupied.append((start, end))
    rows, unplaced = match_visuals(
        [id for id in ids if id not in existing],
        assets,
        speech,
        anchors=recover_photo_anchors(
            db, item_id, job.id, pool, {str(k): v for k, v in body.spoken_anchors.items()}
        ),
        duration=context.duration_s,
        insertion=context.insertion_base,
        occupied=occupied,
        capacity=max(0, MAX_VISUAL_ROWS - len(blocks)),
        semantic=semantic if allow_semantic else None,
    )
    unplaced.update(dict.fromkeys(existing.intersection(ids), "already_placed"))
    return dict(
        document_fingerprint=body.document_fingerprint,
        base_generation=body.base_generation,
        overlays=rows,
        unplaced=unplaced,
    )
