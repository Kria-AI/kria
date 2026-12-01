# ruff: noqa: E501  (the HTML page template and usage lines)
"""KRI-1707: a blind compare of scene-designer models (Emir's to run and to pick).

    python -m app.cli.compare_scene_models estimate                                  # free: what a live run reserves
    python -m app.cli.compare_scene_models build --mode replay --out .scene-compare  # free: the tool on cassettes
    python -m app.cli.compare_scene_models build --mode live --arms <models> --passages <ids> \\
        --test-run-id scene-compare-<date> --max-cost-usd 2 --approve-reservation --out .scene-compare
    python -m app.cli.compare_scene_models score --key .scene-compare/key.json --picks picks.json
    python -m app.cli.compare_scene_models controls --json-out fit-controls.json     # free: fit rule vs renderer

``build`` runs each passage of ``tests/evals/scene_designer/compare_passages.json`` (20 fixed
passages, English and Turkish) through the REAL ``design_scene`` loop once per arm, then draws
three stills of every resulting scene with the real scene renderer (measure-only, no MP4). It
writes ``index.html``: one row per passage with her prompt and passage, the arms as unlabeled
letters in a random order per passage, radio buttons, and a button that downloads
``picks.json``. ``montage.png`` is the same board as one image. Which letter was which arm is in
``key.json`` only; its sha256 is on the page and checked by ``score``: do not open it before
picking. ``report.json`` holds per-arm totals only (outcomes, calls, render verdicts), so it is
safe to read before picking; spend is in the ledger under the run's ``--test-run-id``.
``answers/`` keeps every raw answer and scene under the image's neutral name, written as each
arm answers, so a crash or a ledger stop loses nothing paid for (``key.partial.json`` holds the
mapping until the sealed key is written).

Arms. ``--mode live``: each ``--arms`` model (default ``SCENE_DESIGNER_CANDIDATES``) through
``default_client()``, one paid call per turn, each reserved on the cost ledger under
``usage_purpose=live_eval``; the run refuses to start when the worst case (two calls per scene)
exceeds ``--max-cost-usd`` (at most $2, tests/evals/README.md). ``--mode replay``: two arms that
cost nothing, ``cassette`` (the hand-authored eval answer for the passage, when one exists) and
``fallback`` (the model-free scene of her words). A replay run checks the tool; it is never the
compare. An arm that makes no scene is shown as an empty tile with its outcome, never hidden.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

os.environ.setdefault("STORAGE_BUCKET", "scene-compare")
os.environ.setdefault("STORAGE_PROVIDER", "gcs")
os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/nova")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.agents import scene_designer as designer  # noqa: E402
from app.agents._runtime import ModelClient, ModelInvocation, RunContext  # noqa: E402
from app.agents.model_registry import (  # noqa: E402
    SCENE_DESIGNER_CANDIDATES,
    exact_spec,
    provider_of,
)

API = Path(__file__).resolve().parents[2]
PASSAGES = API / "tests" / "evals" / "scene_designer" / "compare_passages.json"
CASSETTES = API / "tests" / "fixtures" / "agent_evals" / "scene_designer" / "golden"
LIVE_COST_CAP_USD = 2.0
THINKING_LEVEL = "medium"  # every arm thinks at the same level, so the compare is the model
STILL_FRACTIONS = (0.25, 0.6, 0.98)
RENDER_SCALE = 0.5
_TILE = (180, 320)


def load_passages(ids: list[str] | None = None) -> list[dict[str, Any]]:
    passages = json.loads(PASSAGES.read_text(encoding="utf-8"))["passages"]
    if ids:
        known = {p["id"] for p in passages}
        if missing := [i for i in ids if i not in known]:
            raise SystemExit(f"unknown passage id(s): {missing}")
        passages = [p for p in passages if p["id"] in ids]
    return passages


# --- arms ---------------------------------------------------------------------------------


class _Cassette(ModelClient):
    """The replay arm: the passage's hand-authored eval answer, every turn."""

    def __init__(self, raw_text: str) -> None:
        self.raw_text = raw_text

    def invoke(self, **_: Any) -> ModelInvocation:
        return ModelInvocation(raw_text=self.raw_text)


