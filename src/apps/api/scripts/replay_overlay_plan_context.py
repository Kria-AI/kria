"""Replay Generate media's planner input for a captured phone Talking edit (KRI-1746).

    python scripts/admin.py --prod GET /admin/jobs/<id>/debug > /tmp/<id>.json
    .venv/bin/python scripts/replay_overlay_plan_context.py /tmp/<id>.json [--client-protocol N]

Runs ``plan_context`` offline on the editor snapshot the phone sends for the job's first
variant. No model, storage or database call. Prints, as JSON, the evidence kinds the
recorded ``nova.editor.overlay_generation`` run received next to the replayed ones.

The debug capture drops every ``_``-prefixed assembly-plan field and the editor head, so
the replay rebuilds them from what the capture keeps; ``reconstructed`` lists each one:

- the take's phone source binding (media id, proxy path, length);
- the pinned device recipe, recompiled from the variant's cues and silence cuts;
- the phone's timeline, one ``native-phone-talking-source[-n]`` slot per kept span;
- the live overlay lanes and the take's description, from the recorded planner input.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

for key, value in {
    "STORAGE_BUCKET": "replay",
    "STORAGE_PROVIDER": "gcs",
    "DATABASE_URL": "postgresql://replay@localhost:1/replay",
    "REDIS_URL": "redis://localhost:1",
    "OPENAI_API_KEY": "replay",
    "TOKEN_ENCRYPTION_KEY": "replay",
    "WAITLIST_ADMIN_SECRET": "replay",
    "ALLOWED_ORIGINS": "[]",
    "INTERNAL_API_KEY": "replay",
}.items():
    os.environ.setdefault(key, value)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PLANNER = "nova.editor.overlay_generation"
TALKING_SLOT = "native-phone-talking-source"
TIMING_KEYS = ("slot_id", "clip_index", "in_s", "duration_s", "removed", "transition_after")


def _kinds(evidence: list[dict]) -> dict[str, int]:
    return dict(Counter(row["kind"] for row in evidence))


def _kept_spans(variant: dict) -> tuple[list[tuple[float, float]], float]:
    cut = variant.get("silence_cut") or {}
    length = float(cut["original_duration_s"])
    spans, cursor = [], 0.0
    for row in sorted(cut.get("removed") or [], key=lambda r: r["start_s"]):
        start, end = min(max(row["start_s"], 0), length), min(max(row["end_s"], 0), length)
        if start - cursor > 0.001:
            spans.append((cursor, start))
        cursor = max(cursor, end)
    if length - cursor > 0.001:
        spans.append((cursor, length))
    return spans, length


def _rebuild_device_fields(job, variant: dict, spans, length: float, reconstructed: list) -> None:
    from app.kria.device_render import make_device_request
    from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
    from app.routes.generative_jobs import variant_render_baseline
    from app.services.device_render import DEVICE_RENDER_FIELD, pin_device_request
    from app.services.phone_sources import (
        PHONE_SOURCES_FIELD,
        OriginalMediaDescriptor,
        PhoneSourceBinding,
    )

    plan = job.assembly_plan
    if PHONE_SOURCES_FIELD not in plan:
        take = PhoneSourceBinding(
            media_id=next(iter(variant.get("speech_source_windows") or {"take": None})),
            proxy_path=job.all_candidates["clip_paths"][0],
            generation="replay",
            original=OriginalMediaDescriptor(
                sha256="0" * 64,
                byte_count=1,
                duration_s=length,
                width=1080,
                height=1920,
                orientation_degrees=0,
                has_audio=True,
            ),
        )
        plan[PHONE_SOURCES_FIELD] = [take.model_dump(mode="json")]
        reconstructed.append("phone source binding")
    if DEVICE_RENDER_FIELD not in plan:
        take = PhoneSourceBinding.model_validate(plan[PHONE_SOURCES_FIELD][0])
        recipe = compile_phone_subtitled_plan(
            (take,), caption_cues=variant.get("caption_cues") or [], keep_segments=spans
        )
        request = make_device_request(
            job_id=job.id, variant_id=variant["variant_id"], revision=1, recipe=recipe
        )
        pinned = SimpleNamespace(id=job.id, assembly_plan={})
        pin_device_request(pinned, request, base_generation=variant_render_baseline(variant))
        plan[DEVICE_RENDER_FIELD] = pinned.assembly_plan[DEVICE_RENDER_FIELD]
        reconstructed.append("pinned device recipe")


def _live_lanes(recorded: dict | None, reconstructed: list) -> tuple[dict, list[dict]]:
    """The live overlay lanes and the take's description from the recorded planner input."""
    if not recorded:
        return {}, []
    lanes: dict[str, list] = {}
    for row in recorded.get("existing_overlays") or []:
        if row["kind"] == "media_overlays" and row.get("rect"):
            x0, y0, x1, y1 = row["rect"]
            lanes.setdefault("media_overlays", []).append(
                dict(
                    id=row["id"],
                    kind="image",
                    display_mode="pip",
                    start_s=row["start_s"],
                    end_s=row["end_s"],
                    x_frac=round((x0 + x1) / 2, 6),
                    y_frac=round((y0 + y1) / 2, 6),
                    scale=round(x1 - x0, 6),
                )
            )
        elif row["kind"] == "text_elements":
            lanes.setdefault("text_elements", []).append(
                dict(id=row["id"], text="Title", start_s=row["start_s"], end_s=row["end_s"])
            )
    if lanes:
        reconstructed.append("live overlay lanes (" + ", ".join(sorted(lanes)) + ")")
    seen = [row["quote"] for row in recorded.get("evidence") or [] if row["kind"] == "visual"]
    if seen:
        reconstructed.append("take description")
    return lanes, seen


