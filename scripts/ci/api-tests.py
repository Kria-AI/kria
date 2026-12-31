#!/usr/bin/env python3
"""Run one deterministic, complete shard of the API pytest suite."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Six shards, packed by measured file time (KRI-1544). The count has a history:
# - Four shards split by file position (#2389, 2026-11-19) were reverted the
#   same day: position put test_phone_text_fit_never_fails.py beside the
#   carousel renders, and its 40-cue case went from 24-41 s to 53-60 s against
#   this runner's 60 s timeout, failing an unrelated PR.
# - Three shards packed by time: slowest shard job a median 987 s.
# - Six shards packed by time: 589 s, measured side by side with three on one
#   commit, five repeats each (2026-11-21).
# Before changing the count, run old and new side by side for five repeats and
# compare them with `api-times.py compare` (change-based-ci.md).
# test_api_tests.py keeps ci.yml's matrix equal to this count.
SHARD_COUNT = 6

# Seconds per test file, measured in CI (scripts/ci/api-test-timings.py writes
# it). Only the heavy files are listed; any other file weighs DEFAULT_SECONDS.
TIMINGS = Path(__file__).resolve().with_name("api-test-timings.json")
DEFAULT_SECONDS = 0.5
# A weight above this is a broken measurement, not a test file.
MAX_SECONDS = 3600
# Relative to src/apps/api, where pytest runs.
JUNIT = "test-results/api-junit.xml"
# Where tests/_ci_times.py writes one row per test; ci.yml uploads it.
TIMES = "test-results/ci-times"
# Every skip CI is allowed to report: a file, a pattern its reason must match,
# and why. A skip that matches no entry fails the shard, so a check cannot
# stop running without someone writing down the reason.
EXPECTED_SKIPS = Path(__file__).resolve().with_name("api-expected-skips.json")
# "1" gives every xdist worker its own copy of the migrated database
# (src/apps/api/tests/_worker_database.py). ci.yml sets it from the repository
# variable CI_API_DB_PER_WORKER, which is also the way back.
WORKER_DB_SWITCH = "NOVA_TEST_DB_PER_WORKER"
# Set for pytest once the copies exist: the URL they were copied from. conftest
# moves a worker only while its DATABASE_URL is still this one.
WORKER_DB_COPIED_FROM = "NOVA_TEST_DB_WORKER_COPIES_OF"
# The tests that keep a 60 s limit while every other test gets pyproject.toml's
# 30 s, under the API root (tests/_slow_tests.py applies it). A listed test that
# did not run with that limit fails the shard: a stale line, or a limit that is
# listed and not applied, must not pass quietly (KRI-1664).
SLOW_TESTS = "tests/slow_tests.json"
# How pytest-xdist hands tests to its workers (KRI-1668). "file": a file's tests
# stay on one worker, and a worker takes the next file, in path order, when it
# is nearly out of work. "load" is xdist's default: consecutive blocks of tests
# sized from how many are left, which left one worker with 120 s more work than
# the other three, and which splits files (a split file rebuilds whatever it
# keeps per process on every worker it lands on). ci.yml sets it from the
# repository variable CI_API_TEST_HANDOUT; "load" there is the way back. It is
# deliberately not in pyproject.toml: a laptop's and the gate runner's
# `pytest -n` share one database and keep xdist's default.
HANDOUT_SWITCH = "NOVA_TEST_HANDOUT"
HANDOUTS = {"load": [], "file": ["--dist", "loadfile", "--no-loadscope-reorder"]}


def test_files(api_root: Path) -> list[Path]:
    """Return every normal API test file, excluding the separate quality suite."""
    tests_root = api_root / "tests"
    return sorted(
        path.relative_to(api_root)
        for path in tests_root.rglob("*.py")
        if (path.name.startswith("test_") or path.name.endswith("_test.py"))
        and path.relative_to(tests_root).parts[0] != "quality"
    )


def file_seconds(timings: Path = TIMINGS) -> dict[str, float]:
    """Measured seconds by posix path. Anything unusable is dropped, so a bad
    timings file can only make the shards uneven, never lose a test file."""
    try:
        files = json.loads(timings.read_text())["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(files, dict):
        return {}
    # The finite range rejects NaN/infinity and bounds integers before conversion.
    return {
        path: float(seconds)
        for path, seconds in files.items()
        if isinstance(path, str)
        and isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and 0 < seconds <= MAX_SECONDS
    }


def partition(
    files: list[Path], seconds: dict[str, float], shard_count: int
) -> list[list[Path]]:
    """Pack files longest first into the lightest shard.

    Every shard job computes this on its own runner, so it must depend on
    nothing but its arguments: weights are whole milliseconds and every tie
    is broken by path or shard number. Each shard is returned in path order,
    because pytest collects in argument order and xdist hands tests out in
    collection order; heaviest-first would start every worker on the heaviest
    files together.
    """
    weights = {
        path: round(seconds.get(path.as_posix(), DEFAULT_SECONDS) * 1000)
        for path in files
    }
    shards: list[list[Path]] = [[] for _ in range(shard_count)]
    loads = [0] * shard_count
    for path in sorted(files, key=lambda path: (-weights[path], path.as_posix())):
        lightest = min(range(shard_count), key=lambda index: (loads[index], index))
        shards[lightest].append(path)
        loads[lightest] += weights[path]
    return [sorted(shard) for shard in shards]


def full_matrix():
    return {"shard": list(range(SHARD_COUNT))}


NATIVE_SWIFT_DIRS = (
    "src/apps/ios/Kria/Features/",
    "src/apps/ios/Kria/Core/",
    "src/apps/ios/Kria/DesignSystem/",
    "src/apps/ios/Tests/KriaTests/",
    "src/apps/ios/Tests/KriaUITests/",
)


def focus_paths(paths, files):
    """Return changed API modules, an empty set for Swift, or None for full."""
    changed = set()
    swift = False
    for path in paths:
        if path.startswith("docs/reviews/") and path.endswith(".md"):
            continue
        if path.startswith(NATIVE_SWIFT_DIRS) and path.endswith(".swift"):
            swift = True
            continue
        if not path.startswith("src/apps/api/"):
            return None
        test = Path(path.removeprefix("src/apps/api/"))
        if test not in files or not test.stem.isidentifier():
            return None
        changed.add(test)
    # Empty and mixed-language diffs have no single focused plan.
    return changed if swift != bool(changed) else None


def focus_files(api_root, files, changed, ids):
    """Keep journeys, iPhone contracts, incident fixtures and changed tests."""
    import journey_registry

    selected = set(changed)
    rows = {row["id"]: row for row in journey_registry.journeys()} if ids else {}
    if not ids <= rows.keys():
        return files
    for key in ids:
        row = rows[key]
        for node in (row.get("api_tests") or "").split():
            entry = Path(node.split("::", 1)[0])
            matches = {entry} if entry in files else {f for f in files if entry in f.parents}
            if not matches:
                raise ValueError(f"journey has no API tests for {entry}")
            selected.update(matches)

    # Include importers as well as string references to test modules.
    readers = {}
    module = re.compile(r"\b(?:test_\w+|\w+_test)\b")
    native = re.compile(r"""['"]ios['"]|src/apps/ios|\.swift\b|xcodeproj|tests[./]incidents""", re.I)
    for source in (api_root / "tests").rglob("*.py"):
        path = source.relative_to(api_root)
        text = source.read_text()
        if changed:
            for name in set(module.findall(text)):
                readers.setdefault(name, set()).add(path)
        if not changed and path not in files and native.search(text):
            if not {"incidents", "evals"}.intersection(path.parts):
                return files
        if path in files and (
            "evals" in path.parts or (not changed and ("incidents" in path.parts or native.search(text)))
        ):
            selected.add(path)
    pending = list(changed)
    while pending:
        for reader in readers.pop(pending.pop().stem, ()):
            if reader not in files:
                return files
            selected.add(reader)
            pending.append(reader)
    return selected


