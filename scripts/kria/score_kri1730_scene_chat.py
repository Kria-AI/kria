#!/usr/bin/env python3
"""Scorecard for KRI-1730 and the chat path of KRI-1713: add or change a scene from chat.

The chain of ``tests/fixtures/kria_replay/kri1730_scene_chat/fixture.json``, from the KRI-1723
chain's two placed scenes on a phone Talking edit: a real chat turn (``submit_turn`` ->
``run_kria_turn``) with the real planner, copilot parser, gate and commit, the post-commit task,
and the phone's resume poll through the real change route. An English and a Turkish ask open a set
on her words; "try that scene again" and a new idea make the scene again in its card; a Turkish
word too long for its place is refused in Turkish; an unlisted card is never invented. The
copilot's answers are HAND-WRITTEN (not recorded model output); the proposer and designer are
replayed from the KRI-1723 fixture. No model or network is called.

    DATABASE_URL=postgresql://localhost:5432/<name>_test make kria-replay FIXTURE=kri1730_scene_chat

It needs a migrated ``*_test`` database (it writes rows) and ffmpeg. It writes
``.dev/kri1730-scene-chat/report.json`` and exits 0 when every check passed, 1 when one failed,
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
REPORT = REPO / ".dev" / "kri1730-scene-chat" / "report.json"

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
        raise RuntimeError("the KRI-1730 scorecard is offline: no network")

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
    from tests.kria import scene_chat_chain
    from tests.kria import scene_set_chain as chain

    patcher = pytest.MonkeyPatch()
    try:
        world = chain.seed(patcher)
        rig = scene_chat_chain.install(world, patcher)
        return await scene_chat_chain.run_done_when(world, rig)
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