def replay(capture: dict, client_protocol: int | None = None) -> dict:
    from app.kria.drafts import bootstrap_editor_payload
    from app.routes.generative_jobs import variant_render_baseline
    from app.services.kria_editor_ops import build_editor_snapshot
    from app.services.overlay_generation import (
        OverlayPlanRequest,
        overlay_plan_capacity,
        plan_context,
    )
    from app.services.phone_sources import PHONE_SOURCES_FIELD

    raw = capture["job"]
    variant = raw["assembly_plan"]["variants"][0]
    job = SimpleNamespace(
        id=uuid.UUID(raw["id"]),
        user_id=uuid.UUID(raw["user_id"]),
        mode=raw.get("mode"),
        assembly_plan=raw["assembly_plan"],
        all_candidates=raw.get("all_candidates") or {},
    )
    recorded = next(
        (
            run["input_json"]
            for run in capture.get("agent_runs") or []
            if run["agent_name"] == PLANNER
        ),
        None,
    )
    reconstructed: list[str] = []
    spans, length = _kept_spans(variant)
    _rebuild_device_fields(job, variant, spans, length, reconstructed)
    base = variant_render_baseline(variant)
    payload = bootstrap_editor_payload(job, variant["variant_id"], base)
    phone_slots = [
        dict(
            slot_id=TALKING_SLOT + (f"-{index}" if index else ""),
            clip_index=0,
            in_s=start,
            duration_s=end - start,
            removed=False,
            transition_after="cut",
            transition_duration_s=None,
            native_composite_source=True,
            source_duration_s=length,
        )
        for index, (start, end) in enumerate(spans)
    ]
    reconstructed.append("phone timeline")
    lanes, seen = _live_lanes(recorded, reconstructed)
    payload["sections"] = {**payload["sections"], "timeline_slots": phone_slots, **lanes}
    take = job.assembly_plan[PHONE_SOURCES_FIELD][0]
    assignments = (
        [
            dict(
                media_id=take["media_id"],
                gcs_path=take["proxy_path"],
                storage_generation=take["generation"],
                kind="video",
                analysis={"description": seen[0]},
            )
        ]
        if seen
        else []
    )
    body = OverlayPlanRequest(
        job_id=job.id,
        variant_id=variant["variant_id"],
        base_generation=base,
        document_fingerprint="replay",
        mode=(recorded or {}).get("mode", "automatic"),
        prompt=(recorded or {}).get("prompt", ""),
        editor_snapshot={"editor_payload": payload},
    )
    item = SimpleNamespace(clip_assignments=assignments, voiceover_gcs_path=None)
    context = plan_context(
        job, variant, item, body, [], max_overlays=overlay_plan_capacity(client_protocol)
    )
    research = build_editor_snapshot(job, variant)["slots"]
    return dict(
        job_id=raw["id"],
        recorded=dict(
            evidence=_kinds((recorded or {}).get("evidence") or []),
            language=(recorded or {}).get("language"),
            existing_overlays=len((recorded or {}).get("existing_overlays") or []),
        )
        if recorded
        else None,
        replayed=dict(
            evidence=_kinds(context.evidence),
            language=context.language,
            spoken_language=context.spoken_language,
            max_overlays=context.max_overlays,
            existing_overlays=len(context.existing_overlays),
            speech_quotes=[
                row["quote"][:60] for row in context.evidence if row["kind"] == "speech"
            ][:3],
        ),
        phone_timeline=[[row[k] for k in TIMING_KEYS] for row in phone_slots],
        copilot_research_timeline=[[row.get(k) for k in TIMING_KEYS] for row in research],
        caption_language=variant.get("caption_language"),
        creator_reply_language=job.assembly_plan.get("creator_reply_language"),
        reconstructed=reconstructed,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capture", type=Path, help="admin job debug JSON")
    parser.add_argument("--client-protocol", type=int, help="the calling build's protocol")
    args = parser.parse_args()
    result = replay(json.loads(args.capture.read_text()), args.client_protocol)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