def focus_matrix(files, seconds):
    # Budget 120 measured seconds per worker on a four-worker runner.
    # Never exceed the existing full-suite concurrency.
    import math

    load = sum(seconds.get(str(f), DEFAULT_SECONDS) for f in sorted(files))
    count = min(SHARD_COUNT, len(files), max(1, math.ceil(load / 480)))
    legs = [
        {"shard": i, "focused": True, "files": json.dumps([str(f) for f in group], separators=(",", ":"))}
        for i, group in enumerate(partition(list(files), seconds, count))
    ]
    # Gates also pass the entire needs object through a single environment variable.
    if len(json.dumps(legs)) > 48_000:
        return full_matrix()
    return {"include": legs}


def decode_files(value, files):
    paths = json.loads(value)
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise ValueError("invalid focused API shard")
    selected = [Path(p) for p in paths]
    if len(set(selected)) != len(selected) or not set(selected) <= files:
        raise ValueError("unknown or repeated API test")
    return selected


def api_matrix(api_root, env):
    if env.get("CI_EVENT") != "pull_request" or env.get("CI_API_SELECTION"):
        return full_matrix()
    base, head = env.get("CI_BASE"), env.get("CI_HEAD")
    ids = set(filter(None, env.get("IDS", "").split(",")))
    if env.get("COVERAGE") != ("covered" if ids else "not_applicable"):
        return full_matrix()
    if not base or not head:
        return full_matrix()
    try:
        diff = subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...{head}"]
        )
        paths = diff.decode().rstrip("\0").split("\0")
        files = set(test_files(api_root))
        changed = focus_paths(paths, files)
        if changed is not None:
            selected = focus_files(api_root, files, changed, ids)
            if selected and selected != files:
                print(f"Focused API coverage: {len(selected)} of {len(files)} files")
                return focus_matrix(selected, file_seconds())
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"Using full API coverage: {error}")
    return full_matrix()


