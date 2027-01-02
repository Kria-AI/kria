#!/usr/bin/env python3
"""Slow iPhone unit proofs and which of them a pull request runs (stdlib only).

Most KriaTests cases take well under a second. A few dozen build a live
preview, export an MP4 and read frames back (several with Vision text
recognition on every word), or play media in real time. On the hosted
simulator they are most of the unit leg: in ten PR unit legs on 2026-12-29/30
the 4,400-test suite took 29-52 min and the cases under 5 s took only 9-11 min
of it.

`unit-test-measured-durations.json` lists every case whose hosted median is at
least SLOW_SECONDS (refresh-ui-durations.py rewrites it from CI logs). A pull
request runs a listed case only when its diff can change what the case
observes:

  - its own test file, or a Swift file (app, package or test side) that
    declares a type its test file names, adds a conformance to one, adds an
    extension member the test file names, or declares a free function it
    calls; read together with the test support it builds on (shared test
    files, the app's *Fixture* builders), one step deep;
  - a fixture its test file names, or a String Catalog when its test file
    reads localized strings;
  - any SHARED input (the media engine package, the generated API contract,
    bundled resources, fonts, project.yml, the server caption guides, this
    selector), the app's RENDER_ENGINE code (native editor, text, device
    render, slide-post and saved-moment files, which proofs reach through the
    renderer),
    a deleted Swift file, a Swift test file without a test class (a helper),
    or a fixture no test names: those run every listed case.

CRITICAL cases (one preview/export pixel proof, two Save/reopen/Undo proofs)
run on every pull request, and so does any case a selected journey names.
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
SWIFT_ROOTS = (
    "src/apps/ios/Kria/",
    "src/apps/ios/Packages/",
    TESTS_DIR + "/",
)
FIXTURES = "src/apps/ios/Tests/Fixtures/"

# A case is slow when its hosted median takes at least this long.
SLOW_SECONDS = 5.0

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
SHARED = (
    "src/apps/ios/Packages/",
    "src/apps/ios/Kria/Generated/",
    "src/apps/ios/Kria/Resources/",
    "src/apps/ios/project.yml",
    "src/apps/ios/Tests/KriaTests/Info.plist",
    # The server half of the caption proofs: its guides decide where the saved video draws captions.
    "src/apps/api/app/pipeline/phone_captions.py",
    "src/apps/web/public/fonts/",
    # The faces the server picks per language and the fonts bundled into the app
    # (#3007: the caption language and alignment proofs). No Swift names them.
    "tests/fixtures/caption-glyph-parity/",
    "src/apps/api/assets/fonts/",
    "scripts/ios/render_evidence.py",
    "scripts/ios/unit-test-measured-durations.json",
    "scripts/ios/verify.sh",
)
# The app's own render engine: the native editor, text, font and glyph code,
# device render and slide-post code (the paths main's render/export proofs ran
# for). A proof reaches it through the renderer, not by name, so a change here
# runs every listed case: the shared engine fails open.
RENDER_ENGINE = (
    "src/apps/ios/Kria/Core/Native",
    "src/apps/ios/Kria/Features/Native",
    "src/apps/ios/Kria/Core/DeviceRender",
    "src/apps/ios/Kria/Features/DeviceRender",
    "src/apps/ios/Kria/Features/TextRole",
    "src/apps/ios/Kria/Core/SlidePost",
    "src/apps/ios/Kria/Features/SlidePost",
    # Saved moments and the panel that edits them (#3007: SavedMomentRenderTests
    # reaches them through the editor, not by name).
    "src/apps/ios/Kria/Core/SavedMoment",
    "src/apps/ios/Kria/Features/MomentPanel",
)
# String Catalogs live under Resources/ but change no rendered pixel: a catalog
# edit runs only the cases whose test file reads localized strings.
CATALOG = ".xcstrings"
LOCALIZED = re.compile(r"String\(localized|NSLocalizedString|LocalizedStringResource")

TEST_CLASS = re.compile(r"\bclass\s+(\w+)\s*:\s*XCTestCase\b")
# Top-level declarations other files can use: private, fileprivate and nested
# types are invisible outside their file (and share names like Fixture).
DECLARATION = re.compile(
    r"^(?:@\w+(?:\([^)]*\))?\s+)*"
    r"(?:(?:public|internal|final|open|nonisolated|indirect)\s+)*"
    r"(struct|class|enum|actor|protocol|extension|typealias)\s+([A-Z]\w*)",
    re.M,
)
# Free functions at file scope (test helpers such as makeSession()).
FREE_FUNCTION = re.compile(
    r"^(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|internal|nonisolated)\s+)*func\s+([a-z]\w*)\s*[(<]",
    re.M,
)
# A top-level extension: its type and what follows the name (": Codable", "where ...").
EXTENSION = re.compile(
    r"^(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|internal|nonisolated)\s+)*"
    r"extension\s+([A-Z]\w*)([^{\n]*)"
)
# Members an extension adds that other files can call.
MEMBER = re.compile(
    r"^    (?:@\w+(?:\([^)]*\))?\s+)*"
    r"(?:(?:public|internal|static|class|override|mutating|nonmutating|nonisolated|final|convenience)\s+)*"
    r"(?:func|var|let|case)\s+`?(\w+)",
    re.M,
)
TYPE_NAME = re.compile(r"\b([A-Z]\w*)\b")
WORD = re.compile(r"\b(\w+)\b")
CALL = re.compile(r"\b([a-z]\w*)\s*\(")


def is_support(path):
    """Test support: a test-side file other tests build on, or an app-side fixture builder."""
    return path.startswith(TESTS_DIR + "/") or "Fixture" in Path(path).name


def extensions(source):
    """(type, text after the name, body) for each top-level extension; the body
    runs to the closing brace at column 0, or is the line itself for a one-liner."""
    lines = source.splitlines()
    found = []
    for index, line in enumerate(lines):
        match = EXTENSION.match(line)
        if not match:
            continue
        body = [line]
        if not line.rstrip().endswith("}"):
            for following in lines[index + 1 :]:
                if following.startswith("}"):
                    break
                body.append(following)
        found.append((match.group(1), match.group(2), "\n".join(body)))
    return found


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
    """The parsed Swift sources of `root`, read once per process."""
    key = Path(root).resolve()
    if key not in _TREES:
        _TREES[key] = Tree(key)
    return _TREES[key]


class Tree:
    """The Swift sources of one checkout."""

    def __init__(self, root=REPO):
        self.root = Path(root)
        self.sources = {}
        for top in SWIFT_ROOTS:
            for path in sorted((self.root / top).rglob("*.swift")):
                relative = path.relative_to(self.root).as_posix()
                self.sources[relative] = path.read_text(errors="replace")
        self.declares, self.functions, self.classes = {}, {}, {}
        conforms, helpers = {}, {}
        for path, source in self.sources.items():
            for kind, name in DECLARATION.findall(source):
                if kind != "extension":
                    self.declares.setdefault(name, set()).add(path)
            for name, rest, body in extensions(source):
                if rest.strip().startswith(":"):
                    # `extension X: Codable` changes how every X behaves.
                    conforms.setdefault(name, set()).add(path)
                else:
                    for member in MEMBER.findall(body):
                        helpers.setdefault(name, {}).setdefault(member, set()).add(path)
            for name in FREE_FUNCTION.findall(source):
                self.functions.setdefault(name, set()).add(path)
            if path.startswith(TESTS_DIR + "/"):
                for name in TEST_CLASS.findall(source):
                    self.classes[name] = path
        # Only extensions of this tree's own types count: one of String or View
        # is not a use of the app's code.
        for name, paths in conforms.items():
            if name in self.declares:
                self.declares[name] |= paths
        self.helpers = {name: found for name, found in helpers.items() if name in self.declares}

    def test_file(self, test):
        return self.classes.get(test.split("/")[0])

    def uses(self, source):
        """Files declaring a type, used extension member or free function `source` names."""
        paths = set()
        words = set(WORD.findall(source))
        for name in set(TYPE_NAME.findall(source)):
            paths |= self.declares.get(name, set())
            # A plain extension counts where the source names one of its members.
            for member, files in self.helpers.get(name, {}).items():
                if member in words:
                    paths |= files
        for name in set(CALL.findall(source)):
            paths |= self.functions.get(name, set())
        return paths

    def triggers(self, test):
        """Paths whose change can change what `test` observes (besides SHARED):
        what its test file uses, read together with the test support it builds
        on (shared test files and the app's *Fixture* builders), one step deep."""
        own = self.test_file(test)
        if own is None:
            return None
        first = self.uses(self.sources[own])
        support = sorted(path for path in first if path != own and is_support(path))
        text = "\n".join([self.sources[own], *(self.sources[path] for path in support)])
        return {own} | first | self.uses(text)

    def reads_localized(self, test):
        own = self.test_file(test)
        return own is not None and bool(LOCALIZED.search(self.sources[own]))

    def names_fixture(self, fixture, source):
        return Path(fixture).name in source or Path(fixture).stem in source


def selection(paths, root=REPO, measured_path=MEASURED):
    """("all", reason) or (set of listed cases this diff runs, reason).

    CRITICAL cases always run: they are added by skip_args, not here, so a PR
    summary shows only what its diff selected.
    """
    if not paths:
        return "all", "empty diff"
    tree = tree_of(root)
    for path in paths:
        if path.startswith(SHARED) and not path.endswith(CATALOG):
            return "all", f"shared input {path}"
        if path.startswith(RENDER_ENGINE):
            return "all", f"render engine {path}"
        if path.endswith(".swift") and path.startswith(SWIFT_ROOTS) and path not in tree.sources:
            if not (tree.root / path).exists():
                return "all", f"deleted or renamed Swift file {path}"
        if path.startswith(TESTS_DIR + "/") and path.endswith(".swift"):
            if path in tree.sources and not TEST_CLASS.search(tree.sources[path]):
                return "all", f"test helper {path}"
        if path.startswith(FIXTURES):
            if not any(
                tree.names_fixture(path, source)
                for name, source in tree.sources.items()
                if name.startswith(TESTS_DIR + "/")
            ):
                return "all", f"fixture no test names {path}"
    changed = set(paths)
    catalogs = any(path.endswith(CATALOG) for path in paths)
    fixtures = [path for path in paths if path.startswith(FIXTURES)]
    keep = set()
    for test in listed(measured_path):
        triggers = tree.triggers(test)
        if triggers is None:
            continue  # A gone case is never skipped (see skip_args) and `check` names it.
        own = tree.sources[tree.test_file(test)]
        if (
            triggers & changed
            or (catalogs and tree.reads_localized(test))
            or any(tree.names_fixture(path, own) for path in fixtures)
        ):
            keep.add(test)
    return keep, f"{len(keep)} slow case(s) use what changed"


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
        if not method or "/" in method or own is None or not re.search(
            rf"\bfunc {re.escape(method)}\s*\(", tree.sources[own]
        ):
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
