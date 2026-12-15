"""Generated pictures inside scenes: a background, or cut-out illustrations (KRI-1714).

The designer asks for at most ``MAX_SCENE_PICTURES`` pictures by prompt (``SceneDesign.pictures``,
each cited to her words). Only after she picked the scene, and only when she agreed to pictures on
the scene card, each one is made through the generated-image path (``execute_generated_media``:
the ledger reservation, the provider's own safety refusal, immutable storage, a Visuals row) and
the scene document draws it by that row's id. A picture that cannot be made leaves the scene:
the scene is drawn without it (``scene_designer.drop_pictures``) and the set's row says why.

Spend. The ``image`` capability and its budget (``AI_OPENAI_IMAGE_BUDGET_USD``), under the ledger
feature ``generated_scene_picture``. A picture's operation is keyed on the item, its role and its
prompt, never on the scene attempt, so a retry, Try again or Edit prompt that asks for the same
picture finds the one already made and pays nothing. Per creator, pictures are bounded by
``GENERATED_SCENES_DAILY_LIMIT`` scenes a day, two each.

Facts on screen. A picture shows only what her words describe: the designer cites the quote it
depicts (checked like a fact's, ``scene_design_rules.picture_issues``), and the image prompt the
server sends forbids people, faces, logos and lettering. Not caught: a prompt that adds a detail
her quote does not say (a real quote, a wrong picture), and a provider that draws what the
prompt forbids; the provider's own safety refusal is the guard after the prompt.

Failure list, written before the code. P-rows are tests in
``tests/routes/test_scene_set_backend.py``; R-rows in the designer's replay evals; V-rows in
``make verify-scenes``.

  P1  nothing is generated before the pick: opening a set makes no picture; the set says how many
      pictures each scene may make and what one costs.
  P2  a pick that does not agree to pictures (an older build shows no notice) gets none: the
      designer is offered none and no image is made.
  P3  the chain: two pictures asked (a background and a cut-out), both made through the real image
      path and ledger with the provider replayed, drawn by their Visuals ids, rendered with both
      files; the row is ready with two pictures made.
  P4  the provider refuses a picture (its safety check): the scene is made without it, the row says
      ``picture_refused``, the reservation is released.
  P5  the provider fails mid-scene (one made, one outcome unknown): the scene keeps the one that was
      made and says ``picture_failed``; an unknown outcome may have been paid and is never made
      again.
  P6  the budget stops the second picture: the scene keeps the first and says ``picture_budget``;
      a later retry makes the second, because a refused reservation released nothing paid.
  P7  a retry after partial pictures (a failed render, Try again, Edit prompt with the same picture
      prompts) reuses every picture already made: no second provider call.
  P8  a document that draws an asset that is not a ready image of this item is refused before it
      is stored (``scene_picture_missing``), more than two different pictures too
      (``too_many_pictures``); a picture taken out of Visuals before the render fails the render
      (``scene_picture_missing``), never draws an empty box.
  P9  the same picture asked twice (two ids, one prompt; a racing duplicate request) is one
      operation and one paid call.
  P10 the creator undoes before the pictures finish: Undo waits for a made scene (409 while making);
      a made picture stays hers in Visuals after the scene is undone.
  P11 pictures turned off between the pick and the make (the switch, or an image gate): the scene is
      designed without pictures and says ``pictures_off``.
  R1  more pictures than offered, a picture drawn but not asked for, a quote that is not hers, text
      straight on a picture background: refused turns, repaired once (designer docstring).
  R2  a picture asked for and never drawn is dropped and never paid for.
  R3  a Turkish quote is found with Turkish i folded; the picture prompt is sent as written.
  V1  a picture-backed scene (a photo background and a cut-out of another aspect) renders on the
      worker's size at ``PICTURE_RENDER_SCALE``; the same scene with its pictures gone still
      renders.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import structlog
from sqlalchemy import select

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation, PlanItemAsset
from app.pipeline.scene_design_rules import MAX_SCENE_PICTURES, PictureAsk
from app.pipeline.scene_doc import PictureBackground, SceneDoc
from app.services.suggestions.kinds.generated_overlay import QUOTED_COST_USD

log = structlog.get_logger()

PICTURE_FEATURE = "generated_scene_picture"
# What the scene card tells her one picture costs: the same model, size and quality as the
# generated overlay card's image, so the same ceiling.
PICTURE_PRICE_USD = QUOTED_COST_USD
PICTURE_NAMESPACE = uuid.UUID("9d3f6a1e-5b27-4c80-a4e9-71c2d8f0b356")
MAX_PICTURE_TRIES = 3
# Scenes with pictures draw at 720p and FFmpeg scales to 1080x1920: the picture decode and zoom
# is the slowest draw path on the 4 CPU worker (docs/pipelines/scene-pictures.md, timing).
PICTURE_RENDER_SCALE = 0.6667
# Failures that released their reservation before the provider was paid: a later make may ask
# for the same picture again under the next key.
_RELEASED = frozenset({"budget_unavailable", "provider_rate_limited"})

Role = Literal["background", "cutout"]
Outcome = Literal["made", "reused", "refused", "budget", "failed", "off"]
_NOTES: dict[str, str] = {
    "refused": "picture_refused",
    "budget": "picture_budget",
    "failed": "picture_failed",
    "off": "pictures_off",
}
_ROLE_LEAD: dict[str, str] = {
    "background": "A full-bleed portrait photograph for the background of a short video.",
    "cutout": "One subject on a transparent background, as a cut-out illustration for a video.",
}
_IMAGE_RULES = "Show no people or faces, no logos or brand marks, and no words, letters or numbers."


def available(user_id: object) -> bool:
    """Can a scene make pictures for this account now: the switch, every image gate, the scenes."""
    from app.services.generated_media import generated_media_enabled  # noqa: PLC0415
    from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415

    return bool(
        settings.generated_scene_pictures_enabled
        and generated_media_enabled("image")
        and generated_scenes_available(user_id)
    )


def offer(user_id: object) -> int:
    """How many pictures each scene of a new set may make: what the card tells her."""
    return MAX_SCENE_PICTURES if available(user_id) else 0


def allowed(user_id: object, agreed: int) -> tuple[int, str | None]:
    """How many pictures this make may ask for, and the note when she agreed to pictures that are
    off now."""
    if agreed <= 0:
        return 0, None
    if not available(user_id):
        return 0, _NOTES["off"]
    return min(agreed, MAX_SCENE_PICTURES), None


@dataclass(frozen=True)
class Picture:
    """One asked picture's outcome. ``id`` is the id the designed scene draws it by."""

    id: str
    outcome: Outcome
    asset_id: uuid.UUID | None = None
    operation_id: uuid.UUID | None = None