def shard_files(
    api_root: Path,
    shard: int,
    shard_count: int = SHARD_COUNT,
    timings: Path = TIMINGS,
) -> list[Path]:
    """One shard of the suite, failing closed on bad input."""
    if shard_count != SHARD_COUNT:
        raise ValueError(f"shard count must be {SHARD_COUNT}, got {shard_count}")
    if not 0 <= shard < shard_count:
        raise ValueError(f"shard must be in [0, {shard_count - 1}], got {shard}")

    selected = partition(test_files(api_root), file_seconds(timings), shard_count)[
        shard
    ]
    if not selected:
        raise ValueError(f"API test shard {shard} selected no test files")
    return selected


def worker_databases(environ: dict[str, str], cpu_count=None) -> int | None:
    """How many per-worker databases this run needs; None while the switch is off."""
    if environ.get(WORKER_DB_SWITCH) != "1":
        return None
    return (cpu_count or os.cpu_count)() or 1


def worker_database_command(workers: int) -> list[str]:
    return [sys.executable, "-m", "tests._worker_database", str(workers)]


def worker_database_names(api_root: Path, url: str, workers: int) -> dict[str, str]:
    """The database each xdist worker must have run on, from the module that makes the copies."""
    spec = importlib.util.spec_from_file_location(
        "_worker_database", api_root / "tests/_worker_database.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {
        f"gw{index}": module.worker_url(url, f"gw{index}").rsplit("/", 1)[1]
        for index in range(workers)
    }