class _Recording(ModelClient):
    """Keeps every answer a paid arm gave, so a picked arm can be re-rendered or replayed later
    without paying again."""

    def __init__(self, delegate: ModelClient) -> None:
        self.delegate = delegate
        self.raw_texts: list[str] = []

    def invoke(self, **kwargs: Any) -> ModelInvocation:
        invocation = self.delegate.invoke(**kwargs)
        self.raw_texts.append(invocation.raw_text)
        return invocation


def _summary(design: designer.SceneDesign | None, **extra: Any) -> dict[str, Any]:
    if design is None:
        return extra
    return {
        "outcome": design.outcome,
        "reason": design.reason,
        "calls": design.calls,
        "turns": [list(codes) for codes in design.turns],
        "repairs": sorted({r.code for r in design.repairs}),
        **extra,
    }


def run_arm(
    arm: str, passage: dict[str, Any], *, mode: str, ctx: RunContext | None
) -> tuple[Any, dict, list[str]]:
    """(scene document or None, what happened, the raw answers) for one passage on one arm.
    Never raises."""
    inp = designer.SceneDesignInput.model_validate(passage["input"])
    if mode == "replay":
        if arm == "fallback":
            doc, _ = designer.fallback_scene(inp)
            return doc, {"outcome": "simplified" if doc else "not_designed", "calls": 0}, []
        cassette = CASSETTES / f"{passage['id']}.json"
        if not cassette.exists():
            return None, {"outcome": "no_answer", "calls": 0}, []
        client = _Recording(_Cassette(json.loads(cassette.read_text(encoding="utf-8"))["raw_text"]))
        design = designer.design_scene(inp, client=client, ctx=ctx)
        return design.doc, _summary(design), client.raw_texts
    from app.agents._model_client import default_client  # noqa: PLC0415

    client = _Recording(default_client())
    try:
        design = designer.design_scene(
            inp, client=client, ctx=ctx, model=arm, thinking_level=THINKING_LEVEL
        )
    except Exception as exc:  # noqa: BLE001 - a provider failure or a ledger stop is the arm's result
        return None, {"outcome": "error", "error": type(exc).__name__}, client.raw_texts
    return design.doc, _summary(design), client.raw_texts


# --- drawing ------------------------------------------------------------------------------


def render_strip(doc: Any, out_png: Path) -> dict[str, Any]:
    """Three stills of the scene side by side, plus the renderer's text verdicts."""
    from app.pipeline.scene_render import SceneRenderError, render_unchecked  # noqa: PLC0415

    frames = sorted(
        {min(doc.duration_frames - 1, round(f * doc.duration_frames)) for f in STILL_FRACTIONS}
    )
    with tempfile.TemporaryDirectory(prefix="scene_compare_") as tmp:
        try:
            receipt = render_unchecked(
                doc, None, stills=frames, stills_dir=tmp, render_scale=RENDER_SCALE
            )
        except SceneRenderError as exc:
            _placeholder(out_png, f"render failed: {str(exc)[:60]}")
            return {"render_ok": False, "render_error": str(exc)[:300]}
        stills = [Image.open(receipt.stills[f]).convert("RGB").resize(_TILE) for f in frames]
    strip = Image.new(
        "RGB", (_TILE[0] * len(stills) + 8 * (len(stills) - 1), _TILE[1]), (40, 40, 40)
    )
    for index, still in enumerate(stills):
        strip.paste(still, (index * (_TILE[0] + 8), 0))
    strip.save(out_png)
    failed = [f"{v.id}: {', '.join(v.reasons)}" for v in receipt.text if not v.ok]
    return {"render_ok": not failed, "render_failures": failed}


