"""Offline contract for the iOS PR runtime budget and regression coverage."""

from pathlib import Path
import unittest


WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/ios.yml"
CI_WORKFLOW = WORKFLOW.with_name("ci.yml")
TESTFLIGHT_WORKFLOW = WORKFLOW.with_name("testflight.yml")


class IOSWorkflowPolicyTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text()

    def test_pr_builds_the_ui_bundle_only_when_native_ui_inputs_changed(self):
        ci = CI_WORKFLOW.read_text()
        self.assertIn("- name: Build iPhone app and run selected unit tests", ci)
        self.assertIn("needs.changes.outputs.ios_ui == 'false'", ci)
        self.assertIn("needs.changes.outputs.journey_needs_native == 'false'", ci)
        self.assertIn("&& 'unit' || 'prepare-ui'", ci)

    def test_pr_native_checks_use_one_ci_job_and_one_compilation(self):
        ci = CI_WORKFLOW.read_text()
        self.assertNotIn("  pull_request:", self.workflow)
        self.assertIn("  pull_request:", ci)
        self.assertIn("- name: Build iPhone app and run selected unit tests", ci)
        self.assertIn("- name: Run selected iPhone UI scenarios", ci)
        self.assertIn(
            "- name: Reuse the same simulator for selected native journeys", ci
        )
        self.assertNotIn("- name: Build the app and test bundles once", ci)
        self.assertIn("run: python3 scripts/ci/select-tests.py gate ios journey", ci)
        self.assertIn("  ios-contracts:", ci)
        self.assertIn("- name: Verify mobile OpenAPI and shared contracts", ci)
        self.assertIn("needs: [changes, journey, ios-contracts]", ci)
        self.assertIn("  journey-offline:", ci)
        self.assertIn("  journey-offline-batch:", ci)
        self.assertIn("  journey-native:", ci)
        self.assertIn("gate-journey", ci)
        self.assertIn(
            "fixture-bundle-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.sha }}",
            ci,
        )

    def test_portable_only_journeys_do_not_require_a_native_fixture_artifact(self):
        ci = CI_WORKFLOW.read_text()
        for name in (
            "Seal portable fixture inputs for this exact workflow attempt",
            "Transfer fixture inputs and offline evidence",
            "Download this attempt's portable fixture inputs",
            "Check fixture provenance and transferred bytes",
        ):
            step = ci.split(f"- name: {name}", 1)[1].split("- name:", 1)[0]
            condition = step.split("\n        if: ", 1)[1].split("\n", 1)[0]
            with self.subTest(step=name):
                self.assertTrue(
                    condition.strip('"').endswith(
                        "needs.changes.outputs.journey_needs_native == 'true'"
                    ),
                    condition,
                )

    def test_superseded_pr_native_work_can_be_cancelled(self):
        native_job = CI_WORKFLOW.read_text().split("\n  journey-native:\n", 1)[1]
        native_job = native_job.split("\n    runs-on:", 1)[0]
        # Optional preparation jobs can be skipped, but workflow cancellation
        # must stop heavy native work instead of retaining its concurrency slot.
        self.assertIn("!cancelled()", native_job)
        self.assertNotIn("always()", native_job)

    NO_MAC = "needs.changes.outputs.ios_native == 'false' && '"

    def matrix_line(self):
        return next(
            line
            for line in self.workflow.splitlines()
            if "matrix: ${{ fromJSON(" in line
        )

    def no_mac_matrix(self):
        """The legs of a push to main that changed no iPhone or release input
        (KRI-1547): the expression's first case, an explicit `false` only."""
        import json

        expression = self.matrix_line().split("fromJSON(", 1)[1]
        self.assertTrue(expression.startswith(self.NO_MAC), expression[:80])
        literal = expression[len(self.NO_MAC) :].split("' || ", 1)[0]
        return json.loads(literal)["include"]

    def matrices(self):
        """{leg count: legs} from the matrix fromJSON expression, keyed on the
        selector's ios_ui_shards output; the final fallback literal is count 1.
        The leading no-Mac case (`no_mac_matrix`) is not a shard count."""
        import json
        import re

        line = self.matrix_line()
        line = line.replace(
            self.NO_MAC + json.dumps({"include": self.no_mac_matrix()}, separators=(",", ":")) + "' || ",
            "",
            1,
        )
        self.assertNotIn("ios_native", line)
        counts = re.findall(
            r"needs\.changes\.outputs\.ios_ui_shards == '(\d)' &&", line
        )
        literals = re.findall(r"'(\{.*?\})'", line)
        self.assertEqual(len(literals), len(counts) + 1)
        keys = [int(count) for count in counts] + [1]
        self.assertEqual(len(set(keys)), len(keys))
        return {
            count: json.loads(literal)["include"]
            for count, literal in zip(keys, literals)
        }

    def test_required_job_aggregates_native_and_portable_contract_legs(self):
        self.assertIn("ios-tests:", self.workflow)
        self.assertIn("fail-fast: false", self.workflow)
        for legs in self.matrices().values():
            self.assertIn({"lane": "contracts", "runner": "ubuntu-latest"}, legs)
            natives = [leg for leg in legs if leg["lane"] == "native"]
            self.assertTrue(natives)
            self.assertTrue(all(leg["runner"] == "macos-15" for leg in natives))
            # strategy.job-index names the shard artifacts: natives come first.
            self.assertEqual(legs[: len(natives)], natives)
        # A push to main that changed no iPhone or release input keeps the
        # Linux contracts leg and starts no Mac, so it dispatches no TestFlight.
        self.assertEqual(
            self.no_mac_matrix(), [{"lane": "contracts", "runner": "ubuntu-latest"}]
        )
        self.assertIn("runs-on: ${{ matrix.runner }}", self.workflow)
        self.assertIn("needs: [changes, ios-tests]", self.workflow)
        self.assertIn("gate ios ios-tests", self.workflow)

    def test_every_selectable_shard_count_runs_exactly_its_shards(self):
        import sys

        sys.path.insert(0, str(WORKFLOW.parents[2] / "scripts/ios"))
        import ui_tests

        matrices = self.matrices()
        # shard_count can return any count up to MAX_SHARDS; each needs a matrix.
        self.assertEqual(set(matrices), set(range(1, ui_tests.MAX_SHARDS + 1)))
        # One leg keeps the unsharded check name "ios-tests (native, macos-15)".
        self.assertEqual(
            [leg for leg in matrices[1] if leg["lane"] == "native"],
            [{"lane": "native", "runner": "macos-15"}],
        )
        # n legs are exactly shards 1/n..n/n, so their parts cover the selection.
        for count, legs in matrices.items():
            if count == 1:
                continue
            with self.subTest(count=count):
                shards = [leg["shard"] for leg in legs if leg["lane"] == "native"]
                self.assertEqual(shards, [f"{i}/{count}" for i in range(1, count + 1)])
        # The selector's count reaches this workflow through the reusable job.
        changes = (WORKFLOW.parent / "ci-changes.yml").read_text()
        self.assertIn("value: ${{ jobs.select.outputs.ios_ui_shards }}", changes)
        self.assertIn(
            "ios_ui_shards: ${{ steps.select.outputs.ios_ui_shards }}", changes
        )
        ui_step = self.workflow.split(
            "- name: Native UI tests (reuse compiled build)", 1
        )[1]
        self.assertIn(
            "KRIA_IOS_UI_SHARD: ${{ matrix.shard }}", ui_step.split("run:", 1)[0]
        )
        # Exactly one leg per run executes unit tests, saves the shared cache,
        # and writes the PR summary.
        first = "(!matrix.shard || startsWith(matrix.shard, '1/'))"
        self.assertIn(
            f"KRIA_IOS_UNIT_TESTS: ${{{{ {first} && '1' || '0' }}}}", self.workflow
        )
        for step in ("Save Xcode build data", "Report deferred PR UI regression"):
            with self.subTest(step=step):
                condition = self.workflow.split(f"- name: {step}", 1)[1]
                self.assertIn(first, condition.split("\n", 2)[1])

    def test_the_nightly_starts_seven_parts_three_at_a_time_within_two_hours(self):
        """Emir approved seven nightly jobs (2027-01-01) with max-parallel unchanged at 3. Ways it can go wrong: the
        selector asks for seven and the workflow has no seven-leg matrix, so the fallback runs one leg; the matrix
        starts legs that are not 1/7..7/7; the Linux contracts leg moves ahead of the Macs; the cap is raised to
        finish sooner; the 120-minute limit is raised instead of the suite split."""
        import re
        import sys

        sys.path.insert(0, str(WORKFLOW.parents[2] / "scripts/ios"))
        import ui_tests

        count = ui_tests.shard_count("full")
        self.assertEqual(count, 7)
        legs = self.matrices()[count]
        self.assertEqual(
            legs,
            [{"lane": "native", "runner": "macos-15", "shard": f"{i}/7"} for i in range(1, 8)]
            + [{"lane": "contracts", "runner": "ubuntu-latest"}],
        )
        job = self.workflow.split("\n  ios-tests:\n", 1)[1].split("\n  repeat-tests:\n", 1)[0]
        self.assertEqual(re.findall(r"^      max-parallel: (.+)$", job, re.M), ["3"])
        self.assertIn(
            "    timeout-minutes: ${{ matrix.shard && 120 || (github.event_name == 'push' && "
            "github.ref == 'refs/heads/main' && matrix.lane == 'native') && 120 || 75 }}\n",
            job,
        )

    def test_full_regression_never_holds_more_than_three_macs(self):
        """The plan gives five hosted Macs at once. On 2026-11-21 the nightly legs
        and main's own lane kept all of them busy for 65 minutes and two PRs
        waited 43 and 53 minutes for an iPhone job.

        Ways the cap can fail: it is missing; it is above three; it is an
        expression nobody can check offline; it sits on another job; or it is met
        by dropping a leg instead of queueing it (the matrix tests hold the legs).
        """
        import re

        job = self.workflow.split("\n  ios-tests:\n", 1)[1].split("\n    runs-on:", 1)[0]
        strategy = job.split("\n    strategy:\n", 1)[1]
        caps = re.findall(r"^      max-parallel: (.+)$", strategy, re.M)
        self.assertEqual(len(caps), 1, "ios-tests needs one max-parallel")
        self.assertRegex(caps[0], r"^\d+$", "a literal, so this test can read it")
        hosted_macs, kept_free = 5, 2
        self.assertLessEqual(int(caps[0]), hosted_macs - kept_free)
        # The cap must still let the unsharded main lane run both of its legs at once.
        self.assertGreaterEqual(int(caps[0]), len(self.matrices()[1]))

    def test_a_repeat_dispatch_measures_only_the_named_tests(self):
        """KRI-1861: a pass rate for named unit tests on hosted runners. Ways it could fail: the dispatch also starts
        the five-shard regression; the regression's gate turns the run red because it was skipped; the input reaches
        the shell as code; the copies take the Macs PR checks need; a red copy hides the other copies' results."""
        import re

        dispatch = self.workflow.split("  workflow_dispatch:\n", 1)[1].split("\n  push:", 1)[0]
        for name in ("repeat_tests", "repeat_count", "repeat_runners"):
            self.assertIn(f"      {name}:\n", dispatch)
        jobs = {}
        for block in re.split(r"\n(?=  [a-z-]+:\n)", self.workflow.split("\njobs:\n", 1)[1]):
            jobs[block.split(":", 1)[0].strip()] = block
        repeat = jobs["repeat-tests"]
        self.assertIn(
            "    if: github.event_name == 'workflow_dispatch' && inputs.repeat_tests != ''\n", repeat
        )
        self.assertIn("&& !inputs.repeat_tests", jobs["ios-tests"].split("\n    if: ", 1)[1].split("\n", 1)[0])
        self.assertEqual(
            jobs["build-and-test"].split("\n    if: ", 1)[1].split("\n", 1)[0],
            "always() && !inputs.repeat_tests && !inputs.year_recap_lane",
        )
        self.assertIn("      fail-fast: false\n", repeat)
        caps = re.findall(r"^      max-parallel: (\d+)$", repeat, re.M)
        self.assertEqual(len(caps), 1)
        self.assertLessEqual(int(caps[0]), 2, "PR checks keep three of the five hosted Macs")
        step = repeat.split("      - name: Repeat the named unit tests\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("KRIA_IOS_TEST_MODE: repeat\n", step)
        self.assertIn("KRIA_IOS_REPEAT_TESTS: ${{ inputs.repeat_tests }}\n", step)
        self.assertIn("KRIA_IOS_REPEAT_COUNT: ${{ inputs.repeat_count }}\n", step)
        self.assertIn("        run: bash scripts/ios/verify.sh\n", step)
        for line in repeat.splitlines():
            if "inputs." in line and "run:" in line:
                self.fail(f"an input reaches the shell as code: {line.strip()}")
        self.assertNotIn("actions/cache/save", repeat)

    def test_a_year_recap_dispatch_runs_only_ci_yml_s_seeded_lane_on_one_mac(self):
        """KRI-1991: a manual proof of ci.yml's seeded Year Recap lane on one hosted Mac. Ways it could fail:
        the dispatch also starts the seven-shard regression, or its gate turns the run red because it was skipped;
        it takes more than one Mac; its commands drift from ci.yml's recap step, so a green proof proves other
        commands; an input reaches the shell as code; it saves over the build cache main seeds."""
        import re

        dispatch = self.workflow.split("  workflow_dispatch:\n", 1)[1].split("\n  push:", 1)[0] + "\n"
        option = re.search(r"\n      year_recap_lane:\n((?:        .*\n)+)", dispatch)
        self.assertTrue(option, "a year_recap_lane dispatch input")
        self.assertIn("        type: boolean\n", option.group(1))
        self.assertIn("        default: false\n", option.group(1))
        jobs = {}
        for block in re.split(r"\n(?=  [a-z-]+:\n)", self.workflow.split("\njobs:\n", 1)[1]):
            jobs[block.split(":", 1)[0].strip()] = block
        lane = jobs["year-recap-lane"]
        self.assertIn("    if: github.event_name == 'workflow_dispatch' && inputs.year_recap_lane\n", lane)
        self.assertIn("&& !inputs.year_recap_lane", jobs["ios-tests"].split("\n    if: ", 1)[1].split("\n", 1)[0])
        self.assertIn("&& !inputs.year_recap_lane", jobs["build-and-test"].split("\n    if: ", 1)[1].split("\n", 1)[0])
        self.assertIn("    runs-on: macos-15\n", lane)
        self.assertNotIn("strategy:", lane)
        self.assertNotIn("actions/cache/save", lane)
        for line in lane.splitlines():
            if "inputs." in line and "run:" in line:
                self.fail(f"an input reaches the shell as code: {line.strip()}")

        name = "      - name: Verify the year recap on its seeded simulator (KRI-1991)\n"

        def run_block(text):
            step = text.split(name, 1)[1].split("\n      - ", 1)[0]
            return step.split("        run: |\n", 1)[1]

        self.assertEqual(run_block(lane), run_block(CI_WORKFLOW.read_text()))
        build = lane.split("      - name: Build the app and its UI tests\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("KRIA_IOS_TEST_MODE: prepare-ui\n", build)
        self.assertIn('KRIA_IOS_UNIT_TESTS: "0"\n', build)
        self.assertLess(lane.index("Build the app and its UI tests"), lane.index(name.strip()))

    def test_contract_checks_are_portable_and_native_work_stays_on_macos(self):
        contracts = self.workflow.split(
            "- name: Install contract generator dependencies", 1
        )[1].split("- name: Set up Xcode", 1)[0]
        self.assertIn("if: matrix.lane == 'contracts'", contracts)
        self.assertIn("python -m app.cli.kria_contracts --check", contracts)

        native_xcode = self.workflow.split("- name: Set up Xcode", 1)[1]
        self.assertIn("if: matrix.lane == 'native'", native_xcode)
        # PR runs keep the plain artifact name; shard legs add a suffix.
        self.assertIn("|| 'ios-native-test-diagnostics' }}", native_xcode)

    def test_prs_run_a_bounded_ui_subset_and_main_runs_the_full_regression(self):
        ci = CI_WORKFLOW.read_text()
        ui_step = ci.split("- name: Run selected iPhone UI scenarios", 1)[1]
        ui_step = ui_step.split("- name: Reuse the same simulator", 1)[0]
        self.assertIn(
            "if: github.event_name == 'pull_request' && needs.changes.outputs.ios_ui == 'true'",
            ui_step,
        )
        self.assertIn(
            "KRIA_IOS_UI_GROUPS: ${{ needs.changes.outputs.ios_ui_groups == 'full'"
            " && 'smoke' || needs.changes.outputs.ios_ui_groups }}",
            ui_step,
        )
        main_ui = self.workflow.split(
            "- name: Native UI tests (reuse compiled build)", 1
        )[1]
        self.assertIn("KRIA_IOS_UI_GROUPS: full", main_ui)

    def test_smoke_tripwire_covers_creation_to_ready_and_the_editor(self):
        import json

        manifest = json.loads(
            (WORKFLOW.parents[2] / "scripts/ios/ui-test-groups.json").read_text()
        )
        smoke = manifest["smoke"]

        def group_of(test):
            cls = test.split("/")[1]
            return manifest["overrides"].get(test.removeprefix("KriaUITests/")) or (
                manifest["classes"].get(cls)
            )

        self.assertTrue(any(group_of(test) == "creation" for test in smoke))
        self.assertTrue(any(group_of(test) == "editor" for test in smoke))
        # The PR subset must stay bounded.
        self.assertLessEqual(len(smoke), 6)

    def test_main_never_cancels_a_running_ios_build(self):
        # A cancel-on-push policy starved main of finished runs, so TestFlight
        # never received a release.
        self.assertIn("cancel-in-progress: false", self.workflow)
        self.assertNotIn("cancel-in-progress: ${{", self.workflow)

    def test_main_release_and_full_regression_are_separate(self):
        smoke_name = "- name: Smoke UI tests before release"
        release_name = "- name: Release to TestFlight after build, unit and smoke tests"
        before_smoke, rest = self.workflow.split(smoke_name, 1)
        smoke, rest = rest.split(release_name, 1)
        release, full = rest.split("- name: Native UI tests", 1)
        self.assertIn("- name: Build and unit tests", before_smoke)
        self.assertIn("- name: Require named native unit journey tests", before_smoke)
        self.assertIn("KRIA_IOS_UI_GROUPS: smoke", smoke)
        self.assertIn("github.event_name == 'push'", smoke)
        self.assertIn("github.event_name == 'push'", release)
        self.assertIn("github.ref == 'refs/heads/main'", release)
        self.assertIn("github.event_name != 'push'", full)
        self.assertIn("KRIA_IOS_UI_GROUPS: full", full)
        # 18:23 UTC, not night: GitHub starts this repo's schedules 7-9 hours
        # late, so this is what makes the run land in the UK night (KRI-1552).
        self.assertIn('cron: "23 18 * * *"', self.workflow)
        self.assertNotIn("Renew the UI build receipt", self.workflow)
        self.assertEqual(self.workflow.count("gh workflow run testflight.yml"), 1)

    def step(self, name):
        text = self.workflow.split(f"      - name: {name}\n", 1)[1]
        return text.split("\n      - name: ", 1)[0]

    def test_a_failed_unit_step_never_skips_the_nightly_ui_share(self):
        # Shard 1's red unit step skipped its share of the nightly UI suite, so
        # those tests ran on no night (12-17..12-30). Ways the fix can go wrong:
        # the UI step still needs success(); it runs after a cancel (timeout)
        # or a failed build; the unit failure is masked (continue-on-error, an
        # exit 0) so the job ends green; or main, whose release must stop at a
        # red unit step, starts its smoke and TestFlight anyway.
        build = self.step("Build and unit tests")
        ui_step = self.step("Native UI tests (reuse compiled build)")
        self.assertIn(
            "KRIA_IOS_UI_AFTER_UNIT_FAILURE: ${{ (github.event_name == 'schedule'"
            " || github.event_name == 'workflow_dispatch') && '1' || '0' }}",
            build,
        )
        self.assertIn('bash scripts/ios/verify.sh || status=$?', build)
        self.assertIn('echo "ui-build=ready" >> "$GITHUB_OUTPUT"', build)
        self.assertIn('exit "$status"', build)
        self.assertIn(
            "if: ${{ !cancelled() && matrix.lane == 'native' && github.event_name != 'push'"
            " && steps.build-unit.outputs.ui-build == 'ready' }}",
            ui_step,
        )
        job = self.workflow.split("\n  ios-tests:\n", 1)[1].split("\n  repeat-tests:\n", 1)[0]
        self.assertNotIn("continue-on-error", job)
        for name in (
            "Smoke UI tests before release",
            "Release to TestFlight after build, unit and smoke tests",
        ):
            with self.subTest(step=name):
                condition = self.step(name).split("\n", 1)[0]
                self.assertTrue(condition.startswith("        if: matrix.lane == 'native'"), condition)

    def test_the_two_nightlies_are_scheduled_an_hour_apart_ci_first(self):
        # Together they can ask for 8 Macs against a limit of 5, so the journey
        # nightly goes first and the UI nightly follows (KRI-1552).
        self.assertIn('cron: "23 17 * * *"', CI_WORKFLOW.read_text())
        self.assertIn('cron: "23 18 * * *"', self.workflow)

    def test_testflight_skips_a_commit_an_earlier_upload_already_contains(self):
        testflight = TESTFLIGHT_WORKFLOW.read_text()
        # An out-of-order or duplicate dispatch must not downgrade the upload.
        # The executable ancestry cases live in test_upload_provenance.py;
        # keep this workflow contract tied to that resolver and its decision.
        self.assertIn(
            'git show "$GITHUB_SHA:scripts/ios/upload_provenance.py"', testflight
        )
        self.assertIn(
            'provenance="$(python3 "$RUNNER_TEMP/testflight-upload-provenance.py")"',
            testflight,
        )
        self.assertIn('read -r base superseded <<< "$provenance"', testflight)
        self.assertIn('if [ "$superseded" = "true" ]; then', testflight)
        self.assertNotIn("--json databaseId,headSha", testflight)
        self.assertNotIn('base="$HEAD_SHA^"', testflight)


if __name__ == "__main__":
    unittest.main()
