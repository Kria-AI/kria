"""KRI-1664: every test gets pyproject.toml's 30 s; the tests in `slow_tests.json` keep 60 s.

Ways this could go wrong, written before `tests/_slow_tests.py`:

1. a listed test is renamed or removed and its line stays (the renamed test then runs at 30 s
   unannounced). Caught where the whole file is known to have run: the CI runner fails a shard
   whose listed test left no record (`scripts/ci/test_api_tests.py`), and here every listed
   file must exist;
2. the list grows whenever someone meets a timeout: `CEILING` below only goes down;
3. a listed test also carries its own `@pytest.mark.timeout`: collection stops and says so;
4. the list is read but the limit is not applied: the plugin's marker is checked here on a
   real listed test, and the CI runner checks every listed test's recorded limit;
5. a file's shared fixture costs 20 s once, and the test that pays it changes from run to run
   (whichever a worker runs first), so listing the tests seen slow misses the next payer:
   such a file is listed whole, every test in it gets the limit, a test in it with a longer
   limit of its own keeps that, and a per-test line inside a listed file is refused.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import _slow_tests

API_ROOT = Path(__file__).resolve().parents[1]
# The number of lines (tests plus whole files) on the day the list was made. Lower it when you
# delete a line. Raising it means a test may now take a minute: that needs its measured time in
# the PR.
CEILING = 61


class _Item:
    def __init__(self, nodeid: str, own: float | None = None):
        self.nodeid = nodeid
        self._marks = [pytest.mark.timeout(own).mark] if own is not None else []

    def get_closest_marker(self, name: str):
        return next((m for m in self._marks if m.name == name), None)

    def add_marker(self, marker) -> None:
        self._marks.append(marker.mark)

    def limit(self) -> float | None:
        marker = self.get_closest_marker("timeout")
        return marker.args[0] if marker else None


def test_the_list_is_well_formed_and_no_longer_than_the_day_it_was_made():
    doc = json.loads(_slow_tests.LIST.read_text())
    limit, files, listed = _slow_tests.load()
    assert limit == doc["limit_seconds"] == 60
    assert list(listed) == sorted(listed), "keep the list sorted, so a diff shows one line"
    assert list(files) == sorted(files)
    assert len(listed) + len(files) <= CEILING, "the list only shrinks; see CEILING"
    for nodeid, seconds in listed.items():
        assert nodeid.startswith("tests/") and "::" in nodeid, nodeid
        assert 0 < seconds < limit * 2, (nodeid, seconds)
        assert nodeid.split("::")[0] not in files, f"{nodeid}: its whole file is listed already"
    for path, seconds in files.items():
        assert path.startswith("tests/") and path.endswith(".py") and "::" not in path, path
        assert 0 < seconds < limit * 2, (path, seconds)


def test_every_listed_file_exists():
    _limit, files, listed = _slow_tests.load()
    named = {n.split("::")[0] for n in listed} | set(files)
    missing = sorted(path for path in named if not (API_ROOT / path).is_file())
    assert missing == [], "delete the lines of files that are gone"


def test_a_listed_test_gets_the_limit_and_an_unlisted_one_is_left_alone():
    listed = {"tests/a.py::test_slow": 20.0}
    slow, quick = _Item("tests/a.py::test_slow"), _Item("tests/a.py::test_quick")
    assert _slow_tests.apply([slow, quick], 60.0, {}, listed) == []
    assert slow.limit() == 60.0
    assert quick.limit() is None  # the run's own setting applies: 30 s


def test_a_listed_test_with_its_own_limit_is_a_problem_and_keeps_its_own():
    listed = {"tests/a.py::test_slow": 20.0}
    item = _Item("tests/a.py::test_slow", own=300)
    problems = _slow_tests.apply([item], 60.0, {}, listed)
    assert len(problems) == 1 and "tests/a.py::test_slow" in problems[0]
    assert "its own" in problems[0]
    assert item.limit() == 300


def test_every_test_of_a_listed_file_gets_the_limit_whichever_one_pays_the_shared_cost():
    files = {"tests/a.py": 20.0}
    first, second = _Item("tests/a.py::test_one"), _Item("tests/a.py::test_two[x]")
    other = _Item("tests/b.py::test_one")
    assert _slow_tests.apply([first, second, other], 60.0, files, {}) == []
    assert (first.limit(), second.limit(), other.limit()) == (60.0, 60.0, None)


def test_in_a_listed_file_a_longer_own_limit_is_kept_and_a_shorter_one_is_a_problem():
    files = {"tests/a.py": 20.0}
    longer = _Item("tests/a.py::test_long", own=300)
    shorter = _Item("tests/a.py::test_short", own=10)
    problems = _slow_tests.apply([longer, shorter], 60.0, files, {})
    assert longer.limit() == 300
    assert len(problems) == 1 and "tests/a.py::test_short" in problems[0]
    assert shorter.limit() == 10


def test_this_run_applied_the_limit_to_the_real_listed_tests(request):
    """The plugin is loaded by `tests/conftest.py`; every listed test collected in this session
    must carry the list's limit, and every test of a listed file that limit or a longer one.
    This file's own tests are not listed, so they carry none."""
    limit, files, listed = _slow_tests.load()
    assert request.node.get_closest_marker("timeout") is None
    for item in request.session.items:
        if item.nodeid in listed:
            assert item.get_closest_marker("timeout").args[0] == limit, item.nodeid
        elif item.nodeid.split("::")[0] in files:
            assert item.get_closest_marker("timeout").args[0] >= limit, item.nodeid
