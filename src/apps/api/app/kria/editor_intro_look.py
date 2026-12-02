from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any

from app.kria.contracts import KriaTurnPlan
from app.kria.reply_language import say
from app.kria.turn_outcome import outcome_diagnostics
from app.pipeline import intro_styles
from app.pipeline.phone_title_look import title_family_of
from app.routes.generative_jobs import variant_render_baseline
from app.services.choice_questions import (
    _INTRO_LOOK_NAMES,
    CONFLICT_INTRO_LOOK,
    latest_open_choice_question,
)
from app.services.client_protocol import current_client_protocol
from app.services.talking_music import UploadedSongRead, uploaded_song

_EDITOR_ORIGIN = "saved_editor_intro"
_REQUESTS = frozenset(
    {"try intro styles", "change intro style", "change the intro style", "giriş stilini değiştir"}
)


def request_or_pick(text: str, events: list[tuple[str, Any]]) -> tuple[dict, str] | bool:
    last = next((i for i in range(len(events) - 1, -1, -1) if events[i][0] == "user"), None)
    if last is not None:
        data = events[last][1]
        selection = data.get("choice_selection") if isinstance(data, dict) else None
        if isinstance(selection, dict):
            question = latest_open_choice_question(events[:last])
            if (
                question
                and question.get("conflict") == _EDITOR_ORIGIN
                and question.get("question_id") == selection.get("question_id")
                and any(o["key"] == selection.get("option_key") for o in question["options"])
            ):
                return question, str(selection["option_key"])
            return False
    return " ".join(text.strip().rstrip(".!?").casefold().split()) in _REQUESTS


def title_rows(variant: dict) -> list[dict]:
    return [
        row
        for row in variant.get("text_elements") or []
        if isinstance(row, dict)
        and title_family_of(row.get("id")) == intro_styles.ROUTE_FAMILIES["talking"]
    ]


def _canonical_title_values(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _canonical_title_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_title_values(item) for item in value]
    return value


