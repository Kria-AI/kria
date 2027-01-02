#!/usr/bin/env python3
"""Conservative UI grouping and verification of actual XCTest result coverage."""

import difflib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).with_name("ui-test-groups.json")
# Median seconds per UI test on GitHub's macos-15 runners; sizes and balances shards.
DURATIONS = Path(__file__).with_name("ui-test-measured-durations.json")
LEGACY_DURATIONS = Path(__file__).with_name("ui-test-durations.json")
# Each extra native leg repeats ~7 minutes of setup and compilation, so a
# selection splits only when one leg would run more than this much recorded UI
# time. Nightly/manual full regression gets up to MAX_SHARDS legs; PRs up to PR_MAX_SHARDS.
SHARD_TARGET_SECONDS = 15 * 60
# Bound fan-out. ios.yml must define a matrix for every count up to this one;
# ci.yml gives each PR shard its own `ui-<i>` leg next to the unit leg.
# The full suite records ~478 min of UI time (2027-01-01), run at 1.11x (median)
# to 1.23x (90th percentile) of it on hosted Macs. Five 120-minute legs needed
# ~124 min each at the median; seven need at most 110 min at the 90th percentile
# of startup, pace and tail together (docs/reviews/kri-1943-ui-test-capacity.md).
# Emir approved seven on 2027-01-01; more Mac time is a new decision.
MAX_SHARDS = 7
# Pull requests keep the earlier cap: three Macs per PR already saturated the
# account's five concurrent macOS runners (docs/runbooks/change-based-ci.md), so
# a five-leg PR would queue behind itself and block main's release lane. Only
# nightly/manual full regression may use MAX_SHARDS.
PR_MAX_SHARDS = 3
# A PR UI leg runs only its shard after a cached compile, so it targets more
# recorded time per Mac than nightly. PR_MAX_SHARDS caps the legs a selection
# gets, so a leg of the editor and creation groups carries more than the target.
# The real bound is the job's timeout: test_pr_ui_legs_finish_inside_their_job
# checks the legs a PR really runs.
PR_SHARD_TARGET_SECONDS = 45 * 60
# A single leg shares its Mac with the build and the unit tests, so it takes no
# more recorded time than this (smoke, projects: up to 15 min today). That other
# work grows with the unit suite and took up to 88 min on a slow Mac. A longer
# selection moves to Macs of its own.
UNIT_LEG_SECONDS = 35 * 60
# The slowest hosted PR legs seen up to 2026-12-28, as (seconds of the job outside
# its UI tests, running seconds per recorded second of those tests). None of the 46
# UI legs since 12-23 was slower in both at once than one of these pairs.
PR_UI_LEGS_SEEN = ((22.5 * 60, 1.25), (29.5 * 60, 1.15))
# The same for the 80 unit legs since 12-21 that also ran UI tests, both at their
# slowest together.
PR_UNIT_LEGS_SEEN = ((88 * 60, 1.3),)
# Shard 1 of ios.yml also runs the unit suite; PR UI legs pass 0. Measured on
# the nightly, 12-17..12-31: from job start to the UI step, shard 1 took a median
# 52.1 min (17 legs), the other shards 7.75 (62), so 44 min more. At the old
# 7 min shard 1 ran past its 120-minute job every night it got a Mac.
UNIT_OVERHEAD_SECONDS = 44 * 60
FEATURES = ("creation", "projects", "editor")
# Accessibility identifiers of the editor's own controls start with this.
EDITOR_CONTROL = '"native-editor-'
FOCUSED = tuple(f"smoke,{group}" for group in FEATURES)
# A pull request mapped to a feature group runs that group's merge gate, not the
# whole group: smoke, the group's `gate` tests (one or more per critical flow),
# the UI tests of the changed area and the test methods it edited. The whole
# group runs in the nightly regression (ios.yml `full`) and on manual dispatch
# (`benchmark_ui_group`), which still select `smoke,<group>`.
GATES = tuple(f"{group}-gate" for group in FEATURES)
GATED = tuple(f"smoke,{gate}" for gate in GATES)
# The flows every pull request's merge gate keeps at least one UI test for
# (smoke and the three groups' gates together).
CRITICAL_FLOWS = (
    "create",
    "chat apply",
    "save, reopen and undo",
    "preview and export",
    "uploads",
    "permissions",
    "paid execution",
)
# Recorded seconds a gated selection may add for the changed area (identifiers the
# changed screen declares). The whole group still runs nightly.
AREA_BUDGET_SECONDS = 5 * 60
# Recorded seconds one group's gate may take: with smoke and the area budget it
# keeps a gated PR's UI on the unit leg's Mac.
GATE_BUDGET_SECONDS = 8 * 60
UI_TEST_ROOT = "src/apps/ios/Tests/KriaUITests/"
SWIFT_TEST_ROOT = "src/apps/ios/Tests/"
SWIFT_PATH = re.compile(r"src/apps/ios/Tests/[\w/.-]+\.swift")
TEST_ID = re.compile(r"[A-Za-z_]\w*/test\w+")
# Members of the single XCTestCase class sit at exactly four spaces. Test bodies
# (including nested helpers) are indented further; file scope is at column 0.
TEST_METHOD = re.compile(r"    (?:@[\w.]+(?:\([^)]*\))?\s+)*func\s+(test\w+)\s*\(")
MEMBER = re.compile(
    r"    (?:@[\w.]+(?:\([^)]*\))?\s+)*"
    r"(?:(?:private|fileprivate|internal|public|open|override|static|final|class"
    r"|nonisolated|mutating|lazy|weak|convenience|required)\s+)*"
    r"(?:func|var|let|init|deinit|subscript|struct|enum|class|actor|typealias)\b"
)


