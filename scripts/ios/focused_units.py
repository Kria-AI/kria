"""Run self-contained Kria XCTest modules on an iOS simulator with the simulator SDK."""

import json
import os
from pathlib import Path
import re
import plistlib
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


def production_helper(base, paths, journeys):
    import swift_helper_scope

    if journeys != "kri-524-creation" or len(paths) != 1 or paths[0] not in swift_helper_scope.METHODS:
        return False
    path = paths[0]
    candidate = ROOT / path
    if not candidate.is_file() or candidate.is_symlink():
        return False
    before = subprocess.check_output(["git", "show", f"{base}:{path}"], cwd=ROOT, timeout=15)
    return swift_helper_scope.body_only(path, before, candidate.read_bytes())


def plan():
    import runpy

    base = os.environ["CI_BASE"]
    if not re.fullmatch("[0-9a-f]{40}", base):
        return
    ci = runpy.run_path(str(ROOT / "scripts/ci/select-tests.py"))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        base = merge_base(ci, base, os.environ["CI_PR_HEAD"])
    if not base:
        return
    paths = changed(base, "HEAD")
    journeys = os.environ.get("CI_JOURNEYS", "")
    if journeys:
        if not production_helper(base, paths, journeys):
            return
    elif not eligible(paths):
        return
    inventory()
    proof = baseline(ci, base)
    if not proof:
        import helper_inputs

        proof = helper_inputs.proof(
            ci, base, built_on_main,
            lambda sha: helper_inputs.matches(ROOT, helper_inputs.paths(SOURCES), sha, base),
        )
        if proof:
            print(f"Standalone inputs match full main build {proof}")
    if proof:
        print(f"App build, units and compiled string check passed in ios.yml run {proof}")
        if journeys:
            print(f"Rebuilding production helper {paths[0]} with its simulator tests")
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("run=true", file=output)


def run():
    result = ROOT / "test-results/ios"
    result.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="focused-", dir=result))
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp)
        def invoke(args, log):
            slot = os.environ.get("KRIA_IOS_SLOT_FD")
            start = time.monotonic()
            with log.open("w") as output:
                status = subprocess.run(args, cwd=package, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=subprocess.STDOUT,
                                        pass_fds=(int(slot),) if slot else ())
            print(f"{log.stem}: {time.monotonic() - start:.1f}s", flush=True)
            text = log.read_text(errors="replace")
            if status.returncode or log.stem == "unit":
                print(text[-4000:], flush=True)
            status.check_returncode()
            return text

        # Compile the five self-contained sources without resolving a package
        # graph. Test discovery and execution still belong to XCTest and Xcode.
        sdk = Path(subprocess.check_output(
            ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-path"], text=True
        ).strip())
        developer = sdk.parents[1]
        compiler = [
            "xcrun", "swiftc", "-sdk", str(sdk), "-target", f"{os.uname().machine}-apple-ios18.0-simulator",
            "-swift-version", "6", "-DDEV_AUTH", "-DDEBUG", "-DSWIFT_PACKAGE", "-Onone",
            "-parse-as-library", "-F", str(developer / "Library/Frameworks"),
            "-I", str(developer / "usr/lib"), "-L", str(developer / "usr/lib"),
            "-module-cache-path", str(package / "ModuleCache"),
        ]
        invoke([
            *compiler, "-enable-testing", "-module-name", "Kria", "-emit-module",
            "-emit-module-path", "Kria.swiftmodule", "-emit-object", "-whole-module-optimization",
            *(IOS / "Kria" / (name + ".swift") for name in SOURCES), "-o", "Kria.o",
        ], dest / "build.log")
        bundle = package / "KriaTests.xctest"
        bundle.mkdir()
        invoke([
            *compiler, "-module-name", "KriaTests", "-I", ".", "-Xlinker", "-bundle",
            "-framework", "XCTest", "Kria.o", *TESTS, "-o", bundle / "KriaTests",
        ], dest / "link.log")
        (bundle / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "local.kria.tests", "CFBundleExecutable": "KriaTests",
            "CFBundleName": "KriaTests", "CFBundlePackageType": "BNDL",
            "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
        }))
        receipt = package / "Kria.xctestrun"
        receipt.write_bytes(plistlib.dumps({"KriaTests": {
            "TestBundlePath": "__TESTROOT__/KriaTests.xctest",
            "TestHostPath": "__PLATFORMS__/iPhoneSimulator.platform/Developer/Library/Xcode/Agents/xctest",
            "ProductModuleName": "KriaTests",
            "IsAppHostedTestBundle": False,
            "TestingEnvironmentVariables": {
                "DYLD_FRAMEWORK_PATH": f"{developer}/Library/Frameworks:{developer}/Library/PrivateFrameworks",
                "DYLD_LIBRARY_PATH": f"{developer}/usr/lib",
            },
        }}))
        device = str(uuid.UUID(sys.stdin.read().strip())).upper()
        text = invoke([
            "xcodebuild", "-xctestrun", str(receipt), "-destination", f"platform=iOS Simulator,id={device}",
            "-parallel-testing-enabled", "NO", "-resultBundlePath", str(dest / "unit.xcresult"),
            "test-without-building",
        ], dest / "unit.log")
        absent = missing(text)
        if absent:
            raise ValueError(f"Missing passing XCTest results: {sorted(absent)}")
        (result / "simulator-id.txt").write_text(device + "\n")
        print(f"Verified {len(inventory())} individual XCTest results")


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        try:
            plan()
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            print(f"Using full Xcode verification: {error}")
    else:
        run()
