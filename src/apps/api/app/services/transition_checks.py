"""Look at a finished transition in the worker, before anybody is offered it (KRI-1830)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog

from app.models import GeneratedMediaOperation
from app.pipeline.transition_frames import inspect_take
from app.services.frame_inputs import FrameInput, load_frame

log = structlog.get_logger()

FIELD = "transition"
INSPECTION = "inspection"


def inspection(operation: GeneratedMediaOperation, original: Path, copy: Path) -> dict[str, Any]:
    """The note to keep on the operation, none for any other clip. The clip is paid for, so an
    inspection that breaks says `unverified` and never fails the take."""
    if FIELD not in operation.request_metadata:
        return {}
    try:
        pictures = {}
        for side, kept in operation.request_metadata["frames"].items():
            pictures[side] = original.with_name(f"{side}.png")
            pictures[side].write_bytes(
                load_frame(operation.user_id, operation.plan_item_id, FrameInput(**kept))
            )
        found = inspect_take(original, copy, pictures["start"], pictures["end"])
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "transition_inspection_failed",
            operation_id=str(operation.id),
            error_class=type(exc).__name__,
        )
        found = {"version": 1, "verdict": "unverified", "failed": None, "checks": {}}
    log.info(
        "transition_inspected",
        operation_id=str(operation.id),
        verdict=found["verdict"],
        failed=found["failed"],
    )
    return {INSPECTION: found}


def failed_check(operation: GeneratedMediaOperation) -> str | None:
    return (operation.request_metadata.get(INSPECTION) or {}).get("failed")
