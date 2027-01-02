"""Run existing paid live evals, or a private case file, on one chosen model.

Plugin mode, every check of the normal eval on another model:

    NOVA_COMPARE_MODEL=<model> NOVA_COMPARE_LOG=<private.jsonl> pytest \\
        -p tests.evals.model_comparison tests/evals/test_retake_detector_evals.py \\
        --eval-mode=live --usage-purpose=live_eval --test-run-id=... --max-cost-usd=... \\
        --approve-reservation

Private mode, cases and their checks written before any answer was read:

    python -m tests.evals.model_comparison --agent brief --cases <private.json> --model <model> \\
        --log <private.jsonl> --test-run-id ... --max-cost-usd ... --approve-reservation

Every arm answers alone: fallbacks are cleared, so a Gemini answer can never stand in for the
model under test. Calls go through the normal paid-call ledger. Logs hold model answers and must
stay outside the repository. Thinking stays at the agent's own level unless NOVA_COMPARE_EFFORT
is set; `thinking_budget` agents get the runtime's light-effort mapping.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

_current: dict[str, Any] = {"case": None}


def _write(row: dict[str, Any]) -> None:
    path = os.environ.get("NOVA_COMPARE_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps(row, ensure_ascii=False) + "\n")


def _call_cost(model: str, call: Any) -> float:
    from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

    return calculate_cost_usd(
        model,
        UsageMeter(
            tokens_in=call.tokens_in,
            tokens_out=call.tokens_out,
            tokens_cached=call.tokens_cached,
            tokens_thoughts=call.tokens_thoughts,
            token_details=getattr(call, "token_details", None) or {},
        ),
    )


def install(model: str | None) -> None:
    """Point every agent run in this process at ``model`` (None: the agent's own model)."""
    from app.agents import _runtime

    original = _runtime.Agent.run

    def run(self: Any, input: Any, *, ctx: Any = None) -> Any:  # noqa: A002
        if type(self.client).__name__ == "CassetteModelClient":
            return original(self, input, ctx=ctx)
        effort = os.environ.get("NOVA_COMPARE_EFFORT")
        self.spec = replace(
            self.spec,
            model=model or self.spec.model,
            fallback_models=(),
            **({"thinking_level": effort} if effort else {}),
        )
        delegate = self.client
        calls: list[Any] = []
        attempts: list[dict[str, Any]] = []

        class Logged:
            def __getattr__(self, name: str) -> Any:
                return getattr(delegate, name)

            def invoke(self, **kwargs: Any) -> Any:
                started = time.perf_counter()
                error = None
                try:
                    call = delegate.invoke(**kwargs)
                    if os.environ.get("NOVA_COMPARE_STRIP_FENCES"):
                        # Measures an adapter that unwraps a ```json block; production has none.
                        fenced = re.fullmatch(
                            r"\s*```(?:json)?\s*(.*?)\s*```\s*", call.raw_text, re.S
                        )
                        if fenced:
                            call = replace(call, raw_text=fenced.group(1))
                    calls.append(call)
                    return call
                except Exception as exc:
                    error = f"{type(exc).__name__}: {str(exc)[:200]}"
                    raise
                finally:
                    attempts.append({"s": round(time.perf_counter() - started, 2), "error": error})

        self.client = Logged()
        started = time.perf_counter()
        error = None
        try:
            return original(self, input, ctx=ctx)
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
            raise
        finally:
            self.client = delegate
            _write(
                {
                    "type": "run",
                    "case": _current["case"],
                    "agent": self.spec.name,
                    "model": self.spec.model,
                    "effort": self.spec.thinking_level,
                    "latency_s": round(time.perf_counter() - started, 2),
                    "attempts": attempts,
                    "error": error,
                    "cost_usd": round(sum(_call_cost(self.spec.model, c) for c in calls), 6),
                    "models_used": sorted({str(c.model_used) for c in calls}),
                    "finish": [str(c.finish_status) for c in calls],
                    "tokens": [
                        [c.tokens_in, c.tokens_cached, c.tokens_out, c.tokens_thoughts]
                        for c in calls
                    ],
                    "answers": [c.raw_text for c in calls],
                }
            )

    _runtime.Agent.run = run  # type: ignore[method-assign]


# ── pytest plugin ────────────────────────────────────────────────────────────


def pytest_configure(config: Any) -> None:  # noqa: ARG001
    if os.environ.get("NOVA_COMPARE_LOG"):
        install(os.environ.get("NOVA_COMPARE_MODEL") or None)


def pytest_runtest_setup(item: Any) -> None:
    _current["case"] = item.nodeid


def pytest_runtest_logreport(report: Any) -> None:
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        _write(
            {
                "type": "test",
                "case": report.nodeid,
                "outcome": report.outcome,
                "why": str(report.longrepr)[-700:] if report.failed else None,
            }
        )


# ── private cases ────────────────────────────────────────────────────────────


def check_brief(output: Any, want: dict[str, Any]) -> list[str]:
    """Plain checks on one request summary. Empty list means it passed."""
    updates = [u.model_dump(mode="json") for u in output.brief_updates]
    texts = [json.dumps(u, ensure_ascii=False).casefold() for u in updates]
    problems = []
    if want.get("scope") and output.request_scope not in want["scope"]:
        problems.append(f"scope {output.request_scope}")
    low, high = want.get("count", [1, 12])
    if not low <= len(updates) <= high:
        problems.append(f"{len(updates)} updates, wanted {low}-{high}")
    for need in want.get("must", []):
        kinds = need.get("kind")
        if not any(
            (not kinds or u.get("kind") in kinds)
            and re.search(need.get("match", ""), t)
            and all((u.get("facts") or {}).get(k) == v for k, v in need.get("facts", {}).items())
            and (not need.get("literal") or need["literal"] == (u.get("literal") or "").strip())
            for u, t in zip(updates, texts, strict=True)
        ):
            problems.append(f"missing {json.dumps(need, ensure_ascii=False)}")
    language = output.conversation_language
    if want.get("language") and language not in (None, want["language"]):
        problems.append(f"language {language}")
    return problems


def _brief(client: Any, case: dict[str, Any], ctx: Any) -> tuple[Any, list[str]]:
    from app.agents._schemas.brief_extractor import BriefExtractionInput
    from app.agents.brief_extractor import BriefExtractorAgent

    output = BriefExtractorAgent(client).run(BriefExtractionInput(**case["input"]), ctx=ctx)
    return output, check_brief(output, case["want"])


def _caption(client: Any, case: dict[str, Any], ctx: Any) -> tuple[Any, list[str]]:
    from app.services import researched_text as rt

    payload = rt.ResearchCopyInput.model_validate(case["input"])
    output = rt.ResearchCopyAgent(client).run(payload, ctx=ctx)
    snapshot = case.get("snapshot") or payload.snapshot
    try:
        if payload.text_design is None:
            rt.research_operations(output.captions, payload.evidence, snapshot, payload.request)
        else:
            rt.designed_operations(
                output, payload.evidence, snapshot, payload.request, payload.text_design
            )
    except rt.ResearchUnavailable as exc:
        return output, [f"rejected: {exc}"]
    return output, [] if output.captions else ["no captions"]


def _overlay(client: Any, case: dict[str, Any], ctx: Any) -> tuple[Any, list[str]]:
    from app.agents.overlay_generation import OverlayGenerationAgent, OverlayPlanInput

    payload = OverlayPlanInput.model_validate(case["input"])
    output = OverlayGenerationAgent(client).run(payload, ctx=ctx)
    return output, [] if bool(output.overlays) == case["want"]["overlays"] else ["no overlay"]


RUNNERS = {"brief": _brief, "caption": _caption, "overlay": _overlay}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=sorted(RUNNERS), required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--only", default=None, help="comma-separated case ids")
    parser.add_argument("--model", default=None)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--usage-purpose", default="live_eval", choices=["live_eval"])
    parser.add_argument("--test-run-id", required=True)
    parser.add_argument("--max-cost-usd", type=float, required=True)
    parser.add_argument("--approve-reservation", action="store_true")
    args = parser.parse_args(argv)
    from .request_following.report import _require_live_guards

    _require_live_guards(args, parser)
    os.environ["NOVA_COMPARE_LOG"] = str(args.log)
    from app.agents._model_client import default_client

    from .runners.eval_runner import build_eval_run_context

    install(args.model)
    only = set(args.only.split(",")) if args.only else None
    for case in json.loads(args.cases.read_text(encoding="utf-8")):
        if only and case["id"] not in only:
            continue
        _current["case"] = case["id"]
        ctx = build_eval_run_context(f"{args.test_run_id}:{case['id']}", is_live=True)
        row: dict[str, Any] = {"type": "test", "case": case["id"]}
        try:
            output, problems = RUNNERS[args.agent](default_client(), case, ctx)
            row["output"] = output.model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - a failed answer is a result here
            problems = [f"failed: {type(exc).__name__}: {str(exc)[:200]}"]
        row.update(outcome="failed" if problems else "passed", why=problems)
        _write(row)
        print(case["id"], row["outcome"], "; ".join(problems)[:160])


if __name__ == "__main__":
    main()
