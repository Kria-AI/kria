"""KRI-1714: pictures inside scenes, through the real routes on real Postgres.

The scene set chain of KRI-1723 (``tests/kria/scene_set_chain.py``): real routes, the real
designer with its provider replayed, the real scene operation, render task and draft. Pictures go
through the real generated-image path and the real cost ledger; only the image provider is a
stand-in (a deterministic 1024x1536 PNG, ``app.cli.verify_scenes.stub_picture``). No paid call.

The failure list (P1 to P11) is the docstring of ``app/services/scene_pictures.py``.
"""

from __future__ import annotations

import base64
import uuid
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.cli.verify_scenes import picture_answer, stub_picture
from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import AiCostReservation, GeneratedMediaOperation, PlanItemAsset
from app.services import scene_pictures
from app.services.client_protocol import clear_request_context
from app.services.generated_media_transport import OpenAIGeneratedTransport
from app.services.generated_scenes import SceneRefused, SceneRequest, request_scene
from app.services.scene_set_backend import SceneSetBackend
from app.services.scene_set_open import open_server_set
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()

IDEA = 0  # "Three in a row", over "We won 3 games in a row this month."
IDEA_PROMPT = "A counter that climbs to 3 wins"
PITCH, BALL = (p["prompt"] for p in picture_answer()["pictures"])


class _Refused(Exception):
    """The provider's safety refusal as the SDK raises it: a 400 the transport reads."""

    status_code = 400
    code = "moderation_blocked"
    type = "image_generation_user_error"


class _Response:
    def __init__(self, png: bytes) -> None:
        self._png = png

    def model_dump(self) -> dict[str, Any]:
        return {
            "data": [{"b64_json": base64.b64encode(self._png).decode()}],
            "usage": {
                "input_tokens": 40,
                "output_tokens": 1056,
                "total_tokens": 1096,
                "input_tokens_details": {"text_tokens": 40, "image_tokens": 0},
            },
        }


class Images:
    """The image provider, replayed: one deterministic picture per call, every call kept.
    ``refuse`` and ``lose`` name picture prompts it refuses or whose outcome is lost."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.refuse: set[str] = set()
        self.lose: set[str] = set()
        self.images = self

    def with_options(self, **_: Any) -> Images:
        return self

    def generate(self, **payload: Any) -> _Response:
        self.calls.append(payload)
        shown = payload["prompt"].rsplit("It shows: ", 1)[-1]
        if shown in self.refuse:
            raise _Refused()
        if shown in self.lose:
            raise TimeoutError("the provider may have made it")
        transparent = payload.get("background") == "transparent"
        return _Response(stub_picture("cutout" if transparent else "background", len(self.calls)))

    def shown(self) -> list[str]:
        return sorted(call["prompt"].rsplit("It shows: ", 1)[-1] for call in self.calls)


def _open_image_gates(monkeypatch, *, image_budget: float = 1000) -> None:  # noqa: ANN001
    for key, value in {
        "generated_scene_pictures_enabled": True,
        "ai_cost_control_enabled": True,
        "generated_images_enabled": True,
        "generated_media_live_approved": True,
        "generated_media_billing_organization": "org-offline",
        "generated_media_max_request_usd": 2.0,
        "openai_api_key": "sk-offline",
        "ai_anthropic_monthly_budget_usd": 1000,  # Replayed scene design precedes the image call.
        "ai_openai_monthly_budget_usd": 1000,
        "ai_openai_image_budget_usd": image_budget,
        # The ledger as production runs it: a creator's paid call carries no test attribution.
        "ai_usage_environment": "production",
        "ai_production_monthly_budget_usd": 1000,
    }.items():
        monkeypatch.setattr(settings, key, value)


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    _open_image_gates(monkeypatch)
    built.replay.designs[IDEA_PROMPT] = picture_answer()
    built.images = Images()
    scene_backend.register_backend(
        SceneSetBackend(client=built.replay, images=OpenAIGeneratedTransport(client=built.images))
    )
    yield built
    scene_backend.register_backend(None)
    clear_request_context()
    # These run the ledger in its production mode: drop their rows so no other test's budget
    # sums see this creator's liabilities (P5 leaves an unknown $2 one).
    with sync_session() as db:
        db.execute(delete(AiCostReservation).where(AiCostReservation.creator_id == built.user_id))
        db.commit()


async def _picked(world, *, pictures: bool = True, idea: int = IDEA):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    opened = await chain.open_set(world, set_id)
    body = scene_set.ScenePickBody(
        picks=[scene_set.ScenePick(scene_id=uuid.UUID(opened.scenes[idea].id))], pictures=pictures
    )
    view = await chain.call(world, chain.routes.pick_scenes, set_id, body)
    (row,) = (s for s in view.scenes if s.state == "making")
    return set_id, opened, view, row


def _row(view, scene_id):  # noqa: ANN001, ANN202
    return next(s for s in view.scenes if s.id == str(scene_id))


def _by_capability(world, capability: str) -> list[GeneratedMediaOperation]:  # noqa: ANN001
    return [op for op in chain.operations(world) if op.capability == capability]


def _reservations(world) -> list[AiCostReservation]:  # noqa: ANN001
    with sync_session() as db:
        rows = db.scalars(
            select(AiCostReservation).where(
                AiCostReservation.creator_id == world.user_id,
                AiCostReservation.feature == scene_pictures.PICTURE_FEATURE,
            )
        ).all()
        for row in rows:
            db.expunge(row)
        return list(rows)


class Renders:
    """The render task's renderer (the FFmpeg ink stand-in) keeping what it was handed."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._encode = ink_renderer()

    def __call__(self, doc, out_path, *, assets=None, render_scale=1.0):  # noqa: ANN001, ANN204
        self.calls.append(
            {
                "asset_ids": sorted(assets or {}),
                "bytes": {k: open(v, "rb").read() for k, v in (assets or {}).items()},  # noqa: SIM115
                "render_scale": render_scale,
            }
        )
        self._encode(doc, out_path)