def parse_selection(value):
    """Split a focused value into (feature group or None, changed test ids).

    Grammar: "smoke" [",<feature>"] {",<Class>/<testMethod>"}, with test ids
    sorted and unique so every selection has one canonical spelling.
    """
    tokens = value.split(",") if isinstance(value, str) else []
    if not tokens or tokens[0] != "smoke":
        raise ValueError(f"Invalid iOS UI groups: {value!r}")
    group = tokens[1] if len(tokens) > 1 and tokens[1] in FEATURES + GATES else None
    tests = tokens[2:] if group else tokens[1:]
    if any(not TEST_ID.fullmatch(test) for test in tests) or tests != sorted(
        set(tests)
    ):
        raise ValueError(f"Invalid iOS UI groups: {value!r}")
    return group, tuple(tests)


def validate_groups(value):
    """Selector output: none, full, smoke plus one group and/or changed tests."""
    if value in ("none", "full"):
        return value
    group, tests = parse_selection(value)
    if not group and not tests:
        raise ValueError(f"Invalid iOS UI groups: {value!r}")
    return value


def validate_execution(value):
    """Selector output plus "smoke": the PR tripwire when the selector wants full."""
    if value != "smoke":
        validate_groups(value)
    return value


def manifest(root=ROOT):
    """Groups derived from the UI test sources, plus the hand-kept inputs.

    The file holds only what source cannot say: each XCTestCase class's feature
    group (`classes`), the few tests that differ from it (`overrides`), the tests
    that also run with a second group because they cross into its screens
    (`also`), the smoke subset, and which app sources map to a group. A test method added,
    renamed or removed inside a classified class needs no edit; an entry that
    names a test that is gone is ignored here and reported by `check`. A class absent
    from `classes` is not silently skipped: its tests join smoke, which every
    selection runs, until `make sync-test-registries` reports it to classify.
    """
    data = json.loads(MANIFEST.read_text())
    classes, overrides = data["classes"], data["overrides"]
    inventory = discovered(root)
    names = {test.removeprefix("KriaUITests/") for test in inventory}
    if (
        not set(classes.values()) <= set(FEATURES)
        or not set(overrides.values()) <= set(FEATURES)
        or len(data["smoke"]) != len(set(data["smoke"]))
    ):
        raise ValueError("Invalid UI group manifest")
    if not set(data["sources"].values()) <= set(FEATURES):
        raise ValueError("Invalid source mapping")
    also_entries = data.get("also", {})
    if not set(also_entries.values()) <= set(FEATURES):
        raise ValueError("Invalid second-group mapping")
    # An entry for a test that is gone selects nothing; `check` names it. Selection
    # keeps working so a rename cannot turn a PR's UI leg red without a message.
    overrides = {name: group for name, group in overrides.items() if name in names}
    smoke = [test for test in data["smoke"] if test in inventory]
    groups = {group: [] for group in FEATURES}
    unclassified = []
    for test in sorted(inventory):
        name = test.removeprefix("KriaUITests/")
        group = overrides.get(name) or classes.get(name.split("/")[0])
        (groups[group] if group else unclassified).append(test)
    for group, tests in groups.items():
        if not tests:
            raise ValueError(f"Empty or invalid UI group: {group}")
    groups["smoke"] = sorted(smoke) + unclassified
    # A test's one group stays in `groups` (file_group needs a file to resolve to a single
    # group). `also` adds tests to a second group's selection without moving them.
    also = {group: [] for group in FEATURES}
    for name, group in sorted(also_entries.items()):
        test = f"KriaUITests/{name}"
        if test in inventory and test not in groups[group]:
            also[group].append(test)
    return {
        "groups": groups,
        "also": also,
        "gate": gate_tests(data, inventory),
        "sources": data["sources"],
        "unclassified": sorted({test.split("/")[1] for test in unclassified}),
    }


def gate_tests(data, inventory):
    """Each group's merge-gate tests that still exist. A gone entry selects
    nothing here (selection keeps working) and `check` names it."""
    gate = data.get("gate", {})
    if set(gate) != set(FEATURES) or not all(
        isinstance(flows, dict)
        and flows
        and all(isinstance(tests, list) and tests for tests in flows.values())
        for flows in gate.values()
    ):
        raise ValueError("Invalid merge-gate mapping")
    return {
        group: sorted(
            {test for tests in gate[group].values() for test in tests if test in inventory}
        )
        for group in FEATURES
    }


def gate_flows(data=None):
    """Critical flow -> merge-gate tests across every group's gate."""
    data = data or json.loads(MANIFEST.read_text())
    flows = {}
    for group in FEATURES:
        for flow, tests in data["gate"][group].items():
            flows.setdefault(flow, set()).update(tests)
    return flows


def journey_only():
    """UI test classes that a journey runs itself, because they need inputs it prepares or to
    keep a group within its time, each with that journey's id. They run only in the journey's
    own ci.yml step, never in a group, the smoke fallback or `full`."""
    return json.loads(MANIFEST.read_text()).get("journey_only", {})


def discovered(root=ROOT, include_journeys=False):
    """One XCTestCase class per file; unfamiliar source shapes force full coverage.
    Journey-only classes are left out unless `include_journeys`."""
    tests = set()
    for path in (root / "src/apps/ios/Tests/KriaUITests").rglob("*.swift"):
        source = path.read_text()
        methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", source)
        if not methods:
            continue
        classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", source)
        if len(classes) != 1 or len(methods) != len(set(methods)):
            raise ValueError(f"Unrecognized XCTest layout: {path}")
        tests.update(f"KriaUITests/{classes[0]}/{name}" for name in methods)
    if not tests:
        raise ValueError("No UI tests discovered")
    if include_journeys:
        return tests
    skip = set(journey_only())
    return {test for test in tests if test.split("/")[1] not in skip}


