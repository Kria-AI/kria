"""Resolve uploaded binary sources from release job evidence, never run headSha.

Read-only GitHub/git operations. Missing evidence fails closed. Legacy releases
are supported by checkout's exact commit output and Fastlane's transfer receipt.
"""

import json
import os
import re
import subprocess
import sys
import time

ARCHIVE = "Archive signed Release IPA"
UPLOAD = "Upload and distribute to external TestFlight"
# The Linux job that decides eligibility and waits for the API deploy; the Mac
# `release` job needs it (KRI-1551).
GATE = "gate"
SHA = re.compile(r"[0-9a-f]{40}")
ANSI = re.compile(r"(?:\x1b|\^\[)\[[0-9;]*m")


class ProvenanceError(RuntimeError):
    pass


TRANSIENT = re.compile(
    r"\bHTTP 5\d{2}\b|error connecting to api\.github\.com|timed out|connection (?:reset|refused)",
    re.IGNORECASE,
)
ATTEMPTS = 3


def command(*args):
    # One GitHub API blip must not fail a release; only 5xx/network errors retry.
    for attempt in range(1, ATTEMPTS + 1):
        result = subprocess.run(args, text=True, capture_output=True)
        if result.returncode == 0:
            return result.stdout
        transient = args[0] == "gh" and TRANSIENT.search(result.stderr or "")
        if not transient or attempt == ATTEMPTS:
            sys.stderr.write(result.stderr or "")
            raise subprocess.CalledProcessError(
                result.returncode, args, result.stdout, result.stderr
            )
        time.sleep(5 * attempt)


def failed_build_lookup(lines):
    """Match a complete Fastlane lane that ended in the read before distribution."""
    events = []
    for line in lines:
        message = re.sub(r"^\[\d{2}:\d{2}:\d{2}\]: ", "", line)
        if match := re.fullmatch(r"--- Step: (.+) ---", message):
            events.append(("step", match[1]))
        elif re.fullmatch(r"\|\s*fastlane summary\s*\|", line):
            events.append("summary")
        elif match := re.fullmatch(r"\|\s*(\d+|💥)\s*\|\s*([^|]+?)\s*\|\s*\d+\s*\|", line):
            events.append(match.groups())
        elif message == "fastlane finished with errors":
            events.append("failed")
        elif line == "##[error]Process completed with exit code 1.":
            events.append("exit")
        elif "upload_to_testflight" in line or "Uploading binary" in line:
            return False

    # Require both the action starts and the terminal summary. A missing
    # transfer receipt alone cannot distinguish a failed lookup from a lost ack.
    for reads in (1, 2, 3):
        if events == [
            ("step", "default_platform"),
            ("step", "app_store_connect_api_key"),
            *([("step", "app_store_build_number")] * reads),
            "summary",
            ("1", "default_platform"),
            ("2", "app_store_connect_api_key"),
            *([("💥", "app_store_build_number")] * reads),
            "failed",
            "exit",
        ]:
            return True
    return False


def uploaded_source(attempt, log):
    steps = {step["name"]: step["conclusion"] for step in attempt["steps"]}
    if steps.get(UPLOAD) == "skipped":
        return None
    if UPLOAD not in steps:
        raise ProvenanceError(f"Run {attempt['id']}: upload step missing")
    if steps.get(ARCHIVE) != "success":
        raise ProvenanceError(f"Run {attempt['id']}: upload without a verified archive")
    checkout = set()
    upload_lines = []
    transferred = False
    duplicate = False
    previous_body = step = ""
    for line in log.splitlines():
        # The original job log has runner timestamps and command boundaries.
        # Only checkout and the pinned Fastlane command can supply evidence.
        body = ANSI.sub("", line).partition(" ")[2].strip()
        if body.startswith("##[group]Run "):
            step = ""
            if re.fullmatch(r"##\[group\]Run actions/checkout@v[0-9]+", body):
                step = body.removeprefix("##[group]")
            elif re.fullmatch(
                r"##\[group\]Run BUNDLE_GEMFILE=fastlane/Gemfile bundle _[0-9.]+_ exec fastlane ios testflight",
                body,
            ):
                step = UPLOAD
        if (
            step.startswith("Run actions/checkout@")
            and previous_body.endswith("git log -1 --format=%H")
            and SHA.fullmatch(body)
        ):
            checkout.add(body)
        if step == UPLOAD:
            upload_lines.append(body)
            transferred |= bool(
                re.fullmatch(
                    r"\[\d{2}:\d{2}:\d{2}\]: Successfully uploaded the new binary to App Store Connect",
                    body,
                )
            )
            duplicate |= bool(
                re.fullmatch(
                    r"\[\d{2}:\d{2}:\d{2}\]: TestFlight already has build \d+ for [^;]+; skipping duplicate upload \d+\.",
                    body,
                )
            )
        previous_body = body
    if duplicate and not transferred and steps[UPLOAD] == "success":
        return None
    if (
        steps[UPLOAD] == "failure"
        and len(steps) == len(attempt["steps"])
        and len(checkout) == 1
        and not transferred
        and not duplicate
        and failed_build_lookup(upload_lines)
    ):
        return None
    if not transferred or duplicate or len(checkout) != 1:
        raise ProvenanceError(
            f"Run {attempt['id']}: missing or ambiguous upload/source evidence"
        )
    return checkout.pop()


