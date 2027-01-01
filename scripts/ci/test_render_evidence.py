"""A PR unit run keeps every slow proof its diff can affect (render_evidence.py).

Each test names the failure mode it guards (U1-U14 in the lean-gate PR): a PR
that changes what a slow proof uses must still run it, and anything that is
not a readable pull-request diff runs every proof.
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
    """A minimal checkout: one slow proof, the app code it uses and code it does not."""

    FILES = {
        f"{CORE}/Widget.swift": "public struct Widget {\n    var size = 1\n}\n",
        # A plain extension the proof calls a member of, and one it does not.
        f"{CORE}/WidgetExport.swift": "extension Widget {\n    func exportFrames() -> Int { 1 }\n}\n",
        f"{CORE}/WidgetChat.swift": "extension Widget {\n    var chatLabel: String { \"\" }\n}\n",
        # A conformance changes every Widget, whatever members the proof names.
        f"{CORE}/WidgetCoding.swift": "extension Widget: Codable {}\n",
        f"{CORE}/Unrelated.swift": "struct Unrelated {}\nprivate struct Fixture {}\n",
        # Extending a system type is not a use of the app's code.
        f"{CORE}/StringHelpers.swift": "extension String {\n    var exportFrames: Int { 0 }\n}\n",
        f"{CORE}/Helpers.swift": "func widgetCount() -> Int { 1 }\n",
        # Test support the proof builds on: what it uses counts too.
        f"{CORE}/WidgetUITestFixtures.swift": "func makeWidget() -> Widget { Widget() }\n",
        f"{TESTS}/WidgetTests.swift": (
            "import XCTest\n"
            "final class WidgetTests: XCTestCase {\n"
            "    private struct Fixture {}\n"
            "    func testSlowExport() {\n"
            "        let widget = makeWidget()\n"
            "        _ = widgetCount()\n"
            "        _ = widget.exportFrames()\n"
            "        _ = String(localized: \"Export\")\n"
            "        _ = \"Fixtures/WidgetFrames.json\"\n"
            "    }\n"
            "    func testFast() {}\n"
            "}\n"
        ),
        f"{TESTS}/OtherTests.swift": (
            "import XCTest\nfinal class OtherTests: XCTestCase {\n    func testSlowOther() { _ = Unrelated() }\n}\n"
        ),
        f"{TESTS}/SharedProbe.swift": "struct SharedProbe {}\n",
        "src/apps/ios/Tests/Fixtures/WidgetFrames.json": "{}\n",
        "src/apps/ios/Tests/Fixtures/Orphan.json": "{}\n",
        # App-side render engine no test names: proofs reach it through the renderer.
        f"{CORE}/NativeClipClock.swift": "struct NativeClipClock {}\n",
        "src/apps/ios/Kria/Features/NativeEditorModel.swift": "struct NativeEditorModel {}\n",
        f"{CORE}/DeviceRenderStep.swift": "struct DeviceRenderStep {}\n",
        "src/apps/ios/Kria/Features/DeviceRenderSheet.swift": "struct DeviceRenderSheet {}\n",
        "src/apps/ios/Kria/Features/TextRoleStyle.swift": "struct TextRoleStyle {}\n",
        f"{CORE}/SlidePostModel.swift": "struct SlidePostModel {}\n",
        "src/apps/ios/Kria/Features/SlidePostCanvas.swift": "struct SlidePostCanvas {}\n",
        f"{CORE}/ChatDraft.swift": "struct ChatDraft {}\n",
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

    def test_u1_a_change_to_code_the_proof_uses_runs_it(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{CORE}/Widget.swift"), {self.PROOF})
            self.assertEqual(tree.runs(f"{CORE}/Helpers.swift"), {self.PROOF})
            self.assertEqual(tree.runs(f"{CORE}/WidgetUITestFixtures.swift"), {self.PROOF})
            self.assertEqual(tree.runs(f"{CORE}/Unrelated.swift"), {"OtherTests/testSlowOther"})

    def test_u2_its_own_test_file_or_a_fixture_it_names_runs_it(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{TESTS}/WidgetTests.swift"), {self.PROOF})
            self.assertEqual(tree.runs("src/apps/ios/Tests/Fixtures/WidgetFrames.json"), {self.PROOF})

    def test_u3_extensions_count_where_the_proof_uses_them(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{CORE}/WidgetExport.swift"), {self.PROOF})
            self.assertEqual(tree.runs(f"{CORE}/WidgetCoding.swift"), {self.PROOF})
            # An extension whose members the proof never names, a system type's
            # extension, and another file's private Fixture are not its code.
            self.assertEqual(tree.runs(f"{CORE}/WidgetChat.swift"), set())
            self.assertEqual(tree.runs(f"{CORE}/StringHelpers.swift"), set())

    def test_u4_shared_inputs_helpers_and_unclaimed_fixtures_run_every_proof(self):
        with SyntheticTree() as tree:
            for path in (
                "src/apps/ios/Packages/KriaMediaEngine/Sources/KriaMediaEngine/Export.swift",
                "src/apps/ios/Kria/Generated/openapi.yaml",
                "src/apps/ios/Kria/Resources/DynaPuff.ttf",
                "src/apps/ios/project.yml",
                "src/apps/web/public/fonts/Inter.ttf",
                "src/apps/api/app/pipeline/phone_captions.py",
                "scripts/ios/render_evidence.py",
                "scripts/ios/unit-test-measured-durations.json",
                "scripts/ios/verify.sh",
                f"{TESTS}/SharedProbe.swift",
                "src/apps/ios/Tests/Fixtures/Orphan.json",
            ):
                self.assertEqual(tree.runs(path, f"{CORE}/Unrelated.swift"), "all", path)

    def test_u4_render_engine_code_no_proof_names_still_runs_every_proof(self):
        # A proof reaches the app's render engine through the renderer, not by
        # name (a clock change breaks a caption export that never names the
        # clock): a change there runs every listed proof, as main ran its
        # render/export proofs for these paths before the lean gate.
        with SyntheticTree() as tree:
            for path in (
                f"{CORE}/NativeClipClock.swift",
                "src/apps/ios/Kria/Features/NativeEditorModel.swift",
                f"{CORE}/DeviceRenderStep.swift",
                "src/apps/ios/Kria/Features/DeviceRenderSheet.swift",
                "src/apps/ios/Kria/Features/TextRoleStyle.swift",
                f"{CORE}/SlidePostModel.swift",
                "src/apps/ios/Kria/Features/SlidePostCanvas.swift",
            ):
                self.assertEqual(tree.runs(path), "all", path)
            # Other app code no proof uses still runs none of them.
            self.assertEqual(tree.runs(f"{CORE}/ChatDraft.swift"), set())
        for path in (
            "src/apps/ios/Kria/Core/NativeClipSourceClock.swift",
            "src/apps/ios/Kria/Core/DeviceRenderExecution.swift",
        ):
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertEqual(render_evidence.selection([path])[0], "all", path)

    def test_3007s_caption_and_saved_moment_proofs_still_run_for_its_paths(self):
        """#3007 (67a65a149) scoped three slow proofs (438, 133 and 97 s medians on
        PR Macs) to the code they prove and widened the paths that run them.
        Ways the merge into the lean gate could lose that: one of its paths, which
        the reach map cannot trace (server fonts and glyph fixtures, saved-moment
        code the proof reaches through the editor), runs none of them; or the
        proofs leave the measured list and run on no PR, or turn critical and run
        on every PR. Checked through select-tests.py, as CI computes it."""
        moment = "SavedMomentRenderTests/testAnotherPictureLeavesTheMovedTitleInPlaceThroughSaveReopenAndExport"
        language = "CaptionLanguageTests/testSpokenCaptionsCompileInTheServersFaceForEveryLanguage"
        align = "CaptionAnimationTests/testCenterLeftRightAlignEveryCaptionToTheFrameGuidesInPreviewAndExport"
        listed = set(render_evidence.listed())
        self.assertLessEqual({moment, language, align}, listed)
        self.assertFalse({moment, language, align} & set(render_evidence.CRITICAL))

        def runs(path):
            with patch.object(ci, "git", fake_git([path])):
                value, _ = ci.slow_proof_selection("pull_request", "base", "head")
            return listed if value == "all" else render_evidence.decode(value)

        for path, proofs in {
            "src/apps/ios/Kria/Core/SavedMoment.swift": {moment},
            "src/apps/ios/Kria/Features/MomentPanel.swift": {moment},
            "src/apps/ios/Tests/Fixtures/saved_moments.json": {moment},
            "src/apps/ios/Tests/KriaTests/SavedMomentRenderTests.swift": {moment},
            "src/apps/ios/Tests/KriaTests/ClipDimRenderTests.swift": {moment},
            "src/apps/ios/Tests/KriaTests/CaptionLanguageTests.swift": {language},
            "src/apps/ios/Tests/KriaTests/CaptionAnimationTests.swift": {align},
            "src/apps/ios/Tests/KriaTests/InkBounds.swift": {align, language},
            "tests/fixtures/caption-glyph-parity/script_fallback_faces.json": {align, language},
            "src/apps/api/assets/fonts/font-registry.json": {align, language},
        }.items():
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists(), path)
                self.assertLessEqual(proofs, runs(path))
        # Still scoped: an unrelated moment file and chat code run none of them.
        for path in (
            "src/apps/ios/Kria/Features/MomentOrderCard.swift",
            "src/apps/ios/Kria/Features/ChatConversationScroll.swift",
        ):
            with self.subTest(path=path):
                self.assertFalse({moment, language, align} & runs(path))

    def test_u4_code_the_caption_and_moment_proofs_reach_unnamed_runs_them(self):
        # #3007's triggers: these proofs read these inputs without naming the path or type.
        for path in (
            "src/apps/ios/Kria/Core/SavedMoment.swift",
            "src/apps/ios/Kria/Features/MomentPanel.swift",
            "src/apps/ios/Tests/KriaTests/InkBounds.swift",
            "tests/fixtures/caption-glyph-parity/script_fallback_faces.json",
            "src/apps/api/assets/fonts/font-registry.json",
        ):
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertEqual(render_evidence.selection([path])[0], "all", path)

    def test_a_string_catalog_runs_only_proofs_that_read_localized_strings(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs("src/apps/ios/Kria/Resources/Localizable.xcstrings"), {self.PROOF})

    def test_u5_a_deleted_swift_file_runs_every_proof(self):
        with SyntheticTree() as tree:
            self.assertEqual(tree.runs(f"{CORE}/Removed.swift"), "all")
            # A deleted UI test cannot change a unit proof.
            self.assertEqual(tree.runs("src/apps/ios/Tests/KriaUITests/GoneUITests.swift"), set())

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

    def test_the_real_tree_keeps_a_proof_for_code_it_uses_and_skips_it_for_chat_code(self):
        caption = next(t for t in render_evidence.listed() if t.startswith("CaptionLanguageTests/"))
        models = "src/apps/ios/Kria/Core/Models.swift"
        selected, _ = render_evidence.selection([models])
        self.assertIn(caption, selected)
        selected, _ = render_evidence.selection(["src/apps/ios/Kria/Features/ChatConversationScroll.swift"])
        self.assertNotIn(caption, selected)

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
