"""A stale payload base must not hide app edits or turn release metadata into a PR edit."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import focused_units as units


class FocusedMergeBase(unittest.TestCase):
    def test_use_the_tested_merge_parent_only_for_exact_pr_head(self):
        base, actual, head = ("a" * 40, "b" * 40, "c" * 40)
        ci = {"is_ancestor": lambda old, new: (old, new) == (base, actual)}
        with patch.object(units.subprocess, "check_output", return_value=f"{actual} {head}\n"):
            self.assertEqual(units.merge_base(ci, base, head), actual)
            self.assertIsNone(units.merge_base(ci, base, "d" * 40))
            self.assertIsNone(units.merge_base(ci, "d" * 40, head))
        for parents in (head, "", f"{actual} {head} {base}"):
            with patch.object(units.subprocess, "check_output", return_value=parents):
                self.assertIsNone(units.merge_base(ci, base, head))
