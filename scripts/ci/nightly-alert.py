#!/usr/bin/env python3
"""Open, update or close the one issue that says a nightly run is red (KRI-1549).

The last job of the scheduled `CI` and `iOS` workflows runs this. It reads
every job of this run attempt from the GitHub API. When any job failed, was
cancelled (a timeout is a cancel) or had not finished, it opens one issue
titled "Nightly <workflow> run is red" with the `nightly-red` label, or
comments on the one already open, naming the failed jobs, their failed steps
and the failed tests read from their logs. A red shard of the iOS regression
also names every test it owns that its log does not show finishing (cut off
at its time limit, never given a Mac, or skipped): capped in the issue, all of
them in this job's summary. A green run closes that issue.

Scheduled runs start hours late, so the text names the run's start time and
commit, never "last night". A run of any branch but the default one gets its
own title and no assignee, so a drill on a scratch branch never touches main's
issue. Contract and failure modes: scripts/ci/test_nightly_alert.py.

usage: nightly-alert.py [--dry-run] [--run-id ID] [--attempt N]
env:   GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_JOB, GH_TOKEN,
       NIGHTLY_ALERT_ASSIGNEES (comma-separated logins, optional)
"""

import argparse
from datetime import datetime
import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import urllib.parse

LABEL = "nightly-red"
GREEN = {"success", "skipped", "neutral"}
# GitHub refuses an issue or comment body over 65,536 characters.
MAX_BODY = 60_000
MAX_TESTS_PER_JOB = 25
MAX_LOGS = 10
RUNBOOK = "docs/runbooks/change-based-ci.md#when-a-nightly-goes-red-kri-1549"

TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.M)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# scripts/ios/ui_tests.py verify_results: the UI suite's own verdict.
COVERAGE = re.compile(
    r"UI coverage mismatch: missing=\[(.*?)\], not passed=\[(.*?)\], unexpected=\[(.*?)\]"
)
XCTEST = re.compile(r"^Test Case '-\[([\w.]+)\.(\w+) (\w+)\]' (passed|failed)", re.M)
PYTEST = re.compile(r"^(FAILED|ERROR) (\S+\.py\S*)", re.M)
QUOTED = re.compile(r"'([^']+)'")
# The end of a whole test class's run (its passed or failed verdict).
SUITE = re.compile(r"^Test Suite '(\w+)' (?:passed|failed) at", re.M)
# ios.yml's regression legs: `ios-tests (native, macos-15, 3/5)`.
NATIVE_SHARD = re.compile(r"^ios-tests \(native, [^,]+, (\d+/\d+)\)$")
ROOT = Path(__file__).resolve().parents[2]


def run_gh(args, stdin=None):
    return subprocess.run(
        ["gh", *args],
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    ).stdout


def api(gh, path):
    return json.loads(gh(["api", path]))


