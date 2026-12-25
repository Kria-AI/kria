"""The runtime lock-order recorder sees what the static guard cannot (KRI-1865 T5).

Red control: the taste reset with its creator lock taken out is the pre-KRI-1865 route. Its
onboarding-status write at commit locks her row after the plan rows (R1), from an async route
whose SQL runs in a greenlet (R6). The recorder must name it, and stay quiet on the real route.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from tests import _lock_order_recorder as recorder
from tests.routes import test_creator_lock_order_postgres as pairs

clip, no_real_network, own_database, world, her = (
    pairs.clip,
    pairs.no_real_network,
    pairs.own_database,
    pairs.world,
    pairs.her,
)


def _blamed() -> set[str]:
    blamed = {found[0] for found in recorder._found}
    recorder._found.clear()
    return blamed


def test_the_recorder_names_a_route_that_writes_the_creator_after_her_posts(
    world, her, monkeypatch
):
    from app.routes import personas

    monkeypatch.setattr(personas, "lock_creator", AsyncMock(return_value=True))
    pairs._onboarding(world, "plan_ready")
    recorder._found.clear()
    assert her("POST", "/personas/reset").status_code == 200
    assert _blamed() == {"routes/personas.py::reset_persona"}


def test_the_recorder_is_quiet_when_the_creator_comes_first(world, her):
    pairs._onboarding(world, "plan_ready")
    recorder._found.clear()
    assert her("POST", "/personas/reset").status_code == 200
    assert _blamed() == set()
