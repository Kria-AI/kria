#!/usr/bin/env python3
"""Keep one issue open while pull request checks take longer than the goal.

Goal: 9 in 10 PR runs of `CI` finish their required checks within 20 minutes of
being created, or 30 when the iPhone job runs, waiting for a machine included. pr-check-time.yml runs this once
a day over the newest finished PR runs of the last 7 days. While the goal is
missed, one issue labelled `slow-pr-checks` is open and its text is rewritten in
place; when the goal is met again it is closed. No PR is ever blocked.

A re-run is judged by its first attempt, so the hours before somebody pressed
re-run never count. A cancelled (superseded) run is left out.
Contract and failure modes: scripts/ci/test_pr_check_time.py.

usage: pr-check-time.py [--dry-run] [--repo OWNER/NAME] [--days N] [--runs N]
                        [--limit MINUTES] [--mac-limit MINUTES]
"""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

SPEC = importlib.util.spec_from_file_location(
    "ci_baseline", Path(__file__).resolve().with_name("ci-baseline.py")
)
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)

LIMIT = 20  # minutes, for a run that used no Mac
MAC_LIMIT = 30  # minutes, for a run with the iPhone job
GOAL = 90  # percent of runs within their limit
MIN_RUNS = 10  # fewer say nothing about 9 in 10
TITLE = "PR checks take longer than the goal"
LABEL = "slow-pr-checks"
RUNBOOK = "docs/runbooks/change-based-ci.md#when-pr-checks-get-slow"
# Jobs that only wait for the others, so they are never what a run waited for.
GATES = {*baseline.REQUIRED_CHECKS, "journey"}


def read_api(path):
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def write_api(method, path, body):
    result = subprocess.run(
        ["gh", "api", "--method", method, path, "--input", "-"],
        input=json.dumps(body), capture_output=True, text=True, check=True,
    )
    return json.loads(result.stdout)


def minutes(start, end):
    return round(max(0, baseline.seconds_between(start, end)) / 60, 1)


def measure_run(run, jobs):
    """Minutes from the run's creation to its last required check, and what it
    waited for. None when nobody could have waited for a result."""
    if run["conclusion"] not in ("success", "failure"):
        return None
    total = baseline.run_required_minutes({"run_started_at": run["created_at"]}, jobs)
    if total is None:
        return None
    worked = [
        job for job in jobs
        if job["name"] not in GATES
        and job.get("conclusion") != "skipped"
        and job.get("started_at") and job.get("completed_at")
    ]
    if not worked:
        return None
    last = max(worked, key=lambda job: baseline.parse(job["completed_at"]))
    return {
        "url": run["html_url"],
        "id": run["id"],
        "minutes": total,
        "mac": any(baseline.is_mac(job) for job in worked),
        "last_job": last["name"],
        "last_wait": minutes(last.get("created_at") or last["started_at"], last["started_at"]),
        "last_run": minutes(last["started_at"], last["completed_at"]),
    }


def first_attempts(read, repo, days, limit):
    """The newest `limit` runs not superseded on their first attempt, with jobs."""
    since = baseline.iso(datetime.now(timezone.utc) - timedelta(days=days))
    runs = []
    for page in range(1, 11):
        batch = read(
            f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&status=completed"
            f"&created=%3E%3D{since}&per_page=100&page={page}"
        )["workflow_runs"]
        for run in batch:
            if (run.get("run_attempt") or 1) > 1:
                first = read(f"repos/{repo}/actions/runs/{run['id']}/attempts/1")
                run = run | {"conclusion": first["conclusion"]}
            if run["conclusion"] in ("success", "failure"):
                runs.append(run)
            if len(runs) == limit:
                break
        if len(batch) < 100 or len(runs) == limit:
            break

    def jobs_for(run):
        found, page = [], 1
        while True:
            batch = read(
                f"repos/{repo}/actions/runs/{run['id']}/attempts/1/jobs?per_page=100&page={page}"
            )["jobs"]
            found += batch
            if len(batch) < 100:
                return run, found
            page += 1

    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(jobs_for, runs))