def fetch_jobs(gh, repo, run_id, attempt):
    """Every job of this attempt, so a re-run is judged by its own results."""
    jobs, page = [], 1
    while True:
        data = api(gh, f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
        jobs += data["jobs"]
        if len(data["jobs"]) < 100 or len(jobs) >= data["total_count"]:
            return jobs
        page += 1


def red_jobs(jobs, self_name):
    """(red, unfinished): skipped is green; anything still running is not."""
    red, unfinished = [], []
    for job in jobs:
        if job["name"] == self_name:
            continue
        if job.get("status") != "completed":
            unfinished.append(job)
        elif job.get("conclusion") not in GREEN:
            red.append(job)
    return red, unfinished


def failed_tests(log):
    """Tests a job log shows failing; a test that later passed was only flaky."""
    text = TIMESTAMP.sub("", ANSI.sub("", log.lstrip("\ufeff")))
    names, seen = [], set()

    def add(name, note=""):
        if name not in seen:
            seen.add(name)
            names.append(name + note)

    for missing, not_passed, unexpected in COVERAGE.findall(text):
        for name in QUOTED.findall(not_passed):
            add(name)
        for name in QUOTED.findall(missing):
            add(name, " (did not run)")
        for name in QUOTED.findall(unexpected):
            add(name, " (ran but was not selected)")
    failed, passed = [], set()
    for module, cls, test, outcome in XCTEST.findall(text):
        name = f"{module}/{cls}/{test}"
        if outcome == "passed":
            passed.add(name)
        else:
            failed.append(name)
    for name in failed:
        if name not in passed:
            add(name)
    for kind, name in PYTEST.findall(text):
        add(name, " (error)" if kind == "ERROR" else "")
    return names


def read_log(gh, repo, job_id):
    path = f"repos/{repo}/actions/jobs/{job_id}/logs"
    try:
        return gh(["api", path])
    except subprocess.CalledProcessError as error:
        # Newer gh (the runner's, 2026-11-20 drill) refuses to print a response
        # with terminal escape sequences, and every runner log has colour codes.
        if "--allow-escape-sequences" not in (error.stderr or ""):
            raise
        return gh(["api", "--allow-escape-sequences", path])


def job_log(gh, repo, job):
    try:
        return read_log(gh, repo, job["id"]), None
    except (subprocess.CalledProcessError, OSError) as error:
        detail = (getattr(error, "stderr", "") or str(error)).strip().splitlines()
        return None, detail[-1] if detail else "unknown error"


def load_script(name):
    spec = importlib.util.spec_from_file_location(f"_nightly_{name}", ROOT / "scripts/ios" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def shard_plan(spec):
    """(UI tests, deferred unit proofs) that regression shard `spec` runs.

    Computed from this run's checkout exactly as the shard's own UI step does
    (verify.sh -> `ui_tests.py args full` with KRIA_IOS_UI_SHARD=spec). Shard 1
    also runs the unit suite, with the render/export proofs most PRs skip.
    """
    ui = load_script("ui_tests")
    tests = set(ui.shard_tests(ui.expected_tests("full"), spec))
    proofs = set()
    if spec.startswith("1/"):
        proofs = {f"KriaTests/{name}" for name in load_script("render_evidence").TESTS}
    return tests, proofs


def finished(log):
    """Tests and whole classes the log shows finishing, passed or failed."""
    text = TIMESTAMP.sub("", ANSI.sub("", log.lstrip("\ufeff")))
    done = {f"{module}/{cls}/{test}" for module, cls, test, _ in XCTEST.findall(text)}
    return done | {f"KriaTests/{cls}" for cls in SUITE.findall(text)}


def unfinished_tests(job, log, named=()):
    """(names, owned, error) for a red regression shard, None for any other job."""
    match = NATIVE_SHARD.match(job["name"])
    if not match:
        return None
    try:
        tests, proofs = shard_plan(match.group(1))
    except Exception as error:  # the alert must still name the red jobs
        return [], 0, f"{type(error).__name__}: {error}"
    done = finished(log or "") | {name.split(" (", 1)[0] for name in named}
    return sorted(tests - done) + sorted(proofs - done), len(tests) + len(proofs), None


def issue_title(workflow, branch, default_branch):
    title = f"Nightly {workflow} run is red"
    return title if branch == default_branch else f"{title} (branch {branch})"


def describe_run(run, repo):
    started = datetime.strptime(run["run_started_at"], "%Y-%m-%dT%H:%M:%SZ")
    sha = run["head_sha"]
    return (
        f"the scheduled **{run['name']}** run that started "
        f"{started:%Y-%m-%d %H:%M} UTC on `{run['head_branch']}` at commit "
        f"[`{sha[:9]}`](https://github.com/{repo}/commit/{sha}) "
        f"([run]({run['html_url']}), attempt {run['run_attempt']})"
    )


def failed_step(job):
    for step in job.get("steps") or ():
        if step.get("conclusion") not in GREEN | {None}:
            return step["name"]
    return None


def report(run, repo, red, unfinished, tests, left=None, cap=MAX_TESTS_PER_JOB):
    lines = [f"Red: {describe_run(run, repo)}.", ""]
    for job in red:
        step = failed_step(job)
        at = f' at "{step}"' if step else ""
        lines.append(f"- [`{job['name']}`]({job['html_url']}): {job['conclusion']}{at}")
        names, error = tests.get(job["id"], ([], None))
        if error:
            lines.append(f"  - log could not be read ({error})")
        for name in names[:cap]:
            lines.append(f"  - `{name}`")
        if len(names) > cap:
            lines.append(f"  - … and {len(names) - cap} more in the job log")
        not_done, owned, plan_error = (left or {}).get(job["id"]) or ([], 0, None)
        if plan_error:
            lines.append(f"  - could not list the tests this shard owns ({plan_error})")
        elif not_done:
            lines.append(
                f"  - {len(not_done)} of the {owned} tests this shard owns did not finish "
                "(never started, or cut off):"
            )
            for name in not_done[:cap]:
                lines.append(f"    - `{name}` (did not finish)")
            if len(not_done) > cap:
                lines.append(
                    f"    - … and {len(not_done) - cap} more: the `nightly-alert` job's summary lists them all"
                )
    for job in red[MAX_LOGS:]:
        lines.append(f"  - (log of `{job['name']}` not read: only the first {MAX_LOGS} red jobs are read)")
    for job in unfinished:
        lines.append(
            f"- `{job['name']}`: had not finished when this check ran "
            "(add it to the `nightly-alert` job's `needs`)"
        )
    lines += [
        "",
        "Each red scheduled run adds a comment here; the next green one closes "
        f"this issue. What to do: https://github.com/{repo}/blob/main/{RUNBOOK}",
    ]
    body = "\n".join(lines)
    if len(body) > MAX_BODY:
        if cap > 3:
            return report(run, repo, red, unfinished, tests, left, cap=3)
        body = body[: MAX_BODY - 40] + "\n\n… (cut to fit GitHub's limit)"
    return body


def left_summary(red, left):
    """Every unfinished test by name, for the job summary (no length cap)."""
    parts = []
    for job in red:
        not_done, owned, _ = left.get(job["id"]) or ([], 0, None)
        if not_done:
            parts.append(f"\n### `{job['name']}`: {len(not_done)} of {owned} tests did not finish\n")
            parts += [f"- `{name}`" for name in not_done]
    return "\n".join(parts) + ("\n" if parts else "")


def main(argv, env=os.environ, gh=run_gh):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print, change nothing")
    parser.add_argument("--run-id", help="default: GITHUB_RUN_ID")
    parser.add_argument("--attempt", help="default: GITHUB_RUN_ATTEMPT, else the run's latest")
    args = parser.parse_args(argv)

    repo = env["GITHUB_REPOSITORY"]
    run_id = args.run_id or env["GITHUB_RUN_ID"]
    run = api(gh, f"repos/{repo}/actions/runs/{run_id}")
    # A re-run of an older night must not close or comment on the issue that a
    # newer night already reported: only the newest run of this kind speaks.
    # (--run-id previews any finished run, so it skips this.)
    query = urllib.parse.urlencode({"event": run["event"], "branch": run["head_branch"], "per_page": 1})
    newest = api(gh, f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?{query}")["workflow_runs"]
    if not args.run_id and newest and newest[0]["id"] != int(run_id):
        print(f"Run {run_id} is not the newest {run['event']} run of {run['name']} "
              f"(that is {newest[0]['id']}); it reports nothing.")
        return
    attempt = args.attempt or (None if args.run_id else env.get("GITHUB_RUN_ATTEMPT")) or run["run_attempt"]
    run["run_attempt"] = int(attempt)
    jobs = fetch_jobs(gh, repo, run_id, attempt)
    default_branch = api(gh, f"repos/{repo}")["default_branch"]
    title = issue_title(run["name"], run["head_branch"], default_branch)
    red, unfinished = red_jobs(jobs, env.get("GITHUB_JOB", ""))
    left = {}
    listed = json.loads(
        gh(["issue", "list", "--repo", repo, "--label", LABEL, "--state", "open",
            "--limit", "100", "--json", "number,title"])
    )
    open_issues = sorted(issue["number"] for issue in listed if issue["title"] == title)

    def write(verb, cmd, stdin=None):
        if args.dry_run:
            print(f"[dry run] would {verb}: gh {' '.join(cmd)}")
            if stdin:
                print(stdin)
            return ""
        return gh(cmd, stdin)

    if not red and not unfinished:
        if not open_issues:
            outcome = f"{run['name']} run is green; no open '{title}' issue."
        for number in open_issues:
            comment = f"Green again: {describe_run(run, repo)}. Closing."
            write("close", ["issue", "close", str(number), "--repo", repo, "--comment", comment])
            outcome = f"{run['name']} run is green; closed #{number}."
    else:
        tests = {}
        for job in red[:MAX_LOGS]:
            log, error = job_log(gh, repo, job)
            tests[job["id"]] = (failed_tests(log) if log is not None else [], error)
            plan = unfinished_tests(job, log, tests[job["id"]][0])
            if plan is not None:
                left[job["id"]] = plan
        body = report(run, repo, red, unfinished, tests, left)
        if open_issues:
            number = open_issues[0]
            write("comment", ["issue", "comment", str(number), "--repo", repo, "--body-file", "-"], body)
            outcome = f"{run['name']} run is red; commented on #{number}."
        else:
            write("create the label", ["label", "create", LABEL, "--repo", repo, "--color", "B60205",
                                       "--description", "A scheduled CI or iOS run is red (KRI-1549)", "--force"])
            create = ["issue", "create", "--repo", repo, "--title", title, "--label", LABEL, "--body-file", "-"]
            assignees = env.get("NIGHTLY_ALERT_ASSIGNEES", "").strip(" ,")
            url = None
            if assignees and run["head_branch"] == default_branch:
                try:
                    url = write("open", [*create, "--assignee", assignees], body)
                except subprocess.CalledProcessError as error:
                    print(f"Could not assign {assignees} ({(error.stderr or '').strip()}); opening unassigned.",
                          file=sys.stderr)
            if url is None:
                url = write("open", create, body)
            outcome = f"{run['name']} run is red; opened {url.strip() or title}."
    print(outcome)
    if env.get("GITHUB_STEP_SUMMARY") and not args.dry_run:
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(f"{outcome}\n")
            summary.write(left_summary(red, left))


if __name__ == "__main__":
    main(sys.argv[1:])
