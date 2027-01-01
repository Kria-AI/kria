"""Run self-contained Kria XCTest modules on an iOS simulator with SwiftPM."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
IOS = ROOT / "src/apps/ios"
# Explicit pairs only. No app lifecycle, UI host, network, resources or generated clients.
SOURCES = (
    "Core/PasteboardIntake",
    "Features/NativeSongAudition",
    "Features/IntakeWake",
    "Features/LiveBackgroundTuning",
    "Features/TeleprompterStopReason",
)
TESTS = [IOS / "Tests/KriaTests" / (Path(name).name + "Tests.swift") for name in SOURCES]
MANIFEST = """// swift-tools-version: 6.0
import PackageDescription
let package = Package(
    name: "Kria",
    platforms: [.iOS(.v18)],
    products: [.library(name: "Kria", targets: ["Kria"])],
    targets: [
        .target(name: "Kria", swiftSettings: [.define("DEV_AUTH")]),
        .testTarget(name: "KriaTests", dependencies: ["Kria"], swiftSettings: [.define("DEV_AUTH")])
    ]
)
"""


def eligible(paths):
    return bool(paths) and set(paths) <= {str(p.relative_to(ROOT)) for p in TESTS} and all(
        p.is_file() and not p.is_symlink() for p in TESTS
    )


def proven(jobs):
    required = {"Build and unit tests", "Every compiled screen string is in the String Catalog"}
    return any(
        job["name"].startswith("ios-tests (native, ") and job["conclusion"] == "success"
        and required <= {s["name"] for s in job["steps"] if s["conclusion"] == "success"}
        for job in jobs
    )


def inventory():
    result = set()
    for path in TESTS:
        text = path.read_text()
        methods = re.findall(r"\bfunc\s+(test\w+)\s*\(", text)
        if not methods or not re.search(rf"\bclass {path.stem}: XCTestCase\b", text):
            raise ValueError(f"Unknown XCTest layout in {path}")
        result.update(f"{path.stem} {method}" for method in methods)
    return result


def missing(log):
    return inventory() - set(re.findall(r"Test Case '-\[KriaTests\.([^']+)\]' passed", log))


def changed(before, after, *roots):
    raw = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", before, after, "--", *roots],
        cwd=ROOT, timeout=15,
    )
    return [path.decode() for path in raw.split(b"\0") if path]


def built_on_main(run):
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"repos/{repo}/actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs"
    jobs = json.loads(subprocess.check_output(["gh", "api", url], timeout=15))["jobs"]
    return proven(jobs)


def baseline(ci, base, check=built_on_main):
    run = ci["last_green_push"](base)
    if not run:
        return None
    if not check(run):
        # A contracts-only push has no simulator evidence. Recheck the full
        # input diff from the first older proven build, never from the skip.
        from itertools import islice

        for older in islice(ci["green_pushes"](base), 5):
            if older["id"] == run["id"] or not check(older):
                continue
            if ci["inputs_changed_between"](older["head_sha"], base):
                return None
            return older["id"]
        return None
    # These two new files drive the PR-only check and never enter the app.
    policy = {"scripts/ios/focused_units.py", "scripts/ios/tests/test_focused_units.py"}
    # Classify the entire diff, including parity fixtures and unclassified
    # shared paths. A pathspec of IOS_NATIVE_INPUTS misses both categories.
    for path in changed(run["head_sha"], base):
        if path not in policy and ci["native_input"](path) and not ci["release_only"](
            path, run["head_sha"], base
        ):
            return None
    return run["id"]


def merge_base(ci, base, head):
    """Compare the hosted merge with the main parent GitHub actually checked out."""
    parents = subprocess.check_output(
        ["git", "show", "-s", "--format=%P", "HEAD"], cwd=ROOT, text=True, timeout=15
    ).split()
    if len(parents) != 2 or parents[1] != head:
        return None
    parent = parents[0]
    if parent != base and not ci["is_ancestor"](base, parent):
        return None
    return parent


def plan():
    import runpy

    base = os.environ["CI_BASE"]
    if not re.fullmatch("[0-9a-f]{40}", base):
        return
    ci = runpy.run_path(str(ROOT / "scripts/ci/select-tests.py"))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        base = merge_base(ci, base, os.environ["CI_PR_HEAD"])
    if not base or not eligible(changed(base, "HEAD")):
        return
    inventory()
    proof = baseline(ci, base)
    if proof:
        print(f"Unchanged app build, units and compiled string check passed in ios.yml run {proof}")
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("run=true", file=output)


def run():
    result = ROOT / "test-results/ios"
    result.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="focused-", dir=result))
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp)
        (package / "Package.swift").write_text(MANIFEST)
        for subtree, files in [
            ("Sources/Kria", [IOS / "Kria" / (name + ".swift") for name in SOURCES]),
            ("Tests/KriaTests", TESTS),
        ]:
            folder = package / subtree
            folder.mkdir(parents=True)
            for path in files:
                shutil.copyfile(path, folder / path.name)

        def invoke(args, log):
            slot = os.environ.get("KRIA_IOS_SLOT_FD")
            start = time.monotonic()
            with log.open("w") as output:
                status = subprocess.run(["xcodebuild", *args], cwd=package, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=subprocess.STDOUT,
                                        pass_fds=(int(slot),) if slot else ())
            print(f"{log.stem}: {time.monotonic() - start:.1f}s", flush=True)
            text = log.read_text(errors="replace")
            if status.returncode or log.stem == "unit":
                print(text[-4000:], flush=True)
            status.check_returncode()
            return text

        derived = package / "DerivedData"
        invoke([
            "-scheme", "Kria", "-destination", "generic/platform=iOS Simulator",
            "-derivedDataPath", str(derived), "-showBuildTimingSummary",
            "ARCHS=" + os.uname().machine, "CODE_SIGNING_ALLOWED=NO", "build-for-testing",
        ], dest / "build.log")
        # Never guess a destination or run a stale test bundle.
        device = str(uuid.UUID(sys.stdin.read().strip())).upper()
        receipt, = (derived / "Build/Products").glob("*.xctestrun")
        text = invoke([
            "-xctestrun", str(receipt), "-destination", f"platform=iOS Simulator,id={device}",
            "-parallel-testing-enabled", "NO", "-resultBundlePath", str(dest / "unit.xcresult"),
            "test-without-building",
        ], dest / "unit.log")
        absent = missing(text)
        if absent:
            raise ValueError(f"Missing passing XCTest results: {sorted(absent)}")
        print(f"Verified {len(inventory())} individual XCTest results")


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        try:
            plan()
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            print(f"Using full Xcode verification: {error}")
    else:
        run()
