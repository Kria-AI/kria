#!/usr/bin/env python3
"""Parse and authorize OTA build requests. Stdlib only; no network."""

from __future__ import annotations

import argparse
import json
import re
import sys

OTA_COMMENT = re.compile(r"^/ota(?:\s+(.*))?$", re.IGNORECASE)
WRITE_PERMISSIONS = {"admin", "maintain", "write"}
PR_NUMBER = re.compile(r"^[1-9][0-9]*$")
SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
BRANCH = re.compile(r"^[A-Za-z0-9._/\-]+$")


def parse_ota_comment(body: str) -> str | None:
    """Return the optional note when the first non-empty line is an /ota command.

    Any other comment returns None so the workflow can ignore it.
    """
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = OTA_COMMENT.fullmatch(stripped)
        if not match:
            return None
        note = (match.group(1) or "").strip()
        return note
    return None


def permission_allows_ota(permission: str) -> bool:
    return permission.strip().lower() in WRITE_PERMISSIONS


def classify_ref(ref: str) -> tuple[str, str]:
    """Return (kind, value) for a workflow_dispatch ref.

    kind is pr, sha, or branch.
    """
    value = ref.strip()
    if not value:
        raise ValueError("ref must be a branch, SHA, or PR number")
    if PR_NUMBER.fullmatch(value):
        return "pr", value
    if SHA.fullmatch(value):
        return "sha", value.lower()
    if value.startswith("refs/") or value.startswith("pull/"):
        raise ValueError("ref must be a branch name, SHA, or PR number, not a raw git ref")
    if BRANCH.fullmatch(value) and ".." not in value and not value.startswith("/"):
        return "branch", value
    raise ValueError(f"ref is not a branch, SHA, or PR number: {ref!r}")


def missing_secret_names(required: list[str], env: dict[str, str]) -> list[str]:
    return [name for name in required if not str(env.get(name, "")).strip()]


def format_missing_secrets(missing: list[str]) -> str:
    names = ", ".join(missing)
    return (
        "OTA signing or hosting secrets are missing: "
        f"{names}. Add them on the ota-build environment, then re-run. "
        "See docs/OTA_BUILDS.md."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    comment = sub.add_parser("parse-comment")
    comment.add_argument("body")

    classify = sub.add_parser("classify-ref")
    classify.add_argument("ref")

    permission = sub.add_parser("check-permission")
    permission.add_argument("permission")

    secrets = sub.add_parser("missing-secrets")
    secrets.add_argument("names", nargs="+")

    args = parser.parse_args(argv)

    if args.command == "parse-comment":
        note = parse_ota_comment(args.body)
        if note is None:
            print(json.dumps({"ota": False}))
            return 1
        print(json.dumps({"ota": True, "note": note}))
        return 0

    if args.command == "classify-ref":
        try:
            kind, value = classify_ref(args.ref)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        print(json.dumps({"kind": kind, "value": value}))
        return 0

    if args.command == "check-permission":
        if permission_allows_ota(args.permission):
            return 0
        print(
            f"OTA builds require write, maintain, or admin permission; got {args.permission!r}",
            file=sys.stderr,
        )
        return 1

    if args.command == "missing-secrets":
        missing = missing_secret_names(args.names, dict(**__import__("os").environ))
        if missing:
            print(format_missing_secrets(missing), file=sys.stderr)
            return 2
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
