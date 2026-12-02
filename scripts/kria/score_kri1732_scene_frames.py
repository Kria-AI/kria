#!/usr/bin/env python3
"""Scorecard for KRI-1732: each made scene's frames are looked at before it reaches the creator.

The chain of ``tests/fixtures/kria_replay/kri1732_scene_frames/fixture.json`` on the KRI-1723
world: two picked scenes whose first design is the KRI-1718 late-panel scene (white text, a light
panel fading in behind it after the renderer reads it). Each first render fails its look and never
becomes a Visual; one is remade and placed, the other falls back to her own words. The real
routes, designer (provider replayed), scene operation, render task, frame check and draft run at
the shipped frame-check budget of 0. No model or network is called.

    DATABASE_URL=postgresql://localhost:5432/<name>_test \\
        make kria-replay FIXTURE=kri1732_scene_frames
    src/apps/api/.venv/bin/python scripts/kria/score_kri1732_scene_frames.py --real-renderer

The renderer is the FFmpeg ink stand-in; ``--real-renderer`` renders every scene with
``render_scene`` (Deno and the CanvasKit cache, as in the worker image). It needs a migrated
``*_test`` database and ffmpeg. It writes ``.dev/kri1732-scene-frames/report.json`` and exits 0
when every check passed, 1 when one failed, 2 when it cannot run here.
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
REPORT = REPO / ".dev" / "kri1732-scene-frames" / "report.json"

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
        raise RuntimeError("the KRI-1732 scorecard is offline: no network")

    socket.create_connection = _no_network  # type: ignore[assignment]


def _test_database() -> str | None:
    from sqlalchemy.engine import make_url

    from app.config import settings

    name = make_url(settings.database_url).database or ""
    return name if name.endswith("_test") else None


async def _run(real_renderer: bool) -> dict:
    import pytest

    from app.kria import scene_backend
    from app.services.client_protocol import clear_request_context
    from tests.kria import scene_frames_chain
    from tests.kria import scene_set_chain as chain

    render = None
    if real_renderer:
        from app.pipeline.scene_render import render_scene as render
    patcher = pytest.MonkeyPatch()
    try:
        world = chain.seed(patcher)
        report = await scene_frames_chain.run_done_when(world, render=render)
        report["renderer"] = "render_scene" if real_renderer else "ink stand-in"
        return report
    finally:
        patcher.undo()
        scene_backend.register_backend(None)
        clear_request_context()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print the whole report")
    parser.add_argument(
        "--real-renderer", action="store_true", help="render with render_scene (needs Deno)"
    )
    args = parser.parse_args(argv)
    _bootstrap()
    database = _test_database()
    if database is None:
        print("cannot run: DATABASE_URL must name a migrated *_test database", file=sys.stderr)
        return 2
    report = asyncio.run(_run(args.real_renderer))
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
