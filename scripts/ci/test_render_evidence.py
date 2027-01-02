"""Slow iPhone unit tests run after merge, before TestFlight (render_evidence.py).

Decision (2026-12-31): a pull request runs the fast tests, the CRITICAL slow
ones, any a selected journey names, and the slow tests of a test file it
changes, even when it changes code another slow test covers. The ways that can
go wrong, each guarded below under its number:

U1: app or engine code brings the slow tests back, and PRs take an hour again.
U2: a changed test file's own slow tests first run after merge.
U4: a change to this selection itself is not proven by a whole run.
U5: a deleted or renamed test file breaks the selection.
U6/U7: a new, unmeasured or fast case is skipped.
U8/U14: a listed case is renamed or gone and nobody notices.
U9/U10: anything but a readable pull request diff skips tests.
U11: a journey's named test is missing from the result.
U12: the critical cases are skipped.
U13: the run before TestFlight skips tests.
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ios"))
import render_evidence

spec = importlib.util.spec_from_file_location("select_tests", ROOT / "scripts/ci/select-tests.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)

SCRIPT = ROOT / "scripts/ios/render_evidence.py"
CORE = "src/apps/ios/Kria/Core"
TESTS = "src/apps/ios/Tests/KriaTests"


def fake_git(paths):
    def run(*args):
        if args[0] == "merge-base":
            return b"base\n"
        return b"\0".join(p.encode() for p in paths)
    return run


class SyntheticTree:
    """A minimal checkout: two slow tests, a fast one and app code."""

    FILES = {
        f"{CORE}/Widget.swift": "public struct Widget {}\n",
        f"{CORE}/Unrelated.swift": "struct Unrelated {}\n",
        f"{CORE}/NativeClipClock.swift": "struct NativeClipClock {}\n",
        f"{TESTS}/WidgetTests.swift": (
            "import XCTest\n"
            "final class WidgetTests: XCTestCase {\n"
            "    func testSlowExport() { _ = Widget() }\n"
            "    func testFast() {}\n"
            "}\n"
        ),
        f"{TESTS}/OtherTests.swift": (
            "import XCTest\nfinal class OtherTests: XCTestCase {\n    func testSlowOther() { _ = Unrelated() }\n}\n"
        ),
        f"{TESTS}/SharedProbe.swift": "struct SharedProbe {}\n",
        "src/apps/ios/Tests/Fixtures/WidgetFrames.json": "{}\n",
    }
    MEASURED = {"WidgetTests/testSlowExport": 30.0, "OtherTests/testSlowOther": 12.0, "WidgetTests/testFast": 0.1}

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for path, text in self.FILES.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)
        self.measured = self.root / "measured.json"
        self.measured.write_text(json.dumps(self.MEASURED))
        return self

    def __exit__(self, *exc):
        render_evidence._TREES.pop(self.root.resolve(), None)
        self.directory.cleanup()

    def runs(self, *paths):
        selected, _ = render_evidence.selection(list(paths), self.root, self.measured)
        return selected


class SlowProofSelectionTests(unittest.TestCase):
    PROOF = "WidgetTests/testSlowExport"

    def test_u1_app_and_engine_code_leave_the_slow_tests_to_main(self):
        with SyntheticTree() as tree:
            for path in (
                f"{CORE}/Widget.swift",
                f"{CORE}/NativeClipClock.swift",
                "src/apps/ios/Packages/KriaMediaEngine/Sources/KriaMediaEngine/Export.swift",
                "src/apps/ios/Kria/Resources/Localizable.xcstrings",
                "src/apps/ios/project.yml",
                "src/apps/ios/Tests/Fixtures/WidgetFrames.json",
                f"{TESTS}/SharedProbe.swift",
            ):
                self.assertEqual(tree.runs(path), set(), path)

    def test_u2_a_changed_test_file_runs_its_own_slow_tests(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{TESTS}/WidgetTests.swift", f"{CORE}/Widget.swift"), {self.PROOF})

    def test_u4_a_change_to_the_selection_itself_runs_every_slow_test(self):
        with SyntheticTree() as tree:
            for path in (
                "scripts/ios/render_evidence.py",
                "scripts/ios/unit-test-measured-durations.json",
                "scripts/ios/verify.sh",
            ):
                self.assertEqual(tree.runs(path, f"{CORE}/Unrelated.swift"), "all", path)

    def test_u5_a_deleted_file_selects_nothing_and_does_not_fail(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{TESTS}/RemovedTests.swift", f"{CORE}/Removed.swift"), set())

    def test_u6_u7_only_listed_methods_are_ever_skipped(self):
        with SyntheticTree() as tree:
            args = render_evidence.skip_args(set(), "", tree.measured, tree.root)
            # The fast case is below SLOW_SECONDS: never listed, never skipped.
            self.assertEqual(
                args,
                ["-skip-testing:KriaTests/OtherTests/testSlowOther", "-skip-testing:KriaTests/WidgetTests/testSlowExport"],
            )
        for test in render_evidence.listed():
            cls, _, method = test.partition("/")
            self.assertTrue(cls and method.startswith("test") and "/" not in method, test)

    def test_u8_u14_every_listed_and_critical_case_exists_on_this_checkout(self):
        self.assertEqual(render_evidence.missing(), [])
        with SyntheticTree() as tree:
            tree.measured.write_text(json.dumps({"GoneTests/testRemoved": 40.0, "WidgetTests": 40.0}))
            gone = render_evidence.missing(tree.root, tree.measured)
            self.assertIn("GoneTests/testRemoved", gone)
            self.assertIn("WidgetTests", gone)
            # A gone case is never passed to -skip-testing.
            self.assertEqual(render_evidence.skip_args(set(), "", tree.measured, tree.root), [])

    def test_u8_a_renamed_slow_case_is_followed_and_a_gone_one_is_checked(self):
        # The list moved from render_evidence.py (which sync already rewrote) to
        # its JSON file: a rename must still be followed into it, and a case
        # nobody renamed must still fail the registry check before CI does.
        spec = importlib.util.spec_from_file_location("ui_tests_u8", ROOT / "scripts/ios/ui_tests.py")
        ui_tests = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ui_tests)
        followers = {p.relative_to(ROOT).as_posix() for p in ui_tests.swift_followers(ROOT)}
        self.assertIn("scripts/ios/unit-test-measured-durations.json", followers)
        self.assertIn("scripts/ios/render_evidence.py", followers)
        makefile = (ROOT / "Makefile").read_text()
        target = makefile.split("\ncheck-test-registries:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("scripts/ios/render_evidence.py check", target)

    def test_u9_anything_but_a_readable_pull_request_diff_runs_all(self):
        for event in ("push", "schedule", "workflow_dispatch", None):
            self.assertEqual(ci.slow_proof_selection(event, "a", "b")[0], "all")
        with patch.object(ci, "git", fake_git([])):
            self.assertEqual(ci.slow_proof_selection("pull_request", "a", "b")[0], "all")

        def broken(*args):
            raise subprocess.CalledProcessError(128, "git")

        with patch.object(ci, "git", broken):
            self.assertEqual(ci.slow_proof_selection("pull_request", "a", "b")[0], "all")
        with patch.object(ci, "git", fake_git(["src/apps/api/app/main.py"])):
            self.assertEqual(ci.slow_proof_selection("pull_request", "a", "b")[0], "none")

    def test_u9_the_rollback_variable_runs_every_proof_on_pull_requests(self):
        with patch.object(ci, "git", fake_git(["src/apps/api/app/main.py"])):
            with patch.dict("os.environ", {"CI_PR_GATE": "full"}):
                self.assertEqual(ci.slow_proof_selection("pull_request", "a", "b")[0], "all")
            with patch.dict("os.environ", {"CI_PR_GATE": ""}):
                self.assertEqual(ci.slow_proof_selection("pull_request", "a", "b")[0], "none")
        changes = (ROOT / ".github/workflows/ci-changes.yml").read_text()
        self.assertIn("CI_PR_GATE: ${{ vars.CI_PR_GATE }}", changes)

    def test_u10_a_missing_or_unreadable_value_skips_nothing(self):
        for value in (None, "", "all", "NotA/testCase", "a,,b"):
            env = {"PATH": "/usr/bin:/bin"}
            if value is not None:
                env["KRIA_IOS_SLOW_PROOFS"] = value
            out = subprocess.run(
                [sys.executable, str(SCRIPT), "skip-args"], env=env, capture_output=True, text=True
            ).stdout
            self.assertEqual(out, "", value)
        env = {"PATH": "/usr/bin:/bin", "KRIA_IOS_SLOW_PROOFS": "none"}
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "skip-args"], env=env, capture_output=True, text=True, check=True
        ).stdout.split()
        self.assertEqual(len(out), len(render_evidence.listed()) - len(render_evidence.CRITICAL))

    def test_u11_selected_journeys_keep_every_case_they_name(self):
        journeys = json.loads(render_evidence.JOURNEY_MANIFEST.read_text())["journeys"]
        for row in journeys:
            skipped = {a.removeprefix("-skip-testing:KriaTests/") for a in render_evidence.skip_args(set(), row["id"])}
            for test in row.get("xctests", []):
                name = test.removeprefix("KriaTests/")
                self.assertFalse(
                    any(name == s or s.startswith(name + "/") for s in skipped),
                    f"{row['id']} names {test}, which would be skipped",
                )

    def test_u12_the_critical_cases_run_on_every_pull_request(self):
        self.assertEqual(len(render_evidence.CRITICAL), 3)
        listed = set(render_evidence.listed())
        for run in (set(), {render_evidence.listed()[0]}):
            skipped = {a.removeprefix("-skip-testing:KriaTests/") for a in render_evidence.skip_args(run)}
            self.assertFalse(skipped & set(render_evidence.CRITICAL))
            self.assertEqual(skipped, listed - set(render_evidence.CRITICAL) - run)

    def test_the_real_list_leaves_a_pull_request_only_a_few_minutes(self):
        # The fast cases take about 4 min on a median Mac, the critical ones about 1.3.
        measured = render_evidence.measured()
        self.assertEqual(render_evidence.SLOW_SECONDS, 1.0)
        self.assertLessEqual(sum(measured[t] for t in render_evidence.CRITICAL), 120)
        selected, _ = render_evidence.selection(["src/apps/ios/Kria/Core/NativeEditorRenderCompiler.swift"])
        self.assertEqual(selected, set())

    def test_u13_ci_sets_the_selection_only_on_pull_requests_and_ios_yml_never(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn(
            "KRIA_IOS_SLOW_PROOFS: ${{ github.event_name == 'pull_request' && "
            "needs.changes.outputs.ios_slow_proofs || 'all' }}",
            workflow,
        )
        self.assertIn("KRIA_JOURNEY_IDS: ${{ needs.changes.outputs.journey_ids }}", workflow)
        changes = (ROOT / ".github/workflows/ci-changes.yml").read_text()
        self.assertIn("value: ${{ jobs.select.outputs.ios_slow_proofs }}", changes)
        self.assertIn("ios_slow_proofs: ${{ steps.select.outputs.ios_slow_proofs }}", changes)
        verify = (ROOT / "scripts/ios/verify.sh").read_text()
        self.assertIn('if [[ -n "${KRIA_IOS_SLOW_PROOFS:-}" && "${KRIA_IOS_SLOW_PROOFS}" != "all" ]]', verify)
        self.assertIn('render_evidence.py" skip-args', verify)
        # Main pushes (before TestFlight) and the nightly shards run the whole unit suite.
        self.assertNotIn("KRIA_IOS_SLOW_PROOFS", (ROOT / ".github/workflows/ios.yml").read_text())

    def test_the_selector_output_round_trips(self):
        listed = render_evidence.listed()
        for value in ("all", set(), set(listed[:3])):
            self.assertEqual(render_evidence.decode(render_evidence.encode(value)), value)
        with self.assertRaises(ValueError):
            render_evidence.decode("NotA/testCase")


if __name__ == "__main__":
    unittest.main()
