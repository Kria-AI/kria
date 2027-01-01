"""Compile the design glossary into five per-format skills.

Also compiles craft-rule stage blocks (see compile_craft.py). ``--check``
fails when either compiled set drifts.

python scripts/glossary/compile_skills.py --write
python scripts/glossary/compile_skills.py --check
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.pipeline.glossary import (  # noqa: E402
    BODY_TARGET,
    FORMATS,
    SKILL_BY_FORMAT,
    compiled_skill_paths,
    glossary_hash,
    render_skill,
    skill_body,
)

_CRAFT_PATH = Path(__file__).with_name("compile_craft.py")
_CRAFT_SPEC = importlib.util.spec_from_file_location("compile_craft", _CRAFT_PATH)
assert _CRAFT_SPEC is not None and _CRAFT_SPEC.loader is not None
compile_craft = importlib.util.module_from_spec(_CRAFT_SPEC)
_CRAFT_SPEC.loader.exec_module(compile_craft)


def skill_path(fmt: str) -> Path:
    return compiled_skill_paths()[SKILL_BY_FORMAT[fmt]]


def rendered() -> dict[str, str]:
    return {fmt: render_skill(fmt) for fmt in FORMATS}


def check() -> int:
    """Exit 1 when a compiled skill differs from glossary.json. Prints a diff."""
    paths = compiled_skill_paths()
    failed = False
    for fmt, text in rendered().items():
        path = next(
            path
            for key, path in paths.items()
            if key.endswith(fmt.replace("_", "-"))
            or key == f"design-glossary-{fmt.replace('_', '-')}"
        )
        body = skill_body(text)
        if len(body) > 3000:
            print(f"{path}: body {len(body)} exceeds 3000")
            failed = True
        elif len(body) > BODY_TARGET:
            print(f"{path}: body {len(body)} exceeds target {BODY_TARGET}")
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        if current != text:
            failed = True
            diff = difflib.unified_diff(
                current.splitlines(keepends=True),
                text.splitlines(keepends=True),
                fromfile=str(path),
                tofile=f"{path} (compiled)",
            )
            sys.stdout.writelines(diff)
            if not current:
                print(f"{path}: missing")
    front_hash = glossary_hash()
    for text in rendered().values():
        if f"glossary_hash: {front_hash}\n" not in text:
            print("frontmatter hash does not match glossary_hash()")
            failed = True
            break
    if compile_craft.check() != 0:
        failed = True
    return 1 if failed else 0


def write() -> None:
    for fmt, text in rendered().items():
        path = next(
            path
            for key, path in compiled_skill_paths().items()
            if key == f"design-glossary-{fmt.replace('_', '-')}"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path} body={len(skill_body(text))}")
    compile_craft.write()


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.write:
        write()
        return 0
    return check()


if __name__ == "__main__":
    raise SystemExit(main())
