"""A pull request mapped to one feature group runs that group's merge gate.

Before the lean PR gate a PR mapped to a feature group ran the whole group
(`smoke,<group>`: creation ~300 recorded min on three extra Macs, editor ~200,
projects ~21). Now it runs `smoke,<group>-gate`: smoke, the group's `gate`
tests (at least one per critical flow), every test of a changed UI test file,
the test methods it edited and the tests of the screens it changed. The whole
group still runs in the nightly regression (ios.yml `full`) and on manual
dispatch (`benchmark_ui_group`, `smoke,<group>`).

Each test names the failure mode it guards:

  G1  a group PR runs less than smoke, the gate and what it changed
  G2  a gate entry whose test is gone silently selects nothing, or is not
      followed through a rename
  G3  a gate entry is journey-only or belongs to another group, so the group
      does not own the test it gates
  G4  the manual benchmark (`smoke,<group>`) or the nightly `full` shrinks
  G5  the nightly shards stop covering the whole inventory
  G6  a shared, unmapped or multi-group PR gets less than today (smoke)
  G7  a gate grows past its budget, so a gated PR needs a second Mac
  G8  a critical flow loses its last gated UI test
  G9  a changed screen's test is dropped because the area budget is full
"""

import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "ui_tests.py"
spec = importlib.util.spec_from_file_location("ui_tests_gate", SCRIPT)
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
sys.path.insert(0, str(Path(__file__).parent))
import ui_fixture  # noqa: E402

ROOT = SCRIPT.parents[2]
EDITOR_SOURCE = "src/apps/ios/Kria/Features/NativeEditorView.swift"
CREATION_SOURCE = "src/apps/ios/Kria/Features/CreationAttachments.swift"


def names(tests):
    return {test.removeprefix("KriaUITests/") for test in tests}


def load_selector():
    sys.path.insert(0, str(ROOT / "scripts/ci"))
    selector = importlib.util.spec_from_file_location(
        "select_tests_gate", ROOT / "scripts/ci/select-tests.py"
    )
    module = importlib.util.module_from_spec(selector)
    selector.loader.exec_module(module)
    return module


_SCREENS, _FIXTURES = {}, {}


def fixture(group="projects"):
    """A real single-class UI test file of `group` (ui_fixture), found once."""
    if group not in _FIXTURES:
        _FIXTURES[group] = ui_fixture.fixtures(ui, group)[0]
    return _FIXTURES[group]


def gated_screens():
    """Each mapped app source's gated selection, computed once per process."""
    if not _SCREENS:
        for path, group in ui.manifest()["sources"].items():
            if not path.startswith(ui.UI_TEST_ROOT):
                _SCREENS[path] = (group, *ui.select_groups([path], gate=True))
    return _SCREENS