def role_of(doc: SceneDoc, picture_id: str) -> Role:
    background = isinstance(doc.background, PictureBackground)
    return "background" if background and doc.background.asset_id == picture_id else "cutout"


def image_prompt(role: Role, prompt: str) -> str:
    return f"{_ROLE_LEAD[role]} {_IMAGE_RULES}\nIt shows: {' '.join(prompt.split())}"


def event_id(item_id: uuid.UUID, role: Role, prompt: str, attempt: int) -> uuid.UUID:
    digest = hashlib.sha256(image_prompt(role, prompt).encode()).hexdigest()[:32]
    return uuid.uuid5(PICTURE_NAMESPACE, f"{item_id}:{digest}:{attempt}")


def _operation(db, owner_id, item_id, event: uuid.UUID) -> GeneratedMediaOperation | None:  # noqa: ANN001
    return db.scalar(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.client_event_id == str(event),
        )
    )


def _ready_asset(db, owner_id, item_id, operation: GeneratedMediaOperation) -> uuid.UUID | None:  # noqa: ANN001
    asset = db.get(PlanItemAsset, operation.asset_id) if operation.asset_id else None
    if (
        asset is None
        or asset.user_id != owner_id
        or asset.plan_item_id != item_id
        or asset.kind != "image"
        or asset.status != "ready"
    ):
        return None
    return asset.id


def _outcome(operation: GeneratedMediaOperation) -> Outcome:
    if operation.failure_code == "provider_rejected":
        return "refused"
    if operation.failure_code == "budget_unavailable":
        return "budget"
    return "failed"