def worker_database_problems(api_root: Path, expected: dict[str, str]) -> list[str]:
    """Workers that did not run on their own copy, from the recorder's startup rows.

    A worker's row names the database its loaded app was on once collection
    had finished (tests/_ci_times.py asks the app, not the environment). No row
    is a problem too: an unproven worker is not a proven one.
    """
    seen: dict[str, str | None] = {}
    for path in sorted((api_root / TIMES).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("kind") == "startup":
                seen[row.get("worker")] = row.get("database")
    problems = []
    for worker, database in sorted(expected.items()):
        if worker not in seen:
            problems.append(f"{worker} left no startup row: nothing shows which database it used")
        elif seen[worker] != database:
            problems.append(f"{worker} ran on {seen[worker]!r}, not on its own copy {database!r}")
    return problems


def check_worker_databases(api_root: Path, url: str, workers: int) -> int:
    problems = worker_database_problems(api_root, worker_database_names(api_root, url, workers))
    if not problems:
        print(f"Worker databases: all {workers} workers ran on their own copy.")
        return 0
    print("::error::per-worker databases are switched on, but not every worker used its own.")
    for problem in problems:
        print(f"  {problem}")
    return 1


def handout(environ: dict[str, str]) -> str:
    """The hand-out this run was asked for. A value nobody defined stops the shard."""
    value = environ.get(HANDOUT_SWITCH, "load")
    if value not in HANDOUTS:
        raise ValueError(f"{HANDOUT_SWITCH} must be one of {sorted(HANDOUTS)}, got {value!r}")
    return value


def split_file_problems(api_root: Path) -> list[str]:
    """Files whose tests ran on more than one worker, from the recorder's rows.

    In "file" mode there must be none. No rows is a problem too: a hand-out
    nobody recorded is not a proven one.
    """
    workers: dict[str, set[str]] = {}
    for path in sorted((api_root / TIMES).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("kind") == "test" and row.get("file"):
                workers.setdefault(row["file"], set()).add(str(row.get("worker")))
    if not workers:
        return ["no per-test rows: nothing shows how the tests were handed out"]
    return [
        f"{file} ran on {' and '.join(sorted(seen))}"
        for file, seen in sorted(workers.items())
        if len(seen) > 1
    ]


def check_handout(api_root: Path) -> int:
    problems = split_file_problems(api_root)
    if not problems:
        print("Hand-out: every test file of this shard ran on one worker.")
        return 0
    print("::error::tests are handed out by file, but a file was split across workers.")
    for problem in problems:
        print(f"  {problem}")
    return 1


def pytest_command(
    selected: list[Path], workers: int | None = None, mode: str = "load"
) -> list[str]:
    """Keep the CI runner flags consistent across the isolated shards.

    With per-worker databases the worker count is the number of databases made;
    a worker beyond it would find none and stop.
    """
    return [
        "pytest",
        *(str(path) for path in selected),
        "-v",
        "--ignore=tests/quality",
        "-n",
        "auto" if workers is None else str(workers),
        *HANDOUTS[mode],
        # No --timeout: the limit is pyproject.toml's, the same one a laptop uses.
        "--durations=20",
        # Per-test times for scripts/ci/api-test-timings.py; ci.yml uploads it.
        f"--junitxml={JUNIT}",
    ]


def slow_test_problems(api_root: Path, selected: list[Path], slow_list: Path) -> list[str]:
    """Listed slow tests and files of this shard that did not run with the list's limit.

    Read from the recorder's rows, so it is what pytest-timeout was given, not
    what the list says. A listed test must have run with exactly the limit. A
    file listed whole must have run, and every test in it with the limit or a
    longer one of its own. What another shard runs is that shard's to prove. An
    unreadable list is a problem, never an empty list.
    """
    try:
        doc = json.loads(slow_list.read_text())
        limit = float(doc["limit_seconds"])
        listed = {str(nodeid) for nodeid in dict(doc["tests"])}
        whole = {str(name) for name in dict(doc["files"])}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"cannot read {slow_list.name}: {error!r}"]
    files = {path.as_posix() for path in selected}
    ran: dict[str, object] = {}
    in_whole: dict[str, dict[str, object]] = {name: {} for name in whole & files}
    for path in sorted((api_root / TIMES).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("kind") != "test":
                continue
            nodeid = str(row.get("nodeid"))
            if nodeid in listed:
                ran[nodeid] = row.get("timeout")
            name = nodeid.split("::", 1)[0]
            if name in in_whole:
                in_whole[name][nodeid] = row.get("timeout")
    problems = []
    for nodeid in sorted(n for n in listed if n.split("::", 1)[0] in files):
        if nodeid not in ran:
            problems.append(
                f"{nodeid} is in {slow_list.name} and did not run: renamed or removed? "
                "Delete its line"
            )
        elif ran[nodeid] != limit:
            problems.append(
                f"{nodeid} is in {slow_list.name} and ran with a limit of "
                f"{ran[nodeid]} s, not {limit:g} s"
            )
    for name, tests in sorted(in_whole.items()):
        if not tests:
            problems.append(f"{name} is in {slow_list.name} and no test of it ran: delete its line")
        for nodeid, given in sorted(tests.items()):
            if not isinstance(given, (int, float)) or given < limit:
                problems.append(
                    f"{nodeid} is in a file {slow_list.name} lists whole and ran with a "
                    f"limit of {given} s, under {limit:g} s"
                )
    return problems


def check_slow_tests(api_root: Path, selected: list[Path]) -> int:
    problems = slow_test_problems(api_root, selected, api_root / SLOW_TESTS)
    if not problems:
        print("Time limits: every listed slow test and file of this shard ran with the list's limit.")
        return 0
    print(f"::error::{len(problems)} problem(s) with {SLOW_TESTS}.")
    for problem in problems:
        print(f"  {problem}")
    return 1


def pytest_env(environ: dict[str, str]) -> dict[str, str]:
    """The shard's environment, with the per-test recorder switched on."""
    return {**environ, "NOVA_CI_TIMES_DIR": TIMES}


def expected_skips(path: Path = EXPECTED_SKIPS) -> list[tuple[str, re.Pattern[str]]]:
    """(file, reason pattern) pairs. Anything malformed raises: a list that
    cannot be read must not excuse a single skip."""
    try:
        entries = json.loads(path.read_text())["skips"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read expected skips from {path}: {error}") from error
    pairs = []
    for entry in entries:
        try:
            file, reason, why = entry["file"], entry["reason"], entry["why"]
            if not (isinstance(file, str) and file and isinstance(reason, str) and reason):
                raise ValueError("file and reason must be non-empty text")
            if not (isinstance(why, str) and why):
                raise ValueError("why must say why the skip is acceptable")
            pairs.append((file, re.compile(reason)))
        except (KeyError, TypeError, ValueError, re.error) as error:
            raise ValueError(f"bad expected-skip entry {entry!r}: {error}") from error
    return pairs


def clear_rows(api_root: Path) -> None:
    """Drop rows an earlier run left behind, so only this run's are judged."""
    shutil.rmtree(api_root / TIMES, ignore_errors=True)


def unexpected_skips(api_root: Path, expected: Path = EXPECTED_SKIPS) -> list[tuple[str, str]]:
    """Skipped tests of this shard that no expected-skip entry covers."""
    allowed = expected_skips(expected)
    rows = []
    for path in sorted((api_root / TIMES).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            if row.get("kind") == "test":
                rows.append(row)
    if not rows:
        raise ValueError(f"no per-test rows under {api_root / TIMES}; cannot check skips")
    return sorted(
        (row["nodeid"], row.get("reason", ""))
        for row in rows
        if row["outcome"] == "skipped"
        and not any(
            row["file"] == file and pattern.search(row.get("reason", ""))
            for file, pattern in allowed
        )
    )


def check_skips(api_root: Path, expected: Path = EXPECTED_SKIPS) -> int:
    try:
        unexpected = unexpected_skips(api_root, expected)
    except ValueError as error:
        print(f"::error::{error}")
        return 1
    if not unexpected:
        print("Skips: every skipped test is on scripts/ci/api-expected-skips.json.")
        return 0
    print(f"::error::{len(unexpected)} test(s) skipped that are not on the expected-skip list.")
    print(
        "A skipped test is a check that did not run. Make it run in CI, or add an entry to"
        " scripts/ci/api-expected-skips.json saying why it cannot."
    )
    for nodeid, reason in unexpected:
        print(f"  {nodeid}: {reason}")
    return 1


HISTORY_MARKER = "needs_git_history"


def history_files(api_root: Path) -> list[Path]:
    """Test files with a test marked as needing git history: those tests skip
    on the shards' one-commit clone, so they must also run where it exists."""
    return [
        path
        for path in test_files(api_root)
        if f"mark.{HISTORY_MARKER}" in (api_root / path).read_text(encoding="utf-8")
    ]


def history_command(api_root: Path, environ: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """pytest over the history files, with a missing commit made a failure."""
    files = history_files(api_root)
    if not files:
        raise ValueError("no test file asks for git history; the history job would check nothing")
    # Only the marked tests: this job lacks libraries other tests in the same
    # files need (skia's libEGL).
    command = ["pytest", *(str(path) for path in files), "-m", HISTORY_MARKER, "-q", "-rs"]
    return command, {**environ, "NOVA_REQUIRE_GIT_HISTORY": "1"}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        raise ValueError("usage: api-tests.py SHARD | history | matrix")
    api_root = Path(__file__).resolve().parents[2] / "src/apps/api"
    if argv[0] == "matrix":
        matrix = api_matrix(api_root, os.environ)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("api_matrix=" + json.dumps(matrix, separators=(",", ":")), file=output)
        return 0
    if argv[0] == "history":
        command, env = history_command(api_root, dict(os.environ))
        print("Tests that need git history:", *command[1 : command.index("-m")])
        return subprocess.run(command, cwd=api_root, env=env, check=False).returncode
    try:
        shard = int(argv[0])
    except ValueError as error:
        raise ValueError(f"shard must be an integer, got {argv[0]!r}") from error

    value = os.environ.get("NOVA_API_FILES")
    if os.environ.get("NOVA_API_FOCUSED") == "true" and not value:
        raise ValueError("missing focused API test list")
    selected = decode_files(value, set(test_files(api_root))) if value else shard_files(api_root, shard)
    print(f"API test shard {shard}: {len(selected)} files")
    clear_rows(api_root)
    env = pytest_env(dict(os.environ))
    mode = handout(env)
    workers = worker_databases(env)
    if workers is not None:
        # Before pytest: Postgres will not copy a database that has open connections.
        made = subprocess.run(
            worker_database_command(workers), cwd=api_root, env=env, check=False
        ).returncode
        if made:
            print("error: the per-worker test databases were not created", file=sys.stderr)
            return made
        env[WORKER_DB_COPIED_FROM] = env["DATABASE_URL"]
    status = subprocess.run(
        pytest_command(selected, workers, mode),
        cwd=api_root,
        env=env,
        check=False,
    ).returncode
    # All checked even when pytest failed, so one run reports everything.
    skips = check_skips(api_root)
    slow = check_slow_tests(api_root, selected)
    proof = 0
    if workers is not None:
        proof = check_worker_databases(api_root, env[WORKER_DB_COPIED_FROM], workers)
    handed = check_handout(api_root) if mode == "file" else 0
    return status or skips or slow or proof or handed


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error