def _placeholder(out_png: Path, label: str) -> None:
    width = _TILE[0] * 3 + 16
    tile = Image.new("RGB", (width, _TILE[1]), (28, 28, 30))
    ImageDraw.Draw(tile).text(
        (16, _TILE[1] // 2 - 12), label, fill=(200, 200, 200), font=ImageFont.load_default(size=18)
    )
    tile.save(out_png)


# --- the board ----------------------------------------------------------------------------


def build(
    passages: list[dict[str, Any]],
    arms: list[str],
    out_dir: Path,
    *,
    mode: str,
    ctx: RunContext | None,
    seed: int | None,
) -> dict[str, Any]:
    rng = random.Random(seed if seed is not None else int.from_bytes(os.urandom(8), "big"))
    images = out_dir / "images"
    images.mkdir(parents=True, exist_ok=True)
    answers = out_dir / "answers"
    answers.mkdir(exist_ok=True)
    rows: list[dict[str, Any]] = []
    totals: dict[str, dict[str, Any]] = {
        arm: {"outcomes": {}, "calls": 0, "render_failed": 0} for arm in arms
    }
    for passage in passages:
        order = list(arms)
        rng.shuffle(order)
        token = hashlib.sha256(f"{passage['id']}|{rng.random()}".encode()).hexdigest()[:10]
        candidates = []
        for letter, arm in zip("ABCDEFGH", order, strict=False):
            doc, info, raw_texts = run_arm(arm, passage, mode=mode, ctx=ctx)
            name = f"item-{token}-{letter.lower()}.png"
            # Written before rendering, under the neutral name and without the arm, so a crash
            # later in the run loses nothing that was paid for and the file does not unblind.
            answer = {
                "passage": passage["id"],
                "outcome": info.get("outcome"),
                "raw_texts": raw_texts,
                "doc": doc.model_dump(mode="json") if doc is not None else None,
            }
            (answers / name.replace(".png", ".json")).write_text(
                json.dumps(answer, ensure_ascii=False), encoding="utf-8"
            )
            if doc is None:
                _placeholder(images / name, f"no scene ({info.get('outcome')})")
                info["render_ok"] = None
            else:
                info.update(render_strip(doc, images / name))
            candidates.append({"letter": letter, "arm": arm, "file": name, **info})
            total = totals[arm]
            total["outcomes"][info.get("outcome")] = (
                total["outcomes"].get(info.get("outcome"), 0) + 1
            )
            total["calls"] += info.get("calls") or 0
            total["render_failed"] += info.get("render_ok") is False
        inp = passage["input"]
        rows.append(
            {
                "passage": passage["id"],
                "language": inp["language"],
                "prompt": inp["prompt"],
                "text": " ".join(word["text"] for word in inp["passage"]),
                "facts": inp.get("facts", []),
                "candidates": candidates,
            }
        )
        # The sealed key is written once at the end; until then this holds the mapping.
        partial = json.dumps({"mode": mode, "arms": arms, "rows": rows}, ensure_ascii=False)
        (out_dir / "key.partial.json").write_text(partial, encoding="utf-8")
    rng.shuffle(rows)
    for number, row in enumerate(rows, start=1):
        row["n"] = number
    key = {"version": 1, "mode": mode, "arms": arms, "rows": rows}
    key_text = json.dumps(key, indent=2, ensure_ascii=False)
    (out_dir / "key.json").write_text(key_text, encoding="utf-8")
    (out_dir / "key.partial.json").unlink(missing_ok=True)
    digest = hashlib.sha256(key_text.encode()).hexdigest()
    (out_dir / "index.html").write_text(_page(rows, digest, demo=mode != "live"), encoding="utf-8")
    _montage(rows, out_dir)
    report = {"mode": mode, "passages": len(rows), "arms": totals, "key_sha256": digest}
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def _page(rows: list[dict[str, Any]], digest: str, *, demo: bool) -> str:
    sections = []
    for row in rows:
        n = row["n"]
        cards = "".join(
            f'<figure><figcaption>{c["letter"]}</figcaption><img src="images/{c["file"]}" alt="{c["letter"]}"></figure>'
            for c in row["candidates"]
        )
        picks = "".join(
            f'<label><input type="radio" name="p{n}" value="{c["letter"]}"> {c["letter"]}</label>'
            for c in row["candidates"]
        )
        facts = "".join(f"<li>{html.escape(fact)}</li>" for fact in row["facts"])
        sections.append(
            f"<section><h2>{n}. {html.escape(row['prompt'])}</h2>"
            f'<p class="said">{html.escape(row["text"])}</p>'
            + (f"<ul>{facts}</ul>" if facts else "")
            + f'<div class="row">{cards}</div><div class="pick" data-n="{n}">{picks}'
            f'<label><input type="radio" name="p{n}" value="tie"> Cannot tell</label></div></section>'
        )
    banner = (
        '<p class="warn">Tool check: hand-authored cassettes and the fallback scene. This is not the compare.</p>'
        if demo
        else ""
    )
    return f"""<!doctype html><meta charset="utf-8"><title>Scenes, blind compare</title>
<meta name="key-sha256" content="{digest}">
<style>body{{font:15px system-ui;background:#111;color:#eee;margin:24px}}.row{{display:flex;flex-wrap:wrap;gap:20px}}
figure{{margin:0}}figcaption{{font-weight:700;margin-bottom:4px}}img{{height:320px;border-radius:6px}}
section{{margin-bottom:40px}}label{{margin-right:16px}}.warn{{color:#fb4}}.said{{color:#bbb;max-width:900px}}</style>
<h1>Which scene would you ship?</h1>{banner}
<p>Each row is one passage: her prompt, what she said, and the scenes, three moments each. Pick the one you would ship, or "Cannot tell".
Do not open key.json until you have downloaded your picks. Key fingerprint (sha256): <code>{digest}</code></p>
{"".join(sections)}
<button onclick="dl()">Download picks.json</button>
<script>function dl(){{const o={{}};document.querySelectorAll('.pick').forEach(e=>{{const c=e.querySelector('input:checked');o[e.dataset.n]=c?c.value:null}});
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(o,null,1)],{{type:'application/json'}}));a.download='picks.json';a.click()}}</script>"""


def _montage(rows: list[dict[str, Any]], out_dir: Path) -> None:
    if not rows:
        return
    pad, label_h = 12, 34
    strip_w = _TILE[0] * 3 + 16
    columns = max(len(row["candidates"]) for row in rows)
    width = pad + columns * (strip_w + pad)
    row_h = label_h + _TILE[1] + pad
    sheet = Image.new("RGB", (width, len(rows) * row_h + pad), (17, 17, 17))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=20)
    for index, row in enumerate(rows):
        top = pad + index * row_h
        for column, candidate in enumerate(row["candidates"]):
            left = pad + column * (strip_w + pad)
            draw.text(
                (left, top + 6), f"{row['n']}{candidate['letter']}", fill=(235, 235, 235), font=font
            )
            sheet.paste(
                Image.open(out_dir / "images" / candidate["file"]).convert("RGB"),
                (left, top + label_h),
            )
    sheet.save(out_dir / "montage.png")


