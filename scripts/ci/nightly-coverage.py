#!/usr/bin/env python3
"""Show that every test moved out of PR gating still runs on main (read-only).

The lean PR gate took two kinds of tests out of pull requests:

  - the UI tests of each feature group outside smoke and that group's merge
    gate (ui_tests.py; a group PR runs `smoke,<group>-gate`);
  - the slow unit proofs a PR's diff does not touch (render_evidence.py).

They are covered only if the nightly regression (ios.yml on `schedule`, five
UI shards, shard 1 also runs the whole unit suite) or a manual regression
(ios.yml `workflow_dispatch` on main) really executed them. This script reads
the native shard logs of the last N scheduled runs of ios.yml on main, plus
the manual regressions on main since the oldest of them, and reports for each
moved test the last run that executed it (passed or failed), and every moved
test that none of them executed.

Only a "passed" or "failed" line for the test in the log of a native shard
that COMPLETED counts: its job finished green or red and none of its test steps
was cancelled. A run's or job's conclusion never stands in for the line, and a
cancelled, timed-out or still-running shard counts for nothing even when its
partial log is readable and shows a pass; neither do a shard whose log is gone
and a shard that stopped before its UI step (shard 1 after a red unit step).
A test whose newest completed execution failed is listed on its own. Runs of
other branches, pushes, pull requests and non-regression jobs (repeat-tests)
are ignored; a job carried into a re-run attempt is read once. Failure modes:
N1-N6 in scripts/ci/test_nightly_coverage.py.

Release proof (--run ID or --sha SHA) reads one run only: that scheduled run,
or the newest scheduled run of the workflow on main at that source commit.
Older nights and manual dispatches never count there; a manual run, or a
commit no scheduled run tested, is not covered.

Exit status: 0 when every moved test was executed at least once in the window,
1 when one was not or the window holds no nightly, 2 on a GitHub API error.

usage: nightly-coverage.py [--repo OWNER/REPO] [--runs N | --run ID | --sha SHA]
                           [--workflow ios.yml] [--json PATH]
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ios"))
import render_evidence  # noqa: E402
import ui_tests  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "nightly_alert", Path(__file__).with_name("nightly-alert.py")
)
alert = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(alert)

BRANCH = "main"
NATIVE = "ios-tests (native"
# The steps of a native shard that run the tests (ios.yml).
TEST_STEPS = ("Build and unit tests", "Native UI tests (reuse compiled build)")
# Job conclusions of a shard that ran to its end (a timeout is "cancelled").
FINISHED = ("success", "failure")
RESULT = re.compile(
    r"^Test Case '-\[(KriaUITests|KriaTests)\.(\w+) (test\w+)\]' (passed|failed) \(",
    re.M,
)
SELECTED = re.compile(r"^-only-testing:(KriaUITests/\w+/test\w+)\s*$", re.M)


def moved_tests(root=ROOT):
    """Test id -> what moved it out of PR gating."""
    data = ui_tests.manifest(root)
    smoke = set(data["groups"]["smoke"])
    moved = {}
    for group in ui_tests.FEATURES:
        whole = set(data["groups"][group]) | set(data["also"][group])
        for test in sorted(whole - smoke - set(data["gate"][group])):
            moved.setdefault(test, f"{group} UI group")
    for case in render_evidence.listed():
        if case not in render_evidence.CRITICAL:
            moved[f"KriaTests/{case}"] = "slow unit proof"
    return moved


def clean(log):
    return alert.TIMESTAMP.sub("", alert.ANSI.sub("", log.lstrip("\ufeff")))


def outcomes(log):
    """Test id -> "passed" when any attempt passed (a retry is a flake), else "failed"."""
    found = {}
    for bundle, cls, method, outcome in RESULT.findall(clean(log)):
        test = f"{bundle}/{cls}/{method}"
        if found.get(test) != "passed":
            found[test] = outcome
    return found


def selections(log):
    """UI tests the shard's xcodebuild was told to run (verify.sh prints them)."""
    return set(SELECTED.findall(clean(log)))


def api(gh, path):
    return json.loads(gh(["api", path]))


