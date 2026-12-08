"""Offline release-history regressions; no Apple or GitHub calls.

Failure modes: workflow SHA differs from binary; successful skipped upload;
failed/partial upload; lost/ambiguous checkout evidence; out-of-order runs;
unknown or divergent commits; empty/truncated history silently permits upload.
"""

import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "upload_provenance.py"
spec = importlib.util.spec_from_file_location("upload_provenance", PATH)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

OLD = "c58b89bbdf54afd8db8bf6dca15bc6eee5e59559"
HEAD = "90067edbc3fc7fd1efb5c591e6f0084045028176"
WORKFLOW = "110e8719" + "0" * 32


def log(sha=OLD, uploaded=True):
    lines = [
        "release\tRun actions/checkout@v4\t2026-10-21T19:58:25Z [command]/opt/homebrew/bin/git log -1 --format=%H",
        f"release\tRun actions/checkout@v4\t2026-10-21T19:58:26Z {sha}",
    ]
    if uploaded:
        lines.append(
            "release\tUpload and distribute to external TestFlight\t2026-10-21T20:10:24Z [20:10:24]: Successfully uploaded the new binary to App Store Connect"
        )
    return "\n".join(lines)


def attempt(id, end, upload="success", archive="success"):
    return {
        "id": id,
        "completedAt": end,
        "steps": [
            {"name": p.ARCHIVE, "conclusion": archive},
            {"name": p.UPLOAD, "conclusion": upload},
        ],
    }


class ProvenanceReadRetryTests(unittest.TestCase):
    def test_transient_read_recovers_without_losing_stdout(self):
        args = ("gh", "api", "fixture")
        failures = [subprocess.CompletedProcess(args, 1, "", "gh: HTTP 502") for _ in range(2)]
        with patch.object(p.subprocess, "run", side_effect=[*failures, subprocess.CompletedProcess(args, 0, "receipt", "")]) as run, patch.object(p.time, "sleep"):
            self.assertEqual(p.command(*args), "receipt")
        self.assertEqual(run.call_count, 3)

    def test_not_found_and_non_github_failures_do_not_retry(self):
        for args, message in [
            (("gh", "api", "fixture"), "gh: HTTP 404"),
            (("git", "merge-base", "fixture"), "connection reset"),
        ]:
            with self.subTest(args=args), patch.object(p.subprocess, "run", return_value=subprocess.CompletedProcess(args, 1, "", message)) as run, patch.object(p.sys, "stderr"):
                with self.assertRaises(subprocess.CalledProcessError):
                    p.command(*args)
                run.assert_called_once()

    def test_persistent_502_fails_closed_after_three_reads(self):
        args = ("gh", "api", "fixture")
        failure = subprocess.CompletedProcess(args, 1, "", "gh: HTTP 502")
        with patch.object(p.subprocess, "run", return_value=failure) as run, patch.object(p.time, "sleep"), patch.object(p.sys, "stderr"):
            with self.assertRaises(subprocess.CalledProcessError):
                p.command(*args)
        self.assertEqual(run.call_count, 3)