def score(key_path: Path, picks_path: Path) -> dict[str, Any]:
    key_text = key_path.read_text(encoding="utf-8")
    index = key_path.with_name("index.html")
    if index.exists():
        committed = (
            index.read_text(encoding="utf-8").split('name="key-sha256" content="')[1].split('"')[0]
        )
        if hashlib.sha256(key_text.encode()).hexdigest() != committed:
            raise SystemExit("key.json does not match the fingerprint on the page: it was changed")
    key = json.loads(key_text)
    picks = json.loads(picks_path.read_text(encoding="utf-8"))
    wins = {arm: {"all": 0, "en": 0, "tr": 0} for arm in key["arms"]}
    tally = {"cannot_tell": 0, "unanswered": 0, "excluded_incomplete": 0}
    for row in key["rows"]:
        choice = picks.get(str(row["n"]))
        # A provider failure or the ledger's cap left an arm out of this row: the row cannot
        # compare the arms, so it counts for none of them.
        if any(c.get("outcome") == "error" for c in row["candidates"]):
            tally["excluded_incomplete"] += 1
        elif choice is None:
            tally["unanswered"] += 1
        elif choice == "tie":
            tally["cannot_tell"] += 1
        else:
            arm = next(c["arm"] for c in row["candidates"] if c["letter"] == choice)
            wins[arm]["all"] += 1
            wins[arm][row["language"]] += 1
    return {"wins": wins, **tally, "rows": len(key["rows"]), "demo": key["mode"] != "live"}


# --- cost ---------------------------------------------------------------------------------


# A guess until a priced pilot measures them: tokens per answer, thinking tokens at "medium",
# and the share of scenes that need the repair turn.
GUESS_ANSWER_TOKENS = 1_500
GUESS_THOUGHT_TOKENS = 3_000
GUESS_REPAIR_RATE = 0.4