class _Maker:
    def __init__(self, owner_id, item_id, job_id, transport) -> None:  # noqa: ANN001
        self.owner_id, self.item_id, self.job_id = owner_id, item_id, job_id
        self.transport = transport

    def picture(
        self, role: Role, prompt: str
    ) -> tuple[Outcome, uuid.UUID | None, uuid.UUID | None]:
        """Reuse the picture made for this role and prompt, else make it once. Never raises."""
        try:
            return self._find_or_make(role, prompt)
        except Exception as exc:  # noqa: BLE001 - a lost picture is the scene's note, not its end
            log.warning("scene_picture_lost", item_id=str(self.item_id), error=type(exc).__name__)
            return "failed", None, None

    def _find_or_make(
        self, role: Role, prompt: str
    ) -> tuple[Outcome, uuid.UUID | None, uuid.UUID | None]:
        from app.services.generated_media import retry_generated_storage  # noqa: PLC0415

        for attempt in range(MAX_PICTURE_TRIES):
            event = event_id(self.item_id, role, prompt, attempt)
            with sync_session() as db:
                operation = _operation(db, self.owner_id, self.item_id, event)
                if operation is None:
                    break
                if operation.state == "provider_complete":
                    operation = retry_generated_storage(
                        db, operation.id, owner_id=self.owner_id, item_id=self.item_id
                    )
                if operation.state == "ready":
                    asset_id = _ready_asset(db, self.owner_id, self.item_id, operation)
                    if asset_id is not None:
                        return "reused", asset_id, operation.id
                    continue  # taken out of Visuals since: make it again
                if operation.state == "failed" and operation.failure_code in _RELEASED:
                    continue
                return _outcome(operation), None, operation.id
        else:
            return "failed", None, None
        return self._make(event, role, prompt)

    def _make(
        self, event: uuid.UUID, role: Role, prompt: str
    ) -> tuple[Outcome, uuid.UUID | None, uuid.UUID | None]:
        from app.agents._runtime import RunContext  # noqa: PLC0415
        from app.services.generated_media import (  # noqa: PLC0415
            GeneratedMediaRequest,
            execute_generated_media,
            generated_media_enabled,
        )

        body = GeneratedMediaRequest(
            client_event_id=event,
            capability="image",
            prompt=image_prompt(role, prompt),
            editable_title=" ".join(prompt.split())[:60],
            transparent_background=role == "cutout",
        )
        ctx = RunContext(
            creator_id=str(self.owner_id),
            plan_item_id=str(self.item_id),
            job_id=str(self.job_id) if self.job_id is not None else None,
            request_id=f"scene-picture:{event}",
        )
        try:
            with sync_session() as db:
                execute_generated_media(
                    db,
                    owner_id=self.owner_id,
                    item_id=self.item_id,
                    body=body,
                    ctx=ctx,
                    transport=self.transport,
                    feature=PICTURE_FEATURE,
                )
        except Exception as exc:  # noqa: BLE001 - every failure is the scene's note, never its end
            log.warning("scene_picture_failed", item_id=str(self.item_id), error=type(exc).__name__)
        with sync_session() as db:
            operation = _operation(db, self.owner_id, self.item_id, event)
            if operation is None:
                return ("failed" if generated_media_enabled("image") else "off"), None, None
            if operation.state == "ready":
                asset_id = _ready_asset(db, self.owner_id, self.item_id, operation)
                if asset_id is not None:
                    return "made", asset_id, operation.id
            return _outcome(operation), None, operation.id


def make(
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    job_id: uuid.UUID | None,
    doc: SceneDoc,
    asks: Sequence[PictureAsk],
    transport: Any = None,
) -> list[Picture]:
    """Make (or find) every asked picture, at the same time. One operation per role and prompt,
    so two ids asking for one picture share it."""
    maker = _Maker(owner_id, item_id, job_id, transport)
    keys = {ask.id: (role_of(doc, ask.id), " ".join(ask.prompt.split())) for ask in asks}
    unique = list(dict.fromkeys(keys.values()))
    with ThreadPoolExecutor(max_workers=max(1, len(unique))) as pool:
        results = dict(zip(unique, pool.map(lambda key: maker.picture(*key), unique), strict=True))
    return [Picture(ask.id, *results[keys[ask.id]]) for ask in asks]


def _with_assets(nodes: list[dict[str, Any]], ids: dict[str, str]) -> list[dict[str, Any]]:
    out = []
    for node in nodes:
        if node.get("type") == "picture":
            node = {**node, "asset_id": ids[node["asset_id"]]}
        elif node.get("type") == "group":
            node = {**node, "children": _with_assets(node["children"], ids)}
        out.append(node)
    return out


def _drawn_by(raw: dict[str, Any], ids: dict[str, str]) -> dict[str, Any]:
    """``raw`` with every picture it draws named by its Visuals id instead of the designer's."""
    if raw["background"]["type"] == "picture":
        raw["background"] = {**raw["background"], "asset_id": ids[raw["background"]["asset_id"]]}
    raw["nodes"] = _with_assets(raw["nodes"], ids)
    return raw


