"""Beat watchdog inside the `light` worker parent (KRI-1650).

`light` runs Celery Beat embedded (`-B`): Beat is a child process of the worker
parent, and nothing ever checks it again. On 2026-11-23 and 2026-11-26 Beat went
silent for 40 and 80 minutes while the parent (so the Fly machine) stayed
`started`, and only an unrelated deploy brought it back.

This thread runs in that parent and makes the process exit when Beat is dead
(the child is gone) or silent (no `beat:last_publish_at` stamp for 5 minutes,
which also catches a child hung on a socket or SIGSTOPped). Fly's `on-failure`
restart policy then restarts the machine.

How it exits (T2 spike, Celery 5.6.3): it sets `WorkController.exitcode` to
EXIT_CODE and sends SIGQUIT to its own process. SIGQUIT is the path a Fly deploy
stop takes (REMAP_SIGTERM=SIGQUIT): the soft-shutdown early exit lets in-flight
tasks finish and late-acked messages are restored. Celery's cold path never sets
the exit code itself, so without the first step the process exits 0 and Fly
does not restart it. A timer backstop hard-exits with the same code if the clean
path has not finished SOFT_SHUTDOWN + BACKSTOP_MARGIN_S later.

Guards, because a watchdog that kills a healthy machine is worse than the bug:
never exits in the first GRACE_S after start (log only), never when Redis is
unreadable while the Beat child is alive, never on a worker without `maintenance`
or without embedded Beat, never once the worker is already shutting down
(a deploy stop stops Beat first; a second SIGQUIT would turn the soft shutdown
into a cold one and cut running tasks), and not at all with
BEAT_WATCHDOG_ENABLED=false.
It does not act on a stuck pool (Beat sending, nothing finishing): killing a
busy worker loses running chat turns; /health/beat's `stalled_side` reports it.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from app.config import settings
from app.services.beat_heartbeat import read_beat_stamps

# EX_SOFTWARE: distinct from Celery's own 1 in Fly's machine event log.
EXIT_CODE = 70
CHECK_INTERVAL_S = 30.0
# Restart-loop guard. Beat's shortest schedule is 30 s, so a healthy Beat has
# stamped long before this ends.
GRACE_S = 180.0
# Ten missed sends of the 30 s schedule; well inside /health/beat's 10 minutes.
STALE_AFTER_S = 300.0
BACKSTOP_MARGIN_S = 60.0
MAINTENANCE_QUEUE = "maintenance"

Action = Literal["ok", "grace", "unknown", "exit"]


@dataclass(frozen=True)
class Verdict:
    action: Action
    reason: str | None = None
    publish_age_s: float | None = None


def evaluate(
    *,
    now: float,
    started_at: float,
    beat_alive: bool | None,
    publish_readable: bool,
    last_publish_at: float | None,
    grace_s: float = GRACE_S,
    stale_after_s: float = STALE_AFTER_S,
) -> Verdict:
    """Decide one check. Pure: every input is passed in.

    beat_alive=None means the process state could not be read; the stamp rule
    alone decides then. A stamp older than this process's start (left by the
    previous machine generation) or no stamp at all counts from the start, so a
    restarted machine is judged on its own Beat, not its predecessor's.
    """
    publish_age_s = None if last_publish_at is None else now - last_publish_at
    if beat_alive is False:
        reason = "beat_process_dead"
    elif not publish_readable:
        return Verdict("unknown", "publish_stamp_unreadable")
    elif now - max(last_publish_at or started_at, started_at) >= stale_after_s:
        reason = "beat_publish_stale"
    else:
        return Verdict("ok", publish_age_s=publish_age_s)
    if now - started_at < grace_s:
        return Verdict("grace", reason, publish_age_s)
    return Verdict("exit", reason, publish_age_s)


def should_start(*, enabled: bool, consumed_queues: set[str], has_embedded_beat: bool) -> bool:
    """Only the `light` worker: consumes `maintenance` and runs Beat embedded.

    The render worker never runs it, and neither does a maintenance worker
    without `-B`: it has no Beat to watch, and restarting it fixes nothing.
    """
    return enabled and MAINTENANCE_QUEUE in consumed_queues and has_embedded_beat


def _emit(line: str) -> None:
    # structlog is not configured in the worker parent; stdout reaches Fly logs.
    print(line, flush=True)


def _record(event: str, fields: dict[str, Any]) -> str:
    return "[beat-watchdog] " + json.dumps({"event": event, **fields}, default=str)


def _arm_backstop(seconds: float, code: int) -> None:
    timer = threading.Timer(seconds, os._exit, args=(code,))
    timer.daemon = True
    timer.name = "beat-watchdog-backstop"
    timer.start()


def collect_process_evidence(parent_pid: int) -> dict[str, Any]:
    """The parent and its children (pid, state, RSS, elapsed) plus free memory,
    for the one log line written before the exit. Never raises."""
    evidence: dict[str, Any] = {"processes": [], "mem_available_kb": None, "mem_total_kb": None}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                key, _, value = line.partition(":")
                if key in ("MemAvailable", "MemTotal"):
                    field = "mem_available_kb" if key == "MemAvailable" else "mem_total_kb"
                    evidence[field] = int(value.split()[0])
    except (OSError, ValueError):
        pass
    try:
        evidence["processes"] = _processes_from_proc(parent_pid)
    except OSError:
        evidence["processes"] = _processes_from_ps(parent_pid)
    except Exception as exc:  # noqa: BLE001
        evidence["processes_error"] = repr(exc)
    return evidence


def _processes_from_proc(parent_pid: int) -> list[dict[str, Any]]:
    clock_ticks = os.sysconf("SC_CLK_TCK")
    page_kb = os.sysconf("SC_PAGE_SIZE") // 1024
    with open("/proc/uptime") as fh:
        uptime = float(fh.read().split()[0])
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as fh:
                stat = fh.read()
        except OSError:
            continue
        # Fields after the parenthesised command: state, ppid, ... starttime
        # (22nd overall), ... rss in pages (24th overall).
        fields = stat[stat.rindex(")") + 2 :].split()
        pid, ppid = int(entry), int(fields[1])
        if parent_pid not in (pid, ppid):
            continue
        found.append(
            {
                "pid": pid,
                "ppid": ppid,
                "name": stat[stat.index("(") + 1 : stat.rindex(")")],
                "state": fields[0],
                "rss_kb": int(fields[21]) * page_kb,
                "elapsed_s": round(uptime - int(fields[19]) / clock_ticks),
            }
        )
    return found


def _processes_from_ps(parent_pid: int) -> list[dict[str, Any]]:
    """macOS (local rehearsal) has no /proc."""
    try:
        out = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid=,stat=,rss=,etime="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 5 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        if parent_pid in (pid, ppid):
            found.append(
                {
                    "pid": pid,
                    "ppid": ppid,
                    "state": parts[2],
                    "rss_kb": int(parts[3]),
                    "elapsed": parts[4],
                }
            )
    return found


class _RedisStampReader:
    """The watchdog's own Redis client: one MGET per check. Not the shared
    beat_heartbeat singleton, whose lock a pool child forked while this thread
    held it would inherit locked."""

    def __init__(self) -> None:
        self._client = None

    def read(self) -> tuple[bool, float | None, float | None]:
        if self._client is None:
            try:
                import redis as redis_lib  # noqa: PLC0415

                self._client = redis_lib.from_url(
                    settings.redis_url, socket_connect_timeout=2, socket_timeout=2
                )
            except Exception:  # noqa: BLE001
                return False, None, None
        readable, publish_at, success_at = read_beat_stamps(self._client)
        if not readable:
            self._client = None  # reconnect next check
        return readable, publish_at, success_at


class BeatWatchdog:
    def __init__(
        self,
        *,
        beat_process: Any,
        controller: Any,
        soft_shutdown_timeout_s: float,
        read_stamps: Callable[[], tuple[bool, float | None, float | None]],
        clock: Callable[[], float] = time.time,
        kill: Callable[[int, int], None] = os.kill,
        arm_backstop: Callable[[float, int], None] = _arm_backstop,
        collect_evidence: Callable[[], dict[str, Any]] | None = None,
        emit: Callable[[str], None] = _emit,
        interval_s: float = CHECK_INTERVAL_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._beat = beat_process
        self._controller = controller
        self._soft_shutdown_timeout_s = soft_shutdown_timeout_s
        self._read_stamps = read_stamps
        self._clock = clock
        self._kill = kill
        self._arm_backstop = arm_backstop
        self._collect_evidence = collect_evidence or (lambda: collect_process_evidence(os.getpid()))
        self._emit = emit
        self._interval_s = interval_s
        self._sleep = sleep
        self.started_at = clock()
        self._last_action: Action | None = None
        self._trip_verdict: Verdict | None = None
        self.stopped = False

    def stop(self) -> None:
        """worker_shutting_down: the worker is already stopping, so never trip."""
        self.stopped = True

    def _beat_alive(self) -> bool | None:
        try:
            return bool(self._beat.is_alive())
        except Exception:  # noqa: BLE001
            return None

    def _stamps(self) -> tuple[bool, float | None, float | None]:
        try:
            return self._read_stamps()
        except Exception:  # noqa: BLE001
            return False, None, None

    def check_once(self) -> Verdict:
        if self._trip_verdict is not None:
            return self._trip_verdict
        if self.stopped:
            return Verdict("ok")
        now = self._clock()
        readable, publish_at, success_at = self._stamps()
        verdict = evaluate(
            now=now,
            started_at=self.started_at,
            beat_alive=self._beat_alive(),
            publish_readable=readable,
            last_publish_at=publish_at,
        )
        if verdict.action == "exit":
            self._trip(verdict, now, success_at)
        elif verdict.action != self._last_action and (
            verdict.action != "ok" or self._last_action is not None
        ):
            self._emit(
                _record(
                    f"beat_watchdog_{verdict.action}",
                    {
                        "reason": verdict.reason,
                        "uptime_s": round(now - self.started_at),
                        "publish_age_s": verdict.publish_age_s,
                    },
                )
            )
        self._last_action = verdict.action
        return verdict

    def _trip(self, verdict: Verdict, now: float, success_at: float | None) -> None:
        self._trip_verdict = verdict
        try:
            evidence = self._collect_evidence()
        except Exception as exc:  # noqa: BLE001
            evidence = {"evidence_error": repr(exc)}
        self._emit(
            _record(
                "beat_watchdog_tripped",
                {
                    "reason": verdict.reason,
                    "exit_code": EXIT_CODE,
                    "uptime_s": round(now - self.started_at),
                    "publish_age_s": verdict.publish_age_s,
                    "success_age_s": None if success_at is None else now - success_at,
                    "beat_pid": getattr(self._beat, "pid", None),
                    "beat_exitcode": getattr(self._beat, "exitcode", None),
                    **evidence,
                },
            )
        )
        self._arm_backstop(self._soft_shutdown_timeout_s + BACKSTOP_MARGIN_S, EXIT_CODE)
        # Celery's cold shutdown never sets the exit code; without this the
        # process exits 0 and Fly's on-failure policy does not restart it.
        self._controller.exitcode = EXIT_CODE
        self._kill(os.getpid(), signal.SIGQUIT)

    def run(self) -> None:
        while self._trip_verdict is None and not self.stopped:
            self._sleep(self._interval_s)
            if self.stopped:
                return
            try:
                self.check_once()
            except Exception as exc:  # noqa: BLE001
                self._emit(_record("beat_watchdog_check_failed", {"error": repr(exc)}))


_active: BeatWatchdog | None = None


def stop_beat_watchdog() -> None:
    """worker_shutting_down hook (app/worker.py). Never raises."""
    if _active is not None:
        _active.stop()


def start_beat_watchdog(consumer: Any) -> BeatWatchdog | None:
    """worker_ready hook (app/worker.py). Returns the started watchdog, or None
    when this worker is not the light worker or the kill switch is off."""
    controller = getattr(consumer, "controller", None)
    beat = getattr(controller, "beat", None)
    try:
        consumed = set(consumer.app.amqp.queues.consume_from.keys())
    except Exception:  # noqa: BLE001
        consumed = set()
    if not should_start(
        enabled=settings.BEAT_WATCHDOG_ENABLED,
        consumed_queues=consumed,
        has_embedded_beat=beat is not None,
    ):
        return None
    soft_shutdown = float(getattr(consumer.app.conf, "worker_soft_shutdown_timeout", 0) or 0)
    watchdog = BeatWatchdog(
        beat_process=beat,
        controller=controller,
        soft_shutdown_timeout_s=soft_shutdown,
        read_stamps=_RedisStampReader().read,
    )
    global _active
    _active = watchdog
    threading.Thread(target=watchdog.run, daemon=True, name="beat-watchdog").start()
    _emit(
        _record(
            "beat_watchdog_started",
            {
                "beat_pid": getattr(beat, "pid", None),
                "grace_s": GRACE_S,
                "stale_after_s": STALE_AFTER_S,
                "interval_s": CHECK_INTERVAL_S,
            },
        )
    )
    return watchdog
