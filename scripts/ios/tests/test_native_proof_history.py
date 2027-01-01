"""Backend-only runs may hide proof. Skips, drift and excessive history cannot authorize a fast run."""
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import focused_units as units


class NativeProofHistory(unittest.TestCase):
    def setUp(self):
        self.ci = runpy.run_path(str(units.ROOT / "scripts/ci/select-tests.py"))
        self.runs = [
            dict(id=i, head_sha=f"{i:040x}", event="push", head_branch="main", status="completed",
                 conclusion="success", path=".github/workflows/ios.yml") for i in range(10, 0, -1)
        ]
        self.ci["inputs_changed_between"] = Mock(return_value=False)
        patches = patch.dict(self.ci["last_green_push"].__globals__,
                             workflow_runs=Mock(return_value=self.runs), is_ancestor=Mock(return_value=True))
        patches.start()
        self.addCleanup(patches.stop)

    def test_skipped_then_real_build(self):
        self.runs[1]["conclusion"] = "failure"
        with patch.object(units, "changed", return_value=[]):
            self.assertEqual(units.baseline(self.ci, "a"*40, lambda run: run["id"] <= 9), 8)
            self.ci["inputs_changed_between"].assert_called_once_with(self.runs[2]["head_sha"], "a"*40)
            self.ci["inputs_changed_between"].return_value = True
            self.assertIsNone(units.baseline(self.ci, "a"*40, lambda run: run["id"] <= 9))

    def test_skips_alone_are_never_proof(self):
        check = Mock(return_value=False)
        self.assertIsNone(units.baseline(self.ci, "a"*40, check))
        self.assertEqual(check.call_count, 5)
