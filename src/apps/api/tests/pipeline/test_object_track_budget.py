"""KRI-1739: the object tracker's time budget follows progress, not a wall-clock estimate.

The KRI-827 tracker runs in a killable subprocess. Its old budget was 8 s + 0.2 s per
anchor of wall time, so a busy machine (a loaded 4-vCPU CI runner, a throttled shared-CPU
Fly worker) stopped a tracker that was still working: 53 of 61 anchors at 20.2 s, the
track "unverified", the creator's "keep text off the plate" dropped.

Failure modes (written before the code):

B1  A slow but steady tracker (every anchor arrives, just late) is stopped by a total
    estimate and its track reads "unverified" (the CI incident).
B2  A hung tracker (stuck decoder, never says anything again) is never stopped and the
    render task waits until Celery's own time limit.
B3  A tracker that keeps talking forever runs unbounded: progress must not lift the
    overall ceiling.
B4  A long decode before the first anchor (a mark late in the take, or a kept span far
    from the mark) is read as a hang although the worker is working.
B5  A stopped tracker reports "tracked" (F17: a timeout is never clear).
B6  The anchors found before the stop are thrown away (the plate's last known place is
    what still protects it).
B7  A heartbeat line is parsed as an anchor (KeyError) or counted as tracked.
B8  The worker's stderr fills its pipe (OpenCV/FFmpeg warnings on a damaged file), the
    worker blocks on the write and looks hung.
B9  An explicit ``timeout_s`` (the harness's tracker_timeout scenario) no longer stops it.
B10 The stopped worker is left running and keeps eating the CPU the render needs.
B11 A worker that crashes is not reported (worker_error lost with the new reader).
B12 Celery's soft time limit (an exception raised in the parent while it waits) leaves the
    worker running, where ``subprocess.run`` used to kill it. (Found in review.)
B13 The worker's start (interpreter + OpenCV load + open + seek, one long step before its
    first line) is held to the between-lines quiet window, so a cold or starved machine
    stops it before it has said anything. (Found by the throttled runs: at 10% CPU on an
    already overloaded Mac, one run went 20 s quiet before its first anchor.)
B14 The worker closes stdout and stays alive: the reader sees EOF, the parent then waits
    for the exit with no bound and the deadline no longer holds; the child must still be
    killed and reaped. (Tadic's review of #2702.)

The fakes below stand in for the subprocess only (its timing is what is under test); the
real worker's heartbeat (B4) is checked against the real worker on real decoded video.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.pipeline import object_track
from app.pipeline.object_track import track_object
from app.pipeline.render_geometry import NormalizedBox

_BOX = NormalizedBox(0.3, 0.5, 0.7, 0.8)

# The fake worker: argv = [-c, behaviour, clip, spec]. Says it started, then optionally
# floods stderr, sends heartbeats only, emits anchors at a steady gap, hangs or crashes.
_FAKE_WORKER = r"""
import json, os, sys, time
plan = json.loads(sys.argv[1]); spec = json.loads(sys.argv[3])
def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n"); sys.stdout.flush()
if plan.get("pid_file"):
    with open(plan["pid_file"], "w") as handle:
        handle.write(str(os.getpid()))
if plan.get("silent_s"):
    time.sleep(plan["silent_s"])
emit({"progress": 0})
if plan.get("stderr_bytes"):
    sys.stderr.write("w" * plan["stderr_bytes"]); sys.stderr.flush()
for _ in range(plan.get("heartbeats", 0)):
    time.sleep(plan["gap_s"]); emit({"progress": 1})
for index, at_s in enumerate(spec["anchors_s"]):
    if index == plan.get("hang_at"):
        time.sleep(3600)
    if index == plan.get("close_stdout_at"):
        sys.stdout.flush(); os.close(1); time.sleep(3600)
    if index == plan.get("crash_at"):
        sys.stderr.write("decoder exploded"); sys.stderr.flush(); sys.exit(3)
    time.sleep(plan.get("gap_s", 0.0))
    emit({"at_s": at_s, "box": spec["box"], "status": "tracked", "score": 0.9})
while plan.get("talk_forever"):
    time.sleep(0.05); emit({"progress": 1})
