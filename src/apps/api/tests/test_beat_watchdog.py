"""Failure modes of the Beat watchdog (KRI-1650), written before the code.

The watchdog runs inside the `light` worker parent and makes the process exit
when the embedded Beat child is dead or silent, so Fly restarts the machine.
A watchdog that kills a healthy machine is worse than the bug, so most cases
here pin when it must NOT exit:

- FM3  Beat process dead (after the grace) -> exit.
- FM4  no Beat publish stamp for 5 minutes -> exit; 4:59 -> no exit.
- FM5  less than 3 minutes since start -> never exit, whatever it sees.
- FM6  BEAT_WATCHDOG_ENABLED off -> nothing starts.
- FM7  render worker, or no embedded Beat -> nothing starts.
- FM14 Redis unreadable while Beat is alive -> never exit (cannot tell).
- FM10 (unit half) the exit is non-zero: Celery's own SIGQUIT path exits 0,
  which Fly's on-failure policy does not restart (T2 spike).
"""

from __future__ import annotations

import json
import signal
import types

import pytest

from app.services import beat_watchdog as wd

STALE = 300.0
GRACE = 180.0
T0 = 1_000_000.0


def _evaluate(**overrides):
    kwargs = {
        "now": T0 + 3600.0,
        "started_at": T0,
        "beat_alive": True,
        "publish_readable": True,
        "last_publish_at": T0 + 3590.0,
        "grace_s": GRACE,
        "stale_after_s": STALE,
    }
    kwargs.update(overrides)
    return wd.evaluate(**kwargs)


# ── FM3: dead Beat process ──────────────────────────────────────────────────


def test_fm3_dead_beat_process_exits():
    verdict = _evaluate(beat_alive=False)
    assert verdict.action == "exit"
    assert verdict.reason == "beat_process_dead"


def test_fm3_dead_beat_exits_even_when_redis_is_unreadable():
    """The process table, not Redis, proves this one."""
    verdict = _evaluate(beat_alive=False, publish_readable=False, last_publish_at=None)
    assert verdict.action == "exit"
    assert verdict.reason == "beat_process_dead"


def test_fm3_unknown_process_state_falls_back_to_the_stamp():
    """is_alive() raising gives None: only the stamp rule decides then."""
    assert _evaluate(beat_alive=None).action == "ok"
    stale = _evaluate(beat_alive=None, last_publish_at=T0 + 3600.0 - STALE)
    assert stale.action == "exit"
    assert stale.reason == "beat_publish_stale"


# ── FM4: silent Beat (hung, SIGSTOPped) ─────────────────────────────────────


def test_fm4_publish_stamp_five_minutes_old_exits():
    verdict = _evaluate(last_publish_at=T0 + 3600.0 - STALE)
    assert verdict.action == "exit"
    assert verdict.reason == "beat_publish_stale"
    assert verdict.publish_age_s == pytest.approx(STALE)


def test_fm4_publish_stamp_just_under_five_minutes_does_not_exit():
    verdict = _evaluate(last_publish_at=T0 + 3600.0 - (STALE - 1))
    assert verdict.action == "ok"


def test_fm4_missing_stamp_counts_from_watchdog_start():
    """No stamp at all (first deploy, Beat hung before its first send): the
    age runs from the watchdog's own start, so it still trips, just not early."""
    assert _evaluate(now=T0 + STALE - 1, last_publish_at=None).action == "ok"
    verdict = _evaluate(now=T0 + STALE, last_publish_at=None)
    assert verdict.action == "exit"
    assert verdict.reason == "beat_publish_stale"


def test_fm4_stamp_from_before_this_start_does_not_count_against_it():
    """A stale stamp left by the previous machine generation must not trip a
    fresh process the moment its grace ends."""
    verdict = _evaluate(now=T0 + GRACE + 30, last_publish_at=T0 - 7200.0)
    assert verdict.action == "ok"


# ── FM5: restart-loop guard ─────────────────────────────────────────────────


@pytest.mark.parametrize("beat_alive", [True, False, None])
@pytest.mark.parametrize("publish_readable", [True, False])
@pytest.mark.parametrize("last_publish_at", [None, T0 - 7200.0, T0])
@pytest.mark.parametrize("uptime", [0.0, 60.0, GRACE - 1])
def test_fm5_inside_grace_never_exits(beat_alive, publish_readable, last_publish_at, uptime):
    verdict = _evaluate(
        now=T0 + uptime,
        beat_alive=beat_alive,
        publish_readable=publish_readable,
        last_publish_at=last_publish_at,
    )
    assert verdict.action != "exit"


