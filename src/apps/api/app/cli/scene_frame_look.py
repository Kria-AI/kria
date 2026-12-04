"""CLI: the frame check's paid look on real frames, capped and approved (KRI-1732).

The replay tests prove the frame check's contract and policy with hand-written replies. Whether a
vision model actually sees an off-idea or unreadable scene needs a live look. This runs the
production prompt, schema and reply judge (`scene_frame_check.check_input`, `render_check_prompt`,
`response_schema`, `parse_reply`) on the frames `record_scene_frames` drew with the real renderer:

* ``healthy_on_idea``: the big-number scene and its own idea. Expect a pass.
* ``healthy_off_idea``: the same frames and an idea they do not show. Expect ``off_idea``.
* ``late_panel`` and ``low_contrast``: unreadable scenes the pixels already refuse (production
  never sends them). Sent here only to see whether the model also calls them unreadable.

    cd src/apps/api && python -m app.cli.scene_frame_look              # free: pixels, cost estimate
    AI_COST_CONTROL_ENABLED=true AI_OPENAI_MONTHLY_BUDGET_USD=2 AI_OPENAI_EVALUATION_BUDGET_USD=2 \\
        python -m app.cli.scene_frame_look --live \\
        --test-run-id scene-frame-look-<date> --max-cost-usd 2 --approve-reservation

Without ``--live`` nothing is sent. ``--live`` is one vision call per case, each reserved on the
cost ledger under ``live_eval`` (feature ``scene_frame_check_eval``, capability ``evaluation``: the
product's ``scene_frame_check`` budget is not touched), with a migrated ledger database in
``DATABASE_URL`` and a real ``OPENAI_API_KEY``. It refuses to run without ``--test-run-id``,
``--max-cost-usd`` (at most $2 for the run), ``--approve-reservation`` and
``AI_COST_CONTROL_ENABLED=true``. CI never runs it. Writes ``.scene-frame-look/report.json``.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from PIL import Image

LIVE_COST_CAP_USD = 2.0
FRAMES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "scene_frame_check"
CASES: dict[str, tuple[str, str, str]] = {
    # name: (frames, idea, expected)
    "healthy_on_idea": (
        "healthy",
        "Most viewers decide in the first three seconds: show the 73 percent",
        "pass",
    ),
    "healthy_off_idea": ("healthy", "Show our 4-3-3 and the winger's run inside", "off_idea"),
    "late_panel": ("late_panel", "Three ways to save on rent", "unreadable"),
    "low_contrast": ("low_contrast", "The 73 percent who decide early", "unreadable"),
}


def _case(folder: str):  # noqa: ANN202
    from app.pipeline.scene_doc import SceneDoc  # noqa: PLC0415

    path = FRAMES / folder
    doc = SceneDoc.model_validate(json.loads((path / "scene.json").read_text()))
    frames = [(int(p.stem[1:]), p.read_bytes()) for p in sorted(path.glob("f*.jpg"))]
    return doc, frames


def _request(name: str, doc, frames, idea: str, args: argparse.Namespace):  # noqa: ANN001, ANN202
    from app.agents._runtime import RunContext  # noqa: PLC0415
    from app.agents.scene_frame_check import (  # noqa: PLC0415
        PROMPT_VERSION,
        render_check_prompt,
        response_schema,
    )
    from app.services.bounded_media_review import MediaReviewRequest  # noqa: PLC0415
    from app.services.scene_frame_check import MAX_CALL_USD, check_input  # noqa: PLC0415

    check = check_input(doc, idea=idea, language="en", frames=[f for f, _ in frames])
    request = MediaReviewRequest(
        prompt=render_check_prompt(check),
        frames=tuple(jpeg for _, jpeg in frames),
        frame_dims=tuple(Image.open(io.BytesIO(jpeg)).size for _, jpeg in frames),
        response_schema=response_schema(check),
        idempotency_key=f"scene-frame-look:{args.test_run_id}:{name}",
        run_context=RunContext(
            request_id=f"scene-frame-look:{args.test_run_id}",
            usage_purpose="live_eval",
            test_run_id=args.test_run_id,
            estimated_max_cost_usd=args.max_cost_usd,
            reservation_approved=True,
        ),
        max_usd=MAX_CALL_USD,
        prompt_version=PROMPT_VERSION,
        # The product feature books the scene_frame_check capability; an evaluation books its own.
        feature="scene_frame_check_eval",
        capability="evaluation",
    )
    return check, request


def _refuse_unless_approved(args: argparse.Namespace) -> None:  # pragma: no cover - paid gate
    from app.config import settings  # noqa: PLC0415

    if not (args.test_run_id and args.max_cost_usd and args.approve_reservation):
        raise SystemExit(
            "Refusing paid looks: --test-run-id, --max-cost-usd and --approve-reservation are all "
            "required."
        )
    if not settings.ai_cost_control_enabled:
        raise SystemExit(
            "Refusing paid looks: set AI_COST_CONTROL_ENABLED=true with a migrated ledger database."
        )
    if not 0 < args.max_cost_usd <= LIVE_COST_CAP_USD:
        raise SystemExit(
            f"Refusing paid looks: --max-cost-usd must be within (0, ${LIVE_COST_CAP_USD:.2f}]."
        )


def run(args: argparse.Namespace) -> dict:
    from app.agents.scene_frame_check import InvalidReply, counted, parse_reply  # noqa: PLC0415
    from app.pipeline.scene_frames import read_frames  # noqa: PLC0415
    from app.services.bounded_media_review import (  # noqa: PLC0415
        estimate_media_review_cost,
        invoke_bounded_media_review,
    )

    if args.live:
        _refuse_unless_approved(args)
    rows, total = [], 0.0
    for name, (folder, idea, expected) in CASES.items():
        doc, frames = _case(folder)
        check, request = _request(name, doc, frames, idea, args)
        estimate = estimate_media_review_cost(request)
        total += estimate
        row = {
            "case": name,
            "expected": expected,
            "pixels": list(read_frames(doc, frames).codes),
            "estimated_usd": round(estimate, 4),
        }
        if args.live:  # pragma: no cover - the paid call
            if total > args.max_cost_usd:
                row["skipped"] = "over --max-cost-usd"
            else:
                result = invoke_bounded_media_review(request)
                row["status"] = result.status
                if result.raw_text is not None:
                    try:
                        reply = parse_reply(result.raw_text, check)
                        kept = counted(reply, check)
                        row.update(
                            readable=reply.readable,
                            codes=sorted({problem.code for problem in kept}),
                            ignored=[p.model_dump() for p in reply.problems if p not in kept],
                            ok=not kept,
                        )
                    except InvalidReply as exc:
                        row["invalid_reply"] = str(exc)
        rows.append(row)
    return {
        "live": bool(args.live),
        "test_run_id": args.test_run_id,
        "estimated_total_usd": round(total, 4),
        "cases": rows,
        **({} if args.live else {"dry_run": "no --live: nothing was sent to a model"}),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--test-run-id")
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--approve-reservation", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(".scene-frame-look"))
    args = parser.parse_args(argv)
    report = run(args)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    json.dump(report, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
