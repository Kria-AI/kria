"""The phone's own requests against a project, through the real routes on real Postgres: read the
draft, write it, Save, undo. Used by ``test_effect_groups_postgres.py`` and the storage tests."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import storage
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentApproval,
    CreatorAgentExecution,
    CreatorAgentSession,
    CreatorAgentTurn,
    CreatorEditDraft,
    GeneratedMediaOperation,
    Job,
    JobStorageDeletion,
    PlanItemAsset,
    SoundEffect,
)
from app.routes.generative_jobs import variant_render_baseline
from app.tasks.account_lifecycle import purge_job_storage
from tests.kria.cutaway_chain import Cutaways
from tests.services.scene_harness import Bucket, install_bucket

VARIANT = "subtitled"
OLD_BUILD = "sceneSets,generatedCutaways"
NEW_BUILD = f"{OLD_BUILD},effectGroups"
EDIT_LANES = ("media_overlays", "text_elements", "sound_effects")
_VOLATILE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\b[0-9a-f]{64}\b|\b[0-9a-f]{32}\b"
    r"|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)"
    r"|(?<=_epoch_s\": )[0-9.]+"
)


def fingerprint(value: Any) -> str:
    """The bytes of ``value`` with ids, hashes and times numbered in order of appearance, so two
    runs over the same project compare equal exactly when the stored JSON is the same."""
    seen: dict[str, str] = {}

    def name(match: re.Match[str]) -> str:
        return seen.setdefault(match.group(0), f"#{len(seen)}")

    text = _VOLATILE.sub(name, json.dumps(value, sort_keys=True))
    return hashlib.sha256(text.encode()).hexdigest()


def variant(world: Cutaways) -> dict[str, Any]:
    with sync_session() as db:
        return copy.deepcopy(db.get(Job, world.edit.job_id).assembly_plan["variants"][0])


def read(world: Cutaways) -> dict[str, Any]:
    answer = world.http("GET", f"/creation-threads/{world.edit.thread_id}/draft")
    assert answer.status_code == 200, answer.text
    return answer.json()


def put(world: Cutaways, draft: dict[str, Any], snapshot: dict[str, Any]) -> Any:
    return world.http(
        "PUT",
        f"/creation-threads/{world.edit.thread_id}/draft",
        json={"expected_draft_revision": draft["draft_revision"], "snapshot": snapshot},
        headers={"If-Match": draft["etag"], "Idempotency-Key": str(uuid.uuid4())},
    )


def undo(world: Cutaways) -> Any:
    return world.http(
        "POST",
        f"/creation-threads/{world.edit.thread_id}/draft/undo",
        json={"expected_draft_revision": read(world)["draft_revision"]},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def save(world: Cutaways, **lanes: Any) -> Any:
    return world.http(
        "POST",
        f"/plan-items/{world.edit.item_id}/variants/{VARIANT}/editor-commit",
        json={"base_generation": variant_render_baseline(variant(world)), **lanes},
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def save_edit(world: Cutaways, *, state_version: int | None = 2, **changes: Any) -> Any:
    """Save as the iPhone sends it: every lane its editor shows, with ``changes`` on top."""
    shown = sections(world)
    lanes = {lane: shown[lane] for lane in EDIT_LANES if lane in shown}
    if state_version is not None:
        lanes["editor_state_version"] = state_version
    return save(world, **{**lanes, **changes})


def sections(world: Cutaways) -> dict[str, Any]:
    """The edit as the editor opens it."""
    return copy.deepcopy(read(world)["snapshot"]["editor_payload"]["sections"])


def write(world: Cutaways, **lanes: Any) -> dict[str, Any]:
    """The phone stores its unsaved edit: the whole draft it read, with these lanes changed."""
    draft = read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    payload = snapshot["editor_payload"]
    payload["sections"].update(lanes)
    payload.update({lane: rows for lane, rows in lanes.items() if lane in payload})
    answer = put(world, draft, snapshot)
    assert answer.status_code == 200, answer.text
    return answer.json()["snapshot"]["editor_payload"]["sections"]


def switch_on(world: Cutaways, monkeypatch: Any) -> None:
    """The account has groups, and the phone in hand is a build that draws them."""
    monkeypatch.setattr(settings, "effect_groups_enabled", True)
    monkeypatch.setattr(settings, "effect_groups_user_ids", [str(world.edit.user_id)])
    world.features = NEW_BUILD


def allow_editing(monkeypatch: Any) -> None:
    """The draft and Save routes, with no render queue behind them. Each request of the test client
    has its own event loop, so no pooled connection may outlive one."""
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    monkeypatch.setitem(AsyncSessionLocal.kw, "bind", engine)
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr("app.routes.plan_items.enqueue_editor_commit_render", lambda *a, **k: None)


def stock_photo(world: Cutaways) -> None:
    """The Visuals row of the photo the seeded cards show, which a Save checks."""
    path = f"users/{world.edit.user_id}/plan/{world.edit.item_id}/pool/photo-1.jpg"
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                id=uuid.uuid4(),
                user_id=world.edit.user_id,
                plan_item_id=world.edit.item_id,
                gcs_path=path,
                gcs_generation="77",
                kind="image",
                status="ready",
                media_status="ready",
            )
        )
        db.commit()


def catalog_sound(world: Cutaways) -> dict[str, Any]:
    """A sound of the library, the only kind a phone Talking edit may place."""
    effect_id = f"kri-1817-{uuid.uuid4().hex[:12]}"
    path = f"sound-effects/{effect_id}/bell.m4a"
    with sync_session() as db:
        db.add(
            SoundEffect(
                id=effect_id, name=effect_id, audio_gcs_path=path, duration_s=0.6, status="ready"
            )
        )
        db.commit()
    world.store.objects[path] = b"bell"
    return {"sound_effect_id": effect_id, "src_gcs_path": path, "duration_s": 0.6}


def posters(world: Cutaways) -> None:
    """What the poster worker leaves on each finished clip. A Save waits for it."""
    with sync_session() as db:
        for visual in db.scalars(
            select(PlanItemAsset).where(
                PlanItemAsset.plan_item_id == world.edit.item_id, PlanItemAsset.kind == "video"
            )
        ):
            visual.preview_gcs_path = f"{visual.gcs_path}.jpg"
        db.commit()


def bucket(monkeypatch: Any) -> Bucket:
    """The stored files, with deletes that really take one out."""
    store = install_bucket(monkeypatch)

    def delete(path: str, **_generation: Any) -> bool:
        store.objects.pop(path, None)
        return True

    def delete_prefix(prefix: str, *, exclude_paths: Any = None, **_options: Any) -> Any:
        gone = [p for p in store.objects if p.startswith(prefix) and p not in (exclude_paths or ())]
        for path in gone:
            del store.objects[path]
        return storage.PrefixDeletionResult("verified_empty", deleted=len(gone))

    monkeypatch.setattr(storage, "delete_object_best_effort", delete)
    monkeypatch.setattr(storage, "delete_object_generation_best_effort", delete)
    monkeypatch.setattr(storage, "delete_prefix_verified", delete_prefix)
    return store


def delete_visual(world: Cutaways, asset_id: Any) -> Any:
    return world.http("DELETE", f"/plan-items/{world.edit.item_id}/assets/{asset_id}")


def sweep_take_folder(operation_id: uuid.UUID) -> str:
    """The take's row goes, and the storage sweep runs once its wait is over (migration 0148)."""
    with sync_session() as db:
        db.execute(
            delete(GeneratedMediaOperation).where(GeneratedMediaOperation.id == operation_id)
        )
        db.commit()
    return sweep_again(operation_id)


