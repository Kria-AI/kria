"""pr-check-time.py flags when pull request checks take longer than 20 minutes.

The goal (2026-12-31): 9 in 10 PR runs finish their required checks within 20
minutes, or 30 when the iPhone job runs, waiting for a machine included. The ways the flag can fail, written
before the code:

1. Waiting for a machine is left out, so a queue of an hour looks fast.
2. A superseded (cancelled) run counts as a fast one and hides slow runs.
3. A re-run is timed over the hours nobody touched it, or its slow first attempt
   is forgotten.
4. A run that never got a Mac (GitHub gave up after 40 minutes) is dropped.
5. A quiet week with a handful of runs opens or closes the issue by chance.
6. Every day opens another issue, or adds a comment nobody reads.
7. The issue stays open once the goal is met.
8. Exactly 20 minutes, or exactly 9 in 10, counts as missing the goal.
9. A pull request with the issue's title or label is taken for the issue.
10. --dry-run changes something.
11. The limit for iPhone PRs cannot differ from the one for other PRs.
12. The issue does not say which job the runs were waiting for.
13. It runs on a pull request, or with more token rights than it needs.
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().with_name("pr-check-time.py")
SPEC = importlib.util.spec_from_file_location("pr_check_time", SCRIPT)
pct = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pct)

WORKFLOW = SCRIPT.parents[2] / ".github/workflows/pr-check-time.yml"
REPO = "owner/repo"


def at(minute):
    return f"2026-12-31T{10 + minute // 60:02d}:{minute % 60:02d}:00Z"


def job(name, created, started, completed, conclusion="success", mac=False):
    return {
        "name": name,
        "labels": ["macos-15" if mac else "ubuntu-latest"],
        "conclusion": conclusion,
        "created_at": at(created),
        "started_at": at(started),
        "completed_at": at(completed),
    }


def run(number, conclusion="success", attempt=1):
    return {
        "id": number,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "created_at": at(0),
        "html_url": f"https://github.com/{REPO}/actions/runs/{number}",
    }


def jobs(finish, mac=False, wait=0, conclusion="success"):
    name = "iPhone validation (unit)" if mac else "api (4)"
    return [job(name, 0, wait, finish, conclusion, mac)] + [
        job(check, finish, finish, finish, conclusion) for check in pct.baseline.REQUIRED_CHECKS
    ]


def rows(*minutes, mac=False):
    return [pct.measure_run(run(i), jobs(m, mac)) for i, m in enumerate(minutes)]


class MeasureTests(unittest.TestCase):
    def test_waiting_for_a_machine_counts(self):  # 1
        row = pct.measure_run(run(1), jobs(50, mac=True, wait=40))
        self.assertEqual(row["minutes"], 50)
        self.assertEqual((row["last_job"], row["last_wait"], row["last_run"]),
                         ("iPhone validation (unit)", 40, 10))

    def test_a_cancelled_run_is_not_a_fast_one(self):  # 2
        self.assertIsNone(pct.measure_run(run(1, "cancelled"), jobs(3)))

    def test_a_run_that_never_got_a_mac_still_counts(self):  # 4
        checks = jobs(44, mac=True)
        checks[0]["conclusion"] = "cancelled"
        for check in checks[1:]:
            check["conclusion"] = "failure"
        row = pct.measure_run(run(1, "failure"), checks)
        self.assertEqual((row["minutes"], row["mac"]), (44, True))

    def test_a_skipped_mac_job_is_not_an_iphone_run(self):
        checks = jobs(10) + [job("iPhone validation (unit)", 0, 0, 0, "skipped", mac=True)]
        self.assertFalse(pct.measure_run(run(1), checks)["mac"])


class GoalTests(unittest.TestCase):
    def test_exactly_on_the_limit_and_the_share_meets_the_goal(self):  # 8
        self.assertTrue(pct.goal_met(pct.summary(rows(*[20] * 9, 90), 20, 20)))
        self.assertFalse(pct.goal_met(pct.summary(rows(*[20] * 8, 21, 90), 20, 20)))

    def test_the_default_limits_are_the_agreed_ones(self):
        self.assertEqual((pct.LIMIT, pct.MAC_LIMIT), (20, 30))

    def test_iphone_runs_can_have_their_own_limit(self):  # 11
        measured = rows(*[15] * 5) + rows(*[35] * 5, mac=True)
        self.assertFalse(pct.goal_met(pct.summary(measured, 20, 20)))
        self.assertTrue(pct.goal_met(pct.summary(measured, 20, 40)))


class FakeGitHub:
    def __init__(self, runs, run_jobs, issues=(), first_attempts=None):
        self.runs, self.run_jobs, self.issues = runs, run_jobs, list(issues)
        self.first = first_attempts or {}
        self.writes, self.reads = [], []

    def read(self, path):
        self.reads.append(path)
        if "/workflows/ci.yml/runs" in path:
            return {"workflow_runs": self.runs if "&page=1" in path else []}
        if "/jobs" in path:
            return {"jobs": self.run_jobs[int(path.split("/runs/")[1].split("/")[0])]}
        if path.endswith("/attempts/1"):
            return self.first[int(path.split("/runs/")[1].split("/")[0])]
        if "/issues?" in path:
            return self.issues
        raise AssertionError(path)

    def write(self, method, path, body):
        self.writes.append((method, path, body))
        return {"number": 9, "html_url": "https://github.com/owner/repo/issues/9"}


def issue(number=9, **extra):
    return {"number": number, "title": pct.TITLE, "html_url": "u"} | extra


class IssueTests(unittest.TestCase):
    def main(self, minutes, issues=(), argv=(), **kwargs):
        runs = [run(i + 1) for i in range(len(minutes))]
        fake = FakeGitHub(runs, {i + 1: jobs(m) for i, m in enumerate(minutes)}, issues, **kwargs)
        return self.call(fake, argv)

    def call(self, fake, argv=()):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pct.main(["--repo", REPO, *argv], env={}, read=fake.read, write=fake.write)
        return fake, out.getvalue()

    def test_slow_runs_open_one_issue_that_names_the_job(self):  # 6, 12
        fake, _ = self.main([45] * 12)
        (method, path, body), = [w for w in fake.writes if w[1].endswith("/issues")]
        self.assertEqual(method, "POST")
        self.assertEqual((body["title"], body["labels"]), (pct.TITLE, [pct.LABEL]))
        self.assertIn("0 of 12", body["body"])
        self.assertIn("`api (4)`", body["body"])
        self.assertIn("/actions/runs/1", body["body"])

    def test_an_open_issue_is_updated_in_place(self):  # 6
        fake, _ = self.main([45] * 12, [issue()])
        self.assertEqual([(m, p) for m, p, _ in fake.writes],
                         [("PATCH", f"repos/{REPO}/issues/9")])
        self.assertNotIn("state", fake.writes[0][2])

    def test_meeting_the_goal_closes_the_issue(self):  # 7
        fake, _ = self.main([15] * 12, [issue()])
        self.assertEqual([(m, p) for m, p, _ in fake.writes],
                         [("POST", f"repos/{REPO}/issues/9/comments"),
                          ("PATCH", f"repos/{REPO}/issues/9")])
        self.assertEqual(fake.writes[1][2]["state"], "closed")

    def test_meeting_the_goal_without_an_issue_changes_nothing(self):
        self.assertEqual(self.main([15] * 12)[0].writes, [])

    def test_too_few_runs_change_nothing(self):  # 5
        self.assertEqual(self.main([45] * 9)[0].writes, [])
        self.assertEqual(self.main([15] * 9, [issue()])[0].writes, [])

    def test_a_pull_request_is_not_the_issue(self):  # 9
        fake, _ = self.main([15] * 12, [issue(pull_request={}), issue(8, title="Other")])
        self.assertEqual(fake.writes, [])

    def test_a_dry_run_changes_nothing(self):  # 10
        fake, text = self.main([45] * 12, argv=["--dry-run"])
        self.assertEqual(fake.writes, [])
        self.assertIn("0 of 12", text)

    def test_a_rerun_is_judged_by_its_first_attempt(self):  # 3
        runs = [run(i) for i in range(1, 12)] + [run(12, "success", 3), run(13, "failure", 2)]
        fake = FakeGitHub(
            runs, {i: jobs(45) for i in range(1, 14)},
            first_attempts={12: {"conclusion": "failure"}, 13: {"conclusion": "cancelled"}},
        )
        self.call(fake)
        self.assertTrue(all("/attempts/1/jobs" in p for p in fake.reads if "/jobs" in p))
        self.assertIn("0 of 12", fake.writes[-1][2]["body"])


class WorkflowTests(unittest.TestCase):
    def test_it_runs_daily_with_only_the_rights_it_needs(self):  # 13
        text = WORKFLOW.read_text(encoding="utf-8")
        triggers = text.split("\non:\n", 1)[1].split("\njobs:\n", 1)[0]
        self.assertIn("schedule:", triggers)
        self.assertNotIn("pull_request", triggers)
        self.assertNotIn("push", triggers)
        rights = text.split("    permissions:\n", 1)[1].split("    steps:\n", 1)[0]
        self.assertEqual([line.strip() for line in rights.splitlines()],
                         ["actions: read", "contents: read", "issues: write"])
        self.assertIn("if: github.ref == 'refs/heads/main'", text)


if __name__ == "__main__":
    unittest.main()