def estimate(passages: list[dict[str, Any]], arms: list[str]) -> dict[str, Any]:
    """What a live run reserves and spends per arm.

    ``max_call_reservation_usd`` is the ledger's per-call reservation (full output cap, and for
    Gemini the same again for thinking). The ledger holds a run to its approved cap on settled
    spend plus in-flight reservations, so a run stops there; ``worst_case_usd`` (two calls per
    scene, every call at its cap) is the ceiling, ``expected_usd`` uses the GUESS_* values.
    """
    from app.services.ai_cost_control import (  # noqa: PLC0415
        UsageMeter,
        calculate_cost_usd,
        estimate_call_cost_usd,
    )

    previous = max(
        (
            json.loads(json.loads(p.read_text(encoding="utf-8"))["raw_text"])
            for p in CASSETTES.glob("*.json")
        ),
        key=lambda answer: len(json.dumps(answer)),
    )
    out: dict[str, Any] = {}
    for arm in arms:
        agent = designer.SceneDesignerAgent(None, model=arm, thinking_level=THINKING_LEVEL)
        worst = expected = top = 0.0
        prompt_bytes = 0
        for passage in passages:
            inp = designer.SceneDesignInput.model_validate(passage["input"])
            issue = designer.Issue(code="text_overflow", path="nodes.0", message="x" * 200)
            ask = inp.model_copy(
                update={"repair": designer.RepairAsk(previous=previous, issues=[issue])}
            )
            for prompt, share in (
                (agent.render_prompt(inp), 1.0),
                (agent.render_prompt(ask), GUESS_REPAIR_RATE),
            ):
                reserve = estimate_call_cost_usd(
                    model=arm,
                    prompt=prompt,
                    max_output_tokens=agent.max_output_tokens,
                    media_mime=None,
                )
                top = max(top, reserve)
                worst += reserve
                spent = calculate_cost_usd(
                    arm,
                    UsageMeter(
                        tokens_in=len(prompt.encode()) // 4,
                        tokens_out=GUESS_ANSWER_TOKENS,
                        tokens_thoughts=GUESS_THOUGHT_TOKENS,
                    ),
                )
                expected += share * spent
                prompt_bytes = max(prompt_bytes, len(prompt.encode()))
        out[arm] = {
            "passages": len(passages),
            "longest_prompt_bytes": prompt_bytes,
            "max_call_reservation_usd": round(top, 3),
            "worst_case_usd": round(worst, 3),
            "expected_usd": round(expected, 3),
        }
    out["total"] = {
        key: round(sum(v[key] for v in out.values()), 3)
        for key in ("worst_case_usd", "expected_usd")
    }
    return out


# (text, box width, max lines): the fit rule must agree with the renderer on each.
FIT_CONTROLS = {
    "tr_long_word_narrow_box": ("Çekoslovakyalılaştıramadıklarımızdanmışsınız", 400, 3),
    "tr_long_word_full_width": ("Çekoslovakyalılaştıramadıklarımızdanmışsınız", 972, 1),
    "tr_caps_word_fallback_box": ("ÇEKOSLOVAKYALILAŞTIRAMADIKLARIMIZDANMIŞSINIZÇOK", 920, 4),
    "pitch_label_row_of_four": ("Osimhen", 117, 1),
    "pitch_label_row_of_three": ("Osimhen", 146, 1),
    "pitch_label_row_of_one": ("Osimhen", 292, 1),
    "two_lines_in_one": ("Rent or buy in Lisbon this year", 300, 1),
}


def fit_controls() -> list[dict[str, Any]]:
    """The designer's fit rule against the real renderer's verdict, both ways."""
    from app.pipeline.scene_design_rules import fit_issues  # noqa: PLC0415
    from app.pipeline.scene_doc import check_scene_doc  # noqa: PLC0415
    from app.pipeline.scene_render import render_unchecked  # noqa: PLC0415

    out = []
    for name, (text, width, lines) in FIT_CONTROLS.items():
        node = {
            "id": "w",
            "type": "text",
            "text": text,
            "size": 72,
            "width": width,
            "max_lines": lines,
            "y": 600,
        }
        doc = check_scene_doc(
            {
                "version": 1,
                "duration_frames": 60,
                "background": {"type": "solid", "color": "#111111"},
                "nodes": [node],
            }
        ).doc
        rule_fits = not fit_issues(doc)
        verdict = render_unchecked(doc, None).text[0]
        renders = "does not fit its box at the minimum size" not in verdict.reasons
        out.append(
            {
                "name": name,
                "rule_fits": rule_fits,
                "renderer_fits": renders,
                "agree": rule_fits == renders,
            }
        )
    return out