def sweep_again(operation_id: uuid.UUID) -> str:
    with sync_session() as db:
        queued = db.scalar(
            select(JobStorageDeletion).where(JobStorageDeletion.job_id == operation_id)
        )
        queued.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        outbox_id = str(queued.id)
    purge_job_storage.run(outbox_id)
    with sync_session() as db:
        return db.get(JobStorageDeletion, uuid.UUID(outbox_id)).status


def approve(db: Session, world: Cutaways, draft: CreatorEditDraft) -> CreatorAgentApproval:
    """An approval that waits on ``draft``, as a chat turn that offers a render leaves it."""
    thread = db.get(CreationThread, world.edit.thread_id)
    session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
    turn = db.scalar(select(CreatorAgentTurn).where(CreatorAgentTurn.thread_id == thread.id))
    if turn is None:
        thread.revision += 1
        message = CreationThreadEvent(
            thread_id=thread.id,
            sequence=9_000,
            revision=thread.revision,
            role="user",
            event_type="user_message",
            content="Make it",
            payload={},
        )
        db.add(message)
        db.flush()
        turn = CreatorAgentTurn(
            thread_id=thread.id,
            session_id=session.id,
            source_event_id=message.id,
            client_event_id=f"turn-{uuid.uuid4()}",
            request_digest="0" * 64,
            status="completed",
        )
        db.add(turn)
        db.flush()
    approval = CreatorAgentApproval(
        creator_id=world.edit.user_id,
        thread_id=thread.id,
        session_id=session.id,
        turn_id=turn.id,
        draft_id=draft.id,
        draft_revision=draft.draft_revision,
        target_ownership_epoch=0,
        consequence_summary="Make the video",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        status="pending",
    )
    db.add(approval)
    db.flush()
    return approval


def save_from_chat(world: Cutaways, *, result: dict[str, Any] | None = None) -> Any:
    """The creator says yes to the open draft, and the worker saves it onto the video."""
    from app.tasks.kria_runtime import _claim_approval_dispatch

    generation = variant_render_baseline(variant(world))
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.edit.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        approval = approve(db, world, draft)
        session = db.get(CreatorAgentSession, approval.session_id)
        session.target_job_id, session.target_variant_id = world.edit.job_id, VARIANT
        session.target_generation_id = generation
        execution = CreatorAgentExecution(
            session_id=session.id,
            turn_id=approval.turn_id,
            idempotency_key=f"approve-{approval.id}",
            request_digest="0" * 64,
            expected_revision=0,
            tool_name="request_render",
            target_thread_id=approval.thread_id,
            target_draft_id=draft.id,
            target_draft_revision=draft.draft_revision,
            target_ownership_epoch=0,
            status="awaiting_approval",
            result=result or {},
        )
        db.add(execution)
        db.flush()
        for row in (approval, execution):
            row.target_job_id, row.target_variant_id = world.edit.job_id, VARIANT
            row.target_generation_id = generation
        approval.target_manifest_hash = session.manifest_hash
        approval.execution_ids, approval.status = [str(execution.id)], "approved"
        db.commit()
        approval_id = approval.id
    return _claim_approval_dispatch(approval_id)
