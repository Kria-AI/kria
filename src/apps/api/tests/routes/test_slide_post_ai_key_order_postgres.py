# ruff: noqa: F811
"""KRI-1742 Battersea Slider: the second AI chat edit was refused before the model (Postgres).

Creator journey, with the prod flags (recoverable AI requests + text appearance on): a
photos-only Slider post. Chat 1 "add a title to each photo" works. Chat 2 "change only the
lake slide", sent with the staged (unsaved) draft, came back ``rejected`` ("This original
request cannot run on this editor version") and the model was never called.

Cause: admission pins each request with ``executor_manifest``, whose ``prompt_digest``
hashes the prompt rendered from the captured input. That input is stored in a JSONB column
and PostgreSQL returns object keys in its own order. Delivery re-renders the prompt from the
JSONB copy; the TEXT APPEARANCE lines dump each text target's settings in key order, so
identical settings in another key order give other prompt bytes, another digest, and
``supported()`` refused the request as if it were a different one.

Every test drives the real routes (``/slide-post/ai-requests`` -> PUT -> GET) through
``TestClient(app)`` against a real ``*_test`` database. Only the edit-copilot model call
(replaced by the REAL parser over fixed ops) and the broker publish are stubbed: no paid
model, no network.

Failure modes, written before the change:
F1  Photos-only post: chat 1 adds titles, chat 2 (staged, unsaved draft) edits only the lake
    title -> both ``completed``/``edited``; the model runs exactly once per chat.
F2  The JSONB copy really is reordered (otherwise this file proves nothing): a stored
    text-appearance target holds the same settings as the one the server builds from the
    same bars, in a different key order.
F3  The manifest pinned at admission equals the one recomputed from the JSONB copy.
F4  The prompt the model receives hashes to the pinned ``prompt_digest`` (the pin describes
    what runs, it is not merely self-consistent).
F5  Chat 2 changes only the lake slide: every other slide (texts, style, look, order) is
    identical to the staged draft and the lake title keeps its style.
F6  Save chat 2's draft, reopen (GET), and chat 3 with no local draft (the stored JSONB
    draft) also completes; the reopened draft is the saved one.
F7  A client that sends the staged draft with its keys in another order gets the same
    outcome: key order is not part of a request's identity.
F8  Not loosened: after admission, a changed pinned input (other text in the stored
    snapshot) or a changed pinned prompt digest is still rejected with no model call.
F9  A post that already has titles before the first chat edit: chat 1 completes too.

Repeatable artifact: set ``BATTERSEA_EVIDENCE_DIR`` to write ``report.json`` (statuses,
model calls, stored vs recomputed digests, key orders, slides before/after chat 2).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agents.edit_copilot import EditCopilotInput
from app.config import settings
from app.database import sync_session
from app.models import PlanItem, SlidePostAIRequest
from app.schemas.slide_post import SlidePostDraft
from app.services import kria_editor_ops
from app.services.slide_post_ai_prepared import executor_manifest
from app.services.slide_post_ai_requests import SQLAIRequestStore
from tests.routes.test_slide_post_binding_save_postgres import (  # noqa: F401
    _flags,
    _ParsedOps,
    _save_body,
    _stored,
    client,
    seeded,
)

TITLES = ["Battersea", "Park", "Lake", "Bridge", "Sunset"]
LAKE = 2
REJECTED = "This original request cannot run on this editor version. Send a new instruction."
EVIDENCE: dict[str, Any] = {"steps": []}


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> list[EditCopilotInput]:
    """Prod flags for this path; the model replaced by the real parser over fixed ops."""
    monkeypatch.setattr(settings, "slide_post_ai_recovery_enabled", True)
    monkeypatch.setattr(settings, "text_appearance_enabled", True)
    monkeypatch.setattr(
        "app.tasks.slide_post_ai_delivery.execute_slide_post_ai_request.delay", lambda *_: None
    )
    inputs: list[EditCopilotInput] = []

    class Recording(_ParsedOps):
        def run(self, agent_input: EditCopilotInput, ctx: object = None) -> Any:
            inputs.append(agent_input)
            return super().run(agent_input, ctx)

    monkeypatch.setattr("app.agents._model_client.default_client", lambda: object())
    monkeypatch.setattr(
        "app.services.slide_post_chat_edit.chat_agent", lambda client, draft: Recording(client)
    )
    return inputs


@pytest.fixture
def photos_only(seeded: SimpleNamespace) -> SimpleNamespace:
    """The seeded post without any slide text: a fresh Slider post of photos."""
    with sync_session() as db:
        item = db.get(PlanItem, seeded.item_id)
        stored = copy.deepcopy(item.slide_post)
        for slide in stored["slides"]:
            slide.pop("edits", None)
        item.slide_post = stored
        db.commit()
    return seeded


# ------------------------------------------------------------------ helpers


def _chat(
    client: TestClient,
    seeded: SimpleNamespace,
    message: str,
    *,
    expected_version: int,
    draft: dict | None = None,
) -> tuple[uuid.UUID, dict]:
    """What iOS ``SlidePostEditorModel.chatEdit`` sends: the staged draft while unsaved."""
    key = uuid.uuid4()
    inner: dict[str, Any] = {
        "client_request_id": str(key).upper(),
        "message": message,
        "expected_version": expected_version,
    }
    if draft is not None:
        inner["draft"] = draft
    response = client.post(
        f"/plan-items/{seeded.item_id}/slide-post/ai-requests",
        json={
            "client_request_id": str(key).upper(),
            "project_id": str(seeded.thread_id),
            "kind": "chat_edit",
            "input": inner,
        },
    )
    assert response.status_code == 200, response.text
    return key, response.json()


def _row(key: uuid.UUID) -> SlidePostAIRequest:
    with sync_session() as db:
        return db.get(SlidePostAIRequest, key)


def _record(step: str, key: uuid.UUID, receipt: dict, model: list) -> None:
    prepared = _row(key).prepared_input or {}
    manifest = prepared.get("manifest") or {}
    snapshot = prepared.get("snapshot")
    EVIDENCE["steps"].append(
        {
            "step": step,
            "status": receipt["status"],
            "outcome": (receipt.get("result") or {}).get("outcome"),
            "message": (receipt.get("result") or {}).get("message"),
            "model_calls_so_far": len(model),
            "pinned_prompt_digest": manifest.get("prompt_digest"),
            "recomputed_prompt_digest": (
                executor_manifest("chat_edit", snapshot)["prompt_digest"] if snapshot else None
            ),
        }
    )


def _reversed_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reversed_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reversed_keys(item) for item in value]
    return value


def _add_titles() -> list[dict]:
    return [
        {"op": "add_text", "text": text, "start_s": float(n), "end_s": float(n + 1), "clip_id": sid}
        for n, (sid, text) in enumerate(zip([f"s{i}" for i in range(5)], TITLES, strict=True))
    ]


def _first_edit(client, seeded, model) -> dict:
    _ParsedOps.ops = _add_titles()
    key, receipt = _chat(client, seeded, "Add a title to each photo", expected_version=1)
    _record("chat 1: add a title to each photo", key, receipt, model)
    assert receipt["status"] == "completed", receipt
    assert receipt["result"]["outcome"] == "edited", receipt["result"]
    staged = receipt["result"]["draft"]
    assert [s["edits"]["texts"][0]["text"] for s in staged["slides"]] == TITLES
    return staged


def _lake_edit(client, seeded, staged: dict, model) -> tuple[uuid.UUID, dict]:
    _ParsedOps.ops = [{"op": "edit_text", "bar_index": LAKE, "text": "The lake at dusk"}]
    key, receipt = _chat(
        client, seeded, "Change only the lake slide", expected_version=1, draft=staged
    )
    _record("chat 2: change only the lake slide", key, receipt, model)
    return key, receipt


def _assert_only_lake_changed(before: dict, after: dict) -> None:
    assert [s["id"] for s in after["slides"]] == [s["id"] for s in before["slides"]]
    assert [s["asset_id"] for s in after["slides"]] == [s["asset_id"] for s in before["slides"]]
    for index, (old, new) in enumerate(zip(before["slides"], after["slides"], strict=True)):
        if index != LAKE:
            assert new == old, f"slide {index} changed"
            continue
        old_texts, new_texts = old["edits"]["texts"], new["edits"]["texts"]
        assert [t["text"] for t in new_texts] == ["The lake at dusk"]
        style = {k: v for k, v in old_texts[0].items() if k not in {"text", "edited"}}
        assert {k: v for k, v in new_texts[0].items() if k in style} == style
        assert {k: v for k, v in new["edits"].items() if k not in {"text", "texts"}} == {
            k: v for k, v in old["edits"].items() if k not in {"text", "texts"}
        }
    assert after["cover_index"] == before["cover_index"]
    assert after["caption"] == before["caption"]


# ------------------------------------------------------------------ the journey


def test_second_chat_edit_reaches_the_model_after_the_jsonb_round_trip(
    client: TestClient, photos_only: SimpleNamespace, model: list[EditCopilotInput]
) -> None:
    seeded = photos_only
    EVIDENCE.clear()
    EVIDENCE["steps"] = []

    # F1: chat 1 on the photos-only post.
    staged = _first_edit(client, seeded, model)
    assert len(model) == 1

    # F1: chat 2 with the staged, unsaved draft reaches the model and edits.
    key, receipt = _lake_edit(client, seeded, staged, model)
    assert receipt["status"] == "completed", receipt
    assert receipt["result"]["outcome"] == "edited", receipt["result"]
    assert len(model) == 2

    # F2: the stored copy holds the server-built text settings in another key order.
    prepared = _row(key).prepared_input
    variant = prepared["snapshot"]["agent_input"]["variant_snapshot"]
    stored_targets = variant["text_appearance"]["targets"]
    built_targets = kria_editor_ops._text_appearance_inventory(
        variant["text_bars"], cues_present=False
    )["targets"]
    assert stored_targets == built_targets
    assert [list(t) for t in stored_targets] != [list(t) for t in built_targets]
    EVIDENCE["target_key_order"] = {
        "built": list(built_targets[0]),
        "stored": list(stored_targets[0]),
        "built_values": list(built_targets[0]["values"]),
        "stored_values": list(stored_targets[0]["values"]),
    }

    # F3: the pin survives the round trip.
    assert prepared["manifest"] == executor_manifest("chat_edit", prepared["snapshot"])

    # F4: the model got exactly the prompt the pin names.
    from app.services.slide_post_agents import PhotoCopilot

    prompt = PhotoCopilot(None).render_prompt(model[-1])
    assert hashlib.sha256(prompt.encode()).hexdigest() == prepared["manifest"]["prompt_digest"]

    # F5: only the lake moved.
    edited = receipt["result"]["draft"]
    _assert_only_lake_changed(staged, edited)
    EVIDENCE["chat_2_slides"] = {
        "before": [s["edits"]["texts"] for s in staged["slides"]],
        "after": [s["edits"]["texts"] for s in edited["slides"]],
    }

    # F6: Save, reopen, and a third chat on the stored draft.
    saved = client.put(
        f"/plan-items/{seeded.item_id}/slide-post",
        json=_save_body(SlidePostDraft.model_validate(edited), expected_version=1),
    )
    assert saved.status_code == 200, saved.text
    reopened = client.get(f"/plan-items/{seeded.item_id}/slide-post")
    assert reopened.status_code == 200, reopened.text
    reopened_draft = reopened.json()["draft"]
    assert reopened_draft["version"] == 2
    _assert_only_lake_changed(staged, reopened_draft)
    assert _stored(seeded).slides == SlidePostDraft.model_validate(edited).slides

    _ParsedOps.ops = [{"op": "set_post_caption", "caption": "An evening in Battersea"}]
    key, receipt = _chat(client, seeded, "Write a caption", expected_version=2)
    _record("chat 3 (after save + reopen): write a caption", key, receipt, model)
    assert receipt["status"] == "completed", receipt
    assert receipt["result"]["outcome"] == "edited", receipt["result"]
    assert receipt["result"]["draft"]["slides"] == reopened_draft["slides"]
    assert len(model) == 3
    _write_evidence()


def test_client_key_order_is_not_request_identity(
    client: TestClient, photos_only: SimpleNamespace, model: list[EditCopilotInput]
) -> None:
    # F7
    staged = _first_edit(client, photos_only, model)
    _key, receipt = _lake_edit(client, photos_only, _reversed_keys(staged), model)
    assert receipt["status"] == "completed", receipt
    _assert_only_lake_changed(staged, receipt["result"]["draft"])
    assert len(model) == 2


def test_post_with_titles_first_chat_edit_reaches_the_model(
    client: TestClient, seeded: SimpleNamespace, model: list[EditCopilotInput]
) -> None:
    # F9: the seeded post already has a title on every slide.
    _ParsedOps.ops = [{"op": "set_post_caption", "caption": "Battersea walk"}]
    _key, receipt = _chat(client, seeded, "Caption it Battersea walk", expected_version=1)
    assert receipt["status"] == "completed", receipt
    assert len(model) == 1


@pytest.mark.parametrize("change", ["pinned_input", "pinned_digest"])
def test_changed_pinned_request_is_still_rejected(
    client: TestClient,
    photos_only: SimpleNamespace,
    model: list[EditCopilotInput],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    # F8: canonical key order must not hide a real change.
    staged = _first_edit(client, photos_only, model)
    original = SQLAIRequestStore.reserve

    async def reserve_then_change(self, **kwargs):  # noqa: ANN001, ANN003, ANN202
        row = await original(self, **kwargs)
        with sync_session() as db:
            stored = db.get(SlidePostAIRequest, row.id)
            prepared = copy.deepcopy(stored.prepared_input)
            if change == "pinned_input":
                bars = prepared["snapshot"]["agent_input"]["variant_snapshot"]["text_bars"]
                bars[0]["text"] = "Not what the creator sent"
            else:
                prepared["manifest"]["prompt_digest"] = "0" * 64
            stored.prepared_input = prepared
            db.commit()
        return row

    monkeypatch.setattr(SQLAIRequestStore, "reserve", reserve_then_change)
    _key, receipt = _lake_edit(client, photos_only, staged, model)
    assert receipt["status"] == "rejected", receipt
    assert receipt["result"] == {"message": REJECTED}
    assert len(model) == 1


# ------------------------------------------------------------------ evidence


def _write_evidence() -> None:
    out = os.environ.get("BATTERSEA_EVIDENCE_DIR")
    if not out:
        return
    path = Path(out)
    path.mkdir(parents=True, exist_ok=True)
    (path / "report.json").write_text(json.dumps(EVIDENCE, indent=2, ensure_ascii=False))