async def _made(world, set_id, row_id, render=None):  # noqa: ANN001, ANN202
    await chain.make(world, set_id, row_id)
    chain.render_pending(world, render=render)
    return _row(await chain.make(world, set_id, row_id), row_id)


# ── P1, P3 ──────────────────────────────────────────────────────────────────────────


async def test_p3_two_pictures_are_made_after_the_pick_and_drawn_by_their_visuals_ids(world):
    set_id, opened, picked, row = await _picked(world)
    # P1: the card says what pictures may cost before she picks, and nothing was made.
    assert (opened.max_pictures, opened.picture_price_usd) == (2, scene_pictures.PICTURE_PRICE_USD)
    assert opened.pictures_agreed is False and picked.pictures_agreed is True
    assert world.images.calls == []

    renders = Renders()
    done = await _made(world, set_id, row.id, render=renders)

    assert (done.state, done.pictures_made, done.pictures_note) == ("ready", 2, None)
    (payload,) = world.replay.designer_payloads
    assert payload["pictures"]["max"] == 2, "the designer was offered what she agreed to"
    assert world.images.shown() == sorted([PITCH, BALL])
    cutout = next(c for c in world.images.calls if c["prompt"].endswith(BALL))
    background = next(c for c in world.images.calls if c["prompt"].endswith(PITCH))
    assert cutout.get("background") == "transparent" and "background" not in background
    assert all("Show no people" in call["prompt"] for call in world.images.calls)

    images = _by_capability(world, "image")
    (scene,) = _by_capability(world, "scene")
    assert [op.state for op in images] == ["ready", "ready"]
    by_prompt = {
        op.request_metadata["image_prompt"].rsplit("It shows: ", 1)[-1]: op for op in images
    }
    doc = scene.scene_doc
    assert doc["background"]["asset_id"] == str(by_prompt[PITCH].asset_id)
    ball = next(node for node in doc["nodes"] if node["id"] == "ball")
    assert ball["asset_id"] == str(by_prompt[BALL].asset_id)
    assert scene.request_metadata["pictures"] == {"asked": 2, "made": 2, "note": None}

    (render,) = renders.calls
    assert render["asset_ids"] == sorted(str(op.asset_id) for op in images)
    assert render["render_scale"] == scene_pictures.PICTURE_RENDER_SCALE
    assert all(len(data) > 10_000 for data in render["bytes"].values()), "the stored pictures"

    reservations = _reservations(world)
    assert sorted(r.status for r in reservations) == ["settled", "settled"]
    assert {str(r.job_id) for r in reservations} == {str(world.job_id)}
    with sync_session() as db:
        kinds = sorted(
            row.kind
            for row in db.scalars(
                select(PlanItemAsset).where(PlanItemAsset.plan_item_id == world.item_id)
            )
        )
    assert kinds == ["image", "image", "video"], "her two pictures and the scene, in Visuals"


# ── P2, P11 ─────────────────────────────────────────────────────────────────────────


async def test_p2_a_pick_that_did_not_agree_makes_no_picture(world):
    set_id, _opened, picked, row = await _picked(world, pictures=False)
    assert picked.pictures_agreed is False
    done = await _made(world, set_id, row.id)

    assert done.state == "ready" and done.pictures_made == 0 and done.pictures_note is None
    assert all("pictures" not in payload for payload in world.replay.designer_payloads)
    assert world.images.calls == [] and _reservations(world) == []
    (scene,) = _by_capability(world, "scene")
    assert scene.scene_doc["background"]["type"] != "picture", "the scene is made without them"


