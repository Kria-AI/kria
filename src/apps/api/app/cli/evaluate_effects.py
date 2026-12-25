"""CLI: evaluate the 11 fal effect examples against native edits (KRI-1833).

    cd src/apps/api
    .venv/bin/python -m app.cli.evaluate_effects --out /tmp/effect-eval

Routine runs use synthetic cached fixtures and make zero paid calls. A live paid
run is refused unless KRIA_EFFECT_EVAL_LIVE, KRIA_EFFECT_EVAL_APPROVED and a
positive KRIA_EFFECT_EVAL_BUDGET_USD are all set; this revision still refuses to
spend, and records that gate in the report.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.evals.effect_quality import LiveEvalRefused, harness_passed, run_evaluation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".effect-eval"))
    parser.add_argument("--judge", default=None)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run_evaluation(out_dir=args.out, judge=args.judge, live=args.live)
    except LiveEvalRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps({"decision": report["release"]["decision"], "paid_calls": report["paid_calls"]})
    )
    return 0 if harness_passed(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())