def journey_only_problems(root=ROOT, journeys=None, workflow=None):
    """A journey-only class that is gone, or that no needs_native journey names test by test,
    or that no ci.yml step runs, would never run."""
    rows = json.loads(
        (journeys or ROOT / "scripts/ci/journey-manifest.json").read_text()
    )["journeys"]
    workflow = (
        (ROOT / ".github/workflows/ci.yml").read_text() if workflow is None else workflow
    )
    inventory = discovered(root, include_journeys=True)
    problems = []
    for name, journey in sorted(journey_only().items()):
        tests = {test for test in inventory if test.split("/")[1] == name}
        if not tests:
            problems.append(f"journey-only UI test class {name!r} no longer exists")
            continue
        row = next((row for row in rows if row["id"] == journey), None)
        named = set(row.get("xctests", [])) if row and row.get("needs_native") else set()
        if not tests <= named:
            problems.append(
                f"journey-only UI tests {sorted(tests - named)} are not xctests of the "
                f"needs_native journey {journey!r} in scripts/ci/journey-manifest.json"
            )
        if f"-only-testing:KriaUITests/{name}" not in workflow:
            problems.append(
                f"no ci.yml step runs the journey-only UI tests of {name!r} "
                f"(-only-testing:KriaUITests/{name})"
            )
    return problems


def stale_entries(root=ROOT):
    """Hand-kept entries that name a class, test or source that no longer exists."""
    data = json.loads(MANIFEST.read_text())
    inventory = discovered(root)
    names = {test.removeprefix("KriaUITests/") for test in inventory}
    classes = {name.split("/")[0] for name in names}
    return {
        "classes": sorted(set(data["classes"]) - classes),
        "overrides": sorted(set(data["overrides"]) - names),
        "also": sorted(set(data.get("also", {})) - names),
        "smoke": sorted(set(data["smoke"]) - inventory),
        "gate": sorted(
            {
                test
                for flows in data.get("gate", {}).values()
                for tests in flows.values()
                for test in tests
            }
            - inventory
        ),
        "sources": sorted(
            path for path in data["sources"] if not (root / path).is_file()
        ),
    }