async def test_p11_pictures_turned_off_after_the_pick_say_so(world, monkeypatch):
    set_id, _opened, _picked_view, row = await _picked(world)
    monkeypatch.setattr(settings, "generated_scene_pictures_enabled", False)
    done = await _made(world, set_id, row.id)

    assert (done.state, done.pictures_made, done.pictures_note) == ("ready", 0, "pictures_off")
    assert all("pictures" not in payload for payload in world.replay.designer_payloads)
    assert world.images.calls == []


async def test_p11_a_set_opened_with_pictures_off_offers_none_and_a_yes_agrees_to_none(
    world, monkeypatch
):
    monkeypatch.setattr(settings, "generated_images_enabled", False)
    set_id, opened, picked, row = await _picked(world)
    assert opened.max_pictures == 0 and picked.pictures_agreed is False
    monkeypatch.setattr(settings, "generated_images_enabled", True)
    done = await _made(world, set_id, row.id)
    assert done.state == "ready" and done.pictures_note is None and world.images.calls == []


# ── P4, P5, P7 ──────────────────────────────────────────────────────────────────────


async def test_p4_a_refused_picture_leaves_the_scene_which_says_why(world):
    world.images.refuse = {BALL}
    set_id, _opened, _view, row = await _picked(world)
    done = await _made(world, set_id, row.id)

    assert (done.state, done.pictures_made, done.pictures_note) == ("ready", 1, "picture_refused")
    (scene,) = _by_capability(world, "scene")
    assert scene.scene_doc["background"]["type"] == "picture"
    assert "ball" not in [node["id"] for node in scene.scene_doc["nodes"]]
    refused = next(op for op in _by_capability(world, "image") if op.state == "failed")
    assert refused.failure_code == "provider_rejected"
    assert sorted(r.status for r in _reservations(world)) == ["released", "settled"]


async def test_p5_p7_a_lost_picture_is_never_made_again_and_a_retry_reuses_the_made_one(world):
    world.images.lose = {BALL}
    set_id, _opened, _view, row = await _picked(world)
    await chain.make(world, set_id, row.id)

    def broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
        raise RuntimeError("renderer crashed")

    chain.render_pending(world, render=broken)
    failed = _row(await chain.make(world, set_id, row.id), row.id)
    assert failed.state == "failed" and failed.retryable
    assert failed.pictures_note == "picture_failed"
    assert {op.state for op in _by_capability(world, "image")} == {"ready", "unknown"}
    calls = len(world.images.calls)

    done = await _made(world, set_id, row.id)  # the retry: a new attempt designs again
    assert (done.state, done.pictures_made, done.pictures_note) == ("ready", 1, "picture_failed")
    assert len(world.replay.designer_payloads) == 2
    assert len(world.images.calls) == calls, "no picture is paid for twice"
    assert len(_by_capability(world, "image")) == 2


# ── P6 ──────────────────────────────────────────────────────────────────────────────


