"""A missing baseline, mixed diff, removed source or unexecuted XCTest must never pass."""
import contextlib
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import focused_units as units


class FocusedUnits(unittest.TestCase):
    def test_only_reviewed_test_modules(self):
        path = "src/apps/ios/Tests/KriaTests/PasteboardIntakeTests.swift"
        self.assertTrue(units.eligible([path]))
        self.assertFalse(units.eligible([]))
        for extra in ("src/apps/ios/Kria/Core/PasteboardIntake.swift", "unknown",
                      "src/apps/ios/Tests/KriaTests/DragSelectTests.swift",
                      "src/apps/ios/Tests/KriaTests/../KriaTests/PasteboardIntakeTests.swift"):
            self.assertFalse(units.eligible([path, extra]))

    def test_native_build_must_really_have_run(self):
        job = {"name": "ios-tests (native, macos-15)", "conclusion": "success",
               "steps": [{"name": name, "conclusion": "success"} for name in
                         ["Build and unit tests", "Every compiled screen string is in the String Catalog"]]}
        self.assertTrue(units.proven([job]))
        for part in [job, *job["steps"]]:
            for state in ("skipped", "failure", "cancelled", None):
                part["conclusion"] = state
                self.assertFalse(units.proven([job]))
            part["conclusion"] = "success"

    def test_inventory_and_missing_results(self):
        wanted = units.inventory()
        self.assertGreaterEqual(len(wanted), 20)
        lines = [f"Test Case '-[KriaTests.{case}]' passed (0.001 seconds)" for case in wanted]
        self.assertEqual(units.missing("\n".join(lines)), set())
        self.assertTrue(units.missing("\n".join(lines[1:])))
        self.assertTrue(units.missing("\n".join(lines).replace("passed", "skipped")))

    def test_previous_native_run_must_cover_current_app(self):
        baseline = {"id": 42, "head_sha": "b" * 40, "run_attempt": 1}
        ci = {"last_green_push": Mock(return_value=baseline),
              "IOS_NATIVE_INPUTS": ("src/apps/ios/",),
              "native_input": lambda path: path.startswith("src/apps/ios/"),
              "release_only": Mock(return_value=False)}
        check = Mock(return_value=True)
        with patch.object(units, "changed", return_value=[]) as diff:
            self.assertEqual(units.baseline(ci, "a" * 40, check), 42)
            diff.return_value = ["src/apps/ios/Kria/Core/Intake.swift"]
            self.assertIsNone(units.baseline(ci, "a" * 40, check))
            diff.return_value = []
            ci["green_pushes"] = lambda head: iter([baseline])
            check.return_value = False
            self.assertIsNone(units.baseline(ci, "a" * 40, check))

    def baseline_with_git_change(self, path, old, new):
        ci = runpy.run_path(str(units.ROOT / "scripts/ci/select-tests.py"))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", tmp, *args], stderr=subprocess.PIPE
                ).decode().strip()

            git("init", "-q")
            git("config", "user.email", "ci-test@example.invalid")
            git("config", "user.name", "CI test")
            target = repo / path
            if old is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(old)
            git("add", "-A")
            git("commit", "--allow-empty", "-qm", "verified main")
            before = git("rev-parse", "HEAD")
            if new is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(new)
            git("add", "-A")
            git("commit", "-qm", "current main")
            base = git("rev-parse", "HEAD")
            proof = {**ci, "last_green_push": Mock(return_value={
                "id": 42, "head_sha": before, "run_attempt": 1,
            })}
            with patch.object(units, "ROOT", repo), contextlib.chdir(repo):
                return units.baseline(proof, base, lambda _: True)

    def test_baseline_considers_every_changed_path_in_real_git_diff(self):
        for path, expected in (
            ("src/apps/api/tests/fixtures/ios-parity.json", None),
            ("new-shared-inputs/settings.json", None),
            ("src/apps/ios/Kria/Core/Intake.swift", None),
            ("docs/reviews/harmless.md", 42),
            ("scripts/ios/focused_units.py", 42),
        ):
            for old, new in ((None, "new"), ("old", "new"), ("old", None)):
                with self.subTest(path=path, old=old, new=new):
                    self.assertEqual(self.baseline_with_git_change(path, old, new), expected)

    def test_release_version_only_diff_is_harmless_but_dependency_change_is_not(self):
        old = '{"version":"1.0.0","dependencies":{"dep":"1.0"}}'
        self.assertEqual(self.baseline_with_git_change(
            "package.json", old, '{"version":"1.0.1","dependencies":{"dep":"1.0"}}'
        ), 42)
        self.assertIsNone(self.baseline_with_git_change(
            "package.json", old, '{"version":"1.0.1","dependencies":{"dep":"2.0"}}'
        ))

    def test_workflow_uses_full_path_by_default(self):
        workflow = (units.ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("needs.changes.outputs.journey == 'false'", workflow)
        self.assertIn("needs.changes.outputs.ios_ui == 'false'", workflow)
        self.assertIn("steps.isolated.outputs.run == 'true'", workflow)
        for name in ["Restore Xcode build data", "Build iPhone app and run selected unit tests",
                     "Every compiled screen string is in the String Catalog"]:
            condition = workflow.split("- name: " + name + "\n", 1)[1].splitlines()[0]
            self.assertIn("steps.isolated.outputs.run != 'true'", condition)