class ProvenanceTests(unittest.TestCase):
    def test_failed_read_is_not_an_upload_only_with_complete_fastlane_evidence(self):
        failed = attempt(2, "b", upload="failure")
        prefix = f"release\t{p.UPLOAD}\t2026-12-08T15:03:02Z "

        def evidence(reads=1):
            actions = ["default_platform", "app_store_connect_api_key"] + [
                "app_store_build_number"
            ] * reads
            lines = [
                *(f"[15:02:47]: --- Step: {name} ---" for name in actions),
                "[15:03:02]: Server error got 500",
                "| fastlane summary |",
                "| 1 | default_platform | 0 |",
                "| 2 | app_store_connect_api_key | 0 |",
                *(["| 💥 | \x1b[31mapp_store_build_number\x1b[0m | 15 |"] * reads),
                "[15:03:02]: fastlane finished with errors",
                "##[error]Process completed with exit code 1.",
            ]
            return log(uploaded=False) + "\n" + "\n".join(prefix + line for line in lines)

        for reads in (1, 3):
            history = {1: log(), 2: evidence(reads)}
            self.assertEqual(p.latest_source([attempt(1, "a"), failed], history.get), OLD)
        proof = evidence()
        for bad in (
            proof.split("\n", 2)[2],
            proof.rsplit("\n", 1)[0],
            proof.replace("💥", "3"),
            proof.replace("fastlane finished with errors", "finished"),
            proof.replace("fastlane summary", "summary"),
            proof.replace("app_store_build_number ---", "upload_to_testflight ---"),
            proof + "\n" + prefix + "[15:03:02]: --- Step: upload_to_testflight ---",
            proof + "\n" + prefix + "| 4 | upload_to_testflight | 10 |",
            proof + "\n" + log(HEAD, uploaded=False),
            proof + "\n" + proof,
        ):
            with self.subTest(bad=bad), self.assertRaises(p.ProvenanceError):
                p.uploaded_source(failed, bad)
        for outcome in ("success", "cancelled", "timed_out"):
            with self.assertRaises(p.ProvenanceError):
                p.uploaded_source(attempt(2, "b", upload=outcome), proof)
        # A transfer receipt still protects the checked-out source.
        self.assertEqual(p.uploaded_source(failed, proof + "\n" + log()), OLD)

    def test_reruns_preserve_previous_attempts_including_current_run(self):
        runs = [
            {"databaseId": 1, "status": "completed", "attempt": 2},
            {"databaseId": 2, "status": "in_progress", "attempt": 2},
            {"databaseId": 3, "status": "queued", "attempt": 1},
        ]
        self.assertEqual(p.history_attempts(runs, "2"), [(1, 1), (1, 2), (2, 1)])
        with self.assertRaises(p.ProvenanceError):
            p.history_attempts(runs, "99")

    def test_legacy_unknown_step_requires_runner_command_boundaries(self):
        evidence = (
            log()
            .replace("Run actions/checkout@v4", "UNKNOWN STEP")
            .replace(p.UPLOAD, "UNKNOWN STEP")
        )
        with self.assertRaises(p.ProvenanceError):
            p.latest_source([attempt(1, "a")], lambda _: evidence)
        lines = evidence.splitlines()
        lines.insert(
            0,
            "release\tUNKNOWN STEP\t2026-10-21T19:58:24Z ##[group]Run actions/checkout@v4",
        )
        lines.insert(
            3,
            "release\tUNKNOWN STEP\t2026-10-21T20:00:00Z ##[group]Run BUNDLE_GEMFILE=fastlane/Gemfile bundle _2.7.2_ exec fastlane ios testflight",
        )
        self.assertEqual(
            p.latest_source([attempt(1, "a")], lambda _: "\n".join(lines)), OLD
        )

    def test_unallocated_runner_requires_complete_raw_assignment_metadata(self):
        # Raw Actions metadata for 39443830702/1. GitHub's check annotation
        # independently confirms no hosted runner ever acquired this job.
        job = {
            "status": "completed",
            "conclusion": "cancelled",
            "runner_id": 0,
            "runner_name": "",
            "runner_group_id": 0,
            "runner_group_name": "",
            "steps": [],
        }
        self.assertTrue(p.never_executed(job))
        for key, value in [
            ("runner_id", 42),
            ("runner_name", "runner"),
            ("runner_group_id", 1),
            ("runner_group_name", "hosted"),
            ("steps", [{"name": p.UPLOAD}]),
            ("conclusion", "success"),
            ("status", "in_progress"),
        ]:
            with self.subTest(key=key):
                self.assertFalse(p.never_executed(dict(job, **{key: value})))
        for key in job:
            with self.subTest(missing=key):
                self.assertFalse(
                    p.never_executed({k: v for k, v in job.items() if k != key})
                )

    def test_a_job_cut_off_before_upload_requires_complete_step_records(self):
        # Raw Actions metadata for 45030190568/1 (job 137231874902). The repository
        # transfer ended the job 35 s into an archive that takes about 24 minutes,
        # and its log was never stored. Step records are all that is left.
        archive = {
            "name": p.ARCHIVE,
            "status": "in_progress",
            "conclusion": None,
            "started_at": "2026-11-22T14:02:07Z",
            "completed_at": None,
        }
        upload = {
            "name": p.UPLOAD,
            "status": "pending",
            "conclusion": None,
            "started_at": None,
            "completed_at": None,
        }
        job = {"status": "completed", "conclusion": "cancelled", "steps": [archive, upload]}
        self.assertTrue(p.cut_off_before_upload(job))
        not_reached = dict(archive, status="pending", started_at=None)
        self.assertTrue(p.cut_off_before_upload(dict(job, steps=[not_reached, upload])))

        def with_steps(a=archive, u=upload):
            return dict(job, steps=[a, u])

        unknown = {
            "upload running": with_steps(u=dict(upload, status="in_progress")),
            "upload has a start": with_steps(u=dict(upload, started_at="2026-11-22T14:26:00Z")),
            "upload has an end": with_steps(u=dict(upload, completed_at="2026-11-22T14:30:00Z")),
            "upload cancelled": with_steps(u=dict(upload, conclusion="cancelled")),
            "upload skipped": with_steps(u=dict(upload, conclusion="skipped")),
            "upload succeeded": with_steps(u=dict(upload, status="completed", conclusion="success")),
            "archive finished": with_steps(a=dict(archive, status="completed", conclusion="success")),
            "archive has an end": with_steps(a=dict(archive, completed_at="2026-11-22T14:26:00Z")),
            "job failed": dict(job, conclusion="failure"),
            "job still running": dict(job, status="in_progress"),
            "two upload steps": dict(job, steps=[archive, upload, upload]),
            "two archive steps": dict(job, steps=[archive, archive, upload]),
            "no upload step": dict(job, steps=[archive]),
            "no archive step": dict(job, steps=[upload]),
            "no steps": dict(job, steps=[]),
            "steps are not a list": dict(job, steps=None),
        }
        for name, changed in unknown.items():
            with self.subTest(name):
                self.assertFalse(p.cut_off_before_upload(changed))
        for key in job:
            with self.subTest(missing=key):
                self.assertFalse(
                    p.cut_off_before_upload({k: v for k, v in job.items() if k != key})
                )
        for key in ("status", "conclusion", "started_at", "completed_at"):
            with self.subTest(upload_missing=key):
                partial = {k: v for k, v in upload.items() if k != key}
                self.assertFalse(p.cut_off_before_upload(with_steps(u=partial)))
        for key in ("conclusion", "completed_at"):
            with self.subTest(archive_missing=key):
                partial = {k: v for k, v in archive.items() if k != key}
                self.assertFalse(p.cut_off_before_upload(with_steps(a=partial)))

    def test_reconciled_attempt_is_left_out_only_on_an_exact_match(self):
        # The step records cut_off_before_upload() reads for 45030190568/1 were
        # later lost, so that one attempt is recorded in the repo. Failure modes:
        # a different job, attempt or run, or a job that is not cancelled, must
        # keep blocking; an empty step list alone proves nothing.
        job = {"databaseId": 137231874902, "conclusion": "cancelled", "steps": []}
        self.assertTrue(p.reconciled_no_upload(45030190568, 1, job))
        for name, args in {
            "other job": (45030190568, 1, dict(job, databaseId=137231874903)),
            "other attempt": (45030190568, 2, job),
            "other run": (45030190569, 1, job),
            "job failed": (45030190568, 1, dict(job, conclusion="failure")),
            "job succeeded": (45030190568, 1, dict(job, conclusion="success")),
            "job running": (45030190568, 1, dict(job, conclusion=None)),
            "job id absent": (
                45030190568,
                1,
                {k: v for k, v in job.items() if k != "databaseId"},
            ),
        }.items():
            with self.subTest(name):
                self.assertFalse(p.reconciled_no_upload(*args))
        # Run ids from `gh run list` are ints, never strings.
        self.assertFalse(p.reconciled_no_upload("45030190568", 1, job))

    def test_transfer_receipt_requires_complete_fastlane_runtime_message(self):
        marker = "Successfully uploaded the new binary to App Store Connect"
        for text in ["release notes mention " + marker, marker + " (example only)"]:
            with self.subTest(text=text), self.assertRaises(p.ProvenanceError):
                p.latest_source(
                    [attempt(1, "a")], lambda _: log().replace(marker, text)
                )
        # GitHub stores Fastlane's terminal escapes both literally and as ^[.
        for start, end in [("\x1b[32m", "\x1b[0m"), ("^[[32m", "^[[0m")]:
            with self.subTest(start=start):
                self.assertEqual(
                    p.latest_source(
                        [attempt(1, "a")],
                        lambda _: log().replace(marker, start + marker + end),
                    ),
                    OLD,
                )

    def test_incident_uses_checkout_source_not_workflow_head(self):
        a = attempt(39666180034, "2026-10-21T20:14:00Z")
        a["headSha"] = WORKFLOW
        self.assertEqual(p.latest_source([a], lambda _: log()), OLD)

    def test_successful_workflow_with_skipped_upload_is_not_evidence(self):
        attempts = [attempt(2, "b", "skipped", "skipped"), attempt(1, "a")]
        self.assertEqual(p.latest_source(attempts, lambda _: log()), OLD)

    def test_fastlane_duplicate_success_does_not_claim_new_source(self):
        logs = {
            1: log(),
            2: log(HEAD, False)
            + "\nrelease\t"
            + p.UPLOAD
            + "\t2026-10-21T20:20:00Z [20:20:00]: TestFlight already has build 1671 for 0.1.0; skipping duplicate upload 1670.",
        }
        self.assertEqual(
            p.latest_source([attempt(2, "b"), attempt(1, "a")], logs.__getitem__), OLD
        )

    def test_execution_order_wins_over_run_id(self):
        self.assertEqual(
            p.latest_source(
                [attempt(99, "a"), attempt(10, "b")],
                lambda id: log(HEAD if id == 10 else OLD),
            ),
            HEAD,
        )

    def test_missing_or_ambiguous_provenance_blocks(self):
        for evidence in ["", log(uploaded=False), log() + "\n" + log(HEAD)]:
            with self.subTest(evidence=evidence), self.assertRaises(p.ProvenanceError):
                p.latest_source([attempt(1, "a")], lambda _: evidence)

    def test_partial_failed_upload_with_confirmed_transfer_still_protects_source(self):
        self.assertEqual(
            p.latest_source([attempt(1, "a", "failure")], lambda _: log()), OLD
        )

    def test_failed_upload_without_transfer_evidence_blocks(self):
        with self.assertRaises(p.ProvenanceError):
            p.latest_source([attempt(2, "b", "failure"), attempt(1, "a")], lambda _: "")

    def test_no_verified_upload_blocks_including_history_limit(self):
        with self.assertRaises(p.ProvenanceError):
            p.latest_source([], lambda _: "")

    def test_archive_must_have_succeeded(self):
        with self.assertRaises(p.ProvenanceError):
            p.latest_source([attempt(1, "a", archive="failure")], lambda _: log())

    def test_real_git_ancestry_duplicate_older_newer_and_unverifiable(self):
        with tempfile.TemporaryDirectory() as repo:

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", repo, *args], text=True
                ).strip()

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")
            git("commit", "--allow-empty", "-qm", "old")
            old = git("rev-parse", "HEAD")
            git("commit", "--allow-empty", "-qm", "new")
            new = git("rev-parse", "HEAD")
            self.assertEqual(p.compare_source(new, old, new, repo), "base")
            self.assertEqual(p.compare_source(old, new, new, repo), "superseded")
            self.assertEqual(p.compare_source(new, new, new, repo), "superseded")
            for source in ["f" * 40, "main", ""]:
                with self.subTest(source=source), self.assertRaises(p.ProvenanceError):
                    p.compare_source(new, source, new, repo)
            git("checkout", "--orphan", "other")
            git("commit", "--allow-empty", "-qm", "divergent")
            with self.assertRaises(p.ProvenanceError):
                p.compare_source(new, git("rev-parse", "HEAD"), new, repo)


if __name__ == "__main__":
    unittest.main()