def test_fm5_dead_beat_inside_grace_is_logged_not_acted_on():
    verdict = _evaluate(now=T0 + GRACE - 1, beat_alive=False)
    assert verdict.action == "grace"
    assert verdict.reason == "beat_process_dead"


def test_fm5_grace_ends_at_three_minutes():
    assert _evaluate(now=T0 + GRACE - 1, beat_alive=False).action == "grace"
    assert _evaluate(now=T0 + GRACE, beat_alive=False).action == "exit"


# ── FM14: Redis unreadable ──────────────────────────────────────────────────


@pytest.mark.parametrize("hours", [0.1, 1, 24])
def test_fm14_unreadable_stamp_with_live_beat_never_exits(hours):
    verdict = _evaluate(now=T0 + hours * 3600.0, publish_readable=False, last_publish_at=None)
    assert verdict.action == "unknown"


# ── FM6 / FM7: where it runs ────────────────────────────────────────────────


def test_fm6_flag_off_never_starts():
    assert not wd.should_start(
        enabled=False, consumed_queues={"maintenance", "agent-control"}, has_embedded_beat=True
    )


def test_fm7_render_worker_never_starts():
    assert not wd.should_start(
        enabled=True,
        consumed_queues={"celery", "plan-jobs", "overlay-jobs", "creator-guided-jobs"},
        has_embedded_beat=False,
    )


def test_fm7_maintenance_worker_without_embedded_beat_never_starts():
    """Nothing to watch, and nothing a restart of this process could fix."""
    assert not wd.should_start(
        enabled=True, consumed_queues={"maintenance"}, has_embedded_beat=False
    )


def test_fm7_light_worker_with_embedded_beat_starts():
    assert wd.should_start(
        enabled=True, consumed_queues={"maintenance", "agent-control"}, has_embedded_beat=True
    )


def _consumer(queues, beat):
    controller = types.SimpleNamespace(beat=beat, exitcode=None)
    app = types.SimpleNamespace(
        amqp=types.SimpleNamespace(
            queues=types.SimpleNamespace(consume_from=dict.fromkeys(queues))
        ),
        conf=types.SimpleNamespace(worker_soft_shutdown_timeout=240.0),
    )
    return types.SimpleNamespace(controller=controller, app=app)


class _Beat:
    def __init__(self, alive=True, pid=4242):
        self.alive = alive
        self.pid = pid
        self.exitcode = None if alive else -9

    def is_alive(self):
        return self.alive


def test_fm6_start_with_flag_off_starts_no_thread(monkeypatch):
    monkeypatch.setattr(wd.settings, "BEAT_WATCHDOG_ENABLED", False)
    started = []
    monkeypatch.setattr(wd.threading.Thread, "start", lambda self: started.append(self))
    assert wd.start_beat_watchdog(_consumer({"maintenance"}, _Beat())) is None
    assert started == []


def test_fm7_start_on_render_worker_starts_no_thread(monkeypatch):
    monkeypatch.setattr(wd.settings, "BEAT_WATCHDOG_ENABLED", True)
    started = []
    monkeypatch.setattr(wd.threading.Thread, "start", lambda self: started.append(self))
    assert wd.start_beat_watchdog(_consumer({"celery", "plan-jobs"}, None)) is None
    assert started == []


def test_start_on_light_worker_starts_one_daemon_thread(monkeypatch):
    monkeypatch.setattr(wd.settings, "BEAT_WATCHDOG_ENABLED", True)
    started = []
    monkeypatch.setattr(wd.threading.Thread, "start", lambda self: started.append(self))
    watchdog = wd.start_beat_watchdog(_consumer({"maintenance", "agent-control"}, _Beat()))
    assert watchdog is not None
    assert len(started) == 1
    assert started[0].daemon is True


# ── The runner: trips once, non-zero, with evidence ─────────────────────────


class _Harness:
    def __init__(self, *, beat, readable=True, last_publish_at=None, last_success_at=None, now=T0):
        self.now = now
        self.kills = []
        self.backstops = []
        self.lines = []
        self.consumer = _consumer({"maintenance"}, beat)
        self.stamps = (readable, last_publish_at, last_success_at)
        self.watchdog = wd.BeatWatchdog(
            beat_process=beat,
            controller=self.consumer.controller,
            soft_shutdown_timeout_s=240.0,
            read_stamps=lambda: self.stamps,
            clock=lambda: self.now,
            kill=lambda pid, sig: self.kills.append((pid, sig)),
            arm_backstop=lambda seconds, code: self.backstops.append((seconds, code)),
            collect_evidence=lambda: {"children": [], "mem_available_kb": 1},
            emit=self.lines.append,
        )


