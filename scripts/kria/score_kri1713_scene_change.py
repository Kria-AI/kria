#!/usr/bin/env python3
"""Scorecard for KRI-1713: change a made scene, on real Postgres.

The chain of ``tests/fixtures/kria_replay/kri1713_scene_change/fixture.json``, from the KRI-1723
chain's two placed scenes: Edit prompt designs a different scene into the same card and window,
a Turkish word too long for its place is refused in Turkish before anything is made, Edit words
renders new words with no model call, Try again designs the scene's own prompt again and tells the
designer the scene it replaces, a Save of the draft pins both new scenes at their windows, and
Undo brings back each earlier scene, newest
first. The real routes, designer (provider replayed from the fixture), scene operation, render
task and draft run; the renderer is the KRI-1706 FFmpeg stand-in. No model or network is called.

    DATABASE_URL=postgresql://localhost:5432/<name>_test make kria-replay FIXTURE=kri1713_scene_change

It needs a migrated ``*_test`` database (it writes rows) and ffmpeg. It writes
``.dev/kri1713-scene-change/report.json`` and exits 0 when every check passed, 1 when one failed,
2 when it cannot run here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
REPORT = REPO / ".dev" / "kri1713-scene-change" / "report.json"

_SAFE_ENV = {
    "STORAGE_BUCKET": "offline-scorecard",
    "STORAGE_PROVIDER": "gcs",
    "REDIS_URL": "redis://localhost:6379",
    "OPENAI_API_KEY": "offline",
    "GEMINI_API_KEY": "offline-scorecard",
    "TOKEN_ENCRYPTION_KEY": "offline",
    "ALLOWED_ORIGINS": '["http://localhost:3000"]',
}


def _bootstrap() -> None:
    for key, value in _SAFE_ENV.items():
        os.environ.setdefault(key, value)
    if str(API) not in sys.path:
        sys.path.insert(0, str(API))

    def _no_network(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("the KRI-1713 scorecard is offline: no network")

    socket.create_connection = _no_network  # type: ignore[assignment]


def _test_database() -> str | None:
    from sqlalchemy.engine import make_url

    from app.config import settings

    name = make_url(settings.database_url).database or ""
    return name if name.endswith("_test") else None


async def _run() -> dict:
    import pytest

    from app.kria import scene_backend
    from app.services.client_protocol import clear_request_context
    from tests.kria import scene_change_chain
    from tests.kria import scene_set_chain as chain

    patcher = pytest.MonkeyPatch()
    try:
        world = chain.seed(patcher)
        return await scene_change_chain.run_done_when(world)
    finally:
        patcher.undo()
        scene_backend.register_backend(None)
        clear_request_context()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print the whole report")
    args = parser.parse_args(argv)
    _bootstrap()
    database = _test_database()
    if database is None:
        print("cannot run: DATABASE_URL must name a migrated *_test database", file=sys.stderr)
        return 2
    report = asyncio.run(_run())
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, default=str) + "\n")
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    for check in report["checks"]:
        print(f"{'PASS' if check['ok'] else 'FAIL'}  {check['check']}")
    print(f"{report['verdict']}  ({database}, report: {REPORT.relative_to(REPO)})")
    return 0 if report["verdict"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
