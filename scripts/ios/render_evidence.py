#!/usr/bin/env python3
"""Slow iPhone unit tests and which of them a pull request runs (stdlib only).

Most KriaTests cases take well under a second. A few hundred build a live
preview, export an MP4 and read frames back, or play media in real time, and
are most of the unit leg: about 45 of 50 minutes on 2026-12-29..31. They run
after merge and before TestFlight, even when a pull request changes the code
they cover (maintainer decision, 2026-12-31).

`unit-test-measured-durations.json` lists every case whose hosted median is at
least SLOW_SECONDS (refresh-ui-durations.py rewrites it from CI logs). A pull
request runs a listed case only when it changes that case's own test file, when
the case is CRITICAL, or when a selected journey names it. A change to this
selection itself (SELECTION) runs them all.

Every unlisted case always runs, so a new or renamed slow test runs until it
is measured. Every push to main (ios.yml, before TestFlight) and the nightly
regression run the whole unit suite.

  render_evidence.py skip-args   -skip-testing lines for xcodebuild. Reads
                                 KRIA_IOS_SLOW_PROOFS ("all", "none" or the
                                 comma-separated cases the selector kept) and
                                 KRIA_JOURNEY_IDS. Unset, empty or unreadable
                                 means "all": nothing is skipped.
  render_evidence.py select BASE HEAD
                                 print what a pull request from BASE to HEAD runs
  render_evidence.py check       fail if a listed case no longer exists
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MEASURED = Path(__file__).with_name("unit-test-measured-durations.json")
JOURNEY_MANIFEST = REPO / "scripts/ci/journey-manifest.json"
TESTS_DIR = "src/apps/ios/Tests/KriaTests"

# A case is slow when its hosted median takes at least this long.
SLOW_SECONDS = 1.0

# Run on every pull request whatever it changes: the compact preview/export and
# Save/reopen/Undo proofs of the critical merge gate.
CRITICAL = (
    # Captions scoped to one clip match in the synthetic preview and the exported pixels.
    "CaptionAnimationTests/testScopedCaptionsMatchSyntheticPreviewAndExportPixels",
    # A saved reference style and a local Undo preview and export the same recipe.
    "ReferenceStyleSaveTests/testSavedReferenceStyleAndLocalUndoRecipesPreviewAndExport",
    # A trimmed gap stays empty in the timeline and the preview after Save and reopen.
    "BackgroundGapSaveReopenTests/testAGapLeftByATrimStaysEmptyInTheTimelineAndThePreviewAfterSaveAndReopen",
)

# A pull request that changes any of these runs every listed case.
SELECTION = (
    "scripts/ios/render_evidence.py",
    "scripts/ios/unit-test-measured-durations.json",
    "scripts/ios/verify.sh",
)

TEST_CLASS = re.compile(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b")
FUNCTION = re.compile(r"\bfunc (\w+)\s*\(")


def measured(path=MEASURED):
    """Listed slow cases ("Class/method") with their hosted median seconds."""
    data = json.loads(Path(path).read_text())
    return {
        test: float(seconds)
        for test, seconds in data.items()
        if float(seconds) >= SLOW_SECONDS
    }


def listed(path=MEASURED):
    return sorted(measured(path))


_TREES = {}


def tree_of(root=REPO):
    """The unit tests of `root`, read once per process."""
    key = Path(root).resolve()
    if key not in _TREES:
        _TREES[key] = Tree(key)
    return _TREES[key]


class Tree:
    """The KriaTests sources of one checkout and the file of each test class."""

    def __init__(self, root=REPO):
        self.root = Path(root)
        self.classes, self.functions = {}, {}
        for path in sorted((self.root / TESTS_DIR).rglob("*.swift")):
            relative = path.relative_to(self.root).as_posix()
            source = path.read_text(errors="replace")
            self.functions[relative] = set(FUNCTION.findall(source))
            for name in TEST_CLASS.findall(source):
                self.classes[name] = relative

    def test_file(self, test):
        return self.classes.get(test.split("/")[0])


def selection(paths, root=REPO, measured_path=MEASURED):
    """("all", reason) or (set of listed cases this diff runs, reason).

    CRITICAL cases always run: they are added by skip_args, not here, so a PR
    summary shows only what its diff selected.
    """
    if not paths:
        return "all", "empty diff"
    changed = set(paths)
    for path in SELECTION:
        if path in changed:
            return "all", f"the selection itself changed: {path}"
    tree = tree_of(root)
    keep = {test for test in listed(measured_path) if tree.test_file(test) in changed}
    return keep, f"{len(keep)} slow case(s) in changed test files"


def encode(selected):
    """The selector output: "all", "none" or the sorted comma-separated cases."""
    if selected == "all":
        return "all"
    return ",".join(sorted(selected)) or "none"


def decode(value, measured_path=MEASURED):
    """Cases to run from KRIA_IOS_SLOW_PROOFS; anything unexpected is an error,
    which the CLI turns into "skip nothing"."""
    value = (value or "").strip()
    if value in ("", "all"):
        return "all"
    if value == "none":
        return set()
    known = set(listed(measured_path))
    cases = value.split(",")
    if any(case not in known for case in cases):
        raise ValueError(f"KRIA_IOS_SLOW_PROOFS names an unlisted case: {value!r}")
    return set(cases)


def named_by_journeys(journey_ids, manifest=JOURNEY_MANIFEST, measured_path=MEASURED):
    """Listed cases a selected journey names: those must still run.

    journey-gate.py native-units requires every named journey test in the unit
    result bundle, so a selected journey keeps its proofs on the PR.
    """
    selected = {i for i in journey_ids.split(",") if i}
    if not selected:
        return set()
    journeys = json.loads(Path(manifest).read_text())["journeys"]
    named = {
        test.removeprefix("KriaTests/")
        for row in journeys
        if row["id"] in selected
        for test in row.get("xctests", [])
    }
    return {
        test
        for test in listed(measured_path)
        if any(name == test or test.startswith(name + "/") for name in named)
    }


def skip_args(run="all", journey_ids="", measured_path=MEASURED, root=REPO):
    """-skip-testing lines: listed cases the PR does not run, never a CRITICAL one,
    one a selected journey names, or one KriaTests no longer has."""
    if run == "all":
        return []
    keep = set(run) | set(CRITICAL) | named_by_journeys(journey_ids, measured_path=measured_path)
    gone = set(missing(root, measured_path))
    return [
        f"-skip-testing:KriaTests/{test}"
        for test in listed(measured_path)
        if test not in keep and test not in gone
    ]


def missing(root=REPO, measured_path=MEASURED):
    """Listed or CRITICAL cases that no longer name a class/method in KriaTests,
    and listed entries that are not Class/method."""
    return missing_in(tree_of(root), set(listed(measured_path)) | set(CRITICAL))


def missing_in(tree, tests):
    gone = []
    for test in sorted(tests):
        cls, _, method = test.partition("/")
        own = tree.classes.get(cls)
        if not method or "/" in method or own is None or method not in tree.functions[own]:
            gone.append(test)
    return gone


def diff_paths(base, head, root=REPO):
    ancestor = subprocess.check_output(["git", "merge-base", base, head], cwd=root).decode().strip()
    raw = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", ancestor, head], cwd=root
    )
    return [p.decode("utf-8") for p in raw.split(b"\0") if p]


def main(argv):
    command = argv[1] if len(argv) > 1 else ""
    if command == "skip-args":
        try:
            run = decode(os.environ.get("KRIA_IOS_SLOW_PROOFS"))
            args = skip_args(run, os.environ.get("KRIA_JOURNEY_IDS", ""))
        except (OSError, ValueError, KeyError) as error:
            # Print nothing: verify.sh then skips nothing (fail closed).
            print(f"render_evidence.py: running every slow case ({error})", file=sys.stderr)
            return 1
        if args:
            print("\n".join(args))
        return 0
    if command == "select" and len(argv) == 4:
        selected, reason = selection(diff_paths(argv[2], argv[3]))
        print(encode(selected))
        print(reason, file=sys.stderr)
        return 0
    if command == "check":
        gone = missing()
        for test in gone:
            print(
                f"render_evidence.py lists {test}, which KriaTests no longer has as Class/method",
                file=sys.stderr,
            )
        return 1 if gone else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
