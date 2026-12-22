"""Prefork child-recycle invariant (2026-07-21 OOM incident, job e8173a25).

A burst of analyze_pool_asset tasks left CLIP/torch/Whisper residency in the
single long-lived prefork child; the next render's ffmpeg peak stacked on top
and the kernel OOM-killed the worker mid-reframe (silent death → 30-min
acks_late redelivery gap). `worker_max_memory_per_child` recycles the child
BETWEEN tasks once its RSS exceeds the threshold, so residency never carries
into a render's peak-memory window.

Two pins:
  1. The Celery conf actually carries the settings value (a typo'd conf key
     silently disables recycling — Celery ignores unknown keys).
  2. The threshold stays strictly below the worker VM's memory (fly.toml);
     a threshold above the machine is dead config that can never fire.
"""

import os
import re

from app.config import settings
from app.worker import celery_app


def _worker_vm_memory_mb() -> int:
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), *[os.pardir] * 5))
    with open(os.path.join(repo_root, "fly.toml"), encoding="utf-8") as f:
        fly = f.read()
    # The worker [[vm]] block is the one that declares BOTH processes=["worker"]
    # and a memory_mb. ("[[vm]]" also appears in prose comments and the
    # [[services]] worker block repeats the processes line — require both
    # markers so neither false-positives.)
    for block in fly.split("[[vm]]")[1:]:
        if re.search(r'processes\s*=\s*\[\s*"worker"\s*\]', block):
            m = re.search(r"memory_mb\s*=\s*(\d+)", block)
            if m:
                return int(m.group(1))
    raise AssertionError("no worker [[vm]] block with memory_mb found in fly.toml")


def test_conf_carries_settings_value() -> None:
    assert settings.worker_max_memory_per_child_kb > 0, (
        "worker_max_memory_per_child_kb default must stay enabled — it is the "
        "residency backstop for the 2026-07-21 OOM class. Disable per-env via "
        "WORKER_MAX_MEMORY_PER_CHILD_KB=0, not by changing the default."
    )
    assert celery_app.conf.worker_max_memory_per_child == settings.worker_max_memory_per_child_kb


def test_threshold_below_worker_vm_memory() -> None:
    vm_kb = _worker_vm_memory_mb() * 1024
    threshold_kb = settings.worker_max_memory_per_child_kb
    assert threshold_kb < vm_kb, (
        f"worker_max_memory_per_child_kb ({threshold_kb}KB) >= worker VM memory "
        f"({vm_kb}KB) — the recycle can never fire before the kernel OOM-killer "
        "does. Keep the threshold under the machine size with ffmpeg headroom."
    )


# ── FM13 (KRI-1650 T6): `light` gets a recycle sized for its own machine ─────
# The 3 GB threshold above is sized for the 4 GB render worker. On the 2 GB
# `light` machine (Beat + two pool children) it can never fire before the
# kernel OOM killer does, so a leaking light child is never replaced.


def _fly() -> str:
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), *[os.pardir] * 5))
    with open(os.path.join(repo_root, "fly.toml"), encoding="utf-8") as f:
        return f.read()


def _light_vm_memory_mb() -> int:
    for block in _fly().split("[[vm]]")[1:]:
        if re.search(r'processes\s*=\s*\[\s*"light"\s*\]', block):
            m = re.search(r"memory_mb\s*=\s*(\d+)", block)
            if m:
                return int(m.group(1))
    raise AssertionError("no light [[vm]] block with memory_mb found in fly.toml")


def _light_concurrency() -> int:
    m = re.search(r'^\s*light\s*=\s*"celery[^"]*--concurrency=(\d+)', _fly(), re.M)
    assert m, "light process command with --concurrency not found in fly.toml"
    return int(m.group(1))


def _init(queues: str):
    import types

    from app import worker

    conf = types.SimpleNamespace(
        worker_max_memory_per_child=settings.worker_max_memory_per_child_kb
    )
    worker._size_memory_recycle_for_queues(sender="w@h", conf=conf, options={"queues": queues})
    return conf.worker_max_memory_per_child


def test_light_threshold_fits_every_light_child_on_its_machine() -> None:
    light_kb = settings.light_worker_max_memory_per_child_kb
    assert light_kb > 0
    # Every pool child at the threshold, plus ~300 MB for the parent and Beat.
    assert _light_concurrency() * light_kb + 300 * 1024 < _light_vm_memory_mb() * 1024


def test_light_worker_gets_the_light_threshold() -> None:
    assert _init("maintenance,agent-control") == settings.light_worker_max_memory_per_child_kb


def test_render_worker_keeps_its_threshold() -> None:
    assert _init("celery,plan-jobs,autoplace-jobs") == settings.worker_max_memory_per_child_kb


def test_light_threshold_zero_keeps_the_default(monkeypatch) -> None:
    monkeypatch.setattr(settings, "light_worker_max_memory_per_child_kb", 0)
    assert _init("maintenance,agent-control") == settings.worker_max_memory_per_child_kb