def _spent() -> float:
    """The image capability's spend this month, as the ledger reads it."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from app.database import sync_engine  # noqa: PLC0415
    from app.services.ai_cost_control import _credit_spend, _month_start  # noqa: PLC0415

    with sync_engine.begin() as conn:
        return float(
            _credit_spend(
                conn,
                provider="openai",
                capability="image",
                period_start=_month_start(datetime.now(UTC)),
            )
        )


async def test_p6_the_budget_stops_one_picture_and_a_later_make_finds_the_first(world, monkeypatch):
    # Room for one $2 reservation and not for a second, even after the first settles at cents.
    _open_image_gates(monkeypatch, image_budget=_spent() + 2.01)
    set_id, _opened, _view, row = await _picked(world)
    done = await _made(world, set_id, row.id)

    assert (done.state, done.pictures_made, done.pictures_note) == ("ready", 1, "picture_budget")
    images = _by_capability(world, "image")
    assert sorted((op.state, op.failure_code) for op in images) == [
        ("failed", "budget_unavailable"),
        ("ready", None),
    ]
    assert len(world.images.calls) == 1

    _open_image_gates(monkeypatch)
    (scene,) = _by_capability(world, "scene")
    design = _design_of(picture_answer())
    again = scene_pictures.make(
        owner_id=world.user_id,
        item_id=world.item_id,
        job_id=world.job_id,
        doc=design,
        asks=_asks(),
        transport=OpenAIGeneratedTransport(client=world.images),
    )
    assert sorted(p.outcome for p in again) == ["made", "reused"]
    assert len(world.images.calls) == 2, "only the stopped picture is made, once"


def _design_of(answer: dict[str, Any]):  # noqa: ANN202
    from app.pipeline.scene_doc import SceneDoc  # noqa: PLC0415

    return SceneDoc.model_validate({**answer["scene"], "duration_frames": 90})


def _asks():  # noqa: ANN202
    from app.pipeline.scene_design_rules import PictureAsk  # noqa: PLC0415

    return [PictureAsk.model_validate(p) for p in picture_answer()["pictures"]]


# ── P8 ──────────────────────────────────────────────────────────────────────────────


def _scene_body(asset_ids: list[str]) -> SceneRequest:
    answer = picture_answer()
    scene = {**answer["scene"], "duration_frames": 90}
    scene["background"] = {**scene["background"], "asset_id": asset_ids[0]}
    nodes = []
    for index, asset_id in enumerate(asset_ids[1:]):
        nodes.append({**scene["nodes"][0], "id": f"pic-{index}", "asset_id": asset_id})
    scene["nodes"] = nodes + scene["nodes"][1:]
    return SceneRequest(client_event_id=uuid.uuid4(), prompt="A scene", scene=scene)


async def test_p8_a_document_draws_only_her_own_ready_pictures(world):
    set_id, _opened, _view, row = await _picked(world)
    await _made(world, set_id, row.id)
    mine = [str(op.asset_id) for op in _by_capability(world, "image")]
    with sync_session() as db:
        for asset_ids, code in (
            ([str(uuid.uuid4())], "scene_picture_missing"),
            (["pitch"], "scene_picture_missing"),
            ([*mine, mine[0]], None),
            ([*mine, str(uuid.uuid4())], "too_many_pictures"),
        ):
            if code is None:
                operation = request_scene(
                    db, owner_id=world.user_id, item_id=world.item_id, body=_scene_body(asset_ids)
                )
                assert operation.state == "pending"
                continue
            with pytest.raises(SceneRefused) as refused:
                request_scene(
                    db, owner_id=world.user_id, item_id=world.item_id, body=_scene_body(asset_ids)
                )
            db.rollback()
            assert refused.value.code == code


async def test_p8_a_picture_taken_out_of_visuals_before_the_render_fails_it(world):
    set_id, _opened, _view, row = await _picked(world)
    await chain.make(world, set_id, row.id)
    with sync_session() as db:
        (ball,) = (
            db.get(PlanItemAsset, op.asset_id)
            for op in _by_capability(world, "image")
            if op.request_metadata["image_prompt"].endswith(BALL)
        )
        db.delete(ball)
        db.commit()
    renders = Renders()
    assert chain.render_pending(world, render=renders) == ["failed"]
    assert renders.calls == []
    failed = _row(await chain.make(world, set_id, row.id), row.id)
    assert (failed.state, failed.error_code) == ("failed", "scene_picture_missing")


# ── P9, P10 ─────────────────────────────────────────────────────────────────────────


async def test_p9_one_picture_asked_by_two_ids_is_made_once(world):
    answer = picture_answer()
    answer["scene"]["nodes"].append({**answer["scene"]["nodes"][0], "id": "ball-2", "x": 300})
    answer["scene"]["nodes"][-1]["asset_id"] = "ball-2"
    answer["pictures"] = [
        {**answer["pictures"][1], "id": "ball"},
        {**answer["pictures"][1], "id": "ball-2"},
    ]
    answer["scene"]["background"] = {"type": "solid", "color": "#141210"}
    world.replay.designs[IDEA_PROMPT] = answer
    set_id, _opened, _view, row = await _picked(world)
    done = await _made(world, set_id, row.id)

    assert done.state == "ready" and done.pictures_made == 1
    assert world.images.shown() == [BALL] and len(_by_capability(world, "image")) == 1
    (scene,) = _by_capability(world, "scene")
    drawn = {node["asset_id"] for node in scene.scene_doc["nodes"] if node["type"] == "picture"}
    assert len(drawn) == 1


async def test_p10_undo_waits_for_the_scene_and_her_pictures_stay(world):
    set_id, _opened, _view, row = await _picked(world)
    await chain.make(world, set_id, row.id)
    with pytest.raises(HTTPException) as early:
        await chain.undo(world, set_id, row.id)
    assert early.value.status_code == 409
    chain.render_pending(world)
    assert _row(await chain.make(world, set_id, row.id), row.id).state == "ready"
    undone = _row(await chain.undo(world, set_id, row.id), row.id)
    assert undone.state == "undone"
    with sync_session() as db:
        for op in _by_capability(world, "image"):
            assert db.get(PlanItemAsset, op.asset_id).status == "ready"
