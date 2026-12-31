"""Edit a local cut with the production copilot and atomic editor compiler.

The phone projects only editable fields. Row numbers are aliases for this revision.
There is no server Job, upload, saved variant or access to the Photos library.
"""

from types import SimpleNamespace

from app.kria.contracts import KriaTurnPlan
from app.kria.paid_call_scope import paid_call_request_id
from app.kria.planner import CHAT_EDIT_TIMEOUT_S, chat_edit_deadline
from app.kria.reply_language import say
from app.routes import _copilot
from app.services.kria_editor_ops import (
    build_editor_snapshot,
    compile_editor_ops,
    editor_compile_check,
)


def _projection(timeline: dict):
    titles = []
    for i, row in enumerate(timeline["titles"]):
        title = dict(id=f"t{i}", text=row["text"], start_s=row["start"], end_s=row["end"])
        for key, field in (
            ("size", "size_px"),
            ("font", "font_family"),
            ("color", "color"),
            ("x", "x_frac"),
            ("y", "y_frac"),
        ):
            if key in row:
                title[field] = row[key]
        titles.append(title)
    slots = [
        dict(
            slot_id=f"s{i}",
            clip_index=i,
            in_s=row["offset"],
            duration_s=row["length"],
            source_duration_s=row.get("source"),
            playback_rate=row.get("rate", 1),
            removed=False,
            transition_after=row.get("transition") or "cut",
            transition_duration_s=row.get("overlap"),
            look_preset=row.get("look") or "none",
        )
        for i, row in enumerate(timeline["clips"])
    ]
    variant = dict(
        variant_id="original_text",
        resolved_archetype="montage",
        render_status="ready",
        render_generation_id="local",
        text_elements=titles,
        ai_timeline=dict(beat_grid=[], slots=slots),
    )
    job = SimpleNamespace(
        id="local", assembly_plan={"variants": [variant]}, all_candidates={}, mode="generative"
    )
    snapshot = build_editor_snapshot(job, variant)
    # Cloud source availability is irrelevant. Native validation checks the actual
    # split membership, retained media and source windows on the owner's phone.
    snapshot["allowed_op_families"] = ["text", "clip"]
    for row, clip in zip(snapshot["slots"], timeline["clips"], strict=True):
        row.update(
            media_kind=clip["kind"],
            output_start_s=clip["start"],
            output_end_s=clip["start"] + clip["length"],
        )
    snapshot["duration_s"] = max(row["output_end_s"] for row in snapshot["slots"])
    return job, variant, snapshot


async def edit_cut(
    context: dict, timeline: dict, message: str, *, thread_id, turn_id, creator_id, turns
) -> KriaTurnPlan | None:
    job, variant, editor = _projection(timeline)
    response = await _copilot.run_copilot_turn(
        _copilot.CopilotTurnBody(
            message=message,
            turns=turns[-12:],
            snapshot=editor,
            client_contract_version=2,
            client_request_id=paid_call_request_id(thread_id, "edit-copilot", turn_id),
        ),
        job_id=None,
        deadline_monotonic=chat_edit_deadline(),
        timeout_override_s=CHAT_EDIT_TIMEOUT_S,
        creator_id=str(creator_id),
        compile_check=editor_compile_check(job, variant),
    )
    # A scene, generated visual or permission card requires a different
    # review flow. Never offer just the other half of such a request.
    if (
        response.pending_actions
        or response.scene_actions
        or response.visual_reviews
        or response.cutaway_actions
    ):
        raise ValueError("Additional actions cannot be applied to this local cut")
    if not response.ops:
        if response.needs_clarification and not response.unmet_requests:
            return KriaTurnPlan(mode="respond", turn_value="question", response=response.reply)
        # A request for other footage can only be resolved by the device.
        return None
    if response.unmet_requests or response.needs_clarification or response.rejection_reasons:
        raise ValueError("Partial edit")
    compiled = compile_editor_ops(job, variant, response.ops)
    payload = compiled.payload.model_dump(mode="json", exclude_none=True)
    edit = {}
    if "text_elements" in payload:
        edit["titles"] = payload["text_elements"]
    if "timeline_slots" in payload:
        rows = payload["timeline_slots"]
        originals = {f"s{i}": clip for i, clip in enumerate(timeline["clips"])}
        if len(rows) != len(originals) or {row.get("slot_id") for row in rows} != set(originals):
            raise ValueError("The edit requires a new local source or slot")
        clips = []
        for row in rows:
            source = originals[row["slot_id"]]
            if row.get("playback_rate", 1) != source.get("rate", 1) or any(
                key in row
                for key in (
                    "source_crop",
                    "tilt",
                    "dim",
                    "media_transform",
                    "muted",
                    "source_audio_volume",
                    "freeze_hold_s",
                    "audio_fade_in",
                    "audio_fade_out",
                )
            ):
                raise ValueError("Unsupported local clip change")
            # Keep the phone's custom framing and look adjustments on an unrelated trim.
            clip = {k: row[k] for k in ("slot_id", "in_s", "duration_s", "removed") if k in row}
            if row.get("look_preset", "none") != (source.get("look") or "none"):
                clip["look_preset"] = row.get("look_preset", "none")
            if row.get("transition_after") != (source.get("transition") or "cut") or row.get(
                "transition_duration_s"
            ) != source.get("overlap"):
                clip["transition_after"] = row["transition_after"]
                if row.get("transition_duration_s") is not None:
                    clip["transition_duration_s"] = row["transition_duration_s"]
            clips.append(clip)
        edit["clips"] = clips
    if not edit or set(compiled.before) - {"timeline_slots", "text_elements"}:
        raise ValueError("Unsupported local edit")
    return KriaTurnPlan(
        mode="respond",
        turn_value="review",
        response=say(
            en="Review the changes in the editor. You can undo them before saving.",
            tr="Değişiklikleri düzenleyicide incele. Kaydetmeden önce geri alabilirsin.",
        ),
        recap_plan=dict(context=context, changes=[], middle=False, edit=edit),
    )
