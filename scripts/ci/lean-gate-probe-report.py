#!/usr/bin/env python3
"""Observed Mac-minutes, wall time and queue time of one CI run (the lean-gate #2831 probe).

Reads only the Actions API and job logs (no artifacts):

  python3 -I probe_report.py --repo Kria-AI/kria --run RUN_ID [--attempt N] [--json out.json]

Per macOS job of the attempt: runner, queue time (created -> started; a job that never got a
runner waited created -> completed), run time (started -> completed), conclusion, the test
steps' times, verify.sh's phase timings and how many UI and unit cases finished in its log.
Totals: Mac-minutes (sum of macOS job run times, and rounded up per job as GitHub bills),
Mac wall time (first Mac start -> last Mac end) and the run's wall time (created -> last job end).
"""

import argparse
from datetime import datetime
import json
import math
import re
import subprocess

TIME = "%Y-%m-%dT%H:%M:%SZ"
PHASE = re.compile(r"^(?:\S+Z )?((?:Compilation|Unit execution|UI execution|Simulator readiness)[^:\n]*): (\d+)s \(exit (\d+)\)", re.M)
CASE = re.compile(r"Test Case '-\[(KriaUITests|KriaTests)\.(\w+) (\w+)\]' (passed|failed)")
GROUPS = re.compile(r"KRIA_IOS_UI_GROUPS: (\S+)")


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True, errors="replace").stdout


def api(path):
    return json.loads(gh("api", path))


def when(value):
    return datetime.strptime(value, TIME) if value else None


def minutes(start, end):
    return (end - start).total_seconds() / 60 if start and end else None


def jobs_of(repo, run_id, attempt):
    jobs, page = [], 1
    while True:
        data = api(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}")
        jobs += data["jobs"]
        if len(data["jobs"]) < 100 or len(jobs) >= data["total_count"]:
            return jobs
        page += 1


def log_facts(repo, job_id):
    try:
        text = gh("api", f"repos/{repo}/actions/jobs/{job_id}/logs")
    except subprocess.CalledProcessError as error:
        return {"log": f"unavailable ({(error.stderr or '').strip().splitlines()[-1:]})"}
    cases = {"KriaUITests": set(), "KriaTests": set()}
    for suite, cls, method, _ in CASE.findall(text):
        cases[suite].add(f"{cls}/{method}")
    return {
        "log": "read",
        "phases": [(name, int(seconds), int(code)) for name, seconds, code in PHASE.findall(text)],
        "ui_cases_finished": len(cases["KriaUITests"]),
        "unit_cases_finished": len(cases["KriaTests"]),
        "ui_groups": sorted(set(GROUPS.findall(text)))[:3],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--json")
    args = parser.parse_args()
    run = api(f"repos/{args.repo}/actions/runs/{args.run}")
    attempt = args.attempt or run["run_attempt"]
    jobs = jobs_of(args.repo, args.run, attempt)
    rows, mac_exact, mac_billed, mac_spans = [], 0.0, 0, []
    for job in sorted(jobs, key=lambda j: j.get("started_at") or ""):
        mac = any(label.startswith("macos") for label in job.get("labels") or [])
        created, started, done = when(job.get("created_at")), when(job.get("started_at")), when(job.get("completed_at"))
        ran = minutes(started, done) if job.get("runner_name") else None
        row = {
            "name": job["name"],
            "conclusion": job.get("conclusion") or job.get("status"),
            "mac": mac,
            "runner": job.get("runner_name") or "-",
            # A re-run attempt lists the jobs it kept from an earlier attempt with that attempt's times.
            "attempt": job.get("run_attempt"),
            # A job that never got a runner waited from creation until it was given up.
            "queued_min": minutes(created, started) if job.get("runner_name") else minutes(created, done),
            "ran_min": ran,
            "steps": [
                (step["name"], step.get("conclusion"), minutes(when(step.get("started_at")), when(step.get("completed_at"))))
                for step in job.get("steps") or ()
                if mac and (minutes(when(step.get("started_at")), when(step.get("completed_at"))) or 0) >= 0.5
            ],
        }
        if mac and ran is not None:
            mac_exact += ran
            mac_billed += math.ceil(ran)
            mac_spans.append((started, done))
            row.update(log_facts(args.repo, job["id"]))
        rows.append(row)
    ends = [when(j.get("completed_at")) for j in jobs if j.get("completed_at")]
    result = {
        "run": run["id"], "attempt": attempt, "head_sha": run["head_sha"], "head_branch": run["head_branch"],
        "event": run["event"], "status": run["status"], "conclusion": run.get("conclusion"),
        "mac_minutes": round(mac_exact, 1), "mac_minutes_billed": mac_billed,
        "mac_jobs": sum(1 for r in rows if r["mac"] and r["ran_min"] is not None),
        "mac_wall_min": round(minutes(min(s for s, _ in mac_spans), max(e for _, e in mac_spans)), 1) if mac_spans else None,
        "run_wall_min": round(minutes(when(run["created_at"]), max(ends)), 1) if ends else None,
        "jobs": rows,
    }
    print(f"Run {result['run']} attempt {attempt} ({run['event']} {run['head_branch']} {run['head_sha'][:9]}): "
          f"{run['status']}/{run.get('conclusion')}")
    print(f"Mac-minutes {result['mac_minutes']} (billed {mac_billed}) on {result['mac_jobs']} Mac job(s); "
          f"Mac wall {result['mac_wall_min']} min; run wall {result['run_wall_min']} min")
    for row in rows:
        if not row["mac"]:
            continue
        kept = f" (kept from attempt {row['attempt']})" if row["attempt"] and row["attempt"] != attempt else ""
        queued = (f"queued {row['queued_min']:.1f} min" if row["queued_min"] is not None and row["queued_min"] >= 0
                  else "queue time unknown")
        ran = f"ran {row['ran_min']:.1f} min" if row["ran_min"] is not None else "never got a runner"
        print(f"- {row['name']}{kept}: {row['conclusion']}, {queued}, {ran}, runner {row['runner']}")
        for name, conclusion, length in row["steps"]:
            print(f"    {length:6.1f} min  {conclusion or '-':9s} {name}")
        for name, seconds, code in row.get("phases", ()):
            print(f"    verify.sh {name}: {seconds / 60:.1f} min (exit {code})")
        if "ui_cases_finished" in row:
            print(f"    finished cases: {row['ui_cases_finished']} UI, {row['unit_cases_finished']} unit; "
                  f"UI selection {row['ui_groups'] or '?'}; log {row['log']}")
    if args.json:
        with open(args.json, "w") as out:
            json.dump(result, out, indent=2, default=str)


if __name__ == "__main__":
    main()
