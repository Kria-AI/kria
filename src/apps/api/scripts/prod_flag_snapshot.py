"""Machine-written snapshot of the effective production settings (KRI-1375).

``tests/prod_flags.snapshot.json`` records, for every boolean ``Settings`` field and for the
non-secret list settings that gate rollouts, the value production runs with and where that
value came from. Tests (``tests/_prod_profile.py``), the Kria scorecards and
``replay_job.py`` all read it, so a flag that production has on cannot be missing from one
hand-copied list.

Nothing here reads a Fly secret value. A value is one of:

* ``default``: the code default. Production may override it; that is not known.
* a recorded evidence source (``legacy-fly-digest-2026-10-08``, ``live:phone-render-config``,
  ``fly-digest:<date>`` ...): who established the value and when, written with ``set``,
  ``refresh --live`` or ``refresh --fly-digests``.

Commands (run from ``src/apps/api``)::

    python scripts/prod_flag_snapshot.py check            # snapshot matches Settings; exit 1 if not
    python scripts/prod_flag_snapshot.py refresh          # re-derive from Settings, keep evidence
    python scripts/prod_flag_snapshot.py refresh --live   # also read prod phone-render-config
    python scripts/prod_flag_snapshot.py refresh --fly-digests  # live read + Fly secret digests
    python scripts/prod_flag_snapshot.py set NAME=VALUE ... --source "why and when"
    python scripts/prod_flag_snapshot.py unverified       # flags still at an unconfirmed default
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

for _name, _value in (
    ("STORAGE_BUCKET", "snapshot-placeholder"),
    ("DATABASE_URL", "postgresql://snapshot@localhost/snapshot"),
):
    os.environ.setdefault(_name, _value)

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[2]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))
SNAPSHOT_PATH = API_ROOT / "tests" / "prod_flags.snapshot.json"
SCHEMA_VERSION = 1
DEFAULT_SOURCE = "default"
SOURCES: dict[str, str] = {
    DEFAULT_SOURCE: (
        "Code default. Production may override it through a Fly secret that was not read; "
        "treat the value as unconfirmed."
    ),
}
LIVE_SOURCE = "live:phone-render-config"
LIVE_FIELDS = {
    "phone_rendering_enabled": "phone_rendering_enabled",
    "phone_render_verified_features": "verified_features",
    "cloud_render_execution_enabled": "cloud_render_execution_enabled",
}


def _setting_fields() -> dict[str, Any]:
    from app.config import Settings
    from tests._prod_profile import MODEL_CHOICE_SUFFIXES

    fields: dict[str, Any] = {}
    for name, field in Settings.model_fields.items():
        if (
            field.annotation is bool
            or name.endswith(MODEL_CHOICE_SUFFIXES + ("_user_ids", "_rollout_percent"))
            or name.endswith("min_client_protocol")
            or name
            in {
                "phone_render_verified_features",
                "kria_minimum_client_protocol",
                "generated_effects_enabled_ids",  # KRI-1834: an allowlist of effects, not accounts
                "craft_rules_mode",
            }
        ):
            fields[name] = field
    return fields


def _by_lower(names: Any) -> dict[str, str]:
    """Field names keyed case-insensitively, as pydantic-settings matches environment names."""

    return {name.lower(): name for name in names}


def _default_of(field: Any) -> Any:
    value = field.get_default(call_default_factory=True)
    return _jsonable(value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_jsonable(item) for item in value]
        return sorted(items, key=str) if isinstance(value, (set, frozenset)) else items
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)


def load(path: Path = SNAPSHOT_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write(snapshot: dict[str, Any], path: Path = SNAPSHOT_PATH) -> None:
    path.write_text(
        json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def build(previous: dict[str, Any] | None) -> dict[str, Any]:
    """Re-derive from ``Settings``: defaults everywhere, recorded evidence carried forward."""

    prior = (previous or {}).get("settings", {})
    sources = dict(SOURCES)
    sources.update(
        {k: v for k, v in (previous or {}).get("sources", {}).items() if k != DEFAULT_SOURCE}
    )
    settings: dict[str, dict[str, Any]] = {}
    for name, field in _setting_fields().items():
        kept = prior.get(name)
        if kept and kept.get("source") != DEFAULT_SOURCE:
            settings[name] = {"value": kept["value"], "source": kept["source"]}
        else:
            settings[name] = {"value": _default_of(field), "source": DEFAULT_SOURCE}
    return {"schema": SCHEMA_VERSION, "sources": sources, "settings": settings}


def type_error(field: Any, value: Any) -> str | None:
    """Why ``value`` is not what ``Settings`` declares for the field, or None.

    Strict, from the JSON the snapshot stores: a bare string is not a list, "true" is not a
    boolean, so a mistyped ``set`` cannot reach a test profile or a replay environment.
    """

    from pydantic import TypeAdapter, ValidationError

    try:
        TypeAdapter(field.annotation).validate_json(json.dumps(value), strict=True)
    except ValidationError as exc:
        return f"expected {field.annotation}, found {value!r} ({exc.errors()[0]['msg']})"
    return None


def apply_evidence(
    snapshot: dict[str, Any], values: dict[str, Any], *, source: str, description: str | None
) -> None:
    known = _setting_fields()
    lowered = _by_lower(known)
    for given, value in values.items():
        name = lowered.get(given.lower())
        if name is None:
            raise SystemExit(f"unknown or out-of-scope setting: {given}")
        if reason := type_error(known[name], _jsonable(value)):
            raise SystemExit(f"{name}: {reason}")
        snapshot["settings"][name] = {"value": _jsonable(value), "source": source}
    if description:
        snapshot["sources"][source] = description


FLY_APP = "nova-video"
FLY_DIGEST_PREFIX = "fly-digest:"
# Settings the production API reports (``read_live_phone_config``); every other boolean is read
# by digest equality with them. Both are read in the same run, never taken from the snapshot.
TRUE_REFERENCE = "phone_rendering_enabled"
FALSE_REFERENCE = "cloud_render_execution_enabled"


def _owned_by_digests(source: str) -> bool:
    """An unconfirmed default or an earlier digest comparison, which a newer one replaces."""

    return source == DEFAULT_SOURCE or source.startswith(("legacy-fly-digest-", FLY_DIGEST_PREFIX))


def read_fly_secret_digests(run: Callable[..., Any] = subprocess.run) -> list[dict[str, str]]:
    """Name, status and digest of each production Fly secret. Never a value."""

    completed = run(
        ["fly", "secrets", "list", "-a", FLY_APP, "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    try:
        listed = json.loads(completed.stdout) if completed.returncode == 0 else None
    except json.JSONDecodeError:
        listed = None
    keys = ("name", "digest", "status")
    if not isinstance(listed, list) or not all(
        isinstance(item, dict) and all(key in item for key in keys) for item in listed
    ):
        raise SystemExit(
            f"`fly secrets list -a {FLY_APP} --json` gave no secret list "
            f"(exit {completed.returncode}): {completed.stderr.strip()}"
        )
    return [{key: str(item[key]) for key in keys} for item in listed]


def fly_digest_evidence(
    snapshot: dict[str, Any], secrets: list[dict[str, str]], live: dict[str, Any]
) -> tuple[dict[str, bool], list[str]]:
    """Boolean values the Fly secret digests show production running, and what was left alone.

    Equal digests mean equal values, so each deployed secret reads as ``TRUE_REFERENCE``'s or
    ``FALSE_REFERENCE``'s value, and an unset secret as the code default. ``live`` is this run's
    ``read_live_phone_config()``: it must report the true reference ``true`` and the false one
    ``false``, so a reference that changed in production since it was recorded stops the run
    instead of relabelling every flag that shares its digest. Only an entry that disagrees and
    holds a default or an earlier digest comparison is returned; stronger evidence (job data, a
    live read, a decision record) is kept and the conflict reported.
    Failure modes: docs/reviews/prod-snapshot-fly-digests-2026-12.md.
    """

    fields = {name: field for name, field in _setting_fields().items() if field.annotation is bool}
    lowered = _by_lower(fields)
    secret_of = {
        lowered[secret["name"].lower()]: secret
        for secret in secrets
        if secret["name"].lower() in lowered
    }
    entries = snapshot["settings"]
    reads_as: dict[str, bool] = {}
    for value, name in ((True, TRUE_REFERENCE), (False, FALSE_REFERENCE)):
        secret, reported = secret_of.get(name), live.get(LIVE_FIELDS[name], "not reported")
        if reported is not value or not secret:
            raise SystemExit(
                f"{name} cannot be the {str(value).lower()} reference: the production API "
                f"reports {reported!r} this run, Fly secret {'present' if secret else 'missing'}"
            )
        if secret["status"] != "Deployed":
            raise SystemExit(f"{name} cannot be a reference: its secret is {secret['status']}")
        reads_as[secret["digest"]] = value
    if len(reads_as) != 2:
        raise SystemExit(f"{TRUE_REFERENCE} and {FALSE_REFERENCE} share a digest")

    changes: dict[str, bool] = {}
    notes: list[str] = []
    for name, field in sorted(fields.items()):
        secret = secret_of.get(name)
        if name in (TRUE_REFERENCE, FALSE_REFERENCE):
            continue
        if secret is None:
            observed = _default_of(field)
        elif secret["status"] != "Deployed":
            notes.append(f"{name}: secret is {secret['status']}, not deployed; left as recorded")
            continue
        elif secret["digest"] not in reads_as:
            notes.append(f"{name}: digest matches neither reference; left as recorded")
            continue
        else:
            observed = reads_as[secret["digest"]]
        entry = entries[name]
        if entry["value"] == observed:
            continue
        if not _owned_by_digests(entry["source"]):
            notes.append(
                f"{name}: Fly reads {observed}, kept {entry['value']} from {entry['source']}; "
                "reconcile by hand"
            )
            continue
        changes[name] = observed
    return changes, notes


def fly_digest_description(day: str) -> str:
    return (
        f"fly secrets list -a {FLY_APP} --json on {day}: names, statuses and digests only, no "
        "value read. Each deployed boolean secret's digest was compared with "
        f"{TRUE_REFERENCE.upper()}'s and {FALSE_REFERENCE.upper()}'s, read as true and false "
        f"from {LIVE_SOURCE} in the same run; an equal digest is an equal value and an unset "
        "secret is the code default. Written where the earlier entry was a code default or an "
        "older digest comparison and disagreed (refresh --fly-digests)."
    )


def read_live_phone_config() -> dict[str, Any]:
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "admin.py"),
            "--prod",
            "GET",
            "kria/phone-render-config",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise SystemExit(
            f"prod phone-render-config read failed: {completed.stdout}{completed.stderr}"
        )
    return json.loads(completed.stdout)


CLAIM_SOURCES = ("CLAUDE.md", "agents/DECISIONS.md", "docs/runbooks", "docs/pipelines")
ON_IN_PROD = re.compile(r"\b(?:ON|on|LIVE|live) in prod(?:uction)?\b")
NOT_A_CURRENT_CLAIM = re.compile(
    r"\b(?:not|never|no longer|was|were|until|before|rolled back|if)\b|n't", re.IGNORECASE
)
FLAG_NAME = re.compile(r"`([A-Z][A-Z0-9_]{3,})`")


def _is_not_a_current_claim(line: str, found: re.Match[str]) -> bool:
    """A negated, conditional or past-tense mention ("was live in prod until the rollback")."""

    window = line[max(0, found.start() - 60) : found.start()] + " " + line[found.end() :][:40]
    return bool(NOT_A_CURRENT_CLAIM.search(window))


def documented_on_in_prod() -> dict[str, str]:
    """Settings the repo's own docs say are ON in production, with the line that says so.

    Matches the "ON in prod" phrasing on a line that names the flag in backticks. Other
    wordings (an applied ``fly secrets set`` in a decision record) are recorded by hand with
    ``set``; this catches the common case so a documented value cannot be ignored.
    """

    names = _by_lower(name for name, field in _setting_fields().items() if field.annotation is bool)
    claims: dict[str, str] = {}
    for entry in CLAIM_SOURCES:
        root = REPO_ROOT / entry
        files = [root] if root.is_file() else sorted(root.glob("*.md"))
        for path in files:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                found = ON_IN_PROD.search(line)
                if not found or _is_not_a_current_claim(line, found):
                    continue
                for flag in FLAG_NAME.findall(line):
                    if flag.lower() in names:
                        claims.setdefault(
                            names[flag.lower()], f"{path.relative_to(REPO_ROOT)}:{number}"
                        )
    return claims


def problems(snapshot: dict[str, Any]) -> list[str]:
    """Why the committed snapshot no longer describes the code, empty when it does."""

    found: list[str] = []
    if snapshot.get("schema") != SCHEMA_VERSION:
        found.append(f"schema {snapshot.get('schema')!r} != {SCHEMA_VERSION}")
    fields = _setting_fields()
    entries = snapshot.get("settings", {})
    for name in sorted(set(fields) - set(entries)):
        found.append(f"{name}: new setting, missing from the snapshot")
    for name in sorted(set(entries) - set(fields)):
        found.append(f"{name}: removed or out of scope, still in the snapshot")
    for name, field in fields.items():
        entry = entries.get(name)
        if not entry:
            continue
        if entry.get("source") not in snapshot.get("sources", {}):
            found.append(f"{name}: source {entry.get('source')!r} is not described")
        if entry.get("source") == DEFAULT_SOURCE and entry.get("value") != _default_of(field):
            found.append(
                f"{name}: code default is now {_default_of(field)!r}, snapshot has "
                f"{entry.get('value')!r}"
            )
        if reason := type_error(field, entry.get("value")):
            found.append(f"{name}: {reason}")
    for name, where in documented_on_in_prod().items():
        entry = entries.get(name)
        if entry and entry.get("value") is not True:
            found.append(
                f"{name}: {where} says it is ON in prod, snapshot has {entry.get('value')!r} "
                f"(source {entry.get('source')!r}); record it with `set {name.upper()}=true`"
            )
    return found


def unverified(snapshot: dict[str, Any]) -> list[str]:
    return sorted(
        name
        for name, entry in snapshot["settings"].items()
        if entry["source"] == DEFAULT_SOURCE and isinstance(entry["value"], bool)
    )


def _parse_assignment(text: str) -> tuple[str, Any]:
    name, sep, raw = text.partition("=")
    if not sep:
        raise SystemExit(f"expected NAME=VALUE, got {text!r}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    return name.strip(), value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("unverified")
    refresh = sub.add_parser("refresh")
    refresh.add_argument("--live", action="store_true", help="read prod phone-render-config")
    refresh.add_argument(
        "--fly-digests",
        action="store_true",
        help=(
            "read prod phone-render-config, then compare prod Fly secret digests with the "
            "true/false references it reports (no secret value read)"
        ),
    )
    setter = sub.add_parser("set")
    setter.add_argument("assignments", nargs="+")
    setter.add_argument("--source", required=True)
    setter.add_argument("--describe", default=None)
    args = parser.parse_args(argv)

    previous = load() if SNAPSHOT_PATH.exists() else None
    if args.command == "check":
        if previous is None:
            print(f"missing {SNAPSHOT_PATH}", file=sys.stderr)
            return 1
        found = problems(previous)
        for line in found:
            print(line, file=sys.stderr)
        if found:
            print(
                "refresh: python scripts/prod_flag_snapshot.py refresh [--live]  "
                "(tests/_prod_profile.py docstring explains evidence)",
                file=sys.stderr,
            )
        return 1 if found else 0
    if args.command == "unverified":
        names = unverified(previous or build(None))
        print("\n".join(names))
        print(
            f"{len(names)} boolean flags are still at an unconfirmed code default", file=sys.stderr
        )
        return 0
    snapshot = build(previous)
    live: dict[str, Any] = {}
    if args.command == "refresh" and (args.live or args.fly_digests):
        live = read_live_phone_config()
        for name, key in LIVE_FIELDS.items():
            if key not in live:
                print(f"{name}: the production API does not report it; left as recorded")
        apply_evidence(
            snapshot,
            {name: live[key] for name, key in LIVE_FIELDS.items() if key in live},
            source=LIVE_SOURCE,
            description=(
                "GET /admin/kria/phone-render-config on the production API (names only, "
                "no secret value); re-read on every `refresh --live`."
            ),
        )
    if args.command == "refresh" and args.fly_digests:
        changes, notes = fly_digest_evidence(snapshot, read_fly_secret_digests(), live)
        for line in notes:
            print(line, file=sys.stderr)
        if changes:
            day = datetime.now(UTC).date().isoformat()
            apply_evidence(
                snapshot,
                changes,
                source=f"{FLY_DIGEST_PREFIX}{day}",
                description=fly_digest_description(day),
            )
        print(f"Fly digests changed {len(changes)} settings: {', '.join(sorted(changes))}")
    if args.command == "set":
        apply_evidence(
            snapshot,
            dict(_parse_assignment(item) for item in args.assignments),
            source=args.source,
            description=args.describe,
        )
    write(snapshot)
    print(f"wrote {SNAPSHOT_PATH} ({len(snapshot['settings'])} settings)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
