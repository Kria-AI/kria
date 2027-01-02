"""Prove the standalone module when unrelated main changes invalidate app-wide proof."""

import ast
from itertools import islice
from pathlib import Path
import subprocess


def paths(sources):
    ios = "src/apps/ios"
    return (
        *(f"{ios}/Kria/{name}.swift" for name in sources),
        *(f"{ios}/Tests/KriaTests/{Path(name).name}Tests.swift" for name in sources),
        f"{ios}/project.yml",
        *(f"{ios}/Config/{name}.xcconfig" for name in ("Development", "LiveDevelopment", "Staging", "Production")),
        "scripts/ios/verify.sh",
        "scripts/ios/swift_helper_scope.py",
    )


def compiler(source):
    # Selection itself never enters the build. Compare all other bytes,
    # including imports, source lists, compiler flags and XCTest validation.
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise ValueError("Unrecognized focused compiler") from error
    plan, = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "plan" and not node.decorator_list
    ]
    lines = source.split(b"\n")
    return lines[:plan.lineno - 1], lines[plan.end_lineno:]


def matches(root, required, before, base):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, timeout=15)

    def manifest(ref):
        entries = git("ls-tree", "-z", ref, "--", *required).split(b"\0")
        files = {}
        for line in entries:
            if line:
                meta, name = line.split(b"\t", 1)
                files[name.decode()] = meta
        return files

    recorded = manifest(before)
    if recorded.keys() != set(required) or recorded != manifest(base):
        return False
    if not all(meta.startswith((b"100644 blob ", b"100755 blob ")) for meta in recorded.values()):
        return False
    if git("diff", "--name-only", before, base, "--", "src/apps/ios/Config"):
        return False
    runner = "scripts/ios/focused_units.py"
    return compiler(git("show", f"{before}:{runner}")) == compiler(git("show", f"{base}:{runner}"))


def proof(ci, base, checked, identical):
    # Never search past a newer verified app whose inputs disagree.
    for run in islice(ci["green_pushes"](base), 5):
        if checked(run):
            return run["id"] if identical(run["head_sha"]) else None
    return None
