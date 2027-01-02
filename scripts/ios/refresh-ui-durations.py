#!/usr/bin/env python3
"""Rewrite ui-test-measured-durations.json and unit-test-measured-durations.json from recent GitHub Actions iOS runs.

Run from the repo root with an authenticated `gh`:

    python3 scripts/ios/refresh-ui-durations.py [--runs 120]

Each value is the median of the passing attempts of that test across the native
legs of the last N completed runs of each workflow: `iOS` (main and nightly
shards) and `CI` (the PR iPhone validation legs, where editor PRs run their UI
group).
Failed attempts are ignored: retries are flakes, not the test's cost. Tests
without a sample keep their previous value; the file covers exactly the current
inventory. Durations only size and balance shards; they never change coverage.

The same logs give every passing KriaTests case's time. Cases whose median is
at least render_evidence.SLOW_SECONDS and that KriaTests still has are written
to unit-test-measured-durations.json: pull requests run those only when their
diff touches what they use (render_evidence.py). A case that got faster drops
out and runs on every PR again; main and nightly run all of them regardless.
"""

import argparse
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_evidence
import ui_tests

PASSED = re.compile(
    r"Test Case '-\[KriaUITests\.(\w+) (test\w+)\]' passed \(([\d.]+) seconds\)"
)


def passed_durations(log):
    """(test id, seconds) for every passing UI test attempt in an xcodebuild log."""
    return [
        (f"KriaUITests/{cls}/{name}", float(seconds))
        for cls, name, seconds in PASSED.findall(log)
    ]


UNIT_PASSED = re.compile(
    r"Test Case '-\[KriaTests\.(\w+) (test\w+)\]' passed \(([\d.]+) seconds\)"
)


def unit_passed_durations(log):
    """(Class/method, seconds) for every passing KriaTests attempt in an xcodebuild log."""
    return [
        (f"{cls}/{name}", float(seconds)) for cls, name, seconds in UNIT_PASSED.findall(log)
    ]


def slow_unit_cases(samples, exists):
    """Median per sampled case, kept when at least SLOW_SECONDS and `exists(case)`."""
    result = {}
    for test in sorted(samples):
        median = round(statistics.median(samples[test]), 1)
        if median >= render_evidence.SLOW_SECONDS and exists(test):
            result[test] = median
    return result


def slow_unit_list(samples, previous, exists):
    """The new slow list, or `previous` (minus gone cases) when no unit case was
    sampled: expired or unreadable logs must not empty it."""
    if not samples:
        return {test: seconds for test, seconds in previous.items() if exists(test)}
    return slow_unit_cases(samples, exists)


def job_log(job_id):
    """A job's log text, or None when it cannot be read (expired logs)."""
    path = f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}/logs"
    log = subprocess.run(["gh", "api", path], capture_output=True)
    # Newer gh refuses to print a response with terminal escape sequences, and
    # every runner log has colour codes (as nightly-alert.read_log handles).
    if log.returncode and b"--allow-escape-sequences" in log.stderr:
        log = subprocess.run(["gh", "api", "--allow-escape-sequences", path], capture_output=True)
    return None if log.returncode else log.stdout.decode(errors="replace")


def medians(samples, inventory, previous):
    """Median per inventory test; unsampled tests keep their previous value."""
    result = {}
    for test in sorted(inventory):
        if samples.get(test):
            result[test] = round(statistics.median(samples[test]), 1)
        elif test in previous:
            result[test] = previous[test]
    return result


WORKFLOWS = ("ios.yml", "ci.yml")


def native_leg(name):
    """ios.yml's `ios-tests (native, ...)` legs and ci.yml's `iPhone validation (...)`."""
    return "native" in name or name.startswith("iPhone validation")


def gh_json(*args):
    return json.loads(subprocess.check_output(["gh", *args]))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=120)
    options = parser.parse_args()
    runs = [
        run
        for workflow in WORKFLOWS
        for run in gh_json(
            "run",
            "list",
            "--workflow",
            workflow,
            "--limit",
            str(options.runs),
            "--json",
            "databaseId,conclusion",
        )
    ]
    samples, unit_samples, legs = {}, {}, 0
    for run in runs:
        if run["conclusion"] not in ("success", "failure"):
            continue
        try:
            jobs = gh_json(
                "api", f"repos/{{owner}}/{{repo}}/actions/runs/{run['databaseId']}/jobs"
            )["jobs"]
        except subprocess.CalledProcessError:
            continue  # A transient API error drops one run's samples, not all.
        for job in jobs:
            if not native_leg(job["name"]) or job["conclusion"] not in (
                "success",
                "failure",
            ):
                continue
            text = job_log(job["id"])
            if text is None:
                continue  # Expired logs are simply skipped.
            legs += 1
            for test, seconds in passed_durations(text):
                samples.setdefault(test, []).append(seconds)
            for test, seconds in unit_passed_durations(text):
                unit_samples.setdefault(test, []).append(seconds)
    inventory = ui_tests.discovered()
    previous = ui_tests.load_durations()
    durations = medians(samples, inventory, previous)
    ui_tests.DURATIONS.write_text(json.dumps(durations, indent=2) + "\n")
    tree = render_evidence.tree_of()
    slow = slow_unit_list(
        unit_samples,
        render_evidence.measured(),
        lambda test: test not in render_evidence.missing_in(tree, [test]),
    )
    render_evidence.MEASURED.write_text(json.dumps(slow, indent=2) + "\n")
    if not unit_samples:
        print("No unit test samples: kept the previous slow-proof list.")
    print(f"{len(slow)} unit cases take at least {render_evidence.SLOW_SECONDS:g} s.")
    unsampled = sorted(inventory - samples.keys())
    print(
        f"Parsed {legs} native legs; {len(durations)} of {len(inventory)} tests recorded."
    )
    if unsampled:
        print(
            "No samples (kept previous or median weight):\n  " + "\n  ".join(unsampled)
        )


if __name__ == "__main__":
    main()