def summary(rows, limit, mac_limit):
    rows = [row | {"over": row["minutes"] > (mac_limit if row["mac"] else limit)} for row in rows]
    return {
        "rows": rows,
        "within": sum(not row["over"] for row in rows),
        "limit": limit,
        "mac_limit": mac_limit,
    }


def goal_met(result):
    return result["within"] * 100 >= GOAL * len(result["rows"])


def report(result, repo, days):
    rows, over = result["rows"], [row for row in result["rows"] if row["over"]]
    lines = [
        f"**{result['within']} of {len(rows)}** pull request runs finished their required"
        f" checks in time. The goal is {GOAL}%. This covers the newest finished `CI` runs of"
        f" the last {days} days and includes the time spent waiting for a machine.",
        "",
        "| Runs | Limit (min) | Count | In time | Median (min) | 9 in 10 within (min) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for label, mac, limit in (
        ("With the iPhone job", True, result["mac_limit"]),
        ("Without it", False, result["limit"]),
    ):
        group = [row for row in rows if row["mac"] == mac]
        if group:
            times = [row["minutes"] for row in group]
            lines.append(
                f"| {label} | {limit} | {len(group)} | {sum(not row['over'] for row in group)}"
                f" | {baseline.percentile(times, 50)} | {baseline.percentile(times, 90)} |"
            )
    if over:
        waited = defaultdict(list)
        for row in over:
            waited[row["last_job"]].append(row)
        lines += [
            "", "What the slow runs were waiting for (the job that finished last):", "",
            "| Job | Slow runs | Median wait for a machine (min) | Median run time (min) |",
            "| --- | --- | --- | --- |",
        ]
        for name, group in sorted(waited.items(), key=lambda item: (-len(item[1]), item[0])):
            lines.append(
                f"| `{name}` | {len(group)}"
                f" | {baseline.percentile([row['last_wait'] for row in group], 50)}"
                f" | {baseline.percentile([row['last_run'] for row in group], 50)} |"
            )
        lines += ["", "Slowest runs:", ""]
        for row in sorted(over, key=lambda row: -row["minutes"])[:5]:
            lines.append(f"- [{row['id']}]({row['url']}): {row['minutes']} min")
    lines += ["", f"What to do: https://github.com/{repo}/blob/main/{RUNBOOK}"]
    return "\n".join(lines)


def main(argv, env=os.environ, read=read_api, write=write_api):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print, change nothing")
    parser.add_argument("--repo", default=env.get("GITHUB_REPOSITORY"))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--runs", type=int, default=100, help="newest runs to read, at most")
    parser.add_argument("--limit", type=float, default=LIMIT)
    parser.add_argument("--mac-limit", type=float, default=MAC_LIMIT)
    args = parser.parse_args(argv)
    repo = args.repo or baseline.origin_repo()

    measured = [measure_run(*pair) for pair in first_attempts(read, repo, args.days, args.runs)]
    result = summary([row for row in measured if row], args.limit, args.mac_limit)
    text = report(result, repo, args.days)
    print(text)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    if len(result["rows"]) < MIN_RUNS:
        print(f"\nOnly {len(result['rows'])} runs, too few to judge. Nothing changed.")
        return
    if args.dry_run:
        print(f"\n[dry run] goal {'met' if goal_met(result) else 'missed'}. Nothing changed.")
        return

    found = read(f"repos/{repo}/issues?state=open&labels={LABEL}&per_page=100")
    numbers = sorted(
        item["number"] for item in found
        if item["title"] == TITLE and "pull_request" not in item
    )
    if goal_met(result):
        for number in numbers:
            path = f"repos/{repo}/issues/{number}"
            write("POST", f"{path}/comments", {"body": f"The goal is met again.\n\n{text}"})
            write("PATCH", path, {"state": "closed"})
            print(f"\nGoal met. Closed #{number}.")
    elif numbers:
        write("PATCH", f"repos/{repo}/issues/{numbers[0]}", {"body": text})
        print(f"\nGoal missed. Updated #{numbers[0]}.")
    else:
        # GitHub creates a label it does not know yet.
        opened = write("POST", f"repos/{repo}/issues",
                       {"title": TITLE, "labels": [LABEL], "body": text})
        print(f"\nGoal missed. Opened {opened['html_url']}.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"error: {(error.stderr or str(error)).strip()[:300]}") from error