def sources(attempts, read_log):
    result = []
    for attempt in sorted(attempts, key=lambda a: a["completedAt"], reverse=True):
        steps = {step["name"]: step["conclusion"] for step in attempt["steps"]}
        if steps.get(UPLOAD) == "skipped":
            continue
        source = uploaded_source(attempt, read_log(attempt["job_id"]))
        if source:
            result.append(source)
    if not result:
        raise ProvenanceError(
            "No verified upload in retained history; reconcile release provenance before retrying"
        )
    return result


def latest_source(attempts, read_log):
    return sources(attempts, read_log)[0]


def ancestor(a, b, repo):
    result = subprocess.run(
        ["git", "-C", repo, "merge-base", "--is-ancestor", a, b], capture_output=True
    )
    if result.returncode not in (0, 1):
        raise ProvenanceError("Cannot verify commit ancestry")
    return result.returncode == 0


def compare_source(head, source, main, repo="."):
    if not SHA.fullmatch(source) or not SHA.fullmatch(head):
        raise ProvenanceError("Source and candidate must be full commit SHAs")
    if not ancestor(source, main, repo) or not ancestor(head, main, repo):
        raise ProvenanceError("Candidate or uploaded source is not on current main")
    if ancestor(head, source, repo):
        return "superseded"
    if ancestor(source, head, repo):
        return "base"
    raise ProvenanceError("Uploaded source and candidate have divergent ancestry")


def history_attempts(runs, current_id):
    result = []
    for run in runs:
        last = int(run["attempt"])
        if last < 1:
            raise ProvenanceError("Invalid release attempt number")
        if str(run["databaseId"]) == current_id or run["status"] in (
            "queued",
            "pending",
            "waiting",
            "requested",
        ):
            last -= 1
        elif run["status"] != "completed":
            raise ProvenanceError(
                "Another release is active; cannot verify serialized history"
            )
        result.extend((run["databaseId"], attempt) for attempt in range(1, last + 1))
    return result


def never_executed(job):
    """Actions records no runner allocation and no executed steps.

    Require every raw assignment field: gh run view omits these fields, so its
    empty steps/cancelled summary alone is insufficient. Missing or conflicting
    metadata remains unknown. The incident's platform acquisition-failure
    annotation independently confirms this no-runner state.
    """
    return (
        job.get("status") == "completed"
        and job.get("conclusion") == "cancelled"
        and job.get("runner_id") == 0
        and job.get("runner_name") == ""
        and job.get("runner_group_id") == 0
        and job.get("runner_group_name") == ""
        and job.get("steps") == []
    )


# Release attempts proven to have uploaded nothing whose proof GitHub no longer
# serves. Key: (run id, attempt, release job id). Add an entry only after
# reading the job's raw record and App Store Connect; never to get past a block.
RECONCILED_NO_UPLOAD = {
    (45030190568, 1, 137231874902): (
        "KRI-1597: the repository transfer ended the job 35 s into the archive "
        "step (about 24 min long); its log was never stored and its step "
        "records are now gone, so cut_off_before_upload() cannot match it"
    ),
}


def reconciled_no_upload(run_id, attempt_number, job):
    """The attempt is on the reviewed no-upload list and its job was cancelled."""
    key = (run_id, attempt_number, job.get("databaseId"))
    return key in RECONCILED_NO_UPLOAD and job.get("conclusion") == "cancelled"


def cut_off_before_upload(job):
    """Actions ended the job before its upload step started.

    Actions keeps step records apart from the log, so they usually remain when
    the log was never stored (a repository transfer ends jobs that way), but not
    always: see RECONCILED_NO_UPLOAD. The upload
    step must have no start, end or result, and the archive it uploads must
    never have finished. A step missing, repeated or in any other state, or a
    job that is not completed and cancelled, remains unknown.
    """
    steps = job.get("steps")
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        return False
    archives = [step for step in steps if step.get("name") == ARCHIVE]
    uploads = [step for step in steps if step.get("name") == UPLOAD]
    if len(archives) != 1 or len(uploads) != 1:
        return False
    archive, upload = archives[0], uploads[0]
    unset = object()
    return (
        job.get("status") == "completed"
        and job.get("conclusion") == "cancelled"
        and upload.get("status") == "pending"
        and all(
            upload.get(key, unset) is None
            for key in ("conclusion", "started_at", "completed_at")
        )
        and all(archive.get(key, unset) is None for key in ("conclusion", "completed_at"))
    )


