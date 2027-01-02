"""nightly-coverage.py shows that every test moved out of PR gating still runs.

The lean PR gate moved two kinds of tests out of pull requests: the UI tests
of a feature group outside smoke and its merge gate (ui_tests.py), and the
slow unit proofs a PR's diff does not touch (render_evidence.py). They are
covered only if the nightly or a manual regression on main really executed
them. A red or cancelled nightly can hide that (#2664, #2794: shards
cancelled, shard 1 stopped at its unit step so its UI tests never started).

The ways the report can lie, written before the code:

  N1  a moved test is called covered although its shard was cancelled, its
      log is gone, or the shard stopped before the test finished: only a
      "passed" or "failed" line in a job log counts, never a run's or a job's
      conclusion, and a test with none in the window fails the report
  N2  the nightly stops running the slow unit proofs (KRIA_IOS_SLOW_PROOFS
      set in ios.yml, shard 1 no longer running unit tests) and the report
      does not notice
  N3  a run of another branch, a push or pull request, a job of another
      workflow lane (repeat-tests), or the same job seen in two attempts is
      counted as nightly coverage

Found in review of #3009 (Tadic, 2026-12-31): summarize() credited a readable
line from any shard, so

  N4  a cancelled or timed-out shard whose partial log is readable and shows
      a test passing makes that test covered: only a shard that completed
      (its job finished green or red and no test step was cancelled) counts
  N5  a test that a completed shard ran and failed is lost among the passes
      or the not-run: it stays a category of its own
  N6  release proof rests on a rolling window of older nights and manual
      dispatches: given a scheduled run id, or a source commit, only that
      run (or the newest scheduled run on main at that commit) counts
"""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/nightly-coverage.py"
SPEC = importlib.util.spec_from_file_location("nightly_coverage", SCRIPT)
coverage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(coverage)
sys.path.insert(0, str(ROOT / "scripts/ios"))
import render_evidence  # noqa: E402

REPO = "owner/repo"
UI_A = "KriaUITests/AlphaUITests/testOne"
UI_B = "KriaUITests/AlphaUITests/testTwo"
UNIT = "KriaTests/SlowTests/testRender"


def line(test, outcome, seconds=1.0):
    bundle, cls, method = test.split("/")
    return (
        f"2026-12-30T01:00:00.0000000Z Test Case '-[{bundle}.{cls} {method}]' "
        f"{outcome} ({seconds:.3f} seconds).\n"
    )


def selected(*tests):
    return "".join(f"2026-12-30T00:59:00.0000000Z -only-testing:{t}\n" for t in tests)


def run(run_id, event="schedule", branch="main", attempt=1, sha=None):
    return {
        "id": run_id,
        "event": event,
        "head_branch": branch,
        "run_attempt": attempt,
        "created_at": f"2026-12-{run_id % 28 + 1:02d}T23:46:00Z",
        "head_sha": sha or f"{run_id:040d}",
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
        "conclusion": "failure",
    }


def job(job_id, name, conclusion="success", attempt=1, steps=None):
    return {
        "id": job_id,
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "run_attempt": attempt,
        "html_url": f"https://github.com/{REPO}/actions/jobs/{job_id}",
        "steps": steps or [],
    }


class FakeGitHub:
    """Serves runs, every attempt's jobs and job logs like `gh api`."""

    def __init__(self, runs, jobs, logs):
        self.runs, self.jobs, self.logs, self.calls = runs, jobs, logs, []

    def __call__(self, args, stdin=None):
        path = next(a for a in args if a.startswith("repos/"))
        self.calls.append(path)
        if "/actions/workflows/" in path:
            return json.dumps({"total_count": len(self.runs), "workflow_runs": self.runs})
        if match := re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)", path):
            return json.dumps(next(r for r in self.runs if r["id"] == int(match[1])))
        if match := re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)/jobs\?.*", path):
            assert "filter=all" in path, path
            jobs = self.jobs.get(int(match[1]), [])
            return json.dumps({"total_count": len(jobs), "jobs": jobs})
        if match := re.fullmatch(rf"repos/{REPO}/actions/jobs/(\d+)/logs", path):
            log = self.logs.get(int(match[1]))
            if log is None:
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 404: Not Found")
            return log
        raise AssertionError(f"unexpected call {path}")