emit({"done": True})
"""


def _fake(monkeypatch: pytest.MonkeyPatch, **behaviour: object) -> None:
    def command(clip_path: str, spec: dict) -> list[str]:
        return [sys.executable, "-c", _FAKE_WORKER, json.dumps(behaviour), clip_path,
                json.dumps(spec)]  # fmt: skip

    monkeypatch.setattr(object_track, "_worker_command", command)


def _track(seconds: float, **kwargs: object):
    return track_object(
        "unused.mp4",
        label="plate",
        media_id="clip-1",
        generation="g1",
        seed_t_s=0.0,
        seed_box=_BOX,
        start_s=0.0,
        end_s=seconds,
        **kwargs,
    )


def test_a_slow_but_steady_tracker_is_never_stopped_for_being_slow(monkeypatch):
    """B1: the whole run takes longer than the quiet-window, every gap is short."""
    monkeypatch.setattr(object_track, "_STALL_S", 3.0)
    _fake(monkeypatch, gap_s=0.1)
    track = _track(3.9)  # 40 anchors, ~4 s in all
    assert track.receipt["elapsed_ms"] > 3000
    assert track.status == "tracked", track.receipt
    assert track.receipt["tracked"] == 40 and track.receipt["missing"] == 0
    assert "timed_out" not in track.receipt


def test_a_hung_tracker_is_stopped_after_the_quiet_window_and_keeps_its_anchors(
    monkeypatch, tmp_path: Path
):
    """B2 + B5 + B6 + B10."""
    monkeypatch.setattr(object_track, "_STALL_S", 0.8)
    pid_file = tmp_path / "pid"
    _fake(monkeypatch, hang_at=5, pid_file=str(pid_file))
    track = _track(3.0)
    assert track.status == "unverified"
    assert track.receipt["timed_out"] is True and track.receipt["stalled"] is True
    assert track.receipt["tracked"] == 5 and track.receipt["missing"] == 26
    assert "worker_error" not in track.receipt, "our own stop is not a worker error"
    assert track.receipt["elapsed_ms"] < 0.8 * 1000 + 10_000
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_tracker_that_never_says_anything_fails_after_the_start_window(monkeypatch):
    """B2 before the first line: nothing seen at all is ``failed``, never clear."""
    monkeypatch.setattr(object_track, "_STALL_S", 0.3)
    monkeypatch.setattr(object_track, "_START_S", 1.0)
    _fake(monkeypatch, silent_s=3600)
    started = time.monotonic()
    track = _track(1.0)
    assert 1.0 <= time.monotonic() - started < 1.0 + 10.0
    assert track.status == "failed"
    assert track.receipt["timed_out"] is True and track.receipt["stalled"] is True
    assert track.receipt["tracked"] == 0
    assert track.box_at(0.5) == (_BOX.padded(object_track._LOST_PAD), False)


def test_a_slow_start_gets_the_start_window_not_the_quiet_window(monkeypatch):
    """B13: silent longer than the between-lines window, but within the start window."""
    monkeypatch.setattr(object_track, "_STALL_S", 0.5)
    monkeypatch.setattr(object_track, "_START_S", 8.0)
    _fake(monkeypatch, silent_s=2.0)
    track = _track(1.0)
    assert track.status == "tracked", track.receipt
    assert "timed_out" not in track.receipt


def test_heartbeats_keep_a_working_tracker_alive_and_are_not_anchors(monkeypatch):
    """B4 + B7: a long decode before the first anchor, heartbeats only, then anchors."""
    monkeypatch.setattr(object_track, "_STALL_S", 3.0)
    _fake(monkeypatch, heartbeats=20, gap_s=0.2)  # ~4 s of heartbeats, then 11 anchors
    track = _track(1.0)
    assert track.status == "tracked", track.receipt
    assert track.receipt["anchors"] == 11 and track.receipt["tracked"] == 11
    assert len(track.anchors) == 11


def test_the_ceiling_still_stops_a_tracker_that_never_stops_talking(monkeypatch):
    """B3: heartbeats do not lift the overall ceiling."""
    monkeypatch.setattr(object_track, "_STALL_S", 3.0)
    monkeypatch.setattr(object_track, "_MAX_TIMEOUT_S", 1.5)
    _fake(monkeypatch, talk_forever=True)
    started = time.monotonic()
    track = _track(1.0)
    assert time.monotonic() - started < 1.5 + 10.0
    assert track.receipt["timed_out"] is True and track.receipt["stalled"] is False
    assert track.status == "unverified", "every anchor came, but the run was stopped"


def test_an_explicit_timeout_is_a_hard_cap(monkeypatch):
    """B9: the harness's tracker_timeout scenario passes ``timeout_s``."""
    monkeypatch.setattr(object_track, "_STALL_S", 30.0)
    _fake(monkeypatch, gap_s=0.2)
    track = _track(3.0, timeout_s=0.6)
    assert track.receipt["timed_out"] is True
    assert track.status in ("unverified", "failed")
    assert track.receipt["missing"] > 0


def test_a_stderr_flood_does_not_stall_the_tracker(monkeypatch):
    """B8: far more than a pipe buffer (64 KiB) on stderr before the anchors."""
    monkeypatch.setattr(object_track, "_STALL_S", 3.0)
    _fake(monkeypatch, stderr_bytes=2_000_000)
    track = _track(1.0)
    assert track.status == "tracked", track.receipt
    assert "worker_error" not in track.receipt