def rows_digest(rows: list[dict]) -> str:
    # Swift's JSONEncoder writes integral Doubles as JSON integers. A title
    # cannot become stale solely because 3.0 came back as 3.
    return hashlib.sha256(
        json.dumps(_canonical_title_values(rows), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def unavailable(code: str) -> KriaTurnPlan:
    """The one refusal she sees; ``code`` names the gate that refused, for the turn's outcome."""
    return KriaTurnPlan(
        mode="respond",
        turn_value="recovery",
        diagnostics=outcome_diagnostics("recovery", code),
        response=say(
            en="I couldn't apply that edit, so your video is unchanged.",
            tr="Bu düzenlemeyi uygulayamadım, videon değişmedi.",
        ),
    )


def _pin(job: Any, variant: dict, rows: list[dict]) -> dict[str, str]:
    return {
        "job_id": str(job.id),
        "variant_id": str(variant["variant_id"]),
        "generation": variant_render_baseline(variant),
        "title_rows_digest": rows_digest(rows),
    }


def supported(job: Any, variant: dict | None, item: Any) -> bool:
    return (
        variant is not None
        and job is not None
        and job.id == item.current_job_id
        and intro_styles.route_of(variant, job.assembly_plan or {})[0] == "talking"
        and variant.get("render_status") == "ready"
        and intro_styles.protocol_allows(current_client_protocol())
    )


def _style_op(pin: dict[str, str], words: str, rows: list[dict]) -> dict[str, Any]:
    return {"op": "apply_saved_intro_style", "pin": pin, "title": words, "rows": rows}


async def stage_approved_title(
    words: str, *, job: Any, variant: dict | None, item: Any, duration: float, stage: Any
) -> KriaTurnPlan | None:
    """Her approved words on a saved Talking edit without a title: the look question, with
    nothing staged until she picks (KRI-1734). With no look to offer, the plain title."""
    from app.pipeline.canvas import PORTRAIT  # noqa: PLC0415
    from app.pipeline.phone_subtitled_title import talking_title_element  # noqa: PLC0415

    if variant is None or not supported(job, variant, item) or title_rows(variant):
        return None
    row = talking_title_element(
        words,
        duration_s=3.0,
        first_word_end_s=None,
        timeline_duration_s=duration,
        canvas=PORTRAIT,
    )
    if not row or row["text"] != words:
        return None
    asked = await prepare(True, job=job, variant=variant, item=item, stage=stage, approved=[row])
    if asked is not None and asked.choice_question is not None:
        return asked
    return stage(
        reply=say(en="Updated the opening title.", tr="Açılış başlığı güncellendi."),
        ops=[_style_op(_pin(job, variant, []), words, [row])],
    )


async def prepare(
    request: tuple[dict, str] | bool,
    *,
    job: Any,
    variant: dict | None,
    item: Any,
    stage: Any,
    approved: list[dict] | None = None,
) -> KriaTurnPlan | None:
    """The look question for her title, or her tap on it staged as editor ops.

    ``approved``: the plain title rows of words she approved that are not on the video yet; a
    tap reads them back from the question. Her pick adds them and its look in one draft, and
    "Just the title" adds them as they are."""
    if variant is None or job is None:
        return unavailable("editor_intro_no_target") if isinstance(request, tuple) else None
    if not supported(job, variant, item):
        return unavailable("editor_intro_unsupported") if isinstance(request, tuple) else None
    rows = title_rows(variant)
    if isinstance(request, tuple):
        approved = request[0].get("approved_title_rows")
    pending = [] if rows else list(approved or [])
    shown = rows or pending
    try:
        title = intro_styles.read_title_rows(shown, "talking")
    except intro_styles.TitleRowsInvalid:
        return unavailable("editor_intro_title_rows_invalid")
    variant_id = str(variant["variant_id"])
    baseline = variant_render_baseline(variant)
    pin = _pin(job, variant, rows)
    if isinstance(request, tuple) and request[0].get("editor_intro") != pin:
        return unavailable("editor_intro_stale_pin")
    arguments = {
        "user_id": str(job.user_id),
        "plan_item_id": str(item.id),
        "uploaded_song": UploadedSongRead(uploaded_song(item)),
    }
    offer = await asyncio.to_thread(
        intro_styles.build_offer,
        intro_styles.detach(job),
        variant_id,
        shown,
        baseline,
        save_arguments=arguments,
    )
    offered = offer["options"]
    if not offer["available"] or not all(option.get("preview") for option in offered):
        return unavailable("editor_intro_offer_unavailable")
    if isinstance(request, tuple):
        question, key = request
        selected = next((option for option in offered if option["key"] == key), None)
        previous = next((option for option in question["options"] if option["key"] == key), None)
        if selected is None or previous is None or selected["preview"] != previous.get("preview"):
            return unavailable("editor_intro_option_changed")
        if selected["current"] and not pending:
            return unavailable("editor_intro_already_current")
        ops = []
        if pending:
            ops.append(_style_op(pin, title.words, pending))
            pin = _pin(job, variant, pending)
        if not selected["current"]:
            ops.append(_style_op(pin, title.words, selected["rows"]))
        return stage(
            reply=say(en="Updated the opening title.", tr="Açılış başlığı güncellendi."),
            ops=ops,
        )
    options = []
    for option in offered:
        if option["current"] and not pending:
            continue
        key = option["key"]
        en, tr = ("Just the title", "Sadece başlık") if key == "none" else _INTRO_LOOK_NAMES[key]
        options.append(
            {
                "key": key,
                "label": say(en=en, tr=tr),
                "recommended": option["recommended"],
                "preview": option["preview"],
            }
        )
    if len(options) < 2:
        return unavailable("editor_intro_too_few_looks")
    return KriaTurnPlan(
        mode="respond",
        turn_value="question",
        response=say(en="Which look should it have?", tr="Hangi görünümde olsun?"),
        choice_question={
            "kind": CONFLICT_INTRO_LOOK,
            "version": 2,
            "question_id": str(uuid.uuid4()),
            "conflict": _EDITOR_ORIGIN,
            "input_digest": rows_digest(shown),
            "allow_free_text": False,
            "editor_intro": pin,
            **({"approved_title_rows": pending} if pending else {}),
            "options": options,
        },
    )
