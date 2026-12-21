"""Daily sweep of phone stage events older than the retention window (KRI-1810).

Age is the server's `received_at`, never the phone's `occurred_at`: a phone with a wrong
clock can neither keep a row nor expire one early. Batched like `cleanup_agent_runs`, so a
first run after a long pause never holds locks for long. Runs on `light`
(`MAINTENANCE_TASK_NAMES`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import text

from app.worker import celery_app

log = structlog.get_logger()

_DELETE_BATCH = 5000
_MAX_BATCHES = 200


@celery_app.task(
    name="tasks.prune_client_stage_events",
    autoretry_for=(),
    max_retries=0,
    # Shares the two-slot `light` machine with Beat; at worst the next day's run resumes.
    soft_time_limit=240,
    time_limit=300,
)
def prune_client_stage_events() -> dict[str, int]:
    from app.config import settings  # noqa: PLC0415
    from app.database import sync_engine  # noqa: PLC0415

    cutoff = datetime.now(UTC) - timedelta(days=settings.client_stage_event_retention_days)
    deleted = 0
    batches = 0
    while batches < _MAX_BATCHES:
        with sync_engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    DELETE FROM client_stage_events
                     WHERE id IN (
                       SELECT id FROM client_stage_events
                        WHERE received_at < :cutoff
                        ORDER BY received_at
                        LIMIT :batch
                     )
                    """
                ),
                {"cutoff": cutoff, "batch": _DELETE_BATCH},
            )
            removed = result.rowcount or 0
        deleted += removed
        batches += 1
        if removed < _DELETE_BATCH:
            break
    if deleted:
        log.info("prune_client_stage_events_done", deleted=deleted, batches=batches)
    return {"deleted": deleted, "batches": batches}