def unstarted_attempt(run_id, attempt_number, repo):
    """Prove an exact cancelled attempt never created any Actions job."""
    path = f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt_number}"
    attempt = json.loads(command("gh", "api", path))
    jobs = json.loads(command("gh", "api", f"{path}/jobs?per_page=100"))
    return (
        isinstance(attempt, dict)
        and attempt.get("id") == run_id
        and type(attempt.get("run_attempt")) is int
        and attempt["run_attempt"] == attempt_number
        and attempt.get("status") == "completed"
        and attempt.get("conclusion") == "cancelled"
        and attempt.get("path") == ".github/workflows/testflight.yml"
        and attempt.get("head_branch") == "main"
        and isinstance(attempt.get("repository"), dict)
        and attempt["repository"].get("full_name") == repo
        and isinstance(jobs, dict)
        and type(jobs.get("total_count")) is int
        and jobs["total_count"] == 0
        and jobs.get("jobs") == []
    )


def main():
    # Include failed/cancelled workflows: transfer may have succeeded before a
    # distribution failure. Never infer an upload from workflow/step success.
    runs = json.loads(
        command(
            "gh",
            "run",
            "list",
            "--workflow",
            "testflight.yml",
            "--branch",
            "main",
            "--limit",
            "100",
            "--json",
            "databaseId,status,attempt",
        )
    )
    attempts = []
    for run_id, attempt_number in history_attempts(runs, os.environ["GITHUB_RUN_ID"]):
        jobs = json.loads(
            command(
                "gh",
                "run",
                "view",
                str(run_id),
                "--attempt",
                str(attempt_number),
                "--json",
                "jobs",
            )
        )["jobs"]
        if jobs == [] and unstarted_attempt(
            run_id, attempt_number, os.environ["GITHUB_REPOSITORY"]
        ):
            continue
        releases = [job for job in jobs if job["name"] == "release"]
        if len(releases) != 1:
            raise ProvenanceError(
                f"Run {run_id} attempt {attempt_number}: missing or ambiguous release job"
            )
        job = releases[0]
        if job["conclusion"] == "skipped":
            continue
        if reconciled_no_upload(run_id, attempt_number, job):
            continue
        if job["conclusion"] == "cancelled" and job["steps"] == []:
            # `release` needs `gate` and has no always(): it cannot start
            # unless the gate succeeded in this same attempt. Cancelling a run
            # while the gate waits leaves `release` cancelled with no runner
            # and null assignment fields, which never_executed() rightly does
            # not accept. Exactly one gate is required; anything else stays
            # unknown.
            gates = [candidate for candidate in jobs if candidate["name"] == GATE]
            if len(gates) == 1 and gates[0].get("conclusion") in (
                "cancelled",
                "failure",
                "skipped",
                "timed_out",
            ):
                continue
            # Query exact raw Actions metadata using existing actions:read.
            # Never infer no-upload from cancellation or absent logs alone.
            repo = os.environ["GITHUB_REPOSITORY"]
            job_id = str(job["databaseId"])
            detail = json.loads(
                command("gh", "api", f"repos/{repo}/actions/jobs/{job_id}")
            )
            if never_executed(detail):
                continue
        if job["conclusion"] == "cancelled" and any(
            step["name"] == UPLOAD and not step["conclusion"] for step in job["steps"]
        ):
            # The upload step reported no result. Read its exact raw record: the
            # attempt is left out only when that step never started.
            repo = os.environ["GITHUB_REPOSITORY"]
            detail = json.loads(
                command("gh", "api", f"repos/{repo}/actions/jobs/{job['databaseId']}")
            )
            if cut_off_before_upload(detail):
                continue
        attempts.append(
            dict(
                id=(run_id, attempt_number),
                job_id=job["databaseId"],
                completedAt=job["completedAt"],
                steps=job["steps"],
            )
        )
    # gh run view --log can silently truncate before the transfer receipt
    # on long Xcode lines. Use the release job from this exact attempt.
    repo = os.environ["GITHUB_REPOSITORY"]
    # Newer gh versions reject Fastlane's colour codes even in a captured
    # pipe. Opt in only for job logs, which we parse without printing.
    flag = "--allow-escape-sequences"
    log_flags = [flag] if flag in command("gh", "api", "--help") else []
    uploaded = sources(
        attempts,
        lambda job_id: command(
            "gh", "api", f"repos/{repo}/actions/jobs/{job_id}/logs", *log_flags
        ),
    )
    head = os.environ["HEAD_SHA"]
    base = None
    superseded = False
    for source in uploaded:
        relation = compare_source(head, source, "FETCH_HEAD")
        superseded |= relation == "superseded"
        if base is None or ancestor(base, source, "."):
            base = source
    # Both values are validated commit/boolean data, suitable for shell read.
    print(f"{base} {str(superseded).lower()}")


if __name__ == "__main__":
    try:
        main()
    except (
        ProvenanceError,
        subprocess.CalledProcessError,
        KeyError,
        ValueError,
    ) as exc:
        print(
            f"::error::TestFlight provenance verification failed: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)
