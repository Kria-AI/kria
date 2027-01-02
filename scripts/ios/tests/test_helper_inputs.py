"""A missing file, symlink, changed tool or unproven build must force the full job."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import focused_units as units
import helper_inputs as inputs


class HelperInputs(unittest.TestCase):
    def test_module_inputs_in_git(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

            def tree():
                git("add", "-A")
                return git("write-tree")

            git("init", "-q")
            paths = inputs.paths(units.SOURCES)
            self.assertEqual(len([p for p in paths if p.endswith(".swift")]), 10)
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("original")
            runner = root / "scripts/ios/focused_units.py"
            original = "def plan():\n    pass\n\ndef run():\n    compile_all()\n"
            runner.write_text(original)
            base = tree()
            (root / "Screen.swift").write_text("unrelated main change")
            runner.write_text(original.replace("pass", "select()"))
            current = tree()
            self.assertTrue(inputs.matches(root, paths, base, current))
            for name in paths:
                with self.subTest(name=name):
                    path = root / name
                    path.write_text("changed")
                    self.assertFalse(inputs.matches(root, paths, base, tree()))
                    path.write_text("original")
            runner.write_text(original.replace("compile_all()", "skip()"))
            self.assertFalse(inputs.matches(root, paths, base, tree()))
            runner.write_text(original)
            path.unlink()
            missing = tree()
            self.assertFalse(inputs.matches(root, paths, missing, missing))
            path.symlink_to("Screen.swift")
            linked = tree()
            self.assertFalse(inputs.matches(root, paths, linked, linked))

    def test_only_first_proven_native_run_can_supply_evidence(self):
        runs = [{"id": i, "head_sha": str(i)} for i in [3, 2, 1]]
        ci = {"green_pushes": lambda base: iter(runs)}
        self.assertIsNone(inputs.proof(ci, "base", lambda run: False, lambda sha: True))
        check = lambda run: run["id"] < 3
        self.assertEqual(inputs.proof(ci, "base", check, lambda sha: sha == "2"), 2)
        self.assertIsNone(inputs.proof(ci, "base", check, lambda sha: sha == "1"))