def check(root=ROOT, base=None, journeys=None, after_sync=False):
    """Problems that would make UI selection wrong or fall back to full, each with its fix."""
    try:
        stale = stale_entries(root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"UI registry unreadable: {error}"]
    problems = [
        f"ui-test-groups.json {kind} entry {name!r} no longer exists"
        for kind, names in stale.items()
        for name in names
    ]
    try:
        manifest(root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        problems.append(f"UI registry unreadable: {error}")
    problems += gate_problems(root)
    problems += [
        f"UI test {name} uses editor controls (an identifier starting {EDITOR_CONTROL!r}) but "
        "runs only with its own group: add it to `also` in scripts/ios/ui-test-groups.json "
        'as "editor", so a change to the editor runs it'
        for name in editor_crossers(root)
    ]
    problems += stale_followers(root, base, journeys)
    problems += missing_swift_files(root, journeys)
    problems += journey_only_problems(root)
    if problems and after_sync:
        problems.append(
            "`make sync-test-registries` followed every rename it could and these "
            "remain: edit or delete each named entry by hand in "
            "scripts/ios/ui-test-groups.json or the named file (a removed test, or a "
            "method renamed in the same edit that added or removed another)"
        )
    elif problems:
        problems.append(
            "Fix: run `make sync-test-registries` to follow renamed UI test files, "
            "classes and methods into the registry, workflows and self-tests (stage a "
            "file rename first); delete an entry whose test was removed"
        )
    return problems


def gate_problems(root=ROOT):
    """A critical flow with no existing merge-gate test, a gate flow that is not
    critical, or a gate test outside its own group: each would let a PR skip a
    flow it must prove (CRITICAL_FLOWS)."""
    try:
        data = json.loads(MANIFEST.read_text())
        flows = gate_flows(data)
        owned = manifest(root)
        inventory = discovered(root)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    problems = [
        f"critical flow {flow!r} has no merge-gate UI test that exists: add one to "
        "`gate` in scripts/ios/ui-test-groups.json"
        for flow in CRITICAL_FLOWS
        if not flows.get(flow, set()) & inventory
    ]
    problems += [
        f"merge-gate flow {flow!r} is not one of ui_tests.CRITICAL_FLOWS"
        for flow in sorted(set(flows) - set(CRITICAL_FLOWS))
    ]
    for group in FEATURES:
        mine = set(owned["groups"][group]) | set(owned["also"][group])
        problems += [
            f"merge-gate test {test} of {group} is not a {group} test: the gate "
            "must be part of the group the nightly runs in full"
            for test in sorted(owned["gate"][group])
            if test not in mine
        ]
    return problems


def editor_crossers(root=ROOT):
    """Tests outside the editor group whose own body names an editor control and
    that no editor selection runs.

    A change to the editor selects the editor group. A creation or slide-post test
    that crosses into editor screens was left out of that selection: PR #2518
    changed the editor's Save and its checks went green without the one UI test
    that had shown the bug (`DesignPickerUITests`, group creation).

    The rule reads only the test method's own text. A test that reaches the editor
    through a helper is not seen: of 25 such tests found in the steps of a full
    run (45426669125), 16 name a control themselves. The others are listed by hand.
    """
    try:
        data = manifest(root)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    runs_with_editor = set(data["groups"]["editor"]) | set(data["also"]["editor"])
    found = []
    for path in sorted((root / UI_TEST_ROOT).rglob("*.swift")):
        source = path.read_text()
        classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", source)
        if len(classes) != 1 or classes[0] in journey_only():
            continue
        for name, body in method_bodies(source).items():
            test = f"KriaUITests/{classes[0]}/{name}"
            if EDITOR_CONTROL in body and test not in runs_with_editor:
                found.append(f"{classes[0]}/{name}")
    return found


def unclassified(root=ROOT):
    return manifest(root)["unclassified"]


def inventory_matches(root=ROOT):
    """Whether the registry still describes this tree well enough to select from."""
    try:
        manifest(root)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def git_changes(base, root=ROOT):
    """(status letter, old path, new path) for every file changed since `base`."""
    raw = (
        subprocess.run(
            ["git", "diff", "-M", "--name-status", "-z", base],
            cwd=root,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .split("\0")
    )
    changes, index = [], 0
    while index < len(raw) and raw[index]:
        if raw[index].startswith("R"):
            changes.append(("R", raw[index + 1], raw[index + 2]))
            index += 3
        else:
            changes.append((raw[index][0], raw[index + 1], raw[index + 1]))
            index += 2
    return changes


def git_renames(base, root=ROOT):
    return {old: new for status, old, new in git_changes(base, root) if status == "R"}


CLASS_DECLARATION = re.compile(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b")


def method_bodies(text):
    """Each test method's source up to the next `func`, with its own name blanked."""
    starts = [
        (m.start(), m.group(1)) for m in re.finditer(r"\bfunc\s+(test\w+)\s*\(", text)
    ]
    ends = [at for at, _ in starts[1:]] + [len(text)]
    return {
        name: text[at:end].replace(name, "", 1) for (at, name), end in zip(starts, ends)
    }


def is_same_test(old_body, new_body):
    return difflib.SequenceMatcher(None, old_body, new_body).ratio() >= 0.8


def renamed_tests(before, after):
    """`Class/method` renames between two versions of one single-class Swift test file.

    A class rename maps every method; a method rename is followed only when the
    method count is unchanged and each differing position is a rename whose body
    is still the same test (similarity >= 0.8), so an added, removed or replaced
    test is never mistaken for one.
    """
    old_classes = CLASS_DECLARATION.findall(before)
    new_classes = CLASS_DECLARATION.findall(after)
    if len(old_classes) != 1 or len(new_classes) != 1:
        return {}
    old_methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", before)
    new_methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", after)
    old_bodies, new_bodies = method_bodies(before), method_bodies(after)
    pairs = dict(zip(old_methods, new_methods))
    if len(old_methods) != len(new_methods) or any(
        old != new
        and (
            old in new_methods
            or new in old_methods
            or not is_same_test(old_bodies[old], new_bodies[new])
        )
        for old, new in pairs.items()
    ):
        pairs = {method: method for method in old_methods if method in new_methods}
    return {
        f"{old_classes[0]}/{old}": f"{new_classes[0]}/{pairs[old]}"
        for old in old_methods
        if old in pairs
        and f"{old_classes[0]}/{old}" != f"{new_classes[0]}/{pairs[old]}"
    }


def follow_test_renames(data, renames):
    """Apply `Class/method` renames to the group manifest; return what moved."""
    changed = []
    for old, new in renames.items():
        old_class, new_class = old.split("/")[0], new.split("/")[0]
        if old_class != new_class and old_class in data["classes"]:
            data["classes"][new_class] = data["classes"].pop(old_class)
            changed.append(f"class {old_class} -> {new_class}")
        if old in data["overrides"]:
            data["overrides"][new] = data["overrides"].pop(old)
            changed.append(f"{old} -> {new}")
        if old in data.get("also", {}):
            data["also"][new] = data["also"].pop(old)
            changed.append(f"also {old} -> {new}")
        smoke = [
            f"KriaUITests/{new}" if test == f"KriaUITests/{old}" else test
            for test in data["smoke"]
        ]
        if smoke != data["smoke"]:
            data["smoke"] = smoke
            changed.append(f"smoke {old} -> {new}")
        for group, flows in data.get("gate", {}).items():
            for flow, tests in flows.items():
                moved = [
                    f"KriaUITests/{new}" if test == f"KriaUITests/{old}" else test
                    for test in tests
                ]
                if moved != tests:
                    flows[flow] = moved
                    changed.append(f"gate {group} {old} -> {new}")
    return changed


def test_renames(base, root=ROOT):
    """`Class/method` renames in the Swift tests between `base` and the working tree."""
    renames = {}
    for status, old, new in git_changes(base, root):
        if (
            old.startswith(SWIFT_TEST_ROOT)
            and new.startswith(SWIFT_TEST_ROOT)
            and status in "MR"
            and new.endswith(".swift")
        ):
            before = subprocess.run(
                ["git", "show", f"{base}:{old}"],
                cwd=root,
                capture_output=True,
                text=True,
            ).stdout
            renames.update(renamed_tests(before, (root / new).read_text()))
    return renames


def swift_name_pattern(test):
    return re.compile(rf"(?<!\w){re.escape(test)}(?!\w)")


HAND_NAMED_SWIFT_TESTS = (
    "scripts/ci/journey-gate.py",
    "scripts/ios/render_evidence.py",
    # The slow unit proofs a PR may skip, by Class/method (render_evidence.py).
    "scripts/ios/unit-test-measured-durations.json",
)


def swift_followers(root, journeys=None):
    """Files that name a Swift test as `Class/method`: the journey manifest, the
    workflows' native steps, the self-tests, the helper scripts that print
    xcodebuild commands and the scripts that keep native test names in code."""
    files = [journeys or root / "scripts/ci/journey-manifest.json"]
    for pattern in (
        ".github/workflows/*.yml",
        "scripts/ios/tests/*.py",
        "scripts/ci/test_*.py",
        "scripts/ios/*.py",
        "scripts/ios/*.sh",
    ):
        files += sorted(root.glob(pattern))
    files += [root / name for name in HAND_NAMED_SWIFT_TESTS]
    unique = dict.fromkeys(
        path
        for path in files
        if path.is_file() and path != root / "scripts/ios/ui_tests.py"
    )
    return list(unique)


def bare_followers(root):
    """Files that also quote a bare class or `func` name outside `Class/method`."""
    return [
        *sorted((root / "scripts/ios/tests").glob("*.py")),
        *(root / name for name in HAND_NAMED_SWIFT_TESTS if (root / name).is_file()),
    ]


def bare_renames(renames):
    """Class names and `func` names that changed, for the self-tests that quote
    real tests outside the `Class/method` spelling."""
    classes, methods = {}, {}
    for old, new in renames.items():
        (old_class, old_method), (new_class, new_method) = (
            old.split("/"),
            new.split("/"),
        )
        if old_class != new_class:
            classes[old_class] = new_class
        if old_method != new_method:
            methods[old_method] = new_method
    return classes, methods


def bare_patterns(renames):
    classes, methods = bare_renames(renames)
    yield from (
        (swift_name_pattern(old), new, old) for old, new in sorted(classes.items())
    )
    yield from (
        (re.compile(rf"(?<=func ){re.escape(old)}(?!\w)"), new, old)
        for old, new in sorted(methods.items())
    )


def missing_swift_files(root, journeys=None):
    """Swift test files that a workflow or self-test names by path but are gone."""
    problems = []
    fixtures = set(root.glob("scripts/ci/test_*.py"))
    for path in swift_followers(root, journeys):
        if path in fixtures:
            continue
        for name in sorted(set(SWIFT_PATH.findall(path.read_text()))):
            if not (root / name).is_file():
                problems.append(
                    f"{path.relative_to(root).as_posix()} names {name}, which does not exist"
                )
    return problems


def stale_followers(root, base=None, journeys=None):
    """Followers that still name a test git renamed since `base`."""
    try:
        base = (
            base
            or subprocess.run(
                ["git", "merge-base", "HEAD", "origin/main"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        renames = test_renames(base, root)
    except (OSError, subprocess.CalledProcessError):
        return []
    problems = []
    for path in swift_followers(root, journeys):
        text = path.read_text()
        for old, new in sorted(renames.items()):
            if swift_name_pattern(old).search(text):
                problems.append(
                    f"{path.relative_to(root).as_posix()} still names {old!r}, "
                    f"which git renamed to {new!r}"
                )
    for path in bare_followers(root):
        text = path.read_text()
        for pattern, new, old in bare_patterns(renames):
            if pattern.search(text):
                problems.append(
                    f"{path.relative_to(root).as_posix()} still names {old!r}, "
                    f"which git renamed to {new!r}"
                )
    return problems


def sync(root=ROOT, base=None, journeys=None):
    """Follow git renames of files, classes and test methods into the hand-kept
    entries (and every file that names the test); return what changed."""
    if base is None:
        base = subprocess.run(
            ["git", "merge-base", "HEAD", "origin/main"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    data = json.loads(MANIFEST.read_text())
    changed = []
    for status, old, new in git_changes(base, root):
        if old in data["sources"] and new not in data["sources"] and status == "R":
            data["sources"][new] = data["sources"].pop(old)
            changed.append(f"{old} -> {new}")
    renames = test_renames(base, root)
    changed += follow_test_renames(data, renames)
    followers_bare = set(bare_followers(root))
    for path in swift_followers(root, journeys):
        text = original = path.read_text()
        for old, new in renames.items():
            text, count = swift_name_pattern(old).subn(new, text)
            if count:
                changed.append(
                    f"{path.relative_to(root).as_posix()}: {old} -> {new} ({count})"
                )
        if path in followers_bare:
            for pattern, new, old in bare_patterns(renames):
                text, count = pattern.subn(new, text)
                if count:
                    changed.append(
                        f"{path.relative_to(root).as_posix()}: {old} -> {new} ({count})"
                    )
        if text != original:
            path.write_text(text)
    data["classes"] = dict(sorted(data["classes"].items()))
    if "also" in data:
        data["also"] = dict(sorted(data["also"].items()))
    MANIFEST.write_text(json.dumps(data, indent=2) + "\n")
    return changed


def changed_tests(source, lines):
    """Test methods ("Class/testName") containing every changed line, else None.

    `lines` are 1-based line numbers of `source` touched by the diff. Any change
    outside a test method body (imports, properties, setUp, private helpers, a
    comment at column 0, file-scope code) or an unfamiliar layout returns None,
    so the caller falls back to the file's whole feature group.
    """
    classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", source)
    text = source.splitlines()
    methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", source)
    if (
        len(classes) != 1
        or not lines
        or sum(1 for line in text if TEST_METHOD.match(line)) != len(methods)
    ):
        return None
    owners, owner = [], None
    for line in text:
        if re.match(r"\S", line):
            owner = None
        elif match := TEST_METHOD.match(line):
            owner = match.group(1)
        elif MEMBER.match(line):
            owner = ""
        owners.append(owner)
    tests = set()
    for number in lines:
        if not 1 <= number <= len(owners) or not owners[number - 1]:
            return None
        tests.add(f"{classes[0]}/{owners[number - 1]}")
    return tests


def journey_file(path, root=ROOT):
    """Whether `path` is the test file of a journey-only class: its journey selects its step."""
    if not path.startswith(UI_TEST_ROOT) or not (root / path).is_file():
        return False
    classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", (root / path).read_text())
    return len(classes) == 1 and classes[0] in journey_only()


def file_group(path, data, root=ROOT):
    """Feature group owning every test of a self-contained UI test file, else None.

    The file must hold one XCTestCase class and nothing at file scope but
    imports, that class, its extensions and private declarations: a shared
    helper (a struct or enum other files call) can change tests outside the
    file, so it keeps an explicit mapping or selects full.
    """
    if not path.startswith(UI_TEST_ROOT):
        return None
    source = (root / path).read_text()
    classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", source)
    methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", source)
    if len(classes) != 1 or not methods:
        return None
    own = re.compile(
        r"(?:import\s|//|/\*|\*|\}|#(?:if|elseif|else|endif)\b|@\w+(?:\([^)]*\))?\s*$"
        r"|(?:private|fileprivate)\s"
        r"|(?:@\w+(?:\([^)]*\))?\s+)*(?:final\s+)?"
        rf"(?:class\s+{classes[0]}\s*:\s*XCTestCase\b|extension\s+{classes[0]}\b))"
    )
    if any(
        re.match(r"\S", line) and not own.match(line) for line in source.splitlines()
    ):
        return None
    tests = {f"KriaUITests/{classes[0]}/{name}" for name in methods}
    groups = {group for group in FEATURES if tests & set(data["groups"][group])}
    return groups.pop() if len(groups) == 1 else None


def select_groups(paths, root=ROOT, focused=None, gate=False):
    """Caller passes only paths that selected UI coverage, including deleted paths.

    `focused` optionally maps a changed UI test source to the test methods its
    diff touched (see changed_tests); such a file selects only those tests.
    With `gate` (pull requests) a feature group selects its merge gate
    (`smoke,<group>-gate`) plus, as explicit test ids, every test of a changed
    UI test file and the changed area's tests (area_tests); without it, the
    whole group (`smoke,<group>`). A changed UI test file that `sources` maps
    (it holds helpers other files call, or tests of more than one group) keeps
    the whole group even with `gate`: its change can reach tests outside it.
    """
    try:
        data = manifest(root)
        sources = data["sources"]
        inventory = discovered(root)
        if not paths:
            return "full", "Shared, deleted, or unmapped UI input changed."
        groups, tests, area_sources, file_tests = set(), set(), [], set()
        whole = not gate
        journey_files = {path for path in paths if journey_file(path, root)}
        for path in paths:
            changed = (focused or {}).get(path)
            if path in journey_files:
                continue
            if not (root / path).is_file():
                return "full", "Shared, deleted, or unmapped UI input changed."
            # Method-level focus needs no mapping: it names the tests it changed.
            if changed and {f"KriaUITests/{test}" for test in changed} <= inventory:
                tests |= changed
            elif path in sources:
                groups.add(sources[path])
                if path.startswith(UI_TEST_ROOT):
                    whole = True
                else:
                    area_sources.append(path)
            elif group := file_group(path, data, root):
                groups.add(group)
                # Its helpers changed: every test in the file is the changed area.
                file_tests |= {
                    test.removeprefix("KriaUITests/")
                    for test in data["groups"][group]
                    if test.split("/")[1] in file_classes(root / path)
                }
            else:
                return "full", "Shared, deleted, or unmapped UI input changed."
        if len(groups) > 1:
            return "full", "Multiple native feature groups changed."
        group = groups.pop() if groups else None
        gated = bool(group) and not whole
        area = set()
        if gated:
            covered = {
                test.removeprefix("KriaUITests/")
                for test in data["groups"]["smoke"] + data["gate"][group]
            }
            pool = data["groups"][group] + data["also"][group]
            file_tests -= covered
            area = area_tests(area_sources, pool, root) - covered - file_tests - tests
            tests = (tests - covered) | file_tests | area
        elif group:
            covered = {
                test.removeprefix("KriaUITests/")
                for test in data["groups"][group] + data["also"][group]
            }
            tests -= covered
        token = f"{group}-gate" if gated else group
        value = ",".join(["smoke", *([token] if token else []), *sorted(tests)])
        if gated:
            reason = f"Smoke plus the {group} merge gate"
            if file_tests:
                reason += f" plus {len(file_tests)} test(s) of the changed UI test files"
            if area:
                reason += f" plus {len(area)} UI test(s) of the changed screens"
        else:
            reason = f"Smoke plus affected {group} UI tests" if group else "Smoke"
            if group and gate:
                reason += " (a changed UI test file is mapped: its change can reach other files' tests)"
        if changed_methods := tests - area - (file_tests if gated else set()):
            reason += f" plus {len(changed_methods)} changed UI test method(s)"
        return value, reason + "."
    except (OSError, ValueError, KeyError, TypeError):
        return "full", "UI manifest unavailable or invalid."


def file_classes(path):
    return set(re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", path.read_text()))


IDENTIFIER = re.compile(r'accessibilityIdentifier\(\s*"([^"\\]{8,})"\s*\)')


def area_tests(sources, candidates, root=ROOT, durations=None, budget=AREA_BUDGET_SECONDS):
    """UI tests ("Class/test") of the changed screens: methods whose own body
    names an accessibility identifier one of `sources` declares, most matching
    identifiers first, then shortest, up to `budget` recorded seconds.

    Deterministic for one checkout. Tests past the budget run in the nightly
    regression with the rest of the group.
    """
    identifiers = set()
    for source in sources:
        identifiers |= set(IDENTIFIER.findall((root / source).read_text()))
    if not identifiers:
        return set()
    candidates = set(candidates)
    scored = []
    for path in sorted((root / UI_TEST_ROOT).rglob("*.swift")):
        text = path.read_text()
        classes = re.findall(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b", text)
        if len(classes) != 1:
            continue
        for name, body in method_bodies(text).items():
            test = f"KriaUITests/{classes[0]}/{name}"
            if test not in candidates:
                continue
            hits = sum(1 for identifier in identifiers if f'"{identifier}"' in body)
            if hits:
                scored.append((test, hits))
    weight = weights({test for test, _ in scored}, durations)
    chosen, spent = set(), 0.0
    for test, hits in sorted(scored, key=lambda item: (-item[1], weight[item[0]], item[0])):
        if spent + weight[test] > budget:
            continue
        chosen.add(test.removeprefix("KriaUITests/"))
        spent += weight[test]
    return chosen


def expected_tests(value, root=ROOT):
    validate_execution(value)
    if value == "none":
        raise ValueError("UI execution cannot select none")
    if value == "full":
        return discovered(root)
    data = manifest(root)
    group, tests = parse_selection(value)
    selected = {f"KriaUITests/{test}" for test in tests}
    unknown = selected - discovered(root)
    if unknown:
        raise ValueError(f"Unknown UI tests selected: {sorted(unknown)}")
    if group in GATES:
        return set(data["groups"]["smoke"]) | set(data["gate"][group.removesuffix("-gate")]) | selected
    return (
        set(data["groups"]["smoke"])
        | (set(data["groups"][group]) | set(data["also"][group]) if group else set())
        | selected
    )


def _iter_test_cases(report):
    """Yield (identifier, node) for every Test Case, bundle-qualified like result_tests."""

    def visit(node, bundle=""):
        if node.get("nodeType") in ("UI test bundle", "Unit test bundle"):
            bundle = node["name"].removesuffix(".xctest")
        if node.get("nodeType") == "Test Case":
            identifier = node.get("nodeIdentifier", "").removesuffix("()")
            if identifier.count("/") == 1 or not identifier.startswith(bundle + "/"):
                identifier = bundle + "/" + identifier
            yield identifier, node
        for child in node.get("children", []):
            yield from visit(child, bundle)

    for node in report["testNodes"]:
        yield from visit(node)


def result_tests(report):
    return {
        identifier: node.get("result") for identifier, node in _iter_test_cases(report)
    }


TIME_ALLOWANCE_FAILURE = "exceeded execution time allowance"


def _failure_messages(node):
    """A Test Case's failure messages, whether xcodebuild retried it (Repetition children) or not."""
    messages = []
    for child in node.get("children", []):
        if child.get("nodeType") == "Failure Message":
            messages.append(child.get("name", ""))
        elif child.get("nodeType") == "Repetition" and child.get("result") != "Passed":
            messages += [
                message.get("name", "")
                for message in child.get("children", [])
                if message.get("nodeType") == "Failure Message"
            ]
    return messages


def overrun_tests(report):
    """Test Cases that failed only by running past the execution time allowance.

    xcodebuild restarts the runner and never retries such a test, so it gets one
    attempt where -retry-tests-on-failure gives every other failure three.
    verify.sh reruns exactly these once (KRI-1379).
    """
    overruns = []
    for identifier, node in _iter_test_cases(report):
        messages = _failure_messages(node)
        if (
            node.get("result") != "Passed"
            and messages
            and all(TIME_ALLOWANCE_FAILURE in message for message in messages)
        ):
            overruns.append(identifier)
    return sorted(overruns)


def merged_results(report, rerun=None):
    """Results of the run, with each overrun replaced by its rerun.

    A rerun may only stand in for a test that ran past its allowance: anything
    else in it means the rerun selection was wrong, so it is refused.
    """
    results = result_tests(report)
    if rerun is None:
        return results
    rerun_results = result_tests(rerun)
    stray = rerun_results.keys() - set(overrun_tests(report))
    if stray:
        raise ValueError(
            f"Rerun ran tests that did not run past the time allowance: {sorted(stray)}"
        )
    return results | rerun_results


def flaky_tests(report, rerun=None):
    """Test Cases whose rollup passed but needed at least one retry.

    With -retry-tests-on-failure, a Test Case that eventually passed still
    rolls up to "Passed"; retries are otherwise invisible to verify_results.
    Attempts appear as ordered "Repetition" children ("First Run", "Retry N"),
    each with its own result; a first-try pass has no Repetition children.
    """
    flaky = []
    for identifier, node in _iter_test_cases(report):
        if node.get("result") != "Passed":
            continue
        repetitions = [
            child
            for child in node.get("children", [])
            if child.get("nodeType") == "Repetition"
        ]
        if len(repetitions) <= 1 and all(
            rep.get("result") == "Passed" for rep in repetitions
        ):
            continue
        messages = [
            message.get("name")
            for rep in repetitions
            if rep.get("result") != "Passed"
            for message in rep.get("children", [])
            if message.get("nodeType") == "Failure Message"
        ]
        flaky.append(
            {
                "identifier": identifier,
                "attempts": len(repetitions) or 1,
                "failure_messages": messages,
            }
        )
    if rerun is not None:
        overruns = set(overrun_tests(report))
        first_run = dict(_iter_test_cases(report))
        for identifier, node in _iter_test_cases(rerun):
            if identifier not in overruns or node.get("result") != "Passed":
                continue
            repetitions = [
                child
                for child in node.get("children", [])
                if child.get("nodeType") == "Repetition"
            ]
            flaky.append(
                {
                    "identifier": identifier,
                    "attempts": 1 + (len(repetitions) or 1),
                    "failure_messages": _failure_messages(first_run[identifier])
                    + _failure_messages(node),
                }
            )
    return flaky


def report_flaky(flaky, bundle_path):
    """Surface pass-on-retry tests without ever turning a green verify red.

    Writes flaky-tests.json next to the xcresult bundle (always, even when
    empty), prints a warning line plus a GitHub annotation per flaky test, and
    appends a job-summary section when GITHUB_STEP_SUMMARY is set. Report I/O
    failures are swallowed: they must never fail an otherwise passing verify.
    """
    try:
        report_path = bundle_path.parent / "flaky-tests.json"
        report_path.write_text(json.dumps(flaky, indent=2) + "\n")
        for test in flaky:
            print(
                f"Flaky (passed on retry): {test['identifier']} "
                f"(passed after {test['attempts']} attempts)"
            )
            print(
                f"::warning title=Flaky UI test::{test['identifier']} passed "
                f"only after {test['attempts']} attempts"
            )
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if flaky and summary_path:
            with open(summary_path, "a") as summary:
                summary.write("## Flaky UI tests (passed on retry)\n\n")
                for test in flaky:
                    message = (
                        test["failure_messages"][0]
                        if test["failure_messages"]
                        else "(no failure message captured)"
                    )
                    summary.write(
                        f"- `{test['identifier']}`: passed after "
                        f"{test['attempts']} attempts. First failure: {message}\n"
                    )
                summary.write(
                    "\nRetries keep main green, but each entry above still "
                    "needs its own Linear issue. See "
                    "docs/runbooks/ios-development.md.\n"
                )
    except OSError as error:
        print(f"Note: failed to write flaky-test report: {error}")


def verify_results(report, expected, rerun=None):
    actual = merged_results(report, rerun)
    missing = expected - actual.keys()
    unsuccessful = {
        test for test in expected & actual.keys() if actual[test] != "Passed"
    }
    unexpected = {test for test in actual if test.startswith("KriaUITests/")} - expected
    if missing or unsuccessful or unexpected:
        raise ValueError(
            f"UI coverage mismatch: missing={sorted(missing)}, "
            f"not passed={sorted(unsuccessful)}, unexpected={sorted(unexpected)}"
        )
    return f"Verified {len(expected)} selected UI tests passed."


def parse_shard(spec):
    match = re.fullmatch(r"([1-9])/([1-9])", spec or "")
    if not match or int(match.group(1)) > int(match.group(2)):
        raise ValueError(f"Invalid UI shard: {spec!r}")
    return int(match.group(1)), int(match.group(2))


def load_durations():
    """Keep new feature timings while applying the bulk measured baseline."""
    durations = {}
    for path in (LEGACY_DURATIONS, DURATIONS):
        if path.exists():
            durations.update(json.loads(path.read_text()))
    return durations


def weights(tests, durations=None, *, conservative=False):
    """Use the median for planning and the hosted time bound for dedicated PR legs."""
    if durations is None:
        durations = load_durations()
    known = sorted(float(value) for value in durations.values())
    if known:
        index = int(0.95 * (len(known) - 1)) if conservative else len(known) // 2
        default = known[index]
    else:
        default = 30.0
    return {test: float(durations.get(test, default)) for test in tests}


def shard_count(
    value,
    root=ROOT,
    durations=None,
    target=SHARD_TARGET_SECONDS,
    max_shards=MAX_SHARDS,
):
    """Native legs for an executed selection: one per `target` seconds of
    recorded UI time, at most `max_shards` and never more legs than tests.
    A single leg shares its Mac with the build and the unit tests, so it takes
    at most UNIT_LEG_SECONDS."""
    tests = expected_tests(value, root)
    estimate = sum(weights(tests, durations).values())
    legs = math.ceil(estimate / target)
    if estimate > UNIT_LEG_SECONDS:
        legs = max(2, legs)
    return max(1, min(max_shards, len(tests), legs))


def shard_tests(tests, spec, durations=None, overhead=UNIT_OVERHEAD_SECONDS):
    """This shard's part of a deterministic, duration-balanced partition.

    Every shard computes the same partition from the same checkout, so the
    shards are disjoint and their union is exactly `tests`. Longest tests are
    placed first into the least-loaded shard, so new tests still spread out
    evenly. An empty part is an error: it would verify vacuously.
    """
    index, count = parse_shard(spec)
    # Allocate unmeasured tests at the same 95th percentile the job bound
    # assumes. Otherwise a leg with more new tests can run out of time even
    # when the median estimates are equal. Keep the shard count unchanged.
    weight = weights(tests, durations, conservative=not overhead and count > 1)
    loads, members = [0.0] * count, [[] for _ in range(count)]
    # `overhead` is the unit suite shard 1 also runs. Small focused selections
    # keep their old partition: it would otherwise consume their UI budget.
    if count > 1 and sum(weight.values()) > count * overhead:
        loads[0] = overhead
    for test in sorted(tests, key=lambda test: (-weight[test], test)):
        target = min(range(count), key=lambda shard: (loads[shard], shard))
        loads[target] += weight[test]
        members[target].append(test)
    if any(not part for part in members):
        raise ValueError(f"UI shard {spec} selects no tests")
    # With no unit overhead, the last indivisible test can push one PR
    # leg over budget even when the total fits. Swap a pair only if it
    # reduces the gap, keeping coverage and recorded durations unchanged.
    if not overhead and count > 1:
        for _ in range(count):
            heavy = max(range(count), key=loads.__getitem__)
            light = min(range(count), key=loads.__getitem__)
            gap = loads[heavy] - loads[light]
            if gap <= 0 or loads[heavy] <= PR_SHARD_TARGET_SECONDS:
                break
            delta, a, b = min(
                (abs(gap - 2 * (weight[a] - weight[b])), a, b)
                for a in members[heavy]
                for b in members[light]
            )
            if delta >= gap:
                break
            members[heavy].remove(a)
            members[light].remove(b)
            members[heavy].append(b)
            members[light].append(a)
            loads[heavy] -= weight[a] - weight[b]
            loads[light] += weight[a] - weight[b]
    return set(members[index - 1])


def load_report(bundle):
    result = subprocess.check_output(
        [
            "xcrun",
            "xcresulttool",
            "get",
            "test-results",
            "tests",
            "--path",
            bundle,
            "--compact",
        ]
    )
    report = json.loads(result)
    Path(bundle + ".tests.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    if sys.argv[1:2] in (["check"], ["sync"]):
        problems = []
        if sys.argv[1] == "sync":
            print("\n".join(sync()) or "UI registry already follows git renames")
        problems = check(after_sync=sys.argv[1] == "sync")
        for name in unclassified() if not problems else ():
            print(
                f"UI test class {name} is not in ui-test-groups.json classes: its tests "
                "run in every selection until you add it with a creation, projects or "
                "editor group"
            )
        for problem in problems:
            print(f"ui registry: {problem}", file=sys.stderr)
        raise SystemExit(1 if problems else 0)
    command, value = sys.argv[1:3]
    expected = expected_tests(value)
    # Long selections (main's full suite, an editor PR's group) split across
    # Macs; each shard runs and verifies exactly its part.
    shard = os.environ.get("KRIA_IOS_UI_SHARD", "")
    if shard:
        overhead = os.environ.get("KRIA_IOS_UI_SHARD_OVERHEAD_SECONDS", "")
        expected = shard_tests(
            expected,
            shard,
            overhead=int(overhead) if overhead else UNIT_OVERHEAD_SECONDS,
        )
    if command == "args":
        if value == "full" and not shard:
            print("-only-testing:KriaUITests")
            for name in sorted(journey_only()):
                print(f"-skip-testing:KriaUITests/{name}")
        else:
            print("\n".join(f"-only-testing:{test}" for test in sorted(expected)))
    elif command == "overruns":
        report = load_report(sys.argv[3])
        print(
            "\n".join(
                f"-only-testing:{test}"
                for test in overrun_tests(report)
                if test in expected
            )
        )
    elif command == "verify":
        bundle_path = Path(sys.argv[3])
        report = load_report(sys.argv[3])
        rerun = load_report(sys.argv[4]) if len(sys.argv) > 4 else None
        # Compute and report flaky tests before verify_results can raise on a
        # coverage mismatch, so the report exists on red runs too.
        report_flaky(flaky_tests(report, rerun), bundle_path)
        print(verify_results(report, expected, rerun))
    else:
        raise ValueError("Expected args, overruns or verify")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from error
