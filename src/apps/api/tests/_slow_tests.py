"""KRI-1664: the tests in `slow_tests.json` keep a 60 s limit; every other test gets the run's.

pyproject.toml sets 30 s for a test. A hosted CI runner is several times slower than a laptop
and its CPUs differ by up to 2.8 times, so the tests whose slowest CI run was over 12 s are
listed and keep 60 s. The list only shrinks (`tests/test_slow_test_limits.py`); the CI runner
fails a shard whose listed test did not run with this limit (`scripts/ci/api-tests.py`).

Loaded as a plugin by `tests/conftest.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

LIST = Path(__file__).with_name("slow_tests.json")


def load(path: Path = LIST) -> tuple[float, dict[str, float]]:
    """``(limit in seconds, {test id: slowest seconds measured})``."""
    doc = json.loads(path.read_text())
    limit, tests = float(doc["limit_seconds"]), doc["tests"]
    if not isinstance(tests, dict) or limit <= 0:
        raise ValueError(f"{path.name}: `tests` must map test ids to seconds, with a limit")
    return limit, {str(nodeid): float(seconds) for nodeid, seconds in tests.items()}


def apply(items: list[Any], limit: float, listed: dict[str, float]) -> list[str]:
    """Give each listed test the limit; return why any listed test cannot take it."""
    problems = []
    for item in items:
        if item.nodeid not in listed:
            continue
        if item.get_closest_marker("timeout") is not None:
            problems.append(
                f"{item.nodeid} is in {LIST.name} and also has its own "
                "@pytest.mark.timeout; keep one"
            )
            continue
        item.add_marker(pytest.mark.timeout(limit))
    return problems


def pytest_collection_modifyitems(config, items) -> None:  # noqa: ANN001, ARG001
    limit, listed = load()
    problems = apply(items, limit, listed)
    if problems:
        raise pytest.UsageError("\n".join(problems))
