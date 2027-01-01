"""A missing baseline, mixed diff, removed source or unexecuted XCTest must never pass."""
import sys
import unittest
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
        from unittest.mock import Mock

        baseline = {"id": 42, "head_sha": "b" * 40, "run_attempt": 1}
        ci = {"last_green_push": Mock(return_value=baseline),
              "IOS_NATIVE_INPUTS": ("src/apps/ios/",)}
        check = Mock(return_value=True)
        with unittest.mock.patch.object(units, "changed", return_value=[]) as diff:
            self.assertEqual(units.baseline(ci, "a" * 40, check), 42)
            diff.return_value = ["src/apps/ios/Kria/Core/Intake.swift"]
            self.assertIsNone(units.baseline(ci, "a" * 40, check))
            diff.return_value = []
            ci["green_pushes"] = lambda head: iter([baseline])
            check.return_value = False
            self.assertIsNone(units.baseline(ci, "a" * 40, check))

    def test_workflow_uses_full_path_by_default(self):
        workflow = (units.ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("needs.changes.outputs.journey == 'false'", workflow)
        self.assertIn("needs.changes.outputs.ios_ui == 'false'", workflow)
        self.assertIn("steps.isolated.outputs.run == 'true'", workflow)
        for name in ["Restore Xcode build data", "Build iPhone app and run selected unit tests",
                     "Every compiled screen string is in the String Catalog"]:
            condition = workflow.split("- name: " + name + "\n", 1)[1].splitlines()[0]
            self.assertIn("steps.isolated.outputs.run != 'true'", condition)
