"""Reject moved declarations, new surface, literal changes, conditional compilation and parse failures."""
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swift_helper_scope as scope


@unittest.skipUnless(shutil.which("swiftc"), "Swift parser required")
class SwiftHelperScope(unittest.TestCase):
    def test_only_the_named_method_body_can_change(self):
        for path, marker, replacement in [
            ("src/apps/ios/Kria/Features/IntakeWake.swift", b"if Task.isCancelled { return }",
             b"guard !Task.isCancelled else { return }"),
            ("src/apps/ios/Kria/Core/PasteboardIntake.swift", b"guard !trimmed.isEmpty else { return nil }",
             b"if trimmed.isEmpty { return nil }"),
        ]:
            before = (Path(__file__).resolve().parents[3] / path).read_bytes()
            self.assertIn(marker, before)
            self.assertTrue(scope.body_only(path, before, before.replace(marker, replacement)))
            for mutation in (b'let label = String(localized: "New")', b'#if DEBUG\nreturn\n#endif',
                             b'}\n    func hidden() {', b'/*', b'} }'):
                with self.subTest(path=path, mutation=mutation):
                    self.assertFalse(scope.body_only(path, before, before.replace(marker, mutation)))
            self.assertFalse(scope.body_only(path, before, before + b"\nstruct Other {}\n"))
            self.assertFalse(scope.body_only(path, before, before.replace(b"func ", b"private func ")))
            self.assertFalse(scope.body_only(path, before, before))
            self.assertFalse(scope.body_only("unknown.swift", before, before.replace(marker, replacement)))


class ProductionPlan(unittest.TestCase):
    def test_exact_source_and_journey_are_required(self):
        from unittest.mock import patch
        import focused_units as units

        path = "src/apps/ios/Kria/Features/IntakeWake.swift"
        journey = "kri-524-creation"
        with patch.object(scope, "body_only", return_value=True) as proof, patch.object(
            units.subprocess, "check_output", return_value=b"before"
        ):
            self.assertTrue(units.production_helper("a"*40, [path], journey))
            proof.assert_called_once()
            for paths in ([], [path, "README.md"], [path, path], ["src/apps/ios/Kria/Features/TeleprompterScreen.swift"]):
                self.assertFalse(units.production_helper("a"*40, paths, journey))
            for ids in ["", journey + ",other", "kri-492-length-ownership"]:
                self.assertFalse(units.production_helper("a"*40, [path], ids))
            proof.return_value = False
            self.assertFalse(units.production_helper("a"*40, [path], journey))

    def test_workflow_keeps_fixture_and_named_journey_steps(self):
        text = (Path(__file__).resolve().parents[3] / ".github/workflows/ci.yml").read_text()
        self.assertIn("needs.changes.outputs.journey_ids == 'kri-524-creation'", text)
        for step in ("Wait for the portable journeys this leg depends on",
                     "Download this attempt's portable fixture inputs",
                     "Check fixture provenance and transferred bytes",
                     "Verify selected named native unit journeys"):
            self.assertNotIn("steps.isolated", text.split("- name: "+step)[1].split("- name:",1)[0])
