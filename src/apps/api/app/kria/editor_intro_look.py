from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any

from app.kria.contracts import KriaTurnPlan
from app.kria.reply_language import say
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


def rows_digest(rows: list[dict]) -> str:
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def unavailable() -> KriaTurnPlan:
    return KriaTurnPlan(
        mode="respond",
        turn_value="recovery",
        response=say(
            en="I couldn't apply that edit, so your video is unchanged.",
            tr="Bu düzenlemeyi uygulayamadım, videon değişmedi.",
        ),
    )


async def prepare(
    request: tuple[dict, str] | bool,
    *,
    job: Any,
    variant: dict | None,
    item: Any,
    stage: Any,
) -> KriaTurnPlan | None:
    if variant is None or job is None or job.id != item.current_job_id:
        return unavailable() if isinstance(request, tuple) else None
    assembly = job.assembly_plan or {}
    if (
        intro_styles.route_of(variant, assembly)[0] != "talking"
        or variant.get("render_status") != "ready"
        or not intro_styles.protocol_allows(current_client_protocol())
    ):
        return unavailable() if isinstance(request, tuple) else None
    rows = title_rows(variant)
    try:
        title = intro_styles.read_title_rows(rows, "talking")
    except intro_styles.TitleRowsInvalid:
        return unavailable()
    variant_id = str(variant["variant_id"])
    baseline = variant_render_baseline(variant)
    pin = {
        "job_id": str(job.id),
        "variant_id": variant_id,
        "generation": baseline,
        "title_rows_digest": rows_digest(rows),
    }
    if isinstance(request, tuple) and request[0].get("editor_intro") != pin:
        return unavailable()
    arguments = {
        "user_id": str(job.user_id),
        "plan_item_id": str(item.id),
        "uploaded_song": UploadedSongRead(uploaded_song(item)),
    }
    offer = await asyncio.to_thread(
        intro_styles.build_offer,
        intro_styles.detach(job),
        variant_id,
        rows,
        baseline,
        save_arguments=arguments,
    )
    offered = offer["options"]
    if not offer["available"] or not all(option.get("preview") for option in offered):
        return unavailable()
    if isinstance(request, tuple):
        question, key = request
        selected = next((option for option in offered if option["key"] == key), None)
        previous = next((option for option in question["options"] if option["key"] == key), None)
        if selected is None or previous is None or selected["preview"] != previous.get("preview"):
            return unavailable()
        if selected["current"]:
            return unavailable()
        return stage(
            reply=say(en="Updated the opening title.", tr="Açılış başlığı güncellendi."),
            ops=[
                {
                    "op": "apply_saved_intro_style",
                    "pin": pin,
                    "title": title.words,
                    "rows": selected["rows"],
                }
            ],
        )
    options = []
    for option in offered:
        if option["current"]:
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
        return unavailable()
    return KriaTurnPlan(
        mode="respond",
        turn_value="question",
        response=say(en="Which look should it have?", tr="Hangi görünümde olsun?"),
        choice_question={
            "kind": CONFLICT_INTRO_LOOK,
            "version": 2,
            "question_id": str(uuid.uuid4()),
            "conflict": _EDITOR_ORIGIN,
            "input_digest": pin["title_rows_digest"],
            "allow_free_text": False,
            "editor_intro": pin,
            "options": options,
        },
    )
