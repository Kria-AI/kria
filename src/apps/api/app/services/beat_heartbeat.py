"""Beat-liveness heartbeat — the ONLY mechanism that can detect Celery Beat
being fully dead (Fly cost-cut plan / render-worker-autostop, see
agents/DECISIONS.md). A check that is itself Beat-scheduled shares Beat's
exact blind spot: if Beat's process/machine goes down entirely, nothing
Beat-scheduled fires, including a heartbeat check. This module writes a
Redis timestamp from the `task_success` signal (app/worker.py) on every
Beat-scheduled task's successful completion, and exposes a read-side check
consumed by `GET /health/beat` (app/main.py) — pinged from OUTSIDE this app
by `.github/workflows/beat-health.yml` (15-min cron, since 2026-08-04),
since that's the only kind of check immune to Beat's own death.

KRI-1650 adds a second stamp, written by the Beat process itself each time it
sends a Beat-scheduled task (`before_task_publish` in app/worker.py, throttled
to one write per 15 s). The success stamp alone cannot tell "Beat stopped
sending" from "the light workers stopped finishing"; the two ages together
can, and the publish age is what the in-process watchdog
(app/services/beat_watchdog.py) restarts the light machine on.

Why this specifically matters now: before render-worker autostop, if Beat
died, the render worker kept running and kept consuming jobs normally (it
was never stopped). After autostop, the ONLY thing that restarts a stopped
render worker on a missed wake-hook call is Beat's own lifecycle backstop
task (tasks.manage_render_worker_lifecycle) — so Beat's death now means
every future render sits `queued` forever, silently (the API still returns
200 on job creation). This heartbeat is what makes that failure mode
detectable at all; nothing inside this app can detect it on its own.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

import structlog

from app.config import settings

log = structlog.get_logger()

_BEAT_HEARTBEAT_KEY = "beat:last_success_at"
_BEAT_PUBLISH_KEY = "beat:last_publish_at"
# Upstash bills per command: ~20 Beat sends a minute would otherwise be ~0.9M
# extra SETs a month. 15 s keeps the stamp 20x finer than the watchdog's
# 5-minute threshold.
_PUBLISH_STAMP_MIN_INTERVAL_S = 15.0
# monotonic() of the last successful publish-stamp write, per process. Only the
# Beat process writes, and Beat sends from a single thread.
_last_publish_write: float | None = None

_heartbeat_redis_lock = threading.Lock()
_heartbeat_redis_client = None


def _get_heartbeat_redis():
    """Module-singleton Redis client — same per-module pooled pattern used
    throughout this codebase (clip_cache.py, the wake-hook debounce in
    worker.py, the lifecycle idle-tracker in maintenance.py)."""
    global _heartbeat_redis_client
    if _heartbeat_redis_client is not None:
        return _heartbeat_redis_client
    with _heartbeat_redis_lock:
        if _heartbeat_redis_client is not None:
            return _heartbeat_redis_client
        try:
            import redis as redis_lib  # noqa: PLC0415

            client = redis_lib.from_url(
                settings.redis_url, socket_connect_timeout=2, socket_timeout=2
            )
            client.ping()
            _heartbeat_redis_client = client
        except Exception as exc:  # noqa: BLE001
            log.warning("beat_heartbeat_redis_unavailable", error=str(exc))
            return None
    return _heartbeat_redis_client


def record_beat_task_success() -> None:
    """Write 'now' as the last-successful-Beat-task-run timestamp.

    Called from the task_success signal handler in worker.py, already
    filtered to Beat-scheduled task names only (BEAT_SCHEDULED_TASK_NAMES).
    Never raises — best-effort, matching every other signal handler in
    this codebase.
    """
    client = _get_heartbeat_redis()
    if client is None:
        return
    try:
        client.set(_BEAT_HEARTBEAT_KEY, str(datetime.now(UTC).timestamp()))
    except Exception as exc:  # noqa: BLE001
        log.warning("beat_heartbeat_write_failed", error=str(exc))


def record_beat_publish() -> None:
    """Write 'now' as the last time Beat itself sent a Beat-scheduled task.

    Called from the before_task_publish handler in worker.py, only inside the
    Beat process and only for BEAT_SCHEDULED_TASK_NAMES. Written BEFORE the
    publish, so a Beat that hangs inside a publish stops moving the stamp.
    At most one write per _PUBLISH_STAMP_MIN_INTERVAL_S; a failed write is
    retried on the next send. Never raises.
    """
    global _last_publish_write
    now = time.monotonic()
    if (
        _last_publish_write is not None
        and now - _last_publish_write < _PUBLISH_STAMP_MIN_INTERVAL_S
    ):
        return
    client = _get_heartbeat_redis()
    if client is None:
        return
    try:
        client.set(_BEAT_PUBLISH_KEY, str(datetime.now(UTC).timestamp()))
    except Exception as exc:  # noqa: BLE001
        log.warning("beat_publish_stamp_write_failed", error=str(exc))
        return
    _last_publish_write = now


def _as_timestamp(raw) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def read_beat_stamps(client) -> tuple[bool, float | None, float | None]:
    """Returns (readable, last_publish_at, last_success_at) in one MGET.

    For the watchdog, which reads every 30 s with its own client (one Upstash
    command per check, and no shared lock a forked pool child could inherit).
    readable=False when the read fails.
    """
    try:
        raw_publish, raw_success = client.mget([_BEAT_PUBLISH_KEY, _BEAT_HEARTBEAT_KEY])
    except Exception as exc:  # noqa: BLE001
        log.warning("beat_stamps_read_failed", error=str(exc))
        return False, None, None
    return True, _as_timestamp(raw_publish), _as_timestamp(raw_success)


def read_beat_publish_at() -> tuple[bool, float | None]:
    """Returns (readable, last_publish_at).

    readable=False when Redis is unreachable or the read fails: the caller
    cannot tell anything. (True, None) when Redis answered but there is no
    usable stamp (never written, or malformed).
    """
    client = _get_heartbeat_redis()
    if client is None:
        return False, None
    try:
        raw = client.get(_BEAT_PUBLISH_KEY)
    except Exception as exc:  # noqa: BLE001
        log.warning("beat_publish_stamp_read_failed", error=str(exc))
        return False, None
    return True, _as_timestamp(raw)


def beat_publish_age_seconds() -> float | None:
    """Seconds since Beat last sent a Beat-scheduled task, or None when there
    is no reading (Redis down, or never written)."""
    _, last_publish_at = read_beat_publish_at()
    if last_publish_at is None:
        return None
    return datetime.now(UTC).timestamp() - last_publish_at


def stalled_side(healthy: bool, publish_age_seconds: float | None) -> str | None:
    """Which side a stale /health/beat points at.

    None when healthy. "beat" when Beat itself stopped sending (dead or hung
    child, H1/H2), "workers" when Beat still sends but the light pool stopped
    finishing Beat tasks (H3/H4), "unknown" when there is no publish reading.
    """
    if healthy:
        return None
    if publish_age_seconds is None:
        return "unknown"
    if publish_age_seconds < settings.BEAT_HEARTBEAT_STALE_AFTER_MIN * 60:
        return "workers"
    return "beat"


def beat_heartbeat_status() -> tuple[bool, float | None]:
    """Returns (healthy, age_seconds).

    healthy=False when: no heartbeat has EVER been recorded, the most
    recent one is older than BEAT_HEARTBEAT_STALE_AFTER_MIN minutes, or
    Redis itself is unreachable. "Never recorded" is deliberately treated
    the same as "stale" rather than assumed healthy — a fresh deploy with a
    legitimately-not-yet-fired first tick and an actually-dead Beat look
    identical from this read alone, and reporting unhealthy in that narrow
    window is the safe direction to be wrong in.

    age_seconds is None when there's no reading at all (never recorded, or
    Redis unavailable) — distinct from "saw one, it's just old."
    """
    client = _get_heartbeat_redis()
    if client is None:
        return False, None
    try:
        raw = client.get(_BEAT_HEARTBEAT_KEY)
    except Exception as exc:  # noqa: BLE001
        log.warning("beat_heartbeat_read_failed", error=str(exc))
        return False, None
    if not raw:
        return False, None
    try:
        last_success_at = float(raw)
    except (TypeError, ValueError):
        return False, None
    age_seconds = datetime.now(UTC).timestamp() - last_success_at
    healthy = age_seconds < settings.BEAT_HEARTBEAT_STALE_AFTER_MIN * 60
    return healthy, age_seconds
