"""The two Postgres suites that skipped silently when the database was missing.

``tests/signals/test_near_dup_store_postgres.py`` and
``tests/evals/test_suggestion_freshness_postgres.py`` skipped their whole module when
``*_test`` Postgres was unreachable, on CI too: a broken CI database then reads as a green
check that ran none of them. The other suggestion suites use the CI-aware guard
(``tests/services/test_suggestion_serve_wiring_postgres.py``,
``tests/e2e_suggestions/conftest.py``): a laptop run skips, a run with ``CI`` set fails
collection. These rows replay exactly that, in a child pytest pointed at a database that
cannot exist, once with ``CI`` set and once without.

Failure catalogue, written before any code
  C1  CI set, database unreachable: the child must FAIL (non-zero exit), not skip.
  C2  CI unset, database unreachable: the child must SKIP cleanly, with a reason that names
      the problem (pytest exits 5, "nothing collected", when a whole module skips), so a
      laptop without Postgres still runs everything else.
  C3  the refusal to touch a non-``_test`` database stays a skip locally and a failure on CI.
  C4  the guard must not need the database it is guarding to even be importable: the child
      is started with a port nothing listens on.
  C5  CI set but ``NOVA_REQUIRE_POSTGRES_TESTS`` unset: SKIP. The "Structural evals" job runs
      ``pytest tests/evals/`` with ``CI=true`` and has no Postgres service; a hard failure keyed
      on ``CI`` alone broke every prompt/agent PR there. Only the api shards, which provide a
      migrated ``nova_test``, set the opt-in.
  C6  One failing module cannot hide a missing, skipped or unexpectedly successful peer.
      Require one collection record per module with its own reason.
"""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

API = Path(__file__).resolve().parents[2]
SUITES = [
    "tests/signals/test_near_dup_store_postgres.py",
    "tests/evals/test_suggestion_freshness_postgres.py",
    "tests/services/test_suggestion_serve_wiring_postgres.py",
    "tests/tasks/test_kria_pinned_suggestion.py",
    "tests/tasks/test_kria_pinned_kinds.py",
]
# Nothing listens on port 1; the name ends in _test so the "refuse a dev database" branch is not
# the one under test.
NOTHING_RAN = {0, 5}  # a module-level skip collects no test, which pytest reports as 5
UNREACHABLE = "postgresql://nobody@127.0.0.1:1/nova_unreachable_test"
NOT_A_TEST_DB = "postgresql://nobody@127.0.0.1:1/nova_dev"


@cache
def _collect(database_url: str, ci: bool, require: bool) -> dict[str, str]:
    """Collect the five modules together once per isolated environment."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"CI", "DATABASE_URL", "NOVA_REQUIRE_POSTGRES_TESTS"}
    }
    env["DATABASE_URL"] = database_url
    if ci:
        env["CI"] = "1"
    if require:
        env["NOVA_REQUIRE_POSTGRES_TESTS"] = "1"
    with TemporaryDirectory() as tmp:
        report = Path(tmp) / "collection.xml"
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *SUITES,
                "-q",
                "-rs",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ],
            cwd=API,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        output = (done.stdout + done.stderr)[-2000:]
        assert report.is_file(), output
        cases = ET.parse(report).findall(".//testcase")
    expected = {Path(s).with_suffix("").as_posix().replace("/", "."): s for s in SUITES}
    assert sorted(case.attrib["name"] for case in cases) == sorted(expected), output
    if require:
        assert done.returncode != 0, output
    else:
        assert done.returncode in NOTHING_RAN, output
    reasons = {}
    for case in cases:
        suite = expected[case.attrib["name"]]
        result = case.find("error" if require else "skipped")
        assert result is not None and result.text, (suite, output)
        reasons[suite] = result.text
    return reasons


@pytest.mark.parametrize("suite", SUITES)
def test_ci_fails_when_the_database_is_unreachable(suite):
    assert "must run in CI" in _collect(UNREACHABLE, True, True)[suite]


@pytest.mark.parametrize("suite", SUITES)
def test_a_laptop_skips_cleanly_when_the_database_is_unreachable(suite):
    assert "Postgres" in _collect(UNREACHABLE, False, False)[suite]


@pytest.mark.parametrize("suite", SUITES)
def test_a_non_test_database_is_a_skip_locally_and_a_failure_on_ci(suite):
    assert "must run in CI" not in _collect(NOT_A_TEST_DB, False, False)[suite]
    assert "must run in CI" in _collect(NOT_A_TEST_DB, True, True)[suite]


@pytest.mark.parametrize("database_url", [UNREACHABLE, NOT_A_TEST_DB])
@pytest.mark.parametrize("suite", SUITES)
def test_ci_without_the_opt_in_skips_where_no_postgres_is_provided(suite, database_url):
    assert "must run in CI" not in _collect(database_url, True, False)[suite]