class MergeGateTests(unittest.TestCase):
    def _with_manifest(self, edit):
        data = json.loads(ui.MANIFEST.read_text())
        edit(data)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "ui-test-groups.json"
        path.write_text(json.dumps(data))
        patcher = patch.object(ui, "MANIFEST", path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def gated(self, value):
        """(group, explicit tests) of a gated selection value."""
        group, tests = ui.parse_selection(value)
        self.assertIn(group, ui.GATES, value)
        return group.removesuffix("-gate"), tests

    # G1 -----------------------------------------------------------------

    def test_g1_the_gated_grammar_names_one_gate_and_sorted_tests(self):
        self.assertEqual(ui.GATES, tuple(f"{g}-gate" for g in ui.FEATURES))
        self.assertEqual(ui.GATED, tuple(f"smoke,{g}-gate" for g in ui.FEATURES))
        sample = fixture()
        method = f"{sample.cls}/{sample.methods[0]}"
        for value in (*ui.GATED, f"smoke,editor-gate,{method}"):
            with self.subTest(value=value):
                self.assertEqual(ui.validate_groups(value), value)
        for invalid in (
            "creation-gate",
            "smoke,bogus-gate",
            "smoke,creation-gate,editor-gate",
            "smoke,creation-gate,creation",
            f"smoke,creation-gate,{method},{method}",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ui.validate_groups(invalid)

    def test_g1_a_gated_selection_runs_smoke_the_gate_and_every_named_test(self):
        data = ui.manifest()
        sample = fixture()
        method = f"{sample.cls}/{sample.methods[0]}"
        for group in ui.FEATURES:
            with self.subTest(group=group):
                self.assertTrue(data["gate"][group])
                self.assertEqual(
                    ui.expected_tests(f"smoke,{group}-gate"),
                    set(data["groups"]["smoke"]) | set(data["gate"][group]),
                )
                self.assertEqual(
                    ui.expected_tests(f"smoke,{group}-gate,{method}"),
                    set(data["groups"]["smoke"])
                    | set(data["gate"][group])
                    | {f"KriaUITests/{method}"},
                )

    def test_g1_a_mapped_screen_runs_the_gate_plus_its_own_ui_tests(self):
        data = ui.manifest()
        screens = gated_screens()
        self.assertGreater(len(screens), 100)
        for path, (group, value, reason) in screens.items():
            with self.subTest(path=path):
                owner, extra = self.gated(value)
                self.assertEqual(owner, group)
                # The changed screen's tests come from its own group.
                pool = names(data["groups"][group] + data["also"][group])
                self.assertLessEqual(set(extra), pool)
                self.assertFalse(set(extra) & names(data["gate"][group]))
                self.assertIn(f"{group} merge gate", reason)
        # Without `gate` (manual benchmark, nightly) a mapped source still
        # selects its whole group (test_each_exact_mapping_selects_smoke_and_one_feature
        # checks every one).
        self.assertEqual(ui.select_groups([EDITOR_SOURCE])[0], "smoke,editor")

    def test_g1_a_screen_with_identifiers_selects_the_tests_that_use_them(self):
        value = ui.select_groups([EDITOR_SOURCE], gate=True)[0]
        _, extra = self.gated(value)
        self.assertTrue(extra, value)
        identifiers = set(ui.IDENTIFIER.findall((ROOT / EDITOR_SOURCE).read_text()))
        self.assertTrue(identifiers)
        for test in extra:
            cls, method = test.split("/")
            body = ui.method_bodies(ui_fixture.file_of(ui, cls).read_text())[method]
            with self.subTest(test=test):
                self.assertTrue(any(f'"{i}"' in body for i in identifiers))

    def test_g1_a_changed_ui_test_file_runs_every_test_in_it(self):
        data = ui.manifest()
        for group in ui.FEATURES:
            sample = fixture(group)
            value = ui.select_groups([sample.path], gate=True)[0]
            with self.subTest(path=sample.path):
                owner, _ = self.gated(value)
                self.assertEqual(owner, group)
                expected = ui.expected_tests(value)
                for method in sample.methods:
                    self.assertIn(f"KriaUITests/{sample.cls}/{method}", expected)
                self.assertLessEqual(set(data["gate"][group]), expected)

    def test_g1_a_mapped_ui_test_file_keeps_its_whole_group(self):
        # A UI test file in `sources` is mapped because the file holds helpers
        # other files call (OverlayEditVerifyUITests.swift: Harness, Verify) or
        # does not resolve to one group on its own: a change to it can change
        # tests outside it, so it keeps today's whole group, never the gate alone.
        data = ui.manifest()
        mapped = [p for p in data["sources"] if p.startswith(ui.UI_TEST_ROOT)]
        self.assertTrue(mapped)
        for path in mapped:
            with self.subTest(path=path):
                self.assertEqual(
                    ui.select_groups([path], gate=True)[0],
                    f"smoke,{data['sources'][path]}",
                )

    def test_g1_changed_test_methods_still_run_beside_the_gate(self):
        sample = fixture()
        method = f"{sample.cls}/{sample.methods[0]}"
        focused = {sample.path: {method}}
        self.assertEqual(
            ui.select_groups([sample.path], focused=focused, gate=True)[0],
            f"smoke,{method}",
        )
        value = ui.select_groups(
            [sample.path, EDITOR_SOURCE], focused=focused, gate=True
        )[0]
        self.gated(value)
        self.assertIn(f"KriaUITests/{method}", ui.expected_tests(value))

    def test_g1_pull_requests_select_the_gate_and_other_events_do_not(self):
        selector = load_selector()

        def fake_git(*args):
            if args[0] == "merge-base":
                return b"base\n"
            return EDITOR_SOURCE.encode()

        with patch.object(selector, "git", fake_git), patch.object(
            selector, "changed_ui_tests", return_value={}
        ):
            groups = selector.selection_details("pull_request", "a", "b")[2]
            self.assertTrue(groups.startswith("smoke,editor-gate"), groups)
            # NativeEditorView.swift's area is over the budget, so it keeps all its
            # tests on UI legs of its own (G9); a smaller area stays on one Mac (G7).
            self.assertIn(selector.ui_shards("pull_request", groups), range(2, ui.PR_MAX_SHARDS + 1))
            # Repository variable CI_PR_GATE=full brings back the whole group.
            with patch.dict("os.environ", {"CI_PR_GATE": "full"}):
                self.assertEqual(
                    selector.selection_details("pull_request", "a", "b")[2],
                    "smoke,editor",
                )
        self.assertEqual(selector.selection_details("push", "a", "b")[2], "smoke")
        for event in ("schedule", "workflow_dispatch"):
            self.assertEqual(selector.selection_details(event, "a", "b")[2], "full")

    def test_g1_area_tests_are_the_groups_tests_that_name_the_screens_identifiers(self):
        data = ui.manifest()
        pool = data["groups"]["editor"] + data["also"]["editor"]
        everything = ui.area_tests([EDITOR_SOURCE], pool)
        self.assertGreater(len(everything), 1)
        self.assertLessEqual({f"KriaUITests/{test}" for test in everything}, set(pool))
        # Only the group's own pool, and nothing for a source with no identifiers.
        self.assertEqual(ui.area_tests([EDITOR_SOURCE], data["groups"]["smoke"][:0]), set())
        self.assertEqual(ui.area_tests([], pool), set())

    # G2 -----------------------------------------------------------------

    def test_g2_a_gone_gate_entry_is_named_by_check_and_selects_nothing(self):
        gone = "KriaUITests/CreationUITests/testThatWasRemoved"
        self._with_manifest(
            lambda data: data["gate"]["creation"]["create"].append(gone)
        )
        self.assertEqual(ui.stale_entries()["gate"], [gone])
        self.assertIn(gone, "\n".join(ui.check()))
        self.assertNotIn(gone, ui.manifest()["gate"]["creation"])
        self.gated(ui.select_groups([CREATION_SOURCE], gate=True)[0])

    def test_g2_a_renamed_gate_test_is_followed(self):
        data = json.loads(ui.MANIFEST.read_text())
        old = data["gate"]["editor"]["chat apply"][0].removeprefix("KriaUITests/")
        new = old.split("/")[0] + "/testItsNewName"
        moved = ui.follow_test_renames(data, {old: new})
        self.assertIn(f"KriaUITests/{new}", data["gate"]["editor"]["chat apply"])
        self.assertNotIn(f"KriaUITests/{old}", data["gate"]["editor"]["chat apply"])
        self.assertTrue(any(line.startswith("gate editor") for line in moved))

    def test_g2_an_invalid_gate_mapping_is_refused(self):
        for edit in (
            lambda data: data.pop("gate"),
            lambda data: data["gate"].pop("projects"),
            lambda data: data["gate"]["editor"].update({"chat apply": []}),
            lambda data: data["gate"].update({"billing": {"create": ["x"]}}),
        ):
            data = json.loads(ui.MANIFEST.read_text())
            edit(data)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "ui-test-groups.json"
                path.write_text(json.dumps(data))
                with self.subTest(edit=edit), patch.object(ui, "MANIFEST", path):
                    with self.assertRaises((ValueError, KeyError)):
                        ui.manifest()
                    # Selection falls back to `full`, which PRs run as smoke.
                    self.assertEqual(
                        ui.select_groups([CREATION_SOURCE], gate=True)[0], "full"
                    )

    # G3 -----------------------------------------------------------------

    def test_g3_every_gate_entry_is_a_real_test_of_its_own_group(self):
        raw = json.loads(ui.MANIFEST.read_text())["gate"]
        data = ui.manifest()
        inventory = ui.discovered()
        journey = set(ui.journey_only())
        for group in ui.FEATURES:
            owned = set(data["groups"][group]) | set(data["also"][group])
            for flow, tests in raw[group].items():
                for test in tests:
                    with self.subTest(group=group, flow=flow, test=test):
                        self.assertIn(test, inventory)
                        self.assertNotIn(test.split("/")[1], journey)
                        self.assertIn(test, owned)
                        self.assertNotIn(test, data["groups"]["smoke"])

    # G4 -----------------------------------------------------------------

    def test_g4_the_manual_benchmark_and_nightly_still_run_whole_groups(self):
        data = ui.manifest()
        for group in ui.FEATURES:
            self.assertEqual(
                ui.expected_tests(f"smoke,{group}"),
                set(
                    data["groups"]["smoke"]
                    + data["groups"][group]
                    + data["also"][group]
                ),
            )
        self.assertEqual(ui.expected_tests("full"), ui.discovered())
        workflow = (ROOT / ".github/workflows/ios.yml").read_text()
        self.assertIn('KRIA_IOS_UI_GROUPS="smoke,$BENCHMARK_UI_GROUP"', workflow)
        self.assertIn("options: [none, creation, projects, editor]", workflow)
        native = workflow.split("- name: Native UI tests (reuse compiled build)", 1)[1]
        native = native.split("- name:", 1)[0]
        self.assertIn("KRIA_IOS_UI_GROUPS: full", native)
        self.assertIn("github.event_name != 'push'", native)
        self.assertNotRegex(workflow, r"\b(?:creation|projects|editor)-gate\b")

    # G5 -----------------------------------------------------------------

    def test_g5_the_nightly_shards_run_every_test_moved_out_of_the_gate(self):
        data = ui.manifest()
        inventory = ui.discovered()
        parts = [
            ui.shard_tests(ui.expected_tests("full"), f"{i}/{ui.MAX_SHARDS}")
            for i in range(1, ui.MAX_SHARDS + 1)
        ]
        self.assertEqual(set().union(*parts), inventory)
        self.assertEqual(sum(map(len, parts)), len(inventory))
        moved = set()
        for group in ui.FEATURES:
            moved |= (
                set(data["groups"][group] + data["also"][group])
                - set(data["groups"]["smoke"])
                - set(data["gate"][group])
            )
        self.assertTrue(moved)
        self.assertLessEqual(moved, inventory)
        selector = load_selector()
        self.assertEqual(selector.ui_shards("schedule", "full"), ui.MAX_SHARDS)
        workflow = (ROOT / ".github/workflows/ios.yml").read_text()
        for index in range(1, ui.MAX_SHARDS + 1):
            self.assertIn(f'"shard":"{index}/{ui.MAX_SHARDS}"', workflow)

    # G6 -----------------------------------------------------------------

    def test_g6_shared_unmapped_and_multi_group_prs_still_run_smoke(self):
        for paths in (
            [],
            [EDITOR_SOURCE, CREATION_SOURCE],
            [EDITOR_SOURCE, "src/apps/ios/Kria/Core/AppState.swift"],
            ["src/apps/ios/Kria/Core/Services.swift"],
            ["src/apps/ios/Kria/Resources/new.png"],
            ["src/apps/ios/project.yml"],
            ["src/apps/ios/Kria/new.swift"],
        ):
            with self.subTest(paths=paths):
                self.assertEqual(ui.select_groups(paths, gate=True)[0], "full")
                self.assertEqual(ui.select_groups(paths)[0], "full")
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn(
            "KRIA_IOS_UI_GROUPS: ${{ needs.changes.outputs.ios_ui_groups == 'full' "
            "&& 'smoke' || needs.changes.outputs.ios_ui_groups }}",
            workflow,
        )

    # G7 -----------------------------------------------------------------

    def test_g7_each_gate_fits_its_budget_and_a_screen_inside_the_area_budget_one_mac(self):
        data = ui.manifest()
        durations = ui.load_durations()
        smoke = sum(ui.weights(set(data["groups"]["smoke"]), durations).values())
        for group in ui.FEATURES:
            gate = sum(ui.weights(set(data["gate"][group]), durations).values())
            with self.subTest(group=group, gate=round(gate)):
                self.assertLessEqual(gate, ui.GATE_BUDGET_SECONDS)
                self.assertLessEqual(
                    smoke + gate + ui.AREA_BUDGET_SECONDS, ui.UNIT_LEG_SECONDS
                )
        largest = (-1.0, "")
        for path, (_, value, _) in gated_screens().items():
            with self.subTest(path=path):
                _, extra = self.gated(value)
                area = sum(
                    ui.weights({f"KriaUITests/{t}" for t in extra}, durations).values()
                )
                if area <= ui.AREA_BUDGET_SECONDS:
                    largest = max(largest, (area, value))
        # The fullest gated selection of a screen inside the area budget stays on
        # the unit leg's Mac: no extra UI leg, and it fits that job (check_pr_legs
        # bound). A larger area keeps all its tests on UI legs of its own (G9).
        selector = load_selector()
        self.assertEqual(selector.ui_shards("pull_request", largest[1]), 1)
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = workflow.split("\n  journey-native:\n", 1)[1]
        limit = int(re.search(r"^    timeout-minutes: (\d+)$", job, re.M)[1]) * 60
        recorded = sum(ui.weights(ui.expected_tests(largest[1]), durations).values())
        self.assertLessEqual(
            max(fixed + pace * recorded for fixed, pace in ui.PR_UNIT_LEGS_SEEN), limit
        )

    # G9 -----------------------------------------------------------------

    def test_g9_a_full_area_budget_never_drops_a_test_of_the_changed_screen(self):
        """G9: past the 5-min area budget the changed screen's other tests were
        dropped without a word (26 of the 66 screens with area tests;
        NativeEditorView.swift kept 9 of 79). Every gated screen now keeps every
        test that names one of its identifiers, plus the gate and smoke, says so
        in the reason when that is over the budget, and still fits the PR legs
        the selector gives it."""
        data = ui.manifest()
        durations = ui.load_durations()
        selector = load_selector()
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = workflow.split("\n  journey-native:\n", 1)[1]
        limit = int(re.search(r"^    timeout-minutes: (\d+)$", job, re.M)[1]) * 60
        over = 0
        for path, (group, value, reason) in gated_screens().items():
            if not ui.parse_selection(value)[0] in ui.GATES:
                continue
            with self.subTest(path=path):
                identifiers = set(ui.IDENTIFIER.findall((ROOT / path).read_text()))
                pool = set(data["groups"][group] + data["also"][group])
                covered = names(data["groups"]["smoke"] + data["gate"][group])
                oracle = set()
                for source in sorted((ROOT / ui.UI_TEST_ROOT).rglob("*.swift")):
                    text = source.read_text()
                    classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", text)
                    if len(classes) != 1:
                        continue
                    for method, body in ui.method_bodies(text).items():
                        test = f"KriaUITests/{classes[0]}/{method}"
                        if test in pool and any(f'"{i}"' in body for i in identifiers):
                            oracle.add(test.removeprefix("KriaUITests/"))
                _, extra = self.gated(value)
                self.assertLessEqual(oracle - covered, set(extra))
                area = sum(ui.weights({f"KriaUITests/{t}" for t in oracle - covered}, durations).values())
                if area > ui.AREA_BUDGET_SECONDS:
                    over += 1
                    self.assertIn("over the 5-min area budget, all kept", reason)
                legs = selector.ui_shards("pull_request", value)
                self.assertLessEqual(legs, ui.PR_MAX_SHARDS)
                tests = ui.expected_tests(value)
                parts = [ui.shard_tests(tests, f"{i}/{legs}", durations, overhead=0) for i in range(1, legs + 1)]
                fullest = max(sum(ui.weights(part, durations, conservative=True).values()) for part in parts)
                seen = ui.PR_UNIT_LEGS_SEEN if legs == 1 else ui.PR_UI_LEGS_SEEN
                self.assertLessEqual(max(fixed + pace * fullest for fixed, pace in seen), limit)
        self.assertGreater(over, 0, "no screen is over the budget: the fallback is untested")
        # Changed methods, changed UI test files and the gate never depend on the budget.
        sample = fixture("editor")
        value, _ = ui.select_groups(
            [EDITOR_SOURCE, sample.path], gate=True, focused={sample.path: {f"{sample.cls}/{sample.methods[0]}"}}
        )
        if ui.parse_selection(value)[0] in ui.GATES:
            self.assertIn(f"{sample.cls}/{sample.methods[0]}", ui.parse_selection(value)[1])

    # G8 -----------------------------------------------------------------

    def test_g8_every_critical_flow_keeps_a_gated_ui_test(self):
        self.assertEqual(
            set(ui.CRITICAL_FLOWS),
            {
                "create",
                "chat apply",
                "save, reopen and undo",
                "preview and export",
                "uploads",
                "permissions",
                "paid execution",
            },
        )
        inventory = ui.discovered()
        flows = ui.gate_flows()
        self.assertLessEqual(set(flows), set(ui.CRITICAL_FLOWS))
        for flow in ui.CRITICAL_FLOWS:
            with self.subTest(flow=flow):
                self.assertTrue(set(flows.get(flow, ())) & inventory)
        # A flow whose last gated test is gone or dropped is named by check.
        self._with_manifest(
            lambda data: [
                flows.pop("preview and export", None) for flows in data["gate"].values()
            ]
        )
        self.assertNotIn("preview and export", ui.gate_flows())
        self.assertTrue(
            any("preview and export" in problem for problem in ui.check()),
            ui.check(),
        )


if __name__ == "__main__":
    unittest.main()