def test_fm10_trip_sets_nonzero_exitcode_before_signalling_self():
    h = _Harness(beat=_Beat(alive=False))
    h.now = T0 + GRACE
    verdict = h.watchdog.check_once()

    assert verdict.action == "exit"
    assert h.consumer.controller.exitcode == wd.EXIT_CODE
    assert wd.EXIT_CODE != 0
    assert h.kills == [(wd.os.getpid(), signal.SIGQUIT)]
    # Hard backstop past the soft-shutdown window in case the clean path hangs.
    assert h.backstops == [(pytest.approx(240.0 + wd.BACKSTOP_MARGIN_S), wd.EXIT_CODE)]


def test_trip_logs_one_evidence_line_with_both_ages():
    h = _Harness(
        beat=_Beat(alive=True), last_publish_at=T0 - 10_000.0, last_success_at=T0 - 9_000.0
    )
    h.now = T0 + 600.0
    h.watchdog.check_once()

    tripped = [line for line in h.lines if "beat_watchdog_tripped" in line]
    assert len(tripped) == 1
    record = json.loads(tripped[0].split(" ", 1)[1])
    assert record["reason"] == "beat_publish_stale"
    assert record["publish_age_s"] == pytest.approx(10_600.0)
    assert record["success_age_s"] == pytest.approx(9_600.0)
    assert record["exit_code"] == wd.EXIT_CODE
    assert "children" in record


def test_trip_happens_once_even_if_checked_again():
    h = _Harness(beat=_Beat(alive=False))
    h.now = T0 + GRACE
    h.watchdog.check_once()
    h.now += 30
    h.watchdog.check_once()
    assert len(h.kills) == 1
    assert len(h.backstops) == 1


def test_healthy_beat_never_signals():
    beat = _Beat(alive=True)
    h = _Harness(beat=beat)
    for step in range(0, 7200, 30):
        h.now = T0 + step
        h.stamps = (True, h.now - 20, h.now - 40)
        h.watchdog.check_once()
    assert h.kills == []
    assert h.consumer.controller.exitcode is None


def test_fm14_unreadable_redis_logs_but_never_signals():
    h = _Harness(beat=_Beat(alive=True), readable=False)
    for step in range(0, 7200, 30):
        h.now = T0 + step
        h.watchdog.check_once()
    assert h.kills == []
    # Logged on the change into "cannot tell", not every 30 s.
    assert sum("beat_watchdog_unknown" in line for line in h.lines) == 1


def test_is_alive_raising_does_not_crash_the_check():
    class _Broken(_Beat):
        def is_alive(self):
            raise AssertionError("can only test a child process")

    h = _Harness(beat=_Broken(), last_publish_at=T0)
    h.now = T0 + 60
    assert h.watchdog.check_once().action == "ok"


# ── FM15: a worker that is already shutting down is left alone ──────────────
# A deploy stop (SIGQUIT) stops the Beat child early, while the soft shutdown
# still waits up to 240 s for running tasks. A trip then would send a second
# SIGQUIT, which turns the soft shutdown into a cold one and cuts those tasks.


def test_fm15_dead_beat_during_shutdown_never_signals():
    h = _Harness(beat=_Beat(alive=False))
    h.watchdog.stop()
    for step in range(int(GRACE), 3600, 30):
        h.now = T0 + step
        h.watchdog.check_once()
    assert h.kills == []
    assert h.backstops == []
    assert h.consumer.controller.exitcode is None


def test_fm15_stop_ends_the_run_loop():
    h = _Harness(beat=_Beat(alive=True))
    sleeps = []
    h.watchdog._sleep = lambda s: (sleeps.append(s), h.watchdog.stop())
    h.watchdog.run()  # returns instead of looping forever
    assert len(sleeps) == 1
    assert h.kills == []


def test_fm15_shutdown_hook_stops_the_started_watchdog(monkeypatch):
    monkeypatch.setattr(wd.settings, "BEAT_WATCHDOG_ENABLED", True)
    monkeypatch.setattr(wd.threading.Thread, "start", lambda self: None)
    watchdog = wd.start_beat_watchdog(_consumer({"maintenance"}, _Beat()))
    wd.stop_beat_watchdog()
    assert watchdog.stopped is True
    wd.stop_beat_watchdog()  # no watchdog, or called twice: a no-op