class NightlyCoverageTests(unittest.TestCase):
    MOVED = {UI_A: "creation", UI_B: "creation", UNIT: "slow unit proof"}

    def evidence(self, gh, limit=7):
        runs = coverage.nightly_runs(gh, REPO, limit=limit)
        return coverage.collect(gh, REPO, runs)

    def summary(self, gh, moved=None):
        return coverage.summarize(self.evidence(gh), moved or self.MOVED)

    def test_n1_only_a_finished_test_in_a_job_log_counts(self):
        native = "ios-tests (native, macos-15, 1/5)"
        gh = FakeGitHub(
            [run(10)],
            {10: [job(1, native, "cancelled"), job(2, "ios-tests (native, macos-15, 2/5)")]},
            {
                # Selected, started, never finished: the shard was cancelled.
                1: selected(UI_A) + "Test Case '-[KriaUITests.AlphaUITests testOne]' started.\n",
                2: selected(UI_B) + line(UI_B, "failed") + line(UNIT, "passed", 40),
            },
        )
        result = self.summary(gh)
        self.assertIsNone(result["tests"][UI_A]["last"])
        self.assertEqual(result["tests"][UI_B]["last"]["outcome"], "failed")
        self.assertEqual(result["tests"][UNIT]["last"]["outcome"], "passed")
        self.assertEqual(result["not_executed"], [UI_A])
        self.assertEqual(result["runs"][0]["selected_not_executed"], [UI_A])
        self.assertFalse(result["covered"])

    def test_n1_a_cancelled_shard_without_a_log_is_named_not_green(self):
        gh = FakeGitHub(
            [run(11)],
            {
                11: [
                    job(3, "ios-tests (native, macos-15, 1/5)", "success"),
                    job(4, "ios-tests (native, macos-15, 3/5)", "cancelled"),
                ]
            },
            {3: line(UI_A, "passed") + line(UNIT, "passed", 40)},
        )
        result = self.summary(gh)
        self.assertEqual(result["not_executed"], [UI_B])
        shards = result["runs"][0]["shards"]
        self.assertEqual(
            [(s["name"], s["log"]) for s in shards if s["conclusion"] != "success"],
            [("ios-tests (native, macos-15, 3/5)", "unavailable")],
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = coverage.main(["--repo", REPO, "--runs", "7"], gh=gh, moved=self.MOVED)
        self.assertEqual(code, 1)
        self.assertIn("NOT EXECUTED", out.getvalue())
        self.assertIn(UI_B, out.getvalue())
        self.assertIn("cancelled", out.getvalue())

    def test_n1_a_window_with_no_nightly_is_not_green(self):
        gh = FakeGitHub([], {}, {})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(coverage.main(["--repo", REPO], gh=gh, moved=self.MOVED), 1)

    def test_n1_an_earlier_night_covers_a_test_a_later_cancel_missed(self):
        gh = FakeGitHub(
            [run(21), run(20)],
            {
                21: [job(5, "ios-tests (native, macos-15, 1/5)", "cancelled")],
                20: [job(6, "ios-tests (native, macos-15, 1/5)")],
            },
            {6: line(UI_A, "passed") + line(UI_B, "passed") + line(UNIT, "passed", 40)},
        )
        result = self.summary(gh)
        self.assertTrue(result["covered"])
        self.assertEqual(result["tests"][UI_A]["last"]["run"], 20)
        self.assertEqual(result["runs"][0]["executed"], 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = coverage.main(["--repo", REPO], gh=gh, moved=self.MOVED)
        self.assertEqual(code, 0)
        self.assertIn("run 21", out.getvalue())

    def test_n1_a_flaky_pass_counts_as_passed(self):
        log = line(UI_A, "failed") + line(UI_A, "passed")
        self.assertEqual(coverage.outcomes(log), {UI_A: "passed"})
        self.assertEqual(coverage.outcomes(line(UI_A, "failed")), {UI_A: "failed"})
        # Runner logs carry a byte-order mark and colour codes.
        self.assertEqual(
            coverage.outcomes("\ufeff\x1b[36;1m" + line(UNIT, "passed")), {UNIT: "passed"}
        )

    def test_n2_the_nightly_runs_every_slow_unit_proof(self):
        workflow = (ROOT / ".github/workflows/ios.yml").read_text()
        self.assertNotIn("KRIA_IOS_SLOW_PROOFS", workflow)
        self.assertNotIn("KRIA_IOS_SKIP_RENDER_EVIDENCE", workflow)
        self.assertIn(
            "KRIA_IOS_UNIT_TESTS: ${{ (!matrix.shard || startsWith(matrix.shard, '1/')) && '1' || '0' }}",
            workflow,
        )
        # verify.sh skips nothing when the variable is unset.
        self.assertEqual(render_evidence.skip_args("all"), [])
        moved = coverage.moved_tests()
        units = {t for t, where in moved.items() if t.startswith("KriaTests/")}
        self.assertEqual(
            units,
            {f"KriaTests/{t}" for t in render_evidence.listed()}
            - {f"KriaTests/{t}" for t in render_evidence.CRITICAL},
        )

    def test_n2_moved_ui_tests_are_the_groups_outside_smoke_and_gate(self):
        sys.path.insert(0, str(ROOT / "scripts/ios"))
        import ui_tests

        data = ui_tests.manifest()
        moved = coverage.moved_tests()
        ui_moved = {t for t in moved if t.startswith("KriaUITests/")}
        expected = set()
        for group in ui_tests.FEATURES:
            expected |= (
                set(data["groups"][group] + data["also"][group])
                - set(data["groups"]["smoke"])
                - set(data["gate"][group])
            )
        self.assertEqual(ui_moved, expected)
        self.assertLessEqual(ui_moved, ui_tests.expected_tests("full"))

    def test_n3_only_main_schedule_and_manual_regressions_count(self):
        native = "ios-tests (native, macos-15, 1/5)"
        gh = FakeGitHub(
            [
                run(30, event="push"),
                run(31, event="pull_request"),
                run(32, branch="claude/scratch"),
                run(33, event="workflow_dispatch", branch="claude/scratch"),
                run(34),
            ],
            {
                30: [job(7, "ios-tests (native, macos-15)")],
                31: [job(8, native)],
                32: [job(9, native)],
                33: [job(10, native)],
                34: [job(11, "repeat-tests (1)"), job(12, native, "cancelled")],
            },
            {n: line(UI_A, "passed") + line(UNIT, "passed", 40) for n in (7, 8, 9, 10, 11)},
        )
        runs = coverage.nightly_runs(gh, REPO)
        self.assertEqual([r["id"] for r in runs], [34])
        result = self.summary(gh)
        self.assertEqual(result["not_executed"], sorted(self.MOVED))
        # The repeat-tests job's log is never read; nor are other branches'.
        for job_id in (7, 8, 9, 10, 11):
            self.assertNotIn(f"repos/{REPO}/actions/jobs/{job_id}/logs", gh.calls)

    def test_n3_a_job_carried_into_a_later_attempt_is_read_once(self):
        native = "ios-tests (native, macos-15, 2/5)"
        again = job(13, native, attempt=2)
        gh = FakeGitHub(
            [run(40, attempt=2)],
            {40: [job(13, native, attempt=1), again, job(14, "ios-tests (native, macos-15, 5/5)", attempt=2)]},
            {13: line(UI_A, "passed"), 14: line(UI_B, "passed") + line(UNIT, "passed", 40)},
        )
        evidence = self.evidence(gh)
        self.assertEqual([s["id"] for s in evidence[0]["shards"]], [13, 14])
        self.assertEqual(gh.calls.count(f"repos/{REPO}/actions/jobs/13/logs"), 1)
        self.assertEqual({s["attempt"] for s in evidence[0]["shards"]}, {1, 2})
        self.assertTrue(coverage.summarize(evidence, self.MOVED)["covered"])

    # N4 -----------------------------------------------------------------

    def test_n4_a_readable_pass_in_an_unfinished_shard_never_covers(self):
        everything = line(UI_A, "passed") + line(UI_B, "passed") + line(UNIT, "passed", 40)
        ui_step = "Native UI tests (reuse compiled build)"
        for name, shard in {
            "cancelled": job(15, "ios-tests (native, macos-15, 1/5)", "cancelled"),
            "timed out in its UI step": job(
                15, "ios-tests (native, macos-15, 1/5)", "failure",
                steps=[{"name": ui_step, "conclusion": "cancelled"}],
            ),
            "still running": {**job(15, "ios-tests (native, macos-15, 1/5)", None), "status": "in_progress"},
        }.items():
            with self.subTest(shard=name):
                gh = FakeGitHub([run(50)], {50: [shard]}, {15: everything})
                result = self.summary(gh)
                self.assertFalse(result["covered"])
                self.assertEqual(result["not_executed"], sorted(self.MOVED))
                self.assertEqual(result["unfinished_only"], sorted(self.MOVED))
                self.assertEqual(result["runs"][0]["executed"], 0)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(coverage.main(["--repo", REPO], gh=gh, moved=self.MOVED), 1)
                self.assertIn("did not complete", out.getvalue())

    # N5 -----------------------------------------------------------------

    def test_n5_a_failure_in_a_completed_shard_is_its_own_category(self):
        gh = FakeGitHub(
            [run(55)],
            {55: [job(17, "ios-tests (native, macos-15, 1/5)", "failure"), job(18, "ios-tests (native, macos-15, 2/5)", "cancelled")]},
            {
                17: line(UI_A, "passed") + line(UI_B, "failed") + line(UNIT, "passed", 40),
                # The cancelled shard's pass of UI_B must not hide the completed failure.
                18: line(UI_B, "passed"),
            },
        )
        result = self.summary(gh)
        self.assertEqual(result["failed"], [UI_B])
        self.assertEqual(result["passed"], sorted([UI_A, UNIT]))
        self.assertEqual(result["not_executed"], [])
        self.assertEqual(result["tests"][UI_B]["last"]["outcome"], "failed")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coverage.main(["--repo", REPO], gh=gh, moved=self.MOVED)
        self.assertIn("Executed, last result failed (1)", out.getvalue())

    # N6 -----------------------------------------------------------------

    def test_n6_release_proof_reads_one_fresh_scheduled_run_only(self):
        source = "f" * 40
        native = "ios-tests (native, macos-15, 1/5)"
        runs = [
            run(62, sha=source),  # the newest scheduled run on the source commit
            run(61, event="workflow_dispatch", sha=source),
            run(60, sha=source),  # an older scheduled run on the same commit
            run(59),  # an older scheduled run on another commit
        ]
        all_three = line(UI_A, "passed") + line(UI_B, "passed") + line(UNIT, "passed", 40)
        gh = FakeGitHub(
            runs,
            {62: [job(20, native)], 61: [job(21, native)], 60: [job(22, native)], 59: [job(23, native)]},
            {20: line(UI_B, "passed") + line(UNIT, "passed", 40), 21: all_three, 22: all_three, 23: all_three},
        )
        # The rolling window is covered by the older and manual runs ...
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(coverage.main(["--repo", REPO], gh=gh, moved=self.MOVED), 0)
        # ... the release proof is not: only run 62 counts.
        for flags in (["--sha", source], ["--run", "62"]):
            with self.subTest(flags=flags):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = coverage.main(["--repo", REPO, *flags], gh=gh, moved=self.MOVED)
                self.assertEqual(code, 1)
                text = out.getvalue()
                self.assertIn("run 62", text)
                for other in ("run 61", "run 60", "run 59"):
                    self.assertNotIn(other, text)
                self.assertIn(UI_A, text)
        # A manual run, or a commit no scheduled run tested, proves nothing.
        for flags, why in ((["--run", "61"], "not a scheduled run"), (["--sha", "e" * 40], "no scheduled")):
            with self.subTest(flags=flags):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(coverage.main(["--repo", REPO, *flags], gh=gh, moved=self.MOVED), 1)
                self.assertIn(why, out.getvalue() + err.getvalue())
        # The newest scheduled run at the commit passes when it ran them all.
        gh.logs[20] = all_three
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(coverage.main(["--repo", REPO, "--sha", source], gh=gh, moved=self.MOVED), 0)


if __name__ == "__main__":
    unittest.main()
