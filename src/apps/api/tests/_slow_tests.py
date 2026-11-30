"""KRI-1664: the tests in `slow_tests.json` keep a 60 s limit; every other test gets the run's.

pyproject.toml sets 30 s for a test. A hosted CI runner is several times slower than a laptop
and its CPUs differ by up to 2.8 times, so the tests whose slowest CI run was over 12 s are
listed and keep 60 s. A file whose shared fixture's one-off cost lands on whichever test a worker
runs first is listed whole. The list only shrinks (`tests/test_slow_test_limits.py`); the CI runner
fails a shard whose listed test did not run with this limit (`scripts/ci/api-tests.py`).

Loaded as a plugin by `tests/conftest.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

LIST = Path(__file__).with_name("slow_tests.json")


def load(path: Path = LIST) -> tuple[float, dict[str, float], dict[str, float]]:
    """``(limit in seconds, {file: slowest setup}, {test id: slowest seconds})``."""
    doc = json.loads(path.read_text())
    limit, files, tests = float(doc["limit_seconds"]), doc["files"], doc["tests"]
    if not isinstance(tests, dict) or not isinstance(files, dict) or limit <= 0:
        raise ValueError(f"{path.name}: `files` and `tests` must map names to seconds")
    return (
        limit,
        {str(name): float(seconds) for name, seconds in files.items()},
        {str(nodeid): float(seconds) for nodeid, seconds in tests.items()},
    )


def _own_limit(item: Any) -> float | None:
    marker = item.get_closest_marker("timeout")
    if marker is None:
        return None
    return float(marker.args[0] if marker.args else marker.kwargs["timeout"])


def apply(
    items: list[Any], limit: float, files: dict[str, float], listed: dict[str, float]
) -> list[str]:
    """Give each listed test, and each test of a listed file, the limit.

    Returns why any of them cannot take it. A listed test must not have a limit of its own;
    a test in a listed file may keep a longer one.
    """
    problems = []
    for item in items:
        own = _own_limit(item)
        if item.nodeid in listed:
            if own is not None:
                problems.append(
                    f"{item.nodeid} is in {LIST.name} and also has its own "
                    "@pytest.mark.timeout; keep one"
                )
                continue
        elif item.nodeid.split("::", 1)[0] in files:
            if own is not None:
                if own < limit:
                    problems.append(
                        f"{item.nodeid} has a {own:g} s limit of its own, in a file "
                        f"{LIST.name} gives {limit:g} s; keep one"
                    )
                continue
        else:
            continue
        item.add_marker(pytest.mark.timeout(limit))
    return problems


def pytest_collection_modifyitems(config, items) -> None:  # noqa: ANN001, ARG001
    limit, files, listed = load()
    problems = apply(items, limit, files, listed)
    if problems:
        raise pytest.UsageError("\n".join(problems))
