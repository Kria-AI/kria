"""Storing a generated picture never deadlocks with her account deletion (KRI-1865 pair 8).

The store locked the operation, uploaded the bytes while holding it, then locked the post and
added the Visual (the migration-0103 trigger then takes her media lock). Account deletion takes
her row, her media lock, then the post. Now the bytes are uploaded with no lock held and recorded
in one short transaction: her row, her media lock, the post, then the operation.

Ways this could fail, written before the fix:

S1  The store holds a post or operation lock while it waits for the media lock: the pair
    deadlocks (both orders below).
S2  The account is deleted while the bytes upload: the record finds no post, and the uploaded
    file stays in the bucket. ``deletion`` order checks the file is gone.
S3  The operation changed while its bytes uploaded (another store made it ready): the record
    must not add a second Visual. Covered by the state re-check under the lock.
S4  Its bytes expired while they uploaded (the sweep marked it ``result_expired``): the record
    must keep that outcome, add no Visual, and leave no file behind.
S5  The caller's session cached the operation before its bytes arrived: the unlocked read must
    see the row as it is now, not refuse it as unfinished.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import sync_engine
from app.models import GeneratedMediaOperation
from app.services.generated_media import retry_generated_storage
from tests.routes import test_creator_lock_order_postgres as pairs

# The fal world (a creator with one post, a fake bucket, one test at a time) and her requests.
clip, no_real_network, own_database, world, her = (
    pairs.clip,
    pairs.no_real_network,
    pairs.own_database,
    pairs.world,
    pairs.her,
)

STORE_ADDS_VISUAL = r"^INSERT INTO plan_item_assets\b"
DELETION_LOCKS_PLANS = r"FROM content_plans\b.*FOR NO KEY UPDATE"


def _picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1024, 1024), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


def _made_picture(world) -> uuid.UUID:
    """A picture the provider made, its bytes waiting to be stored."""
    content = _picture()
    operation = GeneratedMediaOperation(
        user_id=world.user_id,
        plan_item_id=world.item.id,
        client_event_id=str(uuid.uuid4()),
        request_digest="0" * 64,
        request_metadata={},
        capability="image",
        state="provider_complete",
        model="gpt-image-1",
        mime_type="image/png",
        pending_content=content,
        content_sha256=hashlib.sha256(content).hexdigest(),
        editable_title="Boot",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    world.db.add(operation)
    world.db.commit()
    return operation.id


def _store(world, operation_id):
    def store():
        with Session(sync_engine, expire_on_commit=False) as db:
            return retry_generated_storage(
                db, operation_id, owner_id=world.user_id, item_id=world.item.id
            ).state

    return store


@pytest.mark.parametrize("first", ["store", "deletion"])
def test_an_account_deletion_never_deadlocks_with_a_picture_being_stored(
    world, her, monkeypatch, first
):
    operation_id = _made_picture(world)
    delete_account = pairs._account_deletion(world, her, monkeypatch)
    store = _store(world, operation_id)
    if first == "store":
        stored, deleted, waited = pairs._interleave(store, STORE_ADDS_VISUAL, delete_account)
        expected = ("ready", 204)
    else:
        deleted, stored, waited = pairs._interleave(delete_account, DELETION_LOCKS_PLANS, store)
        expected = ("ValueError: Plan item not found", 204)
    assert (pairs._answer(stored), pairs._answer(deleted)) == expected
    assert waited, "the second request never waited: no overlap"
    # A picture stored before the deletion is the account purge's to remove (stubbed here).
    left = [path for path in world.objects if f"/pool/{operation_id}/" in path]
    assert len(left) == (1 if first == "store" else 0), left


def test_a_picture_that_expires_while_it_uploads_keeps_its_outcome(world, monkeypatch):
    from app import storage
    from app.services.generated_media_admission import cleanup_expired_generated_media

    operation_id = _made_picture(world)
    upload = storage.upload_local_file_immutable

    def upload_then_expire(*args, **kwargs):
        stored = upload(*args, **kwargs)
        with Session(sync_engine) as sweeper:
            cleanup_expired_generated_media(sweeper, now=datetime.now(UTC) + timedelta(days=1))
            sweeper.commit()
        return stored

    monkeypatch.setattr(storage, "upload_local_file_immutable", upload_then_expire)
    assert _store(world, operation_id)() == "failed"
    world.db.expire_all()
    operation = world.db.get_one(GeneratedMediaOperation, operation_id)
    assert (operation.failure_code, operation.asset_id) == ("result_expired", None)
    assert not [path for path in world.objects if f"/pool/{operation_id}/" in path]


def test_a_session_that_saw_the_picture_before_its_bytes_still_stores_it(world):
    operation_id = _made_picture(world)
    with Session(sync_engine, expire_on_commit=False) as db:
        cached = db.get_one(GeneratedMediaOperation, operation_id)
        world.db.execute(
            text("UPDATE generated_media_operations SET state = 'submitting' WHERE id = :id"),
            {"id": operation_id},
        )
        world.db.commit()
        db.refresh(cached)
        assert cached.state == "submitting"
        db.commit()  # her session still holds the row as it was
        world.db.execute(
            text("UPDATE generated_media_operations SET state = :state WHERE id = :id"),
            {"state": "provider_complete", "id": operation_id},
        )
        world.db.commit()
        stored = retry_generated_storage(
            db, operation_id, owner_id=world.user_id, item_id=world.item.id
        )
        assert (stored.state, stored.failure_code) == ("ready", None)