def _live_ctx(args: argparse.Namespace) -> RunContext:
    if not (args.test_run_id and args.max_cost_usd and args.approve_reservation):
        raise SystemExit(
            "Refusing paid compare: --test-run-id, --max-cost-usd and --approve-reservation are all required."
        )
    from app.config import settings  # noqa: PLC0415

    if not settings.ai_cost_control_enabled:
        # Off, a Gemini call reserves nothing: the spend would bypass the ledger.
        raise SystemExit(
            "Refusing paid compare: set AI_COST_CONTROL_ENABLED=true with a migrated ledger database."
        )
    if not 0 < args.max_cost_usd <= LIVE_COST_CAP_USD:
        raise SystemExit(
            f"Refusing paid compare: --max-cost-usd must be within (0, ${LIVE_COST_CAP_USD:.2f}]."
        )
    return RunContext(
        request_id=f"scene-compare:{args.test_run_id}",
        usage_purpose="live_eval",
        test_run_id=args.test_run_id,
        estimated_max_cost_usd=args.max_cost_usd,
        reservation_approved=True,
        extra={"skip_langfuse_trace": True, "skip_agent_run_persist": True},
    )


def _emit(result: Any, path: str | None) -> None:
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    print(text, end="")
    if path:
        Path(path).write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="compare_scene_models",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("build", "estimate"):
        p = sub.add_parser(name)
        p.add_argument("--arms", help="comma-separated models (default: SCENE_DESIGNER_CANDIDATES)")
        p.add_argument("--passages", help="comma-separated passage ids (default: all 20)")
    b = sub.choices["build"]
    b.add_argument("--mode", choices=["replay", "live"], default="replay")
    b.add_argument("--out", default=".scene-compare")
    b.add_argument("--seed", type=int, default=None)
    b.add_argument("--test-run-id")
    b.add_argument("--max-cost-usd", type=float)
    b.add_argument("--approve-reservation", action="store_true")
    c = sub.add_parser("controls", help="the fit rule against the renderer (free, needs Deno)")
    for p in (c, sub.choices["estimate"]):
        # The renderer logs to stdout, so a result kept as evidence goes to its own file.
        p.add_argument("--json-out", help="also write the result to this file")
    s = sub.add_parser("score")
    s.add_argument("--key", required=True)
    s.add_argument("--picks", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "score":
        print(json.dumps(score(Path(args.key), Path(args.picks)), indent=2))
        return 0
    if args.cmd == "controls":
        results = fit_controls()
        _emit(results, args.json_out)
        return 0 if all(result["agree"] for result in results) else 1
    passages = load_passages(args.passages.split(",") if args.passages else None)
    live_arms = args.arms.split(",") if args.arms else list(SCENE_DESIGNER_CANDIDATES)
    # An unregistered name has no provider, so the runtime would reserve nothing for it.
    if unknown := [
        arm for arm in live_arms if exact_spec(arm) is None and provider_of(arm) != "google"
    ]:
        raise SystemExit(f"unknown model(s), not in model_registry: {unknown}")
    if args.cmd == "estimate":
        _emit(estimate(passages, live_arms), args.json_out)
        return 0
    if args.mode == "replay":
        report = build(
            passages,
            ["cassette", "fallback"],
            Path(args.out).resolve(),
            mode="replay",
            ctx=None,
            seed=args.seed,
        )
    else:
        ctx = _live_ctx(args)
        costs = estimate(passages, live_arms)
        top = max(costs[arm]["max_call_reservation_usd"] for arm in live_arms)
        if top > args.max_cost_usd:
            raise SystemExit(
                f"Refusing paid compare: one call reserves ${top:.2f} > approved ${args.max_cost_usd:.2f}."
            )
        # The ledger stops the run at the cap. Arms run per passage, so a stop leaves at most one
        # row incomplete, and `score` leaves that row out.
        print(
            f"expected ${costs['total']['expected_usd']:.2f}; the ledger stops the run at ${args.max_cost_usd:.2f}"
        )
        report = build(
            passages, live_arms, Path(args.out).resolve(), mode="live", ctx=ctx, seed=args.seed
        )
    print(json.dumps(report, indent=2))
    print(
        f"board: {Path(args.out) / 'index.html'}  montage: {Path(args.out) / 'montage.png'}  (key.json: do not open before picking)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