def list_runs(gh, repo, workflow, event, limit, head_sha=None):
    params = {"event": event, "branch": BRANCH, "per_page": limit}
    if head_sha:
        params["head_sha"] = head_sha
    query = urllib.parse.urlencode(params)
    runs = api(gh, f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
    # The query filters already; this keeps a run of another branch or event
    # out even if the API ignored a parameter (N3).
    return [run for run in runs if run["event"] == event and run["head_branch"] == BRANCH]


def nightly_runs(gh, repo, workflow="ios.yml", limit=7):
    """The last `limit` scheduled runs on main, newest first, with the manual
    regressions on main started since the oldest of them."""
    scheduled = sorted(
        list_runs(gh, repo, workflow, "schedule", limit),
        key=lambda run: run["created_at"],
        reverse=True,
    )[:limit]
    if not scheduled:
        return []
    since = scheduled[-1]["created_at"]
    manual = [
        run
        for run in list_runs(gh, repo, workflow, "workflow_dispatch", 100)
        if run["created_at"] >= since
    ]
    return sorted(scheduled + manual, key=lambda run: run["created_at"], reverse=True)


def release_run(gh, repo, workflow="ios.yml", run_id=None, sha=None):
    """(run, None) for release proof, or (None, why it proves nothing)."""
    if run_id:
        run = api(gh, f"repos/{repo}/actions/runs/{run_id}")
        wrong_workflow = run.get("path") and not run["path"].endswith(f"/{workflow}")
        if run["event"] != "schedule" or run["head_branch"] != BRANCH or wrong_workflow:
            return None, (
                f"run {run_id} is not a scheduled run of {workflow} on {BRANCH} "
                f"({run['event']} on {run['head_branch']})"
            )
        return run, None
    runs = [r for r in list_runs(gh, repo, workflow, "schedule", 100, head_sha=sha) if r.get("head_sha") == sha]
    if not runs:
        return None, f"no scheduled run of {workflow} on {BRANCH} at {sha}"
    return max(runs, key=lambda run: run["created_at"]), None


def completed(shard):
    """The shard ran to its end: only its log lines count (N4)."""
    return shard["conclusion"] in FINISHED and "cancelled" not in shard["steps"].values()


def all_jobs(gh, repo, run_id):
    """Every job of every attempt of the run."""
    jobs, page = [], 1
    while True:
        data = api(
            gh,
            f"repos/{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100&page={page}",
        )
        jobs += data["jobs"]
        if len(data["jobs"]) < 100 or len(jobs) >= data["total_count"]:
            return jobs
        page += 1


def collect(gh, repo, runs):
    """Per run, each native shard's conclusion and what its own log shows."""
    evidence = []
    for run in runs:
        shards, seen = [], set()
        jobs = sorted(all_jobs(gh, repo, run["id"]), key=lambda j: (j.get("run_attempt", 1), j["id"]))
        for job in jobs:
            if not job["name"].startswith(NATIVE) or job["id"] in seen:
                continue
            seen.add(job["id"])
            try:
                log = alert.read_log(gh, repo, job["id"])
                results, chosen, state = outcomes(log), selections(log), "read"
            except (subprocess.CalledProcessError, OSError):
                results, chosen, state = {}, set(), "unavailable"
            shards.append(
                {
                    "id": job["id"],
                    "name": job["name"],
                    "attempt": job.get("run_attempt", 1),
                    "conclusion": (job.get("conclusion") if job.get("status") == "completed" else None)
                    or job.get("status"),
                    "steps": {
                        step["name"]: step.get("conclusion")
                        for step in job.get("steps") or ()
                        if step["name"] in TEST_STEPS
                    },
                    "url": job.get("html_url"),
                    "log": state,
                    "outcomes": results,
                    "selected": sorted(chosen),
                }
            )
        # A manual dispatch that ran no regression (repeat-tests) proves nothing
        # and is left out; a nightly without a native shard stays in and shows.
        if run["event"] == "workflow_dispatch" and not shards:
            continue
        evidence.append(
            {
                "run": run["id"],
                "event": run["event"],
                "attempt": run.get("run_attempt", 1),
                "created_at": run["created_at"],
                "head_sha": run.get("head_sha", ""),
                "url": run.get("html_url"),
                "shards": shards,
            }
        )
    return evidence


def summarize(evidence, moved):
    tests = {test: {"from": where, "last": None, "runs": 0} for test, where in moved.items()}
    runs, unfinished_seen = [], set()
    for run in evidence:
        executed, chosen = {}, set()
        for shard in run["shards"]:
            chosen |= set(shard["selected"])
            if not completed(shard):
                unfinished_seen |= shard["outcomes"].keys()
                continue
            for test, outcome in shard["outcomes"].items():
                if executed.get(test) != "passed":
                    executed[test] = outcome
        mine = executed.keys() & tests.keys()
        for test in mine:
            entry = tests[test]
            entry["runs"] += 1
            if entry["last"] is None:
                entry["last"] = {
                    "run": run["run"],
                    "created_at": run["created_at"],
                    "outcome": executed[test],
                }
        runs.append(
            {
                **{key: run[key] for key in ("run", "event", "attempt", "created_at", "url")},
                "shards": [
                    {key: shard[key] for key in ("id", "name", "attempt", "conclusion", "steps", "url", "log")}
                    for shard in run["shards"]
                ],
                "executed": len(mine),
                "selected_not_executed": sorted((chosen & tests.keys()) - executed.keys()),
            }
        )
    not_executed = sorted(test for test, entry in tests.items() if entry["last"] is None)

    def last_was(outcome):
        return sorted(
            test for test, entry in tests.items() if entry["last"] and entry["last"]["outcome"] == outcome
        )

    return {
        "tests": tests,
        "runs": runs,
        "not_executed": not_executed,
        # Seen finishing only in shards that did not complete: they prove nothing.
        "unfinished_only": sorted(set(not_executed) & unfinished_seen),
        "passed": last_was("passed"),
        "failed": last_was("failed"),
        "covered": bool(evidence) and not not_executed,
    }


def shard_note(shard):
    if shard["conclusion"] == "success" and shard["log"] == "read":
        return None
    steps = ", ".join(f"{name}: {result}" for name, result in shard["steps"].items())
    note = f"`{shard['name']}` (attempt {shard['attempt']}) {shard['conclusion']}"
    if steps:
        note += f" [{steps}]"
    if shard["log"] != "read":
        note += ", log unavailable: none of its tests count"
    elif not completed(shard):
        note += ", did not complete: none of its results count"
    return note


def render(result, moved, window=None):
    kinds = {}
    for where in moved.values():
        kinds[where] = kinds.get(where, 0) + 1
    lines = [
        f"Moved out of PR gating: {len(moved)} tests ("
        + ", ".join(f"{count} {where}" for where, count in sorted(kinds.items()))
        + ").",
        window
        or f"Window: {len(result['runs'])} regression run(s) of ios.yml on {BRANCH} "
        "(schedule, plus manual dispatches since the oldest).",
        "",
    ]
    for run in result["runs"]:
        lines.append(
            f"- run {run['run']} ({run['event']}, attempt {run['attempt']}, "
            f"{run['created_at']}): {len(run['shards'])} native shard job(s); "
            f"executed {run['executed']} of {len(moved)} moved tests"
        )
        for shard in run["shards"]:
            if note := shard_note(shard):
                lines.append(f"    - not green: {note}")
        if not run["shards"]:
            lines.append("    - no native shard ran: none of its tests count")
        if run["selected_not_executed"]:
            lines.append(
                f"    - {len(run['selected_not_executed'])} moved test(s) selected "
                "but never finished in this run"
            )
    lines.append("")
    if result["not_executed"]:
        lines.append(
            f"NOT EXECUTED by any run in the window ({len(result['not_executed'])}):"
        )
        lines += [
            f"- {test} ({moved[test]})" for test in result["not_executed"]
        ]
        if result["unfinished_only"]:
            lines.append(
                f"  ({len(result['unfinished_only'])} of them finished only in shards that "
                "did not complete, which prove nothing)"
            )
    if result["failed"]:
        lines.append(f"Executed, last result failed ({len(result['failed'])}):")
        for test in result["failed"]:
            last = result["tests"][test]["last"]
            lines.append(f"- {test} (run {last['run']}, {last['created_at']})")
    if not result["runs"]:
        lines.append(f"NOT COVERED: no scheduled ios.yml run on {BRANCH} in the window.")
    elif result["covered"]:
        lines.append(
            "Covered: every moved test was executed at least once in the window."
        )
    else:
        lines.append(
            "NOT COVERED: the tests above did not run in any regression of the window."
        )
    return "\n".join(lines)


def main(argv, gh=alert.run_gh, moved=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "{owner}/{repo}"))
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--runs", type=int, default=7, help="scheduled runs to read (default 7)")
    window.add_argument("--run", help="release proof: this scheduled run only")
    window.add_argument("--sha", help="release proof: the newest scheduled run on main at this commit only")
    parser.add_argument("--workflow", default="ios.yml")
    parser.add_argument("--json", help="also write the full result here")
    args = parser.parse_args(argv)
    moved = moved if moved is not None else moved_tests()
    header = None
    try:
        if args.run or args.sha:
            run, why = release_run(gh, args.repo, args.workflow, args.run, args.sha)
            if run is None:
                print(f"NOT COVERED: {why}; release proof needs a fresh scheduled run.")
                return 1
            runs = [run]
            header = (
                f"Release proof: scheduled run {run['id']} of {args.workflow} on {BRANCH} at "
                f"{run.get('head_sha', '')[:9]} ({run['created_at']}) only; older and manual runs ignored."
            )
        else:
            runs = nightly_runs(gh, args.repo, args.workflow, args.runs)
        evidence = collect(gh, args.repo, runs)
    except (subprocess.CalledProcessError, OSError, KeyError, ValueError) as error:
        print(f"nightly-coverage.py: GitHub API error: {error}", file=sys.stderr)
        return 2
    result = summarize(evidence, moved)
    print(render(result, moved, header))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["covered"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