def test_a_crashed_worker_is_reported_with_its_stderr(monkeypatch):
    """B11."""
    _fake(monkeypatch, crash_at=4)
    track = _track(1.0)
    assert track.status == "unverified"
    assert "decoder exploded" in track.receipt["worker_error"]
    assert "timed_out" not in track.receipt
    assert track.receipt["tracked"] == 4


def test_an_interrupted_parent_still_stops_the_worker(monkeypatch, tmp_path: Path):
    """B12: Celery raises SoftTimeLimitExceeded from its SIGUSR1 handler in the task's
    process; here the same signal raises while the parent waits on a hung worker."""
    monkeypatch.setattr(object_track, "_STALL_S", 60.0)
    pid_file = tmp_path / "pid"
    _fake(monkeypatch, hang_at=2, pid_file=str(pid_file))

    class SoftLimit(Exception):
        pass

    def raise_soft_limit(_signum, _frame):
        raise SoftLimit

    def interrupt_once_started() -> None:
        deadline = time.monotonic() + 60
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        os.kill(os.getpid(), signal.SIGUSR1)

    previous = signal.signal(signal.SIGUSR1, raise_soft_limit)
    interrupter = threading.Thread(target=interrupt_once_started, daemon=True)
    try:
        interrupter.start()
        with pytest.raises(SoftLimit):
            _track(3.0)
    finally:
        interrupter.join(timeout=60)
        signal.signal(signal.SIGUSR1, previous)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


@pytest.mark.parametrize(
    ("bound", "stall_s", "max_s", "stalled"),
    [("deadline", 30.0, 2.0, False), ("quiet window", 1.0, 30.0, True)],
)
def test_a_worker_that_closes_stdout_and_hangs_is_held_to_its_bound(
    monkeypatch, tmp_path: Path, bound: str, stall_s: float, max_s: float, stalled: bool
):
    """B14: after EOF the wait for the exit is bounded too, and the child is reaped."""
    monkeypatch.setattr(object_track, "_START_S", 30.0)
    monkeypatch.setattr(object_track, "_STALL_S", stall_s)
    monkeypatch.setattr(object_track, "_MAX_TIMEOUT_S", max_s)
    pid_file = tmp_path / "pid"
    _fake(monkeypatch, close_stdout_at=3, pid_file=str(pid_file))
    limit_s = min(stall_s, max_s)
    result: dict = {}
    # Run in a thread so a parent that waits past its bound fails this test instead of
    # hanging it (and the fake is killed here rather than leaked).
    parent = threading.Thread(target=lambda: result.update(track=_track(1.0)), daemon=True)
    started = time.monotonic()
    parent.start()
    parent.join(timeout=limit_s + 8.0)
    pid = int(pid_file.read_text())
    if parent.is_alive():
        os.kill(pid, signal.SIGKILL)
        parent.join(timeout=10)
        pytest.fail(f"the parent waited past its {bound} on a worker that closed stdout")
    assert time.monotonic() - started < limit_s + 8.0
    track = result["track"]
    assert track.receipt["timed_out"] is True and track.receipt["stalled"] is stalled
    assert track.status == "unverified" and track.receipt["tracked"] == 3
    assert "worker_error" not in track.receipt, "our own stop is not a worker error"
    with pytest.raises(ProcessLookupError):  # reaped: not even a zombie is left
        os.kill(pid, 0)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_real_worker_shows_life_while_it_decodes_up_to_a_late_mark(tmp_path: Path):
    """B4 on the real worker: with the creator's mark near the end of the take, the anchors
    before it are emitted only after the decode reaches it, so the worker must send
    heartbeats on the way; and a mark far before the kept span likewise."""
    from app.cli.verify_protected_text import Scenario, _plate_box, _write_clip

    scenario = Scenario("late_mark", plate=lambda t: (0.5, 0.6))
    clip = str(tmp_path / "late_mark.mp4")
    _write_clip(scenario, clip)
    box = [round(v, 4) for v in _plate_box(scenario, 5.5)]
    # (spec, beats owed before the first anchor: one per second of footage decoded first)
    cases = {
        # 165 frames decoded up to the mark, then the two early anchors tracked backwards.
        "late_mark": ({"seed_t_s": 5.5, "box": box, "anchors_s": [0.0, 0.1]}, 4),
        # 90 frames tracked forward from the mark before the span's first anchor.
        "span_after_mark": ({"seed_t_s": 0.0, "box": box, "anchors_s": [3.0, 3.1]}, 2),
    }
    for name, (spec, owed) in cases.items():
        result = subprocess.run(  # noqa: S603
            object_track._worker_command(clip, spec),
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        payloads = [json.loads(line) for line in result.stdout.splitlines()]
        first_anchor = next(i for i, p in enumerate(payloads) if "at_s" in p)
        beats = [p for p in payloads[:first_anchor] if "progress" in p]
        assert len(beats) >= owed, (name, payloads[:first_anchor])
        assert payloads[-1].get("done") is True, name
        assert sum(1 for p in payloads if "at_s" in p) == 2, name
