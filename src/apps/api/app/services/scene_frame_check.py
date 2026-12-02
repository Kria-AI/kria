"""Look at three frames of a made scene before the creator does (KRI-1718, KRI-1732).

The render task (`tasks/scene_render.py`) calls `look_at_render` for every scene the scene set
made, after `render_scene` writes the MP4 and before the scene becomes a Visual: a scene that fails
never reaches her Visuals. The scene set's backend (`services/scene_set_backend.py`) follows
`next_step(look)` on its next poll:

* ``keep``: the scene is admitted and placed.
* ``remake``: the first fail. The designer designs the scene once more with the findings as its
  repair issues (`remake_issues`), and the remake is rendered and looked at again (look 2).
* ``fallback``: the second fail. The model-free scene of her own words (`fallback_scene`) is
  rendered and gets the free pixel reading only, so a scene costs at most two paid looks. A
  fallback whose pixels fail too is refused (``scene_frames_failed``, retryable): an unreadable
  scene of her own words must not reach her either.

Each render is a `Stage`: ``first`` and ``remake`` may pay for a look (`LOOKS`), ``fallback`` and
an Edit words render (``words``) are read by the pixels only.

Order, and why: the pixels are read first (`pipeline/scene_frames.py`, free). A black or empty frame
or text the pixels cannot read is a fail with no paid call, so a model that calls an unreadable
frame readable never gets the chance. Only frames the pixels pass are sent, once, through the
bounded image transport with a reservation on the `scene_frame_check` capability
(`AI_OPENAI_SCENE_FRAME_CHECK_BUDGET_USD`, 0 by default: every reserve is refused). A budget stop,
a ledger outage, an unknown provider outcome or a reply that cannot be judged is ``unchecked``:
never a fail (a fail would buy a paid remake) and never a pass (nothing was checked), and the
scene is kept as rendered. With the budget at 0 `look_at_render` does not even ask the ledger
(``budget_off``). The policy is the table `NEXT_STEP`.

Failure list (`tests/evals/test_scene_frame_check_evals.py`):

* F1 text on a busy picture: the typical background reads, the background most like the text
  does not (``text_on_busy_background``), no paid call.
* F2 the model says readable, the pixels say no: the pixels win (no call is made).
* F3 a black frame (decode or renderer failure): ``black_frame``, no paid call.
* F4 an empty frame (every node invisible): ``empty_frame``, no paid call.
* F5 a healthy scene whose frames land mid-entrance: text is judged only at full strength.
* F6 the scene does not show the idea: only the model can say; ``off_idea`` is a fail.
* F7 the reply cites a frame or text that was not issued, contradicts itself or misses the
  schema: ``unchecked`` (``invalid_reply``), never a pass.
* F8 the budget is 0 or spent, or the ledger is down: ``unchecked``, no remake.
* F9 a third look: `next_step` never asks for one; a remake that fails falls back.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from PIL import Image

from app.agents._openai_vision import OpenAIVisionClient
from app.agents._runtime import RunContext
from app.agents.scene_frame_check import (
    PROMPT_VERSION,
    FrameRef,
    InvalidReply,
    SceneFrameCheckInput,
    SceneFrameCheckOutput,
    TextRef,
    parse_reply,
    render_check_prompt,
    response_schema,
)
from app.config import settings
from app.pipeline.scene_doc import SCENE_FPS, SceneDoc
from app.pipeline.scene_frames import (
    PixelVerdict,
    check_frames,
    encode_jpeg,
    judged_texts,
    read_frames,
)
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review

FEATURE = "scene_frame_check"
# One look at three 540x960 frames is about two cents today; the cap leaves room for a longer
# idea and text list, and anything above it is refused before a reservation.
MAX_CALL_USD = 0.08

Status = Literal["pass", "fail", "unchecked"]
Step = Literal["keep", "remake", "fallback"]
NEXT_STEP: dict[tuple[Status, int], Step] = {
    ("pass", 1): "keep",
    ("pass", 2): "keep",
    ("unchecked", 1): "keep",
    ("unchecked", 2): "keep",
    ("fail", 1): "remake",
    ("fail", 2): "fallback",
}

Stage = Literal["first", "remake", "fallback", "words"]
LOOKS: dict[Stage, int] = {"first": 1, "remake": 2}
FRAMES_FAILED = "scene_frames_failed"
# What the designer is told about each finding when it designs the scene once more.
_REMAKE_REASONS = {
    "black_frame": "The rendered frame is black.",
    "empty_frame": "Nothing is drawn on the settled frame.",
    "text_missing": "This text cannot be seen in the rendered frame.",
    "text_low_contrast": "This text does not stand out from what is under it.",
    "text_on_busy_background": "This text sits on a busy background and is hard to read.",
    "unreadable_text": "This text is hard to read in the rendered frame.",
    "cut_off_text": "This text is cut off in the rendered frame.",
    "missing_text": "This text cannot be seen in the rendered frame.",
    "off_idea": "The scene does not show the idea it was made for.",
    "blank_frame": "A rendered frame is blank.",
    "render_glitch": "A rendered frame shows a glitch.",
}


@dataclass(frozen=True)
class SceneFrameVerdict:
    status: Status
    codes: tuple[str, ...]
    pixels: PixelVerdict
    model: SceneFrameCheckOutput | None = None
    reason: str | None = None
    provenance: dict | None = None

    def next_step(self, attempt: int) -> Step:
        """What the make path does after look ``attempt`` (1 or 2) of one scene."""
        return NEXT_STEP[(self.status, attempt)]

    @property
    def remake_note(self) -> str:
        return "The made scene failed a look at three of its frames: " + ", ".join(self.codes)


def check_input(
    doc: SceneDoc, *, idea: str, language: str, frames: Sequence[int]
) -> SceneFrameCheckInput:
    """What the model is told: the frames by id, and each text with the frames it is judged on."""
    refs = [
        FrameRef(frame_id=f"f{i}", frame=frame, t_s=frame / SCENE_FPS)
        for i, frame in enumerate(frames)
    ]
    texts: dict[str, TextRef] = {}
    for ref in refs:
        for primitive in judged_texts(doc, ref.frame):
            node = primitive.node
            shown = primitive.texts[ref.frame] if primitive.texts else node.text
            entry = texts.setdefault(
                node.id, TextRef(text_id=node.id, shown=str(shown)[:160], frame_ids=[])
            )
            entry.frame_ids.append(ref.frame_id)
    return SceneFrameCheckInput(
        language=language, idea=idea, frames=refs, texts=list(texts.values())[:24]
    )


def frames_from_video(video_path: str, doc: SceneDoc) -> list[tuple[int, bytes]]:
    """The check's three frames of a made scene, decoded from its MP4 and encoded as the model
    sees them (`encode_jpeg`)."""
    out = []
    for frame in check_frames(doc):
        png = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                video_path,
                "-vf",
                f"select=eq(n\\,{frame}),scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        ).stdout
        with Image.open(io.BytesIO(png)) as image:
            out.append((frame, encode_jpeg(image)))
    return out


def check_scene_frames(
    doc: SceneDoc,
    *,
    idea: str,
    language: str,
    frames: Sequence[tuple[int, bytes]],
    run_context: RunContext,
    idempotency_key: str,
    client: OpenAIVisionClient | None = None,
) -> SceneFrameVerdict:
    """Pixels first, then at most one paid look. ``frames`` are ``(frame index, JPEG)`` pairs,
    normally `frames_from_video`; see the module docstring for what the caller does next."""
    pixels = read_frames(doc, frames)
    if not pixels.ok:
        return SceneFrameVerdict(status="fail", codes=pixels.codes, pixels=pixels)
    check = check_input(doc, idea=idea, language=language, frames=[f for f, _ in frames])
    request = MediaReviewRequest(
        prompt=render_check_prompt(check),
        frames=tuple(jpeg for _, jpeg in frames),
        frame_dims=tuple(_dims(jpeg) for _, jpeg in frames),
        response_schema=response_schema(check),
        idempotency_key=idempotency_key,
        run_context=run_context,
        max_usd=MAX_CALL_USD,
        prompt_version=PROMPT_VERSION,
        feature=FEATURE,
        capability=FEATURE,
    )
    result = invoke_bounded_media_review(request, client=client)
    provenance = result.provenance.as_json()
    if result.status != "ok" or result.raw_text is None:
        return SceneFrameVerdict(
            status="unchecked", codes=(), pixels=pixels, reason=result.status, provenance=provenance
        )
    try:
        reply = parse_reply(result.raw_text, check)
    except InvalidReply as exc:
        return SceneFrameVerdict(
            status="unchecked",
            codes=(),
            pixels=pixels,
            reason=f"invalid_reply: {exc}",
            provenance=provenance,
        )
    return SceneFrameVerdict(
        status="pass" if reply.ok else "fail",
        codes=reply.codes,
        pixels=pixels,
        model=reply,
        provenance=provenance,
    )


def frames_digest(frames: Sequence[tuple[int, bytes]]) -> str:
    return hashlib.sha256(b"".join(jpeg for _, jpeg in frames)).hexdigest()[:16]


def frame_check_key(operation_id: str, attempt: int, frames: Sequence[tuple[int, bytes]]) -> str:
    """One ledger key per scene operation, look and exact frames: a retry of the same look
    reuses its reservation instead of paying twice."""
    return f"scene_frame_check:{operation_id}:{attempt}:{frames_digest(frames)}"


def after_fail(stage: Stage) -> Stage | None:
    """What the make path renders after a fail at ``stage``; None: the attempt fails."""
    look = LOOKS.get(stage)
    return None if look is None else NEXT_STEP[("fail", look)]  # type: ignore[return-value]


def look_at_render(
    doc: SceneDoc,
    frames: Sequence[tuple[int, bytes]],
    *,
    stage: Stage,
    idea: str,
    language: str,
    run_context: RunContext,
    operation_id: str,
) -> SceneFrameVerdict:
    """The make path's look at one render: the pixels, then the paid look only where ``stage``
    may have one and the budget is set."""
    look = LOOKS.get(stage)
    if look is None or settings.ai_openai_scene_frame_check_budget_usd <= 0:
        pixels = read_frames(doc, frames)
        if not pixels.ok:
            return SceneFrameVerdict(status="fail", codes=pixels.codes, pixels=pixels)
        if look is None:
            return SceneFrameVerdict(status="pass", codes=(), pixels=pixels, reason="pixels_only")
        return SceneFrameVerdict(status="unchecked", codes=(), pixels=pixels, reason="budget_off")
    return check_scene_frames(
        doc,
        idea=idea,
        language=language or "en",
        frames=frames,
        run_context=run_context,
        idempotency_key=frame_check_key(operation_id, look, frames),
    )


def verdict_record(
    verdict: SceneFrameVerdict, *, stage: Stage, frames: Sequence[tuple[int, bytes]]
) -> dict:
    """What the operation keeps of a look: codes and ids only, never her words. ``digest`` lets
    a redelivered render reuse the look of the same frames instead of looking again."""
    found = [[f.code, f.text_id] for f in verdict.pixels.findings]
    if verdict.model is not None:
        found += [[p.code, p.text_id] for p in verdict.model.problems]
    return {
        "status": verdict.status,
        "codes": list(verdict.codes),
        "findings": found[:16],
        "reason": verdict.reason.split(":")[0] if verdict.reason else None,
        "stage": stage,
        "look": LOOKS.get(stage),
        "digest": frames_digest(frames),
        "prompt_version": PROMPT_VERSION if verdict.model is not None else None,
    }


def remake_issues(record: dict) -> list[tuple[str, str, str]]:
    """``(code, path, message)`` for the designer's repair turn, one per finding."""
    issues = []
    for code, text_id in record.get("findings") or [[code, None] for code in record["codes"]]:
        reason = _REMAKE_REASONS.get(code, "A rendered frame failed a look.")
        issues.append((code, f"text {text_id}" if text_id else "frames", reason))
    return issues


def _dims(jpeg: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(jpeg)) as image:
        return image.width, image.height