@dataclass(frozen=True)
class Placed:
    """The scene to record: ``doc`` draws Visuals ids (None: nothing could be drawn), ``summary``
    is the operation's ``request_metadata["pictures"]`` (None when no picture was in play)."""

    doc: dict[str, Any] | None
    summary: dict[str, Any] | None


def realize(
    design: Any,
    design_input: Any,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    job_id: uuid.UUID | None,
    note: str | None,
    transport: Any = None,
    photo: tuple[str, uuid.UUID] | None = None,
) -> Placed:
    """``design`` (a ``SceneDesign`` with a doc) with its pictures made and drawn by their Visuals
    ids, or drawn without the ones that could not be made. ``note`` says why she got none when
    pictures she agreed to are off now."""
    from app.agents.scene_designer import drop_pictures  # noqa: PLC0415

    # A real photo (``scene_photos``) is already a Visuals asset: the scene draws it by the offered
    # id and the document is recorded with the asset's id, no ask and no spend.
    stored = {photo[0]: str(photo[1])} if photo is not None else {}
    if not design.pictures:
        summary = {"asked": 0, "made": 0, "note": note} if note else None
        raw = design.doc.model_dump(mode="json")
        if stored:
            raw = _drawn_by(raw, stored)
        return Placed(raw, summary)
    made = make(
        owner_id=owner_id,
        item_id=item_id,
        job_id=job_id,
        doc=design.doc,
        asks=design.pictures,
        transport=transport,
    )
    ids = {**stored, **{p.id: str(p.asset_id) for p in made if p.asset_id is not None}}
    missing = {p.id for p in made if p.asset_id is None}
    failed = next((p for p in made if p.asset_id is None), None)
    log.info(
        "scene_pictures_made",
        item_id=str(item_id),
        outcomes=[p.outcome for p in made],
    )
    if missing and design_input.edit is not None:
        return Placed(None, None)
    doc = drop_pictures(design.doc, missing, design_input) if missing else design.doc
    if doc is None:
        return Placed(None, None)
    raw = _drawn_by(doc.model_dump(mode="json"), ids)
    return Placed(
        raw,
        {
            "asked": len(made),
            "made": len(SceneDoc.model_validate(raw).asset_ids()),
            "note": _NOTES[failed.outcome] if failed is not None else None,
        },
    )


def row_view(operation: GeneratedMediaOperation) -> dict[str, Any]:
    """What the set's row shows of an operation's pictures."""
    summary = (operation.request_metadata or {}).get("pictures") or {}
    return {"pictures_made": int(summary.get("made") or 0), "pictures_note": summary.get("note")}


def _owned_images(db, owner_id, item_id, asset_ids: set[str]) -> list[PlanItemAsset] | None:  # noqa: ANN001
    try:
        wanted = {uuid.UUID(value) for value in asset_ids}
    except ValueError:
        return None
    rows = db.scalars(
        select(PlanItemAsset).where(
            PlanItemAsset.id.in_(wanted),
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.kind == "image",
            PlanItemAsset.status == "ready",
        )
    ).all()
    return list(rows) if len(rows) == len(wanted) else None


def refusal(db, owner_id, item_id, asset_ids: set[str]) -> str | None:  # noqa: ANN001
    """Why ``request_scene`` must not record a document drawing these assets, if it must not."""
    if len(asset_ids) > MAX_SCENE_PICTURES:
        return "too_many_pictures"
    if asset_ids and _owned_images(db, owner_id, item_id, asset_ids) is None:
        return "scene_picture_missing"
    return None


def files(owner_id: uuid.UUID, item_id: uuid.UUID, doc: dict[str, Any], directory: str) -> dict:
    """Each picture the document draws, downloaded at its pinned generation, by asset id."""
    wanted = SceneDoc.model_validate(doc).asset_ids()
    if not wanted:
        return {}
    with sync_session() as db:
        rows = _owned_images(db, owner_id, item_id, wanted)
        pinned = [(str(row.id), row.gcs_path, str(row.gcs_generation)) for row in rows or []]
    if rows is None:
        raise LookupError("a scene picture is no longer in Visuals")
    out = {}
    for asset_id, path, generation in pinned:
        local = Path(directory) / f"picture-{asset_id}"
        storage.download_generation_to_file(path, str(local), generation=generation)
        out[asset_id] = str(local)
    return out


def render_scale(doc: dict[str, Any]) -> float:
    return PICTURE_RENDER_SCALE if SceneDoc.model_validate(doc).asset_ids() else 1.0
