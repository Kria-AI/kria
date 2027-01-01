"""Compile craft_rules.json into per-stage, per-format prompt blocks.

python scripts/glossary/compile_craft.py --write
python scripts/glossary/compile_craft.py --check
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.pipeline.craft_rules import (  # noqa: E402
    BLOCK_HARD_MAX,
    compiled_block_path,
    compiled_block_paths,
    craft_rules_hash,
    render_craft_block,
)


def rendered() -> dict[tuple[str, str], str]:
    return {key: render_craft_block(*key) for key in compiled_block_paths()}


def check() -> int:
    """Exit 1 when a compiled block differs from craft_rules.json. Prints a diff."""
    failed = False
    digest = craft_rules_hash()
    if digest == "0" * 12:
        print("craft_rules.json is missing")
        return 1
    try:
        expected = rendered()
    except Exception as exc:  # noqa: BLE001 — CI must fail closed on a bad compile
        print(f"craft compile failed: {exc}")
        return 1
    on_disk = {
        (path.parent.name, path.stem): path
        for path in (ROOT / "app" / "agents" / "craft_blocks").glob("*/*.md")
    }
    for key, text in expected.items():
        path = compiled_block_path(*key)
        if len(text) > BLOCK_HARD_MAX:
            print(f"{path}: block {len(text)} exceeds {BLOCK_HARD_MAX}")
            failed = True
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
        on_disk.pop(key, None)
    for key, path in on_disk.items():
        print(f"{path}: extra compiled block for {key}")
        failed = True
    return 1 if failed else 0


def write() -> None:
    expected = rendered()
    root = ROOT / "app" / "agents" / "craft_blocks"
    keep = {compiled_block_path(*key) for key in expected}
    if root.is_dir():
        for path in root.glob("*/*.md"):
            if path not in keep:
                path.unlink()
    for key, text in expected.items():
        path = compiled_block_path(*key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path} chars={len(text)}")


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
